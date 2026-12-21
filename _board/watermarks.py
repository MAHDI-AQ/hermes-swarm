"""Per-table watermark slice cache and O(1) incremental audit_chain verification."""

from __future__ import annotations

import atexit
from collections import OrderedDict
import hashlib
import importlib.util
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .room_auth import (
    _SCHEMA_INFO_CACHE,
    _SCHEMA_INFO_CACHE_LOCK,
    _conn_db_identity,
    _get_schema_info,
)

_AUDIT_ANCHOR_MOD = None
_AUDIT_ANCHOR_LOCK = threading.Lock()


def _audit_anchor():
    """Lazy handle on ``_bus.audit_anchor`` (package, bare gateway, or file fallback)."""
    global _AUDIT_ANCHOR_MOD
    if _AUDIT_ANCHOR_MOD is not None:
        return _AUDIT_ANCHOR_MOD
    with _AUDIT_ANCHOR_LOCK:
        if _AUDIT_ANCHOR_MOD is not None:
            return _AUDIT_ANCHOR_MOD
        mod = None
        try:
            from .._bus import audit_anchor as _mod  # type: ignore[import-not-found]

            mod = _mod
        except (ImportError, ValueError):
            pass
        if mod is None:
            try:
                from _bus import audit_anchor as _mod  # type: ignore[no-redef]

                mod = _mod
            except ImportError:
                pass
        if mod is None:
            anchor_path = (Path(__file__).resolve().parent.parent / "_bus" / "audit_anchor.py").resolve()
            # Reuse an already-loaded copy pointing at the same file before executing from disk.
            for existing in list(sys.modules.values()):
                if existing is None:
                    continue
                efile = getattr(existing, "__file__", None)
                if not efile:
                    continue
                try:
                    if Path(efile).resolve() == anchor_path:
                        mod = existing
                        break
                except OSError:
                    continue
            if mod is None and anchor_path.is_file():
                spec = importlib.util.spec_from_file_location("_hermes_swarm_audit_anchor_board", anchor_path)
                if spec is not None and spec.loader is not None:
                    loaded = importlib.util.module_from_spec(spec)
                    sys.modules["_hermes_swarm_audit_anchor_board"] = loaded
                    try:
                        spec.loader.exec_module(loaded)
                    except Exception:
                        sys.modules.pop("_hermes_swarm_audit_anchor_board", None)
                        raise
                    mod = loaded
        if mod is None:
            raise ImportError("Unable to load _bus.audit_anchor from package, bare import, or sibling path.")
        _AUDIT_ANCHOR_MOD = mod
        return _AUDIT_ANCHOR_MOD


# ── Wave 2.2: Per-Table Watermark Slice Cache & O(1) Incremental audit_verify ──

_SLICE_CACHE_LOCK = threading.RLock()
_SLICE_CACHE_MAX = 64
_SLICE_CACHE: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()


_AUDIT_CACHE_LOCK = threading.RLock()
_AUDIT_CACHE_MAX = 64
_AUDIT_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_AUDIT_INCREMENTAL_STATS: dict[str, int] = {"rows_verified": 0, "full_verifies": 0, "cache_hits": 0}

_DV_WITNESS_LOCK = threading.Lock()
_DV_WITNESS: OrderedDict[str, sqlite3.Connection] = OrderedDict()
_DV_WITNESS_INO: dict[str, int] = {}
_DV_WITNESS_MAX = 8


def _safe_close_conn(conn: Any) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


def close_witness_connections(db_path: str | None = None) -> int:
    """Close cached read-only ``data_version`` witness SQLite handle(s) and return count closed."""
    to_close: list[Any] = []
    with _DV_WITNESS_LOCK:
        if db_path is None:
            to_close.extend(_DV_WITNESS.values())
            _DV_WITNESS.clear()
            _DV_WITNESS_INO.clear()
        else:
            conn = _DV_WITNESS.pop(db_path, None)
            _DV_WITNESS_INO.pop(db_path, None)
            if conn is not None:
                to_close.append(conn)
    for conn in to_close:
        _safe_close_conn(conn)
    return len(to_close)


atexit.register(close_witness_connections)


def _witness_data_version(db_path: str) -> tuple[int, int]:
    """Return ``(witness_id, data_version)`` from a dedicated read-only connection.

    SQLite only exposes ``PRAGMA data_version`` per connection, and it increments whenever
    *another* connection commits. Reading it through a small witness connection lets the
    incremental verifier stay at one statement on the board's own connection while still
    invalidating the cache when the chain was rewritten out of band (DATA-07).
    """
    if not db_path or db_path.startswith(":memory:"):
        return (0, 0)
    stale_to_close: list[Any] = []
    try:
        with _DV_WITNESS_LOCK:
            conn = _DV_WITNESS.get(db_path)
            p = Path(db_path)
            cur_ino: int | None = None
            try:
                st = p.stat()
                cur_ino = int(getattr(st, "st_ino", 0) or 0)
            except OSError:
                cur_ino = None
            if conn is not None and (
                cur_ino is None
                or (
                    cur_ino != 0
                    and _DV_WITNESS_INO.get(db_path, 0) != 0
                    and cur_ino != _DV_WITNESS_INO.get(db_path, 0)
                )
            ):
                # Never hold a handle to a deleted or replaced partition (Windows refuses the delete).
                _DV_WITNESS.pop(db_path, None)
                _DV_WITNESS_INO.pop(db_path, None)
                stale_to_close.append(conn)
                conn = None
            if conn is None:
                if cur_ino is None:
                    return (0, 0)
                new_conn: sqlite3.Connection | None = None
                try:
                    new_conn = sqlite3.connect(
                        f"{p.resolve().as_uri()}?mode=ro",
                        uri=True,
                        timeout=0.5,
                        check_same_thread=False,
                    )
                    new_conn.execute("PRAGMA busy_timeout=5000")
                except Exception:
                    _safe_close_conn(new_conn)
                    return (0, 0)
                conn = new_conn
                _DV_WITNESS[db_path] = conn
                _DV_WITNESS_INO[db_path] = cur_ino
            _DV_WITNESS.move_to_end(db_path)
            while len(_DV_WITNESS) > _DV_WITNESS_MAX:
                old_path, old_conn = _DV_WITNESS.popitem(last=False)
                _DV_WITNESS_INO.pop(old_path, None)
                stale_to_close.append(old_conn)
            try:
                row = conn.execute("PRAGMA data_version").fetchone()
                return (id(conn), int(row[0] or 0) if row else 0)
            except Exception:
                _DV_WITNESS.pop(db_path, None)
                _DV_WITNESS_INO.pop(db_path, None)
                stale_to_close.append(conn)
                return (0, 0)
    finally:
        for old in stale_to_close:
            _safe_close_conn(old)


def clear_audit_cache() -> None:
    """Clear process-wide incremental audit_verify cache."""
    with _AUDIT_CACHE_LOCK:
        _AUDIT_CACHE.clear()


def clear_slice_cache() -> None:
    """Clear process-wide watermark slice cache, schema cache, incremental audit cache, and witness handles."""
    with _SLICE_CACHE_LOCK:
        _SLICE_CACHE.clear()
    with _SCHEMA_INFO_CACHE_LOCK:
        _SCHEMA_INFO_CACHE.clear()
    clear_audit_cache()
    close_witness_connections()



def _get_slice_cache_entry(db_key: str, db_ino: int, root_swarm_id: str, req_scope_key: str) -> dict[str, Any] | None:
    """Fetch or initialize a per-``(db_key, root_id, scope_id)`` slice cache bucket (bypassed for ``:memory:``)."""
    if not db_key or db_key == ":memory:":
        return None
    ckey = (db_key, root_swarm_id, req_scope_key)
    with _SLICE_CACHE_LOCK:
        entry = _SLICE_CACHE.get(ckey)
        if entry is not None and entry.get("_ino") != db_ino:
            entry = None
        if entry is None:
            entry = {"_ino": db_ino}
            _SLICE_CACHE[ckey] = entry
        _SLICE_CACHE.move_to_end(ckey)
        while len(_SLICE_CACHE) > _SLICE_CACHE_MAX:
            _SLICE_CACHE.popitem(last=False)
        return entry


def _fetch_room_watermarks(
    conn: Any,
    root_id: str,
    scope_ids: list[str] | tuple[str, ...] | None = None,
    *,
    now: float | None = None,
    schema_info: tuple[set[str], dict[str, set[str]]] | None = None,
) -> dict[str, tuple[Any, ...]]:
    """Single-roundtrip read-only per-table watermark query across all room tables."""
    eff_now = float(now) if now is not None else time.time()
    if schema_info is None:
        db_key, db_ino = _conn_db_identity(conn)
        tables, cols_map = _get_schema_info(conn, db_key, db_ino)
    else:
        tables, cols_map = schema_info

    s_list = [str(s) for s in (scope_ids or ()) if s]
    if s_list:
        marks = ",".join("?" * len(s_list))
        in_clause = f"scope_id IN ({marks})"
        in_params: tuple[Any, ...] = tuple(s_list)
    else:
        in_clause = "scope_id IN (SELECT scope_id FROM scopes WHERE root_swarm_id=?)"
        in_params = (root_id,)

    sc_cols = cols_map.get("scopes", set())
    st_cols = cols_map.get("steps", set())
    ro_cols = cols_map.get("roster", set())
    ms_cols = cols_map.get("messages", set())
    ar_cols = cols_map.get("artifacts", set())

    sc_wd = "COALESCE(watchdog_muted,0)" if "watchdog_muted" in sc_cols else "0"
    sc_pp = "COALESCE(paused_pods_json,'[]')" if "paused_pods_json" in sc_cols else "'[]'"
    sc_bg = "COALESCE(budget_json,'')" if "budget_json" in sc_cols else "''"
    sc_wdstate = "COALESCE(watchdog_state_json,'')" if "watchdog_state_json" in sc_cols else "''"
    sc_om = "COALESCE(oracle_manifest_json,'')" if "oracle_manifest_json" in sc_cols else "''"
    sc_dp = "COALESCE(domain_profile,'')" if "domain_profile" in sc_cols else "''"
    sc_dpack = "COALESCE(domain_pack,'')" if "domain_pack" in sc_cols else "''"
    sc_ls = "COALESCE(loop_spec_json,'')" if "loop_spec_json" in sc_cols else "''"

    st_rg = "COALESCE(race_group,'')" if "race_group" in st_cols else "''"
    st_dep = "COALESCE(depends_on_json,'')" if "depends_on_json" in st_cols else "''"
    st_wp = "COALESCE(work_packet_json,'')" if "work_packet_json" in st_cols else "''"
    st_esc = "COALESCE(escalation_json,'')" if "escalation_json" in st_cols else "''"

    ro_wake = "COALESCE(wake_count,0)" if "wake_count" in ro_cols else "0"
    ro_comp = "COALESCE(compaction_count,0)" if "compaction_count" in ro_cols else "0"
    ro_tip = "COALESCE(tip_session_id,'')" if "tip_session_id" in ro_cols else "''"
    ro_te = "COALESCE(last_turn_end_ts,0)" if "last_turn_end_ts" in ro_cols else "0"
    ro_orph = "COALESCE(orphaned,0)" if "orphaned" in ro_cols else "0"
    ro_pid = "COALESCE(owner_pid,0)" if "owner_pid" in ro_cols else "0"

    ms_bseq = "COALESCE(board_seq,0)" if "board_seq" in ms_cols else "0"
    ms_res = "COALESCE(resolved_ts,0)" if "resolved_ts" in ms_cols else "0"
    ms_res_cnt = "CASE WHEN resolved_ts IS NOT NULL THEN 1 ELSE 0 END" if "resolved_ts" in ms_cols else "0"
    ms_pin = "CASE WHEN COALESCE(pinned,0)!=0 THEN 1 ELSE 0 END" if "pinned" in ms_cols else "0"

    ar_ver = "COALESCE(version,1)" if "version" in ar_cols else "1"

    selects: list[str] = []
    params: list[Any] = []

    # 1. scopes (5 cols)
    selects.append(
        f"(SELECT COUNT(*) || '|' || COALESCE(MAX(COALESCE(closed_ts, created_ts)),0) || '|' || "
        f"COALESCE(SUM(LENGTH(COALESCE(plan_json,''))+LENGTH(COALESCE(summary,''))+"
        f"LENGTH(COALESCE(vision_anchor_json,''))+LENGTH({sc_pp})+LENGTH({sc_bg})+LENGTH({sc_wdstate})+LENGTH({sc_om})+LENGTH({sc_ls})+{sc_wd}),0) || '|' || "
        f"COALESCE(GROUP_CONCAT(scope_id || ':' || state || ':' || COALESCE(closed_by,'') || ':' || {sc_wd} || ':' || {sc_pp} || ':' || {sc_dp} || ':' || {sc_dpack} || ':' || {sc_ls} || ':' || {sc_bg} || ':' || {sc_wdstate} || ':' || {sc_om}, ';'),'') "
        f"FROM scopes WHERE root_swarm_id=?)"
    )
    params.append(root_id)

    # 2. steps (1 packed string)
    selects.append(
        f"(SELECT COUNT(*) || '|' || COALESCE(MAX(step_id),0) || '|' || COALESCE(SUM(attempt),0) || '|' || "
        f"COALESCE(MAX(COALESCE(ended_ts, started_ts, 0)),0) || '|' || "
        f"CAST(COALESCE(TOTAL(step_id * (CASE status WHEN 'done' THEN 1 WHEN 'active' THEN 2 WHEN 'waiting' THEN 3 "
        f"WHEN 'failed' THEN 4 WHEN 'blocked' THEN 5 WHEN 'skipped' THEN 6 ELSE 7 END)), 0) AS TEXT) || '|' || "
        f"COALESCE(SUM(LENGTH(COALESCE(child_session,''))+LENGTH({st_esc})+LENGTH({st_dep})+LENGTH({st_wp})+LENGTH({st_rg})),0) || '|' || "
        f"COALESCE(GROUP_CONCAT(step_id || ':' || status || ':' || COALESCE(child_session,''), ','), '') "
        f"FROM steps WHERE {in_clause})"
    )
    params.extend(in_params)

    # 3. roster
    selects.append(
        f"(SELECT COUNT(*) || '|' || COALESCE(MAX(last_seen_ts),0) || '|' || COALESCE(SUM({ro_wake}),0) || '|' || "
        f"COALESCE(MAX({ro_comp}),0) || '|' || COALESCE(MAX(COALESCE(stopped_ts,0)),0) || '|' || "
        f"COALESCE(MAX({ro_te}),0) || '|' || COALESCE(SUM({ro_orph}),0) || '|' || COALESCE(SUM({ro_pid}),0) || '|' || "
        f"COALESCE(GROUP_CONCAT(scope_id || ':' || child_session || ':' || state || ':' || {ro_tip}, ','), '') "
        f"FROM roster WHERE {in_clause})"
    )
    params.extend(in_params)

    # 4. messages + reactions + cursors. Reaction-only mutations (Board 2.0 zero-token
    # reactions) must advance the messages watermark so the board rev/slices invalidate.
    react_part = ""
    if "message_reactions" in tables:
        react_part = (
            f" || '|' || COALESCE((SELECT COUNT(*) || ',' || COALESCE(MAX(id),0) "
            f"FROM message_reactions WHERE {in_clause}), '0,0')"
        )
    selects.append(
        f"(SELECT COUNT(*) || '|' || COALESCE(MAX(id),0) || '|' || COALESCE(MAX({ms_bseq}),0) || '|' || "
        f"COALESCE(MAX({ms_res}),0) || '|' || COALESCE(SUM({ms_res_cnt}),0) || '|' || COALESCE(SUM({ms_pin}),0)"
        f"{react_part} FROM messages WHERE {in_clause})"
    )
    params.extend(in_params)
    if "message_reactions" in tables:
        params.extend(in_params)
    if "cursors" in tables:
        selects.append(
            f"(SELECT COUNT(*) || '|' || COALESCE(SUM(last_read),0) || '|' || COALESCE(MAX(last_read),0) "
            f"FROM cursors WHERE {in_clause})"
        )
        params.extend(in_params)
    else:
        selects.append("'0|0|0'")

    # 5. claims + claim_history
    selects.append(
        f"(SELECT COUNT(*) || '|' || COALESCE(MAX(lease_gen),0) || '|' || COALESCE(MAX(ts),0) || '|' || "
        f"COALESCE(MAX(expires_ts),0) || '|' || COALESCE(SUM(CASE WHEN expires_ts>? THEN 1 ELSE 0 END),0) "
        f"FROM claims WHERE {in_clause})"
    )
    params.append(eff_now)
    params.extend(in_params)
    ch_tbl = "claim_history" if "claim_history" in tables else ("claim_events" if "claim_events" in tables else "")
    if ch_tbl:
        selects.append(f"(SELECT COUNT(*) || '|' || COALESCE(MAX(id),0) FROM {ch_tbl} WHERE {in_clause})")
        params.extend(in_params)
    else:
        selects.append("'0|0'")

    # 6. artifacts + artifact_annotations
    selects.append(
        f"(SELECT COUNT(*) || '|' || COALESCE(MAX(id),0) || '|' || COALESCE(MAX({ar_ver}),1) || '|' || "
        f"COALESCE(MAX(created_ts),0) FROM artifacts WHERE {in_clause})"
    )
    params.extend(in_params)
    if "artifact_annotations" in tables:
        ann_cols = cols_map.get("artifact_annotations", set())
        ann_res = "CASE WHEN COALESCE(resolved,0)!=0 THEN 1 ELSE 0 END" if "resolved" in ann_cols else "0"
        selects.append(
            f"(SELECT COUNT(*) || '|' || COALESCE(MAX(id),0) || '|' || COALESCE(SUM({ann_res}),0) "
            f"FROM artifact_annotations WHERE {in_clause})"
        )
        params.extend(in_params)
    else:
        selects.append("'0|0|0'")

    # 7. facts + reviews
    if "facts" in tables:
        selects.append(
            f"(SELECT COUNT(*) || '|' || COALESCE(MAX(id),0) || '|' || "
            f"COALESCE(SUM(CASE WHEN status='active' THEN 1 ELSE 0 END),0) "
            f"FROM facts WHERE {in_clause})"
        )
        params.extend(in_params)
    else:
        selects.append("'0|0|0'")
    if "reviews" in tables:
        selects.append(
            f"(SELECT COUNT(*) || '|' || COALESCE(MAX(id),0) || '|' || COALESCE(MAX(updated_ts),0) || '|' || "
            f"COALESCE(SUM(round),0) || '|' || COALESCE(SUM(CASE WHEN state='open' THEN 1 ELSE 0 END),0) "
            f"FROM reviews WHERE {in_clause})"
        )
        params.extend(in_params)
    else:
        selects.append("'0|0|0|0|0'")

    # 8. governance (audit_chain, pending_external_actions, merge_queue, campaigns, epochs, backlog_items) — tenant-scoped!
    if "audit_chain" in tables:
        ac_cols = cols_map.get("audit_chain", set())
        if "scope_id" in ac_cols:
            selects.append(f"(SELECT COUNT(*) || '|' || COALESCE(MAX(seq),0) FROM audit_chain WHERE {in_clause})")
            params.extend(in_params)
        else:
            selects.append("(SELECT COUNT(*) || '|' || COALESCE(MAX(seq),0) FROM audit_chain)")
    else:
        selects.append("'0|0'")
    if "pending_external_actions" in tables:
        pea_cols = cols_map.get("pending_external_actions", set())
        pea_res = "COALESCE(MAX(resolved_ts),0)" if "resolved_ts" in pea_cols else "0"
        selects.append(
            f"(SELECT COUNT(*) || '|' || COALESCE(MAX(id),0) || '|' || "
            f"COALESCE(SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END),0) || '|' || {pea_res} "
            f"FROM pending_external_actions WHERE {in_clause})"
        )
        params.extend(in_params)
    else:
        selects.append("'0|0|0|0'")
    if "merge_queue" in tables:
        mq_cols = cols_map.get("merge_queue", set())
        mq_upd = "COALESCE(MAX(updated_ts),0)" if "updated_ts" in mq_cols else "0"
        selects.append(
            f"(SELECT COUNT(*) || '|' || COALESCE(MAX(id),0) || '|' || {mq_upd} "
            f"FROM merge_queue WHERE {in_clause})"
        )
        params.extend(in_params)
    else:
        selects.append("'0|0|0'")
    if "campaigns" in tables:
        camp_cols = cols_map.get("campaigns", set())
        camp_ts = "COALESCE(MAX(updated_ts),0)" if "updated_ts" in camp_cols else ("COALESCE(MAX(created_ts),0)" if "created_ts" in camp_cols else "0")
        camp_where = []
        if "scope_id" in camp_cols:
            camp_where.append(in_clause)
            params.extend(in_params)
        if "root_swarm_id" in camp_cols:
            camp_where.append("root_swarm_id=?")
            params.append(root_id)
        if camp_where:
            selects.append(f"(SELECT COUNT(*) || '|' || {camp_ts} FROM campaigns WHERE ({' OR '.join(camp_where)}))")
        else:
            selects.append("'0|0'")
    else:
        selects.append("'0|0'")
    if "epochs" in tables:
        ep_cols = cols_map.get("epochs", set())
        if "scope_id" in ep_cols:
            selects.append(f"(SELECT COUNT(*) || '|' || COALESCE(MAX(rowid),0) FROM epochs WHERE {in_clause})")
            params.extend(in_params)
        elif "campaign_id" in ep_cols and "campaigns" in tables:
            camp_cols_e = cols_map.get("campaigns", set())
            if "root_swarm_id" in camp_cols_e:
                selects.append(
                    "(SELECT COUNT(*) || '|' || COALESCE(MAX(e.rowid),0) FROM epochs e "
                    "JOIN campaigns c ON c.campaign_id=e.campaign_id WHERE c.root_swarm_id=?)"
                )
                params.append(root_id)
            else:
                selects.append("(SELECT COUNT(*) || '|' || COALESCE(MAX(rowid),0) FROM epochs)")
        else:
            selects.append("(SELECT COUNT(*) || '|' || COALESCE(MAX(rowid),0) FROM epochs)")
    else:
        selects.append("'0|0'")
    if "backlog_items" in tables:
        bi_cols = cols_map.get("backlog_items", set())
        bi_upd = "COALESCE(MAX(b.updated_ts),0)" if "updated_ts" in bi_cols else "0"
        bi_upd_plain = "COALESCE(MAX(updated_ts),0)" if "updated_ts" in bi_cols else "0"
        if "campaign_id" in bi_cols and "campaigns" in tables and "root_swarm_id" in cols_map.get("campaigns", set()):
            selects.append(
                f"(SELECT COUNT(*) || '|' || {bi_upd} FROM backlog_items b "
                f"JOIN campaigns c ON c.campaign_id=b.campaign_id WHERE c.root_swarm_id=?)"
            )
            params.append(root_id)
        else:
            selects.append(f"(SELECT COUNT(*) || '|' || {bi_upd_plain} FROM backlog_items)")
    else:
        selects.append("'0|0'")
    if "workstreams" in tables:
        ws_cols = cols_map.get("workstreams", set())
        ws_upd = "COALESCE(MAX(updated_ts),0)" if "updated_ts" in ws_cols else "0"
        if "scope_id" in ws_cols:
            selects.append(f"(SELECT COUNT(*) || '|' || {ws_upd} FROM workstreams WHERE {in_clause})")
            params.extend(in_params)
        else:
            selects.append(f"(SELECT COUNT(*) || '|' || {ws_upd} FROM workstreams)")
    else:
        selects.append("'0|0'")

    row = conn.execute("SELECT " + ", ".join(selects), tuple(params)).fetchone()
    if row is None:
        return {
            "scopes": ("0",),
            "steps": ("0",),
            "roster": ("0",),
            "messages": ("0", "0"),
            "claims": ("0", "0"),
            "artifacts": ("0", "0"),
            "facts_reviews": ("0", "0"),
            "governance": ("0", "0", "0", "0", "0", "0"),
            "workstreams": ("0",),
        }
    return {
        "scopes": (str(row[0] or ""),),
        "steps": (str(row[1] or ""),),
        "roster": (str(row[2] or ""),),
        "messages": (str(row[3] or ""), str(row[4] or "")),
        "claims": (str(row[5] or ""), str(row[6] or "")),
        "artifacts": (str(row[7] or ""), str(row[8] or "")),
        "facts_reviews": (str(row[9] or ""), str(row[10] or "")),
        "governance": (
            str(row[11] or ""),
            str(row[12] or ""),
            str(row[13] or ""),
            str(row[14] or ""),
            str(row[15] or ""),
            str(row[16] or ""),
        ),
        "workstreams": (str(row[17] or ""),),
    }


def _compute_audit_hash_local(
    prev_hash: str,
    ts: float,
    scope_id: str,
    epoch_num: int,
    actor_session: str,
    role: str,
    event_type: str,
    tool_name: str,
    args_sha256: str,
    decision: str,
    reason: str,
    cost_usd: float,
) -> str:
    payload = (
        f"{prev_hash}|{ts:.6f}|{scope_id}|{epoch_num}|{actor_session}|{role}|"
        f"{event_type}|{tool_name}|{args_sha256}|{decision}|{reason}|{cost_usd:.6f}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _audit_verify_incremental(
    conn: Any,
    *,
    db_key: str | None = None,
    db_ino: int | None = None,
) -> dict[str, Any]:
    """O(1) / O(delta) incremental SHA-256 verification of ``audit_chain`` for ``/state`` & ``/ws``.

    v25 DATA-07: every call also compares the live table against the persisted
    ``audit_chain_anchor`` (count, head seq, head hash) and against SQLite's
    ``data_version``.  Truncation, reordering, in-place rewrites and unexplained
    extensions therefore fail closed (``error_code = "audit_chain_tampered"``) instead of
    re-verifying a prefix that is still self-consistent.  A non-empty chain with no anchor
    fails closed with ``audit_anchor_missing``.

    * unchanged chain AND unchanged ``data_version`` -> exactly one statement, no row scan;
    * a chain that only grew -> verify ONLY rows with ``seq > last_seq``;
    * anything else (shrink, rewrite, anchor mismatch) -> full genesis verification.
    """
    if db_key is None or db_ino is None:
        dk, dino = _conn_db_identity(conn)
        eff_key = db_key or (dk if dk != ":memory:" else f":memory:{id(conn)}")
        eff_ino = db_ino if db_ino is not None else dino
    else:
        eff_key = db_key if db_key != ":memory:" else f":memory:{id(conn)}"
        eff_ino = db_ino

    _aa = _audit_anchor()
    anchor_aware = True
    try:
        head_row = conn.execute(_aa.INCREMENTAL_STATE_SQL).fetchone()
    except sqlite3.OperationalError:
        anchor_aware = False
        head_row = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(seq), 0), COALESCE(MIN(seq), 0),"
            " (SELECT seq FROM audit_chain ORDER BY seq DESC LIMIT 1),"
            " (SELECT entry_hash FROM audit_chain ORDER BY seq DESC LIMIT 1)"
            " FROM audit_chain"
        ).fetchone()
    vals = tuple(head_row) if head_row is not None else ()
    while len(vals) < 8:
        vals = vals + (None,)
    total_count = int(vals[0] or 0)
    max_seq = int(vals[1] or 0)
    min_seq = int(vals[2] or 0)
    head_seq = int(vals[3] or 0)
    head_hash = str(vals[4] or "")
    a_count = int(vals[5]) if (anchor_aware and vals[5] is not None) else None
    a_head_seq = int(vals[6] or 0) if vals[6] is not None else 0
    a_head_hash = str(vals[7] or "") if vals[7] is not None else ""
    # (witness id, data_version): increments when another connection commits, so an
    # out-of-band rewrite invalidates the warm cache without a second board statement.
    dv_token = _witness_data_version(eff_key)

    def _store(state: dict[str, Any]) -> None:
        with _AUDIT_CACHE_LOCK:
            _AUDIT_CACHE[eff_key] = state
            _AUDIT_CACHE.move_to_end(eff_key)
            while len(_AUDIT_CACHE) > _AUDIT_CACHE_MAX:
                _AUDIT_CACHE.popitem(last=False)

    def _result(verified: bool, entries: int, anomalies: list[str], error_code: str = "") -> dict[str, Any]:
        out: dict[str, Any] = {
            "verified": bool(verified),
            "entries": int(entries),
            "anomalies": [str(a)[:180] for a in anomalies[:10]],
        }
        if error_code:
            out["error_code"] = error_code
            out["anchored"] = a_count is not None
        return out

    anchor_dict = (
        None
        if a_count is None
        else {"chain_count": a_count, "head_seq": a_head_seq, "head_hash": a_head_hash}
    )
    anchor_anoms = _aa.anchor_anomalies(
        anchor_dict, count=total_count, head_seq=head_seq, head_hash=head_hash
    )
    if anchor_anoms:
        err = (
            _aa.ERROR_ANCHOR_MISSING
            if set(anchor_anoms) == {_aa.ERROR_ANCHOR_MISSING}
            else _aa.ERROR_TAMPERED
        )
        _store(
            {
                "ino": eff_ino,
                "verified": False,
                "last_seq": max_seq,
                "min_seq": min_seq,
                "last_hash": head_hash or ("0" * 64),
                "entries": total_count,
                "recent_denials": {},
                "anomalies": list(anchor_anoms),
                "dv_token": dv_token,
                "anchor_count": a_count,
                "anchor_head_seq": a_head_seq,
                "anchor_head_hash": a_head_hash,
            }
        )
        return _result(False, total_count, anchor_anoms, err)

    if total_count == 0:
        _store(
            {
                "ino": eff_ino,
                "verified": True,
                "last_seq": 0,
                "min_seq": 0,
                "last_hash": "0" * 64,
                "entries": 0,
                "recent_denials": {},
                "anomalies": [],
                "dv_token": dv_token,
                "anchor_count": a_count,
                "anchor_head_seq": a_head_seq,
                "anchor_head_hash": a_head_hash,
            }
        )
        with _AUDIT_CACHE_LOCK:
            _AUDIT_INCREMENTAL_STATS["cache_hits"] += 1
        return _result(True, 0, [])

    with _AUDIT_CACHE_LOCK:
        cached = _AUDIT_CACHE.get(eff_key)
        cached_snap: dict[str, Any] | None = (
            {
                "ino": int(cached["ino"]),
                "verified": bool(cached["verified"]),
                "last_seq": int(cached["last_seq"]),
                "min_seq": int(cached["min_seq"]),
                "last_hash": str(cached["last_hash"]),
                "entries": int(cached["entries"]),
                "recent_denials": {str(k): list(v) for k, v in (cached.get("recent_denials") or {}).items()},
                "anomalies": [str(a) for a in (cached.get("anomalies") or ())],
                "dv_token": tuple(cached.get("dv_token") or (0, 0)),
                "anchor_count": cached.get("anchor_count"),
                "anchor_head_seq": int(cached.get("anchor_head_seq") or 0),
                "anchor_head_hash": str(cached.get("anchor_head_hash") or ""),
            }
            if cached is not None
            else None
        )

    need_full = True
    if cached_snap is not None and cached_snap["ino"] == eff_ino and cached_snap["entries"] > 0:
        c_entries = int(cached_snap["entries"])
        c_last_seq = int(cached_snap["last_seq"])
        c_min_seq = int(cached_snap["min_seq"])
        anchor_same = (
            cached_snap["anchor_count"] == a_count
            and int(cached_snap["anchor_head_seq"]) == a_head_seq
            and str(cached_snap["anchor_head_hash"]) == a_head_hash
        )
        if (
            total_count == c_entries
            and max_seq == c_last_seq
            and min_seq == c_min_seq
            and anchor_same
            and tuple(cached_snap["dv_token"]) == tuple(dv_token)
        ):
            with _AUDIT_CACHE_LOCK:
                if eff_key in _AUDIT_CACHE:
                    _AUDIT_CACHE.move_to_end(eff_key)
                _AUDIT_INCREMENTAL_STATS["cache_hits"] += 1
            return _result(
                bool(cached_snap["verified"]),
                c_entries,
                [str(a) for a in cached_snap["anomalies"]],
            )
        if (
            bool(cached_snap["verified"])
            and total_count > c_entries
            and max_seq > c_last_seq
            and min_seq == c_min_seq
        ):
            need_full = False

    def _run_verify(
        rows: list[Any],
        *,
        verified_in: bool,
        expected_prev_in: str,
        entries_in: int,
        last_seq_in: int,
        denials_in: dict[str, list[float]],
        anomalies_in: list[str],
    ) -> dict[str, Any]:
        verified = verified_in
        expected_prev = expected_prev_in
        entries = entries_in
        last_seq = last_seq_in
        denials = denials_in
        anomalies = anomalies_in
        for r in rows:
            seq = int(r[0])
            ts_v = float(r[1] or 0.0)
            sc_v = str(r[2] or "")
            ep_v = int(r[3] or 0)
            act_v = str(r[4] or "")
            role_v = str(r[5] or "")
            ev_v = str(r[6] or "")
            tool_v = str(r[7] or "")
            args_v = str(r[8] or "")
            dec_v = str(r[9] or "")
            rsn_v = str(r[10] or "")
            cost_v = float(r[11] or 0.0)
            prev_h = str(r[12] or "")
            entry_h = str(r[13] or "")
            recomputed = _compute_audit_hash_local(
                prev_h, ts_v, sc_v, ep_v, act_v, role_v, ev_v, tool_v, args_v, dec_v, rsn_v, cost_v
            )
            if prev_h != expected_prev or entry_h != recomputed:
                if verified:
                    verified = False
                    anomalies.append(f"hash_mismatch_seq_{seq}")
            expected_prev = entry_h
            last_seq = seq
            entries += 1
            if dec_v.lower() in ("block", "blocked", "deny", "denied") and act_v:
                ts_list = denials.setdefault(act_v, [])
                ts_list.append(ts_v)
                recent = [t for t in ts_list if ts_v - t <= 60.0]
                denials[act_v] = recent
                if len(recent) >= 5 and "possible_prompt_injection" not in anomalies:
                    anomalies.append("possible_prompt_injection")
        return {
            "ino": eff_ino,
            "verified": verified,
            "last_seq": last_seq,
            "min_seq": min_seq,
            "last_hash": expected_prev,
            "entries": entries,
            "recent_denials": denials,
            "anomalies": anomalies,
            "dv_token": dv_token,
            "anchor_count": a_count,
            "anchor_head_seq": a_head_seq,
            "anchor_head_hash": a_head_hash,
        }

    audit_select = (
        "SELECT seq, ts, scope_id, epoch_num, actor_session, role, event_type, "
        "tool_name, args_sha256, decision, reason, cost_usd, prev_hash, entry_hash "
        "FROM audit_chain"
    )
    if not need_full and cached_snap is not None:
        delta_rows = conn.execute(
            f"{audit_select} WHERE seq > ? ORDER BY seq ASC",
            (int(cached_snap["last_seq"]),),
        ).fetchall()
        if int(cached_snap["entries"]) + len(delta_rows) == total_count:
            new_state = _run_verify(
                delta_rows,
                verified_in=bool(cached_snap["verified"]),
                expected_prev_in=str(cached_snap["last_hash"]),
                entries_in=int(cached_snap["entries"]),
                last_seq_in=int(cached_snap["last_seq"]),
                denials_in=cached_snap["recent_denials"],
                anomalies_in=cached_snap["anomalies"],
            )
            _store(new_state)
            with _AUDIT_CACHE_LOCK:
                _AUDIT_INCREMENTAL_STATS["rows_verified"] += len(delta_rows)
            return _result(
                bool(new_state["verified"]),
                int(new_state["entries"]),
                [str(a) for a in new_state["anomalies"]],
                "" if new_state["verified"] else _aa.ERROR_TAMPERED,
            )

    # Full genesis verification fallback
    all_rows = conn.execute(f"{audit_select} ORDER BY seq ASC").fetchall()
    new_state = _run_verify(
        all_rows,
        verified_in=True,
        expected_prev_in="0" * 64,
        entries_in=0,
        last_seq_in=0,
        denials_in={},
        anomalies_in=[],
    )
    _store(new_state)
    with _AUDIT_CACHE_LOCK:
        _AUDIT_INCREMENTAL_STATS["rows_verified"] += len(all_rows)
        _AUDIT_INCREMENTAL_STATS["full_verifies"] += 1
    return _result(
        bool(new_state["verified"]),
        int(new_state["entries"]),
        [str(a) for a in new_state["anomalies"]],
        "" if new_state["verified"] else _aa.ERROR_TAMPERED,
    )

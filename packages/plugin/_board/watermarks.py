"""Per-table watermark slice cache and O(1) incremental audit_chain verification."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import threading
import time
from typing import Any

from .room_auth import (
    _SCHEMA_INFO_CACHE,
    _SCHEMA_INFO_CACHE_LOCK,
    _conn_db_identity,
    _get_schema_info,
)

# ── Wave 2.2: Per-Table Watermark Slice Cache & O(1) Incremental audit_verify ──

_SLICE_CACHE_LOCK = threading.RLock()
_SLICE_CACHE_MAX = 64
_SLICE_CACHE: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()


_AUDIT_CACHE_LOCK = threading.RLock()
_AUDIT_CACHE_MAX = 64
_AUDIT_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_AUDIT_INCREMENTAL_STATS: dict[str, int] = {"rows_verified": 0, "full_verifies": 0, "cache_hits": 0}


def clear_audit_cache() -> None:
    """Clear process-wide incremental audit_verify cache."""
    with _AUDIT_CACHE_LOCK:
        _AUDIT_CACHE.clear()


def clear_slice_cache() -> None:
    """Clear process-wide watermark slice cache, schema cache, and incremental audit cache."""
    with _SLICE_CACHE_LOCK:
        _SLICE_CACHE.clear()
    with _SCHEMA_INFO_CACHE_LOCK:
        _SCHEMA_INFO_CACHE.clear()
    clear_audit_cache()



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
    sc_dp = "COALESCE(domain_profile,'')" if "domain_profile" in sc_cols else "''"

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
        f"LENGTH(COALESCE(vision_anchor_json,''))+LENGTH({sc_pp})+LENGTH({sc_bg})+{sc_wd}),0) || '|' || "
        f"COALESCE(GROUP_CONCAT(scope_id || ':' || state || ':' || COALESCE(closed_by,'') || ':' || {sc_wd} || ':' || {sc_pp} || ':' || {sc_dp}, ';'),'') "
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

    # 4. messages + cursors
    selects.append(
        f"(SELECT COUNT(*) || '|' || COALESCE(MAX(id),0) || '|' || COALESCE(MAX({ms_bseq}),0) || '|' || "
        f"COALESCE(MAX({ms_res}),0) || '|' || COALESCE(SUM({ms_res_cnt}),0) || '|' || COALESCE(SUM({ms_pin}),0) "
        f"FROM messages WHERE {in_clause})"
    )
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

    # 8. governance (audit_chain, pending_external_actions, merge_queue, campaigns, epochs, backlog_items)
    if "audit_chain" in tables:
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
        selects.append("(SELECT COUNT(*) || '|' || COALESCE(MAX(rowid),0) FROM epochs)")
    else:
        selects.append("'0|0'")
    if "backlog_items" in tables:
        bi_cols = cols_map.get("backlog_items", set())
        bi_upd = "COALESCE(MAX(updated_ts),0)" if "updated_ts" in bi_cols else "0"
        selects.append(f"(SELECT COUNT(*) || '|' || {bi_upd} FROM backlog_items)")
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

    Verifies ONLY rows with ``seq > last_seq`` (0 rows when nothing changed). Automatically falls
    back to full genesis verification from ``"0"*64`` whenever count/max_seq/min_seq shrink or diverge.
    """
    if db_key is None or db_ino is None:
        dk, dino = _conn_db_identity(conn)
        eff_key = db_key or (dk if dk != ":memory:" else f":memory:{id(conn)}")
        eff_ino = db_ino if db_ino is not None else dino
    else:
        eff_key = db_key if db_key != ":memory:" else f":memory:{id(conn)}"
        eff_ino = db_ino

    head_row = conn.execute(
        "SELECT COUNT(*), COALESCE(MAX(seq), 0), COALESCE(MIN(seq), 0) FROM audit_chain"
    ).fetchone()
    total_count = int(head_row[0] or 0) if head_row else 0
    max_seq = int(head_row[1] or 0) if head_row else 0
    min_seq = int(head_row[2] or 0) if head_row else 0

    if total_count == 0:
        state_rec = {
            "ino": eff_ino,
            "verified": True,
            "last_seq": 0,
            "min_seq": 0,
            "last_hash": "0" * 64,
            "entries": 0,
            "recent_denials": {},
            "anomalies": [],
        }
        with _AUDIT_CACHE_LOCK:
            _AUDIT_CACHE[eff_key] = state_rec
            _AUDIT_CACHE.move_to_end(eff_key)
            while len(_AUDIT_CACHE) > _AUDIT_CACHE_MAX:
                _AUDIT_CACHE.popitem(last=False)
            _AUDIT_INCREMENTAL_STATS["cache_hits"] += 1
        return {"verified": True, "entries": 0, "anomalies": []}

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
            }
            if cached is not None
            else None
        )

    need_full = True
    if cached_snap is not None and cached_snap["ino"] == eff_ino and cached_snap["entries"] > 0:
        c_entries = int(cached_snap["entries"])
        c_last_seq = int(cached_snap["last_seq"])
        c_min_seq = int(cached_snap["min_seq"])
        if total_count == c_entries and max_seq == c_last_seq and min_seq == c_min_seq:
            with _AUDIT_CACHE_LOCK:
                if eff_key in _AUDIT_CACHE:
                    _AUDIT_CACHE.move_to_end(eff_key)
                _AUDIT_INCREMENTAL_STATS["cache_hits"] += 1
            return {
                "verified": bool(cached_snap["verified"]),
                "entries": c_entries,
                "anomalies": [str(a)[:180] for a in cached_snap["anomalies"][:10]],
            }
        if total_count > c_entries and max_seq > c_last_seq and min_seq == c_min_seq:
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
            with _AUDIT_CACHE_LOCK:
                _AUDIT_CACHE[eff_key] = new_state
                _AUDIT_CACHE.move_to_end(eff_key)
                while len(_AUDIT_CACHE) > _AUDIT_CACHE_MAX:
                    _AUDIT_CACHE.popitem(last=False)
                _AUDIT_INCREMENTAL_STATS["rows_verified"] += len(delta_rows)
            return {
                "verified": bool(new_state["verified"]),
                "entries": int(new_state["entries"]),
                "anomalies": [str(a)[:180] for a in new_state["anomalies"][:10]],
            }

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
    with _AUDIT_CACHE_LOCK:
        _AUDIT_CACHE[eff_key] = new_state
        _AUDIT_CACHE.move_to_end(eff_key)
        while len(_AUDIT_CACHE) > _AUDIT_CACHE_MAX:
            _AUDIT_CACHE.popitem(last=False)
        _AUDIT_INCREMENTAL_STATS["rows_verified"] += len(all_rows)
        _AUDIT_INCREMENTAL_STATS["full_verifies"] += 1
    return {
        "verified": bool(new_state["verified"]),
        "entries": int(new_state["entries"]),
        "anomalies": [str(a)[:180] for a in new_state["anomalies"][:10]],
    }

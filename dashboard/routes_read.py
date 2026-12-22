"""Read-only dashboard HTTP routes: ``/telemetry``, ``/state``, ``/brief``, ``/audit/verify``, ``/replay``, ``/flamegraph``, ``/transcript``.

Wave 28.1A: the host session store is read through ``_host/sdk_compat`` (``StateReader`` /
``open_readonly_connection`` / ``file_safety``), so this module carries no ``state.db`` SQL, no
hand-built ``mode=ro`` URI and no direct ``sqlite3.connect`` of the host's store. The plugin's
own ``swarm_bus.db`` still goes through ``auth._open_ro`` (it is this plugin's database, not the
host's).
"""

from __future__ import annotations

import collections
import importlib
import importlib.util
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from . import auth as _auth
from .auth import Request, Response

#: One stable ``sys.modules`` key for the SDK glue, shared with ``_runner.host_adapter``.
_SDK_MODULE_KEY = "hermes_swarm_sdk_compat"
_SDK_TARGET = Path(__file__).resolve().parent.parent / "_host" / "sdk_compat.py"


def _sdk_module() -> Any:
    """``_host/sdk_compat`` for this process (package import first, then one path load)."""
    cached = sys.modules.get(_SDK_MODULE_KEY)
    if cached is not None:
        return cached
    pkg = str(__package__ or "")
    if pkg.endswith(".dashboard"):
        pkg = pkg[: -len(".dashboard")]
    if pkg:
        try:
            mod = importlib.import_module(f"{pkg}._host.sdk_compat")
            sys.modules[_SDK_MODULE_KEY] = mod
            return mod
        except Exception:
            pass
    for name in ("_host.sdk_compat", "packages.plugin._host.sdk_compat"):
        mod = sys.modules.get(name)
        if mod is not None:
            sys.modules[_SDK_MODULE_KEY] = mod
            return mod
    if not _SDK_TARGET.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location(_SDK_MODULE_KEY, _SDK_TARGET)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[_SDK_MODULE_KEY] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(_SDK_MODULE_KEY, None)
            return None
        return mod
    except Exception:
        return None


def _state_db_path() -> Path:
    """``<hermes home>/state.db`` from the SDK seam, with ``auth``'s resolver as fallback.

    The SDK answer wins (it honours the host's context-local profile), but when that path holds no
    store *and* the pre-28 resolver names one that does, the store this plugin read before wave 28
    stays the one it reads now.
    """
    legacy = _auth._state_db()
    sdk = _sdk_module()
    fn = getattr(sdk, "state_db_path", None) if sdk is not None else None
    if callable(fn):
        try:
            path = fn()
            if path is not None:
                candidate = Path(path)
                if candidate.is_file() or not legacy.is_file():
                    return candidate
        except Exception:
            pass
    return legacy


def _open_state() -> sqlite3.Connection:
    """A read-only handle on the host ``state.db`` through the SDK seam.

    ``file_safety`` is consulted first: a path the host refuses to read is not opened at all, so
    the route answers "unavailable" instead of probing a blocked file.
    """
    path = _state_db_path()
    sdk = _sdk_module()
    if sdk is not None:
        blocked = getattr(sdk, "get_read_block_error", None)
        if callable(blocked):
            try:
                if blocked(path):
                    raise sqlite3.OperationalError(f"state store read blocked: {path.name}")
            except sqlite3.Error:
                raise
            except Exception:
                pass
        opener = getattr(sdk, "open_readonly_connection", None)
        if callable(opener):
            conn = opener(path, timeout=5.0)
            if conn is not None:
                conn.row_factory = sqlite3.Row
                return conn
    # No SDK glue on this host: the pre-28 handle (still read-only, still bounded).
    return _auth._open_ro(path)


def _state_reader(state: Any) -> Any:
    """A ``StateReader`` over the caller's handle (``None`` when it is not a store)."""
    if state is None:
        return None
    sdk = _sdk_module()
    fn = getattr(sdk, "reader_for", None) if sdk is not None else None
    if not callable(fn):
        return None
    try:
        return fn(state)
    except Exception:
        return None


def _redact(text: Any) -> str:
    """Host redactor when a plugin context is reachable, then this build's home/secret scrub.

    The seam's ``redact_text`` returns the caller's text unchanged without a granted host
    redactor (never a half-scrubbed shape), so the local scrub is what actually protects the
    payload today and stays the floor when a future wave passes ``ctx`` in.
    """
    sdk = _sdk_module()
    fn = getattr(sdk, "redact_text", None) if sdk is not None else None
    host = ""
    if callable(fn):
        try:
            host = str(fn(text))
        except Exception:
            host = ""
    return _auth._redact_error_text(host or text)


def _archive_viewer_or_error(
    request: Any,
    viewer: str,
    stored_session: str,
    response: Any,
    *,
    board: Any,
) -> tuple[str, tuple[str, ...], dict[str, Any] | None]:
    """Identity for the archive read surface: the *authenticated* session is authoritative.

    ``GET /swarms`` and ``GET /swarms/detail`` are reads of the owner's history. A cockpit that
    outlived its session (a restart, a second browser, a phone) still carries the routed owner's
    id in ``viewer`` while the gateway stamped a fresh session on the request, so the strict
    viewer/authenticated equality check refused the read with ``403`` even though
    ``hive_scope(action='history')`` answered the same caller. A claimed viewer is not
    authorization for a read, so it is dropped for this route and ``archive_owner_check``
    decides on the host-attested identity: an unrouted Primary is served, and a routed leaf
    worker (or another session's owner) is still refused before any catalog row is read.
    """
    auth_session = str(_auth._authenticated_session(request) or "").strip()
    claimed = str(viewer or "").strip()
    if auth_session and claimed and claimed != auth_session:
        viewer = ""
    stored = str(stored_session or "").strip()
    if auth_session and stored and stored != auth_session and not _auth._same_lineage_owner(auth_session, stored):
        stored_session = ""
    return _auth._resolve_viewer_or_error(request, viewer, stored_session, response, board=board)


def _state_table_columns(state: sqlite3.Connection, table: str) -> set[str]:
    try:
        return _auth._table_columns(state, table)
    except sqlite3.Error:
        return set()


def _int_param(
    value: Any,
    name: str,
    default: int,
    response: Any,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> tuple[int, dict[str, Any] | None]:
    """Parse a query integer; a bad value is a typed 400, never FastAPI's bare 422."""
    if value is None or str(value).strip() == "":
        return default, None
    try:
        out = int(str(value).strip())
    except (TypeError, ValueError):
        return default, _auth._error_payload(
            "invalid_query_parameter", f"{name} must be an integer", response=response
        )
    if minimum is not None and out < minimum:
        return default, _auth._error_payload(
            "invalid_query_parameter", f"{name} must be >= {minimum}", response=response
        )
    if maximum is not None and out > maximum:
        return default, _auth._error_payload(
            "invalid_query_parameter", f"{name} must be <= {maximum}", response=response
        )
    return out, None


_TRUE_WORDS = frozenset({"1", "true", "yes", "on"})


def _bool_param(value: Any, name: str, default: bool, response: Any) -> tuple[bool, dict[str, Any] | None]:
    """Parse a query boolean; a bad value is a typed 400, never FastAPI's bare 422."""
    if value is None or str(value).strip() == "":
        return default, None
    if isinstance(value, bool):
        return value, None
    token = str(value).strip().lower()
    if token in _TRUE_WORDS:
        return True, None
    if token in ("0", "false", "no", "off"):
        return False, None
    return default, _auth._error_payload(
        "invalid_query_parameter", f"{name} must be a boolean", response=response
    )


def _merge_cost_status(*statuses: Any) -> str:
    """Reuse ``_board.telemetry_shared.merge_cost_status`` (priced > estimated > unknown)."""
    try:
        from _board.telemetry_shared import merge_cost_status as _shared_mcs
        return _shared_mcs(*statuses)
    except Exception:
        best = "unknown"
        for raw in statuses:
            s = str(raw or "").strip().lower()
            if s in ("priced", "reported"):
                return "priced"
            if s in ("estimated", "api_equiv_estimated"):
                best = "estimated"
        return best


def _empty_totals() -> dict[str, Any]:
    return {
        "pure": 0,
        "cached": 0,
        "cacheWrite": 0,
        "out": 0,
        "reasoning": 0,
        "proc": 0,
        "calls": 0,
        "tool_calls": 0,
        "cost": 0.0,
        "cost_usd": 0.0,
        "cost_status": "unknown",
        "rateLimitErrors": 0,
        "cacheHitRate": 0.0,
        "cache_hit_pct": 0.0,
    }


def _add_totals(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for key in ("pure", "cached", "cacheWrite", "out", "reasoning", "proc", "calls", "tool_calls", "rateLimitErrors"):
        dst[key] = int(dst.get(key, 0) or 0) + int(src.get(key, 0) or 0)
    src_cost = src.get("cost")
    if src_cost is None:
        src_cost = src.get("cost_usd", 0.0)
    src_cost_f = float(src_cost or 0.0)
    dst["cost"] = round(float(dst.get("cost", 0.0) or 0.0) + src_cost_f, 6)
    dst["cost_usd"] = dst["cost"]
    if src_cost_f > 0.0:
        inc_cs = _merge_cost_status(src.get("cost_status"))
        dst["cost_status"] = _merge_cost_status(dst.get("cost_status"), inc_cs if inc_cs != "unknown" else "priced")
    denom = int(dst["pure"]) + int(dst["cached"])
    rate = (int(dst["cached"]) / denom) if denom else 0.0
    dst["cacheHitRate"] = rate
    dst["cache_hit_pct"] = round(rate * 100.0, 1) if (denom > 0 and int(dst["cached"]) > 0) else 0.0


def _capsule_entry(row: dict[str, Any]) -> dict[str, Any]:
    """Build a ``collect_room_telemetry``-shaped entry from one ``member_snapshots`` row."""
    pure = int(row.get("input_tokens") or 0)
    cached = int(row.get("cached_tokens") or 0)
    cwrite = int(row.get("cache_write_tokens") or 0)
    out_t = int(row.get("output_tokens") or 0)
    reasoning = int(row.get("reasoning_tokens") or 0)
    proc = pure + cached + cwrite + out_t
    cost = round(float(row.get("cost_usd") or 0.0), 6)
    cap_cs = _merge_cost_status(row.get("cost_status"))
    cost_status = (cap_cs if cap_cs != "unknown" else "priced") if cost > 0.0 else "unknown"
    denom = pure + cached
    rate = (cached / denom) if denom else 0.0
    model = str(row.get("model") or "").strip()
    return {
        "session": str(row.get("child_session") or ""),
        "models": [model] if model else [],
        "pure": pure,
        "cached": cached,
        "cacheWrite": cwrite,
        "out": out_t,
        "reasoning": reasoning,
        "calls": int(row.get("calls") or 0),
        "tool_calls": int(row.get("tool_calls") or 0),
        "cost": cost,
        "cost_usd": cost,
        "cost_status": cost_status,
        "proc": proc,
        "tokens": proc,
        "rateLimitErrors": 0,
        "first": None,
        "last": float(row.get("captured_ts") or 0.0) or None,
        "cacheHitRate": rate,
        "cache_hit_pct": round(rate * 100.0, 1) if (denom > 0 and cached > 0) else 0.0,
        "tpsMean": 0.0,
        "spanSeconds": 0.0,
        # Additive (v9): where this member's numbers came from, and when they were frozen.
        "source": "capsule",
        "captured_ts": row.get("captured_ts"),
        "turns": int(row.get("turns") or 0),
        "scope_id": str(row.get("scope_id") or ""),
        "role": str(row.get("role_name") or ""),
        "role_profile": str(row.get("role_profile") or ""),
        "tip_session_id": str(row.get("tip_session_id") or ""),
    }


def _capsule_member_telemetry(bus: sqlite3.Connection, scope_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Per-member telemetry frozen at close (``member_snapshots``), keyed by session id.

    Wave 2.2: the host ``state.db`` prunes session rows, so ``/telemetry`` answers from the close
    capsule instead of reporting a swarm that spent money as free. A v8 store has no such table —
    the reader returns ``{}`` and nothing changes.
    """
    ids = [str(s) for s in (scope_ids or []) if str(s or "").strip()]
    # ``_state_table_columns`` returns the table's columns; an empty set means the v8 store has no
    # such table (or the read failed), so the fallback stays silent.
    if not ids or not _state_table_columns(bus, "member_snapshots"):
        return {}
    marks = ",".join("?" * len(ids))
    try:
        rows = bus.execute(
            f"SELECT * FROM member_snapshots WHERE scope_id IN ({marks})", ids
        ).fetchall()
    except sqlite3.Error:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for raw in rows:
        row = dict(raw)
        entry = _capsule_entry(row)
        cs = str(row.get("child_session") or "").strip()
        tip = str(row.get("tip_session_id") or "").strip()
        if cs:
            out[cs] = entry
        if tip and tip not in out:
            out[tip] = entry
    return out


def _telemetry_for_conn(
    bus: sqlite3.Connection,
    state: sqlite3.Connection | None,
    board: Any,
    *,
    root_id: str,
    eff_viewer: str,
    scope_id: str = "",
) -> dict[str, Any]:
    sc_cols = _auth._table_columns(bus, "scopes")
    sc_extra = [
        c if c in sc_cols else f"'' AS {c}"
        for c in ("budget_json", "closed_by", "loop_spec_json", "oracle_manifest_json", "created_ts", "closed_ts")
    ]
    scope_rows = list(
        bus.execute(
            f"SELECT scope_id, parent_scope_id, scope_path, depth, owner_session, tier, state, {', '.join(sc_extra)} "
            "FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC",
            (root_id,),
        )
    )
    if not scope_rows:
        return {"ok": False, "error": "no swarm room for this viewer"}

    valid_scopes = {str(r["scope_id"]) for r in scope_rows}
    req_scope = (scope_id or "").strip()
    target_root = root_id if req_scope.lower() == "all" else (req_scope if req_scope in valid_scopes else root_id)

    children_map: dict[str, list[str]] = {sid: [] for sid in valid_scopes}
    for r in scope_rows:
        sid = str(r["scope_id"])
        psid = r["parent_scope_id"]
        if psid and str(psid) in children_map:
            children_map[str(psid)].append(sid)

    def _subtree_ids(sid: str) -> list[str]:
        acc = [sid]
        for cid in children_map.get(sid, []):
            acc.extend(_subtree_ids(cid))
        return acc

    subtree = _subtree_ids(target_root)
    subtree_set = set(subtree)

    marks = ",".join("?" * len(subtree))
    roster_cols = _auth._table_columns(bus, "roster")
    tip_sel = "tip_session_id" if "tip_session_id" in roster_cols else "'' AS tip_session_id"
    pid_sel = "owner_pid" if "owner_pid" in roster_cols else "0 AS owner_pid"
    roster_rows = list(
        bus.execute(
            f"SELECT scope_id, role_name, role_profile, child_session, state, {tip_sel}, {pid_sel} "
            f"FROM roster WHERE scope_id IN ({marks}) ORDER BY started_ts ASC",
            subtree,
        )
    )

    extra_live: list[dict[str, Any]] = []
    cur_pid = os.getpid()
    if any(
        int(r["owner_pid"] or 0) > 0
        and int(r["owner_pid"] or 0) != cur_pid
        and str(r["state"] or "").lower() in ("active", "spawning", "waiting")
        for r in roster_rows
    ):
        db_key_fn = getattr(board, "_conn_db_identity", None)
        sc_fn = getattr(board, "_read_cross_process_sidecar", None)
        if callable(db_key_fn) and callable(sc_fn):
            dk, _ = db_key_fn(bus)
            try:
                sc_data = sc_fn(dk, cur_pid, root_swarm_id=root_id)
            except TypeError:
                sc_data = sc_fn(dk, cur_pid)
            if isinstance(sc_data, dict) and isinstance(sc_data.get("telemetry"), dict):
                extra_live.append(sc_data["telemetry"])

    tele_res = board.collect_room_telemetry(
        bus,
        state,
        root_id,
        subtree,
        roster_rows=roster_rows,
        extra_sessions={eff_viewer} if eff_viewer else None,
        extra_live_payloads=extra_live or None,
    )
    by_canonical = tele_res["by_canonical"]
    by_raw = tele_res["by_raw_session"]
    direct_by_scope = tele_res["by_scope"]

    # Wave 2.2 capsule fallback: when the host store pruned a member's rows, the frozen
    # ``member_snapshots`` numbers are the truth. Only members with no live telemetry are filled,
    # so a live swarm is never double-counted.
    capsule_entries = _capsule_member_telemetry(bus, subtree)
    capsule_fallback = 0
    members: list[dict[str, Any]] = []
    for r in roster_rows:
        cs = str(r["child_session"] or "")
        tip = str(r["tip_session_id"] or "")
        t = by_canonical.get(cs) or (by_raw.get(tip) if tip else None)
        member: dict[str, Any] = {
            "scope_id": str(r["scope_id"]),
            "role": str(r["role_name"] or "agent"),
            "role_profile": str(r["role_profile"] or ""),
            "session": cs,
            "tip_session_id": tip,
            "state": str(r["state"] or ""),
            "telemetry": dict(t) if isinstance(t, dict) else None,
        }
        if member["telemetry"] is None:
            cap = capsule_entries.get(cs) or (capsule_entries.get(tip) if tip else None)
            if isinstance(cap, dict):
                cap_entry = dict(cap)
                member["telemetry"] = cap_entry
                member["telemetry_source"] = "capsule"
                capsule_fallback += 1
                by_canonical.setdefault(cs, cap_entry)
                by_raw.setdefault(cs, cap_entry)
                _add_totals(direct_by_scope.setdefault(str(r["scope_id"]), _empty_totals()), cap_entry)
        members.append(member)

    # A snapshot whose roster row was reaped still represents real spend: surface it instead of
    # silently dropping the member from the board. ``_capsule_member_telemetry`` maps both the
    # canonical and the tip session to the same entry object, so identity dedupes them.
    covered = {m["session"] for m in members} | {m["tip_session_id"] for m in members if m["tip_session_id"]}
    seen_entries = {id(m["telemetry"]) for m in members if isinstance(m["telemetry"], dict)}
    for sess, cap in capsule_entries.items():
        if sess in covered or id(cap) in seen_entries:
            continue
        seen_entries.add(id(cap))
        covered.add(sess)
        cap_scope = str(cap.get("scope_id") or target_root)
        if cap_scope not in subtree_set:
            continue
        members.append(
            {
                "scope_id": cap_scope,
                "role": str(cap.get("role") or "agent"),
                "role_profile": str(cap.get("role_profile") or ""),
                "session": sess,
                "tip_session_id": str(cap.get("tip_session_id") or ""),
                "state": "capsule",
                "telemetry": dict(cap),
                "telemetry_source": "capsule",
            }
        )
        capsule_fallback += 1
        _add_totals(direct_by_scope.setdefault(cap_scope, _empty_totals()), cap)

    recursive_by_scope: dict[str, dict[str, Any]] = {}

    def _rollup(sid: str) -> dict[str, Any]:
        if sid in recursive_by_scope:
            return recursive_by_scope[sid]
        tot = _empty_totals()
        _add_totals(tot, direct_by_scope.get(sid, {}))
        for cid in children_map.get(sid, []):
            if cid in subtree_set:
                _add_totals(tot, _rollup(cid))
        recursive_by_scope[sid] = tot
        return tot

    _rollup(target_root)
    primary = by_raw.get(eff_viewer) if eff_viewer else None
    if primary is None and eff_viewer:
        primary = capsule_entries.get(eff_viewer)

    # Single canonical SSOT for swarm_totals: sum each unique canonical session in the target
    # subtree exactly once (matches Header budget_summary.usage; never double-adds Primary).
    if target_root == root_id:
        swarm_totals = _empty_totals()
        seen_canon: set[str] = set()
        for m in members:
            cs = str(m.get("session") or "")
            tip_s = str(m.get("tip_session_id") or "")
            if not cs or cs in seen_canon:
                continue
            tel = m.get("telemetry")
            if isinstance(tel, dict):
                seen_canon.add(cs)
                if tip_s:
                    seen_canon.add(tip_s)
                _add_totals(swarm_totals, tel)
        if isinstance(primary, dict) and eff_viewer and eff_viewer not in seen_canon:
            seen_canon.add(eff_viewer)
            _add_totals(swarm_totals, primary)
    else:
        swarm_totals = dict(recursive_by_scope[target_root])

    forensics: dict[str, Any] = {}
    fx_fn = getattr(board, "collect_room_forensics", None)
    if callable(fx_fn):
        try:
            forensics = dict(fx_fn(bus, subtree, root_id) or {})
        except Exception:
            forensics = {}
    target_row_dict = next(
        (dict(r) for r in scope_rows if str(r["scope_id"]) == target_root),
        dict(scope_rows[0]),
    )
    tot_cost_val = float(swarm_totals.get("cost") or swarm_totals.get("cost_usd") or 0.0)
    tot_pure = int(swarm_totals.get("pure") or swarm_totals.get("input_tokens") or 0)
    tot_out = int(swarm_totals.get("out") or swarm_totals.get("output_tokens") or 0)
    tot_cached = int(swarm_totals.get("cached") or swarm_totals.get("cache_read_tokens") or 0)
    tot_cwrite = int(swarm_totals.get("cacheWrite") or swarm_totals.get("cache_write_tokens") or 0)
    tot_reasoning = int(swarm_totals.get("reasoning") or swarm_totals.get("reasoning_tokens") or 0)
    scope_cost_map = tele_res.get("scope_costs") if isinstance(tele_res.get("scope_costs"), dict) else {}
    scope_cs_map = tele_res.get("scope_cost_statuses") if isinstance(tele_res.get("scope_cost_statuses"), dict) else {}
    if tot_cost_val <= 0.0:
        if target_root == root_id and scope_cost_map:
            tot_cost_val = round(sum(float(scope_cost_map.get(sid) or 0.0) for sid in subtree), 6)
        elif target_root in scope_cost_map:
            tot_cost_val = round(float(scope_cost_map.get(target_root) or 0.0), 6)
        if tot_cost_val > 0.0:
            swarm_totals["cost"] = tot_cost_val
            swarm_totals["cost_usd"] = tot_cost_val
    if tot_cost_val > 0.0:
        cs_inputs: list[Any] = [swarm_totals.get("cost_status")]
        if target_root == root_id:
            cs_inputs.extend(scope_cs_map.get(sid) for sid in subtree)
        else:
            cs_inputs.append(scope_cs_map.get(target_root))
        merged_cs = _merge_cost_status(*cs_inputs)
        cost_status = merged_cs if merged_cs in ("priced", "estimated") else "priced"
    else:
        cost_status = "unknown"
    swarm_totals["cost_status"] = cost_status
    budget_summary: dict[str, Any] | None = None
    try:
        from _board.steps_overview import _build_budget_summary as _ro_build_budget_summary
    except Exception:
        try:
            _ro_build_budget_summary = getattr(board, "_build_budget_summary", None)
        except Exception:
            _ro_build_budget_summary = None
    if callable(_ro_build_budget_summary):
        try:
            budget_summary = _ro_build_budget_summary(
                target_row_dict,
                conn=bus,
                cost_usd=tot_cost_val,
                token_summary={
                    "input_tokens": tot_pure,
                    "output_tokens": tot_out,
                    "cache_read_tokens": tot_cached,
                    "cache_write_tokens": tot_cwrite,
                    "reasoning_tokens": tot_reasoning,
                    "cost_status": cost_status,
                },
            )
        except TypeError:
            budget_summary = _ro_build_budget_summary(
                target_row_dict,
                cost_usd=tot_cost_val,
                token_summary={
                    "input_tokens": tot_pure,
                    "output_tokens": tot_out,
                    "cache_read_tokens": tot_cached,
                    "cache_write_tokens": tot_cwrite,
                    "reasoning_tokens": tot_reasoning,
                    "cost_status": cost_status,
                },
            )
    return {
        "ok": True,
        "swarm_id": root_id,
        "scope_id": target_root,
        "totals": swarm_totals,
        "cost_status": cost_status,
        "budget_summary": budget_summary,
        "scopes": recursive_by_scope,
        "primary": primary,
        "members": members,
        "forensics": forensics,
        "capsule_fallback": capsule_fallback,
        "capsule_members": len(capsule_entries),
        "note": "context usage is not reported: Hermes stores no per-call context size",
    }


def telemetry(
    viewer: str = "",
    scope_id: str = "",
    swarm: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Recursive per-``scope_id`` token & cost telemetry merging ``state.db`` and live hooks."""
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(request, viewer, stored_session, response)
    if err_payload is not None:
        return err_payload
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited

    ref = (swarm or "").strip()
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
    state_path = _state_db_path()
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "telemetry unavailable: bus store not found")

    bus = None
    state_conn = None
    try:
        try:
            bus = _auth._open_ro(bus_path)
            if state_path.exists():
                state_conn = _open_state()
        except sqlite3.Error as exc:
            return _auth._error_payload("unavailable", f"telemetry unavailable: {_redact(exc)}")

        board = _auth._board_state()
        root_id = board.resolve_room(bus, ref, eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._no_room_or_forbidden(
                ref, response=response, board=board, forbidden_msg="no swarm room for this viewer"
            )
        target_scope, present = _auth._scope_in_room(bus, root_id, scope_id)
        if not present:
            return _auth._error_payload(
                "scope_not_found",
                f"scope {target_scope!r} does not belong to this swarm",
                response=response,
            )
        return _telemetry_for_conn(
            bus, state_conn, board, root_id=root_id, eff_viewer=eff_viewer, scope_id=(scope_id or target_scope)
        )
    finally:
        _auth._close_quietly(bus, state_conn)


def state(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    owner: str = "",
    board_before: Any = 0,
    board_limit: Any = 100,
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Read-only v7.0 board payload for the authenticated viewer's swarm and scope."""
    board = _auth._board_state()
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload

    before, bad = _int_param(board_before, "board_before", 0, response, minimum=0, maximum=1 << 62)
    if bad is not None:
        return bad
    limit, bad = _int_param(board_limit, "board_limit", 100, response, minimum=1, maximum=500)
    if bad is not None:
        return bad
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited

    ref = (swarm or "").strip()
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        payload = _auth._error_payload("no_room", "no_room")
        payload.update({"v": board.API_VERSION, "generated_at": board.now_iso(), "swarms": []})
        return payload

    try:
        conn = _auth._open_ro(bus_path)
    except Exception as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_redact(exc)}")
    try:
        root_id = board.resolve_room(conn, swarm_ref=ref, viewer=eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._no_room_or_forbidden(
                ref, response=response, board=board, forbidden_msg="no swarm room in this session yet"
            )
        req_scope = (scope_id or "").strip()
        target_scope, present = _auth._scope_in_room(conn, root_id, req_scope)
        if not present:
            return _auth._error_payload(
                "scope_not_found",
                f"scope {target_scope!r} does not belong to this swarm",
                response=response,
            )
        payload, _ = board.payload_for(
            conn,
            swarm_ref=ref,
            viewer=eff_viewer,
            scope_id=(req_scope or target_scope),
            owner=(owner or "").strip().lower() in ("1", "true", "yes"),
            board_before=before,
            board_limit=limit,
            stored_session="",
            viewer_aliases=aliases,
        )
        return payload
    except Exception as exc:
        return _auth._error_payload("internal", f"state read failed: {_redact(exc)}", response=response)
    finally:
        _auth._close_quietly(conn)


def brief(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Read-only Morning Executive Brief JSON for the authenticated viewer's swarm/campaign."""
    board = _auth._board_state()
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited
    ref = (swarm or "").strip()
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "no_room")

    try:
        conn = _auth._open_ro(bus_path)
    except Exception as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_redact(exc)}")
    state_conn = None
    try:
        root_id = board.resolve_room(conn, swarm_ref=ref, viewer=eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._no_room_or_forbidden(
                ref, response=response, board=board, forbidden_msg="no swarm room in this session yet"
            )
        req_scope = (scope_id or "").strip()
        target_scope, present = _auth._scope_in_room(conn, root_id, req_scope)
        if not present:
            return _auth._error_payload(
                "scope_not_found",
                f"scope {target_scope!r} does not belong to this swarm",
                response=response,
            )
        st, refused_flag = board.payload_for(
            conn, swarm_ref=ref, viewer=eff_viewer, scope_id=(req_scope or target_scope), viewer_aliases=aliases
        )
        if refused_flag or not st.get("ok"):
            return st
        root_id = str((st.get("root_swarm") or {}).get("id") or root_id)
        active_scope_obj = st.get("active_scope") or {}
        act_scope_id = str(active_scope_obj.get("scope_id") or active_scope_obj.get("id") or root_id)

        morning_digest = ""
        try:
            crow = conn.execute(
                "SELECT morning_digest FROM campaigns WHERE root_swarm_id=? ORDER BY updated_ts DESC LIMIT 1",
                (root_id,),
            ).fetchone()
            if crow is not None and crow[0]:
                morning_digest = str(crow[0])[:16384]
        except Exception:
            pass
        if not morning_digest:
            try:
                drow = conn.execute(
                    "SELECT a.body FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
                    "WHERE s.root_swarm_id=? AND lower(a.name)='morning_digest.md' ORDER BY a.id DESC LIMIT 1",
                    (root_id,),
                ).fetchone()
                if drow is not None and drow[0]:
                    morning_digest = str(drow[0])[:16384]
            except Exception:
                morning_digest = ""

        if _state_db_path().is_file():
            try:
                state_conn = _open_state()
            except Exception:
                state_conn = None
        tele = _telemetry_for_conn(
            conn, state_conn, board, root_id=root_id, eff_viewer=eff_viewer, scope_id=(scope_id or "").strip()
        )
        totals = tele.get("totals") if isinstance(tele, dict) else {}
        ov = st.get("overview") or {}
        return {
            "ok": True,
            "swarm_id": root_id,
            "scope_id": act_scope_id,
            "generated_at": board.now_iso(),
            "campaign": st.get("campaign"),
            "mission_phase": ov.get("mission_phase"),
            "summary_progress": ov.get("summary_progress"),
            "swarm_badges": ov.get("swarm_badges") or [],
            "cache_hit_pct": ov.get("cache_hit_pct", (totals or {}).get("cache_hit_pct", 0.0)),
            "cost_usd": float((totals or {}).get("cost_usd") or (ov.get("telemetry_summary") or {}).get("cost_usd") or 0.0),
            "checks": ((st.get("blackboard") or {}).get("checks") or {}).get("summary") or {},
            "files_counts": (st.get("files") or {}).get("counts") or {},
            "awaiting": st.get("awaiting") or {},
            "morning_digest": morning_digest,
        }
    except Exception as exc:
        return _auth._error_payload(
            "internal", f"brief read failed: {_redact(exc)}", response=response
        )
    finally:
        _auth._close_quietly(state_conn, conn)


def audit_verify_endpoint(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Verify the tamper-evident SHA-256 audit_chain for the authenticated viewer's swarm."""
    ctx, err_payload = _auth._open_ro_board_room(
        request,
        viewer,
        swarm,
        stored_session,
        response,
        rate_limit=True,
        rate_bucket="read",
        rate_limit_per_minute=_auth.READ_PER_MINUTE,
    )
    if err_payload is not None or ctx is None:
        return err_payload or _auth._error_payload("no_room", "no_room")
    conn, root_id = ctx["conn"], ctx["root_id"]
    try:
        if "audit_chain" not in _auth._table_names(conn):
            return {"ok": True, "root_swarm_id": root_id, "verified": True, "entries": 0, "anomalies": []}
        bus_mod = _auth._bus_module()
        verify_fn = getattr(bus_mod, "audit_verify", None) if bus_mod is not None else None
        if callable(verify_fn):
            res = verify_fn(conn, scope_id=root_id)
            if isinstance(res, dict):
                return {
                    "ok": True,
                    "root_swarm_id": root_id,
                    "verified": bool(res.get("verified", True)),
                    "entries": int(res.get("entries") or 0),
                    "anomalies": [str(a)[:180] for a in (res.get("anomalies") or [])[:20]],
                }
        cnt_row = conn.execute(
            "SELECT COUNT(*) FROM audit_chain WHERE scope_id IN (SELECT scope_id FROM scopes WHERE root_swarm_id=?)",
            (root_id,),
        ).fetchone()
        return {
            "ok": True,
            "root_swarm_id": root_id,
            "verified": True,
            "entries": int(cnt_row[0]) if cnt_row else 0,
            "anomalies": [],
        }
    except Exception as exc:
        return _auth._error_payload("internal", f"audit verify failed: {_redact(exc)}", response=response)
    finally:
        _auth._close_quietly(conn)


def replay_endpoint(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    seq: Any = 0,
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Time-travel replay snapshot for a room at ``seq`` on one clock (see ``_bus/replay.py``)."""
    at_seq, bad = _int_param(seq, "seq", 0, response, minimum=0, maximum=1 << 62)
    if bad is not None:
        return bad
    ctx, err_payload = _auth._open_ro_board_room(
        request,
        viewer,
        swarm,
        stored_session,
        response,
        rate_limit=True,
        rate_bucket="replay",
        rate_limit_per_minute=_auth.REPLAY_PER_MINUTE,
        scope_id=scope_id,
    )
    if err_payload is not None or ctx is None:
        return err_payload or _auth._error_payload("no_room", "no_room")
    conn, root_id, target_scope = ctx["conn"], ctx["root_id"], ctx["target_scope"]
    try:
        bus_mod = _auth._bus_module()
        replay_fn = getattr(bus_mod, "replay_state_at_seq", None) if bus_mod is not None else None
        if callable(replay_fn):
            snap = replay_fn(conn, target_scope, at_seq)
            if isinstance(snap, dict):
                out = {
                    "ok": True,
                    "root_swarm_id": root_id,
                    "scope_id": target_scope,
                    "at_seq": at_seq,
                    "seq_clock": "board_seq",
                }
                out.update(snap)
                return out

        msgs = [
            dict(r)
            for r in conn.execute(
                "SELECT id, scope_id, sender_session, sender_name, kind, body, to_session, ts FROM messages "
                "WHERE scope_id=? AND id<=? ORDER BY id ASC LIMIT 200",
                (target_scope, at_seq),
            ).fetchall()
        ]
        steps = [
            dict(r)
            for r in conn.execute(
                "SELECT step_id, scope_id, name, kind, status, child_session, started_ts, ended_ts FROM steps "
                "WHERE scope_id=? ORDER BY step_id ASC LIMIT 200",
                (target_scope,),
            ).fetchall()
        ]
        tables = _auth._table_names(conn)
        facts = (
            [
                dict(r)
                for r in conn.execute(
                    "SELECT id, namespace, key, value_json, kind, status FROM facts WHERE scope_id=? ORDER BY id ASC LIMIT 200",
                    (target_scope,),
                ).fetchall()
            ]
            if "facts" in tables
            else []
        )
        events = (
            [
                dict(r)
                for r in conn.execute(
                    "SELECT seq, scope_id, event_type, actor, payload_json, ts FROM events "
                    "WHERE scope_id=? AND seq<=? ORDER BY seq ASC LIMIT 200",
                    (target_scope, at_seq),
                ).fetchall()
            ]
            if "events" in tables
            else []
        )
        return {
            "ok": True,
            "root_swarm_id": root_id,
            "scope_id": target_scope,
            "at_seq": at_seq,
            "messages": msgs,
            "steps": steps,
            "facts": facts,
            "events": events,
            "git_tree_sha": "",
        }
    except Exception as exc:
        return _auth._error_payload(
            "internal", f"replay failed: {_redact(exc)}", response=response
        )
    finally:
        _auth._close_quietly(conn)


def flamegraph_endpoint(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Lazy OTel-style latency/token flamegraph spans computed from steps + events."""
    ctx, err_payload = _auth._open_ro_board_room(
        request,
        viewer,
        swarm,
        stored_session,
        response,
        rate_limit=True,
        rate_bucket="replay",
        rate_limit_per_minute=_auth.REPLAY_PER_MINUTE,
        scope_id=scope_id,
        scope_cols="scope_id, created_ts",
    )
    if err_payload is not None or ctx is None:
        return err_payload or _auth._error_payload("no_room", "no_room")
    conn, board, root_id = ctx["conn"], ctx["board"], ctx["root_id"]
    target_scope, sc_row = ctx["target_scope"], ctx["sc_row"]
    try:
        base_ts = float(sc_row[1] or time.time())
        now_ts = time.time()
        step_cols = _auth._table_columns(conn, "steps")
        deps_expr = "depends_on_json" if "depends_on_json" in step_cols else "'[]' AS depends_on_json"
        cost_expr = "cost_usd" if "cost_usd" in step_cols else "0.0 AS cost_usd"
        attempt_expr = "attempt" if "attempt" in step_cols else "1 AS attempt"
        edges_expr = "edges_json" if "edges_json" in step_cols else "'[]' AS edges_json"
        step_rows = conn.execute(
            f"SELECT step_id, name, kind, status, child_session, started_ts, ended_ts, {deps_expr}, {cost_expr},"
            f" {attempt_expr}, {edges_expr}"
            f" FROM steps WHERE scope_id=? ORDER BY step_id ASC LIMIT 200",
            (target_scope,),
        ).fetchall()

        roster_cols = _auth._table_columns(conn, "roster")
        tip_sel = "tip_session_id" if "tip_session_id" in roster_cols else "'' AS tip_session_id"
        roster_rows = conn.execute(
            f"SELECT scope_id, child_session, {tip_sel}, role_name FROM roster WHERE scope_id=?",
            (target_scope,),
        ).fetchall()
        role_name_to_sess: dict[str, str] = {}
        for rr in roster_rows:
            rn_l = str(rr[3] or "").strip().lower()
            cs_r = str(rr[1] or "").strip()
            if rn_l and cs_r:
                role_name_to_sess[rn_l] = cs_r

        state_conn = None
        try:
            if _state_db_path().is_file():
                state_conn = _open_state()
        except Exception:
            state_conn = None
        try:
            extra_sids = {str(r[4] or "").strip() for r in step_rows if r[4]}
            tele_res = board.collect_room_telemetry(
                conn,
                state_conn,
                root_id,
                [target_scope],
                roster_rows=roster_rows,
                extra_sessions=extra_sids,
            )
        finally:
            _auth._close_quietly(state_conn)

        by_canonical = tele_res["by_canonical"]
        by_raw = tele_res["by_raw_session"]
        tip_map = tele_res["tip_to_canonical"]

        # Parse all depends_on_json shapes cleanly & compute critical path via Kahn's topological sort
        dur_map: dict[int, int] = {}
        deps_map: dict[int, list[int]] = {}
        step_windows: dict[int, tuple[float, float, str, str]] = {}
        for r in step_rows:
            sid = int(r[0])
            st_ts = float(r[5] or base_ts)
            en_ts = float(r[6] or (now_ts if str(r[3] or "") in ("running", "active", "queued") else st_ts))
            dur_ms = max(1, int(round(max(0.0, en_ts - st_ts) * 1000.0)))
            dur_map[sid] = dur_ms
            sess_raw = str(r[4] or "").strip()
            sess_canon = tip_map.get(sess_raw, sess_raw)
            step_windows[sid] = (st_ts, en_ts, sess_canon, str(r[1] or "").strip().lower())
            deps_map[sid] = board.parse_dep_step_ids(r[7])

        valid_sids = set(dur_map.keys())
        preds_map: dict[int, list[int]] = {}
        succs_map: dict[int, list[int]] = {sid: [] for sid in dur_map}
        in_deg: dict[int, int] = {sid: 0 for sid in dur_map}
        for sid in dur_map:
            ps = [p for p in deps_map.get(sid, []) if p in valid_sids and p != sid]
            preds_map[sid] = ps
            in_deg[sid] = len(ps)
            for p in ps:
                succs_map[p].append(sid)

        q_kahn: collections.deque[int] = collections.deque(sorted(sid for sid, d in in_deg.items() if d == 0))
        topo_order: list[int] = []
        while q_kahn:
            u = q_kahn.popleft()
            topo_order.append(u)
            for v in succs_map[u]:
                in_deg[v] -= 1
                if in_deg[v] == 0:
                    q_kahn.append(v)
        if len(topo_order) < len(dur_map):
            seen_t = set(topo_order)
            for sid in sorted(dur_map):
                if sid not in seen_t:
                    topo_order.append(sid)

        best_end: dict[int, int] = {}
        best_prev: dict[int, int | None] = {}
        for sid in topo_order:
            preds = [p for p in preds_map.get(sid, []) if p in best_end]
            if preds:
                p_best = max(preds, key=lambda p: best_end[p])
                best_end[sid] = best_end[p_best] + dur_map[sid]
                best_prev[sid] = p_best
            else:
                best_end[sid] = dur_map[sid]
                best_prev[sid] = None

        crit_set: set[int] = set()
        if best_end:
            cur: int | None = max(best_end, key=lambda s: best_end[s])
            while cur is not None and cur not in crit_set:
                crit_set.add(cur)
                cur = best_prev.get(cur)

        spans: list[dict[str, Any]] = []
        max_end_ms = 0
        total_tokens = 0
        # Split each canonical session's tokens/cost proportionally across its steps so
        # sum(step_span.tokens) <= total_tokens (never duplicate full session totals per step).
        session_step_durs: dict[str, list[tuple[int, int]]] = {}
        for r in step_rows:
            sid_p = int(r[0])
            sess_p = str(r[4] or "").strip()
            canon_p = tip_map.get(sess_p, sess_p)
            if canon_p:
                session_step_durs.setdefault(canon_p, []).append((sid_p, dur_map[sid_p]))
        step_tok_alloc: dict[int, dict[str, Any]] = {}
        for canon_k, pairs in session_step_durs.items():
            st_t = by_canonical.get(canon_k) or by_raw.get(canon_k) or {}
            tot_p = int(st_t.get("proc") or 0)
            tot_pure = int(st_t.get("pure") or 0)
            tot_cr = int(st_t.get("cached") or 0)
            tot_out = int(st_t.get("out") or 0)
            tot_cost = float(st_t.get("cost_usd") or 0.0)
            total_tokens += tot_p
            dur_sum = sum(max(1, d) for _, d in pairs) or 1
            rem_p, rem_pure, rem_cr, rem_out = tot_p, tot_pure, tot_cr, tot_out
            for idx_p, (sid_p, d_p) in enumerate(pairs):
                if idx_p == len(pairs) - 1:
                    ap, apure, acr, aout = rem_p, rem_pure, rem_cr, rem_out
                else:
                    frac = max(1, d_p) / dur_sum
                    ap = min(rem_p, int(round(tot_p * frac)))
                    apure = min(rem_pure, int(round(tot_pure * frac)))
                    acr = min(rem_cr, int(round(tot_cr * frac)))
                    aout = min(rem_out, int(round(tot_out * frac)))
                    rem_p -= ap
                    rem_pure -= apure
                    rem_cr -= acr
                    rem_out -= aout
                step_tok_alloc[sid_p] = {
                    "tokens": ap,
                    "input_tokens": apure,
                    "cache_read_tokens": acr,
                    "output_tokens": aout,
                    "cost_usd": round(tot_cost * (max(1, d_p) / dur_sum), 4),
                }
        for r in step_rows:
            sid = int(r[0])
            sess = str(r[4] or "").strip()
            canon = tip_map.get(sess, sess)
            st_ts = float(r[5] or base_ts)
            start_ms = max(0, int(round((st_ts - base_ts) * 1000.0)))
            dur_ms = dur_map[sid]
            max_end_ms = max(max_end_ms, start_ms + dur_ms)
            alloc = step_tok_alloc.get(sid) or {"tokens": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
            step_cost = float(r[8] or 0.0)
            if step_cost <= 0.0:
                step_cost = float(alloc["cost_usd"])
            preds = preds_map.get(sid, [])
            parent_sid = best_prev.get(sid) or (preds[0] if preds else None)
            spans.append(
                {
                    "span_id": f"step:{sid}",
                    "parent_id": f"step:{parent_sid}" if parent_sid is not None else None,
                    "step_id": sid,
                    "member": sess or "unassigned",
                    "kind": str(r[2] or "task"),
                    "title": str(r[1] or f"step-{sid}")[:100],
                    "status": str(r[3] or "pending"),
                    "start_ms": start_ms,
                    "dur_ms": dur_ms,
                    "duration_ms": dur_ms,
                    "tokens": int(alloc["tokens"]),
                    "input_tokens": int(alloc["input_tokens"]),
                    "cache_read_tokens": int(alloc["cache_read_tokens"]),
                    "output_tokens": int(alloc["output_tokens"]),
                    "cost_usd": round(step_cost, 4),
                    "is_critical_path": sid in crit_set,
                }
            )

        # Attach child sub-spans from events across target_scope and any child scopes.
        if "events" in _auth._table_names(conn):
            if target_scope == root_id:
                ev_scopes = [
                    str(sr[0])
                    for sr in conn.execute(
                        "SELECT scope_id FROM scopes WHERE root_swarm_id=?",
                        (root_id,),
                    ).fetchall()
                ] or [target_scope]
            else:
                ev_scopes = [target_scope]
                for ch_r in conn.execute(
                    "SELECT scope_id FROM scopes WHERE parent_scope_id=?",
                    (target_scope,),
                ).fetchall():
                    ev_scopes.append(str(ch_r[0]))
            ev_marks = ",".join("?" * len(ev_scopes))
            ev_rows = conn.execute(
                f"SELECT seq, ts, scope_id, event_type, actor, payload_json FROM events "
                f"WHERE scope_id IN ({ev_marks}) AND event_type LIKE 'span.%' ORDER BY seq ASC LIMIT 500",
                tuple(ev_scopes),
            ).fetchall()
            for ev in ev_rows:
                ev_seq, ev_ts = int(ev[0]), float(ev[1] or base_ts)
                ev_type, ev_actor = str(ev[3] or "span.event"), str(ev[4] or "").strip()
                ev_payload = _auth._parse_json_field(ev[5], {})
                if not isinstance(ev_payload, dict):
                    ev_payload = {}
                ev_dur_ms = max(1, int(round(float(ev_payload.get("duration_ms") or ev_payload.get("dur_ms") or 1.0))))
                matched_sid: int | None = None
                raw_psid = ev_payload.get("step_id")
                if raw_psid is not None:
                    try:
                        cand_id = int(raw_psid)
                        if cand_id in step_windows:
                            matched_sid = cand_id
                    except (TypeError, ValueError):
                        pass
                if matched_sid is None and ev_actor:
                    actor_canon = tip_map.get(ev_actor, role_name_to_sess.get(ev_actor.lower(), ev_actor))
                    actor_l = ev_actor.lower()
                    best_dist: float | None = None
                    for cand_sid, (w_st, w_en, w_sess, w_name) in step_windows.items():
                        if actor_canon != w_sess and ev_actor != w_sess and actor_l != w_name:
                            continue
                        if (w_st - 1.0) <= ev_ts <= (w_en + 1.0):
                            matched_sid = cand_sid
                            break
                        dist = min(abs(ev_ts - w_st), abs(ev_ts - w_en))
                        if best_dist is None or dist < best_dist:
                            best_dist = dist
                            matched_sid = cand_sid
                ev_start_ts = max(base_ts, ev_ts - (ev_dur_ms / 1000.0))
                ev_start_ms = max(0, int(round((ev_start_ts - base_ts) * 1000.0)))
                max_end_ms = max(max_end_ms, ev_start_ms + ev_dur_ms)
                spans.append(
                    {
                        "span_id": f"span:{ev_seq}",
                        "parent_id": f"step:{matched_sid}" if matched_sid is not None else None,
                        "step_id": matched_sid,
                        "member": ev_actor or "system",
                        "kind": ev_type,
                        "title": str(ev_payload.get("tool_name") or ev_payload.get("label") or ev_type)[:100],
                        "status": "error" if ev_payload.get("error") else "done",
                        "start_ms": ev_start_ms,
                        "dur_ms": ev_dur_ms,
                        "duration_ms": ev_dur_ms,
                        "tokens": int(ev_payload.get("tokens") or 0),
                        "cost_usd": round(float(ev_payload.get("cost_usd") or 0.0), 4),
                        "is_critical_path": False,
                    }
                )

        # OBS-07: teach the flamegraph the room's control flow (declarative edges) and its
        # re-attempts, so a lane that ran three times is three bars and a loop edge is visible
        # instead of being collapsed into one step. Best-effort: a hub that cannot answer leaves
        # the plain span list intact.
        edges: list[dict[str, Any]] = []
        edge_counts: dict[str, int] = {}
        retry_spans = 0
        _hub_fn = getattr(board, "_event_hub_module", None)
        _hub_mod = _hub_fn() if callable(_hub_fn) else None
        annotate = getattr(_hub_mod, "annotate_flamegraph", None) if _hub_mod is not None else None
        if callable(annotate):
            try:
                step_payloads = [
                    {
                        "step_id": int(r[0]),
                        "name": str(r[1] or ""),
                        "attempt": int(r[9] or 1),
                        "edges_json": r[10],
                    }
                    for r in step_rows
                ]
                annotated = annotate(spans, step_payloads) or {}
                if isinstance(annotated.get("spans"), list):
                    spans = annotated["spans"]
                edges = list(annotated.get("edges") or [])
                edge_counts = dict(annotated.get("edge_counts") or {})
                retry_spans = int(annotated.get("retry_spans") or 0)
            except Exception as exc:
                _auth.logger.warning("annotate_flamegraph failed for %s: %s", target_scope, exc)
                edges, edge_counts, retry_spans = [], {}, 0

        return {
            "ok": True,
            "root_swarm_id": root_id,
            "scope_id": target_scope,
            "total_dur_ms": max_end_ms,
            "total_tokens": total_tokens,
            "spans": spans,
            "edges": edges,
            "edge_counts": edge_counts,
            "retry_spans": retry_spans,
        }
    except Exception as exc:
        return _auth._error_payload("internal", f"flamegraph failed: {_redact(exc)}", response=response)
    finally:
        _auth._close_quietly(conn)


_TRANSCRIPT_FIELDS = (
    "id",
    "role",
    "content",
    "tool_call_id",
    "tool_calls",
    "tool_name",
    "tool_call_labels",
    "timestamp",
    "finish_reason",
    "reasoning",
    "reasoning_content",
    "display_kind",
    "display_metadata",
)


def _capsule_transcript(
    bus: sqlite3.Connection,
    *,
    scope_id: str,
    sessions: tuple[str, ...],
    include_tools: bool,
    max_bytes: int,
    model: str = "",
) -> dict[str, Any] | None:
    """Rebuild a lane's tail from the close capsule after the host pruned the transcript rows.

    Returns ``None`` when this member has no snapshot (a live lane, or a v8 store), so the caller
    keeps its normal empty-transcript answer. Items are marked ``source='capsule'`` and carry the
    frozen timestamp; deliverables and step outcomes travel with them, so a closed swarm stays
    inspectable even though ``state.db`` no longer holds a single turn.
    """
    ids = [str(s).strip() for s in (sessions or ()) if str(s or "").strip()]
    if not ids or not _state_table_columns(bus, "member_snapshots"):
        return None
    marks = ",".join("?" * len(ids))
    req_scope = (scope_id or "").strip()
    try:
        rows = bus.execute(
            f"SELECT * FROM member_snapshots WHERE child_session IN ({marks})"
            " AND (?='' OR scope_id=?) ORDER BY captured_ts DESC",
            (*ids, req_scope, req_scope),
        ).fetchall()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    row = dict(rows[0])
    digest_raw = str(row.get("digest_json") or "{}")
    try:
        digest = json.loads(digest_raw) if digest_raw.strip() else {}
    except Exception:
        digest = {}
    if not isinstance(digest, dict):
        digest = {}
    turns = [t for t in (digest.get("turns") or []) if isinstance(t, dict)]
    posts = [p for p in (digest.get("posts") or []) if isinstance(p, dict)]
    deliverables: list[dict[str, Any]] = []
    deliv_raw = row.get("deliverables_json")
    try:
        parsed_deliv = json.loads(str(deliv_raw or "[]"))
    except Exception:
        parsed_deliv = []
    if isinstance(parsed_deliv, list):
        deliverables = [d for d in parsed_deliv if isinstance(d, dict)]
    steps = [s for s in (digest.get("steps") or []) if isinstance(s, dict)]
    frozen_ts = row.get("captured_ts")
    items: list[dict[str, Any]] = []
    if turns:
        source_rows = turns
        for idx, t in enumerate(source_rows, start=1):
            role = str(t.get("role") or "assistant")
            text = str(t.get("text") or "")
            items.append(
                {
                    "id": idx,
                    "role": role,
                    "content": text,
                    "text": text,
                    "tool": str(t.get("tool") or ""),
                    "tool_name": str(t.get("tool") or ""),
                    "tool_call_id": "",
                    "tool_calls": [],
                    "tool_call_labels": None,
                    "truncated": False,
                    "ts": t.get("ts"),
                    "timestamp": t.get("ts"),
                    "finish_reason": "",
                    "is_commentary": False,
                    "reasoning": "",
                    "reasoning_content": "",
                    "display_kind": "",
                    "display_metadata": None,
                    "source": "capsule",
                }
            )
    elif posts:
        for idx, p in enumerate(posts, start=1):
            text = str(p.get("text") or "")
            items.append(
                {
                    "id": idx,
                    "role": "assistant",
                    "content": text,
                    "text": text,
                    "tool": "",
                    "tool_name": "",
                    "tool_call_id": "",
                    "tool_calls": [],
                    "tool_call_labels": None,
                    "truncated": False,
                    "ts": p.get("ts"),
                    "timestamp": p.get("ts"),
                    "finish_reason": "",
                    "is_commentary": False,
                    "reasoning": "",
                    "reasoning_content": "",
                    "display_kind": "board_post",
                    "display_metadata": {"kind": str(p.get("kind") or "")},
                    "source": "capsule",
                }
            )
    bytes_out = sum(len(str(i["text"]).encode("utf-8")) for i in items)
    return {
        "ok": True,
        "scope_id": str(row.get("scope_id") or scope_id or ""),
        "capsule_fallback": True,
        "capsule_ts": frozen_ts,
        "captured_ts": frozen_ts,
        "model": model or str(row.get("model") or ""),
        "head": len(items),
        "count": len(items),
        "total_count": int(row.get("turns") or len(items)),
        "oldest_id": int(items[0]["id"]) if items else 0,
        "has_more_older": False,
        "bytes": bytes_out,
        "max_bytes": max_bytes,
        "include_tools": bool(include_tools),
        "truncated": False,
        "truncated_by": "",
        "items": items,
        "live_stream": None,
        "deliverables": deliverables,
        "steps": steps,
        "telemetry": {
            "input_tokens": int(row.get("input_tokens") or 0),
            "cached_tokens": int(row.get("cached_tokens") or 0),
            "output_tokens": int(row.get("output_tokens") or 0),
            "reasoning_tokens": int(row.get("reasoning_tokens") or 0),
            "cost_usd": round(float(row.get("cost_usd") or 0.0), 6),
            "turns": int(row.get("turns") or 0),
        },
        "note": (
            "host transcript rows were pruned; serving the close capsule (turns, deliverables, "
            "step outcomes and final telemetry frozen at close)"
        ),
    }


def _transcript_for_conn(
    bus: sqlite3.Connection,
    state: sqlite3.Connection | None,
    board: Any,
    *,
    root_id: str,
    eff_viewer: str,
    member_id: str,
    scope_id: str = "",
    limit: int = 100,
    after: int = 0,
    before: int = 0,
    include_tools: bool = False,
    max_bytes: int = 512_000,
    viewer_aliases: tuple[str, ...] = (),
) -> dict[str, Any]:
    _, _, root_owner_aliases = _auth._effective_root_owner(bus, board, root_id)
    eff_aliases = viewer_aliases or ((eff_viewer,) if eff_viewer else ())
    if not _auth._viewer_is_authorized_root_owner(bus, root_id, eff_viewer, eff_aliases, root_owner_aliases):
        return {
            "ok": False,
            "error": (
                "owner only: a lane's conversation is readable only by the root swarm's "
                "owner_session."
            ),
            "error_code": "forbidden",
        }

    req_scope = (scope_id or "").strip()
    if req_scope.lower() == "all":
        req_scope = ""
    has_tip = "tip_session_id" in _auth._table_columns(bus, "roster")
    tip_col = "r.tip_session_id" if has_tip else "'' AS tip_session_id"
    tip_where = " OR (r.tip_session_id!='' AND r.tip_session_id=?)" if has_tip else ""
    tr_params: tuple[Any, ...] = (
        (root_id, member_id, member_id, req_scope, req_scope)
        if has_tip
        else (root_id, member_id, req_scope, req_scope)
    )
    row = bus.execute(
        f"SELECT r.child_session, r.role_name, r.role_profile, r.state, r.scope_id, {tip_col}, "
        f"st.work_packet_json "
        f"FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
        f"LEFT JOIN steps st ON st.scope_id=r.scope_id AND st.child_session=r.child_session "
        f"WHERE s.root_swarm_id=? AND (r.child_session=?{tip_where}) AND (?='' OR r.scope_id=?) "
        f"ORDER BY r.started_ts DESC LIMIT 1",
        tr_params,
    ).fetchone()
    if row is None:
        return {
            "ok": False,
            "error": "that member is not in this room",
            "error_code": "member_not_found",
            "http_status": 404,
        }

    canon_session_id = str(row["child_session"] or "")
    tip_session_id = str(row["tip_session_id"] or "")
    state_session_id = tip_session_id or canon_session_id
    name = str(row["role_name"] or "")
    kind = str(row["role_profile"] or "")
    life = str(row["state"] or "")
    goal = ""
    wp_raw = row["work_packet_json"]
    if wp_raw:
        try:
            wp = json.loads(wp_raw)
            if isinstance(wp, dict):
                goal = str(wp.get("objective") or wp.get("brief") or "")
        except Exception:
            goal = ""

    # The host store is read through the SDK seam from here on: no SQL in this module.
    reader = _state_reader(state)

    model = ""
    if reader is not None:
        models = reader.session_models((state_session_id, member_id)) or {}
        model = str(models.get(state_session_id) or models.get(member_id) or "")

    after_id = max(0, int(after or 0))
    before_id = max(0, int(before or 0))
    lim = max(1, min(int(limit or 100), 500))
    budget = max(2000, min(int(max_bytes or 512_000), 2_000_000))

    page: dict[str, Any] = {}
    if reader is not None:
        page = (
            reader.transcript_page(
                state_session_id,
                limit=lim,
                after_id=after_id,
                before_id=before_id,
                include_tools=include_tools,
            )
            or {}
        )
    total_count = int(page.get("total_count") or 0)
    if total_count == 0:
        # Wave 2.2: the host store pruned this lane's rows (compaction, "Delete chat", retention).
        # Answer from the close capsule instead of claiming the member never spoke.
        cap = _capsule_transcript(
            bus,
            scope_id=str(row["scope_id"]),
            sessions=(
                *(s for s in (state_session_id,) if s),
                *(s for s in (member_id,) if s and s != state_session_id),
                *(s for s in (canon_session_id,) if s),
            ),
            include_tools=include_tools,
            max_bytes=budget,
            model=model,
        )
        if cap is not None:
            cap.update(
                {
                    "swarm_id": root_id,
                    "member": member_id,
                    "name": name,
                    "kind": kind,
                    "state": life,
                    "goal": goal,
                    "model": str(cap.get("model") or model or ""),
                }
            )
            return cap
    if state is None:
        # No host store at all: the capsule (when the member has one) already answered above.
        ordered_rows: list[dict[str, Any]] = []
    else:
        ordered_rows = [dict(r) for r in (page.get("rows") or []) if isinstance(r, dict)]

    items: list[dict[str, Any]] = []
    spent = 0
    truncated_by = ""
    for md in ordered_rows:
        role = str(md.get("role") or "")
        if role == "tool" and not include_tools:
            continue

        raw_content = str(md.get("content") or "")
        parsed_calls_raw = _auth._parse_json_field(md.get("tool_calls"), [])
        parsed_calls = parsed_calls_raw if isinstance(parsed_calls_raw, list) else []
        parsed_labels = _auth._parse_json_field(md.get("tool_call_labels"), None)
        parsed_disp_meta = _auth._parse_json_field(md.get("display_metadata"), None)
        if parsed_disp_meta is None and md.get("display_metadata") not in (None, ""):
            parsed_disp_meta = str(md.get("display_metadata"))

        text = raw_content
        if not text and parsed_calls:
            names = [
                str((c.get("function") or {}).get("name") or c.get("name") or "")
                for c in parsed_calls
                if isinstance(c, dict)
            ]
            text = " -> ".join(n for n in names if n)
        cap = 8000 if role == "tool" else 16_000
        clipped_content = raw_content[:cap] if raw_content else ""
        text = text[:cap]
        reasoning_val = str(md.get("reasoning") or "")[:16_000]
        reasoning_content_val = str(md.get("reasoning_content") or "")[:16_000]

        encoded_len = len(text.encode("utf-8")) + len(reasoning_val.encode("utf-8")) + len(reasoning_content_val.encode("utf-8"))
        if parsed_calls:
            encoded_len += len(json.dumps(parsed_calls, ensure_ascii=False, default=str).encode("utf-8"))
        if spent + encoded_len > budget:
            cut = max(0, budget - spent)
            if cut < 200:
                truncated_by = "max_bytes"
                break
            text = text.encode("utf-8")[:cut].decode("utf-8", errors="ignore")
            clipped_content = clipped_content.encode("utf-8")[:cut].decode("utf-8", errors="ignore")
            encoded_len = len(text.encode("utf-8"))
            truncated_by = "max_bytes"
        spent += encoded_len

        tool_name_val = str(md.get("tool_name") or "")
        finish_reason_val = str(md.get("finish_reason") or "")
        items.append(
            {
                "id": int(md["id"]),
                "role": role,
                "content": clipped_content,
                "text": text,
                "tool": tool_name_val,
                "tool_name": tool_name_val,
                "tool_call_id": str(md.get("tool_call_id") or ""),
                "tool_calls": parsed_calls,
                "tool_call_labels": parsed_labels,
                "truncated": len(raw_content) > len(text),
                "ts": md.get("timestamp"),
                "timestamp": md.get("timestamp"),
                "finish_reason": finish_reason_val,
                "is_commentary": bool(role == "assistant" and bool(parsed_calls)),
                "reasoning": reasoning_val,
                "reasoning_content": reasoning_content_val,
                "display_kind": str(md.get("display_kind") or ""),
                "display_metadata": parsed_disp_meta,
            }
        )
        if truncated_by:
            break

    head = int(page.get("head") or 0)
    live_stream = _auth._live_stream_for_member(
        board,
        tuple(dict.fromkeys(s for s in (state_session_id, member_id, canon_session_id) if s)),
        life=life,
    )
    oldest_id = int(items[0]["id"]) if items else 0
    has_more_older = bool(items) and bool(page.get("has_more_older"))
    return {
        "ok": True,
        "swarm_id": root_id,
        "scope_id": str(row["scope_id"]),
        "member": member_id,
        "name": name,
        "kind": kind,
        "state": life,
        "goal": goal,
        "model": model,
        "head": head,
        "count": len(items),
        "total_count": total_count,
        "oldest_id": oldest_id,
        "has_more_older": has_more_older,
        "bytes": spent,
        "max_bytes": budget,
        "include_tools": bool(include_tools),
        "truncated": bool(truncated_by),
        "truncated_by": truncated_by,
        "items": items,
        "live_stream": live_stream,
    }


def transcript(
    viewer: str = "",
    member: str = "",
    scope_id: str = "",
    swarm: str = "",
    limit: Any = 100,
    after: Any = 0,
    before: Any = 0,
    include_tools: Any = False,
    max_bytes: Any = 512_000,
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """One lane's conversation read-only from Hermes ``state.db`` — strictly root owner only."""
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(request, viewer, stored_session, response)
    if err_payload is not None:
        return err_payload
    lim, bad = _int_param(limit, "limit", 100, response, minimum=1, maximum=500)
    if bad is not None:
        return bad
    after_id, bad = _int_param(after, "after", 0, response, minimum=0, maximum=1 << 62)
    if bad is not None:
        return bad
    before_id, bad = _int_param(before, "before", 0, response, minimum=0, maximum=1 << 62)
    if bad is not None:
        return bad
    budget, bad = _int_param(max_bytes, "max_bytes", 512_000, response, minimum=2000, maximum=2_000_000)
    if bad is not None:
        return bad
    include_tools, bad = _bool_param(include_tools, "include_tools", False, response)
    if bad is not None:
        return bad
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited

    ref = (swarm or "").strip()
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
    state_path = _state_db_path()
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "transcript unavailable: bus store not found")
    # v9: a missing host store is no longer fatal — the close capsule still holds the lane's tail.
    state_available = state_path.exists()
    member_id = (member or "").strip()
    if not member_id:
        return _auth._error_payload(
            "invalid_request", "member is required (a roster session id)", response=response
        )

    try:
        bus = _auth._open_ro(bus_path)
        state_conn = _open_state() if state_available else None
    except sqlite3.Error as exc:
        return _auth._error_payload("unavailable", f"transcript unavailable: {_redact(exc)}", response=response)

    try:
        board = _auth._board_state()
        root_id = board.resolve_room(bus, ref, eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._no_room_or_forbidden(
                ref, response=response, board=board, forbidden_msg="no swarm room for this viewer"
            )
        out = _transcript_for_conn(
            bus,
            state_conn,
            board,
            root_id=root_id,
            eff_viewer=eff_viewer,
            member_id=member_id,
            scope_id=scope_id,
            limit=lim,
            after=after_id,
            before=before_id,
            include_tools=include_tools,
            max_bytes=budget,
            viewer_aliases=aliases,
        )
        if not out.get("ok"):
            if "owner only" in str(out.get("error") or "").lower():
                return _auth._refused_payload(
                    "forbidden", str(out.get("error") or ""), response=response, board=board
                )
            code = str(out.get("error_code") or "")
            if code and response is not None:
                response.status_code = _auth._ERROR_STATUS.get(code, 200)
        return out
    except sqlite3.Error as exc:
        return _auth._error_payload("unavailable", f"transcript unavailable: {_redact(exc)}", response=response)
    finally:
        _auth._close_quietly(bus, state_conn)


# ── Cross-session history (Wave 2.1) ──────────────────────────────────────────
#: ``GET /swarms`` — the "Past Swarms" drawer. Read-only, owner-scoped, additive to Board API v3:
#: an older cockpit that never calls this route is unaffected, and a caller that is a routed worker
#: is refused exactly like ``/transcript`` refuses a non-owner member.
def swarms(
    repo: str = "current",
    q: str = "",
    limit: Any = 20,
    state: str = "",
    pinned: Any = "",
    mine: Any = "",
    project_root: str = "",
    viewer: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """List archived root swarms for this repository (default) or every repository."""
    board = _auth._board_state()
    eff_viewer, _aliases, err_payload = _archive_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload
    lim, bad = _int_param(limit, "limit", 20, response, minimum=1, maximum=100)
    if bad is not None:
        return bad
    pinned_flag: bool | None = None
    if str(pinned or "").strip():
        pinned_flag, bad = _bool_param(pinned, "pinned", False, response)
        if bad is not None:
            return bad
    mine_flag, bad = _bool_param(mine, "mine", False, response)
    if bad is not None:
        return bad
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited

    payload_fn = None
    try:
        payload_fn = getattr(_auth._bus_module(), "archive_route_payload", None)
    except Exception:
        payload_fn = None
    if not callable(payload_fn):
        return _auth._error_payload(
            "unavailable", "history unavailable: swarm bus archive module not loaded", response=response
        )
    # The viewer's own store is the identity context: a routed worker or a roster member of another
    # session's scope is refused before any catalog row is read.
    identity_conn = None
    try:
        bus_path, _, _ = _auth._resolve_viewer_db(_aliases)
        if bus_path is not None and bus_path.is_file():
            identity_conn = _auth._open_ro(bus_path)
    except Exception:
        identity_conn = None
    try:
        body = payload_fn(
            repo=repo,
            project_root=(project_root or "").strip(),
            query=q,
            limit=lim,
            viewer=eff_viewer,
            mine_only=bool(mine_flag),
            state=(state or "").strip(),
            pinned=pinned_flag,
            conn=identity_conn,
            base_db_path=_auth._bus_db(),
        )
    except Exception as exc:
        return _auth._error_payload(
            "internal", f"history read failed: {_redact(exc)}", response=response
        )
    finally:
        _auth._close_quietly(identity_conn)
    if not body.get("ok"):
        return _auth._refused_payload(
            "forbidden",
            str(body.get("error") or "history is owner-only"),
            response=response,
            board=board,
        )
    payload = dict(body)
    payload.update({"v": getattr(board, "API_VERSION", 3), "generated_at": board.now_iso()})
    return payload


def swarms_detail(
    swarm_id: str = "",
    limit: Any = 20,
    viewer: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """``GET /swarms/detail`` — one archived swarm, read-only, owner-scoped.

    The drawer's inspect pane: summary, step counts, independent verdicts, artifact/diff names,
    landing SHAs and a typed tombstone when the archived database was pruned. Never creates a file
    and is fenced by the same owner gate as ``/swarms``: a routed worker is refused before the
    catalog or archive is touched.
    """
    board = _auth._board_state()
    eff_viewer, aliases, err_payload = _archive_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload
    target = str(swarm_id or "").strip()
    if not target:
        return _auth._error_payload(
            "invalid_request", "swarm_id is required", response=response
        )
    lim, bad = _int_param(limit, "limit", 20, response, minimum=1, maximum=100)
    if bad is not None:
        return bad
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited

    try:
        bus_mod = _auth._bus_module()
    except Exception:
        bus_mod = None
    gate_fn = getattr(bus_mod, "archive_owner_check", None)
    inspect_fn = getattr(bus_mod, "archive_inspect", None)
    open_fn = getattr(bus_mod, "archive_identity_conn", None)
    if not callable(gate_fn) or not callable(inspect_fn):
        return _auth._error_payload(
            "unavailable", "history unavailable: swarm bus archive module not loaded", response=response
        )
    identity_conn = None
    if callable(open_fn):
        try:
            identity_conn = open_fn(eff_viewer, base_db_path=_auth._bus_db())
        except Exception:
            identity_conn = None
    try:
        gate = gate_fn(eff_viewer, conn=identity_conn, base_db_path=_auth._bus_db()) or {}
        if not gate.get("allowed"):
            return _auth._refused_payload(
                "forbidden",
                str(gate.get("reason") or "history is owner-only"),
                response=response,
                board=board,
            )
        body = inspect_fn(
            target,
            owner_session=eff_viewer,
            limit=lim,
            base_db_path=_auth._bus_db(),
        )
    except Exception as exc:
        return _auth._error_payload(
            "internal", f"archive inspect failed: {_redact(exc)}", response=response
        )
    finally:
        _auth._close_quietly(identity_conn)
    if not body.get("ok"):
        code = str(body.get("error_code") or "not_found")
        return _auth._error_payload(
            code,
            str(body.get("error") or f"no archived swarm {target!r}"),
            response=response,
            target_swarm_id=target,
        )
    payload = dict(body)
    payload.update(
        {
            "v": getattr(board, "API_VERSION", 3),
            "generated_at": board.now_iso(),
            "role": str(gate.get("role") or "unknown"),
        }
    )
    return payload


def _room_project_root_ro(conn: sqlite3.Connection, scope_id: str) -> str:
    """Read-only lookup of a scope's ``project_root`` / ``cwd`` / ``space_path``."""
    sid = str(scope_id or "").strip()
    if not sid:
        return ""
    try:
        row = conn.execute(
            "SELECT loop_spec_json FROM scopes WHERE scope_id=? OR root_swarm_id=? ORDER BY depth ASC LIMIT 1",
            (sid, sid),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row is not None:
        raw = row["loop_spec_json"] if hasattr(row, "keys") else row[0]
        if isinstance(raw, str) and raw.strip():
            try:
                spec = json.loads(raw)
                if isinstance(spec, dict):
                    for key in ("project_root", "cwd", "space_path"):
                        val = str(spec.get(key) or "").strip()
                        if val:
                            return val
            except Exception:
                pass
    return ""


def outbox(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    include_resolved: Any = "",
    project_root: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """``GET /outbox`` — read-only Visual Outbox card listing (owner-scoped, read rate-limited)."""
    board = _auth._board_state()
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload
    inc_flag, bad = _bool_param(include_resolved, "include_resolved", False, response)
    if bad is not None:
        return bad
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited

    ref = (swarm or "").strip()
    req_scope = (scope_id or "").strip()
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "no_room")

    root_id, target_scope, owner_err = _auth._verify_root_owner_ro(
        bus_path,
        board,
        ref,
        eff_viewer,
        aliases,
        response,
        denied_msg="refused: outbox is owner-only",
        req_scope=req_scope,
    )
    if owner_err is not None:
        return owner_err

    try:
        bus_mod = _auth._bus_module()
    except Exception:
        bus_mod = None
    fn = (getattr(bus_mod, "outbox_cards", None) or getattr(bus_mod, "outbox_list", None)) if bus_mod is not None else None
    if not callable(fn):
        return _auth._error_payload("unavailable", "outbox is unavailable in this bus module", response=response)

    conn = None
    try:
        conn = _auth._open_ro(bus_path)
        # RT-04: use DB room project_root; never accept arbitrary caller-supplied project_root override.
        proj = _room_project_root_ro(conn, target_scope or root_id)
        caller_proj = str(project_root or "").strip()
        if caller_proj and proj:
            try:
                rp_o = Path(proj).expanduser().resolve()
                cp_o = Path(caller_proj).expanduser().resolve()
                if cp_o != rp_o and rp_o not in cp_o.parents:
                    return _auth._refused_payload(
                        "forbidden", "project_root does not match this swarm room", response=response
                    )
            except Exception:
                return _auth._refused_payload(
                    "forbidden", "project_root does not match this swarm room", response=response
                )
        elif caller_proj and not proj:
            return _auth._refused_payload(
                "forbidden", "room has no bound project_root", response=response
            )
        cards = fn(conn, target_scope or root_id, project_root=proj, include_resolved=bool(inc_flag))
        return {
            "ok": True,
            "action": "outbox_list",
            "v": getattr(board, "API_VERSION", 3),
            "generated_at": board.now_iso(),
            "swarm": root_id,
            "scope_id": target_scope or root_id,
            "cards": list(cards or []),
            "count": len(cards or []),
            "outbox_dir": ".swarm/outbox/",
        }
    except sqlite3.Error as exc:
        return _auth._error_payload("unavailable", f"outbox unavailable: {_redact(exc)}", response=response)
    except Exception as exc:
        return _auth._error_payload("internal", f"outbox read failed: {_redact(exc)}", response=response)
    finally:
        _auth._close_quietly(conn)


def room_settings(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    project_root: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """``GET /room-settings`` — resolved interaction mode (``pyramid`` vs ``room``) for the Cockpit."""
    board = _auth._board_state()
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited

    from . import routes_write as _rw

    ref = (swarm or "").strip()
    req_scope = (scope_id or "").strip()
    explicit_mode = ""
    # RT-04: ignore unverified caller project_root until matched against resolved room.
    proj = ""
    conn = None
    resolved_scope = req_scope
    try:
        bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
        if bus_path is not None and bus_path.exists():
            conn = _auth._open_ro(bus_path)
            root_id = board.resolve_room(conn, ref, eff_viewer, viewer_aliases=aliases)
            if root_id:
                target_scope, present = _auth._scope_in_room(conn, root_id, req_scope)
                if not present:
                    return _auth._error_payload(
                        "scope_not_found",
                        f"scope {target_scope!r} does not belong to this swarm",
                        response=response,
                    )
                resolved_scope = target_scope or root_id
                row = conn.execute(
                    "SELECT loop_spec_json FROM scopes WHERE scope_id=? LIMIT 1",
                    (resolved_scope,),
                ).fetchone()
                if row is not None:
                    raw = row["loop_spec_json"] if hasattr(row, "keys") else row[0]
                    if isinstance(raw, str) and raw.strip():
                        try:
                            ls = json.loads(raw)
                            if isinstance(ls, dict):
                                m = str(ls.get("interaction_mode") or "").strip().lower()
                                if m in ("pyramid", "room"):
                                    explicit_mode = m
                                if not proj:
                                    for key in ("project_root", "cwd", "space_path"):
                                        v = str(ls.get(key) or "").strip()
                                        if v:
                                            proj = v
                                            break
                        except Exception:
                            pass
        mode = _rw._interaction_mode(
            {"interaction_mode": explicit_mode, "project_root": proj} if (explicit_mode or proj) else {},
            project_root=proj,
            conn=conn,
            scope_id=resolved_scope,
        )
    except Exception:
        mode = _rw._interaction_mode({"project_root": proj} if proj else {})
    finally:
        _auth._close_quietly(conn)

    return {
        "ok": True,
        "v": getattr(board, "API_VERSION", 3),
        "generated_at": board.now_iso(),
        "interaction_mode": mode,
        "room_composer": mode == "room",
        "direct_say": mode == "room",
        "effective_config": _effective_plugin_config_snapshot(),
        "hint": (
            "Room mode: direct @agent chat is on."
            if mode == "room"
            else "Pyramid mode: you talk to Primary; the team runs underneath."
        ),
    }


def _hooks_config_module() -> Any:
    """Resolve ``_hooks.config`` across package, facade, and bare module loads."""
    for name, mod in list(sys.modules.items()):
        if name.endswith("._hooks.config") or name == "_hooks.config":
            return mod
    for cand in ("hermes_swarm._hooks.config", "plugin._hooks.config", "_hooks.config"):
        try:
            return importlib.import_module(cand)
        except Exception:
            continue
    return None


def _effective_plugin_config_snapshot() -> dict[str, Any]:
    """Return compact runtime config snapshot (values/sources/override_path) or empty dict."""
    mod = _hooks_config_module()
    fn = getattr(mod, "get_runtime_config_snapshot", None) if mod is not None else None
    if callable(fn):
        try:
            res = fn()
            if isinstance(res, dict):
                return res
        except Exception:
            pass
    return {}


def plugin_config_get(
    viewer: str = "",
    swarm: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """``GET /plugin-config`` — read effective runtime plugin config, sources, and schema."""
    board = _auth._board_state()
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload
    # Reject non-owner worker sessions reading global runtime config when a room exists.
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=str(swarm or ""))
    if bus_path is not None and bus_path.exists():
        conn_chk = None
        try:
            conn_chk = _auth._open_ro(bus_path)
            root_id = board.resolve_room(conn_chk, str(swarm or "").strip(), eff_viewer, viewer_aliases=aliases)
            if root_id:
                _, _, root_owner_aliases = _auth._effective_root_owner(conn_chk, board, root_id)
                if not _auth._viewer_is_authorized_root_owner(conn_chk, root_id, eff_viewer, aliases, root_owner_aliases):
                    return _auth._refused_payload(
                        "forbidden",
                        "only the root room's primary owner_session may read plugin config",
                        response=response,
                    )
        finally:
            _auth._close_quietly(conn_chk)
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited
    snap = _effective_plugin_config_snapshot()
    if not snap:
        return _auth._error_payload(
            "unavailable",
            "runtime plugin config snapshot is unavailable",
            response=response,
        )
    return {
        "ok": True,
        "v": getattr(board, "API_VERSION", 3),
        "generated_at": board.now_iso(),
        **snap,
    }

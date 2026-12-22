"""In-RAM live telemetry counters, target resolution, and API cost computation."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import db_conn as _db_conn
from .activity import _bump_live_rev, _publish_telemetry_delta, _session_coords_get, _session_coords_set
from .db_queries import (
    _is_explicit_swarm_scope, _mark_non_swarm_seen, _resolve_scope_for_session, _roster_row, _scope_get,
    _step_for_session,
)
from .session_maps import _is_in_ram_swarm_maps, _is_known_cold_session, _is_non_swarm_seen
from .state import LIVE_TELEMETRY, LIVE_TELEMETRY_LOCK, _TELEMETRY_CAP, _tip_alias_get, logger

_TELEMETRY_INT_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "api_calls",
    "calls",
    "steps",
    "tool_calls",
    "tool_errors",
    "rate_limit_429s",
    "rate_limit_errors",
    "api_errors",
)

# Bounded O(1) index mapping session_id -> its active (scope_id, step_id, session_id) bucket.
# Protected by LIVE_TELEMETRY_LOCK and bounded by _TELEMETRY_CAP (EL-17).
_SESSION_LATEST_KEY: OrderedDict[str, tuple[str, int, str]] = OrderedDict()


def _record_latest_key_locked(session_id: str, key: tuple[str, int, str]) -> None:
    if not session_id:
        return
    prev = _SESSION_LATEST_KEY.get(session_id)
    if (
        prev is not None
        and prev[0] == key[0]
        and int(prev[1] or 0) > 0
        and int(key[1] or 0) == 0
        and prev in LIVE_TELEMETRY
    ):
        _SESSION_LATEST_KEY.move_to_end(session_id)
        return
    _SESSION_LATEST_KEY[session_id] = key
    _SESSION_LATEST_KEY.move_to_end(session_id)
    while len(_SESSION_LATEST_KEY) > _TELEMETRY_CAP:
        _SESSION_LATEST_KEY.popitem(last=False)


def _lookup_latest_entry_locked(
    session_id: str,
    canon_hint: str,
) -> tuple[tuple[str, int, str], dict[str, Any]] | None:
    if not LIVE_TELEMETRY:
        if _SESSION_LATEST_KEY:
            _SESSION_LATEST_KEY.clear()
        return None
    for cand in dict.fromkeys((canon_hint, session_id)):
        if not cand:
            continue
        key = _SESSION_LATEST_KEY.get(cand)
        if key is None:
            continue
        entry = LIVE_TELEMETRY.get(key)
        if entry is None:
            _SESSION_LATEST_KEY.pop(cand, None)
            continue
        _SESSION_LATEST_KEY.move_to_end(cand)
        return key, entry
    return None


def _empty_telemetry_bucket() -> dict[str, Any]:
    bucket: dict[str, Any] = {k: 0 for k in _TELEMETRY_INT_KEYS}
    bucket["cost_usd"] = 0.0
    bucket["reported_cost_usd"] = 0.0
    bucket["estimated_api_equiv_usd"] = 0.0
    bucket["tools_by_kind"] = {}
    return bucket


def _resolve_telemetry_target(session_id: str) -> tuple[str, str, int, str]:
    sid = str(session_id or "").strip()
    if not sid:
        return "", "", 0, ""
    canon = _tip_alias_get(sid) or sid
    cached = _session_coords_get(canon) or _session_coords_get(sid)
    if cached is not None:
        # B11: reuse any existing non-zero step_id bucket for (scope_id, canon) in O(1) instead of
        # splitting one worker's telemetry across (scope, step_id=N) and (scope, step_id=0).
        existing_step = 0
        with LIVE_TELEMETRY_LOCK:
            hit = _lookup_latest_entry_locked(sid, canon)
            if hit is not None:
                sc_k, st_k, _ = hit[0]
                if sc_k == cached[1] and int(st_k or 0) > 0:
                    existing_step = int(st_k)
            else:
                # One-shot backfill for entries inserted into LIVE_TELEMETRY directly.
                for (sc_k, st_k, s_k) in LIVE_TELEMETRY:
                    if sc_k == cached[1] and s_k == canon and int(st_k or 0) > 0:
                        existing_step = int(st_k)
                        _record_latest_key_locked(canon, (sc_k, int(st_k), s_k))
                        break
        return cached[0], cached[1], existing_step, canon
    if not _is_in_ram_swarm_maps(sid) and (_is_known_cold_session(sid) or _is_non_swarm_seen(sid)):
        return "", "", 0, canon
    db_key = _db_conn._resolve_hook_db_path(sid) or ""
    if not db_key or _db_conn._db_missing_for_default_open(db_key):
        return "", "", 0, canon
    db_sig = _db_conn._db_file_sig(db_key)
    now = time.monotonic()
    conn, must_close = _db_conn._open_hook_conn(sid)
    if conn is None:
        return "", "", 0, canon
    try:
        scope_id = _resolve_scope_for_session(conn, sid) or ""
        if not scope_id:
            _mark_non_swarm_seen(db_key, sid, now, db_sig)
            return "", "", 0, canon
        sc = _scope_get(conn, scope_id)
        if sc is not None and not _is_explicit_swarm_scope(conn, sc):
            member = _roster_row(conn, scope_id, sid)
            if member is None:
                _mark_non_swarm_seen(db_key, sid, now, db_sig)
                return "", "", 0, canon
        root_id = str((sc or {}).get("root_swarm_id") or scope_id)
        member = _roster_row(conn, scope_id, sid)
        canon_sid = str((member or {}).get("child_session") or canon or sid)
        step = _step_for_session(conn, scope_id, canon_sid)
        step_id = int(step["step_id"]) if step is not None else 0
        _session_coords_set(canon_sid, root_id, scope_id)
        if sid != canon_sid:
            _session_coords_set(sid, root_id, scope_id)
        return root_id, scope_id, step_id, canon_sid
    except Exception:
        return "", "", 0, canon
    finally:
        _db_conn._close_conn(conn, force_close=must_close)


def _telemetry_entry(
    root_swarm_id: str,
    scope_id: str,
    step_id: int,
    session_id: str,
    model: str = "",
    provider: str = "",
) -> dict[str, Any]:
    key = (scope_id, int(step_id or 0), session_id)
    entry = LIVE_TELEMETRY.get(key)
    if entry is None:
        if len(LIVE_TELEMETRY) >= _TELEMETRY_CAP:
            oldest_key = min(LIVE_TELEMETRY.items(), key=lambda kv: kv[1].get("last_updated_ts", 0.0))[0]
            LIVE_TELEMETRY.pop(oldest_key, None)
            if _SESSION_LATEST_KEY.get(oldest_key[2]) == oldest_key:
                _SESSION_LATEST_KEY.pop(oldest_key[2], None)
        entry = {
            "root_swarm_id": root_swarm_id,
            "scope_id": scope_id,
            "step_id": int(step_id or 0),
            "session_id": session_id,
            "model": model,
            "provider": provider,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "reasoning_tokens": 0,
            "api_calls": 0,
            "calls": 0,
            "steps": 0,
            "tool_calls": 0,
            "tool_errors": 0,
            "tools_by_kind": {},
            "rate_limit_429s": 0,
            "rate_limit_errors": 0,
            "api_errors": 0,
            "cost_usd": 0.0,
            "reported_cost_usd": 0.0,
            "estimated_api_equiv_usd": 0.0,
            "cost_basis": "",
            "last_error": "",
            "last_updated_ts": time.time(),
        }
        LIVE_TELEMETRY[key] = entry
    if not isinstance(entry.get("tools_by_kind"), dict):
        entry["tools_by_kind"] = {}
    if root_swarm_id and not entry.get("root_swarm_id"):
        entry["root_swarm_id"] = root_swarm_id
    if model:
        entry["model"] = model
    if provider:
        entry["provider"] = provider
    entry["last_updated_ts"] = time.time()
    _record_latest_key_locked(session_id, key)
    return entry


def _telemetry_bump_tool_call(session_id: str, *, tool_kind: str = "", count: int = 1) -> None:
    if not session_id:
        return
    step_inc = max(1, int(count or 1))
    canon_hint = _tip_alias_get(session_id) or session_id
    kind_key = str(tool_kind or "").strip().lower()
    hit_coords: tuple[str, str, int, str] | None = None
    with LIVE_TELEMETRY_LOCK:
        hit = _lookup_latest_entry_locked(session_id, canon_hint)
        if hit is not None:
            _, entry = hit
            entry["tool_calls"] = int(entry.get("tool_calls") or 0) + step_inc
            entry["steps"] = max(
                int(entry.get("steps") or 0),
                int(entry["tool_calls"]),
                int(entry.get("calls") or 0),
            )
            if kind_key:
                tbk = entry.setdefault("tools_by_kind", {})
                if isinstance(tbk, dict):
                    tbk[kind_key] = int(tbk.get(kind_key) or 0) + step_inc
            entry["last_updated_ts"] = time.time()
            hit_coords = (
                str(entry.get("root_swarm_id") or ""),
                str(entry.get("scope_id") or ""),
                int(entry.get("step_id") or 0),
                str(entry.get("session_id") or canon_hint),
            )
    if hit_coords is not None:
        rev = _bump_live_rev()
        _publish_telemetry_delta(hit_coords[0], hit_coords[1], hit_coords[2], hit_coords[3], rev)
        return
    root_id, scope_id, step_id, canon_sid = _resolve_telemetry_target(session_id)
    if not scope_id and not root_id:
        return
    with LIVE_TELEMETRY_LOCK:
        created = _telemetry_entry(root_id, scope_id, step_id, canon_sid or canon_hint)
        created["tool_calls"] = int(created.get("tool_calls") or 0) + step_inc
        created["steps"] = max(
            int(created.get("steps") or 0),
            int(created["tool_calls"]),
            int(created.get("calls") or 0),
        )
        if kind_key:
            tbk = created.setdefault("tools_by_kind", {})
            if isinstance(tbk, dict):
                tbk[kind_key] = int(tbk.get(kind_key) or 0) + step_inc
    rev = _bump_live_rev()
    _publish_telemetry_delta(root_id, scope_id, step_id, canon_sid or canon_hint, rev)


def _telemetry_bump_tool_error(session_id: str) -> None:
    if not session_id:
        return
    canon_hint = _tip_alias_get(session_id) or session_id
    hit_coords: tuple[str, str, int, str] | None = None
    with LIVE_TELEMETRY_LOCK:
        hit = _lookup_latest_entry_locked(session_id, canon_hint)
        if hit is not None:
            _, entry = hit
            entry["tool_errors"] = int(entry.get("tool_errors") or 0) + 1
            entry["last_updated_ts"] = time.time()
            hit_coords = (
                str(entry.get("root_swarm_id") or ""),
                str(entry.get("scope_id") or ""),
                int(entry.get("step_id") or 0),
                str(entry.get("session_id") or canon_hint),
            )
    if hit_coords is not None:
        rev = _bump_live_rev()
        _publish_telemetry_delta(hit_coords[0], hit_coords[1], hit_coords[2], hit_coords[3], rev)
        return
    root_id, scope_id, step_id, canon_sid = _resolve_telemetry_target(session_id)
    if not scope_id and not root_id:
        return
    with LIVE_TELEMETRY_LOCK:
        created = _telemetry_entry(root_id, scope_id, step_id, canon_sid or canon_hint)
        created["tool_errors"] = int(created.get("tool_errors") or 0) + 1
    rev = _bump_live_rev()
    _publish_telemetry_delta(root_id, scope_id, step_id, canon_sid or canon_hint, rev)


def _state_db_session_cost(session_ids: tuple[str, ...]) -> float | None:
    sids = tuple(dict.fromkeys(str(s).strip() for s in session_ids if str(s or "").strip()))
    if not sids:
        return None
    try:
        bus_file = Path(str(_db_conn._db_path())).resolve()
    except Exception:
        return None
    candidates = (bus_file.parent.parent / "state.db", bus_file.parent / "state.db")
    state_file = next((p for p in candidates if p.is_file()), None)
    if state_file is None:
        return None
    try:
        from .config import _sdk_module

        sdk = _sdk_module()
    except Exception:
        sdk = None
    state_reader_fn = getattr(sdk, "state_reader", None) if sdk is not None else None
    if not callable(state_reader_fn):
        return None
    try:
        with state_reader_fn(state_file) as reader:
            rows = reader.session_rows(sids) or {}
    except Exception:
        return None
    first_val: float | None = None
    for sid in sids:
        row = rows.get(sid)
        if not isinstance(row, Mapping) or row.get("estimated_cost_usd") is None:
            continue
        try:
            val = float(row["estimated_cost_usd"])
        except (TypeError, ValueError):
            continue
        if first_val is None:
            first_val = val
        if val > 0.0:
            return val
    return first_val


def _compute_api_request_cost_usd(
    usage_dict: Mapping[str, Any],
    *,
    model: str = "",
    response_model: str = "",
    provider: str = "",
    base_url: str = "",
    api_mode: str = "",
    session_ids: tuple[str, ...] = (),
) -> tuple[str, float] | None:
    """Return ('delta', amount) or ('total', session_total) from usage, pricing table, or state.db."""
    zero_fallback: float | None = None
    for k in ("estimated_cost_usd", "cost_usd", "cost"):
        raw = usage_dict.get(k)
        if raw is not None:
            try:
                val = float(raw)
                if val > 0.0:
                    return "delta", val
                if zero_fallback is None:
                    zero_fallback = val
            except (TypeError, ValueError):
                pass

    eff_model = str(response_model or model or "").strip()
    if eff_model and usage_dict:
        try:
            from agent.usage_pricing import CanonicalUsage, estimate_usage_cost, normalize_usage  # type: ignore[import-not-found]

            in_tok = int(usage_dict.get("input_tokens") or 0)
            out_tok = int(usage_dict.get("output_tokens") or 0)
            cr_tok = int(usage_dict.get("cache_read_tokens") or 0)
            cw_tok = int(usage_dict.get("cache_write_tokens") or 0)
            rs_tok = int(usage_dict.get("reasoning_tokens") or 0)
            req_n = int(usage_dict.get("request_count") or 1)
            raw_ttl = usage_dict.get("cache_write_by_ttl")
            ttl_tup = (
                tuple((str(x[0]), int(x[1])) for x in raw_ttl if isinstance(x, (list, tuple)) and len(x) == 2)
                if isinstance(raw_ttl, (list, tuple))
                else ()
            )
            if in_tok or out_tok or cr_tok or cw_tok:
                cu = CanonicalUsage(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cache_read_tokens=cr_tok,
                    cache_write_tokens=cw_tok,
                    reasoning_tokens=rs_tok,
                    request_count=req_n,
                    cache_write_by_ttl=ttl_tup,
                )
            else:
                cu = normalize_usage(dict(usage_dict), provider=provider or None, api_mode=api_mode or None)
            if cu.total_tokens > 0:
                cost_res = estimate_usage_cost(
                    eff_model,
                    cu,
                    provider=provider or None,
                    base_url=base_url or None,
                )
                amt = getattr(cost_res, "amount_usd", None)
                if amt is not None:
                    amt_f = float(amt)
                    if amt_f > 0.0:
                        return "delta", amt_f
                    if zero_fallback is None:
                        zero_fallback = amt_f
        except Exception as exc:
            logger.debug("usage_pricing cost estimation skipped: %s", exc)

    db_total = _state_db_session_cost(session_ids)
    if db_total is not None and float(db_total) > 0.0:
        return "total", float(db_total)
    if zero_fallback is not None:
        return "delta", zero_fallback
    if db_total is not None:
        return "total", float(db_total)
    return None


def get_live_telemetry(root_swarm_id: str = "") -> dict[str, Any]:
    """Export thread-safe live token/cache/429/cost telemetry for ``plugin_api.py`` (fail-closed when empty)."""
    if not str(root_swarm_id or "").strip():
        return {}
    totals = _empty_telemetry_bucket()
    by_session: dict[str, dict[str, Any]] = {}
    by_scope: dict[str, dict[str, Any]] = {}
    entries: list[dict[str, Any]] = []

    with LIVE_TELEMETRY_LOCK:
        snapshot = [{**v, "tools_by_kind": dict(v.get("tools_by_kind") or {})} for v in LIVE_TELEMETRY.values()]

    for row in snapshot:
        if root_swarm_id and row.get("root_swarm_id") != root_swarm_id and row.get("scope_id") != root_swarm_id:
            continue
        entries.append(row)
        sid = str(row.get("session_id") or "")
        scid = str(row.get("scope_id") or "")
        cost = float(row.get("cost_usd") or 0.0)
        row_kinds = row.get("tools_by_kind") if isinstance(row.get("tools_by_kind"), Mapping) else {}
        if sid:
            sess_bucket = by_session.get(sid)
            if sess_bucket is None:
                sess_bucket = {
                    **_empty_telemetry_bucket(),
                    "session_id": sid,
                    "scope_id": scid,
                    "model": row.get("model") or "",
                    "provider": row.get("provider") or "",
                }
                by_session[sid] = sess_bucket
            for k in _TELEMETRY_INT_KEYS:
                sess_bucket[k] += int(row.get(k) or 0)
            for tk, tv in row_kinds.items():
                sess_bucket["tools_by_kind"][tk] = int(sess_bucket["tools_by_kind"].get(tk) or 0) + int(tv or 0)
            sess_bucket["cost_usd"] += cost
            sess_bucket["reported_cost_usd"] = round(
                float(sess_bucket.get("reported_cost_usd") or 0.0) + float(row.get("reported_cost_usd") or 0.0), 6
            )
            sess_bucket["estimated_api_equiv_usd"] = round(
                float(sess_bucket.get("estimated_api_equiv_usd") or 0.0)
                + float(row.get("estimated_api_equiv_usd") or 0.0),
                6,
            )
            if float(sess_bucket.get("reported_cost_usd") or 0.0) > 0.0:
                sess_bucket["cost_basis"] = "reported"
            elif float(sess_bucket.get("estimated_api_equiv_usd") or 0.0) > 0.0:
                sess_bucket["cost_basis"] = "api_equiv_estimated"
            elif row.get("cost_basis") and not sess_bucket.get("cost_basis"):
                sess_bucket["cost_basis"] = str(row.get("cost_basis"))
        scope_bucket = by_scope.get(scid)
        if scope_bucket is None:
            scope_bucket = {**_empty_telemetry_bucket(), "scope_id": scid}
            by_scope[scid] = scope_bucket
        for k in _TELEMETRY_INT_KEYS:
            val = int(row.get(k) or 0)
            totals[k] += val
            scope_bucket[k] += val
        for tk, tv in row_kinds.items():
            tv_i = int(tv or 0)
            totals["tools_by_kind"][tk] = int(totals["tools_by_kind"].get(tk) or 0) + tv_i
            scope_bucket["tools_by_kind"][tk] = int(scope_bucket["tools_by_kind"].get(tk) or 0) + tv_i
        totals["cost_usd"] += cost
        scope_bucket["cost_usd"] += cost
        for ck in ("reported_cost_usd", "estimated_api_equiv_usd"):
            cv = float(row.get(ck) or 0.0)
            totals[ck] = round(float(totals.get(ck) or 0.0) + cv, 6)
            scope_bucket[ck] = round(float(scope_bucket.get(ck) or 0.0) + cv, 6)

    for bucket in (totals, *by_session.values(), *by_scope.values()):
        bucket["steps"] = max(
            int(bucket.get("steps") or 0),
            int(bucket.get("tool_calls") or 0),
            int(bucket.get("calls") or 0),
        )
    return {
        "root_swarm_id": root_swarm_id,
        "totals": totals,
        "sessions": by_session,
        "scopes": by_scope,
        "by_session": by_session,
        "by_scope": by_scope,
        "entries": entries,
    }

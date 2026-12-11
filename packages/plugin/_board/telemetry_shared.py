"""Unified room telemetry, live activity/stream snapshots, state.db LRU, and cross-process sidecar."""

from __future__ import annotations

from collections import OrderedDict
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .room_auth import (
    _event_hub_module,
    _plugin_modules,
    _state_db_path,
    _table_columns,
)

def get_live_rev() -> int:
    """Return the monotonic live activity/telemetry/event-hub revision if loaded."""
    best = 0
    for mod in _plugin_modules():
        fn = getattr(mod, "get_live_rev", None)
        if callable(fn):
            try:
                best = max(best, int(fn() or 0))
            except Exception:
                pass
    eh = _event_hub_module()
    hub = getattr(eh, "EVENT_HUB", None) if eh is not None else None
    if hub is not None and callable(getattr(hub, "get_rev", None)):
        try:
            best = max(best, int(hub.get_rev("") or 0))
        except Exception:
            pass
    return best


def _event_hub_rev(root_swarm_id: str = "") -> int:
    eh = _event_hub_module()
    hub = getattr(eh, "EVENT_HUB", None) if eh is not None else None
    if hub is not None and callable(getattr(hub, "get_rev", None)):
        try:
            return int(hub.get_rev(root_swarm_id) or 0)
        except Exception:
            pass
    return 0


def _live_stream_snapshots(sids: Any) -> dict[str, dict[str, Any]]:
    eh = _event_hub_module()
    if eh is None:
        return {}
    store = getattr(eh, "LIVE_MEMBER_STREAM", None)
    fn = getattr(store, "snapshots_for_sessions", None) if store is not None else None
    if not callable(fn):
        return {}
    try:
        snaps = fn(sids)
        return dict(snaps) if isinstance(snaps, dict) else {}
    except Exception:
        return {}


def _live_activity_snapshot() -> tuple[int, dict[str, dict[str, Any]]]:
    """Return ``(live_rev, {session_id: activity_dict})`` from loaded plugin hooks."""
    rev = get_live_rev()
    merged: dict[str, dict[str, Any]] = {}
    for mod in _plugin_modules():
        fn = getattr(mod, "get_live_activity_snapshot", None)
        if callable(fn):
            try:
                res = fn()
                if isinstance(res, tuple) and len(res) == 2:
                    r_rev, r_map = res
                    rev = max(rev, int(r_rev or 0))
                    if isinstance(r_map, dict):
                        for k, v in r_map.items():
                            if isinstance(v, dict):
                                merged[str(k)] = dict(v)
            except Exception:
                pass
    return rev, merged


def _live_telemetry_payloads(root_swarm_id: str = "") -> list[dict[str, Any]]:
    """Read live telemetry payloads from loaded plugin modules, deduplicating shared stores."""
    payloads: list[dict[str, Any]] = []
    seen_stores: set[int] = set()
    rid = str(root_swarm_id or "").strip()
    for mod in _plugin_modules():
        live_fn = getattr(mod, "get_live_telemetry", None)
        if not callable(live_fn):
            continue
        store = getattr(mod, "LIVE_TELEMETRY", None)
        if store is not None:
            if id(store) in seen_stores:
                continue
            seen_stores.add(id(store))
        try:
            try:
                live = live_fn(root_swarm_id=rid) if rid else live_fn()
            except TypeError:
                live = live_fn()
            if isinstance(live, dict):
                payloads.append(live)
        except Exception:
            pass
    return payloads


def _new_tele_entry(sid: str) -> dict[str, Any]:
    return {
        "session": str(sid),
        "models": [],
        "pure": 0,
        "cached": 0,
        "cacheWrite": 0,
        "out": 0,
        "reasoning": 0,
        "calls": 0,
        "tool_calls": 0,
        "cost": 0.0,
        "cost_usd": 0.0,
        "proc": 0,
        "tokens": 0,
        "rateLimitErrors": 0,
        "first": None,
        "last": None,
        "cacheHitRate": 0.0,
        "cache_hit_pct": 0.0,
        "tpsMean": 0.0,
        "spanSeconds": 0.0,
    }


def _finalize_tele_entry(entry: dict[str, Any]) -> dict[str, Any]:
    pure = int(entry.get("pure") or 0)
    cached = int(entry.get("cached") or 0)
    cwrite = int(entry.get("cacheWrite") or 0)
    out_t = int(entry.get("out") or 0)
    proc = max(int(entry.get("proc") or 0), pure + cached + cwrite + out_t)
    entry["proc"] = proc
    entry["tokens"] = proc
    cost = round(float(entry.get("cost") or 0.0), 6)
    entry["cost"] = cost
    entry["cost_usd"] = cost
    span = max(0.0, float(entry.get("last") or 0) - float(entry.get("first") or 0))
    denom = pure + cached
    rate = (cached / denom) if denom else 0.0
    entry["cacheHitRate"] = rate
    entry["cache_hit_pct"] = round(rate * 100.0, 1) if (denom > 0 and cached > 0) else 0.0
    entry["tpsMean"] = (out_t / span) if span > 0 else 0.0
    entry["spanSeconds"] = span
    return entry


def _empty_tele_totals() -> dict[str, Any]:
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
        "rateLimitErrors": 0,
        "cacheHitRate": 0.0,
        "cache_hit_pct": 0.0,
    }


def _add_tele_totals(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for key in ("pure", "cached", "cacheWrite", "out", "reasoning", "proc", "calls", "tool_calls", "rateLimitErrors"):
        dst[key] = int(dst.get(key, 0) or 0) + int(src.get(key, 0) or 0)
    src_cost = src.get("cost")
    if src_cost is None:
        src_cost = src.get("cost_usd", 0.0)
    dst["cost"] = round(float(dst.get("cost", 0.0) or 0.0) + float(src_cost or 0.0), 6)
    dst["cost_usd"] = dst["cost"]
    denom = int(dst["pure"]) + int(dst["cached"])
    rate = (int(dst["cached"]) / denom) if denom else 0.0
    dst["cacheHitRate"] = rate
    dst["cache_hit_pct"] = round(rate * 100.0, 1) if (denom > 0 and int(dst["cached"]) > 0) else 0.0


def _merge_live_entry_into(target: dict[str, Any], live_entry: dict[str, Any]) -> None:
    for k_dst, k_src in (
        ("pure", "input_tokens"),
        ("cached", "cache_read_tokens"),
        ("cacheWrite", "cache_write_tokens"),
        ("out", "output_tokens"),
        ("reasoning", "reasoning_tokens"),
        ("calls", "calls"),
        ("tool_calls", "tool_calls"),
        ("cost", "cost_usd"),
        ("rateLimitErrors", "rate_limit_errors"),
    ):
        val = live_entry.get(k_src, live_entry.get(k_dst, 0))
        if val is None and k_dst == "calls":
            val = live_entry.get("api_call_count", 0)
        if val is None and k_dst == "cost":
            val = live_entry.get("estimated_cost_usd", 0.0)
        val = val or 0
        if k_dst == "cost":
            target[k_dst] = max(float(target.get(k_dst) or 0.0), float(val))
        else:
            target[k_dst] = max(int(target.get(k_dst) or 0), int(val))
    explicit_tok = int(live_entry.get("tokens") or live_entry.get("proc") or 0)
    if explicit_tok > 0:
        target["proc"] = max(int(target.get("proc") or 0), explicit_tok)
    _finalize_tele_entry(target)


def collect_room_telemetry(
    bus_conn: Any,
    state_conn: Any | None,
    root_id: str,
    scope_ids: list[str] | tuple[str, ...] | set[str] | None = None,
    roster_rows: list[Any] | None = None,
    *,
    extra_sessions: set[str] | list[str] | tuple[str, ...] | None = None,
    extra_live_payloads: list[dict[str, Any]] | None = None,
    tip_to_canonical: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Canonical room telemetry rollup: ``state.db`` filtered by ``WHERE session_id IN (...)``
    (both ``child_session`` and ``tip_session_id``) merged with ``LIVE_TELEMETRY`` and optional sidecar."""
    rid = str(root_id or "").strip()
    sids_list = [str(s) for s in (scope_ids or ()) if s]
    if not sids_list and bus_conn is not None and rid:
        try:
            sids_list = [
                str(r[0])
                for r in bus_conn.execute("SELECT scope_id FROM scopes WHERE root_swarm_id=?", (rid,)).fetchall()
            ]
        except Exception:
            sids_list = []

    rows_src: list[Any] = list(roster_rows) if roster_rows is not None else []
    if roster_rows is None and bus_conn is not None and sids_list:
        try:
            r_cols = _table_columns(bus_conn, "roster")
            tip_sel = "tip_session_id" if "tip_session_id" in r_cols else "'' AS tip_session_id"
            marks = ",".join("?" * len(sids_list))
            rows_src = list(
                bus_conn.execute(
                    f"SELECT scope_id, child_session, {tip_sel} FROM roster WHERE scope_id IN ({marks})",
                    sids_list,
                ).fetchall()
            )
        except Exception:
            rows_src = []

    tip_map: dict[str, str] = dict(tip_to_canonical or {})
    all_sessions: set[str] = set()
    sessions_by_scope: dict[str, set[str]] = {sid: set() for sid in sids_list}
    canonical_members: dict[str, list[str]] = {}

    for rr in rows_src:
        if isinstance(rr, dict):
            sc_id = str(rr.get("scope_id") or "")
            cs = str(rr.get("child_session") or rr.get("session") or "").strip()
            tip = str(rr.get("tip_session_id") or "").strip()
        else:
            keys = rr.keys() if hasattr(rr, "keys") else ()
            sc_id = str(rr["scope_id"] or "") if "scope_id" in keys else str(rr[0] or "")
            cs = str(rr["child_session"] or "").strip() if "child_session" in keys else str(rr[1] or "").strip()
            tip = str(rr["tip_session_id"] or "").strip() if "tip_session_id" in keys else (str(rr[2] or "").strip() if len(rr) > 2 else "")
        if cs:
            all_sessions.add(cs)
            if sc_id:
                sessions_by_scope.setdefault(sc_id, set()).add(cs)
            canonical_members.setdefault(cs, [cs])
        if tip:
            all_sessions.add(tip)
            if cs and tip != cs:
                tip_map[tip] = cs
                if tip not in canonical_members.setdefault(cs, [cs]):
                    canonical_members[cs].append(tip)

    for es in (extra_sessions or ()):
        s_clean = str(es or "").strip()
        if s_clean:
            all_sessions.add(s_clean)
            canon = tip_map.get(s_clean, s_clean)
            lst = canonical_members.setdefault(canon, [canon])
            if s_clean not in lst:
                lst.append(s_clean)

    # Ensure tip_map entries passed via tip_to_canonical are grouped with their canonical session
    for tip_k, canon_v in list(tip_map.items()):
        if tip_k in all_sessions or canon_v in all_sessions:
            all_sessions.add(tip_k)
            all_sessions.add(canon_v)
            lst = canonical_members.setdefault(canon_v, [canon_v])
            if tip_k not in lst:
                lst.append(tip_k)

    # 1. Read state.db strictly filtered with WHERE session_id IN (...)
    db_by_raw: dict[str, dict[str, Any]] = {}
    s_list = sorted(s for s in all_sessions if s)
    owned_sconn = False
    sconn = state_conn
    if s_list and sconn is None:
        state_path = _state_db_path()
        if state_path.exists():
            try:
                sconn = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
                sconn.execute("PRAGMA busy_timeout=5000")
                owned_sconn = True
            except Exception:
                sconn = None

    if s_list and sconn is not None:
        marks = ",".join("?" * len(s_list))
        try:
            smu_cols = _table_columns(sconn, "session_model_usage")
            if smu_cols and "session_id" in smu_cols:
                mod_sel = "model" if "model" in smu_cols else "''"
                inp_sel = "COALESCE(SUM(input_tokens),0)" if "input_tokens" in smu_cols else "0"
                cr_sel = "COALESCE(SUM(cache_read_tokens),0)" if "cache_read_tokens" in smu_cols else "0"
                cw_sel = "COALESCE(SUM(cache_write_tokens),0)" if "cache_write_tokens" in smu_cols else "0"
                out_sel = "COALESCE(SUM(output_tokens),0)" if "output_tokens" in smu_cols else "0"
                reas_sel = "COALESCE(SUM(reasoning_tokens),0)" if "reasoning_tokens" in smu_cols else "0"
                calls_sel = "COALESCE(SUM(api_call_count),0)" if "api_call_count" in smu_cols else "0"
                cost_sel = "COALESCE(SUM(estimated_cost_usd),0.0)" if "estimated_cost_usd" in smu_cols else "0.0"
                first_sel = "MIN(first_seen)" if "first_seen" in smu_cols else "NULL"
                last_sel = "MAX(last_seen)" if "last_seen" in smu_cols else "NULL"
                grp = "GROUP BY session_id, model" if "model" in smu_cols else "GROUP BY session_id"
                try:
                    for sid, model, pure, cached, cwrite, out_t, reasoning, calls, cost_v, first_v, last_v in sconn.execute(
                        f"SELECT session_id, {mod_sel}, {inp_sel}, {cr_sel}, {cw_sel}, {out_sel}, "
                        f"{reas_sel}, {calls_sel}, {cost_sel}, {first_sel}, {last_sel} "
                        f"FROM session_model_usage WHERE session_id IN ({marks}) {grp}",
                        s_list,
                    ):
                        entry = db_by_raw.setdefault(str(sid), _new_tele_entry(str(sid)))
                        if model and str(model) not in entry["models"]:
                            entry["models"].append(str(model))
                        entry["pure"] += int(pure or 0)
                        entry["cached"] += int(cached or 0)
                        entry["cacheWrite"] += int(cwrite or 0)
                        entry["out"] += int(out_t or 0)
                        entry["reasoning"] += int(reasoning or 0)
                        entry["calls"] += int(calls or 0)
                        entry["cost"] += float(cost_v or 0.0)
                        if first_v is not None:
                            entry["first"] = min(x for x in (entry["first"], first_v) if x is not None)
                        if last_v is not None:
                            entry["last"] = max(x for x in (entry["last"], last_v) if x is not None)
                except Exception:
                    pass

            sess_cols_st = _table_columns(sconn, "sessions")
            if "id" in sess_cols_st:
                select_cols = ["id"]
                for col in (
                    "model",
                    "tool_call_count",
                    "estimated_cost_usd",
                    "input_tokens",
                    "cache_read_tokens",
                    "cache_write_tokens",
                    "output_tokens",
                    "reasoning_tokens",
                ):
                    if col in sess_cols_st:
                        select_cols.append(col)
                if len(select_cols) > 1:
                    try:
                        for srow in sconn.execute(
                            f"SELECT {', '.join(select_cols)} FROM sessions WHERE id IN ({marks})",
                            s_list,
                        ):
                            sd = dict(zip(select_cols, srow))
                            sid_k = str(sd["id"])
                            entry = db_by_raw.setdefault(sid_k, _new_tele_entry(sid_k))
                            s_model = str(sd.get("model") or "").strip()
                            if s_model and s_model not in entry["models"]:
                                entry["models"].append(s_model)
                            if "tool_call_count" in sd:
                                entry["tool_calls"] = max(int(entry.get("tool_calls") or 0), int(sd.get("tool_call_count") or 0))
                            if "estimated_cost_usd" in sd:
                                entry["cost"] = max(float(entry.get("cost") or 0.0), float(sd.get("estimated_cost_usd") or 0.0))
                            for k_dst, k_col in (
                                ("pure", "input_tokens"),
                                ("cached", "cache_read_tokens"),
                                ("cacheWrite", "cache_write_tokens"),
                                ("out", "output_tokens"),
                                ("reasoning", "reasoning_tokens"),
                            ):
                                if k_col in sd:
                                    entry[k_dst] = max(int(entry.get(k_dst) or 0), int(sd.get(k_col) or 0))
                    except Exception:
                        pass
            for entry in db_by_raw.values():
                _finalize_tele_entry(entry)
        finally:
            if owned_sconn:
                try:
                    sconn.close()
                except Exception:
                    pass

    # 2. Gather LIVE_TELEMETRY + optional cross-process sidecar telemetry
    live_scopes: dict[str, dict[str, Any]] = {}
    live_sessions: dict[str, dict[str, Any]] = {}
    all_live = list(_live_telemetry_payloads(rid))
    for ep in (extra_live_payloads or ()):
        if isinstance(ep, dict):
            all_live.append(ep)
    for live in all_live:
        raw_sc = live.get("scopes") or live.get("by_scope")
        raw_ss = live.get("sessions") or live.get("by_session")
        if isinstance(raw_sc, dict):
            for k, v in raw_sc.items():
                if isinstance(v, dict):
                    live_scopes[str(k)] = v
        if isinstance(raw_ss, dict):
            for k, v in raw_ss.items():
                if isinstance(v, dict):
                    live_sessions[str(k)] = v

    # 3. Fold raw DB + live into canonical session buckets (combining child_session + tip_session_id)
    by_raw_session: dict[str, dict[str, Any]] = {k: dict(v) for k, v in db_by_raw.items()}
    for sid_l, l_entry in live_sessions.items():
        if sid_l in all_sessions or tip_map.get(sid_l, sid_l) in all_sessions:
            t_raw = by_raw_session.setdefault(sid_l, _new_tele_entry(sid_l))
            _merge_live_entry_into(t_raw, l_entry)

    by_canonical: dict[str, dict[str, Any]] = {}
    simple_by_session: dict[str, dict[str, Any]] = {}
    token_parts: dict[str, dict[str, int]] = {}

    for canon, distinct_sids in canonical_members.items():
        merged: dict[str, Any] | None = None
        for dsid in distinct_sids:
            db_t = db_by_raw.get(dsid)
            if db_t:
                if merged is None:
                    merged = _new_tele_entry(canon)
                for k in ("pure", "cached", "cacheWrite", "out", "reasoning", "calls", "tool_calls"):
                    merged[k] = int(merged[k]) + int(db_t.get(k) or 0)
                merged["cost"] = float(merged["cost"]) + float(db_t.get("cost") or 0.0)
                for md in db_t.get("models") or []:
                    if md not in merged["models"]:
                        merged["models"].append(md)
                if db_t.get("first") is not None:
                    merged["first"] = min(x for x in (merged["first"], db_t["first"]) if x is not None)
                if db_t.get("last") is not None:
                    merged["last"] = max(x for x in (merged["last"], db_t["last"]) if x is not None)
            ls = live_sessions.get(dsid)
            if isinstance(ls, dict):
                if merged is None:
                    merged = _new_tele_entry(canon)
                _merge_live_entry_into(merged, ls)
        if merged is not None:
            _finalize_tele_entry(merged)
            by_canonical[canon] = merged
            simple_by_session[canon] = {
                "calls": int(merged["calls"]),
                "tool_calls": int(merged["tool_calls"]),
                "tokens": int(merged["proc"]),
                "cost_usd": round(float(merged["cost"]), 4),
            }
            token_parts[canon] = {
                "pure": int(merged["pure"]),
                "cached": int(merged["cached"]),
                "cache_write": int(merged["cacheWrite"]),
                "output": int(merged["out"]),
            }

    # 4. Direct per-scope totals + scope costs
    by_scope: dict[str, dict[str, Any]] = {sid: _empty_tele_totals() for sid in sids_list}
    for sid, sess_set in sessions_by_scope.items():
        dst = by_scope.setdefault(sid, _empty_tele_totals())
        for cs in sess_set:
            ct = by_canonical.get(cs)
            if ct:
                _add_tele_totals(dst, ct)
    for sid in list(by_scope):
        lsc = live_scopes.get(sid)
        if isinstance(lsc, dict):
            _merge_live_entry_into(by_scope[sid], lsc)
    scope_costs = {sid: round(float(t.get("cost") or 0.0), 4) for sid, t in by_scope.items()}

    return {
        "by_raw_session": by_raw_session,
        "by_canonical": by_canonical,
        "simple_by_session": simple_by_session,
        "token_parts": token_parts,
        "by_scope": by_scope,
        "scope_costs": scope_costs,
        "live_scopes": live_scopes,
        "live_sessions": live_sessions,
        "tip_to_canonical": tip_map,
    }


def _collect_session_telemetry(
    sessions: set[str],
    tip_to_canonical: dict[str, str] | None = None,
    root_swarm_id: str = "",
    *,
    extra_live_payloads: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, int]]]:
    """Merge ``state.db`` usage with ``LIVE_TELEMETRY`` via unified ``collect_room_telemetry``."""
    res = collect_room_telemetry(
        None,
        None,
        root_swarm_id,
        extra_sessions=sessions,
        extra_live_payloads=extra_live_payloads,
        tip_to_canonical=tip_to_canonical,
    )
    return res["simple_by_session"], res["token_parts"]


def _session_telemetry_map(
    sessions: set[str],
    tip_to_canonical: dict[str, str] | None = None,
    root_swarm_id: str = "",
) -> dict[str, dict[str, Any]]:
    """Merge ``state.db`` usage with in-memory ``LIVE_TELEMETRY`` per canonical session."""
    out, _ = _collect_session_telemetry(sessions, tip_to_canonical, root_swarm_id=root_swarm_id)
    return out


def _build_cache_efficiency_summary(
    tokens_or_sessions: dict[str, dict[str, int]] | set[str],
    tip_to_canonical: dict[str, str] | None = None,
    root_swarm_id: str = "",
    session_tele: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute aggregate token counts and real ``cache_hit_pct`` from ``state.db`` + live usage."""
    if isinstance(tokens_or_sessions, set):
        tele_map, tok_parts = _collect_session_telemetry(
            tokens_or_sessions, tip_to_canonical, root_swarm_id=root_swarm_id
        )
    else:
        tok_parts = tokens_or_sessions or {}
        tele_map = session_tele or {}
    pure_total = sum(int((v or {}).get("pure") or 0) for v in tok_parts.values())
    cached_total = sum(int((v or {}).get("cached") or 0) for v in tok_parts.values())
    cwrite_total = sum(int((v or {}).get("cache_write") or 0) for v in tok_parts.values())
    output_total = sum(int((v or {}).get("output") or 0) for v in tok_parts.values())
    denom = pure_total + cached_total
    cache_hit_pct = round((cached_total / denom) * 100.0, 1) if (denom > 0 and cached_total > 0) else 0.0
    calls_total = sum(int((v or {}).get("calls") or 0) for v in tele_map.values())
    tool_calls_total = sum(int((v or {}).get("tool_calls") or 0) for v in tele_map.values())
    cost_total = round(sum(float((v or {}).get("cost_usd") or 0.0) for v in tele_map.values()), 4)
    return {
        "input_tokens": pure_total,
        "cache_read_tokens": cached_total,
        "cache_write_tokens": cwrite_total,
        "output_tokens": output_total,
        "cache_hit_pct": cache_hit_pct,
        "calls": calls_total,
        "tool_calls": tool_calls_total,
        "cost_usd": cost_total,
    }


_STATE_MODEL_LRU_MAX = 512
_STATE_MODEL_LRU_LOCK = threading.RLock()
_STATE_MODEL_LRU: OrderedDict[tuple[str, str], str] = OrderedDict()


def _session_models_and_activity_from_state_db(
    model_sessions: set[str],
    activity_sessions: set[str],
    bin_start_ts: float,
    bin_end_ts: float,
) -> tuple[dict[str, str], dict[str, list[float]]]:
    models_out: dict[str, str] = {}
    ts_out: dict[str, list[float]] = {}
    all_s = model_sessions | activity_sessions
    if not all_s:
        return models_out, ts_out
    state_path = _state_db_path()
    if not state_path.exists():
        return models_out, ts_out
    sp_key = str(state_path)
    missing_model_sessions: list[str] = []
    if model_sessions:
        with _STATE_MODEL_LRU_LOCK:
            for sid in sorted(s for s in model_sessions if s):
                cached = _STATE_MODEL_LRU.get((sp_key, sid))
                if cached:
                    _STATE_MODEL_LRU.move_to_end((sp_key, sid))
                    models_out[sid] = cached
                else:
                    missing_model_sessions.append(sid)
    need_activity = bool(activity_sessions and bin_end_ts > bin_start_ts)
    if not missing_model_sessions and not need_activity:
        return models_out, ts_out
    try:
        sconn = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
        sconn.execute("PRAGMA busy_timeout=5000")
        try:
            if missing_model_sessions:
                marks = ",".join("?" * len(missing_model_sessions))
                fetched_models: list[tuple[str, str]] = []
                for sid, model in sconn.execute(
                    f"SELECT id, model FROM sessions WHERE id IN ({marks})",
                    missing_model_sessions,
                ):
                    if model:
                        m_str = str(model)
                        s_str = str(sid)
                        models_out[s_str] = m_str
                        fetched_models.append((s_str, m_str))
                if fetched_models:
                    with _STATE_MODEL_LRU_LOCK:
                        for s_str, m_str in fetched_models:
                            k = (sp_key, s_str)
                            _STATE_MODEL_LRU[k] = m_str
                            _STATE_MODEL_LRU.move_to_end(k)
                            while len(_STATE_MODEL_LRU) > _STATE_MODEL_LRU_MAX:
                                _STATE_MODEL_LRU.popitem(last=False)
            if need_activity:
                a_list = sorted(s for s in activity_sessions if s)
                if a_list:
                    marks = ",".join("?" * len(a_list))
                    for sid, ts_val in sconn.execute(
                        f"SELECT session_id, timestamp FROM messages "
                        f"WHERE session_id IN ({marks}) AND timestamp>=? AND timestamp<=?",
                        (*a_list, float(bin_start_ts), float(bin_end_ts)),
                    ):
                        if ts_val is not None:
                            ts_out.setdefault(str(sid), []).append(float(ts_val))
        except sqlite3.OperationalError:
            pass
        finally:
            sconn.close()
    except Exception:
        pass
    return models_out, ts_out


def _scope_cost_map(
    conn: Any,
    scope_rows: list[dict[str, Any]],
    root_swarm_id: str = "",
    *,
    roster_rows: list[Any] | None = None,
    extra_live_payloads: list[dict[str, Any]] | None = None,
) -> dict[str, float]:
    """Best-effort read-only cost lookup per scope_id via canonical ``collect_room_telemetry``."""
    if not scope_rows:
        return {}
    rid = str(root_swarm_id or "").strip() or next(
        (str(s.get("root_swarm_id") or s.get("scope_id") or "") for s in scope_rows if s.get("root_swarm_id") or s.get("scope_id")),
        "",
    )
    scope_ids = [str(s["scope_id"]) for s in scope_rows]
    res = collect_room_telemetry(
        conn,
        None,
        rid,
        scope_ids,
        roster_rows=roster_rows,
        extra_live_payloads=extra_live_payloads,
    )
    return {sid: round(float(res["scope_costs"].get(sid, 0.0)), 4) for sid in scope_ids}


def _read_cross_process_sidecar(
    db_key: str,
    cur_pid: int,
    root_swarm_id: str = "",
) -> dict[str, Any] | None:
    """Union every fresh per-writer ``live_state.<pid>.<boot_epoch>.json`` shard.

    Multiple processes can be attached to the same bus dir (CLI + gateway/Desktop),
    so the reader must merge all shards written by *other* PIDs instead of reading a
    single last-writer ``live_state.json``. The legacy file is still merged for
    compatibility, and ``root_swarm_id`` keeps the merge inside this room.
    """
    if not db_key or db_key == ":memory:":
        return None
    eh = _event_hub_module()
    if eh is None:
        return None
    bus_dir = Path(db_key).parent
    cur = int(cur_pid or 0)
    rid = str(root_swarm_id or "").strip()

    union_fn = getattr(eh, "read_live_state_union", None)
    if callable(union_fn):
        try:
            merged = union_fn(bus_dir, exclude_pid=cur, root_swarm_id=rid)
        except TypeError:  # older facade without the room/exclude keywords
            try:
                merged = union_fn(bus_dir, exclude_pid=cur)
            except Exception:
                merged = None
        except Exception:
            merged = None
        if isinstance(merged, dict) and merged:
            return merged

    # Fallback: legacy single-file read (older installs, or a dir with only a mirror).
    read_fn = getattr(eh, "read_live_state_sidecar", None)
    if not callable(read_fn):
        return None
    try:
        try:
            sc = read_fn(bus_dir, exclude_pid=cur, root_swarm_id=rid, require_alive=True)
        except TypeError:
            # A reader that cannot apply the room filter + PID liveness fence cannot be
            # trusted with another writer's mirror: fail closed instead of merging it raw.
            return None
        if isinstance(sc, dict) and sc:
            return sc
    except Exception:
        pass
    return None

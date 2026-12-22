"""Unified room telemetry, live activity/stream snapshots, state.db LRU, and cross-process sidecar.

Wave 28.1A: every host session-store read goes through ``_host/sdk_compat``
(``StateReader``), so this module carries no ``state.db`` SQL, no hand-built ``mode=ro`` URI
and no ``sqlite3.connect`` of its own. A host that ships ``open_persistence_reader`` is read
through the public repositories; one that predates it (or a pruned/test-shaped store) falls
back to the bounded read-only legacy read inside ``sdk_compat`` — one capability degrades,
this module never changes.
"""

from __future__ import annotations

from collections import OrderedDict
import importlib
import importlib.util
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .room_auth import (
    _event_hub_module,
    _plugin_modules,
    _state_db_path,
    _table_columns,
    load_bus,
)

#: One stable ``sys.modules`` key for the SDK glue, shared with ``_runner.host_adapter``.
_SDK_MODULE_KEY = "hermes_swarm_sdk_compat"
_SDK_TARGET = Path(__file__).resolve().parent.parent / "_host" / "sdk_compat.py"


def _sdk_module() -> Any:
    """``_host/sdk_compat`` for this process (package import first, then one path load)."""
    cached = sys.modules.get(_SDK_MODULE_KEY)
    if cached is not None:
        return cached
    pkg = str(__package__ or "")
    if pkg.endswith("._board"):
        pkg = pkg[: -len("._board")]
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


def _state_store_path() -> Path:
    """``<hermes home>/state.db`` from the SDK seam, with the board's own resolver as fallback.

    The SDK answer wins (it honours the host's context-local profile), but when that path holds no
    store *and* the pre-28 resolver names one that does, the store this plugin read before wave 28
    is still the store it reads now — a host profile override must not hide it.
    """
    legacy = _state_db_path()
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


def _state_reader(state_conn: Any | None) -> tuple[Any, bool]:
    """``(reader, owned)`` over a caller's handle or a read-only handle on ``state.db``.

    ``(None, False)`` when the glue cannot load or the host store does not exist: this module
    then answers exactly like a missing ``state.db`` always did (empty, never raising).
    """
    sdk = _sdk_module()
    if sdk is None:
        return None, False
    try:
        if state_conn is not None:
            return sdk.reader_for(state_conn), False
        path = _state_store_path()
        if not path.is_file():
            return None, False
        return sdk.state_reader(path), True
    except Exception:
        return None, False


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
        "steps": 0,
        "tool_calls": 0,
        "cost": 0.0,
        "cost_usd": 0.0,
        "cost_status": "unknown",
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
    calls_n = max(0, int(entry.get("calls") or 0))
    tc_n = max(0, int(entry.get("tool_calls") or 0))
    steps_n = max(int(entry.get("steps") or 0), tc_n, calls_n)
    entry["calls"] = calls_n
    entry["tool_calls"] = tc_n
    entry["steps"] = steps_n
    cost = round(float(entry.get("cost") or 0.0), 6)
    entry["cost"] = cost
    entry["cost_usd"] = cost
    cur_cs = str(entry.get("cost_status") or "").strip().lower()
    if cost <= 0.0:
        entry["cost_status"] = "unknown"
    elif cur_cs in ("priced", "estimated"):
        entry["cost_status"] = cur_cs
    else:
        entry["cost_status"] = "priced"
    span = max(0.0, float(entry.get("last") or 0) - float(entry.get("first") or 0))
    denom = pure + cached
    rate = (cached / denom) if denom else 0.0
    entry["cacheHitRate"] = rate
    entry["cache_hit_pct"] = round(rate * 100.0, 1) if (denom > 0 and cached > 0) else 0.0
    entry["tpsMean"] = (out_t / span) if span > 0 else 0.0
    entry["spanSeconds"] = span
    return entry


# ── Wave 28.19: Radix cross-agent prefix cache telemetry seam ────────────────
def _radix_module() -> Any:
    """Resolve ``_runner.packets.radix`` without failing on partial/bare loads."""
    pkg = str(__package__ or "").partition(".")[0]
    candidates = []
    if pkg:
        candidates.append(f"{pkg}._runner.packets.radix")
    candidates.extend(["hermes_swarm._runner.packets.radix", "packages.plugin._runner.packets.radix"])
    for name in candidates:
        mod = sys.modules.get(name)
        if mod is not None and callable(getattr(mod, "scope_prefix_stats", None)):
            return mod
    for name in candidates:
        try:
            mod = importlib.import_module(name)
            if callable(getattr(mod, "scope_prefix_stats", None)):
                return mod
        except Exception:
            pass
    return None


def _radix_scope_stats(scope_id: str) -> dict[str, Any]:
    mod = _radix_module()
    fn = getattr(mod, "scope_prefix_stats", None) if mod is not None else None
    if not callable(fn):
        return {}
    try:
        st = fn(str(scope_id or ""))
        return dict(st) if isinstance(st, dict) else {}
    except Exception:
        return {}


def _radix_default_stats(scope_ids: Any = None) -> dict[str, Any]:
    mod = _radix_module()
    if mod is None:
        return {}
    try:
        ids = [str(s) for s in (scope_ids or []) if str(s or "").strip()]
        if ids:
            agents = 0
            share_weighted = 0.0
            total_sum = 0
            saved = 0
            for sid in ids:
                st = mod.scope_prefix_stats(sid) or {}
                n = int(st.get("agents") or 0)
                if n <= 0:
                    continue
                agents += n
                total_chars = int(st.get("total_chars") or 0)
                total_sum += total_chars
                share_weighted += float(st.get("cross_agent_prefix_share_pct") or 0.0) * total_chars
                saved += int(st.get("prefill_tokens_saved") or 0)
            if agents > 0 and total_sum > 0:
                return {
                    "agents": agents,
                    "cross_agent_prefix_share_pct": round(share_weighted / total_sum, 1),
                    "prefill_tokens_saved": int(saved),
                }
        latest_fn = getattr(mod, "latest_prefix_stats", None)
        if callable(latest_fn):
            st = latest_fn() or {}
            if isinstance(st, dict) and int(st.get("agents") or 0) > 0:
                return dict(st)
        agg_fn = getattr(mod, "aggregate_prefix_stats", None)
        if callable(agg_fn):
            st = agg_fn() or {}
            if isinstance(st, dict):
                return dict(st)
    except Exception:
        pass
    return {}


def _empty_tele_totals() -> dict[str, Any]:
    return {
        "pure": 0,
        "cached": 0,
        "cacheWrite": 0,
        "out": 0,
        "reasoning": 0,
        "proc": 0,
        "calls": 0,
        "steps": 0,
        "tool_calls": 0,
        "cost": 0.0,
        "cost_usd": 0.0,
        "cost_status": "unknown",
        "rateLimitErrors": 0,
        "cacheHitRate": 0.0,
        "cache_hit_pct": 0.0,
        "cross_agent_prefix_share_pct": 0.0,
        "prefill_tokens_saved": 0,
    }


def _add_tele_totals(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for key in ("pure", "cached", "cacheWrite", "out", "reasoning", "proc", "calls", "steps", "tool_calls", "rateLimitErrors", "prefill_tokens_saved"):
        dst[key] = int(dst.get(key, 0) or 0) + int(src.get(key, 0) or 0)
    src_cost = src.get("cost")
    if src_cost is None:
        src_cost = src.get("cost_usd", 0.0)
    src_cost_f = float(src_cost or 0.0)
    dst["cost"] = round(float(dst.get("cost", 0.0) or 0.0) + src_cost_f, 6)
    dst["cost_usd"] = dst["cost"]
    if src_cost_f > 0.0:
        dst["cost_status"] = _merge_cost_status(dst.get("cost_status"), src.get("cost_status") or "priced")
    denom = int(dst["pure"]) + int(dst["cached"])
    rate = (int(dst["cached"]) / denom) if denom else 0.0
    dst["cacheHitRate"] = rate
    dst["cache_hit_pct"] = round(rate * 100.0, 1) if (denom > 0 and int(dst["cached"]) > 0) else 0.0


def merge_cost_status(*statuses: Any) -> str:
    """Canonical precedence: ``priced`` (reported provider USD) > ``estimated`` > ``unknown``.

    Normalizes ``"reported"`` -> ``"priced"`` and ``"api_equiv_estimated"`` -> ``"estimated"``.
    """
    best = "unknown"
    for raw in statuses:
        s = str(raw or "").strip().lower()
        if s in ("priced", "reported"):
            return "priced"
        if s in ("estimated", "api_equiv_estimated"):
            best = "estimated"
    return best


_merge_cost_status = merge_cost_status


def _price_usage_helper() -> Any:
    """Lazy resolver for ``_hooks.telemetry_budget.price_usage_via_host`` (zero import cycles)."""
    pkg = str(__package__ or "").partition(".")[0]
    candidates = []
    if pkg:
        candidates.append(f"{pkg}._hooks.telemetry_budget")
    candidates.extend(["_hooks.telemetry_budget", "hermes_swarm._hooks.telemetry_budget", "packages.plugin._hooks.telemetry_budget"])
    for name in candidates:
        mod = sys.modules.get(name)
        fn = getattr(mod, "price_usage_via_host", None) if mod is not None else None
        if callable(fn):
            return fn
    for name in candidates:
        try:
            mod = importlib.import_module(name)
            fn = getattr(mod, "price_usage_via_host", None)
            if callable(fn):
                return fn
        except Exception:
            pass
    return None


def _merge_live_entry_into(target: dict[str, Any], live_entry: dict[str, Any]) -> None:
    live_cost_status = ""
    for k_dst, k_src in (
        ("pure", "input_tokens"),
        ("cached", "cache_read_tokens"),
        ("cacheWrite", "cache_write_tokens"),
        ("out", "output_tokens"),
        ("reasoning", "reasoning_tokens"),
        ("calls", "calls"),
        ("steps", "steps"),
        ("tool_calls", "tool_calls"),
        ("cost", "cost_usd"),
        ("rateLimitErrors", "rate_limit_errors"),
    ):
        val = live_entry.get(k_src, live_entry.get(k_dst, 0))
        if val is None and k_dst in ("calls", "steps"):
            val = live_entry.get("api_calls", live_entry.get("api_call_count", 0))
        if k_dst == "steps" and not val:
            val = max(
                int(live_entry.get("tool_calls") or 0),
                int(live_entry.get("calls") or live_entry.get("api_calls") or live_entry.get("api_call_count") or 0),
            )
        if k_dst == "cost":
            base_cost_f = 0.0
            try:
                base_cost_f = float(val or 0.0)
            except (TypeError, ValueError):
                base_cost_f = 0.0
            if base_cost_f > 0.0:
                basis_low = str(live_entry.get("cost_basis") or "").strip().lower()
                st_low = str(live_entry.get("cost_status") or "").strip().lower()
                rep_pos = False
                try:
                    rep_pos = float(live_entry.get("reported_cost_usd") or 0.0) > 0.0
                except (TypeError, ValueError):
                    rep_pos = False
                est_pos = False
                try:
                    est_pos = float(live_entry.get("estimated_api_equiv_usd") or 0.0) > 0.0
                except (TypeError, ValueError):
                    est_pos = False
                if rep_pos:
                    live_cost_status = "priced"
                elif basis_low == "api_equiv_estimated" or st_low == "estimated" or (est_pos and not rep_pos):
                    live_cost_status = "estimated"
                else:
                    live_cost_status = "priced"
            else:
                for alt_ck in ("reported_cost_usd", "estimated_api_equiv_usd", "estimated_cost_usd"):
                    alt_v = live_entry.get(alt_ck)
                    if alt_v is None:
                        continue
                    try:
                        if float(alt_v) > 0.0:
                            val = alt_v
                            live_cost_status = "priced" if alt_ck == "reported_cost_usd" else "estimated"
                            break
                    except (TypeError, ValueError):
                        continue
        val = val or 0
        if k_dst == "cost":
            target[k_dst] = max(float(target.get(k_dst) or 0.0), float(val))
            if live_cost_status:
                target["cost_status"] = _merge_cost_status(target.get("cost_status"), live_cost_status)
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
    """Canonical room telemetry rollup: host session usage for this room's sessions (``child_session``
    and ``tip_session_id``, read through ``_host/sdk_compat.StateReader``) merged with ``LIVE_TELEMETRY``
    and an optional cross-process sidecar."""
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

    # 1. Read the host session store strictly filtered to this room's sessions
    db_by_raw: dict[str, dict[str, Any]] = {}
    s_list = sorted(s for s in all_sessions if s)
    reader, owned_reader = _state_reader(state_conn) if s_list else (None, False)
    if s_list and reader is not None:
        try:
            price_fn = _price_usage_helper()
            per_model_by_sid: dict[str, list[Any]] = dict(reader.usage_by_session_model(s_list) or {})
            for sid, per_model in per_model_by_sid.items():
                entry = db_by_raw.setdefault(str(sid), _new_tele_entry(str(sid)))
                for row in per_model or ():
                    model = str(row.get("model") or "")
                    if model and model not in entry["models"]:
                        entry["models"].append(model)
                    entry["pure"] += int(row.get("input_tokens") or 0)
                    entry["cached"] += int(row.get("cache_read_tokens") or 0)
                    entry["cacheWrite"] += int(row.get("cache_write_tokens") or 0)
                    entry["out"] += int(row.get("output_tokens") or 0)
                    entry["reasoning"] += int(row.get("reasoning_tokens") or 0)
                    entry["calls"] += int(row.get("api_call_count") or 0)
                    row_cost = float(row.get("estimated_cost_usd") or 0.0)
                    entry["cost"] += row_cost
                    if row_cost > 0.0:
                        entry["cost_status"] = _merge_cost_status(entry.get("cost_status"), "priced")
                    if row.get("first_seen") is not None:
                        entry["first"] = min(x for x in (entry["first"], row["first_seen"]) if x is not None)
                    if row.get("last_seen") is not None:
                        entry["last"] = max(x for x in (entry["last"], row["last_seen"]) if x is not None)
            for sid, row in (reader.session_rows(s_list) or {}).items():
                entry = db_by_raw.setdefault(str(sid), _new_tele_entry(str(sid)))
                s_model = str(row.get("model") or "").strip()
                if s_model and s_model not in entry["models"]:
                    entry["models"].append(s_model)
                if "tool_call_count" in row:
                    entry["tool_calls"] = max(int(entry.get("tool_calls") or 0), int(row.get("tool_call_count") or 0))
                if "estimated_cost_usd" in row:
                    sess_cost = float(row.get("estimated_cost_usd") or 0.0)
                    if sess_cost > 0.0:
                        entry["cost"] = max(float(entry.get("cost") or 0.0), sess_cost)
                        entry["cost_status"] = _merge_cost_status(entry.get("cost_status"), "priced")
                for k_dst, k_col in (
                    ("pure", "input_tokens"),
                    ("cached", "cache_read_tokens"),
                    ("cacheWrite", "cache_write_tokens"),
                    ("out", "output_tokens"),
                    ("reasoning", "reasoning_tokens"),
                ):
                    if k_col in row:
                        entry[k_dst] = max(int(entry.get(k_dst) or 0), int(row.get(k_col) or 0))
            # Tightening #5: re-price zero-cost state.db per-model token rows via host pricing as "estimated"
            if callable(price_fn):
                for sid, per_model in per_model_by_sid.items():
                    entry = db_by_raw.get(str(sid))
                    if entry is None or float(entry.get("cost") or 0.0) > 0.0:
                        continue
                    re_total = 0.0
                    for row in per_model or ():
                        model = str(row.get("model") or "").strip()
                        if not model:
                            continue
                        try:
                            priced = price_fn(
                                {
                                    "input_tokens": int(row.get("input_tokens") or 0),
                                    "output_tokens": int(row.get("output_tokens") or 0),
                                    "cache_read_tokens": int(row.get("cache_read_tokens") or 0),
                                    "cache_write_tokens": int(row.get("cache_write_tokens") or 0),
                                    "reasoning_tokens": int(row.get("reasoning_tokens") or 0),
                                    "request_count": max(1, int(row.get("api_call_count") or 1)),
                                },
                                model=model,
                            )
                        except Exception:
                            priced = None
                        amt = priced.get("cost_usd") if isinstance(priced, Mapping) and priced.get("ok") else None
                        if amt is not None:
                            try:
                                amt_f = float(amt)
                                if amt_f > 0.0:
                                    re_total += amt_f
                            except (TypeError, ValueError):
                                pass
                    if re_total > 0.0:
                        entry["cost"] = round(re_total, 6)
                        entry["cost_status"] = "estimated"
            # Trajectory step count floor: every executed tool call (read/write/patch/terminal)
            # and every assistant turn in state.db counts as a real agent step.
            if state_conn is not None and s_list:
                try:
                    sdk_m = _sdk_module()
                    asst_counts = (
                        sdk_m.count_assistant_messages_by_session(state_conn, s_list)
                        if sdk_m is not None and callable(getattr(sdk_m, "count_assistant_messages_by_session", None))
                        else {}
                    )
                    for sid_row, asst_i in asst_counts.items():
                        if sid_row and asst_i > 0:
                            ent = db_by_raw.setdefault(str(sid_row), _new_tele_entry(str(sid_row)))
                            ent["calls"] = max(int(ent.get("calls") or 0), asst_i)
                    tool_counts = (
                        sdk_m.count_tool_messages_by_session(state_conn, s_list)
                        if sdk_m is not None and callable(getattr(sdk_m, "count_tool_messages_by_session", None))
                        else {}
                    )
                    for sid_row, tool_i in tool_counts.items():
                        if sid_row and tool_i > 0:
                            ent = db_by_raw.setdefault(str(sid_row), _new_tele_entry(str(sid_row)))
                            ent["tool_calls"] = max(int(ent.get("tool_calls") or 0), tool_i)
                except Exception:
                    pass
            for entry in db_by_raw.values():
                _finalize_tele_entry(entry)
        finally:
            if owned_reader:
                try:
                    reader.close()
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
                for k in ("pure", "cached", "cacheWrite", "out", "reasoning", "calls", "steps", "tool_calls"):
                    merged[k] = int(merged[k]) + int(db_t.get(k) or 0)
                db_cost_v = float(db_t.get("cost") or 0.0)
                merged["cost"] = float(merged["cost"]) + db_cost_v
                if db_cost_v > 0.0:
                    merged["cost_status"] = _merge_cost_status(merged.get("cost_status"), db_t.get("cost_status") or "priced")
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
                "steps": int(merged["steps"]),
                "tool_calls": int(merged["tool_calls"]),
                "tokens": int(merged["proc"]),
                "cost_usd": round(float(merged["cost"]), 4),
                "cost_status": str(merged.get("cost_status") or "unknown"),
            }
            token_parts[canon] = {
                "pure": int(merged["pure"]),
                "cached": int(merged["cached"]),
                "cache_write": int(merged["cacheWrite"]),
                "output": int(merged["out"]),
                "reasoning": int(merged["reasoning"]),
            }

    # 4. Direct per-scope totals + scope costs (one canonical session bucket per scope — never
    # double-merge aggregate live_scopes on top of sessions already folded into by_canonical).
    by_scope: dict[str, dict[str, Any]] = {sid: _empty_tele_totals() for sid in sids_list}
    for sid, sess_set in sessions_by_scope.items():
        dst = by_scope.setdefault(sid, _empty_tele_totals())
        for cs in sess_set:
            ct = by_canonical.get(cs)
            if ct:
                _add_tele_totals(dst, ct)
    # Fold persisted scope_metrics.forensics cost (survives gateway restarts) when live/DB cost is 0.0.
    fx_reports: dict[str, dict[str, Any]] = {}
    if bus_conn is not None and sids_list:
        try:
            fx_data = collect_room_forensics(bus_conn, sids_list, rid)
            if isinstance(fx_data.get("by_scope_reports"), Mapping):
                fx_reports = {str(k): dict(v) for k, v in fx_data["by_scope_reports"].items() if isinstance(v, Mapping)}
        except Exception:
            fx_reports = {}

    for sid in list(by_scope):
        lsc = live_scopes.get(sid)
        if isinstance(lsc, dict) and not sessions_by_scope.get(sid):
            _merge_live_entry_into(by_scope[sid], lsc)
        if float(by_scope[sid].get("cost") or 0.0) <= 0.0:
            fx_rep = fx_reports.get(sid) or {}
            if fx_rep.get("found"):
                fx_tot = fx_rep.get("totals") if isinstance(fx_rep.get("totals"), Mapping) else {}
                fx_rep_cost = float(fx_tot.get("reported_cost_usd") or 0.0)
                fx_est_cost = float(fx_tot.get("estimated_api_equiv_usd") or 0.0)
                if fx_rep_cost > 0.0 or fx_est_cost > 0.0:
                    chosen_cost = fx_rep_cost if fx_rep_cost > 0.0 else fx_est_cost
                    chosen_status = "priced" if fx_rep_cost > 0.0 else "estimated"
                    by_scope[sid]["cost"] = round(chosen_cost, 6)
                    by_scope[sid]["cost_usd"] = by_scope[sid]["cost"]
                    by_scope[sid]["cost_status"] = chosen_status
                    fx_seats = fx_rep.get("seats") if isinstance(fx_rep.get("seats"), list) else []
                    for seat in fx_seats:
                        if not isinstance(seat, Mapping):
                            continue
                        s_id = str(seat.get("session_id") or "").strip()
                        if not s_id:
                            continue
                        s_canon = tip_map.get(s_id, s_id)
                        s_rep = float(seat.get("reported_cost_usd") or 0.0)
                        s_est = float(seat.get("estimated_api_equiv_usd") or 0.0)
                        s_chosen = s_rep if s_rep > 0.0 else s_est
                        s_status = "priced" if s_rep > 0.0 else ("estimated" if s_est > 0.0 else "unknown")
                        if s_chosen > 0.0:
                            ct = by_canonical.setdefault(s_canon, _new_tele_entry(s_canon))
                            if float(ct.get("cost") or 0.0) <= 0.0:
                                ct["cost"] = round(s_chosen, 6)
                                ct["cost_usd"] = ct["cost"]
                                ct["cost_status"] = s_status
                                _finalize_tele_entry(ct)
                                simple_by_session[s_canon] = {
                                    "calls": int(ct["calls"]),
                                    "steps": int(ct["steps"]),
                                    "tool_calls": int(ct["tool_calls"]),
                                    "tokens": int(ct["proc"]),
                                    "cost_usd": round(float(ct["cost"]), 4),
                                    "cost_status": str(ct.get("cost_status") or "unknown"),
                                }
                                token_parts.setdefault(
                                    s_canon,
                                    {
                                        "pure": int(ct["pure"]),
                                        "cached": int(ct["cached"]),
                                        "cache_write": int(ct["cacheWrite"]),
                                        "output": int(ct["out"]),
                                        "reasoning": int(ct["reasoning"]),
                                    },
                                )
        _rst = _radix_scope_stats(sid)
        if _rst and int(_rst.get("agents") or 0) > 0:
            by_scope[sid]["cross_agent_prefix_share_pct"] = float(
                _rst.get("cross_agent_prefix_share_pct") or 0.0
            )
            by_scope[sid]["prefill_tokens_saved"] = int(_rst.get("prefill_tokens_saved") or 0)
    scope_costs = {sid: round(float(t.get("cost") or 0.0), 4) for sid, t in by_scope.items()}
    scope_cost_statuses = {
        sid: (
            str(t.get("cost_status") or "unknown")
            if float(t.get("cost") or 0.0) > 0.0
            else "unknown"
        )
        for sid, t in by_scope.items()
    }

    return {
        "by_raw_session": by_raw_session,
        "by_canonical": by_canonical,
        "simple_by_session": simple_by_session,
        "token_parts": token_parts,
        "by_scope": by_scope,
        "scope_costs": scope_costs,
        "scope_cost_statuses": scope_cost_statuses,
        "live_scopes": live_scopes,
        "live_sessions": live_sessions,
        "tip_to_canonical": tip_map,
    }


def collect_room_forensics(
    bus_conn: Any,
    scope_ids: list[str] | tuple[str, ...] | set[str] | None = None,
    root_id: str = "",
) -> dict[str, Any]:
    """Wave 29.0: aggregate per-scope FinOps forensics reports into one room payload.

    Reads only the additive ``runtime_kv`` ``scope_metrics.forensics`` blob via the bus owner;
    a missing/older store yields an empty-but-valid report and never raises.
    """
    bus_mod = load_bus()
    report_fn = getattr(bus_mod, "finops_scope_report", None) if bus_mod is not None else None
    merge_fn = getattr(bus_mod, "finops_merge_reports", None) if bus_mod is not None else None
    ids = [str(s) for s in (scope_ids or ()) if s]
    if not ids and bus_conn is not None and str(root_id or "").strip():
        try:
            ids = [
                str(r[0])
                for r in bus_conn.execute(
                    "SELECT scope_id FROM scopes WHERE root_swarm_id=?", (str(root_id),)
                ).fetchall()
            ]
        except Exception:
            ids = []
    reports: list[dict[str, Any]] = []
    if callable(report_fn) and bus_conn is not None:
        for sid in ids:
            try:
                rep = report_fn(bus_conn, sid)
                if isinstance(rep, Mapping):
                    reports.append(dict(rep))
            except Exception:
                continue
    if callable(merge_fn):
        try:
            merged = dict(merge_fn(reports) or {})
        except Exception:
            merged = {}
    else:
        merged = {}
    if not merged:
        merged = {"totals": {}, "seats": [], "by_scope": {}, "by_role": {}, "protocol_tools": {}, "domain_tools": {}}
    merged["ok"] = True
    merged["by_scope_reports"] = {str(r.get("scope_id") or ""): r for r in reports}
    return merged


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
    *,
    scope_ids: list[str] | tuple[str, ...] | set[str] | None = None,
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
    reasoning_total = sum(int((v or {}).get("reasoning") or 0) for v in tok_parts.values())
    denom = pure_total + cached_total
    cache_hit_pct = round((cached_total / denom) * 100.0, 1) if (denom > 0 and cached_total > 0) else 0.0
    calls_total = sum(int((v or {}).get("calls") or 0) for v in tele_map.values())
    tool_calls_total = sum(int((v or {}).get("tool_calls") or 0) for v in tele_map.values())
    cost_total = round(sum(float((v or {}).get("cost_usd") or 0.0) for v in tele_map.values()), 4)
    cost_status = "unknown"
    if cost_total > 0.0:
        for v in tele_map.values():
            if float((v or {}).get("cost_usd") or 0.0) <= 0.0:
                continue
            v_cs = str((v or {}).get("cost_status") or "").strip().lower()
            cost_status = _merge_cost_status(cost_status, v_cs or "priced")
        if cost_status == "unknown":
            cost_status = "priced"
    # Wave 28.19: cross-agent Radix prefix sharing observed from compiled work packets.
    _radix = _radix_default_stats(scope_ids)
    cross_agent_prefix_share_pct = round(
        float(_radix.get("cross_agent_prefix_share_pct") or 0.0), 1
    )
    prefill_tokens_saved = int(_radix.get("prefill_tokens_saved") or 0)
    if prefill_tokens_saved <= 0 and cached_total > 0:
        # No in-process compile sample: a real host cache read is also prefill saved.
        prefill_tokens_saved = int(cached_total)
    return {
        "input_tokens": pure_total,
        "cache_read_tokens": cached_total,
        "cache_write_tokens": cwrite_total,
        "output_tokens": output_total,
        "reasoning_tokens": reasoning_total,
        "cache_hit_pct": cache_hit_pct,
        "cross_agent_prefix_share_pct": cross_agent_prefix_share_pct,
        "prefill_tokens_saved": prefill_tokens_saved,
        "radix_agents": int(_radix.get("agents") or 0),
        "calls": calls_total,
        "tool_calls": tool_calls_total,
        "cost_usd": cost_total,
        "cost_status": cost_status,
    }


_STATE_MODEL_LRU_MAX = 512
#: A cached model answer goes stale on ``deadline_clock``: the host can prune or re-model a
#: session, so the entry is re-read after this many suspend-aware seconds (never wall-clock).
_STATE_MODEL_TTL_S = 1800.0
_STATE_MODEL_LRU_LOCK = threading.RLock()
_STATE_MODEL_LRU: OrderedDict[tuple[str, str], tuple[float, str]] = OrderedDict()


def _deadline_now() -> float:
    """``hermes_time.deadline_clock`` through the seam (``time.monotonic`` as the fallback).

    Never persisted and never compared with ``time.time()``: this clock only measures how long
    this process has been running, including time the machine spent asleep.
    """
    sdk = _sdk_module()
    fn = getattr(sdk, "deadline_clock", None) if sdk is not None else None
    if callable(fn):
        try:
            return float(fn())
        except Exception:
            pass
    return time.monotonic()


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
    state_path = _state_store_path()
    if not state_path.is_file():
        return models_out, ts_out
    sp_key = str(state_path)
    now_clock = _deadline_now()
    missing_model_sessions: list[str] = []
    if model_sessions:
        with _STATE_MODEL_LRU_LOCK:
            for sid in sorted(s for s in model_sessions if s):
                key = (sp_key, sid)
                hit = _STATE_MODEL_LRU.get(key)
                if hit is not None:
                    stamp, cached_model = hit
                    age = now_clock - float(stamp)
                    # A stamp "from the future" means the clock source changed (monotonic vs the
                    # host's deadline clock): treat it as fresh instead of thrashing the store.
                    if age < 0.0 or age <= _STATE_MODEL_TTL_S:
                        _STATE_MODEL_LRU.move_to_end(key)
                        models_out[sid] = str(cached_model)
                        continue
                    _STATE_MODEL_LRU.pop(key, None)  # stale: re-read from the store below
                missing_model_sessions.append(sid)
    need_activity = bool(activity_sessions and bin_end_ts > bin_start_ts)
    if not missing_model_sessions and not need_activity:
        return models_out, ts_out
    reader, owned_reader = _state_reader(None)
    if reader is None:
        return models_out, ts_out
    try:
        if missing_model_sessions:
            fetched_models: list[tuple[str, str]] = []
            for sid, model in (reader.session_models(missing_model_sessions) or {}).items():
                if model:
                    m_str = str(model)
                    s_str = str(sid)
                    models_out[s_str] = m_str
                    fetched_models.append((s_str, m_str))
            if fetched_models:
                with _STATE_MODEL_LRU_LOCK:
                    for s_str, m_str in fetched_models:
                        k = (sp_key, s_str)
                        _STATE_MODEL_LRU[k] = (now_clock, m_str)
                        _STATE_MODEL_LRU.move_to_end(k)
                        while len(_STATE_MODEL_LRU) > _STATE_MODEL_LRU_MAX:
                            _STATE_MODEL_LRU.popitem(last=False)
        if need_activity:
            a_list = sorted(s for s in activity_sessions if s)
            if a_list:
                for sid, stamps in (reader.message_timestamps(a_list, bin_start_ts, bin_end_ts) or {}).items():
                    for ts_val in stamps or ():
                        if ts_val is not None:
                            ts_out.setdefault(str(sid), []).append(float(ts_val))
    finally:
        if owned_reader:
            try:
                reader.close()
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

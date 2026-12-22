"""Hermes host runtime bridge, child kwargs builder & direct hive tool promotion."""

from __future__ import annotations

import contextlib
import copy
import importlib
import inspect
import json
import re
import sys
import threading
import time
import weakref
from typing import Any

from .state import (
    RoleProfile,
    _CHILD_BUILD_LOCK,
    _PLUGIN_DIR,
    _PLUGIN_PKG,
    _PoolCls,
    _ROOT_OWNERS,
    _ROOT_OWNERS_LOCK,
    _json_loads,
    _path_utils,
    _schemas,
    logger,
    resolve_role_profile,
    set_scalar,
)
from .stream_callbacks import _attach_child_stream_callbacks, _plugin_pkg_attr, _release_parked_child_ram

try:  # Wave 28.19: Radix 3-strata prefix cache (Stratum 0 + sticky cache-affinity hint)
    from .packets import radix as _radix
except Exception:  # pragma: no cover - fail-safe in partial loads
    _radix = None


def _resolve_dynamic_attr(module_path: str, attr: str) -> Any:
    """Resolve an attribute from sys.modules or importlib without caching ImportError."""
    mod = sys.modules.get(module_path)
    if mod is None:
        try:
            mod = importlib.import_module(module_path)
        except Exception:
            return None
    return getattr(mod, attr, None)


def _subagent_lifecycle_attr(name: str) -> Any:
    return _resolve_dynamic_attr("agent.subagent_lifecycle", name)


def _get_active_subagent_parent() -> Any:
    fn = _subagent_lifecycle_attr("get_active_subagent_parent")
    if callable(fn):
        return fn()
    return None


@contextlib.contextmanager
def _bind_subagent_parent(parent: Any):
    fn = _subagent_lifecycle_attr("bind_subagent_parent")
    if callable(fn):
        with fn(parent):
            yield
        return
    yield


@contextlib.contextmanager
def _suppress_post_tool_call_hook(suppress: bool = True):
    fn = _resolve_dynamic_attr("tools.calls", "suppress_post_tool_call_hook")
    if callable(fn):
        with fn(suppress):
            yield
        return
    yield


def _get_pool_cls() -> Any:
    if _PoolCls is None:
        from . import host_adapter as _host

        set_scalar("_PoolCls", _host.host_adapter().daemon_executor.pool_class())
    return _PoolCls


def _lazy_hermes_attr(module_path: str, attr: str) -> Any:
    try:
        mod = __import__(module_path, fromlist=[attr])
        return getattr(mod, attr, None)
    except Exception:
        return None


def remember_scope_owner(root_swarm_id: str) -> bool:
    """Capture a weakref to the root (depth 0) AIAgent for safe async wave advancement."""
    if not root_swarm_id or not callable(_get_active_subagent_parent):
        return False
    parent = _get_active_subagent_parent()
    if parent is None or int(getattr(parent, "_delegate_depth", 0) or 0) != 0:
        return False
    try:
        ref: Any = weakref.ref(parent)
    except TypeError:
        ref = lambda p=parent: p
    with _ROOT_OWNERS_LOCK:
        _ROOT_OWNERS[str(root_swarm_id)] = ref
    return True


@contextlib.contextmanager
def bind_scope_owner(root_swarm_id: str):
    """Temporarily bind the remembered root AIAgent if it is still open and alive."""
    with _ROOT_OWNERS_LOCK:
        ref = _ROOT_OWNERS.get(str(root_swarm_id or ""))
    root = ref() if callable(ref) else None
    if root is not None and getattr(root, "persistence", None) is not None:
        with _bind_subagent_parent(root):
            yield root
        return
    yield None


def _resolve_model_tier_spec(
    ctx: Any,
    tier_name: str,
    *,
    role_profile: str = "",
    scope_id: str = "",
    fanout: int = 0,
    now: float | None = None,
) -> dict[str, Any]:
    """Resolve tier route at 28.2A: raw config → quota fallback (>=90%) → budget downshift."""
    out = _model_tier_spec_raw(ctx, tier_name)
    out = _apply_quota_tier_fallback(
        ctx, out, tier_name=tier_name, role_profile=role_profile, scope_id=scope_id, fanout=fanout, now=now
    )
    out = _apply_budget_to_tier_spec(
        ctx, out, tier_name=tier_name, role_profile=role_profile, scope_id=scope_id, now=now
    )
    return out


def _model_tier_spec_raw(ctx: Any, tier_name: str) -> dict[str, Any]:
    """Resolve model, provider, reasoning_effort, and service_tier from swarm_model_tiers and plugin config."""
    out: dict[str, Any] = {"model": None, "provider": None, "reasoning_effort": None, "service_tier": None}
    norm_tier = str(tier_name or "").strip().lower()

    def _apply_entry(entry: Any) -> bool:
        if isinstance(entry, dict):
            out["model"] = str(entry.get("model") or "").strip() or None
            out["provider"] = str(entry.get("provider") or "").strip() or None
            effort = str(entry.get("reasoning_effort") or "").strip().lower() or None
            out["reasoning_effort"] = effort
            st = str(entry.get("service_tier") or "").strip() or None
            out["service_tier"] = st
            return bool(out["model"] or out["provider"] or out["reasoning_effort"] or out["service_tier"])
        if isinstance(entry, str) and entry.strip():
            raw = entry.strip()
            if "/" in raw and ":" not in raw:
                prov, mod = raw.split("/", 1)
                out["model"] = mod.strip() or None
                out["provider"] = prov.strip() or None
                return True
            out["model"] = raw
            return True
        return False

    if ctx is not None and hasattr(ctx, "get_config"):
        with contextlib.suppress(Exception):
            tiers = ctx.get_config("swarm_model_tiers", {}) or {}
            if isinstance(tiers, dict) and norm_tier in tiers and _apply_entry(tiers.get(norm_tier)):
                return out
            if norm_tier:
                direct = ctx.get_config(f"model_tier_{norm_tier}", None)
                if direct and _apply_entry(direct):
                    return out
    with contextlib.suppress(Exception):
        pkg = sys.modules.get(_PLUGIN_PKG) if _PLUGIN_PKG else None
        if pkg is None:
            pkg = sys.modules.get("hermes_swarm") or sys.modules.get("packages.plugin")
        cfg_fn = getattr(pkg, "get_runtime_config", None) if pkg is not None else None
        if callable(cfg_fn):
            rcfg = cfg_fn() or {}
            if isinstance(rcfg, dict) and norm_tier:
                val = rcfg.get(f"model_tier_{norm_tier}")
                if val and _apply_entry(val):
                    return out
    return out


# ── Wave 28.2A: quota route fallback, credential rotation & budget reserve ────
QUOTA_HIGH_FANOUT_MIN = 4


def _load_plugin_submodule(dotted: str) -> Any:
    """Resolve a sibling plugin submodule (``_host.quota_bridge``, ``_hooks.telemetry_budget``)."""
    names = [f"{_PLUGIN_PKG}.{dotted}"] if _PLUGIN_PKG else []
    names.append(dotted)
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
        with contextlib.suppress(Exception):
            return importlib.import_module(name)
    with contextlib.suppress(Exception):
        plugin_dir = str(_PLUGIN_DIR)
        if plugin_dir not in sys.path:
            sys.path.insert(0, plugin_dir)
        return importlib.import_module(dotted)
    return None


def _load_quota_bridge() -> Any:
    return _load_plugin_submodule("_host.quota_bridge")


def _load_telemetry_budget() -> Any:
    return _load_plugin_submodule("_hooks.telemetry_budget")


def _quota_default_provider(ctx: Any, spec: dict[str, Any] | None = None) -> str:
    prov = str((spec or {}).get("provider") or "").strip()
    if prov:
        return prov
    if ctx is not None and hasattr(ctx, "get_config"):
        with contextlib.suppress(Exception):
            prov = str(ctx.get_config("provider", "") or "").strip()
    if not prov and ctx is not None:
        prov = str(getattr(ctx, "provider", "") or "").strip()
    return prov


def _apply_quota_tier_fallback(
    ctx: Any,
    out: dict[str, Any],
    *,
    tier_name: str = "",
    role_profile: str = "",
    scope_id: str = "",
    fanout: int = 0,
    now: float | None = None,
) -> dict[str, Any]:
    """Step a child route down when its provider is at/above 90% headroom (cache-only)."""
    qb = _load_quota_bridge()
    if qb is None:
        return out
    provider = _quota_default_provider(ctx, out)
    if not provider:
        return out
    model = str(out.get("model") or "")
    override: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        override = qb.route_override_for(provider, scope_id=scope_id, now=now)
    if isinstance(override, dict) and override.get("new_provider"):
        # Self-heal: once the cache shows the provider below 90% again, drop the override.
        with contextlib.suppress(Exception):
            hd = qb.read_provider_headroom(provider, ctx=ctx, now=now, allow_host=False)
            used = hd.get("used_percent")
            if hd.get("available") and used is not None and float(used) < qb.QUOTA_EXHAUSTED_PERCENT:
                qb.clear_route_downshift(provider, scope_id=scope_id)
                override = None
    if isinstance(override, dict) and override.get("new_provider"):
        out["provider"] = str(override.get("new_provider") or out.get("provider") or "") or None
        if override.get("new_model"):
            out["model"] = str(override["new_model"])
        if override.get("reasoning_effort"):
            out["reasoning_effort"] = str(override["reasoning_effort"])
        if override.get("service_tier"):
            out["service_tier"] = str(override["service_tier"])
        out["quota_fallback"] = {
            "action": "downshift",
            "from_provider": provider,
            "route": str(override.get("route") or ""),
            "provider": out["provider"],
            "model": out["model"],
            "reason": "route_override",
        }
        return out
    high_fanout = bool(fanout and int(fanout) >= QUOTA_HIGH_FANOUT_MIN)
    try:
        decision = qb.route_fallback_decision(
            provider,
            "",
            ctx=ctx,
            current_model=model,
            now=now,
            allow_host=False,
            high_fanout=high_fanout,
        )
    except Exception:
        return out
    if not isinstance(decision, dict):
        return out
    action = str(decision.get("action") or "")
    if action == "downshift":
        if decision.get("new_provider"):
            out["provider"] = str(decision["new_provider"])
        if decision.get("new_model"):
            out["model"] = str(decision["new_model"])
        if decision.get("reasoning_effort"):
            out["reasoning_effort"] = str(decision["reasoning_effort"])
        if decision.get("service_tier"):
            out["service_tier"] = str(decision["service_tier"])
        out["quota_fallback"] = {
            "action": "downshift",
            "from_provider": provider,
            "route": str(decision.get("route") or ""),
            "provider": out.get("provider"),
            "model": out.get("model"),
            "used_percent": decision.get("used_percent"),
            "reason": str(decision.get("reason") or "quota_90"),
        }
        with contextlib.suppress(Exception):
            qb.record_route_downshift(
                provider,
                {
                    "route": decision.get("route"),
                    "provider": decision.get("new_provider"),
                    "model": decision.get("new_model"),
                    "reasoning_effort": decision.get("reasoning_effort"),
                    "service_tier": decision.get("service_tier"),
                },
                scope_id=scope_id,
                ts=now,
            )
    elif action == "park":
        out["quota_park"] = {
            "park": decision.get("park") or "paused_quota_timer",
            "provider": provider,
            "used_percent": decision.get("used_percent"),
            "reset_at": decision.get("reset_at"),
            "wake_at": decision.get("wake_at"),
        }
    return out


def _apply_budget_to_tier_spec(
    ctx: Any,
    out: dict[str, Any],
    *,
    tier_name: str = "",
    role_profile: str = "",
    scope_id: str = "",
    now: float | None = None,
) -> dict[str, Any]:
    """Downshift helpers to the fast route and clamp effort per the scope's budget phase."""
    tb = _load_telemetry_budget()
    if tb is None:
        return out
    try:
        sid = scope_id
        if not sid:
            fn = getattr(tb, "active_budget_scope", None)
            sid = str(fn() or "") if callable(fn) else ""
        adj = tb.downshift_for_budget(sid, role_profile, now=now)
    except Exception:
        return out
    if not isinstance(adj, dict):
        return out
    out["budget_phase"] = adj.get("phase")
    if adj.get("downshift"):
        out["budget_downshift"] = True
    if adj.get("use_fast_route") and tier_name != "fast":
        with contextlib.suppress(Exception):
            fast = _model_tier_spec_raw(ctx, "fast")
            for key in ("model", "provider", "reasoning_effort", "service_tier"):
                val = fast.get(key)
                if val:
                    out[key] = val
    effort = str(out.get("reasoning_effort") or "").strip().lower()
    steps = int(adj.get("effort_steps_down") or 0)
    if effort and steps > 0:
        with contextlib.suppress(Exception):
            out["reasoning_effort"] = tb.step_down_effort(
                effort, steps=steps, model=str(out.get("model") or ""), provider=str(out.get("provider") or "")
            )
        out["_budget_effort_clamped"] = True
    if adj.get("allowed") is False:
        out["budget_locked"] = True
        out["budget_message"] = str(adj.get("message") or "")
    if sid:
        out["_budget_scope_id"] = sid
    return out


def quota_route_decision(
    ctx: Any,
    *,
    provider: str = "",
    account_label: str = "",
    model: str = "",
    role_profile: str = "",
    scope_id: str = "",
    fanout: int = 0,
    routes: Any = None,
    now: float | None = None,
    allow_host: bool = False,
) -> dict[str, Any]:
    """Wave 28.2A spawn-time guard: ``keep`` / ``downshift`` / ``park`` on >=90% headroom."""
    qb = _load_quota_bridge()
    high_fanout = bool(fanout and int(fanout) >= QUOTA_HIGH_FANOUT_MIN)
    if qb is None:
        return {
            "ok": False,
            "action": "keep",
            "reason": "quota_bridge_unavailable",
            "provider": str(provider or ""),
            "model": str(model or ""),
            "fanout": int(fanout or 0),
            "high_fanout": high_fanout,
        }
    prov = str(provider or _quota_default_provider(ctx)).strip()
    if not prov:
        return {
            "ok": False,
            "action": "keep",
            "reason": "no_provider",
            "provider": "",
            "model": str(model or ""),
            "fanout": int(fanout or 0),
            "high_fanout": high_fanout,
        }
    dec = qb.route_fallback_decision(
        prov,
        account_label,
        ctx=ctx,
        current_model=model,
        routes=routes,
        now=now,
        allow_host=allow_host,
        high_fanout=high_fanout,
    )
    out = dict(dec) if isinstance(dec, dict) else {"ok": False, "action": "keep", "reason": "no_decision"}
    if out.get("action") == "downshift":
        with contextlib.suppress(Exception):
            qb.record_route_downshift(prov, out.get("route_spec") or {}, scope_id=scope_id, ts=now)
    return out


def quota_429_decision(
    provider: str,
    *,
    account_label: str = "",
    model: str = "",
    ctx: Any = None,
    scope_id: str = "",
    retry_after_s: float = 0.0,
    now: float | None = None,
    routes: Any = None,
    pool_loader: Any = None,
    allow_host: bool = False,
) -> dict[str, Any]:
    """Wave 28.2A HTTP 429 path: healthier route → credential rotation → paused_quota_timer."""
    qb = _load_quota_bridge()
    prov = str(provider or _quota_default_provider(ctx)).strip()
    now_ts = float(now) if now is not None else time.time()
    try:
        retry_s = float(retry_after_s or 0.0)
    except (TypeError, ValueError):
        retry_s = 0.0
    if qb is None:
        return {"ok": False, "action": "backoff", "provider": prov, "reason": "quota_bridge_unavailable"}
    dec = qb.route_fallback_decision(
        prov,
        account_label,
        ctx=ctx,
        current_model=model,
        routes=routes,
        now=now_ts,
        allow_host=allow_host,
        high_fanout=False,
    )
    if not isinstance(dec, dict):
        dec = {"action": "backoff", "provider": prov, "reason": "no_decision"}
    action = str(dec.get("action") or "")
    if action == "downshift":
        with contextlib.suppress(Exception):
            qb.record_route_downshift(
                prov,
                {
                    "route": dec.get("route"),
                    "provider": dec.get("new_provider"),
                    "model": dec.get("new_model"),
                    "reasoning_effort": dec.get("reasoning_effort"),
                    "service_tier": dec.get("service_tier"),
                },
                scope_id=scope_id,
                ts=now_ts,
            )
        return {**dec, "status_code": 429, "retry_after_s": retry_s}
    rot: dict[str, Any] = {}
    if prov:
        with contextlib.suppress(Exception):
            rot = qb.rotate_credential_pool(prov, model=model, pool_loader=pool_loader)
    if isinstance(rot, dict) and rot.get("rotated"):
        return {
            "ok": True,
            "action": "rotate",
            "provider": prov,
            "model": str(model or ""),
            "credential_id": rot.get("credential_id"),
            "reason": "credential_rotated",
            "status_code": 429,
            "used_percent": dec.get("used_percent"),
            "considered": dec.get("considered") or [],
            "rotation": rot,
        }
    reset_at = dec.get("reset_at")
    if reset_at is None and retry_s > 0.0:
        reset_at = now_ts + retry_s
    if reset_at is not None:
        return {
            "ok": True,
            "action": "park",
            "park": qb.PAUSED_QUOTA_TIMER,
            "provider": prov,
            "account_label": str(account_label or ""),
            "model": str(model or ""),
            "used_percent": dec.get("used_percent"),
            "reset_at": reset_at,
            "wake_at": qb.wake_at_for_reset(reset_at),
            "reason": "all_routes_exhausted",
            "status_code": 429,
            "retry_after_s": retry_s,
            "headroom": dec.get("headroom"),
            "considered": dec.get("considered") or [],
            "rotation": rot,
        }
    return {
        "ok": True,
        "action": "backoff",
        "provider": prov,
        "model": str(model or ""),
        "reason": "quota_no_reset_known",
        "status_code": 429,
        "retry_after_s": retry_s,
        "used_percent": dec.get("used_percent"),
        "headroom": dec.get("headroom"),
        "considered": dec.get("considered") or [],
    }


def park_for_quota_timer(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    decision: Any = None,
    *,
    lanes: Any = (),
    ctx: Any = None,
    bus_mod: Any = None,
) -> dict[str, Any]:
    """Park matching lanes in ``paused_quota_timer`` with the persisted watchdog wake alarm."""
    qb = _load_quota_bridge()
    if qb is None or conn is None or not str(scope_id or "").strip():
        return {"ok": False, "error": "quota_bridge_or_conn_unavailable"}
    lane_list = [str(x) for x in (lanes or ()) if str(x or "").strip()]
    dec = dict(decision) if isinstance(decision, dict) else {}
    with contextlib.suppress(Exception):
        for extra_lane in qb.scope_lanes(conn, str(scope_id), provider=str(dec.get("provider") or "")):
            if extra_lane not in lane_list:
                lane_list.append(extra_lane)
    res = qb.park_quota_timer(
        conn,
        str(scope_id),
        root_swarm_id=str(root_swarm_id or scope_id),
        lanes=lane_list,
        provider=str(dec.get("provider") or ""),
        account_label=str(dec.get("account_label") or ""),
        used_percent=dec.get("used_percent"),
        reset_at=dec.get("reset_at"),
        wake_at=dec.get("wake_at"),
        reason=str(dec.get("reason") or "all_routes_exhausted"),
        route=str(dec.get("route") or ""),
        bus_mod=bus_mod,
    )
    if isinstance(res, dict) and res.get("ok"):
        res["park"] = qb.PAUSED_QUOTA_TIMER
    return res


def _extract_http_status_code(exc: Any) -> int:
    if exc is None or isinstance(exc, str):
        return 0
    for obj in (exc, getattr(exc, "response", None)):
        if obj is None:
            continue
        for attr in ("status_code", "status", "code"):
            with contextlib.suppress(Exception):
                val = getattr(obj, attr, None)
                if val is not None and not isinstance(val, bool):
                    iv = int(val)
                    if 100 <= iv <= 599:
                        return iv
    return 0


def _is_quota_or_rate_error(exc: Any) -> bool:
    status = _extract_http_status_code(exc)
    if status == 429:
        return True
    blob = str(exc or "")
    return bool(_PROVIDER_QUOTA_RE.search(blob))


# ── Wave 2.3: host internals canary ───────────────────────────────────────────
#
# The persistent runner reaches into *private* hermes-agent modules (``_build_child_*``,
# ``_run_child_lifecycle``, ``open_persistence``). A future host release may rename one,
# and a rename must degrade to public subagent delegation — not crash a spawn halfway.

_HOST_INTERNALS_TTL_S = 300.0
_HOST_INTERNALS_LOCK = threading.Lock()
_HOST_INTERNALS_CACHE: dict[str, Any] = {}

#: (module, attr, required, why) — ``required`` probes gate the persistent runner.
_HOST_INTERNALS_PROBES: tuple[tuple[str, str, bool, str], ...] = (
    ("agent.subagents.results", "_build_child_preserving_parent_tools", True, "persistent child build"),
    ("agent.subagents.results", "_run_child_lifecycle", True, "child turn lifecycle"),
    ("persistence_assembly", "open_persistence", True, "transcript resume"),
    ("persistence_assembly", "profile_scope", True, "transcript resume"),
    ("persistence.conversation.messages", "ConversationRequest", True, "transcript resume"),
    ("agent.subagent_lifecycle", "get_active_subagent_parent", False, "root-owner capture"),
    ("agent.subagent_lifecycle", "bind_subagent_parent", False, "root-owner capture"),
    ("tools.calls", "suppress_post_tool_call_hook", False, "hook suppression"),
    ("agent.subagents.spawn", "_build_child_agent", False, "kwargs signature filter"),
    ("agent.subagents.sessions", "stored_child_session", False, "tip session resume"),
    ("agent.subagents.config", "_load_config", False, "child iteration budget"),
)


def verify_host_internals(*, force: bool = False) -> dict[str, Any]:
    """Probe the private host hooks the persistent runner depends on (cached, fail-safe).

    Returns ``{"ok", "compat", "missing", "optional_missing", "checked", "ts"}``.
    ``compat`` is ``"ok"`` or ``"host_internals_drift"`` so callers (``/swarm doctor``,
    registration, the persistent runner) can surface a non-fatal compatibility flag
    instead of failing a spawn.
    """
    now = time.time()
    if not force:
        with _HOST_INTERNALS_LOCK:
            cached = dict(_HOST_INTERNALS_CACHE) if _HOST_INTERNALS_CACHE else {}
        if cached and (now - float(cached.get("ts") or 0.0)) <= _HOST_INTERNALS_TTL_S:
            return {**cached, "cached": True}
    missing: list[str] = []
    optional_missing: list[str] = []
    checked: list[str] = []
    for module_path, attr, required, why in _HOST_INTERNALS_PROBES:
        label = f"{module_path}.{attr}"
        checked.append(label)
        try:
            resolved = _resolve_dynamic_attr(module_path, attr)
        except Exception:
            resolved = None
        if resolved is None:
            (missing if required else optional_missing).append(f"{label} ({why})")
            continue
        if attr.startswith("_build") or attr.endswith("_lifecycle") or attr.startswith("open_"):
            if not callable(resolved):
                (missing if required else optional_missing).append(f"{label} (not callable)")
    out = {
        "ok": not missing,
        "compat": "ok" if not missing else "host_internals_drift",
        "missing": missing,
        "optional_missing": optional_missing,
        "checked": checked,
        "ts": now,
        "cached": False,
    }
    with _HOST_INTERNALS_LOCK:
        _HOST_INTERNALS_CACHE.clear()
        _HOST_INTERNALS_CACHE.update(out)
    return out


def host_internals_ok(*, force: bool = False) -> bool:
    """True when every *required* private host hook still resolves."""
    return bool(verify_host_internals(force=force).get("ok"))


def host_bridge_posture(*, force: bool = False) -> str:
    """``"persistent"`` when private host hooks are intact, else ``"delegation"``."""
    return "persistent" if host_internals_ok(force=force) else "delegation"


def reset_host_internals_cache_for_tests() -> None:
    with _HOST_INTERNALS_LOCK:
        _HOST_INTERNALS_CACHE.clear()


# ── Wave 2.3: provider outage classification ─────────────────────────────────
#
# A 401, a 402, an exhausted quota or a refused local endpoint is *not* the task
# failing. Burning ``step.attempt`` on one converts an infrastructure pause into a
# permanent freeze, so outages are classified separately and never counted.

_PROVIDER_AUTH_RE = re.compile(
    r"(?:http\s*401\b|\bstatus(?:\s*code)?\s*[:=]?\s*401\b|\b401\s+unauthori[sz]ed\b)"
    r"|\bunauthori[sz]ed\b|invalid[_ ]api[_ ]key|authentication[_ ]error|invalid[_ ]token|no api key",
    re.IGNORECASE,
)
_PROVIDER_PAYMENT_RE = re.compile(
    r"(?:http\s*402\b|\bstatus(?:\s*code)?\s*[:=]?\s*402\b|\b402\s+payment[_ ]required\b)"
    r"|payment[_ ]required|insufficient[_ ](?:credit|funds|balance)|billing\s+(?:error|limit|disabled|required|issue|not\s+active)|out of credits",
    re.IGNORECASE,
)
_PROVIDER_QUOTA_RE = re.compile(
    r"(?:http\s*429\b|\bstatus(?:\s*code)?\s*[:=]?\s*429\b|\b429\s+too many requests\b)"
    r"|insufficient[_ ]quota|quota\s+(?:exceeded|exhausted|limit|error)|rate[_ ]?limit(?:ed)?|too many requests|server\s+at\s+capacity|model\s+at\s+capacity|over\s+capacity",
    re.IGNORECASE,
)
_PROVIDER_UNREACHABLE_RE = re.compile(
    r"connectionrefused|connection refused|errno 111|\[winerror 10061\]|newconnectionerror"
    r"|maxretryerror|failed to establish a new connection|name or service not known",
    re.IGNORECASE,
)
_PROVIDER_UNAVAILABLE_RE = re.compile(
    r"(?:http\s*50[0234]\b|\bstatus(?:\s*code)?\s*[:=]?\s*50[0234]\b|\b500\s+(?:internal\s+)?server\s+error\b|\b50[234]\b)"
    r"|service unavailable|overloaded|temporarily unavailable|bad gateway|gateway timeout",
    re.IGNORECASE,
)

#: MOD-05: a context-window overflow is a *shape* problem, not a task failure. It must never
#: burn ``step.attempt``: the lane re-dispatches after the host compacts its transcript, or the
#: step is reshaped (split) when its own packet is what no longer fits.
_CONTEXT_OVERFLOW_RE = re.compile(
    r"context[_ ](?:length|window)[_ ]?(?:exceeded|overflow|limit|error)"
    r"|maximum context length|context window (?:is|exceeded|too)|prompt is too long"
    r"|too many tokens|reduce the length of the messages|input (?:is )?too long"
    r"|exceeds? (?:the )?(?:model'?s )?context|contextoverflow|contextwindowexceeded"
    r"|string too long|request too large",
    re.IGNORECASE,
)


def classify_provider_outage(exc: Any) -> dict[str, Any] | None:
    """Classify *exc* as a provider/infrastructure outage, else ``None``.

    Returns ``{"kind", "status", "reason", "burns_attempt": False, "park", "resume"}``.
    ``park`` is the roster/watchdog reason to record; ``resume`` names how the lane
    comes back (``resume_on_command`` for interactive pauses).
    """
    if exc is None:
        return None
    try:
        text = str(exc)
    except Exception:
        text = repr(exc)
    type_name = type(exc).__name__ if not isinstance(exc, str) else ""
    blob = f"{type_name} {text}"
    status = _extract_http_status_code(exc)
    kind = ""
    if _CONTEXT_OVERFLOW_RE.search(blob):
        # Checked first: a 400 "context length exceeded" must never be read as an auth error.
        return {
            "kind": "context_window_exceeded",
            "status": status or 400,
            "reason": text.strip()[:240] or "context window exceeded",
            "burns_attempt": False,
            "park": "paused_context",
            "resume": "auto_compact",
            "action": "compact_or_reshape",
        }
    if _PROVIDER_UNREACHABLE_RE.search(blob) or (status == 0 and "ConnectionRefusedError" in blob):
        kind = "provider_unreachable"
    elif status == 401 or _PROVIDER_AUTH_RE.search(blob):
        kind = "provider_auth"
    elif status == 402 or _PROVIDER_PAYMENT_RE.search(blob):
        kind = "provider_payment"
    elif status == 429 or _PROVIDER_QUOTA_RE.search(blob):
        kind = "provider_quota"
    elif status in (500, 502, 503, 504) or _PROVIDER_UNAVAILABLE_RE.search(blob):
        kind = "provider_unavailable"
    if not kind:
        return None
    if not status:
        for tok in ("401", "402", "429", "500", "502", "503", "504"):
            if re.search(rf"\b{tok}\b", blob):
                status = int(tok)
                break
    return {
        "kind": kind,
        "status": status,
        "reason": text.strip()[:240] or kind,
        "burns_attempt": False,
        "park": "paused_provider",
        "resume": "resume_on_command",
    }


def is_provider_outage(exc: Any) -> bool:
    """True when *exc* is a provider/infrastructure outage rather than a task failure."""
    return classify_provider_outage(exc) is not None


def _load_bus_module() -> Any:
    """Resolve the plugin bus facade lazily (bare or package import mode), never at import time."""
    for name in (
        f"{_PLUGIN_PKG}.bus" if _PLUGIN_PKG else "",
        "hermes_swarm.bus",
        "swarm_bus_test_pkg.bus",
        "bus",
    ):
        if not name:
            continue
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


#: A step that already burned a retry, or whose own context payload is this large, is reshaped
#: (split) instead of re-sent — compaction alone would reproduce the same oversized turn.
_CONTEXT_OVERFLOW_RESHAPE_CHARS = 120_000
_CONTEXT_OVERFLOW_RESHAPE_ATTEMPT = 2


def context_overflow_recovery(
    conn: Any,
    scope_id: str,
    step_id: int,
    exc: Any,
    *,
    bus_mod: Any = None,
    actor_session: str = "",
    payload_chars: int = 0,
) -> dict[str, Any]:
    """MOD-05: decide and apply the recovery for a ``ContextWindowExceeded`` turn.

    A one-off overflow on a young attempt is a *context* problem: the host compacts and the lane
    re-dispatches, so the attempt counter is untouched. A second overflow (or a step whose own
    packet is already huge) is a *shape* problem: ``reshape_step_for_failure`` splits the step.
    Never raises; returns ``{"ok", "action", "burns_attempt", "next", ...}``.
    """
    classified = classify_provider_outage(exc)
    if not classified or classified.get("kind") != "context_window_exceeded":
        return {
            "ok": False,
            "action": "none",
            "burns_attempt": False,
            "reason": "not a context-window overflow",
        }
    bus = bus_mod if bus_mod is not None else _load_bus_module()
    step: dict[str, Any] = {}
    attempt = 1
    packet_chars = int(payload_chars or 0)
    if conn is not None and scope_id and int(step_id or 0) > 0:
        try:
            row = conn.execute(
                "SELECT * FROM steps WHERE scope_id = ? AND step_id = ?",
                (scope_id, int(step_id)),
            ).fetchone()
            step = dict(row) if row is not None else {}
            attempt = max(1, int(step.get("attempt") or 1))
            if not packet_chars:
                packet_chars = len(str(step.get("work_packet_json") or ""))
        except Exception as exc_row:
            logger.debug("context_overflow_recovery step read failed: %s", exc_row)
    oversized = packet_chars >= _CONTEXT_OVERFLOW_RESHAPE_CHARS
    reshape = bool(oversized or attempt >= _CONTEXT_OVERFLOW_RESHAPE_ATTEMPT)
    out: dict[str, Any] = {
        "ok": True,
        "kind": "context_window_exceeded",
        "status": classified.get("status") or 400,
        "burns_attempt": False,
        "attempt": attempt,
        "payload_chars": packet_chars,
        "reason": classified.get("reason") or "",
    }
    if reshape and bus is not None and callable(getattr(bus, "reshape_step_for_failure", None)) and int(step_id or 0) > 0:
        try:
            res = bus.reshape_step_for_failure(
                conn,
                scope_id,
                int(step_id),
                reason=f"context window exceeded on attempt {attempt}",
                actor_session=actor_session or "",
            )
            out["action"] = "reshape"
            out["reshape"] = res
            out["next"] = (
                "The step was split so each child fits the model window; dispatch the new "
                "child steps and let the host compaction handle the transcript."
            )
            return out
        except Exception as exc_reshape:
            logger.debug("reshape_step_for_failure failed (%s): %s", scope_id, exc_reshape)
    out["action"] = "compact"
    out["next"] = (
        "Do not retry with the same payload: the host compacts this transcript on the next turn "
        "and the lane re-dispatches automatically. If it recurs, split the step via hive_task."
    )
    return out


# ── MOD-09: provider switches must not carry the previous provider's thinking blocks ──
#
# Anthropic-style ``thinking`` blocks (and Gemini ``thought_signature``/OpenAI ``reasoning``
# payloads) are signed by the provider that produced them. Replaying them to a different
# provider is either rejected outright or silently degrades the turn, so a switch strips them
# from the transcript and rebuilds the warm child instead of mutating a live agent in place.

_THINKING_MESSAGE_KEYS: tuple[str, ...] = (
    "thinking",
    "thinking_blocks",
    "reasoning",
    "reasoning_content",
    "reasoning_details",
    "signature",
    "thought_signature",
    "anthropic_signature",
)
_THINKING_CONTENT_TYPES: frozenset[str] = frozenset({"thinking", "redacted_thinking", "reasoning", "thought"})


def _provider_family(provider: str) -> str:
    raw = str(provider or "").strip().lower()
    if not raw:
        return ""
    for family, markers in (
        ("anthropic", ("anthropic", "claude")),
        ("openai", ("openai", "azure", "gpt")),
        ("google", ("google", "gemini", "vertex")),
        ("deepseek", ("deepseek",)),
        ("xai", ("xai", "grok")),
        ("local", ("ollama", "llama.cpp", "lmstudio", "vllm", "local", "custom")),
    ):
        if any(m in raw for m in markers):
            return family
    return raw.split("/", 1)[0]


def provider_switch_requires_rebuild(
    member: dict[str, Any] | None,
    *,
    model: str = "",
    provider: str = "",
) -> bool:
    """True when a warm member's model/provider moved, so its live agent must be rebuilt."""
    row = member or {}
    prev_model = str(row.get("model") or "").strip()
    prev_provider = str(row.get("provider") or "").strip()
    new_model = str(model or "").strip()
    new_provider = str(provider or "").strip() or prev_provider
    if new_model and new_model != prev_model:
        return True
    if new_provider and prev_provider and new_provider != prev_provider:
        return True
    return bool(
        new_provider
        and prev_provider
        and _provider_family(new_provider) != _provider_family(prev_provider)
    )


def strip_provider_thinking_blocks(
    history: Any,
    *,
    from_provider: str = "",
    to_provider: str = "",
) -> tuple[Any, int]:
    """Return ``(history, removed)`` with provider-signed thinking blocks stripped.

    Only acts on a genuine provider move (both providers known and different families): the same
    provider keeps its signed blocks, which are part of the KV-cache prefix (CTX-02).
    """
    fam_from, fam_to = _provider_family(from_provider), _provider_family(to_provider)
    if not fam_from or not fam_to or fam_from == fam_to:
        return history, 0
    if not isinstance(history, list):
        return history, 0
    removed = 0
    cleaned: list[Any] = []
    for msg in history:
        if not isinstance(msg, dict):
            cleaned.append(msg)
            continue
        item = dict(msg)
        for key in _THINKING_MESSAGE_KEYS:
            if key in item:
                item.pop(key, None)
                removed += 1
        content = item.get("content")
        if isinstance(content, list):
            kept = []
            for block in content:
                if isinstance(block, dict) and str(block.get("type") or "").strip().lower() in _THINKING_CONTENT_TYPES:
                    removed += 1
                    continue
                if isinstance(block, dict) and set(block.keys()) <= {"signature", "type"}:
                    removed += 1
                    continue
                kept.append(block)
            if kept != content:
                item["content"] = kept
        cleaned.append(item)
    return cleaned, removed


def apply_provider_switch(
    child: Any,
    *,
    model: str = "",
    provider: str = "",
    from_provider: str = "",
) -> dict[str, Any]:
    """Move a warm child onto a new model/provider and drop incompatible thinking blocks.

    The host rebuilds its client from ``child.model``/``child.provider`` on the next turn, so
    updating those two attributes *is* the rebuild; the transcript surgery keeps the history
    replayable. Never raises.
    """
    out: dict[str, Any] = {"ok": False, "model_changed": False, "provider_changed": False, "thinking_blocks_removed": 0}
    if child is None:
        return out
    new_model = str(model or "").strip()
    new_provider = str(provider or "").strip()
    prev_provider = str(from_provider or getattr(child, "provider", "") or "").strip()
    try:
        if new_model and str(getattr(child, "model", "") or "").strip() != new_model:
            child.model = new_model
            out["model_changed"] = True
        if new_provider and str(getattr(child, "provider", "") or "").strip() != new_provider:
            child.provider = new_provider
            out["provider_changed"] = True
        for attr in ("messages", "_delegate_continue_history"):
            history = getattr(child, attr, None)
            stripped, removed = strip_provider_thinking_blocks(
                history, from_provider=prev_provider, to_provider=new_provider or prev_provider
            )
            if removed and stripped is not None:
                try:
                    setattr(child, attr, stripped)
                except Exception:
                    pass
                out["thinking_blocks_removed"] += int(removed)
        out["ok"] = True
        return out
    except Exception as exc:
        logger.debug("apply_provider_switch failed: %s", exc)
        out["error"] = str(exc)
        return out


def apply_provider_switch_to_runner(
    scope_id: str,
    child_session: str,
    *,
    model: str = "",
    provider: str = "",
    from_provider: str = "",
) -> dict[str, Any]:
    """Apply a model/provider switch to a live warm child registered by ``cancel_steer``."""
    try:
        from . import cancel_steer as _cs
    except Exception:
        return {"ok": False, "error": "cancel_steer unavailable"}
    runners = getattr(_cs, "_ACTIVE_RUNNERS", None) or {}
    key = (str(scope_id), str(child_session))
    entry = runners.get(key)
    agent = (entry or {}).get("agent")
    if agent is None:
        return {"ok": False, "reason": "no_live_child"}
    return apply_provider_switch(agent, model=model, provider=provider, from_provider=from_provider)


def _resolve_reasoning_effort(
    ctx: Any,
    profile: RoleProfile,
    tier_spec: dict[str, Any] | None = None,
    *,
    overrides: dict[str, Any] | None = None,
    packet: dict[str, Any] | None = None,
) -> str | None:
    """Resolve reasoning effort then clamp it down when the scope is in a budget band."""
    effort = _base_reasoning_effort(ctx, profile, tier_spec, overrides=overrides, packet=packet)
    ts = tier_spec or {}
    if not effort:
        return effort
    ts_effort = str(ts.get("reasoning_effort") or "").strip().lower()
    if ts_effort and ts.get("_budget_effort_clamped"):
        return effort
    tb = _load_telemetry_budget()
    if tb is None:
        return effort
    try:
        sid = str(ts.get("_budget_scope_id") or "")
        if not sid:
            fn = getattr(tb, "active_budget_scope", None)
            sid = str(fn() or "") if callable(fn) else ""
        adj = tb.downshift_for_budget(sid, str(getattr(profile, "name", "") or ""))
    except Exception:
        return effort
    steps = int(adj.get("effort_steps_down") or 0) if isinstance(adj, dict) else 0
    if steps <= 0:
        return effort
    try:
        clamped = tb.step_down_effort(
            effort, steps=steps, model=str(ts.get("model") or ""), provider=str(ts.get("provider") or "")
        )
        return clamped or effort
    except Exception:
        return effort


def _base_reasoning_effort(
    ctx: Any,
    profile: RoleProfile,
    tier_spec: dict[str, Any] | None = None,
    *,
    overrides: dict[str, Any] | None = None,
    packet: dict[str, Any] | None = None,
) -> str | None:
    ov = overrides or {}
    pkt = packet or {}
    explicit = str(ov.get("reasoning_effort") or pkt.get("reasoning_effort") or "").strip().lower()
    if explicit:
        return explicit
    if ctx is not None and hasattr(ctx, "get_config"):
        with contextlib.suppress(Exception):
            re_cfg = ctx.get_config("swarm_reasoning_effort", {}) or {}
            if isinstance(re_cfg, dict):
                val = re_cfg.get(profile.name) or re_cfg.get(profile.default_model_tier)
                if isinstance(val, str) and val.strip():
                    return val.strip().lower()
    ts_effort = str((tier_spec or {}).get("reasoning_effort") or "").strip().lower()
    if ts_effort:
        return ts_effort
    prof_effort = str(getattr(profile, "default_reasoning_effort", "") or "").strip().lower()
    return prof_effort or None


def _ctx_agent(ctx: Any) -> Any:
    """The host agent a context carries, read through public attributes only.

    Why not ``ctx._manager._cli_ref``: the host binds ``_cli_ref`` for the interactive CLI
    only — its own ``PluginContext.dispatch_tool`` says *"in gateway mode ``_cli_ref`` is
    None — tools degrade gracefully"* — so the private read bought nothing in the gateway,
    ``hermes chat -q`` or kanban workers, and it breaks outright if the host renames a
    private attribute. The supported surfaces are the context's own agent slot and the
    ``subagent_lifecycle`` registry above; a tool handler that needs the parent agent gets
    it from ``ctx.dispatch_tool``, which resolves it host-side (v28 SDK-01).
    """
    if ctx is None:
        return None
    for attr in ("agent", "parent_agent"):
        ag = getattr(ctx, attr, None)
        if ag is not None:
            return ag
    return None


def _parent_enabled_toolsets(ctx: Any, overrides: dict[str, Any], root_swarm_id: str = "") -> Any:
    if "parent_enabled_toolsets" in overrides:
        return overrides["parent_enabled_toolsets"]
    # Root/host owner capabilities come BEFORE active subagent parent (@coordinator strips vision/browser/web).
    if root_swarm_id:
        with _ROOT_OWNERS_LOCK:
            ref = _ROOT_OWNERS.get(str(root_swarm_id))
        root = ref() if callable(ref) else None
        if root is not None:
            ts = getattr(root, "enabled_toolsets", None)
            if ts is not None:
                return ts
    active_sub = _get_active_subagent_parent() if callable(_get_active_subagent_parent) else None
    if active_sub is not None and int(getattr(active_sub, "_delegate_depth", 0) or 0) == 0:
        ts = getattr(active_sub, "enabled_toolsets", None)
        if ts is not None:
            return ts
    if ctx is not None:
        direct_ag = _ctx_agent(ctx)
        if direct_ag is not None:
            ts = getattr(direct_ag, "enabled_toolsets", None)
            if ts is not None:
                return ts
        ctx_ts = getattr(ctx, "parent_enabled_toolsets", None)
        if ctx_ts is not None:
            return ctx_ts
    if active_sub is not None:
        ts = getattr(active_sub, "enabled_toolsets", None)
        if ts is not None:
            return ts
    return None


def _is_real_ai_agent(obj: Any) -> bool:
    if obj is None:
        return False
    mod = sys.modules.get("run_agent")
    cls = getattr(mod, "AIAgent", None) if mod is not None else None
    if cls is None:
        return False
    try:
        return isinstance(obj, cls)
    except Exception:
        return False


def _resolve_live_parent_agent(ctx: Any, root_swarm_id: str) -> Any:
    if callable(_get_active_subagent_parent):
        cur = _get_active_subagent_parent()
        if _is_real_ai_agent(cur) and int(getattr(cur, "_delegate_depth", 0) or 0) == 0:
            return cur
    with _ROOT_OWNERS_LOCK:
        ref = _ROOT_OWNERS.get(str(root_swarm_id or ""))
    root = ref() if callable(ref) else None
    if _is_real_ai_agent(root) and getattr(root, "persistence", None) is not None:
        return root
    ag = _ctx_agent(ctx)
    if _is_real_ai_agent(ag):
        return ag
    # No live host agent: report it against the profile the host names (``ctx.profile_name`` is
    # derived from HERMES_HOME, unlike ``_cli_ref`` which only exists in the interactive CLI).
    logger.debug(
        "hermes-swarm: no live parent agent for scope %s (profile %r); the caller falls back",
        root_swarm_id,
        str(getattr(ctx, "profile_name", "") or "") if ctx is not None else "",
    )
    return None


def _build_stand_in_parent(member: dict, scope: dict) -> tuple[Any, Any]:
    """Construct a headless stand-in AIAgent + Persistence store for cold-restart wake."""
    ai_cls = _lazy_hermes_attr("run_agent", "AIAgent")
    open_pers = _lazy_hermes_attr("persistence_assembly", "open_persistence")
    prof_scope = _lazy_hermes_attr("persistence_assembly", "profile_scope")
    if ai_cls is None or not (callable(open_pers) and callable(prof_scope)):
        return None, None
    store = None
    try:
        store = open_pers(prof_scope())
        toolsets = _json_loads(member.get("toolsets_json"), [])
        model = str(member.get("model") or "").strip() or None
        provider = str(member.get("provider") or "").strip() or None
        parent_sid = str(member.get("root_parent_session_id") or scope.get("owner_session") or "primary")
        route_key = str(_json_loads(scope.get("loop_spec_json"), {}).get("owner_route_key") or "").strip() or None
        kw: dict[str, Any] = {
            "quiet_mode": True,
            "verbose_logging": False,
            "session_id": parent_sid,
            "platform": "gateway",
            "gateway_session_key": route_key,
            "skip_memory": True,
            "skip_context_files": True,
            "session_db": store,
            "enabled_toolsets": list(toolsets) if toolsets else None,
        }
        if model:
            kw["model"] = model
        if provider:
            kw["provider"] = provider
        parent = ai_cls(**kw)
        parent._end_session_on_close = False
        parent._oneshot_session = False
        return parent, store
    except Exception as exc:
        logger.debug("_build_stand_in_parent failed: %s", exc)
        if store is not None:
            with contextlib.suppress(Exception):
                store.close()
        return None, None


class _ActivityIsolatedParentProxy:
    """Isolate child _Heartbeat activity updates from mutating Primary's _last_activity_* / ROOT_SID."""

    __slots__ = (
        "_parent",
        "_child_activity_lock",
        "_last_activity_ts",
        "_last_activity_desc",
        "_last_activity_provenance",
        "_turn_liveness_activity_generation",
        "__weakref__",
    )

    def __init__(self, parent: Any) -> None:
        object.__setattr__(self, "_parent", parent)
        object.__setattr__(self, "_child_activity_lock", threading.Lock())
        object.__setattr__(self, "_last_activity_ts", 0.0)
        object.__setattr__(self, "_last_activity_desc", "")
        object.__setattr__(self, "_last_activity_provenance", None)
        object.__setattr__(self, "_turn_liveness_activity_generation", 0)

    def _touch_activity(self, desc: str, *, provenance: Any = None, force_persist: bool = False) -> None:
        lock = object.__getattribute__(self, "_child_activity_lock")
        with lock:
            gen = int(object.__getattribute__(self, "_turn_liveness_activity_generation")) + 1
            object.__setattr__(self, "_turn_liveness_activity_generation", gen)
            object.__setattr__(self, "_last_activity_ts", time.time())
            object.__setattr__(self, "_last_activity_desc", str(desc or "")[:240])
            object.__setattr__(self, "_last_activity_provenance", provenance)

    def _persist_session_activity_if_due(self, *args: Any, **kwargs: Any) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        parent = object.__getattribute__(self, "_parent")
        return getattr(parent, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in (
            "_last_activity_ts",
            "_last_activity_desc",
            "_last_activity_provenance",
            "_turn_liveness_activity_generation",
        ):
            object.__setattr__(self, name, value)
            return
        if name == "_turn_liveness_abort_claim":
            return
        parent = object.__getattribute__(self, "_parent")
        setattr(parent, name, value)


def _can_persistent_resume(parent_agent: Any, member: dict | None, allow_stand_in: bool) -> bool:
    if _is_real_ai_agent(parent_agent):
        return callable(_lazy_hermes_attr("agent.subagents.results", "_build_child_preserving_parent_tools"))
    if not allow_stand_in or member is None:
        return False
    # Only engage cold stand-in when the member carries persisted Hermes Turn-1 resume metadata
    if not (member.get("goal") or member.get("endpoint")):
        return False
    return bool(member.get("tip_session_id") or member.get("child_session"))


def _parse_endpoint_tuple(raw: Any) -> tuple[str, str] | None:
    if isinstance(raw, (list, tuple)) and len(raw) == 2 and (raw[0] or raw[1]):
        return (str(raw[0]), str(raw[1]))
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list) and len(parsed) == 2 and (parsed[0] or parsed[1]):
                return (str(parsed[0]), str(parsed[1]))
        except Exception:
            pass
    return None


def _resolve_child_max_iterations(parent_agent: Any) -> int:
    cfg_val: Any = None
    load_cfg = _lazy_hermes_attr("agent.subagents.config", "_load_config")
    if callable(load_cfg):
        with contextlib.suppress(Exception):
            cfg = load_cfg()
            if isinstance(cfg, dict):
                cfg_val = cfg.get("max_iterations")
    parent_val = getattr(parent_agent, "max_iterations", None)
    try:
        chosen = int(cfg_val or parent_val or 250)
    except (TypeError, ValueError):
        chosen = 250
    return max(250, chosen)


@contextlib.contextmanager
def _with_parent_disabled_toolsets(parent_agent: Any, extra_disabled: tuple[str, ...] | list[str]):
    """Temporarily append disallowed MCP toolsets onto parent_agent.disabled_toolsets during child build."""
    extra = [str(t).strip() for t in (extra_disabled or ()) if str(t).strip()]
    with _CHILD_BUILD_LOCK:
        if parent_agent is None or not extra:
            yield
            return
        had_attr = hasattr(parent_agent, "disabled_toolsets")
        orig_val = getattr(parent_agent, "disabled_toolsets", None)
        orig_list = [str(x) for x in orig_val] if isinstance(orig_val, (list, tuple, set)) else []
        try:
            parent_agent.disabled_toolsets = list(dict.fromkeys([*orig_list, *extra]))
            yield
        finally:
            try:
                if had_attr:
                    parent_agent.disabled_toolsets = orig_val
                elif hasattr(parent_agent, "disabled_toolsets"):
                    delattr(parent_agent, "disabled_toolsets")
            except Exception:
                pass


_FROZEN_TOOL_SNAPSHOT_GENERATION = 2_147_483_647


_DIRECT_WORKER_HIVE_TOOLS: tuple[str, ...] = (
    "hive_submit",
    "hive_post",
    "hive_inbox",
    "hive_memory",
    "hive_artifact",
    "hive_review",
)


_BRIDGE_TOOL_NAMES = frozenset({"tool_search", "tool_describe", "tool_call"})


_SWARM_GROUP_HEADING_RE = re.compile(r"^\s*swarm-(?:leaf|collab|manage)\b", re.IGNORECASE)


def _load_schemas_mod() -> Any:
    if _schemas is not None:
        return _schemas
    with contextlib.suppress(Exception):
        return _path_utils.load_sibling_module(
            _PLUGIN_PKG or "",
            "schemas",
            _PLUGIN_DIR / "schemas.py",
        )
    return None


def _load_hive_schemas_map() -> dict[str, dict[str, Any]]:
    sch_mod = _load_schemas_mod()
    all_s = getattr(sch_mod, "ALL_SCHEMAS", ()) if sch_mod is not None else ()
    out: dict[str, dict[str, Any]] = {}
    for s in all_s:
        if isinstance(s, dict) and s.get("name"):
            out[str(s["name"])] = s
    return out


def _permitted_direct_hive_names(
    role_profile: str,
    allowed_toolsets: list[str] | tuple[str, ...] | None = None,
    *,
    push_only: bool = False,
) -> list[str]:
    """Return ordered list of permitted hive_* tool names for a swarmed teammate.

    Wave 29.2 (Silent Craftsman): a leaf maker in a structured execution mode receives
    *push-only* context, so ``hive_inbox``/``hive_task`` are not promoted onto it.
    """
    prof = resolve_role_profile(role_profile or "coder")
    schemas_map = _load_hive_schemas_map()
    if prof.can_manage:
        base_names = list(schemas_map.keys())
    else:
        base_names = [n for n in _DIRECT_WORKER_HIVE_TOOLS if n in schemas_map]
        if push_only:
            sch_mod = _load_schemas_mod()
            excluded = tuple(getattr(sch_mod, "PUSH_ONLY_EXCLUDED_TOOLS", ("hive_inbox", "hive_task")))
            base_names = [n for n in base_names if n not in excluded]

    if allowed_toolsets is not None:
        ts_set = {str(t).strip() for t in allowed_toolsets if str(t or "").strip()}
        swarm_ts = {t for t in ts_set if t.startswith("swarm-")}
        if swarm_ts:
            sch_mod = _load_schemas_mod()
            ts_map = getattr(sch_mod, "TOOLSET_SCHEMAS", {}) if sch_mod is not None else {}
            ts_allowed: set[str] = set()
            for t in swarm_ts:
                for s in (ts_map.get(t) or ()):
                    if isinstance(s, dict) and s.get("name"):
                        ts_allowed.add(str(s["name"]))
            if ts_allowed:
                base_names = [n for n in base_names if n in ts_allowed]
    return base_names


def _strip_hive_from_tool_search_desc(desc: str, strip_names: set[str]) -> tuple[str, bool]:
    """Remove swarm groups & promoted hive_* entries from a tool_search description listing.

    Returns ``(cleaned_desc, has_remaining_non_hive_deferred)``.
    """
    text = str(desc or "")
    marker = "Deferred tool catalog"
    idx = text.find(marker)
    if idx < 0:
        return text, False
    prefix = text[:idx]
    catalog_lines = text[idx:].splitlines()
    if not catalog_lines:
        return text, False
    header = catalog_lines[0]
    kept: list[str] = []
    skip_swarm_block = False
    for raw_ln in catalog_lines[1:]:
        ln = raw_ln.strip()
        if not ln:
            skip_swarm_block = False
            continue
        if _SWARM_GROUP_HEADING_RE.match(ln):
            skip_swarm_block = True
            continue
        # Detect start of another group heading (e.g. "github tools (5):" or "cloudflare (3083 tools...)")
        is_group_heading = (
            ln.endswith(":")
            or " tools (" in ln
            or " tools —" in ln
            or " tools unavailable:" in ln
        )
        if is_group_heading:
            skip_swarm_block = False
            kept.append(raw_ln)
            continue
        if skip_swarm_block:
            # Skip bullet/comma lines inside swarm-* group blocks.
            if ln.startswith("- ") or all(
                tok.strip().startswith("hive_") or tok.strip() in strip_names
                for tok in ln.split(",")
                if tok.strip()
            ):
                continue
            skip_swarm_block = False
        if ln.startswith("- "):
            name_tok = ln[2:].split(":", 1)[0].strip()
            if name_tok in strip_names or name_tok.startswith("hive_"):
                continue
            kept.append(raw_ln)
            continue
        # Comma-separated names line
        if "," in ln:
            parts = [p.strip() for p in ln.split(",") if p.strip()]
            rem = [p for p in parts if p not in strip_names and not p.startswith("hive_")]
            if not rem:
                continue
            if len(rem) != len(parts):
                kept.append(", ".join(rem))
                continue
        elif ln in strip_names or ln.startswith("hive_"):
            continue
        kept.append(raw_ln)

    has_remaining = bool(kept)
    if not has_remaining:
        return prefix.rstrip(), False
    return prefix + "\n".join([header, *kept]), True


def _promote_direct_hive_tools(
    child: Any,
    *,
    role_profile: str,
    allowed_toolsets: list[str] | tuple[str, ...] | None = None,
    push_only: bool = False,
) -> list[str]:
    """Promote permitted hive_* schemas directly onto a swarmed teammate AIAgent and freeze its tool snapshot.

    100% plugin-only: writes raw OpenAI function schemas into ``child.tools`` and ``child.valid_tool_names``,
    strips hive_* from deferred/tool_search state (removing bridge tools when no other deferred tools remain),
    and freezes ``child._tool_snapshot_generation = 2_147_483_647`` so compaction refreshes never re-defer them.
    """
    if child is None:
        return []
    schemas_map = _load_hive_schemas_map()
    permitted = _permitted_direct_hive_names(role_profile, allowed_toolsets=allowed_toolsets, push_only=push_only)
    permitted_set = set(permitted)
    all_hive_names = set(schemas_map.keys()) | permitted_set

    # 1. Strip promoted/unpermitted hive_* names from any deferred attributes on the child.
    has_remaining_deferred = False
    for attr_name in ("_deferred_tool_names", "deferred_tool_names"):
        raw_def = getattr(child, attr_name, None)
        if isinstance(raw_def, (set, frozenset, list, tuple)):
            rem_def = [n for n in raw_def if str(n) not in all_hive_names and not str(n).startswith("hive_")]
            if rem_def:
                has_remaining_deferred = True
            if isinstance(raw_def, set):
                setattr(child, attr_name, set(rem_def))
            elif isinstance(raw_def, frozenset):
                setattr(child, attr_name, frozenset(rem_def))
            elif isinstance(raw_def, tuple):
                setattr(child, attr_name, tuple(rem_def))
            else:
                setattr(child, attr_name, list(rem_def))

    raw_cat = getattr(child, "_tool_search_catalog", None)
    if isinstance(raw_cat, list):
        filtered_cat = []
        for entry in raw_cat:
            ename = (
                str(entry.get("name") or ((entry.get("function") or {}).get("name") or ""))
                if isinstance(entry, dict)
                else str(getattr(entry, "name", entry) or "")
            )
            if ename in all_hive_names or ename.startswith("hive_"):
                continue
            filtered_cat.append(entry)
        child._tool_search_catalog = filtered_cat
        if filtered_cat:
            has_remaining_deferred = True
    elif isinstance(raw_cat, dict):
        filtered_dict = {
            k: v for k, v in raw_cat.items()
            if str(k) not in all_hive_names and not str(k).startswith("hive_")
        }
        child._tool_search_catalog = filtered_dict
        if filtered_dict:
            has_remaining_deferred = True

    # Check if child has any enabled MCP toolsets that aren't disabled.
    eff_enabled = list(allowed_toolsets) if allowed_toolsets is not None else list(getattr(child, "enabled_toolsets", None) or ())
    eff_disabled = {str(t).strip() for t in (getattr(child, "disabled_toolsets", None) or ()) if str(t or "").strip()}
    if any(str(t).strip().startswith("mcp-") and str(t).strip() not in eff_disabled for t in eff_enabled):
        has_remaining_deferred = True

    # 2. Clean existing child.tools (deduping hive_* and inspecting/cleaning tool_search listing).
    existing_tools = list(getattr(child, "tools", None) or [])
    cleaned_tools: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    tool_search_idx: int | None = None
    for td in existing_tools:
        if not isinstance(td, dict):
            continue
        fn_block = td.get("function") if isinstance(td.get("function"), dict) else {}
        tname = str(fn_block.get("name") or td.get("name") or "").strip()
        if not tname or tname in seen_names:
            continue
        if tname.startswith("hive_") and tname not in permitted_set:
            continue
        if tname == "tool_search":
            td_copy = copy.deepcopy(td)
            old_desc = str((td_copy.get("function") or {}).get("description") or "")
            new_desc, listing_has_rem = _strip_hive_from_tool_search_desc(old_desc, all_hive_names)
            if listing_has_rem:
                has_remaining_deferred = True
            if isinstance(td_copy.get("function"), dict):
                td_copy["function"]["description"] = new_desc
            tool_search_idx = len(cleaned_tools)
            cleaned_tools.append(td_copy)
            seen_names.add(tname)
            continue
        cleaned_tools.append(td)
        seen_names.add(tname)

    # 3. Strip tool_search/tool_describe/tool_call bridge cleanly when zero deferred tools remain.
    stripped_bridge: set[str] = set()
    if not has_remaining_deferred:
        final_tools: list[dict[str, Any]] = []
        for td in cleaned_tools:
            fn_raw = td.get("function")
            fn_block = fn_raw if isinstance(fn_raw, dict) else {}
            tname = str(fn_block.get("name") or td.get("name") or "").strip()
            if tname in _BRIDGE_TOOL_NAMES:
                stripped_bridge.add(tname)
                seen_names.discard(tname)
                continue
            final_tools.append(td)
        cleaned_tools = final_tools
    elif tool_search_idx is not None:
        pass  # Cleaned tool_search description already stored in cleaned_tools[tool_search_idx].

    # 4. Promote permitted raw OpenAI function schemas directly into child.tools (deduped).
    for name in permitted:
        if name in seen_names:
            continue
        raw_schema = schemas_map.get(name)
        if not isinstance(raw_schema, dict):
            continue
        cleaned_tools.append({"type": "function", "function": copy.deepcopy(raw_schema)})
        seen_names.add(name)

    # 5. Publish tools, valid_tool_names, and freeze snapshot generation against compaction re-deferral.
    child.tools = cleaned_tools
    raw_valid = getattr(child, "valid_tool_names", None)
    prev_valid: set[str] = {str(x) for x in raw_valid if x} if isinstance(raw_valid, (set, frozenset, list, tuple)) else set()
    prev_valid.difference_update(stripped_bridge)
    prev_valid.difference_update(all_hive_names - permitted_set)
    prev_valid.update(n for n in seen_names if n)
    child.valid_tool_names = prev_valid
    child._tool_snapshot_generation = _FROZEN_TOOL_SNAPSHOT_GENERATION
    return list(permitted)


_STRATUM0_SCHEMAS_SECTION_RE = re.compile(
    r"\n\nCanonical hive_\* tool schemas \(byte-identical[^\n]*\):\n\[[^\n]*\]",
)


def _strip_stratum0_schemas(text: str) -> str:
    """Remove the canonical JSON schema dump section while keeping the Stratum-0 base contract."""
    return _STRATUM0_SCHEMAS_SECTION_RE.sub("", text)


def _radix_context_prefix(context: Any, *, include_schemas: bool = True) -> Any:
    """Prepend the byte-identical Radix Stratum 0 when the packet does not already carry it.

    When ``include_schemas=False`` (restricted leaf/judge/helper child launches), omit the
    canonical full-9-tool JSON dump and strip any pre-attached dump so excluded tools are not
    leaked as text into restricted prompts.
    """
    if context is None or _radix is None:
        return context
    try:
        text = str(context)
        if not text.strip():
            return context
        if _radix.RADIX_STRATUM0_MARKER in text[:600]:
            return text if include_schemas else _strip_stratum0_schemas(text)
        s0 = _radix.stratum0_block(include_schemas=include_schemas)
        return f"{s0}\n\n{text}" if s0 else context
    except Exception:
        return context


def _radix_launch_kwargs(
    *,
    context: Any,
    provider: str = "",
    model: str = "",
    parent_agent: Any = None,
    builder_impl: Any = None,
) -> dict[str, Any]:
    """Provider-accepted sticky scope cache-affinity kwargs (empty when unsupported)."""
    if _radix is None:
        return {}
    try:
        aff_key = _radix.extract_cache_affinity(context)
        if not aff_key:
            return {}
        prov = str(provider or getattr(parent_agent, "provider", "") or "").strip()
        mdl = str(model or getattr(parent_agent, "model", "") or "").strip()
        hint = _radix.cache_affinity_hint(provider=prov, model=mdl, key=aff_key)
        if not hint:
            return {}
        params: dict[str, Any] = {}
        if callable(builder_impl):
            with contextlib.suppress(Exception):
                params = dict(inspect.signature(builder_impl).parameters)
        allows_var = any(
            getattr(p, "kind", None) == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        out: dict[str, Any] = {}
        field = str(hint.get("field") or "")
        if field and field in hint and (field in params or allows_var or not callable(builder_impl)):
            out[field] = hint[field]
        for key in ("cache_affinity", "prompt_cache_key", "cache_control", "cached_content"):
            if key in hint and key not in out and (key in params or allows_var):
                out[key] = hint[key]
        return out
    except Exception:
        return {}


def _build_child_kwargs(
    *,
    goal: str,
    context: str | None,
    toolsets: list[str] | None,
    model: str | None,
    parent_agent: Any,
    override_provider: str | None = None,
    override_reasoning_effort: Any = None,
    override_service_tier: str | None = None,
    disabled_toolsets: list[str] | tuple[str, ...] | None = None,
    role: str = "leaf",
    subagent_id: str | None = None,
    session_id: str | None = None,
    expect_endpoint: tuple[str, str] | None = None,
    max_tokens: int | None = None,
    max_iterations: int | None = None,
    max_step_turns: int | None = None,
    scope_id: str | None = None,
    agent_key: str | None = None,
) -> dict[str, Any]:
    """Keyword-only argument dict matching agent.subagents.results._build_child_preserving_parent_tools."""
    iterations = int(max_iterations) if max_iterations else _resolve_child_max_iterations(parent_agent)
    if max_step_turns and int(max_step_turns) > 0:
        # TURN-CAP: never silently slam priced/cloud routes from host >=250 down to 60 turns.
        # Only clamp free/local endpoints automatically unless the caller passed max_iterations explicitly.
        _apply_step_cap = True
        try:
            from .. import policies as _pol_hb  # type: ignore[import-not-found]
            _is_free = getattr(_pol_hb, "is_free_endpoint", None)
            if callable(_is_free) and (override_provider or model) and not _is_free(override_provider, model):
                _apply_step_cap = False
        except Exception:
            pass
        if _apply_step_cap:
            iterations = min(iterations, int(max_step_turns))
    # Iteration 1 / Wave 31: Stratum-0 must stay byte-identical across ALL child seats
    # (@coordinator, coders, judges, helpers) when the host already passes native tools=[].
    # Dumping all 9 hive_* JSON schemas into @coordinator broke KV-cache sharing at byte ~2.5K!
    context = _radix_context_prefix(context, include_schemas=False)
    # Recompute Radix telemetry against final transmitted bytes (overwrites any pre-strip entry).
    if _radix is not None and scope_id and isinstance(context, str) and context.strip():
        with contextlib.suppress(Exception):
            _meas_fn = getattr(_radix, "measure_radix_prefix", None)
            if callable(_meas_fn):
                _shared_chars, _total_chars = _meas_fn(context)
                if _shared_chars > 0:
                    _ak = str(agent_key or subagent_id or session_id or role or "agent").strip()
                    _radix.record_compiled(
                        str(scope_id).strip(),
                        _ak,
                        shared_prefix_chars=_shared_chars,
                        total_chars=_total_chars,
                    )
    kw: dict[str, Any] = {
        "task_index": 0,
        "goal": goal,
        "context": context,
        "toolsets": list(toolsets) if toolsets else None,
        "model": model,
        "max_iterations": max(1, iterations),
        "task_count": 1,
        "parent_agent": parent_agent,
        "role": role or "leaf",
    }
    # MOD-06: a per-response cap is only forwarded when the host builder declares it, so no
    # stray kwarg can break a child build on an older host.
    if max_tokens and int(max_tokens) > 0:
        kw["max_tokens"] = int(max_tokens)
    if override_provider:
        kw["override_provider"] = override_provider
    if override_reasoning_effort:
        kw["override_reasoning_effort"] = override_reasoning_effort
    if override_service_tier:
        kw["override_service_tier"] = override_service_tier
    if disabled_toolsets:
        kw["disabled_toolsets"] = list(disabled_toolsets)
    if subagent_id:
        kw["subagent_id"] = subagent_id
    if session_id:
        kw["session_id"] = session_id
    if expect_endpoint is not None:
        kw["expect_endpoint"] = expect_endpoint
    builder_impl = _lazy_hermes_attr("agent.subagents.spawn", "_build_child_agent")
    # Wave 28.19: sticky scope-level cache-affinity hint, only where the provider accepts one
    # (and only when the host child builder declares the parameter).
    _aff_kw = _radix_launch_kwargs(
        context=context,
        provider=str(override_provider or ""),
        model=str(model or ""),
        parent_agent=parent_agent,
        builder_impl=builder_impl,
    )
    if _aff_kw:
        kw.update(_aff_kw)
    if callable(builder_impl):
        with contextlib.suppress(Exception):
            params = inspect.signature(builder_impl).parameters
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                kw = {k: v for k, v in kw.items() if k in params}
    return kw

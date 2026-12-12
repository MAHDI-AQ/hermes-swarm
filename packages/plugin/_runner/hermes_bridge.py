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
        try:
            from agent.daemon_pool import DaemonThreadPoolExecutor
            set_scalar("_PoolCls", DaemonThreadPoolExecutor)
        except ImportError:  # pragma: no cover
            from concurrent.futures import ThreadPoolExecutor
            set_scalar("_PoolCls", ThreadPoolExecutor)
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


def _resolve_model_tier_spec(ctx: Any, tier_name: str) -> dict[str, Any]:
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


def _is_quota_or_rate_error(exc: Any) -> bool:
    low = str(exc or "").lower()
    return any(tok in low for tok in ("429", "quota", "rate_limit", "rate limit", "insufficient_quota", "capacity"))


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
    r"\b401\b|unauthori[sz]ed|invalid[_ ]api[_ ]key|authentication[_ ]error|invalid[_ ]token|no api key",
    re.IGNORECASE,
)
_PROVIDER_PAYMENT_RE = re.compile(
    r"\b402\b|payment[_ ]required|insufficient[_ ](?:credit|funds|balance)|billing|out of credits",
    re.IGNORECASE,
)
_PROVIDER_QUOTA_RE = re.compile(
    r"\b429\b|quota|rate[_ ]?limit|insufficient_quota|too many requests|capacity",
    re.IGNORECASE,
)
_PROVIDER_UNREACHABLE_RE = re.compile(
    r"connectionrefused|connection refused|errno 111|\[winerror 10061\]|newconnectionerror"
    r"|maxretryerror|failed to establish a new connection|name or service not known",
    re.IGNORECASE,
)
_PROVIDER_UNAVAILABLE_RE = re.compile(
    r"\b50[234]\b|service unavailable|overloaded|temporarily unavailable|bad gateway|gateway timeout",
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
    status = 0
    with contextlib.suppress(Exception):
        raw_status = getattr(exc, "status_code", None) or getattr(exc, "status", None) or getattr(exc, "code", None)
        status = int(raw_status or 0)
    kind = ""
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


def _resolve_reasoning_effort(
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
        cli_ref = getattr(getattr(ctx, "_manager", None), "_cli_ref", None)
        agent = getattr(cli_ref, "agent", None) if cli_ref is not None else None
        if agent is not None:
            ts = getattr(agent, "enabled_toolsets", None)
            if ts is not None:
                return ts
        direct_ag = getattr(ctx, "agent", None)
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
    if ctx is not None:
        cli_ref = getattr(getattr(ctx, "_manager", None), "_cli_ref", None)
        ag = getattr(cli_ref, "agent", None) if cli_ref is not None else None
        if _is_real_ai_agent(ag):
            return ag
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
) -> list[str]:
    """Return ordered list of permitted hive_* tool names for a swarmed teammate."""
    prof = resolve_role_profile(role_profile or "coder")
    schemas_map = _load_hive_schemas_map()
    if prof.can_manage:
        base_names = list(schemas_map.keys())
    else:
        base_names = [n for n in _DIRECT_WORKER_HIVE_TOOLS if n in schemas_map]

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
) -> list[str]:
    """Promote permitted hive_* schemas directly onto a swarmed teammate AIAgent and freeze its tool snapshot.

    100% plugin-only: writes raw OpenAI function schemas into ``child.tools`` and ``child.valid_tool_names``,
    strips hive_* from deferred/tool_search state (removing bridge tools when no other deferred tools remain),
    and freezes ``child._tool_snapshot_generation = 2_147_483_647`` so compaction refreshes never re-defer them.
    """
    if child is None:
        return []
    schemas_map = _load_hive_schemas_map()
    permitted = _permitted_direct_hive_names(role_profile, allowed_toolsets=allowed_toolsets)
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
) -> dict[str, Any]:
    """Keyword-only argument dict matching agent.subagents.results._build_child_preserving_parent_tools."""
    kw: dict[str, Any] = {
        "task_index": 0,
        "goal": goal,
        "context": context,
        "toolsets": list(toolsets) if toolsets else None,
        "model": model,
        "max_iterations": _resolve_child_max_iterations(parent_agent),
        "task_count": 1,
        "parent_agent": parent_agent,
        "role": role or "leaf",
    }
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
    if callable(builder_impl):
        with contextlib.suppress(Exception):
            params = inspect.signature(builder_impl).parameters
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                kw = {k: v for k, v in kw.items() if k in params}
    return kw

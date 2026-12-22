"""Swarm tools submodule: scope."""
from __future__ import annotations

import contextlib, importlib, json, math, os, re, stat, sys, time, uuid
from pathlib import Path
from typing import Any

from ._ref import tools_ref as _t

_SPACES_RESOLVER: Any = None
_SPACES_RESOLVER_PROBED = False
_FEATURE_CATALOG: Any = None
_FEATURE_CATALOG_PROBED = False


def _feature_catalog_module() -> Any:
    """Lazy ``_policies.feature_catalog`` (Wave 28.6) in package or flat load mode."""
    global _FEATURE_CATALOG, _FEATURE_CATALOG_PROBED
    if _FEATURE_CATALOG_PROBED:
        return _FEATURE_CATALOG
    _FEATURE_CATALOG_PROBED = True
    try:
        _FEATURE_CATALOG = importlib.import_module(
            "._policies.feature_catalog",
            package=(__package__ or "").rpartition(".")[0],
        )
        return _FEATURE_CATALOG
    except Exception:
        pass
    try:
        root = str(Path(__file__).resolve().parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        _FEATURE_CATALOG = importlib.import_module("_policies.feature_catalog")
    except Exception:
        _FEATURE_CATALOG = None
    return _FEATURE_CATALOG


def _renew_gateway_activity_lease(conn: Any, ctx: Any) -> None:
    """Refresh the advisory gateway active-work lease right after a scope opens/launches."""
    mod = None
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._watchdog.service"] if root else []) + ["_watchdog.service"]:
        try:
            mod = importlib.import_module(dotted)
            break
        except Exception:
            mod = None
    fn = getattr(mod, "renew_gateway_activity_lease", None) if mod is not None else None
    if not callable(fn):
        return
    db_path = ""
    try:
        db_path = str(_t._conn_db_file(conn) or "")
    except Exception:
        db_path = ""
    try:
        fn(db_paths=[db_path] if db_path else None, ctx=ctx)
    except Exception:
        pass


def _sync_baton_module() -> Any:
    """Lazy ``_runner.sync_baton`` (Wave 30.1A sync in-tool baton), fail-safe."""
    mod = None
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._runner.sync_baton"] if root else []) + ["_runner.sync_baton"]:
        try:
            mod = importlib.import_module(dotted)
            break
        except Exception:
            mod = None
    if mod is not None:
        return mod
    for name, loaded in list(sys.modules.items()):
        if name.endswith("._runner.sync_baton") and loaded is not None:
            return loaded
    return None


def _notify_sync_state(scope_id: str = "", *, reason: str = "") -> None:
    """Wake any blocked ``hive_scope(launch/resume, wait=True)`` waiter (fail-safe)."""
    mod = _sync_baton_module()
    fn = getattr(mod, "notify_scope_state_changed", None) if mod is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            fn(str(scope_id or ""), reason=str(reason or ""))


def _clear_scope_user_stopped(scope_id: str) -> None:
    """Clear the in-RAM user-STOP fence in ``_hooks.lifecycle`` on explicit resume/reopen/launch."""
    sid = str(scope_id or "").strip()
    if not sid:
        return
    mod = None
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._hooks.lifecycle"] if root else []) + ["_hooks.lifecycle"]:
        mod = sys.modules.get(dotted)
        if mod is not None:
            break
    if mod is None:
        for name, loaded in list(sys.modules.items()):
            if name.endswith("._hooks.lifecycle") and loaded is not None:
                mod = loaded
                break
    if mod is None:
        for dotted in ([f"{root}._hooks.lifecycle"] if root else []) + ["_hooks.lifecycle"]:
            try:
                mod = importlib.import_module(dotted)
                break
            except Exception:
                mod = None
    fn = getattr(mod, "clear_scope_user_stopped", None) if mod is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            fn(sid)


_FINITE_PLATFORMS = frozenset(
    {"cron", "kanban", "oneshot", "batch", "stateless", "http", "api", "webhook", "headless", "ci", "eval", "subagent"}
)
_INTERACTIVE_PLATFORMS = frozenset(
    {
        "desktop",
        "gateway",
        "web",
        "tui",
        "cli",
        "interactive",
        "telegram",
        "slack",
        "discord",
        "teams",
        "matrix",
        "whatsapp",
        "signal",
    }
)
_FINITE_SESSION_KEY_PREFIXES = (
    "cron:",
    "kanban:",
    "oneshot:",
    "batch:",
    "http:",
    "api:",
    "webhook:",
    "stateless:",
)
_ASYNC_TURN_PARK_NEXT = (
    "End your turn cleanly with a brief status line. Do not poll or block — you will "
    "automatically wake in a new turn when the swarm finishes or needs your input."
)


def _session_env_or_os(name: str) -> str:
    try:
        from gateway.session_context import get_session_env

        val = str(get_session_env(name) or "").strip()
        if val:
            return val
    except Exception:
        pass
    return str(os.environ.get(name) or "").strip()


def _is_truthy_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _is_interactive_async_session(ctx: Any) -> bool:
    """True when running in an interactive/Desktop/gateway session that supports async turn-parking.

    Mirrors Hermes's native ``delegate_task(background=True)`` model: interactive Desktop,
    Gateway, messaging, and TTY CLI sessions park cleanly and wake in a new turn when the
    swarm settles or needs input, while finite/one-shot runs (``HERMES_ONESHOT``,
    ``HERMES_NONINTERACTIVE``, cron/kanban/stateless HTTP, or explicit sync callers) stay
    synchronous via ``sync_baton``.
    """
    # 1. Explicit finite / one-shot env opt-outs always win.
    for env_name in (
        "HERMES_ONESHOT",
        "HERMES_NONINTERACTIVE",
        "HERMES_BATCH",
        "HERMES_CRON",
        "HERMES_KANBAN",
        "HERMES_SWARM_SYNC_LAUNCH",
    ):
        if _is_truthy_flag(_session_env_or_os(env_name)):
            return False

    # 2. Explicit config overrides via centralized runtime config (plus optional ctx override).
    with contextlib.suppress(Exception):
        _cfg_map = _t._runtime_cfg() or {}
        if _is_truthy_flag(_cfg_map.get("sync_launch_default", None)):
            return False
        async_cfg = _cfg_map.get("async_launch_default", None)
        if async_cfg is not None:
            return _is_truthy_flag(async_cfg)
    _get_cfg = getattr(ctx, "get_config", None) if ctx is not None else None
    if callable(_get_cfg):
        with contextlib.suppress(Exception):
            if _is_truthy_flag(_get_cfg("sync_launch_default", None)):
                return False
            async_cfg = _get_cfg("async_launch_default", None)
            if async_cfg is not None:
                return _is_truthy_flag(async_cfg)

    # 3. Direct ctx / parent-agent flags.
    if ctx is not None:
        if bool(getattr(ctx, "oneshot", False)) or bool(getattr(ctx, "_oneshot_session", False)):
            return False
        if getattr(ctx, "interactive", None) is False or getattr(ctx, "is_interactive", None) is False:
            return False

    parent: Any = None
    if ctx is not None:
        parent = getattr(ctx, "agent", None) or getattr(ctx, "parent_agent", None)
    if parent is None:
        with contextlib.suppress(Exception):
            hb = None
            root = (__package__ or "").rpartition(".")[0]
            for dotted in ([f"{root}._runner.hermes_bridge"] if root else []) + ["_runner.hermes_bridge"]:
                hb = sys.modules.get(dotted)
                if hb is not None:
                    break
            getter = getattr(hb, "_get_active_subagent_parent", None) if hb is not None else None
            if callable(getter):
                parent = getter()
    if parent is not None and bool(getattr(parent, "_oneshot_session", False)):
        return False

    # 4. Platform and session-key classification.
    platforms = [
        str(getattr(ctx, "platform", "") or "").strip().lower() if ctx is not None else "",
        str(getattr(ctx, "surface", "") or "").strip().lower() if ctx is not None else "",
        str(getattr(parent, "platform", "") or "").strip().lower() if parent is not None else "",
        _session_env_or_os("HERMES_PLATFORM").lower(),
    ]
    for plat in platforms:
        if plat in _FINITE_PLATFORMS:
            return False

    skeys = [
        _current_session_key(),
        str(getattr(ctx, "session_key", "") or "").strip() if ctx is not None else "",
        str(getattr(parent, "gateway_session_key", "") or "").strip() if parent is not None else "",
    ]
    non_empty_skeys = [sk for sk in skeys if sk]
    for sk in non_empty_skeys:
        if sk.lower().startswith(_FINITE_SESSION_KEY_PREFIXES):
            return False

    # 5. Positive interactive / Desktop / gateway signals.
    if ctx is not None and (getattr(ctx, "is_interactive", None) is True or getattr(ctx, "interactive", None) is True):
        return True
    if any(plat in _INTERACTIVE_PLATFORMS for plat in platforms):
        return True
    if non_empty_skeys:
        return True
    for env_name in ("HERMES_DESKTOP", "HERMES_GATEWAY", "HERMES_INTERACTIVE"):
        if _is_truthy_flag(_session_env_or_os(env_name)):
            return True
    if parent is not None and getattr(parent, "_oneshot_session", None) is False:
        return True
    if not os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("CI"):
        with contextlib.suppress(Exception):
            if hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
                return True
    return False


def _parse_sync_wait_args(args: dict[str, Any], *, default_wait: bool) -> tuple[bool, float, bool]:
    """``(wait, timeout_s, detach)`` for launch/resume. 0 timeout = unlimited."""
    detach = any(
        bool(_t._parse_bool(args.get(_k), False))
        for _k in ("detach", "background", "background_campaign", "campaign")
    )
    wait_raw = args.get("wait")
    if detach:
        wait = False
    elif wait_raw is None:
        wait = bool(default_wait)
    else:
        wait = bool(_t._parse_bool(wait_raw, default_wait))
    timeout_s = 0.0
    raw_to = args.get("timeout_s")
    if raw_to not in (None, ""):
        with contextlib.suppress(Exception):
            cand_to = float(raw_to)
            timeout_s = max(0.0, cand_to) if math.isfinite(cand_to) else 0.0
    return wait, timeout_s, detach


def _run_sync_wait(
    ctx: Any,
    conn: Any,
    scope_id: str,
    *,
    timeout_s: float = 0.0,
) -> dict[str, Any] | None:
    """Call the v0.30 sync baton; ``None`` when the module/contract is unavailable."""
    mod = _sync_baton_module()
    fn = getattr(mod, "run_scope_until_settled_or_blocked", None) if mod is not None else None
    if not callable(fn):
        return None
    opts_cls = getattr(mod, "SyncLaunchOptions", None)
    opts = None
    if callable(opts_cls):
        with contextlib.suppress(Exception):
            opts = opts_cls(wait=True, timeout_s=float(timeout_s or 0.0))
    try:
        res = fn(ctx, conn, scope_id, options=opts)
    except Exception as exc:  # noqa: BLE001 - tool handler must never raise
        _t.logger.warning("sync baton wait failed for %s: %s", scope_id, exc)
        return None
    return res if isinstance(res, dict) else None


def _scope_interaction_settings(
    scope: Any = None,
    *,
    args: Any = None,
    project_root: str = "",
) -> dict[str, Any]:
    """Resolve interaction mode + concierge policy for a scope and optionally explicit args."""
    loop_spec: dict[str, Any] = {}
    if isinstance(scope, dict):
        raw_lp = scope.get("loop_spec_json")
        if isinstance(raw_lp, str) and raw_lp.strip():
            try:
                parsed = json.loads(raw_lp)
                if isinstance(parsed, dict):
                    loop_spec = parsed
            except Exception:
                loop_spec = {}
        elif isinstance(raw_lp, dict):
            loop_spec = raw_lp
    root = str(project_root or "").strip()
    if not root:
        root = str(loop_spec.get("project_root") or loop_spec.get("cwd") or "").strip()
    settings_fn = getattr(_t._policies, "resolve_interaction_settings", None)
    if callable(settings_fn):
        try:
            settings = settings_fn(root or None, run_override=args, scope_loop_spec=loop_spec)
            if isinstance(settings, dict):
                return settings
        except Exception:
            pass
    mode_fn = getattr(_t._policies, "normalize_interaction_mode", None)
    mode = str(mode_fn("pyramid") if callable(mode_fn) else "pyramid")
    return {
        "interaction_mode": mode,
        "proactive_suggestions": "off",
        "interaction_mode_contract": {},
        "proactive_suggestions_contract": {},
    }


_CAPABILITIES_DEFAULT_BYTE_BUDGET = 7800


def _parse_optional_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw or "").strip().lower()
    return text in ("1", "true", "yes", "on")


def _compact_cap_summary(raw: Any, limit: int = 100) -> str:
    text = " ".join(str(raw or "").split())
    if limit > 0 and len(text) > limit:
        return text[: max(1, limit - 1)].rstrip() + "…"
    return text


def _scope_action_capabilities(args: dict[str, Any], *, session_id: str = "", **kwargs: Any) -> str:
    """``hive_scope(action='capabilities', intent=..., query=..., detail=False)`` — sub-5ms catalog lookup.

    AUX-03: returns a compact ``< 8 KB`` catalog by default; pass ``detail=True``
    (or ``verbose=True``) for the full verbose catalog entries and contracts.
    """
    mod = _feature_catalog_module()
    if mod is None:
        return _t._fail("feature catalog unavailable in this build", error_code="catalog_unavailable")
    try:
        intent = _t._text(args.get("intent"), "intent", limit=80).strip()
        query = _t._text(args.get("query"), "query", limit=400).strip()
        kind = _t._text(args.get("kind"), "kind", limit=32).strip().lower()
        limit = _t._int(args.get("limit"), 0, low=0)
    except (ValueError, OverflowError, TypeError) as exc:
        return _t._fail(str(exc), error_code="invalid_param")
    raw_detail = args.get("detail") if args.get("detail") is not None else args.get("verbose")
    detail = _parse_optional_bool(raw_detail)
    result = mod.lookup(intent=intent, query=query, kind=kind, limit=limit)
    if not isinstance(result, dict):
        return _t._fail("feature catalog lookup failed", error_code="catalog_error")
    project_root = str(
        args.get("project_root") or kwargs.get("project_root") or kwargs.get("cwd") or ""
    ).strip()
    settings = _scope_interaction_settings(None, args=args, project_root=project_root)
    payload = {k: v for k, v in result.items() if k != "ok"}
    if int(payload.get("count") or 0) == 0:
        intent_ids = [str(it.get("id") or "") for it in (payload.get("intents") or []) if isinstance(it, dict) and it.get("id")]
        return _t._ok(
            action="capabilities",
            query=query,
            intent=intent,
            count=0,
            features=[],
            intent_ids=intent_ids,
            hint=(
                "No matches. Try query='budget'|'limits'|'unfreeze'|'config'|'inspect'|'step_control'|'member_control' "
                "or call hive_scope(action='budget'|'inspect'|'config') directly."
            ),
        )
    if detail:
        if intent and not result.get("intent"):
            payload["hint"] = "Unknown intent; choose one of the six intents returned in `intents`."
        payload.update(
            {
                "detail": True,
                "session_id_present": bool(str(session_id or "").strip()),
                "interaction_mode": settings.get("interaction_mode", "pyramid"),
                "interaction_mode_contract": settings.get("interaction_mode_contract") or {},
                "proactive_suggestions": settings.get("proactive_suggestions", "off"),
                "proactive_suggestions_contract": settings.get("proactive_suggestions_contract") or {},
            }
        )
        return _t._ok(action="capabilities", **payload)

    raw_features = [f for f in (payload.get("features") or []) if isinstance(f, dict)]
    compact_intents = [
        {"id": str(it.get("id") or ""), "label": str(it.get("label") or "")}
        for it in (payload.get("intents") or [])
        if isinstance(it, dict) and it.get("id")
    ]
    intent_ids = [it["id"] for it in compact_intents]
    intent_counts: dict[str, int] = {}
    compact_all: list[dict[str, Any]] = []
    for f in raw_features:
        f_intent = str(f.get("intent") or "")
        if f_intent:
            intent_counts[f_intent] = intent_counts.get(f_intent, 0) + 1
        status_low = str(f.get("status") or "active").strip().lower()
        compact_all.append(
            {
                "id": str(f.get("id") or ""),
                "title": str(f.get("title") or ""),
                "intent": f_intent,
                "enabled": status_low not in ("disabled", "off", "deprecated"),
                "summary": _compact_cap_summary(f.get("summary") or f.get("description") or "", 100),
            }
        )

    narrowed = bool(intent or query or kind)
    total_count = int(payload.get("total_matches") or len(compact_all))
    compact_payload: dict[str, Any] = {
        "intent": payload.get("intent", ""),
        "intent_label": payload.get("intent_label", ""),
        "query": payload.get("query", query),
        "kind": payload.get("kind", kind),
        "catalog_version": payload.get("catalog_version", ""),
        "detail": False,
        "session_id_present": bool(str(session_id or "").strip()),
        "interaction_mode": settings.get("interaction_mode", "pyramid"),
        "proactive_suggestions": settings.get("proactive_suggestions", "off"),
        "intents": compact_intents,
        "intent_ids": intent_ids,
        "total_count": total_count,
        "count": 0,
        "truncated": False,
        "features": [],
    }
    if narrowed:
        compact_payload["interaction_mode_contract"] = settings.get("interaction_mode_contract") or {}
    if intent and not result.get("intent"):
        compact_payload["hint"] = "Unknown intent; choose one of the six intents returned in `intents`."
    else:
        compact_payload["hint"] = "Pass detail=True (or narrow with intent=/query=) for full contracts."

    # Pack entries strictly under the 8 KB budget (measuring the real JSON encoding).
    packed: list[dict[str, Any]] = []
    budget_reserve = 320  # room for truncated/intent_counts/hint adjustments & outer ok envelope
    used_bytes = len(json.dumps({"ok": True, "action": "capabilities", **compact_payload}, ensure_ascii=False).encode("utf-8"))
    for item in compact_all:
        item_bytes = len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 2
        if used_bytes + item_bytes + budget_reserve > _CAPABILITIES_DEFAULT_BYTE_BUDGET:
            break
        packed.append(item)
        used_bytes += item_bytes

    compact_payload["features"] = packed
    compact_payload["count"] = len(packed)
    if len(packed) < len(compact_all) or len(packed) < total_count:
        compact_payload["truncated"] = True
        compact_payload["intent_counts"] = intent_counts
        if not (intent and not result.get("intent")):
            compact_payload["hint"] = (
                "Compact catalog capped under 8 KB. Narrow with intent=, query=, or pass detail=True for full metadata."
            )

    encoded = _t._ok(action="capabilities", **compact_payload)
    while len(encoded.encode("utf-8")) > 8000 and packed:
        packed.pop()
        compact_payload["count"] = len(packed)
        compact_payload["truncated"] = True
        compact_payload["intent_counts"] = intent_counts
        encoded = _t._ok(action="capabilities", **compact_payload)
    return encoded


def _looks_like_git_project(cwd: str) -> bool:
    """A real repo checkout must stay a project even if its path is also a temp root."""
    raw = str(cwd or "").strip()
    if not raw:
        return False
    try:
        return (Path(raw) / ".git").exists()
    except OSError:
        return False


def _spaces_resolver() -> Any:
    """Lazy ``_spaces.resolver`` (Wave 28.3) in package or flat load mode."""
    global _SPACES_RESOLVER, _SPACES_RESOLVER_PROBED
    if _SPACES_RESOLVER_PROBED:
        return _SPACES_RESOLVER
    _SPACES_RESOLVER_PROBED = True
    try:
        _SPACES_RESOLVER = importlib.import_module("._spaces.resolver", package=(__package__ or "").rpartition(".")[0])
        return _SPACES_RESOLVER
    except Exception:
        pass
    try:
        _SPACES_RESOLVER = _t._import_parent_sibling("_spaces.resolver", "_spaces/resolver.py", required=False)
        if _SPACES_RESOLVER is not None:
            return _SPACES_RESOLVER
    except Exception:
        pass
    try:
        root = str(Path(__file__).resolve().parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        _SPACES_RESOLVER = importlib.import_module("_spaces.resolver")
    except Exception:
        _SPACES_RESOLVER = None
    return _SPACES_RESOLVER


def _resolve_scope_space_root(cwd: str, session_id: str, goal: str, ctx: Any = None) -> dict[str, Any] | None:
    """Resolve the isolated Topic Space / Named Space / project workspace for a root scope."""
    if _looks_like_git_project(cwd):
        return None
    mod = _spaces_resolver()
    if mod is None:
        return None
    try:
        rec = mod.resolve_space(
            cwd=cwd,
            session_id=session_id,
            topic=goal,
            create=True,
            ctx=ctx,
        )
    except Exception:
        return None
    return rec if isinstance(rec, dict) else None


def _make_tree_writable(root: Path) -> None:
    """Git objects are read-only on Windows; keep an owned shadow tree removable."""
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            with contextlib.suppress(OSError):
                os.chmod(dirpath, stat.S_IRWXU)
            for name in filenames:
                with contextlib.suppress(OSError):
                    os.chmod(os.path.join(dirpath, name), stat.S_IREAD | stat.S_IWRITE)
            for name in dirnames:
                with contextlib.suppress(OSError):
                    os.chmod(os.path.join(dirpath, name), stat.S_IRWXU)
    except Exception:
        return


def _ensure_space_shadow_repo(conn: Any, scope_id: str, project_root: str) -> None:
    """Eagerly materialize a Topic/Named Space shadow repo before the watchdog boot pass.

    Topic spaces live under plugin-data (never git trees). Creating their shadow repo on
    the scope-open path means the watchdog skips the lazy git bootstrap and its background
    handle never races a partition cleanup; the owned tree is kept removable on Windows.
    """
    if not scope_id or not project_root:
        return
    try:
        try:
            from .._runner import shadow_git as sg  # type: ignore[import-not-found]
        except Exception:
            sg = _t._import_parent_sibling("_runner.shadow_git", "_runner/shadow_git.py", required=False)
        if sg is None:
            return
        bus_root = _t._bus_root_for_conn(conn)
        if not bus_root:
            return
        shadow = Path(str(sg.shadow_dir(bus_root, scope_id) or ""))
        if not (shadow / "HEAD").is_file():
            sg.ensure_shadow_repo(project_root, bus_root, scope_id)
        _make_tree_writable(shadow)
    except Exception:
        return


def _current_session_key() -> str:
    try:
        from gateway.session_context import get_session_env

        val = str(get_session_env("HERMES_SESSION_KEY") or "").strip()
        if val:
            return val
    except Exception:
        pass
    return str(os.environ.get("HERMES_SESSION_KEY") or "").strip()

_DYNAMIC_ORCHESTRATION_GUIDANCE = (
    "Vision-Only Primary active: launch @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...) "
    "and stay strictly at user vision, steering @coordinator, and judging proof — leave coding, builds, tests, "
    "and browsers to the swarm (including on completion; push gaps back via hive_post(to='coordinator', ...), which reopens automatically). "
    "@coordinator may delegate Coordinator Helpers (lead nested sub-swarms via parent_scope_id, planner, secretary) on large builds. "
    "Roles are role= parameter values (not tool names); run one hive_spawn per tool call. "
    "Live hive_* schemas and runtime rules take precedence over older notes."
)

def _targets_coordinator_or_all(conn: Any, scope_id: str | None, explicit_to: str, body: str) -> bool:
    """Return True when post targets @coordinator, a scope coordinator/lead handle, or @all."""
    coord_names: set[str] = {"coordinator", "all", "*"}
    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            for r in conn.execute(
                "SELECT role_name FROM roster WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead')",
                (scope_id,),
            ).fetchall():
                rn = str(r["role_name"] or "").strip().lstrip("@").lower()
                if rn:
                    coord_names.add(rn)
    exp_clean = str(explicit_to or "").strip().lstrip("@").lower()
    if exp_clean:
        return exp_clean in coord_names
    for tok in re.findall(r"(?<![A-Za-z0-9._-])@([A-Za-z0-9][A-Za-z0-9_-]*)", str(body or "")):
        if tok.lower() in coord_names:
            return True
    return False

def _open_scope_impl(
    conn: Any,
    args: dict[str, Any],
    *,
    session_id: str = "",
    ctx: Any = None,
    auto_reuse_existing: bool = False,
) -> dict[str, Any]:
    """Open a coordination scope cleanly (shared between hive_scope(open) and hive_spawn auto-open)."""
    sess = str(session_id or "").strip()
    if not sess:
        raise ValueError("Not authorized to access the requested scope.")
    tier = (_t._text(args.get("tier"), "tier").strip().upper() or "B")
    if tier not in ("A", "B", "C"):
        raise ValueError("tier must be A, B, or C")
    parent_scope_id = _t._text(args.get("parent_scope_id"), "parent_scope_id").strip() or None
    explicit_scope_id = _t._text(args.get("scope_id"), "scope_id").strip()
    if parent_scope_id:
        if not _t._is_session_authorized_for_scope(conn, parent_scope_id, sess):
            raise ValueError("Not authorized to access the requested scope.")
        parent_scope = _t._bus.scope_get(conn, parent_scope_id)
        if not parent_scope:
            raise ValueError("Not authorized to access the requested scope.")
        root_swarm_id = str(parent_scope.get("root_swarm_id") or parent_scope_id)
        canon_par = _t._canonical_session(conn, parent_scope_id, sess)
        par_member = _t._bus.member_row(conn, parent_scope_id, canon_par) if canon_par else None
        if (
            par_member is None
            and parent_scope.get("parent_scope_id")
            and canon_par
            and canon_par == str(parent_scope.get("owner_session") or "")
        ):
            par_member = _t._bus.roster_find_in_tree(conn, root_swarm_id, canon_par)
        par_state = str((par_member or {}).get("state") or "").strip().lower()
        par_role = str((par_member or {}).get("role_profile") or "").strip().lower()
        if par_member is None or par_state == "retired" or not _t._driver.is_coordinator_role(par_role):
            raise ValueError("Only @coordinator or @lead may open nested sub-swarms.")
        parent_root_owner = _t._partition_owner_for_scope(conn, parent_scope) or str(parent_scope.get("owner_session") or "")
        if explicit_scope_id:
            conflict = _t._check_scope_id_lineage_conflict(
                explicit_scope_id,
                expected_root_owner=parent_root_owner or sess,
                expected_root_swarm_id=root_swarm_id,
            )
            if conflict:
                raise ValueError(conflict)
    else:
        pkg = _t._plugin_module()
        gate_fn = getattr(pkg, "is_swarm_opt_in_allowed", None) if pkg is not None else None
        if callable(gate_fn):
            allowed, gate_reason = gate_fn(sess, dict(args))
            if not allowed:
                raise ValueError(
                    gate_reason
                    or "Swarm launch blocked: user did not invoke /swarm or explicitly request a swarm."
                )
        if explicit_scope_id:
            conflict = _t._check_scope_id_lineage_conflict(explicit_scope_id, expected_root_owner=sess)
            if conflict:
                raise ValueError(conflict)
        root_swarm_id = explicit_scope_id or f"sw-{uuid.uuid4().hex[:10]}"

    vision_anchor = {
        "goal": _t._text(args.get("goal"), "goal", limit=65536).strip(),
        "constraints": _t._text(args.get("constraints"), "constraints", limit=65536).strip(),
        "acceptance": _t._text(args.get("acceptance"), "acceptance", limit=65536).strip(),
    }
    max_members = _t._int(args.get("max_members"), 0, low=0)
    tree_cap = _t._int(args.get("tree_cap"), 0, low=0)
    record_globs = _t._str_list(args.get("record_globs"))
    parent_step_id = _t._int(args.get("parent_step_id"), 0, low=0) or None
    workstream = _t._text(args.get("workstream"), "workstream", limit=80).strip()
    owner_ref = _t._text(args.get("owner"), "owner", limit=120).strip()
    # Root opens ALWAYS bind owner_session to the caller so foreign owner= values cannot hijack lineage.
    owner_session = sess
    if owner_ref and parent_scope_id:
        m_own = _t._bus.resolve_member(conn, parent_scope_id, owner_ref)
        owner_session = str((m_own or {}).get("child_session") or owner_ref)

    explicit_domain = _t._text(args.get("domain"), "domain", limit=32).strip().lower() or "auto"
    eff_domain = _t._infer_domain_profile(
        vision_anchor["goal"], vision_anchor["constraints"], vision_anchor["acceptance"], explicit_domain, ctx
    )
    loop_spec: dict[str, Any] = {"tier": tier, "domain_profile": eff_domain}
    # Wave 28.6: per-run interaction flags (`--room` / `--pyramid`, proactive_suggestions)
    # persist on the scope loop_spec and win over the .swarm cascade for this run.
    _iv_overrides = getattr(_t._policies, "interaction_overrides", None)
    if callable(_iv_overrides):
        try:
            _iv_map = _iv_overrides(args)
        except Exception:
            _iv_map = {}
        if isinstance(_iv_map, dict):
            for _iv_key in ("interaction_mode", "proactive_suggestions"):
                if _iv_map.get(_iv_key):
                    loop_spec[_iv_key] = _iv_map[_iv_key]
    requested_workflow = _t._text(args.get("workflow"), "workflow", limit=64).strip().lower()
    if requested_workflow:
        # TOPO-10: the workflow is the scope's declared DAG shape, so it is recorded on the
        # scope the moment it opens — a later launch/reopen plans from the same template.
        loop_spec["workflow"] = requested_workflow
    if workstream:
        loop_spec["workstream"] = workstream
    if tree_cap > 0:
        loop_spec["tree_cap"] = tree_cap
    if record_globs:
        loop_spec["record_globs"] = record_globs
    if not parent_scope_id:
        loop_spec["opt_in"] = True
    route_key = _current_session_key()
    if route_key:
        loop_spec["owner_route_key"] = route_key
    raw_open_paths: list[str] = []
    with contextlib.suppress(Exception):
        raw_open_paths = _t._str_list(args.get("paths") if args.get("paths") is not None else args.get("allowed_paths"))
    inferred_root = _t._extract_explicit_workspace_root(
        args,
        texts=(
            vision_anchor["goal"],
            _t._text(args.get("brief"), "brief", limit=65536).strip(),
            _t._text(args.get("objective"), "objective", limit=65536).strip(),
            vision_anchor["constraints"],
            vision_anchor["acceptance"],
        ),
        paths=raw_open_paths,
    )
    if not inferred_root and parent_scope_id:
        p_lp = _t._driver._json_loads((locals().get("parent_scope") or {}).get("loop_spec_json"), {})
        if isinstance(p_lp, dict):
            for wk in ("project_root", "cwd", *_t._WS_ROOT_KEYS):
                val = str(p_lp.get(wk) or "").strip()
                if val and val not in ("/", "\\"):
                    inferred_root = val
                    break
    if not inferred_root and not parent_scope_id:
        # Wave 28.3: a folderless chat in Hermes's default directory gets its own isolated
        # Topic Space (or its attached Named Space) instead of sharing the default cwd.
        cwd_now = _t.resolve_agent_cwd(ctx)
        space_rec = _resolve_scope_space_root(cwd_now, sess, vision_anchor.get("goal", ""), ctx)
        if isinstance(space_rec, dict):
            sp_kind = str(space_rec.get("kind") or "").strip()
            sp_root = str(space_rec.get("space_path") or "").strip()
            if sp_kind:
                loop_spec["space_kind"] = sp_kind
            if str(space_rec.get("space_name") or "").strip():
                loop_spec["space_name"] = str(space_rec.get("space_name") or "").strip()
            if sp_kind and sp_kind != "project" and sp_root:
                inferred_root = sp_root
                loop_spec["space_path"] = sp_root
    if inferred_root:
        try:
            _ir_p = Path(inferred_root)
            if not _ir_p.exists() and _ir_p.parent.is_dir() and _t._is_safe_workspace_dir(_ir_p):
                _ir_p.mkdir(parents=True, exist_ok=True)
        except Exception as _mk_exc:
            _t.logger.warning("greenfield subfolder mkdir failed for %r: %s", inferred_root, _mk_exc)
        loop_spec.setdefault("project_root", inferred_root)
        loop_spec.setdefault("cwd", inferred_root)

    open_kwargs: dict[str, Any] = {
        "root_swarm_id": root_swarm_id,
        "parent_scope_id": parent_scope_id,
        "parent_step_id": parent_step_id,
        "owner_session": owner_session,
        "tier": tier,
        "vision_anchor": vision_anchor,
        "plan_json": {},
        "loop_spec": loop_spec,
        "max_members": max_members,
    }
    explicit_scope_id = _t._text(args.get("scope_id"), "scope_id").strip()
    if explicit_scope_id:
        existing_sc = _t._bus.scope_get(conn, explicit_scope_id)
        if existing_sc is not None and not _t._is_session_authorized_for_scope(conn, explicit_scope_id, sess):
            raise ValueError("Not authorized to access the requested scope.")
    open_params = _t._bus_fn_params(_t._bus.scope_open)
    if explicit_scope_id and "scope_id" in open_params:
        open_kwargs["scope_id"] = explicit_scope_id
    if "domain_profile" in open_params:
        open_kwargs["domain_profile"] = eff_domain
    if "tree_cap" in open_params and tree_cap > 0:
        open_kwargs["tree_cap"] = tree_cap

    req_pack_id = _t._text(args.get("domain_pack"), "domain_pack", limit=64).strip()
    detected_pack: dict[str, Any] = {}
    if _t._domain_packs is not None:
        if req_pack_id and callable(getattr(_t._domain_packs, "get_domain_pack", None)):
            detected_pack = dict(_t._domain_packs.get_domain_pack(req_pack_id) or {})
        if not detected_pack and callable(getattr(_t._domain_packs, "auto_detect_domain_pack", None)):
            detected_pack = dict(
                _t._domain_packs.auto_detect_domain_pack(
                    vision_anchor.get("goal", ""),
                    domain_hint=(req_pack_id or eff_domain or None),
                )
                or {}
            )
    resolved_pack_id = req_pack_id or str(detected_pack.get("id") or detected_pack.get("pack_id") or "").strip()
    raw_oracle = args.get("oracle_manifest")
    if isinstance(raw_oracle, dict):
        oracle_manifest_obj = raw_oracle
    elif isinstance(detected_pack.get("oracle_manifest"), dict):
        oracle_manifest_obj = dict(detected_pack["oracle_manifest"])
    else:
        oracle_manifest_obj = {}

    if auto_reuse_existing and not parent_scope_id and not explicit_scope_id and owner_session:
        with _t._session_open_lock(owner_session):
            get_or_open = getattr(_t._bus, "scope_get_or_open_root", None)
            if callable(get_or_open):
                g_params = _t._bus_fn_params(get_or_open)
                filtered_kw = {k: v for k, v in open_kwargs.items() if k in g_params}
                raw_res = get_or_open(conn, **filtered_kw)
                if isinstance(raw_res, tuple):
                    scope_row_d, created_root = raw_res
                    scope = dict(scope_row_d or {})
                    if not created_root:
                        scope["reused_existing"] = True
                else:
                    scope = raw_res if isinstance(raw_res, dict) else {"scope": raw_res}
            else:
                existing = conn.execute(
                    "SELECT * FROM scopes WHERE owner_session = ? AND parent_scope_id IS NULL "
                    "AND state = 'open' AND closed_ts IS NULL ORDER BY created_ts DESC LIMIT 1",
                    (owner_session,),
                ).fetchone()
                if existing is not None:
                    scope = dict(existing)
                    scope["reused_existing"] = True
                else:
                    scope = _t._bus.scope_open(conn, **open_kwargs)
    else:
        scope = _t._bus.scope_open(conn, **open_kwargs)
    actual_sid = str((scope or {}).get("scope_id") or "")
    if actual_sid and (resolved_pack_id or oracle_manifest_obj):
        with contextlib.suppress(Exception):
            sc_cols = {r[1] for r in conn.execute("PRAGMA table_info(scopes)").fetchall()}
            updates_sc: list[str] = []
            params_sc: list[Any] = []
            if resolved_pack_id and "domain_pack" in sc_cols and not (scope or {}).get("domain_pack"):
                updates_sc.append("domain_pack = ?")
                params_sc.append(resolved_pack_id)
                if isinstance(scope, dict):
                    scope["domain_pack"] = resolved_pack_id
            if oracle_manifest_obj and "oracle_manifest_json" in sc_cols:
                updates_sc.append("oracle_manifest_json = ?")
                params_sc.append(json.dumps(oracle_manifest_obj))
                if isinstance(scope, dict):
                    scope["oracle_manifest_json"] = json.dumps(oracle_manifest_obj)
            if updates_sc:
                params_sc.append(actual_sid)
                _t._driver._db_write(
                    conn,
                    lambda: conn.execute(
                        f"UPDATE scopes SET {', '.join(updates_sc)} WHERE scope_id = ?",
                        tuple(params_sc),
                    ),
                )
    # Wave 1.4: probe the repo toolchain once, here, and persist the manifest on the scope row.
    # It runs AFTER the domain-pack manifest merge above so ``_oracles`` only adds its
    # ``toolchain`` key, and it is deliberately bounded/fail-open: the helper is TTL-cached
    # (fresh entries are one row read and never re-probe) and capped at 200 ms internally.
    # Packet compilation never probes; it only renders the cached commands.
    if actual_sid:
        with contextlib.suppress(Exception):
            oracle_fn = getattr(_t._bus, "scope_oracle_manifest", None)
            if callable(oracle_fn):
                _resolved_pr = _t._scope_project_root(conn, actual_sid) or str(inferred_root or "").strip()
                if not _resolved_pr:
                    with contextlib.suppress(Exception):
                        _resolved_pr = str(_t.resolve_agent_cwd(ctx) or "").strip()
                oracle_fn(
                    conn,
                    actual_sid,
                    project_root=_resolved_pr,
                )
    actual_root = str((scope or {}).get("root_swarm_id") or (scope or {}).get("scope_id") or root_swarm_id)
    _t._driver.remember_scope_owner(actual_root)
    if ctx is not None:
        if str(loop_spec.get("space_kind") or "") in ("topic", "named") and actual_sid and inferred_root:
            _ensure_space_shadow_repo(conn, actual_sid, inferred_root)
        _t._ensure_watchdog_started(ctx)
    _renew_gateway_activity_lease(conn, ctx)
    return scope if isinstance(scope, dict) else {"scope": scope}

def generate_morning_digest(store: Any, campaign_id: str, *, conn: Any = None, ctx: Any = None) -> dict[str, Any]:
    """Compile a concise morning_digest.md artifact and post a display card via ctx.post_card when available."""
    c = conn or getattr(store, "conn", None) or (store if hasattr(store, "execute") else None)
    close_c = False
    if c is None and isinstance(store, (str, Path)):
        c = _t._bus.connect(str(store))
        close_c = True
    if c is None:
        return {"ok": False, "error": "no store connection for morning digest"}
    try:
        camp_get = getattr(_t._bus, "campaign_get", None)
        camp = camp_get(c, campaign_id) if callable(camp_get) else None
        if not isinstance(camp, dict):
            return {"ok": False, "error": f"campaign {campaign_id!r} not found"}
        scope_id = str(camp.get("scope_id") or camp.get("root_swarm_id") or "").strip()
        cap_fn = getattr(_t._bus, "build_epoch_capsule", None)
        capsule = cap_fn(c, campaign_id) if callable(cap_fn) else ""
        bl_fn = getattr(_t._bus, "backlog_list", None)
        backlog = bl_fn(c, campaign_id) if callable(bl_fn) else []
        bl_done = sum(1 for b in (backlog or []) if isinstance(b, dict) and str(b.get("status") or "").lower() == "done")
        bl_open = sum(1 for b in (backlog or []) if isinstance(b, dict) and str(b.get("status") or "").lower() in ("pending", "active", "open"))
        raw_max_ep = camp.get("max_epochs")
        if raw_max_ep is None:
            max_ep_lbl = "1"
        else:
            try:
                max_ep_i = int(raw_max_ep)
            except (TypeError, ValueError):
                max_ep_i = 1
            max_ep_lbl = "unlimited" if max_ep_i == 0 else str(max_ep_i)
        md_lines = [
            f"# Morning Executive Brief — {camp.get('goal') or campaign_id}",
            f"- **Campaign:** `{campaign_id}` | **Mode:** `{camp.get('mode', 'bounded')}` | **State:** `{camp.get('state', 'open')}`",
            f"- **Epochs:** {int(camp.get('current_epoch') or 0)} / {max_ep_lbl} | **Backlog:** {bl_done} done, {bl_open} open",
        ]
        if capsule:
            md_lines.extend(["", "## Institutional Memory Capsule", str(capsule)[:4000]])
        digest_md = "\n".join(md_lines)
        art_id = 0
        if scope_id:
            with contextlib.suppress(Exception):
                art = _t._bus.artifact_add(
                    c,
                    scope_id,
                    str(camp.get("owner_session") or "coordinator"),
                    "morning_digest.md",
                    type_value="report",
                    body=digest_md,
                    meta={"campaign_id": campaign_id},
                )
                art_id = int((art or {}).get("id") or 0)
        card_posted = False
        if ctx is not None and callable(getattr(ctx, "post_card", None)):
            card_text = f"**Morning Brief — {str(camp.get('goal') or campaign_id)[:60]}**\n\n{digest_md}"
            try:
                _card_res = ctx.post_card({"text": card_text})
                if isinstance(_card_res, dict):
                    card_posted = bool(_card_res.get("ok"))
                else:
                    card_posted = bool(_card_res)
            except Exception as _card_exc:
                _t.logger.debug("ctx.post_card failed: %s", _card_exc)
                card_posted = False
        return {
            "ok": True,
            "campaign_id": campaign_id,
            "scope_id": scope_id,
            "artifact_id": art_id,
            "card_posted": card_posted,
            "digest": digest_md,
        }
    finally:
        if close_c and c is not None:
            with contextlib.suppress(Exception):
                c.close()

_REPO_MODES = ("attach", "queue", "isolated_branch")


def _scope_repo_root_from_args(args: dict[str, Any]) -> str:
    """Best-effort explicit project root for this scope open (args keys, goal text, or paths)."""
    try:
        return _t._extract_explicit_workspace_root(
            args,
            texts=(
                _t._text(args.get("goal"), "goal", limit=65536),
                _t._text(args.get("brief"), "brief", limit=65536),
                _t._text(args.get("constraints"), "constraints", limit=65536),
                _t._text(args.get("acceptance"), "acceptance", limit=65536),
            ),
            paths=_t._str_list(args.get("paths") if args.get("paths") is not None else args.get("allowed_paths")),
        )
    except Exception:
        return ""


def _scope_repo_tag_key(mode: str) -> str:
    return {"attach": "attached_root_swarm_id", "isolated_branch": "isolated_from_root_swarm_id"}.get(mode, "")


def _scope_repo_guard_strict() -> bool:
    """Is the same-repo guard blocking (``strict``) or advisory (default ``shared``)?

    Default is advisory on purpose: a second tab in the same repository must never dead-end the
    operator. It opens shared, is told exactly which live swarm owns the repo, and gets the typed
    ``attach`` / ``queue`` / ``isolated_branch`` choice. Set ``HERMES_SWARM_REPO_GUARD=strict`` (or the
    ``repo_collision_guard: strict`` config key) to refuse instead and require an explicit ``repo_mode``.
    """
    raw = ""
    with contextlib.suppress(Exception):
        raw = str(_t._runtime_cfg().get("repo_collision_guard") or "").strip().lower()
    if not raw:
        raw = str(os.environ.get("HERMES_SWARM_REPO_GUARD") or "").strip().lower()
    return raw in ("strict", "block", "enforce", "on", "1", "true")


def _scope_repo_collision_gate(
    args: dict[str, Any], session_id: str
) -> tuple[str | None, dict[str, Any]]:
    """Same-repo collision guard for a root ``hive_scope(open)``.

    Returns ``(failure_json_or_None, decision)``. A repository already held by *another live* root
    swarm never opens silently: the caller gets the typed ``attach`` / ``queue`` / ``isolated_branch``
    choice, and only an explicit ``repo_mode`` proceeds. Attach and isolated_branch deliberately do
    not take the workspace lock — they share the repo without becoming its lander.
    """
    sess = str(session_id or "").strip()
    decision: dict[str, Any] = {"repo": "", "mode": "", "holder_root": "", "acquired": False}
    mode = _t._text(args.get("repo_mode"), "repo_mode", limit=32).strip().lower()
    if mode and mode not in _REPO_MODES:
        return (
            _t._fail(
                "repo_mode must be one of: attach, queue, isolated_branch",
                error_code="invalid_param",
                choices=[str(m) for m in _REPO_MODES],
            ),
            decision,
        )
    repo = _scope_repo_root_from_args(args)
    decision["repo"] = repo
    decision["mode"] = mode
    if not repo:
        return None, decision
    probe_fn = getattr(_t._bus, "workspace_lock_probe", None)
    if not callable(probe_fn):
        return None, decision
    probe: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        probe = dict(probe_fn(repo, base_db_path=_t._db_path()) or {})
    if not (probe.get("held") and probe.get("live")):
        return None, decision
    holder = dict(probe.get("holder") or {})
    decision["holder_root"] = str(holder.get("root_swarm_id") or "")
    if sess and str(holder.get("owner_session") or "") == sess:
        return None, decision
    if mode in ("attach", "isolated_branch"):
        return None, decision
    choices = [dict(c) for c in getattr(_t._bus, "REPO_COLLISION_CHOICES", ()) or ()]
    if not choices:
        choices = [
            {"id": "attach", "label": "Share this repository with the live swarm."},
            {"id": "queue", "label": "Wait for the live swarm to close."},
            {"id": "isolated_branch", "label": "Open now on an isolated branch."},
        ]
    holder_view = {
        "root_swarm_id": str(holder.get("root_swarm_id") or ""),
        "owner_tag": str(holder.get("owner_tag") or ""),
        "age_s": int(holder.get("age_s") or 0),
        "repo_label": "",
    }
    with contextlib.suppress(Exception):
        holder_view["repo_label"] = Path(repo.rstrip("\\/")).name
    if mode == "queue":
        return (
            _t._fail(
                "this repository is already open in another session; nothing was opened",
                error_code="repo_busy",
                retryable=True,
                queued=True,
                wait_on=holder_view["root_swarm_id"],
                retry_after_s=60,
                holder=holder_view,
                choices=choices,
                next="retry hive_scope(action='open') once the live swarm closes",
            ),
            decision,
        )
    if not _scope_repo_guard_strict():
        # Advisory (default): open shared, name the holder, and hand back the typed choice. The repo
        # is never silently double-mutated *and* the operator is never dead-ended mid-sentence.
        decision["mode"] = "attach"
        decision["advisory"] = True
        decision["collision"] = {"holder": holder_view, "choices": choices}
        return None, decision
    return (
        _t._fail(
            "this repository is already being mutated by a live swarm in another session",
            error_code="repo_collision",
            collision=True,
            holder=holder_view,
            choices=choices,
            next=(
                "Re-call with repo_mode='attach' to share it, repo_mode='queue' to wait, "
                "or repo_mode='isolated_branch' to work on an isolated branch."
            ),
        ),
        decision,
    )


def _scope_record_repo(
    conn: Any,
    scope: dict[str, Any],
    *,
    session_id: str,
    decision: dict[str, Any],
) -> dict[str, Any]:
    """Tag the root scope with its repo mode and take the workspace lock when it is the lander."""
    sc_id = str(scope.get("scope_id") or "").strip()
    repo = str(decision.get("repo") or "").strip()
    mode = str(decision.get("mode") or "").strip().lower()
    out: dict[str, Any] = {}
    if not sc_id or not repo:
        return out
    try:
        key = _t._bus.workspace_repo_key(repo)
    except Exception:
        key = ""
    tag_key = _scope_repo_tag_key(mode)
    if tag_key or key:
        try:
            lp_patch: dict[str, Any] = {}
            if key:
                lp_patch["project_root"] = repo
                lp_patch["cwd"] = repo
            if mode:
                lp_patch["repo_mode"] = mode
            if tag_key and decision.get("holder_root"):
                lp_patch[tag_key] = str(decision["holder_root"])
            if lp_patch:
                patch_fn = getattr(_t._bus, "scope_patch_loop_spec", None)
                if callable(patch_fn):
                    patch_fn(conn, sc_id, lp_patch)
                else:
                    lp = _t._driver._json_loads((_t._bus.scope_get(conn, sc_id) or {}).get("loop_spec_json"), {})
                    if not isinstance(lp, dict):
                        lp = {}
                    lp.update(lp_patch)
                    _t._driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
                            (json.dumps(lp, ensure_ascii=False), sc_id),
                        ),
                    )
        except Exception as exc:
            _t.logger.warning("_scope_record_repo loop_spec patch failed for scope=%s: %s", sc_id, exc)
    collision = decision.get("collision")
    if isinstance(collision, dict):
        out["repo_collision"] = True
        out["repo_collision_advisory"] = bool(decision.get("advisory"))
        out["holder"] = collision.get("holder") or {}
        out["choices"] = collision.get("choices") or []
    if mode in ("attach", "isolated_branch"):
        return out
    acquire_fn = getattr(_t._bus, "workspace_lock_acquire", None)
    if callable(acquire_fn):
        with contextlib.suppress(Exception):
            res = dict(acquire_fn(repo, sc_id, str(session_id or "").strip(), base_db_path=_t._db_path()) or {})
            if res.get("acquired"):
                out["repo_locked"] = True
            elif res.get("collision"):
                # Lost a millisecond race with another session: record it on the scope instead of
                # silently pretending this swarm owns the repo.
                out["repo_collision"] = str((res.get("holder") or {}).get("root_swarm_id") or "")
    return out


def _scope_sync_catalog_verified(conn: Any, res_raw: Any) -> None:
    """Mirror the close gate's own verdict onto the catalog row (one meaning of ``verified``)."""
    with contextlib.suppress(Exception):
        res = json.loads(res_raw) if isinstance(res_raw, str) else dict(res_raw or {})
        if not isinstance(res, dict) or not res.get("closed"):
            return
        if "verified" not in res or res.get("verified") is None:
            return
        root_id = str(res.get("root_swarm_id") or res.get("scope_id") or "").strip()
        upsert_fn = getattr(_t._bus, "catalog_upsert", None)
        if root_id and callable(upsert_fn):
            upsert_fn(
                root_id,
                state="closed",
                verified=bool(res.get("verified")),
                base_db_path=_t._db_path(),
            )


def _cancel_scope_resumption_retries(res_raw: Any, scope_id: str) -> None:
    """Wave 29.1: a close/reopen supersedes any resumption queued for the old lifecycle."""
    with contextlib.suppress(Exception):
        parsed = res_raw
        if not isinstance(parsed, dict):
            loads = getattr(_t._driver, "_json_loads", None)
            parsed = loads(res_raw, {}) if callable(loads) else {}
        if not isinstance(parsed, dict) or parsed.get("ok") is False:
            return
        if parsed.get("closed") is False or parsed.get("reopened") is False:
            return
        cancel_fn = getattr(_t._driver, "cancel_resumption_retries", None)
        if callable(cancel_fn):
            cancel_fn(scope_id=str(parsed.get("scope_id") or scope_id or ""))


def _scope_sync_catalog_reopen(conn: Any, res_raw: Any, *, session_id: str = "") -> None:
    """A reopened swarm is live again: reopen its catalog row and re-take the repository lock."""
    with contextlib.suppress(Exception):
        res = json.loads(res_raw) if isinstance(res_raw, str) else dict(res_raw or {})
        if not isinstance(res, dict) or not res.get("ok") or str(res.get("state") or "").lower() != "open":
            return
        sc_id = str(res.get("scope_id") or "").strip()
        if not sc_id:
            return
        sc = _t._bus.scope_get(conn, sc_id) or {}
        root_id = str(sc.get("root_swarm_id") or sc_id).strip()
        mark_fn = getattr(_t._bus, "catalog_mark_open", None)
        if root_id and callable(mark_fn):
            mark_fn(root_id, base_db_path=_t._db_path())
        get_fn = getattr(_t._bus, "catalog_get", None)
        row = get_fn(root_id, base_db_path=_t._db_path()) if callable(get_fn) and root_id else None
        repo = str((row or {}).get("project_root_realpath") or "").strip()
        acquire_fn = getattr(_t._bus, "workspace_lock_acquire", None)
        if repo and root_id and callable(acquire_fn):
            acquire_fn(repo, root_id, str(session_id or "").strip(), base_db_path=_t._db_path())


def _scope_archive_gate(session_id: str) -> tuple[bool, dict[str, Any]]:
    """Owner-only fence for the cross-session history surface (never a leaf worker)."""
    sess = str(session_id or "").strip()
    gate_fn = getattr(_t._bus, "archive_owner_check", None)
    if not callable(gate_fn):
        return False, {"allowed": False, "role": "unknown", "reason": "cross-session history is unavailable in this bus build"}
    conn = None
    close_conn = False
    with contextlib.suppress(Exception):
        # Read-only identity context only: never create a partition just to answer a history call.
        open_fn = getattr(_t._bus, "archive_identity_conn", None)
        if callable(open_fn):
            conn = open_fn(sess, base_db_path=_t._db_path())
            close_conn = conn is not None
    gate: dict[str, Any] = {}
    try:
        with contextlib.suppress(Exception):
            gate = dict(
                gate_fn(sess, session_key=_current_session_key(), conn=conn, base_db_path=_t._db_path()) or {}
            )
    finally:
        if conn is not None and close_conn:
            with contextlib.suppress(Exception):
                conn.close()
    return bool(gate.get("allowed")), gate


def _scope_action_history(args: dict[str, Any], session_id: str) -> str:
    """``hive_scope(action='history')``: browse archived root swarms for this repo or all repos."""
    allowed, gate = _scope_archive_gate(session_id)
    if not allowed:
        return _t._fail(
            str(gate.get("reason") or "cross-session history is owner-only"),
            error_code="unauthorized",
            role=str(gate.get("role") or "unknown"),
        )
    hist_fn = getattr(_t._bus, "archive_history", None)
    if not callable(hist_fn):
        return _t._fail("cross-session history is unavailable in this bus build", error_code="unsupported")
    try:
        repo = _t._text(args.get("repo"), "repo", limit=16).strip().lower() or "current"
        query = _t._text(args.get("query"), "query", limit=200).strip()
        limit = _t._int(args.get("limit"), 20, low=1, high=100)
        mine = bool(_t._parse_bool(args.get("mine_only"), False))
        pinned_raw = args.get("pinned")
        pinned = _t._parse_bool(pinned_raw, None) if pinned_raw is not None else None
        project_root = _t._text(
            args.get("repo_root") or args.get("project_root") or args.get("cwd"), "repo_root", limit=4096
        ).strip()
    except (ValueError, OverflowError, TypeError) as exc:
        return _t._fail(str(exc), error_code="invalid_param")
    res: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        res = dict(
            hist_fn(
                repo=repo,
                project_root=project_root,
                query=query,
                limit=limit,
                owner_session=str(session_id or "").strip(),
                mine_only=mine,
                pinned=pinned,
                base_db_path=_t._db_path(),
            )
            or {}
        )
    if not res:
        return _t._fail("cross-session history read failed", error_code="internal_error")
    if not res.get("ok"):
        return _t._fail(str(res.get("error") or "cross-session history read failed"), error_code=str(res.get("error_code") or "rejected"))
    payload = {k: v for k, v in res.items() if k != "ok"}
    return _t._ok(action="history", role=str(gate.get("role") or "unknown"), **payload)


def _scope_action_inspect_archive(args: dict[str, Any], session_id: str) -> str:
    """``hive_scope(action='inspect_archive')``: read one archived swarm without touching it."""
    allowed, gate = _scope_archive_gate(session_id)
    if not allowed:
        return _t._fail(
            str(gate.get("reason") or "cross-session history is owner-only"),
            error_code="unauthorized",
            role=str(gate.get("role") or "unknown"),
        )
    inspect_fn = getattr(_t._bus, "archive_inspect", None)
    if not callable(inspect_fn):
        return _t._fail("archive inspection is unavailable in this bus build", error_code="unsupported")
    try:
        target = _t._text(
            args.get("target_swarm_id") or args.get("swarm_id") or args.get("scope_id"), "target_swarm_id", limit=128
        ).strip()
        if not target:
            return _t._fail("target_swarm_id is required for action='inspect_archive'", error_code="missing_param")
        limit = _t._int(args.get("limit"), 20, low=1, high=100)
    except (ValueError, OverflowError, TypeError) as exc:
        return _t._fail(str(exc), error_code="invalid_param")
    res: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        res = dict(
            inspect_fn(
                target,
                owner_session=str(session_id or "").strip(),
                limit=limit,
                base_db_path=_t._db_path(),
            )
            or {}
        )
    if not res:
        return _t._fail("archive inspection failed", error_code="internal_error", target_swarm_id=target)
    if not res.get("ok"):
        return _t._fail(
            str(res.get("error") or "archive not found"),
            error_code=str(res.get("error_code") or "not_found"),
            target_swarm_id=target,
        )
    payload = {k: v for k, v in res.items() if k != "ok"}
    return _t._ok(action="inspect_archive", role=str(gate.get("role") or "unknown"), **payload)


def _scope_profile_record(conn: Any, scope_id: str) -> dict[str, Any]:
    """The elastic decision recorded on this scope, for ``status``/``launch`` payloads."""
    record: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        row = _t._bus.scope_get(conn, scope_id) or {}
        lp = _t._driver._json_loads(row.get("loop_spec_json"), {})
        if not isinstance(lp, dict):
            return record
        name = str(lp.get("profile") or "").strip()
        if not name:
            return record
        record = {
            "profile": name,
            "source": str(lp.get("profile_source") or ""),
            "ui_surface": str(lp.get("ui_surface") or ""),
        }
        mod = _profiles_mod()
        if mod is not None:
            with contextlib.suppress(Exception):
                record["seats"] = int(mod.PROFILES[name].seats) if name in mod.PROFILES else 0
                record["display_name"] = mod.PROFILES[name].display_name if name in mod.PROFILES else ""
        if isinstance(lp.get("profile_estimate"), dict):
            record["estimate"] = lp["profile_estimate"]
    return record


def _profiles_mod() -> Any:
    """Import ``_bus.profiles`` the way every other tools submodule does (fail-safe)."""
    fn = getattr(_t, "_profiles_module", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            mod = fn()
            if mod is not None:
                return mod
    return None


def _scope_profile_from_row(conn: Any, scope_id: str) -> str:
    """The seat preset recorded on this scope (``""`` when none was recorded)."""
    with contextlib.suppress(Exception):
        row = _t._bus.scope_get(conn, scope_id) or {}
        lp = _t._driver._json_loads(row.get("loop_spec_json"), {})
        if isinstance(lp, dict):
            return str(lp.get("profile") or "").strip().upper()
    return ""


def _record_scope_profile(
    conn: Any,
    scope_id: str,
    *,
    profile: str,
    source: str,
    estimate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist the elastic decision on the scope row (``loop_spec``), returning the record."""
    mod = _profiles_mod()
    spec: dict[str, Any] = {}
    surface = ""
    if mod is not None and profile:
        with contextlib.suppress(Exception):
            spec = dict(mod.profile_spec(profile) or {})
            surface = str(((spec.get("ui") or {}) or {}).get("surface") or "")
    record: dict[str, Any] = {
        "profile": profile,
        "source": source,
        "ui_surface": surface,
        "seats": int((spec or {}).get("seats") or 0),
    }
    if isinstance(estimate, dict) and estimate:
        record["estimate"] = {
            "profile": estimate.get("profile"),
            "band": estimate.get("band"),
            "estimated_files": estimate.get("estimated_files"),
            "surfaces": list(estimate.get("surfaces") or []),
            "signals": list(estimate.get("signals") or []),
            "reason": estimate.get("reason"),
            "deterministic": bool(estimate.get("deterministic")),
        }
    if not scope_id:
        return record
    try:
        lp_patch: dict[str, Any] = {
            "profile": profile,
            "profile_source": source,
        }
        if surface:
            lp_patch["ui_surface"] = surface
        if record.get("estimate"):
            lp_patch["profile_estimate"] = record["estimate"]
        patch_fn = getattr(_t._bus, "scope_patch_loop_spec", None)
        if callable(patch_fn):
            patch_fn(conn, scope_id, lp_patch)
        else:
            row = _t._bus.scope_get(conn, scope_id) or {}
            lp = _t._driver._json_loads(row.get("loop_spec_json"), {})
            if not isinstance(lp, dict):
                lp = {}
            lp.update(lp_patch)
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
                    (json.dumps(lp, ensure_ascii=False), scope_id),
                ),
            )
    except Exception as exc:
        _t.logger.warning("_record_scope_profile loop_spec patch failed for scope=%s: %s", scope_id, exc)
    return record


def _launch_profile_choice(
    args: dict[str, Any],
    ctx: Any,
    *,
    goal: str,
    paths: list[str],
    project_root: str,
) -> dict[str, Any]:
    """Pick the seat preset for a launch: explicit arg > raw config > runtime config > auto.

    ``profile: auto`` (or an unset profile) runs the deterministic blast-radius estimate.
    The raw host config is read through ``ctx.get_config`` so an explicit ``auto`` is seen
    before the config layer coerces unknown values to the default preset.
    """
    explicit = _t._text(
        args.get("profile") if args.get("profile") is not None else args.get("profile_preset"),
        "profile",
        limit=32,
    ).strip()
    raw_cfg = ""
    get_cfg = getattr(ctx, "get_config", None) if ctx is not None else None
    # The raw host config is the only reliable signal for "unset": the runtime config has
    # already coerced an empty or ``auto`` value to the default preset by registration time.
    if callable(get_cfg):
        with contextlib.suppress(Exception):
            raw_cfg = str(get_cfg("profile", "") or "").strip()
        requested = explicit or raw_cfg
    else:
        with contextlib.suppress(Exception):
            raw_cfg = str(_t._runtime_cfg().get("profile") or "").strip()
        requested = explicit or raw_cfg
    mod = _profiles_mod()
    if mod is None:
        return {
            "profile": requested.upper() if requested.upper().startswith("P") else "P5",
            "source": "fallback",
            "estimate": None,
            "requested": requested or "auto",
            "spec": {},
        }
    if mod.is_auto_profile(requested):
        est = mod.estimate_profile(
            goal,
            constraints=_t._text(args.get("constraints"), "constraints", limit=65536).strip(),
            acceptance=_t._text(args.get("acceptance"), "acceptance", limit=65536).strip(),
            paths=paths,
            project_root=project_root,
        )
        return {
            "profile": str(est.get("profile") or mod.DEFAULT_PROFILE),
            "source": "auto",
            "estimate": est,
            "requested": "auto",
        }
    name = mod.normalise_profile(requested) or mod.DEFAULT_PROFILE
    return {
        "profile": name,
        "source": "explicit" if explicit else "config",
        "estimate": None,
        "requested": requested,
    }


def _scope_preflight_summary(conn: Any, scope_id: str, project_root: str) -> dict[str, Any]:
    """The 200 ms toolchain preflight that ``open`` already ran, summarised for the launch.

    The probe itself is capped at 200 ms and cached on the scope row (TTL), so a launch pays
    it once and every later packet renders the cached commands instead of re-probing.
    """
    out: dict[str, Any] = {
        "ran": False,
        "elapsed_ms": 0.0,
        "cap_ms": 0,
        "capped": False,
        "has_test_suite": False,
        "has_git": False,
        "runners": [],
        "commands": [],
        "notes": [],
    }
    with contextlib.suppress(Exception):
        # GP7-01: refresh manifest for the real project_root BEFORE reading cached dict.
        if project_root:
            _om_fn = getattr(_t._bus, "scope_oracle_manifest", None)
            if callable(_om_fn):
                with contextlib.suppress(Exception):
                    _om_fn(conn, scope_id, project_root=project_root)
        row = _t._bus.scope_get(conn, scope_id) or {}
        doc = _t._driver._json_loads(row.get("oracle_manifest_json"), {})
        if not isinstance(doc, dict):
            doc = {}
        raw_tc = doc.get("toolchain")
        tc: dict[str, Any] = dict(raw_tc) if isinstance(raw_tc, dict) else {}
        out["ran"] = bool(tc)
        out["elapsed_ms"] = float(tc.get("elapsed_ms") or 0.0)
        out["cap_ms"] = int(tc.get("cap_ms") or 0)
        out["capped"] = bool(tc.get("capped"))
        out["has_test_suite"] = bool(tc.get("has_test_suite"))
        out["has_git"] = bool(tc.get("has_git"))
        runners = tc.get("runners")
        if isinstance(runners, dict):
            out["runners"] = sorted(str(name) for name, entry in runners.items() if (entry or {}).get("available"))
        out["commands"] = [str(c) for c in (tc.get("commands") or []) if str(c).strip()]
        out["notes"] = [str(n) for n in (tc.get("notes") or []) if str(n).strip()]
        out["project_root"] = str(tc.get("project_root") or project_root or "")
        fn = getattr(_t._bus, "oracle_manifest_commands", None)
        if callable(fn):
            extra = list(fn(conn, scope_id, project_root=project_root) or [])
            if extra:
                out["commands"] = list(dict.fromkeys([*out["commands"], *extra]))
    return out


def _scope_ready_fanout(conn: Any, scope_id: str) -> tuple[int, int]:
    """(disjoint ready fanout, pending count) for a scope's DAG.

    Fanout counts *distinct* ready lanes (workstream / lane key / name), which is the
    "disjoint subtrees" measure plan 3.1 promotes on: six ready steps in one lane are one
    lane of work, not six.
    """
    ready_fn = getattr(_t._bus, "step_ready", None)
    rows: list[dict[str, Any]] = []
    pending = 0
    with contextlib.suppress(Exception):
        if callable(ready_fn):
            rows = [dict(r) for r in (ready_fn(conn, scope_id) or [])]
    with contextlib.suppress(Exception):
        pending = int(
            (conn.execute(
                "SELECT COUNT(*) FROM steps WHERE scope_id=? AND status='pending'", (scope_id,)
            ).fetchone() or [0])[0]
            or 0
        )
    keys: set[str] = set()
    for row in rows:
        pk = _t._driver._json_loads(row.get("work_packet_json"), {})
        ws = str((pk or {}).get("workstream") or "").strip() if isinstance(pk, dict) else ""
        keys.add(ws or str(row.get("lane_key") or row.get("name") or row.get("step_id") or ""))
    return len(keys), pending


def _scope_lanes(conn: Any, scope_id: str) -> list[dict[str, Any]]:
    """Roster lanes as the elastic retrenchment sees them (name, role, state, busy)."""
    lanes: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        for row in _t._bus.roster_list(conn, scope_id) or []:
            state = str(row.get("state") or "").strip().lower()
            lanes.append(
                {
                    "name": str(row.get("role_name") or row.get("child_session") or "").strip(),
                    "role": str(row.get("role_profile") or "").strip(),
                    "state": state,
                    "busy": state in ("active", "spawning", "waiting"),
                    "session": str(row.get("child_session") or ""),
                }
            )
    return lanes


def _workspace_probe_mod() -> Any:
    """Lazy ``_protocols.workspace_probe`` (Wave 29.3) in package or bare load mode."""
    try:
        return importlib.import_module(
            "._protocols.workspace_probe",
            package=(__package__ or "").rpartition(".")[0],
        )
    except Exception:
        pass
    try:
        root = str(Path(__file__).resolve().parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module("_protocols.workspace_probe")
    except Exception:
        return None


def _topologies_mod() -> Any:
    try:
        return importlib.import_module(
            "._protocols.topologies",
            package=(__package__ or "").rpartition(".")[0],
        )
    except Exception:
        pass
    try:
        root = str(Path(__file__).resolve().parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module("_protocols.topologies")
    except Exception:
        return None


def _spawn_runner_mod() -> Any:
    try:
        return importlib.import_module("._runner.spawn", package=(__package__ or "").rpartition(".")[0])
    except Exception:
        pass
    try:
        root = str(Path(__file__).resolve().parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module("_runner.spawn")
    except Exception:
        return None


def _norm_contract_topology(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text or text.lower() == "auto":
        return ""
    topo = _topologies_mod()
    if topo is not None:
        fn = getattr(topo, "is_topology", None)
        if callable(fn) and fn(text):
            with contextlib.suppress(Exception):
                return str(topo.normalize_topology(text, strict=False) or text)
    try:
        schemas_mod = importlib.import_module(
            "..schemas", package=(__package__ or "").rpartition(".")[0]
        )
        fn = getattr(schemas_mod, "normalize_leaf_mode", None)
        if callable(fn):
            norm = str(fn(text) or "").strip()
            if norm:
                return norm
    except Exception:
        pass
    return text.lower().replace(" ", "_")


def _topology_gate_mod() -> Any:
    """Lazy ``_runner.topology_gate`` (v0.31.0 Cut 1 admission control), fail-safe."""
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._runner.topology_gate"] if root else []) + ["_runner.topology_gate"]:
        try:
            return importlib.import_module(dotted)
        except Exception:
            pass
    for name, loaded in list(sys.modules.items()):
        if name.endswith("._runner.topology_gate") and loaded is not None:
            return loaded
    return None


_SCOPE_RESPONSE_MAX_CHARS = 8_000
_SCOPE_KEEP_KEYS = (
    "ok", "action", "scope_id", "status", "state", "closed", "verified", "closed_by",
    "integration_failed", "conflict_files", "conflicts", "unlanded", "needs_refinery",
    "applied", "apply_method", "landed_count", "skipped_writers", "blocking_steps", "blocking_step_ids",
    "error", "error_code", "reason", "hint", "rollup", "suspended", "paused_step_ids",
    "diff_stat", "check_summary", "needs_you", "next", "summary",
    "changed_files", "resumption_idle_gap_s", "frozen", "reused_existing",
    "completion_receipt", "sync_wait", "timeout_s", "elapsed_s",
    "pause_reason", "stop_reason", "stop_reasons", "stopped_steps",
    "pause_summary", "budget_summary", "telemetry", "runtime_limits",
)


def _trim_value_for_cap(val: Any, limit: int = 800) -> Any:
    if isinstance(val, str):
        return val if len(val) <= limit else val[:limit] + f"... [+{len(val) - limit} chars]"
    if isinstance(val, list):
        kept = [_trim_value_for_cap(x, 240) for x in val[:25]]
        if len(val) > 25:
            kept.append(f"... [+{len(val) - 25} more items]")
        return kept
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k, v in list(val.items())[:20]:
            if k in ("raw_output", "transcript", "work_packet", "work_packet_json", "unified_diff", "messages"):
                continue
            out[str(k)] = _trim_value_for_cap(v, 360)
        return out
    return val


def _cap_scope_response_json(raw: str, *, action: str, scope_id: str, max_chars: int = _SCOPE_RESPONSE_MAX_CHARS) -> str:
    """Bound ``hive_scope(close/resume)`` responses to ``<= max_chars`` compact JSON."""
    if not isinstance(raw, str) or len(raw) <= max_chars:
        return raw
    try:
        parsed = json.loads(raw)
    except Exception:
        return json.dumps({
            "ok": False,
            "action": action,
            "scope_id": scope_id,
            "truncated": True,
            "original_chars": len(raw),
            "summary": raw[: max(200, max_chars - 240)],
        }, ensure_ascii=False, separators=(",", ":"))
    if not isinstance(parsed, dict):
        return raw[:max_chars]
    original_chars = len(raw)
    slim: dict[str, Any] = {}
    for k in _SCOPE_KEEP_KEYS:
        if k in parsed:
            slim[k] = _trim_value_for_cap(parsed[k], 600 if k in ("summary", "diff_stat", "next", "error") else 360)
    slim.setdefault("action", action)
    slim.setdefault("scope_id", scope_id)
    slim["truncated"] = True
    slim["original_chars"] = original_chars
    _dropped_first = sorted(str(k) for k in parsed.keys() if k not in slim)
    if _dropped_first:
        slim["dropped_keys"] = _dropped_first
    compact = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= max_chars:
        return compact
    # Second pass: tighten completion_receipt / check_summary / summary aggressively.
    for drop_key in ("completion_receipt", "check_summary", "needs_you", "diff_stat"):
        if drop_key in slim and len(json.dumps(slim, ensure_ascii=False, separators=(",", ":"))) > max_chars:
            slim[drop_key] = _trim_value_for_cap(slim[drop_key], 180)
    for k in list(slim.keys()):
        if isinstance(slim[k], str) and len(slim[k]) > 400 and len(json.dumps(slim, ensure_ascii=False, separators=(",", ":"))) > max_chars:
            slim[k] = slim[k][:300] + "..."
    compact = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= max_chars:
        return compact
    minimal = {
        "ok": bool(parsed.get("ok", True)),
        "action": action,
        "scope_id": scope_id,
        "status": parsed.get("status") or parsed.get("state") or "",
        "verified": parsed.get("verified"),
        "truncated": True,
        "original_chars": original_chars,
        "next": str(parsed.get("next") or "")[:300],
    }
    _kept_min_keys = set(minimal.keys())
    for _mk in (
        "closed", "rollup", "hint", "error_code",
        "integration_failed", "conflict_files", "conflicts", "unlanded", "needs_refinery",
        "skipped_writers", "blocking_step_ids",
    ):
        if _mk in parsed:
            minimal[_mk] = _trim_value_for_cap(parsed[_mk], 240)
            _kept_min_keys.add(_mk)
    minimal["dropped_keys"] = sorted(str(k) for k in parsed.keys() if k not in _kept_min_keys)
    return json.dumps(minimal, ensure_ascii=False, separators=(",", ":"))


def _resolve_launch_contract(
    args: dict[str, Any],
    project_root: str,
    *,
    existing_loop_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge Primary's structured launch args with hard ``.swarm/project.yaml`` pins."""
    probe = _workspace_probe_mod()
    prefs: dict[str, Any] = {}
    pref_sources: list[str] = []
    if probe is not None and callable(getattr(probe, "read_project_prefs", None)):
        with contextlib.suppress(Exception):
            info = probe.read_project_prefs(project_root) or {}
            prefs = dict(info.get("prefs") or {})
            pref_sources = list(info.get("sources") or [])
    origins: list[str] = []

    explicit_nc = "needs_coordinator" in args and args.get("needs_coordinator") is not None
    if "needs_coordinator" in prefs:
        # Hard project.yaml pin overrides Primary's semantic choice.
        nc = bool(_t._parse_bool(prefs.get("needs_coordinator"), True))
        origins.extend(pref_sources or [".swarm/project.yaml"])
    elif explicit_nc:
        nc = bool(_t._parse_bool(args.get("needs_coordinator"), True))
        origins.append("cli:needs_coordinator")
    elif isinstance(existing_loop_spec, dict) and existing_loop_spec.get("needs_coordinator") is not None:
        nc = bool(existing_loop_spec.get("needs_coordinator"))
        origins.append("scope:existing")
    else:
        nc = True
        origins.append("default")

    raw_topo = ""
    if args.get("topology") not in (None, ""):
        raw_topo = str(args.get("topology") or "")
    elif args.get("orchestration_mode") not in (None, ""):
        raw_topo = str(args.get("orchestration_mode") or "")
    topo_origin = "primary" if raw_topo else ""
    # A hard project.yaml orchestration_mode/topology pin overrides Primary's semantic choice.
    pref_topo = str(prefs.get("topology") or prefs.get("orchestration_mode") or "").strip()
    if pref_topo and pref_topo.lower() != "auto":
        raw_topo = pref_topo
        topo_origin = (pref_sources[0] if pref_sources else ".swarm/project.yaml")
    topology = _norm_contract_topology(raw_topo)
    if topology:
        origins.append(topo_origin)

    pin_sources: list[str] = []
    raw_pref_pins = prefs.get("pin_sources")
    if isinstance(raw_pref_pins, str):
        raw_pref_pins = [p.strip() for p in re.split(r"[,\s]+", raw_pref_pins) if p.strip()]
    if isinstance(raw_pref_pins, (list, tuple)):
        for p in raw_pref_pins:
            rel = str(p or "").strip().replace("\\", "/").lstrip("./")
            if rel and rel not in pin_sources:
                pin_sources.append(rel)
        if raw_pref_pins:
            origins.append("pin_sources:.swarm/project.yaml")
    raw_pins_arg = args.get("pin_sources") if args.get("pin_sources") is not None else args.get("pinned_paths")
    for p in _t._str_list(raw_pins_arg):
        rel = str(p or "").strip().replace("\\", "/").lstrip("./")
        if rel and rel not in pin_sources:
            pin_sources.append(rel)
    if raw_pins_arg:
        origins.append("pin_sources:primary")

    pin_budget = 0
    if args.get("pin_budget_chars") not in (None, ""):
        pin_budget = max(0, _t._int(args.get("pin_budget_chars"), 0, low=0))
    elif prefs.get("pin_budget_chars") not in (None, ""):
        pin_budget = max(0, int(prefs.get("pin_budget_chars") or 0))
    raw_steps = args.get("steps") if isinstance(args.get("steps"), list) else []
    verify_cmd = str(args.get("verify_cmd") or args.get("evidence_cmd") or "").strip()
    goal_text = _t._text(
        args.get("goal") if args.get("goal") is not None else (args.get("brief") or args.get("objective")),
        "goal",
        limit=65536,
    ).strip()
    _explicit_dom = str(args.get("domain") or (existing_loop_spec or {}).get("domain_profile") or "auto").strip().lower()
    _infer_dom_fn = getattr(_t, "_infer_domain_profile", None)
    eff_domain = (
        _infer_dom_fn(
            goal_text,
            str(args.get("constraints") or ""),
            str(args.get("acceptance") or ""),
            _explicit_dom,
            None,
        )
        if callable(_infer_dom_fn)
        else (_explicit_dom if _explicit_dom and _explicit_dom != "auto" else "software")
    )

    # v0.31.0 Cut 1: deterministic <10ms topology admission control.
    admission_dict: dict[str, Any] = {}
    allow_spec_tester = False
    tgate = _topology_gate_mod()
    if tgate is not None:
        try:
            adm = tgate.admit_topology(
                project_root=project_root,
                args=args,
                prefs=prefs,
                steps=raw_steps,
            )
            admission_dict = adm.to_dict()
            allow_spec_tester = bool(adm.allow_spec_tester)
            origins.append(f"admission:{adm.tier}")
            if adm.tier == "tier_1":
                nc = False
                if adm.auto_plan_pair and goal_text:
                    raw_steps = tgate.auto_tier1_steps(
                        goal_text,
                        paths=_t._str_list(args.get("paths") if args.get("paths") is not None else args.get("allowed_paths")),
                        evidence_cmd=verify_cmd,
                        pinned_sources=pin_sources,
                        domain=eff_domain,
                    )
                    origins.append("admission:auto_tier1_pair")
                elif adm.collapse_to_pair and goal_text:
                    raw_steps = tgate.collapse_to_tier1_pair(
                        raw_steps,
                        goal=goal_text,
                        paths=_t._str_list(args.get("paths") if args.get("paths") is not None else args.get("allowed_paths")),
                        evidence_cmd=verify_cmd,
                        pinned_sources=pin_sources,
                        domain=eff_domain,
                    )
                    origins.append("admission:collapsed_tier1_pair")
            elif adm.tier == "tier_2":
                nc = False
                if adm.auto_plan_pair and not raw_steps:
                    origins.append("admission:tier2_missing_steps")
            elif adm.tier == "tier_3":
                nc = True
        except Exception as exc:
            _t.logger.warning("admit_topology failed for project_root=%s: %s", project_root, exc)
    return {
        "needs_coordinator": nc,
        "explicit_needs_coordinator": explicit_nc or ("needs_coordinator" in prefs),
        "topology": topology,
        "domain": eff_domain,
        "pin_sources": pin_sources,
        "pin_budget_chars": pin_budget,
        "steps": raw_steps,
        "verify_cmd": verify_cmd,
        "allow_spec_tester": allow_spec_tester,
        "admission": admission_dict,
        "workflow": str(args.get("workflow") or prefs.get("workflow") or "").strip().lower(),
        "profile_pref": str(prefs.get("profile") or "").strip(),
        "interaction_pref": str(prefs.get("interaction_mode") or "").strip(),
        "origins": list(dict.fromkeys(origins)),
        "project_pref_sources": pref_sources,
    }


_CANONICAL_LAUNCH_ROLES: frozenset[str] = frozenset(
    {
        "coordinator", "lead", "planner", "secretary", "coder", "architect", "debugger",
        "security", "perf", "devops", "refinery", "verifier", "auditor", "breaker",
        "critic", "researcher", "librarian", "briefer", "analyst", "strategist",
        "synthesizer", "designer", "documenter", "editor", "chore", "spec_test_author",
    }
)
_LAUNCH_JUDGE_ROLES: frozenset[str] = frozenset(
    {"verifier", "judge", "auditor", "critic", "breaker", "security", "warden", "reviewer", "qa"}
)
_LAUNCH_FOUNDATION_NAMES: frozenset[str] = frozenset(
    {"foundation", "contract", "spec", "setup", "scaffold", "architecture", "architect"}
)
_LAUNCH_INTEGRATION_NAMES: frozenset[str] = frozenset(
    {"wiring", "wire", "integrate", "integration", "integrator", "main", "assembly", "glue"}
)


def _normalize_launch_step_role(raw_role: str, *, domain: str = "") -> tuple[str, str]:
    """Map specialist role slugs (across software, research, writing, design, audit, and ops)
    to a canonical ``role_profile`` while preserving the original specialty for ``persona``."""
    _is_nc_fn = getattr(_t._policies, "is_non_code_domain", None)
    _def_role_fn = getattr(_t._policies, "default_role_for_domain", None)
    _generic_slugs = getattr(_t._policies, "GENERIC_ROLE_SLUGS", frozenset())
    non_code = bool(_is_nc_fn(domain)) if callable(_is_nc_fn) else False
    fallback = str(_def_role_fn(domain) or "coder") if callable(_def_role_fn) else "coder"
    cleaned = str(raw_role or "").strip() or fallback
    low = cleaned.lower()
    if non_code and low in _generic_slugs:
        return fallback, cleaned
    if low in _CANONICAL_LAUNCH_ROLES:
        return low, ""
    if low in ("qa", "judge", "reviewer", "tester"):
        return "verifier", cleaned
    if low in ("integrator", "wiring", "assembly", "merge"):
        return "coder", cleaned
    aliases = getattr(_t._policies, "ROLE_ALIASES", None) or {}
    if isinstance(aliases, dict) and low in aliases:
        mapped = str(aliases[low] or "").strip().lower()
        if mapped in _CANONICAL_LAUNCH_ROLES:
            return mapped, cleaned
    for tok in reversed(re.findall(r"[a-z0-9]+", low)):
        if tok in ("dev", "eng", "impl"):
            return "coder", cleaned
        if non_code and tok in _generic_slugs:
            continue
        if tok in _CANONICAL_LAUNCH_ROLES:
            return tok, cleaned
        if isinstance(aliases, dict) and tok in aliases:
            mapped = str(aliases[tok] or "").strip().lower()
            if mapped in _CANONICAL_LAUNCH_ROLES:
                return mapped, cleaned
    # Preserve domain neutrality on non-code scopes; software scopes keep writable coder.
    return fallback, cleaned


def _primary_steps_subtasks(
    raw_steps: list[Any],
    *,
    goal: str,
    paths: list[str],
    domain: str = "",
) -> list[dict[str, Any]]:
    """Compile Primary's structured ``steps`` into ``bus.plan_steps`` subtasks."""
    tgate = _topology_gate_mod()
    infer_fn = getattr(tgate, "infer_step_paths_from_objective", None) if tgate is not None else None
    _def_role_fn = getattr(_t._policies, "default_role_for_domain", None)
    _fallback_role = str(_def_role_fn(domain) or "coder") if callable(_def_role_fn) else "coder"
    out: list[dict[str, Any]] = []
    used_names: set[str] = set()
    name_to_idx: dict[str, int] = {}
    valid_raws: list[dict[str, Any]] = [r for r in (raw_steps or []) if isinstance(r, dict)]
    for idx, raw in enumerate(valid_raws):
        raw_role = str(raw.get("role") or raw.get("role_profile") or _fallback_role).strip() or _fallback_role
        role, inferred_persona = _normalize_launch_step_role(raw_role, domain=domain)
        base_name = str(raw.get("name") or raw.get("lane_key") or f"{raw_role}-{idx + 1}").strip() or f"step-{idx + 1}"
        name = base_name
        suffix = 2
        while name.lower() in used_names:
            name = f"{base_name}-{suffix}"
            suffix += 1
        used_names.add(name.lower())
        name_to_idx[name.lower()] = idx
        if raw.get("name"):
            name_to_idx[str(raw.get("name")).strip().lstrip("@").lower()] = idx
        objective = str(raw.get("objective") or raw.get("brief") or goal or "").strip()
        is_judge = role in _LAUNCH_JUDGE_ROLES
        with contextlib.suppress(Exception):
            is_judge = is_judge or bool(_t._driver.resolve_role_profile(role).can_judge)
        step_paths = _t._str_list(raw.get("paths") if raw.get("paths") is not None else raw.get("allowed_paths"))
        review_paths = _t._str_list(raw.get("review_paths"))
        if is_judge:
            if raw.get("read_only") is not None and not bool(_t._parse_bool(raw.get("read_only"), True)):
                raise ValueError(
                    f"role {role!r} is a verifier/judge role and must remain read-only; "
                    "explicit read_only=false is forbidden on verifier/judge steps. "
                    "Pass read_only=false ONLY on writer/researcher steps, never on verifier/judge."
                )
            if step_paths and not review_paths:
                review_paths = list(step_paths)
            step_paths = []
        else:
            if step_paths and raw.get("read_only") is None:
                _s_prof = None
                with contextlib.suppress(Exception):
                    _s_prof = _t._driver.resolve_role_profile(role)
                if _s_prof is not None and not _s_prof.can_judge:
                    _s_eff = _t._driver.resolve_effective_write_policy(_s_prof, allowed_paths=step_paths, read_only=None)
                    if not _s_eff.can_write:
                        raise ValueError(
                            f"role {_s_prof.name!r} is read-only by default; paths={step_paths!r} cannot be assigned "
                            "as writable paths without read_only=false. "
                            "Pass read_only=false ONLY on writer/researcher steps, never on verifier/judge; "
                            "use review_paths=[...], or choose a writable role."
                        )
            if not step_paths and callable(infer_fn):
                with contextlib.suppress(Exception):
                    step_paths = list(infer_fn(raw) or [])
            if not step_paths and paths:
                step_paths = list(paths)
        sub: dict[str, Any] = {
            "name": name,
            "role": role,
            "kind": "lane",
            "lane_key": name,
            "objective": objective,
        }
        if step_paths:
            sub["allowed_paths"] = step_paths
        evidence_cmd = str(raw.get("evidence_cmd") or raw.get("acceptance_cmd") or "").strip()
        if evidence_cmd:
            sub["evidence_cmd"] = evidence_cmd
        pkt: dict[str, Any] = {}
        if objective:
            pkt["objective"] = objective
        persona_val = str(raw.get("persona") or inferred_persona or "").strip()
        if persona_val:
            pkt["persona"] = persona_val
            sub["persona"] = persona_val
        if raw.get("spec_sections"):
            pkt["spec_sections"] = _t._str_list(raw.get("spec_sections"))
            sub["spec_sections"] = pkt["spec_sections"]
        if evidence_cmd:
            pkt["acceptance_cmd"] = evidence_cmd
        if raw.get("workstream"):
            pkt["workstream"] = str(raw.get("workstream"))
        sub_facts_raw = raw.get("subscribe_facts")
        if sub_facts_raw is not None:
            sub_facts_norm = list(
                dict.fromkeys(
                    s.strip().lower()
                    for s in _t._str_list(sub_facts_raw)
                    if str(s or "").strip()
                )
            )
            if sub_facts_norm:
                sub["subscribe_facts"] = sub_facts_norm
                pkt["subscribe_facts"] = sub_facts_norm
        if review_paths:
            pkt["review_paths"] = list(review_paths)
            sub["review_paths"] = list(review_paths)
        if is_judge:
            pkt["read_only"] = True
            pkt["allowed_paths"] = []
        elif raw.get("read_only") is not None:
            pkt["read_only"] = bool(_t._parse_bool(raw.get("read_only"), False))
        if pkt:
            sub["work_packet"] = pkt
        out.append(sub)

    # Resolve explicit depends_on_indices AND depends_on (by step name or index).
    any_explicit_dep = False
    for idx, raw in enumerate(valid_raws):
        deps: list[int] = []
        if isinstance(raw.get("depends_on_indices"), list):
            for d in raw.get("depends_on_indices") or []:
                if isinstance(d, int) and not isinstance(d, bool) and 0 <= d < len(out) and d != idx and d not in deps:
                    deps.append(d)
        if isinstance(raw.get("depends_on"), list):
            for d in raw.get("depends_on") or []:
                if isinstance(d, int) and not isinstance(d, bool) and 0 <= d < len(out) and d != idx and d not in deps:
                    deps.append(d)
                elif isinstance(d, str):
                    ref = d.strip().lstrip("@").lower()
                    if ref in name_to_idx and name_to_idx[ref] != idx and name_to_idx[ref] not in deps:
                        deps.append(name_to_idx[ref])
        if deps:
            out[idx]["depends_on_indices"] = deps
            any_explicit_dep = True

    # Defensive wave auto-wiring:
    # 1) Read-only judge/verifier steps lacking explicit deps wait for all preceding builders (EL-02).
    # 2) If Primary omitted ALL depends_on_indices across a multi-wave plan (foundation -> parallel
    #    specialists -> wiring/integration -> qa), infer clean wave edges so foundation lands before
    #    specialists, specialists run IN PARALLEL, wiring waits for specialists, and qa waits for all.
    builder_indices: list[int] = []
    for idx, sub in enumerate(out):
        r = str(sub.get("role") or "coder").strip().lower()
        is_j = r in _LAUNCH_JUDGE_ROLES
        with contextlib.suppress(Exception):
            is_j = is_j or bool(_t._driver.resolve_role_profile(r).can_judge)
        if not is_j:
            builder_indices.append(idx)
    if not any_explicit_dep and len(builder_indices) >= 3:
        first_b = builder_indices[0]
        first_name = str(out[first_b].get("name") or "").strip().lower()
        first_role = str(out[first_b].get("role") or "").strip().lower()
        first_obj_low = str(out[first_b].get("objective") or "").lower()
        is_foundation = (
            first_role == "architect"
            or first_name in _LAUNCH_FOUNDATION_NAMES
            or "contract.md" in first_obj_low
            or "shared foundation" in first_obj_low
        )
        middle_builders: list[int] = []
        integrator_indices: list[int] = []
        for idx in builder_indices[1:]:
            nm_l = str(out[idx].get("name") or "").strip().lower()
            raw_role_l = str(valid_raws[idx].get("role") or "").strip().lower()
            if nm_l in _LAUNCH_INTEGRATION_NAMES or raw_role_l in _LAUNCH_INTEGRATION_NAMES:
                integrator_indices.append(idx)
            else:
                middle_builders.append(idx)
        if is_foundation:
            for idx in middle_builders:
                out[idx]["depends_on_indices"] = [first_b]
        for idx in integrator_indices:
            upstream = [b for b in builder_indices if b < idx and b not in integrator_indices]
            if upstream:
                out[idx]["depends_on_indices"] = upstream
    for idx, sub in enumerate(out):
        r = str(sub.get("role") or "coder").strip().lower()
        is_j = r in _LAUNCH_JUDGE_ROLES
        with contextlib.suppress(Exception):
            is_j = is_j or bool(_t._driver.resolve_role_profile(r).can_judge)
        if is_j and not sub.get("depends_on_indices"):
            upstream = [b for b in builder_indices if b < idx]
            if upstream:
                sub["depends_on_indices"] = upstream
    return out


def _scope_action_launch(
    tctx: Any,
    *,
    session_id: str = "",
    repo_decision: dict[str, Any] | None = None,
    **kwargs: Any,
) -> str:
    """``hive_scope(action='launch')`` — the fused fast launch (v26.0 Wave 3.1).

    One tool call: open the scope, run the 200 ms preflight (already inside ``open``), size
    the team (``profile: auto`` when unset), plan the initial DAG from the preset, and
    dispatch turn 1 of the coordinator (or the flat pocket builder lane).

    Wave 29.3 structured contract: ``needs_coordinator`` (False = lean direct step graph,
    Python baton drives it with zero coordinator turns; True = spawn ``@coordinator``),
    ``topology`` (one of the 12 canonical topologies), ``pin_sources`` (verbatim files
    mounted in Radix Stratum 1) and ``steps`` (Primary's explicit DAG when False).
    """
    args, conn = tctx.args, tctx.conn
    ctx = kwargs.get("ctx") or _t.get_ctx()
    if conn is None:
        return _t._fail("bus unavailable for this session", error_code="no_store")
    interactive_async = _is_interactive_async_session(ctx)
    default_wait = not interactive_async
    wait_flag, timeout_s, _detach_flag = _parse_sync_wait_args(args, default_wait=default_wait)
    goal = _t._text(
        args.get("goal") if args.get("goal") is not None else (args.get("brief") or args.get("objective")),
        "goal",
        limit=65536,
    ).strip()
    if not goal:
        return _t._fail("goal is required for action='launch'", error_code="missing_param")
    paths = _t._str_list(args.get("paths") if args.get("paths") is not None else args.get("allowed_paths"))
    project_root = _scope_repo_root_from_args(args) or _t.resolve_agent_cwd(ctx)
    auto_team = _t._parse_bool(args.get("auto_team"), True)

    # Iter 1D: validate explicit workflow / lean-direct steps BEFORE opening a scope so a
    # bad launch call never leaks an empty open scope or wastes a 200ms preflight probe.
    _pre_wf = _t._text(args.get("workflow"), "workflow", limit=64).strip()
    if _pre_wf:
        _known_wf = _tool_workflow_names(project_root)
        _wf_low = _pre_wf.lower()
        _wf_stem = _pre_wf[:-5] if _wf_low.endswith(".yaml") else (_pre_wf[:-4] if _wf_low.endswith(".yml") else _pre_wf)
        _wf_dir = (Path(project_root) / ".swarm" / "workflows") if project_root else None
        _wf_exists = (
            _pre_wf in _known_wf
            or _wf_stem in _known_wf
            or (
                _wf_dir is not None
                and ".." not in Path(_pre_wf).parts
                and any(
                    (_wf_dir / cand).is_file()
                    for cand in (_pre_wf, f"{_wf_stem}.yaml", f"{_wf_stem}.yml")
                )
            )
        )
        if not _wf_exists:
            return _t._fail(
                f"unknown workflow {_pre_wf!r}",
                error_code="unknown_workflow",
                known_workflows=_known_wf,
                next=(
                    "Call hive_scope(action='launch', goal=..., workflow='"
                    + (_known_wf[0] if _known_wf else "tdd")
                    + "') with one of: "
                    + ", ".join(_known_wf)
                ),
            )
    _pre_needs_coord_raw = args.get("needs_coordinator")
    _pre_steps_raw = args.get("steps")
    if "steps" in args and _pre_steps_raw is not None:
        if _exceeds_max_depth(_pre_steps_raw, max_depth=32):
            return _t._fail(
                "steps nesting depth exceeds maximum (32)",
                error_code="invalid_param",
                next="Pass a flat list of step objects: [{role, objective, paths, ...}].",
            )
        _step_err = _validate_launch_steps(_pre_steps_raw)
        if _step_err:
            return _t._fail(
                _step_err,
                error_code="invalid_param",
                next="Pass steps=[{role, persona, objective, paths, spec_sections, depends_on_indices, evidence_cmd}].",
            )
    _pre_needs_coord_direct = (
        not _pre_wf
        and auto_team
        and _pre_needs_coord_raw is not None
        and not bool(_t._parse_bool(_pre_needs_coord_raw, True))
    )
    _pre_has_steps_list = isinstance(_pre_steps_raw, list) and len(_pre_steps_raw) > 0
    if _pre_needs_coord_direct or _pre_has_steps_list:
        _pre_domain = str(args.get("domain") or args.get("domain_pack") or "").strip()
        try:
            _pre_subtasks = _primary_steps_subtasks(
                _pre_steps_raw if isinstance(_pre_steps_raw, list) else [],
                goal=goal,
                paths=paths,
                domain=_pre_domain,
            )
        except ValueError as exc:
            return _t._fail(
                str(exc),
                error_code="readonly_role_write_paths_forbidden",
                next="Pass read_only=false ONLY on writer/researcher steps, never on verifier/judge; or use review_paths=[...] / choose a writable role.",
            )
        if _pre_needs_coord_direct and not _pre_subtasks:
            return _t._fail(
                "steps are required when needs_coordinator=False",
                error_code="missing_steps",
                next="Pass steps=[{role, persona, objective, paths, spec_sections, depends_on_indices, evidence_cmd}] or set needs_coordinator=True.",
            )

    # 1. Open exactly as hive_scope(open) does: opt-in gate, repo guard, oracle preflight.
    scope = _open_scope_impl(
        conn,
        args,
        session_id=session_id,
        ctx=ctx,
        auto_reuse_existing=not bool(_t._parse_bool(args.get("force_new"), False)),
    )
    scope_id = str((scope or {}).get("scope_id") or "").strip()
    if not scope_id:
        return _t._fail("launch could not open a scope", error_code="internal_error")
    stored_root = _t._scope_project_root(conn, scope_id)
    if stored_root:
        project_root = stored_root
    repo_info = _scope_record_repo(conn, scope, session_id=session_id, decision=dict(repo_decision or {}))
    reused = bool((scope or {}).get("reused_existing"))
    steps_before = int(
        (conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id=?", (scope_id,)).fetchone() or [0])[0] or 0
    )

    # Wave 29.3 structured launch contract (Primary semantic choice + hard project.yaml pins).
    _clear_scope_user_stopped(scope_id)
    existing_lp = _t._driver._json_loads((scope or {}).get("loop_spec_json"), {})
    contract = _resolve_launch_contract(args, project_root, existing_loop_spec=existing_lp if isinstance(existing_lp, dict) else {})
    needs_coordinator = bool(contract.get("needs_coordinator"))
    topology_contract = str(contract.get("topology") or "")
    pin_sources = list(contract.get("pin_sources") or [])
    pin_budget_chars = int(contract.get("pin_budget_chars") or 0)
    # Persist the contract on the scope row atomically before any packet compiles.
    lp_patch: dict[str, Any] = {
        "needs_coordinator": needs_coordinator,
        "launch_mode": "primary_direct" if not needs_coordinator else "coordinator",
        "pin_budget_chars": pin_budget_chars,
        "primary_parked_async": not bool(wait_flag),
        "allow_spec_tester": bool(contract.get("allow_spec_tester")),
    }
    if isinstance(existing_lp, dict) and existing_lp.get("user_stopped"):
        lp_patch["user_stopped"] = False
        lp_patch["suspended"] = False
    if topology_contract:
        for _tk in ("topology", "selected_topology", "orchestration_mode", "topology_requested"):
            lp_patch[_tk] = topology_contract
    if pin_sources:
        lp_patch["pin_sources"] = pin_sources
    # Wave 3A: apply @kaizen rsi_hints as soft defaults at launch (never overrides explicit args).
    with contextlib.suppress(Exception):
        try:
            from .._policies.config import runtime_config_doc as _rsi_cfg_doc
            from .._stewards.kaizen import load_kaizen_hints_for_launch as _load_kaizen_hints
        except ImportError:
            from _policies.config import runtime_config_doc as _rsi_cfg_doc  # type: ignore
            from _stewards.kaizen import load_kaizen_hints_for_launch as _load_kaizen_hints  # type: ignore
        _rt_cfg = _t._runtime_cfg() or {}
        _rsi_mode_cfg = _rt_cfg.get("rsi_mode", None)
        if _rsi_mode_cfg is None:
            _get_rsi_cfg = getattr(ctx, "get_config", None) if ctx is not None else None
            if callable(_get_rsi_cfg):
                _rsi_mode_cfg = _get_rsi_cfg("rsi_mode", None)
        _kaizen_hints = _load_kaizen_hints(
            project_root,
            config=_rt_cfg or _rsi_cfg_doc(),
            rsi_mode=_rsi_mode_cfg,
            explicit_overrides={
                "coupling": args.get("coupling"),
                "mode": args.get("mode") or args.get("execution_mode"),
                "routes": args.get("routes"),
            },
        )
        if _kaizen_hints:
            lp_patch["kaizen_hints"] = _kaizen_hints
            for _hk, _hv in _kaizen_hints.items():
                lp_patch.setdefault(_hk, _hv)
    if isinstance(contract.get("admission"), dict) and contract["admission"]:
        lp_patch["admission"] = dict(contract["admission"])
    for _opt_flag in ("operator_opt_in", "allow_coordinator", "coordinator_opt_in"):
        if _t._parse_bool(args.get(_opt_flag), False):
            lp_patch[_opt_flag] = True
    initial_plan_specs: list[dict[str, Any]] = []
    if needs_coordinator and contract.get("steps"):
        _ip_domain = str(contract.get("domain") or "")
        try:
            initial_plan_specs = _primary_steps_subtasks(
                list(contract.get("steps") or []),
                goal=goal,
                paths=paths,
                domain=_ip_domain,
            )
        except ValueError as exc:
            return _t._fail(
                str(exc),
                error_code="readonly_role_write_paths_forbidden",
                scope_id=scope_id,
                next="Pass read_only=false ONLY on writer/researcher steps, never on verifier/judge; or use review_paths=[...] / choose a writable role.",
            )
        if initial_plan_specs:
            lp_patch["initial_plan"] = initial_plan_specs
    lp_patch["launch_contract"] = {
        "needs_coordinator": needs_coordinator,
        "topology": topology_contract,
        "pin_sources": pin_sources,
        "pin_budget_chars": pin_budget_chars,
        "allow_spec_tester": bool(contract.get("allow_spec_tester")),
        "origins": list(contract.get("origins") or []),
        "steps": len(contract.get("steps") or []),
        **({"initial_plan_steps": len(initial_plan_specs)} if initial_plan_specs else {}),
    }
    # 2. Size the team. For a Primary Lean Direct Graph (needs_coordinator=False) do NOT run
    #    Python estimate_profile guessing; size the pocket honestly from the admitted disjoint
    #    builders so multi-file DAGs are never silently clamped to P3 (3 seats / 2 specialists).
    pocket_max_specialists = 0
    if not needs_coordinator:
        explicit_prof = _t._text(args.get("profile"), "profile", limit=32).strip() or str(contract.get("profile_pref") or "").strip()
        if explicit_prof and explicit_prof.lower() != "auto":
            prof_name = explicit_prof.upper() if explicit_prof.upper().startswith("P") else explicit_prof
            prof_source = "explicit"
            prof_requested = explicit_prof
        else:
            _judge_roles = set(getattr(_t._policies, "JUDGE_ROLE_NAMES", _LAUNCH_JUDGE_ROLES))
            _mgr_roles = {"coordinator", "lead", "orchestrator", "manager", "planner"}
            _c_steps = contract.get("steps") or []
            _builder_steps = sum(
                1
                for s in _c_steps
                if isinstance(s, dict)
                and str(s.get("role") or s.get("role_profile") or "coder").strip().lower() not in (_judge_roles | _mgr_roles)
            )
            _d_roots = ((contract.get("admission") or {}).get("disjoint_roots") or ()) if isinstance(contract.get("admission"), dict) else ()
            _max_builders = max(_builder_steps, len(_d_roots))
            if _max_builders <= 2:
                prof_name = "P3"
                pocket_max_specialists = 2
            else:
                # Choose smallest preset whose seat count holds Primary + all disjoint builders (+1 headroom when exact).
                _target_seats = _max_builders + 1
                _chosen = ""
                _pm = _profiles_mod()
                if _pm is not None:
                    with contextlib.suppress(Exception):
                        _cands = []
                        for _pn in getattr(_pm, "PROFILE_NAMES", ()):
                            _ps = _pm.profile_spec(_pn) or {}
                            _sc = int(_ps.get("seats") or 0)
                            if _sc >= _target_seats:
                                _cands.append((_sc, str(_pn)))
                        if _cands:
                            _cands.sort(key=lambda item: item[0])
                            _chosen = _cands[0][1]
                if not _chosen:
                    _chosen = "P5" if _target_seats <= 5 else ("P7" if _target_seats <= 7 else "P9")
                prof_name = _chosen
                pocket_max_specialists = _max_builders
            prof_source = "auto" if explicit_prof.lower() == "auto" else "primary_direct"
            prof_requested = explicit_prof or "primary_direct"
        choice = {
            "profile": prof_name,
            "source": prof_source,
            "estimate": None,
            "requested": prof_requested,
        }
    else:
        choice = _launch_profile_choice(args, ctx, goal=goal, paths=paths, project_root=project_root)
    if pocket_max_specialists > 0:
        lp_patch["pocket_max_specialists"] = pocket_max_specialists
    try:
        patch_fn = getattr(_t._bus, "scope_patch_loop_spec", None)
        if callable(patch_fn):
            patch_fn(conn, scope_id, lp_patch)
        else:
            _t.logger.warning("scope_patch_loop_spec unavailable for scope=%s", scope_id)
    except Exception as exc:
        _t.logger.warning("launch contract loop_spec patch failed for scope=%s: %s", scope_id, exc)
    profile_record = _record_scope_profile(
        conn,
        scope_id,
        profile=str(choice.get("profile") or ""),
        source=str(choice.get("source") or "auto"),
        estimate=choice.get("estimate"),
    )

    # 3. Preflight summary (the probe itself ran inside open and is cached on the scope row).
    preflight = _scope_preflight_summary(conn, scope_id, project_root)

    mod = _profiles_mod()
    team: dict[str, Any] = {}
    plan: dict[str, Any] = {"planned": False, "created_step_ids": []}
    workflow_name = _t._text(args.get("workflow"), "workflow", limit=512).strip()
    if not workflow_name:
        # TOPO-10: a workflow recorded at `open`/`reopen` is the scope's declared DAG shape. An
        # explicit launch argument wins, otherwise plan from what the scope already declares — the
        # two entry points must not disagree about the template.
        _lp_launch = _t._driver._json_loads((_t._bus.scope_get(conn, scope_id) or {}).get("loop_spec_json"), {})
        if isinstance(_lp_launch, dict):
            workflow_name = str(_lp_launch.get("workflow") or "").strip().lower()
    if not workflow_name and contract.get("workflow"):
        workflow_name = str(contract.get("workflow") or "").strip().lower()
    workflow_record: dict[str, Any] = {}
    if workflow_name:
        # TOPO-10: an explicit workflow replaces the preset's generic lane fan-out — the
        # template is the DAG, the profile only sizes the seats.
        wf_plan = _workflow_launch_plan(
            conn,
            scope_id,
            workflow_name,
            goal=goal,
            paths=paths,
            project_root=project_root,
            session_id=session_id,
            steps_before=steps_before,
        )
        if not wf_plan.get("ok"):
            known = _tool_workflow_names(project_root)
            return _t._fail(
                str(wf_plan.get("error") or "workflow could not be planned"),
                error_code="unknown_workflow",
                scope_id=scope_id,
                known_workflows=known,
                next=(
                    "Call hive_scope(action='launch', goal=..., workflow='"
                    + (known[0] if known else "tdd")
                    + "') with one of: "
                    + ", ".join(known)
                    + ", or drop .swarm/workflows/<name>.yaml in the repo and retry."
                ),
            )
        team = dict(wf_plan.get("team") or {})
        plan = dict(wf_plan.get("plan") or plan)
        workflow_record = dict(wf_plan.get("workflow") or {})
    elif not needs_coordinator and not workflow_name:
        # Wave 29.3 Lean Direct Graph: Primary supplied the DAG steps; no @coordinator, no
        # Python profile guessing. The Python baton advances every downstream step.
        raw_steps = list(contract.get("steps") or [])
        team = {
            "profile": choice.get("profile"),
            "topology": topology_contract or "sequential",
            "seats": len(raw_steps),
            "lanes": [],
            "judges": [],
            "first_turn": {},
        }
        if auto_team and steps_before == 0:
            _launch_domain = str(contract.get("domain") or "")
            _def_role_fn = getattr(_t._policies, "default_role_for_domain", None)
            _default_step_role = str(_def_role_fn(_launch_domain) or "coder") if callable(_def_role_fn) else "coder"
            subtasks = _primary_steps_subtasks(raw_steps, goal=goal, paths=paths, domain=_launch_domain)
            if not subtasks:
                return _t._fail(
                    "steps are required when needs_coordinator=False",
                    error_code="missing_steps",
                    scope_id=scope_id,
                    next="Pass steps=[{role, persona, objective, paths, spec_sections, depends_on_indices, evidence_cmd}] or set needs_coordinator=True.",
                )
            plan_fn = getattr(_t._bus, "plan_steps", None)
            if callable(plan_fn):
                try:
                    res = plan_fn(
                        conn,
                        scope_id,
                        subtasks,
                        actor_session=str(session_id or ""),
                        default_role=_default_step_role,
                        kind="lane",
                        wave_num=1,
                    )
                    plan = {
                        "planned": bool(res.get("ok")),
                        "created_step_ids": list(res.get("created_step_ids") or []),
                        "error": str(res.get("error") or "") if not res.get("ok") else "",
                    }
                except Exception as exc:
                    _t.logger.warning("plan_steps failed for scope=%s (primary_direct): %s", scope_id, exc)
                    plan = {"planned": False, "created_step_ids": [], "error": str(exc)}
            if not plan.get("planned"):
                return _t._fail(
                    f"steps could not be planned: {plan.get('error') or 'plan_steps refused'}",
                    error_code="plan_failed",
                    scope_id=scope_id,
                )
            created_ids = list(plan.get("created_step_ids") or [])
            if created_ids and any(s.get("subscribe_facts") for s in subtasks):
                with contextlib.suppress(Exception):
                    cols_s = {str(r[1]) for r in conn.execute("PRAGMA table_info(steps)").fetchall()}
                    if "subscribe_facts_json" in cols_s:
                        for idx_c, sid_created in enumerate(created_ids):
                            if idx_c < len(subtasks) and subtasks[idx_c].get("subscribe_facts"):
                                sf_json = json.dumps(list(subtasks[idx_c]["subscribe_facts"]), ensure_ascii=False)
                                _t._driver._db_write(
                                    conn,
                                    lambda _sid=int(sid_created), _sf=sf_json: conn.execute(
                                        "UPDATE steps SET subscribe_facts_json = ? WHERE scope_id = ? AND step_id = ?",
                                        (_sf, scope_id, _sid),
                                    ),
                                )
            lanes: list[dict[str, Any]] = []
            judges: list[dict[str, Any]] = []
            for sid_created in created_ids:
                row = _t._bus.step_get(conn, scope_id, int(sid_created)) or {}
                role_name = str(row.get("role_profile") or "coder")
                row_name = str(row.get("lane_key") or row.get("name") or f"step-{sid_created}")
                is_judge = False
                with contextlib.suppress(Exception):
                    is_judge = bool(_t._driver.resolve_role_profile(role_name).can_judge)
                (judges if is_judge else lanes).append({"name": row_name, "role": role_name})
            team["lanes"] = lanes
            team["judges"] = judges
            if lanes:
                team["first_turn"] = {"name": lanes[0]["name"], "role": lanes[0]["role"]}
    elif mod is not None:
        with contextlib.suppress(Exception):
            team = dict(mod.auto_team_plan(str(choice.get("profile") or mod.DEFAULT_PROFILE)) or {})
    if auto_team and team and steps_before == 0 and not workflow_name and needs_coordinator:
        # v0.33.1 (9-C): do NOT pre-create auto_placeholder coder-1/coder-2/verifier-1 steps
        # when @coordinator owns DAG planning — prevents zombie skipped/stopped placeholder rows
        # in PausedScopeCard and Tasks progress counts.
        # v0.36.1 (Bug #3): preserve Primary's non-empty steps as loop_spec.initial_plan.
        plan = {
            "planned": False,
            "created_step_ids": [],
            "auto_placeholders": False,
            "deferred_to_coordinator": True,
            **({"initial_plan_steps": len(initial_plan_specs)} if initial_plan_specs else {}),
            "error": "",
        }

    # 4. Dispatch turn 1 in the same call. A re-launch of a scope with planned lanes but no
    #    live lane at all retries the turn instead of dead-ending on "already running".
    live_lanes = [lane for lane in _scope_lanes(conn, scope_id) if lane.get("state") != "retired"]
    dispatch: dict[str, Any] = {"attempted": False, "ok": False, "mode": "none"}
    first = dict((team or {}).get("first_turn") or {})
    explicit_contract_nc = bool(contract.get("explicit_needs_coordinator"))
    if explicit_contract_nc and needs_coordinator and not workflow_name:
        # Primary explicitly asked for managed coordination: always spawn @coordinator.
        first = {"name": "coordinator", "role": "coordinator"}
    if auto_team and not needs_coordinator and not workflow_name:
        # Primary Lean Direct Graph: dispatch every ready root step in Python (no coordinator).
        ready_rows: list[dict[str, Any]] = []
        rows_st = conn.execute(
            "SELECT * FROM steps WHERE scope_id=? AND status='pending' AND (child_session IS NULL OR child_session='') ORDER BY step_id ASC",
            (scope_id,),
        ).fetchall()
        all_status = {
            int(r["step_id"]): str(r["status"] or "").lower()
            for r in conn.execute("SELECT step_id, status FROM steps WHERE scope_id=?", (scope_id,)).fetchall()
        }
        for r in rows_st:
            row = dict(r)
            deps = _t._driver._json_loads(row.get("depends_on_json"), [])
            dep_ids: list[int] = []
            if isinstance(deps, list):
                dep_ids = [int(d) for d in deps if str(d).isdigit()]
            elif isinstance(deps, dict):
                raw_all = deps.get("all") or deps.get("deps") or []
                if isinstance(raw_all, list):
                    dep_ids = [int(d) for d in raw_all if str(d).isdigit()]
            if dep_ids and not all(all_status.get(d) in ("done", "skipped") for d in dep_ids):
                continue
            ready_rows.append(row)
        if ready_rows and (steps_before == 0 or not live_lanes):
            dispatch["attempted"] = True
            spawn_mod = _spawn_runner_mod()
            spawn_fn2 = getattr(spawn_mod, "spawn_step", None) if spawn_mod is not None else None
            spawned: list[dict[str, Any]] = []
            first_res: dict[str, Any] = {}
            adm_info = contract.get("admission") if isinstance(contract.get("admission"), dict) else {}
            if "max_workers" in adm_info and adm_info.get("max_workers") is not None:
                try:
                    raw_max_w = int(adm_info.get("max_workers"))
                except (TypeError, ValueError):
                    raw_max_w = 8
                launch_rows = ready_rows if raw_max_w <= 0 else ready_rows[:raw_max_w]
            else:
                launch_rows = ready_rows[:8]
            if callable(spawn_fn2):
                for row in launch_rows:
                    step_i = int(row["step_id"])
                    try:
                        res_sp = spawn_fn2(ctx, conn, scope_id, step_i)
                    except Exception as exc:  # noqa: BLE001
                        res_sp = {"ok": False, "error": str(exc)}
                    if isinstance(res_sp, dict) and res_sp.get("ok") is not False:
                        spawned.append({"step_id": step_i, "spawn": res_sp})
                        if not first_res:
                            first_res = {"row": row, "res": res_sp}
                    elif not first_res:
                        first_res = {"row": row, "res": res_sp if isinstance(res_sp, dict) else {"ok": False}}
            if spawned and first_res:
                row0 = first_res["row"]
                dispatch.update(
                    {
                        "ok": bool(first_res["res"].get("launched", True)),
                        "launched": bool(first_res["res"].get("launched", True)),
                        "mode": "direct_spawn",
                        "role": str(row0.get("role_profile") or "coder"),
                        "name": str(row0.get("lane_key") or row0.get("name") or "step"),
                        "step_id": int(row0.get("step_id") or 0),
                        "dispatched_step_ids": [int(s["step_id"]) for s in spawned],
                    }
                )
            else:
                err_res = first_res.get("res") if isinstance(first_res, dict) else {}
                dispatch.update(
                    {
                        "ok": False,
                        "launched": False,
                        "mode": "direct_spawn",
                        "blocked_by": str((err_res or {}).get("error_code") or "spawn_unavailable"),
                        "error": str((err_res or {}).get("error") or "spawn unavailable")[:400],
                        "next": "The DAG steps are planned; retry the launch or spawn the ready step directly.",
                    }
                )
        elif steps_before:
            dispatch.update({
                "mode": "already_running",
                "reason": "this scope already has planned steps and a live lane",
            })
    elif auto_team and first and (steps_before == 0 or not live_lanes):
        dispatch["attempted"] = True
        dispatch["role"] = str(first.get("role") or "coder")
        dispatch["name"] = str(first.get("name") or "coordinator")
        coord_brief = goal
        if needs_coordinator and initial_plan_specs:
            _ip_lines = [
                "Initial plan from Primary (initial_plan):",
                "Preserve concrete constraints from initial_plan (endpoints, entities, port/env vars, output folder) unless you escalate a trade-off or blocker.",
            ]
            for _idx_ip, _sp in enumerate(initial_plan_specs[:24]):
                _nm_ip = str(_sp.get("name") or _sp.get("lane_key") or f"step-{_idx_ip + 1}")
                _rl_ip = str(_sp.get("role") or "coder")
                _ob_ip = " ".join(str(_sp.get("objective") or "").split())[:400]
                _pt_ip = _sp.get("allowed_paths") or _sp.get("paths") or []
                _dp_ip = _sp.get("depends_on_indices") or _sp.get("depends_on") or []
                _ev_ip = str(_sp.get("evidence_cmd") or "").strip()[:160]
                _seg = [f"- [{_idx_ip}] @{_nm_ip} ({_rl_ip})"]
                if _pt_ip:
                    _seg.append("paths=" + ",".join(str(p) for p in _pt_ip[:8]))
                if _dp_ip:
                    _seg.append("deps=" + ",".join(str(d) for d in _dp_ip[:8]))
                if _ev_ip:
                    _seg.append(f"check={_ev_ip}")
                if _ob_ip:
                    _seg.append(f"— {_ob_ip}")
                _ip_lines.append(" ".join(_seg))
            coord_brief = f"{goal}\n\n" + "\n".join(_ip_lines)
        spawn_args: dict[str, Any] = {
            "name": dispatch["name"],
            "role": dispatch["role"],
            "brief": coord_brief,
            "objective": goal,
            "paths": list(paths) if paths else None,
        }
        if args.get("acceptance"):
            spawn_args["acceptance"] = _t._text(args.get("acceptance"), "acceptance", limit=65536).strip()
        spawn_fn = getattr(_t, "hive_spawn", None)
        raw = ""
        if callable(spawn_fn):
            with contextlib.suppress(Exception):
                raw = spawn_fn(dict(spawn_args), session_id=session_id, ctx=ctx)
        parsed: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            parsed = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        if parsed.get("ok"):
            dispatch.update(
                {
                    "ok": True,
                    "launched": bool(parsed.get("launched")),
                    "mode": "spawn",
                    "step_id": int(parsed.get("step_id") or 0),
                }
            )
        else:
            err = str(parsed.get("error") or "spawn unavailable")
            code = str(parsed.get("error_code") or "")
            dispatch.update(
                {
                    "ok": False,
                    "launched": False,
                    "mode": "planned_lane",
                    "blocked_by": code or "spawn_unavailable",
                    "error": err[:400],
                    "next": (
                        "The lane step is planned and ready; this host refuses a root specialist before a "
                        "@coordinator exists. Spawn @coordinator once (hive_spawn(role='coordinator')) or "
                        "run the launch with profile='P5'."
                        if code == "coordinator_required"
                        else "The lane step is planned; retry the dispatch with hive_spawn once the host accepts it."
                    ),
                }
            )
    elif steps_before:
        dispatch.update({
            "mode": "already_running",
            "reason": "this scope already has planned steps and a live lane",
        })

    with contextlib.suppress(Exception):
        _t._bus._publish_scope_event(
            conn,
            "scope.launch",
            root_swarm_id=str((scope or {}).get("root_swarm_id") or scope_id),
            scope_id=scope_id,
            session_id=str(session_id or ""),
            payload={
                "profile": profile_record.get("profile"),
                "source": profile_record.get("source"),
                "planned": plan.get("created_step_ids"),
                "dispatched": dispatch.get("ok"),
            },
        )
    with contextlib.suppress(Exception):
        _t._driver.signal_board_event()
    va = _t._driver._json_loads((scope or {}).get("vision_anchor_json"), {})
    lp = _t._driver._json_loads((scope or {}).get("loop_spec_json"), {})
    iv_launch = _scope_interaction_settings(scope, args=args)
    if wait_flag and dispatch.get("ok"):
        next_txt = "Team is running in-tool; wait for the settled/blocked payload."
    elif wait_flag:
        next_txt = "Launch did not start a live lane (wait=true had nothing to block on); inspect dispatch and act on dispatch.next."
    elif dispatch.get("ok"):
        next_txt = _ASYNC_TURN_PARK_NEXT
    elif plan.get("planned"):
        next_txt = "The DAG is planned and the profile is recorded; act on dispatch.next to start the first turn."
    else:
        next_txt = "Launch did not start a live lane; inspect dispatch and act on dispatch.next."
    _deferred_to_coord = bool(plan.get("deferred_to_coordinator"))
    _raw_goal_echo = str((va or {}).get("goal") or goal)
    _goal_echo = _raw_goal_echo if len(_raw_goal_echo) <= 240 else (_raw_goal_echo[:237] + "...")
    launch_payload: dict[str, Any] = {
        "action": "launch",
        "scope_id": scope_id,
        **({"status": "launched", "mode": "async"} if not wait_flag else {}),
        "state": (scope or {}).get("state") or "open",
        "goal": _goal_echo,
        **({"goal_chars": len(_raw_goal_echo)} if len(_raw_goal_echo) > 240 else {}),
        "domain": (scope or {}).get("domain_profile") or (lp or {}).get("domain_profile") or "auto",
        "profile": profile_record,
        "requested_profile": choice.get("requested"),
        "estimate": choice.get("estimate"),
        "preflight": preflight,
        "interaction_mode": iv_launch.get("interaction_mode", "pyramid"),
        "proactive_suggestions": iv_launch.get("proactive_suggestions", "off"),
        "team": {
            "profile": (team or {}).get("profile"),
            "topology": (team or {}).get("topology"),
            "seats": (team or {}).get("seats"),
            "lanes": [] if _deferred_to_coord else [lane.get("name") for lane in (team or {}).get("lanes") or []],
            "judges": [] if _deferred_to_coord else [judge.get("name") for judge in (team or {}).get("judges") or []],
            **({"planned_by": "coordinator"} if _deferred_to_coord else {}),
        },
        "plan": plan,
        "dispatch": dispatch,
        "auto_team": bool(auto_team),
        "needs_coordinator": needs_coordinator,
        "topology": topology_contract or (team or {}).get("topology") or "",
        "pin_sources": pin_sources,
        "pin_budget_chars": pin_budget_chars,
        "launch_contract": {
            "needs_coordinator": needs_coordinator,
            "topology": topology_contract or (team or {}).get("topology") or "",
            "pin_sources": pin_sources,
            "pin_budget_chars": pin_budget_chars,
            "origins": list(contract.get("origins") or []),
        },
        **( {"workflow": workflow_record} if workflow_record else {}),
        **( {"reused_existing": True} if reused else {}),
        **repo_info,
        "wait": bool(wait_flag),
        "timeout_s": float(timeout_s or 0.0),
        "next": next_txt,
    }
    # Wave 30.1A: default interactive launch blocks inside this tool call, driving the DAG
    # to settled/blocked and returning the completion receipt directly (0 polling turns).
    if wait_flag:
        _has_live_or_ready = False
        with contextlib.suppress(Exception):
            _row_live = conn.execute(
                "SELECT 1 FROM steps WHERE scope_id = ? AND status IN ('ready', 'active', 'waiting') LIMIT 1",
                (scope_id,),
            ).fetchone()
            _row_ros = conn.execute(
                "SELECT 1 FROM roster WHERE scope_id = ? AND state IN ('active', 'running', 'spawning', 'waiting', 'queued') LIMIT 1",
                (scope_id,),
            ).fetchone()
            _has_live_or_ready = bool(_row_live or _row_ros)
        sync_res = _run_sync_wait(ctx, conn, scope_id, timeout_s=timeout_s) if _has_live_or_ready else None
        if sync_res is not None:
            merged = dict(launch_payload)
            merged.update(sync_res)
            merged.setdefault("action", "launch")
            merged.setdefault("scope_id", scope_id)
            return json.dumps(merged, ensure_ascii=False)
        if dispatch.get("ok") and not _has_live_or_ready:
            launch_payload["next"] = "Dispatch reported ok but no live/ready step was found yet; check hive_scope(action='status')."
    return _t._ok(**launch_payload)



def _workflow_launch_plan(
    conn: Any,
    scope_id: str,
    name: str,
    *,
    goal: str,
    paths: list[str],
    project_root: str,
    session_id: str = "",
    steps_before: int = 0,
) -> dict[str, Any]:
    """Plan a ``hive_scope(action='launch', workflow=...)`` from a declarative template (TOPO-10).

    The template owns the DAG shape (lanes, roles, dependencies, race groups); the launch only
    adds the goal and the caller's paths. A repository's ``.swarm/workflows/<name>.yaml`` wins
    over a built-in of the same name. Planning happens once per scope: a re-launch reuses the
    steps that already exist instead of duplicating the template.
    """
    load_fn = getattr(_t._bus, "load_workflow", None)
    if not callable(load_fn):
        return {"ok": False, "error": "workflow templates unavailable in this bus build"}
    template = load_fn(name, project_root=project_root)
    if not template:
        catalog_fn = getattr(_t._bus, "workflow_catalog", None)
        names: list[str] = []
        with contextlib.suppress(Exception):
            names = [str(row.get("name") or "") for row in (catalog_fn(project_root=project_root) or []) if row.get("name")]
        return {
            "ok": False,
            "error": f"unknown workflow {name!r}",
            "known_workflows": names,
        }
    subs_fn = getattr(_t._bus, "workflow_subtasks", None)
    subtasks = subs_fn(template, goal=goal, paths=paths) if callable(subs_fn) else []
    plan: dict[str, Any] = {"planned": False, "created_step_ids": [], "workflow": template["name"], "steps": []}
    if steps_before == 0 and subtasks:
        plan_fn = getattr(_t._bus, "plan_steps", None)
        if callable(plan_fn):
            res = plan_fn(
                conn,
                scope_id,
                subtasks,
                actor_session=str(session_id or ""),
                default_role="coder",
                kind="lane",
                wave_num=1,
            )
            plan.update(
                {
                    "planned": bool(res.get("ok")),
                    "created_step_ids": list(res.get("created_step_ids") or []),
                    "error": ("" if res.get("ok") else str(res.get("error") or "plan_steps refused")),
                }
            )
        else:
            plan["error"] = "plan_steps unavailable in this bus build"
        if not plan.get("planned"):
            return {
                "ok": False,
                "error": f"workflow {name!r} could not be planned: {plan.get('error') or 'no steps created'}",
            }
    lanes: list[dict[str, Any]] = []
    judges: list[dict[str, Any]] = []
    for step in template.get("steps") or []:
        row = {"name": step["name"], "role": step["role"]}
        is_judge = False
        with contextlib.suppress(Exception):
            is_judge = bool(_t._driver.resolve_role_profile(step["role"]).can_judge)
        (judges if is_judge else lanes).append(row)
    plan["steps"] = [step["name"] for step in template.get("steps") or []]
    first_fn = getattr(_t._bus, "workflow_first_turn", None)
    first = dict(first_fn(template) or {}) if callable(first_fn) else {}
    return {
        "ok": True,
        "plan": plan,
        "team": {
            "profile": None,
            "topology": str(template.get("topology") or "flat"),
            "seats": len(template.get("steps") or []),
            "lanes": lanes,
            "judges": judges,
            "first_turn": first,
        },
        "workflow": {
            "name": template["name"],
            "title": template.get("title") or template["name"],
            "summary": template.get("summary") or "",
            "topology": str(template.get("topology") or "flat"),
            "source": template.get("source") or "builtin",
            "steps": [step["name"] for step in template.get("steps") or []],
            "planned_step_ids": list(plan.get("created_step_ids") or []),
        },
    }


def _tool_workflow_names(project_root: str = "") -> list[str]:
    """Names offered by a refusal message (built-ins plus the repo's own workflow files)."""
    catalog_fn = getattr(_t._bus, "workflow_catalog", None)
    if not callable(catalog_fn):
        return []
    with contextlib.suppress(Exception):
        return [str(row.get("name") or "") for row in (catalog_fn(project_root=project_root) or []) if row.get("name")]
    return []


def _scope_resize_authorized(conn: Any, scope_id: str, session_id: str) -> tuple[bool, str]:
    """Owner or @coordinator only: elastic resize changes who is running."""
    row = _t._bus.scope_get(conn, scope_id) or {}
    canon = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
    if not session_id:
        return False, "resize needs a caller identity"
    if canon and canon == str(row.get("owner_session") or ""):
        return True, "owner"
    if canon and session_id == str(row.get("owner_session") or ""):
        return True, "owner"
    member = _t._bus.member_row(conn, scope_id, canon) if canon else None
    role = str((member or {}).get("role_profile") or "").strip().lower()
    if member is not None and _t._driver.is_coordinator_role(role):
        return True, role
    return False, "caller is neither the swarm owner nor @coordinator"


def _scope_action_resize(tctx: Any, scope_id: str, *, session_id: str = "", **kwargs: Any) -> str:
    """``hive_scope(action='resize')`` — live elastic promotion and retrenchment (plan 3.1).

    Promotes ``P3 → P5 → P7 → P12`` only while the *disjoint* ready fanout exceeds the seats
    actually active, then parks or retires surplus idle lanes once a wave converges. Capacity
    still comes from the host: the plugin sizes roles, never model memory.
    """
    args, conn = tctx.args, tctx.conn
    mod = _profiles_mod()
    if mod is None:
        return _t._fail("profiles module unavailable in this build", error_code="unsupported")
    allowed, who = _scope_resize_authorized(conn, scope_id, session_id)
    if not allowed:
        return _t._fail(
            f"Only the swarm owner or @coordinator may resize the team ({who}).",
            error_code="unauthorized",
            scope_id=scope_id,
        )
    current = _scope_profile_from_row(conn, scope_id)
    if not current:
        with contextlib.suppress(Exception):
            current = str(_t._runtime_cfg().get("profile") or "").strip().upper()
    if mod.is_auto_profile(current):
        with contextlib.suppress(Exception):
            row = _t._bus.scope_get(conn, scope_id) or {}
            va = _t._driver._json_loads(row.get("vision_anchor_json"), {})
            est = mod.estimate_profile(
                str((va or {}).get("goal") or ""),
                project_root=_t._scope_project_root(conn, scope_id) or "",
            )
            current = str(est.get("profile") or mod.DEFAULT_PROFILE)
    current = mod.normalise_profile(current) or mod.DEFAULT_PROFILE
    fanout, pending = _scope_ready_fanout(conn, scope_id)
    lanes = _scope_lanes(conn, scope_id)
    active_live = sum(1 for lane in lanes if bool(lane.get("busy")))
    active_seats = active_live or mod.PROFILES[current].seats
    converging = _t._parse_bool(args.get("converging"), None)
    decision = mod.elastic_resize(
        current,
        ready_fanout=fanout,
        active_seats=active_seats,
        lanes=lanes,
        converging=bool(converging) if converging is not None else (fanout == 0 and pending == 0),
    )
    apply = _t._parse_bool(args.get("apply"), True)
    applied: dict[str, Any] = {"promoted": False, "parked": [], "retired": []}
    if apply:
        target = str(decision.get("profile") or current)
        if decision.get("promotion", {}).get("promote"):
            _record_scope_profile(conn, scope_id, profile=target, source="elastic")
            applied["promoted"] = True
            applied["profile"] = target
        retrench = decision.get("retrenchment") or {}
        by_name = {str(lane.get("name") or "").lower(): lane for lane in lanes}
        park_fn = getattr(_t._bus, "roster_park", None)
        retire_fn = getattr(_t._bus, "roster_retire", None)
        for lane in retrench.get("park") or []:
            sid = str(by_name.get(str(lane.get("name") or "").lower(), {}).get("session") or "")
            if sid and callable(park_fn):
                with contextlib.suppress(Exception):
                    park_fn(conn, scope_id, sid, next_state="sleeping", summary="elastic retrenchment")
                    applied["parked"].append(lane.get("name"))
        for lane in retrench.get("retire") or []:
            sid = str(by_name.get(str(lane.get("name") or "").lower(), {}).get("session") or "")
            if sid and callable(retire_fn):
                with contextlib.suppress(Exception):
                    ret_kw: dict[str, Any] = {"summary": "elastic retrenchment at convergence"}
                    if _t._BUS_CAPS.has(retire_fn, "step_disposition"):
                        ret_kw["step_disposition"] = "skip"
                    retire_fn(conn, scope_id, sid, **ret_kw)
                    applied["retired"].append(lane.get("name"))
        if applied["promoted"] or applied["parked"] or applied["retired"]:
            with contextlib.suppress(Exception):
                _t._bus._publish_scope_event(
                    conn,
                    "scope.resize",
                    root_swarm_id=str((_t._bus.scope_get(conn, scope_id) or {}).get("root_swarm_id") or scope_id),
                    scope_id=scope_id,
                    session_id=str(session_id or ""),
                    payload=dict(applied),
                )
            with contextlib.suppress(Exception):
                _t._driver.signal_board_event()
    return _t._ok(
        action="resize",
        scope_id=scope_id,
        by=who,
        profile=str(decision.get("profile") or current),
        from_profile=str(decision.get("from") or current),
        fanout=fanout,
        pending_steps=pending,
        active_seats=active_seats,
        lanes=len(lanes),
        promotion=decision.get("promotion"),
        retrenchment=decision.get("retrenchment"),
        applied=applied,
        changed=bool(decision.get("changed")),
        next=(
            "Team resized; the cockpit and /swarm status show the new seats."
            if (applied["promoted"] or applied["parked"] or applied["retired"])
            else "No resize needed: fanout fits the current seats and nothing is surplus yet."
        ),
    )


_STEP_ITEM_KNOWN_KEYS: frozenset[str] = frozenset({
    "role", "role_profile", "persona", "objective", "goal", "brief", "task",
    "prompt", "description", "summary", "name", "id", "step_id", "lane_key",
    "paths", "files", "depends_on", "depends_on_indices", "evidence_cmd",
    "spec_sections", "title", "kind", "action",
})


def _exceeds_max_depth(value: Any, *, max_depth: int = 32) -> bool:
    """Iterative container-depth check (safe against deeply nested payloads)."""
    stack: list[tuple[Any, int]] = [(value, 0)]
    seen: set[int] = set()
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth:
            return True
        if isinstance(cur, (dict, list, tuple)):
            cid = id(cur)
            if cid in seen:
                return True
            seen.add(cid)
            nxt = cur.values() if isinstance(cur, dict) else cur
            for child in nxt:
                if isinstance(child, (dict, list, tuple)):
                    stack.append((child, depth + 1))
    return False


def _validate_launch_steps(raw: Any) -> str:
    """Return an error string if launch ``steps`` is malformed, else ``""``."""
    if not isinstance(raw, list):
        return f"steps must be a list of step objects, got {type(raw).__name__}"
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            return f"steps[{idx}] must be an object, got {type(item).__name__}"
        if not (set(item.keys()) & _STEP_ITEM_KNOWN_KEYS):
            return f"steps[{idx}] is missing required step fields (expected role/objective/name/goal/paths)"
    return ""


def hive_scope(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    try:
        args_u = _t._unwrap_args(args)
        action = _t._text(args_u.get("action"), "action").strip().lower()
    except (ValueError, OverflowError, TypeError) as exc:
        return _t._fail(str(exc), error_code="invalid_param")
    if action == "list":
        action = "status"
    if action == "capabilities":
        # Wave 28.6: static catalog lookup, intentionally DB-free and sub-5ms.
        return _scope_action_capabilities(args_u, session_id=session_id, **kwargs)
    if action in ("history", "inspect_archive"):
        # Owner-only, session-independent: a fresh Primary in a later session has no open scope, so
        # these actions resolve the catalog directly instead of going through scope resolution.
        if not str(session_id or "").strip():
            return _t._fail("Not authorized: cross-session history needs a session identity.", error_code="unauthorized")
        if action == "history":
            return _scope_action_history(args_u, session_id)
        return _scope_action_inspect_archive(args_u, session_id)
    try:
        is_root_open = action in ("open", "launch", "campaign_open") and not _t._text(args_u.get("parent_scope_id"), "parent_scope_id").strip()
    except (ValueError, OverflowError, TypeError) as exc:
        return _t._fail(str(exc), error_code="invalid_param")
    repo_decision: dict[str, Any] = {"repo": "", "mode": "", "holder_root": ""}
    if action in ("open", "launch", "campaign_open") and is_root_open:
        try:
            _t._check_opt_in_before_open(session_id, args_u)
            conflict = _t._check_scope_id_lineage_conflict(
                _t._text(args_u.get("scope_id"), "scope_id").strip(),
                expected_root_owner=str(session_id or "").strip(),
            )
            if conflict:
                return _t._fail(conflict, error_code="scope_id_conflict")
        except ValueError as exc:
            return _t._fail(str(exc))
        gate_failure, repo_decision = _scope_repo_collision_gate(args_u, session_id)
        if gate_failure is not None:
            return gate_failure
    missing_msg = (
        "Not authorized to access the requested scope."
        if action in ("open", "launch")
        else "no active scope for this session (call hive_scope(action='open') first)"
    )
    with _t._open_tool_ctx(
        args_u,
        session_id,
        create_for_owner=is_root_open,
        require_scope=False,
        missing_scope_msg=missing_msg,
        kwargs=kwargs,
    ) as tctx:
        if tctx.error:
            return tctx.error
        try:
            return _hive_scope_body(
                tctx, action, session_id=session_id, task_id=task_id, repo_decision=repo_decision, **kwargs
            )
        except ValueError as exc:
            msg_e = str(exc)
            if "nested sub-swarms" in msg_e.lower():
                return _t._fail(msg_e, error_code="unauthorized", hint="Only @coordinator or @lead may open nested sub-swarms.")
            return _t._fail(msg_e)
        except Exception as exc:
            _t.logger.warning("hive_scope failed: %s", exc)
            return _t._fail(f"internal error: {exc}")

def _pre_tool_hook_module() -> Any:
    """Return the live ``_hooks.pre_tool`` module (it owns the in-process escape latch store)."""
    pkg = _t._plugin_module()
    for attr in ("_hooks", "hooks"):
        facade = getattr(pkg, attr, None) if pkg is not None else None
        pre = getattr(facade, "_pre_tool", None) if facade is not None else None
        if pre is not None and callable(getattr(pre, "project_root_escape_latches", None)):
            return pre
    import sys as _sys

    for name, mod in list(_sys.modules.items()):
        if mod is not None and name.endswith("pre_tool") and callable(getattr(mod, "project_root_escape_latches", None)):
            return mod
    return None


def _ack_root_changes_audit(
    conn: Any, scope_id: str, actor: str, role: str, decision: str, reason: str,
) -> None:
    """Record the acknowledgement attempt on the hash-chained audit trail (fail-open)."""
    with contextlib.suppress(Exception):
        _t._bus.audit_append(
            conn,
            scope_id,
            actor_session=str(actor or "")[:128],
            role=str(role or "worker")[:64],
            event_type="scope.ack_root_changes",
            tool_name="hive_scope",
            decision=str(decision or "allow"),
            reason=str(reason or "")[:400],
            ts=time.time(),
        )


def _scope_action_ack_root_changes(
    tctx: Any, action: str, scope_id: str, *, session_id: str = "", **kwargs: Any,
) -> str:
    """Clear a lane's ``project_root_escape`` latch by explicit owner/@coordinator acknowledgement.

    The pre-tool gate no longer clears a latch on any hive_* call, so this is the only path out
    of a latched lane. It is deliberately narrow: owner/@coordinator only, one named lane at a
    time, inside this scope's roster, and every call is audited.
    """
    conn, args = tctx.conn, tctx.args
    scope = _t._bus.scope_get(conn, scope_id) or {}
    canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
    is_priv, caller_member = (
        _t._is_task_owner_or_coord(conn, scope_id, scope, canon_caller) if canon_caller else (False, None)
    )
    caller_role = str((caller_member or {}).get("role_profile") or ("primary" if is_priv else "worker"))
    if not is_priv:
        _ack_root_changes_audit(
            conn, scope_id, canon_caller or session_id, caller_role, "deny",
            "ack_root_changes refused: caller is neither the swarm owner nor @coordinator",
        )
        return _t._fail(
            "Only the swarm owner or @coordinator may acknowledge a project_root_escape latch; a lane "
            "cannot clear its own latch. Escalate with hive_post(to='@coordinator', message=..., decision=True) "
            "so the integration path can land the work.",
            error_code="unauthorized", scope_id=scope_id,
        )

    raw_targets = _t._str_list(args.get("targets"))
    for key in ("target", "lane"):
        one = _t._text(args.get(key), key, limit=128).strip()
        if one:
            raw_targets.append(one)
    if not raw_targets:
        return _t._fail(
            "targets is required: name the latched lane(s) to acknowledge, e.g. targets=['coder-1']",
            scope_id=scope_id,
        )

    # Resolve every named lane strictly inside THIS scope's roster; a target never reaches
    # another swarm or an arbitrary session id.
    lanes: dict[str, str] = {}
    session_to_lane: dict[str, str] = {}
    root_id = str(scope.get("root_swarm_id") or scope_id)
    owner_scope = _t._bus.scope_get(conn, root_id) if root_id != scope_id else scope
    owner_ids = {
        str((owner_scope or {}).get("owner_session") or "").strip(),
        str(scope.get("owner_session") or "").strip(),
    }
    owner_ids.discard("")
    for r in conn.execute("SELECT role_name, child_session FROM roster WHERE scope_id = ?", (scope_id,)).fetchall():
        rn = str(r["role_name"] or "").strip()
        cs = str(r["child_session"] or "").strip()
        if rn:
            lanes[rn.lstrip("@").lower()] = cs or rn
        if cs:
            session_to_lane[cs] = rn or cs
            lanes.setdefault(cs.lower(), cs)
    for oid in sorted(owner_ids):
        lanes[oid.lower()] = oid
    for alias in ("owner", "primary", "self"):
        if scope.get("owner_session"):
            lanes.setdefault(alias, str(scope.get("owner_session")))

    wanted: dict[str, str] = {}
    unknown: list[str] = []
    for raw_t in raw_targets:
        key = str(raw_t or "").strip().lstrip("@").lower()
        if not key:
            continue
        sid = lanes.get(key)
        if not sid:
            unknown.append(str(raw_t))
            continue
        wanted[sid] = key
    if not wanted:
        return _t._fail(
            f"no lane in scope {scope_id!r} matches targets {sorted(unknown)}; use a roster role name "
            "or the lane session id",
            error_code="not_found", scope_id=scope_id,
        )

    pre_mod = _pre_tool_hook_module()
    latches_fn = getattr(pre_mod, "project_root_escape_latches", None)
    ack_fn = getattr(pre_mod, "acknowledge_root_escape", None)
    if not callable(latches_fn) or not callable(ack_fn):
        return _t._fail(
            "project_root_escape latch store is unavailable in this process", error_code="unsupported",
            scope_id=scope_id,
        )
    latches = latches_fn() or {}
    clear_ids: list[str] = []
    for latch_sid in list(latches):
        canon_latch = _t._canonical_session(conn, scope_id, latch_sid) if latch_sid else latch_sid
        if latch_sid in wanted or canon_latch in wanted:
            clear_ids.append(latch_sid)
    cleared_sids = ack_fn(clear_ids) if clear_ids else []
    cleared: list[dict[str, str]] = []
    for sid in cleared_sids:
        label = (
            wanted.get(sid)
            or wanted.get(_t._canonical_session(conn, scope_id, sid))
            or session_to_lane.get(sid)
            or str(sid)
        )
        cleared.append({"lane": str(label), "session_id": str(sid)})
    cleared_set = set(cleared_sids)
    not_latched = [lbl for sid, lbl in wanted.items() if sid not in cleared_set and sid not in clear_ids]

    note = _t._text(args.get("reason") or args.get("summary"), "reason", limit=1000).strip()
    _ack_root_changes_audit(
        conn, scope_id, canon_caller, caller_role, "allow",
        f"ack_root_changes targets={sorted(wanted.values())} cleared={sorted(cleared_set)}"
        + (f" reason={note}" if note else ""),
    )
    with contextlib.suppress(Exception):
        _t._bus._publish_scope_event(
            conn, "scope.ack_root_changes", scope_id=scope_id, session_id=str(canon_caller or ""),
            payload={
                "cleared": [c["session_id"] for c in cleared],
                "targets": sorted(wanted.values()),
                "unknown_targets": unknown,
            },
        )
    with contextlib.suppress(Exception):
        _t._driver.signal_board_event()
    return _t._ok(
        action="ack_root_changes",
        scope_id=scope_id,
        cleared=cleared,
        count=len(cleared),
        not_latched=not_latched,
        unknown_targets=unknown,
        next=(
            "Mutations are unblocked for the acknowledged lane(s). Land their work through the "
            "integration path; do not widen the ack to other lanes."
        ),
    )


def _hive_scope_body(
    tctx: _ToolCtx,
    action: str,
    *,
    session_id: str = "",
    task_id: str = "",
    repo_decision: dict[str, Any] | None = None,
    **kwargs: Any,
) -> str:
    args, conn, db_file, ctx = tctx.args, tctx.conn, tctx.db_file, tctx.ctx
    if action == "launch":
        # v26.0 Wave 3.1 fused fast launch: open + preflight + plan + dispatch in one call.
        return _scope_action_launch(
            tctx, session_id=session_id, repo_decision=repo_decision, **kwargs
        )
    if action == "open":
        ctx = kwargs.get("ctx") or _t.get_ctx()
        scope = _open_scope_impl(
            conn,
            args,
            session_id=session_id,
            ctx=ctx,
            auto_reuse_existing=not bool(_t._parse_bool(args.get("force_new"), False)),
        )
        # Wave 2.1: tag the repo mode (attach/isolated_branch) and take the workspace lock when this
        # root is the repository's lander. Purely additive to the open payload.
        repo_info = _scope_record_repo(conn, scope, session_id=session_id, decision=dict(repo_decision or {}))
        repo_mode = str((repo_decision or {}).get("mode") or "").strip().lower()
        va = _t._driver._json_loads(scope.get("vision_anchor_json"), {})
        lp = _t._driver._json_loads(scope.get("loop_spec_json"), {})
        goal_str = str((va.get("goal") if isinstance(va, dict) else "") or "")
        is_child_open = bool(scope.get("parent_scope_id"))
        open_next = (
            "Spawn domain specialists with hive_spawn(name, role, brief, paths)."
            if is_child_open
            else "Spawn @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...)."
        )
        iv_open = _scope_interaction_settings(scope, args=args)
        return _t._ok(
            scope_id=scope.get("scope_id"),
            state=scope.get("state") or "open",
            domain=scope.get("domain_profile") or lp.get("domain_profile") or "auto",
            **( {"domain_pack": scope["domain_pack"]} if scope.get("domain_pack") else {}),
            goal=goal_str,
            interaction_mode=iv_open.get("interaction_mode", "pyramid"),
            proactive_suggestions=iv_open.get("proactive_suggestions", "off"),
            interaction_mode_contract=iv_open.get("interaction_mode_contract") or {},
            proactive_suggestions_contract=iv_open.get("proactive_suggestions_contract") or {},
            **( {"parent_scope_id": scope["parent_scope_id"]} if scope.get("parent_scope_id") else {}),
            **( {"reused_existing": True} if scope.get("reused_existing") else {"orchestration_guidance": _DYNAMIC_ORCHESTRATION_GUIDANCE}),
            **( {"repo_mode": repo_mode} if repo_mode else {}),
            **repo_info,
            next=open_next,
        )

    if action in (
        "campaign_open",
        "campaign_status",
        "campaign_next_epoch",
        "campaign_pause",
        "campaign_resume",
        "backlog_add",
        "backlog_list",
    ):
        ctx = kwargs.get("ctx") or _t.get_ctx()
        camp_id = _t._text(args.get("campaign_id") or args.get("scope_id"), "campaign_id", limit=128).strip()
        if action == "campaign_open":
            open_fn = getattr(_t._bus, "campaign_open", None)
            if not callable(open_fn):
                return _t._fail("campaign engine unavailable in bus", error_code="unsupported")
            goal_txt = _t._text(args.get("goal"), "goal", limit=16000).strip() or "Continuous autonomous campaign"
            mode = _t._text(args.get("mode"), "mode", limit=32).strip().lower() or "bounded"
            default_ep = 10
            rc_now = _t._runtime_cfg()
            if "default_epoch_cap" in rc_now:
                raw_def_ep = rc_now.get("default_epoch_cap")
                with contextlib.suppress(Exception):
                    if _t._path_utils is not None and callable(getattr(_t._path_utils, "clamp_nonneg_int", None)):
                        default_ep = _t._path_utils.clamp_nonneg_int(raw_def_ep, 10, allow_zero_unlimited=True)
                    elif raw_def_ep is not None and not isinstance(raw_def_ep, bool):
                        default_ep = max(0, int(raw_def_ep))
            max_ep = default_ep if args.get("max_epochs") is None else _t._int(args.get("max_epochs"), default_ep, low=0)
            max_cost = float(args.get("max_cost_usd") or 0.0)
            target_metric = args.get("target_metric") if isinstance(args.get("target_metric"), dict) else None
            sc_id = _t._resolve_scope_id(conn, args, session_id, prefer_owned=True) or ""
            if not sc_id:
                sc_obj = _open_scope_impl(conn, {"goal": goal_txt, "domain": args.get("domain") or "auto"}, session_id=session_id, ctx=ctx, auto_reuse_existing=True)
                sc_id = str(sc_obj.get("scope_id") or "")
            camp_res = open_fn(
                conn,
                scope_id=sc_id,
                goal=goal_txt,
                mode=mode,
                max_epochs=max_ep,
                max_cost_usd=max_cost,
                target_metric=target_metric,
                owner_session=session_id or "owner",
            )
            bl_fn = getattr(_t._bus, "backlog_add", None)
            added_bl = []
            if callable(bl_fn):
                cid = str((camp_res or {}).get("campaign_id") or camp_id or sc_id)
                for item in _t._str_list(args.get("backlog_items")):
                    added_bl.append(bl_fn(conn, cid, item))
            ep_fn = getattr(_t._bus, "epoch_start", None)
            if callable(ep_fn):
                with contextlib.suppress(Exception):
                    ep_fn(conn, str((camp_res or {}).get("campaign_id") or camp_id or sc_id))
            _t._driver.signal_board_event()
            return _t._ok(action="campaign_open", scope_id=sc_id, campaign=camp_res, backlog_added=len(added_bl))

        cget_fn = getattr(_t._bus, "campaign_get", None)
        clist_fn = getattr(_t._bus, "campaign_list", None)
        sc_id = _t._resolve_scope_id(conn, args, session_id, prefer_owned=True) or ""
        if not camp_id and callable(clist_fn):
            camps = clist_fn(conn, scope_id=sc_id) if sc_id else clist_fn(conn)
            if camps:
                camp_id = str(camps[0].get("campaign_id") or "")
        if action == "campaign_status":
            camp = cget_fn(conn, camp_id) if (callable(cget_fn) and camp_id) else None
            brk_fn = getattr(_t._bus, "check_epoch_breakers", None)
            brk = brk_fn(conn, camp_id) if (callable(brk_fn) and camp_id) else None
            bl_fn = getattr(_t._bus, "backlog_list", None)
            bl = bl_fn(conn, camp_id) if (callable(bl_fn) and camp_id) else []
            return _t._ok(action="campaign_status", campaign_id=camp_id, scope_id=sc_id, campaign=camp, breakers=brk, backlog=bl)
        if not camp_id:
            return _t._fail("campaign_id is required (no active campaign found)")
        if action == "campaign_next_epoch":
            ep_close = getattr(_t._bus, "epoch_close", None)
            ep_start = getattr(_t._bus, "epoch_start", None)
            brk_fn = getattr(_t._bus, "check_epoch_breakers", None)
            if callable(ep_close):
                with contextlib.suppress(Exception):
                    ep_close(conn, camp_id, summary=_t._text(args.get("summary"), "summary", limit=8000).strip())
            brk = brk_fn(conn, camp_id) if callable(brk_fn) else {}
            if isinstance(brk, dict) and brk.get("tripped"):
                upd_fn = getattr(_t._bus, "campaign_update", None)
                if callable(upd_fn):
                    upd_fn(conn, camp_id, state="paused", pause_reason=str(brk.get("reason") or "breaker_tripped"))
                dig = generate_morning_digest(conn, camp_id, conn=conn, ctx=ctx)
                return _t._ok(action="campaign_next_epoch", campaign_id=camp_id, paused=True, breakers=brk, digest=dig)
            next_ep = ep_start(conn, camp_id) if callable(ep_start) else None
            _t._driver.signal_board_event()
            return _t._ok(action="campaign_next_epoch", campaign_id=camp_id, epoch=next_ep)
        if action in ("campaign_pause", "campaign_resume"):
            upd_fn = getattr(_t._bus, "campaign_update", None)
            if not callable(upd_fn):
                return _t._fail("campaign_update unavailable")
            new_state = "paused" if action == "campaign_pause" else "active"
            upd_kw: dict[str, Any] = {"state": new_state}
            if new_state == "paused":
                pause_reason = _t._text(args.get("reason"), "reason", limit=512).strip()
                if pause_reason:
                    upd_kw["pause_reason"] = pause_reason
            res_u = upd_fn(conn, camp_id, **upd_kw)
            dig = generate_morning_digest(conn, camp_id, conn=conn, ctx=ctx) if new_state == "paused" else None
            _t._driver.signal_board_event()
            return _t._ok(action=action, campaign_id=camp_id, state=new_state, campaign=res_u, **({"digest": dig} if dig else {}))
        if action == "backlog_add":
            bl_fn = getattr(_t._bus, "backlog_add", None)
            if not callable(bl_fn):
                return _t._fail("backlog_add unavailable")
            items = _t._str_list(args.get("backlog_items"))
            if not items and args.get("summary"):
                items = [_t._text(args.get("summary"), "summary", limit=4000).strip()]
            added = [bl_fn(conn, camp_id, it) for it in items if it]
            return _t._ok(action="backlog_add", campaign_id=camp_id, added=added, count=len(added))
        if action == "backlog_list":
            bl_fn = getattr(_t._bus, "backlog_list", None)
            items = bl_fn(conn, camp_id) if callable(bl_fn) else []
            return _t._ok(action="backlog_list", campaign_id=camp_id, items=items, count=len(items or []))

    scope_id = _t._resolve_scope_id(conn, args, session_id, prefer_owned=True)
    if not scope_id and action == "reopen" and session_id:
        scope_id = _t._resolve_reopenable_root_scope_id(conn, session_id)
    if not scope_id:
        return _t._fail("no active scope for this session (call hive_scope(action='open') first)")

    if action == "resize":
        # v26.0 Wave 3.1 elastic promotion/retrenchment (owner or @coordinator only).
        return _scope_action_resize(tctx, scope_id, session_id=session_id, **kwargs)

    if action in ("suspend", "resume"):
        scope = _t._bus.scope_get(conn, scope_id)
        if not scope:
            return _t._fail(f"scope {scope_id!r} not found")
        st_cur = str(scope.get("state") or "open").strip().lower()
        if st_cur in ("closed", "cancelled", "closing"):
            return _t._fail(f"scope {scope_id!r} is {st_cur}; cannot {action}")
        canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
        if not canon_caller:
            return _t._fail(f"caller session_id is required to {action} this swarm.", error_code="unauthorized")
        is_priv, _ = _t._is_task_owner_or_coord(conn, scope_id, scope, canon_caller)
        if not is_priv:
            return _t._fail(f"Only the swarm owner or @coordinator may {action} this swarm.", error_code="unauthorized")
        is_susp = action == "suspend"
        if is_susp:
            root_id_sp = str(scope.get("root_swarm_id") or scope_id)
            root_sp = _t._bus.scope_get(conn, root_id_sp) if root_id_sp != scope_id else scope
            is_owner_sp = bool(
                canon_caller
                and canon_caller
                in {str(scope.get("owner_session") or ""), str((root_sp or {}).get("owner_session") or "")}
            )
            if not is_owner_sp:
                return _t._fail(
                    "Only Primary (the owner session) may suspend the swarm (prevents @coordinator self-pause). "
                    "Raise a decision/blocker via hive_post(to='primary', kind='need_decision', message=...) instead.",
                    error_code="unauthorized",
                    scope_id=scope_id,
                    fix_example='{"to": "primary", "kind": "need_decision", "message": "Blocked — need decision to continue."}',
                )
        lp_patch: dict[str, Any] = {
            "suspended": is_susp,
            "primary_unlocked": is_susp,
            "suspended_ts" if is_susp else "resumed_ts": time.time(),
        }
        if not is_susp:
            _rs_wait_pre, _, _ = _parse_sync_wait_args(args, default_wait=False)
            lp_patch["primary_parked_async"] = not bool(_rs_wait_pre)
        if not is_susp:
            lp_patch["user_stopped"] = False
            _clear_scope_user_stopped(scope_id)
        reason = _t._text(args.get("reason") or args.get("summary"), "reason", limit=2000).strip()
        if reason:
            lp_patch["suspend_reason" if is_susp else "resume_reason"] = reason
        patch_fn = getattr(_t._bus, "scope_patch_loop_spec", None)
        if callable(patch_fn):
            lp = patch_fn(conn, scope_id, lp_patch) or dict(lp_patch)
        else:
            lp = _t._driver._json_loads(scope.get("loop_spec_json"), {})
            if not isinstance(lp, dict):
                lp = {}
            lp.update(lp_patch)
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE scopes SET loop_spec_json = ? WHERE scope_id = ?",
                    (json.dumps(lp, ensure_ascii=False), scope_id),
                ),
            )
        # TOPO-07: the step-level half of a suspension is persisted too, so a suspend/resume
        # round trip survives a restart and restores every open lane it parked (mark_spec=False
        # because the loop_spec write above already carries the suspension flags).
        paused_steps: list[int] = []
        resumed_steps: list[dict[str, Any]] = []
        pause_fn = getattr(_t._bus, "scope_pause", None)
        resume_fn = getattr(_t._bus, "scope_resume", None)
        if is_susp and callable(pause_fn):
            try:
                p_res = pause_fn(conn, scope_id, reason=reason, actor_session=canon_caller or session_id, mark_spec=False)
                paused_steps = [int(x) for x in (p_res.get("paused_step_ids") or [])]
            except Exception as exc:
                _t.logger.warning("scope_pause failed for scope=%s: %s", scope_id, exc)
        elif not is_susp and callable(resume_fn):
            try:
                r_res = resume_fn(conn, scope_id, reason=reason, actor_session=canon_caller or session_id, mark_spec=False)
                resumed_steps = list(r_res.get("resumed_steps") or [])
            except Exception as exc:
                _t.logger.warning("scope_resume failed for scope=%s: %s", scope_id, exc)
        # LIFE2-03/LIFE2-08: work made in normal chat while the swarm was paused (a commit, a branch
        # move) makes every warm lane stale. On resume, clean worktrees are rebased onto the current
        # HEAD immediately; dirty/conflicting lanes are reported and left untouched.
        worktree_rebase: dict[str, Any] = {}
        if not is_susp:
            rebase_fn = getattr(_t._bus, "rebase_drifted_worktrees", None)
            if callable(rebase_fn):
                with contextlib.suppress(Exception):
                    proj_rb = str(lp.get("project_root") or lp.get("cwd") or "").strip()
                    head_fn = getattr(_t._bus, "compute_git_commit_sha", None)
                    head_rb = ""
                    if proj_rb and callable(head_fn):
                        with contextlib.suppress(Exception):
                            head_rb = str(head_fn(proj_rb) or "").strip()
                    worktree_rebase = rebase_fn(
                        conn,
                        scope_id,
                        bus_root=_t._bus_root_for_conn(conn),
                        base_ref=head_rb,
                    ) or {}
        mute_fn = getattr(_t._bus, "scope_set_watchdog_muted", None)
        if callable(mute_fn):
            with contextlib.suppress(Exception):
                mute_fn(conn, scope_id, is_susp)
        pkg = _t._plugin_module()
        susp_hook = getattr(pkg, "set_scope_suspended", None) if pkg is not None else None
        if callable(susp_hook):
            with contextlib.suppress(Exception):
                susp_hook(scope_id, is_susp)
        # Iter 7 (LCK-01): suspend AND resume synchronously clear RAM budget freeze flags so
        # Primary never stays trapped after suspend returns primary_unlocked: true.
        _t._clear_scope_budget_freeze_ram(scope_id)
        if not is_susp:
            # Iter 2B (EL-03): resume wakes the scope's live @coordinator (matching dashboard resume)
            # so resumed swarms don't sit idle waiting for a manual kick.
            with contextlib.suppress(Exception):
                coord_row_rs = _t._latest_scope_coordinator(conn, scope_id)
                if coord_row_rs is not None:
                    coord_nm = str(coord_row_rs["role_name"] or "coordinator").strip().lstrip("@")
                    wake_fn_rs = getattr(_t._driver, "wake_member", None)
                    if callable(wake_fn_rs):
                        wake_fn_rs(
                            ctx,
                            conn,
                            scope_id,
                            f"@{coord_nm}",
                            "steer",
                            message=f"Swarm resumed{(': ' + reason) if reason else ''}. Continue active/pending work.",
                            by_session=canon_caller or session_id,
                        )
        _t._driver.signal_board_event()
        _notify_sync_state(scope_id, reason=("pause" if is_susp else "resume"))
        resp_fields: dict[str, Any] = {
            "scope_id": scope_id,
            "action": action,
            "suspended": is_susp,
            "primary_unlocked": is_susp,
            "state": st_cur,
            "paused_step_ids": paused_steps,
            "resumed_steps": resumed_steps,
            **({"pause_summary": _compute_scope_pause_summary(conn, scope_id, _t._bus.scope_get(conn, scope_id) or scope)} if is_susp else {}),
            **( {"worktree_rebase": worktree_rebase} if worktree_rebase else {}),
        }
        # Wave 30.1A: hive_scope(action='resume', wait=True) re-enters the in-tool baton
        # (explicit wait=True only; default resume stays immediate for existing callers).
        if action == "resume":
            resume_wait, resume_timeout_s, _resume_detach = _parse_sync_wait_args(args, default_wait=False)
            if resume_wait:
                sync_res = _run_sync_wait(ctx, conn, scope_id, timeout_s=resume_timeout_s)
                if sync_res is not None:
                    merged = {"ok": True, **resp_fields}
                    merged.update(sync_res)
                    return _cap_scope_response_json(
                        json.dumps(merged, ensure_ascii=False),
                        action="resume",
                        scope_id=scope_id,
                    )
        return _cap_scope_response_json(_t._ok(**resp_fields), action=action, scope_id=scope_id)

    if action == "audit_verify":
        av_fn = getattr(_t._bus, "audit_verify", None)
        if not callable(av_fn):
            return _t._fail("audit_verify unavailable in bus")
        av_res = av_fn(conn, scope_id=scope_id)
        av_d = {k: v for k, v in av_res.items() if k not in ("action", "scope_id")} if isinstance(av_res, dict) else {"result": av_res}
        return _t._ok(action="audit_verify", scope_id=scope_id, **av_d)

    if action == "approvals_list":
        pa_list = getattr(_t._bus, "pending_action_list", None)
        if not callable(pa_list):
            return _t._fail("pending_action_list unavailable in bus")
        st_flt = _t._text(args.get("status"), "status", limit=32).strip()
        items = pa_list(conn, scope_id, status=st_flt)
        return _t._ok(action="approvals_list", scope_id=scope_id, approvals=list(items or []), count=len(items or []))

    if action == "approval_resolve":
        pa_res_fn = getattr(_t._bus, "pending_action_resolve", None)
        if not callable(pa_res_fn):
            return _t._fail("pending_action_resolve unavailable in bus")
        approval_id = _t._int(args.get("approval_id"), 0, low=0)
        if approval_id <= 0:
            return _t._fail("approval_id is required for action='approval_resolve'")
        scope_row = _t._bus.scope_get(conn, scope_id) or {}
        root_id = str(scope_row.get("root_swarm_id") or scope_id)
        root_scope = (_t._bus.scope_get(conn, root_id) or scope_row) if root_id != scope_id else scope_row
        root_owner = str(root_scope.get("owner_session") or scope_row.get("owner_session") or "").strip()
        scope_owner = str(scope_row.get("owner_session") or "").strip()
        canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""

        # Locate the pending row first: approvals are room-bound, so an approver of root A must
        # never resolve root B's queued action by guessing an id.
        pa_row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(approval_id),)).fetchone()
        if pa_row is None:
            return _t._fail(f"pending_action #{approval_id} not found", error_code="not_found", scope_id=scope_id)
        row_scope = str(pa_row["scope_id"] or "").strip()
        row_scope_row = _t._bus.scope_get(conn, row_scope) or {}
        row_root = str(row_scope_row.get("root_swarm_id") or row_scope)
        if row_root != root_id:
            return _t._fail(
                "approval room mismatch: that pending action belongs to a different root swarm",
                error_code="scope_mismatch",
                scope_id=scope_id,
            )

        # Tier-3 authority: a human/host-attested approver, never an agent session. The root
        # owner_session is the primary agent's own session, so session-id equality proves
        # nothing: without a host receipt an agent must not approve anything, not even a
        # teammate's queued action.
        is_agent_actor = bool(
            session_id
            and canon_caller
            and (
                canon_caller == root_owner
                or canon_caller == scope_owner
                or _t._bus.roster_find_in_tree(conn, root_id, canon_caller) is not None
            )
        )
        get_receipt = getattr(_t._bus, "host_approval_receipt", None)
        receipt = get_receipt(conn, row_scope, approval_id) if callable(get_receipt) else None
        if not isinstance(receipt, dict):
            if is_agent_actor or not session_id:
                return _t._fail(
                    "Tier-3 approvals require a human/host-attested approver; agent sessions "
                    "(including the root owner_session, which is this agent's own session) cannot approve. "
                    "Approve from the human approval prompt or the authenticated dashboard.",
                    error_code="unauthorized",
                    scope_id=scope_id,
                )
            return _t._fail(
                "Tier-3 approvals require a host-attested approval receipt; the agent tool path "
                "cannot mint approval authority for its own queued action.",
                error_code="host_attestation_required",
                scope_id=scope_id,
                approval_id=approval_id,
            )

        dec_raw = _t._text(args.get("status") or args.get("decision") or args.get("outcome"), "status", limit=32).strip().lower()
        dec_map = {"approve": "approved", "approved": "approved", "reject": "rejected", "rejected": "rejected", "deny": "rejected", "denied": "rejected"}
        target_st = dec_map.get(dec_raw, "approved" if not dec_raw else "")
        if not target_st:
            return _t._fail("status must be 'approved' or 'rejected' for action='approval_resolve'")
        receipt_st = str(receipt.get("status") or "").strip().lower()
        if receipt_st and receipt_st != target_st:
            return _t._fail(
                f"approval receipt records {receipt_st!r} but this call requests {target_st!r}",
                error_code="approval_receipt_mismatch",
                scope_id=scope_id,
            )

        actor = str(receipt.get("actor_session") or "").strip()
        requester = str(pa_row["actor_session"] or "").strip()
        if not actor:
            return _t._fail("approval receipt has no approver identity", error_code="host_attestation_required", scope_id=scope_id)
        if requester and actor == requester:
            return _t._fail(
                "self-approval refused: the host receipt names the same session that filed the action",
                error_code="self_approval",
                scope_id=scope_id,
            )

        reason = _t._text(args.get("summary") or args.get("reason"), "summary", limit=2000).strip() or str(receipt.get("reason") or "")
        r_res = pa_res_fn(
            conn,
            approval_id,
            status=target_st,
            actor_session=actor,
            reason=reason,
            scope_id=row_scope,
            actor_role=str(receipt.get("role") or "human"),
            host_attested=True,
        )
        if isinstance(r_res, dict) and not r_res.get("ok", True):
            return _t._fail(
                str(r_res.get("error") or "approval_resolve failed"),
                error_code=str(r_res.get("error_code") or "approval_resolve_failed"),
                status=r_res.get("status"),
                scope_id=scope_id,
            )
        _t._driver.signal_board_event()
        _notify_sync_state(scope_id, reason="resume")
        r_d = {k: v for k, v in r_res.items() if k not in ("action", "scope_id", "approval_id")} if isinstance(r_res, dict) else {"result": r_res}
        return _t._ok(action="approval_resolve", scope_id=scope_id, approval_id=approval_id, **r_d)

    if action == "fork":
        fk_fn = getattr(_t._bus, "fork_scope_from_seq", None)
        if not callable(fk_fn):
            return _t._fail("fork_scope_from_seq unavailable in bus")
        scope_row = _t._bus.scope_get(conn, scope_id) or {}
        canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
        if not canon_caller:
            return _t._fail("caller session_id is required to fork a scope", error_code="unauthorized")
        cm = _t._bus.member_row(conn, scope_id, canon_caller)
        c_role = str((cm or {}).get("role_profile") or "").strip().lower()
        is_auth = bool(
            canon_caller == str(scope_row.get("owner_session") or "")
            or session_id == str(scope_row.get("owner_session") or "")
            or _t._driver.is_coordinator_role(c_role)
        )
        if not is_auth:
            return _t._fail("only the scope owner or coordinator may fork a scope", error_code="unauthorized")
        from_seq = _t._int(args.get("from_seq"), 0, low=0)
        if from_seq <= 0:
            row_seq = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events WHERE scope_id = ?", (scope_id,)).fetchone()
            from_seq = int((row_seq[0] if row_seq else 0) or 0)
        steer_note = _t._text(args.get("steer_note") or args.get("summary"), "steer_note", limit=4000).strip() or None
        override_goal = _t._text(args.get("goal"), "goal", limit=8000).strip() or None
        fk_res = fk_fn(conn, scope_id, from_seq, override_goal=override_goal, steer_note=steer_note)
        if isinstance(fk_res, dict) and not fk_res.get("ok", True):
            return _t._fail(str(fk_res.get("error") or "fork failed"), scope_id=scope_id)
        _t._driver.signal_board_event()
        fk_d = {k: v for k, v in fk_res.items() if k not in ("action", "source_scope_id")} if isinstance(fk_res, dict) else {"result": fk_res}
        return _t._ok(action="fork", source_scope_id=scope_id, from_seq=from_seq, **fk_d)

    if action == "integrate":
        scope_row = _t._bus.scope_get(conn, scope_id) or {}
        canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
        if not canon_caller:
            return _t._fail("caller session_id is required to integrate worktrees", error_code="unauthorized")
        cm = _t._bus.member_row(conn, scope_id, canon_caller)
        c_role = str((cm or {}).get("role_profile") or "").strip().lower()
        is_auth = bool(
            canon_caller == str(scope_row.get("owner_session") or "")
            or session_id == str(scope_row.get("owner_session") or "")
            or _t._driver.is_coordinator_role(c_role)
        )
        if not is_auth:
            return _t._fail("only the scope owner or coordinator may integrate worktrees", error_code="unauthorized")
        # TOPO-06: a child scope has no ``project_root`` integration of its own. Its lanes already
        # merged onto the parent's integrate branch, and the parent is the only scope allowed to
        # land that tree — integrating here would mutate project_root underneath sibling lanes.
        plan_fn = getattr(_t._bus, "scope_integrate_plan", None)
        plan = plan_fn(conn, scope_id) if callable(plan_fn) else {}
        if isinstance(plan, dict) and str(plan.get("target") or "") == "parent_integrate":
            return _t._ok(
                action="integrate",
                scope_id=scope_id,
                integrated=False,
                deferred=True,
                integrate_target="parent_integrate",
                parent_scope_id=str(plan.get("parent_scope_id") or ""),
                mutates_project_root=False,
                siblings=list(plan.get("siblings") or []),
                reason=str(plan.get("reason") or ""),
                next=(
                    "Child scope: its lanes are on the parent's integrate branch. Close this scope and let "
                    "the parent (@coordinator) integrate; project_root is never written from here."
                ),
            )
        int_fn = getattr(_t._driver, "integrate_scope_worktrees", None)
        if not callable(int_fn):
            return _t._fail("integrate_scope_worktrees unavailable")
        int_res = int_fn(conn, scope_id, bus_root=_t._bus_root_for_conn(conn), project_root=_t._scope_project_root(conn, scope_id) or _t.resolve_agent_cwd())
        _t._driver.signal_board_event()
        int_d = {k: v for k, v in int_res.items() if k not in ("action", "scope_id")} if isinstance(int_res, dict) else {"result": int_res}
        return _t._ok(action="integrate", scope_id=scope_id, **int_d)

    if action in ("retire", "cancel"):
        res_rc = _t._scope_action_retire_cancel(tctx, action, scope_id, session_id=session_id, **kwargs)
        _notify_sync_state(scope_id, reason=("cancel" if action == "cancel" else "retire"))
        return res_rc

    if action == "status":
        scope = _t._bus.scope_get(conn, scope_id)
        if not scope:
            return _t._fail(f"scope {scope_id!r} not found")
        root_id = str(scope.get("root_swarm_id") or scope_id)
        budget = _t._bus.budget_check(conn, root_id, scope_id)
        steps_total = int((conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id = ?", (scope_id,)).fetchone() or [0])[0] or 0)
        members_total = int((conn.execute("SELECT COUNT(*) FROM roster WHERE scope_id = ?", (scope_id,)).fetchone() or [0])[0] or 0)
        compact_explicit = _t._parse_bool(args.get("compact"), None)
        auto_compacted = False
        if compact_explicit is None:
            compact = (members_total > 12) or (steps_total > 20)
            auto_compacted = compact
        else:
            compact = bool(compact_explicit)
        limit_explicit = args.get("limit") is not None
        status_limit = _t._int(args.get("limit"), 0, low=0) if limit_explicit else 50
        step_sql = (
            "SELECT step_id, name, role_profile, status, attempt, max_attempts, lane_key, child_session "
            "FROM steps WHERE scope_id = ? ORDER BY step_id ASC"
        )
        step_rows = (
            conn.execute(f"{step_sql} LIMIT ?", (scope_id, status_limit)).fetchall()
            if (not compact and status_limit > 0)
            else conn.execute(step_sql, (scope_id,)).fetchall()
        )
        counts = {"pending": 0, "active": 0, "waiting": 0, "done": 0, "failed": 0, "blocked": 0, "skipped": 0, "cancelled": 0}
        for _cr in conn.execute(
            "SELECT status, COUNT(*) FROM steps WHERE scope_id = ? GROUP BY status",
            (scope_id,),
        ).fetchall():
            _cst = str(_cr[0] or "pending")
            if _cst in counts:
                counts[_cst] = int(_cr[1] or 0)
        steps_out = []
        for r in step_rows:
            st = str(r["status"] or "pending")
            if not compact:
                steps_out.append({
                    "step_id": int(r["step_id"]),
                    "name": r["name"],
                    "role": r["role_profile"],
                    "status": st,
                    "attempt": int(r["attempt"] or 0),
                    "max_attempts": int(r["max_attempts"] or 3),
                })
        member_sql = (
            "SELECT role_name, role_profile, state, child_session, tip_session_id, subagent_id, owner_pid, last_seen_ts, started_ts "
            "FROM roster WHERE scope_id = ? ORDER BY started_ts DESC"
        )
        member_rows = (
            conn.execute(f"{member_sql} LIMIT ?", (scope_id, status_limit)).fetchall()
            if (not compact and status_limit > 0)
            else conn.execute(member_sql, (scope_id,)).fetchall()
        )
        member_counts = {"active": 0, "spawning": 0, "waiting": 0, "error": 0, "retired": 0}
        for _mr in conn.execute(
            "SELECT state, COUNT(*) FROM roster WHERE scope_id = ? GROUP BY state",
            (scope_id,),
        ).fetchall():
            _mst_c = str(_mr[0] or "")
            if _mst_c in member_counts:
                member_counts[_mst_c] = int(_mr[1] or 0)
        session_labels: dict[str, str] = {}
        root_sc = _t._bus.scope_get(conn, root_id) if root_id != scope_id else scope
        root_owner = str((root_sc or scope).get("owner_session") or "")
        scope_owner = str(scope.get("owner_session") or "")
        if root_owner:
            session_labels[root_owner] = "primary"
        if scope_owner and scope_owner != root_owner:
            session_labels[scope_owner] = "coordinator"
        members = []
        now = time.time()
        cur_pid = os.getpid()
        pid_alive_fn = getattr(_t._bus, "_pid_is_alive", None)
        orphaned_count = 0
        for r in member_rows:
            mst = str(r["state"] or "")
            rn = str(r["role_name"] or "")
            cs = str(r["child_session"] or "")
            tip = str(r["tip_session_id"] or "")
            sub_id = str(r["subagent_id"] or "")
            if rn and cs:
                session_labels[cs] = rn
            if rn and tip:
                session_labels[tip] = rn
            is_live_rt = False
            if cs and hasattr(_t._driver, "_is_live_in_runtime"):
                with contextlib.suppress(Exception):
                    is_live_rt, _ = _t._driver._is_live_in_runtime(scope_id, cs, sub_id)
            opid = int(r["owner_pid"] or 0)
            pid_dead = bool(
                opid > 0
                and opid != cur_pid
                and callable(pid_alive_fn)
                and not pid_alive_fn(opid)
            )
            last_seen = float(r["last_seen_ts"] if r["last_seen_ts"] is not None else (r["started_ts"] or 0.0))
            if mst in ("retired", "dormant"):
                rt_liveness = "parked"
                is_orphan = False
            elif pid_dead and mst in ("active", "spawning"):
                rt_liveness = "orphaned_pid"
                is_orphan = True
            elif is_live_rt:
                rt_liveness = "live"
                is_orphan = False
            elif mst in ("active", "spawning") and last_seen > 0.0 and (now - last_seen) > 45.0:
                rt_liveness = "stale"
                is_orphan = True
            else:
                rt_liveness = "parked"
                is_orphan = False
            if is_orphan:
                orphaned_count += 1
            if not compact:
                members.append({
                    "name": rn,
                    "role": r["role_profile"],
                    "state": mst,
                    "runtime_liveness": rt_liveness,
                    "orphaned": is_orphan,
                })
        # D1: never report an empty claim list while claim rows exist. Live leases sort first;
        # expired ones stay visible (live=false) instead of silently vanishing from status.
        claim_rows = conn.execute(
            "SELECT item, holder_session, lease_gen, expires_ts, ts FROM claims "
            "WHERE scope_id = ? ORDER BY CASE WHEN expires_ts > ? THEN 0 ELSE 1 END, ts DESC",
            (scope_id, now),
        ).fetchall()
        claims = [] if compact else [
            {
                "item": r["item"],
                "holder": session_labels.get(str(r["holder_session"] or ""), (r["holder_session"] or "")[-8:]),
                "expires_in": max(0, int(r["expires_ts"] - now)),
                "live": bool(float(r["expires_ts"] or 0) > now),
            }
            for r in claim_rows
        ]
        child_scopes = [
            {"scope_id": r["scope_id"], "state": r["state"]}
            for r in conn.execute(
                "SELECT scope_id, state FROM scopes WHERE parent_scope_id = ? ORDER BY created_ts ASC",
                (scope_id,),
            ).fetchall()
        ]
        raw_head = _t._bus.head_seq(conn, scope_id) if hasattr(_t._bus, "head_seq") else 0
        va_raw = _t._driver._json_loads(scope.get("vision_anchor_json"), {})
        lp_raw = _t._driver._json_loads(scope.get("loop_spec_json"), {})
        goal_str = str(va_raw.get("goal") or "") if isinstance(va_raw, dict) else str(va_raw or "")
        verdict_rows = conn.execute(
            "SELECT id, step_id, producer_session, body, meta_json FROM artifacts "
            "WHERE scope_id = ? AND type = 'verdict' ORDER BY id DESC LIMIT 100",
            (scope_id,),
        ).fetchall()
        structured_verdicts: list[dict[str, Any]] = []
        if not compact:
            for vr in verdict_rows:
                vm = _t._driver._json_loads(vr["meta_json"], {})
                prod_s = str(vr["producer_session"] or "")
                sv_entry: dict[str, Any] = {
                    "artifact_id": int(vr["id"]),
                    "step_id": int(vr["step_id"] or 0),
                    "judge": session_labels.get(prod_s, prod_s[-8:] if len(prod_s) > 8 else prod_s),
                    "verdict": str(vm.get("verdict") or ""),
                }
                for fk in ("verdict_data", "checks", "structured_output", "artifacts_produced"):
                    if vm.get(fk):
                        sv_entry[fk] = vm[fk]
                structured_verdicts.append(sv_entry)

        payload: dict[str, Any] = {
            "scope_id": scope_id,
            "root_swarm_id": root_id,
            "parent_scope_id": scope.get("parent_scope_id"),
            "depth": int(scope.get("depth") or 0),
            "state": scope.get("state") or "open",
            "suspended": bool(isinstance(lp_raw, dict) and lp_raw.get("suspended")),
            "interaction_mode": _scope_interaction_settings(scope, args=args).get("interaction_mode", "pyramid"),
            "proactive_suggestions": _scope_interaction_settings(scope, args=args).get("proactive_suggestions", "off"),
            "budget_summary": _build_scope_budget_summary(scope, conn=conn),
            "pause_summary": _compute_scope_pause_summary(conn, scope_id, scope),
            "head_seq": _t._driver._root_board_head(conn, root_id, scope_id, raw_head),
            "goal_preview": _t._driver._clip(goal_str, 320),
            **({"vision_anchor": va_raw} if _t._parse_bool(args.get("include_vision"), False) else {}),
            "budget": budget,
            "counts": counts,
            "steps_total": steps_total,
            "member_counts": member_counts,
            "members_total": members_total,
            "orphaned": orphaned_count > 0,
            "orphaned_count": orphaned_count,
            "child_scopes": child_scopes,
        }
        profile_record = _scope_profile_record(conn, scope_id)
        if profile_record:
            payload["profile"] = profile_record
        if compact:
            payload["compact"] = True
            if auto_compacted:
                payload["auto_compacted"] = True
                payload["next"] = "Auto-compacted large scope (>12 members or >20 steps); pass compact=False for full lists."
            payload["claims_count"] = len(claim_rows)
            payload["verdicts_count"] = len(verdict_rows)
        else:
            payload["steps"] = steps_out
            payload["members"] = members
            payload["claims"] = claims
            if status_limit > 0 and (steps_total > len(steps_out) or members_total > len(members)):
                payload["truncated"] = True
                payload["limit"] = status_limit
            if structured_verdicts:
                payload["structured_verdicts"] = structured_verdicts
        inc_ch_raw = args.get("include_claim_history")
        inc_ch = _t._parse_bool(inc_ch_raw, None)
        if (inc_ch is True) or (inc_ch is None and not compact):
            ch_fn = getattr(_t._bus, "claim_history_list", None)
            if callable(ch_fn):
                with contextlib.suppress(Exception):
                    ch_rows = list(ch_fn(conn, scope_id, limit=50 if inc_ch is True else 15) or [])
                    if ch_rows or inc_ch is True:
                        payload["claim_history"] = ch_rows
        if _t._parse_bool(args.get("include_messages"), False):
            msg_lim = min(status_limit, 200) if (limit_explicit and status_limit > 0) else 50
            try:
                msgs = conn.execute(
                    "SELECT id, COALESCE(NULLIF(board_seq, 0), id) AS bseq, "
                    "sender_session, sender_name, to_session, kind, channel, body FROM messages "
                    "WHERE scope_id = ? ORDER BY id DESC LIMIT ?",
                    (scope_id, msg_lim),
                ).fetchall()
            except Exception:
                msgs = conn.execute(
                    "SELECT id, id AS bseq, sender_session, sender_name, to_session, kind, channel, body "
                    "FROM messages WHERE scope_id = ? ORDER BY id DESC LIMIT ?",
                    (scope_id, msg_lim),
                ).fetchall()

            def _lbl(sess: str, raw_name: str = "") -> str:
                if sess and sess in session_labels:
                    return session_labels[sess]
                rn = (raw_name or "").strip()
                if rn and (not sess or rn != sess[-8:]):
                    return rn
                return sess[-8:] if sess else rn

            payload["messages"] = [
                {
                    "seq": int(m["bseq"]),
                    "id": int(m["bseq"]),
                    "db_id": int(m["id"]),
                    "board_seq": int(m["bseq"]),
                    "from": _lbl(str(m["sender_session"] or ""), str(m["sender_name"] or "")),
                    **({"to": _lbl(str(m["to_session"] or ""))} if m["to_session"] else {}),
                    "kind": m["kind"],
                    "channel": m["channel"],
                    "preview": _t._driver._clip(str(m["body"] or ""), 320),
                }
                for m in reversed(msgs)
            ]
        cp_sum_fn = getattr(_t._bus, "campaign_pending_summary", None)
        if callable(cp_sum_fn):
            with contextlib.suppress(Exception):
                cp_sum = cp_sum_fn(conn, scope_id)
                if isinstance(cp_sum, dict) and int(cp_sum.get("pending_backlog_count") or 0) > 0:
                    payload["campaign_pending_backlog"] = cp_sum
                    payload["next_action"] = str(cp_sum.get("next_action") or "hive_scope(action='campaign_next_epoch')")
        return _t._ok(**payload)

    if action == "ack_root_changes":
        return _scope_action_ack_root_changes(tctx, action, scope_id, session_id=session_id, **kwargs)

    if action == "close":
        # TOPO-07: a parked step is non-terminal but invisible to the close gate's own status
        # scan, so a close must refuse by name instead of closing over a lane the coordinator
        # explicitly postponed.
        paused_fn = getattr(_t._bus, "paused_step_ids", None)
        paused_ids = list(paused_fn(conn, scope_id) or []) if callable(paused_fn) else []
        if paused_ids and not _t._parse_bool(args.get("force"), False):
            return _t._fail(
                f"scope {scope_id!r} has paused step(s) {paused_ids}",
                error_code="paused_steps",
                scope_id=scope_id,
                paused_step_ids=paused_ids,
                next=(
                    "Resume them with hive_task(action='resume_step', task=#{id}) / "
                    "hive_scope(action='resume'), or pass force=True to abandon them."
                ),
            )
        res_raw = _t._scope_action_close(
            tctx,
            scope_id,
            session_id=session_id,
            **{k: v for k, v in kwargs.items() if k not in ("tctx", "action", "scope_id", "session_id")},
        )
        _scope_sync_catalog_verified(conn, res_raw)
        _cancel_scope_resumption_retries(res_raw, scope_id)
        _notify_sync_state(scope_id, reason="closed")
        return _cap_scope_response_json(res_raw, action="close", scope_id=scope_id)

    if action == "reopen":
        res_raw = _t._scope_action_reopen(
            tctx,
            scope_id,
            session_id=session_id,
            **{k: v for k, v in kwargs.items() if k not in ("tctx", "action", "scope_id", "session_id")},
        )
        _clear_scope_user_stopped(scope_id)
        with contextlib.suppress(Exception):
            parsed_ro = json.loads(res_raw) if isinstance(res_raw, str) else {}
            if isinstance(parsed_ro, dict) and parsed_ro.get("ok"):
                patch_ro = getattr(_t._bus, "scope_patch_loop_spec", None)
                if callable(patch_ro):
                    patch_ro(conn, scope_id, {"user_stopped": False, "suspended": False})
        _scope_sync_catalog_reopen(conn, res_raw, session_id=session_id)
        _cancel_scope_resumption_retries(res_raw, scope_id)
        _notify_sync_state(scope_id, reason="resume")
        return res_raw

    if action in ("budget", "limits", "set_limits", "unfreeze", "config", "plugin_config", "inspect", "step_control", "member_control"):
        _ctl_kw = {k: v for k, v in kwargs.items() if k not in ("tctx", "action", "scope_id", "session_id")}
        return _scope_action_sovereign_control(tctx, action, scope_id, session_id=session_id, **_ctl_kw)

    return _t._fail(
        "action must be one of: status, list, retire, cancel, open, launch, resize, close, reopen, "
        "suspend, resume, fork, integrate, budget, limits, set_limits, unfreeze, config, plugin_config, "
        "inspect, step_control, member_control, campaign_open, campaign_status, campaign_next_epoch, "
        "campaign_pause, campaign_resume, backlog_add, backlog_list, audit_verify, approvals_list, "
        "approval_resolve, ack_root_changes, history, inspect_archive, capabilities"
    )


def _hooks_config_module() -> Any:
    pkg_name = (__package__ or "").rpartition(".")[0]
    with contextlib.suppress(Exception):
        return importlib.import_module("._hooks.config", package=pkg_name) if pkg_name else importlib.import_module("_hooks.config")
    return None


def _telemetry_shared_module() -> Any:
    pkg_name = (__package__ or "").rpartition(".")[0]
    with contextlib.suppress(Exception):
        return importlib.import_module("._board.telemetry_shared", package=pkg_name) if pkg_name else importlib.import_module("_board.telemetry_shared")
    return None


_TRANSIENT_INTERRUPT_REASONS: frozenset[str] = frozenset({
    "interrupted_during_api_call",
    "api_error",
    "timeout",
    "timed_out",
    "rate_limit",
    "connection_error",
    "stream_drop",
    "network_error",
    "overloaded",
})


def _is_transient_interrupt_reason(reason: Any) -> bool:
    """Canonical ZS-W1 Lock 2 classifier — delegates to ``_bus.is_transient_interrupt_reason``."""
    bus_fn = getattr(_t._bus, "is_transient_interrupt_reason", None)
    if callable(bus_fn):
        with contextlib.suppress(Exception):
            return bool(bus_fn(reason))
    low = str(reason or "").strip().lower()
    if not low:
        return False
    return low in _TRANSIENT_INTERRUPT_REASONS or low.startswith("interrupted_during_")


def _compute_scope_pause_summary(conn: Any, scope_id: str, scope_row: Any = None) -> dict[str, Any]:
    """Canonical ``pause_summary`` via ``_bus.compute_scope_stop_summary`` (Contract 1) with clean fallback."""
    bus_fn = getattr(_t._bus, "compute_scope_stop_summary", None)
    if callable(bus_fn) and conn is not None and scope_id:
        with contextlib.suppress(Exception):
            res = bus_fn(conn, scope_id)
            if isinstance(res, dict) and "kind" in res:
                return res
    sc = dict(scope_row or {}) if isinstance(scope_row, dict) else {}
    lp = _t._driver._json_loads(sc.get("loop_spec_json"), {})
    if not isinstance(lp, dict):
        lp = {}
    st = str(sc.get("state") or "open").strip().lower()
    suspended = bool(lp.get("suspended"))
    user_stopped = bool(lp.get("user_stopped"))
    _uop_fn = getattr(_t._bus, "is_user_owned_pause", None)
    _bus_user_owned = bool(_uop_fn(lp)) if callable(_uop_fn) else None
    reason = str(lp.get("suspend_reason") or lp.get("user_stopped_reason") or "").strip()
    transient = _is_transient_interrupt_reason(reason)
    now = time.time()
    since_ts = float(lp.get("suspended_ts") or sc.get("closed_ts") or 0.0)
    if st in ("cancelled", "canceled"):
        kind = "cancelled"
        reason_code = reason or "cancelled"
        actor = str(lp.get("closed_by") or lp.get("suspended_by") or "user")
        user_owned = True
    elif st == "closed":
        kind = "closed"
        reason_code = reason or "closed"
        actor = str(lp.get("closed_by") or "")
        user_owned = False
    elif suspended and transient:
        kind = "paused_provider"
        reason_code = "transient_interrupt"
        actor = "system"
        user_owned = False
    elif suspended and (_bus_user_owned if _bus_user_owned is not None else user_stopped):
        kind = "paused_user"
        reason_code = reason or "user_pause"
        actor = str(lp.get("suspended_by") or "user")
        user_owned = True
    elif suspended:
        kind = "paused_system"
        reason_code = reason or "paused_system"
        actor = str(lp.get("suspended_by") or "system")
        user_owned = False
    else:
        kind = "running"
        reason_code = "running"
        actor = ""
        user_owned = False
    stopped_steps: list[dict[str, Any]] = []
    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            for sr in conn.execute(
                "SELECT step_id, name, role_profile, status, work_packet_json, escalation_json FROM steps "
                "WHERE scope_id = ? AND status IN ('failed', 'blocked', 'paused', 'stopped', 'cancelled', 'canceled', 'waiting') "
                "ORDER BY step_id ASC LIMIT 200",
                (scope_id,),
            ).fetchall():
                pkt_s = _t._driver._json_loads(sr["work_packet_json"], {})
                esc_s = _t._driver._json_loads(sr["escalation_json"], {})
                if isinstance(pkt_s, dict) and (pkt_s.get("superseded_by_step_id") or pkt_s.get("superseded_by")):
                    continue
                if isinstance(pkt_s, dict) and pkt_s.get("auto_placeholder"):
                    continue
                st_cur = str(sr["status"] or "").strip().lower()
                is_frozen_wait = st_cur == "waiting" and bool(isinstance(esc_s, dict) and esc_s.get("frozen"))
                if st_cur == "waiting" and not is_frozen_wait:
                    continue
                s_reason = ""
                if isinstance(pkt_s, dict):
                    s_reason = str(
                        pkt_s.get("stop_reason") or pkt_s.get("exit_reason") or pkt_s.get("blocked_reason")
                        or pkt_s.get("last_failure") or pkt_s.get("last_error") or pkt_s.get("cancel_reason")
                        or pkt_s.get("pause_reason") or ""
                    ).strip()
                if not s_reason and isinstance(esc_s, dict):
                    s_reason = str(
                        esc_s.get("reason") or esc_s.get("summary") or esc_s.get("message")
                        or esc_s.get("detail") or esc_s.get("question") or ""
                    ).strip()
                stopped_steps.append({
                    "step_id": int(sr["step_id"]),
                    "name": str(sr["name"] or ""),
                    "role": str(sr["role_profile"] or ""),
                    "status": "frozen" if is_frozen_wait else st_cur,
                    "reason": " ".join(s_reason.split())[:200],
                })
    return {
        "kind": kind,
        "reason_code": reason_code,
        "reason": reason,
        "actor": actor,
        "since_ts": since_ts,
        "age_s": round(max(0.0, now - since_ts), 1) if since_ts > 0 else 0.0,
        "primary_unlocked": bool(lp.get("primary_unlocked") or suspended),
        "triggered_by_rule": "",
        "primary_notified": bool(lp.get("primary_notified")),
        "user_owned": user_owned,
        "stopped_steps": stopped_steps,
        "resume_hint": (
            "Call hive_scope(action='resume') or hive_scope(action='unfreeze', resume=True) to continue."
            if suspended
            else ""
        ),
    }


def _extract_runtime_limits(eff_cfg: dict[str, Any]) -> dict[str, Any]:
    """Surface active turn/probe/maker/oracle caps (0 = unlimited) in ``inspect``."""
    keys = (
        "verifier_green_max_tool_calls",
        "verifier_red_max_tool_calls",
        "maker_soft_tool_call_reminder",
        "maker_hard_max_tool_calls",
        "max_step_turns",
        "auto_oracle_run_cap",
        "child_response_max_tokens",
        "preflight_cap_ms",
        "budget_freeze_action",
        "max_scope_tokens_default",
        "scope_max_uncached_tokens_default",
        "max_cost_usd_default",
    )
    out: dict[str, Any] = {}
    for k in keys:
        if k in eff_cfg:
            out[k] = eff_cfg[k]
    return out


def _merge_live_telemetry_usage(conn: Any, scope_row: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    """Merge live ``collect_room_telemetry`` token split into ``budget_summary`` (Contract 2 / TP8-01)."""
    if conn is None or not isinstance(summary, dict):
        return summary
    scope_id = str(scope_row.get("scope_id") or "").strip()
    root_id = str(scope_row.get("root_swarm_id") or scope_id).strip()
    if not scope_id:
        return summary
    ts_mod = _telemetry_shared_module()
    collect_fn = getattr(ts_mod, "collect_room_telemetry", None) if ts_mod is not None else None
    if not callable(collect_fn):
        return summary
    state_conn = None
    try:
        pkg_name = (__package__ or "").rpartition(".")[0]
        compat = importlib.import_module("._host.sdk_compat", package=pkg_name) if pkg_name else importlib.import_module("_host.sdk_compat")
        db_path_fn = getattr(compat, "state_db_path", None)
        reader_fn = getattr(compat, "state_reader", None)
        if callable(reader_fn):
            with contextlib.suppress(Exception):
                s_path = db_path_fn() if callable(db_path_fn) else None
                state_conn = reader_fn(s_path)
    except Exception:
        state_conn = None
    try:
        room_t = collect_fn(conn, state_conn, root_id, scope_ids=[scope_id]) or {}
    except Exception:
        return summary
    finally:
        if state_conn is not None:
            with contextlib.suppress(Exception):
                state_conn.close()
    if not isinstance(room_t, dict):
        return summary
    by_scope_map = room_t.get("by_scope") if isinstance(room_t.get("by_scope"), dict) else {}
    sc_t = by_scope_map.get(scope_id) if isinstance(by_scope_map.get(scope_id), dict) else {}
    tot = sc_t or (room_t.get("totals") if isinstance(room_t.get("totals"), dict) else room_t)
    live_in = int(tot.get("pure") if "pure" in tot else (tot.get("input_tokens") or tot.get("uncached_tokens") or 0))
    live_cr = int(tot.get("cached") if "cached" in tot else (tot.get("cache_read_tokens") or 0))
    live_cw = int(tot.get("cacheWrite") if "cacheWrite" in tot else (tot.get("cache_write_tokens") or 0))
    live_out = int(tot.get("out") if "out" in tot else (tot.get("output_tokens") or 0))
    live_rs = int(tot.get("reasoning") if "reasoning" in tot else (tot.get("reasoning_tokens") or 0))
    live_all = int(tot.get("total_tokens") or tot.get("tokens") or (live_in + live_cr + live_cw + live_out + live_rs))
    scope_costs = room_t.get("scope_costs") if isinstance(room_t.get("scope_costs"), dict) else {}
    scope_statuses = room_t.get("scope_cost_statuses") if isinstance(room_t.get("scope_cost_statuses"), dict) else {}
    live_cost = float(tot.get("cost_usd") or tot.get("cost") or scope_costs.get(scope_id) or 0.0)
    merge_cs_fn = getattr(ts_mod, "merge_cost_status", None) if ts_mod is not None else None

    def _merge_cs(*vals: Any) -> str:
        if callable(merge_cs_fn):
            return str(merge_cs_fn(*vals))
        best = "unknown"
        for v in vals:
            s = str(v or "").strip().lower()
            if s in ("priced", "reported"):
                return "priced"
            if s in ("estimated", "api_equiv_estimated"):
                best = "estimated"
        return best

    raw_live_cs = scope_statuses.get(scope_id) or tot.get("cost_status") or ""
    live_cost_status = _merge_cs(raw_live_cs) if raw_live_cs else "unknown"
    usage = dict(summary.get("usage") or {})
    if live_all > int(usage.get("tokens") or 0) or live_cr > int(usage.get("cache_read_tokens") or 0):
        usage["tokens"] = max(int(usage.get("tokens") or 0), live_all)
        usage["cache_read_tokens"] = max(int(usage.get("cache_read_tokens") or 0), live_cr)
        usage["cache_write_tokens"] = max(int(usage.get("cache_write_tokens") or 0), live_cw)
        usage["reasoning_tokens"] = max(int(usage.get("reasoning_tokens") or 0), live_rs)
        usage["uncached_tokens"] = max(int(usage.get("uncached_tokens") or 0), live_in + live_out)
    else:
        usage.setdefault("cache_write_tokens", live_cw)
        usage.setdefault("reasoning_tokens", live_rs)
    if live_cost > float(usage.get("cost_usd") or 0.0):
        usage["cost_usd"] = live_cost
    cur_cs = _merge_cs(usage.get("cost_status"))
    final_cost = float(usage.get("cost_usd") or 0.0)
    usage["cost_status"] = _merge_cs(cur_cs, live_cost_status) if final_cost > 0.0 else "unknown"
    merged = dict(summary)
    merged["usage"] = usage
    merged["cost_status"] = usage["cost_status"]
    return merged


def _build_scope_budget_summary(scope_row: Any, *, conn: Any = None) -> dict[str, Any]:
    """Canonical ``budget_summary`` matching ``03_primary_control_plane_spec.md`` §3 + live telemetry merge."""
    sc = dict(scope_row or {}) if isinstance(scope_row, dict) else {}
    bus_fn = getattr(_t._bus, "build_budget_summary", None)
    if callable(bus_fn):
        with contextlib.suppress(Exception):
            res = bus_fn(sc)
            if isinstance(res, dict) and "unlimited" in res:
                if str(res.get("cost_status") or "").lower() == "reported":
                    res["cost_status"] = "priced"
                if isinstance(res.get("usage"), dict) and str(res["usage"].get("cost_status") or "").lower() == "reported":
                    res["usage"]["cost_status"] = "priced"
                return _merge_live_telemetry_usage(conn, sc, res)
    raw_bj = _t._driver._json_loads(sc.get("budget_json"), {})
    bj = raw_bj if isinstance(raw_bj, dict) else {}
    raw_lim = bj.get("limits") if isinstance(bj.get("limits"), dict) else {}
    raw_use = bj.get("usage") if isinstance(bj.get("usage"), dict) else {}
    limits = {
        "max_tokens": int(raw_lim.get("max_tokens") or 0),
        "max_uncached_tokens": int(raw_lim.get("max_uncached_tokens") or 0),
        "max_cost_usd": float(raw_lim.get("max_cost_usd") or 0.0),
        "max_wall_seconds": int(raw_lim.get("max_wall_seconds") or 0),
        "max_files_changed": int(raw_lim.get("max_files_changed") or 0),
    }
    usage = {
        "tokens": int(raw_use.get("tokens") or 0),
        "uncached_tokens": int(raw_use.get("uncached_tokens") or 0),
        "cache_read_tokens": int(raw_use.get("cache_read_tokens") or 0),
        "cost_usd": float(raw_use.get("cost_usd") or 0.0),
        "cost_status": (
            (
                "priced"
                if str(raw_use.get("cost_status") or "").strip().lower() in ("priced", "reported")
                else (
                    "estimated"
                    if str(raw_use.get("cost_status") or "").strip().lower() in ("estimated", "api_equiv_estimated")
                    else "unknown"
                )
            )
            if float(raw_use.get("cost_usd") or 0.0) > 0
            else "unknown"
        ),
        "wall_seconds": float(raw_use.get("wall_seconds") or 0.0),
        "files_changed": int(raw_use.get("files_changed") or 0),
    }
    ratios: list[tuple[str, float]] = []
    if limits["max_tokens"] > 0:
        ratios.append(("max_tokens", usage["tokens"] / limits["max_tokens"]))
    if limits["max_uncached_tokens"] > 0:
        ratios.append(("max_uncached_tokens", usage["uncached_tokens"] / limits["max_uncached_tokens"]))
    if limits["max_cost_usd"] > 0:
        ratios.append(("max_cost_usd", usage["cost_usd"] / limits["max_cost_usd"]))
    if limits["max_wall_seconds"] > 0:
        ratios.append(("max_wall_seconds", usage["wall_seconds"] / limits["max_wall_seconds"]))
    if limits["max_files_changed"] > 0:
        ratios.append(("max_files_changed", usage["files_changed"] / limits["max_files_changed"]))
    unlimited = len(ratios) == 0
    binding_limit = ""
    pct_used: float | None = None
    if ratios:
        binding_limit, max_r = max(ratios, key=lambda x: x[1])
        pct_used = round(max_r * 100.0, 2)
    status = str(bj.get("status") or "ok")
    if unlimited and status in ("warn_80", "freeze_100"):
        status = "ok"
    return {
        "unlimited": unlimited,
        "status": status,
        "limits": limits,
        "usage": usage,
        "pct_used": pct_used,
        "binding_limit": binding_limit,
        "source": str(bj.get("limit_source") or bj.get("source") or ("none" if unlimited else "explicit")),
        "reserve_locked": bool(bj.get("reserve_locked")),
        "freeze_reason": str(bj.get("freeze_reason") or ""),
        "freeze_action": str(bj.get("freeze_action") or "pause_workers"),
    }


def _update_scope_limits_fallback(
    conn: Any,
    scope_id: str,
    patch: dict[str, Any],
    *,
    clear_all: bool = False,
    raise_multiplier: float | None = None,
    unfreeze: bool = True,
) -> dict[str, Any]:
    """Direct transactional fallback matching ``_bus.budget_update_scope_limits``."""
    scope = _t._bus.scope_get(conn, scope_id) or {}
    raw_bj = _t._driver._json_loads(scope.get("budget_json"), {})
    bj = dict(raw_bj) if isinstance(raw_bj, dict) else {}
    lim = dict(bj.get("limits") or {}) if isinstance(bj.get("limits"), dict) else {}
    if clear_all:
        for k in ("max_tokens", "max_uncached_tokens", "max_cost_usd", "max_wall_seconds", "max_files_changed", "max_errors", "max_wakes_per_member", "max_step_turns", "max_attempts"):
            lim[k] = 0
        bj["limit_source"] = "unlimited"
    else:
        if raise_multiplier is not None and raise_multiplier > 0:
            for k in ("max_tokens", "max_uncached_tokens", "max_cost_usd", "max_wall_seconds", "max_files_changed"):
                cur_v = float(lim.get(k) or 0)
                if cur_v > 0:
                    lim[k] = round(cur_v * raise_multiplier, 4) if k == "max_cost_usd" else int(math.ceil(cur_v * raise_multiplier))
            bj["limit_source"] = "raised"
        for k, v in (patch or {}).items():
            if k == "freeze_action":
                bj["freeze_action"] = str(v)
            else:
                lim[k] = v
                bj["limit_source"] = "explicit"
    bj["limits"] = lim
    if unfreeze:
        bj["status"] = "ok"
        bj["reserve_locked"] = False
        bj["freeze_reason"] = ""
    bj["budget_updated_ts"] = time.time()
    _t._driver._db_write(
        conn,
        lambda: conn.execute(
            "UPDATE scopes SET budget_json = ? WHERE scope_id = ?",
            (json.dumps(bj, ensure_ascii=False), scope_id),
        ),
    )
    return _build_scope_budget_summary(_t._bus.scope_get(conn, scope_id) or {})


def _scope_action_sovereign_control(
    tctx: _ToolCtx,
    action: str,
    scope_id: str,
    *,
    session_id: str = "",
    **kwargs: Any,
) -> str:
    """Primary-only Sovereign Control Plane (zero worker/judge escalation per EL-02)."""
    args, conn, ctx = tctx.args, tctx.conn, tctx.ctx
    # 1. Runtime plugin config (works even without an active scope!).
    if action in ("config", "plugin_config"):
        if session_id and conn is not None:
            allowed_owners: set[str] = set()
            if scope_id:
                sc_cfg = _t._bus.scope_get(conn, scope_id) or {}
                root_id_cfg = str(sc_cfg.get("root_swarm_id") or scope_id)
                root_cfg = _t._bus.scope_get(conn, root_id_cfg) if root_id_cfg != scope_id else sc_cfg
                canon_c = _t._canonical_session(conn, scope_id, session_id) or session_id
                allowed_owners = {
                    str(sc_cfg.get("owner_session") or ""),
                    str((root_cfg or {}).get("owner_session") or ""),
                } - {""}
                if allowed_owners and canon_c not in allowed_owners:
                    return _t._fail(
                        "Only Primary (the owner session) may read or modify runtime plugin config.",
                        error_code="unauthorized",
                    )
            if not allowed_owners:
                is_roster_member = False
                with contextlib.suppress(Exception):
                    r_row = conn.execute(
                        "SELECT 1 FROM roster WHERE child_session = ? LIMIT 1",
                        (session_id,),
                    ).fetchone()
                    is_roster_member = r_row is not None
                if not is_roster_member:
                    with contextlib.suppress(Exception):
                        r_row2 = conn.execute(
                            "SELECT 1 FROM roster WHERE tip_session_id = ? LIMIT 1",
                            (session_id,),
                        ).fetchone()
                        is_roster_member = r_row2 is not None
                if is_roster_member:
                    return _t._fail(
                        "Only Primary (the owner session) may read or modify runtime plugin config.",
                        error_code="unauthorized",
                    )
        hc = _hooks_config_module()
        if hc is None:
            return _t._fail("runtime config module unavailable", error_code="unsupported")
        op = _t._text(args.get("op"), "op", limit=32).strip().lower() or "get"
        if op == "get":
            snap_fn = getattr(hc, "get_runtime_config_snapshot", None)
            if not callable(snap_fn):
                return _t._fail("runtime config snapshot unavailable", error_code="unsupported")
            snap = dict(snap_fn() or {})
            return _t._ok(action=action, op="get", **snap)
        if op == "set":
            key = _t._text(args.get("key"), "key", limit=128).strip()
            if not key or "value" not in args:
                return _t._fail("key and value are required for config op='set'", error_code="missing_param")
            set_fn = getattr(hc, "set_runtime_config_override", None)
            if not callable(set_fn):
                return _t._fail("runtime config override unavailable", error_code="unsupported")
            res = dict(set_fn(key, args.get("value")) or {})
            if not res.get("ok", True):
                return _t._fail(str(res.get("error") or "config override rejected"), error_code="invalid_param")
            return _t._ok(action=action, op="set", **{k: v for k, v in res.items() if k != "ok"})
        if op == "reset":
            key = _t._text(args.get("key"), "key", limit=128).strip() or None
            rst_fn = getattr(hc, "reset_runtime_config_override", None)
            if not callable(rst_fn):
                return _t._fail("runtime config reset unavailable", error_code="unsupported")
            res = dict(rst_fn(key) or {})
            if not res.get("ok", True):
                return _t._fail(str(res.get("error") or "config reset failed"), error_code="invalid_param")
            return _t._ok(action=action, op="reset", **{k: v for k, v in res.items() if k != "ok"})
        return _t._fail("config op must be one of: get, set, reset", error_code="invalid_param")

    if not scope_id:
        return _t._fail("no active scope for this session", error_code="no_scope")
    scope = _t._bus.scope_get(conn, scope_id)
    if not scope:
        return _t._fail(f"scope {scope_id!r} not found", error_code="not_found")
    canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
    root_id = str(scope.get("root_swarm_id") or scope_id)
    root_scope = _t._bus.scope_get(conn, root_id) if root_id != scope_id else scope
    root_owner = str((root_scope or scope).get("owner_session") or "")
    scope_owner = str(scope.get("owner_session") or "")
    is_root_owner = bool(root_owner and (canon_caller == root_owner or session_id == root_owner))
    is_owner = bool(
        is_root_owner
        or (scope_owner and (canon_caller == scope_owner or session_id == scope_owner))
    )
    caller_member = _t._bus.member_row(conn, scope_id, canon_caller) if canon_caller else None
    if caller_member is None and session_id and session_id != canon_caller:
        caller_member = _t._bus.member_row(conn, scope_id, session_id)
    caller_role = str((caller_member or {}).get("role_profile") or "").strip().lower()
    caller_state = str((caller_member or {}).get("state") or "").strip().lower()
    mgr_fn = getattr(_t._bus, "is_scope_manager", None)
    if callable(mgr_fn):
        is_active_scope_coord = bool(
            not is_owner and mgr_fn(conn, scope_id, session_id, canon_caller=canon_caller, scope_row=scope)
        )
    else:
        is_active_scope_coord = bool(
            caller_member is not None
            and caller_state != "retired"
            and _t._driver.is_coordinator_role(caller_role)
        )

    # 2. Read-only budget summary (owner + coordinator can view; workers redirected).
    if action in ("budget", "limits"):
        summary = _build_scope_budget_summary(scope, conn=conn)
        seats: list[dict[str, Any]] = []
        with contextlib.suppress(Exception):
            for mr in conn.execute(
                "SELECT role_name, role_profile, state, budget_json FROM roster WHERE scope_id = ? LIMIT 100",
                (scope_id,),
            ).fetchall():
                mbj = _t._driver._json_loads(mr["budget_json"], {})
                seats.append(
                    {
                        "name": str(mr["role_name"] or ""),
                        "role": str(mr["role_profile"] or ""),
                        "state": str(mr["state"] or ""),
                        "budget": mbj if isinstance(mbj, dict) else {},
                    }
                )
        return _t._ok(action="budget", scope_id=scope_id, budget_summary=summary, seats=seats)

    # 3. Full live diagnostics in 1 call (owner + active @coordinator read-only; workers denied per EL-02).
    if action == "inspect":
        if not (is_owner or is_active_scope_coord):
            return _t._fail(
                "Only Primary or @coordinator may run hive_scope(action='inspect').",
                error_code="unauthorized",
            )
        budget_summary = _build_scope_budget_summary(scope, conn=conn)
        pause_summary = _compute_scope_pause_summary(conn, scope_id, scope)
        steps_diag: list[dict[str, Any]] = []
        raw_steps_diag: list[dict[str, Any]] = []
        with contextlib.suppress(Exception):
            for sr in conn.execute(
                "SELECT step_id, name, role_profile, status, attempt, child_session, depends_on_json, work_packet_json FROM steps WHERE scope_id = ? ORDER BY step_id ASC LIMIT 200",
                (scope_id,),
            ).fetchall():
                d_row = dict(sr)
                raw_steps_diag.append(d_row)
                spkt = _t._driver._json_loads(sr["work_packet_json"], {})
                st_last_err = str((spkt or {}).get("last_spawn_error") or "") if isinstance(spkt, dict) else ""
                step_entry: dict[str, Any] = {
                    "step_id": int(sr["step_id"]),
                    "name": str(sr["name"] or ""),
                    "role": str(sr["role_profile"] or ""),
                    "status": str(sr["status"] or ""),
                    "attempt": int(sr["attempt"] or 0),
                    "assigned": bool(str(sr["child_session"] or "").strip()),
                    "auto_placeholder": bool(isinstance(spkt, dict) and spkt.get("auto_placeholder")),
                }
                if st_last_err:
                    step_entry["last_spawn_error"] = st_last_err
                steps_diag.append(step_entry)
        member_budget: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            root_id_diag = str(scope.get("root_swarm_id") or scope_id)
            snap_fn = getattr(_t._bus, "_budget_snapshot", None)
            if callable(snap_fn):
                member_budget = dict(snap_fn(conn, root_id_diag, scope_id) or {})
            elif callable(getattr(_t._bus, "budget_check", None)):
                member_budget = dict(_t._bus.budget_check(conn, root_id_diag, scope_id) or {})
        ready_but_blocked_by: dict[str, list[str]] = {}
        if raw_steps_diag:
            smap_diag = {int(r["step_id"]): str(r.get("status") or "pending").lower() for r in raw_steps_diag}
            for r in raw_steps_diag:
                if smap_diag[int(r["step_id"])] != "pending" or str(r.get("child_session") or "").strip():
                    continue
                if not _t._driver._deps_satisfied_compat(r, smap_diag):
                    continue
                reasons: list[str] = []
                if member_budget and member_budget.get("ok") is False:
                    reasons.append(f"member_budget ({member_budget.get('tree_live')}/{member_budget.get('tree_cap')})")
                spkt_r = _t._driver._json_loads(r.get("work_packet_json"), {})
                se = str((spkt_r or {}).get("last_spawn_error") or "") if isinstance(spkt_r, dict) else ""
                if se:
                    reasons.append(f"spawn_error: {se[:160]}")
                if reasons:
                    ready_but_blocked_by[str(int(r["step_id"]))] = reasons
        members_diag: list[dict[str, Any]] = []
        with contextlib.suppress(Exception):
            for mr in conn.execute(
                "SELECT role_name, role_profile, state, pending_wake, orphaned FROM roster WHERE scope_id = ? LIMIT 200",
                (scope_id,),
            ).fetchall():
                members_diag.append(
                    {
                        "name": str(mr["role_name"] or ""),
                        "role": str(mr["role_profile"] or ""),
                        "state": str(mr["state"] or ""),
                        "pending_wake": bool(mr["pending_wake"]),
                        "orphaned": bool(mr["orphaned"]),
                    }
                )
        claims_diag: list[dict[str, Any]] = []
        with contextlib.suppress(Exception):
            for cr in conn.execute(
                "SELECT item, holder_session, status FROM claims WHERE scope_id = ? AND status = 'active' LIMIT 200",
                (scope_id,),
            ).fetchall():
                claims_diag.append({"item": str(cr["item"] or ""), "holder": str(cr["holder_session"] or "")})
        oracle_doc = _t._driver._json_loads(scope.get("oracle_manifest_json"), {})
        oracle_root = str(((oracle_doc or {}).get("toolchain") or {}).get("project_root") or "") if isinstance(oracle_doc, dict) else ""
        hc = _hooks_config_module()
        eff_cfg = {}
        if hc is not None and callable(getattr(hc, "get_runtime_config_snapshot", None)):
            with contextlib.suppress(Exception):
                eff_cfg = dict((hc.get_runtime_config_snapshot() or {}).get("values") or {})
        lp_diag = _t._driver._json_loads(scope.get("loop_spec_json"), {})
        profile_record = _scope_profile_record(conn, scope_id)
        eff_cfg_out = dict(eff_cfg)
        if "profile" in eff_cfg_out:
            eff_cfg_out["default_profile"] = eff_cfg_out.pop("profile")
        last_spawn_error = str(lp_diag.get("last_spawn_error") or "") if isinstance(lp_diag, dict) else ""
        return _t._ok(
            action="inspect",
            scope_id=scope_id,
            state=str(scope.get("state") or "open"),
            suspended=bool(isinstance(lp_diag, dict) and lp_diag.get("suspended")),
            scope_profile=str(profile_record.get("profile") or ""),
            profile_source=str(profile_record.get("source") or ""),
            **({"profile": profile_record} if profile_record else {}),
            member_budget=member_budget,
            **({"last_spawn_error": last_spawn_error} if last_spawn_error else {}),
            **({"ready_but_blocked_by": ready_but_blocked_by} if ready_but_blocked_by else {}),
            pause_summary=pause_summary,
            budget_summary=budget_summary,
            runtime_limits=_extract_runtime_limits(eff_cfg),
            steps=steps_diag,
            members=members_diag,
            active_claims=claims_diag,
            oracle_project_root=oracle_root,
            watchdog_muted=bool(scope.get("watchdog_muted")),
            effective_config=eff_cfg_out,
        )

    # 4. set_limits / unfreeze — strictly Primary (root owner)-only (never @coordinator or workers).
    if action in ("set_limits", "unfreeze"):
        if not is_root_owner:
            return _t._fail(
                f"Only Primary (the owner session) may run hive_scope(action={action!r}).",
                error_code="unauthorized",
            )
        is_unfreeze = action == "unfreeze"
        clear_all = bool(
            _t._parse_bool(args.get("clear_all"), False)
            or _t._parse_bool(args.get("unlimited"), False)
            or _t._parse_bool(args.get("clear_limits"), False)
        )
        raw_mult = args.get("raise_multiplier")
        raise_mult: float | None = None
        if raw_mult not in (None, ""):
            try:
                mval = float(raw_mult)
                if math.isfinite(mval) and mval > 0:
                    raise_mult = mval
            except (TypeError, ValueError):
                return _t._fail("raise_multiplier must be a positive number", error_code="invalid_param")
        patch: dict[str, Any] = {}
        for lk in ("max_tokens", "max_uncached_tokens", "max_wall_seconds", "max_files_changed", "max_errors", "max_wakes_per_member", "max_step_turns", "max_attempts"):
            if lk in args and args.get(lk) is not None:
                patch[lk] = _t._int(args.get(lk), 0, low=0, strict=True, field=lk)
        if "max_cost_usd" in args and args.get("max_cost_usd") is not None:
            try:
                cval = float(args.get("max_cost_usd"))
                if not math.isfinite(cval) or cval < 0:
                    raise ValueError("must be >= 0")
                patch["max_cost_usd"] = cval
            except (TypeError, ValueError) as exc:
                return _t._fail(f"max_cost_usd invalid: {exc}", error_code="invalid_param")
        if "freeze_action" in args and args.get("freeze_action") is not None:
            fa = _t._text(args.get("freeze_action"), "freeze_action", limit=32).strip().lower()
            if fa not in ("warn", "pause_workers", "pause_all"):
                return _t._fail("freeze_action must be one of: warn, pause_workers, pause_all", error_code="invalid_param")
            patch["freeze_action"] = fa
        sc_state = str(scope.get("state") or "").strip().lower()
        is_terminal = sc_state in ("closed", "closing", "cancelled", "canceled") or bool(scope.get("closed_ts"))
        want_resume = bool(_t._parse_bool(args.get("resume"), is_unfreeze))
        if is_terminal and (is_unfreeze or want_resume):
            return _t._fail(
                f"Cannot {'unfreeze' if is_unfreeze else 'resume'} terminal scope {scope_id!r} (state={sc_state or 'closed'}).",
                error_code="scope_terminal",
            )
        bus_upd = getattr(_t._bus, "budget_update_scope_limits", None)
        if callable(bus_upd):
            upd_res = bus_upd(conn, scope_id, patch, clear_all=clear_all, raise_multiplier=raise_mult, unfreeze=True)
            budget_summary = upd_res.get("budget_summary") if isinstance(upd_res, dict) and isinstance(upd_res.get("budget_summary"), dict) else _build_scope_budget_summary(_t._bus.scope_get(conn, scope_id) or {})
        else:
            budget_summary = _update_scope_limits_fallback(conn, scope_id, patch, clear_all=clear_all, raise_multiplier=raise_mult, unfreeze=True)
        # Synchronously clear ALL RAM freeze flags + suspended flag when resuming!
        _t._clear_scope_budget_freeze_ram(scope_id)
        if want_resume:
            patch_lp = getattr(_t._bus, "scope_patch_loop_spec", None)
            if callable(patch_lp):
                with contextlib.suppress(Exception):
                    patch_lp(conn, scope_id, {"suspended": False, "primary_unlocked": False})
            pkg = _t._plugin_module()
            susp_hook = getattr(pkg, "set_scope_suspended", None) if pkg is not None else None
            if callable(susp_hook):
                with contextlib.suppress(Exception):
                    susp_hook(scope_id, False)
            resume_fn = getattr(_t._bus, "scope_resume", None)
            if callable(resume_fn):
                with contextlib.suppress(Exception):
                    resume_fn(conn, scope_id, reason="unfreeze/set_limits", actor_session=canon_caller, mark_spec=False)
        _t._driver.signal_board_event()
        return _t._ok(
            action=action,
            scope_id=scope_id,
            unfrozen=True,
            resumed=want_resume,
            budget_summary=budget_summary,
        )

    # 5. step_control — Primary (owner) OR active @coordinator/@lead within this scope (peer workers & cross-scope denied).
    if action == "step_control":
        if not (is_owner or is_active_scope_coord):
            return _t._fail(
                "Only Primary (owner) or an active @coordinator/@lead for this scope may run hive_scope(action='step_control').",
                error_code="unauthorized",
            )
        step_id = _t._int(args.get("step_id"), 0, low=0)
        op_raw = _t._text(args.get("op"), "op", limit=32).strip().lower()
        op = {"requeue": "reset", "unfreeze": "unblock"}.get(op_raw, op_raw)
        if step_id <= 0 or op not in ("skip", "cancel", "reset_attempts", "unblock", "reset", "retry", "pause", "resume", "dispatch"):
            return _t._fail(
                "step_id (>0) and op (skip|cancel|reset_attempts|unblock|unfreeze|reset|requeue|retry|pause|resume|dispatch) are required",
                error_code="invalid_param",
            )
        st_row = _t._driver._step_fetch(conn, scope_id, step_id)
        if not st_row:
            return _t._fail(f"step #{step_id} not found in scope {scope_id!r}", error_code="not_found")
        actor_lbl = "primary" if is_owner else str((caller_member or {}).get("role_name") or "coordinator")
        reason = _t._text(args.get("reason"), "reason", limit=500).strip() or f"{actor_lbl} step_control:{op}"
        bus_sc = getattr(_t._bus, "step_control", None)
        if callable(bus_sc):
            sc_res = bus_sc(conn, scope_id, step_id, op, reason=reason, actor=canon_caller or "owner")
            if isinstance(sc_res, dict) and sc_res.get("ok") is False:
                return _t._fail(
                    str(sc_res.get("error") or f"step_control({op}) failed"),
                    error_code=str(sc_res.get("error_code") or "invalid_param"),
                    scope_id=scope_id,
                    step_id=step_id,
                )
            dispatch_out: dict[str, Any] = {}
            if op == "dispatch":
                ctx_req = kwargs.get("ctx") or _t.get_ctx()
                spawn_auto = getattr(_t._driver, "_spawn_step_with_auto_retire", None)
                spawn_plain = getattr(_t._driver, "spawn_step", None)
                if callable(spawn_auto):
                    dispatch_out = spawn_auto(ctx_req, conn, scope_id, step_id)
                elif callable(spawn_plain):
                    try:
                        dispatch_out = spawn_plain(ctx_req, conn, scope_id, step_id)
                    except Exception as exc:
                        dispatch_out = {"ok": False, "error": str(exc)}
            _t._driver.signal_board_event()
            updated = _t._driver._step_fetch(conn, scope_id, step_id) or {}
            extra_dispatch: dict[str, Any] = {}
            if op == "dispatch":
                extra_dispatch["dispatch_requested"] = True
                if isinstance(dispatch_out, dict):
                    extra_dispatch["dispatched"] = bool(dispatch_out.get("ok"))
                    if dispatch_out.get("error"):
                        extra_dispatch["spawn_error"] = str(dispatch_out["error"])[:400]
            return _t._ok(
                action="step_control",
                scope_id=scope_id,
                step_id=step_id,
                op=op,
                status=str(updated.get("status") or (sc_res or {}).get("status") or ""),
                attempt=int((sc_res or {}).get("attempt") if isinstance(sc_res, dict) and "attempt" in sc_res else (updated.get("attempt") or 0)),
                **extra_dispatch,
            )
        if op == "skip":
            _t._driver._db_write(conn, lambda: conn.execute("UPDATE steps SET status = 'skipped' WHERE scope_id = ? AND step_id = ?", (scope_id, step_id)))
        elif op == "cancel":
            spkt = _t._driver._json_loads(st_row.get("work_packet_json"), {})
            if not isinstance(spkt, dict):
                spkt = {}
            spkt["cancelled"] = True
            spkt["cancel_reason"] = reason
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE steps SET status = 'cancelled', work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
                    (json.dumps(spkt, ensure_ascii=False), scope_id, step_id),
                ),
            )
        elif op == "reset_attempts":
            esc_raw = st_row.get("escalation_json")
            esc_obj = _t._driver._json_loads(esc_raw, {})
            new_esc = str(esc_raw or "")
            now_ra = time.time()
            if isinstance(esc_obj, dict) and (esc_obj.get("frozen") or esc_obj.get("freeze_reason") or esc_obj.get("state") == "open"):
                smid = int(esc_obj.get("msg_id") or 0)
                if smid > 0:
                    _t._driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?),"
                            " resolved_by=CASE WHEN resolved_by='' THEN 'step_control:reset_attempts' ELSE resolved_by END"
                            " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL"
                            " AND COALESCE(lower(audience), '')!='human'",
                            (now_ra, scope_id, smid),
                        ),
                    )
                esc_obj.pop("frozen", None)
                esc_obj.pop("freeze_reason", None)
                esc_obj.update({"state": "resolved", "resolved_by": "step_control:reset_attempts", "resolved_ts": now_ra, "updated_ts": now_ra})
                new_esc = json.dumps(esc_obj, ensure_ascii=False)
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE steps SET attempt = 0, escalation_json = ? WHERE scope_id = ? AND step_id = ?",
                    (new_esc, scope_id, step_id),
                ),
            )
        elif op in ("unblock", "reset", "retry", "resume"):
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE steps SET status = 'pending', ended_ts = NULL WHERE scope_id = ? AND step_id = ?",
                    (scope_id, step_id),
                ),
            )
        elif op == "pause":
            _t._driver._db_write(conn, lambda: conn.execute("UPDATE steps SET status = 'paused' WHERE scope_id = ? AND step_id = ?", (scope_id, step_id)))
        _t._driver.signal_board_event()
        updated = _t._driver._step_fetch(conn, scope_id, step_id) or {}
        return _t._ok(
            action="step_control",
            scope_id=scope_id,
            step_id=step_id,
            op=op,
            status=str(updated.get("status") or ""),
            attempt=int(updated.get("attempt") or 0),
        )

    # 6. member_control — Primary (owner) OR active @coordinator/@lead within this scope (peer workers strictly denied).
    if action == "member_control":
        if not (is_owner or is_active_scope_coord):
            return _t._fail(
                "Only Primary (owner) or an active @coordinator/@lead for this scope may run hive_scope(action='member_control').",
                error_code="unauthorized",
            )
        member_ref = _t._text(args.get("member") or args.get("target"), "member", limit=128).strip().lstrip("@")
        op = _t._text(args.get("op"), "op", limit=32).strip().lower()
        if not member_ref or op not in ("pause", "resume", "retire", "nudge"):
            return _t._fail(
                "member and op (pause|resume|retire|nudge) are required",
                error_code="invalid_param",
            )
        m_row = conn.execute(
            "SELECT child_session, role_name, state FROM roster WHERE scope_id = ? AND (child_session = ? OR lower(role_name) = lower(?)) LIMIT 1",
            (scope_id, member_ref, member_ref),
        ).fetchone()
        if m_row is None:
            return _t._fail(f"member {member_ref!r} not found in scope {scope_id!r}", error_code="not_found")
        cs = str(m_row["child_session"])
        mname = str(m_row["role_name"] or cs)
        transitioned_step_ids: list[int] = []
        if op == "pause":
            _t._driver._db_write(conn, lambda: conn.execute("UPDATE roster SET state = 'standby' WHERE scope_id = ? AND child_session = ?", (scope_id, cs)))
        elif op == "resume":
            _t._driver._db_write(conn, lambda: conn.execute("UPDATE roster SET state = 'waiting' WHERE scope_id = ? AND child_session = ?", (scope_id, cs)))
        elif op == "retire":
            force_ret = bool(_t._parse_bool(args.get("force"), False))
            requeue_ret = bool(_t._parse_bool(args.get("requeue_steps"), False))
            reason_ret = _t._text(args.get("reason") or args.get("message"), "reason", limit=500).strip() or "retired via member_control"
            open_fn = getattr(_t._bus, "member_open_steps", None)
            open_steps = list(open_fn(conn, scope_id, cs) or []) if callable(open_fn) else []
            if open_steps and not force_ret:
                first_sid = int(open_steps[0]["step_id"])
                step_desc = ", ".join(
                    f"#{s['step_id']} ({s.get('name') or 'step'}: {'frozen' if s.get('frozen') else s.get('status')})"
                    for s in open_steps[:8]
                )
                return _t._fail(
                    f"Cannot retire @{mname}: seat still owns {len(open_steps)} open/frozen step(s): {step_desc}. "
                    f"Resolve them first via hive_scope(action='step_control', scope_id={scope_id!r}, step_id={first_sid}, "
                    f"op='skip'|'cancel'|'reset'|'unblock'), or pass force=True to retire and cleanly transition/release those steps.",
                    error_code="member_has_open_steps",
                    scope_id=scope_id,
                    target=mname,
                    open_steps=open_steps,
                    open_step_ids=[int(s["step_id"]) for s in open_steps],
                    next=(
                        f"Call hive_scope(action='step_control', scope_id={scope_id!r}, step_id={first_sid}, op='skip') "
                        f"or hive_scope(action='member_control', scope_id={scope_id!r}, member={mname!r}, op='retire', force=True)."
                    ),
                )
            with contextlib.suppress(Exception):
                cancel_fn = getattr(_t._driver, "cancel_active_runner", None)
                if callable(cancel_fn):
                    cancel_fn(scope_id, cs, reason=reason_ret)
            ret_fn = getattr(_t._bus, "roster_retire", None)
            if callable(ret_fn):
                ret_kw: dict[str, Any] = {"summary": reason_ret}
                if _t._BUS_CAPS.has(ret_fn, "step_disposition"):
                    ret_kw["step_disposition"] = "requeue" if requeue_ret else "skip"
                ret_fn(conn, scope_id, cs, **ret_kw)
                transitioned_step_ids = [int(s["step_id"]) for s in open_steps if int(s.get("step_id") or 0) > 0]
            else:
                _t._driver._db_write(conn, lambda: conn.execute("UPDATE roster SET state = 'retired' WHERE scope_id = ? AND child_session = ?", (scope_id, cs)))
        elif op == "nudge":
            msg = _t._text(args.get("message") or args.get("reason"), "message", limit=2000).strip() or "Primary status check: continue your task or submit."
            wake_fn = getattr(_t._driver, "wake_member", None)
            if callable(wake_fn):
                with contextlib.suppress(Exception):
                    wake_fn(ctx, conn, scope_id, mname, reason="primary_nudge", message=msg)
        _t._driver.signal_board_event()
        return _t._ok(
            action="member_control",
            scope_id=scope_id,
            member=mname,
            op=op,
            **({"transitioned_step_ids": transitioned_step_ids} if transitioned_step_ids else {}),
        )

    return _t._fail(f"unsupported control action {action!r}", error_code="invalid_param")

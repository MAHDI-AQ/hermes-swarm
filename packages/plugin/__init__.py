"""hermes-swarm: thin root facade, tool/hook/command registration, and runtime wiring.

Delegates dynamically via ``_RuntimeFacade`` (PEP 562 ``__getattr__`` + monkeypatch-safe
``__setattr__``/``__delattr__``) to:
  - ``runtime_state`` (facade over ``_hooks/{state,config,db_conn,session_maps,activity,db_queries,telemetry_store}``)
  - ``intent_guard`` (facade over ``_guard/{paths,js_scan,shell_lex,python_ast,storage_paths,primary_gates}``)
  - ``hooks`` (facade over ``_hooks/{opt_in,tier3_oracle,telemetry_budget,post_tool,pre_tool,pre_llm,lifecycle}``)
  - ``commands`` (``/swarm``, ``/swarm-status``, ``/swarm-goal``, ``/swarm-pause``, ``/swarm-resume``, ``/swarm-replay``)
"""

from __future__ import annotations

import atexit
import inspect
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

if __package__:
    from . import bus as _bus
    from . import commands as _commands
    from . import event_hub as _event_hub
    from . import hooks as _hooks
    from . import intent_guard as _intent_guard
    from . import policies as _policies
    from . import runtime_state as _runtime_state
    from . import schemas as _schemas
    from . import tools as _tools
    from ._hooks import facade as _facade
    from ._hooks import middleware as _middleware
else:
    _dir_s = str(Path(__file__).resolve().parent)
    if _dir_s not in sys.path:
        sys.path.insert(0, _dir_s)
    import bus as _bus  # type: ignore[no-redef]
    import commands as _commands  # type: ignore[no-redef]
    import event_hub as _event_hub  # type: ignore[no-redef]
    import hooks as _hooks  # type: ignore[no-redef]
    import intent_guard as _intent_guard  # type: ignore[no-redef]
    import policies as _policies  # type: ignore[no-redef]
    import runtime_state as _runtime_state  # type: ignore[no-redef]
    import schemas as _schemas  # type: ignore[no-redef]
    import tools as _tools  # type: ignore[no-redef]
    from _hooks import facade as _facade  # type: ignore[no-redef]
    from _hooks import middleware as _middleware  # type: ignore[no-redef]

_rs = _runtime_state


def _register_lane_session_env(ctx: Any) -> dict[str, Any]:
    """Declare the lane env to the host so every tool child of a lane carries its marker.

    v28 Wave 28.1B: this replaces the process-wide ``subprocess.Popen.__init__`` patch. The
    resolver is a bounded dict lookup pair (``session -> lane`` and ``conversation -> lane``),
    so the host may call it on every ``terminal``/``execute_code`` without measurable cost.
    Never declares a reserved ``HERMES_*`` name and never raises.
    """
    out: dict[str, Any] = {"registered": False, "names": [], "reason": ""}
    reg = getattr(ctx, "register_session_env", None)
    if not callable(reg):
        out["reason"] = "host has no register_session_env"
        return out
    ld = _rs._loop_driver()
    resolver = getattr(ld, "lane_env_resolver", None) if ld is not None else None
    names = tuple(getattr(ld, "LANE_ENV_NAMES", ()) or ()) if ld is not None else ()
    if not callable(resolver) or not names:
        out["reason"] = "runner facade has no lane env resolver"
        return out
    out["names"] = list(names)
    try:
        reg(list(names), resolver)
        out["registered"] = True
        return out
    except TypeError:
        pass
    except Exception as exc:
        out["reason"] = f"{type(exc).__name__}: {exc}"
        return out
    try:
        kwargs = _supported_kwargs(reg, {"names": list(names), "resolver": resolver})
        reg(**kwargs)
        out["registered"] = True
    except Exception as exc:
        out["reason"] = f"{type(exc).__name__}: {exc}"
    return out


def _register_tool_request_middleware(ctx: Any) -> dict[str, Any]:
    """Register the Wave 28.18B ``tool_request`` middleware (pre-guardrail rewrites)."""
    out: dict[str, Any] = {"registered": False, "reason": ""}
    reg = getattr(ctx, "register_middleware", None)
    if not callable(reg):
        out["reason"] = "host has no register_middleware"
        return out
    callback = _middleware._on_tool_request
    try:
        reg("tool_request", callback)
        out["registered"] = True
        return out
    except TypeError:
        pass
    except Exception as exc:
        out["reason"] = f"{type(exc).__name__}: {exc}"
        return out
    try:
        kwargs = _supported_kwargs(reg, {"kind": "tool_request", "callback": callback, "fn": callback})
        if kwargs:
            reg(**kwargs)
            out["registered"] = True
        else:
            out["reason"] = "register_middleware accepts no tool_request signature"
    except Exception as exc:
        out["reason"] = f"{type(exc).__name__}: {exc}"
    return out


def _with_binding_cleanup(hook_name: str, handler: Any, cleanup: Any) -> Any:
    """Wrap a session-lifecycle hook so the handler runs first and bindings are always dropped."""

    def _hook(**kwargs: Any) -> None:
        try:
            if callable(handler):
                handler(**kwargs)
        finally:
            try:
                cleanup(**kwargs)
            except Exception:
                pass

    _hook.__name__ = f"_swarm_{hook_name}"
    _hook.__doc__ = f"hermes-swarm wrapper: {hook_name} plus conversation/lane binding cleanup."
    return _hook


def _drop_bindings_for_events(*, session_id: str = "", old_session_id: str = "", conversation_id: str = "", **_: Any) -> None:
    """Session reset/finalize cleanup: conversation room bindings and lane env for these ids."""
    ids = [s for s in (session_id, old_session_id) if str(s or "").strip()]
    if not ids and not str(conversation_id or "").strip():
        return
    try:
        _rs._forget_session_bindings(*ids, conversation_id=str(conversation_id or ""))
    except Exception:
        pass


def _parse_skill_frontmatter(skill_path: Path) -> tuple[str, dict[str, Any]]:
    """Parse YAML frontmatter from SKILL.md without PyYAML; returns (description, frontmatter_dict)."""
    try:
        raw = skill_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return "", {}
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return "", {}
    fm: dict[str, Any] = {}
    end_idx: int | None = None
    cur_key, fold_mode, buf = "", "", []

    def _flush_block() -> None:
        nonlocal cur_key, fold_mode, buf
        if cur_key and buf:
            joiner = "\n" if fold_mode.startswith("|") else " "
            fm[cur_key] = joiner.join(part.strip() for part in buf if part.strip()).strip()
        cur_key, fold_mode, buf = "", "", []

    for idx in range(1, len(lines)):
        line = lines[idx]
        if line.strip() == "---":
            end_idx = idx
            break
        if cur_key:
            if line[:1] in (" ", "\t") or not line.strip():
                buf.append(line)
                continue
            _flush_block()
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not m:
            continue
        k, v = m.group(1).strip(), m.group(2).strip()
        if v in (">", ">-", "|", "|-"):
            cur_key, fold_mode, buf = k, v, []
        else:
            if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
                v = v[1:-1]
            fm[k] = v
    if end_idx is None:
        return "", {}
    _flush_block()
    return str(fm.get("description") or "").strip(), fm


def _supported_kwargs(fn: Any, candidates: Mapping[str, Any]) -> dict[str, Any]:
    """Return only the kwargs ``fn`` can accept (``**kwargs`` means all of them).

    Host APIs evolve; a plugin must degrade to the minimal call instead of
    raising ``TypeError`` and aborting load on an older Hermes.
    """
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(candidates)
    return {name: value for name, value in candidates.items() if name in params}


# Cold-chat token diet (v27 FRIC-01): only the single cold entry door stays a direct tool;
# the other eight hive_* schemas defer behind the host's tool bridge (swarmed children still
# receive direct hive_* schemas from the host, and an armed Primary reaches them by name).
EAGER_HIVE_TOOL_NAMES = frozenset({"hive_scope"})

_BUS_PARTITION_DB = "swarm.db"


def _cold_boot_has_bus_state() -> bool:
    """True when on-disk swarm state exists, so boot reconciliation can find something.

    A cold, non-swarm chat must not pay a SQLite open for nothing: with no partition DB at
    ``<bus root>/sessions/*/swarm.db`` there is no scope to reconcile and no watchdog to arm.
    An explicit DB override (single-DB mode, tests) keeps the previous behaviour untouched.
    """
    try:
        if _rs._explicit_db_override():
            return True
    except Exception:
        return True
    try:
        if not _rs._is_default_open():
            # A test/live host swapped the connection opener: reconcile as before.
            return True
    except Exception:
        return True
    try:
        root_fn = getattr(_bus, "swarm_bus_root", None)
        root = Path(str(root_fn())) if callable(root_fn) else None
    except Exception:
        return True
    if root is None:
        return True
    try:
        with os.scandir(root / "sessions") as entries:
            return any(
                entry.is_dir() and os.path.isfile(os.path.join(entry.path, _BUS_PARTITION_DB))
                for entry in entries
            )
    except OSError:
        return False


def register(ctx: Any) -> None:
    """Register the 9 hive_* tools, 20 lifecycle/gate hooks, prompt section, provider, slash commands, skills, and teardown."""
    rt = _rs._rt
    _rs.set_plugin_ctx(ctx)
    _rs._install_relay_noise_filter()
    ld = _rs._loop_driver()
    reset_fn = getattr(ld, "reset_runtime_for_start", None) if ld is not None else None
    if callable(reset_fn):
        try:
            reset_fn()
        except Exception as exc:
            _rs.logger.debug("hermes-swarm reset_runtime_for_start skipped: %s", exc)
    _rs._cancel_all_settle_timers()
    for lock, container in (
        (_rs._BOOT_LOCK, _rs._BOOT_RECONCILED_DBS),
        (_rs._REPLAY_LOCK, _rs._REPLAY_COOLDOWN),
        (_rs._NON_SWARM_LOCK, _rs._NON_SWARM_SEEN),
        (_rs._BROWSER_URLS_LOCK, _rs._SCOPE_BROWSER_URLS),
        (_rs._COLD_FAST_LOCK, _rs._KNOWN_COLD_SESSIONS),
        (_hooks._PENDING_APPROVAL_LOCK, _hooks._PENDING_INTERACTIVE_APPROVALS),
        (_rs._OPT_IN_LOCK, _rs._BUDGET_FROZEN_SCOPES),
    ):
        with lock:
            container.clear()
    if hasattr(_tools, "set_ctx"):
        _tools.set_ctx(ctx)
    _rs._apply_config(ctx)
    # v28 Wave 28.1B: lane env for every tool child, instead of a process-wide Popen patch.
    try:
        _session_env = _register_lane_session_env(ctx)
        if not _session_env.get("registered"):
            _rs.logger.debug("hermes-swarm lane session env not registered: %s", _session_env.get("reason"))
    except Exception as exc:
        _rs.logger.debug("hermes-swarm lane session env registration skipped: %s", exc)
    boot_has_state = _cold_boot_has_bus_state()
    reconciled_n = _rs._reconcile_on_boot() if boot_has_state else 0
    try:
        wd = _rs._watchdog()
        if wd is not None:
            set_ctx_fn = getattr(wd, "set_plugin_ctx", None)
            if callable(set_ctx_fn):
                set_ctx_fn(ctx)
            has_open = False
            override = _rs._explicit_db_override()
            if override:
                has_open = _rs._has_open_scopes_ro(override)
            elif boot_has_state:
                active_fn = getattr(_bus, "lineage_active_roots", None)
                if callable(active_fn):
                    try:
                        has_open = bool(active_fn(state="open", base_db_path=_rs._db_path()))
                    except Exception:
                        has_open = False
            if has_open:
                ensure_fn = getattr(wd, "ensure_started", None)
                if callable(ensure_fn):
                    ensure_fn(ctx)
                if reconciled_n > 0:
                    nudge_fn = getattr(wd, "nudge_wakeup", None)
                    if callable(nudge_fn):
                        nudge_fn()
    except Exception as exc:
        _rs.logger.debug("hermes-swarm watchdog boot wiring skipped: %s", exc)

    if hasattr(ctx, "on_unload") and callable(ctx.on_unload):
        try:
            ctx.on_unload(_rs._shutdown_runtime)
        except Exception as exc:
            _rs.logger.debug("hermes-swarm on_unload registration skipped: %s", exc)
    if not rt.atexit_registered:
        atexit.register(_rs._shutdown_runtime)
        rt.atexit_registered = True

    # Wave 28.18B: tool_request middleware — pre-guardrail path virtualization + role-as-tool
    # repair + outbox staging, with every rewrite audited in middleware_trace.
    try:
        mw_reg = _register_tool_request_middleware(ctx)
        if not mw_reg.get("registered"):
            _rs.logger.debug("hermes-swarm tool_request middleware not registered: %s", mw_reg.get("reason"))
    except Exception as exc:
        _rs.logger.debug("hermes-swarm tool_request middleware registration skipped: %s", exc)

    toolset_schemas_map = getattr(_schemas, "TOOLSET_SCHEMAS", None)
    if isinstance(toolset_schemas_map, Mapping) and toolset_schemas_map:
        toolset_groups = tuple(
            (ts, toolset_schemas_map.get(ts) or ())
            for ts in (_rs.TOOLSET_LEAF, _rs.TOOLSET_COLLAB, _rs.TOOLSET_MANAGE)
        )
    else:
        toolset_groups = (
            (_rs.TOOLSET_LEAF, getattr(_schemas, "LEAF_SCHEMAS", ())),
            (_rs.TOOLSET_COLLAB, getattr(_schemas, "COLLAB_SCHEMAS", ())),
            (_rs.TOOLSET_MANAGE, getattr(_schemas, "MANAGE_SCHEMAS", ())),
        )
    try:
        supports_defer = "defer" in inspect.signature(ctx.register_tool).parameters
    except (TypeError, ValueError):
        supports_defer = False
    _hooks._set_host_tool_defer_support(supports_defer)
    seen_tools: set[str] = set()
    for toolset_name, schema_group in toolset_groups:
        for schema in schema_group:
            name = str(schema.get("name") or "")
            if name not in _rs.PUBLIC_HIVE_TOOL_NAMES or name in seen_tools:
                continue
            handler = getattr(_tools, name, None)
            if handler is None:
                _rs.logger.warning("hermes-swarm tool handler missing for %s; skipping registration", name)
                continue
            seen_tools.add(name)
            reg_kw: dict[str, Any] = {"name": name, "toolset": toolset_name, "schema": schema, "handler": handler}
            if supports_defer and name in EAGER_HIVE_TOOL_NAMES:
                # Cold-chat diet (v27 FRIC-01): keep only the cold entry door eager; the other
                # eight schemas stay deferrable so a non-swarm chat never pays for them.
                reg_kw["defer"] = "never"
            ctx.register_tool(**reg_kw)

    if hasattr(ctx, "register_system_prompt_section"):
        section_reg = ctx.register_system_prompt_section
        sections: list[tuple[str, Any, int]] = [("hermes-swarm", _hooks._system_prompt_section, 1200)]
        if not supports_defer:
            # Stock hosts defer plugin tools by default; tell Primary to reach hive_* in one direct hop.
            sections.append(("hermes-swarm-host-defer", _hooks._deferred_hive_tool_section, 400))
        for section_id, section_fn, section_chars in sections:
            section_kw = _supported_kwargs(section_reg, {"position": "after_memory", "max_chars": section_chars})
            try:
                section_reg(section_id, section_fn, **section_kw)
            except Exception as exc:
                _rs.logger.warning("hermes-swarm prompt section %s registration skipped: %s", section_id, exc)
    # v28 Wave 28.2B: advanced-delegation owns delegation routing; the legacy swarm
    # DelegationProvider is opt-in only (``delegation_provider_opt_in: true``).
    try:
        if bool(_rs.get_runtime_config().get("delegation_provider_opt_in")):
            _hooks._register_delegation_provider(ctx)
    except Exception as exc:
        _rs.logger.debug("hermes-swarm DelegationProvider gate skipped: %s", exc)

    for hook_name, fn in (
        ("subagent_start", _hooks._on_subagent_start), ("subagent_stop", _hooks._on_subagent_stop),
        ("pre_tool_call", _hooks._on_pre_tool_call), ("transform_terminal_output", _hooks._on_transform_terminal_output),
        ("post_tool_call", _hooks._on_post_tool_call), ("pre_verify", _hooks._on_pre_verify),
        ("pre_llm_call", _hooks._on_pre_llm_call), ("post_llm_call", _hooks._on_post_llm_call),
        ("pre_api_request", _hooks._on_pre_api_request), ("post_api_request", _hooks._on_post_api_request),
        ("api_request_error", _hooks._on_api_request_error), ("post_compaction", _hooks._on_post_compaction),
        ("on_session_end", _hooks._on_session_end), ("agent_loop_stopped", _hooks._on_agent_loop_stopped),
        ("on_interim_message", _hooks._on_interim_message),
        ("pre_approval_request", _hooks._on_pre_approval_request), ("post_approval_response", _hooks._on_post_approval_response),
    ):
        ctx.register_hook(hook_name, fn)

    # v28 Wave 28.1B: conversation-room and lane-env bindings must not outlive the session that
    # owns them. Reset iterates the host's handler first, then the cleanup; delete and finalize
    # are the same cleanup behind the host's own event (skipped cleanly on a host without them).
    for hook_name, cleanup in (
        ("on_session_reset", _drop_bindings_for_events),
        ("on_session_delete", getattr(_rs, "_on_session_delete", None)),
        ("on_session_finalize", getattr(_rs, "_on_session_finalize", None)),
    ):
        if not callable(cleanup):
            continue
        fn = cleanup
        if hook_name in {"on_session_reset"}:
            fn = _with_binding_cleanup(hook_name, _hooks._on_session_reset, cleanup)
        try:
            ctx.register_hook(hook_name, fn)
        except Exception as exc:
            _rs.logger.debug("hermes-swarm %s hook registration skipped: %s", hook_name, exc)

    for cmd_name, cmd_fn, desc, arg_mode in (
        ("swarm", _commands._make_swarm_launch_handler(ctx), "Start a swarm for a goal in this chat: /swarm <goal>. Also /swarm status | pause | resume | stop.", "text"),
        ("swarm-status", _commands._make_swarm_handler(ctx), "Long spelling of /swarm status; also accepts a swarm id (advanced).", "text"),
        ("swarm-goal", _commands._make_swarm_goal_handler(ctx), "Open a long-running multi-stage campaign for a goal (advanced).", "text"),
        ("swarm-pause", _commands._make_swarm_campaign_ctl_handler(ctx, "campaign_pause", "paused"), "Pause the active campaign after the current step (advanced; /swarm pause pauses the whole swarm).", "none"),
        ("swarm-resume", _commands._make_swarm_campaign_ctl_handler(ctx, "campaign_resume", "resumed"), "Resume a paused campaign (advanced; /swarm resume resumes the swarm).", "none"),
        ("swarm-replay", _commands._make_swarm_replay_handler(ctx), "Replay swarm state at a sequence number (advanced).", "text"),
    ):
        # Wave 28.6B: the six swarm slash commands answer while a turn is running without
        # touching it; Hermes hosts accept ``busy_policy="dispatch"`` on register_command.
        busy_policy = getattr(cmd_fn, "busy_policy", None) or getattr(
            _commands, "SWARM_COMMAND_BUSY_POLICY", {}
        ).get(cmd_name)
        candidates: dict[str, Any] = {"description": desc, "argument_mode": arg_mode}
        if busy_policy:
            candidates["busy_policy"] = busy_policy
        cmd_kw = _supported_kwargs(ctx.register_command, candidates)
        try:
            ctx.register_command(cmd_name, cmd_fn, **cmd_kw)
        except Exception as exc:
            _rs.logger.warning("hermes-swarm command %s registration skipped: %s", cmd_name, exc)

    skills_dir = Path(__file__).parent / "skills"
    try:
        reg_skill_params = inspect.signature(ctx.register_skill).parameters
    except Exception:
        reg_skill_params = {}
    supports_skill_meta = (
        ("description" in reg_skill_params and "frontmatter" in reg_skill_params)
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in reg_skill_params.values())
    )
    # Read-only namespaced skills: the host qualifies a bare plugin skill name as
    # ``<plugin_name>:<name>`` (hermes-swarm:swarm / hermes-swarm:swarm-cooperation) and serves
    # the SKILL.md from this read-only plugin path; nothing is copied into $HERMES_HOME/skills.
    # The 10 reference cards live beside the skill and load on demand via skill_view(file_path=...).
    for skill_name in ("swarm", "swarm-cooperation"):
        skill_path = skills_dir / skill_name / "SKILL.md"
        if not skill_path.is_file():
            _rs.logger.warning("hermes-swarm bundled skill %s missing at %s", skill_name, skill_path)
            continue
        try:
            if supports_skill_meta:
                s_desc, s_fm = _parse_skill_frontmatter(skill_path)
                ctx.register_skill(skill_name, skill_path, description=s_desc, frontmatter=s_fm or None)
            else:
                ctx.register_skill(skill_name, skill_path)
        except Exception as exc:
            _rs.logger.warning("hermes-swarm skill %s registration skipped: %s", skill_name, exc)


_ROOT_SUBMODULES = (_runtime_state, _intent_guard, _hooks, _commands)
__all__ = sorted(
    {"register", *(name for sub in _ROOT_SUBMODULES for name in getattr(sub, "__all__", ()) if not name.startswith("_"))}
)
_facade.install_facade(__name__, _ROOT_SUBMODULES, runtime_state=_runtime_state._rt)


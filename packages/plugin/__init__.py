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

_rs = _runtime_state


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
    """Register the 9 hive_* tools, 18 lifecycle/gate hooks, prompt section, provider, slash commands, skills, and teardown."""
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
    _hooks._register_delegation_provider(ctx)

    for hook_name, fn in (
        ("subagent_start", _hooks._on_subagent_start), ("subagent_stop", _hooks._on_subagent_stop),
        ("pre_tool_call", _hooks._on_pre_tool_call), ("transform_terminal_output", _hooks._on_transform_terminal_output),
        ("post_tool_call", _hooks._on_post_tool_call), ("pre_verify", _hooks._on_pre_verify),
        ("pre_llm_call", _hooks._on_pre_llm_call), ("post_llm_call", _hooks._on_post_llm_call),
        ("pre_api_request", _hooks._on_pre_api_request), ("post_api_request", _hooks._on_post_api_request),
        ("api_request_error", _hooks._on_api_request_error), ("post_compaction", _hooks._on_post_compaction),
        ("on_session_end", _hooks._on_session_end), ("agent_loop_stopped", _hooks._on_agent_loop_stopped),
        ("on_interim_message", _hooks._on_interim_message), ("on_session_reset", _hooks._on_session_reset),
        ("pre_approval_request", _hooks._on_pre_approval_request), ("post_approval_response", _hooks._on_post_approval_response),
    ):
        ctx.register_hook(hook_name, fn)

    for cmd_name, cmd_fn, desc, arg_mode in (
        ("swarm", _commands._make_swarm_launch_handler(ctx), "Start a swarm for a goal in this chat: /swarm <goal>. Also /swarm status | pause | resume | stop.", "text"),
        ("swarm-status", _commands._make_swarm_handler(ctx), "Long spelling of /swarm status; also accepts a swarm id (advanced).", "text"),
        ("swarm-goal", _commands._make_swarm_goal_handler(ctx), "Open a long-running multi-stage campaign for a goal (advanced).", "text"),
        ("swarm-pause", _commands._make_swarm_campaign_ctl_handler(ctx, "campaign_pause", "paused"), "Pause the active campaign after the current step (advanced; /swarm pause pauses the whole swarm).", "none"),
        ("swarm-resume", _commands._make_swarm_campaign_ctl_handler(ctx, "campaign_resume", "resumed"), "Resume a paused campaign (advanced; /swarm resume resumes the swarm).", "none"),
        ("swarm-replay", _commands._make_swarm_replay_handler(ctx), "Replay swarm state at a sequence number (advanced).", "text"),
    ):
        cmd_kw = _supported_kwargs(ctx.register_command, {"description": desc, "argument_mode": arg_mode})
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
    for skill_name in ("swarm", "swarm-cooperation"):
        skill_path = skills_dir / skill_name / "SKILL.md"
        if supports_skill_meta:
            s_desc, s_fm = _parse_skill_frontmatter(skill_path)
            ctx.register_skill(skill_name, skill_path, description=s_desc, frontmatter=s_fm or None)
        else:
            ctx.register_skill(skill_name, skill_path)


_ROOT_SUBMODULES = (_runtime_state, _intent_guard, _hooks, _commands)
__all__ = sorted(
    {"register", *(name for sub in _ROOT_SUBMODULES for name in getattr(sub, "__all__", ()) if not name.startswith("_"))}
)
_facade.install_facade(__name__, _ROOT_SUBMODULES, runtime_state=_runtime_state._rt)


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
import importlib
import inspect
import json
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
SYSTEM_PROMPT_SECTION_MAX_CHARS = _rs.SYSTEM_PROMPT_SECTION_MAX_CHARS
DEFERRED_HIVE_SECTION_MAX_CHARS = _rs.DEFERRED_HIVE_SECTION_MAX_CHARS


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


def _register_ssh_devbox_session_env(ctx: Any) -> dict[str, Any]:
    """Wave 29.5: register ``SWARM_SSH_OPTS`` via ``_devops/ssh_devbox.install_session_env``.

    Leaves ``project_root`` unbound so the resolver reads the active workspace CWD dynamically
    on every tool call rather than freezing startup CWD.
    """
    try:
        lw = importlib.import_module(
            f"{__package__}._hooks.live_wiring" if __package__ else "_hooks.live_wiring"
        )
    except Exception:
        lw = None
    fn = getattr(lw, "register_ssh_devbox_env", None) if lw is not None else None
    if not callable(fn):
        return {"registered": False, "reason": "live_wiring unavailable"}
    try:
        return dict(fn(ctx) or {})
    except Exception as exc:
        return {"registered": False, "reason": f"{type(exc).__name__}: {exc}"}


def _register_plugin_locale_catalogs(ctx: Any) -> dict[str, Any]:
    """Wave 29.5: register the plugin-owned Cockpit catalogs with ``ctx.register_locale``.

    The manifest ``provides_locales`` declaration stays the source of truth for ``en``/``ar``
    (endonyms + RTL metadata). The host's ``hermes plugins validate`` compares ``locales/*.yaml``
    against the *host* English core catalog, so plugin-owned ``swarm.*`` UI keys previously
    warned as unknown; the catalog now lives in ``i18n/<lang>.yaml`` and is registered here as
    a proper plugin locale layer.
    """
    out: dict[str, Any] = {"registered": [], "reason": ""}
    reg = getattr(ctx, "register_locale", None)
    if not callable(reg):
        out["reason"] = "host has no register_locale"
        return out
    root = Path(__file__).resolve().parent / "i18n"
    if not root.is_dir():
        out["reason"] = "no i18n catalog dir"
        return out
    declared: tuple[tuple[str, str, bool], ...] = (
        ("en", "English", False),
        ("ar", "العربية", True),
    )
    for lang_id, endonym, rtl in declared:
        path = root / f"{lang_id}.yaml"
        if not path.is_file():
            continue
        for surface in ("core", "desktop"):
            try:
                kw = _supported_kwargs(
                    reg, {"endonym": endonym, "rtl": rtl, "surface": surface}
                )
                reg(lang_id, str(path), **kw)
                out["registered"].append(f"{lang_id}.{surface}")
            except Exception as exc:
                out["reason"] = f"{lang_id}.{surface}: {type(exc).__name__}: {exc}"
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


def _import_host_submodule(name: str) -> Any:
    """Import ``_host/<name>`` in package, test-kit, or flat plugin-dir mode."""
    if __package__:
        from . import plugin_import
    else:
        import plugin_import  # type: ignore[no-redef]

    return plugin_import.import_plugin_module(f"_host.{name}", package=__package__)


#: CLI subcommands exposed as ``hermes swarm <cmd>`` (mirrors the cockpit verbs).
NATIVE_CLI_COMMANDS: tuple[str, ...] = ("status", "eval", "history", "hygiene", "packs", "evolution", "open-ui")

_NATIVE_SURFACES: dict[str, Any] = {}
_NATIVE_CTX: Any = None


def _rpc_state(params: Any = None, *, session_id: str = "", **_: Any) -> dict[str, Any]:
    """``plugin.hermes-swarm.state`` JSON-RPC: service descriptor + open-swarm count."""
    out: dict[str, Any] = {
        "ok": True,
        "service": "hermes-swarm",
        "rpc_protocol": "plugin-rpc-v1",
        "api_version": 3,
        "session_present": bool(str(session_id or "").strip()),
        "open_swarms": 0,
    }
    try:
        active = getattr(_bus, "lineage_active_roots", None)
        if callable(active):
            roots = active(state="open")
            out["open_swarms"] = len(roots) if isinstance(roots, list) else int(roots or 0)
    except Exception:
        pass
    return out


def _rpc_surfaces(params: Any = None, *, session_id: str = "", **_: Any) -> dict[str, Any]:
    """``plugin.hermes-swarm.surfaces`` JSON-RPC: registered native surface capability list."""
    surfaces = ["ui", "state", "events", "ws", "rpc", "cli", "messaging_cards", "blueprints"]
    locales: list[str] = []
    try:
        mc = _import_host_submodule("messaging_cards")
        surfaces = sorted(set(surfaces) | {"platforms:" + p for p in mc.PLATFORMS})
    except Exception:
        pass
    try:
        root = Path(__file__).resolve().parent / "i18n"
        locales = sorted(p.stem for p in root.glob("*.yaml")) if root.is_dir() else []
    except Exception:
        pass
    return {
        "ok": True,
        "surfaces": surfaces,
        "locales": locales,
    }


def _cli_setup(parser: Any) -> None:
    """Populate ``hermes swarm`` subcommands: status|eval|history|hygiene|packs|evolution|open-ui."""
    import argparse

    try:
        sub = parser.add_subparsers(dest="swarm_command")
    except Exception:
        return
    for name in NATIVE_CLI_COMMANDS:
        try:
            sp = sub.add_parser(name, help=f"hermes swarm {name}")
        except Exception:
            continue
        sp.add_argument("rest", nargs=argparse.REMAINDER, help="optional arguments")


def _cli_main(args: Any) -> int:
    """``hermes swarm <cmd>`` handler: dispatch to the same handler as ``/swarm <cmd>``."""
    cmd = str(getattr(args, "swarm_command", "") or getattr(args, "cmd", "") or "").strip().lower()
    rest = getattr(args, "rest", None) or []
    extra = " ".join(str(x) for x in rest if str(x).strip()).strip()
    if cmd == "open-ui":
        print("/api/plugins/hermes-swarm/ui")
        return 0
    if not cmd:
        print("usage: hermes swarm <" + "|".join(NATIVE_CLI_COMMANDS) + ">")
        return 2
    text = f"{cmd} {extra}".strip()
    try:
        handler = _commands._make_swarm_handler(_NATIVE_CTX)
        out = handler(text)
        if out:
            print(out)
        return 0
    except Exception as exc:
        print(f"hermes-swarm: {type(exc).__name__}: {exc}")
        return 1


_AUTOMATION_BLUEPRINTS: tuple[dict[str, Any], ...] = (
    {
        "key": "watchtower",
        "title": "Swarm Watchtower",
        "description": "A scheduled watch over one project: scan the swarm board, anomalies, and blocked steps, and report only what changed.",
        "category": "monitor",
        "schedule_template": "{minute} {hour} * * {dow}",
        "prompt_template": (
            "Run a Hermes Swarm watchtower sweep for this project: list active swarms, "
            "unresolved escalations, stalled steps, and failing verifications, compare with "
            "the previous sweep, and report only new or changed items. Read-only: no mutations."
        ),
        "slots": [
            {"name": "time", "type": "time", "label": "Sweep time", "default": "09:00"},
            {"name": "recurrence", "type": "weekdays", "label": "Which days?", "default": "everyday"},
        ],
        "skills": ["hermes-swarm:swarm"],
        "tags": ["swarm", "watchtower", "monitor"],
    },
    {
        "key": "standup",
        "title": "Swarm Standup",
        "description": "A weekday standup summary of active workstreams, blockers, and the next steps the swarm needs from you.",
        "category": "daily",
        "schedule_template": "{minute} {hour} * * 1-5",
        "prompt_template": (
            "Give the swarm standup: for each active workstream report what moved, what is "
            "blocked, and the 1-3 decisions waiting on the human. Keep it short and concrete."
        ),
        "slots": [
            {"name": "time", "type": "time", "label": "Standup time", "default": "09:00"},
        ],
        "skills": ["hermes-swarm:swarm"],
        "tags": ["swarm", "standup", "daily"],
    },
)


def _register_native_surfaces(ctx: Any) -> dict[str, Any]:
    """Register native surfaces: RPC, CLI, Slack/platform messaging cards, blueprints."""
    global _NATIVE_CTX
    _NATIVE_CTX = ctx
    out: dict[str, Any] = {
        "rpc": [],
        "cli": "",
        "messaging": None,
        "automation": [],
        "errors": {},
    }
    reg_rpc = getattr(ctx, "register_rpc", None)
    if callable(reg_rpc):
        for name, handler in (
            ("state", _rpc_state),
            ("surfaces", _rpc_surfaces),
        ):
            try:
                reg_rpc(name, handler)
                out["rpc"].append(name)
            except Exception as exc:
                out["errors"][f"rpc:{name}"] = f"{type(exc).__name__}: {exc}"
        # Register plugin.hermes-swarm.delegation_routes at plugin load time (idempotent with
        # commands._ensure_v28_services via commands._V28_RPC_REGISTERED WeakSet).
        deleg_reg = getattr(_commands, "_V28_RPC_REGISTERED", None)
        already_deleg = False
        if deleg_reg is not None:
            try:
                already_deleg = ctx in deleg_reg
            except TypeError:
                already_deleg = bool(getattr(ctx, "_hsw_v28_rpc_registered", False))
        if already_deleg:
            out["rpc"].append("delegation_routes")
        else:
            dc_mod = None
            ext_resolver = getattr(_commands, "_host_extension_module", None)
            if callable(ext_resolver):
                try:
                    dc_mod = ext_resolver("delegation_compat")
                except Exception:
                    dc_mod = None
            if dc_mod is None:
                try:
                    dc_mod = _import_host_submodule("delegation_compat")
                except Exception:
                    dc_mod = None
            snap_fn = getattr(dc_mod, "active_routes_snapshot", None) if dc_mod is not None else None
            if callable(snap_fn):
                def _delegation_routes_rpc(
                    params: Any = None,
                    *,
                    session_id: str = "",
                    _bound_ctx: Any = ctx,
                    _bound_dc: Any = dc_mod,
                    **_: Any,
                ) -> dict[str, Any]:
                    return _bound_dc.active_routes_snapshot(_bound_ctx)

                try:
                    reg_rpc("delegation_routes", _delegation_routes_rpc)
                    if deleg_reg is not None:
                        try:
                            deleg_reg.add(ctx)
                        except TypeError:
                            try:
                                setattr(ctx, "_hsw_v28_rpc_registered", True)
                            except Exception:
                                pass
                    out["rpc"].append("delegation_routes")
                except Exception as exc:
                    out["errors"]["rpc:delegation_routes"] = f"{type(exc).__name__}: {exc}"
            else:
                out["errors"]["rpc:delegation_routes"] = "delegation_compat unavailable"
    else:
        out["errors"]["rpc"] = "host has no register_rpc"

    reg_cli = getattr(ctx, "register_cli_command", None)
    if callable(reg_cli):
        try:
            try:
                reg_cli("swarm", "Manage Hermes Swarm from the CLI", _cli_setup, _cli_main)
            except TypeError:
                reg_cli(
                    "swarm",
                    help="Manage Hermes Swarm from the CLI",
                    setup_fn=_cli_setup,
                    handler_fn=_cli_main,
                )
            out["cli"] = "swarm"
        except Exception as exc:
            out["errors"]["cli"] = f"{type(exc).__name__}: {exc}"

    try:
        mc = _import_host_submodule("messaging_cards")
        out["messaging"] = mc.register_messaging_surfaces(ctx)
    except Exception as exc:
        out["errors"]["messaging"] = f"{type(exc).__name__}: {exc}"

    reg_bp = getattr(ctx, "register_automation_blueprint", None)
    if callable(reg_bp):
        for spec in _AUTOMATION_BLUEPRINTS:
            try:
                reg_bp(**spec)
                out["automation"].append(spec["key"])
            except Exception as exc:
                out["errors"][f"blueprint:{spec['key']}"] = f"{type(exc).__name__}: {exc}"
    else:
        out["errors"]["blueprints"] = "host has no register_automation_blueprint"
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
    """Register the 9 hive_* tools, 21 lifecycle/gate hooks, 1 middleware, prompt section, slash commands, skills, and teardown."""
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
    # Wave 29.5: wire the deferred v0.28 live hooks — SSH devbox session env (28.12) and the
    # plugin-owned Cockpit locale catalogs (28.21, registered via ctx.register_locale so the
    # host locale validation no longer warns on plugin-owned keys).
    try:
        _ssh_env = _register_ssh_devbox_session_env(ctx)
        if not _ssh_env.get("registered"):
            _rs.logger.debug("hermes-swarm ssh devbox session env not registered: %s", _ssh_env.get("reason"))
    except Exception as exc:
        _rs.logger.debug("hermes-swarm ssh devbox session env registration skipped: %s", exc)
    try:
        _locale_cats = _register_plugin_locale_catalogs(ctx)
        if not _locale_cats.get("registered"):
            _rs.logger.debug("hermes-swarm locale catalogs not registered: %s", _locale_cats.get("reason"))
    except Exception as exc:
        _rs.logger.debug("hermes-swarm locale catalog registration skipped: %s", exc)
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
                    except Exception as exc:
                        _rs.logger.warning("hermes-swarm boot active-roots check failed: %s", exc)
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

    # Native surfaces: RPC, `hermes swarm` CLI, Slack/platform messaging cards,
    # and Watchtower/Standup automation blueprints. Every registration degrades
    # cleanly on an older host (never raises, never aborts load).
    try:
        _NATIVE_SURFACES.clear()
        _NATIVE_SURFACES.update(_register_native_surfaces(ctx))
        if _NATIVE_SURFACES.get("errors"):
            _rs.logger.debug("hermes-swarm native surface registration notes: %s", _NATIVE_SURFACES.get("errors"))
    except Exception as exc:
        _rs.logger.debug("hermes-swarm native surface registration skipped: %s", exc)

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
        sections: list[tuple[str, Any, int]] = [
            ("hermes-swarm", _hooks._system_prompt_section, SYSTEM_PROMPT_SECTION_MAX_CHARS)
        ]
        if not supports_defer:
            # Stock hosts defer plugin tools by default; tell Primary to reach hive_* in one direct hop.
            sections.append(
                ("hermes-swarm-host-defer", _hooks._deferred_hive_tool_section, DEFERRED_HIVE_SECTION_MAX_CHARS)
            )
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
    # Note: the 21st declared hook (`gateway_platform_event`) is registered via
    # `_register_native_surfaces(ctx)` -> `_host/messaging_cards.py:register_gateway_event_hook(ctx)`.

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
            _rs.logger.warning("hermes-swarm %s hook registration skipped: %s", hook_name, exc)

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
    {
        "DEFERRED_HIVE_SECTION_MAX_CHARS",
        "SYSTEM_PROMPT_SECTION_MAX_CHARS",
        "register",
        *(name for sub in _ROOT_SUBMODULES for name in getattr(sub, "__all__", ()) if not name.startswith("_")),
    }
)
_facade.install_facade(__name__, _ROOT_SUBMODULES, runtime_state=_runtime_state._rt)


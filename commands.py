"""Slash commands for hermes-swarm (/swarm, /swarm-status, /swarm-goal, /swarm history, /swarm-pause, /swarm-resume, /swarm-replay)."""

from __future__ import annotations

import contextlib
import importlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import time
import weakref
from collections.abc import Mapping
from pathlib import Path
from typing import Any

if __package__:
    from . import runtime_state as _rs
    from ._runner import receipts as _receipts
    try:
        from . import path_utils as _path_utils
    except ImportError:  # pragma: no cover
        _path_utils = None  # type: ignore[assignment]
else:
    # Flat/bare import mode: the plugin directory is a supported sys.path entry
    # (scripts/install.py --verify and every other top-level facade rely on it).
    _plugin_dir = str(Path(__file__).resolve().parent)
    if _plugin_dir not in sys.path:
        sys.path.insert(0, _plugin_dir)
    import runtime_state as _rs  # type: ignore[no-redef]
    from _runner import receipts as _receipts  # type: ignore[no-redef]
    try:
        import path_utils as _path_utils  # type: ignore[no-redef]
    except ImportError:  # pragma: no cover
        _path_utils = None  # type: ignore[assignment]

_SWARM_USAGE = (
    "hermes-swarm — hand one goal to a team of agents, inside this chat.\n"
    "  /swarm <goal>    start a swarm, e.g. /swarm add a settings page with tests (or research & draft a brief)\n"
    "  /swarm status    where it is and what needs you (--verbose = full board)\n"
    "  /swarm reply [#id|@lane] <answer>   answer a question here; the lane resumes\n"
    "  /swarm approve <#id> · /swarm reject <#id> [reason]   settle an approval\n"
    "  /swarm nudge <@lane> [message] · /swarm retire <@lane> [reason]\n"
    "  /swarm pod pause / resume / steer <pod> [message] · /swarm pin [<swarm-id>]\n"
    "  /swarm fork [seq] [goal]   branch a new swarm from this one (or an earlier point)\n"
    "  /swarm pause     give me my tools back · /swarm resume carries on\n"
    "  /swarm stop      end the swarm here (and show what changed)\n"
    "  /swarm history   past swarms here (--all, --inspect <id>) · /swarm telemetry per-seat cost forensics\n"
    "  /swarm undo      revert only this swarm's landed commits (--keep, --all)\n"
    "  /swarm harvest   land verified lanes now · /swarm land --workstream <slug> · /swarm export writes a proof capsule\n"
    "  /swarm import    rebuild a swarm from a snapshot · /swarm chore <mode> · /swarm help is this message\n"
)

# One word per intention. Every other spelling stays a silent alias so old habits,
# scripts, and bookmarks keep working — but help only advertises the canonical verbs.
_CANONICAL_VERBS = ("status", "history", "stop", "pause", "resume", "undo", "harvest", "export", "import", "help")

_VERB_ALIASES: dict[str, str] = {
    "status": "status", "show": "status", "state": "status", "brief": "status",
    "history": "history", "past": "history", "archive": "history",
    "stop": "stop", "end": "stop", "quit": "stop", "cancel": "stop", "kill": "stop",
    "close": "close",
    "pause": "pause", "off": "pause", "disarm": "pause", "suspend": "pause", "hold": "pause", "wait": "pause",
    "resume": "resume", "continue": "resume", "unpause": "resume", "restore": "resume",
    # Wave 3.3 verbs: bare spellings stay canonical; the handlers parse their own flags first.
    "undo": "undo", "revert": "undo",
    "harvest": "harvest", "harvest-partial": "harvest",
    "export": "export", "capsule": "export",
    "import": "import", "restore-snapshot": "import",
    "help": "help", "?": "help",
}

_VERBOSE_FLAGS = frozenset({"--verbose", "-v", "verbose", "--detail", "detail", "--all"})


def _split_verb(raw: str) -> tuple[str, bool]:
    """Canonical verb for a *whole* argument, or ``("", False)`` when it is a goal.

    A verb only wins when the entire argument is that verb (plus optional status flags),
    so ``/swarm status page for my app`` is still a goal and not a status call.
    """
    words = (raw or "").split()
    if not words:
        return "", False
    verb = _VERB_ALIASES.get(words[0].lower(), "")
    if not verb:
        return "", False
    rest = [w.lower() for w in words[1:]]
    if verb == "status":
        if all(w in _VERBOSE_FLAGS for w in rest):
            return verb, bool(rest)
        return "", False
    if rest:
        return "", False
    return verb, False


#: Wave 4B CLI steering verbs. They take arguments, so they are parsed *before*
#: :func:`_split_verb`, and only when the argument shape names a target — a goal that
#: merely starts with the word ("/swarm fork the API into two services") stays a goal.
_UX_VERBS = ("reply", "approve", "reject", "fork", "retire", "nudge", "pin", "pod")

#: Deferred Wave 28 surface verbs (see `_surface_dispatch`). Kept above the repair vocab.
_SURFACE_VERBS = (
    "save-workflow", "learn-voice", "split", "watch-pr", "onboard",
    "import-memory", "hygiene", "evolution", "eval", "crystallize", "doctor",
)

_POD_ACTIONS = frozenset({"pause", "resume", "hold", "unhold", "steer", "list"})

_REPLY_TARGET_RE = re.compile(r"^(#[0-9]+|@[A-Za-z0-9][A-Za-z0-9_.-]{0,63})(?:\s+|$)(.*)$", re.S)
_APPROVAL_REF_RE = re.compile(r"^#?([0-9]+)\b\s*(.*)$", re.S)
#: A swarm id, not an English word: ``sw-…``/``sw_…`` or a 6+ hex short id.
_SWARM_ID_ARG_RE = re.compile(r"^(?:sw[-_:][A-Za-z0-9_:.-]*|[0-9a-f]{6,})$", re.I)

#: The CLI is a host surface (the operator typed the command), so the approval receipt it
#: records names a human actor — never the agent's own session id.
_CLI_APPROVER = "host-cli-operator"


def _ux_rest(raw: str) -> tuple[str, str] | None:
    """``(verb, rest)`` for a CLI steering verb, or ``None`` when the argument is a goal."""
    words = (raw or "").split()
    if not words:
        return None
    verb = words[0].lower()
    if verb not in _UX_VERBS:
        return None
    rest = " ".join(words[1:]).strip()
    head = rest.split()[0].lower() if rest else ""
    if verb == "reply":
        # reply owns its target, so any shape is valid; an empty one renders usage.
        return verb, rest
    if verb in ("approve", "reject"):
        return (verb, rest) if _APPROVAL_REF_RE.match(rest) else None
    if verb == "fork":
        if not rest or rest.startswith("-") or head.isdigit() or head.startswith("#"):
            return verb, rest
        return None
    if verb in ("retire", "nudge"):
        return (verb, rest) if rest.startswith("@") or head in ("all", "all_settled", "*") else None
    if verb == "pin":
        if not rest or rest.startswith("-") or _SWARM_ID_ARG_RE.match(rest.split()[0]):
            return verb, rest
        return None
    if verb == "pod":
        return (verb, rest) if head in _POD_ACTIONS else None
    return None


def _labels_mod() -> Any:
    """The board's friendly-label helpers (lazy: a stripped host may not ship them)."""
    try:
        from ._board import labels as mod
    except Exception:
        try:
            from _board import labels as mod  # type: ignore[no-redef]
        except Exception:
            return None
    return mod


def _label(fn_name: str, *args: Any, **kwargs: Any) -> str:
    """Call one optional label helper; never raise, never return ``None``."""
    mod = _labels_mod()
    fn = getattr(mod, fn_name, None) if mod is not None else None
    if not callable(fn):
        return ""
    try:
        return str(fn(*args, **kwargs) or "")
    except Exception:
        return ""


def _phase_badge(phase: str) -> str:
    return _label("_phase_badge", phase) or (str(phase or "running").strip().lower() or "running")


def _round_line(campaign: Any) -> str:
    return _label("_round_line", campaign)


def _round_phrase(num: Any, total: Any = 0) -> str:
    return _label("_round_phrase", num, total) or f"Round {max(1, _count(num) or 1)}"


def _message_badge(kind: Any) -> str:
    return _label("_message_badge", str(kind or "")) or str(kind or "note").replace("_", " ").title()


def _ref_badge(ref: Any) -> str:
    return _label("_ref_badge", ref)


def _duration_text(seconds: Any) -> str:
    return _label("_duration_text", seconds) or f"{int(max(0.0, float(seconds or 0.0)))}s"


def _swarm_usage(alias: str = "") -> str:
    if alias == "swarm-status":
        return _SWARM_USAGE + "\n(`/swarm-status` is the long spelling of `/swarm status`.)\n"
    return _SWARM_USAGE


def _host_extension_module(name: str) -> Any:
    """Resolve ``_host/<name>.py`` for package, test-kit, or bare import modes (fail-safe)."""
    candidates: list[str] = []
    if __package__:
        candidates.append(f"{__package__}._host.{name}")
    candidates.extend((f"_host.{name}", f"packages.plugin._host.{name}"))
    for modname in candidates:
        mod = sys.modules.get(modname)
        if mod is not None:
            return mod
    for modname in candidates:
        try:
            return importlib.import_module(modname)
        except Exception:
            continue
    for modname, mod in list(sys.modules.items()):
        if modname.endswith(f"._host.{name}") or modname == f"_host.{name}":
            return mod
    return None


def _ensure_v28_services(ctx: Any) -> dict[str, Any]:
    """Idempotent plugin-registration side effects for Wave 28.2B (never raises).

    * registers the plugin's one-shot auxiliary LLM tasks with ``ctx.register_auxiliary_task``;
    * installs the ``hive_spawn`` route/profile_route bridge;
    * registers the read-only ``plugin.hermes-swarm.delegation_routes`` RPC used by the
      Cockpit settings page;
    * never registers a competing ``DelegationProvider`` (advanced-delegation stays the owner).
    """
    out: dict[str, Any] = {}
    try:
        acp_mod = _host_extension_module("acp_worker")
        if acp_mod is not None and callable(getattr(acp_mod, "register_ctx_services", None)):
            out["acp"] = acp_mod.register_ctx_services(ctx)
    except Exception as exc:
        _log = getattr(_rs, "logger", None)
        if _log is not None:
            _log.debug("hermes-swarm auxiliary task registration skipped: %s", exc)
    try:
        dc_mod = _host_extension_module("delegation_compat")
        if dc_mod is not None and callable(getattr(dc_mod, "install_spawn_bridge", None)):
            out["delegation"] = dc_mod.install_spawn_bridge(ctx)
        register_rpc = getattr(ctx, "register_rpc", None)
        if callable(register_rpc) and dc_mod is not None and callable(getattr(dc_mod, "active_routes_snapshot", None)):
            already_registered = False
            try:
                already_registered = ctx in _V28_RPC_REGISTERED
            except TypeError:
                already_registered = bool(getattr(ctx, "_hsw_v28_rpc_registered", False))
            if not already_registered:
                def _delegation_routes_rpc(params: Any = None, *, session_id: str = "", **kwargs: Any) -> dict[str, Any]:
                    return dc_mod.active_routes_snapshot(ctx)

                try:
                    register_rpc("delegation_routes", _delegation_routes_rpc)
                    try:
                        _V28_RPC_REGISTERED.add(ctx)
                    except TypeError:
                        with contextlib.suppress(Exception):
                            setattr(ctx, "_hsw_v28_rpc_registered", True)
                    out["delegation_routes_rpc"] = True
                except Exception as exc:
                    _log = getattr(_rs, "logger", None)
                    if _log is not None:
                        _log.debug("hermes-swarm delegation routes RPC skipped: %s", exc)
    except Exception as exc:
        _log = getattr(_rs, "logger", None)
        if _log is not None:
            _log.debug("hermes-swarm delegation route bridge skipped: %s", exc)
    return out


_V28_RPC_REGISTERED: weakref.WeakSet[Any] = weakref.WeakSet()


def _delegation_routes_text(ctx: Any) -> str:
    """Read-only route/profile table shown by ``/swarm routes`` (advanced-delegation reuse)."""
    dc = _host_extension_module("delegation_compat")
    fn = getattr(dc, "format_routes_text", None) if dc is not None else None
    if callable(fn):
        try:
            return str(fn(ctx) or "")
        except Exception as exc:
            _log = getattr(_rs, "logger", None)
            if _log is not None:
                _log.debug("hermes-swarm delegation routes text failed: %s", exc)
    return (
        "hermes-swarm delegation routes: advanced-delegation reader unavailable.\n"
        "  Configure routes in Hermes: hermes delegation config"
    )

_SWARM_LAUNCH_TEXT = (
    "Start a persistent-teammate swarm for {target} (see the `hermes-swarm:swarm` skill)."
)

#: Injected steers for the fused launch (v26.0 Wave 3.1). The team is already running by the
#: time the Primary sees this, so it steers instead of re-opening or re-spawning.
_SWARM_LAUNCH_STEER = (
    "A hermes-swarm is already launched for {target} — profile {profile} ({seats} seats, {surface} surface), "
    "lane(s) {lanes}, first turn dispatched. Do not call hive_scope(action='open') or hive_spawn again, and do "
    "not poll hive_scope(action='status') or hive_post while a wait=True run is active — wait for completion "
    "via hive_scope(action='resume', wait=True) or end your turn cleanly until the verified receipt arrives."
)

_SWARM_LAUNCH_PLANNED = (
    "A hermes-swarm was opened for {target} — profile {profile} ({seats} seats), lane(s) {lanes} planned, "
    "but the first turn could not be dispatched ({reason}). Start it with one call: "
    "hive_scope(action='launch', goal=...) on a profile whose preset has a coordinator, or hive_spawn."
)


def _fused_launch(
    ctx: Any,
    goal: str,
    session: str,
    *,
    run_mode: str = "",
    topology: str = "",
    workflow: str = "",
) -> dict[str, Any]:
    """Deterministic one-call launch for explicit ``--workflow`` paths only (fail-safe).

    Normal ``/swarm <goal>`` no longer calls this: ``Primary`` reasons from the
    workspace facts and initiates through ``hive_scope(action='launch', ...)``.
    """
    dispatch_tool = getattr(ctx, "dispatch_tool", None)
    if not callable(dispatch_tool):
        return {}
    args: dict[str, Any] = {"action": "launch", "goal": goal, "auto_team": True}
    if run_mode in ("room", "pyramid"):
        args["interaction_mode"] = run_mode
    if topology:
        args["topology"] = topology
        args["orchestration_mode"] = topology
    if workflow:
        args["workflow"] = workflow
    try:
        out = dispatch_tool(
            "hive_scope",
            args,
            session_id=session,
        )
        data = json.loads(out) if isinstance(out, str) else out
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        _rs.logger.warning("hermes-swarm fused launch failed: %s", exc)
        return {}
    return data if isinstance(data, dict) and data.get("ok") else {}


def _workspace_probe_mod() -> Any:
    """Lazy ``_protocols.workspace_probe`` in package or bare load mode."""
    root_pkg = (__package__ or "").strip()
    if root_pkg:
        with contextlib.suppress(Exception):
            return importlib.import_module(f"{root_pkg}._protocols.workspace_probe")
    with contextlib.suppress(Exception):
        root = str(Path(__file__).resolve().parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module("_protocols.workspace_probe")
    return None


def _strip_workflow_flag(raw: str) -> tuple[str, str]:
    """Strip ``--workflow <file.yaml>`` / ``--workflow=<file.yaml>`` from arguments."""
    workflow = ""
    words = (raw or "").split()
    rest: list[str] = []
    idx = 0
    while idx < len(words):
        word = words[idx]
        low = word.lower()
        if low == "--workflow":
            if idx + 1 < len(words):
                workflow = words[idx + 1].strip()
            idx += 1
        elif low.startswith("--workflow="):
            workflow = word.split("=", 1)[1].strip()
        else:
            rest.append(word)
        idx += 1
    return workflow, " ".join(rest).strip()


def _is_home_dir(path: Path) -> bool:
    try:
        return path.resolve() == Path.home().resolve()
    except OSError:
        return False


def _lightweight_workspace_status(project_root: str) -> tuple[str, bool]:
    """O(1) greenfield vs existing-repo check without walking the tree (never scans $HOME)."""
    raw = str(project_root or "").strip()
    if not raw:
        return "empty/greenfield -> isolated Topic Space", True
    root = Path(raw)
    if not root.is_dir() or _is_home_dir(root):
        return "empty/greenfield -> isolated Topic Space", True
    try:
        has_git = (root / ".git").exists()
        has_entry = False
        with os.scandir(root) as it:
            for entry in it:
                if entry.name in (".git", ".swarm", "__pycache__", ".pytest_cache"):
                    continue
                has_entry = True
                break
    except OSError:
        return "empty/greenfield -> isolated Topic Space", True
    if not has_entry:
        return "empty/greenfield -> isolated Topic Space", True
    return ("existing git repo" if has_git else "existing workspace"), False


def _strip_opt_in_flags(raw: str) -> tuple[bool, bool, str]:
    """Strip ``--coordinator`` and ``--campaign`` opt-in flags from ``/swarm`` arguments."""
    coordinator = False
    campaign = False
    rest: list[str] = []
    for word in (raw or "").split():
        low = word.lower()
        if low in ("--coordinator", "--with-coordinator"):
            coordinator = True
        elif low == "--campaign":
            campaign = True
        else:
            rest.append(word)
    return coordinator, campaign, " ".join(rest).strip()


def _primary_dispatch_content(
    goal: str,
    facts_text: str,
    *,
    topology: str = "",
    run_mode: str = "",
    workspace_status: str = "",
    coordinator_opt_in: bool = False,
    campaign_opt_in: bool = False,
) -> str:
    """The Primary turn delivered by ``/swarm <goal>``: lean Turn-1 launch dispatch."""
    prefs: list[str] = []
    if topology:
        prefs.append(f"pinned topology preference from --mode: {topology}")
    if run_mode in ("room", "pyramid"):
        prefs.append(f"pinned interaction preference: {run_mode}")
    if coordinator_opt_in:
        prefs.append("coordinator opt-in from --coordinator: pass needs_coordinator=True, coordinator_opt_in=True")
    if campaign_opt_in:
        prefs.append("campaign opt-in from --campaign: open a multi-round campaign via campaign_open")
    pref_line = ("Pinned run preferences: " + "; ".join(prefs) + "\n") if prefs else ""
    clean_facts = str(facts_text or "").strip()
    if len(clean_facts) > 1200:
        clean_facts = clean_facts[:1200].rstrip() + "\n... (facts trimmed)"
    if clean_facts and prefs:
        facts_block = f"\n\n{clean_facts}\n\n"
    else:
        # Preserve the <workspace_facts> delimiter so transcript/prompt extractors
        # cleanly isolate the verbatim Goal above the dispatch footer with zero bloat.
        ws_line = f"workspace: {workspace_status}\n" if workspace_status else ""
        facts_block = f"\n\n<workspace_facts>\n{ws_line}auto-sized in Python at launch\n</workspace_facts>\n\n"
    clean_goal = str(goal or "").strip()
    goal_lead = f"{clean_goal}{facts_block}" if clean_goal else facts_block.lstrip()
    try:
        if __package__:
            from ._runner.packets.primary import primary_turn1_launch_instructions
        else:
            from _runner.packets.primary import primary_turn1_launch_instructions
        launch_body = primary_turn1_launch_instructions(composer_paste=False, pref_line=pref_line)
    except Exception:
        launch_body = (
            f"{pref_line}"
            "You are Primary. Launch immediately on Turn 1 with ONE call to "
            "`hive_scope(action=\"launch\", goal=<concise goal>, steps=[...])` (`wait=False` default)."
        )
    return (
        f"{goal_lead}"
        "[System note: /swarm armed — Primary cognitive dispatch]\n"
        f"{launch_body}"
    )


def _launch_progress_lines(
    *,
    goal: str,
    bits: Mapping[str, Any],
    lanes: list[str],
    plan: Mapping[str, Any],
    preflight: Mapping[str, Any],
    judges: list[str],
    workflow: str = "",
    topology: str = "",
    run_mode: str = "",
) -> str:
    """UX-02 / COPY-01: delegate launch receipt rendering to ``_runner.receipts``."""
    planned = len([s for s in (plan.get("created_step_ids") or [])])
    return _receipts.format_launch_receipt(
        goal=goal,
        profile=str(bits.get("profile") or ""),
        seats=int(bits.get("seats") or 0),
        lanes=lanes,
        planned_count=planned,
        preflight=preflight,
        judges=judges,
        workflow=workflow,
        topology=topology,
        run_mode=run_mode,
        flat_fn=_rs._flat,
    )


def _launch_swarm(
    ctx: Any,
    goal: str,
    *,
    inject_key: str = "",
    owner_id: str = "",
    run_mode: str = "",
    topology: str = "",
    workflow: str = "",
    coordinator_opt_in: bool = False,
    campaign_opt_in: bool = False,
) -> str:
    route_key = (inject_key or "").strip() or _rs._session_env_key()
    if not route_key:
        return (
            "hermes-swarm: cannot start a swarm from this command in this chat.\n"
            "  Send the goal as a normal chat message instead."
        )
    # Hermes v1.0.8: agent-turn delivery uses ``ctx.inject_message`` only (``ctx.emit_to_session``
    # pushes viewer UI events, never scheduled agent turns; matches ``_deliver_to_session``).
    has_delivery = callable(getattr(ctx, "inject_message", None))

    def _deliver(content: str) -> bool:
        res = _rs._deliver_to_session(ctx, route_key, content)
        return bool(res.get("ok"))

    if not has_delivery:
        return (
            "hermes-swarm: this host cannot start a swarm from a command.\n"
            "  Send the goal as a normal chat message instead."
        )
    session = (owner_id or "").strip() or _rs._session_env_session()
    target = f'the goal "{goal}"' if goal else "this session's current work"

    # Wave 29.3: `/swarm <goal>` routes through Primary with a <20 ms Workspace Fact Snapshot.
    # Primary reasons about topology/coordinator and calls hive_scope(action='launch', ...)
    # itself; Python never guesses a profile or spawns @coordinator before Primary decides.
    # Only an explicit deterministic `--workflow <file.yaml>` keeps the zero-planning fused path.
    if workflow:
        fused = (
            _fused_launch(
                ctx,
                goal or f"Run workflow {workflow}",
                session,
                run_mode=run_mode,
                topology=topology,
                workflow=workflow,
            )
            if goal or workflow
            else {}
        )
        if fused:
            profile = fused.get("profile") or {}
            team = fused.get("team") or {}
            dispatch = fused.get("dispatch") or {}
            plan = fused.get("plan") if isinstance(fused.get("plan"), Mapping) else {}
            lanes = ", ".join(f"@{name}" for name in (team.get("lanes") or [])[:6]) or "none yet"
            bits = {
                "target": target,
                "profile": str(profile.get("profile") or "P5"),
                "seats": _count(profile.get("seats")),
                "surface": str(profile.get("ui_surface") or "cockpit"),
                "lanes": lanes,
            }
            if dispatch.get("ok"):
                content = _SWARM_LAUNCH_STEER.format(**bits)
                head = _launch_progress_lines(
                    goal=goal,
                    bits=bits,
                    lanes=list(team.get("lanes") or []),
                    plan=plan if isinstance(plan, Mapping) else {},
                    preflight=fused.get("preflight") if isinstance(fused.get("preflight"), Mapping) else {},
                    judges=list(team.get("judges") or []),
                    workflow=workflow,
                    topology=topology,
                    run_mode=run_mode,
                )
                if topology:
                    with contextlib.suppress(Exception):
                        _persist_scope_topology(session, str(fused.get("scope_id") or ""), topology)
            else:
                reason = str(dispatch.get("blocked_by") or dispatch.get("reason") or "host refused")
                content = _SWARM_LAUNCH_PLANNED.format(reason=reason, **bits)
                head = (
                    f"hermes-swarm: swarm launch queued — workflow {workflow} · {bits['profile']} "
                    f"({bits['seats']} seats), {len(team.get('lanes') or [])} lane(s) planned; "
                    f"first turn needs one more call ({reason}).\n  /swarm status shows the board."
                )
            try:
                if _deliver(content):
                    if session and goal:
                        with contextlib.suppress(Exception):
                            from _hooks import opt_in as _hopt
                            _hopt._maybe_title_swarm_session(session, goal)
                    return head
            except Exception as exc:  # noqa: BLE001
                _rs.logger.warning("hermes-swarm launch delivery failed: %s", exc)
        content = _SWARM_LAUNCH_TEXT.format(target=target)
        try:
            accepted = _deliver(content)
        except Exception as exc:  # noqa: BLE001
            _rs.logger.warning("hermes-swarm launch delivery failed: %s", exc)
            accepted = False
        if accepted:
            return (
                "hermes-swarm: swarm launch queued — the workflow path is starting now.\n"
                "  /swarm status shows progress; you can close this chat and come back later."
            )
        return (
            "hermes-swarm: launch refused — this host does not let the plugin start a turn.\n"
            "  enable in config.yaml:\n"
            "    plugins.entries.hermes-swarm.allow_gateway_injection: true\n"
            "  or send the goal as a normal chat message."
        )

    if session:
        with contextlib.suppress(Exception):
            mark = getattr(_rs, "mark_swarm_opt_in", None)
            if callable(mark):
                mark(session, slash_or_skill=True, user_armed=True)

    has_prefs = bool(topology) or run_mode in ("room", "pyramid") or coordinator_opt_in or campaign_opt_in
    project_root = ""
    with contextlib.suppress(Exception):
        project_root = str(_command_cwd(ctx) or "")
    ws_status, is_greenfield = _lightweight_workspace_status(project_root)
    snapshot: dict[str, Any] = {}
    facts_text = ""
    if has_prefs:
        probe_mod = _workspace_probe_mod()
        if probe_mod is not None and callable(getattr(probe_mod, "probe_workspace", None)):
            with contextlib.suppress(Exception):
                snapshot = probe_mod.probe_workspace(
                    project_root,
                    goal,
                    cli_mode=topology,
                    cli_prefs=({"interaction_mode": run_mode} if run_mode in ("room", "pyramid") else None),
                )
        if snapshot and probe_mod is not None and callable(getattr(probe_mod, "render_workspace_facts", None)):
            facts_text = probe_mod.render_workspace_facts(snapshot)
    content = _primary_dispatch_content(
        goal,
        facts_text,
        topology=topology,
        run_mode=run_mode,
        workspace_status=ws_status,
        coordinator_opt_in=coordinator_opt_in,
        campaign_opt_in=campaign_opt_in,
    )
    delivered = False
    try:
        delivered = _deliver(content)
    except Exception as exc:  # noqa: BLE001
        _rs.logger.warning("hermes-swarm Primary dispatch delivery failed: %s", exc)
    if delivered:
        workspace_line = ""
        if snapshot and (snapshot.get("file_count") or snapshot.get("dir_count")):
            git = snapshot.get("git") if isinstance(snapshot.get("git"), Mapping) else {}
            git_txt = "none"
            if git.get("present"):
                state = "dirty" if git.get("dirty") else ("clean" if git.get("dirty") is False else "unknown")
                git_txt = f"{git.get('branch') or 'detached'} · {state}"
            elapsed_ms = snapshot.get("elapsed_ms", 0)
            workspace_line = (
                f"{snapshot.get('file_count', 0)} files · "
                f"{snapshot.get('dir_count', 0)} dirs · "
                f"git {git_txt} · {elapsed_ms} ms"
            )
        elif is_greenfield:
            workspace_line = "greenfield (isolated Topic Space)"
        return _receipts.format_launch_receipt(
            goal=goal,
            topology=topology,
            run_mode=run_mode,
            workspace_line=workspace_line,
            primary_handoff=True,
            flat_fn=_rs._flat,
        )
    return (
        "hermes-swarm: launch refused — this host does not let the plugin start a turn.\n"
        "  enable in config.yaml:\n"
        "    plugins.entries.hermes-swarm.allow_gateway_injection: true\n"
        "  or send the goal as a normal chat message."
    )


def _digest_source(data: Mapping[str, Any]) -> Mapping[str, Any]:
    scope = data.get("scope")
    return scope if isinstance(scope, Mapping) else data


def _digest_goal(data: Mapping[str, Any]) -> str:
    for src in (_digest_source(data), data):
        if not isinstance(src, Mapping):
            continue
        for key in ("goal_preview", "goal", "vision_anchor", "title"):
            raw = src.get(key)
            if isinstance(raw, Mapping):
                raw = raw.get("goal")
            text = _rs._flat(raw, 200).strip() if raw else ""
            if text:
                return text
    return ""


def _digest_phase(data: Mapping[str, Any]) -> str:
    src = _digest_source(data)
    if bool(src.get("suspended") or data.get("suspended")):
        return "paused"
    state = str(
        src.get("state") or data.get("state") or ("closed" if data.get("closed") else "open")
    ).strip().lower()
    if state in {"closed", "done", "complete", "completed", "converged", "archived", "cancelled", "canceled", "retired", "failed"}:
        return "finished"
    if state in {"", "open", "active", "running", "spawning", "planning"}:
        return "running"
    return state


def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _digest_counts(data: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    counts: Mapping[str, Any] = {}
    members: Mapping[str, Any] = {}
    raw_counts = data.get("counts")
    raw_members = data.get("member_counts")
    src = _digest_source(data)
    if isinstance(raw_counts, Mapping):
        counts = raw_counts
    elif isinstance(src.get("counts"), Mapping):
        counts = src["counts"]
    if isinstance(raw_members, Mapping):
        members = raw_members
    elif isinstance(src.get("member_counts"), Mapping):
        members = src["member_counts"]
    return counts, members


def _board_mod() -> Any:
    """The board-state facade, imported lazily so a bare/package install both work."""
    if __package__:
        from . import board_state as _bs
    else:
        import board_state as _bs  # type: ignore[no-redef]
    return _bs


def _sql_needs_you(conn: Any, root: str) -> dict[str, Any]:
    """Direct-SQL ``needs_you`` read: the fallback when the board builder is unavailable.

    Status and the CLI reply verbs must never answer "nothing is waiting" because one
    render pass failed to import. This reads only what a human owns — open
    ``need_decision`` messages addressed to the human and pending Tier-3 approvals — on
    the live (non-closed) scopes of this root swarm.
    """
    escalations: list[dict[str, Any]] = []
    approvals: list[dict[str, Any]] = []
    try:
        for r in conn.execute(
            "SELECT m.id, m.board_seq, m.scope_id, m.sender_session, m.body"
            " FROM messages m JOIN scopes s ON s.scope_id = m.scope_id"
            " WHERE s.root_swarm_id = ? AND m.kind = 'need_decision' AND m.resolved_ts IS NULL"
            "   AND lower(COALESCE(m.audience, '')) = 'human'"
            "   AND COALESCE(s.state, 'open') NOT IN ('closed', 'cancelled', 'retired')"
            " ORDER BY m.id DESC LIMIT 10",
            (root,),
        ).fetchall():
            seq = int(r["board_seq"] or 0) or int(r["id"] or 0)
            escalations.append(
                {
                    "seq": seq,
                    "db_id": int(r["id"] or 0),
                    "scope_id": str(r["scope_id"] or ""),
                    "sender_label": _rs._short_id(str(r["sender_session"] or "")) or "teammate",
                    "to_label": "human",
                    "summary": _rs._flat(r["body"] or "", 140),
                    "audience": "human",
                    "level": 4,
                    "ts": None,
                }
            )
    except Exception:
        escalations = []
    try:
        for r in conn.execute(
            "SELECT a.id, a.scope_id, a.tool_name, a.reason, a.args_json, a.status"
            " FROM pending_external_actions a JOIN scopes s ON s.scope_id = a.scope_id"
            " WHERE s.root_swarm_id = ? AND a.status = 'pending'"
            "   AND COALESCE(s.state, 'open') NOT IN ('closed', 'cancelled', 'retired')"
            " ORDER BY a.id DESC LIMIT 10",
            (root,),
        ).fetchall():
            disclosure = ""
            try:
                args_doc = json.loads(r["args_json"] or "{}")
                if isinstance(args_doc, Mapping):
                    disclosure = _rs._flat(
                        args_doc.get("command") or args_doc.get("path") or "", 90
                    )
            except Exception:
                disclosure = ""
            approvals.append(
                {
                    "id": int(r["id"] or 0),
                    "scope_id": str(r["scope_id"] or ""),
                    "tool_name": str(r["tool_name"] or ""),
                    "reason": _rs._flat(r["reason"] or "", 140),
                    "args_preview": {"summary": disclosure} if disclosure else {},
                    "status": str(r["status"] or "pending"),
                }
            )
    except Exception:
        approvals = []
    return {
        "needs_you": bool(escalations or approvals),
        "human_escalations": escalations,
        "pending_approvals": approvals,
        "total": len(escalations) + len(approvals),
        "campaign": {},
        "source": "sql",
    }


def _board_needs_you(session: str, scope_id: str = "") -> dict[str, Any]:
    """The board's authoritative ``needs_you``: human escalations and Tier-3 approvals.

    Task counts alone cannot tell whether a person is on the hook: an unresolved
    ``need_decision`` addressed to the human, or a pending Tier-3 approval, leaves every
    task count untouched. Ask the same builder the Desktop cockpit renders, and keep the
    result small enough for the digest. When that builder cannot be imported, fall back to
    the same rows read straight from SQLite — status must never claim nothing is waiting.
    """
    if not session:
        return {}
    conn = None
    must_close = False
    try:
        conn, must_close = _rs._open_unpooled(session, scope_id=scope_id)
        if conn is None:
            return {}
        scope = (scope_id or "").strip() or (
            _rs._resolve_scope_for_session(conn, session, prefer_owned=True) or ""
        )
        if not scope:
            return {}
        row = conn.execute("SELECT root_swarm_id FROM scopes WHERE scope_id = ?", (scope,)).fetchone()
        root = str((row[0] if row else "") or scope) or scope
        board: Any = {}
        awaiting: Any = None
        try:
            board = _board_mod().state_payload(conn, root, scope_id=scope)
            awaiting = board.get("awaiting") if isinstance(board, Mapping) else None
        except Exception as exc:  # noqa: BLE001 - a broken board must not hide a human ask
            _rs.logger.debug("hermes-swarm status board read failed, falling back to SQL: %s", exc)
            awaiting = None
        if not isinstance(awaiting, Mapping):
            return _sql_needs_you(conn, root)
        escalations = [e for e in (awaiting.get("human_escalations") or []) if isinstance(e, Mapping)]
        approvals = [a for a in (awaiting.get("pending_approvals") or []) if isinstance(a, Mapping)]
        if not escalations and not approvals and not awaiting.get("needs_you"):
            # A builder that lost a row must not silence the CLI: cross-check the raw rows.
            fallback = _sql_needs_you(conn, root)
            if fallback.get("needs_you") and fallback.get("source") == "sql":
                return fallback
        return {
            "needs_you": bool(awaiting.get("needs_you")),
            "human_escalations": escalations,
            "pending_approvals": approvals,
            "total": _count(awaiting.get("total")),
            "campaign": board.get("campaign") if isinstance(board.get("campaign"), Mapping) else {},
        }
    finally:
        if conn is not None:
            try:
                _rs._close_conn(conn, force_close=must_close)
            except Exception:
                pass


def _digest_awaiting(data: Mapping[str, Any]) -> Mapping[str, Any]:
    for src in (data, _digest_source(data)):
        if not isinstance(src, Mapping):
            continue
        awaiting = src.get("awaiting")
        if isinstance(awaiting, Mapping):
            return awaiting
    return {}


def _awaiting_line(awaiting: Mapping[str, Any]) -> tuple[str, str]:
    """(what needs the human, one next action) from board-level awaiting data."""
    escs = [e for e in (awaiting.get("human_escalations") or []) if isinstance(e, Mapping)]
    apps = [a for a in (awaiting.get("pending_approvals") or []) if isinstance(a, Mapping)]
    flagged = bool(awaiting.get("needs_you"))

    def _first_summary(entry: Mapping[str, Any]) -> str:
        preview = entry.get("args_preview")
        summary = preview.get("summary") if isinstance(preview, Mapping) else ""
        return _rs._flat(
            summary or entry.get("summary") or entry.get("reason") or entry.get("question") or "",
            90,
        ).rstrip(".")

    if escs:
        first = _first_summary(escs[0])
        noun = f"{len(escs)} decision{'s' if len(escs) != 1 else ''}"
        if apps:
            noun += f" + {len(apps)} approval{'s' if len(apps) != 1 else ''}"
        needs = f"{noun} — {first}" if first else noun
        nxt = "reply here with your answer — or /swarm reply <answer> — and the team resumes"
        if apps:
            first_app = _count(apps[0].get("approval_id") or apps[0].get("id"))
            badge = _ref_badge(first_app) or "#<id>"
            nxt = (
                f"answer the decision here (/swarm reply <answer>), and "
                f"/swarm approve {badge} or /swarm reject {badge} for the approval"
            )
        return needs, nxt
    if apps:
        first = _first_summary(apps[0])
        noun = f"{len(apps)} approval{'s' if len(apps) != 1 else ''}"
        needs = f"{noun} — {first}" if first else noun
        first_id = _count(apps[0].get("approval_id") or apps[0].get("id"))
        badge = _ref_badge(first_id) or "#<id>"
        return needs, f"approve or reject it here: /swarm approve {badge} · /swarm reject {badge} <reason>"
    if flagged:
        return "a decision is waiting", "clarify here — or /swarm status --verbose shows the question"
    return "", ""


_PROFILE_KEYS = (
    "profile",
    "swarm_profile",
    "seat_profile",
    "profile_preset",
)

# Optional host-provided module that owns the seat ladder (``_bus/profiles.py`` in
# this plugin). The plugin is plugin-only, so the module may simply not exist in a
# stripped host: every lookup then degrades to the built-in ladder below, to the
# board/config value, and to no line at all when neither names a profile.
_PROFILE_MODULES = (
    "_bus.profiles",
    "_policies.seat_profiles",
    "profile_ladder",
    "seat_profiles",
)

# Fallback copy of the documented presets (docs/architecture/08-profile-ladder.md):
# code -> (name, seats). A host module that exposes a wider ladder wins.
_SEAT_LADDER: dict[str, tuple[str, int]] = {
    "P3": ("Pocket", 3),
    "P5": ("Squad", 5),
    "P7": ("Team", 7),
    "P9": ("Program", 9),
    "P12": ("Studio", 12),
    "P16": ("Crew", 16),
    "P24": ("Division", 24),
    "P32": ("Enterprise", 32),
    "P48": ("Federation", 48),
    "P64": ("Corporation", 64),
    "P128": ("Portfolio", 128),
}


def _profile_mod() -> Any:
    """The optional seat-ladder module, or None when the host does not ship one."""
    for name in _PROFILE_MODULES:
        try:
            mod = (
                importlib.import_module(f".{name}", __package__)
                if __package__
                else importlib.import_module(name)
            )
        except Exception:
            continue
        if mod is not None:
            return mod
    return None


def _ladder_from(mod: Any) -> dict[str, Any]:
    """The module's preset table ({code: (name, seats)}, {code: {...}} or presets)."""
    if mod is None:
        return {}
    for attr in ("PROFILES", "PROFILE_LADDER", "SEAT_LADDER", "LADDER"):
        table = getattr(mod, attr, None)
        if isinstance(table, Mapping) and table:
            return {str(k).strip().upper(): v for k, v in table.items()}
    return {}


def _ladder_entry(code: str, entry: Any) -> dict[str, Any] | None:
    """(code, name, seats) from one ladder row: tuple, mapping, preset object or int."""
    name = ""
    seats: Any = None
    if isinstance(entry, Mapping):
        name = str(entry.get("display_name") or entry.get("name") or entry.get("title") or "").strip()
        seats = entry.get("seats", entry.get("seat_count", entry.get("seats_total")))
    elif isinstance(entry, (tuple, list)):
        if len(entry) >= 2:
            name, seats = str(entry[0]).strip(), entry[1]
        elif len(entry) == 1:
            seats = entry[0]
    elif hasattr(entry, "seats") or hasattr(entry, "display_name"):
        name = str(getattr(entry, "display_name", "") or getattr(entry, "name", "") or "").strip()
        seats = getattr(entry, "seats", None) or getattr(entry, "seat_count", None)
    elif not isinstance(entry, bool):
        seats = entry
    count = _count(seats)
    if not code and not count:
        return None
    return {"code": code, "name": name, "seats": count}


def _profile_from_value(raw: Any, ladder: Mapping[str, Any]) -> dict[str, Any] | None:
    """Normalize a preset code, preset name, seat count or profile object."""
    if raw is None or isinstance(raw, bool):
        return None
    if hasattr(raw, "to_dict") and callable(getattr(raw, "to_dict")):
        try:  # a preset object (ProfilePreset) -> the same shape as a board dict
            raw = raw.to_dict()
        except Exception:
            pass
    if isinstance(raw, Mapping):
        code_raw = (
            raw.get("code") or raw.get("id") or raw.get("profile") or raw.get("key")
            or raw.get("preset") or raw.get("name") or raw.get("slug")
        )
        name_raw = raw.get("display_name") or raw.get("name") or raw.get("title") or raw.get("label")
        seats_raw = raw.get("seats", raw.get("seat_count", raw.get("seats_total")))
        matched = _profile_from_value(code_raw, ladder)
        if matched is None and name_raw is not None and name_raw != code_raw:
            matched = _profile_from_value(name_raw, ladder)
        if matched is not None:
            if seats_raw is not None and _count(seats_raw):
                matched = dict(matched, seats=_count(seats_raw))
            if name_raw and not matched.get("name"):
                matched = dict(matched, name=str(name_raw).strip())
            return matched
        count = _count(seats_raw)
        if count:
            name = str(name_raw or "").strip()
            return {"code": "", "name": name or "custom", "seats": count}
        return None

    token = str(raw).strip()
    if not token:
        return None
    upper = token.upper()
    # An explicit preset code anywhere in the value ("P7", "p7 team", "P07").
    for found in re.findall(r"P\d+", upper):
        code = found if found in ladder else f"P{int(found[1:]):d}"
        if code in ladder:
            return _ladder_entry(code, ladder[code])
    # A preset name ("Team", "studio", "P12 Studio").
    words = token.lower().replace("_", " ").replace("-", " ").split()
    for code, entry in ladder.items():
        parts = _ladder_entry(code, entry) or {}
        name = str(parts.get("name") or "").strip().lower()
        if name and name in words:
            return parts
    # A bare seat count ("7", "128").
    count = _count(token) if token.isdigit() else 0
    if count:
        for code, entry in ladder.items():
            parts = _ladder_entry(code, entry) or {}
            if parts.get("seats") == count:
                return parts
        return {"code": "", "name": "custom", "seats": count}
    return None


def _profile_from_sources(data: Mapping[str, Any]) -> Any:
    """A seat profile recorded on the board for this swarm, if any.

    ``capacity.profile`` is deliberately not read: the board's capacity slice names
    the engine's decode shape, not the team's seat preset.
    """
    for src in (data, _digest_source(data)):
        if not isinstance(src, Mapping):
            continue
        for key in _PROFILE_KEYS:
            value = src.get(key)
            if value not in (None, "", {}, []):
                return value
    return None


def _profile_from_module(config: Mapping[str, Any]) -> Any:
    """The profile the host module calls active, resolved with the runtime config."""
    mod = _profile_mod()
    if mod is None:
        return None
    for fn_name in ("current_profile", "active_profile", "get_active_profile"):
        fn = getattr(mod, fn_name, None)
        if not callable(fn):
            continue
        for call in (lambda: fn(config), lambda: fn()):
            try:
                value = call()
            except TypeError:
                continue
            except Exception:
                break
            if value not in (None, "", {}, []):
                return value
            break
    for attr in ("ACTIVE_PROFILE", "CURRENT_PROFILE"):
        value = getattr(mod, attr, None)
        if value not in (None, "", {}, []):
            return value
    return None


def _runtime_config() -> Mapping[str, Any]:
    try:
        rc = _rs.get_runtime_config()
    except Exception:
        return {}
    return rc if isinstance(rc, Mapping) else {}


def _profile_from_config(config: Mapping[str, Any]) -> Any:
    for key in _PROFILE_KEYS:
        value = config.get(key)
        if value not in (None, "", {}, []):
            return value
    return None


def _active_profile(data: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The active seat profile (code, name, seats) or None when nothing names one."""
    try:
        mod = _profile_mod()
        ladder = _ladder_from(mod) or dict(_SEAT_LADDER)
        config = _runtime_config()
        for raw in (
            _profile_from_sources(data if isinstance(data, Mapping) else {}),
            _profile_from_config(config),
            _profile_from_module(config),
        ):
            info = _profile_from_value(raw, ladder)
            if info is not None and (info.get("code") or info.get("seats")):
                return info
    except Exception as exc:  # noqa: BLE001 - status must never fail on profile lookup
        _rs.logger.debug("hermes-swarm status profile unavailable: %s", exc)
    return None


def _profile_line(info: Mapping[str, Any]) -> str:
    code = str(info.get("code") or "").strip()
    name = str(info.get("name") or "").strip()
    bits = [code] if code else []
    if name and name != code:
        bits.append(name)
    label = " ".join(bits) or "custom"
    seats = _count(info.get("seats"))
    if seats:
        label += f" · {seats} seat{'s' if seats != 1 else ''}"
    return f"Profile    {label}"


def _tools_module() -> Any:
    """The ``tools`` facade module, resolved by name (never by attribute)."""
    name = f"{__package__}.tools" if __package__ else "tools"
    try:
        return importlib.import_module(name)
    except Exception:  # pragma: no cover - a host without the facade keeps the process cwd
        return None


def _agent_cwd() -> Path:
    """The user session's working directory, not the gateway daemon's (v28 Wave 28.1B)."""
    mod = _tools_module()
    fn = getattr(mod, "resolve_agent_cwd", None) if mod is not None else None
    if callable(fn):
        try:
            text = str(fn() or "").strip()
            if text:
                return Path(text)
        except Exception:  # pragma: no cover - fall through to the process cwd
            pass
    return Path.cwd()


def _spaces_submodule(name: str) -> Any:
    """Import ``_spaces.<name>`` (Wave 28.3) in package or flat load mode."""
    root_pkg = (__package__ or "").strip()
    if root_pkg:
        try:
            return importlib.import_module(f"{root_pkg}._spaces.{name}")
        except Exception:
            pass
    try:
        root = str(Path(__file__).resolve().parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module(f"_spaces.{name}")
    except Exception:
        return None


def _command_conversation_key(session: str) -> str:
    """Conversation id for space bindings: env/room map, falling back to the session id."""
    try:
        env_fn = getattr(_rs, "_conversation_env", None)
        if callable(env_fn):
            conv = str(env_fn() or "").strip()
            if conv:
                return conv
    except Exception:
        pass
    if session:
        try:
            room_fn = getattr(_rs, "_room_key_for_session", None)
            if callable(room_fn):
                room = str(room_fn(session) or "").strip()
                if room:
                    return room
        except Exception:
            pass
    return session


def _command_cwd(ctx: Any = None) -> Path:
    """Session cwd for space commands: ctx.session_cwd first, then the gateway-safe resolver."""
    getter = getattr(ctx, "session_cwd", None) if ctx is not None else None
    if callable(getter):
        try:
            text = str(getter() or "").strip()
            if text and Path(text).is_dir():
                return Path(text)
        except Exception:
            pass
    return _agent_cwd()


def _spaces_direct_rest(raw: str) -> tuple[str, str] | None:
    """``(verb, rest)`` for /swarm init|space|pack, or ``None`` when it is a goal."""
    words = (raw or "").split()
    if not words:
        return None
    head = words[0].lower()
    if head == "space":
        sub = words[1].lower() if len(words) > 1 else "list"
        if sub in ("list", "ls", "save", "attach", "detach"):
            return "space", " ".join(words[1:]).strip()
        return None
    if head == "init":
        rest_words = [w.lower() for w in words[1:]]
        if all(w in ("--link", "link", "--non-interactive", "--yes", "-y") for w in rest_words):
            return "init", " ".join(words[1:]).strip()
        return None
    if head in ("pack", "packs"):
        if len(words) > 1 and words[1].lower() in ("export", "import"):
            return "pack", " ".join(words[1:]).strip()
        return None
    return None


def _space_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm space list / save <name> / attach <name> / detach`."""
    resolver = _spaces_submodule("resolver")
    if resolver is None:
        return "hermes-swarm: Topic Spaces are unavailable in this build (spaces resolver not loaded)."
    words = (rest or "").split()
    sub = words[0].lower() if words else "list"
    conv = _command_conversation_key(session)
    try:
        if sub in ("list", "ls"):
            data = dict(resolver.list_spaces(conversation_id=conv, session_id=session) or {})
            lines = ["Topic Spaces & Named Spaces", f"  root        {data.get('spaces_root') or ''}"]
            cur = data.get("current") or {}
            if cur:
                label = str(cur.get("kind") or "topic")
                name = str(cur.get("space_name") or "").strip()
                suffix = f" · {name}" if name else ""
                lines.append(f"  current     {cur.get('space_path')} ({label}{suffix})")
            else:
                lines.append("  current     (this chat has no space yet; one is created on first use)")
            named = list(data.get("named") or [])
            if named:
                lines.append("  named spaces:")
                for item in named[:20]:
                    lines.append(f"    · {item.get('name')}  {item.get('space_path')}")
            bindings = list(data.get("bindings") or [])
            lines.append(f"  bindings    {len(bindings)} conversation(s)")
            lines.append("  /swarm space save <name> promotes this Topic Space; attach/detach switches chats.")
            return "\n".join(lines)
        if sub == "save":
            name = words[1] if len(words) > 1 else ""
            if not name:
                return "Usage: /swarm space save <name>"
            topic = " ".join(words[2:]).strip() if len(words) > 2 else ""
            res = dict(
                resolver.save_space(
                    conv,
                    name,
                    session_id=session,
                    topic=topic,
                    cwd=_command_cwd(ctx),
                    ctx=ctx,
                )
                or {}
            )
            if not res.get("ok"):
                return f"hermes-swarm: could not save space — {_rs._flat(res.get('error') or 'refused', 160)}."
            return (
                f"Named Space saved · {res.get('space_name') or name}\n"
                f"  path        {res.get('space_path')}\n"
                "  permanent; it survives chat deletion and can be attached with /swarm space attach <name>."
            )
        if sub == "attach":
            name = words[1] if len(words) > 1 else ""
            if not name:
                return "Usage: /swarm space attach <name>"
            res = dict(resolver.attach_space(conv, name, session_id=session) or {})
            if not res.get("ok"):
                return f"hermes-swarm: could not attach space — {_rs._flat(res.get('error') or 'refused', 160)}."
            return (
                f"Attached to Named Space · {res.get('space_name') or name}\n"
                f"  path        {res.get('space_path')}\n"
                "  /swarm space detach returns this chat to the default workspace."
            )
        if sub == "detach":
            res = dict(resolver.detach_space(conv, session_id=session) or {})
            if not res.get("ok"):
                return f"hermes-swarm: could not detach space — {_rs._flat(res.get('error') or 'refused', 160)}."
            prev = (res.get("previous") or {}).get("space_path") if isinstance(res.get("previous"), Mapping) else ""
            if res.get("detached"):
                return (
                    "Detached from space\n"
                    f"  was         {prev or '(unknown)'}\n"
                    + ("  purged      ephemeral Topic Space removed\n" if res.get("purged_topic") else "")
                    + "  this chat now resolves its own workspace again."
                )
            return "This chat is not attached to any space."
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        return f"hermes-swarm: space command failed ({_rs._flat(str(exc), 140)})."
    return "Usage: /swarm space list / save <name> / attach <name> / detach"


def _write_project_interaction_mode(swarm_dir: Path, mode: str) -> bool:
    """Persist ``interaction_mode`` into ``.swarm/project.yaml`` (the live cascade reader)."""
    target = Path(swarm_dir) / "project.yaml"
    try:
        text = target.read_text(encoding="utf-8") if target.is_file() else ""
    except Exception:
        text = ""
    new = re.sub(r"(?m)^interaction_mode:\s*\S+\s*$", f"interaction_mode: {mode}", text)
    if new == text and "interaction_mode:" not in text:
        new = text.rstrip() + ("\n" if text.strip() else "") + f"interaction_mode: {mode}\n"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(new, encoding="utf-8")
    except Exception:
        return False
    try:
        cascade = _spaces_submodule("cascade")
        invalidate = getattr(cascade, "invalidate_cascade_cache", None) if cascade is not None else None
        if callable(invalidate):
            invalidate()
    except Exception:
        pass
    return True


def _init_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm init [--link] [--non-interactive]` — create the ``.swarm`` tree.

    Wave 28.6B: when the host offers ``ctx.ask_choice`` the command asks two quick questions
    (interaction mode, linking instruction files) and writes the answer into ``project.yaml``.
    Hosts without it (and ``--non-interactive`` / ``--link``) keep the one-shot behaviour.
    """
    resolver = _spaces_submodule("resolver")
    if resolver is None:
        return "hermes-swarm: /swarm init is unavailable in this build (spaces resolver not loaded)."
    words = (rest or "").split()
    link = any(w.lower() in ("--link", "link") for w in words)
    non_interactive = any(w.lower() in ("--non-interactive", "--yes", "-y") for w in words)
    ask = getattr(ctx, "ask_choice", None) if ctx is not None else None
    interactive = callable(ask) and not non_interactive and not link
    chosen_mode = ""
    cwd = _command_cwd(ctx)
    if interactive:
        try:
            mode_pick = ask(
                "Interaction mode for this project?",
                [
                    {
                        "value": "pyramid",
                        "label": "Pyramid (recommended)",
                        "description": "You talk only to Primary; the team runs underneath.",
                    },
                    {
                        "value": "room",
                        "label": "Room",
                        "description": "Direct group chat with every agent and specialist.",
                    },
                ],
            )
        except Exception:
            mode_pick = None
        if isinstance(mode_pick, str) and mode_pick.strip().lower() in ("pyramid", "room"):
            chosen_mode = mode_pick.strip().lower()
        detected_pre: list[str] = []
        try:
            detected_pre = list(resolver.detect_instruction_files(cwd) or [])
        except Exception:
            detected_pre = []
        if detected_pre:
            try:
                link_pick = ask(
                    "Link existing instruction files into .swarm/wiki/INSTRUCTIONS.md?",
                    [
                        {"value": "link", "label": "Link them", "description": ", ".join(detected_pre)},
                        {"value": "skip", "label": "Skip", "description": "Leave them untouched"},
                    ],
                )
            except Exception:
                link_pick = None
            if isinstance(link_pick, str) and link_pick.strip().lower() in ("link", "yes", "true"):
                link = True
    conv = _command_conversation_key(session)
    try:
        res = dict(
            resolver.init_space(
                cwd=cwd,
                session_id=session,
                conversation_id=conv,
                link=link,
                ctx=ctx,
            )
            or {}
        )
    except Exception as exc:  # noqa: BLE001
        return f"hermes-swarm: init failed ({_rs._flat(str(exc), 140)})."
    if not res.get("ok"):
        return f"hermes-swarm: init failed — {_rs._flat(res.get('error') or 'refused', 160)}."
    swarm_dir = Path(str(res.get("swarm_dir") or (Path(str(res.get("space_path") or cwd)) / ".swarm")))
    space_path = Path(str(res.get("space_path") or cwd))
    try:
        is_in_repo_swarm = swarm_dir.resolve() == (space_path / ".swarm").resolve()
    except Exception:
        is_in_repo_swarm = False
    mode_saved = ""
    if chosen_mode and _write_project_interaction_mode(swarm_dir, chosen_mode):
        mode_saved = chosen_mode
    lines = [
        "Swarm workspace initialized",
        f"  kind        {res.get('kind')}",
        f"  space       {res.get('space_path')}",
        f"  control     {res.get('swarm_dir')}",
    ]
    if mode_saved:
        mode_dest = ".swarm/project.yaml" if is_in_repo_swarm else str(swarm_dir / "project.yaml")
        note = " (Room: direct @agent chat is on)" if mode_saved == "room" else " (Pyramid: you talk to Primary)"
        lines.append(f"  mode        {mode_saved} · saved to {mode_dest}{note}")
    if res.get("hidden"):
        lines.append("  storage     hidden_in_bus (zero files written to the project root)")
    detected = list(res.get("detected_instructions") or [])
    if detected:
        wiki_dest = ".swarm/wiki/INSTRUCTIONS.md" if is_in_repo_swarm else str(swarm_dir / "wiki" / "INSTRUCTIONS.md")
        note = f" · linked into {wiki_dest}" if res.get("linked") else " · optional: /swarm init --link"
        lines.append("  detected    " + ", ".join(detected) + note)
    else:
        lines.append("  detected    none (AGENTS.md / CLAUDE.md / .claude / .cursorrules optional)")
    lines.append("  next        tiny: project.yaml · local.yaml · PINNED.md · brain/ roles/ workflows/ rubrics/ templates/ wiki/ tools/ outbox/")
    return "\n".join(lines)


def _pack_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm pack export|import <file.swarm.yaml> | tools | approve <rel>` — portable ``.swarm`` bundles."""
    resolver = _spaces_submodule("resolver")
    packs = _spaces_submodule("packs")
    if resolver is None or packs is None:
        return "hermes-swarm: /swarm pack is unavailable in this build (packs not loaded)."
    words = (rest or "").split()
    op = words[0].lower() if words else ""
    if op not in ("export", "import", "tools", "approve") or (op in ("export", "import", "approve") and len(words) < 2):
        return "Usage: /swarm pack export|import <file.swarm.yaml> | tools | approve <rel>"
    raw_arg = " ".join(words[1:]).strip()
    conv = _command_conversation_key(session)
    cwd = _command_cwd(ctx)
    try:
        rec = dict(
            resolver.resolve_space(
                cwd=cwd,
                session_id=session,
                conversation_id=conv,
                create=(op in ("export", "import")),
                ctx=ctx,
            )
            or {}
        )
        if not rec.get("ok"):
            return f"hermes-swarm: pack failed — {_rs._flat(rec.get('error') or 'no workspace', 140)}."
        kind = str(rec.get("kind") or "project")
        space_path = Path(str(rec.get("space_path") or cwd))
        swarm_dir = str(rec.get("swarm_dir") or (space_path / ".swarm"))
        if op == "tools":
            list_fn = getattr(packs, "list_quarantined_tools", None)
            if not callable(list_fn):
                return "hermes-swarm: pack tools listing is unavailable in this build."
            entries = list(list_fn(swarm_dir) or [])
            if not entries:
                return f"Swarm pack tools · none quarantined in {swarm_dir}"
            lines = [f"Swarm pack tools · {len(entries)} entry(ies) in {swarm_dir}"]
            for entry in entries:
                if not isinstance(entry, Mapping):
                    continue
                status = "quarantined" if entry.get("quarantined", True) else "approved"
                lines.append(f"  - {entry.get('path') or '<unknown>'} · {status}")
            if any(isinstance(e, Mapping) and e.get("quarantined", True) for e in entries):
                lines.append("  approve   /swarm pack approve <rel>")
            return "\n".join(lines)
        if op == "approve":
            approve_fn = getattr(packs, "approve_pack_tool", None)
            if not callable(approve_fn):
                return "hermes-swarm: pack tool approval is unavailable in this build."
            res = dict(approve_fn(swarm_dir, raw_arg, owner_approved=True, approved_by=_CLI_APPROVER) or {})
            if not res.get("ok"):
                return f"hermes-swarm: pack approve failed — {_rs._flat(res.get('error') or 'refused', 160)}."
            return f"Swarm pack tool approved · {res.get('path')}\n  by          {_CLI_APPROVER}\n  quarantined false"
        target = Path(raw_arg).expanduser()
        if not target.is_absolute():
            base = cwd if kind == "project" else space_path
            target = base / target
        kwargs: dict[str, Any] = {
            "swarm_dir": swarm_dir,
        }
        if kind == "project":
            kwargs["project_root"] = str(space_path)
            if rec.get("project_storage"):
                kwargs["project_storage"] = str(rec.get("project_storage"))
        else:
            kwargs["space_path"] = str(space_path)
        if op == "export":
            res = dict(packs.export_pack(str(target), **kwargs) or {})
            if not res.get("ok"):
                return f"hermes-swarm: pack export failed — {_rs._flat(res.get('error') or 'refused', 160)}."
            return (
                f"Swarm pack exported · {res.get('name')}\n"
                f"  file        {res.get('path')}\n"
                f"  files       {int(res.get('count') or 0)} (local.yaml, outbox/, tools/ and secrets excluded)\n"
                f"  bytes       {int(res.get('bytes') or 0)}"
            )
        res = dict(packs.import_pack(str(target), **kwargs) or {})
        if not res.get("ok"):
            return f"hermes-swarm: pack import failed — {_rs._flat(res.get('error') or 'refused', 160)}."
        return (
            f"Swarm pack imported · {res.get('name') or target.name}\n"
            f"  target      {res.get('swarm_dir')}\n"
            f"  files       {int(res.get('count') or 0)}"
            + (f" · skipped {len(res.get('skipped') or [])}" if res.get("skipped") else "")
        )
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        return f"hermes-swarm: pack {op} failed ({_rs._flat(str(exc), 140)})."


def _watchdog_module() -> Any:
    """The ``watchdog`` facade module (resolved by name, never by attribute).

    ``runtime_state`` forwards ``_watchdog`` to the ``_watchdog`` *subpackage* once the plugin
    package is registered, so ``_rs._watchdog()`` is not callable at status time; importing the
    facade by name keeps this consumer working in both package and bare import modes.
    """
    name = f"{__package__}.watchdog" if __package__ else "watchdog"
    try:
        return importlib.import_module(name)
    except Exception:  # pragma: no cover - status must never fail on a missing facade
        return None


def _watchdog_health() -> dict[str, Any] | None:
    """Live watchdog health for status consumers (fail-safe; ``None`` when unavailable)."""
    try:
        wd = _watchdog_module()
        fn = getattr(wd, "health", None) if wd is not None else None
        if not callable(fn):
            return None
        out = fn()
        return dict(out) if isinstance(out, Mapping) else None
    except Exception as exc:  # noqa: BLE001 - status must never fail on a health read
        _rs.logger.debug("hermes-swarm status watchdog health unavailable: %s", exc)
        return None


def _watchdog_health_line(health: Mapping[str, Any] | None = None) -> str:
    """One line of user-facing truth when the self-healing daemon is not healthy.

    A watchdog that was never started (no swarm yet) is silence, not a warning: only a
    daemon that has run and then stopped, stalled, or is shutting down is surfaced, so a
    wedged supervisor can no longer look like a hung swarm with no explanation.
    """
    h = health if isinstance(health, Mapping) else _watchdog_health()
    if not h or h.get("healthy"):
        return ""
    started = bool(h.get("iterations") or h.get("sweeps") or h.get("thread_alive"))
    if not started:
        return ""
    reason = str(h.get("reason") or "")
    if reason == "thread_dead":
        detail = "stopped — no further progress checks or nudges"
    elif reason == "stopping":
        detail = "stopping with the gateway"
    else:
        detail = f"no sweep for {float(h.get('sweep_age_s') or 0.0):.0f}s (self-healing delayed)"
    return f"Watchdog   {detail} — restart the gateway if this persists"


def _render_digest(data: dict[str, Any], *, show_ref: bool = False) -> str:
    """Human digest: goal, phase, workers, what needs the user, and one next action."""
    counts, members = _digest_counts(data)
    phase = _digest_phase(data)
    goal = _digest_goal(data) or "(no goal recorded yet)"

    done = _count(counts.get("done"))
    total = _count(data.get("steps_total"))
    if not total:
        total = sum(_count(v) for v in counts.values())
    workers = _count(members.get("active")) + _count(members.get("spawning"))
    if not workers and not members:
        workers = len([m for m in (data.get("members") or []) if isinstance(m, Mapping) and str(m.get("state")) == "active"])

    phase_bits = [_phase_badge(phase)]
    phase_bits.append(f"{done} of {total} tasks done" if total else "no tasks planned yet")
    if phase != "finished":
        phase_bits.append(
            f"{workers} teammate{'s' if workers != 1 else ''} working" if workers else "no teammates yet"
        )

    blocked = _count(counts.get("blocked")) + _count(counts.get("waiting"))
    failed = _count(counts.get("failed"))
    orphans = _count(data.get("orphaned_count"))
    human_needs, human_next = _awaiting_line(_digest_awaiting(data))
    if human_needs:
        needs = human_needs
    elif blocked:
        needs = (
            f"{blocked} task{'s' if blocked != 1 else ''} blocked — "
            "/swarm reply <answer> unblocks a question, /swarm status --verbose shows which"
        )
    elif failed:
        needs = f"{failed} task{'s' if failed != 1 else ''} failed — /swarm status --verbose shows which"
    elif orphans:
        needs = f"{orphans} teammate{'s' if orphans != 1 else ''} stopped responding — /swarm status --verbose lists them"
    else:
        needs = "nothing right now"

    if human_needs:
        nxt = human_next
        if phase == "paused":
            nxt = f"{human_next}, then /swarm resume"
    elif phase == "paused":
        nxt = "/swarm resume to carry on, or /swarm stop to end it"
    elif phase == "finished":
        nxt = "/swarm <goal> starts a new one · /swarm undo reverts this one"
    elif needs != "nothing right now":
        nxt = "reply here with your answer, or /swarm status --verbose shows the detail"
    else:
        nxt = "/swarm status --verbose shows the board · /swarm nudge @<lane> keeps it moving"

    lines = [
        f"Swarm · {goal}",
        f"Phase      {' · '.join(phase_bits)}",
    ]
    campaign = data.get("campaign")
    round_line = _round_line(campaign if isinstance(campaign, Mapping) else {})
    if round_line:
        # "Round      2 of 5 · running" — the label already says round, so drop the echo.
        lines.append(f"Round      {round_line[6:] if round_line.startswith('Round ') else round_line}")
    profile = _active_profile(data)
    if profile:
        lines.append(_profile_line(profile))
    topo_line = _topology_line(data)
    if topo_line:
        lines.append(topo_line)
    health_line = _watchdog_health_line()
    if health_line:
        lines.append(health_line)
    lines += [
        f"Needs you  {needs}",
        f"Next       {nxt}",
    ]
    if show_ref:
        ref = str(data.get("scope_id") or _digest_source(data).get("scope_id") or "").strip()
        if ref:
            lines.append(f"Swarm id   {ref} (use it with /swarm-status <id>)")
    return "\n".join(lines)


def _render_detail(data: dict[str, Any]) -> str:
    """The board view behind ``/swarm status --verbose``."""
    lines: list[str] = []

    topo_line = _topology_line(data)
    if topo_line:
        lines.append(topo_line)

    steps = data.get("steps") or []
    if steps:
        lines.append("Steps:")
        for s in steps[: _rs.ROSTER_DISPLAY_CAP]:
            lines.append(
                f"  - #{s.get('step_id')} {s.get('name')} [{s.get('role_profile') or s.get('role')}] "
                f"{s.get('status')} (attempt {s.get('attempt', 1)}/{s.get('max_attempts', 2)})"
            )

    roster = data.get("roster") or data.get("members") or []
    if roster:
        lines.append("Members:")
        for m in roster[: _rs.ROSTER_DISPLAY_CAP]:
            short = _rs._short_id(str(m.get("child_session") or m.get("child") or ""))
            lines.append(
                f"  - {short} [{m.get('role_name') or m.get('role') or m.get('role_profile')}] {m.get('state')}"
            )

    claims = data.get("claims") or []
    if claims:
        lines.append("Claims:")
        for c in claims[:10]:
            lines.append(
                f"  - {_rs._flat(c.get('item'), 100)} held by "
                f"{_rs._short_id(str(c.get('holder_session') or c.get('holder') or ''))}"
            )

    recent = data.get("recent") or data.get("messages") or []
    if recent:
        lines.append("Recent:")
        for msg in recent[-10:]:
            badge = _ref_badge(msg.get("board_seq") or msg.get("seq") or msg.get("id"))
            lines.append(
                f"  - {badge + ' ' if badge else ''}[{_message_badge(msg.get('kind'))}] "
                f"{_rs._flat(msg.get('sender_name') or msg.get('sender'), 32)}: "
                f"{_rs._flat(msg.get('body') or msg.get('preview'), 120)}"
            )

    # OPS-06: the self-healing daemon's own state is part of the board, not a hidden global.
    health = _watchdog_health()
    if health:
        lines.append("Watchdog:")
        if health.get("healthy"):
            state_txt = "healthy"
        else:
            state_txt = f"degraded ({health.get('reason') or 'unknown'})"
        bits = [state_txt, f"{int(health.get('sweeps') or 0)} sweep(s)"]
        if int(health.get("restarts") or 0):
            bits.append(f"{int(health.get('restarts') or 0)} restart(s)")
        if int(health.get("closing_recovered") or 0):
            bits.append(f"{int(health.get('closing_recovered') or 0)} stuck close(s) recovered")
        if health.get("last_error"):
            bits.append(f"last error: {_rs._flat(health.get('last_error'), 120)}")
        lines.append("  - " + " · ".join(bits))
    return "\n".join(lines)


def _dispatch_scope(ctx: Any, args: dict[str, Any], session: str) -> Any:
    out = ctx.dispatch_tool("hive_scope", args, session_id=session)
    return json.loads(out) if isinstance(out, str) else out


def _no_swarm_text(ref: str = "") -> str:
    lead = (
        f"No swarm called {ref} in this chat."
        if ref
        else "No swarm is running in this chat yet."
    )
    return (
        f"{lead}\n"
        "  start one:    /swarm <goal>\n"
        "  for example:  /swarm add a settings page with tests\n"
    )


def _scope_error(data: Any) -> str:
    return str((data.get("error") if isinstance(data, Mapping) else "") or "")


def _status_text(
    ctx: Any,
    session: str,
    ref: str = "",
    *,
    verbose: bool = False,
    show_ref: bool = False,
) -> str:
    args: dict[str, Any] = {"action": "status"}
    if ref:
        args["scope_id"] = ref
    if verbose:
        args["compact"] = False
    try:
        data = _dispatch_scope(ctx, args, session)
    except Exception as exc:
        return f"hermes-swarm: could not read the swarm just now ({exc}). Try /swarm status again."
    if not isinstance(data, Mapping) or not data.get("ok"):
        err = _scope_error(data)
        if "not authorized" in err.lower():
            return (
                f"That swarm ({ref}) belongs to another chat.\n"
                "  /swarm status shows the swarm in this one."
            )
        if ref or err:
            return _no_swarm_text(ref)
        return _no_swarm_text()
    payload = dict(data)
    if not isinstance(payload.get("awaiting"), Mapping):
        awaiting = _board_needs_you(session, str(payload.get("scope_id") or ref or ""))
        if awaiting:
            campaign = awaiting.pop("campaign", None)
            awaiting.pop("source", None)
            if isinstance(campaign, Mapping) and campaign and not isinstance(payload.get("campaign"), Mapping):
                payload["campaign"] = dict(campaign)
            payload["awaiting"] = awaiting
    topo_info = _topology_info(payload, session=session, ref=str(payload.get("scope_id") or ref or ""))
    if topo_info:
        for key in ("mode", "reason", "critical_steps", "total_steps", "parallel_speedup_factor"):
            if topo_info.get(key) is not None:
                if key == "mode":
                    payload.setdefault("topology", topo_info["mode"])
                elif key == "reason":
                    payload.setdefault("topology_reason", topo_info["reason"])
                else:
                    payload.setdefault(key, topo_info[key])
    if not verbose:
        return _render_digest(payload, show_ref=show_ref)
    detail = _render_detail(payload)
    head = _render_digest(payload, show_ref=True)
    return head + ("\n\n" + detail if detail else "")


def _stop_swarm(ctx: Any, session: str, *, verb: str = "stop") -> str:
    # Unified cancel/stop contract (EL-03): /swarm stop|cancel|kill routes to action='cancel'
    # so cancelled scopes never run integrate_scope_worktrees or fold verified=True.
    payload: dict[str, Any] = {"action": "cancel", "reason": f"user /swarm {verb or 'stop'}"}
    try:
        data = _dispatch_scope(ctx, payload, session)
    except Exception as exc:
        return (
            f"hermes-swarm: could not stop the swarm ({exc}).\n"
            "  /swarm pause gives you your tools back without ending it."
        )
    if isinstance(data, Mapping) and data.get("ok"):
        if session:
            _rs.mark_swarm_opt_out(session)
            sc_id = str(data.get("scope_id") or "")
            if sc_id:
                with contextlib.suppress(Exception):
                    _rs.set_scope_suspended(sc_id, True)
                with contextlib.suppress(Exception):
                    from _hooks import db_conn as _dbc_cmd
                    _dbc_cmd.clear_scope_budget_freeze_ram(sc_id)
            with contextlib.suppress(Exception):
                _rs._session_coords_pop(session)
        rich = _render_close_summary(data, fallback="")
        if rich:
            return rich
        return "Swarm cancelled — no merge was run, and this chat is back to normal.\n  /swarm <goal> starts a new one."
    err = _scope_error(data)
    if not err or "no active" in err.lower() or "not found" in err.lower():
        return "No swarm is running in this chat.\n  /swarm <goal> starts one."
    return (
        f"hermes-swarm: could not stop the swarm ({err}).\n"
        "  /swarm pause gives you your tools back without ending it."
    )


def _pause_swarm(ctx: Any, session: str, *, via: str = "pause") -> str:
    if session:
        try:
            data = _dispatch_scope(ctx, {"action": "suspend", "reason": f"user /swarm {via}"}, session)
            if isinstance(data, Mapping) and data.get("ok"):
                _rs.mark_swarm_opt_out(session)
                if data.get("scope_id"):
                    _sc_pause = str(data["scope_id"])
                    _rs.set_scope_suspended(_sc_pause, True)
                    with contextlib.suppress(Exception):
                        from _hooks import db_conn as _dbc_cmd
                        _dbc_cmd.clear_scope_budget_freeze_ram(_sc_pause)
                with contextlib.suppress(Exception):
                    _rs._session_coords_pop(session)
            else:
                err = _scope_error(data)
                if err and "no active" not in err.lower() and "not found" not in err.lower():
                    return f"hermes-swarm: could not pause the swarm ({err})."
                _rs.mark_swarm_opt_out(session)
        except Exception as exc:
            return f"hermes-swarm: could not pause the swarm ({exc})."
    return (
        "Swarm paused — swarm mode is disarmed for this session, so your own tools work again.\n"
        "  /swarm resume picks the work back up · /swarm stop ends it"
    )


def _resume_swarm(ctx: Any, session: str) -> str:
    if not session:
        return (
            "hermes-swarm: cannot resume — this chat's session is not resolved yet.\n"
            "  /swarm <goal> starts a swarm here instead."
        )
    try:
        data = _dispatch_scope(ctx, {"action": "resume"}, session)
    except Exception as exc:
        return f"hermes-swarm: could not resume the swarm ({exc}). Try /swarm status."
    if isinstance(data, Mapping) and data.get("ok"):
        _rs.mark_swarm_opt_in(session, slash_or_skill=True, user_armed=True)
        _rs._clear_swarm_discovery(session)
        sc_id = str(data.get("scope_id") or "")
        if sc_id:
            _rs.set_scope_suspended(sc_id, False)
        with contextlib.suppress(Exception):
            sticky = getattr(_rs, "_STICKY_PROMPT_MODE", None)
            if isinstance(sticky, dict):
                sticky.pop(session, None)
        # LIFE2-03: the resume itself rebased clean warm worktrees onto the current HEAD; tell the
        # operator what moved, and which lanes were left alone because they hold uncommitted work.
        rebase = data.get("worktree_rebase") if isinstance(data.get("worktree_rebase"), Mapping) else {}
        rebased_n = len(rebase.get("rebased") or []) if rebase else 0
        dirty_n = len(rebase.get("dirty") or []) if rebase else 0
        conflict_n = len(rebase.get("conflicts") or []) if rebase else 0
        lines = ["Swarm resumed — the team is working, and the guard is back on until it pauses again."]
        if rebased_n:
            lines.append(f"  {rebased_n} clean lane worktree(s) were rebased onto your current commits.")
        if dirty_n:
            lines.append(f"  {dirty_n} lane worktree(s) have uncommitted work and were left untouched.")
        if conflict_n:
            lines.append(
                f"  {conflict_n} lane worktree(s) could not rebase (conflict); their branches are intact — "
                "resolve them in those folders before they land."
            )
        lines.append("  /swarm stop ends it.")
        return "\n".join(lines)
    err = _scope_error(data)
    if not err or "no active" in err.lower() or "not found" in err.lower():
        return "No paused swarm in this chat.\n  /swarm <goal> starts one."
    return f"hermes-swarm: could not resume the swarm ({err})."


def _history_rest(raw: str) -> str | None:
    """Arguments after ``/swarm history`` (or its ``past``/``archive`` aliases), else ``None``.

    Parsed before :func:`_split_verb` because history takes its own flags; treating it as a goal
    would launch a swarm whose goal is literally "history --all".
    """
    words = (raw or "").split()
    if not words:
        return None
    verb = _VERB_ALIASES.get(words[0].lower())
    if verb != "history":
        return None
    rest = " ".join(words[1:])
    # Only the canonical verb may swallow free text. A bare ``/swarm past`` / ``/swarm archive``
    # opens history, but ``/swarm past the tests`` stays a goal instead of becoming a search.
    if words[0].lower() != "history" and rest and not rest.lstrip().startswith("-"):
        return None
    return rest


_HISTORY_USAGE = (
    "Usage: /swarm history [--all] [--mine] [--pinned] [--limit N] [query]\n"
    "       /swarm history --inspect <swarm-id>\n"
    "  Lists past swarms for this repo (or every repo with --all), newest and pinned first.\n"
    "  Workers cannot read history: archived boards, verdicts and diffs are Primary-only.\n"
)


def _parse_history_args(rest: str) -> tuple[dict[str, Any] | None, str]:
    """Parse the flags after ``/swarm history``; ``(opts, "")`` or ``(None, usage_error)``."""
    opts: dict[str, Any] = {
        "repo": "current",
        "query": "",
        "mine_only": False,
        "pinned": None,
        "limit": 20,
        "inspect": "",
        "help": False,
    }
    words: list[str] = []
    tokens = (rest or "").split()
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        low = token.lower()
        if low in {"--all", "-a"}:
            opts["repo"] = "all"
        elif low in {"--current", "--repo-here"}:
            opts["repo"] = "current"
        elif low in {"--mine", "-m", "mine"}:
            opts["mine_only"] = True
        elif low in {"--pinned", "--pin", "-p"}:
            opts["pinned"] = True
        elif low in {"--unpinned", "--unpin"}:
            opts["pinned"] = False
        elif low in {"--inspect", "inspect", "--open", "open", "show"}:
            if idx + 1 >= len(tokens):
                return None, "--inspect needs a swarm id"
            opts["inspect"] = tokens[idx + 1].strip()
            idx += 1
        elif low.startswith("--inspect="):
            opts["inspect"] = token.split("=", 1)[1].strip()
        elif low in {"--limit", "-n"}:
            if idx + 1 >= len(tokens):
                return None, "--limit needs a number"
            raw_limit = tokens[idx + 1]
            idx += 1
            try:
                opts["limit"] = max(1, min(int(raw_limit), 100))
            except (TypeError, ValueError):
                return None, f"--limit expects a number, got {raw_limit!r}"
        elif low.startswith("--limit="):
            raw_limit = token.split("=", 1)[1]
            try:
                opts["limit"] = max(1, min(int(raw_limit), 100))
            except (TypeError, ValueError):
                return None, f"--limit expects a number, got {raw_limit!r}"
        elif low in {"--help", "-h", "help", "?"}:
            opts["help"] = True
        elif low.startswith("-") and low != "-":
            return None, f"unknown option {token!r}"
        else:
            words.append(token)
        idx += 1
    opts["query"] = " ".join(words).strip()
    return opts, ""


def _history_refusal(err: str) -> str:
    lowered = err.lower()
    if "owner-only" in lowered or "not authorized" in lowered or "unauthorized" in lowered:
        return (
            "Past swarms are owner-only — a swarm worker cannot read another session's history.\n"
            "  Ask the Primary (the chat that opened the swarm) for the record you need."
        )
    if "unavailable" in lowered or "not loaded" in lowered:
        return f"hermes-swarm: history is unavailable in this build ({err})."
    return f"hermes-swarm: could not read past swarms ({err})."


def _history_when(row: Mapping[str, Any]) -> str:
    stamp = str(row.get("closed_at") or row.get("created_at") or "")
    return stamp[:10] if stamp else ""


def _render_history(data: Mapping[str, Any], opts: Mapping[str, Any]) -> str:
    rows = [r for r in (data.get("swarms") or []) if isinstance(r, Mapping)]
    label = str(data.get("repo_label") or data.get("repo_root") or "").strip()
    where = "all repos" if str(data.get("repo") or opts.get("repo")) == "all" else (label or "this repo")
    if not rows:
        hint = (
            "  /swarm history --all looks across every repo in this profile."
            if str(opts.get("repo") or "current") != "all"
            else "  Close a swarm (/swarm stop) and it lands here."
        )
        return f"Past swarms · {where}\n  none yet for this filter.\n{hint}"
    lines = [f"Past swarms · {where} — {len(rows)} shown" + (" (more available)" if data.get("truncated") else "")]
    open_rows = 0
    for row in rows[:20]:
        sid = str(row.get("root_swarm_id") or row.get("swarm_id") or "")
        pinned = "★" if row.get("pinned") else " "
        if str(row.get("state") or "").lower() == "open":
            open_rows += 1
        state = "verified" if row.get("verified") else (str(row.get("state") or "closed") or "closed")
        done = _count(row.get("steps_done"))
        total = _count(row.get("steps_total"))
        progress = f"{done}/{total} tasks" if total else "no tasks"
        bits = [_rs._short_id(sid) or sid[:8], _history_when(row), state, progress]
        cost = float(row.get("cost_usd") or 0.0)
        if cost > 0:
            bits.append(f"${cost:.2f}")
        if row.get("mine"):
            bits.append("yours")
        if row.get("available") is False:
            bits.append("db pruned")
        goal = _rs._flat(row.get("goal"), 64).strip() or "(no goal recorded)"
        lines.append(f"  {pinned} {goal}")
        lines.append(f"    {' · '.join(b for b in bits if b)}")
    if open_rows:
        lines.append(f"  {open_rows} still open — /swarm status shows the live ones.")
    lines.append("  /swarm history --inspect <id> opens one · /swarm pin <id> keeps it, /swarm fork starts from it.")
    return "\n".join(lines)


def _render_history_inspect(data: Mapping[str, Any]) -> str:
    swarm = data.get("swarm") if isinstance(data.get("swarm"), Mapping) else {}
    swarm = swarm or {}
    sid = str(data.get("target_swarm_id") or swarm.get("root_swarm_id") or "")
    goal = _rs._flat(data.get("goal") or swarm.get("goal"), 140).strip() or "(no goal recorded)"
    state = "verified" if data.get("verified") else (str(data.get("state") or "closed") or "closed")
    lines = [f"Archived swarm · {goal}", f"  id         {sid}"]
    bits = [_history_when(swarm), state]
    done = _count(swarm.get("steps_done"))
    total = _count(swarm.get("steps_total"))
    if total:
        bits.append(f"{done}/{total} tasks")
    cost = float(data.get("cost_usd") or swarm.get("cost_usd") or 0.0)
    if cost > 0:
        bits.append(f"${cost:.2f}")
    tokens = _count(data.get("total_tokens") or swarm.get("total_tokens"))
    if tokens:
        bits.append(f"{tokens} tokens")
    if swarm.get("pinned"):
        bits.append("pinned")
    lines.append("  " + " · ".join(b for b in bits if b))
    if data.get("available") is False:
        lines.append("  board      pruned — metadata and verdict summary survive, rows are gone")
    summary = _rs._flat(data.get("summary"), 240).strip()
    if summary:
        lines.append(f"  summary    {summary}")
    verdicts = [v for v in (data.get("verdicts") or []) if isinstance(v, Mapping)]
    if verdicts:
        lines.append("  verdicts:")
        for v in verdicts[:8]:
            mark = str(v.get("verdict") or "recorded")
            lines.append(f"    - #{v.get('step_id') or '?'} {mark} · judge {v.get('judge') or '?'}")
    artifacts = [a for a in (data.get("artifacts") or []) if isinstance(a, Mapping)]
    diffs = [a for a in artifacts if str(a.get("type") or "").lower() in {"diff", "patch", "worktree_diff"}]
    if diffs:
        lines.append("  diffs:")
        for a in diffs[:8]:
            lines.append(f"    - {_rs._flat(a.get('name'), 80)} ({a.get('type')})")
    base = str(data.get("git_base_sha") or swarm.get("git_base_sha") or "")
    landed = str(data.get("git_landed_sha") or swarm.get("git_landed_sha") or "")
    branch = str(data.get("integrate_branch") or swarm.get("integrate_branch") or "")
    if base or landed:
        lines.append(f"  git        {base[:12] or '?'} → {landed[:12] or '?'}" + (f" on {branch}" if branch else ""))
    steps = data.get("steps") if isinstance(data.get("steps"), Mapping) else {}
    if steps:
        lines.append("  steps      " + " · ".join(f"{k} {v}" for k, v in list(steps.items())[:6]))
    lines.append("  /swarm status shows the live board · /swarm fork <seq> starts a new swarm from this one.")
    return "\n".join(lines)


def _history_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm history` — owner-only past swarms, or one archived swarm via ``--inspect``."""
    opts, usage_error = _parse_history_args(rest)
    if opts is None:
        return f"hermes-swarm: {usage_error}.\n\n{_HISTORY_USAGE}"
    if opts.get("help"):
        return _HISTORY_USAGE
    if opts.get("inspect"):
        try:
            data = _dispatch_scope(
                ctx, {"action": "inspect_archive", "target_swarm_id": opts["inspect"]}, session
            )
        except Exception as exc:
            return f"hermes-swarm: could not open that archived swarm ({exc}). Try /swarm history."
        if not isinstance(data, Mapping) or not data.get("ok"):
            err = _scope_error(data)
            if "not found" in err.lower() or "no archived swarm" in err.lower():
                return (
                    f"No archived swarm {opts['inspect']} in this profile.\n"
                    "  /swarm history --all lists every repo's swarms."
                )
            return _history_refusal(err) if err else "hermes-swarm: could not open that archived swarm."
        return _render_history_inspect(data)
    args: dict[str, Any] = {
        "action": "history",
        "repo": opts["repo"],
        "limit": opts["limit"],
    }
    if opts["query"]:
        args["query"] = opts["query"]
    if opts["mine_only"]:
        args["mine_only"] = True
    if opts["pinned"] is not None:
        args["pinned"] = bool(opts["pinned"])
    try:
        data = _dispatch_scope(ctx, args, session)
    except Exception as exc:
        return f"hermes-swarm: could not read past swarms ({exc}). Try again in a moment."
    if not isinstance(data, Mapping) or not data.get("ok"):
        return _history_refusal(_scope_error(data))
    return _render_history(data, opts)


_REVERSIBILITY_VERBS = frozenset({"undo", "harvest", "land", "export", "import"})


def _reversibility_rest(raw: str) -> tuple[str, str] | None:
    """``(verb, rest)`` for the v26.3 reversibility verbs, else ``None``.

    Parsed before :func:`_split_verb` because every one of them takes arguments; treating them as
    goals would launch a swarm whose goal is literally "undo --all".
    """
    words = (raw or "").split()
    if not words:
        return None
    verb = words[0].lower()
    if verb not in _REVERSIBILITY_VERBS:
        return None
    return verb, " ".join(words[1:]).strip()


def _scope_lifecycle_mod() -> Any:
    """Import the tools submodule in package or flat/bare mode (a command must never crash)."""
    try:
        from ._tools import scope_lifecycle as mod  # type: ignore[import-not-found]

        return mod
    except Exception:
        pass
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _tools import scope_lifecycle as mod  # type: ignore[no-redef]

        return mod
    except Exception:
        return None


def _reversibility_conn(session: str, scope_ref: str = ""):
    """Open the owning database and resolve the scope (any state: undo runs after a close)."""
    bus_m = _rs._bus_mod()
    if bus_m is None:
        return None, False, "", "swarm bus not loaded"
    try:
        conn, must_close = _rs._open_unpooled(session, scope_id=scope_ref)
    except Exception as exc:
        return None, False, "", str(exc)
    if conn is None:
        return None, False, "", "no swarm store for this session"
    scope_id = str(scope_ref or "").strip()
    if not scope_id:
        resolver = getattr(_rs, "_resolve_scope_for_session_any_state", None) or getattr(
            _rs, "_resolve_scope_for_session", None
        )
        try:
            scope_id = str(resolver(conn, session) or "") if callable(resolver) else ""
        except Exception:
            scope_id = ""
    if not scope_id:
        _rs._close_conn(conn, force_close=must_close)
        return None, False, "", "no swarm scope found for this session"
    if scope_ref:
        # An explicit reference from the same database is still owner/member scope: never let a
        # chat undo or export another session's swarm just by naming it.
        auth_fn = getattr(bus_m, "is_session_authorized_for_scope", None)
        if callable(auth_fn):
            try:
                allowed = bool(auth_fn(conn, scope_id, session))
            except Exception:
                allowed = False
            if not allowed:
                _rs._close_conn(conn, force_close=must_close)
                return None, False, "", "not authorized for that swarm"
    return conn, must_close, scope_id, ""


def _split_rev_args(rest: str) -> tuple[list[str], dict[str, Any]]:
    """Positionals + flags for undo/harvest/export/import (``--keep`` takes a path list)."""
    positional: list[str] = []
    flags: dict[str, Any] = {
        "keep": [], "all": False, "force": False, "json": False, "dry_run": False, "workstream": "",
        "external": False,
    }
    words = (rest or "").split()
    idx = 0
    while idx < len(words):
        word = words[idx]
        low = word.lower()
        if low in ("--all", "-a"):
            flags["all"] = True
        elif low in ("--force", "-f"):
            flags["force"] = True
        elif low in ("--json", "-j"):
            flags["json"] = True
        elif low in ("--dry-run", "--dry"):
            flags["dry_run"] = True
        elif low == "--external":
            flags["external"] = True
        elif low in ("--workstream", "-w"):
            idx += 1
            if idx < len(words):
                flags["workstream"] = words[idx].strip()
            continue
        elif low.startswith("--workstream="):
            flags["workstream"] = word.split("=", 1)[1].strip()
        elif low in ("--keep", "-k"):
            idx += 1
            while idx < len(words) and not words[idx].startswith("--"):
                flags["keep"].extend(p for p in re.split(r"[,\s]+", words[idx]) if p)
                idx += 1
            continue
        elif low.startswith("--keep="):
            flags["keep"].extend(p for p in re.split(r"[,\s]+", word.split("=", 1)[1]) if p)
        elif word.startswith("-"):
            flags.setdefault("unknown", []).append(word)
        else:
            positional.append(word)
        idx += 1
    return positional, flags


def _accepts_kwarg(fn: Any, name: str) -> bool:
    """True when *fn* declares *name* (or accepts ``**kwargs``); never raises."""
    try:
        params = inspect.signature(fn).parameters
    except Exception:
        return False
    if name in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _undo_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm undo [--all] [--keep <paths>] [--force] [--dry-run] [--external]`."""
    mod = _scope_lifecycle_mod()
    if mod is None or not (hasattr(mod, "undo_scopes") or hasattr(mod, "undo_scope_git")):
        return "hermes-swarm: undo is unavailable in this build (scope_lifecycle not loaded)."
    positional, flags = _split_rev_args(rest)
    scope_ref = positional[0] if positional else ""
    conn, must_close, scope_id, err = _reversibility_conn(session, scope_ref)
    if conn is None:
        return f"hermes-swarm: cannot undo — {err}."
    external = bool(flags.get("external"))
    undo_kwargs: dict[str, Any] = {
        "keep_paths": list(flags.get("keep") or []),
        "force": bool(flags.get("force")),
        "dry_run": bool(flags.get("dry_run")),
    }
    try:
        undo_fn = getattr(mod, "undo_scopes", None)
        git_fn = getattr(mod, "undo_scope_git", None)
        if external:
            # Prefer the explicit 28.20 external contract; fall back to a backend whose
            # undo_scopes inspects the caller frame (`rest`/`flags` stay in locals here).
            if callable(undo_fn) and _accepts_kwarg(undo_fn, "external"):
                res = undo_fn(
                    conn,
                    scope_id=scope_id,
                    all_scopes=bool(flags.get("all")),
                    external=True,
                    **undo_kwargs,
                )
            elif callable(getattr(mod, "undo_external", None)):
                res = mod.undo_external(conn, scope_id, dry_run=bool(flags.get("dry_run")))
            elif callable(git_fn) and _accepts_kwarg(git_fn, "external"):
                res = git_fn(conn, scope_id, external=True, **undo_kwargs)
            elif callable(undo_fn) and callable(getattr(mod, "_caller_requested_external", None)):
                res = undo_fn(
                    conn,
                    scope_id=scope_id,
                    all_scopes=bool(flags.get("all")),
                    **undo_kwargs,
                )
            else:
                return (
                    "hermes-swarm: external undo is unavailable in this build "
                    "(no external compensation API loaded)."
                )
        elif callable(undo_fn):
            res = undo_fn(
                conn,
                scope_id=scope_id,
                all_scopes=bool(flags.get("all")),
                **undo_kwargs,
            )
        elif callable(git_fn):
            res = git_fn(conn, scope_id, **undo_kwargs)
        else:
            return "hermes-swarm: undo is unavailable in this build (scope_lifecycle not loaded)."
    except Exception as exc:
        return f"hermes-swarm: undo failed ({exc})."
    finally:
        _rs._close_conn(conn, force_close=must_close)
    if not isinstance(res, Mapping):
        return "hermes-swarm: undo failed (unexpected response)."
    rows = [r for r in (res.get("scopes") or []) if isinstance(r, Mapping)]
    if not rows and (res.get("scope_id") or res.get("external")):
        rows = [res]
    if not res.get("ok") and not rows:
        return f"hermes-swarm: could not undo ({res.get('error') or 'unknown error'})."
    lines = [f"Undo · {scope_id}"]
    for row in rows:
        sid = str(row.get("scope_id") or scope_id)
        if not row.get("ok"):
            lines.append(f"  ✗ {_rs._short_id(sid) or sid}: {row.get('error') or 'failed'}")
            hint = row.get("dirty_paths") or []
            if hint:
                lines.append(f"    uncommitted in: {', '.join(str(p) for p in hint[:8])}")
            continue
        if row.get("noop"):
            lines.append(f"  · {_rs._short_id(sid) or sid}: nothing to revert ({row.get('note') or 'no-op'})")
            continue
        bits = [f"method {row.get('method')}"]
        if row.get("external") or res.get("external"):
            bits.append("external compensating undo")
        if row.get("dry_run"):
            bits.append("dry run — nothing changed")
        else:
            if row.get("compensated_count") is not None:
                bits.append(f"{int(row.get('compensated_count') or 0)} external mutation(s) compensated")
            else:
                bits.append(f"{int(row.get('reverted_count') or 0)} path(s) reverted")
        if row.get("kept_paths"):
            bits.append(f"kept {len(row.get('kept_paths') or [])}")
        lines.append(f"  ✓ {_rs._short_id(sid) or sid}: " + " · ".join(bits))
        if row.get("head_after"):
            lines.append(f"    head {str(row.get('head_before') or '?')[:12]} → {str(row.get('head_after') or '?')[:12]}")
        if row.get("backup_ref"):
            lines.append(f"    old tip kept on {row.get('backup_ref')} (nothing lost)")
        if row.get("unrelated_dirty"):
            state = "preserved" if row.get("unrelated_dirty_preserved", True) else "changed"
            lines.append(
                f"    unrelated dirty changes {state}: "
                + ", ".join(str(p) for p in (row.get("unrelated_dirty_after") or row.get("unrelated_dirty"))[:8])
            )
    lines.append("  Re-run `/swarm status` to confirm; `/swarm history` keeps the record.")
    return "\n".join(lines)


def _harvest_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm harvest [--keep-going] [--workstream <slug>]` — commit verified lanes, cancel the rest."""
    _pos_h, _flags_h = _split_rev_args(rest)
    if _flags_h.get("workstream"):
        return _land_text(ctx, session, rest)
    mod = _scope_lifecycle_mod()
    if mod is None or not hasattr(mod, "harvest_partial"):
        return "hermes-swarm: harvest is unavailable in this build (scope_lifecycle not loaded)."
    positional, _flags = _split_rev_args(rest)
    scope_ref = positional[0] if positional else ""
    conn, must_close, scope_id, err = _reversibility_conn(session, scope_ref)
    if conn is None:
        return f"hermes-swarm: cannot harvest — {err}."
    try:
        res = mod.harvest_partial(conn, scope_id, reason="partial harvest from /swarm harvest", cancel_rest=True)
    except Exception as exc:
        return f"hermes-swarm: harvest failed ({exc})."
    finally:
        _rs._close_conn(conn, force_close=must_close)
    if not res.get("ok"):
        return f"hermes-swarm: cannot harvest ({res.get('error') or 'unknown error'})."
    lines = [
        f"Partial harvest · {scope_id}",
        f"  verified lanes landed: {int(res.get('landed_count') or 0)}",
    ]
    for item in (res.get("landed") or [])[:8]:
        lines.append(f"    ✓ {item.get('lane') or item.get('branch')} @ {str(item.get('commit') or '')[:12]}")
    unverified = int(res.get("unverified_count") or 0)
    if unverified:
        lines.append(f"  unverified (NOT landed): {unverified}")
        for item in (res.get("unverified") or [])[:8]:
            lines.append(f"    · {item.get('lane') or item.get('branch')}: {item.get('reason')}")
    if res.get("cancelled"):
        lines.append("  scope cancelled — remaining work parked as follow-ups")
    lines.append(f"  manifest artifact #{res.get('manifest_artifact_id') or '?'}; swarm db kept for inspection")
    return "\n".join(lines)


def _land_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm land --workstream <slug>` — one-click partial harvest of ONE workstream branch."""
    positional, flags = _split_rev_args(rest)
    slug = str(flags.get("workstream") or "").strip()
    scope_ref = ""
    if not slug:
        for item in positional:
            if _rs._SWARM_REF_RE.match(item) and not scope_ref:
                scope_ref = item
            elif not slug:
                slug = item
    if not slug:
        return "Usage: /swarm land --workstream <slug>"
    conn, must_close, scope_id, err = _reversibility_conn(session, scope_ref)
    if conn is None:
        return f"hermes-swarm: cannot land workstream — {err}."
    try:
        bus_m = _rs._bus_mod()
        land_fn = getattr(bus_m, "workstream_land", None) if bus_m is not None else None
        if not callable(land_fn):
            wl = _bus_workstreams_mod()
            land_fn = getattr(wl, "workstream_land", None) if wl is not None else None
        if not callable(land_fn):
            return "hermes-swarm: workstream landing is unavailable in this build."
        res = land_fn(
            conn,
            scope_id,
            slug,
            reason="partial harvest from /swarm land --workstream",
            actor_session=session,
        )
    except Exception as exc:
        return f"hermes-swarm: land workstream failed ({exc})."
    finally:
        _rs._close_conn(conn, force_close=must_close)
    if not res.get("ok"):
        gate = res.get("contract_gate") if isinstance(res.get("contract_gate"), Mapping) else {}
        if res.get("error_code") == "contract_gate_locked" and gate:
            pend = gate.get("pending_message_ids") or []
            return (
                f"hermes-swarm: workstream {slug} is contract-locked — approve its kind='contract' "
                f"artifact(s) with an approved reaction first (pending: {', '.join(f'#{p}' for p in pend) or 'see contract gate'})."
            )
        return f"hermes-swarm: cannot land workstream {slug} ({res.get('error') or 'unknown error'})."
    lines = [
        f"Land Workstream · {res.get('workstream') or slug} · scope {scope_id}",
        f"  landed branches: {int(res.get('landed_count') or 0)}",
    ]
    for item in (res.get("landed") or [])[:8]:
        tag = " (already landed)" if item.get("already_landed") else ""
        lines.append(f"    ✓ {item.get('branch')} @ {str(item.get('commit') or '')[:12]}{tag}")
    if res.get("conflicts"):
        lines.append(f"  conflicts: {len(res.get('conflicts') or [])} (aborted, nothing half-merged)")
    lines.append(f"  state: {res.get('state') or 'landed'} · manifest artifact #{res.get('manifest_artifact_id') or '?'}")
    lines.append("  other workstreams and the scope stay open for remaining work.")
    return "\n".join(lines)


def _runner_tool_module(name: str) -> Any:
    """Import ``_runner.<name>`` in package or flat/bare mode (a command must never crash)."""
    root_pkg = (__package__ or "").strip()
    if root_pkg:
        try:
            return importlib.import_module(f"{root_pkg}._runner.{name}")
        except Exception:
            pass
    try:
        root = str(Path(__file__).resolve().parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module(f"_runner.{name}")
    except Exception:
        return None


def _bus_workstreams_mod() -> Any:
    root_pkg = (__package__ or "").strip()
    if root_pkg:
        try:
            return importlib.import_module(f"{root_pkg}._bus.workstreams")
        except Exception:
            pass
    try:
        root = str(Path(__file__).resolve().parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module("_bus.workstreams")
    except Exception:
        return None


def _chore_rest(raw: str) -> tuple[str, str] | None:
    """``(verb, rest)`` for ``/swarm chore <mode>`` (never mistaken for a goal)."""
    words = (raw or "").split()
    if not words:
        return None
    if words[0].lower() != "chore":
        return None
    return "chore", " ".join(words[1:]).strip()


def _chore_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm chore <deps-upgrade|dead-code-prune|lint-debt|docs-sync|changelog-prep>`."""
    mod = _runner_tool_module("chore_crew")
    if mod is None:
        return "hermes-swarm: chore crew is unavailable in this build."
    words = (rest or "").split()
    mode = ""
    apply_flag = False
    for w in words:
        low = w.lower()
        if low in ("--apply", "--yes", "--run"):
            apply_flag = True
        elif low in ("--dry-run", "--dry"):
            apply_flag = False
        elif not mode and not low.startswith("-"):
            mode = low
    if not mode:
        usage = getattr(mod, "chore_usage", None)
        return usage() if callable(usage) else "Usage: /swarm chore <mode>"
    try:
        res = mod.chore_mode(mode, str(_command_cwd(ctx)), dry_run=not apply_flag)
    except Exception as exc:
        return f"hermes-swarm: chore failed ({exc})."
    if not res.get("ok"):
        return f"hermes-swarm: {res.get('error') or 'unknown chore mode'}\n{mod.chore_usage() if hasattr(mod, 'chore_usage') else ''}".strip()
    return str(res.get("text") or res.get("title") or f"Chore · {mode}")


def _export_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm export [--json] [path]` — standalone HTML proof capsule or JSON snapshot."""
    mod = _scope_lifecycle_mod()
    if mod is None:
        return "hermes-swarm: export is unavailable in this build (scope_lifecycle not loaded)."
    positional, flags = _split_rev_args(rest)
    scope_ref = ""
    target = ""
    for item in positional:
        if _rs._SWARM_REF_RE.match(item) and not scope_ref:
            scope_ref = item
        else:
            target = item
    conn, must_close, scope_id, err = _reversibility_conn(session, scope_ref)
    if conn is None:
        return f"hermes-swarm: cannot export — {err}."
    try:
        if flags.get("json"):
            res = mod.export_snapshot(conn, scope_id)
            if not res.get("ok"):
                return f"hermes-swarm: export failed ({res.get('error') or 'unknown error'})."
            out_path = Path(target).expanduser() if target else _agent_cwd() / f"{_rs._short_id(scope_id) or 'swarm'}-snapshot.json"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(res["snapshot"], ensure_ascii=False, indent=2), encoding="utf-8")
            counts = res.get("counts") or {}
            return (
                f"Snapshot written · {out_path}\n"
                f"  {counts.get('scopes', 0)} scope(s), {counts.get('steps', 0)} task(s), "
                f"{counts.get('members', 0)} teammate(s), {counts.get('artifacts', 0)} artifact(s)\n"
                "  Restore it with /swarm import <file>."
            )
        out_dir = str(Path(target).expanduser()) if target else ""
        res = mod.export_capsule(conn, scope_id, out_dir=out_dir)
    except Exception as exc:
        return f"hermes-swarm: export failed ({exc})."
    finally:
        _rs._close_conn(conn, force_close=must_close)
    if not res.get("ok"):
        return f"hermes-swarm: export failed ({res.get('error') or 'unknown error'})."
    lines = [
        f"Proof capsule · {scope_id}",
        f"  file        {res.get('path') or '(not written)'}",
        f"  size        {int(res.get('bytes') or 0)} bytes · sha256 {str(res.get('sha256') or '')[:12]}",
    ]
    if res.get("artifact_id"):
        lines.append(f"  gateway     {res.get('download_url')}")
    if res.get("replay_command"):
        lines.append(f"  replay      {res.get('replay_command')}")
    lines.append("  Open the file anywhere — it needs no network.")
    return "\n".join(lines)


def _import_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm import <snapshot.json> [new-scope-id]` — additive restore under a new scope id."""
    mod = _scope_lifecycle_mod()
    if mod is None or not hasattr(mod, "import_snapshot"):
        return "hermes-swarm: import is unavailable in this build (scope_lifecycle not loaded)."
    positional, _flags = _split_rev_args(rest)
    if not positional:
        return "Usage: /swarm import <snapshot.json> [new-scope-id]"
    src = Path(positional[0]).expanduser()
    new_scope = positional[1] if len(positional) > 1 else ""
    try:
        if not src.is_file():
            return f"hermes-swarm: no snapshot at {src}."
        if src.stat().st_size > 20 * 1024 * 1024:
            return "hermes-swarm: snapshot is larger than 20MB; refusing to import it."
        snapshot = json.loads(src.read_text(encoding="utf-8"))
    except Exception as exc:
        return f"hermes-swarm: cannot read that snapshot ({exc})."
    conn, must_close, _scope_id, err = _reversibility_conn(session, "")
    if conn is None:
        conn, must_close = _rs._open_unpooled(session, create_for_owner=True)
        if conn is None:
            return f"hermes-swarm: cannot import — {err}."
    try:
        res = mod.import_snapshot(conn, snapshot, owner_session=session, new_scope_id=new_scope)
    except Exception as exc:
        return f"hermes-swarm: import failed ({exc})."
    finally:
        _rs._close_conn(conn, force_close=must_close)
    if not res.get("ok"):
        return f"hermes-swarm: import failed ({res.get('error') or 'unknown error'})."
    return (
        f"Imported · {res.get('scope_id')}\n"
        f"  {res.get('scopes', 0)} scope(s), {res.get('steps', 0)} task(s), "
        f"{res.get('members', 0)} teammate(s), {res.get('artifacts', 0)} artifact(s)\n"
        "  /swarm status shows it; the source swarm is untouched."
    )


_REVERSIBILITY_RENDERERS = {
    "undo": _undo_text,
    "harvest": _harvest_text,
    "land": _land_text,
    "export": _export_text,
    "import": _import_text,
}


def _close_swarm(ctx: Any, session: str) -> str:
    """Close/land the active scope cleanly (distinct from /swarm cancel|stop|kill per EL-03)."""
    try:
        data = _dispatch_scope(ctx, {"action": "close"}, session)
    except Exception as exc:
        return f"hermes-swarm: could not close the swarm ({exc})."
    if isinstance(data, Mapping) and data.get("ok"):
        sc_id = str(data.get("scope_id") or "")
        if sc_id:
            with contextlib.suppress(Exception):
                from _hooks import db_conn as _dbc_cmd
                _dbc_cmd.clear_scope_budget_freeze_ram(sc_id)
        if session:
            with contextlib.suppress(Exception):
                _rs._session_coords_pop(session)
        rich = _render_close_summary(data, fallback="")
        return rich or "Swarm closed cleanly."
    err = _scope_error(data)
    return f"hermes-swarm: could not close the swarm ({err or 'unknown error'})."


def _parse_control_rest(raw: str) -> tuple[str, str] | None:
    """Parse Iter-7 CLI control-plane verbs: budget, limits, unfreeze, config, skip."""
    parts = (raw or "").strip().split(None, 1)
    if not parts:
        return None
    head = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if head in ("budget", "limits", "unfreeze", "config", "skip"):
        return head, rest
    return None


def _control_text(ctx: Any, session: str, verb: str, rest: str) -> str:
    if verb in ("budget", "limits"):
        if not rest or rest.lower() in ("show", "status"):
            data = _dispatch_scope(ctx, {"action": "budget"}, session)
            if isinstance(data, Mapping) and data.get("ok"):
                bs = data.get("budget_summary") or data
                if bs.get("unlimited"):
                    u = bs.get("usage") or {}
                    return f"Budget: ∞ Unlimited · {u.get('tokens', 0):,} tok ({u.get('uncached_tokens', 0):,} fresh)"
                return f"Budget ({bs.get('status')}): {json.dumps(bs, ensure_ascii=False)}"
            return f"hermes-swarm: could not read budget ({_scope_error(data) or 'no active scope'})."
        if rest.lower() in ("clear", "unlimited", "off", "reset"):
            data = _dispatch_scope(ctx, {"action": "set_limits", "clear_all": True, "resume": True}, session)
            if isinstance(data, Mapping) and data.get("ok"):
                sc_id = str(data.get("scope_id") or "")
                if sc_id:
                    with contextlib.suppress(Exception):
                        from _hooks import db_conn as _dbc_cmd
                        _dbc_cmd.clear_scope_budget_freeze_ram(sc_id)
                return "Budget limits cleared (∞ Unlimited) and workers unfrozen."
            return f"hermes-swarm: could not clear limits ({_scope_error(data) or 'error'})."
        payload: dict[str, Any] = {"action": "set_limits", "resume": True}
        for tok in rest.split():
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip()
            v = v.strip()
            if not k:
                continue
            if v.lower() in ("true", "false"):
                payload[k] = v.lower() == "true"
            else:
                try:
                    payload[k] = float(v) if "." in v else int(v)
                except ValueError:
                    payload[k] = v
        data = _dispatch_scope(ctx, payload, session)
        if isinstance(data, Mapping) and data.get("ok"):
            sc_id = str(data.get("scope_id") or "")
            if sc_id:
                with contextlib.suppress(Exception):
                    from _hooks import db_conn as _dbc_cmd
                    _dbc_cmd.clear_scope_budget_freeze_ram(sc_id)
            return f"Budget limits updated: {json.dumps(data.get('budget_summary') or {}, ensure_ascii=False)}"
        return f"hermes-swarm: could not update limits ({_scope_error(data) or 'error'})."

    if verb == "unfreeze":
        tok_low = rest.lower().strip()
        payload = {"action": "unfreeze", "resume": True}
        if tok_low in ("", "unlimited", "clear", "off", "0"):
            payload["clear_limits"] = True
        elif tok_low.endswith("x"):
            try:
                payload["raise_multiplier"] = float(tok_low[:-1])
            except ValueError:
                return "Usage: /swarm unfreeze [2x|unlimited]"
        else:
            try:
                payload["raise_multiplier"] = float(tok_low)
            except ValueError:
                return "Usage: /swarm unfreeze [2x|unlimited]"
        data = _dispatch_scope(ctx, payload, session)
        if isinstance(data, Mapping) and data.get("ok"):
            sc_id = str(data.get("scope_id") or "")
            if sc_id:
                with contextlib.suppress(Exception):
                    from _hooks import db_conn as _dbc_cmd
                    _dbc_cmd.clear_scope_budget_freeze_ram(sc_id)
            return "Scope unfrozen and workers resumed."
        return f"hermes-swarm: could not unfreeze ({_scope_error(data) or 'error'})."

    if verb == "config":
        from _hooks import config as _hcfg
        toks = rest.split(None, 1)
        if not toks:
            snap = _hcfg.get_runtime_config_snapshot()
            vals = snap.get("values") or {}
            lines = [f"  {k} = {vals.get(k)!r} ({(snap.get('sources') or {}).get(k, 'default')})" for k in sorted(vals)[:40]]
            return "Plugin config (0 = unlimited):\n" + "\n".join(lines)
        key = toks[0].strip()
        if len(toks) == 1:
            snap = _hcfg.get_runtime_config_snapshot()
            if key not in (snap.get("values") or {}) and key not in (snap.get("schema") or {}):
                return f"Unknown config key: {key}"
            return f"{key} = {(snap.get('values') or {}).get(key)!r} ({(snap.get('sources') or {}).get(key, 'default')})"
        val_raw = toks[1].strip()
        if val_raw.lower() in ("reset", "default"):
            res = _hcfg.reset_runtime_config_override(key)
            return f"Reset {key} to default." if res.get("ok") else f"Error: {res.get('error')}"
        res = _hcfg.set_runtime_config_override(key, val_raw)
        if res.get("ok"):
            return f"Set {key} = {res.get('value')!r} (override saved under plugin-data/)."
        return f"Error: {res.get('error')}"

    if verb == "skip":
        sid_arg = rest.strip().lstrip("#")
        if not sid_arg.isdigit():
            return "Usage: /swarm skip <step_id>"
        data = _dispatch_scope(
            ctx,
            {"action": "step_control", "step_id": int(sid_arg), "op": "skip", "reason": "user /swarm skip"},
            session,
        )
        if isinstance(data, Mapping) and data.get("ok"):
            return f"Skipped step #{sid_arg}."
        return f"hermes-swarm: could not skip step #{sid_arg} ({_scope_error(data) or 'error'})."

    return _swarm_usage()


def _run_verb(ctx: Any, verb: str, session: str, *, verbose: bool = False, show_ref: bool = False, via: str = "") -> str:
    if verb == "status":
        return _status_text(ctx, session, verbose=verbose, show_ref=show_ref)
    if verb == "history":
        return _history_text(ctx, session, "")
    if verb == "close":
        return _close_swarm(ctx, session)
    if verb == "stop":
        return _stop_swarm(ctx, session)
    if verb == "pause":
        return _pause_swarm(ctx, session, via=via or "pause")
    if verb == "resume":
        return _resume_swarm(ctx, session)
    return ""


def _cli_conn(session: str, ref: str = "") -> tuple[Any, bool, str, str, dict[str, Any]]:
    """``(conn, must_close, scope_id, error, scope_row)`` for a CLI action in this chat."""
    conn, must_close, scope_id, err = _reversibility_conn(session, ref)
    if conn is None:
        return None, False, "", err or "no swarm is running in this chat", {}
    scope: dict[str, Any] = {}
    try:
        scope = dict(_rs._bus_mod().scope_get(conn, scope_id) or {})
    except Exception:
        scope = {}
    return conn, must_close, scope_id, "", scope


def _needs_you_items(awaiting: Mapping[str, Any], *, scope_id: str = "") -> list[dict[str, Any]]:
    """Flatten a board ``awaiting`` payload into ``{kind, ref, scope_id, summary}`` items."""
    items: list[dict[str, Any]] = []
    for e in (awaiting.get("human_escalations") or []):
        if not isinstance(e, Mapping):
            continue
        ref = e.get("seq") or e.get("db_id") or ""
        items.append(
            {
                "kind": "decision",
                "ref": str(ref),
                "scope_id": str(e.get("scope_id") or scope_id or ""),
                "summary": _rs._flat(e.get("summary") or e.get("reason") or "", 120).rstrip("."),
                "sender": _rs._flat(e.get("sender_label") or "", 32).lstrip("@"),
            }
        )
    for a in (awaiting.get("pending_approvals") or []):
        if not isinstance(a, Mapping):
            continue
        preview = a.get("args_preview")
        summary = preview.get("summary") if isinstance(preview, Mapping) else ""
        items.append(
            {
                "kind": "approval",
                "ref": str(a.get("approval_id") or a.get("id") or ""),
                "scope_id": str(a.get("scope_id") or scope_id or ""),
                "summary": _rs._flat(
                    summary or a.get("summary") or a.get("reason") or a.get("tool_name") or "", 120
                ).rstrip("."),
                "tool": str(a.get("tool_name") or ""),
            }
        )
    return [i for i in items if i.get("ref")]


def resolve_needs_you(
    session: str,
    text: str,
    *,
    ctx: Any = None,
    ref: str = "",
) -> dict[str, Any]:
    """UX-06: settle the pending ``needs_you`` item from a plain chat reply.

    This is the entry point Primary uses when the person simply answers in chat instead
    of typing a command: the answer is filed as the decision, the blocked lane is woken,
    and the result is a small dict a caller can render or log.
    """
    answer = str(text or "").strip()
    if not answer:
        return {"ok": False, "error": "an answer is required", "error_code": "invalid_param"}
    conn, must_close, scope_id, err, _scope = _cli_conn(session)
    if conn is None:
        return {"ok": False, "error": err or "no swarm is running in this chat", "error_code": "no_swarm"}
    try:
        awaiting = _board_needs_you(session, scope_id)
        items = _needs_you_items(awaiting, scope_id=scope_id)
        decisions = [i for i in items if i["kind"] == "decision"]
        approvals = [i for i in items if i["kind"] == "approval"]
        if not ref:
            if not decisions:
                if approvals:
                    first = approvals[0]["ref"]
                    return {
                        "ok": False,
                        "error_code": "approval_pending",
                        "scope_id": scope_id,
                        "approvals": approvals,
                        "summary": (
                            f"{len(approvals)} approval{'s' if len(approvals) != 1 else ''} need you — "
                            f"/swarm approve #{first} or /swarm reject #{first} <reason>"
                        ),
                    }
                return {
                    "ok": False,
                    "error_code": "nothing_waiting",
                    "scope_id": scope_id,
                    "summary": "Nothing is waiting on you right now.",
                }
            if len(decisions) > 1:
                listed = " · ".join(f"#{d['ref']} {d['summary'][:48]}" for d in decisions[:4])
                return {
                    "ok": False,
                    "error_code": "ambiguous",
                    "scope_id": scope_id,
                    "decisions": decisions,
                    "summary": f"{len(decisions)} answers needed — /swarm reply #<id> <answer>: {listed}",
                }
            ref = decisions[0]["ref"]
            scope_id = decisions[0].get("scope_id") or scope_id
        mod = _scope_lifecycle_mod()
        resolver = getattr(mod, "resolve_decision", None) if mod is not None else None
        if not callable(resolver):
            return {"ok": False, "error": "the decision resolver is unavailable", "error_code": "unsupported"}
        try:
            res = resolver(conn, scope_id, ref, answer, ctx=ctx, session_id=session)
        except Exception as exc:  # noqa: BLE001 - a plain reply must never crash the turn
            _rs.logger.warning("hermes-swarm plain-reply resolve failed: %s", exc)
            return {"ok": False, "error": f"could not file that answer ({exc})", "error_code": "resolve_failed"}
        return dict(res if isinstance(res, Mapping) else {"ok": False, "error": "resolve failed"})
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _render_decision_result(res: Mapping[str, Any]) -> str:
    if not res.get("ok"):
        err = _rs._flat(res.get("error") or "could not answer that", 160)
        nxt = _rs._flat(res.get("next") or "/swarm status shows what needs you", 160)
        return f"hermes-swarm: {err}.\n  {nxt}"
    badge = _ref_badge(res.get("board_seq") or res.get("message_id"))
    lines = [f"Decision answered{f' · {badge}' if badge else ''}"]
    if res.get("answer"):
        lines.append(f"  answer      {_rs._flat(res.get('answer'), 120)}")
    asked = str(res.get("asked_by") or "").lstrip("@")
    lines.append(
        f"  {'@' + asked + ' is awake again' if asked else 'the blocked lane is awake again'}"
        " · /swarm status shows progress"
    )
    return "\n".join(lines)


def _render_steer_result(res: Mapping[str, Any]) -> str:
    if not res.get("ok"):
        err = _rs._flat(res.get("error") or "could not reach that lane", 160)
        nxt = _rs._flat(res.get("next") or "/swarm status --verbose lists the lanes", 160)
        return f"hermes-swarm: {err}.\n  {nxt}"
    steered = [s for s in (res.get("steered") or []) if isinstance(s, Mapping)]
    lanes = ", ".join(f"@{str(s.get('lane') or '').lstrip('@')}" for s in steered if s.get("lane")) or "the lane"
    woke = any(bool(s.get("woke")) for s in steered)
    bits = ["woken and reading it" if woke else "queued on its board"]
    if res.get("resolved_step_ids"):
        bits.append("its open question is answered")
    return (
        f"Sent to {lanes} — {' · '.join(bits)}\n"
        "  /swarm status shows what it does next."
    )


def _reply_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm reply [#id|@lane] <answer>` — answer a decision, or steer one lane."""
    rest = (rest or "").strip()
    match = _REPLY_TARGET_RE.match(rest)
    target, text = (match.group(1), match.group(2).strip()) if match else ("", rest)
    if not text:
        return (
            "Usage: /swarm reply <answer>             answer the one thing waiting on you\n"
            "       /swarm reply #<id> <answer>        answer a specific question\n"
            "       /swarm reply @<lane> <message>    steer one teammate"
        )
    conn, must_close, scope_id, err, _scope = _cli_conn(session)
    if conn is None:
        return _no_swarm_text()
    try:
        mod = _scope_lifecycle_mod()
        if target.startswith("@"):
            steer = getattr(mod, "steer_lane", None) if mod is not None else None
            if not callable(steer):
                return "hermes-swarm: steering is unavailable in this build."
            return _render_steer_result(steer(conn, scope_id, target, text, ctx=ctx, by_session=session))
        if not target:
            res = resolve_needs_you(session, text, ctx=ctx)
            if res.get("ok"):
                return _render_decision_result(res)
            if res.get("error_code") == "nothing_waiting":
                return (
                    "Nothing is waiting on you right now.\n"
                    "  /swarm status shows progress · /swarm <goal> starts a new swarm"
                )
            if res.get("error_code") == "approval_pending":
                return str(res.get("summary") or "an approval is waiting")
            if res.get("error_code") == "ambiguous":
                return str(res.get("summary") or "more than one answer is needed")
            return _render_decision_result(res)
        resolver = getattr(mod, "resolve_decision", None) if mod is not None else None
        if not callable(resolver):
            return "hermes-swarm: answering decisions is unavailable in this build."
        return _render_decision_result(
            resolver(conn, scope_id, target.lstrip("#"), text, ctx=ctx, session_id=session)
        )
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _approval_tool_line(row: Mapping[str, Any]) -> str:
    tool = str(row.get("tool_name") or "").strip()
    reason = _rs._flat(row.get("reason") or "", 90).strip()
    if tool and reason:
        return f"{tool} · {reason}"
    return tool or reason or "a queued tool call"


def _approve_text(ctx: Any, session: str, rest: str, *, decision: str) -> str:
    """`/swarm approve <#id>` / `/swarm reject <#id> [reason]` — a real Tier-3 decision."""
    verb = "approve" if decision == "approved" else "reject"
    match = _APPROVAL_REF_RE.match((rest or "").strip())
    if not match:
        return f"Usage: /swarm {verb} <#id> [reason]   (ids come from /swarm status)"
    approval_id = int(match.group(1))
    reason = match.group(2).strip()
    conn, must_close, scope_id, err, scope = _cli_conn(session)
    if conn is None:
        return _no_swarm_text()
    try:
        bus = _rs._bus_mod()
        row = None
        try:
            found = conn.execute(
                "SELECT id, scope_id, actor_session, tool_name, reason, status FROM pending_external_actions WHERE id=?",
                (approval_id,),
            ).fetchone()
            row = dict(found) if found is not None else None
        except Exception:
            row = None
        if row is None:
            return (
                f"No approval #{approval_id} is waiting in this swarm.\n"
                "  /swarm status lists what needs you."
            )
        status = str(row.get("status") or "").strip().lower()
        if status and status != "pending":
            return f"Approval #{approval_id} was already {status} — nothing left to decide."
        owner = str(scope.get("owner_session") or "").strip()
        if owner and session and session != owner:
            return (
                "Only the person who opened this swarm can approve its Tier-3 actions.\n"
                "  /swarm status lists what is waiting; ask the owner to decide."
            )
        attest = getattr(bus, "host_approval_attest", None) if bus is not None else None
        if not callable(attest):
            return "hermes-swarm: approvals are unavailable in this build (no host attestation)."
        receipt = attest(
            conn,
            approval_id,
            decision=decision,
            actor_session=_CLI_APPROVER,
            role="human",
            scope_id=str(row.get("scope_id") or scope_id),
            reason=reason or f"{verb} from the CLI",
        )
        if not isinstance(receipt, Mapping) or not receipt.get("ok"):
            err_txt = _rs._flat((receipt or {}).get("error") or "could not record the decision", 160)
            return f"hermes-swarm: {err_txt}."
        row_scope = str(row.get("scope_id") or scope_id)
        try:
            data = _dispatch_scope(
                ctx,
                {
                    "action": "approval_resolve",
                    "approval_id": approval_id,
                    "scope_id": row_scope,
                    "status": decision,
                    "summary": reason,
                },
                session,
            )
        except Exception as exc:  # noqa: BLE001 - a command never crashes a chat
            return f"hermes-swarm: could not {verb} #{approval_id} ({exc})."
        if not isinstance(data, Mapping) or not data.get("ok"):
            detail = _rs._flat(_scope_error(data) or "the approval did not resolve", 180)
            return f"hermes-swarm: could not {verb} #{approval_id} — {detail}."
        head = "Approval granted" if decision == "approved" else "Approval refused"
        lines = [f"{head} · #{approval_id}"]
        line = _approval_tool_line(row)
        if line:
            lines.append(f"  request     {line}")
        if reason:
            lines.append(f"  reason      {_rs._flat(reason, 120)}")
        lines.append(
            "  the waiting lane is unblocked · /swarm status shows progress"
            if decision == "approved"
            else "  the lane will replan without it · /swarm status shows progress"
        )
        return "\n".join(lines)
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _fork_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm fork [seq] [goal]` — branch a new swarm from this point in time."""
    words = (rest or "").split()
    from_seq = 0
    if words and (words[0].isdigit() or (words[0].startswith("#") and words[0][1:].isdigit())):
        from_seq = int(words[0].lstrip("#"))
        words = words[1:]
    goal = " ".join(words).strip()
    if not _open_scope_for_session(session):
        return _no_swarm_text()
    args: dict[str, Any] = {"action": "fork"}
    if from_seq:
        args["from_seq"] = from_seq
    if goal:
        args["goal"] = goal
    try:
        data = _dispatch_scope(ctx, args, session)
    except Exception as exc:  # noqa: BLE001
        return f"hermes-swarm: could not fork ({exc})."
    if not isinstance(data, Mapping) or not data.get("ok"):
        err = _scope_error(data)
        if "not authorized" in err.lower() or "owner" in err.lower():
            return (
                "Only the swarm owner or its coordinator can fork this swarm.\n"
                "  /swarm history --inspect <id> shows past ones."
            )
        return f"hermes-swarm: could not fork — {_rs._flat(err or 'no swarm to fork', 160)}."
    new_id = str(data.get("scope_id") or data.get("new_scope_id") or "").strip()
    seq_badge = _ref_badge(from_seq) if from_seq else "the latest point"
    return (
        f"Forked · {new_id or 'new swarm'} (from {seq_badge})\n"
        "  /swarm status shows it; the original swarm is untouched."
    )


def _retire_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm retire <@lane> [reason]` — stand one teammate down from the terminal."""
    words = (rest or "").split()
    if not words:
        return "Usage: /swarm retire <@lane> [reason]   (@lane from /swarm status --verbose)"
    target = words[0]
    reason = " ".join(words[1:]).strip()
    if target.lstrip("@").lower() in ("all", "all_settled", "*"):
        data = {}
        try:
            data = _dispatch_scope(ctx, {"action": "retire", "target": "all_settled"}, session)
        except Exception as exc:  # noqa: BLE001
            return f"hermes-swarm: could not retire the settled lanes ({exc})."
        if not isinstance(data, Mapping) or not data.get("ok"):
            return f"hermes-swarm: could not retire the settled lanes ({_rs._flat(_scope_error(data) or 'refused', 140)})."
        names = ", ".join(f"@{n}" for n in (data.get("retired") or [])[:8]) or "none"
        return f"Retired · {names}\n  /swarm status shows who is still working."
    conn, must_close, scope_id, err, _scope = _cli_conn(session)
    if conn is None:
        return _no_swarm_text()
    try:
        mod = _scope_lifecycle_mod()
        fn = getattr(mod, "retire_lane", None) if mod is not None else None
        if not callable(fn):
            return "hermes-swarm: retiring a lane is unavailable in this build."
        res = fn(conn, scope_id, target, reason=reason, ctx=ctx, by_session=session)
        if not res.get("ok"):
            return (
                f"hermes-swarm: {_rs._flat(res.get('error') or 'could not retire that lane', 160)}.\n"
                "  /swarm status --verbose lists the lanes."
            )
        retired = ", ".join(f"@{n}" for n in (res.get("retired") or [])[:8])
        already = ", ".join(f"@{n}" for n in (res.get("already_retired") or [])[:8])
        lines = [f"Retired · {retired}" if retired else f"Already retired · {already}"]
        if res.get("reason"):
            lines.append(f"  reason      {_rs._flat(res.get('reason'), 120)}")
        lines.append("  /swarm status shows the rest of the team.")
        return "\n".join(lines)
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _nudge_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm nudge <@lane> [message]` — wake one lane and hand it a steer."""
    words = (rest or "").split()
    if not words or not words[0].startswith("@"):
        return "Usage: /swarm nudge <@lane> [message]"
    target = words[0]
    message = " ".join(words[1:]).strip() or "Nudge from the owner: keep going and post an update."
    conn, must_close, scope_id, err, _scope = _cli_conn(session)
    if conn is None:
        return _no_swarm_text()
    try:
        mod = _scope_lifecycle_mod()
        fn = getattr(mod, "steer_lane", None) if mod is not None else None
        if not callable(fn):
            return "hermes-swarm: nudging a lane is unavailable in this build."
        return _render_steer_result(fn(conn, scope_id, target, message, ctx=ctx, by_session=session))
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _pin_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm pin [<swarm-id>] [--unpin]` — keep a swarm in history (never pruned)."""
    words = (rest or "").split()
    pinned = True
    target = ""
    for word in words:
        low = word.lower()
        if low in ("--unpin", "--off", "unpin", "off"):
            pinned = False
        elif not target:
            target = word
    bus = _rs._bus_mod()
    if bus is None:
        return "hermes-swarm: history is unavailable in this build (swarm bus not loaded)."
    swarm_id = target.strip()
    if not swarm_id:
        conn, must_close, scope_id, err, scope = _cli_conn(session)
        if conn is None:
            return _no_swarm_text()
        try:
            swarm_id = str(scope.get("root_swarm_id") or scope.get("scope_id") or scope_id).strip()
        finally:
            _rs._close_conn(conn, force_close=must_close)
    gate = getattr(bus, "archive_owner_check", None)
    if callable(gate):
        try:
            verdict = gate(session) or {}
        except Exception:
            verdict = {}
        if not verdict.get("allowed", False):
            return (
                "Past swarms are owner-only — only the chat that opened them can pin them.\n"
                "  /swarm history shows the ones in this repo."
            )
    get_fn = getattr(bus, "catalog_get", None)
    set_fn = getattr(bus, "catalog_set_pinned", None)
    if not callable(get_fn) or not callable(set_fn):
        return "hermes-swarm: history is unavailable in this build."
    try:
        row = get_fn(swarm_id)
    except Exception as exc:  # noqa: BLE001
        return f"hermes-swarm: could not read history ({exc})."
    if not isinstance(row, Mapping):
        return (
            f"No swarm {swarm_id} in this profile's history.\n"
            "  /swarm history --all lists every repo's swarms."
        )
    try:
        updated = set_fn(swarm_id, bool(pinned))
    except Exception as exc:  # noqa: BLE001
        return f"hermes-swarm: could not update that swarm ({exc})."
    if not isinstance(updated, Mapping):
        return "hermes-swarm: could not update that swarm."
    state = "Pinned" if updated.get("pinned") else "Unpinned"
    goal = _rs._flat(updated.get("goal") or row.get("goal") or "", 80).strip()
    lines = [f"{state} · {swarm_id}" + (f" — {goal}" if goal else "")]
    lines.append(
        "  it survives pruning now · /swarm history --pinned lists pinned swarms"
        if updated.get("pinned")
        else "  it can be pruned again · /swarm history lists it while it lasts"
    )
    return "\n".join(lines)


def _pod_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm pod pause|resume|steer|list <pod> [message]` — hold or re-aim one pod."""
    words = (rest or "").split()
    if not words:
        return "Usage: /swarm pod pause|resume|steer|list <pod> [message]"
    action = words[0].lower()
    label = words[1] if len(words) > 1 else ""
    message = " ".join(words[2:]).strip()
    if action == "steer" and not label:
        return "Usage: /swarm pod steer <pod> <message>"
    conn, must_close, scope_id, err, _scope = _cli_conn(session)
    if conn is None:
        return _no_swarm_text()
    try:
        mod = _scope_lifecycle_mod()
        fn = getattr(mod, "pod_command", None) if mod is not None else None
        if not callable(fn):
            return "hermes-swarm: pod control is unavailable in this build."
        res = fn(conn, scope_id, action, label, message, ctx=ctx, by_session=session)
        if not res.get("ok"):
            return (
                f"hermes-swarm: {_rs._flat(res.get('error') or 'that pod action did not apply', 160)}.\n"
                "  /swarm pod list shows paused pods."
            )
        if action == "list":
            paused = [str(p) for p in (res.get("paused_pods") or [])]
            if not paused:
                return "No pods are paused.\n  /swarm status shows the live ones."
            return "Paused pods · " + ", ".join(paused) + "\n  /swarm pod resume <pod> wakes one up."
        pod = str(res.get("pod") or label)
        if action in ("pause", "hold"):
            return (
                f"Pod paused · {pod}\n"
                "  no new wake reaches it until /swarm pod resume " + pod + " · /swarm status still shows it"
            )
        if action in ("resume", "unhold"):
            return f"Pod resumed · {pod}\n  its lanes can be woken again · /swarm status shows progress"
        count = _count(res.get("count"))
        if res.get("broadcast") or not count:
            return (
                f"Steer posted for pod {pod} (no lane is holding it right now)\n"
                "  it is pinned on the board, so the next lane in that pod reads it first."
            )
        return f"Steered pod {pod} · {count} lane(s)\n  /swarm status shows what they do next."
    finally:
        _rs._close_conn(conn, force_close=must_close)


_UX_RENDERERS = {
    "reply": lambda ctx, session, rest: _reply_text(ctx, session, rest),
    "approve": lambda ctx, session, rest: _approve_text(ctx, session, rest, decision="approved"),
    "reject": lambda ctx, session, rest: _approve_text(ctx, session, rest, decision="rejected"),
    "fork": _fork_text,
    "retire": _retire_text,
    "nudge": _nudge_text,
    "pin": _pin_text,
    "pod": _pod_text,
}


def _run_ux_verb(ctx: Any, verb: str, session: str, rest: str) -> str:
    render = _UX_RENDERERS.get(verb)
    if render is None:
        return _swarm_usage()
    try:
        return render(ctx, session, rest)
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        _rs.logger.warning("hermes-swarm /swarm %s failed: %s", verb, exc)
        return f"hermes-swarm: /swarm {verb} could not run ({exc})."


def _render_close_summary(data: Mapping[str, Any], *, fallback: str = "") -> str:
    """UX-09: the human close summary (what changed, what passed, cost/time, undo/export)."""
    summary = data.get("close_summary") if isinstance(data, Mapping) else None
    if not isinstance(summary, Mapping):
        return fallback
    verified = bool(summary.get("verified"))
    forced = bool(summary.get("forced"))
    if verified:
        head = "Swarm stopped — verified ✓"
    elif forced:
        head = "Swarm stopped — closed without full verification"
    else:
        head = "Swarm stopped"
    lines = [head]
    goal = _rs._flat(summary.get("goal") or data.get("summary") or "", 110).strip()
    if goal:
        lines.append(f"  goal        {goal}")
    changed = [p for p in (summary.get("changed_paths") or []) if isinstance(p, Mapping)]
    total_files = _count(summary.get("changed_total"))
    if changed:
        paths = []
        for path in changed[:4]:
            name = _rs._flat(path.get("path") or "", 70)
            added = _count(path.get("added"))
            deleted = _count(path.get("deleted"))
            if name:
                paths.append(f"{name} (+{added} −{deleted})")
        tail = f" · +{total_files - len(changed)} more" if total_files > len(changed) else ""
        lines.append(f"  changed     {total_files} file{'s' if total_files != 1 else ''} · " + " · ".join(paths) + tail)
    elif total_files == 0:
        lines.append("  changed     no files landed (nothing to revert)")
    checks = [c for c in (summary.get("checks") or []) if isinstance(c, Mapping)]
    passed = _count(summary.get("checks_passed"))
    failed = _count(summary.get("checks_failed"))
    if passed or failed:
        cmds = " · ".join(_rs._flat(c.get("cmd") or "", 60) for c in checks[:3] if c.get("cmd"))
        line = f"  checks      {passed} passed"
        if failed:
            line += f" · {failed} failed"
        if cmds:
            line += f" · {cmds}"
        lines.append(line)
    cost = float(summary.get("cost_usd") or 0.0)
    elapsed = _duration_text(summary.get("elapsed_s"))
    lines.append(f"  cost        ${cost:.2f} · {elapsed}" if cost > 0 else f"  cost        {elapsed}")
    if summary.get("undo_hint"):
        lines.append(f"  undo        {_rs._flat(summary.get('undo_hint'), 90)}")
    if summary.get("export_hint"):
        lines.append(f"  proof       {_rs._flat(summary.get('export_hint'), 90)}")
    lines.append("  next        /swarm <goal> starts a new one")
    return "\n".join(lines)


# ── Wave 28.6B: /swarm help, QoL commands and Room interaction ──────────────

#: Host slash-command policy: these commands answer while a turn is running and never touch the
#: running turn (``ctx.register_command(..., busy_policy="dispatch")`` on Hermes hosts).
QOL_BUSY_POLICY = "dispatch"
SWARM_COMMAND_BUSY_POLICY: dict[str, str] = {
    "swarm": QOL_BUSY_POLICY,
    "swarm-status": QOL_BUSY_POLICY,
    "swarm-goal": QOL_BUSY_POLICY,
    "swarm-pause": QOL_BUSY_POLICY,
    "swarm-resume": QOL_BUSY_POLICY,
    "swarm-replay": QOL_BUSY_POLICY,
}

#: Capability Master Table, grouped under the six top-level intents. The Cockpit Capability &
#: Recipe Explorer (desktop 11-panel.js) mirrors the same intent ids, titles and recipe commands.
HELP_INTENTS: tuple[dict[str, Any], ...] = (
    {
        "id": "code_ssh_architecture",
        "title": "Code & SSH/Architecture",
        "commands": (
            ("/swarm <goal>", "hand one goal to a verified team; Primary stays your planning partner"),
            ("/swarm dry-run <goal>", "2-second zero-token preview: cast, mode, rubric, estimated spend"),
            ("/swarm status", "where things stand and what needs you (--verbose = full board)"),
            ("/swarm harvest", "land verified lanes now"),
            ("/swarm undo", "revert only this swarm's landed commits"),
            ("/swarm split <goal>", "partition coupled files into workstreams (bullet lines supported)"),
            ("/swarm watch-pr <num>", "PR autopilot: checks, conflicts, review comments (no unapproved merge)"),
            ("/swarm save-workflow <name>", "export the current run to .swarm/workflows/<name>.yaml"),
        ),
        "recipes": (
            ("Add a feature with tests", "/swarm add a settings page with tests"),
            ("Tune a remote GPU kernel", "/swarm tune the attention kernel on the gpu box with a benchmark"),
        ),
    },
    {
        "id": "devops_incidents",
        "title": "DevOps & Incidents",
        "commands": (
            ("/swarm status --verbose", "full board: lanes, checks, claims and blockers"),
            ("/swarm pause", "give me my tools back while the team holds"),
            ("/swarm resume", "carry on where the team paused"),
            ("/swarm stop", "end the swarm here and show what changed"),
            ("/swarm retire <@lane> [reason]", "retire a lane that is stuck or finished"),
            ("/swarm nudge <@lane> [message]", "nudge a lane back to its task"),
            ("/swarm hygiene", "A-F hygiene grade; --fix backs up timestamped then fixes reversibly"),
        ),
        "recipes": (
            ("Fix a red pipeline", "/swarm fix the failing CI job and verify with pytest"),
            ("Recover a crashed service", "/swarm check the service logs on the devbox and fix the crash"),
        ),
    },
    {
        "id": "research_synthesis",
        "title": "Research & Synthesis",
        "commands": (
            ("/swarm export", "write a proof capsule of what landed"),
            ("/swarm history", "past swarms here (--all, --inspect <id>)"),
            ("/swarm pod pause / resume / steer <pod> [message]", "control a pod of lanes as one group"),
            ("/swarm pin [<swarm-id>]", "keep this swarm (or an archived one) pinned"),
        ),
        "recipes": (
            ("Compare options from sources", "/swarm research and compare the top three approaches with citations"),
            ("Brief a long document", "/swarm read the sources and write a one page brief with citations"),
        ),
    },
    {
        "id": "decide_debate",
        "title": "Decide & Debate",
        "commands": (
            ("/swarm reply <#id or @lane> <answer>", "answer a question from a lane; it resumes"),
            ("/swarm approve <#id>", "settle a pending approval"),
            ("/swarm reject <#id> [reason]", "settle a pending approval with a reason"),
            ("/swarm fork [seq] [goal]", "branch a new swarm from this one or an earlier point"),
        ),
        "recipes": (
            ("Weigh two designs", "/swarm debate the two designs and recommend one with tradeoffs"),
            ("Stress-test a plan", "/swarm run a premortem on the launch plan"),
        ),
    },
    {
        "id": "write_document_craft",
        "title": "Write & Document Craft",
        "commands": (
            ("/swarm why", "explain why the swarm chose this mode, cast and next step"),
            ("/swarm suggest", "five commands tailored to this chat and folder"),
            ("/swarm learn-voice <paths>", "distill writing samples into .swarm/rubrics/voice.md"),
            ("/swarm crystallize <name>", "export an agentskills.io-ready L3 skill directory"),
            ("/swarm eval --compare-skill <skill> --evidence-cmd <cmd>", "paired A/B ablation receipt"),
            ("/swarm help <topic>", "focused help: launch · steering · room · spaces · init · suggest · dry-run · why"),
        ),
        "recipes": (
            ("Draft a client report", "/swarm draft a client report from the notes and verify the numbers"),
            ("Edit for tone", "/swarm edit the launch announcement for a calmer tone"),
        ),
    },
    {
        "id": "organize_customize",
        "title": "Organize & Customize",
        "commands": (
            ("/swarm init", "set up .swarm/ for this folder (interactive; --link wires instruction files)"),
            ("/swarm space list / save <name> / attach <name> / detach", "Topic Spaces, named spaces and chat binding"),
            ("/swarm pack export / import <file.swarm.yaml>", "portable project blueprint"),
            ("/swarm say @<agent or all> <msg>", "Room mode only: speak directly to a specialist or the whole room"),
            ("/swarm onboard", "compiled wiki catch-up brief for this project"),
            ("/swarm import-memory <source>", "route memory lines into wiki pages, taste and facts"),
            ("/swarm evolution", "steward RSI canary ledger (--promote/--revert <id>)"),
            ("/swarm help", "this command and capability Master Table"),
        ),
        "recipes": (
            ("Set up this project", "/swarm init"),
            ("Preview before spending", "/swarm dry-run <goal>"),
        ),
    },
)

HELP_TOPICS: dict[str, dict[str, Any]] = {
    "launch": {
        "title": "Starting a swarm",
        "summary": "Hand one goal to a team; the team runs underneath while you keep working with Primary.",
        "lines": (
            "`/swarm <goal>` starts a swarm for a goal in this chat.",
            "`/swarm dry-run <goal>` previews the cast, mode, rubric and estimated spend with zero tokens.",
            "`/swarm --room <goal>` starts this run in room mode; `--pyramid` keeps the default.",
        ),
        "examples": ("/swarm add a settings page with tests", "/swarm dry-run audit the API for auth gaps"),
    },
    "status": {
        "title": "Checking progress",
        "summary": "One human summary; the machine board stays behind --verbose.",
        "lines": (
            "`/swarm status` shows goal, phase, teammates and what needs you.",
            "`/swarm status --verbose` prints the full board rows.",
        ),
        "examples": ("/swarm status", "/swarm status --verbose"),
    },
    "steering": {
        "title": "Answering and steering lanes",
        "summary": "Settle decisions and approvals, or nudge a single lane.",
        "lines": (
            "`/swarm reply <#id or @lane> <answer>` answers a question here; the lane resumes.",
            "`/swarm approve <#id>` and `/swarm reject <#id> [reason]` settle an approval.",
            "`/swarm nudge <@lane> [message]` and `/swarm retire <@lane> [reason]` adjust one lane.",
            "`/swarm pod pause / resume / steer <pod> [message]` moves a group of lanes together.",
        ),
        "examples": ("/swarm reply #12 use the existing schema", "/swarm approve #9"),
    },
    "room": {
        "title": "Pyramid and Room interaction modes",
        "summary": "Pyramid (default) keeps you with Primary; Room lets you talk to every agent directly.",
        "lines": (
            "Pyramid: you talk to Primary, who steers the team; sub-agents never message you directly.",
            "Room: `/swarm say @<agent or all> <msg>` and the Cockpit room composer steer specialists directly.",
            "Set it per project with `interaction_mode: room` or `interaction_mode: pyramid` in `.swarm/project.yaml`, or per run (`/swarm --room <goal>`).",
        ),
        "examples": ("/swarm say @coordinator keep the API stable", "/swarm --room audit the docs folder"),
    },
    "suggest": {
        "title": "Tailored suggestions",
        "summary": "Five commands chosen for this chat, folder and swarm state.",
        "lines": (
            "`/swarm suggest` reads the folder (git, tests, docs, .swarm/) and any running swarm.",
            "It prints five copy-pasteable commands with a one-line reason each.",
        ),
        "examples": ("/swarm suggest",),
    },
    "dry-run": {
        "title": "Zero-token preview",
        "summary": "A two-second preview of what a swarm would do before you spend anything.",
        "lines": (
            "`/swarm dry-run <goal>` shows the cast, orchestration mode, rubric and estimated spend.",
            "Nothing is started and no model is called: 0 tokens spent.",
            "Caps come from `.swarm/project.yaml` or plugin config (`max_cost_usd_default`, 0 = unlimited).",
        ),
        "examples": ("/swarm dry-run add a settings page with tests",),
    },
    "why": {
        "title": "Explain the swarm",
        "summary": "Why the swarm is in this mode, with this cast and these last calls.",
        "lines": (
            "`/swarm why` reads the running scope, `.swarm/` cascade and recent decisions.",
            "It never changes anything; it prints the reasoning trail you can act on.",
        ),
        "examples": ("/swarm why",),
    },
    "init": {
        "title": "Setting up .swarm/",
        "summary": "Create the standard project control tree and choose the interaction mode.",
        "lines": (
            "`/swarm init` asks for the interaction mode (pyramid or room) and whether to link AGENTS.md / CLAUDE.md.",
            "`/swarm init --link` links instruction files without questions; `--non-interactive` skips the prompts.",
            "Creates project.yaml, local.yaml, PINNED.md, brain/, roles/, workflows/, rubrics/, templates/, wiki/, tools/, outbox/.",
        ),
        "examples": ("/swarm init", "/swarm init --link"),
    },
    "spaces": {
        "title": "Topic Spaces and Named Spaces",
        "summary": "Isolated workspaces for folderless chats and permanent named spaces.",
        "lines": (
            "`/swarm space list` shows this chat's space and every named space.",
            "`/swarm space save <name>` promotes this Topic Space to a permanent Named Space.",
            "`/swarm space attach <name>` and `/swarm space detach` switch this chat's workspace.",
        ),
        "examples": ("/swarm space list", "/swarm space save launch-plan"),
    },
    "undo": {
        "title": "Undo, harvest and export",
        "summary": "Reversibility controls for what a swarm landed.",
        "lines": (
            "`/swarm undo` reverts only this swarm's landed commits (`--keep` keeps paths, `--all` widens).",
            "`/swarm undo --external` compensates approved external Outbox mutations when available.",
            "`/swarm harvest` lands verified lanes now; `--workstream <slug>` lands one workstream.",
            "`/swarm export` writes a proof capsule; `/swarm import <file>` rebuilds a swarm from a snapshot.",
        ),
        "examples": ("/swarm undo", "/swarm undo --external --dry-run"),
    },
    "harvest": {
        "title": "Harvesting verified lanes",
        "summary": "Land verified lanes before the whole scope closes.",
        "lines": (
            "`/swarm harvest` lands every verified lane now.",
            "`/swarm harvest --workstream <slug>` lands one workstream only.",
        ),
        "examples": ("/swarm harvest",),
    },
    "history": {
        "title": "Past swarms",
        "summary": "Every swarm this repo has run, with proof.",
        "lines": (
            "`/swarm history` lists past swarms here; `--all` widens to every repo.",
            "`/swarm history --inspect <id>` prints goal, verdicts, diffs and landing shas.",
            "`/swarm pin [<swarm-id>]` keeps a swarm in the history list.",
        ),
        "examples": ("/swarm history", "/swarm history --inspect sw-abc123"),
    },
    "fork": {
        "title": "Forking a swarm",
        "summary": "Branch a new swarm from this one, or from an earlier point.",
        "lines": (
            "`/swarm fork` branches a new swarm from the current one.",
            "`/swarm fork <seq> [goal]` branches from an earlier sequence and optionally re-aims it.",
        ),
        "examples": ("/swarm fork", "/swarm fork 12 ship the smaller fix"),
    },
    "pause": {
        "title": "Pause, resume and stop",
        "summary": "Lifecycle controls for the whole swarm.",
        "lines": (
            "`/swarm pause` gives your tools back while the team holds.",
            "`/swarm resume` carries on from where it paused.",
            "`/swarm stop` ends the swarm here and shows what changed.",
        ),
        "examples": ("/swarm pause", "/swarm resume"),
    },
    "pod": {
        "title": "Pods",
        "summary": "Move a pod of lanes together.",
        "lines": (
            "`/swarm pod list` shows every pod in this swarm.",
            "`/swarm pod pause|resume <pod>` holds or releases the pod.",
            "`/swarm pod steer <pod> [message]` sends one steer to every lane in the pod.",
        ),
        "examples": ("/swarm pod list", "/swarm pod steer backend focus on the failing test"),
    },
    "pack": {
        "title": "Project packs",
        "summary": "Portable `.swarm` blueprints without personal data.",
        "lines": (
            "`/swarm pack export <file.swarm.yaml>` writes the project's `.swarm/` blueprint.",
            "`/swarm pack import <file.swarm.yaml>` applies a blueprint here (local.yaml and outbox stay private).",
        ),
        "examples": ("/swarm pack export client.swarm.yaml",),
    },
    "cockpit": {
        "title": "Cockpit",
        "summary": "The desktop board beside your chat.",
        "lines": (
            "`Ctrl+K` opens the command palette (navigation plus recipes).",
            "`?` opens the Capability & Recipe Explorer with every command and recipe per intent.",
            "The room composer appears on the Board only in Room interaction mode.",
        ),
        "examples": ("Ctrl+K", "?"),
    },
    "workflows": {
        "title": "Workflows, splits and PRs",
        "summary": "Save runs as editable YAML, split coupled files and watch a pull request.",
        "lines": (
            "`/swarm save-workflow <name>` exports the current run to `.swarm/workflows/<name>.yaml`.",
            "`/swarm split <goal|bullet lines>` partitions coupled files (`--paths a,b`, `--max N`).",
            "`/swarm watch-pr <num>` plans fixes for checks, conflicts and review comments; no unapproved merge.",
        ),
        "examples": ("/swarm save-workflow tdd-flow", "/swarm split - add api tests; - fix parser"),
    },
    "hygiene": {
        "title": "Hygiene, memory and eval",
        "summary": "Doctor, wiki catch-up, memory import, voice, RSI ledger, crystallize and paired eval.",
        "lines": (
            "`/swarm hygiene [--fix]` grades A-F and makes a reversible timestamped backup before fixing.",
            "`/swarm onboard` prints the compiled wiki brief; `/swarm import-memory <source>` routes memory lines.",
            "`/swarm learn-voice <paths>` distills `.swarm/rubrics/voice.md`; `/swarm evolution` shows the canary ledger.",
            "`/swarm crystallize <name>` exports an L3 skill; `/swarm eval --compare-skill <skill> --evidence-cmd <cmd>` runs a paired ablation.",
        ),
        "examples": ("/swarm hygiene", "/swarm onboard", "/swarm eval --compare-modes solo,parallel --evidence-cmd pytest -q"),
    },
}

_HELP_TOPIC_ORDER = (
    "launch", "status", "steering", "room", "suggest", "dry-run", "why", "init", "spaces",
    "undo", "harvest", "history", "fork", "pause", "pod", "pack", "cockpit", "workflows", "hygiene",
)


def _edit_distance(a: str, b: str, *, cap: int = 3) -> int:
    """Small Damerau-Levenshtein distance (adjacent transposition counts as one edit)."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > cap:
        return cap + 1
    prev2 = list(range(lb + 1))
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            val = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                val = min(val, prev2[j - 2] + cost)
            cur[j] = val
        prev2, prev = prev, cur
    return prev[lb]


def _closest_word(word: str, vocab: tuple[str, ...] | list[str]) -> str:
    """Closest vocabulary word for a typed token, or ``""`` when it is too far away."""
    token = (word or "").strip().lower()
    if not token or len(token) < 4:
        return ""
    best, best_d = "", 99
    for cand in vocab:
        c = str(cand or "").strip().lower()
        if not c or c == "?" or len(c) < 3:
            continue
        d = _edit_distance(token, c)
        if d < best_d or (d == best_d and len(c) < len(best)):
            best, best_d = c, d
    limit = 1 if len(token) <= 5 else 2
    return best if best and best_d <= limit else ""


_QOL_HEADS = ("help", "suggest", "dry-run", "dryrun", "why", "say", "telemetry")
_REPAIR_VOCAB: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            *_CANONICAL_VERBS, *_UX_VERBS, "suggest", "dry-run", "why", "say", "init", "space",
            "pack", "land", "chore", "telemetry", *_SURFACE_VERBS,
        )
    )
)
_KNOWN_HEADS: frozenset[str] = frozenset(
    {
        *_VERB_ALIASES.keys(), *_UX_VERBS, *_QOL_HEADS, "init", "space", "pack", "routes",
        "delegation", "land", "chore", "telemetry", *_SURFACE_VERBS,
    }
)
_REPAIR_FOLLOWERS: frozenset[str] = frozenset(
    {
        "--verbose", "-v", "--all", "--inspect", "--keep", "--link", "--room", "--pyramid",
        "--non-interactive", "--yes", "-y", "list", "ls", "save", "attach", "detach", "export",
        "import", "pause", "resume", "steer", "hold", "unhold", "--fix", "--apply", "--json",
        "--external", "--trust", "--ttl-days", "--from", "--out", "--dry-run", "--force",
        "--force-promote", "--evidence-cmd", "--compare-skill", "--compare-modes", "--runs",
        "--paths", "--max", "--target-size", "--promote", "--revert", "--repo", "--approved",
        "--auto-merge", "--merge-method", "--body-file", "--description", "--example",
        "--anti-pattern", "--steps", "--baseline-mode", "--receipts-dir", "--skill-path",
        "--base-sha", "--model", "--limit", "--status", "--steward", "--max-chars",
    }
)
#: Everyday goal verbs that must never be "repaired" into a command verb.
_GOAL_WORDS: frozenset[str] = frozenset(
    {
        "fix", "add", "build", "make", "write", "run", "test", "tests", "check", "review", "plan",
        "debug", "set", "setup", "ship", "find", "search", "clean", "move", "copy", "update",
        "create", "refactor", "explain", "summarize", "draft", "audit", "design", "research",
        "compare", "improve", "remove", "delete", "rename", "split", "tune", "bench", "benchmark",
        "profile", "deploy", "monitor", "install", "upgrade", "migrate", "document", "read", "open",
        "start", "verify", "validate", "prove", "ensure", "handle", "solve", "investigate",
        "analyze", "analyse", "port", "wire", "hook", "patch", "report", "brief", "draft", "edit",
    }
)
_WORDISH_RE = re.compile(r"^[a-z][a-z-]{2,24}$")


def _repair_command_head(raw: str) -> tuple[str, str, str] | None:
    """Auto-repair a mistyped subcommand (``/swarm stauts`` -> ``/swarm status``).

    Only a bare mistyped head (or one followed by a flag, a ``#ref``/``@lane`` or a known
    sub-action) is repaired, so a real goal sentence is never rewritten into a command.
    Returns ``(repaired_raw, original_head, repaired_head)`` or ``None``.
    """
    words = (raw or "").split()
    if not words:
        return None
    raw_head = words[0]
    head = raw_head.lower()
    if not _WORDISH_RE.match(head) or head in _KNOWN_HEADS or head in _GOAL_WORDS:
        return None
    rest = words[1:]
    if rest:
        nxt = rest[0].lower()
        if not (nxt.startswith(("-", "#", "@")) or nxt in _REPAIR_FOLLOWERS):
            return None
    cand = _closest_word(head.replace("--", "-"), _REPAIR_VOCAB)
    if not cand or cand == head:
        return None
    # "--dryrun" style heads: strip flag dashes before comparing.
    fixed_head = cand
    return " ".join([fixed_head, *rest]), raw_head, fixed_head


def _strip_interaction_flags(raw: str) -> tuple[str, str]:
    """Split leading ``--room`` / ``--pyramid`` per-run flags off the argument string."""
    mode = ""
    words = (raw or "").split()
    while words and words[0].lower() in ("--room", "--pyramid"):
        mode = words[0].lower()[2:]
        words = words[1:]
    return mode, " ".join(words).strip()


def _topologies_module() -> Any:
    """Load ``_protocols.topologies`` (Wave 28.9A) in package or flat load mode."""
    try:
        if __package__:
            return importlib.import_module(f"{__package__}._protocols.topologies")
        return importlib.import_module("_protocols.topologies")
    except Exception:
        pass
    try:
        root = str(Path(__file__).resolve().parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module("_protocols.topologies")
    except Exception:
        return None


def _strip_topology_flags(raw: str) -> tuple[str, str]:
    """Strip ``--mode <mode>`` / ``--topology <mode>`` (also ``=`` form) from arguments."""
    mode = ""
    words = (raw or "").split()
    rest: list[str] = []
    idx = 0
    while idx < len(words):
        word = words[idx]
        low = word.lower()
        if low in ("--mode", "--topology", "--orchestration-mode"):
            if idx + 1 < len(words) and not words[idx + 1].startswith("-"):
                mode = words[idx + 1].strip()
                idx += 2
                continue
            if idx + 1 < len(words):
                mode = words[idx + 1].strip()
            idx += 2
            continue
        if low.startswith(("--mode=", "--topology=", "--orchestration-mode=")):
            mode = word.split("=", 1)[1].strip()
            idx += 1
            continue
        rest.append(word)
        idx += 1
    return mode, " ".join(rest).strip()


def _normalize_topology_arg(raw: str) -> tuple[str, str]:
    """Return ``(canonical_mode, error_text)`` for a user-supplied ``--mode`` argument."""
    token = str(raw or "").strip()
    if not token:
        return "", ""
    topo = _topologies_module()
    if topo is None:
        return "", "hermes-swarm: topology engine is unavailable on this host."
    try:
        mode = topo.normalize_topology(token)
        return mode, ""
    except Exception:
        modes = ", ".join(getattr(topo, "TOPOLOGY_IDS", ()) or ())
        return "", (
            f"hermes-swarm: unknown topology '{_rs._flat(token, 40)}'.\n"
            f"  choose one of: {modes or 'solo, sequential, parallel, router, hierarchical, generator_critic, iterative_refinement, handoff, group_chat, magentic, blackboard, hitl'}\n"
            "  example: /swarm --mode parallel <goal>"
        )


def _topology_info(data: Mapping[str, Any] | None = None, *, session: str = "", ref: str = "") -> dict[str, Any]:
    """Collect topology mode + CriticalSteps metrics from payload and/or the live scope row."""
    out: dict[str, Any] = {}
    if isinstance(data, Mapping):
        for src in (
            data,
            data.get("scope_metrics") if isinstance(data.get("scope_metrics"), Mapping) else None,
            (data.get("overview") or {}).get("scope_metrics") if isinstance(data.get("overview"), Mapping) and isinstance((data.get("overview") or {}).get("scope_metrics"), Mapping) else None,
            data.get("graph", {}).get("timeline") if isinstance(data.get("graph"), Mapping) and isinstance(data.get("graph", {}).get("timeline"), Mapping) else None,
        ):
            if not isinstance(src, Mapping):
                continue
            for key in ("topology", "topology_mode", "mode"):
                raw = src.get(key)
                if isinstance(raw, Mapping):
                    raw = raw.get("mode") or raw.get("topology")
                if isinstance(raw, str) and raw.strip() and raw.strip() != "auto":
                    out.setdefault("mode", raw.strip())
            for src_key, dst_key in (
                ("topology_reason", "reason"),
                ("reason", "reason"),
                ("critical_steps", "critical_steps"),
                ("total_steps", "total_steps"),
                ("parallel_speedup_factor", "parallel_speedup_factor"),
            ):
                val = src.get(src_key)
                if val is not None and dst_key not in out:
                    out[dst_key] = val
        active = data.get("active_scope") if isinstance(data.get("active_scope"), Mapping) else None
        if active is not None:
            lp = active.get("loop_spec") if isinstance(active.get("loop_spec"), Mapping) else None
            if lp:
                lp_mode = str(lp.get("selected_topology") or lp.get("topology") or lp.get("orchestration_mode") or "").strip()
                if lp_mode and lp_mode != "auto" and "mode" not in out:
                    out["mode"] = lp_mode
    if (not out.get("mode") or out.get("critical_steps") is None) and (session or ref):
        db_info = _topology_info_from_scope(session, ref or str((data or {}).get("scope_id") or ""))
        for key, val in db_info.items():
            if val is not None and (key not in out or out.get(key) in (None, "")):
                out[key] = val
    return out


def _topology_info_from_scope(session: str, scope_ref: str = "") -> dict[str, Any]:
    if not session and not scope_ref:
        return {}
    conn = None
    must_close = False
    try:
        conn, must_close, scope_id, _err = _reversibility_conn(session, scope_ref)
    except Exception:
        return {}
    if conn is None:
        return {}
    try:
        bus_mod = _rs._bus_mod()
        scope = dict(bus_mod.scope_get(conn, scope_id) or {}) if bus_mod is not None else {}
        def _lp_parse(raw: Any) -> dict[str, Any]:
            if isinstance(raw, Mapping):
                return dict(raw)
            try:
                parsed = json.loads(str(raw or "{}"))
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        lp = _lp_parse(scope.get("loop_spec_json"))
        metrics: dict[str, Any] = {}
        selection: dict[str, Any] = {}
        telemetry: dict[str, Any] = {}
        kv_get = getattr(bus_mod, "runtime_kv_get", None) if bus_mod is not None else None
        if callable(kv_get):
            for key, var in (("scope_metrics", "metrics"), ("topology_selection", "selection"), ("critical_telemetry", "telemetry")):
                try:
                    val = kv_get(conn, scope_id, key, default={}) or {}
                except Exception:
                    val = {}
                if isinstance(val, dict):
                    if var == "metrics":
                        metrics = val
                    elif var == "selection":
                        selection = val
                    else:
                        telemetry = val
        info: dict[str, Any] = {}
        mode = str(
            lp.get("selected_topology") or lp.get("topology") or selection.get("mode")
            or metrics.get("topology") or lp.get("orchestration_mode") or ""
        ).strip()
        if mode and mode != "auto":
            info["mode"] = mode
        reason = str(lp.get("topology_reason") or selection.get("reason") or metrics.get("topology_reason") or "").strip()
        if reason:
            info["reason"] = reason
        source = telemetry or metrics
        for key in ("critical_steps", "total_steps", "parallel_speedup_factor"):
            if source.get(key) is not None:
                info[key] = source.get(key)
            elif metrics.get(key) is not None:
                info[key] = metrics.get(key)
        return info
    except Exception:
        return {}
    finally:
        if conn is not None:
            try:
                _rs._close_conn(conn, force_close=must_close)
            except Exception:
                pass


def _topology_metric_text(val: Any) -> str:
    try:
        num_v = float(val)
    except (TypeError, ValueError):
        return str(val or "0")
    if abs(num_v - round(num_v)) < 1e-9:
        return str(int(round(num_v)))
    return f"{num_v:.2f}".rstrip("0").rstrip(".")


def _topology_line(data: Mapping[str, Any] | None = None, *, info: Mapping[str, Any] | None = None) -> str:
    topo = dict(info) if isinstance(info, Mapping) else _topology_info(data)
    mode = str(topo.get("mode") or "").strip()
    reason = str(topo.get("reason") or "").strip()
    has_metrics = any(topo.get(k) is not None for k in ("critical_steps", "total_steps", "parallel_speedup_factor"))
    if not mode and not has_metrics:
        return ""
    label = mode or "auto"
    if reason:
        label += f" ({reason})"
    bits = [label]
    if topo.get("critical_steps") is not None:
        bits.append(f"critical_steps {_topology_metric_text(topo.get('critical_steps'))}")
    if topo.get("total_steps") is not None:
        bits.append(f"total_steps {_topology_metric_text(topo.get('total_steps'))}")
    if topo.get("parallel_speedup_factor") is not None:
        bits.append(f"parallel_speedup_factor {_topology_metric_text(topo.get('parallel_speedup_factor'))}×")
    return "Topology   " + " · ".join(bits)


def _persist_scope_topology(session: str, scope_id: str, mode: str) -> bool:
    """Persist an explicit ``/swarm --mode <mode>`` selection on the scope loop_spec."""
    if not mode:
        return False
    conn = None
    must_close = False
    try:
        conn, must_close, sid, _err = _reversibility_conn(session, scope_id)
        if conn is None:
            return False
        bus_mod = _rs._bus_mod()
        scope = dict(bus_mod.scope_get(conn, sid) or {}) if bus_mod is not None else {}
        raw_lp = scope.get("loop_spec_json")
        try:
            lp = json.loads(str(raw_lp or "{}")) if not isinstance(raw_lp, Mapping) else dict(raw_lp)
        except Exception:
            lp = {}
        if not isinstance(lp, dict):
            lp = {}
        lp["topology"] = mode
        lp["selected_topology"] = mode
        lp["topology_requested"] = mode
        lp["topology_reason"] = "explicit"
        lp["topology_updated_ts"] = time.time()
        conn.execute(
            "UPDATE scopes SET loop_spec_json = ? WHERE scope_id = ?",
            (json.dumps(lp, ensure_ascii=False), sid),
        )
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                _rs._close_conn(conn, force_close=must_close)
            except Exception:
                pass


_RUN_INTERACTION_OVERRIDE: dict[str, str] = {}


def _interaction_mode_effective(
    ctx: Any = None,
    *,
    session: str = "",
    run_mode: str = "",
    cascade_config: Mapping[str, Any] | None = None,
) -> str:
    """Resolve ``pyramid`` (default) or ``room``: run flag > chat override > env > cascade > config."""

    def _norm(value: Any) -> str:
        text = str(value or "").strip().lower()
        return text if text in ("pyramid", "room") else ""

    for candidate in (
        run_mode,
        _RUN_INTERACTION_OVERRIDE.get(session, "") if session else "",
        os.environ.get("HERMES_SWARM_INTERACTION_MODE", ""),
    ):
        mode = _norm(candidate)
        if mode:
            return mode
    cfg = cascade_config if isinstance(cascade_config, Mapping) else _cascade_config(ctx)
    mode = _norm(cfg.get("interaction_mode"))
    if mode:
        return mode
    # Wave 28.6A canonical resolver (.swarm cascade > plugin config > pyramid) when present.
    pcfg = _policies_config_module()
    resolver = getattr(pcfg, "resolve_interaction_mode", None) if pcfg is not None else None
    if callable(resolver):
        try:
            mode = _norm(resolver(_command_cwd(ctx)))
            if mode:
                return mode
        except Exception:
            pass
    try:
        rc = _rs.get_runtime_config()
        mode = _norm((rc or {}).get("interaction_mode") if isinstance(rc, Mapping) else "")
        if mode:
            return mode
    except Exception:
        pass
    return "pyramid"


def _cascade_config(ctx: Any = None) -> Mapping[str, Any]:
    """Read-only project cascade config (``{}`` when the spaces engine is unavailable)."""
    cascade = _spaces_submodule("cascade")
    if cascade is None:
        return {}
    try:
        snap = cascade.resolve_cascade(project_root=_command_cwd(ctx))
    except Exception:
        return {}
    cfg = snap.get("config") if isinstance(snap, Mapping) else None
    return cfg if isinstance(cfg, Mapping) else {}


_RUBRIC_POSTURES: dict[str, str] = {
    "flow_off": "flow — no checklist; trust the delivered diff",
    "standard": "standard — evidence-backed acceptance + an independent @verifier verdict",
    "strict": "strict — executable oracle, test-tamper lock, independent blinded judge",
    "paranoid": "paranoid — executable oracle + a second independent judge and outbox review",
    "dynamic": "dynamic rubric — concrete criteria written at turn 0, then verified",
    "dynamic_rubric": "dynamic rubric — concrete criteria written at turn 0, then verified",
    "executable": "executable oracle — declared checks must exit 0 and a judge confirms the proof",
    "executable_oracle": "executable oracle — declared checks must exit 0 and a judge confirms the proof",
    "fact_source_check": "fact check — claims must point at tool spans and sources",
}


def _rubric_line(posture: str) -> str:
    key = str(posture or "standard").strip().lower()
    return _RUBRIC_POSTURES.get(key, f"{key} — checks declared at turn 0 and confirmed by an independent @verifier")


_DRY_RUN_CASTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("ssh", "gpu", "kernel", "cuda", "benchmark", "server", "devbox", "remote", "latency"),
        ("@coordinator", "@devops", "@coder", "@verifier"),
    ),
    (
        ("test", "tests", "bug", "fix", "refactor", "implement", "code", "api", "feature", "settings"),
        ("@coordinator", "@coder", "@verifier", "@reviewer"),
    ),
    (
        ("research", "compare", "survey", "literature", "sources", "cite", "citations", "brief"),
        ("@coordinator", "@researcher", "@analyst", "@verifier"),
    ),
    (
        ("decide", "debate", "council", "options", "tradeoff", "tradeoffs", "choose", "premortem"),
        ("@coordinator", "@advocate", "@skeptic", "@synthesizer"),
    ),
    (
        ("write", "draft", "edit", "document", "report", "prose", "copy", "announcement"),
        ("@coordinator", "@writer", "@editor", "@verifier"),
    ),
)
_DRY_RUN_DEFAULT_CAST = ("@coordinator", "@coder", "@verifier")
_DRY_RUN_BUDGET_S = 2.0
_DRY_RUN_TOKENS_PER_SEAT = 24000
_DRY_RUN_LOW_USD_PER_MTOK = 0.20
_DRY_RUN_HIGH_USD_PER_MTOK = 0.90


def _dry_run_cast(goal: str) -> tuple[str, ...]:
    low = f" {str(goal or '').lower()} "
    for words, cast in _DRY_RUN_CASTS:
        if any(f" {w} " in low or low.strip().startswith(w) for w in words):
            return cast
    return _DRY_RUN_DEFAULT_CAST


def _policies_submodule(name: str) -> Any:
    """Import ``_policies.<name>`` (package, facade or flat load mode); ``None`` on failure."""
    root_pkg = (__package__ or "").strip()
    if root_pkg:
        try:
            return importlib.import_module(f"{root_pkg}._policies.{name}")
        except Exception:
            pass
    try:
        root = str(Path(__file__).resolve().parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module(f"_policies.{name}")
    except Exception:
        return None


def _feature_catalog_module() -> Any:
    """The Wave 28.6A feature registry (``_policies/feature_catalog.py``), or ``None``."""
    return _policies_submodule("feature_catalog")


def _policies_config_module() -> Any:
    """The Wave 28.6A interaction resolution (``_policies/config.py``), or ``None``."""
    return _policies_submodule("config")


def _capability_count() -> int:
    """Number of capabilities indexed in the feature catalog (0 when it is not loaded)."""
    catalog = _feature_catalog_module()
    if catalog is None:
        return 0
    fn = getattr(catalog, "catalog_stats", None)
    try:
        stats = fn() if callable(fn) else {}
        total = int((stats or {}).get("total") or 0)
        if total:
            return total
    except Exception:
        pass
    return len(getattr(catalog, "ALL_FEATURES", ()) or ())


def _help_text(topic: str = "") -> str:
    """`/swarm help [topic]` — categorized Markdown Master Table or one focused topic."""
    name = (topic or "").strip().lower().lstrip("#").replace("_", "-")
    if name:
        key = name if name in HELP_TOPICS else _closest_word(name, _HELP_TOPIC_ORDER)
        if not key:
            return (
                f"hermes-swarm: no help topic {name!r}.\n"
                f"  Topics: {' · '.join(_HELP_TOPIC_ORDER)}\n"
                "  /swarm help shows the full Master Table."
            )
        entry = HELP_TOPICS[key]
        lines = [f"hermes-swarm help — {entry['title']}", f"  {entry['summary']}"]
        for item in entry.get("lines") or ():
            lines.append(f"  · {item}")
        examples = list(entry.get("examples") or ())
        if examples:
            lines.append("Examples:")
            lines.extend(f"  {ex}" for ex in examples)
        lines.append(f"  Next: /swarm help (Master Table) · topics: {' · '.join(_HELP_TOPIC_ORDER)}")
        return "\n".join(lines)
    cap_count = _capability_count()
    cap_note = f" · {cap_count} capabilities indexed in the catalog" if cap_count else ""
    lines = [
        "hermes-swarm — command and capability Master Table",
        "  Start with `/swarm <goal>` · preview with `/swarm dry-run <goal>` · tailor with `/swarm suggest` · detail with `/swarm help <topic>`"
        + cap_note,
        "| intent | commands |",
        "|---|---|",
    ]
    for intent in HELP_INTENTS:
        cmds = " · ".join(f"`{cmd}`" for cmd, _desc in intent["commands"])
        lines.append(f"| {intent['title']} | {cmds} |")
    lines.append(
        "| Cockpit | `Ctrl+K` command palette (navigation + recipes) · `?` Capability & Recipe Explorer |"
    )
    lines.append(
        "Recipes: "
        + " · ".join(f"`{recipe}`" for intent in HELP_INTENTS for _label, recipe in intent["recipes"][:1])
    )
    lines.append("Topics: " + " · ".join(_HELP_TOPIC_ORDER))
    return "\n".join(lines)


def _suggest_lines(ctx: Any, session: str) -> tuple[str, list[tuple[str, str]]]:
    """``(folder_label, [(command, reason), ...])`` — five tailors for this chat and folder."""
    cwd = _command_cwd(ctx)
    label = str(cwd.name or cwd) or "this folder"
    cfg = _cascade_config(ctx)
    mode = _interaction_mode_effective(ctx, session=session, cascade_config=cfg)
    candidates: list[tuple[str, str]] = []
    running = _open_scope_for_session(session) if session else ""
    if running and session:
        try:
            awaiting = _board_needs_you(session, running)
        except Exception:
            awaiting = {}
        items = _needs_you_items(awaiting if isinstance(awaiting, Mapping) else {}, scope_id=running)
        for item in items[:2]:
            if item.get("kind") == "decision":
                candidates.append(
                    (f"/swarm reply #{item['ref']} <your answer>", "settle the open decision so that lane resumes")
                )
            else:
                candidates.append((f"/swarm approve #{item['ref']}", "approve the pending action and unblock the team"))
        candidates.append(("/swarm status --verbose", "see every lane, check and blocker right now"))
        candidates.append(("/swarm why", "why the swarm chose this mode, cast and last calls"))
        if mode == "room":
            candidates.append(("/swarm say @coordinator <message>", "room mode: steer the team directly"))
        candidates.append(("/swarm dry-run <next goal>", "preview the cast and spend before starting another"))
    else:
        try:
            names = {p.name.lower() for p in cwd.iterdir()}
        except Exception:
            names = set()
        has_swarm_dir = (cwd / ".swarm").is_dir()
        if not has_swarm_dir:
            candidates.append(("/swarm init", "set up .swarm/ here: PINNED.md, brain, roles, rubrics, workflows"))
        is_git = (cwd / ".git").exists()
        has_tests = bool(
            names & {"tests", "test", "pytest.ini", "pyproject.toml", "package.json", "tox.ini", "setup.cfg"}
        ) or any(cwd.glob("test_*.py"))
        has_docs = bool(names & {"docs", "readme.md", "readme.rst", "notes.md"}) or any(
            p.suffix.lower() in (".md", ".mdx", ".rst") for p in list(cwd.glob("*.md"))[:20]
        )
        if is_git:
            candidates.append(
                (
                    "/swarm review the uncommitted changes and fix what the checks flag",
                    "git repo here: review, fix and verify with the test suite",
                )
            )
        if has_tests:
            candidates.append(
                (
                    "/swarm fix the failing tests and verify with the test command",
                    "tests detected here: red to green with an independent verifier",
                )
            )
        if has_docs:
            candidates.append(
                (
                    "/swarm draft a brief from the docs in this folder and verify the facts",
                    "docs found here: research, synthesis and a checked draft",
                )
            )
        if mode == "room":
            candidates.append(("/swarm say @coordinator <message>", "room mode: speak directly to the team"))
        candidates.append(("/swarm dry-run <goal>", "2s zero-token preview: cast, mode, rubric, estimated spend"))
        candidates.append(("/swarm help <topic>", "focused help: launch · steering · room · spaces · init · why"))
    padding: tuple[tuple[str, str], ...] = (
        ("/swarm status", "where things stand and what needs you"),
        ("/swarm help", "the full command and capability Master Table"),
        ("/swarm <goal>", "hand a goal to a verified team"),
        ("/swarm suggest", "five commands tailored to this chat and folder"),
        ("/swarm dry-run <goal>", "zero-token preview before spending"),
    )
    chosen: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in (*candidates, *padding):
        cmd = str(item[0] or "").strip()
        if not cmd or cmd in seen:
            continue
        seen.add(cmd)
        chosen.append((cmd, str(item[1] or "").strip()))
        if len(chosen) >= 5:
            break
    return label, chosen


def _suggest_text(ctx: Any, session: str) -> str:
    """`/swarm suggest` — five commands tailored to this chat and folder."""
    try:
        label, items = _suggest_lines(ctx, session)
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        return f"hermes-swarm: could not build suggestions ({_rs._flat(str(exc), 120)})."
    if not items:
        return "hermes-swarm: nothing tailored right now — try /swarm help."
    mode = _session_interaction_mode(ctx, session)
    lines = [f"hermes-swarm suggestions for {label} ({mode} mode)"]
    for idx, (cmd, reason) in enumerate(items[:5], start=1):
        lines.append(f"  {idx}. {cmd}  — {reason}")
    lines.append("  More: /swarm help (Master Table) · /swarm help <topic>")
    return "\n".join(lines)


def _dry_run_text(ctx: Any, session: str, goal: str) -> str:
    """`/swarm dry-run <goal>` — two-second, zero-token preview of what a swarm would do."""
    started = time.monotonic()
    goal_text = _rs._flat(goal, 140).strip()
    if not goal_text:
        return (
            "Usage: /swarm dry-run <goal>\n"
            "  Shows the cast, orchestration mode, rubric and estimated spend in ~2 seconds — nothing starts, 0 tokens spent."
        )
    cfg = _cascade_config(ctx)
    mode = _interaction_mode_effective(ctx, session=session, cascade_config=cfg)
    orch = str(cfg.get("orchestration_mode") or "auto").strip() or "auto"
    posture = str(cfg.get("verification_posture") or "standard").strip() or "standard"
    cast = _dry_run_cast(goal_text)
    seats = len(cast)
    est_tokens = seats * _DRY_RUN_TOKENS_PER_SEAT
    low_usd = est_tokens * _DRY_RUN_LOW_USD_PER_MTOK / 1_000_000.0
    high_usd = est_tokens * _DRY_RUN_HIGH_USD_PER_MTOK / 1_000_000.0
    cap = 0.0
    for key in ("max_cost_usd_default", "max_cost_usd", "max_spend_usd"):
        try:
            cap = float(cfg.get(key) or 0.0)
        except Exception:
            cap = 0.0
        if cap > 0:
            break
    cap_txt = f"${cap:.2f} cap" if cap > 0 else "cap off (0 = unlimited)"
    interaction_txt = (
        f"interaction {mode} (direct room chat on)" if mode == "room" else f"interaction {mode} (you talk to Primary)"
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)
    lines = [
        "hermes-swarm dry run — nothing started, 0 tokens spent",
        f"  goal        {goal_text}",
        f"  cast        {' · '.join(cast)} ({seats} seats)",
        f"  mode        {orch} (pyramid) · {interaction_txt}",
        f"  rubric      {posture} — {_rubric_line(posture)}",
        f"  spend       ~${low_usd:.2f}–${high_usd:.2f} estimate ({seats} seats) · {cap_txt}",
        f"  preview     {elapsed_ms} ms (budget {int(_DRY_RUN_BUDGET_S * 1000)} ms, zero tokens)",
        "  next        /swarm <goal> starts it for real · /swarm suggest for other fits",
    ]
    return "\n".join(lines)


def _scope_goal(scope: Mapping[str, Any]) -> str:
    """Human goal text from a scope row (``vision_anchor`` dict or ``vision_anchor_json``)."""
    raw: Any = scope.get("vision_anchor")
    if raw is None:
        raw = scope.get("vision_anchor_json") or scope.get("goal") or ""
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            raw = json.loads(raw)
        except Exception:
            pass
    if isinstance(raw, Mapping):
        for key in ("goal", "summary", "vision", "title"):
            text = str(raw.get(key) or "").strip()
            if text:
                return _rs._flat(text, 110)
    return _rs._flat(raw if isinstance(raw, str) else "", 110)


def _scope_loop_interaction_mode(scope: Any) -> str:
    """Per-run interaction mode persisted on the scope ``loop_spec`` (Wave 28.6A), or ``\"\"``."""
    if not isinstance(scope, Mapping):
        return ""
    for raw in (scope.get("loop_spec"), scope.get("loop_spec_json")):
        parsed: Any = raw
        if isinstance(raw, str) and raw.strip().startswith("{"):
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = None
        if isinstance(parsed, Mapping):
            mode = str(parsed.get("interaction_mode") or "").strip().lower()
            if mode in ("pyramid", "room"):
                return mode
    return ""


def _session_interaction_mode(ctx: Any, session: str, *, run_mode: str = "") -> str:
    """Effective mode for a chat: run flag/override > running scope loop_spec > cascade/config."""
    if run_mode in ("room", "pyramid"):
        return run_mode
    if session and session in _RUN_INTERACTION_OVERRIDE:
        return _RUN_INTERACTION_OVERRIDE[session]
    if session:
        try:
            conn, must_close, _scope_id, _err, scope = _cli_conn(session)
        except Exception:
            conn, must_close, scope = None, False, {}
        if conn is not None:
            try:
                mode = _scope_loop_interaction_mode(scope)
            finally:
                _rs._close_conn(conn, force_close=must_close)
            if mode:
                return mode
    return _interaction_mode_effective(ctx, session=session)


def _why_text(ctx: Any, session: str, ref: str = "") -> str:
    """`/swarm why` — why the swarm is in this mode, with this cast and these last calls."""
    conn, must_close, scope_id, _err, scope = _cli_conn(session, ref)
    if conn is None:
        return (
            "hermes-swarm: no swarm is running in this chat, so there is nothing to explain.\n"
            "  /swarm <goal> starts one · /swarm dry-run <goal> previews what it would do · /swarm help why"
        )
    try:
        cfg = _cascade_config(ctx)
        goal = _scope_goal(scope)
        interaction = _session_interaction_mode(ctx, session)
        orch = str(cfg.get("orchestration_mode") or "auto").strip() or "auto"
        topo_info = _topology_info(scope, session=session, ref=scope_id)
        ortho_mode = str(topo_info.get("mode") or "").strip()
        if ortho_mode:
            orch = ortho_mode
        elif orch not in ("", "auto") and _topologies_module() is not None and getattr(_topologies_module(), "is_topology", lambda _x: False)(orch):
            ortho_mode = orch
        posture = str(cfg.get("verification_posture") or "standard").strip() or "standard"
        mode_note = (
            "direct room chat on" if interaction == "room" else "you talk to Primary; the team runs underneath"
        )
        lines = [
            "hermes-swarm why — what this swarm is doing and why",
            f"  goal        {goal or '(no goal recorded)'}",
            f"  mode        {orch} · interaction {interaction} ({mode_note})",
            f"  rubric      {posture} — {_rubric_line(posture)}",
        ]
        topo_reason = str(topo_info.get("reason") or "").strip()
        if ortho_mode or topo_reason:
            lines.append(
                "  topology    "
                + (ortho_mode or "auto")
                + (f" — {topo_reason}" if topo_reason else "")
            )
        if any(topo_info.get(k) is not None for k in ("critical_steps", "total_steps", "parallel_speedup_factor")):
            lines.append(
                "  efficiency  "
                + " · ".join(
                    f"{k} {_topology_metric_text(topo_info.get(k))}"
                    for k in ("critical_steps", "total_steps", "parallel_speedup_factor")
                    if topo_info.get(k) is not None
                )
            )
        cast: list[str] = []
        bus_mod = _rs._bus_mod()
        roster_fn = getattr(bus_mod, "roster_list", None) if bus_mod is not None else None
        if callable(roster_fn):
            try:
                for member in roster_fn(conn, scope_id) or []:
                    if not isinstance(member, Mapping):
                        continue
                    name = str(member.get("role_name") or member.get("role_profile") or "").strip()
                    if name and f"@{name}" not in cast:
                        cast.append(f"@{name}")
            except Exception:
                cast = []
        lines.append(f"  cast        {' · '.join(cast[:8]) if cast else ' · '.join(_DRY_RUN_DEFAULT_CAST)}")
        rows: list[Any] = []
        try:
            rows = conn.execute(
                "SELECT kind, sender_name, body FROM messages WHERE scope_id=? "
                "AND kind IN ('steer','need_decision','verdict','verdict_fail','decision') "
                "ORDER BY id DESC LIMIT 4",
                (scope_id,),
            ).fetchall()
        except Exception:
            rows = []
        if rows:
            lines.append("  last calls")
            for row in rows:
                kind = str(row[0] or "info")
                who = str(row[1] or "").strip()
                body = _rs._flat(row[2] or "", 96)
                lines.append(f"    · [{kind}] {('@' + who + ': ') if who else ''}{body}")
        else:
            lines.append("  last calls  none yet — the team is still planning")
        try:
            awaiting = _board_needs_you(session, scope_id) if session else {}
        except Exception:
            awaiting = {}
        items = _needs_you_items(awaiting if isinstance(awaiting, Mapping) else {}, scope_id=scope_id)
        if items:
            lines.append(f"  needs you   {len(items)} item(s) — /swarm status shows them")
        lines.append("  next        /swarm status · /swarm suggest · /swarm help why")
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        return f"hermes-swarm: could not explain this swarm ({_rs._flat(str(exc), 120)})."
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _say_text(ctx: Any, session: str, target: str, message: str) -> str:
    """`/swarm say @<agent|all> <msg>` — Room mode only; pyramid keeps you with Primary."""
    mode = _session_interaction_mode(ctx, session)
    who = target.strip()
    bare = who.lower().lstrip("@")
    if mode != "room":
        return (
            "hermes-swarm: direct room chat is off in pyramid mode — you talk to Primary and the team runs underneath.\n"
            "  turn it on: add `interaction_mode: room` to .swarm/project.yaml, or run /swarm --room <goal>\n"
            f"  asked for @{bare} · /swarm help room"
        )
    if not message:
        return "Usage: /swarm say @<agent|all> <message>   (room mode)"
    dispatch_tool = getattr(ctx, "dispatch_tool", None)
    if not callable(dispatch_tool):
        return "hermes-swarm: this host cannot post into the room from here."
    to_arg = "all" if bare in ("all", "here") else who
    try:
        out = dispatch_tool("hive_post", {"to": to_arg, "message": message, "kind": "steer"}, session_id=session)
        data = json.loads(out) if isinstance(out, str) else out
    except Exception as exc:  # noqa: BLE001
        return f"hermes-swarm: could not post into the room ({_rs._flat(str(exc), 120)})."
    if not isinstance(data, Mapping) or not data.get("ok"):
        detail = _rs._flat((data.get("error") if isinstance(data, Mapping) else "") or "refused", 140)
        return f"hermes-swarm: room post refused — {detail}."
    return (
        f"hermes-swarm: said to @{bare} in the room.\n"
        "  /swarm status shows the reply; /swarm help room explains the mode."
    )


def _wrap_text(ctx: Any, session: str, rest: str = "") -> str:
    """`/swarm wrap [--dry]` — 30s graceful wrap-up synthesis posted as a pinned status card."""
    dry = any(w.lower() in ("--dry", "--dry-run", "dry") for w in (rest or "").split())
    conn, must_close, scope_id, err = _reversibility_conn(session)
    if conn is None:
        return f"hermes-swarm: /swarm wrap unavailable — {err}."
    try:
        mod = _tools_module()
        fn = getattr(mod, "swarm_wrap_helper", None) if mod is not None else None
        if not callable(fn):
            return "hermes-swarm: /swarm wrap is unavailable on this host."
        raw = fn(conn, scope_id, session_id=session, post_summary=not dry)
        data = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(data, Mapping) or not data.get("ok"):
            detail = _rs._flat((data.get("error") if isinstance(data, Mapping) else "") or "refused", 140)
            return f"hermes-swarm: wrap synthesis failed — {detail}."
        lines = [f"hermes-swarm wrap — {_rs._flat(data.get('summary') or '', 240)}"]
        if data.get("posted"):
            lines.append("  pinned status card posted on the board")
        elif dry:
            lines.append("  dry preview (nothing posted)")
        lines.append("  /swarm status shows the full board · /swarm stop ends the swarm")
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        return f"hermes-swarm: wrap synthesis failed ({_rs._flat(str(exc), 120)})."
    finally:
        _rs._close_conn(conn, force_close=must_close)


# ── Wave 28 surface wiring: deferred CLI verbs (28.10–28.17, 28.20) ──────────

_SURFACE_BARE_VERBS = frozenset({"onboard", "hygiene", "evolution", "doctor"})


def _resolve_state_root() -> Path:
    """Canonical external state root (``EL-13``): never falls back inside a clean repo."""
    fn = getattr(_path_utils, "hermes_swarm_state_root", None) if _path_utils is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return Path(fn())
    raw_home = str(os.environ.get("HERMES_HOME") or "").strip()
    base = Path(raw_home).expanduser() if raw_home else (Path.home() / ".hermes")
    return base / "plugin-data" / "hermes-swarm" / "state"


def _resolve_space_for_command(ctx: Any, session: str, *, create: bool = False) -> dict[str, Any]:
    """Resolve the active Topic Space or project storage without creating repo ``.swarm/`` debris."""
    resolver = _spaces_submodule("resolver")
    if resolver is None or not callable(getattr(resolver, "resolve_space", None)):
        return {}
    try:
        rec = resolver.resolve_space(
            cwd=_command_cwd(ctx),
            session_id=session,
            conversation_id=_command_conversation_key(session),
            create=create,
            ctx=ctx,
        )
        return dict(rec) if isinstance(rec, Mapping) and rec.get("ok") else {}
    except Exception:
        return {}


def _pkg_submodule(pkg: str, name: str) -> Any:
    """Import ``_pkg.<name>`` in package or flat/bare mode; ``None`` on failure."""
    root_pkg = (__package__ or "").strip()
    if root_pkg:
        try:
            return importlib.import_module(f"{root_pkg}.{pkg}.{name}")
        except Exception:
            pass
    try:
        root = str(Path(__file__).resolve().parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        return importlib.import_module(f"{pkg}.{name}")
    except Exception:
        return None


def _surface_tokens(text: str) -> list[str]:
    """Quote-aware whitespace tokenizer for CLI flags (keeps quoted paths/descriptions whole)."""
    out: list[str] = []
    for match in re.finditer(r'"[^"]*"|\'[^\']*\'|\S+', text or ""):
        raw = match.group(0)
        if len(raw) >= 2 and raw[0] in ("'", '"') and raw[-1] == raw[0]:
            raw = raw[1:-1]
        out.append(raw)
    return out


def _surface_args(
    text: str, *, value_flags: tuple[str, ...] = (), bool_flags: tuple[str, ...] = ()
) -> tuple[list[str], dict[str, Any]]:
    """``(positional_tokens, flags)`` for simple ``--flag value`` / ``--flag`` CLI args."""
    values = {f.lower() for f in value_flags}
    bools = {f.lower() for f in bool_flags}
    tokens = _surface_tokens(text)
    positional: list[str] = []
    flags: dict[str, Any] = {}
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        low = token.lower()
        key = low.lstrip("-").replace("-", "_")
        if low in bools:
            flags[key] = True
        elif low in values:
            if idx + 1 < len(tokens):
                flags[key] = tokens[idx + 1]
                idx += 1
            else:
                flags[key] = ""
        elif low.startswith("--") and "=" in low:
            head, val = token.split("=", 1)
            head_low = head.lower()
            if head_low in bools or head_low in values:
                flags[head_low.lstrip("-").replace("-", "_")] = (
                    val if head_low in values else val.strip().lower() not in ("0", "false", "no", "off")
                )
            else:
                positional.append(token)
        else:
            positional.append(token)
        idx += 1
    return positional, flags


def _surface_int(value: Any, default: int, *, low: int = 0, high: int = 10_000) -> int:
    try:
        num = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _surface_path(cwd: Path, raw: Any) -> Path:
    path = Path(str(raw or "").strip()).expanduser()
    if not path.is_absolute():
        path = cwd / path
    return path


def _workflow_dep_names(raw_dep: Any, id_to_name: Mapping[int, str], earlier: set[str]) -> list[str]:
    """Map recorded step dependency ids (list/dict predicates) to earlier workflow step names."""
    if isinstance(raw_dep, str):
        try:
            raw_dep = json.loads(raw_dep)
        except Exception:
            return []
    out: list[str] = []
    if isinstance(raw_dep, (list, tuple, set)):
        for item in raw_dep:
            if isinstance(item, (list, tuple, set, dict)):
                for name in _workflow_dep_names(item, id_to_name, earlier):
                    if name not in out:
                        out.append(name)
                continue
            try:
                name = id_to_name.get(int(item), "")
            except (TypeError, ValueError):
                name = ""
            if name and name in earlier and name not in out:
                out.append(name)
        return out
    if isinstance(raw_dep, Mapping):
        for key in ("all", "any", "on_fail"):
            if key in raw_dep:
                for name in _workflow_dep_names(raw_dep.get(key), id_to_name, earlier):
                    if name not in out:
                        out.append(name)
        quorum = raw_dep.get("quorum")
        if isinstance(quorum, Mapping) and "of" in quorum:
            for name in _workflow_dep_names(quorum.get("of"), id_to_name, earlier):
                if name not in out:
                    out.append(name)
    return out


def _save_workflow_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm save-workflow <name> [--force]` — export the current ad-hoc run to YAML."""
    positional, flags = _surface_args(rest, bool_flags=("--force",))
    name = str(positional[0] if positional else "").strip()
    if not name:
        return "Usage: /swarm save-workflow <name> [--force]"
    slug = name.lower().strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", slug):
        return (
            "hermes-swarm: workflow name must be lowercase letters, digits, - or _ "
            "(max 48 chars)."
        )
    wf = _pkg_submodule("_protocols", "workflow_engine")
    if wf is None or not callable(getattr(wf, "compose_workflow", None)):
        return "hermes-swarm: workflow engine is unavailable in this build."
    cwd = _command_cwd(ctx)
    project_root = str(cwd)
    if not session:
        return "hermes-swarm: save-workflow needs a chat session to find the run to export."
    conn, must_close, scope_id, err = _reversibility_conn(session, "")
    if conn is None:
        return f"hermes-swarm: cannot save workflow — {err}."
    try:
        bus_m = _rs._bus_mod()
        if bus_m is None:
            return "hermes-swarm: swarm bus is unavailable in this build."
        scope = dict(bus_m.scope_get(conn, scope_id) or {})
        steps = list(bus_m.step_list(conn, scope_id) or [])
    except Exception as exc:
        return f"hermes-swarm: could not read the run ({_rs._flat(str(exc), 120)})."
    finally:
        _rs._close_conn(conn, force_close=must_close)
    if not steps:
        return "hermes-swarm: this run has no recorded steps to export yet."
    id_to_name: dict[int, str] = {}
    used: set[str] = set()
    raw_steps: list[dict[str, Any]] = []
    for idx, step in enumerate(steps, start=1):
        row = dict(step or {})
        try:
            step_id = int(row.get("step_id") or row.get("id") or idx)
        except (TypeError, ValueError):
            step_id = idx
        base_name = str(row.get("name") or row.get("lane_key") or f"step-{idx}").strip() or f"step-{idx}"
        step_name = base_name[:128]
        suffix = 2
        while step_name in used:
            step_name = f"{base_name[:120]}-{suffix}"
            suffix += 1
        used.add(step_name)
        id_to_name[step_id] = step_name
        wp_raw = row.get("work_packet_json")
        wp: dict[str, Any] = {}
        if isinstance(wp_raw, Mapping):
            wp = dict(wp_raw)
        elif isinstance(wp_raw, str) and wp_raw.strip():
            try:
                parsed = json.loads(wp_raw)
                wp = parsed if isinstance(parsed, dict) else {}
            except Exception:
                wp = {}
        objective = str(
            wp.get("objective") or wp.get("brief") or wp.get("goal") or row.get("objective") or ""
        ).strip()
        entry: dict[str, Any] = {
            "name": step_name,
            "role": str(row.get("role_profile") or row.get("role") or "coder").strip() or "coder",
        }
        if objective:
            entry["objective"] = objective[:4000]
        deps = _workflow_dep_names(row.get("depends_on_json"), id_to_name, used - {step_name})
        if deps:
            entry["depends_on"] = deps
        if row.get("evidence_cmd"):
            entry["evidence_cmd"] = str(row.get("evidence_cmd")).strip()[:2000]
        if row.get("requires_verdict"):
            entry["requires_verdict"] = True
        if row.get("race_group"):
            entry["race_group"] = str(row.get("race_group")).strip()[:128]
        paths = wp.get("allowed_paths") if wp.get("allowed_paths") is not None else wp.get("paths")
        if isinstance(paths, str):
            paths = [paths]
        if isinstance(paths, (list, tuple)):
            clean_paths = [str(p).strip() for p in paths if str(p or "").strip()]
            if clean_paths:
                entry["paths"] = clean_paths
        raw_steps.append(entry)
    loop_spec: dict[str, Any] = {}
    raw_lp = scope.get("loop_spec_json")
    if isinstance(raw_lp, str) and raw_lp.strip():
        try:
            parsed_lp = json.loads(raw_lp)
            loop_spec = parsed_lp if isinstance(parsed_lp, dict) else {}
        except Exception:
            loop_spec = {}
    topo_raw = str(loop_spec.get("topology") or loop_spec.get("selected_topology") or "").strip()
    topology = "sequential"
    if topo_raw:
        normalize_topo = getattr(wf, "normalize_topology", None)
        candidate = normalize_topo(topo_raw) if callable(normalize_topo) else topo_raw
        if candidate:
            topology = str(candidate)
    goal_text = str(scope.get("vision_anchor") or scope.get("goal") or scope_id).strip()
    doc: dict[str, Any] = {
        "name": slug,
        "title": goal_text[:200] or slug,
        "summary": f"Exported from ad-hoc swarm run {scope_id}",
        "topology": topology,
        "steps": raw_steps,
    }
    try:
        validated = wf.compose_workflow(doc, name=slug, project_root=project_root)
    except Exception as exc:
        return f"hermes-swarm: could not compose workflow ({_rs._flat(str(exc), 120)})."
    if not isinstance(validated, dict):
        return "hermes-swarm: this run could not be normalized into a valid workflow."
    dest = cwd / ".swarm" / "workflows" / f"{slug}.yaml"
    if dest.exists() and not flags.get("force"):
        return (
            f"hermes-swarm: workflow {slug!r} already exists at .swarm/workflows/{slug}.yaml "
            "(pass --force to overwrite)."
        )
    common = _pkg_submodule("_spaces", "_common")
    dump = getattr(common, "yaml_dump_text", None) if common is not None else None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        text = dump(doc) if callable(dump) else json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
        dest.write_text(text, encoding="utf-8")
    except Exception as exc:
        return f"hermes-swarm: could not write workflow ({_rs._flat(str(exc), 120)})."
    check = wf.load_workflow_result(slug, project_root=project_root)
    if not isinstance(check, dict) or not check.get("ok"):
        return "hermes-swarm: workflow was written but failed to reload; check .swarm/workflows."
    return (
        f"Saved workflow · {slug}\n"
        f"  path      .swarm/workflows/{slug}.yaml\n"
        f"  topology  {check.get('topology') or topology}\n"
        f"  steps     {len(check.get('steps') or raw_steps)}\n"
        f"  next      select it via hive_scope workflow='{slug}' (hot-loaded from .swarm/workflows/)"
    )


def _learn_voice_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm learn-voice <paths...>` — distill writing samples into `.swarm/rubrics/voice.md`."""
    positional, _flags = _surface_args(rest)
    paths: list[str] = []
    for token in positional:
        for piece in re.split(r"[,\s]+", token):
            piece = piece.strip().strip("'\"")
            if piece:
                paths.append(piece)
    if not paths:
        return "Usage: /swarm learn-voice <sample-path> [more paths...]"
    mod = _pkg_submodule("_spaces", "voice_distiller")
    fn = getattr(mod, "learn_voice", None) if mod is not None else None
    if not callable(fn):
        return "hermes-swarm: voice distiller is unavailable in this build."
    cwd = _command_cwd(ctx)
    resolved: list[str] = []
    for raw in paths:
        candidate = _surface_path(cwd, raw)
        resolved.append(str(candidate) if candidate.exists() else raw)
    try:
        res = fn(resolved, project_root=str(cwd))
    except Exception as exc:
        return f"hermes-swarm: learn-voice failed ({_rs._flat(str(exc), 120)})."
    if not isinstance(res, Mapping) or not res.get("ok"):
        err = res.get("error") if isinstance(res, Mapping) else "unknown error"
        return f"hermes-swarm: could not learn voice — {_rs._flat(str(err), 160)}."
    lines = [
        f"Voice rubric learned · {res.get('rel') or res.get('path') or '.swarm/rubrics/voice.md'}",
        f"  samples   {int(res.get('sample_count') or 0)} · words {int(res.get('total_words') or 0)}",
    ]
    tone = [str(t) for t in (res.get("tone") or []) if str(t).strip()]
    if tone:
        lines.append("  tone      " + ", ".join(tone[:5]))
    rules = res.get("rules") or []
    if rules:
        lines.append(f"  rules     {len(rules)} distilled")
    file_errors = res.get("file_errors") or []
    if file_errors:
        first = file_errors[0] if isinstance(file_errors[0], Mapping) else {}
        lines.append(
            f"  skipped   {len(file_errors)} file(s), first: {first.get('path') or '?'} ({first.get('error') or 'error'})"
        )
    return "\n".join(lines)


def _split_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm split <goal|bullet lines>` — partition coupled files into workstreams."""
    raw_source = (rest or "").strip()
    raw_lines = [ln.strip() for ln in raw_source.splitlines() if ln.strip()]
    if len(raw_lines) == 1 and ";" in raw_lines[0]:
        raw_lines = [ln.strip() for ln in raw_lines[0].split(";") if ln.strip()]
    if not raw_lines:
        return (
            "Usage: /swarm split <goal|bullet lines> [--paths a,b] [--max N] "
            "[--target-size N] [--json]"
        )
    bullets: list[str] = []
    paths: list[str] = []
    max_ws: int | None = None
    target_size: int | None = None
    as_json = False
    for line in raw_lines:
        tokens = _surface_tokens(line)
        parts: list[str] = []
        idx = 0
        while idx < len(tokens):
            token = tokens[idx]
            low = token.lower()
            key = low.lstrip("-").replace("-", "_")
            if low in ("--json",):
                as_json = True
            elif low in ("--max", "--max-workstreams", "--target-size", "--paths") and idx + 1 < len(tokens):
                val = tokens[idx + 1]
                idx += 1
                if key in ("max", "max_workstreams"):
                    max_ws = _surface_int(val, 0, low=1, high=64) or None
                elif key == "target_size":
                    target_size = _surface_int(val, 0, low=1, high=500) or None
                else:
                    paths.extend(p.strip() for p in re.split(r"[,\s]+", val) if p.strip())
            elif low.startswith("--") and "=" in token:
                head, val = token.split("=", 1)
                head_low = head.lower()
                if head_low == "--paths":
                    paths.extend(p.strip() for p in re.split(r"[,\s]+", val) if p.strip())
                elif head_low in ("--max", "--max-workstreams"):
                    max_ws = _surface_int(val, 0, low=1, high=64) or None
                elif head_low == "--target-size":
                    target_size = _surface_int(val, 0, low=1, high=500) or None
                else:
                    parts.append(token)
            elif token.lower() in ("-", "*", "•") or re.fullmatch(r"\d+[.)]", token):
                pass
            else:
                parts.append(token)
            idx += 1
        bullet = " ".join(parts).strip()
        if bullet:
            bullets.append(bullet)
    if not bullets:
        return "Usage: /swarm split <goal|bullet lines> [--paths a,b] [--max N]"
    sym = _pkg_submodule("_se", "symbol_graph")
    partition = getattr(sym, "partition_workstreams", None) if sym is not None else None
    if not callable(partition):
        return "hermes-swarm: symbol partitioner is unavailable in this build."
    cwd = _command_cwd(ctx)
    if max_ws is None and len(bullets) > 1:
        max_ws = len(bullets)
    started = time.monotonic()
    try:
        res = partition(
            str(cwd),
            paths=paths or None,
            max_workstreams=max_ws,
            target_size=target_size,
        )
    except Exception as exc:
        return f"hermes-swarm: split failed ({_rs._flat(str(exc), 120)})."
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if not isinstance(res, Mapping):
        return "hermes-swarm: split failed (unexpected response)."
    ws_rows = [w for w in (res.get("workstreams") or []) if isinstance(w, Mapping)]
    if as_json:
        return json.dumps(
            {"ok": True, "bullets": bullets, "workstreams": ws_rows, "count": len(ws_rows), "elapsed_ms": elapsed_ms},
            ensure_ascii=False,
        )
    lines = [
        f"Workstream split · {len(ws_rows)} workstream(s) · {len(res.get('files') or [])} file(s) · {elapsed_ms}ms"
    ]
    for idx, bullet in enumerate(bullets):
        lines.append(f"  {idx + 1}. {_rs._flat(bullet, 110)}")
        if idx < len(ws_rows):
            ws = ws_rows[idx]
            files = [str(f) for f in (ws.get("files") or [])]
            shown = ", ".join(files[:5]) + (f" (+{len(files) - 5} more)" if len(files) > 5 else "")
            lines.append(f"     {ws.get('id') or ws.get('name') or f'ws-{idx + 1}'}: {shown or 'no files'}")
        else:
            lines.append("     no workstream cluster matched this bullet")
    for extra in ws_rows[len(bullets):]:
        files = [str(f) for f in (extra.get("files") or [])]
        shown = ", ".join(files[:5]) + (f" (+{len(files) - 5} more)" if len(files) > 5 else "")
        lines.append(f"  + {extra.get('id') or extra.get('name')}: {len(files)} file(s) · {shown}")
    lines.append("  next      launch each bullet with `/swarm <bullet>` or narrow with --paths")
    return "\n".join(lines)


def _pr_github_api_call(method: str, path: str) -> Any:
    """Minimal ``gh api`` transport for the PR autopilot fetcher (never used without gh)."""
    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 20,
        "check": False,
    }
    if os.name == "nt":
        run_kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)
    proc = subprocess.run(["gh", "api", str(path), "--method", str(method or "GET")], **run_kwargs)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip()[:200] or f"gh exited {proc.returncode}")
    out = proc.stdout.strip()
    return json.loads(out) if out else {}


def _watch_pr_fetcher() -> Any:
    """Build the GitHub fetcher for `/swarm watch-pr` (``None`` when ``gh`` is absent)."""
    if shutil.which("gh") is None:
        return None
    ap = _pkg_submodule("_se", "pr_autopilot")
    client_cls = getattr(ap, "GitHubWatchClient", None) if ap is not None else None
    if not callable(client_cls):
        return None
    return client_cls(_pr_github_api_call)


def _git_origin_slug(cwd: Path) -> str:
    try:
        git_env = dict(os.environ)
        for _k in (
            "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX",
        ):
            git_env.pop(_k, None)
        run_kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 5,
            "check": False,
            "env": git_env,
        }
        if os.name == "nt":
            run_kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)
        proc = subprocess.run(["git", "-C", str(cwd), "remote", "get-url", "origin"], **run_kwargs)
    except Exception:
        return ""
    if proc.returncode != 0:
        return ""
    url = proc.stdout.strip()
    match = re.search(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?$", url)
    if not match:
        return ""
    return f"{match.group(1)}/{match.group(2)}"


def _watch_pr_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm watch-pr <pr_ref> [--repo owner/repo] [--approved] [--auto-merge]`."""
    positional, flags = _surface_args(
        rest,
        value_flags=("--repo", "--merge-method"),
        bool_flags=("--json", "--auto-merge", "--approved"),
    )
    pr_ref = str(positional[0] if positional else "").strip()
    if not pr_ref:
        return (
            "Usage: /swarm watch-pr <pr_num|#num|owner/repo#num|url> "
            "[--repo owner/repo] [--approved] [--auto-merge] [--merge-method squash]"
        )
    ap = _pkg_submodule("_se", "pr_autopilot")
    if ap is None or not callable(getattr(ap, "watch_pr", None)):
        return "hermes-swarm: PR autopilot is unavailable in this build."
    parsed = ap.parse_pr_ref(pr_ref)
    if not parsed:
        return f"hermes-swarm: invalid PR reference {_rs._flat(pr_ref, 60)!r}."
    cwd = _command_cwd(ctx)
    repo_slug = str(flags.get("repo") or "").strip()
    if not repo_slug and not (parsed.get("owner") and parsed.get("repo")):
        repo_slug = _git_origin_slug(cwd)
    fetcher = _watch_pr_fetcher()
    if fetcher is None:
        return (
            "hermes-swarm: /swarm watch-pr needs the GitHub CLI (`gh`) on PATH "
            "(or an injected fetcher in tests)."
        )
    try:
        res = ap.watch_pr(
            fetcher,
            pr_ref,
            repo=repo_slug,
            auto_merge=bool(flags.get("auto_merge")),
            approved=bool(flags.get("approved")),
            merge_method=str(flags.get("merge_method") or "squash"),
        )
    except Exception as exc:
        return f"hermes-swarm: watch-pr failed ({_rs._flat(str(exc), 120)})."
    if not isinstance(res, Mapping) or not res.get("ok"):
        err = res.get("error") if isinstance(res, Mapping) else "unknown error"
        return f"hermes-swarm: watch-pr failed — {_rs._flat(str(err), 160)}."
    if flags.get("json"):
        return json.dumps(res, ensure_ascii=False)
    report = str(res.get("report") or "").strip()
    if report:
        return report
    pr = res.get("pr") if isinstance(res.get("pr"), Mapping) else {}
    actions = res.get("actions") or []
    lines = [f"PR #{pr.get('number')}: {pr.get('url') or ''}".strip()]
    for action in actions[:8]:
        if isinstance(action, Mapping):
            lines.append(f"  - {action.get('kind')}: {action.get('title') or action.get('objective') or ''}")
    if not actions:
        lines.append("  no actions needed")
    return "\n".join(lines)


def _onboard_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm onboard [--max-chars N] [--json]` — compiled wiki catch-up brief."""
    _pos, flags = _surface_args(rest, value_flags=("--max-chars",), bool_flags=("--json",))
    wiki = _pkg_submodule("_spaces", "wiki")
    fn = getattr(wiki, "build_onboard_brief", None) if wiki is not None else None
    if not callable(fn):
        return "hermes-swarm: wiki onboard brief is unavailable in this build."
    cwd = _command_cwd(ctx)
    space_rec = _resolve_space_for_command(ctx, session, create=False)
    max_chars = _surface_int(flags.get("max_chars"), 6000, low=200, high=20000)
    brief_kwargs: dict[str, Any] = {"max_chars": max_chars}
    if space_rec.get("swarm_dir"):
        brief_kwargs["swarm_dir"] = str(space_rec["swarm_dir"])
        if str(space_rec.get("kind") or "project") == "project":
            brief_kwargs["project_root"] = str(space_rec.get("space_path") or cwd)
    else:
        brief_kwargs["project_root"] = str(cwd)
    try:
        res = fn(**brief_kwargs)
    except Exception as exc:
        return f"hermes-swarm: onboard brief failed ({_rs._flat(str(exc), 120)})."
    if not isinstance(res, Mapping) or not res.get("ok"):
        err = res.get("error") if isinstance(res, Mapping) else "unknown error"
        return f"hermes-swarm: onboard brief failed — {_rs._flat(str(err), 160)}."
    if flags.get("json"):
        return json.dumps(res, ensure_ascii=False)
    brief = str(res.get("brief") or "").rstrip()
    return brief or "hermes-swarm: onboard brief is empty (run /swarm init first)."


def _import_memory_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm import-memory <source> [--trust tier] [--ttl-days N] [--signoff]`."""
    positional, flags = _surface_args(
        rest,
        value_flags=("--trust", "--ttl-days"),
        bool_flags=("--json", "--signoff", "--human-diff-signoff"),
    )
    source = " ".join(positional).strip().strip("'\"")
    if not source:
        return "Usage: /swarm import-memory <file|dir|source> [--trust tier] [--ttl-days N]"
    wiki = _pkg_submodule("_spaces", "wiki")
    fn = getattr(wiki, "import_memory", None) if wiki is not None else None
    if not callable(fn):
        return "hermes-swarm: wiki memory import is unavailable in this build."
    cwd = _command_cwd(ctx)
    space_rec = _resolve_space_for_command(ctx, session, create=False)
    ttl_raw = flags.get("ttl_days")
    ttl_days: float | None = None
    if ttl_raw not in (None, ""):
        try:
            ttl_days = float(str(ttl_raw))
        except (TypeError, ValueError):
            ttl_days = None
    candidate = _surface_path(cwd, source)
    source_arg: Any = str(candidate) if candidate.exists() else source
    imp_kwargs: dict[str, Any] = {
        "ttl_days": ttl_days,
        "trust_origin": str(flags.get("trust") or ""),
        "human_diff_signoff": bool(flags.get("signoff") or flags.get("human_diff_signoff")),
    }
    if space_rec.get("swarm_dir"):
        imp_kwargs["swarm_dir"] = str(space_rec["swarm_dir"])
        if str(space_rec.get("kind") or "project") == "project":
            imp_kwargs["project_root"] = str(space_rec.get("space_path") or cwd)
    else:
        imp_kwargs["project_root"] = str(cwd)
    try:
        res = fn(source_arg, **imp_kwargs)
    except Exception as exc:
        return f"hermes-swarm: import-memory failed ({_rs._flat(str(exc), 120)})."
    if not isinstance(res, Mapping) or not res.get("ok"):
        err = res.get("error") if isinstance(res, Mapping) else "unknown error"
        return f"hermes-swarm: import-memory failed — {_rs._flat(str(err), 160)}."
    if flags.get("json"):
        return json.dumps(res, ensure_ascii=False)
    imported = int(res.get("imported") or 0)
    lines = [
        f"Imported memory · {_rs._flat(str(res.get('source') or source), 80)} · {imported} line(s)"
        + (f" · trust {res.get('trust_origin')}" if res.get("trust_origin") else "")
    ]
    counts = res.get("counts") if isinstance(res.get("counts"), Mapping) else {}
    if counts:
        lines.append("  routes    " + " · ".join(f"{k}={v}" for k, v in counts.items()))
    blocked = res.get("blocked") or []
    if blocked:
        lines.append(f"  blocked   {len(blocked)} line(s) quarantined by trust policy")
    contradictions = res.get("contradictions") or []
    if contradictions:
        first = contradictions[0] if isinstance(contradictions[0], Mapping) else {}
        title = first.get("title") or first.get("new") or first.get("existing") or ""
        lines.append(
            f"  alert     {len(contradictions)} contradiction(s)"
            + (f" · {_rs._flat(str(title), 80)}" if title else "")
        )
    skipped = res.get("skipped_count")
    if skipped is not None:
        lines.append(f"  skipped   {int(skipped)} already-present line(s)")
    if not imported:
        lines.append("  nothing new (idempotent re-import)")
    return "\n".join(lines)


def _hygiene_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm hygiene [--fix|--apply] [--json]` — hygiene doctor with reversible backup."""
    _pos, flags = _surface_args(rest, value_flags=("--scope-id",), bool_flags=("--fix", "--apply", "--json"))
    doctor = _pkg_submodule("_hygiene", "health_doctor")
    run_fn = getattr(doctor, "run_hygiene", None) if doctor is not None else None
    if not callable(run_fn):
        return "hermes-swarm: hygiene doctor is unavailable in this build."
    apply = bool(flags.get("fix") or flags.get("apply"))
    cwd = _command_cwd(ctx)
    try:
        report = run_fn(
            str(cwd),
            apply=apply,
            scope_id=str(flags.get("scope_id") or "hygiene"),
        )
    except Exception as exc:
        return f"hermes-swarm: hygiene failed ({_rs._flat(str(exc), 120)})."
    if not isinstance(report, Mapping):
        return "hermes-swarm: hygiene failed (unexpected response)."
    if flags.get("json"):
        return json.dumps(report, ensure_ascii=False, default=str)
    fmt = getattr(doctor, "format_report", None)
    lines = [fmt(report) if callable(fmt) else f"Hygiene: {report.get('grade')} ({report.get('score')})"]
    findings = [f for f in (report.get("findings") or []) if isinstance(f, Mapping)]
    for finding in findings[:6]:
        detail = finding.get("message") or finding.get("detail") or finding.get("target") or ""
        lines.append(
            f"  - {finding.get('code') or 'finding'} · {_rs._flat(str(finding.get('path') or ''), 70)}"
            + (f": {_rs._flat(str(detail), 80)}" if detail else "")
        )
    if len(findings) > 6:
        lines.append(f"  … {len(findings) - 6} more finding(s)")
    if apply:
        fixes = [f for f in (report.get("fixes") or []) if isinstance(f, Mapping)]
        if fixes:
            lines.append(f"  fixes     {len(fixes)} applied")
    elif findings:
        lines.append("  next      /swarm hygiene --fix (backs up timestamped, then fixes reversibly)")
    return "\n".join(lines)


def _evolution_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm evolution [--promote ID|--revert ID] [--list]` — RSI canary ledger surface."""
    _pos, flags = _surface_args(
        rest,
        value_flags=("--promote", "--revert", "--limit", "--status", "--steward"),
        bool_flags=("--json",),
    )
    warden = _pkg_submodule("_stewards", "warden")
    ledger = _pkg_submodule("_stewards", "canary_ledger")
    if ledger is None or not callable(getattr(ledger, "list_mutations", None)):
        return "hermes-swarm: steward canary ledger is unavailable in this build."
    try:
        mode = str(warden.resolve_rsi_mode(None)) if warden is not None else "unknown"
        share = float(warden.resolve_rsi_max_budget_share(None)) if warden is not None else 0.0
    except Exception:
        mode, share = "unknown", 0.0
    conn: Any = None
    must_close = False
    if session:
        try:
            conn, must_close = _rs._open_unpooled(session)
        except Exception:
            conn, must_close = None, False
    try:
        action_res: Mapping[str, Any] | None = None
        for key, fn_name in (("promote", "promote"), ("revert", "auto_revert")):
            raw_id = flags.get(key)
            if raw_id in (None, ""):
                continue
            try:
                mutation_id = int(str(raw_id).strip().lstrip("#"))
            except (TypeError, ValueError):
                return f"hermes-swarm: invalid mutation id {raw_id!r}."
            fn = getattr(ledger, fn_name, None)
            if not callable(fn):
                return f"hermes-swarm: ledger {fn_name} is unavailable in this build."
            if key == "promote":
                action_res = fn(conn, mutation_id, reason="cli_promote")
            else:
                action_res = fn(conn, mutation_id, reason="cli_revert")
            if not isinstance(action_res, Mapping) or not action_res.get("ok"):
                err = action_res.get("error") if isinstance(action_res, Mapping) else "failed"
                return f"hermes-swarm: could not {key} mutation #{mutation_id} — {err}."
            if flags.get("json"):
                return json.dumps(action_res, ensure_ascii=False, default=str)
            changed = bool(action_res.get("changed"))
            status = str(action_res.get("status") or ("promoted" if key == "promote" else "auto_reverted"))
            return (
                f"Evolution · mutation #{mutation_id} {status}"
                + ("" if changed else " (already decided; nothing changed)")
            )
        limit = _surface_int(flags.get("limit"), 20, low=1, high=100)
        mutations = ledger.list_mutations(
            conn,
            status=flags.get("status") or None,
            steward=flags.get("steward") or None,
            limit=limit,
        )
        rows = [m for m in (mutations or []) if isinstance(m, Mapping)]
        if flags.get("json"):
            return json.dumps(
                {"ok": True, "mode": mode, "budget_share": share, "mutations": rows},
                ensure_ascii=False,
                default=str,
            )
        counts: dict[str, int] = {}
        for row in rows:
            status = str(row.get("status") or "unknown")
            counts[status] = counts.get(status, 0) + 1
        share_pct = f"{share * 100:.1f}%".rstrip("0").rstrip(".")
        lines = [
            f"Evolution · RSI mode {mode} · budget share {share_pct}",
            f"  mutations {len(rows)}"
            + (" (" + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) + ")" if counts else ""),
        ]
        for row in rows[:8]:
            lines.append(
                f"  #{row.get('id')} {row.get('status')} @{str(row.get('steward') or '?').lstrip('@')}"
                f" -> {_rs._flat(str(row.get('target_path') or ''), 70)}"
                + (f" ({_rs._flat(str(row.get('reason') or ''), 50)})" if row.get("reason") else "")
            )
        if len(rows) > 8:
            lines.append(f"  … {len(rows) - 8} more mutation(s)")
        if not rows:
            lines.append("  no steward mutations recorded yet; promote with /swarm evolution --promote <id>")
        return "\n".join(lines)
    except Exception as exc:
        return f"hermes-swarm: evolution failed ({_rs._flat(str(exc), 120)})."
    finally:
        if conn is not None and must_close:
            try:
                _rs._close_conn(conn, force_close=True)
            except Exception:
                pass


def _crystallize_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm crystallize <name> [--from dir] [--out dir] [--dry-run]` — L3 skill export."""
    tokens = _surface_tokens(rest)
    value_flags = {
        "--out": "out", "--from": "from", "--body-file": "body_file",
        "--description": "description", "--example": "example",
        "--example-lang": "example_lang", "--input-shape": "input_shape",
        "--output-shape": "output_shape", "--anti-pattern": "anti_pattern",
        "--steps": "steps",
    }
    bool_flags = {"--force-promote": "force_promote", "--dry-run": "dry_run", "--json": "json"}
    flags: dict[str, Any] = {}
    anti: list[str] = []
    steps: list[str] = []
    positional: list[str] = []
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        low = token.lower()
        if low in bool_flags:
            flags[bool_flags[low]] = True
        elif low in value_flags and idx + 1 < len(tokens):
            val = tokens[idx + 1]
            idx += 1
            key = value_flags[low]
            if key == "anti_pattern":
                if val.strip():
                    anti.append(val.strip())
            elif key == "steps":
                steps.extend(s.strip() for s in re.split(r";|\|", val) if s.strip())
            else:
                flags[key] = val
        elif low.startswith("--") and "=" in token:
            head, val = token.split("=", 1)
            head_low = head.lower()
            if head_low in bool_flags:
                flags[bool_flags[head_low]] = val.strip().lower() not in ("0", "false", "no", "off")
            elif head_low in value_flags:
                key = value_flags[head_low]
                if key == "anti_pattern":
                    if val.strip():
                        anti.append(val.strip())
                elif key == "steps":
                    steps.extend(s.strip() for s in re.split(r";|\|", val) if s.strip())
                else:
                    flags[key] = val
            else:
                positional.append(token)
        else:
            positional.append(token)
        idx += 1
    mod = _pkg_submodule("_spaces", "crystallizer")
    if mod is None or not callable(getattr(mod, "crystallize", None)):
        return "hermes-swarm: skill crystallizer is unavailable in this build."
    cwd = _command_cwd(ctx)
    if flags.get("out"):
        out_root = _surface_path(cwd, str(flags["out"]))
    else:
        space_rec = _resolve_space_for_command(ctx, session, create=False)
        if space_rec.get("swarm_dir"):
            out_root = Path(str(space_rec["swarm_dir"])) / "skills"
        else:
            out_root = _resolve_state_root() / "skills"
    from_dir = flags.get("from")
    name = " ".join(positional).strip() or (Path(str(from_dir)).name if from_dir else "")
    if not name and not from_dir:
        return (
            "Usage: /swarm crystallize <name> [--from skill-dir] [--out dir] [--dry-run] "
            "[--description ... --example ... --anti-pattern ...]"
        )
    dry_run = bool(flags.get("dry_run"))
    force_promote = bool(flags.get("force_promote"))
    try:
        if from_dir:
            src = _surface_path(cwd, from_dir)
            res = mod.export_skill_dir(
                src, str(out_root), force_promote=force_promote, dry_run=dry_run
            )
        else:
            body = ""
            body_file = flags.get("body_file")
            if body_file:
                path = _surface_path(cwd, body_file)
                if not path.is_file():
                    return f"hermes-swarm: body file not found: {body_file}"
                body = path.read_text(encoding="utf-8")
            res = mod.crystallize(
                name,
                description=str(flags.get("description") or ""),
                out_root=str(out_root),
                body=body,
                example=str(flags.get("example") or ""),
                example_lang=str(flags.get("example_lang") or "bash"),
                input_shape=str(flags.get("input_shape") or ""),
                output_shape=str(flags.get("output_shape") or ""),
                anti_patterns=anti,
                steps=steps,
                force_promote=force_promote,
                dry_run=dry_run,
            )
    except Exception as exc:
        return f"hermes-swarm: crystallize failed ({_rs._flat(str(exc), 120)})."
    if not isinstance(res, Mapping):
        return "hermes-swarm: crystallize failed (unexpected response)."
    if flags.get("json"):
        return json.dumps(res, ensure_ascii=False, default=str)
    if not res.get("ok"):
        err = str(res.get("error") or "crystallize failed")
        lint = res.get("lint") if isinstance(res.get("lint"), Mapping) else {}
        codes = list(lint.get("error_codes") or [])
        extra = f" · {', '.join(str(c) for c in codes[:5])}" if codes else ""
        return f"hermes-swarm: could not crystallize — {_rs._flat(err, 160)}{extra}."
    files = [str(f) for f in (res.get("files") or [])]
    if res.get("dry_run"):
        return (
            f"Crystallize dry-run · {res.get('name')} · L3 lint ok · "
            f"would_promote={bool(res.get('would_promote'))} · nothing written"
        )
    lines = [
        f"Crystallized skill · {res.get('name')}",
        f"  path      {res.get('path') or out_root}",
        f"  files     {len(files)}" + (f" · {', '.join(files[:6])}" if files else ""),
        f"  status    {'promoted' if res.get('promoted') else 'review candidate (needs paired evidence or --force-promote)'}",
    ]
    return "\n".join(lines)


def _eval_runner() -> Any:
    """Optional injected runner for `/swarm eval` (test seam; default uses evidence_cmd)."""
    return None


def _eval_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm eval --compare-skill <skill> | --compare-modes m1,m2 --evidence-cmd <cmd>`."""
    _pos, flags = _surface_args(
        rest,
        value_flags=(
            "--compare-skill", "--compare-modes", "--evidence-cmd", "--runs", "--cwd",
            "--skill-path", "--base-sha", "--model", "--baseline-mode", "--receipts-dir", "--limit",
        ),
        bool_flags=("--list", "--json"),
    )
    mod = _pkg_submodule("_oracles", "paired_eval")
    if mod is None or not callable(getattr(mod, "compare_skill", None)):
        return "hermes-swarm: paired eval is unavailable in this build."
    cwd = _command_cwd(ctx)
    if flags.get("receipts_dir"):
        receipts_dir = _surface_path(cwd, str(flags["receipts_dir"]))
    else:
        receipts_dir = _resolve_state_root() / "eval-receipts"
    if flags.get("list"):
        limit = _surface_int(flags.get("limit"), 10, low=1, high=100)
        receipts = mod.list_receipts(str(receipts_dir), limit=limit)
        if flags.get("json"):
            return json.dumps({"ok": True, "receipts": receipts}, ensure_ascii=False, default=str)
        if not receipts:
            return f"Eval receipts · none in {receipts_dir}"
        fmt = getattr(mod, "format_receipt", None)
        chunks = [
            fmt(r) if callable(fmt) else json.dumps(r, ensure_ascii=False, default=str)
            for r in receipts
        ]
        return f"Eval receipts · {len(receipts)} in {receipts_dir}\n" + "\n\n".join(chunks)
    skill = str(flags.get("compare_skill") or "").strip()
    modes_raw = str(flags.get("compare_modes") or "").strip()
    if not skill and not modes_raw:
        return (
            "Usage: /swarm eval --compare-skill <skill> --evidence-cmd <cmd> [--runs N]\n"
            "       /swarm eval --compare-modes solo,parallel [--baseline-mode solo] --evidence-cmd <cmd>\n"
            "       /swarm eval --list"
        )
    runner = _eval_runner()
    evidence_cmd = str(flags.get("evidence_cmd") or "").strip()
    if not callable(runner) and not evidence_cmd:
        return "hermes-swarm: /swarm eval needs `--evidence-cmd <cmd>` (deterministic paired command)."
    eval_cwd = _surface_path(cwd, flags.get("cwd") or ".") if flags.get("cwd") else cwd
    common: dict[str, Any] = {
        "evidence_cmd": evidence_cmd,
        "cwd": str(eval_cwd),
        "runs": _surface_int(flags.get("runs"), 1, low=1, high=20),
        "runner": runner,
        "base_sha": str(flags.get("base_sha") or ""),
        "model": str(flags.get("model") or ""),
        "receipts_dir": str(receipts_dir),
    }
    try:
        if skill:
            res = mod.compare_skill(
                skill,
                skill_path=str(flags.get("skill_path") or ""),
                **common,
            )
        else:
            modes = [m.strip() for m in modes_raw.split(",") if m.strip()]
            res = mod.compare_modes(
                modes,
                baseline_mode=str(flags.get("baseline_mode") or ""),
                **common,
            )
    except Exception as exc:
        return f"hermes-swarm: eval failed ({_rs._flat(str(exc), 120)})."
    if not isinstance(res, Mapping) or not res.get("ok"):
        err = res.get("error") if isinstance(res, Mapping) else "unknown error"
        return f"hermes-swarm: eval failed — {_rs._flat(str(err), 160)}."
    if flags.get("json"):
        return json.dumps(res, ensure_ascii=False, default=str)
    fmt = getattr(mod, "format_receipt", None)
    text = fmt(res) if callable(fmt) else json.dumps(res, ensure_ascii=False, default=str)
    receipt_path = str(res.get("receipt_path") or "").strip()
    if receipt_path:
        text += f"\n  saved {receipt_path}"
    return text


def _doctor_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm doctor [--refresh] [--json]` — host-internals compatibility & abandoned-thread check."""
    _pos, flags = _surface_args(rest, bool_flags=("--refresh", "--json"))
    force = bool(flags.get("refresh"))
    bridge = _pkg_submodule("_runner", "hermes_bridge")
    cancel_mod = _pkg_submodule("_runner", "cancel_steer")
    internals: dict[str, Any] = {"ok": False, "compat": "unavailable", "missing": [], "optional_missing": []}
    if bridge is not None and callable(getattr(bridge, "verify_host_internals", None)):
        try:
            raw_hi = bridge.verify_host_internals(force=force)
            if isinstance(raw_hi, Mapping):
                internals = dict(raw_hi)
        except Exception as exc:
            internals = {"ok": False, "compat": "error", "error": str(exc)[:160], "missing": [], "optional_missing": []}
    abandoned: dict[str, Any] = {}
    if cancel_mod is not None and callable(getattr(cancel_mod, "abandoned_threads", None)):
        with contextlib.suppress(Exception):
            raw_ab = cancel_mod.abandoned_threads()
            if isinstance(raw_ab, Mapping):
                abandoned = dict(raw_ab)
    payload = {
        "ok": bool(internals.get("ok")) and not abandoned,
        "host_internals": internals,
        "abandoned_threads": abandoned,
        "abandoned_count": len(abandoned),
    }
    if flags.get("json"):
        return json.dumps(payload, ensure_ascii=False, default=str)
    lines = [
        f"Swarm doctor · host_internals={internals.get('compat') or ('ok' if internals.get('ok') else 'drift')}"
        f" · abandoned_threads={len(abandoned)}"
    ]
    missing = list(internals.get("missing") or [])
    if missing:
        lines.append("  missing     " + ", ".join(str(m) for m in missing[:8]))
    opt_missing = list(internals.get("optional_missing") or [])
    if opt_missing:
        lines.append("  optional    " + ", ".join(str(m) for m in opt_missing[:8]))
    if internals.get("error"):
        lines.append(f"  error       {_rs._flat(str(internals['error']), 120)}")
    if abandoned:
        for key in list(abandoned.keys())[:6]:
            lines.append(f"  abandoned   {key}")
        if len(abandoned) > 6:
            lines.append(f"  … {len(abandoned) - 6} more abandoned thread(s)")
    return "\n".join(lines)


_SURFACE_RENDERERS: dict[str, Any] = {
    "save-workflow": _save_workflow_text,
    "learn-voice": _learn_voice_text,
    "split": _split_text,
    "watch-pr": _watch_pr_text,
    "onboard": _onboard_text,
    "import-memory": _import_memory_text,
    "hygiene": _hygiene_text,
    "evolution": _evolution_text,
    "eval": _eval_text,
    "crystallize": _crystallize_text,
    "doctor": _doctor_text,
}


def _surface_dispatch(ctx: Any, session: str, raw: str) -> str | None:
    """Dispatch deferred surface verbs (28.10–28.17, 28.20); ``None`` when *raw* is a goal."""
    words = (raw or "").split()
    if not words:
        return None
    head = words[0].lower().replace("_", "-")
    if head not in _SURFACE_VERBS:
        return None
    rest = (raw or "").strip()[len(words[0]):].strip()
    if head in _SURFACE_BARE_VERBS and rest and not rest.startswith("-"):
        return None
    render = _SURFACE_RENDERERS.get(head)
    if not callable(render):
        return None
    try:
        return render(ctx, session, rest)
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        _rs.logger.warning("hermes-swarm /swarm %s failed: %s", head, exc)
        return f"hermes-swarm: /swarm {head} could not run ({_rs._flat(str(exc), 120)})."


def _telemetry_rest(raw: str) -> str | None:
    """Arguments after ``/swarm telemetry [scope_id]``, else ``None`` when *raw* is a goal."""
    words = (raw or "").split()
    if not words or words[0].lower() != "telemetry":
        return None
    rest = " ".join(words[1:]).strip()
    if not rest:
        return ""
    if rest.startswith(("#", "-")):
        return rest
    if len(words) > 2:
        return None
    first = words[1]
    if _SWARM_ID_ARG_RE.match(first) or re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{1,63}$", first):
        return rest
    return None


def _finops_report_lines(report: Mapping[str, Any]) -> list[str]:
    """Human-readable per-seat FinOps lines for ``/swarm telemetry``."""
    sid = str(report.get("scope_id") or "")
    totals = report.get("totals") if isinstance(report.get("totals"), Mapping) else {}
    lines = [f"hermes-swarm · FinOps forensics · scope {sid or '(current)'}"]
    if not report.get("found"):
        lines.append("  no telemetry recorded for this scope yet.")
        return lines
    lines.append(
        "  tokens    "
        f"in {int(totals.get('tokens_in') or 0)} · out {int(totals.get('tokens_out') or 0)} · "
        f"cache R {int(totals.get('cache_read') or 0)} · cache W {int(totals.get('cache_write') or 0)} · "
        f"reasoning {int(totals.get('reasoning_tokens') or 0)} · total {int(totals.get('total_tokens') or 0)}"
    )
    lines.append(
        "  tools     "
        f"domain {int(totals.get('domain_tool_calls') or 0)} · protocol {int(totals.get('protocol_tool_calls') or 0)}"
        f" · protocol rejections {int(totals.get('protocol_rejections_count') or 0)}"
    )
    protocol_tools = report.get("protocol_tools") if isinstance(report.get("protocol_tools"), Mapping) else {}
    if protocol_tools:
        items = sorted(protocol_tools.items(), key=lambda kv: (-int(kv[1] or 0), str(kv[0])))
        lines.append("  protocol  " + " · ".join(f"{name} {int(cnt or 0)}" for name, cnt in items[:10]))
    lines.append(
        "  time      "
        f"active {float(totals.get('wall_active_s') or 0.0):.2f}s · "
        f"resumption idle {float(totals.get('resumption_idle_gap_s') or 0.0):.2f}s"
    )
    total_tok = max(1, int(totals.get("total_tokens") or 0))
    ratio = float(totals.get("orchestration_overhead_ratio") or 0.0)
    lines.append(
        "  overhead  "
        f"{ratio * 100.0:.1f}% ({int(totals.get('orchestrator_seat_tokens') or 0)} orchestrator + "
        f"{int(totals.get('protocol_turn_tokens') or 0)} protocol-turn of {total_tok} tokens)"
    )
    lines.append(
        "  cost      "
        f"reported ${float(totals.get('reported_cost_usd') or 0.0):.4f} · "
        f"api-equiv estimate ${float(totals.get('estimated_api_equiv_usd') or 0.0):.4f}"
    )
    seats = report.get("seats") if isinstance(report.get("seats"), list) else []
    if seats:
        lines.append("  seats")
        for seat in seats[:12]:
            if not isinstance(seat, Mapping):
                continue
            label = str(seat.get("role") or seat.get("role_profile") or "seat")[:28]
            profile = str(seat.get("role_profile") or "")
            suffix = f" [{profile}]" if profile and profile != label else ""
            lines.append(
                f"    @{label}{suffix} · tok {int(seat.get('total_tokens') or 0)} · "
                f"domain {int(seat.get('domain_tool_calls') or 0)} · protocol {int(seat.get('protocol_tool_calls') or 0)}"
                f" · idle {float(seat.get('resumption_idle_gap_s') or 0.0):.2f}s"
            )
    return lines


def _telemetry_text(ctx: Any, session: str, rest: str) -> str:
    """``/swarm telemetry [scope_id] [--json]`` — per-seat FinOps forensics for this scope."""
    words = (rest or "").split()
    json_mode = any(w.lower() in ("--json", "-j") for w in words)
    ref = " ".join(w for w in words if w.lower() not in ("--json", "-j")).strip().lstrip("#")
    conn = None
    must_close = False
    try:
        conn, must_close, scope_id, err = _reversibility_conn(session, ref)
    except Exception as exc:  # noqa: BLE001
        return f"hermes-swarm: telemetry unavailable ({_rs._flat(str(exc), 120)})."
    if conn is None:
        return f"hermes-swarm: telemetry unavailable ({_rs._flat(str(err or 'no swarm scope found'), 120)})."
    try:
        bus_m = _rs._bus_mod()
        report_fn = getattr(bus_m, "finops_scope_report", None) if bus_m is not None else None
        report: Mapping[str, Any] = {}
        if callable(report_fn):
            raw_rep = report_fn(conn, scope_id)
            if isinstance(raw_rep, Mapping):
                report = raw_rep
        if json_mode:
            return json.dumps(report, ensure_ascii=False, default=str)
        return "\n".join(_finops_report_lines(report))
    except Exception as exc:  # noqa: BLE001
        return f"hermes-swarm: telemetry failed ({_rs._flat(str(exc), 120)})."
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _qol_dispatch(ctx: Any, session: str, raw: str) -> str | None:
    """Dispatch the Wave 28.6B/28.7 QoL verbs; ``None`` when *raw* is not one of them."""
    words = (raw or "").split()
    if not words:
        return None
    head = words[0].lower()
    if head in ("help", "?"):
        if len(words) == 1:
            return _help_text("")
        if len(words) == 2:
            return _help_text(words[1].strip())
        return None
    if head == "wrap":
        rest_words = words[1:]
        if not rest_words or all(w.lower() in ("--dry", "--dry-run", "dry") or w.startswith("-") for w in rest_words):
            return _wrap_text(ctx, session, " ".join(rest_words).strip())
        return None
    if head == "suggest":
        rest_words = words[1:]
        if not rest_words or all(w.startswith("-") for w in rest_words):
            return _suggest_text(ctx, session)
        return None
    if head in ("dry-run", "dryrun"):
        return _dry_run_text(ctx, session, " ".join(words[1:]).strip())
    if head == "telemetry":
        trest = _telemetry_rest(raw)
        if trest is not None:
            return _telemetry_text(ctx, session, trest)
        return None
    if head == "why":
        rest = " ".join(words[1:]).strip()
        if not rest or rest.startswith("#") or _SWARM_ID_ARG_RE.match(rest.split()[0]) or rest.isdigit():
            return _why_text(ctx, session, rest.lstrip("#") if rest.startswith("#") else rest)
        return None
    if head == "say":
        target = words[1] if len(words) > 1 else ""
        if target.lower() in ("all", "here") or target.startswith("@"):
            return _say_text(ctx, session, target, " ".join(words[2:]).strip())
        return None
    return _surface_dispatch(ctx, session, raw)


def _make_swarm_handler(ctx: Any, *, legacy: bool = True):
    """`/swarm-status` — the long spelling of `/swarm status` (also accepts a swarm id)."""
    alias = "swarm-status" if legacy else ""

    def _dispatch(session: str, ref: str) -> str:
        low = ref.lower()
        if low in {"help", "?"}:
            return _help_text("")
        qol = _qol_dispatch(ctx, session, ref)
        if qol is not None:
            return qol
        direct = _spaces_direct_rest(ref)
        if direct is not None:
            dv, drest = direct
            if dv == "space":
                return _space_text(ctx, session, drest)
            if dv == "init":
                return _init_text(ctx, session, drest)
            if dv == "pack":
                return _pack_text(ctx, session, drest)
        hist = _history_rest(ref)
        if hist is not None:
            return _history_text(ctx, session, hist)
        rev = _reversibility_rest(ref)
        if rev is not None:
            render = _REVERSIBILITY_RENDERERS.get(rev[0])
            return render(ctx, session, rev[1]) if callable(render) else _swarm_usage(alias)
        chore = _chore_rest(ref)
        if chore is not None:
            return _chore_text(ctx, session, chore[1])
        ux = _ux_rest(ref)
        if ux is not None:
            return _run_ux_verb(ctx, ux[0], session, ux[1])
        verb, verbose = _split_verb(ref)
        if verb:
            return _run_verb(ctx, verb, session, verbose=verbose, show_ref=True, via=low)
        if ref and not _rs._SWARM_REF_RE.match(ref):
            return _swarm_usage(alias)
        return _status_text(ctx, session, ref=ref, show_ref=True)

    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        ref = (raw_args or "").strip()
        session = (session_id or "").strip() or _rs._session_env_session()
        repair = _repair_command_head(ref)
        if repair is not None:
            fixed, orig_head, fixed_head = repair
            return f"hermes-swarm: auto-corrected `{orig_head}` to `{fixed_head}`\n{_dispatch(session, fixed)}"
        return _dispatch(session, ref)

    handler.busy_policy = QOL_BUSY_POLICY  # type: ignore[attr-defined]
    return handler


def _make_swarm_launch_handler(ctx: Any):
    """`/swarm <goal|status|pause|resume|stop|help>` — one verb per intention."""
    _ensure_v28_services(ctx)

    def _dispatch(
        session: str,
        session_key: str,
        raw: str,
        *,
        run_mode: str = "",
        topology: str = "",
        workflow: str = "",
        coordinator_opt_in: bool = False,
        campaign_opt_in: bool = False,
    ) -> str:
        low = raw.lower()
        if not raw or low in {"help", "?"}:
            return _help_text("") if low in {"help", "?"} else _swarm_usage()
        qol = _qol_dispatch(ctx, session, raw)
        if qol is not None:
            return qol
        direct = _spaces_direct_rest(raw)
        if direct is not None:
            dv, drest = direct
            if dv == "space":
                return _space_text(ctx, session, drest)
            if dv == "init":
                return _init_text(ctx, session, drest)
            if dv == "pack":
                return _pack_text(ctx, session, drest)
        if low in {"routes", "delegation", "delegation routes", "delegation --show"}:
            return _delegation_routes_text(ctx)
        hist = _history_rest(raw)
        if hist is not None:
            return _history_text(ctx, session, hist)
        rev = _reversibility_rest(raw)
        if rev is not None:
            render = _REVERSIBILITY_RENDERERS.get(rev[0])
            return render(ctx, session, rev[1]) if callable(render) else _swarm_usage()
        chore = _chore_rest(raw)
        if chore is not None:
            return _chore_text(ctx, session, chore[1])
        ctrl = _parse_control_rest(raw)
        if ctrl is not None:
            return _control_text(ctx, session, ctrl[0], ctrl[1])
        ux = _ux_rest(raw)
        if ux is not None:
            return _run_ux_verb(ctx, ux[0], session, ux[1])
        verb, verbose = _split_verb(raw)
        if verb == "help":
            return _help_text("")
        if verb:
            return _run_verb(ctx, verb, session, verbose=verbose, via=low)

        if session:
            was_armed = _rs._is_user_armed(session)
            _rs.mark_swarm_opt_in(session, slash_or_skill=True, user_armed=True)
            _rs._clear_swarm_discovery(session)
            if not was_armed:
                _rs._role_hint_put(session, _rs._SWARM_ARMED_HINT)
        if run_mode in ("room", "pyramid") and session:
            _RUN_INTERACTION_OVERRIDE[session] = run_mode
        return _launch_swarm(
            ctx,
            raw,
            inject_key=session_key or session,
            owner_id=session,
            run_mode=run_mode,
            topology=topology,
            workflow=workflow,
            coordinator_opt_in=coordinator_opt_in,
            campaign_opt_in=campaign_opt_in,
        )

    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        raw = (raw_args or "").strip()
        session = (session_id or "").strip() or _rs._session_env_session()
        run_mode, raw = _strip_interaction_flags(raw)
        raw_topology, raw = _strip_topology_flags(raw)
        workflow, raw = _strip_workflow_flag(raw)
        coordinator_opt_in, campaign_opt_in, raw = _strip_opt_in_flags(raw)
        topology = ""
        if raw_topology:
            topology, topo_err = _normalize_topology_arg(raw_topology)
            if topo_err:
                return topo_err
        if not raw and (run_mode or topology or coordinator_opt_in or campaign_opt_in) and not workflow:
            bits = []
            if run_mode:
                bits.append(f"interaction mode {run_mode}")
            if topology:
                bits.append(f"orchestration topology {topology}")
            if coordinator_opt_in:
                bits.append("coordinator opt-in")
            if campaign_opt_in:
                bits.append("campaign opt-in")
            flag = ""
            if run_mode:
                flag += "--room " if run_mode == "room" else "--pyramid "
            if topology:
                flag += f"--mode {topology} "
            if coordinator_opt_in:
                flag += "--coordinator "
            if campaign_opt_in:
                flag += "--campaign "
            return (
                f"hermes-swarm: {' · '.join(bits)} for the next /swarm run.\n"
                f"  add a goal: /swarm {flag}<goal>"
            )
        if workflow and not raw:
            raw = f"Run workflow {Path(workflow).name}"
        repair = _repair_command_head(raw)
        if repair is not None:
            fixed, orig_head, fixed_head = repair
            return (
                f"hermes-swarm: auto-corrected `{orig_head}` to `{fixed_head}`\n"
                + _dispatch(
                    session,
                    session_key,
                    fixed,
                    run_mode=run_mode,
                    topology=topology,
                    workflow=workflow,
                    coordinator_opt_in=coordinator_opt_in,
                    campaign_opt_in=campaign_opt_in,
                )
            )
        return _dispatch(
            session,
            session_key,
            raw,
            run_mode=run_mode,
            topology=topology,
            workflow=workflow,
            coordinator_opt_in=coordinator_opt_in,
            campaign_opt_in=campaign_opt_in,
        )

    handler.busy_policy = QOL_BUSY_POLICY  # type: ignore[attr-defined]
    return handler


_GOAL_USAGE = (
    "Usage: /swarm-goal <new goal>            re-aim the running swarm at a new goal\n"
    "       /swarm-goal --rounds <n> <goal>   also run it as a multi-round campaign\n"
    "  With no swarm running it opens a campaign (rounds until it converges or a cap hits).\n"
)


def _split_goal_args(raw: str) -> tuple[str, int | None, bool]:
    """``(goal, rounds, campaign)`` from ``/swarm-goal`` arguments.

    ``rounds`` is ``None`` when the flag was absent (so a running swarm is only re-aimed);
    an explicit ``--rounds 0`` means "no round cap" and is preserved as ``0``.
    """
    words = (raw or "").split()
    rounds: int | None = None
    campaign = False
    goal_words: list[str] = []
    idx = 0
    while idx < len(words):
        word = words[idx]
        low = word.lower()
        if low in ("--rounds", "--epochs", "-r"):
            idx += 1
            if idx < len(words):
                try:
                    rounds = max(0, int(words[idx]))
                except (TypeError, ValueError):
                    rounds = None
        elif low.startswith("--rounds=") or low.startswith("--epochs="):
            with_suppress = low.split("=", 1)[1]
            try:
                rounds = max(0, int(with_suppress))
            except (TypeError, ValueError):
                rounds = None
        elif low in ("--campaign", "-c"):
            campaign = True
        else:
            goal_words.append(word)
        idx += 1
    return " ".join(goal_words).strip(), rounds, campaign


def _goal_caps() -> tuple[int, float]:
    """``(default round cap, cost cap)`` from the runtime config (0 rounds = unlimited)."""
    rc = _rs.get_runtime_config(refresh=True)
    raw_cap = rc.get("default_epoch_cap")
    if _path_utils is not None and callable(getattr(_path_utils, "clamp_nonneg_int", None)):
        ep_cap = _path_utils.clamp_nonneg_int(raw_cap, 10, allow_zero_unlimited=True)
    else:
        ep_cap = 10 if (raw_cap is None or isinstance(raw_cap, bool)) else max(0, int(raw_cap))
    cost_cap = float(rc.get("max_cost_usd_default", 0.0) or 0.0)
    return int(ep_cap), cost_cap


def _open_scope_for_session(session: str) -> str:
    """The running swarm's scope id for this chat, or ``""`` when nothing is open."""
    if not session:
        return ""
    conn, must_close = _rs._open_unpooled(session)
    if conn is None:
        return ""
    try:
        return str(_rs._resolve_scope_for_session(conn, session, prefer_owned=True) or "")
    except Exception:
        return ""
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _campaign_line(
    conn: Any, ctx: Any, session: str, scope_id: str, goal: str, rounds: int | None
) -> str:
    """Open (or report) the campaign that a ``--rounds``/``--campaign`` goal asked for."""
    bus = _rs._bus_mod()
    list_fn = getattr(bus, "campaign_list", None) if bus is not None else None
    if conn is not None and callable(list_fn):
        # Dedupe per scope: changing the goal must never stack a second campaign on it.
        try:
            existing = [
                c
                for c in (list_fn(conn, scope_id=scope_id) or [])
                if isinstance(c, Mapping)
                and str(c.get("state") or "").strip().lower() in ("active", "open", "paused")
            ]
        except Exception:
            existing = []
        if existing:
            cur = existing[0].get("current_epoch") or 1
            cap = existing[0].get("max_epochs")
            phrase = _round_phrase(cur, cap if cap is not None else 0)
            return (
                f"  campaign   {phrase} · {existing[0].get('campaign_id') or scope_id}"
                " (already running)"
            )
    ep_cap, cost_cap = _goal_caps()
    args: dict[str, Any] = {
        "action": "campaign_open",
        "goal": goal,
        "mode": "bounded",
        "max_epochs": ep_cap if rounds is None else int(rounds),
    }
    if cost_cap > 0:
        args["max_cost_usd"] = cost_cap
    try:
        data = _dispatch_scope(ctx, args, session)
    except Exception as exc:  # noqa: BLE001
        return f"  campaign   could not start ({exc})"
    if not isinstance(data, Mapping) or not data.get("ok"):
        return f"  campaign   not started ({_rs._flat(_scope_error(data) or 'refused', 120)})"
    camp = data.get("campaign") if isinstance(data.get("campaign"), Mapping) else {}
    cur = camp.get("current_epoch") or 1
    cap = camp.get("max_epochs")
    phrase = _round_phrase(cur, cap if cap is not None else args["max_epochs"])
    same = str(data.get("scope_id") or "") == scope_id
    cid = camp.get("campaign_id") or data.get("campaign_id") or scope_id
    return (
        f"  campaign   opened campaign {cid} · {phrase}"
        + ("" if same else " (new scope)")
    )


def _course_correct_text(
    ctx: Any,
    session: str,
    scope_id: str,
    goal: str,
    *,
    rounds: int | None = None,
    campaign: bool = False,
) -> str:
    """UX-03: `/swarm-goal <new goal>` on a running swarm re-aims it instead of re-opening."""
    conn, must_close, sc_id, err, _scope = _cli_conn(session, scope_id)
    if conn is None:
        return _no_swarm_text()
    try:
        mod = _scope_lifecycle_mod()
        fn = getattr(mod, "course_correct_scope", None) if mod is not None else None
        if not callable(fn):
            return "hermes-swarm: course correction is unavailable in this build."
        res = fn(conn, sc_id or scope_id, goal, ctx=ctx, actor_session=session)
        if not res.get("ok"):
            detail = _rs._flat(res.get("error") or "course correction was refused", 160)
            return f"hermes-swarm: could not re-aim the swarm — {detail}."
        cancelled = list(res.get("cancelled_steps") or [])
        preserved = list(res.get("preserved_steps") or [])
        lines = [
            "Course corrected — the team is working to the new goal",
            f"  goal        {_rs._flat(res.get('goal') or goal, 110)}",
            f"  kept        {len(preserved)} finished task(s) still count",
            (
                f"  replanned   {len(cancelled)} unstarted task(s) cancelled; @coordinator is planning the rest"
                if cancelled
                else "  replanned   @coordinator is planning the remaining work"
            ),
            f"  told        pinned [Course Correction] steer · {len(res.get('woken') or [])} lane(s) woken",
        ]
        if rounds is not None or campaign:
            lines.append(_campaign_line(conn, ctx, session, sc_id or scope_id, goal, rounds))
        lines.append("  /swarm status shows the new plan.")
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        _rs.logger.warning("hermes-swarm /swarm-goal course correction failed: %s", exc)
        return f"hermes-swarm: could not re-aim the swarm ({exc})."
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _make_swarm_goal_handler(ctx: Any):
    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        goal, rounds, campaign = _split_goal_args(raw_args)
        if not goal or goal.lower() in {"help", "?"}:
            return _GOAL_USAGE
        session = (session_id or "").strip() or _rs._session_env_session()
        if session:
            was_armed = _rs._is_user_armed(session)
            _rs.mark_swarm_opt_in(session, slash_or_skill=True, user_armed=True)
            if not was_armed:
                # Same mid-session channel as /swarm: _on_pre_llm_call prepends this hint to the
                # next turn and, on hosts without register_tool(defer=...), appends the one-hop
                # tool_call guidance whose prompt section was frozen while the session was cold.
                _rs._role_hint_put(session, _rs._SWARM_ARMED_HINT)
        # UX-03: an open swarm is re-aimed in place. A campaign is only opened when the
        # operator asked for rounds (never as a side effect of changing the goal).
        running = _open_scope_for_session(session)
        if running:
            return _course_correct_text(
                ctx, session, running, goal, rounds=rounds, campaign=campaign
            )
        ep_cap, cost_cap = _goal_caps()
        args: dict[str, Any] = {
            "action": "campaign_open",
            "goal": goal,
            "mode": "bounded",
            "max_epochs": ep_cap if rounds is None else int(rounds),
        }
        if cost_cap > 0:
            args["max_cost_usd"] = cost_cap
        try:
            out = ctx.dispatch_tool("hive_scope", args, session_id=session)
            data = json.loads(out) if isinstance(out, str) else out
        except Exception as exc:
            return f"hermes-swarm /swarm-goal unavailable: {exc}"
        if not isinstance(data, dict) or not data.get("ok"):
            err = (data.get("error") if isinstance(data, dict) else None) or str(out)
            return f"hermes-swarm /swarm-goal error: {err}"
        cid = data.get("campaign_id") or data.get("scope_id") or "(opened)"
        cap_txt = (
            "open-ended, no round cap"
            if not int(args["max_epochs"])
            else f"up to {int(args['max_epochs'])} rounds"
        )
        return f"hermes-swarm: opened campaign {cid} · {cap_txt}."

    return handler


def _make_swarm_campaign_ctl_handler(ctx: Any, action: str, verb: str):
    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        session = (session_id or "").strip() or _rs._session_env_session()
        try:
            out = ctx.dispatch_tool("hive_scope", {"action": action}, session_id=session)
            data = json.loads(out) if isinstance(out, str) else out
        except Exception as exc:
            return f"hermes-swarm /{action.replace('_', '-')} unavailable: {exc}"
        if not isinstance(data, dict) or not data.get("ok"):
            err = (data.get("error") if isinstance(data, dict) else None) or str(out)
            return f"hermes-swarm: could not {verb.rstrip('ed')} campaign ({err})."
        cid = data.get("campaign_id") or data.get("scope_id") or "(active)"
        return f"hermes-swarm: {verb} campaign {cid}."

    return handler


def _make_swarm_replay_handler(ctx: Any):
    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        ref = (raw_args or "").strip()
        if not ref or ref.lower() in {"help", "?"}:
            return (
                "Usage: /swarm-replay <seq> | <swarm id>:<seq>\n"
                "  Shows what the swarm knew at that point in time, without changing anything."
            )
        session = (session_id or "").strip() or _rs._session_env_session()
        scope_arg = ""
        seq_str = ref
        if ":" in ref:
            scope_arg, seq_str = ref.split(":", 1)
            scope_arg = scope_arg.strip()
            seq_str = seq_str.strip()
        try:
            at_seq = int(seq_str)
            if at_seq < 0:
                raise ValueError("negative")
        except Exception:
            return f"hermes-swarm /swarm-replay: invalid seq {seq_str!r} (expected non-negative integer)."
        bus_m = _rs._bus_mod()
        if not hasattr(bus_m, "replay_state_at_seq"):
            return "hermes-swarm /swarm-replay unavailable: bus.replay_state_at_seq not loaded."
        conn, mc = _rs._open_unpooled(session, scope_id=scope_arg)
        if conn is None:
            return "hermes-swarm /swarm-replay: no active swarm store for this session."
        try:
            scope_id = scope_arg or _rs._resolve_scope_for_session(conn, session, prefer_owned=True) or ""
            if not scope_id:
                return "hermes-swarm /swarm-replay: no active swarm scope found."
            if scope_arg:
                auth_fn = getattr(bus_m, "is_session_authorized_for_scope", None)
                if callable(auth_fn) and not auth_fn(conn, scope_id, session):
                    return "hermes-swarm /swarm-replay: not authorized to replay the requested scope."
            snap = bus_m.replay_state_at_seq(conn, scope_id, at_seq)
            if not isinstance(snap, Mapping) or snap.get("ok") is False:
                err = (snap.get("error") if isinstance(snap, Mapping) else None) or "replay failed"
                return f"hermes-swarm /swarm-replay error: {err}"
            msgs = len(snap.get("messages") or [])
            steps = len(snap.get("steps") or [])
            facts = len(snap.get("facts") or [])
            evs = len(snap.get("events") or [])
            sha = str(snap.get("git_tree_sha") or "")[:12] or "none"
            return (
                f"hermes-swarm replay {scope_id} @ seq<={at_seq}: "
                f"messages={msgs}, steps={steps}, facts={facts}, events={evs}, git_tree_sha={sha}"
            )
        except Exception as exc:
            return f"hermes-swarm /swarm-replay error: {exc}"
        finally:
            _rs._close_conn(conn, force_close=mc)

    return handler

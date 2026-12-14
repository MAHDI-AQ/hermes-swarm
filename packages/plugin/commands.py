"""Slash commands for hermes-swarm (/swarm, /swarm-status, /swarm-goal, /swarm history, /swarm-pause, /swarm-resume, /swarm-replay)."""

from __future__ import annotations

import importlib
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

if __package__:
    from . import runtime_state as _rs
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
    try:
        import path_utils as _path_utils  # type: ignore[no-redef]
    except ImportError:  # pragma: no cover
        _path_utils = None  # type: ignore[assignment]

_SWARM_USAGE = (
    "hermes-swarm — hand one goal to a team of agents, inside this chat.\n"
    "  /swarm <goal>    start a swarm, e.g. /swarm add a settings page with tests\n"
    "  /swarm status    where it is and what needs you (--verbose = full board)\n"
    "  /swarm reply [#id|@lane] <answer>   answer a question here; the lane resumes\n"
    "  /swarm approve <#id> · /swarm reject <#id> [reason]   settle an approval\n"
    "  /swarm nudge <@lane> [message] · /swarm retire <@lane> [reason]\n"
    "  /swarm pod pause|resume|steer <pod> [message] · /swarm pin [<swarm-id>]\n"
    "  /swarm fork [seq] [goal]   branch a new swarm from this one (or an earlier point)\n"
    "  /swarm pause     give me my tools back · /swarm resume carries on\n"
    "  /swarm stop      end the swarm here (and show what changed)\n"
    "  /swarm history   past swarms here (--all, --inspect <id>)\n"
    "  /swarm undo      revert only this swarm's landed commits (--keep, --all)\n"
    "  /swarm harvest   land verified lanes now · /swarm export writes a proof capsule\n"
    "  /swarm import    rebuild a swarm from a snapshot · /swarm help is this message\n"
)

# One word per intention. Every other spelling stays a silent alias so old habits,
# scripts, and bookmarks keep working — but help only advertises the canonical verbs.
_CANONICAL_VERBS = ("status", "history", "stop", "pause", "resume", "undo", "harvest", "export", "import", "help")

_VERB_ALIASES: dict[str, str] = {
    "status": "status", "show": "status", "state": "status", "brief": "status",
    "history": "history", "past": "history", "archive": "history",
    "stop": "stop", "end": "stop", "quit": "stop", "close": "stop", "cancel": "stop", "kill": "stop",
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
            if id(ctx) not in _V28_RPC_REGISTERED:
                def _delegation_routes_rpc(params: Any = None, *, session_id: str = "", **kwargs: Any) -> dict[str, Any]:
                    return dc_mod.active_routes_snapshot(ctx)

                try:
                    register_rpc("delegation_routes", _delegation_routes_rpc)
                    _V28_RPC_REGISTERED.add(id(ctx))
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


_V28_RPC_REGISTERED: set[int] = set()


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
    "lane(s) {lanes}, first turn dispatched. Do not call hive_scope(action='open') or hive_spawn again — "
    "steer with hive_post(to='@coordinator', message=...) and judge proof with hive_scope(action='status')."
)

_SWARM_LAUNCH_PLANNED = (
    "A hermes-swarm was opened for {target} — profile {profile} ({seats} seats), lane(s) {lanes} planned, "
    "but the first turn could not be dispatched ({reason}). Start it with one call: "
    "hive_scope(action='launch', goal=...) on a profile whose preset has a coordinator, or hive_spawn."
)


def _fused_launch(ctx: Any, goal: str, session: str) -> dict[str, Any]:
    """One-call launch: ``hive_scope(action='launch', goal=..., auto_team=True)`` (fail-safe)."""
    dispatch_tool = getattr(ctx, "dispatch_tool", None)
    if not callable(dispatch_tool):
        return {}
    try:
        out = dispatch_tool(
            "hive_scope",
            {"action": "launch", "goal": goal, "auto_team": True},
            session_id=session,
        )
        data = json.loads(out) if isinstance(out, str) else out
    except Exception as exc:  # noqa: BLE001 - a command must never crash a chat
        _rs.logger.warning("hermes-swarm fused launch failed: %s", exc)
        return {}
    return data if isinstance(data, dict) and data.get("ok") else {}


def _launch_progress_lines(
    *,
    goal: str,
    bits: Mapping[str, Any],
    lanes: list[str],
    plan: Mapping[str, Any],
    preflight: Mapping[str, Any],
    judges: list[str],
) -> str:
    """UX-02: progressive phase lines, so the launch reads as progress, not a spinner."""
    goal_text = _rs._flat(goal, 90).strip() or "this session's current work"
    pre_bits: list[str] = []
    if preflight.get("has_git"):
        pre_bits.append("git repo")
    if preflight.get("has_test_suite"):
        pre_bits.append("tests detected")
    runners = [str(r) for r in (preflight.get("runners") or []) if str(r).strip()]
    if runners:
        pre_bits.append("tools: " + ", ".join(runners[:4]))
    planned = len([s for s in (plan.get("created_step_ids") or [])])
    lane_names = ", ".join(f"@{name}" for name in (lanes or [])[:6]) or "@coordinator"
    judge_names = ", ".join(f"@{name}" for name in (judges or [])[:3])
    lines = [
        "hermes-swarm: swarm launch queued",
        f"  ✓ Goal understood — {goal_text}",
        "  ✓ Preflight — " + (" · ".join(pre_bits) if pre_bits else "ready to run"),
        f"  ✓ Team sized — {bits['profile']} ({bits['seats']} seats) · {len(lanes or [])} lane(s)",
        (
            f"  ✓ Plan — {planned} task(s) queued"
            if planned
            else "  ✓ Plan — @coordinator is splitting the work"
        ),
        f"  ● First turn dispatched — @coordinator is briefing {lane_names}"
        + (f" with {judge_names} judging" if judge_names else ""),
        "  Next: /swarm status shows progress · /swarm-goal <new goal> re-aims it mid-flight",
    ]
    return "\n".join(lines)


def _launch_swarm(ctx: Any, goal: str, *, inject_key: str = "", owner_id: str = "") -> str:
    route_key = (inject_key or "").strip() or _rs._session_env_key()
    if not route_key:
        return (
            "hermes-swarm: cannot start a swarm from this command in this chat.\n"
            "  Send the goal as a normal chat message instead."
        )
    # v28 Wave 28.1B: delivery goes through the isolation-aware seam. ``in_process`` uses
    # ``ctx.inject_message`` (a scheduled turn); ``plugins.isolation: host`` only offers
    # ``ctx.emit_to_session``, and a command that assumed the former simply failed there.
    has_delivery = callable(getattr(ctx, "inject_message", None)) or callable(
        getattr(ctx, "emit_to_session", None)
    )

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

    # v26.0 Wave 3.1: one fused call opens the scope, runs the preflight, sizes the team,
    # plans the initial DAG and dispatches turn 1. The injected turn then only steers.
    fused = _fused_launch(ctx, goal, session) if goal else {}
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
            )
        else:
            reason = str(dispatch.get("blocked_by") or dispatch.get("reason") or "host refused")
            content = _SWARM_LAUNCH_PLANNED.format(reason=reason, **bits)
            head = (
                f"hermes-swarm: swarm launch queued — {bits['profile']} ({bits['seats']} seats), "
                f"{len(team.get('lanes') or [])} lane(s) planned; first turn needs one more call "
                f"({reason}).\n  /swarm status shows the board."
            )
        try:
            if _deliver(content):
                return head
        except Exception as exc:  # noqa: BLE001
            _rs.logger.warning("hermes-swarm launch delivery failed: %s", exc)

    content = _SWARM_LAUNCH_TEXT.format(target=target)
    try:
        accepted = _deliver(content)
    except Exception as exc:
        _rs.logger.warning("hermes-swarm launch delivery failed: %s", exc)
        accepted = False
    if accepted:
        return (
            "hermes-swarm: swarm launch queued — the agent is briefing the team now.\n"
            "  /swarm status shows progress; you can close this chat and come back later."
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
        if all(w in ("--link", "link") for w in rest_words):
            return "init", " ".join(words[1:]).strip()
        return None
    if head == "pack":
        if len(words) > 1 and words[1].lower() in ("export", "import"):
            return "pack", " ".join(words[1:]).strip()
        return None
    return None


def _space_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm space list|save <name>|attach <name>|detach`."""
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
    return "Usage: /swarm space list|save <name>|attach <name>|detach"


def _init_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm init [--link]` — create the standard ``.swarm`` tree and detect instructions."""
    resolver = _spaces_submodule("resolver")
    if resolver is None:
        return "hermes-swarm: /swarm init is unavailable in this build (spaces resolver not loaded)."
    link = any(w.lower() in ("--link", "link") for w in (rest or "").split())
    conv = _command_conversation_key(session)
    try:
        res = dict(
            resolver.init_space(
                cwd=_command_cwd(ctx),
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
    lines = [
        "Swarm workspace initialized",
        f"  kind        {res.get('kind')}",
        f"  space       {res.get('space_path')}",
        f"  control     {res.get('swarm_dir')}",
    ]
    if res.get("hidden"):
        lines.append("  storage     hidden_in_bus (zero files written to the project root)")
    detected = list(res.get("detected_instructions") or [])
    if detected:
        note = " · linked into .swarm/wiki/INSTRUCTIONS.md" if res.get("linked") else " · optional: /swarm init --link"
        lines.append("  detected    " + ", ".join(detected) + note)
    else:
        lines.append("  detected    none (AGENTS.md / CLAUDE.md / .claude / .cursorrules optional)")
    lines.append("  next        tiny: project.yaml · local.yaml · PINNED.md · brain/ roles/ workflows/ rubrics/ templates/ wiki/ tools/ outbox/")
    return "\n".join(lines)


def _pack_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm pack export|import <file.swarm.yaml>` — portable ``.swarm`` bundles."""
    resolver = _spaces_submodule("resolver")
    packs = _spaces_submodule("packs")
    if resolver is None or packs is None:
        return "hermes-swarm: /swarm pack is unavailable in this build (packs not loaded)."
    words = (rest or "").split()
    if len(words) < 2 or words[0].lower() not in ("export", "import"):
        return "Usage: /swarm pack export|import <file.swarm.yaml>"
    op = words[0].lower()
    raw_path = " ".join(words[1:]).strip()
    conv = _command_conversation_key(session)
    cwd = _command_cwd(ctx)
    try:
        rec = dict(
            resolver.resolve_space(
                cwd=cwd,
                session_id=session,
                conversation_id=conv,
                create=True,
                ctx=ctx,
            )
            or {}
        )
        if not rec.get("ok"):
            return f"hermes-swarm: pack failed — {_rs._flat(rec.get('error') or 'no workspace', 140)}."
        kind = str(rec.get("kind") or "project")
        space_path = Path(str(rec.get("space_path") or cwd))
        target = Path(raw_path).expanduser()
        if not target.is_absolute():
            base = cwd if kind == "project" else space_path
            target = base / target
        kwargs: dict[str, Any] = {
            "swarm_dir": str(rec.get("swarm_dir") or (space_path / ".swarm")),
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
    if not verbose:
        return _render_digest(payload, show_ref=show_ref)
    detail = _render_detail(payload)
    head = _render_digest(payload, show_ref=True)
    return head + ("\n\n" + detail if detail else "")


def _stop_swarm(ctx: Any, session: str) -> str:
    try:
        data = _dispatch_scope(ctx, {"action": "close", "force": True}, session)
    except Exception as exc:
        return (
            f"hermes-swarm: could not stop the swarm ({exc}).\n"
            "  /swarm pause gives you your tools back without ending it."
        )
    if isinstance(data, Mapping) and data.get("ok"):
        if session:
            _rs.mark_swarm_opt_out(session)
        rich = _render_close_summary(data, fallback="")
        if rich:
            return rich
        return "Swarm stopped — this chat is back to normal.\n  /swarm <goal> starts a new one."
    err = _scope_error(data)
    if not err or "no active" in err.lower() or "not found" in err.lower():
        return "No swarm is running in this chat.\n  /swarm <goal> starts one."
    return (
        f"hermes-swarm: could not stop the swarm ({err}).\n"
        "  /swarm pause gives you your tools back without ending it."
    )


def _pause_swarm(ctx: Any, session: str, *, via: str = "pause") -> str:
    if session:
        _rs.mark_swarm_opt_out(session)
        try:
            data = _dispatch_scope(ctx, {"action": "suspend", "reason": f"user /swarm {via}"}, session)
            if isinstance(data, Mapping) and data.get("scope_id"):
                _rs.set_scope_suspended(str(data["scope_id"]), True)
        except Exception:
            pass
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
    _rs.mark_swarm_opt_in(session, slash_or_skill=True, user_armed=True)
    _rs._clear_swarm_discovery(session)
    try:
        data = _dispatch_scope(ctx, {"action": "resume"}, session)
    except Exception as exc:
        return f"hermes-swarm: could not resume the swarm ({exc}). Try /swarm status."
    if isinstance(data, Mapping) and data.get("ok"):
        sc_id = str(data.get("scope_id") or "")
        if sc_id:
            _rs.set_scope_suspended(sc_id, False)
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


_REVERSIBILITY_VERBS = frozenset({"undo", "harvest", "export", "import"})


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
    flags: dict[str, Any] = {"keep": [], "all": False, "force": False, "json": False, "dry_run": False}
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


def _undo_text(ctx: Any, session: str, rest: str) -> str:
    """`/swarm undo [--all] [--keep <paths>] [--force] [--dry-run]`."""
    mod = _scope_lifecycle_mod()
    if mod is None or not hasattr(mod, "undo_scopes"):
        return "hermes-swarm: undo is unavailable in this build (scope_lifecycle not loaded)."
    positional, flags = _split_rev_args(rest)
    scope_ref = positional[0] if positional else ""
    conn, must_close, scope_id, err = _reversibility_conn(session, scope_ref)
    if conn is None:
        return f"hermes-swarm: cannot undo — {err}."
    try:
        res = mod.undo_scopes(
            conn,
            scope_id=scope_id,
            all_scopes=bool(flags.get("all")),
            keep_paths=list(flags.get("keep") or []),
            force=bool(flags.get("force")),
            dry_run=bool(flags.get("dry_run")),
        )
    except Exception as exc:
        return f"hermes-swarm: undo failed ({exc})."
    finally:
        _rs._close_conn(conn, force_close=must_close)
    rows = [r for r in (res.get("scopes") or []) if isinstance(r, Mapping)]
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
        if row.get("dry_run"):
            bits.append("dry run — nothing changed")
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
    """`/swarm harvest [--keep-going]` — commit verified lanes, cancel the rest, keep the DB."""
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
    "export": _export_text,
    "import": _import_text,
}


def _run_verb(ctx: Any, verb: str, session: str, *, verbose: bool = False, show_ref: bool = False, via: str = "") -> str:
    if verb == "status":
        return _status_text(ctx, session, verbose=verbose, show_ref=show_ref)
    if verb == "history":
        return _history_text(ctx, session, "")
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


def _make_swarm_handler(ctx: Any, *, legacy: bool = True):
    """`/swarm-status` — the long spelling of `/swarm status` (also accepts a swarm id)."""
    alias = "swarm-status" if legacy else ""

    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        ref = (raw_args or "").strip()
        low = ref.lower()
        if low in {"help", "?"}:
            return _swarm_usage(alias)
        session = (session_id or "").strip() or _rs._session_env_session()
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
        ux = _ux_rest(ref)
        if ux is not None:
            return _run_ux_verb(ctx, ux[0], session, ux[1])
        verb, verbose = _split_verb(ref)
        if verb:
            return _run_verb(ctx, verb, session, verbose=verbose, show_ref=True, via=low)
        if ref and not _rs._SWARM_REF_RE.match(ref):
            return _swarm_usage(alias)
        return _status_text(ctx, session, ref=ref, show_ref=True)

    return handler


def _make_swarm_launch_handler(ctx: Any):
    """`/swarm <goal|status|pause|resume|stop|help>` — one verb per intention."""
    _ensure_v28_services(ctx)

    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        raw = (raw_args or "").strip()
        low = raw.lower()
        session = (session_id or "").strip() or _rs._session_env_session()
        if not raw or low in {"help", "?"}:
            return _swarm_usage()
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
        ux = _ux_rest(raw)
        if ux is not None:
            return _run_ux_verb(ctx, ux[0], session, ux[1])
        verb, verbose = _split_verb(raw)
        if verb == "help":
            return _swarm_usage()
        if verb:
            return _run_verb(ctx, verb, session, verbose=verbose, via=low)

        if session:
            was_armed = _rs._is_user_armed(session)
            _rs.mark_swarm_opt_in(session, slash_or_skill=True, user_armed=True)
            _rs._clear_swarm_discovery(session)
            if not was_armed:
                _rs._role_hint_put(session, _rs._SWARM_ARMED_HINT)
        return _launch_swarm(ctx, raw, inject_key=session_key or session, owner_id=session)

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

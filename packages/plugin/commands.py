"""Slash commands for hermes-swarm (/swarm, /swarm-status, /swarm-goal, /swarm-pause, /swarm-resume, /swarm-replay)."""

from __future__ import annotations

import json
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
    "hermes-swarm usage:\n"
    "  /swarm <goal>              — start a swarm in chat\n"
    "  /swarm off | disarm        — disarm swarm mode and restore normal tools\n"
    "  /swarm suspend | resume    — pause/restore Vision-Only Primary gating for the active swarm\n"
    "  /swarm stop                — stop and close this session's active swarm\n"
    "  /swarm status              — show this session's active swarm\n"
    "  /swarm-status [id|stop]    — inspect or close a swarm\n"
    "  /swarm-goal <goal>         — open a multi-epoch campaign\n"
    "  /swarm-pause / /swarm-resume / /swarm-replay <seq>"
)

_SWARM_LAUNCH_TEXT = (
    "Start a persistent-teammate swarm for {target} (see the `hermes-swarm:swarm` skill)."
)


def _launch_swarm(ctx: Any, goal: str, *, inject_key: str = "", owner_id: str = "") -> str:
    route_key = (inject_key or "").strip() or _rs._session_env_key()
    if not route_key:
        return (
            "hermes-swarm: cannot resolve this session for launch (session=(unresolved)).\n"
            "  Send the goal as a normal chat message instead."
        )
    inject = getattr(ctx, "inject_message", None)
    if inject is None:
        return (
            "hermes-swarm: this host cannot start sessions from a command.\n"
            "  Send the goal as a normal chat message instead."
        )
    target = f"this goal: {goal}" if goal else "this session's current work"
    content = _SWARM_LAUNCH_TEXT.format(target=target)
    try:
        accepted = bool(inject(content, session_key=route_key))
    except Exception as exc:
        _rs.logger.warning("hermes-swarm launch inject failed: %s", exc)
        accepted = False
    if accepted:
        return (
            "hermes-swarm: swarm launch queued — the session's agent starts the wave now.\n"
            "  watch it: /swarm-status"
        )
    return (
        "hermes-swarm: launch refused — turn injection is not enabled for this plugin.\n"
        "  enable in config.yaml:\n"
        "    plugins.entries.hermes-swarm.allow_gateway_injection: true\n"
        "  or send the goal as a normal chat message."
    )


def _render_digest(data: dict[str, Any]) -> str:
    raw_scope = data.get("scope")
    scope: Mapping[str, Any] = raw_scope if isinstance(raw_scope, Mapping) else data
    scope_id = scope.get("scope_id") or data.get("scope_id") or data.get("swarm_id") or "?"
    state = scope.get("state") or ("closed" if data.get("closed") else "open")
    lines = [_rs.DATA_PREFIX, f"Scope {scope_id} — {state}"]

    steps = data.get("steps") or []
    if steps:
        lines.append("Steps:")
        for s in steps[: _rs.ROSTER_DISPLAY_CAP]:
            lines.append(
                f"  - #{s.get('step_id')} {s.get('name')} [{s.get('role_profile')}] "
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
            lines.append(
                f"  - [{_rs._flat(msg.get('kind'), 16)}] "
                f"{_rs._flat(msg.get('sender_name') or msg.get('sender'), 32)}: "
                f"{_rs._flat(msg.get('body'), 120)}"
            )
    return "\n".join(lines)


def _make_swarm_handler(ctx: Any):
    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        ref = (raw_args or "").strip()
        low = ref.lower()
        if low in {"help", "?"}:
            return _SWARM_USAGE
        if low == "stop":
            session = (session_id or "").strip() or _rs._session_env_session()
            try:
                out = ctx.dispatch_tool("hive_scope", {"action": "close", "force": True}, session_id=session)
                data = json.loads(out) if isinstance(out, str) else out
                if isinstance(data, dict) and data.get("ok"):
                    _rs.mark_swarm_opt_out(session)
                    return f"hermes-swarm: closed scope {data.get('scope_id') or '(active)'}."
                err = data.get("error") if isinstance(data, dict) else str(out)
                return f"hermes-swarm: stop could not close scope ({err})."
            except Exception as exc:
                return f"hermes-swarm stop unavailable: {exc}"
        if low == "status":
            ref = ""
        elif ref and not _rs._SWARM_REF_RE.match(ref):
            return _SWARM_USAGE

        session = (session_id or "").strip() or _rs._session_env_session()
        args: dict[str, Any] = {"action": "status"}
        if ref:
            args["scope_id"] = ref
        try:
            out = ctx.dispatch_tool("hive_scope", args, session_id=session)
        except Exception as exc:
            return f"hermes-swarm unavailable: {exc}"
        try:
            data = json.loads(out) if isinstance(out, str) else out
        except Exception:
            return out if isinstance(out, str) else "hermes-swarm: unreadable status"
        if not isinstance(data, dict) or not data.get("ok"):
            err = (data.get("error") if isinstance(data, dict) else None) or "no active swarm for this session"
            diag = f" (session={session or '(unresolved)'})"
            return (
                f"hermes-swarm: {err}{diag}\n"
                "  /swarm <goal> starts a swarm cleanly in chat; /swarm-status <swarm-id> inspects a swarm in this session."
            )
        return _render_digest(data)

    return handler


def _make_swarm_launch_handler(ctx: Any):
    """`/swarm <goal|off|disarm|stop|suspend|resume|status|help>`."""
    status_handler = _make_swarm_handler(ctx)

    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        raw = (raw_args or "").strip()
        low = raw.lower()
        session = (session_id or "").strip() or _rs._session_env_session()
        if not raw or low in {"help", "?"}:
            return _SWARM_USAGE
        if low == "status":
            return status_handler("status", session_key=session_key, session_id=session)
        if low in {"off", "disarm"}:
            if session:
                _rs.mark_swarm_opt_out(session)
                try:
                    out = ctx.dispatch_tool("hive_scope", {"action": "suspend", "reason": "user /swarm off"}, session_id=session)
                    data = json.loads(out) if isinstance(out, str) else out
                    if isinstance(data, dict) and data.get("scope_id"):
                        _rs.set_scope_suspended(str(data["scope_id"]), True)
                except Exception:
                    pass
            return (
                "hermes-swarm: disarmed for this session — normal tools restored.\n"
                "  re-arm with /swarm <goal>"
            )
        if low == "stop":
            return status_handler("stop", session_key=session_key, session_id=session)
        if low == "suspend":
            if not session:
                return "hermes-swarm: cannot suspend (session unresolved)."
            try:
                out = ctx.dispatch_tool("hive_scope", {"action": "suspend", "reason": "user /swarm suspend"}, session_id=session)
                data = json.loads(out) if isinstance(out, str) else out
                if isinstance(data, dict) and data.get("ok"):
                    sc_id = str(data.get("scope_id") or "")
                    if sc_id:
                        _rs.set_scope_suspended(sc_id, True)
                    return f"hermes-swarm: suspended scope {sc_id or '(active)'} — Primary tools unlocked."
                err = data.get("error") if isinstance(data, dict) else str(out)
                return f"hermes-swarm: suspend could not update scope ({err})."
            except Exception as exc:
                return f"hermes-swarm suspend unavailable: {exc}"
        if low == "resume":
            if not session:
                return "hermes-swarm: cannot resume (session unresolved)."
            _rs.mark_swarm_opt_in(session, slash_or_skill=True, user_armed=True)
            _rs._clear_swarm_discovery(session)
            try:
                out = ctx.dispatch_tool("hive_scope", {"action": "resume"}, session_id=session)
                data = json.loads(out) if isinstance(out, str) else out
                if isinstance(data, dict) and data.get("ok"):
                    sc_id = str(data.get("scope_id") or "")
                    if sc_id:
                        _rs.set_scope_suspended(sc_id, False)
                    return f"hermes-swarm: resumed scope {sc_id or '(active)'}."
                err = data.get("error") if isinstance(data, dict) else str(out)
                return f"hermes-swarm: resume could not update scope ({err})."
            except Exception as exc:
                return f"hermes-swarm resume unavailable: {exc}"

        if session:
            was_armed = _rs._is_user_armed(session)
            _rs.mark_swarm_opt_in(session, slash_or_skill=True, user_armed=True)
            _rs._clear_swarm_discovery(session)
            if not was_armed:
                _rs._role_hint_put(session, _rs._SWARM_ARMED_HINT)
        return _launch_swarm(ctx, raw, inject_key=session_key or session, owner_id=session)

    return handler


def _make_swarm_goal_handler(ctx: Any):
    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        goal = (raw_args or "").strip()
        if not goal or goal.lower() in {"help", "?"}:
            return (
                "Usage: /swarm-goal <goal>\n"
                "  Opens a Loops-Within-Loops multi-epoch campaign using default_epoch_cap and max_cost_usd_default."
            )
        session = (session_id or "").strip() or _rs._session_env_session()
        if session:
            was_armed = _rs._is_user_armed(session)
            _rs.mark_swarm_opt_in(session, slash_or_skill=True, user_armed=True)
            if not was_armed:
                # Same mid-session channel as /swarm: _on_pre_llm_call prepends this hint to the
                # next turn and, on hosts without register_tool(defer=...), appends the one-hop
                # tool_call guidance whose prompt section was frozen while the session was cold.
                _rs._role_hint_put(session, _rs._SWARM_ARMED_HINT)
        rc = _rs.get_runtime_config(refresh=True)
        raw_cap = rc.get("default_epoch_cap")
        if _path_utils is not None and callable(getattr(_path_utils, "clamp_nonneg_int", None)):
            ep_cap = _path_utils.clamp_nonneg_int(raw_cap, 10, allow_zero_unlimited=True)
        else:
            ep_cap = 10 if (raw_cap is None or isinstance(raw_cap, bool)) else max(0, int(raw_cap))
        args: dict[str, Any] = {
            "action": "campaign_open",
            "goal": goal,
            "mode": "bounded",
            "max_epochs": ep_cap,
        }
        cost_cap = float(rc.get("max_cost_usd_default", 0.0) or 0.0)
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
        return f"hermes-swarm: opened campaign {cid} (max_epochs={args['max_epochs']})."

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
                "Usage: /swarm-replay <seq> | <scope_id>:<seq>\n"
                "  Reconstructs messages, steps, facts, events, and git_tree_sha up to seq without mutating live state."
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

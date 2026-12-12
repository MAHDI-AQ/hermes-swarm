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
    "  /swarm status    where it is, and whether anything needs you\n"
    "  /swarm history   past swarms in this repo (open one, or fork it in Desktop)\n"
    "  /swarm pause     pause the work and give me my own tools back\n"
    "  /swarm resume    carry on from a pause\n"
    "  /swarm stop      end the swarm in this session\n"
    "  /swarm undo      revert only this swarm's landed commits\n"
    "  /swarm harvest   land verified lanes now, then cancel the rest\n"
    "  /swarm export    write a self-contained HTML proof capsule\n"
    "  /swarm import    rebuild a swarm from an exported JSON snapshot\n"
    "  /swarm help      this message\n"
    "  /swarm status --verbose    full board · /swarm history --all · history --inspect <id>\n"
    "  /swarm undo --all · undo --keep <paths> · export --json [path]\n"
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


def _swarm_usage(alias: str = "") -> str:
    if alias == "swarm-status":
        return _SWARM_USAGE + "\n(`/swarm-status` is the long spelling of `/swarm status`.)\n"
    return _SWARM_USAGE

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


def _launch_swarm(ctx: Any, goal: str, *, inject_key: str = "", owner_id: str = "") -> str:
    route_key = (inject_key or "").strip() or _rs._session_env_key()
    if not route_key:
        return (
            "hermes-swarm: cannot start a swarm from this command in this chat.\n"
            "  Send the goal as a normal chat message instead."
        )
    inject = getattr(ctx, "inject_message", None)
    if inject is None:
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
            head = (
                f"hermes-swarm: swarm launch queued — {bits['profile']} ({bits['seats']} seats, "
                f"{bits['surface']} surface), {len(team.get('lanes') or [])} lane(s) planned, "
                "first turn dispatched.\n"
                "  /swarm status shows progress; you can close this chat and come back later."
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
            if bool(inject(content, session_key=route_key)):
                return head
        except Exception as exc:  # noqa: BLE001
            _rs.logger.warning("hermes-swarm launch inject failed: %s", exc)

    content = _SWARM_LAUNCH_TEXT.format(target=target)
    try:
        accepted = bool(inject(content, session_key=route_key))
    except Exception as exc:
        _rs.logger.warning("hermes-swarm launch inject failed: %s", exc)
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


def _board_needs_you(session: str, scope_id: str = "") -> dict[str, Any]:
    """The board's authoritative ``needs_you``: human escalations and Tier-3 approvals.

    Task counts alone cannot tell whether a person is on the hook: an unresolved
    ``need_decision`` addressed to the human, or a pending Tier-3 approval, leaves every
    task count untouched. Ask the same builder the Desktop cockpit renders, and keep the
    result small enough for the digest. Any failure is silent — status still works.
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
        board = _board_mod().state_payload(conn, root, scope_id=scope)
        awaiting = board.get("awaiting") if isinstance(board, Mapping) else None
        if not isinstance(awaiting, Mapping):
            return {}
        return {
            "needs_you": bool(awaiting.get("needs_you")),
            "human_escalations": [
                e for e in (awaiting.get("human_escalations") or []) if isinstance(e, Mapping)
            ],
            "pending_approvals": [
                a for a in (awaiting.get("pending_approvals") or []) if isinstance(a, Mapping)
            ],
            "total": _count(awaiting.get("total")),
        }
    except Exception as exc:  # noqa: BLE001 - status must never fail on a board read
        _rs.logger.debug("hermes-swarm status needs_you unavailable: %s", exc)
        return {}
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
        nxt = "answer it in the Swarm panel (Desktop)"
        if apps:
            nxt = "open the Swarm panel (Desktop) and answer them"
        return needs, nxt
    if apps:
        first = _first_summary(apps[0])
        noun = f"{len(apps)} approval{'s' if len(apps) != 1 else ''}"
        needs = f"{noun} — {first}" if first else noun
        return needs, "approve or reject it in the Swarm panel (Desktop)"
    if flagged:
        return "a decision is waiting", "open the Swarm panel (Desktop) and answer it"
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

    phase_bits = [phase]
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
        needs = f"{blocked} task{'s' if blocked != 1 else ''} blocked — approve or reject in the Swarm panel (Desktop)"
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
        nxt = "/swarm <goal> starts a new one"
    elif needs != "nothing right now":
        nxt = "open the Swarm panel (Desktop) and approve or reject"
    else:
        nxt = "open the Swarm panel (Desktop) for the live board, or just wait"

    lines = [
        f"Swarm · {goal}",
        f"Phase      {' · '.join(phase_bits)}",
    ]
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
            lines.append(
                f"  - [{_rs._flat(msg.get('kind'), 16)}] "
                f"{_rs._flat(msg.get('sender_name') or msg.get('sender'), 32)}: "
                f"{_rs._flat(msg.get('body'), 120)}"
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
        return (
            "Swarm resumed — the team is working, and the guard is back on until it pauses again.\n"
            "  /swarm stop ends it."
        )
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
    lines.append("  /swarm history --inspect <id> opens one · Desktop → Past Swarms pins and forks.")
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
    lines.append("  Desktop → Past Swarms opens the board, and Fork/Continue starts a new swarm from it.")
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
            out_path = Path(target).expanduser() if target else Path.cwd() / f"{_rs._short_id(scope_id) or 'swarm'}-snapshot.json"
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


def _make_swarm_handler(ctx: Any, *, legacy: bool = True):
    """`/swarm-status` — the long spelling of `/swarm status` (also accepts a swarm id)."""
    alias = "swarm-status" if legacy else ""

    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        ref = (raw_args or "").strip()
        low = ref.lower()
        if low in {"help", "?"}:
            return _swarm_usage(alias)
        session = (session_id or "").strip() or _rs._session_env_session()
        hist = _history_rest(ref)
        if hist is not None:
            return _history_text(ctx, session, hist)
        rev = _reversibility_rest(ref)
        if rev is not None:
            render = _REVERSIBILITY_RENDERERS.get(rev[0])
            return render(ctx, session, rev[1]) if callable(render) else _swarm_usage(alias)
        verb, verbose = _split_verb(ref)
        if verb:
            return _run_verb(ctx, verb, session, verbose=verbose, show_ref=True, via=low)
        if ref and not _rs._SWARM_REF_RE.match(ref):
            return _swarm_usage(alias)
        return _status_text(ctx, session, ref=ref, show_ref=True)

    return handler


def _make_swarm_launch_handler(ctx: Any):
    """`/swarm <goal|status|pause|resume|stop|help>` — one verb per intention."""

    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        raw = (raw_args or "").strip()
        low = raw.lower()
        session = (session_id or "").strip() or _rs._session_env_session()
        if not raw or low in {"help", "?"}:
            return _swarm_usage()
        hist = _history_rest(raw)
        if hist is not None:
            return _history_text(ctx, session, hist)
        rev = _reversibility_rest(raw)
        if rev is not None:
            render = _REVERSIBILITY_RENDERERS.get(rev[0])
            return render(ctx, session, rev[1]) if callable(render) else _swarm_usage()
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


def _make_swarm_goal_handler(ctx: Any):
    def handler(raw_args: str = "", *, session_key: str = "", session_id: str = "") -> str:
        goal = (raw_args or "").strip()
        if not goal or goal.lower() in {"help", "?"}:
            return (
                "Usage: /swarm-goal <goal>\n"
                "  Runs the goal over several rounds until it converges or the epoch and cost caps are reached."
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

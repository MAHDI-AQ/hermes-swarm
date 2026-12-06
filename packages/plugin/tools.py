"""Tool handlers — the code that runs when the parent or a child calls a bus tool.

Rules for handlers (plugin surface contract):
1. Signature ``handler(args: dict, **kwargs)`` — the dispatcher injects
   ``task_id``/``session_id``/``user_task`` only when the signature accepts them.
2. Always return a JSON string, success and errors alike. Never raise.
3. ``session_id`` is the CALLER's session: the parent's own id on the parent
   side, the child's own id inside a delegated child. That is what makes the
   same tool resolve to different swarm roles with no extra plumbing.

Identity rule: a caller's swarm is ``swarm_of_child(caller)`` when the caller
is a registered child, else ``latest_swarm_for_parent(caller)`` when the
caller is the parent that owns a swarm. Anything else is "no swarm".
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from typing import Any

from . import bus as _bus

logger = logging.getLogger(__name__)

_DB_FILENAME = "swarm_bus.db"


def _db_path() -> str:
    try:
        from plugins.plugin_storage import plugin_data_dir
    except Exception:
        try:
            from hermes_cli.plugin_storage import plugin_data_dir  # type: ignore
        except Exception:
            import os
            from pathlib import Path

            home = os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))
            return str(Path(home) / "plugin-data" / "swarm-bus" / _DB_FILENAME)
    try:
        return str(plugin_data_dir("swarm-bus") / _DB_FILENAME)
    except Exception:
        # A host whose storage auth module is missing must still get a working
        # bus rather than an exception inside every hook.
        import os
        from pathlib import Path

        home = os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))
        return str(Path(home) / "plugin-data" / "swarm-bus" / _DB_FILENAME)


def _scrub(text: str) -> str:
    """Never hand the absolute bus path back to a model.

    An error is actionable when it says what failed; the location of the
    profile's SQLite file is estate-internal detail, not part of the answer.
    """
    out = text or ""
    try:
        path = _db_path()
    except Exception:
        path = ""
    for needle in (path, path.replace("\\", "/") if path else ""):
        if needle:
            out = out.replace(needle, "<bus-db>")
    return out


def _ok(**fields: Any) -> str:
    return json.dumps({"ok": True, **fields})


def _fail(error: str) -> str:
    return json.dumps({"ok": False, "error": _scrub(error)})


def _text(value: Any, field: str, *, limit: int | None = None) -> str:
    """Coerce one tool argument to text at the handler edge.

    A model that passes ``body=123`` or ``to=["all"]`` got no useful answer
    from a 500-style "internal bus error": numbers and booleans are stringified,
    anything structured is refused by name so the model can correct the call.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        value = "true" if value else "false"
    elif isinstance(value, (int, float)):
        value = str(value)
    elif not isinstance(value, str):
        raise ValueError(
            f"{field} must be a string, got {type(value).__name__} — "
            "pass a single plain value"
        )
    return value[:limit] if limit else value


def _int(value: Any, default: int, *, low: int | None = None, high: int | None = None) -> int:
    """An integer argument, clamped — a model that sends ``20`` as a string works."""
    try:
        out = int(value)
    except (TypeError, ValueError):
        out = default
    if low is not None:
        out = max(low, out)
    if high is not None:
        out = min(high, out)
    return out


def _resolve_swarm(conn: Any, caller: str) -> str | None:
    """Caller session -> swarm id, member-first then parent-owned.

    Membership includes idle and sleeping members: a woken lane that posts
    again is still in the room, and so is a worker that answered and went quiet.
    """
    if not caller:
        return None
    swarm = _bus.swarm_of_child(conn, caller, include_idle=True)
    if swarm:
        return swarm
    return _bus.latest_swarm_for_parent(conn, caller)


def _resolve_sender(conn: Any, caller: str) -> tuple[str, str]:
    """Human-readable sender label plus role for a caller session."""
    swarm = _bus.swarm_of_child(conn, caller, include_idle=True)
    if swarm:
        members = _bus.roster(conn, swarm)
        for m in members:
            if m["child_session"] == caller:
                short = _short(caller)
                role = m.get("role") or _bus.kind_of_member(
                    m.get("role") or "", m.get("role_kind")
                )
                return f"{role} {short}", role
    return "primary", "primary"


def _short(session: str, n: int = 8) -> str:
    return session[-n:] if len(session) > n else session


def _iso(ts: Any) -> str | None:
    """Epoch seconds -> UTC ISO string (None stays None)."""
    if not ts:
        return None
    try:
        from datetime import datetime, timezone

        return datetime.fromtimestamp(float(ts), timezone.utc).isoformat(timespec="seconds")
    except Exception:
        return None


# Addressing names are resolved BEFORE any roster match, so "to: primary" can
# never land on a member whose session id happens to end with the same letters.
# `primary` is the room's parent session; `coordinator` is the elected one
# among the primary's children; `all` is an explicit broadcast. Everything else
# is a member name (its lane label) or a session id / suffix.
PRIMARY_ALIASES = frozenset({"primary", "parent", "chat"})
COORDINATOR_ALIASES = frozenset({"coordinator", "lead", "orchestrator"})
BROADCAST_ALIASES = frozenset({"all", "everyone", "broadcast", "*"})


def _matches(conn: Any, swarm: str, ref: str) -> list[dict]:
    """Roster rows a reference names: exact label first, then session/suffix."""
    rows = _bus.roster(conn, swarm)
    low = ref.lower()
    by_name = [m for m in rows if (m.get("role") or "").strip().lower() == low]
    if by_name:
        return by_name
    exact = [m for m in rows if m["child_session"] == ref]
    if exact:
        return exact
    return [m for m in rows if m["child_session"].endswith(ref)]


def _resolve_member(conn: Any, swarm: str, to: str, caller: str = "") -> dict | None:
    """Resolve ``to`` to one live member row, or None for a broadcast.

    Raises ValueError with a sentence the model can act on. Members address
    each other by name; the two name aliases and ``all`` resolve before any
    member match. ONE standing restriction: a worker (depth 2) never addresses
    the primary — escalation goes up through its coordinator.
    """
    to = (to or "").strip()
    if not to:
        return None
    low = to.lower()
    if low in BROADCAST_ALIASES:
        return None
    parent = _bus.parent_session_of(conn, swarm)
    worker = bool(caller) and _bus.member_depth(conn, swarm, caller) == 2
    if low in PRIMARY_ALIASES or (worker and to == parent):
        if worker:
            raise ValueError(_primary_fence(conn, swarm))
        return {"child_session": parent, "role": "primary", "role_kind": "primary",
                "state": "active", "parent_session": None}
    if low in COORDINATOR_ALIASES:
        coord = _bus.coordinator_session(conn, swarm)
        if not coord:
            raise ValueError(
                "no coordinator registered in this room — address a peer by name, "
                "or omit 'to' to broadcast"
            )
        return _bus.member_row(conn, swarm, coord)
    hits = _matches(conn, swarm, to)
    live = [m for m in hits if (m.get("state") or "") != _bus.STATE_RETIRED]
    if not live:
        if hits:
            raise ValueError(
                f"{to!r} is retired — its slot was released; ask the coordinator "
                "to spawn a replacement"
            )
        names = ", ".join(
            f"{m.get('role') or _short(m['child_session'])}"
            for m in _bus.roster(conn, swarm)
            if m.get("state") != _bus.STATE_RETIRED
        ) or "none"
        raise ValueError(
            f"no live member matching {to!r} (live: {names}; 'primary', 'coordinator' "
            "and 'all' resolve before any member name)"
        )
    if len(live) > 1:
        raise ValueError(
            f"{to!r} matches several members ("
            + ", ".join(_short(m["child_session"]) for m in live)
            + ") — use a session id, or rename the lane"
        )
    target = live[0]
    if worker and target["child_session"] == parent:
        raise ValueError(_primary_fence(conn, swarm))
    return target


def _resolve_addressee(conn: Any, swarm: str, to: str, caller: str = "") -> str | None:
    """Session id for ``to`` (None = broadcast), from :func:`_resolve_member`."""
    target = _resolve_member(conn, swarm, to, caller)
    return target["child_session"] if target else None


def _leaf_scope(conn: Any, swarm: str, leaf: str) -> list[str]:
    """Everyone a worker's broadcast may reach: its coordinator and its siblings.

    A worker never reaches the primary — not by name, not by broadcast — so a
    broadcast is expanded into explicit addressees instead of the room-wide
    ``to_child IS NULL`` row. That is why the primary's inbox stays clean no
    matter how chatty the wave is.
    """
    parent = _bus.parent_session_of(conn, swarm)
    coord = _bus.coordinator_session(conn, swarm)
    members = [
        m for m in _bus.roster(conn, swarm) if m.get("state") != _bus.STATE_RETIRED
    ]
    ordered = sorted(members, key=lambda m: 0 if m["child_session"] == coord else 1)
    out = [
        m["child_session"]
        for m in ordered
        if m["child_session"] not in (leaf, parent)
    ]
    return out or ([coord] if coord else [])


def _primary_fence(conn: Any, swarm: str) -> str:
    """The one line a worker sees when it tries to reach the chat itself."""
    coord = _bus.coordinator_session(conn, swarm)
    who = f"your coordinator ({_short(coord)})" if coord else "your coordinator"
    return (
        f"a worker does not address the primary — escalate through {who}, which "
        "reports up: hive_post(kind='need_decision', to='coordinator', …)"
    )


# `@lane` / `@coordinator` / `@all` in the body is the same addressing as
# `to=`, one character shorter. Matched with a boundary so an e-mail address or
# a decorator-looking token is not mistaken for a recipient.
_MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_.:-]{1,64})")


def _mentions(body: str) -> list[str]:
    """Distinct ``@names`` in one body, in the order they were written."""
    out: list[str] = []
    seen: set[str] = set()
    for match in _MENTION_RE.finditer(body or ""):
        name = match.group(1).rstrip(".,;:!?)]")
        key = name.lower()
        if name and key not in seen:
            seen.add(key)
            out.append(name)
    return out


def _mention_targets(conn: Any, swarm: str, body: str, caller: str) -> list[str | None]:
    """Who a body's ``@names`` address, resolved by the same rules as ``to=``.

    Every mention goes through ``_resolve_addressee``, so the aliases, the
    member labels, the session suffixes and the worker fence all apply
    unchanged. A mention that resolves to nobody refuses the whole post: a
    message that silently reached no one is worse than a refused one. If any
    mention is a broadcast, the post is one room-wide row rather than a
    broadcast plus duplicates.
    """
    targets: list[str | None] = []
    for ref in _mentions(body):
        if ref.lower() in BROADCAST_ALIASES:
            resolved = _resolve_addressees(conn, swarm, "all", caller)
        else:
            resolved = [_resolve_addressee(conn, swarm, ref, caller)]
        for session in resolved:
            if session not in targets:
                targets.append(session)
    if None in targets:
        return [None]
    return targets


def _resolve_addressees(conn: Any, swarm: str, to: Any, caller: str = "") -> list[str | None]:
    """Every session one post lands in: ``[None]`` for a room-wide broadcast.

    The worker rule runs FIRST. A worker that omits ``to`` (or says ``all``) is
    not broadcasting to the room — the primary is not in its scope — so its
    message resolves to its coordinator and its sibling workers only.
    """
    raw = _text(to, "to").strip()
    if not caller:
        return [_resolve_addressee(conn, swarm, raw, caller)]
    if _bus.member_depth(conn, swarm, caller) == 2:
        if not raw or raw.lower() in BROADCAST_ALIASES:
            return [session for session in _leaf_scope(conn, swarm, caller)]
    return [_resolve_addressee(conn, swarm, raw, caller)]


def _to_label(conn: Any, swarm: str, to: str | None, explicit: str = "") -> str:
    """Name the addressee for the reply: alias, member label, or short id."""
    if (explicit or "").strip().lower() in BROADCAST_ALIASES:
        return "all"
    if not to:
        return "broadcast"
    parent = _bus.parent_session_of(conn, swarm)
    if to == parent:
        return "primary"
    if to == _bus.coordinator_session(conn, swarm):
        return "coordinator"
    row = _bus.member_row(conn, swarm, to)
    if row and row.get("role"):
        return row["role"]
    return _short(to)


def hive_post(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session (no children registered yet)")
        sender, role = _resolve_sender(conn, session_id)
        kind = _text(args.get("kind"), "kind").strip()
        subject = _text(args.get("subject"), "subject", limit=_bus.MAX_SUBJECT)
        body = _text(args.get("body"), "body")
        explicit_to = _text(args.get("to"), "to").strip()
        mentioned: list[str] = []
        if explicit_to:
            targets = _resolve_addressees(conn, swarm, explicit_to, session_id)
        else:
            targets = _resolve_addressees(conn, swarm, "", session_id)
            mentioned = _mentions(body)
            if mentioned:
                targets = _mention_targets(conn, swarm, body, session_id)
        if kind == "steer" and (not explicit_to or len(targets) != 1 or targets[0] is None):
            return _fail(
                "a steer goes to one member: pass to='<lane>' (or its session). A "
                "broadcast steer would interrupt a whole room at once"
            )
        ids = [
            _bus.post(
                conn,
                swarm,
                sender,
                role,
                kind,
                subject,
                body,
                target,
                sender_session=session_id,
                channel=_bus.normalise_channel(args.get("channel")),
            )
            for target in targets
        ]
        if len(targets) == 1:
            return _ok(
                message_id=ids[0],
                swarm_id=swarm,
                to=targets[0],
                to_label=_to_label(conn, swarm, targets[0], explicit_to),
                **({"mentions": mentioned} if mentioned else {}),
            )
        if mentioned and None not in targets:
            return _ok(
                message_id=ids[0],
                message_ids=ids,
                swarm_id=swarm,
                to=None,
                to_sessions=targets,
                mentions=mentioned,
                to_label=", ".join(
                    _to_label(conn, swarm, session, "") for session in targets
                ),
                note=(
                    "Routed by the @mentions in the body: one row per addressee, in "
                    "one transaction. 'to' would have overridden them."
                ),
            )
        return _ok(
            message_id=ids[0],
            message_ids=ids,
            swarm_id=swarm,
            to=None,
            to_sessions=targets,
            to_label="your coordinator and the other workers",
            note=(
                "A worker does not broadcast to the room: this went to your coordinator "
                "and your sibling workers only — the primary is not in a worker's scope."
            ),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_post failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_inbox(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        limit = args.get("limit", 20)
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 20
        channel = _text(args.get("channel"), "channel")
        result = _bus.inbox(conn, swarm, session_id, limit, channel=channel)
        result["swarm_id"] = swarm
        if channel:
            result["channel"] = _bus.normalise_channel(channel)
        return _ok(**result)
    except Exception as exc:
        logger.warning("hive_inbox failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_read(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Read the board without consuming mail: cursor-free, pageable, searchable.

    ``hive_inbox`` is the mailbox — it advances the caller's cursor and shows
    only what is addressed to it. This is the board: room-wide, ordered by
    ``seq``, and it writes nothing, so an agent can re-read the room as often as
    it likes without eating anybody's mail. Page with ``next_since`` (or
    ``before``); narrow with ``query``; ``full=False`` still returns whole
    bodies, because a reader that has to fetch twice has not been helped.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        query = _text(args.get("query") or args.get("search"), "query")[:200]
        before = args.get("before")
        kind = _caller_kind(conn, swarm, session_id)
        wants_all = bool(args.get("all"))
        if wants_all and kind not in (_bus.ROLE_PRIMARY, _bus.ROLE_COORDINATOR):
            return _fail(
                "all=true is the room-wide board, and only the primary or the coordinator "
                "owns the room — a worker reads what is addressed to it (and its own posts). "
                "Call hive_read() without all for your mailbox view."
            )
        scope = "" if wants_all else session_id
        window = _bus.read_window(
            conn,
            swarm,
            since=_int(args.get("since"), 0, low=0),
            limit=_int(args.get("limit"), 50, low=1, high=200),
            query=query.strip(),
            before=_int(before, 0, low=0) or None,
            channel=_text(args.get("channel"), "channel"),
            scope_session=scope,
        )
        window["swarm_id"] = swarm
        window["viewer"] = _viewer_info(conn, swarm, session_id)
        window["closed"] = bool(_bus.room_closed(conn, swarm))
        window["scope"] = "room" if wants_all else "mailbox"
        window["note"] = (
            "cursor-free: nothing here was marked read. hive_inbox is the mailbox; "
            "this is the board — scoped to what you may see unless the caller owns "
            "the room and asked for all=true."
        )
        return _ok(**window)
    except Exception as exc:
        logger.warning("hive_read failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_close(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Close the wave: stamp the room done so 'finished' stops being inferred.

    Allowed to the primary and to its coordinator — the two ranks that own a
    wave. Closing does not delete anything and does not block a post-mortem
    post, but it refuses new registrations and stops the wake-ups: no member is
    pulled back into a wave that is over. Idempotent; the first stamp wins.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        kind = _caller_kind(conn, swarm, session_id)
        if kind not in (_bus.ROLE_PRIMARY, _bus.ROLE_COORDINATOR):
            return _fail(
                "only the primary or the coordinator closes a wave — a worker reports "
                "hive_post(kind='task_done', to='coordinator') and lets it decide"
            )
        reason = _text(args.get("reason"), "reason")
        force = bool(args.get("force"))
        blockers = _bus.wave_blockers(conn, swarm)
        if not blockers["ok"] and not force:
            parts = []
            if blockers["open"]:
                parts.append(
                    "still open: "
                    + ", ".join(f"step {s['id']} ({s['role']}, {s['status']})" for s in blockers["open"][:6])
                )
            if blockers["unsupported"]:
                parts.append(
                    "done without what their gate asked for: "
                    + "; ".join(
                        f"step {s['id']} ({s['role']}) — {s.get('need') or s.get('gate') or 'no evidence'}"
                        for s in blockers["unsupported"][:4]
                    )
                )
            return _fail(
                "close is refused while the wave is unfinished — " + "; ".join(parts)
                + ". Move each step with hive_step (complete, fail or skip), or pass force=true "
                "to close anyway (the board will say the wave was closed unfinished)."
            )
        gate = _bus.verdict_gate(conn, swarm)
        if not gate["ok"] and not force:
            return _fail(
                "close is refused while 'done' is not verified: "
                + gate["reason"]
                + ". Ask a member that did not do the work for `hive_post(kind='verdict', "
                "subject='PASS', body='of=<seq> …')`, or pass force=true to close "
                "unverified (the board will say so)."
            )
        sender, sender_role = _resolve_sender(conn, session_id)
        out = _bus.close_room(conn, swarm, sender)
        if not out["already"]:
            _bus.post(
                conn,
                swarm,
                sender,
                sender_role,
                "progress",
                "wave closed",
                f"{sender} closed the wave."
                + (f" Reason: {reason}" if reason else "")
                + ("" if gate["ok"] else " Closed WITHOUT verification (force=true)."),
                None,
                sender_session=session_id,
            )
        try:
            left = int(sum((_bus.unread_map(conn, swarm) or {}).values()))
        except Exception:
            left = 0
        digest = _bus.closure_digest(conn, swarm, sender)
        return _ok(
            swarm_id=swarm,
            closed=True,
            already=bool(out["already"]),
            closed_at=_iso(out["closed_ts"]),
            closed_by=out["closed_by"],
            run_status="closed",
            unread_at_close=left,
            verified=bool(gate["ok"]),
            verdicts=gate["verifiers"],
            failed_verdicts=gate["failed"],
            unverified=gate["unverified"],
            handoff_key="handoff",
            digest=digest["text"],
            budget=_bus.budget(conn, swarm),
            note=(
                "The wave is closed: no member will be woken again and a new "
                "registration is refused. The digest above is also note 'handoff' "
                "on the board — summarise from it instead of re-reading the room."
            ),
        )
    except Exception as exc:
        logger.warning("hive_close failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_board(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        action = _text(args.get("action"), "action").strip().lower()
        if action == "set":
            key = _text(args.get("key"), "key")
            value = args.get("value")
            if value is None:
                return _fail("value is required for set")
            sender, _ = _resolve_sender(conn, session_id)
            _bus.note_set(conn, swarm, key, _text(value, "value"), sender)
            return _ok(swarm_id=swarm, key=key.strip())
        if action == "get":
            key = _text(args.get("key"), "key")
            note = _bus.note_get(conn, swarm, key)
            if note is None:
                return _fail(f"no note {key.strip()!r} in this swarm")
            return _ok(swarm_id=swarm, **note)
        if action == "list":
            return _ok(swarm_id=swarm, notes=_bus.note_list(conn, swarm))
        return _fail("action must be one of: set, get, list")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_board failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_claim(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        action = _text(args.get("action"), "action").strip().lower()
        if action == "list":
            return _ok(swarm_id=swarm, claims=_bus.open_claims(conn, swarm))
        sender, _ = _resolve_sender(conn, session_id)
        # The claim key is the holder's session, not its label: a rename must
        # not orphan a claim (the label is rendered from the roster instead).
        holder = session_id or sender
        item = _text(args.get("item"), "item")
        if action == "claim":
            ttl = args.get("ttl", _bus.DEFAULT_CLAIM_TTL)
            try:
                ttl = int(ttl)
            except (TypeError, ValueError):
                ttl = _bus.DEFAULT_CLAIM_TTL
            result = _bus.claim(conn, swarm, item, holder, ttl)
            result["swarm_id"] = swarm
            if result.get("ok"):
                result["holder_label"] = _holder_label(conn, swarm, holder)
                return _ok(**result)
            # A refusal the caller cannot act on is a trap: say who holds it and what to do.
            holder = _holder_label(conn, swarm, result.get("held_by") or "")
            result["held_by_label"] = holder
            result["hint"] = (
                "%s holds this claim for about %s more seconds — wait for the release, work a "
                "different item, or escalate to your coordinator; do not write to it"
                % (holder or "another member", result.get("expires_in"))
            )
            return json.dumps(result)
        if action == "release":
            result = _bus.release(conn, swarm, item, holder)
            result["swarm_id"] = swarm
            return _ok(**result) if result.get("ok") else json.dumps({**result, "swarm_id": swarm})
        return _fail("action must be one of: claim, release, list")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_claim failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_release(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Release a claim you hold — the name agents reach for first.

    Identical to hive_claim(action="release"); the alias exists so a caller does not have to know
    the action form, and accepts item/resource/key because the word used in instructions varies.
    """
    item = args.get("item") or args.get("resource") or args.get("key") or ""
    return hive_claim({"action": "release", "item": item}, session_id=session_id, task_id=task_id)


def hive_status(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        ref = _text(args.get("ref"), "ref").strip()
        if ref:
            swarm = _bus.resolve_swarm_ref(conn, ref)
            if not swarm:
                return _fail(f"no swarm matches {ref!r}")
            # A ref names a room, it does not open it: only that room's parent
            # or one of its members may read it. (An empty caller is the
            # owner-facing /swarm command, which has no child identity.)
            if (
                session_id
                and session_id != _bus.parent_session_of(conn, swarm)
                and _bus.member_row(conn, swarm, session_id) is None
            ):
                return _fail(
                    "that room is not yours — hive_status(ref=…) shows a room to its "
                    "primary and its members only; call hive_status() for your own room"
                )
        else:
            swarm = _resolve_swarm(conn, session_id)
            if not swarm:
                return _fail("no active swarm for this session")
        short_sessions = {}
        for m in _bus.roster(conn, swarm):
            sid = m["child_session"]
            short_sessions[sid] = _short(sid)
        result = _bus.status(conn, swarm)
        for m in result["roster"]:
            m["child"] = short_sessions.get(m["child_session"], m["child_session"])
        for slot in result["slots"]:
            sid = slot.get("child_session")
            slot["child"] = short_sessions.get(sid, _short(sid)) if sid else None
        # The tree is what a reader needs first: who is the primary, who runs the
        # wave, which specialists are behind that coordinator (and how much each
        # still has unread). Short ids here too, so it can be quoted in chat.
        tree = result.get("tree") or {}
        for node in (tree.get("coordinator"), *(tree.get("specialists") or [])):
            if node:
                node["child"] = short_sessions.get(node["session"], _short(node["session"]))
        if tree.get("primary"):
            tree["primary"]["child"] = _short(tree["primary"]["session"])
        result["viewer"] = _viewer_info(conn, swarm, session_id)
        parent = result.get("parent_session") or swarm
        result["parent"] = _short(parent)
        return _ok(**result)
    except Exception as exc:
        logger.warning("hive_status failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ── registration: the primary starts a wave, peers may add one leaf ─────────

DELEGATE_CONTEXT_MAX = 1400

_COORDINATOR_CONTEXT = """You are the COORDINATOR on swarm `{swarm}`{lane} — the primary (the chat) spawned you and only you. You own the wave: it plans nothing itself and spawns nothing but you.
Goal: {goal}

1. `hive_status()` ONCE: budget (1 coordinator + {workers_max} workers = {children_max}), who is live, claims, board keys.
2. Plan the lanes yourself: `hive_register(role="worker", name=<lane>, goal=...)`, then one `delegate_task` per lane with its `delegate_context` pasted unchanged. Pass `toolsets=["swarm-bus"]`: that is the coordination surface (post, inbox, read, claim, release, status, members, trace, diff, board). Management tools sit in `swarm-manage`, which you hold and a leaf does not — a worker that needs one asks you. Do the hardest slice yourself.
3. Workers are your children and siblings of each other. They cannot address the primary: every escalation reaches you first, and only you write up.
4. `hive_claim` before a shared write; `hive_board set` for what must outlive a turn.
5. Close: ONE `hive_post(kind="task_done", to="primary", body=<evidence>)`; `need_decision` to `primary` only for a choice the human must make.
6. You may `hive_retire`/`hive_wake` your workers; register only while `budget.free` > 0.
{lease}
{brief}"""

_SPECIALIST_CONTEXT = """You are a SPECIALIST PEER on swarm `{swarm}` (slot {slot_id}{lane}), spawned directly by the primary because it chose to run this wave without a coordinator. You are a peer of the other specialists.
Goal: {goal}

1. `hive_status()` ONCE: peers, budget, open claims, board keys.
2. `hive_claim` action=claim before a shared write or task unit; release it when done.
3. Address a peer by name (`to="backend"`), the primary as `primary`, `all` to broadcast. Post `finding` for what a peer needs (subject <=140 chars).
4. You do not spawn: delegation is the coordinator's job, and this wave has none.
5. Before you finish: `hive_post(kind="task_done", to="primary", subject=..., body=<what landed>)`. Blocked on a choice: `need_decision` to `primary`.
{lease}
{brief}"""

_LEAF_CONTEXT = """You are a WORKER on swarm `{swarm}` (slot {slot_id}{lane}), spawned by the coordinator `{parent}`. You are a sibling of the other workers, not of the primary.
Goal: {goal}

1. `hive_status()` ONCE, for the room and its claims. You were spawned with `toolsets=["swarm-bus"]`: post, inbox, read, claim, release, status, members, trace, diff, board. Management (`hive_register`, `hive_retire`, `hive_close`, `hive_wake`, `hive_plan`, `hive_kill`, `hive_rename`) belongs to the coordinator — ask it instead of acting on its behalf.
2. Mail the coordinator (`to="coordinator"`) or a sibling worker by name. **Never the primary**: the chat is silent in this wave and every escalation goes through the coordinator, which reports up.
3. `hive_claim` before a shared write; release it when done.
4. `task_done` to the coordinator before you finish, with evidence; `need_decision` to the coordinator when a choice blocks you, and keep working meanwhile.
Never call `hive_register` or `delegate_task`: you are the bottom rank (depth 2).
{brief}"""


def _delegate_context(swarm: str, slot: dict, kind: str, parent: str = "") -> str:
    """A ready-to-paste delegate_task context block for one pending slot."""
    brief = (slot.get("brief") or "").strip()
    label = (slot.get("role") or "").strip()
    lane = f" (lane `{label}`)" if label and label != kind else ""
    if kind == _bus.ROLE_COORDINATOR:
        template = _COORDINATOR_CONTEXT
    elif kind == _bus.ROLE_LEAF:
        template = _LEAF_CONTEXT
    else:
        template = _SPECIALIST_CONTEXT
    text = template.format(
        swarm=swarm,
        slot_id=slot.get("slot_id"),
        lane=lane,
        goal=slot.get("goal") or "(as briefed)",
        parent=_short(parent) if parent else "your coordinator",
        children_max=_bus.CHILDREN_MAX,
        workers_max=_bus.WORKERS_MAX,
        lease=(
            "You are the elected coordinator for this room; you plan, spawn and close the wave."
            if kind == _bus.ROLE_COORDINATOR
            else ""
        ),
        brief=("\nBrief:\n" + brief) if brief else "",
    )
    return text[:DELEGATE_CONTEXT_MAX]


def _viewer_info(conn: Any, swarm: str, session_id: str) -> dict:
    """Who is reading: role, label, lifecycle state, depth and unread count."""
    parent = _bus.parent_session_of(conn, swarm)
    coord = _bus.coordinator_session(conn, swarm)
    is_primary = bool(session_id) and session_id == parent
    kind = "primary" if is_primary else ""
    label = "primary" if is_primary else ""
    state = _bus.STATE_ACTIVE
    depth = 0 if is_primary else -1
    if not kind and session_id:
        row = _bus.member_row(conn, swarm, session_id)
        if row:
            kind = _bus.kind_of_member(row.get("role") or "", row.get("role_kind"))
            label = row.get("role") or kind
            state = row.get("state") or _bus.STATE_ACTIVE
            depth = _bus.member_depth(conn, swarm, session_id)
        elif session_id == coord:
            kind, label = _bus.ROLE_COORDINATOR, _bus.ROLE_COORDINATOR
    try:
        unread = _bus.unread_count(conn, swarm, session_id) if session_id else 0
    except Exception:
        unread = 0
    cursors = _bus.cursor_map(conn, swarm)
    return {
        "session": session_id,
        "child": _short(session_id) if session_id else None,
        "label": label or ("specialist" if session_id else "unknown"),
        "role": kind or ("specialist" if session_id else ""),
        "state": state,
        "depth": depth,
        "is_primary": is_primary,
        "is_coordinator": bool(session_id) and session_id == coord,
        "unread": int(unread),
        "last_read": int(cursors.get(session_id, 0)),
    }


def _caller_kind(conn: Any, swarm: str, session_id: str) -> str:
    """Topology role of a tool caller inside ONE room.

    ``primary`` for the room's parent, the member's canonical kind otherwise,
    and ``''`` when the session is not part of this room at all. Every rank
    decision (register, retire, wake) reads the rank from here and nowhere
    else, so the three tools cannot disagree about who may act.
    """
    if not session_id:
        return ""
    if session_id == _bus.parent_session_of(conn, swarm):
        return _bus.ROLE_PRIMARY
    return _bus.role_of(conn, swarm, session_id)


def _caller_depth(conn: Any, swarm: str, session_id: str) -> int:
    """0 primary, 1 peer of the primary, 2 leaf, -1 not a member of this room."""
    if not swarm or not session_id:
        return -1
    return _bus.member_depth(conn, swarm, session_id)


def _may_manage(
    conn: Any, swarm: str, caller: str, target: str, *, verb: str = "retire or wake"
) -> tuple[bool, str]:
    """The retire/wake authority matrix, in one place.

    primary → anyone; coordinator → its workers (the depth-2 lanes); a
    depth-1 specialist → only the members it spawned (normally none); a worker
    → nobody. Without this a worker could retire its own coordinator, and a
    peer could wake a lane it has no claim on.
    """
    kind = _caller_kind(conn, swarm, caller)
    target_kind = _caller_kind(conn, swarm, target)
    target_depth = _caller_depth(conn, swarm, target)
    if kind == _bus.ROLE_PRIMARY:
        return True, ""
    if kind == _bus.ROLE_COORDINATOR:
        if target_kind == _bus.ROLE_LEAF or target_depth == 2:
            return True, ""
        return False, (
            "a coordinator manages its workers — ask the primary about that member "
            f"(it is {target_kind or 'not in this room'})"
        )
    if kind == _bus.ROLE_SPECIALIST:
        row = _bus.member_row(conn, swarm, target) or {}
        if target_depth == 2 and row.get("parent_session") == caller:
            return True, ""
        return False, (
            "a specialist manages only the members it spawned — ask the coordinator "
            "or the primary for anything else"
        )
    if kind == _bus.ROLE_LEAF:
        return False, (
            f"a worker cannot {verb} anyone — report up to its coordinator, which "
            "owns the wave"
        )
    return False, "only a member of this room can retire or wake a member"


def _retired_row(conn: Any, session_id: str) -> dict | None:
    """A retired roster row for this session in any room (a slot it no longer holds)."""
    if not session_id:
        return None
    row = conn.execute(
        "SELECT swarm_id, child_session FROM roster WHERE child_session=? AND state='retired'"
        " ORDER BY started_ts DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    return dict(row) if row else None


def hive_register(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Hold a pending member slot and hand back the delegate_task context.

    Two placements only: the primary registers its coordinator (or a specialist
    when it deliberately skips one), and the coordinator registers workers. A
    worker is refused: delegation depth is 2.

    The caller must already be in a room — either the session that owns it or a
    member of it. A session with no room is refused by name instead of quietly
    becoming the primary of a brand-new one. Nothing is spawned here.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        role = _text(args.get("role"), "role").strip()
        goal = _text(args.get("goal"), "goal").strip()
        # Fan-out: n siblings in one call, each with its own context block. Fork:
        # copy another lane's brief/goal/channels, so a peer can be cloned
        # without pasting the same paragraph n times.
        count = _int(args.get("n"), 1, low=1, high=max(1, _bus.WORKERS_MAX))
        fork_from = _text(args.get("fork_from"), "fork_from").strip()
        if not role:
            return _fail("role is required (coordinator, worker, leaf, or a lane label)")
        if not goal and not fork_from:
            return _fail("goal is required (what the child must accomplish)")
        if _bus.role_kind(role) == _bus.ROLE_PRIMARY:
            return _fail(
                "primary is this room's parent session — it cannot be registered as a member"
            )
        if _retired_row(conn, session_id):
            return _fail(
                "this session was retired from its room — start a new wave from the "
                "primary instead of registering members"
            )
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            # The documented first step is the primary registering its coordinator, and at that
            # moment nothing has spawned, so no room exists. Open it here instead of forcing the
            # caller to spawn a throwaway child first (which used to make the coordinator the
            # child's job and left delegate_context unused).
            if _bus.role_kind(role) == _bus.ROLE_COORDINATOR:
                swarm = _bus.ensure_swarm(conn, session_id)
            else:
                return _fail(
                    "no swarm room for this session — a room is opened by the primary registering "
                    "a coordinator, by its first delegate_task (the subagent_start hook), or by "
                    "/swarm in the chat; nothing was registered"
                )
        if not _caller_kind(conn, swarm, session_id):
            return _fail(
                "this session is not a member of that room — only the room's primary or "
                "one of its members can register a child"
            )
        if _bus.room_closed(conn, swarm):
            return _fail(
                "this wave is closed — a closed room refuses new members; start a new "
                "wave from the primary (/swarm or a fresh chat)"
            )
        # A stale plan must not block a new one: age pending slots (and failed
        # members past their grace window) BEFORE the coordinator election reads
        # them, or one unspawned coordinator slot bricks the room forever.
        _bus.sweep_lifecycle(conn, swarm)
        depth = _caller_depth(conn, swarm, session_id)
        if depth >= _bus.DEPTH_LIMIT:
            return _fail(
                "a member cannot register members — delegation depth is 2 "
                "(primary → coordinator → workers)"
            )
        bud = _bus.budget(conn, swarm)
        if bud["free"] <= 0:
            return _fail(
                f"no free child slot: {bud['active']} live + {bud['pending']} planned of "
                f"{bud['children_max']} — wake or retire a member (hive_wake / hive_retire) "
                "before registering another"
            )
        if count > 1 and _bus.role_kind(role) == _bus.ROLE_COORDINATOR:
            return _fail("one coordinator per room — n>1 is for worker lanes, not coordinators")
        if count > bud["free"]:
            return _fail(
                f"n={count} needs {count} free slots and the room has {bud['free']} of "
                f"{bud['children_max']} — register fewer, or retire a lane first"
            )
        kind_in = _bus.role_kind(role)
        child_kind = _caller_kind(conn, swarm, session_id)
        if depth == 1:
            # Only the coordinator spawns. A worker is one rank down whatever it
            # was called: the lineage decides the role, not the label typed.
            if child_kind != _bus.ROLE_COORDINATOR:
                return _fail(
                    "only the coordinator spawns workers — a specialist works its own "
                    "slice; ask the primary to add a coordinator for a wider wave"
                )
            kind = _bus.ROLE_LEAF
        else:
            coord = _bus.coordinator_session(conn, swarm)
            if kind_in == _bus.ROLE_COORDINATOR:
                if coord or _bus.coordinator_pending(conn, swarm):
                    who = f" ({_short(coord)})" if coord else " (slot held)"
                    return _fail(f"a coordinator is already registered{who} — one per room")
                kind = _bus.ROLE_COORDINATOR
            elif kind_in == _bus.ROLE_LEAF:
                return _fail(
                    "the primary does not spawn workers — spawn the coordinator "
                    "(role='coordinator') and let it spawn its own lanes"
                )
            elif kind_in == _bus.ROLE_SPECIALIST:
                kind = _bus.ROLE_SPECIALIST
            elif not coord and not _bus.coordinator_pending(conn, swarm):
                # The first lane the primary plans IS the coordinator: one member
                # has to own the plan, the spawns and the close.
                kind = _bus.ROLE_COORDINATOR
            else:
                kind = _bus.ROLE_SPECIALIST
        lane = _text(args.get("name"), "name").strip() or (role if not kind_in else kind)
        brief = _text(args.get("brief"), "brief", limit=_bus.MAX_SLOT_BRIEF)
        channels = args.get("channels")
        if fork_from:
            src_goal, src_row = _fork_source(conn, swarm, fork_from)
            goal = goal or src_goal
            if not brief and src_row:
                brief = src_row["brief"] or ""
            if channels in (None, "") and src_row:
                channels = src_row["channels"] or "*"
            if not goal:
                return _fail(f"{fork_from!r} has no goal on record to fork from — pass goal")
        slots: list[dict] = []
        for index in range(count):
            slot_name = lane if index == 0 else f"{lane}-{index + 1}"
            slot = _bus.register_slot(conn, swarm, slot_name, goal, brief, kind, channels=channels)
            slots.append({**slot, "name": slot_name, "delegate_context": _delegate_context(swarm, slot, kind, parent=session_id)})
        parent = _bus.parent_session_of(conn, swarm)
        bud = _bus.budget(conn, swarm)
        first = slots[0]
        common = dict(
            swarm_id=swarm,
            you_are=kind,
            parent=parent if depth == 0 else session_id,
            budget=bud,
            delegate_context=first["delegate_context"],
        )
        one = (
            "Slot held, nothing spawned. Call delegate_task with delegate_context as the "
            "child's context; the child claims this slot on subagent_start."
        )
        if count == 1:
            return _ok(**{**first, **common}, note=one)
        return _ok(
            **common,
            count=count,
            contexts=slots,
            note=(
                f"{count} slots held, nothing spawned: one delegate_task per context block, "
                "each with toolsets=['swarm-bus']. They are siblings — give each its own item."
            ),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_register failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _fork_source(conn: Any, swarm: str, ref: str) -> tuple[str, dict | None]:
    """The goal and planned brief/channels a fork copies.

    A lane may be a live member or still only a planned slot — forking a plan is
    the common case (fan out before spawning anything), so both are resolved.
    """
    ref = (ref or "").strip()
    try:
        member = _target_member(conn, swarm, ref)
        sid = member["child_session"]
        row = conn.execute(
            "SELECT brief, channels FROM slots WHERE swarm_id=? AND child_session=?"
            " ORDER BY slot_id DESC LIMIT 1",
            (swarm, sid),
        ).fetchone()
        return member.get("goal") or "", (dict(row) if row else None)
    except ValueError:
        row = conn.execute(
            "SELECT brief, channels, goal FROM slots WHERE swarm_id=?"
            " AND (lower(role)=lower(?) OR child_session=?)"
            " ORDER BY slot_id DESC LIMIT 1",
            (swarm, ref, ref),
        ).fetchone()
        if row is None:
            raise ValueError(f"no lane or planned slot matching {ref!r} to fork from")
        return row["goal"] or "", {"brief": row["brief"], "channels": row["channels"]}


def _member_status(raw: str) -> str:
    return _bus.member_status(raw)


def hive_members(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Roster + plan: state, subagent id, last-seen age, and who is only planned."""
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        st = _bus.status(conn, swarm)
        # A reader may ask for the whole plan, but the payload stays bounded: a
        # 306-slot plan is 1.26 MB of tool result, which crowds out the work.
        plan = _bus.slots(conn, swarm)
        members = []
        for m in st["roster"]:
            sid = m["child_session"]
            members.append(
                {
                    "session": sid,
                    "child": _short(sid),
                    "role": m.get("role") or "specialist",
                    "role_kind": m.get("role_kind") or _bus.kind_of_member(
                        m.get("role") or "", m.get("role_kind")
                    ),
                    "state": m.get("state") or _bus.STATE_ACTIVE,
                    "status": _member_status(m.get("status") or ""),
                    "status_raw": m.get("status") or "",
                    "subagent_id": m.get("subagent_id") or "",
                    "parent": m.get("parent_session") or None,
                    "depth": m.get("depth", 1),
                    "goal": m.get("goal") or "",
                    "unread": m.get("unread", 0),
                    "last_seen": _iso(m.get("last_seen_ts")),
                    "last_seen_s": m.get("last_seen_s"),
                    "last_seen_ts": m.get("last_seen_ts"),
                    "started_ts": m.get("started_ts"),
                    "stopped_ts": m.get("stopped_ts"),
                    "wakeable": bool(m.get("subagent_id"))
                    and (m.get("state") or "") != _bus.STATE_RETIRED,
                    "summary": m.get("summary"),
                }
            )
        pending_all = [s for s in plan if s["status"] == "pending"]
        pending = [
            {
                "slot_id": s["slot_id"],
                "role": s["role"],
                "goal": s["goal"],
                "status": s["status"],
                "age_s": s.get("age_s"),
            }
            for s in pending_all[: _bus.SLOT_CAP]
        ]
        counts = {
            "members": len(members),
            "active": len([m for m in members if m["state"] == _bus.STATE_ACTIVE]),
            "idle": len([m for m in members if m["state"] == _bus.STATE_IDLE]),
            "sleeping": len([m for m in members if m["state"] == _bus.STATE_SLEEPING]),
            "retired": len([m for m in members if m["state"] == _bus.STATE_RETIRED]),
            "done": len([m for m in members if m["status"] == "done"]),
            "departed": len([m for m in members if m["status"] == "departed"]),
            "pending": len(pending_all),
            "slots": len(plan),
            "unread": sum(int(m.get("unread") or 0) for m in members),
        }
        # One list with the whole plan: real sessions carry their state, and a
        # slot that never got a child shows up as a pending member with no
        # session. ``members`` stays strictly joinable rows for the board.
        roster_view = members + [
            {
                "session": None,
                "child": None,
                "role": p["role"],
                "state": "pending",
                "status": "pending",
                "status_raw": "pending",
                "subagent_id": "",
                "parent": None,
                "depth": None,
                "goal": p["goal"],
                "unread": 0,
                "last_seen": None,
                "last_seen_s": None,
                "last_seen_ts": None,
                "started_ts": None,
                "stopped_ts": None,
                "wakeable": False,
                "summary": None,
                "slot_id": p["slot_id"],
            }
            for p in pending
        ]
        return _ok(
            swarm_id=swarm,
            viewer=_viewer_info(conn, swarm, session_id),
            budget=st.get("budget") or _bus.budget(conn, swarm),
            members=members,
            pending=pending,
            roster=roster_view,
            slots=plan[: _bus.SLOT_CAP],
            slots_total=len(plan),
            counts=counts,
            head_seq=st.get("head_seq", 0),
        )
    except Exception as exc:
        logger.warning("hive_members failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ── sleep / wake / retire: a finished peer is a kept slot, not a grave ──────


def _target_member(conn: Any, swarm: str, ref: str) -> dict:
    """Resolve a member for retire/wake, refusing the primary by name."""
    ref = (ref or "").strip()
    if not ref:
        raise ValueError("member is required (a lane name or a session id)")
    parent = _bus.parent_session_of(conn, swarm)
    if ref.lower() in PRIMARY_ALIASES or ref == parent:
        raise ValueError(
            "the primary is the room's parent session — it is not a child, so it cannot "
            "be woken, stopped or retired"
        )
    hits = _matches(conn, swarm, ref)
    if not hits:
        names = ", ".join(
            f"{m.get('role') or _short(m['child_session'])}" for m in _bus.roster(conn, swarm)
        ) or "none"
        raise ValueError(f"no member matching {ref!r} in this swarm (members: {names})")
    if len(hits) > 1:
        raise ValueError(
            f"{ref!r} matches several members ("
            + ", ".join(_short(m["child_session"]) for m in hits)
            + ") — use a session id"
        )
    return hits[0]


def _label(m: dict) -> str:
    return (m.get("role") or "").strip() or _short(m["child_session"])


def _claim_holders(member: dict) -> tuple[str, ...]:
    """The claim key this member holds: its session id.

    It used to be ``"<lane> <last8>"``, which a rename silently invalidated.
    """
    sid = member.get("child_session") or ""
    return (sid,) if sid else ()


def _holder_label(conn: Any, swarm: str, holder: str) -> str:
    """Render a claim holder (a session id) as its lane label, for a human."""
    if not holder:
        return ""
    for m in _bus.roster(conn, swarm):
        if m["child_session"] == holder:
            return (m.get("role") or "").strip() or _short(holder)
    return _short(holder)


_SLOT_REF = re.compile(r"^(?:slot|slot_id|#)\s*:?\s*(\d+)$", re.IGNORECASE)


def _slot_ref(raw: str) -> int | None:
    """``slot:7`` / ``slot 7`` / ``slot_id=7`` / ``#7`` -> 7; anything else -> None."""
    match = _SLOT_REF.match((raw or "").strip())
    return int(match.group(1)) if match else None


def _retire_slot(conn: Any, swarm: str, session_id: str, slot_id: int, reason: str = "") -> str:
    """Cancel a planned member that was never spawned (``hive_retire member=slot:7``).

    An unspawned coordinator slot otherwise holds the election forever: nothing
    else can register a coordinator and nothing could cancel the plan.
    """
    row = conn.execute(
        "SELECT slot_id, role, role_kind, status FROM slots WHERE swarm_id=? AND slot_id=?",
        (swarm, slot_id),
    ).fetchone()
    if row is None:
        return _fail(f"no slot {slot_id} in this room")
    kind = _caller_kind(conn, swarm, session_id)
    own_leaf = kind == _bus.ROLE_SPECIALIST and (row["role_kind"] or "") == _bus.ROLE_LEAF
    if kind not in (_bus.ROLE_PRIMARY, _bus.ROLE_COORDINATOR) and not own_leaf:
        return _fail(
            "only the primary or the coordinator can cancel a planned slot "
            "(a specialist may cancel the leaf slot it planned)"
        )
    if row["status"] != "pending":
        return _fail(
            f"slot {slot_id} is {row['status']}, not pending — retire the member by name "
            f"({row['role']!r}) instead"
        )
    out = _bus.cancel_slot(conn, swarm, slot_id) or {}
    _bus.post(
        conn,
        swarm,
        *_resolve_sender(conn, session_id),
        "progress",
        f"slot {slot_id} cancelled",
        f"Planned {row['role']} (slot {slot_id}) was cancelled before it spawned"
        + (f": {reason}" if reason else "."),
        None,
        sender_session=session_id,
    )
    return _ok(
        swarm_id=swarm,
        label=row["role"],
        state="departed",
        budget=_bus.budget(conn, swarm),
        **out,
    )


def hive_retire(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Release a member's slot for good — or cancel a slot that never spawned.

    Authority is the room's rank matrix (``_may_manage``): the primary retires
    anyone, the coordinator its workers, a specialist only what it spawned,
    a worker nobody.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        ref = _text(args.get("member") or args.get("name"), "member").strip()
        reason = _text(args.get("reason"), "reason")
        # Age the plan before acting on it: an expired pending slot or a failed
        # member past its grace window should not need an explicit retire.
        _bus.sweep_lifecycle(conn, swarm)
        slot_id = _slot_ref(ref)
        if slot_id is not None:
            return _retire_slot(conn, swarm, session_id, slot_id, reason)
        member = _target_member(conn, swarm, ref)
        allowed, why = _may_manage(conn, swarm, session_id, member["child_session"])
        if not allowed:
            return _fail(why)
        if (member.get("state") or "") == _bus.STATE_RETIRED:
            return _ok(
                swarm_id=swarm,
                member=member["child_session"],
                label=_label(member),
                state=_bus.STATE_RETIRED,
                already=True,
                budget=_bus.budget(conn, swarm),
            )
        sender, sender_role = _resolve_sender(conn, session_id)
        _bus.retire_member(
            conn,
            swarm,
            member["child_session"],
            reason,
            holders=_claim_holders(member),
        )
        _bus.finish_slot(conn, swarm, member["child_session"], "departed")
        label = _label(member)
        _bus.post(
            conn,
            swarm,
            sender,
            sender_role,
            "progress",
            f"{label} retired",
            f"{label} was retired from the wave by {sender}; its slot is free."
            + (f" Reason: {reason}" if reason else ""),
            None,
            sender_session=session_id,
        )
        return _ok(
            swarm_id=swarm,
            member=member["child_session"],
            label=label,
            state=_bus.STATE_RETIRED,
            budget=_bus.budget(conn, swarm),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_retire failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_wake(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Return the exact delegate_task(continue) call that resumes a member.

    It never spawns and never resumes anything itself: the plugin has no
    delegate tool, so it hands the caller the one call to make. A member with
    no recorded subagent id cannot be resumed — the answer says so plainly.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        member = _target_member(
            conn, swarm, _text(args.get("member") or args.get("name"), "member")
        )
        allowed, why = _may_manage(conn, swarm, session_id, member["child_session"])
        if not allowed:
            return _fail(why)
        label = _label(member)
        if (member.get("state") or "") == _bus.STATE_RETIRED:
            return _fail(
                f"{label!r} is retired — its session is gone; ask the coordinator to "
                "spawn a replacement instead of waking it"
            )
        subagent_id = (member.get("child_subagent") or "").strip()
        if not subagent_id:
            return _fail(
                f"{label!r} has no subagent id on record (the host's subagent_start hook "
                "supplied none for it), so it cannot be resumed — spawn a fresh child"
            )
        message = _text(args.get("message"), "message").strip() or (
            f"Swarm room {swarm}: you were woken. Call hive_inbox, then continue your lane "
            f"and post task_done to your coordinator when it lands."
        )
        # A member that is still running cannot be "continued" — it is mid-turn.
        # Steering is the honest verb: the message is injected into its next LLM
        # step (pre_llm_call), so it lands between tool calls of the same turn.
        if (member.get("state") or "") == _bus.STATE_ACTIVE:
            sender, sender_role = _resolve_sender(conn, session_id)
            _bus.post(
                conn,
                swarm,
                sender,
                sender_role,
                "steer",
                f"steer to {label}",
                message,
                member["child_session"],
                sender_session=session_id,
            )
            return _ok(
                swarm_id=swarm,
                member=member["child_session"],
                label=label,
                delivered="steer",
                state=_bus.STATE_ACTIVE,
                note=(
                    "It is running, so nothing is spawned or resumed: the text is "
                    "injected at its next step and marked read on injection. Use "
                    "hive_kill if it must stop instead."
                ),
                budget=_bus.budget(conn, swarm),
            )
        # Idle: waking is putting it back to work. The roster says `active` and
        # the clock is touched, so a reader (and the sleep sweep) agrees with the
        # host that this lane is running again.
        _bus.set_state(conn, swarm, member["child_session"], _bus.STATE_ACTIVE, status="active")
        # A woken lane is being put back to work, so a step it failed comes back
        # with it — via `pending`, which is the only legal move out of `failed`
        # and is what bumps the attempt counter.
        woken_step = _bus.step_for_session(conn, swarm, member["child_session"])
        if woken_step and (woken_step.get("status") or "") == "failed":
            try:
                _bus.step_set_status(conn, swarm, int(woken_step["slot_id"]), "pending", "woken")
                _bus.step_set_status(conn, swarm, int(woken_step["slot_id"]), "active", "woken")
            except ValueError:
                pass
        _bus.touch_member(conn, swarm, member["child_session"])
        call = {
            "name": "delegate_task",
            "arguments": {
                "action": "continue",
                "subagent_id": subagent_id,
                "message": message[:1000],
            },
        }
        return _ok(
            swarm_id=swarm,
            member=member["child_session"],
            label=label,
            state=_bus.STATE_ACTIVE,
            subagent_id=subagent_id,
            call=call,
            instruction=(
                f"delegate_task(action='continue', subagent_id='{subagent_id}', "
                f"message={message[:1000]!r})"
            ),
            note="Nothing was resumed here: make that call yourself, once.",
            budget=_bus.budget(conn, swarm),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_wake failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_kill(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Stop a running member: hand the caller the one delegate call that does it.

    The Antigravity console's kill is a process operation — interrupt the
    session, kill the tree, sweep the orphans — because it owns the process.
    Here the host owns it, and Hermes exposes exactly that as
    ``delegate_task(action='stop', subagent_id=...)``. So this refuses to
    pretend: it checks the rank, checks there is a subagent id to stop, and
    returns the call.

    Stopping is not abandoning: the member is left as it is, the host's
    ``subagent_stop`` hook lands it in ``idle``, and the slot stays wakeable.
    Call ``hive_retire`` when the lane itself is dead.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        ref = _text(args.get("member") or args.get("name"), "member").strip()
        member = _target_member(conn, swarm, ref)
        target = member["child_session"]
        allowed, why = _may_manage(conn, swarm, session_id, target, verb="stop")
        if not allowed:
            return _fail(why)
        label = _label(member)
        if (member.get("state") or "") == _bus.STATE_RETIRED:
            return _fail(f"{label!r} is already retired — there is nothing running to stop")
        subagent_id = (member.get("child_subagent") or "").strip()
        if not subagent_id:
            return _fail(
                f"{label!r} has no subagent id on record, so the host has nothing to "
                "stop; if the lane is finished, retire it"
            )
        reason = _text(args.get("reason"), "reason").strip() or "stopped by the wave"
        sender, sender_role = _resolve_sender(conn, session_id)
        _bus.post(
            conn,
            swarm,
            sender,
            sender_role,
            "progress",
            f"stop requested: {label}",
            f"{sender} asked the host to stop {label}. Reason: {reason}. The lane "
            "becomes idle when it stops and stays wakeable.",
            None,
            sender_session=session_id,
        )
        call = {
            "name": "delegate_task",
            "arguments": {
                "action": "stop",
                "subagent_id": subagent_id,
                "message": reason[:400],
            },
        }
        return _ok(
            swarm_id=swarm,
            member=target,
            label=label,
            subagent_id=subagent_id,
            call=call,
            instruction=f"delegate_task(action='stop', subagent_id='{subagent_id}')",
            note=(
                "Nothing was stopped here: make that call yourself. The host marks it "
                "idle on its way out, so the slot stays and hive_wake can put it back "
                "to work; hive_retire is the one that gives the slot up."
            ),
            budget=_bus.budget(conn, swarm),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_kill failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_trace(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """What each lane is doing right now — observed, not inferred.

    Every tool call a child makes passes through the plugin's
    ``transform_tool_result`` hook in-process, so the bus records the tool, its
    target and whether it succeeded. That is the whole live view: no token
    stream, no transcript tailing, and "quiet" means literally nothing ran.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        ref = _text(args.get("member") or args.get("name"), "member").strip()
        target = ""
        label = ""
        if ref:
            member = _target_member(conn, swarm, ref)
            target, label = member["child_session"], _label(member)
        rows = _bus.trace_for(conn, swarm, target, _int(args.get("limit"), 20, low=1, high=50))
        labels = {m["child_session"]: _label(m) for m in _bus.roster(conn, swarm)}
        events = [
            {
                "seq": row["id"],
                "member": labels.get(row["child_session"], _short(row["child_session"])),
                "session": row["child_session"],
                "tool": row["tool"],
                "target": row["target"],
                "status": row["status"],
                "age_s": row["age_s"],
            }
            for row in rows
        ]
        newest = events[0]["age_s"] if events else None
        stalled = bool(
            target
            and newest is not None
            and newest > _bus.STALL_AFTER_SECONDS
        )
        return _ok(
            swarm_id=swarm,
            member=target or None,
            label=label or None,
            count=len(events),
            events=events,
            newest_age_s=newest,
            stalled=stalled,
            ring=_bus.EVENT_RING,
            note=(
                "Tool-level and in-process: the child's own calls, recorded as they "
                "happen. 'stalled' means an ACTIVE lane has neither run a tool nor "
                f"posted for {_bus.STALL_AFTER_SECONDS}s — check hive_status before "
                "stopping it with hive_kill."
            ),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_trace failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_escalate(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Climb one rank with a question, and answer it from where it landed.

    The ladder is the topology backwards: a lane asks its parent, the coordinator
    asks the primary, the primary asks the owner. Nobody skips a rank, the holder
    is a row rather than a guess, and what each level already tried travels with
    the question so the next one is not asked it twice.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no swarm room for this session")
        action = _text(args.get("action"), "action").strip().lower() or "list"
        if action in ("list", "show"):
            open_only = _bus.escalation_list(conn, swarm, state="open")
            return _ok(
                swarm_id=swarm,
                open=open_only,
                next_hop=_bus.escalation_target(conn, swarm, session_id),
                note="An escalation is held by exactly one rank; only that rank or the primary answers it.",
            )
        if action in ("open", "ask", "escalate"):
            question = _text(args.get("question"), "question")
            if not question.strip():
                return _fail("question is required — say what you cannot decide")
            step = _bus.step_for_session(conn, swarm, session_id)
            out = _bus.escalate(
                conn,
                swarm,
                asked_by=session_id,
                question=question,
                tried=_text(args.get("tried"), "tried"),
                step_id=int(step["slot_id"]) if step else 0,
                to=_text(args.get("to"), "to"),
            )
            return _ok(
                escalation=out,
                note=(
                    "Held by " + out["holder"] + ". Your step is marked waiting and cannot be "
                    "completed until it is answered."
                ),
            )
        if action == "resolve":
            raw = args.get("id")
            if not str(raw or "").strip().isdigit():
                return _fail("id is required to resolve an escalation")
            out = _bus.resolve_escalation(
                conn, swarm, int(raw), by=session_id, answer=_text(args.get("answer"), "answer")
            )
            return _ok(escalation=out, note="The asker was sent the answer and its step is active again.")
        if action in ("up", "pass"):
            raw = args.get("id")
            if not str(raw or "").strip().isdigit():
                return _fail("id is required to pass an escalation up")
            out = _bus.escalate_up(
                conn, swarm, int(raw), by=session_id, tried=_text(args.get("tried"), "tried")
            )
            return _ok(escalation=out, note=f"Now held by {out['holder']}.")
        return _fail("action must be open, resolve, up or list")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_escalate failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_brief(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """What this lane must produce, what proves it, and where it may go next.

    This is the one call that replaces reading the room. A lane that knows its
    output contract and the gate it must pass stops guessing at what "done"
    means, which is the failure that produces confident, unsupported reports.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no swarm room for this session — a brief exists inside a wave")
        wave = _bus.set_wave(conn, swarm)
        step = _bus.step_for_session(conn, swarm, session_id)
        if not step:
            return _ok(
                swarm_id=swarm,
                wave=wave,
                steps=_bus.slots(conn, swarm),
                note=(
                    "No step is bound to this session: you hold the wave, not a slice of it. "
                    "Declare the shape with hive_plan(template='chain'|'fanout'|'review-loop'), "
                    "or bind lanes with hive_register(role=..., goal=...)."
                ),
            )
        gate = _bus.gate_check(conn, swarm, step)
        evidence = _bus.step_evidence(conn, swarm, step)
        upstream = int(step.get("depends_on") or 0)
        candidates = _bus.artifact_list(conn, swarm, step_id=upstream, limit=8) if upstream else []
        if not candidates:
            candidates = [
                a for a in _bus.artifact_list(conn, swarm, limit=12)
                if a["producer"] != session_id
            ][:5]
        inputs = [
            {"name": a["name"], "type": a["type"], "from": a["producer"],
             "body": (a["body"] or "")[:600], "meta": a["meta"]}
            for a in candidates
        ]
        role_line = _bus.role_of(conn, swarm, session_id) or ""
        return _ok(
            swarm_id=swarm,
            wave=wave,
            step={
                "id": int(step["slot_id"]),
                "role": step["role"],
                "kind": step["kind"] or "lane",
                "state": step["status"],
                "attempt": int(step["attempt"] or 1),
                "goal": step["goal"] or "",
                "outputs": step["outputs"] or "",
            },
            gate=gate,
            evidence=evidence,
            inputs=inputs,
            report_to=_bus.parent_session_of(conn, swarm) if role_line == _bus.ROLE_COORDINATOR else None,
            legal_moves=_bus.step_actions(step["status"] or "pending"),
            toolsets=["swarm-bus"],
        )
    except Exception as exc:
        logger.warning("hive_brief failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_result(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Post the typed output of the caller's step, and say whether its gate now passes."""
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no swarm room for this session")
        step = _bus.step_for_session(conn, swarm, session_id)
        if not step:
            return _fail(
                "this session holds no step, so there is nothing to attach a result to — "
                "the coordinator binds a lane with hive_register(role=..., goal=...) before spawning"
            )
        name = _text(args.get("name"), "name").strip() or "result"
        type_value = _text(args.get("type"), "type").strip() or "result"
        meta = args.get("meta")
        if isinstance(meta, dict):
            meta = json.dumps(meta)[:_bus.MAX_NOTE_VALUE]
        body = args.get("body")
        if body is None:
            body = ""
        if not isinstance(body, str):
            body = json.dumps(body)
        out = _bus.artifact_add(
            conn,
            swarm,
            session_id,
            name,
            type_value,
            body,
            str(meta or ""),
            step_id=int(step["slot_id"]),
            attempt=int(step["attempt"] or 1),
        )
        gate = _bus.gate_check(conn, swarm, step)
        return _ok(
            artifact=out,
            step_id=int(step["slot_id"]),
            gate=gate,
            note=(
                "Gate satisfied — hive_step(action='complete') will be accepted."
                if gate["ok"]
                else f"Gate still open: {gate.get('need', 'see hive_brief')}."
            ),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_result failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_step(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Move a step: start, complete, fail, skip or retry — and refuse illegal moves."""
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no swarm room for this session")
        action = _text(args.get("action"), "action").strip().lower()
        if action not in ("start", "complete", "fail", "skip", "retry", "waiting"):
            return _fail("action must be start, complete, fail, skip, retry or waiting")
        own = _bus.step_for_session(conn, swarm, session_id)
        raw_id = args.get("id")
        slot_id = int(raw_id) if str(raw_id or "").strip().isdigit() else (int(own["slot_id"]) if own else 0)
        if not slot_id:
            return _fail("this session holds no step — name one with id=<step id>")
        step = _bus.step_get(conn, swarm, slot_id)
        if not step:
            return _fail(f"no step {slot_id} in this room")
        kind = _caller_kind(conn, swarm, session_id)
        if slot_id != (int(own["slot_id"]) if own else 0) and kind not in (
            _bus.ROLE_PRIMARY,
            _bus.ROLE_COORDINATOR,
        ):
            return _fail("a worker may only move its own step — ask the coordinator to move another")
        status = {"start": "active", "complete": "done", "fail": "failed",
                  "skip": "skipped", "retry": "pending", "waiting": "waiting"}[action]
        if status == "done":
            gate = _bus.gate_check(conn, swarm, step)
            if not gate["ok"]:
                return _fail(
                    f"step {slot_id} cannot complete yet — its gate is open: {gate.get('need', '')}. "
                    "Post the evidence with hive_result, then complete."
                )
        out = _bus.step_set_status(conn, swarm, slot_id, status, _text(args.get("reason"), "reason"))
        warning = ""
        if status == "done":
            # The reference system can *refuse* a turn that ends with unread mail.
            # We cannot stop a turn, so the least we can do is say it out loud at
            # the moment the lane claims to be finished.
            try:
                left = int(_bus.unread_count(conn, swarm, session_id) or 0)
            except Exception:
                left = 0
            if left:
                warning = (
                    f"step {slot_id} is done, but {left} message(s) addressed to this lane are still "
                    "unread — read them before you park, or the room will read your silence as a stall"
                )
        return _ok(
            step=out,
            state=status,
            legal_moves=_bus.step_actions(status),
            warning=warning or None,
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_step failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_plan(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Set or read the wave's threads — a plan that derives its own state.

    A hand-maintained plan drifts the first time somebody forgets to update it.
    Here a thread's state is computed from its owner: ``done`` when that member's
    newest post is ``task_done``, ``blocked`` when it is ``need_decision``,
    ``active`` while it works, ``pending`` before it starts. An explicit
    ``state="done"`` sticks, because closing a thread early is a decision.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        template = _text(args.get("template"), "template").strip().lower()
        if template:
            lanes = args.get("lanes")
            if isinstance(lanes, str):
                lanes = [x for x in re.split(r"[,\s]+", lanes) if x]
            if not isinstance(lanes, list):
                lanes = None
            wave = _bus.set_wave(
                conn,
                swarm,
                template=template,
                goal=_text(args.get("goal"), "goal"),
                acceptance=_text(args.get("acceptance"), "acceptance"),
            )
            steps = _bus.template_steps(conn, swarm, template, lanes)
            return _ok(
                swarm_id=swarm,
                template=template,
                wave=wave,
                steps=steps,
                note=(
                    "Steps carry their own output and gate. Register each lane with "
                    "hive_register(role=<step role>, goal=<step goal>) and spawn with "
                    "toolsets=['swarm-bus']; a lane that calls hive_brief learns what proves it."
                ),
            )
        action = _text(args.get("action"), "action").strip().lower() or "show"
        if action in ("show", "list", "get"):
            return _ok(swarm_id=swarm, threads=_bus.threads_list(conn, swarm), summary=_bus.threads_summary(conn, swarm))
        if action in ("clear", "reset"):
            removed = _bus.threads_clear(conn, swarm)
            return _ok(swarm_id=swarm, removed=removed, summary=_bus.threads_summary(conn, swarm))
        if action not in ("set", "add", "update"):
            return _fail(f"unknown action {action!r} — use set, show or clear")
        raw = args.get("threads")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                return _fail("threads must be a list of {id, title, owner} objects")
        if not isinstance(raw, list) or not raw:
            return _fail("threads is required for action='set' (a list of {id, title, owner})")
        resolved: list[dict] = []
        for item in raw[:12]:
            thread = dict(item) if isinstance(item, dict) else {"id": str(item)}
            owner = _text(thread.get("owner"), "owner").strip()
            if owner and owner.lower() in PRIMARY_ALIASES:
                thread["owner"] = swarm
            elif owner:
                try:
                    hits = _matches(conn, swarm, owner)
                except Exception:
                    hits = []
                if len(hits) == 1:
                    thread["owner"] = hits[0]["child_session"]
            resolved.append(thread)
        _bus.threads_set(conn, swarm, resolved)
        return _ok(
            swarm_id=swarm,
            threads=_bus.threads_list(conn, swarm),
            summary=_bus.threads_summary(conn, swarm),
            note="States are derived from each owner's newest post; nobody has to maintain them.",
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_plan failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _git_toplevel(path: str) -> str:
    """The repository root ``path`` sits in, or ``""`` when it sits in none."""
    try:
        rc, out = _git(path, "rev-parse", "--show-toplevel")
    except (OSError, subprocess.SubprocessError):
        return ""
    if rc != 0 or not out.strip():
        return ""
    return out.strip().splitlines()[-1]


def _allowed_diff_roots() -> list[str]:
    """Where ``hive_diff`` may look: the working directory and the repo it is in.

    No configuration, and nothing a model can widen: a swarm works in the
    project the host started it in, so the process cwd is the root — plus the
    git repository that directory belongs to, because a gateway launched from a
    subdirectory must still be able to read the project it is part of.
    """
    roots: list[str] = []
    try:
        cwd = os.path.realpath(os.path.abspath(os.getcwd()))
        roots.append(cwd)
        top = _git_toplevel(cwd)
        if top:
            roots.append(os.path.realpath(top))
    except (OSError, ValueError):
        pass
    return list(dict.fromkeys(roots))


def _confine(path: str) -> tuple[str | None, str]:
    """Resolve ``path`` and accept it only inside an allowed root."""
    try:
        real = os.path.realpath(os.path.abspath(path))
    except (OSError, ValueError) as exc:
        return None, f"{path!r} is not a usable path: {exc}"
    roots = _allowed_diff_roots()
    for root in roots:
        if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
            return real, ""
    return None, (
        f"{path!r} is outside this session's working directory ({', '.join(roots)}). "
        "Run the swarm from the project root, or read the files directly."
    )


def _git(root: str, *argv: str, timeout: float = 10.0) -> tuple[int, str]:
    """One bounded git call with no pager, no hooks, no external drivers, no window.

    A repository can name a program git will run (``diff.external``,
    ``core.hooksPath``, a textconv driver in ``.gitattributes``). A board read
    is not a reason to execute one, so all three are neutralised on the command
    line rather than trusted from the repo's config.
    """
    env = {**os.environ, "GIT_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0"}
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [
            "git", "--no-pager",
            "-c", "diff.external=",
            "-c", "core.hooksPath=",
            "-C", root,
            *argv,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        **kwargs,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def hive_diff(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """What the working tree looks like now, attributed to a lane where it can be.

    A chat child shares the workspace, so there is no per-worker worktree and no
    per-turn artifact. Git also cannot diff by wall-clock time. So this is
    honest about what it is: the repository's current status and diffstat, plus
    the claims that lane holds and the files it has named on the board. That is
    evidence, not attribution.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        asked = _text(args.get("workdir") or args.get("path"), "workdir").strip() or os.getcwd()
        workdir, why = _confine(asked)
        if workdir is None:
            return _fail(why)
        try:
            rc, out = _git(workdir, "rev-parse", "--show-toplevel")
        except (OSError, subprocess.SubprocessError) as exc:
            return _fail(f"git is not usable here: {exc}")
        if rc != 0:
            return _fail(
                f"{asked!r} is not inside a git repository ({out.strip()[:160]}). "
                "Pass workdir=<project root>."
            )
        root = out.strip().splitlines()[-1] if out.strip() else workdir
        root, why = _confine(root)
        if root is None:
            return _fail(why)
        _rc, status = _git(root, "status", "--short")
        _rc, stat = _git(root, "diff", "--no-textconv", "--stat")
        cap = _int(args.get("max_bytes"), 8000, low=500, high=60000)
        ref = _text(args.get("member") or args.get("name"), "member").strip()
        claims: list[str] = []
        files: list[str] = []
        if ref:
            member = _target_member(conn, swarm, ref)
            holders = _claim_holders(member)
            held = conn.execute(
                "SELECT item, holder FROM claims WHERE swarm_id=?", (swarm,)
            ).fetchall()
            claims = [r["item"] for r in held if r["holder"] in holders]
            for msg in conn.execute(
                "SELECT body FROM messages WHERE swarm_id=? AND sender_session=? ORDER BY id DESC LIMIT 20",
                (swarm, member["child_session"]),
            ):
                for token in str(msg["body"] or "").replace("`", " ").split():
                    if "." in token and len(token) < 120 and "/" not in token[:1]:
                        files.append(token.strip(",;:()[]"))
        return _ok(
            swarm_id=swarm,
            root=root,
            member=ref or None,
            status=status[:cap],
            diffstat=stat[:cap],
            truncated=len(status) > cap or len(stat) > cap,
            claims=claims[:20],
            named_files=sorted({f for f in files if len(f) > 2})[:20],
            note=(
                "Working tree as it is now. Git cannot diff by time and a chat child "
                "has no worktree, so this is evidence, not per-lane attribution — the "
                "claims and the files the lane named are the only attribution there is."
            ),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_diff failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def hive_rename(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Give a lane a name a human can read — the rank does not change.

    The host calls every child a ``leaf``; that is a rank, not a person. This
    renames the roster row (uniquely, within the room) so the board, the wake
    lines and the trace read like a team. Rank authority is unchanged: the
    primary names anyone, the coordinator its workers.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        member = _target_member(conn, swarm, _text(args.get("member") or args.get("name"), "member"))
        allowed, why = _may_manage(conn, swarm, session_id, member["child_session"], verb="rename")
        if not allowed:
            return _fail(why)
        wanted = _text(args.get("new_name") or args.get("to") or args.get("name"), "new_name").strip()
        if not wanted:
            return _fail("new_name is required (what the lane should be called)")
        was = _label(member)
        final = _bus.rename_member(conn, swarm, member["child_session"], wanted)
        if final != was:
            sender, sender_role = _resolve_sender(conn, session_id)
            _bus.post(
                conn,
                swarm,
                sender,
                sender_role,
                "progress",
                f"{was} is now {final}",
                f"{sender} renamed {was} to {final}. The rank did not change.",
                None,
                sender_session=session_id,
            )
        return _ok(
            swarm_id=swarm,
            member=member["child_session"],
            was=was,
            name=final,
            kind=member.get("role_kind") or "",
            note="A name is not a rank: hive_status reports both.",
            budget=_bus.budget(conn, swarm),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_rename failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass

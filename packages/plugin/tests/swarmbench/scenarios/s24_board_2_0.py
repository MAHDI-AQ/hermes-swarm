"""Row 24 — Board 2.0: multi-@mention, zero-wake cc:, discovery steer, side huddle, reactions."""

from __future__ import annotations

import json

from _kit import load
from _kit import REPO_ROOT

from ..harness import bus, git, write_text
from .base import Case, Scenario, as_json

loop_driver = load("loop_driver")
wake_steer = load("_runner.wake_steer")
board_state = load("board_state")

NUMBER = 24
TITLE = "Board 2.0: multi-@mention wakes, cc stays silent, discovery_alert steers, huddle collapses, reactions are zero-token"
ROW = "Wave 28.7 Board 2.0: multi-@mention + zero-wake cc: + discovery_alert steer + side huddle + zero-token reactions"
KIND = "git"
PROFILE = "P5"

# Assembled at runtime so this scenario never embeds a consumer chat-app name as a literal.
_CHAT_APP_MARKERS = tuple(
    "".join(parts)
    for parts in (
        ("sl", "ack"),
        ("dis", "cord"),
        ("tele", "gram"),
        ("whats", "app"),
        ("i", "message"),
        ("we", "chat"),
        ("mes", "senger"),
    )
)


class _SteerChild:
    """Minimal live child runner surface: records ticketed mid-turn child.steer calls."""

    def __init__(self) -> None:
        self.steers: list[tuple[str, int]] = []

    def steer(self, text: str, *, ticket: int | None = None) -> bool:
        self.steers.append((text, int(ticket or 0)))
        return True

    def withdraw_steer(self, ticket: int) -> bool:
        return True


def _board_files() -> list:
    return [
        REPO_ROOT / "packages" / "desktop" / "src" / "08-board.js",
        REPO_ROOT / "packages" / "plugin" / "_board" / "base_slices.py",
        REPO_ROOT / "packages" / "plugin" / "_tools" / "messaging.py",
        REPO_ROOT / "packages" / "plugin" / "_bus" / "messaging.py",
    ]


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# Board 2.0\n")
    write_text(room.project, "notes.md", "# Notes\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch(
        "Add Board 2.0 inter-agent messaging without changing the Mission Control BoardCard UI",
        paths=["README.md", "notes.md"],
        profile="P5",
    )
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")
    root = room.root_id or room.scope_id

    coder1 = room.lane("coder-1", role="coder", paths=["README.md"])
    coder2 = room.lane("coder-2", role="coder", paths=["notes.md"])
    verifier = room.member("verifier-1", role="verifier")
    sessions = {"coder-1": coder1, "coder-2": coder2, "verifier-1": verifier}

    # ── inline multi-@mention wakes both addressees; cc: wakes nobody ────────
    posted = room.act(
        room.owner,
        "hive_post",
        {
            "message": "@coder-1 and @coder-2 please verify the board contract; cc: @verifier-1",
            "channel": "contracts",
        },
    )
    case.check("multi_mention_posted", bool(posted.get("ok")), as_json(posted)[:400])
    case.check(
        "multi_mention_action_targets",
        set(posted.get("mentions") or []) == {coder1, coder2},
        as_json({"mentions": posted.get("mentions")})[:300],
    )
    case.check(
        "cc_mention_is_fyi_only",
        list(posted.get("cc") or []) == [verifier],
        as_json({"cc": posted.get("cc")})[:300],
    )
    woke = [str(h) for h in (posted.get("woke") or [])]
    case.check(
        "cc_mention_never_woke",
        not any("verifier" in h for h in woke)
        and all(k != verifier for k, _txt in room.ctx.injected),
        as_json({"woke": woke, "injected": [k for k, _t in room.ctx.injected]})[:400],
    )
    msg_id = int(posted.get("message_id") or 0)
    with room.conn:
        msg_row = room.conn.execute(
            "SELECT body, channel, mentions_json, cc_mentions_json FROM messages WHERE scope_id=? AND id=?",
            (room.scope_id, msg_id),
        ).fetchone()
    case.check(
        "mention_columns_persisted",
        bool(msg_row)
        and json.loads(str(msg_row["mentions_json"] or "[]")) == [coder1, coder2]
        and json.loads(str(msg_row["cc_mentions_json"] or "[]")) == [verifier]
        and str(msg_row["channel"]) == "contracts",
        as_json(dict(msg_row) if msg_row else {})[:400],
    )
    verifier_inbox = bus.inbox_bounded(room.conn, room.scope_id, verifier, channel="contracts", advance=False)
    cc_msg = next((m for m in verifier_inbox.get("messages") or [] if int(m.get("id") or 0) == msg_id), None)
    case.check(
        "cc_is_inbox_linked_zero_wake",
        cc_msg is not None
        and cc_msg.get("cc_mentions") == [verifier]
        and set(cc_msg.get("mentions") or []) == {coder1, coder2},
        as_json(cc_msg or {})[:400],
    )

    parsed = bus.resolve_message_mentions(
        room.conn,
        room.scope_id,
        "Ping @coder-1 and foo@example.com, ignore `@coder-2` and ```@verifier-1```; cc: @verifier-1",
        sender_session=room.owner,
        names=bus.clamped_roster_names(room.conn, room.scope_id, room.owner),
    )
    case.check(
        "mention_parser_ignores_code_fences_and_emails",
        parsed.get("action_sessions") == [coder1]
        and parsed.get("cc_sessions") == [verifier]
        and "example" not in " ".join(parsed.get("action_sessions") or []),
        as_json(parsed)[:400],
    )

    # ── discovery_alert steers an active sibling mid-turn via child.steer ────
    child = _SteerChild()
    key = (room.scope_id, coder2)
    sentinel = object()
    previous = loop_driver._ACTIVE_RUNNERS.get(key, sentinel)
    loop_driver._ACTIVE_RUNNERS[key] = {"agent": child, "exiting": False, "subagent_id": "sa-bench-coder-2"}
    try:
        alert = room.act(
            "coder-1",
            "hive_post",
            {
                "kind": "discovery_alert",
                "message": "Shared premise broke: schema is now v10",
                "channel": "ws:notes-md",
            },
        )
    finally:
        if previous is sentinel:
            loop_driver._ACTIVE_RUNNERS.pop(key, None)
        else:
            loop_driver._ACTIVE_RUNNERS[key] = previous
    case.check(
        "discovery_alert_posted_to_sibling",
        bool(alert.get("ok")) and alert.get("kind") == "discovery_alert" and coder2 in (alert.get("mentions") or []),
        as_json(alert)[:400],
    )
    case.check(
        "discovery_alert_steers_live_sibling",
        bool(child.steers)
        and "Hold On" in child.steers[0][0]
        and "Shared premise broke" in child.steers[0][0]
        and int(child.steers[0][1]) == int(alert.get("message_id") or 0),
        as_json(child.steers)[:400],
    )
    alert_id = int(alert.get("message_id") or 0)
    with room.conn:
        alert_row = room.conn.execute(
            "SELECT kind, channel FROM messages WHERE scope_id=? AND id=?", (room.scope_id, alert_id)
        ).fetchone()
    unread = bus.unread_mentions_for(room.conn, room.scope_id, coder2)
    rendered = wake_steer.render_wake_inbox([dict(r) for r in unread], owners=frozenset({room.owner}))
    case.check(
        "discovery_alert_is_first_class_priority_directive",
        bool(alert_row)
        and str(alert_row["kind"]) == "discovery_alert"
        and any(m.get("kind") == "discovery_alert" for m in unread)
        and any("Hold On" in line and "[discovery_alert]" in line for line in rendered.get("directive_lines") or []),
        as_json({"row": dict(alert_row) if alert_row else {}, "directives": rendered.get("directive_lines")})[:400],
    )

    # ── collapsed 2-agent side huddle: default cap 4, third agent refused ────
    huddle_id = f"hud-{room.scope_id[-6:]}"
    h1 = room.act("coder-1", "hive_post", {"message": "huddle turn 1", "thread_kind": "huddle", "thread_id": huddle_id})
    h2 = room.act("coder-2", "hive_post", {"message": "huddle turn 2", "thread_kind": "huddle", "thread_id": huddle_id})
    third = room.act("verifier-1", "hive_post", {"message": "turn 3", "thread_kind": "huddle", "thread_id": huddle_id})
    h3 = room.act("coder-1", "hive_post", {"message": "huddle turn 3", "thread_kind": "huddle", "thread_id": huddle_id})
    h4 = room.act("coder-2", "hive_post", {"message": "huddle turn 4", "thread_kind": "huddle", "thread_id": huddle_id})
    capped = room.act("coder-1", "hive_post", {"message": "huddle turn 5", "thread_kind": "huddle", "thread_id": huddle_id})
    case.check(
        "huddle_two_agent_turns_accepted",
        bool(h1.get("ok"))
        and bool(h2.get("ok"))
        and bool(h3.get("ok"))
        and bool(h4.get("ok"))
        and h1.get("thread_kind") == "huddle"
        and h1.get("huddle", {}).get("max_turns") == 4
        and h1.get("huddle", {}).get("turns") == 1,
        as_json({"h1": h1.get("huddle"), "h2_ok": h2.get("ok"), "h3_ok": h3.get("ok"), "h4_ok": h4.get("ok")})[:400],
    )
    case.check(
        "huddle_refuses_third_agent",
        not third.get("ok") and "huddle" in str(third.get("error") or "").lower(),
        as_json(third)[:300],
    )
    huddle_status = bus.huddle_status(room.conn, room.scope_id, huddle_id)
    case.check(
        "huddle_default_cap_4_and_full",
        not capped.get("ok")
        and "cap" in str(capped.get("error") or "").lower()
        and huddle_status.get("turns") == 4
        and huddle_status.get("max_turns") == 4
        and huddle_status.get("full") is True,
        as_json({"capped": capped.get("error"), "status": huddle_status})[:400],
    )

    # ── zero-token reactions drive delivery badges without any LLM wake ──────
    injected_before = len(room.ctx.injected)
    ack = room.act("coder-2", "hive_post", {"reaction": "ack", "react_to": int(posted.get("board_seq") or msg_id)})
    ack_delivery = bus.message_delivery_state(room.conn, room.scope_id, int(posted.get("board_seq") or msg_id))
    approved = room.act(
        "coder-2", "hive_post", {"reaction": "approved", "react_to": int(posted.get("board_seq") or msg_id)}
    )
    approved_delivery = bus.message_delivery_state(room.conn, room.scope_id, int(posted.get("board_seq") or msg_id))
    counts = bus.reaction_counts(room.conn, room.scope_id, int(posted.get("board_seq") or msg_id))
    case.check(
        "zero_token_reactions_accepted",
        bool(ack.get("ok"))
        and ack.get("reaction") == "ack"
        and bool(approved.get("ok"))
        and approved.get("reaction") == "approved"
        and counts.get("ack", 0) == 0
        and counts.get("approved", 0) == 1,
        as_json({"ack": ack, "approved": approved, "counts": counts})[:400],
    )
    case.check(
        "reactions_advance_delivery_badges",
        ack_delivery.get("state") == "delivered"
        and ack_delivery.get("badge") == "Delivered"
        and approved_delivery.get("state") == "acted"
        and approved_delivery.get("badge") == "Acted",
        as_json({"after_ack": ack_delivery, "after_approved": approved_delivery})[:400],
    )
    case.check(
        "reactions_are_zero_wake",
        len(room.ctx.injected) == injected_before,
        as_json({"injected_before": injected_before, "injected_after": len(room.ctx.injected)})[:300],
    )

    # ── Board API v3 slice carries Board 2.0 metadata ────────────────────────
    board = board_state.state_payload(room.conn, root, viewer=room.owner, scope_id=room.scope_id, board_limit=60)
    active_scope = board.get("active_scope") or {}
    messages = board.get("messages") or []
    by_id = {int(m.get("db_id") or 0): m for m in messages}
    board_msg = by_id.get(msg_id) or {}
    huddle_msgs = [m for m in messages if m.get("thread_kind") == "huddle"]
    tree_counts = board.get("tree_counts") or {}
    case.check(
        "board_slice_has_board_v2_metadata",
        bool(board.get("ok"))
        and "contracts" in (active_scope.get("channels") or [])
        and board_msg.get("mentions") == [coder1, coder2]
        and board_msg.get("cc_mentions") == [verifier]
        and board_msg.get("reaction_counts", {}).get("approved") == 1
        and board_msg.get("delivery", {}).get("state") == "acted"
        and bool(huddle_msgs)
        and huddle_msgs[0].get("huddle_max_turns") == 4
        and int(tree_counts.get("huddles") or 0) >= 1
        and int(tree_counts.get("reactions") or 0) >= 1
        and int(tree_counts.get("discovery_alerts") or 0) >= 1,
        as_json(
            {
                "channels": active_scope.get("channels"),
                "board_msg": board_msg,
                "huddle": huddle_msgs[0] if huddle_msgs else {},
                "tree_counts": tree_counts,
            }
        )[:600],
    )

    # ── Mission Control BoardCard UI preserved; zero chat-app strings ────────
    paths = _board_files()
    sources = {str(p): p.read_text(encoding="utf-8") for p in paths if p.is_file()}
    board_src = sources.get(str(paths[0]), "")
    slices_src = sources.get(str(paths[1]), "")
    case.check(
        "mission_control_boardcard_ui_preserved",
        "BoardCard" in board_src
        and "hsw-board-card" in board_src
        and "hsw-mention-badge" in board_src
        and "hsw-cc-badge" in board_src
        and "hsw-reaction-chip" in board_src
        and "hsw-thread-pill" in board_src
        and "hsw-delivery-badge" in board_src
        and "aria-expanded" in board_src
        and "huddle" in board_src
        and "board_v2_slot" in slices_src
        and "message_reactions" in slices_src
        and len(sources) == len(paths),
        as_json({"files": sorted(sources), "board_bytes": len(board_src)})[:400],
    )
    hits = sorted(
        f"{name}:{marker}"
        for name, text in sources.items()
        for marker in _CHAT_APP_MARKERS
        if marker in text.lower()
    )
    case.check("zero_consumer_chat_app_strings", not hits, as_json(hits)[:400])

    # ── lanes do the work and the verifier records PASS ──────────────────────
    w1 = room.write("coder-1", "README.md", "# Board 2.0\n\n- mentions verified\n")
    w2 = room.write("coder-2", "notes.md", "# Notes\n\n- huddle summary collapsed\n")
    case.check(
        "lane_writes_virtualized",
        bool(w1.get("ok")) and bool(w2.get("ok")) and room.turns[-2].decision in ("allow", "modify") and room.turns[-1].decision in ("allow", "modify"),
        as_json({"w1": w1, "w2": w2})[:400],
    )
    sub1 = room.submit("coder-1", summary="board notes updated", files=["README.md"])
    sub2 = room.submit("coder-2", summary="huddle notes updated", files=["notes.md"])
    case.check(
        "lane_submits_accepted",
        bool(sub1.get("ok")) and bool(sub2.get("ok")),
        as_json({"coder-1": sub1, "coder-2": sub2})[:400],
    )
    room.claim("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "Board 2.0 mention, cc, discovery steer, huddle and reaction flow verified",
            "evidence": ["oracle:builtin", "README.md"],
        },
    )
    case.check("independent_verdict_recorded", bool(verdict.get("ok")), as_json(verdict)[:300])
    case.check("verifier_session_bound", bool(sessions.get("verifier-1")), str(verifier))


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)

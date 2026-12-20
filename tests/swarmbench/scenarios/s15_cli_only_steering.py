"""Row 15 — the whole steering loop runs from a terminal: no Desktop, no cockpit, no HTTP.

* **UX-03** — ``/swarm-goal <new goal>`` on a running swarm is a real mid-flight course correction:
  the vision anchor is rewritten, unstarted work is skipped, finished work is kept, and one pinned
  ``[Course Correction]`` steer goes out. It does not open a campaign unless rounds were asked for.
* **UX-05** — ``/swarm approve <#id>`` resolves a Tier-3 approval from the CLI with an operator
  receipt.
* **UX-06** — ``/swarm reply <answer>`` (and a plain Primary reply) settles the pending
  ``needs_you`` question and wakes the blocked lane.

The room deliberately has **no** ``rest``/``socket`` surface and no desktop module is imported: the
commands are driven only through the host's ``register_command`` + ``dispatch_tool`` seams, which is
exactly what an SSH session has.
"""

from __future__ import annotations

import json
import sys
import time

from _kit import load as _load

from ..harness import bus, git, tools, write_text
from .base import Case, as_json

commands = _load("commands")

DESKTOP_HINTS = ("Desktop", "Swarm panel", "open the cockpit", "swarm panel")


def _seed_steps(room) -> tuple[int, list[int]]:
    done = int(bus.step_create(room.conn, room.scope_id, "landing-page", role_profile="coder", work_packet={"objective": "landing page"}))
    pending = [
        int(bus.step_create(room.conn, room.scope_id, f"pending-{i}", role_profile="coder", work_packet={"objective": f"pending {i}"}))
        for i in range(2)
    ]
    bus.step_mark_done(room.conn, room.scope_id, done, "done")
    with room.conn:
        room.conn.commit()
    return done, pending


def _seed_approval(room) -> int:
    with room.conn:
        cursor = room.conn.execute(
            "INSERT INTO pending_external_actions "
            "(scope_id, epoch_num, actor_session, tool_name, args_json, args_sha256, tier, reason, status, created_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                room.scope_id,
                1,
                "coder-1",
                "terminal",
                json.dumps({"command": "git push origin main"}),
                "c" * 64,
                3,
                "push to main",
                "pending",
                time.time(),
            ),
        )
        return int(cursor.lastrowid)


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch("Ship the old checkout flow", paths=["README.md"], profile="P5")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")
    _done_step, pending_steps = _seed_steps(room)

    # A terminal host: commands + a dispatch bridge to the real handlers. Nothing else.
    dispatched: list[tuple[str, dict]] = []

    def _dispatch(name: str, args: dict, session_id: str = "", **kw):
        dispatched.append((name, dict(args)))
        handler = getattr(tools, name, None)
        if not callable(handler):
            raise RuntimeError(f"no handler for {name}")
        return handler(args, session_id=session_id, **kw)

    room.ctx.dispatch_tool = _dispatch  # type: ignore[attr-defined]
    case.check("ctx_has_no_rest_surface", not hasattr(room.ctx, "rest") and not hasattr(room.ctx, "socket"), "no ctx.rest / ctx.socket")
    case.check("swarm_command_registered", "swarm" in getattr(room.ctx, "commands", {}), as_json(sorted(getattr(room.ctx, "commands", {})))[:200])
    case.check("swarm_goal_command_registered", "swarm-goal" in getattr(room.ctx, "commands", {}), as_json(sorted(getattr(room.ctx, "commands", {})))[:200])

    outputs: dict[str, str] = {}

    # ── UX-03: mid-flight course correction from the terminal ────────────────
    goal_handler = commands._make_swarm_goal_handler(room.ctx)
    corrected = goal_handler("Ship the new onboarding flow with a tour", session_id=room.owner)
    outputs["swarm-goal"] = corrected
    case.check("course_correction_acknowledged", "Course corrected" in corrected, corrected[:300])
    case.check("course_correction_names_the_new_goal", "Ship the new onboarding flow" in corrected, corrected[:300])
    case.check("course_correction_says_what_it_kept", "kept" in corrected.lower() and "replanned" in corrected.lower(), corrected[:400])
    campaign_opens = [a for n, a in dispatched if a.get("action") == "campaign_open"]
    case.check("goal_change_alone_opens_no_campaign", not campaign_opens, as_json(campaign_opens)[:200])

    with room.conn:
        anchor = json.loads(str(room.conn.execute("SELECT vision_anchor_json FROM scopes WHERE scope_id=?", (room.scope_id,)).fetchone()[0] or "{}"))
        statuses = {
            int(r["step_id"]): str(r["status"])
            for r in room.conn.execute("SELECT step_id, status FROM steps WHERE scope_id=?", (room.scope_id,)).fetchall()
        }
        steer_row = room.conn.execute(
            "SELECT body, pinned, urgency FROM messages WHERE scope_id=? AND kind='steer' ORDER BY id DESC LIMIT 1",
            (room.scope_id,),
        ).fetchone()
    case.extras["ux03"] = {"anchor_goal": anchor.get("goal"), "pinned": int((steer_row or {})["pinned"] or 0) if steer_row else 0}
    case.check("vision_anchor_rewritten", anchor.get("goal") == "Ship the new onboarding flow with a tour", as_json(anchor)[:300])
    case.check("anchor_records_the_previous_goal", anchor.get("previous_goal") == "Ship the old checkout flow", as_json(anchor)[:200])
    case.check("finished_work_is_kept", statuses.get(_done_step) == "done", as_json(statuses))
    case.check("unstarted_work_is_replanned", all(statuses.get(s) == "skipped" for s in pending_steps), as_json(statuses))
    case.check("one_pinned_course_correction_steer", bool(steer_row) and "[Course Correction]" in str(steer_row["body"]) and int(steer_row["pinned"]) == 1, as_json(dict(steer_row) if steer_row else {})[:300])

    # ── UX-05: Tier-3 approval from the terminal ─────────────────────────────
    approval_id = _seed_approval(room)
    swarm = room.ctx.commands["swarm"]["fn"]
    approved = swarm(f"approve #{approval_id}", session_id=room.owner)
    outputs["approve"] = approved
    case.check("approval_granted_from_cli", "Approval granted" in approved, approved[:300])
    with room.conn:
        status = room.conn.execute("SELECT status FROM pending_external_actions WHERE id=?", (approval_id,)).fetchone()
        receipt = bus.host_approval_receipt(room.conn, room.scope_id, approval_id)
    case.check("approval_row_is_approved", str((status or {})["status"] if status else "") == "approved", str(status))
    case.check("approval_carries_an_operator_receipt", bool(receipt) and receipt.get("actor_session") == "host-cli-operator", as_json(receipt)[:300])

    # ── UX-06: the blocked question is answered and the lane is woken ────────
    question = json.loads(
        tools.hive_post(
            {"kind": "need_decision", "to": "human", "message": "Should we drop Python 3.10 before the release?"},
            session_id=room.owner,
        )
    )
    case.check("needs_you_posted", bool(question.get("ok")), as_json(question)[:300])
    replied = swarm("reply Keep 3.10 for now, ship the notes.", session_id=room.owner)
    outputs["reply"] = replied
    case.check("reply_answered_from_cli", "Decision answered" in replied, replied[:300])
    from ..harness import projection

    body = projection.state_payload(room.conn, room.root_id or room.scope_id, viewer=room.owner, board_limit=20)
    case.check("needs_you_is_clear_after_reply", not body.get("needs_you"), as_json(body.get("needs_you"))[:200])
    with room.conn:
        answered = room.conn.execute(
            "SELECT resolved_ts, resolved_by FROM messages WHERE scope_id=? AND kind='need_decision' ORDER BY id DESC LIMIT 1",
            (room.scope_id,),
        ).fetchone()
    case.check("question_row_is_resolved", bool(answered) and answered["resolved_ts"] is not None, as_json(dict(answered) if answered else {})[:200])

    # A plain Primary reply (no slash command) settles the single pending question too.
    tools.hive_post({"kind": "need_decision", "to": "human", "message": "Postgres or SQLite?"}, session_id=room.owner)
    plain = commands.resolve_needs_you(room.owner, "SQLite, keep it simple.")
    outputs["plain-reply"] = json.dumps(plain, sort_keys=True)
    case.check("plain_primary_reply_resolves_needs_you", bool(plain.get("ok")) and bool(plain.get("message_id")), as_json(plain)[:300])

    # ── zero Desktop dependency ──────────────────────────────────────────────
    joined = "\n".join(outputs.values())
    case.extras["cli"] = {"outputs": {k: len(v) for k, v in outputs.items()}, "dispatched": [n for n, _a in dispatched]}
    case.check("no_desktop_dead_ends", not any(h in joined for h in DESKTOP_HINTS), joined[:400])
    case.check("no_http_route_was_used", all(name.startswith("hive_") for name, _a in dispatched), as_json([n for n, _a in dispatched]))
    desktop_modules = [
        name
        for name in sys.modules
        if "desktop" in name.lower()
        and "swarm" not in name.lower()
        # Host Hermes builtin tool modules (``tools.desktop_ui`` etc.) are loaded by the host
        # tool registry, not by the plugin's CLI steering path; ignore that namespace.
        and not name.startswith("tools.")
    ]
    case.check("no_desktop_module_loaded", not desktop_modules, as_json(desktop_modules)[:200])
    case.check("every_action_answered_typed", all(v and "Traceback" not in v for v in outputs.values()), as_json({k: len(v) for k, v in outputs.items()}))

    verdict = room.lane("verifier-1", role="verifier")
    passed = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "landing-page",
            "summary": "the terminal-driven correction left the finished work intact",
            "evidence": ["README.md"],
        },
    )
    case.check("independent_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])
    case.check("verifier_session_bound", bool(verdict), str(verdict))

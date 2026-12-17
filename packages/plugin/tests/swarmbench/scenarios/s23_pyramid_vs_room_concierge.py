"""Row 23 — Pyramid default keeps human contact on Primary/@coordinator; opt-in room unlocks /swarm say; /swarm init and dry-run."""

from __future__ import annotations

import json
import re
import time

from _kit import PLUGIN_DIR, load

from ..harness import bus, git, tools, write_text
from .base import Case, Scenario, as_json

commands = load("commands")
cascade = load("_spaces.cascade")
policies = load("policies")

NUMBER = 23
TITLE = "Default pyramid keeps User <-> Primary <-> @coordinator; opt-in room unlocks direct /swarm say; /swarm init and dry-run"
ROW = "Wave 28.6 Pyramid vs. Room & Concierge: default pyramid chain, opt-in room direct /say @agent, ctx.ask_choice /swarm init, /swarm dry-run"
KIND = "git"
PROFILE = "P5"


def _manifest_section(text: str, key: str) -> str:
    match = re.search(rf"^  {re.escape(key)}:\n(?:    .*\n?)+", text, re.MULTILINE)
    return match.group(0) if match else ""


def _run(room, case: Case) -> None:
    write_text(room.project, "AGENTS.md", "# agents\n")
    write_text(room.project, "src/auth.py", "def rotate():\n    return 'v1'\n")
    write_text(room.project, "src/session.py", "def session():\n    return 'v1'\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    manifest = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    mode_section = _manifest_section(manifest, "interaction_mode")
    case.check(
        "plugin_schema_defaults_to_pyramid",
        "type: string" in mode_section
        and "choices: [pyramid, room]" in mode_section
        and "default: pyramid" in mode_section
        and policies.CONFIG_CHOICES.get("interaction_mode") == ("pyramid", "room")
        and policies.CONFIG_DEFAULTS.get("interaction_mode") == "pyramid"
        and policies.resolve_interaction_mode(room.project) == "pyramid",
        as_json({"schema": mode_section[:240], "resolved": policies.resolve_interaction_mode(room.project)})[:400],
    )

    dispatched: list[tuple[str, dict, str]] = []

    def _dispatch(name: str, args: dict | None = None, session_id: str = "", **kw):
        dispatched.append((name, dict(args or {}), session_id))
        handler = getattr(tools, name, None)
        if callable(handler):
            return handler(dict(args or {}), session_id=session_id, **kw)
        return json.dumps({"ok": True})

    room.ctx.dispatch_tool = _dispatch  # type: ignore[attr-defined]
    handler = room.ctx.commands["swarm"]["fn"]

    # ── /swarm dry-run on a clean pyramid project: zero tokens, cast, mode, rubric, spend ──
    started = time.monotonic()
    dry_pyramid = handler("dry-run tune the gpu kernel benchmark on the devbox", session_id=room.owner)
    elapsed_pyramid = time.monotonic() - started
    case.extras["dry_run_pyramid"] = {"ms": int(elapsed_pyramid * 1000), "out": dry_pyramid[:800]}
    case.check(
        "dry_run_is_a_fast_zero_token_preview",
        elapsed_pyramid < 2.0
        and "nothing started, 0 tokens spent" in dry_pyramid
        and "tune the gpu kernel benchmark on the devbox" in dry_pyramid
        and "budget 2000 ms, zero tokens" in dry_pyramid
        and not dispatched,
        f"elapsed={elapsed_pyramid:.3f}s dispatched={len(dispatched)} out={dry_pyramid[:300]}",
    )
    case.check(
        "dry_run_defaults_to_pyramid_cast_rubric_and_spend",
        "interaction pyramid" in dry_pyramid
        and "@coder" in dry_pyramid
        and "@verifier" in dry_pyramid
        and "estimate" in dry_pyramid
        and "cap off (0 = unlimited)" in dry_pyramid
        and "standard" in dry_pyramid,
        dry_pyramid[:450],
    )

    # ── default pyramid scope: human contact stays User <-> Primary <-> @coordinator ──
    payload = room.launch("Ship the auth rotation flow", paths=["src/auth.py"], profile="P5")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")
    contract = dict(payload.get("interaction_mode_contract") or {})
    case.extras["pyramid_contract"] = contract
    case.check(
        "launch_defaults_to_pyramid_contract",
        payload.get("interaction_mode") == "pyramid"
        and contract.get("human_contact_chain") == "User <-> Primary <-> @coordinator"
        and contract.get("subagents_may_message_human") is False
        and contract.get("direct_human_to_worker") is False
        and contract.get("group_room_enabled") is False
        and contract.get("human_direct_say") is False
        and "Tier-3" in str(contract.get("needs_you_policy") or ""),
        as_json(contract)[:450],
    )

    owner_pre = room.ctx.hooks["pre_llm_call"](
        session_id=room.owner,
        platform="desktop",
        user_message="Please fix the auth bug",
    )
    text_owner = str((owner_pre or {}).get("context") or "")
    case.extras["pyramid_primary_pre"] = text_owner[:700]
    case.check(
        "pyramid_primary_directive_keeps_the_human_chain",
        "Interaction mode: PYRAMID" in text_owner
        and "User <-> Primary <-> @coordinator" in text_owner
        and "subagents never message the human directly" in text_owner
        and "needs_you only on genuine product ambiguity or Tier-3" in text_owner
        and "/swarm say" not in text_owner,
        text_owner[:450],
    )

    worker = room.lane("coder-1", role="coder", paths=["src/auth.py"])
    worker_pre = room.ctx.hooks["pre_llm_call"](session_id=worker, platform="subagent")
    text_worker = str((worker_pre or {}).get("context") or "")
    case.check(
        "pyramid_teammate_directive_forbids_direct_human_contact",
        "You are a teammate/subagent" in text_worker
        and "never message the human directly" in text_worker
        and "Concierge" not in text_worker,
        text_worker[:400],
    )

    dispatched.clear()
    say_pyramid = handler("say @coder-1 keep the API stable", session_id=room.owner)
    case.extras["say_pyramid"] = say_pyramid[:500]
    case.check(
        "pyramid_say_refuses_and_posts_nothing",
        "off in pyramid mode" in say_pyramid
        and "interaction_mode: room" in say_pyramid
        and not dispatched,
        f"dispatched={as_json(dispatched)[:150]} out={say_pyramid[:300]}",
    )

    # ── /swarm init uses ctx.ask_choice and persists room mode into project.yaml ──
    ask_log: list[tuple[str, list]] = []
    answers = ["room", "link"]

    def _ask_choice(question: str, choices: list):
        ask_log.append((question, list(choices or [])))
        return answers.pop(0) if answers else None

    room.ctx.ask_choice = _ask_choice  # type: ignore[attr-defined]
    init_out = handler("init", session_id=room.owner)
    project_yaml = room.project / ".swarm" / "project.yaml"
    saved_text = project_yaml.read_text(encoding="utf-8") if project_yaml.is_file() else ""
    case.extras["init"] = {"asks": len(ask_log), "out": init_out[:500]}
    case.check(
        "swarm_init_asks_via_ctx_ask_choice",
        len(ask_log) == 2
        and "Interaction mode" in ask_log[0][0]
        and any(isinstance(c, dict) and c.get("value") == "room" for c in ask_log[0][1])
        and "Link existing instruction files" in ask_log[1][0],
        as_json([(q, [c.get("value") if isinstance(c, dict) else c for c in ch]) for q, ch in ask_log])[:400],
    )
    case.check(
        "swarm_init_persists_room_mode_and_links_instructions",
        "Swarm workspace initialized" in init_out
        and "mode        room" in init_out
        and "saved to .swarm/project.yaml" in init_out
        and "linked into .swarm/wiki/INSTRUCTIONS.md" in init_out
        and "interaction_mode: room" in saved_text
        and (room.project / ".swarm" / "wiki" / "INSTRUCTIONS.md").is_file(),
        init_out[:450],
    )

    # ── opt-in room mode changes the directives and unlocks direct /swarm say @agent ──
    cascade.invalidate_cascade_cache()
    case.check(
        "room_mode_opt_in_resolves_in_cascade",
        policies.resolve_interaction_mode(room.project) == "room",
        policies.resolve_interaction_mode(room.project),
    )

    owner_room_pre = room.ctx.hooks["pre_llm_call"](
        session_id=room.owner,
        platform="desktop",
        user_message="Please check the deploy",
    )
    text_owner_room = str((owner_room_pre or {}).get("context") or "")
    case.check(
        "room_primary_directive_enables_direct_group_interaction",
        "Interaction mode: ROOM" in text_owner_room
        and "Direct human/group interaction is enabled" in text_owner_room
        and "/swarm say @<agent|all>" in text_owner_room
        and "PYRAMID" not in text_owner_room,
        text_owner_room[:450],
    )

    worker_room_pre = room.ctx.hooks["pre_llm_call"](session_id=worker, platform="subagent")
    text_worker_room = str((worker_room_pre or {}).get("context") or "")
    case.check(
        "room_teammate_directive_allows_direct_room_reply",
        "Interaction mode: ROOM" in text_worker_room
        and "may reply directly in the group room" in text_worker_room
        and "never message the human directly" not in text_worker_room,
        text_worker_room[:450],
    )

    dispatched.clear()
    say_room = handler("say @coder-1 keep the API stable", session_id=room.owner)
    post_calls = [call for call in dispatched if call[0] == "hive_post"]
    with room.conn:
        message_row = room.conn.execute(
            "SELECT kind, body, to_session FROM messages WHERE scope_id=? AND kind='steer' ORDER BY id DESC LIMIT 1",
            (room.scope_id,),
        ).fetchone()
    case.extras["say_room"] = {"out": say_room[:300], "calls": [c[0] for c in dispatched]}
    case.check(
        "room_say_delivers_direct_steer_to_agent",
        "said to @coder-1 in the room" in say_room
        and len(post_calls) == 1
        and post_calls[0][1].get("to") == "@coder-1"
        and post_calls[0][1].get("kind") == "steer"
        and post_calls[0][1].get("message") == "keep the API stable",
        as_json(post_calls)[:400],
    )
    case.check(
        "room_say_is_persisted_on_the_bus",
        bool(message_row)
        and str(message_row["kind"]) == "steer"
        and str(message_row["body"]) == "keep the API stable"
        and "coder-1" in str(message_row["to_session"]),
        as_json(dict(message_row) if message_row else {})[:300],
    )

    dispatched.clear()
    started_room = time.monotonic()
    dry_room = handler("dry-run add a settings page with tests", session_id=room.owner)
    elapsed_room = time.monotonic() - started_room
    case.check(
        "dry_run_reflects_room_mode_without_dispatching",
        elapsed_room < 2.0
        and "nothing started, 0 tokens spent" in dry_room
        and "add a settings page with tests" in dry_room
        and "interaction room" in dry_room
        and "budget 2000 ms, zero tokens" in dry_room
        and not dispatched,
        f"elapsed={elapsed_room:.3f}s dispatched={len(dispatched)} out={dry_room[:300]}",
    )

    # ── finish the swarm work so close is verified with survival 1.0 ──
    room.write("coder-1", "src/auth.py", "def rotate():\n    return 'rotated'\n")
    coder_one = room.submit("coder-1", summary="rotate returns rotated", files=["src/auth.py"])
    case.check("coder_lane_submitted", bool(coder_one.get("ok")), as_json(coder_one)[:300])

    room.lane("coder-2", role="coder", paths=["src/session.py"])
    room.write("coder-2", "src/session.py", "def session():\n    return 'current'\n")
    coder_two = room.submit("coder-2", summary="session helper returns current", files=["src/session.py"])
    case.check("second_lane_submitted", bool(coder_two.get("ok")), as_json(coder_two)[:300])

    verdict = room.lane("verifier-1", role="verifier")
    case.check("verifier_lane_present", bool(verdict), str(verdict))
    passed = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "rotation and session helpers verified; pyramid/room directives and commands checked",
            "evidence": ["src/auth.py", "src/session.py"],
        },
    )
    case.check(
        "independent_verdict_recorded",
        bool(passed.get("ok")) and str(passed.get("verdict") or "") == "PASS",
        as_json(passed)[:300],
    )


def run(room, case: Case) -> None:
    prev_override = dict(commands._RUN_INTERACTION_OVERRIDE)
    commands._RUN_INTERACTION_OVERRIDE.clear()
    cascade.invalidate_cascade_cache()
    try:
        _run(room, case)
    finally:
        commands._RUN_INTERACTION_OVERRIDE.clear()
        commands._RUN_INTERACTION_OVERRIDE.update(prev_override)
        cascade.invalidate_cascade_cache()


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)

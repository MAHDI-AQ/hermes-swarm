"""Real Hermes PluginManager integration probe for swarm-bus.

Copies the plugin into a temporary HERMES_HOME, enables only that user
plugin, and verifies the real manager end to end: registration surface,
hook firing, tool dispatch through the registry with caller-session
identity, the one-room-per-session topology (nested helpers join the lead's
room), member cursor semantics, parent need_decision notices, the /swarm
slash command against the live session context, and departure capture.
Run with the Hermes source on PYTHONPATH.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]


def main() -> None:
    temp_parent = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "Temp"
    temp_parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="swarm-bus-probe-", dir=temp_parent) as raw:
        home = Path(raw) / "hermes"
        installed = home / "plugins" / "swarm-bus"
        shutil.copytree(
            PLUGIN_DIR,
            installed,
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "tests"),
        )
        (home / "config.yaml").write_text(
            "plugins:\n  enabled:\n    - swarm-bus\n  entries:\n    swarm-bus:\n"
            "      allow_gateway_injection: true\n",
            encoding="utf-8",
        )
        os.environ["HERMES_HOME"] = str(home)

        from hermes_cli.plugins import PluginManager

        manager = PluginManager()
        manager.discover_and_load()

        # A fake TUI/desktop injection host so the launcher path is exercised
        # end to end without a running app.
        captured_injects: list[dict] = []
        manager.set_tui_message_injector(
            object(), lambda **kw: (captured_injects.append(kw), True)[1],
        )

        # registration surface
        from tools.registry import registry

        scope = manager.scope_key
        for tool in ("swarm_post", "swarm_inbox", "swarm_board", "swarm_claim", "swarm_status"):
            entry = registry.get_entry(tool, scope=scope)
            assert entry is not None, f"tool missing: {tool}"
        assert {
            "swarm_post", "swarm_inbox", "swarm_board", "swarm_claim", "swarm_status"
        } <= set(manager._plugin_tool_names)
        for hook in ("subagent_start", "subagent_stop", "transform_tool_result", "pre_llm_call"):
            assert manager._hooks.get(hook), f"hook missing: {hook}"
        assert "swarm" in manager._plugin_commands
        assert "swarm-bus:swarm-cooperation" in manager._plugin_skills

        # lifecycle: two children join the same room
        manager.invoke_hook(
            "subagent_start", parent_session_id="probe-parent", parent_turn_id="turn-1",
            child_session_id="probe-child-a", child_subagent_id="sub-a",
            child_role="orchestrator", child_goal="explore north",
        )
        manager.invoke_hook(
            "subagent_start", parent_session_id="probe-parent", parent_turn_id="turn-1",
            child_session_id="probe-child-b", child_subagent_id="sub-b",
            child_role="orchestrator", child_goal="record findings",
        )

        # tool dispatch through the registry with caller-session identity

        posted = json.loads(
            registry.dispatch(
                "swarm_post",
                {"kind": "finding", "subject": "Ore vein", "body": "north wall"},
                session_id="probe-child-a",
                task_id="task-a",
            )
        )
        assert posted.get("ok") is True, posted
        assert posted.get("swarm_id") == "probe-parent", posted

        box = json.loads(
            registry.dispatch("swarm_inbox", {}, session_id="probe-child-b", task_id="task-b")
        )
        assert box.get("ok") is True and box.get("count") == 1, box
        assert box["messages"][0]["subject"] == "Ore vein"

        # ONE room per session: a nested helper joins the lead's room, and it
        # never inherits a pre-join backlog.
        manager.invoke_hook(
            "subagent_start", parent_session_id="probe-child-a", parent_turn_id="turn-1a",
            child_session_id="probe-grand", child_subagent_id="sa-0-0",
            child_role="leaf", child_goal="nested helper work",
        )
        status_grand = json.loads(
            registry.dispatch("swarm_status", {}, session_id="probe-grand", task_id="task-g")
        )
        assert status_grand.get("ok") is True, status_grand
        assert status_grand.get("swarm_id") == "probe-parent", status_grand
        assert json.loads(
            registry.dispatch("swarm_inbox", {}, session_id="probe-grand", task_id="task-g")
        ).get("count") == 0, "grandchild must not inherit pre-join backlog"
        # mail sent after it joined does arrive
        registry.dispatch(
            "swarm_post",
            {"kind": "directive", "subject": "Helper", "body": "build the parser"},
            session_id="probe-child-a", task_id="task-a",
        )
        grand_box = json.loads(
            registry.dispatch("swarm_inbox", {}, session_id="probe-grand", task_id="task-g")
        )
        assert grand_box.get("count") == 1, grand_box

        claimed = json.loads(
            registry.dispatch(
                "swarm_claim", {"action": "claim", "item": "north-wall"},
                session_id="probe-child-a", task_id="task-a",
            )
        )
        assert claimed.get("ok") is True, claimed
        rival = json.loads(
            registry.dispatch(
                "swarm_claim", {"action": "claim", "item": "north-wall"},
                session_id="probe-child-b", task_id="task-b",
            )
        )
        assert rival.get("ok") is False, rival
        renew = json.loads(
            registry.dispatch(
                "swarm_claim", {"action": "claim", "item": "north-wall"},
                session_id="probe-child-a", task_id="task-a",
            )
        )
        assert renew.get("ok") is True, renew

        status = json.loads(
            registry.dispatch("swarm_status", {}, session_id="probe-parent", task_id="task-p")
        )
        assert status.get("ok") is True and status.get("members_active") == 3, status

        # mail notice on an unrelated tool result for the child with unread mail
        # (drain first so the following post is the only unread item)
        registry.dispatch("swarm_inbox", {}, session_id="probe-child-b", task_id="task-b")
        registry.dispatch(
            "swarm_post",
            {"kind": "directive", "subject": "Move", "body": "go south"},
            session_id="probe-parent", task_id="task-p",
        )
        fresh = manager.invoke_hook(
            "transform_tool_result", tool_name="terminal", args={"command": "ls"},
            result="file list", session_id="probe-child-b", task_id="task-b",
            status="ok", duration_ms=3, tool_call_id="tc3", turn_id="t1",
            api_request_id="api1",
        )
        assert fresh and "[swarm-bus] 1 unread message" in fresh[0], fresh

        # parent poke: findings stay silent, need_decision taps the orchestrator,
        # reading clears it
        registry.dispatch(
            "swarm_post",
            {"kind": "finding", "subject": "FYI", "body": "just informing"},
            session_id="probe-child-b", task_id="task-b",
        )
        assert not manager.invoke_hook(
            "transform_tool_result", tool_name="terminal", args={}, result="x",
            session_id="probe-parent", status="ok",
        ), "parent must not be poked for findings"
        registry.dispatch(
            "swarm_post",
            {"kind": "need_decision", "subject": "Decide", "body": "pick A or B"},
            session_id="probe-child-b", task_id="task-b",
        )
        parent_notice = manager.invoke_hook(
            "transform_tool_result", tool_name="terminal", args={}, result="x",
            session_id="probe-parent", status="ok",
        )
        assert parent_notice and "1 unread decision request" in parent_notice[0], parent_notice
        registry.dispatch("swarm_inbox", {}, session_id="probe-parent", task_id="task-p")
        assert not manager.invoke_hook(
            "transform_tool_result", tool_name="terminal", args={}, result="x",
            session_id="probe-parent", status="ok",
        ), "parent must be quiet after reading"

        # /swarm slash command against the live session context
        os.environ["HERMES_SESSION_ID"] = "probe-parent"
        handler = manager._plugin_commands["swarm"]["handler"]
        digest_status = handler("status")
        assert "Swarm probe-parent" in digest_status, digest_status
        assert "probe-child-b"[-8:] in digest_status or "child-b" in digest_status, digest_status
        digest_ref = handler("probe-parent")
        assert "Swarm probe-parent" in digest_ref, digest_ref
        assert "no swarm matches" in handler("zzzzzz"), handler("zzzzzz")
        # bare /swarm LAUNCHES: a real turn is queued via the plugin injection host
        launched = handler("")
        assert "launch queued" in launched, launched
        assert captured_injects and captured_injects[-1]["session_key"] == "probe-parent", captured_injects
        assert "Start a cooperating swarm" in captured_injects[-1]["content"]
        assert "this session's current work" in captured_injects[-1]["content"]
        launched_goal = handler("start a build now")
        assert "launch queued" in launched_goal, launched_goal
        assert "this goal: start a build now" in captured_injects[-1]["content"]
        assert "START a swarm" in handler("help")

        # departure captured
        manager.invoke_hook(
            "subagent_stop", parent_session_id="probe-parent",
            child_session_id="probe-child-a", child_role="orchestrator",
            child_summary="mapped the north vein", child_status="completed",
            tool_call_history=[], duration_ms=1200,
        )
        after = json.loads(
            registry.dispatch("swarm_status", {}, session_id="probe-parent", task_id="task-p")
        )
        assert after.get("members_active") == 2, after
        assert any(
            str(n.get("key", "")).startswith("departed:") for n in after.get("notes", [])
        ), after

        print(
            json.dumps(
                {
                    "plugin": "swarm-bus",
                    "version": "1.1.3",
                    "tools": 5,
                    "hooks": 4,
                    "command": "swarm",
                    "skill": "swarm-bus:swarm-cooperation",
                    "one_room_per_session": True,
                    "nested_helper_joins_room": True,
                    "no_pre_join_backlog": True,
                    "dispatch_roundtrip": True,
                    "claim_exclusion_and_renew": True,
                    "child_mail_notice": True,
                    "parent_need_decision_poke": True,
                    "slash_command_session_resolution": True,
                    "departure_capture": True,
                },
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()

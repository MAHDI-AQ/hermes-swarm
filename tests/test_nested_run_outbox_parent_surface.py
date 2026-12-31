"""Nested-run outbox surfacing: worker-staged outbox actions must appear at ancestor runs.

In a nested pyramid (boss -> coordinator -> leads -> workers), workers submit their
WorkPacketResult to their SUB-run, so outbox items are stored under the sub-run's
run_id. Ancestor runs must surface those pending items (state payload) and
swarm_control(approve_outbox/dismiss_outbox) must be effective over them.
"""

from __future__ import annotations

from pathlib import Path

from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_store


def _plan(host: TestHost, goal: str, root: Path, packets: list[dict], parent_run_id: str | None = None) -> str:
    args: dict = {"goal": goal, "workspace_root": str(root), "packets": packets}
    if parent_run_id:
        args["parent_run_id"] = parent_run_id
    plan = host.call_tool("swarm_plan", args)
    assert isinstance(plan, dict) and plan.get("ok") is not False, plan
    return str(plan["run_id"])


def test_nested_worker_outbox_surfaces_at_parent_and_approve_outbox_is_effective(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    services = FakeServices(session_id="sess-nested-ob", cwd=proj)
    with TestHost(plugin, services=services) as host:
        store = swarm_store.get_store(services)

        # Nested pyramid: boss (P) -> coordinator (C) -> worker (G).
        pid = _plan(host, "Boss mission", proj, [{"worker_id": "boss1", "goal": "Coordinate"}])
        cid = _plan(host, "Coordinator mission", proj, [{"worker_id": "lead1", "goal": "Lead"}], parent_run_id=pid)
        gid = _plan(
            host,
            "Worker mission",
            proj,
            [{"worker_id": "w1", "goal": "Do work", "owned_paths": ["out.txt"]}],
            parent_run_id=cid,
        )

        (proj / "out.txt").write_text("done\n", encoding="utf-8")
        sub = host.call_tool(
            "swarm_submit",
            {
                "run_id": gid,
                "worker_id": "w1",
                "status": "completed",
                "summary": "Work done",
                "changed_files": ["out.txt"],
                "outbox_actions": [{"action_type": "deploy", "summary": "Restart service after review"}],
            },
        )
        assert len(sub["staged_outbox_ids"]) == 1

        # The boss (top-level parent) surfaces the nested worker's pending item.
        p_status = host.call_tool("swarm_status", {"run_id": pid})
        assert p_status["run"]["outbox_pending_count"] == 1
        assert p_status["outbox_pending"][0]["run_id"] == gid
        # The intermediate coordinator surfaces it too.
        c_status = host.call_tool("swarm_status", {"run_id": cid})
        assert c_status["run"]["outbox_pending_count"] == 1

        # approve_outbox at the parent is effective over descendant items.
        dec = host.call_tool("swarm_control", {"action": "approve_outbox", "run_id": pid})
        assert dec["updated_count"] == 1
        assert store.list_outbox_items(gid)[0]["status"] == "approved"

        p_after = host.call_tool("swarm_status", {"run_id": pid})
        assert p_after["run"]["outbox_pending_count"] == 0
        assert p_after["run"]["outbox_approved_count"] == 1
        assert p_after["outbox_recent"][0]["status"] == "approved"

        # item_ids-scoped approval from the parent targets a descendant item only.
        store.add_outbox_items(
            [{"item_id": "ob-nested-2", "run_id": gid, "worker_id": "w1", "action_type": "notify", "summary": "ping ops"}]
        )
        dec2 = host.call_tool("swarm_control", {"action": "approve_outbox", "run_id": pid, "item_ids": ["ob-nested-2"]})
        assert dec2["updated_count"] == 1
        assert {i["item_id"]: i["status"] for i in store.list_outbox_items(gid)}["ob-nested-2"] == "approved"

        # dismiss_outbox from the parent works on descendants too.
        store.add_outbox_items(
            [{"item_id": "ob-nested-3", "run_id": gid, "worker_id": "w1", "action_type": "notify", "summary": "ping ops"}]
        )
        dec3 = host.call_tool("swarm_control", {"action": "dismiss_outbox", "run_id": pid, "item_ids": ["ob-nested-3"]})
        assert dec3["updated_count"] == 1
        assert {i["item_id"]: i["status"] for i in store.list_outbox_items(gid)}["ob-nested-3"] == "dismissed"

        # Isolation: an unrelated run never sees or decides nested items.
        uid = _plan(host, "Unrelated mission", proj, [{"worker_id": "u1", "goal": "Other"}])
        u_status = host.call_tool("swarm_status", {"run_id": uid})
        assert u_status["run"]["outbox_pending_count"] == 0
        dec4 = host.call_tool("swarm_control", {"action": "approve_outbox", "run_id": uid, "item_ids": ["ob-nested-2"]})
        assert dec4["updated_count"] == 0


def test_outbox_scope_is_cycle_safe_and_terminates(tmp_path: Path) -> None:
    """A malformed parent_run_id cycle (not creatable via tools) must not hang scope walks."""
    proj = tmp_path / "proj"
    proj.mkdir()
    services = FakeServices(session_id="sess-ob-cycle", cwd=proj)
    store = swarm_store.get_store(services)
    base = dict(
        session_id="sess-ob-cycle",
        goal="cycle",
        workspace_mode="non_git_workspace",
        effective_workspace_mode="shared_scoped",
        configured_workspace_mode="auto",
        project_root=str(proj),
        is_git_repo=False,
        max_concurrent_children=4,
        concurrency_source="hermes_default",
        scaling_mode="flat",
        tier_count=1,
        lead_count=0,
        workers_per_lead=0,
        depth=0,
        max_swarm_depth=2,
        max_total_packets=8,
        packet_timeout_s=600,
        prefix_sha256="",
        budget_directive="",
    )
    store.create_run(run_id="run-cycle-a", parent_run_id="run-cycle-b", **base)
    store.create_run(run_id="run-cycle-b", parent_run_id="run-cycle-a", **base)

    scope = store.outbox_scope_run_ids("run-cycle-a")
    assert "run-cycle-a" in scope and "run-cycle-b" in scope
    payload = store.build_state_payload(run_id="run-cycle-a")
    assert payload["ok"] is True
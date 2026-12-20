"""Row 43 — Wave 28.21A gateway callbacks, 8-hook Kanban sync, Watchtower blueprints and sandboxes.

* Slack/Telegram/Discord/Teams/Matrix callbacks are pattern-scoped to ``^swarm:``: core
  ``approval:``/``core:`` buttons are never acknowledged or swallowed, scoped approve callbacks
  resolve the real escalation, and privileged actions require a host-attested actor id;
* eight Kanban lifecycle hooks sync through ``ctx.dispatch_tool('kanban_*')`` carrying the
  profile without private host references (failures are isolated, never raised);
* ``register(ctx)`` native-surface wiring registers ``state``/``surfaces``/``sandbox`` RPCs,
  the ``swarm`` CLI, scoped platform handlers, Kanban hooks and the Watchtower + Standup
  automation blueprints;
* all seven sandbox backends probe, ``auto`` selects local with a docker fallback, unknown
  backends fail typed, and a docker burst plan yields isolated slots.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, Scenario, as_json

init = load("__init__")
cards = load("_host.messaging_cards")
kanban = load("_host.kanban_sync")
sandbox = load("_host.sandbox_burst")


class _FakeKanbanCtx:
    profile_name = "work"

    def __init__(self, *, fail: bool = False) -> None:
        self.hooks: dict[str, object] = {}
        self.calls: list[tuple[str, dict]] = []
        self.fail = fail

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def dispatch_tool(self, name, args=None):
        self.calls.append((name, dict(args or {})))
        if self.fail:
            raise RuntimeError("board offline")
        return json.dumps({"ok": True, "task": {"id": (args or {}).get("id")}})


class _NativeCtx:
    profile_name = "work"

    def __init__(self) -> None:
        self.hooks: dict[str, object] = {}
        self.rpcs: dict[str, object] = {}
        self.cli: list[tuple] = []
        self.slack: list[tuple] = []
        self.platforms: list[tuple] = []
        self.blueprints: list[dict] = []
        self.calls: list[tuple] = []

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_rpc(self, name, fn):
        self.rpcs[name] = fn

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, description=""):
        self.cli.append((name, help, setup_fn, handler_fn))

    def register_slack_action_handler(self, action_id, callback):
        self.slack.append((action_id, callback))

    def register_platform_handler(self, platform, factory):
        self.platforms.append((platform, factory))

    def register_automation_blueprint(self, **kwargs):
        self.blueprints.append(dict(kwargs))

    def dispatch_tool(self, name, args=None):
        self.calls.append((name, dict(args or {})))
        return json.dumps({"ok": True})


def _settle(room, case: Case) -> None:
    with room.conn:
        for step in room.step_rows():
            role = str(step.get("role_profile") or "").lower()
            if role in ("coordinator", "verifier"):
                continue
            if str(step.get("status") or "") != "done":
                room.conn.execute(
                    "UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?",
                    (room.scope_id, step["step_id"]),
                )
    room.conn.commit()
    verifier = next(
        (
            s
            for s in room.step_rows()
            if str(s.get("role_profile") or "").lower() == "verifier"
            and str(s.get("status") or "") != "done"
        ),
        None,
    )
    if verifier:
        room.lane(str(verifier["name"]), role="verifier")
        passed = room.submit(
            str(verifier["name"]),
            verdict="PASS",
            target="coder-1",
            summary="gateway callbacks, Kanban sync, blueprints and sandbox bursting verified",
            evidence=["README.md"],
        )
        case.check("verifier_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    room.launch("Ship gateway, Kanban and sandbox surfaces", paths=["README.md"], profile="P5")
    conn = room.conn
    scope = room.scope_id

    cards.reset_cards()
    kanban.reset_sync_state()
    prev_actor = os.environ.pop("HERMES_SESSION_ACTOR_ID", None)
    old_native_ctx = getattr(init, "_NATIVE_CTX", None)
    try:
        # ── pattern-scoped Slack/Telegram callbacks ─────────────────────────
        step_id = bus.step_create(conn, scope, name="approve-deploy-43", role_profile="coder")
        esc = bus.escalation_open(conn, scope, step_id=step_id, asked_by="", question="Approve deploy?", to="human")
        case.check("escalation_opened", esc.get("ok") is not False, as_json(esc)[:250])

        acked: list[int] = []

        async def _ack():
            acked.append(1)

        core = asyncio.run(
            cards.handle_slack_action(
                _ack,
                {"user": {"id": "owner_1"}, "scope_id": scope, "step_id": step_id},
                {"action_id": "approval:approve"},
            )
        )
        case.check("slack_core_button_not_swallowed", core.get("handled") is False and core.get("ok") is True and acked == [], as_json(core)[:250])
        scoped = asyncio.run(
            cards.handle_slack_action(
                _ack,
                {"user": {"id": "owner_1"}, "scope_id": scope, "step_id": step_id},
                {"action_id": "swarm:approve"},
            )
        )
        case.extras["slack_scoped"] = {k: scoped.get(k) for k in ("handled", "ok")}
        case.check("slack_scoped_approve_resolves_escalation", scoped.get("handled") is True and scoped.get("ok") is True and acked == [1] and scoped.get("card", {}).get("in_place") is True, as_json(scoped)[:400])
        case.check("scoped_card_buttons_are_namespaced", {b.get("id") for b in (scoped.get("card", {}).get("buttons") or [])} == {"swarm:option", "swarm:undo"}, as_json(scoped.get("card"))[:250])
        built = cards.build_progress_card("Progress", locale="ar")
        case.check("progress_card_localised_and_scoped", built["buttons"][0]["id"] == "swarm:approve" and built.get("locale") == "ar", as_json(built)[:250])
        case.check("action_scoping_predicate", cards.is_scoped_action("swarm:undo") is True and cards.is_scoped_action("core:undo") is False, "swarm: prefix")

        platform_results = {}
        for platform in ("telegram", "discord", "teams", "matrix"):
            p_step = bus.step_create(conn, scope, name=f"approve-{platform}-43", role_profile="coder")
            bus.escalation_open(conn, scope, step_id=p_step, asked_by="", question=f"Approve {platform}?", to="human")
            result = cards.handle_callback(
                platform,
                "swarm:approve",
                actor_id=room.owner,
                conn=conn,
                scope_id=scope,
                step_id=p_step,
            )
            foreign = cards.handle_callback(platform, "core:approve", actor_id="owner_1")
            platform_results[platform] = {
                "ok": result.get("handled") is True and result.get("ok") is True and result.get("resolved") is True and result.get("resolution", {}).get("ok") is True,
                "foreign_ignored": foreign.get("handled") is False,
            }
        case.extras["platforms"] = platform_results
        case.check("all_platform_callbacks_resolve_scoped_escalations", all(v["ok"] for v in platform_results.values()), as_json(platform_results))
        case.check("all_platform_callbacks_ignore_core_actions", all(v["foreign_ignored"] for v in platform_results.values()), as_json(platform_results))
        case.check("platform_event_observer_scoped", cards.handle_platform_event(platform="telegram", callback_data="core:x") is None and (cards.handle_platform_event(platform="telegram", callback_data="swarm:option", actor_id="owner_1", option="A") or {}).get("action") == "option", "event observer filters core")

        # privileged actions require host-attested actor id
        refused = cards.handle_callback("telegram", "swarm:approve")
        case.check("privileged_callback_requires_actor", refused.get("handled") is True and refused.get("ok") is False and refused.get("error_code") == "actor_required", as_json(refused)[:250])
        os.environ["HERMES_SESSION_ACTOR_ID"] = "owner_1"
        ok_actor = cards.handle_callback("slack", "swarm:undo", allowed_actors={"owner_1"})
        forbidden = cards.handle_callback("slack", "swarm:undo", actor_id="intruder", allowed_actors={"owner_1"})
        case.check("actor_attestation_allows_owner_and_refuses_intruder", ok_actor.get("ok") is True and ok_actor.get("actor_id") == "owner_1" and forbidden.get("ok") is False and forbidden.get("error_code") == "actor_forbidden", as_json({"ok": ok_actor, "forbidden": forbidden})[:300])
        os.environ.pop("HERMES_SESSION_ACTOR_ID", None)
        option = cards.handle_callback("discord", "swarm:option", payload={"option": "B"})
        case.check("unprivileged_option_needs_no_actor", option.get("ok") is True and option.get("answer") == "B", as_json(option)[:250])

        # ── 8-hook Kanban sync without private host refs ──────────────────────
        expected_hooks = {
            "kanban_task_claimed", "kanban_task_completed", "kanban_task_blocked",
            "on_kanban_worker_spawned", "on_kanban_worker_exited", "on_kanban_worker_stale_claim",
            "on_kanban_task_updated", "on_kanban_dispatch_tick",
        }
        case.check("eight_kanban_hooks_declared", len(kanban.KANBAN_HOOKS) == 8 and set(kanban.KANBAN_HOOKS) == expected_hooks, as_json(list(kanban.KANBAN_HOOKS)))
        kctx = _FakeKanbanCtx()
        reg = kanban.register_kanban_hooks(kctx)
        case.check("kanban_hooks_registered_with_profile", reg.get("ok") is True and set(reg.get("registered") or []) == expected_hooks and reg.get("profile") == "work" and set(kctx.hooks) == expected_hooks, as_json(reg)[:300])
        for i, hook in enumerate(kanban.KANBAN_HOOKS):
            kctx.hooks[hook](task_id=f"t{i}", board="b1", assignee="worker")
        case.check("kanban_hooks_dispatch_kanban_tools_with_profile", len(kctx.calls) == 8 and all(name.startswith("kanban_") and args.get("profile") == "work" for name, args in kctx.calls), as_json(kctx.calls)[:250])
        snap = kanban.sync_snapshot()
        case.check("kanban_sync_snapshot_tracks_tasks", len(snap.get("by_task") or {}) == 8, str(len(snap.get("by_task") or {})))
        bad = _FakeKanbanCtx(fail=True)
        kanban.register_kanban_hooks(bad)
        bad.hooks["kanban_task_completed"](task_id="t_fail", board="b1")
        case.check("kanban_hook_failure_isolated", kanban.sync_snapshot().get("by_task", {}).get("t_fail", {}).get("ok") is False, as_json(kanban.sync_snapshot().get("by_task", {}).get("t_fail")))
        case.check("kanban_profile_fallback", kanban.profile_name(SimpleNamespace()) == "default" and kanban.profile_name(SimpleNamespace(profile_name="lab")) == "lab", "profile fallback")
        ktext = (Path(__file__).resolve().parents[2] / ".." / "_host" / "kanban_sync.py").resolve().read_text(encoding="utf-8")
        case.check("kanban_sync_has_no_private_host_refs", "_cli_ref" not in ktext and "._manager" not in ktext, "static scan")

        # ── native surfaces wiring: RPC, CLI, Slack, platforms, Kanban, blueprints
        nctx = _NativeCtx()
        wiring = init._register_native_surfaces(nctx)
        case.extras["native_wiring"] = {
            "rpc": wiring.get("rpc"),
            "cli": wiring.get("cli"),
            "automation": wiring.get("automation"),
            "errors": wiring.get("errors"),
        }
        case.check("native_surfaces_register_rpc_cli_messaging_kanban_blueprints", wiring.get("errors") == {} and wiring.get("rpc") == ["state", "surfaces", "sandbox"] and wiring.get("cli") == "swarm" and wiring.get("automation") == ["watchtower", "standup"], as_json(wiring)[:400])
        case.check("native_wiring_registers_scoped_slack_and_platform_handlers", len(nctx.slack) == 1 and getattr(nctx.slack[0][1], "__swarm_pattern__", "") == "^swarm:" and [p for p, _ in nctx.platforms] == ["telegram", "discord", "teams", "matrix"], as_json([p for p, _ in nctx.platforms]))
        platform_desc_ok = True
        for platform, factory in nctx.platforms:
            desc = factory(SimpleNamespace(), SimpleNamespace())
            platform_desc_ok = platform_desc_ok and desc.get("platform") == platform and desc["handles"]("swarm:approve", "owner_1").get("handled") is True and desc["handles"]("core:approve", "owner_1").get("handled") is False
        case.check("platform_factories_handle_only_scoped_actions", platform_desc_ok, "factory handles()")
        case.check("native_wiring_registers_eight_kanban_and_gateway_hooks", set(kanban.KANBAN_HOOKS) <= set(nctx.hooks) and "gateway_platform_event" in nctx.hooks, as_json(sorted(nctx.hooks))[:300])
        case.check("native_wiring_registers_blueprint_specs", [b.get("key") for b in nctx.blueprints] == ["watchtower", "standup"], as_json([b.get("key") for b in nctx.blueprints]))
        keys = [spec["key"] for spec in init._AUTOMATION_BLUEPRINTS]
        case.check("automation_blueprints_defined_for_watchtower_and_standup", keys == ["watchtower", "standup"] and all(spec.get("title") and spec.get("prompt_template") and spec.get("schedule_template") for spec in init._AUTOMATION_BLUEPRINTS), as_json(keys))
        rpc_state = nctx.rpcs["state"]({}, session_id="s43")
        rpc_surfaces = nctx.rpcs["surfaces"]({}, session_id="s43")
        case.check("wired_rpc_handlers_answer_protocol", rpc_state.get("rpc_protocol") == "plugin-rpc-v1" and "ui" in (rpc_surfaces.get("surfaces") or []), as_json(rpc_state)[:200])

        # ── seven sandbox backends probe/select/burst ─────────────────────────
        case.check("seven_sandbox_backends_declared", sandbox.SANDBOX_BACKENDS == ("auto", "local", "docker", "ssh", "modal", "daytona", "vercel"), as_json(list(sandbox.SANDBOX_BACKENDS)))
        probes = sandbox.probe_backends(
            {"ssh_host": "box.example"}, which=lambda name: f"/usr/bin/{name}", find_spec=lambda n: None
        )
        case.check("sandbox_backends_probe_available", probes.get("local", {}).get("available") is True and all(probes.get(b, {}).get("available") is True for b in ("docker", "ssh", "modal", "daytona", "vercel")), as_json(probes)[:400])
        auto = sandbox.select_backend("auto", probes=probes)
        case.check("auto_selects_local_without_fallback", auto.get("ok") is True and auto.get("backend") == "local" and auto.get("fallback") is False, as_json(auto)[:250])
        docker_only = {
            "local": {"available": False, "detail": "no"},
            "docker": {"available": True, "detail": "docker"},
            "ssh": {"available": False, "detail": ""},
            "modal": {"available": False, "detail": ""},
            "daytona": {"available": False, "detail": ""},
            "vercel": {"available": False, "detail": ""},
        }
        chosen = sandbox.select_backend("auto", probes=docker_only)
        unavailable = sandbox.select_backend("modal", probes=docker_only)
        invalid = sandbox.select_backend("kubernetes", probes=docker_only)
        case.check("auto_falls_back_to_docker_typed", chosen.get("ok") is True and chosen.get("backend") == "docker" and chosen.get("fallback") is True, as_json(chosen)[:250])
        case.check("unavailable_and_invalid_backends_fail_typed", unavailable.get("ok") is False and unavailable.get("error_code") == "backend_unavailable" and invalid.get("ok") is False and invalid.get("error_code") == "invalid_backend", as_json({"unavailable": unavailable.get("error_code"), "invalid": invalid.get("error_code")}))
        plan = sandbox.burst_plan("docker", count=3, probes=docker_only)
        case.check("sandbox_burst_plan_isolated_slots", plan.get("ok") is True and plan.get("count") == 3 and [s.get("backend") for s in plan.get("slots") or []] == ["docker", "docker", "docker"] and all(s.get("isolated") for s in plan.get("slots") or []), as_json(plan)[:350])
    finally:
        cards.reset_cards()
        kanban.reset_sync_state()
        if prev_actor is not None:
            os.environ["HERMES_SESSION_ACTOR_ID"] = prev_actor
        else:
            os.environ.pop("HERMES_SESSION_ACTOR_ID", None)
        init._NATIVE_CTX = old_native_ctx

    _settle(room, case)


SCENARIO = Scenario(
    number=43,
    title="Scoped gateway callbacks never swallow core buttons, 8 Kanban hooks sync without private refs, and 7 sandbox backends burst",
    row="Wave 28.21 Gateway, Kanban & Sandboxes (pattern-scoped Slack/Telegram callbacks, 8-hook Hermes Kanban sync without _cli_ref, /blueprint Watchtower registration, 7-backend sandbox bursting)",
    kind="git",
    run=run,
    profile="P5",
    strict_close=True,
)

"""Row 35 — Wave 28.16 Steward Guild RSI.

* The six Steward profiles (``@kaizen/@cartographer/@coach/@calibrator/@alchemist/@warden``)
  are distinct, ephemeral and off the critical path.
* A clean one-try run spends **zero** Steward tokens, makes zero ``ctx.llm`` calls and waits
  zero ms on the critical path.
* ``@kaizen`` uses PROTEA backward fault localization to find the earliest upstream Step-2
  drop and writes ``rsi_hints`` through the canary ledger.
* ``@coach`` distils the Attempt-1 -> Attempt-2 ``[Fail vs. Fix]`` lesson and cuts Run #2
  retries; ``@warden`` enforces the ``<= 3%`` RSI budget share (``0 = off``).
"""

from __future__ import annotations

import json
from pathlib import Path

from _kit import load

from ..harness import git, write_text
from .base import Case, as_json

policies = load("policies")
warden = load("_stewards.warden")
ledger = load("_stewards.canary_ledger")
fault = load("_stewards.fault_locator")
kaizen = load("_stewards.kaizen")
coach = load("_stewards.coach")
dispatcher = load("_stewards.dispatcher")

BASE_JS = "export const value = 1;\n"
LANDED_JS = "export const value = 2;\n"


class _RecordingCtx:
    def __init__(self):
        self.llm_calls = []
        self.idle_tasks = []

    def llm(self, *args, **kwargs):
        self.llm_calls.append((args, kwargs))
        return {"content": "should never be called on a clean run"}

    def register_idle_task(self, name, fn):
        self.idle_tasks.append((name, fn))


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }


def _steps_with_step2_drop() -> list[dict]:
    return [
        {"step_id": 1, "status": "done", "facts_out": ["constraint:no-force-push", "fact:api-shape"]},
        {"step_id": 2, "status": "done", "depends_on": [1], "facts_in": ["constraint:no-force-push", "fact:api-shape"], "facts_out": ["constraint:no-force-push"], "role_profile": "coder"},
        {"step_id": 3, "status": "done", "depends_on": [2], "facts_in": ["constraint:no-force-push"], "facts_out": ["constraint:no-force-push"], "role_profile": "coder"},
        {"step_id": 4, "status": "failed", "depends_on": [3], "required_facts": ["fact:api-shape"], "role_profile": "verifier"},
    ]


def _start(room, case: Case, goal: str) -> None:
    write_text(room.project, "app.js", BASE_JS)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    payload = room.launch(goal, paths=["app.js"], profile="P3")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P3")
    case.check("scope_launched", bool(payload.get("ok")), as_json(payload)[:200])


def _close_lane(room, case: Case) -> None:
    room.lane("builder-1")
    room.write("builder-1", "app.js", LANDED_JS)
    submit = room.submit("builder-1", summary="app.js helper landed", files=["app.js"])
    case.check("lane_submitted", bool(submit.get("ok")), as_json(submit)[:300])
    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "builder-1",
            "summary": "independent check passed for the Steward RSI run",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS", as_json(verdict)[:300])


def run(room, case: Case) -> None:
    _start(room, case, "Run the Steward Guild off the critical path")
    steward_project = room.tmp / "steward-project"
    (steward_project / ".swarm").mkdir(parents=True, exist_ok=True)

    # ── six distinct off-critical-path Stewards ──
    names = ("kaizen", "cartographer", "coach", "calibrator", "alchemist", "warden")
    profiles = {name: policies.resolve_role_profile(name, strict=True) for name in names}
    case.check("six_steward_profiles_off_critical_path", policies.STEWARD_ROLE_NAMES == names and all(p.steward is True and p.off_critical_path is True and p.ephemeral is True and p.max_attempts == 1 and p.can_manage is False for p in profiles.values()) and len({p.steward_domain for p in profiles.values()}) == 6, as_json({n: p.steward_domain for n, p in profiles.items()}))
    case.check("steward_handles_resolve", policies.resolve_role_profile("@kaizen", strict=True).name == "kaizen" and policies.is_steward_role("@warden") is True and policies.is_steward_role("coder") is False, "handles resolve as Stewards")

    # ── clean 1-try run spends zero Steward tokens / zero critical-path wait ──
    ctx = _RecordingCtx()
    before_files = _files(steward_project)
    clean_event = {
        "scope_id": room.scope_id, "clean": True, "attempts": 1, "max_attempts": 2,
        "retries": 0, "wasted_turns": 0, "conflicts": 0, "spins": 0,
        "steps": [{"step_id": 1, "status": "done"}, {"step_id": 2, "status": "done"}],
    }
    case.check("clean_run_has_no_triggers", dispatcher.evaluate_triggers(clean_event) == [], "no delta trigger")
    report = dispatcher.dispatch(ctx, clean_event, project_root=str(steward_project), conn=room.conn)
    case.check("clean_run_zero_steward_tokens", report["ok"] is True and report["triggers"] == [] and report["woke"] == [] and report["tokens"] == 0 and report["llm_calls"] == 0 and ctx.llm_calls == [], as_json(report)[:400])
    case.check("clean_run_zero_critical_path_wait", report["critical_path_wait_ms"] == 0 and report["reason"] == "clean_run_no_trigger" and _files(steward_project) == before_files, as_json({k: report.get(k) for k in ("critical_path_wait_ms", "reason")}))
    deferred = dispatcher.dispatch(ctx, clean_event, project_root=str(steward_project), conn=room.conn, defer=True)
    case.check("clean_run_deferred_registers_nothing", deferred["woke"] == [] and deferred["registered_idle_task"] is False and ctx.idle_tasks == [], as_json(deferred)[:200])

    # ── PROTEA backward fault localization: earliest upstream Step-2 drop ──
    steps = _steps_with_step2_drop()
    located = fault.locate_fault(steps)
    case.check("protea_finds_step2_fault", located["ok"] is True and located["fault_step_id"] == 2 and located["failing_step_id"] == 4 and located["dropped"] == ["fact:api-shape"] and located["path"] == [1, 2, 3, 4] and located["reason"] == "inferred_dropped_fact", as_json(located)[:400])
    explicit = [
        {"step_id": 1, "status": "done", "dropped_facts": ["constraint:first"]},
        {"step_id": 2, "status": "done", "depends_on": [1], "dropped_facts": ["constraint:second"]},
        {"step_id": 3, "status": "failed", "depends_on": [2]},
    ]
    earliest = fault.locate_fault(explicit)
    case.check("protea_prefers_earliest_upstream", earliest["fault_step_id"] == 1 and earliest["dropped"] == ["constraint:first"] and [c["step_id"] for c in earliest["candidates"]] == [1, 2], as_json(earliest)[:300])
    clean_dag = fault.locate_fault([{"step_id": 1, "status": "done"}, {"step_id": 2, "status": "done", "depends_on": [1]}])
    case.check("protea_clean_dag_no_fault", clean_dag["fault_step_id"] is None and clean_dag["reason"] == "no_failure_signal", as_json(clean_dag)[:200])

    # ── @kaizen wires PROTEA hints into project.yaml via canary ──
    project_yaml = steward_project / ".swarm" / "project.yaml"
    initial = "interaction_mode: pyramid\nverification_posture: standard\n"
    project_yaml.write_text(initial, encoding="utf-8", newline="")
    kaizen_event = {
        "scope_id": room.scope_id, "conflicts": 2, "wasted_turns": 3,
        "steps": steps, "failed_step_id": 4, "baseline_metrics": {"retries": 2, "conflicts": 1},
    }
    direct = kaizen.run(kaizen_event, str(steward_project))
    case.check("kaizen_proposal_uses_protea_fault", direct["ok"] is True and direct["fault"]["fault_step_id"] == 2 and direct["hints"]["coupling"] == "strict" and direct["hints"]["routes"]["coder"] == "reasoning" and "rsi_hints:" in direct["proposal"]["content"], as_json(direct.get("hints"))[:300])
    kaizen_report = dispatcher.dispatch(None, kaizen_event, project_root=str(steward_project), conn=room.conn, config={"rsi_mode": "canary_auto"})
    mutation = ledger.get_mutation(room.conn, kaizen_report["mutations"][0]) if kaizen_report.get("mutations") else {}
    yaml_text = project_yaml.read_text(encoding="utf-8")
    case.check("kaizen_hints_land_via_canary", kaizen_report["woke"] == ["kaizen"] and len(kaizen_report["applied"]) == 1 and kaizen_report["applied"][0]["status"] == "canary" and mutation.get("status") == "canary" and mutation.get("before_snapshot") == initial and "rsi_hints:" in yaml_text and 'coupling: "strict"' in yaml_text and "interaction_mode: pyramid" in yaml_text, as_json(kaizen_report)[:400])

    # ── @coach Attempt-1 -> Attempt-2 delta cuts Run #2 retries ──
    delta = coach.distill_delta(
        {"error": "pytest failed: no module named app", "retries": 2},
        {"diff": "+ sys.path insert for app", "changed_paths": ["tests/conftest.py"], "retries": 0},
        role="coder",
    )
    case.check("coach_distills_fail_fix_delta", delta["ok"] is True and delta["lesson"].startswith("[Fail vs. Fix]") and "pytest failed: no module named app" in delta["lesson"] and "sys.path insert for app" in delta["lesson"] and delta["retry_delta"] < 0, as_json(delta)[:300])

    def fake_run(error: str) -> int:
        return 0 if coach.matched_lessons(steward_project, "coder", error) else 2

    error = "pytest failed: no module named app"
    run1_retries = fake_run(error)
    coach_event = {
        "scope_id": room.scope_id, "attempt1_failed": True, "attempt2_fixed": True,
        "attempt1_error": error, "attempt2_fix": "sys.path insert for app", "role": "coder",
        "baseline_metrics": {"retries": 2},
    }
    coach_report = dispatcher.dispatch(None, coach_event, project_root=str(steward_project), conn=room.conn, config={"rsi_mode": "canary_auto"})
    memory = steward_project / ".swarm" / "roles" / "coder.memory.md"
    memory_text = memory.read_text(encoding="utf-8") if memory.is_file() else ""
    run2_retries = fake_run(error)
    case.check("coach_lesson_applied_as_canary", coach_report["woke"] == ["coach"] and coach_report["applied"][0]["status"] == "canary" and memory.is_file() and memory_text.count("[Fail vs. Fix]") == 1 and error in memory_text, as_json(coach_report)[:400])
    case.check("coach_lesson_cuts_run2_retries", run1_retries == 2 and run2_retries == 0 and run2_retries < run1_retries and len(coach.matched_lessons(steward_project, "coder", error)) == 1 and coach.guidance_for(steward_project, "coder").count("[Fail vs. Fix]") == 1, f"run1={run1_retries} run2={run2_retries}")
    replay = dispatcher.dispatch(None, coach_event, project_root=str(steward_project), conn=room.conn, config={"rsi_mode": "canary_auto"})
    case.check("coach_replay_no_duplicate_lesson", replay["woke"] == ["coach"] and replay["applied"] == [] and replay["mutations"] == [] and memory.read_text(encoding="utf-8").count("[Fail vs. Fix]") == 1, as_json(replay)[:300])

    # ── @warden <= 3% RSI budget share, 0 = off ──
    case.check("warden_budget_share_default_three_percent", warden.DEFAULT_RSI_MAX_BUDGET_SHARE == 0.03 and warden.resolve_rsi_max_budget_share() == 0.03 and warden.resolve_rsi_max_budget_share(0) == 0.0 and warden.resolve_rsi_max_budget_share("off") == 0.0 and warden.resolve_rsi_mode() == "off", "default share 0.03 / mode off")
    within = warden.check_budget(rsi_spent_usd=2.0, total_spent_usd=100.0)
    over = warden.check_budget(rsi_spent_usd=3.01, total_spent_usd=100.0)
    off = warden.check_budget(rsi_spent_usd=0.0, total_spent_usd=100.0, share=0)
    case.check("warden_blocks_above_three_percent", within["allowed"] is True and within["cap_usd"] == 3.0 and over["allowed"] is False and over["reason"] == "budget_share_exceeded" and off["allowed"] is False and off["reason"] == "rsi_budget_off", as_json({"within": within, "over": over, "off": off})[:400])
    case.check("steward_dispatch_wait_and_tokens_zero", int(coach_report.get("critical_path_wait_ms") or 0) == 0 and int(kaizen_report.get("critical_path_wait_ms") or 0) == 0 and int(coach_report.get("tokens") or 0) == 0, as_json({"coach_tokens": coach_report.get("tokens"), "kaizen_tokens": kaizen_report.get("tokens")}))

    _close_lane(room, case)

"""Wave 28.23B pod 1 — SwarmBench rows 16-25 (Waves 28.0-28.8).

Ten new deterministic SwarmBench scenarios, one module per plan row, proving the
v28 engine end to end through the real plugin hooks/handlers and the loopback mock model:

| row | module | wave |
|---|---|---|
| 16 | ``s16_wave280_residual_closure`` | 28.0 residual closure (MOD-05, FRIC-03/04/05/07, TOOL-06, OBS-09) |
| 17 | ``s17_wave281_sdk_foundation`` | 28.1 official SDK foundation |
| 18 | ``s18_quota_budget_reserve`` | 28.2 quota and 15% verifier budget reserve |
| 19 | ``s19_companion_delegation_acp`` | 28.2 companion delegation routes, ``ctx.llm``, ACP |
| 20 | ``s20_topic_spaces_and_cascade`` | 28.3 Topic Spaces, named spaces, cascade, ghost mode |
| 21 | ``s21_three_tier_file_brain`` | 28.4 3-tier file brain, helpers, fold-up GC |
| 22 | ``s22_long_horizon_focus_ssh`` | 28.5 SSH freedom, focus pulse, spin prompt, handover |
| 23 | ``s23_pyramid_vs_room_concierge`` | 28.6 pyramid default, room mode, concierge |
| 24 | ``s24_board_2_0`` | 28.7 Board 2.0 mentions, cc, discovery alert, huddle, reactions |
| 25 | ``s25_orchestration_2_0`` | 28.8 P4-Ring, context pack, bounty, @chore, workstream harvest |

The scenarios are deliberately *not* auto-registered in ``scenarios.SCENARIOS`` by this pod;
the integration wave registers them in ``scenarios/__init__.py``. These tests therefore drive
each module's exported ``SCENARIO`` directly, so the pod lands green before registration.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from swarmbench import record as record_mod
from swarmbench import runner as bench_runner
from swarmbench.scenarios import BY_NUMBER
from swarmbench.scenarios import s16_wave280_residual_closure
from swarmbench.scenarios import s17_wave281_sdk_foundation
from swarmbench.scenarios import s18_quota_budget_reserve
from swarmbench.scenarios import s19_companion_delegation_acp
from swarmbench.scenarios import s20_topic_spaces_and_cascade
from swarmbench.scenarios import s21_three_tier_file_brain
from swarmbench.scenarios import s22_long_horizon_focus_ssh
from swarmbench.scenarios import s23_pyramid_vs_room_concierge
from swarmbench.scenarios import s24_board_2_0
from swarmbench.scenarios import s25_orchestration_2_0

POD_MODULES = (
    s16_wave280_residual_closure,
    s17_wave281_sdk_foundation,
    s18_quota_budget_reserve,
    s19_companion_delegation_acp,
    s20_topic_spaces_and_cascade,
    s21_three_tier_file_brain,
    s22_long_horizon_focus_ssh,
    s23_pyramid_vs_room_concierge,
    s24_board_2_0,
    s25_orchestration_2_0,
)
POD_SCENARIOS = tuple(module.SCENARIO for module in POD_MODULES)

#: The plan's Wave 28.23 rows 16-25.
EXPECTED_NUMBERS = tuple(range(16, 26))
BANNED_PROVIDER_LITERALS = ("openai/", "anthropic/", "api.anthropic.com", "api.openai.com", "sk-", "gpt-4", "claude-")


def _report(outcome) -> str:
    return (
        f"SwarmBench {outcome.number:02d} — {outcome.title}\n"
        f"row: {outcome.row}\n"
        f"metrics: {outcome.metrics.summary_line()}\n"
        f"survival: {json.dumps(outcome.survival_detail, sort_keys=True)}\n"
        f"failed checks: {outcome.failure_text()}\n"
        f"gaps: {json.dumps(outcome.gaps, indent=1)}"
    )


@pytest.mark.parametrize(
    "module",
    POD_MODULES,
    ids=[f"scenario_{module.NUMBER:02d}" for module in POD_MODULES],
)
def test_pod_scenario_passes_with_zero_production_gaps(module, tmp_path):
    """Each row runs end to end, passes every check, and records no production gap."""
    root = tmp_path / f"scenario-{module.NUMBER:02d}"
    root.mkdir(parents=True, exist_ok=True)
    outcome = module.SCENARIO.execute(root)

    assert outcome.passed, _report(outcome)
    assert not outcome.failed_checks, _report(outcome)
    assert outcome.metrics.violations() == {}, _report(outcome)
    assert outcome.gaps == [], _report(outcome)
    assert len(outcome.checks) >= 6, f"row {module.NUMBER} has too few concrete checks: {len(outcome.checks)}"
    assert outcome.metrics.cross_session_survival == 1.0, _report(outcome)

    # The row is written in the same finding-shaped record the full suite archives.
    record_dir = tmp_path / "records"
    path = bench_runner.write_outcome(outcome, record_dir)
    rec = json.loads(Path(path).read_text(encoding="utf-8"))
    sidecar = rec["swarmbench"]
    extras = sidecar["extras"]
    assert sidecar["scenario"] == module.NUMBER
    assert rec["findings"][0]["question_id"] == f"BENCH-{module.NUMBER:02d}"
    assert rec["findings"][0]["verdict"] == "PASS"
    assert extras["plan_row"] == module.ROW and len(extras["plan_row"]) > 12
    assert extras["gaps"] == []
    assert extras["checks_total"] == len(outcome.checks) and extras["checks_passed"] == len(outcome.checks)


def test_pod_covers_rows_16_through_25_one_to_one():
    numbers = [scenario.number for scenario in POD_SCENARIOS]
    assert numbers == list(EXPECTED_NUMBERS)
    assert all(scenario.title and len(scenario.title) > 12 for scenario in POD_SCENARIOS)
    assert all(scenario.row and len(scenario.row) > 12 for scenario in POD_SCENARIOS)
    assert all(scenario.kind in ("git", "plain") for scenario in POD_SCENARIOS)
    assert len({scenario.row for scenario in POD_SCENARIOS}) == len(POD_SCENARIOS)
    assert len({scenario.title for scenario in POD_SCENARIOS}) == len(POD_SCENARIOS)
    # The waves named in the plan rows are the waves these scenarios prove.
    rows = " ".join(scenario.row for scenario in POD_SCENARIOS)
    for wave in ("28.0", "28.1", "28.2", "28.3", "28.4", "28.5", "28.6", "28.7", "28.8"):
        assert wave in rows, f"no pod row names Wave {wave}"
    # If the integration wave has already registered a row, it must be this exact scenario.
    for scenario in POD_SCENARIOS:
        registered = BY_NUMBER.get(scenario.number)
        if registered is not None:
            assert registered.run is scenario.run, f"row {scenario.number} registered from a different module"


def test_pod_scenarios_have_docstrings_and_never_pin_a_provider_or_model():
    offenders = []
    for module in POD_MODULES:
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert (module.__doc__ or "").strip(), f"{Path(module.__file__).name} has no module docstring"
        for needle in BANNED_PROVIDER_LITERALS:
            if needle in source:
                offenders.append((module.__name__, needle))
    assert not offenders, f"provider/model literals found: {offenders}"
    assert all(module.NUMBER == scenario.number for module, scenario in zip(POD_MODULES, POD_SCENARIOS))
    assert all(scenario.run.__module__ == module.__name__ for module, scenario in zip(POD_MODULES, POD_SCENARIOS))


def test_pod_scenarios_are_importable_as_swarmbench_scenario_modules():
    for module in POD_MODULES:
        assert module.__name__.startswith("swarmbench.scenarios.s"), module.__name__
        assert sys.modules.get(module.__name__) is module
        assert Path(module.__file__).parent.name == "scenarios"


def test_pod_records_validate_against_the_audit_schema(tmp_path):
    """The records these rows emit satisfy the same schema the archived receipt embeds."""
    jsonschema = pytest.importorskip("jsonschema")
    outcome = POD_SCENARIOS[0].execute(tmp_path / "schema-probe")
    assert outcome.passed, _report(outcome)
    path = bench_runner.write_outcome(outcome, tmp_path / "records")
    rec = json.loads(Path(path).read_text(encoding="utf-8"))
    record_mod.validate_record(rec, jsonschema=jsonschema)
    record_mod.validate_against_upstream(rec, jsonschema=jsonschema)
    # ``record.MAX_SCENARIO`` still caps at the 15 pre-v28 rows until the integration wave
    # registers rows 16-46; this pod does not edit record.py, so the sidecar schema is checked
    # with its scenario bound widened while every other constraint stays exactly as shipped.
    metrics_schema = json.loads(json.dumps(record_mod.record_metrics_schema()))
    metrics_schema["properties"]["scenario"]["maximum"] = max(int(record_mod.MAX_SCENARIO), 46)
    jsonschema.validate(instance=rec["swarmbench"], schema=metrics_schema)
    assert int(rec["swarmbench"]["scenario"]) == outcome.number
    for key in ("plan_row", "gaps", "checks_total", "checks_passed"):
        assert key in rec["swarmbench"]["extras"], key

"""Wave 28.23B pod test — SwarmBench rows 37-46 (Waves 28.17-28.22).

One per-pod gate for the Row 37-46 scenarios that live as new modules under
``swarmbench/scenarios/s37_*.py`` .. ``s46_*.py``. The shared ``scenarios/__init__.py``,
``record.py``, ``test_swarmbench.py`` and harness are intentionally untouched: this file
loads the pod's ten ``SCENARIO`` declarations directly, runs each through the real Room
harness, asserts every check passes with **zero production gaps**, writes the finding-shaped
record through the canonical runner/record path, validates its schema shape and proves the
committed receipt is free of host paths and PII.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from swarmbench import record as record_mod  # noqa: E402
from swarmbench import runner as bench_runner  # noqa: E402
from swarmbench.scenarios.base import Outcome  # noqa: E402

POD_MODULES = (
    "s37_skillsbench_eval",
    "s38_ax_tools_v2",
    "s39_middleware_log_distillation",
    "s40_radix_prefix_sharing",
    "s41_review_ux_outbox",
    "s42_standalone_ui_rpc_cli",
    "s43_gateway_kanban_sandboxes",
    "s44_multi_profile_locales_a11y",
    "s45_zero_unlimited_invariant",
    "s46_marketplace_gate",
)
BANNED_LITERALS = ("openai/", "anthropic/", "api.anthropic.com", "api.openai.com", "sk-", "gpt-4", "claude-")


def _pod_scenarios():
    scenarios = []
    for module_name in POD_MODULES:
        module = importlib.import_module(f"swarmbench.scenarios.{module_name}")
        scenario = getattr(module, "SCENARIO", None)
        assert scenario is not None, f"{module_name} must expose SCENARIO"
        assert callable(getattr(module, "run", None)), f"{module_name} must expose run(room, case)"
        scenarios.append((module_name, module, scenario))
    return scenarios


SCENARIOS = _pod_scenarios()


def _report(outcome: Outcome) -> str:
    return (
        f"SwarmBench {outcome.number:02d} — {outcome.title}\n"
        f"row: {outcome.row}\n"
        f"metrics: {outcome.metrics.summary_line()}\n"
        f"failed checks: {outcome.failure_text()}\n"
        f"gaps: {json.dumps(outcome.gaps, indent=1)}"
    )


def test_pod_registers_rows_37_46_one_to_one():
    numbers = [scenario.number for _name, _mod, scenario in SCENARIOS]
    assert numbers == list(range(37, 47)), numbers
    assert len({scenario.row for _name, _mod, scenario in SCENARIOS}) == 10
    assert all(len(scenario.row) > 12 and scenario.title for _name, _mod, scenario in SCENARIOS)
    # Each scenario module must exercise real plugin/harness code — never pin a provider/model.
    for module_name, module, _scenario in SCENARIOS:
        source = Path(module.__file__).read_text(encoding="utf-8")
        offenders = [needle for needle in BANNED_LITERALS if needle in source]
        assert not offenders, f"{module_name} hardcodes provider/model literal(s): {offenders}"
        assert "room" in source and "case.check" in source, module_name


@pytest.mark.parametrize(
    ("module_name", "scenario"),
    [(name, scenario) for name, _mod, scenario in SCENARIOS],
    ids=[f"row_{scenario.number:02d}" for _name, _mod, scenario in SCENARIOS],
)
def test_pod_scenario_passes_with_zero_gaps_and_redacted_record(module_name, scenario, tmp_path):
    root = tmp_path / f"scenario-{scenario.number:02d}"
    root.mkdir(parents=True, exist_ok=True)
    outcome = scenario.execute(root)

    assert outcome.passed, f"{module_name}\n{_report(outcome)}"
    assert outcome.gaps == [], f"{module_name} reported production gaps: {outcome.gaps}"
    assert outcome.checks and all(ok for _name, ok, _detail in outcome.checks), _report(outcome)
    assert not outcome.violations, f"{module_name} metric violations: {outcome.violations}"

    rec = bench_runner.to_record(outcome)
    written = record_mod.write_record(rec, tmp_path / "records")
    assert written.is_file() and written.name == f"swarmbench-{scenario.number:02d}.json"
    saved = json.loads(written.read_text(encoding="utf-8"))

    assert saved["auditor"] == record_mod.AUDITOR
    assert saved["findings"][0]["question_id"] == f"BENCH-{scenario.number:02d}"
    assert saved["findings"][0]["verdict"] == "PASS"
    assert saved["swarmbench"]["scenario"] == scenario.number
    extras = saved["swarmbench"].get("extras") or {}
    assert extras.get("plan_row") == scenario.row
    assert extras.get("gaps") == [] and extras.get("gap_count") == 0
    assert int(extras.get("checks_total") or 0) > 0
    assert extras.get("checks_passed") == extras.get("checks_total")
    assert saved["swarmbench"].get("redaction", {}).get("version")

    jsonschema = pytest.importorskip("jsonschema")
    record_mod.validate_record(saved, jsonschema=jsonschema)
    record_mod.validate_against_upstream(saved, jsonschema=jsonschema)
    jsonschema.validate(
        instance=saved["swarmbench"],
        schema={
            "type": "object",
            "required": ["scenario", "metrics"],
            "properties": {"scenario": {"type": "integer", "minimum": 37}, "metrics": {"type": "object"}},
        },
    )

    # Receipts are committed evidence: zero host paths, usernames or PII shapes.
    lowered = written.read_text(encoding="utf-8").lower()
    host_tokens = ("c:\\users", "c:/users", "/users/", "/home/", "appdata\\local\\temp", "appdata/local/temp")
    names = [name.lower() for name in (os.environ.get("USERNAME"), os.environ.get("USER")) if name]
    found = [tok for tok in host_tokens if tok in lowered]
    found += [f"pytest-of-{name}" for name in names if f"pytest-of-{name}" in lowered]
    assert not found, f"{module_name} record leaked host identity: {found}"
    assert "<tmp>" in lowered or "<home>" in lowered, f"{module_name} record carries no redaction label"

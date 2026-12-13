"""SwarmBench: ten end-to-end scenarios and the four programme metrics.

Run::

    python -m pytest packages/plugin/tests/swarmbench -q

Every scenario opens a real scope, drives real guard/handler code with a deterministic
loopback SSE model, asserts the plan's four metrics, and writes one finding-shaped JSON
record per scenario (``SWARMBENCH_RECORD_DIR`` overrides where).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from swarmbench import record as record_mod
from swarmbench import runner as bench_runner
from swarmbench.mock_model import MockModelServer, ModelClient, parse_sse, sse_frames
from swarmbench.scenarios import BY_NUMBER, SCENARIOS
from swarmbench.scenarios.base import Outcome


def _run(number: int, root: Path) -> Outcome:
    scenario_root = root / f"scenario-{number:02d}"
    scenario_root.mkdir(parents=True, exist_ok=True)
    return bench_runner.run_scenario(number, scenario_root)


def _report(outcome: Outcome) -> str:
    return (
        f"SwarmBench {outcome.number:02d} — {outcome.title}\n"
        f"row: {outcome.row}\n"
        f"metrics: {outcome.metrics.summary_line()}\n"
        f"survival: {json.dumps(outcome.survival_detail, sort_keys=True)}\n"
        f"failed checks: {outcome.failure_text()}\n"
        f"gaps: {json.dumps(outcome.gaps, indent=1)}"
    )


@pytest.mark.parametrize("number", [s.number for s in SCENARIOS], ids=[f"scenario_{s.number:02d}" for s in SCENARIOS])
def test_scenario(number, bench_root, record_dir, records_seen):
    outcome = _run(number, bench_root)
    path = bench_runner.write_outcome(outcome, record_dir)
    rec = json.loads(Path(path).read_text(encoding="utf-8"))
    records_seen.append(rec)
    assert Path(path).is_file(), f"no record written for scenario {number}"
    assert outcome.passed, _report(outcome)


def test_records_are_finding_shaped(record_dir, records_seen):
    """Every record validates against the audit schema shape (plus the two documented deltas)."""
    files = sorted(Path(record_dir).glob("swarmbench-*.json"))
    assert len(files) == len(SCENARIOS), f"expected {len(SCENARIOS)} records, found {len(files)}"
    jsonschema = pytest.importorskip("jsonschema")
    metrics_schema = record_mod.record_metrics_schema()
    for path in files:
        rec = json.loads(path.read_text(encoding="utf-8"))
        record_mod.validate_record(rec, jsonschema=jsonschema)
        record_mod.validate_against_upstream(rec, jsonschema=jsonschema)
        jsonschema.validate(instance=rec["swarmbench"], schema=metrics_schema)
        assert rec["swarmbench"]["metrics"]["wasted_guard_retry_ratio"] is not None
        assert rec["findings"][0]["question_id"].startswith("BENCH-")


def test_gate_fails_when_a_metric_regresses():
    """The gate is real: a deliberately bad metric set must fail the same way CI would."""
    from swarmbench.metrics import Metrics

    bad = Metrics(
        profile="P3",
        child_turns=10,
        gate_blocks=1,
        rejected_submits=0,
        false_positive_interrupts=1,
        cold_start_s=12.5,
        cross_session_survival=0.0,
    )
    violations = bad.violations()
    assert set(violations) == {"wasted_retry", "human_interrupts", "cold_start", "survival"}
    good = Metrics(profile="P3", child_turns=10, cold_start_s=1.2, cross_session_survival=1.0)
    assert good.violations() == {}


def test_mock_model_is_loopback_only_and_really_sse():
    """No provider, no key, no egress: loopback bind, SSE frames, deterministic answers."""
    with MockModelServer(lambda messages, turn: {"tool": ("write_file", {"path": "a.txt", "content": "hi"})}) as server:
        assert server.url.startswith("http://127.0.0.1:")
        client = ModelClient(server.url)
        first = client.complete([{"role": "user", "content": "go"}])
        second = client.complete([{"role": "user", "content": "go"}])
        assert first["tool"] == "write_file" and first["arguments"] == {"path": "a.txt", "content": "hi"}
        assert first["saw_done"] and second["saw_done"]
        assert first["arguments"] == second["arguments"]
        frames = b"".join(sse_frames({"tool": ("write_file", {"path": "a.txt", "content": "hi"})}))
        assert frames.endswith(b"data: [DONE]\n\n")
        assert parse_sse(frames)["tool"] == "write_file"
    with pytest.raises(AssertionError):
        ModelClient("http://example.com/v1/chat/completions").complete([])


def test_plan_rows_are_covered_one_to_one():
    """Ten rows, ten scenarios, numbered 1..10 with no duplicates and a row label each."""
    numbers = [scenario.number for scenario in SCENARIOS]
    assert numbers == list(range(1, 11))
    assert len({scenario.row for scenario in SCENARIOS}) == 10
    assert all(len(scenario.row) > 12 for scenario in SCENARIOS)
    assert set(BY_NUMBER) == set(numbers)


def test_scenarios_never_hardcode_a_provider_or_model():
    """No scenario may name a provider or pin a model: the bench runs on the host route."""
    banned = ("openai/", "anthropic/", "api.anthropic.com", "api.openai.com", "sk-", "gpt-4", "claude-")
    offenders = []
    for scenario in SCENARIOS:
        module = sys.modules.get(str(scenario.run.__module__))
        source = Path(getattr(module, "__file__", "")).read_text(encoding="utf-8") if module else ""
        for needle in banned:
            if needle in source:
                offenders.append((scenario.number, needle))
    assert not offenders, f"provider/model literals found: {offenders}"


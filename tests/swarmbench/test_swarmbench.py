"""SwarmBench: forty-six end-to-end scenarios and the four programme metrics.

Run::

    python -m pytest packages/plugin/tests/swarmbench -q

Every scenario opens a real scope, drives real guard/handler code with a deterministic
loopback SSE model, asserts the plan's four metrics, and writes one finding-shaped JSON
record per scenario (``SWARMBENCH_RECORD_DIR`` overrides where). Rows 11-15 are the v27
Wave 5 expansion and rows 16-46 are the v28 expansion; the tagged-run receipt they roll up
into is written by ``runner.write_receipt`` (``docs/v27/receipts/`` and ``docs/v28/receipts/``).
"""

from __future__ import annotations

import json
import sys
import tempfile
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
        # Every record names the plan row it proves, counts its checks and keeps the metrics
        # numbers the gate reads — a record without them is not evidence.
        extras = rec["swarmbench"].get("extras") or {}
        assert len(str(extras.get("plan_row") or "")) > 12, path.name
        assert int(extras.get("checks_total") or 0) > 0, path.name
        assert int(extras.get("checks_passed") or 0) <= int(extras.get("checks_total") or 0), path.name
        assert isinstance(extras.get("gaps"), list), path.name
        for key in (
            "false_positive_human_interrupt_rate",
            "cold_start_s",
            "cross_session_survival",
        ):
            assert rec["swarmbench"]["metrics"].get(key) is not None, (path.name, key)


def test_records_roll_up_into_a_tagged_run_receipt(record_dir):
    """The fifteen records aggregate into one receipt that says exactly what the gate saw."""
    jsonschema = pytest.importorskip("jsonschema")
    files = sorted(Path(record_dir).glob("swarmbench-*.json"))
    if not files:
        # A narrowed ``-k`` selection runs this test without the scenarios that fill the record
        # directory; there is nothing to roll up, and pretending otherwise would fail for the wrong
        # reason. The full suite always has the fifteen records.
        pytest.skip("no scenario records in this selection")
    records = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    payload = bench_runner.receipt_from_records(records, tag="bench-test")

    jsonschema.validate(instance=payload, schema=_receipt_schema())
    assert payload["kind"] == "swarmbench-receipt"
    assert payload["suite"]["scenarios_total"] == len(SCENARIOS)
    assert payload["suite"]["plan_rows_covered"] == list(range(1, len(SCENARIOS) + 1))
    assert payload["suite"]["all_passed"] is True
    assert payload["suite"]["failed"] == 0
    # A gap is per-row data here, so the receipt must agree with the rows it summarises. (The
    # wave-5 rows are additionally pinned to zero gaps by their own test below; a teardown-only
    # forced close on an older row is a note-worthy artefact, never a silent one.)
    assert payload["suite"]["production_gaps_open"] == sum(len(row["production_gaps"]) for row in payload["rows"])
    assert [row["scenario"] for row in payload["rows"]] == list(range(1, len(SCENARIOS) + 1))
    assert all(row["status"] == "PASS" and row["checks_total"] > 0 for row in payload["rows"])
    assert all(row["plan_row"] for row in payload["rows"])

    # The writer puts the receipt and its records on disk under the tag/commit filename.
    target = Path(record_dir) / "receipts"
    written = bench_runner.write_receipt(
        [], target, tag="bench-test", records=records
    )
    assert written.is_file() and written.name.startswith("swarmbench-bench-test-")
    assert len(list(target.glob("swarmbench-[0-9][0-9].json"))) == len(SCENARIOS)


def test_records_carry_no_host_paths_or_usernames(record_dir):
    """A record is committed, so it must describe the swarm, never the machine that ran it."""
    import os

    files = sorted(Path(record_dir).glob("swarmbench-[0-9][0-9].json"))
    if not files:
        pytest.skip("no records from this run")
    names = [name.lower() for name in (os.environ.get("USERNAME"), os.environ.get("USER")) if name]
    host_tokens = ("c:\\users", "c:/users", "/users/", "/home/", "appdata\\local\\temp", "appdata/local/temp")
    offenders: dict[str, list[str]] = {}
    for path in files:
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        found = [token for token in host_tokens if token in lowered]
        found += [f"pytest-of-{name}" for name in names if f"pytest-of-{name}" in lowered]
        if found:
            offenders[path.name] = found
    assert not offenders, f"host paths in this run's records: {offenders}"
    # …and the labels are present, so the paths were redacted rather than simply absent.
    labelled = sum(path.read_text(encoding="utf-8").count("<tmp>") for path in files)
    assert labelled >= len(files), f"only {labelled} redacted temp paths across {len(files)} records"


def test_wave5_rows_record_no_production_gaps(record_dir):
    """Plan rows 11-46 prove v27 Wave 5 and the v28 waves: a gap is a defect report, not a pass."""
    found: dict[int, list[str]] = {}
    for path in sorted(Path(record_dir).glob("swarmbench-[0-9][0-9].json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        scenario = int(rec["swarmbench"]["scenario"])
        if scenario >= 11:
            found[scenario] = list((rec["swarmbench"].get("extras") or {}).get("gaps") or [])
    assert sorted(found) == list(range(11, record_mod.MAX_SCENARIO + 1)), sorted(found)
    assert all(not gaps for gaps in found.values()), {k: v for k, v in found.items() if v}


def test_archived_receipt_matches_the_committed_records():
    """An archived receipt is proof, not a stale file: it must agree with the records beside it.

    A release line keeps two receipts — the pre-tag proof and the tagged one measured at the tag
    commit — while the sidecars beside them can only describe one tree (the live one). So the
    cross-file comparison runs against the receipt that measured that tree, and every other receipt
    must still describe itself honestly: its rows, its embedded records and its own commit.
    """
    try:  # schema validation is a bonus; the consistency checks below always run.
        import jsonschema
    except ImportError:
        jsonschema = None
    checked = 0
    for release, expected in (("v27", 15), ("v28", record_mod.MAX_SCENARIO)):
        receipts_dir = record_mod.REPO_ROOT / "docs" / release / "receipts"
        receipts = sorted(receipts_dir.glob("swarmbench-v*.json"))
        if not receipts:
            continue
        checked += 1
        numbers = list(range(1, expected + 1))
        sidecars = {number: receipts_dir / f"swarmbench-{number:02d}.json" for number in numbers}
        assert all(path.is_file() for path in sidecars.values()), sorted(
            name for name, path in sidecars.items() if not path.is_file()
        )
        sidecar_commits = {json.loads(sidecars[number].read_text(encoding="utf-8"))["commit"] for number in numbers}
        assert len(sidecar_commits) == 1, f"sidecars mix commits: {sorted(sidecar_commits)}"
        live = 0
        for path in receipts:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if jsonschema is not None:
                jsonschema.validate(instance=payload, schema=_receipt_schema())
            assert payload["suite"]["scenarios_total"] == expected, path.name
            assert payload["suite"]["plan_rows_covered"] == numbers, path.name
            # The summary must agree with the rows it summarises — a hand-edited verdict fails here.
            row_failures = sum(1 for row in payload["rows"] if row["status"] != "PASS")
            assert payload["suite"]["failed"] == row_failures, path.name
            assert payload["suite"]["passed"] == len(payload["rows"]) - row_failures, path.name
            assert payload["suite"]["all_passed"] is (row_failures == 0), path.name
            assert payload["suite"]["production_gaps_open"] == sum(
                len(row["production_gaps"]) for row in payload["rows"]
            ), path.name
            assert [row["scenario"] for row in payload["rows"]] == numbers, path.name
            assert all(row["checks_total"] > 0 for row in payload["rows"]), path.name

            # A receipt always names the tree it measured, and a tag that is not a real git tag
            # leaves ``tag_commit`` empty instead of borrowing a commit the run never measured.
            assert len(payload["commit"]) >= 7 and payload["git_describe"], path.name
            assert payload["tag_commit"] == "" or len(payload["tag_commit"]) >= 7, path.name
            embedded = {int(rec["swarmbench"]["scenario"]): rec for rec in payload["records"]}
            assert sorted(embedded) == numbers, path.name
            # The receipt's own evidence must carry the commit the receipt claims to have measured.
            assert {rec["commit"] for rec in embedded.values()} == {payload["commit"]}, path.name
            if payload["commit"] not in sidecar_commits:
                continue  # a historical measurement keeps its embedded copy; nothing else can back it
            live += 1
            for number, rec in embedded.items():
                assert json.loads(sidecars[number].read_text(encoding="utf-8")) == rec, sidecars[number].name
                assert rec["findings"][0]["question_id"] == f"BENCH-{number:02d}", sidecars[number].name
        assert live == 1, f"{live} archived receipts claim the recorded tree: {[path.name for path in receipts]}"
    if not checked:
        pytest.skip("no archived receipt in this checkout")


def test_partial_run_archives_no_receipt(tmp_path, capsys, monkeypatch):
    """A spot check is not the whole-suite proof: a narrowed ``--only`` run writes no receipt."""
    # ``runner.main`` roots its scratch tree at ``tempfile.gettempdir()`` (cached process-wide), which
    # on a sandboxed host falls back to the *checkout* when the system temp refuses writes. Pin it to
    # this test's directory so a narrowed run never leaves a ``swarmbench-run-*`` tree in the repo.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path), raising=False)
    target = tmp_path / "receipts"
    rc = bench_runner.main(["runner", "--only", "1", "--receipts", str(target)])
    assert rc == 0
    assert "no receipt" in capsys.readouterr().err
    assert not list(target.glob("swarmbench-v*.json"))


def _receipt_schema() -> dict:
    return {
        "type": "object",
        "required": ["kind", "tag", "commit", "suite", "rows", "records"],
        "properties": {
            "kind": {"const": "swarmbench-receipt"},
            "tag": {"type": "string"},
            "commit": {"type": "string"},
            "suite": {
                "type": "object",
                "required": ["scenarios_total", "passed", "failed", "all_passed", "plan_rows_covered"],
                "properties": {
                    "scenarios_total": {"type": "integer"},
                    "passed": {"type": "integer"},
                    "failed": {"type": "integer"},
                    "all_passed": {"type": "boolean"},
                    "plan_rows_covered": {"type": "array", "items": {"type": "integer"}},
                    "production_gaps_open": {"type": "integer"},
                },
            },
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["scenario", "plan_row", "status", "metrics"],
                    "properties": {
                        "scenario": {"type": "integer"},
                        "plan_row": {"type": "string"},
                        "status": {"type": "string"},
                        "metrics": {"type": "object"},
                    },
                },
            },
            "records": {"type": "array"},
        },
    }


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
    """Forty-six plan rows, forty-six scenarios, numbered 1..46 with no duplicates and a row label each."""
    numbers = [scenario.number for scenario in SCENARIOS]
    assert numbers == list(range(1, len(SCENARIOS) + 1))
    assert len(SCENARIOS) == record_mod.MAX_SCENARIO
    assert len({scenario.row for scenario in SCENARIOS}) == len(SCENARIOS)
    assert all(len(scenario.row) > 12 for scenario in SCENARIOS)
    assert set(BY_NUMBER) == set(numbers)
    # The five Wave 5 rows name the plan items they prove, so a reviewer can audit coverage.
    wave5 = " ".join(scenario.row.upper() for scenario in SCENARIOS if scenario.number >= 11)
    for item in ("VER-01", "VER-02", "CTX-05", "CTX-08", "SILENT-06", "LIFE2-02", "SILENT-04", "TOOL-01", "TOOL-06", "PROJ-08", "UX-03", "UX-05", "UX-06"):
        assert item in wave5, f"no row covers {item}: {wave5}"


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

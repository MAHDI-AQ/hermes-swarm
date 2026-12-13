"""Run SwarmBench scenarios and write their finding-shaped records."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Iterable

from . import record as record_mod
from .scenarios import BY_NUMBER, SCENARIOS
from .scenarios.base import Outcome


def selected_numbers() -> list[int]:
    """``SWARMBENCH_ONLY=1,4`` narrows a run without editing the suite."""
    raw = (os.environ.get("SWARMBENCH_ONLY") or "").strip()
    if not raw:
        return [scenario.number for scenario in SCENARIOS]
    wanted = []
    for part in raw.replace(" ", "").split(","):
        if part.isdigit() and int(part) in BY_NUMBER:
            wanted.append(int(part))
    return wanted or [scenario.number for scenario in SCENARIOS]


def run_scenario(number: int, root: Path) -> Outcome:
    return BY_NUMBER[number].execute(root)


def to_record(outcome: Outcome) -> dict[str, Any]:
    metrics = outcome.metrics.as_dict()
    passed = outcome.passed
    detail = outcome.evidence_detail()
    if outcome.gaps:
        detail = detail[:-1] + ',"gap_count":' + str(len(outcome.gaps)) + "}"
    rec = record_mod.build_record(
        scenario=outcome.number,
        title=outcome.title_for_finding(),
        passed=passed,
        evidence_detail=detail,
        repro=outcome.repro(),
        metrics=metrics,
        extras={"plan_row": outcome.row, "gaps": outcome.gaps, "checks_failed": outcome.failure_text()},
        severity="P1",
    )
    return rec


def write_outcome(outcome: Outcome, directory: Path | None = None) -> Path:
    return record_mod.write_record(to_record(outcome), directory)


def summarise(outcomes: Iterable[Outcome]) -> str:
    lines = ["SwarmBench summary", "=" * 18]
    for outcome in outcomes:
        status = "PASS" if outcome.passed else "FAIL"
        lines.append(f"{outcome.number:02d} {status:4s} {outcome.metrics.summary_line()}")
        if not outcome.passed:
            lines.append(f"     {outcome.failure_text()[:500]}")
        for gap in outcome.gaps:
            lines.append(f"     gap: {gap[:300]}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    """Manual runner: ``python -m packages...runner`` is unsupported; use the file path."""
    import tempfile

    root = Path(tempfile.mkdtemp(prefix="swarmbench-run-"))
    out_dir = Path((os.environ.get("SWARMBENCH_RECORD_DIR") or "").strip() or (root / "records"))
    outcomes = []
    for number in selected_numbers():
        scenario_root = root / f"scenario-{number:02d}"
        scenario_root.mkdir(parents=True, exist_ok=True)
        outcome = run_scenario(number, scenario_root)
        write_outcome(outcome, out_dir)
        outcomes.append(outcome)
    print(summarise(outcomes))
    print(f"records: {out_dir}")
    return 0 if all(o.passed for o in outcomes) else 1


if __name__ == "__main__":  # pragma: no cover - manual entry point
    if "--json" in sys.argv:
        print(json.dumps([to_record(o) for o in []], indent=1))
    raise SystemExit(0)

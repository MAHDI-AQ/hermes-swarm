"""Run SwarmBench scenarios, write their finding-shaped records, and archive tagged-run receipts.

Three entry points, in increasing scope:

* ``run_scenario(number, root)`` — one row, exactly as pytest drives it;
* ``write_outcome(outcome, directory)`` — one ``swarmbench-NN.json`` record;
* ``write_receipt(outcomes, directory, tag=...)`` — one **tagged-run receipt**: run metadata
  (commit, tag, pass/fail counts, per-row metrics) plus the embedded records, so the verification
  proof lives in git instead of expiring with a CI artifact.

Manual run (writes records and, with ``--receipts``, the archived receipt)::

    python3 packages/plugin/tests/swarmbench/runner.py --receipts docs/v27/receipts --tag v27.0.0

``SWARMBENCH_ONLY=1,4`` narrows a run without editing the suite; ``--only 11,12`` does the same per
invocation; ``--no-fail`` records a red run without a non-zero exit (for archaeology).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable

try:  # imported as ``swarmbench.runner`` (pytest / package use)
    from . import record as record_mod
    from .scenarios import BY_NUMBER, SCENARIOS
    from .scenarios.base import Outcome
except ImportError:  # ``python3 packages/plugin/tests/swarmbench/runner.py`` (no package context)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from swarmbench import record as record_mod
    from swarmbench.scenarios import BY_NUMBER, SCENARIOS
    from swarmbench.scenarios.base import Outcome

REPO_ROOT = record_mod.REPO_ROOT


def selected_numbers() -> list[int]:
    """``SWARMBENCH_ONLY=1,4`` narrows a run without editing the suite."""
    raw = (os.environ.get("SWARMBENCH_ONLY") or "").strip()
    if not raw:
        return [scenario.number for scenario in SCENARIOS]
    return _parse_only(raw) or [scenario.number for scenario in SCENARIOS]


def _parse_only(raw: str) -> list[int]:
    wanted: list[int] = []
    for part in str(raw or "").replace(" ", "").split(","):
        if part.isdigit() and int(part) in BY_NUMBER:
            wanted.append(int(part))
    return wanted


def run_scenario(number: int, root: Path) -> Outcome:
    return BY_NUMBER[number].execute(root)


def to_record(outcome: Outcome) -> dict[str, Any]:
    """One scenario outcome as a finding-shaped, already-redacted record."""
    metrics = outcome.metrics.as_dict()
    passed = outcome.passed
    detail = outcome.evidence_detail()
    rec = record_mod.build_record(
        scenario=outcome.number,
        title=outcome.title_for_finding(),
        passed=passed,
        evidence_detail=detail,
        repro=outcome.repro(),
        metrics=metrics,
        extras={
            "plan_row": outcome.row,
            "gaps": outcome.gaps,
            "gap_count": len(outcome.gaps),
            "checks_failed": outcome.failure_text(),
            "checks_total": len(outcome.checks),
            "checks_passed": sum(1 for _n, ok, _d in outcome.checks if ok),
        },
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


# --------------------------------------------------------------------------- #
# receipts
# --------------------------------------------------------------------------- #
def git_describe() -> str:
    """``git describe --tags --always --dirty`` for the tree this run measured (honest, never faked)."""
    try:
        out = subprocess.run(
            ["git", "describe", "--tags", "--always", "--dirty"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        tag = (out.stdout or "").strip()
        if out.returncode == 0 and tag:
            return tag
    except (OSError, subprocess.SubprocessError):
        pass
    return record_mod.repo_commit()


def run_tag() -> str:
    """The tag this run belongs to: explicit env, else ``git describe``, else the bare commit."""
    env_tag = (os.environ.get("SWARMBENCH_TAG") or "").strip()
    return env_tag or git_describe()


def tag_commit(tag: str) -> str:
    """The commit a tag points at (empty when *tag* is not a git tag)."""
    if not tag:
        return ""
    try:
        out = subprocess.run(
            ["git", "rev-list", "-n", "1", tag],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if out.returncode == 0:
            return (out.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def receipt_payload(
    outcomes: list[Outcome], *, tag: str = "", records: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """One archived receipt: run identity, the gate verdict, and every row's numbers."""
    run_tag_value = (tag or run_tag()).strip()
    commit = record_mod.repo_commit()
    rows: list[dict[str, Any]] = []
    for outcome in outcomes:
        rows.append(
            {
                "scenario": outcome.number,
                "plan_row": outcome.row,
                "status": "PASS" if outcome.passed else "FAIL",
                "checks_passed": sum(1 for _n, ok, _d in outcome.checks if ok),
                "checks_total": len(outcome.checks),
                "checks_failed": outcome.failed_checks,
                "production_gaps": outcome.gaps,
                "metrics": outcome.metrics.as_dict(),
            }
        )
    return _payload_from_rows(rows, records=records, tag=run_tag_value, commit=commit)


def _payload_from_rows(
    rows: list[dict[str, Any]],
    *,
    records: list[dict[str, Any]] | None,
    tag: str,
    commit: str,
) -> dict[str, Any]:
    passed = [row for row in rows if row["status"] == "PASS"]
    return {
        "kind": "swarmbench-receipt",
        "receipt_version": 1,
        "tag": tag,
        "tag_commit": tag_commit(tag),
        "git_describe": git_describe(),
        "commit": commit,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {"platform": sys.platform, "python": sys.version.split()[0]},
        "suite": {
            "scenarios_total": len(rows),
            "passed": len(passed),
            "failed": len(rows) - len(passed),
            "all_passed": len(rows) == len(passed) and bool(rows),
            "plan_rows_covered": [row["scenario"] for row in rows],
            "production_gaps_open": sum(len(row["production_gaps"]) for row in rows),
        },
        "rows": rows,
        "records": records or [],
    }


def receipt_from_records(records: list[dict[str, Any]], *, tag: str = "") -> dict[str, Any]:
    """Build the receipt from already-written records (what CI archives after a pytest run)."""
    rows: list[dict[str, Any]] = []
    for rec in records:
        side = rec.get("swarmbench") or {}
        extras = side.get("extras") or {}
        finding = (rec.get("findings") or [{}])[0]
        rows.append(
            {
                "scenario": int(side.get("scenario") or 0),
                "plan_row": str(extras.get("plan_row") or ""),
                "status": str(finding.get("verdict") or ""),
                "checks_passed": int(extras.get("checks_passed") or 0),
                "checks_total": int(extras.get("checks_total") or 0),
                "checks_failed": str(extras.get("checks_failed") or ""),
                "production_gaps": list(extras.get("gaps") or []),
                "metrics": dict(side.get("metrics") or {}),
            }
        )
    rows.sort(key=lambda row: row["scenario"])
    return _payload_from_rows(rows, records=records, tag=(tag or run_tag()).strip(), commit=record_mod.repo_commit())


def receipt_filename(payload: dict[str, Any]) -> str:
    tag = str(payload.get("tag") or "untagged").replace("/", "-").replace(" ", "-")
    commit = str(payload.get("commit") or "0000000")[:7]
    return f"swarmbench-{tag}-{commit}.json"


def write_receipt(
    outcomes: list[Outcome],
    directory: Path,
    *,
    tag: str = "",
    records: list[dict[str, Any]] | None = None,
) -> Path:
    """Write the tagged-run receipt (and each record beside it) into *directory*."""
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    recs = list(records or [])
    if not recs:
        recs = [to_record(outcome) for outcome in outcomes]
    payload = (
        receipt_payload(outcomes, tag=tag, records=recs)
        if outcomes
        else receipt_from_records(recs, tag=tag)
    )
    path = target / receipt_filename(payload)
    # Receipts are committed, so they go through the same redaction as the records they embed:
    # a row built straight from an ``Outcome`` carries scratch/worktree paths that never touched a
    # record file, and those would otherwise be the one place a home directory leaked.
    payload = record_mod.sanitize_record(payload)
    path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    for rec in recs:
        scenario = int((rec.get("swarmbench") or {}).get("scenario") or 0)
        if scenario > 0:
            (target / f"swarmbench-{scenario:02d}.json").write_text(
                json.dumps(record_mod.sanitize_record(rec), indent=2, sort_keys=False) + "\n",
                encoding="utf-8",
            )
    return path


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="swarmbench-runner", description="Run SwarmBench and archive receipts.")
    parser.add_argument("--only", default="", help="comma-separated scenario numbers (default: every row)")
    parser.add_argument("--receipts", default="", help="directory to archive the tagged-run receipt into")
    parser.add_argument("--tag", default="", help="tag this run measures (default: git describe)")
    parser.add_argument("--records", default="", help="directory for the per-scenario records")
    parser.add_argument("--no-fail", action="store_true", help="exit 0 even when a row fails")
    args = parser.parse_args(argv[1:])

    wanted = _parse_only(args.only) or selected_numbers()
    if not wanted:
        print("no scenario selected", file=sys.stderr)
        return 2

    root = Path(tempfile.mkdtemp(prefix="swarmbench-run-"))
    out_dir = Path(
        args.records.strip() or (os.environ.get("SWARMBENCH_RECORD_DIR") or "").strip() or (root / "records")
    )
    outcomes: list[Outcome] = []
    records: list[dict[str, Any]] = []
    for number in wanted:
        scenario_root = root / f"scenario-{number:02d}"
        scenario_root.mkdir(parents=True, exist_ok=True)
        outcome = run_scenario(number, scenario_root)
        records.append(to_record(outcome))
        write_outcome(outcome, out_dir)
        outcomes.append(outcome)
    print(summarise(outcomes))
    print(f"records: {out_dir}")

    if args.tag or args.receipts:
        if len(outcomes) != record_mod.MAX_SCENARIO:
            # A receipt is the whole-suite proof archived for a release line; a narrowed run is a
            # spot check, so it writes its records and says why it archived no receipt.
            print(
                f"no receipt: {len(outcomes)}/{record_mod.MAX_SCENARIO} rows ran "
                "(a receipt always covers the full suite)",
                file=sys.stderr,
            )
        else:
            written = write_receipt(outcomes, Path(args.receipts or out_dir), tag=args.tag or run_tag(), records=records)
            print(f"receipt: {written}")

    failed = [outcome.number for outcome in outcomes if not outcome.passed]
    if failed and not args.no_fail:
        print(f"failed: {failed}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - manual entry point
    if __package__ in (None, ""):
        # ``python3 packages/plugin/tests/swarmbench/runner.py``: re-enter through the package so
        # the relative imports resolve exactly as they do under pytest.
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from swarmbench import runner as _runner

        raise SystemExit(_runner.main(sys.argv))
    raise SystemExit(main(sys.argv))


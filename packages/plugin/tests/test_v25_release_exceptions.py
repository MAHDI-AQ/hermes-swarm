"""The v25 gate accepts a signed, unexpired P1 exception and nothing more.

`docs/v25/exceptions.yaml` is the machine-readable half of the ledger's
"Signed exceptions (P1 only)" register. These tests pin the four behaviours the
release decision depends on:

* an unexpired P1 exception makes a non-PASS row non-blocking (exit 0);
* an expired P1 exception does not apply (exit 1, row still a blocker);
* a P0 is never excepted — not by a P1 entry aimed at a P0 row, not by an entry
  that claims severity P0, and not by a file the CLI is asked to load;
* coverage is still enforced, and the committed file is the OS-02 exception the
  ledger cites.

The verdict is never rewritten: an accepted question keeps its UNVERIFIED/FAIL
record, so a later reader cannot mistake the exception for a measurement.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load_scorer():
    spec = importlib.util.spec_from_file_location("audit_score_exceptions_under_test", ROOT / "scripts" / "audit_score.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _warn_record(**over):
    record = {
        "question_id": "OS-02",
        "verdict": "UNVERIFIED",
        "severity": "P1",
        "title": "APFS case-collision and TCC probes remain unmeasured",
        "evidence": {
            "kind": "command",
            "detail": "hosted macOS pre-grants Full Disk Access to the whole job chain",
        },
    }
    record.update(over)
    return record


def _exception(**over):
    entry = {
        "question_id": "OS-02",
        "severity": "P1",
        "owner": "repository owner",
        "signed": True,
        "accepted": "2026-12-12",
        "expires": "2027-03-12",
        "reason": "the hosted runner pre-grants Full Disk Access, so a TCC denial cannot be measured there",
        "compensating_controls": ["APFS CI probe", "typed TCC fail-closed tests"],
    }
    entry.update(over)
    return entry


def _cli(findings, bank, exceptions, *extra):
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "audit_score.py"),
        "--findings", str(findings),
        "--bank", str(bank),
        "--exceptions", str(exceptions),
        *extra,
    ]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")


def _write_fixtures(tmp_path: Path, exception_entry: dict):
    findings = tmp_path / "os.json"
    findings.write_text(
        json.dumps({"audit_id": "os02-test", "auditor": "test", "findings": [_warn_record()]}),
        encoding="utf-8",
    )
    bank = tmp_path / "bank.yaml"
    bank.write_text(
        "domains:\n"
        "  - id: OS\n"
        "    questions:\n"
        "      - id: OS-02\n"
        "        severity: P1\n",
        encoding="utf-8",
    )
    exceptions = tmp_path / "exceptions.yaml"
    exceptions.write_text(
        json.dumps({"schema_version": 1, "policy": {"p0_exceptions": "never"}, "exceptions": [exception_entry]}),
        encoding="utf-8",
    )
    return findings, bank, exceptions


def test_unexpired_p1_exception_makes_the_only_row_non_blocking():
    mod = _load_scorer()
    code, report = mod.score(
        [_warn_record()],
        [{"id": "OS-02", "domain": "OS", "severity": "P1"}],
        require_coverage=True,
        exceptions=[_exception()],
        today=date(2026, 12, 12),
    )
    assert code == 0
    assert report["blockers"] == 0
    assert report["accepted_exceptions"] == 1
    # The exception is not a measurement: the row keeps its verdict and is still
    # counted as unresolved, so the report cannot be read as "OS-02 passed".
    assert report["unresolved"] == 1
    assert report["verdict_counts"] == {"UNVERIFIED": 1}
    assert report["accepted_exception_list"][0]["question_id"] == "OS-02"
    assert report["accepted_exception_list"][0]["owner"] == "repository owner"
    assert report["accepted_exception_list"][0]["expires"] == "2027-03-12"


def test_expired_p1_exception_does_not_apply():
    mod = _load_scorer()
    code, report = mod.score(
        [_warn_record()],
        [{"id": "OS-02", "domain": "OS", "severity": "P1"}],
        require_coverage=True,
        exceptions=[_exception(accepted="2025-01-01", expires="2025-04-01")],
        today=date(2026, 12, 12),
    )
    assert code == 1
    assert report["accepted_exceptions"] == 0
    assert report["blockers"] == 1
    assert report["blocker_list"][0]["question_id"] == "OS-02"
    assert "expired on 2025-04-01" in report["rejected_exceptions"][0]["reason"]


def test_p0_is_never_excepted():
    mod = _load_scorer()
    p1_exception = _exception()

    # (a) An exception entry that claims P0 is discarded outright.
    code, report = mod.score(
        [_warn_record()],
        [{"id": "OS-02", "domain": "OS", "severity": "P1"}],
        require_coverage=True,
        exceptions=[_exception(severity="P0")],
        today=date(2026, 12, 12),
    )
    assert code == 1
    assert report["accepted_exceptions"] == 0
    assert report["blockers"] == 1
    assert any("P0 exceptions are never allowed" in r["reason"] for r in report["rejected_exceptions"])

    # (b) A P1 exception aimed at a row the bank or package scores P0 does not cover it.
    code, report = mod.score(
        [_warn_record(severity="P0", verdict="FAIL", impact="silent false green", fix="measure on a host",
                      test="darwin oracle", evidence={"kind": "command", "detail": "a P0 row still blocks", "repro": "score it"})],
        [{"id": "OS-02", "domain": "OS", "severity": "P0"}],
        require_coverage=True,
        exceptions=[p1_exception],
        today=date(2026, 12, 12),
    )
    assert code == 1
    assert report["accepted_exceptions"] == 0
    assert report["blockers"] == 1
    assert report["blocker_list"][0]["severity"] == "P0"

    # (c) A P0 question laundered to a lighter recorded severity is floored back to P0
    # and still cannot be covered.
    code, report = mod.score(
        [_warn_record(severity="P3")],
        [{"id": "OS-02", "domain": "OS", "severity": "P0"}],
        require_coverage=True,
        exceptions=[p1_exception],
        today=date(2026, 12, 12),
    )
    assert code == 1
    assert report["accepted_exceptions"] == 0
    assert report["blockers"] == 1


def test_p0_exception_file_is_refused_by_the_cli(tmp_path):
    findings, bank, _ = _write_fixtures(tmp_path, _exception(severity="P0"))
    exceptions = tmp_path / "p0-exceptions.yaml"
    exceptions.write_text(
        json.dumps({"policy": {"p0_exceptions": "never"}, "exceptions": [_exception(severity="P0")]}),
        encoding="utf-8",
    )
    result = _cli(findings, bank, exceptions)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "P0 exceptions are never allowed" in result.stderr
    assert "RESULT: PASS" not in result.stdout


def test_cli_exits_zero_only_when_every_blocker_is_excepted(tmp_path):
    findings, bank, exceptions = _write_fixtures(tmp_path, _exception(expires="2099-12-31"))

    accepted = _cli(findings, bank, exceptions)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert "records=1 passed=0 unresolved=1 blockers=0 accepted_exceptions=1" in accepted.stdout
    assert "ACCEPTED EXCEPTIONS (1" in accepted.stdout
    assert "RESULT: PASS (1 accepted P1 exception)" in accepted.stdout

    # No exceptions file entry for this question: the same tree must fail.
    unexcepted = tmp_path / "empty-exceptions.yaml"
    unexcepted.write_text(json.dumps({"exceptions": []}), encoding="utf-8")
    refused = _cli(findings, bank, unexcepted)
    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert "blockers=1 accepted_exceptions=0" in refused.stdout
    assert "RESULT: FAIL" in refused.stdout

    # A missing file passed explicitly is a typo, not a quiet pass.
    missing = _cli(findings, bank, tmp_path / "does-not-exist.yaml")
    assert missing.returncode == 2
    assert "exceptions file not found" in missing.stderr


def test_exception_does_not_paper_over_a_coverage_gap():
    mod = _load_scorer()
    code, report = mod.score(
        [_warn_record()],
        [{"id": "OS-02", "domain": "OS", "severity": "P1"}, {"id": "OS-01", "domain": "OS", "severity": "P2"}],
        require_coverage=True,
        exceptions=[_exception()],
        today=date(2026, 12, 12),
    )
    assert code == 1
    assert report["accepted_exceptions"] == 1
    assert report["coverage_gaps"] == ["OS-01"]


def test_committed_exceptions_file_covers_os02_only():
    mod = _load_scorer()
    entries, errors = mod.load_exceptions(ROOT / "docs" / "v25" / "exceptions.yaml")
    assert errors == []
    assert [e["question_id"] for e in entries] == ["OS-02"]
    entry = entries[0]
    assert entry["severity"] == "P1"
    assert entry["owner"] == "repository owner"
    assert entry["signed"] is True
    assert mod._parse_date(entry["accepted"]) == date(2026, 12, 12)
    assert mod._parse_date(entry["expires"]) == date(2027, 3, 12)
    assert mod.exception_rejection(entry, date(2026, 12, 12)) is None
    # The exception stops applying the day after its expiry.
    assert mod.exception_rejection(entry, date(2027, 3, 13)) == "expired on 2027-03-12"
    controls = " ".join(str(c) for c in entry["compensating_controls"])
    assert "test_v25_macos_tcc_paths.py" in controls
    assert "test_v25_claim_case_folding.py" in controls
    assert "SUPPORT-MATRIX.md" in controls


@pytest.mark.parametrize("bad", [
    {"owner": ""},
    {"signed": False},
    {"expires": "2026-01-01"},
    {"reason": "too short"},
    {"compensating_controls": []},
    {"question_id": "OS02"},
])
def test_malformed_exceptions_are_rejected(bad):
    mod = _load_scorer()
    assert mod.exception_problems(_exception(**bad)), f"{bad} should be refused"


def test_selftest_still_passes():
    mod = _load_scorer()
    assert mod.main(["--selftest"]) == 0

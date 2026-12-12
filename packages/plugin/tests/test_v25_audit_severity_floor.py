"""The audit gate must use the stricter of package and bank severity.

A P0 question may not be laundered into P3 by the package that failed it. This test
drives the scorer directly with a synthetic bank record.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_scorer():
    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location("audit_score_under_test", root / "scripts" / "audit_score.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bank_severity_floor_blocks_a_downgraded_p0():
    mod = _load_scorer()
    records = [
        {
            "question_id": "INS-03",
            "verdict": "FAIL",
            "severity": "P3",
            "title": "upgrade pruning drops inline config comments",
            "evidence": {"kind": "command", "detail": "seed an old tree and install", "repro": "seed; install"},
            "impact": "comments are lost",
            "fix": "preserve comments",
            "test": "assert comments remain",
        }
    ]
    bank = [{"id": "INS-03", "domain": "INS", "severity": "P0"}]
    code, report = mod.score(records, bank, require_coverage=True)
    assert code == 1
    assert report["blockers"] == 1
    assert report["blocker_list"][0]["severity"] == "P0"
    assert report["blocker_list"][0]["recorded_severity"] == "P3"


def test_bank_does_not_lighten_a_recorded_p0():
    mod = _load_scorer()
    records = [
        {
            "question_id": "INS-06",
            "verdict": "FAIL",
            "severity": "P2",
            "title": "missing PyYAML gives a raw traceback",
            "evidence": {"kind": "command", "detail": "run install without PyYAML", "repro": "python -S install.py"},
            "impact": "untyped failure",
            "fix": "typed dependency error",
            "test": "assert exit 2",
        }
    ]
    bank = [{"id": "INS-06", "domain": "INS", "severity": "P1"}]
    code, report = mod.score(records, bank, require_coverage=True)
    assert code == 1
    assert report["blocker_list"][0]["severity"] == "P1"

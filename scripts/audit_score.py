#!/usr/bin/env python3
"""Validate audit findings and enforce the v25 release gate.

This is deliberately a *refusing* instrument. It exits:
  0  every P0/P1 is PASS and coverage is complete
  1  at least one unresolved P0/P1, invalid record, or coverage gap
  2  the audit measured nothing (no findings) or the input is unreadable

Usage:
  python scripts/audit_score.py --findings docs/v25/findings --bank docs/v25/question-bank.yaml
  python scripts/audit_score.py --findings docs/v25/findings/security.json
  python scripts/audit_score.py --selftest

The self-test proves both verdicts: a known-good set must exit 0, a known-bad set
must exit 1, and an empty set must exit 2. A gate that has only ever returned PASS
is indistinguishable from a gate that does nothing.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SEVERITIES = ("P0", "P1", "P2", "P3")
VERDICTS = ("PASS", "FAIL", "UNVERIFIED", "BLOCKED")
DOMAINS = ("ARCH", "INS", "COLD", "LIFE", "SCALE", "DATA", "SEC", "GIT", "API", "UI", "OS", "MKT", "OPS")
REQUIRED = ("question_id", "verdict", "severity", "title", "evidence")
EVIDENCE_KINDS = ("file_line", "command", "payload", "test", "trace", "reasoning")


VERIFIER_MARKERS = ("status", "verifier", "verifier_path", "lens", "schema", "candidate", "commit_under_test", "results", "clause_results")


def _is_verification_artifact(data: dict[str, Any]) -> bool:
    """A reverify-*.json is evidence about findings, not a finding package.

    Auditor packages are identified by `audit_id` plus a `findings` array and carry
    no verifier markers. Verification reports (results/clause_results, or a findings
    array written to a different shape) are evidence the ledger cites, not records
    this gate scores. Without this guard the documented
    `--findings docs/v25/findings` invocation refuses to run on its own evidence
    directory. A file that is neither a package nor a recognised artifact is still
    an error.
    """
    if data.get("audit_id") and "findings" in data and not any(k in data for k in VERIFIER_MARKERS):
        return False
    return "findings" in data or any(k in data for k in VERIFIER_MARKERS)


def load_findings(paths: list[Path]) -> tuple[list[dict[str, Any]], list[str]]:
    """Load every JSON finding record under the given files/directories."""
    files: list[Path] = []
    for p in paths:
        if p.is_dir():
            files.extend(sorted(p.rglob("*.json")))
        elif p.is_file():
            files.append(p)
        else:
            return [], [f"input path does not exist: {p}"]
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"{f}: not valid JSON: {exc}")
            continue
        if isinstance(data, dict) and isinstance(data.get("findings"), list) and not _is_verification_artifact(data):
            meta = {k: data.get(k) for k in ("audit_id", "auditor", "commit", "domain")}
            for item in data["findings"]:
                if isinstance(item, dict):
                    records.append({**item, "__auditor": meta.get("auditor") or "?", "__domain": item.get("domain") or meta.get("domain") or "?"})
                else:
                    errors.append(f"{f}: findings entry is not an object")
        elif isinstance(data, dict) and _is_verification_artifact(data):
            print(f"skipped verification artifact: {f}", file=sys.stderr)
        elif isinstance(data, list):
            records.extend(x for x in data if isinstance(x, dict))
        else:
            errors.append(f"{f}: expected an object with a 'findings' array")
    return records, errors


def validate(record: dict[str, Any], index: int) -> list[str]:
    """Structural validation. Returns human-readable errors for this record."""
    errs: list[str] = []
    qid = record.get("question_id")
    if not isinstance(qid, str) or len(qid.split("-")) != 2:
        errs.append(f"findings[{index}]: invalid question_id {qid!r}")
    if record.get("verdict") not in VERDICTS:
        errs.append(f"findings[{index}] {qid}: invalid verdict {record.get('verdict')!r}")
    if record.get("severity") not in SEVERITIES:
        errs.append(f"findings[{index}] {qid}: invalid severity {record.get('severity')!r}")
    title = record.get("title")
    if not isinstance(title, str) or len(title.strip()) < 8:
        errs.append(f"findings[{index}] {qid}: title must be at least 8 characters")
    ev = record.get("evidence")
    if not isinstance(ev, dict):
        errs.append(f"findings[{index}] {qid}: evidence object is required")
    else:
        if ev.get("kind") not in EVIDENCE_KINDS:
            errs.append(f"findings[{index}] {qid}: evidence.kind must be one of {EVIDENCE_KINDS}")
        if not isinstance(ev.get("detail"), str) or len(ev["detail"].strip()) < 8:
            errs.append(f"findings[{index}] {qid}: evidence.detail must be at least 8 characters")
        if record.get("verdict") == "FAIL" and not str(ev.get("repro") or "").strip():
            errs.append(f"findings[{index}] {qid}: FAIL requires evidence.repro")
    if record.get("verdict") == "FAIL":
        for key in ("impact", "fix", "test"):
            if not str(record.get(key) or "").strip():
                errs.append(f"findings[{index}] {qid}: FAIL requires {key}")
    return errs


def load_bank(path: Path | None) -> list[dict[str, Any]]:
    """Load the question bank if PyYAML is available; otherwise return []."""
    if path is None or not path.is_file():
        return []
    try:
        import yaml  # type: ignore
    except Exception:
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for domain in (data or {}).get("domains") or []:
        did = str(domain.get("id") or "")
        for q in domain.get("questions") or []:
            if isinstance(q, dict) and q.get("id"):
                out.append({"id": str(q["id"]), "domain": did, "severity": str(q.get("severity") or "P2")})
    return out


_SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def _effective_severity(recorded: str, bank: str) -> str:
    """The stricter of the package's recorded severity and the question bank's severity.

    A package may record a *lighter* severity than the bank because the auditor saw a
    narrower symptom; that must never downgrade a bank P0/P1 blocker. The gate uses the
    stricter value so a P0 question cannot be laundered into P3 by the package that
    failed it.
    """
    rec = str(recorded or "P2").strip().upper()
    bn = str(bank or "").strip().upper()
    if rec not in _SEVERITY_RANK:
        rec = "P2"
    if bn not in _SEVERITY_RANK:
        return rec
    return rec if _SEVERITY_RANK[rec] <= _SEVERITY_RANK[bn] else bn


def score(records: list[dict[str, Any]], bank: list[dict[str, Any]], require_coverage: bool) -> tuple[int, dict[str, Any]]:
    """Return (exit_code, report). No I/O, so the self-test can call it directly."""
    if not records:
        return 2, {"reason": "no findings supplied: the audit measured nothing", "records": 0}

    invalid: list[str] = []
    for i, rec in enumerate(records):
        invalid.extend(validate(rec, i))
    if invalid:
        return 1, {"reason": "invalid finding records", "errors": invalid, "records": len(records)}

    by_q: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_q[str(rec["question_id"])].append(rec)

    # A question is resolved only when every observation of it is PASS. A single
    # FAIL/BLOCKED/UNVERIFIED from an independent auditor dominates a PASS.
    bank_sev = {str(q.get("id")): str(q.get("severity") or "") for q in (bank or [])}
    unresolved: list[dict[str, Any]] = []
    passed = 0
    for qid, recs in sorted(by_q.items()):
        bad = [r for r in recs if r["verdict"] != "PASS"]
        if bad:
            for r in bad:
                eff = _effective_severity(str(r.get("severity") or ""), bank_sev.get(qid, ""))
                if eff != r.get("severity"):
                    r = dict(r)
                    r["recorded_severity"] = r.get("severity")
                    r["severity"] = eff
                unresolved.append(r)
        else:
            passed += 1

    blockers = [r for r in unresolved if r.get("severity") in ("P0", "P1")]
    coverage_gaps: list[str] = []
    if bank and require_coverage:
        answered = set(by_q)
        coverage_gaps = [q["id"] for q in bank if q["id"] not in answered]

    domain_rows: list[dict[str, Any]] = []
    for domain in DOMAINS:
        if bank:
            bank_qids = {q["id"] for q in bank if q["domain"] == domain}
            qids = bank_qids if require_coverage else {q for q in bank_qids if q in by_q}
        else:
            qids = {str(r["question_id"]) for r in records if (r.get("__domain") or r.get("domain")) == domain}
        if not qids:
            continue
        ok = sum(1 for q in qids if q in by_q and all(r["verdict"] == "PASS" for r in by_q[q]))
        domain_rows.append({"domain": domain, "passed": ok, "total": len(qids), "score": round(100.0 * ok / len(qids), 1)})

    gate = 0
    if blockers or (require_coverage and coverage_gaps):
        gate = 1

    report = {
        "records": len(records),
        "questions": len(by_q),
        "passed": passed,
        "unresolved": len(unresolved),
        "blockers": len(blockers),
        "coverage_gaps": coverage_gaps,
        "coverage_enforced": require_coverage,
        "domains": domain_rows,
        "blocker_list": [
            {"question_id": r["question_id"], "severity": r["severity"], "recorded_severity": r.get("recorded_severity"), "verdict": r["verdict"], "title": r["title"], "auditor": r.get("__auditor")}
            for r in blockers
        ],
        "verdict_counts": dict(Counter(r["verdict"] for r in records)),
    }
    return gate, report


def print_report(report: dict[str, Any]) -> None:
    print("=" * 72)
    print("hermes-swarm v25 audit gate")
    print("=" * 72)
    if report.get("reason"):
        print(f"REFUSED: {report['reason']}")
    for err in report.get("errors") or []:
        print(f"  INVALID: {err}")
    if "records" in report:
        print(f"records={report['records']} questions={report.get('questions', 0)} "
              f"passed={report.get('passed', 0)} unresolved={report.get('unresolved', 0)} "
              f"blockers={report.get('blockers', 0)}")
        counts = report.get("verdict_counts") or {}
        if counts:
            print("verdicts: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
        if report.get("domains"):
            print("\nDOMAIN SCORES")
            for row in report["domains"]:
                print(f"  {row['domain']:<6} {row['passed']:>3}/{row['total']:<3} {row['score']:>5.1f}%")
        if report.get("blocker_list"):
            print("\nUNRESOLVED P0/P1")
            for b in report["blocker_list"]:
                note = f" (recorded {b['recorded_severity']})" if b.get("recorded_severity") else ""
                print(f"  [{b['severity']}] {b['question_id']} {b['verdict']}: {b['title']}{note}")
        if report.get("coverage_gaps"):
            print(f"\nCOVERAGE GAPS ({len(report['coverage_gaps'])}): " + ", ".join(report["coverage_gaps"][:40]))
            if len(report["coverage_gaps"]) > 40:
                print(f"  ... and {len(report['coverage_gaps']) - 40} more")
    if not report.get("records"):
        result = "REFUSED (measured nothing)" if report.get("reason") else "FAIL (measured nothing)"
    elif report.get("errors"):
        result = "FAIL (invalid finding records)"
    elif report.get("blockers") or report.get("coverage_gaps"):
        result = "FAIL"
    elif not report.get("coverage_enforced", True):
        result = "PARTIAL (coverage not enforced)"
    else:
        result = "PASS"
    print("\nRESULT: " + result)
    print("=" * 72)


def selftest() -> int:
    """Prove the gate can return both verdicts and can refuse an empty audit."""
    good = [
        {"question_id": "INS-01", "verdict": "PASS", "severity": "P0", "title": "fresh install passes",
         "evidence": {"kind": "command", "detail": "install.py --hermes-home tmp exited 0", "command": "python scripts/install.py --hermes-home tmp"}},
        {"question_id": "SEC-01", "verdict": "PASS", "severity": "P0", "title": "route auth matrix passes",
         "evidence": {"kind": "test", "detail": "test_v24_wave0_security_and_lifecycle.py passed"}},
    ]
    bad = [{
        "question_id": "INS-02", "verdict": "FAIL", "severity": "P0", "title": "locked upgrade pre-deletes files",
        "evidence": {"kind": "command", "detail": "sibling file removed before PermissionError", "repro": "hold one file, run install"},
        "impact": "data loss on upgrade", "fix": "stage and replace without pre-delete", "test": "simulated lock test",
    }]
    code_good, rep_good = score(good, [], False)
    code_bad, rep_bad = score(bad, [], False)
    code_empty, rep_empty = score([], [], False)
    ok = (code_good == 0 and code_bad == 1 and code_empty == 2
          and rep_good.get("blockers") == 0 and rep_bad.get("blockers") == 1)
    print(f"selftest: good={code_good} (want 0) bad={code_bad} (want 1) empty={code_empty} (want 2) -> {'PASS' if ok else 'FAIL'}")
    if not ok:
        print_report(rep_bad)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--findings", nargs="+", type=Path, help="JSON file(s) or directory of auditor findings")
    ap.add_argument("--bank", type=Path, default=Path("docs/v25/question-bank.yaml"), help="question bank for coverage/domain scores")
    ap.add_argument("--no-require-coverage", action="store_true", help="do not fail on unanswered questions")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    ap.add_argument("--selftest", action="store_true", help="prove the gate can pass and fail")
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest()
    if not args.findings:
        print("REFUSED: no --findings supplied; refusing to report a clean audit from zero evidence", file=sys.stderr)
        return 2

    records, load_errors = load_findings(args.findings)
    if load_errors:
        for err in load_errors:
            print(f"INVALID: {err}", file=sys.stderr)
        return 1
    if not args.no_require_coverage:
        if not args.bank.is_file():
            print(f"REFUSED: question bank not found at {args.bank}; coverage cannot be measured", file=sys.stderr)
            return 2
        bank = load_bank(args.bank)
        if not bank:
            print(f"REFUSED: question bank at {args.bank} could not be parsed (PyYAML missing or invalid YAML)", file=sys.stderr)
            return 2
    else:
        bank = load_bank(args.bank)
    code, report = score(records, bank, not args.no_require_coverage)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_report(report)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

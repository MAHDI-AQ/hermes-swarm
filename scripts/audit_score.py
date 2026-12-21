#!/usr/bin/env python3
"""Validate audit findings and enforce the v25 release gate.

This is deliberately a *refusing* instrument. It exits:
  0  every P0/P1 is PASS, or every non-PASS P1 is covered by an unexpired signed
     exception, and coverage is complete
  1  at least one unresolved P0/P1 without a valid exception, invalid record, or
     coverage gap
  2  the audit measured nothing (no findings) or the input is unreadable

Usage:
  python scripts/audit_score.py --findings docs/v25/findings --bank docs/v25/question-bank.yaml
  python scripts/audit_score.py --findings docs/v25/findings/security.json
  python scripts/audit_score.py --findings docs/v25/findings --exceptions docs/v25/exceptions.yaml
  python scripts/audit_score.py --selftest

Signed exceptions live in ``docs/v25/exceptions.yaml`` (``--exceptions PATH``). An
exception only ever makes a non-PASS row *non-blocking*; it never turns it into a
PASS, it must be a P1, it must carry an owner and an expiry, and a P0 exception is
refused outright.

The self-test proves every verdict: a known-good set must exit 0, a known-bad set
must exit 1, an empty set must exit 2, and the exception path must accept a live
P1, refuse an expired P1 and refuse a P0. A gate that has only ever returned PASS
is indistinguishable from a gate that does nothing.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

SEVERITIES = ("P0", "P1", "P2", "P3")
VERDICTS = ("PASS", "FAIL", "UNVERIFIED", "BLOCKED")
DOMAINS = ("ARCH", "INS", "COLD", "LIFE", "SCALE", "DATA", "SEC", "GIT", "API", "UI", "OS", "MKT", "OPS")
REQUIRED = ("question_id", "verdict", "severity", "title", "evidence")
EVIDENCE_KINDS = ("file_line", "command", "payload", "test", "trace", "reasoning")

DEFAULT_EXCEPTIONS = Path("docs/v25/exceptions.yaml")
EXCEPTION_SEVERITY = "P1"
QUESTION_ID_RE = re.compile(r"^[A-Z]{2,5}-[0-9]{2}$")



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


def _parse_date(value: Any) -> date | None:
    """Accept an ISO date string or a YAML-parsed date/datetime; else None."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def exception_problems(entry: dict[str, Any], index: int = 0) -> list[str]:
    """Structural problems with one signed exception. A P0 is always a problem.

    "No P0 exception is allowed. A P1 exception without an expiry is not an
    exception; it is a release lie." Both halves of the ledger's policy are
    enforced here, so neither the CLI nor a direct `score()` call can bypass them.
    """
    tag = f"exceptions[{index}] {entry.get('question_id') or '?'}"
    errs: list[str] = []
    qid = entry.get("question_id")
    if not isinstance(qid, str) or not QUESTION_ID_RE.match(qid.strip()):
        errs.append(f"{tag}: invalid question_id {qid!r}")
    sev = str(entry.get("severity") or "").strip().upper()
    if sev == "P0":
        errs.append(f"{tag}: P0 exceptions are never allowed")
    elif sev != EXCEPTION_SEVERITY:
        errs.append(f"{tag}: only {EXCEPTION_SEVERITY} answers may be excepted, got {sev or 'none'!r}")
    if not str(entry.get("owner") or "").strip():
        errs.append(f"{tag}: owner is required (an unsigned exception is not an exception)")
    if not entry.get("signed"):
        errs.append(f"{tag}: signed is required (an unsigned exception is not an exception)")
    accepted = _parse_date(entry.get("accepted"))
    expires = _parse_date(entry.get("expires"))
    if accepted is None:
        errs.append(f"{tag}: accepted must be an ISO date")
    if expires is None:
        errs.append(f"{tag}: expires must be an ISO date")
    elif accepted is not None and expires < accepted:
        errs.append(f"{tag}: expires {expires.isoformat()} is before accepted {accepted.isoformat()}")
    if len(str(entry.get("reason") or "").strip()) < 20:
        errs.append(f"{tag}: reason must name why the question is unmeasurable (at least 20 characters)")
    controls = entry.get("compensating_controls")
    if not isinstance(controls, list) or not [c for c in controls if str(c).strip()]:
        errs.append(f"{tag}: compensating_controls must be a non-empty list")
    return errs


def exception_rejection(entry: dict[str, Any], today: date) -> str | None:
    """Why this exception may not be applied today; None when it may be applied."""
    problems = exception_problems(entry)
    if problems:
        return problems[0]
    expires = _parse_date(entry.get("expires"))
    if expires is not None and expires < today:
        return f"expired on {expires.isoformat()}"
    return None


def load_exceptions(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Load the signed-exception file. Any problem is fatal for the run.

    Returns (exceptions, errors). A caller that gets errors must refuse rather
    than score with a partial set: a half-read exception file is a way to make a
    blocker disappear by accident.
    """
    try:
        import yaml  # type: ignore
    except Exception as exc:  # pragma: no cover - PyYAML is a hard dependency
        return [], [f"exceptions file {path} needs PyYAML: {exc}"]
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], [f"{path}: not valid YAML: {exc}"]
    if data is None:
        return [], []
    if not isinstance(data, dict) or not isinstance(data.get("exceptions"), list):
        return [], [f"{path}: expected a mapping with an 'exceptions' list"]

    policy = data.get("policy") if isinstance(data.get("policy"), dict) else {}
    declared = str(policy.get("p0_exceptions") or "").strip().lower()
    if declared and declared not in ("never", "forbidden", "not allowed", "none"):
        return [], [f"{path}: policy.p0_exceptions must be 'never' (P0 exceptions are never allowed)"]

    out: list[dict[str, Any]] = []
    errors: list[str] = []
    for i, item in enumerate(data["exceptions"]):
        if not isinstance(item, dict):
            errors.append(f"{path}: exceptions[{i}] is not a mapping")
            continue
        problems = exception_problems(item, i)
        errors.extend(f"{path}: {p}" for p in problems)
        if not problems:
            out.append(item)
    return out, errors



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


def score(
    records: list[dict[str, Any]],
    bank: list[dict[str, Any]],
    require_coverage: bool,
    exceptions: list[dict[str, Any]] | None = None,
    today: date | None = None,
) -> tuple[int, dict[str, Any]]:
    """Return (exit_code, report). No I/O, so the self-test can call it directly.

    `exceptions` are signed P1 exceptions (see `load_exceptions`). An exception
    removes a *non-PASS P1* row from the blocker set; it never rewrites the row's
    verdict, it never covers a P0 (the gate would have to see the row at P1, and
    `_effective_severity` keeps the bank's P0 floor), and an expired one does
    nothing at all.
    """
    if not records:
        return 2, {"reason": "no findings supplied: the audit measured nothing", "records": 0}

    invalid: list[str] = []
    for i, rec in enumerate(records):
        invalid.extend(validate(rec, i))
    if invalid:
        return 1, {"reason": "invalid finding records", "errors": invalid, "records": len(records)}

    today = today or date.today()
    usable: dict[str, dict[str, Any]] = {}
    rejected: list[dict[str, Any]] = []
    for entry in exceptions or []:
        if not isinstance(entry, dict):
            rejected.append({"question_id": "", "reason": "exception is not a mapping"})
            continue
        qid = str(entry.get("question_id") or "").strip()
        why = exception_rejection(entry, today)
        if why:
            rejected.append({"question_id": qid, "reason": why})
            continue
        if qid in usable:
            rejected.append({"question_id": qid, "reason": "duplicate exception for the same question"})
            continue
        usable[qid] = entry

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

    blockers: list[dict[str, Any]] = []
    accepted: list[dict[str, Any]] = []
    for row in unresolved:
        severity = row.get("severity")
        if severity == "P1":
            exc = usable.get(str(row["question_id"]))
            if exc is not None:
                expires_on = _parse_date(exc.get("expires"))
                accepted.append(
                    {
                        "question_id": str(row["question_id"]),
                        "severity": "P1",
                        "verdict": row["verdict"],
                        "title": row["title"],
                        "owner": str(exc.get("owner")).strip(),
                        "expires": expires_on.isoformat() if expires_on else "",
                    }
                )
                continue
        elif severity == "P0" and str(row["question_id"]) in usable:
            rejected.append(
                {
                    "question_id": str(row["question_id"]),
                    "reason": "row is P0; a P1 exception cannot cover a P0",
                }
            )
            usable.pop(str(row["question_id"]), None)
        if severity in ("P0", "P1"):
            blockers.append(row)

    accepted_ids = sorted({a["question_id"] for a in accepted})
    accepted_list: list[dict[str, Any]] = []
    for qid in accepted_ids:
        accepted_list.append(next(a for a in accepted if a["question_id"] == qid))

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
        "accepted_exceptions": len(accepted_list),
        "exceptions_loaded": len(exceptions or []),
        "coverage_gaps": coverage_gaps,
        "coverage_enforced": require_coverage,
        "domains": domain_rows,
        "blocker_list": [
            {"question_id": r["question_id"], "severity": r["severity"], "recorded_severity": r.get("recorded_severity"), "verdict": r["verdict"], "title": r["title"], "auditor": r.get("__auditor")}
            for r in blockers
        ],
        "accepted_exception_list": accepted_list,
        "rejected_exceptions": rejected,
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
        print(f"records={report['records']} passed={report.get('passed', 0)} "
              f"unresolved={report.get('unresolved', 0)} blockers={report.get('blockers', 0)} "
              f"accepted_exceptions={report.get('accepted_exceptions', 0)}")
        print(f"questions={report.get('questions', 0)} coverage_enforced={report.get('coverage_enforced', True)}")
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
        if report.get("accepted_exception_list"):
            print(f"\nACCEPTED EXCEPTIONS ({report['accepted_exceptions']}, signed P1, non-blocking)")
            for a in report["accepted_exception_list"]:
                print(f"  [{a['severity']}] {a['question_id']} {a['verdict']}: {a['title']} "
                      f"— owner {a['owner']}, expires {a['expires']}")
        if report.get("rejected_exceptions"):
            print("\nEXCEPTIONS NOT APPLIED")
            for r in report["rejected_exceptions"]:
                print(f"  {r['question_id'] or '?'}: {r['reason']}")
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
    elif report.get("accepted_exceptions"):
        n = report["accepted_exceptions"]
        result = f"PASS ({n} accepted P1 exception{'s' if n != 1 else ''})"
    else:
        result = "PASS"
    print("\nRESULT: " + result)
    print("=" * 72)


def selftest() -> int:
    """Prove the gate can return every verdict, including the exception path."""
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
    warn = [{
        "question_id": "OS-02", "verdict": "UNVERIFIED", "severity": "P1",
        "title": "macOS APFS case-collision and TCC-protected paths remain unmeasured",
        "evidence": {"kind": "command", "detail": "hosted macOS pre-grants Full Disk Access to the job chain"},
    }]
    p0_row = [{
        "question_id": "OS-02", "verdict": "FAIL", "severity": "P0",
        "title": "macOS APFS case-collision and TCC-protected paths remain unmeasured",
        "evidence": {"kind": "command", "detail": "a P0 summary composes on at least eight characters", "repro": "score a P0 row"},
        "impact": "silent false green on macOS", "fix": "measure on a host", "test": "darwin oracle",
    }]
    exc = {
        "question_id": "OS-02", "severity": "P1", "owner": "repository owner", "signed": True,
        "accepted": "2026-12-12", "expires": "2027-03-12",
        "reason": "the hosted runner pre-grants Full Disk Access, so a TCC denial cannot be measured there",
        "compensating_controls": ["APFS CI probe", "typed TCC fail-closed tests"],
    }
    expired = {**exc, "accepted": "2025-01-01", "expires": "2025-04-01"}
    p0_exception = {**exc, "severity": "P0"}
    today = date(2026, 12, 12)

    code_good, rep_good = score(good, [], False)
    code_bad, rep_bad = score(bad, [], False)
    code_empty, rep_empty = score([], [], False)
    code_acc, rep_acc = score(warn, [], False, exceptions=[exc], today=today)
    code_exp, rep_exp = score(warn, [], False, exceptions=[expired], today=today)
    code_p0exc, rep_p0exc = score(warn, [], False, exceptions=[p0_exception], today=today)
    code_p0row, rep_p0row = score(p0_row, [], False, exceptions=[exc], today=today)
    ok = (code_good == 0 and code_bad == 1 and code_empty == 2
          and rep_good.get("blockers") == 0 and rep_bad.get("blockers") == 1
          and code_acc == 0 and rep_acc.get("accepted_exceptions") == 1 and rep_acc.get("blockers") == 0
          and code_exp == 1 and rep_exp.get("accepted_exceptions") == 0 and rep_exp.get("blockers") == 1
          and code_p0exc == 1 and rep_p0exc.get("accepted_exceptions") == 0
          and code_p0row == 1 and rep_p0row.get("blockers") == 1)
    print(f"selftest: good={code_good} (want 0) bad={code_bad} (want 1) empty={code_empty} (want 2) "
          f"accepted={code_acc} (want 0) expired={code_exp} (want 1) "
          f"p0_exception={code_p0exc} (want 1) p0_row={code_p0row} (want 1) -> {'PASS' if ok else 'FAIL'}")
    if not ok:
        print_report(rep_bad)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if callable(rec):
            try:
                rec(encoding="utf-8", errors="replace")
            except Exception:
                pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--findings", nargs="+", type=Path, help="JSON file(s) or directory of auditor findings")
    ap.add_argument("--bank", type=Path, default=Path("docs/v25/question-bank.yaml"), help="question bank for coverage/domain scores")
    ap.add_argument("--no-require-coverage", action="store_true", help="do not fail on unanswered questions")
    ap.add_argument("--exceptions", type=Path, default=None,
                    help=f"signed P1 exceptions (default: {DEFAULT_EXCEPTIONS})")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    ap.add_argument("--selftest", action="store_true", help="prove the gate can pass, fail and except")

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

    exceptions_path = args.exceptions if args.exceptions is not None else DEFAULT_EXCEPTIONS
    if exceptions_path.is_file():
        exceptions, exception_errors = load_exceptions(exceptions_path)
        if exception_errors:
            for err in exception_errors:
                print(f"REFUSED: {err}", file=sys.stderr)
            return 2
    elif args.exceptions is not None:
        print(f"REFUSED: exceptions file not found at {exceptions_path}", file=sys.stderr)
        return 2
    else:
        exceptions = []
        print(f"note: no signed-exception file at {exceptions_path}; scoring without exceptions", file=sys.stderr)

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
    code, report = score(records, bank, not args.no_require_coverage, exceptions=exceptions)
    report["exceptions_source"] = str(exceptions_path) if exceptions else None

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_report(report)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

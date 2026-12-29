#!/usr/bin/env python3
"""Read-only GitHub repository governance and hygiene auditor.

Audits a GitHub repository (live via read-only ``gh api`` GET requests, or offline
via ``--offline-fixture PATH``) for:

1. ``delete_branch_on_merge`` enabled.
2. ``has_wiki`` disabled when unused (informational advisory).
3. Default branch protection via classic branch protection or an active branch
   ruleset requiring status checks, blocking force-push, and blocking deletion.
4. Active branch count within budget (default ``<= 5``).
5. SemVer ``v*`` tag-to-GitHub-Release parity (ignores draft releases).
6. Recent CI run failure hygiene (warns if the latest completed default-branch
   run did not succeed).

Strictly read-only: NEVER executes remote mutations. Prints exact opt-in
``gh`` remediation commands for operator review.

Exit codes:
    0  clean (or advisory mode with findings)
    1  blocking findings detected under ``--strict``
    2  missing/invalid input or read-only API failure
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")
SEMVER_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?$")
DEFAULT_MAX_BRANCHES = 5
PASSING_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
BLOCKING_SEVERITIES = frozenset({"error", "warning"})
REQUIRED_FIXTURE_KEYS = frozenset({"repo"})


class AuditInputError(Exception):
    """Invalid input, missing fixture, or read-only fetch failure (exit 2)."""


def validate_repo_slug(repo: str) -> str:
    """Validate ``owner/name`` strictly to prevent flag injection or path traversal."""
    cleaned = repo.strip()
    if not REPO_RE.match(cleaned):
        raise AuditInputError(f"invalid repository slug {repo!r}: expected owner/name")
    owner, name = cleaned.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise AuditInputError(f"invalid repository slug {repo!r}")
    return cleaned


def _flatten_slurped_list(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        return []
    if data and all(isinstance(item, list) for item in data):
        flat: list[dict[str, Any]] = []
        for page in data:
            for item in page:
                if isinstance(item, dict):
                    flat.append(item)
        return flat
    return [item for item in data if isinstance(item, dict)]


def _gh_get_raw(endpoint: str, *, paginate: bool = False) -> tuple[int, str, str]:
    """Execute a strictly read-only ``gh api`` GET request."""
    cmd = ["gh", "api"]
    if paginate:
        cmd.extend(["--paginate", "--slurp"])
    cmd.append(endpoint)
    kw: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 30,
        "check": False,
    }
    if os.name == "nt":
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if cf:
            kw["creationflags"] = cf
    try:
        res = subprocess.run(cmd, **kw)
    except OSError as exc:
        raise AuditInputError(f"failed to invoke gh CLI: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise AuditInputError(f"gh api timed out for {endpoint}") from exc
    return res.returncode, res.stdout, res.stderr


def _gh_get_json(
    endpoint: str,
    *,
    paginate: bool = False,
    allow_404: bool = False,
) -> Any:
    code, stdout, stderr = _gh_get_raw(endpoint, paginate=paginate)
    if code != 0:
        if allow_404 and ("404" in stderr or "Not Found" in stderr or "Branch not protected" in stderr):
            return None
        detail = (stderr or stdout).strip()[:300]
        raise AuditInputError(f"gh api GET {endpoint} failed (exit {code}): {detail}")
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise AuditInputError(f"invalid JSON from gh api GET {endpoint}: {exc}") from exc


def fetch_live_snapshot(repo: str) -> dict[str, Any]:
    """Fetch repository governance metadata using strictly read-only GET calls."""
    slug = validate_repo_slug(repo)
    repo_meta = _gh_get_json(f"repos/{slug}")
    if not isinstance(repo_meta, dict):
        raise AuditInputError(f"unexpected repo metadata payload for {slug}")
    default_branch = str(repo_meta.get("default_branch") or "main")
    quoted_branch = quote(default_branch, safe="")

    branches = _flatten_slurped_list(_gh_get_json(f"repos/{slug}/branches", paginate=True))
    tags = _flatten_slurped_list(_gh_get_json(f"repos/{slug}/tags", paginate=True))
    releases = _flatten_slurped_list(_gh_get_json(f"repos/{slug}/releases", paginate=True))
    rulesets_raw = _flatten_slurped_list(_gh_get_json(f"repos/{slug}/rulesets", paginate=True))
    rulesets: list[dict[str, Any]] = []
    for rs in rulesets_raw:
        rs_id = rs.get("id")
        if (
            rs.get("enforcement") == "active"
            and rs.get("target") == "branch"
            and "rules" not in rs
            and rs_id is not None
        ):
            detail = _gh_get_json(f"repos/{slug}/rulesets/{rs_id}", allow_404=True)
            rulesets.append(detail if isinstance(detail, dict) else rs)
        else:
            rulesets.append(rs)

    protection = _gh_get_json(
        f"repos/{slug}/branches/{quoted_branch}/protection",
        allow_404=True,
    )
    open_pulls = _flatten_slurped_list(
        _gh_get_json(f"repos/{slug}/pulls?state=open&per_page=100", paginate=True)
    )
    open_issues_raw = _flatten_slurped_list(
        _gh_get_json(f"repos/{slug}/issues?state=open&per_page=100", paginate=True)
    )
    open_issues = [item for item in open_issues_raw if "pull_request" not in item]

    runs_payload = _gh_get_json(f"repos/{slug}/actions/runs?per_page=20")
    workflow_runs: list[dict[str, Any]] = []
    if isinstance(runs_payload, dict) and isinstance(runs_payload.get("workflow_runs"), list):
        workflow_runs = [r for r in runs_payload["workflow_runs"] if isinstance(r, dict)]

    return {
        "repo": repo_meta,
        "branches": branches,
        "tags": tags,
        "releases": releases,
        "rulesets": rulesets,
        "default_branch_protection": protection if isinstance(protection, dict) else None,
        "open_pulls": open_pulls,
        "open_issues": open_issues,
        "workflow_runs": workflow_runs,
    }


def load_offline_fixture(path: Path) -> dict[str, Any]:
    """Load and validate an offline JSON audit fixture."""
    if not path.is_file():
        raise AuditInputError(f"offline fixture not found: {path}")
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise AuditInputError(f"failed to load offline fixture {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise AuditInputError("offline fixture root must be a JSON object")
    missing = sorted(k for k in REQUIRED_FIXTURE_KEYS if not isinstance(data.get(k), dict))
    if missing:
        raise AuditInputError(f"offline fixture missing required object key(s): {', '.join(missing)}")
    return data


def _ruleset_covers_default_branch(ruleset: dict[str, Any], default_branch: str) -> bool:
    if ruleset.get("enforcement") != "active" or ruleset.get("target") != "branch":
        return False
    conditions = ruleset.get("conditions")
    if not isinstance(conditions, dict):
        return False
    ref_name = conditions.get("ref_name")
    if not isinstance(ref_name, dict):
        return False
    includes = ref_name.get("include") or []
    excludes = ref_name.get("exclude") or []
    if not isinstance(includes, list) or not isinstance(excludes, list):
        return False
    targets = {"~DEFAULT_BRANCH", "~ALL", f"refs/heads/{default_branch}", default_branch}
    if any(exc in targets for exc in excludes):
        return False
    return any(inc in targets for inc in includes)


def _evaluate_branch_protection(
    default_branch: str,
    protection: dict[str, Any] | None,
    rulesets: list[dict[str, Any]],
) -> tuple[bool, list[str], str]:
    """Return ``(ok, missing_controls, source_summary)``."""
    # Check active rulesets targeting default branch.
    ruleset_controls: set[str] = set()
    covering_rulesets: list[str] = []
    for rs in rulesets:
        if not _ruleset_covers_default_branch(rs, default_branch):
            continue
        covering_rulesets.append(str(rs.get("name") or rs.get("id") or "ruleset"))
        for rule in rs.get("rules") or []:
            if not isinstance(rule, dict):
                continue
            rtype = rule.get("type")
            if rtype in {"required_status_checks", "non_fast_forward", "deletion"}:
                ruleset_controls.add(str(rtype))

    classic_controls: set[str] = set()
    if isinstance(protection, dict):
        if isinstance(protection.get("required_status_checks"), dict):
            classic_controls.add("required_status_checks")
        allow_fp = protection.get("allow_force_pushes")
        if not (isinstance(allow_fp, dict) and allow_fp.get("enabled") is True):
            classic_controls.add("non_fast_forward")
        allow_del = protection.get("allow_deletions")
        if not (isinstance(allow_del, dict) and allow_del.get("enabled") is True):
            classic_controls.add("deletion")

    combined = ruleset_controls | classic_controls
    missing: list[str] = []
    if "required_status_checks" not in combined:
        missing.append("required_status_checks")
    if "non_fast_forward" not in combined:
        missing.append("block force-push")
    if "deletion" not in combined:
        missing.append("block branch deletion")

    if covering_rulesets and isinstance(protection, dict):
        source = f"ruleset({', '.join(covering_rulesets)}) + classic"
    elif covering_rulesets:
        source = f"ruleset({', '.join(covering_rulesets)})"
    elif isinstance(protection, dict):
        source = "classic"
    else:
        source = "none"

    return (len(missing) == 0), missing, source


def _latest_default_branch_run(
    workflow_runs: list[dict[str, Any]],
    default_branch: str,
) -> tuple[dict[str, Any] | None, int]:
    """Return ``(latest_completed_default_branch_run, recent_failure_count)``."""
    branch_runs = [
        r for r in workflow_runs if r.get("head_branch") == default_branch and r.get("status") == "completed"
    ]
    branch_runs.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    recent_five = branch_runs[:5]
    recent_failures = sum(
        1 for r in recent_five if str(r.get("conclusion") or "").lower() not in PASSING_CONCLUSIONS
    )
    latest = branch_runs[0] if branch_runs else None
    return latest, recent_failures


def audit_snapshot(
    snapshot: dict[str, Any],
    *,
    repo_override: str | None = None,
    max_branches: int = DEFAULT_MAX_BRANCHES,
) -> dict[str, Any]:
    """Evaluate all governance checks against a repo snapshot without side effects."""
    repo_meta = snapshot.get("repo") or {}
    repo_name = str(repo_override or repo_meta.get("full_name") or "owner/repo")
    default_branch = str(repo_meta.get("default_branch") or "main")
    branches = [b for b in (snapshot.get("branches") or []) if isinstance(b, dict)]
    tags = [t for t in (snapshot.get("tags") or []) if isinstance(t, dict)]
    releases = [r for r in (snapshot.get("releases") or []) if isinstance(r, dict)]
    rulesets = [r for r in (snapshot.get("rulesets") or []) if isinstance(r, dict)]
    protection = snapshot.get("default_branch_protection")
    if not isinstance(protection, dict):
        protection = None
    open_pulls = [p for p in (snapshot.get("open_pulls") or []) if isinstance(p, dict)]
    open_issues = [i for i in (snapshot.get("open_issues") or []) if isinstance(i, dict)]
    workflow_runs = [r for r in (snapshot.get("workflow_runs") or []) if isinstance(r, dict)]

    findings: list[dict[str, str]] = []
    remediations: list[str] = []

    def add_finding(finding_id: str, severity: str, message: str, remediation: str | None = None) -> None:
        item = {"id": finding_id, "severity": severity, "message": message}
        if remediation:
            item["remediation"] = remediation
            if remediation not in remediations:
                remediations.append(remediation)
        findings.append(item)

    # 1. delete_branch_on_merge
    if repo_meta.get("delete_branch_on_merge") is not True:
        add_finding(
            "delete_branch_on_merge",
            "warning",
            "delete_branch_on_merge is disabled; merged feature branches will accumulate.",
            f"gh api -X PATCH repos/{repo_name} -F delete_branch_on_merge=true",
        )

    # 2. has_wiki (advisory info when enabled)
    if repo_meta.get("has_wiki") is True:
        add_finding(
            "has_wiki_enabled",
            "info",
            "has_wiki is enabled; disable it if repository documentation lives in docs/.",
            f"gh api -X PATCH repos/{repo_name} -F has_wiki=false",
        )

    # 3. Default branch protection / active ruleset
    bp_ok, bp_missing, bp_source = _evaluate_branch_protection(default_branch, protection, rulesets)
    if not bp_ok:
        detail = (
            f"default branch '{default_branch}' is unprotected (missing: {', '.join(bp_missing)})."
            if bp_source == "none"
            else f"default branch '{default_branch}' protection ({bp_source}) is missing: {', '.join(bp_missing)}."
        )
        rem = (
            f"gh api -X POST repos/{repo_name}/rulesets --input - <<< "
            f"'{{\"name\":\"protect-{default_branch}\",\"target\":\"branch\",\"enforcement\":\"active\","
            f"\"conditions\":{{\"ref_name\":{{\"include\":[\"~DEFAULT_BRANCH\"],\"exclude\":[]}}}},"
            f"\"rules\":[{{\"type\":\"deletion\"}},{{\"type\":\"non_fast_forward\"}},"
            f"{{\"type\":\"required_status_checks\",\"parameters\":{{\"strict_required_status_checks_policy\":true,"
            f"\"required_status_checks\":[{{\"context\":\"<required-check-name>\"}}]}}}}]}}'"
        )
        add_finding("default_branch_protection", "warning", detail, rem)

    # 4. Active branch count (<= max_branches)
    if len(branches) > max_branches:
        names = ", ".join(str(b.get("name", "?")) for b in branches[:10])
        suffix = " ..." if len(branches) > 10 else ""
        add_finding(
            "active_branch_count",
            "warning",
            f"active branch count is {len(branches)} (limit <= {max_branches}): {names}{suffix}",
            f"# Delete merged stale branches manually after verifying no open PRs:\n"
            f"# gh api -X DELETE repos/{repo_name}/git/refs/heads/<merged-branch>",
        )

    # 5. SemVer tag-to-GitHub-Release parity
    published_release_tags = {
        str(r.get("tag_name"))
        for r in releases
        if r.get("tag_name") and not r.get("draft", False)
    }
    semver_tags = [str(t.get("name")) for t in tags if t.get("name") and SEMVER_TAG_RE.match(str(t.get("name")))]
    missing_releases = [tag for tag in semver_tags if tag not in published_release_tags]
    if missing_releases:
        first_rem = f"gh release create {missing_releases[0]} --repo {repo_name} --generate-notes"
        add_finding(
            "missing_github_release",
            "warning",
            f"SemVer tag(s) missing a published GitHub Release: {', '.join(missing_releases)}",
            first_rem,
        )
        for tag in missing_releases[1:]:
            cmd = f"gh release create {tag} --repo {repo_name} --generate-notes"
            if cmd not in remediations:
                remediations.append(cmd)

    # 6. Recent CI run failure hygiene
    latest_run, recent_failures = _latest_default_branch_run(workflow_runs, default_branch)
    if latest_run is not None:
        conclusion = str(latest_run.get("conclusion") or "").lower()
        if conclusion not in PASSING_CONCLUSIONS:
            run_id = latest_run.get("id", "?")
            run_name = latest_run.get("name", "CI")
            head_sha = str(latest_run.get("head_sha") or "")[:12]
            add_finding(
                "recent_ci_failure",
                "warning",
                f"latest completed '{default_branch}' workflow run '{run_name}' (#{run_id}, {head_sha}) "
                f"ended with conclusion='{conclusion}'.",
                f"gh run view {run_id} --repo {repo_name} --log-failed",
            )

    blocking_count = sum(1 for f in findings if f["severity"] in BLOCKING_SEVERITIES)
    info_count = sum(1 for f in findings if f["severity"] == "info")

    return {
        "repo": repo_name,
        "default_branch": default_branch,
        "summary": {
            "delete_branch_on_merge": repo_meta.get("delete_branch_on_merge") is True,
            "has_wiki": repo_meta.get("has_wiki") is True,
            "default_branch_protection_source": bp_source,
            "branch_count": len(branches),
            "tag_count": len(tags),
            "semver_tag_count": len(semver_tags),
            "published_release_count": len(published_release_tags),
            "open_pull_count": len(open_pulls),
            "open_issue_count": len(open_issues),
            "recent_default_branch_failures": recent_failures,
            "latest_default_branch_conclusion": (
                str(latest_run.get("conclusion")) if latest_run is not None else None
            ),
        },
        "findings": findings,
        "blocking_count": blocking_count,
        "info_count": info_count,
        "remediations": remediations,
    }


def format_text_report(report: dict[str, Any]) -> str:
    """Format a concise human-readable read-only audit report."""
    s = report["summary"]
    lines = [
        f"GitHub Ops Audit (read-only): {report['repo']}",
        f"  default_branch: {report['default_branch']} (protection: {s['default_branch_protection_source']})",
        f"  delete_branch_on_merge: {s['delete_branch_on_merge']} | has_wiki: {s['has_wiki']}",
        f"  branches: {s['branch_count']} | tags: {s['tag_count']} | published_releases: {s['published_release_count']}",
        f"  open_prs: {s['open_pull_count']} | open_issues: {s['open_issue_count']}",
        f"  latest_{report['default_branch']}_ci: {s['latest_default_branch_conclusion']} "
        f"(failures in last 5: {s['recent_default_branch_failures']})",
        "",
    ]
    findings = report["findings"]
    if not findings:
        lines.append("Findings: NONE (all governance checks passed)")
    else:
        lines.append(f"Findings ({len(findings)} total: {report['blocking_count']} warning/error, {report['info_count']} info):")
        for f in findings:
            lines.append(f"  [{f['severity'].upper()}] {f['id']}: {f['message']}")
    rems = report["remediations"]
    if rems:
        lines.append("")
        lines.append("OPT-IN REMEDIATION (not executed):")
        for cmd in rems:
            lines.append(f"  {cmd}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if callable(rec):
            try:
                rec(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--repo", help="GitHub repository slug (owner/name) for read-only live audit")
    parser.add_argument(
        "--offline-fixture",
        type=Path,
        help="Path to offline JSON fixture instead of calling live gh api",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON report to stdout")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 when warning/error findings exist (info advisories do not fail)",
    )
    parser.add_argument(
        "--max-branches",
        type=int,
        default=DEFAULT_MAX_BRANCHES,
        help=f"Maximum allowed active branch count (default: {DEFAULT_MAX_BRANCHES})",
    )
    args = parser.parse_args(argv)

    try:
        if args.max_branches < 1:
            raise AuditInputError("--max-branches must be >= 1")
        if args.offline_fixture is not None:
            snapshot = load_offline_fixture(args.offline_fixture)
            repo_override = validate_repo_slug(args.repo) if args.repo else None
        elif args.repo:
            repo_override = validate_repo_slug(args.repo)
            snapshot = fetch_live_snapshot(repo_override)
        else:
            raise AuditInputError("provide either --repo owner/name or --offline-fixture PATH")
        report = audit_snapshot(snapshot, repo_override=repo_override, max_branches=args.max_branches)
    except AuditInputError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_text_report(report))

    if args.strict and report["blocking_count"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

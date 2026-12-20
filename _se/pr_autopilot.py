"""Wave 28.12 — PR autopilot (``/swarm watch-pr <pr_num>`` backend logic).

Watches a pull request, turns failing CI checks, merge conflicts and unresolved review
comments into actionable workstream tasks, and never auto-merges without an explicit,
approved opt-in.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

_PR_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[^/\s]+)/(?P<repo>[^/\s]+)/pull/(?P<num>\d+)(?:[/?#].*)?$",
    re.IGNORECASE,
)
_PR_SHORT_RE = re.compile(r"^(?:(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+))?#(?P<num>\d+)$")
_PR_SLASH_RE = re.compile(
    r"^(?:(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+))?/?pulls?/(?P<num>\d+)$",
    re.IGNORECASE,
)
_FAILED_CONCLUSIONS = {"failure", "timed_out", "cancelled", "action_required", "startup_failure", "stale"}
_ACTIONABLE_CONCLUSIONS = _FAILED_CONCLUSIONS | {"success", "neutral", "skipped"}


def parse_pr_ref(value: Any) -> dict[str, Any] | None:
    """Parse ``123``, ``#123``, ``owner/repo#123`` or a GitHub pull URL."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return {"number": value, "owner": "", "repo": "", "raw": str(value)} if value > 0 else None
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        num = int(text)
        return {"number": num, "owner": "", "repo": "", "raw": text} if num > 0 else None
    m = _PR_URL_RE.match(text)
    if m:
        num = int(m.group("num"))
        if num <= 0:
            return None
        return {"number": num, "owner": m.group("owner"), "repo": m.group("repo"), "raw": text}
    m = _PR_SHORT_RE.match(text)
    if m:
        num = int(m.group("num"))
        if num <= 0:
            return None
        return {
            "number": num,
            "owner": m.group("owner") or "",
            "repo": m.group("repo") or "",
            "raw": text,
        }
    m = _PR_SLASH_RE.match(text)
    if m:
        num = int(m.group("num"))
        if num <= 0:
            return None
        return {
            "number": num,
            "owner": m.group("owner") or "",
            "repo": m.group("repo") or "",
            "raw": text,
        }
    return None


def _normalize_check(check: Any) -> dict[str, Any]:
    if not isinstance(check, dict):
        return {"name": str(check), "status": "completed", "conclusion": "failure"}
    name = str(check.get("name") or check.get("context") or check.get("check_name") or "check")
    status = str(check.get("status") or check.get("state") or "completed").lower()
    conclusion = check.get("conclusion")
    if conclusion is None and check.get("state"):
        state = str(check.get("state")).lower()
        conclusion = {"success": "success", "failure": "failure", "error": "failure", "pending": None}.get(state, state)
    conclusion_s = str(conclusion or "").lower()
    return {"name": name, "status": status, "conclusion": conclusion_s, "url": str(check.get("details_url") or check.get("url") or "")}


def _normalize_comment(comment: Any, idx: int) -> dict[str, Any]:
    if not isinstance(comment, dict):
        return {"id": str(idx), "body": str(comment), "path": "", "line": None, "resolved": False, "kind": "review_comment"}
    resolved = comment.get("resolved")
    if resolved is None:
        resolved = comment.get("is_resolved")
    if resolved is None:
        resolved = comment.get("isResolved")
    return {
        "id": str(comment.get("id") or idx),
        "body": str(comment.get("body") or "").strip(),
        "path": str(comment.get("path") or ""),
        "line": comment.get("line") or comment.get("original_line"),
        "resolved": bool(resolved) if resolved is not None else False,
        "kind": str(comment.get("kind") or "review_comment"),
        "state": str(comment.get("state") or "").upper(),
        "user": str((comment.get("user") or {}).get("login") if isinstance(comment.get("user"), dict) else comment.get("user") or ""),
    }


def summarize_pr_state(pull: dict[str, Any] | None, checks: Any = None, comments: Any = None) -> dict[str, Any]:
    """Normalize GitHub pull/check/review payloads into one actionable summary."""
    pull = dict(pull or {})
    raw_checks = checks
    if raw_checks is None:
        raw_checks = pull.get("checks") or []
    if isinstance(raw_checks, dict):
        # combined status / check-runs envelope
        if isinstance(raw_checks.get("check_runs"), list):
            raw_checks = raw_checks["check_runs"]
        elif isinstance(raw_checks.get("statuses"), list):
            raw_checks = raw_checks["statuses"]
        elif "state" in raw_checks:
            raw_checks = [{"name": "combined-status", "status": "completed", "conclusion": raw_checks.get("state")}]
        else:
            raw_checks = []
    check_rows = [_normalize_check(c) for c in (raw_checks or [])]
    failing = [c["name"] for c in check_rows if (c["conclusion"] in _FAILED_CONCLUSIONS) or (c["status"] in ("completed", "finished") and c["conclusion"] not in ("success", "neutral", "skipped") and c["status"] != "pending")]
    pending = [c["name"] for c in check_rows if c["status"] in ("pending", "queued", "in_progress", "waiting") or not c["conclusion"]]
    failing = sorted(set(failing) - set(pending)) if pending else sorted(set(failing))
    green = bool(check_rows) and not failing and not pending

    raw_comments = comments
    if raw_comments is None:
        raw_comments = pull.get("comments") or []
    comment_rows = [_normalize_comment(c, i) for i, c in enumerate(raw_comments or [])]
    unresolved = [c for c in comment_rows if not c["resolved"] and c["state"] not in ("APPROVED",)]
    changes_requested = any(c.get("state") == "CHANGES_REQUESTED" for c in comment_rows) or any(
        str((r or {}).get("state") or "").upper() == "CHANGES_REQUESTED" for r in (pull.get("reviews") or []) if isinstance(r, dict)
    )

    mergeable = pull.get("mergeable")
    mergeable_state = str(pull.get("mergeable_state") or "").lower()
    conflict = (mergeable is False) or (mergeable_state in ("dirty", "conflict", "conflicting"))
    behind = mergeable_state == "behind"
    head_raw = pull.get("head")
    base_raw = pull.get("base")
    head: dict[str, Any] = head_raw if isinstance(head_raw, dict) else {}
    base: dict[str, Any] = base_raw if isinstance(base_raw, dict) else {}

    needs_action: list[str] = []
    if failing:
        needs_action.append("fix_ci")
    if conflict:
        needs_action.append("resolve_conflicts")
    if unresolved or changes_requested:
        needs_action.append("address_review")
    if behind and not conflict:
        needs_action.append("update_branch")

    checks_green = green and not pending
    ready = bool(mergeable is not False and not conflict and checks_green and not unresolved and not changes_requested and str(pull.get("state") or "open").lower() == "open")
    return {
        "number": int(pull.get("number") or 0),
        "title": str(pull.get("title") or ""),
        "url": str(pull.get("html_url") or pull.get("url") or ""),
        "state": str(pull.get("state") or "open").lower(),
        "author": str((pull.get("user") or {}).get("login") if isinstance(pull.get("user"), dict) else pull.get("user") or ""),
        "head_ref": str(head.get("ref") or pull.get("head_ref") or ""),
        "head_sha": str(head.get("sha") or pull.get("head_sha") or ""),
        "base_ref": str(base.get("ref") or pull.get("base_ref") or ""),
        "base_sha": str(base.get("sha") or pull.get("base_sha") or ""),
        "mergeable": mergeable,
        "mergeable_state": mergeable_state,
        "conflict": conflict,
        "behind": behind,
        "checks": {
            "total": len(check_rows),
            "failing": failing,
            "pending": pending,
            "green": checks_green,
            "rows": check_rows,
        },
        "review": {
            "unresolved": unresolved,
            "unresolved_count": len(unresolved),
            "changes_requested": changes_requested,
        },
        "needs_action": needs_action,
        "ready_to_merge": ready,
    }


def plan_pr_actions(
    state: dict[str, Any],
    *,
    auto_merge: bool = False,
    approved: bool = False,
    merge_method: str = "squash",
) -> dict[str, Any]:
    """Turn a PR state into concrete fix actions; merge only with approved opt-in."""
    actions: list[dict[str, Any]] = []
    number = state.get("number") or 0
    if "fix_ci" in (state.get("needs_action") or []):
        failing = list((state.get("checks") or {}).get("failing") or [])
        actions.append(
            {
                "kind": "fix_ci",
                "role": "coder",
                "title": f"Fix failing CI on PR #{number}",
                "objective": (
                    f"Reproduce and fix the failing CI checks on PR #{number} ({state.get('title', '')}): "
                    + ", ".join(failing or ["unknown check"])
                    + ". Re-run the failing checks and quote the passing output."
                ),
                "checks": failing,
            }
        )
    if "resolve_conflicts" in (state.get("needs_action") or []):
        actions.append(
            {
                "kind": "resolve_conflicts",
                "role": "coder",
                "title": f"Resolve merge conflicts on PR #{number}",
                "objective": (
                    f"Rebase/merge {state.get('base_ref') or 'the base branch'} into {state.get('head_ref') or 'the PR branch'} "
                    f"for PR #{number}, resolve every conflict preserving both intents, and push the resolution."
                ),
                "base_ref": state.get("base_ref", ""),
                "head_ref": state.get("head_ref", ""),
            }
        )
    if "address_review" in (state.get("needs_action") or []):
        review = state.get("review") or {}
        unresolved = review.get("unresolved") or []
        paths = sorted({str(c.get("path") or "") for c in unresolved if c.get("path")})
        comment_ids = [str(c.get("id")) for c in unresolved]
        actions.append(
            {
                "kind": "address_review",
                "role": "coder",
                "title": f"Address review feedback on PR #{number}",
                "objective": (
                    f"Address every unresolved review comment on PR #{number}"
                    + (f" ({len(unresolved)} comments" + (f" on {', '.join(paths)}" if paths else "") + ")")
                    + ", reply with what changed and keep tests green."
                ),
                "comments": comment_ids,
                "paths": paths,
            }
        )
    if "update_branch" in (state.get("needs_action") or []):
        actions.append(
            {
                "kind": "update_branch",
                "role": "coder",
                "title": f"Update PR #{number} branch",
                "objective": f"Update PR #{number} with the latest {state.get('base_ref') or 'base'} branch and re-run CI.",
            }
        )

    merge: dict[str, Any] = {"allowed": False, "approved": bool(approved), "auto_merge": bool(auto_merge), "reason": ""}
    if not auto_merge:
        merge["reason"] = "auto-merge is off by default; a human must opt in"
    elif not approved:
        merge["reason"] = "auto-merge requires explicit human approval"
    elif state.get("conflict"):
        merge["reason"] = "merge blocked: conflicts present"
    elif state.get("checks", {}).get("failing"):
        merge["reason"] = "merge blocked: checks failing"
    elif state.get("checks", {}).get("pending"):
        merge["reason"] = "merge blocked: checks pending"
    elif (state.get("review") or {}).get("unresolved"):
        merge["reason"] = "merge blocked: unresolved review comments"
    elif (state.get("review") or {}).get("changes_requested"):
        merge["reason"] = "merge blocked: changes requested"
    elif not state.get("checks", {}).get("green"):
        merge["reason"] = "merge blocked: no green checks reported"
    elif str(state.get("state") or "open").lower() != "open":
        merge["reason"] = f"merge blocked: PR state is {state.get('state')}"
    else:
        merge["allowed"] = True
        merge["reason"] = "all checks green, no conflicts, review resolved, explicit approval given"
        actions.append(
            {
                "kind": "merge",
                "role": "coordinator",
                "title": f"Merge approved PR #{number}",
                "objective": f"Merge PR #{number} using {merge_method} now that CI is green and approval is recorded.",
                "merge_method": merge_method,
                "head_sha": state.get("head_sha", ""),
            }
        )
    return {
        "ok": True,
        "pr_number": number,
        "actions": actions,
        "needs_action": list(state.get("needs_action") or []),
        "merge": merge,
        "auto_merge_requested": bool(auto_merge),
        "approved": bool(approved),
        "human_action_required": not merge["allowed"],
    }


def plan_pr_workstreams(state: dict[str, Any], plan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Map planned actions to swarm-ready task specs (disjoint paths where known)."""
    plan = plan if plan is not None else plan_pr_actions(state)
    tasks: list[dict[str, Any]] = []
    for idx, action in enumerate(plan.get("actions") or [], start=1):
        spec: dict[str, Any] = {
            "id": f"pr-{state.get('number', 0)}-{action['kind']}-{idx}",
            "kind": action["kind"],
            "role": action.get("role", "coder"),
            "title": action.get("title", ""),
            "objective": action.get("objective", ""),
            "pr_number": state.get("number", 0),
        }
        if action.get("paths"):
            spec["paths"] = list(action["paths"])
        tasks.append(spec)
    return tasks


def format_pr_report(state: dict[str, Any], plan: dict[str, Any]) -> str:
    lines = [
        f"PR #{state.get('number', 0)}: {state.get('title') or '(untitled)'}",
        f"  state={state.get('state')} mergeable={state.get('mergeable')} state={state.get('mergeable_state') or '-'}",
        f"  checks: {state.get('checks', {}).get('total', 0)} total, "
        f"failing=[{', '.join(state.get('checks', {}).get('failing') or []) or 'none'}], "
        f"pending=[{', '.join(state.get('checks', {}).get('pending') or []) or 'none'}]",
        f"  review: unresolved={state.get('review', {}).get('unresolved_count', 0)} changes_requested={state.get('review', {}).get('changes_requested')}",
        f"  needs_action: {', '.join(state.get('needs_action') or []) or 'none'}",
    ]
    for action in plan.get("actions") or []:
        lines.append(f"  - {action.get('kind')}: {action.get('title')}")
    merge = plan.get("merge") or {}
    lines.append(f"  merge: {'ALLOWED' if merge.get('allowed') else 'blocked'} — {merge.get('reason', '')}")
    return "\n".join(lines)


def _fetch_bundle(fetcher: Any, owner: str, repo: str, number: int) -> dict[str, Any]:
    if callable(fetcher):
        res = fetcher(owner, repo, number)
        return res if isinstance(res, dict) else {"pull": res}
    fn = getattr(fetcher, "fetch_pr", None)
    if callable(fn):
        try:
            res = fn(owner=owner, repo=repo, number=number)
        except TypeError:
            res = fn(owner, repo, number)
        return res if isinstance(res, dict) else {}
    raise TypeError("fetcher must be callable or expose fetch_pr(owner=, repo=, number=)")


def watch_pr(
    fetcher: Any,
    pr_ref: Any,
    *,
    repo: str = "",
    auto_merge: bool = False,
    approved: bool = False,
    merge_method: str = "squash",
) -> dict[str, Any]:
    """Fetch a PR bundle, summarize it, and plan fix workstreams (never unapproved merge)."""
    parsed = parse_pr_ref(pr_ref)
    if not parsed:
        return {"ok": False, "error": f"invalid PR reference: {pr_ref!r}", "error_code": "invalid_pr_ref"}
    owner, repo_name = parsed["owner"], parsed["repo"]
    if (not owner or not repo_name) and repo and "/" in str(repo):
        owner, repo_name = str(repo).split("/", 1)
    try:
        bundle = _fetch_bundle(fetcher, owner, repo_name, parsed["number"])
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"fetch failed: {type(exc).__name__}: {exc}", "error_code": "fetch_failed", "pr": {"number": parsed["number"], "owner": owner, "repo": repo_name}}
    pull = bundle.get("pull") or bundle.get("pr") or {}
    checks = bundle.get("checks")
    comments = bundle.get("comments")
    if comments is None:
        comments = list(bundle.get("review_comments") or []) + list(bundle.get("reviews") or [])
    state = summarize_pr_state(pull, checks, comments)
    plan = plan_pr_actions(state, auto_merge=auto_merge, approved=approved, merge_method=merge_method)
    workstreams = plan_pr_workstreams(state, plan)
    return {
        "ok": True,
        "pr": {"number": parsed["number"], "owner": owner, "repo": repo_name, "url": state.get("url", "")},
        "state": state,
        "plan": plan,
        "actions": plan["actions"],
        "workstreams": workstreams,
        "auto_merge_allowed": bool((plan.get("merge") or {}).get("allowed")),
        "report": format_pr_report(state, plan),
    }


class GitHubWatchClient:
    """Thin REST wrapper with an injectable ``api_call(method, path) -> parsed JSON``."""

    def __init__(self, api_call: Callable[[str, str], Any]) -> None:
        self._api = api_call

    def _get(self, path: str, default: Any = None) -> Any:
        try:
            res = self._api("GET", path)
        except Exception:  # noqa: BLE001
            return default
        return default if res is None else res

    def fetch_pr(self, *, owner: str, repo: str, number: int) -> dict[str, Any]:
        if not owner or not repo:
            raise ValueError("owner and repo are required")
        base = f"repos/{owner}/{repo}"
        pull = self._get(f"{base}/pulls/{int(number)}", {}) or {}
        head_sha = ""
        if isinstance(pull, dict):
            head = pull.get("head")
            if isinstance(head, dict):
                head_sha = str(head.get("sha") or "")
        checks: list[dict[str, Any]] = []
        if head_sha:
            envelope = self._get(f"{base}/commits/{head_sha}/check-runs", {}) or {}
            if isinstance(envelope, dict) and isinstance(envelope.get("check_runs"), list):
                checks = envelope["check_runs"]
            elif isinstance(envelope, list):
                checks = envelope
        raw_comments = self._get(f"{base}/pulls/{int(number)}/comments", []) or []
        comments: list[dict[str, Any]] = []
        if isinstance(raw_comments, list):
            for c in raw_comments:
                if not isinstance(c, dict):
                    continue
                row = dict(c)
                row.setdefault("kind", "review_comment")
                row.setdefault("resolved", bool(c.get("resolved") or c.get("is_resolved") or c.get("in_reply_to_id")))
                comments.append(row)
        raw_reviews = self._get(f"{base}/pulls/{int(number)}/reviews", []) or []
        if isinstance(raw_reviews, list):
            for r in raw_reviews:
                if not isinstance(r, dict):
                    continue
                state = str(r.get("state") or "").upper()
                if state == "CHANGES_REQUESTED":
                    comments.append(
                        {
                            "id": f"review-{r.get('id', len(comments))}",
                            "body": str(r.get("body") or "").strip(),
                            "path": "",
                            "line": None,
                            "resolved": False,
                            "kind": "review",
                            "state": "CHANGES_REQUESTED",
                            "user": str((r.get("user") or {}).get("login") if isinstance(r.get("user"), dict) else ""),
                        }
                    )
        return {"pull": pull, "checks": checks, "comments": comments}


def watch_pr_with_client(
    api_call: Callable[[str, str], Any],
    pr_ref: Any,
    *,
    repo: str = "",
    auto_merge: bool = False,
    approved: bool = False,
    merge_method: str = "squash",
) -> dict[str, Any]:
    return watch_pr(
        GitHubWatchClient(api_call),
        pr_ref,
        repo=repo,
        auto_merge=auto_merge,
        approved=approved,
        merge_method=merge_method,
    )


def dumps_report(result: dict[str, Any]) -> str:
    return json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False)

#!/usr/bin/env python3
"""Fail-closed pre-push gate validating local CI receipts, tags, and noreply identity.

Pure-stdlib Python 3.11+ script supporting both standalone CLI usage and git
``pre-push`` hook stdin protocol.

Standalone mode::

    python scripts/pre_push_gate.py --ref HEAD --remote origin

Git ``pre-push`` hook stdin mode::

    python scripts/pre_push_gate.py origin https://example.invalid/repo.git
    # stdin lines: <local_ref> <local_sha> <remote_ref> <remote_sha>

Optional chaining snippet for an external ``pre-push`` hook::

    python scripts/pre_push_gate.py --print-hook-snippet

This script never modifies any global git hook configuration.
Exit codes: 0 allow push, 1 block push, 2 usage/environment error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

ZERO_SHA = "0" * 40
_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_NOREPLY_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@users\.noreply\.github\.com$", re.IGNORECASE)
_FUTURE_SKEW_SECONDS = 300.0

_HOOK_SNIPPET = """\
# Optional chaining snippet for an external pre-push hook (POSIX sh).
# Save incoming ref updates so multiple hooks can inspect stdin.
_hsw_stdin="$(cat)"
_hsw_root="$(git rev-parse --show-toplevel 2>/dev/null || true)"
if [ -n "$_hsw_root" ] && [ -f "$_hsw_root/scripts/pre_push_gate.py" ]; then
  printf '%s\\n' "$_hsw_stdin" | python3 "$_hsw_root/scripts/pre_push_gate.py" "$@" || exit $?
fi
"""


def _win32_subprocess_kwargs() -> dict[str, int]:
    if os.name == "nt":
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if cf:
            return {"creationflags": cf}
    return {}


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=60,
        **_win32_subprocess_kwargs(),
    )


def _resolve_repo_root(explicit_root: str | None) -> Path | None:
    candidate = Path(explicit_root).resolve() if explicit_root else Path.cwd().resolve()
    proc = _git(candidate, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return None
    top = proc.stdout.strip()
    return Path(top).resolve() if top else None


def _resolve_git_common_dir(repo_root: Path) -> Path | None:
    proc = _git(repo_root, "rev-parse", "--git-common-dir")
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = (repo_root / p).resolve()
    return p


def _peel_commit(repo_root: Path, rev: str) -> str | None:
    proc = _git(repo_root, "rev-parse", "--verify", f"{rev}^{{commit}}")
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip().lower()
    return sha if _HEX_SHA_RE.match(sha) else None


def _tree_sha(repo_root: Path, commit_sha: str) -> str | None:
    proc = _git(repo_root, "rev-parse", "--verify", f"{commit_sha}^{{tree}}")
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip().lower()
    return sha if _HEX_SHA_RE.match(sha) else None


def _parse_utc_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def validate_receipt(
    repo_root: Path,
    common_dir: Path,
    target_commit: str,
    *,
    max_age_hours: float,
    now_utc: datetime | None = None,
) -> list[str]:
    """Validate Contract 3 receipt for ``target_commit``. Returns list of error strings."""
    receipt_path = common_dir / "local-ci-receipts" / f"{target_commit}.json"
    if not receipt_path.is_file():
        return [
            f"missing local CI receipt: {receipt_path} "
            "(run 'python scripts/local_ci.py --matrix full' first)"
        ]

    try:
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"unreadable/invalid JSON receipt {receipt_path}: {exc}"]

    if not isinstance(data, dict):
        return [f"receipt {receipt_path} must be a JSON object"]

    errors: list[str] = []

    version = data.get("version")
    if type(version) is not int or version != 1:
        errors.append(f"receipt version must be integer 1 (got {version!r})")

    head_sha = data.get("head_sha")
    if head_sha != target_commit:
        errors.append(f"receipt head_sha mismatch (expected {target_commit}, got {head_sha!r})")

    expected_tree = _tree_sha(repo_root, target_commit)
    if expected_tree is None:
        errors.append(f"failed to resolve tree SHA for commit {target_commit}")
    elif data.get("tree_sha") != expected_tree:
        errors.append(
            f"receipt tree_sha mismatch (expected {expected_tree}, got {data.get('tree_sha')!r})"
        )

    for bool_field in ("tree_clean", "push_eligible", "windows_passed", "docker_linux_passed"):
        if data.get(bool_field) is not True:
            errors.append(f"receipt field '{bool_field}' must be true (got {data.get(bool_field)!r})")

    docker_backend = data.get("docker_backend")
    if docker_backend not in ("ssh", "local"):
        errors.append(
            f"receipt 'docker_backend' must be 'ssh' or 'local' (got {docker_backend!r})"
        )

    linux_vers = data.get("linux_python_versions")
    if not isinstance(linux_vers, list) or "3.11" not in linux_vers:
        errors.append(
            f"receipt 'linux_python_versions' must include '3.11' (got {linux_vers!r})"
        )

    gates = data.get("gates")
    if not isinstance(gates, dict):
        errors.append(f"receipt 'gates' must be an object (got {gates!r})")
    else:
        for gate_key in ("windows_311", "linux_311"):
            if gates.get(gate_key) != "pass":
                errors.append(
                    f"receipt gate '{gate_key}' must be 'pass' (got {gates.get(gate_key)!r})"
                )
        for gate_key, gate_status in sorted(gates.items()):
            if gate_status not in ("pass", "skip"):
                errors.append(
                    f"receipt gate '{gate_key}' must be 'pass' or 'skip' (got {gate_status!r})"
                )

    created_dt = _parse_utc_timestamp(data.get("created_utc"))
    if created_dt is None:
        errors.append(f"receipt 'created_utc' missing or invalid ISO-8601 UTC timestamp")
    else:
        now = now_utc or datetime.now(timezone.utc)
        age_seconds = (now - created_dt).total_seconds()
        if age_seconds < -_FUTURE_SKEW_SECONDS:
            errors.append("receipt 'created_utc' is too far in the future")
        elif age_seconds > max_age_hours * 3600.0:
            errors.append(
                f"receipt expired (age {age_seconds / 3600.0:.2f}h > max {max_age_hours:.2f}h); "
                "re-run 'python scripts/local_ci.py --matrix full'"
            )

    return errors


def _commit_exists(repo_root: Path, sha: str) -> bool:
    if not _HEX_SHA_RE.match(sha):
        return False
    return _git(repo_root, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def validate_tag_on_remote_main(
    repo_root: Path,
    local_ref: str,
    remote_ref: str,
    target_commit: str,
    remote: str,
) -> list[str]:
    """Enforce Tag-After-Green-CI for ``refs/tags/v*`` pushes."""
    is_version_tag = local_ref.startswith("refs/tags/v") or remote_ref.startswith("refs/tags/v")
    if not is_version_tag:
        return []

    remote_main = f"refs/remotes/{remote}/main"
    if _git(repo_root, "rev-parse", "--verify", remote_main).returncode != 0:
        return [
            f"cannot verify tag target is on {remote}/main (ref {remote_main} missing); "
            f"push main, wait for green CI, run 'git fetch {remote} main', then push the tag"
        ]

    anc = _git(repo_root, "merge-base", "--is-ancestor", target_commit, remote_main)
    if anc.returncode != 0:
        tag_name = remote_ref if remote_ref.startswith("refs/tags/v") else local_ref
        return [
            f"tag {tag_name} targets {target_commit[:12]}, which is NOT an ancestor of {remote}/main. "
            f"Remediation: push main to {remote}, wait for green CI on all matrix jobs, "
            f"run 'git fetch {remote} main', and only then push {tag_name}."
        ]
    return []


def validate_noreply_identities(
    repo_root: Path,
    target_commit: str,
    remote_sha: str | None,
    remote: str,
) -> list[str]:
    """Reject non-noreply personal author/committer emails in outgoing commits."""
    rev_range: list[str]
    if remote_sha and remote_sha != ZERO_SHA and _commit_exists(repo_root, remote_sha):
        rev_range = [f"{remote_sha}..{target_commit}"]
    else:
        remote_main = f"refs/remotes/{remote}/main"
        if _git(repo_root, "rev-parse", "--verify", remote_main).returncode == 0:
            rev_range = [f"{remote_main}..{target_commit}"]
        else:
            rev_range = [target_commit]

    proc = _git(repo_root, "log", "--format=%H%x00%ae%x00%ce", *rev_range)
    if proc.returncode != 0:
        return [f"git log identity check failed: {proc.stderr.strip()}"]

    errors: list[str] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\x00")
        if len(parts) != 3:
            continue
        sha, author_email, committer_email = parts
        if not _NOREPLY_EMAIL_RE.match(author_email.strip()):
            errors.append(
                f"commit {sha[:12]} has non-noreply author email (must end with @users.noreply.github.com)"
            )
        if not _NOREPLY_EMAIL_RE.match(committer_email.strip()):
            errors.append(
                f"commit {sha[:12]} has non-noreply committer email (must end with @users.noreply.github.com)"
            )
    return errors


def check_ref_update(
    repo_root: Path,
    common_dir: Path,
    *,
    local_ref: str,
    local_sha: str,
    remote_ref: str,
    remote_sha: str | None,
    remote: str,
    max_age_hours: float,
) -> list[str]:
    """Validate one ref push update. Returns list of failure messages."""
    if local_sha == ZERO_SHA:
        return []  # Ref deletion allowed cleanly.

    target_commit = _peel_commit(repo_root, local_sha)
    if target_commit is None:
        return [f"cannot peel local ref '{local_ref}' ({local_sha}) to a commit object"]

    errors: list[str] = []
    errors.extend(
        validate_tag_on_remote_main(repo_root, local_ref, remote_ref, target_commit, remote)
    )
    errors.extend(
        validate_receipt(
            repo_root,
            common_dir,
            target_commit,
            max_age_hours=max_age_hours,
        )
    )
    errors.extend(validate_noreply_identities(repo_root, target_commit, remote_sha, remote))
    return errors


def _parse_stdin_updates(stdin_text: str) -> list[tuple[str, str, str, str]] | None:
    updates: list[tuple[str, str, str, str]] = []
    for raw_line in stdin_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 4:
            return None
        updates.append((parts[0], parts[1].lower(), parts[2], parts[3].lower()))
    return updates


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate local CI receipt, tag ancestry, and noreply identities before push."
    )
    parser.add_argument("--ref", help="Standalone mode: local ref or commit to validate (e.g. HEAD).")
    parser.add_argument("--remote", default=None, help="Remote name (default: origin).")
    parser.add_argument("--repo-root", default=None, help="Repository root directory (default: cwd).")
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=24.0,
        help="Maximum allowed receipt age in hours (default: 24).",
    )
    parser.add_argument(
        "--print-hook-snippet",
        action="store_true",
        help="Print optional chaining snippet for external pre-push hooks and exit 0.",
    )
    parser.add_argument(
        "hook_args",
        nargs="*",
        help="Optional positional args passed by git pre-push (<remote_name> <remote_url>).",
    )
    args = parser.parse_args(argv)

    if args.print_hook_snippet:
        sys.stdout.write(_HOOK_SNIPPET)
        return 0

    if args.max_age_hours <= 0:
        print("pre_push_gate: ERROR: --max-age-hours must be > 0", file=sys.stderr)
        return 2

    remote = args.remote or (args.hook_args[0] if args.hook_args else "origin")

    repo_root = _resolve_repo_root(args.repo_root)
    if repo_root is None:
        print("pre_push_gate: ERROR: not inside a git repository", file=sys.stderr)
        return 2

    common_dir = _resolve_git_common_dir(repo_root)
    if common_dir is None:
        print("pre_push_gate: ERROR: failed to resolve --git-common-dir", file=sys.stderr)
        return 2

    updates: list[tuple[str, str, str, str | None]] = []
    if args.ref:
        sym = _git(repo_root, "rev-parse", "--symbolic-full-name", args.ref)
        sym_ref = sym.stdout.strip() if sym.returncode == 0 and sym.stdout.strip() else args.ref
        rev = _git(repo_root, "rev-parse", "--verify", args.ref)
        if rev.returncode != 0:
            print(f"pre_push_gate: ERROR: cannot resolve ref '{args.ref}'", file=sys.stderr)
            return 1
        local_sha = rev.stdout.strip().lower()
        updates.append((sym_ref, local_sha, sym_ref, None))
    else:
        stdin_text = sys.stdin.read()
        parsed = _parse_stdin_updates(stdin_text)
        if parsed is None:
            print(
                "pre_push_gate: ERROR: malformed stdin line "
                "(expected '<local_ref> <local_sha> <remote_ref> <remote_sha>')",
                file=sys.stderr,
            )
            return 1
        updates.extend((lr, ls, rr, rs) for lr, ls, rr, rs in parsed)

    if not updates:
        print("pre_push_gate: OK (no ref updates)")
        return 0

    all_errors: list[str] = []
    for local_ref, local_sha, remote_ref, remote_sha in updates:
        errs = check_ref_update(
            repo_root,
            common_dir,
            local_ref=local_ref,
            local_sha=local_sha,
            remote_ref=remote_ref,
            remote_sha=remote_sha,
            remote=remote,
            max_age_hours=args.max_age_hours,
        )
        all_errors.extend(f"[{remote_ref}] {e}" for e in errs)

    if all_errors:
        print(f"pre_push_gate: BLOCKED ({len(all_errors)} issue(s)):", file=sys.stderr)
        for err in all_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"pre_push_gate: OK ({len(updates)} ref update(s) verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

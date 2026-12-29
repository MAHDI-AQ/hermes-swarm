"""Zero-subprocess toolchain preflight, Turn-0 rubrics, submission gate, and blinded verifier context."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

VALID_POSTURES: frozenset[str] = frozenset({"light", "standard", "strict", "adversarial"})
DEFAULT_POSTURE = "standard"

_TEST_DIR_NAMES: frozenset[str] = frozenset(
    {"test", "tests", "__tests__", "spec", "specs", "__spec__", "__specs__"}
)
_TEST_CONFIG_FILENAMES: frozenset[str] = frozenset(
    {"conftest.py", "pytest.ini", ".pytest.ini"}
)
_TEST_CONFIG_PREFIXES: tuple[str, ...] = ("jest.config.", "vitest.config.")
_ADVERSARIAL_RUNNER_MANIFESTS: frozenset[str] = frozenset(
    {
        "package.json",
        "pyproject.toml",
        "setup.cfg",
        "tox.ini",
        "noxfile.py",
        ".mocharc",
        "tsconfig.test.json",
        "makefile",
    }
)
_ADVERSARIAL_RUNNER_PREFIXES: tuple[str, ...] = (
    ".mocharc.",
    "karma.conf.",
    "playwright.config.",
    "cypress.config.",
    "vitest.workspace.",
    "jest.setup.",
    "vitest.setup.",
)


def normalize_posture(raw: str | None) -> str:
    value = str(raw or DEFAULT_POSTURE).strip().lower()
    if value not in VALID_POSTURES:
        raise ValueError(
            f"Unsupported verification posture {raw!r}; expected one of {sorted(VALID_POSTURES)}"
        )
    return value


def preflight_toolchain(project_root: Path) -> list[str]:
    """Run a fast (<200ms) zero-subprocess marker scan detecting project verification commands."""
    if not project_root.is_dir():
        return []
    checks: list[str] = []

    has_pytest_marker = (
        (project_root / "pytest.ini").is_file()
        or (project_root / "conftest.py").is_file()
        or (project_root / "tests").is_dir()
    )
    if not has_pytest_marker and (project_root / "pyproject.toml").is_file():
        try:
            text = (project_root / "pyproject.toml").read_text(encoding="utf-8", errors="ignore")
            has_pytest_marker = "pytest" in text
        except OSError:
            pass
    if has_pytest_marker and shutil.which("pytest"):
        checks.append("pytest -q")

    if (project_root / "package.json").is_file():
        try:
            pkg_text = (project_root / "package.json").read_text(encoding="utf-8", errors="ignore")
            if '"test"' in pkg_text and shutil.which("npm"):
                checks.append("npm test")
        except OSError:
            pass

    if (project_root / "Cargo.toml").is_file() and shutil.which("cargo"):
        checks.append("cargo test")

    if (project_root / "go.mod").is_file() and shutil.which("go"):
        checks.append("go test ./...")

    if (project_root / "project.godot").is_file() and shutil.which("godot"):
        checks.append("godot --headless --quit")

    if not checks and (project_root / "Makefile").is_file() and shutil.which("make"):
        checks.append("make test")

    return checks


def freeze_packet_rubric(
    pkt: Mapping[str, Any],
    detected_checks: Sequence[str] = (),
) -> dict[str, Any]:
    """Freeze Turn-0 acceptance criteria (C1..Ck) and verify_cmd for a packet."""
    raw_criteria = pkt.get("acceptance_criteria") or []
    criteria: list[dict[str, str]] = []
    if isinstance(raw_criteria, Sequence) and not isinstance(raw_criteria, (str, bytes)):
        for idx, item in enumerate(raw_criteria, start=1):
            text = " ".join(str(item or "").split())
            if text:
                criteria.append({"id": f"C{idx}", "text": text})
    if not criteria:
        goal_text = " ".join(str(pkt.get("goal") or "").split())[:220]
        if goal_text:
            criteria.append({"id": "C1", "text": f"Satisfies packet goal within owned_paths: {goal_text}"})
    verify_cmd = str(pkt.get("verify_cmd") or "").strip()
    if not verify_cmd and detected_checks:
        verify_cmd = str(detected_checks[0])
    return {
        "acceptance_criteria": criteria,
        "verify_cmd": verify_cmd,
    }


def evaluate_submission_gate(
    pkt: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    actual_changed_files: Sequence[str],
    posture: str = DEFAULT_POSTURE,
    detected_checks: Sequence[str] = (),
    workspace_provisioned: bool = True,
    failed_criteria: Sequence[str] = (),
) -> dict[str, Any]:
    """Evaluate deterministic Turn-0 verification gate before accepting a worker submission."""
    mode = normalize_posture(posture)
    status = str(result.get("status") or "").strip().lower()
    packet_kind = str(pkt.get("packet_kind") or "work").strip().lower()
    owned_paths = list(pkt.get("owned_paths") or ())
    ver = result.get("verification") if isinstance(result.get("verification"), Mapping) else {}
    commands = [str(c).strip() for c in (ver.get("commands") or ()) if str(c).strip()]

    issues: list[dict[str, str]] = []
    if status == "completed" and (ver.get("passed") is False or list(failed_criteria)):
        issues.append(
            {
                "code": "verification_failed",
                "message": "Packet reported status='completed' despite verification.passed=False or failed_criteria.",
            }
        )

    if (
        workspace_provisioned
        and status == "completed"
        and owned_paths
        and packet_kind not in {"verifier", "refinery"}
        and not list(actual_changed_files)
    ):
        issues.append(
            {
                "code": "phantom_edit",
                "message": (
                    "Packet reported status='completed' with owned_paths assigned, "
                    "but zero files were modified on disk inside the workspace."
                ),
            }
        )

    if (
        status == "completed"
        and mode in {"strict", "adversarial"}
        and detected_checks
        and not commands
    ):
        issues.append(
            {
                "code": "missing_verification_evidence",
                "message": (
                    f"Verification posture '{mode}' requires verification.commands "
                    f"when toolchain checks are detected ({', '.join(detected_checks[:3])})."
                ),
            }
        )

    return {
        "passed": not bool(issues),
        "posture": mode,
        "reason": issues[0]["code"] if issues else "ok",
        "issues": issues,
        "actual_changed_count": len(list(actual_changed_files)),
    }


def build_blinded_verifier_context(
    pkt: Mapping[str, Any],
    upstream_pkts: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    diff_summary: str = "",
) -> str:
    """Build information-asymmetric verifier context with builder prose completely stripped.

    Accepts either a single upstream packet mapping or a sequence of upstream packets
    so multi-builder verifiers inspect all dependencies without seeing builder summaries.
    """
    targets = (
        [upstream_pkts]
        if isinstance(upstream_pkts, Mapping)
        else [item for item in upstream_pkts if isinstance(item, Mapping)]
    )
    target_names = ", ".join(str(item.get("worker_id") or "") for item in targets) or "upstream"
    lines = [
        f"[Blinded Verification Contract — target={target_names}]",
        "Builder narrative and self-assessment are intentionally stripped.",
        "Evaluate ONLY the frozen Turn-0 criteria below; mark each PASS or FAIL(file:line, command).",
        "Do NOT invent new criteria beyond C1..Ck.",
    ]
    for up in targets:
        rubric = up.get("rubric") if isinstance(up.get("rubric"), Mapping) else {}
        criteria = rubric.get("acceptance_criteria") or []
        verify_cmd = str(rubric.get("verify_cmd") or "").strip()
        lines.append(f"Target '{up.get('worker_id')}':")
        if criteria:
            for item in criteria:
                if isinstance(item, Mapping):
                    lines.append(f"- {item.get('id')}: {item.get('text')}")
        else:
            lines.append(f"- C1: {up.get('goal') or ''}")
        if verify_cmd:
            lines.append(f"  Suggested Verify Command: {verify_cmd}")
    if diff_summary.strip():
        lines.append("Ground-Truth Diff Summary:")
        lines.append(diff_summary.strip()[:1600])
    retry_count = int(pkt.get("retry_count") or 0)
    lines.append(f"Retry Budget: {retry_count}/1 (max 1 targeted fix cycle).")
    return "\n".join(lines)


def _normalize_rel_path(raw: str) -> str:
    """Normalize a relative path for case-insensitive, cross-OS test matching."""
    out = str(raw or "").replace("\\", "/").strip()
    while out.startswith("./"):
        out = out[2:]
    out = out.lower()
    if not out:
        return ""
    segments: list[str] = []
    for seg in out.split("/"):
        if not seg or seg == ".":
            continue
        if seg != "..":
            # Strip trailing dots and spaces to neutralize NTFS filename aliasing.
            cleaned = seg.rstrip(". ")
            if not cleaned:
                continue
            seg = cleaned
        segments.append(seg)
    return "/".join(segments)


def _is_test_file_name(name: str, *, posture: str = "strict") -> bool:
    """Return True if a single path segment names a test, spec, or test-config file."""
    if not name or name in {".", "..", "*", "**"}:
        return False
    if name in _TEST_CONFIG_FILENAMES or name.startswith(_TEST_CONFIG_PREFIXES):
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.startswith("tests_"):
        return True
    if name.endswith(("_test.py", "_test.go", "_test.rs", "_spec.py", "_spec.rb")):
        return True
    if ".test." in name or ".spec." in name:
        return True
    if posture == "adversarial":
        if name in _ADVERSARIAL_RUNNER_MANIFESTS or name.startswith(_ADVERSARIAL_RUNNER_PREFIXES):
            return True
    return False


def _is_test_file_path(rel_path: str, *, posture: str = DEFAULT_POSTURE) -> bool:
    """Return True if *rel_path* identifies an automated test, spec, or harness file."""
    norm = _normalize_rel_path(rel_path)
    if not norm:
        return False
    mode = posture if posture in VALID_POSTURES else DEFAULT_POSTURE
    parts = norm.split("/")
    if any(seg in _TEST_DIR_NAMES or seg.startswith("tests_") for seg in parts[:-1]):
        return True
    return _is_test_file_name(parts[-1], posture=mode)


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile a normalized POSIX glob where single ``*`` never crosses ``/``."""
    out: list[str] = ["^"]
    idx = 0
    length = len(pattern)
    while idx < length:
        ch = pattern[idx]
        if ch == "*":
            if idx + 1 < length and pattern[idx + 1] == "*":
                if idx + 2 < length and pattern[idx + 2] == "/":
                    out.append("(?:.*/)?")
                    idx += 3
                else:
                    out.append(".*")
                    idx += 2
            else:
                out.append("[^/]*")
                idx += 1
        elif ch == "?":
            out.append("[^/]")
            idx += 1
        else:
            out.append(re.escape(ch))
            idx += 1
    out.append("$")
    return re.compile("".join(out))


def _rule_matches_path(rule: str, rel_path: str) -> bool:
    """Return True if normalized *rule* actually covers normalized *rel_path*."""
    raw = str(rule or "").replace("\\", "/").strip()
    is_dir_rule = raw.endswith("/")
    norm_rule = _normalize_rel_path(raw)
    norm_path = _normalize_rel_path(rel_path)
    if not norm_rule or not norm_path:
        return False
    if any(ch in norm_rule for ch in ("*", "?")):
        return bool(_glob_to_regex(norm_rule).match(norm_path))
    if is_dir_rule:
        return norm_path.startswith(norm_rule + "/")
    return norm_path == norm_rule or norm_path.startswith(norm_rule + "/")


def _rule_explicitly_authorizes_tests(
    rule: str,
    rel_path: str | None = None,
    *,
    posture: str = "strict",
) -> bool:
    """Return True only when an owned_paths rule segment-exactly targets test files and matches *rel_path*."""
    norm = _normalize_rel_path(rule)
    if not norm or norm in {"*", "**", "**/*"}:
        return False
    parts = norm.split("/")
    if ".." in parts:
        return False
    mode = posture if posture in VALID_POSTURES else "strict"
    explicit = any(
        seg in _TEST_DIR_NAMES or seg.startswith("tests_") or _is_test_file_name(seg, posture=mode)
        for seg in parts
    )
    if not explicit:
        return False
    if rel_path is not None and not _rule_matches_path(rule, rel_path):
        return False
    return True


def is_protected_test_tamper(
    rel_path: str,
    owned_paths: Sequence[str],
    posture: str,
    packet_kind: str,
) -> str | None:
    """Block work packets under strict/adversarial postures from modifying unowned test files.

    Dedicated test workers (e.g. owned_paths=['tests/'] or ['tests/test_app.py']) remain allowed.
    """
    if str(packet_kind or "work").strip().lower() != "work":
        return None
    mode = normalize_posture(posture)
    if mode not in {"strict", "adversarial"}:
        return None
    if not _is_test_file_path(rel_path, posture=mode):
        return None
    if any(
        _rule_explicitly_authorizes_tests(rule, rel_path, posture=mode)
        for rule in (owned_paths or ())
    ):
        return None
    return (
        f"Protected test-file tamper guard ({mode} posture): "
        f"work packet may not modify test file '{rel_path}' unless explicitly listed in owned_paths "
        "(e.g. 'tests/' or the exact test path)."
    )

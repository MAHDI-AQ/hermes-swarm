#!/usr/bin/env python3
"""Static hygiene and security checker for GitHub Actions workflows.

Pure-stdlib Python 3.11 compatible (uses PyYAML if installed, with a strict
stdlib fallback parser so zero-dependency environments work identically).
Works both inside git repositories and inside ``.git``-free ``git archive`` exports.

Checks across ``.github/workflows/*.yml`` and ``*.yaml``:
1. Valid YAML mapping structure (rejects tabs, unclosed quotes, non-mapping roots,
   and duplicate keys).
2. Explicit least-privilege ``permissions`` (missing top-level ``permissions``,
   ``write-all``, ``read-all``, and any ``write`` scope in ``ci.yml`` fail).
3. Positive integer ``timeout-minutes`` (1..360) on every job.
4. Top-level ``concurrency`` block on workflows triggered by ``push``,
   ``pull_request``, or ``pull_request_target``.
5. Deprecated workflow commands (``::set-output``, ``::save-state``,
   ``::set-env``, ``::add-path``) in ``run:`` steps.
6. Untrusted GitHub context interpolation inside ``run:`` scripts (use ``env:``
   indirection instead).
7. Node-20-deprecated action majors (verified Node-24 minimums:
   ``actions/checkout >= v5``, ``actions/setup-python >= v6``,
   ``actions/setup-node >= v5``; full 40-hex SHA pins allowed).
8. Required local-vs-CI gate parity in ``ci.yml`` / ``ci.yaml``:
   ``bump_version.py --check``, ``verify_doc_truth.py``,
   ``check_tree_hygiene.py``, ``check_workflows.py``, ``surface.test.mjs``,
   and ``pytest``.

Usage::

    python scripts/check_workflows.py              # check current repository
    python scripts/check_workflows.py --root DIR   # check another checkout

Exit codes: 0 clean, 1 violations, 2 missing input.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

# Minimum verified Node-24-compatible major versions (recommended pin: @v7).
MIN_NODE24_MAJORS: dict[str, int] = {
    "actions/checkout": 5,
    "actions/setup-python": 6,
    "actions/setup-node": 5,
}

REQUIRED_CI_GATES: tuple[str, ...] = (
    "bump_version.py --check",
    "verify_doc_truth.py",
    "check_tree_hygiene.py",
    "check_workflows.py",
    "surface.test.mjs",
    "pytest",
)

PUSH_PR_TRIGGERS = frozenset({"push", "pull_request", "pull_request_target"})
VALID_PERMISSION_LEVELS = frozenset({"read", "write", "none"})
MAX_TIMEOUT_MINUTES = 360

_DEPRECATED_CMDS: tuple[str, ...] = (
    "set-output",
    "save-state",
    "set-env",
    "add-path",
)
DEPRECATED_CMD_RE = re.compile(
    "::(" + "|".join(re.escape(cmd) for cmd in _DEPRECATED_CMDS) + r")(?:\s|::|$)",
    re.IGNORECASE,
)

EXPR_RE = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)

UNTRUSTED_CONTEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("github.event.issue.title", re.compile(r"\bgithub\s*\.\s*event\s*\.\s*issue\s*\.\s*title\b", re.IGNORECASE)),
    ("github.event.issue.body", re.compile(r"\bgithub\s*\.\s*event\s*\.\s*issue\s*\.\s*body\b", re.IGNORECASE)),
    (
        "github.event.pull_request.title",
        re.compile(r"\bgithub\s*\.\s*event\s*\.\s*pull_request\s*\.\s*title\b", re.IGNORECASE),
    ),
    (
        "github.event.pull_request.body",
        re.compile(r"\bgithub\s*\.\s*event\s*\.\s*pull_request\s*\.\s*body\b", re.IGNORECASE),
    ),
    (
        "github.event.comment.body",
        re.compile(r"\bgithub\s*\.\s*event\s*\.\s*comment\s*\.\s*body\b", re.IGNORECASE),
    ),
    ("github.head_ref", re.compile(r"\bgithub\s*\.\s*head_ref\b", re.IGNORECASE)),
)

SHA_PIN_RE = re.compile(r"^[0-9a-fA-F]{40}$")
MAJOR_TAG_RE = re.compile(r"^v?(\d+)(?:\.\d+)*$")
BLOCK_SCALARS = frozenset({"|", "|-", "|+", ">", ">-", ">+"})


class MissingInputError(Exception):
    """Raised when required directory or workflow files are absent (exit 2)."""


class WorkflowParseError(Exception):
    """Raised when a workflow file cannot be safely parsed as a YAML mapping."""


def _is_escaped(text: str, idx: int) -> bool:
    """Return True if character at ``idx`` is preceded by an odd number of backslashes."""
    backslashes = 0
    pos = idx - 1
    while pos >= 0 and text[pos] == "\\":
        backslashes += 1
        pos -= 1
    return (backslashes % 2) == 1


def _strip_inline_comment(value: str) -> str:
    """Strip an unquoted trailing ``# comment`` from a YAML scalar line."""
    in_single = False
    in_double = False
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and value[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            if not _is_escaped(value, i):
                in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or value[i - 1].isspace():
                return value[:i].rstrip()
        i += 1
    return value.rstrip()


def _parse_scalar(raw: str, lineno: int) -> Any:
    """Parse a single-line YAML scalar, validating balanced quotes."""
    val = _strip_inline_comment(raw.strip())
    if not val:
        return None
    if val[0] == '"':
        if len(val) < 2 or not val.endswith('"') or _is_escaped(val, len(val) - 1):
            raise WorkflowParseError(f"line {lineno}: unclosed double-quoted string")
        return val[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if val[0] == "'":
        if len(val) < 2 or not val.endswith("'"):
            raise WorkflowParseError(f"line {lineno}: unclosed single-quoted string")
        return val[1:-1].replace("''", "'")
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part, lineno) for part in inner.split(",")]
    if val == "{}":
        return {}
    lower = val.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


def _split_kv(text: str, lineno: int) -> tuple[str, str] | None:
    """Split a YAML ``key: value`` line respecting quoted colons."""
    in_single = False
    in_double = False
    for i, ch in enumerate(text):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single and not _is_escaped(text, i):
            in_double = not in_double
        elif ch == ":" and not in_single and not in_double:
            if i + 1 == len(text) or text[i + 1].isspace():
                key = text[:i].strip()
                if (key.startswith('"') and key.endswith('"')) or (key.startswith("'") and key.endswith("'")):
                    key = key[1:-1]
                if not key:
                    raise WorkflowParseError(f"line {lineno}: empty mapping key")
                return key, text[i + 1 :].strip()
    return None


def _consume_block_scalar(lines: list[str], start: int, parent_indent: int) -> tuple[str, int]:
    """Consume a YAML literal/folded block scalar starting after the header line."""
    collected: list[str] = []
    block_indent: int | None = None
    idx = start
    while idx < len(lines):
        raw = lines[idx]
        if not raw.strip():
            collected.append("")
            idx += 1
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent <= parent_indent:
            break
        if block_indent is None:
            block_indent = indent
        collected.append(raw[block_indent:] if len(raw) >= block_indent else raw.lstrip(" "))
        idx += 1
    while collected and collected[-1] == "":
        collected.pop()
    return "\n".join(collected), idx


def _parse_block_stdlib(lines: list[str], start: int, base_indent: int, *, is_root: bool = False) -> tuple[Any, int]:
    """Strict minimal YAML block parser for GitHub Actions workflows."""
    idx = start
    mapping: dict[str, Any] | None = None
    seq: list[Any] | None = None

    while idx < len(lines):
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        if raw.lstrip(" ").startswith("\t") or "\t" in raw[: len(raw) - len(raw.lstrip(" \t"))]:
            raise WorkflowParseError(f"line {idx + 1}: tab character used for indentation")
        indent = len(raw) - len(raw.lstrip(" "))
        if indent < base_indent:
            break
        if indent > base_indent:
            raise WorkflowParseError(f"line {idx + 1}: unexpected indentation (got {indent}, expected {base_indent})")

        if stripped.startswith("- ") or stripped == "-":
            if mapping is not None:
                raise WorkflowParseError(f"line {idx + 1}: mixed mapping and sequence at indent {base_indent}")
            if seq is None:
                if is_root:
                    raise WorkflowParseError(f"line {idx + 1}: workflow root must be a YAML mapping, not a sequence")
                seq = []
            rest = stripped[2:].strip() if stripped.startswith("- ") else ""
            item_indent = indent + 2
            if not rest:
                idx += 1
                sub_val, idx = _parse_block_stdlib(lines, idx, item_indent)
                seq.append(sub_val)
                continue
            kv = _split_kv(rest, idx + 1)
            if kv is None:
                seq.append(_parse_scalar(rest, idx + 1))
                idx += 1
                continue
            k, v_raw = kv
            item: dict[str, Any] = {}
            v_stripped = _strip_inline_comment(v_raw)
            if v_stripped in BLOCK_SCALARS:
                val, idx = _consume_block_scalar(lines, idx + 1, indent)
                item[k] = val
            elif v_stripped == "":
                idx += 1
                next_idx = _next_content_line(lines, idx)
                if next_idx is not None and _line_indent(lines[next_idx]) > indent:
                    val, idx = _parse_block_stdlib(lines, idx, _line_indent(lines[next_idx]))
                    item[k] = val
                else:
                    item[k] = None
            else:
                item[k] = _parse_scalar(v_raw, idx + 1)
                idx += 1

            # Consume any sibling keys belonging to this sequence mapping item.
            next_idx = _next_content_line(lines, idx)
            if next_idx is not None and _line_indent(lines[next_idx]) == item_indent:
                more, idx = _parse_block_stdlib(lines, idx, item_indent)
                if not isinstance(more, dict):
                    raise WorkflowParseError(f"line {next_idx + 1}: expected mapping entries inside sequence item")
                for mk, mv in more.items():
                    if mk in item:
                        raise WorkflowParseError(f"line {next_idx + 1}: duplicate key {mk!r} in sequence item")
                    item[mk] = mv
            seq.append(item)
            continue

        if seq is not None:
            raise WorkflowParseError(f"line {idx + 1}: mixed sequence and mapping at indent {base_indent}")
        if mapping is None:
            mapping = {}
        kv = _split_kv(stripped, idx + 1)
        if kv is None:
            raise WorkflowParseError(f"line {idx + 1}: expected 'key: value' mapping entry")
        key, v_raw = kv
        if key in mapping:
            raise WorkflowParseError(f"line {idx + 1}: duplicate key {key!r}")
        v_stripped = _strip_inline_comment(v_raw)
        if v_stripped in BLOCK_SCALARS:
            val, idx = _consume_block_scalar(lines, idx + 1, indent)
            mapping[key] = val
        elif v_stripped == "":
            idx += 1
            next_idx = _next_content_line(lines, idx)
            if next_idx is not None and _line_indent(lines[next_idx]) > indent:
                val, idx = _parse_block_stdlib(lines, idx, _line_indent(lines[next_idx]))
                mapping[key] = val
            else:
                mapping[key] = None
        else:
            mapping[key] = _parse_scalar(v_raw, idx + 1)
            idx += 1

    if mapping is not None:
        return mapping, idx
    if seq is not None:
        return seq, idx
    return {}, idx


def _next_content_line(lines: list[str], start: int) -> int | None:
    idx = start
    while idx < len(lines):
        s = lines[idx].strip()
        if s and not s.startswith("#"):
            return idx
        idx += 1
    return None


def _line_indent(raw: str) -> int:
    if "\t" in raw[: len(raw) - len(raw.lstrip(" \t"))]:
        raise WorkflowParseError(f"tab character used for indentation in line: {raw!r}")
    return len(raw) - len(raw.lstrip(" "))


def _parse_workflow_stdlib(text: str) -> dict[str, Any]:
    lines = text.splitlines()
    first = _next_content_line(lines, 0)
    if first is None:
        raise WorkflowParseError("empty workflow file")
    root_indent = _line_indent(lines[first])
    if root_indent != 0:
        raise WorkflowParseError(f"line {first + 1}: root mapping must start at column 0")
    parsed, _ = _parse_block_stdlib(lines, first, 0, is_root=True)
    if not isinstance(parsed, dict):
        raise WorkflowParseError("workflow root must be a YAML mapping")
    return parsed


def _parse_workflow(text: str) -> dict[str, Any]:
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        return _parse_workflow_stdlib(text)

    class _UniqueKeySafeLoader(yaml.SafeLoader):
        pass

    def _construct_mapping(loader: Any, node: Any, deep: bool = False) -> dict[Any, Any]:
        mapping: dict[Any, Any] = {}
        for key_node, val_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            norm_key = "on" if key is True else key
            if norm_key in mapping:
                line = getattr(key_node.start_mark, "line", 0) + 1
                raise WorkflowParseError(f"line {line}: duplicate key {norm_key!r}")
            mapping[norm_key] = loader.construct_object(val_node, deep=deep)
        return mapping

    _UniqueKeySafeLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
        _construct_mapping,
    )
    try:
        data = yaml.load(text, Loader=_UniqueKeySafeLoader)
    except WorkflowParseError:
        raise
    except Exception as exc:
        raise WorkflowParseError(str(exc)) from exc
    if not isinstance(data, dict):
        raise WorkflowParseError("workflow root must be a YAML mapping")
    return data


def _extract_triggers(on_value: Any) -> set[str]:
    if isinstance(on_value, str):
        return {on_value.strip()}
    if isinstance(on_value, list):
        return {str(item).strip() for item in on_value if item is not None}
    if isinstance(on_value, dict):
        return {str(k).strip() for k in on_value.keys()}
    return set()


def _check_permissions(
    perms: Any,
    *,
    location: str,
    is_ci_workflow: bool,
    rel: str,
    violations: list[str],
) -> None:
    if isinstance(perms, str):
        low = perms.strip().lower()
        if low == "write-all":
            violations.append(f"{rel}: {location} uses forbidden 'permissions: write-all'")
        elif low == "read-all":
            violations.append(f"{rel}: {location} uses overbroad 'permissions: read-all' (declare minimal scopes)")
        else:
            violations.append(f"{rel}: {location} has invalid permissions value {perms!r}")
        return
    if not isinstance(perms, dict):
        violations.append(f"{rel}: {location} permissions must be a mapping or empty dict")
        return
    for scope, level in perms.items():
        level_str = str(level).strip().lower()
        if level_str not in VALID_PERMISSION_LEVELS:
            violations.append(f"{rel}: {location} permissions.{scope} has invalid level {level!r}")
        elif is_ci_workflow and level_str == "write":
            violations.append(
                f"{rel}: {location} grants overbroad write permission 'permissions.{scope}: write' in CI workflow"
            )


def _check_uses(uses: str, *, rel: str, job_id: str, step_idx: int, violations: list[str]) -> None:
    if "@" not in uses:
        return
    action, ref = uses.rsplit("@", 1)
    action_key = action.strip().lower()
    ref_str = ref.strip()
    if SHA_PIN_RE.match(ref_str):
        return
    min_major = MIN_NODE24_MAJORS.get(action_key)
    if min_major is None:
        return
    match = MAJOR_TAG_RE.match(ref_str)
    if not match:
        return
    major = int(match.group(1))
    if major < min_major:
        violations.append(
            f"{rel}: job '{job_id}' step {step_idx} uses Node-20-deprecated {action}@{ref_str} "
            f"(requires >= v{min_major} for node24; use @v7)"
        )


def _check_run_script(run_text: str, *, rel: str, job_id: str, step_idx: int, violations: list[str]) -> str:
    """Validate a ``run:`` script and return its non-comment lines joined for gate checks."""
    non_comment_lines: list[str] = []
    for line in run_text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        non_comment_lines.append(line)
        match = DEPRECATED_CMD_RE.search(line)
        if match:
            cmd = match.group(1)
            violations.append(
                f"{rel}: job '{job_id}' step {step_idx} uses deprecated workflow command '::{cmd}'"
            )

    # GitHub Actions expands ${{ ... }} BEFORE executing the shell, even on comment lines.
    for expr_match in EXPR_RE.finditer(run_text):
        expr_body = expr_match.group(1)
        for label, pat in UNTRUSTED_CONTEXT_PATTERNS:
            if pat.search(expr_body):
                violations.append(
                    f"{rel}: job '{job_id}' step {step_idx} interpolates untrusted context "
                    f"'{label}' directly inside run: (pass via env: instead)"
                )

    return "\n".join(non_comment_lines)


def check_workflow_file(path: Path, root: Path) -> list[str]:
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        doc = _parse_workflow(text)
    except WorkflowParseError as exc:
        return [f"{rel}: invalid YAML ({exc})"]

    violations: list[str] = []
    is_ci_workflow = path.name.lower() in {"ci.yml", "ci.yaml"}

    # Permissions (top-level required)
    if "permissions" not in doc or doc["permissions"] is None:
        violations.append(f"{rel}: missing explicit top-level 'permissions' block")
    else:
        _check_permissions(
            doc["permissions"],
            location="top-level",
            is_ci_workflow=is_ci_workflow,
            rel=rel,
            violations=violations,
        )

    # Concurrency required on push / pull_request / pull_request_target workflows
    triggers = _extract_triggers(doc.get("on"))
    if triggers & PUSH_PR_TRIGGERS:
        conc = doc.get("concurrency")
        if conc is None:
            violations.append(f"{rel}: missing top-level 'concurrency' block on push/PR workflow")
        elif isinstance(conc, str):
            if not conc.strip():
                violations.append(f"{rel}: top-level 'concurrency' group must be non-empty")
        elif isinstance(conc, dict):
            group = conc.get("group")
            if not isinstance(group, str) or not group.strip():
                violations.append(f"{rel}: top-level 'concurrency.group' must be a non-empty string")
        else:
            violations.append(f"{rel}: top-level 'concurrency' must be a mapping or non-empty string")

    jobs = doc.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        violations.append(f"{rel}: workflow must define a non-empty 'jobs' mapping")
        return violations

    ci_run_corpus: list[str] = []
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            violations.append(f"{rel}: job '{job_id}' must be a mapping")
            continue

        if "permissions" in job and job["permissions"] is not None:
            _check_permissions(
                job["permissions"],
                location=f"job '{job_id}'",
                is_ci_workflow=is_ci_workflow,
                rel=rel,
                violations=violations,
            )

        timeout = job.get("timeout-minutes")
        if timeout is None:
            violations.append(f"{rel}: job '{job_id}' missing required 'timeout-minutes'")
        elif isinstance(timeout, bool) or not isinstance(timeout, int) or not (1 <= timeout <= MAX_TIMEOUT_MINUTES):
            violations.append(
                f"{rel}: job '{job_id}' has invalid 'timeout-minutes' {timeout!r} "
                f"(expected integer 1..{MAX_TIMEOUT_MINUTES})"
            )

        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for idx, step in enumerate(steps, start=1):
            if not isinstance(step, dict):
                continue
            uses = step.get("uses")
            if isinstance(uses, str):
                _check_uses(uses, rel=rel, job_id=str(job_id), step_idx=idx, violations=violations)
            run_val = step.get("run")
            if isinstance(run_val, str):
                ci_run_corpus.append(
                    _check_run_script(run_val, rel=rel, job_id=str(job_id), step_idx=idx, violations=violations)
                )

    if is_ci_workflow:
        joined = "\n".join(ci_run_corpus)
        for gate in REQUIRED_CI_GATES:
            if gate not in joined:
                violations.append(f"{rel}: missing required local-vs-CI gate '{gate}' in run: steps")

    return violations


def discover_workflows(root: Path) -> list[Path]:
    if not root.is_dir():
        raise MissingInputError(f"root directory does not exist: {root}")
    wf_dir = root / ".github" / "workflows"
    if not wf_dir.is_dir():
        raise MissingInputError(f"missing workflows directory: {wf_dir}")
    files = sorted(
        p for p in wf_dir.iterdir() if p.is_file() and p.suffix.lower() in {".yml", ".yaml"}
    )
    if not files:
        raise MissingInputError(f"no workflow YAML files found in: {wf_dir}")
    return files


def run(root: Path) -> int:
    files = discover_workflows(root)
    violations: list[str] = []
    for wf in files:
        violations.extend(check_workflow_file(wf, root))

    if violations:
        print("workflow hygiene: FAILED", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(f"workflow hygiene: OK ({len(files)} workflow file(s) checked)")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if callable(rec):
            try:
                rec(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root to check")
    args = parser.parse_args(argv)
    try:
        return run(args.root.resolve())
    except MissingInputError as exc:
        print(f"MISSING INPUT: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

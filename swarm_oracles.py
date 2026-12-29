"""Pure-stdlib deterministic artifact, office-document, numeric, claim-vs-diff, and visual QA oracles."""

from __future__ import annotations

import csv
import io
import json
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_CONFLICT_MARKER = "<<<<<<<"
_TEXT_SUFFIXES: frozenset[str] = frozenset(
    {
        ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".json", ".yaml", ".yml",
        ".toml", ".md", ".txt", ".csv", ".xml", ".html", ".css", ".cs", ".gd",
        ".c", ".h", ".cpp", ".hpp", ".rs", ".go", ".glsl", ".hlsl", ".sql",
    }
)
_OFFICE_CORE_XML: dict[str, str] = {
    ".docx": "word/document.xml",
    ".xlsx": "xl/workbook.xml",
    ".pptx": "ppt/presentation.xml",
}


_MAX_OFFICE_ZIP_ENTRY_BYTES = 10_485_760


def _strip_dot_slash(raw: str) -> str:
    out = str(raw).strip().replace("\\", "/")
    while out.startswith("./"):
        out = out[2:]
    return out


def _safe_resolve_under_root(workspace_root: Path, rel: str) -> Path | None:
    cleaned = _strip_dot_slash(rel)
    if not cleaned or cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        return None
    try:
        root_resolved = workspace_root.resolve()
        candidate = (root_resolved / cleaned).resolve()
        if not candidate.is_relative_to(root_resolved):
            return None
        return candidate
    except OSError:
        return None


def check_artifact_integrity(
    workspace_root: Path,
    rel_paths: Sequence[str],
    *,
    deleted_paths: Sequence[str] = (),
) -> dict[str, Any]:
    """Verify artifacts exist, are non-empty, contain no conflict markers, and parse cleanly."""
    deleted_set = {_strip_dot_slash(p) for p in deleted_paths if str(p).strip()}
    findings: list[dict[str, str]] = []
    checked = 0
    for raw_rel in rel_paths:
        rel = _strip_dot_slash(raw_rel)
        if not rel or rel in deleted_set:
            continue
        checked += 1
        target = _safe_resolve_under_root(workspace_root, rel)
        if target is None:
            findings.append({"path": rel, "code": "path_escape", "message": f"Artifact path escapes workspace: {rel}"})
            continue
        if not target.is_file():
            findings.append({"path": rel, "code": "missing", "message": f"Artifact missing: {rel}"})
            continue
        try:
            size = target.stat().st_size
        except OSError as exc:
            findings.append({"path": rel, "code": "stat_error", "message": str(exc)})
            continue
        if size == 0:
            findings.append({"path": rel, "code": "empty", "message": f"Artifact is 0 bytes: {rel}"})
            continue
        suffix = target.suffix.lower()
        if suffix in _OFFICE_CORE_XML:
            office = check_office_documents(workspace_root, [rel])
            findings.extend(office["findings"])
            continue
        if suffix not in _TEXT_SUFFIXES or size > 2_097_152:
            continue
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            findings.append({"path": rel, "code": "read_error", "message": str(exc)})
            continue
        if _CONFLICT_MARKER in text:
            findings.append(
                {"path": rel, "code": "conflict_marker", "message": f"Unresolved merge conflict marker in {rel}"}
            )
        if suffix == ".json":
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                findings.append({"path": rel, "code": "invalid_json", "message": f"{rel}: {exc.msg}"})
        elif suffix == ".xml":
            try:
                ET.fromstring(text)
            except ET.ParseError as exc:
                findings.append({"path": rel, "code": "invalid_xml", "message": f"{rel}: {exc}"})
        elif suffix == ".csv":
            try:
                list(csv.reader(io.StringIO(text)))
            except csv.Error as exc:
                findings.append({"path": rel, "code": "invalid_csv", "message": f"{rel}: {exc}"})
    return {"ok": not bool(findings), "checked": checked, "findings": findings}


def check_office_documents(
    workspace_root: Path,
    rel_paths: Sequence[str],
) -> dict[str, Any]:
    """Validate .docx, .xlsx, and .pptx archives using stdlib zipfile and ElementTree."""
    findings: list[dict[str, str]] = []
    checked = 0
    for raw_rel in rel_paths:
        rel = str(raw_rel).strip().replace("\\", "/")
        target = workspace_root / rel
        expected_entry = _OFFICE_CORE_XML.get(target.suffix.lower())
        if not expected_entry:
            continue
        checked += 1
        if not target.is_file():
            findings.append({"path": rel, "code": "missing", "message": f"Office file missing: {rel}"})
            continue
        try:
            with zipfile.ZipFile(target, "r") as zf:
                names = set(zf.namelist())
                if expected_entry not in names:
                    findings.append(
                        {
                            "path": rel,
                            "code": "missing_office_xml",
                            "message": f"{rel} missing required entry '{expected_entry}'",
                        }
                    )
                    continue
                info = zf.getinfo(expected_entry)
                if info.file_size > _MAX_OFFICE_ZIP_ENTRY_BYTES:
                    findings.append(
                        {
                            "path": rel,
                            "code": "office_entry_too_large",
                            "message": f"{rel} entry '{expected_entry}' exceeds 10 MiB limit",
                        }
                    )
                    continue
                ET.fromstring(zf.read(expected_entry))
        except (zipfile.BadZipFile, ET.ParseError, KeyError, OSError) as exc:
            findings.append({"path": rel, "code": "invalid_office_doc", "message": f"{rel}: {exc}"})
    return {"ok": not bool(findings), "checked": checked, "findings": findings}


def check_numeric_consistency(
    rows: Sequence[Mapping[str, Any]],
    *,
    percentage_key: str | None = None,
    tolerance: float = 0.5,
) -> dict[str, Any]:
    """Check language-agnostic numeric/percentage sum consistency on structured rows."""
    if not rows or not percentage_key:
        return {"ok": True, "checked": 0, "total": 0.0, "findings": []}
    values: list[float] = []
    findings: list[dict[str, str]] = []
    for idx, row in enumerate(rows):
        raw = row.get(percentage_key)
        if raw is None:
            continue
        try:
            values.append(float(raw))
        except (TypeError, ValueError):
            findings.append(
                {
                    "code": "non_numeric",
                    "message": f"row[{idx}].{percentage_key} is not numeric: {raw!r}",
                }
            )
    total = round(sum(values), 4)
    if values and abs(total - 100.0) > max(0.0, float(tolerance)):
        findings.append(
            {
                "code": "percentage_sum_mismatch",
                "message": f"'{percentage_key}' values sum to {total}% (expected 100% +/- {tolerance}%)",
            }
        )
    return {"ok": not bool(findings), "checked": len(values), "total": total, "findings": findings}


def evaluate_numeric_checks(
    workspace_root: Path,
    spec: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Opt-in numeric/percentage check driven by ``verification.numeric_checks``."""
    if not spec or not isinstance(spec, Mapping):
        return {"ok": True, "checked": 0, "total": 0.0, "findings": []}
    pct_key = str(spec.get("percentage_key") or "").strip() or None
    tol = float(spec.get("tolerance") if spec.get("tolerance") is not None else 0.5)
    rows: list[Mapping[str, Any]] = []
    if isinstance(spec.get("rows"), list):
        rows = [r for r in spec["rows"] if isinstance(r, Mapping)]
    elif spec.get("file"):
        target = _safe_resolve_under_root(workspace_root, str(spec["file"]))
        if target is None or not target.is_file():
            return {
                "ok": False,
                "checked": 0,
                "total": 0.0,
                "findings": [{"code": "missing_numeric_file", "message": f"Numeric check file missing: {spec['file']}"}],
            }
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
            if target.suffix.lower() == ".csv":
                rows = list(csv.DictReader(io.StringIO(text)))
            elif target.suffix.lower() == ".json":
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    rows = [r for r in parsed if isinstance(r, Mapping)]
        except (OSError, json.JSONDecodeError, csv.Error) as exc:
            return {
                "ok": False,
                "checked": 0,
                "total": 0.0,
                "findings": [{"code": "invalid_numeric_file", "message": str(exc)}],
            }
    return check_numeric_consistency(rows, percentage_key=pct_key, tolerance=tol)


def check_claim_vs_diff(
    claimed_files: Sequence[str],
    actual_files: Sequence[str],
) -> dict[str, Any]:
    """Compare claimed changed_files against ground-truth disk/git modifications."""
    claimed = {_strip_dot_slash(p) for p in claimed_files if str(p).strip()}
    actual = {_strip_dot_slash(p) for p in actual_files if str(p).strip()}
    phantom_claims = sorted(claimed - actual)
    unreported_changes = sorted(actual - claimed)
    return {
        "ok": not phantom_claims and not unreported_changes,
        "phantom_claims": phantom_claims,
        "unreported_changes": unreported_changes,
    }


def evaluate_visual_checks(
    visual_checks: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Validate structured browser-tool visual QA output (zero plugin-owned browser processes)."""
    if not visual_checks:
        return {"ok": True, "checked": False, "findings": []}
    findings: list[dict[str, str]] = []
    try:
        console_errors = int(visual_checks.get("console_errors") or 0)
    except (TypeError, ValueError):
        console_errors = -1
    try:
        failed_requests = int(visual_checks.get("failed_requests") or 0)
    except (TypeError, ValueError):
        failed_requests = -1
    if console_errors < 0 or failed_requests < 0:
        findings.append(
            {"code": "invalid_visual_counts", "message": "console_errors and failed_requests must be non-negative integers"}
        )
    screenshots = [str(s).strip() for s in (visual_checks.get("screenshots") or []) if str(s).strip()]
    if console_errors > 0:
        findings.append(
            {"code": "console_errors", "message": f"Visual QA reported {console_errors} console error(s)"}
        )
    if failed_requests > 0:
        findings.append(
            {"code": "failed_requests", "message": f"Visual QA reported {failed_requests} failed request(s)"}
        )
    if not screenshots:
        findings.append(
            {"code": "missing_screenshot", "message": "Visual QA contract requires at least one screenshot path"}
        )
    return {"ok": not bool(findings), "checked": True, "findings": findings}

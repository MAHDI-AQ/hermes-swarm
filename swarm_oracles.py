"""Pure-stdlib deterministic artifact, office-document, numeric, claim-vs-diff, and visual QA oracles."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import stat
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import swarm_resilience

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

_MAX_TEXT_ARTIFACT_BYTES = 2_097_152
_MAX_OFFICE_ZIP_ENTRY_BYTES = 10_485_760
_MAX_OFFICE_ZIP_ENTRIES = 5_000
_MAX_OFFICE_ZIP_RATIO = 100.0
_ZIP_STREAM_CHUNK = 65_536

_EXTENDED_PREFIXES: tuple[str, ...] = ("\\\\?\\", "\\\\.\\", "//?/", "//./")
_XML_FORBIDDEN_DECL_BYTES_RE = re.compile(rb"<!\s*(?:doctype|entity)", re.IGNORECASE)
_XML_FORBIDDEN_DECL_STR_RE = re.compile(r"<!\s*(?:doctype|entity)", re.IGNORECASE)


def _strip_dot_slash(raw: str) -> str:
    out = str(raw).strip().replace("\\", "/")
    while out.startswith("./"):
        out = out[2:]
    return out


def _is_junction(path: Path) -> bool:
    if os.name != "nt":
        return False
    isjunction_fn = getattr(os.path, "isjunction", None)
    if callable(isjunction_fn):
        return bool(isjunction_fn(path))
    try:
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        return bool(attrs & reparse) and not path.is_symlink()
    except OSError:
        return False


def _safe_resolve_under_root(workspace_root: Path, rel: str) -> Path | None:
    """Validate *rel* against traversal, device prefixes, ADS, and symlinks before any I/O."""
    raw = str(rel or "")
    if "\x00" in raw:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    if stripped.startswith(_EXTENDED_PREFIXES):
        return None
    cleaned = _strip_dot_slash(stripped)
    if not cleaned or cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        return None
    parts = [seg for seg in cleaned.split("/") if seg and seg != "."]
    if not parts:
        return None
    for seg in parts:
        if seg == ".." or ":" in seg:
            return None
        if os.name == "nt" and seg.endswith((".", " ")):
            return None
    try:
        root_resolved = workspace_root.resolve()
        cur = root_resolved
        for seg in parts:
            cur = cur / seg
            if cur.is_symlink() or _is_junction(cur):
                return None
        candidate = cur.resolve()
        if not candidate.is_relative_to(root_resolved):
            return None
        return candidate
    except OSError:
        return None


def _read_bounded_bytes(path: Path, max_bytes: int) -> tuple[bytes, bool]:
    """Stream-read at most *max_bytes* bytes; returns ``(data, truncated)``."""
    with path.open("rb") as fh:
        raw = fh.read(max_bytes + 1)
    if len(raw) > max_bytes:
        return raw[:max_bytes], True
    return raw, False


def _decode_xml_bytes(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _has_forbidden_xml_decl(raw: bytes, text: str | None = None) -> bool:
    if _XML_FORBIDDEN_DECL_BYTES_RE.search(raw):
        return True
    decoded = _decode_xml_bytes(raw) if text is None else text
    return bool(_XML_FORBIDDEN_DECL_STR_RE.search(decoded))


def _redact_report(report: dict[str, Any], *, services: Any = None) -> dict[str, Any]:
    redacted = swarm_resilience.redact_value(report, services=services)
    return redacted if isinstance(redacted, dict) else report


def _read_office_entry_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    archive_size: int,
) -> tuple[bytes | None, str | None, str | None]:
    """Stream a single ZIP entry without trusting ZipInfo.file_size headers."""
    # Bound compressed size by actual archive file size so spoofing upward cannot bypass ratio cap.
    effective_compressed = min(max(0, int(info.compress_size)), max(0, int(archive_size)))
    chunks: list[bytes] = []
    actual_bytes = 0
    with zf.open(info, "r") as member:
        while True:
            chunk = member.read(_ZIP_STREAM_CHUNK)
            if not chunk:
                break
            actual_bytes += len(chunk)
            if actual_bytes > _MAX_OFFICE_ZIP_ENTRY_BYTES:
                return None, "office_entry_too_large", f"entry '{info.filename}' exceeds 10 MiB limit"
            if effective_compressed == 0 and actual_bytes > 0:
                return None, "office_zip_ratio_exceeded", f"entry '{info.filename}' exceeds 100x compression ratio limit"
            if effective_compressed > 0 and actual_bytes > effective_compressed * _MAX_OFFICE_ZIP_RATIO:
                return None, "office_zip_ratio_exceeded", f"entry '{info.filename}' exceeds 100x compression ratio limit"
            chunks.append(chunk)
    return b"".join(chunks), None, None


def check_artifact_integrity(
    workspace_root: Path,
    rel_paths: Sequence[str],
    *,
    deleted_paths: Sequence[str] = (),
    services: Any = None,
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
        target = _safe_resolve_under_root(workspace_root, str(raw_rel))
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
            office = check_office_documents(workspace_root, [str(raw_rel)], services=services)
            findings.extend(office["findings"])
            continue
        if suffix not in _TEXT_SUFFIXES or size > _MAX_TEXT_ARTIFACT_BYTES:
            continue
        try:
            raw, truncated = _read_bounded_bytes(target, _MAX_TEXT_ARTIFACT_BYTES)
        except OSError as exc:
            findings.append({"path": rel, "code": "read_error", "message": str(exc)})
            continue
        if truncated:
            continue
        text = _decode_xml_bytes(raw) if suffix == ".xml" else raw.decode("utf-8", errors="replace")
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
            if _has_forbidden_xml_decl(raw, text):
                findings.append(
                    {
                        "path": rel,
                        "code": "xml_entity_forbidden",
                        "message": f"{rel}: forbidden DOCTYPE/ENTITY declaration",
                    }
                )
                continue
            try:
                ET.fromstring(text)
            except ET.ParseError as exc:
                findings.append({"path": rel, "code": "invalid_xml", "message": f"{rel}: {exc}"})
        elif suffix == ".csv":
            try:
                list(csv.reader(io.StringIO(text)))
            except csv.Error as exc:
                findings.append({"path": rel, "code": "invalid_csv", "message": f"{rel}: {exc}"})
    return _redact_report(
        {"ok": not bool(findings), "checked": checked, "findings": findings},
        services=services,
    )


def check_office_documents(
    workspace_root: Path,
    rel_paths: Sequence[str],
    *,
    services: Any = None,
) -> dict[str, Any]:
    """Validate .docx, .xlsx, and .pptx archives using stdlib zipfile and ElementTree."""
    findings: list[dict[str, str]] = []
    checked = 0
    for raw_rel in rel_paths:
        rel = _strip_dot_slash(raw_rel)
        suffix = Path(rel).suffix.lower() if rel else ""
        expected_entry = _OFFICE_CORE_XML.get(suffix)
        if not expected_entry:
            continue
        checked += 1
        target = _safe_resolve_under_root(workspace_root, str(raw_rel))
        if target is None:
            findings.append({"path": rel, "code": "path_escape", "message": f"Office file path escapes workspace: {rel}"})
            continue
        if not target.is_file():
            findings.append({"path": rel, "code": "missing", "message": f"Office file missing: {rel}"})
            continue
        try:
            archive_size = target.stat().st_size
            with zipfile.ZipFile(target, "r") as zf:
                infos = zf.infolist()
                if len(infos) > _MAX_OFFICE_ZIP_ENTRIES:
                    findings.append(
                        {
                            "path": rel,
                            "code": "office_zip_too_many_entries",
                            "message": f"{rel} exceeds {_MAX_OFFICE_ZIP_ENTRIES} archive entries",
                        }
                    )
                    continue
                names = {info.filename for info in infos}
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
                payload, err_code, err_msg = _read_office_entry_bounded(
                    zf, info, archive_size=archive_size
                )
                if err_code is not None or payload is None:
                    findings.append(
                        {
                            "path": rel,
                            "code": err_code or "invalid_office_doc",
                            "message": f"{rel} {err_msg or 'entry rejected'}",
                        }
                    )
                    continue
                if _has_forbidden_xml_decl(payload):
                    findings.append(
                        {
                            "path": rel,
                            "code": "xml_entity_forbidden",
                            "message": f"{rel} entry '{expected_entry}': forbidden DOCTYPE/ENTITY declaration",
                        }
                    )
                    continue
                ET.fromstring(payload)
        except (zipfile.BadZipFile, ET.ParseError, KeyError, OSError, ValueError, RuntimeError) as exc:
            findings.append({"path": rel, "code": "invalid_office_doc", "message": f"{rel}: {exc}"})
    return _redact_report(
        {"ok": not bool(findings), "checked": checked, "findings": findings},
        services=services,
    )


def check_numeric_consistency(
    rows: Sequence[Mapping[str, Any]],
    *,
    percentage_key: str | None = None,
    tolerance: float = 0.5,
    services: Any = None,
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
    return _redact_report(
        {"ok": not bool(findings), "checked": len(values), "total": total, "findings": findings},
        services=services,
    )


def evaluate_numeric_checks(
    workspace_root: Path,
    spec: Mapping[str, Any] | None,
    *,
    services: Any = None,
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
            return _redact_report(
                {
                    "ok": False,
                    "checked": 0,
                    "total": 0.0,
                    "findings": [
                        {
                            "code": "missing_numeric_file",
                            "message": f"Numeric check file missing: {spec['file']}",
                        }
                    ],
                },
                services=services,
            )
        try:
            raw, truncated = _read_bounded_bytes(target, _MAX_TEXT_ARTIFACT_BYTES)
            if truncated:
                return _redact_report(
                    {
                        "ok": False,
                        "checked": 0,
                        "total": 0.0,
                        "findings": [
                            {
                                "code": "numeric_file_too_large",
                                "message": f"Numeric check file exceeds {_MAX_TEXT_ARTIFACT_BYTES} bytes",
                            }
                        ],
                    },
                    services=services,
                )
            text = raw.decode("utf-8", errors="replace")
            if target.suffix.lower() == ".csv":
                rows = list(csv.DictReader(io.StringIO(text)))
            elif target.suffix.lower() == ".json":
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    rows = [r for r in parsed if isinstance(r, Mapping)]
        except (OSError, json.JSONDecodeError, csv.Error) as exc:
            return _redact_report(
                {
                    "ok": False,
                    "checked": 0,
                    "total": 0.0,
                    "findings": [{"code": "invalid_numeric_file", "message": str(exc)}],
                },
                services=services,
            )
    return check_numeric_consistency(
        rows, percentage_key=pct_key, tolerance=tol, services=services
    )


def check_claim_vs_diff(
    claimed_files: Sequence[str],
    actual_files: Sequence[str],
    *,
    services: Any = None,
) -> dict[str, Any]:
    """Compare claimed changed_files against ground-truth disk/git modifications."""
    claimed = {_strip_dot_slash(p) for p in claimed_files if str(p).strip()}
    actual = {_strip_dot_slash(p) for p in actual_files if str(p).strip()}
    phantom_claims = sorted(claimed - actual)
    unreported_changes = sorted(actual - claimed)
    return _redact_report(
        {
            "ok": not phantom_claims and not unreported_changes,
            "phantom_claims": phantom_claims,
            "unreported_changes": unreported_changes,
        },
        services=services,
    )


def evaluate_visual_checks(
    visual_checks: Mapping[str, Any] | None,
    *,
    services: Any = None,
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
    return _redact_report(
        {"ok": not bool(findings), "checked": True, "findings": findings},
        services=services,
    )

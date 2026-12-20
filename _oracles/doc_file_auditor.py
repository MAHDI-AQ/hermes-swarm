"""Pure-stdlib Office & document file auditor (Wave 28.11).

Zero C dependencies, zero third-party packages: ``zipfile`` + ``xml.etree`` +
``csv`` + ``html.parser``.  Independent verifiers run this against generated
``.xlsx``, ``.docx``, ``.pptx``, ``.csv`` and standalone ``.html`` deliverables:

* **.xlsx** — computed totals must be live ``<f>`` formulas (no hardcoded
  totals), cached ``<v>`` cells must not hold ``#REF!``/``#DIV/0!``/``#VALUE!``/
  ``#NAME?`` errors, SUM formulas must agree with cached results, and sheet
  totals reconcile with prose summary numbers/expectations.
* **.docx** — required headings present, zero ``[TODO]``/``Lorem ipsum``
  placeholders, balanced tables, valid ``<w:ins>``/``<w:del>`` track changes.
* **.pptx** — slide count matches the outline, zero blank/template slides,
  readable per-slide word density (400-word overflow flagged).
* **.csv** — non-empty, header present, consistent column counts, no error
  tokens/placeholders.
* **.html** — parses, title + required headings, balanced core tags, zero
  placeholders, local relative assets exist.

Every public entry point returns plain data and never raises.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from xml.etree import ElementTree as ET

SUPPORTED_EXTENSIONS: dict[str, str] = {
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".docx": "docx",
    ".pptx": "pptx",
    ".csv": "csv",
    ".html": "html",
    ".htm": "html",
}

MAX_ZIP_ENTRY_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_WORDS_PER_SLIDE = 400
MAX_RANGE_CELLS = 10000

ERROR_TOKENS: tuple[str, ...] = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!")
_ERROR_RE = re.compile("|".join(re.escape(t) for t in ERROR_TOKENS), re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(
    r"\[(?:TODO|TBD|PLACEHOLDER)\]|\bLorem\s+ipsum\b|\bTODO\s*:|\bTBD\b",
    re.IGNORECASE,
)
_CODE_SPAN_RE = re.compile(r"```.*?```|`[^`\r\n]+`", re.DOTALL)
_HTML_CODE_RE = re.compile(r"<(?:code|pre)\b[^>]*>.*?</(?:code|pre)>", re.IGNORECASE | re.DOTALL)


def _strip_code_spans(text: str, *, html: bool = False) -> str:
    """Remove fenced/inline code spans (and HTML code/pre blocks) before placeholder scanning."""
    cleaned = _CODE_SPAN_RE.sub(" ", str(text or ""))
    if html:
        cleaned = _HTML_CODE_RE.sub(" ", cleaned)
    return cleaned
_PPTX_TEMPLATE_TEXT = (
    "click to add title",
    "click to add subtitle",
    "click to add text",
    "click to edit master title style",
    "click to edit master subtitle style",
    "click to edit master text styles",
)
_TOTAL_LABELS = frozenset({
    "total", "totals", "sum", "subtotal", "grand total", "overall", "all",
    "合计", "总计", "المجموع", "الإجمالي", "الاجمالي",
})
_CELL_REF_RE = re.compile(r"^\$?([A-Z]{1,3})\$?(\d+)$", re.IGNORECASE)
_REF_TOKEN_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)", re.IGNORECASE)
_SUM_RE = re.compile(r"\bSUM\s*\(([^()]*)\)", re.IGNORECASE)

_HTML_VOID = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_HTML_CORE = frozenset({
    "html", "head", "body", "main", "header", "footer", "nav", "section", "article",
    "aside", "div", "table", "thead", "tbody", "tfoot", "form", "script", "style",
    "title", "template",
})
_HTML_IMPLICIT = frozenset({
    "p", "li", "dt", "dd", "td", "th", "tr", "thead", "tbody", "tfoot",
    "option", "html", "head", "body",
})
_SKIP_LINK_PREFIXES = ("#", "http://", "https://", "//", "mailto:", "tel:", "data:", "javascript:", "ftp:", "file:")


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------
def kind_for_path(raw_path: Any) -> str:
    """Auditor kind for a path (``xlsx``/``docx``/``pptx``/``csv``/``html``/``''``)."""
    return SUPPORTED_EXTENSIONS.get(Path(str(raw_path or "")).suffix.lower(), "")


def _chk(name: str, ok: bool, detail: str = "", **extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"check": name, "name": name, "ok": bool(ok), "detail": str(detail or "")}
    for key, value in extra.items():
        if value is not None:
            item[key] = value
    return item


def _local(tag: Any) -> str:
    text = str(tag or "")
    return text.rsplit("}", 1)[-1] if "}" in text else text


def _attr_local(elem: Any, name: str) -> str:
    for key, value in (elem.attrib or {}).items():
        if key == name or key.endswith("}" + name):
            return str(value or "")
    return ""


def _zip_read(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = zf.getinfo(name)
        if info.file_size > MAX_ZIP_ENTRY_BYTES:
            return None
        return zf.read(name)
    except Exception:
        return None


def _parse_xml(raw: bytes) -> tuple[Any, str]:
    # Security note: stdlib xml.etree.ElementTree does not resolve external
    # entities or fetch DTDs, and every input here is a local file already
    # bounded by MAX_ZIP_ENTRY_BYTES.  Reject DOCTYPE/ENTITY declarations
    # outright so entity-expansion payloads never reach the XML parser.
    try:
        upper = raw[:4096].upper()
        if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
            return None, "XML DOCTYPE/ENTITY declarations are not allowed in audited documents"
        return ET.fromstring(raw), ""
    except Exception as exc:
        return None, f"XML parse error: {exc}"


def _tol(expected: float, base: float | None = None) -> float:
    ref = abs(float(expected if base is None else base))
    return max(0.01, ref * 1e-6)


def _num(text: Any) -> float | None:
    try:
        raw = str(text if text is not None else "").replace(",", "").strip()
        if not raw:
            return None
        return float(raw)
    except Exception:
        return None


def _is_total_label(text: Any) -> bool:
    low = re.sub(r"\s+", " ", str(text or "").strip()).lower()
    if not low:
        return False
    if low in _TOTAL_LABELS:
        return True
    return bool(re.match(r"^(?:grand\s+)?total\b|^subtotal\b|^sum\b", low))


def _col_to_num(col: str) -> int:
    value = 0
    for ch in col.upper():
        value = value * 26 + (ord(ch) - 64)
    return value


def _num_to_col(num: int) -> str:
    out = ""
    while num > 0:
        num, rem = divmod(num - 1, 26)
        out = chr(65 + rem) + out
    return out


def _cell_ref(cell: str) -> tuple[str, int] | None:
    match = _CELL_REF_RE.match(str(cell or "").strip())
    if not match:
        return None
    return match.group(1).upper(), int(match.group(2))


# ---------------------------------------------------------------------------
# .xlsx
# ---------------------------------------------------------------------------
def _shared_strings(zf: zipfile.ZipFile) -> list[str]:
    raw = _zip_read(zf, "xl/sharedStrings.xml")
    if not raw:
        return []
    root, _err = _parse_xml(raw)
    if root is None:
        return []
    out: list[str] = []
    for si in root:
        if _local(si.tag) != "si":
            continue
        texts = [t.text or "" for t in si.iter() if _local(t.tag) == "t"]
        out.append("".join(texts))
    return out


def _sheet_cells(zf: zipfile.ZipFile, sheet_name: str, shared: list[str]) -> tuple[dict[str, dict[str, Any]], str]:
    raw = _zip_read(zf, sheet_name)
    if raw is None:
        return {}, f"{sheet_name} missing from archive"
    root, err = _parse_xml(raw)
    if root is None:
        return {}, err
    cells: dict[str, dict[str, Any]] = {}
    rows = [el for el in root.iter() if _local(el.tag) == "row"]
    if not rows:
        rows = [root]
    for row in rows:
        row_num_attr = _attr_local(row, "r")
        for cell in (el for el in row if _local(el.tag) == "c"):
            ref = _attr_local(cell, "r")
            ctype = _attr_local(cell, "t")
            formula = ""
            value_raw = ""
            inline_text = ""
            for child in cell:
                lname = _local(child.tag)
                if lname == "f":
                    formula = str(child.text or "").strip()
                elif lname == "v":
                    value_raw = str(child.text or "").strip()
                elif lname == "is":
                    inline_text = "".join(t.text or "" for t in child.iter() if _local(t.tag) == "t")
            if not ref:
                # Synthesize a reference when r= is omitted.
                row_num = int(row_num_attr) if str(row_num_attr).isdigit() else 1
                col_idx = len([c for c in cells.values() if c["row"] == row_num]) + 1
                ref = f"{_num_to_col(col_idx)}{row_num}"
            parsed = _cell_ref(ref)
            if parsed is None:
                continue
            col, row_num = parsed
            ref = f"{col}{row_num}"
            text = ""
            if ctype == "s":
                try:
                    idx = int(float(value_raw))
                    text = shared[idx] if 0 <= idx < len(shared) else ""
                except Exception:
                    text = ""
            elif ctype == "inlineStr":
                text = inline_text or value_raw
            elif ctype in ("str",):
                text = value_raw
            elif ctype == "b":
                text = "TRUE" if value_raw in ("1", "TRUE", "true") else "FALSE"
            else:
                text = value_raw
            number = None if ctype in ("s", "inlineStr", "str", "b") else _num(value_raw)
            cells[ref] = {
                "ref": ref,
                "col": col,
                "col_num": _col_to_num(col),
                "row": row_num,
                "type": ctype,
                "formula": formula,
                "value": value_raw,
                "number": number,
                "text": text,
                "error": bool(_ERROR_RE.search(value_raw) or _ERROR_RE.search(formula) or (ctype == "e")),
            }
    return cells, ""


def _sum_formula_ranges(formula: str) -> list[str] | None:
    """Collect cell refs referenced by every ``SUM(...)`` in ``formula``.

    Returns ``None`` when the formula has no parseable SUM range (nothing to
    verify) or contains an unsupported argument.
    """
    text = str(formula or "").strip().lstrip("=")
    if not _SUM_RE.search(text):
        return None
    refs: list[str] = []
    for match in _SUM_RE.finditer(text):
        args = match.group(1)
        for arg in args.split(","):
            token = arg.strip()
            if not token:
                continue
            if "!" in token:
                token = token.rsplit("!", 1)[-1]
            token = token.replace("$", "").strip()
            if ":" in token:
                left, right = token.split(":", 1)
                a, b = _cell_ref(left.strip()), _cell_ref(right.strip())
                if not a or not b:
                    return None
                c1, r1 = _col_to_num(a[0]), a[1]
                c2, r2 = _col_to_num(b[0]), b[1]
                if c1 > c2:
                    c1, c2 = c2, c1
                if r1 > r2:
                    r1, r2 = r2, r1
                if (c2 - c1 + 1) * (r2 - r1 + 1) > MAX_RANGE_CELLS:
                    return None
                for row in range(r1, r2 + 1):
                    for col in range(c1, c2 + 1):
                        refs.append(f"{_num_to_col(col)}{row}")
            else:
                parsed = _cell_ref(token)
                if not parsed:
                    return None
                refs.append(f"{parsed[0]}{parsed[1]}")
    return refs or None


def _check_sum_formula(cell: dict[str, Any], cells: dict[str, dict[str, Any]]) -> tuple[bool, str]:
    refs = _sum_formula_ranges(cell["formula"])
    if refs is None:
        return True, ""
    total = 0.0
    for ref in refs:
        if ref == cell["ref"]:
            return False, f"formula in {cell['ref']} references itself"
        target = cells.get(ref)
        if target is None:
            continue
        if target["error"]:
            return False, f"formula in {cell['ref']} references error cell {ref}"
        if target["number"] is not None:
            total += float(target["number"])
        elif target["formula"] and _num(target["value"]) is not None:
            total += float(_num(target["value"]))
    cached = _num(cell["value"])
    if cached is None:
        return True, ""
    if abs(cached - total) > max(0.01, abs(total) * 1e-6):
        return False, f"formula in {cell['ref']} caches {cached:g} but SUM evaluates to {total:g}"
    return True, ""


def _extract_prose_totals(prose: Any) -> list[tuple[str, float]]:
    text = str(prose or "")
    out: list[tuple[str, float]] = []
    seen: set[tuple[str, float]] = set()

    def _add(label: str, number_text: str) -> None:
        value = _num(number_text)
        clean = re.sub(r"^(?:the|a|an)\s+", "", re.sub(r"\s+", " ", str(label or "")).strip(), flags=re.I)
        clean = re.sub(r"\b(?:total|totals)\b", "", clean, flags=re.I).strip(" :,-")
        if not clean or value is None:
            return
        key = (clean.lower(), round(value, 6))
        if key in seen:
            return
        seen.add(key)
        out.append((clean, value))

    patterns = (
        re.compile(
            r"(?:the\s+)?([A-Za-z][A-Za-z0-9 _&/-]{0,40}?)\s+total(?:s|ed)?\s*"
            r"(?:is|of|at|to|:|=)?\s*\$?\s*(\d[\d,]*(?:\.\d+)?)",
            re.IGNORECASE,
        ),
        re.compile(
            r"\btotal\s+([A-Za-z][A-Za-z0-9 _&/-]{0,40}?)\s*(?:is|of|at|:|=|-)\s*\$?\s*(\d[\d,]*(?:\.\d+)?)",
            re.IGNORECASE,
        ),
    )
    for pattern in patterns:
        for match in pattern.finditer(text):
            _add(match.group(1), match.group(2))
    return out


def _reconcile_totals(
    metric_totals: dict[str, float],
    total_values: list[float],
    *,
    prose: Any = "",
    expected_totals: Any = None,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    expected_pairs: list[tuple[str, float]] = []
    if isinstance(expected_totals, dict):
        for label, value in expected_totals.items():
            num = _num(value)
            if num is not None:
                expected_pairs.append((str(label), num))
    elif isinstance(expected_totals, (list, tuple)):
        for item in expected_totals:
            if isinstance(item, dict):
                num = _num(item.get("value") if item.get("value") is not None else item.get("total"))
                label = str(item.get("label") or item.get("metric") or item.get("name") or "")
                if num is not None and label:
                    expected_pairs.append((label, num))
    expected_pairs.extend(_extract_prose_totals(prose))

    lowered_metrics = {k.lower(): (k, v) for k, v in metric_totals.items()}
    for label, expected in expected_pairs:
        low = label.lower().strip()
        matched_key = ""
        matched_value: float | None = None
        if low in lowered_metrics:
            matched_key, matched_value = lowered_metrics[low]
        else:
            for key_low, (orig, value) in lowered_metrics.items():
                if low and (low in key_low or key_low in low):
                    matched_key, matched_value = orig, value
                    break
        if matched_value is not None:
            if abs(matched_value - expected) > _tol(expected, matched_value):
                findings.append({
                    "type": "prose_mismatch",
                    "label": label,
                    "expected": expected,
                    "got": matched_value,
                    "detail": f"prose says {label} is {expected:g} but sheet total {matched_key} is {matched_value:g}",
                })
            continue
        if total_values and any(abs(v - expected) <= _tol(expected, v) for v in total_values):
            continue
        if metric_totals or total_values:
            findings.append({
                "type": "prose_mismatch",
                "label": label,
                "expected": expected,
                "got": None,
                "detail": f"prose total {label}={expected:g} has no matching sheet total",
            })
    return findings


def audit_xlsx(path: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    opts = dict(spec) if isinstance(spec, dict) else {}
    checks: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"sheets": [], "totals": {}, "metric_totals": {}}
    try:
        zf = zipfile.ZipFile(path)
    except Exception as exc:
        checks.append(_chk("zip_open", False, f"cannot open .xlsx zip: {exc}"))
        return _result(checks, findings, meta, "xlsx")

    with zf:
        names = zf.namelist()
        shared = _shared_strings(zf)
        sheets = sorted(
            (n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
            key=lambda n: int(re.search(r"sheet(\d+)", n).group(1)),
        )
        if not sheets:
            sheets = sorted(n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml"))
        if not sheets:
            checks.append(_chk("sheet_present", False, "no xl/worksheets/sheet*.xml parts found"))
            return _result(checks, findings, meta, "xlsx")

        static_totals: list[dict[str, Any]] = []
        cell_errors: list[dict[str, Any]] = []
        cached_mismatch: list[dict[str, Any]] = []
        formula_issues: list[dict[str, Any]] = []
        totals_map: dict[str, float] = {}
        metric_totals: dict[str, float] = {}
        checked_total_cells: set[tuple[str, str]] = set()
        total_values: list[float] = []
        sheets_meta: list[dict[str, Any]] = []
        xml_errors: list[str] = []

        for sheet_name in sheets:
            cells, err = _sheet_cells(zf, sheet_name, shared)
            if err:
                xml_errors.append(f"{sheet_name}: {err}")
                continue
            sheet_label = Path(sheet_name).stem
            sheets_meta.append({"name": sheet_label, "cells": len(cells)})

            for cell in cells.values():
                if cell["error"]:
                    cell_errors.append({
                        "type": "cell_error",
                        "sheet": sheet_label,
                        "cell": cell["ref"],
                        "detail": f"{sheet_label}!{cell['ref']} holds an error value/token ({cell['value'] or cell['formula']})",
                    })

            rows: dict[int, list[dict[str, Any]]] = {}
            for cell in cells.values():
                rows.setdefault(cell["row"], []).append(cell)
            for row_cells in rows.values():
                row_cells.sort(key=lambda c: c["col_num"])

            header_row_num = min(rows) if rows else 0
            header_cells = rows.get(header_row_num, [])

            def _inspect_total_cell(cell: dict[str, Any], label: str, how: str) -> None:
                key = (sheet_label, cell["ref"])
                if key in checked_total_cells:
                    return
                checked_total_cells.add(key)
                has_formula = bool(cell["formula"])
                numeric = cell["number"] is not None or _num(cell["value"]) is not None
                if not has_formula and numeric and not cell["error"]:
                    static_totals.append({
                        "type": "static_total",
                        "sheet": sheet_label,
                        "cell": cell["ref"],
                        "label": label,
                        "value": _num(cell["value"]),
                        "detail": (
                            f"{sheet_label}!{cell['ref']} is a hardcoded total ({cell['value']}) for "
                            f"{label!r}; use a live formula such as =SUM(...)"
                        ),
                    })
                    total_values.append(float(_num(cell["value"])))
                    totals_map[f"{sheet_label}!{cell['ref']}"] = float(_num(cell["value"]))
                if has_formula:
                    cached = _num(cell["value"])
                    if cached is not None:
                        total_values.append(cached)
                        totals_map[f"{sheet_label}!{cell['ref']}"] = cached
                    ok, detail = _check_sum_formula(cell, cells)
                    if not ok:
                        cached_mismatch.append({
                            "type": "formula_mismatch",
                            "sheet": sheet_label,
                            "cell": cell["ref"],
                            "detail": f"{sheet_label}!{detail}",
                        })

            # Row totals: a row whose first text cell is a total label and other cells are totals.
            for row_num, row_cells in rows.items():
                label_cell = next((c for c in row_cells if _is_total_label(c["text"])), None)
                if label_cell is None:
                    continue
                if not row_cells or label_cell["col_num"] != row_cells[0]["col_num"]:
                    # A total label at the end of a header row is a column total, not a row total.
                    continue
                for cell in row_cells:
                    if cell is label_cell:
                        continue
                    if cell["formula"] or cell["number"] is not None or cell["error"]:
                        _inspect_total_cell(cell, str(label_cell["text"] or "Total"), "row")

            # Column totals: header cells labelled Total; cells below in that column.
            for head in header_cells:
                if not _is_total_label(head["text"]):
                    continue
                label = str(head["text"] or "Total").strip()
                col_num = head["col_num"]
                for row_num in sorted(r for r in rows if r > header_row_num):
                    cell = next((c for c in rows[row_num] if c["col_num"] == col_num), None)
                    if cell is None:
                        continue
                    if cell["formula"] or cell["number"] is not None or cell["error"]:
                        _inspect_total_cell(cell, label, "column")
                # Metric totals: label in first text column, value in total column.
                for row_num in sorted(r for r in rows if r > header_row_num):
                    row_cells = rows[row_num]
                    value_cell = next((c for c in row_cells if c["col_num"] == col_num), None)
                    if value_cell is None:
                        continue
                    value = _num(value_cell["value"])
                    if value is None:
                        continue
                    label_cell = next(
                        (c for c in row_cells
                         if c["col_num"] != col_num and str(c["text"] or "").strip()
                         and not _is_total_label(c["text"])),
                        None,
                    )
                    if label_cell is not None:
                        metric_totals[str(label_cell["text"]).strip()] = value

            # Verify every SUM formula's cached result (not only total-labelled cells).
            for cell in cells.values():
                if not cell["formula"] or not _SUM_RE.search(cell["formula"]):
                    continue
                ok, detail = _check_sum_formula(cell, cells)
                if not ok:
                    entry = {
                        "type": "formula_mismatch",
                        "sheet": sheet_label,
                        "cell": cell["ref"],
                        "detail": f"{sheet_label}!{detail}",
                    }
                    if not any(f["detail"] == entry["detail"] for f in cached_mismatch):
                        cached_mismatch.append(entry)

            for cell in cells.values():
                if cell["formula"] and _ERROR_RE.search(cell["formula"]):
                    detail = f"{sheet_label}!{cell['ref']} formula contains an error token ({cell['formula']})"
                    if not any(f["detail"] == detail for f in formula_issues):
                        formula_issues.append({"type": "formula_error", "sheet": sheet_label, "cell": cell["ref"], "detail": detail})

        checks.append(_chk("sheet_present", not xml_errors, "; ".join(xml_errors[:4]) if xml_errors else f"{len(sheets)} worksheet(s) parsed"))
        checks.append(_chk(
            "static_total", not static_totals,
            "; ".join(f["detail"] for f in static_totals[:4]) if static_totals
            else "all computed totals use live formulas",
            count=len(static_totals),
        ))
        checks.append(_chk(
            "cell_error", not cell_errors and not formula_issues,
            "; ".join([f["detail"] for f in cell_errors[:3]] + [f["detail"] for f in formula_issues[:2]])
            if (cell_errors or formula_issues) else "zero cached error cells",
            count=len(cell_errors) + len(formula_issues),
        ))
        checks.append(_chk(
            "cached_total", not cached_mismatch,
            "; ".join(f["detail"] for f in cached_mismatch[:4]) if cached_mismatch
            else "cached SUM results agree with referenced cells",
            count=len(cached_mismatch),
        ))
        findings.extend(static_totals + cell_errors + formula_issues + cached_mismatch)

        prose_findings = _reconcile_totals(
            metric_totals,
            total_values,
            prose=opts.get("prose") or opts.get("summary_text") or "",
            expected_totals=opts.get("expected_totals") if opts.get("expected_totals") is not None else opts.get("summary"),
        )
        if prose_findings:
            findings.extend(prose_findings)
        checks.append(_chk(
            "prose_totals", not prose_findings,
            "; ".join(f["detail"] for f in prose_findings[:4]) if prose_findings
            else "sheet totals reconcile with prose/expected summary numbers",
            count=len(prose_findings),
        ))
        meta.update({
            "sheets": sheets_meta,
            "totals": totals_map,
            "metric_totals": metric_totals,
            "total_cells": len(checked_total_cells),
        })
    return _result(checks, findings, meta, "xlsx")


# ---------------------------------------------------------------------------
# .docx
# ---------------------------------------------------------------------------
def _docx_visible_text(paragraph: Any) -> str:
    parts: list[str] = []

    def _walk(node: Any, in_del: bool) -> None:
        for child in node:
            lname = _local(child.tag)
            if lname == "del":
                _walk(child, True)
                continue
            if lname == "t" and not in_del:
                parts.append(child.text or "")
            elif lname in ("tab",):
                parts.append("\t")
            elif lname in ("br", "cr"):
                parts.append("\n")
            else:
                _walk(child, in_del)

    _walk(paragraph, False)
    return "".join(parts)


def audit_docx(path: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    opts = dict(spec) if isinstance(spec, dict) else {}
    checks: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"headings": [], "paragraphs": 0, "tables": 0, "track_changes": 0}
    try:
        zf = zipfile.ZipFile(path)
    except Exception as exc:
        checks.append(_chk("zip_open", False, f"cannot open .docx zip: {exc}"))
        return _result(checks, findings, meta, "docx")

    with zf:
        raw = _zip_read(zf, "word/document.xml")
        if raw is None:
            checks.append(_chk("document_xml", False, "word/document.xml is missing"))
            return _result(checks, findings, meta, "docx")
        root, err = _parse_xml(raw)
        if root is None:
            checks.append(_chk("document_xml", False, err))
            return _result(checks, findings, meta, "docx")
        checks.append(_chk("document_xml", True, "word/document.xml parsed"))

        headings: list[str] = []
        paragraph_texts: list[str] = []
        placeholders: list[dict[str, Any]] = []
        for paragraph in root.iter():
            if _local(paragraph.tag) != "p":
                continue
            text = _docx_visible_text(paragraph)
            paragraph_texts.append(text)
            style = ""
            for child in paragraph:
                if _local(child.tag) == "pPr":
                    for sub in child:
                        if _local(sub.tag) == "pStyle":
                            style = _attr_local(sub, "val")
                            break
            if style and re.match(r"^(?:heading\s*\d|title|subtitle|heading)", style.strip(), re.IGNORECASE):
                if text.strip():
                    headings.append(text.strip())
            for match in _PLACEHOLDER_RE.finditer(_strip_code_spans(text)):
                placeholders.append({
                    "type": "placeholder",
                    "match": match.group(0),
                    "detail": f"leftover placeholder {match.group(0)!r} in paragraph {len(paragraph_texts)}",
                })

        required = [str(h).strip() for h in (opts.get("required_headings") or opts.get("headings") or ()) if str(h or "").strip()]
        heading_lowers = [h.lower() for h in headings]
        missing_headings: list[str] = []
        for want in required:
            low = want.lower()
            if not any(low == h or low in h for h in heading_lowers):
                missing_headings.append(want)
        for want in missing_headings:
            findings.append({"type": "missing_heading", "heading": want, "detail": f"required heading {want!r} is missing"})

        table_findings: list[dict[str, Any]] = []
        tables = [el for el in root.iter() if _local(el.tag) == "tbl"]
        for idx, table in enumerate(tables, 1):
            rows = [el for el in table if _local(el.tag) == "tr"]
            row_counts = [len([c for c in row if _local(c.tag) == "tc"]) for row in rows]
            nonzero = [c for c in row_counts if c > 0]
            if len(set(nonzero)) > 1:
                detail = f"table {idx} has ragged rows with cell counts {row_counts}"
                table_findings.append({"type": "unbalanced_table", "table": idx, "counts": row_counts, "detail": detail})
            grid = next((el for el in table if _local(el.tag) == "tblGrid"), None)
            if grid is not None and nonzero and len(set(nonzero)) == 1:
                grid_cols = len([el for el in grid if _local(el.tag) == "gridCol"])
                if grid_cols and grid_cols != nonzero[0]:
                    detail = f"table {idx} row cell count {nonzero[0]} does not match tblGrid ({grid_cols})"
                    table_findings.append({"type": "unbalanced_table", "table": idx, "detail": detail})
        findings.extend(table_findings)

        track_findings: list[dict[str, Any]] = []
        track_elements = [el for el in root.iter() if _local(el.tag) in ("ins", "del")]
        seen_ids: set[str] = set()
        for el in track_elements:
            lname = _local(el.tag)
            track_id = _attr_local(el, "id")
            author = _attr_local(el, "author")
            if not track_id:
                track_findings.append({"type": "invalid_track_change", "detail": f"<w:{lname}> lacks a w:id attribute"})
            elif track_id in seen_ids:
                track_findings.append({"type": "invalid_track_change", "detail": f"duplicate track-change w:id {track_id!r}"})
            else:
                seen_ids.add(track_id)
            if not author.strip():
                track_findings.append({"type": "invalid_track_change", "detail": f"<w:{lname}> lacks a non-empty w:author"})
            if lname == "del":
                bad_runs = [t for t in el.iter() if _local(t.tag) == "t" and (t.text or "").strip()]
                if bad_runs:
                    track_findings.append({
                        "type": "invalid_track_change",
                        "detail": "<w:del> uses <w:t> instead of <w:delText> for deleted text",
                    })
        require_changes = bool(opts.get("require_track_changes") or opts.get("redline"))
        if require_changes and not track_elements:
            track_findings.append({"type": "invalid_track_change", "detail": "redline requested but no <w:ins>/<w:del> elements are present"})
        findings.extend(track_findings)

        checks.append(_chk(
            "required_headings", not missing_headings,
            f"missing headings: {', '.join(missing_headings)}" if missing_headings
            else (f"{len(required)} required heading(s) present" if required else "no required headings specified"),
        ))
        checks.append(_chk(
            "placeholders", not placeholders,
            "; ".join(f["detail"] for f in placeholders[:4]) if placeholders else "zero placeholders",
            count=len(placeholders),
        ))
        checks.append(_chk(
            "balanced_tables", not table_findings,
            "; ".join(f["detail"] for f in table_findings[:4]) if table_findings else f"{len(tables)} table(s) balanced",
            count=len(table_findings),
        ))
        checks.append(_chk(
            "track_changes", not track_findings,
            "; ".join(f["detail"] for f in track_findings[:4]) if track_findings
            else (f"{len(track_elements)} tracked change(s) valid" if track_elements else "no track changes present"),
            count=len(track_findings),
        ))
        meta.update({
            "headings": headings,
            "paragraphs": len(paragraph_texts),
            "tables": len(tables),
            "track_changes": len(track_elements),
        })
    return _result(checks, findings, meta, "docx")


# ---------------------------------------------------------------------------
# .pptx
# ---------------------------------------------------------------------------
def audit_pptx(path: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    opts = dict(spec) if isinstance(spec, dict) else {}
    checks: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"slides": [], "slide_count": 0}
    try:
        zf = zipfile.ZipFile(path)
    except Exception as exc:
        checks.append(_chk("zip_open", False, f"cannot open .pptx zip: {exc}"))
        return _result(checks, findings, meta, "pptx")

    try:
        max_words = int(opts.get("max_words_per_slide") or opts.get("max_words") or DEFAULT_MAX_WORDS_PER_SLIDE)
    except Exception:
        max_words = DEFAULT_MAX_WORDS_PER_SLIDE

    with zf:
        names = zf.namelist()
        slides = sorted(
            (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: int(re.search(r"slide(\d+)", n).group(1)),
        )
        slides_meta: list[dict[str, Any]] = []
        blank_findings: list[dict[str, Any]] = []
        overflow_findings: list[dict[str, Any]] = []
        xml_errors: list[str] = []
        for slide_name in slides:
            raw = _zip_read(zf, slide_name)
            if raw is None:
                xml_errors.append(f"{slide_name} unreadable")
                continue
            root, err = _parse_xml(raw)
            if root is None:
                xml_errors.append(f"{slide_name}: {err}")
                continue
            number = int(re.search(r"slide(\d+)", slide_name).group(1))
            texts = [t.text or "" for t in root.iter() if _local(t.tag) == "t"]
            joined = " ".join(t.strip() for t in texts if str(t).strip())
            words = len([w for w in re.split(r"\s+", joined.strip()) if w])
            paragraphs = [el for el in root.iter() if _local(el.tag) == "p"]
            bullets = 0
            for para in paragraphs:
                has_bullet = False
                for child in para:
                    if _local(child.tag) == "pPr":
                        for sub in child:
                            if _local(sub.tag) in ("buChar", "buAutoNum", "buBlip"):
                                has_bullet = True
                if has_bullet:
                    bullets += 1
            low = re.sub(r"\s+", " ", joined).strip().lower()
            template_only = _is_template_only(low)
            if template_only:
                blank_findings.append({
                    "type": "blank_slide",
                    "slide": number,
                    "detail": f"slide {number} is blank or contains only template placeholder text",
                })
            if words > max_words:
                overflow_findings.append({
                    "type": "slide_overflow",
                    "slide": number,
                    "words": words,
                    "detail": f"slide {number} has {words} words (limit {max_words}) — split or trim it",
                })
            slides_meta.append({
                "number": number,
                "words": words,
                "bullets": bullets,
                "blank": template_only,
                "overflow": words > max_words,
            })
        findings.extend(blank_findings + overflow_findings + [
            {"type": "slide_xml", "detail": e} for e in xml_errors
        ])

        expected: int | None = None
        outline = opts.get("outline")
        if isinstance(outline, (list, tuple)) and outline:
            expected = len(outline)
        elif opts.get("expected_slides") is not None:
            try:
                expected = int(opts.get("expected_slides"))
            except Exception:
                expected = None
        count_ok = (expected is None) or (len(slides) == expected)
        count_detail = (
            f"slide count {len(slides)} matches outline ({expected})" if count_ok and expected is not None
            else (f"slide count {len(slides)} does not match outline ({expected})" if not count_ok
                  else f"{len(slides)} slide(s) present")
        )
        if not slides:
            count_ok = False
            count_detail = "no ppt/slides/slide*.xml parts found"
            findings.append({"type": "slide_count", "detail": count_detail})
        checks.append(_chk("slide_count", count_ok, count_detail, expected=expected, actual=len(slides)))
        checks.append(_chk(
            "blank_slides", not blank_findings,
            "; ".join(f["detail"] for f in blank_findings[:4]) if blank_findings else "zero blank/template slides",
            count=len(blank_findings),
        ))
        checks.append(_chk(
            "slide_density", not overflow_findings,
            "; ".join(f["detail"] for f in overflow_findings[:4]) if overflow_findings
            else f"every slide is within {max_words} words",
            count=len(overflow_findings),
        ))
        if xml_errors:
            checks.append(_chk("slide_xml", False, "; ".join(xml_errors[:4])))
        meta.update({"slides": slides_meta, "slide_count": len(slides)})
    return _result(checks, findings, meta, "pptx")


def _is_template_only(low_text: str) -> bool:
    if not low_text:
        return True
    stripped = low_text
    found_any = False
    for phrase in _PPTX_TEMPLATE_TEXT:
        if phrase in stripped:
            found_any = True
            stripped = stripped.replace(phrase, " ")
    if not found_any:
        return False
    return not re.sub(r"[\s\d.,;:!?\-–—|/]+", "", stripped)


# ---------------------------------------------------------------------------
# .csv
# ---------------------------------------------------------------------------
def audit_csv(path: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    opts = dict(spec) if isinstance(spec, dict) else {}
    checks: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"rows": 0, "columns": 0, "header": []}
    try:
        raw = Path(path).read_bytes()
    except Exception as exc:
        checks.append(_chk("non_empty", False, f"cannot read csv: {exc}"))
        return _result(checks, findings, meta, "csv")
    text = ""
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    rows = [row for row in csv.reader(io.StringIO(text)) if any(str(c).strip() for c in row)]
    if not rows:
        checks.append(_chk("non_empty", False, "csv has no rows"))
        return _result(checks, findings, meta, "csv")
    header = [str(c).strip() for c in rows[0]]
    ragged: list[dict[str, Any]] = []
    for idx, row in enumerate(rows[1:], 2):
        if len(row) != len(header):
            ragged.append({
                "type": "ragged_row",
                "row": idx,
                "detail": f"csv row {idx} has {len(row)} columns, expected {len(header)}",
            })
    duplicates: list[str] = []
    seen_headers: set[str] = set()
    for name in header:
        low = name.lower()
        if name and low in seen_headers and name not in duplicates:
            duplicates.append(name)
        seen_headers.add(low)
    dup_findings = [{"type": "duplicate_header", "detail": f"duplicate csv header {name!r}"} for name in duplicates]
    required = [str(c).strip() for c in (opts.get("required_columns") or opts.get("columns") or ()) if str(c or "").strip()]
    missing_cols = [c for c in required if c.lower() not in {h.lower() for h in header}]
    missing_findings = [{"type": "missing_column", "detail": f"required csv column {c!r} is missing"} for c in missing_cols]
    errors = [
        {"type": "cell_error", "row": idx, "detail": f"csv row {idx} contains error token {tok}"}
        for idx, row in enumerate(rows, 1) for cell in row for tok in ERROR_TOKENS if tok in str(cell)
    ]
    placeholders = [
        {"type": "placeholder", "row": idx, "detail": f"csv row {idx} contains placeholder {m.group(0)!r}"}
        for idx, row in enumerate(rows, 1) for cell in row for m in _PLACEHOLDER_RE.finditer(str(cell))
    ]
    findings.extend(ragged + dup_findings + missing_findings + errors + placeholders)
    checks.append(_chk("non_empty", True, f"{len(rows)} row(s), {len(header)} column(s)"))
    checks.append(_chk(
        "ragged_rows", not ragged,
        "; ".join(f["detail"] for f in ragged[:4]) if ragged else "all rows have the header column count",
        count=len(ragged),
    ))
    checks.append(_chk(
        "duplicate_header", not dup_findings,
        "; ".join(f["detail"] for f in dup_findings[:4]) if dup_findings else "header names are unique",
    ))
    if required:
        checks.append(_chk("required_columns", not missing_findings,
                           "; ".join(f["detail"] for f in missing_findings[:4]) if missing_findings else "all required columns present"))
    checks.append(_chk(
        "cell_error", not errors,
        "; ".join(f["detail"] for f in errors[:4]) if errors else "zero error tokens",
    ))
    checks.append(_chk(
        "placeholders", not placeholders,
        "; ".join(f["detail"] for f in placeholders[:4]) if placeholders else "zero placeholders",
    ))
    meta.update({"rows": len(rows), "columns": len(header), "header": header})
    return _result(checks, findings, meta, "csv")


# ---------------------------------------------------------------------------
# .html
# ---------------------------------------------------------------------------
class _AuditHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, bool]] = []
        self.stack: list[str] = []
        self.unbalanced: list[str] = []
        self.headings: list[str] = []
        self._heading_tag = ""
        self._heading_buf: list[str] = []
        self.title = ""
        self._in_title = False
        self._title_buf: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        self.tags.append((low, True))
        if low == "title":
            self._in_title = True
        if low in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._heading_tag = low
            self._heading_buf = []
        for key, value in attrs:
            if key and key.lower() in ("href", "src") and value:
                self.links.append(value)
        if low in _HTML_VOID:
            return
        if low in _HTML_CORE:
            self.stack.append(low)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag.lower(), False))
        for key, value in attrs:
            if key and key.lower() in ("href", "src") and value:
                self.links.append(value)

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        self.tags.append((low, False))
        if low == "title":
            self._in_title = False
            self.title = "".join(self._title_buf).strip()
        if low == self._heading_tag:
            text = " ".join("".join(self._heading_buf).split()).strip()
            if text:
                self.headings.append(text)
            self._heading_tag = ""
        if low in _HTML_VOID:
            return
        if low in _HTML_CORE:
            if low in self.stack:
                while self.stack and self.stack[-1] != low:
                    popped = self.stack.pop()
                    if popped not in _HTML_IMPLICIT:
                        self.unbalanced.append(f"<{popped}> implicitly closed by </{low}>")
                if self.stack:
                    self.stack.pop()
            else:
                if low not in _HTML_IMPLICIT:
                    self.unbalanced.append(f"stray </{low}> without an opening tag")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_buf.append(data)
        if self._heading_tag:
            self._heading_buf.append(data)
        self.text_parts.append(data)


def audit_html(path: str, spec: dict[str, Any] | None = None, *, root: str = "") -> dict[str, Any]:
    opts = dict(spec) if isinstance(spec, dict) else {}
    checks: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"headings": [], "title": "", "tags": 0}
    try:
        raw = Path(path).read_bytes()
    except Exception as exc:
        checks.append(_chk("parse", False, f"cannot read html: {exc}"))
        return _result(checks, findings, meta, "html")
    text = ""
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    parser = _AuditHtmlParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception as exc:
        checks.append(_chk("parse", False, f"html parse failed: {exc}"))
        return _result(checks, findings, meta, "html")
    if parser.stack:
        for unclosed in parser.stack:
            if unclosed not in _HTML_IMPLICIT:
                parser.unbalanced.append(f"unclosed <{unclosed}>")
    parse_findings = [{"type": "unbalanced_html", "detail": d} for d in parser.unbalanced]
    findings.extend(parse_findings)

    plain_text = " ".join("".join(parser.text_parts).split())
    placeholder_findings = [
        {"type": "placeholder", "match": m.group(0), "detail": f"leftover placeholder {m.group(0)!r} in html"}
        for m in _PLACEHOLDER_RE.finditer(_strip_code_spans(text, html=True))
    ]
    findings.extend(placeholder_findings)

    required = [str(h).strip() for h in (opts.get("required_headings") or opts.get("headings") or ()) if str(h or "").strip()]
    missing_headings = [
        h for h in required
        if not any(h.lower() == x.lower() or h.lower() in x.lower() for x in parser.headings)
    ]
    for want in missing_headings:
        findings.append({"type": "missing_heading", "detail": f"required html heading {want!r} is missing"})

    broken_assets: list[dict[str, Any]] = []
    base_dir = Path(path).resolve().parent
    for link in parser.links:
        value = str(link or "").strip()
        if not value or value.lower().startswith(_SKIP_LINK_PREFIXES):
            continue
        target = value.split("#", 1)[0].split("?", 1)[0]
        if not target:
            continue
        candidate = Path(target) if Path(target).is_absolute() else base_dir / target
        if not candidate.exists():
            broken_assets.append({
                "type": "broken_asset",
                "target": value,
                "detail": f"local asset/link {value!r} does not exist",
            })
    findings.extend(broken_assets)

    checks.append(_chk("parse", not parse_findings,
                       "; ".join(f["detail"] for f in parse_findings[:4]) if parse_findings else "core tags balanced"))
    checks.append(_chk("title", bool(parser.title),
                       f"title: {parser.title}" if parser.title else "missing <title>"))
    checks.append(_chk("non_empty", bool(plain_text), f"{len(plain_text.split())} word(s)" if plain_text else "html has no text"))
    checks.append(_chk(
        "required_headings", not missing_headings,
        f"missing headings: {', '.join(missing_headings)}" if missing_headings
        else (f"{len(required)} required heading(s) present" if required else "no required headings specified"),
    ))
    checks.append(_chk(
        "placeholders", not placeholder_findings,
        "; ".join(f["detail"] for f in placeholder_findings[:4]) if placeholder_findings else "zero placeholders",
        count=len(placeholder_findings),
    ))
    checks.append(_chk(
        "relative_assets", not broken_assets,
        "; ".join(f["detail"] for f in broken_assets[:4]) if broken_assets else "local relative assets exist",
        count=len(broken_assets),
    ))
    meta.update({"headings": parser.headings, "title": parser.title, "tags": len(parser.tags)})
    return _result(checks, findings, meta, "html")


# ---------------------------------------------------------------------------
# dispatcher
# ---------------------------------------------------------------------------
def _result(checks: list[dict[str, Any]], findings: list[dict[str, Any]], meta: dict[str, Any], kind: str) -> dict[str, Any]:
    failures: list[str] = []
    for check in checks:
        if not check.get("ok"):
            detail = str(check.get("detail") or "")
            failures.append(f"{check.get('check')}: {detail}" if detail else str(check.get("check")))
    return {
        "ok": not failures,
        "kind": kind,
        "supported": True,
        "checks": checks,
        "failures": failures,
        "findings": findings,
        "meta": meta,
    }


def audit_file(
    path: Any,
    *,
    kind: str = "",
    spec: dict[str, Any] | None = None,
    prose: Any = None,
    root: Any = "",
) -> dict[str, Any]:
    """Audit one document/office file; never raises and never imports 3rd-party libs."""
    raw_path = str(path or "").strip()
    opts = dict(spec) if isinstance(spec, dict) else {}
    if prose is not None and "prose" not in opts:
        opts["prose"] = prose
    file_kind = str(kind or "").strip().lower() or kind_for_path(raw_path)
    if not raw_path:
        return {
            "ok": False, "kind": "", "supported": False, "path": raw_path,
            "checks": [_chk("exists", False, "no path given")],
            "failures": ["exists: no path given"], "findings": [], "meta": {},
        }
    target = Path(raw_path)
    if not file_kind or file_kind not in ("xlsx", "docx", "pptx", "csv", "html"):
        return {
            "ok": False, "kind": file_kind, "supported": False, "path": raw_path,
            "checks": [_chk("supported", False, f"unsupported document type for {raw_path!r}")],
            "failures": [f"supported: unsupported document type for {raw_path!r}"],
            "findings": [], "meta": {},
        }
    try:
        if not target.is_file():
            detail = f"file not found: {raw_path}"
            return {
                "ok": False, "kind": file_kind, "supported": True, "path": raw_path,
                "checks": [_chk("exists", False, detail)],
                "failures": [f"exists: {detail}"], "findings": [], "meta": {},
            }
        if file_kind == "xlsx":
            result = audit_xlsx(str(target), opts)
        elif file_kind == "docx":
            result = audit_docx(str(target), opts)
        elif file_kind == "pptx":
            result = audit_pptx(str(target), opts)
        elif file_kind == "csv":
            result = audit_csv(str(target), opts)
        else:
            result = audit_html(str(target), opts, root=root)
    except Exception as exc:  # pragma: no cover - defensive
        detail = f"auditor crashed: {exc}"
        return {
            "ok": False, "kind": file_kind, "supported": True, "path": raw_path,
            "checks": [_chk("audit_error", False, detail)],
            "failures": [f"audit_error: {detail}"], "findings": [], "meta": {},
        }
    result["path"] = raw_path
    result.setdefault("supported", True)
    return result


def audit_paths(paths: Iterable[Any], *, spec: dict[str, Any] | None = None, root: Any = "") -> dict[str, Any]:
    """Audit several files; returns per-file results plus an aggregate verdict."""
    results: list[dict[str, Any]] = []
    for raw in paths or ():
        if not str(raw or "").strip():
            continue
        results.append(audit_file(raw, spec=spec, root=root))
    failures = [f"{r.get('path')}: {msg}" for r in results for msg in r.get("failures") or []]
    return {
        "ok": bool(results) and not failures,
        "results": results,
        "files": len(results),
        "failures": failures,
    }


def audit_summary(result: dict[str, Any]) -> str:
    """One-line summary for oracle details."""
    if not isinstance(result, dict):
        return ""
    kind = result.get("kind") or "file"
    if result.get("ok"):
        return f"{kind} audit passed ({len(result.get('checks') or [])} checks)"
    failures = result.get("failures") or []
    return f"{kind} audit failed: " + "; ".join(str(f) for f in failures[:3])


__all__ = [
    "SUPPORTED_EXTENSIONS",
    "DEFAULT_MAX_WORDS_PER_SLIDE",
    "ERROR_TOKENS",
    "kind_for_path",
    "audit_file",
    "audit_paths",
    "audit_xlsx",
    "audit_docx",
    "audit_pptx",
    "audit_csv",
    "audit_html",
    "audit_summary",
]

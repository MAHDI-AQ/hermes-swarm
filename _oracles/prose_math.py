"""Prose arithmetic auditor (Wave 28.11).

Prose quietly lies about math: ``"Housing is 60% of spend and operations is 48%,
totaling 108% of the budget"`` is a real defect that markdown linting and table
checks do not see.  This module verifies, in pure Python:

* explicit arithmetic chains embedded in prose (``12 + 30 = 42``);
* percentage compositions (parts summing past 100%, or disagreeing with a stated
  total) in sentences and bullet blocks.

Fenced code blocks are ignored.  Never raises.
"""

from __future__ import annotations

import ast
import re
from typing import Any

_FENCE_RE = re.compile(r"(^```.*?^```\s*$|^~~~.*?^~~~\s*$)", re.MULTILINE | re.DOTALL)
_INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)
_ISO_DATE_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\b"
)
_SLASH_DATE_RE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b")
_YEAR_RANGE_RE = re.compile(r"\b(?:19|20)\d{2}\s*[-–—]\s*(?:19|20)\d{2}\b")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(\[])|(?:\r?\n)+")
_WORD_OP_RE = re.compile(r"\bplus\b", re.IGNORECASE)
_EQ_RE = re.compile(
    r"(?<![\w.])(?P<lhs>\d[\d,]*(?:\.\d+)?\s*%?(?:\s*[+\-*/x×÷]\s*\d[\d,]*(?:\.\d+)?\s*%?)+)"
    r"\s*(?:=|equals?|is|totals?|makes?|gives?)\s*"
    r"(?P<rhs>\d[\d,]*(?:\.\d+)?)\s*(?P<rhs_pct>%?)(?![A-Za-z0-9_:/]|(?:\.\d))",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"\d[\d,]*(?:\.\d+)?|[+\-*/()]")
_PCT_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*%")
_STRONG_CUE_RE = re.compile(
    r"\b(?:make\s+up|makes\s+up|making\s+up|makeup|"
    r"compris(?:e|es|ed|ing)|consist(?:s|ed|ing)?\s+of|breakdown|split|allocation|"
    r"of\s+the\s+budget|of\s+budget|of\s+spend|of\s+spending|"
    r"of\s+revenue|of\s+the\s+pie)\b",
    re.IGNORECASE,
)
_PARTITION_SEP_RE = re.compile(r",|\band\b|;", re.IGNORECASE)
_STATED_TOTAL_RE = re.compile(
    r"(?:totals?|totaling|totalled|sums?\s+to|summed|altogether|which\s+is)\s*$",
    re.IGNORECASE,
)
_ARROW_RE = re.compile(r"->|→")
_PCT_EQ_OR_ARROW_RE = re.compile(
    r"(?:->|→)|\d\s*%?\s*(?:[-*×/÷=])\s*\d|\b(?:equals?)\b",
    re.IGNORECASE,
)
_PCT_TOL = 0.05
_MAX_ABS_TOL = 0.005


def _strip_fences(text: str) -> str:
    """Strip fenced code blocks and inline backtick spans while preserving line layout."""
    out = _FENCE_RE.sub("", text or "")
    out = _INLINE_CODE_RE.sub(" ", out)
    return out


def _mask_dates(text: str) -> str:
    """Replace ISO dates, slash dates, and year ranges so dashes/slashes aren't read as math."""
    out = _ISO_DATE_RE.sub(" ", text or "")
    out = _SLASH_DATE_RE.sub(" ", out)
    out = _YEAR_RANGE_RE.sub(" ", out)
    return out


def _to_number(token: str) -> float:
    return float(str(token).replace(",", "").replace("%", "").strip())


def _safe_eval(expression: str) -> float | None:
    """Evaluate a numbers/operators expression without ``eval``."""
    cleaned = expression.replace("×", "*").replace("x", "*").replace("÷", "/")
    tokens = _TOKEN_RE.findall(cleaned)
    if not tokens:
        return None
    # Reject anything that could not be fully tokenized (letters, brackets).
    leftover = _TOKEN_RE.sub("", cleaned)
    if leftover.strip():
        return None
    rebuilt = " ".join(
        str(_to_number(tok)) if re.fullmatch(r"\d[\d,]*(?:\.\d+)?", tok) else tok
        for tok in tokens
    )
    try:
        tree = ast.parse(rebuilt, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = _eval(node.operand)
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            left, right = _eval(node.left), _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if right == 0:
                raise ZeroDivisionError("division by zero in prose arithmetic")
            return left / right
        raise ValueError("unsupported expression")

    try:
        return float(_eval(tree))
    except Exception:
        return None


def _normalize_word_ops(sentence: str) -> str:
    out = _WORD_OP_RE.sub("+", sentence)
    out = re.sub(r"\bminus\b", "-", out, flags=re.IGNORECASE)
    out = re.sub(r"\b(?:times|multiplied\s+by)\b", "*", out, flags=re.IGNORECASE)
    out = re.sub(r"\bdivided\s+by\b", "/", out, flags=re.IGNORECASE)
    return out


_TEMPORAL_COMPARE_RE = re.compile(
    r"\b(?:from\s+\d[\d.,]*\s*%|to\s+\d[\d.,]*\s*%|"
    r"grew\s+(?:from|by|to)|rose(?:\s+(?:from|by|to))?|fell(?:\s+(?:from|by|to))?|"
    r"dropped|drop(?:s|ping)?|declin\w*|reduc\w*|"
    r"increased\s+(?:from|by|to)|decreased\s+(?:from|by|to)|"
    r"up\s+from|down\s+from|compared\s+(?:to|with)|"
    r"vs\.?|versus|across|(?:19|20)\d{2}|"
    r"target|baseline|cap|limit|peak|average|overlap\w*|"
    r"q[1-4]|yoy|mom|year[- ]over[- ]year|month[- ]over[- ]month)\b",
    re.IGNORECASE,
)


def _has_temporal_or_compare(text: str) -> bool:
    return bool(_TEMPORAL_COMPARE_RE.search(text) or _ARROW_RE.search(text))


def _sentence_equations(sentence: str) -> list[dict[str, Any]]:
    normalized = _normalize_word_ops(_mask_dates(sentence))
    findings: list[dict[str, Any]] = []
    for match in _EQ_RE.finditer(normalized):
        lhs = match.group("lhs")
        rhs_raw = match.group("rhs")
        rhs_pct = bool(match.group("rhs_pct"))
        lhs_has_pct = "%" in lhs
        if lhs_has_pct and not rhs_pct:
            # Convert percentage tokens on LHS to fractions (e.g. ``50% * 2 = 1``).
            expr = re.sub(r"(\d[\d,]*(?:\.\d+)?)\s*%", lambda m: f"({_to_number(m.group(1))} / 100.0)", lhs)
        else:
            expr = re.sub(r"\s*%", "", lhs)
        expected = _to_number(rhs_raw)
        got = _safe_eval(expr)
        if got is None:
            continue
        tol = max(_MAX_ABS_TOL, abs(expected) * 1e-3)
        if abs(got - expected) > tol:
            findings.append({
                "kind": "equation",
                "sentence": sentence.strip(),
                "expression": f"{lhs.strip()} = {rhs_raw}{match.group('rhs_pct') or ''}",
                "expected": expected,
                "got": round(got, 6),
                "message": (
                    f"arithmetic error: {lhs.strip()} evaluates to {round(got, 6):g}, "
                    f"not {expected:g}"
                ),
            })
    return findings


def _percentage_findings(sentence: str) -> list[dict[str, Any]]:
    if _has_temporal_or_compare(sentence) or _PCT_EQ_OR_ARROW_RE.search(sentence):
        return []
    pcts = [(m.start(), m.end(), _to_number(m.group(1))) for m in _PCT_RE.finditer(sentence)]
    if len(pcts) < 2:
        return []
    findings: list[dict[str, Any]] = []
    last_start, _last_end, last_value = pcts[-1]
    before_last = sentence[:last_start]
    stated_total = bool(_STATED_TOTAL_RE.search(before_last))
    strong_cue = bool(_STRONG_CUE_RE.search(sentence))
    if not strong_cue and not stated_total:
        return []

    if stated_total:
        parts = [v for _, _, v in pcts[:-1]]
        parts_sum = round(sum(parts), 6)
        if abs(parts_sum - last_value) > _PCT_TOL:
            findings.append({
                "kind": "percentage_total_mismatch",
                "sentence": sentence.strip(),
                "expected": parts_sum,
                "got": last_value,
                "message": (
                    f"percentage parts sum to {parts_sum:g}% but the stated total is {last_value:g}%"
                ),
            })
        if last_value > 100 + _PCT_TOL:
            findings.append({
                "kind": "percentage_sum",
                "sentence": sentence.strip(),
                "expected": 100.0,
                "got": last_value,
                "message": (
                    f"percentage shares total {last_value:g}% (must be 100% for a whole)"
                ),
            })
        return findings

    if strong_cue and _PARTITION_SEP_RE.search(sentence):
        total = round(sum(v for _, _, v in pcts), 6)
        if total > 100 + _PCT_TOL:
            findings.append({
                "kind": "percentage_sum",
                "sentence": sentence.strip(),
                "expected": 100.0,
                "got": total,
                "message": f"percentage shares sum to {total:g}% (must be 100% for a whole)",
            })
    return findings


_BULLET_LINE_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
_LABEL_PCT_ROW_RE = re.compile(r"^[^:\n]{1,40}:\s*\d[\d,]*(?:\.\d+)?\s*%\s*$")
_LIST_TOTAL_LINE_RE = re.compile(
    r"^(?:[-*+]|\d+[.)])?\s*\*{0,2}(?:total|sum)\*{0,2}\s*[:=]?\s*\*{0,2}\d[\d,]*(?:\.\d+)?\s*%",
    re.IGNORECASE,
)


def _list_block_findings(text: str) -> list[dict[str, Any]]:
    """Catch bullet/list breakdowns followed by a ``Total: N%`` line."""
    findings: list[dict[str, Any]] = []
    block: list[tuple[int, float]] = []
    for line_no, raw in enumerate(str(text or "").splitlines(), 1):
        line = raw.strip()
        if not line:
            block = []
            continue
        is_bullet = bool(_BULLET_LINE_RE.match(line))
        is_label_row = bool(_LABEL_PCT_ROW_RE.match(line))
        pcts = [_to_number(m.group(1)) for m in _PCT_RE.finditer(line)]
        if not pcts:
            # A non-percentage heading/paragraph breaks the block.
            if not is_bullet:
                block = []
            continue
        if _has_temporal_or_compare(line) or _PCT_EQ_OR_ARROW_RE.search(line):
            block = []
            continue
        is_total_line = bool(_LIST_TOTAL_LINE_RE.match(line))
        if is_total_line and len(pcts) == 1 and len(block) >= 2:
            stated = pcts[0]
            parts_sum = round(sum(v for _, v in block), 6)
            if abs(parts_sum - stated) > _PCT_TOL:
                findings.append({
                    "kind": "percentage_total_mismatch",
                    "line": line_no,
                    "sentence": line,
                    "expected": parts_sum,
                    "got": stated,
                    "message": (
                        f"list percentages sum to {parts_sum:g}% but the total line says {stated:g}%"
                    ),
                })
            if stated > 100 + _PCT_TOL:
                findings.append({
                    "kind": "percentage_sum",
                    "line": line_no,
                    "sentence": line,
                    "expected": 100.0,
                    "got": stated,
                    "message": f"percentage shares total {stated:g}% (must be 100% for a whole)",
                })
            block = []
        elif is_total_line:
            block = []
            continue
        elif (is_bullet or is_label_row) and len(pcts) == 1:
            block.append((line_no, pcts[0]))
        else:
            block = []
    return findings


def check_prose(text: Any) -> dict[str, Any]:
    """Audit all embedded arithmetic in prose; returns findings + counts."""
    try:
        source = str(text or "")
        cleaned = _strip_fences(source)
        equations = 0
        pct_checks = 0
        findings: list[dict[str, Any]] = []
        seen_messages: set[str] = set()

        for raw_sentence in _SENTENCE_SPLIT_RE.split(cleaned):
            sentence = raw_sentence.strip()
            if not sentence:
                continue
            eq_before = equations
            for finding in _sentence_equations(sentence):
                equations += 1
                msg = finding["message"]
                if msg not in seen_messages:
                    seen_messages.add(msg)
                    findings.append(finding)
            if equations == eq_before:
                pass
            if len(_PCT_RE.findall(sentence)) >= 2:
                pct_checks += 1
                for finding in _percentage_findings(sentence):
                    msg = finding["message"]
                    if msg not in seen_messages:
                        seen_messages.add(msg)
                        findings.append(finding)

        for finding in _list_block_findings(cleaned):
            msg = finding["message"]
            if msg not in seen_messages:
                seen_messages.add(msg)
                findings.append(finding)

        findings.sort(key=lambda f: (str(f.get("sentence") or ""), f.get("kind") or ""))
        return {
            "ok": not findings,
            "checked": {"equations": equations, "percentage_sentences": pct_checks},
            "findings": findings,
            "count": len(findings),
            "summary": "no prose arithmetic errors" if not findings else "; ".join(f["message"] for f in findings[:3]),
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "ok": False,
            "error": f"prose math check failed: {exc}",
            "checked": {"equations": 0, "percentage_sentences": 0},
            "findings": [],
            "count": 0,
            "summary": f"prose math check failed: {exc}",
        }


def format_findings(result: dict[str, Any]) -> list[str]:
    """Human-readable failure lines for an oracle check payload."""
    return [str(f.get("message") or "") for f in (result or {}).get("findings") or [] if str(f.get("message") or "").strip()]


__all__ = ["check_prose", "format_findings"]

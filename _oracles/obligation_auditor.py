"""Wave 29.4 — Source-Obligation Adversarial Verifier & Architectural Cohesion auditor.

The Wave 29.4 verifier stops re-running a builder's happy-path tests and instead
falsifies the exact edge obligations stated in the pinned source spec/prompt:

* precedence / ordering rules (``check A before validating B``);
* initialization, runtime & storage invariants (SQLite pragmas, env defaults,
  signal / graceful shutdown);
* negative constraints & security / output escaping (``never emit X``, raw HTML
  interpolation);
* concurrency & idempotency under contention (real concurrent file/SQLite
  writers when shared state exists);
* quantitative, citation & completeness rules (README / CLI operability).

Everything here is stdlib-only and fail-safe: public entry points return plain
dicts and never raise.  Probes run inside the candidate worktree passed by the
caller (never the primary checkout); ad-hoc probe workers are written to a
temporary directory and removed afterward.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any, Iterable

OBLIGATION_CLASSES: dict[str, str] = {
    "ordering": "Precedence & Ordering Rules",
    "init_runtime_storage": "Initialization, Runtime & Storage Invariants",
    "negative_constraints": "Negative Constraints & Security/Output Escaping",
    "concurrency": "Concurrency & Idempotency Under Contention",
    "quantitative_completeness": "Quantitative, Citation & Completeness Rules",
}

#: Backwards-friendly label tuple used by packets/tests.
OBLIGATION_CLASS_LABELS: tuple[str, ...] = tuple(OBLIGATION_CLASSES.values())

#: Wave 30.1B — generic multi-violation error-precedence rule for the obligation checklist.
#: No task/benchmark-specific keywords: it describes any spec that fixes an error order.
MULTI_VIOLATION_PRECEDENCE_GUIDANCE = (
    "Multi-Violation Error Precedence: when an input violates two rules at once "
    "(for example an aggregate/record limit is exceeded AND an earlier record is malformed), "
    "verify the implementation checks conditions in the exact sequential/precedence order stated "
    "by the spec rather than pre-scanning a later condition out of order; the error for the first "
    "violated rule in input order must win."
)

#: The complete obligation checklist (one entry per falsification class plus precedence guidance).
OBLIGATION_CHECKLIST: tuple[str, ...] = (
    "Precedence & Ordering Rules: verify every required check executes in the exact order stated by the spec.",
    "Initialization, Runtime & Storage Invariants: verify pragmas, startup, signal shutdown and storage defaults.",
    "Negative Constraints & Security/Output Escaping: verify forbidden outputs are never emitted and escaping is real.",
    "Concurrency & Idempotency Under Contention: verify atomic, idempotent behavior with real concurrent writers.",
    "Quantitative, Citation & Completeness Rules: verify totals, required sections and runnable CLI/README commands.",
    MULTI_VIOLATION_PRECEDENCE_GUIDANCE,
)

#: Clause cue for obligations that fix an error precedence across simultaneous violations.
_MULTI_VIOLATION_CLAUSE_RE = re.compile(
    r"\b(?:violat(?:es?|ing|ions?)\s+(?:two|both|multiple|more\s+than\s+one)\b|"
    r"(?:two|both|multiple)\s+(?:rules|conditions|errors|violations?)\s+(?:at\s+once|together)|"
    r"two\s+rules\s+at\s+once|multiple\s+violations?|more\s+than\s+one\s+rule|"
    r"earliest\s+(?:violation|error|failure)|first\s+violation|"
    r"sequential(?:ly)?\s+(?:order|scan)|input\s+order|pre-?scan(?:ning)?|"
    r"precedence\s+order|exact\s+(?:sequential|precedence)\s+order)\b",
    re.I,
)

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        "coverage",
        ".swarm",
        ".idea",
        ".vscode",
    }
)
_SOURCE_EXTS = frozenset(
    {
        ".py",
        ".js",
        ".mjs",
        ".cjs",
        ".jsx",
        ".ts",
        ".tsx",
        ".go",
        ".java",
        ".rb",
        ".php",
        ".sh",
        ".sql",
        ".html",
        ".htm",
        ".xml",
        ".yaml",
        ".yml",
        ".json",
    }
)
_CODE_EXTS = frozenset({".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".go", ".java", ".rb", ".php", ".sh", ".sql"})

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "into", "must", "should", "shall",
        "never", "always", "before", "after", "first", "then", "when", "while", "every", "each",
        "any", "all", "are", "is", "be", "to", "of", "on", "in", "an", "a", "or", "not", "no",
        "if", "it", "its", "their", "there", "than", "as", "at", "by", "only", "also", "using",
        "use", "make", "sure", "return", "returns", "check", "checked", "checking", "validate",
        "validating", "validation", "verify", "verifying", "reject", "rejecting", "ensure",
        "emit", "emitting", "contain", "contains", "string", "substring", "raw", "unescaped",
        "user", "text", "value", "values", "data", "field", "fields", "rules", "rule",
        "requirement", "requirements", "system", "may", "can", "will", "been", "being", "has",
        "have", "had", "does", "do", "did", "which", "who", "what", "where", "why", "how",
        "such", "but", "so", "because", "given", "both", "same", "time", "within", "during",
        "upon", "per", "via", "each", "other", "more", "less", "least", "most", "new", "old",
    }
)

# ---------------------------------------------------------------------------
# obligation extraction
# ---------------------------------------------------------------------------

_CLASS_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "ordering": (
        re.compile(r"\bbefore\b", re.I),
        re.compile(r"\bafter\b", re.I),
        re.compile(r"\bprior\s+to\b", re.I),
        re.compile(r"\bprecedence\b|\bprecede[sd]?\b", re.I),
        re.compile(r"\bfirst\b.*\b(?:then|next|after)\b", re.I),
        re.compile(r"\b(?:must|should|shall|always)\s+be\s+(?:checked|validated|verified|evaluated|run|performed)\s+before\b", re.I),
        re.compile(r"\b(?:violates?|breaks?)\s+(?:two|both|multiple)\b|\b(?:two|both)\s+(?:rules|conditions|errors)\s+at\s+once\b", re.I),
        re.compile(r"\b(?:earliest|first)\s+(?:violation|error|failure)\b|\bpre-?scan(?:ning)?\b", re.I),
        re.compile(r"\b(?:sequential(?:ly)?|input)\s+order\b|\bexact\s+(?:sequential|precedence)\s+order\b", re.I),
    ),
    "init_runtime_storage": (
        re.compile(r"\bPRAGMA\b|\bforeign_keys?\b|\bjournal_mode\b|\bWAL\b", re.I),
        re.compile(r"\b(?:initialize|initialise|initialization|initialisation|startup)\b", re.I),
        re.compile(r"\bSIGTERM\b|\bSIGINT\b|\bsignal\s+handler\b|\bgraceful(?:ly)?\b|\bshut\s*down\b|\bshutdown\b", re.I),
        re.compile(r"\b(?:env(?:ironment)?\s+defaults?|defaults?\s+to|transaction\s+isolation|isolation\s+level|rollback|commit|flush(?:ed)?\s+pending)\b", re.I),
        re.compile(r"\b(?:database|db|schema)\s+(?:init|initialization|setup|migration)\b|\binit\s+(?:the\s+)?(?:db|database|schema)\b", re.I),
    ),
    "negative_constraints": (
        re.compile(r"\bnever\b", re.I),
        re.compile(r"\bmust\s+not\b|\bmust\s+never\b|\bshall\s+not\b", re.I),
        re.compile(r"\bforbid(?:den|s|e)?\b|\bdisallow(?:ed)?\b", re.I),
        re.compile(r"\breject(?:s|ed|ing)?\b|\bdeny\b|\brefuse\b", re.I),
        re.compile(r"\bescap(?:e|ed|ing)\b|\bsanitiz(?:e|ed|ing|ation)\b|\bredact(?:ed|ing|ion)?\b", re.I),
        re.compile(r"\braw\b|\bunescaped\b|\bforbidden\b", re.I),
        re.compile(r"\btenant\s+isolation\b|\bisolat(?:e|ed|ion)\b.*\btenant\b|\bno\s+.*\ballowed\b", re.I),
        re.compile(r"\bemit\b.*\b(?:substring|token|marker|http://|https://|src=|<script)\b", re.I),
    ),
    "concurrency": (
        re.compile(r"\bconcurren(?:t|tly|cy)\b|\bparallel(?:ly)?\b|\bsimultaneous(?:ly)?\b", re.I),
        re.compile(r"\brace(?:\s+condition)?\b|\bcontention\b|\bmulti[- ]?writer\b", re.I),
        re.compile(r"\batomic(?:ally|ity)?\b|\bserializ(?:e|ed|ation)\b|\block(?:ing|ed|s)?\b", re.I),
        re.compile(r"\bidempoten(?:t|cy)\b|\bexactly\s+once\b|\bduplicate\s+(?:key|keys|write|writes|row|rows)\b", re.I),
        re.compile(r"\bunique\s+(?:key|keys|constraint|index)\b|\blost\s+updates?\b", re.I),
    ),
    "quantitative_completeness": (
        re.compile(r"\b(?:total|sum|subtotal)\b.*\b(?:equal|equals|match(?:es)?|agree|reconcile|sum)\b", re.I),
        re.compile(r"\b(?:equal|equals|match(?:es)?|agree)\b.*\b(?:total|sum|prose|table)\b", re.I),
        re.compile(r"\bprose\b.*\b(?:table|number|total|math)\b|\btable\b.*\bprose\b", re.I),
        re.compile(r"\bmust\s+include\b|\brequired\s+(?:section|sections|flag|flags|field|fields|cli|column|columns|heading|headings)\b", re.I),
        re.compile(r"\bevery\s+(?:required|section|flag|field|item|row)\b|\ball\s+(?:required\s+)?sections\b", re.I),
        re.compile(r"\bCLI\b|\bREADME\b|\bcitation(?:s)?\b|\bfootnote(?:s)?\b|\bchecklist\b", re.I),
        re.compile(r"\b\d+(?:\.\d+)?\s*%"),
    ),
}


def _norm_clause(text: Any, limit: int = 800) -> str:
    cleaned = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+|#{1,6}\s+)", "", str(text or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit]


def _significant_terms(text: Any, *, limit: int = 12) -> list[str]:
    terms: list[str] = []
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9_./-]{2,}", str(text or "")):
        low = tok.strip(".-_/").lower()
        if len(low) < 3 or low in _STOPWORDS:
            continue
        if low not in terms:
            terms.append(low)
        if len(terms) >= limit:
            break
    return terms


def _split_clauses(source_text: Any) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    text = str(source_text or "")
    for idx, raw in enumerate(text.splitlines(), 1):
        line = _norm_clause(raw)
        if len(line) < 8:
            continue
        # Split long bullet lines into sentences while keeping the source line.
        sentences = [
            s.strip()
            for s in re.split(r"(?<=[.!?])\s+(?=[A-Z`\"'])|;\s+(?=[A-Za-z`\"'])", line)
            if s.strip()
        ]
        for sent in sentences or [line]:
            if len(sent) >= 8:
                out.append((idx, sent))
    return out


def extract_obligations(source_text: Any, *, source_name: str = "spec") -> list[dict[str, Any]]:
    """Extract high-risk obligation records from pinned prose/spec text.

    Each item has ``id``, ``class``, ``label``, ``clause``, ``source``, ``line``
    and ``keywords``.  A single sentence that states two classes yields one
    record per class so each probe can target its own rule.
    """
    try:
        src_name = str(source_name or "spec")
        text = source_text
        if isinstance(source_text, (list, tuple)):
            text = "\n".join(str(x) for x in source_text)
        if isinstance(source_text, Path):
            path = source_text
            src_name = path.name
            text = path.read_text(encoding="utf-8", errors="replace")[:400_000]
        elif isinstance(source_text, str) and "\n" not in source_text and 0 < len(source_text.strip()) < 320:
            maybe = Path(source_text.strip())
            try:
                if maybe.is_file():
                    src_name = maybe.name
                    text = maybe.read_text(encoding="utf-8", errors="replace")[:400_000]
            except OSError:
                pass
        obligations: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for line_no, clause in _split_clauses(text):
            for cls, patterns in _CLASS_PATTERNS.items():
                if not any(pat.search(clause) for pat in patterns):
                    continue
                key = (cls, clause.lower())
                if key in seen:
                    continue
                seen.add(key)
                obligations.append(
                    {
                        "id": f"OB-{len(obligations) + 1:03d}",
                        "class": cls,
                        "label": OBLIGATION_CLASSES[cls],
                        "clause": clause,
                        "source": src_name,
                        "line": line_no,
                        "keywords": _significant_terms(clause),
                    }
                )
        return obligations
    except Exception:
        return []


# ---------------------------------------------------------------------------
# candidate/worktree helpers
# ---------------------------------------------------------------------------

def _is_test_path(rel: str) -> bool:
    low = rel.replace("\\", "/").lower()
    parts = low.split("/")
    name = parts[-1]
    if any(p in ("tests", "test", "__tests__", "spec", "specs") for p in parts[:-1]):
        return True
    return bool(
        name.startswith("test_")
        or name.endswith(("_test.py", ".test.js", ".test.mjs", ".spec.js", ".spec.ts", "_test.go"))
        or name in ("conftest.py",)
    )


def _iter_files(root: Path, *, exts: frozenset[str] | None = None, include_tests: bool = False) -> list[Path]:
    out: list[Path] = []
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            try:
                rel = p.relative_to(root).as_posix()
            except ValueError:
                continue
            if not include_tests and _is_test_path(rel):
                continue
            if exts is not None and p.suffix.lower() not in exts:
                continue
            try:
                if p.stat().st_size > 600_000:
                    continue
            except OSError:
                continue
            out.append(p)
    return out


def _read(path: Path, limit: int = 250_000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _finding(
    cls: str,
    obligation: dict[str, Any] | None,
    rel_file: str,
    line: int,
    detail: str,
    *,
    probe: str = "",
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ob = obligation or {}
    clause = str(ob.get("clause") or "")
    src = str(ob.get("source") or "spec")
    src_line = int(ob.get("line") or 0)
    item: dict[str, Any] = {
        "class": cls,
        "obligation_id": str(ob.get("id") or ""),
        "source": src,
        "source_line": src_line,
        "source_clause": clause,
        "file": rel_file,
        "line": max(1, int(line or 1)),
        "detail": detail,
        "probe": probe,
        "falsifier": f"{rel_file}:{max(1, int(line or 1))} — {detail}"
        + (f" [source {src}:{src_line}: {clause}]" if clause else ""),
    }
    if evidence:
        item["evidence"] = evidence
    return item


def _test_text(candidate_dir: Path, builder_tests: Any = None) -> tuple[list[str], str]:
    files: list[Path] = []
    if builder_tests:
        if isinstance(builder_tests, (str, Path)):
            builder_tests = [builder_tests]
        for raw in builder_tests:
            p = Path(str(raw))
            if not p.is_absolute():
                p = candidate_dir / p
            if p.is_file():
                files.append(p)
            elif p.is_dir():
                files.extend(_iter_files(p, exts=_CODE_EXTS, include_tests=True))
    if not files:
        for p in _iter_files(candidate_dir, exts=_CODE_EXTS, include_tests=True):
            if _is_test_path(_rel(candidate_dir, p)):
                files.append(p)
    chosen = sorted({str(p) for p in files})[:40]
    return chosen, "\n".join(_read(Path(p)) for p in chosen)


def find_untested_obligations(obligations: Iterable[dict[str, Any]], tests_text: str) -> list[dict[str, Any]]:
    """Return obligations with no direct assertion/check in the builder tests."""
    lines = [ln.strip() for ln in str(tests_text or "").splitlines() if ln.strip()]
    assertion_lines = [
        ln
        for ln in lines
        if re.search(r"\b(?:assert|expect|should|pytest\.raises|assertRaises|raise|toBe|toEqual|ok\()\b", ln, re.I)
    ]
    gaps: list[dict[str, Any]] = []
    for ob in obligations:
        clause = str(ob.get("clause") or "")
        terms = _significant_terms(clause)
        # Class-specific literals that a direct assertion would name.
        literals = re.findall(r"[\"'`]([^\"'`]{2,40})[\"'`]|(PRAGMA\s+[A-Za-z_]+\s*=?\s*\w*|SIGTERM|foreign_keys|<script>|--[a-z][\w-]+)", clause, re.I)
        needles = [x for pair in literals for x in pair if x] + terms
        covered = False
        for ln in assertion_lines:
            low = ln.lower()
            if any(str(n).lower() in low for n in needles if len(str(n)) >= 3):
                covered = True
                break
        if not covered:
            gaps.append({**ob, "reason": "no direct assertion in builder tests"})
    return gaps


# ---------------------------------------------------------------------------
# ordering probe
# ---------------------------------------------------------------------------

_ORDER_LEAD_RE = re.compile(
    r"^(?:always\s+|must\s+|should\s+|shall\s+)?(?:reject|check|validate|verify|ensure|evaluate|inspect|run|perform|process|handle)\s+(?:an?\s+|the\s+)?",
    re.I,
)
_ORDER_TAIL_RE = re.compile(
    r"\s+(?:must|should|shall|is|are)?\s*(?:be\s+)?(?:checked|validated|verified|evaluated|run|performed|rejected|processed)?\s*$",
    re.I,
)


def _clean_order_side(side: str) -> str:
    text = str(side or "").strip(" :;,.()")
    text = re.sub(r"^[A-Za-z][A-Za-z &/-]{0,30}:\s*", "", text).strip()
    text = _ORDER_LEAD_RE.sub("", text).strip()
    text = _ORDER_TAIL_RE.sub("", text).strip()
    return text


def _ordering_sides(clause: str) -> tuple[str, str]:
    text = str(clause or "").strip()
    m = re.search(r"(?i)^(.+?)\b(?:must|should|shall)?\s*(?:always\s+)?(?:be\s+)?(?:checked|validated|verified|evaluated|run|performed)\s+before\s+(.+)$", text)
    if m:
        left, right = m.group(1), m.group(2)
        return _clean_order_side(left), _clean_order_side(right)
    m = re.search(r"(?i)^(.+?)\b(?:before|prior\s+to)\s+(.+)$", text)
    if m:
        return _clean_order_side(m.group(1)), _clean_order_side(m.group(2))
    m = re.search(r"(?i)^(.+?)\bfirst\b[,;:]?\s*(?:then|next|after(?:wards)?)\s+(.+)$", text)
    if m:
        return _clean_order_side(m.group(1)), _clean_order_side(m.group(2))
    return "", ""


def _term_in_line(term: str, line_low: str) -> int:
    t = str(term or "").strip().lower().strip(".,;:()[]{}")
    if len(t) < 3:
        return -1
    try:
        m = re.search(r"\b" + re.escape(t), line_low)
        if m:
            return m.start()
    except re.error:
        return -1
    if len(t) >= 5:
        stem = t[: max(5, len(t) - 2)]
        m = re.search(r"\b" + re.escape(stem), line_low)
        if m:
            return m.start()
    return -1


def _py_function_spans(text: str) -> list[tuple[int, int, str]]:
    """Return ``(start_line, end_line, name)`` spans for a Python source text."""
    spans: list[tuple[int, int, str]] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return spans
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            spans.append(
                (
                    int(node.lineno),
                    int(getattr(node, "end_lineno", node.lineno) or node.lineno),
                    str(node.name),
                )
            )
    spans.sort()
    return spans


def _span_for_line(line: int, spans: list[tuple[int, int, str]]) -> tuple[int, str]:
    best = (-1, "")
    for idx, (start, end, name) in enumerate(spans):
        if start <= line <= end:
            if best[0] < 0 or (end - start) < 10_000:
                best = (idx, name)
    return best


def _probe_ordering(candidate_dir: Path, obligations: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    targeted = [o for o in obligations if o.get("class") == "ordering"]
    info: dict[str, Any] = {"name": "ordering_precedence", "executed": bool(targeted), "ok": True, "checks": 0}
    if not targeted:
        return findings, info
    files = _iter_files(candidate_dir, exts=_CODE_EXTS)
    for ob in targeted:
        left_txt, right_txt = _ordering_sides(str(ob.get("clause") or ""))
        left_terms = _significant_terms(left_txt, limit=8)
        right_terms = _significant_terms(right_txt, limit=8)
        if not left_terms or not right_terms:
            continue
        info["checks"] += 1
        left_anywhere = False
        # (path, line, pos, span_idx, span_name)
        l_cands: list[tuple[Path, int, int, int, str]] = []
        r_cands: list[tuple[Path, int, int, int, str]] = []
        for path in files:
            text = _read(path)
            suf = path.suffix.lower()
            if suf != ".py" and suf not in (".js", ".mjs", ".ts", ".sh"):
                continue
            spans = _py_function_spans(text) if suf == ".py" else []
            for idx, raw in enumerate(text.splitlines(), 1):
                stripped = raw.strip()
                if not stripped or stripped.startswith(("#", "//", "/*", "*")):
                    continue
                low = stripped.lower()
                lmatch = [pos for t in left_terms if (pos := _term_in_line(t, low)) >= 0]
                rmatch = [pos for t in right_terms if (pos := _term_in_line(t, low)) >= 0]
                if lmatch:
                    left_anywhere = True
                is_sig = bool(re.match(r"^(?:async\s+)?(?:def|class)\s+", stripped))
                if is_sig:
                    continue
                checkish = bool(
                    re.search(r"\b(?:if|elif|assert|raise|return|await|while)\b|\(|[=!<>]=|\bnot\b", stripped)
                    or re.search(r"^(?:[A-Za-z_][\w.]*)\s*\(", stripped)
                )
                if not checkish and not lmatch and not rmatch:
                    continue
                span_idx, span_name = _span_for_line(idx, spans)
                if lmatch:
                    l_cands.append((path, idx, min(lmatch), span_idx, span_name))
                if rmatch:
                    r_cands.append((path, idx, min(rmatch), span_idx, span_name))
        if not r_cands:
            continue
        # Prefer comparing inside the same function body: a helper's unrelated
        # `return payload` must not be mistaken for the payload check call.
        resolved: tuple[Path, int, int, int] | None = None  # (file, right_line, right_pos, left_line)
        for path in {c[0] for c in r_cands}:
            rs = [c for c in r_cands if c[0] == path]
            ls = [c for c in l_cands if c[0] == path]
            if not ls:
                continue
            span_ids = [c[3] for c in rs if c[3] >= 0]
            for sid in dict.fromkeys(span_ids):
                in_span_r = [c for c in rs if c[3] == sid]
                in_span_l = [c for c in ls if c[3] == sid]
                if not in_span_l or not in_span_r:
                    continue
                # A function whose name names only the second side is its implementation,
                # not the precedence point; skip it when a later caller contains both.
                r_first = min(in_span_r, key=lambda c: (c[1], c[2]))
                l_first = min(in_span_l, key=lambda c: (c[1], c[2]))
                inverted_here = (r_first[1], r_first[2]) < (l_first[1], l_first[2])
                if inverted_here:
                    resolved = (path, r_first[1], r_first[2], l_first[1])
                    break
            if resolved is not None:
                break
            # Module-level or no shared function: compare global same-file lines.
            mod_r = [c for c in rs if c[3] < 0]
            mod_l = [c for c in ls if c[3] < 0]
            if mod_r and mod_l:
                r_first, l_first = min(mod_r, key=lambda c: c[1]), min(mod_l, key=lambda c: c[1])
                if (r_first[1], r_first[2]) < (l_first[1], l_first[2]):
                    resolved = (path, r_first[1], r_first[2], l_first[1])
                    break
        if resolved is not None:
            path, rline, _rpos, lline = resolved
            findings.append(
                _finding(
                    "ordering",
                    ob,
                    _rel(candidate_dir, path),
                    rline,
                    f"inverted precedence: '{right_txt}' check runs before required '{left_txt}' check (expected {left_txt} first at line {lline})",
                    probe="ordering_precedence",
                    evidence={"first_line": lline, "second_line": rline},
                )
            )
            continue
        if l_cands or left_anywhere:
            continue
        # Right check exists but the required first-side check is absent everywhere.
        rpath, rline, _rpos, _sid, _sn = min(r_cands, key=lambda c: (str(c[0]), c[1]))
        findings.append(
            _finding(
                "ordering",
                ob,
                _rel(candidate_dir, rpath),
                rline,
                f"required earlier check for '{left_txt}' is absent while '{right_txt}' is executed first",
                probe="ordering_precedence",
                evidence={"expected_first": left_txt, "observed_second": right_txt},
            )
        )
    info["ok"] = not findings
    return findings, info


# ---------------------------------------------------------------------------
# multi-violation error precedence probe (Wave 30.1B)
# ---------------------------------------------------------------------------


def _ast_text(node: ast.AST | None) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:
        return ast.dump(node)


def _return_is_error(val: ast.AST | None) -> bool:
    if val is None:
        return False
    if isinstance(val, ast.Constant):
        return isinstance(val.value, str)
    if isinstance(val, (ast.Call, ast.Dict, ast.Tuple, ast.List)):
        return True
    if isinstance(val, ast.Name):
        return bool(re.search(r"err|fail|reject|invalid|limit|malformed", val.id, re.I))
    return False


def _if_is_error_check(node: ast.If) -> bool:
    if not isinstance(node.test, (ast.Compare, ast.BoolOp, ast.UnaryOp, ast.Call)):
        return False
    for st in list(node.body) + list(node.orelse):
        for sub in ast.walk(st):
            if isinstance(sub, ast.Raise):
                return True
        if isinstance(st, ast.Return) and _return_is_error(st.value):
            return True
        if isinstance(st, ast.If) and _if_is_error_check(st):
            return True
    return False


def _has_limit_comparison(test: ast.AST | None) -> bool:
    for node in ast.walk(test) if test is not None else ():
        if isinstance(node, ast.Compare) and any(isinstance(op, (ast.Gt, ast.GtE)) for op in node.ops):
            txt = _ast_text(node).lower()
            if re.search(r"\blen\s*\(|\b(?:count|total|size|num|records|lines|rows|items)\b", txt) and re.search(
                r"\blimit\b|\bmax\b|\bcap\b|\bthreshold\b|\bquota\b|\d", txt
            ):
                return True
    return False


def _loop_is_validation_loop(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.If) and _if_is_error_check(sub):
            return True
    return False


def _probe_multi_violation_precedence(
    candidate_dir: Path, obligations: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Flag an aggregate/limit pre-scan that runs before sequential per-record validation.

    Triggered only for ordering obligations whose clause fixes an error precedence
    across simultaneous violations.  A generic ``if len(x) > limit: raise/return``
    (or a pre-scan loop) appearing *before* the per-record validation loop in the
    same function violates sequential precedence: an input that breaks both rules
    reports the later aggregate condition instead of the earliest record error.
    """
    findings: list[dict[str, Any]] = []
    relevant = [
        o
        for o in obligations
        if o.get("class") == "ordering" and _MULTI_VIOLATION_CLAUSE_RE.search(str(o.get("clause") or ""))
    ]
    info: dict[str, Any] = {
        "name": "multi_violation_precedence",
        "executed": bool(relevant),
        "ok": True,
        "checks": 0,
    }
    if not relevant:
        return findings, info
    files = _iter_files(candidate_dir, exts=_CODE_EXTS)
    for path in files:
        text = _read(path)
        suf = path.suffix.lower()
        rel = _rel(candidate_dir, path)
        if suf == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                body = list(getattr(fn, "body", []) or [])
                loop_idx = -1
                loop_line = 0
                for idx, st in enumerate(body):
                    if isinstance(st, (ast.For, ast.AsyncFor)) and _loop_is_validation_loop(st):
                        loop_idx = idx
                        loop_line = int(getattr(st, "lineno", 0) or 0)
                        break
                if loop_idx < 0:
                    continue
                info["checks"] += 1
                offending: tuple[int, str] | None = None
                for st in body[:loop_idx]:
                    if isinstance(st, ast.If) and _has_limit_comparison(st.test) and _if_is_error_check(st):
                        offending = (
                            int(getattr(st, "lineno", 1) or 1),
                            "aggregate/limit check pre-scanned before sequential per-record validation",
                        )
                        break
                if offending is None:
                    for st in body[:loop_idx]:
                        if isinstance(st, (ast.For, ast.AsyncFor)):
                            for sub in ast.walk(st):
                                if isinstance(sub, ast.If) and _has_limit_comparison(sub.test) and _if_is_error_check(sub):
                                    offending = (
                                        int(getattr(sub, "lineno", 1) or 1),
                                        "pre-scan loop enforces a later aggregate limit before sequential per-record validation",
                                    )
                                    break
                            if offending:
                                break
                if offending is not None:
                    line, detail = offending
                    findings.append(
                        _finding(
                            "ordering",
                            relevant[0],
                            rel,
                            line,
                            detail + "; an input violating both rules reports the later condition first instead of the earliest rule violation",
                            probe="multi_violation_precedence",
                            evidence={
                                "function": str(getattr(fn, "name", "")),
                                "validation_loop_line": loop_line,
                                "pre_scan_line": line,
                            },
                        )
                    )
                    break
        elif suf in (".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx"):
            lines = text.splitlines()
            limit_re = re.compile(
                r"if\s*\([^)]*(?:\.length|\blen\b|\bcount\b|\btotal\b|\bsize\b|\bnum\b|\brecords?\b)[^)]*(?:>=|>)",
                re.I,
            )
            loop_re = re.compile(r"\b(?:for\s*\(|\.forEach\s*\(|\bfor\s+\w+\s+of\b)", re.I)
            err_re = re.compile(r"\b(?:throw|return)\b", re.I)
            loop_i = -1
            for i, ln in enumerate(lines):
                if loop_re.search(ln):
                    window = "\n".join(lines[i : i + 12])
                    if err_re.search(window):
                        loop_i = i
                        break
            if loop_i < 0:
                continue
            info["checks"] += 1
            for i, ln in enumerate(lines[:loop_i]):
                if limit_re.search(ln):
                    window = "\n".join(lines[i : i + 4])
                    if re.search(r"\b(?:throw|return)\b", window):
                        findings.append(
                            _finding(
                                "ordering",
                                relevant[0],
                                rel,
                                i + 1,
                                "aggregate/limit check pre-scanned before sequential per-record validation; "
                                "an input violating both rules reports the later condition first instead of the earliest rule violation",
                                probe="multi_violation_precedence",
                                evidence={"validation_loop_line": loop_i + 1, "pre_scan_line": i + 1},
                            )
                        )
                        break
        if findings:
            break
    info["ok"] = not findings
    return findings, info


# ---------------------------------------------------------------------------
# initialization / storage invariant probe
# ---------------------------------------------------------------------------

def _has_pragma(text: str, pragma: str = "foreign_keys") -> tuple[bool, bool, int]:
    """Return ``(found_on, found_off, line)`` for a SQLite PRAGMA in source text."""
    found_line = 0
    found_on = False
    found_off = False
    pat = re.compile(rf"PRAGMA\s+{re.escape(pragma)}\s*(?:=\s*)?('|\")?([A-Za-z0-9_]+)?", re.I)
    for idx, line in enumerate(text.splitlines(), 1):
        for m in pat.finditer(line):
            val = str(m.group(2) or "").strip().lower()
            found_line = found_line or idx
            if val in ("", "on", "true", "1"):
                found_on = True
            elif val in ("off", "false", "0"):
                found_off = True
    return found_on, found_off, found_line


def _probe_db_init(candidate_dir: Path, obligations: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    relevant = [
        o
        for o in obligations
        if o.get("class") == "init_runtime_storage"
        and re.search(r"PRAGMA|foreign_keys?|sqlite|journal_mode|WAL|schema\s+init|db\s+init", str(o.get("clause") or ""), re.I)
    ]
    info: dict[str, Any] = {"name": "db_init_pragma", "executed": bool(relevant), "ok": True, "dynamic": "skipped"}
    if not relevant:
        return findings, info
    files = _iter_files(candidate_dir, exts=_CODE_EXTS)
    db_files = [p for p in files if re.search(r"sqlite3\.connect|CREATE\s+TABLE|PRAGMA\s+foreign_keys", _read(p), re.I)]
    if not db_files:
        return findings, info
    wants_fk = any(re.search(r"foreign_keys?", str(o.get("clause") or ""), re.I) for o in relevant)
    if wants_fk:
        connect_files = [p for p in files if re.search(r"sqlite3\.connect", _read(p), re.I)]
        # Schema-only files are fine when the connection factory sets the pragma;
        # only files that open raw SQLite connections inherit the per-connection invariant.
        if not connect_files:
            connect_files = [p for p in db_files if re.search(r"CREATE\s+TABLE", _read(p), re.I)] if not any(
                _has_pragma(_read(p), "foreign_keys")[0] for p in db_files
            ) else []
        for path in connect_files:
            text = _read(path)
            on, off, pline = _has_pragma(text, "foreign_keys")
            if on and not off:
                continue
            rel = _rel(candidate_dir, path)
            # Falsifier line: the first connection / DDL that lacks the invariant.
            target_line = 1
            for idx, line in enumerate(text.splitlines(), 1):
                if re.search(r"sqlite3\.connect|CREATE\s+TABLE", line, re.I):
                    target_line = idx
                    break
            if off:
                rel_line = pline or target_line
                detail = "SQLite PRAGMA foreign_keys is disabled (OFF); orphan foreign-key rows are accepted"
            else:
                rel_line = target_line
                detail = "missing SQLite initialisation invariant: PRAGMA foreign_keys = ON is never set on connections"
            for ob in relevant:
                findings.append(
                    _finding(
                        "init_runtime_storage",
                        ob,
                        rel,
                        rel_line,
                        detail,
                        probe="db_init_pragma",
                        evidence={"pragma": "foreign_keys", "expected": "ON"},
                    )
                )
            break

    # Real dynamic probe: call a discovered connection factory and query PRAGMA.
    target = _discover_connection_factory(candidate_dir, files)
    if target is not None:
        path, func_name = target
        tmpdir = tempfile.mkdtemp(prefix="swarm_ob_db_")
        try:
            db_path = os.path.join(tmpdir, "probe.db")
            script = textwrap.dedent(
                """
                import importlib.util, json, sqlite3, sys, os
                mod_path, fn_name, db_path = sys.argv[1], sys.argv[2], sys.argv[3]
                if os.getcwd() not in sys.path:
                    sys.path.insert(0, os.getcwd())
                try:
                    spec = importlib.util.spec_from_file_location("cand_mod", mod_path)
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    fn = getattr(mod, fn_name)
                    res = fn(db_path)
                    conn = res if hasattr(res, "execute") else sqlite3.connect(db_path)
                    row = conn.execute("PRAGMA foreign_keys").fetchone()
                    val = int(row[0]) if row else 0
                    print(json.dumps({"ok": True, "foreign_keys": val}))
                except Exception as exc:
                    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
                """
            )
            _oa_kw: dict[str, Any] = {
                "cwd": str(candidate_dir),
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 8,
            }
            if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
                _oa_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
            proc = subprocess.run(
                [sys.executable, "-B", "-c", script, str(path), func_name, db_path],
                **_oa_kw,
            )
            info["dynamic"] = "ran"
            data = _parse_last_json(proc.stdout)
            if data and data.get("ok") and wants_fk and int(data.get("foreign_keys") or 0) == 0:
                rel = _rel(candidate_dir, path)
                line = _first_line_matching(path, r"def\s+" + re.escape(func_name))
                if not any(f["file"] == rel and f["class"] == "init_runtime_storage" for f in findings):
                    for ob in relevant[:1]:
                        findings.append(
                            _finding(
                                "init_runtime_storage",
                                ob,
                                rel,
                                line,
                                "executed connection factory leaves PRAGMA foreign_keys=0 on a fresh connection",
                                probe="db_init_pragma",
                                evidence={"foreign_keys": 0, "factory": func_name},
                            )
                        )
        except Exception:
            info["dynamic"] = "error"
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    info["ok"] = not findings
    return findings, info


def _discover_connection_factory(candidate_dir: Path, files: list[Path]) -> tuple[Path, str] | None:
    preferred = ("connect", "connect_db", "get_connection", "open_db", "db_connect", "get_db", "init_db", "initialize_db")
    for path in files:
        if path.suffix.lower() != ".py":
            continue
        text = _read(path)
        if "sqlite3" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        funcs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for name in preferred:
            if name in funcs:
                args = [a.arg for a in funcs[name].args.args]
                if args and not any(a in ("self", "cls") for a in args):
                    return path, name
    return None


def _parse_last_json(stdout: str) -> dict[str, Any] | None:
    for line in reversed(str(stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
    return None


def _first_line_matching(path: Path, pattern: str) -> int:
    try:
        for idx, line in enumerate(_read(path).splitlines(), 1):
            if re.search(pattern, line):
                return idx
    except Exception:
        pass
    return 1


# ---------------------------------------------------------------------------
# negative constraint / output escaping probe
# ---------------------------------------------------------------------------

_SENTINEL_FORBIDDEN = frozenset(
    {"HTML", "JSON", "HTTP", "HTTPS", "SQL", "URL", "URI", "CLI", "README", "SIGTERM", "SIGINT",
     "PRAGMA", "ON", "OFF", "TRUE", "FALSE", "UTF", "API", "DB", "ID", "OK", "TEXT", "TODO",
     "ERROR", "WARN", "WARNING", "INFO", "NOTE", "DEBUG", "MUST", "SHOULD", "ONLY", "PATH",
     "PORT", "HOST", "USER", "NONE", "NULL", "ARGS", "DATA", "CODE", "TEST", "FILE", "NAME",
     "TYPE", "SIZE", "MODE", "TIME", "DATE", "EXIT", "PASS", "FAIL", "SKIP"}
)
_ESCAPE_CALL_RE = re.compile(
    r"html\.escape|markupsafe\.escape|from\s+html\s+import\s+escape|saxutils\.escape|escapeHtml|"
    r"DOMPurify|bleach\.clean|sanitize|urllib\.parse\.quote|json\.dumps|escape\(",
    re.I,
)


def _forbidden_tokens(clause: str) -> list[str]:
    """Extract only concrete forbidden output tokens (not the characters to escape)."""
    tokens: list[str] = []
    text = str(clause or "")
    # Focus on the negative/forbidden portion; escape instructions list characters
    # like `<`, `>`, `&` that are the remedy, not forbidden output substrings.
    neg_part = re.split(r"(?:;\s*)?\bescap(?:e|ing)\b", text, maxsplit=1, flags=re.I)[0]
    for pattern in (r'"([^"\n]{2,60})"', r"'([^'\n]{2,60})'", r"`([^`\n]{2,60})`"):
        for m in re.finditer(pattern, neg_part):
            val = m.group(1).strip()
            if len(val) >= 2 and any(ch.isalnum() for ch in val):
                tokens.append(val)
    for m in re.finditer(r"<[a-zA-Z][a-zA-Z0-9-]{1,20}[^>]{0,40}>", neg_part):
        tokens.append(m.group(0))
    for m in re.finditer(r"\bhttps?://[^\s,;'\"]+", neg_part):
        tokens.append(m.group(0).rstrip("."))
    if re.search(r"src=", neg_part):
        tokens.append("src=")
    for m in re.finditer(r"\b[A-Z][A-Z0-9_]{3,}\b", neg_part):
        tok = m.group(0)
        if tok not in _SENTINEL_FORBIDDEN:
            tokens.append(tok)
    out: list[str] = []
    for t in tokens:
        cleaned = t.strip()
        if len(cleaned) < 2 or not any(ch.isalnum() for ch in cleaned):
            continue
        if cleaned.lower() in (x.lower() for x in out):
            continue
        out.append(cleaned)
    return out[:6]


def _html_interp_line(line: str) -> bool:
    if "{/" in line or "{{" in line:
        return False
    has_tag = bool(re.search(r"<[a-zA-Z][^>]*>", line))
    has_interp = bool(re.search(r"\{[A-Za-z_][\w.\[\]'\"-]*\}", line)) or bool(re.search(r"%\([A-Za-z_]+\)s|%\s*[a-zA-Z_]", line))
    if not (has_tag and has_interp):
        return False
    if _ESCAPE_CALL_RE.search(line):
        return False
    # A JSX/HTML static string with only literal braces is not dynamic.
    return True


def _discover_report_function(candidate_dir: Path, files: list[Path], tokens: list[str]) -> list[tuple[Path, ast.FunctionDef]]:
    out: list[tuple[Path, ast.FunctionDef]] = []
    for path in files:
        if path.suffix.lower() != ".py":
            continue
        text = _read(path)
        if not re.search(r"report|html|render|output|template|escape", text, re.I):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
                continue
            low = node.name.lower()
            if re.search(r"(?:generate|render|build|create|write|make|format|emit|produce).*(?:report|html|output|page|document)|^(?:report|render|template)$", low):
                out.append((path, node))
            elif any(tok.lower() in low for tok in tokens if len(tok) >= 4):
                out.append((path, node))
    return out[:4]


def _interpolation_escaped(lines: list[str], idx: int, line: str) -> bool:
    """True when every ``{var}`` on *line* was escaped in the immediately preceding lines."""
    if _ESCAPE_CALL_RE.search(line):
        return True
    vars_on_line = [v for v in re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", line) if v]
    if not vars_on_line:
        return False
    prior = "\n".join(lines[max(0, idx - 7): max(0, idx - 1)])
    for var in vars_on_line:
        if not re.search(
            rf"\b{re.escape(var)}\b\s*=\s*[^\n]*(?:escape|sanitize|clean|quote|dumps)\s*\(",
            prior,
            re.I,
        ):
            return False
    return True


def _probe_negative_output(candidate_dir: Path, obligations: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    relevant = [o for o in obligations if o.get("class") == "negative_constraints"]
    info: dict[str, Any] = {"name": "negative_output_escaping", "executed": bool(relevant), "ok": True, "dynamic": "skipped"}
    if not relevant:
        return findings, info
    files = _iter_files(candidate_dir, exts=_CODE_EXTS)
    static_done: set[tuple[str, int]] = set()
    for ob in relevant:
        clause = str(ob.get("clause") or "")
        tokens = _forbidden_tokens(clause)
        wants_escape = bool(re.search(r"escape|raw|unescaped|<script|html|output|emit|substring|forbidden", clause, re.I))
        if wants_escape:
            for path in files:
                text = _read(path)
                if not re.search(r"<[a-zA-Z]|innerHTML|html|template", text, re.I):
                    continue
                _lines = text.splitlines()
                for idx, line in enumerate(_lines, 1):
                    if _html_interp_line(line) and not _interpolation_escaped(_lines, idx, line):
                        key = (_rel(candidate_dir, path), idx)
                        if key in static_done:
                            continue
                        static_done.add(key)
                        findings.append(
                            _finding(
                                "negative_constraints",
                                ob,
                                key[0],
                                idx,
                                "dynamic value interpolated into HTML/output without escaping",
                                probe="negative_output_escaping",
                                evidence={"line": line.strip()[:240]},
                            )
                        )
        for tok in tokens:
            for path in files:
                if path.suffix.lower() not in (".py", ".js", ".mjs", ".ts", ".html", ".htm"):
                    continue
                text = _read(path)
                for idx, line in enumerate(text.splitlines(), 1):
                    if tok not in line:
                        continue
                    if not re.search(r"['\"`]|write|print|return|>", line):
                        continue
                    if re.search(r"\b(?:if|assert|not\s+in|replace|escape|sanitize|reject|forbid|strip)\b", line, re.I):
                        continue
                    key = (_rel(candidate_dir, path), idx)
                    if key in static_done:
                        continue
                    static_done.add(key)
                    findings.append(
                        _finding(
                            "negative_constraints",
                            ob,
                            key[0],
                            idx,
                            f"forbidden output token {tok!r} is emitted from source template/output",
                            probe="negative_output_escaping",
                            evidence={"token": tok},
                        )
                    )

    # Real dynamic probe: invoke a report/render function with an XSS/forbidden payload.
    targets = _discover_report_function(candidate_dir, files, [t for o in relevant for t in _forbidden_tokens(str(o.get("clause") or ""))])
    if targets:
        path, func = targets[0]
        payload = "<script>alert('PROBE_XSS')</script>"
        for o in relevant:
            for tok in _forbidden_tokens(str(o.get("clause") or "")):
                if tok.lower() not in payload.lower() and "<" not in tok:
                    payload += " " + tok
        tmpdir = tempfile.mkdtemp(prefix="swarm_ob_escape_")
        try:
            out_path = os.path.join(tmpdir, "probe_out.html")
            script = textwrap.dedent(
                """
                import contextlib, importlib.util, inspect, io, json, os, sys
                mod_path, fn_name, out_path, payload = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
                if os.getcwd() not in sys.path:
                    sys.path.insert(0, os.getcwd())
                result = {"ok": False, "output": "", "error": ""}
                buf = io.StringIO()
                try:
                    spec = importlib.util.spec_from_file_location("cand_report", mod_path)
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    fn = getattr(mod, fn_name)
                    sig = inspect.signature(fn)
                    kwargs = {}
                    for name, p in sig.parameters.items():
                        low = name.lower()
                        if low in ("path", "out", "out_path", "output_path", "filename", "file", "dest", "destination"):
                            kwargs[name] = out_path
                        elif low in ("title", "body", "content", "text", "html", "template", "message", "user", "input", "name", "value", "data"):
                            kwargs[name] = payload
                        elif p.default is not inspect.Parameter.empty:
                            continue
                        elif p.annotation in (int, float):
                            kwargs[name] = 1
                        else:
                            kwargs[name] = payload
                    with contextlib.redirect_stdout(buf):
                        ret = fn(**kwargs)
                    out = ""
                    if isinstance(ret, str):
                        out += ret
                    if os.path.isfile(out_path):
                        out += open(out_path, "r", encoding="utf-8", errors="replace").read()
                    out += buf.getvalue()
                    result = {"ok": True, "output": out[:12000], "error": ""}
                except Exception as exc:
                    result = {"ok": False, "output": buf.getvalue()[:2000], "error": f"{type(exc).__name__}: {exc}"}
                print(json.dumps(result))
                """
            )
            _oa_kw2: dict[str, Any] = {
                "cwd": str(candidate_dir),
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 8,
            }
            if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
                _oa_kw2["creationflags"] = subprocess.CREATE_NO_WINDOW
            proc = subprocess.run(
                [sys.executable, "-B", "-c", script, str(path), func.name, out_path, payload],
                **_oa_kw2,
            )
            info["dynamic"] = "ran"
            data = _parse_last_json(proc.stdout)
            if data and data.get("ok"):
                output = str(data.get("output") or "")
                low = output.lower()
                raw_script = "<script" in low
                forbidden_hit = ""
                for ob in relevant:
                    for tok in _forbidden_tokens(str(ob.get("clause") or "")):
                        if tok.lower() in low and not tok.lower().startswith("<"):
                            forbidden_hit = tok
                            break
                    if forbidden_hit:
                        break
                if raw_script or forbidden_hit:
                    rel = _rel(candidate_dir, path)
                    line = int(getattr(func, "lineno", 1) or 1)
                    if not any(f["file"] == rel for f in findings):
                        ob = relevant[0]
                        findings.append(
                            _finding(
                                "negative_constraints",
                                ob,
                                rel,
                                line,
                                (
                                    "executed report output emitted raw '<script>' without escaping"
                                    if raw_script
                                    else f"executed report output emitted forbidden token {forbidden_hit!r}"
                                ),
                                probe="negative_output_escaping",
                                evidence={"raw_script": raw_script, "forbidden": forbidden_hit, "output_head": output[:300]},
                            )
                        )
                    else:
                        findings[0].setdefault("evidence", {})["dynamic_output_head"] = output[:300]
        except Exception:
            info["dynamic"] = "error"
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    info["ok"] = not findings
    return findings, info


# ---------------------------------------------------------------------------
# SIGTERM / graceful shutdown probe
# ---------------------------------------------------------------------------

def _handler_effective(body: list[ast.stmt], handler_node: ast.FunctionDef) -> tuple[bool, str]:
    """Return (effective, flag_name_or_reason) for a signal handler body."""
    if not body:
        return False, "empty handler"
    meaningful = [
        st
        for st in body
        if not (isinstance(st, ast.Pass) or (isinstance(st, ast.Expr) and isinstance(getattr(st, "value", None), ast.Constant)))
    ]
    if not meaningful:
        return False, "pass/no-op handler"
    if len(meaningful) == 1 and isinstance(meaningful[0], ast.Return):
        val = meaningful[0].value
        if val is None or (isinstance(val, ast.Constant) and val.value in (None, True, False)):
            return False, "handler returns without stopping the server"
    flag = ""
    for st in meaningful:
        for node in ast.walk(st):
            if isinstance(node, ast.Call):
                target = ""
                if isinstance(node.func, ast.Attribute):
                    target = node.func.attr
                elif isinstance(node.func, ast.Name):
                    target = node.func.id
                if target in ("exit", "_exit", "shutdown", "stop", "set", "set_result", "kill", "terminate", "quit"):
                    return True, target
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                if node.id.lower() not in ("signum", "frame", "sig", "args", "kwargs"):
                    flag = flag or node.id
            if isinstance(node, ast.Raise):
                return True, "raise"
    if flag:
        return True, flag
    return False, "handler does not change stopping state or exit"


def _probe_sigterm(candidate_dir: Path, obligations: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    relevant = [
        o
        for o in obligations
        if o.get("class") == "init_runtime_storage"
        and re.search(r"SIGTERM|SIGINT|graceful|shut\s*down|shutdown", str(o.get("clause") or ""), re.I)
    ]
    info: dict[str, Any] = {"name": "sigterm_shutdown", "executed": bool(relevant), "ok": True, "dynamic": "skipped"}
    if not relevant:
        return findings, info
    files = _iter_files(candidate_dir, exts=_CODE_EXTS)
    if not files:
        return findings, info
    # Pick the most likely server file.
    def _score(p: Path) -> int:
        t = _read(p)
        return len(re.findall(r"signal|SIGTERM|while\s+True|serve|main", t))
    files_sorted = sorted(files, key=_score, reverse=True)
    managed = False
    for path in files_sorted:
        text = _read(path)
        if not re.search(r"SIGTERM", text):
            continue
        managed = True
        rel = _rel(candidate_dir, path)
        # Reject handlers that explicitly ignore or default SIGTERM.
        if re.search(r"signal\.signal\(\s*(?:signal\.)?SIGTERM\s*,\s*(?:signal\.)?SIG_(?:DFL|IGN)\s*\)", text):
            line = _first_line_matching(path, r"SIGTERM\s*,\s*(?:signal\.)?SIG_(?:DFL|IGN)")
            for ob in relevant:
                findings.append(_finding("init_runtime_storage", ob, rel, line, "SIGTERM is left at default/ignored, so graceful shutdown never runs", probe="sigterm_shutdown"))
            continue
        if path.suffix.lower() != ".py":
            # JS/other: require an actual exit/close inside a SIGTERM listener.
            m = re.search(r"SIGTERM[^\n]{0,200}", text)
            if m and not re.search(r"process\.on\(['\"]SIGTERM['\"].{0,400}(?:exit|close|shutdown)", text, re.S | re.I):
                line = _first_line_matching(path, r"SIGTERM")
                for ob in relevant:
                    findings.append(_finding("init_runtime_storage", ob, rel, line, "SIGTERM listener does not close or exit the process", probe="sigterm_shutdown"))
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        handler_node: ast.FunctionDef | None = None
        handler_name = ""
        for m in re.finditer(r"signal\.signal\(\s*(?:signal\.)?SIGTERM\s*,\s*([A-Za-z_][\w.]*)", text):
            handler_name = m.group(1).split(".")[-1]
            break
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == handler_name:
                handler_node = node
                break
        if not handler_name:
            line = _first_line_matching(path, r"while\s+True|serve|main")
            for ob in relevant:
                findings.append(_finding("init_runtime_storage", ob, rel, line, "SIGTERM handler is never registered (no signal.signal(SIGTERM, ...))", probe="sigterm_shutdown"))
            continue
        if handler_node is None:
            line = _first_line_matching(path, r"SIGTERM")
            for ob in relevant:
                findings.append(_finding("init_runtime_storage", ob, rel, line, f"SIGTERM handler {handler_name!r} is not defined", probe="sigterm_shutdown"))
            continue
        effective, reason = _handler_effective(handler_node.body, handler_node)
        if not effective:
            for ob in relevant:
                findings.append(
                    _finding("init_runtime_storage", ob, rel, int(handler_node.lineno), f"broken SIGTERM handler {handler_name!r}: {reason}", probe="sigterm_shutdown")
                )
            continue
        # If the handler sets a flag, ensure the main loop actually observes it.
        if reason and reason not in ("exit", "_exit", "shutdown", "stop", "set", "set_result", "kill", "terminate", "quit", "raise"):
            flag = re.escape(reason)
            body_text = "\n".join(text.splitlines()[int(handler_node.lineno): int(getattr(handler_node, "end_lineno", handler_node.lineno))])
            outer = text.replace(body_text, "")
            observed = bool(
                re.search(rf"while\s+(?:not\s+)?{flag}\b|while\s+.*\b{flag}\b|if\s+(?:not\s+)?{flag}\b|{flag}\.is_set\s*\(", outer)
            )
            if not observed and re.search(r"while\s+True\s*:", text):
                line = _first_line_matching(path, r"while\s+True\s*:")
                for ob in relevant:
                    findings.append(
                        _finding(
                            "init_runtime_storage",
                            ob,
                            rel,
                            line,
                            f"SIGTERM handler sets {reason!r} but the main loop never checks it (while True keeps serving)",
                            probe="sigterm_shutdown",
                            evidence={"handler": handler_name, "flag": reason},
                        )
                    )
    if not managed:
        # No SIGTERM registration anywhere; only flag if there is a long-running server loop.
        for path in files_sorted[:3]:
            text = _read(path)
            if re.search(r"while\s+True\s*:|serve_forever|\.run\(|app\.run|HTTPServer|ThreadingHTTPServer", text):
                rel = _rel(candidate_dir, path)
                line = _first_line_matching(path, r"while\s+True\s*:|serve_forever|\.run\(|app\.run|HTTPServer")
                for ob in relevant[:1]:
                    findings.append(
                        _finding("init_runtime_storage", ob, rel, line, "long-running server has no SIGTERM handler for graceful shutdown", probe="sigterm_shutdown")
                    )
                break

    # POSIX dynamic probe: start a discovered server script, send SIGTERM, require quick
    # exit with code 0.  Windows has no graceful SIGTERM delivery, so static analysis above
    # remains authoritative there (and the probe is recorded as skipped, never faked).
    if os.name != "nt" and not findings:
        script_target = _discover_server_script(candidate_dir, files)
        if script_target is not None:
            path = script_target
            try:
                _oa_pkw: dict[str, Any] = {
                    "cwd": str(candidate_dir),
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "env": {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                }
                if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
                    _oa_pkw["creationflags"] = subprocess.CREATE_NO_WINDOW
                proc = subprocess.Popen(
                    [sys.executable, "-B", str(path)],
                    **_oa_pkw,
                )
                time.sleep(0.4)
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
                        rel = _rel(candidate_dir, path)
                        for ob in relevant[:1]:
                            findings.append(_finding("init_runtime_storage", ob, rel, 1, "process ignored SIGTERM and had to be killed after 4s", probe="sigterm_shutdown"))
                    else:
                        if proc.returncode != 0:
                            rel = _rel(candidate_dir, path)
                            for ob in relevant[:1]:
                                findings.append(_finding("init_runtime_storage", ob, rel, 1, f"process exited {proc.returncode} on SIGTERM instead of graceful exit 0", probe="sigterm_shutdown"))
                    info["dynamic"] = "ran"
            except Exception:
                info["dynamic"] = "error"
    info["ok"] = not findings
    return findings, info


def _discover_server_script(candidate_dir: Path, files: list[Path]) -> Path | None:
    for path in files:
        if path.suffix.lower() != ".py":
            continue
        text = _read(path)
        if "SIGTERM" in text and re.search(r'if\s+__name__\s*==\s*[\'"]__main__[\'"]', text):
            return path
    return None


# ---------------------------------------------------------------------------
# concurrency / idempotency contention probe
# ---------------------------------------------------------------------------

_WORKER_POOL_SIZE = 6


def _discover_concurrent_target(candidate_dir: Path, files: list[Path]) -> tuple[Path, str, list[str]] | None:
    candidates: list[tuple[int, Path, str, list[str]]] = []
    for path in files:
        if path.suffix.lower() != ".py":
            continue
        text = _read(path)
        if not re.search(r"sqlite3|json\.(?:load|dump)|open\(|write_text|INSERT|UPDATE", text, re.I):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
                continue
            args = [a.arg for a in node.args.args]
            if not args or any(a in ("self", "cls") for a in args):
                continue
            has_path = any(re.search(r"(?:db|database|path|file|store|state|ledger|json|sqlite)", a, re.I) for a in args)
            if not has_path:
                continue
            name_low = node.name.lower()
            score = 0
            if re.search(r"(?:add|record|append|write|insert|save|increment|put|update|claim|create|transfer|register|persist)", name_low):
                score += 5
            if re.search(r"(?:db|store|ledger|state|repo|storage|model|database)", path.name.lower()):
                score += 2
            if "sqlite3" in text:
                score += 2
            if re.search(r"json\.(?:load|dump)", text):
                score += 2
            if re.search(r"report|render|template|html", name_low + " " + path.name.lower()):
                score -= 6
            if len(args) >= 2:
                score += 1
            if score > 0:
                candidates.append((score, path, node.name, args))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], str(item[1]), item[2]))
    score, path, name, args = candidates[0]
    return path, name, args


def _worker_source() -> str:
    return textwrap.dedent(
        """
        import importlib.util, inspect, json, os, sys, time

        go_file, mod_path, fn_name, state_path, key, amount = sys.argv[1:7]
        deadline = time.time() + 12
        while not os.path.exists(go_file) and time.time() < deadline:
            time.sleep(0.002)
        result = {"ok": False, "error": ""}
        try:
            if os.getcwd() not in sys.path:
                sys.path.insert(0, os.getcwd())
            spec = importlib.util.spec_from_file_location("cand_shared", mod_path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            fn = getattr(mod, fn_name)
            # Optional init hook if the module splits schema creation from writes.
            for init_name in ("init_db", "initialize_db", "setup_db", "init_store", "initialize"):
                init_fn = getattr(mod, init_name, None)
                if callable(init_fn) and init_fn is not fn:
                    try:
                        sig_i = inspect.signature(init_fn)
                        if len(sig_i.parameters) <= 1:
                            init_fn(state_path)
                    except Exception:
                        pass
                    break
            sig = inspect.signature(fn)
            kwargs = {}
            for name, p in sig.parameters.items():
                low = name.lower()
                if low in ("db_path", "db", "database", "path", "file", "filename", "state_path", "store_path", "ledger_path", "json_path"):
                    kwargs[name] = state_path
                elif low in ("key", "name", "id", "entry", "entry_id", "record", "item", "slug", "account"):
                    kwargs[name] = key
                elif low in ("amount", "value", "delta", "count", "increment", "inc", "qty", "quantity", "n", "total"):
                    kwargs[name] = 1
                elif p.default is not inspect.Parameter.empty:
                    continue
                elif p.annotation in (int, float):
                    kwargs[name] = 1
                elif p.annotation is str:
                    kwargs[name] = key
                else:
                    kwargs[name] = key
            ret = fn(**kwargs)
            result = {"ok": True, "error": "", "ret": repr(ret)[:200]}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(result))
        """
    )


def _inspect_state(state_path: Path, keys: list[str], *, same_key: bool) -> tuple[bool, str, dict[str, Any]]:
    """Return ``(ok, detail, evidence)`` for the post-contention state."""
    if not state_path.exists():
        return False, "shared state file was not created by concurrent writers", {"exists": False}
    raw = state_path.read_bytes()
    if raw.startswith(b"SQLite format 3\x00"):
        try:
            conn = sqlite3.connect(f"{state_path.resolve().as_uri()}?mode=ro", uri=True)
        except Exception as exc:
            return True, f"sqlite readable check skipped: {exc}", {}
        try:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
            row_count = 0
            all_values: list[str] = []
            table_rows: dict[str, int] = {}
            for t in tables:
                rows = conn.execute(f'SELECT * FROM "{t}"').fetchall()
                table_rows[t] = len(rows)
                row_count += len(rows)
                for row in rows:
                    for val in row:
                        if val is not None:
                            all_values.append(str(val))
            if same_key:
                count = sum(1 for v in all_values if v == keys[0])
                max_per_key = max([all_values.count(k) for k in set(keys)] or [0])
                if count > 1:
                    return False, f"duplicate key {keys[0]!r} stored {count} times under concurrent writes", {"duplicates": count, "tables": table_rows}
                if row_count == 0:
                    return False, "concurrent writers stored no rows", {"tables": table_rows}
                return True, "ok", {"tables": table_rows}
            missing = [k for k in keys if k not in all_values]
            if missing and row_count < len(keys):
                return False, f"lost updates: {len(missing)} of {len(keys)} concurrent unique keys missing", {"missing": missing[:4], "tables": table_rows}
            return True, "ok", {"tables": table_rows, "rows": row_count}
        finally:
            conn.close()
    # JSON / plain text state.
    try:
        text = raw.decode("utf-8", errors="replace")
        data = json.loads(text)
    except Exception:
        data = None
        text = raw.decode("utf-8", errors="replace")
    blob = json.dumps(data) if data is not None else text
    if same_key:
        count = blob.count(keys[0])
        if count > 1:
            return False, f"duplicate key {keys[0]!r} present {count} times in JSON state", {"duplicates": count, "state_head": blob[:240]}
        if count == 0:
            return False, "concurrent writers did not persist the key", {"state_head": blob[:240]}
        return True, "ok", {}
    missing = [k for k in keys if k not in blob]
    if missing:
        return False, f"lost updates: {len(missing)} of {len(keys)} concurrent unique keys missing from state", {"missing": missing[:4], "state_head": blob[:240]}
    if data is not None and not isinstance(data, (dict, list)):
        try:
            actual = float(data)
            if actual < len(keys):
                return False, f"lost updates: counter is {actual:g}, expected at least {len(keys)}", {"actual": actual, "expected": len(keys)}
        except Exception:
            pass
    return True, "ok", {"state_head": blob[:200]}


def _run_contention_phase(
    candidate_dir: Path,
    path: Path,
    fn_name: str,
    state_path: Path,
    keys: list[str],
    *,
    same_key: bool,
    timeout_s: float,
) -> tuple[bool, str, dict[str, Any]]:
    tmpdir = Path(state_path.parent)
    worker = tmpdir / f"worker_{'same' if same_key else 'unique'}.py"
    worker.write_text(_worker_source(), encoding="utf-8")
    go_file = tmpdir / f"go_{'same' if same_key else 'unique'}"
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "SWARM_OBLIGATION_PROBE": "1",
    }
    procs: list[subprocess.Popen[str]] = []
    for key in keys:
        _oa_ckw: dict[str, Any] = {
            "cwd": str(candidate_dir),
            "env": env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            _oa_ckw["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.Popen(
            [sys.executable, "-B", str(worker), str(go_file), str(path), fn_name, str(state_path), key, "1"],
            **_oa_ckw,
        )
        procs.append(proc)
    time.sleep(0.25)
    go_file.write_text("go", encoding="utf-8")
    deadline = time.time() + max(2.0, float(timeout_s))
    errors: list[str] = []
    payloads: list[dict[str, Any]] = []
    for proc in procs:
        remaining = max(0.2, deadline - time.time())
        try:
            out, err = proc.communicate(timeout=remaining)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            errors.append("worker timed out (deadlock or missing exit)")
            continue
        data = _parse_last_json(out)
        if data is None:
            errors.append((err or out or f"worker exit {proc.returncode}").strip()[:180])
        elif not data.get("ok"):
            errors.append(str(data.get("error") or "worker failed")[:180])
        else:
            payloads.append(data)
    if errors:
        # Worker-level lock/unique/IO errors are real contention failures on distinct keys;
        # on the same-key idempotency phase an IntegrityError from a UNIQUE constraint means
        # the state stayed correct, so the state inspection below decides.
        hard = [e for e in errors if re.search(r"locked|deadlock|timeout|operationalerror", e, re.I)]
        if hard:
            return False, "concurrent writer failed under contention: " + hard[0], {"errors": errors[:4]}
        if not same_key and errors:
            return False, "concurrent unique writers raised errors: " + errors[0], {"errors": errors[:4]}
    ok_state, detail, evidence = _inspect_state(state_path, keys, same_key=same_key)
    if not ok_state:
        evidence = {**evidence, "worker_errors": errors[:4]}
    return ok_state, detail, evidence


def _probe_concurrency(candidate_dir: Path, obligations: list[dict[str, Any]], *, timeout_s: float = 8.0) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    relevant = [o for o in obligations if o.get("class") == "concurrency"]
    info: dict[str, Any] = {"name": "concurrent_contention", "executed": bool(relevant), "ok": True, "dynamic": "skipped"}
    if not relevant:
        return findings, info
    files = _iter_files(candidate_dir, exts=_CODE_EXTS)
    target = _discover_concurrent_target(candidate_dir, files)
    if target is not None:
        path, fn_name, _args = target
        rel = _rel(candidate_dir, path)
        lineno = _first_line_matching(path, r"def\s+" + re.escape(fn_name))
        tmpdir = tempfile.mkdtemp(prefix="swarm_ob_race_")
        try:
            same_state = Path(tmpdir) / "same_key.json"
            unique_state = Path(tmpdir) / "unique_keys.json"
            keys_same = ["probe-same-key"] * _WORKER_POOL_SIZE
            keys_unique = [f"probe-key-{i}" for i in range(_WORKER_POOL_SIZE)]
            ok_same, detail_same, ev_same = _run_contention_phase(
                candidate_dir, path, fn_name, same_state, keys_same, same_key=True, timeout_s=timeout_s
            )
            ok_unique, detail_unique, ev_unique = _run_contention_phase(
                candidate_dir, path, fn_name, unique_state, keys_unique, same_key=False, timeout_s=timeout_s
            )
            info["dynamic"] = "ran"
            info["evidence"] = {"same_key_ok": ok_same, "unique_keys_ok": ok_unique}
            if not ok_same or not ok_unique:
                detail = detail_same if not ok_same else detail_unique
                ob = relevant[0]
                findings.append(
                    _finding(
                        "concurrency",
                        ob,
                        rel,
                        lineno,
                        f"real {_WORKER_POOL_SIZE}-writer contention probe failed in {fn_name}(): {detail}",
                        probe="concurrent_contention",
                        evidence={"same_key": ev_same, "unique_keys": ev_unique, "same_key_detail": detail_same, "unique_detail": detail_unique},
                    )
                )
                info["ok"] = False
                return findings, info
        except Exception as exc:
            info["dynamic"] = f"error: {type(exc).__name__}"
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    # Static fallback (and secondary line-level falsifier) when the dynamic probe could not run.
    if not findings:
        for path in files:
            if path.suffix.lower() != ".py":
                continue
            text = _read(path)
            if not re.search(r"sqlite3|json\.(?:load|dump)", text):
                continue
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            rel = _rel(candidate_dir, path)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                body = "\n".join(_read(path).splitlines()[int(node.lineno) - 1: int(getattr(node, "end_lineno", node.lineno))])
                has_lock = bool(re.search(r"BEGIN\s+IMMEDIATE|BEGIN\s+EXCLUSIVE|fcntl|msvcrt\.locking|filelock|threading\.Lock|asyncio\.Lock|LOCK TABLE|with\s+conn\s*:", body, re.I))
                if "sqlite3" in body and not has_lock:
                    if re.search(r"SELECT", body, re.I) and re.search(r"INSERT", body, re.I):
                        has_guard = bool(re.search(r"UNIQUE|PRIMARY\s+KEY|INSERT\s+OR\s+(?:IGNORE|REPLACE)|ON\s+CONFLICT", body, re.I))
                        if not has_guard:
                            line = _first_line_matching(path, r"INSERT")
                            for ob in relevant[:1]:
                                findings.append(
                                    _finding("concurrency", ob, rel, line, "non-atomic SELECT-then-INSERT on shared SQLite state without UNIQUE/transaction/lock", probe="concurrent_contention_static")
                                )
                if re.search(r"json\.load", body) and re.search(r"json\.dump|write_text", body) and not has_lock:
                    line = _first_line_matching(path, r"json\.dump|write_text")
                    for ob in relevant[:1]:
                        findings.append(
                            _finding("concurrency", ob, rel, line, "read-modify-write JSON state without a lock/serialized transaction", probe="concurrent_contention_static")
                        )
            if findings:
                break
    info["ok"] = not findings
    return findings, info


# ---------------------------------------------------------------------------
# quantification / completeness / README + CLI operability
# ---------------------------------------------------------------------------

_SAFE_CMD_SKIP_RE = re.compile(
    r"(?:^|\s)(?:rm\s+-rf|sudo\b|curl\b|wget\b|git\s+(?:push|reset\s+--hard|clean\s+-fd)|shutdown\b|reboot\b|mkfs\b|"
    r"dd\s+if=|\|\s*(?:sh|bash)\b|chmod\s+777|del\s+/[sq]|format\s+[a-z]:)",
    re.I,
)
_CMD_PLACEHOLDER_RE = re.compile(r"<[^>]+>|YOUR_|your_|\.\.\.|…")


def _readme_text(candidate_dir: Path) -> tuple[Path | None, str]:
    for name in ("README.md", "README.MD", "readme.md", "README", "README.rst"):
        p = candidate_dir / name
        if p.is_file():
            return p, _read(p, limit=120_000)
    return None, ""


def extract_readme_commands(readme_text: str) -> list[dict[str, Any]]:
    cmds: list[dict[str, Any]] = []
    in_fence = False
    fence_lang = ""
    for idx, raw in enumerate(str(readme_text or "").splitlines(), 1):
        line = raw.rstrip()
        if line.strip().startswith("```"):
            if not in_fence:
                in_fence = True
                fence_lang = line.strip().strip("`").strip().lower()
            else:
                in_fence = False
                fence_lang = ""
            continue
        if not in_fence:
            continue
        if fence_lang and fence_lang not in ("", "bash", "sh", "shell", "zsh", "console", "text", "terminal", "powershell", "pwsh", "cmd"):
            continue
        cmd = line.strip()
        if not cmd or cmd.startswith(("#", "//", "REM ")):
            continue
        cmd = re.sub(r"^\$\s+", "", cmd).strip()
        if not cmd:
            continue
        if not re.match(r"^(?:python3?|py|node|npm|npx|pnpm|yarn|pytest|uv|poetry|bash|sh|chmod\s+\+x|\./|make\b|\S+\.py\b)", cmd):
            continue
        cmds.append({"line": idx, "command": cmd})
    return cmds


def verify_readme_commands(
    candidate_dir: str | Path,
    commands: Any = None,
    *,
    timeout_s: float = 8.0,
    allow_exec_probes: bool = False,
) -> dict[str, Any]:
    """Execute the runnable commands declared in README when ``allow_exec_probes=True``."""
    root = Path(candidate_dir)
    out: dict[str, Any] = {"ok": True, "ran": [], "failed": [], "skipped": [], "truncated_count": 0}
    try:
        readme_path, readme = _readme_text(root)
        entries = list(commands or []) if commands is not None else extract_readme_commands(readme)
        if not allow_exec_probes:
            out["skipped_execution"] = True
            out["readme"] = str(readme_path.name) if readme_path else ""
            out["total_commands"] = len(entries)
            return out
        max_entries = 8
        out["total_commands"] = len(entries)
        out["truncated_count"] = max(0, len(entries) - max_entries)
        for entry in entries[:max_entries]:
            if isinstance(entry, dict):
                cmd = str(entry.get("command") or "")
                line = int(entry.get("line") or 0)
            else:
                cmd, line = str(entry or ""), 0
            cmd = cmd.strip()
            if not cmd:
                continue
            if _SAFE_CMD_SKIP_RE.search(cmd) or _CMD_PLACEHOLDER_RE.search(cmd):
                out["skipped"].append({"command": cmd, "line": line, "reason": "destructive or placeholder command"})
                continue
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "CI": "1"}
            exec_cmd = cmd
            import shlex as _shlex
            import shutil as _shutil
            if _shutil.which("python") is None:
                if os.name == "nt":
                    _py = subprocess.list2cmdline([sys.executable]) if sys.executable else "python3"
                else:
                    _py = _shlex.quote(sys.executable) if sys.executable else "python3"
                exec_cmd = re.sub(r"(^|[;&|]\s*)python(?=\s|$)", lambda m: f"{m.group(1)}{_py}", exec_cmd)
            try:
                _run_kw: dict[str, Any] = {
                    "shell": True,
                    "cwd": str(root),
                    "env": env,
                    "capture_output": True,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "timeout": max(1.0, float(timeout_s)),
                }
                if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
                    _run_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
                proc = subprocess.run(exec_cmd, **_run_kw)
                rec = {
                    "command": cmd,
                    "line": line,
                    "returncode": int(proc.returncode),
                    "ok": proc.returncode == 0,
                    "stdout_tail": (proc.stdout or "")[-1500:],
                    "stderr_tail": (proc.stderr or "")[-1500:],
                }
                out["ran"].append(rec)
                if proc.returncode != 0:
                    out["failed"].append(rec)
            except subprocess.TimeoutExpired:
                rec = {"command": cmd, "line": line, "returncode": -1, "ok": False, "stderr_tail": "timeout"}
                out["ran"].append(rec)
                out["failed"].append(rec)
            except Exception as exc:
                rec = {"command": cmd, "line": line, "returncode": -1, "ok": False, "stderr_tail": f"{type(exc).__name__}: {exc}"}
                out["ran"].append(rec)
                out["failed"].append(rec)
        out["ok"] = not out["failed"]
        out["readme"] = str(readme_path.name) if readme_path else ""
    except Exception as exc:
        out.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return out


def _cli_candidates(candidate_dir: Path) -> list[Path]:
    out: list[Path] = []
    for p in _iter_files(candidate_dir, exts=frozenset({".py"})):
        text = _read(p)
        if re.search(r"\bargparse\b|\bclick\b|\btyper\b|sys\.argv|__main__", text):
            out.append(p)
    return out


def verify_cli_commands(
    candidate_dir: str | Path,
    *,
    required_flags: Iterable[str] = (),
    timeout_s: float = 8.0,
    allow_exec_probes: bool = False,
) -> dict[str, Any]:
    """Run each discovered CLI with ``--help`` when ``allow_exec_probes=True``."""
    root = Path(candidate_dir)
    flags = [f for f in dict.fromkeys(str(x).strip() for x in required_flags if str(x).strip().startswith("--"))]
    out: dict[str, Any] = {"ok": True, "checked": [], "missing_flags": [], "failed": [], "truncated_count": 0}
    try:
        candidates = _cli_candidates(root)
        if not allow_exec_probes:
            out["skipped_execution"] = True
            out["total_candidates"] = len(candidates)
            return out
        max_cli = 6
        out["total_candidates"] = len(candidates)
        out["truncated_count"] = max(0, len(candidates) - max_cli)
        for path in candidates[:max_cli]:
            rel = _rel(root, path)
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            try:
                _cli_kw: dict[str, Any] = {
                    "cwd": str(root),
                    "env": env,
                    "capture_output": True,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "timeout": max(1.0, float(timeout_s)),
                }
                if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
                    _cli_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
                proc = subprocess.run([sys.executable, "-B", str(path), "--help"], **_cli_kw)
            except Exception as exc:
                out["failed"].append({"file": rel, "error": f"{type(exc).__name__}: {exc}"})
                continue
            text = (proc.stdout or "") + "\n" + (proc.stderr or "")
            rec = {"file": rel, "returncode": int(proc.returncode), "flags_expected": flags}
            if proc.returncode != 0 and text.strip():
                out["failed"].append({**rec, "stderr_tail": (proc.stderr or text)[-1500:]})
                continue
            missing = [f for f in flags if f not in text]
            if missing:
                out["missing_flags"].append({"file": rel, "missing": missing})
            out["checked"].append(rec)
        out["ok"] = not out["failed"] and not out["missing_flags"]
    except Exception as exc:
        out.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return out


# ---------------------------------------------------------------------------
# cohesion & operability audit
# ---------------------------------------------------------------------------

def _norm_func_body(node: ast.FunctionDef) -> str:
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr):
        val = getattr(body[0], "value", None)
        if isinstance(val, ast.Constant) and isinstance(val.value, str):
            body = body[1:]
    if not body:
        return ""
    try:
        mod = ast.Module(body=body, type_ignores=[])
        return ast.unparse(ast.fix_missing_locations(mod))
    except Exception:
        return ""


def cohesion_audit(
    candidate_dir: str | Path,
    *,
    requirement_text: str = "",
    run_commands: bool = True,
    builders_count: int = 1,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    """Find multi-builder style/doc seams, dead/duplicated helpers, and CLI/README drift."""
    root = Path(candidate_dir)
    result: dict[str, Any] = {
        "ok": True,
        "issues": [],
        "duplicated_helpers": [],
        "dead_helpers": [],
        "style_seams": [],
        "readme_commands": {"ok": True, "ran": [], "failed": [], "skipped": []},
        "cli": {"ok": True, "checked": [], "missing_flags": [], "failed": []},
        "builders_count": int(builders_count or 0),
        "cohesion_finisher_needed": False,
    }
    try:
        if not root.is_dir():
            result["ok"] = False
            result["error"] = f"candidate directory not found: {root}"
            return result
        py_files = _iter_files(root, exts=frozenset({".py"}))
        all_code = _iter_files(root, exts=_CODE_EXTS)
        bodies: dict[str, list[tuple[Path, str, int]]] = {}
        func_defs: list[tuple[Path, str, int]] = []
        private_defs: list[tuple[Path, str, int]] = []
        camel_hits: list[tuple[Path, str, int]] = []
        snake_seen = False
        tabs_files: list[tuple[Path, int]] = []
        spaces_seen = False
        for path in py_files:
            text = _read(path)
            rel = _rel(root, path)
            if re.search(r"^\t", text, re.M):
                tabs_files.append((path, _first_line_matching(path, r"^\t")))
            elif re.search(r"^ {4}", text, re.M):
                spaces_seen = True
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            for node in tree.body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                name = node.name
                func_defs.append((path, name, int(node.lineno)))
                if name.startswith("_") and not name.startswith("__"):
                    private_defs.append((path, name, int(node.lineno)))
                if isinstance(node, ast.FunctionDef):
                    if re.match(r"^[a-z]+[A-Z][A-Za-z0-9]*$", name):
                        camel_hits.append((path, name, int(node.lineno)))
                    elif "_" in name or name.islower():
                        snake_seen = True
                    norm = _norm_func_body(node)
                    if norm and len(norm) >= 24 and len(node.body) >= 2 and not name.startswith("__"):
                        bodies.setdefault(norm, []).append((path, name, int(node.lineno)))
        # Duplicated helpers (identical normalized bodies).
        for norm, group in bodies.items():
            if len(group) < 2:
                continue
            names = {g[1] for g in group}
            if len(names) == 1 and all(g[0] == group[0][0] for g in group):
                continue
            for path, name, line in group[1:]:
                rel = _rel(root, path)
                first = group[0]
                item = {
                    "type": "duplicated_helper",
                    "file": rel,
                    "line": line,
                    "function": name,
                    "duplicate_of": f"{_rel(root, first[0])}:{first[2]} {first[1]}",
                    "detail": f"duplicated helper body: {name}() duplicates {first[1]}() at {_rel(root, first[0])}:{first[2]}",
                }
                result["duplicated_helpers"].append(item)
                result["issues"].append(item)
        # Dead private helpers: referenced only at their own definition.
        corpus = "\n".join(_read(p) for p in _iter_files(root, exts=_CODE_EXTS, include_tests=True))
        corpus_tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", corpus)
        counts: dict[str, int] = {}
        for tok in corpus_tokens:
            counts[tok] = counts.get(tok, 0) + 1
        for path, name, line in private_defs:
            if counts.get(name, 0) <= 1:
                rel = _rel(root, path)
                item = {
                    "type": "dead_helper",
                    "file": rel,
                    "line": line,
                    "function": name,
                    "detail": f"unreferenced private helper: {name}() has zero call sites",
                }
                result["dead_helpers"].append(item)
                result["issues"].append(item)
        # Style seams: mixed camelCase/snake_case, tabs/spaces, print vs logging.
        if camel_hits and snake_seen:
            for path, name, line in camel_hits[:4]:
                item = {
                    "type": "style_seam",
                    "file": _rel(root, path),
                    "line": line,
                    "detail": f"mixed function naming styles: camelCase {name}() among snake_case modules",
                }
                result["style_seams"].append(item)
                result["issues"].append(item)
        if tabs_files and spaces_seen:
            for path, line in tabs_files[:3]:
                item = {
                    "type": "style_seam",
                    "file": _rel(root, path),
                    "line": line,
                    "detail": "mixed indentation: tab-indented module among space-indented modules",
                }
                result["style_seams"].append(item)
                result["issues"].append(item)
        code_all = "\n".join(_read(p) for p in all_code)
        if re.search(r"\bprint\(", code_all) and re.search(r"\blogging\.|\blogger\.|getLogger\(", code_all):
            item = {
                "type": "style_seam",
                "file": _rel(root, all_code[0]) if all_code else "",
                "line": 1,
                "detail": "mixed output conventions: print() debugging alongside logging across contributed modules",
            }
            result["style_seams"].append(item)
            result["issues"].append(item)
        # README / CLI operability.
        readme_path, readme_text = _readme_text(root)
        result["readme_present"] = readme_path is not None
        if readme_path is not None:
            required_flags = re.findall(r"--[a-zA-Z][a-zA-Z0-9-]*", (str(requirement_text or "") + "\n" + readme_text))
            result["cli"] = verify_cli_commands(
                root, required_flags=required_flags, timeout_s=timeout_s, allow_exec_probes=run_commands,
            )
            if run_commands:
                result["readme_commands"] = verify_readme_commands(
                    root, timeout_s=timeout_s, allow_exec_probes=True,
                )
            else:
                result["readme_commands"] = {"ok": True, "ran": [], "failed": [], "skipped": [], "skipped_execution": True}
            _readme_cmd_obj: Any = result["readme_commands"]
            _readme_cmd_report: dict[str, Any] = _readme_cmd_obj if isinstance(_readme_cmd_obj, dict) else {}
            for rec in _readme_cmd_report.get("failed") or []:
                item = {
                    "type": "readme_command_failed",
                    "file": "README.md",
                    "line": int(rec.get("line") or 1),
                    "detail": f"README command failed (exit {rec.get('returncode')}): {rec.get('command')} :: {(rec.get('stderr_tail') or rec.get('stdout_tail') or '')[:200]}",
                    "command": rec.get("command"),
                }
                result["issues"].append(item)
            for rec in result["cli"].get("missing_flags") or []:
                item = {
                    "type": "cli_missing_flag",
                    "file": rec.get("file") or "CLI",
                    "line": 1,
                    "detail": f"CLI --help omits declared flag(s): {', '.join(rec.get('missing') or [])}",
                }
                result["issues"].append(item)
            for rec in result["cli"].get("failed") or []:
                item = {
                    "type": "cli_not_runnable",
                    "file": rec.get("file") or "CLI",
                    "line": 1,
                    "detail": f"CLI --help failed: {rec.get('error') or rec.get('stderr_tail') or rec.get('returncode')}",
                }
                result["issues"].append(item)
        web_issues = [i for i in result["issues"] if i["type"] in ("readme_command_failed", "cli_missing_flag", "cli_not_runnable")]
        result["ok"] = not result["issues"]
        result["operability_ok"] = not web_issues
        result["cohesion_finisher_needed"] = cohesion_finisher_needed(result, builders_count)
    except Exception as exc:
        result["ok"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def cohesion_finisher_needed(report: Any, builders_count: int = 0) -> bool:
    """True only when >=2 builders contributed and real style/doc/dead/duplicated seams exist."""
    try:
        if int(builders_count or 0) < 2:
            return False
        if not isinstance(report, dict):
            return False
        if report.get("duplicated_helpers") or report.get("dead_helpers") or report.get("style_seams"):
            return True
        for issue in report.get("issues") or []:
            if isinstance(issue, dict) and issue.get("type") in ("style_seam", "dead_helper", "duplicated_helper", "doc_seam"):
                return True
        return False
    except Exception:
        return False


def cohesion_finisher_brief(report: Any, *, builders_count: int = 0, limit: int = 8) -> str:
    """A compact single-turn directive for the fast Cohesion Finisher pass."""
    issues: list[str] = []
    if isinstance(report, dict):
        for item in (report.get("issues") or [])[:limit]:
            if not isinstance(item, dict):
                continue
            loc = f"{item.get('file') or '?'}:{int(item.get('line') or 1)}"
            issues.append(f"- {loc} — {item.get('detail') or item.get('type')}")
    if not issues:
        return ""
    return (
        "Cohesion Finisher (single fast turn, "
        f"{int(builders_count or 0)} builders contributed): fix only these seams in the candidate tree, "
        "keep all behavior and tests unchanged, then return the touched paths:\n" + "\n".join(issues)
    )


# ---------------------------------------------------------------------------
# top-level audit
# ---------------------------------------------------------------------------

def _dedupe_findings(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, int, str]] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        key = (str(item.get("class")), str(item.get("file")), int(item.get("line") or 0), str(item.get("detail"))[:80])
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def audit(
    candidate_dir: str | Path,
    source_text: Any = "",
    *,
    source_name: str = "spec",
    builder_tests: Any = None,
    run_probes: bool = True,
    run_readme: bool = True,
    builders_count: int = 1,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    """Run Source-Obligation Falsification + Cohesion audit over a candidate worktree.

    Returns ``{"ok", "verdict", "obligations", "untested_obligations", "findings",
    "falsifiers", "probes", "cohesion", "cohesion_finisher"}``.  ``verdict`` is
    ``"FAIL"`` with exact ``file:line`` falsifiers when any adversarial probe finds
    a violated source clause; otherwise ``"PASS"``.
    """
    result: dict[str, Any] = {
        "ok": False,
        "verdict": "FAIL",
        "source": str(source_name or "spec"),
        "obligations": [],
        "untested_obligations": [],
        "targeted_untested_ids": [],
        "findings": [],
        "falsifiers": [],
        "probes": [],
        "cohesion": {},
        "cohesion_finisher": {"needed": False, "brief": "", "turns": 1},
        "obligation_checklist": list(OBLIGATION_CHECKLIST),
    }
    try:
        root = Path(candidate_dir)
        if not root.is_dir():
            result["error"] = f"candidate directory not found: {root}"
            return result
        obligations = extract_obligations(source_text, source_name=source_name)
        result["obligations"] = obligations
        _test_files, tests_text = _test_text(root, builder_tests)
        gaps = find_untested_obligations(obligations, tests_text)
        result["untested_obligations"] = gaps
        result["targeted_untested_ids"] = [str(g.get("id")) for g in gaps]
        findings: list[dict[str, Any]] = []
        probes: list[dict[str, Any]] = []
        if run_probes:
            for fn, kwargs in (
                (_probe_db_init, {}),
                (_probe_ordering, {}),
                (_probe_multi_violation_precedence, {}),
                (_probe_negative_output, {}),
                (_probe_sigterm, {}),
                (_probe_concurrency, {"timeout_s": timeout_s}),
            ):
                try:
                    fnd, info = fn(root, obligations, **kwargs)
                except Exception as exc:
                    fnd, info = [], {"name": getattr(fn, "__name__", "probe"), "executed": False, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
                findings.extend(fnd)
                probes.append(info)
        findings = _dedupe_findings(findings)
        cohesion = cohesion_audit(
            root,
            requirement_text=str(source_text or "") if not isinstance(source_text, Path) else _read(source_text),
            run_commands=run_readme,
            builders_count=builders_count,
            timeout_s=timeout_s,
        )
        # README/CLI execution failures are operability falsifiers too.
        for item in cohesion.get("issues") or []:
            if item.get("type") in ("readme_command_failed", "cli_missing_flag", "cli_not_runnable"):
                clause_ob = next(
                    (o for o in obligations if o.get("class") == "quantitative_completeness" and re.search(r"CLI|README|command", str(o.get("clause") or ""), re.I)),
                    None,
                )
                findings.append(
                    {
                        "class": "quantitative_completeness" if clause_ob else "operability",
                        "obligation_id": str((clause_ob or {}).get("id") or ""),
                        "source": str((clause_ob or {}).get("source") or source_name or "spec"),
                        "source_line": int((clause_ob or {}).get("line") or 0),
                        "source_clause": str((clause_ob or {}).get("clause") or "README/CLI commands must run as documented"),
                        "file": str(item.get("file") or "README.md"),
                        "line": int(item.get("line") or 1),
                        "detail": str(item.get("detail") or ""),
                        "probe": "cohesion_operability",
                        "falsifier": f"{item.get('file') or 'README.md'}:{int(item.get('line') or 1)} — {item.get('detail')}",
                    }
                )
        findings = _dedupe_findings(findings)
        result["findings"] = findings
        result["falsifiers"] = [str(f.get("falsifier") or "") for f in findings]
        result["probes"] = probes
        result["cohesion"] = cohesion
        finisher_needed = cohesion_finisher_needed(cohesion, builders_count)
        brief = cohesion_finisher_brief(cohesion, builders_count=builders_count) if finisher_needed else ""
        result["cohesion_finisher"] = {"needed": finisher_needed, "brief": brief, "turns": 1}
        result["config"] = {
            "candidate_dir": str(root),
            "run_probes": bool(run_probes),
            "run_readme": bool(run_readme),
            "builders_count": int(builders_count or 0),
        }
        result["verdict"] = "FAIL" if findings else "PASS"
        result["ok"] = not findings
    except Exception as exc:
        result["ok"] = False
        result["verdict"] = "FAIL"
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def run_obligation_audit(candidate_dir: str | Path, source_text: Any = "", **kwargs: Any) -> dict[str, Any]:
    """Alias used by verification integration; full report from :func:`audit`."""
    return audit(candidate_dir, source_text, **kwargs)


def obligation_audit(candidate_dir: str | Path, source_text: Any = "", **kwargs: Any) -> dict[str, Any]:
    """Short alias for :func:`audit`."""
    return audit(candidate_dir, source_text, **kwargs)


def verify_obligations(candidate_dir: str | Path, source_text: Any = "", **kwargs: Any) -> dict[str, Any]:
    """Alias kept for callers that name the verifier pass."""
    return audit(candidate_dir, source_text, **kwargs)


__all__ = [
    "MULTI_VIOLATION_PRECEDENCE_GUIDANCE",
    "OBLIGATION_CHECKLIST",
    "OBLIGATION_CLASSES",
    "OBLIGATION_CLASS_LABELS",
    "audit",
    "cohesion_audit",
    "cohesion_finisher_brief",
    "cohesion_finisher_needed",
    "extract_obligations",
    "extract_readme_commands",
    "find_untested_obligations",
    "obligation_audit",
    "run_obligation_audit",
    "verify_cli_commands",
    "verify_obligations",
    "verify_readme_commands",
]

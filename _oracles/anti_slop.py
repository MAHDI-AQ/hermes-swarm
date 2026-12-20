"""Anti-slop scrubber for generic LLM filler (Wave 28.11).

Reads project rules from ``.swarm/rubrics/anti-slop.md`` on top of a small
built-in list of high-frequency filler phrases (``"It's important to note that"``,
``"delve into"``, ``"in today's fast-paced world"``, ...).  Fenced code blocks are
never touched, so a prompt or example containing the phrase is left intact.

Public helpers never raise: an unreadable rubric degrades to the built-in rules.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

_FENCE_RE = re.compile(r"(^```.*?^```\s*$|^~~~.*?^~~~\s*$)", re.MULTILINE | re.DOTALL)
_INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)

#: (rule_id, pattern, replacement, note)
#: Common everyday technical words (``utilize``, ``in order to``) live in
#: ``STRICT_EXTRA_RULES`` so default prose scans avoid false positives on docs.
DEFAULT_RULES: tuple[tuple[str, str, str, str], ...] = (
    ("important_to_note", r"(?i)\bit(?:'s| is) important to note that\s+", "", "filler opener"),
    ("worth_noting", r"(?i)\bit is worth noting that\s+", "", "filler opener"),
    ("fast_paced", r"(?i)\bin today'?s fast[- ]paced (?:world|digital landscape|environment)[,:]?\s*", "", "cliché opener"),
    ("dive_in", r"(?i)\b(?:let'?s|let us)\s+dive\s+(?:in|into)\b[:.,]?\s*", "", "filler opener"),
    ("delve", r"(?i)\bdelve into\b", "explore", "LLM tell"),
    ("tapestry", r"(?i)\b(?:rich|complex|intricate)\s+tapestry of\b", "mix of", "LLM tell"),
    ("navigate_complexities", r"(?i)\bnavigat(?:e|ing) the (?:complexities|complexity) of\b", "handle", "LLM tell"),
    ("unlock_potential", r"(?i)\bunlock(?:ing)? the (?:full )?potential of\b", "improving", "LLM tell"),
    ("game_changer", r"(?i)\bgame[- ]changer(?:s)?\b", "change", "hype word"),
    ("cutting_edge", r"(?i)\bcutting[- ]edge\b", "modern", "hype word"),
    ("seamlessly", r"(?i)\bseamlessly\b", "cleanly", "hype adverb"),
    ("leverage_verb", r"(?i)\bleverag(?:e|es|ed|ing)\b", "use", "corporate filler"),
    ("needless_to_say", r"(?i)\bneedless to say,?\s*", "", "filler opener"),
    ("at_the_end_of_the_day", r"(?i)\bat the end of the day,?\s*", "", "cliché"),
    ("in_conclusion", r"(?i)\bin conclusion,?\s*", "", "filler transition"),
    ("overall_intro", r"(?i)(^|\n)\s*Overall,\s+", r"\1", "filler transition"),
    ("plays_crucial_role", r"(?i)\bplays? a (?:crucial|vital|pivotal) role in\b", "matters for", "hype phrase"),
    ("testament_to", r"(?i)\bis a testament to\b", "shows", "hype phrase"),
    ("embark_journey", r"(?i)\bembark(?:ing)? on a journey\b", "start", "cliché"),
    ("plethora", r"(?i)\ba plethora of\b", "many", "wordy filler"),
)

#: Optional editorial rules trimmed from ``DEFAULT_RULES`` to prevent false
#: positives on technical docs; callers can opt in explicitly.
STRICT_EXTRA_RULES: tuple[tuple[str, str, str, str], ...] = (
    ("utilize", r"(?i)\butiliz(?:e|es|ed|ing)\b", "use", "wordy filler"),
    ("in_order_to", r"(?i)\bin order to\b", "to", "wordy filler"),
)

_SENTENCE_START_RE = re.compile(r"(^|[.!?]\s+|\n\s*(?:[-*+]\s+)?)([a-z])")


def _compile_rule(rule_id: str, pattern: str, replacement: str, note: str = "") -> dict[str, Any] | None:
    try:
        return {
            "id": rule_id,
            "pattern": pattern,
            "regex": re.compile(pattern, re.MULTILINE),
            "replacement": replacement,
            "note": note,
        }
    except re.error:
        return None


def default_rules() -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for rule_id, pattern, replacement, note in DEFAULT_RULES:
        compiled = _compile_rule(rule_id, pattern, replacement, note)
        if compiled is not None:
            rules.append(compiled)
    return rules


def _parse_custom_rules(text: str) -> tuple[list[dict[str, Any]], bool]:
    """Parse bullet lines from ``anti-slop.md`` into custom rules."""
    rules: list[dict[str, Any]] = []
    replace_defaults = bool(re.search(r"^\s*replace_defaults\s*:\s*true\b", text or "", re.I | re.M))
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("```"):
            continue
        if line.startswith(("-", "*", "+")):
            line = line[1:].strip()
        elif not re.match(r"^(?:pattern|regex|phrase)\s*:", line, re.I):
            continue
        explicit_regex = False
        low = line.lower()
        if low.startswith("pattern:"):
            line, explicit_regex = line.split(":", 1)[1].strip(), True
        elif low.startswith("regex:"):
            line, explicit_regex = line.split(":", 1)[1].strip(), True
        elif low.startswith("phrase:"):
            line = line.split(":", 1)[1].strip()
        if not line:
            continue
        if len(line) >= 2 and line[0] == line[-1] and line[0] in ("'", '"', "`"):
            line = line[1:-1]
        if explicit_regex:
            compiled = _compile_rule(f"custom_{len(rules) + 1}", line, "", "custom rubric rule")
        else:
            pat = re.escape(line)
            if line[0].isalnum() or line[0] == "_":
                pat = r"\b" + pat
            if line[-1].isalnum() or line[-1] == "_":
                pat = pat + r"\b"
            compiled = _compile_rule(f"custom_{len(rules) + 1}", pat, "", "custom rubric phrase")
        if compiled is not None:
            rules.append(compiled)
    return rules, replace_defaults


def load_rules(project_root: Any = "", *, custom_text: str | None = None) -> list[dict[str, Any]]:
    """Built-in rules plus project overrides from ``.swarm/rubrics/anti-slop.md``."""
    try:
        text = custom_text
        if text is None:
            root = str(project_root or "").strip()
            if root:
                path = Path(root) / ".swarm" / "rubrics" / "anti-slop.md"
                if path.is_file():
                    text = path.read_text(encoding="utf-8", errors="replace")
        if not text:
            return default_rules()
        custom, replace_defaults = _parse_custom_rules(text)
        return custom if replace_defaults else [*default_rules(), *custom]
    except Exception:
        return default_rules()


def _segments(text: str) -> list[tuple[bool, str]]:
    """Split text into ``(is_code, chunk)`` pairs protecting fenced and inline code."""
    out: list[tuple[bool, str]] = []
    pos = 0
    for match in _FENCE_RE.finditer(text):
        if match.start() > pos:
            prose = text[pos:match.start()]
            ipos = 0
            for imatch in _INLINE_CODE_RE.finditer(prose):
                if imatch.start() > ipos:
                    out.append((False, prose[ipos:imatch.start()]))
                out.append((True, imatch.group(0)))
                ipos = imatch.end()
            if ipos < len(prose):
                out.append((False, prose[ipos:]))
        out.append((True, match.group(0)))
        pos = match.end()
    if pos < len(text):
        prose = text[pos:]
        ipos = 0
        for imatch in _INLINE_CODE_RE.finditer(prose):
            if imatch.start() > ipos:
                out.append((False, prose[ipos:imatch.start()]))
            out.append((True, imatch.group(0)))
            ipos = imatch.end()
        if ipos < len(prose):
            out.append((False, prose[ipos:]))
    return out or [(False, text)]


def scan(text: Any, *, rules: Iterable[dict[str, Any]] | None = None, project_root: Any = "") -> dict[str, Any]:
    """Report anti-slop matches outside fenced code blocks."""
    try:
        source = str(text or "")
        active = list(rules) if rules is not None else load_rules(project_root)
        findings: list[dict[str, Any]] = []
        base = 0
        for is_code, chunk in _segments(source):
            if is_code:
                base += len(chunk)
                continue
            for rule in active:
                for match in rule["regex"].finditer(chunk):
                    start = base + match.start() if base >= 0 else match.start()
                    line_no = source.count("\n", 0, start) + 1
                    findings.append({
                        "rule": rule["id"],
                        "pattern": rule["pattern"],
                        "match": match.group(0),
                        "note": rule.get("note", ""),
                        "start": start,
                        "end": start + len(match.group(0)),
                        "line": line_no,
                    })
            base += len(chunk)
        findings.sort(key=lambda f: (f["start"], f["rule"]))
        return {
            "ok": not findings,
            "count": len(findings),
            "findings": findings,
            "rules_used": len(active),
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {"ok": False, "error": f"anti-slop scan failed: {exc}", "count": 0, "findings": []}


def _tidy_prose(text: str) -> str:
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" +([,.;:!?])", r"\1", text)
    text = re.sub(r"\n[ \t]+\n", "\n\n", text)
    return text


def _capitalize_sentence_starts(text: str) -> str:
    def _up(match: re.Match[str]) -> str:
        return match.group(1) + match.group(2).upper()

    # Only touch prose segments; call per segment externally.
    return _SENTENCE_START_RE.sub(_up, text)


def strip_slop(
    text: Any,
    *,
    rules: Iterable[dict[str, Any]] | None = None,
    project_root: Any = "",
    tidy: bool = True,
) -> dict[str, Any]:
    """Remove/replace generic filler outside code fences and return the cleanup report."""
    try:
        source = str(text or "")
        active = list(rules) if rules is not None else load_rules(project_root)
        pieces: list[str] = []
        findings: list[dict[str, Any]] = []
        for is_code, chunk in _segments(source):
            if is_code:
                pieces.append(chunk)
                continue
            cleaned = chunk
            for rule in active:
                regex = rule["regex"]
                replacement = rule.get("replacement", "")

                def _sub(match: re.Match[str], _rule: dict[str, Any], _replacement: str) -> str:
                    findings.append({
                        "rule": _rule["id"],
                        "pattern": _rule["pattern"],
                        "match": match.group(0),
                        "note": _rule.get("note", ""),
                    })
                    return _replacement

                cleaned = regex.sub(lambda m, r=rule, rep=replacement: _sub(m, r, rep), cleaned)
            pieces.append(cleaned)
        cleaned_text = "".join(pieces)
        # Preserve code fence, inline code, and untouched prose segments verbatim;
        # tidy/capitalize only prose segments that were actually modified.
        if tidy and findings:
            rebuilt: list[str] = []
            for (is_code, orig_chunk), mod_chunk in zip(_segments(source), pieces):
                if is_code or mod_chunk == orig_chunk:
                    rebuilt.append(mod_chunk)
                else:
                    c = _tidy_prose(mod_chunk)
                    c = _capitalize_sentence_starts(c)
                    rebuilt.append(c)
            cleaned_text = "".join(rebuilt)
        return {
            "ok": True,
            "changed": cleaned_text != source,
            "cleaned": cleaned_text,
            "text": cleaned_text,
            "removed": len(findings),
            "findings": findings,
            "rules_used": len(active),
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "ok": False,
            "error": f"anti-slop strip failed: {exc}",
            "changed": False,
            "cleaned": str(text or ""),
            "text": str(text or ""),
            "removed": 0,
            "findings": [],
        }


__all__ = [
    "DEFAULT_RULES",
    "STRICT_EXTRA_RULES",
    "default_rules",
    "load_rules",
    "scan",
    "strip_slop",
]

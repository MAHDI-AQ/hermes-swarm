"""Fabrication forensics: verify prose claims against captured tool spans (Wave 28.11).

A draft's URLs, quoted strings, and statistics are checked against the text of
the tool outputs that actually ran (``spans``).  Unsupported claims are never
silently accepted: they receive an inline ``[Estimate]`` (stats) or
``[Assumption]`` (quotes/URLs) badge, and every claim produces a Confidence Card
explaining its status, confidence, and supporting sources.

Never raises; malformed spans just contribute nothing to the corpus.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_QUOTE_RE = re.compile(r"\"([^\"\n]{12,400})\"|“([^”\n]{12,400})”")
_STAT_RE = re.compile(
    r"(?P<currency>\$\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion|thousand|bn|m|k)\b)?)"
    r"|(?P<percent>\d[\d,]*(?:\.\d+)?\s?%)"
    r"|(?P<scale>\d[\d,]*(?:\.\d+)?\s+(?:million|billion|thousand)\b)"
    r"|(?P<grouped>\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b)",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_FENCE_RE = re.compile(r"(^```.*?^```\s*$|^~~~.*?^~~~\s*$)", re.MULTILINE | re.DOTALL)
_TRAILING_PUNCT = ".,;:!?)]}"
_BADGE_RE = re.compile(
    r"^\s*(?:\[Estimate\]|\[Assumption\]|\[Estimate\s*/\s*Assumption\]|\[Estimate/Assumption\])"
)
_BADGE_TEXT = {
    "stat": "[Estimate]",
    "quote": "[Assumption]",
    "url": "[Assumption]",
}
_SPAN_TEXT_KEYS = ("text", "content", "output", "result", "body", "quote", "value", "snippet")


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _span_entry(span: Any) -> tuple[str, str]:
    """Return ``(source_name, text)`` for one span (str or dict)."""
    if isinstance(span, dict):
        name = str(span.get("source") or span.get("url") or span.get("path") or span.get("id") or "span")
        parts: list[str] = []
        for key in _SPAN_TEXT_KEYS:
            value = span.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(value)
            elif isinstance(value, (list, tuple)):
                parts.extend(str(v) for v in value if str(v or "").strip())
        if not parts:
            for value in span.values():
                if isinstance(value, str) and value.strip():
                    parts.append(value)
        return name, "\n".join(parts)
    return "span", str(span or "")


def build_corpus(spans: Iterable[Any]) -> tuple[str, str, set[str], list[tuple[str, str]]]:
    """Return ``(corpus_lower_ws, corpus_raw, numeric_tokens, sources)``."""
    sources: list[tuple[str, str]] = []
    for raw in spans or ():
        if raw is None:
            continue
        name, text = _span_entry(raw)
        if text.strip():
            sources.append((name, text))
    corpus_raw = "\n".join(text for _, text in sources)
    corpus_norm = _norm_ws(corpus_raw)
    tokens: set[str] = set()
    for match in _NUMBER_RE.finditer(corpus_raw):
        tokens.add(match.group(0).replace(",", ""))
    return corpus_norm, corpus_raw, tokens, sources


def _segments(text: str) -> list[tuple[bool, int, str]]:
    out: list[tuple[bool, int, str]] = []
    pos = 0
    for match in _FENCE_RE.finditer(text):
        if match.start() > pos:
            out.append((False, pos, text[pos:match.start()]))
        out.append((True, match.start(), match.group(0)))
        pos = match.end()
    if pos < len(text):
        out.append((False, pos, text[pos:]))
    return out or [(False, 0, text)]


def _clean_url(url: str) -> str:
    cleaned = url.rstrip(_TRAILING_PUNCT)
    while cleaned.endswith(")") and cleaned.count(")") > cleaned.count("("):
        cleaned = cleaned[:-1]
    return cleaned


def _extract(text: str) -> list[dict[str, Any]]:
    claims: list[dict[str, Any]] = []
    for is_code, offset, chunk in _segments(text):
        if is_code:
            continue
        for match in _URL_RE.finditer(chunk):
            raw = match.group(0)
            cleaned = _clean_url(raw)
            start = offset + match.start()
            claims.append({"kind": "url", "claim": cleaned, "start": start, "end": start + len(cleaned)})
        for match in _QUOTE_RE.finditer(chunk):
            quote = match.group(1) or match.group(2) or ""
            claims.append({
                "kind": "quote",
                "claim": quote.strip(),
                "start": offset + match.start(1) if match.group(1) is not None else offset + match.start(2),
                "end": offset + match.end(1) if match.group(1) is not None else offset + match.end(2),
            })
        for match in _STAT_RE.finditer(chunk):
            raw = match.group(0)
            claims.append({
                "kind": "stat",
                "claim": raw.strip(),
                "start": offset + match.start(),
                "end": offset + match.end(),
            })
    # Drop nested duplicate stats inside a quote (the quote itself is the claim).
    claim_spans = [(c["start"], c["end"]) for c in claims if c["kind"] == "quote"]
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()
    for item in sorted(claims, key=lambda c: (c["start"], -c["end"])):
        key = (item["kind"], item["start"], item["end"])
        if key in seen:
            continue
        if item["kind"] == "stat":
            if any(qs <= item["start"] and item["end"] <= qe for qs, qe in claim_spans):
                continue
        seen.add(key)
        out.append(item)
    return out


def _match_source(kind: str, claim: str, corpus_norm: str, raw: str, tokens: set[str], sources: list[tuple[str, str]]) -> tuple[bool, list[str]]:
    matched_sources: list[str] = []
    if kind == "url":
        target = _norm_ws(claim).rstrip("/")
        hit = target in corpus_norm or _norm_ws(claim) in corpus_norm
        if hit:
            host_path = target.split("://", 1)[-1]
            for name, text in sources:
                if target in _norm_ws(text) or host_path in _norm_ws(text):
                    if name not in matched_sources:
                        matched_sources.append(name)
        return hit, matched_sources
    if kind == "quote":
        target = _norm_ws(claim)
        hit = bool(target) and target in corpus_norm
        if hit:
            for name, text in sources:
                if target in _norm_ws(text) and name not in matched_sources:
                    matched_sources.append(name)
        return hit, matched_sources
    # stat: require unit/currency/scale proximity when the claim specifies one
    # so "$42 million" does not falsely match an unrelated "port 42".
    nums = [m.group(0).replace(",", "") for m in _NUMBER_RE.finditer(claim)]
    unit_m = re.search(
        r"(\$|€|£|%|\b(?:million|billion|thousand|percent|pct|ms|sec|seconds|gb|mb|kb)\b)",
        claim,
        re.IGNORECASE,
    )
    if unit_m and nums:
        unit_tok = unit_m.group(1).lower()
        def _has_unit_match(text_blob: str) -> bool:
            norm = _norm_ws(text_blob).lower()
            for n in nums:
                pat = re.escape(n)
                escaped_u = re.escape(unit_tok)
                if not re.search(
                    rf"(?:{escaped_u}\s{{0,8}}{pat}|{pat}\s{{0,8}}{escaped_u})",
                    norm,
                    re.IGNORECASE,
                ):
                    return False
            return True
        hit = _has_unit_match(raw)
        if hit:
            for name, text in sources:
                if _has_unit_match(text) and name not in matched_sources:
                    matched_sources.append(name)
        return hit, matched_sources
    hit = bool(nums) and all(n in tokens for n in nums)
    if hit:
        for name, text in sources:
            text_nums = {m.group(0).replace(",", "") for m in _NUMBER_RE.finditer(text)}
            if all(n in text_nums for n in nums) and name not in matched_sources:
                matched_sources.append(name)
    return hit, matched_sources


def verify_claims(text: Any, spans: Iterable[Any] = (), *, badge: bool = True) -> dict[str, Any]:
    """Verify URLs/quotes/stats in ``text`` against captured tool spans.

    Returns per-claim status, Confidence Cards, and ``annotated`` text where
    unsupported stats get ``[Estimate]`` and unsupported quotes/URLs get
    ``[Assumption]`` (an existing badge is never duplicated).
    """
    try:
        source = str(text or "")
        corpus_norm, corpus_raw, tokens, sources = build_corpus(spans or ())
        claims = _extract(source)
        out_claims: list[dict[str, Any]] = []
        insertions: list[tuple[int, str]] = []
        for idx, item in enumerate(claims, 1):
            kind = item["kind"]
            supported, matched_sources = _match_source(kind, item["claim"], corpus_norm, corpus_raw, tokens, sources)
            existing = _BADGE_RE.match(source[item["end"]:])
            already_badged = bool(existing)
            badge_text = "" if supported else _BADGE_TEXT.get(kind, "[Assumption]")
            if supported:
                status = "supported"
                confidence = 1.0
            elif already_badged:
                status = "assumed"
                confidence = 0.5
            else:
                status = "unsupported"
                confidence = 0.35 if kind == "stat" else 0.3
            record = {
                "id": f"F{idx}",
                "kind": kind,
                "claim": item["claim"],
                "status": status,
                "supported": bool(supported),
                "already_badged": already_badged,
                "badge": "" if supported else badge_text,
                "confidence": confidence,
                "sources": matched_sources,
                "start": item["start"],
                "end": item["end"],
            }
            out_claims.append(record)
            if badge and not supported and not already_badged and badge_text:
                insertions.append((item["end"], f" {badge_text}"))

        annotated = source
        for position, addition in sorted(insertions, key=lambda x: x[0], reverse=True):
            annotated = annotated[:position] + addition + annotated[position:]

        cards = [
            {
                "id": c["id"],
                "title": f"{c['kind'].upper()} · {c['claim'][:80]}",
                "claim": c["claim"],
                "kind": c["kind"],
                "status": c["status"],
                "confidence": c["confidence"],
                "badge": c["badge"],
                "evidence": c["sources"],
            }
            for c in out_claims
        ]
        unsupported = [c for c in out_claims if not c["supported"]]
        return {
            "ok": not unsupported,
            "checked": len(out_claims),
            "supported": len(out_claims) - len(unsupported),
            "unsupported": len(unsupported),
            "claims": out_claims,
            "cards": cards,
            "annotated": annotated,
            "sources": [name for name, _ in sources],
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "ok": False,
            "error": f"forensics failed: {exc}",
            "checked": 0,
            "supported": 0,
            "unsupported": 0,
            "claims": [],
            "cards": [],
            "annotated": str(text or ""),
            "sources": [],
        }


def confidence_cards(text_or_result: Any, spans: Iterable[Any] = ()) -> list[dict[str, Any]]:
    """Confidence Cards for a draft (or reuse an existing verify result)."""
    if isinstance(text_or_result, dict):
        cards = text_or_result.get("cards")
        return list(cards) if isinstance(cards, list) else []
    return list(verify_claims(text_or_result, spans).get("cards") or [])


def render_cards_markdown(cards: Iterable[Any]) -> str:
    """Render Confidence Cards as a compact Markdown appendix."""
    lines = ["## Confidence Cards", ""]
    for card in cards or ():
        if not isinstance(card, dict):
            continue
        evidence = ", ".join(card.get("evidence") or []) or "none"
        lines.append(
            f"- **{card.get('id') or ''} {card.get('kind') or 'claim'}** "
            f"({card.get('status') or 'unknown'}, confidence {card.get('confidence', 0):.2f}): "
            f"{card.get('claim') or ''} — sources: {evidence}"
            + (f" {card.get('badge')}" if card.get("badge") else "")
        )
    return "\n".join(lines).rstrip() + "\n"


def badge_summary(result: dict[str, Any]) -> str:
    """Short one-line summary suitable for an oracle check detail."""
    if not isinstance(result, dict):
        return ""
    if result.get("error"):
        return str(result["error"])
    unsupported = [
        c for c in (result.get("claims") or ())
        if isinstance(c, dict) and not c.get("supported")
    ]
    first = str(unsupported[0].get("claim") or "")[:60] if unsupported else ""
    return (
        f"{result.get('checked', 0)} claims, {result.get('supported', 0)} supported, "
        f"{result.get('unsupported', 0)} unsupported"
        + (f" (first: {first})" if result.get("unsupported") and first else "")
    )


__all__ = [
    "build_corpus",
    "verify_claims",
    "confidence_cards",
    "render_cards_markdown",
    "badge_summary",
]

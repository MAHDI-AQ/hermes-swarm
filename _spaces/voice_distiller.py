"""Voice distiller for 3–10 user writing samples (Wave 28.11).

``/swarm learn-voice <paths>`` (CLI deferred to a surface segment) feeds 3–10
sample files here; the deterministic profile is rendered to
``<project>/.swarm/rubrics/voice.md`` so the 3-layer cascade and the dynamic
rubric generator can apply the user's actual voice instead of generic prose.

Pure stdlib, no LLM calls, no personal-path retention in the rendered file.
Every public helper returns plain data and never raises.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

MIN_SAMPLES = 3
MAX_SAMPLES = 10
MAX_SAMPLE_BYTES = 512 * 1024

SAMPLE_EXTENSIONS = (".md", ".markdown", ".txt", ".text", ".rst", ".html", ".htm")

_STOPWORDS = frozenset({
    "the", "and", "for", "that", "with", "this", "from", "have", "will", "your",
    "about", "into", "over", "under", "they", "them", "their", "there", "here",
    "what", "when", "where", "which", "while", "would", "could", "should", "been",
    "being", "were", "was", "are", "is", "it", "its", "as", "at", "by", "be", "to",
    "of", "in", "on", "or", "an", "a", "if", "but", "not", "we", "you", "our", "us",
    "i", "my", "me", "he", "she", "his", "her", "has", "had", "do", "does", "did",
    "can", "may", "might", "must", "just", "also", "than", "then", "so", "such",
    "more", "most", "some", "any", "all", "each", "very", "too", "up", "out", "no",
})
_CONTRACTION_RE = re.compile(r"\b\w+(?:['’](?:t|re|ve|ll|d|m|s))\b", re.IGNORECASE)
_FENCE_RE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def _clean_sample_text(raw: Any) -> str:
    text = str(raw or "")
    # Strip fenced code so literals do not distort voice metrics.
    text = _FENCE_RE.sub("", text)
    return text.strip()


def _samples_from(raw_samples: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for item in raw_samples or ():
        if isinstance(item, dict):
            text = item.get("text") or item.get("content") or ""
        else:
            text = item
        cleaned = _clean_sample_text(text)
        if cleaned:
            out.append(cleaned)
    return out


def _sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(text or "") if p.strip()]
    return parts


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9'’\-]*", str(text or ""))


def _pct(value: float) -> float:
    return round(float(value) * 100.0, 1)


def _tone_descriptors(profile: dict[str, Any]) -> list[str]:
    tone: list[str] = []
    avg = profile["avg_sentence_words"]
    if avg <= 14:
        tone.append("concise")
    elif avg <= 22:
        tone.append("measured")
    else:
        tone.append("long-form")
    if profile["contractions_per_100_words"] >= 1.0:
        tone.append("conversational")
    else:
        tone.append("formal")
    if profile["counts"]["exclamation"] == 0:
        tone.append("calm")
    else:
        tone.append("emphatic")
    if profile["counts"]["semicolon"] >= max(1, profile["total_sentences"] // 10):
        tone.append("technical")
    else:
        tone.append("direct")
    return tone


def _rules(profile: dict[str, Any]) -> list[dict[str, str]]:
    lo, hi = profile["sentence_words_range"]["min"], profile["sentence_words_range"]["max"]
    avg = profile["avg_sentence_words"]
    rules = [
        {
            "rule": f"Keep sentences near {avg} words (observed range {lo}–{hi}).",
            "why": "matches the writer's sentence-length rhythm",
        },
        {
            "rule": (
                "Contractions are part of the voice; use them naturally."
                if profile["contractions_per_100_words"] >= 1.0
                else "Avoid contractions unless quoting the writer."
            ),
            "why": f"observed {profile['contractions_per_100_words']} contractions per 100 words",
        },
        {
            "rule": (
                "Punctuation habit: use em dashes sparingly (observed "
                f"{profile['counts']['em_dash']}) and semicolons only for real clause joins."
            ),
            "why": "mirrors the sample punctuation profile",
        },
        {
            "rule": "Open with the concrete point; never use generic filler such as 'It is important to note that'.",
            "why": "keeps the distilled voice specific instead of generic LLM prose",
        },
    ]
    terms = profile.get("top_terms") or []
    if terms:
        rules.append({
            "rule": "Reuse the writer's recurring vocabulary where it fits: " + ", ".join(terms[:6]) + ".",
            "why": "preserves distinctive terms observed across samples",
        })
    return rules


def distill_samples(samples: Iterable[Any]) -> dict[str, Any]:
    """Distill 3–10 writing samples into a deterministic voice profile."""
    try:
        texts = _samples_from(samples)
        if len(texts) < MIN_SAMPLES:
            return {
                "ok": False,
                "error": f"need at least {MIN_SAMPLES} samples (got {len(texts)})",
                "code": "too_few_samples",
                "sample_count": len(texts),
            }
        if len(texts) > MAX_SAMPLES:
            return {
                "ok": False,
                "error": f"at most {MAX_SAMPLES} samples are supported (got {len(texts)})",
                "code": "too_many_samples",
                "sample_count": len(texts),
            }
        all_sentences: list[list[str]] = []
        words_all: list[str] = []
        paragraphs = 0
        raw_words = 0
        char_count = 0
        text_joined = "\n\n".join(texts)
        for text in texts:
            sents = _sentences(text)
            all_sentences.append(sents)
            paragraphs += len([p for p in re.split(r"\n\s*\n", text) if p.strip()])
            words = _words(text)
            words_all.extend(w.lower() for w in words)
            raw_words += len(words)
            char_count += len(text)

        sent_lengths = [len(_words(s)) for group in all_sentences for s in group if _words(s)]
        total_sentences = len(sent_lengths)
        avg_sentence = round(sum(sent_lengths) / total_sentences, 1) if total_sentences else 0.0
        min_sent = min(sent_lengths) if sent_lengths else 0
        max_sent = max(sent_lengths) if sent_lengths else 0
        unique_words = sorted(set(words_all))
        lexical_diversity = round(len(unique_words) / len(words_all), 3) if words_all else 0.0

        term_counts: dict[str, int] = {}
        for word in words_all:
            if len(word) < 4 or word in _STOPWORDS:
                continue
            term_counts[word] = term_counts.get(word, 0) + 1
        top_terms = [w for w, _c in sorted(term_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8]]

        bigram_counts: dict[str, int] = {}
        for group in all_sentences:
            for sentence in group:
                tokens = [w.lower() for w in _words(sentence)]
                for a, b in zip(tokens, tokens[1:]):
                    if a in _STOPWORDS and b in _STOPWORDS:
                        continue
                    if len(a) < 2 or len(b) < 2:
                        continue
                    phrase = f"{a} {b}"
                    bigram_counts[phrase] = bigram_counts.get(phrase, 0) + 1
        signature_phrases = [
            phrase for phrase, count in sorted(bigram_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            if count >= 2
        ][:5]

        contractions = len(_CONTRACTION_RE.findall(text_joined))
        contractions_per_100 = round(100.0 * contractions / raw_words, 2) if raw_words else 0.0
        counts = {
            "em_dash": len(re.findall(r"[—–]", text_joined)),
            "semicolon": len(re.findall(r";", text_joined)),
            "exclamation": len(re.findall(r"!", text_joined)),
            "question": len(re.findall(r"\?", text_joined)),
            "colon": len(re.findall(r":", text_joined)),
            "contraction": contractions,
        }
        buckets = {"short": 0, "medium": 0, "long": 0}
        for length in sent_lengths:
            if length <= 12:
                buckets["short"] += 1
            elif length <= 22:
                buckets["medium"] += 1
            else:
                buckets["long"] += 1
        profile: dict[str, Any] = {
            "ok": True,
            "sample_count": len(texts),
            "total_words": raw_words,
            "total_sentences": total_sentences,
            "total_paragraphs": paragraphs,
            "avg_sentence_words": avg_sentence,
            "sentence_words_range": {"min": min_sent, "max": max_sent},
            "sentence_length_buckets": buckets,
            "avg_words_per_paragraph": round(raw_words / paragraphs, 1) if paragraphs else 0.0,
            "lexical_diversity": lexical_diversity,
            "unique_words": len(unique_words),
            "contractions": contractions,
            "contractions_per_100_words": contractions_per_100,
            "counts": counts,
            "top_terms": top_terms,
            "signature_phrases": signature_phrases,
            "avg_chars_per_sample": round(char_count / len(texts), 1),
        }
        profile["tone"] = _tone_descriptors(profile)
        profile["rules"] = _rules(profile)
        return profile
    except Exception as exc:  # pragma: no cover - defensive
        return {"ok": False, "error": f"voice distillation failed: {exc}", "code": "error"}


def render_voice_markdown(profile: dict[str, Any]) -> str:
    """Render a distilled profile as ``voice.md`` content."""
    doc = profile if isinstance(profile, dict) else {}
    lines = [
        "# Voice Profile",
        "",
        f"Distilled from {doc.get('sample_count', 0)} writing sample(s).",
        "",
        "## Metrics",
        "",
        f"- total_words: {doc.get('total_words', 0)}",
        f"- total_sentences: {doc.get('total_sentences', 0)}",
        f"- total_paragraphs: {doc.get('total_paragraphs', 0)}",
        f"- avg_sentence_words: {doc.get('avg_sentence_words', 0)}",
        f"- sentence_words_range: {doc.get('sentence_words_range', {}).get('min', 0)}–{doc.get('sentence_words_range', {}).get('max', 0)}",
        f"- avg_words_per_paragraph: {doc.get('avg_words_per_paragraph', 0)}",
        f"- lexical_diversity: {doc.get('lexical_diversity', 0)}",
        f"- contractions_per_100_words: {doc.get('contractions_per_100_words', 0)}",
        f"- punctuation: em_dash={doc.get('counts', {}).get('em_dash', 0)}, "
        f"semicolon={doc.get('counts', {}).get('semicolon', 0)}, "
        f"exclamation={doc.get('counts', {}).get('exclamation', 0)}, "
        f"question={doc.get('counts', {}).get('question', 0)}",
        "",
        "## Tone",
        "",
        ", ".join(str(t) for t in (doc.get("tone") or [])) or "neutral",
        "",
        "## Recurring Terms",
        "",
        ", ".join(str(t) for t in (doc.get("top_terms") or [])) or "(none observed)",
        "",
    ]
    phrases = doc.get("signature_phrases") or []
    if phrases:
        lines.extend(["## Signature Phrases", ""])
        lines.extend(f"- {p}" for p in phrases)
        lines.append("")
    lines.extend(["## Rules", ""])
    for rule in doc.get("rules") or []:
        text = rule.get("rule") if isinstance(rule, dict) else str(rule)
        why = rule.get("why") if isinstance(rule, dict) else ""
        lines.append(f"- {text}" + (f" ({why})" if why else ""))
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _read_files(paths: Iterable[Any]) -> tuple[list[str], list[dict[str, str]]]:
    samples: list[str] = []
    errors: list[dict[str, str]] = []
    for raw in paths or ():
        text_path = str(raw or "").strip()
        if not text_path:
            continue
        path = Path(text_path)
        try:
            if not path.is_file():
                errors.append({"path": text_path, "error": "not found"})
                continue
            if path.stat().st_size > MAX_SAMPLE_BYTES:
                errors.append({"path": text_path, "error": "sample too large"})
                continue
            content = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            errors.append({"path": text_path, "error": str(exc)})
            continue
        if content.strip():
            samples.append(content)
    return samples, errors


def distill_files(paths: Iterable[Any]) -> dict[str, Any]:
    """Distill voice from sample files (text/markdown strongly recommended)."""
    samples, errors = _read_files(paths)
    profile = distill_samples(samples)
    if errors:
        profile["file_errors"] = errors
    return profile


def _resolve_swarm_dir(project_root: Path) -> Path:
    """Resolve swarm state dir via ``_brain.layout.resolve_swarm_dir`` (no .swarm/ leak on clean repos)."""
    try:
        from .._brain import layout as _layout  # type: ignore
    except Exception:
        try:
            from _brain import layout as _layout  # type: ignore
        except Exception:
            _layout = None  # type: ignore[assignment]
    if _layout is not None and callable(getattr(_layout, "resolve_swarm_dir", None)):
        try:
            return Path(_layout.resolve_swarm_dir(project_root))
        except Exception:
            pass
    return project_root / ".swarm"


def write_voice_rubric(
    project_root: Any,
    *,
    paths: Iterable[Any] | None = None,
    samples: Iterable[Any] | None = None,
    filename: str = "voice.md",
) -> dict[str, Any]:
    """Distill samples/files and write ``<swarm_dir>/rubrics/voice.md`` (external on clean repos)."""
    try:
        root_text = str(project_root or "").strip()
        if not root_text:
            return {"ok": False, "error": "project_root is required"}
        errors: list[dict[str, str]] = []
        if samples is not None:
            profile = distill_samples(samples)
        else:
            read_samples, errors = _read_files(paths or ())
            profile = distill_samples(read_samples)
        if errors:
            profile["file_errors"] = errors
        if not profile.get("ok"):
            return profile
        base = Path(root_text)
        sdir = _resolve_swarm_dir(base)
        target = sdir / "rubrics" / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        markdown = render_voice_markdown(profile)
        target.write_text(markdown, encoding="utf-8")
        profile["path"] = str(target)
        try:
            profile["rel"] = target.relative_to(base).as_posix()
        except ValueError:
            profile["rel"] = f"rubrics/{filename}"
        profile["markdown"] = markdown
        return profile
    except Exception as exc:  # pragma: no cover - defensive
        return {"ok": False, "error": f"could not write voice rubric: {exc}"}


def load_voice_rubric(project_root: Any) -> dict[str, Any]:
    """Read the existing ``<swarm_dir>/rubrics/voice.md`` (or return ``ok: False``)."""
    try:
        root_text = str(project_root or "").strip()
        if not root_text:
            return {"ok": False, "error": "project_root is required", "text": ""}
        path = _resolve_swarm_dir(Path(root_text)) / "rubrics" / "voice.md"
        if not path.is_file():
            return {"ok": False, "error": "voice.md not found", "text": ""}
        return {"ok": True, "path": str(path), "text": path.read_text(encoding="utf-8", errors="replace")}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "text": ""}


def voice_rules(project_root: Any) -> list[str]:
    """Extract the ``## Rules`` bullets from a written voice.md."""
    doc = load_voice_rubric(project_root)
    if not doc.get("ok"):
        return []
    rules: list[str] = []
    in_rules = False
    for raw in str(doc.get("text") or "").splitlines():
        line = raw.strip()
        if line.startswith("## "):
            in_rules = line.lower() == "## rules"
            continue
        if in_rules and line.startswith(("-", "*", "+")):
            rules.append(line[1:].strip())
    return rules


def learn_voice(paths: Iterable[Any] | None = None, *, samples: Iterable[Any] | None = None, project_root: Any = "") -> dict[str, Any]:
    """High-level ``learn-voice`` entry point (kept import-light for surface wiring)."""
    return write_voice_rubric(project_root, paths=paths, samples=samples)


__all__ = [
    "MIN_SAMPLES",
    "MAX_SAMPLES",
    "SAMPLE_EXTENSIONS",
    "distill_samples",
    "distill_files",
    "render_voice_markdown",
    "write_voice_rubric",
    "load_voice_rubric",
    "voice_rules",
    "learn_voice",
]

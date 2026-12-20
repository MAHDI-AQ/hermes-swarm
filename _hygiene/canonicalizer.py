"""Wave 28.15 — Intent & Identifier Canonicalizer.

Normalizes chat-derived identifiers (filenames, slugs, titles, memory rules)
whose tokens are within edit/phonetic distance ``<= 2`` of standard technical
or live project vocabulary. Literal-quoted spans (``"..."``, ``'...'``,
backticks, fenced code) are never rewritten.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Iterable

# A compact standard technical dictionary. It is intentionally domain-curated:
# matching only happens against words in this set (or trusted project vocab),
# so ordinary prose is not mangled.
BUILTIN_TECH_VOCABULARY: frozenset[str] = frozenset(
    """
    agent agents api artifact artifacts auth backup backups board boards branch
    branches budget cache canonical canonicalize canonicalizer checklist cli
    code command commands commit commits compact compaction component components
    config configuration coordinator core dashboard database debug desktop
    directory doctor documentation endpoint endpoints engine environment execute
    file filename files filter fold gateway handover health hook hooks hygiene
    identifier implementation index install interface invariant invariants
    janitor journal knowledge ledger lifecycle manifest memory message messages
    messaging migration module modules monitor notes orchestrator package
    packages parser path paths plugin plugins policy policies profile profiles
    project projects provider pytest python quarantine queue record records
    reference references refs release repository restore review revision router
    runner runtime scope scopes script scripts search session sessions settings
    snapshot space spaces spawn status storage store strategy swarm swarms
    system task tasks telemetry template test tests timestamp tool tools trace
    transcript tree trigger triggers update updates upgrade validation verdict
    verdicts version vocabulary worker workers workflow workflows workspace
    archive archived authority autonomy budget build ci cleanup decay default
    dependency deploy deployment diff docs draft edit edits event events export
    fix fixes format guard guards host import input install integration intent
    lint local lock log logs main manager merge metadata method mode monitor
    native output override owner patch patches plan plans playbook playbooks
    plugin pod pods precedence process production prompt prompts protocol
    registry report reports repo repository request requests resolution resolve
    resource result results retry rollback root rule rules safe safety sandbox
    schema scope secret secrets security service services session shell skill
    skills source state storage summary sync table target targets template
    thread timeline token tokens topology trace tracking transport type ui unit
    update user users utility validate verification verify visual wiki write
    writer
    board messaging overhaul product profile refactor repository hygiene
    compass focus lease leases mission missions north star handover
    """.split()
)

# Ordinary English / project-document words that sit within typo distance of
# technical terms and must never be rewritten (e.g. broad/bored != board,
# produce != product, message != massage).
COMMON_ENGLISH_WORDS: frozenset[str] = frozenset(
    """
    about above after again against almost along already although always among
    another answer anyone anything around because become before begin behind
    being below beside better between beyond black blank board bored both
    branch brand bread break brief bring broad build built cause center certain
    change chart check child choose class clean clear close color common company
    complete concern cover create current data date decide deep default design
    detail develop different direct discuss done door draw drive during early
    education effect either enough enter entire example exist expect experience
    explain fact family feel field figure final financial find first floor
    follow food force form former forward found free friend front full general
    glass government great green ground group grow guess happen hard have head
    health hear heart heavy help high history hold home hour house however human
    idea image important include increase indeed inside instead interest issue
    join keep kind know land large last late later laugh lead learn leave left
    less lesson lessons letter level life light like line list listen little
    live local long look lose lot love machine main major make manage many mark
    market master material matter maybe mean measure meet member memory message
    method middle might mile mind minute miss massage massaging model modern moment money month
    more morning most mother move movie much music must name national natural
    nature near need never news next nice night north note notes nothing notice
    number occur offer office often once only open order other others outside
    over page paper parent part party pass past pattern pay peace people
    perhaps period person phone pick picture piece place plan plant play point
    police policy poor popular position possible power practice prepare present
    president press pretty prevent price print private probably problem process
    produce product program project protect provide public pull push question
    quickly quite race radio raise range rather reach read ready real really
    reason receive recent record red reduce region remain remember report
    require research resource respond rest result return reveal review rich
    right road rock role room rule run safe same save say scene school science
    score sea season seat second section see seek seem sell send sense series
    serious serve service set several shall shape share sharp shelf shell short
    should show side sign similar simple since sing single sister sit site size
    skill skin small smile social society soft soldier some someone something
    sometimes son song soon sort sound source south space speak special spend
    sport spring staff stage stand standard star start state station stay step
    still stock stop store story strategy street strong structure student study
    stuff style subject success such sudden suffer suggest summer support sure
    surface system table take talk task teach team tell tend term test text than
    thank that their them themselves then theory there these they thing think
    third this those though thought three through throw thus time today together
    tonight too top total tough toward town track trade traditional train travel
    treat tree trial trip trouble true trust truth try turn type under understand
    unit until upon usually value various very view visit voice wait walk wall
    want war watch water way wear week weight well west what when where whether
    which while white who whole whom whose why wide wife will win wind window
    wish with within without woman wonder word work world worry would write
    wrong yard yeah year yes yet young youth zone wiki brain handover pinned
    taste glossary decisions entities landmines readme changelog license
    makefile dockerfile agents claude cursorrules north star
    """.split()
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
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        "coverage",
        ".next",
        ".tox",
    }
)

_WORD_RE = re.compile(r"[A-Za-z]+")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z][a-z]+|[a-z]+|[A-Z]+")
_SAFE_NAME_RE = re.compile(r"[A-Za-z0-9._ -]+")


def _damerau(a: str, b: str, *, max_dist: int = 3) -> int:
    """Optimal-string-alignment Damerau-Levenshtein distance (bounded)."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    prev2: list[int] | None = None
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        row_min = cur[0]
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            val = min(
                prev[j] + 1,
                cur[j - 1] + 1,
                prev[j - 1] + cost,
            )
            if (
                prev2 is not None
                and i > 1
                and j > 1
                and a[i - 1] == b[j - 2]
                and a[i - 2] == b[j - 1]
            ):
                val = min(val, prev2[j - 2] + 1)
            cur[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev2, prev = prev, cur
    return prev[lb]


def _phonetic_key(token: str) -> str:
    """Small language-agnostic phonetic skeleton (typo-tolerant, deterministic)."""
    s = re.sub(r"[^a-z]", "", token.lower())
    if not s:
        return ""
    s = s.replace("ph", "f")
    s = s.replace("ck", "k")
    s = s.replace("qu", "kw")
    # Collapse doubled letters.
    collapsed: list[str] = []
    for ch in s:
        if not collapsed or collapsed[-1] != ch:
            collapsed.append(ch)
    s = "".join(collapsed)
    s = s.translate(str.maketrans({"c": "k", "q": "k", "z": "s", "x": "ks"}))
    # Drop interior h after a consonant (overhuail -> overuail).
    s = re.sub(r"(?<=[b-df-gj-np-tv-z])h", "", s)
    first, rest = s[0], s[1:]
    rest = re.sub(r"[aeiouy]", "", rest)
    return first + rest


def _case_like(source: str, replacement: str) -> str:
    if not replacement:
        return source
    if len(source) > 1 and source.isupper():
        return replacement.upper()
    if source[:1].isupper():
        return replacement[:1].upper() + replacement[1:].lower()
    return replacement.lower()


def _nearest_typo(token: str, vocab: set[str]) -> str | None:
    low = token.lower()
    if low in vocab or len(low) < 4:
        return None
    max_dist = 2 if len(low) >= 5 else 1
    token_phon = _phonetic_key(low)
    common_only = COMMON_ENGLISH_WORDS - BUILTIN_TECH_VOCABULARY
    scored: list[tuple[int, int, int, str]] = []
    for cand in vocab:
        if cand == low or len(cand) < 3:
            continue
        if cand in common_only:
            continue
        # Real chat typos overwhelmingly preserve the initial letter; requiring
        # it avoids lessons -> sessions / date -> state style false positives.
        if low[:1] != cand[:1]:
            continue
        if abs(len(cand) - len(low)) > 2:
            continue
        dist = _damerau(low, cand, max_dist=max_dist)
        if dist > max_dist:
            continue
        cand_phon = _phonetic_key(cand)
        phon_dist = 0 if token_phon == cand_phon else _damerau(token_phon, cand_phon, max_dist=2)
        if dist > 1 and phon_dist > 1:
            continue
        # Short 4-letter words only match tight phonetic neighbors with the same
        # initial (avoids turning "date" into "state").
        if len(low) == 4:
            if dist != 1 or not token_phon or token_phon != cand_phon or low[:1] != cand[:1]:
                continue
        if max(len(low), len(cand)) and (1.0 - dist / max(len(low), len(cand))) < 0.5:
            continue
        scored.append((dist, phon_dist, abs(len(cand) - len(low)), cand))
    if not scored:
        return None
    scored.sort()
    best = scored[0]
    # Ambiguity: two different canonical candidates with the same score -> leave alone.
    tied = {row[3] for row in scored if row[:3] == best[:3]}
    if len(tied) > 1:
        return None
    return best[3]


def _looks_like_builtin_typo(token: str, builtin: set[str]) -> bool:
    low = token.lower()
    if low in builtin:
        return False
    cand = _nearest_typo(low, builtin)
    return cand is not None


def build_vocabulary(
    project_root: str | os.PathLike[str] | None = None,
    extra_terms: Iterable[str] | None = None,
    *,
    include_builtin: bool = True,
    max_entries: int = 5000,
) -> set[str]:
    """Build the live Project Vocabulary Set (lowercase canonical tokens).

    Project tokens that look like typos of built-in technical terms are
    deliberately excluded, so an existing misspelled file cannot entrench its
    own typo as "canonical".
    """
    builtin = {w.lower() for w in BUILTIN_TECH_VOCABULARY}
    builtin_guard = builtin | {w.lower() for w in COMMON_ENGLISH_WORDS}
    vocab: set[str] = set(builtin_guard) if include_builtin else set()
    if extra_terms:
        for term in extra_terms:
            for tok in _WORD_RE.findall(str(term or "")):
                if len(tok) >= 2:
                    vocab.add(tok.lower())
    if project_root is None:
        return vocab
    root = Path(project_root)
    if not root.exists():
        return vocab
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
        names = list(dirnames) + list(filenames)
        for name in names:
            scanned += 1
            if scanned > max_entries:
                return vocab
            stem = name.rsplit(".", 1)[0] if "." in name and not name.startswith(".") else name
            for tok in _WORD_RE.findall(stem):
                low = tok.lower()
                if len(low) < 2:
                    continue
                if include_builtin and _looks_like_builtin_typo(low, builtin_guard):
                    continue
                vocab.add(low)
        if scanned > max_entries:
            break
    return vocab


def _normalize_vocab(vocabulary: Iterable[str] | None) -> set[str]:
    if vocabulary is None:
        return build_vocabulary()
    out: set[str] = set()
    for item in vocabulary:
        out.add(str(item).lower())
    return out


def is_literal_quoted(text: str) -> bool:
    """True when the entire value is explicitly protected from rewriting."""
    raw = str(text or "").strip()
    if not raw:
        return False
    if raw.lower().startswith("literal:"):
        return True
    if len(raw) >= 6 and raw.startswith("```") and raw.endswith("```"):
        return True
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"', "`"):
        # Make sure the opening quote closes only at the very end.
        quote = raw[0]
        escaped = False
        for idx in range(1, len(raw) - 1):
            ch = raw[idx]
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                return False
        return True
    return False


def _split_literal_spans(text: str) -> list[tuple[bool, str]]:
    """Split text into ``(is_literal, segment)`` honoring quotes and fences."""
    spans: list[tuple[bool, str]] = []
    buf: list[str] = []
    i, n = 0, len(text)

    def flush() -> None:
        if buf:
            spans.append((False, "".join(buf)))
            buf.clear()

    while i < n:
        if text.startswith("```", i):
            end = text.find("```", i + 3)
            end = n if end == -1 else end + 3
            flush()
            spans.append((True, text[i:end]))
            i = end
            continue
        ch = text[i]
        if ch in ('"', "'", "`"):
            prev_alnum = i > 0 and text[i - 1].isalnum()
            # Treat apostrophes in contractions (don't) as normal text.
            if ch == "'" and prev_alnum:
                buf.append(ch)
                i += 1
                continue
            j = i + 1
            escaped = False
            closed = False
            while j < n:
                cur = text[j]
                if escaped:
                    escaped = False
                elif cur == "\\":
                    escaped = True
                elif cur == ch:
                    closed = True
                    j += 1
                    break
                j += 1
            if closed:
                flush()
                spans.append((True, text[i:j]))
                i = j
                continue
        buf.append(ch)
        i += 1
    flush()
    return spans


def canonicalize_token(
    token: str,
    vocabulary: Iterable[str] | set[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    extra_terms: Iterable[str] | None = None,
    literal: bool = False,
) -> str:
    """Normalize a single identifier token; fail-safe and case-preserving."""
    if literal or not isinstance(token, str) or not token:
        return token if isinstance(token, str) else str(token or "")
    words = _WORD_RE.findall(token)
    if len(words) != 1 or words[0] != token:
        return canonicalize_text(
            token,
            vocabulary,
            project_root=project_root,
            extra_terms=extra_terms,
            literal=literal,
        )
    vocab = (
        {str(v).lower() for v in vocabulary}
        if vocabulary is not None
        else build_vocabulary(project_root, extra_terms)
    )
    low = token.lower()
    if low in vocab:
        return token
    # CamelCase / mixed-case compound identifier: canonicalize its parts.
    parts = _CAMEL_RE.findall(token)
    if len(parts) > 1:
        mapped = []
        changed = False
        for part in parts:
            if len(part) >= 5:
                cand = _nearest_typo(part, vocab)
            else:
                cand = None
            if cand and cand != part.lower():
                mapped.append(_case_like(part, cand))
                changed = True
            else:
                mapped.append(part)
        if changed:
            return "".join(mapped)
    cand = _nearest_typo(token, vocab)
    if not cand:
        return token
    return _case_like(token, cand)


def canonicalize_text(
    text: str,
    vocabulary: Iterable[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    extra_terms: Iterable[str] | None = None,
    literal: bool = False,
) -> str:
    """Canonicalize all non-literal word tokens in *text*."""
    if not isinstance(text, str):
        return "" if text is None else str(text)
    if literal or is_literal_quoted(text):
        return text
    vocab = (
        _normalize_vocab(vocabulary)
        if vocabulary is not None
        else build_vocabulary(project_root, extra_terms)
    )

    def _repl(match: re.Match[str]) -> str:
        word = match.group(0)
        low = word.lower()
        if low in vocab or len(low) < 5:
            return word
        parts = _CAMEL_RE.findall(word)
        if len(parts) > 1:
            mapped = []
            changed = False
            for part in parts:
                cand = _nearest_typo(part, vocab) if len(part) >= 5 else None
                if cand and cand != part.lower():
                    mapped.append(_case_like(part, cand))
                    changed = True
                else:
                    mapped.append(part)
            if changed:
                return "".join(mapped)
        cand = _nearest_typo(word, vocab)
        return _case_like(word, cand) if cand else word

    out: list[str] = []
    for is_literal, seg in _split_literal_spans(text):
        out.append(seg if is_literal else _WORD_RE.sub(_repl, seg))
    return "".join(out)


def canonicalize_text_report(
    text: str,
    vocabulary: Iterable[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    extra_terms: Iterable[str] | None = None,
    literal: bool = False,
) -> dict[str, Any]:
    """Return ``original``, ``canonical`` and the concrete replacements."""
    original = text if isinstance(text, str) else str(text or "")
    canonical = canonicalize_text(
        original,
        vocabulary,
        project_root=project_root,
        extra_terms=extra_terms,
        literal=literal,
    )
    replacements: list[dict[str, str]] = []
    if canonical != original:
        for a, b in zip(_WORD_RE.findall(original), _WORD_RE.findall(canonical)):
            if a != b:
                replacements.append({"from": a, "to": b})
    return {
        "ok": True,
        "original": original,
        "canonical": canonical,
        "changed": canonical != original,
        "replacements": replacements,
    }


def canonicalize_filename(
    name: str,
    vocabulary: Iterable[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    extra_terms: Iterable[str] | None = None,
    literal: bool = False,
    existing_names: Iterable[str] | None = None,
) -> str:
    """Canonicalize a file/directory name while preserving extension/case style."""
    raw = str(name or "")
    if not raw or literal or is_literal_quoted(raw):
        return raw
    if "/" in raw or "\\" in raw:
        return canonicalize_text(
            raw, vocabulary, project_root=project_root, extra_terms=extra_terms, literal=literal
        )
    if "." in raw and not raw.startswith("."):
        stem, dot, ext = raw.rpartition(".")
        if not stem:
            return raw
        candidate = (
            canonicalize_text(
                stem,
                vocabulary,
                project_root=project_root,
                extra_terms=extra_terms,
                literal=literal,
            )
            + dot
            + ext
        )
    else:
        candidate = canonicalize_text(
            raw,
            vocabulary,
            project_root=project_root,
            extra_terms=extra_terms,
            literal=literal,
        )
    if candidate == raw:
        return raw
    if existing_names:
        existing_low = {str(n).lower() for n in existing_names}
        if candidate.lower() in existing_low:
            return raw
    return candidate


def canonicalize_slug(
    slug: str,
    vocabulary: Iterable[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    extra_terms: Iterable[str] | None = None,
) -> str:
    """Canonicalize a branch/wave/step slug, keeping separators intact."""
    return canonicalize_text(
        str(slug or ""), vocabulary, project_root=project_root, extra_terms=extra_terms
    )


def scan_project_typos(
    project_root: str | os.PathLike[str],
    *,
    vocabulary: Iterable[str] | None = None,
    extra_terms: Iterable[str] | None = None,
    max_entries: int = 2000,
) -> list[dict[str, Any]]:
    """Find file/directory names in *project_root* that canonicalization would fix."""
    root = Path(project_root)
    if not root.exists():
        return []
    vocab = (
        _normalize_vocab(vocabulary)
        if vocabulary is not None
        else build_vocabulary(root, extra_terms)
    )
    findings: list[dict[str, Any]] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for kind, names in (("dir", list(dirnames)), ("file", list(filenames))):
            for name in names:
                scanned += 1
                if scanned > max_entries:
                    return findings
                child = Path(dirpath) / name
                siblings = [p.name for p in child.parent.iterdir()] if child.parent.exists() else []
                canonical = canonicalize_filename(
                    name,
                    vocab,
                    existing_names=siblings,
                )
                if canonical != name:
                    findings.append(
                        {
                            "kind": kind,
                            "path": str(child),
                            "relative": str(child.relative_to(root)),
                            "current": name,
                            "canonical": canonical,
                        }
                    )
    return findings


build_project_vocabulary = build_vocabulary
canonicalize_identifier = canonicalize_text
canonicalize_intent = canonicalize_text
canonicalize_name = canonicalize_filename


__all__ = [
    "BUILTIN_TECH_VOCABULARY",
    "COMMON_ENGLISH_WORDS",
    "build_project_vocabulary",
    "canonicalize_identifier",
    "canonicalize_intent",
    "canonicalize_name",
    "build_vocabulary",
    "canonicalize_filename",
    "canonicalize_slug",
    "canonicalize_text",
    "canonicalize_text_report",
    "canonicalize_token",
    "is_literal_quoted",
    "scan_project_typos",
]

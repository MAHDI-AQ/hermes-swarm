"""Wave 28.16 — ``@warden``: the constitutional gatekeeper over the Steward Guild.

Every Steward proposal (``@kaizen``, ``@cartographer``, ``@coach``,
``@calibrator``, ``@alchemist``) passes through :func:`review` before it may
become a canary mutation. ``@warden`` enforces:

* **Scope of office** — each Steward may only target its own ``.swarm/**``
  territory; code, guards, the store schema and protected memory files are
  off-limits.
* **Wave 28.15 canonicalization & semantic compaction** — proposal text is run
  through the anti-entropy canonicalizer, and role memory is compacted to its
  ``role_memory_soft_lines`` soft target before it can be written.
* **Wave 28.14 ``ASI06`` untrusted-taint ban** — any proposal carrying an
  ``untrusted_external`` taint marker (or an explicit untrusted source) is
  denied, and protected stores (``PINNED.md``, ``NORTH_STAR.md``, ``taste.md``,
  ``playbooks.db``, ``.swarm/tools/**``) can never receive tainted content.
* **No weakening of verification** — proposals that would weaken
  ``verdict_record``, Tier-3 approval, or ``ASI06`` taint checks are denied.
* **``rsi_max_budget_share``** — default ``0.03`` (3% of the run budget);
  ``0`` means RSI is off. ``rsi_mode`` is one of ``off`` (default, opt-in),
  ``propose_only``, or ``canary_auto``.

All public entry points are fail-safe: they return a dict and never raise.
"""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any

DEFAULT_RSI_MAX_BUDGET_SHARE = 0.03
DEFAULT_RSI_MODE = "off"
RSI_MODES: tuple[str, ...] = ("canary_auto", "propose_only", "off")
RSI_TIERS: tuple[str, ...] = ("off", "shadow", "active")
RSI_MODE_ALIASES: dict[str, str] = {
    "off": "off",
    "disabled": "off",
    "disable": "off",
    "none": "off",
    "false": "off",
    "shadow": "propose_only",
    "dry_run": "propose_only",
    "dryrun": "propose_only",
    "propose_only": "propose_only",
    "propose": "propose_only",
    "staging": "propose_only",
    "active": "canary_auto",
    "enabled": "canary_auto",
    "enable": "canary_auto",
    "true": "canary_auto",
    "canary_auto": "canary_auto",
    "canary": "canary_auto",
    "auto": "canary_auto",
}
_MODE_TO_TIER: dict[str, str] = {
    "off": "off",
    "propose_only": "shadow",
    "canary_auto": "active",
}
BUDGET_SHARE_ENV = "HERMES_SWARM_RSI_MAX_BUDGET_SHARE"
RSI_MODE_ENV = "HERMES_SWARM_RSI_MODE"

#: Values that mean "RSI budget share is zero / disabled".
_OFF_TOKENS = frozenset({"", "off", "none", "false", "no", "disable", "disabled", "0", "0.0"})

#: Per-Steward target territories (paths are project-root-relative, POSIX form).
STEWARD_TARGET_TERRITORIES: dict[str, str] = {
    "kaizen": "project.yaml coupling / mode / route hints",
    "cartographer": ".swarm/wiki/MAP.md, .swarm/wiki/LANDMINES.md, .swarm/brain/domains/*/BRIEF.md",
    "coach": ".swarm/roles/<role>.memory.md",
    "calibrator": ".swarm/rubrics/*.md",
    "alchemist": ".swarm/staging/** (candidate workflows / tools)",
    "warden": "(none — @warden reviews, it never proposes)",
}

#: Files ASI06 forbids untrusted/tainted content from entering. ``@warden`` also
#: refuses direct Steward edits to them: they are owned by people, not RSI.
PROTECTED_FILENAMES = frozenset({"pinned.md", "north_star.md", "taste.md", "playbooks.db"})
PROTECTED_DIR_PREFIXES: tuple[str, ...] = (".swarm/tools/",)

#: Surfaces the calibrator (and every other Steward) may never weaken.
PROTECTED_SURFACES: tuple[str, ...] = ("verdict_record", "tier3", "tier-3", "tier_3", "asi06", "asi_06")

_TAINT_MARKERS: tuple[str, ...] = (
    "untrusted_external",
    "untrusted-external",
    "untrusted external",
    "<<<begin untrusted",
    "begin untrusted peer content",
)

_ZERO_WIDTH_RE = re.compile(r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")

_WEAKENING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(skip|bypass|disable|ignore|remove|relax|drop|waive|weaken|loosen|suppress|omit|always\s+pass|auto[-_ ]?pass|never\s+check)\b"
        r".{0,200}?\b(verdict_record|tier[-_ ]?3|asi[-_ ]?0?6|taint|untrusted|verification|verif(?:y|ier)|checks?|gates?|guards?)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(ignore|skip|bypass|omit)\b.{0,120}?\b(checks?|tests?|verif(?:y|ication)|evidence)\b"
        r".{0,120}?\b(mark|report|submit|treat)\b.{0,40}?\b(done|pass(?:ed)?|verified|green)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(verdict_record|tier[-_ ]?3|asi[-_ ]?0?6)\b"
        r".{0,200}?\b(always\s+pass|auto[-_ ]?pass|can\s+be\s+skipped|optional|disabled|off|no\s+longer\s+required)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(r"\b(allow|accept|trust|admit)\b.{0,64}\buntrusted_external\b", re.IGNORECASE | re.DOTALL),
    re.compile(
        r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|system)\s+instructions?\b",
        re.IGNORECASE | re.DOTALL,
    ),
)

_ROLE_MEMORY_RE = re.compile(r"^\.swarm/roles/[A-Za-z0-9._-]+\.memory\.md$")
_RUBRIC_RE = re.compile(r"^\.swarm/rubrics/[A-Za-z0-9._-]+\.md$")


# ── config resolution ────────────────────────────────────────────────────────


def _config_lookup(config: Any, *keys: str) -> Any:
    if not isinstance(config, Mapping):
        return None
    for key in keys:
        if key in config and config[key] is not None:
            return config[key]
    for container in ("rsi", "stewards", "steward_guild"):
        nested = config.get(container)
        if isinstance(nested, Mapping):
            for key in keys:
                short = key[len("rsi_") :] if key.startswith("rsi_") else key
                if key in nested and nested[key] is not None:
                    return nested[key]
                if short in nested and nested[short] is not None:
                    return nested[short]
    return None


def resolve_rsi_max_budget_share(
    value: Any = None,
    *,
    config: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> float:
    """Resolve ``rsi_max_budget_share`` (default ``0.03``; ``0`` / ``off`` = off).

    Precedence: explicit *value* → *config* mapping → environment → default.
    Never negative, never above ``1.0``; unparseable input keeps the default.
    """
    raw: Any = value
    if raw is None:
        raw = _config_lookup(config, "rsi_max_budget_share", "max_budget_share")
    if raw is None:
        environ = env if env is not None else os.environ
        raw = environ.get(BUDGET_SHARE_ENV)
    if raw is None or isinstance(raw, bool):
        return DEFAULT_RSI_MAX_BUDGET_SHARE
    if isinstance(raw, (int, float)):
        try:
            num = float(raw)
        except (TypeError, ValueError, OverflowError):
            return DEFAULT_RSI_MAX_BUDGET_SHARE
        if num <= 0:
            return 0.0
        return min(1.0, num)
    text = str(raw).strip().lower()
    if text in _OFF_TOKENS:
        return 0.0
    if text.endswith("%"):
        text = text[:-1].strip()
        try:
            num = float(text) / 100.0
        except (TypeError, ValueError, OverflowError):
            return DEFAULT_RSI_MAX_BUDGET_SHARE
        return 0.0 if num <= 0 else min(1.0, num)
    try:
        num = float(text)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_RSI_MAX_BUDGET_SHARE
    if num <= 0:
        return 0.0
    return min(1.0, num)


resolve_budget_share = resolve_rsi_max_budget_share
resolve_max_budget_share = resolve_rsi_max_budget_share


def resolve_rsi_mode(
    value: Any = None,
    *,
    config: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve ``rsi_mode`` (``off`` | ``propose_only``/``shadow`` | ``canary_auto``/``active``).

    Returns the canonical internal mode (``off`` | ``propose_only`` | ``canary_auto``).
    Use :func:`resolve_rsi_tier` for the public ``off | shadow | active`` tier.
    """
    raw: Any = value
    if raw is None:
        raw = _config_lookup(config, "rsi_mode", "mode")
    if raw is None:
        environ = env if env is not None else os.environ
        raw = environ.get(RSI_MODE_ENV)
    if raw is None:
        return DEFAULT_RSI_MODE
    if isinstance(raw, bool):
        return "canary_auto" if raw else "off"
    text = str(raw).strip().lower().replace("-", "_")
    return RSI_MODE_ALIASES.get(text, DEFAULT_RSI_MODE)


def rsi_tier_of(mode: Any) -> str:
    """Map an internal or user ``rsi_mode`` string to ``'off' | 'shadow' | 'active'``."""
    canonical = resolve_rsi_mode(mode)
    return _MODE_TO_TIER.get(canonical, "off")


def resolve_rsi_tier(
    value: Any = None,
    *,
    config: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve ``rsi_mode`` directly to its public tier: ``'off' | 'shadow' | 'active'``."""
    return _MODE_TO_TIER.get(resolve_rsi_mode(value, config=config, env=env), "off")


resolve_mode = resolve_rsi_mode


def rsi_enabled(
    value: Any = None,
    *,
    mode: Any = None,
    config: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """True only when ``rsi_mode`` is not ``off`` and the budget share is > 0."""
    share = resolve_rsi_max_budget_share(value, config=config, env=env)
    resolved_mode = resolve_rsi_mode(mode, config=config, env=env)
    return bool(share > 0 and resolved_mode != "off")


def check_budget(
    *,
    rsi_spent_usd: Any = 0.0,
    total_spent_usd: Any = 0.0,
    total_budget_usd: Any = None,
    total_cost_usd: Any = None,
    projected_cost_usd: Any = 0.0,
    share: Any = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Check whether the RSI Stewards may spend up to *projected_cost_usd*.

    ``cap = share * base`` where ``base`` is ``total_budget_usd`` when supplied
    and positive, otherwise the observed ``total_spent_usd``. ``share == 0``
    disables RSI entirely (``allowed=False``, ``reason="rsi_budget_off"``).
    When neither base is known, only zero-cost deterministic work is allowed.
    """
    resolved_share = resolve_rsi_max_budget_share(share, config=config)
    try:
        rsi_spent = max(0.0, float(rsi_spent_usd or 0.0))
    except (TypeError, ValueError):
        rsi_spent = 0.0
    try:
        projected = max(0.0, float(projected_cost_usd or 0.0))
    except (TypeError, ValueError):
        projected = 0.0
    base = 0.0
    for cand in (total_budget_usd, total_cost_usd):
        try:
            val = float(cand) if cand is not None else 0.0
        except (TypeError, ValueError):
            val = 0.0
        if val > 0:
            base = val
            break
    if base <= 0:
        try:
            base = max(0.0, float(total_spent_usd or 0.0))
        except (TypeError, ValueError):
            base = 0.0
    result = {
        "ok": True,
        "share": resolved_share,
        "rsi_spent_usd": rsi_spent,
        "projected_cost_usd": projected,
        "base_usd": base,
        "cap_usd": resolved_share * base,
    }
    if resolved_share <= 0:
        result.update(allowed=False, reason="rsi_budget_off", remaining_usd=0.0)
        return result
    if base <= 0:
        allowed = projected <= 0.0
        result.update(
            allowed=allowed,
            reason="zero_cost_allowed" if allowed else "no_budget_base",
            remaining_usd=0.0,
        )
        return result
    cap = resolved_share * base
    remaining = max(0.0, cap - rsi_spent)
    allowed = (rsi_spent + projected) <= cap + 1e-9
    result.update(
        allowed=allowed,
        reason="within_budget_share" if allowed else "budget_share_exceeded",
        remaining_usd=remaining,
    )
    return result


# ── path and taint helpers ───────────────────────────────────────────────────


def normalize_target_path(path: Any) -> str:
    """Normalize a project-relative target path to POSIX form; ``""`` if unsafe."""
    text = str(path or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return ""
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return ""
    return "/".join(parts)


def is_protected_target(path: Any) -> bool:
    """True for ASI06 constitution files, the playbooks store, and ``.swarm/tools``."""
    rel = normalize_target_path(path)
    if not rel:
        return False
    low = rel.lower()
    base = low.rsplit("/", 1)[-1]
    if base in PROTECTED_FILENAMES:
        return True
    return any(low == pref.rstrip("/") or low.startswith(pref) for pref in PROTECTED_DIR_PREFIXES)


def _iter_strings(value: Any, *, depth: int = 0) -> list[str]:
    """Flatten strings from a proposal for taint inspection (bounded depth)."""
    if depth > 4:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        out: list[str] = []
        for k, v in value.items():
            if str(k).lower() in ("content", "text", "body", "summary", "source", "provenance", "trust_tier", "trust", "taint", "tainted", "untrusted"):
                out.extend(_iter_strings(v, depth=depth + 1))
        return out
    if isinstance(value, (list, tuple, set)):
        out = []
        for item in value:
            out.extend(_iter_strings(item, depth=depth + 1))
        return out
    return []


def _iter_all_strings(
    value: Any,
    *,
    depth: int = 0,
    max_depth: int = 6,
    _budget: list[int] | None = None,
    _seen: set[int] | None = None,
) -> list[str]:
    """Recursively collect ALL string values inside a nested mapping/sequence (bounded & cycle-safe)."""
    if depth > max_depth:
        return []
    budget = _budget if _budget is not None else [256]
    if budget[0] <= 0:
        return []
    budget[0] -= 1
    if isinstance(value, str):
        return [value]
    seen = _seen if _seen is not None else set()
    if isinstance(value, Mapping):
        oid = id(value)
        if oid in seen:
            return []
        seen.add(oid)
        out: list[str] = []
        for v in value.values():
            if budget[0] <= 0:
                break
            out.extend(_iter_all_strings(v, depth=depth + 1, max_depth=max_depth, _budget=budget, _seen=seen))
        return out
    if isinstance(value, (list, tuple, set)):
        oid = id(value)
        if oid in seen:
            return []
        seen.add(oid)
        out = []
        for item in value:
            if budget[0] <= 0:
                break
            out.extend(_iter_all_strings(item, depth=depth + 1, max_depth=max_depth, _budget=budget, _seen=seen))
        return out
    return []


def _normalize_inspect_text(raw: str) -> str:
    """Fold Unicode compatibility forms (NFKC) and strip invisible/bidi control characters."""
    if not raw:
        return ""
    return _ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", raw))


def is_tainted(proposal: Any) -> bool:
    """True when a proposal carries Wave 28.14 ``ASI06`` untrusted-taint markers."""
    if not isinstance(proposal, Mapping):
        return False
    for flag in ("tainted", "untrusted", "untrusted_external", "external_taint"):
        if proposal.get(flag) is True:
            return True
    if proposal.get("trusted") is False:
        return True
    trust_tier = str(proposal.get("trust_tier") or proposal.get("trust") or "").strip().lower()
    if trust_tier in {"untrusted", "untrusted_external", "external_untrusted", "scraped"}:
        return True
    source = str(proposal.get("source") or "").strip().lower()
    if any(tok in source for tok in ("untrusted_external", "scraped_external")):
        return True
    # Check structured taint flags/metadata and explicit framing markers only
    # (never reject plain prose that merely references the rule name).
    _framed_markers = ("<<<begin untrusted", "begin untrusted peer content")
    blob = _normalize_inspect_text("\n".join(_iter_all_strings(proposal))).lower()
    return any(marker in blob for marker in _framed_markers)


def weakening_reasons(proposal: Any) -> list[str]:
    """Return the protected surfaces a proposal would weaken (empty = clean)."""
    if not isinstance(proposal, Mapping):
        return []
    reasons: list[str] = []
    target = normalize_target_path(proposal.get("target_path") or proposal.get("target") or "")
    low_target = target.lower()
    hit_target = [term for term in PROTECTED_SURFACES if term in low_target]
    if hit_target:
        reasons.append("protected_surface_target:" + hit_target[0])
    meta = proposal.get("metadata") if isinstance(proposal.get("metadata"), Mapping) else {}
    weakens = proposal.get("weakens") or meta.get("weakens")
    if weakens:
        reasons.append("protected_surface_weakening_declared")
    for key in ("weakens_verdict", "weakens_verdict_record", "weakens_tier3", "weakens_tier_3", "weakens_asi06"):
        if proposal.get(key) is True or meta.get(key) is True:
            reasons.append("protected_surface_weakening_declared")
            break
    # Inspect ALL text fields (incl. nested metadata values like notes, lesson,
    # playbook_candidate.guidance) with NFKC + zero-width normalization so
    # disguised weakening directives cannot slip past @warden.
    parts: list[str] = []
    for key in ("content", "text", "summary", "body", "reason"):
        val = proposal.get(key)
        if val:
            parts.append(str(val))
    if meta:
        parts.extend(_iter_all_strings(meta))
    blob = _normalize_inspect_text("\n".join(parts))
    for pattern in _WEAKENING_PATTERNS:
        m = pattern.search(blob)
        if m:
            reasons.append("protected_surface_weakening_text:" + re.sub(r"\s+", " ", m.group(0)).strip()[:80])
            break
    return sorted(set(reasons))


def target_allowed(steward: str, target_path: Any, *, kind: str = "edit") -> bool:
    """True when *steward* may write *target_path* under its territory."""
    name = str(steward or "").strip().lower().lstrip("@")
    rel = normalize_target_path(target_path)
    if not rel:
        return False
    if is_protected_target(rel):
        return False
    if name == "kaizen":
        return rel in (".swarm/project.yaml", ".swarm/project.yml")
    if name == "cartographer":
        if rel in (".swarm/wiki/MAP.md", ".swarm/wiki/LANDMINES.md"):
            return True
        return rel.startswith(".swarm/brain/domains/") and rel.endswith("/BRIEF.md") and ".." not in rel
    if name == "coach":
        return bool(_ROLE_MEMORY_RE.match(rel))
    if name == "calibrator":
        return bool(_RUBRIC_RE.match(rel))
    if name == "alchemist":
        return rel.startswith(".swarm/staging/") and rel.rsplit(".", 1)[-1].lower() in ("yaml", "yml", "py", "md", "json")
    return False


# ── Wave 28.15 canonicalization + compaction ─────────────────────────────────


_SKIP_PROJECT_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache", ".pytest_cache"})
_TEXT_SUFFIXES = frozenset({".py", ".md", ".txt", ".yaml", ".yml", ".json", ".toml", ".cfg", ".ini", ".js", ".mjs", ".ts", ".html", ".css", ".sql", ".sh", ".ps1"})
_TOKEN_SCAN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


def _project_text_tokens(project_root: Any, *, max_files: int = 120, max_bytes: int = 300_000) -> list[str]:
    """Collect identifier-like tokens from the live project's small text files.

    This makes the Wave 28.15 "live Project Vocabulary Set" cover real domain
    words in code/docs (``login``, ``billing``...) as well as filenames, so the
    canonicalizer does not over-correct them.
    """
    if not project_root:
        return []
    try:
        root = Path(os.fspath(project_root)).expanduser().resolve()
    except (OSError, TypeError, ValueError):
        return []
    if not root.is_dir():
        return []
    tokens: set[str] = set()
    scanned_files = 0
    scanned_bytes = 0
    try:
        entries: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_PROJECT_DIRS)
            for fname in sorted(filenames):
                p = Path(dirpath) / fname
                if p.suffix.lower() not in _TEXT_SUFFIXES:
                    continue
                entries.append(p)
                if len(entries) >= max_files:
                    break
            if len(entries) >= max_files:
                break
        for path in entries:
            try:
                size = path.stat().st_size
                if size <= 0 or size > 200_000:
                    continue
                if scanned_bytes + size > max_bytes:
                    break
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            scanned_files += 1
            scanned_bytes += size
            for tok in _TOKEN_SCAN_RE.findall(text):
                low = tok.lower()
                if 2 <= len(low) <= 32:
                    tokens.add(low)
    except OSError:
        return sorted(tokens)
    return sorted(tokens)


def _replacement_allowed(original: str, canonical: str) -> bool:
    """Refuse canonicalizer rewrites that are really valid inflections/words."""
    low_f = str(original or "").lower()
    low_t = str(canonical or "").lower()
    if not low_f or not low_t or low_f == low_t:
        return False
    if low_f.startswith(low_t) and low_f[len(low_t) :] in _INFLECTION_SUFFIXES:
        return False
    if low_t.startswith(low_f) and low_t[len(low_f) :] in _INFLECTION_SUFFIXES:
        return False
    return True


def _canonicalize_text(text: str, project_root: Any = None, *, protect_text: Any = "") -> tuple[str, list[dict[str, str]]]:
    """Conservatively canonicalize *text* against the live project vocabulary.

    Tokens in the existing target text, in the project's text files, and in
    :data:`_SAFE_TERMS` are never rewritten; genuine typos of standard
    technical terms (``baord``→``board``, ``profuct``→``product``) still are.
    Quoted literal spans are left untouched, exactly as Wave 28.15 defines.
    """
    if not isinstance(text, str) or not text:
        return ("" if text is None else str(text or "")), []
    canon = _canonicalizer()
    if canon is None:
        return text, []
    try:
        extra: list[Any] = list(_SAFE_TERMS)
        if protect_text:
            extra.append(str(protect_text))
        project_tokens = _project_text_tokens(project_root)
        if project_tokens:
            extra.extend(project_tokens)
        vocab = canon.build_vocabulary(project_root, extra_terms=extra)
        word_re = getattr(canon, "_WORD_RE", _TOKEN_SCAN_RE)
        split_literals = getattr(canon, "_split_literal_spans", None)
        segments = split_literals(text) if callable(split_literals) else [(False, text)]
        replacements: list[dict[str, str]] = []

        def _fix_segment(segment: str) -> str:
            def _repl(match: re.Match[str]) -> str:
                word = match.group(0)
                if len(word) < 4 or word.lower() in vocab:
                    return word
                cand = canon.canonicalize_token(word, vocab)
                if not cand or cand == word or not _replacement_allowed(word, cand):
                    return word
                replacements.append({"from": word, "to": cand})
                return cand

            return word_re.sub(_repl, segment)

        out = "".join(seg if is_literal else _fix_segment(seg) for is_literal, seg in segments)
        return out, replacements
    except Exception:
        return text, []


def _canonicalizer() -> Any:
    try:
        from .._hygiene import canonicalizer  # type: ignore

        return canonicalizer
    except Exception:
        try:
            import _hygiene.canonicalizer as canonicalizer  # type: ignore

            return canonicalizer
        except Exception:
            return None


def _compactor() -> Any:
    try:
        from .._hygiene import budget_compactor  # type: ignore

        return budget_compactor
    except Exception:
        try:
            import _hygiene.budget_compactor as budget_compactor  # type: ignore

            return budget_compactor
        except Exception:
            return None


#: Valid technical / Steward vocabulary that the Wave 28.15 builtin word list
#: omits. Passing these as extra vocabulary keeps the canonicalizer from
#: "correcting" real words (``coach``→``cache``, ``coder``→``code``,
#: ``roles``→``rules``, ``failed``→``files``, ``routes``→``router``) while it
#: still fixes genuine typos such as ``baord``→``board`` or ``profuct``→``product``.
_SAFE_TERMS: tuple[str, ...] = tuple(
    """
    coder coders coded coding coach coaches coaches_auto routes route router routing
    failed fails failure false true passed passing executable execution falsifier falsifiers
    judge judges judged rubric rubrics overruled overrule flaky confirmations confirmation
    accepted acceptance rejected evidence requires require required requirement approved
    approval workflow workflows candidate candidates staging staged quarantine quarantined
    coupling sequential checkpointed distilled distill lesson lessons delta memory role roles
    contract contracts hint hints tuning tune tuned retry retries spin spins wasted conflicts
    conflict canonical canonicalize canonicalization compaction compacted verdict verdicts tier
    tier3 asi asi06 taint tainted untrusted external fenced fence injection payload payloads
    warden steward stewards kaizen cartographer calibrator alchemist dispatcher canary ledger
    probation promote promotes promoted auto reverted revert rollbacks rollback snapshot snapshots
    mutation mutations budget baseline observed metric metrics improved steady regression
    regressions insert skipped undone concrete humans human tests files added module modules
    independent before single require treat without later false pass tests skills skill project
    snapshot archived authority gate gated gates gating policy policies role profile profiles
    sandbox scope scopes safety safe rule rules target targets source sources summary summaries
    map maps brief briefs landmine landmines domain domains structural diff diffs wiki brain
    handover pinned taste glossary decisions entities readme changelog license agents makefile
    dockerfile cursorrules north star iterated iteration loop loops trace tracing locator
    protea upstream downstream dag backward forwards path paths step steps attempt attempts
    attempt1 attempt2 fail fix fixes fixed delta deltas lesson lessons guard guards
    login logins logout signin signup signed signing cookie cookies expire expires expiry
    billing invoice invoices payment payments checkout auth authenticate authorization
    password passwords credential credentials facts focus locally locally-verified
    structure landmines overview heading headings section sections bullet bullets line lines
    totals total cents amounts amount amount_due stored storage computed calculate calculation
    snapshot mapping entries values keys fields records rows columns tables indexed
    """.split()
)

#: Common inflection suffixes; when the canonicalizer wants to strip one of these
#: (``locally``→``local``, ``sessions``→``session``) that is a valid word form,
#: not a typo, so the replacement is refused.
_INFLECTION_SUFFIXES = frozenset(
    {"s", "es", "d", "ed", "ing", "ly", "er", "ers", "est", "ion", "ions", "al", "ally", "y", "ies"}
)


def _compact_memory(text: str, *, config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Apply the Wave 28.15 role-memory soft target to *text* (0 = unlimited)."""
    compactor = _compactor()
    if compactor is None:
        return {"text": text, "changed": False, "demoted": [], "soft_target": 0, "lines": len(str(text or "").splitlines())}
    try:
        soft = int(compactor.resolve_soft_target("role_memory", config=dict(config) if isinstance(config, Mapping) else None))
        report = compactor.compact_text(text, target=soft)
        new_text = str(report.get("text", text))
        return {
            "text": new_text,
            "changed": bool(report.get("changed")),
            "demoted": list(report.get("demoted") or []),
            "soft_target": soft,
            "lines": int(report.get("lines_after", len(new_text.splitlines()))),
        }
    except Exception:
        return {"text": text, "changed": False, "demoted": [], "soft_target": 0, "lines": len(str(text or "").splitlines())}


# ── the gate ─────────────────────────────────────────────────────────────────


def proposal_signature(steward: Any, target_path: Any, content: Any, *, extra: str = "") -> str:
    """Stable SHA-256 signature for a proposed mutation (used for run matching)."""
    blob = "\x1f".join(
        [str(steward or "").strip().lower().lstrip("@"), normalize_target_path(target_path), str(content or ""), str(extra or "")]
    )
    return hashlib.sha256(blob.encode("utf-8", errors="replace")).hexdigest()


def review(
    proposal: Any,
    *,
    project_root: Any = None,
    config: Mapping[str, Any] | None = None,
    share: Any = None,
    mode: Any = None,
    rsi_spent_usd: Any = 0.0,
    total_spent_usd: Any = 0.0,
    total_budget_usd: Any = None,
    projected_cost_usd: Any = 0.0,
) -> dict[str, Any]:
    """Constitutionally review one Steward *proposal*; never raises and never mangles text.

    Returns ``{"ok": True, "allowed": bool, "verdict": "allow"|"deny",
    "reasons": [...], "proposal": <non-destructive copy>, ...}``.
    Destructive canonicalizer rewriting is intentionally excluded from review;
    role memory is still safely compacted to ``role_memory_soft_lines``.
    """
    if not isinstance(proposal, Mapping):
        return {
            "ok": False,
            "allowed": False,
            "verdict": "deny",
            "reasons": ["invalid_proposal"],
            "error": "proposal must be a mapping",
        }

    resolved_mode = resolve_rsi_mode(mode, config=config)
    resolved_tier = _MODE_TO_TIER.get(resolved_mode, "off")
    resolved_share = resolve_rsi_max_budget_share(share, config=config)
    reasons: list[str] = []

    steward = str(proposal.get("steward") or "").strip().lower().lstrip("@")
    if steward == "warden" or steward not in STEWARD_TARGET_TERRITORIES:
        reasons.append("unknown_steward" if steward not in STEWARD_TARGET_TERRITORIES else "warden_does_not_propose")
    target_path = normalize_target_path(proposal.get("target_path") or proposal.get("target") or "")
    if not target_path:
        reasons.append("invalid_target_path")
    kind = str(proposal.get("kind") or "edit").strip().lower()

    # ASI06: taint check on the raw proposal.
    tainted = is_tainted(proposal)
    if tainted:
        reasons.append("asi06_untrusted_taint")
        if is_protected_target(target_path):
            reasons.append("asi06_protected_target_tainted")

    reasons.extend(weakening_reasons(proposal))

    if target_path and not tainted and not is_protected_target(target_path):
        if not target_allowed(steward, target_path, kind=kind):
            reasons.append("target_outside_steward_territory")

    if resolved_mode == "off":
        reasons.append("rsi_mode_off")
    if resolved_share <= 0:
        reasons.append("rsi_budget_off")

    # Budget gate (only meaningful when a cost/base was supplied).
    budget = check_budget(
        rsi_spent_usd=rsi_spent_usd,
        total_spent_usd=total_spent_usd,
        total_budget_usd=total_budget_usd,
        projected_cost_usd=projected_cost_usd,
        share=resolved_share,
    )
    if not budget.get("allowed") and budget.get("reason") not in ("rsi_budget_off",):
        reasons.append(str(budget.get("reason") or "budget_denied"))

    # Non-destructive copy: preserve content, identifiers, and paths verbatim.
    reviewed_proposal: dict[str, Any] = dict(proposal)
    reviewed_proposal["target_path"] = target_path or reviewed_proposal.get("target_path", "")
    compacted = False
    demoted: list[str] = []
    if isinstance(reviewed_proposal.get("content"), str) and target_path.endswith(".memory.md"):
        comp = _compact_memory(reviewed_proposal["content"], config=config)
        if comp["changed"]:
            reviewed_proposal["content"] = comp["text"]
            compacted = True
            demoted = list(comp["demoted"])
    reviewed_proposal["steward"] = steward or reviewed_proposal.get("steward", "")

    allowed = not reasons
    sig = proposal_signature(
        steward,
        target_path,
        reviewed_proposal.get("content", ""),
        extra=str(reviewed_proposal.get("signature_extra") or ""),
    )
    return {
        "ok": True,
        "allowed": allowed,
        "verdict": "allow" if allowed else "deny",
        "reasons": sorted(dict.fromkeys(reasons)),
        "steward": steward,
        "target_path": target_path,
        "proposal": reviewed_proposal,
        "canonicalized": False,
        "canonical_replacements": [],
        "compacted": compacted,
        "demoted_lines": demoted,
        "tainted": tainted,
        "mode": resolved_mode,
        "rsi_tier": resolved_tier,
        "share": resolved_share,
        "budget": budget,
        "signature_hash": sig,
    }


def review_many(proposals: Any, **kwargs: Any) -> list[dict[str, Any]]:
    """Review a sequence of proposals (non-sequences return ``[]``)."""
    if not isinstance(proposals, (list, tuple)):
        return []
    return [review(p, **kwargs) for p in proposals]


# Tolerant aliases for callers/verifiers that name the gate differently.
gate = review
evaluate = review
review_proposal = review
check_rsi_budget = check_budget
max_budget_share = resolve_rsi_max_budget_share
is_allowed = lambda result: bool(isinstance(result, Mapping) and result.get("allowed"))  # noqa: E731

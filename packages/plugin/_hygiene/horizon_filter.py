"""Wave 28.15 — Utterance-Horizon Classifier.

Separates user directives into three horizons:

* ``EPHEMERAL_TURN`` — turn-only commands ("skip tests right now", "shorter")
  that must persist at **0%**.
* ``SCOPE_LOCAL`` — directives bound to the current task/scope and discarded
  when the scope closes.
* ``DURABLE_CANDIDATE`` — general preference rules, normalized to a neutral
  one-line rule and promoted only with explicit "always / from now on" wording
  or support from ``>= 3`` closed scopes.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

EPHEMERAL_TURN = "EPHEMERAL_TURN"
SCOPE_LOCAL = "SCOPE_LOCAL"
DURABLE_CANDIDATE = "DURABLE_CANDIDATE"
HORIZONS = (EPHEMERAL_TURN, SCOPE_LOCAL, DURABLE_CANDIDATE)
DEFAULT_DURABLE_SCOPE_THRESHOLD = 3

_EXPLICIT_RE = re.compile(
    r"\b(?:always|from now on|going forward|henceforth|permanently|forever|"
    r"every time|whenever|by default|default to|from this point forward|"
    r"in all future|never again|never)\b",
    re.IGNORECASE,
)

_EPHEMERAL_RE = re.compile(
    r"\b(?:right now|for this turn|in this turn|this turn only|just this once|"
    r"this once|one time only|just this time|for this reply|for this message|"
    r"temporarily|just temporarily|at the moment|for the time being|"
    r"skip (?:the )?tests right now|no tests right now|stop for now)\b",
    re.IGNORECASE,
)

_TERSE_TURN_RE = re.compile(
    r"^(?:shorter|longer|brief|be brief|be concise|more concise|less verbose|"
    r"verbose|faster|slower|stop|continue|go on|skip|retry|again|yes|no|ok|"
    r"okay|thanks|thank you|skip tests|skip the tests|no tests|"
    r"shorter please|be shorter|make it shorter|make it brief)[.!?]*$",
    re.IGNORECASE,
)

_SCOPE_LOCAL_RE = re.compile(
    r"\b(?:for this scope|in this scope|for the scope|this scope only|"
    r"for this task|in this task|for the task|during this task|"
    r"for this run|in this run|for the run|this run only|"
    r"for this session|in this session|for the session|"
    r"for this branch|on this branch|for this pr|for this feature|"
    r"for this sprint|for this project|in this project|in this repo|"
    r"for this repo|for now|until we finish|until this is done|"
    r"until the task is done|for the remainder of this)\b",
    re.IGNORECASE,
)

_DURABLE_CANDIDATE_RE = re.compile(
    r"\b(?:prefer|i want you to|i'd like you to|i would like you to|"
    r"use .+ instead|instead of|don't ever|do not ever|avoid|"
    r"for all|in general|on every|as a rule|we should)\b",
    re.IGNORECASE,
)

_NEGATED_NEVER_RE = re.compile(r"\bnever\s+mind\b", re.IGNORECASE)

_LEAD_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^always[,\s]+please[,\s]+", re.IGNORECASE), "Always "),
    (re.compile(r"^(?:please|hey|ok(?:ay)?|so|well)[,\s]+", re.IGNORECASE), ""),
    (re.compile(r"^(?:can|could|would|will)\s+you\s+(?:please\s+)?", re.IGNORECASE), ""),
    (
        re.compile(
            r"^(?:i\s+want\s+you\s+to|i'?d\s+like\s+you\s+to|i\s+would\s+like\s+you\s+to|"
            r"i\s+need\s+you\s+to|i'?d\s+prefer\s+you\s+to|i\s+would\s+prefer\s+you\s+to)\s+",
            re.IGNORECASE,
        ),
        "",
    ),
    (re.compile(r"^remember\s+to\s+", re.IGNORECASE), ""),
    (re.compile(r"^make\s+sure\s+(?:to|you)\s+", re.IGNORECASE), ""),
    (re.compile(r"^i\s+prefer\s+", re.IGNORECASE), "Prefer "),
    (re.compile(r"^i'?d\s+prefer\s+", re.IGNORECASE), "Prefer "),
    (re.compile(r"^i\s+would\s+prefer\s+", re.IGNORECASE), "Prefer "),
    (
        re.compile(r"^(?:from\s+now\s+on|going\s+forward|henceforth|permanently)[,\s]+", re.IGNORECASE),
        "Always ",
    ),
)


def normalize_rule(text: Any) -> str:
    """Normalize a durable directive into one neutral rule line."""
    raw = re.sub(r"\s+", " ", str(text or "").strip())
    if not raw:
        return ""
    changed = True
    while changed and raw:
        changed = False
        for pattern, repl in _LEAD_PATTERNS:
            new = pattern.sub(repl, raw, count=1)
            if new != raw:
                raw = new.strip()
                changed = True
                break
    raw = re.sub(r"\s+", " ", raw).strip()
    raw = re.sub(r"[\s,;:]+please[.!?]*$", "", raw, flags=re.IGNORECASE).strip()
    raw = raw.strip("\"'` ")
    raw = raw.rstrip(" .!,;:")
    if not raw:
        return ""
    if raw[:1].islower():
        raw = raw[:1].upper() + raw[1:]
    return raw + "."


def _as_support_count(closed_scopes: Any) -> int:
    if closed_scopes is None:
        return 0
    if isinstance(closed_scopes, bool):
        return int(closed_scopes)
    if isinstance(closed_scopes, int):
        return max(0, closed_scopes)
    if isinstance(closed_scopes, dict):
        return max(0, len(closed_scopes))
    if isinstance(closed_scopes, (list, tuple, set, frozenset)):
        seen: set[str] = set()
        for idx, item in enumerate(closed_scopes):
            if isinstance(item, dict):
                ident = item.get("scope_id") or item.get("id") or idx
            else:
                ident = item if item not in (None, "") else idx
            seen.add(str(ident))
        return len(seen)
    return 0


def _history_support(history: Any, rule: str) -> int:
    if not history:
        return 0
    if isinstance(history, int):
        return max(0, history)
    seen: set[str] = set()
    for idx, item in enumerate(history):
        if isinstance(item, dict):
            item_text = item.get("text") or item.get("directive") or item.get("rule")
            if item_text and normalize_rule(item_text) != rule:
                continue
            ident = item.get("scope_id") or item.get("id") or idx
            seen.add(str(ident))
        else:
            if normalize_rule(str(item)) == rule:
                seen.add(f"h{idx}")
    return len(seen)


def classify_directive(
    text: Any,
    *,
    explicit: bool | None = None,
    closed_scopes: Any = 0,
    prior_observations: int = 0,
    history: Any = None,
    scope_id: Any = None,
) -> dict[str, Any]:
    """Classify one directive; never raises.

    Returns ``horizon``, ``should_persist``, ``normalized_rule``, ``explicit``,
    ``support_count``, ``required_support`` and a human-readable ``reason``.
    """
    raw = str(text or "").strip()
    if not raw:
        return {
            "ok": True,
            "horizon": EPHEMERAL_TURN,
            "should_persist": False,
            "explicit": False,
            "normalized_rule": "",
            "support_count": 0,
            "required_support": DEFAULT_DURABLE_SCOPE_THRESHOLD,
            "scope_id": scope_id,
            "reason": "empty directive",
        }
    compact = re.sub(r"\s+", " ", raw)
    has_explicit = bool(_EXPLICIT_RE.search(compact)) and not bool(
        _NEGATED_NEVER_RE.search(compact)
    )
    if explicit is True:
        has_explicit = True

    if has_explicit:
        horizon = DURABLE_CANDIDATE
        reason = "explicit always/from-now-on wording"
    elif _EPHEMERAL_RE.search(compact) or _TERSE_TURN_RE.match(compact):
        horizon = EPHEMERAL_TURN
        reason = "turn-only wording"
    elif _SCOPE_LOCAL_RE.search(compact):
        horizon = SCOPE_LOCAL
        reason = "bound to current scope/task"
    elif _DURABLE_CANDIDATE_RE.search(compact):
        horizon = DURABLE_CANDIDATE
        reason = "general preference wording"
    else:
        horizon = SCOPE_LOCAL
        reason = "default task-local directive"

    rule = normalize_rule(compact) if horizon == DURABLE_CANDIDATE else ""
    base_support = _as_support_count(closed_scopes)
    hist_support = _history_support(history, rule) if rule else 0
    try:
        prior = max(0, int(prior_observations or 0))
    except (TypeError, ValueError):
        prior = 0
    support = max(base_support, hist_support) + prior
    should_persist = bool(
        horizon == DURABLE_CANDIDATE
        and (has_explicit or support >= DEFAULT_DURABLE_SCOPE_THRESHOLD)
    )
    if horizon == DURABLE_CANDIDATE and not should_persist:
        reason = (
            f"durable candidate needs explicit wording or >= "
            f"{DEFAULT_DURABLE_SCOPE_THRESHOLD} closed scopes (has {support})"
        )
    return {
        "ok": True,
        "horizon": horizon,
        "should_persist": should_persist,
        "explicit": bool(has_explicit),
        "normalized_rule": rule,
        "support_count": support,
        "required_support": DEFAULT_DURABLE_SCOPE_THRESHOLD,
        "scope_id": scope_id,
        "reason": reason,
    }


def should_persist(text: Any, **kwargs: Any) -> bool:
    """Convenience boolean gate around :func:`classify_directive`."""
    try:
        return bool(classify_directive(text, **kwargs).get("should_persist"))
    except Exception:
        return False


def filter_directives(
    items: Iterable[Any],
    *,
    closed_scopes: Any = 0,
    prior_observations: int = 0,
) -> dict[str, Any]:
    """Classify a batch; return persisted durable rules vs discarded items."""
    persisted: list[dict[str, Any]] = []
    discarded: list[dict[str, Any]] = []
    counts = {EPHEMERAL_TURN: 0, SCOPE_LOCAL: 0, DURABLE_CANDIDATE: 0}
    for idx, item in enumerate(items or []):
        if isinstance(item, dict):
            text = item.get("text") or item.get("directive") or ""
            item_scopes = item.get("closed_scopes", closed_scopes)
            item_prior = item.get("prior_observations", prior_observations)
            explicit = item.get("explicit")
            history = item.get("history")
            scope_id = item.get("scope_id")
        else:
            text = item
            item_scopes = closed_scopes
            item_prior = prior_observations
            explicit = None
            history = None
            scope_id = None
        result = classify_directive(
            text,
            explicit=explicit,
            closed_scopes=item_scopes,
            prior_observations=item_prior,
            history=history,
            scope_id=scope_id,
        )
        result["index"] = idx
        counts[result["horizon"]] = counts.get(result["horizon"], 0) + 1
        if result["should_persist"]:
            persisted.append(result)
        else:
            discarded.append(result)
    return {
        "ok": True,
        "persisted": persisted,
        "discarded": discarded,
        "counts": counts,
        "persisted_rules": [row["normalized_rule"] for row in persisted],
        "threshold": DEFAULT_DURABLE_SCOPE_THRESHOLD,
    }


classify = classify_directive
classify_utterance = classify_directive


__all__ = [
    "DEFAULT_DURABLE_SCOPE_THRESHOLD",
    "DURABLE_CANDIDATE",
    "EPHEMERAL_TURN",
    "HORIZONS",
    "SCOPE_LOCAL",
    "classify",
    "classify_directive",
    "classify_utterance",
    "filter_directives",
    "normalize_rule",
    "should_persist",
]

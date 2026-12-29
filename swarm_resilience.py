"""Provider circuit breaker, rate-limit backoff, adaptive concurrency, and OS-safe cleanup."""

from __future__ import annotations

import os
import random
import re
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Literal

TERMINAL_HTTP_CODES: frozenset[int] = frozenset({401, 402, 403})
TRANSIENT_HTTP_CODES: frozenset[int] = frozenset({429, 502, 503, 504, 529})

TERMINAL_FAILOVER_REASONS: frozenset[str] = frozenset(
    {"billing", "auth", "auth_permanent"}
)
TRANSIENT_FAILOVER_REASONS: frozenset[str] = frozenset(
    {"server_error", "timeout", "rate_limit", "overloaded"}
)

TERMINAL_PATTERNS: tuple[str, ...] = (
    "insufficient_quota",
    "billing_hard_limit_reached",
    "enforced_spend_limit_reached",
    "credit balance is too low",
    "payment_required",
    "invalid_api_key",
    "authentication_error",
    "account_deactivated",
    "quota exceeded",
)

TRANSIENT_PATTERNS: tuple[str, ...] = (
    "rate_limit",
    "rate limit",
    "too_many_requests",
    "too many requests",
    "overloaded",
    "service_unavailable",
    "service unavailable",
    "bad_gateway",
    "gateway_timeout",
    "temporarily unavailable",
    "capacity",
)

_DURATION_PART_RE = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>ms|s|m|h)(?![A-Za-z])", re.IGNORECASE
)
_MAX_RETRY_AFTER_CAP_S = 300.0
_MIN_POSITIVE_JITTER_S = 0.05

FailureCategory = Literal["none", "billing_or_auth", "transient_capacity", "unknown"]


@dataclass(frozen=True, slots=True)
class FailureClassification:
    """Structured classification of an upstream provider or model failure."""

    category: FailureCategory
    terminal: bool
    retryable: bool
    status_code: int | None
    reason: str
    retry_after_s: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "terminal": self.terminal,
            "retryable": self.retryable,
            "status_code": self.status_code,
            "reason": self.reason,
            "retry_after_s": self.retry_after_s,
        }


def _parse_duration_token(raw: str) -> float | None:
    text = raw.strip()
    if not text:
        return None
    matches = list(_DURATION_PART_RE.finditer(text))
    if not matches:
        return None
    total = 0.0
    for match in matches:
        val = float(match.group("value"))
        unit = match.group("unit").lower()
        if unit == "ms":
            total += val / 1000.0
        elif unit == "s":
            total += val
        elif unit == "m":
            total += val * 60.0
        elif unit == "h":
            total += val * 3600.0
    return total if total > 0 else None


def parse_retry_after_headers(
    headers: Mapping[str, Any] | None,
    *,
    now_ts: float | None = None,
) -> float | None:
    """Parse Retry-After or x-ratelimit-reset-* headers into bounded seconds."""
    if not isinstance(headers, Mapping):
        return None
    lowered = {str(k).strip().lower(): str(v).strip() for k, v in headers.items() if v is not None}
    now = time.time() if now_ts is None else float(now_ts)

    # 1. Standard Retry-After (seconds or HTTP-date)
    retry_after = lowered.get("retry-after")
    if retry_after:
        try:
            seconds = float(retry_after)
            if seconds >= 0:
                return min(_MAX_RETRY_AFTER_CAP_S, seconds)
        except ValueError:
            try:
                dt = parsedate_to_datetime(retry_after)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                delta = dt.timestamp() - now
                return min(_MAX_RETRY_AFTER_CAP_S, max(0.0, delta))
            except (TypeError, ValueError, OverflowError):
                pass

    # 2. Provider x-ratelimit-reset-* headers (duration strings, relative seconds, or epoch ts)
    candidates: list[float] = []
    for key in (
        "x-ratelimit-reset-requests",
        "x-ratelimit-reset-tokens",
        "x-ratelimit-reset",
        "ratelimit-reset",
    ):
        raw = lowered.get(key)
        if not raw:
            continue
        dur = _parse_duration_token(raw)
        if dur is not None:
            candidates.append(dur)
            continue
        try:
            numeric = float(raw)
        except ValueError:
            continue
        if numeric > 1_000_000_000:  # Unix epoch seconds
            candidates.append(max(0.0, numeric - now))
        elif numeric >= 0:
            candidates.append(numeric)

    if candidates:
        return min(_MAX_RETRY_AFTER_CAP_S, max(candidates))
    return None


def compute_backoff_s(
    attempt: int,
    *,
    retry_after_s: float | None = None,
    base_s: float = 1.0,
    cap_s: float = 60.0,
    rng: Callable[[], float] | None = None,
) -> float:
    """Compute bounded exponential backoff with strictly positive random jitter."""
    step = max(0, int(attempt))
    base = max(0.1, float(base_s))
    cap = max(base, float(cap_s))
    exp_delay = min(cap, base * (2 ** min(step, 10)))
    rand_fn = rng if rng is not None else random.random
    rand_u = max(0.0, min(1.0, float(rand_fn())))
    jitter = _MIN_POSITIVE_JITTER_S + rand_u * min(exp_delay * 0.5, 5.0)
    computed = min(cap + 5.0, exp_delay + jitter)
    if retry_after_s is not None and retry_after_s > 0:
        floor = min(_MAX_RETRY_AFTER_CAP_S, float(retry_after_s))
        return max(computed, floor + _MIN_POSITIVE_JITTER_S)
    return computed


def _normalize_reason_token(raw: str) -> str:
    token = (raw or "").strip().lower()
    if token.startswith("failoverreason."):
        token = token.split(".", 1)[1]
    return token


def classify_provider_error(
    *,
    status_code: int | None = None,
    error_code: str = "",
    message: str = "",
    reason: str = "",
    headers: Mapping[str, Any] | None = None,
    now_ts: float | None = None,
) -> FailureClassification:
    """Classify an API/provider failure into terminal billing/auth vs transient capacity."""
    combined = " ".join(
        part.strip() for part in (error_code, reason, message) if isinstance(part, str) and part.strip()
    )
    lowered = combined.lower()
    reason_token = _normalize_reason_token(reason)
    code_token = _normalize_reason_token(error_code)
    code_int: int | None = None
    if status_code is not None:
        try:
            code_int = int(status_code)
        except (TypeError, ValueError):
            code_int = None

    if (
        code_int in TERMINAL_HTTP_CODES
        or reason_token in TERMINAL_FAILOVER_REASONS
        or code_token in TERMINAL_FAILOVER_REASONS
        or any(pat in lowered for pat in TERMINAL_PATTERNS)
    ):
        detail = combined or f"HTTP {code_int} terminal billing/authentication error"
        return FailureClassification(
            category="billing_or_auth",
            terminal=True,
            retryable=False,
            status_code=code_int,
            reason=detail[:320],
            retry_after_s=None,
        )

    retry_after = parse_retry_after_headers(headers, now_ts=now_ts)
    if (
        code_int in TRANSIENT_HTTP_CODES
        or reason_token in TRANSIENT_FAILOVER_REASONS
        or code_token in TRANSIENT_FAILOVER_REASONS
        or any(pat in lowered for pat in TRANSIENT_PATTERNS)
    ):
        detail = combined or f"HTTP {code_int} transient capacity or rate-limit error"
        return FailureClassification(
            category="transient_capacity",
            terminal=False,
            retryable=True,
            status_code=code_int,
            reason=detail[:320],
            retry_after_s=retry_after,
        )

    return FailureClassification(
        category="unknown",
        terminal=False,
        retryable=False,
        status_code=code_int,
        reason=(combined or "unclassified provider error")[:320],
        retry_after_s=retry_after,
    )


@dataclass(slots=True)
class CircuitBreakerState:
    """Per-run circuit breaker with sticky terminal halt, cooldown expiry, and recovery."""

    max_concurrency: int
    adaptive_concurrency: int
    tripped: bool = False
    category: FailureCategory = "none"
    reason: str = ""
    retry_after_s: float = 0.0
    retry_after_until: float = 0.0
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    preserved_completed_packets: int = 0
    updated_at: float = 0.0

    def record_failure(
        self,
        classification: FailureClassification,
        *,
        completed_packets: int = 0,
        rng: Callable[[], float] | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Apply a failure classification while always preserving completed packet counts."""
        now = time.time() if now_ts is None else float(now_ts)
        self.preserved_completed_packets = max(self.preserved_completed_packets, int(completed_packets))
        self.consecutive_successes = 0
        self.consecutive_failures += 1
        self.updated_at = now

        # Sticky terminal billing/auth breaker: subsequent transient/unknown failures from
        # in-flight siblings must NEVER downgrade category, tripped, or adaptive_concurrency.
        if self.tripped and self.category == "billing_or_auth":
            self.adaptive_concurrency = 0
            self.retry_after_s = 0.0
            self.retry_after_until = 0.0
            return self.to_dict()

        if classification.terminal:
            self.tripped = True
            self.category = "billing_or_auth"
            self.reason = classification.reason
            self.retry_after_s = 0.0
            self.retry_after_until = 0.0
            self.adaptive_concurrency = 0
            return self.to_dict()

        if classification.category == "transient_capacity":
            delay = compute_backoff_s(
                self.consecutive_failures - 1,
                retry_after_s=classification.retry_after_s,
                rng=rng,
            )
            self.category = "transient_capacity"
            self.reason = classification.reason
            self.retry_after_s = round(delay, 3)
            self.adaptive_concurrency = max(1, self.adaptive_concurrency // 2)
            # Trip soft pause after repeated consecutive transient errors (3+) or explicit Retry-After
            if self.consecutive_failures >= 3 or (classification.retry_after_s or 0.0) > 0:
                self.tripped = True
                self.retry_after_until = round(now + delay, 3)
            else:
                self.retry_after_until = 0.0
            return self.to_dict()

        return self.to_dict()

    def is_blocking(self, *, now_ts: float | None = None) -> tuple[bool, float]:
        """Return (is_blocked, remaining_cooldown_s) respecting transient cooldown expiry."""
        if not self.tripped:
            return False, 0.0
        if self.category == "billing_or_auth":
            return True, 0.0
        now = time.time() if now_ts is None else float(now_ts)
        if self.retry_after_until > 0:
            remaining = self.retry_after_until - now
            if remaining <= 0:
                return False, 0.0
            return True, round(remaining, 3)
        if self.updated_at > 0 and self.retry_after_s > 0:
            remaining = (self.updated_at + self.retry_after_s) - now
            if remaining <= 0:
                return False, 0.0
            return True, round(remaining, 3)
        return True, round(max(0.0, self.retry_after_s), 3)

    def record_success(self, *, now_ts: float | None = None) -> dict[str, Any]:
        """Record a healthy model call without clearing active terminal or cooldown halts."""
        if self.category == "billing_or_auth" and self.tripped:
            return self.to_dict()
        now = time.time() if now_ts is None else float(now_ts)
        if self.tripped and self.category == "transient_capacity":
            blocked, _remaining = self.is_blocking(now_ts=now)
            if blocked:
                return self.to_dict()
        self.consecutive_failures = 0
        self.consecutive_successes += 1
        self.updated_at = now
        if self.category == "transient_capacity":
            self.tripped = False
            self.retry_after_s = 0.0
            self.retry_after_until = 0.0
            if self.consecutive_successes >= 3:
                self.adaptive_concurrency = min(self.max_concurrency, self.adaptive_concurrency + 1)
                self.consecutive_successes = 0
                if self.adaptive_concurrency >= self.max_concurrency:
                    self.category = "none"
                    self.reason = ""
        return self.to_dict()

    def reset(self) -> dict[str, Any]:
        """Explicit operator reset after resolving billing, quota, or capacity issues."""
        self.tripped = False
        self.category = "none"
        self.reason = ""
        self.retry_after_s = 0.0
        self.retry_after_until = 0.0
        self.consecutive_failures = 0
        self.consecutive_successes = 0
        self.adaptive_concurrency = max(1, self.max_concurrency)
        self.updated_at = time.time()
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        return {
            "tripped": self.tripped,
            "category": "" if self.category == "none" else self.category,
            "reason": self.reason,
            "retry_after_s": round(self.retry_after_s, 3),
            "retry_after_until": round(self.retry_after_until, 3),
            "adaptive_concurrency": self.adaptive_concurrency,
            "consecutive_failures": self.consecutive_failures,
            "consecutive_successes": self.consecutive_successes,
            "preserved_completed_packets": self.preserved_completed_packets,
        }


def win32_subprocess_kwargs() -> dict[str, Any]:
    """Return safe cross-platform subprocess kwargs (CREATE_NO_WINDOW on Windows)."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _is_unsafe_delete_target(target: Path) -> bool:
    try:
        resolved = target.resolve()
    except OSError:
        resolved = target
    if resolved == resolved.parent:  # filesystem root (/ or C:\)
        return True
    try:
        if resolved == Path.home().resolve():
            return True
    except (RuntimeError, OSError):
        pass
    return False


def _clear_readonly_and_retry(func: Callable[[str], Any], path: str, _exc: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    except OSError:
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
    func(path)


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


def safe_remove_tree(path: Path, *, boundary: Path | None = None) -> bool:
    """Cross-platform directory cleanup handling symlinks/junctions and Windows readonly bits."""
    if not path.exists() and not path.is_symlink():
        return False
    if _is_unsafe_delete_target(path):
        raise ValueError(f"Refusing to remove protected root or home directory: {path}")
    if boundary is not None:
        resolved_boundary = boundary.resolve()
        parent_resolved = path.parent.resolve()
        if parent_resolved != resolved_boundary and not parent_resolved.is_relative_to(resolved_boundary):
            raise ValueError(f"Refusing to remove path outside boundary {resolved_boundary}: {path}")
    if path.is_symlink() or _is_junction(path):
        try:
            path.unlink()
        except OSError:
            os.rmdir(path)
        return True
    if path.is_file():
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        path.unlink(missing_ok=True)
        return True
    attempts = 6 if os.name == "nt" else 1
    for attempt in range(attempts):
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=_clear_readonly_and_retry)
            else:
                shutil.rmtree(path, onerror=_clear_readonly_and_retry)
            return True
        except (PermissionError, OSError):
            if attempt + 1 >= attempts or not path.exists():
                if not path.exists():
                    return True
                raise
            # Exponential backoff on Windows totaling 3.1s (0.1 + 0.2 + 0.4 + 0.8 + 1.6) >= 2s.
            time.sleep(0.1 * (2 ** attempt))
    return not path.exists()


def cleanup_stale_run_directories(
    workspace_root: Path,
    *,
    max_stored_runs: int = 25,
    active_run_ids: Sequence[str] = (),
) -> dict[str, list[str]]:
    """Run bounded garbage collection across .swarm/artifacts and .swarm/workspaces."""
    cap = max(1, int(max_stored_runs))
    keep = {rid.strip() for rid in active_run_ids if isinstance(rid, str) and rid.strip()}
    removed: dict[str, list[str]] = {"artifacts": [], "workspaces": [], "backups": []}

    for bucket in ("artifacts", "workspaces", "backups"):
        bucket_dir = workspace_root / ".swarm" / bucket
        if not bucket_dir.is_dir():
            continue
        entries = [entry for entry in bucket_dir.iterdir() if entry.is_dir()]
        if len(entries) <= cap:
            continue
        entries.sort(key=lambda entry: entry.stat().st_mtime)
        remaining = len(entries)
        for entry in entries:
            if remaining <= cap:
                break
            if entry.name in keep:
                continue
            if safe_remove_tree(entry, boundary=bucket_dir):
                removed[bucket].append(entry.name)
                remaining -= 1
    return removed


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Bounded PEM private key blocks (linear-time, no unbounded backtracking).
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----[\s\S]{0,16384}?-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----"
        ),
        "<redacted>",
    ),
    # Cloud / AI / VCS / SaaS / registry / package tokens.
    (re.compile(r"(?<![A-Za-z0-9-])sk-(?:ant|proj|live|test|svcacct)?-?[A-Za-z0-9_\-]{16,256}\b"), "<redacted>"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{16,256}\b"), "<redacted>"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "<redacted>"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{24,128}\b"), "<redacted>"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{16,256}\b"), "<redacted>"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{20,256}\b"), "<redacted>"),
    (re.compile(r"\bpypi-[A-Za-z0-9_\-]{16,256}\b"), "<redacted>"),
    (re.compile(r"\bhf_[A-Za-z0-9]{16,256}\b"), "<redacted>"),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{16,256}\b"), "<redacted>"),
    (re.compile(r"\bdop_v1_[a-f0-9]{32,128}\b"), "<redacted>"),
    (re.compile(r"\bSG\.[A-Za-z0-9_\-]{16,128}\.[A-Za-z0-9_\-]{16,128}\b"), "<redacted>"),
    # JWT triples (eyJ... . eyJ... . sig).
    (
        re.compile(
            r"\beyJ[A-Za-z0-9_\-]{4,1024}\.eyJ[A-Za-z0-9_\-]{4,4096}\.[A-Za-z0-9_\-]{4,1024}\b"
        ),
        "<redacted>",
    ),
    # URL embedded credentials: scheme://user:pass@host
    (
        re.compile(
            r"([A-Za-z][A-Za-z0-9+.\-]{1,20}://)([^/\s:@?#]{1,128}:)([^/\s@?#]{1,256})(@)"
        ),
        r"\1\2<redacted>\4",
    ),
    # HTTP Authorization: Basic / Bearer (header, JSON, or YAML forms).
    (
        re.compile(
            r"(?i)\b(authorization['\"]?\s*[:=]\s*['\"]?(?:basic|bearer)\s+)([A-Za-z0-9._\-+/=]{4,512})"
        ),
        r"\1<redacted>",
    ),
    # Standalone Bearer <token>.
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-+/=]{16,512}"), r"\1<redacted>"),
    # Standalone Basic <base64-like token> (requires digit/+/= or internal mixed case to avoid prose).
    (
        re.compile(
            r"(?i)\b(basic\s+)(?=[A-Za-z0-9._\-+/=]{8,512}(?:[\s'\",;&}\]]|$))"
            r"(?=[A-Za-z0-9._\-+/=]*[0-9+/=]|[A-Za-z0-9._\-+/=]*[A-Z][A-Za-z0-9._\-+/=]*[a-z][A-Za-z0-9._\-+/=]*[A-Z])"
            r"([A-Za-z0-9._\-+/=]{8,512})"
        ),
        r"\1<redacted>",
    ),
    # Env, JSON, and YAML key[:=]value pairs with optional arbitrary prefixes and quotes.
    (
        re.compile(
            r"(?i)\b([A-Za-z0-9_]{0,64}(?:api[_-]?key|apikey|secret|password|passwd|private[_-]?key|access[_-]?key)|"
            r"[A-Za-z0-9_]{1,64}_token|access[_-]?token|refresh[_-]?token|auth[_-]?token|bearer[_-]?token)"
            r"(['\"]?\s*[:=]\s*['\"]?)([^'\"\s,&;}\]]{4,512})"
        ),
        r"\1\2<redacted>",
    ),
    # Bare token[:=]value (require alphabetic char so token=500 is preserved).
    (
        re.compile(
            r"(?i)\b(token)(['\"]?\s*[:=]\s*['\"]?)"
            r"(?=[A-Za-z0-9._\-+/=]*[A-Za-z])([A-Za-z0-9._\-+/=]{8,512})"
        ),
        r"\1\2<redacted>",
    ),
)


def redact_secrets(text: str, *, limit: int = 0, services: Any = None) -> str:
    """Replace credential and token literals in *text* with ``<redacted>`` (redact-before-clamp)."""
    out = str(text or "")
    if not out:
        return ""
    redaction = getattr(services, "redaction", None) if services is not None else None
    redact_fn = getattr(redaction, "redact", None)
    if callable(redact_fn):
        try:
            sdk_out = redact_fn(out)
            if isinstance(sdk_out, str) and sdk_out != out:
                out = sdk_out.replace("[REDACTED]", "<redacted>")
        except (ImportError, TypeError, ValueError, AttributeError, RuntimeError):
            pass
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    if limit > 0 and len(out) > limit:
        return out[:limit]
    return out


_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:api[_-]?key|apikey|(?:^|[_-])token$|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|bearer[_-]?token|client[_-]?secret|secret|password|passwd|"
    r"private[_-]?key|authorization)"
)


def _redact_value_fallback(value: Any, *, services: Any = None) -> Any:
    if isinstance(value, str):
        return redact_secrets(value, services=services)
    if isinstance(value, Mapping):
        out: dict[Any, Any] = {}
        for k, v in value.items():
            if isinstance(v, str) and v and _SENSITIVE_KEY_RE.search(str(k)):
                out[k] = "<redacted>"
            else:
                out[k] = _redact_value_fallback(v, services=services)
        return out
    if isinstance(value, list):
        return [_redact_value_fallback(v, services=services) for v in value]
    if isinstance(value, tuple):
        return tuple(_redact_value_fallback(v, services=services) for v in value)
    return value


def _normalize_sdk_redaction_markers(original: Any, redacted: Any) -> Any:
    if isinstance(redacted, str):
        if isinstance(original, str) and redacted == original:
            return redacted
        return redacted.replace("[REDACTED]", "<redacted>")
    if isinstance(redacted, Mapping):
        orig_map = original if isinstance(original, Mapping) else {}
        return {
            (
                k.replace("[REDACTED]", "<redacted>")
                if isinstance(k, str) and k not in orig_map
                else k
            ): _normalize_sdk_redaction_markers(orig_map.get(k), v)
            for k, v in redacted.items()
        }
    if isinstance(redacted, list):
        orig_seq = original if isinstance(original, (list, tuple)) else ()
        return [
            _normalize_sdk_redaction_markers(
                orig_seq[idx] if idx < len(orig_seq) else None, item
            )
            for idx, item in enumerate(redacted)
        ]
    return redacted


def redact_value(value: Any, *, services: Any = None) -> Any:
    """Recursively scrub secrets inside mappings, lists, tuples, and strings."""
    if isinstance(value, str):
        return redact_secrets(value, services=services)
    leaf_services = services
    if services is not None and isinstance(value, (Mapping, list, tuple)):
        redaction = getattr(services, "redaction", None)
        redact_val_fn = getattr(redaction, "redact_value", None)
        if callable(redact_val_fn):
            try:
                sdk_out = redact_val_fn(value)
                value = _normalize_sdk_redaction_markers(value, sdk_out)
                leaf_services = None
            except (ImportError, TypeError, ValueError, AttributeError, RuntimeError):
                pass
    return _redact_value_fallback(value, services=leaf_services)

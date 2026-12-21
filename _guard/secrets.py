"""Canonical SSOT for secret redaction and sensitive store/credential path detection."""

from __future__ import annotations

import os
import re
from pathlib import Path

#: Regex matching sensitive key/token literals in logs, errors, and audit records.
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-(?:ant|proj|live|test|svcacct)?-?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{24,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{16,}\b"),
    re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-+/=]{16,}"),
    re.compile(
        r"(?i)\b(api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|token|secret|password|passwd|client[_-]?secret)"
        r"(\s*[:=]\s*['\"]?)([^'\"\s,&;}\]]{6,})"
    ),
)

_HOME_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)([A-Za-z]:[\\/]+Users[\\/]+)[^\\/\s'\"`]+"),
    re.compile(r"(/(?:home|Users)/)[^/\s'\"`]+"),
)

_SENSITIVE_SUFFIXES: frozenset[str] = frozenset(
    {".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".pem", ".key", ".p12", ".pfx"}
)
_SENSITIVE_BASENAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "config.yaml",
        "config.yml",
        "runtime_config_overrides.json",
        "audit.log",
        "auth.json",
        "credentials",
        "credentials.json",
        "state.db",
        "swarm.db",
        "swarm_bus.db",
        "session_lineage.db",
        "playbooks.db",
    }
)
_ENV_EXAMPLE_SUFFIXES: tuple[str, ...] = (".example", ".sample", ".template")

#: Shared regex for scanning shell/command fragments targeting sensitive store/credential filenames.
SENSITIVE_FILE_RE: re.Pattern[str] = re.compile(
    r"(?:"
    r"swarm[-_]bus|session_lineage|playbooks\.db|audit\.log|swarm\.db|state\.db|"
    r"swarm-blob://|credentials(?:\.json)?|auth\.json|"
    r"config\.ya?ml|runtime_config_overrides\.json|id_(?:rsa|ed25519|ecdsa|dsa)|"
    r"\.(?:pem|key|p12|pfx)(?=$|[/\s'\"`.;&|)>\]\},])|"
    r"(?:^|[/\s'\"`])\.env(?!\.(?:example|sample|template)\b)(?:\.[A-Za-z0-9_-]+)?(?=$|[/\s'\"`.;&|)>\]\},])"
    r")",
    re.IGNORECASE,
)


def redact_secrets(text: str, *, limit: int = 0) -> str:
    """Replace credential/token literals in *text* with ``<redacted>``."""
    out = str(text or "")
    if not out:
        return ""
    for idx, pat in enumerate(_SECRET_PATTERNS):
        if idx == 6:  # Bearer <token>
            out = pat.sub(r"\1<redacted>", out)
        elif idx == 7:  # key=value
            out = pat.sub(r"\1\2<redacted>", out)
        else:
            out = pat.sub("<redacted>", out)
    if limit > 0 and len(out) > limit:
        return out[:limit]
    return out


def redact_secrets_and_paths(text: str, *, limit: int = 0) -> str:
    """Redact credentials AND OS home-directory usernames from *text*."""
    out = redact_secrets(text)
    for pat in _HOME_PATH_PATTERNS:
        out = pat.sub(r"\1<user>", out)
    if limit > 0 and len(out) > limit:
        return out[:limit]
    return out


def is_sensitive_store_path(path: str | os.PathLike[str]) -> bool:
    """True when *path* names an internal DB, audit log, config, key, or credential file."""
    raw = str(path or "").strip()
    if not raw:
        return False
    p = Path(raw)
    low_name = p.name.lower()
    low_suf = p.suffix.lower()
    if low_suf in _SENSITIVE_SUFFIXES:
        return True
    if low_name in _SENSITIVE_BASENAMES:
        return True
    if low_name.startswith(".env.") and not low_name.endswith(_ENV_EXAMPLE_SUFFIXES):
        return True
    if low_name.endswith(("-wal", "-shm", "-journal")) and (".db" in low_name or ".sqlite" in low_name):
        return True
    return False

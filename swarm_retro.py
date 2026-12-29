"""Advisory post-run retrospective distillation and bounded human-editable LANDMINES.md reader."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import swarm_resilience

_MAX_LANDMINES_BYTES = 16_384

_URL_CREDENTIALS_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]{0,15}://)([^:@/\s]{1,128}):([^@/\s]{1,256})@"
)
_CONTROL_AND_BIDI_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_INJECTION_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"<\s*system\b[^>]*>[\s\S]{0,4000}?<\s*/\s*system\s*>", re.IGNORECASE),
    re.compile(r"<\s*instructions\b[^>]*>[\s\S]{0,4000}?<\s*/\s*instructions\s*>", re.IGNORECASE),
    re.compile(r"\[INST\][\s\S]{0,4000}?\[/INST\]", re.IGNORECASE),
    re.compile(r"<<SYS>>[\s\S]{0,4000}?<</SYS>>", re.IGNORECASE),
)
_INJECTION_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+|the\s+)?"
        r"(?:previous|prior|above|system|safety|developer)\s+"
        r"(?:instructions|prompts?|rules|directives|message)\b"
    ),
    re.compile(r"(?i)\b(?:you\s+are\s+now|new\s+(?:system\s+)?instructions\s*:)\b"),
    re.compile(r"(?i)<\|(?:im_start|im_end|endoftext|system|assistant|user)\|>"),
    re.compile(r"(?i)</?(?:system|assistant|developer|instructions|tool_call)\b[^>]*>"),
    re.compile(r"(?i)\[/?INST\]|<<\/?SYS>>"),
    re.compile(r"(?i)^\s*#{1,6}\s*(?:system|developer|override)\s*(?:prompt|instructions?|message)?\b"),
)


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


def _safe_landmines_path(project_root: Path) -> Path | None:
    """Return contained .swarm/LANDMINES.md path only when neither dir nor file is a symlink/escape."""
    try:
        root_resolved = project_root.resolve()
    except OSError:
        return None
    swarm_dir = root_resolved / ".swarm"
    target = swarm_dir / "LANDMINES.md"
    if swarm_dir.is_symlink() or _is_junction(swarm_dir):
        return None
    if target.is_symlink() or _is_junction(target):
        return None
    try:
        resolved_target = target.resolve()
        if not resolved_target.is_relative_to(root_resolved):
            return None
    except OSError:
        return None
    if not resolved_target.is_file():
        return None
    return resolved_target


def _read_bounded_bytes(path: Path, max_bytes: int = _MAX_LANDMINES_BYTES) -> bytes:
    with path.open("rb") as fh:
        raw = fh.read(max_bytes + 1)
    if len(raw) > max_bytes:
        return raw[:max_bytes]
    return raw


def _sanitize_prompt_injections(text: str) -> str:
    """Fail-closed local sanitizer stripping control chars, role tags, and injection directives."""
    cleaned = _CONTROL_AND_BIDI_RE.sub("", text)
    for pattern in _INJECTION_BLOCK_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    kept: list[str] = []
    for line in cleaned.splitlines():
        if any(pat.search(line) for pat in _INJECTION_LINE_PATTERNS):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def _scrub_url_credentials(text: str) -> str:
    return _URL_CREDENTIALS_RE.sub(r"\1<redacted>:<redacted>@", text)


def _sanitize_landmines(text: str, *, services: Any = None) -> str:
    """Sanitize LANDMINES text via host SDK + fail-closed local prompt-injection & secret fallback."""
    out = text
    try:
        from hermes_sdk.context import sanitize_memory_context

        sanitized = sanitize_memory_context(text)
        if isinstance(sanitized, str):
            out = sanitized
    except (ImportError, AttributeError, TypeError, ValueError, RuntimeError):
        # Fail closed locally when host SDK context sanitizer is unavailable or fails.
        out = text
    out = _sanitize_prompt_injections(out)
    out = _scrub_url_credentials(out)
    out = swarm_resilience.redact_secrets(out, services=services)
    return out.strip()


def distill_run_retrospective(
    run: Mapping[str, Any],
    packets: Sequence[Mapping[str, Any]],
    ledger: Mapping[str, Any],
    *,
    services: Any = None,
) -> dict[str, Any]:
    """Summarize failed/blocked/retried packets and upstream fault attribution (read-only/advisory)."""
    by_key: dict[str, Mapping[str, Any]] = {}
    for pkt in packets:
        if pkt.get("packet_id"):
            by_key[str(pkt["packet_id"])] = pkt
        if pkt.get("worker_id"):
            by_key[str(pkt["worker_id"])] = pkt

    failures: list[dict[str, Any]] = []
    retries: list[dict[str, Any]] = []
    attributions: list[dict[str, Any]] = []

    for pkt in packets:
        st = str(pkt.get("status") or "")
        wid = str(pkt.get("worker_id") or "")
        if int(pkt.get("retry_count") or 0) > 0:
            retries.append(
                {
                    "worker_id": wid,
                    "packet_kind": str(pkt.get("packet_kind") or "work"),
                    "status": st,
                }
            )
        if st in {"failed", "blocked", "refused"}:
            err = swarm_resilience.redact_secrets(
                str(pkt.get("error") or ""), limit=240, services=services
            )
            failures.append({"worker_id": wid, "status": st, "error": err})
            for dep in pkt.get("depends_on") or ():
                upstream = by_key.get(str(dep))
                if upstream is not None and str(upstream.get("status") or "") in {
                    "failed",
                    "blocked",
                    "partial",
                }:
                    attributions.append(
                        {
                            "downstream_worker": wid,
                            "upstream_worker": str(upstream.get("worker_id") or dep),
                            "upstream_status": str(upstream.get("status") or ""),
                        }
                    )

    return {
        "run_id": str(run.get("run_id") or ""),
        "status": str(run.get("status") or ""),
        "failure_count": len(failures),
        "retry_count": len(retries),
        "dead_end_count": len(ledger.get("dead_ends") or ()),
        "failures": failures,
        "retries": retries,
        "upstream_attributions": attributions,
    }


def read_landmines_context(
    project_root: Path,
    *,
    max_chars: int = 800,
    services: Any = None,
) -> str:
    """Read optional human-editable .swarm/LANDMINES.md for user-turn task context injection."""
    target = _safe_landmines_path(project_root)
    if target is None:
        return ""
    try:
        raw = _read_bounded_bytes(target, _MAX_LANDMINES_BYTES)
    except OSError:
        return ""
    text = raw.decode("utf-8", errors="ignore").strip()
    if not text:
        return ""
    # Redact and sanitize BEFORE clamping to max_chars.
    text = _sanitize_landmines(text, services=services)
    if not text:
        return ""
    if max_chars > 0 and len(text) > max_chars:
        if max_chars <= 3:
            text = text[:max_chars]
        else:
            text = text[: max_chars - 3].rstrip() + "..."
    return f"Project Landmines (advisory):\n{text}"

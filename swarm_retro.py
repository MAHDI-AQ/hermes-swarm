"""Advisory post-run retrospective distillation and bounded human-editable LANDMINES.md reader."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def distill_run_retrospective(
    run: Mapping[str, Any],
    packets: Sequence[Mapping[str, Any]],
    ledger: Mapping[str, Any],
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
            err = str(pkt.get("error") or "")
            failures.append({"worker_id": wid, "status": st, "error": err[:240]})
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


def _sanitize_landmines(text: str) -> str:
    try:
        from hermes_sdk.context import sanitize_memory_context
    except (ImportError, AttributeError):
        return text
    try:
        sanitized = sanitize_memory_context(text)
    except (TypeError, ValueError, RuntimeError):
        return text
    return sanitized if isinstance(sanitized, str) else text


def read_landmines_context(project_root: Path, *, max_chars: int = 800) -> str:
    """Read optional human-editable .swarm/LANDMINES.md for user-turn task context injection."""
    target = project_root / ".swarm" / "LANDMINES.md"
    if not target.is_file():
        return ""
    try:
        text = target.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""
    if not text:
        return ""
    text = _sanitize_landmines(text).strip()
    if not text:
        return ""
    if len(text) > max_chars:
        text = text[: max_chars - 3].rstrip() + "..."
    return f"Project Landmines (advisory):\n{text}"

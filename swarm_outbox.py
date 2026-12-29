"""Validation and normalization helpers for the zero-daemon Action Outbox staging tray."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from . import swarm_resilience

VALID_OUTBOX_STATUSES: frozenset[str] = frozenset({"pending", "approved", "dismissed"})


def normalize_outbox_actions(
    raw_actions: Sequence[Mapping[str, Any]] | None,
    *,
    run_id: str,
    worker_id: str,
    services: Any = None,
) -> list[dict[str, Any]]:
    """Validate worker-submitted external/mutating actions staged for batch human review."""
    if not raw_actions:
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_actions):
        if not isinstance(item, Mapping):
            raise ValueError(f"outbox_actions[{idx}] must be an object")
        action_type = str(item.get("action_type") or "external_op").strip()[:64]
        summary = swarm_resilience.redact_secrets(
            " ".join(str(item.get("summary") or "").split()), services=services
        )[:240]
        if not summary:
            raise ValueError(f"outbox_actions[{idx}].summary must be non-empty")
        payload = item.get("payload")
        if payload is not None and not isinstance(payload, Mapping):
            raise ValueError(f"outbox_actions[{idx}].payload must be an object")
        raw_id = str(item.get("item_id") or "").strip()
        if raw_id:
            safe_id = "".join(ch if (ch.isalnum() or ch in "._-") else "-" for ch in raw_id)[:32]
            item_id = f"ob-{run_id[:16]}-{worker_id[:16]}-{safe_id}"
        else:
            item_id = f"ob-{uuid.uuid4().hex[:8]}"
        redacted_payload = swarm_resilience.redact_value(dict(payload or {}), services=services)
        out.append(
            {
                "item_id": item_id,
                "run_id": run_id,
                "worker_id": worker_id,
                "action_type": action_type,
                "summary": summary,
                "payload": redacted_payload if isinstance(redacted_payload, dict) else {},
                "status": "pending",
            }
        )
    return out

"""Blind commit-before-read & protected minority dissent policy helpers (Wave 28.10).

The SQLite state machine lives in ``_bus/reviews.py`` (``review_commit``, ``review_read_gate``,
``review_dissent_box``, the ``review_vote`` anti-fold gate and the additive
``blind_round``/``protected_dissent`` review columns). This module is the policy layer the
runner, board and final receipts call:

* open a ``blind_round`` review (commit-before-read Round 1);
* persist a reviewer's Round-1 commitment hash + summary before sibling conclusions are read;
* decide whether a viewer may read peers yet (``read_gate`` / ``can_read_peers``);
* validate a Round-2 flip from ``request_changes`` to ``approve`` (anti-fold);
* build the **Protected Minority Dissent Box** that survives on final receipts.
"""
from __future__ import annotations

import hashlib
import re
import sys
from typing import Any

_DISSENT_BOX_TITLE = "PROTECTED MINORITY DISSENT BOX"


def _bus_mod() -> Any:
    for mod in list(sys.modules.values()):
        name = str(getattr(mod, "__name__", "") or "")
        if name.endswith(".bus") or name == "bus":
            if hasattr(mod, "review_open") and hasattr(mod, "review_dissent_box"):
                return mod
    try:
        from .. import bus as _b  # type: ignore[import-not-found]

        return _b
    except Exception:
        pass
    try:
        import bus as _b  # type: ignore[no-redef]

        return _b
    except Exception:
        return None


def _unavailable(what: str) -> dict[str, Any]:
    return {"ok": False, "error": f"bus.{what} unavailable in this build"}


def commitment_hash(summary: str, *, reviewer_session: str = "", round_num: int = 1) -> str:
    """Deterministic Round-1 commitment hash (delegates to the bus implementation)."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "review_commitment_hash", None) if bus_m is not None else None
    if callable(fn):
        return str(fn(summary, reviewer_session=reviewer_session, round_num=round_num))
    norm = re.sub(r"\s+", " ", str(summary or "").strip())
    payload = f"r{int(round_num or 1)}:{str(reviewer_session or '').strip()}:{norm}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def open_blind_round(
    conn: Any,
    scope_id: str,
    artifact_ref: str,
    *,
    author_session: str = "",
    author_name: str = "",
    rubric: list[str] | None = None,
    reviewers: list[str] | None = None,
    quorum: dict[str, Any] | None = None,
    max_rounds: int = 2,
    blind: bool = True,
) -> dict[str, Any]:
    """Open a review in ``blind_round`` mode (commit-before-read + protected dissent)."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "review_open", None) if bus_m is not None else None
    if not callable(fn):
        return _unavailable("review_open")
    return fn(
        conn,
        scope_id,
        artifact_ref,
        author_session=author_session,
        author_name=author_name,
        rubric=rubric,
        reviewers=reviewers,
        quorum=quorum,
        blind=blind,
        max_rounds=max_rounds,
        blind_round=True,
        protected_dissent=True,
    )


def commit(
    conn: Any,
    scope_id: str,
    review_id: int,
    *,
    reviewer_session: str,
    reviewer_name: str = "",
    summary: str = "",
    commit_hash: str = "",
) -> dict[str, Any]:
    """Persist a Round-1 commitment (hash + summary) before reading sibling conclusions."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "review_commit", None) if bus_m is not None else None
    if not callable(fn):
        return _unavailable("review_commit")
    return fn(
        conn,
        scope_id,
        review_id,
        reviewer_session=reviewer_session,
        reviewer_name=reviewer_name,
        summary=summary,
        commit_hash=commit_hash,
    )


def read_gate(conn: Any, scope_id: str, review_id: int, *, viewer_session: str = "") -> dict[str, Any]:
    """Whether *viewer_session* may read sibling Round-1 conclusions yet."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "review_read_gate", None) if bus_m is not None else None
    if not callable(fn):
        return _unavailable("review_read_gate")
    return fn(conn, scope_id, review_id, viewer_session=viewer_session)


def can_read_peers(conn: Any, scope_id: str, review_id: int, *, viewer_session: str = "") -> bool:
    """True only when the viewer has persisted its own Round-1 commitment (or gate inactive)."""
    gate = read_gate(conn, scope_id, review_id, viewer_session=viewer_session)
    return bool(gate.get("allowed")) if gate.get("ok") else False


def validate_flip(
    *,
    falsifier: str = "",
    tool_output: str = "",
    new_evidence: str = "",
    verified_tool_output: str = "",
) -> dict[str, Any]:
    """Anti-fold rule: a Round-2 flip needs a verified tool output or concrete falsifier."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "review_flip_justification", None) if bus_m is not None else None
    if callable(fn):
        return fn(
            falsifier=falsifier,
            tool_output=tool_output,
            new_evidence=new_evidence,
            verified_tool_output=verified_tool_output,
        )
    falsifier_clean = str(falsifier or "").strip()[:2000]
    evidence_clean = str(tool_output or verified_tool_output or new_evidence or "").strip()[:4000]
    return {
        "ok": bool(falsifier_clean or evidence_clean),
        "falsifier": falsifier_clean,
        "tool_output": evidence_clean,
        "requires": "a new verified tool output or a concrete falsifier refuting the round-1 objection",
    }


def dissent_box(
    conn: Any,
    scope_id: str,
    *,
    review_id: int = 0,
    include_descendants: bool = True,
) -> dict[str, Any]:
    """The Protected Minority Dissent Box for a scope tree's reviews."""
    bus_m = _bus_mod()
    fn = getattr(bus_m, "review_dissent_box", None) if bus_m is not None else None
    if not callable(fn):
        return {"ok": False, "error": "bus.review_dissent_box unavailable in this build", "has_dissent": False, "count": 0, "warnings": [], "text": ""}
    return fn(conn, scope_id, review_id=review_id, include_descendants=include_descendants)


def format_dissent_box(box: Any) -> str:
    """Render the Protected Minority Dissent Box as the receipt block."""
    if isinstance(box, dict) and isinstance(box.get("text"), str) and box.get("text"):
        return str(box["text"])
    warnings = box.get("warnings") if isinstance(box, dict) else box
    if not isinstance(warnings, list):
        warnings = []
    bus_m = _bus_mod()
    fn = getattr(bus_m, "_format_dissent_box_text", None) if bus_m is not None else None
    if callable(fn):
        return str(fn(warnings))
    bar = "─" * 56
    lines = [f"┌─ {_DISSENT_BOX_TITLE} {bar[:25]}"]
    if not warnings:
        lines.append("│ No unrefuted minority dissent.")
    for w in warnings:
        if not isinstance(w, dict):
            continue
        lines.append(
            f"│ Review #{w.get('review_id', '?')} · {w.get('artifact_ref', '')} · "
            f"minority @{w.get('reviewer_name') or w.get('reviewer_session') or 'reviewer'} · status: {w.get('status', 'unrefuted')}"
        )
        lines.append(f"│   Round-1 objection: {w.get('objection') or w.get('rationale') or '(none)'}")
    lines.append(f"└{bar}")
    return "\n".join(lines)


def receipt_block(conn: Any, scope_id: str, *, review_id: int = 0) -> dict[str, Any]:
    """Ready-to-attach ``protected_minority_dissent`` receipt field (text + structured)."""
    box = dissent_box(conn, scope_id, review_id=review_id)
    out = dict(box) if isinstance(box, dict) else {"has_dissent": False, "warnings": []}
    out.setdefault("box_title", _DISSENT_BOX_TITLE)
    if not out.get("text"):
        out["text"] = format_dissent_box(out)
    return out

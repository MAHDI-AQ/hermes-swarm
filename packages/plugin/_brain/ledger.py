"""Wave 28.4 — durable, atomic requirement ledger (``.swarm/brain/ledger.json``).

Anthropic-style structured feature/milestone ledger stored as a JSON list::

    [
      {
        "id": "M-01",
        "domain": "inference-cache",
        "requirement": "Align prefix blocks across parallel workers",
        "acceptance_check": "pytest tests/test_radix_prefix.py -q",
        "passes": false,
        "verified_by": null,
        "evidence_ref": null,
        "updated_ts": 1765670000.0
      }
    ]

Anti-Amnesia Lock
-----------------
* ``requirement`` text is immutable and no existing ``id`` may be deleted: attempts raise
  :class:`LedgerIntegrityError` and leave the on-disk ledger untouched.
* ``passes`` only flips ``false -> true`` with a non-empty ``verified_by`` (verified step or
  scope completion); verified items cannot silently flip back unless ``allow_reopen=True``.
* Every read-modify-write happens under a cross-process file lock and lands with an atomic
  temp-file + ``os.replace`` so readers never see a half-written ledger.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable

try:
    from . import layout
except ImportError:  # pragma: no cover - flat fallback
    import layout  # type: ignore

ITEM_FIELDS: tuple[str, ...] = (
    "id",
    "domain",
    "requirement",
    "acceptance_check",
    "passes",
    "verified_by",
    "evidence_ref",
    "updated_ts",
)


class LedgerError(ValueError):
    """Raised when a ledger operation is invalid."""


class LedgerIntegrityError(LedgerError):
    """Raised when a write would delete or rewrite a protected requirement."""


def ledger_path(target: str | os.PathLike[str]) -> Path:
    """Resolve a project root, ``.swarm`` dir, brain dir, or ``ledger.json`` path."""
    p = Path(target).expanduser()
    name = p.name.lower()
    if name == layout.LEDGER_FILENAME.lower():
        return p
    if (p / layout.SWARM_DIRNAME).is_dir():
        return p / layout.SWARM_DIRNAME / layout.BRAIN_DIRNAME / layout.LEDGER_FILENAME
    if name == layout.SWARM_DIRNAME:
        return p / layout.BRAIN_DIRNAME / layout.LEDGER_FILENAME
    if name == layout.BRAIN_DIRNAME:
        return p / layout.LEDGER_FILENAME
    if (
        (p / layout.NORTH_STAR_FILENAME).is_file()
        or (p / layout.HANDOVER_FILENAME).is_file()
        or (p / layout.LEDGER_FILENAME).is_file()
        or (p / layout.DOMAINS_DIRNAME).is_dir()
    ):
        return p / layout.LEDGER_FILENAME
    return layout.resolve_brain_dir(p) / layout.LEDGER_FILENAME


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_item(
    item: dict[str, Any],
    *,
    existing: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    stamp = layout.utc_ts() if now is None else float(now)
    out: dict[str, Any] = dict(item)
    out["id"] = str(item.get("id") or "").strip()
    out["domain"] = str(item.get("domain") or "").strip()
    out["requirement"] = str(item.get("requirement") or "")
    out["acceptance_check"] = str(item.get("acceptance_check") or "")
    out["passes"] = bool(item.get("passes"))
    out["verified_by"] = _opt_str(item.get("verified_by"))
    out["evidence_ref"] = _opt_str(item.get("evidence_ref"))
    if existing is not None and not _content_changed(existing, out):
        out["updated_ts"] = _as_float(existing.get("updated_ts"), stamp)
    else:
        raw_ts = item.get("updated_ts")
        out["updated_ts"] = _as_float(raw_ts, stamp) if raw_ts is not None else stamp
    return out


def _content_changed(existing: dict[str, Any], candidate: dict[str, Any]) -> bool:
    for key in ITEM_FIELDS:
        if key == "updated_ts":
            continue
        a = existing.get(key)
        b = candidate.get(key)
        if key == "passes":
            if bool(a) != bool(b):
                return True
            continue
        if key in ("verified_by", "evidence_ref"):
            if _opt_str(a) != _opt_str(b):
                return True
            continue
        if str(a or "") != str(b or ""):
            return True
    return False


def read_ledger(target: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Read all ledger items (empty list when the file does not exist yet)."""
    path = ledger_path(target)
    data = layout.read_json(path, None)
    if data is None:
        return []
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        data = data["items"]
    if not isinstance(data, list):
        return []
    out: list[dict[str, Any]] = []
    for raw in data:
        if isinstance(raw, dict) and str(raw.get("id") or "").strip():
            out.append(_normalize_item(raw))
    return out


def _read_unlocked(path: Path) -> list[dict[str, Any]]:
    return read_ledger(path)


def _validate_for_write(
    existing: list[dict[str, Any]],
    incoming: Any,
    *,
    allow_reopen: bool = False,
    now: float | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(incoming, list):
        raise LedgerError("ledger must be a JSON list of items")
    stamp = layout.utc_ts() if now is None else float(now)
    existing_by_id = {str(it.get("id")): it for it in existing}
    incoming_by_id: dict[str, dict[str, Any]] = {}
    normalized: list[dict[str, Any]] = []
    for raw in incoming:
        if not isinstance(raw, dict):
            raise LedgerError("each ledger item must be a JSON object")
        item_id = str(raw.get("id") or "").strip()
        if not item_id:
            raise LedgerError("ledger item is missing 'id'")
        if item_id in incoming_by_id:
            raise LedgerError(f"duplicate ledger id: {item_id}")
        requirement = raw.get("requirement")
        if not isinstance(requirement, str) or not requirement.strip():
            raise LedgerError(f"ledger item {item_id} is missing non-empty 'requirement'")
        prev = existing_by_id.get(item_id)
        if prev is not None and str(prev.get("requirement") or "") != requirement:
            raise LedgerIntegrityError(
                f"refusing to rewrite requirement for {item_id}: requirement text is immutable"
            )
        if prev is None and layout.is_placeholder_text(requirement):
            raise LedgerError(f"refusing placeholder requirement for {item_id}: {requirement!r}")
        prev_v = prev.get("verified_by") if prev is not None else None
        norm = _normalize_item(raw, existing=prev, now=stamp)
        was_pass = bool(prev.get("passes")) if prev is not None else False
        now_pass = bool(norm.get("passes"))
        if prev is not None and was_pass and not now_pass and not allow_reopen:
            raise LedgerIntegrityError(
                f"refusing to reset verified item {item_id} (passes true -> false)"
            )
        if now_pass and not was_pass:
            v_by = norm.get("verified_by")
            if not v_by:
                raise LedgerIntegrityError(
                    f"refusing to mark {item_id} passes=true without a non-empty 'verified_by'"
                )
            if layout.is_placeholder_text(v_by):
                raise LedgerIntegrityError(
                    f"refusing to mark {item_id} passes=true with placeholder verified_by: {v_by!r}"
                )
        elif now_pass and norm.get("verified_by") != _opt_str(prev_v) and layout.is_placeholder_text(norm.get("verified_by")):
            raise LedgerIntegrityError(
                f"refusing placeholder verified_by for {item_id}: {norm.get('verified_by')!r}"
            )
        incoming_by_id[item_id] = norm
        normalized.append(norm)
    missing = sorted(item_id for item_id in existing_by_id if item_id not in incoming_by_id)
    if missing:
        raise LedgerIntegrityError(
            "refusing to delete ledger requirements: " + ", ".join(missing)
        )
    return normalized


def write_ledger(
    target: str | os.PathLike[str],
    items: Any,
    *,
    allow_reopen: bool = False,
) -> list[dict[str, Any]]:
    """Validate and atomically replace the ledger under the file lock."""
    path = ledger_path(target)
    with layout.file_lock(path):
        existing = _read_unlocked(path)
        now = layout.utc_ts()
        normalized = _validate_for_write(existing, items, allow_reopen=allow_reopen, now=now)
        if not layout.atomic_write_json(path, normalized):
            raise LedgerError(f"failed to write ledger: {path}")
        return normalized


def upsert_ledger_items(target: str | os.PathLike[str], items: Any) -> list[dict[str, Any]]:
    """Add new items and update mutable fields; never deletes/rewrites requirements."""
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, (list, tuple)):
        raise LedgerError("upsert_ledger_items expects a list of item dicts")
    path = ledger_path(target)
    with layout.file_lock(path):
        existing = _read_unlocked(path)
        now = layout.utc_ts()
        by_id = {str(it["id"]): dict(it) for it in existing}
        for raw in items:
            if not isinstance(raw, dict):
                raise LedgerError("each ledger item must be a JSON object")
            item_id = str(raw.get("id") or "").strip()
            if not item_id:
                raise LedgerError("ledger item is missing 'id'")
            prev = by_id.get(item_id)
            if prev is None:
                requirement = raw.get("requirement")
                if not isinstance(requirement, str) or not requirement.strip():
                    raise LedgerError(f"new ledger item {item_id} requires a non-empty 'requirement'")
                if layout.is_placeholder_text(requirement):
                    raise LedgerError(f"refusing placeholder requirement for {item_id}: {requirement!r}")
                merged = dict(raw)
                merged["id"] = item_id
                merged.setdefault("domain", "")
                merged.setdefault("acceptance_check", "")
                merged["passes"] = bool(raw.get("passes"))
                merged["verified_by"] = _opt_str(raw.get("verified_by"))
                merged["evidence_ref"] = _opt_str(raw.get("evidence_ref"))
                if merged["passes"] and not merged["verified_by"]:
                    raise LedgerIntegrityError(
                        f"refusing to add {item_id} with passes=true without a non-empty 'verified_by'"
                    )
                if merged["passes"] and layout.is_placeholder_text(merged["verified_by"]):
                    raise LedgerIntegrityError(
                        f"refusing to add {item_id} with placeholder verified_by: {merged['verified_by']!r}"
                    )
                by_id[item_id] = _normalize_item(merged, existing=None, now=now)
                continue
            requirement = raw.get("requirement")
            if requirement is not None and str(requirement) != str(prev.get("requirement") or ""):
                raise LedgerIntegrityError(
                    f"refusing to rewrite requirement for {item_id}: requirement text is immutable"
                )
            merged = dict(prev)
            for key, value in raw.items():
                if key in ("id", "requirement", "updated_ts"):
                    continue
                if key == "passes":
                    was_pass = bool(prev.get("passes"))
                    now_pass = bool(value)
                    if was_pass and not now_pass:
                        raise LedgerIntegrityError(
                            f"refusing to reset verified item {item_id} (passes true -> false)"
                        )
                    if now_pass and not was_pass and not (raw.get("verified_by") or prev.get("verified_by")):
                        raise LedgerIntegrityError(
                            f"refusing to mark {item_id} passes=true without a non-empty 'verified_by'"
                        )
                    merged["passes"] = now_pass
                elif key in ("verified_by", "evidence_ref"):
                    merged[key] = _opt_str(value)
                else:
                    merged[key] = value
            if merged.get("passes") and not _opt_str(merged.get("verified_by")):
                raise LedgerIntegrityError(
                    f"refusing to mark {item_id} passes=true without a non-empty 'verified_by'"
                )
            by_id[item_id] = _normalize_item(merged, existing=prev, now=now)
        ordered = [by_id[item_id] for item_id in by_id]
        normalized = _validate_for_write(existing, ordered, allow_reopen=False, now=now)
        if not layout.atomic_write_json(path, normalized):
            raise LedgerError(f"failed to write ledger: {path}")
        return normalized


def flip_ledger_items(
    target: str | os.PathLike[str],
    item_ids: Any,
    *,
    verified_by: str = "",
    evidence_ref: str | None = None,
    passes: bool = True,
    strict: bool = True,
) -> list[dict[str, Any]]:
    """Flip items to ``passes=true`` (requires ``verified_by``) and persist atomically."""
    if isinstance(item_ids, str):
        ids = [item_ids]
    else:
        ids = [str(i) for i in (item_ids or [])]
    ids = [i.strip() for i in ids if str(i or "").strip()]
    verifier = str(verified_by or "").strip()
    if passes and (not verifier or layout.is_placeholder_text(verifier)):
        raise LedgerError("flipping passes=true requires a non-empty, non-placeholder verified_by")
    path = ledger_path(target)
    with layout.file_lock(path):
        existing = _read_unlocked(path)
        now = layout.utc_ts()
        by_id = {str(it["id"]): dict(it) for it in existing}
        missing: list[str] = []
        flipped: list[dict[str, Any]] = []
        for item_id in ids:
            item = by_id.get(item_id)
            if item is None:
                missing.append(item_id)
                continue
            prev = dict(item)
            item["passes"] = bool(passes)
            if verifier:
                item["verified_by"] = verifier
            if evidence_ref is not None:
                item["evidence_ref"] = _opt_str(evidence_ref)
            if item.get("passes") and not _opt_str(item.get("verified_by")):
                raise LedgerIntegrityError(
                    f"refusing to mark {item_id} passes=true without a non-empty 'verified_by'"
                )
            norm = _normalize_item(item, existing=prev, now=now)
            by_id[item_id] = norm
            flipped.append(norm)
        if missing and strict:
            raise LedgerError("unknown ledger item(s): " + ", ".join(sorted(missing)))
        ordered = [by_id[item_id] for item_id in by_id]
        normalized = _validate_for_write(existing, ordered, allow_reopen=not bool(passes), now=now)
        if not layout.atomic_write_json(path, normalized):
            raise LedgerError(f"failed to write ledger: {path}")
        return flipped


def flip_ledger_item(
    target: str | os.PathLike[str],
    item_id: str,
    *,
    verified_by: str = "",
    evidence_ref: str | None = None,
    passes: bool = True,
) -> dict[str, Any]:
    """Flip a single ledger item; raises :class:`LedgerError` when the id is unknown."""
    flipped = flip_ledger_items(
        target,
        [item_id],
        verified_by=verified_by,
        evidence_ref=evidence_ref,
        passes=passes,
        strict=True,
    )
    return flipped[0]


def ledger_summary(target: str | os.PathLike[str], *, domain: str | None = None) -> dict[str, Any]:
    """Compact pass/pending counts, optionally scoped to one domain."""
    items = read_ledger(target)
    if domain is not None:
        wanted = layout.domain_slug(domain)
        items = [it for it in items if layout.domain_slug(it.get("domain") or "") == wanted]
    passed = [it for it in items if it.get("passes")]
    return {
        "total": len(items),
        "passes": len(passed),
        "pending": len(items) - len(passed),
        "passed_ids": [it["id"] for it in passed],
        "pending_ids": [it["id"] for it in items if not it.get("passes")],
    }


def pending_items(target: str | os.PathLike[str], *, domain: str | None = None) -> list[dict[str, Any]]:
    """Unverified ledger items for shift-start orientation."""
    items = read_ledger(target)
    if domain is not None:
        wanted = layout.domain_slug(domain)
        items = [it for it in items if layout.domain_slug(it.get("domain") or "") == wanted]
    return [it for it in items if not it.get("passes")]


# Keep a tiny helper exported for callers that only need the resolved file path.
def ledger_file(brain_dir_or_project: str | os.PathLike[str]) -> Path:
    return ledger_path(brain_dir_or_project)


def upsert(target: str | os.PathLike[str], items: Any) -> list[dict[str, Any]]:
    """Ergonomic alias for :func:`upsert_ledger_items`."""
    return upsert_ledger_items(target, items)


def flip(
    target: str | os.PathLike[str],
    item_ids: Any,
    *,
    verified_by: str = "",
    evidence_ref: str | None = None,
    passes: bool = True,
    strict: bool = True,
) -> list[dict[str, Any]]:
    """Ergonomic alias for :func:`flip_ledger_items`."""
    return flip_ledger_items(
        target,
        item_ids,
        verified_by=verified_by,
        evidence_ref=evidence_ref,
        passes=passes,
        strict=strict,
    )


def _step_ledger_id(scope_id: str, step_id: Any) -> str:
    sid = layout.scope_segment(scope_id) if not layout.is_invalid_scope_id(scope_id) else "scope"
    st = layout.step_slug(step_id)
    return f"{sid}:{st}"


def _extract_step_requirement(step: dict[str, Any]) -> tuple[str, str, str]:
    """Return ``(requirement, acceptance_check, domain)`` from a step dict (empty if placeholder)."""
    pkt = step.get("work_packet") if isinstance(step.get("work_packet"), dict) else {}
    raw_pkt = step.get("work_packet_json")
    if not pkt and isinstance(raw_pkt, str) and raw_pkt.strip().startswith("{"):
        try:
            import json

            parsed = json.loads(raw_pkt)
            if isinstance(parsed, dict):
                pkt = parsed
        except ValueError:
            pkt = {}
    req = ""
    for candidate in (
        step.get("requirement"),
        pkt.get("requirement"),
        step.get("objective"),
        pkt.get("objective"),
        step.get("title"),
        step.get("name"),
        pkt.get("lane_key"),
    ):
        text = str(candidate or "").strip()
        if text and not layout.is_placeholder_text(text):
            req = text
            break
    acc = ""
    for candidate in (
        step.get("acceptance_check"),
        pkt.get("acceptance_check"),
        pkt.get("verify_cmd"),
        step.get("verify_cmd"),
    ):
        text = str(candidate or "").strip()
        if text and not layout.is_placeholder_text(text):
            acc = text
            break
    dom = ""
    for candidate in (
        step.get("domain"),
        pkt.get("domain"),
        step.get("workstream"),
        pkt.get("workstream"),
    ):
        text = str(candidate or "").strip()
        if text and not layout.is_placeholder_text(text):
            dom = layout.domain_slug(text)
            break
    return req, acc, dom


def record_scope_plan(
    target: str | os.PathLike[str],
    *,
    scope_id: Any,
    steps: Iterable[dict[str, Any]] | None = None,
    goal: str = "",
    domain: str = "",
    requirements: Iterable[dict[str, Any] | str] | None = None,
) -> dict[str, Any]:
    """Upsert real, non-placeholder ledger requirements from scope/step facts (zero stubs)."""
    sid = str(scope_id or "").strip()
    if layout.is_invalid_scope_id(sid):
        return {"ok": False, "error": f"invalid scope_id: {sid!r}", "upserted": [], "skipped": 0}
    dom_default = layout.domain_slug(domain) if domain and not layout.is_placeholder_text(domain) else ""
    existing_by_id = {str(it.get("id")): it for it in read_ledger(target)}
    to_upsert: list[dict[str, Any]] = []
    skipped = 0
    for idx, raw in enumerate(requirements or [], start=1):
        if isinstance(raw, dict):
            item_id = str(raw.get("id") or "").strip() or f"{_step_ledger_id(sid, f'req-{idx}')}"
            req = str(raw.get("requirement") or raw.get("objective") or "").strip()
            if not req or layout.is_placeholder_text(req):
                skipped += 1
                continue
            if item_id in existing_by_id:
                req = str(existing_by_id[item_id].get("requirement") or req)
            raw_dom = str(raw.get("domain") or dom_default).strip()
            dom = layout.domain_slug(raw_dom) if raw_dom and not layout.is_placeholder_text(raw_dom) else ""
            raw_acc = str(raw.get("acceptance_check") or "").strip()
            acc = "" if layout.is_placeholder_text(raw_acc) else raw_acc
            to_upsert.append(
                {
                    "id": item_id,
                    "domain": dom,
                    "requirement": req,
                    "acceptance_check": acc,
                    "passes": False,
                }
            )
        else:
            req = str(raw or "").strip()
            if not req or layout.is_placeholder_text(req):
                skipped += 1
                continue
            item_id = f"{_step_ledger_id(sid, f'req-{idx}')}"
            if item_id in existing_by_id:
                req = str(existing_by_id[item_id].get("requirement") or req)
            to_upsert.append(
                {
                    "id": item_id,
                    "domain": dom_default,
                    "requirement": req,
                    "acceptance_check": "",
                    "passes": False,
                }
            )
    for step in steps or []:
        if not isinstance(step, dict):
            skipped += 1
            continue
        step_id = step.get("step_id")
        if step_id is None or not str(step_id).strip():
            skipped += 1
            continue
        req, acc, dom = _extract_step_requirement(step)
        if not req:
            skipped += 1
            continue
        item_id = str(step.get("ledger_id") or "").strip() or _step_ledger_id(sid, step_id)
        if item_id in existing_by_id:
            req = str(existing_by_id[item_id].get("requirement") or req)
        to_upsert.append(
            {
                "id": item_id,
                "domain": dom or dom_default,
                "requirement": req,
                "acceptance_check": acc,
                "passes": False,
            }
        )
    if not to_upsert and goal and not layout.is_placeholder_text(goal):
        item_id = _step_ledger_id(sid, "goal")
        req_txt = str(existing_by_id[item_id].get("requirement") or goal.strip()) if item_id in existing_by_id else goal.strip()
        to_upsert.append(
            {
                "id": item_id,
                "domain": dom_default,
                "requirement": req_txt,
                "acceptance_check": "",
                "passes": False,
            }
        )
    if not to_upsert:
        return {"ok": True, "skipped_empty": True, "scope_id": sid, "upserted": [], "skipped": skipped}
    written = upsert_ledger_items(target, to_upsert)
    return {
        "ok": True,
        "scope_id": sid,
        "upserted": [it["id"] for it in to_upsert],
        "skipped": skipped,
        "total": len(written),
    }


def record_step_verified(
    target: str | os.PathLike[str],
    *,
    scope_id: Any,
    step_id: Any = None,
    step: dict[str, Any] | None = None,
    item_ids: Iterable[str] | None = None,
    verified_by: str = "",
    evidence_ref: str | None = None,
    domain: str = "",
) -> dict[str, Any]:
    """Record a verified step transition (``upsert`` if needed, then ``flip`` with verifier)."""
    sid = str(scope_id or "").strip()
    if layout.is_invalid_scope_id(sid):
        return {"ok": False, "error": f"invalid scope_id: {sid!r}", "flipped": []}
    verifier = str(verified_by or "").strip()
    if not verifier or layout.is_placeholder_text(verifier):
        return {"ok": False, "error": "verified_by must be non-empty and non-placeholder", "flipped": []}
    ev_clean = _opt_str(evidence_ref)
    if ev_clean and layout.is_placeholder_text(ev_clean):
        ev_clean = None
    existing_by_id = {str(it.get("id")): it for it in read_ledger(target)}
    target_ids: list[str] = []
    for raw_id in item_ids or []:
        cid = str(raw_id or "").strip()
        if cid and cid not in target_ids:
            target_ids.append(cid)
    if not target_ids and isinstance(step, dict):
        lid = str(step.get("ledger_id") or "").strip()
        if lid:
            target_ids.append(lid)
    if not target_ids and step_id is not None and str(step_id).strip():
        target_ids.append(_step_ledger_id(sid, step_id))
    if not target_ids:
        return {"ok": False, "error": "no ledger item_id or step_id provided", "flipped": []}

    upserted: list[str] = []
    if isinstance(step, dict):
        missing_ids = [cid for cid in target_ids if cid not in existing_by_id]
        if missing_ids:
            req, acc, step_dom = _extract_step_requirement(step)
            dom = step_dom or (
                layout.domain_slug(domain) if domain and not layout.is_placeholder_text(domain) else ""
            )
            if req:
                to_add = [
                    {
                        "id": cid,
                        "domain": dom,
                        "requirement": req,
                        "acceptance_check": acc,
                        "passes": False,
                    }
                    for cid in missing_ids
                ]
                upsert_ledger_items(target, to_add)
                upserted = [it["id"] for it in to_add]
    flipped = flip_ledger_items(
        target,
        target_ids,
        verified_by=verifier,
        evidence_ref=ev_clean,
        passes=True,
        strict=False,
    )
    return {
        "ok": True,
        "scope_id": sid,
        "upserted": upserted,
        "flipped": [it["id"] for it in flipped],
        "verified_by": verifier,
        "evidence_ref": ev_clean,
    }

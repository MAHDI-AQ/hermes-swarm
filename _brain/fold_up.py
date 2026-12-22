"""Wave 28.4 — Fold-Up & Garbage-Collect protocol and scope-close handover.

* :func:`fold_up_lease` distills a terminating Worker/Judge lease into a compact summary,
  appends it atomically to ``workstreams/<ws_slug>/RESEARCH.md`` and ``EVIDENCE.md``,
  carries ``Ruled-Out Dead Ends`` forward for the retry, and deletes the lease directory
  immediately (zero dead agent folders).
* :func:`close_scope_fold` flips verified ``ledger.json`` items, folds verified
  workstream knowledge into ``domains/<slug>/BRIEF.md`` and ``HANDOVER.md``, and removes
  the closed ``missions/<scope_id>/`` tree (leaving zero lease folders behind).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Iterable

try:
    import contextlib
except ImportError:  # pragma: no cover
    contextlib = None  # type: ignore

try:
    from . import layout, lease_desk, ledger
except ImportError:  # pragma: no cover - flat fallback
    import layout  # type: ignore
    import lease_desk  # type: ignore
    import ledger  # type: ignore

_MD_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_BOLD_LABEL_RE = re.compile(r"^\s*\*\*(.+?)\*\*:?\s*$")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")
_HANDOVER_ENTRY_RE = re.compile(r"^##\s+Handover\b", re.IGNORECASE)
_HANDOVER_DATE_RE = re.compile(r"Handover[^\d]{0,8}(\d{4}-\d{2}-\d{2})", re.IGNORECASE)

_FINDINGS_HEADINGS: tuple[str, ...] = (
    "verified findings",
    "findings & edits",
    "findings",
    "observations",
    "discoveries",
)
_DEAD_END_HEADINGS: tuple[str, ...] = (
    "ruled-out dead ends",
    "ruled out dead ends",
    "dead ends",
)
_EVIDENCE_HEADINGS: tuple[str, ...] = ("evidence", "proof", "artifact links")
_EMPTY_MARKERS = ("(none recorded", "(none yet", "(no findings", "(no evidence")


# ── small text helpers ──────────────────────────────────────────────────────
def _as_lines(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        out: list[str] = []
        for raw in value.splitlines():
            text = raw.strip()
            if text.startswith(("- ", "* ", "+ ")):
                text = text[2:].strip()
            if text:
                out.append(text)
        return out
    if isinstance(value, (list, tuple, set)):
        out = []
        for item in value:
            for line in _as_lines(item):
                if line not in out:
                    out.append(line)
        return out
    text = str(value).strip()
    return [text] if text else []


def _dedupe(lines: Iterable[str]) -> list[str]:
    out: list[str] = []
    for raw in lines:
        text = str(raw or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _bullets(lines: Iterable[str], *, empty: str = "- (none recorded)") -> str:
    items = [str(line).strip() for line in lines if str(line or "").strip()]
    if not items:
        return empty
    return "\n".join(f"- {line}" for line in items)


def _heading_title(line: str) -> str | None:
    m = _MD_HEADING_RE.match(line)
    if m:
        return m.group(2).strip().strip(":").strip().lower()
    m = _BOLD_LABEL_RE.match(line)
    if m:
        return m.group(1).strip().strip(":").strip().lower()
    return None


def _section_bullets(text: Any, names: Iterable[str]) -> list[str]:
    titles = tuple(str(n).lower() for n in names)
    out: list[str] = []
    collecting = False
    for raw in str(text or "").splitlines():
        title = _heading_title(raw)
        if title is not None:
            collecting = any(name in title for name in titles)
            continue
        if not collecting:
            continue
        m = _BULLET_RE.match(raw)
        if not m:
            continue
        val = m.group(1).strip()
        low = val.lower()
        if not val or any(low.startswith(marker) for marker in _EMPTY_MARKERS) or layout.is_placeholder_text(val):
            continue
        out.append(val)
    return _dedupe(out)


# ── lease distillation & fold-up ────────────────────────────────────────────
def distill_lease(
    lease_dir: Any,
    *,
    dead_ends: Any = None,
    findings: Any = None,
    evidence: Any = None,
    checklist: Any = None,
    notes_text: str | None = None,
) -> dict[str, Any]:
    """Compact distillation (findings, evidence, Ruled-Out Dead Ends) of one lease."""
    ld = Path(lease_dir)
    if not ld.is_dir():
        # Wave 30.1C RAM-first brain: a ram_ephemeral lease has no on-disk folder; distill
        # from the in-memory brain state instead (zero IO).
        scope_guess = ld.parent.parent.name if ld.parent.name == layout.LEASES_DIRNAME else ""
        lid_guess = ld.name
        ram_view: dict[str, Any] = {}
        if scope_guess:
            with contextlib.suppress(Exception):
                ram_view = layout.ram_brain_view(scope_guess, lane_key=lid_guess)
        if ram_view:
            items = lease_desk.normalize_checklist(checklist) if checklist is not None else layout._norm_checklist_items(ram_view.get("checklist") or [])
            notes = str(notes_text) if notes_text is not None else "\n".join(f"- {n}" for n in (ram_view.get("notes") or []))
            done = [it for it in items if it.get("done")]
            open_items = [it for it in items if not it.get("done")]
            finding_lines = _as_lines(findings)
            for it in done:
                text = str(it.get("item") or "").strip()
                proof = str(it.get("proof") or "").strip()
                if text:
                    finding_lines.append(f"{text}" + (f" — proof: {proof}" if proof else ""))
            finding_lines += _as_lines(ram_view.get("findings"))
            evidence_lines = _as_lines(evidence) + _as_lines(ram_view.get("evidence"))
            for it in done:
                proof = str(it.get("proof") or "").strip()
                if proof:
                    text = str(it.get("item") or "").strip()
                    evidence_lines.append(f"{text}: {proof}" if text else proof)
            dead_lines = _as_lines(dead_ends) + _as_lines(ram_view.get("dead_ends")) + _as_lines(ram_view.get("scope_dead_ends"))
            return {
                "lease_dir": str(ld),
                "checklist": items,
                "done": done,
                "open": open_items,
                "findings": _dedupe(finding_lines),
                "evidence": _dedupe(evidence_lines),
                "dead_ends": _dedupe(dead_lines),
                "notes": notes,
                "ram_ephemeral": True,
            }
    items = (
        lease_desk.normalize_checklist(checklist)
        if checklist is not None
        else lease_desk.read_checklist(ld)
    )
    notes = str(notes_text) if notes_text is not None else layout.read_text(ld / layout.NOTES_FILENAME, "")
    done = [it for it in items if it.get("done")]
    open_items = [it for it in items if not it.get("done")]

    finding_lines = _as_lines(findings)
    for it in done:
        text = str(it.get("item") or "").strip()
        proof = str(it.get("proof") or "").strip()
        if not text:
            continue
        finding_lines.append(f"{text}" + (f" — proof: {proof}" if proof else ""))
    finding_lines += _section_bullets(notes, _FINDINGS_HEADINGS)

    evidence_lines = _as_lines(evidence)
    for it in done:
        proof = str(it.get("proof") or "").strip()
        if proof:
            text = str(it.get("item") or "").strip()
            evidence_lines.append(f"{text}: {proof}" if text else proof)
    evidence_lines += _section_bullets(notes, _EVIDENCE_HEADINGS)

    dead_lines = _as_lines(dead_ends) + _section_bullets(notes, _DEAD_END_HEADINGS)
    return {
        "lease_dir": str(ld),
        "checklist": items,
        "done": done,
        "open": open_items,
        "findings": _dedupe(finding_lines),
        "evidence": _dedupe(evidence_lines),
        "dead_ends": _dedupe(dead_lines),
        "notes": notes,
    }


def _research_block(
    step_id: Any,
    role: Any,
    attempt: int,
    outcome: str,
    iso: str,
    lease_id: str,
    ws_slug: str,
    distilled: dict[str, Any],
) -> str:
    findings = [x for x in (distilled.get("findings") or []) if not layout.is_placeholder_text(x)]
    dead_ends = [x for x in (distilled.get("dead_ends") or []) if not layout.is_placeholder_text(x)]
    evidence = [x for x in (distilled.get("evidence") or []) if not layout.is_placeholder_text(x)]
    if not (findings or dead_ends or evidence):
        return ""
    sections = [
        f"\n### Fold-Up — step {step_id} · {role} · attempt {attempt} · {outcome} · {iso}",
        f"**Lease:** `{lease_id}` · **Workstream:** `{ws_slug}`",
    ]
    if findings:
        sections.append("#### Verified Findings & Edits\n" + _bullets(findings))
    if dead_ends:
        sections.append("#### Ruled-Out Dead Ends\n" + _bullets(dead_ends))
    if evidence:
        sections.append("#### Evidence Refs\n" + _bullets(evidence))
    return "\n\n".join(sections) + "\n"


def _evidence_block(step_id: Any, role: Any, attempt: int, iso: str, distilled: dict[str, Any]) -> str:
    evidence = [x for x in (distilled.get("evidence") or []) if not layout.is_placeholder_text(x)]
    if not evidence:
        return ""
    return (
        f"\n### Evidence — step {step_id} · {role} · attempt {attempt} · {iso}\n"
        "\n"
        f"{_bullets(evidence)}\n"
    )


def fold_up_lease(
    bus_root: Any,
    scope_id: Any,
    step_id: Any,
    role: Any,
    ws_slug: str = "",
    *,
    lease_path: str | os.PathLike[str] | None = None,
    outcome: str = "done",
    dead_ends: Any = None,
    findings: Any = None,
    evidence: Any = None,
    attempt: int | None = None,
    remove: bool = True,
) -> dict[str, Any]:
    """Distill a terminating lease, append to the workstream desks, delete the lease."""
    if layout.is_helper_role(role):
        return {
            "ok": True,
            "stateless": True,
            "helper": True,
            "role": str(role),
            "lease_dir": None,
            "deleted": False,
        }
    try:
        lid = layout.lease_id(step_id, role)
        ldir = Path(lease_path) if lease_path is not None else layout.lease_dir(bus_root, scope_id, step_id, role)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "step_id": str(step_id), "role": str(role)}
    if ldir is None:
        return {"ok": True, "stateless": True, "helper": True, "role": str(role), "deleted": False}
    with contextlib.suppress(Exception):
        if layout.resolve_scope_storage_mode(scope_id, bus_root) == "ram_ephemeral":
            distilled = distill_lease(ldir, dead_ends=dead_ends, findings=findings, evidence=evidence)
            ram_res = layout.ram_brain_record_fold(
                scope_id,
                step_id,
                role,
                outcome=str(outcome),
                dead_ends=distilled.get("dead_ends"),
                findings=distilled.get("findings"),
                evidence=distilled.get("evidence"),
                attempt=attempt,
            )
            ram_res.update(
                {
                    "step_id": str(step_id),
                    "role": str(role),
                    "ws_slug": layout.ws_slug_of(ws_slug or "general"),
                }
            )
            return ram_res
    if not ldir.is_dir():
        return {
            "ok": False,
            "error": "lease directory not found",
            "step_id": str(step_id),
            "role": str(role),
            "lease_id": lid,
            "lease_dir": str(ldir),
            "deleted": False,
        }
    carry = lease_desk.load_carry(bus_root, scope_id, step_id, role)
    ws = layout.ws_slug_of(ws_slug or carry.get("ws_slug") or "general")
    cur_attempt = int(attempt) if attempt is not None else int(carry.get("last_attempt") or 1)
    distilled = distill_lease(ldir, dead_ends=dead_ends, findings=findings, evidence=evidence)
    ws_info = lease_desk.ensure_workstream(bus_root, scope_id, ws)
    if not ws_info.get("ok"):
        return {"ok": False, "error": ws_info.get("error") or "cannot provision workstream", "ws_slug": ws}
    ts = layout.utc_ts()
    iso = layout.now_iso(ts)
    research_path = Path(ws_info["research"])
    evidence_path = Path(ws_info["evidence"])
    r_block = _research_block(step_id, role, cur_attempt, str(outcome), iso, lid, ws, distilled)
    if r_block:
        layout.atomic_append_text(research_path, r_block)
    e_block = _evidence_block(step_id, role, cur_attempt, iso, distilled)
    if e_block:
        layout.atomic_append_text(evidence_path, e_block)

    def _mut(cur: dict[str, Any]) -> dict[str, Any]:
        cur.setdefault("lease_id", lid)
        cur["step_id"] = str(step_id)
        cur["role"] = str(role)
        cur["ws_slug"] = ws
        cur["last_attempt"] = max(int(cur.get("last_attempt") or 0), cur_attempt)
        cur["dead_ends"] = _dedupe(list(cur.get("dead_ends") or []) + list(distilled.get("dead_ends") or []))
        folded = list(cur.get("folded") or [])
        folded.append(
            {
                "attempt": cur_attempt,
                "outcome": str(outcome),
                "folded_ts": ts,
                "lease_id": lid,
                "ws_slug": ws,
            }
        )
        cur["folded"] = folded
        cur["updated_ts"] = ts
        return cur

    updated = lease_desk.update_carry(bus_root, scope_id, step_id, role, _mut)
    delete_error = None
    deleted = False
    if remove:
        layout.remove_tree(ldir)
        deleted = not ldir.exists()
        if not deleted:
            delete_error = "lease directory could not be removed"
    result: dict[str, Any] = {
        "ok": delete_error is None,
        "step_id": str(step_id),
        "role": str(role),
        "lease_id": lid,
        "lease_dir": str(ldir),
        "attempt": cur_attempt,
        "outcome": str(outcome),
        "ws_slug": ws,
        "workstream_dir": ws_info["workstream_dir"],
        "research_path": str(research_path),
        "evidence_path": str(evidence_path),
        "findings": distilled["findings"],
        "evidence_lines": distilled["evidence"],
        "dead_ends": distilled["dead_ends"],
        "carried_dead_ends": updated.get("dead_ends") or [],
        "deleted": deleted,
        "deleted_lease_dir": deleted,
    }
    if delete_error is not None:
        result["error"] = delete_error
    return result


# ── HANDOVER.md rolling window ──────────────────────────────────────────────
def _split_handover(text: str) -> tuple[str, list[str]]:
    header_lines: list[str] = []
    entries: list[list[str]] = []
    current: list[str] | None = None
    for line in str(text or "").splitlines():
        if _HANDOVER_ENTRY_RE.match(line.strip()):
            if current is not None:
                entries.append(current)
            current = [line]
        elif current is None:
            header_lines.append(line)
        else:
            current.append(line)
    if current is not None:
        entries.append(current)
    header = "\n".join(header_lines).strip()
    return header, ["\n".join(e).strip() for e in entries]


def _entry_month(entry: str) -> str | None:
    m = _HANDOVER_DATE_RE.search(str(entry or ""))
    if m:
        return m.group(1)[:7]
    return None


def read_handover(target: Any) -> dict[str, Any]:
    bd = layout.resolve_brain_dir(target)
    path = bd / layout.HANDOVER_FILENAME
    header, entries = _split_handover(layout.read_text(path, ""))
    return {"path": str(path), "header": header, "entries": entries, "count": len(entries)}


def _has_substantive_handover_body(text: str) -> bool:
    """True when a handover markdown entry carries at least one non-placeholder content line."""
    for raw in str(text or "").splitlines():
        s = raw.strip()
        if not s or s.startswith(("<!--", "#")):
            continue
        val = s.lstrip("-*+• ").strip()
        if not val:
            continue
        if not layout.is_boilerplate_handover_text(val) and not any(
            val.lower().startswith(m) for m in _EMPTY_MARKERS
        ):
            return True
    return False


def append_handover(
    target: Any,
    entry: Any,
    *,
    max_entries: int = layout.DEFAULT_HANDOVER_MAX_ENTRIES,
    ts: float | None = None,
) -> dict[str, Any]:
    """Append a handover entry, rolling older entries into ``archive/handover-YYYY-MM.md``."""
    bd = layout.resolve_brain_dir(target)
    path = bd / layout.HANDOVER_FILENAME
    text = str(entry or "").strip()
    if not text or not _has_substantive_handover_body(text):
        return {
            "ok": False,
            "skipped": True,
            "error": "handover entry is empty or placeholder",
            "path": str(path),
        }
    iso = layout.now_iso(ts)
    first_line = text.splitlines()[0].strip() if text.splitlines() else ""
    if not _HANDOVER_ENTRY_RE.match(first_line):
        text = f"## Handover — {iso}\n\n{text}"
    try:
        max_n = max(int(max_entries or 0), 0)
    except (TypeError, ValueError):
        max_n = layout.DEFAULT_HANDOVER_MAX_ENTRIES
    archived: list[str] = []
    archived_count = 0
    with layout.file_lock(path):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"cannot create brain dir: {exc}", "path": str(path)}
        existing = layout.read_text(path, "")
        header, entries = _split_handover(existing)
        if not header:
            header = layout.build_handover_header().strip()
        entries.append(text)
        overflow: list[str] = []
        if max_n > 0 and len(entries) > max_n:
            overflow = entries[:-max_n]
            entries = entries[-max_n:]
        archived_count = len(overflow)
        for old in overflow:
            month = _entry_month(old) or layout.month_key(ts)
            arch_path = bd / layout.ARCHIVE_DIRNAME / f"handover-{month}.md"
            try:
                arch_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                continue
            with layout.file_lock(arch_path):
                prev = layout.read_text(arch_path, "")
                if prev and not prev.endswith("\n"):
                    prev += "\n"
                prefix = "" if not prev else ("\n" if prev.rstrip() else "")
                layout.atomic_write_text(arch_path, prev + prefix + old.strip() + "\n")
            if str(arch_path) not in archived:
                archived.append(str(arch_path))
        body = header.rstrip() + "\n\n" + "\n\n".join(e.strip() for e in entries) + "\n"
        ok = layout.atomic_write_text(path, body)
    return {
        "ok": bool(ok),
        "path": str(path),
        "entries": len(entries),
        "archived": archived,
        "archived_count": archived_count,
        "max_entries": max_n,
    }


# ── scope close fold ────────────────────────────────────────────────────────
def _workstream_summaries(mission: Path) -> list[dict[str, Any]]:
    root = mission / layout.WORKSTREAMS_DIRNAME
    out: list[dict[str, Any]] = []
    if not root.is_dir():
        return out
    try:
        dirs = sorted([p for p in root.iterdir() if p.is_dir()], key=lambda p: p.name)
    except OSError:
        return out
    for d in dirs:
        research = layout.read_text(d / layout.RESEARCH_FILENAME, "")
        evidence_txt = layout.read_text(d / layout.EVIDENCE_FILENAME, "")
        out.append(
            {
                "ws_slug": d.name,
                "research_path": str(d / layout.RESEARCH_FILENAME),
                "evidence_path": str(d / layout.EVIDENCE_FILENAME),
                "findings": _section_bullets(research, _FINDINGS_HEADINGS),
                "dead_ends": _section_bullets(research, _DEAD_END_HEADINGS),
                "evidence": _section_bullets(evidence_txt, _EVIDENCE_HEADINGS),
            }
        )
    return out


def _collect_verified(
    verified_items: Any,
    verified: Any,
    verified_ids: Any,
    passed: Any,
    ledger_updates: Any,
    *,
    default_by: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: dict[str, int] = {}

    def _add(item_id: Any, by: Any = None, ref: Any = None) -> None:
        fid = str(item_id or "").strip()
        if not fid:
            return
        spec = {
            "id": fid,
            "verified_by": str(by or "").strip() or default_by,
            "evidence_ref": (str(ref).strip() or None) if ref not in (None, "") else None,
        }
        if fid in seen:
            idx = seen[fid]
            if spec["verified_by"]:
                out[idx]["verified_by"] = spec["verified_by"]
            if spec["evidence_ref"]:
                out[idx]["evidence_ref"] = spec["evidence_ref"]
            return
        seen[fid] = len(out)
        out.append(spec)

    def _walk(raw: Any) -> None:
        if raw is None or isinstance(raw, bool):
            return
        if isinstance(raw, str):
            for line in raw.splitlines():
                if line.strip():
                    _add(line.strip())
            return
        if isinstance(raw, dict):
            rid = raw.get("id") or raw.get("item_id") or raw.get("item")
            if isinstance(rid, (str, int)) and rid not in (None, ""):
                _add(rid, raw.get("verified_by"), raw.get("evidence_ref"))
                return
            for key, value in raw.items():
                if isinstance(value, dict):
                    _add(key, value.get("verified_by"), value.get("evidence_ref"))
                elif value:
                    _add(key)
            return
        if isinstance(raw, (list, tuple, set)):
            for item in raw:
                _walk(item)

    for source in (verified_ids, verified, verified_items, passed, ledger_updates):
        _walk(source)
    return out


def _domain_brief_block(
    scope_id: Any,
    slug: str,
    iso: str,
    ws_names: list[str],
    items: list[dict[str, Any]],
    findings: list[str],
    evidence: list[str],
    dead_ends: list[str],
) -> str:
    clean_findings = [x for x in findings if not layout.is_placeholder_text(x)]
    clean_evidence = [x for x in evidence if not layout.is_placeholder_text(x)]
    clean_dead = [x for x in dead_ends if not layout.is_placeholder_text(x)]
    if not (items or clean_findings or clean_evidence or clean_dead):
        return ""
    item_lines = [
        f"{it.get('id')} — {it.get('requirement')}"
        + (f" (verified by {it.get('verified_by')})" if it.get("verified_by") else "")
        + (f" · evidence: {it.get('evidence_ref')}" if it.get("evidence_ref") else "")
        for it in items
    ]
    parts = [
        f"\n### Scope {scope_id} — closed {iso}\n",
        f"- **Domain:** {slug}",
        f"- **Workstreams:** {', '.join(ws_names) if ws_names else '(none)'}",
    ]
    if item_lines:
        parts.extend(["\n#### Verified Ledger Items", _bullets(item_lines)])
    if clean_findings:
        parts.extend(["\n#### Verified Findings", _bullets(clean_findings)])
    if clean_evidence:
        parts.extend(["\n#### Evidence", _bullets(clean_evidence)])
    if clean_dead:
        parts.extend(["\n#### Ruled-Out Dead Ends", _bullets(clean_dead)])
    parts.append("")
    return "\n".join(parts) + "\n"


def _append_domain_brief(brain_root: Path, slug: str, block: str) -> Path:
    path = brain_root / layout.DOMAINS_DIRNAME / slug / layout.BRIEF_FILENAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return path
    with layout.file_lock(path):
        if not path.exists():
            layout.atomic_write_text(path, layout.build_domain_brief(slug))
        existing = layout.read_text(path, "")
        layout.atomic_write_text(path, existing.rstrip() + "\n" + block)
    return path


def _render_handover_entry(
    *,
    scope_id: Any,
    iso: str,
    handover: Any,
    summary: str,
    completed: Any,
    state: Any,
    dead_ends: list[str],
    next_priority: str,
    flipped: list[dict[str, Any]],
    ws_names: list[str],
    findings: list[str],
    deliverable_root: str = "",
) -> str:
    if isinstance(handover, str) and handover.strip():
        return handover.strip()
    if isinstance(handover, dict):
        summary = str(handover.get("summary") or summary or "")
        if handover.get("completed") is not None:
            completed = handover.get("completed")
        if handover.get("verified") is not None:
            completed = handover.get("verified")
        if handover.get("state") is not None:
            state = handover.get("state")
        if handover.get("workspace_state") is not None:
            state = handover.get("workspace_state")
        if handover.get("next_priority") is not None:
            next_priority = str(handover.get("next_priority"))
        if handover.get("next") is not None:
            next_priority = str(handover.get("next"))
        dead_ends = _dedupe(_as_lines(handover.get("dead_ends")) + list(dead_ends))
        if handover.get("findings") is not None and not findings:
            findings = _as_lines(handover.get("findings"))
    completed_lines = [x for x in _as_lines(completed) if not layout.is_boilerplate_handover_text(x)]
    verified_lines = [
        f"{it.get('id')} — {it.get('requirement')}"
        + (f" (verified by {it.get('verified_by')})" if it.get("verified_by") else "")
        for it in flipped
    ]
    if not completed_lines:
        completed_lines = verified_lines
    elif verified_lines:
        completed_lines = _dedupe(verified_lines + completed_lines)
    summary_clean = str(summary or "").strip()
    if layout.is_boilerplate_handover_text(summary_clean):
        summary_clean = ""
    state_lines = [x for x in _as_lines(state) if not layout.is_boilerplate_handover_text(x)]
    dead_lines = [x for x in dead_ends if not layout.is_boilerplate_handover_text(x)]
    next_lines = [x for x in _as_lines(next_priority) if not layout.is_boilerplate_handover_text(x)]
    finding_lines = [x for x in findings if not layout.is_boilerplate_handover_text(x)]
    if not (summary_clean or completed_lines or state_lines or dead_lines or next_lines or finding_lines):
        return ""
    sections = [f"## Handover — {iso} — scope {scope_id}"]
    meta_line = layout.format_handover_meta(scope_id=scope_id, deliverable_root=deliverable_root)
    if meta_line:
        sections.append(meta_line)
    if summary_clean:
        sections.append(f"### Summary\n{summary_clean}")
    if completed_lines:
        sections.append(f"### Completed & Verified\n{_bullets(completed_lines)}")
    if state_lines:
        sections.append(f"### Current Workspace / SSH / Server State\n{_bullets(state_lines)}")
    if dead_lines:
        sections.append(f"### Ruled-Out Dead Ends\n{_bullets(dead_lines)}")
    if next_lines:
        sections.append(f"### Exact Next Priority\n{_bullets(next_lines)}")
    if finding_lines:
        sections.append(f"### Folded Verified Findings\n{_bullets(finding_lines)}")
    return "\n\n".join(sections) + "\n"


def close_scope_fold(
    bus_root: Any,
    scope_id: Any,
    project_root: str | os.PathLike[str] | None = None,
    *,
    brain_dir: str | os.PathLike[str] | None = None,
    domain: Any = "",
    domains: Any = None,
    verified_items: Any = None,
    verified: Any = None,
    verified_ids: Any = None,
    passed: Any = None,
    ledger_updates: Any = None,
    ledger_items: Any = None,
    verified_by: str = "scope_close",
    handover: Any = None,
    summary: str = "",
    completed: Any = None,
    state: Any = None,
    dead_ends: Any = None,
    next_priority: str = "",
    handover_max_entries: int = layout.DEFAULT_HANDOVER_MAX_ENTRIES,
    remove_mission: bool = True,
    deliverable_root: str = "",
    goal: str = "",
) -> dict[str, Any]:
    """Close a scope: flip verified ledger items, write HANDOVER/domain brief, GC mission tree."""
    anchor_root = str(deliverable_root or project_root or "").strip()
    if not deliverable_root and project_root is not None and goal:
        anchor_root = layout.resolve_deliverable_root(project_root, goal=goal, allow_missing=True)
    if brain_dir is not None:
        bd = Path(brain_dir).expanduser()
        try:
            bd.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"cannot create brain dir: {exc}", "scope_id": str(scope_id)}
    elif project_root is not None:
        info = layout.ensure_project_brain(
            project_root,
            primary_session="",
            domain=domain,
            deliverable_root=anchor_root if anchor_root != str(project_root) else None,
            goal=goal,
        )
        if not info.get("ok"):
            return info
        anchor_root = str(info.get("deliverable_root") or anchor_root)
        bd = Path(info["brain_dir"])
    else:
        return {
            "ok": False,
            "error": "close_scope_fold requires project_root or brain_dir",
            "scope_id": str(scope_id),
        }
    try:
        mission = layout.mission_root(bus_root, scope_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    was_open = mission.is_dir()
    ws_summaries = _workstream_summaries(mission)
    all_ws = [s["ws_slug"] for s in ws_summaries]
    ram_findings = layout.ram_brain_findings(scope_id)
    ram_dead = layout.ram_brain_dead_ends(scope_id)
    all_findings = _dedupe([x for s in ws_summaries for x in s["findings"]] + ram_findings)
    all_evidence = _dedupe([x for s in ws_summaries for x in s["evidence"]] + layout.ram_brain_evidence(scope_id))
    explicit_dead = _as_lines(dead_ends)
    all_dead = _dedupe([x for s in ws_summaries for x in s["dead_ends"]] + explicit_dead + ram_dead)

    flips = _collect_verified(
        verified_items, verified, verified_ids, passed, ledger_updates, default_by=verified_by or "scope_close"
    )
    # Upsert genuine new ledger items (when provided with real non-placeholder requirements)
    # BEFORE flipping verified transitions so the audit trail stays false -> true.
    upserted_ids: list[str] = []
    new_req_items: list[dict[str, Any]] = []
    for source in (ledger_items, verified_items, ledger_updates):
        seq = source if isinstance(source, (list, tuple)) else ([source] if isinstance(source, dict) else [])
        for raw in seq:
            if not isinstance(raw, dict):
                continue
            rid = str(raw.get("id") or raw.get("item_id") or "").strip()
            req = str(raw.get("requirement") or "").strip()
            if not rid or not req or layout.is_placeholder_text(req):
                continue
            if not any(x["id"] == rid for x in new_req_items):
                new_req_items.append(
                    {
                        "id": rid,
                        "domain": str(raw.get("domain") or domain or "").strip(),
                        "requirement": req,
                        "acceptance_check": str(raw.get("acceptance_check") or "").strip(),
                        "passes": False,
                    }
                )
    if new_req_items:
        with contextlib.suppress(Exception):
            existing_ids = {str(it.get("id")) for it in ledger.read_ledger(bd)}
            missing_new = [it for it in new_req_items if it["id"] not in existing_ids]
            if missing_new:
                ledger.upsert_ledger_items(bd, missing_new)
                upserted_ids = [it["id"] for it in missing_new]

    flipped_items: list[dict[str, Any]] = []
    unknown_verified: list[str] = []
    skipped_flips: list[str] = []
    for spec in flips:
        fid = spec["id"]
        try:
            got = ledger.flip_ledger_items(
                bd,
                [fid],
                verified_by=spec.get("verified_by") or verified_by or "scope_close",
                evidence_ref=spec.get("evidence_ref"),
                strict=False,
            )
        except ledger.LedgerError as exc:
            skipped_flips.append(f"{fid}: {exc}")
            continue
        if got:
            flipped_items.extend(got)
        else:
            unknown_verified.append(fid)
    flipped_ids = [it["id"] for it in flipped_items]

    handover_requested = bool(
        handover is not None
        or str(summary or "").strip()
        or _as_lines(completed)
        or _as_lines(state)
        or explicit_dead
        or str(next_priority or "").strip()
    )
    if not was_open and not flipped_ids and not handover_requested:
        return {
            "ok": True,
            "already_closed": True,
            "scope_id": str(scope_id),
            "brain_dir": str(bd),
            "mission_dir": str(mission),
            "removed": False,
            "leases_remaining": 0,
            "upserted": upserted_ids,
            "flipped": [],
            "flipped_items": [],
            "unknown_verified": unknown_verified,
            "skipped_flips": skipped_flips,
            "domains_updated": [],
            "domain_briefs": {},
            "pending_cartographer": [],
        }

    if ram_findings or ram_dead:
        with contextlib.suppress(Exception):
            layout.flush_ram_brain_to_disk(
                scope_id,
                bus_root=bus_root,
                project_root=str(project_root or ""),
                deliverable_root=anchor_root,
                reason="scope_close",
            )

    ledger_items = ledger.read_ledger(bd)
    domain_slugs: list[str] = []

    def _add_domain(value: Any) -> None:
        raw = str(value or "").strip()
        if not raw:
            return
        slug = layout.domain_slug(raw)
        if slug not in domain_slugs:
            domain_slugs.append(slug)

    if str(domain or "").strip():
        _add_domain(domain)
    if isinstance(domains, str):
        _add_domain(domains)
    elif isinstance(domains, (list, tuple, set)):
        for d in domains:
            _add_domain(d)
    for it in flipped_items:
        _add_domain(it.get("domain"))
    for it in ledger_items:
        if it.get("passes"):
            _add_domain(it.get("domain"))
    if not domain_slugs:
        domain_slugs = ["general"]
    explicit_primary = layout.domain_slug(domain) if str(domain or "").strip() else ""
    if explicit_primary:
        primary = explicit_primary
    elif len(domain_slugs) == 1:
        primary = domain_slugs[0]
    elif "general" in domain_slugs:
        primary = "general"
    else:
        primary = domain_slugs[0]

    iso = layout.now_iso()
    domain_briefs: dict[str, str] = {}
    for slug in domain_slugs:
        relevant = [
            it
            for it in flipped_items
            if layout.domain_slug(it.get("domain") or "") == slug
            or (slug == primary and not str(it.get("domain") or "").strip())
        ]
        is_primary = slug == primary
        block = _domain_brief_block(
            scope_id,
            slug,
            iso,
            all_ws,
            relevant,
            all_findings if is_primary else [],
            all_evidence if is_primary else [],
            all_dead if is_primary else [],
        )
        if block:
            domain_briefs[slug] = str(_append_domain_brief(bd, slug, block))

    entry_text = _render_handover_entry(
        scope_id=scope_id,
        iso=iso,
        handover=handover,
        summary=summary,
        completed=completed,
        state=state,
        dead_ends=all_dead,
        next_priority=next_priority,
        flipped=flipped_items,
        ws_names=all_ws,
        findings=all_findings,
        deliverable_root=anchor_root,
    )
    handover_res: dict[str, Any] = {}
    if entry_text:
        handover_res = append_handover(bd, entry_text, max_entries=handover_max_entries)

    removed = False
    if remove_mission and mission.exists():
        removed = layout.remove_tree(mission)
    leases_remaining = 0
    leases_path = mission / layout.LEASES_DIRNAME
    if leases_path.is_dir():
        try:
            leases_remaining = sum(1 for p in leases_path.iterdir() if p.is_dir())
        except OSError:
            leases_remaining = 0
    if not mission.exists():
        leases_remaining = 0
    mission_gone = not mission.exists()
    layout.clear_ram_brain(scope_id)
    return {
        "ok": bool(mission_gone or not remove_mission),
        "already_closed": False,
        "scope_id": str(scope_id),
        "brain_dir": str(bd),
        "mission_dir": str(mission),
        "removed": bool(removed and mission_gone),
        "leases_remaining": leases_remaining,
        "upserted": upserted_ids,
        "flipped": flipped_ids,
        "flipped_items": flipped_items,
        "unknown_verified": unknown_verified,
        "skipped_flips": skipped_flips,
        "domains_updated": domain_slugs,
        "primary_domain": primary,
        "domain_briefs": domain_briefs,
        "handover_path": handover_res.get("path"),
        "handover_entries": handover_res.get("entries"),
        "handover_archived": handover_res.get("archived") or [],
        "workstreams": all_ws,
        "pending_cartographer": list(domain_slugs),
    }

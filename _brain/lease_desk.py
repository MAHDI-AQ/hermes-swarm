"""Wave 28.4 — Tier 2 desks (coordinator/workstreams) and Tier 3 worker leases.

* :func:`ensure_mission` / :func:`ensure_workstream` provision Tier 2 (single writer:
  ``@coordinator`` and that workstream's ``@lead``).
* :func:`create_lease` provisions a disposable Worker/Judge flight-recorder directory
  (single writer: that exact worker session) and injects any ``Ruled-Out Dead Ends``
  carried from earlier attempts into the new ``COMPASS.md``.
* Helpers (``@briefer``, ``@chore``, ``@toolsmith``, ``@secretary``, ``@refinery``,
  ``@stewards``) are STATELESS: :func:`create_lease` returns ``stateless: True`` and
  writes **zero** directories.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Iterable

try:
    from . import layout
except ImportError:  # pragma: no cover - flat fallback
    import layout  # type: ignore

HELPER_ROLES = layout.HELPER_ROLES
STATELESS_ROLES = layout.STATELESS_ROLES
is_helper_role = layout.is_helper_role


# ── helpers ─────────────────────────────────────────────────────────────────
def _as_lines(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        lines = []
        for raw in value.splitlines():
            text = raw.strip()
            if text.startswith(("- ", "* ", "+ ")):
                text = text[2:].strip()
            if text:
                lines.append(text)
        return lines
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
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


# ── retry carry-over (Ruled-Out Dead Ends survive lease deletion) ───────────
def carry_path(bus_root: Any, scope_id: Any, step_id: Any, role: Any) -> Path:
    lid = layout.lease_id(step_id, role)
    return layout.mission_root(bus_root, scope_id) / layout.CARRY_DIRNAME / f"{lid}.json"


def load_carry(bus_root: Any, scope_id: Any, step_id: Any, role: Any) -> dict[str, Any]:
    data = layout.read_json(carry_path(bus_root, scope_id, step_id, role), {})
    return data if isinstance(data, dict) else {}


def update_carry(
    bus_root: Any,
    scope_id: Any,
    step_id: Any,
    role: Any,
    mutator: Callable[[dict[str, Any]], dict[str, Any] | None],
) -> dict[str, Any]:
    path = carry_path(bus_root, scope_id, step_id, role)
    with layout.file_lock(path):
        current = layout.read_json(path, {})
        if not isinstance(current, dict):
            current = {}
        updated = mutator(dict(current))
        if updated is None:
            updated = current
        if isinstance(updated, dict):
            layout.atomic_write_json(path, updated)
        return updated


def next_attempt(bus_root: Any, scope_id: Any, step_id: Any, role: Any) -> int:
    """Attempt number the next :func:`create_lease` would use (1 when novel)."""
    carry = load_carry(bus_root, scope_id, step_id, role)
    return int(carry.get("last_attempt") or 0) + 1


def carried_dead_ends(bus_root: Any, scope_id: Any, step_id: Any, role: Any) -> list[str]:
    return _as_lines(load_carry(bus_root, scope_id, step_id, role).get("dead_ends"))


# ── Tier 2: coordinator + workstream desks ──────────────────────────────────
def _coord_plan_template(scope_id: Any, workstreams: list[str] | None = None) -> dict[str, Any]:
    return {
        "scope_id": str(scope_id),
        "workstreams": list(workstreams or []),
        "steps": [],
        "acceptance_criteria": [],
    }


def _focus_template(scope_id: Any, workstreams: list[str] | None = None, goal: str = "") -> str:
    ws_line = ", ".join(workstreams or []) or "(none yet)"
    return (
        f"# Focus — scope `{scope_id}`\n"
        "\n"
        "<!-- hermes-swarm:brain:single-writer=coordinator -->\n"
        "\n"
        "## Active Wave Objective\n"
        f"{str(goal or '').strip() or '(state the active wave objective here)'}\n"
        "\n"
        "## Workstreams\n"
        f"- {ws_line}\n"
        "\n"
        "## Critical-Path Blockers\n"
        "- (none recorded)\n"
        "\n"
        "## Cross-Workstream Dependencies\n"
        "- (none recorded)\n"
        "\n"
        "## Delegation Plan\n"
        "- (who is doing what, and reporting line)\n"
    )


def _ops_log_template(scope_id: Any) -> str:
    return (
        f"# Ops Log — scope `{scope_id}`\n"
        "\n"
        "<!-- hermes-swarm:brain:single-writer=coordinator -->\n"
        "\n"
        "## Leased Ports\n"
        "- (none recorded)\n"
        "\n"
        "## Remote SSH Hosts / Paths\n"
        "- (none recorded)\n"
        "\n"
        "## Running Services / Containers\n"
        "- (none recorded)\n"
        "\n"
        "## Preflight Results\n"
        "- (none recorded)\n"
    )


def _ws_plan_template(seg: str, lead_session: str = "", plan: str = "") -> str:
    return (
        f"# Workstream Plan — {seg}\n"
        "\n"
        f"<!-- hermes-swarm:brain:single-writer=lead:{seg} -->\n"
        f"Lead: {str(lead_session or '').strip() or '(unassigned)'}\n"
        "\n"
        "## Vertical Slice\n"
        f"{str(plan or '').strip() or '- (define the vertical slice and acceptance checks)'}\n"
        "\n"
        "## Interface Contracts\n"
        "- (signed interface contracts with sibling workstreams)\n"
        "\n"
        "## Checklist\n"
        "- [ ] (workstream checklist)\n"
    )


def _research_template(seg: str, research: str = "") -> str:
    return (
        f"# Research — {seg}\n"
        "\n"
        f"<!-- hermes-swarm:brain:single-writer=lead:{seg} -->\n"
        "Consolidated technical/domain discoveries folded up from workers in this workstream.\n"
        + (f"\n{str(research).strip()}\n" if str(research or "").strip() else "")
    )


def _evidence_template(seg: str, evidence: str = "") -> str:
    return (
        f"# Evidence — {seg}\n"
        "\n"
        f"<!-- hermes-swarm:brain:single-writer=lead:{seg} -->\n"
        "Verified command outputs, benchmark numbers, citations and artifact links.\n"
        + (f"\n{str(evidence).strip()}\n" if str(evidence or "").strip() else "")
    )


def ensure_mission(
    bus_root: Any,
    scope_id: Any,
    *,
    plan: Any = None,
    focus: str = "",
    ops_log: str = "",
    workstreams: Iterable[str] | None = None,
    scope_goal: str = "",
) -> dict[str, Any]:
    """Idempotently create the Tier 2 coordinator desk for *scope_id*."""
    try:
        mission = layout.mission_root(bus_root, scope_id, create=True)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    coord = mission / layout.COORDINATOR_DIRNAME
    ws_root = mission / layout.WORKSTREAMS_DIRNAME
    created: list[str] = []
    for folder in (coord, ws_root):
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"cannot create mission desk: {exc}", "mission_dir": str(mission)}
    ws_names = [layout.ws_slug_of(w) for w in (workstreams or []) if str(w or "").strip()]

    plan_path = coord / layout.PLAN_FILENAME
    if not plan_path.exists() or plan is not None:
        if not plan_path.exists():
            payload = dict(plan) if isinstance(plan, dict) else _coord_plan_template(scope_id, ws_names)
            payload.setdefault("scope_id", str(scope_id))
            payload.setdefault("workstreams", ws_names)
            if layout.atomic_write_json(plan_path, payload):
                created.append(str(plan_path))
        elif plan is not None:
            payload = dict(plan) if isinstance(plan, dict) else {"scope_id": str(scope_id), "plan": plan}
            payload.setdefault("scope_id", str(scope_id))
            with layout.file_lock(plan_path):
                if layout.atomic_write_json(plan_path, payload):
                    created.append(str(plan_path))

    focus_path = coord / layout.FOCUS_FILENAME
    if not focus_path.exists():
        if layout.atomic_write_text(focus_path, _focus_template(scope_id, ws_names, goal=focus or scope_goal)):
            created.append(str(focus_path))
    elif str(focus or "").strip():
        with layout.file_lock(focus_path):
            layout.atomic_write_text(focus_path, _focus_template(scope_id, ws_names, goal=focus))

    ops_path = coord / layout.OPS_LOG_FILENAME
    if not ops_path.exists():
        if layout.atomic_write_text(ops_path, ops_log or _ops_log_template(scope_id)):
            created.append(str(ops_path))
    elif str(ops_log or "").strip():
        with layout.file_lock(ops_path):
            layout.atomic_write_text(ops_path, ops_log)

    ws_results = []
    for name in ws_names:
        ws_results.append(ensure_workstream(bus_root, scope_id, name))
    return {
        "ok": True,
        "scope_id": str(scope_id),
        "mission_dir": str(mission),
        "coordinator_dir": str(coord),
        "plan": str(plan_path),
        "focus": str(focus_path),
        "ops_log": str(ops_path),
        "workstreams": ws_results,
        "owner": "coordinator",
        "created": created,
    }


def ensure_workstream(
    bus_root: Any,
    scope_id: Any,
    ws_slug: Any,
    *,
    plan: str = "",
    research: str = "",
    evidence: str = "",
    lead_session: str = "",
) -> dict[str, Any]:
    """Idempotently create ``workstreams/<ws_slug>/{WS_PLAN,RESEARCH,EVIDENCE}.md``."""
    seg = layout.ws_slug_of(ws_slug)
    try:
        wsdir = layout.workstream_dir(bus_root, scope_id, seg, create=True)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    created: list[str] = []
    ws_plan = wsdir / layout.WS_PLAN_FILENAME
    if not ws_plan.exists():
        if layout.atomic_write_text(ws_plan, _ws_plan_template(seg, lead_session=lead_session, plan=plan)):
            created.append(str(ws_plan))
    research_path = wsdir / layout.RESEARCH_FILENAME
    if not research_path.exists():
        if layout.atomic_write_text(research_path, _research_template(seg, research)):
            created.append(str(research_path))
    evidence_path = wsdir / layout.EVIDENCE_FILENAME
    if not evidence_path.exists():
        if layout.atomic_write_text(evidence_path, _evidence_template(seg, evidence)):
            created.append(str(evidence_path))
    return {
        "ok": True,
        "ws_slug": seg,
        "workstream_dir": str(wsdir),
        "ws_plan": str(ws_plan),
        "research": str(research_path),
        "evidence": str(evidence_path),
        "owner": layout.lead_owner(seg),
        "created": created,
    }


# ── Tier 3: worker lease desk ───────────────────────────────────────────────
def normalize_checklist(items: Any = None, *, objective: str = "") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(items, (str, dict)):
        items = [items]
    for raw in items or []:
        if isinstance(raw, str):
            text = raw.strip()
            if text:
                out.append({"item": text, "done": False, "proof": ""})
            continue
        if isinstance(raw, dict):
            text = str(raw.get("item") or raw.get("title") or raw.get("text") or "").strip()
            if not text:
                continue
            out.append(
                {
                    "item": text,
                    "done": bool(raw.get("done")),
                    "proof": str(raw.get("proof") or raw.get("evidence") or ""),
                }
            )
    if not out and str(objective or "").strip():
        out.append({"item": str(objective).strip(), "done": False, "proof": ""})
    return out


def read_checklist(lease_dir: str | os.PathLike[str]) -> list[dict[str, Any]]:
    data = layout.read_json(Path(lease_dir) / layout.CHECKLIST_FILENAME, [])
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        data = data["items"]
    if not isinstance(data, list):
        return []
    return normalize_checklist(data)


def write_checklist(lease_dir: str | os.PathLike[str], items: Any) -> list[dict[str, Any]]:
    """Write the worker's ``CHECKLIST.json`` atomically (single writer: that worker)."""
    path = Path(lease_dir) / layout.CHECKLIST_FILENAME
    norm = normalize_checklist(items)
    with layout.file_lock(path):
        layout.atomic_write_json(path, norm)
    return norm


def _notes_template(step_id: Any, role: Any, attempt: int, lease_id: str, notes: str = "") -> str:
    body = str(notes or "").strip()
    return (
        f"# Notes — {step_id} · {role} · attempt {attempt}\n"
        "\n"
        f"<!-- hermes-swarm:brain:single-writer=worker:{lease_id} -->\n"
        "Live scratchpad: observations, benchmark readings, and Ruled-Out Dead Ends.\n"
        "Keep failed commands/approaches and why they failed under the last heading so\n"
        "fold-up carries them into the next attempt.\n"
        "\n"
        "## Observations\n"
        + (f"{body}\n" if body else "")
        + "\n"
        "## Ruled-Out Dead Ends\n"
    )


def append_notes(lease_dir: str | os.PathLike[str], text: Any) -> bool:
    """Append scratchpad lines under NOTES.md ``## Observations`` (not under dead ends)."""
    ld = Path(lease_dir)
    path = ld / layout.NOTES_FILENAME
    chunk = str(text or "").rstrip("\n")
    if not chunk.strip():
        return False
    with layout.file_lock(path):
        content = layout.read_text(path, "")
        if not content.strip():
            content = _notes_template(ld.name, "", 1, ld.name)
        lines = content.splitlines()
        heading_idx: int | None = None
        for idx, raw in enumerate(lines):
            stripped = raw.strip().lower().lstrip("#").strip()
            if stripped.startswith("observations"):
                heading_idx = idx
                break
        if heading_idx is None:
            content = content.rstrip() + "\n\n## Observations\n" + chunk + "\n"
        else:
            insert_at = len(lines)
            for j in range(heading_idx + 1, len(lines)):
                if lines[j].lstrip().startswith("#"):
                    insert_at = j
                    break
            while insert_at > heading_idx + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            for offset, new_line in enumerate(chunk.splitlines()):
                lines.insert(insert_at + offset, new_line)
            content = "\n".join(lines).rstrip() + "\n"
        return layout.atomic_write_text(path, content)


def add_dead_end(lease_dir: str | os.PathLike[str], text: Any) -> bool:
    """Append a bullet under NOTES.md ``## Ruled-Out Dead Ends`` (creating it if needed)."""
    line = str(text or "").strip()
    if not line or layout.is_placeholder_text(line):
        return False
    path = Path(lease_dir) / layout.NOTES_FILENAME
    with layout.file_lock(path):
        content = layout.read_text(path, "")
        if not content.strip():
            content = _notes_template(Path(lease_dir).name, "", 1, Path(lease_dir).name)
        lines = content.splitlines()
        heading_idx: int | None = None
        for idx, raw in enumerate(lines):
            stripped = raw.strip().lower().lstrip("#").strip()
            if stripped.startswith("ruled-out dead ends") or stripped.startswith("ruled out dead ends"):
                heading_idx = idx
                break
        bullet = f"- {line}"
        if heading_idx is None:
            content = content.rstrip() + "\n\n## Ruled-Out Dead Ends\n" + bullet + "\n"
        else:
            insert_at = len(lines)
            for j in range(heading_idx + 1, len(lines)):
                if lines[j].lstrip().startswith("#"):
                    insert_at = j
                    break
            while insert_at > heading_idx + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            lines.insert(insert_at, bullet)
            content = "\n".join(lines).rstrip() + "\n"
        return layout.atomic_write_text(path, content)


def build_compass(
    *,
    scope_id: Any,
    step_id: Any,
    role: Any,
    attempt: int,
    lease_id: str,
    ws_slug: str = "",
    objective: str = "",
    allowed_paths: Iterable[str] | None = None,
    remote_target: str = "",
    outside_scope: Iterable[str] | None = None,
    reporting_line: str = "@lead",
    north_star_slice: str = "",
    session_id: str = "",
    dead_ends: Iterable[str] | None = None,
) -> str:
    paths = [str(p).strip() for p in (allowed_paths or []) if str(p or "").strip()]
    outside = [str(p).strip() for p in (outside_scope or []) if str(p or "").strip()]
    dead = _as_lines(list(dead_ends or []))
    dead_heading = (
        "## Ruled-Out Dead Ends (Carried From Earlier Attempts)"
        if attempt > 1
        else "## Ruled-Out Dead Ends"
    )
    return (
        f"# Compass — {step_id} · {role} · attempt {attempt}\n"
        "\n"
        f"<!-- hermes-swarm:brain:single-writer=worker:{lease_id} -->\n"
        f"Lease: `{lease_id}` · Scope: `{scope_id}` · Workstream: `{ws_slug or '(unassigned)'}`\n"
        "\n"
        "## 1. My Seat & Workstream\n"
        f"- Seat: {role}\n"
        f"- Step: {step_id}\n"
        f"- Workstream: {ws_slug or '(unassigned)'}\n"
        f"- Session: {session_id or '(current session)'}\n"
        f"- Attempt: {attempt}\n"
        "\n"
        "## 2. My Exact Deliverable Objective\n"
        f"{str(objective or '').strip() or '(deliverable objective not provided; read WS_PLAN.md)'}\n"
        "\n"
        "## 3. My Allowed Paths / Remote SSH Target\n"
        f"- Allowed paths: {', '.join(paths) if paths else '(workspace defaults)'}\n"
        f"- Remote SSH target: {str(remote_target or '').strip() or '(none)'}\n"
        "\n"
        "## 4. What Is Outside My Scope (Escalate Instead of Drifting)\n"
        + _bullets(outside, empty="- (anything outside the allowed paths and objective above)")
        + "\n"
        "\n"
        "## 5. My Reporting Line (@lead / @coordinator)\n"
        f"- Report to: {str(reporting_line or '').strip() or '@lead'}\n"
        "\n"
        "## 6. North Star Slice\n"
        f"{str(north_star_slice or '').strip() or '(read .swarm/brain/NORTH_STAR.md)'}\n"
        "\n"
        f"{dead_heading}\n"
        f"{_bullets(dead, empty='- (none recorded)')}\n"
    )


def create_lease(
    bus_root: Any,
    scope_id: Any,
    step_id: Any,
    role: Any,
    *,
    attempt: int | None = None,
    ws_slug: str = "",
    objective: str = "",
    allowed_paths: Iterable[str] | None = None,
    remote_target: str = "",
    outside_scope: Iterable[str] | None = None,
    reporting_line: str = "@lead",
    north_star_slice: str = "",
    dead_ends: Any = None,
    checklist: Any = None,
    notes: str = "",
    session_id: str = "",
    helper: bool | None = None,
    metadata: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Provision a Worker/Judge lease; Helpers stay stateless (zero directories)."""
    role_raw = str(role or "").strip()
    stateless = bool(helper) if helper is not None else layout.is_helper_role(role_raw)
    if stateless:
        return {
            "ok": True,
            "stateless": True,
            "helper": True,
            "role": role_raw,
            "lease_dir": None,
            "lease_id": None,
            "attempt": 0,
            "created": False,
            "files": {},
        }
    try:
        lid = layout.lease_id(step_id, role_raw)
        ldir = layout.lease_dir(bus_root, scope_id, step_id, role_raw)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "role": role_raw}
    if ldir is None:  # defensive: helper roles never reach here
        return {"ok": True, "stateless": True, "helper": True, "role": role_raw, "lease_dir": None}
    explicit_dead = _as_lines(dead_ends)
    box: dict[str, Any] = {}
    ws_in = layout.ws_slug_of(ws_slug) if str(ws_slug or "").strip() else ""

    def _mut(cur: dict[str, Any]) -> dict[str, Any]:
        cur.setdefault("lease_id", lid)
        cur["step_id"] = str(step_id)
        cur["role"] = role_raw
        ws_eff = ws_in or layout.ws_slug_of(cur.get("ws_slug") or "general")
        cur["ws_slug"] = ws_eff
        prev_attempt = int(cur.get("last_attempt") or 0)
        n_attempt = int(attempt) if attempt is not None else prev_attempt + 1
        cur["last_attempt"] = n_attempt
        if session_id:
            cur["session_id"] = str(session_id)
        merged = _dedupe(list(cur.get("dead_ends") or []) + explicit_dead)
        cur["dead_ends"] = merged
        cur["updated_ts"] = layout.utc_ts()
        box["attempt"] = n_attempt
        box["ws_eff"] = ws_eff
        box["dead_ends"] = merged
        return cur

    carry = update_carry(bus_root, scope_id, step_id, role_raw, _mut)
    n_attempt = int(box.get("attempt") or 1)
    ws_eff = str(box.get("ws_eff") or "general")
    carried = _as_lines(box.get("dead_ends") or carry.get("dead_ends") or [])

    raw_logs = ldir / layout.RAW_LOGS_DIRNAME
    try:
        ldir.mkdir(parents=True, exist_ok=True)
        raw_logs.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "error": f"cannot create lease directory: {exc}", "lease_dir": str(ldir)}

    compass_path = ldir / layout.COMPASS_FILENAME
    compass_text = build_compass(
        scope_id=scope_id,
        step_id=step_id,
        role=role_raw,
        attempt=n_attempt,
        lease_id=lid,
        ws_slug=ws_eff,
        objective=objective,
        allowed_paths=allowed_paths,
        remote_target=remote_target,
        outside_scope=outside_scope,
        reporting_line=reporting_line,
        north_star_slice=north_star_slice,
        session_id=session_id,
        dead_ends=carried,
    )
    with layout.file_lock(compass_path):
        layout.atomic_write_text(compass_path, compass_text)

    checklist_path = ldir / layout.CHECKLIST_FILENAME
    if not checklist_path.exists() or checklist is not None:
        norm = normalize_checklist(checklist, objective=objective)
        with layout.file_lock(checklist_path):
            layout.atomic_write_json(checklist_path, norm)

    notes_path = ldir / layout.NOTES_FILENAME
    if not notes_path.exists():
        with layout.file_lock(notes_path):
            layout.atomic_write_text(
                notes_path, _notes_template(step_id, role_raw, n_attempt, lid, notes=notes)
            )
    elif str(notes or "").strip():
        append_notes(ldir, str(notes).strip())

    meta = dict(metadata or {})
    meta.update({k: v for k, v in extra.items() if k not in meta})
    return {
        "ok": True,
        "stateless": False,
        "helper": False,
        "step_id": str(step_id),
        "role": role_raw,
        "lease_id": lid,
        "lease_dir": str(ldir),
        "attempt": n_attempt,
        "ws_slug": ws_eff,
        "owner": f"worker:{lid}",
        "carried_dead_ends": carried,
        "metadata": meta,
        "files": {
            "compass": str(compass_path),
            "checklist": str(checklist_path),
            "notes": str(notes_path),
            "raw_logs": str(raw_logs),
        },
        "created": True,
    }

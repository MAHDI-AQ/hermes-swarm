"""Wave 28.5 — Anthropic-style shift handover ritual & ``CHECKLIST.json`` gate.

* :func:`build_shift_start_packet` / :func:`shift_start_packet_for_session`
  orient a new/resumed session in Turn 1 from the durable project brain:
  ``NORTH_STAR.md`` + latest ``HANDOVER.md`` entry + next unverified
  ``ledger.json`` items + accumulated ``Ruled-Out Dead Ends``.
* :func:`write_handover_entry` deterministically appends a clean handover entry
  on ``scope_close`` / ``pause`` / ``wrap`` / ``post_compaction``.
* :func:`check_checklist_gate` is the Worker early-victory guard: an unfinished
  ``CHECKLIST.json`` item rejects ``hive_submit(done)`` unless an explicit
  blocker/partial explanation is present, naming the item plus ``fix_example``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

try:
    from . import layout, lease_desk, ledger, fold_up, recitation
except ImportError:  # pragma: no cover - flat fallback
    import layout  # type: ignore
    import lease_desk  # type: ignore
    import ledger  # type: ignore
    import fold_up  # type: ignore
    import recitation  # type: ignore

_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")
_EMPTY_MARKERS = ("(none recorded", "(none yet", "(no findings", "(no evidence")

_SHIFT_LOCK = threading.RLock()
_SHIFT_SEEN: "OrderedDict[str, float]" = OrderedDict()
_EVENT_SEEN: "OrderedDict[str, float]" = OrderedDict()
_MAX_SEEN = 2048

_PARTIAL_RE = re.compile(r"\b(partial|partially|blocker|blocked|blocking|needs?_info|not\s+done|incomplete)\b", re.IGNORECASE)


def reset_state() -> None:
    with _SHIFT_LOCK:
        _SHIFT_SEEN.clear()
        _EVENT_SEEN.clear()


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


def _dedupe(lines: Any) -> list[str]:
    out: list[str] = []
    for raw in lines or []:
        text = str(raw or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _bullets(lines: Any, *, empty: str = "- (none recorded)") -> str:
    items = [str(x).strip() for x in (lines or []) if str(x or "").strip()]
    if not items:
        return empty
    return "\n".join(f"- {item}" for item in items)


def _flat(text: Any, limit: int = 200) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)].rstrip() + "…"


def _is_placeholder_line(text: Any) -> bool:
    if layout.is_boilerplate_handover_text(text):
        return True
    low = str(text or "").strip().lower()
    return any(low.startswith(marker) for marker in _EMPTY_MARKERS)


_GENERIC_STATE_RE = re.compile(
    r"^(?:scope\s+\S+\s+action=\S+|session=\S+\s+scope=\S+)$",
    re.IGNORECASE,
)


def _substantive_lines(value: Any, *, boilerplate_check: bool = False) -> list[str]:
    out: list[str] = []
    for line in _as_lines(value):
        if boilerplate_check:
            if _is_placeholder_line(line):
                continue
        elif layout.is_placeholder_text(line) or any(line.lower().startswith(m) for m in _EMPTY_MARKERS):
            continue
        if line not in out:
            out.append(line)
    return out


def _section_lines(text: Any, names: tuple[str, ...]) -> list[str]:
    wanted = tuple(n.lower() for n in names)
    out: list[str] = []
    collecting = False
    for raw in str(text or "").splitlines():
        m = _HEADING_RE.match(raw.rstrip())
        if m:
            title = m.group(2).strip().strip(":").strip().lower()
            collecting = any(n in title for n in wanted)
            continue
        if not collecting:
            continue
        bm = _BULLET_RE.match(raw)
        val = bm.group(1).strip() if bm else raw.strip()
        if not val or val.startswith("<!--"):
            continue
        if _is_placeholder_line(val):
            continue
        out.append(val)
    return out


# ── path resolvers ───────────────────────────────────────────────────────────
def resolve_bus_root(bus_root: Any = None) -> Path:
    if bus_root is not None and str(bus_root).strip():
        return Path(bus_root).expanduser()
    return layout.default_bus_root()


def step_packet(step: Any) -> dict[str, Any]:
    if not isinstance(step, dict):
        return {}
    raw = step.get("work_packet_json")
    if isinstance(raw, str) and raw.strip():
        with contextlib.suppress(Exception):
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
    if isinstance(step.get("work_packet"), dict):
        return dict(step["work_packet"])
    return {}


def resolve_project_root(conn: Any, scope_id: Any, scope: Any = None) -> str:
    """Best-effort project root from scope loop_spec / scope columns / step packet."""
    sc = scope if isinstance(scope, dict) else None
    if sc is None and conn is not None and scope_id:
        with contextlib.suppress(Exception):
            row = conn.execute("SELECT * FROM scopes WHERE scope_id=?", (str(scope_id),)).fetchone()
            if row is not None:
                sc = dict(row)
    if isinstance(sc, dict):
        raw_ls = sc.get("loop_spec_json")
        ls: Any = raw_ls
        if isinstance(raw_ls, str):
            with contextlib.suppress(Exception):
                ls = json.loads(raw_ls or "{}")
        if isinstance(ls, dict):
            for key in ("project_root", "cwd", "space_path", "workspace_root"):
                val = str(ls.get(key) or "").strip()
                if val:
                    return val
        for key in ("project_root", "cwd", "space_path", "workspace_root"):
            val = str(sc.get(key) or "").strip()
            if val:
                return val
    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            row = conn.execute(
                "SELECT work_packet_json FROM steps WHERE scope_id=? ORDER BY step_id ASC LIMIT 1",
                (str(scope_id),),
            ).fetchone()
            if row is not None:
                raw = row["work_packet_json"] if hasattr(row, "keys") else row[0]
                pkt = json.loads(raw or "{}")
                if isinstance(pkt, dict):
                    for key in ("project_root", "cwd", "workspace_root", "project_dir"):
                        val = str(pkt.get(key) or "").strip()
                        if val:
                            return val
    return ""


def resolve_mission_dir(bus_root: Any, scope_id: Any) -> Path | None:
    sid = str(scope_id or "").strip()
    if layout.is_invalid_scope_id(sid):
        return None
    with contextlib.suppress(Exception):
        return layout.mission_root(resolve_bus_root(bus_root), sid)
    return None


def _is_confined_lease_path(raw: str, bus_root: Any, scope_id: str) -> bool:
    """Reject traversal segments and keep lease lookups strictly under mission/external-state roots."""
    try:
        p = Path(raw)
        if ".." in p.parts:
            return False
        if not p.is_dir():
            return False
        pres = Path(layout.realpath_str(p))
        allowed_roots: list[Path] = []
        if scope_id and not layout.is_invalid_scope_id(scope_id):
            mroot = resolve_mission_dir(bus_root, scope_id)
            if mroot is not None:
                allowed_roots.append(Path(layout.realpath_str(mroot)))
            with contextlib.suppress(Exception):
                allowed_roots.append(Path(layout.realpath_str(layout.external_scope_state_dir(scope_id))))
        else:
            with contextlib.suppress(Exception):
                allowed_roots.append(Path(layout.realpath_str(layout.missions_root(resolve_bus_root(bus_root)))))
            with contextlib.suppress(Exception):
                ext_scopes = layout.external_scope_state_dir(scope_id=None).parent / "scopes"
                allowed_roots.append(Path(layout.realpath_str(ext_scopes)))
        return any(pres != root and root in pres.parents for root in allowed_roots)
    except OSError:
        return False


def resolve_lease_dir(
    *,
    step_pkt: Any = None,
    bus_root: Any = None,
    scope_id: Any = "",
    step_id: Any = 0,
    role: Any = "",
) -> str:
    """Resolve a worker/judge lease directory from the packet, canonical layout, or a scan."""
    pkt = step_pkt if isinstance(step_pkt, dict) else {}
    sid = str(scope_id or "").strip()
    if sid and layout.is_invalid_scope_id(sid):
        return ""
    for key in ("brain_lease_dir", "lease_dir", "SWARM_LEASE_DIR", "lease_path"):
        raw = str(pkt.get(key) or "").strip()
        if raw and _is_confined_lease_path(raw, bus_root, sid):
            return raw
    try:
        sid_int = int(step_id or 0)
    except (TypeError, ValueError):
        sid_int = 0
    role_s = str(role or pkt.get("role_profile") or pkt.get("role") or "worker").strip()
    if sid and sid_int > 0:
        with contextlib.suppress(Exception):
            cand = layout.lease_dir(resolve_bus_root(bus_root), sid, sid_int, role_s)
            if cand is not None and Path(cand).is_dir():
                return str(cand)
    mission = resolve_mission_dir(bus_root, sid) if sid else None
    if mission is not None:
        lease_root = Path(mission) / layout.LEASES_DIRNAME
        if lease_root.is_dir():
            try:
                dirs = [p for p in lease_root.iterdir() if p.is_dir()]
            except OSError:
                dirs = []
            if sid_int > 0:
                step_tok = layout.step_slug(sid_int).lower()
                role_tok = layout.role_slug(role_s).lower() if role_s else ""
                matches = [
                    p for p in dirs
                    if p.name.lower().startswith(step_tok + "_")
                    and (not role_tok or f"_{role_tok}_" in p.name.lower())
                ]
                if len(matches) == 1:
                    return str(matches[0])
            if len(dirs) == 1 and not sid_int:
                return str(dirs[0])
    return ""


def resolve_workstream_dir(
    *,
    step_pkt: Any = None,
    bus_root: Any = None,
    scope_id: Any = "",
    ws_slug: Any = "",
) -> str:
    pkt = step_pkt if isinstance(step_pkt, dict) else {}
    sid = str(scope_id or "").strip()
    if sid and layout.is_invalid_scope_id(sid):
        return ""
    ws = str(ws_slug or pkt.get("workstream") or pkt.get("ws_slug") or "").strip()
    if sid and ws:
        with contextlib.suppress(Exception):
            cand = layout.workstream_dir(resolve_bus_root(bus_root), sid, ws)
            if Path(cand).is_dir():
                return str(cand)
    mission = resolve_mission_dir(bus_root, sid) if sid else None
    if mission is not None:
        ws_root = Path(mission) / layout.WORKSTREAMS_DIRNAME
        if ws_root.is_dir():
            try:
                dirs = sorted([p for p in ws_root.iterdir() if p.is_dir()], key=lambda p: p.name)
            except OSError:
                dirs = []
            if ws:
                for d in dirs:
                    if d.name.lower() == layout.ws_slug_of(ws):
                        return str(d)
            if dirs:
                return str(dirs[0])
    return ""


# ── handover read/write ──────────────────────────────────────────────────────
def handover_dead_ends(entry_text: Any) -> list[str]:
    return _section_lines(entry_text, ("ruled-out dead ends", "ruled out dead ends", "dead ends"))


def accumulate_dead_ends(entries: Any) -> list[str]:
    out: list[str] = []
    for entry in entries or []:
        for item in handover_dead_ends(entry):
            if item not in out:
                out.append(item)
    return out


def read_latest_handover_entry(target: Any) -> str:
    with contextlib.suppress(Exception):
        entries = fold_up.read_handover(target).get("entries") or []
        if entries:
            return str(entries[-1])
    return ""


def _resolve_brain_dir_for_write(
    *,
    target: Any = None,
    project_root: Any = None,
    brain_dir: Any = None,
) -> Path | None:
    if brain_dir is not None and str(brain_dir).strip():
        bd = Path(str(brain_dir)).expanduser()
        with contextlib.suppress(OSError):
            bd.mkdir(parents=True, exist_ok=True)
        return bd
    root_raw = str(project_root or "").strip()
    if not root_raw and target is not None:
        root_raw = str(target).strip()
    if root_raw:
        root = Path(root_raw).expanduser()
        if (
            root.name.lower() == layout.BRAIN_DIRNAME
            or (root.name.lower() == layout.SWARM_DIRNAME and (root / layout.BRAIN_DIRNAME).is_dir())
            or layout._is_external_state_dir(root)
        ):
            bd = layout.resolve_brain_dir(root)
            with contextlib.suppress(OSError):
                bd.mkdir(parents=True, exist_ok=True)
            return bd
        if not root.is_dir():
            return None
        info = layout.ensure_project_brain(root)
        if info.get("ok") and info.get("brain_dir"):
            return Path(info["brain_dir"])
        return layout.resolve_brain_dir(root)
    return None


def _peek_existing_brain_dir(
    *,
    target: Any = None,
    project_root: Any = None,
    brain_dir: Any = None,
) -> Path | None:
    """Pure resolver (never creates directories) used before committing handover writes."""
    if brain_dir is not None and str(brain_dir).strip():
        bd = Path(str(brain_dir)).expanduser()
        return bd if bd.is_dir() else None
    root_raw = str(project_root or target or "").strip()
    if not root_raw:
        return None
    root = Path(root_raw).expanduser()
    if root.name.lower() == layout.BRAIN_DIRNAME:
        return root if root.is_dir() else None
    if layout._is_external_state_dir(root):
        bd = root / layout.BRAIN_DIRNAME
        return bd if bd.is_dir() else None
    bd = layout.resolve_brain_dir(root)
    return bd if bd.is_dir() else None


def _render_handover_entry(
    *,
    event: str,
    scope_id: Any,
    iso: str,
    summary: str,
    completed: Any,
    state: Any,
    dead_ends: Any,
    next_priority: Any,
    findings: Any,
    pending_ledger: list[str],
    deliverable_root: str = "",
) -> str:
    summary_clean = str(summary or "").strip()
    if _is_placeholder_line(summary_clean):
        summary_clean = ""
    completed_lines = _substantive_lines(completed, boilerplate_check=True)
    if pending_ledger:
        completed_lines = _dedupe(completed_lines + ["Pending ledger: " + "; ".join(pending_ledger)])
    state_lines = _substantive_lines(state, boilerplate_check=True)
    dead_lines = _substantive_lines(dead_ends, boilerplate_check=True)
    next_lines = _substantive_lines(next_priority, boilerplate_check=True)
    finding_lines = _substantive_lines(findings, boilerplate_check=True)
    if not (summary_clean or completed_lines or state_lines or dead_lines or next_lines or finding_lines):
        return ""
    event_label = str(event or "shift_end").strip() or "shift_end"
    scope_txt = f" — scope {scope_id}" if str(scope_id or "").strip() else ""
    sections = [f"## Handover — {iso} — {event_label}{scope_txt}"]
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


def _sync_ledger_for_handover(
    bd: Path,
    *,
    scope_id: str,
    ledger_items: Any = None,
    verified_items: Any = None,
    verified_by: str = "",
) -> dict[str, Any]:
    """Optional real ledger upsert/flip wired into handover transitions (fail-safe)."""
    stats: dict[str, Any] = {"upserted": [], "flipped": [], "errors": []}
    if ledger_items:
        try:
            real_items = [
                it
                for it in (ledger_items if isinstance(ledger_items, (list, tuple)) else [ledger_items])
                if isinstance(it, dict)
                and str(it.get("id") or "").strip()
                and str(it.get("requirement") or "").strip()
                and not layout.is_placeholder_text(it.get("requirement"))
            ]
            if real_items:
                ledger.upsert_ledger_items(bd, real_items)
                stats["upserted"] = [str(it["id"]).strip() for it in real_items]
        except Exception as exc:
            stats["errors"].append(f"upsert: {exc}")
    if verified_items:
        try:
            items = verified_items if isinstance(verified_items, (list, tuple)) else [verified_items]
            for raw in items:
                if isinstance(raw, dict):
                    vid = str(raw.get("id") or raw.get("item_id") or "").strip()
                    vby = str(raw.get("verified_by") or verified_by or scope_id or "").strip()
                    vref = raw.get("evidence_ref")
                else:
                    vid = str(raw or "").strip()
                    vby = str(verified_by or scope_id or "").strip()
                    vref = None
                if not vid or not vby or layout.is_placeholder_text(vby):
                    continue
                flipped = ledger.flip_ledger_items(
                    bd, [vid], verified_by=vby, evidence_ref=vref, passes=True, strict=False
                )
                stats["flipped"].extend(str(it["id"]) for it in flipped)
        except Exception as exc:
            stats["errors"].append(f"flip: {exc}")
    return stats


def _has_real_ledger_items(ledger_items: Any) -> bool:
    if not ledger_items:
        return False
    seq = ledger_items if isinstance(ledger_items, (list, tuple)) else [ledger_items]
    for it in seq:
        if (
            isinstance(it, dict)
            and str(it.get("id") or "").strip()
            and str(it.get("requirement") or "").strip()
            and not layout.is_placeholder_text(it.get("requirement"))
        ):
            return True
    return False


def _has_real_verified_items(verified_items: Any, *, scope_id: str, verified_by: str) -> bool:
    if not verified_items:
        return False
    seq = verified_items if isinstance(verified_items, (list, tuple)) else [verified_items]
    for raw in seq:
        if isinstance(raw, dict):
            vid = str(raw.get("id") or raw.get("item_id") or "").strip()
            vby = str(raw.get("verified_by") or verified_by or scope_id or "").strip()
        else:
            vid = str(raw or "").strip()
            vby = str(verified_by or scope_id or "").strip()
        if vid and vby and not layout.is_placeholder_text(vby):
            return True
    return False


def write_handover_entry(
    target: Any = None,
    *,
    project_root: Any = None,
    brain_dir: Any = None,
    event: str = "shift_end",
    scope_id: Any = "",
    summary: str = "",
    completed: Any = None,
    state: Any = None,
    dead_ends: Any = None,
    next_priority: Any = "",
    findings: Any = None,
    ledger_items: Any = None,
    verified_items: Any = None,
    verified_by: str = "",
    max_entries: int | None = None,
    dedupe: bool = True,
    ts: float | None = None,
) -> dict[str, Any]:
    """Append one deterministic handover entry to ``.swarm/brain/HANDOVER.md``.

    Zero-placeholder guard: empty, template-only, or generic boilerplate handovers
    are skipped cleanly without creating directories or polluting ``HANDOVER.md``.
    """
    sid = str(scope_id or "").strip()
    if sid and sid.lower() in layout.INVALID_SCOPE_IDS:
        return {"ok": False, "skipped": True, "reason": "invalid scope_id", "scope_id": sid}
    ev = str(event or "shift_end").strip() or "shift_end"

    # Pre-check substantive content BEFORE touching the filesystem so placeholder calls
    # never stamp empty ``.swarm/brain`` directories.
    summary_clean = str(summary or "").strip()
    if _is_placeholder_line(summary_clean):
        summary_clean = ""
    completed_clean = _substantive_lines(completed, boilerplate_check=True)
    raw_state_clean = _substantive_lines(state, boilerplate_check=True)
    state_meaningful = [line for line in raw_state_clean if not _GENERIC_STATE_RE.match(line)]
    dead_clean = _substantive_lines(dead_ends, boilerplate_check=True)
    next_clean = _substantive_lines(next_priority, boilerplate_check=True)
    findings_clean = _substantive_lines(findings, boilerplate_check=True)

    existing_bd = _peek_existing_brain_dir(target=target, project_root=project_root, brain_dir=brain_dir)
    pending_lines: list[str] = []
    if existing_bd is not None:
        with contextlib.suppress(Exception):
            for it in ledger.pending_items(existing_bd):
                item_id = str(it.get("id") or "").strip()
                req = str(it.get("requirement") or "").strip()
                if (item_id or req) and not layout.is_placeholder_text(req or item_id):
                    pending_lines.append(f"{item_id} — {req}".strip(" —"))

    has_ledger_mutations = _has_real_ledger_items(ledger_items) or _has_real_verified_items(
        verified_items, scope_id=sid, verified_by=verified_by
    )
    has_substance = bool(
        summary_clean
        or completed_clean
        or state_meaningful
        or dead_clean
        or next_clean
        or findings_clean
        or has_ledger_mutations
    )
    if not has_substance:
        return {
            "ok": True,
            "skipped": True,
            "reason": "empty_or_placeholder_handover",
            "event": ev,
            "scope_id": sid,
        }

    bd = _resolve_brain_dir_for_write(target=target, project_root=project_root, brain_dir=brain_dir)
    if bd is None:
        return {"ok": False, "error": "no project_root/brain_dir for handover"}

    ledger_stats = _sync_ledger_for_handover(
        bd,
        scope_id=sid,
        ledger_items=ledger_items,
        verified_items=verified_items,
        verified_by=verified_by,
    )
    if has_ledger_mutations:
        pending_lines = []
        with contextlib.suppress(Exception):
            for it in ledger.pending_items(bd):
                item_id = str(it.get("id") or "").strip()
                req = str(it.get("requirement") or "").strip()
                if (item_id or req) and not layout.is_placeholder_text(req or item_id):
                    pending_lines.append(f"{item_id} — {req}".strip(" —"))
        if ledger_stats.get("flipped"):
            completed_clean = _dedupe(
                completed_clean + [f"Verified ledger: {', '.join(ledger_stats['flipped'])}"]
            )

    if dedupe:
        with contextlib.suppress(Exception):
            ho = fold_up.read_handover(bd)
            entries = ho.get("entries") or []
            if entries and ev == "scope_close" and sid and f"scope {sid}" in str(entries[-1]):
                return {
                    "ok": True,
                    "skipped": True,
                    "path": ho.get("path"),
                    "reason": "duplicate scope_close",
                    "ledger": ledger_stats,
                }
    iso = layout.now_iso(ts)
    entry_text = _render_handover_entry(
        event=ev,
        scope_id=sid,
        iso=iso,
        summary=summary_clean,
        completed=completed_clean,
        state=raw_state_clean if (summary_clean or completed_clean or dead_clean or next_clean or findings_clean or pending_lines) else state_meaningful,
        dead_ends=dead_clean,
        next_priority=next_clean,
        findings=findings_clean,
        pending_ledger=pending_lines[:8],
    )
    if not entry_text:
        return {
            "ok": True,
            "skipped": True,
            "reason": "empty_or_placeholder_handover",
            "event": ev,
            "scope_id": sid,
            "ledger": ledger_stats,
        }
    max_n = int(max_entries) if max_entries is not None else int(recitation.get_handover_max_entries())
    res = fold_up.append_handover(bd, entry_text, max_entries=max_n, ts=ts)
    out = dict(res) if isinstance(res, dict) else {"ok": bool(res)}
    out["event"] = ev
    out["scope_id"] = sid
    out["entry"] = entry_text
    if has_ledger_mutations:
        out["ledger"] = ledger_stats
    return out


_HANDOVER_META_RE = re.compile(r"<!--\s*hermes-swarm:meta\s+(\{.*?\})\s*-->", re.DOTALL)


def _parse_handover_meta(entry: str) -> dict[str, str]:
    m = _HANDOVER_META_RE.search(str(entry or ""))
    if not m:
        return {}
    try:
        raw = json.loads(m.group(1))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if v is not None and str(v).strip()}


def shift_start_packet(
    target: Any = None,
    *,
    project_root: Any = None,
    brain_dir: Any = None,
    deliverable_root: Any = None,
    scope_id: str = "",
    user_message: str = "",
    max_chars: int = 2200,
) -> str:
    """Build the Shift-Start Orientation Packet (empty when no matching brain ledger exists)."""
    raw_root = str(project_root or target or "").strip()
    target_droot = str(deliverable_root or "").strip()
    if not target_droot and raw_root and user_message:
        resolved_sub = layout.resolve_deliverable_root(raw_root, goal=user_message, allow_missing=True)
        if resolved_sub and _path_key(Path(resolved_sub)) != _path_key(Path(raw_root)):
            target_droot = resolved_sub
    if not target_droot:
        target_droot = raw_root
    is_cross_subfolder_lookup = bool(
        raw_root
        and target_droot
        and _path_key(Path(target_droot)) != _path_key(Path(raw_root))
    )
    bd: Path | None = None
    if brain_dir is not None and str(brain_dir).strip():
        bd = Path(str(brain_dir)).expanduser()
    else:
        if target_droot:
            p = Path(target_droot).expanduser()
            if p.name.lower() == layout.BRAIN_DIRNAME:
                bd = p
            elif layout._is_external_state_dir(p):
                bd = p / layout.BRAIN_DIRNAME
            else:
                bd = layout.resolve_brain_dir(p)
        # If the caller explicitly targets a child deliverable subfolder that has no own brain yet,
        # NEVER fall back to a parent folder's unrelated handover.
        if is_cross_subfolder_lookup and (bd is None or not (bd / layout.LEDGER_FILENAME).is_file()):
            return ""
    if bd is None or not (bd / layout.LEDGER_FILENAME).is_file():
        return ""
    ho = fold_up.read_handover(bd)
    raw_entries = [str(e) for e in (ho.get("entries") or [])]
    norm_target = _path_key(Path(target_droot)) if target_droot else ""
    req_scope = str(scope_id or "").strip()
    entries: list[str] = []
    rejected_for_mismatch = 0
    for ent in raw_entries:
        meta = _parse_handover_meta(ent)
        ent_droot = str(meta.get("deliverable_root") or "").strip()
        ent_scope = str(meta.get("scope_id") or "").strip()
        if ent_droot and norm_target and _path_key(Path(ent_droot)) != norm_target:
            rejected_for_mismatch += 1
            continue
        if req_scope and ent_scope and ent_scope != req_scope:
            rejected_for_mismatch += 1
            continue
        entries.append(ent)
    # If all handover entries belong to a different deliverable_root / scope, refuse to leak
    # sibling North Star or pending ledger items from that unrelated project.
    if raw_entries and not entries and rejected_for_mismatch == len(raw_entries):
        return ""
    north_txt = layout.read_text(bd / layout.NORTH_STAR_FILENAME, "")
    milestone = ""
    for name in ("current milestone horizon", "vision"):
        vals = _section_lines(north_txt, (name,))
        if vals:
            milestone = _flat(vals[0], 180)
            break
    if not milestone:
        for line in north_txt.splitlines():
            s = line.strip()
            if (
                s
                and not s.startswith(("#", "<!--", "Primary session:", "Domain:", "Deliverable root:", "Scope:"))
                and not _is_placeholder_line(s)
            ):
                milestone = _flat(s, 180)
                break
    latest_summary = ""
    next_txt = ""
    for candidate in reversed(entries):
        sum_lines = _section_lines(candidate, ("summary",))
        if sum_lines:
            latest_summary = _flat(sum_lines[0], 420)
        next_lines = _section_lines(candidate, ("exact next priority", "next priority"))
        if next_lines:
            next_txt = _flat("; ".join(next_lines[:2]), 240)
        if latest_summary or next_txt:
            break
    pending_parts: list[str] = []
    with contextlib.suppress(Exception):
        for it in ledger.pending_items(bd):
            item_id = str(it.get("id") or "").strip()
            raw_req = str(it.get("requirement") or "").strip()
            if layout.is_placeholder_text(raw_req):
                raw_req = ""
            req = _flat(raw_req, 100)
            if item_id and req:
                pending_parts.append(f"{item_id} — {req}")
            elif req:
                pending_parts.append(req)
    dead = [d for d in accumulate_dead_ends(entries) if not _is_placeholder_line(d)]
    with contextlib.suppress(Exception):
        domains_root = bd / layout.DOMAINS_DIRNAME
        if domains_root.is_dir():
            for brief in sorted(domains_root.glob(f"*/{layout.BRIEF_FILENAME}")):
                for item in _section_lines(
                    layout.read_text(brief, ""),
                    ("ruled-out dead ends", "ruled out dead ends", "dead ends"),
                ):
                    if item not in dead and not _is_placeholder_line(item):
                        dead.append(item)
    # Zero-placeholder guard: never emit a fake [SHIFT-START ORIENTATION] banner when
    # the project brain has only empty/template files (e.g., empty ledger.json).
    body_parts: list[str] = []
    if milestone and not _is_placeholder_line(milestone):
        body_parts.append(f"North Star: {milestone}")
    if latest_summary and not _is_placeholder_line(latest_summary):
        body_parts.append("Latest handover: " + latest_summary)
    if pending_parts:
        body_parts.append("Next unverified ledger items: " + "; ".join(pending_parts[:8]))
    if dead:
        body_parts.append("Ruled-Out Dead Ends: " + "; ".join(_flat(d, 110) for d in dead[:8]))
    if next_txt and not _is_placeholder_line(next_txt):
        body_parts.append("Exact next priority: " + next_txt)
    if not body_parts:
        return ""
    parts = ["[SHIFT-START ORIENTATION — durable project brain]", *body_parts]
    if latest_summary or pending_parts:
        parts.append("Continue from this handover; verify ledger acceptance checks before flipping passes.")
    text = "\n".join(parts)
    if len(text) > max_chars:
        # Preserve the header + dead ends; trim the handover body first.
        keep_dead = "Ruled-Out Dead Ends: " + "; ".join(_flat(d, 110) for d in dead[:6]) if dead else ""
        head = "\n".join(parts[:2])
        tail_bits = [p for p in parts if p.startswith(("Next unverified", "Exact next priority", "Continue from"))]
        out = "\n".join(x for x in [head, *tail_bits, keep_dead] if x)
        text = out[:max_chars] if len(out) > max_chars else out
    return text


def _path_key(path: Path) -> str:
    try:
        return os.path.normcase(os.path.realpath(str(path)))
    except OSError:
        return os.path.normcase(str(path))


def shift_start_packet_for_session(
    session_id: str,
    *,
    project_root: Any = "",
    brain_dir: Any = "",
    deliverable_root: Any = "",
    scope_id: str = "",
    user_message: str = "",
    is_subagent: bool = False,
) -> str:
    """Return the shift-start packet once per (session, brain-dir)."""
    if is_subagent:
        return ""
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    text = shift_start_packet(
        project_root=project_root,
        brain_dir=brain_dir,
        deliverable_root=deliverable_root,
        scope_id=scope_id,
        user_message=user_message,
    )
    if not text:
        return ""
    with _SHIFT_LOCK:
        now = time.time()
        key = f"{sid}|{_path_key(Path(str(deliverable_root or project_root or brain_dir or '.')))}"
        if key in _SHIFT_SEEN:
            return ""
        _SHIFT_SEEN[key] = now
        _SHIFT_SEEN.move_to_end(key)
        while len(_SHIFT_SEEN) > _MAX_SEEN:
            _SHIFT_SEEN.popitem(last=False)
    return text


def mark_event_once(key: str) -> bool:
    """True the first time *key* is marked (used to avoid duplicate pause/wrap handovers)."""
    k = str(key or "").strip()
    if not k:
        return False
    with _SHIFT_LOCK:
        if k in _EVENT_SEEN:
            return False
        _EVENT_SEEN[k] = time.time()
        _EVENT_SEEN.move_to_end(k)
        while len(_EVENT_SEEN) > _MAX_SEEN:
            _EVENT_SEEN.popitem(last=False)
    return True


# ── early-victory checklist gate ─────────────────────────────────────────────
def _explicit_partial_or_blocker(args: Any, summary: str) -> bool:
    d = args if isinstance(args, dict) else {}
    for key in ("partial", "blocker", "blocked", "blockers", "partial_reason", "blocking_reason", "incomplete"):
        val = d.get(key)
        if val is True:
            return True
        if isinstance(val, str) and val.strip():
            return True
        if isinstance(val, (list, tuple)) and any(str(x).strip() for x in val):
            return True
    return bool(_PARTIAL_RE.search(str(summary or "")))


def check_checklist_gate(
    *,
    checklist: Any = None,
    lease_dir: Any = "",
    step_pkt: Any = None,
    bus_root: Any = None,
    scope_id: Any = "",
    step_id: Any = 0,
    role: Any = "",
    summary: str = "",
    args: Any = None,
    auto_seed_tokens: Any = None,
) -> dict[str, Any]:
    """Worker early-victory guard for ``hive_submit(done)``."""
    ldir = str(lease_dir or "").strip()
    if not ldir and not checklist:
        ldir = resolve_lease_dir(
            step_pkt=step_pkt, bus_root=bus_root, scope_id=scope_id, step_id=step_id, role=role
        )
    items: list[dict[str, Any]] = []
    if checklist is not None:
        with contextlib.suppress(Exception):
            items = lease_desk.normalize_checklist(checklist)
    elif ldir:
        with contextlib.suppress(Exception):
            items = lease_desk.read_checklist(ldir)
    if not items:
        return {"ok": True, "checked": False, "lease_dir": ldir}
    # ``create_lease(checklist=None)`` seeds one unchecked objective item (`item == lane
    # name/step name, proof == ""`). That placeholder is not an explicit deliverable
    # checklist, so it never falsely blocks a legacy single-item lane.
    if len(items) == 1 and not items[0].get("done") and not str(items[0].get("proof") or "").strip():
        seed_tokens = {
            str(t).strip().lower()
            for t in (auto_seed_tokens or [])
            if str(t or "").strip()
        }
        only_item = str(items[0].get("item") or "").strip().lower()
        if seed_tokens and only_item in seed_tokens:
            return {"ok": True, "checked": True, "auto_seeded": True, "lease_dir": ldir, "unfinished": []}
    unfinished = [it for it in items if not it.get("done")]
    if not unfinished:
        return {"ok": True, "checked": True, "lease_dir": ldir, "unfinished": []}
    if _explicit_partial_or_blocker(args, summary):
        return {
            "ok": True,
            "checked": True,
            "explicit_explanation": True,
            "lease_dir": ldir,
            "unfinished": [str(it.get("item") or "") for it in unfinished],
        }
    first = str(unfinished[0].get("item") or "").strip() or "(unnamed checklist item)"
    names = [str(it.get("item") or "").strip() for it in unfinished if str(it.get("item") or "").strip()]
    checklist_path = str(Path(ldir) / layout.CHECKLIST_FILENAME) if ldir else "CHECKLIST.json"
    fix_example = (
        f"Update {checklist_path}: set done=true with a proof for '{first}' "
        f'(e.g. {{"item": "{first}", "done": true, "proof": "pytest -q"}}), or resubmit '
        "hive_submit(outcome='done', partial=True) / blocker='what is still blocking you'."
    )
    message = (
        f"Early-victory gate: CHECKLIST.json still has {len(unfinished)} unfinished item(s), "
        f"starting with '{first}'. Complete and mark it done with proof before hive_submit(done), "
        "or include an explicit blocker/partial explanation."
    )
    return {
        "ok": False,
        "checked": True,
        "error_code": "checklist_incomplete",
        "lease_dir": ldir,
        "unfinished": names,
        "first_unfinished": first,
        "checklist": items,
        "fix_example": fix_example,
        "message": message,
    }


__all__ = [
    "accumulate_dead_ends",
    "check_checklist_gate",
    "handover_dead_ends",
    "mark_event_once",
    "read_latest_handover_entry",
    "reset_state",
    "resolve_bus_root",
    "resolve_lease_dir",
    "resolve_mission_dir",
    "resolve_project_root",
    "resolve_workstream_dir",
    "shift_start_packet",
    "shift_start_packet_for_session",
    "step_packet",
    "write_handover_entry",
]

"""Wave 28.16 — ``@cartographer``: project-wise structural map & landmine keeper.

``@cartographer`` wakes only on structural diffs or undocumented repo/SSH traps
and updates the project wiki:

* ``.swarm/wiki/MAP.md`` — structural file map,
* ``.swarm/wiki/LANDMINES.md`` — undocumented traps / SSH gotchas,
* ``.swarm/brain/domains/<domain>/BRIEF.md`` — per-domain brief.

A clean scope close (no structural delta, no trap, no pending domain update)
produces no proposal and zero tokens. Every write is a ``@warden``-reviewed
canary mutation with a ``before_snapshot``; this module is also the
``_stewards.cartographer.on_scope_close`` hook the brain lifecycle looks up.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from . import canary_ledger, warden
except ImportError:  # pragma: no cover - flat fallback
    import canary_ledger  # type: ignore
    import warden  # type: ignore

MAP_TARGET = ".swarm/wiki/MAP.md"
LANDMINES_TARGET = ".swarm/wiki/LANDMINES.md"
STRUCTURE_HEADING = "## Structure"
LANDMINE_HEADING = "## Landmines"
DOMAIN_FACTS_HEADING = "## Facts"


def _slug(value: Any, default: str = "general") -> str:
    raw = re.sub(r"[^a-z0-9._-]+", "-", str(value or "").strip().lower()).strip("-._")
    return raw[:64] or default


def domain_brief_target(domain: Any) -> str:
    return f".swarm/brain/domains/{_slug(domain)}/BRIEF.md"


def _project_root(event: Mapping[str, Any], project_root: Any) -> str:
    raw = project_root or event.get("project_root") or event.get("root") or ""
    if not raw:
        return ""
    return str(Path(os.fspath(raw)).expanduser().resolve())


def _read_existing(project_root: Any, rel_path: str) -> str:
    if not project_root:
        return ""
    try:
        path = Path(project_root) / rel_path
        return path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError:
        return ""


def _merge_bullets(existing: str, heading: str, bullets: list[str]) -> tuple[str, list[str]]:
    """Append unique *bullets* under H2 *heading*, preserving the rest of the file."""
    clean = [str(b).strip() for b in bullets if str(b or "").strip()]
    if not clean:
        return existing, []
    current = str(existing or "")
    existing_lines = {ln.strip() for ln in current.splitlines()}
    pending = [b for b in dict.fromkeys(clean) if b not in existing_lines]
    if not pending:
        return current, []
    if not current.strip():
        text = f"# {heading.lstrip('# ')}\n\n{heading}\n\n" + "\n".join(pending) + "\n"
        return text, pending
    lines = current.splitlines()
    start = None
    for idx, ln in enumerate(lines):
        if ln.strip() == heading:
            start = idx
            break
    if start is None:
        base = current.rstrip("\n")
        text = f"{base}\n\n{heading}\n\n" + "\n".join(pending) + "\n"
        return text, pending
    end = len(lines)
    for idx in range(start + 1, len(lines)):
        stripped = lines[idx].strip()
        if stripped.startswith("## ") and not stripped.startswith("### "):
            end = idx
            break
    section = lines[start:end]
    while section and not section[-1].strip():
        section.pop()
    section.extend(pending)
    if end < len(lines):
        section.append("")
    new_lines = lines[:start] + section + lines[end:]
    text = "\n".join(new_lines) + "\n"
    return text, pending


def _normalize_changes(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if isinstance(raw, Mapping):
        for path, kind in raw.items():
            out.append({"path": str(path), "kind": str(kind or "changed")})
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            if isinstance(item, Mapping):
                path = item.get("path") or item.get("file") or item.get("name")
                if path:
                    out.append({"path": str(path), "kind": str(item.get("change") or item.get("kind") or item.get("status") or "changed")})
            elif item is not None and str(item).strip():
                out.append({"path": str(item).strip(), "kind": "changed"})
    elif isinstance(raw, str) and raw.strip():
        out.append({"path": raw.strip(), "kind": "changed"})
    seen: set[tuple[str, str]] = set()
    for item in out:
        key = (item["path"], item["kind"])
        if key in seen:
            continue
        seen.add(key)
    return out


def _normalize_traps(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if isinstance(raw, Mapping):
        raw = [raw]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        return []
    for item in raw:
        if isinstance(item, Mapping):
            trap = str(item.get("trap") or item.get("description") or item.get("landmine") or item.get("name") or "").strip()
            if not trap:
                continue
            out.append(
                {
                    "trap": trap,
                    "fix": str(item.get("fix") or item.get("avoid") or item.get("resolution") or item.get("workaround") or "").strip(),
                    "why": str(item.get("why") or item.get("detail") or item.get("evidence") or "").strip(),
                    "host": str(item.get("ssh_host") or item.get("host") or "").strip(),
                    "path": str(item.get("path") or "").strip(),
                }
            )
        elif item is not None and str(item).strip():
            out.append({"trap": str(item).strip(), "fix": "", "why": "", "host": "", "path": ""})
    return out


def _trap_line(trap: Mapping[str, str]) -> str:
    parts = [f"- **{trap.get('trap', '').strip()}**"]
    extras: list[str] = []
    if trap.get("why"):
        extras.append(str(trap["why"]))
    if trap.get("fix"):
        extras.append(f"Fix: {trap['fix']}")
    if trap.get("host"):
        extras.append(f"host `{trap['host']}`")
    if trap.get("path"):
        extras.append(f"`{trap['path']}`")
    if extras:
        parts.append(" — " + "; ".join(extras))
    return "".join(parts)


def extract_structural(event: Mapping[str, Any] | None) -> dict[str, Any]:
    """Pull structural changes, traps and domain facts out of a close event."""
    ev = event if isinstance(event, Mapping) else {}
    result = ev.get("result") if isinstance(ev.get("result"), Mapping) else {}
    merged = dict(ev)
    for key, val in result.items():
        if key not in merged or merged[key] in (None, "", [], {}):
            merged[key] = val

    changes_raw: Any = []
    for key in ("structural_diff", "changed_paths", "files_changed", "file_changes"):
        val = merged.get(key)
        if val:
            changes_raw = val
            if key == "structural_diff" and isinstance(val, Mapping):
                # Accept {"changed_paths": [...], "landmines": [...]} style payloads.
                if not val.get("path") and any(k in val for k in ("changed_paths", "files_changed", "file_changes")):
                    changes_raw = val.get("changed_paths") or val.get("files_changed") or val.get("file_changes") or []
                    if not merged.get("undocumented_traps") and val.get("undocumented_traps"):
                        merged["undocumented_traps"] = val.get("undocumented_traps")
            break
    changes = _normalize_changes(changes_raw)

    traps_raw: Any = []
    for key in ("undocumented_traps", "landmines", "ssh_traps", "traps", "structural_diff"):
        val = merged.get(key)
        if isinstance(val, Mapping) and not val.get("trap") and val.get("landmines"):
            val = val.get("landmines")
        if val and key != "structural_diff":
            traps_raw = val
            break
    traps = _normalize_traps(traps_raw)

    domain_facts: dict[str, list[str]] = {}
    raw_df = merged.get("domain_facts")
    if isinstance(raw_df, Mapping):
        for domain, facts in raw_df.items():
            raw_items = facts if isinstance(facts, (list, tuple, set)) else [facts]
            facts_list: list[Any] = []
            for f in raw_items:
                if isinstance(f, Mapping):
                    if any(str(f.get(k) or "").strip() for k in ("fact", "text", "requirement", "truth", "acceptance_check", "check")):
                        facts_list.append(dict(f))
                elif f is not None and str(f).strip():
                    facts_list.append(str(f).strip())
            if facts_list:
                domain_facts[_slug(domain)] = facts_list
    elif isinstance(raw_df, (list, tuple)):
        for item in raw_df:
            if isinstance(item, Mapping) and item.get("domain"):
                fact = str(item.get("fact") or item.get("text") or item.get("requirement") or "").strip()
                if fact:
                    domain_facts.setdefault(_slug(item["domain"]), []).append(fact)
    # Domain names are context for a *structural* close, not a wake signal by themselves:
    # a clean scope with verified domains must not keep rewriting briefs.
    if changes or traps:
        for key in ("domains", "domains_updated", "pending_cartographer"):
            val = merged.get(key)
            if isinstance(val, (list, tuple, set)):
                for domain in val:
                    slug = _slug(domain)
                    if slug:
                        scope_bits = str(merged.get("scope_id") or "").strip()
                        domain_facts.setdefault(slug, []).append(
                            f"Structural change verified{f' in scope {scope_bits}' if scope_bits else ''}."
                        )
    return {"changes": changes, "traps": traps, "domain_facts": domain_facts}


def update_map_report(existing: Any, changes: Any) -> dict[str, Any]:
    items = _normalize_changes(changes)
    bullets = [f"- `{it['path']}` ({it['kind']})" for it in items]
    text, added = _merge_bullets(str(existing or ""), STRUCTURE_HEADING, bullets)
    return {"ok": True, "text": text, "changed": bool(added), "added": added}


def update_map(existing: Any, changes: Any) -> str:
    """Return ``MAP.md`` text with *changes* recorded under ``## Structure``."""
    return str(update_map_report(existing, changes)["text"])


def update_landmines_report(existing: Any, traps: Any) -> dict[str, Any]:
    items = _normalize_traps(traps)
    bullets = [_trap_line(t) for t in items]
    text, added = _merge_bullets(str(existing or ""), LANDMINE_HEADING, bullets)
    return {"ok": True, "text": text, "changed": bool(added), "added": added}


def update_landmines(existing: Any, traps: Any) -> str:
    """Return ``LANDMINES.md`` text with *traps* recorded under ``## Landmines``."""
    return str(update_landmines_report(existing, traps)["text"])


def _domain_bullet(fact: Any, scope_id: str = "") -> str:
    if isinstance(fact, Mapping):
        text = str(fact.get("fact") or fact.get("text") or fact.get("requirement") or fact.get("truth") or "").strip()
        check = str(fact.get("acceptance_check") or fact.get("check") or "").strip()
        if check:
            return f"- {text} (check: `{check}`)" if text else f"- check: `{check}`"
        return f"- {text}" if text else ""
    text = str(fact or "").strip()
    return f"- {text}" if text else ""


def update_domain_brief_report(existing: Any, domain: Any, facts: Any, *, scope_id: str = "") -> dict[str, Any]:
    current = str(existing or "")
    if not current.strip():
        current = f"# {str(domain or 'general').strip().title()} Brief\n"
    if isinstance(facts, (str, Mapping)):
        facts = [facts]
    bullets = [_domain_bullet(f, scope_id) for f in (facts if isinstance(facts, (list, tuple, set)) else [])]
    bullets = [b for b in bullets if b]
    text, added = _merge_bullets(current, DOMAIN_FACTS_HEADING, bullets)
    return {"ok": True, "text": text, "changed": bool(added), "added": added}


def update_domain_brief(existing: Any, domain: Any, facts: Any) -> str:
    """Return ``BRIEF.md`` text with *facts* recorded under ``## Facts``."""
    return str(update_domain_brief_report(existing, domain, facts)["text"])


def _proposal(target: str, content: str, existing: str, *, summary: str, metadata: dict[str, Any], scope_id: str = "") -> dict[str, Any]:
    return {
        "steward": "cartographer",
        "kind": "edit",
        "target_path": target,
        "content": content,
        "summary": summary,
        "trust_tier": "workspace",
        "source": "steward:cartographer",
        "tainted": False,
        "current_content": existing,
        "metadata": {**metadata, "scope_id": scope_id},
    }


def propose(event: Mapping[str, Any] | None, project_root: Any = None) -> list[dict[str, Any]]:
    """Build wiki/brief proposals for the structural delta in *event* (may be empty)."""
    ev = event if isinstance(event, Mapping) else {}
    root = _project_root(ev, project_root)
    scope_id = str(ev.get("scope_id") or "")
    found = extract_structural(ev)
    proposals: list[dict[str, Any]] = []
    if found["changes"]:
        existing = _read_existing(root, MAP_TARGET)
        report = update_map_report(existing, found["changes"])
        if report["changed"]:
            proposals.append(
                _proposal(
                    MAP_TARGET,
                    report["text"],
                    existing,
                    summary=f"update MAP.md with {len(found['changes'])} structural change(s)",
                    metadata={"kind": "map", "changes": found["changes"], "added": report["added"]},
                    scope_id=scope_id,
                )
            )
    if found["traps"]:
        existing = _read_existing(root, LANDMINES_TARGET)
        report = update_landmines_report(existing, found["traps"])
        if report["changed"]:
            proposals.append(
                _proposal(
                    LANDMINES_TARGET,
                    report["text"],
                    existing,
                    summary=f"record {len(found['traps'])} undocumented trap(s) in LANDMINES.md",
                    metadata={"kind": "landmines", "traps": found["traps"], "added": report["added"]},
                    scope_id=scope_id,
                )
            )
    for domain, facts in found["domain_facts"].items():
        target = domain_brief_target(domain)
        existing = _read_existing(root, target)
        report = update_domain_brief_report(existing, domain, facts, scope_id=scope_id)
        if report["changed"]:
            proposals.append(
                _proposal(
                    target,
                    report["text"],
                    existing,
                    summary=f"update {domain} domain brief",
                    metadata={"kind": "domain_brief", "domain": domain, "facts": facts, "added": report["added"]},
                    scope_id=scope_id,
                )
            )
    return proposals


def run(event: Mapping[str, Any] | None = None, project_root: Any = None, *, ctx: Any = None, config: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    """Steward handler: propose MAP/LANDMINES/domain-brief edits for structural deltas."""
    ev = event if isinstance(event, Mapping) else {}
    try:
        proposals = propose(ev, project_root)
        return {
            "ok": True,
            "steward": "cartographer",
            "triggered": bool(proposals),
            "proposal": proposals[0] if proposals else None,
            "proposals": proposals,
        }
    except Exception as exc:  # pragma: no cover - fail-safe
        return {"ok": False, "steward": "cartographer", "triggered": False, "proposal": None, "proposals": [], "error": str(exc)}


def cartograph_scope(
    project_root: Any = None,
    *,
    conn: Any = None,
    scope_id: str = "",
    event: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
    mode: Any = None,
    now: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Run ``@cartographer`` for one scope; gate + canary-apply edits when *conn* is given."""
    ev: dict[str, Any] = dict(event) if isinstance(event, Mapping) else {}
    ev.setdefault("scope_id", scope_id)
    for key in ("result", "domains", "verified", "changed_paths", "structural_diff", "undocumented_traps", "landmines", "domain_facts", "domains_updated", "pending_cartographer"):
        if key in kwargs and kwargs[key] is not None:
            ev.setdefault(key, kwargs[key])
    root = _project_root(ev, project_root)
    out = run(ev, root, config=config)
    proposals = list(out.get("proposals") or [])
    if not proposals:
        return {"ok": True, "triggered": False, "proposals": [], "applied": [], "rejected": [], "written": []}
    resolved_mode = warden.resolve_rsi_mode(mode, config=config)
    applied: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    written: list[str] = []
    if resolved_mode == "off":
        return {"ok": True, "triggered": True, "mode": "off", "proposals": proposals, "applied": [], "rejected": [], "written": []}
    for prop in proposals:
        gate = warden.review(prop, project_root=root, config=config, mode=resolved_mode)
        if not gate.get("allowed"):
            rejected.append({"target_path": prop.get("target_path"), "reasons": gate.get("reasons", [])})
            if conn is not None:
                canary_ledger.record_rejected(
                    conn,
                    project_root=root,
                    scope_id=str(ev.get("scope_id") or ""),
                    steward="cartographer",
                    target_path=str(prop.get("target_path") or ""),
                    proposal=prop,
                    reason=";".join(gate.get("reasons", [])),
                    mode=resolved_mode,
                )
            continue
        canon = gate.get("proposal") or prop
        if conn is None:
            applied.append({"target_path": prop.get("target_path"), "status": "proposed", "gate": gate, "proposal": canon})
            continue
        if resolved_mode == "propose_only":
            res = canary_ledger.record_proposal(
                conn,
                project_root=root,
                scope_id=str(ev.get("scope_id") or ""),
                steward="cartographer",
                target_path=str(prop.get("target_path") or ""),
                content=str(canon.get("content") or ""),
                proposal=canon,
                signature_hash=gate.get("signature_hash", ""),
                now=now,
            )
        else:
            res = canary_ledger.begin_canary(
                conn,
                root,
                scope_id=str(ev.get("scope_id") or ""),
                steward="cartographer",
                target_path=str(prop.get("target_path") or ""),
                content=str(canon.get("content") or ""),
                mode="canary_auto",
                proposal=canon,
                signature_hash=gate.get("signature_hash", ""),
                now=now,
            )
        applied.append({"target_path": prop.get("target_path"), "gate": gate, "ledger": res})
        if res.get("applied"):
            written.append(str(prop.get("target_path")))
    return {
        "ok": True,
        "triggered": True,
        "mode": resolved_mode,
        "proposals": proposals,
        "applied": applied,
        "rejected": rejected,
        "written": written,
    }


def on_scope_close(
    conn: Any = None,
    scope_id: Any = None,
    project_root: Any = None,
    result: Any = None,
    domains: Any = None,
    verified: bool = False,
    ctx: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Brain lifecycle hook: cartograph a closing scope only when something structural changed.

    Called by ``_hooks/lifecycle._brain_invoke_cartographer``; extra keyword
    arguments (``scope``, ``root``, ``project``, ``close_result``...) are absorbed.
    """
    try:
        ev: dict[str, Any] = {}
        if isinstance(result, Mapping):
            ev.update(result)
        if scope_id is not None:
            ev["scope_id"] = str(scope_id)
        if project_root is None and kwargs.get("root") is not None:
            project_root = kwargs.get("root")
        if result is None and isinstance(kwargs.get("close_result"), Mapping):
            ev.update(kwargs["close_result"])
        # Verified domain names give context to a structural close; they never wake cartographer alone.
        if domains and not ev.get("domains"):
            ev["domains"] = list(domains) if isinstance(domains, (list, tuple)) else [domains]
        ev["verified"] = bool(verified)
        return cartograph_scope(project_root, conn=conn, scope_id=str(scope_id or ev.get("scope_id") or ""), event=ev, ctx=ctx)
    except Exception as exc:  # pragma: no cover - hook is fail-safe
        return {"ok": False, "triggered": False, "error": str(exc)}


# Tolerant aliases for the hook lookup / callers.
wake_cartographer = on_scope_close
cartographer_hook = on_scope_close
handle = run

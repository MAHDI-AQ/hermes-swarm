"""Wave 28.16 — ``@coach``: agents-wise fail→fix delta distillation.

``@coach`` wakes only when Attempt-1 failed and Attempt-2 (or a human edit)
fixed it. It distills the delta into a one-line ``[Fail vs. Fix]`` lesson and
proposes it for ``.swarm/roles/<role>.memory.md`` (plus a quarantined
``playbooks.db`` candidate when requested). The next run of that role reads
:func:`guidance_for` / :func:`matched_lessons`, so Run #2 skips the retry the
first run paid for.

The proposal must pass ``@warden`` and the canary ledger; this module never
writes the memory file directly.
"""

from __future__ import annotations

import json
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

LESSON_MARKER = "[Fail vs. Fix]"
MAX_LESSON_CHARS = 300
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{3,}")


def _one_line(text: Any, limit: int = 200) -> str:
    raw = "" if text is None else str(text)
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
    if not lines:
        return ""
    merged = " / ".join(lines[:3])
    merged = re.sub(r"\s+", " ", merged).strip()
    if len(merged) > limit:
        merged = merged[: limit - 1].rstrip() + "…"
    return merged


def _attempt_text(attempt: Any, keys: tuple[str, ...]) -> str:
    if attempt is None:
        return ""
    if isinstance(attempt, str):
        return attempt
    if isinstance(attempt, Mapping):
        for key in keys:
            val = attempt.get(key)
            if val not in (None, ""):
                if isinstance(val, (list, tuple)):
                    return "\n".join(str(v) for v in val)
                if isinstance(val, Mapping):
                    try:
                        return json.dumps(val, ensure_ascii=False, sort_keys=True)
                    except (TypeError, ValueError):
                        return str(val)
                return str(val)
        return ""
    return str(attempt)


def _attempt_int(attempt: Any, *keys: str, default: int = 0) -> int:
    if not isinstance(attempt, Mapping):
        return default
    for key in keys:
        if key in attempt and attempt[key] is not None and not isinstance(attempt[key], bool):
            try:
                return max(0, int(float(attempt[key])))
            except (TypeError, ValueError):
                continue
    return default


def role_slug(role: Any) -> str:
    raw = str(role or "coder").strip().lower().lstrip("@")
    slug = re.sub(r"[^a-z0-9_.-]+", "-", raw).strip("-._")
    return slug or "coder"


def role_memory_target(role: Any) -> str:
    return f".swarm/roles/{role_slug(role)}.memory.md"


def distill_delta(attempt1: Any = None, attempt2: Any = None, *, role: Any = "coder") -> dict[str, Any]:
    """Distill ``Attempt-1 fail`` → ``Attempt-2/human fix`` into a one-line lesson."""
    fail = _one_line(
        _attempt_text(attempt1, ("error", "failure", "fail", "stderr", "failure_summary", "output", "summary", "reason", "result"))
    )
    fix = _one_line(
        _attempt_text(attempt2, ("fix", "diff", "change", "patch", "fix_summary", "output", "summary", "result"))
    )
    if not fail and isinstance(attempt1, Mapping) and attempt1.get("attempt1_failed"):
        fail = _one_line(attempt1.get("attempt1_error") or attempt1.get("attempt1_summary") or "attempt 1 failed")
    if not fail:
        fail = "attempt 1 failed"
    if not fix:
        fix = "attempt 2 / human edit resolved it"
    lesson = f"{LESSON_MARKER} {fail} => {fix}"
    if len(lesson) > MAX_LESSON_CHARS:
        lesson = lesson[: MAX_LESSON_CHARS - 1].rstrip() + "…"
    changed_paths: list[str] = []
    if isinstance(attempt2, Mapping):
        raw_paths = attempt2.get("changed_paths") or attempt2.get("files_changed") or attempt2.get("paths") or []
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        if isinstance(raw_paths, (list, tuple, set)):
            changed_paths = [str(p) for p in raw_paths if str(p).strip()]
    retries_before = _attempt_int(attempt1, "retries", "retry_count", "wasted_turns", "failed_attempts", default=1)
    retries_after = _attempt_int(attempt2, "retries", "retry_count", "wasted_turns", default=0)
    return {
        "ok": True,
        "role": role_slug(role),
        "fail": fail,
        "fix": fix,
        "lesson": lesson,
        "delta": {"fail": fail, "fix": fix, "changed_paths": changed_paths},
        "retries_before": retries_before,
        "retries_after": retries_after,
        "retry_delta": retries_after - retries_before,
    }


def _project_root(event: Mapping[str, Any], project_root: Any) -> str:
    raw = project_root or event.get("project_root") or event.get("root") or ""
    if not raw:
        return ""
    return str(Path(os.fspath(raw)).expanduser().resolve())


def read_memory(project_root: Any, role: Any = "coder") -> str:
    if not project_root:
        return ""
    try:
        root = str(Path(os.fspath(project_root)).expanduser().resolve())
    except (OSError, TypeError, ValueError):
        return ""
    return canary_ledger.read_steward_text(root, role_memory_target(role))


def render_memory(existing: Any, lesson: str, *, role: Any = "coder") -> tuple[str, bool]:
    """Append *lesson* to existing role memory once; returns ``(text, changed)``."""
    current = str(existing or "")
    line = str(lesson or "").strip()
    if not line:
        return current, False
    if not line.startswith(f"- {LESSON_MARKER}") and not line.startswith(LESSON_MARKER):
        line = f"- {line}"
    if not line.startswith("- "):
        line = "- " + line
    existing_lines = [ln.strip() for ln in current.splitlines()]
    if any(ln == line.strip() for ln in existing_lines):
        return current, False
    header = f"# Role memory — {role_slug(role)}"
    if not current.strip():
        text = f"{header}\n\n{line}\n"
    else:
        base = current.rstrip("\n")
        if header not in existing_lines:
            base = f"{header}\n\n{base}"
        text = f"{base}\n{line}\n"
    return text, True


def _extract_delta(event: Mapping[str, Any]) -> dict[str, Any] | None:
    """Pull a fail→fix delta out of a trigger event, or ``None`` when absent."""
    raw = event.get("fail_fix_delta")
    role = event.get("role") or event.get("role_profile") or "coder"
    if isinstance(raw, Mapping) and raw.get("lesson"):
        out = dict(raw)
        out.setdefault("ok", True)
        out.setdefault("role", role_slug(role))
        return out
    if isinstance(raw, str) and raw.strip():
        return {"ok": True, "role": role_slug(role), "lesson": raw.strip(), "fail": raw.strip(), "fix": "", "delta": {"fail": raw.strip(), "fix": ""}}
    a1 = event.get("attempt1", event.get("attempt_1"))
    a2 = event.get("attempt2", event.get("attempt_2"))
    if a1 is not None or a2 is not None:
        if isinstance(a1, Mapping) and a1.get("status") in ("done", "passed", "success"):
            return None
        return distill_delta(a1, a2, role=role)
    if event.get("attempt1_failed") and (event.get("attempt2_fixed") or event.get("human_edit_fix") or event.get("fix") or event.get("attempt2")):
        return distill_delta(
            {"error": event.get("attempt1_error") or event.get("attempt1_summary") or event.get("error") or "attempt 1 failed"},
            {"fix": event.get("attempt2_fix") or event.get("human_edit_fix") or event.get("fix") or "attempt 2 fixed it"},
            role=role,
        )
    return None


def lesson_proposal(project_root: Any, delta: Mapping[str, Any], *, role: Any = None, existing_memory: Any = None) -> dict[str, Any] | None:
    """Build the ``.swarm/roles/<role>.memory.md`` proposal for *delta* (or ``None``)."""
    if not isinstance(delta, Mapping):
        return None
    lesson = str(delta.get("lesson") or "").strip()
    if not lesson:
        return None
    role_name = role or delta.get("role") or "coder"
    current = existing_memory if existing_memory is not None else read_memory(project_root, role_name)
    new_text, changed = render_memory(current, lesson, role=role_name)
    if not changed:
        return None
    if warden.weakening_reasons({"content": lesson, "target_path": role_memory_target(role_name)}):
        return None
    target_rel = role_memory_target(role_name)
    return {
        "steward": "coach",
        "kind": "edit",
        "target_path": target_rel,
        "content": new_text,
        "summary": f"distill {LESSON_MARKER} lesson for {role_slug(role_name)}",
        "trust_tier": "workspace",
        "source": "steward:coach",
        "tainted": False,
        "current_content": str(current or ""),
        "metadata": {
            "origin": "repo_observation",
            "role": role_slug(role_name),
            "lesson": lesson,
            "delta": delta.get("delta") or {"fail": delta.get("fail"), "fix": delta.get("fix")},
            "playbook_candidate": {
                "domain": role_slug(role_name),
                "trigger_pattern": str(delta.get("fail") or lesson)[:120],
                "guidance": lesson,
            },
            "scope_id": str((delta or {}).get("scope_id") or ""),
        },
        "baseline_metrics": dict((delta or {}).get("baseline_metrics") or {}),
    }


def _extract_deltas(event: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Pull all fail→fix deltas out of a trigger event (supports single or batch)."""
    out: list[dict[str, Any]] = []
    batch = event.get("fail_fix_deltas")
    default_role = event.get("role") or event.get("role_profile") or "coder"
    if isinstance(batch, (list, tuple)):
        for item in batch:
            if isinstance(item, Mapping):
                sub = dict(item)
                sub.setdefault("role", sub.get("role") or default_role)
                if sub.get("lesson"):
                    sub.setdefault("ok", True)
                    sub["role"] = role_slug(sub.get("role"))
                    out.append(sub)
                else:
                    d = _extract_delta(sub)
                    if d:
                        out.append(d)
    if out:
        return out
    single = _extract_delta(event)
    return [single] if single else []


def run(event: Mapping[str, Any] | None = None, project_root: Any = None, *, ctx: Any = None, config: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    """Steward handler: distill fail→fix delta(s) into role memory proposal(s)."""
    ev = event if isinstance(event, Mapping) else {}
    try:
        root = _project_root(ev, project_root)
        deltas = _extract_deltas(ev)
        if not deltas:
            return {"ok": True, "steward": "coach", "proposal": None, "proposals": [], "delta": None}
        # Group deltas by role so multiple lessons for one role compose into one clean edit.
        proposals: list[dict[str, Any]] = []
        by_role: dict[str, list[dict[str, Any]]] = {}
        for d in deltas:
            r = role_slug(d.get("role") or ev.get("role") or ev.get("role_profile") or "coder")
            by_role.setdefault(r, []).append(d)
        for role_name, role_deltas in by_role.items():
            base_memory = read_memory(root, role_name)
            current = base_memory
            changed_any = False
            clean_deltas: list[dict[str, Any]] = []
            last_delta = role_deltas[-1]
            target_rel = role_memory_target(role_name)
            for d in role_deltas:
                lesson = str(d.get("lesson") or "").strip()
                if not lesson:
                    continue
                if warden.is_tainted(d) or warden.weakening_reasons(d) or warden.weakening_reasons(
                    {"content": lesson, "target_path": target_rel}
                ):
                    continue
                next_text, changed = render_memory(current, lesson, role=role_name)
                if changed:
                    current = next_text
                    changed_any = True
                    last_delta = d
                    clean_deltas.append(d)
            if changed_any and clean_deltas:
                prop = lesson_proposal(root, last_delta, role=role_name, existing_memory=base_memory)
                if prop and len(clean_deltas) > 1:
                    prop = {
                        **prop,
                        "content": current,
                        "summary": f"distill {len(clean_deltas)} {LESSON_MARKER} lessons for {role_name}",
                    }
                    if isinstance(prop.get("metadata"), dict):
                        prop["metadata"] = {
                            **prop["metadata"],
                            "lessons": [str(d.get("lesson") or "") for d in clean_deltas if d.get("lesson")],
                        }
                if prop and not warden.is_tainted(prop) and not warden.weakening_reasons(prop):
                    proposals.append(prop)
        return {
            "ok": True,
            "steward": "coach",
            "proposal": proposals[0] if proposals else None,
            "proposals": proposals,
            "delta": deltas[0],
            "deltas": deltas,
        }
    except Exception as exc:  # pragma: no cover - fail-safe
        return {"ok": False, "steward": "coach", "proposal": None, "error": str(exc)}


def guidance_for(project_root: Any, role: Any = "coder") -> str:
    """Return active ``[Fail vs. Fix]`` advisory observations for *role* (``""`` if none)."""
    text = read_memory(project_root, role)
    if not text:
        return ""
    lessons = [
        ln.strip()
        for ln in text.splitlines()
        if LESSON_MARKER in ln and _sanitize_lesson_line(ln)
    ]
    if not lessons:
        return ""
    return "\n".join(lessons)


def _tokens(text: Any) -> set[str]:
    return {tok.lower() for tok in _TOKEN_RE.findall(str(text or ""))}


def matched_lessons(project_root: Any, role: Any, error: Any) -> list[str]:
    """Lessons whose fail-side text matches *error* (substring or >=2 shared tokens)."""
    error_norm = _one_line(error, limit=400).lower()
    if not error_norm:
        return []
    error_tokens = _tokens(error_norm)
    out: list[str] = []
    for line in guidance_for(project_root, role).splitlines():
        lesson = line.strip().lstrip("-").strip()
        if not lesson:
            continue
        body = lesson.replace(LESSON_MARKER, "", 1).strip()
        fail_part = body.split("=>", 1)[0].strip()
        if not fail_part:
            continue
        if fail_part.lower() in error_norm or error_norm in fail_part.lower():
            out.append(lesson)
            continue
        overlap = _tokens(fail_part) & error_tokens
        if len(overlap) >= 2:
            out.append(lesson)
    return out


def record_playbook_candidate(lesson: str, *, role: str = "coder", db_path: Any = None) -> dict[str, Any]:
    """Record a quarantined ``playbooks.db`` candidate through the existing store.

    The playbooks store sanitizes guidance and quarantines new rules; ASI06 taint
    is checked by ``@warden`` before this is ever called.
    """
    if not lesson:
        return {"ok": False, "reason": "empty_lesson"}
    try:
        try:
            from .. import playbooks as _playbooks  # type: ignore
        except Exception:
            import playbooks as _playbooks  # type: ignore
        return _playbooks.record_candidate_rule(
            db_path,
            role_slug(role),
            _one_line(lesson, limit=120),
            lesson,
        )
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}


def record_lesson(
    project_root: Any,
    delta: Mapping[str, Any],
    *,
    role: Any = None,
    conn: Any = None,
    scope_id: str = "",
    root_swarm_id: str = "",
    mode: Any = None,
    config: Mapping[str, Any] | None = None,
    share: Any = None,
    baseline_metrics: Mapping[str, Any] | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """Gate + ledger a fail→fix lesson directly (dispatcher does the same generically)."""
    proposal = lesson_proposal(project_root, delta, role=role)
    if not proposal:
        return {"ok": True, "allowed": False, "changed": False, "reasons": ["duplicate_or_empty_lesson"], "proposal": None}
    gate = warden.review(proposal, project_root=project_root, config=config, mode=mode, share=share)
    if not gate.get("allowed"):
        return {"ok": True, "allowed": False, "changed": False, "reasons": gate.get("reasons", []), "gate": gate, "proposal": proposal}
    canon = gate.get("proposal") or proposal
    ledger = canary_ledger
    if gate.get("mode") == "off":
        return {"ok": True, "allowed": True, "changed": False, "status": "off", "gate": gate, "proposal": canon}
    if gate.get("mode") == "propose_only":
        res = ledger.record_proposal(
            conn,
            project_root=project_root,
            scope_id=scope_id,
            root_swarm_id=root_swarm_id,
            steward="coach",
            target_path=proposal["target_path"],
            content=canon.get("content", ""),
            proposal=canon,
            baseline_metrics=baseline_metrics or proposal.get("baseline_metrics") or {},
            signature_hash=gate.get("signature_hash", ""),
            meta={"lesson": delta.get("lesson")},
            now=now,
        )
        return {"ok": True, "allowed": True, "changed": False, "gate": gate, "proposal": canon, "ledger": res}
    res = ledger.begin_canary(
        conn,
        project_root,
        scope_id=scope_id,
        root_swarm_id=root_swarm_id,
        steward="coach",
        target_path=proposal["target_path"],
        content=canon.get("content", ""),
        mode="canary_auto",
        proposal=canon,
        baseline_metrics=baseline_metrics or proposal.get("baseline_metrics") or {},
        signature_hash=gate.get("signature_hash", ""),
        meta={"lesson": delta.get("lesson")},
        now=now,
    )
    playbook = None
    if res.get("ok") and res.get("applied"):
        meta = proposal.get("metadata") or {}
        cand = meta.get("playbook_candidate") or {}
        if cand and not gate.get("tainted"):
            playbook = record_playbook_candidate(str(cand.get("guidance") or ""), role=str(cand.get("domain") or "coder"))
    return {"ok": bool(res.get("ok")), "allowed": True, "changed": bool(res.get("applied")), "gate": gate, "proposal": canon, "ledger": res, "playbook": playbook}


def _sanitize_lesson_line(line: str) -> str:
    """Strip control chars and drop lines carrying taint or weakening/injection directives."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(line or "")).strip().lstrip("-").strip()
    if not cleaned:
        return ""
    if warden.is_tainted({"content": cleaned}):
        return ""
    if warden.weakening_reasons({"content": cleaned}):
        return ""
    return cleaned


def load_coach_lessons_for_packet(
    project_root: Any,
    role: Any = "coder",
    *,
    error: Any = "",
    task: Any = "",
    max_lessons: int = 3,
    max_chars: int = 450,
    config: Mapping[str, Any] | None = None,
    rsi_mode: Any = None,
    blinded: bool = False,
) -> dict[str, Any]:
    """Return bounded, sanitized ``@coach`` lessons for injection into ``work_packet.py``.

    * Returns empty when *blinded* is True (never leaks role memory to blinded judges).
    * Gated strictly on ``rsi_mode == 'active'`` (``'canary_auto'``): returns empty
      in ``'off'`` and ``'shadow'`` (``'propose_only'``) modes.
    * Ranks lessons matching *error*/*task* tokens ahead of recency, sanitizes
      against ASI06 taint, and caps at *max_lessons* (default 3) and *max_chars*
      (default 450). Never raises.
    """
    slug = role_slug(role)
    empty = {"ok": True, "role": slug, "lessons": [], "text": "", "mode": "off", "skipped": ""}
    try:
        if blinded:
            return {**empty, "skipped": "blinded_worker"}
        resolved_mode = warden.resolve_rsi_mode(rsi_mode, config=config)
        empty["mode"] = resolved_mode
        if resolved_mode != "canary_auto":
            return {**empty, "skipped": f"rsi_mode_{warden.rsi_tier_of(resolved_mode)}"}
        raw_lines = [ln for ln in guidance_for(project_root, slug).splitlines() if ln.strip()]
        sanitized = [_sanitize_lesson_line(ln) for ln in raw_lines]
        sanitized = [ln for ln in sanitized if ln]
        if not sanitized:
            return {**empty, "skipped": "no_lessons"}
        query_tokens = _tokens(f"{error or ''} {task or ''}")
        scored: list[tuple[int, int, str]] = []
        for idx, lesson in enumerate(sanitized):
            fail_part = lesson.replace(LESSON_MARKER, "", 1).split("=>", 1)[0]
            score = len(_tokens(fail_part) & query_tokens) if query_tokens else 0
            # Newer lessons win ties (higher idx).
            scored.append((score, idx, lesson))
        scored.sort(key=lambda t: (-t[0], -t[1]))
        limit_n = max(1, min(10, int(max_lessons or 3)))
        limit_c = max(60, min(2000, int(max_chars or 450)))
        selected: list[str] = []
        out_lines: list[str] = []
        used = 0
        for _score, _idx, lesson in scored:
            if len(selected) >= limit_n:
                break
            bullet = f"- {lesson}"
            if len(bullet) > limit_c:
                bullet = bullet[: limit_c - 1].rstrip() + "…"
            extra = len(bullet) + (1 if out_lines else 0)
            if used + extra > limit_c:
                if not out_lines:
                    out_lines.append(bullet[: limit_c - 1].rstrip() + "…")
                    selected.append(lesson)
                break
            out_lines.append(bullet)
            selected.append(lesson)
            used += extra
        return {
            "ok": True,
            "role": slug,
            "lessons": selected,
            "text": "\n".join(out_lines),
            "mode": resolved_mode,
            "skipped": "",
        }
    except Exception as exc:  # pragma: no cover - fail-safe
        return {**empty, "ok": False, "skipped": f"error:{exc}"}


def propose(event: Mapping[str, Any] | None, project_root: Any = None, **kwargs: Any) -> dict[str, Any] | None:
    """Alias for the proposal step of :func:`run` (delta → memory proposal)."""
    ev = event if isinstance(event, Mapping) else {}
    delta = _extract_delta(ev)
    if not delta:
        return None
    return lesson_proposal(project_root, delta, role=ev.get("role") or ev.get("role_profile"))

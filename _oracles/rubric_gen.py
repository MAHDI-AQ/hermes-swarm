"""Co-evolving Turn-0 task rubrics (Wave 28.11).

A ``dynamic_rubric`` run writes four concrete acceptance criteria *before* work
starts, each paired with an explicit falsifier (the observation that would prove
the criterion failed).  Failures and reviewer feedback later in the run feed
back into :func:`evolve_rubric`, which appends new falsifier-backed criteria and
bumps the rubric version instead of silently rewriting history.

Polish rounds default to ``2``; ``max_polish_rounds: 0`` means unlimited.  All
public functions are pure data transforms and never raise.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable

DEFAULT_MAX_POLISH_ROUNDS = 2
BASE_CRITERIA = 4
MAX_CRITERIA = 16

_POSTURE_HINTS: dict[str, dict[str, str]] = {
    "flow_off": {
        "criterion": "The delivered change matches the requested flow without extra ceremony",
        "falsifier": "The response omits the requested edit or blocks on an unrequested checklist",
    },
    "fact_source_check": {
        "criterion": "Every factual claim, URL, quote, and statistic resolves to a named tool span or source",
        "falsifier": "Any claim has no matching span in the captured tool output, or is left unbadged",
    },
    "dynamic_rubric": {
        "criterion": "All four Turn-0 criteria are satisfied by observable evidence in the deliverable",
        "falsifier": "Any criterion has no evidence artifact and no passing falsifier check",
    },
    "executable_oracle": {
        "criterion": "The declared or built-in executable oracle runs and reports zero failures",
        "falsifier": "The oracle exits non-zero, is skipped, or reports a failed check on the final tree",
    },
}

_SIGNAL_CRITERIA: tuple[tuple[re.Pattern[str], str, str, str], ...] = (
    (
        re.compile(
            r"\b(?:xlsx|xlsm|spreadsheet|workbook|excel|csv\s+totals?|sum\s+formula|live\s+formulas?)\b"
            r"|\b(?:cell|sheet|row|column)\b[^.]{0,40}\bformulas?\b"
            r"|\bformulas?\b[^.]{0,40}\b(?:cell|sheet|row|column)\b",
            re.IGNORECASE,
        ),
        "data_formulas",
        "Spreadsheet totals are live formulas with zero cached errors and match prose summary numbers",
        "A total cell is a hardcoded number, any cell shows #REF!/#DIV/0!/#VALUE!/#NAME?, or the total disagrees with the prose summary",
    ),
    (
        re.compile(r"\b(?:docx|word\s+document|redline|track\s+changes|document\s+headings?|section\s+headings?)\b", re.IGNORECASE),
        "document_structure",
        "The Word document carries every required heading, balanced tables, and zero placeholders",
        "A required heading is missing, a table row has a ragged cell count, or [TODO]/Lorem ipsum remains",
    ),
    (
        re.compile(r"\b(?:pptx|slide\s+deck|slide\s+count|slides?\s+(?:deck|outline|presentation)|presentation\s+deck|keynote|powerpoint)\b", re.IGNORECASE),
        "slide_density",
        "Slides match the outline, contain no blank template slides, and stay within readable word density",
        "Slide count differs from the outline, a slide is blank/template-only, or a slide exceeds 400 words",
    ),
    (
        re.compile(
            r"\b(?:prose|essay|article|blog\s+post|newsletter|memo|whitepaper|"
            r"editorial\s+copy|marketing\s+copy|research\s+report|written\s+report|"
            r"draft\s+(?:the\s+)?(?:post|essay|article|report|memo|note|release\s+note))\b",
            re.IGNORECASE,
        ),
        "prose_quality",
        "Prose is specific, free of generic LLM filler, and every embedded arithmetic statement is correct",
        "Anti-slop patterns remain, a percentage/total sums past 100%, or an equation in prose evaluates false",
    ),
    (
        re.compile(
            r"\b(?:tests?|pytest|implement|refactor|bug|api|function|script)\b"
            r"|\bfix\s+(?:the\s+)?(?:bug|crash|error|test|build|regression|issue|code|handler|parser)\b"
            r"|\bcode\b(?!\s+of\s+conduct\b)",
            re.IGNORECASE,
        ),
        "executable_proof",
        "The implementation compiles and the targeted automated check exits 0 on the final tree",
        "Compilation fails, a targeted test fails, or the verification command reports a non-zero exit",
    ),
    (
        re.compile(
            r"\b(?:research|cite|citations?|bibliograph(?:y|ies)|literature\s+review|"
            r"academic\s+survey|peer[- ]reviewed|primary\s+sources?|cited\s+sources?|"
            r"external\s+references?|fact[- ]?check)\b",
            re.IGNORECASE,
        ),
        "source_grounding",
        "Citations resolve to real references and quotes/stats agree verbatim with the captured spans",
        "A reference is malformed/unresolvable, a citation is missing, or a quote/stat is absent from the spans",
    ),
)

_CLEAN_NOOP_RE = re.compile(
    r"^(?:ok|okay|pass(?:ed)?|clean|none|n/?a|no\s+(?:errors?|failures?|issues?|problems?)|"
    r"0\s+(?:errors?|failures?|issues?)|zero\s+(?:errors?|failures?|issues?)|all\s+checks?\s+passed)[.!]?$",
    re.IGNORECASE,
)


def normalize_polish_rounds(value: Any, default: int = DEFAULT_MAX_POLISH_ROUNDS) -> int:
    """Clamp config to a non-negative integer; ``0`` keeps its meaning (unlimited)."""
    if value is None or isinstance(value, bool):
        return int(default)
    try:
        parsed = int(value)
    except Exception:
        return int(default)
    return int(default) if parsed < 0 else parsed


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", str(text or "").strip().lower()).strip("-")
    return (cleaned[:48] or "task")


def _subject(task: str) -> str:
    flat = re.sub(r"\s+", " ", str(task or "").strip())
    if not flat:
        return "the requested deliverable"
    return flat[:120] + ("…" if len(flat) > 120 else "")


def _criterion(cid: str, key: str, criterion: str, falsifier: str, *, source: str = "turn0") -> dict[str, Any]:
    return {
        "id": cid,
        "key": key,
        "criterion": criterion,
        "falsifier": falsifier,
        "status": "pending",
        "source": source,
    }


def _load_voice_rules(project_root: Any) -> list[str]:
    """Load distilled ``voice.md`` rules when present (fail-safe, zero hard dep)."""
    if not str(project_root or "").strip():
        return []
    import importlib
    import sys as _sys

    mod = None
    pkg_root = (__package__ or "").rsplit(".", 1)[0]
    for name in ([f"{pkg_root}._spaces.voice_distiller"] if pkg_root else []) + ["_spaces.voice_distiller"]:
        try:
            mod = importlib.import_module(name)
            break
        except Exception:
            continue
    if mod is None:
        mod = _sys.modules.get("swarm_spaces_voice_distiller")
    fn = getattr(mod, "voice_rules", None) if mod is not None else None
    if not callable(fn):
        return []
    try:
        raw = fn(project_root)
    except Exception:
        return []
    return [str(r).strip() for r in (raw or ()) if str(r or "").strip()]


def generate_rubric(
    task: Any = "",
    posture: Any = "dynamic_rubric",
    *,
    deliverable: Any = "",
    constraints: Iterable[Any] = (),
    max_polish_rounds: Any = None,
    round: int = 0,
    project_root: Any = "",
) -> dict[str, Any]:
    """Write four concrete, falsifier-backed criteria at Turn 0 (deterministic).

    Signals in the task/deliverable (spreadsheet, slides, prose, tests, sources)
    pick a domain-specific criterion while keeping the total at exactly four.
    """
    try:
        task_text = str(task or "").strip()
        deliverable_text = str(deliverable or "").strip()
        posture_key = str(posture or "dynamic_rubric").strip().lower()
        if posture_key not in _POSTURE_HINTS:
            posture_key = "dynamic_rubric"
        subject = _subject(deliverable_text or task_text)
        hint = _POSTURE_HINTS[posture_key]
        combined = f"{task_text} {deliverable_text}"
        constraint_list = [str(c).strip() for c in (constraints or ()) if str(c or "").strip()]
        voice_rule_list = _load_voice_rules(project_root)
        for vr in voice_rule_list[:6]:
            if vr not in constraint_list:
                constraint_list.append(vr)

        criteria: list[dict[str, Any]] = [
            _criterion(
                "C1",
                "deliverable_complete",
                f"The deliverable ({subject}) addresses every explicit request in the task",
                "Any requested section, file, field, or action is missing from the delivered output",
            ),
            _criterion(
                "C2",
                "constraints_honored",
                "All stated constraints and formatting requirements are satisfied verbatim"
                + (f": {'; '.join(constraint_list[:3])}" if constraint_list else ""),
                "A stated constraint is contradicted or silently dropped in the output",
            ),
        ]

        matched: list[tuple[str, str, str]] = []
        for pattern, key, criterion, falsifier in _SIGNAL_CRITERIA:
            if pattern.search(combined):
                matched.append((key, criterion, falsifier))
        if matched:
            key, criterion, falsifier = matched[0]
            criteria.append(_criterion("C3", key, criterion, falsifier))
        else:
            criteria.append(_criterion(
                "C3",
                "posture_fidelity",
                hint["criterion"],
                hint["falsifier"],
            ))

        # Fourth criterion: second domain signal if present, else the posture's
        # core gate / evidence check.
        if len(matched) > 1:
            key2, criterion2, falsifier2 = matched[1]
            criteria.append(_criterion("C4", key2, criterion2, falsifier2))
        elif posture_key in ("dynamic_rubric", "flow_off"):
            criteria.append(_criterion(
                "C4",
                "no_unverified_claims",
                "Statements that look like facts, stats, or completed checks carry evidence or an [Estimate]/[Assumption] badge",
                "An unsupported claim is presented as verified fact without a source or badge",
            ))
        else:
            criteria.append(_criterion(
                "C4",
                "posture_gate",
                hint["criterion"],
                hint["falsifier"],
            ))

        digest = hashlib.sha1(
            json.dumps({"task": task_text, "posture": posture_key, "criteria": criteria}, sort_keys=True).encode("utf-8")
        ).hexdigest()[:12]
        return {
            "ok": True,
            "id": f"rubric-{_slug(task_text or deliverable_text)}-{digest}",
            "slug": _slug(task_text or deliverable_text),
            "task": task_text,
            "deliverable": deliverable_text,
            "posture": posture_key,
            "version": 1,
            "round": max(0, int(round or 0)),
            "max_polish_rounds": normalize_polish_rounds(max_polish_rounds),
            "criteria": criteria,
            "history": [{"version": 1, "event": "created", "added": [c["id"] for c in criteria]}],
            **({"voice_rules": voice_rule_list[:6]} if voice_rule_list else {}),
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "ok": False,
            "error": f"rubric generation failed: {exc}",
            "version": 0,
            "criteria": [],
            "max_polish_rounds": normalize_polish_rounds(max_polish_rounds),
        }


def polish_rounds_allowed(rubric: Any, rounds_used: int) -> bool:
    """Whether another polish round is permitted (``max_polish_rounds == 0`` = ∞)."""
    doc = rubric if isinstance(rubric, dict) else {}
    maximum = normalize_polish_rounds(doc.get("max_polish_rounds"))
    try:
        used = max(0, int(rounds_used))
    except Exception:
        return False
    if maximum == 0:
        return True
    return used < maximum


def _next_cid(criteria: list[dict[str, Any]]) -> str:
    highest = 0
    for item in criteria:
        match = re.fullmatch(r"C(\d+)", str(item.get("id") or ""))
        if match:
            highest = max(highest, int(match.group(1)))
    return f"C{highest + 1}"


def evolve_rubric(
    rubric: dict[str, Any],
    *,
    failures: Iterable[Any] = (),
    feedback: Any = "",
    evidence: Iterable[Any] = (),
    max_criteria: int = MAX_CRITERIA,
) -> dict[str, Any]:
    """Co-evolve a rubric: fold uncovered failures/feedback into new criteria.

    Existing criteria keep their ids; each genuinely new failure or feedback item
    becomes a criterion with a concrete falsifier.  Version increments only when
    something was added, so a clean round is a no-op.
    """
    try:
        if not isinstance(rubric, dict):
            return {"ok": False, "error": "rubric must be a dict"}
        out = copy.deepcopy(rubric)
        criteria = list(out.get("criteria") or [])
        known_falsifiers = " ".join(str(c.get("falsifier") or "") for c in criteria).lower()
        known_criteria = " ".join(str(c.get("criterion") or "") for c in criteria).lower()

        items: list[tuple[str, str]] = []
        for raw in failures or ():
            if isinstance(raw, dict):
                text = str(raw.get("detail") or raw.get("message") or raw.get("failure") or raw.get("check") or "").strip()
            else:
                text = str(raw or "").strip()
            if text:
                items.append(("failure", text))
        if str(feedback or "").strip():
            for chunk in re.split(r"(?<=[.!?])\s+|\n+", str(feedback).strip()):
                if chunk.strip():
                    items.append(("feedback", chunk.strip()))
        evid = [str(e).strip() for e in (evidence or ()) if str(e or "").strip()]

        added: list[dict[str, Any]] = []
        limit = max(len(criteria) + 1, int(max_criteria or MAX_CRITERIA))
        for source, text in items:
            if len(criteria) >= limit:
                break
            flat = re.sub(r"\s+", " ", text)[:240]
            if not flat or _CLEAN_NOOP_RE.match(flat):
                continue
            lower = flat.lower()
            if len(lower) >= 12 and (lower in known_falsifiers or lower in known_criteria):
                continue
            elif any(
                lower == str(c.get("falsifier") or "").strip().lower()
                or lower == str(c.get("criterion") or "").strip().lower()
                or lower == f"the {source} recurs in the next verification pass: {lower}"
                for c in criteria
            ):
                continue
            cid = _next_cid(criteria)
            item = _criterion(
                cid,
                f"evolved_{source}",
                f"Address the {source} raised in review: {flat}",
                f"The {source} recurs in the next verification pass: {flat}",
                source=f"evolved:{source}",
            )
            if evid:
                item["evidence_hint"] = evid[0]
            criteria.append(item)
            added.append(item)
            known_falsifiers += " " + lower
            known_criteria += " " + lower

        out["criteria"] = criteria
        if added:
            out["version"] = int(out.get("version") or 1) + 1
            history = list(out.get("history") or [])
            history.append({
                "version": out["version"],
                "event": "evolved",
                "added": [c["id"] for c in added],
                "why": str(feedback or "").strip()[:200] or f"{len(added)} failure(s)",
            })
            out["history"] = history
        out["ok"] = True
        return out
    except Exception as exc:  # pragma: no cover - defensive
        return {"ok": False, "error": f"rubric evolution failed: {exc}"}


def render_rubric_markdown(rubric: dict[str, Any]) -> str:
    """Render a rubric as a reviewable Markdown document."""
    doc = rubric if isinstance(rubric, dict) else {}
    lines = [
        f"# Rubric: {doc.get('task') or doc.get('slug') or 'task'}",
        "",
        f"- id: `{doc.get('id') or ''}`",
        f"- posture: `{doc.get('posture') or 'dynamic_rubric'}`",
        f"- version: `{doc.get('version') or 1}`",
        f"- max_polish_rounds: `{normalize_polish_rounds(doc.get('max_polish_rounds'))}`"
        + (" (0 = unlimited)" if normalize_polish_rounds(doc.get("max_polish_rounds")) == 0 else ""),
        "",
        "## Criteria",
        "",
    ]
    for item in doc.get("criteria") or []:
        lines.append(f"### {item.get('id')}: {item.get('key') or 'criterion'}")
        lines.append(f"- criterion: {item.get('criterion')}")
        lines.append(f"- falsifier: {item.get('falsifier')}")
        lines.append(f"- status: {item.get('status') or 'pending'}")
        lines.append("")
    history = doc.get("history") or []
    if history:
        lines.append("## History")
        lines.append("")
        for event in history:
            lines.append(f"- v{event.get('version')}: {event.get('event')} ({', '.join(event.get('added') or [])})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_rubric(project_root: Any, rubric: dict[str, Any], *, filename: str = "") -> dict[str, Any]:
    """Persist a rubric to ``<project_root>/.swarm/rubrics/<slug>.md``."""
    try:
        root_text = str(project_root or "").strip()
        if not root_text:
            return {"ok": False, "error": "project_root is required"}
        doc = rubric if isinstance(rubric, dict) else {}
        base = Path(root_text).resolve()
        rubrics_dir = (base / ".swarm" / "rubrics").resolve()
        raw_name = str(filename or "").strip()
        if raw_name:
            safe_name = Path(raw_name).name
            if not safe_name or safe_name in (".", "..") or safe_name != raw_name.replace("\\", "/").split("/")[-1]:
                return {"ok": False, "error": "invalid rubric filename"}
            if ".." in raw_name.replace("\\", "/").split("/") or "/" in raw_name or "\\" in raw_name:
                return {"ok": False, "error": "rubric filename must not contain path traversal"}
        else:
            safe_name = f"{_slug(doc.get('slug') or 'task')}.md"
        target = (rubrics_dir / safe_name).resolve()
        target.relative_to(rubrics_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = render_rubric_markdown(doc)
        target.write_text(text, encoding="utf-8")
        return {"ok": True, "path": str(target), "rel": target.relative_to(base).as_posix(), "version": doc.get("version") or 1}
    except Exception as exc:
        return {"ok": False, "error": f"could not write rubric: {exc}"}


def evaluate_rubric(rubric: dict[str, Any], evidence: Iterable[Any] = (), failures: Iterable[Any] = ()) -> dict[str, Any]:
    """Map failures and evidence strictly per-criterion (never global pass on 1 string)."""
    doc = rubric if isinstance(rubric, dict) else {}
    fail_items = [
        f if isinstance(f, dict) else {"message": str(f or "")}
        for f in (failures or ())
    ]
    fail_text = " ".join(
        str(f.get("detail") or f.get("message") or f.get("check") or "").lower()
        for f in fail_items
    )
    ev_by_id: dict[str, str] = {}
    ev_by_key: dict[str, str] = {}
    ev_texts: list[str] = []
    if isinstance(evidence, dict):
        for k, v in evidence.items():
            txt = str(v or "").strip()
            if not txt:
                continue
            lk = str(k or "").strip().lower()
            if re.fullmatch(r"c\d+", lk):
                ev_by_id[lk] = txt
            else:
                ev_by_key[lk] = txt
    else:
        for raw in evidence or ():
            if isinstance(raw, dict):
                cid = str(raw.get("criterion_id") or raw.get("id") or "").strip().lower()
                ckey = str(raw.get("key") or raw.get("check") or "").strip().lower()
                status_raw = raw.get("status")
                ok_raw = raw.get("ok")
                detail = str(raw.get("evidence") or raw.get("detail") or raw.get("message") or "").strip()
                if status_raw in ("failed", "fail") or ok_raw is False:
                    fail_items.append({"criterion_id": cid, "key": ckey, "message": detail or ckey or cid})
                    continue
                if status_raw in ("satisfied", "pass", "passed") or ok_raw is True or detail:
                    if cid:
                        ev_by_id[cid] = detail or "passed"
                    if ckey:
                        ev_by_key[ckey] = detail or "passed"
            else:
                txt = str(raw or "").strip()
                if txt:
                    ev_texts.append(txt.lower())

    results: list[dict[str, Any]] = []
    for item in doc.get("criteria") or []:
        cid_raw = str(item.get("id") or "")
        cid = cid_raw.strip().lower()
        key_raw = str(item.get("key") or "")
        key = key_raw.strip().lower()
        key_phrase = key.replace("_", " ")
        item_ev = str(item.get("evidence") or "").strip()

        matched_fail = any(
            (cid and str(f.get("criterion_id") or f.get("id") or "").strip().lower() == cid)
            or (key and str(f.get("key") or f.get("check") or "").strip().lower() == key)
            for f in fail_items
        )
        if not matched_fail and (
            (cid and re.search(rf"\b{re.escape(cid)}\b", fail_text))
            or (key_phrase and key_phrase in fail_text)
        ):
            matched_fail = True

        matched_ev = bool(item_ev)
        if not matched_ev and cid and cid in ev_by_id:
            matched_ev = True
        if not matched_ev and key and (key in ev_by_key or key_phrase in ev_by_key):
            matched_ev = True
        if not matched_ev and ev_texts:
            matched_ev = any(
                (cid and re.search(rf"\b{re.escape(cid)}\b", txt))
                or (key_phrase and key_phrase in txt)
                for txt in ev_texts
            )

        if matched_fail:
            status = "failed"
        elif matched_ev:
            status = "satisfied"
        else:
            status = "unverified"
        results.append({"id": cid_raw or None, "key": key_raw or None, "status": status})
    return {
        "ok": all(r["status"] != "failed" for r in results),
        "results": results,
        "criteria": len(results),
    }


__all__ = [
    "DEFAULT_MAX_POLISH_ROUNDS",
    "BASE_CRITERIA",
    "MAX_CRITERIA",
    "normalize_polish_rounds",
    "generate_rubric",
    "evolve_rubric",
    "polish_rounds_allowed",
    "render_rubric_markdown",
    "write_rubric",
    "evaluate_rubric",
]

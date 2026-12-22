"""Four adaptive verification postures (Wave 28.11).

A swarm run should not pay the same verification cost for a quick chat answer
and a spreadsheet deliverable.  This module resolves one of four canonical
postures from an explicit override, the scope manifest, ``.swarm/project.yaml``
(and ``local.yaml``), or deterministic task/file heuristics:

===================  ==========================================================
``flow_off``         No checklist and no oracle gate: trust the delivered diff.
``fact_source_check``Claims must resolve against tool spans / source text.
``dynamic_rubric``   Four concrete Turn-0 criteria + falsifiers, co-evolved over
                     polish rounds (``max_polish_rounds`` default 2, 0 = ∞).
``executable_oracle``A declared or built-in executable check must pass.
===================  ==========================================================

Legacy names already used by the cockpit (``standard``, ``strict``, ``paranoid``,
``dynamic``, ``executable``) normalize onto these four.  Every function returns
plain data and never raises.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

CANONICAL_POSTURES: tuple[str, ...] = (
    "flow_off",
    "fact_source_check",
    "dynamic_rubric",
    "executable_oracle",
)

DEFAULT_POSTURE = "dynamic_rubric"
DEFAULT_POLISH_ROUNDS = 2

POSTURE_SPECS: dict[str, dict[str, Any]] = {
    "flow_off": {
        "id": "flow_off",
        "label": "Flow off",
        "summary": "no checklist; trust the delivered diff",
        "requires_oracle": False,
        "requires_sources": False,
        "uses_rubric": False,
        "skips_verification": True,
        "max_polish_rounds": 0,
    },
    "fact_source_check": {
        "id": "fact_source_check",
        "label": "Fact / source check",
        "summary": "claims, quotes, stats and URLs must resolve against tool spans and sources",
        "requires_oracle": False,
        "requires_sources": True,
        "uses_rubric": True,
        "skips_verification": False,
        "max_polish_rounds": DEFAULT_POLISH_ROUNDS,
    },
    "dynamic_rubric": {
        "id": "dynamic_rubric",
        "label": "Dynamic rubric",
        "summary": "four concrete Turn-0 criteria with falsifiers, co-evolved over polish rounds",
        "requires_oracle": False,
        "requires_sources": False,
        "uses_rubric": True,
        "skips_verification": False,
        "max_polish_rounds": DEFAULT_POLISH_ROUNDS,
    },
    "executable_oracle": {
        "id": "executable_oracle",
        "label": "Executable oracle",
        "summary": "a declared or built-in executable check must exit clean / pass its audit",
        "requires_oracle": True,
        "requires_sources": False,
        "uses_rubric": True,
        "skips_verification": False,
        "max_polish_rounds": DEFAULT_POLISH_ROUNDS,
    },
}

#: Legacy cockpit/config spellings mapped onto the four canonical postures.
POSTURE_ALIASES: dict[str, str] = {
    "flow": "flow_off",
    "flow_off": "flow_off",
    "flow-off": "flow_off",
    "off": "flow_off",
    "none": "flow_off",
    "skip": "flow_off",
    "fact": "fact_source_check",
    "facts": "fact_source_check",
    "fact_check": "fact_source_check",
    "factcheck": "fact_source_check",
    "fact_source": "fact_source_check",
    "fact_source_check": "fact_source_check",
    "source_check": "fact_source_check",
    "sources": "fact_source_check",
    "standard": "fact_source_check",
    "dynamic": "dynamic_rubric",
    "rubric": "dynamic_rubric",
    "dynamic_rubric": "dynamic_rubric",
    "dynamic-rubric": "dynamic_rubric",
    "executable": "executable_oracle",
    "executable_oracle": "executable_oracle",
    "executable-oracle": "executable_oracle",
    "oracle": "executable_oracle",
    "strict": "executable_oracle",
    "paranoid": "executable_oracle",
}

_EXECUTABLE_EXTS = frozenset({
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".json", ".yaml", ".yml", ".toml", ".html", ".htm", ".svg",
})
_OFFICE_DOC_EXTS = frozenset({
    ".xlsx", ".xlsm", ".docx", ".pptx", ".csv", ".pdf", ".rst", ".tex", ".md", ".txt",
})

_FACT_WORDS = re.compile(
    r"\b(?:research|cite|citation|citations|sources?|references?|fact[- ]?check|"
    r"verify\s+(?:the\s+)?(?:facts?|claims?|stats?|quotes?)|urls?|statistics?|stats?|"
    r"literature|survey|evidence|quote|quotes|provenance|"
    r"audit|policy|policies|compliance|vendor)\b",
    re.IGNORECASE,
)
_CODE_EXEC_WORDS = re.compile(
    r"\b(?:implement|code|coding|script|tests?|pytest|unit test|compile|"
    r"refactor|bug|debug|fix|api|endpoint|cli|function|module|validate)\b",
    re.IGNORECASE,
)
_BUILD_WORD = re.compile(r"\bbuild\b", re.IGNORECASE)
_EXEC_WORDS = re.compile(
    r"\b(?:implement|code|coding|script|tests?|pytest|unit test|build|compile|"
    r"refactor|bug|debug|fix|api|endpoint|cli|function|module|validate)\b",
    re.IGNORECASE,
)
_DOC_WORDS = re.compile(
    r"\b(?:write|draft|essay|article|report|prose|document|docs?|plan|memo|"
    r"letter|copy|blog|newsletter|summary|outline|style|tone|voice|edit|rewrite|"
    r"polish|headline|story|chapter|deck|presentation|slides?|strategy|roadmap|"
    r"spreadsheet|workbook|xlsx|docx|pptx|csv)\b",
    re.IGNORECASE,
)
_FLOW_WORDS = re.compile(
    r"\b(?:quick|casual|chat|brainstorm|no verification|flow off|just a thought|"
    r"smalltalk|small talk)\b",
    re.IGNORECASE,
)


def normalize_posture(name: Any, default: str = "") -> str:
    """Return the canonical posture id for ``name``, or ``default`` when unknown."""
    raw = str(name or "").strip().lower().replace(" ", "_")
    if not raw:
        return default
    if raw in POSTURE_ALIASES:
        return POSTURE_ALIASES[raw]
    return default


def is_canonical(name: Any) -> bool:
    return str(name or "").strip().lower() in CANONICAL_POSTURES


def list_postures() -> list[dict[str, Any]]:
    """The four canonical posture descriptors in stable order."""
    return [dict(POSTURE_SPECS[p]) for p in CANONICAL_POSTURES]


def posture_spec(posture: Any) -> dict[str, Any]:
    """Descriptor for a posture (unknown names fall back to the default)."""
    key = normalize_posture(posture, DEFAULT_POSTURE)
    return dict(POSTURE_SPECS.get(key, POSTURE_SPECS[DEFAULT_POSTURE]))


def _read_project_config(project_root: Any) -> dict[str, Any]:
    """Best-effort read of ``.swarm/project.yaml`` + ``local.yaml`` scalars."""
    root_text = str(project_root or "").strip()
    if not root_text:
        return {}
    out: dict[str, Any] = {}
    base = Path(root_text)
    for name in ("project.yaml", "local.yaml"):
        path = base / ".swarm" / name
        try:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for key in ("verification_posture", "posture", "max_polish_rounds"):
            match = re.search(rf"^\s*{key}\s*:\s*([^\n#]+)", text, re.MULTILINE)
            if not match:
                continue
            value = match.group(1).strip().strip("\"'")
            if key == "max_polish_rounds":
                try:
                    out[key] = int(value)
                except Exception:
                    continue
            elif value:
                out[key] = value
    return out


def _manifest_config(manifest: Any) -> dict[str, Any]:
    doc = manifest if isinstance(manifest, dict) else {}
    holders: list[dict[str, Any]] = [doc]
    nested = doc.get("oracle_manifest")
    if isinstance(nested, dict):
        holders.append(nested)
    for holder in holders:
        for key in ("verification_posture", "posture", "posture_override"):
            value = holder.get(key)
            if isinstance(value, str) and value.strip():
                return {
                    "verification_posture": value.strip(),
                    "max_polish_rounds": holder.get("max_polish_rounds"),
                }
        candidate = holder.get("posture_config")
        if isinstance(candidate, dict) and candidate:
            return dict(candidate)
    return {}


def auto_select(task: Any = "", files: Iterable[Any] = ()) -> str:
    """Deterministic auto-selection from task text and touched file extensions."""
    task_text = str(task or "")
    exts = {Path(str(f or "")).suffix.lower() for f in (files or ()) if str(f or "").strip()}
    if exts & _EXECUTABLE_EXTS:
        return "executable_oracle"
    if task_text.strip() and _CODE_EXEC_WORDS.search(task_text):
        return "executable_oracle"
    if _FACT_WORDS.search(task_text):
        return "fact_source_check"
    if _DOC_WORDS.search(task_text):
        return "dynamic_rubric"
    if task_text.strip() and _BUILD_WORD.search(task_text) and not (exts & _OFFICE_DOC_EXTS):
        return "executable_oracle"
    if not task_text.strip() and exts:
        # Touched docs/office files with no task hint: rubric-shaped, not flow-off or code oracle.
        return "dynamic_rubric"
    if _FLOW_WORDS.search(task_text) or not task_text.strip():
        return "flow_off"
    return DEFAULT_POSTURE


def _clean_rounds(raw: Any, default: int = DEFAULT_POLISH_ROUNDS) -> int:
    if raw is None or isinstance(raw, bool):
        return int(default)
    try:
        value = int(raw)
    except Exception:
        return int(default)
    if value < 0:
        return int(default)
    return value


def select_posture(
    task: Any = "",
    files: Iterable[Any] = (),
    *,
    override: Any = "",
    manifest: Any = None,
    project_root: Any = "",
    config: dict[str, Any] | None = None,
    max_polish_rounds: Any = None,
) -> dict[str, Any]:
    """Resolve the active posture with explicit override > manifest > project > auto.

    The returned dict carries the canonical ``id``, where it came from, the
    posture descriptor, and the effective ``max_polish_rounds`` (only meaningful
    for rubric postures; ``0`` means unlimited polish rounds).
    """
    try:
        explicit = normalize_posture(override, "")
        source = "override" if explicit else ""
        requested = str(override or "").strip()

        mcfg = _manifest_config(manifest)
        cfg = dict(config) if isinstance(config, dict) else _read_project_config(project_root)

        if not explicit:
            cand = mcfg.get("verification_posture") or mcfg.get("posture")
            found = normalize_posture(cand, "")
            # ``standard`` is the legacy default-on value: treat it as "auto".
            if found and str(cand).strip().lower() != "standard":
                explicit, source, requested = found, "manifest", str(cand).strip()

        if not explicit:
            cand = cfg.get("verification_posture") or cfg.get("posture")
            found = normalize_posture(cand, "")
            if found and str(cand).strip().lower() != "standard":
                explicit, source, requested = found, "project_config", str(cand).strip()

        if max_polish_rounds is None:
            if mcfg.get("max_polish_rounds") is not None:
                max_polish_rounds = mcfg.get("max_polish_rounds")
            elif cfg.get("max_polish_rounds") is not None:
                max_polish_rounds = cfg.get("max_polish_rounds")

        if not explicit:
            explicit = auto_select(task, files)
            source = "auto"
            requested = requested or explicit

        spec = posture_spec(explicit)
        rounds_default = spec.get("max_polish_rounds")
        if rounds_default is None:
            rounds_default = DEFAULT_POLISH_ROUNDS
        rounds = _clean_rounds(
            max_polish_rounds if max_polish_rounds is not None else rounds_default,
            default=int(rounds_default),
        )
        # Note: 0 is a valid, meaningful value ("unlimited") and is preserved.
        spec["requested"] = requested
        spec["source"] = source
        spec["canonical"] = True
        spec["max_polish_rounds"] = rounds
        spec["unlimited_polish"] = rounds == 0
        return spec
    except Exception:
        spec = posture_spec(DEFAULT_POSTURE)
        spec.update({
            "requested": str(override or ""),
            "source": "fallback",
            "canonical": True,
            "max_polish_rounds": DEFAULT_POLISH_ROUNDS,
            "unlimited_polish": False,
        })
        return spec


def posture_plan(posture: Any = DEFAULT_POSTURE, *, task: Any = "", max_polish_rounds: Any = None) -> dict[str, Any]:
    """Build a standalone plan descriptor for ``posture`` (no files/manifest)."""
    spec = select_posture(task, (), override=posture, max_polish_rounds=max_polish_rounds)
    return {
        **spec,
        "task": str(task or ""),
        "criteria_target": 4 if spec.get("uses_rubric") else 0,
    }


def polish_rounds_allowed(posture_or_plan: Any, rounds_used: int) -> bool:
    """Whether another polish round is permitted (``0`` = unlimited)."""
    plan = posture_or_plan if isinstance(posture_or_plan, dict) else posture_plan(posture_or_plan)
    try:
        maximum = _clean_rounds(plan.get("max_polish_rounds"), DEFAULT_POLISH_ROUNDS)
        used = max(0, int(rounds_used))
    except Exception:
        return False
    if maximum == 0:
        return True
    return used < maximum


def should_skip_verification(posture_or_plan: Any) -> bool:
    plan = posture_or_plan if isinstance(posture_or_plan, dict) else posture_spec(posture_or_plan)
    return bool(plan.get("skips_verification"))


__all__ = [
    "CANONICAL_POSTURES",
    "DEFAULT_POSTURE",
    "DEFAULT_POLISH_ROUNDS",
    "POSTURE_SPECS",
    "POSTURE_ALIASES",
    "normalize_posture",
    "is_canonical",
    "list_postures",
    "posture_spec",
    "auto_select",
    "select_posture",
    "posture_plan",
    "polish_rounds_allowed",
    "should_skip_verification",
]

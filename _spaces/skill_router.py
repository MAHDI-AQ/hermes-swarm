"""Surgical top-N skill router (Wave 28.17, ``SkillsBench`` discipline).

``SkillsBench`` (arXiv:2602.12670) shows that dumping every available skill into a
worker's context dilutes attention and lowers pass rates. This module matches a task
string against the installed skill catalog and recommends only the highest-relevance
skills — ``max_auto_skills`` (default ``2``, ``0`` = unlimited/manual) — instead of
"skill-dumping" the whole catalog.

Discovery goes through Hermes' public ``tools.skills_tool`` API
(``find_all_skills``, ``locate_skill``, ``skill_lookup_path_error``) when the host
ships it. A local scanner over ``$HERMES_HOME/skills`` (plus the plugin's bundled
skills) is the fallback, so the router still works in a bare test harness or an
older host. Nothing here writes to disk or raises into a caller: every entry point
returns a plain JSON-serialisable dict.
"""

from __future__ import annotations

import importlib
import os
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

try:  # normal plugin package import
    from ._common import read_text_safe, yaml_load_text
except ImportError:  # pragma: no cover - flat fallback
    from _common import read_text_safe, yaml_load_text  # type: ignore

#: Default number of auto-recommended skills per worker task (surgical focus).
DEFAULT_MAX_AUTO_SKILLS = 2
#: Hard ceiling so a misconfigured value can never re-create skill dumping.
MAX_AUTO_SKILLS_CAP = 8
#: Environment override consulted when no explicit/config value is given.
MAX_AUTO_SKILLS_ENV = "HERMES_SWARM_MAX_AUTO_SKILLS"
#: Plugin meta skills that orchestrate the swarm itself; excluded from worker routing.
META_SKILLS = ("swarm", "swarm-cooperation")
#: Minimum relevance score for a skill to be recommended at all.
MIN_RELEVANCE = 0.5

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
_MAX_SCAN_DEPTH = 5
_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "if",
        "in", "into", "is", "it", "its", "of", "on", "or", "that", "the", "then",
        "this", "to", "use", "using", "with", "when", "where", "which", "who",
        "will", "you", "your", "we", "our", "can", "should", "must", "do", "does",
        "not", "no", "all", "any", "each", "how", "what", "please", "me", "my",
    }
)


# ── host skills_tool bridge ───────────────────────────────────────────────────
def _skills_tool() -> Any | None:
    """Return Hermes' public ``tools.skills_tool`` module, or ``None`` when absent."""
    for mod_name in ("tools.skills_tool",):
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        if mod is not None and callable(getattr(mod, "find_all_skills", None)):
            return mod
    return None


def discovery_source() -> str:
    """``"skills_tool"`` when the host public API is importable, else ``"fallback"``."""
    return "skills_tool" if _skills_tool() is not None else "fallback"


def _hermes_home(home: str | os.PathLike[str] | None = None) -> Path:
    if home is not None:
        return Path(home)
    raw = (os.environ.get("HERMES_HOME") or "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".hermes"


def _parse_frontmatter(text: str) -> dict[str, Any]:
    """Minimal YAML frontmatter reader (name/description/category only)."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.startswith("---"):
        return {}
    end = raw.find("\n---", 3)
    if end < 0:
        return {}
    block = raw[3:end]
    try:
        data = yaml_load_text(block, {})
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    out: dict[str, Any] = {}
    for line in block.split("\n"):
        if ":" not in line or line.lstrip().startswith(("#", "-")):
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip().strip("'\"")
        if key in ("name", "description", "category"):
            out[key] = value
    return out


def _scan_skills_root(root: Path, *, depth: int = 0) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if depth > _MAX_SCAN_DEPTH or not root.is_dir():
        return found
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return found
    skill_md = root / "SKILL.md"
    if skill_md.is_file():
        meta = _parse_frontmatter(read_text_safe(skill_md))
        name = str(meta.get("name") or root.name).strip()
        if name:
            found.append(
                {
                    "name": name,
                    "description": str(meta.get("description") or "").strip(),
                    "category": str(meta.get("category") or "").strip(),
                    "path": str(skill_md),
                }
            )
        return found
    for entry in entries:
        if entry.is_dir() and not entry.name.startswith(".") and entry.name not in ("__pycache__", "node_modules"):
            found.extend(_scan_skills_root(entry, depth=depth + 1))
    return found


def _fallback_catalog(home: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """Scan ``$HERMES_HOME/skills`` then the plugin's bundled skills, deduped by name."""
    roots: list[Path] = [_hermes_home(home) / "skills", _PLUGIN_ROOT / "skills"]
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for root in roots:
        for item in _scan_skills_root(root):
            name = str(item.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            out.append(item)
    return out


def _clean_catalog(raw: Iterable[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw or []:
        if isinstance(item, str):
            entry = {"name": item.strip(), "description": "", "category": ""}
        elif isinstance(item, Mapping):
            entry = {
                "name": str(item.get("name") or "").strip(),
                "description": str(item.get("description") or "").strip(),
                "category": str(item.get("category") or "").strip(),
            }
            if item.get("path"):
                entry["path"] = str(item["path"])
        else:
            continue
        if not entry["name"] or entry["name"] in seen:
            continue
        seen.add(entry["name"])
        out.append(entry)
    return out


def discover_skills(*, home: str | os.PathLike[str] | None = None, include_meta: bool = False) -> dict[str, Any]:
    """Discover installed skills through the public host API, falling back to a scan.

    Returns ``{"ok": bool, "source": "skills_tool"|"fallback", "skills": [...], "errors": [...]}``.
    """
    errors: list[str] = []
    tool = _skills_tool()
    source = "fallback"
    catalog: list[dict[str, Any]] = []
    if tool is not None:
        try:
            catalog = _clean_catalog(tool.find_all_skills())
            source = "skills_tool"
        except Exception as exc:  # host API failure degrades to the scanner
            errors.append(f"skills_tool_failed:{type(exc).__name__}")
            tool = None
    if source == "fallback":
        catalog = _clean_catalog(_fallback_catalog(home))
    if not include_meta:
        meta = set(META_SKILLS)
        catalog = [s for s in catalog if s["name"] not in meta]
    return {"ok": True, "source": source, "skills": catalog, "errors": errors}


# ── relevance scoring ─────────────────────────────────────────────────────────
def _tokenize(text: Any) -> list[str]:
    raw = str(text or "").lower()
    parts = re.split(r"[^a-z0-9]+", raw)
    out: list[str] = []
    for part in parts:
        if len(part) < 2 or part in _STOPWORDS:
            continue
        out.append(part)
    return out


def _stem(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    if len(token) > 5 and token.endswith("ing"):
        return token[:-3]
    return token


def _token_set(text: Any) -> set[str]:
    return {_stem(t) for t in _tokenize(text)}


def _score_skill(task_lower: str, task_tokens: set[str], skill: Mapping[str, Any]) -> tuple[float, list[str]]:
    """Deterministic relevance score for one skill; higher is more relevant."""
    name = str(skill.get("name") or "").strip()
    description = str(skill.get("description") or "")
    category = str(skill.get("category") or "")
    score = 0.0
    reasons: list[str] = []

    name_phrase = name.replace("-", " ").replace("_", " ").lower().strip()
    name_tokens = _token_set(name.replace("-", " ").replace("_", " "))
    if name_phrase and len(name_phrase) >= 3 and name_phrase in task_lower:
        score += 6.0
        reasons.append(f"name phrase '{name_phrase}'")
    matched_name = sorted(name_tokens & task_tokens)
    if matched_name:
        score += 3.0 * len(matched_name)
        reasons.append("name: " + ", ".join(matched_name))

    desc_tokens = _token_set(description)
    matched_desc = sorted(desc_tokens & task_tokens)
    if matched_desc:
        score += min(4.0, 1.0 * len(matched_desc))
        reasons.append("description: " + ", ".join(matched_desc[:6]))
    elif desc_tokens and task_tokens:
        # Prefix/stem bridge for near matches ("test" vs "testing", "route" vs "routing").
        near = sorted(
            {
                t
                for t in task_tokens
                for d in desc_tokens
                if len(t) >= 4 and len(d) >= 4 and (t.startswith(d) or d.startswith(t)) and t != d
            }
        )
        if near:
            score += 0.5 * min(3, len(near))
            reasons.append("description near: " + ", ".join(near[:4]))

    cat_tokens = _token_set(category)
    matched_cat = sorted(cat_tokens & task_tokens)
    if matched_cat:
        score += 0.5 * len(matched_cat)
        reasons.append("category: " + ", ".join(matched_cat))

    return round(score, 4), reasons


# ── configuration ─────────────────────────────────────────────────────────────
def resolve_max_auto_skills(
    value: Any = None,
    *,
    config: Mapping[str, Any] | None = None,
    default: int = DEFAULT_MAX_AUTO_SKILLS,
) -> int:
    """Resolve the auto-skill ceiling: explicit arg > config > env > default.

    ``0`` means unlimited/manual. Negative or unparseable values fall back to
    ``default``; values above ``MAX_AUTO_SKILLS_CAP`` are clamped.
    """
    raw: Any = value
    if raw is None and isinstance(config, Mapping):
        for path in (
            ("max_auto_skills",),
            ("skills", "max_auto_skills"),
            ("swarm", "max_auto_skills"),
            ("hermes-swarm", "max_auto_skills"),
            ("hermes_swarm", "max_auto_skills"),
        ):
            node: Any = config
            for key in path:
                if isinstance(node, Mapping) and key in node:
                    node = node[key]
                else:
                    node = None
                    break
            if node is not None:
                raw = node
                break
    if raw is None:
        raw = os.environ.get(MAX_AUTO_SKILLS_ENV, "")
    if isinstance(raw, bool) or raw is None:
        return int(default)
    try:
        num = int(str(raw).strip()) if not isinstance(raw, (int, float)) else int(raw)
    except Exception:
        return int(default)
    if num < 0:
        return int(default)
    return min(MAX_AUTO_SKILLS_CAP, num)


# ── surgical routing ──────────────────────────────────────────────────────────
def route_task(
    task: str,
    *,
    max_auto_skills: Any = None,
    config: Mapping[str, Any] | None = None,
    skills: Iterable[Any] | None = None,
    exclude: Iterable[str] | None = None,
    include_meta: bool = False,
    min_score: float = MIN_RELEVANCE,
    home: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Recommend the top ``max_auto_skills`` relevant skills for ``task``.

    ``skills`` may be injected (a catalog from :func:`discover_skills` or a plain list
    of names/dicts) to skip discovery. ``max_auto_skills=0`` returns every matched
    skill (manual/unlimited mode) and marks ``unlimited=True``.
    """
    try:
        limit = resolve_max_auto_skills(max_auto_skills, config=config)
        if skills is None:
            disc = discover_skills(home=home, include_meta=include_meta)
            catalog = disc["skills"]
            source = disc["source"]
            disc_errors = list(disc.get("errors") or [])
        else:
            catalog = _clean_catalog(skills)
            source = "provided"
            disc_errors = []
        task_text = str(task or "").strip()
        if not task_text:
            return {
                "ok": True,
                "task": "",
                "source": source,
                "max_auto_skills": limit,
                "unlimited": limit == 0,
                "skills": [],
                "names": [],
                "omitted": [],
                "catalog_size": len(catalog),
                "candidates_matched": 0,
                "errors": disc_errors,
            }
        excluded = {str(n) for n in (exclude or [])}
        if not include_meta:
            excluded.update(META_SKILLS)
        task_lower = task_text.lower()
        task_tokens = _token_set(task_text)
        scored: list[dict[str, Any]] = []
        for skill in catalog:
            if skill["name"] in excluded:
                continue
            score, reasons = _score_skill(task_lower, task_tokens, skill)
            if score < float(min_score) or score <= 0:
                continue
            scored.append(
                {
                    "name": skill["name"],
                    "description": skill.get("description", ""),
                    "category": skill.get("category", ""),
                    "score": score,
                    "reasons": reasons,
                }
            )
        scored.sort(key=lambda s: (-s["score"], s["name"].lower()))
        picked = scored if limit == 0 else scored[:limit]
        omitted = [s["name"] for s in scored[len(picked):]]
        for entry in picked:
            entry["reason"] = "; ".join(entry.pop("reasons", []))
        return {
            "ok": True,
            "task": task_text[:240],
            "source": source,
            "max_auto_skills": limit,
            "unlimited": limit == 0,
            "skills": picked,
            "names": [s["name"] for s in picked],
            "omitted": omitted,
            "catalog_size": len(catalog),
            "candidates_matched": len(scored),
            "errors": disc_errors,
        }
    except Exception as exc:  # fail-safe: never raise into a caller
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "skills": [], "names": []}


def format_route_hint(result: Mapping[str, Any]) -> str:
    """One compact prompt line for a work packet; empty when nothing was routed."""
    if not isinstance(result, Mapping) or not result.get("ok"):
        return ""
    picked = result.get("skills") or []
    if not picked:
        return ""
    names = ", ".join(f"{s.get('name')} (score {s.get('score')})" for s in picked)
    matched = int(result.get("candidates_matched") or len(picked))
    limit = result.get("max_auto_skills")
    suffix = "unlimited" if result.get("unlimited") else f"top {limit} of {matched}"
    return f"Skills routed ({suffix}; load only these): {names}"


# ── safe skill path resolution ────────────────────────────────────────────────
def _safe_relative_name(name: str) -> str | None:
    candidate = str(name or "").strip()
    if not candidate or candidate.startswith(("/", "\\")):
        return "Skill name must be a relative path within the skills directory."
    if ".." in candidate.replace("\\", "/").split("/"):
        return "Skill name cannot contain '..' path traversal components."
    if re.match(r"^[A-Za-z]:", candidate):
        return "Skill name must be a relative path within the skills directory."
    if not _SKILL_NAME_RE.match(candidate):
        return "Skill name contains unsupported characters."
    return None


def resolve_skill_path(name: str, *, home: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Resolve ``name`` to its ``SKILL.md`` path via the host API, then the fallback scan."""
    try:
        candidate = str(name or "").strip()
        if not candidate:
            return {"ok": False, "code": "empty_name", "error": "Skill name is required."}
        tool = _skills_tool()
        if tool is not None:
            check = getattr(tool, "skill_lookup_path_error", None)
            if callable(check):
                err = check(candidate)
                if err:
                    return {"ok": False, "code": "unsafe_skill_name", "error": str(err)}
            locate = getattr(tool, "locate_skill", None)
            dirs_fn = getattr(tool, "skill_search_dirs", None)
            if callable(locate) and callable(dirs_fn):
                try:
                    roots, _active = dirs_fn()
                except Exception:
                    roots = None
                if roots:
                    try:
                        result = locate(candidate, None, roots)
                    except Exception as exc:
                        result = (f"locate_failed:{type(exc).__name__}", None, None)
                    if isinstance(result, tuple) and len(result) == 3:
                        error_json, skill_dir, skill_md = result
                        if error_json:
                            return {"ok": False, "code": "skill_not_found", "error": str(error_json)[:300]}
                        if skill_md:
                            return {
                                "ok": True,
                                "source": "skills_tool",
                                "name": candidate,
                                "path": str(skill_md),
                                "dir": str(skill_dir or Path(str(skill_md)).parent),
                            }
        safe_err = _safe_relative_name(candidate)
        if safe_err:
            return {"ok": False, "code": "unsafe_skill_name", "error": safe_err}
        normalized = candidate.replace("\\", "/").strip("/")
        for root in (_hermes_home(home) / "skills", _PLUGIN_ROOT / "skills"):
            if not root.is_dir():
                continue
            direct = root / normalized / "SKILL.md"
            if direct.is_file():
                return {"ok": True, "source": "fallback", "name": candidate, "path": str(direct), "dir": str(direct.parent)}
            for entry in _scan_skills_root(root):
                if entry["name"] == candidate:
                    path = Path(entry.get("path") or "")
                    if path.is_file():
                        return {"ok": True, "source": "fallback", "name": candidate, "path": str(path), "dir": str(path.parent)}
        return {"ok": False, "code": "skill_not_found", "error": f"Skill '{candidate}' not found."}
    except Exception as exc:
        return {"ok": False, "code": "error", "error": f"{type(exc).__name__}: {exc}"}


__all__ = [
    "DEFAULT_MAX_AUTO_SKILLS",
    "MAX_AUTO_SKILLS_CAP",
    "MAX_AUTO_SKILLS_ENV",
    "META_SKILLS",
    "discover_skills",
    "discovery_source",
    "format_route_hint",
    "resolve_max_auto_skills",
    "resolve_skill_path",
    "route_task",
]

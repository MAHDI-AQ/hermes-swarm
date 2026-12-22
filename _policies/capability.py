"""Write/shell/publish capability policy: path globs, clamps, toolsets, model routing.

Split out of the former monolithic ``policies.py``; the thin module facade
re-exports these names unchanged.
"""
from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config as _config
from . import profiles as _profiles
from .profiles import RoleProfile

try:
    from .. import path_utils as _path_utils
except ImportError:  # bare (path-loaded) import: fall back to a top-level sibling import
    try:
        import path_utils as _path_utils  # type: ignore[no-redef]
    except ImportError:
        _path_utils = None


_VIRTUAL_FILE_EXT_RE = re.compile(r"\.[a-z][a-z0-9]{0,9}$")


@dataclass(frozen=True)
class EffectiveWritePolicy:
    """Resolved runtime write and shell posture for a spawned/woken teammate."""

    can_write: bool
    can_mutating_shell: bool
    write_paths: tuple[str, ...]
    review_paths: tuple[str, ...]
    read_only: bool
    profile_name: str
    clamped: bool = False


@dataclass(frozen=True)
class EffectiveCapabilities:
    """Unified effective capability resolution across write paths, review paths, worktrees, scratch, and publish."""

    profile_name: str
    can_manage: bool
    can_write: bool
    can_mutating_shell: bool
    can_judge: bool
    read_only: bool
    write_paths: tuple[str, ...]
    review_paths: tuple[str, ...]
    record_paths: tuple[str, ...]
    allowed_paths: tuple[str, ...]
    publish_roots: tuple[str, ...]
    worktree_path: str = ""
    scratch_dir: str = ""
    isolation_mode: str = "auto"
    toolsets: tuple[str, ...] = ()
    inherited_mcp: tuple[str, ...] = ()
    dropped_toolsets: tuple[str, ...] = ()
    dropped_mcp: tuple[str, ...] = ()
    not_in_role_profile: tuple[str, ...] = ()
    clamped: bool = False

    def can_publish_path(self, candidate: str, *, project_roots: Any = None) -> bool:
        return is_publish_path_allowed(
            candidate,
            publish_roots=self.publish_roots,
            write_paths=self.write_paths,
            allowed_paths=self.allowed_paths,
            review_paths=self.review_paths,
            worktree_path=self.worktree_path,
            scratch_dir=self.scratch_dir,
            project_roots=project_roots,
        )


def _is_lane_scratch_path(raw_p: str, segs: list[str]) -> bool:
    """Return True for per-lane scratch dirs under cache/scratch or sessions/<owner>/scratch."""
    if len(segs) < 4:
        return False
    for i in range(len(segs) - 3):
        if segs[i] == "cache" and segs[i + 1] == "scratch":
            tail = segs[i + 2 :]
            return len(tail) >= 2 and all(s and s not in (".", "..") and not any(ch in s for ch in "*?[") for s in tail[:2])
        if segs[i] == "sessions" and i + 2 < len(segs) and segs[i + 2] == "scratch":
            tail = segs[i + 3 :]
            return len(tail) >= 1 and all(s and s not in (".", "..") and not any(ch in s for ch in "*?[") for s in tail[:2])
    return False


def _looks_like_file_path(raw_p: str, base_lower: str) -> bool:
    """Distinguish concrete file paths from directory roots without requiring disk presence."""
    if not base_lower:
        return False
    try:
        cand = Path(raw_p)
        if cand.exists():
            return not cand.is_dir()
    except Exception:
        pass
    if base_lower.startswith("."):
        return False
    return bool(_VIRTUAL_FILE_EXT_RE.search(base_lower))


def _is_coord_doc_name(base_lower: str) -> bool:
    if base_lower in ("readme.md", "spec.md", "plan.md", "report.md", "brief.md", "rubric.md"):
        return True
    return base_lower.endswith(".md")


def _normalize_clamp_posix(raw_p: str) -> tuple[str, bool]:
    """Normalize slashes and collapse '..' safely; reject escaping relative traversal."""
    p_fwd = str(raw_p or "").strip().replace("\\", "/")
    if not p_fwd:
        return "", True
    if any(ch in p_fwd for ch in "*?[") and ".." in p_fwd.split("/"):
        return "", True
    if len(p_fwd) >= 2 and p_fwd[1] == ":" and p_fwd[0].isalpha():
        drive, rest = p_fwd[:2], p_fwd[2:] or "/"
        norm_rest = posixpath.normpath(rest)
        if not norm_rest.startswith("/"):
            norm_rest = "/" + norm_rest
        norm = drive + ("/" if norm_rest == "/" else norm_rest.rstrip("/"))
        return norm, False
    norm = posixpath.normpath(p_fwd)
    if norm == ".." or norm.startswith("../"):
        return "", True
    return norm, False


def _norm_glob_str(raw: str, *, case_insensitive: bool | None = None) -> str:
    txt = str(raw or "").strip().replace("\\", "/")
    while txt.startswith("./"):
        txt = txt[2:]
    if txt != "/" and txt.endswith("/"):
        txt = txt.rstrip("/")
    ci = (os.name == "nt") if case_insensitive is None else bool(case_insensitive)
    return txt.lower() if ci else txt


def _glob_segments_match(pat_segs: list[str], path_segs: list[str]) -> bool:
    pi = si = 0
    memo: dict[tuple[int, int], bool] = {}

    def _dp(i: int, j: int) -> bool:
        key = (i, j)
        if key in memo:
            return memo[key]
        if i == len(pat_segs) and j == len(path_segs):
            res = True
        elif i == len(pat_segs):
            res = False
        elif pat_segs[i] == "**":
            res = _dp(i + 1, j) or (j < len(path_segs) and _dp(i, j + 1))
        elif j == len(path_segs):
            res = False
        else:
            res = fnmatch.fnmatchcase(path_segs[j], pat_segs[i]) and _dp(i + 1, j + 1)
        memo[key] = res
        return res

    return _dp(pi, si)


def match_path_glob(path: str, pattern: str, *, case_insensitive: bool | None = None) -> bool:
    """Cross-OS segment-aware glob matching supporting '**', '*', '?', and case-insensitive nt/record globs."""
    ci = (os.name == "nt") if case_insensitive is None else bool(case_insensitive)
    p = _norm_glob_str(path, case_insensitive=ci)
    pat = _norm_glob_str(pattern, case_insensitive=ci)
    if not p or not pat:
        return False
    if pat in ("*", "**", "."):
        return True
    if p == pat:
        return True
    pat_segs = [s for s in pat.split("/") if s]
    path_segs = [s for s in p.split("/") if s]
    if _glob_segments_match(pat_segs, path_segs):
        return True
    if not any(ch in pat for ch in "*?["):
        pref = pat + "/"
        if p.startswith(pref):
            return True
    return False


def _matches_any_glob(norm_path: str, patterns: tuple[str, ...]) -> bool:
    return any(match_path_glob(norm_path, pat, case_insensitive=True) for pat in patterns if pat)


def _clamp_coordinator_paths(paths: tuple[str, ...], *, record_paths: Any = None) -> tuple[str, ...]:
    """Restrict coordinator/lead allowed_paths to coordination docs, explicit record_paths/record_globs, and scratch."""
    rec_override = _config._RECORD_GLOBS_OVERRIDE or ()
    rec_explicit = _config._coerce_str_tuple(record_paths)
    active_rec_globs = tuple(dict.fromkeys((*rec_override, *rec_explicit)))
    coord_globs = tuple(dict.fromkeys((*_profiles._COORDINATOR_COORD_GLOBS, *active_rec_globs)))
    out: list[str] = []
    for raw_p in paths:
        norm, rejected = _normalize_clamp_posix(raw_p)
        if rejected or not norm:
            continue
        root_clean = "/" if norm == "/" else norm.rstrip("/")
        segs = [s for s in root_clean.lower().split("/") if s]
        if _is_lane_scratch_path(norm, segs) or ".swarm" in segs:
            out.append(norm)
            continue
        if norm in (".", "./", "*", "**", "./**") or root_clean == ".":
            out.extend(coord_globs)
            continue
        base = segs[-1] if segs else ""
        has_wild = any(ch in norm for ch in "*?[")
        if "docs" in segs:
            if has_wild or _looks_like_file_path(norm, base):
                out.append(norm)
            else:
                out.append(f"{root_clean}/**")
            continue
        if _is_coord_doc_name(base):
            out.append(norm)
            continue
        if active_rec_globs and _matches_any_glob(norm, active_rec_globs):
            out.append(norm)
            continue
        if has_wild or _looks_like_file_path(norm, base):
            continue
        prefix = "/" if root_clean == "/" else (f"{root_clean}/" if root_clean else "")
        out.extend(f"{prefix}{pat}" for pat in coord_globs)
    if rec_explicit:
        for rp in rec_explicit:
            norm_rp, rejected = _normalize_clamp_posix(rp)
            if not rejected and norm_rp:
                out.append(norm_rp)
    return tuple(dict.fromkeys(out))


def resolve_effective_write_policy(
    profile: RoleProfile | str,
    *,
    allowed_paths: Any = None,
    read_only: bool | None = None,
    allow_code_writes: bool = False,
    record_paths: Any = None,
    can_write: bool | None = None,
    can_shell: bool | None = None,
    can_judge: bool | None = None,
) -> EffectiveWritePolicy:
    """Compute effective write & mutating-shell rights given role profile + scope/capability overrides."""
    prof = profile if isinstance(profile, _profiles.RoleProfile) else _profiles.resolve_role_profile(str(profile or ""))
    paths = _config._coerce_str_tuple(allowed_paths)
    rec_paths = _config._coerce_str_tuple(record_paths)
    eff_judge = bool(prof.can_judge) if can_judge is None else bool(can_judge)
    eff_ro_default = bool(eff_judge or not prof.allow_write_by_default)
    if eff_judge:
        # B3 judge separation: a can_judge role is read-only regardless of read_only=False,
        # can_write=True, or any allowed_paths the caller supplies. A verifier that can edit
        # the code it judges is not a verifier.
        return EffectiveWritePolicy(
            can_write=False,
            can_mutating_shell=False,
            write_paths=(),
            review_paths=paths,
            read_only=True,
            profile_name=prof.name,
        )
    if read_only is True or can_write is False:
        return EffectiveWritePolicy(
            can_write=False,
            can_mutating_shell=False,
            write_paths=(),
            review_paths=paths,
            read_only=True,
            profile_name=prof.name,
        )
    if _profiles.is_coordinator_role(prof.name) and not allow_code_writes:
        if paths:
            clamped = _clamp_coordinator_paths(paths, record_paths=rec_paths)
            if not clamped:
                return EffectiveWritePolicy(
                    can_write=False,
                    can_mutating_shell=False,
                    write_paths=(),
                    review_paths=paths,
                    read_only=True,
                    profile_name=prof.name,
                    clamped=True,
                )
            eff_shell = False if can_shell is None else bool(can_shell)
            return EffectiveWritePolicy(
                can_write=True,
                can_mutating_shell=eff_shell,
                write_paths=clamped,
                review_paths=(),
                read_only=False,
                profile_name=prof.name,
                clamped=True,
            )
        base_coord = tuple(prof.default_path_globs) or _profiles._COORDINATOR_COORD_GLOBS
        extra_rec = (*(_config._RECORD_GLOBS_OVERRIDE or ()), *rec_paths)
        eff_coord_paths = tuple(dict.fromkeys((*base_coord, *extra_rec))) if extra_rec else base_coord
        eff_shell = False if can_shell is None else bool(can_shell)
        return EffectiveWritePolicy(
            can_write=True,
            can_mutating_shell=eff_shell,
            write_paths=eff_coord_paths,
            review_paths=(),
            read_only=False,
            profile_name=prof.name,
            clamped=True,
        )
    explicit_write_unlock = (read_only is False) or (can_write is True)
    # v0.36.1 (Bug #2): analyst stays read-only by default when NO paths are given
    # (allow_write_by_default=False), but unlocks scoped writes ONLY when explicit
    # deliverable paths=[...] are supplied and read_only is not True.
    analyst_path_unlock = bool(paths) and prof.name == "analyst" and prof.allow_scoped_write and (read_only is not True)
    can_scoped = (
        bool(paths)
        and (prof.allow_write_by_default or prof.allow_scoped_write or explicit_write_unlock)
        and (not eff_ro_default or explicit_write_unlock or analyst_path_unlock)
    )
    if can_scoped:
        eff_shell = bool(prof.allow_mutating_shell_by_default or prof.allow_scoped_shell) if can_shell is None else bool(can_shell)
        return EffectiveWritePolicy(
            can_write=True,
            can_mutating_shell=eff_shell,
            write_paths=tuple(dict.fromkeys((*paths, *_config.record_globs(), *rec_paths))),
            review_paths=(),
            read_only=False,
            profile_name=prof.name,
        )
    if (prof.allow_write_by_default and not eff_ro_default) or explicit_write_unlock:
        base_globs = tuple(prof.default_path_globs) or ("**",)
        if "**" not in base_globs:
            extra_rec = (*(_config._RECORD_GLOBS_OVERRIDE or ()), *rec_paths)
            eff_globs = tuple(dict.fromkeys((*base_globs, *extra_rec))) if extra_rec else base_globs
        else:
            eff_globs = base_globs
        eff_shell = bool(prof.allow_mutating_shell_by_default) if can_shell is None else bool(can_shell)
        return EffectiveWritePolicy(
            can_write=True,
            can_mutating_shell=eff_shell,
            write_paths=eff_globs,
            review_paths=(),
            read_only=False,
            profile_name=prof.name,
        )
    return EffectiveWritePolicy(
        can_write=False,
        can_mutating_shell=False,
        write_paths=(),
        review_paths=paths,
        read_only=True,
        profile_name=prof.name,
    )


def _expand_parent_toolsets(parent_set: set[str]) -> set[str]:
    expanded = set(parent_set)
    try:
        from agent.subagents.toolsets import _expand_parent_toolsets as _hermes_expand

        expanded.update(_hermes_expand(set(parent_set)))
    except Exception:
        pass
    return expanded


def intersect_toolsets(
    requested: tuple[str, ...] | list[str],
    parent_enabled: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None,
) -> tuple[str, ...]:
    """Intersect requested toolsets with parent_enabled (composite-aware and case-insensitive)."""
    req = tuple(str(t).strip() for t in requested if str(t).strip())
    if parent_enabled is None:
        return req
    parent_set = {str(t).strip() for t in parent_enabled if str(t).strip()}
    if not parent_set:
        return ()
    expanded_low = {t.lower() for t in _expand_parent_toolsets(parent_set)}
    return tuple(t for t in req if t.lower() in expanded_low)


# ── TOOL-01: parent MCP toolset inheritance ───────────────────────────────────
#
# A spawned lane is a *worker*, not a hermetically sealed process: the user armed the
# parent session with MCP servers (Jira, Cloudflare, a KB, Playwright) precisely so the
# work could reach them. Dropping every ``mcp-*`` toolset at the spawn boundary made a
# teammate rediscover the task without the tools the parent was given, and a lane that
# cannot call ``mcp__jira__jql_search`` cannot do the research it was spawned for.
#
# Inheritance is therefore the default. Restriction happens at exactly one place: an
# explicit ``toolsets=[...]`` on the step/spawn, which is the caller saying "only these".
# Mutation safety is not lost by inheriting — ``pre_tool`` classifies every MCP tool
# (unknown tools default to mutating) and refuses/approves mutating MCP calls for a
# read-only judge, so a judge inherits *read* reach without inheriting write reach.

#: ``mcp-foo``, ``mcp__foo``, ``mcp.foo`` — every spelling the host/MCP bridges emit.
MCP_TOOLSET_RE = re.compile(r"^mcp(?:[-_.]|__)", re.IGNORECASE)


def is_mcp_toolset(name: Any) -> bool:
    """True for an MCP server toolset name (``mcp-*`` / ``mcp__*`` / ``mcp.*``)."""
    return bool(MCP_TOOLSET_RE.match(str(name or "").strip()))


def parent_mcp_toolsets(parent_toolsets: Any) -> tuple[str, ...]:
    """The parent's MCP toolsets, in their original order, de-duplicated."""
    parent = _config._coerce_str_tuple(parent_toolsets)
    return tuple(dict.fromkeys(t for t in parent if is_mcp_toolset(t)))


def inherited_mcp_toolsets(
    profile: RoleProfile | str,
    parent_toolsets: Any,
    *,
    explicit_toolsets: Any = None,
) -> tuple[str, ...]:
    """Parent MCP toolsets the child inherits (all of them unless explicitly restricted)."""
    mcp_parent = parent_mcp_toolsets(parent_toolsets)
    if not mcp_parent:
        return ()
    explicit = _config._coerce_str_tuple(explicit_toolsets)
    if explicit:
        allowed = {t.lower() for t in explicit}
        return tuple(t for t in mcp_parent if t.lower() in allowed)
    return tuple(mcp_parent)


def dropped_parent_toolsets(
    profile: RoleProfile | str,
    parent_toolsets: Any,
    *,
    explicit_toolsets: Any = None,
) -> tuple[str, ...]:
    """Parent toolsets the child does **not** receive (expanded, case-insensitive)."""
    parent = _config._coerce_str_tuple(parent_toolsets)
    if not parent:
        return ()
    prof = profile if isinstance(profile, _profiles.RoleProfile) else _profiles.resolve_role_profile(str(profile or ""))
    effective_raw = resolve_child_toolsets(prof, parent_toolsets=parent, explicit_toolsets=explicit_toolsets)
    effective_low = {t.lower() for t in _expand_parent_toolsets(set(effective_raw))}
    banned_low = {"delegate_task"} if prof.can_manage else {"delegate_task", "swarm-manage"}
    out = [t for t in parent if t.lower() not in effective_low and t.lower() not in banned_low]
    return tuple(dict.fromkeys(out))


def dropped_parent_toolsets_breakdown(
    profile: RoleProfile | str,
    parent_toolsets: Any,
    *,
    explicit_toolsets: Any = None,
) -> dict[str, list[str]]:
    """Split dropped parent toolsets into ``dropped_mcp`` vs ``not_in_role_profile``."""
    dropped = dropped_parent_toolsets(profile, parent_toolsets, explicit_toolsets=explicit_toolsets)
    return {
        "dropped_toolsets": list(dropped),
        "dropped_mcp": [t for t in dropped if is_mcp_toolset(t)],
        "not_in_role_profile": [t for t in dropped if not is_mcp_toolset(t)],
    }


def is_browser_tool_name(tool_name: Any) -> bool:
    """True for ``browser_exec`` and any ``browser_*`` tool name."""
    low = str(tool_name or "").strip().lower()
    return bool(low == "browser_exec" or low.startswith("browser_"))


def is_browser_tool_allowed(
    tool_name: Any,
    profile: RoleProfile | str | None = None,
    *,
    allowed_toolsets: Any = None,
    is_owner: bool = False,
) -> bool:
    """Enforce ``browser_*`` tools against ``allowed_toolsets`` for non-owners."""
    if not is_browser_tool_name(tool_name) or is_owner:
        return True
    if allowed_toolsets is not None:
        ts = {str(t).strip().lower() for t in _config._coerce_str_tuple(allowed_toolsets) if str(t).strip()}
        return "browser" in ts
    if profile is None:
        return False
    prof = profile if isinstance(profile, _profiles.RoleProfile) else _profiles.resolve_role_profile(str(profile or ""))
    return "browser" in {str(t).strip().lower() for t in (prof.allowed_toolsets or ())}


def check_toolset_access(
    tool_name: Any,
    profile: RoleProfile | str | None = None,
    *,
    allowed_toolsets: Any = None,
    is_owner: bool = False,
) -> tuple[bool, str]:
    """Return ``(allowed, reason)`` enforcing toolset gates (currently ``browser_*`` for non-owners)."""
    if not is_browser_tool_allowed(
        tool_name, profile, allowed_toolsets=allowed_toolsets, is_owner=is_owner
    ):
        role_lbl = (
            profile.name
            if isinstance(profile, _profiles.RoleProfile)
            else str(profile or "seat")
        )
        return False, f"'{tool_name}' requires the 'browser' toolset (not allowed for {role_lbl})."
    return True, ""


def toolset_inheritance_report(
    profile: RoleProfile | str,
    parent_toolsets: Any = None,
    *,
    explicit_toolsets: Any = None,
) -> dict[str, list[str]]:
    """Resolve one spawn's toolset inheritance for the ``hive_spawn`` output.

    ``inherited_mcp`` is the parent MCP reach the child actually got; ``dropped_toolsets``
    is everything the parent had that the child did not, split into ``dropped_mcp`` and
    ``not_in_role_profile``.
    """
    prof = profile if isinstance(profile, _profiles.RoleProfile) else _profiles.resolve_role_profile(str(profile or ""))
    toolsets = resolve_child_toolsets(prof, parent_toolsets=parent_toolsets, explicit_toolsets=explicit_toolsets)
    breakdown = dropped_parent_toolsets_breakdown(prof, parent_toolsets, explicit_toolsets=explicit_toolsets)
    return {
        "toolsets": list(toolsets),
        "inherited_mcp": [t for t in toolsets if is_mcp_toolset(t)],
        "dropped_toolsets": breakdown["dropped_toolsets"],
        "dropped_mcp": breakdown["dropped_mcp"],
        "not_in_role_profile": breakdown["not_in_role_profile"],
    }


def resolve_child_toolsets(
    profile: RoleProfile | str,
    parent_toolsets: Any = None,
    *,
    explicit_toolsets: Any = None,
) -> tuple[str, ...]:
    """Narrow child toolsets to profile.allowed_toolsets (or explicit_toolsets) + inherited MCP + swarm toolsets."""
    prof = profile if isinstance(profile, _profiles.RoleProfile) else _profiles.resolve_role_profile(str(profile or ""))
    req_swarm = ("swarm-leaf", "swarm-collab", "swarm-manage") if prof.can_manage else ("swarm-leaf", "swarm-collab")
    banned = {"delegate_task"} if prof.can_manage else {"delegate_task", "swarm-manage"}

    explicit = _config._coerce_str_tuple(explicit_toolsets)
    parent = _config._coerce_str_tuple(parent_toolsets) if parent_toolsets is not None else None

    if explicit:
        picked = [t for t in explicit if t not in banned]
        if parent is not None:
            expanded = _expand_parent_toolsets(set(parent))
            picked = [t for t in picked if t in expanded]
        merged = [t for t in (*picked, *req_swarm) if t not in banned]
        return tuple(dict.fromkeys(merged))

    if parent is not None:
        narrowed = [t for t in intersect_toolsets(prof.allowed_toolsets, parent) if t not in banned]
        # TOOL-01: `skills` is a read-only discovery baseline (skills_list/skill_view). A parent
        # session that predates the toolset name, or whose own list is narrow, must not make the
        # child blind to the user's skill library — only an explicit toolsets=[...] may.
        if _profiles._REQUIRED_SKILLS_TOOLSET not in narrowed:
            narrowed.insert(len(narrowed), _profiles._REQUIRED_SKILLS_TOOLSET)
        # TOOL-01: MCP servers the parent is running follow the child unless restricted above.
        inherited_mcp = [t for t in parent_mcp_toolsets(parent) if t not in narrowed and t not in banned]
        merged = [t for t in (*narrowed, *inherited_mcp, *req_swarm) if t not in banned]
        return tuple(dict.fromkeys(merged))

    base = [t for t in (*prof.allowed_toolsets, *req_swarm) if t not in banned]
    return tuple(dict.fromkeys(base))


def disallowed_parent_mcp_toolsets(
    parent_toolsets: Any,
    profile: RoleProfile | str,
    *,
    explicit_toolsets: Any = None,
) -> tuple[str, ...]:
    """Parent MCP toolsets to disable on the child — only under an explicit ``toolsets=[...]``.

    TOOL-01 flipped the default from *drop* to *inherit*: with no explicit restriction the
    child keeps every parent MCP server (and ``pre_tool`` keeps gating mutations), so this
    returns ``()``. The function stays because it is the child launcher's ``disabled_toolsets``
    input: it now names exactly the servers an explicit restriction excluded.
    """
    parent = _config._coerce_str_tuple(parent_toolsets)
    if not parent:
        return ()
    explicit = _config._coerce_str_tuple(explicit_toolsets)
    if not explicit:
        return ()
    allowed = {t.lower() for t in explicit}
    return tuple(dict.fromkeys(t for t in parent if is_mcp_toolset(t) and t.lower() not in allowed))


def _concrete_dir_from_pattern(raw_pat: str, project_roots: tuple[str, ...]) -> list[str]:
    pat = str(raw_pat or "").strip()
    if not pat:
        return []
    fwd = pat.replace("\\", "/")
    if "*" in fwd or "?" in fwd or "[" in fwd:
        cut = len(fwd)
        for ch in "*?[":
            idx = fwd.find(ch)
            if idx != -1 and idx < cut:
                cut = idx
        prefix = fwd[:cut]
        last_sep = prefix.rfind("/")
        prefix = prefix[:last_sep] if last_sep != -1 else ""
        if not prefix or prefix in (".", ".."):
            return []
        fwd = prefix
    if fwd in (".", "./"):
        return list(project_roots)
    p = Path(fwd)
    if p.is_absolute() or (len(fwd) >= 2 and fwd[1] == ":" and fwd[0].isalpha()):
        cand = p.parent if _looks_like_file_path(fwd, p.name.lower()) else p
        return [str(cand)]
    if not project_roots:
        return []
    out: list[str] = []
    for root in project_roots:
        base = Path(root)
        joined = base / fwd
        cand = joined.parent if _looks_like_file_path(str(joined), joined.name.lower()) else joined
        out.append(str(cand))
    return out


def _is_unsafe_bus_internal_path(candidate: str) -> bool:
    fwd = str(candidate or "").strip().replace("\\", "/").lower()
    if not fwd:
        return True
    if any(seg in fwd for seg in ("swarm_bus.db", "session_lineage.db", "playbooks.db", "/swarm.db")):
        return True
    if "/swarm-bus/sessions/" in fwd and "/scratch/" not in fwd and "/blobs/" not in fwd:
        return True
    return False


def is_publish_path_allowed(
    candidate: str,
    *,
    publish_roots: tuple[str, ...] = (),
    write_paths: tuple[str, ...] = (),
    allowed_paths: tuple[str, ...] = (),
    review_paths: tuple[str, ...] = (),
    worktree_path: str = "",
    scratch_dir: str = "",
    project_roots: Any = None,
) -> bool:
    """Return True if candidate is safe and authorized for artifact publishing under unified policy."""
    raw = str(candidate or "").strip()
    if not raw or "\x00" in raw or _is_unsafe_bus_internal_path(raw):
        return False
    p_fwd = raw.replace("\\", "/")
    if ".." in [seg for seg in p_fwd.split("/") if seg]:
        try:
            resolved = Path(raw).resolve()
        except Exception:
            return False
    else:
        try:
            resolved = Path(raw).resolve()
        except Exception:
            resolved = Path(os.path.abspath(raw))
    if _path_utils is not None:
        is_within = _path_utils.is_within_root
    else:
        def is_within(path_v: str | os.PathLike[str], root_v: str | os.PathLike[str]) -> bool:
            try:
                rp = Path(path_v).resolve()
                rr = Path(root_v).resolve()
                return rp == rr or rr in rp.parents
            except Exception:
                return False

    for root in (*publish_roots, worktree_path, scratch_dir, *_config._coerce_str_tuple(project_roots)):
        if root and is_within(resolved, root):
            return True

    proj_list = _config._coerce_str_tuple(project_roots)
    rel_candidates: list[str] = [p_fwd]
    for pr in proj_list:
        try:
            rel = resolved.relative_to(Path(pr).resolve()).as_posix()
            rel_candidates.append(rel)
        except Exception:
            pass
    for pat in (*write_paths, *allowed_paths, *review_paths):
        if any(match_path_glob(rc, pat, case_insensitive=(os.name == "nt")) for rc in rel_candidates):
            return True
    return False


def resolve_effective_capabilities(
    profile: RoleProfile | str,
    *,
    allowed_paths: Any = None,
    review_paths: Any = None,
    record_paths: Any = None,
    worktree_path: str = "",
    scratch_dir: str = "",
    project_roots: Any = None,
    read_only: bool | None = None,
    can_write: bool | None = None,
    can_shell: bool | None = None,
    can_judge: bool | None = None,
    allow_code_writes: bool = False,
    isolation_mode: str = "auto",
    parent_toolsets: Any = None,
    explicit_toolsets: Any = None,
) -> EffectiveCapabilities:
    """Resolve unified write, review, worktree, scratch, publish-root, and toolset capabilities."""
    prof = profile if isinstance(profile, _profiles.RoleProfile) else _profiles.resolve_role_profile(str(profile or ""))
    eff_judge = bool(prof.can_judge) if can_judge is None else bool(can_judge)
    raw_allowed = _config._coerce_str_tuple(allowed_paths)
    raw_review = _config._coerce_str_tuple(review_paths)
    raw_record = _config._coerce_str_tuple(record_paths)
    proj_tuple = _config._coerce_str_tuple(project_roots)

    eff_write = resolve_effective_write_policy(
        prof,
        allowed_paths=raw_allowed or None,
        read_only=read_only,
        allow_code_writes=allow_code_writes,
        record_paths=raw_record or None,
        can_write=can_write,
        can_shell=can_shell,
        can_judge=can_judge,
    )
    merged_review = tuple(dict.fromkeys((*eff_write.review_paths, *raw_review)))
    pub_roots_list: list[str] = []
    if worktree_path:
        pub_roots_list.append(str(worktree_path).strip())
    if scratch_dir:
        pub_roots_list.append(str(scratch_dir).strip())
    pub_roots_list.extend(proj_tuple)
    for pat in (*eff_write.write_paths, *raw_allowed, *merged_review, *raw_record):
        pub_roots_list.extend(_concrete_dir_from_pattern(pat, proj_tuple))
    pub_roots = tuple(dict.fromkeys(r for r in pub_roots_list if r))

    toolsets = resolve_child_toolsets(prof, parent_toolsets=parent_toolsets, explicit_toolsets=explicit_toolsets)
    iso = str(isolation_mode or "auto").strip().lower()
    if iso not in _config.CONFIG_CHOICES["isolation_mode"]:
        iso = "auto"

    breakdown = dropped_parent_toolsets_breakdown(prof, parent_toolsets, explicit_toolsets=explicit_toolsets)
    return EffectiveCapabilities(
        profile_name=prof.name,
        can_manage=bool(prof.can_manage),
        can_write=bool(eff_write.can_write),
        can_mutating_shell=bool(eff_write.can_mutating_shell),
        can_judge=eff_judge,
        read_only=bool(eff_write.read_only),
        write_paths=eff_write.write_paths,
        review_paths=merged_review,
        record_paths=raw_record,
        allowed_paths=raw_allowed,
        publish_roots=pub_roots,
        worktree_path=str(worktree_path or "").strip(),
        scratch_dir=str(scratch_dir or "").strip(),
        isolation_mode=iso,
        toolsets=toolsets,
        inherited_mcp=tuple(t for t in toolsets if is_mcp_toolset(t)),
        dropped_toolsets=tuple(breakdown["dropped_toolsets"]),
        dropped_mcp=tuple(breakdown["dropped_mcp"]),
        not_in_role_profile=tuple(breakdown["not_in_role_profile"]),
        clamped=bool(eff_write.clamped),
    )


# ── Wave 2.3: unknown / third-party tool posture ──────────────────────────────
#
# A tool the swarm has never modelled has no capability declaration: nothing here
# knows whether ``mcp__jira__delete_issue`` reads or writes. The safe default is
# *mutating*, because a missing declaration is indistinguishable from a write and an
# unmodelled write on a vision-only Primary or a read-only judge is exactly the
# failure this gate exists to prevent. Only two things buy a read-only verdict: the
# tool's own metadata (``readOnlyHint=True``) or a strict read-only verb prefix.

#: Host built-in tool names the plugin already models (shell/write/read/delegate/web).
HOST_BUILTIN_TOOL_NAMES = frozenset(
    {
        # shell / process
        "terminal", "bash", "execute_code", "process_manage", "run_job",
        # structured file writes
        "write_file", "edit_file", "multi_edit", "apply_patch", "create_file",
        "notebook_edit", "str_replace", "patch", "move_file", "copy_file", "delete_file",
        # structured reads
        "read_file", "view_file", "read_media", "vision_analyze", "search_files",
        "grep", "find_files", "list_dir", "list_directory", "glob", "glob_files",
        "dir", "tree", "read_many_files", "read_terminal", "read_window_below",
        # web / browser
        "web_search", "web_extract", "browser_exec", "browser_vault", "capture_screenshot",
        "page_info", "js", "fill_input", "click_at_xy", "goto_url", "new_tab", "wait_for_load",
        "cdp", "ensure_real_tab",
        # orchestration / discovery
        "delegate_task", "tool_search", "tool_describe", "tool_call", "skill_view",
        "skill_manage", "skills_list", "todo_list", "session_search", "hive_submit",
        "hive_post", "hive_inbox", "hive_memory", "hive_artifact", "hive_review",
        "hive_task", "hive_scope", "hive_spawn",
        # host agent-loop + profile tools
        "memory", "notes", "user_device", "computer_use", "react_to_message",
        "vision_locate", "vision_locate_many", "read_media", "calendar", "email",
        "chat", "run_job",
        # desktop / cockpit (in-process, non-hermes-swarm)
        "annotate_preview", "close_terminal", "desktop_preview", "drive_preview",
        "focus_pane", "set_theme", "show_tip", "emit_metric", "emit_event",
    }
)

#: A strict read-only verb allowlist: an unknown tool may prove itself harmless by name.
READ_ONLY_TOOL_VERB_PREFIXES: tuple[str, ...] = ("get_", "list_", "read_", "search_")

#: TOOL-02: read verbs matched on ``_`` / ``__`` token boundaries *anywhere* in a name.
#:
#: MCP server tools are namespaced ``mcp__<server>__<verb>_<noun>`` (or a connector's
#: ``<server>_<verb>_<noun>``), so the verb is rarely at the front and a prefix test missed
#: ``mcp__jira__jql_search`` and ``cloudflare_search_docs`` — both of which are pure reads
#: that then demanded a Tier-3 approval just to search. Segment matching looks at every
#: token, which is the spelling the MCP spec actually produces.
READ_ONLY_TOOL_VERB_SEGMENTS: frozenset[str] = frozenset(
    {
        "get", "list", "read", "search", "find", "fetch", "describe", "inspect", "query",
        "view", "show", "count", "lookup", "resolve", "head", "peek", "exists", "stat",
    }
)

#: TOOL-02: a mutating token anywhere in the name outranks a read token.
#:
#: ``search_and_replace``, ``get_or_create_issue`` and ``list_then_delete`` all contain a
#: read verb; only the strongest token in the name may decide, and the safe direction is
#: *mutating* (a misclassified write is a security bug, a misclassified read is friction).
MUTATING_TOOL_VERB_SEGMENTS: frozenset[str] = frozenset(
    {
        "create", "add", "update", "delete", "remove", "write", "edit", "upload", "post",
        "put", "patch", "set", "insert", "upsert", "move", "rename", "copy", "publish",
        "send", "run", "exec", "execute", "apply", "merge", "commit", "push", "deploy",
        "trigger", "drop", "clear", "purge", "revoke", "grant", "install", "uninstall",
        "save", "append", "mkdir", "touch", "replace",
        "destroy", "terminate", "kill", "wipe", "reset", "rollback", "restart",
        "stop", "start", "scale", "drain", "rm", "mv", "cp", "unlink", "chmod", "chown", "truncate",
    }
)

#: ``run_query`` / ``exec_search`` read: a runner token followed by a read noun is a read.
#: ``run_tests`` / ``exec_lint`` belong here too — a verifier's whole job is executing them.
_TOOL_RUNNER_SEGMENTS: frozenset[str] = frozenset({"run", "exec", "execute"})
_TOOL_RUNNER_READ_NOUNS: frozenset[str] = frozenset(
    {
        "query", "read", "search", "get", "list", "fetch", "find", "select",
        "test", "tests", "lint", "check", "verify", "validate", "audit", "probe", "scan",
    }
)

_TOOL_SEGMENT_SPLIT_RE = re.compile(r"_+")


def tool_name_segments(tool_name: str) -> tuple[str, ...]:
    """Split a tool name on ``_`` / ``__`` boundaries (``mcp__jira__jql_search`` → 4 tokens)."""
    raw = str(tool_name or "").strip().lower()
    if not raw:
        return ()
    return tuple(seg for seg in _TOOL_SEGMENT_SPLIT_RE.split(raw) if seg)


def tool_verb_verdict(tool_name: str) -> tuple[str, str]:
    """Classify a name by its strongest token segment: ``("read"|"mutating"|"", token)``.

    A mutating token anywhere in the name vetoes the whole name (``get_or_create_issue`` and
    ``run_tests_and_delete`` are mutating); a runner token followed by a read noun is a read
    ONLY when no other mutating segment appears (``run_query``, ``run_tests``).
    """
    segs = tool_name_segments(tool_name)
    runner_read: tuple[str, str] | None = None
    i = 0
    while i < len(segs):
        seg = segs[i]
        if seg in _TOOL_RUNNER_SEGMENTS and i + 1 < len(segs) and segs[i + 1] in _TOOL_RUNNER_READ_NOUNS:
            if runner_read is None:
                runner_read = ("read", segs[i + 1])
            i += 2
            continue
        if seg in MUTATING_TOOL_VERB_SEGMENTS:
            return "mutating", seg
        i += 1
    if runner_read is not None:
        return runner_read
    for seg in segs:
        if seg in READ_ONLY_TOOL_VERB_SEGMENTS:
            return "read", seg
    return "", ""


def tool_name_read_verb(tool_name: str) -> str:
    """Return the read verb a tool name proves (``"search"``), or ``""`` when it proves none."""
    kind, token = tool_verb_verdict(tool_name)
    return token if kind == "read" else ""

#: Third-party / server-namespaced tool spellings (MCP servers, connector bridges).
_THIRD_PARTY_TOOL_RE = re.compile(
    r"^(?:mcp__|mcp-|mcp\.|connectors__|plugin__|ext__)|__", re.IGNORECASE
)


@dataclass(frozen=True)
class ToolPosture:
    """Resolved mutability posture for one tool name.

    ``kind`` is ``"known"`` (a host built-in or hive_* tool the plugin already
    models), ``"read_only"`` (unknown, but positively proven read-only) or
    ``"mutating"`` (unknown with no proof — gated like a write). ``rule`` names the
    decision so a denial tells the caller *which* rule refused it.
    """

    kind: str
    rule: str
    reason: str
    known: bool = False
    third_party: bool = False

    @property
    def mutating(self) -> bool:
        return self.kind == "mutating"

    @property
    def read_only(self) -> bool:
        return self.kind != "mutating"


def _coerce_read_only_hint(metadata: Any) -> bool | None:
    """Read ``readOnlyHint`` from a tool metadata mapping (flat, nested, or object)."""
    if isinstance(metadata, bool):
        return metadata
    if metadata is None or isinstance(metadata, str):
        return None
    if isinstance(metadata, Mapping):
        for key in ("readOnlyHint", "read_only_hint", "readonly", "read_only", "is_read_only"):
            if key in metadata:
                val = metadata.get(key)
                if isinstance(val, bool):
                    return val
                if isinstance(val, str):
                    low = val.strip().lower()
                    if low in ("true", "1", "yes"):
                        return True
                    if low in ("false", "0", "no"):
                        return False
        for key in ("annotations", "meta", "metadata", "tool", "function", "def"):
            nested = metadata.get(key)
            hint = _coerce_read_only_hint(nested)
            if hint is not None:
                return hint
        return None
    for attr in ("readOnlyHint", "read_only_hint", "readonly", "read_only"):
        if hasattr(metadata, attr):
            val = getattr(metadata, attr)
            if isinstance(val, bool):
                return val
    return None


def tool_read_only_hint(metadata: Any) -> bool | None:
    """Public alias: ``True``/``False`` when the tool metadata declares it, else ``None``."""
    return _coerce_read_only_hint(metadata)


def is_third_party_tool_name(tool_name: str) -> bool:
    """True for an MCP/connector/plugin namespaced tool spelling (``mcp__*``, ``a__b``)."""
    return bool(_THIRD_PARTY_TOOL_RE.search(str(tool_name or "").strip()))


def classify_tool_posture(
    tool_name: str,
    *,
    metadata: Any = None,
    known_names: Any = None,
) -> ToolPosture:
    """Classify a tool as known, proven read-only, or mutating (the default).

    Unknown tools default to *mutating*; only ``readOnlyHint=True`` or a strict
    read-only verb prefix (``get_*``, ``list_*``, ``read_*``, ``search_*``) lifts
    that. ``known_names`` extends the built-in host/hive set (a caller's own
    registry) without weakening the default.
    """
    name = str(tool_name or "").strip()
    if not name:
        return ToolPosture(kind="known", rule="swarm:unknown-tool:empty", reason="no tool name")
    known = set(HOST_BUILTIN_TOOL_NAMES)
    if known_names is not None:
        with contextlib.suppress(Exception):
            known.update(str(n).strip() for n in known_names if str(n).strip())
    if name in known:
        return ToolPosture(kind="known", rule="swarm:unknown-tool:known", reason="known host tool", known=True)
    third_party = is_third_party_tool_name(name)
    hint = _coerce_read_only_hint(metadata)
    if hint is True:
        return ToolPosture(
            kind="read_only",
            rule="swarm:unknown-tool:readonly-hint",
            reason=f"'{name}' declares readOnlyHint=True",
            third_party=third_party,
        )
    if hint is False:
        # The tool declares itself mutating: a read-sounding name cannot override its own metadata.
        return ToolPosture(
            kind="mutating",
            rule="swarm:unknown-tool:mutating-hint",
            reason=f"'{name}' declares readOnlyHint=False",
            third_party=third_party,
        )
    low = name.lower()
    tail = low.rsplit("__", 1)[-1] if "__" in low else low
    # TOOL-02: token-segment verbs anywhere on `_`/`__` boundaries (mcp__jira__jql_search).
    verdict, verb = tool_verb_verdict(low)
    if verdict == "mutating":
        # Same rule key as the default denial on purpose: callers (and approvals) key on it, and
        # the verb only sharpens the human-readable reason.
        return ToolPosture(
            kind="mutating",
            rule="swarm:unknown-tool:mutating",
            reason=f"'{name}' has the mutating verb segment '{verb}'",
            third_party=third_party,
        )
    if verdict == "read":
        return ToolPosture(
            kind="read_only",
            rule="swarm:unknown-tool:readonly-segment",
            reason=f"'{name}' has the read-only verb segment '{verb}'",
            third_party=third_party,
        )
    for prefix in READ_ONLY_TOOL_VERB_PREFIXES:
        if low.startswith(prefix) or tail.startswith(prefix):
            return ToolPosture(
                kind="read_only",
                rule="swarm:unknown-tool:readonly-verb",
                reason=f"'{name}' matches the read-only verb allowlist ({prefix}*)",
                third_party=third_party,
            )
    return ToolPosture(
        kind="mutating",
        rule="swarm:unknown-tool:mutating",
        reason=(
            f"'{name}' is not a host built-in or hive tool and declares no readOnlyHint, "
            "so it defaults to mutating"
        ),
        third_party=third_party,
    )


# ── TOOL-03: one write predicate for every file-mutating tool ─────────────────
#
# "Is this a write?" used to be `tool_name in WRITE_TOOLS` — an exact-name test keyed on the
# host's structured file tools. Every other writer was invisible to claims, to the lane
# chroot virtualization, and to evidence invalidation: ``mcp__fs__write_file``,
# ``mcp__github__update_file`` or a plugin's ``cloudflare_upload_asset`` could land in the
# project root and leave a stale "verified" verdict standing. The predicate below is the
# single authority the hooks consult, so those three behaviours cannot drift apart.

#: Structured writers the host itself ships (lockstep with ``_hooks.state.WRITE_TOOLS``,
#: enforced by a test: the plugin must reason about the same set in both places).
WORKSPACE_WRITE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "write_file", "edit_file", "multi_edit", "apply_patch", "create_file",
        "notebook_edit", "str_replace", "patch", "move_file", "copy_file", "delete_file",
    }
)

#: Argument keys that carry a workspace file target on host, MCP and plugin tools.
WORKSPACE_PATH_ARG_KEYS: tuple[str, ...] = (
    "file_path", "path", "filepath", "target_path", "target_file", "output_path",
    "output_file", "destination", "dest", "source_path", "notebook_path",
    "local_path", "upload_path", "save_path",
)

#: Shell tools mutate through a command string, not through a path argument: they keep their
#: own (much stronger) classifier and must never be re-labelled here.
WORKSPACE_SHELL_TOOL_NAMES: frozenset[str] = frozenset({"terminal", "bash", "execute_code", "process_manage"})

_HTTP_URL_RE = re.compile(r"^(?:https?|wss?|ftp|data|mailto):", re.IGNORECASE)


def _looks_like_workspace_path(raw: Any) -> bool:
    """True for a string that names a file location rather than an opaque identifier.

    Deliberately conservative: a bare word (``"main"``, ``"owner"``) is an identifier on most
    MCP servers, while a path has a separator, a drive/UNC prefix, a file extension, or is
    rooted (``./`` / ``../``). URLs are not workspace paths.
    """
    txt = str(raw or "").strip().strip("'\"")
    if not txt or len(txt) > 4096 or "\x00" in txt:
        return False
    if _HTTP_URL_RE.match(txt):
        return False
    if txt in (".", "..", "/", "\\", "~"):
        return True
    if any(ch in txt for ch in ("/", "\\")):
        return True
    base = txt.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return bool(_VIRTUAL_FILE_EXT_RE.search(base.lower()))


def _coerce_args_mapping(args: Any) -> Mapping[str, Any]:
    """Best-effort mapping view of a tool's arguments (dict, JSON string, or nothing)."""
    if isinstance(args, Mapping):
        return args
    if isinstance(args, str) and args.strip().startswith("{"):
        try:
            parsed = json.loads(args)
        except Exception:
            return {}
        return parsed if isinstance(parsed, Mapping) else {}
    return {}


def workspace_write_targets(tool_name: str, args: Any) -> tuple[str, ...]:
    """File targets a (possibly third-party) write call names, for claims and invalidation."""
    payload = _coerce_args_mapping(args)
    out: list[str] = []
    for key in WORKSPACE_PATH_ARG_KEYS:
        val = payload.get(key)
        if isinstance(val, str) and _looks_like_workspace_path(val):
            out.append(val.strip())
    for key in ("paths", "files", "edits"):
        val = payload.get(key)
        if isinstance(val, (list, tuple)):
            for item in val:
                if isinstance(item, str) and _looks_like_workspace_path(item):
                    out.append(item.strip())
                elif isinstance(item, Mapping):
                    inner = item.get("file_path") or item.get("path")
                    if isinstance(inner, str) and _looks_like_workspace_path(inner):
                        out.append(inner.strip())
    _ = tool_name  # kept for signature parity with the call sites that pass a name
    return tuple(dict.fromkeys(out))


def is_workspace_write_entry(
    entry: Any,
    *,
    metadata: Any = None,
    known_names: Any = None,
    for_tool: str = "",
) -> bool:
    """True when one tool call can write a workspace file.

    Accepts an entry mapping (``{"name": ..., "args"/"args_dict": ...}``), a tool name string,
    or an object with ``name``/``args``. Structured host writers are always writes; shell tools
    never are (their own classifier owns them); a third-party/MCP tool is a write when it is
    *not* proven read-only **and** names a concrete file target.
    """
    name = ""
    args: Any = None
    if isinstance(entry, str):
        name = entry
        args = {"__no_args__": True}
    elif isinstance(entry, Mapping):
        name = str(entry.get("name") or entry.get("tool_name") or for_tool or "")
        args = entry.get("args_dict") if entry.get("args_dict") is not None else entry.get("args")
    else:
        name = str(getattr(entry, "name", "") or getattr(entry, "tool_name", "") or for_tool or "")
        args = getattr(entry, "args_dict", None) if getattr(entry, "args_dict", None) is not None else getattr(entry, "args", None)
    name = str(name or "").strip()
    if not name:
        return False
    low = name.lower()
    if low in WORKSPACE_WRITE_TOOL_NAMES:
        return True
    if low in WORKSPACE_SHELL_TOOL_NAMES or low.startswith("hive_") or low == "tool_call":
        return False
    coerced = _coerce_args_mapping(args)
    if not isinstance(coerced, Mapping):
        return False
    posture = classify_tool_posture(name, metadata=metadata, known_names=known_names)
    if posture.kind == "known" or posture.read_only:
        return False
    return bool(workspace_write_targets(name, coerced))


# ── Wave 2.3: dynamic packet context budget ───────────────────────────────────

#: Conservative fallback when neither the model nor a config map names a window.
PACKET_DEFAULT_CONTEXT_WINDOW = 32_000
PACKET_MIN_CHARS = 6_000
PACKET_MAX_CHARS = 120_000
#: Fraction of the reported context window a compiled work packet may occupy.
PACKET_WINDOW_SHARE = 0.40
#: Rough characters-per-token for English+code prose (used to turn tokens into chars).
PACKET_CHARS_PER_TOKEN = 3.5

#: Substring → context window (tokens), first match wins; most specific first.
_MODEL_CONTEXT_WINDOWS: tuple[tuple[tuple[str, ...], int], ...] = (
    (("gemini-1.5-pro", "gemini-2", "gemini-3"), 1_000_000),
    (("gemini",), 128_000),
    (("claude", "sonnet", "opus", "haiku"), 200_000),
    (("gpt-4.1", "gpt-5", "o3", "o4"), 200_000),
    (("gpt-4o", "gpt-4-turbo", "gpt-4", "gpt-3"), 128_000),
    (("deepseek",), 128_000),
    (("qwen3", "qwen2.5", "qwen"), 32_000),
    (("llama-3.1", "llama3.1", "llama-3.3"), 128_000),
    (("llama", "mistral", "mixtral", "phi-", "gemma"), 8_000),
)


def model_context_window(model_name: str, *, config: Any = None) -> int:
    """Resolve a model's context window (tokens) from explicit config, then name heuristics."""
    name = str(model_name or "").strip()
    if isinstance(config, Mapping):
        for key in (name, name.lower(), name.split("/")[-1]):
            if key and key in config:
                with contextlib.suppress(Exception):
                    val = int(config[key])
                    if val > 0:
                        return val
    low = name.lower()
    for needles, window in _MODEL_CONTEXT_WINDOWS:
        if any(n in low for n in needles):
            return window
    return PACKET_DEFAULT_CONTEXT_WINDOW


def packet_context_budget(
    model_name: str = "",
    *,
    context_window: int | None = None,
    config: Any = None,
) -> dict[str, int]:
    """Scale a work packet's section budgets to the active model's context window.

    A 32k local model and a 200k cloud model must not receive the same packet: the
    small one truncates mid-section (the "why did my assignment end mid-sentence"
    surprise) while the big one is starved of context it could use. Everything is
    derived from one number — the effective window — and clamped so a bogus or tiny
    window still yields a usable packet.
    """
    window = int(context_window or 0) or model_context_window(model_name, config=config)
    window = max(2_000, min(window, 2_000_000))
    chars = int(window * PACKET_WINDOW_SHARE * PACKET_CHARS_PER_TOKEN)
    chars = max(PACKET_MIN_CHARS, min(PACKET_MAX_CHARS, chars))
    return {
        "context_window": window,
        "packet_chars": chars,
        "file_index_entries": max(16, min(200, chars // 600)),
        "notes_lines": max(4, min(40, chars // 1500)),
        "section_chars": max(2_000, chars // 3),
    }


_PACKET_TRIMMED_FOOTER = "\n[... packet trimmed to fit the {window}-token context window]"


def fit_packet(text: str, budget: Mapping[str, Any] | None = None) -> str:
    """Trim a compiled work packet to *budget*: file index, note lists, then a hard cap.

    Section-aware on purpose — a blind tail clip can cut a section's header from its
    body and leave the lane reading instructions that no longer apply. The file index
    and the shared-notes/facts lists are the elastic sections; the goal, constraints,
    acceptance and write policy above them are never cut.
    """
    raw = str(text or "")
    b = dict(budget or packet_context_budget())
    limit = int(b.get("packet_chars") or PACKET_MAX_CHARS)
    if len(raw) <= limit:
        return raw
    max_files = int(b.get("file_index_entries") or 40)
    max_notes = int(b.get("notes_lines") or 8)

    def _block_bounds(joined: str, marker: str) -> tuple[int, int, int] | None:
        idx = joined.find(marker)
        if idx < 0:
            return None
        start = idx + len(marker)
        end = joined.find("\n\n", start)
        return idx, start, (len(joined) if end < 0 else end)

    def _trim_file_index(joined: str) -> str:
        bounds = _block_bounds(joined, "Workspace files:")
        if bounds is None:
            return joined
        _, start, end = bounds
        block = joined[start:end]
        # The packet writes the index either inline ("Workspace files: a, b") or on the
        # next line ("Workspace files:\n a, b, …"); both are one comma-separated list.
        entries = [e.strip() for e in block.replace("\n", " ").split(",") if e.strip()]
        if len(entries) <= max_files:
            return joined
        kept = "\n" + ", ".join(entries[:max_files]) + f", … (+{len(entries) - max_files} more)"
        return joined[:start] + kept + joined[end:]

    def _cap_block(joined: str, marker: str, keep: int) -> str:
        bounds = _block_bounds(joined, marker)
        if bounds is None:
            return joined
        _, start, end = bounds
        lines = [ln for ln in joined[start:end].splitlines() if ln.strip()]
        if len(lines) <= keep:
            return joined
        kept = "\n" + "\n".join(lines[:keep]) + f"\n- … (+{len(lines) - keep} more)"
        return joined[:start] + kept + joined[end:]

    trimmed = _trim_file_index(raw)
    for marker in ("Active hive_memory facts:", "Shared notes:", "Opt-in playbook tips:"):
        trimmed = _cap_block(trimmed, marker, max_notes)

    if len(trimmed) <= limit:
        return trimmed
    cut = trimmed.rfind("\n", 0, limit)
    if cut <= 0:
        cut = limit
    footer = _PACKET_TRIMMED_FOOTER.format(window=int(b.get("context_window") or 0))
    room = max(0, limit - len(footer))
    return trimmed[: min(cut, room)].rstrip() + footer


def infer_model_family(model_name: str) -> str:
    """Classify a model identifier into a canonical family (claude|gemini|gpt|deepseek|llama|qwen|other)."""
    raw = str(model_name or "").strip().lower()
    if not raw:
        return "other"
    tail = raw.split("/")[-1]
    if any(tok in tail for tok in ("claude", "sonnet", "opus", "haiku")):
        return "claude"
    if "gemini" in tail:
        return "gemini"
    if any(tok in tail for tok in ("gpt", "codex", "chatgpt")) or re.match(r"^o[134](?:-|$)", tail):
        return "gpt"
    if "deepseek" in tail:
        return "deepseek"
    if "llama" in tail:
        return "llama"
    if "qwen" in tail:
        return "qwen"
    return "other"


def select_cross_family_judge_model(
    author_family: str,
    candidate_models: list[str] | tuple[str, ...],
) -> str | None:
    """Pick the first candidate model from a distinct model family when available."""
    cands = [str(m).strip() for m in (candidate_models or []) if str(m or "").strip()]
    if not cands:
        return None
    raw_af = str(author_family or "").strip().lower()
    known = {"claude", "gemini", "gpt", "deepseek", "llama", "qwen", "other"}
    af = raw_af if raw_af in known else infer_model_family(raw_af)
    for m in cands:
        mf = infer_model_family(m)
        if mf != af and mf != "other":
            return m
    for m in cands:
        if infer_model_family(m) != af:
            return m
    return cands[0]

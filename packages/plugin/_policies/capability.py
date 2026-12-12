"""Write/shell/publish capability policy: path globs, clamps, toolsets, model routing.

Split out of the former monolithic ``policies.py``; the thin module facade
re-exports these names unchanged.
"""
from __future__ import annotations

import contextlib
import fnmatch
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
    can_scoped = (
        bool(paths)
        and (prof.allow_write_by_default or prof.allow_scoped_write or explicit_write_unlock)
        and (not eff_ro_default or explicit_write_unlock)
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
    """Intersect requested toolsets with parent_enabled (composite-aware when available)."""
    req = tuple(str(t).strip() for t in requested if str(t).strip())
    if parent_enabled is None:
        return req
    parent_set = {str(t).strip() for t in parent_enabled if str(t).strip()}
    if not parent_set:
        return ()
    expanded = _expand_parent_toolsets(parent_set)
    return tuple(t for t in req if t in expanded)


def resolve_child_toolsets(
    profile: RoleProfile | str,
    parent_toolsets: Any = None,
    *,
    explicit_toolsets: Any = None,
) -> tuple[str, ...]:
    """Narrow child toolsets to profile.allowed_toolsets (or explicit_toolsets) + required swarm toolsets."""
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
        merged = [t for t in (*narrowed, *req_swarm) if t not in banned]
        return tuple(dict.fromkeys(merged))

    base = [t for t in (*prof.allowed_toolsets, *req_swarm) if t not in banned]
    return tuple(dict.fromkeys(base))


def disallowed_parent_mcp_toolsets(
    parent_toolsets: Any,
    profile: RoleProfile | str,
    *,
    explicit_toolsets: Any = None,
) -> tuple[str, ...]:
    """Return parent mcp-*/mcp__* toolsets not explicitly requested by role profile or step explicit_toolsets."""
    parent = _config._coerce_str_tuple(parent_toolsets)
    if not parent:
        return ()
    prof = profile if isinstance(profile, _profiles.RoleProfile) else _profiles.resolve_role_profile(str(profile or ""))
    allowed = {t.lower() for t in (*prof.allowed_toolsets, *_config._coerce_str_tuple(explicit_toolsets))}
    out: list[str] = []
    for raw in parent:
        low = raw.lower()
        if (low.startswith("mcp-") or low.startswith("mcp__")) and low not in allowed:
            out.append(raw)
    return tuple(dict.fromkeys(out))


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
    low = name.lower()
    tail = low.rsplit("__", 1)[-1] if "__" in low else low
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

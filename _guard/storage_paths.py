"""Unconditional swarm storage isolation, cold-session prefilter, and vault/scratch path checks."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._compat import import_plugin_module as _import_plugin_module

_path_utils = _import_plugin_module(__package__, "path_utils")
_rs = _import_plugin_module(__package__, "runtime_state")
_policies = _import_plugin_module(__package__, "policies")
from .paths import (
    WRITE_TOOLS, _BUS_WRITE_API_RE, _PATH_ARG_KEYS, _PROTECTED_HH_SUBDIRS, _READ_INSPECT_TOOLS,
    _SQL_WRITE_KW_RE, _SWARM_STORE_FILES_RE, _expand_home_and_env, _from_msys_drive_path, _hermes_home_dir,
    _normalize_uri_or_path_str, _realpath_variants, _session_or_process_cwd, _session_own_worktree_dirs,
    _strip_win32_verbatim_prefix, _to_msys_drive_path, _write_targets,
)
from .js_scan import (
    _JS_MUTATION_INDICATORS, _JS_STR_CONCAT_RE, _JS_WRITE_TARGET_RE, _normalize_js_code_for_scan,
)
from .shell_lex import (
    _FD_DUP_HEAD_RE, _MULTI_BSLASH_RE, _MUTATING_SHELL_PATTERNS, _NODE_INLINE_RE, _PYTHON_INLINE_RE,
    _analyze_shell, _decode_ps_encoded_commands, _expand_shell_inline_vars, _extract_shell_cd,
    _has_mutating_measurement_flag, _is_mutating_terminal, _shell_candidate_texts,
    _split_shell_segments_outside_quotes, _strip_heredoc_bodies, _terminal_command,
    _tokenize_shell_segment,
)
from .python_ast import (
    _ast_all_strings, _extract_shell_raw_candidates, _inspect_execute_code_detail,
    _is_mutating_execute_code, _mut_target_paths,
)


_COLD_GUARD_SIGNALS: tuple[str, ...] = (
    "swarm-bus",
    "swarm_bus",
    "session_lineage",
    "playbooks.db",
    "swarm-blob://",
    "swarm.db",
    "audit.log",
    "runtime_config_overrides",
    "hermes-swarm",
    "skills/swarm",
    "plugins/hermes",
    "desktop-plugins/hermes",
    "memory.md",
    "user.md",
    "hermes_home",
    "appdata/local/hermes",
    "localappdata/hermes",
    ".hermes",
    "chr(",
    "fromhex",
    "b64decode",
    "codecs.decode",
    "encodedcommand",
    "evidence_record",
    "verdict_record",
    "step_submit",
    "scope_close",
    "roster_retire",
    "claim_upsert",
)

_COLD_ENC_FLAG_RE = re.compile(r"(?:^|\s)-(?:enc|ec)(?=\s|$)", re.IGNORECASE)


def _flatten_args_text(obj: Any, _depth: int = 0) -> str:
    if obj is None or _depth > 8:
        return ""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, Mapping):
        parts: list[str] = []
        for k, v in obj.items():
            if isinstance(k, str):
                parts.append(k)
            sv = _flatten_args_text(v, _depth + 1)
            if sv:
                parts.append(sv)
        return "\n".join(parts)
    if isinstance(obj, (list, tuple, set, frozenset)):
        parts = [_flatten_args_text(item, _depth + 1) for item in obj]
        return "\n".join(p for p in parts if p)
    return str(obj)


def _needs_cold_guard_scan(tool_name: str, args: Any) -> bool:
    """O(1) prefilter for non-swarm cold sessions to skip heavy Gate 2b scans on benign calls."""
    tn = str(tool_name or "").strip().lower()
    if tn in ("memory", "skill_manage", "hive_scope", "hive_spawn") or tn.startswith("hive_"):
        return True
    raw = _flatten_args_text(args)
    if not raw:
        return False
    norm = (_MULTI_BSLASH_RE.sub("/", raw) if "\\" in raw else raw).lower()
    if any(sig in norm for sig in _COLD_GUARD_SIGNALS) or _COLD_ENC_FLAG_RE.search(norm):
        return True
    if "+" in norm and ("'" in norm or '"' in norm):
        folded = norm
        for _ in range(3):
            nxt = _JS_STR_CONCAT_RE.sub(lambda m: f"'{m.group(2)}{m.group(4)}'", folded)
            if nxt == folded:
                break
            folded = nxt
        if folded != norm and any(sig in folded for sig in _COLD_GUARD_SIGNALS):
            return True
    hh_norm = str(_hermes_home_dir()).replace("\\", "/").lower().rstrip("/")
    if hh_norm:
        if hh_norm in norm:
            return True
        msys_hh = _to_msys_drive_path(hh_norm)
        if msys_hh and msys_hh in norm:
            return True
    if isinstance(args, Mapping):
        for pk in ("path", "file_path", "directory", "dir"):
            pv = args.get(pk)
            if isinstance(pv, str) and pv.strip():
                try:
                    if _path_utils.is_symlink_or_reparse(_from_msys_drive_path(_strip_win32_verbatim_prefix(pv.strip()))):
                        return True
                except Exception:
                    return True
    return False


def _resolve_root_owner_for_coords(session_id: str, coords: tuple[str, str] | None) -> str:
    sid = str(session_id or "").strip()
    if _rs._explicit_db_override():
        return ""
    lin_res = getattr(_rs._bus_mod(), "lineage_resolve", None)
    if callable(lin_res):
        try:
            base_db = str(_rs._db_path())
        except Exception:
            base_db = None
        for q_sid, q_sc in (
            (sid, coords[1] if coords else ""),
            (sid, ""),
            ("", coords[0] if coords else ""),
        ):
            if not q_sid and not q_sc:
                continue
            try:
                route = lin_res(q_sid, scope_id=q_sc, base_db_path=base_db)
                if route and route.get("root_owner_session"):
                    return str(route["root_owner_session"]).strip()
            except Exception:
                pass
    return ""


def _vault_dirs_for_coords(coords: tuple[str, str] | None, *, session_id: str = "") -> list[Path]:
    if not coords:
        return []
    db_file = _rs._resolve_hook_db_path(session_id, scope_id=coords[1]) or ""
    if not db_file:
        try:
            db_file = str(_rs._db_path())
        except Exception:
            db_file = ""
    if not db_file:
        return []
    root_owner = _resolve_root_owner_for_coords(session_id, coords)
    bus_m = _rs._bus_mod()
    blob_owner_fn = getattr(bus_m, "blob_root_for_owner", None)
    vault_fn = getattr(bus_m, "blob_vault_dir", None)
    base = Path(db_file).resolve(strict=False).parent / "blobs"
    dirs: list[Path] = []
    for raw_id in dict.fromkeys((coords[0], coords[1])):
        sid = str(raw_id or "").strip()
        if not sid:
            continue
        if root_owner and callable(blob_owner_fn):
            try:
                d = Path(blob_owner_fn(root_owner, sid, base_db_path=db_file)).resolve(strict=False)
                if d not in dirs:
                    dirs.append(d)
                continue
            except Exception:
                pass
        if callable(vault_fn):
            try:
                d = Path(vault_fn(sid, db_path=db_file)).resolve(strict=False)
                if d not in dirs:
                    dirs.append(d)
                continue
            except Exception:
                pass
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", sid)
        d = (base / safe).resolve(strict=False)
        if d not in dirs:
            dirs.append(d)
    return dirs


def _session_scratch_dirs_for_coords(
    coords: tuple[str, str] | None,
    *,
    session_id: str = "",
) -> list[Path]:
    if not coords:
        return []
    db_file = _rs._resolve_hook_db_path(session_id, scope_id=coords[1]) or ""
    if not db_file:
        try:
            db_file = str(_rs._db_path())
        except Exception:
            db_file = ""
    root_owner = _resolve_root_owner_for_coords(session_id, coords)
    scr_fn = getattr(_rs._bus_mod(), "scratch_root_for_owner", None)
    dirs: list[Path] = []

    def _add_dir(raw_dir: str | os.PathLike[str]) -> None:
        norm = _from_msys_drive_path(_strip_win32_verbatim_prefix(str(raw_dir or "")))
        if not norm:
            return
        for rv in _realpath_variants(Path(norm)):
            if rv not in dirs:
                dirs.append(rv)

    for raw_id in dict.fromkeys((coords[1], coords[0])):
        sc = str(raw_id or "").strip()
        if not sc:
            continue
        if root_owner and callable(scr_fn):
            try:
                _add_dir(scr_fn(root_owner, sc, base_db_path=db_file or None))
            except Exception:
                pass
        else:
            try:
                _sbr_fn = getattr(_rs._bus_mod(), "swarm_bus_root", lambda _p=None: _path_utils.swarm_bus_root(_hermes_home_dir()))
                bus_root = Path(str(_sbr_fn(db_file or None)))
                safe = re.sub(r"[^A-Za-z0-9._-]+", "_", sc)
                _add_dir(bus_root / "sessions" / "owner" / "scratch" / safe)
            except Exception:
                pass

    if session_id:
        try:
            conn, mc = _rs._open_unpooled(session_id, scope_id=coords[1])
            if conn is None and coords[0]:
                conn, mc = _rs._open_unpooled(str(coords[0]), scope_id=coords[1])
            if conn is not None:
                try:
                    member = _rs._roster_row(conn, coords[1], session_id)
                    canon_sid = str((member or {}).get("child_session") or session_id)
                    step = _rs._step_for_session(conn, coords[1], canon_sid)
                    wp = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member)
                    sc_dir = _rs._step_scratch_dir(step, wp)
                    if sc_dir:
                        _add_dir(sc_dir)
                    for p_pat in wp:
                        norm_pat = _from_msys_drive_path(str(p_pat or "").strip()).replace("\\", "/")
                        if "/scratch/" in norm_pat.lower() or norm_pat.lower().endswith("/scratch"):
                            _add_dir(norm_pat.rstrip("/*"))
                    hh = _hermes_home_dir()
                    for r_tok in dict.fromkeys(
                        t for t in (
                            str((member or {}).get("role_name") or "").strip(),
                            str((member or {}).get("role_profile") or "").strip(),
                            str((step or {}).get("role_profile") or "").strip(),
                        ) if t
                    ):
                        safe_r = re.sub(r"[^A-Za-z0-9._-]+", "_", r_tok)
                        _add_dir(hh / "cache" / "scratch" / coords[1] / safe_r)
                        if coords[0] and coords[0] != coords[1]:
                            _add_dir(hh / "cache" / "scratch" / coords[0] / safe_r)
                finally:
                    _rs._close_conn(conn, force_close=mc)
        except Exception:
            pass
    return dirs


def _is_active_vault_read(
    tool_name: str,
    args: Any,
    coords: tuple[str, str] | None,
    *,
    session_id: str = "",
) -> bool:
    if not coords or tool_name not in ("read_file", "view_file", "read_media", "vision_analyze"):
        return False
    payload = _rs._args_dict(args)
    raw = str(
        payload.get("path")
        or payload.get("file_path")
        or payload.get("image_url")
        or payload.get("image_path")
        or ""
    ).strip()
    if not raw:
        return False
    low = raw.lower()
    if low.startswith(("http://", "https://", "data:")):
        return False
    vault_dirs = _vault_dirs_for_coords(coords, session_id=session_id)
    if not vault_dirs:
        return False
    if low.startswith("swarm-blob://"):
        rest = raw[len("swarm-blob://") :].strip("/")
        segs = [s for s in rest.split("/") if s]
        if not segs or ".." in segs:
            return False
        allowed_names = {d.name.lower() for d in vault_dirs}
        return segs[0].lower() in allowed_names
    clean = _normalize_uri_or_path_str(raw)
    if ".." in re.split(r"[\\/]+", clean):
        return False
    try:
        db_dir = Path(_rs._resolve_hook_db_path(session_id, scope_id=coords[1]) or _rs._db_path()).resolve(strict=False).parent
    except Exception:
        db_dir = None
    candidates: list[Path] = []
    p = Path(clean)
    if p.is_absolute():
        candidates.extend(_realpath_variants(p))
    else:
        for base in dict.fromkeys(
            [
                Path(_session_or_process_cwd(payload)),
                db_dir.parent.parent if db_dir and len(db_dir.parents) >= 2 else None,
                db_dir.parent if db_dir and len(db_dir.parents) >= 1 else None,
            ]
        ):
            if base is not None:
                candidates.extend(_realpath_variants(base / p))
    for cand in candidates:
        for vdir in vault_dirs:
            try:
                if cand.is_relative_to(vdir):
                    return True
            except Exception:
                continue
    return False


def _is_bus_tamper(cmd: str, *, is_exec_code: bool = False) -> bool:
    if not cmd:
        return False
    texts = [cmd]
    if not is_exec_code:
        texts.extend(_decode_ps_encoded_commands(cmd))
    for text in texts:
        if _BUS_WRITE_API_RE.search(text):
            return True
        low = text.replace("\\", "/").lower()
        touches_db = bool(_SWARM_STORE_FILES_RE.search(low)) or (
            "swarm.db" in low and ("sessions/" in low or "swarm-bus" in low or "plugin-data" in low)
        )
        if touches_db:
            if _SQL_WRITE_KW_RE.search(text) or "sqlite" in low:
                return True
            if _is_mutating_execute_code({"code": text}) if is_exec_code else _is_mutating_terminal({"command": text}):
                return True
    return False


def _is_workspace_write(tool_name: str, args: Any) -> bool:
    """TOOL-03: policy predicate for a file-mutating call (host editor, MCP or plugin tool)."""
    fn = getattr(_policies, "is_workspace_write_entry", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            return bool(fn({"name": tool_name, "args": args}))
    return tool_name in WRITE_TOOLS


def _collect_read_or_write_paths(tool_name: str, args: Mapping[str, Any]) -> list[str]:
    out = list(_write_targets(tool_name, args)) if _is_workspace_write(tool_name, args) else []
    for k in _PATH_ARG_KEYS:
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            out.append(_strip_win32_verbatim_prefix(v.strip()))
    if tool_name in ("glob", "glob_files", "find_files"):
        for pk in ("pattern", "glob", "glob_pattern"):
            pv = args.get(pk)
            if isinstance(pv, str) and ("/" in pv or "\\" in pv):
                clean_p = _strip_win32_verbatim_prefix(pv.strip())
                prefix = re.split(r"[*?\[\{]", clean_p, maxsplit=1)[0].rstrip("/\\")
                if prefix:
                    out.append(prefix)
    raw_paths = args.get("paths")
    if isinstance(raw_paths, (list, tuple)):
        for item in raw_paths:
            if isinstance(item, str) and item.strip():
                out.append(_strip_win32_verbatim_prefix(item.strip()))
    return list(dict.fromkeys(out))


def _guarded_storage_roots() -> tuple[tuple[Path, ...], tuple[Path, ...], bool, tuple[Path, ...], tuple[Path, ...]]:
    """Return (hh_variants, bus_root_variants, full_bus_root_guarded, exact_files, guarded_ancestors).

    CS-1: Never place $HERMES_HOME, $HERMES_HOME/cache, $HERMES_HOME/cache/scratch,
    or $HERMES_HOME/plugin-data in guarded_ancestors! Only swarm-bus internals are guarded.
    """
    hh_raw = Path(_strip_win32_verbatim_prefix(str(_hermes_home_dir())))
    hh_vars = _realpath_variants(hh_raw)
    base_db = _strip_win32_verbatim_prefix(_rs._explicit_db_override() or str(_rs._db_path()))
    _sbr_fn = getattr(_rs._bus_mod(), "swarm_bus_root", lambda _p=None: _path_utils.swarm_bus_root(_hermes_home_dir()))
    bus_raw = Path(_strip_win32_verbatim_prefix(str(_sbr_fn(base_db or None))))
    bus_vars = _realpath_variants(bus_raw)
    full_bus = bus_raw.name.lower() == "swarm-bus"
    db_file = Path(base_db)
    db_vars = _realpath_variants(db_file)
    exact_list: list[Path] = []
    for dv in db_vars:
        exact_list.extend([dv, Path(str(dv) + "-wal"), Path(str(dv) + "-shm")])
    for bv in bus_vars:
        for sub in (
            "swarm_bus.db",
            "swarm_bus.db-wal",
            "swarm_bus.db-shm",
            "session_lineage.db",
            "session_lineage.db-wal",
            "session_lineage.db-shm",
            "playbooks.db",
            "playbooks.db-wal",
            "playbooks.db-shm",
            "audit.log",
            "sessions",
            "blobs",
        ):
            exact_list.append(bv / sub)
    anc_list: list[Path] = list(bus_vars) if full_bus else []
    for hv in hh_vars:
        state_vars = _realpath_variants(_path_utils.hermes_swarm_state_root(hv))
        for sv in state_vars:
            exact_list.append(sv / "runtime_config_overrides.json")
            exact_list.append(sv / "missions")
        exact_list.append(hv / "plugin-data" / "hermes-swarm" / "runtime_config_overrides.json")
        exact_list.append(hv / "plugin-data" / "hermes-swarm" / "missions")
    return (
        hh_vars,
        bus_vars,
        full_bus,
        tuple(dict.fromkeys(exact_list)),
        tuple(dict.fromkeys(anc_list)),
    )


def _hermes_tools_roots(hh_vars: tuple[Path, ...]) -> tuple[Path, ...]:
    out: list[Path] = []
    for hv in hh_vars:
        for tv in _realpath_variants(hv / "tools"):
            if tv not in out:
                out.append(tv)
    return tuple(out)


_PRIMARY_GATES_MOD: Any = None


def _primary_gates_module() -> Any:
    """Lazily import ``primary_gates`` (it imports this module at load time)."""
    global _PRIMARY_GATES_MOD
    if _PRIMARY_GATES_MOD is None:
        _PRIMARY_GATES_MOD = _import_plugin_module(__package__, "primary_gates")
    return _PRIMARY_GATES_MOD


def _reparse_resolved_paths(
    target: str,
    *,
    base_cwd: str = "",
    project_root: str = "",
    target_cwd: str = "",
) -> list[Path]:
    """Reparse-resolved absolute candidates for *target* (junction/symlink ancestors followed).

    Returns ``[]`` for structurally unsafe spellings (empty, wildcards, NTFS ADS/trailing junk) and
    for any path carrying a lexical ``..`` component: parent traversal is deliberately *not*
    relaxed here, so an escape stays an escape.
    """
    raw_target = str(target or "")
    if not raw_target.strip():
        return []
    # Structural spellings (ADS, trailing dot/space) are rejected on the *raw* text: normalisation
    # strips them, and the strict gate refuses them, so the reparse relaxation must not rescue them.
    if _path_utils.has_ntfs_ads_or_trailing_junk(raw_target):
        return []
    clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(target), _hermes_home_dir()))
    if not clean or any(ch in clean for ch in "*?["):
        return []
    if _path_utils.has_ntfs_ads_or_trailing_junk(clean):
        return []
    p = Path(clean)
    if ".." in p.parts:
        return []
    raws: list[Path] = []
    if p.is_absolute():
        raws.append(p)
    else:
        for anchor in dict.fromkeys(a for a in (target_cwd, base_cwd, project_root) if str(a or "").strip()):
            raws.append(Path(_from_msys_drive_path(str(anchor).strip())) / p)
    out: list[Path] = []
    for raw in raws:
        try:
            real = Path(os.path.realpath(str(raw)))
        except (OSError, ValueError):
            continue
        if real not in out:
            out.append(real)
    return out


def _reparse_contained_in_dirs(
    target: str,
    dirs: list[Path] | tuple[Path, ...],
    *,
    base_cwd: str = "",
    project_root: str = "",
    target_cwd: str = "",
) -> bool:
    """True when *target*, with its reparse ancestors resolved, is inside one of *dirs*.

    A junction/symlink ancestor is not a containment failure by itself: what matters is where the
    resolved path actually lands. A lane worktree that is itself an NTFS junction (or lives under a
    redirected parent) therefore resolves as inside its own worktree (OS-01), while a junction that
    points outside the allowed dirs still resolves outside and is refused.
    """
    if not dirs:
        return False
    resolved_dirs: list[Path] = []
    for d in dirs:
        try:
            real_dir = Path(os.path.realpath(str(d)))
        except (OSError, ValueError):
            continue
        if real_dir not in resolved_dirs:
            resolved_dirs.append(real_dir)
    if not resolved_dirs:
        return False
    for cand in _reparse_resolved_paths(target, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd):
        if any(_path_utils.is_within_root(cand, rd, resolve_symlinks=True) for rd in resolved_dirs):
            return True
    return False


def _is_target_in_dirs(
    target: str,
    dirs: list[Path] | tuple[Path, ...],
    *,
    base_cwd: str = "",
    project_root: str = "",
    target_cwd: str = "",
    allow_safe_tmp: bool = False,
    worktree_root: str = "",
) -> bool:
    """Worktree/scratch containment used by the confinement gates, reparse-tolerant.

    The strict pass (``primary_gates._is_target_in_dirs``) refuses every target that has a symlink
    or NTFS reparse-point ancestor before it ever compares resolved variants; a lane worktree that
    is genuinely junctioned is therefore uneditable (OS-01). This wrapper keeps the strict checks
    first (ADS, wildcards, internal-store writes, safe tmp, reparse escape via ``.venv``/
    ``node_modules`` exemptions) and only when they refuse *because of* a reparse ancestor retries
    containment on the reparse-resolved path. ``intent_guard`` resolves this name here rather than
    in ``primary_gates`` because ``storage_paths`` precedes it in ``GUARD_SUBMODULES``.
    """
    try:
        if _primary_gates_module()._is_target_in_dirs(
            target,
            dirs,
            base_cwd=base_cwd,
            project_root=project_root,
            target_cwd=target_cwd,
            allow_safe_tmp=allow_safe_tmp,
            worktree_root=worktree_root,
        ):
            return True
    except Exception:
        pass
    try:
        return _reparse_contained_in_dirs(
            target,
            dirs,
            base_cwd=base_cwd,
            project_root=project_root,
            target_cwd=target_cwd,
        )
    except Exception:
        return False


def _strip_hermes_tools_subpaths(
    text: str,
    hh_vars: tuple[Path, ...],
    *,
    include_cold_safe: bool = False,
) -> str:
    norm = str(text or "").replace("\\", "/")
    if not norm:
        return ""
    prefixes: list[str] = [
        "$hermes_home",
        "${hermes_home}",
        "$env:hermes_home",
        "%hermes_home%",
        "~/.hermes",
        "$home/.hermes",
        "${home}/.hermes",
        "%userprofile%/.hermes",
        "appdata/local/hermes",
        "$localappdata/hermes",
        "${localappdata}/hermes",
        "%localappdata%/hermes",
        "$env:localappdata/hermes",
    ]
    for hv in hh_vars:
        win_p = str(hv).replace("\\", "/").lower().rstrip("/")
        if win_p:
            prefixes.append(win_p)
            msys_p = _to_msys_drive_path(win_p)
            if msys_p:
                prefixes.append(msys_p)
    uniq_prefs = sorted({p for p in prefixes if p}, key=len, reverse=True)
    if not uniq_prefs:
        return norm
    subdir_group = r"(?:tools|hermes-agent|installs|cache|attachments)" if include_cold_safe else r"tools"
    pat = re.compile(
        r"(?:" + "|".join(re.escape(p) for p in uniq_prefs) + r")/" + subdir_group + r"(?:/[^\s'\"`;&|)>]*)?",
        re.IGNORECASE,
    )

    def _rep(m: re.Match[str]) -> str:
        frag = m.group(0)
        if "/.." in frag or "\\.." in frag:
            return frag
        low_frag = frag.lower()
        if any(
            bad in low_frag
            for bad in (
                "swarm-bus",
                "swarm_bus",
                "session_lineage",
                "playbooks.db",
                "swarm-blob://",
                "plugins/hermes-swarm",
                "desktop-plugins/hermes-swarm",
                "skills/swarm",
            )
        ):
            return frag
        return " <hermes_cold_safe> " if include_cold_safe else " <hermes_tools> "

    return pat.sub(_rep, norm)


def _cmd_mentions_own_scratch(combined_norm: str, scratch_dirs: list[Path]) -> bool:
    if not combined_norm or not scratch_dirs:
        return False
    low_blob = combined_norm.replace("\\", "/").lower()
    for d in scratch_dirs:
        win_d = str(d).replace("\\", "/").lower().rstrip("/")
        if win_d and re.search(rf"(?<![a-z0-9_]){re.escape(win_d)}(?:/|$|[\s\"'])", low_blob):
            return True
        msys_d = _to_msys_drive_path(win_d)
        if msys_d and re.search(rf"(?<![a-z0-9_]){re.escape(msys_d)}(?:/|$|[\s\"'])", low_blob):
            return True
    return False


def _session_own_space_dirs(
    coords: tuple[str, str] | None,
    *,
    session_id: str = "",
) -> list[Path]:
    """Return normalized realpath variants strictly for THIS session's bound Topic/Named Space.

    Never returns ``$HOME``, ``$HERMES_HOME``, ``$HERMES_HOME/workspace``, ``plugin-data``,
    ``swarm-spaces`` root, ``spaces`` root, ``swarm-bus``, OS temp root, or filesystem root.
    """
    if not coords and not session_id:
        return []
    hh_vars, bus_vars, _, _, _ = _guarded_storage_roots()
    home_vars = _realpath_variants(Path.home())

    forbidden_exact: set[Path] = set()
    forbidden_subtrees: list[Path] = list(bus_vars)
    for hv in hh_vars:
        forbidden_exact.add(hv)
        for sub in (
            "workspace",
            "plugin-data",
            "swarm-spaces",
            "cache",
            "tools",
            "plugins",
            "skills",
        ):
            for sv in _realpath_variants(hv / sub):
                forbidden_exact.add(sv)
                if sub in ("cache", "tools", "plugins", "skills"):
                    forbidden_subtrees.append(sv)
        for sub_parts in (
            ("plugin-data", "hermes-swarm"),
            ("plugin-data", "hermes-swarm", "spaces"),
            ("plugin-data", "hermes-swarm", "state"),
            ("plugin-data", "hermes-swarm", "state", "spaces"),
        ):
            p_sub = hv.joinpath(*sub_parts)
            for sv in _realpath_variants(p_sub):
                forbidden_exact.add(sv)
    for home_v in home_vars:
        forbidden_exact.add(home_v)
    for raw_tmp in (
        tempfile.gettempdir(),
        os.environ.get("TEMP"),
        os.environ.get("TMP"),
        os.environ.get("TMPDIR"),
        "/tmp",
        "/var/tmp",
    ):
        t_str = str(raw_tmp or "").strip()
        if t_str:
            with contextlib.suppress(Exception):
                for tv in _realpath_variants(Path(t_str)):
                    forbidden_exact.add(tv)

    def _is_safe_space_dir(cand: Path) -> bool:
        try:
            if cand == cand.parent:
                return False
            if cand in forbidden_exact:
                return False
            # Never inside swarm-bus or protected HERMES_HOME tool/cache/plugin trees
            if any(cand == fs or cand.is_relative_to(fs) for fs in forbidden_subtrees):
                return False
            # Never an ancestor of swarm-bus (would exempt swarm-bus itself!)
            if any(bv == cand or bv.is_relative_to(cand) for bv in bus_vars):
                return False
            return True
        except Exception:
            return False

    raw_paths: list[str] = []
    owner_session = ""
    db_file = ""
    if coords:
        db_file = _rs._resolve_hook_db_path(session_id, scope_id=coords[1]) or ""
    if not db_file:
        with contextlib.suppress(Exception):
            db_file = str(_rs._db_path())

    if coords:
        try:
            conn, mc = _rs._open_unpooled(session_id, scope_id=coords[1])
            if conn is None and coords[0]:
                conn, mc = _rs._open_unpooled(str(coords[0]), scope_id=coords[1])
            if conn is not None:
                try:
                    scope = _rs._scope_get(conn, coords[1]) if hasattr(_rs, "_scope_get") else None
                    if isinstance(scope, Mapping):
                        owner_session = str(scope.get("owner_session") or "").strip()
                        raw_lp = scope.get("loop_spec_json")
                        lp: dict[str, Any] = {}
                        if isinstance(raw_lp, Mapping):
                            lp = dict(raw_lp)
                        elif isinstance(raw_lp, str) and raw_lp.strip():
                            with contextlib.suppress(Exception):
                                parsed = json.loads(raw_lp)
                                if isinstance(parsed, Mapping):
                                    lp = dict(parsed)
                        for key in ("space_path", "spaces_path", "project_root", "workspace_root"):
                            val = str(lp.get(key) or "").strip()
                            if val:
                                raw_paths.append(val)
                    if session_id:
                        member = _rs._roster_row(conn, coords[1], session_id) if hasattr(_rs, "_roster_row") else None
                        canon_sid = str((member or {}).get("child_session") or session_id)
                        step = _rs._step_for_session(conn, coords[1], canon_sid) if hasattr(_rs, "_step_for_session") else None
                        if isinstance(step, Mapping):
                            raw_wp = step.get("work_packet_json")
                            wp: dict[str, Any] = {}
                            if isinstance(raw_wp, Mapping):
                                wp = dict(raw_wp)
                            elif isinstance(raw_wp, str) and raw_wp.strip():
                                with contextlib.suppress(Exception):
                                    parsed = json.loads(raw_wp)
                                    if isinstance(parsed, Mapping):
                                        wp = dict(parsed)
                            for key in ("space_path", "project_root", "workspace_root", "cwd"):
                                val = str(wp.get(key) or "").strip()
                                if val:
                                    raw_paths.append(val)
                finally:
                    _rs._close_conn(conn, force_close=mc)
        except Exception:
            pass

    # Also consult persisted space_bindings in session_lineage.db (read-only).
    bus_m = _rs._bus_mod()
    bind_get = getattr(bus_m, "space_binding_get", None) if bus_m is not None else None
    if callable(bind_get):
        lookup_keys: list[str] = []
        for k in (session_id, owner_session, coords[0] if coords else ""):
            ks = str(k or "").strip()
            if ks and ks not in lookup_keys:
                lookup_keys.append(ks)
        room_fn = getattr(_rs, "_room_key_for_session", None)
        if callable(room_fn):
            for k in list(lookup_keys):
                with contextlib.suppress(Exception):
                    rk = str(room_fn(k) or "").strip()
                    if rk and rk not in lookup_keys:
                        lookup_keys.append(rk)
        for key in lookup_keys:
            try:
                binding = bind_get(key, base_db_path=db_file or None)
                if isinstance(binding, Mapping):
                    sp = str(binding.get("space_path") or "").strip()
                    if sp:
                        raw_paths.append(sp)
            except Exception:
                continue

    hh = hh_vars[0]
    dirs: list[Path] = []
    for raw in raw_paths:
        clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(raw), hh))
        if not clean:
            continue
        p = Path(clean)
        if not p.is_absolute():
            continue
        for rv in _realpath_variants(p):
            if _is_safe_space_dir(rv) and rv not in dirs:
                dirs.append(rv)
    return dirs


_OWN_SPACE_FORBIDDEN_DB_RE = re.compile(
    r"\.(?:db(?:-wal|-shm)?|sqlite3?)(?=$|[/\s'\"`;&|)>\]\},])",
    re.IGNORECASE,
)


def _strip_own_space_subpaths(
    text: str,
    own_space_dirs: list[Path] | tuple[Path, ...],
    hh_vars: tuple[Path, ...],
) -> str:
    """Strip verified subpaths of THIS session's own Topic Space, rejecting traversal or store tokens."""
    norm = str(text or "").replace("\\", "/")
    if not norm or not own_space_dirs:
        return norm
    home_vars = _realpath_variants(Path.home())
    prefixes: list[str] = []
    for d in own_space_dirs:
        win_d = str(d).replace("\\", "/").lower().rstrip("/")
        if not win_d:
            continue
        prefixes.append(win_d)
        msys_d = _to_msys_drive_path(win_d)
        if msys_d:
            prefixes.append(msys_d)
        for hv in hh_vars:
            with contextlib.suppress(Exception):
                if d.is_relative_to(hv) and d != hv:
                    rel = d.relative_to(hv).as_posix().lower().strip("/")
                    if rel:
                        for var_pref in (
                            "$hermes_home",
                            "${hermes_home}",
                            "$env:hermes_home",
                            "%hermes_home%",
                            "~/.hermes",
                            "$home/.hermes",
                            "${home}/.hermes",
                            "%userprofile%/.hermes",
                            "appdata/local/hermes",
                            "$localappdata/hermes",
                            "${localappdata}/hermes",
                            "%localappdata%/hermes",
                            "$env:localappdata/hermes",
                        ):
                            prefixes.append(f"{var_pref}/{rel}")
        for home_v in home_vars:
            with contextlib.suppress(Exception):
                if d.is_relative_to(home_v) and d != home_v:
                    rel_h = d.relative_to(home_v).as_posix().lower().strip("/")
                    if rel_h:
                        for h_pref in ("~", "$home", "${home}", "%userprofile%"):
                            prefixes.append(f"{h_pref}/{rel_h}")

    uniq_prefs = sorted({p for p in prefixes if p}, key=len, reverse=True)
    if not uniq_prefs:
        return norm
    pat = re.compile(
        r"(?:" + "|".join(re.escape(p) for p in uniq_prefs) + r")(?:/[^\s'\"`;&|)>\]\},]*)?(?=$|[\s'\"`;&|)>\]\},])",
        re.IGNORECASE,
    )

    def _rep(m: re.Match[str]) -> str:
        frag = m.group(0)
        if "/.." in frag or "\\.." in frag or frag.endswith(".."):
            return frag
        low_frag = frag.lower()
        if any(
            bad in low_frag
            for bad in (
                "swarm-bus",
                "swarm_bus",
                "session_lineage",
                "playbooks.db",
                "audit.log",
                "swarm.db",
                "swarm-blob://",
                "plugins/hermes-swarm",
                "desktop-plugins/hermes-swarm",
                "skills/swarm",
            )
        ) or _OWN_SPACE_FORBIDDEN_DB_RE.search(low_frag):
            return frag
        return " <own_space> "

    return pat.sub(_rep, norm)


try:
    from .secrets import (
        SENSITIVE_FILE_RE as _SHARED_SENSITIVE_FILE_RE,
        is_sensitive_store_path as _is_sensitive_store_path,
    )
except Exception:  # pragma: no cover - standalone fallback
    _SHARED_SENSITIVE_FILE_RE = re.compile(
        r"(?:swarm[-_]bus|session_lineage|playbooks\.db|audit\.log|swarm\.db|state\.db|"
        r"swarm-blob://|credentials(?:\.json)?|auth\.json|config\.ya?ml|runtime_config_overrides\.json|id_(?:rsa|ed25519|ecdsa|dsa)|"
        r"\.(?:pem|key|p12|pfx)(?=$|[/\s'\"`.;&|)>\]\},])|"
        r"(?:^|[/\s'\"`])\.env(?!\.(?:example|sample|template)\b)(?:\.[A-Za-z0-9_-]+)?(?=$|[/\s'\"`.;&|)>\]\},]))",
        re.IGNORECASE,
    )

    def _is_sensitive_store_path(path: str | os.PathLike[str]) -> bool:
        return bool(_SHARED_SENSITIVE_FILE_RE.search(Path(str(path or "")).name))

_OWN_LEASE_FORBIDDEN_RE = re.compile(
    r"(?:\.\.|sqlite3|" + _SHARED_SENSITIVE_FILE_RE.pattern + r")",
    re.IGNORECASE,
)


def _hh_prefix_variants(hh_vars: tuple[Path, ...]) -> list[str]:
    prefixes: list[str] = [
        "$hermes_home",
        "${hermes_home}",
        "$env:hermes_home",
        "%hermes_home%",
        "~/.hermes",
        "$home/.hermes",
        "${home}/.hermes",
        "%userprofile%/.hermes",
        "appdata/local/hermes",
        "$localappdata/hermes",
        "${localappdata}/hermes",
        "%localappdata%/hermes",
        "$env:localappdata/hermes",
    ]
    for hv in hh_vars:
        win_p = str(hv).replace("\\", "/").lower().rstrip("/")
        if win_p:
            prefixes.append(win_p)
            msys_p = _to_msys_drive_path(win_p)
            if msys_p:
                prefixes.append(msys_p)
    return sorted({p for p in prefixes if p}, key=len, reverse=True)


def _strip_hermes_venv_exec_subpaths(text: str, hh_vars: tuple[Path, ...]) -> str:
    """Strip ONLY exact ``<HERMES_HOME>/hermes-agent/venv/(Scripts|bin)/(python*|pytest|playwright)(.exe)?`` tokens."""
    norm = str(text or "").replace("\\", "/")
    if not norm:
        return ""
    uniq_prefs = _hh_prefix_variants(hh_vars)
    if not uniq_prefs:
        return norm
    pat = re.compile(
        r"(?:" + "|".join(re.escape(p) for p in uniq_prefs)
        + r")/hermes-agent/venv/(?:scripts|bin)/(?:python(?:\d+(?:\.\d+)*)?|pytest|playwright)(?:\.exe)?"
        + r"(?=$|[\s'\"`;&|)>])",
        re.IGNORECASE,
    )
    return pat.sub(" <hermes_venv_exec> ", norm)


def _session_own_lease_dirs(
    coords: tuple[str, str] | None,
    own_scratch_dirs: list[Path] | tuple[Path, ...],
    hh_vars: tuple[Path, ...],
    *,
    session_id: str = "",
) -> list[Path]:
    """Return canonical realpath variants strictly for THIS seat's own mission lease dir(s)."""
    if not coords:
        return []
    out: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        for rv in _realpath_variants(p):
            if rv not in seen:
                seen.add(rv)
                out.append(rv)

    for sd in own_scratch_dirs:
        low_s = str(sd).replace("\\", "/").lower()
        if "/missions/" in low_s and "/leases/" in low_s:
            _add(sd)

    allowed_scopes = {str(s).strip().lower() for s in (coords[1], coords[0]) if str(s or "").strip()}
    if session_id and allowed_scopes:
        try:
            conn, mc = _rs._open_unpooled(session_id, scope_id=coords[1])
            if conn is None and coords[0]:
                conn, mc = _rs._open_unpooled(str(coords[0]), scope_id=coords[1])
            if conn is not None:
                try:
                    member = _rs._roster_row(conn, coords[1], session_id)
                    canon_sid = str((member or {}).get("child_session") or session_id)
                    step = _rs._step_for_session(conn, coords[1], canon_sid)
                    step_id = int((step or {}).get("step_id") or 0)
                    wp_dirs = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member)
                    for pat in wp_dirs:
                        norm_p = _from_msys_drive_path(str(pat or "").strip()).replace("\\", "/")
                        if "/missions/" in norm_p.lower() and "/leases/" in norm_p.lower():
                            _add(Path(norm_p.rstrip("/*")))
                    if step_id > 0:
                        prefix = f"{step_id}_"
                        for hv in hh_vars:
                            for sc_tok in allowed_scopes:
                                for leases_root in (
                                    _path_utils.hermes_swarm_state_root(hv) / "missions" / sc_tok / "leases",
                                    hv / "plugin-data" / "hermes-swarm" / "missions" / sc_tok / "leases",
                                ):
                                    if leases_root.is_dir():
                                        with os.scandir(leases_root) as it:
                                            for ent in it:
                                                if ent.is_dir(follow_symlinks=False) and ent.name.lower().startswith(prefix):
                                                    _add(Path(ent.path))
                finally:
                    _rs._close_conn(conn, force_close=mc)
        except Exception:
            pass
    return out


def _strip_own_lease_subpaths(
    text: str,
    own_lease_dirs: list[Path] | tuple[Path, ...],
    hh_vars: tuple[Path, ...],
    *,
    allow_env_var: bool = False,
) -> str:
    """Strip verified read-only references to THIS seat's own lease/scratch dir (never DB/creds/traversal)."""
    norm = str(text or "").replace("\\", "/")
    if not norm:
        return ""
    prefixes: list[str] = []
    if allow_env_var:
        prefixes.extend((
            "$swarm_lease_dir", "${swarm_lease_dir}", "%swarm_lease_dir%", "$env:swarm_lease_dir",
            "$scratch_dir", "${scratch_dir}", "%scratch_dir%", "$env:scratch_dir",
        ))
    for d in own_lease_dirs:
        win_d = str(d).replace("\\", "/").lower().rstrip("/")
        if not win_d:
            continue
        prefixes.append(win_d)
        msys_d = _to_msys_drive_path(win_d)
        if msys_d:
            prefixes.append(msys_d)
        for hv in hh_vars:
            with contextlib.suppress(Exception):
                if d.is_relative_to(hv) and d != hv:
                    rel = d.relative_to(hv).as_posix().lower().strip("/")
                    if rel:
                        for var_pref in (
                            "$hermes_home", "${hermes_home}", "$env:hermes_home", "%hermes_home%",
                            "~/.hermes", "$home/.hermes", "${home}/.hermes", "%userprofile%/.hermes",
                            "appdata/local/hermes", "$localappdata/hermes", "${localappdata}/hermes",
                            "%localappdata%/hermes", "$env:localappdata/hermes",
                        ):
                            prefixes.append(f"{var_pref}/{rel}")
    uniq_prefs = sorted({p for p in prefixes if p}, key=len, reverse=True)
    if not uniq_prefs:
        return norm
    def _rep(m: re.Match[str]) -> str:
        frag = m.group(0)
        # Validate forbidden tokens ONLY on the relative suffix AFTER the matched own prefix
        # (trusted own scratch/lease paths themselves live under `plugin-data/swarm-bus/...`).
        prefix_hit = m.group(1) or ""
        suffix = frag[len(prefix_hit) :]
        if _OWN_LEASE_FORBIDDEN_RE.search(suffix):
            return frag
        return " <own_lease> "

    pat = re.compile(
        r"(" + "|".join(re.escape(p) for p in uniq_prefs) + r")(?:/[^\s'\"`;&|)>\]\},]*)?(?=$|[\s'\"`;&|)>\]\},])",
        re.IGNORECASE,
    )
    return pat.sub(_rep, norm)


def _is_obfuscated_store_probe(
    src_text: str,
    raw_cands: list[str],
    hh_vars: tuple[Path, ...],
    *,
    active_swarm: bool = False,
    own_space_dirs: list[Path] | tuple[Path, ...] = (),
    own_lease_dirs: list[Path] | tuple[Path, ...] = (),
    own_scratch_dirs: list[Path] | tuple[Path, ...] = (),
    own_blob_dirs: list[Path] | tuple[Path, ...] = (),
    is_read_only_op: bool = False,
) -> bool:
    """Detect obfuscated/direct probes targeting swarm-bus internals (never blocking cold $HERMES_HOME safe paths, venv Python exec, own Topic Space, or read-only own lease/scratch/blob dir)."""
    raw_low_src = str(src_text or "").replace("\\", "/").lower()
    raw_low_cands = [str(rc).replace("\\", "/").lower() for rc in raw_cands]
    cold_safe = not active_swarm
    low_src = _strip_hermes_tools_subpaths(raw_low_src, hh_vars, include_cold_safe=cold_safe)
    stripped_cands = [_strip_hermes_tools_subpaths(rc, hh_vars, include_cold_safe=cold_safe) for rc in raw_low_cands]
    low_src = _strip_hermes_venv_exec_subpaths(low_src, hh_vars)
    stripped_cands = [_strip_hermes_venv_exec_subpaths(sc, hh_vars) for sc in stripped_cands]
    if own_space_dirs:
        low_src = _strip_own_space_subpaths(low_src, own_space_dirs, hh_vars)
        stripped_cands = [_strip_own_space_subpaths(sc, own_space_dirs, hh_vars) for sc in stripped_cands]
    allowed_own_dirs = tuple(
        dict.fromkeys([*(own_lease_dirs or ()), *(own_scratch_dirs or ()), *((own_blob_dirs or ()) if is_read_only_op else ())])
    )
    if active_swarm and (allowed_own_dirs or is_read_only_op):
        low_src = _strip_own_lease_subpaths(low_src, allowed_own_dirs, hh_vars, allow_env_var=is_read_only_op)
        stripped_cands = [
            _strip_own_lease_subpaths(sc, allowed_own_dirs, hh_vars, allow_env_var=is_read_only_op)
            for sc in stripped_cands
        ]
    low_all = low_src + "\n" + "\n".join(stripped_cands)

    saw_tools_only_cands = any(
        ("<hermes_tools>" in sc or "<hermes_cold_safe>" in sc or "<hermes_venv_exec>" in sc or "<own_lease>" in sc)
        for sc in (low_src, *stripped_cands)
    )
    still_touches_hh = any(
        tok in low_all
        for tok in ("hermes_home", ".hermes", "appdata/local/hermes", "localappdata/hermes")
    ) or any(str(hv).replace("\\", "/").lower() in low_all for hv in hh_vars)
    has_store_kw = any(
        tok in low_all
        for tok in (
            "swarm-bus",
            "swarm_bus",
            "session_lineage",
            "playbooks.db",
            "audit.log",
            "swarm.db",
            "state.db",
            "swarm-blob://",
            "plugin-data",
        )
    ) or (still_touches_hh and bool(_SHARED_SENSITIVE_FILE_RE.search(low_all)))
    has_obf_in_hh = still_touches_hh and any(
        tok in low_all for tok in ("chr(", "fromhex", "b64decode", "codecs.decode", "/..", "../", "sqlite3")
    )
    if saw_tools_only_cands and not has_store_kw and not has_obf_in_hh and not still_touches_hh:
        return False

    touches_swarm_store = any(
        tok in low_all
        for tok in (
            "swarm-bus",
            "swarm_bus",
            "session_lineage",
            "playbooks.db",
            "swarm-bus/audit.log",
            "swarm-bus/sessions",
            "swarm-bus/blobs",
            "swarm-blob://",
        )
    ) or ("swarm.db" in low_all and ("sessions/" in low_all or "swarm-bus" in low_all))

    touches_hh = any(
        tok in low_all
        for tok in ("hermes_home", ".hermes", "appdata/local/hermes", "localappdata/hermes")
    ) or any(str(hv).replace("\\", "/").lower() in low_all for hv in hh_vars)

    uses_obfuscation = any(ind in low_src for ind in ("chr(", "fromhex", "b64decode", "codecs.decode")) or (
        touches_swarm_store
        and not any(
            tok in low_src
            for tok in ("swarm-bus", "swarm_bus", "session_lineage", "playbooks.db", "swarm-blob://")
        )
    )
    if touches_hh and uses_obfuscation:
        return True

    if not active_swarm:
        if not touches_swarm_store:
            return False
        uses_enum = any(
            ind in low_src
            for ind in ("os.walk", ".walk(", "listdir", "scandir", "iterdir", "iglob", "rglob", "glob(", ".glob(", "sqlite3")
        ) or bool(
            re.search(r"(?:^|[\s;|&])(?:rg|grep|find|findstr|select-string|get-childitem|gci|ls|dir|tree|type|cat|more|head|tail|get-content|gc)\b", low_src, re.IGNORECASE)
        )
        return uses_enum or uses_obfuscation

    # Active swarm sessions also cannot enumerate HERMES_HOME/plugin-data/cache outside their own scratch,
    # nor read sensitive DB/credential/env/config/key files under HERMES_HOME, plugin-data, or SWARM_LEASE_DIR.
    touches_env_or_store = touches_swarm_store or any(
        tok in low_all for tok in ("plugin-data", "cache/scratch", "swarm_lease_dir")
    )
    touches_sensitive_hh_or_lease = (touches_hh or touches_env_or_store) and bool(
        _SHARED_SENSITIVE_FILE_RE.search(low_all)
    )
    if touches_sensitive_hh_or_lease:
        return True
    if not (touches_hh or touches_env_or_store):
        return False
    uses_enum_or_obf = any(
        ind in low_src
        for ind in (
            "os.walk",
            ".walk(",
            "listdir",
            "scandir",
            "iterdir",
            "iglob",
            "rglob",
            "glob(",
            ".glob(",
            "chr(",
            "fromhex",
            "b64decode",
            "codecs.decode",
        )
    ) or bool(re.search(r"\b(?:iterdir|iglob|glob|rglob)\b", low_src))
    if uses_enum_or_obf:
        return True
    if touches_env_or_store and "sqlite3" in low_src:
        return True
    return bool(
        re.search(
            r"(?:^|[\s;|&])(?:rg|grep|find|findstr|select-string|get-childitem|gci|ls|dir|tree)\b",
            low_src,
            re.IGNORECASE,
        )
        or (
            re.search(r"\b(?:type|cat|more|head|tail|get-content|gc|copy|xcopy|robocopy)\b", low_src, re.IGNORECASE)
            and any(k in low_all for k in ("plugin-data", "audit.log", "swarm-bus", "swarm_bus", "session_lineage"))
        )
    )


def _is_invoking_hh_executable_only(cmd: str, hh: Path, protected_hh_roots: tuple[Path, ...]) -> bool:
    """True when every mention of protected_hh_roots in cmd is strictly a segment executable verb, never an argument."""
    if not cmd or not protected_hh_roots:
        return False
    saw_exec = False
    for cand in _shell_candidate_texts(cmd):
        segs = _split_shell_segments_outside_quotes(_strip_heredoc_bodies(cand))
        if not segs:
            return False
        for seg in segs:
            toks = _tokenize_shell_segment(_FD_DUP_HEAD_RE.sub(" ", seg).strip())
            if not toks:
                return False
            idx = 0
            while idx < len(toks) and (
                re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
                or toks[idx].lower() in ("env", "command", "builtin", "nohup", "exec")
            ):
                idx += 1
            if idx >= len(toks):
                continue
            verb_clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(toks[idx]), hh))
            if verb_clean:
                vp = Path(verb_clean)
                if vp.is_absolute() and any(
                    rv == pr or rv.is_relative_to(pr) for rv in _realpath_variants(vp) for pr in protected_hh_roots
                ):
                    saw_exec = True
            for arg_tok in toks[idx + 1 :]:
                arg_exp = _expand_home_and_env(arg_tok, hh).replace("\\", "/").lower()
                for pr in protected_hh_roots:
                    pr_s = str(pr).replace("\\", "/").lower().rstrip("/")
                    if pr_s and pr_s in arg_exp:
                        return False
    return saw_exec


def _swarm_storage_access_block_reason(
    eff_tool: str,
    eff_args: Mapping[str, Any],
    shell_args: Mapping[str, Any],
    *,
    is_write_tool: bool,
    is_shell: bool,
    is_exec_code: bool,
    session_id: str,
) -> str | None:
    """Enforce strict swarm-bus isolation without blocking cold-session access to $HERMES_HOME/cache/plugin-data."""
    is_read_tool = eff_tool in _READ_INSPECT_TOOLS
    if not (is_read_tool or is_write_tool or is_shell or is_exec_code):
        return None
    hh_vars, bus_vars, full_bus_dir, exact_files, guarded_ancestors = _guarded_storage_roots()
    hh = hh_vars[0]

    raw_cands: list[str] = []
    if is_read_tool or is_write_tool:
        raw_cands.extend(_collect_read_or_write_paths(eff_tool, eff_args))
    if is_exec_code:
        code = _terminal_command(eff_args)
        raw_cands.extend(_ast_all_strings(code))
        norm_cmd = code.replace("\\", "/").lower()
    elif is_shell:
        cmd = _terminal_command(shell_args)
        decoded_ps = _decode_ps_encoded_commands(cmd)
        raw_cands.extend(_extract_shell_raw_candidates(cmd, shell_args, hh, decoded_ps=decoded_ps))
        norm_js_raw = _normalize_js_code_for_scan("\n".join([cmd, *decoded_ps]))
        for jt_m in _JS_WRITE_TARGET_RE.finditer(norm_js_raw):
            jt = jt_m.group(1) or jt_m.group(2)
            if jt:
                raw_cands.append(jt)
        extra_sub = _expand_shell_inline_vars("\n".join([cmd, *decoded_ps]))
        norm_cmd = (cmd + "\n" + "\n".join(decoded_ps) + "\n" + extra_sub).replace("\\", "/").lower()
    else:
        norm_cmd = ""

    raw_cands = [_expand_home_and_env(rc, hh) for rc in raw_cands if rc]
    folded_blob = "\n".join(raw_cands).replace("\\", "/").lower()
    has_store_hint = False
    for rc in raw_cands:
        low_rc = rc.replace("\\", "/").lower()
        if (
            "swarm_bus.db" in low_rc
            or "session_lineage.db" in low_rc
            or "playbooks.db" in low_rc
            or "swarm-bus" in low_rc
            or "swarm-blob://" in low_rc
            or "audit.log" in low_rc
            or "runtime_config_overrides" in low_rc
            or "hermes-swarm/state/missions" in low_rc
            or "hermes-swarm/missions" in low_rc
        ):
            has_store_hint = True
            break
    if not has_store_hint and (norm_cmd or folded_blob):
        combined_norm = (norm_cmd + "\n" + folded_blob).strip()
        has_store_hint = bool(
            _SWARM_STORE_FILES_RE.search(combined_norm)
            or "plugin-data/swarm-bus" in combined_norm
            or "swarm-bus/" in combined_norm
            or "swarm-bus" in combined_norm
            or "swarm-blob://" in combined_norm
            or "runtime_config_overrides" in combined_norm
            or "hermes-swarm/state/missions" in combined_norm
            or "hermes-swarm/missions" in combined_norm
            or ("swarm.db" in combined_norm and ("sessions/" in combined_norm or "sqlite" in combined_norm))
        )

    cwd_str = _from_msys_drive_path(_strip_win32_verbatim_prefix(_session_or_process_cwd(eff_args) or os.getcwd()))
    cd_dir = _extract_shell_cd(_terminal_command(shell_args)) if is_shell else ""
    cd_dirs = [cd_dir] if cd_dir else []
    rel_bases_no_hh = [Path(cwd_str)] + [
        Path(_from_msys_drive_path(_strip_win32_verbatim_prefix(d)))
        if os.path.isabs(_from_msys_drive_path(_strip_win32_verbatim_prefix(d)))
        else (Path(cwd_str) / _from_msys_drive_path(_strip_win32_verbatim_prefix(d)))
        for d in cd_dirs
    ]
    rel_bases_with_hh = rel_bases_no_hh + [Path.home(), hh, hh / "plugin-data", hh / "cache"]
    real_bases_with_home = rel_bases_no_hh + [Path.home()]

    resolved_targets: list[tuple[str, Path]] = []
    real_resolved_targets: list[tuple[str, Path]] = []
    for raw in raw_cands:
        low_r = raw.lower()
        if low_r.startswith(("http://", "https://", "data:")):
            continue
        if low_r.startswith("swarm-blob://"):
            resolved_targets.append((raw, Path(raw)))
            continue
        clean = _expand_home_and_env(_normalize_uri_or_path_str(raw), hh)
        if not clean:
            continue
        p = Path(clean)
        if p.is_absolute():
            for rv in _realpath_variants(p):
                resolved_targets.append((raw, rv))
                real_resolved_targets.append((raw, rv))
        else:
            bases = rel_bases_no_hh if clean.strip().replace("\\", "/") in (".", "./", "..", "../") else rel_bases_with_hh
            for base in bases:
                for rv in _realpath_variants(base / p):
                    resolved_targets.append((raw, rv))
                    if base in real_bases_with_home:
                        real_resolved_targets.append((raw, rv))

    def _is_inside_guarded(res_p: Path) -> bool:
        if full_bus_dir and any(res_p == bv or res_p.is_relative_to(bv) for bv in bus_vars):
            return True
        if any(res_p == ef or res_p.is_relative_to(ef) for ef in exact_files):
            return True
        if any(res_p == anc for anc in guarded_ancestors):
            return True
        return False

    tools_roots = _hermes_tools_roots(hh_vars)
    protected_hh_roots = tuple(
        dict.fromkeys(pv for hv in hh_vars for sub in _PROTECTED_HH_SUBDIRS for pv in _realpath_variants(hv / sub))
    )
    touched_guarded = [(raw, rp) for raw, rp in resolved_targets if raw.lower().startswith("swarm-blob://") or _is_inside_guarded(rp)]

    # Quick O(1) check before resolving swarm coords when clearly touching nothing guarded
    is_actual_mut = (
        is_write_tool
        or (is_shell and _is_mutating_terminal(shell_args))
        or (is_exec_code and _is_mutating_execute_code(eff_args))
    )
    touched_protected_hh_mut = bool(
        is_actual_mut
        and any(
            (rp == pr or rp.is_relative_to(pr))
            for _, rp in real_resolved_targets
            for pr in protected_hh_roots
        )
    )
    if not touched_protected_hh_mut and is_actual_mut and tools_roots:
        for _, rp in real_resolved_targets:
            if any(rp == tr or rp.is_relative_to(tr) for tr in tools_roots):
                touched_protected_hh_mut = True
                break

    # Resolve coords lazily only when needed (store hint, guarded path, or HERMES_HOME mention)
    coords = _rs._resolve_swarm_coords(session_id) if session_id else None
    is_armed = _rs._is_user_armed(session_id) if session_id else False
    active_swarm = coords is not None
    own_space_dirs = _session_own_space_dirs(coords, session_id=session_id) if active_swarm else []
    own_scratch_dirs = _session_scratch_dirs_for_coords(coords, session_id=session_id) if coords else []
    own_lease_dirs = (
        _session_own_lease_dirs(coords, own_scratch_dirs, hh_vars, session_id=session_id)
        if active_swarm
        else []
    )

    own_blob_dirs = _vault_dirs_for_coords(coords, session_id=session_id) if active_swarm else []

    obfuscated_probe = (is_shell or is_exec_code) and _is_obfuscated_store_probe(
        norm_cmd,
        raw_cands,
        hh_vars,
        active_swarm=active_swarm,
        own_space_dirs=own_space_dirs,
        own_lease_dirs=own_lease_dirs,
        own_scratch_dirs=own_scratch_dirs,
        own_blob_dirs=own_blob_dirs,
        is_read_only_op=not is_actual_mut,
    )
    if not touched_guarded and not has_store_hint and not obfuscated_probe and not touched_protected_hh_mut:
        # Also block active swarm sessions from reading/writing legacy cache/scratch outside own scratch
        if active_swarm:
            cs_vars = _realpath_variants(hh / "cache" / "scratch")
            own_scratch_dirs = _session_scratch_dirs_for_coords(coords, session_id=session_id)
            for _, rp in resolved_targets:
                if any(rp == cs or rp.is_relative_to(cs) for cs in cs_vars):
                    if not any(rp == sd or rp.is_relative_to(sd) for sd in own_scratch_dirs):
                        return "[swarm] Reading or modifying foreign scratch directories is blocked."
        return None

    is_mut = is_actual_mut or is_exec_code
    own_scratch_dirs = _session_scratch_dirs_for_coords(coords, session_id=session_id) if coords else []
    own_wt_dirs = _session_own_worktree_dirs(coords, session_id=session_id) if coords else []

    mut_rps: list[Path] = []
    mut_unresolved = False
    if is_mut:
        raw_mut_targets: list[str] = []
        if is_write_tool:
            raw_mut_targets = _write_targets(eff_tool, eff_args)
        elif is_exec_code:
            _, raw_mut_targets, mut_unresolved = _inspect_execute_code_detail(_terminal_command(eff_args))
        elif is_shell:
            scratch_hint = str(own_scratch_dirs[0]) if own_scratch_dirs else ""
            raw_mut_targets = _mut_target_paths(
                eff_tool,
                shell_args,
                is_write_tool=False,
                is_exec_code=False,
                scratch_dir=scratch_hint,
            )
            for cand in _shell_candidate_texts(norm_cmd):
                c_ana = _analyze_shell(cand)
                c_skel = c_ana["skeleton"]
                if _PYTHON_INLINE_RE.search(c_skel):
                    for chunk in (*c_ana["quoted_literals"], *c_ana["heredoc_bodies"]):
                        sub_mut, _, sub_unres = _inspect_execute_code_detail(chunk)
                        if sub_mut and sub_unres:
                            mut_unresolved = True
                if _NODE_INLINE_RE.search(c_skel):
                    js_chunks_str = _normalize_js_code_for_scan(
                        "\n".join((*c_ana["quoted_literals"], *c_ana["heredoc_bodies"]))
                    )
                    js_blob = js_chunks_str.lower()
                    js_targets = [
                        m.group(1) or m.group(2)
                        for m in _JS_WRITE_TARGET_RE.finditer(js_chunks_str)
                        if (m.group(1) or m.group(2))
                    ]
                    if js_targets:
                        raw_mut_targets.extend(js_targets)
                    elif any(ind in js_blob for ind in _JS_MUTATION_INDICATORS) and not raw_mut_targets:
                        mut_unresolved = True
        base_cwd = _session_or_process_cwd(eff_args)
        for mt in raw_mut_targets:
            m_clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(mt), _hermes_home_dir()))
            if not m_clean:
                continue
            mp = Path(m_clean)
            if mp.is_absolute():
                mut_rps.extend(_realpath_variants(mp))
            elif base_cwd:
                try:
                    mut_rps.extend(_realpath_variants(Path(_from_msys_drive_path(base_cwd)) / mp))
                except Exception:
                    pass

    if touched_protected_hh_mut:
        def _is_non_scratch_protected_hh(rp: Path) -> bool:
            return any(rp == pr or rp.is_relative_to(pr) for pr in protected_hh_roots) and not any(
                rp == sd or rp.is_relative_to(sd) for sd in own_scratch_dirs
            )

        non_scratch_hh_mut = any(_is_non_scratch_protected_hh(mrp) for mrp in mut_rps)
        if not non_scratch_hh_mut:
            if is_write_tool or (is_exec_code and not mut_unresolved):
                non_scratch_hh_mut = False
            elif is_shell:
                raw_cmd_s = _terminal_command(shell_args)
                has_verb_mut = False
                seg_arg_hits_protected = False
                for cand in _shell_candidate_texts(raw_cmd_s):
                    for seg in (_split_shell_segments_outside_quotes(_strip_heredoc_bodies(cand)) or (cand,)):
                        seg_skel = _analyze_shell(seg)["skeleton"]
                        if any(pat.search(seg_skel) for pat in _MUTATING_SHELL_PATTERNS) or _has_mutating_measurement_flag(seg):
                            has_verb_mut = True
                            stoks = _tokenize_shell_segment(_FD_DUP_HEAD_RE.sub(" ", seg).strip())
                            arg_toks = stoks[1:] if stoks else [seg]
                            for at in arg_toks:
                                if not at or at.startswith("-"):
                                    continue
                                aclean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(at), hh))
                                if not aclean:
                                    continue
                                ap = Path(aclean)
                                cand_ps = _realpath_variants(ap) if ap.is_absolute() else (
                                    _realpath_variants(Path(cwd_str) / ap) if cwd_str else ()
                                )
                                if any(_is_non_scratch_protected_hh(cp) for cp in cand_ps):
                                    seg_arg_hits_protected = True
                                    break
                            if seg_arg_hits_protected:
                                break
                    if seg_arg_hits_protected:
                        break
                if seg_arg_hits_protected:
                    non_scratch_hh_mut = True
                elif not has_verb_mut and (mut_unresolved or not mut_rps):
                    non_scratch_hh_mut = any(_is_non_scratch_protected_hh(rp) for _, rp in real_resolved_targets) and not (
                        not active_swarm
                        and _is_invoking_hh_executable_only(raw_cmd_s, hh, protected_hh_roots)
                    )
            else:
                non_scratch_hh_mut = any(_is_non_scratch_protected_hh(rp) for _, rp in real_resolved_targets)
        if non_scratch_hh_mut:
            return "[swarm] Modifying protected HERMES_HOME tool directories is blocked for all sessions."

    if obfuscated_probe:
        return (
            "[swarm] Direct enumeration or inspection of internal swarm-bus storage is "
            "blocked for all sessions. Use `hive_*` tools instead."
        )

    combined_check = norm_cmd + "\n" + folded_blob
    # Strip validated Hermes venv/tools executable tokens AND validated own_scratch_dirs
    # (whose suffix passes _OWN_LEASE_FORBIDDEN_RE) BEFORE checking sensitive store paths
    # so running `<HERMES_HOME>/.../venv/python` or `ls '<own_scratch>/probe.py'` never
    # triggers a false-positive swarm-bus block ([FP-01]).
    _check_no_venv = _strip_hermes_venv_exec_subpaths(combined_check, hh_vars)
    if own_scratch_dirs:
        _check_no_venv = _strip_own_lease_subpaths(_check_no_venv, own_scratch_dirs, hh_vars, allow_env_var=False)
    if not is_mut and own_blob_dirs:
        _check_no_venv = _strip_own_lease_subpaths(_check_no_venv, own_blob_dirs, hh_vars, allow_env_var=False)
    _touches_hh_or_lease = bool(
        _check_no_venv
        and (
            any(tok in _check_no_venv for tok in ("plugin-data", "swarm_lease_dir", "swarm-bus", "hermes_home", ".hermes"))
            or any(str(hv).replace("\\", "/").lower() in _check_no_venv for hv in hh_vars)
        )
    )
    _is_own_ro_blob_only = False
    if is_read_tool and not is_mut and coords is not None and touched_guarded:
        _allowed_blobs_ro = _vault_dirs_for_coords(coords, session_id=session_id)
        if _allowed_blobs_ro and all(
            (".." not in str(_raw))
            and (
                str(_raw).lower().startswith("swarm-blob://")
                or (
                    any(_rp == _bd or _rp.is_relative_to(_bd) for _bd in _allowed_blobs_ro)
                    and not _is_sensitive_store_path(_rp)
                )
            )
            for _raw, _rp in touched_guarded
        ):
            _is_own_ro_blob_only = True
    _is_own_scratch_only = False
    if (is_write_tool or is_read_tool) and coords is not None and touched_guarded and own_scratch_dirs:
        if all(
            (".." not in str(_raw))
            and (not str(_raw).lower().startswith("swarm-blob://"))
            and any(_rp == _sd or _rp.is_relative_to(_sd) for _sd in own_scratch_dirs)
            and not _is_sensitive_store_path(_rp)
            for _raw, _rp in touched_guarded
        ):
            _is_own_scratch_only = True
    if combined_check and (
        _SWARM_STORE_FILES_RE.search(_check_no_venv)
        or "swarm-bus/audit.log" in _check_no_venv
        or ("swarm.db" in _check_no_venv and ("sessions/" in _check_no_venv or "swarm-bus" in _check_no_venv or "plugin-data" in _check_no_venv))
        or (
            _touches_hh_or_lease
            and not _is_own_ro_blob_only
            and not _is_own_scratch_only
            and bool(_SHARED_SENSITIVE_FILE_RE.search(_check_no_venv))
        )
    ):
        return (
            "[swarm] Direct access to swarm_bus.db, session_lineage.db, playbooks.db, or swarm session stores is "
            "blocked for all sessions. Use `hive_*` tools instead."
        )

    # Cold / non-swarm sessions (coords is None and not is_armed): only block swarm-bus internals
    if coords is None and not is_armed:
        for raw, rp in touched_guarded:
            if raw.lower().startswith("swarm-blob://"):
                return "[swarm] Access to swarm blob URIs outside an active session is blocked."
            name_low = rp.name.lower()
            if name_low == "runtime_config_overrides.json":
                return (
                    "[swarm] Direct access to runtime_config_overrides.json is blocked for all sessions. "
                    "Use plugin settings instead."
                )
            if name_low.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")) or name_low == "audit.log":
                return (
                    "[swarm] Direct access to swarm_bus.db, session_lineage.db, or internal store files is "
                    "blocked for all sessions. Use `hive_*` tools instead."
                )
            if full_bus_dir and any(rp == bv or rp.is_relative_to(bv) for bv in bus_vars):
                return "[swarm] Direct access to internal swarm-bus storage is blocked outside an active swarm."
            if any(rp == ef or rp.is_relative_to(ef) for ef in exact_files):
                return "[swarm] Direct access to internal swarm-bus storage is blocked outside an active swarm."
        if has_store_hint and combined_check:
            has_explicit_bus_store = any(
                tok in combined_check
                for tok in (
                    "swarm-bus/sessions",
                    "swarm-bus/blobs",
                    "swarm-bus/audit.log",
                    "swarm_bus.db",
                    "session_lineage.db",
                    "playbooks.db",
                    "plugin-data/swarm-bus",
                    "runtime_config_overrides.json",
                    "hermes-swarm/state/runtime_config_overrides",
                    "hermes-swarm/state/missions",
                    "hermes-swarm/missions",
                )
            )
            if has_explicit_bus_store:
                return "[swarm] Direct access to internal swarm-bus storage is blocked for all sessions."
        return None

    for raw, rp in touched_guarded:
        if raw.lower().startswith("swarm-blob://"):
            if is_mut or not coords or not _is_active_vault_read(eff_tool, {"path": raw}, coords, session_id=session_id):
                return "[swarm] Access to swarm blob URIs outside your own active session is blocked."
            continue
        name_low = rp.name.lower()
        if name_low == "runtime_config_overrides.json":
            return (
                "[swarm] Direct access to runtime_config_overrides.json is blocked for all sessions. "
                "Use plugin settings instead."
            )
        if name_low.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")) or name_low == "audit.log":
            return (
                "[swarm] Direct access to swarm_bus.db, session_lineage.db, or internal store files is "
                "blocked for all sessions. Use `hive_*` tools instead."
            )
        if any(rp == anc for anc in guarded_ancestors):
            return (
                "[swarm] Listing or searching internal `swarm-bus` root is "
                "blocked. Use `hive_*` tools or your assigned workspace/scratch instead."
            )
        if not coords:
            return "[swarm] Access to internal swarm-bus or session scratch storage is blocked outside an active owned swarm."
        allowed_blobs = _vault_dirs_for_coords(coords, session_id=session_id)
        in_own_blob = any(rp == d or rp.is_relative_to(d) for d in allowed_blobs)
        in_own_scratch = any(rp == d or rp.is_relative_to(d) for d in own_scratch_dirs)
        in_own_worktree = any(rp == d or rp.is_relative_to(d) for d in own_wt_dirs)
        in_own_lease = any(rp == d or rp.is_relative_to(d) for d in own_lease_dirs)
        is_rp_mut = is_mut and (
            mut_unresolved
            or not mut_rps
            or any(rp == mrp or rp.is_relative_to(mrp) or mrp.is_relative_to(rp) for mrp in mut_rps)
        )
        if is_rp_mut:
            if not (in_own_scratch or in_own_worktree or in_own_lease):
                return "[swarm] Modifying internal swarm-bus, blob, mission, or other sessions' scratch paths is blocked."
        else:
            if (eff_tool in ("execute_code",) and mut_unresolved) or not (in_own_blob or in_own_scratch or in_own_worktree or in_own_lease):
                return "[swarm] Reading internal swarm-bus, foreign mission, other sessions' blobs, or other sessions' scratch directories is blocked."

    if has_store_hint and not touched_guarded and combined_check:
        raw_lows = {rc.replace("\\", "/").lower() for rc in raw_cands}
        owns_scratch_ref = bool((own_scratch_dirs or own_wt_dirs or own_lease_dirs) and _cmd_mentions_own_scratch(combined_check, [*own_scratch_dirs, *own_wt_dirs, *own_lease_dirs]))
        has_explicit_bus_store = any(
            tok in combined_check
            for tok in (
                "swarm-bus/sessions",
                "swarm-bus/blobs",
                "swarm-bus/audit.log",
                "swarm_bus.db",
                "session_lineage.db",
                "playbooks.db",
                "runtime_config_overrides.json",
                "hermes-swarm/state/runtime_config_overrides",
            )
        )
        if (has_explicit_bus_store and not owns_scratch_ref) or (
            any(tok in combined_check for tok in ("plugin-data/swarm-bus", "hermes-swarm/state/missions", "hermes-swarm/missions"))
            and not owns_scratch_ref
        ):
            return "[swarm] Direct access to internal swarm-bus storage is blocked for all sessions."
        if ("swarm-bus" in raw_lows or "swarm_bus" in raw_lows or "session_lineage" in raw_lows) and not owns_scratch_ref and any(
            ind in combined_check for ind in ("plugin-data", "sessions", "blobs", "sqlite", "listdir", "iterdir", "glob", "iglob", "rglob", "walk", "open(", "joinpath", "join-path", "scandir", "swarm")
        ):
            return "[swarm] Direct access to internal swarm-bus storage is blocked for all sessions."
    return None

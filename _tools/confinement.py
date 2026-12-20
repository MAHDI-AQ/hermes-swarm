"""Swarm tools submodule: confinement."""
from __future__ import annotations

import contextlib, json, os, re
from pathlib import Path
from typing import Any

from ._ref import tools_ref as _t

def _allowed_attachment_roots(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    root_id: str,
    *,
    producer_session: str = "",
    step_id: int = 0,
    ctx: Any = None,
    db_file: str = "",
    allow_cwd_fallback: bool = True,
) -> tuple[list[tuple[Path, Path]], list[Path]]:
    """Return (allowed_root_pairs, rel_resolution_bases) for attachment ingestion."""
    roots: list[tuple[Path, Path]] = []
    seen: set[str] = set()
    ws_candidates: list[str] = []

    def _collect_scope_ws(sc_obj: dict[str, Any] | None) -> None:
        if not isinstance(sc_obj, dict):
            return
        for k_obj, k_json in (("loop_spec", "loop_spec_json"), ("vision_anchor", "vision_anchor_json")):
            obj = sc_obj.get(k_obj)
            if not isinstance(obj, dict):
                obj = _t._driver._json_loads(sc_obj.get(k_json), {})
            if isinstance(obj, dict):
                for wk in _t._WS_ROOT_KEYS:
                    val = str(obj.get(wk) or "").strip()
                    if val and val not in ("/", "\\"):
                        ws_candidates.append(val)
        sp = str(sc_obj.get("scope_path") or "").strip()
        sc_sid = str(sc_obj.get("scope_id") or "")
        if sp and sp not in ("/", "\\") and (not sc_sid or not sp.endswith(f"/{sc_sid}")):
            if _t._REAL_SCOPE_PATH_RE.match(sp):
                with contextlib.suppress(Exception):
                    sp_p = Path(os.path.abspath(os.path.expanduser(sp)))
                    if sp_p.is_dir() and _t._is_safe_workspace_dir(Path(os.path.realpath(sp_p))):
                        ws_candidates.append(sp)

    _collect_scope_ws(scope)
    if not ws_candidates and conn is not None and isinstance(scope, dict):
        cur_pid = str(scope.get("parent_scope_id") or "").strip()
        visited = {scope_id}
        while cur_pid and cur_pid not in visited and len(visited) <= 16:
            visited.add(cur_pid)
            anc = _t._bus.scope_get(conn, cur_pid)
            if not anc:
                break
            _collect_scope_ws(anc)
            if ws_candidates:
                break
            cur_pid = str(anc.get("parent_scope_id") or "").strip()

    wt_candidates: list[str] = []
    scratch_candidates: list[str] = []
    step_ws_candidates: list[str] = []
    step_granted_files: list[str] = []
    caller_canon = ""
    caller_lane = ""
    caller_is_owner_or_coord = not bool(producer_session)
    if conn is not None and scope_id:
        part_own_dir = _t._partition_owner_for_scope(conn, scope)
        if producer_session:
            canon = _t._canonical_session(conn, scope_id, producer_session) or producer_session
            caller_canon = canon
            scope_own = str((scope or {}).get("owner_session") or "")
            m_row = _t._bus.member_row(conn, scope_id, canon)
            if m_row is None and hasattr(_t._bus, "resolve_member"):
                with contextlib.suppress(Exception):
                    m_row = _t._bus.resolve_member(conn, scope_id, producer_session)
            if canon == scope_own or (
                m_row is not None and _t._driver.is_coordinator_role(str(m_row.get("role_profile") or ""))
            ):
                caller_is_owner_or_coord = True
            if isinstance(m_row, dict):
                wt = str(m_row.get("worktree_path") or "").strip()
                if wt:
                    wt_candidates.append(wt)
                for ap in (_t._driver._json_loads(m_row.get("allowed_paths_json"), []) or []):
                    if isinstance(ap, str) and ap.strip():
                        step_granted_files.append(ap.strip())
                rname = str(m_row.get("role_name") or "").strip()
                if rname:
                    caller_lane = rname
                if rname and hasattr(_t._driver, "_lane_scratch_dir"):
                    with contextlib.suppress(Exception):
                        lsd = str(
                            _t._driver._lane_scratch_dir(
                                scope_id,
                                rname,
                                root_owner_session=part_own_dir,
                                db_path=db_file,
                            )
                            or ""
                        ).strip()
                        if lsd:
                            scratch_candidates.append(lsd)
        with contextlib.suppress(Exception):
            for r in conn.execute(
                "SELECT worktree_path FROM roster WHERE scope_id = ? AND trim(worktree_path) != ''",
                (scope_id,),
            ).fetchall():
                wt = str(r["worktree_path"] or "").strip()
                if wt and wt not in wt_candidates:
                    wt_candidates.append(wt)
        if int(step_id or 0) > 0:
            st = _t._driver._step_fetch(conn, scope_id, int(step_id))
            if isinstance(st, dict):
                pkt = _t._driver._json_loads(st.get("work_packet_json"), {})
                st_owner = str(st.get("child_session") or "").strip()
                is_own_step = caller_is_owner_or_coord or not caller_canon or not st_owner or st_owner == caller_canon
                if isinstance(pkt, dict):
                    if is_own_step:
                        sd = str(pkt.get("scratch_dir") or "").strip()
                        if sd:
                            scratch_candidates.append(sd)
                        s_lane = str(pkt.get("lane_key") or st.get("lane_key") or "").strip()
                        if s_lane and not caller_lane:
                            caller_lane = s_lane
                        if s_lane and hasattr(_t._driver, "_lane_scratch_dir"):
                            with contextlib.suppress(Exception):
                                lsd_st = str(
                                    _t._driver._lane_scratch_dir(
                                        scope_id,
                                        s_lane,
                                        root_owner_session=part_own_dir,
                                        db_path=db_file,
                                    )
                                    or ""
                                ).strip()
                                if lsd_st and lsd_st not in scratch_candidates:
                                    scratch_candidates.append(lsd_st)
                    wt = str(pkt.get("worktree_path") or "").strip()
                    if wt:
                        wt_candidates.append(wt)
                    for wk in _t._WS_ROOT_KEYS:
                        val = str(pkt.get(wk) or "").strip()
                        if val and val not in ("/", "\\"):
                            step_ws_candidates.append(val)
                    for ap in (pkt.get("allowed_paths") or []):
                        if isinstance(ap, str) and ap.strip():
                            step_granted_files.append(ap.strip())

    facts_ws_candidates = _t._facts_workspace_roots(conn, scope_id, scope)

    ctx_cwd = ""
    if ctx is not None and hasattr(ctx, "session_cwd"):
        with contextlib.suppress(Exception):
            ctx_cwd = str(ctx.session_cwd() or "").strip()

    def _is_valid_ws_str(raw_dir: str) -> bool:
        s_ws = str(raw_dir or "").strip()
        if not s_ws or s_ws in ("/", "\\") or _t._has_ntfs_ads_or_trailing_junk(s_ws):
            return False
        try:
            lex_ws = Path(os.path.abspath(os.path.expanduser(_t._normalize_msys_path(s_ws))))
            if _t._is_symlink_or_reparse_point(lex_ws) or _t._has_reparse_or_symlink_ancestor(lex_ws, allow_readonly_deps=True):
                return False
            res_ws = Path(os.path.realpath(lex_ws))
            return _t._is_safe_workspace_dir(res_ws)
        except Exception:
            return False

    eff_grant_paths: list[str] = list(step_granted_files)
    if _t._policies is not None:
        role_for_cap = str((locals().get("m_row") or {}).get("role_profile") or ("coordinator" if caller_is_owner_or_coord else "coder")).strip()
        cap_fn = getattr(_t._policies, "resolve_effective_capabilities", None)
        if callable(cap_fn):
            with contextlib.suppress(Exception):
                cap_sig = _t._bus_fn_params(cap_fn)
                cap_kw: dict[str, Any] = {}
                for k_opt, v_opt in (
                    ("allowed_paths", step_granted_files or None),
                    ("read_only", None),
                    ("worktree_path", wt_candidates[0] if wt_candidates else ""),
                    ("scratch_dir", scratch_candidates[0] if scratch_candidates else ""),
                    ("scope", scope),
                ):
                    if k_opt in cap_sig:
                        cap_kw[k_opt] = v_opt
                cap_res = cap_fn(role_for_cap, **cap_kw)
                for attr in ("write_paths", "review_paths", "allowed_paths", "publish_roots"):
                    vals = getattr(cap_res, attr, None)
                    if vals:
                        eff_grant_paths.extend(str(x) for x in vals if str(x).strip())
        elif hasattr(_t._policies, "resolve_effective_write_policy"):
            with contextlib.suppress(Exception):
                ewp = _t._policies.resolve_effective_write_policy(
                    role_for_cap,
                    allowed_paths=step_granted_files or None,
                )
                eff_grant_paths.extend(str(x) for x in (ewp.write_paths or ()) if str(x).strip())
                eff_grant_paths.extend(str(x) for x in (ewp.review_paths or ()) if str(x).strip())

    granted_abs_roots: list[str] = []
    for raw_gp in dict.fromkeys(eff_grant_paths):
        gp_s = _t._normalize_msys_path(str(raw_gp or "").strip())
        if not gp_s or _t._has_ntfs_ads_or_trailing_junk(gp_s):
            continue
        # Strip trailing glob segments to find concrete root dir for absolute granted paths.
        gp_base = re.sub(r"[\\/]+\*+.*$", "", gp_s).strip()
        if any(ch in gp_base for ch in "*?["):
            prefix_parts = []
            for seg in gp_base.replace("\\", "/").split("/"):
                if any(ch in seg for ch in "*?["):
                    break
                prefix_parts.append(seg)
            gp_base = "/".join(prefix_parts)
        if not gp_base or gp_base in ("/", "\\"):
            continue
        with contextlib.suppress(Exception):
            gp_p = Path(os.path.expanduser(gp_base))
            if not gp_p.is_absolute():
                continue
            cand_dir = _t._resolve_ws_dir_token(gp_base, allow_file_parent=True, prefer_repo_for_file=False)
            if not cand_dir:
                abs_gp = Path(os.path.abspath(str(gp_p)))
                dir_try = abs_gp if abs_gp.is_dir() else abs_gp.parent
                if _is_valid_ws_str(str(dir_try)):
                    cand_dir = str(dir_try)
            if cand_dir and _is_valid_ws_str(cand_dir) and cand_dir not in granted_abs_roots:
                granted_abs_roots.append(cand_dir)

    scoped_ws_roots = [
        c for c in (*wt_candidates, *ws_candidates, *step_ws_candidates, *facts_ws_candidates, *granted_abs_roots)
        if _is_valid_ws_str(c)
    ]
    if not scoped_ws_roots and step_granted_files:
        inferred = _t._extract_explicit_workspace_root(paths=step_granted_files)
        if inferred and _is_valid_ws_str(inferred):
            scoped_ws_roots.append(inferred)

    eff_ws_candidates: list[str] = []
    if not scoped_ws_roots:
        fallbacks = (ctx_cwd, _t.resolve_agent_cwd()) if allow_cwd_fallback else (ctx_cwd,)
        for fb in fallbacks:
            if fb and _is_valid_ws_str(fb):
                eff_ws_candidates.append(fb)
                break

    rel_bases: list[Path] = []
    rel_seen: set[str] = set()

    def _add_rel_base(raw_dir: str, *, require_workspace_safe: bool = True) -> None:
        if not raw_dir or raw_dir in ("/", "\\"):
            return
        try:
            bp = Path(os.path.abspath(os.path.expanduser(raw_dir)))
            if _t._is_symlink_or_reparse_point(bp) or _t._has_reparse_or_symlink_ancestor(bp):
                return
            res_bp = Path(os.path.realpath(bp))
            if _t._is_symlink_or_reparse_point(res_bp) or _t._has_reparse_or_symlink_ancestor(res_bp):
                return
            if require_workspace_safe and not _t._is_safe_workspace_dir(res_bp):
                return
            bk = os.path.normcase(str(bp))
            if bk not in rel_seen:
                rel_seen.add(bk)
                rel_bases.append(bp)
        except Exception:
            return

    for base_raw in (*scoped_ws_roots, *eff_ws_candidates):
        if _t._add_confined_root(roots, seen, base_raw, require_workspace_safe=True):
            _add_rel_base(base_raw, require_workspace_safe=True)

    # Include ctx.session_cwd() as a relative resolution base when already confined within scoped roots
    # (never widen confined roots to a test/user home parent directory).
    if ctx_cwd and scoped_ws_roots:
        try:
            ctx_abs = Path(os.path.abspath(os.path.expanduser(ctx_cwd)))
            if not _t._is_symlink_or_reparse_point(ctx_abs) and not _t._has_reparse_or_symlink_ancestor(ctx_abs):
                ctx_res = Path(os.path.realpath(ctx_abs))
                if _t._is_safe_workspace_dir(ctx_res) and any(_t._is_path_under_root(ctx_res, res_r) for _, res_r in roots):
                    _add_rel_base(ctx_cwd, require_workspace_safe=True)
        except Exception:
            pass

    part_owner = _t._partition_owner_for_scope(conn, scope)
    scratch_fn = getattr(_t._bus, "scratch_root_for_owner", None)
    if callable(scratch_fn):
        with contextlib.suppress(Exception):
            sd_owner = str(scratch_fn(part_owner, scope_id, base_db_path=db_file) or "").strip()
            if sd_owner:
                scratch_candidates.append(sd_owner)
    for sc_dir in scratch_candidates:
        if _t._add_confined_root(roots, seen, sc_dir, require_workspace_safe=False):
            _add_rel_base(sc_dir, require_workspace_safe=False)

    vault_dirs: list[str] = []
    blob_root_fn = getattr(_t._bus, "blob_root_for_owner", None)
    if callable(blob_root_fn):
        for target_id in dict.fromkeys(x for x in (scope_id, root_id) if x):
            with contextlib.suppress(Exception):
                br = str(blob_root_fn(part_owner, target_id, db_file) or "").strip()
                if br:
                    vault_dirs.append(br)
    vault_fn = getattr(_t._bus, "blob_vault_dir", None)
    if callable(vault_fn):
        for target_id in dict.fromkeys(x for x in (scope_id, root_id) if x):
            with contextlib.suppress(Exception):
                vd = str(vault_fn(target_id, db_path=db_file, owner_session=part_owner) or "").strip()
                if vd:
                    vault_dirs.append(vd)
    for vd in vault_dirs:
        _t._add_confined_root(roots, seen, vd, require_workspace_safe=False)

    return roots, rel_bases

def _foreign_lane_scratch_roots(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    *,
    producer_session: str = "",
    db_file: str = "",
) -> list[Path]:
    """Return sibling lane scratch directories to exclude for non-coordinator specialist attachments."""
    if conn is None or not scope_id or not producer_session:
        return []
    canon = _t._canonical_session(conn, scope_id, producer_session) or producer_session
    scope_own = str((scope or {}).get("owner_session") or "")
    if canon == scope_own:
        return []
    m_self = _t._bus.member_row(conn, scope_id, canon)
    if m_self is not None and _t._driver.is_coordinator_role(str(m_self.get("role_profile") or "")):
        return []
    self_lane = str((m_self or {}).get("role_name") or "").strip().lower()
    part_owner = _t._partition_owner_for_scope(conn, scope)
    excluded: list[Path] = []
    seen_norms: set[str] = set()
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT child_session, role_name FROM roster WHERE scope_id = ?",
            (scope_id,),
        ).fetchall():
            cs = str(r["child_session"] or "").strip()
            rname = str(r["role_name"] or "").strip()
            if not rname or cs == canon or (self_lane and rname.lower() == self_lane):
                continue
            if hasattr(_t._driver, "_lane_scratch_dir"):
                raw_d = str(
                    _t._driver._lane_scratch_dir(
                        scope_id,
                        rname,
                        root_owner_session=part_owner,
                        db_path=db_file,
                    )
                    or ""
                ).strip()
                if raw_d:
                    res = Path(os.path.realpath(os.path.abspath(os.path.expanduser(raw_d))))
                    nk = os.path.normcase(str(res))
                    if nk not in seen_norms:
                        seen_norms.add(nk)
                        excluded.append(res)
    return excluded

def _resolve_confined_attachment_path(
    raw_path: str,
    allowed_roots: list[tuple[Path, Path]],
    rel_bases: list[Path],
    *,
    excluded_roots: list[Path] | None = None,
    allow_readonly_deps: bool = True,
) -> Path:
    """Resolve raw_path strictly within allowed_roots, rejecting symlinks, junctions, ADS, DBs, and foreign scratch."""
    if _t._has_ntfs_ads_or_trailing_junk(raw_path):
        raise ValueError(_t._OUTSIDE_PATH_ERR)
    norm_raw = _t._normalize_msys_path(raw_path)
    if _t._has_ntfs_ads_or_trailing_junk(norm_raw):
        raise ValueError(_t._OUTSIDE_PATH_ERR)
    raw_expanded = Path(os.path.expanduser(norm_raw))
    if _t._is_symlink_or_reparse_point(raw_expanded):
        raise ValueError(_t._OUTSIDE_PATH_ERR)
    has_dotdot = ".." in raw_expanded.parts
    if raw_expanded.is_absolute():
        abs_pairs: list[tuple[Path | None, Path]] = [(None, Path(os.path.abspath(str(raw_expanded))))]
    elif rel_bases:
        abs_pairs = [(b, Path(os.path.abspath(str(b / raw_expanded)))) for b in rel_bases]
    else:
        abs_pairs = [(None, Path(os.path.abspath(str(raw_expanded))))]

    chosen_abs: Path | None = None
    chosen_res: Path | None = None
    for base_p, abs_cand in abs_pairs:
        if _t._is_symlink_or_reparse_point(abs_cand):
            raise ValueError(_t._OUTSIDE_PATH_ERR)
        lex_hits = [lex_r for lex_r, _ in allowed_roots if _t._is_path_under_root(abs_cand, lex_r)]
        if lex_hits and any(_t._has_symlink_component(abs_cand, lr, allow_readonly_deps=allow_readonly_deps) for lr in lex_hits):
            raise ValueError(_t._OUTSIDE_PATH_ERR)
        if _t._has_reparse_or_symlink_ancestor(abs_cand, allow_readonly_deps=allow_readonly_deps):
            raise ValueError(_t._OUTSIDE_PATH_ERR)
        try:
            res_cand = Path(os.path.realpath(abs_cand))
        except Exception as exc:
            raise ValueError(_t._OUTSIDE_PATH_ERR) from exc
        if _t._is_disallowed_attachment_file(res_cand):
            raise ValueError(_t._OUTSIDE_PATH_ERR)
        if excluded_roots and any(_t._is_path_under_root(res_cand, ex_r) for ex_r in excluded_roots):
            raise ValueError(_t._OUTSIDE_PATH_ERR)
        if has_dotdot and base_p is not None:
            try:
                base_res = Path(os.path.realpath(base_p))
            except Exception as exc:
                raise ValueError(_t._OUTSIDE_PATH_ERR) from exc
            if not _t._is_path_under_root(res_cand, base_res):
                continue
        if any(_t._is_path_under_root(res_cand, res_r) for _, res_r in allowed_roots):
            if chosen_abs is None:
                chosen_abs, chosen_res = abs_cand, res_cand
            if res_cand.is_file():
                chosen_abs, chosen_res = abs_cand, res_cand
                break
            if res_cand.exists() and not chosen_res.is_file():
                chosen_abs, chosen_res = abs_cand, res_cand

    if chosen_abs is None or chosen_res is None:
        raise ValueError(_t._OUTSIDE_PATH_ERR)
    if _t._is_symlink_or_reparse_point(chosen_res) or _t._is_disallowed_attachment_file(chosen_res):
        raise ValueError(_t._OUTSIDE_PATH_ERR)
    if excluded_roots and any(_t._is_path_under_root(chosen_res, ex_r) for ex_r in excluded_roots):
        raise ValueError(_t._OUTSIDE_PATH_ERR)
    if not chosen_res.is_file():
        raise ValueError(f"attachment file not found: {raw_path!r}")
    return chosen_res

def _ingest_attachments(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    raw_attachments: Any,
    *,
    producer_session: str,
    step_id: int = 0,
    attempt: int = 1,
    ctx: Any = None,
) -> list[dict[str, Any]]:
    """Store file/screenshot/diff attachments in the CAS vault and record artifacts cleanly."""
    if raw_attachments is None:
        return []
    if isinstance(raw_attachments, str):
        s = raw_attachments.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                raw_attachments = json.loads(s)
            except Exception:
                raw_attachments = [p.strip() for p in s.split(",") if p.strip()]
        else:
            raw_attachments = [p.strip() for p in s.split(",") if p.strip()]
    if not isinstance(raw_attachments, (list, tuple)):
        raise ValueError(f"attachments must be a list of paths or objects, got {type(raw_attachments).__name__}")
    if not raw_attachments:
        return []

    root_id = str((scope or {}).get("root_swarm_id") or scope_id)
    db_file = _t._conn_db_file(conn)
    part_owner = _t._partition_owner_for_scope(conn, scope)
    allowed_roots, rel_bases = _allowed_attachment_roots(
        conn,
        scope or {},
        scope_id,
        root_id,
        producer_session=producer_session,
        step_id=step_id,
        ctx=ctx,
        db_file=db_file,
    )
    excluded_roots = _foreign_lane_scratch_roots(
        conn,
        scope or {},
        scope_id,
        producer_session=producer_session,
        db_file=db_file,
    )

    store_file_fn = getattr(_t._bus, "blob_store_file", None)
    store_bytes_fn = getattr(_t._bus, "blob_store_bytes", None)
    art_types = set(getattr(_t._bus, "ARTIFACT_TYPES", ()) or ())
    art_params = _t._bus_fn_params(_t._bus.artifact_add)

    out: list[dict[str, Any]] = []
    for item in raw_attachments:
        if isinstance(item, int) and not isinstance(item, bool):
            if conn is None or not scope_id or item <= 0:
                raise ValueError(f"invalid attachment artifact ID: {item!r}")
            row = conn.execute(
                "SELECT id, name, type, mime_type, byte_size, sha256, uri FROM artifacts WHERE scope_id = ? AND id = ?",
                (scope_id, int(item)),
            ).fetchone()
            if row is None:
                raise ValueError(f"attachment artifact #{item} not found in scope {scope_id!r}")
            akind = str(row["type"] or "file").strip().lower() or "file"
            aname = str(row["name"] or f"artifact-{item}").strip()
            auri = str(row["uri"] or "").strip()
            asha = str(row["sha256"] or "").strip()
            out.append(
                {
                    "kind": akind,
                    "name": aname,
                    "path": auri or aname,
                    "uri": auri,
                    "caption": "",
                    "mime": str(row["mime_type"] or ""),
                    "bytes": int(row["byte_size"] or 0),
                    "sha256": asha,
                    "artifact_id": int(row["id"]),
                    "hint": _t._attachment_inspect_hint(akind),
                }
            )
            continue
        if isinstance(item, str):
            raw_path = item.strip()
            kind = ""
            name = ""
            caption = ""
            inline_text = ""
        elif isinstance(item, dict):
            raw_path = str(item.get("path") or item.get("file_path") or "").strip()
            kind = str(item.get("kind") or item.get("type") or "").strip().lower()
            name = str(item.get("name") or "").strip()
            caption = str(item.get("caption") or "").strip()
            inline_text = str(item.get("text") or item.get("content") or "")
        else:
            raise ValueError("each attachment must be a file path string or {path, kind?, name?, caption?}")

        desc: dict[str, Any]
        if raw_path:
            if raw_path.startswith("swarm-blob://"):
                rest = raw_path[len("swarm-blob://"):]
                if not rest or "\\" in rest or "?" in rest or "#" in rest:
                    raise ValueError("Invalid swarm-blob URI.")
                parts = rest.split("/")
                if len(parts) != 2:
                    raise ValueError("Invalid swarm-blob URI.")
                authority, sha_tail = parts[0].strip(), parts[1].strip()
                safe_root_fn = getattr(_t._bus, "_safe_blob_root", None)
                expected_auth = (
                    safe_root_fn(root_id)
                    if callable(safe_root_fn)
                    else re.sub(r"[^A-Za-z0-9_.:-]+", "_", root_id).strip("._-") or "scope"
                )
                if not authority or authority != expected_auth:
                    raise ValueError("swarm-blob URI does not belong to this swarm scope.")
                clean_sha = sha_tail.split(".", 1)[0].strip().lower()
                if not re.match(r"^[0-9a-f]{64}$", clean_sha):
                    raise ValueError("Invalid swarm-blob URI digest.")
                inferred_kind = kind or "file"
                desc = {
                    "kind": inferred_kind,
                    "name": name or Path(raw_path).name or "attachment",
                    "path": raw_path,
                    "uri": raw_path,
                    "caption": caption,
                    "mime": "",
                    "bytes": 0,
                    "sha256": clean_sha,
                }
            elif raw_path.startswith(("http://", "https://")):
                inferred_kind = kind or "url"
                desc = {
                    "kind": inferred_kind,
                    "name": name or Path(raw_path).name or "attachment",
                    "path": raw_path,
                    "uri": raw_path,
                    "caption": caption,
                    "mime": "",
                    "bytes": 0,
                    "sha256": "",
                }
            else:
                cand = _resolve_confined_attachment_path(
                    raw_path, allowed_roots, rel_bases, excluded_roots=excluded_roots
                )
                inferred_kind = kind or _t._guess_attachment_kind(cand)
                if callable(store_file_fn):
                    sf_kw: dict[str, Any] = {
                        "kind": inferred_kind,
                        "name": name or cand.name,
                        "caption": caption,
                        "db_path": db_file,
                    }
                    if part_owner and _t._BUS_CAPS.has(store_file_fn, "owner_session"):
                        sf_kw["owner_session"] = part_owner
                    desc = dict(store_file_fn(cand, root_id, **sf_kw))
                    desc["source_path"] = str(cand)
                else:
                    desc = {
                        "kind": inferred_kind,
                        "name": name or cand.name,
                        "path": str(cand),
                        "uri": str(cand),
                        "caption": caption,
                        "mime": "",
                        "bytes": int(cand.stat().st_size),
                        "sha256": "",
                    }
        elif inline_text:
            inferred_kind = kind or "report"
            if callable(store_bytes_fn):
                sb_kw: dict[str, Any] = {
                    "kind": inferred_kind,
                    "name": name or f"{inferred_kind}.txt",
                    "caption": caption,
                    "db_path": db_file,
                }
                if part_owner and _t._BUS_CAPS.has(store_bytes_fn, "owner_session"):
                    sb_kw["owner_session"] = part_owner
                desc = dict(
                    store_bytes_fn(
                        inline_text.encode("utf-8", errors="replace"),
                        root_id,
                        **sb_kw,
                    )
                )
            else:
                desc = {
                    "kind": inferred_kind,
                    "name": name or f"{inferred_kind}.txt",
                    "path": "",
                    "uri": "",
                    "caption": caption,
                    "mime": "text/plain",
                    "bytes": len(inline_text.encode("utf-8", errors="replace")),
                    "sha256": "",
                }
        else:
            raise ValueError("attachment requires a valid 'path'")

        dkind = str(desc.get("kind") or kind or "file").lower()
        desc["kind"] = dkind
        desc["hint"] = _t._attachment_inspect_hint(dkind)
        art_tv = dkind if dkind in art_types else ("delta" if dkind in ("diff", "file") else "evidence")
        art_name = str(desc.get("name") or f"{dkind}:{len(out) + 1}")[:128]
        art_slug = art_name.split("#", 1)[0].strip() if "#" in art_name else art_name
        art_slug = art_slug[:128] or f"{dkind}:{len(out) + 1}"
        art_meta = {
            "kind": dkind,
            "path": str(desc.get("path") or ""),
            "mime": str(desc.get("mime") or ""),
            "bytes": int(desc.get("bytes") or 0),
            "sha256": str(desc.get("sha256") or ""),
            "uri": str(desc.get("uri") or ""),
            "caption": str(desc.get("caption") or ""),
        }
        art_kw: dict[str, Any] = {
            "type_value": art_tv,
            "body": str(desc.get("caption") or desc.get("path") or desc.get("uri") or ""),
            "meta": art_meta,
            "step_id": int(step_id or 0),
            "attempt": max(1, int(attempt or 1)),
        }
        for k_opt, v_opt in (
            ("mime_type", desc.get("mime") or ""),
            ("byte_size", int(desc.get("bytes") or 0)),
            ("sha256", desc.get("sha256") or ""),
            ("uri", desc.get("uri") or ""),
        ):
            if k_opt in art_params:
                art_kw[k_opt] = v_opt
        try:
            art_res = _t._bus.artifact_add(conn, scope_id, producer_session or "owner", art_slug, **art_kw)
        except Exception as exc:
            _t.logger.warning(
                "artifact_add failed during _ingest_attachments (scope=%s, name=%s): %s",
                scope_id,
                art_slug,
                exc,
            )
            raise ValueError(f"failed to record artifact {art_slug!r}: {exc}") from exc
        if not isinstance(art_res, dict) or not art_res.get("id"):
            _t.logger.warning(
                "artifact_add returned invalid result during _ingest_attachments (scope=%s, name=%s): %r",
                scope_id,
                art_slug,
                art_res,
            )
            raise ValueError(f"failed to record artifact {art_slug!r}: artifact_add returned no artifact_id")
        desc["artifact_id"] = int(art_res["id"])
        out.append(desc)
    return out

def _record_attachments_message_link(conn: Any, attachments: list[dict[str, Any]], message_id: int) -> None:
    if not (attachments and message_id):
        return
    art_ids = [int(a["artifact_id"]) for a in attachments if isinstance(a, dict) and a.get("artifact_id")]
    if not art_ids:
        return
    with contextlib.suppress(Exception):
        ph = ",".join("?" for _ in art_ids)
        _t._driver._db_write(
            conn,
            lambda: conn.execute(
                f"UPDATE artifacts SET message_id = ? WHERE id IN ({ph})",
                (int(message_id), *art_ids),
            ),
        )

def _is_binary_artifact_bytes(raw_bytes: bytes, *, mime: str = "", max_bytes: int = 262144) -> bool:
    if b"\x00" in raw_bytes[:8192]:
        return True
    low_mime = (mime or "").strip().lower()
    if low_mime.startswith(("image/", "audio/", "video/", "application/pdf", "application/zip", "application/x-", "font/")):
        return True
    try:
        raw_bytes.decode("utf-8", errors="strict")
        return False
    except UnicodeDecodeError as exc:
        # Allow a valid multi-byte UTF-8 sequence split cleanly at the read cap.
        if len(raw_bytes) >= max_bytes and exc.start >= len(raw_bytes) - 3:
            try:
                raw_bytes[: exc.start].decode("utf-8", errors="strict")
                return False
            except UnicodeDecodeError:
                return True
        return True

def _read_artifact_bytes(
    conn: Any,
    row: dict[str, Any],
    *,
    max_bytes: int = 262144,
    owner_session: str = "",
    root_id: str = "",
    scope: dict[str, Any] | None = None,
    caller_session: str = "",
    ctx: Any = None,
) -> tuple[bytes | None, str]:
    """Resolve raw artifact bytes (CAS blob URI or strictly confined workspace/scratch path), else fall back to inline body."""
    meta = _t._driver._json_loads(row.get("meta_json"), {})
    if not isinstance(meta, dict):
        meta = {}
    candidates = [str(row.get("uri") or "").strip(), str(meta.get("uri") or "").strip(), str(meta.get("path") or "").strip()]
    db_file_str = _t._conn_db_file(conn) if conn is not None else ""
    db_file = Path(db_file_str) if db_file_str else Path("")
    scope_id = str(row.get("scope_id") or "").strip()
    scope_obj = scope if isinstance(scope, dict) else (_t._bus.scope_get(conn, scope_id) if (conn is not None and scope_id) else {})
    eff_root = str(root_id or (scope_obj or {}).get("root_swarm_id") or scope_id).strip()
    resolve_fn = getattr(_t._bus, "blob_resolve", None)
    uri_fn = getattr(_t._bus, "blob_path_for_uri", None)
    allowed_roots: list[tuple[Path, Path]] | None = None
    rel_bases: list[Path] | None = None
    excluded_roots: list[Path] | None = None
    eff_session = str(caller_session or row.get("producer_session") or "").strip()
    for cand in candidates:
        if not cand:
            continue
        p: Path | None = None
        is_cas = False
        if cand.startswith("swarm-blob://"):
            is_cas = True
            if callable(uri_fn):
                with contextlib.suppress(Exception):
                    kw_uri: dict[str, Any] = {"db_path": db_file}
                    if owner_session and _t._BUS_CAPS.has(uri_fn, "owner_session"):
                        kw_uri["owner_session"] = owner_session
                    resolved_u = uri_fn(cand, **kw_uri)
                    p = Path(str(resolved_u)) if resolved_u is not None else None
            elif callable(resolve_fn):
                with contextlib.suppress(Exception):
                    tail = cand[len("swarm-blob://"):].strip("/")
                    if "/" in tail:
                        sha_part = tail.split("/", 1)[1].split(".", 1)[0].strip().lower()
                        kw_res_u: dict[str, Any] = {"db_path": db_file}
                        if owner_session and _t._BUS_CAPS.has(resolve_fn, "owner_session"):
                            kw_res_u["owner_session"] = owner_session
                        resolved_u = resolve_fn(eff_root, sha_part, **kw_res_u)
                        p = Path(str(resolved_u)) if resolved_u is not None else None
        elif cand.startswith("sha256:"):
            is_cas = True
            if callable(resolve_fn):
                with contextlib.suppress(Exception):
                    kw_res: dict[str, Any] = {"db_path": db_file}
                    if owner_session and _t._BUS_CAPS.has(resolve_fn, "owner_session"):
                        kw_res["owner_session"] = owner_session
                    resolved_s = resolve_fn(eff_root, cand.split(":", 1)[1], **kw_res)
                    p = Path(str(resolved_s)) if resolved_s is not None else None
        elif cand.startswith(("http://", "https://")):
            continue
        else:
            if allowed_roots is None:
                allowed_roots, rel_bases = _allowed_attachment_roots(
                    conn,
                    scope_obj or {},
                    scope_id or eff_root,
                    eff_root,
                    producer_session=eff_session,
                    step_id=int(row.get("step_id") or 0),
                    ctx=ctx,
                    db_file=db_file_str,
                    allow_cwd_fallback=False,
                )
                excluded_roots = _foreign_lane_scratch_roots(
                    conn,
                    scope_obj or {},
                    scope_id or eff_root,
                    producer_session=eff_session,
                    db_file=db_file_str,
                )
            if not allowed_roots:
                continue
            try:
                p = _resolve_confined_attachment_path(
                    cand,
                    allowed_roots,
                    rel_bases or [],
                    excluded_roots=excluded_roots,
                    allow_readonly_deps=False,
                )
            except Exception:
                continue
        if p is not None and not _t._is_symlink_or_reparse_point(p) and p.is_file():
            if not is_cas and _t._is_disallowed_attachment_file(p):
                continue
            try:
                return p.read_bytes()[:max_bytes], ""
            except Exception:
                continue
    return None, str(row.get("body") or "")

def _read_artifact_text(
    conn: Any,
    row: dict[str, Any],
    *,
    max_bytes: int = 262144,
    owner_session: str = "",
    root_id: str = "",
    scope: dict[str, Any] | None = None,
    caller_session: str = "",
    ctx: Any = None,
) -> str:
    """Resolve UTF-8 text body for an artifact row (CAS blob URI, confined workspace path, or inline body)."""
    raw_bytes, inline_body = _read_artifact_bytes(
        conn,
        row,
        max_bytes=max_bytes,
        owner_session=owner_session,
        root_id=root_id,
        scope=scope,
        caller_session=caller_session,
        ctx=ctx,
    )
    if raw_bytes is None:
        return inline_body
    meta = _t._driver._json_loads(row.get("meta_json"), {})
    mime = str(row.get("mime_type") or meta.get("mime") or "")
    if _is_binary_artifact_bytes(raw_bytes, mime=mime, max_bytes=max_bytes):
        return ""
    return raw_bytes.decode("utf-8", errors="replace")

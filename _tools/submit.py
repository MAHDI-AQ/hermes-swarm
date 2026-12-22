"""Swarm tools submodule: submit."""
from __future__ import annotations

import contextlib, hashlib, importlib, json, os, re, subprocess, sys, time
from pathlib import Path
from typing import Any

from ._ref import tools_ref as _t


def _hooks_telemetry():
    """Resolve ``_hooks.telemetry_budget`` lazily (tools must not import hooks at load time)."""
    pkg = (__package__ or "").rpartition(".")[0]
    names = [f"{pkg}._hooks.telemetry_budget"] if pkg else []
    names += ["hermes_swarm._hooks.telemetry_budget", "plugin._hooks.telemetry_budget", "_hooks.telemetry_budget"]
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    if not pkg:
        return None
    with contextlib.suppress(Exception):
        return importlib.import_module(".._hooks.telemetry_budget", package=pkg)
    return None


def _hooks_lifecycle():
    """Resolve ``_hooks.lifecycle`` lazily for the Wave 28.4 brain fold-up helper."""
    pkg = (__package__ or "").rpartition(".")[0]
    names = [f"{pkg}._hooks.lifecycle"] if pkg else []
    names += ["hermes_swarm._hooks.lifecycle", "plugin._hooks.lifecycle", "_hooks.lifecycle"]
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    for name in names:
        if not name or name.startswith("."):
            continue
        with contextlib.suppress(Exception):
            return importlib.import_module(name)
    if not pkg:
        return None
    with contextlib.suppress(Exception):
        return importlib.import_module(".._hooks.lifecycle", package=pkg)
    return None


def _brain_shift_module():
    """Resolve ``_brain.shift_ritual`` lazily for the Wave 28.5 early-victory gate."""
    pkg = (__package__ or "").rpartition(".")[0]
    names = [f"{pkg}._brain.shift_ritual"] if pkg else []
    names += ["hermes_swarm._brain.shift_ritual", "plugin._brain.shift_ritual", "_brain.shift_ritual"]
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    for name in names:
        if not name or name.startswith("."):
            continue
        with contextlib.suppress(Exception):
            return importlib.import_module(name)
    if not pkg:
        return None
    with contextlib.suppress(Exception):
        return importlib.import_module(".._brain.shift_ritual", package=pkg)
    return None


_DIGEST_SKIP_DIRS = frozenset({".git", ".swarm", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache"})


def _compute_content_sha256_digest(
    root: str,
    *,
    files: list[str] | None = None,
    limit: int = 200,
) -> str:
    """Compute a deterministic sorted deliverable content-hash digest for non-git/shadow-git folders."""
    if not root or not os.path.isdir(root):
        return ""
    base = Path(root).resolve()
    candidates: list[tuple[str, Path]] = []
    if files:
        seen_rel: set[str] = set()
        for raw_f in files:
            txt = str(raw_f or "").strip()
            if not txt:
                continue
            try:
                p = Path(txt)
                fp = p.resolve() if p.is_absolute() else (base / txt).resolve()
                if fp != base and base not in fp.parents:
                    continue
                if not fp.is_file():
                    continue
                rel = fp.relative_to(base).as_posix()
            except Exception:
                continue
            if rel in seen_rel:
                continue
            seen_rel.add(rel)
            candidates.append((rel, fp))
    else:
        count = 0
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in _DIGEST_SKIP_DIRS)
            for fn in sorted(filenames):
                if fn.endswith((".pyc", ".pyo")):
                    continue
                fp = Path(dirpath) / fn
                try:
                    if not fp.is_file():
                        continue
                    rel = fp.relative_to(base).as_posix()
                except Exception:
                    continue
                candidates.append((rel, fp))
                count += 1
                if count >= max(1, int(limit)):
                    break
            if count >= max(1, int(limit)):
                break
    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0])
    h = hashlib.sha256()
    hashed_any = False
    for rel, fp in candidates:
        try:
            fh = hashlib.sha256()
            with fp.open("rb") as fobj:
                for chunk in iter(lambda: fobj.read(65536), b""):
                    fh.update(chunk)
            h.update(rel.encode("utf-8", errors="replace"))
            h.update(b"\x00")
            h.update(fh.hexdigest().encode("ascii"))
            h.update(b"\n")
            hashed_any = True
        except OSError:
            continue
    return h.hexdigest() if hashed_any else ""


# ── Wave 29.2 — Silent Craftsman: frictionless 1-shot submit + turn-end auto-harvest ──
def _shadow_git_module() -> Any:
    """Resolve ``_runner.shadow_git`` lazily (works for package and bare-test loads)."""
    pkg = (__package__ or "").rpartition(".")[0]
    names = [f"{pkg}._runner.shadow_git"] if pkg else []
    names += ["hermes_swarm._runner.shadow_git", "plugin._runner.shadow_git", "_runner.shadow_git"]
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    for name in names:
        if not name or name.startswith("."):
            continue
        with contextlib.suppress(Exception):
            return importlib.import_module(name)
    if not pkg:
        return None
    with contextlib.suppress(Exception):
        return importlib.import_module(".._runner.shadow_git", package=pkg)
    return None


def _parse_git_status_paths(root: str) -> list[str]:
    """Parse ``git status --porcelain=v1 -z`` into repo-relative changed paths (fail-safe)."""
    if not root or not os.path.isdir(root):
        return []
    try:
        git_env = _t._clean_git_env()
        prefix = ["git", "--no-optional-locks", "-c", "core.quotepath=false"]
        kw: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 5,
            "check": False,
            "env": git_env,
        }
        if os.name == "nt":
            prefix.extend(["-c", "core.longpaths=true"])
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        base = [*prefix, "-C", root]
        top = subprocess.run([*base, "rev-parse", "--show-toplevel"], **kw)
        if top.returncode != 0:
            return []
        top_dir = str(top.stdout or "").strip()
        if not top_dir or os.path.normcase(os.path.realpath(top_dir)) != os.path.normcase(
            os.path.realpath(root)
        ):
            # The root is a subdirectory of some enclosing repository: porcelain paths are
            # relative to that outer worktree, not to this project, so they are not deliverables.
            return []
        res = subprocess.run([*base, "status", "--porcelain=v1", "-z"], **kw)
    except Exception:
        return []
    if res.returncode != 0:
        return []
    out: list[str] = []
    toks = [t for t in str(res.stdout or "").split("\x00") if t]
    idx = 0
    while idx < len(toks):
        tok = toks[idx]
        idx += 1
        if len(tok) < 4:
            continue
        xy = tok[:2]
        rel = tok[3:].replace("\\", "/").strip()
        if ("R" in xy or "C" in xy) and idx < len(toks):
            idx += 1
        if not rel or rel.startswith(".swarm/"):
            continue
        out.append(rel)
    return sorted(dict.fromkeys(out))


def _infer_changed_files(
    conn: Any,
    scope_id: str,
    step: Any,
    step_pkt: Any,
    canon_caller: str = "",
    session_id: str = "",
    ctx: Any = None,
) -> list[str]:
    """Wave 29.2: infer omitted ``files`` from git status / shadow_git modified paths."""
    step_row = step if isinstance(step, dict) else {}
    pkt = step_pkt if isinstance(step_pkt, dict) else {}
    proj_root = str(pkt.get("project_root") or _t._scope_project_root(conn, scope_id) or "").strip()
    roots: list[str] = []

    def _add(p: Any) -> None:
        s = str(p or "").strip()
        if s and s not in roots:
            roots.append(s)

    member = None
    if conn is not None and scope_id and (canon_caller or session_id):
        with contextlib.suppress(Exception):
            member = _t._bus.member_row(conn, scope_id, canon_caller or session_id) or None
    if isinstance(member, dict):
        _add(member.get("worktree_path"))
    _add(pkt.get("worktree_path"))
    _add(proj_root)
    if ctx is not None and hasattr(ctx, "session_cwd"):
        with contextlib.suppress(Exception):
            _add(ctx.session_cwd())

    for root in roots:
        paths = _parse_git_status_paths(root)
        if paths:
            return paths[:200]

    # Fallback: shadow_git registry for non-git workspaces.
    sg = _shadow_git_module()
    if sg is not None and proj_root:
        bus_roots: list[str] = []
        with contextlib.suppress(Exception):
            br = _t._bus_root_for_conn(conn)
            if br:
                bus_roots.append(str(br))
        with contextlib.suppress(Exception):
            info = sg.find_shadow_repo(proj_root, bus_roots=bus_roots) or {}
            git_dir = str(info.get("git_dir") or "").strip()
            if git_dir:
                res = sg.changed_paths(git_dir, proj_root) or {}
                if res.get("ok"):
                    paths = sorted(str(p) for p in (res.get("paths") or {}).keys() if str(p).strip())
                    if paths:
                        return paths[:200]
    return []


def _auto_flip_checklist(
    conn: Any,
    scope_id: str,
    step_pkt: Any,
    step_id: int,
    step_role: str,
    proof: str,
) -> dict[str, Any]:
    """Mark every unfinished lease ``CHECKLIST.json`` item done when an oracle exited 0."""
    shift = _brain_shift_module()
    if shift is None:
        return {}
    lease_dir = ""
    with contextlib.suppress(Exception):
        lease_dir = str(
            shift.resolve_lease_dir(
                step_pkt=step_pkt if isinstance(step_pkt, dict) else {},
                scope_id=scope_id,
                step_id=int(step_id or 0),
                role=step_role or "worker",
            )
            or ""
        ).strip()
    if not lease_dir:
        return {}
    path = Path(lease_dir) / "CHECKLIST.json"
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}
    if isinstance(loaded, dict):
        loaded = loaded.get("items") or loaded.get("checklist") or []
    if not isinstance(loaded, list) or not loaded:
        return {}
    items: list[dict[str, Any]] = []
    flipped: list[str] = []
    proof_txt = str(proof or "auto: automated oracle exited 0").strip()[:400]
    for row in loaded:
        if isinstance(row, dict):
            it = dict(row)
            name = str(it.get("item") or it.get("title") or it.get("text") or "").strip()
            it["item"] = name
            if not bool(it.get("done")):
                it["done"] = True
                prev = str(it.get("proof") or "").strip()
                it["proof"] = (f"{prev} · {proof_txt}" if prev else proof_txt)[:600]
                if name:
                    flipped.append(name)
            items.append(it)
        else:
            name = str(row or "").strip()
            if name:
                items.append({"item": name, "done": True, "proof": proof_txt})
                flipped.append(name)
    if not flipped:
        return {}
    try:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except Exception as exc:
        _t.logger.debug("auto checklist flip failed (%s): %s", scope_id, exc)
        return {}
    return {"completed": flipped, "path": str(path), "auto": True}


def _valid_evidence_on_tree(
    conn: Any,
    scope_id: str,
    step_id: int,
    attempt: int,
    tree_sha: str,
    *,
    required_cmd: str = "",
) -> dict[str, Any] | None:
    """Return the newest valid exit-0 evidence row bound to *tree_sha* (or ``None``)."""
    try:
        rows = conn.execute(
            "SELECT id, git_tree_sha, meta_json FROM artifacts "
            "WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence' ORDER BY id DESC",
            (scope_id, int(step_id), max(1, int(attempt or 1))),
        ).fetchall()
    except Exception:
        return None
    need = str(required_cmd or "").strip()
    for r in rows:
        try:
            meta = json.loads(r["meta_json"] or "{}") if isinstance(r["meta_json"], str) else (r["meta_json"] or {})
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            continue
        if meta.get("valid") is False or int(meta.get("returncode", -1)) != 0:
            continue
        ev_sha = str(r["git_tree_sha"] or "").strip()
        if tree_sha and ev_sha and ev_sha != tree_sha:
            continue
        cmd = str(meta.get("command") or "").strip()
        if need and not _t._cmd_satisfies_compat(need, cmd):
            continue
        return {"command": cmd, "tree_sha": ev_sha or tree_sha, "artifact_id": int(r["id"] or 0)}
    return None


def auto_harvest_turn_end(
    conn: Any,
    scope_id: str,
    *,
    session_id: str = "",
    canon_sid: str = "",
    summary: str = "",
    ctx: Any = None,
    cwd: str = "",
) -> dict[str, Any]:
    """Implicit turn-end harvest (Wave 29.2): commit a verified leaf's deliverables on clean turn end.

    Fires only when a leaf maker modified workspace deliverables and has valid current-tree exit-0
    evidence — or the step's evidence_cmd/built-in oracle passes on the current tree. Never marks
    a step done without evidence, and never discards workspace deliverables on failure.
    """
    if conn is None or not scope_id:
        return {"harvested": False, "reason": "no_scope"}
    result: dict[str, Any] = {"harvested": False}
    try:
        scope_row = _t._bus.scope_get(conn, scope_id) or {}
        if str(scope_row.get("state") or "").strip().lower() in ("closing", "closed") or scope_row.get("closed_ts"):
            return {"harvested": False, "reason": "scope_closing"}
        canon = canon_sid or (_t._canonical_session(conn, scope_id, session_id) if session_id else "")
        lookup = canon or session_id
        if not lookup:
            return {"harvested": False, "reason": "no_session"}
        step = _t._active_step_for_session(conn, scope_id, lookup)
        if not step or str(step.get("status") or "").strip().lower() != "active":
            return {"harvested": False, "reason": "no_active_step"}
        step_id = int(step.get("step_id") or 0)
        step_role = str(step.get("role_profile") or "").strip().lower()
        member = None
        with contextlib.suppress(Exception):
            member = _t._bus.member_row(conn, scope_id, canon or lookup) or None
        role_eval = step_role or str((member or {}).get("role_profile") or "").strip().lower() or "coder"
        prof = _t._driver.resolve_role_profile(role_eval)
        if bool(getattr(prof, "can_manage", False)) or bool(getattr(prof, "can_judge", False)):
            return {"harvested": False, "reason": "not_leaf_maker"}
        if str(scope_row.get("owner_session") or "") == (canon or lookup):
            return {"harvested": False, "reason": "owner"}
        step_pkt = _t._driver._json_loads(step.get("work_packet_json"), {})
        if not isinstance(step_pkt, dict):
            step_pkt = {}
        eff = _t._driver.resolve_effective_write_policy(
            prof, allowed_paths=step_pkt.get("allowed_paths"), read_only=step_pkt.get("read_only")
        )
        if not bool(getattr(eff, "can_write", False)):
            return {"harvested": False, "reason": "read_only"}
        proj_root = str(step_pkt.get("project_root") or _t._scope_project_root(conn, scope_id) or "").strip()
        wt_path = str((member or {}).get("worktree_path") or step_pkt.get("worktree_path") or "").strip()
        root = wt_path or proj_root or str(cwd or "").strip()
        files = _infer_changed_files(conn, scope_id, step, step_pkt, canon or lookup, session_id, ctx)
        if not files:
            return {"harvested": False, "reason": "no_deliverables"}
        attempt = max(1, int(step.get("attempt") or 1))
        tree_sha = _t._git_tree_sha(root)
        need_cmd = str(step.get("evidence_cmd") or step_pkt.get("acceptance_cmd") or "").strip()
        ev = _valid_evidence_on_tree(conn, scope_id, step_id, attempt, tree_sha, required_cmd=need_cmd)
        ev_cmd = str((ev or {}).get("command") or need_cmd or "")
        if ev is None:
            run_fn = getattr(_t._bus, "run_step_evidence", None)
            if not callable(run_fn):
                return {"harvested": False, "reason": "no_evidence"}
            auto_res = run_fn(
                conn,
                scope_id,
                step,
                cwd=root,
                producer_session=canon or step.get("child_session") or lookup,
                attempt=attempt,
                tree_sha=tree_sha,
                files_changed=files,
                root=proj_root,
            )
            if not (isinstance(auto_res, dict) and auto_res.get("ok")):
                return {
                    "harvested": False,
                    "reason": "oracle_failed" if isinstance(auto_res, dict) else "oracle_unavailable",
                    "error_code": str((auto_res or {}).get("error_code") or "") if isinstance(auto_res, dict) else "",
                    "returncode": (auto_res or {}).get("returncode") if isinstance(auto_res, dict) else None,
                    "root": root,
                    "command": (auto_res or {}).get("command") if isinstance(auto_res, dict) else "",
                    "stderr": str((auto_res or {}).get("stderr_tail") or "")[:300] if isinstance(auto_res, dict) else "",
                }
            ev_cmd = str(auto_res.get("command") or need_cmd or auto_res.get("oracle_type") or "verification")
            tree_sha = str(auto_res.get("tree_sha") or tree_sha)
        proof = f"auto: {ev_cmd[:200]} exited 0 on current tree" if ev_cmd else "auto: oracle exited 0 on current tree"
        _auto_flip_checklist(conn, scope_id, step_pkt, step_id, role_eval, proof)
        try:
            _land_worktree_commit(conn, scope_id, step, session_id=session_id or canon or lookup, canon_caller=canon or lookup)
        except _WorktreeCommitError as exc:
            return {
                "harvested": False,
                "reason": "worktree_commit_failed",
                "error": str(exc)[:800],
                "files": files,
            }
        harvest_summary = str(summary or "").strip()
        if not harvest_summary or len(harvest_summary) < 8:
            harvest_summary = (
                f"Auto-harvested {len(files)} deliverable file(s) on clean turn end: "
                f"{', '.join(files[:8])} (verified by {ev_cmd or 'oracle'} exit 0)."
            )
        harvest_summary = harvest_summary[:16000]
        producer = canon or str(step.get("child_session") or "") or lookup
        submit_kwargs: dict[str, Any] = {}
        if _t._BUS_CAPS.has(_t._bus.step_submit, "attempt_override"):
            submit_kwargs["attempt_override"] = attempt
        sres = _t._bus.step_submit(
            conn,
            scope_id,
            step_id,
            producer,
            "done",
            harvest_summary,
            files,
            [ev_cmd] if ev_cmd else [],
            tree_sha,
            **submit_kwargs,
        )
        if not isinstance(sres, dict) or sres.get("ok") is False:
            return {
                "harvested": False,
                "reason": "step_submit_failed",
                "error": str((sres or {}).get("error") or "")[:400] if isinstance(sres, dict) else "",
                "files": files,
            }
        # Same post-submit side effects as hive_submit(done).
        with contextlib.suppress(Exception):
            rel_member_fn = getattr(_t._bus, "claim_release_for_member", None)
            if callable(rel_member_fn):
                rel_member_fn(conn, scope_id, _t._caller_name(conn, scope_id, session_id or lookup), session_id=producer)
                rel_member_fn(conn, scope_id, f"step:{step_id}", session_id=f"step:{step_id}")
            elif hasattr(_t._bus, "claim_release_all"):
                for sid_rel in {x for x in (canon, session_id, step.get("child_session"), f"step:{step_id}") if x}:
                    _t._bus.claim_release_all(conn, scope_id, sid_rel)
        with contextlib.suppress(Exception):
            _fold_brain_lease(
                conn,
                scope_id,
                step,
                role_profile=role_eval,
                reason="done",
                outcome="done",
                summary=harvest_summary,
            )
        with contextlib.suppress(Exception):
            _wake_coordinator_on_leaf_submit(
                conn,
                scope_id,
                scope_row,
                canon or lookup,
                str((member or {}).get("role_profile") or role_eval),
                _t._caller_name(conn, scope_id, session_id or lookup),
                step_id,
                f"done: {harvest_summary}",
                ctx,
            )
        with contextlib.suppress(Exception):
            _t._driver.signal_board_event()
        result = {
            "harvested": True,
            "step_id": step_id,
            "status": "done",
            "summary": harvest_summary,
            "files": files,
            "evidence_cmd": ev_cmd,
            "tree_sha": tree_sha,
            "auto_harvest": True,
        }
    except Exception as exc:  # fail-safe: hooks must never raise
        _t.logger.debug("auto_harvest_turn_end skipped (%s): %s", scope_id, exc)
        result = {"harvested": False, "reason": "error", "error": str(exc)[:300]}
    return result


def _checklist_early_victory_gate(
    conn: Any,
    scope_id: str,
    step: Any,
    step_pkt: Any,
    step_id: int,
    step_role: str,
    summary: str,
    args: Any,
    *,
    green_evidence: bool = False,
) -> str | None:
    """Wave 28.5: reject Worker ``hive_submit(done)`` while CHECKLIST.json has unfinished items.

    Wave 30.1C: a green evidence command / PrecomputedVerifyBundle already proves the step —
    never bounce the submit for a missing/partial checklist in that case.
    """
    if green_evidence:
        return None
    shift = _brain_shift_module()
    if shift is None:
        return None
    try:
        pkt = step_pkt if isinstance(step_pkt, dict) else {}
        lease_dir = shift.resolve_lease_dir(
            step_pkt=pkt,
            scope_id=scope_id,
            step_id=step_id,
            role=step_role or str(pkt.get("role_profile") or pkt.get("role") or "worker"),
        )
        gate = shift.check_checklist_gate(
            lease_dir=lease_dir,
            step_pkt=pkt,
            scope_id=scope_id,
            step_id=step_id,
            role=step_role,
            summary=summary,
            args=args,
            auto_seed_tokens=[
                str((step or {}).get("name") or ""),
                str((step or {}).get("lane_key") or ""),
                str(pkt.get("objective") or ""),
                str(pkt.get("brief") or ""),
            ],
        )
    except Exception as exc:
        _t.logger.debug("checklist early-victory gate skipped: %s", exc)
        return None
    if not isinstance(gate, dict) or gate.get("ok", True):
        return None
    msg = str(gate.get("message") or "CHECKLIST.json still has unfinished items")
    return _t._fail(
        msg,
        error_code="checklist_incomplete",
        scope_id=scope_id,
        step_id=step_id,
        unfinished=gate.get("unfinished") or [],
        checklist=gate.get("checklist") or [],
        fix_example=gate.get("fix_example") or "",
        reminder=msg,
        next=(
            "Complete and mark the unfinished checklist item(s) done with proof in CHECKLIST.json, "
            "or resubmit with partial=True / blocker='...' explaining what remains."
        ),
    )


def _safe_dict_arg(raw: Any, *, field: str = "object", warnings: list[str] | None = None) -> dict[str, Any]:
    """Never-bounce dict coercion: a malformed container degrades to a recoverable dict."""
    if raw is None or raw == "":
        return {}
    try:
        return dict(_t._parse_json_dict_arg(raw, field=field))
    except Exception:
        pass
    if isinstance(raw, str):
        s = raw.strip()
        if s:
            if warnings is not None:
                warnings.append(f"{field} was not a JSON object and was coerced to {{'text': ...}}.")
            return {"text": s}
        return {}
    if isinstance(raw, (list, tuple)):
        merged: dict[str, Any] = {}
        for item in raw:
            if isinstance(item, dict):
                merged.update(item)
            elif item is not None and str(item).strip():
                merged.setdefault("text", str(item))
        if warnings is not None:
            warnings.append(f"{field} was a list instead of a JSON object and was merged into a dict.")
        return merged
    if warnings is not None:
        warnings.append(f"{field} was not a JSON object and was coerced to {{'value': ...}}.")
    return {"value": raw}


def _safe_list_arg(raw: Any, *, field: str = "list", warnings: list[str] | None = None) -> list[Any]:
    if raw is None or raw == "":
        return []
    try:
        parsed = list(_t._parse_json_list_arg(raw, field=field))
        if warnings is not None:
            if isinstance(raw, str) and not raw.strip().startswith("["):
                warnings.append(f"{field} was not a JSON array and was coerced to a 1-item list.")
            elif isinstance(raw, dict):
                warnings.append(f"{field} was a dict instead of a JSON array and was coerced to a 1-item list.")
        return parsed
    except Exception:
        if isinstance(raw, str):
            if raw.strip():
                if warnings is not None:
                    warnings.append(f"{field} was not a JSON array and was coerced to a 1-item list.")
                return [raw]
            return []
        if isinstance(raw, (list, tuple)):
            if warnings is not None:
                warnings.append(f"{field} was coerced to a list.")
            return list(raw)
        if warnings is not None:
            warnings.append(f"{field} was not a JSON array and was coerced to a 1-item list.")
        return [raw]


def _bus_error_passthrough(
    res: dict[str, Any],
    *,
    scope_id: str,
    step_id: int,
    default_error: str,
    default_next: str,
) -> str:
    """Wrap raw bus error dicts so ok=False, error, and a 1-line next hint are always present."""
    out = dict(res)
    out["ok"] = False
    if not str(out.get("error") or "").strip():
        out["error"] = default_error
    out["scope_id"] = scope_id
    out["step_id"] = step_id
    if not str(out.get("next") or "").strip():
        out["next"] = default_next
    return json.dumps(out)


def _precomputed_bundle(args: dict[str, Any], packet: dict[str, Any] | None) -> dict[str, Any]:
    """Resolve Pod B's ``precomputed_verify_bundle`` from args or the step packet."""
    for src in (args.get("precomputed_verify_bundle"), (packet or {}).get("precomputed_verify_bundle")):
        if isinstance(src, dict):
            return dict(src)
        if isinstance(src, str) and src.strip().startswith("{"):
            with contextlib.suppress(Exception):
                parsed = json.loads(src)
                if isinstance(parsed, dict):
                    return parsed
    return {}


def _bundle_is_green(bundle: dict[str, Any], need_cmd: str = "") -> bool:
    """True when the precomputed bundle holds an rc==0 run matching the step's evidence_cmd."""
    if not isinstance(bundle, dict) or not bundle:
        return False
    cmd = str(bundle.get("builder_test_cmd") or "").strip()
    try:
        rc = int(bundle.get("builder_test_rc", -1))
    except (TypeError, ValueError):
        rc = -1
    if rc == 0 and (
        (not need_cmd)
        or (bool(cmd) and _t._cmd_satisfies_compat(need_cmd, cmd))
    ):
        return True
    try:
        orc = bundle.get("obligation_rc")
        if orc is not None and int(orc) == 0 and not need_cmd:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _recover_structured_from_bundle(
    bundle: dict[str, Any],
    structured_bundle: dict[str, Any],
    *,
    verdict_val: str = "",
) -> dict[str, Any]:
    """Populate missing verifier/contract containers from a green precomputed bundle."""
    if not isinstance(bundle, dict) or not bundle:
        return structured_bundle
    if "checks" not in structured_bundle and (bundle.get("builder_test_cmd") or bundle.get("obligation_script_path")):
        checks: list[dict[str, Any]] = []
        if bundle.get("builder_test_cmd"):
            checks.append(
                {
                    "cmd": str(bundle.get("builder_test_cmd"))[:400],
                    "exit_code": int(bundle.get("builder_test_rc", -1) if str(bundle.get("builder_test_rc", -1)).lstrip("-").isdigit() else -1),
                    "output_summary": str(bundle.get("builder_test_output") or "")[:1200],
                }
            )
        if bundle.get("obligation_script_path"):
            checks.append(
                {
                    "cmd": str(bundle.get("obligation_script_path"))[:400],
                    "exit_code": int(bundle.get("obligation_rc") or 0),
                    "output_summary": str(bundle.get("obligation_output") or "")[:1200],
                }
            )
        if checks:
            structured_bundle["checks"] = checks
    if "verdict_data" not in structured_bundle:
        structured_bundle["verdict_data"] = {
            "verdict": verdict_val or "",
            "precomputed": True,
            "diff_stat": str(bundle.get("diff_stat") or "")[:1000],
            "builder_test_rc": bundle.get("builder_test_rc", -1),
        }
    if "structured_output" not in structured_bundle:
        structured_bundle["structured_output"] = {
            "verdict": verdict_val or "",
            "precomputed_verify_bundle": True,
            "builder_test_rc": bundle.get("builder_test_rc", -1),
        }
    return structured_bundle


def _resolve_submit_target(conn: Any, scope_id: str, ref: Any, *, own_step_id: int = 0) -> int:
    """Resolve a step ref (id, ``#id``, ``@lane``) with unambiguous-lane alias fallback."""
    try:
        resolved = _t._resolve_step_id_ref(conn, scope_id, ref)
    except Exception:
        resolved = 0
    if resolved > 0:
        return int(resolved)
    clean = str(ref or "").strip().lstrip("@#").strip().lower()
    if not clean or conn is None or not scope_id:
        return 0
    try:
        rows = conn.execute(
            "SELECT * FROM steps WHERE scope_id = ? ORDER BY step_id DESC", (scope_id,)
        ).fetchall()
    except Exception:
        return 0
    steps = [dict(r) for r in rows]

    def _lane(row: dict[str, Any]) -> str:
        pkt = _t._driver._json_loads(row.get("work_packet_json"), {})
        return str(row.get("lane_key") or row.get("name") or (pkt or {}).get("lane_key") or "").strip().lower().lstrip("@")

    exact = [
        s
        for s in steps
        if _lane(s) == clean or str(s.get("role_profile") or "").strip().lower() == clean
    ]
    if len(exact) > 1:
        live = [s for s in exact if str(s.get("status") or "").lower() in ("active", "waiting", "pending")]
        exact = live or exact
    if len(exact) == 1:
        return int(exact[0].get("step_id") or 0)
    # Unambiguous single-lane fallback (e.g. judge submits target='@lane' when one maker exists).
    makers: list[dict[str, Any]] = []
    lanes: set[str] = set()
    for s in steps:
        sid = int(s.get("step_id") or 0)
        if sid == int(own_step_id or 0):
            continue
        role = str(s.get("role_profile") or "").strip().lower()
        with contextlib.suppress(Exception):
            prof = _t._driver.resolve_role_profile(role)
            if getattr(prof, "can_manage", False) or getattr(prof, "can_judge", False):
                continue
        if role in ("coordinator", "lead", "primary"):
            continue
        lane = _lane(s)
        if lane and lane != str(s.get("role_profile") or "").strip().lower():
            lanes.add(lane)
        if lane:
            makers.append(s)
    if len(lanes) == 1 and makers:
        # Prefer the newest completed/active maker lane member.
        for s in makers:
            if str(s.get("status") or "").lower() in ("done", "active", "waiting"):
                return int(s.get("step_id") or 0)
        return int(makers[0].get("step_id") or 0)
    return 0


def _fold_brain_lease(
    conn: Any,
    scope_id: str,
    step: Any,
    *,
    role_profile: str,
    reason: str,
    outcome: str,
    summary: str,
) -> dict[str, Any]:
    """Wave 28.4: fold the Worker/Judge Tier-3 lease on terminal submit (fail-safe)."""
    lc = _hooks_lifecycle()
    fn = getattr(lc, "_brain_fold_member_lease", None) if lc is not None else None
    if not callable(fn):
        return {}
    try:
        res = fn(
            conn,
            scope_id,
            step,
            role_profile=role_profile,
            reason=reason,
            outcome=outcome,
            summary=summary,
        )
        return dict(res) if isinstance(res, dict) else {}
    except Exception as exc:
        _t.logger.debug("brain fold on submit skipped (%s): %s", scope_id, exc)
        return {}


# ── Wave 28.18 — compound 1-turn hive_submit helpers ────────────────────────
def _inline_artifact_items(raw: Any) -> list[Any]:
    """Normalize inline ``artifacts=[...]`` into ``_ingest_attachments`` items."""
    items = _t._as_list_arg(raw, field="artifacts") if hasattr(_t, "_as_list_arg") else (raw if isinstance(raw, list) else ([raw] if raw else []))
    out: list[Any] = []
    for item in items:
        if item is None:
            continue
        if isinstance(item, str):
            s = item.strip()
            if not s:
                continue
            if os.path.exists(s) or s.startswith(("swarm-blob://", "http://", "https://")):
                out.append({"path": s})
            else:
                out.append({"kind": "report", "name": "artifact.md", "text": s})
        elif isinstance(item, dict):
            d = dict(item)
            entry: dict[str, Any] = {}
            kind = str(d.get("kind") or d.get("type") or "").strip().lower()
            if kind:
                entry["kind"] = kind
            name = str(d.get("name") or d.get("title") or "").strip()
            if name:
                entry["name"] = name
            path = str(d.get("path") or d.get("file") or "").strip()
            if path:
                entry["path"] = path
            raw_text = d.get("text")
            if raw_text is None:
                raw_text = d.get("content")
            if raw_text is None:
                raw_text = d.get("body")
            if raw_text is not None and not path:
                entry["text"] = str(raw_text)
                entry.setdefault("kind", "report")
                entry.setdefault("name", name or "artifact.md")
            caption = str(d.get("caption") or d.get("description") or "").strip()
            if caption:
                entry["caption"] = caption
            if entry.get("path") or "text" in entry:
                out.append(entry)
        elif isinstance(item, int) and not isinstance(item, bool):
            out.append(item)
    # Iter 8: coalesce tiny duplicate inline artifact.md spam rows (e.g. 22x 26-54B fragments in 1s).
    tiny_default_idxs = [
        i
        for i, entry in enumerate(out)
        if isinstance(entry, dict)
        and str(entry.get("name") or "") == "artifact.md"
        and "text" in entry
        and not entry.get("path")
        and len(str(entry.get("text") or "")) <= 256
    ]
    if len(tiny_default_idxs) > 1:
        merged_text = "\n\n".join(str(out[i]["text"]).strip() for i in tiny_default_idxs if str(out[i]["text"]).strip())
        first_idx = tiny_default_idxs[0]
        out[first_idx] = {**out[first_idx], "text": merged_text}
        drop_set = set(tiny_default_idxs[1:])
        out = [entry for i, entry in enumerate(out) if i not in drop_set]
    return out


def _inline_checklist_completions(raw: Any) -> list[dict[str, str]]:
    items = _t._as_list_arg(raw, field="checklist_completed") if hasattr(_t, "_as_list_arg") else (raw if isinstance(raw, list) else ([raw] if raw else []))
    out: list[dict[str, str]] = []
    for item in items:
        if isinstance(item, dict):
            name = str(item.get("item") or item.get("name") or item.get("title") or "").strip()
            proof = str(item.get("proof") or item.get("evidence") or item.get("summary") or "").strip()
            if name:
                out.append({"item": name, "proof": proof})
        elif item is not None:
            s = str(item).strip()
            if s:
                out.append({"item": s, "proof": ""})
    return out


def _apply_checklist_completions(
    conn: Any,
    scope_id: str,
    step_pkt: Any,
    step_id: int,
    step_role: str,
    raw: Any,
    summary: str,
) -> dict[str, Any]:
    """Tick lease ``CHECKLIST.json`` items done *before* the early-victory gate runs."""
    completions = _inline_checklist_completions(raw)
    if not completions:
        return {}
    shift = _brain_shift_module()
    lease_dir = ""
    if shift is not None:
        with contextlib.suppress(Exception):
            lease_dir = str(
                shift.resolve_lease_dir(
                    step_pkt=step_pkt if isinstance(step_pkt, dict) else {},
                    scope_id=scope_id,
                    step_id=int(step_id or 0),
                    role=step_role or "worker",
                )
                or ""
            ).strip()
    if not lease_dir:
        return {"completed": [], "skipped": "no lease directory", "requested": [c["item"] for c in completions]}
    path = Path(lease_dir) / "CHECKLIST.json"
    items: list[dict[str, Any]] = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                loaded = loaded.get("items") or loaded.get("checklist") or []
            if isinstance(loaded, list):
                for row in loaded:
                    if isinstance(row, dict):
                        items.append(
                            {
                                "item": str(row.get("item") or row.get("title") or row.get("text") or "").strip(),
                                "done": bool(row.get("done")),
                                "proof": str(row.get("proof") or row.get("evidence") or ""),
                            }
                        )
                    elif str(row or "").strip():
                        items.append({"item": str(row).strip(), "done": False, "proof": ""})
        except Exception:
            items = []

    def _matches(have: str, want: str) -> bool:
        a, b = str(have or "").strip().lower(), str(want or "").strip().lower()
        return bool(a and b and (a == b or b in a or a in b))

    done_names: list[str] = []
    for comp in completions:
        want = comp["item"]
        proof = comp["proof"] or str(summary or "")[:400]
        hit = False
        for it in items:
            if _matches(it.get("item", ""), want):
                it["done"] = True
                if proof:
                    it["proof"] = proof
                done_names.append(str(it.get("item") or want))
                hit = True
                break
        if not hit:
            items.append({"item": want, "done": True, "proof": proof})
            done_names.append(want)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except Exception as exc:
        _t.logger.debug("inline checklist write failed (%s): %s", scope_id, exc)
        return {"completed": [], "error": str(exc), "path": str(path)}
    return {"completed": done_names, "path": str(path)}


_INLINE_FACT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,63}$")


def _record_inline_facts(
    conn: Any,
    scope_id: str,
    raw: Any,
    *,
    producer: str,
    caller_name: str = "",
    ctx: Any = None,
    dropped_out: list[dict[str, Any]] | None = None,
    downgraded_out: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Record inline ``facts=[...]`` through the same bus API as ``hive_memory(action='put')``."""
    if raw is None:
        return []
    entries = _t._as_list_arg(raw, field="facts") if hasattr(_t, "_as_list_arg") else (raw if isinstance(raw, list) else [raw])
    valid_fn = getattr(_t, "_memory_valid_kinds", None)
    valid_kinds: set[str] = set()
    if callable(valid_fn):
        with contextlib.suppress(Exception):
            valid_kinds = {str(k).strip().lower() for k in (valid_fn() or ()) if str(k or "").strip()}
    if not valid_kinds:
        valid_kinds = {"env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention"}
    out: list[dict[str, Any]] = []
    for entry in entries:
        key, val, kind, namespace, evidence_ref, confidence = "", None, "convention", "workspace", "", None
        parsed_entry: Any = entry
        if isinstance(parsed_entry, str):
            s = parsed_entry.strip()
            if not s:
                continue
            if s.startswith("{"):
                try:
                    maybe_obj = json.loads(s)
                    if isinstance(maybe_obj, dict):
                        parsed_entry = maybe_obj
                    else:
                        if dropped_out is not None:
                            dropped_out.append({"entry": s[:120], "reason": "invalid_json_fact_object"})
                        continue
                except (ValueError, TypeError):
                    if dropped_out is not None:
                        dropped_out.append({"entry": s[:120], "reason": "malformed_json_fact"})
                    continue
            else:
                if "=" not in s:
                    if dropped_out is not None:
                        dropped_out.append({"entry": s[:120], "reason": "missing_key_value"})
                    continue
                k, v = s.split("=", 1)
                k_clean = k.strip()
                if not _INLINE_FACT_KEY_RE.match(k_clean):
                    if dropped_out is not None:
                        dropped_out.append({"entry": s[:120], "key": k_clean[:64], "reason": "invalid_fact_key"})
                    continue
                key, val = k_clean, v.strip()
        if isinstance(parsed_entry, dict):
            d = dict(parsed_entry)
            if "key" in d:
                key = str(d.get("key") or "").strip()
                val = d.get("value")
                kind = str(d.get("kind") or "convention").strip().lower() or "convention"
                namespace = str(d.get("namespace") or "workspace").strip().lower() or "workspace"
                evidence_ref = str(d.get("evidence_ref") or "").strip()
                confidence = d.get("confidence")
            elif len(d) == 1:
                k, v = next(iter(d.items()))
                key, val = str(k).strip(), v
        if not key or val is None:
            if dropped_out is not None:
                dropped_out.append({"entry": str(entry)[:120], "reason": "empty_key_or_value"})
            continue
        if not _INLINE_FACT_KEY_RE.match(key):
            if dropped_out is not None:
                dropped_out.append({"entry": str(entry)[:120], "key": key[:64], "reason": "invalid_fact_key"})
            continue
        if isinstance(val, str) and val.strip().startswith(("{", "[")):
            with contextlib.suppress(Exception):
                val = json.loads(val)
        if kind == "fact":
            kind = "contract"
        if kind not in valid_kinds:
            if downgraded_out is not None:
                downgraded_out.append({"key": key[:64], "from": kind[:48], "to": "convention"})
            kind = "convention"
        try:
            conf = float(confidence) if confidence is not None else 0.8
        except (TypeError, ValueError):
            conf = 0.8
        conf = max(0.0, min(1.0, conf))
        fn = getattr(_t._bus, "fact_put", None)
        if not callable(fn):
            break
        try:
            put_kw: dict[str, Any] = {
                "kind": kind,
                "namespace": namespace,
                "confidence": conf,
                "author_session": producer,
                "author_name": str(caller_name or producer or "worker"),
                "evidence_ref": evidence_ref,
            }
            bus_caps = getattr(_t, "_BUS_CAPS", None)
            supports_trust = bool(bus_caps.has(fn, "trust_origin")) if bus_caps is not None else False
            if not supports_trust and bus_caps is None:
                import inspect as _inspect

                with contextlib.suppress(TypeError, ValueError):
                    _params = _inspect.signature(fn).parameters
                    supports_trust = "trust_origin" in _params or any(
                        p.kind == _inspect.Parameter.VAR_KEYWORD for p in _params.values()
                    )
            if supports_trust:
                # P0 EL-19: worker inline facts must never masquerade as direct human instructions.
                put_kw["trust_origin"] = "verified_local_tool"
            res = fn(conn, scope_id, key, val, **put_kw)
        except Exception as exc:
            _t.logger.warning("inline fact_put failed (scope=%s key=%s): %s", scope_id, key, exc)
            if dropped_out is not None:
                dropped_out.append({"key": key[:64], "reason": str(exc)[:160]})
            continue
        if isinstance(res, dict) and res.get("ok") is False:
            err_txt = str(res.get("error") or "fact_put_rejected")[:160]
            _t.logger.warning("inline fact_put rejected (scope=%s key=%s): %s", scope_id, key, err_txt)
            if dropped_out is not None:
                dropped_out.append({"key": key[:64], "reason": err_txt})
            continue
        if isinstance(res, dict) and res.get("id") is not None:
            out.append(
                {
                    "fact_id": int(res.get("id") or 0),
                    "key": str(res.get("key") or key),
                    "kind": str(res.get("kind") or kind),
                }
            )
            wake_fn = getattr(_t._driver, "wake_fact_subscribers", None)
            if callable(wake_fn):
                with contextlib.suppress(Exception):
                    wake_fn(ctx, conn, scope_id, res.get("key") or key, res.get("value"))
    return out


def _apply_inline_handoff(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    raw: Any,
    *,
    summary: str,
    canon_caller: str,
    session_id: str,
    caller_name: str,
    ctx: Any = None,
) -> dict[str, Any]:
    """Post + persist an inline ``handoff={to, summary}`` in the same submit turn."""
    if raw is None:
        return {}
    if isinstance(raw, str):
        data: dict[str, Any] = {"to": "", "summary": raw.strip()}
    elif isinstance(raw, dict):
        data = dict(raw)
    else:
        return {}
    to = str(data.get("to") or data.get("target") or "").strip()
    h_summary = str(
        data.get("summary")
        if data.get("summary") is not None
        else (data.get("message") if data.get("message") is not None else (data.get("notes") or summary or ""))
    ).strip()
    if not h_summary:
        h_summary = str(summary or "").strip()
    if not h_summary:
        return {}
    to_clean = to.lstrip("@#").strip()
    target_sess = ""
    if to_clean.lower() in ("", "coordinator", "parent"):
        coord = _t._latest_scope_coordinator(conn, scope_id)
        if coord is not None:
            target_sess = str(coord["child_session"] or "")
        to_clean = to_clean or "coordinator"
    elif to_clean.lower() in ("all", "broadcast"):
        to_clean = "all"
    else:
        with contextlib.suppress(Exception):
            row = conn.execute(
                "SELECT child_session FROM roster WHERE scope_id = ? "
                "AND (LOWER(TRIM(COALESCE(role_name, ''))) = ? OR child_session = ?) "
                "AND state != 'retired' LIMIT 1",
                (scope_id, to_clean.lower(), to_clean),
            ).fetchone()
            if row is not None:
                target_sess = str(row["child_session"] or "")
    sender_label = str(caller_name or canon_caller or session_id or "teammate")
    body = f"Handoff from @{sender_label} to @{to_clean}: {h_summary}"[:4000]
    msg_id, bseq = 0, 0
    with contextlib.suppress(Exception):
        msg_ref = _t._bus.post_msg(
            conn,
            scope_id,
            sender_session=canon_caller or session_id or "worker",
            sender_name=sender_label,
            kind="info",
            body=body,
            to_session=target_sess or None,
            audience="all" if to_clean == "all" else ("coordinator" if target_sess else "all"),
        )
        msg_id, bseq = _t._driver._unpack_msg_ref(msg_ref)
    handover_written = False
    shift = _brain_shift_module()
    if shift is not None:
        with contextlib.suppress(Exception):
            proj = _t._scope_project_root(conn, scope_id)
            if proj:
                res_w = shift.write_handover_entry(
                    project_root=proj,
                    event="handoff",
                    scope_id=scope_id,
                    summary=h_summary[:1200],
                    state=f"from @{sender_label} to @{to_clean}",
                    next_priority=str(data.get("next") or "Continue from the handoff")[:400],
                )
                handover_written = bool(res_w) if not isinstance(res_w, dict) else bool(res_w.get("ok", True))
    return {
        "to": to_clean,
        "summary": h_summary[:800],
        "message_id": int(msg_id or 0),
        "board_seq": int(bseq or 0),
        "handover_written": bool(handover_written),
    }


def _note_evidence_rejection(conn: Any, scope_id: str, step: Any, session_id: str, attempt: Any = 0) -> None:
    """FRIC-04 + OBS-09: a submission that failed the evidence gate arms the turn flag and counts.

    ``hive_submit`` has just told the worker "run verification first". Arming the one-shot flag
    keyed on the step attempt is what stops ``_hooks/post_tool._on_pre_verify`` from appending its
    own "you modified files and cannot finish yet" continue for the same turn — while a genuine
    retry turn (nothing armed) is still nudged. The rejection is also wasted work, so it is
    counted where it happens.
    """
    step_row = step if isinstance(step, dict) else {}
    try:
        canon = str(step_row.get("child_session") or session_id or "").strip()
        epoch = max(1, int(step_row.get("attempt") or attempt or 1))
    except (TypeError, ValueError):
        canon, epoch = str(session_id or "").strip(), 1
    telemetry = _hooks_telemetry()
    if canon and telemetry is not None:
        arm = getattr(telemetry, "note_submit_evidence_rejection", None)
        if callable(arm):
            with contextlib.suppress(Exception):
                arm(canon, epoch)
    sid = str(scope_id or "").strip()
    if conn is None or not sid:
        return
    record_metric = getattr(telemetry, "record_scope_metric", None) if telemetry is not None else None
    if callable(record_metric):
        with contextlib.suppress(Exception):
            record_metric(conn, sid, "submit_rejections", inc=1)
    refresh_ratio = getattr(telemetry, "record_wasted_turn_ratio", None) if telemetry is not None else None
    if callable(refresh_ratio):
        with contextlib.suppress(Exception):
            refresh_ratio(conn, sid)

def _validate_citation_oracle_claims(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    args: dict[str, Any],
) -> str | None:
    """Enforce citation oracle claims when scopes.oracle_manifest_json sets oracle_type='citations'."""
    manifest = _t._driver._json_loads(scope_row.get("oracle_manifest_json"), {})
    if not isinstance(manifest, dict):
        return None
    if str(manifest.get("oracle_type") or "").strip().lower() != "citations":
        return None
    claims = args.get("claims")
    if not isinstance(claims, list) or not claims:
        return "Citation oracle requires non-empty claims=[{text, source}] on hive_submit(outcome='done')."
    art_rows = conn.execute(
        "SELECT id, name FROM artifacts WHERE scope_id = ?",
        (scope_id,),
    ).fetchall()
    valid_art_ids = {str(r["id"]) for r in art_rows}
    valid_art_names = {str(r["name"] or "").strip().lower() for r in art_rows if str(r["name"] or "").strip()}
    proj_root = _t._scope_project_root(conn, scope_id)
    for idx, cl in enumerate(claims):
        if not isinstance(cl, dict):
            return f"Citation oracle claim #{idx + 1} must be an object with text and source."
        text_v = str(cl.get("text") or "").strip()
        src_v = str(cl.get("source") or cl.get("artifact_id") or cl.get("uri") or cl.get("url") or "").strip()
        if not text_v or not src_v:
            return f"Citation oracle claim #{idx + 1} requires non-empty text and source."
        src_low = src_v.lower()
        if src_low.startswith(("http://", "https://")):
            continue
        if src_low.startswith("file://"):
            fpath = Path(src_v[7:].lstrip("/")) if os.name == "nt" and len(src_v) > 9 and src_v[8] == ":" else Path(src_v[7:])
            if fpath.exists():
                continue
            return f"Citation oracle claim #{idx + 1} references missing file URI {src_v!r}."
        if src_low.startswith("artifact:"):
            aid = src_v.split(":", 1)[1].strip()
            if aid in valid_art_ids or aid.lower() in valid_art_names:
                continue
            return f"Citation oracle claim #{idx + 1} references nonexistent artifact handle {src_v!r}."
        if src_v in valid_art_ids or src_low in valid_art_names:
            continue
        cand = Path(src_v)
        if not cand.is_absolute() and proj_root:
            cand = Path(proj_root) / cand
        if cand.exists():
            continue
        return f"Citation oracle claim #{idx + 1} references unverified/nonexistent source {src_v!r}."
    return None

_ECHO_LIST_CAP = 8
_ECHO_STR_CAP = 240
_ECHO_VERDICT_STR_CAP = 500
_ECHO_STRUCT_OUT_CAP = 1024


def _compact_echo_item(item: Any, str_cap: int = _ECHO_STR_CAP) -> Any:
    """Compact one attachment / inline-artifact / check entry for tool return echoes."""
    if isinstance(item, dict):
        out: dict[str, Any] = {}
        for k, v in item.items():
            if k in ("body", "content", "raw", "stdout", "stderr") and isinstance(v, str) and len(v) > str_cap:
                out[k] = v[:str_cap] + "…"
                out["truncated"] = True
            elif isinstance(v, str) and len(v) > str_cap:
                out[k] = v[: max(1, str_cap - 1)] + "…"
            else:
                out[k] = v
        return out
    if isinstance(item, str) and len(item) > str_cap:
        return item[: max(1, str_cap - 1)] + "…"
    return item


def _cap_verifier_echo(
    structured_bundle: dict[str, Any] | None,
    inline_artifacts: list[Any] | None,
    stored_atts: list[Any] | None,
) -> dict[str, Any]:
    """Bound verifier ``hive_submit`` echo payloads without mutating persisted records (EL-22)."""
    echo: dict[str, Any] = {}
    sb = structured_bundle if isinstance(structured_bundle, dict) else {}
    if isinstance(sb.get("verdict_data"), dict):
        vd_echo: dict[str, Any] = {}
        vd_trunc = False
        for k, v in sb["verdict_data"].items():
            if isinstance(v, list):
                if len(v) > _ECHO_LIST_CAP:
                    vd_trunc = True
                vd_echo[k] = [_compact_echo_item(x, _ECHO_STR_CAP) for x in v[:_ECHO_LIST_CAP]]
            elif isinstance(v, str) and len(v) > _ECHO_VERDICT_STR_CAP:
                vd_echo[k] = v[: _ECHO_VERDICT_STR_CAP - 1] + "…"
                vd_trunc = True
            else:
                vd_echo[k] = v
        echo["verdict_data"] = vd_echo
        if vd_trunc:
            echo["verdict_data_truncated"] = True
    if isinstance(sb.get("checks"), list):
        checks = sb["checks"]
        echo["checks"] = [_compact_echo_item(c, _ECHO_STR_CAP) for c in checks[:_ECHO_LIST_CAP]]
        if len(checks) > _ECHO_LIST_CAP:
            echo["checks_count"] = len(checks)
            echo["checks_truncated"] = True
    elif "checks" in sb:
        echo["checks"] = sb["checks"]
    if isinstance(sb.get("artifacts_produced"), list):
        ap = sb["artifacts_produced"]
        echo["artifacts_produced"] = [_compact_echo_item(x, _ECHO_STR_CAP) for x in ap[:_ECHO_LIST_CAP]]
        if len(ap) > _ECHO_LIST_CAP:
            echo["artifacts_produced_count"] = len(ap)
            echo["artifacts_produced_truncated"] = True
    elif "artifacts_produced" in sb:
        echo["artifacts_produced"] = sb["artifacts_produced"]
    if "structured_output" in sb:
        so = sb["structured_output"]
        try:
            so_json = json.dumps(so, ensure_ascii=False, default=str)
        except Exception:
            so_json = str(so)
        if len(so_json) > _ECHO_STRUCT_OUT_CAP:
            echo["structured_output"] = {"preview": so_json[:_ECHO_STRUCT_OUT_CAP - 1] + "…"}
            echo["structured_output_chars"] = len(so_json)
            echo["structured_output_truncated"] = True
        else:
            echo["structured_output"] = so
    for k, v in sb.items():
        if k not in ("verdict_data", "checks", "artifacts_produced", "structured_output"):
            echo[k] = _compact_echo_item(v, _ECHO_STR_CAP)
    if inline_artifacts:
        echo["inline_artifacts"] = [_compact_echo_item(a, _ECHO_STR_CAP) for a in inline_artifacts[:_ECHO_LIST_CAP]]
        if len(inline_artifacts) > _ECHO_LIST_CAP:
            echo["inline_artifacts_count"] = len(inline_artifacts)
            echo["inline_artifacts_truncated"] = True
    if stored_atts:
        echo["attachments"] = [_compact_echo_item(a, _ECHO_STR_CAP) for a in stored_atts[:_ECHO_LIST_CAP]]
        if len(stored_atts) > _ECHO_LIST_CAP:
            echo["attachments_count"] = len(stored_atts)
            echo["attachments_truncated"] = True
    return echo


def _wake_coordinator_on_leaf_submit(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    canon_caller: str,
    caller_role: str,
    caller_label: str,
    step_id: int,
    summary: str,
    ctx: Any,
) -> dict[str, Any] | None:
    """Coalesce-wake an active @coordinator/@lead (never the root user session) when a leaf submits."""
    if _t._driver.is_coordinator_role(caller_role):
        return None
    if not scope_row or scope_row.get("state") == "closed" or scope_row.get("closed_ts"):
        return None
    coord = _t._latest_scope_coordinator(conn, scope_id)
    if coord is not None:
        dest_sess = str(coord["child_session"] or "")
        dest_name = str(coord["role_name"] or "coordinator")
        audience = "coordinator"
    elif scope_row.get("parent_scope_id"):
        root_id = str(scope_row.get("root_swarm_id") or scope_id)
        root_sc = _t._bus.scope_get(conn, root_id) or {}
        root_own = str(root_sc.get("owner_session") or "")
        dest_sess = str(scope_row.get("owner_session") or "")
        if not dest_sess or dest_sess == root_own:
            return None
        dest_name = "coordinator"
        audience = "coordinator"
    else:
        return None
    if not dest_sess or (canon_caller and dest_sess == canon_caller):
        return None
    root_id = str(scope_row.get("root_swarm_id") or scope_id)
    notice = f"@{dest_name} @{caller_label} submitted work: {_t._driver._clip(summary, 1000)}"
    alloc_ticket = getattr(_t._driver, "allocate_wake_ticket", None)
    wake_ticket = 0
    if callable(alloc_ticket):
        with contextlib.suppress(Exception):
            wake_ticket = int(alloc_ticket())
    try:
        return _t._driver.notify_owner_or_wake(
            conn,
            root_id,
            scope_id,
            dest_sess,
            notice,
            ctx=ctx,
            audience=audience,
            ticket=wake_ticket,
            step_id=0,
            by_session=canon_caller,
        )
    except Exception:
        return None

_BLIND_VISION_RE = re.compile(
    r"\b(?:"
    r"no\s+vision(?:\s+tool|\s+access)?|"
    r"no\s+vision_analyze|"
    r"without\s+vision(?:\s+inspection)?|"
    r"vision\s+(?:is\s+)?unavailable|"
    r"lacking\s+vision|"
    r"blind\s+(?:pass|verdict)|"
    r"(?:cannot|can['’]?t|unable\s+to|could\s+not|couldn['’]?t|did\s+not|didn['’]?t|haven['’]?t|not\s+able\s+to)\s+"
    r"(?:view|see|inspect|read|open|analyze)\s+(?:the\s+|any\s+)?(?:screenshot|screenshots|image|images|visual|visuals|png|ui\s+frame)"
    r")\b",
    re.IGNORECASE,
)

def _summary_admits_blind_vision(summary: str) -> bool:
    return bool(summary and _BLIND_VISION_RE.search(summary))

def _scope_has_visual_artifacts(conn: Any, scope_id: str, *, stored_atts: list[dict[str, Any]] | None = None) -> bool:
    for att in stored_atts or ():
        if isinstance(att, dict) and str(att.get("kind") or "").lower() in ("screenshot", "image", "visual_diff"):
            return True
    if conn is None or not scope_id:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM artifacts WHERE scope_id = ? "
            "AND (LOWER(type) IN ('screenshot', 'image', 'visual_diff') OR LOWER(mime_type) LIKE 'image/%') "
            "LIMIT 1",
            (scope_id,),
        ).fetchone()
        return row is not None
    except Exception:
        return False

def _lenient_str_list(value: Any) -> list[str]:
    """Wave 30.1C zero-bounce: coerce file/evidence/artifact list args without raising.

    Plain ``paths``-style validation still raises in ``_str_list``; inside ``hive_submit`` a
    model may legitimately pass check records (``{cmd, exit_code, output}``) in ``evidence``
    or ``checks``. Extract a usable string per entry instead of bouncing the whole submit.
    """
    try:
        return _t._str_list(value)
    except Exception:
        pass
    if value is None or value == "":
        return []
    items = list(value) if isinstance(value, (list, tuple, set)) else [value]
    out: list[str] = []
    for item in items:
        text = ""
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            for key in ("path", "file", "file_path", "name", "cmd", "command", "id", "key"):
                val = item.get(key)
                if isinstance(val, (str, int, float)) and str(val).strip():
                    text = str(val).strip()
                    break
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            text = str(item)
        if text and text not in out:
            out.append(text)
    return out


def _validate_contract_requirements(
    args: dict[str, Any],
    packet: dict[str, Any] | None = None,
    *,
    structured_payload: dict[str, Any] | None = None,
) -> list[str]:
    """Validate declarative required_fields / contract_schema; return list of human-readable error strings."""
    pkt = packet if isinstance(packet, dict) else {}
    req_fields: list[str] = []
    for src in (pkt.get("required_fields"), args.get("required_fields")):
        for f in _t._str_list(src):
            if f not in req_fields:
                req_fields.append(f)
    pkt_schema = _safe_dict_arg(pkt.get("contract_schema"))
    arg_schema = _safe_dict_arg(args.get("contract_schema"))
    if pkt_schema and arg_schema:
        schema = dict(pkt_schema)
        merged_props = dict(pkt_schema.get("properties") or {}) if isinstance(pkt_schema.get("properties"), dict) else {}
        if isinstance(arg_schema.get("properties"), dict):
            merged_props.update(arg_schema["properties"])
        if merged_props:
            schema["properties"] = merged_props
        merged_req: list[str] = []
        for rsrc in (pkt_schema.get("required"), arg_schema.get("required")):
            if isinstance(rsrc, list):
                for rf_raw in rsrc:
                    rf_s = str(rf_raw or "").strip()
                    if rf_s and rf_s not in merged_req:
                        merged_req.append(rf_s)
        if merged_req:
            schema["required"] = merged_req
    else:
        schema = arg_schema or pkt_schema
    if isinstance(schema.get("required"), list):
        for f in schema["required"]:
            fs = str(f or "").strip()
            if fs and fs not in req_fields:
                req_fields.append(fs)
    merged: dict[str, Any] = {}
    if isinstance(structured_payload, dict):
        merged.update(structured_payload)
    for k in ("verdict_data", "structured_output"):
        d_val = _safe_dict_arg(args.get(k), field=k)
        if d_val:
            # MOD-10: keep the container key itself as well as flattening its inner keys, so a
            # step declaring ``required_fields: ["verdict_data"]`` (or ``["structured_output"]``)
            # is satisfiable; previously the wrapper was dropped and the contract could never pass.
            merged[k] = d_val
            merged.update(d_val)
    for k in ("checks", "artifacts_produced", "artifacts", "files", "files_changed", "evidence", "evidence_refs", "attachments", "summary", "verdict", "outcome", "status"):
        if k in args and args[k] is not None and args[k] != "":
            merged.setdefault(k, args[k])
    errors: list[str] = []
    for rf in req_fields:
        val = merged.get(rf)
        if val is None or val == "" or val == [] or val == {}:
            errors.append(f"missing required field {rf!r}")
    props_raw = schema.get("properties")
    props = props_raw if isinstance(props_raw, dict) else {}
    for pname, pspec in props.items():
        if pname not in merged or merged[pname] is None or not isinstance(pspec, dict):
            continue
        ptype = str(pspec.get("type") or "").strip().lower()
        if ptype in _t._CONTRACT_TYPE_CHECKS:
            v = merged[pname]
            if ptype == "integer" and isinstance(v, bool):
                errors.append(f"field {pname!r} must be integer")
            elif ptype == "number" and isinstance(v, bool):
                errors.append(f"field {pname!r} must be number")
            elif not isinstance(v, _t._CONTRACT_TYPE_CHECKS[ptype]):
                errors.append(f"field {pname!r} must be {ptype}")
    return errors

def _submit_replay_signature(summary: str, files_changed: list[str] | None) -> tuple[str, list[str]]:
    return (" ".join(str(summary or "").split()), sorted(str(f) for f in (files_changed or [])))


class _StaleOwner(Exception):
    """A submit from a generation that no longer owns the step (R-08)."""

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details: dict[str, Any] = dict(details)


def _runtime_state_for_aliases() -> Any:
    """Resolve runtime_state/session_maps for conversation-room alias resolution."""
    pkg = (__package__ or "").rpartition(".")[0]
    preferred: list[str] = []
    if pkg:
        preferred.append(f"{pkg}.runtime_state")
    preferred.extend(["hermes_swarm.runtime_state", "swarm_bus_test_pkg.runtime_state", "plugin.runtime_state", "runtime_state"])
    for name in preferred:
        mod = sys.modules.get(name)
        if mod is not None and callable(getattr(mod, "_room_key_for_session", None)):
            return mod
    # Any already-loaded module exposing the session-maps room API (first match).
    for name, mod in list(sys.modules.items()):
        if mod is not None and name.endswith(".runtime_state") and callable(getattr(mod, "_room_key_for_session", None)):
            return mod
    for name in preferred:
        try:
            mod = importlib.import_module(name)
        except Exception:
            continue
        if callable(getattr(mod, "_room_key_for_session", None)):
            return mod
    for name in preferred:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    return None


def _conversation_room_for(session_id: str) -> str:
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    rs = _runtime_state_for_aliases()
    if rs is None:
        return ""
    fn = getattr(rs, "_room_key_for_session", None)
    room = ""
    if callable(fn):
        with contextlib.suppress(Exception):
            room = str(fn(sid) or "").strip()
    if not room:
        return ""
    # An unbound session returns itself as the room; only a genuinely shared conversation
    # binding is an alias (two distinct sessions in the same conversation).
    bound = getattr(rs, "_SESSION_CONVERSATION", None)
    if isinstance(bound, dict):
        known = str(bound.get(sid) or "").strip()
        if not known:
            return "" if room == sid else room
        return room
    return "" if room == sid else room


def _session_alias_chain(conn: Any, scope_id: str, session_id: str) -> set[str]:
    """Full (child_session, tip_session_id, subagent_id, compaction-tip) alias closure."""
    ids: set[str] = {str(session_id or "").strip()} - {""}
    if not ids or conn is None or not scope_id:
        return ids
    with contextlib.suppress(Exception):
        alias_fn = getattr(_t, "_tip_alias_for_session", None)
        if callable(alias_fn):
            alias = str(alias_fn(session_id) or "").strip()
            if alias:
                ids.add(alias)
    for _ in range(5):
        new_ids: set[str] = set()
        for sid in list(ids):
            try:
                rows = conn.execute(
                    "SELECT child_session, tip_session_id, subagent_id FROM roster WHERE scope_id = ? "
                    "AND (child_session = ? OR (tip_session_id != '' AND tip_session_id = ?) OR COALESCE(subagent_id,'') = ?)",
                    (scope_id, sid, sid, sid),
                ).fetchall()
            except Exception:
                rows = []
            for r in rows:
                for val in (r["child_session"], r["tip_session_id"], r["subagent_id"]):
                    v = str(val or "").strip()
                    if v:
                        new_ids.add(v)
                with contextlib.suppress(Exception):
                    alias_fn = getattr(_t, "_tip_alias_for_session", None)
                    if callable(alias_fn):
                        for key in (r["child_session"], r["tip_session_id"]):
                            av = str(alias_fn(str(key or "")) or "").strip()
                            if av:
                                new_ids.add(av)
        if new_ids <= ids:
            break
        ids |= new_ids
    return ids


def _submit_caller_owns(
    conn: Any,
    scope_id: str,
    step: dict[str, Any],
    canon_caller: str,
    raw_session: str,
    owner: str,
) -> bool:
    """True when caller is the owner directly or through the alias/conversation chain."""
    clean_owner = str(owner or "").strip()
    if not clean_owner:
        return False
    candidates = {str(canon_caller or "").strip(), str(raw_session or "").strip()} - {""}
    if clean_owner in candidates:
        return True
    owner_aliases = _session_alias_chain(conn, scope_id, clean_owner)
    step_sub_id = str(step.get("subagent_id") or "").strip()
    if step_sub_id:
        owner_aliases.add(step_sub_id)
    for cand in candidates:
        caller_aliases = _session_alias_chain(conn, scope_id, cand)
        if caller_aliases & owner_aliases:
            return True
    # Conversation-root alias (semantic compaction rotates session id inside one chat).
    owner_room = _conversation_room_for(clean_owner)
    if owner_room:
        for cand in candidates:
            caller_room = _conversation_room_for(cand)
            if caller_room and caller_room == owner_room:
                return True
        with contextlib.suppress(Exception):
            pkt = _t._driver._json_loads(step.get("work_packet_json"), {})
            if isinstance(pkt, dict) and str(pkt.get("conversation_id") or "") == owner_room:
                return True
    return False


def _active_step_lease_for_caller(
    conn: Any,
    scope_id: str,
    step: dict[str, Any],
    canon_caller: str,
    raw_session: str,
) -> bool:
    """True when an unowned/reclaimed step still carries an active lease for this caller."""
    if conn is None or not scope_id:
        return False
    sid = int(step.get("step_id") or 0)
    if sid <= 0:
        return False
    aliases = _session_alias_chain(conn, scope_id, str(canon_caller or raw_session or ""))
    for cand in (raw_session, canon_caller):
        if cand:
            aliases |= _session_alias_chain(conn, scope_id, str(cand))
    holders = set(aliases) | {f"step:{sid}"}
    now = time.time()
    try:
        rows = conn.execute(
            "SELECT holder_session FROM claims WHERE scope_id = ? AND expires_ts > ?",
            (scope_id, now),
        ).fetchall()
    except Exception:
        return False
    for r in rows:
        holder = str(r["holder_session"] or "").strip()
        if holder and holder in holders:
            return True
    return False


def _step_generation(step: dict[str, Any]) -> tuple[int, int]:
    """``(run_token, owner_pid)`` stamped on a step by the run that owns it."""
    try:
        pkt = _t._driver._json_loads(step.get("work_packet_json"), {})
    except Exception:
        pkt = {}
    if not isinstance(pkt, dict):
        pkt = {}
    try:
        token = int(pkt.get(_t._driver.RUN_TOKEN_KEY) or 0)
    except Exception:
        token = 0
    try:
        owner_pid = int(pkt.get("owner_run_pid") or 0)
    except Exception:
        owner_pid = 0
    return token, owner_pid


def _assert_owner_generation(
    step: dict[str, Any],
    *,
    scope_id: str,
    canon_caller: str,
    judge_without_own_step: bool = False,
    raw_session: str = "",
    conn: Any = None,
) -> None:
    """Fail closed when the caller no longer owns the step's current run generation.

    A reclaim (watchdog restart-orphan requeue, retry, forced close) clears
    ``child_session``; before the fix any session could then submit ``done`` for the step,
    so a late runner overwrote the new owner's result and appended a duplicate message.

    Wave 29.1: ownership is resolved across the full alias chain
    (``child_session`` / ``tip_session_id`` / ``subagent_id`` / compaction tip /
    conversation room) plus an active lease with matching run generation, so a
    legitimate turn after a heartbeat or compaction is never bounced with a false
    ``stale_owner`` while a genuinely reclaimed generation stays fenced out.
    """
    if judge_without_own_step:
        return
    status = str(step.get("status") or "").strip().lower()
    owner = str(step.get("child_session") or "").strip()
    if not owner:
        if status in ("pending", "active"):
            if _active_step_lease_for_caller(conn, scope_id, step, canon_caller, raw_session):
                # Active lease still belongs to this caller's generation; fall through
                # to the run-token fence below.
                pass
            else:
                raise _StaleOwner(
                    "this step was reclaimed and is no longer assigned to you; "
                    "another teammate owns it now",
                    scope_id=scope_id,
                    step_id=int(step.get("step_id") or 0),
                    step_status=status,
                    reason="unowned_step",
                )
        else:
            return
    elif not _submit_caller_owns(conn, scope_id, step, canon_caller, raw_session, owner):
        raise _StaleOwner(
            "this step is owned by another teammate; your submission belongs to an "
            "earlier run generation",
            scope_id=scope_id,
            step_id=int(step.get("step_id") or 0),
            owner_session=owner,
            caller_session=canon_caller,
            reason="owner_changed",
        )
    stamped, stamped_pid = _step_generation(step)
    token_fn = getattr(_t._driver, "current_run_token", None)
    caller_token = int(token_fn() or 0) if callable(token_fn) else 0
    if stamped > 0 and caller_token > 0 and caller_token != stamped:
        # GEN8-01: ownership already passed _submit_caller_owns() above. When the SAME active
        # owner re-enters on a higher monotonic run token (e.g. Turn-2 wake across pending/blocked/
        # done transitions), self-heal the stamp instead of rejecting the legitimate owner.
        if caller_token > stamped and conn is not None and _submit_caller_owns(conn, scope_id, step, canon_caller, raw_session, owner):
            with contextlib.suppress(Exception):
                _t._driver._update_step_packet(
                    conn,
                    scope_id,
                    int(step.get("step_id") or 0),
                    {"owner_run_token": int(caller_token), "owner_run_pid": os.getpid()},
                )
        else:
            raise _StaleOwner(
                "your run generation was superseded (the step was reclaimed and reassigned); "
                "this submission is ignored",
                scope_id=scope_id,
                step_id=int(step.get("step_id") or 0),
                step_generation=stamped,
                caller_generation=caller_token,
                reason="generation_mismatch",
            )
    if stamped > 0 and caller_token == 0 and stamped_pid and stamped_pid != os.getpid():
        # Cross-process submit from an unmanaged caller: the generation cannot be compared,
        # so it is allowed but flagged rather than silently accepted as fresh.
        raise _StaleOwner(
            "this step's run generation belongs to another process; submit from that "
            "process or ask the coordinator to reassign the step",
            scope_id=scope_id,
            step_id=int(step.get("step_id") or 0),
            step_generation=stamped,
            reason="generation_other_process",
        )


def _note_submit_rejection(conn: Any, scope_id: str) -> None:
    """OBS-09: count a refused submission so the board's perf row shows submit friction."""
    if conn is None or not str(scope_id or "").strip():
        return
    metric = getattr(_t._bus, "record_scope_metric", None)
    if not callable(metric):
        return
    with contextlib.suppress(Exception):
        metric(conn, scope_id, "submit_rejections")


def _audit_stale_owner(
    conn: Any,
    scope_id: str,
    step_id: int,
    canon_caller: str,
    err: _StaleOwner,
    *,
    args: dict[str, Any] | None = None,
) -> None:
    """Record the refusal so the board/audit trail shows a rejected generation."""
    _note_submit_rejection(conn, scope_id)
    now = time.time()
    args_sha = hashlib.sha256(
        json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8", errors="replace")
    ).hexdigest()
    audit_kw: dict[str, Any] = {}
    if _t._BUS_CAPS.has(_t._bus.audit_append, "args_sha256"):
        audit_kw["args_sha256"] = args_sha
    with contextlib.suppress(Exception):
        _t._bus.audit_append(
            conn,
            scope_id,
            actor_session=str(canon_caller or "")[:128],
            role="teammate",
            event_type="submit_stale_owner",
            tool_name="hive_submit",
            decision="deny",
            reason=str(err)[:400],
            ts=now,
            **audit_kw,
        )
    with contextlib.suppress(Exception):
        _t._bus._publish_scope_event(
            conn,
            "submit.stale_owner",
            scope_id=scope_id,
            session_id=str(canon_caller or ""),
            payload={"step_id": int(step_id or 0), **{k: v for k, v in err.details.items() if k != "scope_id"}},
        )


def _find_prior_submit(
    conn: Any,
    scope_id: str,
    step_id: int,
    attempt: int,
    status_norm: str,
    summary: str,
    files_changed: list[str] | None,
) -> dict[str, Any] | None:
    """Return the already-recorded result of an identical (scope, step, attempt, status, payload) submit.

    The delta artifact and the board message are written in the same transaction by ``step_submit``, so the
    artifact row doubles as the crash-safe idempotency record: a retried ``hive_submit`` after a crash (or a
    plain duplicated call) resolves to the prior message instead of appending another completion report.
    """
    want_summary, want_files = _submit_replay_signature(summary, files_changed)
    if not want_summary:
        return None
    try:
        rows = conn.execute(
            "SELECT id, body, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=?"
            " AND type='delta' AND name='submit' ORDER BY id DESC LIMIT 5",
            (scope_id, int(step_id), int(attempt)),
        ).fetchall()
    except Exception:
        return None
    for r in rows:
        meta = _t._driver._json_loads(r["meta_json"], {})
        if not isinstance(meta, dict):
            continue
        if str(meta.get("status") or "").strip().lower() != status_norm:
            continue
        got_summary, got_files = _submit_replay_signature(str(r["body"] or ""), list(meta.get("files_changed") or []))
        if got_summary != want_summary or got_files != want_files:
            continue
        message_id, board_seq = 0, 0
        head = f"step #{int(step_id)} ("
        try:
            msg_rows = conn.execute(
                "SELECT id, board_seq, body FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT 200",
                (scope_id,),
            ).fetchall()
        except Exception:
            msg_rows = []
        for m in msg_rows:
            body = str(m["body"] or "")
            if body.startswith(head) and want_summary[:120] in body:
                message_id, board_seq = int(m["id"]), int(m["board_seq"] or 0)
                break
        return {"artifact_id": int(r["id"]), "message_id": message_id, "board_seq": board_seq, "status": status_norm}
    return None


class _WorktreeCommitError(Exception):
    """A lane commit/integration failure that must fail ``hive_submit`` instead of being swallowed."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        next_step: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.next_step = next_step
        self.details: dict[str, Any] = dict(details or {})


def _commit_remediation(
    state: str,
    *,
    lane: str,
    wt_path: str,
    proj_root: str,
    error: str,
) -> str:
    """Exact ``next=`` copy for a worktree commit/integration failure (PROJ-08)."""
    wt = wt_path.replace("\\", "/") or "<worktree>"
    repo_disp = proj_root.replace("\\", "/") or "<repo>"
    if state == "repo_lock_stale":
        return (
            f"Another git process holds the lock on {repo_disp}. "
            "Wait for it to finish (or delete a stale .git/index.lock), then call "
            "hive_submit(outcome='done') again — your worktree edits are untouched."
        )
    if "timed out" in error.lower():
        return (
            f"The git commit for lane '{lane}' timed out (a pre-commit hook may be hanging). "
            f"Run `git -C {wt} status` and `git -C {wt} commit -m <message>` yourself, fix whatever "
            "blocks the hook, then call hive_submit(outcome='done') again."
        )
    return (
        f"Inspect `git -C {wt} status` and `git -C {wt} commit -m <message>` for lane '{lane}', resolve "
        "the reported git error (a rejected hook, an index lock, or an oversized/generated file that "
        "belongs in .gitignore or hive_artifact), then call hive_submit(outcome='done') again. "
        "Nothing was recorded as done, so the resubmit is safe."
    )


_EVIDENCE_REF_PREFIXES = (
    "artifact:",
    "cas:",
    "precomputed:",
    "evidence:",
    "report:",
    "diff:",
    "screenshot:",
    "log:",
    "sha256:",
    "http://",
    "https://",
    "file://",
)
_EVIDENCE_REF_PROOF_RE = re.compile(
    r"(?:\b(?:exit|rc|returncode)\s*[=:]?\s*0\b|\b\d+\s+(?:passed|tests?\s+passed|checks?\s+passed)\b|\b0\s+failed\b|\bsha256:[0-9a-f]{8,}\b)",
    re.IGNORECASE,
)
_EVIDENCE_REF_PATH_RE = re.compile(
    r"(?:[/\\]|^)[A-Za-z0-9._-]+\.(?:py|js|mjs|cjs|ts|tsx|jsx|go|rs|java|c|cpp|h|rb|php|md|txt|json|html|htm|log|xml|yaml|yml|csv|png|jpg|jpeg|webp|svg|pdf|diff|patch)(?::\d+)?\b",
    re.IGNORECASE,
)


def _has_substantive_evidence_ref(refs: list[str] | None) -> bool:
    """True when at least one evidence_ref names a real runner, artifact/URI/path, or exit/count proof.

    Rejects bare LLM filler strings such as ``["ok"]``, ``["lgtm"]``, or ``["verified"]`` so
    sycophancy_guard cannot be bypassed with an empty confirmation string.
    """
    cmd_check = getattr(_t._bus, "is_verification_evidence_cmd", None)
    for raw in refs or ():
        s = str(raw or "").strip()
        if not s:
            continue
        low = s.lower()
        if low.startswith(_EVIDENCE_REF_PREFIXES) or low == "precomputed_verify_bundle":
            return True
        if _EVIDENCE_REF_PROOF_RE.search(s):
            return True
        if _EVIDENCE_REF_PATH_RE.search(s):
            return True
        if callable(cmd_check):
            with contextlib.suppress(Exception):
                if cmd_check(s):
                    return True
    return False


def _format_evidence_gate_fail(
    conn: Any,
    scope_id: str,
    step: dict[str, Any],
    step_id: int,
    caller_sid: str,
    attempt_cur: int,
    gate: dict[str, Any],
) -> str:
    runner_miss = bool(isinstance(gate, dict) and gate.get("runner_evidence_required"))
    code_kw = {"error_code": "evidence_not_verification"} if runner_miss else {}
    observed_cmds = list((gate or {}).get("observed_commands") or []) if isinstance(gate, dict) else []
    rejected_reasons = list((gate or {}).get("rejected_reasons") or []) if isinstance(gate, dict) else []
    _note_evidence_rejection(conn, scope_id, step, caller_sid, attempt_cur)
    return _t._fail(
        str(gate.get("reason") or "missing valid exit=0 evidence"),
        **code_kw,
        scope_id=scope_id,
        step_id=step_id,
        **({"observed_commands": observed_cmds} if observed_cmds else {}),
        **({"rejected_reasons": rejected_reasons} if rejected_reasons else {}),
        next=(
            "No recognized verification run covers this tree. Run a real verification command for "
            "this project (e.g. its test suite, build/syntax check, typecheck/lint, or headless "
            "browser check) and retry hive_submit — version/help/collect-only/dry-run probes do "
            "not count as evidence."
            if runner_miss
            else "Run verification checks after your latest edits and retry hive_submit."
        ),
    )


def _land_worktree_commit(
    conn: Any,
    scope_id: str,
    step: dict[str, Any],
    *,
    session_id: str = "",
    canon_caller: str = "",
) -> dict[str, Any] | None:
    """Commit the caller's lane worktree and enqueue it for integration (PROJ-08).

    Returns the merge-queue result, or ``None`` when the step has no lane worktree. Raises
    ``_WorktreeCommitError`` for a timeout, ``commit_failed``, ``repo_lock_stale`` or ``error``
    so ``hive_submit`` fails typed *before* the step is recorded done — a commit failure must
    never look like a successful handback.
    """
    step_pkt = _t._driver._json_loads(step.get("work_packet_json"), {})
    if not isinstance(step_pkt, dict):
        step_pkt = {}
    wt_member = _t._bus.member_row(conn, scope_id, canon_caller or session_id) if (canon_caller or session_id) else None
    wt_path = str((wt_member or {}).get("worktree_path") or step_pkt.get("worktree_path") or "").strip()
    wt_branch = str(step_pkt.get("branch_name") or "").strip()
    proj_root = str(step_pkt.get("project_root") or _t._scope_project_root(conn, scope_id) or "").strip()
    if not (wt_path and wt_branch and proj_root and hasattr(_t._driver, "enqueue_and_rebase_worktree")):
        return None
    step_id = int(step.get("step_id") or 0)
    lane = str(step.get("lane_key") or step.get("name") or canon_caller or session_id or f"step-{step_id}")
    try:
        res = _t._driver.enqueue_and_rebase_worktree(
            conn,
            scope_id,
            step_id,
            lane,
            wt_branch,
            wt_path,
            proj_root,
            _t._bus_root_for_conn(conn),
            base_sha=str(step_pkt.get("base_sha") or ""),
        )
    except subprocess.TimeoutExpired as exc:
        err = f"git commit/status/add timed out for lane '{lane}': {exc}"
        raise _WorktreeCommitError(
            err,
            error_code="worktree_commit_failed",
            next_step=_commit_remediation("timeout", lane=lane, wt_path=wt_path, proj_root=proj_root, error=err),
            details={"state": "timeout", "lane": lane, "worktree_path": wt_path, "branch_name": wt_branch},
        ) from exc
    except Exception as exc:
        err = f"enqueue_and_rebase_worktree raised for lane '{lane}': {exc}"
        raise _WorktreeCommitError(
            err,
            error_code="worktree_commit_failed",
            next_step=_commit_remediation("error", lane=lane, wt_path=wt_path, proj_root=proj_root, error=err),
            details={"state": "error", "lane": lane, "worktree_path": wt_path, "branch_name": wt_branch},
        ) from exc
    out = res if isinstance(res, dict) else {}
    state = str(out.get("state") or "").strip().lower()
    # ``conflict`` is a handled handback (refinery repairs it); only a failed commit, a stale repo
    # lock or a hard error means the lane's work did not land.
    if state in ("commit_failed", "repo_lock_stale", "error") or str(out.get("error_code") or "").strip().lower() in (
        "commit_failed",
        "repo_lock_stale",
    ):
        err = str(out.get("error") or out.get("reason") or f"worktree commit failed for lane '{lane}'").strip()
        raise _WorktreeCommitError(
            err[:1600] or f"worktree commit failed for lane '{lane}'",
            error_code="worktree_commit_failed",
            next_step=_commit_remediation(state or "error", lane=lane, wt_path=wt_path, proj_root=proj_root, error=err),
            details={
                "state": state or "error",
                "queue_id": int(out.get("queue_id") or 0),
                "lane": lane,
                "worktree_path": wt_path,
                "branch_name": wt_branch,
                "integrate_branch": str(out.get("integrate_branch") or ""),
            },
        )
    return out or None


def hive_submit(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    _pre_norm_checks = args.get("checks") if isinstance(args, dict) else None
    with _t._open_tool_ctx(
        args,
        session_id,
        require_scope=True,
        missing_scope_msg="no active scope for this session",
        missing_scope_next="Respond directly to the user or launch a team with hive_spawn first.",
        kwargs=kwargs,
    ) as tctx:
        if tctx.error:
            return tctx.error
        args, conn, scope_id = tctx.args, tctx.conn, tctx.scope_id
        _tel_clear = _hooks_telemetry()
        _clear_fn = getattr(_tel_clear, "clear_submit_success_turn", None) if _tel_clear is not None else None
        if callable(_clear_fn):
            with contextlib.suppress(Exception):
                _clear_fn(session_id)
        try:
            return _hive_submit_body(tctx, session_id=session_id, task_id=task_id, _pre_norm_checks=_pre_norm_checks, **kwargs)
        except ValueError as exc:
            return _t._fail(str(exc))
        except Exception as exc:
            _t.logger.warning("hive_submit failed: %s", exc)
            return _t._fail(f"internal error: {exc}")

def _hive_submit_body(tctx: _ToolCtx, *, session_id: str = "", task_id: str = "", _pre_norm_checks: Any = None, **kwargs: Any) -> str:
    args, conn, scope_id = tctx.args, tctx.conn, tctx.scope_id

    raw_outcome = _t._text(args.get("outcome"), "outcome").strip().lower()
    raw_status = _t._text(args.get("status"), "status").strip().lower() or raw_outcome
    raw_verdict = _t._text(args.get("verdict"), "verdict").strip().upper()
    raw_target = args.get("target") if args.get("target") is not None else args.get("target_step_id")
    target_refs: list[str] = []
    if raw_target is not None:
        if isinstance(raw_target, (list, tuple)):
            target_refs.extend(str(x).strip() for x in raw_target if str(x or "").strip())
        else:
            s_rt = str(raw_target).strip()
            if s_rt:
                target_refs.extend(part.strip() for part in s_rt.split(",") if part.strip())
    for extra_t in _lenient_str_list(args.get("targets")):
        for part in extra_t.split(","):
            p_clean = part.strip()
            if p_clean and p_clean not in target_refs:
                target_refs.append(p_clean)
    explicit_targets: list[int] = []
    unresolved_target_refs: list[str] = []
    for t_ref in target_refs:
        resolved_t = _resolve_submit_target(conn, scope_id, t_ref)
        if resolved_t <= 0:
            unresolved_target_refs.append(t_ref)
            continue
        if resolved_t not in explicit_targets:
            explicit_targets.append(resolved_t)
    explicit_target = explicit_targets[0] if explicit_targets else 0

    canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
    caller_member = _t._bus.member_row(conn, scope_id, canon_caller) if canon_caller else None
    caller_role = str((caller_member or {}).get("role_profile") or "").strip().lower()
    caller_prof = _t._driver.resolve_role_profile(caller_role) if caller_role else None
    caller_is_coord = _t._driver.is_coordinator_role(caller_role)
    caller_is_judge = bool(caller_prof and caller_prof.can_judge)

    step_id = _t._resolve_step_id_ref(conn, scope_id, args.get("step_id"))
    step = _t._driver._step_fetch(conn, scope_id, step_id) if step_id else _t._active_step_for_session(conn, scope_id, session_id)
    if not step and caller_is_judge and canon_caller:
        own_j_row = conn.execute(
            "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? "
            "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 WHEN 'pending' THEN 2 WHEN 'done' THEN 3 ELSE 4 END, step_id DESC LIMIT 1",
            (scope_id, canon_caller),
        ).fetchone()
        if own_j_row is not None:
            step = dict(own_j_row)
    judge_without_own_step = False
    if (
        not step
        and explicit_target > 0
        and (bool(raw_verdict) or raw_status in ("pass", "passed", "fail", "failed", "needs_info"))
    ):
        step = _t._driver._step_fetch(conn, scope_id, explicit_target)
        if step is not None and caller_is_judge:
            judge_without_own_step = True
    if not step:
        if unresolved_target_refs:
            return _t._fail(
                f"target {unresolved_target_refs[0]!r} not found in scope {scope_id!r}",
                next="Pass a live or completed @name target from this swarm.",
            )
        return _t._fail(f"no matching step found in scope {scope_id!r}")
    step_id = int(step["step_id"])

    scope_row = _t._bus.scope_get(conn, scope_id) or {}
    step_owner = str(step.get("child_session") or "")
    step_role = str(step.get("role_profile") or "").strip().lower()
    step_prof = _t._driver.resolve_role_profile(step_role)
    step_is_coord = _t._driver.is_coordinator_role(step_role)
    if (
        session_id
        and step_owner
        and not _submit_caller_owns(conn, scope_id, step, canon_caller, session_id, step_owner)
        and not judge_without_own_step
    ):
        is_owner_coord = caller_is_coord or canon_caller == str(scope_row.get("owner_session") or "")
        step_label = str(step.get("lane_key") or step.get("name") or step_role or step_owner)
        if is_owner_coord and not step_is_coord:
            return _t._fail(
                f"@{step_label} owns that task; use hive_post to ask @{step_label} to submit their own work."
            )
        if not is_owner_coord:
            if caller_is_judge:
                if explicit_targets:
                    return _t._fail(
                        f"Your verifier lane has no active step for this session; ask @coordinator to activate your lane before judging @{step_label}.",
                        error_code="invalid_param",
                    )
                return _t._fail(
                    f"Pass target='@{step_label}' with outcome='pass'|'fail'|'needs_info' to review @{step_label}'s work."
                )
            return _t._fail(
                f"Cannot submit work owned by @{step_label}; submit only your own work."
            )

    # R-08: refuse a submit from a generation that no longer owns the step, before any
    # artifact/message row is written (the authoritative check re-runs inside the
    # submit transaction below).
    try:
        _assert_owner_generation(
            step,
            scope_id=scope_id,
            canon_caller=canon_caller,
            judge_without_own_step=judge_without_own_step,
            raw_session=session_id,
            conn=conn,
        )
    except _StaleOwner as exc:
        _audit_stale_owner(conn, scope_id, step_id, canon_caller, exc, args=args)
        return _t._fail(
            str(exc),
            error_code="stale_owner",
            scope_id=scope_id,
            step_id=step_id,
            **{k: v for k, v in exc.details.items() if k not in ("scope_id", "step_id")},
        )

    files_raw = args.get("files") if args.get("files") is not None else args.get("files_changed")
    evidence_raw = args.get("evidence") if args.get("evidence") is not None else args.get("evidence_refs")
    files_changed = _lenient_str_list(files_raw)
    evidence_refs = _lenient_str_list(evidence_raw)
    submit_warnings: list[str] = []
    verdict_data = _safe_dict_arg(args.get("verdict_data"), field="verdict_data", warnings=submit_warnings)
    checks_list = _safe_list_arg(args.get("checks"), field="checks", warnings=submit_warnings)
    if _pre_norm_checks is not None and not any("checks " in w for w in submit_warnings):
        if isinstance(_pre_norm_checks, str) and _pre_norm_checks.strip() and not _pre_norm_checks.strip().startswith("["):
            submit_warnings.append("checks was not a JSON array and was coerced to a 1-item list.")
        elif isinstance(_pre_norm_checks, dict):
            submit_warnings.append("checks was a dict instead of a JSON array and was coerced to a 1-item list.")
    artifacts_produced = _lenient_str_list(args.get("artifacts_produced"))
    structured_output = _safe_dict_arg(args.get("structured_output"), field="structured_output", warnings=submit_warnings)
    raw_summary_explicit = (
        args.get("summary")
        if "summary" in args and args.get("summary") is not None
        else (args.get("message") if "message" in args and args.get("message") is not None else (args.get("body") if "body" in args and args.get("body") is not None else args.get("text")))
    )
    summary = _t._text(
        args.get("summary")
        if args.get("summary") is not None
        else (args.get("message") if args.get("message") is not None else (args.get("body") or args.get("text"))),
        "summary",
        limit=16000,
    ).strip()
    if not summary:
        # Wave 30.1C zero-bounce: recover a summary from other args text / files / outcome.
        for alt_key in ("notes", "note", "description", "reason", "result", "details", "comment", "output", "report"):
            alt = _t._text(args.get(alt_key), alt_key, limit=16000).strip()
            if alt:
                summary = alt
                break
    status_hint_pre = {"completed": "done", "complete": "done", "ok": "done", "success": "done"}.get(raw_status, raw_status or "done")
    if not summary:
        if raw_verdict:
            summary = f"Verdict {raw_verdict} submitted."
        elif files_changed:
            summary = f"Completed {len(files_changed)} file change(s): {', '.join(str(f) for f in files_changed[:6])}"
        elif (
            status_hint_pre in ("done", "pass", "passed", "fail", "failed", "blocked", "needs_info")
            and not kwargs.get("auto_harvest")
        ):
            _explicit_blank = raw_summary_explicit is not None and not str(raw_summary_explicit).strip()
            if _explicit_blank or not step_is_coord:
                return _t._fail(
                    f"summary is required and cannot be blank for outcome={raw_outcome or status_hint_pre!r}",
                    error_code="missing_param",
                    next="Pass a non-empty summary describing what changed and how it was verified.",
                )
            summary = f"Submitted outcome={raw_outcome or raw_status or 'done'}."
        else:
            summary = f"Submitted outcome={raw_outcome or raw_status or 'done'}."
    # Iter 8: reject trivial stub/placeholder blocked submissions (e.g. Turn-1 accidental batch).
    _stub_norm = re.sub(r"[^a-z0-9/]+", "", summary.lower())
    if (
        status_hint_pre == "blocked"
        and not kwargs.get("auto_harvest")
        and (
            len(summary.strip()) < 12
            or _stub_norm in ("placeholder", "todo", "tbd", "wip", "pending", "stub", "none", "n/a", "blocked", "temp")
        )
    ):
        return _t._fail(
            "Rejected stub/placeholder blocked submission: explain the concrete blocker (>= 12 chars) after inspecting the workspace.",
            error_code="invalid_param",
            scope_id=scope_id,
            step_id=step_id,
            fix_example='{"outcome": "blocked", "summary": "Specific blocker observed, file/command tested, and what is needed to proceed."}',
        )
    structured_bundle: dict[str, Any] = {}
    if verdict_data:
        structured_bundle["verdict_data"] = verdict_data
    if checks_list:
        structured_bundle["checks"] = checks_list
    if artifacts_produced:
        structured_bundle["artifacts_produced"] = artifacts_produced
    if structured_output:
        structured_bundle["structured_output"] = structured_output
    status_hint = {"completed": "done", "complete": "done", "ok": "done", "success": "done"}.get(raw_status, raw_status or "done")
    merge_q_res: dict[str, Any] | None = None
    if (
        status_hint == "done"
        and not raw_verdict
        and not judge_without_own_step
        and not (step_prof.can_judge or caller_is_judge)
    ):
        # LIFE-05: an identical replay of an already-recorded submission returns the prior result
        # (same message id/board_seq), skips attachment/artifact re-writes, and never appends a
        # second completion message to the board. Note (V6): _land_worktree_commit now runs AFTER
        # evidence validation & auto-oracle so it never mutates HEAD / git_tree_sha prematurely.
        prior = _find_prior_submit(
            conn, scope_id, step_id, max(1, int(step.get("attempt") or 1)), "done", summary, files_changed
        )
        if prior is not None:
            return _t._ok(
                scope_id=scope_id,
                step_id=step_id,
                status=str(step.get("status") or prior["status"]),
                message_id=prior["message_id"],
                board_seq=prior["board_seq"],
                artifact_id=prior["artifact_id"],
                idempotent_replay=True,
                deduplicated=True,
                note="Replay of an already-recorded submission for this step/attempt; no new board message was posted.",
                next="End your turn now to wait for review or follow-up updates.",
            )
    ctx = kwargs.get("ctx") or _t.get_ctx()
    submit_attempt_hint = max(1, int(step.get("attempt") or 1))
    stored_atts = _t._ingest_attachments(
        conn,
        scope_row,
        scope_id,
        args.get("attachments"),
        producer_session=canon_caller or step_owner or "worker",
        step_id=step_id,
        attempt=submit_attempt_hint,
        ctx=ctx,
    )
    if stored_atts and not evidence_refs:
        evidence_refs = [str(a.get("path") or a.get("uri") or a.get("name") or "") for a in stored_atts if a.get("path") or a.get("uri") or a.get("name")]

    # Wave 28.18 — inline artifacts=[...] published in the same compound submit call.
    inline_artifacts: list[dict[str, Any]] = []
    inline_artifact_items = _inline_artifact_items(args.get("artifacts"))
    if inline_artifact_items:
        try:
            inline_artifacts = _t._ingest_attachments(
                conn,
                scope_row,
                scope_id,
                inline_artifact_items,
                producer_session=canon_caller or step_owner or "worker",
                step_id=step_id,
                attempt=submit_attempt_hint,
                ctx=ctx,
            )
        except ValueError as exc:
            return _t._fail(
                f"invalid artifacts: {exc}",
                error_code="invalid_param",
                scope_id=scope_id,
                step_id=step_id,
                fix_example='{"outcome": "done", "summary": "...", "artifacts": [{"name": "report.md", "kind": "report", "text": "..."}]}',
            )
        if inline_artifacts:
            if not evidence_refs:
                evidence_refs = [
                    str(a.get("path") or a.get("uri") or a.get("name") or "")
                    for a in (*stored_atts, *inline_artifacts)
                    if a.get("path") or a.get("uri") or a.get("name")
                ]
            if not artifacts_produced:
                artifacts_produced = [
                    str(a.get("name") or a.get("path") or "") for a in inline_artifacts if a.get("name") or a.get("path")
                ]
            if artifacts_produced:
                structured_bundle["artifacts_produced"] = artifacts_produced

    is_judge_role = bool(step_prof.can_judge or caller_is_judge)
    coerced_pass_note = ""
    if not is_judge_role and explicit_target <= 0 and not raw_verdict and raw_status in ("pass", "passed"):
        raw_status = "done"
        coerced_pass_note = "Coerced outcome='pass' to 'done' for non-reviewer submission."
    # Unified verifier contract (Iter 1D):
    # - Judges/verifiers may submit outcome='blocked' without being rejected by the verdict branch.
    # - Non-judge workers submitting outcome='needs_info' stay on the worker branch unless targeting a step.
    is_judge_blocked = bool(is_judge_role and not raw_verdict and raw_status == "blocked")
    is_verifier = (not is_judge_blocked) and (
        is_judge_role
        or bool(raw_verdict)
        or raw_status in ("pass", "passed")
        or (explicit_target > 0 and raw_status in ("fail", "failed", "needs_info"))
    )

    if is_verifier:
        if is_judge_role and not raw_verdict and raw_status not in ("pass", "passed", "fail", "failed", "needs_info", "blocked"):
            return _t._fail(
                "Verifier/auditor hive_submit requires outcome='pass', 'fail', 'needs_info', or 'blocked'.",
                role=caller_role or step_role or "verifier",
                fix_example='{"outcome": "pass", "summary": "verification findings and evidence"}',
            )
        if raw_verdict:
            verdict_val = raw_verdict
        elif raw_status == "needs_info":
            verdict_val = "NEEDS_INFO"
        elif raw_status in ("pass", "passed", "done", "ok"):
            verdict_val = "PASS"
        else:
            verdict_val = "FAIL"
        if verdict_val not in ("PASS", "FAIL", "NEEDS_INFO"):
            return _t._fail("verdict must be PASS, FAIL, or NEEDS_INFO")
        packet = _t._driver._json_loads(step.get("work_packet_json"), {})
        _ver_bundle = _precomputed_bundle(args, packet if isinstance(packet, dict) else {})
        _ver_bundle_green = _bundle_is_green(_ver_bundle, str(step.get("evidence_cmd") or ""))
        if _ver_bundle_green:
            structured_bundle = _recover_structured_from_bundle(_ver_bundle, structured_bundle, verdict_val=verdict_val)
            if not evidence_refs:
                _bcmd = str(_ver_bundle.get("builder_test_cmd") or "").strip()
                evidence_refs = [f"precomputed: {_bcmd}"[:300]] if _bcmd else ["precomputed_verify_bundle"]
        if verdict_val != "NEEDS_INFO":
            contract_errs = _validate_contract_requirements(args, packet, structured_payload=structured_bundle)
            if contract_errs:
                _note_submit_rejection(conn, scope_id)
                return _t._fail(
                    "Submission does not satisfy declarative step contract: " + "; ".join(contract_errs),
                    error_code="contract_incomplete",
                    missing=contract_errs,
                    scope_id=scope_id,
                    step_id=step_id,
                    next="Include the required structured fields (verdict_data/checks/structured_output/artifacts_produced) and resubmit.",
                )
        if explicit_target <= 0:
            explicit_target = int(packet.get("verify_of_step") or packet.get("target_step_id") or 0)
        if explicit_target <= 0 and is_judge_role:
            # Wave 30.1C: a planner-created verifier step (Primary steps=[...] with
            # depends_on_indices) carries no verify_of_step metadata. Resolve its target from
            # its dependency step(s) so a PASS verdict verifies the builder instead of itself.
            dep_ids: list[int] = []
            with contextlib.suppress(Exception):
                raw_deps = _t._driver._json_loads(step.get("depends_on_json"), [])
                if isinstance(raw_deps, dict):
                    raw_deps = raw_deps.get("all") or raw_deps.get("deps") or []
                dep_ids = [int(d) for d in (raw_deps or []) if str(d).isdigit() and int(d) != int(step_id)]
            writer_deps: list[int] = []
            for dep_id in dep_ids:
                dep_row = _t._driver._step_fetch(conn, scope_id, dep_id) or {}
                dep_role = str(dep_row.get("role_profile") or "").strip().lower()
                if dep_role not in ("verifier", "critic", "breaker", "auditor", "coordinator", "lead"):
                    writer_deps.append(dep_id)
            if len(writer_deps) == 1:
                explicit_target = int(writer_deps[0])
            elif len(writer_deps) > 1:
                # v0.36.1 (Bug #5A): multi-writer audit/integration judge expands across ALL
                # writer_deps instead of falling back to self_verdict=True on its own step.
                explicit_targets = list(writer_deps)
                explicit_target = int(writer_deps[0])
            elif len(dep_ids) == 1:
                explicit_target = int(dep_ids[0])
        if explicit_target > 0:
            target_step_id = explicit_target
            standalone = False
        else:
            target_step_id = step_id
            standalone = is_judge_role
        target_step = _t._driver._step_fetch(conn, scope_id, target_step_id) or step
        target_attempt = int(packet.get("verify_of_attempt") or target_step.get("attempt") or 1)
        judge = canon_caller or session_id or str(step.get("child_session") or "verifier")

        if verdict_val == "PASS":
            eff_judge_role = (caller_role or step_role or "").strip().lower()
            tgt_lbl_low = str(target_step.get("lane_key") or target_step.get("name") or "").strip().lower()
            own_lbl_low = str(step.get("lane_key") or step.get("name") or "").strip().lower()
            is_visual_reviewer = (
                eff_judge_role in ("critic", "verifier")
                or (
                    is_judge_role
                    and any(tok in (tgt_lbl_low + " " + own_lbl_low) for tok in ("ui", "visual", "critic", "design"))
                )
            )
            if (
                is_visual_reviewer
                and _summary_admits_blind_vision(summary)
                and _scope_has_visual_artifacts(conn, scope_id, stored_atts=stored_atts)
            ):
                return _t._fail(
                    "Cannot submit verdict='PASS' without inspecting existing UI screenshot/image artifacts.",
                    error_code="blind_visual_verdict",
                    scope_id=scope_id,
                    step_id=step_id,
                    next="Inspect the screenshot artifacts with vision_analyze first, or submit outcome='needs_info' / 'blocked'.",
                )
            _syc_judge_role = bool(
                is_judge_role
                or getattr(step_prof, "can_judge", False)
                or eff_judge_role in ("verifier", "breaker", "critic", "auditor", "security", "warden")
                or (eff_judge_role and _t._driver.resolve_role_profile(eff_judge_role).can_judge)
            )
            if _syc_judge_role and _t._read_qa_gate_mode(ctx) != "advisory":
                has_indep_ev = bool(
                    stored_atts
                    or inline_artifacts
                    or _ver_bundle_green
                    or _has_substantive_evidence_ref(evidence_refs)
                )
                if not has_indep_ev:
                    # Credit Python-recorded domain probes run by this judge (prevents deadlock
                    # when pre_tool's hard probe cap stops further commands before hive_submit).
                    with contextlib.suppress(Exception):
                        _pt_mod = _t._driver._import_sibling("_hooks.pre_tool") if hasattr(_t._driver, "_import_sibling") else None
                        if _pt_mod is None:
                            _pkg = (__package__ or "").rpartition(".")[0]
                            for _mod_name in ([f"{_pkg}._hooks.pre_tool"] if _pkg else []) + ["_hooks.pre_tool"]:
                                try:
                                    _pt_mod = importlib.import_module(_mod_name)
                                    break
                                except Exception:
                                    _pt_mod = None
                        _get_cnt = getattr(_pt_mod, "get_seat_domain_calls", None) if _pt_mod is not None else None
                        if callable(_get_cnt) and (
                            int(_get_cnt(scope_id, canon_caller) or 0) >= 1
                            or int(_get_cnt(scope_id, session_id) or 0) >= 1
                        ):
                            has_indep_ev = True
                if not has_indep_ev:
                    sess_cands = [x for x in (canon_caller, session_id) if x]
                    if sess_cands:
                        ph = ",".join("?" for _ in sess_cands)
                        art_hit = conn.execute(
                            f"SELECT 1 FROM artifacts WHERE scope_id = ? AND step_id = ? AND producer_session IN ({ph}) "
                            "AND type IN ('evidence', 'report', 'log', 'diff', 'screenshot', 'image') LIMIT 1",
                            (scope_id, int(step_id), *sess_cands),
                        ).fetchone()
                        if art_hit is not None:
                            has_indep_ev = True
                        if not has_indep_ev:
                            with contextlib.suppress(Exception):
                                aud_hit = conn.execute(
                                    f"SELECT 1 FROM audit_chain WHERE scope_id = ? AND actor_session IN ({ph}) "
                                    "AND decision = 'allow' AND LOWER(COALESCE(tool_name, '')) NOT IN "
                                    "('', 'hive_submit', 'hive_post', 'hive_inbox', 'hive_scope', 'hive_task', 'hive_memory', 'hive_review') LIMIT 1",
                                    (scope_id, *sess_cands),
                                ).fetchone()
                                if aud_hit is not None:
                                    has_indep_ev = True
                if not has_indep_ev:
                    return _t._fail(
                        "Independent evidence required: judge role cannot submit verdict='PASS' with 0 independent verification evidence or tool-run records.",
                        error_code="sycophancy_guard",
                        scope_id=scope_id,
                        step_id=step_id,
                        next="Run verification commands or attach substantive verification evidence/artifacts before submitting PASS (or set qa_gate_mode='advisory').",
                    )

        if verdict_val == "NEEDS_INFO":
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE steps SET status = 'waiting' WHERE scope_id = ? AND step_id = ?",
                    (scope_id, int(step_id)),
                ),
            )
            coord_row = _t._latest_scope_coordinator(conn, scope_id)
            to_coord = str(coord_row["child_session"]) if coord_row is not None else (str(scope_row.get("owner_session") or "") or None)
            target_label = str(target_step.get("lane_key") or target_step.get("name") or _t._caller_name(conn, scope_id, session_id))
            judge_label = _t._caller_name(conn, scope_id, session_id)
            question = str(summary or "").strip()
            # VER-09: a needs_info verdict is a QUESTION, not a dead end. Record it as an
            # artifact, walk it straight to the builder of the step under review, and the
            # builder's next submit hands the answer back to this judge automatically.
            builder_sess = str(target_step.get("child_session") or "").strip()
            builder_label = str(target_step.get("lane_key") or target_step.get("name") or "").strip().lstrip("@")
            needs_info: dict[str, Any] = {}
            ni_fn = getattr(_t._bus, "needs_info_open", None)
            if callable(ni_fn) and int(target_step_id or 0) > 0:
                try:
                    needs_info = ni_fn(
                        conn,
                        scope_id,
                        int(target_step_id),
                        canon_caller or judge,
                        question,
                        attempt=int(target_attempt or 1),
                        builder_session=builder_sess,
                        builder_label=builder_label,
                        judge_label=judge_label,
                    )
                except Exception as exc:
                    _t.logger.debug("NEEDS_INFO artifact failed (%s): %s", scope_id, exc)
            ni_audience = "coordinator" if scope_row.get("parent_scope_id") or coord_row is not None else "primary"
            ni_body = f"Needs more info (@{target_label}): {summary}"[:2000]
            msg_id, bseq = 0, 0
            esc_open_fn = getattr(_t._bus, "escalation_open", None)
            esc_opened = False
            if callable(esc_open_fn):
                try:
                    esc_res = esc_open_fn(
                        conn,
                        scope_id,
                        step_id=int(step_id),
                        asked_by=canon_caller or judge,
                        question=ni_body,
                        tried=summary[:1000],
                        audience=ni_audience,
                        to_session=to_coord,
                    )
                    if isinstance(esc_res, dict) and int(esc_res.get("message_id") or 0) > 0:
                        msg_id = int(esc_res.get("message_id") or 0)
                        bseq = int(esc_res.get("board_seq") or 0)
                        esc_opened = True
                except Exception as exc:
                    _t.logger.debug("NEEDS_INFO escalation_open failed (%s): %s", scope_id, exc)
            if not esc_opened:
                msg_ref = _t._bus.post_msg(
                    conn,
                    scope_id,
                    sender_session=canon_caller or judge,
                    sender_name=judge_label,
                    kind="need_decision",
                    body=ni_body,
                    to_session=to_coord,
                    audience=ni_audience,
                )
                msg_id, bseq = _t._driver._unpack_msg_ref(msg_ref)
            if not int(needs_info.get("message_id") or 0):
                needs_info["message_id"] = msg_id
            # Wake the builder directly (a coordinator notice alone leaves the question
            # sitting on the board while the judge waits).
            woke_builder = False
            wake_sess = str(needs_info.get("builder_session") or builder_sess or "").strip()
            if wake_sess and wake_sess not in {canon_caller, session_id, judge}:
                root_id = str(scope_row.get("root_swarm_id") or scope_id)
                notice = (
                    f"@{judge_label} needs info before verifying step #{int(target_step_id)}: {question[:1500]}\n"
                    "Answer it (hive_post) and re-submit your work — verification resumes with the same judge."
                )
                alloc_ticket = getattr(_t._driver, "allocate_wake_ticket", None)
                wake_ticket = 0
                if callable(alloc_ticket):
                    with contextlib.suppress(Exception):
                        wake_ticket = int(alloc_ticket())
                try:
                    wake_res = _t._driver.notify_owner_or_wake(
                        conn,
                        root_id,
                        scope_id,
                        wake_sess,
                        notice,
                        ctx=ctx,
                        ticket=wake_ticket,
                        step_id=int(target_step_id),
                        by_session=canon_caller or judge,
                    )
                    woke_builder = bool((wake_res or {}).get("ok"))
                except Exception as exc:
                    _t.logger.debug("NEEDS_INFO builder wake failed (%s): %s", scope_id, exc)
            _t._driver.signal_board_event()
            return _t._ok(
                scope_id=scope_id,
                step_id=step_id,
                target_step_id=target_step_id,
                verdict="NEEDS_INFO",
                message_id=msg_id,
                board_seq=bseq,
                needs_info={
                    "artifact_id": int(needs_info.get("artifact_id") or 0),
                    "question": question[:2000],
                    "builder_session": str(needs_info.get("builder_session") or builder_sess or ""),
                    "builder_label": builder_label,
                    "builder_woken": woke_builder,
                    "returns_to": str(needs_info.get("judge_session") or canon_caller or judge),
                },
                **( {"attachments": stored_atts} if stored_atts else {}),
                next=(
                    "Your question was recorded and the target builder was woken. End your turn; "
                    "you will be woken with the answer and the resubmitted tree."
                ),
            )


        vr_kwargs: dict[str, Any] = {}
        if _t._BUS_CAPS.has(_t._bus.verdict_record, "standalone"):
            vr_kwargs["standalone"] = standalone
        # VER-08 & V3: pass structured verdict_data on BOTH PASS and FAIL so verdict_record
        # enforces obligation_falsification_gate on PASS and formats retry directives on FAIL.
        eff_verdict_data: dict[str, Any] = dict(verdict_data) if isinstance(verdict_data, dict) else {}
        if not eff_verdict_data and isinstance(structured_bundle.get("verdict_data"), dict):
            eff_verdict_data = dict(structured_bundle["verdict_data"])
        resolved_falsifiers = _lenient_str_list(args.get("resolved_falsifiers"))
        if resolved_falsifiers:
            eff_verdict_data["resolved_falsifiers"] = resolved_falsifiers
            if _t._BUS_CAPS.has(_t._bus.verdict_record, "resolved_falsifiers"):
                vr_kwargs["resolved_falsifiers"] = resolved_falsifiers
        if checks_list and "checks" not in eff_verdict_data:
            eff_verdict_data["checks"] = list(checks_list)
        if verdict_val in ("PASS", "FAIL") and eff_verdict_data and _t._BUS_CAPS.has(_t._bus.verdict_record, "verdict_data"):
            vr_kwargs["verdict_data"] = eff_verdict_data
        # v0.36.1 (Bug #5A): attach current git_tree_sha (or non-git content_sha256 fallback)
        # so independent verdicts bind to the exact deliverable snapshot verified.
        _v_session_cwd = ""
        if ctx is not None and hasattr(ctx, "session_cwd"):
            with contextlib.suppress(Exception):
                _v_session_cwd = str(ctx.session_cwd() or "")
        _t_pkt = _t._driver._json_loads((target_step or {}).get("work_packet_json"), {})
        if not isinstance(_t_pkt, dict):
            _t_pkt = {}
        _v_cwd = ""
        for _cand_dir in (
            str(_t_pkt.get("worktree_path") or "").strip(),
            str(packet.get("project_root") or "").strip(),
            str(_t_pkt.get("project_root") or "").strip(),
            str(_t._scope_project_root(conn, scope_id) or "").strip(),
            _v_session_cwd,
        ):
            if _cand_dir and os.path.isdir(_cand_dir):
                _v_cwd = _cand_dir
                break
        _v_tree_sha = _t._git_tree_sha(_v_cwd) if _v_cwd else ""
        _v_content_sha = ""
        if not _v_tree_sha and _v_cwd:
            _v_content_sha = _compute_content_sha256_digest(_v_cwd)
        if _v_tree_sha and _t._BUS_CAPS.has(_t._bus.verdict_record, "git_tree_sha"):
            vr_kwargs["git_tree_sha"] = _v_tree_sha
        if _v_content_sha and _t._BUS_CAPS.has(_t._bus.verdict_record, "content_sha256"):
            vr_kwargs["content_sha256"] = _v_content_sha
        all_targets = explicit_targets if explicit_targets else [target_step_id]
        vres: dict[str, Any] | Any = None
        sup_fn = getattr(_t._bus, "step_supersede_lane_failures", None)
        if len(all_targets) > 1:
            resolved_rows: list[tuple[int, dict[str, Any], int]] = []
            for tid_i in all_targets:
                t_row = _t._driver._step_fetch(conn, scope_id, tid_i) or (target_step if tid_i == target_step_id else None)
                if t_row is None:
                    return _t._fail(f"no matching target step {tid_i} in scope {scope_id!r}")
                t_att = int(packet.get("verify_of_attempt") or t_row.get("attempt") or 1)
                resolved_rows.append((int(tid_i), t_row, t_att))
            targets_tag = ", ".join(
                f"@{str((t_row.get('lane_key') or t_row.get('name') or tid_i)).lstrip('@')} (#{tid_i})"
                for tid_i, t_row, _ in resolved_rows
            )
            coalesced_summary = f"{summary}\n[Verified targets: {targets_tag}]"
            all_tids = [t[0] for t in resolved_rows]
            has_post_msg = _t._BUS_CAPS.has(_t._bus.verdict_record, "post_message")
            has_coal_t = _t._BUS_CAPS.has(_t._bus.verdict_record, "coalesced_targets")

            def _record_multi_verdicts() -> dict[str, Any]:
                first_res: dict[str, Any] = {}
                for idx_t, (tid_i, _t_row, t_att) in enumerate(resolved_rows):
                    call_kw = dict(vr_kwargs)
                    if has_coal_t:
                        call_kw["coalesced_targets"] = all_tids
                    if idx_t > 0 and has_post_msg:
                        call_kw["post_message"] = False
                    cur_v = _t._bus.verdict_record(
                        conn,
                        scope_id,
                        tid_i,
                        t_att,
                        judge,
                        verdict_val,
                        coalesced_summary if idx_t == 0 else summary,
                        evidence_refs,
                        **call_kw,
                    )
                    if isinstance(cur_v, dict) and cur_v.get("ok") is False:
                        return cur_v
                    if idx_t == 0 and isinstance(cur_v, dict):
                        first_res = cur_v
                return first_res

            try:
                cur_v = _t._bus._run_immediate(conn, _record_multi_verdicts)
            except ValueError as exc:
                msg_e = str(exc)
                if "cannot judge" in msg_e.lower():
                    return _t._fail(
                        f"Your role '{caller_role or step_role}' cannot issue verdicts; "
                        "report completion via hive_submit(outcome='done', summary=...) or ask @coordinator to assign a 'verifier'."
                    )
                if "unresolved obligation falsifiers" in msg_e.lower():
                    _unres = getattr(exc, "unresolved_falsifiers", None)
                    if not _unres:
                        _m_uf = re.search(r"unresolved obligation falsifiers[^:]*:\s*(.+)$", msg_e, flags=re.IGNORECASE)
                        _unres = [x.strip() for x in _m_uf.group(1).split(",") if x.strip()] if _m_uf else [msg_e]
                    return _t._fail(
                        msg_e,
                        error_code="obligation_falsification_gate",
                        scope_id=scope_id,
                        step_id=step_id,
                        unresolved_falsifiers=list(_unres),
                        fix_example='{"outcome": "pass", "summary": "verified every falsifier", "resolved_falsifiers": ["<falsifier_id>"]}',
                    )
                raise
            if isinstance(cur_v, dict) and cur_v.get("ok") is False:
                return _bus_error_passthrough(
                    cur_v,
                    scope_id=scope_id,
                    step_id=step_id,
                    default_error="Verdict could not be recorded.",
                    default_next="Check target step state and required verdict fields (summary, evidence/verdict_data), then retry hive_submit.",
                )
            vres = cur_v
            if verdict_val == "PASS" and callable(sup_fn):
                for tid_i, t_row, _ in resolved_rows:
                    if tid_i > 0:
                        t_lane = str((t_row or {}).get("lane_key") or (t_row or {}).get("name") or "")
                        t_cs = str((t_row or {}).get("child_session") or "")
                        if t_lane or t_cs:
                            with contextlib.suppress(Exception):
                                sup_fn(conn, scope_id, t_lane, int(tid_i), child_session=t_cs)
        else:
            for tid_i in all_targets:
                t_row = _t._driver._step_fetch(conn, scope_id, tid_i) or target_step
                t_att = int(packet.get("verify_of_attempt") or (t_row or {}).get("attempt") or 1)
                if step_id != tid_i and int(packet.get("verify_of_step") or 0) != tid_i:
                    with contextlib.suppress(Exception):
                        _t._driver._update_step_packet(
                            conn,
                            scope_id,
                            step_id,
                            {"verify_of_step": int(tid_i), "target_step_id": int(tid_i), "verify_of_attempt": int(t_att)},
                        )
                try:
                    cur_v = _t._bus.verdict_record(
                        conn,
                        scope_id,
                        tid_i,
                        t_att,
                        judge,
                        verdict_val,
                        summary,
                        evidence_refs,
                        **vr_kwargs,
                    )
                except ValueError as exc:
                    msg_e = str(exc)
                    if "cannot judge" in msg_e.lower():
                        return _t._fail(
                            f"Your role '{caller_role or step_role}' cannot issue verdicts; "
                            "report completion via hive_submit(outcome='done', summary=...) or ask @coordinator to assign a 'verifier'."
                        )
                    if "unresolved obligation falsifiers" in msg_e.lower():
                        _unres = getattr(exc, "unresolved_falsifiers", None)
                        if not _unres:
                            _m_uf = re.search(r"unresolved obligation falsifiers[^:]*:\s*(.+)$", msg_e, flags=re.IGNORECASE)
                            _unres = [x.strip() for x in _m_uf.group(1).split(",") if x.strip()] if _m_uf else [msg_e]
                        return _t._fail(
                            msg_e,
                            error_code="obligation_falsification_gate",
                            scope_id=scope_id,
                            step_id=step_id,
                            unresolved_falsifiers=list(_unres),
                            fix_example='{"outcome": "pass", "summary": "verified every falsifier", "resolved_falsifiers": ["<falsifier_id>"]}',
                        )
                    raise
                if isinstance(cur_v, dict) and cur_v.get("ok") is False:
                    return _bus_error_passthrough(
                        cur_v,
                        scope_id=scope_id,
                        step_id=step_id,
                        default_error="Verdict could not be recorded.",
                        default_next="Check target step state and required verdict fields (summary, evidence/verdict_data), then retry hive_submit.",
                    )
                vres = cur_v
                if verdict_val == "PASS" and callable(sup_fn) and tid_i > 0:
                    t_lane = str((t_row or {}).get("lane_key") or (t_row or {}).get("name") or "")
                    t_cs = str((t_row or {}).get("child_session") or "")
                    if t_lane or t_cs:
                        with contextlib.suppress(Exception):
                            sup_fn(conn, scope_id, t_lane, int(tid_i), child_session=t_cs)

        if structured_bundle:
            with contextlib.suppress(Exception):
                v_art_row = conn.execute(
                    "SELECT id, meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'verdict' ORDER BY id DESC LIMIT 1",
                    (scope_id, int(target_step_id)),
                ).fetchone()
                if v_art_row is not None:
                    v_meta = _t._driver._json_loads(v_art_row["meta_json"], {})
                    if isinstance(v_meta, dict):
                        v_meta.update(structured_bundle)
                        _t._driver._db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE artifacts SET meta_json = ? WHERE id = ?",
                                (json.dumps(v_meta, ensure_ascii=False), int(v_art_row["id"])),
                            ),
                        )

        # VER-09: the judge has now voted on this step, so any needs_info loop for it is
        # finished (the question was answered, or the judge moved on without one).
        if int(target_step_id or 0) > 0:
            ni_close_fn = getattr(_t._bus, "needs_info_close", None)
            if callable(ni_close_fn):
                with contextlib.suppress(Exception):
                    ni_close_fn(conn, scope_id, int(target_step_id), verdict=verdict_val)
        # Mark judge step itself done directly without writing a delta artifact
        # (never mark the target builder's step done if judge has no own step row)
        if not judge_without_own_step and (standalone or step_id != target_step_id):
            mark_fn = getattr(_t._bus, "step_mark_done", None)
            if callable(mark_fn):
                mark_fn(conn, scope_id, step_id)
            else:
                _t._driver._db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET status = 'done', ended_ts = COALESCE(ended_ts, ?) "
                        "WHERE scope_id = ? AND step_id = ?",
                        (time.time(), scope_id, int(step_id)),
                    ),
                )
        comp_res: dict[str, Any] | None = None
        if standalone:
            with contextlib.suppress(Exception):
                comp_res = _t._driver.on_step_completed(ctx, conn, scope_id, step_id)
        review_pass = 0
        if verdict_val == "FAIL" and target_step_id:
            with contextlib.suppress(Exception):
                fc_fn = getattr(_t._driver, "_verifier_fail_count", None)
                if callable(fc_fn):
                    review_pass = int(fc_fn(conn, scope_id, int(target_step_id)) or 0)
        convergence_advisory = bool(verdict_val == "FAIL" and review_pass >= 2)
        wake_summary = f"[{verdict_val}] {summary}"
        if convergence_advisory:
            wake_summary += (
                f"\n[Convergence check — review pass #{review_pass}: address only blocking defects; "
                "if remaining items are minor nits, log them in verdict_data.advisories and PASS, "
                "or escalate structural blockers to Primary.]"
            )
        if not (isinstance(comp_res, dict) and comp_res.get("action") == "scope_digest_ready"):
            _wake_coordinator_on_leaf_submit(
                conn,
                scope_id,
                scope_row,
                canon_caller,
                caller_role,
                _t._caller_name(conn, scope_id, session_id),
                step_id,
                wake_summary,
                ctx,
            )
        if not judge_without_own_step:
            _fold_brain_lease(
                conn,
                scope_id,
                step,
                role_profile=str(caller_role or (step_prof.name if step_prof is not None else step_role) or ""),
                reason="done" if verdict_val == "PASS" else "replaced",
                outcome=str(verdict_val or "").lower() or "verdict",
                summary=summary,
            )
        _ver_echo = _cap_verifier_echo(structured_bundle, inline_artifacts, stored_atts)
        return _t._ok(
            scope_id=scope_id,
            step_id=step_id,
            target_step_id=target_step_id,
            verdict=verdict_val,
            **({"review_pass": review_pass, "convergence_advisory": True} if convergence_advisory else {}),
            **({"warnings": submit_warnings[:12]} if submit_warnings else {}),
            **_ver_echo,
            next="End your turn cleanly now unless another task is active.",
        )

    status_map = {"completed": "done", "complete": "done", "ok": "done", "success": "done"}
    status_norm = status_map.get(raw_status, raw_status or "done")
    if status_norm not in ("done", "fail", "failed", "blocked", "needs_info"):
        return _t._fail("outcome must be one of: done, pass, fail, blocked, needs_info")
    if status_norm == "fail":
        status_norm = "failed"
    elif status_norm == "needs_info":
        status_norm = "blocked"
    is_partial_submit = bool(_t._parse_bool(args.get("partial"), False))
    blocker_reason = _t._text(args.get("blocker"), "blocker", limit=500).strip()

    producer = _t._canonical_session(conn, scope_id, session_id) or str(step.get("child_session") or "worker")
    base_attempt = max(1, int(step.get("attempt") or 1))
    attempt_cur = base_attempt

    cwd = ""
    if ctx is not None and hasattr(ctx, "session_cwd"):
        try:
            cwd = str(ctx.session_cwd() or "")
        except Exception:
            cwd = ""
    step_pkt = _t._driver._json_loads(step.get("work_packet_json"), {})
    if not isinstance(step_pkt, dict):
        step_pkt = {}
    # V6: prefer the lane's actual worktree directory when computing git_tree_sha and running
    # auto-oracles (matching auto_harvest_turn_end) so evidence recorded inside the worktree
    # hashes the same tree rather than the unchanged project root.
    wt_member_cwd = None
    with contextlib.suppress(Exception):
        wt_member_cwd = _t._bus.member_row(conn, scope_id, canon_caller or session_id) if (canon_caller or session_id) else None
    wt_path_cwd = str((wt_member_cwd or {}).get("worktree_path") or step_pkt.get("worktree_path") or "").strip()
    if wt_path_cwd and os.path.isdir(wt_path_cwd):
        cwd = wt_path_cwd
    # Wave 29.2: when the session has no live cwd (headless caller), the step's project
    # root is the tree the evidence command actually runs in; never fingerprint the daemon's
    # own launch directory instead.
    if not (cwd and os.path.isdir(cwd)):
        with contextlib.suppress(Exception):
            cwd = str(
                step_pkt.get("project_root") or _t._scope_project_root(conn, scope_id) or ""
            ).strip()
    tree_sha = _t._git_tree_sha(cwd)
    submit_tree_sha = tree_sha
    # Wave 29.2 (Silent Craftsman): auto-infer omitted files from git status / shadow_git.
    if not files_changed and status_norm == "done":
        with contextlib.suppress(Exception):
            files_changed = _infer_changed_files(
                conn, scope_id, step, step_pkt, canon_caller, session_id, ctx
            )
    if status_norm == "done":
        _wk_packet = step_pkt if isinstance(step_pkt, dict) else {}
        _wk_bundle = _precomputed_bundle(args, _wk_packet)
        _wk_bundle_green = _bundle_is_green(_wk_bundle, str(step.get("evidence_cmd") or ""))
        if _wk_bundle_green:
            structured_bundle = _recover_structured_from_bundle(_wk_bundle, structured_bundle)
        contract_errs = _validate_contract_requirements(
            {**args, "files": files_changed or args.get("files")},
            step_pkt,
            structured_payload=structured_bundle,
        )
        if contract_errs:
            return _t._fail(
                "Submission does not satisfy declarative step contract: " + "; ".join(contract_errs),
                error_code="contract_incomplete",
                missing=contract_errs,
                scope_id=scope_id,
                step_id=step_id,
                next="Include the required structured fields (structured_output/verdict_data/checks/artifacts_produced) and resubmit.",
            )
        cit_err = _validate_citation_oracle_claims(conn, scope_id, scope_row, args)
        if cit_err:
            return _t._fail(
                cit_err,
                error_code="citation_oracle_failed",
                scope_id=scope_id,
                step_id=step_id,
                next="Attach valid claims=[{text, source}] anchored to existing artifacts, files, or URLs.",
            )
    step_eff = _t._driver.resolve_effective_write_policy(
        step_prof,
        allowed_paths=step_pkt.get("allowed_paths"),
        read_only=step_pkt.get("read_only"),
    )
    # Wave 28.18 — inline checklist_completed=[...] ticks lease items BEFORE the early-victory gate.
    inline_checklist: dict[str, Any] = {}
    if status_norm == "done" and args.get("checklist_completed") is not None:
        inline_checklist = _apply_checklist_completions(
            conn, scope_id, step_pkt, step_id, step_role, args.get("checklist_completed"), summary
        )
    def _pre_evidence_checklist_ok() -> bool:
        return bool(
            status_norm == "done"
            and not step_is_coord
            and not is_judge_role
            and not caller_is_coord
            and not judge_without_own_step
            and not raw_verdict
        )

    need_cmd = str(step.get("evidence_cmd") or "").strip()
    auto_verified: dict[str, Any] | None = None
    evidence_ok = False
    evidence_recognized = False
    evidence_proof = ""
    if (
        status_norm == "done"
        and not step_is_coord
        and not is_judge_role
        and step_eff.can_write
        and not caller_is_coord
    ):
        ev_rows = conn.execute(
            "SELECT git_tree_sha, meta_json FROM artifacts "
            "WHERE scope_id = ? AND step_id = ? AND attempt = ? AND type = 'evidence' ORDER BY id DESC",
            (scope_id, step_id, attempt_cur),
        ).fetchall()
        _non_code_roles = frozenset(
            {"briefer", "synthesizer", "documenter", "researcher", "auditor", "secretary", "editor", "librarian", "planner", "strategist", "analyst"}
        )
        needs_ev_check = bool(ev_rows or need_cmd or (step_prof.requires_evidence_by_default and files_changed))
        if needs_ev_check and step_prof.name in _non_code_roles:
            if not need_cmd and not step_prof.requires_evidence_by_default:
                # Non-code roles without an explicit acceptance_cmd must not be blocked by brownfield repo baseline exits.
                needs_ev_check = False
            elif stored_atts or evidence_refs:
                needs_ev_check = False
            else:
                art_ok = conn.execute(
                    "SELECT 1 FROM artifacts WHERE scope_id = ? AND step_id = ? AND type != 'evidence' LIMIT 1",
                    (scope_id, step_id),
                ).fetchone()
                if art_ok is not None:
                    needs_ev_check = False
        if needs_ev_check:
            has_valid_ev = False
            if _wk_bundle_green:
                # Pod B's precomputed bundle already ran evidence_cmd at this tree with rc==0:
                # credit it immediately without re-running or rejecting.
                has_valid_ev = True
                evidence_ok = True
                evidence_recognized = True
                _bcmd = str(_wk_bundle.get("builder_test_cmd") or need_cmd or "precomputed verification")
                evidence_proof = f"auto: {_bcmd[:200]} exited 0 on current tree (precomputed bundle)"
                # Persist a current-tree exit-0 evidence row so step_submit's own gate credits it.
                with contextlib.suppress(Exception):
                    _ev_fn = getattr(_t._bus, "evidence_record", None)
                    if callable(_ev_fn):
                        _ev_fn(
                            conn,
                            scope_id,
                            int(step_id),
                            int(attempt_cur),
                            producer,
                            _bcmd,
                            0,
                            git_tree_sha=tree_sha,
                        )
            for er in [] if has_valid_ev else ev_rows:
                meta = _t._driver._json_loads(er["meta_json"], {})
                if meta.get("valid") is False or int(meta.get("returncode", -1)) != 0:
                    continue
                ev_sha = str(er["git_tree_sha"] or "").strip()
                if tree_sha:
                    # Require exact SHA match when session cwd is live (or when no explicit evidence SHA was recorded)
                    if (cwd or not ev_sha) and ev_sha != tree_sha:
                        continue
                if need_cmd and not _t._cmd_satisfies_compat(need_cmd, str(meta.get("command") or "")):
                    continue
                if not cwd and ev_sha:
                    submit_tree_sha = ev_sha
                has_valid_ev = True
                evidence_ok = True
                _cmd_check = getattr(_t._bus, "is_verification_evidence_cmd", None)
                if (
                    not need_cmd
                    and bool(getattr(step_prof, "allow_write_by_default", False))
                    and not bool(getattr(step_prof, "can_judge", False))
                    and callable(_cmd_check)
                ):
                    evidence_recognized = bool(meta.get("auto_run")) or bool(
                        _cmd_check(str(meta.get("command") or ""))
                    )
                else:
                    evidence_recognized = True
                evidence_proof = f"auto: {str(meta.get('command') or need_cmd or 'verification')[:200]} exited 0 on current tree"
                break
            if not has_valid_ev:
                ev_problems: list[str] = []
                for er in ev_rows[:5]:
                    meta = _t._driver._json_loads(er["meta_json"], {})
                    cmd_s = str(meta.get("command") or "").strip()[:160]
                    if meta.get("stale") or meta.get("valid") is False:
                        by_file = str(
                            meta.get("invalidated_by_file")
                            or meta.get("invalidated_by_path")
                            or meta.get("invalidated_by")
                            or ""
                        ).strip()
                        ev_problems.append(
                            f"evidence {cmd_s or '(check)'} went stale after a later edit"
                            + (f" to {by_file}" if by_file else "")
                        )
                    elif int(meta.get("returncode", -1)) != 0:
                        ev_problems.append(f"evidence {cmd_s or '(check)'} exited {meta.get('returncode')}")
                    elif need_cmd and not _t._cmd_satisfies_compat(need_cmd, cmd_s):
                        ev_problems.append(f"evidence {cmd_s or '(check)'} does not match required {need_cmd!r}")
                    elif tree_sha:
                        ev_problems.append(f"evidence {cmd_s or '(check)'} ran on an older working tree")
                if not ev_rows:
                    ev_problems.append("no passing verification run recorded for this attempt")
                # Wave 1.4: instead of bouncing the worker with "run checks first", run the
                # step's evidence_cmd (or the built-in by-extension oracle) inside this call.
                # Exit 0 records tree-SHA-bound evidence and the submission completes; a
                # non-zero exit returns a typed verification_failed with the stderr tail.
                auto_res: dict[str, Any] | None = None
                auto_fn = getattr(_t._bus, "run_step_evidence", None)
                _auto_flag = args.get("auto_verify") if args.get("auto_verify") is not None else args.get("auto_oracle")
                auto_oracle_error = ""
                if callable(auto_fn) and _auto_flag is not False:
                    try:
                        auto_res = auto_fn(
                            conn,
                            scope_id,
                            step,
                            cwd=cwd,
                            producer_session=producer,
                            attempt=attempt_cur,
                            tree_sha=tree_sha,
                            files_changed=files_changed,
                            root=_t._scope_project_root(conn, scope_id),
                        )
                    except Exception as _ao_exc:
                        auto_oracle_error = f"{type(_ao_exc).__name__}: {_ao_exc}"[:240]
                        _t.logger.warning(
                            "run_step_evidence failed for %s#%s: %s",
                            scope_id,
                            step_id,
                            auto_oracle_error,
                        )
                if auto_oracle_error and not ev_problems:
                    ev_problems.append(f"auto-oracle crashed: {auto_oracle_error}")
                elif auto_oracle_error:
                    ev_problems.append(f"auto-oracle error: {auto_oracle_error}")
                if isinstance(auto_res, dict) and auto_res.get("ok"):
                    submit_tree_sha = str(auto_res.get("tree_sha") or submit_tree_sha)
                    auto_verified = {
                        k: auto_res[k]
                        for k in ("oracle_type", "command", "returncode", "artifact_id", "elapsed_ms", "degraded", "already")
                        if auto_res.get(k) is not None
                    }
                    evidence_ok = True
                    evidence_recognized = True
                    evidence_proof = (
                        f"auto: {str(auto_res.get('command') or need_cmd or auto_res.get('oracle_type') or 'verification')[:200]} "
                        "exited 0 on current tree"
                    )
                elif isinstance(auto_res, dict) and auto_res.get("error_code") == "verification_failed":
                    rc_auto = auto_res.get("returncode")
                    detail = next((str(f) for f in (auto_res.get("failures") or []) if str(f).strip()), "")
                    if auto_res.get("no_retry"):
                        headline = "Automatic verification already failed on this exact tree; nothing was re-run"
                    else:
                        headline = "Automatic verification failed"
                    msg = f"{headline} (exit {rc_auto})" + (f": {detail}" if detail else "")
                    # Preserve the pre-29.2 precedence: an unfinished CHECKLIST.json stays the
                    # first thing reported for a premature done submit, even when the evidence
                    # gate would also reject it.
                    if _pre_evidence_checklist_ok():
                        premature_block = _checklist_early_victory_gate(
                            conn, scope_id, step, step_pkt, step_id, step_role, summary, args
                        )
                        if premature_block:
                            return premature_block
                    _note_evidence_rejection(conn, scope_id, step, canon_caller or session_id, attempt_cur)
                    return _t._fail(
                        msg[:1600],
                        error_code="verification_failed",
                        command=str(auto_res.get("command") or "")[:400],
                        returncode=rc_auto,
                        stderr_tail=str(auto_res.get("stderr_tail") or "")[:2000],
                        failures=list(auto_res.get("failures") or [])[:8],
                        oracle={
                            "type": str(auto_res.get("oracle_type") or ""),
                            "label": str(auto_res.get("oracle_label") or ""),
                            "timed_out": bool(auto_res.get("timed_out")),
                        },
                        no_retry=bool(auto_res.get("no_retry")),
                        scope_id=scope_id,
                        step_id=step_id,
                        retryable=False,
                        next=(
                            "The same working tree is not re-checked automatically: fix the reported defect "
                            "(which changes the tree SHA), then call hive_submit(outcome='done') again."
                            if auto_res.get("no_retry")
                            else "Fix the reported defect, then call hive_submit(outcome='done') again — "
                            "verification re-runs on the new tree."
                        ),
                    )
                else:
                    if _pre_evidence_checklist_ok():
                        premature_block = _checklist_early_victory_gate(
                            conn, scope_id, step, step_pkt, step_id, step_role, summary, args
                        )
                        if premature_block:
                            return premature_block
                    _note_evidence_rejection(conn, scope_id, step, canon_caller or session_id, attempt_cur)
                    return _t._fail(
                        f"Run verification checks ({step.get('evidence_cmd') or 'tests/checks'}) after your latest edits "
                        "before calling hive_submit(outcome='done').",
                        reason="; ".join(ev_problems)[:600],
                        next="Re-run the verification command now (exit 0), then call hive_submit again.",
                    )

    # Wave 29.2 (Silent Craftsman): auto-flip unfinished CHECKLIST.json items when an automated
    # oracle/evidence run exited 0 on the current tree — manual explanations are required only
    # when no automated oracle exists.
    checklist_auto: dict[str, Any] = {}
    if (
        status_norm == "done"
        and evidence_ok
        and evidence_recognized
        and not step_is_coord
        and not is_judge_role
        and not caller_is_coord
        and not judge_without_own_step
        and not raw_verdict
    ):
        _explicit_partial = bool(args.get("partial")) or bool(str(args.get("blocker") or "").strip())
        if not _explicit_partial:
            checklist_auto = _auto_flip_checklist(
                conn, scope_id, step_pkt, step_id, step_role, evidence_proof
            )
            if checklist_auto.get("completed") and not (inline_checklist.get("completed") or []):
                inline_checklist = checklist_auto
    if (
        status_norm == "done"
        and not step_is_coord
        and not is_judge_role
        and not caller_is_coord
        and not judge_without_own_step
        and not raw_verdict
    ):
        checklist_block = _checklist_early_victory_gate(
            conn, scope_id, step, step_pkt, step_id, step_role, summary, args,
            green_evidence=bool((evidence_ok and evidence_recognized) or _wk_bundle_green),
        )
        if checklist_block:
            return checklist_block

    enforce_ev_gate = bool(
        status_norm == "done"
        and not step_is_coord
        and not is_judge_role
        and step_eff.can_write
        and not caller_is_coord
    )
    if enforce_ev_gate and callable(getattr(_t._bus, "gate_eval", None)):
        # V5 & V6: fail closed BEFORE _land_worktree_commit or step_submit when VER-03 /
        # evidence gate rejects the tree (e.g. probe-only evidence with no real runner).
        ge_kw: dict[str, Any] = {}
        if _t._BUS_CAPS.has(_t._bus.gate_eval, "expected_tree_sha_override"):
            ge_kw["expected_tree_sha_override"] = submit_tree_sha or None
        if _t._BUS_CAPS.has(_t._bus.gate_eval, "attempt_override"):
            ge_kw["attempt_override"] = attempt_cur
        if _t._BUS_CAPS.has(_t._bus.gate_eval, "status_override"):
            ge_kw["status_override"] = status_norm
        pre_gate = _t._bus.gate_eval(conn, scope_id, step_id, **ge_kw)
        if (
            isinstance(pre_gate, dict)
            and pre_gate.get("evidence_ok") is False
            and pre_gate.get("evidence_declared", True)
        ):
            return _format_evidence_gate_fail(
                conn, scope_id, step, step_id, canon_caller or session_id, attempt_cur, pre_gate
            )

    if (
        status_norm == "done"
        and not raw_verdict
        and not judge_without_own_step
        and not (step_prof.can_judge or caller_is_judge)
    ):
        # PROJ-08 & V6: land the lane commit AFTER evidence validation/auto-oracle succeeds
        # (so committing never invalidates git_tree_sha before verification) and BEFORE
        # step_submit records the step done (so commit failure never marks the step done).
        try:
            merge_q_res = _land_worktree_commit(
                conn, scope_id, step, session_id=session_id, canon_caller=canon_caller
            )
        except _WorktreeCommitError as exc:
            return _t._fail(
                str(exc),
                error_code=exc.error_code,
                scope_id=scope_id,
                step_id=step_id,
                next=exc.next_step,
                **exc.details,
            )

    submit_kwargs: dict[str, Any] = {}
    if _t._BUS_CAPS.has(_t._bus.step_submit, "attempt_override"):
        submit_kwargs["attempt_override"] = attempt_cur
    if _t._BUS_CAPS.has(_t._bus.step_submit, "enforce_evidence_gate"):
        submit_kwargs["enforce_evidence_gate"] = enforce_ev_gate
    stale_owner_res: list[dict[str, Any]] = []

    def _fenced_step_submit() -> dict[str, Any]:
        """Re-check the owner generation and apply the submit in ONE transaction.

        Running both inside the same ``BEGIN IMMEDIATE`` removes the window between the
        optimistic check above and the row writes: a reclaim cannot land in between.
        """
        fresh = _t._driver._step_fetch(conn, scope_id, step_id) or step
        try:
            _assert_owner_generation(
                fresh,
                scope_id=scope_id,
                canon_caller=canon_caller,
                judge_without_own_step=judge_without_own_step,
                raw_session=session_id,
                conn=conn,
            )
        except _StaleOwner as exc:
            stale_owner_res.append({"error": str(exc), **exc.details})
            return {"ok": False, "error": str(exc), "error_code": "stale_owner", "stale_owner": True, **exc.details}
        return _t._bus.step_submit(
            conn,
            scope_id,
            step_id,
            producer,
            status_norm,
            summary,
            files_changed,
            evidence_refs,
            submit_tree_sha,
            **submit_kwargs,
        )

    sres = _t._bus._run_immediate(conn, _fenced_step_submit)
    if stale_owner_res:
        # The optimistic check already returned on a stale owner; this guards the race where
        # the reclaim landed between that check and the transaction.
        with contextlib.suppress(Exception):
            _audit_stale_owner(
                conn,
                scope_id,
                step_id,
                canon_caller,
                _StaleOwner(str(stale_owner_res[0].get("error") or "stale owner")),
                args=args,
            )
    if isinstance(sres, dict) and sres.get("ok") is False:
        if sres.get("error_code") in ("evidence_not_verification", "evidence_gate_failed") and isinstance(
            sres.get("gate"), dict
        ):
            return _format_evidence_gate_fail(
                conn, scope_id, step, step_id, canon_caller or session_id, attempt_cur, sres["gate"]
            )
        return _bus_error_passthrough(
            sres,
            scope_id=scope_id,
            step_id=step_id,
            default_error="Submission rejected by bus.",
            default_next="Check step ownership, status, and required verification evidence, then retry hive_submit.",
        )
    # v0.36.1 (Bug #5A): for non-git/shadow-git workspaces (empty git_tree_sha), stamp a
    # deterministic content_sha256 digest onto the delta artifact's meta_json so close-gate
    # verdicts can match the exact deliverable state without mutating evidence git_tree_sha.
    if (
        status_norm == "done"
        and not submit_tree_sha
        and cwd
        and os.path.isdir(cwd)
        and isinstance(sres, dict)
        and sres.get("ok")
        and int(sres.get("artifact_id") or 0) > 0
    ):
        _w_csha = _compute_content_sha256_digest(cwd, files=files_changed or None)
        if not _w_csha:
            _w_csha = _compute_content_sha256_digest(cwd)
        if _w_csha:
            _art_id_w = int(sres["artifact_id"])
            with contextlib.suppress(Exception):
                def _stamp_delta_csha() -> None:
                    ar = conn.execute(
                        "SELECT meta_json FROM artifacts WHERE id=? AND scope_id=? AND type='delta'",
                        (_art_id_w, scope_id),
                    ).fetchone()
                    if ar is None:
                        return
                    am = _t._driver._json_loads(ar["meta_json"], {})
                    if not isinstance(am, dict):
                        am = {}
                    am["content_sha256"] = _w_csha
                    conn.execute(
                        "UPDATE artifacts SET meta_json=? WHERE id=? AND scope_id=?",
                        (json.dumps(am, ensure_ascii=False), _art_id_w, scope_id),
                    )
                _t._bus._run_immediate(conn, _stamp_delta_csha)
    if status_norm == "done" and structured_bundle:
        with contextlib.suppress(Exception):
            _t._bus.artifact_add(
                conn,
                scope_id,
                producer,
                f"structured-output-{step_id}",
                type_value="report",
                body=json.dumps(structured_bundle, ensure_ascii=False)[:16000],
                meta={"kind": "structured_output", **structured_bundle},
                step_id=step_id,
                attempt=attempt_cur,
            )
    if status_norm == "done" and isinstance(sres, dict):
        gate = sres.get("gate")
        if (
            isinstance(gate, dict)
            and gate.get("evidence_ok") is False
            and gate.get("evidence_declared", True)
            and enforce_ev_gate
        ):
            return _format_evidence_gate_fail(
                conn, scope_id, step, step_id, canon_caller or session_id, attempt_cur, gate
            )

    # Wave 28.18 — inline facts=[...] recorded in the same compound submit call.
    facts_recorded: list[dict[str, Any]] = []
    dropped_facts: list[dict[str, Any]] = []
    downgraded_facts: list[dict[str, Any]] = []
    if status_norm in ("done", "failed", "blocked") and args.get("facts") is not None:
        facts_recorded = _record_inline_facts(
            conn,
            scope_id,
            args.get("facts"),
            producer=producer,
            caller_name=_t._caller_name(conn, scope_id, session_id),
            ctx=ctx,
            dropped_out=dropped_facts,
            downgraded_out=downgraded_facts,
        )
        if dropped_facts:
            submit_warnings.append(
                f"{len(dropped_facts)} inline fact(s) dropped; inspect dropped_facts for details."
            )
        for _df in downgraded_facts[:8]:
            submit_warnings.append(
                f"Inline fact '{_df['key']}' kind '{_df['from']}' was downgraded to 'convention'."
            )

    lease_fold: dict[str, Any] = {}
    if status_norm in ("done", "failed"):
        lease_fold = _fold_brain_lease(
            conn,
            scope_id,
            step,
            role_profile=str(step_role or (step_prof.name if step_prof is not None else "") or ""),
            reason="done" if status_norm == "done" else "replaced",
            outcome=status_norm,
            summary=summary,
        )

    if status_norm == "done":
        rel_member_fn = getattr(_t._bus, "claim_release_for_member", None)
        caller_lbl = _t._caller_name(conn, scope_id, session_id)
        if callable(rel_member_fn):
            with contextlib.suppress(Exception):
                rel_member_fn(
                    conn,
                    scope_id,
                    caller_lbl or str(step.get("lane_key") or ""),
                    session_id=canon_caller or session_id,
                )
            if step_owner and step_owner not in {canon_caller, session_id}:
                with contextlib.suppress(Exception):
                    rel_member_fn(conn, scope_id, str(step.get("lane_key") or ""), session_id=step_owner)
            with contextlib.suppress(Exception):
                rel_member_fn(conn, scope_id, f"step:{step_id}", session_id=f"step:{step_id}")
        elif hasattr(_t._bus, "claim_release_all"):
            for sid_rel in {x for x in (canon_caller, session_id, step_owner, f"step:{step_id}") if x}:
                with contextlib.suppress(Exception):
                    _t._bus.claim_release_all(conn, scope_id, sid_rel)

    handback_files: list[dict[str, Any]] = []
    if status_norm == "done":
        wt_member = _t._bus.member_row(conn, scope_id, canon_caller or session_id) if (canon_caller or session_id) else None
        wt_path = str((wt_member or {}).get("worktree_path") or step_pkt.get("worktree_path") or "").strip()
        proj_root_wt = str(step_pkt.get("project_root") or _t._scope_project_root(conn, scope_id) or "").strip()
        if wt_path and hasattr(_t._driver, "collect_worktree_handback_files"):
            with contextlib.suppress(Exception):
                handback_files = _t._driver.collect_worktree_handback_files(
                    conn,
                    scope_id,
                    step_id,
                    str(step.get("lane_key") or step.get("name") or caller_lbl or f"step-{step_id}"),
                    wt_path,
                    float(step.get("started_ts") or 0.0),
                    project_root=proj_root_wt,
                )

    # Wave 28.18 — inline handoff={to, summary} posted and written in the same compound submit call.
    inline_handoff: dict[str, Any] = {}
    if status_norm in ("done", "failed", "blocked") and args.get("handoff") is not None:
        with contextlib.suppress(Exception):
            inline_handoff = _apply_inline_handoff(
                conn,
                scope_id,
                scope_row,
                args.get("handoff"),
                summary=summary,
                canon_caller=canon_caller,
                session_id=session_id,
                caller_name=_t._caller_name(conn, scope_id, session_id),
                ctx=ctx,
            )

    _t._driver.signal_board_event()
    # FX-DUP (Iter 7): clear pending_wake flags on successful terminal submit so finished lanes
    # never wake again on stale assignment replays.
    if status_norm in ("done", "passed", "failed", "skipped"):
        _pw_sessions = {s for s in (str(step.get("child_session") or "").strip(), str(canon_caller or "").strip(), str(session_id or "").strip()) if s}
        if _pw_sessions:
            with contextlib.suppress(Exception):
                for _pws in _pw_sessions:
                    _t._driver._db_write(
                        conn,
                        lambda _s=_pws: conn.execute(
                            "UPDATE roster SET pending_wake = 0 WHERE scope_id = ? AND child_session = ?",
                            (scope_id, _s),
                        ),
                    )
                    _kv_del = getattr(_t._bus, "runtime_kv_delete", None)
                    if callable(_kv_del):
                        _kv_del(conn, scope_id, f"pending_wake:{_pws}")
                    else:
                        _kv_set = getattr(_t._bus, "runtime_kv_set", None)
                        if callable(_kv_set):
                            _kv_set(conn, scope_id, f"pending_wake:{_pws}", None)
    # Wave 30.1C: a successful submit in this turn already satisfies the pre_verify turn-end
    # gate; mark the session so the hook does not nag the worker into duplicate submits.
    _tel_succ = _hooks_telemetry()
    _mark_succ = getattr(_tel_succ, "note_submit_success_this_turn", None) if _tel_succ is not None else None
    if callable(_mark_succ):
        with contextlib.suppress(Exception):
            _mark_succ(
                str(step.get("child_session") or "").strip(),
                str(canon_caller or "").strip(),
                str(session_id or "").strip(),
            )
    # VER-09: if this builder is resubmitting work a judge asked a question about, hand the
    # answer straight back to that judge and wake it — the loop closes here, not on the board.
    needs_info_reply: dict[str, Any] = {}
    if status_norm == "done" and not is_judge_role:
        pend_fn = getattr(_t._bus, "needs_info_pending", None)
        ans_fn = getattr(_t._bus, "needs_info_answer", None)
        if callable(pend_fn) and callable(ans_fn):
            with contextlib.suppress(Exception):
                pending = pend_fn(conn, scope_id, step_id)
                if pending:
                    ni_ans = ans_fn(
                        conn,
                        scope_id,
                        step_id,
                        answer=summary,
                        answerer_session=canon_caller or session_id,
                        answerer_label=_t._caller_name(conn, scope_id, session_id),
                    )
                    if isinstance(ni_ans, dict) and ni_ans.get("answered"):
                        judge_sess = str(ni_ans.get("judge_session") or "").strip()
                        ni_woke_judge = False
                        if judge_sess:
                            root_id = str(scope_row.get("root_swarm_id") or scope_id)
                            alloc_ticket = getattr(_t._driver, "allocate_wake_ticket", None)
                            wake_ticket = 0
                            if callable(alloc_ticket):
                                with contextlib.suppress(Exception):
                                    wake_ticket = int(alloc_ticket())
                            try:
                                wake_res = _t._driver.notify_owner_or_wake(
                                    conn,
                                    root_id,
                                    scope_id,
                                    judge_sess,
                                    f"@{_t._caller_name(conn, scope_id, session_id)} answered your needs_info "
                                    f"for step #{step_id}: {summary[:1500]}\n"
                                    "Re-inspect the resubmitted tree and submit your verdict.",
                                    ctx=ctx,
                                    ticket=wake_ticket,
                                    step_id=int(step_id),
                                    by_session=canon_caller or session_id,
                                )
                                ni_woke_judge = bool((wake_res or {}).get("ok"))
                            except Exception as exc:
                                _t.logger.debug("needs_info judge wake failed (%s): %s", scope_id, exc)
                        needs_info_reply = {
                            "answered": True,
                            "artifact_id": int(ni_ans.get("artifact_id") or 0),
                            "judge_session": judge_sess,
                            "judge_step_id": int(ni_ans.get("judge_step_id") or 0),
                            "judge_woken": ni_woke_judge,
                            "question": str(ni_ans.get("question") or "")[:800],
                        }
    _wake_coordinator_on_leaf_submit(
        conn,
        scope_id,
        scope_row,
        canon_caller,
        caller_role,
        _t._caller_name(conn, scope_id, session_id),
        step_id,
        f"{status_norm}: {summary}",
        ctx,
    )
    final_status = sres.get("status", status_norm) if isinstance(sres, dict) else status_norm
    msg_fields: dict[str, Any] = {}
    if isinstance(sres, dict):
        if int(sres.get("message_id") or 0) > 0:
            msg_fields["message_id"] = int(sres["message_id"])
        if int(sres.get("board_seq") or 0) > 0:
            msg_fields["board_seq"] = int(sres["board_seq"])
    _compact_fold = None
    if isinstance(lease_fold, dict):
        _compact_fold = {
            k: lease_fold[k]
            for k in ("ok", "deleted", "stateless", "attempt", "outcome")
            if k in lease_fold
        }
    _compact_ck_done = None
    if inline_checklist:
        _raw_ck = list(inline_checklist.get("completed") or [])
        _compact_ck_done = [str(x)[:80] for x in _raw_ck[:8]] if _raw_ck else []
    return _t._ok(
        scope_id=scope_id,
        step_id=step_id,
        status=final_status,
        **msg_fields,
        **({"partial": True} if is_partial_submit else {}),
        **({"blocker": blocker_reason[:240]} if blocker_reason else {}),
        **({"note": coerced_pass_note} if coerced_pass_note else {}),
        **({"auto_verified": auto_verified} if auto_verified else {}),
        **({"attachments": stored_atts} if stored_atts else {}),
        **({"handback_files": handback_files[:16]} if handback_files else {}),
        **({"merge_queue": merge_q_res} if merge_q_res else {}),
        **({"needs_info": needs_info_reply} if needs_info_reply else {}),
        **({"inline_artifacts": inline_artifacts[:8]} if inline_artifacts else {}),
        **({"facts_recorded": facts_recorded[:8]} if facts_recorded else {}),
        **({"dropped_facts": dropped_facts[:8]} if dropped_facts else {}),
        **({"warnings": submit_warnings[:12]} if submit_warnings else {}),
        **({"checklist_completed": _compact_ck_done, "checklist_completed_count": len(inline_checklist.get("completed") or [])} if inline_checklist else {}),
        **({"checklist_skipped": inline_checklist.get("skipped")} if inline_checklist.get("skipped") else {}),
        **({"handoff": inline_handoff} if inline_handoff else {}),
        **({"lease_fold": _compact_fold} if _compact_fold else {}),
        **({"conflict": True, "conflict_files": list(merge_q_res.get("conflict_files") or [])} if (merge_q_res and merge_q_res.get("conflict")) else {}),
        next="End your turn now to wait for review or follow-up updates.",
    )

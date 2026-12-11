"""Swarm tools submodule: scope_lifecycle."""
from __future__ import annotations

import contextlib, json, os, sys, time
from pathlib import Path
from typing import Any

from ._ref import tools_ref as _t

def _cleanup_scope_headless_tabs(scope_id: str) -> None:
    if not scope_id:
        return
    parent_pkg = (__package__ or "").rpartition(".")[0]
    candidates = [
        sys.modules.get(parent_pkg) if parent_pkg else None,
        sys.modules.get("hermes_swarm"),
        sys.modules.get("packages.plugin"),
        sys.modules.get("plugin"),
    ]
    seen: set[int] = set()
    for pkg in candidates:
        if pkg is None or id(pkg) in seen:
            continue
        seen.add(id(pkg))
        fn = getattr(pkg, "cleanup_scope_headless_tabs", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(scope_id)
            return

def _ensure_watchdog_started(ctx: Any) -> None:
    if ctx is None:
        return
    try:
        from .common import _import_parent_sibling
        _watchdog = _import_parent_sibling("watchdog", "watchdog.py", required=True)
        fn = getattr(_watchdog, "ensure_started", None)
        if callable(fn):
            fn(ctx)
    except Exception as exc:
        _t.logger.debug("watchdog.ensure_started skipped: %s", exc)

def _resolve_watchdog_pause_if_owner(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    session_id: str,
) -> None:
    if not session_id:
        return
    canon = _t._canonical_session(conn, scope_id, session_id)
    root_id = str(scope_row.get("root_swarm_id") or scope_id)
    root_scope = _t._bus.scope_get(conn, root_id) if root_id != scope_id else scope_row
    owners = {
        str(scope_row.get("owner_session") or ""),
        str((root_scope or {}).get("owner_session") or ""),
    }
    owners.discard("")
    if canon not in owners and session_id not in owners:
        return
    fn = getattr(_t._bus, "resolve_watchdog_pause", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            fn(conn, scope_id, canon or session_id)
    mute_fn = getattr(_t._bus, "scope_set_watchdog_muted", None)
    if callable(mute_fn):
        with contextlib.suppress(Exception):
            mute_fn(conn, scope_id, False)
    wd_get = getattr(_t._bus, "scope_watchdog_state_get", None)
    wd_set = getattr(_t._bus, "scope_watchdog_state_set", None)
    if callable(wd_get) and callable(wd_set):
        with contextlib.suppress(Exception):
            st_wd = dict(wd_get(conn, scope_id) or {})
            if st_wd.get("muted"):
                st_wd["muted"] = False
                wd_set(conn, scope_id, st_wd)

_VALID_DOMAINS = frozenset({"software", "research", "planning", "design", "writing", "ops"})

_DOMAIN_ALIASES = {"data": "research", "analytics": "research", "experiments": "research", "l10n": "writing", "localization": "writing"}

def _infer_domain_profile(
    goal: str,
    constraints: str,
    acceptance: str,
    explicit_domain: str = "auto",
    ctx: Any = None,
) -> str:
    """Resolve or infer domain preset ('software', 'research', 'planning', 'design', 'writing', 'ops')."""
    dom = (explicit_domain or "").strip().lower()
    dom = _DOMAIN_ALIASES.get(dom, dom)
    if dom in _VALID_DOMAINS:
        return dom
    blob = f"{goal} {constraints} {acceptance}".lower()
    if any(
        k in blob
        for k in (
            "pytest", "npm ", "server", "api", "endpoint", "repo", "typescript", "python",
            "react", "bug", "refactor", "simulator", "frontend", "backend", "e2e", "unit test",
        )
    ):
        return "software"
    for cand, kws in (
        ("research", ("research", "literature", "survey", "citations", "compare sources", "fact-check", "competitive intel", "benchmark", "dataset", "analytics")),
        ("planning", ("roadmap", "milestone", "strategy", "project plan", "timeline", "risk matrix", "prd", "gtm", "pricing")),
        ("design", ("wireframe", "brand", "typography", "illustration", "figma", "visual layout")),
        ("writing", ("article", "essay", "blog post", "press release", "whitepaper", "copywriting", "localization", "translate")),
        ("ops", ("runbook", "incident", "compliance", "audit", "procurement", "checklist")),
    ):
        if any(k in blob for k in kws):
            return cand
    if ctx is not None and hasattr(ctx, "session_cwd"):
        with contextlib.suppress(Exception):
            cwd = str(ctx.session_cwd() or "").strip()
            if cwd and Path(cwd).is_dir():
                for marker in (".git", "package.json", "pyproject.toml", "Cargo.toml", "go.mod", "Makefile"):
                    if (Path(cwd) / marker).exists():
                        return "software"
    return "software"

def _resolve_reopenable_root_scope_id(conn: Any, session_id: str) -> str | None:
    """Return latest non-cancelled closed root scope owned by session_id, if any."""
    sess = str(session_id or "").strip()
    if conn is None or not sess:
        return None
    try:
        row = conn.execute(
            "SELECT scope_id FROM scopes "
            "WHERE owner_session = ? AND parent_scope_id IS NULL "
            "AND state = 'closed' AND lower(COALESCE(closed_by, '')) != 'cancelled' "
            "ORDER BY COALESCE(closed_ts, created_ts) DESC LIMIT 1",
            (sess,),
        ).fetchone()
        return str(row["scope_id"]) if row and row["scope_id"] else None
    except Exception:
        return None

def _reopen_scope_runtime(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    *,
    caller_session: str,
    reason: str = "",
    ctx: Any = None,
) -> dict[str, Any]:
    """Reopen a closed root scope via bus.scope_reopen, clear runtime retire state, and emit desktop event."""
    reopen_fn = getattr(_t._bus, "scope_reopen", None)
    if not callable(reopen_fn):
        return {"ok": False, "error": "scope_reopen unavailable"}
    reopen_res = reopen_fn(conn, scope_id, reopened_by=caller_session, reason=reason)
    if not (isinstance(reopen_res, dict) and reopen_res.get("ok")):
        return reopen_res if isinstance(reopen_res, dict) else {"ok": False, "error": "unable to reopen scope"}
    coord_sess = str(reopen_res.get("coordinator_session") or "").strip()
    coord_name = str(reopen_res.get("coordinator_name") or "coordinator").strip() or "coordinator"
    root_id = str(reopen_res.get("root_swarm_id") or scope.get("root_swarm_id") or scope_id)
    if coord_sess and hasattr(_t._driver, "clear_intentional_cancel"):
        with contextlib.suppress(Exception):
            _t._driver.clear_intentional_cancel(coord_sess, scope_id=scope_id)
    _t._driver.remember_scope_owner(root_id)
    if ctx is not None:
        _ensure_watchdog_started(ctx)
    reopen_owner = _t._partition_owner_for_scope(conn, scope) or str(scope.get("owner_session") or "")
    with contextlib.suppress(Exception):
        _t._driver._publish_lifecycle_event(
            "lifecycle.scope_reopened",
            root_id,
            scope_id,
            caller_session or "owner",
            {"state": "open", "event": "scope_reopened", "reason": str(reason or "")[:240], "coordinator": coord_name},
            root_owner_session=reopen_owner,
        )
    _t._driver.signal_board_event()
    return reopen_res

def _check_scope_id_lineage_conflict(
    explicit_scope_id: str,
    *,
    expected_root_owner: str,
    expected_root_swarm_id: str = "",
) -> str | None:
    """Return a conflict error if explicit_scope_id is already owned by a different root session."""
    sc_id = str(explicit_scope_id or "").strip()
    if not sc_id:
        return None
    lineage_fn = getattr(_t._bus, "lineage_resolve", None)
    if not callable(lineage_fn):
        return None
    _, ov_cur = _t._is_explicit_db_override()
    lin = lineage_fn(scope_id=sc_id, base_db_path=ov_cur)
    if not isinstance(lin, dict):
        return None
    lin_owner = str(lin.get("root_owner_session") or "").strip()
    lin_root = str(lin.get("root_swarm_id") or "").strip()
    if lin_owner and expected_root_owner and lin_owner != expected_root_owner:
        return f"Scope ID {sc_id!r} already belongs to another session."
    if expected_root_swarm_id and lin_root and lin_root != expected_root_swarm_id:
        return f"Scope ID {sc_id!r} already belongs to another session."
    return None

def _all_steps_done_and_verified(conn: Any, scope_id: str) -> bool:
    """True when no open/failed/blocked steps remain and every done writer step has valid exit=0 evidence or PASS verdict."""
    rows = conn.execute(
        "SELECT step_id, status, role_profile, requires_verdict FROM steps WHERE scope_id = ?",
        (scope_id,),
    ).fetchall()
    if not rows:
        return False
    done_rows = []
    for r in rows:
        st = str(r["status"] or "").lower()
        if st in ("pending", "active", "waiting", "failed", "blocked"):
            return False
        if st == "done":
            done_rows.append(dict(r))
    if not done_rows:
        return False
    for dr in done_rows:
        sid = int(dr["step_id"])
        rp = str(dr.get("role_profile") or "").strip().lower()
        prof = _t._driver.resolve_role_profile(rp)
        if _t._driver.is_coordinator_role(rp) or prof.can_judge or not prof.allow_write:
            continue
        has_pass = False
        for vrow in conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'verdict' ORDER BY id DESC LIMIT 10",
            (scope_id, sid),
        ).fetchall():
            if "PASS" in str(_t._driver._json_loads(vrow["meta_json"], {}).get("verdict") or "").upper():
                has_pass = True
                break
        if has_pass:
            continue
        has_ev = False
        for erow in conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'evidence' ORDER BY id DESC LIMIT 10",
            (scope_id, sid),
        ).fetchall():
            meta = _t._driver._json_loads(erow["meta_json"], {})
            if meta.get("valid") is not False and int(meta.get("returncode", -1)) == 0:
                has_ev = True
                break
        if int(dr.get("requires_verdict") or 0) == 1:
            return False
        if not has_ev and prof.requires_evidence_by_default:
            # If the step has a delta artifact without evidence, fail closed unless evidence exists
            has_delta = (
                conn.execute(
                    "SELECT 1 FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'delta' LIMIT 1",
                    (scope_id, sid),
                ).fetchone()
                is not None
            )
            if has_delta:
                return False
    return True

_CLOSE_OPEN_STATUSES = frozenset({"pending", "active", "waiting", "failed", "blocked"})


def _close_blocking_steps(conn: Any, scope_id: str) -> list[dict[str, Any]]:
    """Fail-safe wrapper: reporting must never break a close handler."""
    try:
        return _collect_close_blocking_steps(conn, scope_id)
    except Exception as exc:
        _t.logger.debug("close blocker collection failed for %s: %s", scope_id, exc)
        return []


def _collect_close_blocking_steps(conn: Any, scope_id: str) -> list[dict[str, Any]]:
    """Name every step that keeps a close from being verified, with ids and reasons.

    The bus close gates split this information across two shapes: ``scope_qa_gate`` reports
    done/skipped writers that lack evidence or an independent PASS, while a ``failed`` or
    still-open writer is only counted (never named) by ``scope_verification_summary``. A
    forced close used to report a bare ``verified=false`` for the second class, so an agent
    could not tell which step failed or why. This merges both views into one machine list.
    """
    blockers: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()

    qa_fn = getattr(_t._bus, "scope_qa_gate", None)
    if callable(qa_fn):
        qa_kwargs: dict[str, Any] = {"include_descendants": True} if _t._BUS_CAPS.has(qa_fn, "include_descendants") else {}
        qa_res: dict[str, Any] = {}
        try:
            qa_res = qa_fn(conn, scope_id, **qa_kwargs) or {}
        except Exception as qa_exc:
            _t.logger.debug("scope_qa_gate failed while collecting close blockers: %s", qa_exc)
        for b in (qa_res.get("blocking_steps") if isinstance(qa_res, dict) else None) or []:
            if not isinstance(b, dict):
                continue
            b_scope = str(b.get("scope_id") or scope_id)
            b_sid = int(b.get("step_id") or 0)
            key = (b_scope, b_sid)
            if key in seen:
                continue
            seen.add(key)
            reasons = [str(r) for r in (b.get("reasons") or []) if str(r).strip()]
            blockers.append(
                {
                    "scope_id": b_scope,
                    "step_id": b_sid,
                    "name": str(b.get("name") or f"step-{b_sid}"),
                    "attempt": int(b.get("attempt") or 1),
                    "status": "skipped" if b.get("skipped_writer") else "done",
                    "skipped_writer": bool(b.get("skipped_writer")),
                    "reasons": reasons or ["unverified writer step"],
                }
            )

    list_fn = getattr(_t._bus, "step_list", None)
    rows: list[dict[str, Any]] = []
    if callable(list_fn):
        try:
            rows = [dict(r) for r in (list_fn(conn, scope_id) or [])]
        except Exception as list_exc:
            _t.logger.debug("step_list failed while collecting close blockers: %s", list_exc)
    for st in rows:
        status = str(st.get("status") or "pending").strip().lower()
        if status not in _CLOSE_OPEN_STATUSES:
            continue
        # Only writer lanes are verification blockers here: a coordinator/lead lane still open at
        # close time is bookkeeping the close itself resolves, and a judge lane verifies others.
        role_raw = str(st.get("role_profile") or "").strip().lower()
        try:
            prof = _t._driver.resolve_role_profile(role_raw)
        except Exception:
            continue
        if _t._driver.is_coordinator_role(role_raw) or prof.can_judge or not prof.allow_write:
            continue
        sid_i = int(st.get("step_id") or 0)
        key = (scope_id, sid_i)
        if key in seen:
            continue
        seen.add(key)
        attempt = max(1, int(st.get("attempt") or 1))
        reasons: list[str] = []
        gate_fn = getattr(_t._bus, "gate_eval", None)
        if callable(gate_fn):
            try:
                ev = gate_fn(conn, scope_id, sid_i) or {}
            except Exception:
                ev = {}
            if str(ev.get("reason") or "").strip():
                reasons.append(str(ev["reason"]))
        verdict_fn = getattr(_t._bus, "_step_latest_judge_verdict", None)
        if callable(verdict_fn):
            try:
                verdict = verdict_fn(conn, scope_id, st)
            except Exception:
                verdict = None
            if isinstance(verdict, tuple) and verdict and str(verdict[0]).upper() == "FAIL":
                reasons.append(f"latest independent verdict for attempt {attempt} is FAIL")
        if not reasons:
            reasons.append(f"step status is {status} (non-terminal)")
        blockers.append(
            {
                "scope_id": scope_id,
                "step_id": sid_i,
                "name": str(st.get("name") or st.get("lane_key") or f"step-{sid_i}"),
                "attempt": attempt,
                "status": status,
                "skipped_writer": False,
                "reasons": reasons,
            }
        )
    return blockers


def _settled_non_coord_targets(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Return (retirable_names, skipped_info) for non-coordinator settled teammates in scope_id."""
    scope_own = str((scope_row or {}).get("owner_session") or "")
    steps = _t._driver._steps_in_scope(conn, scope_id)
    by_sess: dict[str, list[dict[str, Any]]] = {}
    by_lane: dict[str, list[dict[str, Any]]] = {}
    for st in steps:
        cs = str(st.get("child_session") or "").strip()
        lk = str(st.get("lane_key") or st.get("name") or "").strip().lower()
        if cs:
            by_sess.setdefault(cs, []).append(st)
        if lk:
            by_lane.setdefault(lk, []).append(st)
    ready_names: list[str] = []
    skipped: list[dict[str, Any]] = []
    terminal_sts = {"done", "skipped", "cancelled"}
    for r in _t._bus.roster_list(conn, scope_id):
        cs = str(r.get("child_session") or "").strip()
        rname = str(r.get("role_name") or "").strip()
        rprof = str(r.get("role_profile") or "").strip().lower()
        rstate = str(r.get("state") or "").strip().lower()
        if not cs or rstate == "retired":
            continue
        if cs == scope_own or _t._driver.is_coordinator_role(rprof):
            continue
        if rstate in ("active", "spawning"):
            skipped.append({"target": rname or cs, "reason": f"member is {rstate}"})
            continue
        owned = by_sess.get(cs) or (by_lane.get(rname.lower(), []) if rname else [])
        if not owned:
            continue
        open_owned = [st for st in owned if str(st.get("status") or "").lower() not in terminal_sts]
        if open_owned:
            skipped.append({"target": rname or cs, "reason": "has non-terminal steps"})
            continue
        ready_names.append(rname or cs)
    return ready_names, skipped

def _has_dag_cycle(conn: Any, scope_id: str, target_step_id: int, new_dep_ids: list[int]) -> bool:
    """Return True if assigning `new_dep_ids` as prerequisites of `target_step_id` introduces a DAG cycle."""
    if not new_dep_ids or target_step_id <= 0 or conn is None or not scope_id:
        return False
    clean_deps = [int(d) for d in new_dep_ids if int(d or 0) > 0]
    if target_step_id in clean_deps:
        return True
    adj: dict[int, list[int]] = {}
    with contextlib.suppress(Exception):
        for r in conn.execute("SELECT step_id, depends_on_json FROM steps WHERE scope_id = ?", (scope_id,)).fetchall():
            sid_i = int(r["step_id"] or 0)
            expr = _t._driver._load_depends_on_expr(r["depends_on_json"])
            adj[sid_i] = list(_t._driver._dep_step_ids(expr))
    seen: set[int] = set()
    stack = list(clean_deps)
    while stack:
        cur = stack.pop()
        if cur == target_step_id:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        for nxt in adj.get(cur, ()):
            if nxt not in seen:
                stack.append(nxt)
    return False

def _handback_scope_worktrees(conn: Any, target_sid: str) -> None:
    """Persist modified files from member worktrees into swarm handback storage before teardown."""
    if conn is None or not target_sid or not hasattr(_t._driver, "collect_worktree_handback_files"):
        return
    wt_proj = _t._scope_project_root(conn, target_sid)
    with contextlib.suppress(Exception):
        rows = conn.execute(
            "SELECT role_name, child_session, worktree_path, started_ts FROM roster "
            "WHERE scope_id = ? AND COALESCE(worktree_path, '') != ''",
            (target_sid,),
        ).fetchall()
        for r in rows:
            wt_p = str(r["worktree_path"] or "").strip()
            if not wt_p:
                continue
            cs = str(r["child_session"] or "").strip()
            lbl = str(r["role_name"] or cs or target_sid).strip()
            step_row = conn.execute(
                "SELECT step_id, started_ts FROM steps WHERE scope_id = ? AND child_session = ? ORDER BY step_id DESC LIMIT 1",
                (target_sid, cs),
            ).fetchone()
            sid_i = int(step_row["step_id"]) if step_row is not None else 0
            since_ts = float((step_row["started_ts"] if step_row is not None else None) or r["started_ts"] or 0.0)
            with contextlib.suppress(Exception):
                _t._driver.collect_worktree_handback_files(
                    conn,
                    target_sid,
                    sid_i,
                    lbl,
                    wt_p,
                    since_ts,
                    project_root=wt_proj,
                )

def _scope_action_retire_cancel(tctx: _ToolCtx, action: str, scope_id: str, *, session_id: str = "", **kwargs: Any) -> str:
    args, conn, db_file, ctx = tctx.args, tctx.conn, tctx.db_file, tctx.ctx
    raw_target = _t._text(args.get("target") or args.get("member"), "target").strip()
    raw_targets = _t._str_list(args.get("targets"))
    target_clean = raw_target.lstrip("@").strip().lower()
    is_all_settled = action == "retire" and target_clean == "all_settled" and not raw_targets
    is_scope_cancel = action == "cancel" and (not target_clean or target_clean in ("*", "scope", "all"))
    if action == "retire" and not raw_target and not raw_targets:
        return _t._fail("target (@name or 'all_settled') or targets=[...] is required for action='retire'")
    scope_row = _t._bus.scope_get(conn, scope_id) or {}
    canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
    if session_id:
        caller_member = _t._bus.member_row(conn, scope_id, canon_caller)
        caller_role = str((caller_member or {}).get("role_profile") or "").strip().lower()
        is_owner_coord = bool(
            canon_caller == str(scope_row.get("owner_session") or "")
            or session_id == str(scope_row.get("owner_session") or "")
            or _t._driver.is_coordinator_role(caller_role)
        )
        if not is_owner_coord:
            return _t._fail(f"only the scope owner or coordinator may {action} teammates")
    reason = _t._text(args.get("summary") or args.get("message") or args.get("reason"), "summary", limit=8000).strip() or "cancelled"
    ctx = kwargs.get("ctx") or _t.get_ctx()
    if action == "retire" and (is_all_settled or bool(raw_targets)):
        batch_list: list[str] = []
        skipped_batch: list[dict[str, Any]] = []
        if is_all_settled:
            batch_list, skipped_batch = _settled_non_coord_targets(conn, scope_id, scope_row)
        else:
            combined = [*raw_targets]
            if raw_target and raw_target not in combined and target_clean != "all_settled":
                combined.insert(0, raw_target)
            seen_t: set[str] = set()
            for item in combined:
                k = item.lstrip("@").strip().lower()
                if k and k not in seen_t:
                    seen_t.add(k)
                    batch_list.append(item)
        retired_ok: list[str] = []
        already_ret: list[str] = []
        batch_errs: list[dict[str, Any]] = []
        for t_item in batch_list:
            r_sub = _t._driver.wake_member(
                ctx,
                conn,
                scope_id,
                t_item,
                "retire",
                message=reason,
                by_session=session_id,
            )
            lbl = t_item.lstrip("@").strip()
            if isinstance(r_sub, dict) and r_sub.get("ok"):
                retired_ok.append(str(r_sub.get("target") or lbl))
            elif isinstance(r_sub, dict) and "retired" in str(r_sub.get("error") or "").lower():
                already_ret.append(lbl)
            else:
                batch_errs.append({"target": lbl, "error": str((r_sub or {}).get("error") or "retire failed")})
        if retired_ok:
            _t._driver.signal_board_event()
        return _t._ok(
            scope_id=scope_id,
            action="retire",
            **({"target": "all_settled"} if is_all_settled else {}),
            retired=retired_ok,
            count=len(retired_ok),
            **({"already_retired": already_ret} if already_ret else {}),
            **({"skipped": skipped_batch} if skipped_batch else {}),
            **({"errors": batch_errs} if batch_errs else {}),
        )
    if is_scope_cancel:
        cancel_fn = getattr(_t._bus, "scope_cancel", None)
        c_res: dict[str, Any] = {}
        if callable(cancel_fn):
            c_res = dict(cancel_fn(conn, scope_id, reason=reason) or {})
        else:
            c_res = dict(_t._bus.scope_close(conn, scope_id, canon_caller or session_id or "owner", summary=reason, force=True) or {})
            mute_fn = getattr(_t._bus, "scope_set_watchdog_muted", None)
            if callable(mute_fn):
                with contextlib.suppress(Exception):
                    mute_fn(conn, scope_id, True)
        affected_scopes = list(c_res.get("scope_ids") or [scope_id])
        affected_sids = list(c_res.get("session_ids") or [])
        excl_callers = {s for s in (canon_caller, session_id) if s}
        silence_res = _t._driver._silence_scope_runtime(
            scope_id,
            conn=conn,
            session_ids=affected_sids,
            scope_ids=affected_scopes,
            exclude_session=canon_caller or session_id,
            exclude_sessions=excl_callers,
        )
        for csid in affected_scopes:
            _cleanup_scope_headless_tabs(csid)
            if hasattr(_t._driver, "cleanup_scope_worktrees"):
                wt_proj = _t._scope_project_root(conn, csid)
                if wt_proj:
                    with contextlib.suppress(Exception):
                        _t._driver.cleanup_scope_worktrees(wt_proj, _t._bus_root_for_conn(conn), csid)
            with contextlib.suppress(Exception):
                _t._driver._db_write(
                    conn,
                    lambda _csid=csid: conn.execute(
                        "UPDATE roster SET worktree_path = '' WHERE scope_id = ? AND COALESCE(worktree_path, '') != ''",
                        (_csid,),
                    ),
                )
        root_id = str(scope_row.get("root_swarm_id") or scope_id)
        cancel_owner = _t._partition_owner_for_scope(conn, scope_row) or str(scope_row.get("owner_session") or "")
        with contextlib.suppress(Exception):
            _t._driver._publish_lifecycle_event(
                "lifecycle.scope_cancel",
                root_id,
                scope_id,
                canon_caller or session_id or "owner",
                {"reason": reason, **silence_res},
                root_owner_session=cancel_owner,
            )
        _t._driver.signal_board_event()
        if not _t._is_explicit_db_override()[0] and db_file is not None:
            tctx.checkpoint_db = tctx.db_file
        return _t._ok(
            scope_id=scope_id,
            action="cancel",
            cancelled=True,
            silenced=True,
            runners_cancelled=int(silence_res.get("runners_cancelled") or 0),
            timers_cancelled=int(silence_res.get("timers_cancelled") or 0),
        )
    res = _t._driver.wake_member(
        ctx,
        conn,
        scope_id,
        raw_target,
        action,
        message=reason,
        by_session=session_id,
    )
    if isinstance(res, dict) and res.get("ok"):
        _t._driver.signal_board_event()
    return json.dumps(res)

def _scope_action_close(tctx: _ToolCtx, scope_id: str, *, session_id: str = "", **kwargs: Any) -> str:
    args, conn, db_file, ctx = tctx.args, tctx.conn, tctx.db_file, tctx.ctx
    scope = _t._bus.scope_get(conn, scope_id)
    if not scope:
        return _t._fail(f"scope {scope_id!r} not found")
    summary = _t._text(args.get("summary"), "summary", limit=16000).strip()
    force = bool(_t._parse_bool(args.get("force"), False))
    ctx = kwargs.get("ctx") or _t.get_ctx()
    canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
    caller_member = _t._bus.member_row(conn, scope_id, canon_caller) if canon_caller else None
    caller_is_coord = bool(
        caller_member
        and str(caller_member.get("state") or "") != "retired"
        and _t._driver.is_coordinator_role(caller_member.get("role_profile"))
    )
    if session_id:
        scope_owner = str(scope.get("owner_session") or "")
        is_direct_owner = bool(scope_owner and (canon_caller == scope_owner or session_id == scope_owner))
        is_ancestor_owner = False
        if not is_direct_owner and scope.get("parent_scope_id") and force:
            cur_pid = str(scope.get("parent_scope_id") or "")
            seen_p: set[str] = set()
            while cur_pid and cur_pid not in seen_p:
                seen_p.add(cur_pid)
                psc = _t._bus.scope_get(conn, cur_pid)
                if not psc:
                    break
                p_own = str(psc.get("owner_session") or "")
                if p_own and (canon_caller == p_own or session_id == p_own):
                    is_ancestor_owner = True
                    break
                cur_pid = str(psc.get("parent_scope_id") or "")
        if not (is_direct_owner or is_ancestor_owner or caller_is_coord):
            return _t._fail(
                "Only the swarm owner or coordinator may close this swarm; call hive_submit(outcome='done') instead."
            )

    if not force:
        unsub_fn = getattr(_t._bus, "scope_active_unsubmitted_with_work", None)
        if callable(unsub_fn):
            active_work = unsub_fn(conn, scope_id)
            if active_work:
                def _fmt_unsub(w: dict[str, Any]) -> str:
                    arts = [
                        (str(a.get("name") or a.get("type") or a.get("id") or "") if isinstance(a, dict) else str(a))
                        for a in (w.get("artifacts") or [])
                    ]
                    art_txt = ", ".join(x for x in arts if x)[:80] or "artifact"
                    lbl = str(w.get("member_name") or w.get("lane_key") or w.get("step_id") or "").lstrip("@")
                    return f"@{lbl} (step #{w.get('step_id')}: {art_txt})"

                labels = ", ".join(_fmt_unsub(w) for w in active_work[:8])
                return _t._fail(
                    f"Active teammates have unsubmitted work/artifacts in {scope_id!r}: {labels}. "
                    "Wait for them to call hive_submit or nudge via hive_post (use force=True only to discard).",
                    error_code="active_unsubmitted_work",
                    scope_id=scope_id,
                    active_work=active_work,
                )
    if not force:
        qa_fn = getattr(_t._bus, "scope_qa_gate", None)
        if callable(qa_fn):
            qa_kwargs: dict[str, Any] = {"include_descendants": True} if _t._BUS_CAPS.has(qa_fn, "include_descendants") else {}
            qa_res: dict[str, Any] = {}
            try:
                qa_res = qa_fn(conn, scope_id, **qa_kwargs) or {}
            except Exception as qa_exc:
                _t.logger.warning("scope_qa_gate failed for %s: %s", scope_id, qa_exc)
            blockers = list(qa_res.get("blocking_steps") or []) if isinstance(qa_res, dict) else []
            if isinstance(qa_res, dict) and qa_res.get("ok") is False:
                named = _close_blocking_steps(conn, scope_id) or blockers
                labels = ", ".join(
                    f"#{b.get('step_id')} @{b.get('name')} in {b.get('scope_id')} ({'; '.join(b.get('reasons') or [])})"
                    for b in named[:8]
                )
                return _t._fail(
                    "Independent verification required before closing: every done writer step with a delta needs "
                    f"its own exit=0 evidence or a PASS verdict from a non-self judge. Unverified steps: {labels or scope_id}. "
                    "Spawn an independent verifier/breaker/critic lane (or converge a hive_review in that same scope) and "
                    "record a PASS verdict per step before calling hive_scope(action='close').",
                    error_code="verification_gate",
                    scope_id=scope_id,
                    blocking_steps=named,
                    next="Call hive_submit(outcome='pass', target='@lane') from a verifier lane, or fix and re-run checks.",
                )
    if not force:
        vsum_fn = getattr(_t._bus, "scope_verification_summary", None)
        if callable(vsum_fn):
            vsum_kw: dict[str, Any] = {"include_descendants": True} if _t._BUS_CAPS.has(vsum_fn, "include_descendants") else {}
            vsum = vsum_fn(conn, scope_id, **vsum_kw)
            if (
                isinstance(vsum, dict)
                and vsum.get("has_writer_steps")
                and not (vsum.get("has_judge_pass") or vsum.get("has_converged_review"))
            ):
                return _t._fail(
                    "Independent verification required before closing: spawn an independent verifier/breaker/critic lane "
                    "(or converge a hive_review) and record a PASS verdict before calling hive_scope(action='close').",
                    error_code="verification_gate",
                    scope_id=scope_id,
                    writer_steps=list(vsum.get("writer_steps") or []),
                    blocking_steps=_close_blocking_steps(conn, scope_id),
                    next="Call hive_submit(outcome='pass', target='@lane') from a verifier lane.",
                )

    stored_atts = _t._ingest_attachments(
        conn,
        scope,
        scope_id,
        args.get("attachments"),
        producer_session=canon_caller or session_id or "owner",
        step_id=0,
        attempt=1,
        ctx=ctx,
    )

    # When @coordinator closes cleanly after all non-coordinator tasks are terminal, mark its own step done first
    if caller_is_coord:
        coord_steps = conn.execute(
            "SELECT step_id, child_session, role_profile, status FROM steps WHERE scope_id = ?",
            (scope_id,),
        ).fetchall()
        non_coord_open = any(
            not _t._driver.is_coordinator_role(r["role_profile"])
            and str(r["status"] or "").lower() not in ("done", "passed", "skipped", "cancelled")
            for r in coord_steps
        )
        if not non_coord_open:
            coord_ids = {s for s in (canon_caller, session_id) if s}
            for cs_row in coord_steps:
                if (
                    _t._driver.is_coordinator_role(cs_row["role_profile"])
                    and str(cs_row["child_session"] or "") in coord_ids
                    and str(cs_row["status"] or "").lower() in ("pending", "active", "waiting")
                ):
                    _t._driver._mark_step_terminal(conn, scope_id, int(cs_row["step_id"]), "done")

    # Snapshot what a forced close is about to discard *before* scope_mark_closing/scope_close
    # flip failed/open steps to 'skipped'. A forced close must name the blocking steps, not only
    # the skipped writers that happen to carry a delta.
    close_blockers = _close_blocking_steps(conn, scope_id)

    mark_fn = getattr(_t._bus, "scope_mark_closing", None)
    reopen_fn = getattr(_t._bus, "scope_reopen_from_closing", None)
    eff_force = force
    mark_res: dict[str, Any] = {}
    if callable(mark_fn):
        mark_res = mark_fn(conn, scope_id, force=eff_force)
        if isinstance(mark_res, dict) and mark_res.get("ok") is False:
            if not eff_force and not mark_res.get("open") and _all_steps_done_and_verified(conn, scope_id):
                eff_force = True
                mark_res = mark_fn(conn, scope_id, force=True)
            if isinstance(mark_res, dict) and mark_res.get("ok") is False:
                return json.dumps({**mark_res, "scope_id": scope_id})
    descendants = list(mark_res.get("descendants") or []) if isinstance(mark_res, dict) else []
    excl_callers = {s for s in (canon_caller, session_id) if s}
    for target_sid in [*descendants, scope_id]:
        _t._driver.cancel_scope_runners(
            target_sid,
            reason="scope_closed",
            mark_intentional="park_close",
            drain_s=1.5,
            exclude_session=canon_caller or session_id,
            exclude_sessions=excl_callers,
        )

    def _rollback_closing(target_list: list[str]) -> None:
        for r_sid in target_list:
            try:
                if callable(reopen_fn):
                    reopen_fn(conn, r_sid)
                else:
                    _t._driver._reopen_closing_scope(conn, r_sid)
            except Exception as rb_exc:
                _t.logger.warning("scope_reopen_from_closing failed for %s: %s", r_sid, rb_exc)

    # GIT-07: land verified lane branches with native git merge BEFORE closing. A conflicted or
    # unlanded integration must never produce a verified close — the scope stays open and the
    # conflict is reported with conflict_files so the operator/coordinator can resolve it.
    integration: dict[str, Any] = {}
    integration_fail: dict[str, Any] | None = None
    if hasattr(_t._driver, "integrate_scope_worktrees"):
        for target_sid in [*descendants, scope_id]:
            _sc_t = _t._bus.scope_get(conn, target_sid) or {}
            if str(_sc_t.get("closed_by") or "").strip().lower() == "cancelled" or str(_sc_t.get("state") or "").lower() == "cancelled":
                continue
            wt_proj_t = _t._scope_project_root(conn, target_sid)
            if not wt_proj_t:
                continue
            try:
                ires = _t._driver.integrate_scope_worktrees(
                    conn,
                    target_sid,
                    bus_root=_t._bus_root_for_conn(conn),
                    project_root=wt_proj_t,
                )
            except Exception as int_exc:
                ires = {"ok": False, "error": f"integration failed: {int_exc}", "error_code": "integration_error"}
            if not isinstance(ires, dict):
                continue
            integration[target_sid] = ires
            if ires.get("ok") is False and integration_fail is None:
                integration_fail = {"scope_id": target_sid, **ires}
    if integration_fail is not None and not eff_force:
        _rollback_closing([scope_id, *descendants])
        int_err = str(
            integration_fail.get("apply_error")
            or integration_fail.get("error")
            or "lane branches did not land on the project root"
        )
        return json.dumps(
            {
                "ok": False,
                "scope_id": scope_id,
                "closed": False,
                "verified": False,
                "error": f"Integration blocked close of {integration_fail.get('scope_id')!r}: {int_err}",
                "error_code": integration_fail.get("error_code") or "integration_conflict",
                "integration": integration,
                "needs_refinery": bool(integration_fail.get("needs_refinery")),
                "conflicts": integration_fail.get("conflicts") or [],
                "conflict_files": integration_fail.get("conflict_files") or [],
                "unlanded": integration_fail.get("unlanded") or [],
                "next": (
                    "Resolve the conflict on the integrate branch with normal git (or land the lane branch "
                    "directly), call hive_scope(action='integrate') to confirm, then close again."
                ),
            }
        )

    for child_sid in descendants:
        try:
            cres = _t._bus.scope_close(
                conn,
                child_sid,
                canon_caller or session_id or "owner",
                summary=summary or f"Closed with parent scope {scope_id}",
                force=eff_force,
            )
            if isinstance(cres, dict) and cres.get("ok") is False:
                _t.logger.warning("child scope_close failed for %s: %s", child_sid, cres)
                _rollback_closing([scope_id, *descendants])
                return json.dumps({**cres, "scope_id": child_sid})
        except Exception as child_exc:
            _t.logger.warning("child scope_close exception for %s: %s", child_sid, child_exc)
            _rollback_closing([scope_id, *descendants])
            return _t._fail(f"child scope_close failed for {child_sid}: {child_exc}")
    close_kwargs: dict[str, Any] = {"summary": summary, "force": eff_force}
    if _t._BUS_CAPS.has(_t._bus.scope_close, "pre_force_verified"):
        close_kwargs["pre_force_verified"] = True if eff_force else mark_res.get("pre_force_verified")
    try:
        res = _t._bus.scope_close(conn, scope_id, canon_caller or session_id or "owner", **close_kwargs)
    except Exception:
        _rollback_closing([scope_id, *descendants])
        raise
    if isinstance(res, dict) and res.get("ok") is False:
        if not eff_force and not res.get("open") and _all_steps_done_and_verified(conn, scope_id):
            close_kwargs["force"] = True
            if "pre_force_verified" in close_kwargs:
                close_kwargs["pre_force_verified"] = True
            res = _t._bus.scope_close(conn, scope_id, canon_caller or session_id or "owner", **close_kwargs)
        if isinstance(res, dict) and res.get("ok") is False:
            _rollback_closing([scope_id, *descendants])
            return json.dumps({**res, "scope_id": scope_id})
    for closed_sid in [*descendants, scope_id]:
        _cleanup_scope_headless_tabs(closed_sid)
        _handback_scope_worktrees(conn, closed_sid)
        # Integration already ran (pre-close). Never re-run it here with a suppressed result.
        if hasattr(_t._driver, "cleanup_scope_worktrees"):
            wt_proj = _t._scope_project_root(conn, closed_sid)
            if wt_proj:
                with contextlib.suppress(Exception):
                    _t._driver.cleanup_scope_worktrees(wt_proj, _t._bus_root_for_conn(conn), closed_sid)
        with contextlib.suppress(Exception):
            _t._driver._db_write(
                conn,
                lambda _csid=closed_sid: conn.execute(
                    "UPDATE roster SET worktree_path = '' WHERE scope_id = ? AND COALESCE(worktree_path, '') != ''",
                    (_csid,),
                ),
            )
    if _t._playbooks is not None and hasattr(_t._driver, "_runtime_cfg_flag") and _t._driver._runtime_cfg_flag(ctx, "playbooks_opt_in", False):
        with contextlib.suppress(Exception):
            pb_res_fn = getattr(_t._playbooks, "resolve_playbooks_db_path", None)
            bus_root_canon = _t._canonical_bus_root_for_conn(conn)
            pb_db = str(pb_res_fn(bus_root_canon)) if callable(pb_res_fn) else os.path.join(str(bus_root_canon), "playbooks.db")
            rec_fn = getattr(_t._playbooks, "record_candidate_rule", None)
            san_fn = getattr(_t._playbooks, "sanitize_playbook_guidance", None)
            if pb_db and callable(rec_fn):
                dom_pb = str(scope.get("domain_pack") or scope.get("domain_profile") or "general").strip()
                fail_rows = conn.execute(
                    "SELECT name, role_profile, attempt FROM steps WHERE scope_id = ? AND attempt >= 2 LIMIT 5",
                    (scope_id,),
                ).fetchall()
                for fr in fail_rows:
                    raw_g = f"Lane {fr['name']} ({fr['role_profile']}) retried {fr['attempt']}x; split scope or run checks earlier."
                    if callable(san_fn):
                        san_out = san_fn(raw_g)
                        if isinstance(san_out, tuple) and len(san_out) == 2:
                            ok_g, clean_g = bool(san_out[0]), str(san_out[1] or "").strip()
                        else:
                            ok_g, clean_g = bool(san_out), str(san_out or "").strip()
                    else:
                        ok_g, clean_g = True, raw_g
                    if ok_g and clean_g:
                        rec_fn(pb_db, dom_pb, trigger_pattern=f"retry:{fr['role_profile']}", guidance=clean_g)
    _t._driver._silence_scope_runtime(
        scope_id,
        conn=conn,
        scope_ids=[*descendants, scope_id],
        exclude_session=canon_caller or session_id,
        exclude_sessions=excl_callers,
    )

    # Preserve dormant/standby state set by bus.scope_close; only fallback non-dormant open states if needed.
    with contextlib.suppress(Exception):
        fallback_state = (
            "retired"
            if str((res or {}).get("closed_by") or "").strip().lower() == "cancelled"
            else str(getattr(_t._bus, "STATE_DORMANT", "dormant") or "dormant")
        )
        _t._driver._db_write(
            conn,
            lambda: conn.execute(
                "UPDATE roster SET state = ?, stopped_ts = COALESCE(stopped_ts, ?) "
                "WHERE scope_id = ? AND state NOT IN ('retired', 'dormant', 'standby')",
                (fallback_state, time.time(), scope_id),
            ),
        )

    root_id = str(scope.get("root_swarm_id") or scope_id)
    root_scope = _t._bus.scope_get(conn, root_id) if root_id != scope_id else scope
    root_owner = str((root_scope or scope).get("owner_session") or "")
    is_verified = bool((res or {}).get("verified", not force)) if isinstance(res, dict) else (not force)
    sid_integration = integration.get(scope_id) or {}
    integration_unlanded = bool(integration_fail)
    if integration_unlanded:
        # A forced close may proceed, but it can never be reported as verified when lane work
        # (or the integrate branch) did not land on the project root.
        is_verified = False
    rollup_res: dict[str, Any] | None = None

    # Child scope rollup -> unblock parent tasks and wake parent @coordinator/@lead first (never bypass to Primary!)
    if scope.get("parent_scope_id"):
        rollup_fn = getattr(_t._bus, "scope_rollup_to_parent", None)
        if callable(rollup_fn):
            with contextlib.suppress(Exception):
                r_info = rollup_fn(conn, scope_id, summary=summary, verified=is_verified)
                if isinstance(r_info, dict) and r_info.get("rolled_up") and r_info.get("parent_scope_id"):
                    rollup_res = r_info
                    p_sid = str(r_info["parent_scope_id"])
                    p_sc = _t._bus.scope_get(conn, p_sid) or {}
                    for nr_id in (r_info.get("newly_ready_steps") or []):
                        nr_row = _t._driver._step_fetch(conn, p_sid, int(nr_id)) or {}
                        nr_pkt = _t._driver._json_loads(nr_row.get("work_packet_json"), {})
                        if nr_pkt.get("auto_spawn_on_ready") and ctx is not None:
                            _t._driver.spawn_step(ctx, conn, p_sid, int(nr_id))
                    p_coord = _t._latest_scope_coordinator(conn, p_sid)
                    rollup_target = ""
                    rollup_audience = "coordinator"
                    if p_coord is not None and str(p_coord.get("child_session") or "").strip():
                        rollup_target = str(p_coord["child_session"]).strip()
                        rollup_audience = "coordinator"
                    elif p_sc.get("owner_session"):
                        rollup_target = str(p_sc["owner_session"]).strip()
                        rollup_audience = "coordinator" if p_sc.get("parent_scope_id") else "primary"
                    if rollup_target and rollup_target != canon_caller:
                        _t._driver.notify_owner_or_wake(
                            conn,
                            root_id,
                            p_sid,
                            rollup_target,
                            f"Sub-swarm {scope_id} completed and closed: {summary or 'ready for review.'}",
                            ctx=ctx,
                            audience=rollup_audience,
                            by_session=canon_caller,
                        )

    # Coordinator closed root scope directly -> send one final verified Completion Packet to Primary
    elif caller_is_coord and root_owner and canon_caller != root_owner:
        steps_now = _t._driver._steps_in_scope(conn, scope_id)
        digest = _t._driver._compile_scope_digest(conn, scope, steps_now)
        att_lines = ""
        if stored_atts:
            att_lines = "\nAttachments: " + ", ".join(
                f"{a.get('name', 'file')} ({a.get('path') or a.get('uri')})" for a in stored_atts
            )
        close_mid = 0
        close_bseq = 0
        with contextlib.suppress(Exception):
            post_extra: dict[str, Any] = {"parse_mentions": False}
            if stored_atts and _t._BUS_CAPS.has(_t._bus.post_msg, "attachments"):
                post_extra["attachments"] = stored_atts
            mref = _t._bus.post_msg(
                conn,
                scope_id,
                sender_session=canon_caller,
                sender_name=_t._caller_name(conn, scope_id, session_id) or "coordinator",
                kind="info",
                body=(summary or digest or "Swarm completed, verified, and closed.").strip(),
                to_session=root_owner,
                audience="primary",
                **post_extra,
            )
            close_mid, close_bseq = _t._driver._unpack_msg_ref(mref)
            if stored_atts and close_mid:
                _t._record_attachments_message_link(conn, stored_atts, close_mid)
        hdr_parts = [f"scope={scope_id}"]
        if close_mid > 0:
            hdr_parts.append(f"msg_id={close_mid}")
        hdr_parts.extend(["final=1", "kind=scope_closed"])
        completion_pkt = (
            f"[System note: swarm {' '.join(hdr_parts)}]\n"
            f"Swarm completed, verified, and closed.\n\n"
            + (f"Summary:\n{summary}\n\n" if summary else "")
            + f"{digest}{att_lines}\n\n"
            "All tasks and cleanup are already finished — summarize the verified results directly for the user."
        )
        _t._driver.notify_owner_or_wake(
            conn,
            root_id,
            scope_id,
            root_owner,
            completion_pkt,
            ctx=ctx,
            audience="primary",
            ticket=close_mid,
            board_seq=close_bseq,
            by_session=canon_caller,
            allow_closed=True,
            bypass_dedup=True,
        )

    close_owner = _t._partition_owner_for_scope(conn, root_scope or scope) or root_owner
    with contextlib.suppress(Exception):
        _t._driver._publish_lifecycle_event(
            "lifecycle.scope_close",
            root_id,
            scope_id,
            canon_caller or session_id or "owner",
            {"summary": summary, "force": eff_force},
            root_owner_session=close_owner,
        )
    _t._driver.signal_board_event()
    if not _t._is_explicit_db_override()[0] and db_file is not None:
        tctx.checkpoint_db = tctx.db_file
    out_res: dict[str, Any] = {
        "ok": True,
        "scope_id": scope_id,
        "closed": True,
        "verified": is_verified,
        "summary": summary or str((res or {}).get("digest") or "")[:600],
    }
    # Reporting integrity: a forced/partial close must name what it skipped, so an agent never
    # reads a bare {ok:true, verified:false} and guesses why. ``closed_by`` stays internal (the
    # v12 zero-slop contract forbids echoing it); the ``forced`` flag carries that signal.
    res_d = res if isinstance(res, dict) else {}
    skipped_w = [w for w in (res_d.get("skipped_writers") or []) if isinstance(w, dict)]
    if eff_force:
        out_res["forced"] = True
    if skipped_w:
        out_res["skipped_writers"] = [str(w.get("name") or w.get("step_id") or "") for w in skipped_w]
        out_res["skipped_writer_steps"] = skipped_w
        out_res["verified"] = False
    if eff_force and close_blockers:
        # A failed (non-skipped) writer has no skipped_writers entry; without this list a forced
        # close would answer {verified:false, forced:true} and leave the blocking step unnamed.
        out_res["blocking_steps"] = close_blockers
        if "blocking_step_ids" not in out_res:
            out_res["blocking_step_ids"] = [int(b["step_id"]) for b in close_blockers if int(b.get("step_id") or 0) > 0]
    if isinstance(mark_res, dict) and mark_res.get("recovered_from_closing"):
        out_res["recovered_from_stuck_closing"] = list(mark_res.get("recovered_from_closing") or [])
    if integration:
        out_res["integration"] = integration
        if sid_integration:
            out_res["applied"] = bool(sid_integration.get("applied"))
            out_res["apply_method"] = str(sid_integration.get("apply_method") or "")
            out_res["landed_count"] = int(sid_integration.get("landed_count") or 0)
    if integration_unlanded:
        fail = integration_fail or {}
        out_res.update(
            {
                "verified": False,
                "integration_failed": True,
                "error_code": fail.get("error_code") or "integration_unlanded",
                "needs_refinery": bool(fail.get("needs_refinery")),
                "conflicts": fail.get("conflicts") or [],
                "conflict_files": fail.get("conflict_files") or [],
                "unlanded": fail.get("unlanded") or [],
                "next": (
                    "Close proceeded (force) but lane work did not land on the project root. "
                    "Resolve the conflict on the integrate branch with normal git, then "
                    "hive_scope(action='integrate')."
                ),
            }
        )
    if rollup_res:
        out_res["rollup"] = rollup_res
    if stored_atts:
        out_res["attachments"] = stored_atts
    return json.dumps(out_res)

def _scope_action_reopen(tctx: _ToolCtx, scope_id: str, *, session_id: str = "", **kwargs: Any) -> str:
    args, conn, db_file, ctx = tctx.args, tctx.conn, tctx.db_file, tctx.ctx
    scope = _t._bus.scope_get(conn, scope_id)
    if not scope:
        return _t._fail(f"scope {scope_id!r} not found")
    # A scope stranded in 'closing' by a crashed two-phase close can be recovered instead of
    # being permanently unusable; only a close that is genuinely running in this process blocks.
    if str(scope.get("state") or "").strip().lower() == "closing":
        rec_fn = getattr(_t._bus, "scope_reconcile_stuck_closing", None)
        if callable(rec_fn):
            with contextlib.suppress(Exception):
                rec_fn(conn, scope_id, reason=f"reopen requested by {session_id or 'owner'}")
            scope = _t._bus.scope_get(conn, scope_id) or scope
        if str(scope.get("state") or "").strip().lower() == "closing":
            return _t._fail(
                "swarm is closing: a two-phase close is in flight in this process, so it cannot be reopened yet.",
                error_code="scope_close_in_progress",
                scope_id=scope_id,
                operator_action="Wait for hive_scope(action='close') to finish, or abandon with hive_scope(action='cancel').",
            )
    is_child_scope = bool(scope.get("parent_scope_id"))
    root_id_ro = str(scope.get("root_swarm_id") or scope_id)
    root_sc_ro = (_t._bus.scope_get(conn, root_id_ro) or scope) if root_id_ro != scope_id else scope
    root_owner_ro = str((root_sc_ro or scope).get("owner_session") or "").strip()
    scope_owner = str(scope.get("owner_session") or "").strip()
    canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
    canon_root_caller = (
        _t._canonical_session(conn, root_id_ro, session_id)
        if (session_id and root_id_ro != scope_id)
        else canon_caller
    )
    is_root_owner = bool(
        root_owner_ro
        and (session_id == root_owner_ro or canon_caller == root_owner_ro or canon_root_caller == root_owner_ro)
    )
    if is_child_scope:
        parent_sid_ro = str(scope.get("parent_scope_id") or "").strip()
        parent_sc_ro = _t._bus.scope_get(conn, parent_sid_ro) if parent_sid_ro else None
        if parent_sc_ro and str(parent_sc_ro.get("closed_by") or "").strip().lower() == "cancelled":
            return _t._fail("Parent swarm was cancelled; cannot reopen child pod.")
        is_parent_or_root_coord = False
        if session_id:
            for check_sid in dict.fromkeys(x for x in (parent_sid_ro, root_id_ro) if x):
                check_cs = _t._canonical_session(conn, check_sid, session_id) or session_id
                cm_ro = _t._bus.member_row(conn, check_sid, check_cs)
                if (
                    cm_ro is not None
                    and str(cm_ro.get("state") or "").strip().lower() != "retired"
                    and _t._driver.is_coordinator_role(str(cm_ro.get("role_profile") or ""))
                ):
                    is_parent_or_root_coord = True
                    break
        is_direct_scope_owner = bool(
            scope_owner
            and (session_id == scope_owner or canon_caller == scope_owner or canon_root_caller == scope_owner)
        )
        if session_id and not (is_root_owner or is_parent_or_root_coord or is_direct_scope_owner):
            return _t._fail(
                "Only the root @coordinator, parent coordinator, or root swarm owner may reopen a child pod."
            )
    else:
        if session_id and not is_root_owner:
            return _t._fail("Only the root swarm owner may reopen this swarm.")
    if str(scope.get("closed_by") or "").strip().lower() == "cancelled":
        return _t._fail("Cancelled swarms cannot be reopened; start a new swarm instead.")
    reason = _t._text(args.get("reason") or args.get("summary") or args.get("message"), "reason", limit=4000).strip()
    include_children = bool(_t._parse_bool(args.get("include_children"), False))
    ctx = kwargs.get("ctx") or _t.get_ctx()
    reopen_res = _reopen_scope_runtime(
        conn,
        scope,
        scope_id,
        caller_session=canon_caller or session_id or scope_owner or "owner",
        reason=reason,
        ctx=ctx,
    )
    if not (isinstance(reopen_res, dict) and reopen_res.get("ok")):
        return _t._fail(str((reopen_res or {}).get("error") or "unable to reopen scope"), scope_id=scope_id)
    root_id = str(reopen_res.get("root_swarm_id") or root_id_ro or scope_id)
    reopened_children: list[str] = []
    if include_children and not is_child_scope:
        child_rows = conn.execute(
            "SELECT * FROM scopes WHERE root_swarm_id = ? AND scope_id != ? "
            "AND state = 'closed' AND LOWER(COALESCE(closed_by, '')) != 'cancelled' "
            "ORDER BY depth ASC, created_ts ASC",
            (root_id, scope_id),
        ).fetchall()
        for cr in child_rows:
            cd = dict(cr)
            csid_ch = str(cd.get("scope_id") or "").strip()
            if not csid_ch:
                continue
            c_reopen = _reopen_scope_runtime(
                conn,
                cd,
                csid_ch,
                caller_session=canon_caller or session_id or scope_owner or "owner",
                reason=reason,
                ctx=ctx,
            )
            if isinstance(c_reopen, dict) and c_reopen.get("ok"):
                reopened_children.append(csid_ch)
    coord_sess = str(reopen_res.get("coordinator_session") or "").strip()
    coord_name = str(reopen_res.get("coordinator_name") or "coordinator").strip() or "coordinator"
    woke_list: list[str] = []
    if reason:
        mid_r = 0
        bseq_r = 0
        sender_lbl_r = (
            "primary"
            if is_root_owner
            else (_t._caller_name(conn, root_id, session_id) or "coordinator")
        )
        try:
            mref_r = _t._bus.post_msg(
                conn,
                scope_id,
                sender_session=canon_caller or session_id or scope_owner or "owner",
                sender_name=sender_lbl_r,
                kind="steer",
                body=reason,
                to_session=coord_sess or None,
                audience="coordinator",
                parse_mentions=False,
            )
            mid_r, bseq_r = _t._driver._unpack_msg_ref(mref_r)
        except Exception as exc:
            _t.logger.debug("reopen pushback post skipped (%s): %s", scope_id, exc)
        if coord_sess and coord_sess not in {canon_caller, session_id}:
            wake_kw_r: dict[str, Any] = {"reason": "scope_reopen"}
            if _t._BUS_CAPS.has(_t._driver.wake_teammate, "bypass_breaker"):
                wake_kw_r["bypass_breaker"] = True
            wres_r = _t._driver.wake_teammate(
                root_id,
                scope_id,
                coord_sess,
                f"From @{sender_lbl_r} (#{bseq_r}): {reason}",
                ctx=ctx,
                conn=conn,
                by_session=canon_caller or session_id or "owner",
                ticket=mid_r,
                **wake_kw_r,
            )
            if wres_r.get("woke") or wres_r.get("steered") or wres_r.get("queued"):
                woke_list.append(f"@{coord_name.lstrip('@')}")
        _t._driver.signal_board_event()
    return _t._ok(
        scope_id=scope_id,
        reopened=bool(reopen_res.get("reopened")),
        **({"already_open": True} if reopen_res.get("already_open") else {}),
        state="open",
        coordinator=coord_name,
        **({"reopened_children": reopened_children} if reopened_children else {}),
        **({"woke": woke_list} if woke_list else {}),
        next="Steer @coordinator or end your turn cleanly to wait for verification proof.",
    )

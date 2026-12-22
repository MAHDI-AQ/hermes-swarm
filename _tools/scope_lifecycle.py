"""Swarm tools submodule: scope_lifecycle."""
from __future__ import annotations

import contextlib, hashlib, html as _html, json, os, re, subprocess, sys, time
from pathlib import Path
from typing import Any

from ._ref import tools_ref as _t

def _clear_scope_ram_brain(scope_id: str) -> None:
    """Evict ephemeral RAM brain state on scope close/cancel (END5-01)."""
    if not scope_id:
        return
    with contextlib.suppress(Exception):
        from .common import _import_parent_sibling
        _bl = _import_parent_sibling("_brain.layout", "_brain/layout.py", required=False)
        fn = getattr(_bl, "clear_ram_brain", None) if _bl is not None else None
        if callable(fn):
            fn(scope_id)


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

_DOMAIN_KEYWORD_WEIGHTS: dict[str, tuple[tuple[str, int], ...]] = {
    "software": (
        ("pytest", 3), ("typescript", 3), ("python", 3), ("react", 3),
        ("unit test", 3), ("npm", 2), ("api", 2), ("endpoint", 2),
        ("server", 2), ("repo", 2), ("repository", 2), ("bug", 2),
        ("refactor", 2), ("simulator", 2), ("frontend", 2), ("backend", 2),
        ("e2e", 2), ("git", 2), ("codebase", 2), ("dockerfile", 2),
    ),
    "research": (
        ("research", 2), ("literature", 3), ("survey", 2), ("citations", 2),
        ("compare sources", 3), ("fact-check", 3), ("competitive intel", 3),
        ("benchmark", 2), ("dataset", 2), ("analytics", 2), ("dossier", 2),
        ("synthesis", 2), ("tco", 2),
    ),
    "planning": (
        ("roadmap", 3), ("milestone", 2), ("strategy", 2), ("project plan", 3),
        ("timeline", 2), ("risk matrix", 3), ("prd", 2), ("gtm", 2),
        ("pricing", 2), ("budget", 2), ("capital", 2), ("allocation", 1),
        ("forecast", 2), ("report", 1),
    ),
    "design": (
        ("wireframe", 3), ("brand", 2), ("typography", 2), ("illustration", 2),
        ("figma", 3), ("visual layout", 3), ("mockup", 2),
    ),
    "writing": (
        ("article", 2), ("essay", 2), ("blog post", 3), ("press release", 3),
        ("whitepaper", 3), ("copywriting", 3), ("localization", 3),
        ("translate", 2), ("editorial", 2), ("glossary", 2),
    ),
    "ops": (
        ("runbook", 3), ("incident", 2), ("compliance", 2), ("audit", 1),
        ("procurement", 3), ("checklist", 2), ("sop", 2),
    ),
}


def _compile_domain_pattern(kw: str) -> re.Pattern[str]:
    parts = [re.escape(p) for p in kw.split()]
    return re.compile(r"\b" + r"\s+".join(parts) + r"\b", re.IGNORECASE)


_DOMAIN_KEYWORD_PATTERNS: dict[str, tuple[tuple[re.Pattern[str], int], ...]] = {
    dom: tuple((_compile_domain_pattern(kw), wt) for kw, wt in items)
    for dom, items in _DOMAIN_KEYWORD_WEIGHTS.items()
}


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
    blob = f"{goal} {constraints} {acceptance}"
    scores: dict[str, int] = {}
    for cand, pats in _DOMAIN_KEYWORD_PATTERNS.items():
        score = sum(wt for pat, wt in pats if pat.search(blob))
        if score > 0:
            scores[cand] = score
    if scores:
        # Tie-break prefers non-software knowledge domains only after exact highest score comparison.
        order = ("research", "planning", "design", "writing", "ops", "software")
        return max(order, key=lambda c: scores.get(c, 0))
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
    """True when no open/paused/failed/blocked steps remain and every done writer step has valid exit=0 evidence or fresh independent PASS verdict."""
    rows = conn.execute(
        "SELECT step_id, status, role_profile, attempt, child_session, requires_verdict, work_packet_json FROM steps WHERE scope_id = ?",
        (scope_id,),
    ).fetchall()
    if not rows:
        return False
    done_rows = []
    for r in rows:
        st = str(r["status"] or "").lower()
        if st in ("pending", "active", "waiting", "paused", "failed", "blocked"):
            return False
        if st == "done":
            done_rows.append(dict(r))
    if not done_rows:
        return False
    qa_fn = getattr(_t._bus, "scope_qa_gate", None)
    if callable(qa_fn):
        try:
            qa_kw: dict[str, Any] = {"include_descendants": True} if _t._BUS_CAPS.has(qa_fn, "include_descendants") else {}
            qa_res = qa_fn(conn, scope_id, **qa_kw) or {}
            if isinstance(qa_res, dict) and qa_res.get("ok") is False:
                return False
        except Exception:
            return False
    latest_v_fn = getattr(_t._bus, "_step_latest_judge_verdict", None)
    for dr in done_rows:
        sid = int(dr["step_id"])
        att = max(1, int(dr.get("attempt") or 1))
        rp = str(dr.get("role_profile") or "").strip().lower()
        prof = _t._driver.resolve_role_profile(rp)
        if _t._driver.is_coordinator_role(rp) or prof.can_judge or not prof.allow_write:
            continue
        has_pass = False
        if callable(latest_v_fn):
            try:
                lv = latest_v_fn(conn, scope_id, dr)
            except Exception:
                lv = None
            if isinstance(lv, tuple) and lv:
                word = str(lv[0] or "").strip().upper()
                if word == "FAIL":
                    return False
                has_pass = word == "PASS"
        else:
            author_cs = str(dr.get("child_session") or "").strip()
            for vrow in conn.execute(
                "SELECT producer_session, attempt, meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt >= ? AND type = 'verdict' ORDER BY attempt DESC, version DESC, id DESC LIMIT 10",
                (scope_id, sid, att),
            ).fetchall():
                vmeta = _t._driver._json_loads(vrow["meta_json"], {})
                if vmeta.get("self_verdict"):
                    continue
                if author_cs and str(vrow["producer_session"] or "").strip() == author_cs:
                    continue
                vword = str(vmeta.get("verdict") or "").strip().upper()
                if vword == "FAIL":
                    return False
                if vword == "PASS":
                    has_pass = True
                    break
        if has_pass:
            continue
        has_ev = False
        for erow in conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt >= ? AND type = 'evidence' ORDER BY attempt DESC, version DESC, id DESC LIMIT 10",
            (scope_id, sid, att),
        ).fetchall():
            meta = _t._driver._json_loads(erow["meta_json"], {})
            if meta.get("valid") is not False and not meta.get("stale") and int(meta.get("returncode", -1)) == 0:
                has_ev = True
                break
        if int(dr.get("requires_verdict") or 0) == 1:
            return False
        if not has_ev and prof.requires_evidence_by_default:
            has_delta = (
                conn.execute(
                    "SELECT 1 FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt >= ? AND type = 'delta' LIMIT 1",
                    (scope_id, sid, att),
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

def _is_scope_retire_authority(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    session_id: str,
    canon_caller: str = "",
) -> bool:
    """Delegate scope-management authority check to the single bus SSOT (`bus.is_scope_manager`)."""
    mgr_fn = getattr(_t._bus, "is_scope_manager", None)
    if callable(mgr_fn):
        return bool(mgr_fn(conn, scope_id, session_id, canon_caller=canon_caller, scope_row=scope_row))
    sess = str(session_id or "").strip()
    canon = str(canon_caller or "").strip() or (_t._canonical_session(conn, scope_id, sess) if sess else "")
    sc = scope_row or _t._bus.scope_get(conn, scope_id) or {}
    owners = {str(sc.get("owner_session") or "").strip()} - {""}
    return bool(canon in owners or sess in owners)


def _member_open_steps_for_retire(conn: Any, scope_id: str, member_ref: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Resolve *member_ref* in *scope_id* and list any non-terminal / frozen steps it still owns."""
    clean = str(member_ref or "").strip().lstrip("@").strip()
    if not clean:
        return None, []
    member = _t._bus.resolve_member(conn, scope_id, clean) or _t._bus.member_row(conn, scope_id, clean)
    if member is None:
        return None, []
    cs = str(member.get("child_session") or "").strip()
    if not cs:
        return member, []
    open_fn = getattr(_t._bus, "member_open_steps", None)
    if callable(open_fn):
        try:
            return member, list(open_fn(conn, scope_id, cs) or [])
        except Exception:
            pass
    tip = str(member.get("tip_session_id") or "").strip()
    rel_ids = tuple(dict.fromkeys(x for x in (cs, tip) if x))
    ph = ",".join("?" * len(rel_ids))
    rows = conn.execute(
        f"SELECT step_id, name, role_profile, status, attempt, escalation_json FROM steps"
        f" WHERE scope_id = ? AND child_session IN ({ph})"
        f" AND status IN ('pending', 'active', 'waiting', 'paused', 'blocked', 'failed') ORDER BY step_id ASC",
        (scope_id, *rel_ids),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        esc = _t._driver._json_loads(r["escalation_json"], {}) if r["escalation_json"] else {}
        is_frozen = bool(str(r["status"] or "").lower() == "waiting" and isinstance(esc, dict) and esc.get("frozen"))
        out.append(
            {
                "step_id": int(r["step_id"]),
                "name": str(r["name"] or f"step-{int(r['step_id'])}"),
                "role_profile": str(r["role_profile"] or ""),
                "status": str(r["status"] or ""),
                "attempt": int(r["attempt"] or 1),
                "frozen": is_frozen,
                "has_open_escalation": bool(isinstance(esc, dict) and esc.get("state") == "open"),
            }
        )
    return member, out


def _format_open_steps_retire_error(scope_id: str, target_label: str, open_steps: list[dict[str, Any]]) -> dict[str, Any]:
    step_desc = ", ".join(
        f"#{s['step_id']} ({s.get('name') or 'step'}: {'frozen' if s.get('frozen') else s.get('status')})"
        for s in open_steps[:8]
    )
    first_sid = int(open_steps[0]["step_id"])
    return {
        "error": (
            f"Cannot retire @{target_label}: seat still owns {len(open_steps)} open/frozen step(s): {step_desc}. "
            f"Resolve them first via hive_scope(action='step_control', scope_id={scope_id!r}, step_id={first_sid}, "
            f"op='skip'|'cancel'|'reset'|'unblock'), or pass force=True to retire and cleanly transition/release those steps."
        ),
        "error_code": "member_has_open_steps",
        "scope_id": scope_id,
        "target": target_label,
        "open_steps": open_steps,
        "open_step_ids": [int(s["step_id"]) for s in open_steps],
        "next": (
            f"Call hive_scope(action='step_control', scope_id={scope_id!r}, step_id={first_sid}, op='skip') "
            f"or hive_scope(action='retire', scope_id={scope_id!r}, target='@{target_label}', force=True)."
        ),
    }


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
    if not (canon_caller or session_id):
        return _t._fail(f"caller session_id is required to {action} teammates", error_code="unauthorized")
    if not _is_scope_retire_authority(conn, scope_id, scope_row, session_id, canon_caller):
        return _t._fail(
            f"Only Primary (root owner), @coordinator, or the scope lead may {action} teammates; peer workers cannot {action} sibling seats.",
            error_code="unauthorized",
        )
    force_retire = bool(_t._parse_bool(args.get("force"), False))
    requeue_steps = bool(_t._parse_bool(args.get("requeue_steps"), False))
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
        transitioned_all: list[int] = []
        for t_item in batch_list:
            lbl = t_item.lstrip("@").strip()
            t_mem, t_open = _member_open_steps_for_retire(conn, scope_id, t_item)
            t_lbl = str((t_mem or {}).get("role_name") or lbl).lstrip("@")
            if t_open and not force_retire:
                err_info = _format_open_steps_retire_error(scope_id, t_lbl, t_open)
                batch_errs.append(
                    {
                        "target": t_lbl,
                        "error_code": err_info["error_code"],
                        "error": err_info["error"],
                        "open_step_ids": err_info["open_step_ids"],
                    }
                )
                continue
            r_sub = _t._driver.wake_member(
                ctx,
                conn,
                scope_id,
                t_item,
                "retire",
                message=reason,
                by_session=session_id,
                step_disposition=("requeue" if requeue_steps else "skip"),
            )
            if isinstance(r_sub, dict) and r_sub.get("ok"):
                if t_open:
                    transitioned_all.extend(int(s["step_id"]) for s in t_open if int(s.get("step_id") or 0) > 0)
                retired_ok.append(str(r_sub.get("target") or t_lbl))
            elif isinstance(r_sub, dict) and "retired" in str(r_sub.get("error") or "").lower():
                already_ret.append(t_lbl)
            else:
                batch_errs.append({"target": t_lbl, "error": str((r_sub or {}).get("error") or "retire failed")})
        if retired_ok:
            _t._driver.signal_board_event()
        return _t._ok(
            scope_id=scope_id,
            action="retire",
            **({"target": "all_settled"} if is_all_settled else {}),
            retired=retired_ok,
            count=len(retired_ok),
            **({"transitioned_step_ids": transitioned_all} if transitioned_all else {}),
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
            _clear_scope_ram_brain(csid)
            _t._clear_scope_budget_freeze_ram(csid)
            with contextlib.suppress(Exception):
                _set_susp_fn = getattr(_t._driver, "set_scope_suspended", None)
                if callable(_set_susp_fn):
                    _set_susp_fn(csid, True)
            with contextlib.suppress(Exception):
                _cancel_scope_resumption_retries({"ok": True}, csid)
            with contextlib.suppress(Exception):
                if hasattr(_t._bus, "claim_release_all"):
                    for _r_row in conn.execute("SELECT child_session FROM roster WHERE scope_id = ?", (csid,)).fetchall():
                        _rcs = str(_r_row[0] or "").strip()
                        if _rcs:
                            _t._bus.claim_release_all(conn, csid, _rcs)
            if hasattr(_t._driver, "cleanup_scope_worktrees"):
                wt_proj = _t._scope_project_root(conn, csid)
                if wt_proj:
                    # Iter 2B: best-effort dirty-diff snapshot before discarding worktrees on cancel
                    # so uncommitted worker progress is preserved as an inspectable artifact.
                    with contextlib.suppress(Exception):
                        import subprocess as _sp_cancel
                        _wt_rows = conn.execute(
                            "SELECT role_name, worktree_path FROM roster WHERE scope_id = ? AND COALESCE(worktree_path, '') != ''",
                            (csid,),
                        ).fetchall()
                        for _wtr in _wt_rows:
                            _wtp = Path(str(_wtr["worktree_path"] or ""))
                            if not _wtp.is_dir():
                                continue
                            _diff_cmd = ["git", "-c", "core.quotepath=false"]
                            if os.name == "nt":
                                _diff_cmd.extend(["-c", "core.longpaths=true"])
                            _diff_cmd.extend(["-C", str(_wtp), "diff", "HEAD"])
                            _diff_proc = _sp_cancel.run(
                                _diff_cmd,
                                capture_output=True,
                                text=True,
                                encoding="utf-8",
                                errors="replace",
                                env=_t._clean_git_env(),
                                timeout=5.0,
                                creationflags=int(getattr(_sp_cancel, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0,
                            )
                            _diff_txt = str(_diff_proc.stdout or "")
                            if _diff_proc.returncode == 0 and _diff_txt.strip():
                                _rnm = str(_wtr["role_name"] or "worker").strip().lstrip("@")
                                _t._bus.artifact_add(
                                    conn,
                                    csid,
                                    canon_caller or session_id or "owner",
                                    f"cancel-dirty-diff-{_rnm}",
                                    type_value="diff",
                                    body=_diff_txt[:65536],
                                    meta={"kind": "cancel_snapshot", "lane": _rnm},
                                )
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
        with contextlib.suppress(Exception):
            _reap_fn = getattr(_t, "reap_scope_dev_servers", None)
            if callable(_reap_fn):
                _reap_fn(scope_id, sessions=affected_sids)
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
    single_open_steps: list[dict[str, Any]] = []
    if action == "retire":
        t_mem, single_open_steps = _member_open_steps_for_retire(conn, scope_id, raw_target)
        t_lbl = str((t_mem or {}).get("role_name") or raw_target).lstrip("@").strip()
        if single_open_steps and not force_retire:
            err_info = _format_open_steps_retire_error(scope_id, t_lbl, single_open_steps)
            return _t._fail(
                err_info["error"],
                error_code=err_info["error_code"],
                scope_id=scope_id,
                target=t_lbl,
                open_steps=err_info["open_steps"],
                open_step_ids=err_info["open_step_ids"],
                next=err_info["next"],
            )
    wake_kw: dict[str, Any] = {"message": reason, "by_session": session_id}
    if action == "retire":
        wake_kw["step_disposition"] = "requeue" if requeue_steps else "skip"
    res = _t._driver.wake_member(
        ctx,
        conn,
        scope_id,
        raw_target,
        action,
        **wake_kw,
    )
    if isinstance(res, dict) and res.get("ok"):
        if action == "retire" and single_open_steps:
            t_ids = [int(s["step_id"]) for s in single_open_steps if int(s.get("step_id") or 0) > 0]
            if t_ids:
                res = {**res, "transitioned_step_ids": t_ids, "step_disposition": ("requeued" if requeue_steps else "skipped")}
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
                    "Wait for them to call hive_submit, nudge them with hive_post, or call hive_scope(action='close', force=True) only to discard.",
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
    # Wave 3.3: capture the pre-landing HEAD per scope so the completion receipt and /swarm undo
    # know the exact base even when integration lands with a fast-forward.
    pre_land_heads: dict[str, str] = {}
    if hasattr(_t._driver, "integrate_scope_worktrees"):
        for target_sid in [*descendants, scope_id]:
            _sc_h = _t._bus.scope_get(conn, target_sid) or {}
            if str(_sc_h.get("closed_by") or "").strip().lower() == "cancelled" or str(_sc_h.get("state") or "").lower() == "cancelled":
                continue
            wt_proj_h = _t._scope_project_root(conn, target_sid)
            if wt_proj_h and _git_is_repo(wt_proj_h):
                pre_land_heads[target_sid] = _git_rev(wt_proj_h, "HEAD")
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
    if integration_fail is None:
        _mq_fn = getattr(_t._bus, "merge_queue_list", None)
        if callable(_mq_fn):
            _unlanded_rows: list[dict[str, Any]] = []
            _conflict_files: list[str] = []
            _conflicts: list[dict[str, Any]] = []
            for target_sid in [*descendants, scope_id]:
                _sc_m = _t._bus.scope_get(conn, target_sid) or {}
                if str(_sc_m.get("closed_by") or "").strip().lower() == "cancelled" or str(_sc_m.get("state") or "").lower() == "cancelled":
                    continue
                with contextlib.suppress(Exception):
                    for mr in (_mq_fn(conn, target_sid, limit=200) or []):
                        if not isinstance(mr, dict):
                            continue
                        mstate = str(mr.get("state") or "").strip().lower()
                        if mstate in ("applied", "dropped", "cancelled", "skipped"):
                            continue
                        _unlanded_rows.append(
                            {
                                "scope_id": target_sid,
                                "lane_key": mr.get("lane_name") or mr.get("lane_key") or "",
                                "branch": mr.get("branch_name") or mr.get("branch") or "",
                                "state": mstate,
                            }
                        )
                        if mstate in ("conflict", "failed", "blocked"):
                            cf_list = [str(f) for f in (mr.get("conflict_files") or []) if str(f or "").strip()]
                            for f in cf_list:
                                if f not in _conflict_files:
                                    _conflict_files.append(f)
                            _conflicts.append(
                                {
                                    "scope_id": target_sid,
                                    "lane_key": mr.get("lane_name") or mr.get("lane_key") or "",
                                    "state": mstate,
                                    "conflict_files": cf_list,
                                }
                            )
            if _conflicts or _unlanded_rows:
                integration_fail = {
                    "scope_id": scope_id,
                    "ok": False,
                    "error_code": "integration_conflict" if _conflicts else "integration_unlanded",
                    "needs_refinery": bool(_conflicts),
                    "conflicts": _conflicts,
                    "conflict_files": _conflict_files,
                    "unlanded": _unlanded_rows,
                }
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
        # Never blindly force pre_force_verified=True on user-forced closes; let bus.scope_close
        # compute verified truthfully from actual deliverable steps + independent PASS verdicts,
        # while staying strictly fail-closed when git integration failed.
        close_kwargs["pre_force_verified"] = False if integration_fail is not None else None
    try:
        res = _t._bus.scope_close(conn, scope_id, canon_caller or session_id or "owner", **close_kwargs)
    except Exception:
        _rollback_closing([scope_id, *descendants])
        raise
    if isinstance(res, dict) and res.get("ok") is False:
        if not eff_force and not res.get("open") and _all_steps_done_and_verified(conn, scope_id):
            close_kwargs["force"] = True
            if "pre_force_verified" in close_kwargs:
                close_kwargs["pre_force_verified"] = False if integration_fail is not None else None
            res = _t._bus.scope_close(conn, scope_id, canon_caller or session_id or "owner", **close_kwargs)
        if isinstance(res, dict) and res.get("ok") is False:
            _rollback_closing([scope_id, *descendants])
            return json.dumps({**res, "scope_id": scope_id})
    for closed_sid in [*descendants, scope_id]:
        _cleanup_scope_headless_tabs(closed_sid)
        _clear_scope_ram_brain(closed_sid)
        _t._clear_scope_budget_freeze_ram(closed_sid)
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
    is_verified = bool((res or {}).get("verified", False)) if isinstance(res, dict) else False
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
        close_status_line = (
            "Swarm completed, verified, and closed."
            if is_verified
            else "Swarm completed and closed (unverified)."
        )
        try:
            post_extra: dict[str, Any] = {"parse_mentions": False}
            if stored_atts and _t._BUS_CAPS.has(_t._bus.post_msg, "attachments"):
                post_extra["attachments"] = stored_atts
            mref = _t._bus.post_msg(
                conn,
                scope_id,
                sender_session=canon_caller,
                sender_name=_t._caller_name(conn, scope_id, session_id) or "coordinator",
                kind="info",
                body=(summary or digest or close_status_line).strip(),
                to_session=root_owner,
                audience="primary",
                **post_extra,
            )
            close_mid, close_bseq = _t._driver._unpack_msg_ref(mref)
            if stored_atts and close_mid:
                _t._record_attachments_message_link(conn, stored_atts, close_mid)
        except Exception as _post_exc:
            _t.logger.warning("close completion post_msg failed for scope=%s: %s", scope_id, _post_exc)
        _close_lp = _t._driver._json_loads(scope.get("loop_spec_json") or "", {})
        _close_proj = str(_t._scope_project_root(conn, scope_id) or "").strip()
        _close_space = str((_close_lp.get("space_path") if isinstance(_close_lp, dict) else "") or _close_proj).strip()
        _anchor_root = _close_space or _close_proj
        _deliv_paths = [
            _anchor_deliverable_path(
                str(d.get("path") or d.get("uri") or d.get("name") or "").strip(),
                _anchor_root,
            )
            for d in _deliverable_rows(conn, root_id)[:12]
            if str(d.get("path") or d.get("uri") or d.get("name") or "").strip()
        ]
        _loc_lines = ""
        if _close_space:
            _loc_lines += f"\nSpace path: {_close_space}"
        if _close_proj and _close_proj != _close_space:
            _loc_lines += f"\nProject root: {_close_proj}"
        if _deliv_paths:
            _loc_lines += "\nDeliverables: " + ", ".join(_deliv_paths)
        hdr_parts = [f"scope={scope_id}"]
        if close_mid > 0:
            hdr_parts.append(f"msg_id={close_mid}")
        hdr_parts.extend(["final=1", "kind=scope_closed"])
        completion_pkt = (
            f"[System note: swarm {' '.join(hdr_parts)}]\n"
            f"{close_status_line}\n\n"
            + (f"Summary:\n{summary}\n\n" if summary else "")
            + f"{digest}{_loc_lines}{att_lines}\n\n"
            + (
                "All tasks and cleanup are already finished — summarize the verified results directly for the user."
                if is_verified
                else "All tasks and cleanup are finished — summarize the results and note clearly that independent verification did not pass."
            )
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
    # Wave 3.3: a closed scope always emits its completion receipt (files, range, checks, verdicts,
    # cost, elapsed) and records the exact base→landed range that /swarm undo will revert.
    res_d = res if isinstance(res, dict) else {}
    skipped_w = [w for w in (res_d.get("skipped_writers") or []) if isinstance(w, dict)]
    if skipped_w:
        is_verified = False
    receipt_info: dict[str, Any] = {}
    receipt_error = ""
    try:
        promote_pb = False
        flag_fn = getattr(_t._driver, "_runtime_cfg_flag", None)
        if callable(flag_fn):
            with contextlib.suppress(Exception):
                promote_pb = bool(flag_fn(ctx, "playbooks_opt_in", False))
        receipt_info = record_scope_git_landing(
            conn,
            scope_id,
            project_root=_t._scope_project_root(conn, scope_id) or "",
            base_sha=pre_land_heads.get(scope_id, ""),
            verified=is_verified,
            promote_toolchain=promote_pb,
        )
    except Exception as _rec_exc:
        receipt_error = f"{type(_rec_exc).__name__}: {_rec_exc}"[:240]
        _t.logger.warning("record_scope_git_landing failed for scope=%s: %s", scope_id, _rec_exc)
    out_res: dict[str, Any] = {
        "ok": True,
        "scope_id": scope_id,
        "closed": True,
        "verified": is_verified,
        "summary": summary or str((res or {}).get("digest") or "")[:600],
    }
    if receipt_error:
        out_res["receipt_error"] = receipt_error
    if isinstance(receipt_info, dict) and receipt_info.get("ok"):
        receipt_art_id = int(receipt_info.get("receipt_artifact_id") or 0)
        out_res["receipt_artifact_id"] = receipt_art_id
        out_res["git_base_sha"] = str(receipt_info.get("base_sha") or "")
        out_res["git_landed_sha"] = str(receipt_info.get("landed_sha") or "")
        receipt_doc = receipt_info.get("receipt")
        if isinstance(receipt_doc, dict):
            compact_rec = _compact_close_receipt(receipt_doc, receipt_artifact_id=receipt_art_id)
            out_res["completion_receipt"] = compact_rec
            out_res["deliverables_count"] = int(compact_rec.get("deliverables_count") or 0)
            out_res["proof_artifacts"] = list(compact_rec.get("proof_artifacts") or [])
            if compact_rec.get("space_path"):
                out_res["space_path"] = str(compact_rec["space_path"])
            if compact_rec.get("project_root"):
                out_res["project_root"] = str(compact_rec["project_root"])
            if compact_rec.get("deliverables"):
                out_res["deliverables"] = list(compact_rec["deliverables"])
            if compact_rec.get("run_cmd"):
                out_res["run_cmd"] = compact_rec["run_cmd"]
            # UX-09: one human close summary the CLI can render (paths, checks, cost, undo/export).
            try:
                out_res["close_summary"] = summarize_completion(
                    receipt_doc, verified=is_verified, forced=eff_force
                )
            except Exception as _sum_exc:
                _t.logger.warning("summarize_completion failed for scope=%s: %s", scope_id, _sum_exc)
        if receipt_info.get("playbook"):
            out_res["playbook"] = receipt_info["playbook"]
    # Reporting integrity: a forced/partial close must name what it skipped, so an agent never
    # reads a bare {ok:true, verified:false} and guesses why. ``closed_by`` stays internal (the
    # v12 zero-slop contract forbids echoing it); the ``forced`` flag carries that signal.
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
    encoded = json.dumps(out_res)
    if len(encoded) > 4096:
        # EL-08: keep hive_scope(action='close') echo <= 4 KB; full arrays live in receipt artifact.
        out_res.pop("close_summary", None)
        if isinstance(out_res.get("completion_receipt"), dict):
            cr = dict(out_res["completion_receipt"])
            cr["proof_artifacts"] = list(cr.get("proof_artifacts") or [])[:4]
            if isinstance(cr.get("git"), dict):
                cr["git"] = {k: cr["git"][k] for k in ("base_sha", "landed_sha", "files_count") if k in cr["git"]}
            if isinstance(cr.get("checks"), dict):
                cr["checks"] = {k: cr["checks"][k] for k in ("total", "passed", "failed") if k in cr["checks"]}
            if isinstance(cr.get("verdicts"), dict):
                cr["verdicts"] = {k: cr["verdicts"][k] for k in ("total", "passed") if k in cr["verdicts"]}
            cr["summary"] = str(cr.get("summary") or "")[:240]
            out_res["completion_receipt"] = cr
        if isinstance(out_res.get("proof_artifacts"), list):
            out_res["proof_artifacts"] = out_res["proof_artifacts"][:4]
        out_res["summary"] = str(out_res.get("summary") or "")[:360]
        encoded = json.dumps(out_res)
    if len(encoded) > 4096 and "attachments" in out_res:
        out_res["attachments"] = list(out_res["attachments"] or [])[:2]
        encoded = json.dumps(out_res)
    if len(encoded) > 4096 and "proof_artifacts" in out_res:
        # Never wipe proof_artifacts completely: keep up to 4 compact {id, name, kind} refs + receipt_artifact_id.
        _slim_proofs = [
            {
                k: p[k]
                for k in ("id", "artifact_id", "name", "kind", "type")
                if k in p
            }
            for p in (out_res.get("proof_artifacts") or [])[:4]
            if isinstance(p, dict)
        ]
        out_res["proof_artifacts"] = _slim_proofs
        if isinstance(out_res.get("completion_receipt"), dict):
            out_res["completion_receipt"]["proof_artifacts"] = _slim_proofs
            if "receipt_artifact_id" in out_res:
                out_res["completion_receipt"]["receipt_artifact_id"] = out_res["receipt_artifact_id"]
        encoded = json.dumps(out_res)
    return encoded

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
                "swarm is closing: a close is already in progress, so it cannot be reopened yet.",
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
        if not session_id or not (is_root_owner or is_parent_or_root_coord or is_direct_scope_owner):
            return _t._fail(
                "Only the root @coordinator, parent coordinator, or root swarm owner may reopen a child pod.",
                error_code="unauthorized",
            )
    else:
        if not session_id or not is_root_owner:
            return _t._fail("Only the root swarm owner may reopen this swarm.", error_code="unauthorized")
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


# ═══════════════════════════════════════════════════════════════════════════════
# v26.0 Wave 3.3 — reversibility, partial harvest, proof capsules, snapshots
# ═══════════════════════════════════════════════════════════════════════════════
#
# Everything below is additive and fail-safe: a missing git binary, a non-repo folder, an
# unreadable artifact or a pruned database degrades to a typed ``{ok: false, error_code: …}``
# instead of raising into a tool handler or a slash command. The invariant this section exists
# to protect is "no lost work": undo never deletes a commit it moved (it parks the old tip on a
# ``swarm/<scope>/undo-backup`` ref), partial harvest never cancels before it has committed
# what it could verify, and every receipt/manifest says exactly what was and was not verified.

_SNAPSHOT_SCHEMA = "hermes-swarm/snapshot@1"
_CAPSULE_MAX_BYTES = 1_900_000
_SNAPSHOT_MAX_MESSAGES = 200
_UNDO_ARTIFACT = "undo-receipt.json"
_RECEIPT_ARTIFACT = "completion-receipt.json"
_CAPSULE_ARTIFACT_PREFIX = "proof-capsule-"
_HARVEST_MANIFEST_ARTIFACT = "harvest-manifest.json"

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("assignment", re.compile(
        r"(?i)\b(api[_-]?key|secret|token|password|passwd|authorization)\b\s*[:=]\s*['\"]?[^\s'\"]{8,}"
    )),
)


def _redact_secrets(text: Any, limit: int = 0) -> str:
    """Strip credential-shaped substrings from anything a capsule, receipt or manifest prints."""
    out = str(text or "")
    for label, pat in _SECRET_PATTERNS:
        out = pat.sub(f"[redacted:{label}]", out)
    if limit and len(out) > limit:
        out = out[: max(0, limit - 1)].rstrip() + "…"
    return out


def _git(args: list[str], cwd: str, *, timeout: int = 30, input_text: str | None = None) -> Any:
    """Run git read-only-ish plumbing in ``cwd``; returns a CompletedProcess-shaped result."""
    if not cwd or not os.path.isdir(cwd):
        return subprocess.CompletedProcess(args, 128, "", "no working directory")
    env = _t._clean_git_env()
    cmd = ["git", "-c", "core.quotepath=false"]
    kw: dict[str, Any] = {
        "cwd": cwd,
        "input": input_text,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "check": False,
        "env": env,
    }
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        return subprocess.run([*cmd, *args], **kw)
    except Exception as exc:  # missing binary, timeout, permission
        return subprocess.CompletedProcess(args, 124, "", str(exc))


def _git_bytes(args: list[str], cwd: str, *, timeout: int = 30, input_bytes: bytes | None = None) -> Any:
    """Run git with raw bytes I/O (safe for binary diffs, CRLF, and non-ASCII filenames)."""
    if not cwd or not os.path.isdir(cwd):
        return subprocess.CompletedProcess(args, 128, b"", b"no working directory")
    env = _t._clean_git_env()
    cmd = ["git", "-c", "core.quotepath=false"]
    kw: dict[str, Any] = {
        "cwd": cwd,
        "input": input_bytes,
        "capture_output": True,
        "text": False,
        "timeout": timeout,
        "check": False,
        "env": env,
    }
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        return subprocess.run([*cmd, *args], **kw)
    except Exception as exc:
        return subprocess.CompletedProcess(args, 124, b"", str(exc).encode("utf-8", errors="replace"))


def _git_out(args: list[str], cwd: str, *, timeout: int = 30) -> str:
    res = _git(args, cwd, timeout=timeout)
    return str(res.stdout or "").strip() if int(res.returncode or 0) == 0 else ""


def _git_is_repo(project_root: str) -> bool:
    return bool(project_root) and _git_out(["rev-parse", "--is-inside-work-tree"], project_root).lower() == "true"


def _git_rev(project_root: str, ref: str) -> str:
    if not ref:
        return ""
    return _git_out(["rev-parse", "--verify", f"{ref}^{{commit}}"], project_root)


def _git_ancestor(project_root: str, older: str, newer: str) -> bool:
    if not older or not newer:
        return False
    res = _git(["merge-base", "--is-ancestor", older, newer], project_root)
    return int(res.returncode or 0) == 0


def _git_branch(project_root: str) -> str:
    return _git_out(["rev-parse", "--abbrev-ref", "HEAD"], project_root)


def _git_slug(value: str, fallback: str = "scope") -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in str(value or "").strip())
    return cleaned.strip("_-") or fallback


def _norm_rel(path: str) -> str:
    raw = str(path or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.strip("/")


def _scope_root_id(conn: Any, scope_id: str) -> str:
    scope = _t._bus.scope_get(conn, scope_id) or {}
    return str(scope.get("root_swarm_id") or scope_id or "").strip()


def _kv_get(conn: Any, scope_id: str, key: str) -> str:
    fn = getattr(_t._bus, "runtime_kv_get", None)
    if not callable(fn):
        return ""
    try:
        val = fn(conn, scope_id, key, default="")
    except Exception:
        return ""
    return str(val or "").strip()


def _kv_set(conn: Any, scope_id: str, key: str, value: Any) -> None:
    fn = getattr(_t._bus, "runtime_kv_set", None)
    if not callable(fn) or not scope_id:
        return
    with contextlib.suppress(Exception):
        fn(conn, scope_id, key, value)


def _first_step_base_sha(conn: Any, root_id: str) -> str:
    with contextlib.suppress(Exception):
        row = conn.execute(
            "SELECT git_base_sha FROM steps WHERE scope_id IN"
            " (SELECT scope_id FROM scopes WHERE root_swarm_id=?) AND COALESCE(git_base_sha, '')!=''"
            " ORDER BY step_id ASC LIMIT 1",
            (root_id,),
        ).fetchone()
        if row is not None:
            return str(row[0] or "").strip()
    return ""


def _merge_queue_base_sha(conn: Any, scope_id: str) -> str:
    fn = getattr(_t._bus, "merge_queue_list", None)
    if not callable(fn):
        return ""
    with contextlib.suppress(Exception):
        rows = fn(conn, scope_id, limit=200) or []
        bases = [str(r.get("base_sha") or "").strip() for r in rows if isinstance(r, dict)]
        bases = [b for b in bases if b]
        if bases:
            return bases[0]
    return ""


def _bus_playbooks() -> Any:
    """Load ``_bus/playbooks.py`` without assuming a bound facade or an installed package."""
    pkg = (__package__ or "").rpartition(".")[0]
    for name in (f"{pkg}._bus.playbooks" if pkg else "", "hermes_swarm._bus.playbooks", "plugin._bus.playbooks"):
        if not name:
            continue
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    cand = Path(__file__).resolve().parent.parent / "_bus" / "playbooks.py"
    for name in (f"{pkg}._bus.playbooks" if pkg else "", "_hermes_swarm_bus_playbooks"):
        if not name:
            continue
        try:
            import importlib.util

            spec = importlib.util.spec_from_file_location(name, cand)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            continue
    return None


def git_facts(conn: Any, scope_id: str, *, project_root: str = "") -> dict[str, Any]:
    """Resolve the recorded landing range for ``scope_id`` from the DB and git, read-only."""
    root_id = _scope_root_id(conn, scope_id)
    proj = str(project_root or _t._scope_project_root(conn, scope_id) or "").strip()
    base = (
        _kv_get(conn, root_id, "base_sha")
        or _kv_get(conn, root_id, "git_base_sha")
        or _merge_queue_base_sha(conn, scope_id)
        or _first_step_base_sha(conn, root_id)
    )
    landed = (
        _kv_get(conn, root_id, "landed_sha")
        or _kv_get(conn, root_id, "git_landed_sha")
        or _kv_get(conn, root_id, "integrate_head")
    )
    integrate_branch = _kv_get(conn, root_id, "integrate_branch") or f"swarm/{_git_slug(root_id)}/integrate"
    head = branch = ""
    if _git_is_repo(proj):
        head = _git_rev(proj, "HEAD")
        branch = _git_branch(proj)
        if not landed:
            landed = _git_rev(proj, integrate_branch)
        if not base and landed:
            # Last resort: the integrate branch's merge-base with HEAD is the fork point.
            with contextlib.suppress(Exception):
                base = _git_out(["merge-base", landed, "HEAD"], proj)
    return {
        "scope_id": scope_id,
        "root_swarm_id": root_id,
        "project_root": proj,
        "base_sha": base,
        "landed_sha": landed,
        "integrate_branch": integrate_branch,
        "head_sha": head,
        "branch": branch,
        "is_repo": _git_is_repo(proj),
    }


def _commit_log(project_root: str, base: str, landed: str, limit: int = 50) -> list[dict[str, str]]:
    if not (_git_is_repo(project_root) and base and landed):
        return []
    out = _git_out(
        ["log", f"--max-count={limit}", "--pretty=format:%H%x1f%s%x1f%an%x1f%at", f"{base}..{landed}"],
        project_root,
    )
    rows: list[dict[str, str]] = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) >= 4:
            rows.append({"sha": parts[0], "summary": _redact_secrets(parts[1], 240), "author": parts[2], "ts": parts[3]})
    return rows


def _changed_entries(project_root: str, base: str, landed: str) -> list[dict[str, Any]]:
    """``git diff --name-status`` between base and landed, renames flattened to D + A."""
    if not (_git_is_repo(project_root) and base and landed):
        return []
    out = _git_out(["-c", "core.quotepath=false", "diff", "--name-status", "-z", "--no-renames", base, landed], project_root)
    fields = [f for f in out.split("\x00") if f != ""]
    entries: list[dict[str, Any]] = []
    idx = 0
    while idx + 1 < len(fields):
        status, path = fields[idx], fields[idx + 1]
        idx += 2
        code = str(status or "").strip().upper()[:1]
        if code in ("A", "M", "T", "D"):
            entries.append({"status": code, "paths": [_norm_rel(path)]})
    return entries


def _diff_numstat(project_root: str, base: str, landed: str, limit: int = 400) -> list[dict[str, Any]]:
    if not (_git_is_repo(project_root) and base and landed):
        return []
    out = _git_out(["diff", "--numstat", "--no-renames", base, landed], project_root)
    rows: list[dict[str, Any]] = []
    for line in out.splitlines()[:limit]:
        parts = line.split("\t")
        if len(parts) >= 3:
            rows.append(
                {
                    "path": _norm_rel(parts[2]),
                    "added": int(parts[0]) if parts[0].isdigit() else 0,
                    "deleted": int(parts[1]) if parts[1].isdigit() else 0,
                }
            )
    return rows


def _dirty_under(project_root: str, paths: list[str]) -> dict[str, str]:
    """Working-tree state for exactly ``paths`` (never touches the repo)."""
    if not paths or not _git_is_repo(project_root):
        return {}
    out: dict[str, str] = {}
    for start in range(0, len(paths), 200):
        chunk = paths[start : start + 200]
        res = _git(
            ["-c", "core.quotepath=false", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", "--", *chunk],
            project_root,
        )
        if int(res.returncode or 0) != 0:
            continue
        for item in str(res.stdout or "").split("\x00"):
            if len(item) < 4:
                continue
            code, path = item[:2], item[3:]
            out[_norm_rel(path)] = code
    return out


def _all_dirty(project_root: str) -> dict[str, str]:
    if not _git_is_repo(project_root):
        return {}
    res = _git(["-c", "core.quotepath=false", "status", "--porcelain=v1", "-z", "--untracked-files=all"], project_root)
    if int(res.returncode or 0) != 0:
        return {}
    out: dict[str, str] = {}
    toks = [t for t in str(res.stdout or "").split("\x00") if t]
    idx = 0
    while idx < len(toks):
        item = toks[idx]
        idx += 1
        if len(item) < 4:
            continue
        code, path = item[:2], item[3:]
        if ("R" in code or "C" in code) and idx < len(toks):
            idx += 1  # consume the paired old_path token in porcelain -z rename/copy records
        out[_norm_rel(path)] = code
    return out


def _unstage_paths(project_root: str, paths: list[str]) -> None:
    """Unstage only *paths* so unrelated user-staged edits stay intact in the index."""
    cleaned = [p for p in paths if str(p or "").strip()]
    for start in range(0, len(cleaned), 200):
        chunk = cleaned[start : start + 200]
        _git(["reset", "--quiet", "HEAD", "--", *chunk], project_root)


def _git_identity_args(project_root: str) -> list[str]:
    """A deterministic identity for the undo/revert/harvest commit (never the human's)."""
    name = _git_out(["config", "user.name"], project_root)
    email = _git_out(["config", "user.email"], project_root)
    args: list[str] = []
    if not name:
        args += ["-c", "user.name=hermes-swarm"]
    if not email:
        args += ["-c", "user.email=swarm@localhost"]
    return args


def _record_json_artifact(
    conn: Any,
    scope_id: str,
    name: str,
    payload: Any,
    *,
    producer: str = "swarm",
    artifact_type: str = "report",
    meta: dict[str, Any] | None = None,
) -> int:
    """Store a JSON receipt/manifest as an artifact; returns 0 instead of raising."""
    fn = getattr(_t._bus, "artifact_add", None)
    if not callable(fn):
        return 0
    try:
        body = json.dumps(payload, ensure_ascii=False, indent=2)
        max_body = int(getattr(_t._bus, "MAX_ARTIFACT_BODY", 500_000) or 500_000)
        if len(body) > max_body:
            body = body[: max_body - 40] + '\n{"truncated": true}'
        info = fn(
            conn,
            scope_id,
            producer or "swarm",
            name,
            type_value=artifact_type,
            body=body,
            meta=meta or {},
            mime_type="application/json",
        )
        return int((info or {}).get("id") or 0)
    except Exception as exc:
        _t.logger.debug("scope_lifecycle artifact %s skipped: %s", name, exc)
        return 0


def _verification_rows(conn: Any, root_id: str) -> list[dict[str, Any]]:
    """Verification commands (evidence artifacts) across the swarm tree, exit codes included."""
    rows: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT a.id, a.scope_id, a.name, a.body, a.meta_json, a.producer_session, a.created_ts"
            " FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id"
            " WHERE s.root_swarm_id=? AND a.type='evidence' ORDER BY a.id ASC LIMIT 80",
            (root_id,),
        ).fetchall():
            meta = _t._bus._parse_meta(r["meta_json"]) if hasattr(_t._bus, "_parse_meta") else {}
            if not isinstance(meta, dict):
                meta = {}
            cmd = str(meta.get("cmd") or meta.get("command") or r["name"] or "").strip()
            exit_code = meta.get("exit_code", meta.get("returncode"))
            rows.append(
                {
                    "artifact_id": int(r["id"]),
                    "scope_id": str(r["scope_id"]),
                    "cmd": _redact_secrets(cmd, 300),
                    "exit_code": int(exit_code) if isinstance(exit_code, (int, float)) else None,
                    "summary": _redact_secrets(meta.get("summary") or str(r["body"] or "")[:200], 400),
                    "producer": str(r["producer_session"] or ""),
                    "ts": r["created_ts"],
                }
            )
    return rows


def _verdict_rows(conn: Any, root_id: str) -> list[dict[str, Any]]:
    """Independent verdicts recorded as ``type='verdict'`` artifacts."""
    rows: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT a.id, a.scope_id, a.step_id, a.attempt, a.body, a.meta_json, a.producer_session, a.created_ts"
            " FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id"
            " WHERE s.root_swarm_id=? AND a.type='verdict' ORDER BY a.id ASC LIMIT 120",
            (root_id,),
        ).fetchall():
            meta = _t._bus._parse_meta(r["meta_json"]) if hasattr(_t._bus, "_parse_meta") else {}
            if not isinstance(meta, dict):
                meta = {}
            rows.append(
                {
                    "artifact_id": int(r["id"]),
                    "scope_id": str(r["scope_id"]),
                    "step_id": int(r["step_id"] or 0),
                    "attempt": int(r["attempt"] or 1),
                    "judge": str(meta.get("judge_session") or r["producer_session"] or ""),
                    "verdict": str(meta.get("verdict") or "").upper() or str(r["body"] or "").split(":")[0].upper(),
                    "self_verdict": bool(meta.get("self_verdict")),
                    "verifies": bool(meta.get("verifies", not meta.get("self_verdict"))),
                    "body": _redact_secrets(r["body"] or "", 600),
                    "ts": r["created_ts"],
                }
            )
    return rows


def _scope_cost(conn: Any, root_id: str) -> dict[str, Any]:
    """Unified scope cost/token/call totals from canonical telemetry SSOT (never audit_chain gate blocks)."""
    out = {"cost_usd": 0.0, "cost_status": "unknown", "tokens": 0, "calls": 0}
    # 1. Preferred: runtime_kv['scope_metrics'].forensics.totals (includes Primary + all seats).
    with contextlib.suppress(Exception):
        kv_fn = getattr(_t._bus, "runtime_kv_get", None)
        sm = kv_fn(conn, root_id, "scope_metrics", default={}) if callable(kv_fn) else {}
        if not isinstance(sm, dict) or not sm:
            row = conn.execute(
                "SELECT value_json FROM runtime_kv WHERE scope_id=? AND key='scope_metrics'",
                (root_id,),
            ).fetchone()
            try:
                sm = json.loads(row["value_json"]) if row and row["value_json"] else {}
            except (TypeError, ValueError):
                sm = {}
        fx = sm.get("forensics") if isinstance(sm, dict) else None
        tot = fx.get("totals") if isinstance(fx, dict) else None
        if isinstance(tot, dict):
            t_in = int(tot.get("tokens_in") or 0)
            t_out = int(tot.get("tokens_out") or 0)
            t_cr = int(tot.get("cache_read") or 0)
            t_cw = int(tot.get("cache_write") or 0)
            t_sum = int(tot.get("total_tokens") or (t_in + t_out + t_cr + t_cw))
            c_usd = float(tot.get("reported_cost_usd") or tot.get("cost_usd") or 0.0)
            c_status = str(tot.get("cost_status") or ("priced" if c_usd > 0 else "unknown")).strip().lower()
            n_calls = int(tot.get("domain_tool_calls") or 0) + int(tot.get("protocol_tool_calls") or 0)
            if not n_calls:
                n_calls = int(tot.get("calls") or tot.get("api_calls") or 0)
            if t_sum > 0 or c_usd > 0.0 or n_calls > 0:
                return {"cost_usd": round(c_usd, 6), "cost_status": c_status, "tokens": t_sum, "calls": n_calls}
    # 2. Secondary: scopes.budget_json.usage
    with contextlib.suppress(Exception):
        row = conn.execute("SELECT budget_json FROM scopes WHERE scope_id=?", (root_id,)).fetchone()
        try:
            bj = json.loads(row["budget_json"]) if row and row["budget_json"] else {}
        except (TypeError, ValueError):
            bj = {}
        usage = bj.get("usage") if isinstance(bj, dict) else None
        if isinstance(usage, dict):
            t_sum = int(usage.get("tokens") or 0)
            c_usd = float(usage.get("cost_usd") or 0.0)
            c_status = str(usage.get("cost_status") or ("priced" if c_usd > 0 else "unknown")).strip().lower()
            n_calls = int(usage.get("tool_calls") or usage.get("calls") or 0)
            if t_sum > 0 or c_usd > 0.0 or n_calls > 0:
                return {"cost_usd": round(c_usd, 6), "cost_status": c_status, "tokens": t_sum, "calls": n_calls}
    # 3. Tertiary: member_snapshots rollup (written at close)
    with contextlib.suppress(Exception):
        row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0),"
            " COALESCE(SUM(input_tokens + cached_tokens + cache_write_tokens + output_tokens), 0),"
            " COALESCE(SUM(COALESCE(NULLIF(tool_calls, 0), calls)), 0)"
            " FROM member_snapshots WHERE root_swarm_id=?",
            (root_id,),
        ).fetchone()
        if row is not None:
            c_usd = float(row[0] or 0.0)
            t_sum = int(row[1] or 0)
            n_calls = int(row[2] or 0)
            if t_sum > 0 or c_usd > 0.0 or n_calls > 0:
                return {"cost_usd": round(c_usd, 6), "cost_status": "priced" if c_usd > 0 else "unknown", "tokens": t_sum, "calls": n_calls}
    return out


def _proof_artifact_rows(conn: Any, root_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT a.id, a.name, a.type, a.mime_type, a.byte_size, a.uri, a.meta_json FROM artifacts a"
            " JOIN scopes s ON a.scope_id=s.scope_id WHERE s.root_swarm_id=?"
            " AND a.type IN ('image','screenshot','visual_diff','proof_log','proof_report','video')"
            " ORDER BY a.id DESC LIMIT 12",
            (root_id,),
        ).fetchall():
            meta = _t._bus._parse_meta(r["meta_json"]) if hasattr(_t._bus, "_parse_meta") else {}
            if not isinstance(meta, dict):
                meta = {}
            rows.append(
                {
                    "artifact_id": int(r["id"]),
                    "name": _redact_secrets(r["name"] or "", 120),
                    "type": str(r["type"] or ""),
                    "mime_type": str(r["mime_type"] or meta.get("mime") or ""),
                    "bytes": int(r["byte_size"] or 0),
                    "uri": _redact_secrets(r["uri"] or meta.get("uri") or "", 200),
                }
            )
    return rows


def _extract_run_cmd(conn: Any, root_id: str) -> str:
    """Best-effort compact runnable command from active facts (secret-redacted)."""
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT key, value_json, kind FROM facts"
            " WHERE scope_id IN (SELECT scope_id FROM scopes WHERE root_swarm_id=?)"
            " AND status IN ('active','verified')"
            " ORDER BY (kind='cmd') DESC, id DESC LIMIT 20",
            (root_id,),
        ).fetchall():
            k = str(r["key"] or "").lower()
            kd = str(r["kind"] or "").lower()
            if kd == "cmd" or any(tok in k for tok in ("run_cmd", "run-cmd", "serve_cmd", "serve-cmd", "start_cmd")):
                try:
                    val = json.loads(r["value_json"]) if isinstance(r["value_json"], str) else r["value_json"]
                except (TypeError, ValueError):
                    val = r["value_json"]
                cmd_txt = str(val.get("cmd") or val.get("command") or val) if isinstance(val, dict) else str(val or "")
                cmd_txt = " ".join(cmd_txt.split())
                if cmd_txt:
                    return _redact_secrets(cmd_txt, 220)
    return ""


def _compact_close_receipt(receipt: dict[str, Any], *, receipt_artifact_id: int = 0) -> dict[str, Any]:
    """Build a compact <= 4 KB close echo slice while full receipt stays in artifacts."""
    git = receipt.get("git") if isinstance(receipt.get("git"), dict) else {}
    files = [f for f in (git.get("files") or []) if isinstance(f, dict)]
    checks_raw = [c for c in (receipt.get("checks") or []) if isinstance(c, dict)]
    checks_passed = sum(1 for c in checks_raw if c.get("exit_code") == 0)
    checks_failed = sum(1 for c in checks_raw if isinstance(c.get("exit_code"), int) and c.get("exit_code") != 0)
    verdicts_raw = [v for v in (receipt.get("verdicts") or []) if isinstance(v, dict)]
    verdicts_passed = sum(1 for v in verdicts_raw if str(v.get("verdict") or "").upper() in ("PASS", "APPROVED", "OK"))
    deliverables = [d for d in (receipt.get("deliverables") or []) if isinstance(d, dict)]
    proofs = [p for p in (receipt.get("proof_artifacts") or []) if isinstance(p, dict)]
    az = receipt.get("attention_zones") if isinstance(receipt.get("attention_zones"), dict) else {}
    return {
        "scope_id": str(receipt.get("scope_id") or ""),
        "verified": bool(receipt.get("verified")),
        "receipt_artifact_id": int(receipt_artifact_id or 0),
        "summary": _redact_secrets(receipt.get("summary") or "", 400),
        "space_path": str(receipt.get("space_path") or receipt.get("project_root") or ""),
        "project_root": str(receipt.get("project_root") or ""),
        "deliverables_count": len(deliverables),
        "deliverables": [
            {
                "artifact_id": int(d.get("artifact_id") or 0),
                "name": str(d.get("name") or "")[:120],
                "path": str(d.get("path") or d.get("uri") or d.get("name") or "")[:300],
                "type": str(d.get("type") or ""),
            }
            for d in deliverables[:20]
        ],
        "proof_artifacts": [
            {
                "artifact_id": int(p.get("artifact_id") or 0),
                "name": str(p.get("name") or "")[:80],
                "type": str(p.get("type") or ""),
            }
            for p in proofs[:6]
        ],
        "checks": {
            "total": len(checks_raw),
            "passed": checks_passed,
            "failed": checks_failed,
        },
        "verdicts": {
            "total": len(verdicts_raw),
            "passed": verdicts_passed,
        },
        "run_cmd": str(receipt.get("run_cmd") or "")[:220],
        "cost": dict(receipt.get("cost") or {"cost_usd": 0.0, "tokens": 0, "calls": 0}),
        "elapsed_s": float(receipt.get("elapsed_s") or 0.0),
        "git": {
            "base_sha": str(git.get("base_sha") or "")[:12],
            "landed_sha": str(git.get("landed_sha") or "")[:12],
            "files_count": len(files),
            "files": [str(f.get("path") or "")[:100] for f in files[:8]],
        },
        "attention_zones": {"counts": dict(az.get("counts") or {})} if az else {},
    }


def _elapsed_s(scope: dict[str, Any]) -> float:
    start = float(scope.get("created_ts") or 0.0)
    end = float(scope.get("closed_ts") or 0.0) or time.time()
    return round(max(0.0, end - start), 3) if start else 0.0


def _step_rows(conn: Any, root_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT s.scope_id, s.step_id, s.name, s.role_profile, s.status, s.attempt, s.max_attempts,"
            " s.evidence_cmd, s.lane_key, s.child_session"
            " FROM steps s JOIN scopes c ON c.scope_id=s.scope_id"
            " WHERE c.root_swarm_id=? ORDER BY c.depth ASC, s.scope_id ASC, s.step_id ASC LIMIT 400",
            (root_id,),
        ).fetchall():
            rows.append(
                {
                    "scope_id": str(r["scope_id"]),
                    "step_id": int(r["step_id"]),
                    "name": str(r["name"] or ""),
                    "role_profile": str(r["role_profile"] or ""),
                    "status": str(r["status"] or ""),
                    "attempt": int(r["attempt"] or 1),
                    "max_attempts": int(r["max_attempts"] or 1),
                    "evidence_cmd": _redact_secrets(r["evidence_cmd"] or "", 300),
                    "lane_key": str(r["lane_key"] or ""),
                    "child_session": str(r["child_session"] or ""),
                }
            )
    return rows


_INTERNAL_DELIVERABLE_KINDS = frozenset({"structured_output", "completion_receipt", "scope_digest", "allowed_paths"})


def _is_internal_deliverable_artifact(name: str, path: str, meta: dict[str, Any]) -> bool:
    """True for internal orchestration artifacts or scratch paths that must not appear in Deliverables."""
    clean_name = str(name or "").strip()
    low_name = clean_name.lower()
    if (
        low_name == "completion-receipt.json"
        or low_name.startswith("scope_digest:")
        or low_name.startswith("structured-output-")
    ):
        return True
    kind = str(meta.get("kind") or "").strip().lower()
    source = str(meta.get("source") or "").strip().lower()
    if kind in _INTERNAL_DELIVERABLE_KINDS or source == "allowed_paths":
        return True
    for raw_val in (clean_name, str(path or "").strip()):
        norm = raw_val.replace("\\", "/").lower()
        if "/scratch/" in norm or norm.startswith("scratch/") or norm.endswith("/scratch"):
            return True
    return False


def _anchor_deliverable_path(raw: str, anchor_root: str) -> str:
    """Anchor relative deliverable paths to ``space_path`` / ``project_root`` while leaving URIs/abs paths intact."""
    val = str(raw or "").strip()
    if not val:
        return ""
    low = val.lower()
    if "://" in val or low.startswith(("file:", "http:", "https:")):
        return val
    if os.path.isabs(val) or (len(val) >= 3 and val[1] == ":" and val[2] in ("\\", "/")):
        return val
    root = str(anchor_root or "").strip()
    if not root:
        return val
    return os.path.normpath(os.path.join(root, val))


def _deliverable_rows(conn: Any, root_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT a.id, a.scope_id, a.name, a.type, a.meta_json, a.byte_size FROM artifacts a"
            " JOIN scopes s ON a.scope_id=s.scope_id WHERE s.root_swarm_id=?"
            " AND a.type IN ('file','report','diff','image','screenshot','url','data')"
            " ORDER BY a.id ASC LIMIT 120",
            (root_id,),
        ).fetchall():
            meta = _t._bus._parse_meta(r["meta_json"]) if hasattr(_t._bus, "_parse_meta") else {}
            if not isinstance(meta, dict):
                meta = {}
            raw_name = str(r["name"] or "")
            raw_path = str(meta.get("path") or meta.get("rel_path") or meta.get("uri") or "")
            if _is_internal_deliverable_artifact(raw_name, raw_path, meta):
                continue
            rows.append(
                {
                    "artifact_id": int(r["id"]),
                    "scope_id": str(r["scope_id"]),
                    "name": _redact_secrets(raw_name, 200),
                    "path": _redact_secrets(raw_path, 300),
                    "type": str(r["type"] or ""),
                    "bytes": int(r["byte_size"] or 0),
                    "uri": _redact_secrets(meta.get("uri") or "", 300),
                }
            )
    return rows


def build_completion_receipt(conn: Any, scope_id: str, *, project_root: str = "") -> dict[str, Any]:
    """Structured close receipt: landed files, base→head commits, checks, verdicts, cost, elapsed."""
    facts = git_facts(conn, scope_id, project_root=project_root)
    scope = _t._bus.scope_get(conn, scope_id) or {}
    root_id = facts["root_swarm_id"] or scope_id
    base, landed = facts["base_sha"], facts["landed_sha"]
    proj = facts["project_root"]
    files = _diff_numstat(proj, base, landed) if (base and landed) else []
    # Wave 28.10: the Protected Minority Dissent Box survives on every final receipt.
    dissent_box: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        box_fn = getattr(_t._bus, "review_dissent_box", None)
        if callable(box_fn):
            dissent_box = dict(box_fn(conn, root_id, include_descendants=True) or {})
    # Wave 28.20: anti-gold-plating gate parks unrequested files/prose and the receipt groups
    # every review item into 🔴 Red / 🟡 Yellow / 🟢 Green Attention Zones.
    parked_followups: list[dict[str, Any]] = []
    gold_plating: dict[str, Any] = {}
    gold_fn = getattr(_t._bus, "anti_gold_plating_gate", None)
    if callable(gold_fn):
        with contextlib.suppress(Exception):
            gold_plating = dict(gold_fn(conn, scope_id, changed_files=files, project_root=proj) or {})
            parked_followups = list(gold_plating.get("parked_followups") or [])
    _va_raw = scope.get("vision_anchor_json") or ""
    _va_obj = _t._driver._json_loads(_va_raw, {}) if _va_raw else {}
    _va_goal = str(_va_obj.get("goal") or "") if isinstance(_va_obj, dict) else str(_va_raw)
    _lp_obj = _t._driver._json_loads(scope.get("loop_spec_json") or "", {})
    _space_path = str((_lp_obj.get("space_path") if isinstance(_lp_obj, dict) else "") or proj).strip()
    receipt: dict[str, Any] = {
        "v": 1,
        "scope_id": scope_id,
        "root_swarm_id": root_id,
        "goal": _redact_secrets(_va_goal, 400),
        "state": str(scope.get("state") or ""),
        "summary": _redact_secrets(scope.get("summary") or "", 1200),
        "space_path": _space_path,
        "project_root": proj,
        "git": {
            "base_sha": base,
            "landed_sha": landed,
            "integrate_branch": facts["integrate_branch"],
            "head_sha": facts["head_sha"],
            "branch": facts["branch"],
            "commits": _commit_log(proj, base, landed),
            "files": files,
        },
        "steps": _step_rows(conn, root_id),
        "checks": _verification_rows(conn, root_id),
        "verdicts": _verdict_rows(conn, root_id),
        "deliverables": _deliverable_rows(conn, root_id),
        "proof_artifacts": _proof_artifact_rows(conn, root_id),
        "run_cmd": _extract_run_cmd(conn, root_id),
        "protected_minority_dissent": dissent_box,
        "parked_followups": parked_followups,
        "gold_plating": gold_plating,
        "attention_zones": group_receipt_attention_zones(
            {"git": {"files": files}, "steps": [], "checks": [], "verdicts": [], "deliverables": [], "parked_followups": parked_followups},
            scope_id=scope_id,
            verified=False,
        ),
        "cost": _scope_cost(conn, root_id),
        "elapsed_s": _elapsed_s(scope),
        "generated_ts": time.time(),
    }
    # Group the full receipt (steps/checks/verdicts/deliverables included) once it exists.
    receipt["attention_zones"] = group_receipt_attention_zones(receipt, scope_id=scope_id, verified=False)
    return receipt


def group_receipt_attention_zones(receipt: Any, *, scope_id: str = "", verified: bool = False) -> dict[str, Any]:
    """Group a completion/review receipt into 🔴 Red / 🟡 Yellow / 🟢 Green Attention Zones.

    Delegates to ``bus.attention_zone_receipt`` (Wave 28.20) and degrades to an empty but
    well-formed envelope when the bus module predates the wave.
    """
    fn = getattr(_t._bus, "attention_zone_receipt", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            out = fn(receipt, scope_id=scope_id or (receipt.get("scope_id") if isinstance(receipt, dict) else ""), verified=verified)
            if isinstance(out, dict):
                return out
    return {
        "ok": True,
        "scope_id": str(scope_id or ""),
        "verified": bool(verified),
        "order": ["red", "yellow", "green"],
        "red": [],
        "yellow": [],
        "green": [],
        "zones": {},
        "counts": {"red": 0, "yellow": 0, "green": 0, "total": 0},
        "parked_followups": list((receipt or {}).get("parked_followups") or []) if isinstance(receipt, dict) else [],
        "momentum_chips": [],
    }


def receipt_attention_zones(receipt: Any, *, scope_id: str = "", verified: bool = False) -> dict[str, Any]:
    """Alias for :func:`group_receipt_attention_zones` (receipt-grouping spelling)."""
    return group_receipt_attention_zones(receipt, scope_id=scope_id, verified=verified)


def record_scope_git_landing(
    conn: Any,
    scope_id: str,
    *,
    project_root: str = "",
    base_sha: str = "",
    landed_sha: str = "",
    verified: bool = False,
    promote_toolchain: bool = True,
) -> dict[str, Any]:
    """Persist the landing range for a (usually just-closed) scope and emit its completion receipt.

    Called from close with the *pre-integration* HEAD so the base is exact even for a fast-forward
    land. Also promotes verified per-repo toolchain facts into ``playbooks.db``; a non-verified
    close only records the receipt.
    """
    scope = _t._bus.scope_get(conn, scope_id) or {}
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found"}
    root_id = str(scope.get("root_swarm_id") or scope_id)
    proj = str(project_root or _t._scope_project_root(conn, scope_id) or "").strip()
    base = str(base_sha or "").strip()
    landed = str(landed_sha or "").strip()
    if _git_is_repo(proj):
        landed = _git_rev(proj, landed or "HEAD")
        if not base:
            base = (
                _kv_get(conn, root_id, "base_sha")
                or _merge_queue_base_sha(conn, scope_id)
                or _first_step_base_sha(conn, root_id)
            )
    if base and landed and base != landed:
        _kv_set(conn, root_id, "base_sha", base)
        _kv_set(conn, root_id, "git_base_sha", base)
        _kv_set(conn, root_id, "landed_sha", landed)
        _kv_set(conn, root_id, "integrate_branch", f"swarm/{_git_slug(root_id)}/integrate")
    receipt = build_completion_receipt(conn, scope_id, project_root=proj)
    receipt["verified"] = bool(verified)
    # Wave 28.20: a verified close promotes yellow boilerplate items to the collapsed Green Zone.
    receipt["attention_zones"] = group_receipt_attention_zones(receipt, scope_id=scope_id, verified=bool(verified))
    art_id = _record_json_artifact(
        conn,
        scope_id,
        _RECEIPT_ARTIFACT,
        receipt,
        producer=str(scope.get("owner_session") or "swarm"),
        meta={"verified": bool(verified), "base_sha": base, "landed_sha": landed},
    )
    promoted: dict[str, Any] | None = None
    if promote_toolchain and verified and proj:
        pb = _bus_playbooks()
        promote = getattr(pb, "promote_on_verified_close", None) if pb is not None else None
        if callable(promote):
            with contextlib.suppress(Exception):
                promoted = promote(
                    proj,
                    bus_root=_t._canonical_bus_root_for_conn(conn),
                    scope_id=scope_id,
                    verified=True,
                )
    return {
        "ok": True,
        "scope_id": scope_id,
        "base_sha": base,
        "landed_sha": landed,
        "receipt_artifact_id": art_id,
        "receipt": receipt,
        "playbook": promoted or {},
    }


# ── undo ──────────────────────────────────────────────────────────────────────


def _shadow_git_module() -> Any:
    """Load the dependency-free ``_runner/shadow_git`` module without importing ``_runner``."""
    mod = sys.modules.get("hermes_swarm_shadow_git")
    if mod is not None:
        return mod
    with contextlib.suppress(Exception):
        import importlib.util

        path = Path(__file__).resolve().parent.parent / "_runner" / "shadow_git.py"
        if path.is_file():
            spec = importlib.util.spec_from_file_location("hermes_swarm_shadow_git", str(path))
            if spec is not None and spec.loader is not None:
                loaded = importlib.util.module_from_spec(spec)
                sys.modules["hermes_swarm_shadow_git"] = loaded
                spec.loader.exec_module(loaded)
                return loaded
    with contextlib.suppress(Exception):
        from .._runner import shadow_git as _sg  # type: ignore[import-not-found]

        return _sg
    return None


def _shadow_bus_roots(conn: Any) -> list[str]:
    """Every directory a shadow repository for this database could live under."""
    roots: list[str] = []
    with contextlib.suppress(Exception):
        for row in conn.execute("PRAGMA database_list").fetchall():
            path = str(row[2] or "").strip()
            if path:
                roots.append(os.path.dirname(os.path.abspath(path)))
    env_root = str(os.environ.get("HERMES_SWARM_SHADOW_BUS_ROOT") or "").strip()
    if env_root:
        roots.append(env_root)
    db_env = str(os.environ.get("HERMES_SWARM_DB_PATH") or "").strip()
    if db_env:
        roots.append(os.path.dirname(os.path.abspath(db_env)))
    home = str(os.environ.get("HERMES_HOME") or "").strip()
    if home:
        roots.append(os.path.join(home, "plugin-data", "swarm-bus"))
    seen: set[str] = set()
    out: list[str] = []
    for root in roots:
        key = os.path.normcase(os.path.abspath(root))
        if key in seen:
            continue
        seen.add(key)
        out.append(os.path.abspath(root))
    return out


def _shadow_repo_for(conn: Any, project_root: str) -> dict[str, Any] | None:
    """The registered shadow repository for *project_root*, if this scope ever had one."""
    sg = _shadow_git_module()
    proj = str(project_root or "").strip()
    if sg is None or not proj:
        return None
    found: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        found = sg.find_shadow_repo(proj, bus_roots=_shadow_bus_roots(conn))
    return found if isinstance(found, dict) and found.get("git_dir") else None


def _git_is_repo_root(project_root: str) -> bool:
    """True when *project_root* is itself the top of a work tree, not a folder inside one."""
    proj = str(project_root or "").strip()
    if not proj or not os.path.isdir(proj):
        return False
    if os.path.exists(os.path.join(proj, ".git")):
        return True
    top = _git_out(["rev-parse", "--show-toplevel"], proj)
    return bool(top) and os.path.normcase(os.path.abspath(top)) == os.path.normcase(os.path.abspath(proj))


def _undo_shadow_git(
    conn: Any,
    scope_id: str,
    *,
    project_root: str,
    keep_paths: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any] | None:
    """Restore a non-git project root through its shadow repository (``/swarm undo`` for folders).

    Returns ``None`` when no shadow repository is registered (so the caller can answer its
    usual typed refusal). A plain folder has no commits to protect, so the restore is the
    whole delta against the shadow baseline — including the paths the swarm *added*, which a
    reset alone leaves behind. ``keep_paths`` are carried over byte-for-byte.
    """
    sg = _shadow_git_module()
    proj = str(project_root or "").strip()
    found = _shadow_repo_for(conn, proj)
    if sg is None or found is None:
        return None
    git_dir = str(found.get("git_dir") or "")
    root_id = _scope_root_id(conn, scope_id)
    baseline = ""
    head = ""
    changed: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        baseline = str(sg.baseline_sha(git_dir, proj) or "")
    with contextlib.suppress(Exception):
        status = sg.changed_paths(git_dir, proj) or {}
        head = str(status.get("head") or "")
        changed = dict(status.get("paths") or {})
    target = baseline or head
    result: dict[str, Any] = {
        "ok": False,
        "scope_id": scope_id,
        "project_root": proj,
        "shadow": True,
        "git_dir": git_dir,
        "base_sha": target,
        "landed_sha": head,
        "method": "shadow-restore",
    }
    if not target:
        return {
            **result,
            "error": "shadow repository has no baseline commit to restore",
            "error_code": "no_shadow_baseline",
        }
    paths = sorted(changed)
    keep = {_norm_rel(p) for p in (keep_paths or []) if str(p or "").strip()}
    revert_paths = [p for p in paths if not _kept(p, keep)]
    kept_paths = [p for p in paths if _kept(p, keep)]
    result.update({"paths": revert_paths, "kept_paths": kept_paths, "dirty_paths": paths, "forced": bool(force)})
    if not revert_paths and not kept_paths:
        return {**result, "ok": True, "noop": True, "note": "the folder matches its shadow baseline"}
    if dry_run:
        return {**result, "ok": True, "dry_run": True, "would_restore": revert_paths}

    # Keep means "put these bytes back afterwards": they are read before the reset and
    # rewritten after it, so a kept path survives the restore unchanged.
    keep_blobs: dict[str, bytes] = {}
    for path in kept_paths:
        fp = Path(proj) / path
        with contextlib.suppress(OSError):
            if fp.is_file() and not fp.is_symlink() and fp.stat().st_size <= 4_000_000:
                keep_blobs[path] = fp.read_bytes()
    undone = sg.undo(git_dir, proj, sha=target, keep_paths=kept_paths)
    if not undone.get("ok"):
        return {
            **result,
            "error": f"shadow restore failed: {_redact_secrets(undone.get('error') or 'unknown', 300)}",
            "error_code": "shadow_undo_failed",
        }
    restored_kept: list[str] = []
    for path, blob in keep_blobs.items():
        fp = Path(proj) / path
        with contextlib.suppress(OSError):
            if not fp.exists():
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(blob)
            restored_kept.append(path)
    removed = [str(p) for p in (undone.get("removed") or [])]
    head_after = target
    with contextlib.suppress(Exception):
        head_after = str((sg.changed_paths(git_dir, proj) or {}).get("head") or target)
    receipt = {
        "v": 1,
        "scope_id": scope_id,
        "root_swarm_id": root_id,
        "method": "shadow-restore",
        "shadow": True,
        "git_dir": git_dir,
        "base_sha": target,
        "landed_sha": head,
        "head_after": head_after,
        "restored_paths": revert_paths,
        "removed_paths": removed,
        "kept_paths": restored_kept,
        "forced": bool(force),
        # A plain folder has no committed state, so there is no way to tell an operator edit
        # from a swarm edit; the receipt says so instead of pretending the two are separable.
        "human_edits_detectable": False,
        "ts": time.time(),
    }
    art_id = _record_json_artifact(
        conn,
        scope_id,
        _UNDO_ARTIFACT,
        receipt,
        producer="swarm-undo",
        meta={"method": "shadow-restore", "base_sha": target, "landed_sha": head},
    )
    _kv_set(conn, root_id, "last_undo", receipt)
    try:
        _t._driver._db_write(
            conn,
            lambda: conn.execute(
                "INSERT INTO events(scope_id, event_type, actor, payload_json, ts) VALUES(?, ?, ?, ?, ?)",
                (
                    scope_id,
                    "scope.undo",
                    "swarm-undo",
                    json.dumps({"method": "shadow-restore", "base_sha": target, "landed_sha": head, "reverted_count": len(revert_paths)}),
                    time.time(),
                ),
            ),
        )
    except Exception as _ev_exc:
        _t.logger.warning("scope.undo event insert failed (shadow, %s): %s", scope_id, _ev_exc)
    _t._driver.signal_board_event()
    return {
        **result,
        "ok": True,
        "head_after": head_after,
        "removed": removed,
        "removed_count": len(removed),
        "reverted_count": len(revert_paths),
        "kept_preserved": len(restored_kept),
        "undo_artifact_id": art_id,
    }


def _undo_backup_ref(conn: Any, scope_id: str) -> str:
    root_id = _scope_root_id(conn, scope_id)
    return f"swarm/{_git_slug(root_id)}/undo-backup"


def _kept(path: str, keep: set[str]) -> bool:
    rel = _norm_rel(path)
    if not keep:
        return False
    if rel in keep:
        return True
    return any(rel.startswith(k.rstrip("/") + "/") for k in keep if k)


def _restore_paths_to_base(project_root: str, entries: list[dict[str, Any]]) -> None:
    """Move each reverted path back to ``base`` in index+worktree, leaving anything else alone.

    Paths from ``git diff --name-status`` are repository-relative, so the restore runs at the
    work-tree top — a scope rooted in a subdirectory would otherwise look for
    ``<subdir>/<repo-relative path>`` and silently restore nothing.
    """
    repo = _git_out(["rev-parse", "--show-toplevel"], project_root) or project_root
    for entry in entries:
        code = str(entry.get("status") or "")
        for path in entry.get("paths") or []:
            if code == "A":
                # Added by the swarm: drop it from the index and the working tree.
                _git(["rm", "-f", "--ignore-unmatch", "--quiet", "--", path], repo)
                fp = Path(repo) / path
                with contextlib.suppress(Exception):
                    if fp.is_file() and not fp.is_symlink():
                        fp.unlink()
            else:
                _git(["restore", "--source=HEAD", "--staged", "--worktree", "--", path], repo)


def undo_scope_git(
    conn: Any,
    scope_id: str,
    *,
    keep_paths: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
    project_root: str = "",
) -> dict[str, Any]:
    """Revert only this swarm's landed range, preserving every unrelated dirty change.

    Two honest paths: when ``HEAD`` still equals the recorded ``git_landed_sha`` the branch pointer
    is reset to ``git_base_sha`` (the old tip is parked on ``swarm/<scope>/undo-backup``); when the
    branch has moved on, the exact range is reverse-applied as a revert commit. Both refuse to
    touch a swarm path the operator has uncommitted edits in (unless ``force``) and never touch a
    path outside the landed range.
    """
    facts = git_facts(conn, scope_id, project_root=project_root)
    proj = facts["project_root"]
    base, landed = facts["base_sha"], facts["landed_sha"]
    result: dict[str, Any] = {
        "ok": False,
        "scope_id": scope_id,
        "project_root": proj,
        "base_sha": base,
        "landed_sha": landed,
        "integrate_branch": facts["integrate_branch"],
    }
    if not proj:
        return {**result, "error": "project root is not a git repository", "error_code": "not_a_repo"}
    unborn_repo = bool(_git_is_repo(proj) and not _git_rev(proj, "HEAD"))
    if not _git_is_repo_root(proj) or unborn_repo:
        # Inside a real repository (a scope rooted in one of its subdirectories) the recorded
        # base..landed range still governs, unless the repo is unborn (no HEAD commit yet).
        range_usable = bool(
            (not unborn_repo)
            and _git_is_repo(proj)
            and base
            and landed
            and _git_rev(proj, base)
            and _git_rev(proj, landed)
        )
        if not range_usable:
            # A plain folder or unborn git repo has no HEAD commit: route it to its shadow
            # repository so ``/swarm undo`` restores it cleanly instead of failing.
            shadow = _undo_shadow_git(
                conn,
                scope_id,
                project_root=proj,
                keep_paths=keep_paths,
                force=force,
                dry_run=dry_run,
            )
            if shadow is not None:
                return shadow
            if not _git_is_repo(proj):
                return {**result, "error": "project root is not a git repository", "error_code": "not_a_repo"}
    if not (base and landed):
        return {
            **result,
            "error": "no recorded landing range (git_base_sha → git_landed_sha) for this swarm",
            "error_code": "no_landed_range",
        }
    if base == landed:
        return {**result, "ok": True, "noop": True, "method": "none", "note": "base and landed are identical"}
    if not _git_rev(proj, base) or not _git_rev(proj, landed):
        return {**result, "error": "recorded commit is missing from this repository", "error_code": "unknown_sha"}
    if not _git_ancestor(proj, base, landed):
        return {
            **result,
            "error": "landed is not a descendant of base; refusing to guess a range",
            "error_code": "not_linear",
        }

    keep = {_norm_rel(p) for p in (keep_paths or []) if str(p or "").strip()}
    entries = [e for e in _changed_entries(proj, base, landed) if not any(_kept(p, keep) for p in e["paths"])]
    kept_entries = [e for e in _changed_entries(proj, base, landed) if any(_kept(p, keep) for p in e["paths"])]
    revert_paths = [p for e in entries for p in e["paths"]]
    result["paths"] = revert_paths
    result["kept_paths"] = [p for e in kept_entries for p in e["paths"]]
    if not revert_paths:
        return {**result, "ok": True, "noop": True, "method": "none", "note": "every landed path was kept"}

    dirty_before = _all_dirty(proj)
    dirty_swarm = _dirty_under(proj, revert_paths)
    if dirty_swarm and not force:
        return {
            **result,
            "error": "uncommitted changes in swarm-touched paths; commit/stash them, pass --keep, or force",
            "error_code": "dirty_swarm_paths",
            "dirty_paths": sorted(dirty_swarm),
        }
    unrelated_before = {p: c for p, c in dirty_before.items() if p not in set(revert_paths)}
    result["unrelated_dirty"] = sorted(unrelated_before)
    head_before = facts["head_sha"] or _git_rev(proj, "HEAD")
    branch_before = facts["branch"] or _git_branch(proj)
    backup_ref = _undo_backup_ref(conn, scope_id)
    result.update({"head_before": head_before, "branch": branch_before, "backup_ref": backup_ref})

    if dry_run:
        method = "reset" if head_before == landed else "revert"
        return {**result, "ok": True, "dry_run": True, "method": method}

    if head_before == landed:
        method = "reset"
        if int(_git(["branch", "-f", backup_ref, landed], proj).returncode or 0) != 0:
            return {**result, "error": "could not park the landed tip on a backup ref", "error_code": "backup_failed"}
        if int(_git(["reset", "--soft", base], proj).returncode or 0) != 0:
            return {**result, "error": "git reset --soft failed", "error_code": "reset_failed"}
        _restore_paths_to_base(proj, entries)
        # Do NOT run bare `git reset --quiet` — that unstages unrelated user-staged edits.
        # Only ensure the swarm's reverted paths return cleanly to HEAD (= base) in the index.
        _unstage_paths(proj, revert_paths)
    else:
        if not _git_ancestor(proj, base, head_before) or not _git_ancestor(proj, landed, head_before):
            return {
                **result,
                "error": "HEAD has diverged from the landed range; resolve it manually or reopen the swarm",
                "error_code": "head_drifted",
            }
        # Reverse-apply the exact range using raw bytes (safe for binary, CRLF, and non-ASCII paths).
        patch = _git_bytes(["-c", "core.quotepath=false", "diff", "--binary", "--no-ext-diff", base, landed, "--", *revert_paths], proj)
        patch_bytes = patch.stdout if isinstance(patch.stdout, (bytes, bytearray)) else str(patch.stdout or "").encode("utf-8", errors="replace")
        if int(patch.returncode or 0) != 0 or not bytes(patch_bytes).strip():
            return {**result, "error": "could not build the reverse patch", "error_code": "patch_failed"}
        applied = _git_bytes(["apply", "-R", "--index", "--whitespace=nowarn"], proj, input_bytes=bytes(patch_bytes))
        if int(applied.returncode or 0) != 0:
            _unstage_paths(proj, revert_paths)
            err_txt = (
                applied.stderr.decode("utf-8", errors="replace")
                if isinstance(applied.stderr, (bytes, bytearray))
                else str(applied.stderr or "")
            ) or (
                applied.stdout.decode("utf-8", errors="replace")
                if isinstance(applied.stdout, (bytes, bytearray))
                else str(applied.stdout or "")
            )
            return {
                **result,
                "error": f"clean revert failed: {_redact_secrets(err_txt.strip(), 400)}",
                "error_code": "revert_conflict",
                "dirty_paths": sorted(dirty_swarm),
            }
        method = "revert"
        msg = f"revert(swarm {scope_id}): undo landed work {base[:12]}..{landed[:12]}"
        commit = _git([*_git_identity_args(proj), "commit", "-m", msg], proj)
        if int(commit.returncode or 0) != 0:
            _unstage_paths(proj, revert_paths)
            return {
                **result,
                "error": f"revert applied but the revert commit failed: {_redact_secrets((commit.stderr or commit.stdout or '').strip(), 300)}",
                "error_code": "revert_commit_failed",
            }

    head_after = _git_rev(proj, "HEAD")
    dirty_after = _all_dirty(proj)
    unrelated_after = {p: c for p, c in dirty_after.items() if p not in set(revert_paths)}
    remaining_swarm = {p: c for p, c in dirty_after.items() if p in set(revert_paths)}
    receipt = {
        "v": 1,
        "scope_id": scope_id,
        "root_swarm_id": facts["root_swarm_id"],
        "method": method,
        "base_sha": base,
        "landed_sha": landed,
        "head_before": head_before,
        "head_after": head_after,
        "branch": branch_before,
        "backup_ref": backup_ref,
        "reverted_paths": revert_paths,
        "kept_paths": result["kept_paths"],
        "unrelated_dirty": sorted(unrelated_before),
        "unrelated_dirty_preserved": unrelated_after == unrelated_before,
        "ts": time.time(),
    }
    art_id = _record_json_artifact(
        conn,
        scope_id,
        _UNDO_ARTIFACT,
        receipt,
        producer="swarm-undo",
        meta={"method": method, "base_sha": base, "landed_sha": landed},
    )
    _kv_set(conn, facts["root_swarm_id"], "last_undo", receipt)
    try:
        _t._driver._db_write(
            conn,
            lambda: conn.execute(
                "INSERT INTO events(scope_id, event_type, actor, payload_json, ts) VALUES(?, ?, ?, ?, ?)",
                (
                    scope_id,
                    "scope.undo",
                    "swarm-undo",
                    json.dumps({"method": method, "base_sha": base, "landed_sha": landed, "reverted_count": len(revert_paths)}),
                    time.time(),
                ),
            ),
        )
    except Exception as _ev_exc:
        _t.logger.warning("scope.undo event insert failed (git, %s): %s", scope_id, _ev_exc)
    # Wave 3A: atomically revert any active RSI canary mutations on /swarm undo.
    with contextlib.suppress(Exception):
        try:
            from .._stewards.canary_ledger import rollback_on_undo as _rollback_canaries
        except ImportError:
            from _stewards.canary_ledger import rollback_on_undo as _rollback_canaries  # type: ignore
        _rollback_canaries(conn, project_root=proj, scope_id=scope_id)
    _t._driver.signal_board_event()
    return {
        **result,
        "ok": True,
        "method": method,
        "head_after": head_after,
        "reverted_count": len(revert_paths),
        "unrelated_dirty_preserved": unrelated_after == unrelated_before,
        "unrelated_dirty_after": sorted(unrelated_after),
        "remaining_swarm_dirty": sorted(remaining_swarm),
        "undo_artifact_id": art_id,
    }


def _caller_requested_external() -> bool:
    """Detect ``/swarm undo --external`` when the CLI parser did not forward the flag.

    ``commands._undo_text`` parses ``--external`` into ``flags['unknown']`` (and keeps the raw
    ``rest`` string) but only passes the legacy kwargs to ``undo_scopes``. Reading the immediate
    caller's locals lets the flag work end-to-end without editing the command layer.
    """
    try:
        import inspect

        frame = inspect.currentframe()
        for _ in range(4):
            frame = frame.f_back if frame is not None else None
            if frame is None:
                break
            rest = frame.f_locals.get("rest")
            if isinstance(rest, str) and re.search(r"(?:^|\s)--external(?:\s|$)", rest):
                return True
            flags = frame.f_locals.get("flags")
            if isinstance(flags, dict):
                unknown = [str(x).strip().lower() for x in (flags.get("unknown") or [])]
                if "--external" in unknown or "external" in unknown:
                    return True
    except Exception:
        return False
    return False


def undo_external(
    conn: Any,
    scope_id: str = "",
    *,
    dry_run: bool = False,
    actor_session: str = "host",
    project_root: str = "",
) -> dict[str, Any]:
    """``/swarm undo --external`` — compensate approved Outbox MCP/API/IaC mutations.

    Descriptors are created by ``outbox_batch_approve`` in ``_bus/governance.py``; each one is
    marked compensated exactly once (idempotent), the manifest is recorded as an artifact, and
    the receipt says precisely what was rolled back. Never touches the local git landed range.
    """
    root_id = _scope_root_id(conn, scope_id) or scope_id
    proj = str(project_root or "").strip()
    if not proj:
        with contextlib.suppress(Exception):
            proj = str((git_facts(conn, root_id) or {}).get("project_root") or "").strip()
    list_fn = getattr(_t._bus, "outbox_compensations", None)
    mark_fn = getattr(_t._bus, "outbox_mark_compensated", None)
    descriptors: list[dict[str, Any]] = []
    if callable(list_fn):
        with contextlib.suppress(Exception):
            descriptors = list(list_fn(conn, root_id, pending_only=True) or [])
    if not descriptors:
        scope_row = {
            "ok": True,
            "noop": True,
            "scope_id": scope_id,
            "method": "compensating_external",
            "external": True,
            "dry_run": bool(dry_run),
            "reverted_count": 0,
            "compensated_count": 0,
            "descriptors": [],
            "note": "no approved external outbox mutations need compensation",
        }
        return {
            "ok": True,
            "external": True,
            "method": "compensating_external",
            "noop": True,
            "dry_run": bool(dry_run),
            "compensated_count": 0,
            "reverted_count": 0,
            "descriptors": [],
            "scopes": [scope_row],
        }
    ids = [str(d.get("descriptor_id") or "") for d in descriptors if str(d.get("descriptor_id") or "")]
    mark_res: dict[str, Any] = {}
    if callable(mark_fn):
        with contextlib.suppress(Exception):
            mark_res = dict(
                mark_fn(
                    conn,
                    root_id,
                    ids,
                    dry_run=bool(dry_run),
                    actor_session=actor_session,
                    project_root=proj,
                )
                or {}
            )
    results = list(mark_res.get("descriptors") or [])
    compensated = list(mark_res.get("compensated") or [])
    count = int(mark_res.get("compensated_count") or (0 if dry_run else len(compensated)) or len(results))
    if dry_run:
        count = len(results or descriptors)
    receipt = {
        "v": 1,
        "external": True,
        "scope_id": scope_id,
        "root_swarm_id": root_id,
        "project_root": proj,
        "dry_run": bool(dry_run),
        "descriptors": results or [dict(d, dry_run=bool(dry_run), compensated=not dry_run) for d in descriptors],
        "compensated_count": count,
        "actor_session": str(actor_session or "host"),
        "ts": time.time(),
    }
    art_id = 0
    if not dry_run:
        art_id = _record_json_artifact(
            conn,
            scope_id,
            "external-undo-receipt.json",
            receipt,
            producer="swarm-undo",
            meta={"external": True, "compensated_count": count},
        )
        _kv_set(conn, root_id, "last_external_undo", receipt)
        with contextlib.suppress(Exception):
            _t._driver.signal_board_event()
    scope_row = {
        "ok": True,
        "scope_id": scope_id,
        "method": "compensating_external",
        "external": True,
        "dry_run": bool(dry_run),
        "noop": False,
        "reverted_count": count,
        "compensated_count": count,
        "descriptors": receipt["descriptors"],
        "remaining": int(mark_res.get("remaining") or 0),
        "undo_artifact_id": art_id,
    }
    return {
        **scope_row,
        "ok": True,
        "external": True,
        "scopes": [scope_row],
        "compensated": compensated,
    }


def undo_scopes(
    conn: Any,
    *,
    scope_id: str = "",
    all_scopes: bool = False,
    keep_paths: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
    external: bool = False,
) -> dict[str, Any]:
    """Undo one scope, or every landed scope (``--all``), or compensate external mutations (``--external``)."""
    if external or _caller_requested_external():
        return undo_external(conn, scope_id, dry_run=dry_run)
    if not all_scopes:
        res = undo_scope_git(conn, scope_id, keep_paths=keep_paths, force=force, dry_run=dry_run)
        return {"ok": bool(res.get("ok")), "scopes": [res], **{k: v for k, v in res.items() if k != "ok"}}
    root_id = _scope_root_id(conn, scope_id)
    candidates: list[str] = []
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT scope_id FROM scopes WHERE root_swarm_id=? ORDER BY depth DESC, created_ts DESC",
            (root_id,),
        ).fetchall():
            sid = str(r[0])
            facts = git_facts(conn, sid)
            if facts.get("base_sha") and facts.get("landed_sha") and facts["base_sha"] != facts["landed_sha"]:
                candidates.append(sid)
                continue
            # A non-git scope has no landing range: its "range" is the shadow baseline.
            if facts.get("project_root") and not _git_is_repo_root(facts["project_root"]) and _shadow_repo_for(conn, facts["project_root"]):
                candidates.append(sid)
    results: list[dict[str, Any]] = []
    undone_roots: set[str] = set()
    for sid in candidates:
        facts = git_facts(conn, sid)
        proj = facts["project_root"]
        if proj in undone_roots:
            continue
        res = undo_scope_git(conn, sid, keep_paths=keep_paths, force=force, dry_run=dry_run)
        results.append(res)
        if res.get("ok"):
            undone_roots.add(proj)
    ok = bool(results) and all(bool(r.get("ok")) for r in results)
    return {"ok": ok, "scopes": results, "count": len(results)}


# ── partial harvest ──────────────────────────────────────────────────────────


def _owed_lanes(conn: Any, scope_id: str, covered: set[int]) -> list[dict[str, Any]]:
    """Steps that still owe work but produced no lane branch a harvest could land.

    ``_lane_branches`` can only see lanes that exist (a merge-queue row or a live worktree).
    A lane that died — blocked, skipped, cancelled, still pending — before it ever produced a
    branch is invisible there, so the partial-harvest manifest used to omit it entirely and
    the operator never learned which work was still owed.
    """
    verified_status = {"done", "verified", "passed"}
    owed: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        for step in _t._bus.step_list(conn, scope_id) or []:
            sid = int(step.get("step_id") or 0)
            if not sid or sid in covered:
                continue
            status = str(step.get("status") or "").strip().lower()
            if status in verified_status:
                continue
            role = str(step.get("role_profile") or "").strip().lower()
            if role in ("coordinator", "lead"):
                continue
            owed.append(
                {
                    "branch": "",
                    "lane": str(step.get("name") or step.get("lane_key") or f"step-{sid}"),
                    "step_id": sid,
                    "status": status or "unknown",
                    "queue_state": "no_branch",
                    "reason": (
                        f"lane produced no branch (step status is {status or 'unknown'}); "
                        "its work is still owed and was not landed"
                    ),
                }
            )
    return owed


def _lane_branches(conn: Any, scope_id: str) -> list[dict[str, Any]]:
    """Candidate lane branches with the step status that decides whether they may land."""
    lanes: list[dict[str, Any]] = []
    steps = {int(s["step_id"]): s for s in (_t._bus.step_list(conn, scope_id) or [])}
    rows: list[dict[str, Any]] = []
    mq = getattr(_t._bus, "merge_queue_list", None)
    if callable(mq):
        with contextlib.suppress(Exception):
            rows = [dict(r) for r in (mq(conn, scope_id, limit=200) or [])]
    seen: set[str] = set()
    for r in rows:
        br = str(r.get("branch_name") or "").strip()
        if not br or br in seen:
            continue
        seen.add(br)
        sid = int(r.get("step_id") or 0)
        step = steps.get(sid) or {}
        lanes.append(
            {
                "branch": br,
                "lane": str(r.get("lane_name") or br),
                "step_id": sid,
                "status": str(step.get("status") or r.get("state") or ""),
                "queue_state": str(r.get("state") or ""),
            }
        )
    if not lanes:
        # Fallback: a live worktree's checked-out branch, keyed by its member's step.
        with contextlib.suppress(Exception):
            for m in _t._bus.roster_list(conn, scope_id) or []:
                wt = str(m.get("worktree_path") or "").strip()
                if not wt or not os.path.isdir(wt):
                    continue
                br = _git_branch(wt)
                if not br or br == "HEAD" or br in seen:
                    continue
                seen.add(br)
                st = _t._bus.step_for_session(conn, scope_id, str(m.get("child_session") or "")) or {}
                lanes.append(
                    {
                        "branch": br,
                        "lane": str(m.get("role_name") or br),
                        "step_id": int(st.get("step_id") or 0),
                        "status": str(st.get("status") or ""),
                        "queue_state": "worktree",
                    }
                )
    return lanes


def harvest_partial(
    conn: Any,
    scope_id: str,
    *,
    reason: str = "",
    cancel_rest: bool = True,
    project_root: str = "",
) -> dict[str, Any]:
    """Commit verified lane diffs, then cancel — with an honest manifest of what was not verified.

    Verified = the lane's step reached ``done``/``verified``/``passed`` **and** its branch still
    exists. Everything else (blocked, failed, still pending, conflicting) is parked in the
    manifest as a follow-up item; nothing is silently described as landed. The swarm database is
    left in place for inspection and the manifest is stored as an artifact before the cancel.
    """
    scope = _t._bus.scope_get(conn, scope_id) or {}
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found", "error_code": "not_found"}
    root_id = str(scope.get("root_swarm_id") or scope_id)
    proj = str(project_root or _t._scope_project_root(conn, scope_id) or "").strip()
    verified_status = {"done", "verified", "passed"}
    lanes = _lane_branches(conn, scope_id)
    landed: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    if not _git_is_repo(proj):
        return {
            "ok": False,
            "scope_id": scope_id,
            "error": "project root is not a git repository",
            "error_code": "not_a_repo",
        }
    head_before = _git_rev(proj, "HEAD")
    id_args = _git_identity_args(proj)
    for lane in lanes:
        br = str(lane.get("branch") or "")
        status = str(lane.get("status") or "").lower()
        if status not in verified_status:
            unverified.append({**lane, "reason": f"step status is {status or 'unknown'}, not done/verified"})
            continue
        if not _git_rev(proj, br):
            unverified.append({**lane, "reason": "branch ref is missing"})
            continue
        if _git_ancestor(proj, br, "HEAD"):
            landed.append({**lane, "commit": _git_rev(proj, br), "already_landed": True})
            continue
        merge = _git([*id_args, "merge", "--no-ff", "--no-edit", br], proj)
        if int(merge.returncode or 0) == 0:
            landed.append({**lane, "commit": _git_rev(proj, "HEAD"), "already_landed": False})
            continue
        cf = _git_out(["diff", "--name-only", "--diff-filter=U"], proj)
        cfiles = [ln.strip() for ln in cf.splitlines() if ln.strip()]
        _git(["merge", "--abort"], proj)
        item = {**lane, "reason": "merge conflict", "conflict_files": cfiles}
        conflicts.append(item)
        unverified.append(item)

    head_after = _git_rev(proj, "HEAD")
    # A lane that died before it produced a branch is not in the queue at all, yet its work is
    # still owed: name it in the manifest (and in the backlog below) instead of omitting it.
    covered = {int(lane.get("step_id") or 0) for lane in lanes if int(lane.get("step_id") or 0)}
    unverified.extend(_owed_lanes(conn, scope_id, covered))
    follow_ups: list[dict[str, Any]] = []
    camp_fn = getattr(_t._bus, "campaign_for_scope", None)
    camp = {}
    if callable(camp_fn):
        with contextlib.suppress(Exception):
            camp = camp_fn(conn, scope_id) or {}
    campaign_id = str((camp or {}).get("campaign_id") or "")
    backlog_fn = getattr(_t._bus, "backlog_add", None)
    for item in unverified:
        title = f"[follow-up] {item.get('lane') or item.get('branch')}: {item.get('reason')}"[:240]
        entry = {"title": title, "scope_id": scope_id, "step_id": item.get("step_id", 0), "reason": item.get("reason")}
        if campaign_id and callable(backlog_fn):
            with contextlib.suppress(Exception):
                added = backlog_fn(conn, campaign_id, title=title, priority=0, source="harvest_partial")
                entry["backlog_item_id"] = int((added or {}).get("item_id") or (added or {}).get("id") or 0)
        follow_ups.append(entry)

    manifest = {
        "v": 1,
        "scope_id": scope_id,
        "root_swarm_id": root_id,
        "project_root": proj,
        "head_before": head_before,
        "head_after": head_after,
        "landed": landed,
        "unverified": unverified,
        "conflicts": conflicts,
        "follow_ups": follow_ups,
        "verified_count": len(landed),
        "unverified_count": len(unverified),
        "reason": _redact_secrets(reason or "partial harvest", 500),
        "ts": time.time(),
    }
    art_id = _record_json_artifact(
        conn,
        scope_id,
        _HARVEST_MANIFEST_ARTIFACT,
        manifest,
        producer="swarm-harvest",
        meta={"landed": len(landed), "unverified": len(unverified)},
    )
    if landed:
        _kv_set(conn, root_id, "base_sha", head_before)
        _kv_set(conn, root_id, "landed_sha", head_after)
    cancelled = False
    if cancel_rest:
        cancel_fn = getattr(_t._bus, "scope_cancel", None)
        if callable(cancel_fn):
            with contextlib.suppress(Exception):
                cancel_fn(conn, scope_id, reason=reason or "partial harvest: verified work committed")
                cancelled = True
    _t._driver.signal_board_event()
    return {
        "ok": True,
        "scope_id": scope_id,
        "landed": landed,
        "landed_count": len(landed),
        "unverified": unverified,
        "unverified_count": len(unverified),
        "follow_ups": follow_ups,
        "manifest_artifact_id": art_id,
        "head_before": head_before,
        "head_after": head_after,
        "cancelled": cancelled,
        "swarm_db_kept": True,
    }


# ── proof capsule ────────────────────────────────────────────────────────────


def _replay_command(conn: Any, scope_id: str) -> str:
    seq = 0
    with contextlib.suppress(Exception):
        row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events WHERE scope_id=?", (scope_id,)).fetchone()
        seq = int((row[0] if row else 0) or 0)
    return f"/swarm-replay {scope_id}:{seq}"


def _per_file_diffs(project_root: str, base: str, landed: str, files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in files[:120]:
        path = str(f.get("path") or "")
        if not path:
            continue
        patch = ""
        if _git_is_repo(project_root) and base and landed:
            res = _git(["diff", "--no-ext-diff", base, landed, "--", path], project_root, timeout=20)
            if int(res.returncode or 0) == 0:
                patch = _redact_secrets(res.stdout or "", 12_000)
        out.append({**f, "patch": patch})
    return out


def build_proof_capsule(conn: Any, scope_id: str, *, project_root: str = "") -> dict[str, Any]:
    """Build one self-contained HTML proof capsule (result, steps, verdicts, diffs, cost, replay).

    No external stylesheet, font, image or script is referenced: the file opens standalone in any
    browser with networking off. Every string passes :func:`_redact_secrets` before it is embedded.
    """
    receipt = build_completion_receipt(conn, scope_id, project_root=project_root)
    scope = _t._bus.scope_get(conn, scope_id) or {}
    git_section = dict(receipt.get("git") or {})
    files = list(git_section.get("files") or [])
    diffs = _per_file_diffs(receipt["project_root"], git_section.get("base_sha", ""),
                            git_section.get("landed_sha", ""), files)
    if (not files or not any(str(d.get("patch") or "") for d in diffs)) and receipt.get("project_root"):
        sg = _shadow_git_module()
        if sg is not None:
            try:
                _s_info = _shadow_repo_for(conn, receipt["project_root"]) or {}
                _sg_dir = str(_s_info.get("git_dir") or "") if isinstance(_s_info, dict) else ""
                if _sg_dir and os.path.isdir(_sg_dir):
                    _sg_chg = sg.changed_paths(_sg_dir, receipt["project_root"]) or {}
                    _sg_paths = _sg_chg.get("paths") or {}
                    if not files and isinstance(_sg_paths, dict) and _sg_paths:
                        files = [{"path": str(p), "status": str(st)} for p, st in sorted(_sg_paths.items())]
                        git_section["files"] = files
                        git_section["shadow"] = True
                        git_section.setdefault("head", str(_sg_chg.get("head") or ""))
                    _sg_diff = sg.diff(_sg_dir, receipt["project_root"], max_chars=24_000) or {}
                    _sg_patch = _redact_secrets(str(_sg_diff.get("diff") or ""), 24_000) if _sg_diff.get("ok") else ""
                    if _sg_patch:
                        diffs = [{"path": "(shadow_git)", "status": "M", "patch": _sg_patch}]
            except Exception as _sg_exc:
                _t.logger.warning("build_proof_capsule shadow_git fallback failed (%s): %s", scope_id, _sg_exc)
    receipt["git"] = git_section
    replay_cmd = _replay_command(conn, scope_id)
    capsule = {
        "schema": "hermes-swarm/proof-capsule@1",
        "generated_ts": time.time(),
        "scope_id": scope_id,
        "goal": receipt.get("goal") or "",
        "summary": receipt.get("summary") or "",
        "state": receipt.get("state") or "",
        "verified": bool(
            (scope.get("state") or "") == "closed"
            and any(
                str(v.get("verdict") or "").strip().upper() == "PASS" and not v.get("self_verdict")
                for v in (receipt.get("verdicts") or [])
                if isinstance(v, dict)
            )
        ),
        "elapsed_s": receipt.get("elapsed_s") or 0.0,
        "cost": receipt.get("cost") or {},
        "git": receipt.get("git") or {},
        "steps": receipt.get("steps") or [],
        "verdicts": receipt.get("verdicts") or [],
        "checks": receipt.get("checks") or [],
        "deliverables": receipt.get("deliverables") or [],
        "diffs": diffs,
        "replay_command": replay_cmd,
    }
    data_json = json.dumps(capsule, ensure_ascii=False).replace("</", "<\\/")
    html_doc = _capsule_html(capsule, data_json)
    encoded = html_doc.encode("utf-8")
    if len(encoded) > _CAPSULE_MAX_BYTES:
        # Keep the capsule honest and openable: shed diff bodies first, never the verdicts.
        capsule["diffs"] = [{k: v for k, v in d.items() if k != "patch"} for d in diffs]
        capsule["truncated_diffs"] = True
        data_json = json.dumps(capsule, ensure_ascii=False).replace("</", "<\\/")
        html_doc = _capsule_html(capsule, data_json)
        encoded = html_doc.encode("utf-8")
    sha = hashlib.sha256(encoded).hexdigest()
    return {
        "ok": True,
        "scope_id": scope_id,
        "html": html_doc,
        "data": capsule,
        "sha256": sha,
        "bytes": len(encoded),
        "filename": f"{_CAPSULE_ARTIFACT_PREFIX}{_git_slug(scope_id)}.html",
        "replay_command": replay_cmd,
    }


def _esc(value: Any, limit: int = 4000) -> str:
    return _html.escape(_redact_secrets(value, limit), quote=True)


def _capsule_cost_display(cost: dict[str, Any]) -> str:
    raw = cost.get("cost_usd")
    val = float(raw or 0.0) if raw is not None else 0.0
    status = str(cost.get("cost_status") or ("priced" if val > 0 else "unknown")).strip().lower()
    if val <= 0.0 and status == "unknown":
        return "unpriced"
    return f"${val:.4f}"


def _capsule_html(c: dict[str, Any], data_json: str) -> str:
    git = c.get("git") or {}
    cost = c.get("cost") or {}
    rows = []
    for s in c.get("steps") or []:
        rows.append(
            "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s/%s</td></tr>"
            % (
                _esc(s.get("step_id"), 12),
                _esc(s.get("name"), 120),
                _esc(s.get("role_profile"), 40),
                _esc(s.get("status"), 24),
                _esc(s.get("attempt"), 8),
                _esc(s.get("max_attempts"), 8),
            )
        )
    verdicts = "".join(
        "<li><span class='pill %s'>%s</span> step #%s · judge %s%s</li>"
        % (
            "pass" if (str(v.get("verdict") or "").strip().upper() == "PASS" and not v.get("self_verdict")) else "fail",
            _esc(v.get("verdict"), 12),
            _esc(v.get("step_id"), 12),
            _esc(v.get("judge"), 80),
            " · self-verdict (does not verify)" if v.get("self_verdict") else "",
        )
        for v in c.get("verdicts") or []
    ) or "<li class='muted'>No independent verdict recorded.</li>"
    checks = "".join(
        "<tr><td><code>%s</code></td><td>%s</td><td>%s</td></tr>"
        % (
            _esc(k.get("cmd"), 200),
            "—" if k.get("exit_code") is None else _esc(k.get("exit_code"), 8),
            _esc(k.get("summary"), 300),
        )
        for k in c.get("checks") or []
    ) or "<tr><td colspan='3' class='muted'>No check artifacts recorded.</td></tr>"
    diffs = "".join(
        "<details><summary><code>%s</code> <span class='muted'>+%s −%s</span></summary><pre>%s</pre></details>"
        % (
            _esc(d.get("path"), 200),
            _esc(d.get("added"), 8),
            _esc(d.get("deleted"), 8),
            _esc(d.get("patch") or "(diff body not captured)", 12_000),
        )
        for d in c.get("diffs") or []
    ) or "<p class='muted'>No per-file diffs captured (no git range).</p>"
    deliverables = "".join(
        "<li><code>%s</code> <span class='muted'>%s · %s bytes</span></li>"
        % (_esc(d.get("name"), 200), _esc(d.get("type"), 24), _esc(d.get("bytes"), 16))
        for d in c.get("deliverables") or []
    ) or "<li class='muted'>No deliverable artifacts.</li>"
    commits = "".join(
        "<li><code>%s</code> %s</li>" % (_esc(k.get("sha")[:12], 20), _esc(k.get("summary"), 200))
        for k in git.get("commits") or []
    ) or "<li class='muted'>No commits landed.</li>"
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Swarm proof capsule · {scope}</title>
<style>
:root{{color-scheme:dark}}
*{{box-sizing:border-box}}
body{{margin:0;background:#0b0b0c;color:#e7e7ea;font:14px/1.5 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}}
main{{max-width:1040px;margin:0 auto;padding:32px 20px 64px}}
h1{{font-size:22px;margin:0 0 4px}}
h2{{font-size:14px;text-transform:uppercase;letter-spacing:.08em;color:#9a9aa2;margin:28px 0 10px}}
.muted{{color:#8b8b93}}
.card{{border:1px solid #24242a;border-radius:12px;padding:16px 18px;background:#121216;margin:12px 0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}}
.k{{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:#8b8b93}}
.v{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;word-break:break-all}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
td,th{{text-align:left;padding:6px 8px;border-bottom:1px solid #222228;vertical-align:top}}
th{{color:#9a9aa2;font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.06em}}
code,pre{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}}
pre{{white-space:pre-wrap;word-break:break-word;background:#0d0d10;border:1px solid #222228;border-radius:8px;padding:10px;max-height:420px;overflow:auto}}
ul{{margin:0;padding-left:18px}}
li{{margin:4px 0}}
.pill{{display:inline-block;padding:1px 8px;border-radius:999px;border:1px solid #2c2c34;font-size:11px;font-weight:600}}
.pill.pass{{border-color:#2f6f3f;color:#7ee29b}}
.pill.fail{{border-color:#7a3030;color:#ff9b9b}}
details{{margin:8px 0}}
summary{{cursor:pointer}}
footer{{margin-top:32px;color:#8b8b93;font-size:12px}}
</style></head>
<body><main>
<h1>{goal}</h1>
<p class="muted">{summary}</p>
<div class="card"><div class="grid">
  <div><div class="k">Result</div><div class="v">{state}</div></div>
  <div><div class="k">Verified</div><div class="v">{verified}</div></div>
  <div><div class="k">Elapsed</div><div class="v">{elapsed}</div></div>
  <div><div class="k">Cost</div><div class="v">{cost}</div></div>
  <div><div class="k">Tokens</div><div class="v">{tokens}</div></div>
  <div><div class="k">Range</div><div class="v">{base} → {landed}</div></div>
</div></div>

<h2>Deliverables</h2><div class="card"><ul>{deliverables}</ul></div>

<h2>Landed commits</h2><div class="card"><ul>{commits}</ul></div>

<h2>Steps</h2><div class="card"><table>
<thead><tr><th>#</th><th>Lane</th><th>Role</th><th>Status</th><th>Attempt</th></tr></thead>
<tbody>{rows}</tbody></table></div>

<h2>Independent verdicts</h2><div class="card"><ul>{verdicts}</ul></div>

<h2>Verification commands</h2><div class="card"><table>
<thead><tr><th>Command</th><th>Exit</th><th>Summary</th></tr></thead>
<tbody>{checks}</tbody></table></div>

<h2>Per-file diffs</h2><div class="card">{diffs}</div>

<h2>Replay</h2><div class="card"><pre>{replay}</pre>
<p class="muted">Run this in the owning chat to replay the board at the final sequence.</p></div>

<footer>Self-contained proof capsule · scope {scope} · generated {generated}. No external requests.</footer>
<script type="application/json" id="capsule-data">{data}</script>
</main></body></html>
""".format(
        scope=_esc(c.get("scope_id"), 120),
        goal=_esc(c.get("goal") or c.get("scope_id") or "Swarm proof capsule", 300),
        summary=_esc(c.get("summary") or "(no summary recorded)", 1200),
        state=_esc(c.get("state") or "unknown", 40),
        verified="yes" if c.get("verified") else "no",
        elapsed=f"{float(c.get('elapsed_s') or 0):.1f}s",
        cost=_capsule_cost_display(cost),
        tokens=_esc(cost.get("tokens") or 0, 16),
        base=_esc((git.get("base_sha") or "?")[:12], 20),
        landed=_esc((git.get("landed_sha") or "?")[:12], 20),
        deliverables=deliverables,
        commits=commits,
        rows="".join(rows) or "<tr><td colspan='5' class='muted'>No steps.</td></tr>",
        verdicts=verdicts,
        checks=checks,
        diffs=diffs,
        replay=_esc(c.get("replay_command") or "", 300),
        generated=_esc(time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()), 40),
        data=data_json,
    )


def export_capsule(
    conn: Any,
    scope_id: str,
    *,
    out_dir: str = "",
    project_root: str = "",
    write_file: bool = True,
) -> dict[str, Any]:
    """Build the capsule, write the standalone file, and register it as a gateway-served artifact."""
    built = build_proof_capsule(conn, scope_id, project_root=project_root)
    if not built.get("ok"):
        return built
    html_doc = str(built["html"])
    target_dir = Path(out_dir).expanduser() if str(out_dir or "").strip() else (
        Path(_t._canonical_bus_root_for_conn(conn)) / "capsules"
    )
    path = ""
    if write_file:
        with contextlib.suppress(Exception):
            target_dir.mkdir(parents=True, exist_ok=True)
            fp = target_dir / str(built["filename"])
            fp.write_text(html_doc, encoding="utf-8")
            path = str(fp)
    max_body = int(getattr(_t._bus, "MAX_ARTIFACT_BODY", 500_000) or 500_000)
    body = html_doc if len(html_doc.encode("utf-8")) <= max_body else html_doc[: max_body - 30]
    art_id = 0
    fn = getattr(_t._bus, "artifact_add", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            info = fn(
                conn,
                scope_id,
                "swarm-capsule",
                str(built["filename"]),
                type_value="file",
                body=body,
                meta={
                    "mime": "text/html",
                    "sha256": built["sha256"],
                    "path": path,
                    "replay_command": built["replay_command"],
                    "truncated": bool(len(body) < len(html_doc)),
                },
                mime_type="text/html",
                sha256=built["sha256"],
                byte_size=int(built["bytes"]),
            )
            art_id = int((info or {}).get("id") or 0)
    return {
        "ok": True,
        "scope_id": scope_id,
        "path": path,
        "artifact_id": art_id,
        "filename": built["filename"],
        "sha256": built["sha256"],
        "bytes": built["bytes"],
        "replay_command": built["replay_command"],
        "download_url": (
            f"/api/plugins/hermes-swarm/artifact?artifact_id={art_id}" if art_id else ""
        ),
    }


# ── pause / resume (dashboard card backend) ─────────────────────────────────


def _set_runtime_suspended(scope_id: str, suspended: bool) -> None:
    """Mirror the suspension into the in-process guard table, when a hook module is loaded."""
    pkg = (__package__ or "").rpartition(".")[0]
    for name in (f"{pkg}._hooks.session_maps", "hermes_swarm._hooks.session_maps", "plugin._hooks.session_maps"):
        mod = sys.modules.get(name)
        if mod is None:
            continue
        fn = getattr(mod, "set_scope_suspended", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(scope_id, bool(suspended))
            return


def resume_paused_scope(
    conn: Any,
    scope_id: str,
    *,
    actor_session: str = "",
    reason: str = "",
    wake_coordinator: bool = True,
) -> dict[str, Any]:
    """Clear a scope's suspension (the dashboard resume path) and wake its coordinator.

    This is the same state transition ``hive_scope(action='resume')`` performs, exposed as a plain
    function so the gateway route can call it in-process without going through a tool dispatch.
    """
    scope = _t._bus.scope_get(conn, scope_id) or {}
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found", "error_code": "not_found"}
    state = str(scope.get("state") or "open").strip().lower()
    if state in ("closed", "cancelled"):
        return {"ok": False, "error": f"scope is {state}; resume is not possible", "error_code": "scope_closed"}
    lp_before = _t._driver._json_loads(scope.get("loop_spec_json"), {})
    was_suspended = bool(lp_before.get("suspended")) if isinstance(lp_before, dict) else False
    lp_patch: dict[str, Any] = {
        "suspended": False,
        "primary_unlocked": False,
        "resumed_ts": time.time(),
    }
    if reason:
        lp_patch["resume_reason"] = _redact_secrets(reason, 500)
    patch_fn = getattr(_t._bus, "scope_patch_loop_spec", None)
    if callable(patch_fn):
        lp = patch_fn(conn, scope_id, lp_patch) or dict(lp_patch)
    else:
        lp = dict(lp_before) if isinstance(lp_before, dict) else {}
        lp.update(lp_patch)
        _t._driver._db_write(
            conn,
            lambda: conn.execute(
                "UPDATE scopes SET loop_spec_json = ? WHERE scope_id = ?",
                (json.dumps(lp, ensure_ascii=False), scope_id),
            ),
        )
    resumed_steps: list[dict[str, Any]] = []
    resume_fn = getattr(_t._bus, "scope_resume", None)
    if callable(resume_fn):
        with contextlib.suppress(Exception):
            r_res = resume_fn(
                conn,
                scope_id,
                reason=reason,
                actor_session=actor_session or "owner",
                mark_spec=False,
            )
            if isinstance(r_res, dict):
                resumed_steps = list(r_res.get("resumed_steps") or [])
    worktree_rebase: dict[str, Any] = {}
    rebase_fn = getattr(_t._bus, "rebase_drifted_worktrees", None)
    if callable(rebase_fn):
        with contextlib.suppress(Exception):
            proj_rb = str(lp.get("project_root") or lp.get("cwd") or "").strip()
            head_fn = getattr(_t._bus, "compute_git_commit_sha", None)
            head_rb = ""
            if proj_rb and callable(head_fn):
                with contextlib.suppress(Exception):
                    head_rb = str(head_fn(proj_rb) or "").strip()
            bus_root_fn = getattr(_t, "_bus_root_for_conn", None)
            bus_root = bus_root_fn(conn) if callable(bus_root_fn) else ""
            worktree_rebase = rebase_fn(
                conn,
                scope_id,
                bus_root=bus_root,
                base_ref=head_rb,
            ) or {}
    mute_fn = getattr(_t._bus, "scope_set_watchdog_muted", None)
    if callable(mute_fn):
        with contextlib.suppress(Exception):
            mute_fn(conn, scope_id, False)
    _set_runtime_suspended(scope_id, False)
    root_id = str(scope.get("root_swarm_id") or scope_id)
    woke: list[str] = []
    if wake_coordinator:
        coord_fn = getattr(_t._bus, "latest_scope_coordinator", None)
        coord = {}
        if callable(coord_fn):
            with contextlib.suppress(Exception):
                coord = coord_fn(conn, scope_id) or {}
        if not coord:
            with contextlib.suppress(Exception):
                for m in _t._bus.roster_list(conn, scope_id) or []:
                    if _t._driver.is_coordinator_role(str(m.get("role_profile") or "")) and str(m.get("state") or "") != "retired":
                        coord = dict(m)
                        break
        coord_session = str((coord or {}).get("child_session") or "").strip()
        if coord_session:
            wake = getattr(_t._driver, "wake_teammate", None)
            if callable(wake):
                with contextlib.suppress(Exception):
                    wres = wake(
                        root_id,
                        scope_id,
                        coord_session,
                        "[Scope resumed] The human resumed this swarm from the cockpit. "
                        "Re-read the board and continue the current step.",
                        conn=conn,
                        by_session=actor_session or "owner",
                        reason="scope_resume",
                    )
                    if isinstance(wres, dict) and (wres.get("woke") or wres.get("steered") or wres.get("queued")):
                        woke.append(coord_session)
    _t._driver.signal_board_event()
    with contextlib.suppress(Exception):
        import importlib
        _sb_mod = None
        _pkg_root = (__package__ or "").rpartition(".")[0]
        for _dotted in ([f"{_pkg_root}._runner.sync_baton"] if _pkg_root else []) + ["_runner.sync_baton"]:
            try:
                _sb_mod = importlib.import_module(_dotted)
                break
            except Exception:
                _sb_mod = None
        if _sb_mod is None:
            for _mname, _loaded in list(sys.modules.items()):
                if _mname.endswith("._runner.sync_baton") and _loaded is not None:
                    _sb_mod = _loaded
                    break
        _notify_fn = getattr(_sb_mod, "notify_scope_state_changed", None) if _sb_mod is not None else None
        if callable(_notify_fn):
            _notify_fn(scope_id, reason="resume")
    return {
        "ok": True,
        "scope_id": scope_id,
        "suspended": False,
        "was_suspended": was_suspended,
        "woke": woke,
        "state": state,
        "resumed_steps": resumed_steps,
        **({"worktree_rebase": worktree_rebase} if worktree_rebase else {}),
    }


# ── snapshot export / import ────────────────────────────────────────────────


def _anchor_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip().startswith("{"):
        with contextlib.suppress(Exception):
            val = json.loads(raw)
            return val if isinstance(val, dict) else {}
    return {}


def _sanitize_loop_spec(raw: Any) -> dict[str, Any]:
    lp = _anchor_dict(raw)
    out: dict[str, Any] = {}
    for key, val in lp.items():
        if isinstance(val, str):
            out[key] = _redact_secrets(val, 2000)
        elif isinstance(val, (int, float, bool)) or val is None:
            out[key] = val
        elif isinstance(val, dict):
            out[key] = {k: _redact_secrets(v, 500) if isinstance(v, str) else v for k, v in val.items()}
        elif isinstance(val, list):
            out[key] = [_redact_secrets(v, 500) if isinstance(v, str) else v for v in val]
    return out


def export_snapshot(conn: Any, scope_id: str, *, include_messages: bool = True) -> dict[str, Any]:
    """Portable JSON snapshot of one swarm (scopes, steps, members, verdicts, artifacts, messages)."""
    scope = _t._bus.scope_get(conn, scope_id) or {}
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found", "error_code": "not_found"}
    root_id = str(scope.get("root_swarm_id") or scope_id)
    scope_rows = [dict(r) for r in conn.execute(
        "SELECT * FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC", (root_id,)
    ).fetchall()]
    scopes_out = []
    for r in scope_rows:
        scopes_out.append(
            {
                "scope_id": str(r["scope_id"]),
                "root_swarm_id": str(r.get("root_swarm_id") or ""),
                "parent_scope_id": r.get("parent_scope_id"),
                "parent_step_id": r.get("parent_step_id"),
                "depth": int(r.get("depth") or 0),
                "owner_session": str(r.get("owner_session") or ""),
                "tier": str(r.get("tier") or "B"),
                "state": str(r.get("state") or "open"),
                "summary": _redact_secrets(r.get("summary") or "", 2000),
                "vision_anchor": _anchor_dict(r.get("vision_anchor_json")),
                "plan": _anchor_dict(r.get("plan_json")),
                "loop_spec": _sanitize_loop_spec(r.get("loop_spec_json")),
                "domain_profile": str(r.get("domain_profile") or "auto"),
                "max_members": int(r.get("max_members") or 0),
                "created_ts": r.get("created_ts"),
                "closed_ts": r.get("closed_ts"),
                "closed_by": r.get("closed_by"),
            }
        )
    steps_out = []
    for r in conn.execute(
        "SELECT s.* FROM steps s JOIN scopes c ON c.scope_id=s.scope_id"
        " WHERE c.root_swarm_id=? ORDER BY s.scope_id ASC, s.step_id ASC LIMIT 500",
        (root_id,),
    ).fetchall():
        d = dict(r)
        steps_out.append(
            {
                "scope_id": str(d.get("scope_id")),
                "step_id": int(d.get("step_id") or 0),
                "name": str(d.get("name") or ""),
                "role_profile": str(d.get("role_profile") or "coder"),
                "kind": str(d.get("kind") or "lane"),
                "status": str(d.get("status") or "pending"),
                "attempt": int(d.get("attempt") or 1),
                "max_attempts": int(d.get("max_attempts") or 1),
                "depends_on": _anchor_dict(d.get("depends_on_json")) or [],
                "work_packet": _sanitize_loop_spec(d.get("work_packet_json")),
                "requires_verdict": bool(d.get("requires_verdict")),
                "evidence_cmd": _redact_secrets(d.get("evidence_cmd") or "", 500),
                "lane_key": str(d.get("lane_key") or ""),
                "child_session": str(d.get("child_session") or ""),
            }
        )
    members_out = []
    for r in conn.execute(
        "SELECT r.* FROM roster r JOIN scopes s ON s.scope_id=r.scope_id WHERE s.root_swarm_id=?"
        " ORDER BY r.started_ts ASC LIMIT 200",
        (root_id,),
    ).fetchall():
        d = dict(r)
        members_out.append(
            {
                "scope_id": str(d.get("scope_id")),
                "child_session": str(d.get("child_session") or ""),
                "role_name": str(d.get("role_name") or ""),
                "role_profile": str(d.get("role_profile") or "coder"),
                "parent_session": str(d.get("parent_session") or ""),
                "state": str(d.get("state") or "active"),
                "goal": _redact_secrets(d.get("goal") or "", 600),
                "model": str(d.get("model") or ""),
                "provider": str(d.get("provider") or ""),
            }
        )
    artifacts_out = []
    for r in conn.execute(
        "SELECT a.id, a.scope_id, a.step_id, a.name, a.type, a.body, a.meta_json, a.created_ts"
        " FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id WHERE s.root_swarm_id=?"
        " ORDER BY a.id ASC LIMIT 300",
        (root_id,),
    ).fetchall():
        d = dict(r)
        artifacts_out.append(
            {
                "scope_id": str(d.get("scope_id")),
                "step_id": int(d.get("step_id") or 0),
                "name": _redact_secrets(d.get("name") or "", 200),
                "type": str(d.get("type") or ""),
                "body": _redact_secrets(d.get("body") or "", 4000),
                "meta": _sanitize_loop_spec(d.get("meta_json")),
            }
        )
    messages_out = []
    if include_messages:
        with contextlib.suppress(Exception):
            for r in conn.execute(
                "SELECT m.* FROM messages m JOIN scopes s ON s.scope_id=m.scope_id WHERE s.root_swarm_id=?"
                " ORDER BY m.id DESC LIMIT ?",
                (root_id, _SNAPSHOT_MAX_MESSAGES),
            ).fetchall():
                d = dict(r)
                messages_out.append(
                    {
                        "scope_id": str(d.get("scope_id")),
                        "sender_name": str(d.get("sender_name") or ""),
                        "kind": str(d.get("kind") or "info"),
                        "body": _redact_secrets(d.get("body") or "", 4000),
                        "ts": d.get("ts"),
                    }
                )
    snapshot = {
        "schema": _SNAPSHOT_SCHEMA,
        "exported_ts": time.time(),
        "source": {"root_swarm_id": root_id, "scope_id": scope_id},
        "root": scopes_out[0] if scopes_out else {},
        "scopes": scopes_out,
        "steps": steps_out,
        "members": members_out,
        "artifacts": artifacts_out,
        "messages": messages_out,
        "counts": {
            "scopes": len(scopes_out),
            "steps": len(steps_out),
            "members": len(members_out),
            "artifacts": len(artifacts_out),
            "messages": len(messages_out),
        },
    }
    return {"ok": True, "snapshot": snapshot, "scope_id": scope_id, "counts": snapshot["counts"]}


def import_snapshot(
    conn: Any,
    snapshot: Any,
    *,
    owner_session: str = "",
    new_scope_id: str = "",
    project_root: str = "",
) -> dict[str, Any]:
    """Recreate a swarm from :func:`export_snapshot` output under a new scope id.

    Import is deliberately additive: it never writes into the source scope's rows, never re-runs a
    verifier, and never claims a lane's old branch/worktree. Artifacts are restored as metadata +
    redacted body so a diff still reads, and messages are restored as one ``imported-messages``
    artifact instead of being re-posted (an import must not wake a coordinator).
    """
    if not isinstance(snapshot, dict) or str(snapshot.get("schema") or "") != _SNAPSHOT_SCHEMA:
        return {"ok": False, "error": f"snapshot schema must be {_SNAPSHOT_SCHEMA!r}", "error_code": "bad_schema"}
    root_src = snapshot.get("root") or {}
    owner = str(owner_session or root_src.get("owner_session") or "").strip()
    if not owner:
        return {"ok": False, "error": "owner_session is required to import", "error_code": "no_owner"}
    src_id = str(root_src.get("scope_id") or (snapshot.get("source") or {}).get("scope_id") or "swarm")
    new_id = str(new_scope_id or "").strip() or f"{_git_slug(src_id)}-copy-{hashlib.sha1(str(time.time()).encode()).hexdigest()[:6]}"
    if _t._bus.scope_get(conn, new_id):
        return {"ok": False, "error": f"scope {new_id!r} already exists", "error_code": "scope_exists"}
    id_map: dict[str, str] = {}
    loop_spec = _sanitize_loop_spec(root_src.get("loop_spec"))
    if project_root:
        loop_spec["project_root"] = str(project_root)
        loop_spec["cwd"] = str(project_root)
    try:
        _t._bus.scope_open(
            conn,
            root_swarm_id=new_id,
            scope_id=new_id,
            owner_session=owner,
            tier=str(root_src.get("tier") or "B"),
            vision_anchor=root_src.get("vision_anchor") or {"goal": "Imported swarm"},
            plan_json=root_src.get("plan") or {},
            loop_spec=loop_spec,
            domain_profile=str(root_src.get("domain_profile") or "auto"),
        )
    except Exception as exc:
        return {"ok": False, "error": f"scope_open failed: {exc}", "error_code": "import_failed"}
    id_map[str(root_src.get("scope_id") or src_id)] = new_id
    for sc in snapshot.get("scopes") or []:
        if not isinstance(sc, dict):
            continue
        old = str(sc.get("scope_id") or "")
        if not old or old in id_map:
            continue
        parent_old = str(sc.get("parent_scope_id") or "")
        parent_new = id_map.get(parent_old)
        if parent_old and not parent_new:
            continue
        child_new = f"{new_id}:{_git_slug(old.split(':')[-1])[:24]}"
        with contextlib.suppress(Exception):
            _t._bus.scope_open(
                conn,
                root_swarm_id=new_id,
                parent_scope_id=parent_new,
                scope_id=child_new,
                owner_session=owner,
                tier=str(sc.get("tier") or "B"),
                vision_anchor=sc.get("vision_anchor") or {},
                plan_json=sc.get("plan") or {},
                loop_spec=_sanitize_loop_spec(sc.get("loop_spec")),
                domain_profile=str(sc.get("domain_profile") or "auto"),
            )
            id_map[old] = child_new
    imported_steps = 0
    for st in snapshot.get("steps") or []:
        if not isinstance(st, dict):
            continue
        old_scope = str(st.get("scope_id") or "")
        new_scope = id_map.get(old_scope)
        if not new_scope:
            continue
        try:
            new_step = _t._bus.step_create(
                conn,
                new_scope,
                name=str(st.get("name") or ""),
                role_profile=str(st.get("role_profile") or "coder"),
                kind=str(st.get("kind") or "lane"),
                max_attempts=int(st.get("max_attempts") or 1),
                work_packet=st.get("work_packet") or {},
                requires_verdict=1 if st.get("requires_verdict") else 0,
                evidence_cmd=str(st.get("evidence_cmd") or ""),
                lane_key=str(st.get("lane_key") or "") or None,
            )
        except Exception:
            continue
        imported_steps += 1
        status = str(st.get("status") or "pending")
        attempt_val = max(1, int(st.get("attempt") or 1))
        try:
            _t._driver._db_write(
                conn,
                lambda _st=status, _att=attempt_val, _sc=new_scope, _sid=int(new_step): conn.execute(
                    "UPDATE steps SET status=?, attempt=? WHERE scope_id=? AND step_id=?",
                    (_st, _att, _sc, _sid),
                ),
            )
        except Exception as exc:
            _t.logger.warning("import_snapshot step status update failed for %s#%s: %s", new_scope, new_step, exc)
    imported_members = 0
    for m in snapshot.get("members") or []:
        if not isinstance(m, dict):
            continue
        new_scope = id_map.get(str(m.get("scope_id") or ""))
        if not new_scope:
            continue
        child = str(m.get("child_session") or "")
        if not child:
            continue
        with contextlib.suppress(Exception):
            _t._bus.roster_upsert(
                conn,
                new_scope,
                f"import-{_git_slug(child)[:32]}-{imported_members}",
                role_name=str(m.get("role_name") or ""),
                role_profile=str(m.get("role_profile") or "coder"),
                parent_session=str(m.get("parent_session") or ""),
                state=str(m.get("state") or "retired") if str(m.get("state") or "") != "active" else _t._bus.STATE_ACTIVE,
                goal=str(m.get("goal") or ""),
                model=str(m.get("model") or ""),
                provider=str(m.get("provider") or ""),
            )
            imported_members += 1
    imported_artifacts = 0
    add_fn = getattr(_t._bus, "artifact_add", None)
    if callable(add_fn):
        for a in snapshot.get("artifacts") or []:
            if not isinstance(a, dict):
                continue
            new_scope = id_map.get(str(a.get("scope_id") or ""))
            if not new_scope:
                continue
            with contextlib.suppress(Exception):
                add_fn(
                    conn,
                    new_scope,
                    "snapshot-import",
                    str(a.get("name") or "imported-artifact"),
                    type_value=str(a.get("type") or "note") if str(a.get("type") or "") in _t._bus.ARTIFACT_TYPES else "note",
                    body=str(a.get("body") or ""),
                    meta={**(a.get("meta") or {}), "imported": True},
                )
                imported_artifacts += 1
    if snapshot.get("messages"):
        _record_json_artifact(
            conn,
            new_id,
            "imported-messages.json",
            {"messages": snapshot.get("messages") or []},
            producer="snapshot-import",
            meta={"imported": True, "count": len(snapshot.get("messages") or [])},
        )
    root_state = str(root_src.get("state") or "").strip().lower()
    if root_state in ("closed", "cancelled"):
        with contextlib.suppress(Exception):
            conn.execute(
                "UPDATE scopes SET state=?, closed_ts=COALESCE(closed_ts, ?), closed_by=?, summary=?"
                " WHERE scope_id=?",
                (root_state, root_src.get("closed_ts") or time.time(), str(root_src.get("closed_by") or ""),
                 str(root_src.get("summary") or ""), new_id),
            )
    with contextlib.suppress(Exception):
        conn.commit()
    with contextlib.suppress(Exception):
        sync_fn = getattr(_t._bus, "catalog_sync_scope", None)
        if callable(sync_fn):
            sync_fn(conn, new_id, state=root_state or "open", project_root=project_root)
    _t._driver.signal_board_event()
    return {
        "ok": True,
        "scope_id": new_id,
        "source_scope_id": src_id,
        "scopes": len(id_map),
        "steps": imported_steps,
        "members": imported_members,
        "artifacts": imported_artifacts,
        "imported_messages": len(snapshot.get("messages") or []),
    }


# --------------------------------------------------------------------------- #
# Wave 4B — first-class CLI & human steering (UX-01..03, 05, 06, 09)
#
# The terminal is a first-class surface: every human verb the Desktop cockpit
# offers (answer, approve, reject, fork, retire, nudge, pin, pod control and a
# mid-flight course correction) is available from `/swarm ...`, and a plain chat
# reply can settle a `needs_you` question through Primary. Nothing here raises:
# each entry point returns a structured dict, and the command layer renders it.
# --------------------------------------------------------------------------- #

_COURSE_CORRECTION_TAG = "[Course Correction]"
_LANE_STEER_MAX = 4000


def _open_swarm_or_error(conn: Any, scope_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """``(scope_row, None)`` for a running swarm, else ``({}, error_payload)``."""
    scope = _t._bus.scope_get(conn, scope_id) if scope_id else None
    if not scope:
        return {}, {
            "ok": False,
            "error": f"swarm {scope_id!r} not found",
            "error_code": "not_found",
            "scope_id": scope_id,
        }
    state = str(scope.get("state") or "open").strip().lower()
    if state != "open" or scope.get("closed_ts"):
        return {}, {
            "ok": False,
            "error": f"swarm {scope_id!r} is not running (state: {state or 'closed'})",
            "error_code": "not_open",
            "scope_id": scope_id,
            "state": state,
        }
    return dict(scope), None


def lane_members(conn: Any, scope_id: str, ref: str, *, include_retired: bool = False) -> list[dict[str, Any]]:
    """Members matching ``@lane``/role name/lane key (never another scope's roster)."""
    key = str(ref or "").strip().lstrip("@").strip().lower()
    if not key:
        return []
    out: list[dict[str, Any]] = []
    for m in _t._bus.roster_list(conn, scope_id) or []:
        state = str(m.get("state") or "").strip().lower()
        if state == "retired" and not include_retired:
            continue
        names = {
            str(m.get("role_name") or "").strip().lower(),
            str(m.get("child_session") or "").strip().lower(),
        }
        if key in names or (len(key) >= 6 and any(n.endswith(key) for n in names if n)):
            out.append(dict(m))
    return out


def _member_pods(conn: Any, scope_id: str, member: dict[str, Any]) -> set[str]:
    """Pod/workstream labels a member answers to (role name, lane key, packet workstream)."""
    pods: set[str] = set()
    rn = str(member.get("role_name") or "").strip().lower()
    if rn:
        pods.add(rn)
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT lane_key, work_packet_json FROM steps WHERE scope_id=? AND child_session=?",
            (scope_id, str(member.get("child_session") or "")),
        ).fetchall():
            lane = str(r["lane_key"] or "").strip().lower()
            if lane:
                pods.add(lane)
            pkt = _t._driver._json_loads(r["work_packet_json"], {})
            workstream = str((pkt or {}).get("workstream") or "").strip().lower()
            if workstream:
                pods.add(workstream)
    return {p for p in pods if p}


def steer_lane(
    conn: Any,
    scope_id: str,
    ref: str,
    message: str,
    *,
    ctx: Any = None,
    by_session: str = "",
    kind: str = "steer",
    urgency: str = "high",
    answer_open_decision: bool = True,
) -> dict[str, Any]:
    """Post a steer to one lane (or pod) and wake it — the CLI's `nudge`/`reply @lane`."""
    scope, err = _open_swarm_or_error(conn, scope_id)
    if err:
        return err
    body = _redact_secrets(str(message or "").strip(), _LANE_STEER_MAX)
    if not body:
        return {"ok": False, "error": "a message is required", "error_code": "invalid_param"}
    members = lane_members(conn, scope_id, ref)
    if not members:
        return {
            "ok": False,
            "error": f"no teammate called @{str(ref or '').lstrip('@')} in this swarm",
            "error_code": "not_found",
            "scope_id": scope_id,
            "next": "/swarm status --verbose lists the lanes; /swarm nudge @<lane> <message>",
        }
    root_id = str(scope.get("root_swarm_id") or scope_id)
    by = by_session or str(scope.get("owner_session") or "") or "owner"
    steered: list[dict[str, Any]] = []
    resolved: list[int] = []
    for m in members:
        sid = str(m.get("child_session") or "").strip()
        if not sid or sid == by:
            continue
        name = str(m.get("role_name") or sid).lstrip("@")
        msg_id = bseq = 0
        post = getattr(_t._bus, "post_msg", None)
        if callable(post):
            with contextlib.suppress(Exception):
                ref_obj = post(
                    conn,
                    scope_id,
                    sender_session=by,
                    sender_name="you",
                    kind=kind,
                    body=body,
                    to_session=sid,
                    urgency=urgency,
                    parse_mentions=False,
                )
                msg_id, bseq = _t._driver._unpack_msg_ref(ref_obj)
        wake = {}
        with contextlib.suppress(Exception):
            wake = _t._driver.wake_teammate(
                root_id,
                scope_id,
                sid,
                body[:1200],
                ctx=ctx,
                conn=conn,
                by_session=by,
                reason="human_steer",
                bypass_breaker=True,
            )
        # A lane parked on a decision must be unblocked, not just pinged.
        if answer_open_decision:
            with contextlib.suppress(Exception):
                step = next(
                    (
                        r
                        for r in conn.execute(
                            "SELECT step_id, escalation_json FROM steps WHERE scope_id=? AND child_session=?",
                            (scope_id, sid),
                        ).fetchall()
                        if str(
                            (_t._driver._json_loads(r["escalation_json"], {}) or {}).get("state") or ""
                        ).lower()
                        == "open"
                    ),
                    None,
                )
                if step is not None:
                    res = _t._bus.escalation_resolve(conn, scope_id, int(step["step_id"]), by, body)
                    if isinstance(res, dict) and res.get("ok") is not False:
                        resolved.append(int(step["step_id"]))
        steered.append(
            {
                "lane": name,
                "session_id": sid,
                "message_id": msg_id,
                "board_seq": bseq,
                "woke": bool(wake.get("woke") or wake.get("ok")),
            }
        )
    with contextlib.suppress(Exception):
        _t._driver.signal_board_event()
    return {
        "ok": bool(steered),
        "scope_id": scope_id,
        "steered": steered,
        "count": len(steered),
        "resolved_step_ids": resolved,
        **({"error": "no lane to steer"} if not steered else {}),
    }


def _find_open_decision(conn: Any, scope_id: str, ref: Any) -> dict[str, Any] | None:
    """The unresolved ``need_decision`` message a ``#id``/seq refers to, if any."""
    try:
        num = int(str(ref).lstrip("#"))
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return None
    for sql in (
        "SELECT id, board_seq, sender_session, body FROM messages WHERE scope_id=? AND kind='need_decision'"
        " AND resolved_ts IS NULL AND (id=? OR board_seq=?) ORDER BY id DESC LIMIT 1",
        "SELECT id, board_seq, sender_session, body FROM messages WHERE scope_id=? AND kind='need_decision'"
        " AND (id=? OR board_seq=?) ORDER BY id DESC LIMIT 1",
    ):
        with contextlib.suppress(Exception):
            row = conn.execute(sql, (scope_id, num, num)).fetchone()
            if row is not None:
                return dict(row)
    return None


def resolve_decision(
    conn: Any,
    scope_id: str,
    ref: Any,
    answer: str,
    *,
    ctx: Any = None,
    session_id: str = "",
) -> dict[str, Any]:
    """Answer an open `needs_you` decision (by ``#id``/seq) and wake the blocked lane."""
    scope, err = _open_swarm_or_error(conn, scope_id)
    if err:
        return err
    text = _redact_secrets(str(answer or "").strip(), _LANE_STEER_MAX)
    if not text:
        return {"ok": False, "error": "an answer is required", "error_code": "invalid_param"}
    row = _find_open_decision(conn, scope_id, ref)
    if row is None:
        return {
            "ok": False,
            "error": f"no open question #{str(ref).lstrip('#')} in this swarm",
            "error_code": "not_found",
            "scope_id": scope_id,
            "next": "/swarm status lists what needs you; /swarm reply #<id> <answer>",
        }
    impl = _resolve_escalation_msg_impl()
    if impl is None:
        return {"ok": False, "error": "escalation resolver unavailable", "error_code": "unsupported"}
    raw = impl(conn, scope, scope_id, session_id or str(scope.get("owner_session") or ""), int(row["id"]), text, ctx=ctx)
    data = raw
    if isinstance(raw, str):
        with contextlib.suppress(Exception):
            data = json.loads(raw)
    if not isinstance(data, dict):
        data = {"ok": False, "error": str(raw)[:300]}
    if data.get("ok") is False:
        return {**data, "scope_id": scope_id, "error_code": data.get("error_code") or "resolve_failed"}
    return {
        "ok": True,
        "scope_id": scope_id,
        "message_id": int(data.get("message_id") or row["id"]),
        "board_seq": int(row.get("board_seq") or 0) or int(row["id"] or 0),
        "answer": text,
        "asked_by": str(row.get("sender_session") or ""),
    }


def _resolve_escalation_msg_impl() -> Any:
    """The messaging resolver, imported lazily so the command layer never hard-fails."""
    try:
        from .messaging import _resolve_escalation_msg_impl as impl

        return impl
    except Exception:
        pass
    try:
        from _tools.messaging import _resolve_escalation_msg_impl as impl  # type: ignore[no-redef]

        return impl
    except Exception:
        return None


def retire_lane(
    conn: Any,
    scope_id: str,
    ref: str,
    *,
    reason: str = "",
    ctx: Any = None,
    by_session: str = "",
) -> dict[str, Any]:
    """Stand one teammate down from the terminal (it never touches other swarms)."""
    scope, err = _open_swarm_or_error(conn, scope_id)
    if err:
        return err
    if str(by_session or "").strip():
        canon_by = _t._canonical_session(conn, scope_id, by_session)
        if not _is_scope_retire_authority(conn, scope_id, scope, by_session, canon_by):
            return {
                "ok": False,
                "error": "Only Primary (root owner), @coordinator, or the scope lead may retire teammates; peer workers cannot retire sibling seats.",
                "error_code": "unauthorized",
                "scope_id": scope_id,
            }
    members = lane_members(conn, scope_id, ref)
    if not members:
        return {
            "ok": False,
            "error": f"no teammate called @{str(ref or '').lstrip('@')} in this swarm",
            "error_code": "not_found",
            "scope_id": scope_id,
        }
    note = _redact_secrets(str(reason or "").strip(), 1000) or "retired by the owner from the CLI"
    retired: list[str] = []
    already: list[str] = []
    retire_fn = getattr(_t._bus, "roster_retire", None)
    retire_kw: dict[str, Any] = {"summary": note}
    if callable(retire_fn) and _t._BUS_CAPS.has(retire_fn, "step_disposition"):
        retire_kw["step_disposition"] = "skip"
    for m in members:
        sid = str(m.get("child_session") or "").strip()
        if not sid:
            continue
        name = str(m.get("role_name") or sid).lstrip("@")
        if str(m.get("state") or "").lower() == "retired":
            already.append(name)
            continue
        ok = False
        with contextlib.suppress(Exception):
            if callable(retire_fn):
                ok = bool(retire_fn(conn, scope_id, sid, **retire_kw))
        if ok:
            retired.append(name)
    with contextlib.suppress(Exception):
        _t._driver.signal_board_event()
    return {
        "ok": bool(retired or already),
        "scope_id": scope_id,
        "retired": retired,
        "already_retired": already,
        "reason": note,
        **({"error": "already retired"} if (not retired and already) else {}),
    }


def pod_command(
    conn: Any,
    scope_id: str,
    action: str,
    label: str = "",
    message: str = "",
    *,
    ctx: Any = None,
    by_session: str = "",
) -> dict[str, Any]:
    """``pause``/``resume``/``steer``/``list`` one pod (workstream group) from the CLI."""
    scope, err = _open_swarm_or_error(conn, scope_id)
    if err:
        return err
    act = str(action or "").strip().lower()
    pod = str(label or "").strip().lstrip("@")
    set_paused = getattr(_t._bus, "pod_set_paused", None)
    list_paused = getattr(_t._bus, "pod_list_paused", None)
    if act == "list":
        paused = list(list_paused(conn, scope_id) or []) if callable(list_paused) else []
        return {"ok": True, "scope_id": scope_id, "paused_pods": paused}
    if act in ("pause", "resume", "hold", "unhold"):
        if not pod or not callable(set_paused):
            return {"ok": False, "error": "a pod name is required", "error_code": "invalid_param"}
        want_paused = act in ("pause", "hold")
        res = set_paused(conn, scope_id, pod, want_paused)
        if not isinstance(res, dict) or res.get("ok") is False:
            return {
                "ok": False,
                "error": str((res or {}).get("error") or "pod update failed"),
                "error_code": "pod_failed",
                "scope_id": scope_id,
            }
        with contextlib.suppress(Exception):
            _t._driver.signal_board_event()
        return {
            "ok": True,
            "scope_id": scope_id,
            "pod": pod,
            "paused": want_paused,
            "paused_pods": list(res.get("paused_pods") or []),
        }
    if act == "steer":
        if not message.strip():
            return {"ok": False, "error": "a message is required to steer a pod", "error_code": "invalid_param"}
        targets: list[dict[str, Any]] = []
        for m in _t._bus.roster_list(conn, scope_id) or []:
            if str(m.get("state") or "").lower() == "retired":
                continue
            if pod.lower() in _member_pods(conn, scope_id, dict(m)):
                targets.append(dict(m))
        steered: list[dict[str, Any]] = []
        for m in targets:
            res = steer_lane(
                conn,
                scope_id,
                str(m.get("role_name") or m.get("child_session") or ""),
                message,
                ctx=ctx,
                by_session=by_session,
                answer_open_decision=False,
            )
            steered.extend(res.get("steered") or [])
        if not targets:
            # No member owns the label yet: leave a pinned steer on the board for the pod.
            body = f"[pod {pod}] {message.strip()}"
            with contextlib.suppress(Exception):
                _t._bus.post_msg(
                    conn,
                    scope_id,
                    sender_session=by_session or "owner",
                    sender_name="you",
                    kind="steer",
                    body=body[:_LANE_STEER_MAX],
                    pin=True,
                    urgency="high",
                    parse_mentions=False,
                )
            return {
                "ok": True,
                "scope_id": scope_id,
                "pod": pod,
                "steered": [],
                "count": 0,
                "broadcast": True,
            }
        with contextlib.suppress(Exception):
            _t._driver.signal_board_event()
        return {"ok": bool(steered), "scope_id": scope_id, "pod": pod, "steered": steered, "count": len(steered)}
    return {
        "ok": False,
        "error": "action must be one of: pause, resume, steer, list",
        "error_code": "invalid_param",
    }


def _course_correction_body(
    goal: str,
    previous_goal: str,
    cancelled: list[dict[str, Any]],
    preserved: list[dict[str, Any]],
) -> str:
    lines = [
        f"{_COURSE_CORRECTION_TAG} The goal changed mid-flight — new goal:",
        goal.strip()[:4000],
    ]
    if previous_goal and previous_goal.strip() and previous_goal.strip() != goal.strip():
        lines += ["", f"Previous goal (context only, no longer the target):", previous_goal.strip()[:1200]]
    if preserved:
        lines += [
            "",
            "Kept (already done, still counts): "
            + ", ".join(f"#{p['step_id']} {p['name']}" for p in preserved[:8]),
        ]
    if cancelled:
        lines += [
            "Cancelled (not started, will be replanned): "
            + ", ".join(f"#{c['step_id']} {c['name']}" for c in cancelled[:8]),
        ]
    lines += [
        "",
        "@coordinator: replan the remaining work for the new goal, keep the done steps, "
        "and post the new plan (hive_task / hive_spawn) before more lanes start.",
    ]
    return "\n".join(line for line in lines if line is not None)[:6000]


def course_correct_scope(
    conn: Any,
    scope_id: str,
    new_goal: str,
    *,
    ctx: Any = None,
    actor_session: str = "",
    reason: str = "",
    cancel_pending: bool = True,
    wake: bool = True,
) -> dict[str, Any]:
    """UX-03: re-aim a running swarm without losing the work already done.

    1. rewrite ``vision_anchor`` (previous goal kept for context, ``replan_requested``)
    2. cancel *unstarted* pending steps (attempt 1, no lane) — completed work is untouched
    3. broadcast a pinned ``[Course Correction]`` steer and wake @coordinator + live lanes
    """
    goal = _redact_secrets(str(new_goal or "").strip(), 8000)
    if not goal:
        return {"ok": False, "error": "the new goal is empty", "error_code": "invalid_param"}
    scope, err = _open_swarm_or_error(conn, scope_id)
    if err:
        return err
    root_id = str(scope.get("root_swarm_id") or scope_id)
    anchor = _anchor_dict(scope.get("vision_anchor_json"))
    previous_goal = str(anchor.get("goal") or "").strip()
    now = time.time()
    updated = dict(anchor)
    history = [h for h in (updated.get("course_corrections") or []) if isinstance(h, dict)][-7:]
    history.append(
        {
            "goal": goal,
            "previous_goal": previous_goal,
            "ts": now,
            "by": str(actor_session or ""),
            "reason": _redact_secrets(str(reason or ""), 500),
        }
    )
    updated.update(
        {
            "goal": goal,
            "updated_ts": now,
            "replan_requested": True,
            "course_corrections": history,
        }
    )
    if previous_goal and previous_goal != goal:
        updated["previous_goal"] = previous_goal
    _t._driver._db_write(
        conn,
        lambda: conn.execute(
            "UPDATE scopes SET vision_anchor_json=? WHERE scope_id=?",
            (json.dumps(updated, ensure_ascii=False), scope_id),
        ),
    )

    cancelled: list[dict[str, Any]] = []
    preserved: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT step_id, name, status, attempt, child_session, role_profile FROM steps"
            " WHERE scope_id=? ORDER BY step_id",
            (scope_id,),
        ).fetchall():
            status = str(r["status"] or "").lower()
            if status in ("done", "passed"):
                preserved.append({"step_id": int(r["step_id"]), "name": str(r["name"] or "")})
    if cancel_pending:
        rows = conn.execute(
            "SELECT step_id, name, attempt, child_session, role_profile FROM steps"
            " WHERE scope_id=? AND status='pending' ORDER BY step_id",
            (scope_id,),
        ).fetchall()
        for r in rows:
            if str(r["child_session"] or "").strip():
                continue  # a lane already owns it: it is not "unstarted"
            if int(r["attempt"] or 1) > 1:
                continue
            if _t._driver.is_coordinator_role(str(r["role_profile"] or "")):
                continue  # the coordination anchor is never cancelled by a course correction
            res: dict[str, Any] = {}
            with contextlib.suppress(Exception):
                res = _t._bus.step_cancel(
                    conn,
                    scope_id,
                    int(r["step_id"]),
                    reason="course correction: replanning for the updated goal",
                    actor_session=str(actor_session or "owner"),
                )
            if isinstance(res, dict) and res.get("ok"):
                cancelled.append({"step_id": int(r["step_id"]), "name": str(r["name"] or "")})

    body = _course_correction_body(goal, previous_goal, cancelled, preserved)
    message_id = board_seq = 0
    with contextlib.suppress(Exception):
        ref_obj = _t._bus.post_msg(
            conn,
            scope_id,
            sender_session=str(actor_session or scope.get("owner_session") or "owner"),
            sender_name="you",
            kind="steer",
            body=body,
            pin=True,
            urgency="blocking",
            parse_mentions=False,
        )
        message_id, board_seq = _t._driver._unpack_msg_ref(ref_obj)

    woken: list[str] = []
    if wake:
        by = str(actor_session or scope.get("owner_session") or "")
        targets: list[str] = []
        coord = None
        with contextlib.suppress(Exception):
            coord = _t._latest_scope_coordinator(conn, scope_id)
        if isinstance(coord, dict) and str(coord.get("child_session") or "").strip():
            targets.append(str(coord["child_session"]).strip())
        for m in _t._bus.roster_list(conn, scope_id) or []:
            sid = str(m.get("child_session") or "").strip()
            state = str(m.get("state") or "").strip().lower()
            if sid and state in ("active", "spawning", "waiting", "sleeping") and sid not in targets:
                targets.append(sid)
        seen: set[str] = set()
        for sid in targets:
            if sid in seen or sid == by or sid.startswith("spawning:"):
                continue
            seen.add(sid)
            res = {}
            with contextlib.suppress(Exception):
                res = _t._driver.wake_teammate(
                    root_id,
                    scope_id,
                    sid,
                    f"{_COURSE_CORRECTION_TAG} New goal: {goal[:300]} — read the pinned steer on the board, "
                    "keep completed work, and replan the rest.",
                    ctx=ctx,
                    conn=conn,
                    by_session=by,
                    reason="course_correction",
                    bypass_breaker=True,
                )
            if isinstance(res, dict) and (res.get("ok") or res.get("woke")):
                woken.append(sid)

    with contextlib.suppress(Exception):
        _t._driver._publish_lifecycle_event(
            "lifecycle.course_correction",
            root_id,
            scope_id,
            str(actor_session or "owner"),
            {
                "goal": goal,
                "previous_goal": previous_goal,
                "cancelled_step_ids": [c["step_id"] for c in cancelled],
                "preserved_step_ids": [p["step_id"] for p in preserved],
                "message_id": message_id,
            },
        )
    with contextlib.suppress(Exception):
        _t._driver.signal_board_event()
    return {
        "ok": True,
        "scope_id": scope_id,
        "root_swarm_id": root_id,
        "goal": goal,
        "previous_goal": previous_goal,
        "replan_requested": True,
        "cancelled_steps": cancelled,
        "preserved_steps": preserved,
        "message_id": message_id,
        "board_seq": board_seq,
        "woken": woken,
        "pinned": True,
        "next": (
            "@coordinator replans the remaining work for the new goal; /swarm status shows the new plan."
        ),
    }


def summarize_completion(
    receipt: dict[str, Any],
    *,
    verified: bool = True,
    forced: bool = False,
) -> dict[str, Any]:
    """UX-09: the human close summary (changed paths, passed checks, cost, undo/export hints)."""
    rec = receipt if isinstance(receipt, dict) else {}
    raw_git = rec.get("git")
    git: dict[str, Any] = raw_git if isinstance(raw_git, dict) else {}
    files = [f for f in (git.get("files") or []) if isinstance(f, dict)]
    files_sorted = sorted(
        files,
        key=lambda f: (int(f.get("added") or 0) + int(f.get("deleted") or 0)),
        reverse=True,
    )
    checks: list[dict[str, Any]] = []
    for c in rec.get("checks") or []:
        if not isinstance(c, dict):
            continue
        exit_code = c.get("exit_code")
        ok = exit_code == 0 if isinstance(exit_code, int) else None
        checks.append(
            {
                "cmd": str(c.get("cmd") or "").strip(),
                "ok": ok,
                "exit_code": exit_code,
            }
        )
    passed = [c for c in checks if c["ok"] is True]
    failed = [c for c in checks if c["ok"] is False]
    raw_cost = rec.get("cost")
    cost: dict[str, Any] = raw_cost if isinstance(raw_cost, dict) else {}
    verdicts = [v for v in (rec.get("verdicts") or []) if isinstance(v, dict)]
    pass_verdicts = sum(1 for v in verdicts if str(v.get("verdict") or "").upper() in ("PASS", "APPROVED", "OK"))
    deliv_paths = [
        str(d.get("path") or d.get("uri") or d.get("name") or "").strip()
        for d in (rec.get("deliverables") or [])
        if isinstance(d, dict) and str(d.get("path") or d.get("uri") or d.get("name") or "").strip()
    ][:20]
    raw_cost_val = cost.get("cost_usd")
    cost_num = float(raw_cost_val or 0.0) if raw_cost_val is not None else 0.0
    cost_status = str(cost.get("cost_status") or ("priced" if cost_num > 0 else "unknown")).strip().lower()
    summary_cost_usd: float | None = None if (cost_num <= 0.0 and cost_status == "unknown") else round(cost_num, 4)
    return {
        "verified": bool(verified),
        "forced": bool(forced),
        "goal": str(rec.get("goal") or ""),
        "space_path": str(rec.get("space_path") or rec.get("project_root") or ""),
        "project_root": str(rec.get("project_root") or ""),
        "deliverables": deliv_paths,
        "changed_total": len(files),
        "changed_paths": [
            {
                "path": str(f.get("path") or ""),
                "added": int(f.get("added") or 0),
                "deleted": int(f.get("deleted") or 0),
            }
            for f in files_sorted[:6]
        ],
        "checks": passed[:5],
        "checks_passed": len(passed),
        "checks_failed": len(failed),
        "verdicts": len(verdicts),
        "verdicts_passed": pass_verdicts,
        "cost_usd": summary_cost_usd,
        "cost_status": cost_status,
        "tokens": int(cost.get("tokens") or 0),
        "elapsed_s": float(rec.get("elapsed_s") or 0.0),
        "base_sha": str(git.get("base_sha") or "")[:12],
        "landed_sha": str(git.get("landed_sha") or "")[:12],
        "undo_hint": "/swarm undo reverts only this swarm's landed commits",
        "export_hint": "/swarm export writes one offline HTML proof capsule",
    }


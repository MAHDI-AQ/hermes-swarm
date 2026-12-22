"""Swarm tools submodule: tasks.

Note: ``hive_scope(action='launch')`` accepts ``wait`` / ``detach`` / ``timeout_s`` (0 = unlimited);
those launch options are handled by ``_tools.scope`` / the sync baton seam.
"""
from __future__ import annotations

import contextlib, fnmatch, json, os, re, time
from pathlib import Path, PurePosixPath
from typing import Any

from ._ref import tools_ref as _t

#: Wave 30.1C schema-vs-handler parity marker for hive_scope launch args.
_HIVE_SCOPE_LAUNCH_OPTS = ("wait", "detach", "timeout_s")


def _safe_lease_paths(raw: Any) -> tuple[list[str], list[Any]]:
    """Extract usable path strings from a lease ``paths`` argument.

    Wave 30.1C: a model sometimes passes unrelated objects (e.g. ``{cmd, exit_code,
    output_summary}`` records) inside ``paths``. Keep only string-coercible entries and
    objects carrying a real path key; never accept junk as a path.
    """
    if raw is None:
        return [], []
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        try:
            return list(_t._str_list(raw)), []
        except Exception:
            pass
    usable: list[str] = []
    ignored: list[Any] = []
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    for item in items:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            text = str(item)
        elif isinstance(item, dict):
            text = ""
            for key in ("path", "file", "filename", "glob", "item", "pattern", "name", "target"):
                val = item.get(key)
                if isinstance(val, str) and val.strip():
                    text = val.strip()
                    break
            if not text:
                ignored.append(item)
                continue
        else:
            ignored.append(item)
            continue
        if text and text not in usable:
            usable.append(text)
    return usable, ignored


def _is_task_owner_or_coord(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    canon_caller: str,
) -> tuple[bool, dict[str, Any] | None]:
    """Return (is_owner_or_coordinator, caller_member_row)."""
    caller_member = _t._bus.member_row(conn, scope_id, canon_caller) if canon_caller else None
    caller_role = str((caller_member or {}).get("role_profile") or "").strip().lower()
    if not canon_caller:
        return False, caller_member
    root_id = str(scope_row.get("root_swarm_id") or scope_id)
    root_sc = _t._bus.scope_get(conn, root_id) if root_id != scope_id else scope_row
    root_owner = str((root_sc or scope_row).get("owner_session") or "")
    scope_owner = str(scope_row.get("owner_session") or "")
    is_priv = _t._driver.is_coordinator_role(caller_role) or (canon_caller in {root_owner, scope_owner})
    return is_priv, caller_member

def _normalize_task_path(raw_p: Any, project_root: str = "") -> str:
    """Normalize a claim/task path or glob to POSIX forward-slash form; return '' on '..' traversal."""
    s = str(raw_p or "").strip()
    if not s:
        return ""
    if ".." in [p for p in s.replace("\\", "/").split("/") if p]:
        return ""
    norm_fn = getattr(_t._bus, "claim_normalize_path", None)
    if project_root and callable(norm_fn):
        with contextlib.suppress(Exception):
            s = norm_fn(s, project_root)
    s = s.replace("\\", "/")
    while "//" in s:
        s = s.replace("//", "/")
    while s.startswith("./"):
        s = s[2:]
    if len(s) > 1:
        s = s.rstrip("/")
    parts = [p for p in s.split("/") if p]
    if ".." in parts:
        return ""
    return s

def _caller_task_write_globs(
    conn: Any,
    scope_id: str,
    canon_caller: str,
    caller_member: dict[str, Any] | None,
    *,
    parent_step: dict[str, Any] | None = None,
) -> tuple[bool, list[str]]:
    """Return (can_write, existing_allowed_globs) for a non-coordinator/non-owner caller."""
    c_role = str((caller_member or {}).get("role_profile") or (parent_step or {}).get("role_profile") or "coder").strip().lower()
    c_prof = _t._driver.resolve_role_profile(c_role)
    if not c_prof.allow_scoped_write or c_prof.can_judge:
        return False, []
    p_pkt = _t._driver._json_loads((parent_step or {}).get("work_packet_json"), {})
    if isinstance(p_pkt, dict) and p_pkt.get("read_only"):
        return False, []
    raw_globs: list[str] = []
    if isinstance(p_pkt, dict):
        raw_globs.extend(str(x) for x in (p_pkt.get("allowed_paths") or []) if x)
    if caller_member is not None:
        m_paths = _t._driver._json_loads(caller_member.get("allowed_paths_json"), [])
        if isinstance(m_paths, list):
            raw_globs.extend(str(x) for x in m_paths if x)
    if canon_caller:
        act = _t._active_step_for_session(conn, scope_id, canon_caller)
        if act is not None:
            a_pkt = _t._driver._json_loads(act.get("work_packet_json"), {})
            if isinstance(a_pkt, dict):
                raw_globs.extend(str(x) for x in (a_pkt.get("allowed_paths") or []) if x)
    return True, list(dict.fromkeys(raw_globs))

def _task_paths_within_globs(requested: list[str], auth_globs: list[str], project_root: str = "") -> bool:
    """Return True iff every path/glob in requested is strictly contained in auth_globs."""
    if not requested:
        return True
    if not auth_globs:
        return False
    norm_auth = [g for g in (_normalize_task_path(ag, project_root) for ag in auth_globs) if g]
    if not norm_auth:
        return False
    for raw_rp in requested:
        rp = _normalize_task_path(raw_rp, project_root)
        if not rp:
            return False
        rp_l = rp.lower()
        rp_is_glob = any(c in rp_l for c in "*?[")
        covered = False
        for ag in norm_auth:
            ag_l = ag.lower()
            if rp_l == ag_l:
                covered = True
                break
            if rp_is_glob:
                if ag_l == "**":
                    covered = True
                    break
                if ag_l.endswith("/**"):
                    pref = ag_l[:-3].rstrip("/")
                    if pref and rp_l.startswith(pref + "/"):
                        covered = True
                        break
                elif ag_l.endswith("/*"):
                    pref = ag_l[:-2].rstrip("/")
                    if pref and "**" not in rp_l and rp_l.startswith(pref + "/") and "/" not in rp_l[len(pref) + 1 :]:
                        covered = True
                        break
            else:
                if ag_l == "**":
                    covered = True
                    break
                if ag_l.endswith("/**"):
                    pref = ag_l[:-3].rstrip("/")
                    if pref and (rp_l == pref or rp_l.startswith(pref + "/")):
                        covered = True
                        break
                elif any(c in ag_l for c in "*?["):
                    # Segment-aware glob match: single '*'/'?' must not cross '/'.
                    _seg_pat = re.escape(ag_l).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
                    _seg_pat = re.sub(r"\\\[([^\]]+)\\\]", r"[\1]", _seg_pat)
                    if re.fullmatch(_seg_pat, rp_l):
                        covered = True
                        break
                else:
                    p_clean = ag_l.rstrip("/")
                    if p_clean and (rp_l == p_clean or rp_l.startswith(p_clean + "/")):
                        covered = True
                        break
        if not covered:
            return False
    return True


# --------------------------------------------------------------------------- #
# v25.1 Wave 1.3 -- claim wait queue (shared-repo mode)
#
# A worker that claims a task whose paths are leased by another live lane parks
# instead of failing a write or burning turns re-asking. The record lives in
# ``claim_waiters``; the event-driven dispatcher in ``_runner/wake_steer.py``
# acquires the lease and wakes this worker the instant the holder releases.
# ``wait_on_conflict=True`` is the default for ``hive_task(action='claim')``; pass
# ``wait_on_conflict=False`` to keep the old, typed conflict refusal.
# --------------------------------------------------------------------------- #
def _claim_wait_conflicts(
    conn: Any,
    scope_id: str,
    session_id: str,
    paths: list[str],
    can_write: bool,
) -> list[dict[str, Any]]:
    """Return live claim conflicts for the caller's paths (empty when it cannot write)."""
    if not (can_write and paths and session_id):
        return []
    fn = getattr(_t._bus, "claim_conflicts_prefix", None)
    if not callable(fn):
        return []
    try:
        return list(fn(conn, scope_id, session_id, list(paths)) or [])
    except Exception:
        return []


def _claim_wait_db_path(conn: Any) -> str:
    """Best-effort database file for the caller's connection (dispatcher needs its own)."""
    candidates: list[Any] = []
    conn_fn = getattr(_t._bus, "_conn_db_path", None)
    if callable(conn_fn):
        with contextlib.suppress(Exception):
            candidates.append(conn_fn(conn))
    path_fn = getattr(_t._bus, "db_path", None)
    if callable(path_fn):
        with contextlib.suppress(Exception):
            candidates.append(path_fn())
    with contextlib.suppress(Exception):
        candidates.append(_t._db_path())
    for val in candidates:
        text = str(val or "").strip()
        if text and ":memory:" not in text:
            return text
    return ""


def _park_claim_waiter(
    conn: Any,
    scope_id: str,
    waiter: str,
    *,
    step_id: int,
    conflicts: list[dict[str, Any]],
    timeout_s: int,
    project_root: str = "",
    source: str = "hive_task.claim",
) -> dict[str, Any]:
    """Record waiter rows for the conflicting paths, park the caller, and arm the dispatcher."""
    register = getattr(_t._bus, "claim_wait_register", None)
    if not callable(register) or not (scope_id and waiter):
        return {"waiting": False, "error_code": "claim_wait_unavailable"}
    items: list[str] = []
    for c in conflicts:
        raw = str(c.get("requested") or c.get("item") or "").strip()
        if raw:
            items.append(raw)
    items = list(dict.fromkeys(items))
    if not items:
        return {"waiting": False, "error_code": "claim_wait_unavailable"}
    try:
        res = register(
            conn,
            scope_id,
            waiter,
            items,
            holder_session=str(conflicts[0].get("holder_session") or "") if conflicts else "",
            conflicts=conflicts,
            step_id=int(step_id or 0),
            timeout_s=int(timeout_s),
            project_root=project_root,
            meta={"source": source, "step_id": int(step_id or 0)},
        )
    except Exception as exc:
        _t.logger.debug("claim_wait_register failed: %s", exc)
        return {"waiting": False, "error_code": "claim_wait_failed"}
    if not res.get("waiting"):
        return {"waiting": False, "error_code": str(res.get("reason") or "claim_wait_failed")}
    # Park WITHOUT releasing the leases the caller already holds: this is a wait,
    # not a turn end, and its other paths stay protected while it sleeps.
    now = time.time()
    with contextlib.suppress(Exception):
        _t._driver._db_write(
            conn,
            lambda: conn.execute(
                "UPDATE roster SET state='waiting', stopped_ts=NULL, last_seen_ts=?"
                " WHERE scope_id=? AND child_session=? AND state!='retired'",
                (now, scope_id, waiter),
            ),
        )
    arm = getattr(_t._driver, "arm_claim_wait", None)
    if callable(arm):
        with contextlib.suppress(Exception):
            arm(
                scope_id,
                db_path=_claim_wait_db_path(conn),
                deadline_ts=float(res.get("deadline_ts") or 0.0),
                items=res.get("items") or items,
            )
    return {
        "waiting": True,
        "wait_ids": list(res.get("wait_ids") or []),
        "items": list(res.get("items") or items),
        "deadline_ts": float(res.get("deadline_ts") or 0.0),
        "duplicates": int(res.get("duplicates") or 0),
    }


def _cancel_claim_waits(
    conn: Any,
    scope_id: str,
    waiter: str = "",
    *,
    items: list[str] | None = None,
    step_id: int = 0,
    reason: str = "wait_cancelled",
) -> int:
    """Withdraw waiters for a session/step/paths (fail-safe, never raises)."""
    fn = getattr(_t._bus, "claim_wait_cancel", None)
    if not callable(fn):
        return 0
    with contextlib.suppress(Exception):
        return int(
            fn(conn, scope_id, waiter, items=items or None, step_id=int(step_id or 0), reason=reason) or 0
        )
    return 0


def _claim_wait_payload(conflicts: list[dict[str, Any]]) -> dict[str, Any]:
    """Typed, non-blocking conflict payload for ``wait_on_conflict=False``."""
    if not conflicts:
        return {}
    return {
        "claim_wait": {
            "waiting": False,
            "parked": False,
            "wait_on_conflict": False,
            "error_code": "claim_conflict",
            "conflicts": conflicts[:4],
            "items": _requested_items(conflicts),
            "next": (
                "Re-call with wait_on_conflict=true to park automatically until the lease releases, "
                "or coordinate with the holder via hive_post."
            ),
        }
    }


def _requested_items(conflicts: list[dict[str, Any]]) -> list[str]:
    """POSIX-form requested paths named by a conflict list (what the caller asked for)."""
    return list(
        dict.fromkeys(
            str(c.get("requested") or c.get("item") or "").replace("\\", "/").strip()
            for c in conflicts
            if str(c.get("requested") or c.get("item") or "").strip()
        )
    )

def hive_task(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    with _t._open_tool_ctx(args, session_id, require_scope=True, kwargs=kwargs) as tctx:
        if tctx.error:
            return tctx.error
        try:
            return _hive_task_body(tctx, session_id=session_id, task_id=task_id, **kwargs)
        except ValueError as exc:
            return _t._fail(str(exc))
        except Exception as exc:
            _t.logger.warning("hive_task failed: %s", exc)
            return _t._fail(f"internal error: {exc}")

def _hive_task_body(tctx: _ToolCtx, *, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args, conn, scope_id = tctx.args, tctx.conn, tctx.scope_id
    action = _t._text(args.get("action"), "action", limit=32).strip().lower()
    if not action:
        return _t._fail(
            "action is required",
            next="Pass action='dag'|'claim'|'split'|'pause_step'|'resume_step'|'lease'|'checkpoint'.",
        )
    scope_row = _t._bus.scope_get(conn, scope_id) or {}
    canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
    caller_name = _t._caller_name(conn, scope_id, session_id)
    labels = _t._driver._scope_session_labels(conn, scope_id, scope_row)

    if action == "dag":
        flt = _t._text(args.get("filter"), "filter", limit=24).strip().lower() or "all"
        if flt not in ("ready", "mine", "all"):
            return _t._fail("filter must be one of: ready, mine, all")
        limit = _t._int(args.get("limit"), 50, low=1, high=100)
        steps = _t._driver._steps_in_scope(conn, scope_id)
        smap = {int(s["step_id"]): str(s.get("status") or "pending").lower() for s in steps}
        name_by_id = {int(s["step_id"]): str(s.get("lane_key") or s.get("name") or s["step_id"]) for s in steps}
        member_budget: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            sc_dag = _t._bus.scope_get(conn, scope_id) or {}
            root_dag = str(sc_dag.get("root_swarm_id") or scope_id)
            snap_fn = getattr(_t._bus, "_budget_snapshot", None)
            if callable(snap_fn):
                member_budget = dict(snap_fn(conn, root_dag, scope_id) or {})
            elif callable(getattr(_t._bus, "budget_check", None)):
                member_budget = dict(_t._bus.budget_check(conn, root_dag, scope_id) or {})
        nodes: list[dict[str, Any]] = []
        for s in steps:
            sid_i = int(s["step_id"])
            st_val = smap[sid_i]
            cs = str(s.get("child_session") or "")
            dep_expr = _t._driver._load_depends_on_expr(s.get("depends_on_json"))
            dep_ids = _t._driver._dep_step_ids(dep_expr)
            is_ready = bool(st_val == "pending" and not cs and _t._driver._deps_satisfied_compat(s, smap))
            is_mine = bool(canon_caller and cs == canon_caller)
            if flt == "ready" and not is_ready:
                continue
            if flt == "mine" and not is_mine:
                continue
            pkt = _t._driver._json_loads(s.get("work_packet_json"), {})
            blocked_by = [f"@{name_by_id[d]}" if d in name_by_id else f"#{d}" for d in dep_ids if smap.get(d) not in ("done", "skipped")]
            last_spawn_err = str((pkt or {}).get("last_spawn_error") or "") if isinstance(pkt, dict) else ""
            ready_blocked: list[str] = []
            if is_ready:
                if member_budget and member_budget.get("ok") is False:
                    ready_blocked.append(f"member_budget ({member_budget.get('tree_live')}/{member_budget.get('tree_cap')})")
                if last_spawn_err:
                    ready_blocked.append(f"spawn_error: {last_spawn_err[:160]}")
            nodes.append(
                {
                    "step_id": sid_i,
                    "name": name_by_id[sid_i],
                    "role": str(s.get("role_profile") or ""),
                    "status": st_val,
                    "ready": is_ready,
                    "blocked_by": blocked_by,
                    **({"ready_but_blocked_by": ready_blocked} if ready_blocked else {}),
                    **({"last_spawn_error": last_spawn_err} if last_spawn_err else {}),
                    "paths": list(pkt.get("allowed_paths") or []),
                    "owner": labels.get(cs) if cs else None,
                }
            )
            if len(nodes) >= limit:
                break
        return _t._ok(
            scope_id=scope_id,
            filter=flt,
            nodes=nodes,
            count=len(nodes),
            member_budget=member_budget,
        )

    if action == "claim":
        task_ref = args.get("task") if args.get("task") is not None else args.get("step_id")
        target_sid = _t._resolve_step_id_ref(conn, scope_id, task_ref) if task_ref is not None and str(task_ref).strip() else 0
        if task_ref is not None and str(task_ref).strip() and target_sid <= 0:
            return _t._fail(
                f"task {task_ref!r} not found in scope {scope_id!r}",
                next="Call hive_task(action='dag', filter='ready') to find claimable tasks.",
            )
        role_filter = _t._text(args.get("role"), "role", limit=64).strip()
        extra_paths = _t._str_list(args.get("paths"))
        proj_root_claim = _t._scope_project_root(conn, scope_id)
        is_owner_or_coord, caller_member = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
        if extra_paths and not is_owner_or_coord:
            can_w, auth_globs = _caller_task_write_globs(conn, scope_id, canon_caller, caller_member)
            if not can_w or not _task_paths_within_globs(extra_paths, auth_globs, proj_root_claim):
                return _t._fail(
                    "Only @coordinator or scope owner can expand task allowed_paths beyond your existing scope.",
                    error_code="unauthorized",
                    next="Omit paths= when claiming an existing task, or ask @coordinator to grant paths via hive_post.",
                )
        claimer = canon_caller or session_id or "worker"
        affinity_note: list[dict[str, Any]] = []
        aff_fn = getattr(_t._bus, "score_warm_affinity", None)
        if target_sid <= 0 and callable(aff_fn):
            with contextlib.suppress(Exception):
                affinity_note = list(
                    aff_fn(conn, scope_id, required_paths=extra_paths or None, required_role=role_filter or None) or []
                )
        res = _t._bus.step_claim_ready(conn, scope_id, claimer, step_id=target_sid, role_profile=role_filter)
        if not res.get("claimed"):
            return _t._fail(
                str(res.get("error") or "no matching ready unassigned task"),
                scope_id=scope_id,
                next="Call hive_task(action='dag', filter='ready') to inspect available tasks.",
            )
        claimed_step = res.get("step") or _t._driver._step_fetch(conn, scope_id, int(res["step_id"])) or {}
        c_sid = int(claimed_step.get("step_id") or res["step_id"])
        c_pkt = _t._driver._json_loads(claimed_step.get("work_packet_json"), {})
        c_prof = _t._driver.get_role_profile(str(claimed_step.get("role_profile") or "coder"))
        merged_paths = list(dict.fromkeys([*(str(x) for x in (c_pkt.get("allowed_paths") or []) if x), *extra_paths]))
        eff = _t._driver.resolve_effective_write_policy(c_prof, allowed_paths=merged_paths or None, read_only=c_pkt.get("read_only"))
        wait_on_conflict = bool(_t._parse_bool(args.get("wait_on_conflict"), True))
        wait_timeout_s = _t._int(
            args.get("wait_timeout_s"),
            int(getattr(_t._bus, "CLAIM_WAIT_DEFAULT_TIMEOUT_S", 300)),
            low=int(getattr(_t._bus, "CLAIM_WAIT_MIN_TIMEOUT_S", 5)),
            high=int(getattr(_t._bus, "CLAIM_WAIT_MAX_TIMEOUT_S", 1800)),
        )
        claim_conflicts = _claim_wait_conflicts(conn, scope_id, claimer, merged_paths, eff.can_write)
        if claim_conflicts and wait_on_conflict:
            parked = _park_claim_waiter(
                conn,
                scope_id,
                claimer,
                step_id=c_sid,
                conflicts=claim_conflicts,
                timeout_s=wait_timeout_s,
                project_root=proj_root_claim,
                source="hive_task.claim",
            )
            if parked.get("waiting"):
                _t._driver.signal_board_event()
                holder = str(claim_conflicts[0].get("holder_session") or "")
                holder_label = str(claim_conflicts[0].get("holder_label") or "") or holder[-8:]
                return _t._ok(
                    scope_id=scope_id,
                    claimed=True,
                    step_id=c_sid,
                    name=str(claimed_step.get("lane_key") or claimed_step.get("name") or f"task-{c_sid}"),
                    role=str(claimed_step.get("role_profile") or ""),
                    status="waiting",
                    waiting=True,
                    parked=True,
                    paths=[],
                    wait_ids=parked.get("wait_ids") or [],
                    wait_items=parked.get("items") or [],
                    holder=holder,
                    holder_label=holder_label,
                    timeout_s=wait_timeout_s,
                    conflicts=claim_conflicts[:4],
                    next=(
                        f"End your turn now: {', '.join(parked.get('items') or [])} is leased by @{holder_label}. "
                        "You are parked at zero token cost and will be woken automatically the moment the "
                        "lease is released; do not retry the claim and do not write those paths."
                    ),
                )
            _t.logger.debug("claim wait registration fell back to typed conflict: %s", parked.get("error_code"))
        if claim_conflicts:
            # wait_on_conflict=False (or the wait could not be recorded): keep the old,
            # typed conflict behaviour and make sure no stale waiter survives.
            _cancel_claim_waits(
                conn,
                scope_id,
                claimer,
                items=[str(c.get("requested") or c.get("item") or "") for c in claim_conflicts],
                reason="wait_declined",
            )
        bound_paths: list[str] = []
        if eff.can_write and merged_paths:
            bound, c_notes = _t._driver._prebind_member_claims(conn, scope_id, claimer, merged_paths)
            if c_notes and not bound:
                _t.logger.debug("claim prebind note on hive_task(claim): %s", c_notes)
            # With a live conflict, report only the paths actually leased: claiming the
            # full list would tell the worker it owns paths the fence will refuse later.
            bound_paths = list(bound) if claim_conflicts else merged_paths
            if merged_paths != list(c_pkt.get("allowed_paths") or []):
                _t._driver._update_step_packet(conn, scope_id, c_sid, {"allowed_paths": merged_paths})
            if _t._bus.member_row(conn, scope_id, claimer) is not None:
                with contextlib.suppress(Exception):
                    _t._driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET allowed_paths_json = ? WHERE scope_id = ? AND child_session = ?",
                            (json.dumps(merged_paths), scope_id, claimer),
                        ),
                    )
        _t._driver.signal_board_event()
        return _t._ok(
            scope_id=scope_id,
            claimed=True,
            step_id=c_sid,
            name=str(claimed_step.get("lane_key") or claimed_step.get("name") or f"task-{c_sid}"),
            role=str(claimed_step.get("role_profile") or ""),
            status="active",
            paths=bound_paths,
            **_claim_wait_payload(claim_conflicts),
            **({"warm_affinity_top": affinity_note[:3]} if affinity_note else {}),
        )

    if action == "split":
        task_ref = args.get("task") if args.get("task") is not None else args.get("step_id")
        parent_sid = (
            _t._resolve_step_id_ref(conn, scope_id, task_ref)
            if task_ref is not None and str(task_ref).strip()
            else int((_t._active_step_for_session(conn, scope_id, session_id) or {}).get("step_id") or 0)
        )
        if parent_sid <= 0:
            return _t._fail("task (@name or ID) is required to split", next="Call hive_task(action='dag') to inspect task IDs.")
        parent_step = _t._driver._step_fetch(conn, scope_id, parent_sid)
        if not parent_step:
            return _t._fail(f"task #{parent_sid} not found in scope {scope_id!r}", next="Call hive_task(action='dag') to inspect task IDs.")
        if _t._driver.is_coordinator_role(str(parent_step.get("role_profile") or "")):
            return _t._fail(
                "Cannot split @coordinator's orchestration step; use hive_task(action='plan_steps') or hive_spawn instead.",
                error_code="invalid_param",
                step_id=parent_sid,
                next="Call hive_task(action='plan_steps', steps=[...]) to declare planned DAG steps, or hive_spawn(workers=[...]) to launch teammates.",
            )
        is_owner_or_coord, caller_member = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
        parent_pkt = _t._driver._json_loads(parent_step.get("work_packet_json"), {})
        parent_allowed = [str(x) for x in (parent_pkt.get("allowed_paths") or []) if x] if isinstance(parent_pkt, dict) else []
        can_split_write, split_auth_globs = (True, [])
        proj_root_split = _t._scope_project_root(conn, scope_id)
        if not is_owner_or_coord:
            p_owner = str(parent_step.get("child_session") or "").strip()
            if p_owner and p_owner != canon_caller:
                return _t._fail(
                    "Only the assigned teammate or @coordinator may split this task.",
                    error_code="unauthorized",
                    next="Ask @coordinator via hive_post(to='@coordinator', message='...', decision=True) to split or reassign this task.",
                )
            can_split_write, split_auth_globs = _caller_task_write_globs(
                conn,
                scope_id,
                canon_caller,
                caller_member,
                parent_step=parent_step,
            )
        raw_subs = args.get("subtasks") if args.get("subtasks") is not None else args.get("steps")
        if isinstance(raw_subs, str):
            with contextlib.suppress(Exception):
                raw_subs = json.loads(raw_subs)
        if not isinstance(raw_subs, list) or not raw_subs:
            return _t._fail("subtasks must be a non-empty list for action='split'")
        sub_idx_by_name: dict[str, int] = {}
        for idx, item in enumerate(raw_subs):
            if isinstance(item, dict) and item.get("name"):
                sub_idx_by_name[str(item["name"]).strip().lstrip("@").lower()] = idx
        norm_subs: list[dict[str, Any]] = []
        for idx, raw_item in enumerate(raw_subs):
            if not isinstance(raw_item, dict):
                return _t._fail(f"subtasks[{idx}] must be an object")
            sname = _t._text(raw_item.get("name"), "name", limit=128).strip() or f"sub-{idx + 1}"
            sobj = _t._text(raw_item.get("objective"), "objective", limit=16000).strip() or sname
            srole_raw = _t._text(raw_item.get("role"), "role", limit=64).strip()
            spaths = _t._str_list(raw_item.get("paths"))
            pkt: dict[str, Any] = {"objective": sobj}
            if not is_owner_or_coord:
                if spaths:
                    if not can_split_write or not _task_paths_within_globs(spaths, split_auth_globs, proj_root_split):
                        return _t._fail(
                            "Only @coordinator or scope owner can grant paths outside your existing allowed_paths.",
                            error_code="unauthorized",
                            next="Keep split subtask paths within your assigned allowed_paths or omit paths to inherit them.",
                        )
                    pkt["allowed_paths"] = spaths
                elif parent_allowed or split_auth_globs:
                    pkt["allowed_paths"] = list(parent_allowed or split_auth_globs)
                if not can_split_write or (isinstance(parent_pkt, dict) and parent_pkt.get("read_only")):
                    pkt["read_only"] = True
            elif spaths:
                pkt["allowed_paths"] = spaths
            dep_indices: list[int] = []
            ext_deps: list[int] = []
            for dep in _t._str_list(raw_item.get("depends_on")):
                dclean = dep.strip().lstrip("@").lower()
                if dclean in sub_idx_by_name:
                    if sub_idx_by_name[dclean] < idx:
                        dep_indices.append(sub_idx_by_name[dclean])
                    else:
                        return _t._fail(
                            f"subtask dependency {dep!r} creates a forward/self cycle within split",
                            next="Subtask dependencies may only reference earlier subtasks or live steps.",
                        )
                else:
                    did = _t._resolve_step_id_ref(conn, scope_id, dep)
                    if did <= 0:
                        return _t._fail(f"subtask dependency {dep!r} not found", next="Pass earlier subtask names or live @names.")
                    ext_deps.append(did)
            if ext_deps and _t._has_dag_cycle(conn, scope_id, parent_sid, ext_deps):
                return _t._fail(
                    "Circular depends_on detected; use declarative 'edges' with max_loops for cycles.",
                    error_code="dag_cycle",
                )
            entry: dict[str, Any] = {"name": sname, "objective": sobj, "work_packet": pkt}
            if srole_raw:
                entry["role_profile"] = _t._driver.get_role_profile(srole_raw, strict=True).name
            if dep_indices:
                entry["depends_on_indices"] = dep_indices
            if ext_deps:
                entry["depends_on"] = ext_deps
            if isinstance(raw_item.get("edges"), list):
                entry["edges"] = raw_item["edges"]
            if isinstance(raw_item.get("subscribe_facts"), list):
                entry["subscribe_facts"] = _t._str_list(raw_item["subscribe_facts"])
            norm_subs.append(entry)
        res = _t._bus.step_split(conn, scope_id, parent_sid, norm_subs, actor_session=canon_caller or session_id)
        if isinstance(res, dict) and not res.get("ok", True):
            return _t._fail(str(res.get("error") or "step split failed"), scope_id=scope_id)
        if isinstance(res, dict):
            created_list = res.get("steps") or []
            for idx_c, c_step in enumerate(created_list):
                if idx_c < len(norm_subs):
                    sub_spec = norm_subs[idx_c]
                    if "edges" in sub_spec or "subscribe_facts" in sub_spec:
                        with contextlib.suppress(Exception):
                            cols_s = {r[1] for r in conn.execute("PRAGMA table_info(steps)").fetchall()}
                            if "edges_json" in cols_s and "edges" in sub_spec:
                                _t._driver._db_write(conn, lambda _sid=int(c_step["step_id"]), _ed=json.dumps(sub_spec["edges"]): conn.execute("UPDATE steps SET edges_json = ? WHERE scope_id = ? AND step_id = ?", (_ed, scope_id, _sid)))
                            if "subscribe_facts_json" in cols_s and "subscribe_facts" in sub_spec:
                                _t._driver._db_write(conn, lambda _sid=int(c_step["step_id"]), _sf=json.dumps(sub_spec["subscribe_facts"]): conn.execute("UPDATE steps SET subscribe_facts_json = ? WHERE scope_id = ? AND step_id = ?", (_sf, scope_id, _sid)))
        _t._driver.signal_board_event()
        return _t._ok(
            scope_id=scope_id,
            parent_step_id=parent_sid,
            created_steps=[
                {"step_id": int(s["step_id"]), "name": str(s["name"]), "role": str(s["role_profile"])}
                for s in (res.get("steps") or [])
            ],
            rewired_steps=list(res.get("rewired_steps") or []),
        )

    if action == "request_helper":
        # Wave 28.18 — spawn a stateless helper (toolsmith | briefer | chore) for this scope in one call.
        # Iter 1D auth gate: require a real caller session and forbid read-only judges from spawning helpers.
        if not (canon_caller or session_id):
            return _t._fail("caller session_id is required for action='request_helper'", error_code="unauthorized")
        is_owner_or_coord_rh, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
        if not is_owner_or_coord_rh:
            caller_m_rh = _t._bus.member_row(conn, scope_id, canon_caller or session_id)
            if caller_m_rh is None:
                return _t._fail("Caller is not an active member of this scope.", error_code="unauthorized")
            c_role_rh = str(caller_m_rh.get("role_profile") or "").strip().lower()
            c_prof_rh = _t._driver.get_role_profile(c_role_rh) if c_role_rh else None
            if c_prof_rh is not None and bool(getattr(c_prof_rh, "can_judge", False)):
                return _t._fail(
                    "Read-only judge/verifier seats may not spawn helpers directly; escalate via hive_post(to='@coordinator').",
                    error_code="unauthorized",
                )
        raw_helper = _t._text(
            args.get("helper")
            if args.get("helper") is not None
            else (
                args.get("helper_role")
                if args.get("helper_role") is not None
                else args.get("role")
            ),
            "helper",
            limit=32,
        ).strip().lower()
        helper_aliases = {
            "toolsmith": "toolsmith",
            "tools": "toolsmith",
            "tool": "toolsmith",
            "script": "toolsmith",
            "scripts": "toolsmith",
            "briefer": "briefer",
            "brief": "briefer",
            "research": "briefer",
            "chore": "chore",
            "janitor": "chore",
            "cleanup": "chore",
            "hygiene": "chore",
        }
        helper_kind = helper_aliases.get(raw_helper, "")
        if not raw_helper:
            return _t._fail(
                "helper is required for action='request_helper'",
                valid_values=["toolsmith", "briefer", "chore"],
                next="Pass helper='toolsmith'|'briefer'|'chore' with a self-contained brief=...",
                fix_example='{"action": "request_helper", "helper": "toolsmith", "brief": "write a small parser script"}',
            )
        if not helper_kind:
            return _t._fail(
                f"helper must be one of: toolsmith, briefer, chore (got {raw_helper!r})",
                valid_values=["toolsmith", "briefer", "chore"],
                next="Pass helper='toolsmith'|'briefer'|'chore'.",
                fix_example='{"action": "request_helper", "helper": "briefer", "brief": "summarize the board state"}',
            )
        brief = _t._text(
            args.get("brief")
            if args.get("brief") is not None
            else (
                args.get("summary")
                if args.get("summary") is not None
                else (args.get("objective") if args.get("objective") is not None else args.get("message"))
            ),
            "brief",
            limit=8000,
        ).strip()
        if not brief:
            return _t._fail(
                "brief is required for action='request_helper'",
                error_code="missing_param",
                next=f"Pass brief describing exactly what the {helper_kind} helper should produce.",
                fix_example='{"action": "request_helper", "helper": "toolsmith", "brief": "write a small parser script"}',
            )
        existing_lanes: set[str] = set()
        try:
            for row_l in conn.execute(
                "SELECT COALESCE(lane_key, name, '') AS lane FROM steps WHERE scope_id = ? "
                "AND status NOT IN ('done', 'skipped', 'cancelled', 'failed')",
                (scope_id,),
            ).fetchall():
                lane_s = str(dict(row_l).get("lane") or "").strip().lower()
                if lane_s:
                    existing_lanes.add(lane_s)
        except Exception:
            pass
        lane_base = helper_kind
        lane_name = lane_base
        suffix = 2
        while lane_name.lower() in existing_lanes:
            lane_name = f"{lane_base}-{suffix}"
            suffix += 1
        helper_paths = _t._str_list(args.get("paths")) if args.get("paths") is not None else []
        helper_packet: dict[str, Any] = {
            "objective": brief,
            "lane_key": lane_name,
            "helper": helper_kind,
            "stateless_helper": True,
            "requested_by": canon_caller or session_id or caller_name,
            "isolation": "shared_claims",
        }
        if helper_paths:
            helper_packet["allowed_paths"] = helper_paths
        if args.get("read_only") is not None:
            ro_flag = _t._parse_bool(args.get("read_only"), False)
            if ro_flag:
                helper_packet["read_only"] = True
        step_id_helper = 0
        try:
            create_fn = getattr(_t._bus, "step_create", None)
            if callable(create_fn):
                step_id_helper = int(
                    create_fn(
                        conn,
                        scope_id,
                        name=lane_name,
                        role_profile=helper_kind,
                        work_packet=helper_packet,
                        lane_key=lane_name,
                    )
                    or 0
                )
            else:
                step_id_helper = int(
                    _t._driver._create_step(
                        conn,
                        scope_id,
                        name=lane_name,
                        role_profile=helper_kind,
                        objective=brief,
                        allowed_paths=helper_paths,
                        lane_key=lane_name,
                        extra_packet={"helper": helper_kind, "stateless_helper": True},
                    )
                    or 0
                )
        except Exception as exc:
            return _t._fail(f"failed to create helper task: {exc}", scope_id=scope_id, retryable=True)
        if step_id_helper <= 0:
            return _t._fail("failed to create helper task", scope_id=scope_id, retryable=True)
        spawn_fn = getattr(_t._driver, "spawn_step", None)
        ctx_req = kwargs.get("ctx") or _t.get_ctx()
        launched = False
        spawn_err = ""
        spawn_status = "planned"
        child_session = ""
        if callable(spawn_fn):
            try:
                spawn_kwargs: dict[str, Any] = {
                    "role_profile": helper_kind,
                    "lane_key": lane_name,
                    "caller_session": session_id or canon_caller,
                    "queue_if_unmet": True,
                }
                if helper_paths:
                    spawn_kwargs["allowed_paths"] = helper_paths
                spawn_res = spawn_fn(ctx_req, conn, scope_id, step_id_helper, **spawn_kwargs)
            except Exception as exc:
                spawn_res = {"ok": False, "error": str(exc)}
            if isinstance(spawn_res, dict):
                if spawn_res.get("ok"):
                    launched = bool(spawn_res.get("launched")) or bool(spawn_res.get("queued"))
                    spawn_status = (
                        "queued"
                        if spawn_res.get("queued")
                        else ("launched" if spawn_res.get("launched") else "planned")
                    )
                    child_session = str(spawn_res.get("child_session") or "")
                else:
                    spawn_err = str(spawn_res.get("error") or "helper launch failed")
        _t._driver.signal_board_event()
        payload: dict[str, Any] = {
            "scope_id": scope_id,
            "action": "request_helper",
            "helper": helper_kind,
            "step_id": step_id_helper,
            "name": lane_name,
            "role": helper_kind,
            "status": spawn_status,
            "launched": launched,
            "brief": brief[:2000],
            "next": (
                f"Helper @{lane_name} was requested; continue your own lane and you will be notified when it submits."
            ),
        }
        if child_session:
            payload["child_session"] = child_session
        if spawn_err:
            payload["launch_note"] = spawn_err[:400]
        return _t._ok(**payload)

    if action == "lease":
        op = _t._text(args.get("op"), "op", limit=24).strip().lower()
        paths, ignored_path_entries = _safe_lease_paths(args.get("paths"))
        if op not in ("renew", "release", "transfer", "history", "wait_status", "wait_cancel"):
            return _t._fail("op must be one of: renew, release, transfer, history, wait_status, wait_cancel")
        if op in ("wait_status", "wait_cancel"):
            list_fn = getattr(_t._bus, "claim_wait_list", None)
            if op == "wait_cancel":
                withdrawn = _cancel_claim_waits(
                    conn,
                    scope_id,
                    canon_caller or session_id,
                    items=paths or None,
                    reason=_t._text(args.get("reason"), "reason", limit=120).strip() or "wait_cancelled",
                )
                _t._driver.signal_board_event()
                return _t._ok(scope_id=scope_id, op="wait_cancel", withdrawn=withdrawn)
            rows_w = list(list_fn(conn, scope_id, waiter_session=canon_caller or session_id, limit=50) or []) if callable(list_fn) else []
            return _t._ok(
                scope_id=scope_id,
                op="wait_status",
                waiting=any(str(r.get("state") or "") == "waiting" for r in rows_w),
                waiters=rows_w,
                count=len(rows_w),
                dispatcher=getattr(_t._driver, "claim_wait_dispatcher_snapshot", lambda: {})(),
            )
        if op == "history":
            ch_fn = getattr(_t._bus, "claim_history_list", None)
            if not callable(ch_fn):
                return _t._ok(scope_id=scope_id, op="history", history=[], count=0)
            hist_limit = _t._int(args.get("limit"), 50, low=1, high=200)
            ch_sig = _t._bus_fn_params(ch_fn)
            ch_kw: dict[str, Any] = {}
            if "limit" in ch_sig:
                ch_kw["limit"] = hist_limit
            if "item" in ch_sig and paths:
                ch_kw["item"] = paths[0]
            rows_h = list(ch_fn(conn, scope_id, **ch_kw) or [])
            return _t._ok(scope_id=scope_id, op="history", history=rows_h, count=len(rows_h))
        release_all = bool(_t._parse_bool(args.get("all"), False))
        task_rel_ref = args.get("task")
        if not paths and not (op == "release" and (release_all or (task_rel_ref is not None and str(task_rel_ref).strip()))):
            if ignored_path_entries:
                return _t._fail(
                    "paths contains no usable file paths for action='lease' (entries looked like non-path records)",
                    error_code="invalid_paths",
                    ignored=ignored_path_entries[:5],
                    next="Pass paths=['src/a.py'] with real file paths or {path: 'src/a.py'} objects — never check records.",
                )
            return _t._fail("paths is required for action='lease'")
        ttl_s = _t._int(args.get("ttl_s"), 600, low=30, high=3600)
        holder = canon_caller or session_id or caller_name
        if op == "renew":
            renewed: list[str] = []
            conflicts: list[Any] = []
            wait_on_conflict = bool(_t._parse_bool(args.get("wait_on_conflict"), False))
            if wait_on_conflict:
                proj_root_lease = _t._scope_project_root(conn, scope_id)
                pre_conflicts = _claim_wait_conflicts(conn, scope_id, holder, paths, True)
                if pre_conflicts:
                    step_now = _t._active_step_for_session(conn, scope_id, canon_caller or session_id) or {}
                    parked = _park_claim_waiter(
                        conn,
                        scope_id,
                        holder,
                        step_id=int(step_now.get("step_id") or 0),
                        conflicts=pre_conflicts,
                        timeout_s=_t._int(
                            args.get("wait_timeout_s"),
                            int(getattr(_t._bus, "CLAIM_WAIT_DEFAULT_TIMEOUT_S", 300)),
                            low=int(getattr(_t._bus, "CLAIM_WAIT_MIN_TIMEOUT_S", 5)),
                            high=int(getattr(_t._bus, "CLAIM_WAIT_MAX_TIMEOUT_S", 1800)),
                        ),
                        project_root=proj_root_lease,
                        source="hive_task.lease.renew",
                    )
                    if parked.get("waiting"):
                        _t._driver.signal_board_event()
                        return _t._ok(
                            scope_id=scope_id,
                            op="renew",
                            waiting=True,
                            parked=True,
                            renewed=[],
                            wait_items=parked.get("items") or [],
                            wait_ids=parked.get("wait_ids") or [],
                            conflicts=pre_conflicts[:4],
                            next=(
                                "End your turn now: the lease will be acquired for you and you will be "
                                "woken automatically when the current holder releases it."
                            ),
                        )
            for p in paths:
                r = _t._bus.claim_upsert(conn, scope_id, p, holder, ttl=ttl_s)
                if r.get("ok", True):
                    renewed.append(p)
                else:
                    conflicts.append(r)
            _t._driver.signal_board_event()
            if conflicts and not renewed:
                return _t._fail(
                    f"lease conflict on {paths[0]!r}",
                    conflicts=conflicts,
                    wait_on_conflict=False,
                    parked=False,
                    next=(
                        "Re-call with wait_on_conflict=true to park automatically until the lease releases, "
                        "or coordinate with the holder via hive_post."
                    ),
                )
            return _t._ok(
                scope_id=scope_id,
                op="renew",
                renewed=renewed,
                **(
                    {
                        "conflicts": conflicts,
                        "wait_on_conflict": wait_on_conflict,
                        "parked": False,
                        "next": "Some paths conflicted; re-call with wait_on_conflict=true to park on them or coordinate via hive_post.",
                    }
                    if conflicts
                    else {}
                ),
            )
        if op == "release":
            rel_holders = [h for h in dict.fromkeys((canon_caller, session_id)) if h]
            if not rel_holders:
                return _t._fail("caller session_id is required for op='release'", error_code="unauthorized")
            if not paths and (release_all or (task_rel_ref is not None and str(task_rel_ref).strip())):
                rel_targets: list[str] = []
                if task_rel_ref is not None and str(task_rel_ref).strip():
                    rel_sid = _t._resolve_step_id_ref(conn, scope_id, task_rel_ref)
                    if rel_sid > 0:
                        st_r = _t._driver._step_fetch(conn, scope_id, rel_sid) or {}
                        step_owner_cs = str(st_r.get("child_session") or "").strip()
                        is_owner_or_coord_rel, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
                        if not is_owner_or_coord_rel and step_owner_cs and step_owner_cs not in rel_holders:
                            return _t._fail(
                                "Cannot release another member's lease unless you are @coordinator or scope owner.",
                                error_code="unauthorized",
                            )
                        rel_targets.append(f"step:{rel_sid}")
                        if step_owner_cs:
                            rel_targets.append(step_owner_cs)
                    else:
                        is_owner_or_coord_rel, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
                        target_tok = str(task_rel_ref).strip().lstrip("@")
                        if not is_owner_or_coord_rel and target_tok not in rel_holders:
                            return _t._fail(
                                "Cannot release another member's lease unless you are @coordinator or scope owner.",
                                error_code="unauthorized",
                            )
                else:
                    rel_targets.extend(rel_holders)
                released_bulk: list[str] = []
                now_rel = time.time()
                for rh in dict.fromkeys(rel_targets):
                    for cr in conn.execute(
                        "SELECT item FROM claims WHERE scope_id = ? AND holder_session = ? AND expires_ts > ?",
                        (scope_id, rh, now_rel),
                    ).fetchall():
                        it_s = str(cr["item"] or "")
                        if it_s and it_s not in released_bulk:
                            released_bulk.append(it_s)
                    if hasattr(_t._bus, "claim_release_all_for_session"):
                        _t._bus.claim_release_all_for_session(conn, scope_id, rh)
                    elif hasattr(_t._bus, "claim_release_all"):
                        _t._bus.claim_release_all(conn, scope_id, rh)
                _t._driver.signal_board_event()
                return _t._ok(scope_id=scope_id, op="release", all=release_all, released=released_bulk, count=len(released_bulk))
            rel_kw: dict[str, Any] = {}
            if _t._BUS_CAPS.has(_t._bus.claim_release, "project_root"):
                proj_root_rel = _t._scope_project_root(conn, scope_id)
                if proj_root_rel:
                    rel_kw["project_root"] = proj_root_rel
            released: list[str] = []
            not_held: list[Any] = []
            held_claims: list[Any] = []
            for p in paths:
                rel_ok = False
                last_err = f"{p!r} is not held by you"
                for rh in rel_holders:
                    r = _t._bus.claim_release(conn, scope_id, p, rh, **rel_kw)
                    if isinstance(r, dict) and r.get("ok", True):
                        rel_ok = True
                        break
                    if isinstance(r, dict) and r.get("error"):
                        last_err = str(r["error"])
                    if isinstance(r, dict) and isinstance(r.get("held_claims"), list):
                        for hc in r["held_claims"]:
                            if hc not in held_claims:
                                held_claims.append(hc)
                if rel_ok:
                    released.append(p)
                else:
                    not_held.append({"item": p, "error": last_err})
            if not released:
                return _t._fail(
                    str(not_held[0]["error"]) if not_held else f"lease release failed for {paths[0]!r}",
                    scope_id=scope_id,
                    op="release",
                    released=[],
                    not_held=not_held,
                    held_claims=held_claims[:50],
                    error_code="not_held",
                    next=(
                        "Release one of your held_claims exactly as listed."
                        if held_claims
                        else "You hold no leases in this swarm; nothing to release."
                    ),
                )
            _t._driver.signal_board_event()
            return _t._ok(
                scope_id=scope_id,
                op="release",
                released=released,
                **({"not_held": not_held, "held_claims": held_claims[:50]} if not_held else {}),
            )
        caller_holder = canon_caller or session_id
        if not caller_holder:
            return _t._fail(
                "caller session_id is required for op='transfer'",
                error_code="unauthorized",
                next="Invoke transfer from a member session that currently holds the lease.",
            )
        to_ref = _t._text(args.get("to"), "to", limit=128).strip()
        if not to_ref:
            return _t._fail(
                "to (@name) is required for op='transfer'",
                next="Pass to='@<member>' for a live teammate from hive_scope(action='status').",
            )
        to_member = _t._bus.resolve_member(conn, scope_id, to_ref.lstrip("@"))
        if not to_member or str(to_member.get("state") or "") == "retired":
            return _t._fail(
                f"recipient {to_ref!r} not found or retired in scope {scope_id!r}",
                next="Check live teammates with hive_scope(action='status') and transfer to an active @name.",
            )
        to_sess = str(to_member["child_session"])
        res = _t._bus.claim_transfer(
            conn,
            scope_id,
            caller_holder,
            to_sess,
            paths,
            ttl_s=ttl_s,
            from_session=caller_holder,
            to_session=to_sess,
        )
        t_lbl = f"@{to_member.get('role_name') or to_ref.lstrip('@')}"
        if isinstance(res, dict):
            transferred = list(res.get("transferred") or [])
            conflicts = list(res.get("conflicts") or [])
            if not res.get("ok", True) or not transferred:
                return _t._fail(
                    str(res.get("error") or f"lease transfer failed for {paths[0]!r}"),
                    scope_id=scope_id,
                    op="transfer",
                    to=t_lbl,
                    transferred=transferred,
                    next="Verify you hold all requested leases with hive_task(action='lease', op='history') and the recipient is live.",
                    **({"conflicts": conflicts} if conflicts else {}),
                )
            _t._driver.signal_board_event()
            return _t._ok(
                scope_id=scope_id,
                op="transfer",
                to=t_lbl,
                transferred=transferred,
                **({"conflicts": conflicts} if conflicts else {}),
            )
        if not res:
            return _t._fail(
                f"lease transfer failed for {paths[0]!r}",
                scope_id=scope_id,
                op="transfer",
                to=t_lbl,
                next="Verify you hold the requested lease(s) and retry with a live recipient @name.",
            )
        _t._driver.signal_board_event()
        return _t._ok(scope_id=scope_id, op="transfer", to=t_lbl, transferred=res)

    if action == "checkpoint":
        task_ref = args.get("task")
        st = (
            _t._driver._step_fetch(conn, scope_id, _t._resolve_step_id_ref(conn, scope_id, task_ref))
            if (task_ref is not None and str(task_ref).strip())
            else _t._active_step_for_session(conn, scope_id, session_id)
        )
        if not st:
            return _t._fail("no matching task found for checkpoint", next="Claim or check your task via hive_task(action='dag').")
        if task_ref is not None and str(task_ref).strip():
            is_owner_or_coord_cp, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
            cp_owner = str(st.get("child_session") or "").strip()
            if not is_owner_or_coord_cp and cp_owner and cp_owner not in {canon_caller, session_id}:
                return _t._fail("Only the step owner, @coordinator, or scope owner may checkpoint this task.", error_code="unauthorized")
        summary = _t._text(args.get("summary"), "summary", limit=8000).strip()
        if not summary:
            return _t._fail("summary is required for action='checkpoint'")
        files_l = _t._str_list(args.get("files"))
        st_id = int(st["step_id"])
        att = max(1, int(st.get("attempt") or 1))
        art = _t._bus.artifact_add(
            conn,
            scope_id,
            canon_caller or session_id or caller_name,
            f"checkpoint-{st_id}",
            type_value="delta" if files_l else "report",
            body=summary,
            meta={"kind": "checkpoint", "files": files_l},
            step_id=st_id,
            attempt=att,
        )
        _t._driver._update_step_packet(conn, scope_id, st_id, {"checkpoint": summary[:1000]})
        _t._driver.signal_board_event()
        return _t._ok(scope_id=scope_id, step_id=st_id, checkpointed=True, artifact_id=art.get("id"))

    if action == "adopt_winner":
        is_owner_or_coord, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
        if not (canon_caller or session_id) or not is_owner_or_coord:
            return _t._fail("Only @coordinator or scope owner may adopt a race_group winner.", error_code="unauthorized")
        race_group = _t._text(args.get("race_group"), "race_group", limit=64).strip()
        win_ref = args.get("winner_step_id") if args.get("winner_step_id") is not None else args.get("task")
        win_sid = _t._resolve_step_id_ref(conn, scope_id, win_ref)
        if win_sid <= 0:
            return _t._fail("winner_step_id (or task) is required for action='adopt_winner'")
        win_step = _t._driver._step_fetch(conn, scope_id, win_sid)
        if not win_step:
            return _t._fail(f"winner step #{win_sid} not found in scope {scope_id!r}")
        if not race_group:
            race_group = str(win_step.get("race_group") or "").strip()
        if not race_group:
            return _t._fail("race_group is required (or winner step must belong to a race_group)")
        if str(win_step.get("race_group") or "").strip() != race_group:
            return _t._fail(f"step #{win_sid} does not belong to race_group {race_group!r}")
        racers = conn.execute(
            "SELECT step_id, status, child_session, lane_key FROM steps WHERE scope_id = ? AND race_group = ?",
            (scope_id, race_group),
        ).fetchall()
        if str(win_step.get("status") or "").lower() != "done":
            _t._driver._mark_step_terminal(conn, scope_id, win_sid, "done")
        pruned_ids: list[int] = []
        for r_row in racers:
            r_sid = int(r_row["step_id"])
            if r_sid == win_sid:
                continue
            if str(r_row["status"] or "").lower() not in ("done", "skipped", "cancelled"):
                _t._driver._mark_step_terminal(conn, scope_id, r_sid, "skipped")
            pruned_ids.append(r_sid)
            r_cs = str(r_row["child_session"] or "").strip()
            if r_cs:
                with contextlib.suppress(Exception):
                    _t._driver.wake_member(
                        ctx,
                        conn,
                        scope_id,
                        r_cs,
                        "retire",
                        message=f"Lost race_group '{race_group}' to step #{win_sid}",
                        by_session=session_id,
                    )
        _t._driver.signal_board_event()
        return _t._ok(
            scope_id=scope_id,
            action="adopt_winner",
            race_group=race_group,
            winner_step_id=win_sid,
            pruned_step_ids=pruned_ids,
        )

    if action == "plan_steps":
        is_owner_or_coord, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
        if not (canon_caller or session_id) or not is_owner_or_coord:
            return _t._fail(
                "Only @coordinator or scope owner may plan_steps.",
                error_code="unauthorized",
                next="Ask @coordinator via hive_post(to='@coordinator', message='...', decision=True) to plan new steps.",
            )
        raw_steps = args.get("steps") if args.get("steps") is not None else args.get("subtasks")
        if isinstance(raw_steps, str):
            with contextlib.suppress(Exception):
                raw_steps = json.loads(raw_steps)
        if not isinstance(raw_steps, list) or not raw_steps:
            return _t._fail(
                "steps (or subtasks) must be a non-empty list for action='plan_steps'",
                next='Pass steps=[{"name": "step-1", "objective": "...", "role": "coder"}].',
            )
        idx_by_name: dict[str, int] = {}
        for idx, it in enumerate(raw_steps):
            if isinstance(it, dict) and it.get("name"):
                idx_by_name[str(it["name"]).strip().lstrip("@").lower()] = idx
        norm_specs: list[dict[str, Any]] = []
        for idx, raw_it in enumerate(raw_steps):
            if not isinstance(raw_it, dict):
                return _t._fail(
                    f"steps[{idx}] must be an object",
                    next=f"Replace steps[{idx}] with an object containing name, objective, and role.",
                )
            sname = _t._text(raw_it.get("name"), "name", limit=128).strip() or f"step-{idx + 1}"
            sobj = _t._text(raw_it.get("objective") or raw_it.get("brief"), "objective", limit=16000).strip() or sname
            srole_raw = _t._text(raw_it.get("role") or raw_it.get("role_profile"), "role", limit=64).strip() or "coder"
            sprof = _t._driver.get_role_profile(srole_raw, strict=True)
            spaths = _t._str_list(raw_it.get("paths") if raw_it.get("paths") is not None else raw_it.get("allowed_paths"))
            s_ro = _t._parse_bool(raw_it.get("read_only"), None)
            s_ws = _t._text(raw_it.get("workstream"), "workstream", limit=128).strip()
            s_acc = _t._text(raw_it.get("acceptance_cmd") or raw_it.get("evidence_cmd"), "acceptance_cmd", limit=2000).strip()
            s_cs = _t._parse_json_dict_arg(raw_it.get("contract_schema"))
            s_rf = _t._str_list(raw_it.get("required_fields"))
            pkt: dict[str, Any] = {"objective": sobj}
            if spaths:
                pkt["allowed_paths"] = spaths
            if s_ro is not None:
                pkt["read_only"] = s_ro
            if s_ws:
                pkt["workstream"] = s_ws
            if s_acc:
                pkt["acceptance_cmd"] = s_acc
            if s_cs:
                pkt["contract_schema"] = s_cs
            if s_rf:
                pkt["required_fields"] = s_rf
            dep_indices: list[int] = []
            ext_deps: list[int] = []
            for dep in _t._str_list(raw_it.get("depends_on")):
                dclean = dep.strip().lstrip("@").lower()
                if dclean in idx_by_name:
                    if idx_by_name[dclean] < idx:
                        dep_indices.append(idx_by_name[dclean])
                    else:
                        return _t._fail(
                            f"step dependency {dep!r} creates a forward/self cycle within plan_steps",
                            error_code="dag_cycle",
                            next="Order steps topologically so depends_on only references earlier steps in the list or existing step IDs.",
                        )
                else:
                    did = _t._resolve_step_id_ref(conn, scope_id, dep)
                    if did <= 0:
                        return _t._fail(f"step dependency {dep!r} not found", next="Pass earlier step names or live @names.")
                    ext_deps.append(did)
            norm_specs.append({
                "name": sname,
                "lane_key": sname,
                "role_profile": sprof.name,
                "objective": sobj,
                "allowed_paths": spaths,
                "acceptance_cmd": s_acc,
                "work_packet": pkt,
                "depends_on": ext_deps,
                "depends_on_indices": dep_indices,
            })
        plan_fn = getattr(_t._bus, "plan_steps", None)
        created_planned: list[dict[str, Any]] = []
        if callable(plan_fn):
            p_res = plan_fn(conn, scope_id, norm_specs, actor_session=canon_caller or session_id)
            if isinstance(p_res, dict) and not p_res.get("ok", True):
                return _t._fail(
                    str(p_res.get("error") or "plan_steps failed"),
                    scope_id=scope_id,
                    next="Check step names, roles, and depends_on references with hive_task(action='dag') and retry.",
                )
            raw_created = (p_res.get("steps") if isinstance(p_res, dict) else p_res) or []
            created_planned = [
                {
                    "step_id": int(s["step_id"]),
                    "name": str(s.get("lane_key") or s.get("name") or ""),
                    "role": str(s.get("role_profile") or ""),
                }
                for s in raw_created
                if isinstance(s, dict)
            ]
        else:
            created_ids: list[int] = []
            for spec in norm_specs:
                deps_resolved = list(spec["depends_on"])
                for di in spec["depends_on_indices"]:
                    if 0 <= di < len(created_ids):
                        deps_resolved.append(created_ids[di])
                sid_new = _t._driver._create_step(
                    conn,
                    scope_id,
                    name=spec["name"],
                    role_profile=spec["role_profile"],
                    objective=spec["objective"],
                    allowed_paths=spec["allowed_paths"],
                    acceptance_cmd=spec["acceptance_cmd"],
                    depends_on=deps_resolved,
                    requires_verdict=False,
                    lane_key=spec["lane_key"],
                    extra_packet={k: v for k, v in spec["work_packet"].items() if k not in ("objective", "allowed_paths")},
                )
                created_ids.append(int(sid_new))
                created_planned.append({
                    "step_id": int(sid_new),
                    "name": spec["name"],
                    "role": spec["role_profile"],
                })
        _t._driver.signal_board_event()
        return _t._ok(scope_id=scope_id, action="plan_steps", planned=created_planned, count=len(created_planned))

    if action in ("pause_step", "resume_step"):
        # TOPO-07: park/un-park a single lane. The record lives in SQLite (steps.status +
        # work_packet_json.pause), so a pause survives a restart and the runner/watchdog skip
        # the lane instead of reviving or retrying it.
        is_owner_or_coord, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
        if not (canon_caller or session_id) or not is_owner_or_coord:
            return _t._fail(f"Only @coordinator or scope owner may {action} tasks.", error_code="unauthorized")
        task_ref = args.get("task") if args.get("task") is not None else args.get("step_id")
        target_sid = _t._resolve_step_id_ref(conn, scope_id, task_ref)
        if target_sid <= 0:
            return _t._fail(
                f"task {task_ref!r} not found in scope {scope_id!r}",
                next="Call hive_task(action='dag') to inspect task IDs.",
            )
        reason_p = _t._text(args.get("summary") or args.get("reason"), "reason", limit=2000).strip()
        actor = canon_caller or session_id
        fn = getattr(_t._bus, "step_pause" if action == "pause_step" else "step_resume", None)
        if not callable(fn):
            return _t._fail(f"{action} unavailable in this bus build")
        res_p = fn(conn, scope_id, target_sid, reason=reason_p, actor_session=actor)
        if not isinstance(res_p, dict) or not res_p.get("ok", True):
            return _t._fail(
                str((res_p or {}).get("error") or f"{action} failed"),
                error_code="pause_refused",
                scope_id=scope_id,
                step_id=target_sid,
                next=(
                    "A terminal step cannot be paused; inspect it with hive_task(action='dag') "
                    "and pause an open lane instead."
                ),
            )
        _t._driver.signal_board_event()
        paused_ids_fn = getattr(_t._bus, "paused_step_ids", None)
        paused_now = list(paused_ids_fn(conn, scope_id) or []) if callable(paused_ids_fn) else []
        if action == "pause_step":
            return _t._ok(
                scope_id=scope_id,
                action="pause_step",
                step_id=target_sid,
                status=str(res_p.get("status") or ""),
                from_status=str(res_p.get("from_status") or ""),
                changed=not bool(res_p.get("already")),
                paused_step_ids=paused_now,
                next=(
                    "Plan the prerequisite with hive_task(action='plan_steps', steps=[...]), rewire it with "
                    f"hive_task(action='reparent', task=#{target_sid}, depends_on=[...]), then "
                    f"hive_task(action='resume_step', task=#{target_sid})."
                ),
            )
        return _t._ok(
            scope_id=scope_id,
            action="resume_step",
            step_id=target_sid,
            status=str(res_p.get("status") or ""),
            resumed=bool(res_p.get("resumed")),
            paused_step_ids=paused_now,
            next=(
                "The lane is live again; it will be woken on its next turn."
                if res_p.get("resumed")
                else "That step was not paused; nothing changed."
            ),
        )

    if action in ("cancel", "reparent", "skip", "requeue"):
        is_owner_or_coord, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
        if not (canon_caller or session_id) or not is_owner_or_coord:
            return _t._fail(f"Only @coordinator or scope owner may {action} tasks.", error_code="unauthorized")
        task_ref = args.get("task") if args.get("task") is not None else args.get("step_id")
        target_sid = _t._resolve_step_id_ref(conn, scope_id, task_ref)
        if target_sid <= 0:
            return _t._fail(f"task {task_ref!r} not found in scope {scope_id!r}", next="Call hive_task(action='dag') to inspect task IDs.")
        target_step = _t._driver._step_fetch(conn, scope_id, target_sid)
        if not target_step:
            return _t._fail(f"task #{target_sid} not found in scope {scope_id!r}")
        reason_t = _t._text(args.get("summary") or args.get("reason"), "summary", limit=2000).strip()

        if action == "cancel":
            was_active = str(target_step.get("status") or "").strip().lower() == "active"
            active_child_sid = str(target_step.get("child_session") or "").strip()
            cancel_fn = getattr(_t._bus, "step_cancel", None)
            persisted_status = "skipped"
            if callable(cancel_fn):
                c_res = cancel_fn(conn, scope_id, target_sid, actor_session=canon_caller or session_id, reason=reason_t)
                if isinstance(c_res, dict) and not c_res.get("ok", True):
                    return _t._fail(str(c_res.get("error") or "step cancel failed"), scope_id=scope_id)
                if isinstance(c_res, dict) and c_res.get("status"):
                    persisted_status = str(c_res["status"])
            else:
                def _cancel_fallback_tx() -> None:
                    pkt = _t._driver._json_loads(target_step.get("work_packet_json"), {})
                    if not isinstance(pkt, dict):
                        pkt = {}
                    pkt["cancelled"] = True
                    pkt["cancel_reason"] = reason_t or "cancelled"
                    if canon_caller or session_id:
                        pkt["cancelled_by"] = canon_caller or session_id
                    conn.execute(
                        "UPDATE steps SET status = 'skipped', ended_ts = COALESCE(ended_ts, ?), work_packet_json = ? "
                        "WHERE scope_id = ? AND step_id = ?",
                        (time.time(), json.dumps(pkt, ensure_ascii=False), scope_id, target_sid),
                    )

                _t._driver._db_write(conn, _cancel_fallback_tx)
            runner_cancelled = False
            if was_active and active_child_sid:
                car_fn = getattr(_t._driver, "cancel_active_runner", None)
                if callable(car_fn):
                    with contextlib.suppress(Exception):
                        runner_cancelled = bool(car_fn(scope_id, active_child_sid, reason="cancel"))
            if hasattr(_t._bus, "claim_release_all"):
                with contextlib.suppress(Exception):
                    _t._bus.claim_release_all(conn, scope_id, f"step:{target_sid}")
                if active_child_sid:
                    with contextlib.suppress(Exception):
                        _t._bus.claim_release_all(conn, scope_id, active_child_sid)
            _cancel_claim_waits(conn, scope_id, "", step_id=target_sid, reason="task_cancelled")
            _t._driver.signal_board_event()
            return _t._ok(
                scope_id=scope_id,
                action="cancel",
                step_id=target_sid,
                status=persisted_status,
                cancelled=True,
                **({"runner_cancelled": runner_cancelled} if was_active and active_child_sid else {}),
            )

        if action == "skip":
            skip_fn = getattr(_t._bus, "step_skip", None)
            skip_res: dict[str, Any] = {}
            if callable(skip_fn):
                s_res = skip_fn(conn, scope_id, target_sid, actor_session=canon_caller or session_id, reason=reason_t)
                if isinstance(s_res, dict) and not s_res.get("ok", True):
                    return _t._fail(str(s_res.get("error") or "step skip failed"), scope_id=scope_id)
                skip_res = s_res if isinstance(s_res, dict) else {}
            else:
                _t._driver._mark_step_terminal(conn, scope_id, target_sid, "skipped")
            skip_child_sid = str(target_step.get("child_session") or "").strip()
            if hasattr(_t._bus, "claim_release_all"):
                with contextlib.suppress(Exception):
                    _t._bus.claim_release_all(conn, scope_id, f"step:{target_sid}")
                if skip_child_sid:
                    with contextlib.suppress(Exception):
                        _t._bus.claim_release_all(conn, scope_id, skip_child_sid)
            _cancel_claim_waits(conn, scope_id, "", step_id=target_sid, reason="task_skipped")
            _t._driver.signal_board_event()
            # Skip honesty: skipping an already-terminal step changes nothing, so it must not
            # report status='skipped' (which implies the work was discarded).
            if skip_res.get("already"):
                cur_status = str(skip_res.get("status") or target_step.get("status") or "").strip().lower() or "unknown"
                return _t._ok(
                    scope_id=scope_id,
                    action="skip",
                    step_id=target_sid,
                    status=cur_status,
                    skipped=False,
                    changed=False,
                    already_terminal=True,
                    next=(
                        f"Step #{target_sid} is already {cur_status}; nothing was changed. "
                        "A terminal step cannot be re-labelled as skipped, so it still needs its own "
                        "exit=0 evidence or an independent PASS before the scope can close."
                    ),
                )
            return _t._ok(scope_id=scope_id, action="skip", step_id=target_sid, status="skipped", skipped=True, changed=True)

        if action == "reparent":
            if "depends_on" not in args or args.get("depends_on") is None:
                return _t._fail(
                    "depends_on is required for action='reparent' (pass depends_on=[] to clear dependencies explicitly)",
                    error_code="missing_param",
                    next="Pass depends_on=[step_id, ...] or depends_on=[] to clear.",
                )
            raw_deps_rp = args.get("depends_on")
            new_deps: list[int] = []
            for dep in _t._str_list(raw_deps_rp):
                did = _t._resolve_step_id_ref(conn, scope_id, dep)
                if did <= 0:
                    return _t._fail(f"depends_on target {dep!r} not found", next="Pass valid step IDs or @names.")
                if did not in new_deps:
                    new_deps.append(did)
            if new_deps and _t._has_dag_cycle(conn, scope_id, target_sid, new_deps):
                return _t._fail("Circular depends_on detected; cannot reparent.", error_code="dag_cycle")
            rep_fn = getattr(_t._bus, "step_reparent", None)
            if callable(rep_fn):
                r_res = rep_fn(conn, scope_id, target_sid, depends_on=new_deps, actor_session=canon_caller or session_id)
                if isinstance(r_res, dict) and not r_res.get("ok", True):
                    return _t._fail(str(r_res.get("error") or "step reparent failed"), scope_id=scope_id)
            else:
                _t._driver._db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET depends_on_json = ? WHERE scope_id = ? AND step_id = ?",
                        (json.dumps(new_deps), scope_id, target_sid),
                    ),
                )
            _t._driver.signal_board_event()
            return _t._ok(scope_id=scope_id, action="reparent", step_id=target_sid, depends_on=new_deps)

        # action == "requeue"
        cur_st = str(target_step.get("status") or "").lower()
        is_step_orphaned = bool(int(target_step.get("orphaned") or 0))
        if not is_step_orphaned and cur_st == "active":
            cs_step = str(target_step.get("child_session") or "").strip()
            if cs_step:
                mr_step = _t._bus.member_row(conn, scope_id, cs_step)
                if mr_step is not None:
                    pid_step = int(mr_step.get("owner_pid") or 0)
                    ep_step = str(mr_step.get("boot_epoch_id") or "").strip()
                    if (
                        int(mr_step.get("orphaned") or 0) == 1
                        or (ep_step and ep_step != _t._bus.BOOT_EPOCH_ID)
                        or (pid_step > 0 and pid_step != os.getpid() and not _t._bus._pid_is_alive(pid_step))
                    ):
                        is_step_orphaned = True
        if cur_st == "active" and not is_step_orphaned:
            return _t._fail(
                f"task #{target_sid} is currently active; cancel or wait for submission before requeuing.",
                next=f"Wait for submission, steer the owner, or call hive_task(action='cancel', task={target_sid}) before requeuing.",
            )
        if cur_st in ("done", "skipped", "cancelled") and not bool(_t._parse_bool(args.get("force"), False)):
            return _t._fail(
                f"task #{target_sid} is already terminal ({cur_st}); pass force=true to requeue explicitly.",
                error_code="conflict",
                next=f"Call hive_scope(action='step_control', op='reset', target='{target_sid}', force=true) to intentionally re-run this {cur_st} step.",
            )
        old_child_rq = str(target_step.get("child_session") or "").strip()
        cur_att = max(0, int(target_step.get("attempt") or 0))
        cur_max = max(1, int(target_step.get("max_attempts") or 2))
        new_max = max(cur_max, cur_att + 1)

        def _requeue_tx() -> None:
            cols_st = set(_t._bus._cols(conn, "steps")) if hasattr(_t._bus, "_cols") else set()
            orph_sql = ", orphaned = 0" if "orphaned" in cols_st else ""
            conn.execute(
                f"UPDATE steps SET status = 'pending', child_session = NULL, subagent_id = NULL, "
                f"started_ts = NULL, ended_ts = NULL, escalation_json = NULL, max_attempts = ?{orph_sql} "
                f"WHERE scope_id = ? AND step_id = ?",
                (new_max, scope_id, target_sid),
            )

        _t._driver._db_write(conn, _requeue_tx)
        if hasattr(_t._bus, "claim_release_all"):
            with contextlib.suppress(Exception):
                _t._bus.claim_release_all(conn, scope_id, f"step:{target_sid}")
            if old_child_rq:
                with contextlib.suppress(Exception):
                    _t._bus.claim_release_all(conn, scope_id, old_child_rq)
        _cancel_claim_waits(conn, scope_id, "", step_id=target_sid, reason="task_requeued")
        _t._driver.signal_board_event()
        return _t._ok(scope_id=scope_id, action="requeue", step_id=target_sid, status="pending", max_attempts=new_max, recovered_orphan=is_step_orphaned)

    return _t._fail(
        "action must be one of: dag, claim, split, plan_steps, request_helper, lease, checkpoint, adopt_winner, cancel, reparent, "
        "skip, requeue, pause_step, resume_step"
    )

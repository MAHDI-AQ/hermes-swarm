"""Swarm bus submodule: autonomic.py — v26.0 Wave 3.2 self-healing mechanics.

Three deterministic closures that keep an unattended swarm moving without a human:

* **Failure reshaping** — a *first* attempt that died on a plumbing ceiling (a wall-clock
  timeout, an exhausted context window, a degenerate loop) is not a defect the identical
  prompt can fix. The step is split along the file scope it already declares, so attempt 2
  works a smaller problem. The split is derived from the step row, never from an LLM, so the
  same failure always reshapes the same way.
* **Closed-loop conflict resolution** — a merge conflict at submit or at close seeds an
  ``@refinery`` step with both lane diffs, both lane goals and the conflicted files, and
  chains an independent ``@verifier`` on ``swarm/<scope>/integrate``. The operator is only
  interrupted when refining *and* verification both fail.
* **Bounded headless Primary arbitration** — a level-3 question asked while the Primary has
  no active turn is answered from context the operator already gave, in one bounded
  read-only turn; anything the context cannot settle becomes a level-4 decision card with a
  recommended default instead of an open-ended question.

DAG mutation itself stays in :mod:`_bus.steps_dag`; this submodule reuses its atomic
insert/rewire helpers through the ``bus`` facade so a reshape is as atomic as a split.
"""
from __future__ import annotations

import contextlib, json, os, re, sqlite3, threading
from typing import Any

from ._ref import bus_ref as _b

# ── Failure reshaping ────────────────────────────────────────────────────────

RESHAPE_FAILURE_KINDS: tuple[str, ...] = ("context_length_exceeded", "timeout", "loop_entropy")

_RESHAPE_MAX_PARTS = 6

_FAILURE_SIGNATURES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("context_length_exceeded", re.compile(
        r"context[_ -]?(?:length|window)[_ -]?(?:exceeded|overflow|limit)|maximum context|prompt is too long|too many tokens",
        re.I,
    )),
    ("timeout", re.compile(r"\btime[ _-]?d?[ _-]?out\b|\btimeout\b|deadline exceeded|\bstalled\b", re.I)),
    ("loop_entropy", re.compile(r"loop[ _-]?entropy|repetit|repeating(?: the)? same|no (?:net )?progress|degenerat", re.I)),
)

_FILE_TOKEN_RE = re.compile(r"(?<![\w/.-])((?:[\w@.-]+/)*[\w@.-]+\.[A-Za-z][A-Za-z0-9]{0,7})(?![\w/.-])")


def classify_failure_kind(*texts: Any) -> str:
    """Map raw failure prose onto one deterministic reshape kind (``""`` when not reshapeable).

    The context ceiling is checked first: a truncated turn usually also reports a stall, and
    splitting by file only helps when the window — not the clock — was the wall.
    """
    blob = " ".join(str(t) for t in texts if t).strip()
    if not blob:
        return ""
    for kind, rx in _FAILURE_SIGNATURES:
        if rx.search(blob):
            return kind
    return ""


def _packet_files(packet: dict[str, Any]) -> list[str]:
    """Collect the concrete file scope a step already declares (globs and bare directories excluded)."""
    out: list[str] = []

    def _add(raw: Any) -> None:
        for it in (raw if isinstance(raw, (list, tuple, set)) else [raw]):
            s = str(it or "").strip().replace("\\", "/")
            if s.startswith("./"):
                s = s[2:]
            if not s or s in (".", "..") or any(ch in s for ch in "*?[]") or s.endswith("/"):
                continue
            if "/" not in s and "." not in s:
                continue
            if s not in out:
                out.append(s)

    for key in ("allowed_paths", "files", "target_files", "files_changed"):
        if packet.get(key):
            _add(packet.get(key))
    if not out:
        for key in ("objective", "goal", "brief"):
            for match in _FILE_TOKEN_RE.finditer(str(packet.get(key) or "")):
                _add(match.group(1))
    return out[:32]


def plan_reshape_subtasks(step: dict[str, Any], *, kind: str, max_parts: int = _RESHAPE_MAX_PARTS) -> list[dict[str, Any]]:
    """Split one step into ordered, single-file-scoped sub-steps (pure; no I/O, no LLM)."""
    packet = _b._parse_meta(step.get("work_packet_json"))
    files = _packet_files(packet)
    if not files:
        return []
    fkind = str(kind or "").strip().lower()
    pid = int(step.get("step_id") or 0)
    parts = max(1, min(int(max_parts or _RESHAPE_MAX_PARTS), len(files)))
    size = -(-len(files) // parts)
    chunks = [files[i:i + size] for i in range(0, len(files), size)]
    goal = str(packet.get("objective") or packet.get("goal") or step.get("name") or "").strip()
    needs_verdict = int(step.get("requires_verdict") or 0)
    subtasks: list[dict[str, Any]] = []
    for idx, chunk in enumerate(chunks):
        label = f"{step.get('name') or pid} [{idx + 1}/{len(chunks)}] {chunk[0].rsplit('/', 1)[-1]}"[:128]
        objective = (
            f"Reshaped from step #{pid} after {fkind or 'failure'}: finish {', '.join(chunk)} only. "
            f"Original objective: {goal}"
        )[:1800]
        sub: dict[str, Any] = {
            "name": label,
            "lane_key": label,
            "kind": str(step.get("kind") or "lane"),
            "objective": objective,
            "allowed_paths": list(chunk),
            "max_attempts": int(step.get("max_attempts") or 2),
            "depends_on_indices": [idx - 1] if idx else [],
            "work_packet": {
                "objective": objective,
                "allowed_paths": list(chunk),
                "reshape_of": pid,
                "reshape_kind": fkind,
                "reshape_part": idx + 1,
                "reshape_parts": len(chunks),
                "auto_spawn_on_ready": True,
            },
        }
        if needs_verdict and idx == len(chunks) - 1:
            # The chain is verified once, on the sub-step that finalizes it.
            sub["requires_verdict"] = 1
        subtasks.append(sub)
    return subtasks


def reshape_step_for_failure(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    reason: str = "",
    kind: str = "",
    actor_session: str = "",
    max_parts: int = _RESHAPE_MAX_PARTS,
) -> dict[str, Any]:
    """Atomically reshape a failed step into file-scoped sub-steps and rewire its dependants.

    Returns ``{"ok": False, "reshaped": False, "reason": …}`` whenever the step is not a
    reshape candidate, so the caller falls back to the historical retry/freeze path.
    """
    if not scope_id or int(step_id or 0) <= 0:
        raise ValueError("scope_id and valid step_id are required")
    pid = int(step_id)
    clean_reason = str(reason or "").strip()[:4000]

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return {"ok": False, "reshaped": False, "reason": "scope_missing_or_closed"}
        step = _b.step_get(conn, scope_id, pid)
        if step is None:
            return {"ok": False, "reshaped": False, "reason": "step_not_found"}
        role = str(step.get("role_profile") or "").strip().lower()
        prof = _b._policies.resolve_role_profile(role)
        if _b._policies.is_coordinator_role(role) or prof.can_judge or prof.name == "refinery":
            return {"ok": False, "reshaped": False, "reason": "role_not_reshapeable", "role_profile": role}
        if str(step.get("status") or "") in ("done", "skipped", "cancelled"):
            return {"ok": False, "reshaped": False, "reason": "step_terminal", "status": str(step.get("status") or "")}
        packet = _b._parse_meta(step.get("work_packet_json"))
        if packet.get("split_from_step") or packet.get("reshape_of"):
            return {"ok": False, "reshaped": False, "reason": "nested_reshape_refused"}
        if int(step.get("attempt") or 1) > 1:
            return {"ok": False, "reshaped": False, "reason": "attempt_advanced", "attempt": int(step.get("attempt") or 1)}
        fkind = str(kind or classify_failure_kind(
            clean_reason, packet.get("last_failure"), packet.get("failure_delta"), packet.get("error_code"),
        )).strip().lower()
        if fkind not in RESHAPE_FAILURE_KINDS:
            return {"ok": False, "reshaped": False, "reason": "not_reshape_kind", "failure_kind": fkind}
        subtasks = plan_reshape_subtasks(step, kind=fkind, max_parts=max_parts)
        if not subtasks:
            return {"ok": False, "reshaped": False, "reason": "no_file_scope", "failure_kind": fkind}
        try:
            orig_deps: Any = json.loads(step.get("depends_on_json") or "[]")
        except Exception:
            orig_deps = []
        created_ids, _ = _b._insert_subtasks_dag_tx(
            conn,
            scope_id,
            subtasks,
            default_role=role or "coder",
            default_kind=str(step.get("kind") or "lane").strip().lower(),
            default_deps=orig_deps,
            default_git_base_sha=str(step.get("git_base_sha") or ""),
            default_race_group=str(step.get("race_group") or ""),
            name_prefix=str(step.get("name") or pid),
            split_from_step=pid,
            wave_num=int(step.get("wave_num") or 1),
        )
        rewired: list[int] = []
        ph_rw = ",".join("?" * len(_b.STEP_NON_TERMINAL))
        for other in conn.execute(
            f"SELECT step_id, depends_on_json FROM steps WHERE scope_id=? AND step_id!=? AND status IN ({ph_rw})",
            (scope_id, pid, *_b.STEP_NON_TERMINAL),
        ).fetchall():
            oid = int(other["step_id"])
            if oid in created_ids:
                continue
            try:
                cur_expr = json.loads(other["depends_on_json"] or "[]")
            except Exception:
                continue
            nxt_expr = _b._rewire_dep_expr(cur_expr, pid, created_ids)
            if nxt_expr != cur_expr:
                conn.execute(
                    "UPDATE steps SET depends_on_json=? WHERE scope_id=? AND step_id=?",
                    (json.dumps(nxt_expr, ensure_ascii=False), scope_id, oid),
                )
                rewired.append(oid)
        now = _b._now()
        ppkt = _b._parse_meta(step.get("work_packet_json"))
        ppkt["reshape_into"] = list(created_ids)
        ppkt["reshape_kind"] = fkind
        ppkt["reshape_reason"] = clean_reason
        ppkt["reshape_parts"] = len(created_ids)
        if actor_session:
            ppkt["reshaped_by"] = actor_session
        conn.execute(
            "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=? WHERE scope_id=? AND step_id=?",
            (now, json.dumps(ppkt, ensure_ascii=False), scope_id, pid),
        )
        rel_rows = conn.execute(
            "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?",
            (scope_id, f"step:{pid}"),
        ).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{pid}"))
        for rr in rel_rows:
            _b._log_claim_history(
                conn, scope_id, str(rr["item"]), holder_session=f"step:{pid}", action="release",
                actor_session=actor_session or "step_reshape", lease_gen=int(rr["lease_gen"] or 1), ts=now,
                expires_ts=float(rr["expires_ts"] or 0.0),
            )
        _b._sync_member_roster_after_step_stop_tx(conn, scope_id, str(step.get("child_session") or ""), now)
        created_rows = [_b.step_get(conn, scope_id, cid) for cid in created_ids]
        return {
            "ok": True,
            "reshaped": True,
            "scope_id": scope_id,
            "step_id": pid,
            "failure_kind": fkind,
            "created_step_ids": created_ids,
            "steps": [r for r in created_rows if r is not None],
            "rewired_steps": rewired,
        }

    res = _b._run_immediate(conn, _op)
    if not res.get("reshaped"):
        return res
    _b._publish_scope_event(
        conn,
        "step.reshaped",
        root_swarm_id=str((_b.scope_get(conn, scope_id) or {}).get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        payload={
            "step_id": pid,
            "failure_kind": res["failure_kind"],
            "created_step_ids": res["created_step_ids"],
            "rewired_steps": res["rewired_steps"],
        },
    )
    return res


def reshape_failed_step(
    conn: sqlite3.Connection, scope_id: str, step_id: int, *, reason: str = "", actor_session: str = "",
) -> dict[str, Any]:
    """Classify a failure from the step row and reshape it in one call (never raises on a miss)."""
    if not scope_id or int(step_id or 0) <= 0:
        return {"ok": False, "reshaped": False, "reason": "step_not_found"}
    step = _b.step_get(conn, scope_id, int(step_id))
    if step is None:
        return {"ok": False, "reshaped": False, "reason": "step_not_found"}
    packet = _b._parse_meta(step.get("work_packet_json"))
    kind = classify_failure_kind(reason, packet.get("last_failure"), packet.get("failure_delta"), packet.get("error_code"))
    if kind not in RESHAPE_FAILURE_KINDS:
        return {"ok": False, "reshaped": False, "reason": "not_reshape_kind", "failure_kind": kind}
    return reshape_step_for_failure(conn, scope_id, int(step_id), reason=reason, kind=kind, actor_session=actor_session)


def scope_needs_refinery(conn: sqlite3.Connection, scope_id: str) -> bool:
    """Only run refinery if >=2 mutators used worktrees or edited overlapping files."""
    wt_rows = conn.execute(
        "SELECT DISTINCT role_profile, trim(worktree_path) AS wt FROM roster"
        " WHERE scope_id=? AND trim(worktree_path)!=''",
        (scope_id,),
    ).fetchall()
    wt_mutators = {
        os.path.normcase(os.path.normpath(str(r["wt"])))
        for r in wt_rows
        if _b._policies.resolve_role_profile(str(r["role_profile"] or "")).needs_refinery
    }
    if len(wt_mutators) >= 2:
        return True
    rows = conn.execute(
        "SELECT a.step_id, a.meta_json, s.role_profile FROM artifacts a JOIN steps s"
        " ON a.scope_id = s.scope_id AND a.step_id = s.step_id"
        " WHERE a.scope_id=? AND a.type='delta'",
        (scope_id,),
    ).fetchall()
    seen_files: dict[str, int] = {}
    for r in rows:
        if not _b._policies.resolve_role_profile(str(r["role_profile"] or "")).needs_refinery:
            continue
        sid = int(r["step_id"] or 0)
        for fp in (_b._parse_meta(r["meta_json"]).get("files_changed") or []):
            norm = os.path.normcase(os.path.normpath(str(fp).strip()))
            if not norm:
                continue
            prev = seen_files.get(norm)
            if prev is not None and prev != sid:
                return True
            seen_files[norm] = sid
    return False


# ── Closed-loop conflict resolution ─────────────────────────────────────────

CONFLICT_REFINERY_LANE = "refinery-conflict"
CONFLICT_VERIFIER_LANE = "verify-integrate"

_REFINERY_INSERT = (
    "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, depends_on_json,"
    " work_packet_json, requires_verdict, evidence_cmd, git_base_sha, lane_key)"
    " VALUES(?, ?, ?, 'lane', 'pending', 1, 2, ?, ?, ?, '', '', ?)"
)


def conflict_queue_rows(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    """Merge-queue rows currently parked on a conflict for this scope (read-only)."""
    if not scope_id:
        return []
    try:
        rows = _b.merge_queue_list(conn, scope_id, state="conflict", limit=50) or []
    except Exception:
        return []
    return [r for r in rows if str((r or {}).get("state") or "").strip().lower() == "conflict"]


def _conflict_lane_seed(conn: sqlite3.Connection, scope_id: str, row: dict[str, Any]) -> dict[str, Any]:
    """One side of the conflict: who wrote what, their goal, and the diff they produced."""
    sid = int(row.get("step_id") or 0)
    step = _b.step_get(conn, scope_id, sid) if sid > 0 else None
    packet = _b._parse_meta((step or {}).get("work_packet_json"))
    diff = ""
    if sid > 0:
        art = conn.execute(
            "SELECT body FROM artifacts WHERE scope_id=? AND step_id=? AND type='delta' ORDER BY id DESC LIMIT 1",
            (scope_id, sid),
        ).fetchone()
        if art is not None:
            diff = str(art["body"] or "")
    return {
        "step_id": sid,
        "lane_name": str(row.get("lane_name") or (step or {}).get("lane_key") or (step or {}).get("name") or ""),
        "branch_name": str(row.get("branch_name") or ""),
        "base_sha": str(row.get("base_sha") or ""),
        "goal": str(packet.get("objective") or packet.get("goal") or (step or {}).get("name") or "")[:1200],
        "conflict_files": [str(f) for f in (row.get("conflict_files") or []) if str(f or "").strip()],
        "diff_excerpt": diff[:6000],
    }


def ensure_conflict_refinery(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    strict: bool = True,
    actor_session: str = "",
    integrate_branch: str = "",
) -> dict[str, Any]:
    """Auto-create the seeded ``@refinery`` plus its chained independent ``@verifier``.

    Idempotent: one conflict chain per scope. ``strict`` marks the refinery step
    ``requires_verdict=1`` so close stays gated on the independent verdict.
    """
    if not scope_id:
        raise ValueError("scope_id is required")

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return {"ok": False, "created": False, "reason": "scope_missing_or_closed"}
        rows = conflict_queue_rows(conn, scope_id)
        if not rows:
            return {"ok": True, "created": False, "reason": "no_conflict"}
        existing_ref = conn.execute(
            "SELECT step_id FROM steps WHERE scope_id=? AND lower(role_profile)='refinery' ORDER BY step_id ASC LIMIT 1",
            (scope_id,),
        ).fetchone()
        if existing_ref is not None:
            ref_id = int(existing_ref["step_id"])
            ver_row = conn.execute(
                "SELECT step_id, work_packet_json FROM steps WHERE scope_id=? AND lower(role_profile)='verifier'"
                " ORDER BY step_id ASC",
                (scope_id,),
            ).fetchall()
            ver_id = next(
                (int(r["step_id"]) for r in ver_row
                 if int(_b._parse_meta(r["work_packet_json"]).get("verify_of_step") or 0) == ref_id),
                0,
            )
            return {
                "ok": True,
                "created": False,
                "already": True,
                "reason": "conflict_chain_exists",
                "refinery_step_id": ref_id,
                "verifier_step_id": ver_id,
            }
        if conn.execute(
            "SELECT 1 FROM steps WHERE scope_id=? AND status='active' LIMIT 1", (scope_id,)
        ).fetchone() is not None:
            # Never fight a live lane; the chain is created on the next completion.
            return {"ok": True, "created": False, "reason": "active_steps", "deferred": True}
        seeds = [_conflict_lane_seed(conn, scope_id, r) for r in rows]
        conflict_files: list[str] = []
        for seed in seeds:
            for fp in seed["conflict_files"]:
                if fp not in conflict_files:
                    conflict_files.append(fp)
        lane_branch = next((seed["branch_name"] for seed in seeds if seed["branch_name"]), "")
        int_branch = str(integrate_branch or f"swarm/{scope_id}/integrate")
        goals = " | ".join(f"@{s['lane_name']}: {s['goal']}" for s in seeds if s["goal"])
        objective = (
            f"Resolve the merge conflict on {int_branch} and integrate every lane. "
            f"Lane goals — {goals or 'see lane_diffs'}. Conflicted files: {', '.join(conflict_files) or 'see merge_queue'}. "
            "Keep both sides' intent where compatible, then leave the tree green. Submit the integrated result."
        )[:4000]
        ref_packet: dict[str, Any] = {
            "objective": objective,
            "lane_key": CONFLICT_REFINERY_LANE,
            "integrate_branch": int_branch,
            "lane_branch": lane_branch,
            "conflict_files": conflict_files,
            "lane_diffs": seeds,
            "resolves_conflict": True,
            "merge_queue_ids": [int(r.get("id") or 0) for r in rows],
            "auto_spawn_on_ready": True,
        }
        requires_verdict = 1 if strict else 0
        ref_id = int(conn.execute(
            _REFINERY_INSERT,
            (scope_id, CONFLICT_REFINERY_LANE, "refinery", "[]", json.dumps(ref_packet, ensure_ascii=False),
             requires_verdict, CONFLICT_REFINERY_LANE),
        ).lastrowid or 0)
        ver_packet: dict[str, Any] = {
            "objective": (
                f"Independently verify the conflict resolution on {int_branch}: both lanes' intent preserved, "
                f"no markers left, {', '.join(conflict_files) or 'the conflicted files'} coherent, suite green. "
                "Submit PASS or FAIL for the refinery step."
            ),
            "verify_of_step": ref_id,
            "target_step_id": ref_id,
            "verify_of_attempt": 1,
            "verify_integrate_branch": int_branch,
            "conflict_files": conflict_files,
            "resolves_conflict": True,
            "auto_spawn_on_ready": True,
            "lane_key": CONFLICT_VERIFIER_LANE,
        }
        ver_id = int(conn.execute(
            _REFINERY_INSERT,
            (scope_id, CONFLICT_VERIFIER_LANE, "verifier", json.dumps([ref_id]),
             json.dumps(ver_packet, ensure_ascii=False), 0, CONFLICT_VERIFIER_LANE),
        ).lastrowid or 0)
        ref_packet["verify_step_id"] = ver_id
        ref_packet["created_ts"] = _b._now()
        ref_packet["created_by"] = actor_session or "loop-driver"
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(ref_packet, ensure_ascii=False), scope_id, ref_id),
        )
        return {
            "ok": True,
            "created": True,
            "scope_id": scope_id,
            "refinery_step_id": ref_id,
            "verifier_step_id": ver_id,
            "conflict_files": conflict_files,
            "integrate_branch": int_branch,
            "requires_verdict": bool(requires_verdict),
            "lane_diff_count": sum(1 for s in seeds if s["diff_excerpt"]),
        }

    res = _b._run_immediate(conn, _op)
    if not res.get("created"):
        # Idempotent re-entry is also the moment to release an already-submitted verifier.
        with contextlib.suppress(Exception):
            res = {**res, "verifier_ready": promote_chained_verifier(conn, scope_id)}
        return res
    _b._publish_scope_event(
        conn,
        "conflict.refinery_chained",
        root_swarm_id=str((_b.scope_get(conn, scope_id) or {}).get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        payload={
            "refinery_step_id": res["refinery_step_id"],
            "verifier_step_id": res["verifier_step_id"],
            "conflict_files": res["conflict_files"],
        },
    )
    return res


def settle_conflict_queue_after_verdict(
    conn: sqlite3.Connection,
    scope_id: str,
    verdict: str,
    *,
    queue_ids: list[int] | None = None,
    summary: str = "",
) -> int:
    """Close the loop: a PASS verdict lands only the queue rows the refinery was seeded with."""
    if str(verdict or "").strip().upper() != "PASS":
        return 0
    wanted = {int(x) for x in (queue_ids or []) if int(x or 0) > 0}
    done = 0
    note = summary or f"resolved by @{CONFLICT_REFINERY_LANE} on the integrate branch (verified)"
    for row in conflict_queue_rows(conn, scope_id):
        if wanted and int(row.get("id") or 0) not in wanted:
            continue
        try:
            res = _b.merge_queue_update(conn, int(row.get("id") or 0), state="merged", resolution_summary=note[:2000])
        except Exception:
            continue
        if isinstance(res, dict) and res.get("ok"):
            done += 1
    return done


def _conflict_chain_verdict(conn: sqlite3.Connection, scope_id: str) -> tuple[int, str, list[int]]:
    """``(refinery_step_id, verdict, seeded_queue_ids)`` for this scope's conflict chain.

    Only an *independent* judge counts, so a refinery can never verify its own integration.
    """
    ref = conn.execute(
        "SELECT step_id, work_packet_json FROM steps WHERE scope_id=? AND lower(role_profile)='refinery'"
        " AND work_packet_json LIKE '%\"resolves_conflict\": true%' ORDER BY step_id ASC LIMIT 1",
        (scope_id,),
    ).fetchone()
    if ref is None:
        return 0, "", []
    ref_id = int(ref["step_id"])
    seeded = [int(x) for x in (_b._parse_meta(ref["work_packet_json"]).get("merge_queue_ids") or []) if int(x or 0) > 0]
    try:
        independent = _b._step_independent_verdict(conn, scope_id, _b.step_get(conn, scope_id, ref_id) or {})
    except Exception:
        independent = None
    return ref_id, str((independent or ("",))[0] or "").strip().upper(), seeded


def _conflict_refinery_row(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any] | None:
    """The seeded ``@refinery`` row for this scope's conflict chain, if there is one."""
    row = conn.execute(
        "SELECT step_id, status, requires_verdict, work_packet_json FROM steps WHERE scope_id=?"
        " AND lower(role_profile)='refinery' AND work_packet_json LIKE '%\"resolves_conflict\": true%'"
        " ORDER BY step_id ASC LIMIT 1",
        (scope_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def _chained_verifier_row(conn: sqlite3.Connection, scope_id: str, ref_id: int) -> dict[str, Any] | None:
    """The verifier step chained *after* the refinery step (``verify_of_step`` points at it)."""
    if not ref_id:
        return None
    for row in conn.execute(
        "SELECT step_id, status, depends_on_json, work_packet_json FROM steps WHERE scope_id=?"
        " AND lower(role_profile)='verifier' ORDER BY step_id ASC",
        (scope_id,),
    ).fetchall():
        packet = _b._parse_meta(row["work_packet_json"]) if not isinstance(row["work_packet_json"], dict) else row["work_packet_json"]
        if int((packet or {}).get("verify_of_step") or 0) == int(ref_id):
            return {**dict(row), "packet": packet}
    return None


def _step_submitted(conn: sqlite3.Connection, scope_id: str, step_id: int) -> bool:
    """True when *step_id* has actually been submitted (a submit delta exists for it).

    ``waiting`` is ambiguous on its own — a ``requires_verdict`` step parks there after a
    submit, but a step that asked for more information parks there too. The submit artifact is
    the unambiguous "the work is on the tree" signal.
    """
    if not step_id:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM artifacts WHERE scope_id=? AND step_id=? AND type='delta' AND name='submit' LIMIT 1",
            (scope_id, int(step_id)),
        ).fetchone()
    except Exception:
        return False
    return row is not None


def promote_chained_verifier(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    """Make the chained ``@verifier`` claimable as soon as the refinery has submitted.

    The chain used to deadlock: the verifier depended on the refinery step reaching a terminal
    status, while a ``requires_verdict`` refinery parks on ``waiting`` until a verdict that only
    that verifier can produce. Nothing could claim the verify lane, so the close gate refused
    forever. The dependency is released here — idempotently, and only once the refinery's submit
    is on record — so the chain becomes claimable/verifiable again.
    """
    ref = _conflict_refinery_row(conn, scope_id)
    if ref is None:
        return {"ok": True, "promoted": False, "reason": "no_conflict_chain"}
    ref_id = int(ref.get("step_id") or 0)
    ver = _chained_verifier_row(conn, scope_id, ref_id)
    if ver is None:
        return {"ok": True, "promoted": False, "reason": "no_chained_verifier", "refinery_step_id": ref_id}
    ver_id = int(ver.get("step_id") or 0)
    if str(ver.get("status") or "") != "pending":
        return {"ok": True, "promoted": False, "reason": "verifier_not_pending", "refinery_step_id": ref_id,
                "verifier_step_id": ver_id}
    try:
        deps = json.loads(ver.get("depends_on_json") or "[]")
    except Exception:
        deps = []
    if not deps:
        return {"ok": True, "promoted": False, "reason": "already_ready", "refinery_step_id": ref_id,
                "verifier_step_id": ver_id}
    ref_status = str(ref.get("status") or "").strip().lower()
    if ref_status in ("failed", "cancelled", "blocked"):
        return {"ok": True, "promoted": False, "reason": "refinery_did_not_land", "refinery_step_id": ref_id,
                "verifier_step_id": ver_id}
    if ref_status not in ("done", "skipped") and not _step_submitted(conn, scope_id, ref_id):
        return {"ok": True, "promoted": False, "reason": "refinery_not_submitted", "refinery_step_id": ref_id,
                "verifier_step_id": ver_id}

    def _clear() -> int:
        cur = conn.execute(
            "UPDATE steps SET depends_on_json='[]' WHERE scope_id=? AND step_id=? AND status='pending'",
            (scope_id, ver_id),
        )
        return int(cur.rowcount or 0)

    changed = _b._run_immediate(conn, _clear)
    if not changed:
        return {"ok": True, "promoted": False, "reason": "race_lost", "refinery_step_id": ref_id,
                "verifier_step_id": ver_id}
    with contextlib.suppress(Exception):
        _b._publish_scope_event(
            conn,
            "conflict.verifier_ready",
            root_swarm_id=str((_b.scope_get(conn, scope_id) or {}).get("root_swarm_id") or scope_id),
            scope_id=scope_id,
            payload={"refinery_step_id": ref_id, "verifier_step_id": ver_id, "lane_key": CONFLICT_VERIFIER_LANE},
        )
    return {
        "ok": True,
        "promoted": True,
        "reason": "refinery_submitted",
        "refinery_step_id": ref_id,
        "verifier_step_id": ver_id,
        "previous_depends_on": deps,
    }


def reconcile_conflict_chain(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    strict: bool = True,
    actor_session: str = "",
) -> dict[str, Any]:
    """One entrypoint per completion: settle a judged conflict, else seed/spawn the chain.

    ``created`` is the only state the runner must act on (spawn the refinery). A ``failed``
    result means refinery *and* verification both ended without landing the lanes — the
    point at which a human is allowed to be interrupted.
    """
    if not conflict_queue_rows(conn, scope_id):
        return {"ok": True, "created": False, "reason": "no_conflict"}
    # A submitted refinery releases its chained verifier first: otherwise the verify lane can
    # never be claimed (the refinery waits for the verdict the verifier owes it) and the chain
    # parks until a human forces the close.
    promoted = promote_chained_verifier(conn, scope_id)
    ref_id, verdict, seeded = _conflict_chain_verdict(conn, scope_id)
    if ref_id and verdict == "PASS":
        settled = settle_conflict_queue_after_verdict(conn, scope_id, verdict, queue_ids=seeded)
        return {"ok": True, "created": False, "settled": settled, "refinery_step_id": ref_id,
                "reason": "conflict_settled", "verifier_ready": promoted}
    if ref_id and str(verdict or "").strip().upper() == "FAIL":
        return {"ok": True, "created": False, "failed": True, "refinery_step_id": ref_id,
                "reason": "verification_failed", "verifier_ready": promoted}
    res = ensure_conflict_refinery(conn, scope_id, strict=strict, actor_session=actor_session)
    return {**res, "verifier_ready": promoted}


# ── Bounded headless Primary arbitration (level-3 closure) ───────────────────

_LEVEL3 = 3
_ARBITRATION_TIMEOUT_S = 8.0


def _escalation_rung(esc: dict[str, Any]) -> int:
    try:
        return int(_b.escalation_level(esc) or 0)
    except Exception:
        return int(esc.get("level") or 0)


def open_level3_questions(conn: sqlite3.Connection, scope_id: str, *, limit: int = 4) -> list[dict[str, Any]]:
    """Open level-3 questions *asked by a coordinator/lead* in this scope.

    Only a coordinator's ambiguity ask is eligible for headless closure. A worker's ask that
    reached the Primary rung (no coordinator in the scope) and a freeze ticket are answers
    only the real Primary or the person may give, so they keep their own routing.
    """
    if not scope_id:
        return []
    rows = conn.execute(
        "SELECT step_id, name, role_profile, child_session, attempt, status, escalation_json FROM steps"
        " WHERE scope_id=? AND escalation_json IS NOT NULL AND escalation_json!=''"
        " AND status IN ('waiting', 'blocked', 'active') ORDER BY step_id ASC",
        (scope_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        esc = _b._parse_meta(r["escalation_json"])
        if esc.get("state") != "open":
            continue
        if esc.get("frozen") or "frozen after" in str(esc.get("question") or "").lower():
            # A freeze ticket is a stall escalation, not an ambiguity question.
            continue
        aud = str(esc.get("audience") or "").strip().lower()
        if _escalation_rung(esc) != _LEVEL3 and aud != "primary":
            continue
        asked_by = str(esc.get("asked_by") or "").strip()
        asker = _b.member_row(conn, scope_id, asked_by) if asked_by else None
        if asker is None or not _b._policies.is_coordinator_role(str(asker.get("role_profile") or "")):
            continue
        out.append({"step_id": int(r["step_id"]), "step": dict(r), "escalation": esc, "level": _LEVEL3})
        if len(out) >= max(1, int(limit or 4)):
            break
    return out


def _bounded_primary_turn(fn: Any, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    """Run one read-only Primary turn under a hard wait budget; a hung turn yields no answer."""
    if not callable(fn):
        return {}
    budget = max(0.1, float(timeout_s or _ARBITRATION_TIMEOUT_S))
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["result"] = fn(payload)
        except Exception as exc:  # a failed turn is "no answer", never a crash
            box["error"] = f"{type(exc).__name__}: {exc}"

    worker = threading.Thread(target=_target, name="swarm-primary-arbitration", daemon=True)
    worker.start()
    worker.join(budget)
    if worker.is_alive():
        return {"ok": False, "error": "arbitration_timeout", "timeout_s": budget}
    if box.get("error"):
        return {"ok": False, "error": str(box["error"])[:600]}
    res = box.get("result")
    return res if isinstance(res, dict) else {}


def _answer_from_prior_context(scope: dict[str, Any], esc: dict[str, Any]) -> dict[str, Any]:
    """Answer only when prior user context makes the question unambiguous."""
    blob = f"{esc.get('question') or ''} {esc.get('tried') or ''}".lower()
    anchor = _b._parse_meta(scope.get("vision_anchor_json"))
    hints: list[tuple[str, str]] = []
    for key in ("decisions", "answers", "preferences"):
        table = anchor.get(key)
        if isinstance(table, dict):
            hints.extend((str(k or "").strip().lower(), str(v)) for k, v in table.items() if str(k or "").strip())
    for key in ("decision", "default", "answer"):
        val = str(esc.get(key) or anchor.get(key) or "").strip()
        if val:
            hints.append((key, val))
    matched = [(k, v) for k, v in hints if k and k in blob and v]
    if len({v for _, v in matched}) == 1:
        return {"answer": matched[0][1], "confident": True, "source": f"prior_context:{matched[0][0]}"}
    declared = str(esc.get("recommended_default") or anchor.get("default_decision") or "").strip()
    if declared:
        return {"answer": declared, "confident": True, "source": "declared_default"}
    return {"answer": "", "confident": False, "source": ""}


def _decision_card(esc: dict[str, Any], scope_id: str, step_id: int) -> dict[str, Any]:
    """Structured multiple-choice card with a recommended default (never an open-ended ask)."""
    question = str(esc.get("question") or "").strip()
    options: list[dict[str, Any]] = []
    raw = esc.get("options")
    if isinstance(raw, list):
        for idx, opt in enumerate(raw[:6]):
            if isinstance(opt, dict):
                oid = str(opt.get("id") or opt.get("label") or f"opt{idx + 1}")[:60]
                label = str(opt.get("label") or opt.get("text") or oid)[:300]
                options.append({"id": oid, "label": label, "recommended": bool(opt.get("recommended"))})
            else:
                label = str(opt or "").strip()[:300]
                if label:
                    options.append({"id": f"opt{idx + 1}", "label": label, "recommended": False})
    if not options:
        parts = [p.strip(" .;?!") for p in re.split(r"\s+or\s+", question) if p.strip(" .;?!")]
        if 1 < len(parts) <= 4:
            options = [{"id": f"opt{i + 1}", "label": p[:300], "recommended": i == 0} for i, p in enumerate(parts)]
    if not options:
        options = [
            {"id": "proceed", "label": "Proceed with the deepest safe default and keep the swarm running", "recommended": True},
            {"id": "hold", "label": "Hold this step until I answer explicitly", "recommended": False},
            {"id": "abort", "label": "Cancel this step and keep the rest of the swarm working", "recommended": False},
        ]
    recommended = next((o["id"] for o in options if o.get("recommended")), options[0]["id"])
    for opt in options:
        opt["recommended"] = opt["id"] == recommended
    return {
        "kind": "decision_card",
        "scope_id": scope_id,
        "step_id": int(step_id),
        "question": question[:1200],
        "tried": str(esc.get("tried") or "")[:1200],
        "options": options,
        "recommended_default": recommended,
        "why_now": "Primary had no active turn and prior context did not settle this question.",
    }


def arbitrate_level3_question(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    step_id: int = 0,
    primary_turn: Any = None,
    primary_busy: bool = False,
    owner_session: str = "",
    timeout_s: float = _ARBITRATION_TIMEOUT_S,
) -> dict[str, Any]:
    """Answer one level-3 question headlessly, or mint a level-4 card with a recommended default."""
    if not scope_id:
        raise ValueError("scope_id is required")
    scope = _b.scope_get(conn, scope_id)
    if scope is None:
        return {"ok": False, "arbitrated": False, "error": f"scope {scope_id!r} not found"}
    if scope.get("state") in ("closed", "closing") or scope.get("closed_ts"):
        return {"ok": True, "arbitrated": False, "reason": "scope_closed"}
    candidates = open_level3_questions(conn, scope_id)
    if step_id:
        candidates = [c for c in candidates if int(c["step_id"]) == int(step_id)]
    if not candidates:
        return {"ok": True, "arbitrated": False, "reason": "no_level3_question"}
    if primary_busy:
        # A live Primary turn owns the question; a headless turn would race it.
        return {"ok": True, "arbitrated": False, "reason": "primary_turn_active", "step_id": int(candidates[0]["step_id"])}
    root = _b.scope_get(conn, str(scope.get("root_swarm_id") or scope_id)) or scope
    owner = str(owner_session or root.get("owner_session") or scope.get("owner_session") or "").strip()
    if not owner:
        return {"ok": False, "arbitrated": False, "error": "no owner session to arbitrate as the Primary"}
    cand = candidates[0]
    esc = dict(cand["escalation"])
    sid = int(cand["step_id"])
    if isinstance(esc.get("arbitration"), dict):
        return {"ok": True, "arbitrated": False, "reason": "already_arbitrated", "step_id": sid}
    if str(esc.get("asked_by") or "").strip() == owner:
        # The Primary's own self-directed question is not a coordinator ask; leave it to Primary.
        return {"ok": True, "arbitrated": False, "reason": "primary_self_question", "step_id": sid}
    packet = _b._parse_meta((cand["step"] or {}).get("work_packet_json"))
    payload = {
        "kind": "level3_arbitration",
        "scope_id": scope_id,
        "step_id": sid,
        "question": str(esc.get("question") or ""),
        "tried": str(esc.get("tried") or ""),
        "asked_by": str(esc.get("asked_by") or ""),
        "vision_anchor": _b._parse_meta(scope.get("vision_anchor_json")),
        "step_objective": str(packet.get("objective") or cand["step"].get("name") or ""),
        "read_only": True,
        "max_turns": 1,
    }
    answer = _bounded_primary_turn(primary_turn, payload, timeout_s) if callable(primary_turn) else {}
    turn_error = str(answer.get("error") or "").strip()
    if not answer.get("answer") or answer.get("confident") is False:
        context = _answer_from_prior_context(scope, esc)
        answer = context if context.get("confident") else {}
    now = _b._now()
    if answer.get("answer"):
        text = str(answer["answer"]).strip()[:4000]
        try:
            resolved = _b.escalation_resolve(conn, scope_id, sid, owner, text)
        except Exception as exc:
            return {"ok": False, "arbitrated": False, "step_id": sid, "error": str(exc)[:600]}
        esc_now = _b._parse_meta((_b.step_get(conn, scope_id, sid) or {}).get("escalation_json"))
        source = str(answer.get("source") or "host_turn")
        esc_now["arbitration"] = {
            "mode": "headless_primary",
            "source": source,
            "answer": text[:1200],
            "answered_ts": now,
            "turns": 1,
            "bounded_s": float(timeout_s or _ARBITRATION_TIMEOUT_S),
        }
        conn.execute(
            "UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(esc_now, ensure_ascii=False), scope_id, sid),
        )
        _b._publish_scope_event(
            conn, "escalation.arbitrated",
            root_swarm_id=str(scope.get("root_swarm_id") or scope_id), scope_id=scope_id,
            payload={"step_id": sid, "level": _LEVEL3, "source": source},
        )
        return {
            "ok": True,
            "arbitrated": True,
            "answered": True,
            "scope_id": scope_id,
            "step_id": sid,
            "level": _LEVEL3,
            "answer": text,
            "source": source,
            "wake_session": str(esc.get("asked_by") or cand["step"].get("child_session") or ""),
            "escalation": resolved if isinstance(resolved, dict) else {},
        }
    card = _decision_card(esc, scope_id, sid)
    try:
        opened = _b.escalation_open(
            conn, scope_id, step_id=sid, asked_by=owner,
            question=str(esc.get("question") or f"Decision needed on step #{sid}"),
            tried=str(esc.get("tried") or "")[:2000], to="human", audience="human",
        )
    except Exception as exc:
        return {"ok": False, "arbitrated": False, "step_id": sid, "error": str(exc)[:600]}
    esc_now = _b._parse_meta((_b.step_get(conn, scope_id, sid) or {}).get("escalation_json"))
    esc_now["card"] = card
    esc_now["recommended_default"] = card["recommended_default"]
    esc_now["options"] = card["options"]
    esc_now["arbitration"] = {
        "mode": "decision_card",
        "source": str(turn_error or "no_unambiguous_context")[:600],
        "minted_ts": now,
        "turns": 1 if callable(primary_turn) else 0,
        "bounded_s": float(timeout_s or _ARBITRATION_TIMEOUT_S),
    }
    conn.execute(
        "UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?",
        (json.dumps(esc_now, ensure_ascii=False), scope_id, sid),
    )
    msg_id = int((opened or {}).get("message_id") or 0)
    if msg_id:
        option_ids = ", ".join(o["id"] for o in card["options"])
        body = (
            f"Decision needed: {card['question']}\n"
            f"Reply with one option id ({option_ids}). Recommended default: {card['recommended_default']}.\n"
            f"```json\n{json.dumps(card, ensure_ascii=False)}\n```"
        )
        limit = int(getattr(_b, "MAX_BODY", 8000) or 8000)
        conn.execute("UPDATE messages SET body=? WHERE scope_id=? AND id=?", (body[:limit], scope_id, msg_id))
    _b._publish_scope_event(
        conn, "escalation.card_minted",
        root_swarm_id=str(scope.get("root_swarm_id") or scope_id), scope_id=scope_id,
        payload={"step_id": sid, "level": 4, "recommended_default": card["recommended_default"]},
    )
    return {
        "ok": True,
        "arbitrated": True,
        "answered": False,
        "escalated": True,
        "level": 4,
        "scope_id": scope_id,
        "step_id": sid,
        "card": card,
        "recommended_default": card["recommended_default"],
        "message_id": msg_id,
        "wake_session": "",
    }


def arbitrate_open_level3_questions(conn: sqlite3.Connection, scope_id: str, **kwargs: Any) -> dict[str, Any]:
    """One bounded arbitration pass over this scope's level-3 questions (at most two asks)."""
    if _b.scope_get(conn, scope_id) is None:
        return {"ok": False, "arbitrated": False, "error": f"scope {scope_id!r} not found"}
    results: list[dict[str, Any]] = []
    for cand in open_level3_questions(conn, scope_id, limit=2):
        res = arbitrate_level3_question(conn, scope_id, step_id=int(cand["step_id"]), **kwargs)
        results.append(res)
        if not res.get("arbitrated"):
            break
    answered = [r for r in results if r.get("answered")]
    return {
        "ok": True,
        "arbitrated": any(r.get("arbitrated") for r in results),
        "answered": answered[-1] if answered else {},
        "results": results,
        "scope_id": scope_id,
    }

"""Event-driven hive_wake(action=wait) and wake_member lifecycle actions."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import time
import uuid
from typing import Any

from .state import (
    _BOARD_EVENT_COND,
    _BOARD_EVENT_GEN,
    _CONSECUTIVE_WAIT_TIMEOUTS,
    _QUEUED_WAKES,
    _QUEUED_WAKE_TEXTS,
    _RUNNERS_LOCK,
    _SCOPE_DB_PATHS,
    _SCOPE_DB_PATHS_LOCK,
    _WAIT_CROSS_PROC_POLL_S,
    _WAIT_TIMEOUT_LOCK,
    _bus,
    _cancel_cooldown_timer,
    _db_write,
    _event_hub,
    _json_loads,
    _mark_step_terminal,
    _publish_lifecycle_event,
    _retire_sql,
    _root_board_head,
    _unpack_msg_ref,
    is_coordinator_role,
    mark_intentional_cancel,
    signal_board_event,
)
from .hermes_bridge import (
    _can_persistent_resume,
    _get_active_subagent_parent,
    _resolve_live_parent_agent,
    _suppress_post_tool_call_hook,
    bind_scope_owner,
)
from .work_packet import (
    _clip,
    _release_holder_claims,
    _step_fetch,
    _steps_in_scope,
)
from .cancel_steer import (
    _is_live_in_runtime,
    _schedule_retire_grace_cancel,
    cancel_active_runner,
    steer_or_wake_active_runner,
)
from .wake_steer import wake_teammate


def _resolve_target(conn: Any, scope_id: str, target: str) -> dict[str, Any]:
    """Resolve target (step_id, child_session, role_name, lane_key) in a scope."""
    ref = (target or "").strip().lstrip("@").strip()
    if not ref:
        raise ValueError("target is required")

    if ref.isdigit():
        step = _step_fetch(conn, scope_id, int(ref))
        if step:
            packet = _json_loads(step.get("work_packet_json"), {})
            return {
                "step_id": int(step["step_id"]),
                "child_session": step.get("child_session") or "",
                "subagent_id": step.get("subagent_id") or "",
                "role_name": step.get("lane_key") or step.get("name") or "",
                "handle": packet.get("_handle"),
            }

    # Try bus.resolve_member first if present
    resolver = getattr(_bus, "resolve_member", None)
    if callable(resolver):
        with contextlib.suppress(Exception):
            member = resolver(conn, scope_id, ref)
            if isinstance(member, dict):
                cs = str(member.get("child_session") or "")
                step_row = conn.execute(
                    "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? ORDER BY step_id DESC LIMIT 1",
                    (scope_id, cs),
                ).fetchone()
                packet = _json_loads(step_row["work_packet_json"], {}) if step_row else {}
                return {
                    "step_id": int(step_row["step_id"]) if step_row else 0,
                    "child_session": cs,
                    "subagent_id": str(member.get("subagent_id") or (step_row["subagent_id"] if step_row else "") or ""),
                    "role_name": str(member.get("role_name") or ""),
                    "handle": packet.get("_handle"),
                }

    rows = conn.execute("SELECT * FROM roster WHERE scope_id = ?", (scope_id,)).fetchall()
    low = ref.lower()
    for r in rows:
        rd = dict(r)
        cs = str(rd.get("child_session") or "")
        rn = str(rd.get("role_name") or "").lower()
        if cs == ref or cs.endswith(ref) or rn == low or str(rd.get("subagent_id") or "") == ref:
            step_row = conn.execute(
                "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? ORDER BY step_id DESC LIMIT 1",
                (scope_id, cs),
            ).fetchone()
            packet = _json_loads(step_row["work_packet_json"], {}) if step_row else {}
            return {
                "step_id": int(step_row["step_id"]) if step_row else 0,
                "child_session": cs,
                "subagent_id": str(rd.get("subagent_id") or (step_row["subagent_id"] if step_row else "") or ""),
                "role_name": str(rd.get("role_name") or ""),
                "handle": packet.get("_handle"),
            }

    step_row = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? AND (LOWER(lane_key) = ? OR LOWER(name) = ?) ORDER BY step_id DESC LIMIT 1",
        (scope_id, low, low),
    ).fetchone()
    if step_row:
        sd = dict(step_row)
        packet = _json_loads(sd.get("work_packet_json"), {})
        return {
            "step_id": int(sd["step_id"]),
            "child_session": str(sd.get("child_session") or ""),
            "subagent_id": str(sd.get("subagent_id") or ""),
            "role_name": str(sd.get("lane_key") or sd.get("name") or ""),
            "handle": packet.get("_handle"),
        }

    raise ValueError(f"no member or step matching {target!r} in scope {scope_id!r}")


def _scope_session_labels(conn: Any, scope_id: str, scope: dict | None = None) -> dict[str, str]:
    labels: dict[str, str] = {}
    sc = scope or _bus.scope_get(conn, scope_id) or {}
    root_id = str(sc.get("root_swarm_id") or scope_id)
    root_sc = _bus.scope_get(conn, root_id) if root_id != scope_id else sc
    root_owner = str((root_sc or sc).get("owner_session") or "")
    scope_owner = str(sc.get("owner_session") or "")
    if root_owner:
        labels[root_owner] = "primary"
    if scope_owner and scope_owner != root_owner:
        labels[scope_owner] = "coordinator"
    for r in _bus.roster_list(conn, scope_id):
        rn = str(r.get("role_name") or "").strip()
        if not rn:
            continue
        cs = str(r.get("child_session") or "")
        tip = str(r.get("tip_session_id") or "")
        if cs:
            labels[cs] = rn
        if tip:
            labels[tip] = rn
    return labels


def _resolve_wait_sender(sess: str, raw_name: str, labels: dict[str, str]) -> str:
    if sess and sess in labels:
        return labels[sess]
    rn = (raw_name or "").strip()
    if rn and (not sess or rn != sess[-8:]):
        return rn
    return sess[-8:] if sess else rn


def _wait_db_sig(db_file: str) -> tuple[int, int, int, int]:
    """Return (db_mtime_ns, db_size, wal_mtime_ns, wal_size) without opening SQLite."""
    if not db_file or db_file.startswith("file:") or ":memory:" in db_file:
        return (0, 0, 0, 0)
    try:
        st_db = os.stat(db_file)
        db_mt, db_sz = st_db.st_mtime_ns, st_db.st_size
    except OSError:
        db_mt, db_sz = 0, 0
    try:
        st_wal = os.stat(db_file + "-wal")
        wal_mt, wal_sz = st_wal.st_mtime_ns, st_wal.st_size
    except OSError:
        wal_mt, wal_sz = 0, 0
    return (db_mt, db_sz, wal_mt, wal_sz)


def _read_data_version(conn: Any) -> int:
    try:
        row = conn.execute("PRAGMA data_version").fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0
    except Exception:
        return 0


def _release_wait_snapshot(conn: Any) -> None:
    """Release any idle SQLite read snapshot before blocking on condition wait."""
    if conn is None:
        return
    rel_fn = getattr(_bus, "_release_idle_snapshot", None)
    if callable(rel_fn):
        with contextlib.suppress(Exception):
            rel_fn(conn)
        return
    with contextlib.suppress(Exception):
        if getattr(conn, "in_transaction", False):
            conn.commit()


def _read_wait_snapshot(
    conn: Any,
    scope_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], int, int]:
    """Read (scope, steps, roster, raw_head_seq, board_head_seq) in 3 compact SQLite queries."""
    scope_now: dict[str, Any] = {}
    raw_head = 0
    board_head = 0
    try:
        srow = conn.execute(
            "SELECT *, "
            "(SELECT COALESCE(MAX(id), 0) FROM messages WHERE scope_id = ?) AS _wait_head_seq, "
            "(SELECT COALESCE(MAX(COALESCE(NULLIF(board_seq, 0), id)), 0) FROM messages WHERE scope_id = ?) AS _wait_board_head "
            "FROM scopes WHERE scope_id = ?",
            (scope_id, scope_id, scope_id),
        ).fetchone()
        if srow is not None:
            scope_now = dict(srow)
            raw_head = int(scope_now.pop("_wait_head_seq", 0) or 0)
            board_head = int(scope_now.pop("_wait_board_head", raw_head) or raw_head)
    except Exception:
        scope_now = _bus.scope_get(conn, scope_id) or {}
        raw_head = _bus.head_seq(conn, scope_id) if hasattr(_bus, "head_seq") else 0
        board_head = raw_head
    steps_now = _steps_in_scope(conn, scope_id)
    roster_now = _bus.roster_list(conn, scope_id)
    return scope_now, steps_now, roster_now, raw_head, board_head


class _CondWakeProxy:
    """Sync EventHub subscriber proxy that wakes _BOARD_EVENT_COND immediately on any publish."""

    def set(self) -> None:
        signal_board_event()


def _register_event_hub_wait_proxy(root_swarm_id: str) -> str:
    hub = getattr(_event_hub, "EVENT_HUB", None)
    if hub is None:
        return ""
    lock = getattr(hub, "_lock", None)
    sync_subs = getattr(hub, "_sync_subs", None)
    if lock is None or not isinstance(sync_subs, dict):
        return ""
    sub_id = f"wait_{uuid.uuid4().hex}"
    root_filter = str(root_swarm_id or "").strip() or None
    try:
        with lock:
            sync_subs[sub_id] = (root_filter, _CondWakeProxy())
        return sub_id
    except Exception:
        return ""


def _unregister_event_hub_wait_proxy(sub_id: str) -> None:
    if not sub_id:
        return
    hub = getattr(_event_hub, "EVENT_HUB", None)
    if hub is None:
        return
    unsub = getattr(hub, "unsubscribe_sync", None)
    if callable(unsub):
        with contextlib.suppress(Exception):
            unsub(sub_id)
        return
    lock = getattr(hub, "_lock", None)
    sync_subs = getattr(hub, "_sync_subs", None)
    if lock is not None and isinstance(sync_subs, dict):
        with contextlib.suppress(Exception), lock:
            sync_subs.pop(sub_id, None)


def wake_member(
    ctx: Any,
    conn: Any,
    scope_id: str,
    target: str,
    action: str,
    message: str = "",
    *,
    timeout_s: int = 30,
    by_session: str = "",
    grant_paths: list[str] | None = None,
    revive: bool = False,
) -> dict:
    """Execute wait, wake/continue, steer, cancel, or retire without 2-step JSON copy-paste."""
    act = (action or "").strip().lower()
    if act not in ("steer", "wake", "continue", "cancel", "retire", "wait"):
        return {"ok": False, "error": "action must be one of: wait, wake, continue, steer, cancel, retire"}

    if act == "wait":
        timeout = max(1, min(int(timeout_s or 30), 60))
        ref = (target or "").strip() or "*"
        wild = ref in ("*", "all", "any")
        target_step_id = 0
        target_child = ""
        if not wild:
            try:
                t_info = _resolve_target(conn, scope_id, ref)
                target_step_id = int(t_info.get("step_id") or 0)
                target_child = str(t_info.get("child_session") or "")
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

        deadline = time.monotonic() + timeout
        # Resolve file path (empty for :memory:) with zero SQLite queries when pooled/known.
        db_file = ""
        with _SCOPE_DB_PATHS_LOCK:
            cand_db = str(_SCOPE_DB_PATHS.get(scope_id) or "").strip()
            if cand_db and ":memory:" not in cand_db and os.path.exists(cand_db):
                db_file = cand_db
        if not db_file:
            pool_fn = getattr(_bus, "_pool_map", None)
            if callable(pool_fn):
                with contextlib.suppress(Exception):
                    for k_p, c_p in (pool_fn() or {}).items():
                        if c_p is conn and k_p and ":memory:" not in str(k_p) and os.path.exists(str(k_p)):
                            db_file = str(k_p)
                            break
        if not db_file:
            try:
                db_fn = getattr(_bus, "_conn_db_path", None)
                if callable(db_fn):
                    cand_db = str(db_fn(conn) or "").strip()
                    if cand_db and ":memory:" not in cand_db and os.path.exists(cand_db):
                        db_file = cand_db
            except Exception:
                db_file = ""

        with _BOARD_EVENT_COND:
            seen_gen = _BOARD_EVENT_GEN

        scope_now, steps_now, roster_now, init_head, cur_board_head = _read_wait_snapshot(conn, scope_id)
        cur_head = init_head
        init_snap = tuple(
            (int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1))
            for s in steps_now
        )
        init_roster = tuple(
            (str(r.get("child_session") or ""), str(r.get("state") or ""), int(r.get("wake_count") or 0))
            for r in roster_now
        )
        init_roster_states = {cs: st for cs, st, _ in init_roster}
        init_target_state: tuple[str, int] | None = None
        init_target_member_state = ""
        if not wild and target_step_id:
            st0 = next((s for s in steps_now if int(s["step_id"]) == target_step_id), None)
            if st0 is not None:
                init_target_state = (str(st0.get("status") or ""), int(st0.get("attempt") or 1))
                if not target_child:
                    target_child = str(st0.get("child_session") or "")
        if not wild and target_child:
            r0 = next((r for r in roster_now if str(r.get("child_session") or "") == target_child or str(r.get("tip_session_id") or "") == target_child), None)
            if r0 is not None:
                init_target_member_state = str(r0.get("state") or "")

        last_db_sig = _wait_db_sig(db_file) if db_file else (0, 0, 0, 0)
        has_file_sig = bool(db_file) and last_db_sig != (0, 0, 0, 0)
        last_dv = 0 if has_file_sig else _read_data_version(conn)

        def _evaluate_wait_state(
            c_eval: Any,
            sc_cur: dict[str, Any],
            st_cur: list[dict[str, Any]],
            ros_cur: list[dict[str, Any]],
            head_cur: int,
        ) -> str | None:
            sc_state = str(sc_cur.get("state") or "open")
            if sc_state in ("closed", "closing") or sc_cur.get("closed_ts"):
                return "scope_closed"
            cur_ros = tuple(
                (str(r.get("child_session") or ""), str(r.get("state") or ""), int(r.get("wake_count") or 0))
                for r in ros_cur
            )
            if wild:
                non_terminal = any(
                    str(s.get("status") or "") in ("pending", "active", "waiting")
                    for s in st_cur
                )
                any_active_member = any(str(r.get("state") or "") in ("active", "spawning") for r in ros_cur)
                if (not st_cur or not non_terminal) and not any_active_member:
                    return "all_settled"
                cur_snap = tuple(
                    (int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1))
                    for s in st_cur
                )
                if cur_snap != init_snap:
                    return "step_changed"
                if head_cur > init_head:
                    return "new_messages"
                if cur_ros != init_roster:
                    entered_error = any(
                        st == "error" and init_roster_states.get(cs) != "error"
                        for cs, st, _ in cur_ros
                    )
                    return "member_error" if entered_error else "member_state_changed"
            elif target_step_id:
                st = next((s for s in st_cur if int(s["step_id"]) == target_step_id), None)
                if st is None:
                    return "step_changed"
                cur_state = (str(st.get("status") or ""), int(st.get("attempt") or 1))
                if cur_state[0] in ("done", "skipped", "failed") or (
                    init_target_state is not None and cur_state != init_target_state
                ):
                    return "step_changed"
                step_child = str(st.get("child_session") or target_child or "")
                if step_child:
                    rrow = next((r for r in ros_cur if str(r.get("child_session") or "") == step_child or str(r.get("tip_session_id") or "") == step_child), None)
                    if rrow is not None:
                        mst = str(rrow.get("state") or "")
                        if mst == "error":
                            return "member_error"
                        if mst == "retired" or (init_target_member_state and mst != init_target_member_state):
                            return "member_state_changed"
                    if head_cur > init_head:
                        rel_msg = c_eval.execute(
                            "SELECT 1 FROM messages WHERE scope_id = ? AND id > ? "
                            "AND (sender_session = ? OR to_session = ?) LIMIT 1",
                            (scope_id, init_head, step_child, step_child),
                        ).fetchone()
                        if rel_msg is not None:
                            return "new_messages"
            elif target_child:
                rrow = next((r for r in ros_cur if str(r.get("child_session") or "") == target_child or str(r.get("tip_session_id") or "") == target_child), None)
                if rrow is None:
                    return "member_state_changed"
                mst = str(rrow.get("state") or "")
                if mst != "active":
                    return "member_error" if mst == "error" else "member_state_changed"
                if head_cur > init_head:
                    rel_msg = c_eval.execute(
                        "SELECT 1 FROM messages WHERE scope_id = ? AND id > ? "
                        "AND (sender_session = ? OR to_session = ?) LIMIT 1",
                        (scope_id, init_head, target_child, target_child),
                    ).fetchone()
                    if rel_msg is not None:
                        return "new_messages"
            return None

        root_for_hub = str(scope_now.get("root_swarm_id") or scope_id)
        hub_sub_id = _register_event_hub_wait_proxy(root_for_hub)
        timed_out = False
        change_reason = "timeout"
        try:
            reason0 = _evaluate_wait_state(conn, scope_now, steps_now, roster_now, cur_head)
            if reason0 is not None:
                change_reason = reason0
            else:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        change_reason = "timeout"
                        break
                    _release_wait_snapshot(conn)
                    with _BOARD_EVENT_COND:
                        if _BOARD_EVENT_GEN == seen_gen:
                            _BOARD_EVENT_COND.wait(timeout=min(_WAIT_CROSS_PROC_POLL_S, remaining))
                        woke_by_signal = _BOARD_EVENT_GEN != seen_gen
                        seen_gen = _BOARD_EVENT_GEN

                    if not woke_by_signal:
                        if has_file_sig:
                            cur_sig = _wait_db_sig(db_file)
                            if cur_sig == last_db_sig:
                                if time.monotonic() >= deadline:
                                    timed_out = True
                                    change_reason = "timeout"
                                    break
                                continue
                            last_db_sig = cur_sig
                        else:
                            cur_dv = _read_data_version(conn)
                            if cur_dv == last_dv:
                                if time.monotonic() >= deadline:
                                    timed_out = True
                                    change_reason = "timeout"
                                    break
                                continue
                            last_dv = cur_dv

                    scope_now, steps_now, roster_now, cur_head, cur_board_head = _read_wait_snapshot(conn, scope_id)
                    if has_file_sig:
                        last_db_sig = _wait_db_sig(db_file)
                    else:
                        last_dv = _read_data_version(conn)
                    reason_now = _evaluate_wait_state(conn, scope_now, steps_now, roster_now, cur_head)
                    if reason_now is not None:
                        change_reason = reason_now
                        break
        finally:
            _unregister_event_hub_wait_proxy(hub_sub_id)

        raw_final_head = cur_head
        if cur_head > init_head:
            final_board_head = _root_board_head(
                conn, str(scope_now.get("root_swarm_id") or scope_id), scope_id, raw_final_head
            )
            labels = _scope_session_labels(conn, scope_id, scope_now)
            try:
                msg_rows = conn.execute(
                    "SELECT id, COALESCE(NULLIF(board_seq, 0), id) AS bseq, "
                    "sender_session, sender_name, to_session, kind, body FROM messages "
                    "WHERE scope_id = ? AND id > ? ORDER BY id ASC LIMIT 8",
                    (scope_id, init_head),
                ).fetchall()
            except Exception:
                msg_rows = conn.execute(
                    "SELECT id, id AS bseq, sender_session, sender_name, to_session, kind, body FROM messages "
                    "WHERE scope_id = ? AND id > ? ORDER BY id ASC LIMIT 8",
                    (scope_id, init_head),
                ).fetchall()
            new_messages = [
                {
                    "id": int(mr["bseq"]),
                    "db_id": int(mr["id"]),
                    "board_seq": int(mr["bseq"]),
                    "from": _resolve_wait_sender(str(mr["sender_session"] or ""), str(mr["sender_name"] or ""), labels),
                    **({"to": _resolve_wait_sender(str(mr["to_session"] or ""), "", labels)} if mr["to_session"] else {}),
                    "kind": str(mr["kind"] or "info"),
                    "preview": _clip(str(mr["body"] or ""), 160),
                }
                for mr in msg_rows
            ]
        else:
            final_board_head = int(cur_board_head or raw_final_head or 0)
            new_messages = []
        members = [
            {
                "name": str(r.get("role_name") or ""),
                "role_profile": str(r.get("role_profile") or ""),
                "state": str(r.get("state") or ""),
                "wake_count": int(r.get("wake_count") or 0),
            }
            for r in roster_now[:25]
        ]
        wait_key = (scope_id, ref)
        with _WAIT_TIMEOUT_LOCK:
            if timed_out:
                consec_timeouts = _CONSECUTIVE_WAIT_TIMEOUTS.get(wait_key, 0) + 1
                _CONSECUTIVE_WAIT_TIMEOUTS[wait_key] = consec_timeouts
            else:
                _CONSECUTIVE_WAIT_TIMEOUTS.pop(wait_key, None)
                consec_timeouts = 0
        out: dict[str, Any] = {
            "ok": True,
            "action": "wait",
            "scope_id": scope_id,
            "target": ref,
            "timed_out": timed_out,
            "change_reason": change_reason,
            "head_seq": int(final_board_head),
            "raw_head_seq": int(raw_final_head),
            "scope_state": str(scope_now.get("state") or "open"),
            "members": members,
            "new_messages": new_messages,
            "steps": [
                {
                    "step_id": int(s["step_id"]),
                    "name": s.get("name") or "",
                    "role_profile": s.get("role_profile") or "",
                    "status": s.get("status") or "",
                    "attempt": int(s.get("attempt") or 1),
                }
                for s in steps_now[:25]
            ],
        }
        if timed_out and consec_timeouts >= 1:
            out["consecutive_timeouts"] = consec_timeouts
            out["hint"] = (
                "End your turn cleanly to wait for teammates; you will automatically wake when updates arrive."
            )
        return out

    try:
        info = _resolve_target(conn, scope_id, target)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    child_session = info["child_session"]
    subagent_id = info["subagent_id"]
    handle = info["handle"]
    lifecycle = getattr(ctx, "subagent_lifecycle", None) if ctx is not None else None
    scope_row = _bus.scope_get(conn, scope_id) or {}
    root_swarm_id = str(scope_row.get("root_swarm_id") or scope_id)

    def _run_bound(fn: Any) -> Any:
        cur_parent = _get_active_subagent_parent() if callable(_get_active_subagent_parent) else None
        cur_depth = int(getattr(cur_parent, "_delegate_depth", 0) or 0) if cur_parent is not None else 0
        if cur_parent is None or cur_depth > 0:
            with bind_scope_owner(root_swarm_id):
                return fn()
        return fn()

    actor_sid = str(by_session or scope_row.get("owner_session") or "coordinator")
    actor_row = _bus.member_row(conn, scope_id, actor_sid) if actor_sid else None
    actor_name = str(
        (actor_row or {}).get("role_name")
        or ("primary" if actor_sid == scope_row.get("owner_session") and not scope_row.get("parent_scope_id") else "coordinator")
    )

    clean_grant_paths = [str(p).strip() for p in (grant_paths or []) if str(p).strip()]
    if clean_grant_paths and act != "steer":
        return {"ok": False, "error": "grant_paths is only allowed with action='steer'"}
    if act == "steer":
        if not (message or "").strip():
            return {"ok": False, "error": "message is required for action='steer'"}
        if not child_session and not subagent_id:
            return {"ok": False, "error": f"target {target!r} has no active session or subagent_id to steer"}
        granted_paths: list[str] = []
        if clean_grant_paths:
            caller_raw = str(by_session or "").strip()
            if not caller_raw:
                return {"ok": False, "error": "authenticated by_session is required when passing grant_paths"}
            caller_row = _bus.member_row(conn, scope_id, caller_raw)
            caller_role = str((caller_row or {}).get("role_profile") or "").strip().lower()
            root_scope_row = _bus.scope_get(conn, root_swarm_id) if root_swarm_id != scope_id else scope_row
            is_authority_actor = bool(
                caller_raw in {
                    str(scope_row.get("owner_session") or ""),
                    str((root_scope_row or {}).get("owner_session") or ""),
                }
                or is_coordinator_role(caller_role)
            )
            if not is_authority_actor:
                return {"ok": False, "error": "only scope owner or coordinator may pass grant_paths"}
            if not child_session:
                return {"ok": False, "error": f"target {target!r} has no child_session to grant paths"}
            grant_fn = getattr(_bus, "grant_member_paths", None)
            if callable(grant_fn):
                gres = grant_fn(conn, scope_id, child_session, clean_grant_paths)
                if isinstance(gres, dict) and gres.get("ok") is False:
                    return {**gres, "ok": False}
                granted_paths = list(gres.get("allowed_paths") or clean_grant_paths) if isinstance(gres, dict) else list(clean_grant_paths)
            else:
                mrow = _bus.member_row(conn, scope_id, child_session) or {}
                prev_p = _json_loads(mrow.get("allowed_paths_json"), [])
                merged_p = list(dict.fromkeys([*(str(x) for x in prev_p if x), *clean_grant_paths]))
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE roster SET allowed_paths_json = ? WHERE scope_id = ? AND child_session = ?",
                        (json.dumps(merged_p), scope_id, child_session),
                    ),
                )
                granted_paths = merged_p
        steer_text = message.strip()
        if granted_paths and clean_grant_paths:
            steer_text = f"{steer_text}\n[GRANTED writable paths: {', '.join(clean_grant_paths)}]"
        if child_session and hasattr(_bus, "escalation_resolve_for_session"):
            with contextlib.suppress(Exception):
                _bus.escalation_resolve_for_session(conn, scope_id, child_session, actor_sid)
        msg_id = 0
        if child_session:
            msg_res = _bus.post_msg(
                conn,
                scope_id,
                sender_session=actor_sid,
                sender_name=actor_name,
                kind="steer",
                body=steer_text,
                to_session=child_session,
            )
            msg_id, _ = _unpack_msg_ref(msg_res)
        steered = False
        method = "bus_steer"
        if child_session:
            steered = steer_or_wake_active_runner(
                scope_id, child_session, steer_text, ticket=msg_id, subagent_id=subagent_id
            )
            if steered:
                method = "child.steer"
        if not steered and lifecycle is not None and handle:
            with contextlib.suppress(Exception):
                steered = bool(_run_bound(lambda: lifecycle.steer(handle, steer_text)))
                if steered:
                    method = "subagent_lifecycle.steer"
        if not steered and ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
            with contextlib.suppress(Exception):
                _run_bound(
                    lambda: ctx.dispatch_tool(
                        "delegate_task",
                        {"action": "steer", "subagent_id": subagent_id, "message": steer_text},
                    )
                )
                steered = True
                method = "delegate_task.steer"
        # If parked/waiting and not actively running, wake via PersistentRunner when live parent exists
        if not steered and child_session:
            m_row = _bus.member_row(conn, scope_id, child_session)
            if m_row and str(m_row.get("state") or "") in ("waiting", "standby", "idle", "sleeping", "dormant", "error"):
                p_ag = _resolve_live_parent_agent(ctx, root_swarm_id)
                if _can_persistent_resume(p_ag, m_row, allow_stand_in=True):
                    wres = wake_teammate(
                        root_swarm_id,
                        scope_id,
                        child_session,
                        steer_text,
                        ctx=ctx,
                        conn=conn,
                        by_session=actor_sid,
                        reason="steer_wake",
                        ticket=msg_id,
                        bypass_breaker=True,
                    )
                    steered = bool(wres.get("woke"))
                    method = wres.get("mode") or "wake_teammate"
        signal_board_event()
        out = {
            "ok": True,
            "action": "steer",
            "scope_id": scope_id,
            "target": info["role_name"] or child_session or target,
            "delivered": steered,
            "method": method,
            "message_id": msg_id,
        }
        if granted_paths:
            out["granted_paths"] = granted_paths
        return out

    if act in ("wake", "continue"):
        m_row = _bus.member_row(conn, scope_id, child_session) if child_session else None
        if m_row is not None and str(m_row.get("state") or "").strip().lower() == "retired" and not revive:
            t_lbl = str(m_row.get("role_name") or info.get("role_name") or target or child_session)
            return {
                "ok": False,
                "action": act,
                "scope_id": scope_id,
                "target": t_lbl,
                "retired": True,
                "error_code": "member_retired",
                "error": (
                    f"Teammate '@{t_lbl}' is retired and cannot be woken via {act}. "
                    "Use hive_spawn(name=..., role=..., brief=...) to revive or spawn a replacement."
                ),
            }
        if child_session and hasattr(_bus, "escalation_resolve_for_session"):
            with contextlib.suppress(Exception):
                _bus.escalation_resolve_for_session(conn, scope_id, child_session, actor_sid)
        p_ag = _resolve_live_parent_agent(ctx, root_swarm_id)
        if m_row is not None and (_can_persistent_resume(p_ag, m_row, allow_stand_in=True) or not (ctx is not None and hasattr(ctx, "dispatch_tool"))):
            if revive and str(m_row.get("state") or "").strip().lower() == "retired":
                revive_fn = getattr(_bus, "roster_revive", None)
                if callable(revive_fn):
                    revive_fn(conn, scope_id, child_session)
                else:
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET state = 'waiting', stopped_ts = NULL, last_seen_ts = ? "
                            "WHERE scope_id = ? AND child_session = ? AND state = 'retired'",
                            (time.time(), scope_id, child_session),
                        ),
                    )
            wres = wake_teammate(
                root_swarm_id,
                scope_id,
                child_session,
                message or "Continue your work.",
                ctx=ctx,
                conn=conn,
                by_session=actor_sid,
                reason=act,
                step_id=int(info.get("step_id") or 0),
                bypass_breaker=True,
            )
            wres["action"] = act
            return wres
        if not subagent_id:
            return {"ok": False, "error": f"target {target!r} has no recorded subagent_id to {act}"}
        if ctx is not None and hasattr(ctx, "dispatch_tool"):
            def _do_continue() -> Any:
                with _suppress_post_tool_call_hook(False):
                    return ctx.dispatch_tool(
                        "delegate_task",
                        {"action": "continue", "subagent_id": subagent_id, "message": message or "Continue your step."},
                    )

            try:
                raw = _run_bound(_do_continue)
            except Exception as exc:
                return {
                    "ok": False,
                    "action": act,
                    "scope_id": scope_id,
                    "subagent_id": subagent_id,
                    "error": f"delegate_task continue failed: {exc}",
                }

            parsed = _json_loads(raw, {})
            if isinstance(parsed, dict) and (parsed.get("ok") is False or parsed.get("error")):
                return {
                    "ok": False,
                    "action": act,
                    "scope_id": scope_id,
                    "subagent_id": subagent_id,
                    "error": str(parsed.get("error") or "delegate_task continue failed"),
                    "result": parsed,
                }
            if child_session:
                if revive:
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET state = 'active', stopped_ts = NULL, last_seen_ts = ? "
                            "WHERE scope_id = ? AND child_session = ?",
                            (time.time(), scope_id, child_session),
                        ),
                    )
                else:
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET state = 'active', last_seen_ts = ? "
                            "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                            (time.time(), scope_id, child_session),
                        ),
                    )
            signal_board_event()
            return {
                "ok": True,
                "action": act,
                "scope_id": scope_id,
                "subagent_id": subagent_id,
                "woke": True,
                "result": parsed or raw,
            }
        return {"ok": False, "error": f"ctx.dispatch_tool unavailable for {act}"}

    member_for_cancel = _bus.roster_find_by_session(conn, scope_id, child_session) if child_session else None
    canon_child = str((member_for_cancel or {}).get("child_session") or child_session or "")
    tip_sid = str((member_for_cancel or {}).get("tip_session_id") or "")

    if act == "cancel":
        if canon_child or tip_sid:
            mark_intentional_cancel(scope_id, canon_child, "cancel", tip_session_id=tip_sid)
        cancelled = False
        method = "none"
        if canon_child and cancel_active_runner(scope_id, canon_child, reason=message or "cancelled"):
            cancelled = True
            method = "persistent_runner.cancel"
        if not cancelled and lifecycle is not None and handle:
            with contextlib.suppress(Exception):
                res = _run_bound(lambda: lifecycle.cancel(handle, reason=message or "cancelled by scope lead"))
                cancelled = bool(getattr(res, "accepted", False))
                method = "subagent_lifecycle.cancel"
        if not cancelled and ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
            with contextlib.suppress(Exception):
                _run_bound(lambda: ctx.dispatch_tool("delegate_task", {"action": "stop", "subagent_id": subagent_id}))
                cancelled = True
                method = "delegate_task.stop"
        if canon_child:
            _cancel_cooldown_timer(scope_id, canon_child)
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET state = 'waiting', pending_wake = 0, stopped_ts = ? "
                    "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                    (time.time(), scope_id, canon_child),
                ),
            )
            _release_holder_claims(conn, scope_id, canon_child)
        target_step_id = int(info.get("step_id") or 0)
        if target_step_id:
            st_row = _step_fetch(conn, scope_id, target_step_id)
            if st_row and str(st_row.get("status") or "") in ("pending", "active", "waiting", "failed", "blocked"):
                _mark_step_terminal(conn, scope_id, target_step_id, "skipped")
                _release_holder_claims(conn, scope_id, f"step:{target_step_id}")
                if not cancelled:
                    cancelled = True
                    method = "step_skipped"
        clean_lbl = (target or "").lstrip("@").strip()
        if clean_lbl:
            stale_lane_rows = conn.execute(
                "SELECT step_id FROM steps WHERE scope_id = ? AND (LOWER(lane_key) = LOWER(?) OR LOWER(name) = LOWER(?)) "
                "AND status IN ('pending', 'active', 'waiting', 'failed', 'blocked')",
                (scope_id, clean_lbl, clean_lbl),
            ).fetchall()
            for slr in stale_lane_rows:
                sl_id = int(slr["step_id"])
                _mark_step_terminal(conn, scope_id, sl_id, "skipped")
                _release_holder_claims(conn, scope_id, f"step:{sl_id}")
                cancelled = True
                if method == "none":
                    method = "step_skipped"
        signal_board_event()
        return {
            "ok": True,
            "action": "cancel",
            "scope_id": scope_id,
            "subagent_id": subagent_id or None,
            "cancelled": cancelled,
            "method": method,
        }

    # retire (cooperative drain when post-submit closing turn is still finishing)
    post_submit_draining = False
    if canon_child:
        child_steps = conn.execute(
            "SELECT step_id, status FROM steps WHERE scope_id = ? AND child_session = ?",
            (scope_id, canon_child),
        ).fetchall()
        has_active_step = any(str(r["status"] or "").lower() in ("active", "pending") for r in child_steps)
        has_finished_step = any(str(r["status"] or "").lower() in ("done", "waiting") for r in child_steps)
        is_live_rt, _ = _is_live_in_runtime(scope_id, canon_child, subagent_id)
        post_submit_draining = bool(is_live_rt and has_finished_step and not has_active_step)

    if canon_child or tip_sid:
        mark_intentional_cancel(scope_id, canon_child, "retire", tip_session_id=tip_sid)
    if canon_child:
        _cancel_cooldown_timer(scope_id, canon_child)
        if post_submit_draining:
            with _RUNNERS_LOCK:
                _QUEUED_WAKES.pop((scope_id, canon_child), None)
                _QUEUED_WAKE_TEXTS.pop((scope_id, canon_child), None)
            _schedule_retire_grace_cancel(scope_id, canon_child, reason=message or "retired", delay_s=3.0)
        else:
            cancel_active_runner(scope_id, canon_child, reason=message or "retired")
    if not post_submit_draining:
        if lifecycle is not None and handle:
            with contextlib.suppress(Exception):
                _run_bound(lambda: lifecycle.cancel(handle, reason=message or "retired"))
        elif ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
            with contextlib.suppress(Exception):
                _run_bound(lambda: ctx.dispatch_tool("delegate_task", {"action": "stop", "subagent_id": subagent_id}))

    if canon_child:
        _release_holder_claims(conn, scope_id, canon_child)
        open_bound = conn.execute(
            "SELECT step_id FROM steps WHERE scope_id = ? AND child_session = ? AND status IN ('pending', 'active', 'waiting', 'failed', 'blocked')",
            (scope_id, canon_child),
        ).fetchall()
        for obr in open_bound:
            _mark_step_terminal(conn, scope_id, int(obr["step_id"]), "skipped")
            _release_holder_claims(conn, scope_id, f"step:{int(obr['step_id'])}")

    retire_fn = getattr(_bus, "roster_retire", None)
    if callable(retire_fn) and canon_child:
        try:
            sig = inspect.signature(retire_fn)
            kw: dict[str, Any] = {}
            if "fail_waiting" in sig.parameters:
                kw["fail_waiting"] = False
            if "reason" in sig.parameters:
                kw["reason"] = message or "retired"
            elif "summary" in sig.parameters:
                kw["summary"] = message or "retired"
            retire_fn(conn, scope_id, canon_child, **kw)
        except Exception:
            _retire_sql(conn, scope_id, canon_child)
    elif canon_child:
        _retire_sql(conn, scope_id, canon_child)
    if canon_child or subagent_id:
        _publish_lifecycle_event(
            "lifecycle.retire",
            root_swarm_id,
            scope_id,
            canon_child or subagent_id,
            {"role_name": info["role_name"] or target, "reason": message or "retired"},
        )
    signal_board_event()

    return {
        "ok": True,
        "action": "retire",
        "scope_id": scope_id,
        "target": info["role_name"] or child_session or target,
        "retired": True,
    }

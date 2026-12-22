"""Teammate wake dispatch, coalescing, pending-wake replay & owner notifications."""

from __future__ import annotations

import contextlib
import importlib
import sys
import threading
import time
from typing import Any

from .state import (
    COORD_WAKE_COALESCE_WINDOW_S,
    EXIT_RACE_RETRY_DELAY_S,
    MIN_WAKE_COOLDOWN_S,
    WAKE_COALESCE_WINDOW_S,
    _COOLDOWN_LOCK,
    _COOLDOWN_TIMERS,
    _COORD_WAKE_LOCK,
    _GENERIC_RESUME_TEXTS,
    _OWNER_NOTICE_LOCK,
    _QUEUED_WAKES,
    _QUEUED_WAKE_TEXTS,
    _RECENT_COORD_WAKES,
    _RECENT_OWNER_NOTICES,
    _RECENT_WAKE_DISPATCH,
    _REDELIVERY_TIMERS,
    _RUNNERS_LOCK,
    _SHUTTING_DOWN,
    _STEER_REDELIVERY_CTX,
    _board_seq_for,
    _bus,
    _cancel_cooldown_timer,
    _connect_for_scope,
    _db_for_scope_or_conn,
    _db_write,
    _event_owner_for_scope,
    _json_loads,
    _publish_lifecycle_event,
    get_role_profile,
    is_coordinator_role,
    logger,
    resolve_effective_write_policy,
    signal_board_event,
)
from .runtime_kv import (
    _clear_pending_wake_payload,
    _kv_get,
    _persist_pending_wake_payload,
    hydrate_aimd_state,
)
from . import proc_tree as _proc_tree


def _sync_wait_active(scope_id: str = "") -> bool:
    """True when a synchronous wait=True baton is blocked on *scope_id* (fail-safe)."""
    try:
        from . import sync_baton as _sb  # type: ignore[attr-defined]
    except Exception:
        try:
            from _runner import sync_baton as _sb  # type: ignore[no-redef]
        except Exception:
            return False
    fn = getattr(_sb, "sync_wait_active", None)
    if callable(fn):
        try:
            return bool(fn(str(scope_id or "")))
        except Exception as exc:
            logger.warning("sync_wait_active check failed for scope=%s: %s", scope_id, exc)
    return False


def _notify_sync_wait(scope_id: str = "", *, reason: str = "") -> None:
    """Wake any synchronous wait=True launch waiter blocked on *scope_id* (fail-safe)."""
    try:
        from . import sync_baton as _sb  # type: ignore[attr-defined]
    except Exception:
        try:
            from _runner import sync_baton as _sb  # type: ignore[no-redef]
        except Exception:
            return
    fn = getattr(_sb, "notify_scope_state_changed", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            fn(str(scope_id or ""), reason=str(reason or ""))


def _is_scope_user_stopped_ram(scope_id: str) -> bool:
    """Query the in-RAM user-STOP fence in ``_hooks.lifecycle`` (fail-safe)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return False
    mod = None
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._hooks.lifecycle"] if root else []) + ["_hooks.lifecycle"]:
        mod = sys.modules.get(dotted)
        if mod is not None:
            break
    if mod is None:
        for name, loaded in list(sys.modules.items()):
            if name.endswith("._hooks.lifecycle") and loaded is not None:
                mod = loaded
                break
    if mod is None:
        for dotted in ([f"{root}._hooks.lifecycle"] if root else []) + ["_hooks.lifecycle"]:
            try:
                mod = importlib.import_module(dotted)
                break
            except Exception:
                mod = None
    fn = getattr(mod, "is_scope_user_stopped", None) if mod is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return bool(fn(sid))
    return False


def _is_scope_stopped_by_user(
    scope_id: str,
    scope: Any = None,
    root_scope: Any = None,
    *,
    conn: Any = None,
) -> bool:
    """True when *scope_id* (or its root) is stopped by user STOP or suspended."""
    sid = str(scope_id or "").strip()
    root_id = str((scope or {}).get("root_swarm_id") or (root_scope or {}).get("scope_id") or "").strip()
    if (sid and _is_scope_user_stopped_ram(sid)) or (root_id and root_id != sid and _is_scope_user_stopped_ram(root_id)):
        return True
    rows: list[Any] = [scope, root_scope]
    if conn is not None and sid:
        with contextlib.suppress(Exception):
            fresh = _bus.scope_get(conn, sid)
            if isinstance(fresh, dict):
                rows.append(fresh)
    user_paused_fn = getattr(_bus, "is_user_owned_pause", None)
    for sc in rows:
        if not isinstance(sc, dict):
            continue
        # GBA-02: delegate user-pause semantics to canonical _bus.is_user_owned_pause when present
        # so system/transient pauses never silently mute wakes forever.
        if callable(user_paused_fn):
            try:
                if bool(user_paused_fn(sc)):
                    return True
            except Exception:
                pass
            continue
        if str(sc.get("state") or "").strip().lower() == "suspended":
            lp_st = _json_loads(sc.get("loop_spec_json"), {})
            if isinstance(lp_st, dict) and str(lp_st.get("suspended_by") or "").strip().lower() in ("system", "watchdog", "provider", "budget"):
                continue
            return True
        lp = _json_loads(sc.get("loop_spec_json"), {})
        if isinstance(lp, dict):
            if lp.get("user_stopped"):
                return True
            if lp.get("suspended") and str(lp.get("suspended_by") or "").strip().lower() not in ("system", "watchdog", "provider", "budget"):
                return True
    return False


def _bind_wake_brain_env(
    c: Any,
    scope_id: str,
    canon_sid: str,
    member: dict[str, Any] | None,
    step_id: int = 0,
    ctx: Any = None,
) -> dict[str, str]:
    """Wave 28.4: re-bind a woken Worker/Judge session's ``SWARM_LEASE_DIR`` (Helpers get none)."""
    env: dict[str, str] = {}
    try:
        from . import spawn as _spawn_mod

        prep = getattr(_spawn_mod, "_brain_prepare_launch", None)
        if not callable(prep):
            return env
        step_row: dict[str, Any] | None = None
        if step_id:
            with contextlib.suppress(Exception):
                step_row = _step_fetch(c, scope_id, int(step_id))
        if not step_row:
            with contextlib.suppress(Exception):
                r = c.execute(
                    "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? "
                    "ORDER BY (status = 'active') DESC, step_id DESC LIMIT 1",
                    (scope_id, canon_sid),
                ).fetchone()
                if r is not None:
                    step_row = dict(r)
        if not step_row:
            return env
        pkt = _json_loads(step_row.get("work_packet_json"), {})
        if not isinstance(pkt, dict):
            pkt = {}
        role = str((member or {}).get("role_profile") or step_row.get("role_profile") or "coder")
        profile = get_role_profile(role)
        scope = _bus.scope_get(c, scope_id) or {}
        scope_loop = _json_loads(scope.get("loop_spec_json"), {}) if isinstance(scope, dict) else {}
        if not isinstance(scope_loop, dict):
            scope_loop = {}
        project_root = str(
            scope_loop.get("project_root")
            or scope_loop.get("cwd")
            or pkt.get("project_root")
            or pkt.get("cwd")
            or (member or {}).get("worktree_path")
            or ""
        ).strip()
        lane_key = str((member or {}).get("role_name") or step_row.get("lane_key") or step_row.get("name") or "")
        info = prep(
            c,
            scope,
            scope_id,
            step_row,
            profile,
            lane_key=lane_key,
            workstream=str(pkt.get("workstream") or ""),
            project_root=project_root,
            attempt=max(1, int(step_row.get("attempt") or 1)),
            allowed_paths=list(pkt.get("allowed_paths") or []),
            packet=pkt,
            fold_previous=False,
        )
        if isinstance(info, dict) and isinstance(info.get("env"), dict):
            env = {str(k): str(v) for k, v in info["env"].items() if str(v or "").strip()}
            if env:
                _proc_tree.register_lane_env(scope_id, canon_sid, env=dict(env))
    except Exception as exc:
        logger.debug("wake brain lease env skipped (%s / %s): %s", scope_id, canon_sid, exc)
    return env
from .hermes_bridge import _can_persistent_resume, _resolve_live_parent_agent, _suppress_post_tool_call_hook
from .work_packet import (
    _clip,
    _prebind_member_claims,
    _step_fetch,
    compile_work_packet,
)
from .cancel_steer import _is_live_in_runtime, _is_runner_exiting, steer_or_wake_active_runner
from .child_turn import _record_and_check_breaker, _submit_persistent_child_turn


# ── Wave 28.19: prefer warm teammates before the provider prefix-cache TTL ────
#: Provider prompt/prefix cache TTL (seconds). A member seen inside this window is "warm":
#: waking it reuses the shared Radix prefix KV-cache instead of paying cold prefill.
RADIX_WARM_CACHE_TTL_S = 300.0


def _member_activity_ts(member: Any) -> float:
    """Latest observable activity timestamp for a roster member (0.0 when unknown)."""
    if not isinstance(member, dict):
        return 0.0
    best = 0.0
    # ``started_ts`` is creation time, not activity: a dormant member created long ago must go
    # cold once its last-seen / turn-end / stop stamps age past the cache TTL.
    for key in ("last_turn_end_ts", "last_seen_ts", "stopped_ts"):
        with contextlib.suppress(Exception):
            val = float(member.get(key) or 0.0)
            if val > best:
                best = val
    return best


def is_warm_within_cache_ttl(
    member: Any, *, now: float | None = None, ttl_s: float | None = None
) -> bool:
    """True when *member* was active within the provider prefix-cache TTL."""
    ts = _member_activity_ts(member)
    if ts <= 0.0:
        return False
    ttl = float(RADIX_WARM_CACHE_TTL_S if ttl_s is None else ttl_s)
    now_ts = float(time.time() if now is None else now)
    age = now_ts - ts
    return -5.0 <= age <= max(0.0, ttl)


def warm_wake_candidates(
    conn: Any,
    scope_id: str,
    *,
    required_role: str = "",
    required_paths: list[str] | None = None,
    now: float | None = None,
    ttl_s: float | None = None,
    include_retired: bool = False,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Rank warm, non-retired teammates of a scope (recency + role/path affinity)."""
    out: list[dict[str, Any]] = []
    if conn is None or not str(scope_id or "").strip():
        return out
    try:
        members = list(_bus.roster_list(conn, str(scope_id)) or [])
    except Exception:
        return out
    want_role = str(required_role or "").strip().lower().lstrip("@")
    want_paths = [str(p or "").strip().replace("\\", "/").lower() for p in (required_paths or []) if str(p or "").strip()]
    now_ts = float(time.time() if now is None else now)
    for m in members:
        if not isinstance(m, dict):
            continue
        state = str(m.get("state") or "").strip().lower()
        if state == "retired" and not include_retired:
            continue
        cs = str(m.get("child_session") or "").strip()
        if not cs or cs.startswith("spawning:"):
            continue
        if not is_warm_within_cache_ttl(m, now=now_ts, ttl_s=ttl_s):
            continue
        role_name = str(m.get("role_name") or "").strip()
        role_profile = str(m.get("role_profile") or "").strip()
        score = 0.0
        if want_role and want_role in {role_name.lower(), role_profile.lower()}:
            score += 40.0
        try:
            owned = [str(p or "").strip().replace("\\", "/").lower() for p in _json_loads(m.get("allowed_paths_json"), []) or []]
        except Exception:
            owned = []
        overlap = 0
        for wp in want_paths:
            if any(wp == op or wp.startswith(op.rstrip("/") + "/") or op.startswith(wp.rstrip("/") + "/") for op in owned if op):
                overlap += 1
        score += overlap * 20.0
        if state in ("waiting", "idle", "sleeping", "dormant"):
            score += 15.0
        age = max(0.0, now_ts - _member_activity_ts(m))
        # More recent activity wins ties (and keeps the warm prefix fresh).
        score += max(0.0, 10.0 - (age / max(1.0, float(ttl_s or RADIX_WARM_CACHE_TTL_S)) * 10.0))
        out.append(
            {
                "child_session": cs,
                "tip_session_id": str(m.get("tip_session_id") or ""),
                "subagent_id": str(m.get("subagent_id") or ""),
                "role_name": role_name,
                "role_profile": role_profile,
                "state": state,
                "warm": True,
                "age_s": round(age, 1),
                "score": round(score, 1),
                "path_overlap": overlap,
            }
        )
    out.sort(key=lambda x: (x["score"], -float(x["age_s"])), reverse=True)
    # Attach the full member row for callers that wake immediately.
    by_cs = {
        str(m.get("child_session") or ""): m
        for m in members
        if isinstance(m, dict)
    }
    for item in out:
        item["member"] = by_cs.get(item["child_session"]) or {}
    return out[: max(1, int(limit or 8))]


def pick_warm_wake_target(
    conn: Any,
    scope_id: str,
    *,
    target: str = "",
    required_role: str = "",
    required_paths: list[str] | None = None,
    now: float | None = None,
    ttl_s: float | None = None,
    include_retired: bool = False,
) -> dict[str, Any] | None:
    """Choose a warm teammate (within cache TTL) before any cold wake/respawn.

    Matches an explicit session id/handle or a ``@role`` / role-name reference; returns ``None``
    when no warm match exists (caller then falls back to its normal cold path).
    """
    ref = str(target or "").strip().lower().lstrip("@")
    role = str(required_role or "").strip()
    cands = warm_wake_candidates(
        conn,
        scope_id,
        required_role=role,
        required_paths=required_paths,
        now=now,
        ttl_s=ttl_s,
        include_retired=include_retired,
        limit=24,
    )
    if not cands:
        return None
    if ref:
        for c in cands:
            ids = {
                str(c.get("child_session") or "").lower(),
                str(c.get("tip_session_id") or "").lower(),
                str(c.get("subagent_id") or "").lower(),
            }
            if ref in ids:
                return c
        for c in cands:
            names = {
                str(c.get("role_name") or "").lower().lstrip("@"),
                str(c.get("role_profile") or "").lower().lstrip("@"),
            }
            if ref in names:
                return c
        return None
    return cands[0]


# Aliases used by callers/tests that ask to prefer a warm teammate.
prefer_warm_teammate = pick_warm_wake_target
resolve_warm_teammate = pick_warm_wake_target


def _norm_wake_dedup(text: str) -> str:
    return " ".join(str(text or "").split()).strip().lower()


def _record_recent_wake(
    scope_id: str,
    child_session: str,
    *,
    ticket: int = 0,
    wakeup_text: str = "",
    reason: str = "",
) -> None:
    key = (str(scope_id), str(child_session))
    now = time.monotonic()
    with _RUNNERS_LOCK:
        if len(_RECENT_WAKE_DISPATCH) > 512:
            cutoff = now - max(WAKE_COALESCE_WINDOW_S * 4.0, 30.0)
            for k in [kk for kk, rec in _RECENT_WAKE_DISPATCH.items() if float(rec.get("ts") or 0.0) < cutoff]:
                _RECENT_WAKE_DISPATCH.pop(k, None)
        _RECENT_WAKE_DISPATCH[key] = {
            "ts": now,
            "ticket": int(ticket or 0),
            "norm": _norm_wake_dedup(wakeup_text),
            "reason": str(reason or "").strip().lower(),
        }


def _should_coalesce_recent_wake(
    conn: Any,
    scope_id: str,
    child_session: str,
    *,
    ticket: int = 0,
    wakeup_text: str = "",
    reason: str = "",
    state: str = "",
    is_live: bool = False,
) -> bool:
    key = (str(scope_id), str(child_session))
    now = time.monotonic()
    with _RUNNERS_LOCK:
        prev = _RECENT_WAKE_DISPATCH.get(key)
        is_queued = key in _QUEUED_WAKES
    if not prev or (now - float(prev.get("ts") or 0.0)) >= WAKE_COALESCE_WINDOW_S:
        return False
    tkt = int(ticket or 0)
    prev_tkt = int(prev.get("ticket") or 0)
    norm_msg = _norm_wake_dedup(wakeup_text)
    rsn = str(reason or "").strip().lower()
    if tkt > 0 and tkt == prev_tkt:
        return True
    reactivation_reasons = {
        "reactivated",
        "exit_race_retry",
        "missed_steer_redelivery",
        "gateway_restart_replay",
        "escalation_resolved",
        "mention",
        "wake",
        "continue",
        "notify",
    }
    has_newer_unread = False
    if conn is not None:
        with contextlib.suppress(Exception):
            unread = _bus.unread_mentions_for(conn, scope_id, child_session, include_broadcast=False) or []
            max_u = max([int(m.get("id") or 0) for m in unread], default=0)
            m_row_c = _bus.member_row(conn, scope_id, child_session) or {}
            last_deliv = int(m_row_c.get("last_wake_seq") or 0)
            floor_seq = max(last_deliv, tkt, prev_tkt, 0) if (tkt > 0 or prev_tkt > 0) else last_deliv
            has_newer_unread = max_u > floor_seq
    if not has_newer_unread and rsn in reactivation_reasons and (
        not norm_msg or norm_msg in _GENERIC_RESUME_TEXTS or norm_msg == prev.get("norm")
    ):
        return True
    if (state in ("active", "spawning") or is_live or is_queued) and (
        norm_msg == prev.get("norm") or norm_msg in _GENERIC_RESUME_TEXTS
    ):
        return True
    return False


_WAKE_INBOX_CAP = 20
_DIRECTIVE_KINDS = frozenset({
    "steer", "need_decision", "contract", "verdict",
    "ping", "handoff", "discovery_alert", "proposal", "blocker",
})
# A *directly addressed* message from the human/owner speaks with authority even when it is
# posted as plain `info`; a coordinator's ordinary progress note stays chatter (its steers
# and decisions already classify by kind above). Keeping this set owner-only is what stops
# "everything the coordinator says" from disarming the display cap entirely.
_DIRECTIVE_SENDER_NAMES = frozenset({"owner", "primary", "human", "user"})


# ── FRIC-07: cross-sender coordinator wake coalescing ────────────────────────
#
# A fan-out pod finishes its lanes within a second of each other and every completion wakes
# `@coordinator`. Each wake rebuilds the coordinator's context to read the same inbox, so a
# 6-lane pod costs six wake ups for one "read your inbox" signal. These are batched: wakes aimed
# at the same `(scope_id, resolved_target)` inside a 1.5s quiet window collapse into the first.
#
# CTX-05 is never weakened by this. Coalescing happens *before* `wake_teammate`, so a suppressed
# wake cannot move `last_wake_seq` at all, and a target with an unread priority directive
# (steer / need_decision / contract / direct owner order) is excluded from batching outright:
# a directive always gets its own wake and therefore its own watermark advance. Messages stay
# durable in the inbox — only the duplicate "read it" signal is dropped.
COORD_WAKE_CROSS_SENDER_WINDOW_S = 1.5
_CROSS_WAKE_LOCK = threading.Lock()
_CROSS_WAKE_CAP = 512
#: ``(scope_id, resolved_target) -> {"ts", "senders", "coalesced"}`` for the open batch window.
_RECENT_CROSS_SENDER_WAKES: dict[tuple[str, str], dict[str, Any]] = {}


def _cross_wake_key(scope_id: str, target: str) -> tuple[str, str]:
    return (str(scope_id or "").strip(), str(target or "").strip())


def _cross_wake_peek(key: tuple[str, str], now: float) -> dict[str, Any] | None:
    """The open batch window for *key*, pruned of everything older than the window."""
    with _CROSS_WAKE_LOCK:
        if len(_RECENT_CROSS_SENDER_WAKES) > _CROSS_WAKE_CAP:
            horizon = now - COORD_WAKE_CROSS_SENDER_WINDOW_S * 8.0
            for stale in [k for k, v in _RECENT_CROSS_SENDER_WAKES.items() if float(v.get("ts") or 0.0) < horizon]:
                _RECENT_CROSS_SENDER_WAKES.pop(stale, None)
        rec = _RECENT_CROSS_SENDER_WAKES.get(key)
        if rec is None:
            return None
        if (now - float(rec.get("ts") or 0.0)) >= COORD_WAKE_CROSS_SENDER_WINDOW_S:
            return None
        return dict(rec)


def _cross_wake_record(key: tuple[str, str], *, now: float, sender: str, coalesced: bool) -> None:
    """Open / extend the batch window for *key* (bounded at _CROSS_WAKE_CAP, LEAK-13)."""
    with _CROSS_WAKE_LOCK:
        if key not in _RECENT_CROSS_SENDER_WAKES and len(_RECENT_CROSS_SENDER_WAKES) >= _CROSS_WAKE_CAP:
            horizon = now - COORD_WAKE_CROSS_SENDER_WINDOW_S * 8.0
            for stale in [k for k, v in _RECENT_CROSS_SENDER_WAKES.items() if float(v.get("ts") or 0.0) < horizon]:
                _RECENT_CROSS_SENDER_WAKES.pop(stale, None)
            while len(_RECENT_CROSS_SENDER_WAKES) >= _CROSS_WAKE_CAP:
                _RECENT_CROSS_SENDER_WAKES.pop(next(iter(_RECENT_CROSS_SENDER_WAKES)), None)
        rec = _RECENT_CROSS_SENDER_WAKES.get(key) or {"ts": now, "senders": [], "coalesced": 0}
        senders = {str(s) for s in (rec.get("senders") or ()) if str(s or "").strip()}
        if sender:
            senders.add(str(sender))
        rec["senders"] = sorted(senders)
        rec["ts"] = now
        if coalesced:
            rec["coalesced"] = int(rec.get("coalesced") or 0) + 1
        _RECENT_CROSS_SENDER_WAKES[key] = rec


def _cross_wake_should_coalesce(
    scope_id: str,
    target: str,
    sender: str,
    *,
    now: float | None = None,
    priority_probe: Any = None,
) -> tuple[bool, str]:
    """Decide (and record) whether this sender's wake is redundant inside the batch window.

    Returns ``(coalesce, reason)``. A batch is only joined across *different* senders: one
    sender's repeated wake for the same step is already handled by the per-sender rule, and a
    priority directive disables batching for that wake entirely.
    """
    key = _cross_wake_key(scope_id, target)
    if not key[0] or not key[1]:
        return False, "no_key"
    ts = float(now if now is not None else time.monotonic())
    rec = _cross_wake_peek(key, ts)
    if rec is None:
        _cross_wake_record(key, now=ts, sender=sender, coalesced=False)
        return False, "fresh"
    prior_senders = {str(s) for s in (rec.get("senders") or ()) if str(s or "").strip()}
    if sender and prior_senders and prior_senders == {str(sender)}:
        # The per-sender path owns this shape; do not swallow a distinct step's completion here.
        return False, "same_sender"
    pending_directive = False
    if callable(priority_probe):
        with contextlib.suppress(Exception):
            pending_directive = bool(priority_probe())
    if pending_directive:
        # CTX-05: a directive must get a real wake (and therefore a real watermark advance).
        _cross_wake_record(key, now=ts, sender=sender, coalesced=False)
        return False, "priority_directive"
    _cross_wake_record(key, now=ts, sender=sender, coalesced=True)
    return True, "coalesced_cross_sender_coordinator_wake"


def reset_cross_sender_wakes_for_tests() -> None:
    with _CROSS_WAKE_LOCK:
        _RECENT_CROSS_SENDER_WAKES.clear()


def _wake_owner_sessions(scope: Any) -> frozenset[str]:
    """Owner/primary session ids that speak with directive authority in this scope."""
    owners: set[str] = set()
    for key in ("owner_session", "root_owner_session"):
        val = str((scope or {}).get(key) or "").strip()
        if val:
            owners.add(val)
    return frozenset(owners)


def _paused_pod_for_member(conn: Any, scope_id: str, member: Any, *, step_id: int = 0) -> str:
    """Return the paused pod label this member's work belongs to (SILENT-05), or ``''``.

    A pod label is the workstream a lane was opened for: the step's ``lane_key``/name, the packet's
    ``workstream``, or the roster ``role_name`` (the same labels ``hive_scope(action='pod_pause')``
    accepts). One query for the paused list, at most one for the step.
    """
    fn = getattr(_bus, "pod_list_paused", None)
    if not callable(fn):
        return ""
    try:
        paused = [str(p or "").strip().lower() for p in (fn(conn, scope_id) or []) if str(p or "").strip()]
    except Exception:
        return ""
    if not paused:
        return ""
    labels: list[str] = []

    def _add(raw: Any) -> None:
        txt = str(raw or "").strip()
        if txt and txt.lower() not in (l.lower() for l in labels):
            labels.append(txt)

    row = None
    try:
        if step_id:
            row = conn.execute(
                "SELECT name, lane_key, work_packet_json FROM steps WHERE scope_id=? AND step_id=?",
                (scope_id, int(step_id)),
            ).fetchone()
        elif member is not None and str(member.get("child_session") or "").strip():
            row = conn.execute(
                "SELECT name, lane_key, work_packet_json FROM steps WHERE scope_id=? AND child_session=?"
                " ORDER BY step_id DESC LIMIT 1",
                (scope_id, str(member.get("child_session") or "")),
            ).fetchone()
    except Exception:
        row = None
    if row is not None:
        try:
            d = dict(row)
        except Exception:
            d = {"name": row[0], "lane_key": row[1], "work_packet_json": row[2]}
        _add(d.get("lane_key"))
        _add(d.get("name"))
        try:
            pkt = _json_loads(d.get("work_packet_json"), {})
        except Exception:
            pkt = {}
        if isinstance(pkt, dict):
            _add(pkt.get("workstream"))
            _add(pkt.get("pod"))
    if member is not None:
        _add(member.get("role_name"))
    for lbl in labels:
        if lbl.lower() in paused:
            return lbl
    return ""


def _is_priority_directive(msg: Any, *, owners: frozenset[str] = frozenset()) -> bool:
    """True for a steer/decision/contract/verdict or a direct order from the owner."""
    if not hasattr(msg, "get"):
        return False
    # v0.35 L2: wake-exempt system announcements (e.g. spawn echoes "Assigned @role") are never directives.
    if msg.get("wake_exempt"):
        return False
    kind = str(msg.get("kind") or "").strip().lower()
    # v0.36.1 (Bug #5B): resolved need_decision tickets are no longer priority directives.
    if kind == "need_decision" and msg.get("resolved_ts"):
        return False
    if kind in _DIRECTIVE_KINDS:
        return True
    if not str(msg.get("to_session") or "").strip():
        # A bare @mention inside a broadcast info body is chatter, not an order.
        return False
    sender = str(msg.get("sender_session") or "").strip()
    if sender and sender in owners:
        return True
    name = str(msg.get("sender_name") or "").strip().lstrip("@").strip().lower()
    return name in _DIRECTIVE_SENDER_NAMES


def _format_wake_message(msg: Any, *, directive: bool = False) -> str:
    """One rendered inbox line (sender, clipped body, attachment hints)."""
    sender = msg.get("sender_name") or msg.get("sender_session")
    snippet = _clip(str(msg.get("body") or ""), 2000)
    att_notes: list[str] = []
    atts = msg.get("attachments")
    if isinstance(atts, list):
        for att in atts:
            if not isinstance(att, dict):
                continue
            akind = str(att.get("kind") or "file").lower()
            apath = str(att.get("path") or "")
            aname = str(att.get("name") or apath or "attachment")
            hint = "inspect with vision_analyze" if akind in ("image", "screenshot", "visual_diff") else "inspect with read_file"
            att_notes.append(f"[{akind}: {aname} ({apath}) — {hint}]" if apath else f"[{akind}: {aname}]")
    att_suffix = (" " + " ".join(att_notes)) if att_notes else ""
    if directive:
        kind = str(msg.get("kind") or "steer").strip().lower() or "steer"
        line = f"[{kind}] @{sender}: {snippet}{att_suffix}"
        if kind == "discovery_alert":
            return "⚠️ Hold On! " + line
        if kind == "ping":
            return line + " (1-turn answer; no step reset)"
        return line
    return f"@{sender}: {snippet}{att_suffix}"


def render_wake_inbox(
    unread: list[dict[str, Any]],
    *,
    ticket: int = 0,
    has_wake_body: bool = False,
    owners: frozenset[str] = frozenset(),
    cap: int = _WAKE_INBOX_CAP,
) -> dict[str, Any]:
    """Zero-loss wake inbox (CTX-05).

    Priority directives are rendered in full and in chronological order; `info` chatter only
    fills the space left under ``cap`` (newest first for selection, rendered chronologically).
    Returns the rendered lines plus the exact ids that were rendered, so the caller can move
    the watermark only over messages the teammate actually saw.
    """
    directives: list[dict[str, Any]] = []
    chatter: list[dict[str, Any]] = []
    for m in unread or []:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        if _is_priority_directive(m, owners=owners):
            directives.append(m)
        else:
            chatter.append(m)
    directives.sort(key=lambda m: int(m.get("id") or 0))
    chatter.sort(key=lambda m: int(m.get("id") or 0))
    tkt = int(ticket or 0)

    def _carried_by_wake_text(m: dict[str, Any]) -> bool:
        # The ticket's body is already inside ``wakeup_text``; it is rendered, just not twice.
        return bool(tkt > 0 and has_wake_body and int(m.get("id") or 0) == tkt)

    rendered_ids: list[int] = []
    directive_lines: list[str] = []
    chatter_lines: list[str] = []
    for m in directives:
        rendered_ids.append(int(m.get("id") or 0))
        if not _carried_by_wake_text(m):
            directive_lines.append(_format_wake_message(m, directive=True))
    slots = max(0, int(cap) - len(directives))
    kept = chatter[-slots:] if slots else []
    for m in kept:
        rendered_ids.append(int(m.get("id") or 0))
        if not _carried_by_wake_text(m):
            chatter_lines.append(_format_wake_message(m))
    omitted = len(chatter) - len(kept)
    steer_ids = [
        int(m.get("id") or 0)
        for m in (*directives, *kept)
        if str(m.get("kind") or "").strip().lower() == "steer" and m.get("id")
    ]
    return {
        "directive_lines": directive_lines,
        "chatter_lines": chatter_lines,
        "rendered_ids": rendered_ids,
        "steer_ids": steer_ids,
        "directives": len(directives),
        "info_rendered": len(kept),
        "info_omitted": max(0, omitted),
    }


def _wake_teammate_impl(
    root_swarm_id: str,
    scope_id: str,
    target_session: str,
    wakeup_text: str,
    *,
    ctx: Any = None,
    conn: Any = None,
    by_session: str = "",
    reason: str = "",
    step_id: int = 0,
    ticket: int = 0,
    allow_stand_in: bool = True,
    bypass_breaker: bool = False,
    reassign_step: bool = True,
    one_turn: bool = False,
    prefer_warm: bool = True,
    _cooldown_retry: bool = False,
    _exit_race_retry: bool = False,
) -> dict[str, Any]:
    """Wake a parked/errored teammate via atomic CAS + PersistentRunner, or steer if active."""
    wake_db = _db_for_scope_or_conn(conn, scope_id=scope_id, root_swarm_id=root_swarm_id, session_id=target_session)
    if conn is not None:
        c = conn
    else:
        c, _ = _connect_for_scope(wake_db)
    root_id = str(root_swarm_id or "").strip()
    if not root_id and scope_id:
        sc0 = _bus.scope_get(c, scope_id)
        root_id = str((sc0 or {}).get("root_swarm_id") or scope_id)

    member = (
        _bus.roster_find_in_tree(c, root_id, target_session)
        if root_id
        else _bus.roster_find_by_session(c, scope_id, target_session)
    )
    if member is None and scope_id:
        member = _bus.resolve_member(c, scope_id, target_session)
    # Wave 28.19: a role/stale handle resolves to a warm teammate inside the prefix-cache TTL
    # before any cold wake path is attempted.
    if prefer_warm:
        with contextlib.suppress(Exception):
            _exact_ids = {"", str(target_session or "").strip()}
            if member is not None:
                _exact_ids |= {
                    str(member.get("child_session") or "").strip(),
                    str(member.get("tip_session_id") or "").strip(),
                    str(member.get("subagent_id") or "").strip(),
                }
            _by_role = member is not None and str(target_session or "").strip() in _exact_ids and (
                str(target_session or "").strip().lower()
                not in {
                    str(member.get("child_session") or "").strip().lower(),
                    str(member.get("tip_session_id") or "").strip().lower(),
                    str(member.get("subagent_id") or "").strip().lower(),
                }
            )
            if member is None or (_by_role and not is_warm_within_cache_ttl(member)):
                _warm = pick_warm_wake_target(
                    c, scope_id or root_id, target=str(target_session or "")
                )
                if _warm is not None and isinstance(_warm.get("member"), dict) and _warm["member"]:
                    member = _warm["member"]
    if member is None:
        return {"ok": False, "woke": False, "error": f"member {target_session!r} not found"}

    m_scope_id = str(member["scope_id"])
    canon_sid = str(member["child_session"])
    role_name = str(member.get("role_name") or canon_sid)
    state = str(member.get("state") or "").lower()
    if state == "retired":
        return {"ok": False, "woke": False, "retired": True, "error": f"teammate {role_name!r} is retired"}
    tip_sid = str(member.get("tip_session_id") or "")
    if by_session and by_session in {canon_sid, tip_sid, str(target_session)}:
        return {"ok": False, "woke": False, "self_wake_blocked": True, "error": f"teammate @{role_name} cannot wake self"}

    scope = _bus.scope_get(c, m_scope_id)
    sc_state = str((scope or {}).get("state") or "").strip().lower()
    if not scope or sc_state in ("closed", "closing", "cancelled", "canceled", "retired") or scope.get("closed_ts"):
        return {"ok": False, "woke": False, "error": f"scope {m_scope_id!r} is {sc_state or 'closed'}"}
    if _is_scope_stopped_by_user(m_scope_id, scope, conn=c):
        return {"ok": False, "woke": False, "stopped": True, "error": f"scope {m_scope_id!r} is stopped/suspended"}

    # SILENT-05: a paused pod is intentionally idle. Waking it would restart work the operator
    # parked, so the wake is acknowledged and dropped (typed, non-error) instead of dispatched.
    try:
        paused_pod = _paused_pod_for_member(c, m_scope_id, member, step_id=int(step_id or 0))
    except Exception:
        paused_pod = ""
    if paused_pod:
        return {
            "ok": True,
            "woke": False,
            "paused": True,
            "pod": paused_pod,
            "reason": "pod_paused",
            "scope_id": m_scope_id,
            "child_session": canon_sid,
            "hint": "resume the pod (hive_scope(action='pod_resume', pod=…)) to deliver this wake",
        }

    sub_id_ref = str(member.get("subagent_id") or "")
    # WAKE8-02 (v0.33.1): Suppress post-terminal-step wakes across ALL direct wake_teammate()
    # callers (not only replay/retry timers), including when step_id == 0 (latest-step fallback).
    if not is_coordinator_role(str(member.get("role_profile") or "")) and _should_suppress_terminal_step_wake(
        c, m_scope_id, canon_sid, int(step_id or 0), scope=scope, reason=reason, member=member, ticket=int(ticket or 0)
    ):
        _clear_pending_wake_payload(c, m_scope_id, canon_sid)
        with contextlib.suppress(Exception):
            _db_write(
                c,
                lambda: c.execute(
                    "UPDATE roster SET pending_wake = 0 WHERE scope_id = ? AND child_session = ?",
                    (m_scope_id, canon_sid),
                ),
            )
        return {
            "ok": True,
            "woke": False,
            "suppressed": True,
            "reason": "terminal_step_no_directive",
            "scope_id": m_scope_id,
            "child_session": canon_sid,
        }
    _bind_wake_brain_env(c, m_scope_id, canon_sid, member, step_id=int(step_id or 0), ctx=ctx)
    ticket_kind = ""
    if int(ticket or 0) > 0:
        with contextlib.suppress(Exception):
            tk_row = c.execute("SELECT kind FROM messages WHERE id=?", (int(ticket),)).fetchone()
            if tk_row is not None:
                ticket_kind = str(tk_row["kind"] or "").strip().lower()
    is_one_turn = bool(one_turn or ticket_kind == "ping")
    never_coalesce = bool(is_one_turn or ticket_kind == "discovery_alert")
    if is_one_turn:
        # A ping is a 1-turn micro-question: never reset or reassign the callee's step.
        reassign_step = False
    runner_exiting = _is_runner_exiting(m_scope_id, canon_sid)
    is_live, _live_ag = (False, None) if runner_exiting else _is_live_in_runtime(m_scope_id, canon_sid, sub_id_ref)
    if not never_coalesce and not _cooldown_retry and _should_coalesce_recent_wake(
        c,
        m_scope_id,
        canon_sid,
        ticket=int(ticket or 0),
        wakeup_text=wakeup_text,
        reason=reason,
        state=state,
        is_live=is_live,
    ):
        return {
            "ok": True,
            "woke": False,
            "coalesced": True,
            "reason": "coalesced_duplicate_wake",
            "scope_id": m_scope_id,
            "child_session": canon_sid,
        }
    is_warm_parked_reassignment = (
        reason == "reassigned" and state == "active" and not is_live and not runner_exiting
    )
    if not runner_exiting and not is_warm_parked_reassignment and (state in ("active", "spawning") or is_live):
        with _RUNNERS_LOCK:
            _STEER_REDELIVERY_CTX[(m_scope_id, canon_sid)] = (root_id, ctx)
        steered = steer_or_wake_active_runner(
            m_scope_id,
            canon_sid,
            wakeup_text,
            ticket=int(ticket or 0),
            subagent_id=sub_id_ref,
        )
        queued_stashed = False
        if not steered and (wakeup_text or "").strip():
            q_key = (m_scope_id, canon_sid)
            with _RUNNERS_LOCK:
                if q_key in _QUEUED_WAKES:
                    _QUEUED_WAKE_TEXTS.setdefault(q_key, []).append(wakeup_text.strip())
                    queued_stashed = True
            if not queued_stashed:
                steered = steer_or_wake_active_runner(
                    m_scope_id,
                    canon_sid,
                    wakeup_text,
                    ticket=int(ticket or 0),
                    subagent_id=sub_id_ref,
                )
        if not steered and not queued_stashed and ctx is not None and getattr(ctx, "subagent_lifecycle", None) is not None and step_id:
            st_row = _step_fetch(c, m_scope_id, step_id)
            pkt = _json_loads((st_row or {}).get("work_packet_json"), {})
            if pkt.get("_handle"):
                try:
                    steered = bool(ctx.subagent_lifecycle.steer(pkt["_handle"], wakeup_text))
                except Exception as exc:
                    logger.debug("subagent_lifecycle.steer fallback failed (%s): %s", canon_sid, exc)
        durable_pending = False
        retry_scheduled = False
        if not steered and not queued_stashed and (wakeup_text or "").strip():
            # Steer raced the runner's turn end (or no steer channel): never report a phantom queue.
            # Persist pending_wake so the watchdog replays it, and retry once after the runner parks.
            try:
                _db_write(
                    c,
                    lambda: c.execute(
                        "UPDATE roster SET pending_wake = 1 WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                        (m_scope_id, canon_sid),
                    ),
                )
                _persist_pending_wake_payload(
                    c,
                    m_scope_id,
                    canon_sid,
                    wakeup_text=wakeup_text,
                    kind="exit_race",
                    step_id=int(step_id or 0),
                    ticket=int(ticket or 0),
                    by_session=by_session,
                    reason=reason or "exit_race_retry",
                )
                durable_pending = True
            except Exception as exc:
                logger.debug("pending_wake persist on steer miss failed (%s / %s): %s", m_scope_id, canon_sid, exc)
            if not _exit_race_retry and not _SHUTTING_DOWN:
                retry_db = wake_db
                retry_key = (m_scope_id, canon_sid)

                def _exit_race_rewake() -> None:
                    with _RUNNERS_LOCK:
                        _REDELIVERY_TIMERS.pop(retry_key, None)
                    if _SHUTTING_DOWN:
                        return
                    rc = None
                    rc_close = False
                    try:
                        rc, rc_close = _connect_for_scope(retry_db)
                        sc_rc = _bus.scope_get(rc, m_scope_id) or {}
                        if sc_rc.get("state") != "open" or sc_rc.get("closed_ts"):
                            return
                        if ticket and reason != "escalation_resolved" and _ticket_is_resolved(rc, m_scope_id, ticket=int(ticket), step_id=int(step_id or 0)):
                            _clear_pending_wake_payload(rc, m_scope_id, canon_sid)
                            return
                        if step_id and _should_suppress_terminal_step_wake(rc, m_scope_id, canon_sid, int(step_id), scope=sc_rc, reason=reason):
                            _clear_pending_wake_payload(rc, m_scope_id, canon_sid)
                            with contextlib.suppress(Exception):
                                _db_write(
                                    rc,
                                    lambda: rc.execute(
                                        "UPDATE roster SET pending_wake = 0 WHERE scope_id = ? AND child_session = ?",
                                        (m_scope_id, canon_sid),
                                    ),
                                )
                            return
                        wake_teammate(
                            root_id,
                            m_scope_id,
                            canon_sid,
                            wakeup_text,
                            ctx=ctx,
                            conn=rc,
                            by_session=by_session,
                            reason=reason or "exit_race_retry",
                            step_id=step_id,
                            ticket=ticket,
                            allow_stand_in=allow_stand_in,
                            bypass_breaker=True,
                            reassign_step=reassign_step,
                            _exit_race_retry=True,
                        )
                    except Exception as exc:
                        logger.debug("exit-race rewake failed (%s / %s): %s", m_scope_id, canon_sid, exc)
                    finally:
                        if rc_close and rc is not None:
                            with contextlib.suppress(Exception):
                                rc.close()

                rt = threading.Timer(EXIT_RACE_RETRY_DELAY_S, _exit_race_rewake)
                rt.daemon = True
                with _RUNNERS_LOCK:
                    prev_rt = _REDELIVERY_TIMERS.pop(retry_key, None)
                    _REDELIVERY_TIMERS[retry_key] = rt
                if prev_rt is not None:
                    with contextlib.suppress(Exception):
                        prev_rt.cancel()
                rt.start()
                retry_scheduled = True
        if steered or queued_stashed:
            _clear_pending_wake_payload(c, m_scope_id, canon_sid)
            _record_recent_wake(
                m_scope_id, canon_sid, ticket=int(ticket or 0), wakeup_text=wakeup_text, reason=reason
            )
            # Do NOT advance last_wake_seq on mid-turn steer/queue enqueue: a steer queued on the
            # final turn may go unconsumed, and drain_steer_tickets_for_session advances strictly
            # to the last CONSUMED ticket on subagent_stop (preserving exact-once missed-steer drain).
        if (steered or queued_stashed) and is_live and not _is_runner_exiting(m_scope_id, canon_sid) and state not in ("active", "spawning", "retired"):
            try:
                _db_write(
                    c,
                    lambda: c.execute(
                        "UPDATE roster SET state='active', stopped_ts=NULL, last_seen_ts=? "
                        "WHERE scope_id=? AND child_session=? AND state!='retired'",
                        (time.time(), m_scope_id, canon_sid),
                    ),
                )
            except Exception as exc:
                logger.debug("roster active state sync failed (%s): %s", canon_sid, exc)
        signal_board_event()
        return {
            "ok": True,
            "woke": False,
            "steered": steered,
            **({"one_turn": True} if is_one_turn else {}),
            "queued": (not steered) and (queued_stashed or durable_pending or retry_scheduled),
            "queued_stashed": queued_stashed,
            "queued_durable": durable_pending,
            "retry_scheduled": retry_scheduled,
            "live_registry_guard": bool(is_live and state not in ("active", "spawning")),
            "state": "active" if (is_live and (steered or queued_stashed)) else state,
            "scope_id": m_scope_id,
            "child_session": canon_sid,
        }

    allowed, trip_reason = _record_and_check_breaker(
        m_scope_id,
        by_session,
        canon_sid,
        member,
        scope,
        bypass_breaker=bypass_breaker,
        count_bounce=not _cooldown_retry,
        conn=c,
        ctx=ctx,
    )
    if not allowed:
        try:
            esc = _bus.escalation_open(
                c,
                m_scope_id,
                step_id=int(step_id or 0),
                asked_by=canon_sid,
                question=f"[Wake Breaker] @{role_name}: {trip_reason}",
                tried=wakeup_text[:300],
                audience="coordinator",
            )
            holder = str(esc.get("holder") or scope.get("owner_session") or "")
            if holder.strip().lower() in ("owner", "primary", ""):
                root_sc = _bus.scope_get(c, root_id) if (root_id and root_id != m_scope_id) else scope
                holder = str(scope.get("owner_session") or (root_sc or {}).get("owner_session") or "")
            if holder:
                notify_owner_or_wake(
                    c,
                    root_id,
                    m_scope_id,
                    holder,
                    f"[Wake Breaker in {m_scope_id}] @{role_name}: {trip_reason}",
                    ctx=ctx,
                    audience=(
                        "primary"
                        if holder == str(scope.get("owner_session") or "") and not scope.get("parent_scope_id")
                        else "coordinator"
                    ),
                    by_session=canon_sid,
                )
        except Exception as exc:
            logger.warning("wake breaker escalation open failed (%s / %s): %s", m_scope_id, canon_sid, exc)
        return {"ok": False, "woke": False, "breaker_tripped": True, "error": trip_reason}

    use_cooldown = (
        MIN_WAKE_COOLDOWN_S
        if (not bypass_breaker and reason not in ("tail_drain", "reassigned", "retry") and int(member.get("wake_count") or 0) >= 2)
        else 0.0
    )
    expected_wake_states: tuple[str, ...] = (
        ("waiting", "standby", "idle", "sleeping", "dormant", "error", "active")
        if is_warm_parked_reassignment
        else ("waiting", "standby", "idle", "sleeping", "dormant", "error")
    )
    if state == "dormant":
        react_dorm_fn = getattr(_bus, "roster_reactivate_dormant", None)
        if callable(react_dorm_fn):
            with contextlib.suppress(Exception):
                react_dorm_fn(c, m_scope_id, canon_sid)
    claimed = _bus.roster_try_wake(
        c,
        m_scope_id,
        canon_sid,
        expected_states=expected_wake_states,
        target_state="active",
        min_cooldown_s=use_cooldown,
    )
    if claimed is not None:
        # Wave 29.0: attribute the dead time between the last seat finish and this wake.
        try:
            _rec_gap = getattr(_bus, "finops_record_wake_idle_gap", None)
            if callable(_rec_gap):
                _rec_gap(
                    c,
                    m_scope_id,
                    canon_sid,
                    role=role_name,
                    role_profile=str(claimed.get("role_profile") or ""),
                    now=time.time(),
                )
        except Exception as exc:
            logger.debug("finops resumption idle gap skipped (%s / %s): %s", m_scope_id, canon_sid, exc)
    if claimed is None:
        refreshed = _bus.member_row(c, m_scope_id, canon_sid)
        if refreshed and str(refreshed.get("state") or "") in ("waiting", "standby", "idle", "sleeping", "dormant", "error") and use_cooldown > 0:
            timer_key = (m_scope_id, canon_sid)

            def _delayed_wake() -> None:
                with _COOLDOWN_LOCK:
                    _COOLDOWN_TIMERS.pop(timer_key, None)
                if _SHUTTING_DOWN:
                    return
                chk_conn = None
                chk_close = False
                try:
                    chk_conn, chk_close = _connect_for_scope(wake_db)
                    sc_chk = _bus.scope_get(chk_conn, m_scope_id) or {}
                    root_chk = _bus.scope_get(chk_conn, root_id) if root_id and root_id != m_scope_id else sc_chk
                    if (
                        sc_chk.get("state") != "open"
                        or sc_chk.get("closed_ts")
                        or (root_chk and (root_chk.get("state") != "open" or root_chk.get("closed_ts")))
                    ):
                        return
                    if ticket and reason != "escalation_resolved" and _ticket_is_resolved(chk_conn, m_scope_id, ticket=int(ticket), step_id=int(step_id or 0)):
                        _clear_pending_wake_payload(chk_conn, m_scope_id, canon_sid)
                        return
                    if step_id and _should_suppress_terminal_step_wake(chk_conn, m_scope_id, canon_sid, int(step_id), scope=sc_chk, reason=reason):
                        _clear_pending_wake_payload(chk_conn, m_scope_id, canon_sid)
                        with contextlib.suppress(Exception):
                            _db_write(
                                chk_conn,
                                lambda: chk_conn.execute(
                                    "UPDATE roster SET pending_wake = 0 WHERE scope_id = ? AND child_session = ?",
                                    (m_scope_id, canon_sid),
                                ),
                            )
                        return
                    wake_teammate(
                        root_id,
                        m_scope_id,
                        canon_sid,
                        wakeup_text,
                        ctx=ctx,
                        conn=chk_conn,
                        by_session=by_session,
                        reason=reason or "cooldown_retry",
                        step_id=step_id,
                        ticket=ticket,
                        allow_stand_in=allow_stand_in,
                        bypass_breaker=bypass_breaker,
                        _cooldown_retry=True,
                    )
                except Exception as exc:
                    logger.warning("delayed cooldown wake failed (%s / %s): %s", m_scope_id, canon_sid, exc)
                finally:
                    if chk_close and chk_conn is not None:
                        with contextlib.suppress(Exception):
                            chk_conn.close()

            _cancel_cooldown_timer(m_scope_id, canon_sid)
            try:
                _db_write(
                    c,
                    lambda: c.execute(
                        "UPDATE roster SET pending_wake = 1 WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                        (m_scope_id, canon_sid),
                    ),
                )
                _persist_pending_wake_payload(
                    c,
                    m_scope_id,
                    canon_sid,
                    wakeup_text=wakeup_text,
                    kind="cooldown",
                    step_id=int(step_id or 0),
                    ticket=int(ticket or 0),
                    by_session=by_session,
                    reason=reason or "cooldown_retry",
                )
            except Exception as exc:
                logger.debug("pending_wake persist on cooldown defer failed (%s / %s): %s", m_scope_id, canon_sid, exc)
            t = threading.Timer(MIN_WAKE_COOLDOWN_S, _delayed_wake)
            t.daemon = True
            with _COOLDOWN_LOCK:
                if _SHUTTING_DOWN:
                    return {"ok": False, "woke": False, "error": "swarm runtime is shutting down"}
                _COOLDOWN_TIMERS[timer_key] = t
            t.start()
            return {"ok": True, "woke": False, "deferred_cooldown": True, "scope_id": m_scope_id, "child_session": canon_sid}
        if refreshed is not None and str(refreshed.get("state") or "") in ("active", "spawning"):
            steered = steer_or_wake_active_runner(
                m_scope_id, canon_sid, wakeup_text, ticket=int(ticket or 0), subagent_id=str(refreshed.get("subagent_id") or "")
            )
            if steered:
                _record_recent_wake(
                    m_scope_id, canon_sid, ticket=int(ticket or 0), wakeup_text=wakeup_text, reason=reason
                )
                return {"ok": True, "woke": False, "steered": True, "race_loser": True, "scope_id": m_scope_id, "child_session": canon_sid}
            # The row turned active under us and its runner cannot take a steer (it exited
            # between the two reads, or its steer channel is gone). Returning "no wake, no
            # steer, not queued" here dropped the message even though the caller just posted
            # it: ``hive_post(to='coordinator')`` then answered ok+reopened with woke == [].
            # Queue it durably so the park/replay path delivers it.
            queued = _queue_pending_wake_durably(
                c,
                m_scope_id,
                canon_sid,
                wakeup_text=wakeup_text,
                kind="cas_race",
                step_id=int(step_id or 0),
                ticket=int(ticket or 0),
                by_session=by_session,
                reason=reason or "wake_cas_race",
            )
            signal_board_event()
            return {
                "ok": True,
                "woke": False,
                "steered": False,
                "queued": queued,
                "queued_durable": queued,
                "race_loser": True,
                "scope_id": m_scope_id,
                "child_session": canon_sid,
            }
        # Any other losing state (a concurrent sweep parked/retired the row, or the scope
        # moved on) still owns a live ticket while the row exists: queue it, don't drop it.
        if refreshed is not None and str(refreshed.get("state") or "") != "retired":
            queued = _queue_pending_wake_durably(
                c,
                m_scope_id,
                canon_sid,
                wakeup_text=wakeup_text,
                kind="cas_race",
                step_id=int(step_id or 0),
                ticket=int(ticket or 0),
                by_session=by_session,
                reason=reason or "wake_cas_race",
            )
            if queued:
                signal_board_event()
                return {
                    "ok": True,
                    "woke": False,
                    "steered": False,
                    "queued": True,
                    "queued_durable": True,
                    "race_loser": True,
                    "state": str(refreshed.get("state") or ""),
                    "scope_id": m_scope_id,
                    "child_session": canon_sid,
                }
        return {"ok": False, "woke": False, "error": "wake CAS failed (retired or scope closed)"}

    st_pre = _step_fetch(c, m_scope_id, int(step_id)) if step_id else None
    _clear_pending_wake_payload(c, m_scope_id, canon_sid)
    can_bind_step = False
    if step_id and st_pre is not None:
        existing_child = str(st_pre.get("child_session") or "")
        st_role = str(st_pre.get("role_profile") or "").strip().lower()
        member_role = str(claimed.get("role_profile") or "").strip().lower()
        is_coord_on_leaf = is_coordinator_role(member_role) and not is_coordinator_role(st_role)
        is_different_owner = bool(existing_child and existing_child != canon_sid)
        if reassign_step and not is_different_owner and not is_coord_on_leaf:
            can_bind_step = True

    if can_bind_step:
        _db_write(
            c,
            lambda: c.execute(
                "UPDATE steps SET child_session = ?, subagent_id = COALESCE(NULLIF(?, ''), subagent_id), "
                "status = CASE WHEN status IN ('pending', 'waiting', 'failed', 'blocked') THEN 'active' ELSE status END, "
                "started_ts = COALESCE(started_ts, ?), "
                # A retry consumes an attempt only for a real failure (crash or stall). Waiting/blocked
                # states must NEVER increment attempt, and no step may exceed its own max_attempts.
                "attempt = CASE "
                "WHEN status = 'failed' THEN MIN(attempt + 1, COALESCE(max_attempts, attempt + 1)) "
                "ELSE attempt END "
                "WHERE scope_id = ? AND step_id = ?",
                (canon_sid, str(claimed.get("subagent_id") or ""), time.time(), m_scope_id, int(step_id)),
            ),
        )

    allowed_paths = _json_loads(claimed.get("allowed_paths_json"), [])
    profile = get_role_profile(str(claimed.get("role_profile") or "coder"))
    eff_wake = resolve_effective_write_policy(profile, allowed_paths=allowed_paths)
    claim_notes: list[str] = []
    if eff_wake.can_write and not is_coordinator_role(profile.name) and allowed_paths:
        _, claim_notes = _prebind_member_claims(
            c,
            m_scope_id,
            canon_sid,
            allowed_paths,
            caller_session=by_session,
            owner_session=str(scope.get("owner_session") or ""),
        )

    unread = _bus.unread_mentions_for(c, m_scope_id, canon_sid, include_broadcast=False)
    wake_owners = _wake_owner_sessions(scope)
    inbox_render = render_wake_inbox(
        unread,
        ticket=int(ticket or 0),
        has_wake_body=bool((wakeup_text or "").strip()),
        owners=wake_owners,
    )
    rendered_ids = {int(x) for x in inbox_render["rendered_ids"]}
    injected_steer_ids = list(inbox_render["steer_ids"])
    # CTX-05 watermark: a wake may only move ``last_wake_seq`` past messages it actually
    # rendered. Directives are always rendered, so this floor is defensive, not decorative:
    # if anything ever demotes a directive the watermark stops just below it instead of
    # silently swallowing a human steer behind board chatter.
    unrendered_directive_ids = [
        int(m["id"])
        for m in unread
        if m.get("id")
        and int(m["id"]) not in rendered_ids
        and _is_priority_directive(m, owners=wake_owners)
    ]
    if unrendered_directive_ids:
        max_injected_seq = max(0, min(unrendered_directive_ids) - 1)
    else:
        max_injected_seq = max(rendered_ids, default=0)
    session_has_history = bool(
        claimed.get("tip_session_id")
        or claimed.get("endpoint")
        or claimed.get("stopped_ts")
        or int(claimed.get("wake_count") or 0) > 1
        or (st_pre is not None and str(st_pre.get("child_session") or "") == canon_sid)
    )
    lines = [f"Resuming @{role_name}:"]
    if can_bind_step:
        st_obj = _step_fetch(c, m_scope_id, int(step_id))
        if st_obj:
            if session_has_history:
                pkt_obj = _json_loads(st_obj.get("work_packet_json"), {})
                if reason != "reassigned":
                    obj_txt = str(pkt_obj.get("objective") or pkt_obj.get("brief") or st_obj.get("name") or "").strip()
                    lane_lbl = str(st_obj.get("lane_key") or st_obj.get("name") or step_id)
                    if obj_txt and obj_txt not in (wakeup_text or ""):
                        lines.append(f"Task #{step_id} (@{lane_lbl}): {_clip(obj_txt, 1200)}")
                f_delta = str(pkt_obj.get("failure_delta") or pkt_obj.get("last_failure") or "").strip()
                if f_delta and f_delta not in (wakeup_text or ""):
                    lines.append(f"Prior feedback:\n{f_delta}")
            else:
                lines.append(compile_work_packet(c, m_scope_id, st_obj))
    if claim_notes:
        lines.append("Paths currently held by other teammates: " + "; ".join(claim_notes))
    if is_one_turn:
        lines.append("Ping (1-turn micro-question): answer in one turn, then resume your current step; do not reset it.")
    if wakeup_text:
        lines.append(wakeup_text)
    if unread:
        # CTX-05: directives (steer / need_decision / contract / direct owner order) are
        # rendered in full, chronologically; `info` chatter only fills whatever is left of
        # the display cap, so a wall of progress notes can never bury a human steer.
        if inbox_render["directive_lines"]:
            lines.append(
                "Priority directives (obey these before anything else):\n"
                + "\n".join(inbox_render["directive_lines"])
            )
        unread_lines = list(inbox_render["chatter_lines"])
        if inbox_render["info_omitted"]:
            unread_lines.append(
                f"(+{inbox_render['info_omitted']} older info posts omitted — call hive_inbox to read)"
            )
        if unread_lines:
            lines.append("Unread messages:\n" + "\n".join(unread_lines))
    full_wake_msg = "\n\n".join(lines)

    p_agent = _resolve_live_parent_agent(ctx, root_id)
    if _can_persistent_resume(p_agent, claimed, allow_stand_in):
        ev_owner = _event_owner_for_scope(c, scope, m_scope_id)
        dispatch = _submit_persistent_child_turn(
            root_swarm_id=root_id,
            scope_id=m_scope_id,
            canon_sid=canon_sid,
            subagent_id=str(claimed.get("subagent_id") or ""),
            wakeup_text=full_wake_msg,
            parent_agent=p_agent,
            allow_stand_in=allow_stand_in,
            ctx=ctx,
            db_path=wake_db,
            root_owner_session=ev_owner,
        )
        if dispatch.get("ok"):
            _record_recent_wake(
                m_scope_id, canon_sid, ticket=int(ticket or 0), wakeup_text=wakeup_text, reason=reason
            )
            _publish_lifecycle_event(
                "lifecycle.wake",
                root_id,
                m_scope_id,
                canon_sid,
                {"role_name": role_name, "wake_count": int(claimed.get("wake_count") or 1), "reason": reason or "wake"},
                root_owner_session=ev_owner,
            )
            if max_injected_seq > 0 or injected_steer_ids:
                adv_fn = getattr(_bus, "roster_advance_wake_seq", None)
                if callable(adv_fn):
                    try:
                        adv_fn(
                            c,
                            m_scope_id,
                            canon_sid,
                            max_injected_seq,
                            steer_ids=injected_steer_ids or None,
                        )
                    except Exception as exc:
                        logger.warning("roster_advance_wake_seq failed on persistent_runner (%s / %s): %s", m_scope_id, canon_sid, exc)
            signal_board_event()
            return {
                "ok": True,
                "woke": True,
                "mode": "persistent_runner",
                "scope_id": m_scope_id,
                "child_session": canon_sid,
                "wake_count": int(claimed.get("wake_count") or 1),
                **( {"one_turn": True} if is_one_turn else {}),
                **dispatch,
            }
        # The runtime refused the dispatch (no executor / shutting down). Persist the wake so
        # it replays instead of vanishing: the caller already posted the message it refers to.
        queued = _queue_pending_wake_durably(
            c,
            m_scope_id,
            canon_sid,
            wakeup_text=wakeup_text,
            kind="dispatch_refused",
            step_id=int(step_id or 0),
            ticket=int(ticket or 0),
            by_session=by_session,
            reason=reason or "persistent_runner_refused",
        )
        signal_board_event()
        return {
            **dispatch,
            "ok": bool(queued),
            "woke": False,
            "queued": bool(queued),
            "queued_durable": bool(queued),
            "mode": "persistent_runner",
            "scope_id": m_scope_id,
            "child_session": canon_sid,
            "wake_count": int(claimed.get("wake_count") or 1),
        }

    subagent_id = str(claimed.get("subagent_id") or "")
    if ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
        try:
            with _suppress_post_tool_call_hook(False):
                disp_res = ctx.dispatch_tool("delegate_task", {"action": "continue", "subagent_id": subagent_id, "message": full_wake_msg})
            disp_failed = False
            disp_err = ""
            if disp_res is False:
                disp_failed = True
                disp_err = "delegate_task.continue returned False"
            elif isinstance(disp_res, dict) and disp_res.get("ok") is False:
                disp_failed = True
                disp_err = str(disp_res.get("error") or disp_res.get("error_code") or "delegate_task.continue failed")[:240]
            elif isinstance(disp_res, str) and disp_res.strip().startswith("{"):
                parsed_disp = _json_loads(disp_res, None)
                if isinstance(parsed_disp, dict) and parsed_disp.get("ok") is False:
                    disp_failed = True
                    disp_err = str(parsed_disp.get("error") or parsed_disp.get("error_code") or "delegate_task.continue failed")[:240]
            if disp_failed:
                logger.warning("delegate_task.continue rejected (%s / %s): %s", m_scope_id, canon_sid, disp_err)
                try:
                    _db_write(
                        c,
                        lambda: c.execute(
                            "UPDATE roster SET pending_wake = 1 WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                            (m_scope_id, canon_sid),
                        ),
                    )
                    _persist_pending_wake_payload(
                        c,
                        m_scope_id,
                        canon_sid,
                        wakeup_text=wakeup_text,
                        kind="continue_failed",
                        reason=disp_err or "delegate_task_continue_failed",
                    )
                except Exception as pw_exc:
                    logger.debug("pending_wake persist after failed continue skipped (%s / %s): %s", m_scope_id, canon_sid, pw_exc)
                signal_board_event()
                return {
                    "ok": False,
                    "woke": False,
                    "queued_durable": True,
                    "mode": "delegate_task.continue",
                    "error": disp_err or "delegate_task_continue_failed",
                    "scope_id": m_scope_id,
                    "child_session": canon_sid,
                    "wake_count": int(claimed.get("wake_count") or 1),
                }
            _record_recent_wake(
                m_scope_id, canon_sid, ticket=int(ticket or 0), wakeup_text=wakeup_text, reason=reason
            )
            if max_injected_seq > 0 or injected_steer_ids:
                adv_fn = getattr(_bus, "roster_advance_wake_seq", None)
                if callable(adv_fn):
                    try:
                        adv_fn(
                            c,
                            m_scope_id,
                            canon_sid,
                            max_injected_seq,
                            steer_ids=injected_steer_ids or None,
                        )
                    except Exception as exc:
                        logger.warning("roster_advance_wake_seq failed on delegate_task.continue (%s / %s): %s", m_scope_id, canon_sid, exc)
            _publish_lifecycle_event(
                "lifecycle.wake",
                root_id,
                m_scope_id,
                canon_sid,
                {"role_name": role_name, "wake_count": int(claimed.get("wake_count") or 1), "reason": reason or "wake"},
            )
            signal_board_event()
            return {
                "ok": True,
                "woke": True,
                "mode": "delegate_task.continue",
                "scope_id": m_scope_id,
                "child_session": canon_sid,
                "wake_count": int(claimed.get("wake_count") or 1),
            }
        except Exception as exc:
            logger.debug("delegate_task.continue wake failed (%s / %s): %s", m_scope_id, canon_sid, exc)

    _record_recent_wake(
        m_scope_id, canon_sid, ticket=int(ticket or 0), wakeup_text=wakeup_text, reason=reason
    )
    signal_board_event()
    return {
        "ok": True,
        "woke": True,
        "mode": "cas_only",
        "scope_id": m_scope_id,
        "child_session": canon_sid,
        "wake_count": int(claimed.get("wake_count") or 1),
        **( {"one_turn": True} if is_one_turn else {}),
    }


def wake_teammate(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Wave 30.1A wrapper: dispatch the wake, then signal any sync wait waiter."""
    scope_id = ""
    if len(args) > 1:
        scope_id = str(args[1] or "")
    elif "scope_id" in kwargs:
        scope_id = str(kwargs.get("scope_id") or "")
    try:
        return _wake_teammate_impl(*args, **kwargs)
    finally:
        _notify_sync_wait(scope_id, reason="wake")


def _has_actionable_unread(unread: list[dict[str, Any]] | None, *, owners: set[str] | None = None) -> bool:
    """True only when unread messages contain a directive (steer/need_decision/verdict/etc.), never plain peer info chatter."""
    for m in unread or []:
        if _is_priority_directive(m, owners=owners):
            return True
    return False


def _should_suppress_terminal_step_wake(
    conn: Any,
    scope_id: str,
    child_session: str,
    step_id: int,
    *,
    scope: dict[str, Any] | None = None,
    reason: str = "",
    member: dict[str, Any] | None = None,
    ticket: int = 0,
) -> bool:
    """WAKE8-02: Never wake a finished/skipped/cancelled builder solely for peer info chatter.

    Checks the member's latest assigned step when ``step_id <= 0``. Exempts coordinator/lead
    roles and explicit reopen/reassign/steer wake reasons or newly-arrived directive messages.
    """
    if conn is None:
        return False
    m_obj = member if isinstance(member, dict) else (_bus.member_row(conn, scope_id, child_session) or {})
    if is_coordinator_role(str(m_obj.get("role_profile") or "")):
        return False
    rsn = str(reason or "").strip().lower()
    if rsn in ("reassigned", "retry", "reopen", "escalation_resolved", "direct_steer", "steer", "quota_fallback", "ping"):
        return False
    st_chk = _step_fetch(conn, scope_id, int(step_id)) if int(step_id or 0) > 0 else None
    if st_chk is None and int(step_id or 0) <= 0:
        with contextlib.suppress(Exception):
            alias_sids = tuple(dict.fromkeys(x for x in (child_session, str(m_obj.get("tip_session_id") or "")) if x))
            if alias_sids:
                ph_a = ",".join("?" for _ in alias_sids)
                row_l = conn.execute(
                    f"SELECT step_id, status FROM steps WHERE scope_id = ? AND child_session IN ({ph_a}) "
                    "ORDER BY (status IN ('pending', 'active', 'waiting', 'blocked', 'failed')) DESC, step_id DESC LIMIT 1",
                    (scope_id, *alias_sids),
                ).fetchone()
                if row_l is not None:
                    st_chk = {"step_id": int(row_l["step_id"]), "status": str(row_l["status"] or "")}
    if st_chk is None or str(st_chk.get("status") or "").strip().lower() not in ("done", "skipped", "cancelled", "canceled", "archived"):
        return False
    sc_obj = scope if isinstance(scope, dict) else (_bus.scope_get(conn, scope_id) or {})
    owners = _wake_owner_sessions(sc_obj)
    if int(ticket or 0) > 0:
        with contextlib.suppress(Exception):
            tk_row = conn.execute(
                "SELECT id, kind, sender_session, to_session FROM messages WHERE id = ? LIMIT 1",
                (int(ticket),),
            ).fetchone()
            if tk_row is not None and _is_priority_directive(dict(tk_row), owners=owners):
                return False
    unread_chk = _bus.unread_mentions_for(conn, scope_id, child_session, include_broadcast=False) or []
    return not _has_actionable_unread(unread_chk, owners=owners)


def _ticket_is_resolved(conn: Any, scope_id: str, *, ticket: int = 0, step_id: int = 0) -> bool:
    """Best-effort check via bus.is_ticket_resolved (returns False when unavailable)."""
    fn = getattr(_bus, "is_ticket_resolved", None)
    if not callable(fn):
        return False
    try:
        return bool(fn(conn, scope_id, ticket=int(ticket or 0), step_id=int(step_id or 0)))
    except Exception:
        return False


def replay_pending_wakes(conn: Any, root_swarm_id: str, *, ctx: Any = None) -> list[dict[str, Any]]:
    """Replay durable pending_wake=1 flags on waiting members after gateway restart."""
    if _SHUTTING_DOWN or not root_swarm_id:
        return []
    hydrate_aimd_state(conn)
    rows = conn.execute(
        "SELECT r.scope_id, r.child_session, r.role_name "
        "FROM roster r JOIN scopes s ON r.scope_id = s.scope_id "
        "WHERE s.root_swarm_id = ? AND s.state = 'open' AND s.closed_ts IS NULL "
        "AND r.state IN ('waiting', 'standby', 'idle', 'sleeping') "
        "AND COALESCE(r.pending_wake, 0) = 1 "
        "ORDER BY r.last_seen_ts ASC",
        (str(root_swarm_id),),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r["scope_id"])
        cs = str(r["child_session"])
        st_row = conn.execute(
            "SELECT step_id, name FROM steps WHERE scope_id = ? AND child_session = ? "
            "AND status IN ('pending', 'active', 'waiting') ORDER BY step_id DESC LIMIT 1",
            (sid, cs),
        ).fetchone()
        unread = _bus.unread_mentions_for(conn, sid, cs, include_broadcast=False)
        saved_pw = _kv_get(conn, sid, f"pending_wake:{cs}")
        saved_text = str(saved_pw.get("wakeup_text") or "").strip() if isinstance(saved_pw, dict) else ""
        saved_step_id = int(saved_pw.get("step_id") or 0) if isinstance(saved_pw, dict) else 0
        saved_ticket = int(saved_pw.get("ticket") or 0) if isinstance(saved_pw, dict) else 0
        saved_reason = str(saved_pw.get("reason") or "") if isinstance(saved_pw, dict) else ""
        st_id = int(st_row["step_id"]) if st_row is not None else saved_step_id
        # v0.36.1 (Bug #5B): suppress replay of already-resolved escalation tickets.
        if saved_ticket > 0 and saved_reason != "escalation_resolved" and _ticket_is_resolved(conn, sid, ticket=saved_ticket, step_id=st_id):
            with contextlib.suppress(Exception):
                _db_write(
                    conn,
                    lambda _sid=sid, _cs=cs: conn.execute(
                        "UPDATE roster SET pending_wake = 0 WHERE scope_id = ? AND child_session = ?",
                        (_sid, _cs),
                    ),
                )
            _clear_pending_wake_payload(conn, sid, cs)
            continue
        # Suppress stale assignment / peer info replays for steps that already reached a terminal state.
        saved_step_terminal = False
        if st_row is None and saved_step_id > 0:
            sv_row = conn.execute(
                "SELECT status FROM steps WHERE scope_id = ? AND step_id = ? LIMIT 1",
                (sid, saved_step_id),
            ).fetchone()
            if sv_row is not None and str(sv_row["status"] or "").strip().lower() in ("done", "skipped", "cancelled", "canceled", "archived"):
                saved_step_terminal = True
        sc_rp = _bus.scope_get(conn, sid) or {}
        has_actionable = _has_actionable_unread(unread, owners=_wake_owner_sessions(sc_rp))
        if (saved_step_terminal and not has_actionable) or (not st_id and not unread and not saved_text):
            with contextlib.suppress(Exception):
                _db_write(
                    conn,
                    lambda _sid=sid, _cs=cs: conn.execute(
                        "UPDATE roster SET pending_wake = 0 WHERE scope_id = ? AND child_session = ?",
                        (_sid, _cs),
                    ),
                )
            _clear_pending_wake_payload(conn, sid, cs)
            continue
        if saved_text:
            replay_text = saved_text
        else:
            parts = ["Resuming pending task after gateway restart."]
            if st_row is not None:
                parts.append(f"Task: {st_row['name'] or ''}")
            replay_text = " ".join(parts)
        wres = wake_teammate(
            str(root_swarm_id),
            sid,
            cs,
            replay_text,
            ctx=ctx,
            conn=conn,
            reason="gateway_restart_replay",
            step_id=st_id,
            ticket=saved_ticket,
            allow_stand_in=True,
            bypass_breaker=True,
        )
        if isinstance(wres, dict) and wres.get("ok") and not wres.get("deferred_cooldown") and not wres.get("queued_durable"):
            _clear_pending_wake_payload(conn, sid, cs)
        results.append(
            {
                "scope_id": sid,
                "child_session": cs,
                "step_id": st_id,
                "wakeup_text": replay_text,
                "wake": wres,
            }
        )
    return results


def _note_owner_notice(dedup_key: tuple[Any, ...] | None, res: Any) -> None:
    """Burn a wake ticket only when the wake actually went somewhere.

    ``notify_owner_or_wake`` used to reserve ``(root, ticket)`` *before* it tried to
    dispatch, so an attempt that neither woke, steered nor queued anything still blocked
    every later attempt for the same ticket — including the deliberate second attempt
    ``hive_post`` makes after an atomic reopen. The result was a pushback that reported
    ``ok`` + ``reopened`` with ``woke == []`` and delivered nothing.
    """
    if dedup_key is None or not isinstance(res, dict):
        return
    if not (res.get("woke") or res.get("steered") or res.get("queued")):
        return
    with _OWNER_NOTICE_LOCK:
        _RECENT_OWNER_NOTICES[dedup_key] = time.monotonic()


def _queue_pending_wake_durably(
    conn: Any,
    scope_id: str,
    child_session: str,
    *,
    wakeup_text: str,
    kind: str,
    step_id: int = 0,
    ticket: int = 0,
    by_session: str = "",
    reason: str = "",
) -> bool:
    """Persist ``pending_wake=1`` + the real wake text so a dispatch that lost its race is replayed.

    A wake can lose the roster CAS to another writer: the worker that parks a teammate
    after its turn, a watchdog sweep, or a concurrent wake. The message is already on the
    board, but nothing in this call would deliver it — so record the durable flag the
    watchdog/replay path drains instead of dropping the wake silently.
    """
    sc = str(scope_id or "").strip()
    cs = str(child_session or "").strip()
    if conn is None or not sc or not cs or not str(wakeup_text or "").strip():
        return False
    try:
        scope_now = _bus.scope_get(conn, sc) or {}
    except Exception:
        scope_now = {}
    if scope_now and (str(scope_now.get("state") or "") != "open" or scope_now.get("closed_ts")):
        # A durable wake is only replayable inside a live scope: a closed scope must fail
        # loudly instead of parking a flag nothing will ever drain.
        return False
    try:
        _db_write(
            conn,
            lambda: conn.execute(
                "UPDATE roster SET pending_wake = 1 WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                (sc, cs),
            ),
        )
    except Exception as exc:
        logger.debug("durable pending wake flag failed (%s / %s): %s", sc, cs, exc)
        return False
    with contextlib.suppress(Exception):
        _persist_pending_wake_payload(
            conn,
            sc,
            cs,
            wakeup_text=wakeup_text,
            kind=kind,
            step_id=int(step_id or 0),
            ticket=int(ticket or 0),
            by_session=by_session,
            reason=reason,
        )
    return True


# --------------------------------------------------------------------------- #
# Wave 29.1 — event-driven resumption retry queue
#
# A single resumption wake (owner/coordinator) could be lost when the local
# client briefly detached and inject_message refused. The durable queue retries
# at 0.5, 2, 5, 15 and 30 seconds, and flushes immediately when the owner
# re-attaches (pre_llm_call / explicit flush).
# --------------------------------------------------------------------------- #
RESUMPTION_RETRY_DELAYS_S: tuple[float, ...] = (0.5, 2.0, 5.0, 15.0, 30.0)
_RESUMPTION_LOCK = threading.RLock()
_RESUMPTION_RETRIES: dict[str, dict[str, Any]] = {}
_RESUMPTION_TIMERS: dict[str, threading.Timer] = {}
_RESUMPTION_RETRIES_MAX = 512


def _prune_resumption_retries_locked() -> None:
    """Keep _RESUMPTION_RETRIES bounded, dropping oldest exhausted entries first (LEAK-13)."""
    if len(_RESUMPTION_RETRIES) <= _RESUMPTION_RETRIES_MAX:
        return
    exhausted = sorted(
        (k for k, v in _RESUMPTION_RETRIES.items() if v.get("exhausted")),
        key=lambda k: float(_RESUMPTION_RETRIES[k].get("created_mono") or 0.0),
    )
    for k in exhausted:
        if len(_RESUMPTION_RETRIES) <= _RESUMPTION_RETRIES_MAX:
            break
        _cancel_resumption_timer_locked(k)
        _RESUMPTION_RETRIES.pop(k, None)
    while len(_RESUMPTION_RETRIES) > _RESUMPTION_RETRIES_MAX:
        oldest = next(iter(_RESUMPTION_RETRIES))
        _cancel_resumption_timer_locked(oldest)
        _RESUMPTION_RETRIES.pop(oldest, None)


def resumption_retry_delays_s() -> tuple[float, ...]:
    return tuple(RESUMPTION_RETRY_DELAYS_S)


def _resumption_key(scope_id: str, target: str, message: str) -> str:
    return f"{scope_id}|{target}|{hash(str(message or '')[:500])}"


def _resumption_entry_snapshot(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": str(entry.get("key") or ""),
        "root_swarm_id": str(entry.get("root_id") or ""),
        "scope_id": str(entry.get("scope_id") or ""),
        "target": str(entry.get("target") or ""),
        "attempt": int(entry.get("attempt") or 0),
        "attempts": len(RESUMPTION_RETRY_DELAYS_S),
        "delays_s": list(RESUMPTION_RETRY_DELAYS_S),
        "exhausted": bool(entry.get("exhausted")),
        "audience": str(entry.get("audience") or ""),
        "ticket": int(entry.get("ticket") or 0),
        "step_id": int(entry.get("step_id") or 0),
        "created_mono": float(entry.get("created_mono") or 0.0),
    }


def resumption_retry_snapshot() -> list[dict[str, Any]]:
    """Inspect the pending resumption retry queue (tests / status)."""
    with _RESUMPTION_LOCK:
        return [_resumption_entry_snapshot(e) for e in _RESUMPTION_RETRIES.values()]


def _cancel_resumption_timer_locked(key: str) -> None:
    timer = _RESUMPTION_TIMERS.pop(key, None)
    if timer is not None:
        with contextlib.suppress(Exception):
            timer.cancel()


def _schedule_resumption_retry_locked(key: str) -> None:
    entry = _RESUMPTION_RETRIES.get(key)
    if not entry or _SHUTTING_DOWN:
        return
    _cancel_resumption_timer_locked(key)
    idx = int(entry.get("attempt") or 0)
    if idx >= len(RESUMPTION_RETRY_DELAYS_S):
        entry["exhausted"] = True
        _prune_resumption_retries_locked()
        return
    _prune_resumption_retries_locked()
    delay = float(RESUMPTION_RETRY_DELAYS_S[idx])
    timer = threading.Timer(delay, _run_resumption_retry, args=(key,))
    timer.daemon = True
    _RESUMPTION_TIMERS[key] = timer
    timer.start()


def enqueue_resumption_retry(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    target_session: str,
    message: str,
    *,
    ctx: Any = None,
    audience: str = "",
    ticket: int = 0,
    board_seq: int = 0,
    step_id: int = 0,
    by_session: str = "",
    allow_closed: bool = False,
    bypass_dedup: bool = False,
) -> dict[str, Any]:
    """Queue a failed owner/coordinator resumption for timed retries + reattach flush."""
    sc = str(scope_id or "").strip()
    tgt = str(target_session or "").strip()
    text = str(message or "").strip()
    if not sc or not tgt or not text or _SHUTTING_DOWN:
        return {"queued": False, "reason": "invalid_or_shutting_down"}
    key = _resumption_key(sc, tgt, text)
    db_path = ""
    with contextlib.suppress(Exception):
        db_path = _db_for_scope_or_conn(conn, scope_id=sc, root_swarm_id=str(root_swarm_id or ""), session_id=tgt)
    with _RESUMPTION_LOCK:
        existing = _RESUMPTION_RETRIES.get(key)
        if existing is not None and not existing.get("exhausted"):
            return {**_resumption_entry_snapshot(existing), "queued": True, "already_queued": True}
        entry = {
            "key": key,
            "root_id": str(root_swarm_id or ""),
            "scope_id": sc,
            "target": tgt,
            "message": text,
            "ctx": ctx,
            "audience": str(audience or ""),
            "ticket": int(ticket or 0),
            "board_seq": int(board_seq or 0),
            "step_id": int(step_id or 0),
            "by_session": str(by_session or ""),
            "allow_closed": bool(allow_closed),
            "bypass_dedup": bool(bypass_dedup),
            "db_path": db_path,
            "attempt": 0,
            "exhausted": False,
            "created_mono": time.monotonic(),
        }
        _RESUMPTION_RETRIES[key] = entry
        _schedule_resumption_retry_locked(key)
        snap = _resumption_entry_snapshot(entry)
        snap["queued"] = True
        snap["next_delay_s"] = float(RESUMPTION_RETRY_DELAYS_S[0])
        return snap


def _attempt_resumption_delivery(conn: Any, entry: dict[str, Any], *, ctx: Any = None) -> dict[str, Any]:
    """Try one delivery for a queued resumption (member wake first, else owner inject)."""
    root_id = str(entry.get("root_id") or "")
    sc = str(entry.get("scope_id") or "")
    target = str(entry.get("target") or "")
    message = str(entry.get("message") or "")
    e_ticket = int(entry.get("ticket") or 0)
    e_step_id = int(entry.get("step_id") or 0)
    e_aud = str(entry.get("audience") or "")
    ctx_use = ctx if ctx is not None else entry.get("ctx")
    # v0.36.1 (Bug #5B): drop stale escalation resumptions once the ticket/step escalation is resolved.
    if (
        (e_ticket > 0 and e_aud != "escalation_resolved")
        or (e_step_id > 0 and "escalation" in e_aud.lower() and e_aud != "escalation_resolved")
    ) and _ticket_is_resolved(conn, sc, ticket=e_ticket, step_id=e_step_id):
        return {"delivered": False, "skipped": "ticket_resolved", "mode": "suppressed", "target": target}
    member = None
    with contextlib.suppress(Exception):
        member = (
            _bus.roster_find_in_tree(conn, root_id or sc, target)
            if target else None
        )
    if member is not None:
        res = wake_teammate(
            root_id or sc,
            str(member.get("scope_id") or sc),
            str(member.get("child_session") or target),
            message,
            ctx=ctx_use,
            conn=conn,
            by_session=str(entry.get("by_session") or ""),
            reason=str(entry.get("audience") or "resumption_retry"),
            ticket=int(entry.get("ticket") or 0),
            step_id=int(entry.get("step_id") or 0),
            bypass_breaker=True,
            reassign_step=False,
        )
        ok = bool(isinstance(res, dict) and (res.get("woke") or res.get("steered") or res.get("queued")))
        return {"delivered": ok, "mode": "wake_teammate", "wake": res}
    # Owner/primary local session: inject directly when the client is attached.
    if _is_scope_stopped_by_user(sc, conn=conn):
        return {"delivered": False, "skipped": "scope_stopped_by_user", "mode": "inject_message", "target": target}
    if ctx_use is not None and hasattr(ctx_use, "inject_message"):
        notice = message
        if not notice.startswith(("[System note: swarm", "[swarm-notice ", "<!-- swarm ")):
            notice = f"[System note: swarm scope={sc} kind=resumption_retry]\n{message}"
        try:
            res_inj = ctx_use.inject_message(notice, session_key=target)
            injected = True if res_inj is None else bool(res_inj)
        except Exception:
            injected = False
        return {"delivered": injected, "mode": "inject_message", "target": target}
    return {"delivered": False, "mode": "no_transport", "target": target}


def _run_resumption_retry(key: str) -> None:
    with _RESUMPTION_LOCK:
        _RESUMPTION_TIMERS.pop(key, None)
        entry = dict(_RESUMPTION_RETRIES.get(key) or {})
    if not entry or _SHUTTING_DOWN:
        return
    rc = None
    rc_close = False
    delivered = False
    try:
        rc, rc_close = _connect_for_scope(str(entry.get("db_path") or ""))
        sc_row = _bus.scope_get(rc, str(entry.get("scope_id") or "")) or {}
        if _is_scope_stopped_by_user(str(entry.get("scope_id") or ""), sc_row):
            with _RESUMPTION_LOCK:
                _RESUMPTION_RETRIES.pop(key, None)
            return
        if not entry.get("allow_closed") and (str(sc_row.get("state") or "") != "open" or sc_row.get("closed_ts")):
            with _RESUMPTION_LOCK:
                _RESUMPTION_RETRIES.pop(key, None)
            return
        _r_ticket = int(entry.get("ticket") or 0)
        _r_step = int(entry.get("step_id") or 0)
        _r_aud = str(entry.get("audience") or "")
        if (
            (_r_ticket > 0 and _r_aud != "escalation_resolved")
            or (_r_step > 0 and "escalation" in _r_aud.lower() and _r_aud != "escalation_resolved")
        ) and _ticket_is_resolved(rc, str(entry.get("scope_id") or ""), ticket=_r_ticket, step_id=_r_step):
            with _RESUMPTION_LOCK:
                _cancel_resumption_timer_locked(key)
                _RESUMPTION_RETRIES.pop(key, None)
            return
        attempt = _attempt_resumption_delivery(rc, entry)
        delivered = bool(attempt.get("delivered"))
    except Exception as exc:
        logger.debug("resumption retry attempt failed (%s): %s", key, exc)
    finally:
        if rc_close and rc is not None:
            with contextlib.suppress(Exception):
                rc.close()
    with _RESUMPTION_LOCK:
        cur = _RESUMPTION_RETRIES.get(key)
        if cur is None:
            return
        if delivered:
            _cancel_resumption_timer_locked(key)
            _RESUMPTION_RETRIES.pop(key, None)
            return
        cur["attempt"] = int(cur.get("attempt") or 0) + 1
        if int(cur["attempt"]) >= len(RESUMPTION_RETRY_DELAYS_S):
            cur["exhausted"] = True
            _cancel_resumption_timer_locked(key)
        else:
            _schedule_resumption_retry_locked(key)


def flush_resumption_retries(
    conn: Any,
    root_swarm_id: str = "",
    *,
    ctx: Any = None,
    scope_id: str = "",
) -> list[dict[str, Any]]:
    """Immediately retry queued resumptions (called when the owner re-attaches)."""
    if _SHUTTING_DOWN or conn is None:
        return []
    root = str(root_swarm_id or "").strip()
    sc_filter = str(scope_id or "").strip()
    with _RESUMPTION_LOCK:
        keys = [
            k for k, e in _RESUMPTION_RETRIES.items()
            if (not root or str(e.get("root_id") or "") == root or str(e.get("scope_id") or "") == root)
            and (not sc_filter or str(e.get("scope_id") or "") == sc_filter)
        ]
    results: list[dict[str, Any]] = []
    for key in keys:
        with _RESUMPTION_LOCK:
            entry = dict(_RESUMPTION_RETRIES.get(key) or {})
        if not entry:
            continue
        attempt = _attempt_resumption_delivery(conn, entry, ctx=ctx)
        delivered = bool(attempt.get("delivered"))
        with _RESUMPTION_LOCK:
            cur = _RESUMPTION_RETRIES.get(key)
            if cur is not None and delivered:
                _cancel_resumption_timer_locked(key)
                _RESUMPTION_RETRIES.pop(key, None)
            elif cur is not None and not delivered:
                # Flush failed (still detached): keep/advance the timed retry schedule.
                cur["attempt"] = max(int(cur.get("attempt") or 0), 0)
        results.append(
            {
                "key": key,
                "scope_id": str(entry.get("scope_id") or ""),
                "target": str(entry.get("target") or ""),
                "delivered": delivered,
                "mode": attempt.get("mode"),
            }
        )
    if any(r["delivered"] for r in results):
        signal_board_event()
    return results


def cancel_resumption_retries_for_ticket(scope_id: str, *, ticket: int = 0, step_id: int = 0) -> int:
    """Drop pending resumption retries tied to a resolved escalation ticket or step."""
    sc = str(scope_id or "").strip()
    tid = int(ticket or 0)
    sid = int(step_id or 0)
    if not sc or (tid <= 0 and sid <= 0):
        return 0
    with _RESUMPTION_LOCK:
        keys: list[str] = []
        for k, e in _RESUMPTION_RETRIES.items():
            if str(e.get("scope_id") or "") != sc:
                continue
            et = int(e.get("ticket") or 0)
            es = int(e.get("step_id") or 0)
            ea = str(e.get("audience") or "").lower()
            if tid > 0 and et == tid:
                keys.append(k)
            elif sid > 0 and es == sid and (et > 0 or "escalation" in ea):
                keys.append(k)
        for key in keys:
            _cancel_resumption_timer_locked(key)
            _RESUMPTION_RETRIES.pop(key, None)
        return len(keys)


def cancel_resumption_retries(scope_id: str = "", root_swarm_id: str = "") -> int:
    """Drop pending resumption retries for a scope/root that closed or reopened.

    A resumption queued before a close must never fire after the scope reopens: the
    delivery would wake a seat for work that no longer exists in that lifecycle.
    """
    sc = str(scope_id or "").strip()
    root = str(root_swarm_id or "").strip()
    if not sc and not root:
        return 0
    with _RESUMPTION_LOCK:
        keys = [
            k
            for k, e in _RESUMPTION_RETRIES.items()
            if (sc and str(e.get("scope_id") or "") == sc)
            or (sc and str(e.get("root_id") or "") == sc)
            or (root and str(e.get("root_id") or "") == root)
            or (root and str(e.get("scope_id") or "") == root)
        ]
        for key in keys:
            _cancel_resumption_timer_locked(key)
            _RESUMPTION_RETRIES.pop(key, None)
        return len(keys)


def reset_resumption_retries_for_tests() -> int:
    """Cancel timers and clear the resumption retry queue (test isolation)."""
    with _RESUMPTION_LOCK:
        for key in list(_RESUMPTION_TIMERS):
            _cancel_resumption_timer_locked(key)
        n = len(_RESUMPTION_RETRIES)
        _RESUMPTION_RETRIES.clear()
        return n


_SEAT_RESUME_LOCK = threading.Lock()
_RECENT_SEAT_RESUMES: dict[tuple[Any, ...], float] = {}
SEAT_RESUME_COALESCE_S = 15.0
_SEAT_STOP_NOTIFIED: dict[tuple[str, str], float] = {}


def mark_seat_stop_notified(scope_id: str, seat_session: str) -> None:
    """Record that the stop hook notified Primary/coordinator for this seat turn (v0.35 L2)."""
    sc = str(scope_id or "").strip()
    sid = str(seat_session or "").strip()
    if not (sc and sid):
        return
    now_m = time.monotonic()
    with _SEAT_RESUME_LOCK:
        if len(_SEAT_STOP_NOTIFIED) > 512:
            for k_old in [k for k, ts in _SEAT_STOP_NOTIFIED.items() if now_m - ts > 120.0]:
                _SEAT_STOP_NOTIFIED.pop(k_old, None)
            while len(_SEAT_STOP_NOTIFIED) > 512:
                _SEAT_STOP_NOTIFIED.pop(next(iter(_SEAT_STOP_NOTIFIED)), None)
        _SEAT_STOP_NOTIFIED[(sc, sid)] = now_m


def was_seat_stop_notified(scope_id: str, seat_session: str, *, within_s: float = 30.0) -> bool:
    """True when ``seat_stop`` already notified Primary/coordinator recently for *(scope_id, seat_session)*."""
    sc = str(scope_id or "").strip()
    sid = str(seat_session or "").strip()
    if not (sc and sid):
        return False
    with _SEAT_RESUME_LOCK:
        ts = _SEAT_STOP_NOTIFIED.get((sc, sid))
    return ts is not None and (time.monotonic() - ts) <= float(within_s)


def resume_coordinator_after_seat(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    *,
    seat_session: str = "",
    seat_name: str = "",
    step_id: int = 0,
    status: str = "",
    summary: str = "",
    reason: str = "seat_progress",
    ctx: Any = None,
) -> dict[str, Any]:
    """Wake/resume the scope's coordinator (or owner) after a spawned seat finishes or progresses.

    A coordinator's turn may end while a seat is still running (oneshot/parked). When that seat
    later reports progress or stops, nothing else in the runner owns the next coordination turn:
    this helper targets the live coordinator member first, then the scope owner, and falls back
    to a direct host injection when no persistent runner is available. Idempotent per
    (scope, seat, step, status/summary) inside a short coalesce window so the stop hook and the
    runner turn-boundary fallback do not double-wake.
    """
    sc = str(scope_id or "").strip()
    if conn is None or not sc:
        return {"ok": False, "woke": False, "error": "scope_id required"}
    scope = _bus.scope_get(conn, sc) or {}
    root_id = str(root_swarm_id or scope.get("root_swarm_id") or sc).strip()
    root_scope = _bus.scope_get(conn, root_id) if root_id and root_id != sc else scope
    if (
        str(scope.get("state") or "") != "open"
        or scope.get("closed_ts")
        or (root_scope and (root_scope.get("state") == "closed" or root_scope.get("closed_ts")))
    ):
        return {"ok": False, "woke": False, "skipped": "scope_closed", "scope_id": sc}
    seat_sid = str(seat_session or "").strip()
    seat_lbl = str(seat_name or "").strip()
    status_txt = str(status or "").strip() or ("finished" if reason == "seat_stop" else "update")
    summary_txt = _clip(str(summary or "").strip(), 500)
    # v0.35 L2: coalesce duplicate resumes per (scope_id, seat_session) across 15s and let the
    # authoritative stop hook (seat_stop) supersede turn_end/seat_progress without ever letting
    # an earlier seat_progress suppress the final seat_stop notification.
    rsn_norm = str(reason or "").strip().lower()
    sig = (sc, seat_sid)
    now_m = time.monotonic()
    with _SEAT_RESUME_LOCK:
        stale = [
            k for k, v in _RECENT_SEAT_RESUMES.items()
            if now_m - (float(v[0]) if isinstance(v, tuple) else float(v)) > SEAT_RESUME_COALESCE_S * 4
        ]
        for k_old in stale:
            _RECENT_SEAT_RESUMES.pop(k_old, None)
        if len(_RECENT_SEAT_RESUMES) > 512:
            for k_old in list(_RECENT_SEAT_RESUMES)[:128]:
                _RECENT_SEAT_RESUMES.pop(k_old, None)
        prev = _RECENT_SEAT_RESUMES.get(sig)
        if prev is not None:
            prev_ts = float(prev[0]) if isinstance(prev, tuple) else float(prev)
            prev_rsn = str(prev[1]) if isinstance(prev, tuple) and len(prev) > 1 else ""
            if (now_m - prev_ts) < SEAT_RESUME_COALESCE_S:
                # Allow an authoritative seat_stop to break through an earlier seat_progress/turn_end,
                # while still coalescing duplicate seat_stop or turn_end after seat_stop.
                if not (rsn_norm == "seat_stop" and prev_rsn != "seat_stop"):
                    return {"ok": True, "woke": False, "coalesced": True, "reason": "coalesced_seat_resume", "scope_id": sc}
        _RECENT_SEAT_RESUMES[sig] = (now_m, rsn_norm)
        if rsn_norm == "seat_stop":
            _SEAT_STOP_NOTIFIED[(sc, seat_sid)] = now_m

    coord = None
    try:
        coord = conn.execute(
            "SELECT * FROM roster WHERE scope_id=? AND lower(COALESCE(role_profile,'')) IN ('coordinator','lead') "
            "AND state!='retired' AND child_session!=? "
            "ORDER BY (state IN ('waiting','idle','sleeping','error','dormant','active')) DESC, started_ts DESC LIMIT 1",
            (sc, seat_sid),
        ).fetchone()
        coord = dict(coord) if coord is not None else None
    except Exception:
        coord = None
    coord_cs = str((coord or {}).get("child_session") or "").strip()
    if coord_cs.startswith(("spawning:", "pending-")):
        coord_cs = ""
    if not seat_lbl:
        try:
            srow = conn.execute(
                "SELECT role_name FROM roster WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?)) LIMIT 1",
                (sc, seat_sid, seat_sid),
            ).fetchone()
            seat_lbl = str(srow["role_name"] or "") if srow is not None else ""
        except Exception:
            seat_lbl = ""
    seat_lbl = seat_lbl or (seat_sid[-8:] if seat_sid else "seat")
    lead_lbl = str((coord or {}).get("role_name") or "coordinator")
    owner_sid = str(scope.get("owner_session") or (root_scope or {}).get("owner_session") or "").strip()
    _is_exception_status = status_txt.lower() in ("failed", "blocked", "error", "frozen", "need_decision", "decision")
    _lp_ws = _json_loads(scope.get("loop_spec_json"), {})
    _baton_explicit = isinstance(_lp_ws, dict) and bool(_lp_ws.get("baton_engine"))
    _is_baton_managed = _baton_explicit or (
        not coord_cs
        and not (isinstance(_lp_ws, dict) and _lp_ws.get("baton_engine") is False)
        and str(scope.get("tier") or "B").upper() in ("B", "C")
    )
    if _is_exception_status:
        _next_action_note = (
            " Inspect the failure/blocker evidence, decide whether to retry, unblock, reassign, or escalate, and proceed once resolved."
        )
    elif _is_baton_managed:
        _next_action_note = (
            " Automatic handoff is active — no polling or manual dispatch is needed; wait for completion or a blocker notice."
        )
    else:
        _next_action_note = (
            " Review the submitted output, confirm acceptance criteria, and dispatch the next ready step (or close the scope once all required work is verified)."
        )
    body_core = (
        f"Teammate @{seat_lbl} {'finished' if reason == 'seat_stop' else 'made progress'} ({status_txt})"
        + (f" on step #{int(step_id)}" if int(step_id or 0) > 0 else "")
        + (f": {summary_txt}" if summary_txt else ".")
        + _next_action_note
    )

    if coord_cs and coord_cs != seat_sid:
        sc_live = _bus.scope_get(conn, sc) or {}
        if str(sc_live.get("state") or "") != "open" or sc_live.get("closed_ts"):
            return {"ok": False, "woke": False, "skipped": "scope_closed", "scope_id": sc}
        msg = f"@{lead_lbl} {body_core}"
        res = wake_teammate(
            root_id,
            str((coord or {}).get("scope_id") or sc),
            coord_cs,
            msg,
            ctx=ctx,
            conn=conn,
            by_session=seat_sid,
            reason=reason,
            step_id=0,
            bypass_breaker=True,
            reassign_step=False,
        )
        if isinstance(res, dict) and res.get("mode") == "cas_only" and ctx is not None and hasattr(ctx, "inject_message"):
            notice = f"[System note: swarm scope={sc} kind=coordinator_resume]\n{msg}"
            try:
                injected = ctx.inject_message(notice, session_key=coord_cs)
                if injected is None or bool(injected):
                    res.update({"woke": True, "mode": "inject_message_fallback", "target": coord_cs})
            except Exception:
                pass
        if (
            isinstance(res, dict)
            and not (res.get("woke") or res.get("steered") or res.get("queued"))
            and not res.get("paused")
        ):
            qres = enqueue_resumption_retry(
                conn,
                root_id,
                sc,
                coord_cs,
                msg,
                ctx=ctx,
                audience="coordinator",
                step_id=int(step_id or 0),
                by_session=seat_sid,
            )
            if qres.get("queued"):
                res.update(
                    {
                        "retry_queued": True,
                        "retry_attempts": qres.get("attempts") or 5,
                        "retry_next_delay_s": qres.get("next_delay_s"),
                    }
                )
        signal_board_event()
        return {**res, "coordinator": True, "target": coord_cs, "seat": seat_sid, "scope_id": sc}

    if owner_sid and owner_sid != seat_sid:
        if _sync_wait_active(sc):
            _notify_sync_wait(sc, reason="seat_finished")
            signal_board_event()
            return {
                "ok": True,
                "woke": False,
                "skipped": "sync_wait_active",
                "coordinator": True,
                "target": owner_sid,
                "seat": seat_sid,
                "scope_id": sc,
            }
        is_root = not scope.get("parent_scope_id")
        sc_live_own = _bus.scope_get(conn, sc) or {}
        if str(sc_live_own.get("state") or "") != "open" or sc_live_own.get("closed_ts"):
            return {"ok": False, "woke": False, "skipped": "scope_closed", "scope_id": sc}
        label = "primary" if is_root else "coordinator"
        msg = f"@{label} {body_core}"
        res = notify_owner_or_wake(
            conn,
            root_id,
            sc,
            owner_sid,
            msg,
            ctx=ctx,
            audience=("primary" if is_root else "coordinator"),
            step_id=int(step_id or 0),
            by_session=seat_sid,
        )
        return {**res, "coordinator": True, "target": owner_sid, "seat": seat_sid, "scope_id": sc}

    return {"ok": True, "woke": False, "skipped": "no_target", "scope_id": sc}


def _notify_owner_or_wake_impl(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    target_session: str,
    message: str,
    *,
    ctx: Any = None,
    audience: str = "",
    ticket: int = 0,
    board_seq: int = 0,
    step_id: int = 0,
    by_session: str = "",
    allow_closed: bool = False,
    bypass_dedup: bool = False,
    one_turn: bool = False,
    _skip_retry_queue: bool = False,
) -> dict[str, Any]:
    """Wake target across the root_swarm_id tree (never silently dropping child-coord inject_message)."""
    scope = (_bus.scope_get(conn, scope_id) or {}) if scope_id else {}
    root_id = str(root_swarm_id or scope.get("root_swarm_id") or scope_id).strip()
    root_scope = _bus.scope_get(conn, root_id) if root_id and root_id != scope_id else scope
    if not allow_closed and (
        scope.get("state") == "closed"
        or scope.get("closed_ts")
        or (root_scope and (root_scope.get("state") == "closed" or root_scope.get("closed_ts")))
    ):
        return {"ok": False, "woke": False, "skipped": "scope_closed"}

    if _is_scope_stopped_by_user(scope_id, scope, root_scope):
        return {"ok": True, "woke": False, "skipped": "scope_stopped_by_user"}

    if audience == "human" or target_session == "human":
        signal_board_event()
        return {"ok": True, "woke": False, "audience": "human"}

    resolved_target = str(target_session or "").strip()
    if resolved_target.lstrip("@").lower() in ("owner", "primary"):
        resolved_target = str((root_scope or {}).get("owner_session") or "")

    ticket_int = int(ticket or 0)
    bseq = int(board_seq or 0) or (_board_seq_for(conn, ticket_int) if ticket_int > 0 else 0)
    dedup_key: tuple[str, int, str] | None = None
    if ticket_int > 0 and not bypass_dedup:
        # One ticket may legitimately notify several action-mention targets; dedupe is per target.
        dedup_key = (root_id or scope_id, ticket_int, resolved_target)
        now_ts = time.monotonic()
        with _OWNER_NOTICE_LOCK:
            if len(_RECENT_OWNER_NOTICES) > 512:
                stale = [k for k, ts in _RECENT_OWNER_NOTICES.items() if now_ts - ts > 300.0]
                for k in stale:
                    _RECENT_OWNER_NOTICES.pop(k, None)
            prev_ts = _RECENT_OWNER_NOTICES.get(dedup_key)
            if prev_ts is not None and (now_ts - prev_ts) < 300.0:
                return {"ok": True, "woke": False, "deduped": True, "ticket": ticket_int, "board_seq": bseq}
            # The ticket is reserved only once a wake really went out (see _note_owner_notice):
            # a ticket that neither woke, steered nor queued must stay retryable.

    # Unified coordinator/owner wake coalescing per (scope_id, resolved_target) — prevents
    # 10-20s wake storms when multiple senders or stale unread directives fire repeatedly.
    member = (
        _bus.roster_find_in_tree(conn, root_id, resolved_target)
        if root_id and resolved_target
        else _bus.roster_find_by_session(conn, scope_id, resolved_target)
    )
    if member is None and resolved_target and conn is not None:
        with contextlib.suppress(Exception):
            _warm = pick_warm_wake_target(
                conn, scope_id or root_id, target=resolved_target
            )
            if _warm is not None and isinstance(_warm.get("member"), dict) and _warm["member"]:
                member = _warm["member"]

    is_coord_target = bool(member is not None and is_coordinator_role(str(member.get("role_profile") or "")))
    is_coord_audience = is_coord_target or str(audience or "").strip().lower() in ("coordinator", "lead")
    prev_dir_seq_before = 0
    # GBA-09: record delivered directive seq on ticketed wakes so subsequent unticketed wakes
    # do not see the already-dispatched directive as newer and bypass coalescing.
    if ticket_int > 0 and resolved_target and is_coord_audience:
        c_key_tkt = (scope_id, resolved_target)
        now_tkt = time.monotonic()
        with _COORD_WAKE_LOCK:
            if len(_RECENT_COORD_WAKES) > 512:
                for k_old in [
                    k for k, v in _RECENT_COORD_WAKES.items()
                    if now_tkt - float(v.get("ts") or 0.0) > COORD_WAKE_COALESCE_WINDOW_S * 4
                ]:
                    _RECENT_COORD_WAKES.pop(k_old, None)
            prev_tkt = _RECENT_COORD_WAKES.get(c_key_tkt)
            prev_d_tkt = int((prev_tkt or {}).get("dir_seq") or 0)
            prev_dir_seq_before = max(prev_d_tkt, ticket_int)
            _RECENT_COORD_WAKES[c_key_tkt] = {
                "ts": now_tkt,
                "dir_seq": max(prev_d_tkt, ticket_int),
            }
    if not bypass_dedup and ticket_int <= 0 and resolved_target and conn is not None and is_coord_audience:
        c_key = (scope_id, resolved_target)
        now_m = time.monotonic()
        owners_cw = _wake_owner_sessions(scope)
        last_wseq = int((member or {}).get("last_wake_seq") or 0)
        newest_dir_seq = 0
        with contextlib.suppress(Exception):
            if member is not None:
                m_unread_cw = _bus.unread_mentions_for(conn, str(member["scope_id"]), str(member["child_session"]), include_broadcast=False) or []
                for m_cw in m_unread_cw:
                    mid_cw = int(m_cw.get("id") or 0)
                    if mid_cw > last_wseq and _is_priority_directive(m_cw, owners=owners_cw):
                        if mid_cw > newest_dir_seq:
                            newest_dir_seq = mid_cw
        is_urgent_steer = str(audience or "").strip().lower() in ("steer", "direct_steer", "urgent")
        with _COORD_WAKE_LOCK:
            if len(_RECENT_COORD_WAKES) > 512:
                for k_old in [
                    k for k, v in _RECENT_COORD_WAKES.items()
                    if now_m - float(v.get("ts") or 0.0) > COORD_WAKE_COALESCE_WINDOW_S * 4
                ]:
                    _RECENT_COORD_WAKES.pop(k_old, None)
            prev_cw = _RECENT_COORD_WAKES.get(c_key)
            prev_dir_seq = int((prev_cw or {}).get("dir_seq") or 0)
            prev_dir_seq_before = prev_dir_seq
            has_newer_dir = newest_dir_seq > max(last_wseq, prev_dir_seq)
            if (
                prev_cw is not None
                and not is_urgent_steer
                and not has_newer_dir
                and (now_m - float(prev_cw.get("ts") or 0.0)) < COORD_WAKE_COALESCE_WINDOW_S
            ):
                return {
                    "ok": True,
                    "woke": False,
                    "coalesced": True,
                    "reason": "coalesced_coordinator_wake",
                    "scope_id": scope_id,
                    "target": resolved_target,
                    "board_seq": bseq,
                }
            _RECENT_COORD_WAKES[c_key] = {"ts": now_m, "dir_seq": max(prev_dir_seq, newest_dir_seq)}

    if member is not None:
        # FRIC-07: batch repeated coordinator wakes inside one quiet window; only a genuinely
        # newer unread directive (id > max(last_wake_seq, prior dir_seq)) may bypass coalescing.
        if (
            not bypass_dedup
            and ticket_int <= 0
            and str(audience or "").strip().lower() not in ("steer", "direct_steer", "urgent")
            and conn is not None
            and is_coord_target
        ):
            def _has_new_directive_cw() -> bool:
                lw_c = int(member.get("last_wake_seq") or 0)
                floor_d = max(lw_c, prev_dir_seq_before)
                owners_c = _wake_owner_sessions(scope)
                for mm in _bus.unread_mentions_for(conn, str(member["scope_id"]), str(member["child_session"]), include_broadcast=False) or []:
                    mid_c = int(mm.get("id") or 0)
                    if mid_c > floor_d and _is_priority_directive(mm, owners=owners_c):
                        return True
                return False

            coalesce, why = _cross_wake_should_coalesce(
                scope_id,
                resolved_target,
                by_session or "system",
                priority_probe=_has_new_directive_cw,
            )
            if coalesce:
                return {
                    "ok": True,
                    "woke": False,
                    "coalesced": True,
                    "reason": why,
                    "scope_id": scope_id,
                    "target": resolved_target,
                    "board_seq": bseq,
                }
        res = wake_teammate(
            root_id,
            str(member["scope_id"]),
            str(member["child_session"]),
            message,
            ctx=ctx,
            conn=conn,
            by_session=by_session,
            reason=audience or "notify",
            ticket=ticket_int,
            step_id=int(step_id or 0),
            bypass_breaker=True,
            reassign_step=False,
            one_turn=bool(one_turn),
        )
        if (
            not _skip_retry_queue
            and isinstance(res, dict)
            and not (res.get("woke") or res.get("steered") or res.get("queued"))
            and not res.get("paused")
        ):
            qres = enqueue_resumption_retry(
                conn,
                root_id,
                scope_id,
                resolved_target,
                message,
                ctx=ctx,
                audience=audience or "notify",
                ticket=ticket_int,
                board_seq=bseq,
                step_id=int(step_id or 0),
                by_session=by_session,
                allow_closed=allow_closed,
                bypass_dedup=bypass_dedup,
            )
            if isinstance(res, dict) and qres.get("queued"):
                res = {**res, "retry_queued": True, "retry_attempts": qres.get("attempts") or 5, "retry_next_delay_s": qres.get("next_delay_s")}
        _note_owner_notice(dedup_key, res)
        return res

    route_key = (
        str(_json_loads((scope or {}).get("loop_spec_json"), {}).get("owner_route_key") or "").strip()
        or str(_json_loads((root_scope or {}).get("loop_spec_json"), {}).get("owner_route_key") or "").strip()
    )
    root_owner = str((root_scope or {}).get("owner_session") or "")
    dest = route_key or resolved_target or root_owner
    if dest.lstrip("@").lower() in ("owner", "primary"):
        dest = route_key or root_owner
    is_final_closed = bool(
        allow_closed
        and (
            scope.get("state") == "closed"
            or scope.get("closed_ts")
            or (root_scope and (root_scope.get("state") == "closed" or root_scope.get("closed_ts")))
        )
    )
    if message.startswith(("[System note: swarm", "[swarm-notice ", "<!-- swarm ")):
        notice_body = message
        if is_final_closed and notice_body.startswith("[System note: swarm"):
            hdr_end = notice_body.find("]")
            if hdr_end != -1:
                hdr = notice_body[:hdr_end]
                extra_toks: list[str] = []
                if ticket_int > 0 and "msg_id=" not in hdr and "id=" not in hdr:
                    extra_toks.append(f"msg_id={ticket_int}")
                if "final=" not in hdr:
                    extra_toks.append("final=1")
                if extra_toks:
                    notice_body = hdr + " " + " ".join(extra_toks) + notice_body[hdr_end:]
    else:
        meta_parts = [f"scope={scope_id}"]
        if ticket_int > 0:
            meta_parts.append(f"msg_id={ticket_int}")
        if is_final_closed:
            meta_parts.append("final=1")
        notice_body = f"[System note: swarm {' '.join(meta_parts)}]\n{message}".strip()
    if _is_scope_stopped_by_user(scope_id, scope, root_scope, conn=conn):
        return {"ok": True, "woke": False, "skipped": "scope_stopped_by_user"}
    injected = False
    if ctx is not None and hasattr(ctx, "inject_message") and dest:
        with contextlib.suppress(Exception):
            res_inj = ctx.inject_message(notice_body, session_key=dest)
            injected = True if res_inj is None else bool(res_inj)
    if injected and dest:
        # Wave 29.0: owner/coordinator wake resumption idle gap (only when wake_teammate did not).
        try:
            _rec_gap = getattr(_bus, "finops_record_wake_idle_gap", None)
            if callable(_rec_gap):
                _aud = str(audience or "").strip().lower()
                _rec_gap(
                    conn,
                    scope_id,
                    dest,
                    role=("coordinator" if _aud in ("coordinator", "primary", "") else _aud),
                    role_profile=("coordinator" if _aud in ("coordinator", "primary", "") else ""),
                    now=time.time(),
                )
        except Exception as exc:
            logger.debug("finops owner idle gap skipped (%s): %s", scope_id, exc)
    signal_board_event()
    inj_res = {"ok": True, "woke": injected, "mode": "inject_message", "target": dest, "board_seq": bseq}
    if not injected and dest and not _skip_retry_queue:
        qres = enqueue_resumption_retry(
            conn,
            root_id,
            scope_id,
            resolved_target or dest,
            message,
            ctx=ctx,
            audience=audience or "notify",
            ticket=ticket_int,
            board_seq=bseq,
            step_id=int(step_id or 0),
            by_session=by_session,
            allow_closed=allow_closed,
            bypass_dedup=bypass_dedup,
        )
        if qres.get("queued"):
            inj_res.update(
                {
                    "retry_queued": True,
                    "retry_attempts": qres.get("attempts") or 5,
                    "retry_next_delay_s": qres.get("next_delay_s"),
                }
            )
    _note_owner_notice(dedup_key, inj_res)
    return inj_res


def notify_owner_or_wake(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Wave 30.1A wrapper: notify/wake a target, then signal any sync wait waiter."""
    scope_id = ""
    if len(args) > 2:
        scope_id = str(args[2] or "")
    elif "scope_id" in kwargs:
        scope_id = str(kwargs.get("scope_id") or "")
    try:
        return _notify_owner_or_wake_impl(*args, **kwargs)
    finally:
        _notify_sync_wait(scope_id, reason="notify")


# --------------------------------------------------------------------------- #
# v25.1 Wave 1.3 -- event-driven claim wait dispatcher
#
# A worker whose paths are leased by another lane parks instead of burning turns.
# The bus publishes ``claim.released`` / ``claim.expired`` on EVENT_HUB from a single
# release choke point (``_bus.claims._log_claim_history``); this one process-wide
# thread wakes on that event, acquires the lease for the waiter inside a single write
# transaction, and wakes the parked teammate with the outcome.  With an empty queue
# the thread blocks on the hub event with no timeout at all -- there is no idle
# SQLite polling.  The bounded safety interval is a cross-process reconciliation for
# a release performed by *another* process, not a poll loop.
# --------------------------------------------------------------------------- #
CLAIM_WAIT_EVENTS = frozenset({"claim.released", "claim.expired"})
CLAIM_WAIT_SILENT_REASONS = frozenset({"scope_closed", "waiter_gone", "step_settled"})
CLAIM_WAIT_SAFETY_S = 60.0
CLAIM_WAIT_MIN_TICK_S = 0.05

_CLAIM_WAIT_LOCK = threading.Lock()
_CLAIM_WAIT_DISPATCHER: Any = None


def _claim_wait_text(kind: str, rec: dict[str, Any], scope_id: str, holder_label: str) -> str:
    items = [str(i) for i in (rec.get("items") or [rec.get("item") or ""]) if str(i or "").strip()]
    joined = ", ".join(items) or "the requested path"
    if kind == "fulfilled":
        return (
            f"Lease acquired: {joined} is now yours (the previous holder released it). "
            "Re-read the files before editing; a peer may have changed them since you last ran."
        )
    return (
        f"Claim wait timed out: {joined} is still leased by {holder_label or 'another lane'} "
        f"in scope {scope_id}. Do not write those paths. Continue with the paths you hold, "
        "or ask @coordinator to reassign the task."
    )


class ClaimWaitDispatcher:
    """Single background thread that serves parked claim waiters on release events."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._event: threading.Event | None = None
        # Always-present idle event so arm()/stop() can wake the loop even when the
        # hub offers no typed subscription.
        self._idle = threading.Event()
        self._sub_id = ""
        self._db_path = ""
        self._armed: dict[str, float] = {}
        self._stop = False
        self.stats: dict[str, int] = {
            "wakes": 0,
            "drains": 0,
            "ticks": 0,
            "fulfilled": 0,
            "expired": 0,
            "wake_sent": 0,
            "wake_failed": 0,
        }

    # -- lifecycle -------------------------------------------------------- #
    def subscribe(self) -> None:
        """Attach one typed sync subscription to EVENT_HUB (idempotent)."""
        if self._sub_id:
            return
        hub = getattr(_bus, "EVENT_HUB", None)
        sub_fn = getattr(hub, "subscribe_sync", None)
        if not callable(sub_fn):
            return
        try:
            self._sub_id, self._event = sub_fn(None, event_types=CLAIM_WAIT_EVENTS)
        except TypeError:  # older hub without typed subscriptions
            with contextlib.suppress(Exception):
                self._sub_id, self._event = sub_fn(None)
        except Exception:
            self._sub_id, self._event = "", None

    def arm(self, *, scope_id: str, db_path: str = "", deadline_ts: float = 0.0) -> None:
        """Register an armed scope, start the thread, and wake it for an immediate pass."""
        sid = str(scope_id or "").strip()
        if not sid:
            return
        self.subscribe()
        with self._lock:
            self._stop = False
            if db_path:
                self._db_path = str(db_path)
            prev = float(self._armed.get(sid) or 0.0)
            new_dl = float(deadline_ts or 0.0)
            if new_dl > 0.0 and prev > 0.0:
                self._armed[sid] = min(prev, new_dl)
            else:
                self._armed[sid] = max(prev, new_dl)
            thread = self._thread
        self._ensure_thread(thread)
        if self._event is not None:
            self._event.set()
        self._idle.set()

    def _ensure_thread(self, current: threading.Thread | None) -> None:
        if current is not None and current.is_alive():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            th = threading.Thread(
                target=self._loop, name="hermes-swarm-claim-wait", daemon=True
            )
            self._thread = th
        th.start()

    def stop(self, timeout: float = 0.5) -> None:
        with self._lock:
            self._stop = True
            thread = self._thread
        if self._event is not None:
            self._event.set()
        self._idle.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        hub = getattr(_bus, "EVENT_HUB", None)
        unsub = getattr(hub, "unsubscribe_sync", None)
        if self._sub_id and callable(unsub):
            with contextlib.suppress(Exception):
                unsub(self._sub_id)
        with self._lock:
            self._sub_id = ""
            self._event = None
            self._thread = None
            self._armed.clear()

    # -- loop ------------------------------------------------------------- #
    def _next_timeout(self) -> float | None:
        with self._lock:
            if not self._armed:
                return None
            deadlines = [d for d in self._armed.values() if d > 0.0]
        if not deadlines:
            return CLAIM_WAIT_SAFETY_S
        remaining = min(deadlines) - time.time()
        return max(CLAIM_WAIT_MIN_TICK_S, min(remaining, CLAIM_WAIT_SAFETY_S))

    def _loop(self) -> None:
        while not self._stop and not _SHUTTING_DOWN:
            ev = self._event or self._idle
            ev.wait(self._next_timeout())
            if self._stop or _SHUTTING_DOWN:
                break
            ev.clear()
            if ev is not self._event and self._event is not None:
                self._event.clear()
            self._drain()
        with self._lock:
            self._thread = None

    def _drain(self) -> None:
        with self._lock:
            scopes = list(self._armed)
            db_path = self._db_path
            self.stats["wakes"] += 1
        if not scopes or not db_path:
            return
        conn: Any = None
        close = False
        try:
            conn, close = _connect_for_scope(db_path)
        except Exception as exc:
            logger.debug("claim-wait dispatcher connect failed (%s): %s", db_path, exc)
            return
        try:
            for scope_id in scopes:
                self.stats["ticks"] += 1
                jobs: list[tuple[str, dict[str, Any]]] = []
                try:
                    for rec in _bus.claim_wait_sweep(conn, scope_id) or []:
                        jobs.append(("expired", dict(rec)))
                except Exception as exc:
                    logger.debug("claim-wait sweep failed (%s): %s", scope_id, exc)
                try:
                    res = _bus.claim_wait_fulfil(conn, scope_id) or {}
                except Exception as exc:
                    res = {}
                    logger.debug("claim-wait fulfil failed (%s): %s", scope_id, exc)
                for rec in res.get("fulfilled") or []:
                    jobs.append(("fulfilled", dict(rec)))
                for kind, rec in jobs:
                    if kind == "expired" and str(rec.get("reason") or "") in CLAIM_WAIT_SILENT_REASONS:
                        # Nothing left to tell the worker: its swarm/step/member is gone.
                        continue
                    self._wake_waiter(conn, scope_id, rec, kind)
                remaining: list[dict[str, Any]] = []
                with contextlib.suppress(Exception):
                    remaining = list(_bus.claim_wait_list(conn, scope_id, state="waiting", limit=1000) or [])
                with self._lock:
                    if remaining:
                        live_dl = [float(r.get("deadline_ts") or 0.0) for r in remaining]
                        live_dl = [d for d in live_dl if d > 0.0]
                        self._armed[scope_id] = min(live_dl) if live_dl else 0.0
                    else:
                        self._armed.pop(scope_id, None)
            self.stats["drains"] += 1
        finally:
            if close and conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()

    def _wake_waiter(self, conn: Any, scope_id: str, rec: dict[str, Any], kind: str) -> None:
        waiter = str(rec.get("waiter_session") or "").strip()
        if not waiter:
            return
        scope_row = {}
        with contextlib.suppress(Exception):
            scope_row = _bus.scope_get(conn, scope_id) or {}
        if _is_scope_stopped_by_user(scope_id, scope_row, conn=conn):
            with contextlib.suppress(Exception):
                _bus.claim_release_all_for_session(conn, scope_id, waiter)
            return
        root_id = str(scope_row.get("root_swarm_id") or scope_id)
        holder_label = ""
        holder = str(rec.get("holder_session") or "")
        if holder:
            with contextlib.suppress(Exception):
                mrow = _bus.member_row(conn, scope_id, holder)
                if mrow is not None:
                    holder_label = f"@{mrow.get('role_name') or holder[-8:]}"
        text = _claim_wait_text(kind, rec, scope_id, holder_label)
        with self._lock:
            self.stats["fulfilled" if kind == "fulfilled" else "expired"] += 1
        try:
            res = wake_teammate(
                root_id,
                scope_id,
                waiter,
                text,
                conn=conn,
                reason="claim_released" if kind == "fulfilled" else "claim_wait_timeout",
                step_id=int(rec.get("step_id") or 0),
                bypass_breaker=True,
                reassign_step=False,
            )
        except Exception as exc:
            res = {"ok": False, "error": str(exc)}
            logger.debug("claim-wait wake failed (%s / %s): %s", scope_id, waiter, exc)
        ok = bool(isinstance(res, dict) and res.get("ok"))
        with self._lock:
            self.stats["wake_sent" if ok else "wake_failed"] += 1
        if ok:
            return
        # A waiter that cannot be woken must not sit on a lease that blocks a live lane.
        if kind == "fulfilled":
            for item in rec.get("items") or []:
                with contextlib.suppress(Exception):
                    _bus.claim_release(conn, scope_id, str(item), waiter)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            th = self._thread
            return {
                "thread_alive": bool(th is not None and th.is_alive()),
                "armed_scopes": sorted(self._armed),
                "subscribed": bool(self._sub_id),
                **dict(self.stats),
            }


def claim_wait_dispatcher() -> ClaimWaitDispatcher:
    """Return the process-wide dispatcher, creating it once."""
    global _CLAIM_WAIT_DISPATCHER
    with _CLAIM_WAIT_LOCK:
        if _CLAIM_WAIT_DISPATCHER is None:
            _CLAIM_WAIT_DISPATCHER = ClaimWaitDispatcher()
        return _CLAIM_WAIT_DISPATCHER


def arm_claim_wait(
    scope_id: str,
    *,
    db_path: str = "",
    deadline_ts: float = 0.0,
    items: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Arm the claim-wait dispatcher for one scope (called after a waiter is recorded)."""
    try:
        d = claim_wait_dispatcher()
        d.arm(scope_id=scope_id, db_path=db_path, deadline_ts=deadline_ts)
        return {"ok": True, "armed": str(scope_id), "items": list(items or [])}
    except Exception as exc:
        logger.debug("arm_claim_wait failed (%s): %s", scope_id, exc)
        return {"ok": False, "error": str(exc)}


def claim_wait_dispatcher_snapshot() -> dict[str, Any]:
    """Return dispatcher liveness/counters (cockpit diagnostics and tests)."""
    try:
        return claim_wait_dispatcher().snapshot()
    except Exception:
        return {}


def stop_claim_wait_dispatcher() -> None:
    """Stop and unsubscribe the dispatcher (shutdown and tests)."""
    global _CLAIM_WAIT_DISPATCHER
    with _CLAIM_WAIT_LOCK:
        d = _CLAIM_WAIT_DISPATCHER
        _CLAIM_WAIT_DISPATCHER = None
    if d is not None:
        d.stop()


def reset_claim_wait_dispatcher_for_tests() -> dict[str, Any]:
    """Stop the dispatcher and drop all in-process state; returns the final counters."""
    snap = claim_wait_dispatcher_snapshot()
    stop_claim_wait_dispatcher()
    return snap

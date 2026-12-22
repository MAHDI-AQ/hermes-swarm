"""Pre/post-LLM hooks, stale notice guarding, system prompt section, and DelegationProvider."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import re
import time
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

from .facade import import_plugin_module as _import_plugin_module

_event_hub = _import_plugin_module(__package__, "event_hub")
_policies = _import_plugin_module(__package__, "policies")
_rs = _import_plugin_module(__package__, "runtime_state")
from .opt_in import (
    _classify_opt_out_message, _extract_message_text, _is_composer_paste_swarm_opt_in,
    _is_explicit_swarm_opt_in_message, _is_slash_or_skill_opt_in_message,
    _is_synthetic_user_frame, _maybe_title_composer_paste_session,
    _rearm_put, _rearm_take, logger,
)


_SWARM_HTML_NOTICE_RE = re.compile(r"^<!--\s*swarm\s+([^>]+?)\s*-->", re.IGNORECASE)
_SWARM_NOTICE_KV_RE = re.compile(r"^\[swarm-notice\s+([^\]]+)\]", re.IGNORECASE)
_SYSTEM_NOTE_SWARM_RE = re.compile(r"^\[System\s+note:\s*swarm\s+([^\]]+)\]", re.IGNORECASE)
_ESC_NOTICE_RE = re.compile(r"^\[Escalation\s+step=(\d+)\s+#(\d+)\]", re.IGNORECASE)
_SENDER_NOTICE_RE = re.compile(r"^\[[A-Za-z0-9_.:@-]{1,40}\s+#(\d+)\]")
_SCOPE_READY_RE = re.compile(r"^\[Scope\s+Ready\]", re.IGNORECASE)
# The `/swarm` and `/swarm-goal` commands are consumed by the command layer; `/swarm-status`,
# `/swarm off`, `/swarm stop`, `/swarm suspend|resume` never match this shape.
_SLASH_SWARM_CMD_RE = re.compile(r"^/swarm(?:-goal)?(?:\s|$)", re.IGNORECASE)
_HANDOVER_PAUSE_RE = re.compile(r"^/swarm(?:-pause|\s+pause)\b", re.IGNORECASE)
_HANDOVER_WRAP_RE = re.compile(r"^/swarm\s+wrap(?:\s+(?:--dry|--dry-run|dry))*\s*$", re.IGNORECASE)

# Wave 29.5 (08-v28 §9 Q6): cold-chat discoverability for a clear multi-agent-team ask made
# without `/swarm` while the swarm is un-armed. One line, never arms anything.
_COLD_TEAM_HINT = (
    "[hermes-swarm] This looks like a request to launch a multi-agent team, but no swarm is armed "
    "(explicit-only arming). If the user wants a team, say `/swarm <goal>` to start one; otherwise "
    "continue solo."
)
# Single-SSOT Turn-1 launch orientation for composer-pasted `/swarm` prompts
# (which start with `@file:...` and bypass Hermes's `/swarm` slash-command rewrite).
def _build_composer_paste_launch_orientation() -> str:
    try:
        prim = _import_plugin_module(__package__, "_runner.packets.primary")
        fn = getattr(prim, "primary_turn1_launch_instructions", None)
        if callable(fn):
            return f"{_rs._SWARM_ARMED_HINT}\n{fn(composer_paste=True)}"
    except Exception:
        pass
    return (
        f"{_rs._SWARM_ARMED_HINT}\n"
        "You are Primary. Launch immediately on Turn 1 with ONE call to "
        "`hive_scope(action=\"launch\", goal=<concise goal>, pin_sources=[...], steps=[...])` "
        "(`wait=False` default; end your turn cleanly after launching and wait)."
    )


_COMPOSER_PASTE_LAUNCH_ORIENTATION = _build_composer_paste_launch_orientation()
_TEAM_ASK_RE = re.compile(
    r"\b(multi[- ]?agent|multiple agents|team of agents|agent team|agent crew|sub[- ]?agents?|"
    r"parallel agents|several agents|workforce of agents|group of agents)\b",
    re.IGNORECASE,
)
_TEAM_LAUNCH_RE = re.compile(
    r"\b(start|launch|create|build|spawn|run|assemble|form|set up|setup|use|hire|orchestrate|"
    r"put together|spin up|deploy|assign)\b",
    re.IGNORECASE,
)
_COLD_HINT_QUESTION_RE = re.compile(
    r"^\s*(?:why|what|how|when|where|who|which|did|does|do|is|are|can|could|should|would|will|has|have)\b",
    re.IGNORECASE,
)
_COLD_HINT_NEGATIVE_RE = re.compile(r"\b(don't|do not|not use|no team|no agents|without a team|stop)\b", re.IGNORECASE)


def _cold_chat_team_hint(session_id: str, user_msg: Any) -> str:
    """One-line ``/swarm <goal>`` hint when an un-armed message clearly asks for a team.

    Deliberately narrow: an imperative request for a multi-agent team that does not already
    use the word "swarm" (existing explicit-only contract keeps prose "swarm" mentions silent),
    is not a question, and not a negative/opt-out statement.
    """
    try:
        if not str(session_id or "").strip() or user_msg is None:
            return ""
        if _rs._is_opted_in_ram(session_id) or _rs._is_user_armed(session_id):
            return ""
        if _rs._is_opted_out_ram(session_id) or _rs._is_turn_status_only(session_id):
            return ""
        if _is_synthetic_user_frame(user_msg) or _parse_swarm_notice(user_msg) is not None:
            return ""
        raw = str(user_msg if isinstance(user_msg, str) else _extract_message_text(user_msg, 2000) or "")
        if raw.lstrip().startswith("/"):
            return ""
        text = _extract_message_text(user_msg, 2000) or raw
        if not text or len(text) > 1200:
            return ""
        if _COLD_HINT_QUESTION_RE.match(text) or _COLD_HINT_NEGATIVE_RE.search(text):
            return ""
        if re.search(r"\bswarm\b", text, re.IGNORECASE):
            return ""
        if _TEAM_ASK_RE.search(text) and _TEAM_LAUNCH_RE.search(text):
            return _COLD_TEAM_HINT
    except Exception:
        return ""
    return ""


def _brain_focus_module(name: str) -> Any:
    """Lazy, fail-safe loader for the Wave 28.5 ``_brain`` focus engines."""
    with contextlib.suppress(Exception):
        return _import_plugin_module(__package__, f"_brain.{name}")
    return None


#: Ephemeral hints that stay allowed on an active Tier-1 (lean direct) scope: loop-breakers and
#: safety notices. Everything else (arming hints, reminders, concierge/interaction text) is silenced.
_TIER1_URGENT_HINT_MARKERS = (
    "SPIN DETECTED",
    "project_root_escape",
    "ack_root_changes",
    "read-tracking lockout",
)


def _scope_is_tier1_lean(scope: Any) -> bool:
    """True for an open, un-suspended Lean Direct Graph scope (``needs_coordinator=False``).

    Tier-1 scopes run a deterministic Python baton; per-turn ephemeral prose adds only noise there.
    """
    if not isinstance(scope, Mapping):
        return False
    if str(scope.get("state") or "open") != "open" or scope.get("closed_ts"):
        return False
    raw = scope.get("loop_spec_json")
    spec: Any = raw
    if isinstance(raw, str):
        try:
            spec = json.loads(raw) if raw.strip() else {}
        except Exception:
            spec = {}
    if not isinstance(spec, Mapping) or spec.get("suspended"):
        return False
    nc = spec.get("needs_coordinator")
    if nc is False:
        return True
    return nc is None and str(spec.get("launch_mode") or "").strip().lower() == "primary_direct"


def _tier1_hint_is_urgent(text: str) -> bool:
    return any(marker in str(text or "") for marker in _TIER1_URGENT_HINT_MARKERS)


def _feature_catalog_module() -> Any:
    """Lazy, fail-safe loader for the Wave 28.6 ``_policies.feature_catalog``."""
    with contextlib.suppress(Exception):
        return _import_plugin_module(__package__, "_policies.feature_catalog")
    return None


_SHIFT_CONTINUITY_RE = re.compile(
    r"\b(?:continue|resume|pick\s+up|where\s+we\s+left\s+off|from\s+last\s+(?:session|shift|handover)|"
    r"handover|follow\s+up\s+on|next\s+priority)\b",
    re.IGNORECASE,
)


def _is_shift_continuity_message(user_message: Any) -> bool:
    """True when the user explicitly asks to continue/resume prior project work."""
    text = _extract_message_text(user_message, 1024).strip()
    return bool(text and _SHIFT_CONTINUITY_RE.search(text))


def _focus_project_root_hint(kwargs: Mapping[str, Any], *, allow_cwd_fallback: bool = True) -> str:
    """Best-effort project root for Turn-1 shift-start orientation (read-only)."""
    for key in ("project_root", "cwd", "workdir", "workspace_root", "session_cwd"):
        val = kwargs.get(key)
        if callable(val):
            with contextlib.suppress(Exception):
                val = val()
        if isinstance(val, str) and val.strip():
            return val.strip()
    with contextlib.suppress(Exception):
        ctx = _rs.get_plugin_ctx()
        getter = getattr(ctx, "session_cwd", None)
        if callable(getter):
            val = getter()
            if isinstance(val, str) and val.strip():
                return val.strip()
        elif isinstance(getter, str) and getter.strip():
            return getter.strip()
    if allow_cwd_fallback:
        with contextlib.suppress(Exception):
            import os as _os

            return _os.getcwd()
    return ""


def _handover_event_for_message(user_message: Any) -> str:
    text = _extract_message_text(user_message, 512).strip()
    if not text:
        return ""
    if _HANDOVER_PAUSE_RE.match(text):
        return "pause"
    if _HANDOVER_WRAP_RE.match(text):
        return "wrap"
    return ""


def _is_slash_swarm_command_message(user_message: Any) -> bool:
    text = _extract_message_text(user_message, 2048).lstrip()
    return bool(text and _SLASH_SWARM_CMD_RE.match(text))


# A re-arm over a live *suspended* scope must be all-or-nothing (COLD-03-R1). If the scope
# cannot be restored, this typed refusal is returned and nothing is left armed.
_REARM_SUSPENDED_BLOCK_MSG = (
    "[swarm] scope_suspended: this session still holds a suspended swarm scope ({scope_id}) "
    "and it could not be re-armed ({reason}). Nothing was armed: the session stays disarmed "
    "until you run `/swarm resume` to re-arm that scope, or `/swarm stop` and then "
    "`/swarm <goal>` to start a fresh one."
)


def _scope_owner_matches_session(conn: Any, session_id: str, scope: Mapping[str, Any]) -> bool:
    """True when ``session_id`` is the scope owner (directly or through the compaction lineage)."""
    owner = str(scope.get("owner_session") or "").strip()
    if not owner:
        return True
    sid = str(session_id or "").strip()
    alias = str(_rs._tip_alias_get(sid) or "").strip()
    if owner in (sid, alias):
        return True
    route = _rs._lineage_route_for_session(conn, sid) or {}
    route_owner = str(route.get("root_owner_session") or "").strip()
    return bool(route_owner) and route_owner == owner


def _rearm_prompt_text() -> str:
    """The Primary prompt section text, with the stock-host one-hop note when it is needed."""
    text = _ROOT_PROMPT_PREFIX
    if not _HOST_TOOL_DEFER_SUPPORTED:
        text = f"{text}\n\n{_HOST_DEFERRED_HIVE_HINT}"
    return text


def _unfreeze_rearm_prompt(session_id: str, *, queue: bool = True) -> bool:
    """Re-render the Primary prompt section that `/swarm off` froze to "". Returns True if flipped.

    ``/swarm off`` pins ``_STICKY_PROMPT_MODE[sid] = False`` for KV-cache safety. An explicit
    re-arm must undo that pin, otherwise the session is armed but reads no Primary prompt.
    ``queue=True`` also queues the prompt once for hosts that already composed the empty section
    and never recompose it; ``queue=False`` lets the caller deliver it inline on this turn.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _rs._OPT_IN_LOCK:
        frozen = _rs._STICKY_PROMPT_MODE.get(sid) is False
        if frozen:
            _rs._STICKY_PROMPT_MODE[sid] = True
            _rs._STICKY_PROMPT_MODE.move_to_end(sid)
            while len(_rs._STICKY_PROMPT_MODE) > _rs._TELEMETRY_CAP:
                _rs._STICKY_PROMPT_MODE.popitem(last=False)
    if not frozen:
        return False
    if queue:
        _rs._role_hint_put(sid, _rearm_prompt_text())
    return True


def _rearm_suspended_scope(
    session_id: str, *, unfreeze_when_unbound: bool = False, queue_prompt_hint: bool = True
) -> tuple[str, bool]:
    """Atomically re-arm a retained suspended scope after `/swarm off`; typed refusal on failure.

    Returns ``(refusal, prompt_restored)``. ``refusal`` is ``""`` when there is nothing to re-arm
    (no scope, a closed scope, an already un-suspended scope, or no DB) and a user-facing message
    when the re-arm cannot be applied. On success the scope's ``loop_spec`` is un-suspended in one
    write, the in-RAM suspension flag and watchdog mute are cleared, and the frozen prompt section
    is restored — prompt + gates + scope binding change together, so no half-armed state can persist.

    Only called from an explicit user re-arm turn (a `/swarm ...` command or an explicit
    opt-in message), never from the read-only hot path.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return "", False
    scope_id = ""
    prompt_restored = False
    conn, must_close = _rs._open_hook_conn(sid)
    if conn is None:
        if unfreeze_when_unbound:
            prompt_restored = _unfreeze_rearm_prompt(sid, queue=queue_prompt_hint)
        return "", prompt_restored
    try:
        scope_id = _rs._resolve_scope_for_session(conn, sid, prefer_owned=True) or ""
        if not scope_id:
            if unfreeze_when_unbound:
                prompt_restored = _unfreeze_rearm_prompt(sid, queue=queue_prompt_hint)
            return "", prompt_restored
        scope = _rs._scope_get(conn, scope_id) or {}
        if not _scope_owner_matches_session(conn, sid, scope):
            return _REARM_SUSPENDED_BLOCK_MSG.format(
                scope_id=scope_id, reason="it belongs to another session"
            ), False
        state = str(scope.get("state") or "open").strip().lower()
        if state in ("closed", "closing", "cancelled") or scope.get("closed_ts"):
            # A closed scope is not re-armable; the launch legitimately opens a fresh one.
            if unfreeze_when_unbound:
                prompt_restored = _unfreeze_rearm_prompt(sid, queue=queue_prompt_hint)
            return "", prompt_restored
        if not _rs.is_scope_suspended(scope):
            if unfreeze_when_unbound:
                prompt_restored = _unfreeze_rearm_prompt(sid, queue=queue_prompt_hint)
            return "", prompt_restored
        try:
            spec = json.loads(str(scope.get("loop_spec_json") or "{}"))
        except Exception:
            spec = {}
        if not isinstance(spec, dict):
            spec = {}
        spec["suspended"] = False
        spec["primary_unlocked"] = False
        spec["resumed_ts"] = time.time()
        spec["resumed_by"] = "explicit re-arm after /swarm off"
        payload = json.dumps(spec, ensure_ascii=False)

        def _update() -> None:
            conn.execute(
                "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?", (payload, scope_id)
            )

        run_write = getattr(_rs, "_run_write", None)
        if callable(run_write):
            run_write(conn, _update)
        else:
            _update()
            conn.commit()
        # Read the write back before clearing the RAM suspension flag: a half-applied
        # re-arm (flag cleared, row still suspended) is exactly the defect being fixed.
        stored = _rs._scope_get(conn, scope_id) or {}
        try:
            stored_spec = json.loads(str(stored.get("loop_spec_json") or "{}"))
        except Exception:
            stored_spec = {}
        if not isinstance(stored_spec, dict) or bool(stored_spec.get("suspended")) or bool(
            stored_spec.get("primary_unlocked")
        ):
            return _REARM_SUSPENDED_BLOCK_MSG.format(
                scope_id=scope_id, reason="the scope update did not persist"
            ), False
        _rs.set_scope_suspended(scope_id, False)
        hub = getattr(_event_hub, "EVENT_HUB", None) if _event_hub is not None else None
        pub_fn = getattr(hub, "publish", None) if hub is not None else None
        if callable(pub_fn):
            with contextlib.suppress(Exception):
                pub_fn(
                    "scope.updated",
                    root_swarm_id=str(stored.get("root_swarm_id") or scope_id),
                    scope_id=scope_id,
                    session_id=sid,
                    payload={"suspended": False, "reason": "rearm"},
                )
        mute_fn = getattr(_rs._bus_mod(), "scope_set_watchdog_muted", None)
        if callable(mute_fn):
            with contextlib.suppress(Exception):
                mute_fn(conn, scope_id, False)
        prompt_restored = _unfreeze_rearm_prompt(sid, queue=queue_prompt_hint)
        return "", prompt_restored
    except Exception as exc:
        logger.debug("hermes-swarm suspended-scope re-arm failed: %s", exc)
        return _REARM_SUSPENDED_BLOCK_MSG.format(
            scope_id=scope_id or "(unknown)", reason=str(exc)
        ), False
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _mark_steer_seen_ram(session_id: str, msg_id: int) -> bool:
    key = (session_id, int(msg_id))
    now = time.monotonic()
    with _rs._SEEN_STEER_LOCK:
        if key in _rs._SEEN_STEERS:
            return False
        _rs._SEEN_STEERS[key] = now
        _rs._SEEN_STEERS.move_to_end(key)
        while len(_rs._SEEN_STEERS) > _rs._SEEN_STEER_CAP:
            _rs._SEEN_STEERS.popitem(last=False)
        return True


def _parse_swarm_notice_details(user_message: Any) -> tuple[str, int, int, bool, bool] | None:
    text = _rs._coerce_text(user_message, 2000).lstrip()
    if not text:
        return None
    m_kv = _SYSTEM_NOTE_SWARM_RE.match(text) or _SWARM_HTML_NOTICE_RE.match(text) or _SWARM_NOTICE_KV_RE.match(text)
    if m_kv:
        kv_str = m_kv.group(1)
        scope_id = ""
        msg_id = 0
        step_id = 0
        is_final = False
        for tok in kv_str.split():
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            v = v.strip().rstrip(",;)")
            if k == "scope":
                scope_id = v
            elif k in ("msg_id", "id") and v.isdigit():
                msg_id = int(v)
            elif k in ("step", "step_ready") and v.isdigit():
                step_id = int(v)
            elif k == "final" and v.lower() in ("1", "true", "yes"):
                is_final = True
        return scope_id, msg_id, step_id, True, is_final
    if not text.startswith("["):
        return None
    m_esc = _ESC_NOTICE_RE.match(text)
    if m_esc:
        return "", int(m_esc.group(2)), int(m_esc.group(1)), False, False
    m_snd = _SENDER_NOTICE_RE.match(text)
    if m_snd:
        return "", int(m_snd.group(1)), 0, False, False
    if _SCOPE_READY_RE.match(text):
        return "", 0, 0, False, False
    return None


def _parse_swarm_notice(user_message: Any) -> tuple[str, int, int, bool] | None:
    details = _parse_swarm_notice_details(user_message)
    return details[:4] if details is not None else None


def _has_final_notice_delivered(session_id: str, scope_id: str, msg_id: int) -> bool:
    if not session_id or not scope_id or msg_id <= 0:
        return False
    canon_hint = _rs._tip_alias_get(session_id) or session_id
    with _rs._SEEN_STEER_LOCK:
        return any(
            (sid, scope_id, int(msg_id)) in _rs._FINAL_NOTICES_DELIVERED
            for sid in dict.fromkeys((session_id, canon_hint))
            if sid
        )


def _mark_final_notice_delivered(session_id: str, scope_id: str, msg_id: int) -> None:
    if not session_id or not scope_id or msg_id <= 0:
        return
    canon_hint = _rs._tip_alias_get(session_id) or session_id
    now = time.monotonic()
    with _rs._SEEN_STEER_LOCK:
        for sid in dict.fromkeys((session_id, canon_hint)):
            if not sid:
                continue
            key = (sid, scope_id, int(msg_id))
            _rs._FINAL_NOTICES_DELIVERED[key] = now
            _rs._FINAL_NOTICES_DELIVERED.move_to_end(key)
        while len(_rs._FINAL_NOTICES_DELIVERED) > _rs._SEEN_STEER_CAP:
            _rs._FINAL_NOTICES_DELIVERED.popitem(last=False)


_PENDING_FINAL_NOTICES: OrderedDict[str, tuple[str, int, float]] = OrderedDict()


def _mark_final_notice_pending(session_id: str, scope_id: str, msg_id: int) -> None:
    """Record that a final close notice was sent to ``pre_llm_call`` (NOT yet delivered)."""
    if not session_id or not scope_id or msg_id <= 0:
        return
    canon_hint = _rs._tip_alias_get(session_id) or session_id
    now = time.monotonic()
    with _rs._SEEN_STEER_LOCK:
        for sid in dict.fromkeys((session_id, canon_hint)):
            if not sid:
                continue
            _PENDING_FINAL_NOTICES[sid] = (scope_id, int(msg_id), now)
            _PENDING_FINAL_NOTICES.move_to_end(sid)
        while len(_PENDING_FINAL_NOTICES) > _rs._SEEN_STEER_CAP:
            _PENDING_FINAL_NOTICES.popitem(last=False)


def confirm_final_notice_delivered(session_id: str, scope_id: str = "", msg_id: int = 0) -> bool:
    """Promote a pending final notice to delivered on turn completion (``post_llm_call``)."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    canon_hint = _rs._tip_alias_get(sid) or sid
    promoted = False
    pending_items: list[tuple[str, int]] = []
    with _rs._SEEN_STEER_LOCK:
        for k in dict.fromkeys((sid, canon_hint)):
            item = _PENDING_FINAL_NOTICES.pop(k, None)
            if item is not None:
                pending_items.append((str(item[0]), int(item[1])))
    if scope_id and msg_id > 0:
        pending_items.append((str(scope_id), int(msg_id)))
    for sc, mid in pending_items:
        if sc and mid > 0:
            _mark_final_notice_delivered(sid, sc, mid)
            promoted = True
    return promoted


def clear_pending_final_notices(session_id: str = "") -> None:
    """Clear pending final-notice markers (all when ``session_id`` is empty)."""
    with _rs._SEEN_STEER_LOCK:
        if not session_id:
            _PENDING_FINAL_NOTICES.clear()
            return
        canon_hint = _rs._tip_alias_get(session_id) or session_id
        for k in dict.fromkeys((session_id, canon_hint)):
            _PENDING_FINAL_NOTICES.pop(k, None)


def _has_any_final_notice_delivered(conn: Any, session_id: str, scope_id: str) -> bool:
    if not session_id or not scope_id:
        return False
    canon_hint = _rs._tip_alias_get(session_id) or session_id
    sids = tuple(k for k in dict.fromkeys((session_id, canon_hint)) if k)
    with _rs._SEEN_STEER_LOCK:
        if any(sk in sids and sc == scope_id for (sk, sc, _mid) in _rs._FINAL_NOTICES_DELIVERED):
            return True
    if conn is not None:
        with contextlib.suppress(Exception):
            row = conn.execute(
                "SELECT 1 FROM cursors c JOIN messages m ON m.scope_id = c.scope_id AND m.id <= c.last_read "
                "WHERE c.scope_id = ? AND c.child_session IN (?, ?) AND m.audience = 'primary' LIMIT 1",
                (scope_id, sids[0], sids[-1]),
            ).fetchone()
            if row is not None:
                return True
    return False


def _closed_scope_block_message(conn: Any, session_id: str, scope_id: str) -> str:
    """Return truthful closed-scope block copy based on actual final delivery state."""
    if _has_any_final_notice_delivered(conn, session_id, scope_id):
        return "Swarm closed — final summary delivered above."
    return "Swarm closed — no final summary has been delivered to this turn yet (check /swarm status)."


def _stale_notice_block_reason(conn: Any, session_id: str, user_message: Any) -> str | None:
    details = _parse_swarm_notice_details(user_message)
    if details is None:
        return None
    notice_scope, msg_id, step_id, is_structured, is_final = details
    raw_text = _rs._coerce_text(user_message, 2000).lstrip()
    rest_text = _SYSTEM_NOTE_SWARM_RE.sub("", raw_text, count=1).lstrip()
    rest_text = _SWARM_HTML_NOTICE_RE.sub("", rest_text, count=1).lstrip()
    rest_text = _SWARM_NOTICE_KV_RE.sub("", rest_text, count=1).lstrip()
    is_step_ready_notice = bool(re.search(r"\bstep_ready=\d+", raw_text[:240], re.IGNORECASE))
    is_escalation_notice = bool(
        re.search(r"\bkind=escalation\b", raw_text[:240], re.IGNORECASE)
        or _ESC_NOTICE_RE.match(rest_text)
        or rest_text.lower().startswith("[escalation ")
    )
    try:
        eff_scope = notice_scope or (_rs._resolve_scope_for_session(conn, session_id, prefer_owned=True) or "")
        if not eff_scope:
            return None
        sc = _rs._scope_get(conn, eff_scope)
        is_closed = bool(sc is not None and (str(sc.get("state") or "open") == "closed" or sc.get("closed_ts")))
        if is_closed and not is_final:
            # Hermes pre_llm_call contract: {"action": "block", "message": ...} ends the turn
            # with zero LLM inference (no silent-drop action exists); upstream wake gating in
            # L2 prevents stale post-close wakes from being enqueued in the first place.
            return _closed_scope_block_message(conn, session_id, eff_scope)

        canon_hint = _rs._tip_alias_get(session_id) or session_id
        owner_last_read = 0
        if msg_id > 0:
            try:
                c_row = conn.execute(
                    "SELECT COALESCE(MAX(last_read), 0) AS lr FROM cursors WHERE scope_id=? AND child_session IN (?, ?)",
                    (eff_scope, session_id, canon_hint),
                ).fetchone()
                owner_last_read = int((c_row["lr"] if isinstance(c_row, Mapping) or hasattr(c_row, "keys") else c_row[0]) or 0) if c_row is not None else 0
            except Exception:
                owner_last_read = 0

            msg_row = None
            try:
                msg_row = conn.execute("SELECT id, resolved_ts, kind, resolved_by FROM messages WHERE scope_id=? AND id=? LIMIT 1", (eff_scope, msg_id)).fetchone()
                if msg_row is None:
                    msg_row = conn.execute("SELECT id, resolved_ts, kind, resolved_by FROM messages WHERE scope_id=? AND board_seq=? ORDER BY id DESC LIMIT 1", (eff_scope, msg_id)).fetchone()
            except Exception:
                try:
                    msg_row = conn.execute("SELECT id, resolved_ts, '' AS kind, '' AS resolved_by FROM messages WHERE scope_id=? AND id=? LIMIT 1", (eff_scope, msg_id)).fetchone()
                except Exception:
                    msg_row = None
            db_msg_id = msg_id
            if msg_row is not None:
                is_map = isinstance(msg_row, Mapping) or hasattr(msg_row, "keys")
                db_msg_id = int((msg_row["id"] if is_map else msg_row[0]) or 0) or msg_id
                resolved_ts = msg_row["resolved_ts"] if is_map else msg_row[1]
                msg_kind = str((msg_row["kind"] if is_map else msg_row[2]) or "").strip().lower()
                resolved_by = str((msg_row["resolved_by"] if is_map else msg_row[3]) or "").strip()
                if resolved_ts is not None and float(resolved_ts or 0.0) > 0.0:
                    if is_final or is_escalation_notice or msg_kind != "need_decision":
                        return "Stale swarm notice ignored (scope closed or already resolved)."
                    if resolved_by and resolved_by in (session_id, canon_hint):
                        return "Stale swarm notice ignored (scope closed or already resolved)."
                    if db_msg_id > 0 and owner_last_read >= db_msg_id:
                        return "Stale swarm notice ignored (scope closed or already resolved)."
            if is_closed and is_final:
                if (db_msg_id > 0 and owner_last_read >= db_msg_id) or _has_final_notice_delivered(session_id, eff_scope, db_msg_id):
                    return "Swarm closed — final summary delivered above."

        if step_id > 0 and is_step_ready_notice:
            sr_row = conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=? LIMIT 1", (eff_scope, step_id)).fetchone()
            if sr_row is not None:
                st_status = str((sr_row["status"] if isinstance(sr_row, Mapping) or hasattr(sr_row, "keys") else sr_row[0]) or "").strip().lower()
                if st_status in ("done", "cancelled", "failed"):
                    return "Stale swarm notice ignored (scope closed or already resolved)."

        if step_id > 0 and is_escalation_notice:
            st_row = conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=? LIMIT 1", (eff_scope, step_id)).fetchone()
            if st_row is not None:
                raw_esc = st_row["escalation_json"] if isinstance(st_row, Mapping) or hasattr(st_row, "keys") else st_row[0]
                if raw_esc:
                    try:
                        esc = json.loads(raw_esc) if isinstance(raw_esc, str) else raw_esc
                        if isinstance(esc, Mapping) and str(esc.get("state") or "") == "resolved":
                            return "Stale swarm notice ignored (scope closed or already resolved)."
                    except Exception:
                        pass
    except Exception as exc:
        logger.debug("stale notice check fail-open: %s", exc)
    return None


def _on_pre_llm_call(
    *,
    session_id: str = "",
    platform: str = "",
    **kwargs: Any,
) -> dict[str, str] | None:
    """KV-cache safe turn-start hook with O(1) RAM cold-session short-circuit."""
    if not session_id:
        return None
    # OPS-02: tag every later plugin record with this session (and its scope once known).
    try:
        from . import logs as _logs

        _logs.set_session_context(session_id)
    except Exception:
        pass
    try:
        rearmed = _rearm_take(session_id)
        role_hint = _rs._role_hint_take(session_id)
        # Snapshot whether this session was already armed by the user/command layer before this
        # hook auto-arms an open owned scope; interaction-mode/concierge context is only for an
        # actually active swarm session, not a bare open scope row.
        was_armed_before_hook = bool(
            _rs._is_opted_in_ram(session_id) or _rs._is_user_armed(session_id)
        )
        is_subagent = str(platform or "").strip().lower() == "subagent"
        user_msg = kwargs.get("user_message")
        has_notice = _parse_swarm_notice(user_msg) is not None
        has_sender_notice = (
            "user_message" in kwargs and not has_notice and _parse_swarm_notice_details(user_msg) is not None
        )
        # Wave 29.5: cold-chat discoverability hint (un-armed multi-agent-team ask without /swarm).
        cold_hint = ""
        if (
            not is_subagent
            and "user_message" in kwargs
            and not has_notice
            and not _rs._is_opted_in_ram(session_id)
            and not _rs._is_user_armed(session_id)
        ):
            cold_hint = _cold_chat_team_hint(session_id, user_msg)
        if is_subagent or "user_message" in kwargs:
            _rs._record_live_llm_session(session_id)

        # CS-2: O(1) RAM cold-session short-circuit before scanning hist[-120:], shift_ritual disk I/O, or config.yaml
        if (
            not is_subagent
            and not rearmed
            and not role_hint
            and not has_notice
            and not cold_hint
            and _rs._is_known_cold_session(session_id)
            and not _rs._is_opted_in_ram(session_id)
            and not _rs._is_discovery_locked(session_id)
            and not _rs._is_opted_out_ram(session_id)
            and not _rs._is_turn_status_only(session_id)
        ):
            u_txt = _extract_message_text(user_msg, 2048).lower()
            if "swarm" not in u_txt and "subagent" not in u_txt and "solo" not in u_txt and "team" not in u_txt:
                return None

        project_root_hint = _focus_project_root_hint(kwargs, allow_cwd_fallback=False)
        shift_packet = ""
        is_slash_swarm_cmd = "user_message" in kwargs and _is_slash_swarm_command_message(user_msg)
        explicit_shift_continuity = (
            not is_subagent
            and "user_message" in kwargs
            and not is_slash_swarm_cmd
            and _is_shift_continuity_message(user_msg)
        )

        explicit_opt_in = False
        current_opt_in = False
        slash_rearm_after_off = False
        composer_paste_turn1_arm = False
        composer_paste_sticky_frozen_off = False
        if not is_subagent and "user_message" in kwargs and not has_notice:
            hist = kwargs.get("conversation_history")
            # B9: check durable opt-out (not just RAM) so a gateway restart never wipes /swarm off.
            if isinstance(hist, (list, tuple)) and not (_rs._is_opted_in_ram(session_id) or _rs._is_opted_out(session_id)):
                for msg in hist[-120:]:
                    if isinstance(msg, Mapping) and str(msg.get("role") or "").lower() == "user":
                        h_txt = msg.get("content")
                        if _is_synthetic_user_frame(h_txt):
                            continue
                        h_hard_out, _ = _classify_opt_out_message(h_txt)
                        if h_hard_out:
                            _rs.mark_swarm_opt_out(session_id, persist=False)
                        elif _is_explicit_swarm_opt_in_message(h_txt):
                            _rs.mark_swarm_opt_in(
                                session_id,
                                slash_or_skill=_is_slash_or_skill_opt_in_message(h_txt),
                                user_armed=True,
                                durable_clear=False,
                            )
                            explicit_opt_in = True

            hard_opt_out, status_only = _classify_opt_out_message(user_msg)
            if hard_opt_out:
                _rs.mark_swarm_opt_out(session_id, persist=False)
                _rs._mark_turn_status_only(session_id, status_only)
                explicit_opt_in = False
                role_hint = ""
            elif status_only:
                _rs._mark_turn_status_only(session_id, True)
                explicit_opt_in = False
            else:
                _rs._mark_turn_status_only(session_id, False)
                if _is_explicit_swarm_opt_in_message(user_msg):
                    was_armed = _rs._is_user_armed(session_id)
                    # A `/swarm ...` re-arm after `/swarm off` is answered by the command layer.
                    # pre_llm still runs the transition (clear opt-out, opt in) but must not echo
                    # an armed context back into the same turn: that would duplicate the command's
                    # response and resurrect the hint `/swarm off` just cleared (v13 semantics).
                    slash_rearm_after_off = _is_slash_swarm_command_message(user_msg) and _rs._is_opted_out(session_id)
                    is_composer_paste_opt_in = _is_composer_paste_swarm_opt_in(user_msg)
                    _rs.mark_swarm_opt_in(session_id, slash_or_skill=_is_slash_or_skill_opt_in_message(user_msg), user_armed=True)
                    explicit_opt_in = True
                    current_opt_in = True
                    if slash_rearm_after_off:
                        # Queue the one-shot hint for the NEXT turn (the command layer's channel)
                        # so the re-armed mid-session Primary still learns the one-hop hive_* rule.
                        _rs._role_hint_put(session_id, _rs._SWARM_ARMED_HINT)
                    elif not was_armed:
                        with _rs._OPT_IN_LOCK:
                            sticky_frozen_off = _rs._STICKY_PROMPT_MODE.get(session_id) is False
                        if is_composer_paste_opt_in:
                            # Composer-pasted `/swarm` bypasses Hermes's slash-command rewrite
                            # because the message starts with `@file:...`; deliver concise Turn-1
                            # launch orientation inline when no scope is open yet.
                            composer_paste_turn1_arm = True
                            composer_paste_sticky_frozen_off = sticky_frozen_off
                        elif sticky_frozen_off:
                            # Mid-session opt-in after a cold Turn 1: _system_prompt_section is frozen to ""
                            # for KV-cache safety, so deliver the arming hint immediately on this turn.
                            role_hint = f"{role_hint}\n\n{_rs._SWARM_ARMED_HINT}" if role_hint else _rs._SWARM_ARMED_HINT
                        else:
                            # Fresh Turn-1 opt-in: _system_prompt_section injects _ROOT_PROMPT_PREFIX cleanly
                            # on this turn; keep pre_llm_call KV-cache silent and queue the one-shot hint.
                            _rs._role_hint_put(session_id, _rs._SWARM_ARMED_HINT)
                    _maybe_title_composer_paste_session(session_id, user_msg)

        if slash_rearm_after_off:
            # `/swarm ...` is handled by the command layer; returning an armed context here would
            # duplicate its response. Any unrelated one-shot context (post-compaction digest or a
            # corrective role hint) is preserved for the next turn instead of being dropped.
            if rearmed:
                _rearm_put(session_id, rearmed)
            if role_hint and _rs._SWARM_ARMED_HINT not in role_hint:
                _rs._role_hint_put(session_id, role_hint)
            # COLD-03-R1: `/swarm off` suspended the live scope and froze the prompt section. The
            # explicit re-arm either restores prompt + gates + binding together, or refuses with a
            # typed message; it never leaves the session armed with open gates and no Primary prompt.
            refusal, _prompt_restored = _rearm_suspended_scope(
                session_id, unfreeze_when_unbound=True
            )
            if refusal:
                _rs.mark_swarm_opt_out(session_id, persist=True)
                if rearmed:
                    _rearm_put(session_id, rearmed)
                return {"action": "block", "message": refusal}
            return None

        # A launch delivered as an injected turn (the command layer's `inject_message` path) is an
        # explicit opt-in too; it must take the same atomic re-arm when a suspended scope is retained.
        # Only the *current* message may trigger it: a historical opt-in must never un-suspend a scope
        # that `/swarm off` deliberately suspended (COLD-03: a plain turn never re-arms).
        if current_opt_in and not is_subagent:
            refusal, prompt_restored = _rearm_suspended_scope(
                session_id, queue_prompt_hint=False
            )
            if refusal:
                _rs.mark_swarm_opt_out(session_id, persist=True)
                return {"action": "block", "message": refusal}
            if prompt_restored:
                # Deliver the restored Primary prompt inline: this turn already closes the gates,
                # so it must not read as merely "armed" while the prompt is still missing.
                text = _rearm_prompt_text()
                role_hint = f"{text}\n\n{role_hint}" if role_hint else text

        # Stock hosts freeze plugin prompt sections for the whole session, so a cold-started
        # session armed later can only learn the one-hop hive_* rule through this turn's hint.
        # Covers natural-language opt-in and the /swarm + /swarm-goal commands (which queue it).
        role_hint = _with_host_defer_hint(session_id, role_hint)

        shift_eligible = bool(
            not is_subagent
            and not is_slash_swarm_cmd
            and project_root_hint
            and not _rs._is_opted_out_ram(session_id)
            and (
                explicit_shift_continuity
                or explicit_opt_in
                or _rs._is_opted_in_ram(session_id)
                or rearmed
                or has_notice
                or role_hint
                or _rs._resolve_swarm_coords(session_id) is not None
            )
        )
        if shift_eligible:
            try:
                shift_mod = _brain_focus_module("shift_ritual")
                if shift_mod is not None:
                    shift_packet = str(
                        shift_mod.shift_start_packet_for_session(
                            session_id,
                            project_root=project_root_hint,
                            is_subagent=is_subagent,
                            user_message=_extract_message_text(user_msg, 1024),
                        )
                        or ""
                    )
            except Exception as exc:
                logger.debug("shift-start packet skipped: %s", exc)

        # Never let a parent-folder shift_packet alone bypass cold-session dormancy on
        # fresh unrelated chats (EL-26 / v0.36.1 Tightening #3).
        if not (
            rearmed
            or role_hint
            or has_notice
            or explicit_opt_in
            or explicit_shift_continuity
            or cold_hint
            or _rs._is_opted_in_ram(session_id)
            or _rs._is_discovery_locked(session_id)
        ):
            if _rs._resolve_swarm_coords(session_id) is None:
                db_key = _rs._resolve_hook_db_path(session_id) or ""
                _rs._mark_known_cold_session(session_id, _rs._db_file_sig(db_key), db_key)
                return None

        # Only refresh config on active/armed sessions
        _rs._maybe_refresh_config()

        # Read-only: the pre-LLM hot path must not write (KV-cache safety), and a
        # read-only handle never runs schema init/CREATE TABLE on first use.
        conn, must_close = _rs._open_hook_conn(session_id, read_only=True)
        if conn is None:
            paste_hint = (
                _with_host_defer_hint(session_id, _COMPOSER_PASTE_LAUNCH_ORIENTATION)
                if composer_paste_turn1_arm
                else ""
            )
            parts = [p for p in (role_hint, paste_hint, rearmed, shift_packet, cold_hint) if p]
            return {"context": "\n\n".join(parts)[: _rs.REARM_MAX_CHARS * 2]} if parts else None
        try:
            stale_reason = _stale_notice_block_reason(conn, session_id, user_msg)
            if stale_reason:
                _rs._clear_live_activity(session_id, reason="stale_notice")
                return {"action": "block", "message": stale_reason}
            if has_notice:
                notice_details = _parse_swarm_notice_details(user_msg)
                if notice_details and notice_details[4] and notice_details[1] > 0:
                    eff_sc = notice_details[0] or (_rs._resolve_scope_for_session(conn, session_id, prefer_owned=True) or "")
                    if eff_sc:
                        _mark_final_notice_pending(session_id, eff_sc, notice_details[1])

            u_msg_low = _extract_message_text(user_msg, 256).strip().lower() if "user_message" in kwargs else ""
            explicit_resume_swarm = bool(
                re.match(r"^(?:resume|continue)\s+(?:the\s+)?swarm\b", u_msg_low)
            )
            session_armed_for_replay = bool(
                (
                    was_armed_before_hook
                    or explicit_opt_in
                    or explicit_resume_swarm
                    or _rs._is_opted_in_ram(session_id)
                    or _rs._is_user_armed(session_id)
                )
                and not _rs._is_opted_out(session_id)
            )
            if not is_subagent and session_armed_for_replay:
                try:
                    owned_rows = conn.execute(
                        "SELECT scope_id, root_swarm_id, loop_spec_json FROM scopes WHERE owner_session=? AND state='open'",
                        (session_id,),
                    ).fetchall()
                    active_roots: list[str] = []
                    for r in owned_rows:
                        row_d = dict(r) if (isinstance(r, Mapping) or hasattr(r, "keys")) else {
                            "scope_id": r[0], "root_swarm_id": r[1], "loop_spec_json": r[2],
                        }
                        if _rs.is_scope_suspended(row_d):
                            continue
                        rid = str(row_d.get("root_swarm_id") or row_d.get("scope_id") or "").strip()
                        if rid and rid not in active_roots:
                            active_roots.append(rid)
                    if active_roots:
                        ld = _rs._loop_driver()
                        rem_fn = getattr(ld, "remember_scope_owner", None) if ld is not None else None
                        replay_fn = getattr(ld, "replay_pending_wakes", None) if ld is not None else None
                        snap_fn = getattr(ld, "resumption_retry_snapshot", None) if ld is not None else None
                        flush_fn = getattr(ld, "flush_resumption_retries", None) if ld is not None else None
                        replay_targets: list[str] = []
                        for root_id in active_roots:
                            if callable(rem_fn):
                                rem_fn(root_id)
                            if callable(replay_fn):
                                now_m = time.monotonic()
                                with _rs._REPLAY_LOCK:
                                    last_try = float(_rs._REPLAY_COOLDOWN.get(root_id, 0.0))
                                    in_cooldown = last_try > 0.0 and (now_m - last_try) < _rs._REPLAY_COOLDOWN_SECONDS
                                if not in_cooldown:
                                    has_pending = (
                                        conn.execute(
                                            "SELECT 1 FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                                            "WHERE s.root_swarm_id=? AND s.state='open' AND r.state IN ('waiting','idle','sleeping') AND r.pending_wake=1 LIMIT 1",
                                            (root_id,),
                                        ).fetchone() is not None
                                    )
                                    if has_pending:
                                        with _rs._REPLAY_LOCK:
                                            _rs._REPLAY_COOLDOWN[root_id] = now_m
                                        replay_targets.append(root_id)
                        retry_targets: list[str] = []
                        if callable(snap_fn) and callable(flush_fn):
                            pending_q: list[Any] = []
                            with contextlib.suppress(Exception):
                                pending_q = list(snap_fn() or [])
                            if pending_q:
                                for root_id in active_roots:
                                    if any(
                                        isinstance(q, Mapping)
                                        and (
                                            str(q.get("root_swarm_id") or "") in (root_id, "")
                                            or str(q.get("scope_id") or "") == root_id
                                        )
                                        for q in pending_q
                                    ):
                                        retry_targets.append(root_id)
                        # Open a single RW connection ONLY when an armed session actually has
                        # pending wakes or matching resumption retries; otherwise stay 100% RO.
                        if replay_targets or retry_targets:
                            rw_conn, rw_close = _rs._open_hook_conn(session_id)
                            if rw_conn is not None:
                                try:
                                    if replay_targets and callable(replay_fn):
                                        try:
                                            params = inspect.signature(replay_fn).parameters
                                        except Exception:
                                            params = {}
                                        for root_id in replay_targets:
                                            if "ctx" in params:
                                                replay_fn(rw_conn, root_id, ctx=_rs.get_plugin_ctx())
                                            else:
                                                replay_fn(rw_conn, root_id)
                                    if retry_targets and callable(flush_fn):
                                        for root_id in retry_targets:
                                            flush_fn(rw_conn, root_id, ctx=_rs.get_plugin_ctx())
                                finally:
                                    _rs._close_conn(rw_conn, force_close=rw_close)
                except Exception as exc:
                    logger.debug("pre_llm_call root owner rebind/replay skipped: %s", exc)

            scope_id = _rs._resolve_scope_for_session(conn, session_id)
            scope = _rs._scope_get(conn, scope_id) if scope_id else None
            has_open_scope = bool(
                scope_id
                and scope
                and str(scope.get("state") or "open").strip().lower() == "open"
                and not scope.get("closed_ts")
                and not _rs.is_scope_suspended(scope)
            )
            if composer_paste_turn1_arm:
                if not has_open_scope:
                    paste_hint = _with_host_defer_hint(session_id, _COMPOSER_PASTE_LAUNCH_ORIENTATION)
                    role_hint = f"{role_hint}\n\n{paste_hint}" if role_hint else paste_hint
                elif composer_paste_sticky_frozen_off:
                    armed_hint = _with_host_defer_hint(session_id, _rs._SWARM_ARMED_HINT)
                    role_hint = f"{role_hint}\n\n{armed_hint}" if role_hint else armed_hint
            # v31 Cut 2: on an active Tier-1 scope only an urgent steer, a compaction re-arm or a
            # long-run (>30 calls) recitation may reach the model; chatty ephemeral prose is dropped.
            tier1_lean = _scope_is_tier1_lean(scope)
            if tier1_lean and role_hint and not _tier1_hint_is_urgent(role_hint):
                role_hint = ""
            if tier1_lean:
                cold_hint = ""
            if scope_id and scope:
                root_id = str(scope.get("root_swarm_id") or scope_id)
                scope_open = str(scope.get("state") or "") == "open" and not scope.get("closed_ts")
                if scope_open and _rs._is_explicit_swarm_scope(conn, scope):
                    # A suspended scope (incl. `primary_unlocked` in loop_spec) or a durable
                    # `/swarm off` must never be re-armed by merely running another turn.
                    scope_disarmed = _rs.is_scope_suspended(scope) or _rs._is_opted_out(session_id)
                    _rs._session_coords_set(session_id, root_id, scope_id)
                    _rs._record_session_key_binding(session_id, str(kwargs.get("session_key") or ""))
                    _rs._mark_recent_swarm_session(session_id)
                    if not is_subagent and not scope_disarmed:
                        _rs.mark_swarm_opt_in(session_id, user_armed=True, durable_clear=False)
                    _rs._set_live_activity(session_id, kind="thinking", label="Thinking…", tool="", root_swarm_id=root_id, scope_id=scope_id)
                    try:
                        ld_rt = _rs._loop_driver()
                        if not bool(getattr(ld_rt, "_SHUTTING_DOWN", False)):
                            wd = _rs._watchdog()
                            ensure_fn = getattr(wd, "ensure_started", None) if wd is not None else None
                            if callable(ensure_fn):
                                ensure_fn(_rs.get_plugin_ctx())
                    except Exception:
                        pass

            steer_line = ""
            if scope_id and not (scope and (str(scope.get("state") or "open") == "closed" or scope.get("closed_ts"))):
                member = _rs._roster_row(conn, scope_id, session_id)
                canon_sid = str((member or {}).get("child_session") or session_id)
                if member is not None:
                    root_id = str((scope or {}).get("root_swarm_id") or scope_id)
                    _rs._session_coords_set(canon_sid, root_id, scope_id)
                    if session_id != canon_sid:
                        _rs._session_coords_set(session_id, root_id, scope_id)
                    _rs._record_session_key_binding(canon_sid, str(kwargs.get("session_key") or ""))
                row = conn.execute(
                    "SELECT id, sender_name, sender_session, body FROM messages "
                    "WHERE scope_id=? AND kind='steer' AND to_session IN (?, ?) "
                    "AND (steer_delivered_ts IS NULL OR steer_delivered_ts=0) ORDER BY id ASC LIMIT 1",
                    (scope_id, canon_sid, session_id),
                ).fetchone()
                if row is not None:
                    msg_id = int(row["id"])
                    if _mark_steer_seen_ram(canon_sid, msg_id):
                        sender = _rs._flat(row["sender_name"] or _rs._short_id(str(row["sender_session"] or "")), 80)
                        order = _rs._flat(str(row["body"] or "").replace(_rs.DATA_PREFIX, "[mail]"), 1600)
                        steer_line = f'{_rs.DATA_PREFIX} Update from {sender}: "{order}"'

            # Wave 28.5: deterministic shift-end handover on `/swarm pause` / `/swarm wrap`.
            handover_event = _handover_event_for_message(user_msg) if "user_message" in kwargs else ""
            if handover_event:
                try:
                    shift_mod_ev = _brain_focus_module("shift_ritual")
                    if shift_mod_ev is not None:
                        proj_ev = (
                            shift_mod_ev.resolve_project_root(conn, scope_id, scope)
                            if scope_id
                            else ""
                        ) or project_root_hint
                        if proj_ev and shift_mod_ev.mark_event_once(
                            f"{session_id}|{handover_event}|{scope_id or proj_ev}"
                        ):
                            shift_mod_ev.write_handover_entry(
                                project_root=proj_ev,
                                event=handover_event,
                                scope_id=scope_id or "",
                                summary=f"User requested /swarm {handover_event} before shift end",
                                state=f"session={session_id} scope={scope_id or '(none)'}",
                                next_priority="Resume from the latest HANDOVER entry and continue the active lane.",
                            )
                except Exception as exc:
                    logger.debug("shift-end handover skipped: %s", exc)

            # Wave 28.5: Manus-style recency-window `[COMPASS & FOCUS PULSE]` recitation.
            pulse_line = ""
            try:
                rec_mod = _brain_focus_module("recitation")
                shift_mod = _brain_focus_module("shift_ritual")
                scope_active = bool(
                    scope_id
                    and scope
                    and str(scope.get("state") or "open") != "closed"
                    and not scope.get("closed_ts")
                )
                if rec_mod is not None and scope_active:
                    rec_mod.bind_scope(session_id, scope_id)
                    if rec_mod.maybe_take_pulse(session_id, tier1=tier1_lean):
                        member_p = _rs._roster_row(conn, scope_id, session_id)
                        canon_p = str((member_p or {}).get("child_session") or session_id)
                        step_p = _rs._step_for_session(conn, scope_id, canon_p)
                        role_profile = str(
                            (member_p or {}).get("role_profile")
                            or (step_p or {}).get("role_profile")
                            or ""
                        )
                        role_name = str((member_p or {}).get("role_name") or "")
                        is_owner = str((scope or {}).get("owner_session") or "") == session_id
                        role_kind = rec_mod.classify_role_kind(
                            role_profile,
                            role_name,
                            is_owner=is_owner,
                            has_member=member_p is not None,
                        )
                        pkt = shift_mod.step_packet(step_p) if shift_mod is not None else {}
                        project_root_p = (
                            shift_mod.resolve_project_root(conn, scope_id, scope)
                            if shift_mod is not None
                            else ""
                        ) or project_root_hint
                        mission_dir_p = (
                            str(shift_mod.resolve_mission_dir(None, scope_id) or "")
                            if shift_mod is not None
                            else ""
                        )
                        lease_dir_p = ""
                        workstream_dir_p = ""
                        lane_statuses_p = ""
                        if role_kind in ("worker", "helper"):
                            if shift_mod is not None:
                                lease_dir_p = shift_mod.resolve_lease_dir(
                                    step_pkt=pkt,
                                    scope_id=scope_id,
                                    step_id=(step_p or {}).get("step_id") or 0,
                                    role=role_profile or role_name or "worker",
                                )
                        elif role_kind == "lead":
                            if shift_mod is not None:
                                workstream_dir_p = shift_mod.resolve_workstream_dir(
                                    step_pkt=pkt, scope_id=scope_id
                                )
                            try:
                                step_rows = conn.execute(
                                    "SELECT name, status FROM steps WHERE scope_id=? ORDER BY step_id LIMIT 12",
                                    (scope_id,),
                                ).fetchall()
                                labels = []
                                for r in step_rows:
                                    if hasattr(r, "keys"):
                                        labels.append(f"{r['name']}={r['status']}")
                                    else:
                                        labels.append(f"{r[0]}={r[1]}")
                                lane_statuses_p = ", ".join(labels)
                            except Exception:
                                lane_statuses_p = ""
                        pulse_line = rec_mod.build_pulse(
                            str(role_kind),
                            project_root=project_root_p,
                            mission_dir=mission_dir_p,
                            lease_dir=lease_dir_p,
                            workstream_dir=workstream_dir_p,
                            scope=scope,
                            member=member_p,
                            step=step_p,
                            lane_statuses=lane_statuses_p,
                        )
            except Exception as exc:
                logger.debug("focus pulse skipped: %s", exc)

            dyn_reminder = ""
            if not is_subagent and not tier1_lean:
                with _rs._OPT_IN_LOCK:
                    sticky_val = _rs._STICKY_PROMPT_MODE.get(session_id)
                    prev_dyn = _rs._DYN_REMINDER_SENT.get(session_id)
                if (
                    scope_id and scope and str(scope.get("state") or "") == "open"
                    and not scope.get("closed_ts") and not _rs.is_scope_suspended(scope)
                    and _rs._is_explicit_swarm_scope(conn, scope)
                ):
                    if sticky_val is False and prev_dyn != "open":
                        with _rs._OPT_IN_LOCK:
                            _rs._DYN_REMINDER_SENT[session_id] = "open"
                        dyn_reminder = _rs._DYNAMIC_SWARM_REMINDER
                else:
                    notice_det = _parse_swarm_notice_details(user_msg) if has_notice else None
                    is_final_wake = bool(notice_det and notice_det[4])
                    if is_final_wake and prev_dyn != "closed":
                        with _rs._OPT_IN_LOCK:
                            _rs._DYN_REMINDER_SENT[session_id] = "closed"
                        dyn_reminder = _rs._DYNAMIC_POST_CLOSE_REMINDER

            interaction_line = ""
            concierge_line = ""
            try:
                member_ctx = None
                if scope_id:
                    try:
                        member_ctx = _rs._roster_row(conn, scope_id, session_id)
                    except Exception:
                        member_ctx = None
                teammate = bool(is_subagent or member_ctx is not None)
                session_armed = bool(was_armed_before_hook)
                if (
                    scope_id
                    and scope
                    and not pulse_line
                    and not tier1_lean
                    and not is_slash_swarm_cmd
                    and not steer_line
                    and not has_notice
                    and not has_sender_notice
                    and (session_armed or teammate)
                    and str(scope.get("state") or "open") == "open"
                    and not scope.get("closed_ts")
                ):
                    try:
                        lp_ctx = json.loads(str(scope.get("loop_spec_json") or "{}"))
                    except Exception:
                        lp_ctx = {}
                    if not isinstance(lp_ctx, dict):
                        lp_ctx = {}
                    _scope_paused_or_frozen = bool(
                        lp_ctx.get("suspended")
                        or lp_ctx.get("user_stopped")
                        or lp_ctx.get("primary_unlocked")
                        or _rs.is_scope_suspended(scope)
                        or _rs._get_scope_budget_frozen(scope_id)
                    )
                    proj_ctx = str(
                        lp_ctx.get("project_root") or lp_ctx.get("cwd") or project_root_hint or ""
                    ).strip()
                    run_ov_ctx: dict[str, Any] = {}
                    for _k in ("interaction_mode", "proactive_suggestions"):
                        if lp_ctx.get(_k) is not None:
                            run_ov_ctx[_k] = lp_ctx.get(_k)
                    if kwargs.get("interaction_mode") is not None:
                        run_ov_ctx["interaction_mode"] = kwargs.get("interaction_mode")
                    if kwargs.get("proactive_suggestions") is not None:
                        run_ov_ctx["proactive_suggestions"] = kwargs.get("proactive_suggestions")
                    # CONCIERGE: hard-suppress Concierge pitches and repeating PYRAMID (default)
                    # boilerplate on open/suspended/frozen swarms (only inject when room mode or
                    # explicit non-default interaction override is active and scope is not frozen).
                    if not _scope_paused_or_frozen:
                        resolve_iv_fn = getattr(_policies, "resolve_interaction_mode", None)
                        mode_eff = (
                            str(resolve_iv_fn(project_root=proj_ctx, run_override=run_ov_ctx) or "pyramid")
                            if callable(resolve_iv_fn)
                            else "pyramid"
                        )
                        if mode_eff != "pyramid":
                            directive_fn = getattr(_policies, "interaction_mode_directive", None)
                            if callable(directive_fn):
                                interaction_line = str(directive_fn(mode_eff, teammate=teammate) or "")
                    # Never inject Concierge / catalog pitches on an already-open, suspended, or frozen swarm.
                    concierge_line = ""
            except Exception as exc:
                logger.debug("interaction/concierge context skipped: %s", exc)

            # KV-cache hygiene: place stable session/project orientation blocks first and
            # volatile per-turn notices (pulse, role_hint, rearmed, cold_hint, steer) strictly
            # in the trailing tail so any shared prefix stays byte-stable across turns.
            stable_parts = [
                p
                for p in (
                    shift_packet,
                    dyn_reminder,
                    interaction_line,
                    concierge_line,
                )
                if p
            ]
            volatile_tail_parts = [
                p
                for p in (
                    role_hint,
                    rearmed,
                    cold_hint,
                    pulse_line,
                    steer_line[: _rs.REARM_MAX_CHARS] if steer_line else "",
                )
                if p
            ]
            ctx_parts = [*stable_parts, *volatile_tail_parts]
            if ctx_parts:
                combined = "\n\n".join(ctx_parts)
                return {"context": combined[: max(256, _rs.REARM_MAX_CHARS * 2)]}
            return None
        finally:
            _rs._close_conn(conn, force_close=must_close)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm pre_llm_call error (fail-open): %s", exc)
        return None


def _compaction_worker_rearm_lines(
    conn: Any, scope_id: str, sid: str, member: Any, scope: Any, bus_m: Any
) -> list[str]:
    """CTX-03: the exact lane contract a compacted teammate must not lose.

    A compacted worker wakes up with a summary and no memory of *where* it works or *what*
    proves the work is done. Re-injecting the active step id, role, worktree / workspace
    root, allowed paths, acceptance/evidence command, and step constraints turns
    post-compaction amnesia into a single cheap paragraph.
    """
    bits: list[str] = []
    try:
        step = None
        step_fn = getattr(bus_m, "step_for_session", None)
        if callable(step_fn):
            with contextlib.suppress(Exception):
                step = step_fn(conn, scope_id, sid)
        if not step:
            with contextlib.suppress(Exception):
                row = conn.execute(
                    "SELECT * FROM steps WHERE scope_id=? AND child_session=? "
                    "ORDER BY (status='active') DESC, (status='waiting') DESC, step_id DESC LIMIT 1",
                    (scope_id, str((member or {}).get("child_session") or sid)),
                ).fetchone()
                step = dict(row) if row is not None else None
        packet: dict[str, Any] = {}
        if step:
            with contextlib.suppress(Exception):
                raw_pkt = step.get("work_packet_json")
                packet = json.loads(raw_pkt) if isinstance(raw_pkt, str) else (raw_pkt or {})
            if not isinstance(packet, dict):
                packet = {}
        vision: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            raw_vis = (scope or {}).get("vision_anchor_json")
            vision = json.loads(raw_vis) if isinstance(raw_vis, str) else (raw_vis or {})
        if not isinstance(vision, dict):
            vision = {}
        loop_spec: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            raw_loop = (scope or {}).get("loop_spec_json")
            loop_spec = json.loads(raw_loop) if isinstance(raw_loop, str) else (raw_loop or {})
        if not isinstance(loop_spec, dict):
            loop_spec = {}

        role_name = str((member or {}).get("role_name") or "").strip()
        role_profile = str((member or {}).get("role_profile") or (step or {}).get("role_profile") or "").strip()
        if role_name or role_profile:
            bits.append(
                "role: " + (f"@{role_name}" if role_name else "") + (f" ({role_profile})" if role_profile else "")
            )
        if step:
            lane = str(step.get("lane_key") or step.get("name") or step.get("step_id") or "").strip()
            bits.append(
                f"active step: #{int(step.get('step_id') or 0)} "
                f"({_rs._flat(lane, 64)}) status={step.get('status') or 'active'} "
                f"attempt {int(step.get('attempt') or 1)}/{int(step.get('max_attempts') or 1)}"
            )
            step_name = str(step.get("name") or "").strip()
            if step_name and step_name != lane:
                bits.append(f"step name: {_rs._flat(step_name, 96)}")
            objective = str(packet.get("objective") or packet.get("brief") or "").strip()
            if objective:
                bits.append(f"objective: {_rs._flat(objective, 320)}")
        worktree = str((member or {}).get("worktree_path") or packet.get("worktree_path") or "").strip()
        if not worktree:
            worktree = str(
                (member or {}).get("workspace_root")
                or packet.get("workspace_root")
                or packet.get("cwd")
                or packet.get("project_root")
                or loop_spec.get("project_root")
                or ""
            ).strip()
        if worktree:
            wt_field = str((member or {}).get("worktree_path") or packet.get("worktree_path") or "").strip()
            label = "worktree" if wt_field else "workspace root"
            bits.append(f"{label}: {_rs._flat(worktree, 240)}")
        allowed_raw = (member or {}).get("allowed_paths_json")
        allowed: Any = []
        if isinstance(allowed_raw, str):
            with contextlib.suppress(Exception):
                allowed = json.loads(allowed_raw)
        elif isinstance(allowed_raw, (list, tuple)):
            allowed = list(allowed_raw)
        if not allowed:
            allowed = packet.get("allowed_paths") or []
        if isinstance(allowed, (list, tuple)) and allowed:
            allowed_txt = ", ".join(str(p).strip() for p in allowed if str(p).strip())[:400]
            if allowed_txt:
                bits.append(f"allowed paths: {allowed_txt}")
        evidence = str((step or {}).get("evidence_cmd") or packet.get("acceptance_cmd") or "").strip()
        if evidence:
            bits.append(f"acceptance/evidence cmd: {_rs._flat(evidence, 240)}")
        constraints = str(packet.get("out_of_scope") or "").strip()
        if constraints:
            bits.append(f"constraints: {_rs._flat(constraints, 400)}")
        scope_constraints = str(vision.get("constraints") or "").strip()
        if scope_constraints and scope_constraints != constraints:
            bits.append(f"scope constraints: {_rs._flat(scope_constraints, 400)}")
        acceptance = str(vision.get("acceptance") or "").strip()
        if acceptance and acceptance != evidence:
            bits.append(f"acceptance criteria: {_rs._flat(acceptance, 320)}")
    except Exception as exc:
        logger.debug("compaction worker re-arm block skipped (%s / %s): %s", scope_id, sid, exc)
        return []
    if bits:
        bits.append(
            "Work only inside that workspace, re-read the lane's files before editing, and bind "
            "verification evidence to this step before `hive_submit`."
        )
    return bits


def _on_post_compaction(
    *,
    session_id: str = "",
    old_session_id: str = "",
    kind: Any = None,
    reason: Any = None,
    before_tokens: Any = None,
    after_tokens: Any = None,
    messages_removed: Any = None,
    **_: Any,
) -> None:
    try:
        targets = [sid for sid in (session_id, old_session_id) if sid]
        if not targets:
            return None
        conn, must_close = _rs._open_hook_conn(session_id)
        if conn is None and old_session_id:
            conn, must_close = _rs._open_hook_conn(old_session_id)
        if conn is None:
            return None
        try:
            bus_m = _rs._bus_mod()
            if old_session_id and session_id and old_session_id != session_id:
                tip_fn = getattr(bus_m, "roster_update_tip", None)
                if callable(tip_fn):
                    try:
                        tip_fn(conn, old_session_id, session_id, bump_compaction=True)
                    except Exception:
                        pass
                _rs._tip_alias_set(session_id, _rs._tip_alias_get(old_session_id) or old_session_id)
                if _rs._is_opted_in_ram(old_session_id):
                    _rs.mark_swarm_opt_in(session_id, slash_or_skill=_rs._is_slash_or_skill_opted_in(old_session_id), user_armed=True)
                # RACE-10: preserve RAM opt_out, _TURN_STATUS_ONLY, _REARM, and _CONVERSATION_ROOMS on rotation.
                if _rs._is_opted_out_ram(old_session_id):
                    _rs.mark_swarm_opt_out(session_id, persist=False)
                if _rs._is_turn_status_only(old_session_id):
                    _rs._mark_turn_status_only(session_id, True)
                # CI5-06: route rotation copy through _rearm_put to enforce REARM_CAP / REARM_MAX_CHARS.
                with _rs._REARM_LOCK:
                    old_rearm = _rs._REARM.get(old_session_id)
                    already_has_new = session_id in _rs._REARM
                if old_rearm and not already_has_new:
                    old_rearm_txt = old_rearm[1] if isinstance(old_rearm, tuple) and len(old_rearm) >= 2 else old_rearm
                    if old_rearm_txt:
                        _rearm_put(session_id, str(old_rearm_txt))
                with contextlib.suppress(Exception):
                    old_room = _rs._room_key_for_session(old_session_id)
                    if old_room and old_room != old_session_id:
                        _rs._bind_conversation_room(session_id, old_room)
                with _rs._OPT_IN_LOCK:
                    if old_session_id in _rs._STICKY_PROMPT_MODE and session_id not in _rs._STICKY_PROMPT_MODE:
                        _rs._STICKY_PROMPT_MODE[session_id] = _rs._STICKY_PROMPT_MODE[old_session_id]
                        _rs._STICKY_PROMPT_MODE.move_to_end(session_id)
                        while len(_rs._STICKY_PROMPT_MODE) > _rs._TELEMETRY_CAP:
                            _rs._STICKY_PROMPT_MODE.popitem(last=False)

            handover_written: set[str] = set()
            for sid in dict.fromkeys(targets):
                scope_id = _rs._resolve_scope_for_session(conn, sid, prefer_owned=True)
                if not scope_id:
                    continue
                member = _rs._roster_row(conn, scope_id, sid)
                if member and member.get("child_session"):
                    _rs._tip_alias_set(sid, str(member["child_session"]))
                scope = _rs._scope_get(conn, scope_id)
                if not scope:
                    continue
                root_id = str(scope.get("root_swarm_id") or scope_id)
                _rs._session_coords_set(sid, root_id, scope_id)
                with contextlib.suppress(Exception):
                    _rec_comp = _brain_focus_module("recitation")
                    if _rec_comp is not None:
                        _rec_comp.note_compaction(sid)
                scope_state = str(scope.get("state") or "").strip().lower()
                closed_by = str(scope.get("closed_by") or "").strip().lower()
                raw_lp_comp = scope.get("loop_spec_json")
                if isinstance(raw_lp_comp, Mapping):
                    _lp_comp = raw_lp_comp
                elif isinstance(raw_lp_comp, str) and raw_lp_comp.strip():
                    try:
                        _lp_comp = json.loads(raw_lp_comp)
                    except Exception:
                        _lp_comp = {}
                else:
                    _lp_comp = {}
                _is_user_stopped_comp = bool(isinstance(_lp_comp, Mapping) and _lp_comp.get("user_stopped"))
                # RACE-02 / CI5-06 / MF5-07: never re-arm or register lineage on closed/closing/cancelled/suspended/user-stopped scopes.
                if (
                    scope_state in ("closed", "closing", "cancelled", "canceled", "suspended")
                    or scope.get("closed_ts")
                    or closed_by in ("user_stop", "user_cancel", "cancelled", "canceled")
                    or _is_user_stopped_comp
                    or _rs.is_scope_suspended(scope)
                ):
                    continue
                if old_session_id and session_id and old_session_id != session_id:
                    lin_reg = getattr(bus_m, "lineage_register", None)
                    if callable(lin_reg):
                        override = _rs._explicit_db_override()
                        base_db = override or str(_rs._db_path())
                        root_owner = str(scope.get("owner_session") or old_session_id).strip()
                        lin_res = getattr(bus_m, "lineage_resolve", None)
                        if callable(lin_res):
                            for q_sid, q_sc in ((old_session_id, root_id), ("", root_id)):
                                try:
                                    prev_route = lin_res(q_sid, scope_id=q_sc, base_db_path=base_db)
                                    if prev_route and prev_route.get("root_owner_session"):
                                        root_owner = str(prev_route["root_owner_session"]).strip()
                                        break
                                except Exception:
                                    pass
                        try:
                            lin_reg(
                                session_id,
                                root_owner,
                                root_id,
                                scope_id,
                                tip_session_id=session_id,
                                db_path=override or None,
                                base_db_path=base_db,
                            )
                        except Exception:
                            pass
                if not _rs._is_explicit_swarm_scope(conn, scope):
                    continue
                parts: list[str] = [f"swarm ({scope.get('state', 'open')})"]
                # Wave 28.18B: restore the <= 250-token Active Seat Capsule after compaction so
                # the compacted seat still knows its lease, COMPASS.md and exact objective.
                with contextlib.suppress(Exception):
                    _pkts_mod = _import_plugin_module(__package__, "_runner.packets")
                    if _pkts_mod is not None:
                        _capsule = str(
                            _pkts_mod.compile_active_seat_capsule(conn, scope_id, sid) or ""
                        ).strip()
                        if _capsule:
                            parts.append("ACTIVE SEAT CAPSULE: " + _capsule)
                anchor_raw = scope.get("vision_anchor_json") or "{}"
                try:
                    anchor = json.loads(anchor_raw) if isinstance(anchor_raw, str) else (anchor_raw or {})
                except Exception:
                    anchor = {}
                goal = _rs._flat(anchor.get("goal") or anchor.get("objective") or "", 640)
                if goal:
                    parts.append(f"goal: {goal}")

                # RACE-02 / CI5-06: never send worker edit/hive_submit instructions to Primary or coordinators.
                _is_coord_member = bool(
                    member is not None
                    and _policies.is_coordinator_role(str((member or {}).get("role_profile") or ""))
                )
                worker_bits = (
                    _compaction_worker_rearm_lines(conn, scope_id, sid, member, scope, bus_m)
                    if (member is not None and not _is_coord_member)
                    else []
                )
                if worker_bits:
                    # Placed before plan/claims so a long plan can never truncate the exact
                    # paths and acceptance command the worker needs after compaction.
                    parts.append("worker re-arm: " + " · ".join(worker_bits))

                plan_raw = scope.get("plan_json") or "{}"
                try:
                    plan = json.loads(plan_raw) if isinstance(plan_raw, str) else (plan_raw or {})
                except Exception:
                    plan = {}
                if plan:
                    parts.append(f"plan: {_rs._flat(json.dumps(plan, separators=(',', ':')), 880)}")

                step_rows = conn.execute(
                    "SELECT name, status FROM steps "
                    "WHERE scope_id=? AND status IN ('active','waiting','pending') ORDER BY step_id ASC LIMIT 24",
                    (scope_id,),
                ).fetchall()
                if step_rows:
                    step_txt = ", ".join(
                        f"{_rs._flat(r['name'], 96)} ({r['status']})"
                        for r in step_rows
                    )
                    parts.append(f"tasks: {step_txt}")

                claim_rows = conn.execute(
                    "SELECT item, holder_session FROM claims WHERE scope_id=? AND expires_ts>? LIMIT 20",
                    (scope_id, time.time()),
                ).fetchall()
                if claim_rows:
                    c_txt = ", ".join(
                        f"{_rs._flat(r['item'], 128)}@{_rs._short_id(str(r['holder_session']), 6)}"
                        for r in claim_rows
                    )
                    parts.append(f"claims: {c_txt}")

                digest = f"{_rs.DATA_PREFIX} Context summary after compaction:\n" + "\n".join(parts)
                # Preserve section newlines while scrubbing non-printable control chars.
                digest_clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", digest)[: _rs.REARM_MAX_CHARS]
                _rearm_put(sid, digest_clean)
                if scope_id not in handover_written:
                    try:
                        _shift_comp = _brain_focus_module("shift_ritual")
                        if _shift_comp is not None:
                            _proj_comp = _shift_comp.resolve_project_root(conn, scope_id, scope)
                            if _proj_comp:
                                _shift_comp.write_handover_entry(
                                    project_root=_proj_comp,
                                    event="post_compaction",
                                    scope_id=scope_id,
                                    summary=str(digest_clean)[:1200],
                                    state=(
                                        f"session={sid} kind={kind or ''} reason={reason or ''} "
                                        f"messages_removed={messages_removed or 0}"
                                    ),
                                    next_priority="Continue the active lane from the post-compaction digest.",
                                )
                                handover_written.add(scope_id)
                    except Exception as exc:
                        logger.warning("post_compaction handover write failed (%s): %s", scope_id, exc)
        finally:
            _rs._close_conn(conn, force_close=must_close)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm post_compaction failed: %s", exc)


def _on_post_llm_call(*, session_id: str = "", **kwargs: Any) -> None:
    try:
        sid = str(session_id or "").strip()
        if not sid:
            return
        failed = bool(
            kwargs.get("error")
            or kwargs.get("cancelled")
            or kwargs.get("aborted")
            or kwargs.get("failed")
        )
        if failed:
            clear_pending_final_notices(sid)
        else:
            confirm_final_notice_delivered(sid)
        canon = _rs._tip_alias_get(sid) or sid
        coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
        if coords is not None or canon in _rs.LIVE_ACTIVITY or sid in _rs.LIVE_ACTIVITY:
            _rs.touch_live_activity(
                canon, activity_kind="waiting_tool", kind="thinking", label="Executing turn…",
                detail="Executing tool calls", tool="", root_swarm_id=coords[0] if coords else "",
                scope_id=coords[1] if coords else "", keep_since_ts=False, min_interval_s=0.0,
            )
    except Exception as exc:
        logger.debug("post_llm_call live activity update skipped: %s", exc)


def _on_interim_message(*, session_id: str = "", text: Any = "", already_streamed: bool = False, **_: Any) -> None:
    try:
        sid = str(session_id or "").strip()
        raw_txt = str(text or "").strip()
        if not sid or not raw_txt:
            return
        coords = _rs._resolve_swarm_coords(sid)
        if not coords:
            return
        root_id, scope_id = coords
        canon = _rs._tip_alias_get(sid) or sid
        short = _rs._flat(raw_txt, 80) or "Responding…"
        _rs._set_live_activity(canon, kind="commentary", label=short, detail=_rs._flat(raw_txt, 120), tool="", root_swarm_id=root_id, scope_id=scope_id)
        if not already_streamed:
            _event_hub.stream_set_text(canon, raw_txt, root_swarm_id=root_id, scope_id=scope_id, append=False)
    except Exception as exc:
        logger.debug("on_interim_message skipped: %s", exc)


SYSTEM_PROMPT_SECTION_MAX_CHARS = _rs.SYSTEM_PROMPT_SECTION_MAX_CHARS
DEFERRED_HIVE_SECTION_MAX_CHARS = _rs.DEFERRED_HIVE_SECTION_MAX_CHARS

_ROOT_PROMPT_PREFIX = (
    "You are Primary (orchestrator): own the goal, architecture, and final delivery. "
    "Never edit files, run builds/tests/browsers, or call `delegate_task` solo while a swarm is open "
    "(tools resume on suspend, close, or cancel).\n"
    "Launch Turn 1 via `hive_scope(action='launch', goal=<1-3 sentence goal, <=1 KB>, pin_sources=[...], steps=[...])` "
    "(parallel specialists default; `wait=False` interactive, `wait=True` one-shot only). End your turn cleanly — you wake on close, `needs_you`, or freeze. "
    "Control: `hive_scope` `budget`/`limits`/`set_limits`/`unfreeze`/`config`/`inspect`/`step_control`/`member_control` "
    "(`0`=unlimited; Primary stays unlocked under `pause_workers`). "
    "`cancel` aborts without merge (`state='cancelled'`). Keep replies free of internal IDs/tags. "
    "Inspect proof read-only or push gaps via `hive_post`. Never edit bundled skills or global memory.\n"
    f"{_rs._AUTHORITY_ORDER}"
)

# Hosts whose ``ctx.register_tool`` lacks the ``defer`` parameter (stock Hermes) cannot mark
# hive_* as never-deferred, so the host's deferral layer hides them behind the tool_search
# bridge. The extra prompt section below tells Primary to reach them in one direct hop.
_HOST_TOOL_DEFER_SUPPORTED = True
_HOST_DEFERRED_HIVE_HINT = (
    "Host note: the `hive_*` swarm tools are deferred on this host. Invoke them directly by name in ONE "
    "`tool_call` hop with `calls` as a raw JSON array (never a quoted string), e.g. "
    "`tool_call(calls=[{'name': 'hive_scope', 'arguments': {'action': 'launch', ...}}])`. "
    "Do NOT call `tool_search` first — they are already registered and callable as-is."
)


def _set_host_tool_defer_support(supported: bool) -> None:
    """Record whether the host's ``register_tool`` accepts ``defer`` (stock hosts do not)."""
    global _HOST_TOOL_DEFER_SUPPORTED
    _HOST_TOOL_DEFER_SUPPORTED = bool(supported)


def _with_host_defer_hint(session_id: str, role_hint: str) -> str:
    """Append the stock-host one-hop note to a mid-session armed hint, at most once.

    The host composes plugin system-prompt sections once per session and reuses that text for
    the rest of the session (KV-cache safety). A session that starts cold therefore renders
    ``hermes-swarm-host-defer`` as "" and never re-renders it, even after the swarm is armed
    later. The role-hint channel is the only mid-session delivery path left, so a queued
    ``_SWARM_ARMED_HINT`` (natural-language opt-in or ``/swarm``/``/swarm-goal``) carries the
    one-hop ``tool_call`` instruction with it exactly once.
    """
    note = "" if _HOST_TOOL_DEFER_SUPPORTED else _HOST_DEFERRED_HIVE_HINT
    if not note or not role_hint or note in role_hint:
        return role_hint
    if _rs._SWARM_ARMED_HINT not in role_hint:
        return role_hint
    sid = str(session_id or "").strip()
    with _rs._OPT_IN_LOCK:
        frozen_off = _rs._STICKY_PROMPT_MODE.get(sid) is False
    if not frozen_off:
        # Turn-1 arm: the section still renders armed on the next compose and carries the note.
        return role_hint
    return f"{role_hint}\n\n{note}"


def _session_is_armed(session_id: str) -> bool:
    """Return True when ``session_id`` is an armed/active explicit swarm Primary (no sticky write)."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    if _rs._is_opted_out(sid):
        return False
    if _rs._is_opted_in_ram(sid):
        return True
    db_file = _rs._resolve_hook_db_path(sid)
    if not (db_file and (not _rs._db_missing_for_default_open(db_file) or not _rs._is_default_open())):
        return False
    conn, must_close = _rs._open_hook_conn(sid, read_only=True)
    if conn is None:
        return False
    try:
        scope_id = _rs._resolve_scope_for_session(conn, sid, prefer_owned=True)
        if not scope_id:
            return False
        scope = _rs._scope_get(conn, scope_id)
        if not scope or _rs.is_scope_suspended(scope):
            return False
        return bool(_rs._is_explicit_swarm_scope(conn, scope))
    except Exception:
        return False
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _system_prompt_section(session_info: Mapping[str, Any]) -> str:
    """Sticky-per-session prompt section: empty for subagents/non-swarm; frozen after Turn 1 for KV-cache safety."""
    if not isinstance(session_info, Mapping):
        return ""
    if str(session_info.get("platform") or "").strip().lower() == "subagent":
        return ""
    sid = str(session_info.get("session_id") or "").strip()
    if not sid:
        return ""
    with _rs._OPT_IN_LOCK:
        sticky = _rs._STICKY_PROMPT_MODE.get(sid)
    if sticky is not None:
        return _ROOT_PROMPT_PREFIX if sticky else ""

    result_flag = _session_is_armed(sid)

    with _rs._OPT_IN_LOCK:
        _rs._STICKY_PROMPT_MODE[sid] = result_flag
        _rs._STICKY_PROMPT_MODE.move_to_end(sid)
        while len(_rs._STICKY_PROMPT_MODE) > _rs._TELEMETRY_CAP:
            _rs._STICKY_PROMPT_MODE.popitem(last=False)
    return _ROOT_PROMPT_PREFIX if result_flag else ""


def _deferred_hive_tool_section(session_info: Mapping[str, Any]) -> str:
    """Stock-host fallback: one-hop ``tool_call`` guidance, only for an armed swarm Primary.

    Registered only when ``ctx.register_tool`` has no ``defer`` parameter. Kept as its own
    section so ``_system_prompt_section`` stays byte-identical for KV-cache and existing
    contracts.
    """
    if _HOST_TOOL_DEFER_SUPPORTED or not isinstance(session_info, Mapping):
        return ""
    if str(session_info.get("platform") or "").strip().lower() == "subagent":
        return ""
    sid = str(session_info.get("session_id") or "").strip()
    if not sid:
        return ""
    # Pin first (Turn-0 immutability): the deferred section must follow the same frozen sticky
    # decision as ``_system_prompt_section`` and never re-evaluate live DB state mid-session.
    _system_prompt_section(session_info)
    with _rs._OPT_IN_LOCK:
        sticky = _rs._STICKY_PROMPT_MODE.get(sid)
    armed = bool(sticky) if sticky is not None else _session_is_armed(sid)
    return _HOST_DEFERRED_HIVE_HINT if armed else ""


_ROLE_PROFILE_DESCRIPTIONS_FALLBACK: dict[str, str] = {
    "coordinator": "manages multi-workstream plans and delegates tasks",
    "lead": "leads a scoped sub-team or nested workstream",
    "briefer": "gathers upfront context and constraints",
    "architect": "designs system structure, interfaces, and plans",
    "strategist": "shapes roadmap, tradeoffs, and priorities",
    "librarian": "indexes docs, references, and existing knowledge",
    "researcher": "investigates sources read-only and synthesizes findings",
    "coder": "implements code changes and unit tests",
    "debugger": "reproduces defects and lands targeted fixes",
    "security": "audits security boundaries and vulnerabilities (read-only)",
    "perf": "profiles bottlenecks and improves performance",
    "devops": "handles builds, CI, packaging, and environment setup",
    "designer": "creates UX flows, visual layouts, and design specs",
    "documenter": "writes user and developer documentation",
    "editor": "edits prose, clarity, and structure",
    "auditor": "audits compliance, accuracy, and gaps (read-only)",
    "verifier": "independently checks deliverables against requirements (read-only)",
    "breaker": "stress-tests edge cases and failure modes (read-only)",
    "critic": "reviews quality, assumptions, and completeness (read-only)",
    "refinery": "integrates, reconciles, and cleans up merged changes",
    "secretary": "tracks status, notes, and summaries",
    "chore": "runs routine repo hygiene and cleanup",
    "planner": "breaks goals into ordered steps and dependencies",
    "analyst": "analyzes data, metrics, and evidence",
    "synthesizer": "combines findings from multiple inputs into one deliverable",
    "kaizen": "maintenance, read-only: tracks improvement proposals",
    "cartographer": "maintenance, read-only: maps repository structure",
    "coach": "maintenance, read-only: reviews process and coaching notes",
    "calibrator": "maintenance, read-only: evaluates metrics and thresholds",
    "alchemist": "maintenance, read-only: proposes prompt/workflow refinements",
    "warden": "maintenance, read-only: gates maintenance proposals against policy",
}


def _delegation_role_profile_description() -> str:
    """Plain-English description of swarm role profiles, reading live ROLE_PROFILES when available."""
    profiles = getattr(_policies, "ROLE_PROFILES", None)
    stewards = set(getattr(_policies, "STEWARD_ROLE_NAMES", ())) or {
        "kaizen", "cartographer", "coach", "calibrator", "alchemist", "warden",
    }
    ordered_names: list[str] = list(profiles.keys()) if isinstance(profiles, Mapping) else list(_ROLE_PROFILE_DESCRIPTIONS_FALLBACK.keys())
    for fallback_name in _ROLE_PROFILE_DESCRIPTIONS_FALLBACK:
        if fallback_name not in ordered_names:
            ordered_names.append(fallback_name)
    core_items: list[str] = []
    steward_items: list[str] = []
    for rname in ordered_names:
        prof = profiles.get(rname) if isinstance(profiles, Mapping) else None
        raw_desc = str(getattr(prof, "description", "") or "").strip() if prof is not None else ""
        desc = raw_desc or _ROLE_PROFILE_DESCRIPTIONS_FALLBACK.get(rname, "")
        if rname in stewards or (prof is not None and bool(getattr(prof, "steward", False))):
            if desc and not desc.lower().startswith("maintenance"):
                desc = f"maintenance, read-only: {desc}"
            steward_items.append(f"{rname} ({desc})" if desc else f"{rname} (maintenance, read-only)")
        else:
            core_items.append(f"{rname} ({desc})" if desc else rname)
    parts = ["Swarm role profile: " + "; ".join(core_items) + "."]
    if steward_items:
        parts.append("Steward roles (maintenance/read-only): " + "; ".join(steward_items) + ".")
    parts.append("Domain aliases are also accepted.")
    return " ".join(parts)


def _register_delegation_provider(ctx: Any) -> None:
    try:
        from agent.delegation_provider import DelegationProvider, ROUTE_KEYS
    except ImportError:
        return
    if not hasattr(ctx, "register_delegation_provider"):
        return

    class _SwarmDelegationProvider(DelegationProvider):
        @property
        def name(self) -> str:
            return "hermes-swarm"

        @property
        def display_name(self) -> str:
            return "Hermes Swarm"

        @property
        def summary(self) -> str:
            return "Per-role model, provider, reasoning_effort, and service_tier from swarm_model_tiers."

        def task_parameters(self, config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
            return {
                "role_profile": {
                    "type": "string",
                    "description": _delegation_role_profile_description(),
                }
            }

        def route_task(self, task: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
            base = {k: v for k, v in config.items() if k in ROUTE_KEYS and k != "service_tier"}
            role = str(task.get("role_profile") or task.get("role") or "").strip().lower()
            settings = self.settings(config)
            backend_tiers = settings.get("tiers") if isinstance(settings.get("tiers"), Mapping) else settings
            with _rs._CONFIG_LOCK:
                plugin_tiers = dict(_rs._MODEL_TIERS)
            tiers: dict[str, Any] = {**plugin_tiers, **(dict(backend_tiers) if isinstance(backend_tiers, Mapping) else {})}
            picked: Mapping[str, Any] | None = None
            if role and isinstance(tiers.get(role), Mapping):
                picked = tiers[role]
            elif role:
                prof = _policies.resolve_role_profile(role)
                tier_key = getattr(prof, "default_model_tier", "") if prof is not None else ""
                if tier_key and isinstance(tiers.get(tier_key), Mapping):
                    picked = tiers[tier_key]
            if isinstance(picked, Mapping):
                for k, v in picked.items():
                    if k in ROUTE_KEYS and v is not None:
                        base[k] = v
            return base

    try:
        ctx.register_delegation_provider(_SwarmDelegationProvider())
    except Exception as exc:
        logger.debug("hermes-swarm DelegationProvider registration skipped: %s", exc)

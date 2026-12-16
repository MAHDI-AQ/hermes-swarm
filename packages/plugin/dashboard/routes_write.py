"""Root-owner write dashboard HTTP routes: ``/say``, ``/campaign/control``, ``/approvals/resolve``, ``/fork``."""

from __future__ import annotations

import contextlib
import importlib
import inspect
import json
import os
import sqlite3
import sys
import time
from collections.abc import Mapping
from typing import Any

from . import attachments as _attachments
from . import auth as _auth
from .auth import Request, Response


# ── Wave 28.6B: interaction mode (pyramid default vs room opt-in) ────────────


def _runtime_state_module() -> Any:
    """Resolve ``runtime_state`` for the plugin (package, facade or flat load)."""
    pkg = ""
    try:
        bus_mod = _auth._bus_module()
        pkg = str(getattr(bus_mod, "__name__", "") or "").rpartition(".")[0]
    except Exception:
        pkg = ""
    for cand in ([f"{pkg}.runtime_state"] if pkg else []) + ["hermes_swarm.runtime_state", "runtime_state"]:
        try:
            return importlib.import_module(cand)
        except Exception:
            continue
    return None


def _dashboard_policies_config() -> Any:
    """Resolve ``_policies.config`` (Wave 28.6A interaction resolver) for the dashboard."""
    pkg = ""
    try:
        bus_mod = _auth._bus_module()
        pkg = str(getattr(bus_mod, "__name__", "") or "").rpartition(".")[0]
    except Exception:
        pkg = ""
    for cand in ([f"{pkg}._policies.config"] if pkg else []) + ["hermes_swarm._policies.config", "_policies.config"]:
        try:
            return importlib.import_module(cand)
        except Exception:
            continue
    return None


def _interaction_mode(payload: Mapping[str, Any] | None = None) -> str:
    """``pyramid`` (default) or ``room``: explicit body > env > plugin config > runtime config."""
    explicit = str((payload or {}).get("interaction_mode") or "").strip().lower()
    if explicit in ("pyramid", "room"):
        return explicit
    env = (os.environ.get("HERMES_SWARM_INTERACTION_MODE") or "").strip().lower()
    if env in ("pyramid", "room"):
        return env
    pcfg = _dashboard_policies_config()
    resolver = getattr(pcfg, "resolve_interaction_mode", None) if pcfg is not None else None
    if callable(resolver):
        try:
            mode = str(resolver(None) or "").strip().lower()
            if mode in ("pyramid", "room"):
                return mode
        except Exception:
            pass
    rs = _runtime_state_module()
    fn = getattr(rs, "get_runtime_config", None) if rs is not None else None
    if callable(fn):
        try:
            cfg = fn() or {}
            mode = str((cfg.get("interaction_mode") if isinstance(cfg, Mapping) else "") or "").strip().lower()
            if mode in ("pyramid", "room"):
                return mode
        except Exception:
            pass
    return "pyramid"


def room_settings(payload: dict[str, Any] | None = None, request: Any = None, response: Any = None) -> dict[str, Any]:
    """Read-only interaction-mode envelope the Cockpit uses to show or tuck the room composer."""
    mode = _interaction_mode(payload or {})
    return {
        "ok": True,
        "interaction_mode": mode,
        "room_composer": mode == "room",
        "direct_say": mode == "room",
        "hint": (
            "Room mode: direct @agent chat is on."
            if mode == "room"
            else "Pyramid mode: you talk to Primary; the team runs underneath."
        ),
    }


def _tools_scope_lifecycle() -> Any:
    """Resolve the tools' ``scope_lifecycle`` module in package, facade or flat loads.

    The dashboard must not import app internals, and the plugin's tool subpackage may be loaded
    under the installed package name, the test harness package, or a bare ``_tools`` path. Look in
    ``sys.modules`` first (the normal case: tools load before the panel opens), then import by the
    bus module's own package, and finally by the public names.
    """
    for name, mod in list(sys.modules.items()):
        if name.endswith("._tools.scope_lifecycle") or name == "_tools.scope_lifecycle":
            return mod
    try:
        bus_mod = _auth._bus_module()
        pkg = str(getattr(bus_mod, "__name__", "") or "").rpartition(".")[0]
    except Exception:
        pkg = ""
    for cand in (
        f"{pkg}._tools.scope_lifecycle" if pkg else "",
        "hermes_swarm._tools.scope_lifecycle",
        "plugin._tools.scope_lifecycle",
        "_tools.scope_lifecycle",
    ):
        if not cand:
            continue
        try:
            return importlib.import_module(cand)
        except Exception:
            continue
    return None


def _cancel_member_runner(
    ld: Any,
    post_scope: str,
    target_session: str,
    *,
    reason: str,
    mark_kind: str,
    tip_session_id: str = "",
) -> None:
    if ld is None:
        return
    mark_fn = getattr(ld, "mark_intentional_cancel", None)
    if callable(mark_fn):
        try:
            mark_fn(post_scope, target_session, mark_kind, tip_session_id=tip_session_id)
        except Exception as exc:
            _auth.logger.debug("mark_intentional_cancel(%s) failed for %s: %s", mark_kind, target_session, exc)
    cancel_fn = getattr(ld, "cancel_active_runner", None)
    if callable(cancel_fn):
        try:
            sig_params = inspect.signature(cancel_fn).parameters
            if "mark_intentional" in sig_params:
                cancel_fn(post_scope, target_session, reason=reason, mark_intentional=mark_kind)
            else:
                cancel_fn(post_scope, target_session, reason=reason)
        except Exception as exc:
            _auth.logger.debug("cancel_active_runner(%s) failed for %s: %s", mark_kind, target_session, exc)


def _write_say(payload: dict[str, Any], request: Any = None, response: Any = None) -> dict[str, Any]:
    stored_sess = str(payload.get("stored_session") or "").strip()
    eff_viewer, aliases, err_payload = _auth._resolve_mutation_viewer_or_error(
        request, str(payload.get("viewer") or ""), stored_sess, response
    )
    if err_payload is not None:
        return err_payload
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="mutation",
        limit=_auth.MUTATION_PER_MINUTE,
        peer_limit=_auth.MUTATION_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited
    bus_path, resolved_owner, is_legacy = _auth._resolve_viewer_db(aliases)
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "no_room")

    try:
        bus_mod = _auth._bus_module()
    except Exception as exc:  # pragma: no cover
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}")

    try:
        conn = _auth._open_bus_rw_path(bus_path)
    except sqlite3.Error as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}")

    try:
        board = _auth._board_state()
        root_id = board.resolve_room(conn, "", eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._refused_payload("forbidden", "no swarm room for this viewer", response=response)

        root_row, root_owner, root_owner_aliases = _auth._effective_root_owner(conn, board, root_id)
        if not _auth._viewer_is_authorized_root_owner(conn, root_id, eff_viewer, aliases, root_owner_aliases):
            return _auth._refused_payload(
                "forbidden",
                "only the root room's primary owner_session may post via /say",
                response=response,
            )
        say_actor = next((a for a in aliases if a in root_owner_aliases), eff_viewer)

        req_scope = str(payload.get("scope_id") or "").strip()
        if req_scope.lower() == "all":
            req_scope = ""
        target_scope = root_id
        sc_row = None
        if req_scope:
            sc_row = conn.execute(
                "SELECT scope_id, state, closed_ts FROM scopes WHERE scope_id=? AND root_swarm_id=?",
                (req_scope, root_id),
            ).fetchone()
            if sc_row is None:
                return _auth._error_payload(
                    "scope_not_found",
                    f"scope {req_scope!r} does not belong to this swarm",
                    response=response,
                )
            target_scope = str(sc_row["scope_id"])

        action = str(payload.get("action") or "say").strip().lower()
        if action not in (
            "say",
            "wake",
            "retire",
            "reply",
            "pause",
            "resume",
            "nudge",
            "dismiss_watchdog",
            "cancel_scope",
            "pause_pod",
            "resume_pod",
            "steer_pod",
            "resume_scope",
            "undo_scope",
            "export_capsule",
            "land_workstream",
        ):
            return _auth._error_payload(
                "invalid_request",
                "action must be one of: say, wake, retire, reply, pause, resume, nudge, dismiss_watchdog,"
                " cancel_scope, pause_pod, resume_pod, steer_pod, resume_scope, undo_scope, export_capsule,"
                " land_workstream",
                response=response,
            )

        # Wave 28.8 one-click [Land Workstream Now] partial harvest (returns before body checks).
        if action == "land_workstream":
            slug = str(payload.get("workstream") or payload.get("slug") or "").strip()
            if not slug:
                return _auth._error_payload(
                    "invalid_request",
                    "workstream (slug) is required for action='land_workstream'",
                    response=response,
                )
            land_fn = getattr(bus_mod, "workstream_land", None)
            if not callable(land_fn):
                return _auth._error_payload("unavailable", "workstream_land is unavailable in this bus module")
            res = land_fn(
                conn,
                target_scope,
                slug,
                reason="partial harvest from Cockpit Land Workstream Now",
                actor_session=eff_viewer,
            )
            ld = _auth._loop_driver()
            _auth._signal_board_event(ld)
            _auth._audit(
                {
                    "action": "land_workstream",
                    "room": root_id,
                    "scope_id": target_scope,
                    "workstream": slug,
                    "ok": bool(isinstance(res, dict) and res.get("ok")),
                    "viewer": eff_viewer,
                }
            )
            if isinstance(res, dict):
                return {**res, "swarm": root_id, "room": root_id, "scope_id": target_scope, "workstream": slug, "viewer": eff_viewer}
            return {"ok": False, "error": "workstream_land returned no result"}

        # Wave 28.6B: a Room-composer message carries ``direct: true``. Pyramid (the default) keeps
        # the human with Primary; direct room chat only opens when interaction_mode is ``room``.
        interaction_mode = _interaction_mode(payload)
        if payload.get("direct") is True and interaction_mode != "room" and action == "say":
            return _auth._refused_payload(
                "forbidden",
                "direct room chat is off in pyramid mode — you talk to Primary and the team runs underneath; "
                "set interaction_mode: room in .swarm/project.yaml or run /swarm --room <goal>",
                response=response,
            )

        # `body` is the canonical field, but a cockpit's compose box serializes the text as
        # `text`/`message`; a room message must not be refused as empty for that spelling.
        body = str(
            payload.get("body") or payload.get("text") or payload.get("message") or ""
        ).strip()

        if action in ("pause_pod", "resume_pod"):
            pod_label = str(payload.get("pod_label") or payload.get("pod") or "").strip()[:120]
            if not pod_label:
                return _auth._error_payload(
                    "invalid_request", "pod_label is required for pause_pod/resume_pod", response=response
                )
            paused_flag = action == "pause_pod"
            set_pod_fn = getattr(bus_mod, "pod_set_paused", None)
            if callable(set_pod_fn):
                set_pod_fn(conn, target_scope, pod_label, paused=paused_flag)
            else:
                if "paused_pods_json" in _auth._table_columns(conn, "scopes"):
                    prow = conn.execute("SELECT paused_pods_json FROM scopes WHERE scope_id=?", (target_scope,)).fetchone()
                    cur_pods = []
                    if prow and prow[0]:
                        try:
                            cur_pods = [str(p) for p in json.loads(prow[0]) if str(p).strip()]
                        except Exception:
                            cur_pods = []
                    if paused_flag and pod_label not in cur_pods:
                        cur_pods.append(pod_label)
                    elif not paused_flag:
                        cur_pods = [p for p in cur_pods if p != pod_label]
                    conn.execute(
                        "UPDATE scopes SET paused_pods_json=? WHERE scope_id=?",
                        (json.dumps(cur_pods), target_scope),
                    )
                    conn.commit()
            _auth._signal_board_event()
            _auth._audit({"action": action, "room": root_id, "scope_id": target_scope, "pod_label": pod_label, "viewer": eff_viewer})
            return {"ok": True, "action": action, "scope_id": target_scope, "pod_label": pod_label, "paused": paused_flag}

        if action == "steer_pod":
            pod_label = str(payload.get("pod_label") or payload.get("pod") or "").strip()[:120]
            if not pod_label:
                return _auth._error_payload(
                    "invalid_request", "pod_label is required for steer_pod", response=response
                )
            if not body:
                return _auth._error_payload(
                    "invalid_request", "body is required for steer_pod", response=response
                )
            msg_id = bus_mod.post_msg(
                conn,
                target_scope,
                say_actor,
                "primary",
                "steer",
                f"[pod:{pod_label}] {body}",
                to_session="",
            )
            _auth._signal_board_event()
            _auth._audit({"action": "steer_pod", "room": root_id, "scope_id": target_scope, "pod_label": pod_label, "msg_id": msg_id, "viewer": eff_viewer})
            return {"ok": True, "action": "steer_pod", "scope_id": target_scope, "pod_label": pod_label, "msg_id": msg_id}

        mod = _tools_scope_lifecycle()
        if action in ("resume_scope", "undo_scope", "export_capsule"):
            if mod is None:
                return _auth._error_payload(
                    "unavailable",
                    "reversibility is unavailable: tools.scope_lifecycle is not loaded",
                    response=response,
                )
            try:
                if action == "resume_scope":
                    res = mod.resume_paused_scope(
                        conn, target_scope, actor_session=say_actor, reason=body or "resumed from cockpit"
                    )
                elif action == "undo_scope":
                    raw_keep = payload.get("keep") if payload.get("keep") is not None else payload.get("keep_paths")
                    keep = (
                        [p.strip() for p in str(raw_keep).replace(",", " ").split() if p.strip()]
                        if isinstance(raw_keep, str)
                        else [str(p) for p in (raw_keep or []) if str(p).strip()]
                    )
                    res = mod.undo_scopes(
                        conn,
                        scope_id=target_scope,
                        all_scopes=bool(payload.get("all")),
                        keep_paths=keep,
                        force=bool(payload.get("force")),
                        dry_run=bool(payload.get("dry_run")),
                    )
                else:
                    res = mod.export_capsule(
                        conn,
                        target_scope,
                        out_dir=str(payload.get("out_dir") or ""),
                        write_file=bool(payload.get("write_file", True)),
                    )
            except Exception as exc:
                return _auth._error_payload(
                    "internal",
                    f"{action} failed: {_auth._redact_error_text(exc)}",
                    response=response,
                )
            if not isinstance(res, dict) or not res.get("ok"):
                err = str((res or {}).get("error") or f"{action} failed")
                return _auth._error_payload(
                    str((res or {}).get("error_code") or "invalid_request"),
                    err,
                    response=response,
                    scope_id=target_scope,
                )
            _auth._signal_board_event()
            _auth._audit(
                {
                    "action": action,
                    "room": root_id,
                    "scope_id": target_scope,
                    "viewer": eff_viewer,
                    "result": {k: v for k, v in res.items() if k in ("method", "reverted_count", "artifact_id", "landed_count", "unverified_count", "was_suspended")},
                }
            )
            return {"ok": True, "action": action, "swarm": root_id, "scope_id": target_scope, **res}

        if action == "dismiss_watchdog":
            if req_scope:
                scopes_to_mute = [target_scope]
            else:
                scopes_to_mute = [
                    str(r[0])
                    for r in conn.execute(
                        "SELECT scope_id FROM scopes WHERE root_swarm_id=?",
                        (root_id,),
                    ).fetchall()
                ] or [root_id]
            mute_fn = getattr(bus_mod, "scope_set_watchdog_muted", None)
            resolve_wd_fn = getattr(bus_mod, "resolve_watchdog_pause", None)
            if callable(mute_fn):
                for sid_m in scopes_to_mute:
                    mute_fn(conn, sid_m, True)
            else:
                if "watchdog_muted" in _auth._table_columns(conn, "scopes"):
                    ph_m = ",".join("?" * len(scopes_to_mute))
                    conn.execute(f"UPDATE scopes SET watchdog_muted=1 WHERE scope_id IN ({ph_m})", tuple(scopes_to_mute))
                    conn.commit()
                if callable(resolve_wd_fn):
                    for sid_m in scopes_to_mute:
                        resolve_wd_fn(conn, sid_m, say_actor)
            _auth._signal_board_event()
            _auth._audit(
                {
                    "action": "dismiss_watchdog",
                    "room": root_id,
                    "scope_id": target_scope,
                    "scopes_muted": scopes_to_mute,
                    "viewer": eff_viewer,
                }
            )
            return {
                "ok": True,
                "action": "dismiss_watchdog",
                "swarm": root_id,
                "room": root_id,
                "scope_id": target_scope,
                "scopes_muted": scopes_to_mute,
                "watchdog_muted": True,
            }

        if action == "cancel_scope":
            cancel_fn = getattr(bus_mod, "scope_cancel", None)
            if not callable(cancel_fn):
                return {"ok": False, "error": "scope_cancel is unavailable in bus module"}
            clean_reason = body[:1000] if body else "cancelled by user from cockpit"
            res = cancel_fn(conn, target_scope, reason=clean_reason)
            cancelled_scopes = list(res.get("scope_ids") or [target_scope])
            cancelled_sessions = list(res.get("session_ids") or [])
            ld = _auth._loop_driver()
            silence_fn = getattr(ld, "_silence_scope_runtime", None) if ld is not None else None
            if callable(silence_fn):
                try:
                    sig_params = inspect.signature(silence_fn).parameters
                    kw: dict[str, Any] = {}
                    if "conn" in sig_params:
                        kw["conn"] = conn
                    if "session_ids" in sig_params:
                        kw["session_ids"] = cancelled_sessions
                    if "scope_ids" in sig_params:
                        kw["scope_ids"] = cancelled_scopes
                    silence_fn(target_scope, **kw)
                except Exception as exc:
                    _auth.logger.debug("_silence_scope_runtime failed for %s: %s", target_scope, exc)
            else:
                cancel_runner = getattr(ld, "cancel_active_runner", None) if ld is not None else None
                if callable(cancel_runner):
                    for sid_c in cancelled_scopes:
                        for sess_c in cancelled_sessions:
                            try:
                                sig_params = inspect.signature(cancel_runner).parameters
                                if "mark_intentional" in sig_params:
                                    cancel_runner(sid_c, sess_c, reason="scope_cancelled", mark_intentional="cancel")
                                else:
                                    cancel_runner(sid_c, sess_c, reason="scope_cancelled")
                            except Exception:
                                pass
            _auth._signal_board_event(ld)
            _auth._audit(
                {
                    "action": "cancel_scope",
                    "room": root_id,
                    "scope_id": target_scope,
                    "scope_ids": cancelled_scopes,
                    "viewer": eff_viewer,
                    "reason": clean_reason,
                }
            )
            return {
                "ok": True,
                "action": "cancel_scope",
                "cancelled": True,
                "closed": True,
                "swarm": root_id,
                "room": root_id,
                "scope_id": target_scope,
                "scope_ids": cancelled_scopes,
                "session_ids": cancelled_sessions,
                "skipped_steps": int(res.get("skipped_steps") or 0),
                "resolved_escalations": int(res.get("resolved_escalations") or 0),
                "retired_members": int(res.get("retired_members") or 0),
            }

        if sc_row is not None and (sc_row["state"] == "closed" or sc_row["closed_ts"] is not None):
            return _auth._error_payload(
                "scope_closed", "this scope is closed — a closed scope takes no new mail", response=response
            )
        if sc_row is None and root_row and (root_row["state"] == "closed" or root_row["closed_ts"] is not None):
            return _auth._error_payload(
                "scope_closed", "this wave is closed — a closed room takes no new mail", response=response
            )

        to = str(payload.get("to") or payload.get("target") or payload.get("member") or "").strip()
        raw_kind = str(payload.get("kind") or "steer").strip().lower()
        canonical_kind = _auth._SAY_LEGACY_KIND_MAP.get(raw_kind, raw_kind)
        wake_flag = True if action in ("wake", "resume", "nudge") else (False if action == "pause" else bool(payload.get("wake", True)))
        reply_to_seq = payload.get("reply_to_seq")

        room_wide = not to
        if room_wide and action != "say":
            return _auth._error_payload(
                "invalid_request", "to is required (a role name or session id)", response=response
            )
        if action not in ("retire", "pause"):
            if canonical_kind not in _auth.SAY_KINDS:
                return _auth._error_payload(
                    "invalid_request", f"kind must be one of: {', '.join(_auth.SAY_KINDS)}", response=response
                )
            if not body:
                if action == "wake":
                    body = "Wake up and check unread board messages or your current assignment."
                elif action == "resume":
                    body = "Resume your current task and check unread board updates."
                elif action == "nudge":
                    body = "Nudge: please check unread board messages and report your current progress."
                else:
                    return _auth._error_payload("invalid_request", "body is required", response=response)
            if len(body) > _auth.SAY_MAX_CHARS:
                return _auth._error_payload(
                    "invalid_request", f"body exceeds {_auth.SAY_MAX_CHARS} chars", response=response
                )
        elif body and len(body) > _auth.SAY_MAX_CHARS:
            return _auth._error_payload(
                "invalid_request", f"body exceeds {_auth.SAY_MAX_CHARS} chars", response=response
            )

        if room_wide:
            # A room-wide say names no lane: it is the owner speaking into the room, which is
            # exactly what a phone/remote cockpit's compose box does. Post to the room scope
            # itself (``to_session=''``) instead of demanding a recipient the human cannot
            # know, and wake nothing — no member session is addressed.
            room_atts = _attachments._resolve_say_attachments(
                conn,
                bus_mod,
                root_id=root_id,
                scope_id=target_scope,
                raw_attachments=payload.get("attachments"),
                db_file=bus_path,
                owner_session=resolved_owner or root_owner,
                is_legacy=is_legacy,
            )
            room_kwargs: dict[str, Any] = {"to_session": ""}
            try:
                pm_params = inspect.signature(bus_mod.post_msg).parameters
                if room_atts and "attachments" in pm_params:
                    room_kwargs["attachments"] = room_atts
            except Exception:
                pass
            room_msg_id = bus_mod.post_msg(
                conn,
                target_scope,
                say_actor,
                "primary",
                canonical_kind,
                body,
                **room_kwargs,
            )
            raw_room_id = int(room_msg_id)
            room_seq = int(getattr(room_msg_id, "board_seq", 0) or 0)
            if room_seq <= 0 and hasattr(board, "board_head_seq_for_root"):
                with contextlib.suppress(Exception):
                    room_seq = int(board.board_head_seq_for_root(conn, root_id) or 0)
            if room_seq <= 0:
                room_seq = raw_room_id
            _auth._signal_board_event()
            _auth._audit(
                {
                    "action": action,
                    "room": root_id,
                    "scope_id": target_scope,
                    "viewer": eff_viewer,
                    "to": "",
                    "kind": canonical_kind,
                    "chars": len(body),
                    "room_wide": True,
                    "attachments": len(room_atts),
                }
            )
            return {
                "ok": True,
                "message_id": raw_room_id,
                "db_id": raw_room_id,
                "seq": room_seq,
                "swarm": root_id,
                "room": root_id,
                "scope_id": target_scope,
                "to": "",
                "to_label": "",
                "kind": canonical_kind,
                "woke": False,
                "resumed": False,
                "nudged": False,
                "member_state": "",
                "resolved": False,
                "attachments": room_atts,
                "room_wide": True,
            }

        has_tip = "tip_session_id" in _auth._table_columns(conn, "roster")
        tip_match = " OR (r.tip_session_id!='' AND r.tip_session_id=?)" if has_tip else ""
        tip_select = "r.tip_session_id" if has_tip else "'' AS tip_session_id"
        params: tuple[Any, ...] = (
            (root_id, target_scope, req_scope, to, to, to, target_scope)
            if has_tip
            else (root_id, target_scope, req_scope, to, to, target_scope)
        )
        row = conn.execute(
            f"SELECT r.child_session, r.role_name, r.scope_id, r.state, {tip_select} FROM roster r "
            f"JOIN scopes s ON r.scope_id=s.scope_id "
            f"WHERE s.root_swarm_id=? AND (r.scope_id=? OR ?='') "
            f"AND (lower(r.role_name)=lower(?) OR r.child_session=?{tip_match}) AND r.state!='retired' "
            f"ORDER BY (r.scope_id=?) DESC, r.started_ts DESC LIMIT 1",
            params,
        ).fetchone()
        if row is None:
            return _auth._error_payload(
                "member_not_found", f"no live lane matching {to!r} in this room", response=response
            )


        target_session = str(row["child_session"])
        post_scope = str(row["scope_id"])
        target_label = str(row["role_name"] or "")
        prev_state = str(row["state"] or "active").lower()

        if action == "retire":
            if target_session in root_owner_aliases:
                return {"ok": False, "error": "cannot retire the primary root owner"}
            _cancel_member_runner(
                _auth._loop_driver(),
                post_scope,
                target_session,
                reason="retired_from_ui",
                mark_kind="retire",
                tip_session_id=str(row["tip_session_id"] or ""),
            )
            retired_ok = bool(bus_mod.roster_retire(conn, post_scope, target_session, summary="retired by user", fail_waiting=False))
            claim_rel = getattr(bus_mod, "claim_release_all", None)
            if callable(claim_rel):
                try:
                    claim_rel(conn, post_scope, target_session)
                except Exception as exc:
                    _auth.logger.debug("claim_release_all failed for %s: %s", target_session, exc)
            _auth._audit({"action": "retire", "room": root_id, "scope_id": post_scope, "viewer": eff_viewer, "to": target_session})
            return {
                "ok": True,
                "swarm": root_id,
                "room": root_id,
                "scope_id": post_scope,
                "to": target_session,
                "to_label": target_label,
                "retired": retired_ok,
                "member_state": "retired",
            }

        if action == "pause":
            if target_session in root_owner_aliases:
                return {"ok": False, "error": "cannot pause the primary root owner"}
            ld = _auth._loop_driver()
            _cancel_member_runner(
                ld,
                post_scope,
                target_session,
                reason="paused_from_ui",
                mark_kind="pause",
                tip_session_id=str(row["tip_session_id"] or ""),
            )
            roster_cols = _auth._table_columns(conn, "roster")
            now_ts = time.time()
            pw_set = ", pending_wake=0" if "pending_wake" in roster_cols else ""
            conn.execute(
                f"UPDATE roster SET state='waiting', last_seen_ts=?{pw_set} "
                f"WHERE scope_id=? AND child_session=? AND state!='retired'",
                (now_ts, post_scope, target_session),
            )
            conn.commit()
            if body:
                bus_mod.post_msg(conn, post_scope, say_actor, "primary", "steer", body, to_session=target_session)
            _auth._signal_board_event(ld)
            _auth._audit({"action": "pause", "room": root_id, "scope_id": post_scope, "viewer": eff_viewer, "to": target_session})
            return {
                "ok": True,
                "swarm": root_id,
                "room": root_id,
                "scope_id": post_scope,
                "to": target_session,
                "to_label": target_label,
                "paused": True,
                "member_state": "waiting",
            }

        real_reply_msg_id = 0
        esc_scope = post_scope
        if reply_to_seq is not None and str(reply_to_seq).strip() != "":
            try:
                seq_int = int(reply_to_seq)
                has_bseq = "board_seq" in _auth._table_columns(conn, "messages")
                if has_bseq:
                    msg_sc_row = conn.execute(
                        "SELECT m.id, m.scope_id FROM messages m JOIN scopes s ON m.scope_id=s.scope_id "
                        "WHERE s.root_swarm_id=? AND (m.board_seq=? OR m.id=?) "
                        "ORDER BY (m.board_seq=?) DESC LIMIT 1",
                        (root_id, seq_int, seq_int, seq_int),
                    ).fetchone()
                else:
                    msg_sc_row = conn.execute(
                        "SELECT m.id, m.scope_id FROM messages m JOIN scopes s ON m.scope_id=s.scope_id "
                        "WHERE s.root_swarm_id=? AND m.id=? LIMIT 1",
                        (root_id, seq_int),
                    ).fetchone()
                real_reply_msg_id = int(msg_sc_row["id"]) if msg_sc_row is not None else seq_int
                if msg_sc_row is not None:
                    esc_scope = str(msg_sc_row["scope_id"])
            except Exception as exc:
                _auth.logger.debug("reply_to_seq lookup failed (seq=%r): %s", reply_to_seq, exc)

        resolved_atts = _attachments._resolve_say_attachments(
            conn,
            bus_mod,
            root_id=root_id,
            scope_id=post_scope,
            raw_attachments=payload.get("attachments"),
            db_file=bus_path,
            owner_session=resolved_owner or root_owner,
            is_legacy=is_legacy,
        )
        post_kwargs: dict[str, Any] = {"to_session": target_session}
        try:
            pm_params = inspect.signature(bus_mod.post_msg).parameters
            if resolved_atts and "attachments" in pm_params:
                post_kwargs["attachments"] = resolved_atts
            if real_reply_msg_id > 0 and "reply_to" in pm_params:
                post_kwargs["reply_to"] = real_reply_msg_id
        except Exception:
            pass

        message_id = bus_mod.post_msg(
            conn,
            post_scope,
            say_actor,
            "primary",
            canonical_kind,
            body,
            **post_kwargs,
        )

        resolved = False
        if real_reply_msg_id > 0:
            try:
                resolve_msg_fn = getattr(bus_mod, "escalation_resolve_msg", None)
                if callable(resolve_msg_fn):
                    resolve_msg_fn(conn, esc_scope, real_reply_msg_id, say_actor)
                    resolved = True
            except Exception as exc:
                _auth.logger.debug("escalation_resolve_msg failed (seq=%r): %s", reply_to_seq, exc)
        resolve_sess_fn = getattr(bus_mod, "escalation_resolve_for_session", None)
        if callable(resolve_sess_fn):
            try:
                if resolve_sess_fn(conn, post_scope, target_session, say_actor):
                    resolved = True
            except Exception as exc:
                _auth.logger.debug("escalation_resolve_for_session failed (%s): %s", target_session, exc)

        woke = False
        member_state = prev_state
        if wake_flag:
            ld = _auth._loop_driver()
            wake_fn = getattr(ld, "wake_teammate", None) if ld is not None else None
            if callable(wake_fn):
                try:
                    wres = wake_fn(
                        root_id,
                        post_scope,
                        target_session,
                        f"[UI message #{message_id} from primary]: {body}",
                        by_session=say_actor,
                        reason=f"ui_{action}" if action in ("resume", "nudge") else "ui_say",
                        ticket=int(message_id),
                        allow_stand_in=True,
                    )
                    if isinstance(wres, dict):
                        woke = bool(wres.get("woke"))
                        if wres.get("state"):
                            member_state = str(wres["state"])
                        elif woke:
                            member_state = "active"
                except Exception as exc:
                    _auth.logger.debug("wake_teammate failed for %s: %s", target_session, exc)

        raw_msg_id = int(message_id)
        msg_bseq = int(getattr(message_id, "board_seq", 0) or 0)
        if msg_bseq <= 0 and hasattr(board, "board_head_seq_for_root"):
            try:
                msg_bseq = int(board.board_head_seq_for_root(conn, root_id) or raw_msg_id)
            except Exception as exc:
                _auth.logger.debug("board_head_seq_for_root fallback for %s: %s", root_id, exc)
                msg_bseq = raw_msg_id
        if msg_bseq <= 0:
            msg_bseq = raw_msg_id

        _auth._audit(
            {
                "action": action,
                "room": root_id,
                "scope_id": post_scope,
                "viewer": eff_viewer,
                "to": target_session,
                "kind": canonical_kind,
                "chars": len(body),
                "woke": woke,
                "resolved": resolved,
                "attachments": len(resolved_atts),
            }
        )
        return {
            "ok": True,
            "message_id": raw_msg_id,
            "db_id": raw_msg_id,
            "seq": msg_bseq,
            "swarm": root_id,
            "room": root_id,
            "scope_id": post_scope,
            "to": target_session,
            "to_label": target_label,
            "kind": canonical_kind,
            "woke": woke,
            "resumed": action == "resume",
            "nudged": action == "nudge",
            "member_state": member_state,
            "resolved": resolved,
            "attachments": resolved_atts,
            "interaction_mode": interaction_mode,
            "room_composer": interaction_mode == "room",
        }
    except Exception as exc:
        _auth.logger.debug("_write_say failed: %s", exc)
        return _auth._error_payload("internal", f"say failed: {_auth._redact_error_text(exc)}", response=response)
    finally:
        try:
            conn.close()
        except Exception as exc:
            _auth.logger.debug("_open_bus_rw close failed: %s", exc)


def say(payload: dict, request: Request = None, response: Response = None) -> dict[str, Any]:
    """Speak into the room as its root primary: strictly ``viewer == root_scope.owner_session``."""
    return _write_say(payload or {}, request=request, response=response)


def campaign_control(payload: dict, request: Request = None, response: Response = None) -> dict[str, Any]:
    """Pause, resume, or inject backlog into the root owner's campaign."""
    body_in = payload or {}
    eff_viewer, aliases, err_payload = _auth._resolve_mutation_viewer_or_error(
        request, str(body_in.get("viewer") or ""), str(body_in.get("stored_session") or ""), response
    )
    if err_payload is not None:
        return err_payload
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="mutation",
        limit=_auth.MUTATION_PER_MINUTE,
        peer_limit=_auth.MUTATION_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited

    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=str(body_in.get("swarm") or ""))
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "no_room")

    try:
        bus_mod = _auth._bus_module()
    except Exception as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}")
    try:
        conn = _auth._open_bus_rw_path(bus_path)
    except sqlite3.Error as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}")

    try:
        board = _auth._board_state()
        root_id = board.resolve_room(conn, str(body_in.get("swarm") or ""), eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._refused_payload("forbidden", "no swarm room for this viewer", response=response)
        _, _, root_owner_aliases = _auth._effective_root_owner(conn, board, root_id)
        if not _auth._viewer_is_authorized_root_owner(conn, root_id, eff_viewer, aliases, root_owner_aliases):
            return _auth._refused_payload(
                "forbidden",
                "only the root room's primary owner_session may control campaigns",
                response=response,
            )

        action = str(body_in.get("action") or "").strip().lower()
        if action not in ("pause", "resume", "inject_backlog"):
            return _auth._error_payload(
                "invalid_request", "action must be one of: pause, resume, inject_backlog", response=response
            )

        tables = _auth._table_names(conn)
        if "campaigns" not in tables:
            return _auth._error_payload(
                "unavailable", "campaigns table is unavailable in this bus", response=response
            )

        req_cid = str(body_in.get("campaign_id") or "").strip()
        camp_cols = _auth._table_columns(conn, "campaigns")
        scope_rows = [str(r[0]) for r in conn.execute("SELECT scope_id FROM scopes WHERE root_swarm_id=?", (root_id,)).fetchall()]
        if req_cid:
            crow = conn.execute("SELECT * FROM campaigns WHERE campaign_id=? LIMIT 1", (req_cid,)).fetchone()
            if crow is not None and str(dict(crow).get("scope_id") or root_id) not in scope_rows and str(dict(crow).get("root_swarm_id") or "") != root_id:
                return _auth._refused_payload(
                    "forbidden", "campaign does not belong to this room", response=response
                )
        else:
            s_marks = ",".join("?" * max(1, len(scope_rows)))
            s_vals = tuple(scope_rows or [root_id])
            order_c = "updated_ts" if "updated_ts" in camp_cols else "rowid"
            crow = conn.execute(
                f"SELECT * FROM campaigns WHERE scope_id IN ({s_marks}) ORDER BY {order_c} DESC LIMIT 1",
                s_vals,
            ).fetchone()
        if crow is None:
            return _auth._error_payload("not_found", "campaign not found", response=response)

        cd = dict(crow)
        cid = str(cd.get("campaign_id") or "")
        now = time.time()

        if action in ("pause", "resume"):
            new_state = "paused" if action == "pause" else "active"
            upd_fn = getattr(bus_mod, "campaign_update", None)
            if callable(upd_fn):
                upd_fn(conn, cid, state=new_state)
            else:
                set_sql = "state=?, updated_ts=?" if "updated_ts" in camp_cols else "state=?"
                vals: tuple[Any, ...] = (new_state, now, cid) if "updated_ts" in camp_cols else (new_state, cid)
                conn.execute(f"UPDATE campaigns SET {set_sql} WHERE campaign_id=?", vals)
                conn.commit()
            _auth._signal_board_event()
            _auth._audit({"action": f"campaign_{action}", "room": root_id, "campaign_id": cid, "viewer": eff_viewer})
            return {"ok": True, "action": action, "campaign_id": cid, "state": new_state}

        # inject_backlog
        if "backlog_items" not in tables:
            return _auth._error_payload(
                "unavailable", "backlog_items table is unavailable in this bus", response=response
            )
        title = str(body_in.get("title") or body_in.get("objective") or body_in.get("body") or "").strip()[:240]
        if not title:
            return _auth._error_payload(
                "invalid_request", "title or body is required for inject_backlog", response=response
            )
        priority = int(body_in.get("priority") or 1)
        add_fn = getattr(bus_mod, "backlog_add", None)
        if callable(add_fn):
            added = add_fn(conn, cid, title=title, priority=priority, source="user")
            item_id = added.get("item_id") or added.get("id") if isinstance(added, dict) else added
        else:
            b_cols = _auth._table_columns(conn, "backlog_items")
            col_names = ["campaign_id", "title", "status"]
            col_vals: list[Any] = [cid, title, "pending"]
            for col, val in (("priority", priority), ("source", "user"), ("created_ts", now), ("updated_ts", now)):
                if col in b_cols:
                    col_names.append(col)
                    col_vals.append(val)
            ph_b = ",".join("?" * len(col_names))
            cur = conn.execute(f"INSERT INTO backlog_items({','.join(col_names)}) VALUES ({ph_b})", tuple(col_vals))
            conn.commit()
            item_id = cur.lastrowid
        _auth._signal_board_event()
        _auth._audit({"action": "campaign_inject_backlog", "room": root_id, "campaign_id": cid, "item_id": item_id, "viewer": eff_viewer})
        return {"ok": True, "action": "inject_backlog", "campaign_id": cid, "item_id": item_id, "title": title}
    except Exception as exc:
        return _auth._error_payload(
            "internal", f"campaign control failed: {_auth._redact_error_text(exc)}", response=response
        )
    finally:
        _auth._close_quietly(conn)


async def approvals_resolve(request: Request, response: Response = None) -> dict[str, Any]:
    """Resolve a pending Tier-3 action in the Morning Approval Queue (root-owner only)."""
    board = _auth._board_state()
    body_in = await _auth._read_json_body(request)

    viewer = str(body_in.get("viewer") or "").strip()
    swarm_ref = str(body_in.get("swarm") or body_in.get("swarm_id") or "").strip()
    stored_session = str(body_in.get("stored_session") or "").strip()
    action = str(body_in.get("action") or "").strip().lower()
    raw_id = body_in.get("id") if body_in.get("id") is not None else body_in.get("action_id")
    try:
        item_id = int(raw_id)
    except Exception:
        item_id = 0

    eff_viewer, aliases, err_payload = _auth._resolve_mutation_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload
    if action not in ("approve", "reject"):
        return _auth._error_payload(
            "invalid_request", "action must be 'approve' or 'reject'", response=response
        )
    if item_id <= 0:
        return _auth._error_payload(
            "invalid_request", "valid positive 'id' is required", response=response
        )

    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=swarm_ref)
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "no_room")

    root_id, _, owner_err = _auth._verify_root_owner_ro(
        bus_path,
        board,
        swarm_ref,
        eff_viewer,
        aliases,
        response,
        denied_msg="refused: only the primary owner can resolve approvals",
    )
    if owner_err is not None:
        return owner_err

    if not _auth._rate_ok_request(
        request,
        eff_viewer,
        limit=_auth.MUTATION_PER_MINUTE,
        bucket="mutation",
        peer_limit=_auth.MUTATION_PEER_PER_MINUTE,
    ):
        return _auth._error_payload("rate_limited", "rate limit exceeded; slow down", response=response)

    try:
        conn = _auth._open_bus_rw_path(bus_path)
    except Exception as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}")
    try:
        tables = _auth._table_names(conn)
        if "pending_external_actions" not in tables:
            return _auth._error_payload(
                "unavailable", "pending_external_actions table is unavailable in this bus", response=response
            )
        row = conn.execute(
            "SELECT p.id, p.scope_id, p.epoch_num, p.tool_name, p.args_sha256, p.status, p.actor_session "
            "FROM pending_external_actions p JOIN scopes s ON p.scope_id=s.scope_id "
            "WHERE p.id=? AND s.root_swarm_id=?",
            (item_id, root_id),
        ).fetchone()
        if row is None:
            return _auth._error_payload(
                "not_found", f"pending action {item_id} not found for this swarm", response=response
            )

        row_status = str(row["status"] or "pending").strip().lower()
        if row_status != "pending":
            if response is not None:
                response.status_code = 409
            return {
                "ok": False,
                "error": (
                    f"pending action {item_id} is already {row_status}; approvals are single-use and "
                    "cannot be replayed"
                ),
                "error_code": "already_resolved",
                "http_status": 409,
                "status": row_status,
            }

        # SEC-02: a decision must come from an authenticated approver that is not the
        # action's own actor (no self-approval through any transport).
        actor_session = str(row["actor_session"] or "").strip()
        approver_ids = {str(a).strip() for a in (eff_viewer, *aliases) if str(a).strip()}
        if actor_session and actor_session in approver_ids:
            if response is not None:
                response.status_code = 403
            return {
                "ok": False,
                "error": (
                    "self-approval refused: the pending action was filed by this session; an "
                    "independent authenticated owner must resolve it"
                ),
                "error_code": "self_approval",
                "http_status": 403,
            }

        new_status = "approved" if action == "approve" else "rejected"
        now = time.time()
        bus_mod = _auth._bus_module()
        resolve_fn = getattr(bus_mod, "pending_action_resolve", None) if bus_mod is not None else None
        if callable(resolve_fn):
            resolve_fn(
                conn,
                item_id,
                status=new_status,
                actor_session=eff_viewer,
                reason=f"human {action} via dashboard",
            )
        else:
            conn.execute(
                "UPDATE pending_external_actions SET status=?, resolved_ts=? WHERE id=?",
                (new_status, now, item_id),
            )
            conn.commit()
            audit_fn = getattr(bus_mod, "audit_append", None) if bus_mod is not None else None
            if callable(audit_fn) and "audit_chain" in tables:
                try:
                    audit_fn(
                        conn,
                        scope_id=str(row[1] or root_id),
                        epoch_num=int(row[2] or 0),
                        actor_session=eff_viewer,
                        role="primary",
                        event_type="approval_resolve",
                        tool_name=str(row[3] or ""),
                        args_sha256=str(row[4] or ""),
                        decision=new_status,
                        reason=f"human {action} via dashboard",
                    )
                except Exception:
                    pass

        _auth._signal_board_event()
        _auth._audit({"action": f"approval_{action}", "room": root_id, "id": item_id, "viewer": eff_viewer})
        return {"ok": True, "id": item_id, "action": action, "status": new_status}
    except Exception as exc:
        return _auth._error_payload(
            "internal", f"approval resolve failed: {_auth._redact_error_text(exc)}", response=response
        )
    finally:
        _auth._close_quietly(conn)


async def fork_endpoint(request: Request, response: Response = None) -> dict[str, Any]:
    """Counterfactual time-travel fork from ``at_seq`` (root-owner authenticated + audited)."""
    board = _auth._board_state()
    body_in = await _auth._read_json_body(request)

    viewer = str(body_in.get("viewer") or "").strip()
    swarm_ref = str(body_in.get("swarm") or body_in.get("swarm_id") or "").strip()
    stored_session = str(body_in.get("stored_session") or "").strip()
    req_scope = str(body_in.get("scope_id") or "").strip()
    steer_note = str(body_in.get("steer_note") or "").strip()[:500]
    override_goal = str(body_in.get("override_goal") or "").strip()[:500] or None
    raw_seq = body_in.get("at_seq") if body_in.get("at_seq") is not None else body_in.get("seq")
    try:
        at_seq = max(0, int(raw_seq or 0))
    except (TypeError, ValueError):
        return _auth._error_payload(
            "invalid_request", "at_seq must be a non-negative integer", response=response
        )

    eff_viewer, aliases, err_payload = _auth._resolve_mutation_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload

    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=swarm_ref)
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "no_room")

    root_id, source_scope, owner_err = _auth._verify_root_owner_ro(
        bus_path,
        board,
        swarm_ref,
        eff_viewer,
        aliases,
        response,
        denied_msg="refused: only the primary owner can fork a scope",
        req_scope=req_scope,
    )
    if owner_err is not None:
        return owner_err

    if not _auth._rate_ok_request(
        request,
        eff_viewer,
        limit=_auth.MUTATION_PER_MINUTE,
        bucket="mutation",
        peer_limit=_auth.MUTATION_PEER_PER_MINUTE,
    ):
        return _auth._error_payload("rate_limited", "rate limit exceeded; slow down", response=response)

    try:
        conn = _auth._open_bus_rw_path(bus_path)
    except Exception as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}")
    try:
        bus_mod = _auth._bus_module()
        fork_fn = getattr(bus_mod, "fork_scope_from_seq", None) if bus_mod is not None else None
        if callable(fork_fn):
            fres = fork_fn(
                conn,
                source_scope,
                at_seq,
                override_goal=override_goal,
                steer_note=steer_note or None,
            )
            if isinstance(fres, dict):
                out = {"ok": bool(fres.get("ok", True)), "source_scope_id": source_scope, "at_seq": at_seq, **fres}
            else:
                out = {"ok": True, "source_scope_id": source_scope, "at_seq": at_seq, "forked_scope_id": str(fres)}
        else:
            import uuid as _uuid

            forked_id = f"fork-{_uuid.uuid4().hex[:8]}"
            now = time.time()
            conn.execute(
                "INSERT INTO scopes(scope_id, root_swarm_id, parent_scope_id, depth, owner_session, state, created_ts, vision_anchor_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    forked_id,
                    root_id,
                    source_scope,
                    1,
                    eff_viewer,
                    "active",
                    now,
                    json.dumps({"goal": override_goal or f"Fork of {source_scope} @{at_seq}", "steer_note": steer_note}),
                ),
            )
            conn.commit()
            out = {"ok": True, "source_scope_id": source_scope, "at_seq": at_seq, "forked_scope_id": forked_id}

        _auth._signal_board_event()
        _auth._audit(
            {
                "action": "fork_scope",
                "room": root_id,
                "source_scope_id": source_scope,
                "at_seq": at_seq,
                "forked_scope_id": out.get("forked_scope_id") or out.get("scope_id") or "",
                "viewer": eff_viewer,
            }
        )
        return out
    except Exception as exc:
        return _auth._error_payload("internal", f"fork failed: {_auth._redact_error_text(exc)}", response=response)
    finally:
        _auth._close_quietly(conn)


def _coerce_pin_flag(raw: Any) -> bool | None:
    """Strict ``pinned`` body flag: bools, 0/1 and the usual words; anything else is ``None``."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    token = str(raw if raw is not None else "").strip().lower()
    if token in {"1", "true", "yes", "on", "pin", "pinned"}:
        return True
    if token in {"0", "false", "no", "off", "unpin", "unpinned"}:
        return False
    return None


async def swarms_pin(request: Request, response: Response = None) -> dict[str, Any]:
    """``POST /swarms/pin`` — pin or unpin one archived swarm (Primary only, audited).

    The Past Swarms drawer's only mutation. Pinning is metadata on the catalog row, so it never
    opens the archived database and never creates one. Fenced like the history read: a routed
    worker's request is refused before the catalog is touched.
    """
    board = _auth._board_state()
    body_in = await _auth._read_json_body(request)
    viewer = str(body_in.get("viewer") or "").strip()
    stored_session = str(body_in.get("stored_session") or "").strip()
    swarm_id = str(
        body_in.get("swarm_id") or body_in.get("swarm") or body_in.get("root_swarm_id") or ""
    ).strip()
    pinned = _coerce_pin_flag(body_in.get("pinned"))
    if not swarm_id:
        return _auth._error_payload("invalid_request", "swarm_id is required", response=response)
    if pinned is None:
        return _auth._error_payload(
            "invalid_request", "pinned must be a boolean (true to pin, false to unpin)", response=response
        )

    eff_viewer, aliases, err_payload = _auth._resolve_mutation_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return err_payload
    if not _auth._rate_ok_request(
        request,
        eff_viewer,
        limit=_auth.MUTATION_PER_MINUTE,
        bucket="mutation",
        peer_limit=_auth.MUTATION_PEER_PER_MINUTE,
    ):
        return _auth._error_payload("rate_limited", "rate limit exceeded; slow down", response=response)

    bus_mod = None
    try:
        bus_mod = _auth._bus_module()
    except Exception:
        bus_mod = None
    gate_fn = getattr(bus_mod, "archive_owner_check", None)
    get_fn = getattr(bus_mod, "catalog_get", None)
    set_fn = getattr(bus_mod, "catalog_set_pinned", None)
    open_fn = getattr(bus_mod, "archive_identity_conn", None)
    if not callable(gate_fn) or not callable(get_fn) or not callable(set_fn):
        return _auth._error_payload(
            "unavailable", "history unavailable: swarm bus archive module not loaded", response=response
        )
    identity_conn = None
    if callable(open_fn):
        try:
            identity_conn = open_fn(eff_viewer, base_db_path=_auth._bus_db())
        except Exception:
            identity_conn = None
    try:
        gate = gate_fn(eff_viewer, conn=identity_conn, base_db_path=_auth._bus_db()) or {}
    finally:
        _auth._close_quietly(identity_conn)
    if not gate.get("allowed"):
        return _auth._refused_payload(
            "forbidden",
            str(gate.get("reason") or "history is owner-only"),
            response=response,
            board=board,
        )
    try:
        row = get_fn(swarm_id, base_db_path=_auth._bus_db())
    except Exception as exc:
        return _auth._error_payload(
            "internal", f"pin failed: {_auth._redact_error_text(exc)}", response=response
        )
    if not isinstance(row, dict):
        return _auth._error_payload(
            "not_found",
            f"no archived swarm {swarm_id!r} in this profile's catalog",
            response=response,
            swarm_id=swarm_id,
        )
    try:
        updated = set_fn(swarm_id, bool(pinned), base_db_path=_auth._bus_db())
    except Exception as exc:
        return _auth._error_payload(
            "internal", f"pin failed: {_auth._redact_error_text(exc)}", response=response
        )
    if not isinstance(updated, dict):
        return _auth._error_payload("internal", "pin failed: catalog row vanished", response=response)
    _auth._signal_board_event()
    _auth._audit(
        {
            "action": "swarm_pin" if pinned else "swarm_unpin",
            "room": swarm_id,
            "viewer": eff_viewer,
            "pinned": bool(pinned),
        }
    )
    return {
        "ok": True,
        "v": getattr(board, "API_VERSION", 3),
        "generated_at": board.now_iso(),
        "swarm_id": swarm_id,
        "pinned": bool(updated.get("pinned")),
        "role": str(gate.get("role") or "unknown"),
        "swarm": updated,
    }

"""Root-owner write dashboard HTTP routes: ``/say``, ``/campaign/control``, ``/approvals/resolve``, ``/fork``."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import inspect
import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Mapping
from pathlib import Path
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


def _interaction_mode(
    payload: Mapping[str, Any] | None = None,
    *,
    project_root: str = "",
    conn: Any = None,
    scope_id: str = "",
) -> str:
    """``pyramid`` (default) or ``room``: explicit body > env > plugin config > runtime config.

    Wave 29.5 (28.6): resolve the room's ``project_root`` (payload, then scope loop_spec /
    toolchain manifest via :func:`_room_project_root`) and pass it to the Wave 28.6A cascade
    resolver, so a ``.swarm/project.yaml`` interaction override is honored in dashboard room mode.
    """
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
            root = str(project_root or (payload or {}).get("project_root") or (payload or {}).get("cwd") or "").strip()
            if not root and conn is not None and scope_id:
                root = _room_project_root(conn, scope_id)
            mode = str(resolver(root or None) or "").strip().lower()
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


def _hooks_submodule(subname: str) -> Any:
    """Resolve ``_hooks.<subname>`` across package, facade, and bare module loads."""
    suffix = f"._hooks.{subname}"
    bare = f"_hooks.{subname}"
    for name, mod in list(sys.modules.items()):
        if name.endswith(suffix) or name == bare:
            return mod
    for cand in (f"hermes_swarm._hooks.{subname}", f"plugin._hooks.{subname}", bare):
        try:
            return importlib.import_module(cand)
        except Exception:
            continue
    return None


def _clear_scope_budget_freeze_ram(scope_id: str) -> None:
    """Clear in-process budget freeze state across BOTH ``db_conn`` and ``telemetry_budget`` (SB-10)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return
    db_mod = _hooks_submodule("db_conn")
    fn = getattr(db_mod, "clear_scope_budget_freeze_ram", None) if db_mod is not None else None
    if callable(fn):
        try:
            fn(sid)
        except Exception as exc:
            logger.debug("db_conn.clear_scope_budget_freeze_ram failed for %s: %s", sid, exc)
    tb = _hooks_submodule("telemetry_budget")
    if tb is not None:
        set_fn = getattr(tb, "_set_scope_budget_frozen", None)
        if callable(set_fn):
            try:
                set_fn(sid, "")
            except Exception as exc:
                logger.debug("telemetry_budget._set_scope_budget_frozen failed for %s: %s", sid, exc)
        buf = getattr(tb, "_SCOPE_USAGE_BUFFER", None)
        if isinstance(buf, dict) and isinstance(buf.get(sid), dict):
            buf[sid]["frozen"] = False
            buf[sid]["freeze_reason"] = ""


def _update_scope_limits_atomic(
    conn: Any,
    bus_mod: Any,
    scope_id: str,
    patch: dict[str, Any] | None = None,
    *,
    clear_all: bool = False,
    raise_multiplier: float | None = None,
    unfreeze: bool = True,
) -> dict[str, Any]:
    """Call ``bus.budget_update_scope_limits`` (Lane 7B-A contract) with safe atomic fallback."""
    fn = getattr(bus_mod, "budget_update_scope_limits", None) if bus_mod is not None else None
    if callable(fn):
        try:
            res = fn(
                conn,
                scope_id,
                patch,
                clear_all=clear_all,
                raise_multiplier=raise_multiplier,
                unfreeze=unfreeze,
            )
            if isinstance(res, dict):
                return res
        except TypeError:
            pass
    sc_cols = _auth._table_columns(conn, "scopes")
    if "budget_json" not in sc_cols:
        return {"ok": False, "error_code": "unavailable", "error": "budget_json column unavailable"}
    b_dict: dict[str, Any] = {}
    started_tx = False
    try:
        if not getattr(conn, "in_transaction", False):
            conn.execute("BEGIN IMMEDIATE")
            started_tx = True
        row = conn.execute("SELECT budget_json FROM scopes WHERE scope_id=? LIMIT 1", (scope_id,)).fetchone()
        if row is None:
            if started_tx:
                conn.rollback()
            return {"ok": False, "error_code": "scope_not_found", "error": f"scope {scope_id!r} not found"}
        raw = row[0] if not isinstance(row, dict) else row.get("budget_json")
        parsed = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw if isinstance(raw, dict) else {})
        b_dict = dict(parsed) if isinstance(parsed, dict) else {}
        limits = dict(b_dict.get("limits")) if isinstance(b_dict.get("limits"), dict) else {}
        if clear_all:
            for k in ("max_tokens", "max_uncached_tokens", "max_cost_usd", "max_wall_seconds", "max_files_changed", "max_errors", "max_wakes_per_member", "max_step_turns", "max_attempts"):
                limits[k] = 0.0 if k == "max_cost_usd" else 0
            b_dict["source"] = "none"
        else:
            if raise_multiplier is not None and float(raise_multiplier) > 0:
                mult = float(raise_multiplier)
                for k in ("max_tokens", "max_uncached_tokens", "max_cost_usd", "max_wall_seconds", "max_files_changed"):
                    cur_v = limits.get(k, b_dict.get(k, 0))
                    try:
                        fv = float(cur_v or 0)
                    except (TypeError, ValueError):
                        fv = 0.0
                    if fv > 0:
                        limits[k] = round(fv * mult, 4) if k == "max_cost_usd" else int(round(fv * mult))
                b_dict["source"] = "explicit"
            if isinstance(patch, dict):
                for k, v in patch.items():
                    if v is None:
                        continue
                    if k == "freeze_action":
                        if str(v).strip().lower() in ("warn", "pause_workers", "pause_all"):
                            b_dict["freeze_action"] = str(v).strip().lower()
                        continue
                    try:
                        limits[k] = max(0.0, float(v)) if k == "max_cost_usd" else max(0, int(float(v)))
                    except (TypeError, ValueError):
                        return {"ok": False, "error_code": "invalid_request", "error": f"invalid numeric limit for {k}"}
                b_dict["source"] = "explicit"
        b_dict["limits"] = limits
        for k in ("max_tokens", "max_uncached_tokens", "max_cost_usd", "max_wall_seconds", "max_files_changed"):
            if k in limits:
                b_dict[k] = limits[k]
        if unfreeze or clear_all or (raise_multiplier is not None):
            b_dict["status"] = "ok"
            b_dict["frozen"] = False
            b_dict["reserve_locked"] = False
            b_dict["freeze_reason"] = ""
        b_dict["budget_updated_ts"] = time.time()
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(b_dict), scope_id))
        conn.commit()
    except Exception as exc:
        if started_tx or getattr(conn, "in_transaction", False):
            with contextlib.suppress(Exception):
                conn.rollback()
        return {"ok": False, "error_code": "internal", "error": f"limit update failed: {_auth._redact_error_text(exc)}"}
    return {"ok": True, "scope_id": scope_id, "budget": b_dict}


def _scope_budget_summary_from_conn(
    conn: Any,
    scope_id: str,
    *,
    token_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build canonical ``budget_summary`` using ``_bus.build_budget_summary`` + live ``token_summary`` (SB-02)."""
    sc_cols = _auth._table_columns(conn, "scopes")
    sel_cols = ["scope_id"] + [c for c in ("budget_json", "loop_spec_json", "created_ts", "closed_ts", "state") if c in sc_cols]
    row = conn.execute(f"SELECT {', '.join(sel_cols)} FROM scopes WHERE scope_id=? LIMIT 1", (scope_id,)).fetchone()
    row_dict = dict(row) if row is not None else {"scope_id": scope_id}
    eff_ts = token_summary
    if eff_ts is None:
        try:
            board = _auth._board_state()
            build_fn = getattr(board, "_build_cache_efficiency_summary", None)
            if callable(build_fn):
                s_rows = conn.execute(
                    "SELECT child_session FROM roster WHERE scope_id=?",
                    (scope_id,),
                ).fetchall()
                sids = {str(r[0]) for r in s_rows if r and r[0]}
                if sids:
                    cand = build_fn(sids, root_swarm_id=scope_id, scope_ids=[scope_id])
                    if isinstance(cand, dict):
                        eff_ts = cand
        except Exception as exc:
            logger.debug("live token_summary lookup skipped for %s: %s", scope_id, exc)
    try:
        bus_mod = _auth._bus_module()
        bus_fn = getattr(bus_mod, "build_budget_summary", None) if bus_mod is not None else None
        if callable(bus_fn):
            try:
                res = bus_fn(conn, scope_id, token_summary=eff_ts)
                if isinstance(res, dict) and "unlimited" in res:
                    return res
            except TypeError:
                pass
    except Exception as exc:
        logger.debug("bus.build_budget_summary lookup skipped for %s: %s", scope_id, exc)
    try:
        from _board.steps_overview import _build_budget_summary as _bs_fn

        return _bs_fn(row_dict, token_summary=eff_ts)
    except Exception as exc:
        logger.warning("budget_summary build failed for %s: %s", scope_id, exc)
        return {}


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
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response)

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
            "suspend_scope",
            "set_limits",
            "unfreeze",
            "step_control",
            "undo_scope",
            "undo_external",
            "export_capsule",
            "land_workstream",
            "approve_all",
            "request_changes",
            "inline_comment",
            "inline_comments",
            "inline_edit",
            "outbox_list",
            "outbox_batch_approve",
            "outbox_batch_reject",
            "outbox_stage",
        ):
            return _auth._error_payload(
                "invalid_request",
                "action must be one of: say, wake, retire, reply, pause, resume, nudge, dismiss_watchdog,"
                " cancel_scope, pause_pod, resume_pod, steer_pod, resume_scope, suspend_scope, set_limits,"
                " unfreeze, step_control, undo_scope, undo_external, export_capsule, land_workstream,"
                " request_changes, inline_edit, outbox_list, outbox_batch_approve, outbox_batch_reject, outbox_stage",
                response=response,
            )

        # Wave 28.8 one-click [Land Workstream Now] partial harvest (returns before body checks).
        if action == "land_workstream":
            if sc_row is not None and (sc_row["state"] in ("closed", "closing", "cancelled", "canceled") or sc_row["closed_ts"] is not None):
                return _auth._error_payload(
                    "scope_closed", "this scope is closed — cannot land workstream", response=response
                )
            if sc_row is None and root_row and (root_row["state"] == "closed" or root_row["closed_ts"] is not None):
                return _auth._error_payload(
                    "scope_closed", "this wave is closed — cannot land workstream", response=response
                )
            slug = str(payload.get("workstream") or payload.get("slug") or "").strip()
            if not slug:
                return _auth._error_payload(
                    "invalid_request",
                    "workstream (slug) is required for action='land_workstream'",
                    response=response,
                )
            land_fn = getattr(bus_mod, "workstream_land", None)
            if not callable(land_fn):
                return _auth._error_payload("unavailable", "workstream_land is unavailable in this bus module", response=response)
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
                if not res.get("ok"):
                    return _auth._error_payload(
                        str(res.get("error_code") or "invalid_request"),
                        str(res.get("error") or "workstream_land failed"),
                        response=response,
                        swarm=root_id,
                        room=root_id,
                        scope_id=target_scope,
                        workstream=slug,
                    )
                return {**res, "swarm": root_id, "room": root_id, "scope_id": target_scope, "workstream": slug, "viewer": eff_viewer}
            return _auth._error_payload("internal", "workstream_land returned no result", response=response)

        if action == "approve_all":
            ws_slug = str(payload.get("workstream") or payload.get("slug") or "").strip()
            msg_body = str(payload.get("body") or "").strip() or "Approved from Cockpit — proceed to land verified work."
            landed_res: dict[str, Any] | None = None
            if ws_slug:
                land_fn = getattr(bus_mod, "workstream_land", None)
                if callable(land_fn):
                    cand = land_fn(
                        conn,
                        target_scope,
                        ws_slug,
                        reason=msg_body,
                        actor_session=say_actor,
                    )
                    if isinstance(cand, dict):
                        landed_res = cand
            bus_mod.post_msg(conn, target_scope, say_actor, "primary", "steer", msg_body, to_session="")
            woke_flag = False
            ld = _auth._loop_driver()
            wake_fn = getattr(ld, "wake_teammate", None) if ld is not None else None
            if callable(wake_fn) and root_owner:
                try:
                    wres = wake_fn(
                        root_id,
                        target_scope,
                        root_owner,
                        msg_body,
                        by_session=say_actor,
                        reason="ui_approve_all",
                        allow_stand_in=True,
                    )
                    woke_flag = bool(isinstance(wres, dict) and wres.get("woke"))
                except Exception as exc:
                    _auth.logger.debug("approve_all wake failed: %s", exc)
            _auth._signal_board_event(ld, root_swarm_id=root_id, scope_id=target_scope)
            _auth._audit({"action": "approve_all", "room": root_id, "scope_id": target_scope, "viewer": eff_viewer, "workstream": ws_slug})
            return {
                "ok": True,
                "action": "approve_all",
                "swarm": root_id,
                "scope_id": target_scope,
                "woke": woke_flag,
                "landed": bool(landed_res and landed_res.get("ok")),
                **({"land_result": landed_res} if landed_res is not None else {}),
            }

        # Wave 28.20 — inline diff review comments + Visual Outbox actions (owner-authenticated above).
        if action in ("request_changes", "inline_comment", "inline_comments"):
            res = _handle_request_changes(conn, bus_mod, root_id, target_scope, say_actor, eff_viewer, payload)
            if not res.get("ok"):
                return _auth._error_payload(
                    str(res.get("error_code") or "invalid_request"),
                    str(res.get("error") or "inline comments failed"),
                    response=response,
                )
            _auth._signal_board_event()
            _auth._audit(
                {
                    "action": "request_changes",
                    "room": root_id,
                    "scope_id": target_scope,
                    "comments": int(res.get("comments") or 0),
                    "msg_id": res.get("msg_id"),
                    "viewer": eff_viewer,
                }
            )
            return {**res, "swarm": root_id, "room": root_id, "scope_id": target_scope, "viewer": eff_viewer}

        if action in ("outbox_list", "outbox_batch_approve", "outbox_batch_reject", "outbox_stage"):
            # RT-04: derive project_root strictly from the DB room; never let caller override target root.
            project_root = _room_project_root(conn, target_scope or root_id)
            caller_root = str(payload.get("project_root") or "").strip()
            if caller_root and project_root:
                try:
                    rp = Path(project_root).expanduser().resolve()
                    cp = Path(caller_root).expanduser().resolve()
                    if cp != rp and rp not in cp.parents:
                        return _auth._refused_payload(
                            "forbidden", "project_root does not match this swarm room", response=response
                        )
                except Exception:
                    return _auth._refused_payload(
                        "forbidden", "project_root does not match this swarm room", response=response
                    )
            elif caller_root and not project_root:
                return _auth._refused_payload(
                    "forbidden", "room has no bound project_root", response=response
                )
            res = _handle_outbox_action(conn, bus_mod, root_id, target_scope, say_actor, action, payload, project_root)
            if not res.get("ok"):
                return _auth._error_payload(
                    str(res.get("error_code") or "invalid_request"),
                    str(res.get("error") or f"{action} failed"),
                    response=response,
                )
            _auth._signal_board_event()
            _auth._audit({"action": action, "room": root_id, "scope_id": target_scope, "viewer": eff_viewer})
            return {**res, "swarm": root_id, "room": root_id, "scope_id": target_scope, "viewer": eff_viewer, "project_root": project_root}

        if action == "inline_edit":
            res = _handle_inline_edit_payload(conn, bus_mod, root_id, target_scope, say_actor, eff_viewer, payload, response)
            if not (isinstance(res, dict) and res.get("ok")):
                return res if isinstance(res, dict) else _auth._error_payload("internal", "inline edit failed", response=response)
            _auth._signal_board_event()
            _auth._audit(
                {
                    "action": "inline_edit",
                    "room": root_id,
                    "scope_id": res.get("scope_id") or target_scope,
                    "path": res.get("path") or "",
                    "artifact_id": res.get("artifact_id") or 0,
                    "viewer": eff_viewer,
                }
            )
            return {**res, "swarm": root_id, "room": root_id, "viewer": eff_viewer}

        # Wave 28.6B: a Room-composer message carries ``direct: true``. Pyramid (the default) keeps
        # the human with Primary; direct room chat only opens when interaction_mode is ``room``.
        interaction_mode = _interaction_mode(payload, conn=conn, scope_id=target_scope or root_id)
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
        if action in ("set_limits", "unfreeze"):
            clear_all = bool(
                payload.get("clear_all")
                or payload.get("clear_limits")
                or payload.get("unlimited")
            )
            raw_mult = payload.get("raise_multiplier")
            mult_val: float | None = None
            if raw_mult is not None and raw_mult != "":
                try:
                    mult_val = float(raw_mult)
                    if mult_val <= 0:
                        return _auth._error_payload("invalid_request", "raise_multiplier must be > 0", response=response)
                except (TypeError, ValueError):
                    return _auth._error_payload("invalid_request", "invalid raise_multiplier", response=response)
            limit_patch: dict[str, Any] = {}
            for lk in (
                "max_tokens",
                "max_uncached_tokens",
                "max_cost_usd",
                "max_wall_seconds",
                "max_files_changed",
                "max_errors",
                "max_wakes_per_member",
                "max_step_turns",
                "max_attempts",
                "freeze_action",
            ):
                if lk in payload and payload.get(lk) is not None:
                    limit_patch[lk] = payload.get(lk)
            upd_res = _update_scope_limits_atomic(
                conn,
                bus_mod,
                target_scope,
                limit_patch or None,
                clear_all=clear_all,
                raise_multiplier=mult_val,
                unfreeze=bool(payload.get("unfreeze", True)),
            )
            if not upd_res.get("ok"):
                return _auth._error_payload(
                    str(upd_res.get("error_code") or "invalid_request"),
                    str(upd_res.get("error") or f"{action} failed"),
                    response=response,
                    scope_id=target_scope,
                )
            _clear_scope_budget_freeze_ram(target_scope)
            want_resume = bool(payload.get("resume", action == "unfreeze"))
            resumed_info: dict[str, Any] | None = None
            if want_resume and mod is not None and callable(getattr(mod, "resume_paused_scope", None)):
                try:
                    r_out = mod.resume_paused_scope(
                        conn, target_scope, actor_session=say_actor, reason=body or f"{action} from cockpit"
                    )
                    if isinstance(r_out, dict):
                        resumed_info = r_out
                except Exception as exc:
                    _auth.logger.debug("resume_paused_scope after %s failed: %s", action, exc)
            _auth._signal_board_event()
            _auth._audit(
                {
                    "action": action,
                    "room": root_id,
                    "scope_id": target_scope,
                    "viewer": eff_viewer,
                    "clear_all": clear_all,
                    "raise_multiplier": mult_val,
                    "limits": limit_patch,
                    "resumed": want_resume,
                }
            )
            return {
                "ok": True,
                "action": action,
                "swarm": root_id,
                "scope_id": target_scope,
                "budget_summary": _scope_budget_summary_from_conn(conn, target_scope),
                "resumed": bool((resumed_info or {}).get("ok")) if resumed_info is not None else False,
            }

        if action == "suspend_scope":
            _clear_scope_budget_freeze_ram(target_scope)
            suspend_fn = getattr(mod, "suspend_scope", None) if mod is not None else None
            if callable(suspend_fn):
                try:
                    res_s = suspend_fn(
                        conn, target_scope, actor_session=say_actor, reason=body or "paused from cockpit"
                    )
                except Exception as exc:
                    return _auth._error_payload(
                        "internal", f"suspend_scope failed: {_auth._redact_error_text(exc)}", response=response
                    )
                if not isinstance(res_s, dict) or not res_s.get("ok"):
                    return _auth._error_payload(
                        str((res_s or {}).get("error_code") or "invalid_request"),
                        str((res_s or {}).get("error") or "suspend_scope failed"),
                        response=response,
                        scope_id=target_scope,
                    )
            else:
                ls_row = conn.execute("SELECT loop_spec_json FROM scopes WHERE scope_id=? LIMIT 1", (target_scope,)).fetchone()
                if ls_row is None:
                    return _auth._error_payload("scope_not_found", f"scope {target_scope!r} not found", response=response)
                raw_ls = ls_row[0] if not isinstance(ls_row, dict) else ls_row.get("loop_spec_json")
                ls_d = json.loads(raw_ls) if isinstance(raw_ls, str) and raw_ls.strip() else {}
                if not isinstance(ls_d, dict):
                    ls_d = {}
                ls_d.update(
                    {
                        "suspended": True,
                        "suspended_ts": time.time(),
                        "suspend_reason": body or "paused from cockpit",
                        "suspended_by": say_actor,
                        "primary_unlocked": True,
                    }
                )
                conn.execute("UPDATE scopes SET loop_spec_json=? WHERE scope_id=?", (json.dumps(ls_d), target_scope))
                conn.commit()
                res_s = {"ok": True, "suspended": True, "primary_unlocked": True}
            _auth._signal_board_event()
            _auth._audit({"action": "suspend_scope", "room": root_id, "scope_id": target_scope, "viewer": eff_viewer})
            return {"ok": True, "action": "suspend_scope", "swarm": root_id, "scope_id": target_scope, **res_s}

        if action == "step_control":
            raw_step_id = payload.get("step_id")
            try:
                step_id_i = int(raw_step_id)
            except (TypeError, ValueError):
                return _auth._error_payload("invalid_request", "step_id integer is required", response=response)
            op = str(payload.get("op") or payload.get("step_action") or "").strip().lower()
            valid_ops = ("skip", "cancel", "reset_attempts", "unblock", "reset", "retry", "pause", "resume")
            if op not in valid_ops:
                return _auth._error_payload(
                    "invalid_request", f"op must be one of: {', '.join(valid_ops)}", response=response
                )
            s_row = conn.execute(
                "SELECT s.step_id, s.scope_id, s.status, s.attempt, s.escalation_json "
                "FROM steps s JOIN scopes sc ON sc.scope_id = s.scope_id "
                "WHERE s.step_id=? AND sc.root_swarm_id=? LIMIT 1",
                (step_id_i, root_id),
            ).fetchone()
            if s_row is None:
                return _auth._error_payload("not_found", f"step {step_id_i} not found in this swarm", response=response)
            s_scope = str(s_row[1] if not isinstance(s_row, dict) else s_row.get("scope_id"))
            note_txt = str(payload.get("note") or "")
            sc_fn = getattr(bus_mod, "step_control", None) if bus_mod is not None else None
            sc_res: dict[str, Any] | None = None
            if callable(sc_fn):
                try:
                    raw_res = sc_fn(
                        conn,
                        s_scope,
                        step_id_i,
                        op,
                        reason=body,
                        note=note_txt,
                        actor=say_actor,
                    )
                    if isinstance(raw_res, dict):
                        sc_res = raw_res
                except Exception as exc:
                    return _auth._error_payload(
                        "internal", f"step_control failed: {_auth._redact_error_text(exc)}", response=response
                    )
            if sc_res is None:
                # Lock 1 canonical semantics strictly scoped by (scope_id, step_id) inside BEGIN IMMEDIATE.
                now_s = time.time()
                started_tx = False
                cur_status = str(s_row[2] if not isinstance(s_row, dict) else s_row.get("status") or "")
                try:
                    if not getattr(conn, "in_transaction", False):
                        conn.execute("BEGIN IMMEDIATE")
                        started_tx = True
                    if op == "skip":
                        conn.execute(
                            "UPDATE steps SET status='skipped', ended_ts=? WHERE scope_id=? AND step_id=?",
                            (now_s, s_scope, step_id_i),
                        )
                        out_status = "skipped"
                    elif op == "cancel":
                        conn.execute(
                            "UPDATE steps SET status='cancelled', ended_ts=? WHERE scope_id=? AND step_id=?",
                            (now_s, s_scope, step_id_i),
                        )
                        out_status = "cancelled"
                    elif op == "pause":
                        conn.execute(
                            "UPDATE steps SET status='paused', ended_ts=NULL WHERE scope_id=? AND step_id=?",
                            (s_scope, step_id_i),
                        )
                        out_status = "paused"
                    elif op == "resume":
                        conn.execute(
                            "UPDATE steps SET status='pending', ended_ts=NULL WHERE scope_id=? AND step_id=?",
                            (s_scope, step_id_i),
                        )
                        out_status = "pending"
                    elif op == "reset_attempts":
                        conn.execute(
                            "UPDATE steps SET attempt=0 WHERE scope_id=? AND step_id=?",
                            (s_scope, step_id_i),
                        )
                        out_status = cur_status
                    elif op == "unblock":
                        conn.execute(
                            "UPDATE steps SET status='pending', ended_ts=NULL, escalation_json=NULL "
                            "WHERE scope_id=? AND step_id=?",
                            (s_scope, step_id_i),
                        )
                        out_status = "pending"
                    elif op == "reset":
                        conn.execute(
                            "UPDATE steps SET status='pending', attempt=0, ended_ts=NULL, escalation_json=NULL "
                            "WHERE scope_id=? AND step_id=?",
                            (s_scope, step_id_i),
                        )
                        out_status = "pending"
                    else:  # retry
                        conn.execute(
                            "UPDATE steps SET status='pending', attempt=COALESCE(attempt, 0) + 1, "
                            "ended_ts=NULL, escalation_json=NULL WHERE scope_id=? AND step_id=?",
                            (s_scope, step_id_i),
                        )
                        out_status = "pending"
                    conn.commit()
                    sc_res = {"ok": True, "scope_id": s_scope, "step_id": step_id_i, "op": op, "status": out_status}
                except Exception as exc:
                    if started_tx or getattr(conn, "in_transaction", False):
                        with contextlib.suppress(Exception):
                            conn.rollback()
                    return _auth._error_payload(
                        "internal", f"step_control failed: {_auth._redact_error_text(exc)}", response=response
                    )
            if not sc_res.get("ok"):
                return _auth._error_payload(
                    str(sc_res.get("error_code") or "conflict"),
                    str(sc_res.get("error") or "step_control refused"),
                    response=response,
                )
            _auth._signal_board_event()
            _auth._audit({"action": "step_control", "op": op, "room": root_id, "scope_id": s_scope, "step_id": step_id_i, "viewer": eff_viewer})
            return {
                "ok": True,
                "action": "step_control",
                "op": op,
                "swarm": root_id,
                "scope_id": s_scope,
                "step_id": step_id_i,
                "status": sc_res.get("status", ""),
                **({k: v for k, v in sc_res.items() if k not in ("ok", "action", "op", "swarm", "scope_id", "step_id", "status")}),
            }

        if action in ("resume_scope", "undo_scope", "undo_external", "export_capsule"):
            if mod is None:
                return _auth._error_payload(
                    "unavailable",
                    "reversibility is unavailable: tools.scope_lifecycle is not loaded",
                    response=response,
                )
            try:
                if action == "resume_scope":
                    limit_patch_r = {
                        lk: payload.get(lk)
                        for lk in ("max_tokens", "max_uncached_tokens", "max_cost_usd", "max_wall_seconds", "max_files_changed")
                        if lk in payload and payload.get(lk) is not None
                    }
                    clear_r = bool(payload.get("clear_all") or payload.get("clear_limits") or payload.get("unlimited"))
                    mult_r = float(payload["raise_multiplier"]) if payload.get("raise_multiplier") not in (None, "") else None
                    if clear_r or mult_r is not None or limit_patch_r or payload.get("unfreeze"):
                        _update_scope_limits_atomic(
                            conn,
                            bus_mod,
                            target_scope,
                            limit_patch_r or None,
                            clear_all=clear_r,
                            raise_multiplier=mult_r,
                            unfreeze=True,
                        )
                    _clear_scope_budget_freeze_ram(target_scope)
                    res = mod.resume_paused_scope(
                        conn, target_scope, actor_session=say_actor, reason=body or "resumed from cockpit"
                    )
                elif action in ("undo_scope", "undo_external"):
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
                        external=bool(payload.get("external")) or action == "undo_external",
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
            if not isinstance(res, dict) or not res.get("ok", True):
                return _auth._error_payload(
                    str((res or {}).get("error_code") or "internal"),
                    str((res or {}).get("error") or "scope_cancel failed"),
                    response=response,
                )
            cancelled_scopes = list(res.get("scope_ids") or [target_scope])
            cancelled_sessions = list(res.get("session_ids") or [])
            if cancelled_scopes and "paused_pods_json" in _auth._table_columns(conn, "scopes"):
                try:
                    ph_pp = ",".join("?" * len(cancelled_scopes))
                    conn.execute(
                        f"UPDATE scopes SET paused_pods_json='[]' WHERE scope_id IN ({ph_pp})",
                        tuple(cancelled_scopes),
                    )
                    conn.commit()
                except Exception:
                    with contextlib.suppress(Exception):
                        conn.rollback()
            for sid_clr in cancelled_scopes:
                _clear_scope_budget_freeze_ram(str(sid_clr))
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
                "state": "cancelled",
                "cancelled": True,
                "closed_by": "cancelled",
                "swarm": root_id,
                "room": root_id,
                "scope_id": target_scope,
                "scope_ids": cancelled_scopes,
                "session_ids": cancelled_sessions,
                "skipped_steps": int(res.get("skipped_steps") or 0),
                "resolved_escalations": int(res.get("resolved_escalations") or 0),
                "retired_members": int(res.get("retired_members") or 0),
            }

        if sc_row is not None and (sc_row["state"] in ("closed", "closing", "cancelled", "canceled") or sc_row["closed_ts"] is not None):
            return _auth._error_payload(
                "scope_closed", "this scope is closed — a closed scope takes no new mail", response=response
            )
        if sc_row is None and root_row and (root_row["state"] in ("closed", "closing", "cancelled", "canceled") or root_row["closed_ts"] is not None):
            return _auth._error_payload(
                "scope_closed", "this wave is closed — a closed room takes no new mail", response=response
            )

        idem_key = str(payload.get("client_msg_id") or payload.get("idempotency_key") or "").strip()[:128]
        if action == "say" and idem_key:
            cached_res = _say_idemp_get(root_id, idem_key)
            if cached_res is not None:
                return cached_res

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
            room_res = {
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
            if idem_key:
                _say_idemp_put(root_id, idem_key, room_res)
            return room_res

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
                return _auth._error_payload("forbidden", "cannot retire the primary root owner", response=response)
            ld = _auth._loop_driver()
            _cancel_member_runner(
                ld,
                post_scope,
                target_session,
                reason="retired_from_ui",
                mark_kind="retire",
                tip_session_id=str(row["tip_session_id"] or ""),
            )
            try:
                retired_ok = bool(bus_mod.roster_retire(conn, post_scope, target_session, summary="retired by user", fail_waiting=False, step_disposition="skip"))
            except TypeError:
                retired_ok = bool(bus_mod.roster_retire(conn, post_scope, target_session, summary="retired by user", fail_waiting=False))
            claim_rel = getattr(bus_mod, "claim_release_all", None)
            if callable(claim_rel):
                try:
                    claim_rel(conn, post_scope, target_session)
                except Exception as exc:
                    _auth.logger.debug("claim_release_all failed for %s: %s", target_session, exc)
            _auth._signal_board_event(ld)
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
                f"UPDATE roster SET state='paused', last_seen_ts=?{pw_set} "
                f"WHERE scope_id=? AND child_session=? AND state!='retired'",
                (now_ts, post_scope, target_session),
            )
            conn.commit()
            if body:
                bus_mod.post_msg(conn, post_scope, say_actor, "primary", "steer", body, to_session=target_session)
            _auth._signal_board_event(ld, root_swarm_id=root_id, scope_id=post_scope)
            _auth._audit({"action": "pause", "room": root_id, "scope_id": post_scope, "viewer": eff_viewer, "to": target_session})
            return {
                "ok": True,
                "swarm": root_id,
                "room": root_id,
                "scope_id": post_scope,
                "to": target_session,
                "to_label": target_label,
                "paused": True,
                "member_state": "paused",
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

        if wake_flag and prev_state == "paused":
            with contextlib.suppress(Exception):
                conn.execute(
                    "UPDATE roster SET state='active', last_seen_ts=? WHERE scope_id=? AND child_session=? AND state='paused'",
                    (time.time(), post_scope, target_session),
                )
                conn.commit()
        woke = False
        member_state = "active" if (wake_flag and prev_state == "paused") else prev_state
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
    origin_err = _auth._enforce_post_origin(request, response)
    if origin_err is not None:
        return origin_err
    return _write_say(payload or {}, request=request, response=response)


def campaign_control(payload: dict, request: Request = None, response: Response = None) -> dict[str, Any]:
    """Pause, resume, or inject backlog into the root owner's campaign."""
    origin_err = _auth._enforce_post_origin(request, response)
    if origin_err is not None:
        return origin_err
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
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response)
    try:
        conn = _auth._open_bus_rw_path(bus_path)
    except sqlite3.Error as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response)

    try:
        board = _auth._board_state()
        camp_swarm_ref = str(body_in.get("swarm") or "").strip()
        root_id = board.resolve_room(conn, camp_swarm_ref, eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._no_room_or_forbidden(
                camp_swarm_ref, response=response, board=board, forbidden_msg="no swarm room for this viewer"
            )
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
    origin_err = _auth._enforce_post_origin(request, response)
    if origin_err is not None:
        return origin_err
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
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response)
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
    origin_err = _auth._enforce_post_origin(request, response)
    if origin_err is not None:
        return origin_err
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
    root_id = ""
    source_scope = ""
    owner_err: dict[str, Any] | None = None
    if bus_path is not None and bus_path.exists():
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
    else:
        owner_err = _auth._error_payload("no_room", "no_room")

    # Cross-session archive fork (Past Swarms drawer in a new owner chat):
    # Only when the target is an archived (closed) swarm in this profile's catalog AND the caller
    # passes the owner-only archive gate (strictly blocking workers and unauthorized cross-room
    # sessions with 403). Never bypasses 404 scope_not_found or active-swarm ownership.
    cross_session_archive = False
    if (
        owner_err is not None
        and swarm_ref
        and owner_err.get("error_code") in ("forbidden", "no_room")
    ):
        bus_mod_chk = None
        try:
            bus_mod_chk = _auth._bus_module()
        except Exception:
            bus_mod_chk = None
        gate_fn = getattr(bus_mod_chk, "archive_owner_check", None) if bus_mod_chk is not None else None
        cat_get_fn = getattr(bus_mod_chk, "catalog_get", None) if bus_mod_chk is not None else None
        rel_fn = getattr(bus_mod_chk, "lineage_db_for_relpath", None) if bus_mod_chk is not None else None
        open_id_fn = getattr(bus_mod_chk, "archive_identity_conn", None) if bus_mod_chk is not None else None
        if callable(gate_fn) and callable(cat_get_fn):
            id_conn = None
            if callable(open_id_fn):
                try:
                    id_conn = open_id_fn(eff_viewer, base_db_path=_auth._bus_db())
                except Exception:
                    id_conn = None
            try:
                gate = gate_fn(eff_viewer, conn=id_conn, base_db_path=_auth._bus_db()) or {}
            finally:
                _auth._close_quietly(id_conn)
            if not gate.get("allowed"):
                return _auth._refused_payload(
                    "forbidden",
                    str(gate.get("reason") or "refused: only the primary owner can fork a scope"),
                    response=response,
                    board=board,
                )
            cat_row = None
            try:
                cat_row = cat_get_fn(swarm_ref, base_db_path=_auth._bus_db())
            except Exception:
                cat_row = None
            if isinstance(cat_row, dict):
                cat_state = str(cat_row.get("state") or "").strip().lower()
                if cat_state in ("", "open", "active"):
                    return _auth._refused_payload(
                        "forbidden",
                        "refused: only the primary owner can fork an active swarm",
                        response=response,
                        board=board,
                    )
                arch_path: Path | None = None
                rel = str(cat_row.get("db_relpath") or "").strip()
                if rel and callable(rel_fn):
                    try:
                        arch_path = Path(rel_fn(rel, base_db_path=_auth._bus_db()))
                    except Exception:
                        arch_path = None
                if arch_path is None:
                    cand_base = _auth._bus_db()
                    if cand_base.is_file():
                        arch_path = cand_base
                if arch_path is None or not arch_path.is_file():
                    return _auth._error_payload(
                        "not_found",
                        f"archived database for {swarm_ref!r} is no longer on disk",
                        response=response,
                    )
                arch_conn = None
                try:
                    arch_conn = _auth._open_ro(arch_path)
                    root_row = arch_conn.execute(
                        "SELECT scope_id, root_swarm_id, state, closed_ts, owner_session "
                        "FROM scopes WHERE scope_id=? OR root_swarm_id=? ORDER BY depth ASC LIMIT 1",
                        (swarm_ref, swarm_ref),
                    ).fetchone()
                    if root_row is not None:
                        r_state = str(root_row["state"] or "").strip().lower()
                        r_closed = (r_state not in ("", "open", "active")) or (root_row["closed_ts"] is not None)
                        if not r_closed:
                            return _auth._refused_payload(
                                "forbidden",
                                "refused: only the primary owner can fork an active swarm",
                                response=response,
                                board=board,
                            )
                        # Refuse if caller is a non-owner roster member inside the archived DB.
                        is_member_elsewhere = False
                        try:
                            member_row = arch_conn.execute(
                                "SELECT 1 FROM roster r JOIN scopes s ON s.scope_id = r.scope_id "
                                "WHERE (r.child_session=? OR r.tip_session_id=? OR COALESCE(r.subagent_id,'')=?) "
                                "  AND COALESCE(s.owner_session,'')<>? LIMIT 1",
                                (eff_viewer, eff_viewer, eff_viewer, eff_viewer),
                            ).fetchone()
                            is_member_elsewhere = member_row is not None
                        except sqlite3.Error:
                            is_member_elsewhere = False
                        if is_member_elsewhere:
                            return _auth._refused_payload(
                                "forbidden",
                                "refused: only the primary owner can fork a scope",
                                response=response,
                                board=board,
                            )
                        arch_root = str(root_row["root_swarm_id"] or root_row["scope_id"])
                        arch_scope, present = _auth._scope_in_room(arch_conn, arch_root, req_scope)
                        if not present:
                            return _auth._error_payload(
                                "scope_not_found",
                                f"scope {arch_scope!r} does not belong to this swarm",
                                response=response,
                            )
                        bus_path = arch_path
                        root_id = arch_root
                        source_scope = arch_scope or arch_root
                        owner_err = None
                        cross_session_archive = True
                        if response is not None:
                            response.status_code = 200
                except sqlite3.Error:
                    pass
                finally:
                    _auth._close_quietly(arch_conn)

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
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response)
    try:
        bus_mod = _auth._bus_module()
        fork_fn = getattr(bus_mod, "fork_scope_from_seq", None) if bus_mod is not None else None
        if callable(fork_fn):
            fork_kwargs: dict[str, Any] = {
                "override_goal": override_goal,
                "steer_note": steer_note or None,
            }
            try:
                sig = inspect.signature(fork_fn)
                if "owner_session" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    fork_kwargs["owner_session"] = eff_viewer
            except (TypeError, ValueError):
                pass
            fres = fork_fn(conn, source_scope, at_seq, **fork_kwargs)
            if isinstance(fres, dict):
                out = {"ok": bool(fres.get("ok", True)), "source_scope_id": source_scope, "at_seq": at_seq, **fres}
            else:
                out = {"ok": True, "source_scope_id": source_scope, "at_seq": at_seq, "forked_scope_id": str(fres)}
            if cross_session_archive:
                out["cross_session_archive"] = True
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
    origin_err = _auth._enforce_post_origin(request, response)
    if origin_err is not None:
        return origin_err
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


# ── Wave 28.20: interactive diff review, inline quick-edits & Outbox actions ──


def _room_project_root(conn: Any, scope_id: str) -> str:
    """Best-effort project root for a room/scope (loop_spec, toolchain manifest, work packets).

    Wave 29.5 (28.6): walk the scope's ancestor chain (``parent_scope_id`` up to the root) and
    also read the persisted toolchain manifest (``oracle_manifest_json.toolchain.project_root``),
    so a room whose own row carries no loop_spec still resolves the project root.
    """
    candidates = [str(scope_id or "").strip()]
    seen: set[str] = set()
    while candidates and len(seen) < 12:
        sid = candidates.pop(0)
        if not sid or sid in seen:
            continue
        seen.add(sid)
        with contextlib.suppress(Exception):
            row = conn.execute("SELECT root_swarm_id, parent_scope_id FROM scopes WHERE scope_id=?", (sid,)).fetchone()
            if row is not None:
                root_id, parent_id = str(row[0] or "").strip(), str(row[1] or "").strip()
                for nxt in (parent_id, root_id):
                    if nxt and nxt not in seen and nxt not in candidates:
                        candidates.append(nxt)
    for sid in [str(scope_id or "").strip(), *sorted(seen)]:
        if not sid:
            continue
        with contextlib.suppress(Exception):
            row = conn.execute("SELECT loop_spec_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
            if row is not None:
                spec = _auth._parse_json_field(row[0] if not isinstance(row, dict) else row.get("loop_spec_json"), {})
                if isinstance(spec, dict):
                    for key in ("project_root", "cwd", "root", "project_dir", "workspace"):
                        val = str(spec.get(key) or "").strip()
                        if val:
                            return val
        with contextlib.suppress(Exception):
            mrow = conn.execute("SELECT oracle_manifest_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
            if mrow is not None:
                manifest = _auth._parse_json_field(
                    mrow[0] if not isinstance(mrow, dict) else mrow.get("oracle_manifest_json"), {}
                )
                tc = manifest.get("toolchain") if isinstance(manifest, dict) else None
                if isinstance(tc, dict):
                    val = str(tc.get("project_root") or "").strip()
                    if val:
                        return val
        with contextlib.suppress(Exception):
            for r in conn.execute(
                "SELECT work_packet_json FROM steps WHERE scope_id=? ORDER BY step_id ASC LIMIT 8", (sid,)
            ).fetchall():
                pkt = _auth._parse_json_field(r[0], {})
                if isinstance(pkt, dict):
                    for key in ("project_root", "cwd", "workspace"):
                        val = str(pkt.get(key) or "").strip()
                        if val:
                            return val
    return ""


def _normalize_review_comment(raw: Any, idx: int = 0) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    path = str(raw.get("path") or raw.get("file") or raw.get("name") or "").strip()
    body = str(raw.get("body") or raw.get("text") or raw.get("comment") or raw.get("message") or "").strip()
    if not body:
        return None
    try:
        line = max(0, int(raw.get("line") or raw.get("line_number") or raw.get("start_line") or 0))
    except (TypeError, ValueError):
        line = 0
    sev = str(raw.get("severity") or raw.get("level") or "nit").strip().lower()
    if sev in ("critical", "error", "blocking", "blocker"):
        sev = "blocker"
    elif sev not in ("blocker", "nit"):
        sev = "nit"
    side = str(raw.get("side") or raw.get("anchor_side") or "new").strip().lower()
    if side not in ("new", "old", "both", "context"):
        side = "new"
    return {
        "id": str(raw.get("id") or f"c{idx + 1}"),
        "path": path,
        "line": line,
        "side": side,
        "severity": sev,
        "body": body[:4000],
    }


def _find_coder_session(conn: Any, root_id: str) -> tuple[str, str]:
    """Return ``(coder_session, scope_id)`` for the live @coder member of a room."""
    with contextlib.suppress(Exception):
        row = conn.execute(
            "SELECT r.child_session, r.scope_id, r.role_name, r.role_profile FROM roster r"
            " JOIN scopes s ON r.scope_id=s.scope_id"
            " WHERE s.root_swarm_id=? AND COALESCE(r.state, 'active')!='retired'"
            " AND (lower(COALESCE(r.role_profile, '')) IN ('coder','builder','implementer','dev')"
            "      OR lower(COALESCE(r.role_name, '')) LIKE '%coder%')"
            " ORDER BY r.started_ts DESC LIMIT 1",
            (root_id,),
        ).fetchone()
        if row is not None:
            return str(row[0] or ""), str(row[1] or root_id)
    return "", root_id


_SAY_IDEMP_LOCK = __import__("threading").Lock()
_SAY_IDEMP_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_SAY_IDEMP_TTL_S = 300.0
_SAY_IDEMP_MAX = 1024


def _say_idemp_get(room_id: str, idem_key: str) -> dict[str, Any] | None:
    if not idem_key:
        return None
    now = time.monotonic()
    with _SAY_IDEMP_LOCK:
        hit = _SAY_IDEMP_CACHE.get((room_id, idem_key))
        if hit is not None and (now - hit[0]) < _SAY_IDEMP_TTL_S:
            return dict(hit[1])
        return None


def _say_idemp_put(room_id: str, idem_key: str, res: dict[str, Any]) -> None:
    if not idem_key or not isinstance(res, dict) or not res.get("ok"):
        return
    now = time.monotonic()
    with _SAY_IDEMP_LOCK:
        _SAY_IDEMP_CACHE[(room_id, idem_key)] = (now, dict(res))
        if len(_SAY_IDEMP_CACHE) > _SAY_IDEMP_MAX:
            stale = [k for k, (ts, _) in _SAY_IDEMP_CACHE.items() if (now - ts) >= _SAY_IDEMP_TTL_S]
            for k in stale:
                _SAY_IDEMP_CACHE.pop(k, None)
            if len(_SAY_IDEMP_CACHE) > _SAY_IDEMP_MAX:
                oldest = sorted(_SAY_IDEMP_CACHE.items(), key=lambda kv: kv[1][0])[: len(_SAY_IDEMP_CACHE) - _SAY_IDEMP_MAX]
                for k, _ in oldest:
                    _SAY_IDEMP_CACHE.pop(k, None)


def _atomic_write_text(target: Path, content: str) -> None:
    import tempfile

    fd, tmp_name = tempfile.mkstemp(prefix=".hsw-inline-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(target))
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _handle_request_changes(
    conn: Any,
    bus_mod: Any,
    root_id: str,
    target_scope: str,
    actor: str,
    viewer: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Line-anchored review comments routed back to ``@coder`` as ``[Request Changes (N comments)]``."""
    raw_comments = payload.get("comments")
    if raw_comments is None:
        raw_comments = payload.get("annotations")
    if raw_comments is None:
        raw_comments = payload.get("line_comments")
    if isinstance(raw_comments, dict):
        raw_comments = [raw_comments]
    if raw_comments is None and (payload.get("body") or payload.get("text")) and (
        payload.get("line") is not None or payload.get("path") or payload.get("file")
    ):
        raw_comments = [dict(payload)]
    if not isinstance(raw_comments, (list, tuple)):
        raw_comments = []
    comments: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_comments):
        c = _normalize_review_comment(raw, idx)
        if c is not None:
            comments.append(c)
    if not comments:
        return {
            "ok": False,
            "error": "comments[] with path/line/body are required for request_changes",
            "error_code": "invalid_request",
        }
    retry_key = str(payload.get("request_id") or payload.get("retry_key") or payload.get("idempotency_key") or "").strip()
    kv_key = f"inline_comments:{retry_key}" if retry_key else ""
    if kv_key and bus_mod is not None:
        get_fn = getattr(bus_mod, "runtime_kv_get", None)
        if callable(get_fn):
            with contextlib.suppress(Exception):
                prev = get_fn(conn, root_id, kv_key)
                if isinstance(prev, dict):
                    return {**prev, "replayed": True}
    artifact_id = int(payload.get("artifact_id") or payload.get("id") or 0)
    art_scope = ""
    art_name = ""
    if artifact_id:
        with contextlib.suppress(Exception):
            row = conn.execute(
                "SELECT a.id, a.scope_id, a.name FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id"
                " WHERE a.id=? AND s.root_swarm_id=?",
                (artifact_id, root_id),
            ).fetchone()
            if row is not None:
                art_scope, art_name = str(row[1] or ""), str(row[2] or "")
    if not art_scope:
        first_path = next((c["path"] for c in comments if c["path"]), "")
        if first_path:
            with contextlib.suppress(Exception):
                base = Path(first_path).name
                esc_base = _escape_like(base)
                row = conn.execute(
                    "SELECT a.id, a.scope_id, a.name FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id"
                    " WHERE s.root_swarm_id=? AND (a.name=? OR a.name=? OR a.name LIKE ? ESCAPE '\\' OR a.name LIKE ? ESCAPE '\\')"
                    " ORDER BY a.id DESC LIMIT 1",
                    (root_id, first_path, base, f"%/{esc_base}", f"%\\{esc_base}"),
                ).fetchone()
                if row is not None:
                    artifact_id, art_scope, art_name = int(row[0]), str(row[1] or ""), str(row[2] or "")
    annotations: list[dict[str, Any]] = []
    ann_fn = getattr(bus_mod, "artifact_annotate", None) if bus_mod is not None else None
    if artifact_id and art_scope and callable(ann_fn):
        for c in comments:
            with contextlib.suppress(Exception):
                res = ann_fn(
                    conn,
                    art_scope,
                    int(artifact_id),
                    body=c["body"],
                    severity=c["severity"],
                    anchor={"path": c["path"], "line": c["line"], "side": c["side"], "file": c["path"]},
                    author_session=actor,
                    author_name="root-owner",
                )
                if isinstance(res, dict) and res.get("ok"):
                    annotations.append({"id": res.get("id"), "line": c["line"], "path": c["path"]})
    label = f"[Request Changes ({len(comments)} comments)]"
    lines = [label]
    for c in comments:
        loc = f"{c['path'] or art_name or 'file'}:{c['line']}" if c["line"] else (c["path"] or art_name or "file")
        lines.append(f"- {loc} ({c['side']}, {c['severity']}): {c['body']}")
    text = "\n".join(lines)[:16000]
    to_ref = str(payload.get("to") or payload.get("coder_session") or payload.get("target") or "").strip()
    coder_session, coder_scope = ("", target_scope or root_id)
    if not to_ref:
        coder_session, coder_scope = _find_coder_session(conn, root_id)
        to_ref = coder_session or "coder"
    else:
        coder_scope = target_scope or root_id
    post_scope = target_scope or root_id
    msg_id: Any = 0
    post_fn = getattr(bus_mod, "post_msg", None) if bus_mod is not None else None
    if callable(post_fn):
        try:
            msg_ref = post_fn(
                conn,
                post_scope,
                actor,
                "primary",
                "steer",
                text,
                to_session=coder_session or to_ref,
                wake_target=True,
            )
            msg_id = msg_ref.get("id") if isinstance(msg_ref, dict) else msg_ref
        except Exception:
            with contextlib.suppress(Exception):
                msg_id = post_fn(conn, post_scope, actor, "primary", "steer", text, to_session="")
    result = {
        "ok": True,
        "action": "request_changes",
        "label": label,
        "comments": len(comments),
        "comment_items": comments,
        "to": to_ref,
        "to_session": coder_session,
        "msg_id": msg_id,
        "body": text,
        "artifact_id": artifact_id,
        "annotations": annotations,
        "annotation_count": len(annotations),
        "scope_id": post_scope,
    }
    if kv_key and bus_mod is not None:
        set_fn = getattr(bus_mod, "runtime_kv_set", None)
        if callable(set_fn):
            with contextlib.suppress(Exception):
                set_fn(conn, root_id, kv_key, result)
    return result


def _apply_inline_edits(text: str, edits: list[Mapping[str, Any]]) -> tuple[str, list[dict[str, Any]], dict[str, Any] | None]:
    cur = str(text or "")
    applied: list[dict[str, Any]] = []
    for idx, raw in enumerate(edits):
        e = raw if isinstance(raw, Mapping) else {}
        old_present = any(k in e for k in ("old_text", "find", "old"))
        old_text = e.get("old_text") if "old_text" in e else e.get("find") if "find" in e else e.get("old")
        new_present = any(k in e for k in ("new_text", "replace", "new", "text"))
        new_text = e.get("new_text") if "new_text" in e else e.get("replace") if "replace" in e else e.get("new") if "new" in e else e.get("text")
        try:
            line_no = int(e.get("line") or e.get("line_number") or e.get("start_line") or 0)
        except (TypeError, ValueError):
            line_no = 0
        if not old_present and not new_present and line_no <= 0:
            continue
        new_val = "" if new_text is None else str(new_text)
        if old_present and old_text is not None and str(old_text) != "":
            needle = str(old_text)
            pos = cur.find(needle)
            if pos < 0:
                return cur, applied, {
                    "error_code": "edit_conflict",
                    "error": f"edit #{idx + 1}: old_text was not found before landing",
                    "line": line_no,
                    "path": str(e.get("path") or ""),
                }
            if line_no > 0:
                actual_line = cur.count("\n", 0, pos) + 1
                if actual_line != line_no:
                    return cur, applied, {
                        "error_code": "edit_conflict",
                        "error": f"edit #{idx + 1}: old_text is at line {actual_line}, not line {line_no}",
                        "line": line_no,
                    }
            replace_all = bool(e.get("replace_all"))
            cur = cur.replace(needle, new_val) if replace_all else cur.replace(needle, new_val, 1)
            applied.append({"mode": "replace_text", "line": line_no, "index": idx})
            continue
        if line_no > 0:
            lines = cur.splitlines(keepends=True)
            if line_no > len(lines):
                return cur, applied, {
                    "error_code": "edit_conflict",
                    "error": f"edit #{idx + 1}: line {line_no} is past end of file ({len(lines)} lines)",
                    "line": line_no,
                }
            old_line = lines[line_no - 1]
            eol = "\r\n" if old_line.endswith("\r\n") else ("\n" if old_line.endswith("\n") else "")
            lines[line_no - 1] = new_val + eol
            cur = "".join(lines)
            applied.append({"mode": "replace_line", "line": line_no, "index": idx})
            continue
        if new_present and e.get("append"):
            cur = cur + new_val
            applied.append({"mode": "append", "index": idx})
            continue
        return cur, applied, {
            "error_code": "invalid_request",
            "error": f"edit #{idx + 1}: provide old_text or a 1-based line",
        }
    return cur, applied, None


def _resolve_edit_target(
    conn: Any,
    bus_mod: Any,
    root_id: str,
    artifact_id: int,
    path: str,
) -> tuple[dict[str, Any] | None, str]:
    art: dict[str, Any] | None = None
    if artifact_id > 0:
        with contextlib.suppress(Exception):
            row = conn.execute(
                "SELECT a.* FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id"
                " WHERE a.id=? AND s.root_swarm_id=? LIMIT 1",
                (artifact_id, root_id),
            ).fetchone()
            if row is not None:
                art = dict(row)
    if art is not None:
        # Follow inline-edit versions forward so a retry/conflict checks the landed content.
        with contextlib.suppress(Exception):
            latest = conn.execute(
                "SELECT a.* FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id"
                " WHERE s.root_swarm_id=? AND a.scope_id=? AND a.name=? AND a.step_id=? AND a.attempt=?"
                " ORDER BY COALESCE(a.version, 1) DESC, a.id DESC LIMIT 1",
                (root_id, str(art.get("scope_id") or ""), str(art.get("name") or ""), int(art.get("step_id") or 0), int(art.get("attempt") or 1)),
            ).fetchone()
            if latest is not None and int(latest["id"]) >= int(art.get("id") or 0):
                art = dict(latest)
    if art is None and path:
        with contextlib.suppress(Exception):
            base = Path(path).name
            esc_base = _escape_like(base)
            row = conn.execute(
                "SELECT a.* FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id"
                " WHERE s.root_swarm_id=? AND (a.name=? OR a.name=? OR a.name LIKE ? ESCAPE '\\' OR a.name LIKE ? ESCAPE '\\')"
                " ORDER BY COALESCE(a.version, 1) DESC, a.id DESC LIMIT 1",
                (root_id, path, base, f"%/{esc_base}", f"%\\{esc_base}"),
            ).fetchone()
            if row is not None:
                art = dict(row)
    return art, (str(art.get("scope_id") or "") if art else "")


def _handle_inline_edit_payload(
    conn: Any,
    bus_mod: Any,
    root_id: str,
    target_scope: str,
    actor: str,
    viewer: str,
    payload: Mapping[str, Any],
    response: Any = None,
) -> dict[str, Any]:
    """Apply a root-owner inline quick-edit to an artifact and/or its project file before landing."""
    raw_art_id = payload.get("artifact_id") if payload.get("artifact_id") is not None else payload.get("id")
    try:
        artifact_id = max(0, int(raw_art_id or 0))
    except (TypeError, ValueError):
        artifact_id = 0
    path = str(payload.get("path") or payload.get("file") or payload.get("name") or "").strip()
    if not artifact_id and not path:
        return _auth._error_payload("invalid_request", "artifact_id or path is required", response=response)
    art, art_scope = _resolve_edit_target(conn, bus_mod, root_id, artifact_id, path)
    if art is not None and not artifact_id:
        artifact_id = int(art.get("id") or 0)
    # RT5-10: never fall back to caller-supplied payload["scope_id"] when resolving the bound room root.
    scope_for_root = str(art_scope or target_scope or root_id)
    # RT-01: NEVER trust caller-supplied project_root over the DB room's bound root.
    bound_root = _room_project_root(conn, art_scope or scope_for_root or root_id)
    caller_root = str(payload.get("project_root") or "").strip()
    if caller_root:
        if not bound_root:
            return _auth._refused_payload(
                "forbidden", "room has no bound project_root for inline edit", response=response
            )
        try:
            rp_chk = Path(bound_root).expanduser().resolve()
            cp_chk = Path(caller_root).expanduser().resolve()
            if cp_chk != rp_chk and rp_chk not in cp_chk.parents:
                return _auth._refused_payload(
                    "forbidden", "project_root does not match this swarm room", response=response
                )
        except Exception:
            return _auth._refused_payload(
                "forbidden", "project_root does not match this swarm room", response=response
            )
    project_root = bound_root
    if not path and art is not None:
        path = str(art.get("name") or "").strip()
    disk_target: Path | None = None
    root_path: Path | None = None
    if project_root and path:
        try:
            root_path = Path(project_root).expanduser().resolve()
            cand = (root_path / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
            if root_path == cand or root_path in cand.parents:
                disk_target = cand
        except Exception:
            disk_target = None
    old_content = ""
    source = ""
    if art is not None and str(art.get("body") or "").strip():
        old_content = str(art.get("body") or "")
        source = "artifact"
    if not old_content and disk_target is not None and disk_target.is_file():
        try:
            old_content = disk_target.read_text(encoding="utf-8", errors="replace")
            source = source or "file"
        except Exception:
            old_content = ""
    if art is None and not old_content and not (disk_target is not None and (disk_target.is_file() or bool(payload.get("create")))):
        return _auth._error_payload(
            "not_found",
            f"no artifact or editable file found for {path or artifact_id!r} in this room",
            response=response,
        )
    edits_raw = payload.get("edits")
    if edits_raw is None and isinstance(payload.get("edit"), Mapping):
        edits_raw = [dict(payload["edit"])]
    if edits_raw is None and any(k in payload for k in ("old_text", "new_text", "line", "start_line", "find", "replace")):
        edits_raw = [dict(payload)]
    if isinstance(edits_raw, Mapping):
        edits_raw = [dict(edits_raw)]
    if isinstance(payload.get("content"), str):
        new_content = str(payload["content"])
        applied: list[dict[str, Any]] = [{"mode": "replace_content"}]
        err: dict[str, Any] | None = None
    else:
        edits_list = [dict(e) for e in (edits_raw or []) if isinstance(e, Mapping)]
        if payload.get("path") or payload.get("file"):
            for e in edits_list:
                if not e.get("path"):
                    e["path"] = path
        new_content, applied, err = _apply_inline_edits(old_content, edits_list)
    if err is not None:
        status = 409 if err.get("error_code") == "edit_conflict" else None
        return _auth._error_payload(
            str(err.get("error_code") or "edit_conflict"),
            str(err.get("error") or "inline edit failed"),
            response=response,
            status=status,
            path=path,
            line=err.get("line", 0),
        )
    if not applied:
        return _auth._error_payload(
            "invalid_request",
            "no edits provided: pass old_text/new_text, a line replacement, or content",
            response=response,
        )
    # CRASH-06: normalize CRLF -> LF before SHA-256 so Windows/POSIX edits agree consistently.
    norm_new_content = new_content.replace("\r\n", "\n").replace("\r", "\n")
    new_sha = hashlib.sha256(norm_new_content.encode("utf-8", errors="replace")).hexdigest()
    new_bytes = len(new_content.encode("utf-8", errors="replace"))
    file_written = False
    if disk_target is not None:
        head_stripped = new_content.lstrip()
        looks_like_diff = head_stripped.startswith(("diff --git ", "--- a/", "+++ b/"))
        if looks_like_diff and not str(path).lower().endswith((".diff", ".patch")):
            return _auth._error_payload(
                "invalid_request",
                "refusing to overwrite a workspace file with raw diff text; edit the target source file instead",
                response=response,
            )
        if not disk_target.is_file() and not (payload.get("create") or payload.get("allow_create")):
            return _auth._error_payload("not_found", f"file {path!r} does not exist", response=response)
        if not disk_target.parent.exists():
            if payload.get("create") or payload.get("allow_create"):
                disk_target.parent.mkdir(parents=True, exist_ok=True)
            else:
                return _auth._error_payload("not_found", f"parent folder for {path!r} does not exist", response=response)
        try:
            _atomic_write_text(disk_target, new_content)
            file_written = True
        except Exception as exc:
            return _auth._error_payload("internal", f"inline edit write failed: {_auth._redact_error_text(exc)}", response=response)
    new_art_id = 0
    art_updated = False
    add_fn = getattr(bus_mod, "artifact_add", None) if bus_mod is not None else None
    if callable(add_fn) and art is not None:
        meta_old = _auth._parse_json_field(art.get("meta_json"), {})
        if not isinstance(meta_old, dict):
            meta_old = {}
        meta = {
            **meta_old,
            "inline_edit": True,
            "inline_edited_from": int(art.get("id") or 0),
            "inline_edited_by": str(viewer or actor),
            "inline_edit_path": path,
            "inline_edit_edits": applied,
        }
        try:
            added = add_fn(
                conn,
                str(art.get("scope_id") or scope_for_root),
                str(actor or "primary"),
                str(art.get("name") or path or "inline-edit.diff"),
                type_value=str(art.get("type") or "file"),
                body=new_content,
                meta=meta,
                step_id=int(art.get("step_id") or 0),
                attempt=max(1, int(art.get("attempt") or 1)),
                mime_type=str(art.get("mime_type") or ""),
                byte_size=new_bytes,
                sha256=new_sha,
            )
            if isinstance(added, dict):
                new_art_id = int(added.get("id") or 0)
                art_updated = True
        except Exception:
            art_updated = False
    elif callable(add_fn) and path and new_content:
        with contextlib.suppress(Exception):
            added = add_fn(
                conn,
                scope_for_root,
                str(actor or "primary"),
                path,
                type_value="file",
                body=new_content,
                meta={"inline_edit": True, "inline_edit_path": path, "inline_edit_edits": applied, "inline_edited_by": str(viewer or actor)},
                byte_size=new_bytes,
                sha256=new_sha,
            )
            if isinstance(added, dict):
                new_art_id = int(added.get("id") or 0)
                art_updated = True
    if not file_written and not art_updated:
        return _auth._error_payload("unavailable", "inline edit could not be persisted", response=response)
    return {
        "ok": True,
        "action": "artifact_inline_edit",
        "artifact_id": new_art_id or artifact_id,
        "previous_artifact_id": int(art.get("id") or 0) if art is not None else 0,
        "path": path,
        "line": int(applied[-1].get("line") or 0) if applied else 0,
        "applied": len(applied),
        "applied_edits": applied,
        "landed": bool(file_written or art_updated),
        "file_written": bool(file_written),
        "artifact_updated": bool(art_updated),
        "bytes": new_bytes,
        "sha256": new_sha,
        "scope_id": art_scope or scope_for_root,
    }


def _handle_outbox_action(
    conn: Any,
    bus_mod: Any,
    root_id: str,
    target_scope: str,
    actor: str,
    action: str,
    payload: Mapping[str, Any],
    project_root: str,
) -> dict[str, Any]:
    if action == "outbox_list":
        fn = getattr(bus_mod, "outbox_cards", None) or getattr(bus_mod, "outbox_list", None)
        if not callable(fn):
            return {"ok": False, "error": "outbox is unavailable in this bus module", "error_code": "unavailable"}
        cards = fn(conn, target_scope or root_id, project_root=project_root, include_resolved=bool(payload.get("include_resolved")))
        return {"ok": True, "action": action, "cards": cards, "count": len(cards), "outbox_dir": ".swarm/outbox/"}
    if action == "outbox_batch_approve":
        fn = getattr(bus_mod, "outbox_batch_approve", None)
        if not callable(fn):
            return {"ok": False, "error": "outbox approval is unavailable in this bus module", "error_code": "unavailable"}
        raw_ids = payload.get("card_ids")
        if raw_ids is None:
            raw_ids = payload.get("ids")
        if raw_ids is None:
            raw_ids = payload.get("cards")
        if raw_ids is None and payload.get("all"):
            raw_ids = ["all"]
        overrides = payload.get("overrides")
        if overrides is None:
            overrides = payload.get("edits")
        if overrides is None and isinstance(payload.get("cards"), dict):
            overrides = payload["cards"]
        execute = payload.get("execute")
        if execute is None:
            execute = payload.get("approve_and_execute", True)
        reason = str(payload.get("reason") or payload.get("body") or "Approved & executed from Visual Outbox")
        res = fn(
            conn,
            target_scope or root_id,
            raw_ids,
            project_root=project_root,
            actor_session=actor,
            reason=reason,
            execute=bool(execute),
            overrides=overrides,
        )
        return {**(res if isinstance(res, dict) else {"ok": False, "error": "outbox approval failed"}), "action": action}
    if action == "outbox_batch_reject":
        fn = getattr(bus_mod, "outbox_batch_reject", None)
        if not callable(fn):
            return {"ok": False, "error": "outbox rejection is unavailable in this bus module", "error_code": "unavailable"}
        raw_ids = payload.get("card_ids")
        if raw_ids is None:
            raw_ids = payload.get("ids")
        if raw_ids is None and payload.get("all"):
            raw_ids = ["all"]
        res = fn(
            conn,
            target_scope or root_id,
            raw_ids,
            project_root=project_root,
            actor_session=actor,
            reason=str(payload.get("reason") or payload.get("body") or "Rejected from Visual Outbox"),
        )
        return {**(res if isinstance(res, dict) else {"ok": False, "error": "outbox rejection failed"}), "action": action}
    if action == "outbox_stage":
        fn = getattr(bus_mod, "outbox_stage", None)
        if not callable(fn):
            return {"ok": False, "error": "outbox staging is unavailable in this bus module", "error_code": "unavailable"}
        args = payload.get("args")
        if args is None:
            args = payload.get("mutation") or {}
        res = fn(
            conn,
            target_scope or root_id,
            project_root=project_root,
            kind=str(payload.get("kind") or "api"),
            tool_name=str(payload.get("tool_name") or payload.get("tool") or ""),
            args=args,
            command=str(payload.get("command") or ""),
            plan_diff=str(payload.get("plan_diff") or payload.get("diff") or ""),
            reason=str(payload.get("reason") or payload.get("body") or ""),
            actor_session=actor,
            title=str(payload.get("title") or ""),
            compensation=payload.get("compensation") if isinstance(payload.get("compensation"), dict) else None,
        )
        return {**(res if isinstance(res, dict) else {"ok": False, "error": "outbox staging failed"}), "action": action}
    return {"ok": False, "error": f"unknown outbox action {action}", "error_code": "invalid_request"}


async def artifact_inline_edit(request: Request, response: Response = None) -> dict[str, Any]:
    """``POST /artifact/inline-edit`` — root-owner-authenticated Direct Inline Quick-Edit before landing."""
    origin_err = _auth._enforce_post_origin(request, response)
    if origin_err is not None:
        return origin_err
    board = _auth._board_state()
    body_in = await _auth._read_json_body(request)
    viewer = str(body_in.get("viewer") or "").strip()
    stored_session = str(body_in.get("stored_session") or "").strip()
    swarm_ref = str(body_in.get("swarm") or body_in.get("swarm_id") or body_in.get("root_swarm_id") or "").strip()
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
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=swarm_ref)
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "no_room", response=response)
    try:
        bus_mod = _auth._bus_module()
    except Exception as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response)
    try:
        conn = _auth._open_bus_rw_path(bus_path)
    except sqlite3.Error as exc:
        return _auth._error_payload("unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response)
    try:
        root_id = board.resolve_room(conn, swarm_ref, eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._refused_payload("forbidden", "no swarm room for this viewer", response=response, board=board)
        _, _, root_owner_aliases = _auth._effective_root_owner(conn, board, root_id)
        if not _auth._viewer_is_authorized_root_owner(conn, root_id, eff_viewer, aliases, root_owner_aliases):
            return _auth._refused_payload(
                "forbidden",
                "only the root room's primary owner_session may inline-edit artifacts",
                response=response,
                board=board,
            )
        actor = next((a for a in aliases if a in root_owner_aliases), eff_viewer)
        req_scope = str(body_in.get("scope_id") or "").strip()
        target_scope = str(root_id)
        if req_scope and req_scope.lower() != "all":
            sc_row = conn.execute(
                "SELECT scope_id FROM scopes WHERE scope_id=? AND root_swarm_id=?",
                (req_scope, root_id),
            ).fetchone()
            if sc_row is None:
                return _auth._error_payload(
                    "scope_not_found",
                    f"scope {req_scope!r} does not belong to this swarm",
                    response=response,
                )
            target_scope = str(sc_row[0])
        res = _handle_inline_edit_payload(
            conn, bus_mod, str(root_id), target_scope, str(actor), eff_viewer, dict(body_in), response
        )
        if not (isinstance(res, dict) and res.get("ok")):
            return res if isinstance(res, dict) else _auth._error_payload("internal", "inline edit failed", response=response)
        _auth._signal_board_event()
        _auth._audit(
            {
                "action": "artifact_inline_edit",
                "room": root_id,
                "scope_id": res.get("scope_id") or target_scope,
                "path": res.get("path") or "",
                "artifact_id": res.get("artifact_id") or 0,
                "applied": res.get("applied") or 0,
                "viewer": eff_viewer,
            }
        )
        return {**res, "swarm": root_id, "room": root_id, "viewer": eff_viewer}
    except Exception as exc:
        return _auth._error_payload(
            "internal", f"inline edit failed: {_auth._redact_error_text(exc)}", response=response
        )
    finally:
        _auth._close_quietly(conn)


async def plugin_config_post(request: Request, response: Response = None) -> dict[str, Any]:
    """``POST /plugin-config`` — set or reset runtime plugin config overrides (owner-only, CSRF-checked)."""
    origin_err = _auth._enforce_post_origin(request, response)
    if origin_err is not None:
        return origin_err
    try:
        body_in = await request.json()
    except Exception:
        return _auth._error_payload("invalid_request", "JSON body is required", response=response)
    if not isinstance(body_in, dict):
        return _auth._error_payload("invalid_request", "JSON object body is required", response=response)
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
    has_authorized_owner = False
    if bus_path is not None and bus_path.exists():
        conn = None
        try:
            conn = _auth._open_ro(bus_path)
            board = _auth._board_state()
            req_swarm = str(body_in.get("swarm") or "").strip()
            root_id = board.resolve_room(conn, req_swarm, eff_viewer, viewer_aliases=aliases)
            if root_id:
                _, _, root_owner_aliases = _auth._effective_root_owner(conn, board, root_id)
                if not _auth._viewer_is_authorized_root_owner(conn, root_id, eff_viewer, aliases, root_owner_aliases):
                    return _auth._refused_payload(
                        "forbidden",
                        "only the root room's primary owner_session may modify plugin config",
                        response=response,
                    )
                has_authorized_owner = True
            elif req_swarm:
                return _auth._refused_payload(
                    "forbidden",
                    "only the root room's primary owner_session may modify plugin config",
                    response=response,
                )
        finally:
            _auth._close_quietly(conn)
    if not has_authorized_owner:
        # Admit local Desktop Settings with no open room, but reject subagent/worker sessions.
        is_worker_sess = bool(
            re.match(r"^20\d{6}_", str(eff_viewer or ""))
            and str(body_in.get("stored_session") or "") != str(eff_viewer or "")
        )
        host_sess = _auth._session_from_host_state(request) if request is not None else ""
        if is_worker_sess or (not host_sess and str(eff_viewer or "").strip().lower() not in ("", "primary", "owner", "user", "human")):
            if str(body_in.get("stored_session") or "").strip() == "" and not re.match(r"^local-", str(eff_viewer or "")):
                return _auth._refused_payload(
                    "forbidden",
                    "only the root room's primary owner_session may modify plugin config",
                    response=response,
                )

    cfg_mod = _hooks_submodule("config")
    if cfg_mod is None:
        return _auth._error_payload("unavailable", "runtime config module is unavailable", response=response)
    op = str(body_in.get("op") or "set").strip().lower()
    if op == "reset":
        reset_fn = getattr(cfg_mod, "reset_runtime_config_override", None)
        if not callable(reset_fn):
            return _auth._error_payload("unavailable", "reset_runtime_config_override is unavailable", response=response)
        key = body_in.get("key")
        res = reset_fn(str(key).strip() if key else None)
    elif op == "set":
        set_fn = getattr(cfg_mod, "set_runtime_config_override", None)
        if not callable(set_fn):
            return _auth._error_payload("unavailable", "set_runtime_config_override is unavailable", response=response)
        updates = body_in.get("updates")
        if isinstance(updates, dict) and updates:
            # Atomic pre-validation: reject invalid keys/choices before mutating any key.
            pcfg = _dashboard_policies_config()
            valid_choices = getattr(pcfg, "CONFIG_CHOICES", {}) if pcfg is not None else {}
            valid_defaults = getattr(pcfg, "CONFIG_DEFAULTS", {}) if pcfg is not None else {}
            staged: list[tuple[str, Any]] = []
            for raw_k, val in updates.items():
                k = str(raw_k).strip()
                if not k or (valid_defaults and k not in valid_defaults):
                    return _auth._error_payload(
                        "invalid_request",
                        f"unknown plugin config key {k!r}",
                        response=response,
                    )
                if k in valid_choices and val not in valid_choices[k]:
                    return _auth._error_payload(
                        "invalid_request",
                        f"invalid value {val!r} for {k!r}; expected one of {list(valid_choices[k])}",
                        response=response,
                    )
                staged.append((k, val))
            snap_fn_pre = getattr(cfg_mod, "get_runtime_config_snapshot", None)
            prev_overrides = dict((snap_fn_pre() or {}).get("overrides") or {}) if callable(snap_fn_pre) else {}
            reset_fn_rb = getattr(cfg_mod, "reset_runtime_config_override", None)
            applied: dict[str, Any] = {}
            for k, val in staged:
                r_one = set_fn(k, val)
                if isinstance(r_one, dict) and not r_one.get("ok", True):
                    # Roll back previously applied keys in this batch.
                    for prev_k in applied:
                        if prev_k in prev_overrides:
                            set_fn(prev_k, prev_overrides[prev_k])
                        elif callable(reset_fn_rb):
                            reset_fn_rb(prev_k)
                    return _auth._error_payload(
                        str(r_one.get("error_code") or "invalid_request"),
                        str(r_one.get("error") or f"invalid config key {k!r}"),
                        response=response,
                    )
                applied[k] = val
            res = {"ok": True, "applied": applied}
        else:
            key = str(body_in.get("key") or "").strip()
            if not key or "value" not in body_in:
                return _auth._error_payload("invalid_request", "key and value (or updates dict) are required", response=response)
            res = set_fn(key, body_in.get("value"))
    else:
        return _auth._error_payload("invalid_request", "op must be 'set' or 'reset'", response=response)
    if not isinstance(res, dict) or not res.get("ok", True):
        return _auth._error_payload(
            str((res or {}).get("error_code") or "invalid_request"),
            str((res or {}).get("error") or "plugin config update failed"),
            response=response,
        )
    snap_fn = getattr(cfg_mod, "get_runtime_config_snapshot", None)
    snap = snap_fn() if callable(snap_fn) else {}
    _auth._signal_board_event()
    try:
        eh, _ = _auth._event_hub(_auth._board_state())
        pub = getattr(eh, "publish", None) if eh is not None else None
        if callable(pub):
            pub("plugin.hermes-swarm.settings.changed", payload={"op": op, "key": body_in.get("key")})
    except Exception:
        pass
    _auth._audit({"action": f"plugin_config_{op}", "viewer": eff_viewer, "key": body_in.get("key")})
    return {
        "ok": True,
        "op": op,
        **(snap if isinstance(snap, dict) else {}),
    }

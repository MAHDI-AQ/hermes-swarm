"""Dashboard API for the swarm board, mounted at ``/api/plugins/<name>``.

Thin router facade assembling the modular dashboard implementation:
``auth``, ``attachments``, ``routes_read``, ``ws_transport``, ``sse_shim``,
and ``routes_write``. Supports package import, test-kit subpackage loading,
and standalone ``spec_from_file_location`` loading while propagating runtime
monkeypatches across all submodules.
"""

from __future__ import annotations

import asyncio  # noqa: F401
import base64  # noqa: F401
import collections  # noqa: F401
import hashlib  # noqa: F401
import hmac  # noqa: F401
import importlib
import importlib.util  # noqa: F401
import inspect  # noqa: F401
import json  # noqa: F401
import logging  # noqa: F401
import os  # noqa: F401
import re  # noqa: F401
import sqlite3  # noqa: F401
import sys
import time  # noqa: F401
import types
import urllib.parse  # noqa: F401
from pathlib import Path
from typing import Any

_DASHBOARD_DIR = str(Path(__file__).resolve().parent)
if __package__ and __package__ in sys.modules:
    _SIBLING_PKG = __package__
else:
    _SIBLING_PKG = "_hermes_swarm_dashboard"
    _ns = sys.modules.get(_SIBLING_PKG)
    if _ns is None:
        _ns = types.ModuleType(_SIBLING_PKG)
        _ns.__path__ = [_DASHBOARD_DIR]
        _ns.__package__ = _SIBLING_PKG
        sys.modules[_SIBLING_PKG] = _ns
    elif _DASHBOARD_DIR not in getattr(_ns, "__path__", ()):
        _ns.__path__ = [_DASHBOARD_DIR, *list(getattr(_ns, "__path__", ()))]

_auth = importlib.import_module(f"{_SIBLING_PKG}.auth")
_attachments = importlib.import_module(f"{_SIBLING_PKG}.attachments")
_routes_read = importlib.import_module(f"{_SIBLING_PKG}.routes_read")
_ws_transport = importlib.import_module(f"{_SIBLING_PKG}.ws_transport")
_sse_shim = importlib.import_module(f"{_SIBLING_PKG}.sse_shim")
_routes_write = importlib.import_module(f"{_SIBLING_PKG}.routes_write")

_SUBMODULES: tuple[types.ModuleType, ...] = (
    _auth,
    _attachments,
    _routes_read,
    _ws_transport,
    _sse_shim,
    _routes_write,
)

_EXPORTS: dict[types.ModuleType, tuple[str, ...]] = {
    _auth: (
        "_fastapi", "logger", "APIRouter", "Request", "Response", "WebSocket", "WebSocketDisconnect",
        "DATA_DIRNAME", "AUDIT_FILENAME", "SSE_RETRY_MS", "SSE_TICK_S", "WS_ACTIVE_TICK_S",
        "WS_IDLE_TICK_S", "SSE_PING_S", "WS_COALESCE_S", "WS_HEARTBEAT_S", "WS_CATCHUP_S",
        "SAY_KINDS", "_SAY_LEGACY_KIND_MAP", "SAY_MAX_CHARS", "SAY_PER_MINUTE", "_VIEWER_MAX_CHARS",
        "_ARTIFACT_MAX_IMAGE_BYTES", "_ARTIFACT_MAX_TEXT_BYTES", "_SHA256_RE", "_BLOB_URI_RE",
        "_OWNER_SESSION_ALIASES", "_GENERIC_VIEWER_ALIASES",
        "_PLUGIN_PARENT_DIR", "_BOARD_STATE_TARGET", "_LOOP_DRIVER_TARGET",
        "_path_utils_module", "_data_dir", "_bus_db", "_state_db", "_board_state", "_bus_module", "_loop_driver",
        "_open_ro", "_configured_default_bus_db", "_is_explicit_db_override", "_resolve_viewer_db",
        "_open_bus", "_open_state", "_open_bus_rw_path", "_open_bus_rw",
        "_header_value", "_authenticated_session", "_query_param",
        "_check_viewer_token", "_verify_viewer_token",
        "_legacy_same_root_member", "_lineage_status", "_same_lineage_owner",
        "_resolve_viewer_identity", "_resolve_viewer", "_resolve_viewer_and_aliases",
        "_parse_json_field", "_event_hub", "_live_stream_for_member",
        "_audit", "_SAY_SEEN", "_rate_ok",
        "_viewer_is_authorized_root_owner", "_effective_root_owner",
    ),
    _attachments: (
        "_detect_image_mime", "_blob_vault_roots", "_resolve_confined_blob",
        "_format_attachment_payload", "_read_confined_blob_response",
        "_artifact_by_id_for_conn", "_sha256_belongs_to_room",
        "artifact", "attachment", "_resolve_say_attachments",
    ),
    _routes_read: (
        "_state_table_columns", "_empty_totals", "_add_totals", "_telemetry_for_conn",
        "telemetry", "state", "brief", "audit_verify_endpoint", "replay_endpoint",
        "flamegraph_endpoint", "_TRANSCRIPT_FIELDS", "_transcript_for_conn", "transcript", "swarms",
        "swarms_detail", "outbox", "room_settings", "plugin_config_get",
    ),
    _ws_transport: (
        "_LANE_STREAM_EVENTS", "_WS_IGNORED_HUB_EVENTS",
        "_hub_event_matches_viewer", "_stat_sig", "_read_pragma_data_version",
        "_lightweight_rev_sig", "_hub_resubscribe", "_ws_origin_allowed",
        "_tele_signature", "_extract_patch_data", "_ws_compute_bundle",
        "_ws_reader", "ws_events",
    ),
    _sse_shim: (
        "_sse_poll_snapshot", "_json_failure", "_room_refusal", "events",
    ),
    _routes_write: (
        "_write_say", "say", "campaign_control", "approvals_resolve", "fork_endpoint",
        "swarms_pin", "artifact_inline_edit", "plugin_config_post",
    ),
}

for _src_mod, _names in _EXPORTS.items():
    for _sym in _names:
        globals()[_sym] = getattr(_src_mod, _sym)

router = _auth.APIRouter()
# Safe read routes answer HEAD as well as GET: FastAPI does not add HEAD to a GET APIRoute, so a
# client health-probing with HEAD used to see the typed 405 while GET succeeded. Streaming
# (/events) and blob (/artifact, /attachment) routes stay GET-only; OPTIONS stays a typed 405.
# /events declares the real Request (host state + X-Swarm-Viewer-Token are injected) and answers
# an auth/room refusal as the same typed {ok:false,error_code,http_status} JSON envelope the
# JSON read routes use, never an untyped 200.
_READ_METHODS = ["GET", "HEAD"]
router.api_route("/telemetry", methods=_READ_METHODS)(_routes_read.telemetry)
router.api_route("/state", methods=_READ_METHODS)(_routes_read.state)
router.get("/events")(_sse_shim.events)
router.websocket("/ws")(_ws_transport.ws_events)
router.get("/artifact")(_attachments.artifact)
router.get("/attachment")(_attachments.attachment)
router.post("/say")(_routes_write.say)
router.api_route("/brief", methods=_READ_METHODS)(_routes_read.brief)
router.post("/campaign/control")(_routes_write.campaign_control)
router.api_route("/audit/verify", methods=_READ_METHODS)(_routes_read.audit_verify_endpoint)
router.post("/approvals/resolve")(_routes_write.approvals_resolve)
def _normalize_flamegraph_payload(res: Any) -> Any:
    """Guarantee structured hierarchical span fields (title, parent_id, start_ms, duration_ms, tokens)."""
    if not isinstance(res, dict) or not res.get("ok"):
        return res
    raw_spans = res.get("spans")
    if not isinstance(raw_spans, list):
        return res
    norm_spans: list[Any] = []
    for sp in raw_spans:
        if not isinstance(sp, dict):
            norm_spans.append(sp)
            continue
        dur_raw = sp.get("duration_ms")
        if dur_raw is None:
            dur_raw = sp.get("dur_ms")
        try:
            dur_int = max(0, int(round(float(dur_raw or 0))))
        except (TypeError, ValueError):
            dur_int = 0
        try:
            start_int = max(0, int(round(float(sp.get("start_ms") or 0))))
        except (TypeError, ValueError):
            start_int = 0
        try:
            tok_int = max(0, int(sp.get("tokens") or 0))
        except (TypeError, ValueError):
            tok_int = 0
        norm_spans.append(
            {
                **sp,
                "title": str(sp.get("title") or sp.get("name") or sp.get("span_id") or "span"),
                "parent_id": str(sp["parent_id"]) if sp.get("parent_id") else None,
                "start_ms": start_int,
                "dur_ms": dur_int,
                "duration_ms": dur_int,
                "tokens": tok_int,
            }
        )
    return {**res, "spans": norm_spans}


def _normalize_fork_payload(res: Any) -> Any:
    """Guarantee consistent ``forked_scope_id`` and ``fork_scope_id`` alias on successful ``/fork``."""
    if not isinstance(res, dict) or not res.get("ok"):
        return res
    fid = str(res.get("forked_scope_id") or res.get("fork_scope_id") or res.get("scope_id") or "").strip()
    if not fid:
        return res
    return {**res, "forked_scope_id": fid, "fork_scope_id": fid}


def flamegraph_endpoint(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Router wrapper guaranteeing canonical hierarchical flamegraph span fields."""
    res = _routes_read.flamegraph_endpoint(
        viewer=viewer,
        swarm=swarm,
        scope_id=scope_id,
        stored_session=stored_session,
        request=request,
        response=response,
    )
    return _normalize_flamegraph_payload(res)


async def fork_endpoint(request: Request, response: Response = None) -> dict[str, Any]:
    """Router wrapper guaranteeing ``forked_scope_id`` and ``fork_scope_id`` alias parity."""
    res = await _routes_write.fork_endpoint(request, response=response)
    return _normalize_fork_payload(res)


router.api_route("/replay", methods=_READ_METHODS)(_routes_read.replay_endpoint)
router.post("/fork")(fork_endpoint)
router.api_route("/flamegraph", methods=_READ_METHODS)(flamegraph_endpoint)
router.api_route("/transcript", methods=_READ_METHODS)(_routes_read.transcript)
# Wave 2.1: cross-session history (Past Swarms). Read-only, owner-scoped; additive to API v3.
router.api_route("/swarms", methods=_READ_METHODS)(_routes_read.swarms)
router.api_route("/swarms/detail", methods=_READ_METHODS)(_routes_read.swarms_detail)
# Pin/unpin is catalog metadata only: owner-scoped, audited, never touches an archived board.
router.post("/swarms/pin")(_routes_write.swarms_pin)
# Read-only Visual Outbox listing and resolved interaction mode settings for the Desktop Cockpit.
router.api_route("/outbox", methods=_READ_METHODS)(_routes_read.outbox)
router.api_route("/room-settings", methods=_READ_METHODS)(_routes_read.room_settings)
router.api_route("/plugin-config", methods=_READ_METHODS)(_routes_read.plugin_config_get)
router.post("/plugin-config")(_routes_write.plugin_config_post)
# Wave 29.5 (28.20): the standalone inline quick-edit route was implemented in routes_write
# but never mounted; mount it on the gateway router (owner-authenticated, typed refusals).
router.post("/artifact/inline-edit")(_routes_write.artifact_inline_edit)

_UI_LANDING_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hermes Swarm Cockpit</title>
<style>
  body{font-family:system-ui,-apple-system,sans-serif;max-width:42rem;margin:3rem auto;padding:0 1.25rem;line-height:1.5;color:#1f2937;background:#f9fafb}
  main{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:1.5rem 1.75rem}
  h1{margin:0 0 .5rem;font-size:1.35rem}
  p{margin:.5rem 0}
  code{background:#f3f4f6;padding:.15rem .35rem;border-radius:4px;font-size:.92em}
  ul{margin:.75rem 0 0;padding-left:1.25rem}
  li{margin:.3rem 0}
</style>
</head>
<body>
<main>
  <h1>Hermes Swarm Cockpit</h1>
  <p>The Hermes Swarm API is active. Open the <strong>Swarm</strong> sidecar panel inside Hermes Desktop for the live board, timeline, and artifact viewer.</p>
  <ul>
    <li>Board state JSON: <code>/api/plugins/hermes-swarm/state</code></li>
    <li>Live event stream: <code>/api/plugins/hermes-swarm/events</code></li>
    <li>CLI status: <code>hermes swarm status</code></li>
  </ul>
</main>
</body>
</html>
"""


def ui_landing() -> Response:
    """Lightweight landing page for ``hermes swarm open-ui`` (static HTML, zero external deps)."""
    return Response(
        content=_UI_LANDING_HTML,
        status_code=200,
        media_type="text/html; charset=utf-8",
        headers={
            "cache-control": "no-store",
            "x-content-type-options": "nosniff",
            "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'",
        },
    )


router.api_route("/ui", methods=_READ_METHODS)(ui_landing)

# --- unmatched-route envelope -------------------------------------------------------------
# FastAPI/Starlette answer a wrong method with 405 {"detail": "Method Not Allowed"} and an
# unknown path with 404 {"detail": "Not Found"}: neither carries ok/error_code, so a client
# keyed on the plugin's single error shape cannot tell them apart. This catch-all is
# registered LAST, so it only runs when no real route matched; it re-classifies the request
# against the real route table to answer 405 (path exists, method does not) vs 404.
_REAL_ROUTES: tuple[Any, ...] = tuple(router.routes)
_ALL_HTTP_METHODS: tuple[str, ...] = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")


def _known_route_methods(path: str) -> set[str] | None:
    """Allowed methods for the route template matching ``path`` (mount-prefix tolerant)."""
    raw = str(path or "")
    if not raw:
        return None
    candidates = [raw]
    parts = raw.strip("/").split("/")
    candidates.extend("/" + "/".join(parts[idx:]) for idx in range(1, len(parts)))
    for cand in candidates:
        if not cand:
            continue
        for route in _REAL_ROUTES:
            methods = getattr(route, "methods", None)
            rx = getattr(route, "path_regex", None)
            if not methods or rx is None:
                continue
            if rx.match(cand):
                return {str(m).upper() for m in methods}
    return None


async def api_unmatched(request: Request) -> Response:
    """Typed 405/404 envelope for requests no real route accepted."""
    scope_path = str(request.scope.get("path") or "")
    url_path = str(getattr(request.url, "path", "") or "")
    allowed = _known_route_methods(scope_path) or _known_route_methods(url_path)
    if allowed:
        allow_list = sorted(allowed)
        return Response(
            content=json.dumps(
                {
                    "ok": False,
                    "error": f"method {request.method} is not allowed on {url_path or scope_path}",
                    "error_code": "method_not_allowed",
                    "http_status": 405,
                    "allowed_methods": allow_list,
                }
            ),
            status_code=405,
            media_type="application/json",
            headers={"allow": ", ".join(allow_list)},
        )
    return Response(
        content=json.dumps(
            {
                "ok": False,
                "error": f"no route for {request.method} {url_path or scope_path}",
                "error_code": "not_found",
                "http_status": 404,
            }
        ),
        status_code=404,
        media_type="application/json",
    )


router.api_route("/{unmatched_path:path}", methods=list(_ALL_HTTP_METHODS), include_in_schema=False)(api_unmatched)


class _FacadeModule(types.ModuleType):
    def __setattr__(self, name: str, value: Any) -> None:
        types.ModuleType.__setattr__(self, name, value)
        try:
            subs = types.ModuleType.__getattribute__(self, "_FACADE_SUBMODULES")
        except AttributeError:
            return
        for mod in subs:
            if name in mod.__dict__:
                setattr(mod, name, value)

    def __delattr__(self, name: str) -> None:
        types.ModuleType.__delattr__(self, name)
        try:
            subs = types.ModuleType.__getattribute__(self, "_FACADE_SUBMODULES")
        except AttributeError:
            return
        for mod in subs:
            if name in mod.__dict__:
                delattr(mod, name)


_mod = sys.modules.get(__name__)
if _mod is not None:
    _mod._FACADE_SUBMODULES = _SUBMODULES
    _mod.__class__ = _FacadeModule

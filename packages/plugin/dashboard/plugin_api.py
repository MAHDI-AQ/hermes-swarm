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
        "flamegraph_endpoint", "_TRANSCRIPT_FIELDS", "_transcript_for_conn", "transcript",
    ),
    _ws_transport: (
        "_LANE_STREAM_EVENTS", "_WS_IGNORED_HUB_EVENTS",
        "_hub_event_matches_viewer", "_stat_sig", "_read_pragma_data_version",
        "_lightweight_rev_sig", "_hub_resubscribe", "_ws_origin_allowed",
        "_tele_signature", "_extract_patch_data", "_ws_compute_bundle",
        "_ws_reader", "ws_events",
    ),
    _sse_shim: (
        "_sse_poll_snapshot", "events",
    ),
    _routes_write: (
        "_write_say", "say", "campaign_control", "approvals_resolve", "fork_endpoint",
    ),
}

for _src_mod, _names in _EXPORTS.items():
    for _sym in _names:
        globals()[_sym] = getattr(_src_mod, _sym)

router = _auth.APIRouter()
router.get("/telemetry")(_routes_read.telemetry)
router.get("/state")(_routes_read.state)
router.get("/events")(_sse_shim.events)
router.websocket("/ws")(_ws_transport.ws_events)
router.get("/artifact")(_attachments.artifact)
router.get("/attachment")(_attachments.attachment)
router.post("/say")(_routes_write.say)
router.get("/brief")(_routes_read.brief)
router.post("/campaign/control")(_routes_write.campaign_control)
router.get("/audit/verify")(_routes_read.audit_verify_endpoint)
router.post("/approvals/resolve")(_routes_write.approvals_resolve)
router.get("/replay")(_routes_read.replay_endpoint)
router.post("/fork")(_routes_write.fork_endpoint)
router.get("/flamegraph")(_routes_read.flamegraph_endpoint)
router.get("/transcript")(_routes_read.transcript)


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

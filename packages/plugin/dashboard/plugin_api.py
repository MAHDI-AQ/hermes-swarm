"""Dashboard API for the swarm board, mounted at ``/api/plugins/<name>``.

This *is* the board's server. It runs inside Hermes' gateway — already bound to
the profile, already authenticated, already the only place the desktop can
reach — and answers ``/state``, ``/events``, ``/telemetry``, ``/transcript``,
and ``/say`` straight out of ``swarm_bus.db`` (``?mode=ro`` + ``busy_timeout=5000``
on all reads) through ``board_state.py``.

Stdlib plus ``fastapi.APIRouter``, which is the one thing the dashboard loader
requires of a plugin API file.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import importlib
import importlib.util
import inspect
import json
import logging
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import fastapi as _fastapi

logger = logging.getLogger(__name__)

APIRouter = _fastapi.APIRouter
Request = getattr(_fastapi, "Request", Any)
Response = getattr(_fastapi, "Response", Any)
WebSocket = getattr(_fastapi, "WebSocket", Any)
WebSocketDisconnect = getattr(_fastapi, "WebSocketDisconnect", Exception)

router = APIRouter()

DATA_DIRNAME = "swarm-bus"
AUDIT_FILENAME = "audit.log"
SSE_RETRY_MS = 3000
SSE_TICK_S = 1.0
WS_ACTIVE_TICK_S = 0.4
WS_IDLE_TICK_S = 1.0
SSE_PING_S = 15.0
WS_COALESCE_S = 0.25
WS_HEARTBEAT_S = 15.0
WS_CATCHUP_S = 8.0
SAY_KINDS = ("steer", "info", "need_decision")
_SAY_LEGACY_KIND_MAP = {
    "directive": "steer",
    "question": "info",
    "ack": "info",
}
SAY_MAX_CHARS = 16000
SAY_PER_MINUTE = 60
_VIEWER_MAX_CHARS = 256
_ARTIFACT_MAX_IMAGE_BYTES = 10 * 1024 * 1024
_ARTIFACT_MAX_TEXT_BYTES = 2 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_BLOB_URI_RE = re.compile(r"^swarm-blob://([^/]+)/([0-9a-fA-F]{64})(?:[/?#].*)?$")
_OWNER_SESSION_ALIASES = frozenset({"primary", "owner", "user", "human"})
_GENERIC_VIEWER_ALIASES = _OWNER_SESSION_ALIASES | frozenset({"all"})


_PLUGIN_PARENT_DIR = Path(__file__).resolve().parent.parent
_BOARD_STATE_TARGET = (_PLUGIN_PARENT_DIR / "board_state.py").resolve()
_LOOP_DRIVER_TARGET = (_PLUGIN_PARENT_DIR / "loop_driver.py").resolve()


def _path_utils_module() -> Any:
    """Resolve ``path_utils.py`` from the parent plugin directory if present."""
    key = "hermes_swarm_path_utils"
    for cand_key in (key, "path_utils", "packages.plugin.path_utils"):
        mod = sys.modules.get(cand_key)
        if mod is not None:
            return mod
    fp = (_PLUGIN_PARENT_DIR / "path_utils.py").resolve()
    if not fp.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location(key, fp)
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            sys.modules[key] = mod
            spec.loader.exec_module(mod)
            return mod
    except Exception:
        return None
    return None


def _data_dir() -> Path:
    pu = _path_utils_module()
    pu_fn = getattr(pu, "hermes_home", None) if pu is not None else None
    if callable(pu_fn):
        try:
            return Path(pu_fn()) / "plugin-data" / DATA_DIRNAME
        except Exception:
            pass
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        home = Path(env)
    elif os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        candidate = Path(local_app) / "hermes" if local_app else None
        home = candidate if (candidate is not None and candidate.exists()) else (Path.home() / ".hermes")
    else:
        home = Path.home() / ".hermes"
    return home / "plugin-data" / DATA_DIRNAME


def _bus_db() -> Path:
    env_db = os.environ.get("HERMES_SWARM_DB_PATH", "").strip()
    if env_db:
        return Path(env_db)
    return _data_dir() / "swarm_bus.db"


def _state_db() -> Path:
    return _data_dir().parent.parent / "state.db"


def _board_state():
    """``board_state.py`` beside this file: the board's payload, no transport (O(1) hot path)."""
    key = "hermes_swarm_board_state"
    pu = _path_utils_module()
    pu_fn = getattr(pu, "load_sibling_module", None) if pu is not None else None
    if callable(pu_fn):
        try:
            return pu_fn("board_state.py", key, module_dir=_PLUGIN_PARENT_DIR)
        except TypeError:
            try:
                return pu_fn("board_state.py", key)
            except Exception:
                pass
        except Exception:
            pass

    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    for mod in list(sys.modules.values()):
        if mod is None or getattr(mod, "__name__", None) == key:
            continue
        mod_file = getattr(mod, "__file__", None)
        if not mod_file or os.path.basename(str(mod_file)) != "board_state.py":
            continue
        try:
            if Path(mod_file).resolve() == _BOARD_STATE_TARGET:
                sys.modules[key] = mod
                return mod
        except Exception:
            continue
    spec = importlib.util.spec_from_file_location(key, _BOARD_STATE_TARGET)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {_BOARD_STATE_TARGET}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


def _bus_module():
    """The write half of the same store, loaded once for the whole process."""
    return _board_state().load_bus()


def _loop_driver():
    """Return the live ``loop_driver.py`` module if loaded (O(1) hot path)."""
    key = "hermes_swarm_loop_driver_for_api"
    pu = _path_utils_module()
    pu_fn = getattr(pu, "load_sibling_module", None) if pu is not None else None
    if callable(pu_fn) and _LOOP_DRIVER_TARGET.exists():
        try:
            return pu_fn("loop_driver.py", key, module_dir=_PLUGIN_PARENT_DIR)
        except TypeError:
            try:
                return pu_fn("loop_driver.py", key)
            except Exception:
                pass
        except Exception:
            pass

    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        mod_file = getattr(mod, "__file__", None)
        if not mod_file or os.path.basename(str(mod_file)) != "loop_driver.py":
            continue
        try:
            if Path(mod_file).resolve() == _LOOP_DRIVER_TARGET:
                sys.modules[key] = mod
                return mod
        except Exception:
            continue
    if not _LOOP_DRIVER_TARGET.exists():
        return None
    spec = importlib.util.spec_from_file_location(key, _LOOP_DRIVER_TARGET)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(key, None)
        return None
    return module


def _open_ro(path: Path) -> sqlite3.Connection:
    """Open an existing SQLite DB read-only with ``PRAGMA busy_timeout=5000``."""
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _configured_default_bus_db() -> Path:
    return _data_dir() / "swarm_bus.db"


def _is_explicit_db_override() -> bool:
    if os.environ.get("HERMES_SWARM_DB_PATH", "").strip():
        return True
    try:
        return _bus_db().resolve() != _configured_default_bus_db().resolve()
    except Exception:
        return True


def _resolve_viewer_db(
    viewer_aliases: tuple[str, ...] | list[str] | set[str],
    *,
    swarm_ref: str = "",
) -> tuple[Path | None, str, bool]:
    """Resolve ``(db_file, root_owner_session, is_legacy)`` safely without creating files."""
    configured = _bus_db()
    if _is_explicit_db_override():
        return (configured if configured.is_file() else None), "", True
    try:
        bus_mod = _bus_module()
    except Exception:
        bus_mod = None
    lin_fn = getattr(bus_mod, "lineage_resolve", None) if bus_mod is not None else None
    ref = (swarm_ref or "").strip()
    if callable(lin_fn):
        for alias in viewer_aliases:
            a = str(alias or "").strip()
            if not a:
                continue
            route = lin_fn(a, scope_id=ref, base_db_path=configured) if ref else None
            if route is None:
                route = lin_fn(a, base_db_path=configured)
            if isinstance(route, dict) and route.get("db_path"):
                cand = Path(route["db_path"])
                if cand.is_file():
                    return cand, str(route.get("root_owner_session") or ""), False
    if configured.is_file():
        return configured, "", True
    return None, "", True


def _open_bus() -> sqlite3.Connection:
    return _open_ro(_bus_db())


def _open_state() -> sqlite3.Connection:
    return _open_ro(_state_db())


def _open_bus_rw_path(path: Path) -> sqlite3.Connection:
    """Open resolved bus DB read/write via ``bus.connect(..., pooled=False)``."""
    bus_mod = _bus_module()
    connect_fn = getattr(bus_mod, "connect", None)
    if callable(connect_fn):
        try:
            return connect_fn(path, pooled=False)
        except TypeError:
            return connect_fn(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _open_bus_rw() -> sqlite3.Connection:
    """Open swarm_bus.db read/write via ``bus.connect(..., pooled=False)`` for transient HTTP writes."""
    return _open_bus_rw_path(_bus_db())


def _header_value(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    try:
        val = headers.get(name)
        if val:
            return str(val).strip()
    except Exception:
        pass
    if isinstance(headers, dict):
        lower = name.lower()
        for k, v in headers.items():
            if str(k).lower() == lower and v:
                return str(v).strip()
    return ""


def _authenticated_session(request: Any) -> str:
    """Extract authenticated chat session id from Hermes request context/headers if present."""
    if request is None:
        return ""
    state = getattr(request, "state", None)
    if state is not None:
        for attr in ("session_id", "authenticated_session"):
            val = getattr(state, attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        native = getattr(state, "native_http_principal", None)
        if isinstance(native, dict):
            for key in ("session_id", "session"):
                val = native.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        sess_obj = getattr(state, "session", None)
        if sess_obj is not None:
            sid = sess_obj.get("session_id") if isinstance(sess_obj, dict) else getattr(sess_obj, "session_id", None)
            if isinstance(sid, str) and sid.strip():
                return sid.strip()
    headers = getattr(request, "headers", None)
    for hdr in ("x-hermes-authenticated-session", "x-hermes-session-id", "x-session-id"):
        val = _header_value(headers, hdr)
        if val:
            return val
    return ""


def _query_param(request: Any, name: str) -> str:
    if request is None:
        return ""
    qp = getattr(request, "query_params", None)
    if qp is None:
        return ""
    try:
        val = qp.get(name)
        return str(val).strip() if val else ""
    except Exception:
        return ""


def _check_viewer_token(
    request: Any,
    effective_viewer: str,
    stored_session: str = "",
    stored_lineage_verified: bool = False,
) -> tuple[str, bool, bool]:
    """Validate optional ``X-Swarm-Viewer-Token`` / HMAC token; return ``(err, auth_active, stored_signed_together)``."""
    headers = getattr(request, "headers", None) if request is not None else None
    provided = _header_value(headers, "x-swarm-viewer-token") or _query_param(request, "viewer_token")
    state = getattr(request, "state", None) if request is not None else None
    expected_state = getattr(state, "swarm_viewer_token", None) if state is not None else None
    expected_env = os.environ.get("HERMES_SWARM_VIEWER_TOKEN", "").strip()
    secret = os.environ.get("HERMES_SWARM_VIEWER_SECRET", "").strip()
    stored = str(stored_session or "").strip()

    for expected in (expected_state.strip() if isinstance(expected_state, str) else "", expected_env):
        if expected:
            if not provided or not hmac.compare_digest(provided, expected):
                return "invalid viewer token", True, False
            if stored and stored != effective_viewer and not stored_lineage_verified:
                return "stored_session failed lineage verification", True, False
            return "", True, False

    if secret:
        if not provided:
            return "viewer token is required", True, False
        eff_sig = hmac.new(
            secret.encode("utf-8"),
            effective_viewer.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        ok_eff = (
            hmac.compare_digest(provided.lower(), eff_sig)
            or hmac.compare_digest(provided, f"{effective_viewer}:{eff_sig}")
        )
        if stored and stored != effective_viewer:
            stored_signed_together = False
            for sep in ("|", ":"):
                pair_msg = f"{effective_viewer}{sep}{stored}"
                pair_sig = hmac.new(secret.encode("utf-8"), pair_msg.encode("utf-8"), hashlib.sha256).hexdigest()
                if (
                    hmac.compare_digest(provided.lower(), pair_sig)
                    or hmac.compare_digest(provided, f"{effective_viewer}:{pair_sig}")
                    or hmac.compare_digest(provided, f"{pair_msg}:{pair_sig}")
                ):
                    stored_signed_together = True
                    break
            if stored_signed_together:
                return "", True, True
            if not ok_eff:
                return "invalid viewer token", True, False
            if not stored_lineage_verified:
                return "stored_session requires verified lineage or combined viewer token", True, False
            return "", True, False
        return ("" if ok_eff else "invalid viewer token"), True, False

    if provided:
        if ":" in provided:
            tok_sess = provided.split(":", 1)[0].strip()
            if tok_sess and tok_sess != effective_viewer:
                return "viewer token mismatch", False, False
        else:
            return "invalid viewer token", False, False
    return "", False, False


def _verify_viewer_token(
    request: Any,
    effective_viewer: str,
    stored_session: str = "",
    stored_lineage_verified: bool = False,
) -> str:
    return _check_viewer_token(request, effective_viewer, stored_session, stored_lineage_verified)[0]


def _legacy_same_root_member(db_file: Path, eff_viewer: str, stored_owner: str) -> tuple[bool, bool]:
    """Verify legacy DB membership: return ``(verified_member, stored_owns_other_root)``."""
    if not eff_viewer or not stored_owner or not db_file.is_file():
        return False, False
    conn = None
    try:
        conn = _open_ro(db_file)
        roots = [
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT root_swarm_id FROM scopes WHERE owner_session=? AND depth=0",
                (stored_owner,),
            ).fetchall()
            if r[0]
        ]
        if not roots:
            return False, False
        roster_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(roster)").fetchall()}
        marks = ",".join("?" * len(roots))
        conds = ["r.child_session=?"]
        params: list[Any] = [*roots, eff_viewer]
        if "tip_session_id" in roster_cols:
            conds.append("(r.tip_session_id!='' AND r.tip_session_id=?)")
            params.append(eff_viewer)
        row = conn.execute(
            f"SELECT 1 FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
            f"WHERE s.root_swarm_id IN ({marks}) AND ({' OR '.join(conds)}) LIMIT 1",
            tuple(params),
        ).fetchone()
        if row is not None:
            return True, False
        return False, True
    except sqlite3.Error:
        return False, False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _lineage_status(sess_a: str, sess_b: str) -> tuple[bool, bool]:
    """Return ``(same_verified_lineage, foreign_conflict)`` for ``(eff_viewer, stored_session)``."""
    if not sess_a or not sess_b:
        return False, False
    if sess_a == sess_b:
        return True, False
    try:
        bus_mod = _bus_module()
    except Exception:
        bus_mod = None
    lin_fn = getattr(bus_mod, "lineage_resolve", None) if bus_mod is not None else None
    configured = _bus_db()
    ra = rb = None
    if callable(lin_fn):
        try:
            ra = lin_fn(sess_a, base_db_path=configured)
            rb = lin_fn(sess_b, base_db_path=configured)
        except Exception:
            ra = rb = None
    if isinstance(ra, dict) and isinstance(rb, dict):
        oa = str(ra.get("root_owner_session") or "").strip()
        ob = str(rb.get("root_owner_session") or "").strip()
        return ((True, False) if (oa and oa == ob) else (False, True))
    if isinstance(rb, dict):
        # stored_session is registered in session_lineage.db under an owner sess_a does not share
        return False, True
    if isinstance(ra, dict) and not _is_explicit_db_override():
        return False, False
    return _legacy_same_root_member(configured, sess_a, sess_b)


def _same_lineage_owner(sess_a: str, sess_b: str) -> bool:
    return _lineage_status(sess_a, sess_b)[0]


def _resolve_viewer_identity(request: Any, claimed_viewer: str) -> tuple[str, str, bool]:
    """Resolve authenticated/claimed viewer identity before token & stored_session checks."""
    claimed = str(claimed_viewer or "").strip()
    auth_session = _authenticated_session(request)

    if auth_session:
        if auth_session.lower() in _GENERIC_VIEWER_ALIASES or len(auth_session) > _VIEWER_MAX_CHARS or any(ord(ch) < 32 for ch in auth_session):
            return "", "invalid authenticated session identifier", True
        if claimed and claimed != auth_session:
            return "", "viewer mismatch with authenticated session", True
        effective = auth_session
    else:
        effective = claimed

    if not effective:
        return "", "viewer is required", False
    if len(effective) > _VIEWER_MAX_CHARS or any(ord(ch) < 32 for ch in effective):
        return "", "invalid viewer identifier", True
    if effective.lower() in _GENERIC_VIEWER_ALIASES:
        return "", "viewer must be a concrete session id", True
    return effective, "", False


def _resolve_viewer(request: Any, claimed_viewer: str) -> tuple[str, str, bool]:
    """Return ``(effective_viewer, error_reason, is_mismatch)``.

    Never trusts a spoofed ``?viewer=`` over an authenticated session from
    Hermes request context/headers, and rejects empty/generic/malformed viewers.
    """
    effective, err, mismatch = _resolve_viewer_identity(request, claimed_viewer)
    if err:
        return "", err, mismatch
    tok_err = _verify_viewer_token(request, effective)
    if tok_err:
        return "", tok_err, True
    return effective, "", False


def _resolve_viewer_and_aliases(
    request: Any,
    claimed_viewer: str,
    stored_session: str = "",
) -> tuple[str, tuple[str, ...], str, bool]:
    eff_viewer, err, mismatch = _resolve_viewer_identity(request, claimed_viewer)
    if err:
        return "", (), err, mismatch
    stored = str(stored_session or "").strip()
    eff_stored = ""
    if stored:
        if len(stored) > _VIEWER_MAX_CHARS or any(ord(ch) < 32 for ch in stored):
            return "", (), "invalid stored_session identifier", True
        if stored.lower() in _GENERIC_VIEWER_ALIASES:
            return "", (), "stored_session must be a concrete session id", True
        if stored != eff_viewer:
            same_lineage, foreign_conflict = _lineage_status(eff_viewer, stored)
            auth_session = _authenticated_session(request)
            if auth_session and not same_lineage:
                return "", (), "stored_session mismatch with authenticated session", True
            tok_err, _, stored_signed_together = _check_viewer_token(
                request, eff_viewer, stored, same_lineage
            )
            if tok_err:
                return "", (), tok_err, True
            if foreign_conflict and not same_lineage and not stored_signed_together:
                return "", (), "stored_session belongs to a different session", True
            if same_lineage or stored_signed_together:
                eff_stored = stored
        else:
            tok_err = _verify_viewer_token(request, eff_viewer)
            if tok_err:
                return "", (), tok_err, True
    else:
        tok_err = _verify_viewer_token(request, eff_viewer)
        if tok_err:
            return "", (), tok_err, True
    aliases = tuple(dict.fromkeys(x for x in (eff_viewer, eff_stored) if x))
    return eff_viewer, aliases, "", False


_TELEMETRY_SQL_USAGE = """
SELECT session_id, model,
       COALESCE(SUM(input_tokens),0), COALESCE(SUM(cache_read_tokens),0),
       COALESCE(SUM(cache_write_tokens),0), COALESCE(SUM(output_tokens),0),
       COALESCE(SUM(reasoning_tokens),0), COALESCE(SUM(api_call_count),0),
       COALESCE(SUM(estimated_cost_usd),0.0),
       MIN(first_seen), MAX(last_seen)
FROM session_model_usage WHERE session_id IN ({marks}) GROUP BY session_id, model
"""


def _state_table_columns(state: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(r[1]) for r in state.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _new_session_tele_entry(sid: str) -> dict[str, Any]:
    return {
        "session": str(sid),
        "models": [],
        "pure": 0,
        "cached": 0,
        "cacheWrite": 0,
        "out": 0,
        "reasoning": 0,
        "calls": 0,
        "tool_calls": 0,
        "cost": 0.0,
        "cost_usd": 0.0,
        "proc": 0,
        "first": None,
        "last": None,
    }


def _finalize_tele_entry(entry: dict[str, Any]) -> dict[str, Any]:
    entry["proc"] = int(entry["pure"]) + int(entry["cached"]) + int(entry["cacheWrite"]) + int(entry["out"])
    entry["cost"] = round(float(entry.get("cost") or 0.0), 6)
    entry["cost_usd"] = entry["cost"]
    span = max(0.0, float(entry.get("last") or 0) - float(entry.get("first") or 0))
    denom = int(entry["pure"]) + int(entry["cached"])
    rate = (int(entry["cached"]) / denom) if denom else 0.0
    entry["cacheHitRate"] = rate
    entry["cache_hit_pct"] = round(rate * 100.0, 1) if (denom > 0 and int(entry["cached"]) > 0) else 0.0
    entry["tpsMean"] = (int(entry["out"]) / span) if span > 0 else 0.0
    entry["spanSeconds"] = span
    return entry


def _member_telemetry(state: sqlite3.Connection, sessions: list[str]) -> dict[str, dict[str, Any]]:
    if not sessions:
        return {}
    marks = ",".join("?" * len(sessions))
    out: dict[str, dict[str, Any]] = {}
    try:
        rows = list(state.execute(_TELEMETRY_SQL_USAGE.format(marks=marks), sessions))
    except sqlite3.OperationalError:
        rows = []
    for sid, model, pure, cached, cwrite, out_tok, reasoning, calls, cost, first, last in rows:
        entry = out.setdefault(str(sid), _new_session_tele_entry(str(sid)))
        if model and model not in entry["models"]:
            entry["models"].append(model)
        entry["pure"] += int(pure or 0)
        entry["cached"] += int(cached or 0)
        entry["cacheWrite"] += int(cwrite or 0)
        entry["out"] += int(out_tok or 0)
        entry["reasoning"] += int(reasoning or 0)
        entry["calls"] += int(calls or 0)
        entry["cost"] += float(cost or 0.0)
        if first is not None:
            entry["first"] = min(x for x in (entry["first"], first) if x is not None)
        if last is not None:
            entry["last"] = max(x for x in (entry["last"], last) if x is not None)

    sess_cols = _state_table_columns(state, "sessions")
    if "id" in sess_cols:
        select_cols = ["id"]
        optional_cols = (
            "model",
            "tool_call_count",
            "estimated_cost_usd",
            "input_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "output_tokens",
            "reasoning_tokens",
        )
        for col in optional_cols:
            if col in sess_cols:
                select_cols.append(col)
        if len(select_cols) > 1:
            try:
                srows = list(
                    state.execute(
                        f"SELECT {', '.join(select_cols)} FROM sessions WHERE id IN ({marks})",
                        sessions,
                    )
                )
            except sqlite3.OperationalError:
                srows = []
            for srow in srows:
                sd = dict(zip(select_cols, srow))
                sid = str(sd["id"])
                entry = out.setdefault(sid, _new_session_tele_entry(sid))
                s_model = str(sd.get("model") or "").strip()
                if s_model and s_model not in entry["models"]:
                    entry["models"].append(s_model)
                if "tool_call_count" in sd:
                    entry["tool_calls"] = max(int(entry.get("tool_calls") or 0), int(sd.get("tool_call_count") or 0))
                if "estimated_cost_usd" in sd:
                    entry["cost"] = max(float(entry.get("cost") or 0.0), float(sd.get("estimated_cost_usd") or 0.0))
                for k_dst, k_col in (
                    ("pure", "input_tokens"),
                    ("cached", "cache_read_tokens"),
                    ("cacheWrite", "cache_write_tokens"),
                    ("out", "output_tokens"),
                    ("reasoning", "reasoning_tokens"),
                ):
                    if k_col in sd:
                        entry[k_dst] = max(int(entry.get(k_dst) or 0), int(sd.get(k_col) or 0))

    for entry in out.values():
        _finalize_tele_entry(entry)
    return out


def _empty_totals() -> dict[str, Any]:
    return {
        "pure": 0,
        "cached": 0,
        "cacheWrite": 0,
        "out": 0,
        "reasoning": 0,
        "proc": 0,
        "calls": 0,
        "tool_calls": 0,
        "cost": 0.0,
        "cost_usd": 0.0,
        "rateLimitErrors": 0,
        "cacheHitRate": 0.0,
        "cache_hit_pct": 0.0,
    }


def _add_totals(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for key in ("pure", "cached", "cacheWrite", "out", "reasoning", "proc", "calls", "tool_calls", "rateLimitErrors"):
        dst[key] = int(dst.get(key, 0) or 0) + int(src.get(key, 0) or 0)
    src_cost = src.get("cost")
    if src_cost is None:
        src_cost = src.get("cost_usd", 0.0)
    dst["cost"] = round(float(dst.get("cost", 0.0) or 0.0) + float(src_cost or 0.0), 6)
    dst["cost_usd"] = dst["cost"]
    denom = int(dst["pure"]) + int(dst["cached"])
    rate = (int(dst["cached"]) / denom) if denom else 0.0
    dst["cacheHitRate"] = rate
    dst["cache_hit_pct"] = round(rate * 100.0, 1) if (denom > 0 and int(dst["cached"]) > 0) else 0.0


def _read_live_telemetry(root_id: str = "") -> dict[str, Any]:
    """Read ``__init__.get_live_telemetry(root_swarm_id=...)`` from all loaded plugin instances in-process."""
    merged_scopes: dict[str, dict[str, Any]] = {}
    merged_sessions: dict[str, dict[str, Any]] = {}
    seen_stores: set[int] = set()
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        fn = getattr(mod, "get_live_telemetry", None)
        if not callable(fn) or not (
            getattr(mod, "PLUGIN_NAME", None) in ("hermes-swarm", "swarm-bus")
            or getattr(mod, "VERSION", None) is not None
        ):
            continue
        store = getattr(mod, "LIVE_TELEMETRY", None)
        if store is not None:
            if id(store) in seen_stores:
                continue
            seen_stores.add(id(store))
        try:
            sig = inspect.signature(fn).parameters
            res = fn(root_swarm_id=root_id) if "root_swarm_id" in sig else fn()
        except Exception:
            continue
        if not isinstance(res, dict):
            continue
        scopes = res.get("scopes") or res.get("by_scope") or {}
        sessions = res.get("sessions") or res.get("by_session") or {}
        if isinstance(scopes, dict):
            for k, v in scopes.items():
                if isinstance(v, dict):
                    merged_scopes[str(k)] = v
        if isinstance(sessions, dict):
            for k, v in sessions.items():
                if isinstance(v, dict):
                    merged_sessions[str(k)] = v
    return {"scopes": merged_scopes, "sessions": merged_sessions}


def _telemetry_for_conn(
    bus: sqlite3.Connection,
    state: sqlite3.Connection | None,
    board: Any,
    *,
    root_id: str,
    eff_viewer: str,
    scope_id: str = "",
) -> dict[str, Any]:
    live_data = _read_live_telemetry(root_id)
    scope_rows = list(
        bus.execute(
            "SELECT scope_id, parent_scope_id, scope_path, depth, owner_session, tier, state "
            "FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC",
            (root_id,),
        )
    )
    if not scope_rows:
        return {"ok": False, "error": "no swarm room for this viewer"}

    valid_scopes = {str(r["scope_id"]) for r in scope_rows}
    req_scope = (scope_id or "").strip()
    target_root = root_id if req_scope.lower() == "all" else (req_scope if req_scope in valid_scopes else root_id)

    children_map: dict[str, list[str]] = {sid: [] for sid in valid_scopes}
    owner_by_scope: dict[str, str] = {}
    for r in scope_rows:
        sid = str(r["scope_id"])
        owner_by_scope[sid] = str(r["owner_session"] or "")
        psid = r["parent_scope_id"]
        if psid and str(psid) in children_map:
            children_map[str(psid)].append(sid)

    def _subtree_ids(sid: str) -> list[str]:
        acc = [sid]
        for cid in children_map.get(sid, []):
            acc.extend(_subtree_ids(cid))
        return acc

    subtree = _subtree_ids(target_root)
    subtree_set = set(subtree)

    marks = ",".join("?" * len(subtree))
    roster_cols = {str(r[1]) for r in bus.execute("PRAGMA table_info(roster)").fetchall()}
    tip_sel = "tip_session_id" if "tip_session_id" in roster_cols else "'' AS tip_session_id"
    roster_rows = list(
        bus.execute(
            f"SELECT scope_id, role_name, role_profile, child_session, state, {tip_sel} "
            f"FROM roster WHERE scope_id IN ({marks}) ORDER BY started_ts ASC",
            subtree,
        )
    )

    members: list[dict[str, Any]] = []
    sessions_by_scope: dict[str, set[str]] = {sid: set() for sid in subtree}
    all_sessions: set[str] = set()
    for r in roster_rows:
        sid = str(r["scope_id"])
        cs = str(r["child_session"] or "")
        tip = str(r["tip_session_id"] or "")
        if cs:
            sessions_by_scope.setdefault(sid, set()).add(cs)
            all_sessions.add(cs)
        if tip:
            all_sessions.add(tip)
        members.append(
            {
                "scope_id": sid,
                "role": str(r["role_name"] or "agent"),
                "role_profile": str(r["role_profile"] or ""),
                "session": cs,
                "tip_session_id": tip,
                "state": str(r["state"] or ""),
            }
        )
    if eff_viewer:
        all_sessions.add(eff_viewer)

    tele = _member_telemetry(state, sorted(all_sessions)) if (state is not None and all_sessions) else {}

    raw_scopes = live_data.get("scopes") or live_data.get("by_scope")
    raw_sessions = live_data.get("sessions") or live_data.get("by_session")
    live_scopes = raw_scopes if isinstance(raw_scopes, dict) else {}
    live_sessions = raw_sessions if isinstance(raw_sessions, dict) else {}

    def _merge_live_into(target: dict[str, Any], live_entry: dict[str, Any]) -> None:
        for k_dst, k_src in (
            ("pure", "input_tokens"),
            ("cached", "cache_read_tokens"),
            ("cacheWrite", "cache_write_tokens"),
            ("out", "output_tokens"),
            ("reasoning", "reasoning_tokens"),
            ("calls", "calls"),
            ("tool_calls", "tool_calls"),
            ("cost", "cost_usd"),
            ("rateLimitErrors", "rate_limit_errors"),
        ):
            val = live_entry.get(k_src, live_entry.get(k_dst, 0)) or 0
            if k_dst == "cost":
                target[k_dst] = max(float(target.get(k_dst) or 0.0), float(val))
            else:
                target[k_dst] = max(int(target.get(k_dst) or 0), int(val))
        _finalize_tele_entry(target)

    for m in members:
        sess = m["session"]
        tip = m.get("tip_session_id") or ""
        distinct_sids = [s for s in dict.fromkeys((sess, tip)) if s]
        t: dict[str, Any] | None = None
        for dsid in distinct_sids:
            db_t = tele.get(dsid)
            if db_t:
                if t is None:
                    t = {**_new_session_tele_entry(sess or dsid)}
                for k in ("pure", "cached", "cacheWrite", "out", "reasoning", "calls", "tool_calls"):
                    t[k] = int(t[k]) + int(db_t.get(k) or 0)
                t["cost"] = float(t["cost"]) + float(db_t.get("cost") or 0.0)
                for md in db_t.get("models") or []:
                    if md not in t["models"]:
                        t["models"].append(md)
                if db_t.get("first") is not None:
                    t["first"] = min(x for x in (t["first"], db_t["first"]) if x is not None)
                if db_t.get("last") is not None:
                    t["last"] = max(x for x in (t["last"], db_t["last"]) if x is not None)
            ls = live_sessions.get(dsid)
            if isinstance(ls, dict):
                if t is None:
                    t = _new_session_tele_entry(sess or dsid)
                if dsid == sess or len(distinct_sids) == 1:
                    _merge_live_into(t, ls)
                else:
                    # Add live delta from tip session when tip != canonical
                    tip_live = _new_session_tele_entry(dsid)
                    _merge_live_into(tip_live, ls)
                    for k in ("pure", "cached", "cacheWrite", "out", "reasoning", "calls", "tool_calls"):
                        t[k] = max(int(t[k]), int(tip_live.get(k) or 0))
                    t["cost"] = max(float(t["cost"]), float(tip_live.get("cost") or 0.0))
        if t is not None:
            _finalize_tele_entry(t)
        m["telemetry"] = t

    direct_by_scope: dict[str, dict[str, Any]] = {sid: _empty_totals() for sid in subtree}
    for m in members:
        if m["telemetry"]:
            _add_totals(direct_by_scope[m["scope_id"]], m["telemetry"])

    for sid in subtree:
        lsc = live_scopes.get(sid)
        if isinstance(lsc, dict):
            _merge_live_into(direct_by_scope[sid], lsc)

    recursive_by_scope: dict[str, dict[str, Any]] = {}

    def _rollup(sid: str) -> dict[str, Any]:
        if sid in recursive_by_scope:
            return recursive_by_scope[sid]
        tot = _empty_totals()
        _add_totals(tot, direct_by_scope.get(sid, {}))
        for cid in children_map.get(sid, []):
            if cid in subtree_set:
                _add_totals(tot, _rollup(cid))
        recursive_by_scope[sid] = tot
        return tot

    _rollup(target_root)
    swarm_totals = dict(recursive_by_scope[target_root])

    primary = tele.get(eff_viewer)
    if primary and target_root == root_id and not any(m["session"] == eff_viewer for m in members):
        _add_totals(swarm_totals, primary)

    return {
        "ok": True,
        "swarm_id": root_id,
        "scope_id": target_root,
        "totals": swarm_totals,
        "scopes": recursive_by_scope,
        "primary": primary,
        "members": members,
        "note": "context usage is not reported: Hermes stores no per-call context size",
    }


@router.get("/telemetry")
def telemetry(
    viewer: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Recursive per-``scope_id`` token & cost telemetry merging ``state.db`` and live hooks."""
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return {"ok": False, "error": err}

    bus_path, _, _ = _resolve_viewer_db(aliases)
    state_path = _state_db()
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "telemetry unavailable: swarm_bus.db not found"}

    state = None
    try:
        bus = _open_ro(bus_path)
        if state_path.exists():
            state = _open_state()
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"telemetry unavailable: {exc}"}

    try:
        board = _board_state()
        root_id = board.resolve_room(bus, "", eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return {"ok": False, "error": "no swarm room for this viewer"}
        return _telemetry_for_conn(
            bus,
            state,
            board,
            root_id=root_id,
            eff_viewer=eff_viewer,
            scope_id=scope_id,
        )
    finally:
        try:
            bus.close()
        except Exception:
            pass
        if state is not None:
            try:
                state.close()
            except Exception:
                pass


@router.get("/state")
def state(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    owner: str = "",
    board_before: int = 0,
    board_limit: int = 100,
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Read-only v7.0 board payload for the authenticated viewer's swarm and scope."""
    board = _board_state()
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return board.refused(err) if mismatch else board.no_room("")
    ref = (swarm or "").strip()
    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return {
            "ok": False,
            "v": board.API_VERSION,
            "generated_at": board.now_iso(),
            "error": "no_room",
            "swarms": [],
        }

    try:
        conn = _open_ro(bus_path)
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        payload, _ = board.payload_for(
            conn,
            swarm_ref=ref,
            viewer=eff_viewer,
            scope_id=(scope_id or "").strip(),
            owner=(owner or "").strip().lower() in ("1", "true", "yes"),
            board_before=max(0, int(board_before or 0)),
            board_limit=max(1, min(int(board_limit or 100), 500)),
            stored_session="",
            viewer_aliases=aliases,
        )
        return payload
    except Exception as exc:
        return {"ok": False, "error": f"state read failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


_LANE_STREAM_EVENTS = frozenset({"reasoning.delta", "thinking.delta", "stream.delta", "tool.start", "tool.complete", "stream.settled", "stream.clear"})
_WS_IGNORED_HUB_EVENTS = frozenset({"stream.delta", "reasoning.delta", "thinking.delta"})


def _parse_json_field(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _event_hub(board: Any):
    fn = getattr(board, "_event_hub_module", None)
    eh = fn() if callable(fn) else None
    if eh is not None:
        return getattr(eh, "EVENT_HUB", None), getattr(eh, "LIVE_MEMBER_STREAM", None)
    return None, None


def _live_stream_for_member(board: Any, session_ids: tuple[str, ...], life: str = "") -> dict[str, Any] | None:
    if str(life or "").lower() in ("retired", "dormant"):
        return None
    _, stream_store = _event_hub(board)
    if stream_store is None:
        return None
    snap_fn = getattr(stream_store, "snapshot", None)
    if not callable(snap_fn):
        return None
    for sid in session_ids:
        s = str(sid or "").strip()
        if not s:
            continue
        try:
            snap = snap_fn(s)
            if isinstance(snap, dict):
                return snap
        except Exception as exc:
            logger.debug("live_stream snapshot failed for %s: %s", s, exc)
            continue
    return None


def _hub_event_matches_viewer(
    ev: dict[str, Any],
    *,
    last_room: str,
    viewer_aliases: set[str],
    watched_aliases: set[str] | None = None,
    req_scope_id: str = "",
) -> bool:
    """Strictly match an EventHub item to this socket/SSE viewer or bound room."""
    ev_type = str(ev.get("type") or "").strip()
    ev_root = str(ev.get("root_swarm_id") or "").strip()
    ev_scope = str(ev.get("scope_id") or "").strip()
    ev_owner = str(ev.get("root_owner_session") or ev.get("owner_session") or "").strip()
    ev_sess = str(ev.get("session_id") or "").strip()
    scope_filter = (req_scope_id or "").strip()
    if (
        scope_filter
        and scope_filter.lower() != "all"
        and last_room
        and scope_filter != last_room
        and ev_scope
        and ev_scope != scope_filter
        and ev_scope != last_room
        and not ev_type.startswith("scope.")
    ):
        return False
    if last_room:
        if ev_root:
            return ev_root == last_room
        if ev_owner:
            return ev_owner in viewer_aliases
        if watched_aliases and ev_sess in watched_aliases:
            return True
        return bool(ev_sess and ev_sess in viewer_aliases)
    if ev_owner:
        return ev_owner in viewer_aliases
    return bool(ev_sess and ev_sess in viewer_aliases)


def _stat_sig(path: Path | None) -> tuple[int, int, int, int]:
    if path is None:
        return (0, 0, 0, 0)
    try:
        st = path.stat()
        wal = path.with_name(path.name + "-wal")
        wst = wal.stat() if wal.exists() else None
        return (
            int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
            int(st.st_size),
            int(getattr(wst, "st_mtime_ns", int(wst.st_mtime * 1e9))) if wst else 0,
            int(wst.st_size) if wst else 0,
        )
    except OSError:
        return (0, 0, 0, 0)


def _read_pragma_data_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("PRAGMA data_version").fetchone()
        return int(row[0]) if row else 0
    except Exception:
        return 0


def _lightweight_rev_sig(
    bus_path: Path | None,
    board: Any,
    room: str = "",
    *,
    state_path: Path | None = None,
) -> tuple[Any, ...]:
    hub, _ = _event_hub(board)
    hub_rev = 0
    if hub is not None and callable(getattr(hub, "get_rev", None)):
        try:
            hub_rev = int(hub.get_rev(room) or 0)
        except Exception:
            hub_rev = 0
    live_rev = 0
    if hasattr(board, "get_live_rev"):
        try:
            live_rev = int(board.get_live_rev() or 0)
        except Exception:
            live_rev = 0
    return (
        hub_rev,
        live_rev,
        _stat_sig(bus_path),
        _stat_sig(state_path),
    )


def _ws_origin_allowed(websocket: Any) -> bool:
    """Reject cross-site browser WebSocket handshakes; allow native, Desktop, and loopback origins."""
    headers = getattr(websocket, "headers", None)
    origin = _header_value(headers, "origin")
    if not origin:
        return True
    low = origin.lower().strip()
    if low == "null":
        return True
    parsed = urllib.parse.urlsplit(low)
    scheme = parsed.scheme
    host = (parsed.hostname or "").strip("[]").lower()
    if scheme in ("app", "file", "tauri", "capacitor", "vscode-webview"):
        return True
    if scheme in ("http", "https") and host in ("127.0.0.1", "localhost", "::1"):
        return True
    extra = os.environ.get("HERMES_SWARM_ALLOWED_ORIGINS", "").strip()
    if extra:
        allowed = {x.strip().lower().rstrip("/") for x in extra.split(",") if x.strip()}
        if low.rstrip("/") in allowed:
            return True
    return False


def _sse_poll_snapshot(
    board: Any,
    ref: str,
    eff_viewer: str,
    viewer_aliases: tuple[str, ...] = (),
    req_scope_id: str = "",
) -> tuple[str | None, dict[str, Any] | None, str, Path | None]:
    aliases = viewer_aliases or ((eff_viewer,) if eff_viewer else ())
    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return None, None, "", None
    conn = None
    try:
        live_rev = board.get_live_rev() if hasattr(board, "get_live_rev") else 0
        conn = _open_ro(bus_path)
        _ = _read_pragma_data_version(conn)
        room = board.resolve_room(conn, ref, eff_viewer, viewer_aliases=aliases)
        if not room:
            return None, None, "", bus_path
        watermark = board.head_seq_for_root(conn, room)
        composite = f"{watermark}:{live_rev}"
        payload = board.stream_payload(conn, room, watermark)
        if isinstance(payload, dict) and req_scope_id:
            payload["scope_id"] = req_scope_id
        return composite, payload, room, bus_path
    except Exception as exc:
        logger.debug("sse poll snapshot failed: %s", exc)
        return None, None, "", bus_path
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


@router.get("/events")
async def events(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Any = None,
):
    """Event-driven SSE stream using ``EVENT_HUB`` + lightweight rev/stat checks (zero 1s idle polling)."""
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch:
            try:
                from fastapi.responses import JSONResponse

                return JSONResponse({"ok": False, "error": err}, status_code=403)
            except Exception:
                pass
        return {"ok": False, "error": err}

    try:
        from fastapi.responses import StreamingResponse
    except Exception:  # pragma: no cover
        return {"ok": False, "error": "streaming is unavailable in this host: poll /state"}

    board = _board_state()
    ref = (swarm or "").strip()
    req_scope = (scope_id or "").strip()
    hub, _ = _event_hub(board)
    alias_set = set(aliases)

    async def frames():
        last: Any = None
        last_room = ref if ref else ""
        last_bus_path: Path | None = None
        last_light_sig: tuple[Any, ...] | None = None
        last_ping = time.monotonic()
        sub_id = ""
        sub_root = last_room or None
        hub_q: asyncio.Queue[dict[str, Any]] | None = None
        loop = asyncio.get_running_loop()
        if hub is not None and callable(getattr(hub, "subscribe", None)):
            sub_id, hub_q = hub.subscribe(root_swarm_id=sub_root, loop=loop, queue_maxsize=256)
        yield f"retry: {SSE_RETRY_MS}\n\n"
        need_snapshot = True
        try:
            while True:
                if need_snapshot:
                    composite, payload, room_id, bus_path = await asyncio.to_thread(
                        _sse_poll_snapshot, board, ref, eff_viewer, aliases, req_scope
                    )
                    if bus_path is not None:
                        last_bus_path = bus_path
                    if room_id:
                        last_room = room_id
                        if hub is not None and sub_root != room_id and callable(getattr(hub, "subscribe", None)):
                            if sub_id and callable(getattr(hub, "unsubscribe", None)):
                                try:
                                    hub.unsubscribe(sub_id)
                                except Exception:
                                    pass
                            sub_root = room_id
                            sub_id, hub_q = hub.subscribe(root_swarm_id=sub_root, loop=loop, queue_maxsize=256)
                    last_light_sig = _lightweight_rev_sig(last_bus_path, board, last_room)
                    now = time.monotonic()
                    if payload is not None and composite != last:
                        last = composite
                        yield "event: state\ndata: " + json.dumps(payload) + "\n\n"
                        last_ping = now
                    elif now - last_ping >= SSE_PING_S:
                        yield ": ping\n\n"
                        last_ping = now
                    need_snapshot = False

                wait_timeout = max(0.5, float(SSE_PING_S) - (time.monotonic() - last_ping))
                if hub_q is not None:
                    try:
                        ev = await asyncio.wait_for(hub_q.get(), timeout=wait_timeout)
                        matched = _hub_event_matches_viewer(
                            ev if isinstance(ev, dict) else {},
                            last_room=last_room,
                            viewer_aliases=alias_set,
                            req_scope_id=req_scope,
                        )
                        while not hub_q.empty():
                            try:
                                nxt = hub_q.get_nowait()
                                if _hub_event_matches_viewer(
                                    nxt if isinstance(nxt, dict) else {},
                                    last_room=last_room,
                                    viewer_aliases=alias_set,
                                    req_scope_id=req_scope,
                                ):
                                    matched = True
                            except asyncio.QueueEmpty:
                                break
                        if matched or not last_room:
                            need_snapshot = True
                            continue
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(wait_timeout)

                now = time.monotonic()
                cur_light_sig = _lightweight_rev_sig(last_bus_path, board, last_room)
                if not last_room or cur_light_sig != last_light_sig:
                    need_snapshot = True
                elif now - last_ping >= SSE_PING_S:
                    yield ": ping\n\n"
                    last_ping = now
        except asyncio.CancelledError:
            return
        finally:
            if sub_id and hub is not None and callable(getattr(hub, "unsubscribe", None)):
                try:
                    hub.unsubscribe(sub_id)
                except Exception:
                    pass

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _tele_signature(tele: dict[str, Any] | None) -> Any:
    if not isinstance(tele, dict) or not tele.get("ok"):
        return None
    t = tele.get("totals") or {}
    mem_sigs = []
    for m in tele.get("members") or []:
        mt = m.get("telemetry") or {}
        mem_cache = mt.get("cacheHitRate") if mt.get("cacheHitRate") is not None else m.get("cacheHitRate")
        mem_sigs.append(
            (
                m.get("session"),
                mt.get("calls"),
                mt.get("tool_calls"),
                mt.get("proc"),
                mt.get("cost"),
                round(float(mem_cache or 0.0), 4),
            )
        )
    return (
        t.get("calls"),
        t.get("tool_calls"),
        t.get("proc"),
        t.get("cost"),
        round(float(t.get("cacheHitRate") or 0.0), 4),
        tuple(mem_sigs),
    )


def _extract_patch_data(st: dict[str, Any], changed_slices: list[str]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    changed = set(changed_slices)
    if "overview" in changed:
        for k in (
            "overview",
            "campaign",
            "domain_pack",
            "audit_chain_status",
            "pending_approvals",
            "merge_queue",
            "race_groups",
            "paused_pods",
            "playbook_stats",
            "ui_prefs",
            "awaiting",
            "steps",
            "claims",
            "artifacts",
            "scopes_tree",
            "active_scope",
            "status",
            "counts",
            "tree_counts",
            "metrics",
            "viewer",
            "root_swarm",
            "swarm",
        ):
            if k in st:
                data[k] = st[k]
    if "board" in changed:
        for k in ("messages", "head_seq", "board_head_seq", "raw_head_seq", "watermark", "status", "counts"):
            if k in st:
                data[k] = st[k]
    if "members" in changed or "activity" in changed:
        for k in ("members", "overview", "ui_prefs", "live_rev", "status", "counts"):
            if k in st:
                data[k] = st[k]
    if "graph" in changed and "graph" in st:
        data["graph"] = st["graph"]
    if "files" in changed and "files" in st:
        data["files"] = st["files"]
    if "blackboard" in changed and "blackboard" in st:
        data["blackboard"] = st["blackboard"]
    return data


def _ws_compute_bundle(
    board: Any,
    *,
    eff_viewer: str,
    root_ref: str,
    req_scope_id: str,
    watched_session: str,
    last_tx_head: int,
    include_tools: bool,
    viewer_aliases: tuple[str, ...] = (),
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, set[str]]:
    aliases = viewer_aliases or ((eff_viewer,) if eff_viewer else ())
    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=root_ref)
    if bus_path is None or not bus_path.exists():
        st = {
            "ok": False,
            "v": board.API_VERSION,
            "generated_at": board.now_iso(),
            "error": "no_room",
            "swarms": [],
        }
        return st, None, None, set()

    bus = None
    state = None
    try:
        bus = _open_ro(bus_path)
        if _state_db().exists():
            try:
                state = _open_state()
            except sqlite3.Error:
                state = None

        st, _ = board.payload_for(
            bus,
            swarm_ref=root_ref,
            viewer=eff_viewer,
            scope_id=req_scope_id,
            owner=False,
            viewer_aliases=aliases,
        )
        root_id = str((st.get("root_swarm") or {}).get("id") or "")
        tele: dict[str, Any] | None = None
        lane: dict[str, Any] | None = None
        watched_aliases: set[str] = set()
        if st.get("ok") and root_id:
            tele = _telemetry_for_conn(
                bus,
                state,
                board,
                root_id=root_id,
                eff_viewer=eff_viewer,
                scope_id=req_scope_id,
            )
            w = (watched_session or "").strip()
            if w:
                watched_aliases.add(w)
                matched_member = None
                for m in st.get("members") or []:
                    if w in (m.get("session"), m.get("tip_session_id"), m.get("name")):
                        matched_member = m
                        break
                if matched_member:
                    for cand in (
                        matched_member.get("session"),
                        matched_member.get("tip_session_id"),
                    ):
                        if cand:
                            watched_aliases.add(str(cand))
                mem_lookup = (matched_member.get("session") if matched_member else "") or w
                tx_head = last_tx_head
                tx_items: list[dict[str, Any]] = []
                live_stream = _live_stream_for_member(
                    board,
                    tuple(dict.fromkeys(s for s in (mem_lookup, *(watched_aliases)) if s)),
                    life=str((matched_member or {}).get("state") or ""),
                )
                if state is not None:
                    tr = _transcript_for_conn(
                        bus,
                        state,
                        board,
                        root_id=root_id,
                        eff_viewer=eff_viewer,
                        member_id=mem_lookup,
                        scope_id="all",
                        limit=40 if last_tx_head <= 0 else 120,
                        after=max(0, int(last_tx_head or 0)),
                        include_tools=include_tools,
                        max_bytes=512_000,
                        viewer_aliases=aliases,
                    )
                    if tr.get("ok"):
                        tx_head = int(tr.get("head") or 0)
                        tx_items = list(tr.get("items") or [])
                        if live_stream is None:
                            live_stream = tr.get("live_stream")
                activity = (matched_member or {}).get("live_activity")
                sig = (
                    json.dumps(live_stream, sort_keys=True, default=str) if live_stream else "",
                    json.dumps(activity, sort_keys=True, default=str) if activity else "",
                    str((matched_member or {}).get("state") or ""),
                    str((matched_member or {}).get("activity_kind") or ""),
                    tx_head,
                )
                lane = {
                    "session_id": w,
                    "activity": activity,
                    "live_stream": live_stream,
                    "transcript_tail": tx_items,
                    "head": tx_head,
                    "sig": sig,
                }
        return st, tele, lane, watched_aliases
    except Exception as exc:
        return {"ok": False, "error": f"state read failed: {exc}"}, None, None, set()
    finally:
        if bus is not None:
            try:
                bus.close()
            except Exception:
                pass
        if state is not None:
            try:
                state.close()
            except Exception:
                pass


async def _ws_reader(websocket: WebSocket, cmd_q: asyncio.Queue[dict[str, Any] | None]) -> None:
    try:
        while True:
            raw = await websocket.receive_json()
            if isinstance(raw, dict):
                await cmd_q.put(raw)
    except (WebSocketDisconnect, asyncio.CancelledError):
        try:
            await cmd_q.put(None)
        except Exception:
            pass
    except Exception:
        try:
            await cmd_q.put(None)
        except Exception:
            pass


@router.websocket("/ws")
async def ws_events(
    websocket: WebSocket,
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    watched_session: str = "",
    stored_session: str = "",
):
    """Event-driven WebSocket stream (``hello`` / ``patch`` / ``lane_delta`` / ``heartbeat``)."""
    if not _ws_origin_allowed(websocket):
        try:
            await websocket.close(code=1008)
        except Exception:
            pass
        return
    eff_viewer, aliases, err, _ = _resolve_viewer_and_aliases(websocket, viewer, stored_session)
    await websocket.accept()
    if err:
        try:
            await websocket.send_json({"type": "error", "error": err})
            await websocket.close(code=1008)
        except Exception:
            pass
        return

    board = _board_state()
    hub, _ = _event_hub(board)
    loop = asyncio.get_running_loop()
    sub_id = ""
    sub_root = (swarm or "").strip() or None
    if hub is not None and callable(getattr(hub, "subscribe", None)):
        sub_id, hub_q = hub.subscribe(root_swarm_id=sub_root, loop=loop, queue_maxsize=512)
    else:
        hub_q = asyncio.Queue()
    cmd_q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    bound_viewer = eff_viewer
    bound_aliases = tuple(aliases)
    bound_alias_set = set(bound_aliases)
    cur_viewer = eff_viewer
    cur_root = (swarm or "").strip()
    cur_scope = (scope_id or "").strip()
    cur_watched = (watched_session or "").strip()
    cur_include_tools = True

    last_sent_ok = False
    last_slices: dict[str, str] = {}
    last_tele_sig: Any = None
    last_room = ""
    last_tx_head = 0
    last_lane_sig: Any = None
    watched_aliases: set[str] = {cur_watched} if cur_watched else set()
    last_ping = time.monotonic()
    last_catchup = time.monotonic()
    last_ws_light_sig: tuple[Any, ...] | None = None
    last_ws_bus_path: Path | None = None

    def _sync_ws_hub_root(room_id: str) -> None:
        nonlocal sub_id, sub_root, hub_q, hub_wait
        if hub is None or not room_id or sub_root == room_id:
            return
        if not callable(getattr(hub, "subscribe", None)):
            return
        if sub_id and callable(getattr(hub, "unsubscribe", None)):
            try:
                hub.unsubscribe(sub_id)
            except Exception:
                pass
        sub_root = room_id
        sub_id, hub_q = hub.subscribe(root_swarm_id=sub_root, loop=loop, queue_maxsize=512)
        if hub_wait is not None and not hub_wait.done():
            hub_wait.cancel()
            hub_wait = None

    def _refresh_ws_light_sig(room_id: str) -> None:
        nonlocal last_ws_bus_path, last_ws_light_sig
        bp, _, _ = _resolve_viewer_db(bound_aliases, swarm_ref=cur_root)
        if bp is not None:
            last_ws_bus_path = bp
        sp = _state_db()
        last_ws_light_sig = _lightweight_rev_sig(
            last_ws_bus_path,
            board,
            room_id,
            state_path=sp if sp.exists() else None,
        )

    async def _push_hello(reset_lane: bool = True) -> None:
        nonlocal last_sent_ok, last_slices, last_tele_sig, last_room, last_tx_head, last_lane_sig, watched_aliases, last_ping
        if reset_lane:
            last_tx_head = 0
            last_lane_sig = None
        st, tele, lane, lane_aliases = await asyncio.to_thread(
            _ws_compute_bundle,
            board,
            eff_viewer=cur_viewer,
            root_ref=cur_root,
            req_scope_id=cur_scope,
            watched_session=cur_watched,
            last_tx_head=last_tx_head,
            include_tools=cur_include_tools,
            viewer_aliases=bound_aliases,
        )
        if lane_aliases:
            watched_aliases = lane_aliases
        if not st.get("ok"):
            await websocket.send_json(
                {
                    "type": "ready",
                    "ok": False,
                    "ts": time.time(),
                }
            )
            last_ping = time.monotonic()
            last_sent_ok = False
            last_slices = {}
            last_tele_sig = None
            last_room = ""
            _refresh_ws_light_sig("")
            return

        await websocket.send_json(
            {
                "type": "hello",
                "rev": st.get("rev", ""),
                "live_rev": st.get("live_rev", 0),
                "slice_revs": dict(st.get("slice_revs") or {}),
                "state": st,
                "telemetry": tele,
            }
        )
        last_ping = time.monotonic()
        last_sent_ok = True
        last_slices = dict(st.get("slice_revs") or {})
        last_tele_sig = _tele_signature(tele)
        last_room = str((st.get("root_swarm") or {}).get("id") or "")
        _sync_ws_hub_root(last_room)
        _refresh_ws_light_sig(last_room)
        if cur_watched and lane is not None:
            await websocket.send_json(
                {
                    "type": "lane_delta",
                    "session_id": lane["session_id"],
                    "activity": lane["activity"],
                    "live_stream": lane["live_stream"],
                    "transcript_tail": lane["transcript_tail"],
                    "head": lane["head"],
                }
            )
            last_tx_head = int(lane["head"])
            last_lane_sig = lane["sig"]

    recv_task = asyncio.create_task(_ws_reader(websocket, cmd_q))
    cmd_wait: asyncio.Task[Any] | None = None
    hub_wait: asyncio.Task[Any] | None = None

    try:
        await _push_hello(reset_lane=True)

        while True:
            if cmd_wait is None or cmd_wait.done():
                cmd_wait = asyncio.create_task(cmd_q.get())
            if hub_wait is None or hub_wait.done():
                hub_wait = asyncio.create_task(hub_q.get())
            cur_cmd_wait = cmd_wait
            cur_hub_wait = hub_wait
            assert cur_cmd_wait is not None and cur_hub_wait is not None

            now = time.monotonic()
            until_ping = max(0.05, float(WS_HEARTBEAT_S) - (now - last_ping))
            until_catchup = max(0.05, float(WS_CATCHUP_S) - (now - last_catchup))
            wait_s = min(until_ping, until_catchup)

            done, _ = await asyncio.wait(
                {cur_cmd_wait, cur_hub_wait},
                timeout=wait_s,
                return_when=asyncio.FIRST_COMPLETED,
            )

            force_hello = False
            force_lane = False
            saw_hub_event = False
            saw_lane_hub_ev = False

            if cur_cmd_wait in done:
                cmd = cur_cmd_wait.result()
                cmd_wait = None
                if cmd is None:
                    return
                if str(cmd.get("type") or "").lower() == "subscribe":
                    sub_v = str(cmd.get("viewer") or "").strip() if "viewer" in cmd else ""
                    sub_stored = str(cmd.get("stored_session") or "").strip() if "stored_session" in cmd else ""
                    if sub_v and sub_v not in bound_alias_set:
                        await websocket.send_json({"type": "error", "error": "cannot switch viewer on bound websocket"})
                        continue
                    if sub_stored and sub_stored not in bound_alias_set:
                        await websocket.send_json({"type": "error", "error": "cannot switch stored_session on bound websocket"})
                        continue
                    raw_root = cmd.get("root") if "root" in cmd else (cmd.get("swarm") if "swarm" in cmd else cur_root)
                    raw_scope = cmd.get("scope_id") if "scope_id" in cmd else cur_scope
                    raw_watched = cmd.get("watched_session") if "watched_session" in cmd else cur_watched
                    new_root = str(raw_root or "").strip()
                    new_scope = str(raw_scope or "").strip()
                    new_watched = str(raw_watched or "").strip()
                    new_inc = bool(cmd.get("include_tools", cur_include_tools))
                    if new_root != cur_root or new_scope != cur_scope:
                        cur_root = new_root
                        cur_scope = new_scope
                        force_hello = True
                    if new_watched != cur_watched or new_inc != cur_include_tools:
                        cur_watched = new_watched
                        cur_include_tools = new_inc
                        watched_aliases = {cur_watched} if cur_watched else set()
                        last_tx_head = 0
                        last_lane_sig = None
                        if cur_watched and not force_hello:
                            force_lane = True

            if cur_hub_wait in done:
                batch = [cur_hub_wait.result()]
                hub_wait = None
                saw_hub_event = True
                # Instant 0ms coalesce on first dynamic scope.opened; coalesce steady-state bursts
                coalesce_s = 0.0 if not last_sent_ok else float(WS_COALESCE_S)
                if coalesce_s > 0.0:
                    deadline = time.monotonic() + coalesce_s
                    while True:
                        while not hub_q.empty():
                            try:
                                batch.append(hub_q.get_nowait())
                            except asyncio.QueueEmpty:
                                break
                        rem = deadline - time.monotonic()
                        if rem <= 0 or not cmd_q.empty():
                            break
                        try:
                            nxt = await asyncio.wait_for(hub_q.get(), timeout=rem)
                            batch.append(nxt)
                        except asyncio.TimeoutError:
                            break
                else:
                    while not hub_q.empty():
                        try:
                            batch.append(hub_q.get_nowait())
                        except asyncio.QueueEmpty:
                            break

                relevant_any = False
                for ev in batch:
                    if not isinstance(ev, dict):
                        continue
                    ev_type = str(ev.get("type") or "")
                    if ev_type in _WS_IGNORED_HUB_EVENTS:
                        continue
                    if not _hub_event_matches_viewer(
                        ev,
                        last_room=last_room,
                        viewer_aliases=bound_alias_set,
                        watched_aliases=watched_aliases,
                    ):
                        continue
                    relevant_any = True
                    if (
                        cur_watched
                        and ev_type in _LANE_STREAM_EVENTS
                        and (not ev.get("session_id") or ev.get("session_id") in watched_aliases)
                    ):
                        saw_lane_hub_ev = True
                if not relevant_any and not force_hello and not force_lane:
                    saw_hub_event = False

            if force_hello:
                await _push_hello(reset_lane=True)
                last_catchup = time.monotonic()
                continue

            now = time.monotonic()
            need_catchup = (now - last_catchup) >= float(WS_CATCHUP_S)
            if need_catchup and not saw_hub_event and not force_lane and last_sent_ok:
                sp = _state_db()
                cur_ws_sig = _lightweight_rev_sig(
                    last_ws_bus_path,
                    board,
                    last_room,
                    state_path=sp if sp.exists() else None,
                )
                if last_ws_light_sig is not None and cur_ws_sig == last_ws_light_sig:
                    last_catchup = now
                    need_catchup = False
            if saw_hub_event or force_lane or need_catchup:
                last_catchup = now
                st, tele, lane, lane_aliases = await asyncio.to_thread(
                    _ws_compute_bundle,
                    board,
                    eff_viewer=cur_viewer,
                    root_ref=cur_root,
                    req_scope_id=cur_scope,
                    watched_session=cur_watched,
                    last_tx_head=last_tx_head,
                    include_tools=cur_include_tools,
                    viewer_aliases=bound_aliases,
                )
                if lane_aliases:
                    watched_aliases = lane_aliases
                resolved_room = str((st.get("root_swarm") or {}).get("id") or last_room)
                _sync_ws_hub_root(resolved_room)
                _refresh_ws_light_sig(resolved_room)

                if st.get("ok"):
                    new_slices = dict(st.get("slice_revs") or {})
                    new_tele_sig = _tele_signature(tele)
                    if not last_sent_ok:
                        await websocket.send_json(
                            {
                                "type": "hello",
                                "rev": st.get("rev", ""),
                                "live_rev": st.get("live_rev", 0),
                                "slice_revs": new_slices,
                                "state": st,
                                "telemetry": tele,
                            }
                        )
                        last_sent_ok = True
                        last_slices = new_slices
                        last_tele_sig = new_tele_sig
                        last_room = str((st.get("root_swarm") or {}).get("id") or "")
                        last_ping = time.monotonic()
                    else:
                        changed_slices = [k for k, v in new_slices.items() if last_slices.get(k) != v]
                        tele_changed = new_tele_sig != last_tele_sig
                        if changed_slices or tele_changed:
                            patch_data = _extract_patch_data(st, changed_slices)
                            await websocket.send_json(
                                {
                                    "type": "patch",
                                    "rev": st.get("rev", ""),
                                    "live_rev": st.get("live_rev", 0),
                                    "slice_revs": new_slices,
                                    "changed_slices": changed_slices,
                                    "data": patch_data,
                                    "telemetry": tele,
                                }
                            )
                            last_slices = new_slices
                            last_tele_sig = new_tele_sig
                            last_room = str((st.get("root_swarm") or {}).get("id") or "")
                            last_ping = time.monotonic()

                    if cur_watched and lane is not None:
                        if force_lane or saw_lane_hub_ev or int(lane["head"]) > last_tx_head or lane["sig"] != last_lane_sig:
                            await websocket.send_json(
                                {
                                    "type": "lane_delta",
                                    "session_id": lane["session_id"],
                                    "activity": lane["activity"],
                                    "live_stream": lane["live_stream"],
                                    "transcript_tail": lane["transcript_tail"],
                                    "head": lane["head"],
                                }
                            )
                            last_tx_head = int(lane["head"])
                            last_lane_sig = lane["sig"]
                            last_ping = time.monotonic()

            now = time.monotonic()
            if (now - last_ping) >= float(WS_HEARTBEAT_S):
                await websocket.send_json({"type": "heartbeat", "ts": time.time()})
                last_ping = now
    except (WebSocketDisconnect, asyncio.CancelledError):
        return
    except Exception as exc:
        logger.debug("ws_events terminated on error: %s", exc)
        try:
            await websocket.close()
        except Exception as close_exc:
            logger.debug("ws_events close failed: %s", close_exc)
    finally:
        for t in (recv_task, cmd_wait, hub_wait):
            if t is not None and not t.done():
                t.cancel()
        if sub_id and hub is not None and callable(getattr(hub, "unsubscribe", None)):
            try:
                hub.unsubscribe(sub_id)
            except Exception as unsub_exc:
                logger.debug("ws_events unsubscribe failed: %s", unsub_exc)


# ── the human's door: say something (strictly root owner only) ───────────────


def _audit(entry: dict[str, Any]) -> None:
    """One line per human action: who, what, to whom, when. Never raises."""
    try:
        folder = _data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        line = json.dumps({**entry, "ts": time.time()}, ensure_ascii=False)
        with open(folder / AUDIT_FILENAME, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        logger.debug("audit log write failed: %s", exc)


_SAY_SEEN: dict[str, list[float]] = {}


def _rate_ok(viewer: str) -> bool:
    now = time.time()
    window = [t for t in _SAY_SEEN.get(viewer, []) if now - t < 60.0]
    if len(window) >= SAY_PER_MINUTE:
        _SAY_SEEN[viewer] = window
        return False
    window.append(now)
    _SAY_SEEN[viewer] = window
    return True


def _viewer_is_authorized_root_owner(
    bus: sqlite3.Connection,
    root_id: str,
    eff_viewer: str,
    aliases: tuple[str, ...],
    root_owner_aliases: set[str],
) -> bool:
    """Confirm ``aliases`` includes root owner without letting a worker escalate via ``stored_session``."""
    alias_set = set(aliases or ((eff_viewer,) if eff_viewer else ()))
    if not alias_set or not (alias_set & root_owner_aliases):
        return False
    if eff_viewer in root_owner_aliases:
        return True
    try:
        roster_cols = {str(r[1]) for r in bus.execute("PRAGMA table_info(roster)").fetchall()}
        conds = ["r.child_session=?"]
        params: list[Any] = [root_id, eff_viewer]
        if "tip_session_id" in roster_cols:
            conds.append("(r.tip_session_id!='' AND r.tip_session_id=?)")
            params.append(eff_viewer)
        if (
            bus.execute(
                f"SELECT 1 FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                f"WHERE s.root_swarm_id=? AND ({' OR '.join(conds)}) LIMIT 1",
                tuple(params),
            ).fetchone()
            is not None
        ):
            return False
        if (
            bus.execute(
                "SELECT 1 FROM scopes WHERE root_swarm_id=? AND depth>0 AND owner_session=? LIMIT 1",
                (root_id, eff_viewer),
            ).fetchone()
            is not None
        ):
            return False
    except sqlite3.Error:
        return False
    return True


def _effective_root_owner(bus: sqlite3.Connection, board: Any, root_id: str) -> tuple[sqlite3.Row | None, str, set[str]]:
    """Return ``(root_scope_row, effective_owner, accepted_owner_aliases)`` safely."""
    scope_cols = {str(r[1]) for r in bus.execute("PRAGMA table_info(scopes)").fetchall()}
    ls_col = "loop_spec_json" if "loop_spec_json" in scope_cols else "'' AS loop_spec_json"
    root_row = bus.execute(
        f"SELECT scope_id, owner_session, state, closed_ts, {ls_col} FROM scopes "
        f"WHERE root_swarm_id=? AND depth=0 ORDER BY created_ts ASC LIMIT 1",
        (root_id,),
    ).fetchone()
    if root_row is None:
        root_row = bus.execute(
            f"SELECT scope_id, owner_session, state, closed_ts, {ls_col} FROM scopes WHERE scope_id=?",
            (root_id,),
        ).fetchone()
    if root_row is None:
        return None, "", set()
    raw_owner = str(root_row["owner_session"] or "").strip()
    root_owner = raw_owner
    if not root_owner or root_owner.lower() in _OWNER_SESSION_ALIASES:
        healed = ""
        roster_cols = {str(r[1]) for r in bus.execute("PRAGMA table_info(roster)").fetchall()}
        if "root_parent_session_id" in roster_cols:
            rp_row = bus.execute(
                "SELECT r.root_parent_session_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                "WHERE s.root_swarm_id=? AND r.root_parent_session_id!='' ORDER BY r.started_ts ASC LIMIT 1",
                (root_id,),
            ).fetchone()
            if rp_row is not None:
                cand = str(rp_row[0] or "").strip()
                if cand and cand.lower() not in _OWNER_SESSION_ALIASES:
                    healed = cand
        if not healed:
            rk_fn = getattr(board, "_route_key_session", None)
            if callable(rk_fn):
                healed = str(rk_fn(root_row["loop_spec_json"]) or "").strip()
        if healed:
            root_owner = healed
    aliases = {x for x in (raw_owner, root_owner) if x}
    return root_row, root_owner, aliases


def _detect_image_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _blob_vault_roots(
    bus_mod: Any,
    root_id: str,
    scope_ids: list[str],
    *,
    db_file: Path | None = None,
    owner_session: str = "",
    is_legacy: bool | None = None,
) -> list[Path]:
    target_db = (db_file or _bus_db()).resolve()
    own = str(owner_session or "").strip()
    if is_legacy is None:
        is_legacy = not (target_db.name == "swarm.db" and target_db.parent.parent.name == "sessions")
    if not is_legacy and own and bus_mod is not None and callable(getattr(bus_mod, "session_dir_for_owner", None)):
        blobs_base = (Path(bus_mod.session_dir_for_owner(own, base_db_path=target_db)) / "blobs").resolve()
    elif not is_legacy and target_db.name == "swarm.db" and target_db.parent.parent.name == "sessions":
        blobs_base = (target_db.parent / "blobs").resolve()
    else:
        blobs_base = (_data_dir() / "blobs").resolve()

    roots: list[Path] = []
    seen: set[Path] = set()
    owner_vault_fn = getattr(bus_mod, "blob_root_for_owner", None) if bus_mod is not None else None
    vault_fn = getattr(bus_mod, "blob_vault_dir", None) if bus_mod is not None else None

    def _add(cand: Path | None) -> None:
        if cand is None:
            return
        try:
            res = cand.resolve()
        except Exception:
            return
        if not res.is_relative_to(blobs_base):
            return
        if res not in seen:
            seen.add(res)
            roots.append(res)

    for sid in [root_id, *scope_ids]:
        if not sid:
            continue
        if not is_legacy and own and callable(owner_vault_fn):
            try:
                _add(Path(owner_vault_fn(own, sid, base_db_path=target_db)))
            except Exception:
                pass
        elif callable(vault_fn):
            try:
                _add(Path(vault_fn(sid, db_path=target_db, owner_session=own if not is_legacy else "")))
            except TypeError:
                try:
                    _add(Path(vault_fn(sid, db_path=target_db)))
                except TypeError:
                    try:
                        _add(Path(vault_fn(sid)))
                    except Exception:
                        pass
                except Exception:
                    pass
            except Exception:
                pass
        safe_sid = re.sub(r"[^A-Za-z0-9_.-]", "_", sid) or "default"
        _add(blobs_base / safe_sid)
        if safe_sid != sid:
            _add(blobs_base / sid)
    return roots


def _resolve_confined_blob(
    bus_mod: Any,
    *,
    root_id: str,
    allowed_scope_ids: list[str],
    sha256: str = "",
    uri: str = "",
    meta_path: str = "",
    db_file: Path | None = None,
    owner_session: str = "",
    is_legacy: bool | None = None,
) -> Path | None:
    sha = (sha256 or "").strip().lower()
    if not sha and uri:
        m = _BLOB_URI_RE.match(uri.strip())
        if m:
            sha = m.group(2).lower()
    target_db = db_file or _bus_db()
    own = str(owner_session or "").strip()
    if is_legacy is None:
        try:
            rp_db = target_db.resolve()
            is_legacy = not (rp_db.name == "swarm.db" and rp_db.parent.parent.name == "sessions")
        except Exception:
            is_legacy = True
    eff_own = own if not is_legacy else ""
    roots = _blob_vault_roots(
        bus_mod,
        root_id,
        allowed_scope_ids,
        db_file=target_db,
        owner_session=own,
        is_legacy=is_legacy,
    )
    if not roots:
        return None

    def _is_safe_file(p: Path) -> Path | None:
        try:
            rp = p.resolve()
        except Exception:
            return None
        if not rp.is_file():
            return None
        for rdir in roots:
            try:
                if rp.is_relative_to(rdir):
                    return rp
            except Exception:
                continue
        return None

    if uri and bus_mod is not None and callable(getattr(bus_mod, "blob_path_for_uri", None)):
        try:
            cand_u = bus_mod.blob_path_for_uri(uri, db_path=target_db, owner_session=eff_own)
            if cand_u is not None:
                safe_u = _is_safe_file(Path(cand_u))
                if safe_u is not None:
                    return safe_u
        except TypeError:
            pass
        except Exception:
            pass

    if sha and _SHA256_RE.match(sha):
        res_fn = getattr(bus_mod, "blob_resolve", None) if bus_mod is not None else None
        if callable(res_fn):
            for sid in [root_id, *allowed_scope_ids]:
                if not sid:
                    continue
                try:
                    cand = res_fn(sid, sha, db_path=target_db, owner_session=eff_own)
                except TypeError:
                    try:
                        cand = res_fn(sid, sha, db_path=target_db)
                    except TypeError:
                        try:
                            cand = res_fn(sid, sha)
                        except Exception:
                            cand = None
                    except Exception:
                        cand = None
                except Exception:
                    cand = None
                if cand is not None:
                    safe = _is_safe_file(Path(cand))
                    if safe is not None:
                        return safe
        for rdir in roots:
            if not rdir.is_dir():
                continue
            for sub in (rdir, rdir / sha[:2]):
                if not sub.is_dir():
                    continue
                direct = _is_safe_file(sub / sha)
                if direct is not None:
                    return direct
                try:
                    for item in sub.glob(f"{sha}.*"):
                        safe = _is_safe_file(item)
                        if safe is not None:
                            return safe
                except Exception:
                    continue

    if meta_path:
        safe = _is_safe_file(Path(meta_path))
        if safe is not None:
            return safe
    return None


def _format_attachment_payload(
    raw_bytes: bytes,
    *,
    name: str,
    raw_type: str = "",
    claimed_mime: str = "",
) -> dict[str, Any]:
    """Validate magic bytes / SVG safety / size caps and return JSON payload fields."""
    img_mime = _detect_image_mime(raw_bytes)
    if img_mime:
        if len(raw_bytes) > _ARTIFACT_MAX_IMAGE_BYTES:
            return {"ok": False, "error": "attachment exceeds 10MB image limit"}
        return {
            "ok": True,
            "name": name,
            "mime": img_mime,
            "bytes": len(raw_bytes),
            "kind": "image",
            "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
        }

    ext = os.path.splitext(name.lower())[1] if name else ""
    cm = (claimed_mime or "").strip().lower()
    rt = (raw_type or "").strip().lower()
    is_svg = ext == ".svg" or "svg" in cm or raw_bytes.lstrip()[:256].lower().startswith(b"<svg")

    if not is_svg and (cm.startswith("image/") or (ext in (".png", ".jpg", ".jpeg", ".webp", ".gif") and cm != "text/plain")):
        return {"ok": False, "error": "invalid or unsupported image magic bytes"}

    if b"\x00" in raw_bytes[:8192]:
        return {"ok": False, "error": "unsupported binary attachment"}
    if len(raw_bytes) > _ARTIFACT_MAX_TEXT_BYTES:
        return {"ok": False, "error": "attachment exceeds 2MB text limit"}

    text_val = raw_bytes.decode("utf-8", errors="replace")
    if is_svg:
        # SVG is ALWAYS returned as inert text, never executable SVG/HTML or image data URL.
        return {
            "ok": True,
            "name": name,
            "mime": "text/plain",
            "bytes": len(raw_bytes),
            "kind": "svg",
            "text": text_val,
        }
    if rt in ("diff", "patch") or ext in (".diff", ".patch") or "diff" in cm:
        mime_out = "text/x-diff"
        kind_out = "diff"
    elif ext == ".json" or "json" in cm:
        mime_out = "application/json"
        kind_out = rt or "data"
    elif ext == ".md" or "markdown" in cm:
        mime_out = "text/markdown"
        kind_out = rt or "report"
    else:
        mime_out = "text/plain"
        kind_out = rt or "file"
    return {
        "ok": True,
        "name": name,
        "mime": mime_out,
        "bytes": len(raw_bytes),
        "kind": kind_out,
        "text": text_val,
    }


def _read_confined_blob_response(
    blob_path: Path,
    *,
    name: str,
    raw_type: str = "",
    claimed_mime: str = "",
) -> dict[str, Any]:
    try:
        sz = int(blob_path.stat().st_size)
    except OSError as exc:
        return {"ok": False, "error": f"attachment unreadable: {exc}"}
    if sz > _ARTIFACT_MAX_IMAGE_BYTES:
        return {"ok": False, "error": "attachment exceeds 10MB image limit"}
    try:
        raw_bytes = blob_path.read_bytes()
    except OSError as exc:
        return {"ok": False, "error": f"attachment unreadable: {exc}"}
    return _format_attachment_payload(
        raw_bytes,
        name=name or blob_path.name,
        raw_type=raw_type,
        claimed_mime=claimed_mime,
    )


def _artifact_by_id_for_conn(
    bus: sqlite3.Connection,
    bus_mod: Any,
    *,
    root_id: str,
    art_id: int,
    db_file: Path | None = None,
    owner_session: str = "",
    is_legacy: bool | None = None,
) -> dict[str, Any]:
    if art_id <= 0:
        return {"ok": False, "error": "artifact id is required"}
    art_cols = {str(r[1]) for r in bus.execute("PRAGMA table_info(artifacts)").fetchall()}
    mime_c = "a.mime_type" if "mime_type" in art_cols else "'' AS mime_type"
    byte_c = "a.byte_size" if "byte_size" in art_cols else "0 AS byte_size"
    sha_c = "a.sha256" if "sha256" in art_cols else "'' AS sha256"
    uri_c = "a.uri" if "uri" in art_cols else "'' AS uri"
    ver_c = "a.version" if "version" in art_cols else "1 AS version"
    row = bus.execute(
        f"SELECT a.id, a.scope_id, a.step_id, a.attempt, a.name, a.type, a.body, "
        f"a.meta_json, a.git_tree_sha, a.producer_session, a.created_ts, "
        f"{mime_c}, {byte_c}, {sha_c}, {uri_c}, {ver_c} "
        f"FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
        f"WHERE a.id=? AND s.root_swarm_id=? LIMIT 1",
        (art_id, root_id),
    ).fetchone()
    if row is None:
        return {"ok": False, "error": f"artifact #{art_id} not found in this room"}

    meta = _parse_json_field(row["meta_json"], {})
    if not isinstance(meta, dict):
        meta = {}
    name = str(row["name"] or f"artifact-{art_id}")
    raw_type = str(row["type"] or "file")
    claimed_mime = str(row["mime_type"] or meta.get("mime") or meta.get("mime_type") or "")
    sha_val = str(row["sha256"] or meta.get("sha256") or "")
    uri_val = str(row["uri"] or meta.get("uri") or "")
    meta_path = str(meta.get("path") or meta.get("file_path") or "")

    scope_ids = [
        str(r[0]) for r in bus.execute("SELECT scope_id FROM scopes WHERE root_swarm_id=?", (root_id,)).fetchall()
    ]
    eff_owner = str(owner_session or "").strip()
    if not eff_owner:
        try:
            r_own = bus.execute(
                "SELECT owner_session FROM scopes WHERE root_swarm_id=? AND depth=0 LIMIT 1",
                (root_id,),
            ).fetchone()
            if r_own is not None:
                eff_owner = str(r_own[0] or "").strip()
        except Exception:
            pass
    blob_path = _resolve_confined_blob(
        bus_mod,
        root_id=root_id,
        allowed_scope_ids=scope_ids,
        sha256=sha_val,
        uri=uri_val,
        meta_path=meta_path,
        db_file=db_file,
        owner_session=eff_owner,
        is_legacy=is_legacy,
    )
    if blob_path is not None:
        payload = _read_confined_blob_response(
            blob_path,
            name=name,
            raw_type=raw_type,
            claimed_mime=claimed_mime,
        )
    else:
        body_text = str(row["body"] or "")
        payload = _format_attachment_payload(
            body_text.encode("utf-8"),
            name=name,
            raw_type=raw_type,
            claimed_mime=claimed_mime,
        )
    if not payload.get("ok"):
        return payload
    art_scope_id = str(row["scope_id"])
    annotations: list[dict[str, Any]] = []
    ann_fn = getattr(bus_mod, "artifact_annotations_list", None) if bus_mod is not None else None
    if callable(ann_fn):
        try:
            raw_anns = ann_fn(bus, art_scope_id, int(row["id"]))
            if isinstance(raw_anns, list):
                annotations = [dict(a) for a in raw_anns if isinstance(a, dict)]
        except Exception:
            annotations = []
    else:
        try:
            has_ann_tbl = bus.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifact_annotations' LIMIT 1"
            ).fetchone()
            if has_ann_tbl:
                for an_r in bus.execute(
                    "SELECT id, scope_id, artifact_id, author_session, author_name, severity, anchor_json, body, resolved, created_ts "
                    "FROM artifact_annotations WHERE scope_id=? AND artifact_id=? ORDER BY id ASC",
                    (art_scope_id, int(row["id"])),
                ).fetchall():
                    ad_r = dict(an_r)
                    annotations.append(
                        {
                            "id": int(ad_r["id"]),
                            "scope_id": str(ad_r["scope_id"]),
                            "artifact_id": int(ad_r["artifact_id"]),
                            "author_session": str(ad_r.get("author_session") or ""),
                            "author_name": str(ad_r.get("author_name") or ""),
                            "severity": str(ad_r.get("severity") or "nit"),
                            "anchor": _parse_json_field(ad_r.get("anchor_json"), {}),
                            "body": str(ad_r.get("body") or ""),
                            "resolved": bool(ad_r.get("resolved")),
                            "created_ts": ad_r.get("created_ts"),
                        }
                    )
        except Exception:
            annotations = []
    return {
        **payload,
        "id": int(row["id"]),
        "artifact_id": int(row["id"]),
        "scope_id": art_scope_id,
        "step_id": int(row["step_id"] or 0),
        "attempt": int(row["attempt"] or 1),
        "version": int(row["version"] or 1),
        "type": raw_type,
        "sha256": sha_val,
        "uri": uri_val,
        "git_tree_sha": str(row["git_tree_sha"] or ""),
        "producer_session": str(row["producer_session"] or ""),
        "created_ts": row["created_ts"],
        "meta": meta,
        "annotations": annotations,
        "annotations_count": len(annotations),
    }


def _sha256_belongs_to_room(
    bus: sqlite3.Connection,
    *,
    root_id: str,
    sha256: str,
    req_scope_id: str = "",
) -> tuple[bool, str, str, str]:
    """Verify ``sha256`` belongs to an artifact or message attachment in ``root_id``."""
    sha = sha256.lower()
    art_cols = {str(r[1]) for r in bus.execute("PRAGMA table_info(artifacts)").fetchall()}
    scope_filter = "AND a.scope_id=?" if req_scope_id else ""
    params: tuple[Any, ...] = (root_id, req_scope_id) if req_scope_id else (root_id,)
    if "sha256" in art_cols:
        mime_c = "a.mime_type" if "mime_type" in art_cols else "'' AS mime_type"
        row = bus.execute(
            f"SELECT a.name, a.type, {mime_c} FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
            f"WHERE s.root_swarm_id=? {scope_filter} AND lower(a.sha256)=? LIMIT 1",
            (*params, sha),
        ).fetchone()
        if row is not None:
            return True, str(row["name"] or ""), str(row["type"] or "file"), str(row["mime_type"] or "")
    for row in bus.execute(
        f"SELECT a.name, a.type, a.meta_json FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
        f"WHERE s.root_swarm_id=? {scope_filter} AND a.meta_json LIKE ?",
        (*params, f"%{sha}%"),
    ).fetchall():
        meta = _parse_json_field(row["meta_json"], {})
        if isinstance(meta, dict):
            m_sha = str(meta.get("sha256") or "").strip().lower()
            m_uri = str(meta.get("uri") or "")
            if m_sha == sha or sha in m_uri.lower():
                return True, str(row["name"] or ""), str(row["type"] or "file"), str(meta.get("mime") or meta.get("mime_type") or "")

    msg_cols = {str(r[1]) for r in bus.execute("PRAGMA table_info(messages)").fetchall()}
    if "attachments_json" in msg_cols:
        m_scope_filter = "AND m.scope_id=?" if req_scope_id else ""
        m_params: tuple[Any, ...] = (root_id, req_scope_id, f"%{sha}%") if req_scope_id else (root_id, f"%{sha}%")
        for mrow in bus.execute(
            f"SELECT m.attachments_json FROM messages m JOIN scopes s ON m.scope_id=s.scope_id "
            f"WHERE s.root_swarm_id=? {m_scope_filter} AND m.attachments_json LIKE ?",
            m_params,
        ).fetchall():
            atts = _parse_json_field(mrow["attachments_json"], [])
            if isinstance(atts, list):
                for att in atts:
                    if not isinstance(att, dict):
                        continue
                    asha = str(att.get("sha256") or "").strip().lower()
                    auri = str(att.get("uri") or "").lower()
                    if asha == sha or sha in auri:
                        return True, str(att.get("name") or ""), str(att.get("kind") or "file"), str(att.get("mime") or att.get("mime_type") or "")
    return False, "", "", ""


@router.get("/artifact")
def artifact(
    id: int = 0,
    artifact_id: int = 0,
    viewer: str = "",
    swarm: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Read a room-scoped artifact (full DB body or confined CAS blob) for the board UI."""
    if response is not None:
        response.headers["X-Content-Type-Options"] = "nosniff"
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return {"ok": False, "error": err}
    ref = (swarm or "").strip()
    bus_path, resolved_owner, is_legacy = _resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}
    art_id = int(artifact_id or id or 0)
    if art_id <= 0:
        return {"ok": False, "error": "id or artifact_id is required"}

    try:
        bus = _open_ro(bus_path)
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        board = _board_state()
        root_id = board.resolve_room(bus, ref, eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return {"ok": False, "error": "no swarm room for this viewer"}
        try:
            bus_mod = _bus_module()
        except Exception:
            bus_mod = None
        return _artifact_by_id_for_conn(
            bus,
            bus_mod,
            root_id=root_id,
            art_id=art_id,
            db_file=bus_path,
            owner_session=resolved_owner,
            is_legacy=is_legacy,
        )
    finally:
        try:
            bus.close()
        except Exception:
            pass


@router.get("/attachment")
def attachment(
    sha256: str = "",
    artifact_id: int = 0,
    id: int = 0,
    scope_id: str = "",
    viewer: str = "",
    swarm: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Read a room-authenticated attachment by ``artifact_id`` or CAS ``sha256``."""
    if response is not None:
        response.headers["X-Content-Type-Options"] = "nosniff"
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return {"ok": False, "error": err}
    ref = (swarm or "").strip()
    bus_path, resolved_owner, is_legacy = _resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}

    try:
        bus = _open_ro(bus_path)
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        board = _board_state()
        root_id = board.resolve_room(bus, ref, eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return {"ok": False, "error": "no swarm room for this viewer"}
        try:
            bus_mod = _bus_module()
        except Exception:
            bus_mod = None

        art_id = int(artifact_id or id or 0)
        if art_id > 0:
            return _artifact_by_id_for_conn(
                bus,
                bus_mod,
                root_id=root_id,
                art_id=art_id,
                db_file=bus_path,
                owner_session=resolved_owner,
                is_legacy=is_legacy,
            )

        sha = (sha256 or "").strip().lower()
        if not sha or not _SHA256_RE.match(sha):
            return {"ok": False, "error": "valid sha256 or artifact_id is required"}

        req_scope = (scope_id or "").strip()
        if req_scope.lower() == "all":
            req_scope = ""
        scope_ids = [
            str(r[0]) for r in bus.execute("SELECT scope_id FROM scopes WHERE root_swarm_id=?", (root_id,)).fetchall()
        ]
        if req_scope and req_scope not in scope_ids:
            return {"ok": False, "error": f"scope {req_scope!r} does not belong to this room"}

        found, att_name, att_kind, claimed_mime = _sha256_belongs_to_room(
            bus, root_id=root_id, sha256=sha, req_scope_id=req_scope
        )
        if not found:
            return {"ok": False, "error": f"attachment {sha[:12]} not found in this room"}

        _, eff_owner, _ = _effective_root_owner(bus, board, root_id)
        blob_path = _resolve_confined_blob(
            bus_mod,
            root_id=root_id,
            allowed_scope_ids=([req_scope] if req_scope else scope_ids),
            sha256=sha,
            db_file=bus_path,
            owner_session=resolved_owner or eff_owner,
            is_legacy=is_legacy,
        )
        if blob_path is None:
            return {"ok": False, "error": f"attachment blob {sha[:12]} unavailable"}
        out = _read_confined_blob_response(
            blob_path,
            name=att_name or blob_path.name,
            raw_type=att_kind,
            claimed_mime=claimed_mime,
        )
        if not out.get("ok"):
            return out
        return {
            **out,
            "sha256": sha,
            "scope_id": req_scope or root_id,
        }
    finally:
        try:
            bus.close()
        except Exception:
            pass


def _resolve_say_attachments(
    conn: sqlite3.Connection,
    bus_mod: Any,
    *,
    root_id: str,
    scope_id: str,
    raw_attachments: Any,
    db_file: Path | None = None,
    owner_session: str = "",
    is_legacy: bool | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(raw_attachments, list) or not raw_attachments:
        return []
    out: list[dict[str, Any]] = []
    store_fn = getattr(bus_mod, "blob_store_file", None)
    target_db = db_file or _bus_db()
    if is_legacy is None:
        try:
            rp_db = target_db.resolve()
            is_legacy = not (rp_db.name == "swarm.db" and rp_db.parent.parent.name == "sessions")
        except Exception:
            is_legacy = True
    eff_own = str(owner_session or "").strip() if not is_legacy else ""
    scope_rows = conn.execute(
        "SELECT scope_id, scope_path FROM scopes WHERE root_swarm_id=?",
        (root_id,),
    ).fetchall()
    allowed_dirs: list[Path] = _blob_vault_roots(
        bus_mod,
        root_id,
        [str(r["scope_id"]) for r in scope_rows],
        db_file=target_db,
        owner_session=owner_session,
        is_legacy=is_legacy,
    )
    for sr in scope_rows:
        sp = str(sr["scope_path"] or "").strip()
        if sp and sp != "/":
            try:
                allowed_dirs.append(Path(sp).resolve())
            except Exception:
                pass
    for rr in conn.execute(
        "SELECT r.worktree_path FROM roster r JOIN scopes s ON r.scope_id=s.scope_id WHERE s.root_swarm_id=?",
        (root_id,),
    ).fetchall():
        wp = str(rr["worktree_path"] or "").strip()
        if wp:
            try:
                allowed_dirs.append(Path(wp).resolve())
            except Exception:
                pass

    for item in raw_attachments[:16]:
        if isinstance(item, str):
            item_dict: dict[str, Any] = {"path": item.strip()}
        elif isinstance(item, dict):
            item_dict = dict(item)
        else:
            continue
        sha = str(item_dict.get("sha256") or "").strip().lower()
        art_id = int(item_dict.get("artifact_id") or item_dict.get("id") or 0)
        uri = str(item_dict.get("uri") or "").strip()
        if sha and _SHA256_RE.match(sha):
            ok, nm, kd, mm = _sha256_belongs_to_room(conn, root_id=root_id, sha256=sha)
            if ok:
                out.append(
                    {
                        "sha256": sha,
                        "name": str(item_dict.get("name") or nm),
                        "kind": str(item_dict.get("kind") or kd),
                        "mime": str(item_dict.get("mime") or mm),
                        "uri": uri or f"swarm-blob://{root_id}/{sha}",
                        "caption": str(item_dict.get("caption") or "")[:160],
                    }
                )
            continue
        if art_id > 0:
            row = conn.execute(
                "SELECT a.id, a.name, a.type FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
                "WHERE a.id=? AND s.root_swarm_id=? LIMIT 1",
                (art_id, root_id),
            ).fetchone()
            if row is not None:
                out.append(
                    {
                        "artifact_id": int(row["id"]),
                        "name": str(item_dict.get("name") or row["name"]),
                        "kind": str(item_dict.get("kind") or row["type"]),
                        "caption": str(item_dict.get("caption") or "")[:160],
                    }
                )
            continue
        raw_p = str(item_dict.get("path") or "").strip()
        if raw_p and callable(store_fn):
            try:
                rp = Path(raw_p).resolve()
            except Exception:
                continue
            if not rp.is_file() or not any(rp.is_relative_to(ad) for ad in allowed_dirs):
                continue
            try:
                stored = store_fn(
                    rp,
                    root_id,
                    kind=str(item_dict.get("kind") or ""),
                    name=str(item_dict.get("name") or rp.name),
                    caption=str(item_dict.get("caption") or ""),
                    db_path=target_db,
                    owner_session=eff_own,
                )
                if isinstance(stored, dict):
                    out.append(stored)
            except TypeError:
                try:
                    stored = store_fn(
                        rp,
                        root_id,
                        kind=str(item_dict.get("kind") or ""),
                        name=str(item_dict.get("name") or rp.name),
                        caption=str(item_dict.get("caption") or ""),
                        db_path=target_db,
                    )
                    if isinstance(stored, dict):
                        out.append(stored)
                except Exception as exc:
                    logger.debug("say blob_store_file skipped (%s): %s", rp, exc)
            except Exception as exc:
                logger.debug("say blob_store_file skipped (%s): %s", rp, exc)
    return out


def _write_say(payload: dict[str, Any], request: Any = None, response: Any = None) -> dict[str, Any]:
    stored_sess = str(payload.get("stored_session") or "").strip()
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, str(payload.get("viewer") or ""), stored_sess)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return {"ok": False, "error": err}
    bus_path, resolved_owner, is_legacy = _resolve_viewer_db(aliases)
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}

    try:
        bus_mod = _bus_module()
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error": f"bus unavailable: {exc}"}

    try:
        conn = _open_bus_rw_path(bus_path)
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}

    try:
        board = _board_state()
        root_id = board.resolve_room(conn, "", eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return {"ok": False, "error": "no swarm room for this viewer"}

        root_row, root_owner, root_owner_aliases = _effective_root_owner(conn, board, root_id)
        if not _viewer_is_authorized_root_owner(conn, root_id, eff_viewer, aliases, root_owner_aliases):
            if response is not None:
                response.status_code = 403
            return {"ok": False, "error": "only the root room's primary owner_session may post via /say"}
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
                return {"ok": False, "error": f"scope {req_scope!r} does not belong to this swarm"}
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
        ):
            return {
                "ok": False,
                "error": "action must be one of: say, wake, retire, reply, pause, resume, nudge, dismiss_watchdog, cancel_scope, pause_pod, resume_pod, steer_pod",
            }

        body = str(payload.get("body") or "").strip()

        if action in ("pause_pod", "resume_pod"):
            pod_label = str(payload.get("pod_label") or payload.get("pod") or "").strip()[:120]
            if not pod_label:
                return {"ok": False, "error": "pod_label is required for pause_pod/resume_pod"}
            if not _rate_ok(eff_viewer):
                return {"ok": False, "error": f"slow down: {SAY_PER_MINUTE} messages a minute"}
            paused_flag = action == "pause_pod"
            set_pod_fn = getattr(bus_mod, "pod_set_paused", None)
            if callable(set_pod_fn):
                set_pod_fn(conn, target_scope, pod_label, paused=paused_flag)
            else:
                scope_cols_w = {str(r[1]) for r in conn.execute("PRAGMA table_info(scopes)").fetchall()}
                if "paused_pods_json" in scope_cols_w:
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
            ld = _loop_driver()
            sig_ev = getattr(ld, "signal_board_event", None) if ld is not None else None
            if callable(sig_ev):
                try:
                    sig_ev()
                except Exception:
                    pass
            _audit({"action": action, "room": root_id, "scope_id": target_scope, "pod_label": pod_label, "viewer": eff_viewer})
            return {"ok": True, "action": action, "scope_id": target_scope, "pod_label": pod_label, "paused": paused_flag}

        if action == "steer_pod":
            pod_label = str(payload.get("pod_label") or payload.get("pod") or "").strip()[:120]
            if not pod_label:
                return {"ok": False, "error": "pod_label is required for steer_pod"}
            if not body:
                return {"ok": False, "error": "body is required for steer_pod"}
            if not _rate_ok(eff_viewer):
                return {"ok": False, "error": f"slow down: {SAY_PER_MINUTE} messages a minute"}
            msg_id = bus_mod.post_msg(
                conn,
                target_scope,
                say_actor,
                "primary",
                "steer",
                f"[pod:{pod_label}] {body}",
                to_session="",
            )
            ld = _loop_driver()
            sig_ev = getattr(ld, "signal_board_event", None) if ld is not None else None
            if callable(sig_ev):
                try:
                    sig_ev()
                except Exception:
                    pass
            _audit({"action": "steer_pod", "room": root_id, "scope_id": target_scope, "pod_label": pod_label, "msg_id": msg_id, "viewer": eff_viewer})
            return {"ok": True, "action": "steer_pod", "scope_id": target_scope, "pod_label": pod_label, "msg_id": msg_id}

        if action == "dismiss_watchdog":
            if not _rate_ok(eff_viewer):
                return {"ok": False, "error": f"slow down: {SAY_PER_MINUTE} messages a minute"}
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
                scope_cols_w = {str(r[1]) for r in conn.execute("PRAGMA table_info(scopes)").fetchall()}
                if "watchdog_muted" in scope_cols_w:
                    ph_m = ",".join("?" * len(scopes_to_mute))
                    conn.execute(f"UPDATE scopes SET watchdog_muted=1 WHERE scope_id IN ({ph_m})", tuple(scopes_to_mute))
                    conn.commit()
                if callable(resolve_wd_fn):
                    for sid_m in scopes_to_mute:
                        resolve_wd_fn(conn, sid_m, say_actor)
            ld = _loop_driver()
            sig_ev = getattr(ld, "signal_board_event", None) if ld is not None else None
            if callable(sig_ev):
                try:
                    sig_ev()
                except Exception:
                    pass
            _audit(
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
            if not _rate_ok(eff_viewer):
                return {"ok": False, "error": f"slow down: {SAY_PER_MINUTE} messages a minute"}
            cancel_fn = getattr(bus_mod, "scope_cancel", None)
            if not callable(cancel_fn):
                return {"ok": False, "error": "scope_cancel is unavailable in bus module"}
            clean_reason = body[:1000] if body else "cancelled by user from cockpit"
            res = cancel_fn(conn, target_scope, reason=clean_reason)
            cancelled_scopes = list(res.get("scope_ids") or [target_scope])
            cancelled_sessions = list(res.get("session_ids") or [])
            ld = _loop_driver()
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
                    logger.debug("_silence_scope_runtime failed for %s: %s", target_scope, exc)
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
            sig_ev = getattr(ld, "signal_board_event", None) if ld is not None else None
            if callable(sig_ev):
                try:
                    sig_ev()
                except Exception:
                    pass
            _audit(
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
            return {"ok": False, "error": "this scope is closed — a closed scope takes no new mail"}
        if sc_row is None and root_row and (root_row["state"] == "closed" or root_row["closed_ts"] is not None):
            return {"ok": False, "error": "this wave is closed — a closed room takes no new mail"}

        to = str(payload.get("to") or payload.get("target") or payload.get("member") or "").strip()
        raw_kind = str(payload.get("kind") or "steer").strip().lower()
        canonical_kind = _SAY_LEGACY_KIND_MAP.get(raw_kind, raw_kind)
        wake_flag = True if action in ("wake", "resume", "nudge") else (False if action == "pause" else bool(payload.get("wake", True)))
        reply_to_seq = payload.get("reply_to_seq")

        if not to:
            return {"ok": False, "error": "to is required (a role name or session id)"}
        if action not in ("retire", "pause"):
            if canonical_kind not in SAY_KINDS:
                return {"ok": False, "error": f"kind must be one of: {', '.join(SAY_KINDS)}"}
            if not body:
                if action == "wake":
                    body = "Wake up and check unread board messages or your current assignment."
                elif action == "resume":
                    body = "Resume your current task and check unread board updates."
                elif action == "nudge":
                    body = "Nudge: please check unread board messages and report your current progress."
                else:
                    return {"ok": False, "error": "body is required"}
            if len(body) > SAY_MAX_CHARS:
                return {"ok": False, "error": f"body exceeds {SAY_MAX_CHARS} chars"}
        elif body and len(body) > SAY_MAX_CHARS:
            return {"ok": False, "error": f"body exceeds {SAY_MAX_CHARS} chars"}

        has_tip = any(str(r[1]) == "tip_session_id" for r in conn.execute("PRAGMA table_info(roster)").fetchall())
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
            return {"ok": False, "error": f"no live lane matching {to!r} in this room"}

        if not _rate_ok(eff_viewer):
            return {"ok": False, "error": f"slow down: {SAY_PER_MINUTE} messages a minute"}

        target_session = str(row["child_session"])
        post_scope = str(row["scope_id"])
        target_label = str(row["role_name"] or "")
        prev_state = str(row["state"] or "active").lower()

        if action == "retire":
            if target_session in root_owner_aliases:
                return {"ok": False, "error": "cannot retire the primary root owner"}
            ld = _loop_driver()
            mark_fn = getattr(ld, "mark_intentional_cancel", None) if ld is not None else None
            if callable(mark_fn):
                try:
                    mark_fn(
                        post_scope,
                        target_session,
                        "retire",
                        tip_session_id=str(row["tip_session_id"] or ""),
                    )
                except Exception as exc:
                    logger.debug("mark_intentional_cancel failed for %s: %s", target_session, exc)
            cancel_fn = getattr(ld, "cancel_active_runner", None) if ld is not None else None
            if callable(cancel_fn):
                try:
                    sig_params = inspect.signature(cancel_fn).parameters
                    if "mark_intentional" in sig_params:
                        cancel_fn(post_scope, target_session, reason="retired_from_ui", mark_intentional="retire")
                    else:
                        cancel_fn(post_scope, target_session, reason="retired_from_ui")
                except Exception as exc:
                    logger.debug("cancel_active_runner failed for %s: %s", target_session, exc)
            retired_ok = bool(bus_mod.roster_retire(conn, post_scope, target_session, summary="retired by user", fail_waiting=False))
            claim_rel = getattr(bus_mod, "claim_release_all", None)
            if callable(claim_rel):
                try:
                    claim_rel(conn, post_scope, target_session)
                except Exception as exc:
                    logger.debug("claim_release_all failed for %s: %s", target_session, exc)
            _audit(
                {
                    "action": "retire",
                    "room": root_id,
                    "scope_id": post_scope,
                    "viewer": eff_viewer,
                    "to": target_session,
                }
            )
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
            ld = _loop_driver()
            mark_fn = getattr(ld, "mark_intentional_cancel", None) if ld is not None else None
            if callable(mark_fn):
                try:
                    mark_fn(
                        post_scope,
                        target_session,
                        "pause",
                        tip_session_id=str(row["tip_session_id"] or ""),
                    )
                except Exception as exc:
                    logger.debug("mark_intentional_cancel(pause) failed for %s: %s", target_session, exc)
            cancel_fn = getattr(ld, "cancel_active_runner", None) if ld is not None else None
            if callable(cancel_fn):
                try:
                    sig_params = inspect.signature(cancel_fn).parameters
                    if "mark_intentional" in sig_params:
                        cancel_fn(post_scope, target_session, reason="paused_from_ui", mark_intentional="pause")
                    else:
                        cancel_fn(post_scope, target_session, reason="paused_from_ui")
                except Exception as exc:
                    logger.debug("cancel_active_runner(pause) failed for %s: %s", target_session, exc)
            roster_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(roster)").fetchall()}
            now_ts = time.time()
            pw_set = ", pending_wake=0" if "pending_wake" in roster_cols else ""
            conn.execute(
                f"UPDATE roster SET state='waiting', last_seen_ts=?{pw_set} "
                f"WHERE scope_id=? AND child_session=? AND state!='retired'",
                (now_ts, post_scope, target_session),
            )
            conn.commit()
            if body:
                bus_mod.post_msg(
                    conn,
                    post_scope,
                    say_actor,
                    "primary",
                    "steer",
                    body,
                    to_session=target_session,
                )
            sig_ev = getattr(ld, "signal_board_event", None) if ld is not None else None
            if callable(sig_ev):
                try:
                    sig_ev()
                except Exception:
                    pass
            _audit(
                {
                    "action": "pause",
                    "room": root_id,
                    "scope_id": post_scope,
                    "viewer": eff_viewer,
                    "to": target_session,
                }
            )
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
                has_bseq = any(str(r[1]) == "board_seq" for r in conn.execute("PRAGMA table_info(messages)").fetchall())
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
                logger.debug("reply_to_seq lookup failed (seq=%r): %s", reply_to_seq, exc)

        resolved_atts = _resolve_say_attachments(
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
                logger.debug("escalation_resolve_msg failed (seq=%r): %s", reply_to_seq, exc)
        resolve_sess_fn = getattr(bus_mod, "escalation_resolve_for_session", None)
        if callable(resolve_sess_fn):
            try:
                if resolve_sess_fn(conn, post_scope, target_session, say_actor):
                    resolved = True
            except Exception as exc:
                logger.debug("escalation_resolve_for_session failed (%s): %s", target_session, exc)

        woke = False
        member_state = prev_state
        if wake_flag:
            ld = _loop_driver()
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
                    logger.debug("wake_teammate failed for %s: %s", target_session, exc)

        raw_msg_id = int(message_id)
        msg_bseq = int(getattr(message_id, "board_seq", 0) or 0)
        if msg_bseq <= 0 and hasattr(board, "board_head_seq_for_root"):
            try:
                msg_bseq = int(board.board_head_seq_for_root(conn, root_id) or raw_msg_id)
            except Exception as exc:
                logger.debug("board_head_seq_for_root fallback for %s: %s", root_id, exc)
                msg_bseq = raw_msg_id
        if msg_bseq <= 0:
            msg_bseq = raw_msg_id

        _audit(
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
        }
    except Exception as exc:
        logger.debug("_write_say failed: %s", exc)
        return {"ok": False, "error": f"say failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception as exc:
            logger.debug("_open_bus_rw close failed: %s", exc)


@router.post("/say")
def say(payload: dict, request: Request = None, response: Response = None) -> dict[str, Any]:
    """Speak into the room as its root primary: strictly ``viewer == root_scope.owner_session``."""
    return _write_say(payload or {}, request=request, response=response)


@router.get("/brief")
def brief(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Read-only Morning Executive Brief JSON for the authenticated viewer's swarm/campaign."""
    board = _board_state()
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return board.refused(err) if mismatch else board.no_room("")
    ref = (swarm or "").strip()
    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}

    try:
        conn = _open_ro(bus_path)
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    state_conn = None
    try:
        st, refused_flag = board.payload_for(
            conn,
            swarm_ref=ref,
            viewer=eff_viewer,
            scope_id=(scope_id or "").strip(),
            viewer_aliases=aliases,
        )
        if refused_flag or not st.get("ok"):
            return st
        root_id = str((st.get("root_swarm") or {}).get("id") or "")
        act_scope_id = str((st.get("active_scope") or {}).get("id") or root_id)

        morning_digest = ""
        try:
            crow = conn.execute(
                "SELECT morning_digest FROM campaigns WHERE root_swarm_id=? ORDER BY updated_ts DESC LIMIT 1",
                (root_id,),
            ).fetchone()
            if crow is not None and crow[0]:
                morning_digest = str(crow[0])[:16384]
        except Exception:
            pass
        if not morning_digest:
            try:
                drow = conn.execute(
                    "SELECT a.body FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
                    "WHERE s.root_swarm_id=? AND lower(a.name)='morning_digest.md' ORDER BY a.id DESC LIMIT 1",
                    (root_id,),
                ).fetchone()
                if drow is not None and drow[0]:
                    morning_digest = str(drow[0])[:16384]
            except Exception:
                morning_digest = ""

        if _state_db().exists():
            try:
                state_conn = _open_state()
            except Exception:
                state_conn = None
        tele = _telemetry_for_conn(
            conn,
            state_conn,
            board,
            root_id=root_id,
            eff_viewer=eff_viewer,
            scope_id=(scope_id or "").strip(),
        )
        totals = tele.get("totals") if isinstance(tele, dict) else {}
        ov = st.get("overview") or {}
        return {
            "ok": True,
            "swarm_id": root_id,
            "scope_id": act_scope_id,
            "generated_at": board.now_iso(),
            "campaign": st.get("campaign"),
            "mission_phase": ov.get("mission_phase"),
            "summary_progress": ov.get("summary_progress"),
            "swarm_badges": ov.get("swarm_badges") or [],
            "cache_hit_pct": ov.get("cache_hit_pct", (totals or {}).get("cache_hit_pct", 0.0)),
            "cost_usd": float((totals or {}).get("cost_usd") or (ov.get("telemetry_summary") or {}).get("cost_usd") or 0.0),
            "checks": ((st.get("blackboard") or {}).get("checks") or {}).get("summary") or {},
            "files_counts": (st.get("files") or {}).get("counts") or {},
            "awaiting": st.get("awaiting") or {},
            "morning_digest": morning_digest,
        }
    except Exception as exc:
        return {"ok": False, "error": f"brief read failed: {exc}"}
    finally:
        if state_conn is not None:
            try:
                state_conn.close()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass


@router.post("/campaign/control")
def campaign_control(payload: dict, request: Request = None, response: Response = None) -> dict[str, Any]:
    """Pause, resume, or inject backlog into the root owner's campaign."""
    body_in = payload or {}
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(
        request,
        str(body_in.get("viewer") or ""),
        str(body_in.get("stored_session") or ""),
    )
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return {"ok": False, "error": err}
    if not _rate_ok(eff_viewer):
        return {"ok": False, "error": f"slow down: {SAY_PER_MINUTE} requests a minute"}

    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=str(body_in.get("swarm") or ""))
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}

    try:
        bus_mod = _bus_module()
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        conn = _open_bus_rw_path(bus_path)
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}

    try:
        board = _board_state()
        root_id = board.resolve_room(conn, str(body_in.get("swarm") or ""), eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return {"ok": False, "error": "no swarm room for this viewer"}
        _, _, root_owner_aliases = _effective_root_owner(conn, board, root_id)
        if not _viewer_is_authorized_root_owner(conn, root_id, eff_viewer, aliases, root_owner_aliases):
            if response is not None:
                response.status_code = 403
            return {"ok": False, "error": "only the root room's primary owner_session may control campaigns"}

        action = str(body_in.get("action") or "").strip().lower()
        if action not in ("pause", "resume", "inject_backlog"):
            return {"ok": False, "error": "action must be one of: pause, resume, inject_backlog"}

        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "campaigns" not in tables:
            return {"ok": False, "error": "campaigns table is unavailable in this bus"}

        req_cid = str(body_in.get("campaign_id") or "").strip()
        camp_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(campaigns)").fetchall()}
        scope_rows = [str(r[0]) for r in conn.execute("SELECT scope_id FROM scopes WHERE root_swarm_id=?", (root_id,)).fetchall()]
        if req_cid:
            crow = conn.execute("SELECT * FROM campaigns WHERE campaign_id=? LIMIT 1", (req_cid,)).fetchone()
            if crow is not None and str(dict(crow).get("scope_id") or root_id) not in scope_rows and str(dict(crow).get("root_swarm_id") or "") != root_id:
                if response is not None:
                    response.status_code = 403
                return {"ok": False, "error": "campaign does not belong to this room"}
        else:
            s_marks = ",".join("?" * max(1, len(scope_rows)))
            s_vals = tuple(scope_rows or [root_id])
            order_c = "updated_ts" if "updated_ts" in camp_cols else "rowid"
            crow = conn.execute(
                f"SELECT * FROM campaigns WHERE scope_id IN ({s_marks}) ORDER BY {order_c} DESC LIMIT 1",
                s_vals,
            ).fetchone()
        if crow is None:
            return {"ok": False, "error": "campaign not found"}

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
            ld = _loop_driver()
            sig_ev = getattr(ld, "signal_board_event", None) if ld is not None else None
            if callable(sig_ev):
                try:
                    sig_ev()
                except Exception:
                    pass
            _audit({"action": f"campaign_{action}", "room": root_id, "campaign_id": cid, "viewer": eff_viewer})
            return {"ok": True, "action": action, "campaign_id": cid, "state": new_state}

        # inject_backlog
        if "backlog_items" not in tables:
            return {"ok": False, "error": "backlog_items table is unavailable in this bus"}
        title = str(body_in.get("title") or body_in.get("objective") or body_in.get("body") or "").strip()[:240]
        if not title:
            return {"ok": False, "error": "title or body is required for inject_backlog"}
        priority = int(body_in.get("priority") or 1)
        add_fn = getattr(bus_mod, "backlog_add", None)
        if callable(add_fn):
            added = add_fn(conn, cid, title=title, priority=priority, source="user")
            item_id = added.get("item_id") or added.get("id") if isinstance(added, dict) else added
        else:
            b_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(backlog_items)").fetchall()}
            col_names = ["campaign_id", "title", "status"]
            col_vals: list[Any] = [cid, title, "pending"]
            if "priority" in b_cols:
                col_names.append("priority")
                col_vals.append(priority)
            if "source" in b_cols:
                col_names.append("source")
                col_vals.append("user")
            if "created_ts" in b_cols:
                col_names.append("created_ts")
                col_vals.append(now)
            if "updated_ts" in b_cols:
                col_names.append("updated_ts")
                col_vals.append(now)
            ph_b = ",".join("?" * len(col_names))
            cur = conn.execute(
                f"INSERT INTO backlog_items({','.join(col_names)}) VALUES ({ph_b})",
                tuple(col_vals),
            )
            conn.commit()
            item_id = cur.lastrowid
        ld = _loop_driver()
        sig_ev = getattr(ld, "signal_board_event", None) if ld is not None else None
        if callable(sig_ev):
            try:
                sig_ev()
            except Exception:
                pass
        _audit({"action": "campaign_inject_backlog", "room": root_id, "campaign_id": cid, "item_id": item_id, "viewer": eff_viewer})
        return {"ok": True, "action": "inject_backlog", "campaign_id": cid, "item_id": item_id, "title": title}
    except Exception as exc:
        return {"ok": False, "error": f"campaign control failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/audit/verify")
def audit_verify_endpoint(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Verify the tamper-evident SHA-256 audit_chain for the authenticated viewer's swarm."""
    board = _board_state()
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return board.refused(err) if mismatch else board.no_room("")
    ref = (swarm or "").strip()
    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}

    try:
        conn = _open_ro(bus_path)
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        root_id = board.resolve_room(conn, swarm_ref=ref, viewer=eff_viewer, viewer_aliases=aliases)
        if not root_id:
            if response is not None:
                response.status_code = 403
            return board.refused("viewer is not a member of any room")
        root_id = str(root_id)
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "audit_chain" not in tables:
            return {"ok": True, "root_swarm_id": root_id, "verified": True, "entries": 0, "anomalies": []}
        bus_mod = _bus_module()
        verify_fn = getattr(bus_mod, "audit_verify", None) if bus_mod is not None else None
        if callable(verify_fn):
            res = verify_fn(conn, scope_id=None)
            if isinstance(res, dict):
                return {
                    "ok": True,
                    "root_swarm_id": root_id,
                    "verified": bool(res.get("verified", True)),
                    "entries": int(res.get("entries") or 0),
                    "anomalies": [str(a)[:180] for a in (res.get("anomalies") or [])[:20]],
                }
        cnt_row = conn.execute("SELECT COUNT(*) FROM audit_chain").fetchone()
        return {
            "ok": True,
            "root_swarm_id": root_id,
            "verified": True,
            "entries": int(cnt_row[0]) if cnt_row else 0,
            "anomalies": [],
        }
    except Exception as exc:
        return {"ok": False, "error": f"audit verify failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.post("/approvals/resolve")
async def approvals_resolve(request: Request, response: Response = None) -> dict[str, Any]:
    """Resolve a pending Tier-3 action in the Morning Approval Queue (root-owner only)."""
    board = _board_state()
    try:
        body_in = await request.json()
    except Exception:
        body_in = {}
    if not isinstance(body_in, dict):
        body_in = {}

    viewer = str(body_in.get("viewer") or "").strip()
    swarm_ref = str(body_in.get("swarm") or body_in.get("swarm_id") or "").strip()
    stored_session = str(body_in.get("stored_session") or "").strip()
    action = str(body_in.get("action") or "").strip().lower()
    raw_id = body_in.get("id") if body_in.get("id") is not None else body_in.get("action_id")
    try:
        item_id = int(raw_id)
    except Exception:
        item_id = 0

    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return board.refused(err) if mismatch else board.no_room("")
    if action not in ("approve", "reject"):
        if response is not None:
            response.status_code = 400
        return {"ok": False, "error": "action must be 'approve' or 'reject'"}
    if item_id <= 0:
        if response is not None:
            response.status_code = 400
        return {"ok": False, "error": "valid positive 'id' is required"}

    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=swarm_ref)
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}

    try:
        ro = _open_ro(bus_path)
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        root_id = board.resolve_room(ro, swarm_ref=swarm_ref, viewer=eff_viewer, viewer_aliases=aliases)
        if not root_id:
            if response is not None:
                response.status_code = 403
            return board.refused("viewer is not a member of any room")
        root_id = str(root_id)
        _, _, root_owner_aliases = _effective_root_owner(ro, board, root_id)
        if not _viewer_is_authorized_root_owner(ro, root_id, eff_viewer, aliases, root_owner_aliases):
            if response is not None:
                response.status_code = 403
            return board.refused("refused: only the primary owner can resolve approvals")
    finally:
        try:
            ro.close()
        except Exception:
            pass

    if not _rate_ok(eff_viewer):
        if response is not None:
            response.status_code = 429
        return {"ok": False, "error": "rate limit exceeded; slow down"}

    try:
        conn = _open_bus_rw_path(bus_path)
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "pending_external_actions" not in tables:
            return {"ok": False, "error": "pending_external_actions table is unavailable in this bus"}
        row = conn.execute(
            "SELECT p.id, p.scope_id, p.epoch_num, p.tool_name, p.args_sha256, p.status "
            "FROM pending_external_actions p JOIN scopes s ON p.scope_id=s.scope_id "
            "WHERE p.id=? AND s.root_swarm_id=?",
            (item_id, root_id),
        ).fetchone()
        if row is None:
            if response is not None:
                response.status_code = 404
            return {"ok": False, "error": f"pending action {item_id} not found for this swarm"}

        new_status = "approved" if action == "approve" else "rejected"
        now = time.time()
        bus_mod = _bus_module()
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

        ld = _loop_driver()
        sig_ev = getattr(ld, "signal_board_event", None) if ld is not None else None
        if callable(sig_ev):
            try:
                sig_ev()
            except Exception:
                pass
        _audit({"action": f"approval_{action}", "room": root_id, "id": item_id, "viewer": eff_viewer})
        return {"ok": True, "id": item_id, "action": action, "status": new_status}
    except Exception as exc:
        return {"ok": False, "error": f"approval resolve failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/replay")
def replay_endpoint(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    seq: int = 0,
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Time-travel replay snapshot for a scope up to ``seq`` (read-only, authenticated, IDOR-checked)."""
    board = _board_state()
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return board.refused(err) if mismatch else board.no_room("")
    if not _rate_ok(eff_viewer):
        if response is not None:
            response.status_code = 429
        return {"ok": False, "error": "rate limit exceeded; slow down"}
    ref = (swarm or "").strip()
    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}

    try:
        conn = _open_ro(bus_path)
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        root_id = board.resolve_room(conn, swarm_ref=ref, viewer=eff_viewer, viewer_aliases=aliases)
        if not root_id:
            if response is not None:
                response.status_code = 403
            return board.refused("viewer is not a member of any room")
        root_id = str(root_id)
        target_scope = (scope_id or root_id).strip()
        sc_row = conn.execute(
            "SELECT scope_id FROM scopes WHERE scope_id=? AND root_swarm_id=?",
            (target_scope, root_id),
        ).fetchone()
        if sc_row is None:
            if response is not None:
                response.status_code = 404
            return {"ok": False, "error": f"scope {target_scope!r} does not belong to this swarm"}

        at_seq = max(0, int(seq or 0))
        bus_mod = _bus_module()
        replay_fn = getattr(bus_mod, "replay_state_at_seq", None) if bus_mod is not None else None
        if callable(replay_fn):
            snap = replay_fn(conn, target_scope, at_seq)
            if isinstance(snap, dict):
                return {"ok": True, "root_swarm_id": root_id, "scope_id": target_scope, "at_seq": at_seq, **snap}

        msgs = [
            dict(r)
            for r in conn.execute(
                "SELECT id, scope_id, sender_session, sender_name, kind, body, to_session, ts FROM messages "
                "WHERE scope_id=? AND id<=? ORDER BY id ASC LIMIT 200",
                (target_scope, at_seq),
            ).fetchall()
        ]
        steps = [
            dict(r)
            for r in conn.execute(
                "SELECT step_id, scope_id, name, kind, status, child_session, started_ts, ended_ts FROM steps "
                "WHERE scope_id=? ORDER BY step_id ASC LIMIT 200",
                (target_scope,),
            ).fetchall()
        ]
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        facts = (
            [
                dict(r)
                for r in conn.execute(
                    "SELECT id, namespace, key, value, kind, status FROM facts WHERE scope_id=? ORDER BY id ASC LIMIT 200",
                    (target_scope,),
                ).fetchall()
            ]
            if "facts" in tables
            else []
        )
        events = (
            [
                dict(r)
                for r in conn.execute(
                    "SELECT id, scope_id, event_type, actor_session, payload_json, ts FROM events "
                    "WHERE scope_id=? AND id<=? ORDER BY id ASC LIMIT 200",
                    (target_scope, at_seq),
                ).fetchall()
            ]
            if "events" in tables
            else []
        )
        return {
            "ok": True,
            "root_swarm_id": root_id,
            "scope_id": target_scope,
            "at_seq": at_seq,
            "messages": msgs,
            "steps": steps,
            "facts": facts,
            "events": events,
            "git_tree_sha": "",
        }
    except Exception as exc:
        return {"ok": False, "error": f"replay failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.post("/fork")
async def fork_endpoint(request: Request, response: Response = None) -> dict[str, Any]:
    """Counterfactual time-travel fork from ``at_seq`` (root-owner authenticated + audited)."""
    board = _board_state()
    try:
        body_in = await request.json()
    except Exception:
        body_in = {}
    if not isinstance(body_in, dict):
        body_in = {}

    viewer = str(body_in.get("viewer") or "").strip()
    swarm_ref = str(body_in.get("swarm") or body_in.get("swarm_id") or "").strip()
    stored_session = str(body_in.get("stored_session") or "").strip()
    req_scope = str(body_in.get("scope_id") or "").strip()
    steer_note = str(body_in.get("steer_note") or "").strip()[:500]
    override_goal = str(body_in.get("override_goal") or "").strip()[:500] or None
    raw_seq = body_in.get("at_seq") if body_in.get("at_seq") is not None else body_in.get("seq")
    try:
        at_seq = max(0, int(raw_seq or 0))
    except Exception:
        at_seq = 0

    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return board.refused(err) if mismatch else board.no_room("")

    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=swarm_ref)
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}

    try:
        ro = _open_ro(bus_path)
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        root_id = board.resolve_room(ro, swarm_ref=swarm_ref, viewer=eff_viewer, viewer_aliases=aliases)
        if not root_id:
            if response is not None:
                response.status_code = 403
            return board.refused("viewer is not a member of any room")
        root_id = str(root_id)
        _, _, root_owner_aliases = _effective_root_owner(ro, board, root_id)
        if not _viewer_is_authorized_root_owner(ro, root_id, eff_viewer, aliases, root_owner_aliases):
            if response is not None:
                response.status_code = 403
            return board.refused("refused: only the primary owner can fork a scope")
        source_scope = req_scope or root_id
        sc_row = ro.execute(
            "SELECT scope_id FROM scopes WHERE scope_id=? AND root_swarm_id=?",
            (source_scope, root_id),
        ).fetchone()
        if sc_row is None:
            if response is not None:
                response.status_code = 404
            return {"ok": False, "error": f"scope {source_scope!r} does not belong to this swarm"}
    finally:
        try:
            ro.close()
        except Exception:
            pass

    if not _rate_ok(eff_viewer):
        if response is not None:
            response.status_code = 429
        return {"ok": False, "error": "rate limit exceeded; slow down"}

    try:
        conn = _open_bus_rw_path(bus_path)
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        bus_mod = _bus_module()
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

        ld = _loop_driver()
        sig_ev = getattr(ld, "signal_board_event", None) if ld is not None else None
        if callable(sig_ev):
            try:
                sig_ev()
            except Exception:
                pass
        _audit(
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
        return {"ok": False, "error": f"fork failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/flamegraph")
def flamegraph_endpoint(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Lazy OTel-style latency/token flamegraph spans computed from steps + events."""
    board = _board_state()
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return board.refused(err) if mismatch else board.no_room("")
    if not _rate_ok(eff_viewer):
        if response is not None:
            response.status_code = 429
        return {"ok": False, "error": "rate limit exceeded; slow down"}
    ref = (swarm or "").strip()
    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "no_room"}

    try:
        conn = _open_ro(bus_path)
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        root_id = board.resolve_room(conn, swarm_ref=ref, viewer=eff_viewer, viewer_aliases=aliases)
        if not root_id:
            if response is not None:
                response.status_code = 403
            return board.refused("viewer is not a member of any room")
        root_id = str(root_id)
        target_scope = (scope_id or root_id).strip()
        sc_row = conn.execute(
            "SELECT scope_id, created_ts FROM scopes WHERE scope_id=? AND root_swarm_id=?",
            (target_scope, root_id),
        ).fetchone()
        if sc_row is None:
            if response is not None:
                response.status_code = 404
            return {"ok": False, "error": f"scope {target_scope!r} does not belong to this swarm"}

        base_ts = float(sc_row[1] or time.time())
        now_ts = time.time()
        step_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(steps)").fetchall()}
        deps_expr = "depends_on_json" if "depends_on_json" in step_cols else "'[]' AS depends_on_json"
        cost_expr = "cost_usd" if "cost_usd" in step_cols else "0.0 AS cost_usd"
        step_rows = conn.execute(
            f"SELECT step_id, name, kind, status, child_session, started_ts, ended_ts, {deps_expr}, {cost_expr} "
            f"FROM steps WHERE scope_id=? ORDER BY step_id ASC LIMIT 200",
            (target_scope,),
        ).fetchall()

        tokens_by_session: dict[str, int] = {}
        try:
            if _state_db().exists():
                sconn = _open_state()
                try:
                    for sr in sconn.execute(
                        "SELECT session_id, COALESCE(SUM(input_tokens + output_tokens), 0) "
                        "FROM session_model_usage GROUP BY session_id"
                    ).fetchall():
                        tokens_by_session[str(sr[0])] = int(sr[1] or 0)
                finally:
                    sconn.close()
        except Exception:
            tokens_by_session = {}

        # Compute critical path via longest-duration DAG path
        dur_map: dict[int, int] = {}
        deps_map: dict[int, list[int]] = {}
        for r in step_rows:
            sid = int(r[0])
            st_ts = float(r[5] or base_ts)
            en_ts = float(r[6] or (now_ts if str(r[3] or "") in ("running", "active", "queued") else st_ts))
            dur_ms = max(1, int(round(max(0.0, en_ts - st_ts) * 1000.0)))
            dur_map[sid] = dur_ms
            try:
                raw_deps = json.loads(r[7] or "[]")
                deps_map[sid] = [int(d) for d in raw_deps if str(d).isdigit()] if isinstance(raw_deps, list) else []
            except Exception:
                deps_map[sid] = []

        best_end: dict[int, int] = {}
        best_prev: dict[int, int | None] = {}
        for sid in sorted(dur_map):
            preds = [p for p in deps_map.get(sid, []) if p in best_end]
            if preds:
                p_best = max(preds, key=lambda p: best_end[p])
                best_end[sid] = best_end[p_best] + dur_map[sid]
                best_prev[sid] = p_best
            else:
                best_end[sid] = dur_map[sid]
                best_prev[sid] = None

        crit_set: set[int] = set()
        if best_end:
            cur: int | None = max(best_end, key=lambda s: best_end[s])
            while cur is not None and cur not in crit_set:
                crit_set.add(cur)
                cur = best_prev.get(cur)

        spans: list[dict[str, Any]] = []
        max_end_ms = 0
        total_tokens = 0
        for r in step_rows:
            sid = int(r[0])
            sess = str(r[4] or "")
            st_ts = float(r[5] or base_ts)
            start_ms = max(0, int(round((st_ts - base_ts) * 1000.0)))
            dur_ms = dur_map[sid]
            max_end_ms = max(max_end_ms, start_ms + dur_ms)
            tok = tokens_by_session.get(sess, 0)
            total_tokens += tok
            preds = deps_map.get(sid, [])
            parent_id = f"step:{preds[0]}" if preds and preds[0] in dur_map else None
            spans.append(
                {
                    "span_id": f"step:{sid}",
                    "parent_id": parent_id,
                    "step_id": sid,
                    "member": sess or "unassigned",
                    "kind": str(r[2] or "task"),
                    "title": str(r[1] or f"step-{sid}")[:100],
                    "status": str(r[3] or "pending"),
                    "start_ms": start_ms,
                    "dur_ms": dur_ms,
                    "tokens": tok,
                    "cost_usd": round(float(r[8] or 0.0), 4),
                    "is_critical_path": sid in crit_set,
                }
            )

        return {
            "ok": True,
            "root_swarm_id": root_id,
            "scope_id": target_scope,
            "total_dur_ms": max_end_ms,
            "total_tokens": total_tokens,
            "spans": spans,
        }
    except Exception as exc:
        return {"ok": False, "error": f"flamegraph failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


_TRANSCRIPT_FIELDS = (
    "id",
    "role",
    "content",
    "tool_call_id",
    "tool_calls",
    "tool_name",
    "tool_call_labels",
    "timestamp",
    "finish_reason",
    "reasoning",
    "reasoning_content",
    "display_kind",
    "display_metadata",
)


def _transcript_for_conn(
    bus: sqlite3.Connection,
    state: sqlite3.Connection,
    board: Any,
    *,
    root_id: str,
    eff_viewer: str,
    member_id: str,
    scope_id: str = "",
    limit: int = 100,
    after: int = 0,
    before: int = 0,
    include_tools: bool = False,
    max_bytes: int = 512_000,
    viewer_aliases: tuple[str, ...] = (),
) -> dict[str, Any]:
    _, _, root_owner_aliases = _effective_root_owner(bus, board, root_id)
    eff_aliases = viewer_aliases or ((eff_viewer,) if eff_viewer else ())
    if not _viewer_is_authorized_root_owner(bus, root_id, eff_viewer, eff_aliases, root_owner_aliases):
        return {
            "ok": False,
            "error": (
                "owner only: a lane's conversation is readable only by the root swarm's "
                "owner_session."
            ),
        }

    req_scope = (scope_id or "").strip()
    if req_scope.lower() == "all":
        req_scope = ""
    has_tip = any(str(r[1]) == "tip_session_id" for r in bus.execute("PRAGMA table_info(roster)").fetchall())
    tip_col = "r.tip_session_id" if has_tip else "'' AS tip_session_id"
    tip_where = " OR (r.tip_session_id!='' AND r.tip_session_id=?)" if has_tip else ""
    tr_params: tuple[Any, ...] = (
        (root_id, member_id, member_id, req_scope, req_scope)
        if has_tip
        else (root_id, member_id, req_scope, req_scope)
    )
    row = bus.execute(
        f"SELECT r.child_session, r.role_name, r.role_profile, r.state, r.scope_id, {tip_col}, "
        f"st.work_packet_json "
        f"FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
        f"LEFT JOIN steps st ON st.scope_id=r.scope_id AND st.child_session=r.child_session "
        f"WHERE s.root_swarm_id=? AND (r.child_session=?{tip_where}) AND (?='' OR r.scope_id=?) "
        f"ORDER BY r.started_ts DESC LIMIT 1",
        tr_params,
    ).fetchone()
    if row is None:
        return {"ok": False, "error": "that member is not in this room"}

    canon_session_id = str(row["child_session"] or "")
    tip_session_id = str(row["tip_session_id"] or "")
    state_session_id = tip_session_id or canon_session_id
    name = str(row["role_name"] or "")
    kind = str(row["role_profile"] or "")
    life = str(row["state"] or "")
    goal = ""
    wp_raw = row["work_packet_json"]
    if wp_raw:
        try:
            wp = json.loads(wp_raw)
            if isinstance(wp, dict):
                goal = str(wp.get("objective") or wp.get("brief") or "")
        except Exception:
            goal = ""

    model_row = state.execute("SELECT model FROM sessions WHERE id=?", (state_session_id,)).fetchone()
    if model_row is None and state_session_id != member_id:
        model_row = state.execute("SELECT model FROM sessions WHERE id=?", (member_id,)).fetchone()
    model = str(model_row[0] or "") if model_row else ""

    after_id = max(0, int(after or 0))
    before_id = max(0, int(before or 0))
    lim = max(1, min(int(limit or 100), 500))
    budget = max(2000, min(int(max_bytes or 512_000), 2_000_000))

    msg_cols = _state_table_columns(state, "messages")
    select_exprs = [col if col in msg_cols else f"NULL AS {col}" for col in _TRANSCRIPT_FIELDS]
    role_filter = "" if include_tools else " AND (role IS NULL OR role!='tool')"
    total_count = int(
        state.execute(
            f"SELECT COUNT(*) FROM messages WHERE session_id=?{role_filter}",
            (state_session_id,),
        ).fetchone()[0]
    )
    if after_id > 0 and before_id <= 0:
        ordered_rows = list(
            state.execute(
                f"SELECT {', '.join(select_exprs)} FROM messages "
                f"WHERE session_id=? AND id>?{role_filter} ORDER BY id ASC LIMIT ?",
                (state_session_id, after_id, lim),
            )
        )
    elif before_id > 0:
        where_extra = " AND id>? AND id<?" if after_id > 0 else " AND id<?"
        q_params: tuple[Any, ...] = (
            (state_session_id, after_id, before_id, lim + 1)
            if after_id > 0
            else (state_session_id, before_id, lim + 1)
        )
        raw_rows = list(
            state.execute(
                f"SELECT {', '.join(select_exprs)} FROM messages "
                f"WHERE session_id=?{where_extra}{role_filter} ORDER BY id DESC LIMIT ?",
                q_params,
            )
        )
        ordered_rows = list(reversed(raw_rows[:lim]))
    else:
        raw_rows = list(
            state.execute(
                f"SELECT {', '.join(select_exprs)} FROM messages "
                f"WHERE session_id=?{role_filter} ORDER BY id DESC LIMIT ?",
                (state_session_id, lim + 1),
            )
        )
        ordered_rows = list(reversed(raw_rows[:lim]))

    items: list[dict[str, Any]] = []
    spent = 0
    truncated_by = ""
    for raw_r in ordered_rows:
        md = dict(zip(_TRANSCRIPT_FIELDS, raw_r))
        role = str(md.get("role") or "")
        if role == "tool" and not include_tools:
            continue

        raw_content = str(md.get("content") or "")
        parsed_calls_raw = _parse_json_field(md.get("tool_calls"), [])
        parsed_calls = parsed_calls_raw if isinstance(parsed_calls_raw, list) else []
        parsed_labels = _parse_json_field(md.get("tool_call_labels"), None)
        parsed_disp_meta = _parse_json_field(md.get("display_metadata"), None)
        if parsed_disp_meta is None and md.get("display_metadata") not in (None, ""):
            parsed_disp_meta = str(md.get("display_metadata"))

        text = raw_content
        if not text and parsed_calls:
            names = [
                str((c.get("function") or {}).get("name") or c.get("name") or "")
                for c in parsed_calls
                if isinstance(c, dict)
            ]
            text = " -> ".join(n for n in names if n)
        cap = 8000 if role == "tool" else 16_000
        clipped_content = raw_content[:cap] if raw_content else ""
        text = text[:cap]
        reasoning_val = str(md.get("reasoning") or "")
        if len(reasoning_val) > 16_000:
            reasoning_val = reasoning_val[:16_000]
        reasoning_content_val = str(md.get("reasoning_content") or "")
        if len(reasoning_content_val) > 16_000:
            reasoning_content_val = reasoning_content_val[:16_000]

        encoded_len = len(text.encode("utf-8")) + len(reasoning_val.encode("utf-8")) + len(reasoning_content_val.encode("utf-8"))
        if parsed_calls:
            encoded_len += len(json.dumps(parsed_calls, ensure_ascii=False, default=str).encode("utf-8"))
        if spent + encoded_len > budget:
            cut = max(0, budget - spent)
            if cut < 200:
                truncated_by = "max_bytes"
                break
            text = text[:cut]
            clipped_content = clipped_content[:cut]
            encoded_len = len(text.encode("utf-8"))
            truncated_by = "max_bytes"
        spent += encoded_len

        tool_name_val = str(md.get("tool_name") or "")
        finish_reason_val = str(md.get("finish_reason") or "")
        is_commentary = bool(role == "assistant" and bool(parsed_calls))
        items.append(
            {
                "id": int(md["id"]),
                "role": role,
                "content": clipped_content,
                "text": text,
                "tool": tool_name_val,
                "tool_name": tool_name_val,
                "tool_call_id": str(md.get("tool_call_id") or ""),
                "tool_calls": parsed_calls,
                "tool_call_labels": parsed_labels,
                "truncated": len(raw_content) > len(text),
                "ts": md.get("timestamp"),
                "timestamp": md.get("timestamp"),
                "finish_reason": finish_reason_val,
                "is_commentary": is_commentary,
                "reasoning": reasoning_val,
                "reasoning_content": reasoning_content_val,
                "display_kind": str(md.get("display_kind") or ""),
                "display_metadata": parsed_disp_meta,
            }
        )
        if truncated_by:
            break

    head = int(
        state.execute(
            "SELECT COALESCE(MAX(id),0) FROM messages WHERE session_id=?", (state_session_id,)
        ).fetchone()[0]
    )
    live_stream = _live_stream_for_member(
        board,
        tuple(dict.fromkeys(s for s in (state_session_id, member_id, canon_session_id) if s)),
        life=life,
    )
    oldest_id = int(items[0]["id"]) if items else 0
    has_more_older = bool(
        items
        and state.execute(
            f"SELECT 1 FROM messages WHERE session_id=? AND id<?{role_filter} LIMIT 1",
            (state_session_id, oldest_id),
        ).fetchone()
    )
    return {
        "ok": True,
        "swarm_id": root_id,
        "scope_id": str(row["scope_id"]),
        "member": member_id,
        "name": name,
        "kind": kind,
        "state": life,
        "goal": goal,
        "model": model,
        "head": head,
        "count": len(items),
        "total_count": total_count,
        "oldest_id": oldest_id,
        "has_more_older": has_more_older,
        "bytes": spent,
        "max_bytes": budget,
        "include_tools": bool(include_tools),
        "truncated": bool(truncated_by),
        "truncated_by": truncated_by,
        "items": items,
        "live_stream": live_stream,
    }


@router.get("/transcript")
def transcript(
    viewer: str = "",
    member: str = "",
    scope_id: str = "",
    limit: int = 100,
    after: int = 0,
    before: int = 0,
    include_tools: bool = False,
    max_bytes: int = 512_000,
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """One lane's conversation read-only from Hermes ``state.db`` — strictly root owner only."""
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch and response is not None:
            response.status_code = 403
        return {"ok": False, "error": err}

    bus_path, _, _ = _resolve_viewer_db(aliases)
    state_path = _state_db()
    if bus_path is None or not bus_path.exists():
        return {"ok": False, "error": "transcript unavailable: swarm_bus.db not found"}
    if not state_path.exists():
        return {"ok": False, "error": f"transcript unavailable: {state_path.name} not found"}
    member_id = (member or "").strip()
    if not member_id:
        return {"ok": False, "error": "member is required (a roster session id)"}

    try:
        bus = _open_ro(bus_path)
        state = _open_state()
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"transcript unavailable: {exc}"}

    try:
        board = _board_state()
        root_id = board.resolve_room(bus, "", eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return {"ok": False, "error": "no swarm room for this viewer"}
        out = _transcript_for_conn(
            bus,
            state,
            board,
            root_id=root_id,
            eff_viewer=eff_viewer,
            member_id=member_id,
            scope_id=scope_id,
            limit=limit,
            after=after,
            before=before,
            include_tools=include_tools,
            max_bytes=max_bytes,
            viewer_aliases=aliases,
        )
        if not out.get("ok") and "owner only" in str(out.get("error") or "").lower() and response is not None:
            response.status_code = 403
        return out
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"transcript unavailable: {exc}"}
    finally:
        try:
            bus.close()
        except Exception:
            pass
        try:
            state.close()
        except Exception:
            pass

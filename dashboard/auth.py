"""Authentication, viewer/lineage resolution, DB openers, and shared route guards for the dashboard API."""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import logging
import os
import tempfile
import re
import sqlite3
import sys
import time
import urllib.parse
import types
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fastapi as _fastapi

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect
else:
    APIRouter = _fastapi.APIRouter
    Request = getattr(_fastapi, "Request", Any)
    Response = getattr(_fastapi, "Response", Any)
    WebSocket = getattr(_fastapi, "WebSocket", Any)
    WebSocketDisconnect = getattr(_fastapi, "WebSocketDisconnect", Exception)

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
#: Rate-limit budgets (hits per rolling 60 s), keyed by authenticated identity or peer address.
RATE_WINDOW_S = 60.0
READ_PER_MINUTE = 120
READ_PEER_PER_MINUTE = 600
REPLAY_PER_MINUTE = 60
MUTATION_PER_MINUTE = SAY_PER_MINUTE
MUTATION_PEER_PER_MINUTE = 240
_VIEWER_MAX_CHARS = 256
_ARTIFACT_MAX_IMAGE_BYTES = 10 * 1024 * 1024
_ARTIFACT_MAX_TEXT_BYTES = 2 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_BLOB_URI_RE = re.compile(r"^swarm-blob://([^/]+)/([0-9a-fA-F]{64})(?:[/?#].*)?$")
_OWNER_SESSION_ALIASES = frozenset({"primary", "owner", "user", "human"})
_GENERIC_VIEWER_ALIASES = _OWNER_SESSION_ALIASES | frozenset({"all"})
#: Identity errors that describe *malformed input* (400). Every other identity error is
#: a refusal (403): a mismatch, a foreign/stored lineage conflict, or a bad token.
_VIEWER_INPUT_ERRORS = frozenset(
    {
        "viewer is required",
        "invalid viewer identifier",
        "invalid authenticated session identifier",
        "viewer must be a concrete session id",
        "invalid stored_session identifier",
        "stored_session must be a concrete session id",
    }
)

# SEC-07: credential shapes and home-directory prefixes must never reach an HTTP error envelope.
_SECRET_TEXT_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{12,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password|passwd)\b(\s*[:=]\s*)\S+"),
)
_USER_HOME_TEXT_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s:'\"<>|]+|/home/[^/\s:'\"<>|]+|/Users/[^/\s:'\"<>|]+)",
    re.IGNORECASE,
)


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
    """Open an existing SQLite DB read-only with ``PRAGMA busy_timeout=5000`` and URI escaping."""
    try:
        uri = f"{path.resolve().as_uri()}?mode=ro"
    except Exception:
        uri = f"file:{urllib.parse.quote(path.as_posix(), safe='/:')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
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


def _close_quietly(*conns: Any) -> None:
    for c in conns:
        if c is not None:
            try:
                c.close()
            except Exception:
                pass


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _signal_board_event(ld: Any = None, *, root_swarm_id: str = "", scope_id: str = "") -> None:
    drv = ld if ld is not None else _loop_driver()
    sig_ev = getattr(drv, "signal_board_event", None) if drv is not None else None
    if callable(sig_ev):
        try:
            sig_ev()
            return
        except Exception:
            pass
    # Fallback: publish directly to EVENT_HUB when loop_driver is unavailable in-process.
    try:
        eh, _ = _event_hub(_board_state())
        pub = getattr(eh, "publish", None) if eh is not None else None
        if callable(pub):
            pub("board.mutated", root_swarm_id=str(root_swarm_id or scope_id or ""), scope_id=str(scope_id or ""))
    except Exception:
        pass


#: POSIX system temp roots that must always be redacted. These are deliberately
#: hardcoded rather than derived from ``tempfile.gettempdir()``: that call caches
#: its answer in ``tempfile.tempdir``, which any earlier caller can re-point, so a
#: pytest ``/tmp/pytest-of-…`` path would otherwise survive redaction whenever a
#: test (or plugin) left the cache pointing somewhere else. Redacting these on
#: non-POSIX hosts too is fail-safe: Windows paths never legitimately need to echo
#: a ``/tmp`` prefix, and Hermes shells out to git-bash where they can appear.
_SYSTEM_TEMP_ROOTS: tuple[str, ...] = ("/tmp", "/var/tmp")


def _sensitive_text_roots() -> tuple[str, ...]:
    """Return every home/temp root prefix that must be collapsed before error text leaves the API."""
    roots: set[str] = set(_SYSTEM_TEMP_ROOTS)
    for env_key in ("HERMES_HOME", "USERPROFILE", "HOME", "TMPDIR", "TEMP", "TMP"):
        val = os.environ.get(env_key, "").strip()
        if val and len(val) >= 4:
            roots.add(val)
    try:
        # Honour the *current* effective temp dir as well, so a deliberately
        # relocated temp root (TMPDIR set by the host) is redacted too.
        tmp_root = str(tempfile.gettempdir())
        if len(tmp_root) >= 4:
            roots.add(tmp_root)
    except Exception:
        pass
    try:
        home = str(Path.home())
        if len(home) >= 4:
            roots.add(home)
    except Exception:
        pass
    try:
        hermes_home = str(_data_dir().parent.parent)
        if len(hermes_home) >= 4:
            roots.add(hermes_home)
    except Exception:
        pass
    return tuple(sorted(roots, key=len, reverse=True))


def _redact_error_text(text: Any) -> str:
    """Strip home-directory prefixes and credential shapes from error text before it is returned."""
    out = str(text if text is not None else "")
    if not out:
        return ""
    for root in _sensitive_text_roots():
        for variant in {root, root.replace("\\", "/"), root.replace("/", "\\")}:
            if variant and len(variant) >= 4 and variant in out:
                out = out.replace(variant, "<home>")
    out = _USER_HOME_TEXT_RE.sub("<home>", out)
    for pat in _SECRET_TEXT_RES:
        if (pat.groups or 0) >= 2:
            out = pat.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", out)
        elif pat.groups:
            out = pat.sub(lambda m: f"{m.group(1)} <redacted>", out)
        else:
            out = pat.sub("<redacted>", out)
    return out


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


#: Deployment-provided gateway session token (``HERMES_DASHBOARD_SESSION_TOKEN``),
#: the only bearer the plugin can actually verify. When it is not provisioned the
#: gateway mints a random per-process token the plugin cannot check, so mutations
#: fall back to the host-attested request state (or the plugin's own viewer token).
_GATEWAY_TOKEN_ENV = "HERMES_DASHBOARD_SESSION_TOKEN"
_GATEWAY_TOKEN_HEADERS: tuple[str, ...] = ("x-hermes-session-token",)

_MUTATION_AUTH_ERROR = (
    "authentication required: this mutation needs a host-verified Hermes session "
    "(dashboard request.state.session) or a configured credential "
    "(X-Swarm-Viewer-Token / HERMES_SWARM_VIEWER_SECRET for the plugin, "
    "HERMES_DASHBOARD_SESSION_TOKEN for a provisioned dashboard); a claimed viewer "
    "and a caller-supplied session header are not proof of identity"
)


def _gateway_token_expected() -> str:
    """Read the deployment dashboard token, supporting the ``file:`` indirection."""
    raw = str(os.environ.get(_GATEWAY_TOKEN_ENV) or "").strip()
    if not raw:
        return ""
    if raw.startswith("file:"):
        try:
            return Path(raw[len("file:"):]).read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeError):
            return ""
    return raw


def _gateway_token_matches(request: Any) -> bool:
    """True only when the caller presented the deployment dashboard token verbatim."""
    expected = _gateway_token_expected()
    if not expected:
        return False
    provided = _header_value(getattr(request, "headers", None), _GATEWAY_TOKEN_HEADERS[0])
    return bool(provided) and hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _session_from_host_state(request: Any) -> str:
    """Session id the *host* attached to the request (never a caller-supplied header)."""
    if request is None:
        return ""
    state = getattr(request, "state", None)
    if state is None:
        return ""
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
    return ""


def _host_admitted(request: Any) -> bool:
    """True when the Hermes host itself authenticated this request.

    Only signals the caller cannot mint: a session object/principal the gateway
    attached to ``request.state``, the hosted-plugin admission flag carried over the
    host's private IPC, or the deployment dashboard token verified verbatim.
    A bare ``x-hermes-session-id`` is *not* enough: any local process can set it,
    which is exactly the SEC-02 loopback-forgery path.
    """
    return _host_attested(request)


def _authenticated_session(request: Any) -> str:
    """The *host-attested* session id, or ``""``.

    SEC: ``x-hermes-session-id`` / ``x-session-id`` / ``x-hermes-authenticated-session``
    are caller-controlled strings — a local process (or a proxy) can set any of them.
    They are therefore never promoted to an authenticated identity. Only the session
    the gateway stamped on ``request.state`` counts; a bare claimed ``?viewer=`` stays
    the (still unverified) read identity for the local cockpit.
    """
    if request is None:
        return ""
    return _session_from_host_state(request)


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
    """Validate optional ``X-Swarm-Viewer-Token`` / HMAC token; return ``(err, auth_active, stored_signed_together)``.

    SEC: the token is a credential, so it is read from a request **header** only.
    ``?viewer_token=`` would put it in gateway access logs, ``Referer`` headers and
    browser history; the query string is deliberately ignored.
    """
    headers = getattr(request, "headers", None) if request is not None else None
    provided = _header_value(headers, "x-swarm-viewer-token")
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
        roster_cols = _table_columns(conn, "roster")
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
        _close_quietly(conn)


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


def _redact_secrets_value(value: Any) -> Any:
    """Recursively redact secrets via ``_guard.secrets.redact_secrets`` (fallback: ``_redact_error_text``)."""
    if isinstance(value, str):
        pkg_root = (__package__ or "").rpartition(".")[0]
        for cand in ([f"{pkg_root}._guard.secrets"] if pkg_root else []) + ["_guard.secrets"]:
            try:
                sec_mod = importlib.import_module(cand)
                fn = getattr(sec_mod, "redact_secrets", None)
                if callable(fn):
                    return str(fn(value))
                break
            except Exception:
                continue
        return _redact_error_text(value)
    if isinstance(value, dict):
        return {k: _redact_secrets_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_secrets_value(v) for v in value]
    if isinstance(value, tuple):
        return [_redact_secrets_value(v) for v in value]
    return value


def _audit(entry: dict[str, Any]) -> None:
    """One line per human action: who, what, to whom, when. Redacts secrets; never raises."""
    try:
        folder = _data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        safe_entry = _redact_secrets_value(dict(entry or {}))
        line = json.dumps({**safe_entry, "ts": time.time()}, ensure_ascii=False)
        with open(folder / AUDIT_FILENAME, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        logger.debug("audit log write failed: %s", exc)


# ── Typed error envelopes (API-06) ──────────────────────────────────────────
#: Machine-readable error codes and the HTTP status each one maps to. Every route
#: answers failures with ``{ok: false, error, error_code}`` so a client never has to
#: parse English, and status-based monitoring sees the failure.
_ERROR_STATUS: dict[str, int] = {
    "viewer_required": 400,
    "invalid_viewer": 400,
    "invalid_request": 400,
    "invalid_query_parameter": 400,
    "unauthenticated": 403,
    "viewer_mismatch": 403,
    "forbidden": 403,
    "scope_closed": 409,
    "already_resolved": 409,
    "conflict": 409,
    "no_room": 200,  # bootstrap answer ("this session has no room yet"), not a transport error
    "scope_not_found": 404,
    "not_found": 404,
    "member_not_found": 404,
    "too_large": 413,
    "rate_limited": 429,
    "unavailable": 503,
    "internal": 500,
}


def _error_payload(
    code: str,
    message: str,
    *,
    response: Any = None,
    status: int | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """One failure shape for every route: ``{ok, error, error_code}`` plus a status."""
    st = int(_ERROR_STATUS.get(code, 400) if status is None else status)
    if response is not None:
        try:
            response.status_code = st
        except Exception:
            pass
    payload: dict[str, Any] = {
        "ok": False,
        "error": _redact_error_text(message),
        "error_code": code,
        "http_status": st,
    }
    payload.update(extra)
    return payload


def _refused_payload(
    code: str,
    message: str,
    *,
    response: Any = None,
    status: int | None = None,
    board: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    """A read refusal the cockpit can render (``refused: true``, API version, no rows)."""
    payload = _error_payload(code, message, response=response, status=status, refused=True, **extra)
    if board is not None:
        payload["v"] = getattr(board, "API_VERSION", 3)
        payload.setdefault("swarms", [])
        try:
            payload["generated_at"] = board.now_iso()
        except Exception:
            pass
    return payload


def _scope_in_room(conn: sqlite3.Connection, root_id: str, requested: Any) -> tuple[str, bool]:
    """Resolve a requested scope against a room: ``''``/``'all'`` -> root; else must be a member scope."""
    req = str(requested or "").strip()
    if not req or req.lower() == "all":
        return str(root_id), True
    try:
        row = conn.execute(
            "SELECT 1 FROM scopes WHERE scope_id=? AND root_swarm_id=?",
            (req, root_id),
        ).fetchone()
    except sqlite3.Error:
        return req, False
    return req, row is not None


# ── Rate limiting (API-07) ──────────────────────────────────────────────────
#: Buckets are keyed by authenticated identity (host-attested session) or by peer
#: address when the caller is unauthenticated. A claimed ``?viewer=`` is never the
#: key, so rotating member ids cannot multiply a caller's budget.
def _no_room_or_forbidden(
    swarm_ref: Any,
    *,
    response: Any = None,
    board: Any = None,
    forbidden_msg: str = "no swarm room for this viewer",
) -> dict[str, Any]:
    """Return ``200 no_room`` when ``swarm_ref`` is blank, or ``403 forbidden`` for explicit foreign refs."""
    if not str(swarm_ref or "").strip():
        payload = _error_payload("no_room", "no swarm room in this session yet", response=response, status=200)
        if board is not None:
            payload["v"] = getattr(board, "API_VERSION", 3)
            payload.setdefault("swarms", [])
            try:
                payload["generated_at"] = board.now_iso()
            except Exception:
                pass
        return payload
    return _refused_payload("forbidden", forbidden_msg, response=response, board=board)


_RATE_LOCK = __import__("threading").Lock()
_SAY_SEEN: dict[str, list[float]] = {}
_RATE_SEEN = _SAY_SEEN


def _rate_reset() -> None:
    """Drop every bucket. Tests (and auth-mode changes) start from a clean slate."""
    with _RATE_LOCK:
        _RATE_SEEN.clear()


def _rate_ok(key: str, limit: int = SAY_PER_MINUTE) -> bool:
    """False when ``key`` already spent ``limit`` hits inside the rolling window."""
    now = time.time()
    cap = max(1, int(limit))
    with _RATE_LOCK:
        window = [t for t in _RATE_SEEN.get(key, []) if now - t < RATE_WINDOW_S]
        if len(window) >= cap:
            _RATE_SEEN[key] = window
            return False
        window.append(now)
        _RATE_SEEN[key] = window
        if len(_RATE_SEEN) > 4096:
            for gone in [k for k, v in _RATE_SEEN.items() if not v or now - v[-1] >= RATE_WINDOW_S]:
                _RATE_SEEN.pop(gone, None)
        return True


def _peer_host(request: Any) -> str:
    """The transport peer (never a header a browser can forge for itself)."""
    client = getattr(request, "client", None) if request is not None else None
    host = str(getattr(client, "host", "") or "").strip() if client is not None else ""
    if not host:
        host = _header_value(getattr(request, "headers", None), "x-forwarded-for").split(",")[0].strip()
    return host or "local"


def _rate_identity(request: Any, eff_viewer: str = "") -> str:
    """Authenticated identity when the host attested one, else the peer address."""
    session = _session_from_host_state(request) if request is not None else ""
    if session:
        return f"id:{session}"
    return f"ip:{_peer_host(request)}"


def _rate_ok_request(
    request: Any,
    eff_viewer: str,
    *,
    limit: int,
    bucket: str,
    peer_limit: int = 0,
) -> bool:
    """Check this caller's identity bucket and (optionally) a per-peer aggregate cap."""
    if not _rate_ok(f"{bucket}:{_rate_identity(request, eff_viewer)}", limit):
        return False
    if peer_limit > 0 and not _rate_ok(f"{bucket}:peer:{_peer_host(request)}", peer_limit):
        return False
    return True


def _rate_limited(
    request: Any,
    eff_viewer: str,
    response: Any,
    *,
    bucket: str,
    limit: int,
    peer_limit: int = 0,
) -> dict[str, Any] | None:
    """Return a 429 envelope when this caller is over budget, else ``None``."""
    if _rate_ok_request(request, eff_viewer, limit=limit, bucket=bucket, peer_limit=peer_limit):
        return None
    return _error_payload("rate_limited", "rate limit exceeded; slow down", response=response)


# ── WebSocket identity (API-03) ─────────────────────────────────────────────
class _AuthView:
    """Minimal request facade for a WebSocket handshake.

    It deliberately exposes **no** caller-supplied identity headers: a browser cannot
    set ``x-hermes-session-id`` on a socket, but a local process can, and it must not
    become the socket's identity. Only the host-attested session (``scope.state``)
    is visible, plus the plugin's own viewer token.
    """

    __slots__ = ("headers", "query_params", "state", "client")

    def __init__(self, headers: Any, query_params: Any, state: Any, client: Any = None) -> None:
        self.headers = headers or {}
        self.query_params = query_params
        self.state = state
        self.client = client


def _host_attested(conn: Any) -> bool:
    """True when the Hermes host itself vouched for this connection.

    Signals a caller cannot mint: a session/principal the gateway stamped on
    ``scope.state``, the hosted-plugin admission flag over the host's private IPC,
    or the deployment dashboard token verified verbatim.
    """
    if conn is None:
        return False
    if _session_from_host_state(conn):
        return True
    state = getattr(conn, "state", None)
    if state is not None:
        if getattr(state, "hosted_http_authenticated", None) is True:
            return True
        native = getattr(state, "native_http_principal", None)
        if isinstance(native, dict) and native:
            return True
    return _gateway_token_matches(conn)


def _ws_auth_view(websocket: Any) -> _AuthView:
    """Hand a WebSocket the same resolution helpers, with identity limited to host state."""
    host_session = _session_from_host_state(websocket)
    token = _header_value(getattr(websocket, "headers", None), "x-swarm-viewer-token")
    state = types.SimpleNamespace(session_id=host_session) if host_session else types.SimpleNamespace()
    return _AuthView(
        {"x-swarm-viewer-token": token} if token else {},
        getattr(websocket, "query_params", None),
        state,
        getattr(websocket, "client", None),
    )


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
        roster_cols = _table_columns(bus, "roster")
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
    scope_cols = _table_columns(bus, "scopes")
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
        roster_cols = _table_columns(bus, "roster")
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


def _resolve_viewer_or_error(
    request: Any,
    viewer: str,
    stored_session: str,
    response: Any,
    *,
    board: Any = None,
) -> tuple[str, tuple[str, ...], dict[str, Any] | None]:
    """Authenticate viewer & aliases; return ``(eff_viewer, aliases, typed error or None)``."""
    eff_viewer, aliases, err, mismatch = _resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if err in _VIEWER_INPUT_ERRORS:
            # A malformed/generic/missing viewer is bad *input*: the transport status
            # must match the table's ``invalid_viewer -> 400`` (``viewer_required -> 400``).
            code = "viewer_required" if err == "viewer is required" else "invalid_viewer"
            payload = _error_payload(code, err, response=response)
            if board is not None:
                payload["v"] = getattr(board, "API_VERSION", 3)
                payload["swarms"] = []
                try:
                    payload["generated_at"] = board.now_iso()
                except Exception:
                    pass
            return "", (), payload
        # Everything else is an identity *refusal* (a spoofed or foreign identity, a bad
        # token, unverified lineage): 403 with a code that maps to 403 in the table.
        code = "viewer_mismatch" if ("mismatch" in err or "token" in err) else "forbidden"
        return "", (), _refused_payload(code, err, response=response, status=403, board=board)
    return eff_viewer, aliases, None


def _mutation_viewer(request: Any, claimed_viewer: str) -> tuple[str, str, bool]:
    """Return ``(effective_viewer, error, refuse)`` for a *mutating* route.

    A claimed ``?viewer=`` is never authorization on its own: the caller must be
    admitted by the host (authenticated session/principal, hosted-plugin admission,
    or a verified deployment dashboard token) or present a configured viewer
    token/HMAC. Reads stay permissive for the local cockpit; writes do not.
    """
    effective, err, mismatch = _resolve_viewer_identity(request, claimed_viewer)
    if err:
        return "", err, mismatch
    tok_err, token_active, _ = _check_viewer_token(request, effective)
    if tok_err:
        return "", tok_err, True
    if not (_host_admitted(request) or token_active):
        return "", _MUTATION_AUTH_ERROR, True
    return effective, "", False


def _resolve_mutation_viewer_or_error(
    request: Any,
    viewer: str,
    stored_session: str,
    response: Any,
    *,
    board: Any = None,
) -> tuple[str, tuple[str, ...], dict[str, Any] | None]:
    """Authenticate a mutation's viewer; refuse unauthenticated callers with 403.

    Same alias/lineage rules as :func:`_resolve_viewer_or_error`, plus the
    host-admission requirement for anything that writes.
    """
    eff_viewer, err, _mismatch = _mutation_viewer(request, viewer)
    if err:
        if board is not None:
            payload = board.refused(err)
            payload["error_code"] = "unauthenticated"
            payload["http_status"] = 403
            if response is not None:
                response.status_code = 403
            return "", (), payload
        return "", (), _error_payload("unauthenticated", err, response=response)
    # A host-admitted request may still carry a stored_session; re-check aliases.
    if str(stored_session or "").strip():
        eff_viewer, aliases, err2, _mismatch2 = _resolve_viewer_and_aliases(request, viewer, stored_session)
        if err2:
            if board is not None:
                payload = board.refused(err2)
                payload["error_code"] = "unauthenticated"
                payload["http_status"] = 403
                if response is not None:
                    response.status_code = 403
                return "", (), payload
            return "", (), _error_payload("unauthenticated", err2, response=response)
        return eff_viewer, aliases, None
    return eff_viewer, (eff_viewer,), None


_OPAQUE_ORIGIN_SCHEMES = frozenset({"file", "app", "tauri", "capacitor", "vscode-webview"})


def _origin_allowed(target: Any, *, host_authenticated: bool = False) -> bool:
    """Allow no-Origin native IPC, loopback http(s), allowlisted origins, or host-attested opaque schemes."""
    if target is None:
        return True
    headers = getattr(target, "headers", None)
    origin = _header_value(headers, "origin")
    low = origin.lower().strip()
    if not low:
        return True
    extra = os.environ.get("HERMES_SWARM_ALLOWED_ORIGINS", "").strip()
    if extra:
        allowed = {x.strip().lower().rstrip("/") for x in extra.split(",") if x.strip()}
        if low.rstrip("/") in allowed:
            return True
    parsed = urllib.parse.urlsplit(low)
    scheme = parsed.scheme
    host = (parsed.hostname or "").strip("[]").lower()
    if scheme in ("http", "https"):
        return host in ("127.0.0.1", "localhost", "::1")
    if low == "null" or scheme in _OPAQUE_ORIGIN_SCHEMES:
        return bool(host_authenticated)
    return False


def _enforce_post_origin(request: Any, response: Any = None) -> dict[str, Any] | None:
    """Reject cross-site browser POST mutations (RT5-08) while allowing no-Origin IPC/CLI/test calls."""
    if request is None:
        return None
    headers = getattr(request, "headers", None)
    sec_fetch_site = _header_value(headers, "sec-fetch-site").lower().strip()
    if sec_fetch_site == "cross-site":
        return _refused_payload("forbidden", "cross-site mutation blocked", response=response)
    if not _origin_allowed(request, host_authenticated=_host_attested(request)):
        return _refused_payload("forbidden", "cross-origin mutation blocked", response=response)
    return None


def _open_ro_board_room(
    request: Any,
    viewer: str,
    swarm: str,
    stored_session: str,
    response: Any,
    *,
    rate_limit: bool = False,
    rate_bucket: str = "read",
    rate_limit_per_minute: int = 0,
    scope_id: str | None = None,
    scope_cols: str = "scope_id",
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Shared auth + optional rate-limit + read-only DB/room/scope guard for read routes."""
    board = _board_state()
    eff_viewer, aliases, err_payload = _resolve_viewer_or_error(
        request, viewer, stored_session, response, board=board
    )
    if err_payload is not None:
        return None, err_payload
    if rate_limit:
        limited = _rate_limited(
            request,
            eff_viewer,
            response,
            bucket=rate_bucket,
            limit=int(rate_limit_per_minute or (REPLAY_PER_MINUTE if rate_bucket == "replay" else READ_PER_MINUTE)),
            peer_limit=READ_PEER_PER_MINUTE,
        )
        if limited is not None:
            return None, limited
    ref = (swarm or "").strip()
    bus_path, _, _ = _resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return None, _error_payload("no_room", "no_room")
    try:
        conn = _open_ro(bus_path)
    except Exception as exc:
        return None, _error_payload("unavailable", f"bus unavailable: {_redact_error_text(exc)}")
    try:
        root_id = board.resolve_room(conn, swarm_ref=ref, viewer=eff_viewer, viewer_aliases=aliases)
        if not root_id:
            _close_quietly(conn)
            return None, _no_room_or_forbidden(
                ref, response=response, board=board, forbidden_msg="viewer is not a member of any room"
            )
        root_id = str(root_id)
        target_scope = root_id
        sc_row = None
        if scope_id is not None:
            target_scope, present = _scope_in_room(conn, root_id, scope_id)
            if not present:
                _close_quietly(conn)
                return None, _error_payload(
                    "scope_not_found",
                    f"scope {target_scope!r} does not belong to this swarm",
                    response=response,
                )
            sc_row = conn.execute(
                f"SELECT {scope_cols} FROM scopes WHERE scope_id=? AND root_swarm_id=?",
                (target_scope, root_id),
            ).fetchone()
            if sc_row is None:
                _close_quietly(conn)
                return None, _error_payload(
                    "scope_not_found",
                    f"scope {target_scope!r} does not belong to this swarm",
                    response=response,
                )
        return {
            "board": board,
            "conn": conn,
            "eff_viewer": eff_viewer,
            "aliases": aliases,
            "root_id": root_id,
            "target_scope": target_scope,
            "sc_row": sc_row,
            "bus_path": bus_path,
        }, None
    except Exception as exc:
        _close_quietly(conn)
        return None, _error_payload("internal", f"room resolution failed: {_redact_error_text(exc)}")


def _verify_root_owner_ro(
    bus_path: Path,
    board: Any,
    swarm_ref: str,
    eff_viewer: str,
    aliases: tuple[str, ...],
    response: Any,
    *,
    denied_msg: str,
    req_scope: str | None = None,
) -> tuple[str, str, dict[str, Any] | None]:
    """Verify root-owner authorization (and optional scope membership) over a read-only connection."""
    try:
        ro = _open_ro(bus_path)
    except Exception as exc:
        return "", "", {"ok": False, "error": f"bus unavailable: {_redact_error_text(exc)}"}
    try:
        root_id = board.resolve_room(ro, swarm_ref=swarm_ref, viewer=eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return "", "", _refused_payload(
                "forbidden", "viewer is not a member of any room", response=response, board=board
            )
        root_id = str(root_id)
        _, _, root_owner_aliases = _effective_root_owner(ro, board, root_id)
        if not _viewer_is_authorized_root_owner(ro, root_id, eff_viewer, aliases, root_owner_aliases):
            return "", "", _refused_payload("forbidden", denied_msg, response=response, board=board)
        source_scope = root_id
        if req_scope is not None:
            source_scope, present = _scope_in_room(ro, root_id, req_scope)
            if not present:
                return "", "", _error_payload(
                    "scope_not_found",
                    f"scope {source_scope!r} does not belong to this swarm",
                    response=response,
                )
        return root_id, source_scope, None
    finally:
        _close_quietly(ro)


async def _read_json_body(request: Any) -> dict[str, Any]:
    try:
        body_in = await request.json()
    except Exception:
        body_in = {}
    return body_in if isinstance(body_in, dict) else {}

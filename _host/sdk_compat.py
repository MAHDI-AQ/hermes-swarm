"""Official Hermes plugin-SDK seams, with a guarded fallback for older hosts (Wave 28.1A).

Why this module exists
----------------------
The plugin used to reach around the host: ``import yaml`` (stock Hermes does not ship
PyYAML), a hand-built ``file:...?mode=ro`` URI for ``state.db``, its own idea of the
plugin data directory, and raw SQL against the host's session store. Wave 28.1 replaced
those with the documented public plugin API (``hermes_cli/data/plugin_api.json``) so a
host rename degrades one capability instead of breaking the plugin.

Every symbol is resolved once, at most, through :func:`_module`; a host that does not
ship a module resolves to ``None`` and the call falls back to the pre-0.24 behaviour
instead of raising. Nothing here writes: the store is opened ``mode=ro`` and the reader
never creates, migrates or repairs ``state.db``.

Public surface
--------------
YAML      ``yaml_available``, ``yaml_safe_load``, ``yaml_safe_dump``, ``YamlUnavailable``
Storage   ``plugin_data_dir``, ``plugin_db_path``
SQLite    ``read_only_db_uri``, ``open_readonly_connection``, ``apply_wal_with_fallback``
Clock     ``deadline_clock``
Files     ``file_safety_available``, ``get_read_block_error``, ``get_write_denied_error``,
          ``is_write_denied``
Redaction ``redact_text``
Sessions  ``persistence_available``, ``profile_scope_for``, ``state_reader``, ``StateReader``

``StateReader`` is the one place that reads the host's session store. It prefers the
public repositories (``open_persistence_reader`` ->
``store.sessions``/``store.messages``/``store.lineage``) and falls back **only** when the
host predates that API or the file is not a full Hermes store (a pruned or test-shaped
``state.db``), so a legacy read keeps working without any consumer carrying SQL.
"""

from __future__ import annotations

from contextlib import suppress
import importlib
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "BUS_PLUGIN_ID",
    "PLUGIN_ID",
    "STATE_DB_NAME",
    "StateReader",
    "YamlUnavailable",
    "apply_wal_with_fallback",
    "capabilities",
    "deadline_clock",
    "file_safety_available",
    "get_read_block_error",
    "get_write_denied_error",
    "hermes_home",
    "is_write_denied",
    "open_readonly_connection",
    "persistence_available",
    "plugin_data_dir",
    "plugin_db_path",
    "profile_scope_for",
    "read_only_db_uri",
    "reader_for",
    "redact_text",
    "reset_for_tests",
    "runtime_cwd",
    "state_db_path",
    "state_reader",
    "yaml_available",
    "yaml_safe_dump",
    "yaml_safe_load",
]

PLUGIN_ID = "hermes-swarm"
BUS_PLUGIN_ID = "swarm-bus"
STATE_DB_NAME = "state.db"

#: A transcript page never asks the store for more rows than this while filtering tool rows.
_MAX_PAGE_OVERFETCH = 4
_MAX_OVERFETCH_ROWS = 64
#: Upper bound on the tail the message-activity read parses (see ``message_timestamps``).
_ACTIVITY_TAIL_ROWS = 250

_MISSING = object()
_MODULE_CACHE: dict[str, Any] = {}
_CACHE_LOCK = threading.RLock()


# ── optional host modules ─────────────────────────────────────────────────────
def _module(name: str) -> Any:
    """``importlib.import_module(name)`` once, caching the failure too (never raises).

    The cache is not absolute: an explicitly blocked module (``sys.modules[name] = None``, how tests
    disable an optional dependency) reads as *unavailable* even after a success, and a failure is
    retried once a caller makes the module importable again. Without both directions the cache would
    decide a "missing dependency" path can never be reached — or never left.
    """
    with _CACHE_LOCK:
        cached = _MODULE_CACHE.get(name, _MISSING)
    if cached is not _MISSING:
        live = sys.modules.get(name, _MISSING)
        if cached is None and (live is _MISSING or live is None):
            return None
        if cached is not None and live is None:
            with _CACHE_LOCK:
                _MODULE_CACHE[name] = None
            return None
        if cached is not None:
            return cached
        with _CACHE_LOCK:
            _MODULE_CACHE.pop(name, None)  # a failure that is no longer true: re-resolve below
    module: Any = None
    try:
        module = importlib.import_module(name)
    except Exception:  # ImportError, or a host module that fails while importing
        module = None
    with _CACHE_LOCK:
        _MODULE_CACHE[name] = module
    return module


def _fn(module: str, attr: str) -> Any:
    """One callable off an optional host module, or ``None``."""
    mod = _module(module)
    fn = getattr(mod, attr, None) if mod is not None else None
    return fn if callable(fn) else None


def reset_for_tests() -> None:
    """Forget every resolved host module (tests install a fake host surface)."""
    with _CACHE_LOCK:
        _MODULE_CACHE.clear()


# ── YAML ──────────────────────────────────────────────────────────────────────
class YamlUnavailable(ImportError):
    """No YAML reader on this host (neither ``hermes_yaml`` nor PyYAML)."""


def yaml_module() -> Any:
    """The host's YAML reader: ``hermes_yaml`` first (always shipped), PyYAML second."""
    for name in ("hermes_yaml", "yaml"):
        mod = _module(name)
        if mod is not None and callable(getattr(mod, "safe_load", None)):
            return mod
    return None


def yaml_available() -> bool:
    """True when :func:`yaml_safe_load` can work on this host."""
    return yaml_module() is not None


def yaml_safe_load(stream: Any) -> Any:
    """``safe_load`` through the SDK reader. Parse errors propagate to the caller."""
    mod = yaml_module()
    if mod is None:
        raise YamlUnavailable("no YAML reader available (hermes_yaml or PyYAML is required)")
    return mod.safe_load(stream)


def yaml_safe_dump(data: Any, *, default_flow_style: bool = False, sort_keys: bool | None = None) -> str:
    """``safe_dump`` through the SDK reader, always returning text."""
    mod = yaml_module()
    if mod is None:
        raise YamlUnavailable("no YAML writer available (hermes_yaml or PyYAML is required)")
    kwargs: dict[str, Any] = {"default_flow_style": default_flow_style}
    if sort_keys is not None:
        kwargs["sort_keys"] = sort_keys
    try:
        out = mod.safe_dump(data, **kwargs)
    except TypeError:  # a writer without the keyword(s): plain safe_dump
        out = mod.safe_dump(data)
    return "" if out is None else str(out)


# ── plugin storage ────────────────────────────────────────────────────────────
def hermes_home() -> Path | None:
    """The active Hermes home, or ``None`` when this host cannot name one."""
    fn = _fn("hermes_constants", "get_hermes_home")
    if fn is not None:
        with suppress(Exception):
            return Path(fn())
    import os

    raw = str(os.environ.get("HERMES_HOME") or "").strip()
    return Path(raw) if raw else None


def plugin_data_dir(plugin_id: str = PLUGIN_ID, *, create: bool = True) -> Path | None:
    """``<hermes home>/plugin-data/<plugin_id>/`` through ``plugins.plugin_storage``.

    ``None`` when the host cannot name a home, and (per the SDK contract) when the active
    named profile was deleted or renamed — ``plugin_data_dir`` raises ``FileNotFoundError``
    there and recreating that profile's home would be wrong.
    """
    fn = _fn("plugins.plugin_storage", "plugin_data_dir")
    if fn is not None:
        try:
            return Path(fn(plugin_id))
        except FileNotFoundError:
            return None
        except Exception:
            pass
    home = hermes_home()
    if home is None:
        return None
    path = home / "plugin-data" / plugin_id
    if create:
        with suppress(OSError):
            path.mkdir(parents=True, exist_ok=True)
    return path


def runtime_cwd() -> str:
    """Return the active runtime working directory via ``agent.runtime_cwd`` or ``os.getcwd()``."""
    import os

    for attr in ("get_runtime_cwd", "runtime_cwd", "get_current_working_directory"):
        fn = _fn("agent.runtime_cwd", attr)
        if fn is not None:
            with suppress(Exception):
                val = str(fn() or "").strip()
                if val and os.path.isdir(val):
                    return val
    with suppress(Exception):
        return os.getcwd()
    return ""


def plugin_db_path(name: str = "swarm_bus.db", plugin_id: str | None = None) -> Path | None:
    """``plugins.plugin_storage.plugin_db`` when the host has it, else the data dir path.

    Defaults ``swarm_bus.db`` to :data:`BUS_PLUGIN_ID` (``plugin-data/swarm-bus/swarm_bus.db``)
    so it aligns with ``bus.py``; other DB names default to :data:`PLUGIN_ID`.
    """
    pid = plugin_id if plugin_id is not None else (BUS_PLUGIN_ID if str(name or "").strip() == "swarm_bus.db" else PLUGIN_ID)
    fn = _fn("plugins.plugin_storage", "plugin_db")
    if fn is not None:
        try:
            return Path(fn(pid, name))
        except TypeError:
            with suppress(Exception):
                return Path(fn(pid)) / name
        except FileNotFoundError:
            return None
        except Exception:
            pass
    base = plugin_data_dir(pid)
    return None if base is None else base / name


def state_db_path() -> Path | None:
    """``<hermes home>/state.db`` — the host session store this plugin only ever reads.

    ``None`` when the host cannot name a home. The file is never created, migrated or
    repaired here: a missing store answers empty results, exactly like before.
    """
    home = hermes_home()
    return None if home is None else home / STATE_DB_NAME


# ── SQLite ────────────────────────────────────────────────────────────────────
def read_only_db_uri(path: str | Path) -> str:
    """A ``mode=ro`` URI from ``sqlite_support``; RFC-3986 ``as_uri()`` fallback otherwise."""
    fn = _fn("sqlite_support", "read_only_db_uri")
    if fn is not None:
        with suppress(Exception):
            return str(fn(Path(path)))
    try:
        return f"{Path(path).resolve().as_uri()}?mode=ro"
    except ValueError:
        return f"file:{Path(path).as_posix()}?mode=ro"


def open_readonly_connection(
    path: str | Path, *, timeout: float = 2.0, busy_timeout_ms: int = 5000
) -> sqlite3.Connection:
    """One read-only handle on *path*: SDK URI, URI open, bounded lock wait."""
    conn = sqlite3.connect(read_only_db_uri(path), uri=True, timeout=timeout)
    with suppress(sqlite3.Error):
        conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    return conn


def apply_wal_with_fallback(conn: sqlite3.Connection, *, db_label: str = STATE_DB_NAME, require_wal: bool = False) -> str:
    """WAL through ``sqlite_support`` when shipped, else ``PRAGMA journal_mode=WAL``."""
    fn = _fn("sqlite_support", "apply_wal_with_fallback")
    if fn is not None:
        with suppress(Exception):
            return str(fn(conn, db_label=db_label, require_wal=require_wal) or "")
    with suppress(sqlite3.Error):
        row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
        if row:
            return str(row[0] or "")
    return ""


def count_assistant_messages_by_session(
    state_conn: sqlite3.Connection | None, session_ids: list[str]
) -> dict[str, int]:
    """Return ``{session_id: assistant_turn_count}`` from host ``state.db`` (read-only)."""
    s_list = [str(s) for s in (session_ids or ()) if str(s or "").strip()]
    if state_conn is None or not s_list:
        return {}
    out: dict[str, int] = {}
    with suppress(Exception):
        ph = ",".join("?" for _ in s_list)
        rows = state_conn.execute(
            f"SELECT session_id, COUNT(*) FROM messages WHERE session_id IN ({ph}) AND role = 'assistant' GROUP BY session_id",
            tuple(s_list),
        ).fetchall()
        for sid_row, asst_n in rows:
            asst_i = int(asst_n or 0)
            if sid_row and asst_i > 0:
                out[str(sid_row)] = asst_i
    return out


def count_tool_messages_by_session(
    state_conn: sqlite3.Connection | None, session_ids: list[str]
) -> dict[str, int]:
    """Return ``{session_id: tool_message_count}`` from host ``state.db`` (read-only)."""
    s_list = [str(s) for s in (session_ids or ()) if str(s or "").strip()]
    if state_conn is None or not s_list:
        return {}
    out: dict[str, int] = {}
    with suppress(Exception):
        ph = ",".join("?" for _ in s_list)
        rows = state_conn.execute(
            f"SELECT session_id, COUNT(*) FROM messages WHERE session_id IN ({ph}) AND role = 'tool' GROUP BY session_id",
            tuple(s_list),
        ).fetchall()
        for sid_row, tool_n in rows:
            tool_i = int(tool_n or 0)
            if sid_row and tool_i > 0:
                out[str(sid_row)] = tool_i
    return out


# ── clocks ────────────────────────────────────────────────────────────────────
def deadline_clock() -> float:
    """``hermes_time.deadline_clock``: process-local expiry clock (suspend-aware).

    Never persisted and never compared with ``time.time()``; ``time.monotonic`` is the
    fallback for a host that does not ship the module.
    """
    fn = _fn("hermes_time", "deadline_clock")
    if fn is not None:
        with suppress(Exception):
            return float(fn())
    return time.monotonic()


# ── file safety ───────────────────────────────────────────────────────────────
def file_safety_available() -> bool:
    """True when the host's ``agent.file_safety`` guards can be consulted."""
    return _fn("agent.file_safety", "get_read_block_error") is not None


def get_read_block_error(path: str | Path) -> str | None:
    """Host reason a read of *path* is refused, or ``None`` (also when unsupported)."""
    fn = _fn("agent.file_safety", "get_read_block_error")
    if fn is None:
        return None
    with suppress(Exception):
        return fn(str(path))
    return None


def get_write_denied_error(path: str | Path, *, verb: str = "Write", entry: bool = False) -> str | None:
    """Host reason a write of *path* is refused, or ``None`` (also when unsupported)."""
    fn = _fn("agent.file_safety", "get_write_denied_error")
    if fn is None:
        return None
    with suppress(Exception):
        return fn(str(path), verb=verb, entry=entry)
    return None


def is_write_denied(path: str | Path) -> bool:
    """True when the host refuses writes to *path* (``False`` when unsupported)."""
    fn = _fn("agent.file_safety", "is_write_denied")
    if fn is None:
        return False
    try:
        return bool(fn(str(path)))
    except Exception:
        return False


# ── redaction ─────────────────────────────────────────────────────────────────
def redact_text(text: Any, *, ctx: Any = None, force: bool = True) -> str:
    """``ctx.redact_text(text, force=True)`` when the context offers it, else *text*.

    The plugin never invents a redactor: without a granted host redactor the caller's text
    is returned unchanged, so a receipt is either host-redacted or untouched (never a
    half-scrubbed shape that reads as verified).
    """
    raw = "" if text is None else str(text)
    fn = getattr(ctx, "redact_text", None) if ctx is not None else None
    if not callable(fn):
        return raw
    for kwargs in ({"force": force}, {}):
        try:
            return str(fn(raw, **kwargs))
        except TypeError:
            continue
        except Exception:
            return raw
    return raw


# ── persistence ───────────────────────────────────────────────────────────────
def persistence_available() -> bool:
    """True when this host ships ``open_persistence_reader`` (Hermes >= 0.24)."""
    return _fn("persistence_assembly", "open_persistence_reader") is not None


def profile_scope_for(target: str | Path | None = None) -> Any:
    """``persistence_assembly.profile_scope``: the profile a store file belongs to."""
    fn = _fn("persistence_assembly", "profile_scope")
    if fn is None:
        return None
    path = Path(target) if target is not None else None
    with suppress(Exception):
        if path is not None:
            return fn(home=path.parent if path.name == STATE_DB_NAME or path.is_file() else path)
        return fn()
    return None


def capabilities() -> dict[str, bool]:
    """Which SDK capabilities this host actually provides (one probe, never raising).

    ``host_adapter`` reports this in ``probe()["sdk"]`` so ``/swarm doctor`` says *which*
    part of the host surface is missing instead of a single opaque "SDK unavailable".
    """
    return {
        "yaml": yaml_available(),
        "plugin_storage": _fn("plugins.plugin_storage", "plugin_data_dir") is not None,
        "sqlite_support": _fn("sqlite_support", "read_only_db_uri") is not None,
        "deadline_clock": _fn("hermes_time", "deadline_clock") is not None,
        "file_safety": file_safety_available(),
        "persistence": persistence_available(),
        "profile_scope": _fn("persistence_assembly", "profile_scope") is not None,
    }


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class StateReader:
    """Read-only access to the host session store (``state.db``) behind one interface.

    Two implementations, chosen once per reader:

    * **sdk** — ``open_persistence_reader`` + the public repositories. No SQL, no URI, and
      the store is never created or migrated by the plugin.
    * **legacy** — a bounded read-only SQLite handle on the same file, for hosts that
      predate the persistence API and for files that are not a full Hermes store (a pruned
      or test-shaped ``state.db``). This is the pre-28 behaviour, unchanged.

    A *given* connection (``StateReader(conn=...)``) keeps a caller-owned handle alive for
    the caller: this class never closes what it did not open.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        conn: sqlite3.Connection | None = None,
        prefer_sdk: bool = True,
    ) -> None:
        self.path: Path | None = Path(path) if path is not None else None
        self._given_conn = conn
        self._prefer_sdk = bool(prefer_sdk)
        self._mode = ""
        self._store: Any = None
        self._cm: Any = None
        self._conn: sqlite3.Connection | None = conn
        self._owned_conn = False
        self._records: dict[str, Any] = {}
        self._lock = threading.RLock()
        self.last_error = ""

    # -- lifecycle ---------------------------------------------------------
    @property
    def mode(self) -> str:
        """``"sdk"``, ``"legacy"``, ``"given"`` or ``"none"``; resolved on first read."""
        with self._lock:
            if not self._mode:
                self._resolve()
            return self._mode

    def _resolve(self) -> None:
        if self._given_conn is not None:
            self._mode = "given"
            return
        path = self.path
        if path is None or not Path(path).is_file():
            self._mode = "none"
            return
        if self._prefer_sdk and persistence_available():
            try:
                opener = _fn("persistence_assembly", "open_persistence_reader")
                # A ``str`` target is a profile name to this API; only a ``Path`` names the file.
                cm = opener(Path(path))
                store = cm.__enter__()
                self._cm = cm
                self._store = store
                # First use binds the backend: a store that is not a full Hermes store
                # (or a provider this host cannot assemble) fails here, not mid-page.
                store.sessions.get("hermes-swarm-reader-probe")
                self._mode = "sdk"
                return
            except Exception as exc:  # StoreUnavailable, MalformedSchema, DeclarativeDrift, ...
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._close_sdk()
                self._mode = ""
        try:
            self._conn = open_readonly_connection(path)
            self._owned_conn = True
            self._mode = "legacy"
        except Exception as exc:  # pragma: no cover - unreadable file
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._conn = None
            self._mode = "none"

    def _close_sdk(self) -> None:
        cm, self._cm = self._cm, None
        self._store = None
        if cm is not None:
            with suppress(Exception):
                cm.__exit__(None, None, None)

    def close(self) -> None:
        """Release what this reader opened (a caller-given connection stays open)."""
        with self._lock:
            self._close_sdk()
            if self._owned_conn and self._conn is not None:
                with suppress(Exception):
                    self._conn.close()
            self._owned_conn = False
            if self._given_conn is None:
                self._conn = None
            self._records.clear()

    def __enter__(self) -> "StateReader":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals ---------------------------------------------------------
    def _sdk_store(self) -> Any:
        return self._store if self.mode == "sdk" else None

    def _same_conn(self) -> sqlite3.Connection | None:
        return self._conn if self.mode in ("legacy", "given") else None

    def _record(self, session_id: str) -> Any:
        """The session's ``SessionRecord`` (cached per reader) or ``None``."""
        sid = str(session_id or "")
        if not sid:
            return None
        with self._lock:
            if sid in self._records:
                return self._records[sid]
        store = self._sdk_store()
        rec = None
        if store is not None:
            try:
                rec = store.sessions.get(sid)
            except Exception:
                rec = None
        with self._lock:
            self._records[sid] = rec
        return rec

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
        try:
            return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        except sqlite3.Error:
            return set()

    def _in_clause(self, values: Sequence[str]) -> tuple[str, tuple[str, ...]]:
        clean = tuple(str(v) for v in values if str(v or "").strip())
        return ",".join("?" * len(clean)), clean

    # -- models ------------------------------------------------------------
    def session_models(self, session_ids: Iterable[str]) -> dict[str, str]:
        """``{session_id: model}`` for the sessions that store one."""
        ids = [str(s) for s in session_ids if str(s or "").strip()]
        if not ids:
            return {}
        out: dict[str, str] = {}
        if self.mode == "sdk":
            for sid in ids:
                rec = self._record(sid)
                model = str(getattr(rec, "model", "") or "").strip() if rec is not None else ""
                if model:
                    out[sid] = model
            return out
        conn = self._same_conn()
        if conn is None:
            return out
        marks, params = self._in_clause(ids)
        try:
            for sid, model in conn.execute(f"SELECT id, model FROM sessions WHERE id IN ({marks})", params):
                if model:
                    out[str(sid)] = str(model)
        except sqlite3.Error:
            return {}
        return out

    # -- session rows ------------------------------------------------------
    _SESSION_COLUMNS = (
        "model",
        "tool_call_count",
        "estimated_cost_usd",
        "input_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "output_tokens",
        "reasoning_tokens",
        "api_call_count",
    )

    def session_rows(self, session_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """``{session_id: {model, tool_call_count, tokens, cost}}`` from the ``sessions`` row."""
        ids = [str(s) for s in session_ids if str(s or "").strip()]
        if not ids:
            return {}
        if self.mode == "sdk":
            out: dict[str, dict[str, Any]] = {}
            for sid in ids:
                rec = self._record(sid)
                if rec is None:
                    continue
                row: dict[str, Any] = {}
                for col in self._SESSION_COLUMNS:
                    value = getattr(rec, col, None)
                    if value is None:
                        continue
                    row[col] = _as_float(value) if col == "estimated_cost_usd" else _as_int(value)
                model = str(getattr(rec, "model", "") or "").strip()
                if model:
                    row["model"] = model
                if row:
                    out[sid] = row
            return out
        conn = self._same_conn()
        if conn is None:
            return {}
        cols = self._table_columns(conn, "sessions")
        select_cols = [c for c in ("id", *self._SESSION_COLUMNS) if c == "id" or c in cols]
        if len(select_cols) <= 1:
            return {}
        marks, params = self._in_clause(ids)
        out = {}
        try:
            for raw in conn.execute(f"SELECT {', '.join(select_cols)} FROM sessions WHERE id IN ({marks})", params):
                row = dict(zip(select_cols, raw))
                sid = str(row.pop("id"))
                out[sid] = {k: v for k, v in row.items() if v is not None}
        except sqlite3.Error:
            return {}
        return out

    # -- per-model usage ---------------------------------------------------
    def usage_by_session_model(self, session_ids: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
        """``{session_id: [{model, tokens…, calls, cost, first_seen, last_seen}]}``.

        The SDK path answers from the session row, which the host keeps as the running sum
        over every attribution row: the totals are identical and the fields the API does
        not expose (the per-model window ``first_seen``/``last_seen``) come back empty
        instead of being guessed.
        """
        ids = [str(s) for s in session_ids if str(s or "").strip()]
        if not ids:
            return {}
        if self.mode == "sdk":
            out: dict[str, list[dict[str, Any]]] = {}
            for sid in ids:
                rec = self._record(sid)
                if rec is None:
                    continue
                entry = {
                    "model": str(getattr(rec, "model", "") or ""),
                    "input_tokens": _as_int(getattr(rec, "input_tokens", 0)),
                    "cache_read_tokens": _as_int(getattr(rec, "cache_read_tokens", 0)),
                    "cache_write_tokens": _as_int(getattr(rec, "cache_write_tokens", 0)),
                    "output_tokens": _as_int(getattr(rec, "output_tokens", 0)),
                    "reasoning_tokens": _as_int(getattr(rec, "reasoning_tokens", 0)),
                    "api_call_count": _as_int(getattr(rec, "api_call_count", 0)),
                    "estimated_cost_usd": _as_float(getattr(rec, "estimated_cost_usd", 0.0)),
                    "first_seen": None,
                    "last_seen": None,
                }
                out[sid] = [entry]
            return out
        conn = self._same_conn()
        if conn is None:
            return {}
        cols = self._table_columns(conn, "session_model_usage")
        if not cols or "session_id" not in cols:
            return {}
        mod_sel = "model" if "model" in cols else "''"
        inp_sel = "COALESCE(SUM(input_tokens),0)" if "input_tokens" in cols else "0"
        cr_sel = "COALESCE(SUM(cache_read_tokens),0)" if "cache_read_tokens" in cols else "0"
        cw_sel = "COALESCE(SUM(cache_write_tokens),0)" if "cache_write_tokens" in cols else "0"
        out_sel = "COALESCE(SUM(output_tokens),0)" if "output_tokens" in cols else "0"
        reas_sel = "COALESCE(SUM(reasoning_tokens),0)" if "reasoning_tokens" in cols else "0"
        calls_sel = "COALESCE(SUM(api_call_count),0)" if "api_call_count" in cols else "0"
        cost_sel = "COALESCE(SUM(estimated_cost_usd),0.0)" if "estimated_cost_usd" in cols else "0.0"
        first_sel = "MIN(first_seen)" if "first_seen" in cols else "NULL"
        last_sel = "MAX(last_seen)" if "last_seen" in cols else "NULL"
        grp = "GROUP BY session_id, model" if "model" in cols else "GROUP BY session_id"
        marks, params = self._in_clause(ids)
        out: dict[str, list[dict[str, Any]]] = {}
        try:
            rows = conn.execute(
                f"SELECT session_id, {mod_sel}, {inp_sel}, {cr_sel}, {cw_sel}, {out_sel}, "
                f"{reas_sel}, {calls_sel}, {cost_sel}, {first_sel}, {last_sel} "
                f"FROM session_model_usage WHERE session_id IN ({marks}) {grp}",
                params,
            )
            for sid, model, pure, cached, cwrite, out_t, reas, calls, cost_v, first_v, last_v in rows:
                out.setdefault(str(sid), []).append(
                    {
                        "model": str(model or ""),
                        "input_tokens": _as_int(pure),
                        "cache_read_tokens": _as_int(cached),
                        "cache_write_tokens": _as_int(cwrite),
                        "output_tokens": _as_int(out_t),
                        "reasoning_tokens": _as_int(reas),
                        "api_call_count": _as_int(calls),
                        "estimated_cost_usd": _as_float(cost_v),
                        "first_seen": first_v,
                        "last_seen": last_v,
                    }
                )
        except sqlite3.Error:
            return {}
        return out

    # -- message activity --------------------------------------------------
    def message_timestamps(
        self, session_ids: Iterable[str], start_ts: float, end_ts: float
    ) -> dict[str, list[float]]:
        """``{session_id: [timestamp, …]}`` for messages inside ``[start_ts, end_ts]``."""
        ids = [str(s) for s in session_ids if str(s or "").strip()]
        out: dict[str, list[float]] = {}
        if not ids or not (float(end_ts) > float(start_ts)):
            return out
        lo, hi = float(start_ts), float(end_ts)
        if self.mode == "sdk":
            store = self._sdk_store()
            for sid in ids:
                try:
                    page = store.messages.read_transcript_page(
                        sid, self._transcript_read(limit=_ACTIVITY_TAIL_ROWS, latest=True)
                    )
                except Exception:
                    continue
                for row in page.rows or ():
                    ts = getattr(row, "timestamp", None)
                    if ts is None:
                        continue
                    stamp = _as_float(ts)
                    if lo <= stamp <= hi:
                        out.setdefault(sid, []).append(stamp)
            return out
        conn = self._same_conn()
        if conn is None:
            return out
        cols = self._table_columns(conn, "messages")
        if not cols or "timestamp" not in cols:
            return out
        marks, params = self._in_clause(ids)
        try:
            for sid, ts_val in conn.execute(
                f"SELECT session_id, timestamp FROM messages "
                f"WHERE session_id IN ({marks}) AND timestamp>=? AND timestamp<=?",
                (*params, lo, hi),
            ):
                if ts_val is not None:
                    out.setdefault(str(sid), []).append(_as_float(ts_val))
        except sqlite3.Error:
            return out
        return out

    # -- transcript --------------------------------------------------------
    @staticmethod
    def _transcript_read(*, limit: int, latest: bool = False, after_id: int = 0, before_id: int = 0, session_id: str = "") -> Any:
        """One ``TranscriptRead`` over every stored row (``view=ALL`` matches the legacy read).

        Imports only the **public** ``persistence.conversation.messages`` module: ``MessageId`` is a
        non-underscore name that module re-exports, so this never reaches into the private
        ``persistence.core.identity`` for it.
        """
        from persistence.conversation.messages import MessageId, TranscriptCursor, TranscriptRead, TranscriptView

        kwargs: dict[str, Any] = {"view": TranscriptView.ALL, "limit": int(limit)}
        if after_id and after_id > 0:
            kwargs["after_id"] = MessageId(int(after_id))
        elif latest:
            kwargs["latest"] = True
        if before_id and before_id > 0 and session_id:
            kwargs["before_cursor"] = TranscriptCursor.for_lineage(
                position=int(before_id),
                durable_id=MessageId(int(before_id)),
                view=TranscriptView.ALL,
                lineage_root=session_id,
            )
        return TranscriptRead(**kwargs)

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        return {
            "id": _as_int(getattr(row, "id", 0)),
            "role": str(getattr(row, "role", "") or ""),
            "content": str(getattr(row, "content", "") or ""),
            "tool_call_id": str(getattr(row, "tool_call_id", "") or ""),
            "tool_calls": getattr(row, "tool_calls", None),
            # The host store has no ``tool_call_labels`` column on current hosts; the SDK
            # row exposes display labels through ``display_metadata`` instead.
            "tool_call_labels": None,
            "tool_name": str(getattr(row, "tool_name", "") or ""),
            "timestamp": getattr(row, "timestamp", None),
            "finish_reason": str(getattr(row, "finish_reason", "") or ""),
            "reasoning": str(getattr(row, "reasoning", "") or ""),
            "reasoning_content": str(getattr(row, "reasoning_content", "") or ""),
            "display_kind": str(getattr(row, "display_kind", "") or ""),
            "display_metadata": getattr(row, "display_metadata", None),
        }

    def transcript_page(
        self,
        session_id: str,
        *,
        limit: int = 100,
        after_id: int = 0,
        before_id: int = 0,
        include_tools: bool = False,
    ) -> dict[str, Any]:
        """One chronological page of a session's stored rows plus its paging facts.

        Returns ``{"rows", "total_count", "head", "has_more_older"}``: ``rows`` are dicts
        shaped like the old ``SELECT`` columns, ``head`` the newest row id seen,
        ``total_count`` the session's stored message count and ``has_more_older`` whether
        rows exist below this page.
        """
        sid = str(session_id or "").strip()
        lim = max(1, int(limit or 100))
        if not sid:
            return {"rows": [], "total_count": 0, "head": 0, "has_more_older": False}
        if self.mode == "sdk":
            return self._transcript_page_sdk(
                sid, limit=lim, after_id=int(after_id or 0), before_id=int(before_id or 0), include_tools=include_tools
            )
        return self._transcript_page_legacy(
            sid, limit=lim, after_id=int(after_id or 0), before_id=int(before_id or 0), include_tools=include_tools
        )

    def _transcript_page_sdk(self, sid: str, *, limit: int, after_id: int, before_id: int, include_tools: bool) -> dict[str, Any]:
        store = self._sdk_store()
        if store is None:
            return {"rows": [], "total_count": 0, "head": 0, "has_more_older": False}
        want = limit if include_tools else min(limit * _MAX_PAGE_OVERFETCH, limit + _MAX_OVERFETCH_ROWS)
        rows: list[Any] = []
        has_more = False
        try:
            if after_id > 0:
                rows = list(
                    store.messages.read_transcript(
                        sid, self._transcript_read(limit=want + 1, after_id=after_id, session_id=sid)
                    )
                )
                has_more = len(rows) > want
                rows = rows[:want]
            elif before_id > 0:
                page = store.messages.read_transcript_page(
                    sid,
                    self._transcript_read(limit=want + 1, latest=True, before_id=before_id, session_id=sid),
                )
                rows = list(page.rows or ())
                has_more = bool(page.has_more) or len(rows) > want
                rows = rows[-want:]
            else:
                page = store.messages.read_transcript_page(
                    sid, self._transcript_read(limit=want + 1, latest=True, session_id=sid)
                )
                rows = list(page.rows or ())
                has_more = bool(page.has_more) or len(rows) > want
                rows = rows[-want:]
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {"rows": [], "total_count": 0, "head": 0, "has_more_older": False}
        dicts = [self._row_to_dict(row) for row in rows]
        if not include_tools:
            dicts = [row for row in dicts if row["role"] != "tool"]
        dicts = dicts[-limit:]
        rec = self._record(sid)
        total = _as_int(getattr(rec, "message_count", 0)) if rec is not None else 0
        head = max((row["id"] for row in dicts), default=0)
        return {
            "rows": dicts,
            "total_count": total,
            "head": head,
            "has_more_older": bool(has_more) or self._has_older_sdk(sid, dicts),
        }

    def _has_older_sdk(self, sid: str, dicts: Sequence[dict[str, Any]]) -> bool:
        """Rows exist below the oldest row on this page (the API has no cheaper answer)."""
        oldest = min((row["id"] for row in dicts if row["id"]), default=0)
        if oldest <= 0:
            return False
        store = self._sdk_store()
        if store is None:
            return False
        try:
            page = store.messages.read_transcript_page(
                sid, self._transcript_read(limit=1, latest=True, before_id=oldest, session_id=sid)
            )
        except Exception:
            return False
        return bool(page.rows)

    def _transcript_page_legacy(self, sid: str, *, limit: int, after_id: int, before_id: int, include_tools: bool) -> dict[str, Any]:
        conn = self._same_conn()
        if conn is None:
            return {"rows": [], "total_count": 0, "head": 0, "has_more_older": False}
        fields = (
            "id", "role", "content", "tool_call_id", "tool_calls", "tool_name", "tool_call_labels",
            "timestamp", "finish_reason", "reasoning", "reasoning_content", "display_kind", "display_metadata",
        )
        role_filter = "" if include_tools else " AND (role IS NULL OR role!='tool')"
        # A pruned or older store may miss a column the response still carries (a v8 store has
        # no ``tool_call_labels``): select what exists, answer NULL for the rest.
        present = self._table_columns(conn, "messages")
        select_exprs = [f if f in present else f"NULL AS {f}" for f in fields]
        total = 0
        head = 0
        has_more_older = False
        try:
            total = _as_int(
                conn.execute(
                    f"SELECT COUNT(*) FROM messages WHERE session_id=?{role_filter}", (sid,)
                ).fetchone()[0]
            )
            if after_id > 0 and before_id <= 0:
                raw = list(
                    conn.execute(
                        f"SELECT {', '.join(select_exprs)} FROM messages "
                        f"WHERE session_id=? AND id>?{role_filter} ORDER BY id ASC LIMIT ?",
                        (sid, after_id, limit),
                    )
                )
            elif before_id > 0:
                where_extra = " AND id>? AND id<?" if after_id > 0 else " AND id<?"
                params: tuple[Any, ...] = (
                    (sid, after_id, before_id, limit + 1) if after_id > 0 else (sid, before_id, limit + 1)
                )
                fetched = list(
                    conn.execute(
                        f"SELECT {', '.join(select_exprs)} FROM messages "
                        f"WHERE session_id=?{where_extra}{role_filter} ORDER BY id DESC LIMIT ?",
                        params,
                    )
                )
                raw = list(reversed(fetched[:limit]))
                has_more_older = len(fetched) > limit
            else:
                fetched = list(
                    conn.execute(
                        f"SELECT {', '.join(select_exprs)} FROM messages "
                        f"WHERE session_id=?{role_filter} ORDER BY id DESC LIMIT ?",
                        (sid, limit + 1),
                    )
                )
                raw = list(reversed(fetched[:limit]))
                has_more_older = len(fetched) > limit
            head = _as_int(
                conn.execute("SELECT COALESCE(MAX(id),0) FROM messages WHERE session_id=?", (sid,)).fetchone()[0]
            )
        except sqlite3.Error:
            return {"rows": [], "total_count": 0, "head": 0, "has_more_older": False}
        rows = [dict(zip(fields, r)) for r in raw]
        if rows:
            # "Older" means below the oldest row on this page — one query answers it for every
            # branch, exactly like the route that used to carry this SQL itself.
            oldest = min((_as_int(r.get("id")) for r in rows), default=0)
            if oldest > 0:
                try:
                    has_more_older = bool(
                        conn.execute(
                            f"SELECT 1 FROM messages WHERE session_id=? AND id<?{role_filter} LIMIT 1",
                            (sid, oldest),
                        ).fetchone()
                    )
                except sqlite3.Error:
                    has_more_older = has_more_older or False
        return {"rows": rows, "total_count": total, "head": head, "has_more_older": has_more_older}


def state_reader(
    path: str | Path | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    prefer_sdk: bool = True,
) -> StateReader:
    """A :class:`StateReader` over *path* (or a caller-owned *conn*), opened lazily.

    ``None`` when neither a path nor a connection is given: a reader with no store answers
    empty results, exactly like a missing ``state.db`` always did.
    """
    return StateReader(path, conn=conn, prefer_sdk=prefer_sdk)


def reader_for(value: Any, *, path: str | Path | None = None) -> StateReader:
    """Coerce *value* (``None``, a reader, or a caller-owned connection) into a reader.

    Consumers that receive a nullable ``state_conn`` from another module pass it here, so
    the SQL moved out of them in Wave 28.1A still answers for a handle they opened.
    """
    if isinstance(value, StateReader):
        return value
    if (
        value is not None
        and callable(getattr(value, "session_rows", None))
        and callable(getattr(value, "usage_by_session_model", None))
        and callable(getattr(value, "close", None))
    ):
        return value
    if isinstance(value, sqlite3.Connection):
        return StateReader(conn=value)
    return StateReader(path)

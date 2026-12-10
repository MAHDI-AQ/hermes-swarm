"""Fail-safe JSON tool handlers for hermes-swarm v12.0 (9 flat hive_* tools).

Every handler follows ``handler(args: dict, **kwargs) -> str``, returns JSON,
and never raises into the agent loop.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import inspect
import json
import logging
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from . import bus as _bus
from . import loop_driver as _driver
from . import schemas as _schemas
try:
    from . import path_utils as _path_utils
except ImportError:  # pragma: no cover
    _path_utils = None  # type: ignore[assignment]
try:
    from . import domain_packs as _domain_packs
except ImportError:  # pragma: no cover
    _domain_packs = None  # type: ignore[assignment]
try:
    from . import policies as _policies
except ImportError:  # pragma: no cover
    _policies = None  # type: ignore[assignment]
try:
    from . import playbooks as _playbooks
except ImportError:  # pragma: no cover
    _playbooks = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


def _bus_root_for_conn(conn: Any) -> str:
    """Resolve the bus_root directory corresponding to an open SQLite connection."""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for r in rows:
            db_p = str(r[2] if len(r) > 2 else "").strip()
            if db_p and db_p != ":memory:":
                return str(Path(db_p).resolve().parent)
    except Exception:
        pass
    try:
        return str(_bus.resolve_bus_root())
    except Exception:
        return ""


def _read_qa_gate_mode(ctx: Any) -> str:
    for key in ("swarm_qa_gate_mode", "qa_gate_mode"):
        if ctx is not None and hasattr(ctx, "get_config"):
            with contextlib.suppress(Exception):
                v = str(ctx.get_config(key) or "").strip().lower()
                if v in ("strict", "adaptive", "advisory"):
                    return v
    return "strict"


def _validate_citation_oracle_claims(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    args: dict[str, Any],
) -> str | None:
    """Enforce citation oracle claims when scopes.oracle_manifest_json sets oracle_type='citations'."""
    manifest = _driver._json_loads(scope_row.get("oracle_manifest_json"), {})
    if not isinstance(manifest, dict):
        return None
    if str(manifest.get("oracle_type") or "").strip().lower() != "citations":
        return None
    claims = args.get("claims")
    if not isinstance(claims, list) or not claims:
        return "Citation oracle requires non-empty claims=[{text, source}] on hive_submit(outcome='done')."
    art_rows = conn.execute(
        "SELECT id, name FROM artifacts WHERE scope_id = ?",
        (scope_id,),
    ).fetchall()
    valid_art_ids = {str(r["id"]) for r in art_rows}
    valid_art_names = {str(r["name"] or "").strip().lower() for r in art_rows if str(r["name"] or "").strip()}
    proj_root = _scope_project_root(conn, scope_id)
    for idx, cl in enumerate(claims):
        if not isinstance(cl, dict):
            return f"Citation oracle claim #{idx + 1} must be an object with text and source."
        text_v = str(cl.get("text") or "").strip()
        src_v = str(cl.get("source") or cl.get("artifact_id") or cl.get("uri") or cl.get("url") or "").strip()
        if not text_v or not src_v:
            return f"Citation oracle claim #{idx + 1} requires non-empty text and source."
        src_low = src_v.lower()
        if src_low.startswith(("http://", "https://")):
            continue
        if src_low.startswith("file://"):
            fpath = Path(src_v[7:].lstrip("/")) if os.name == "nt" and len(src_v) > 9 and src_v[8] == ":" else Path(src_v[7:])
            if fpath.exists():
                continue
            return f"Citation oracle claim #{idx + 1} references missing file URI {src_v!r}."
        if src_low.startswith("artifact:"):
            aid = src_v.split(":", 1)[1].strip()
            if aid in valid_art_ids or aid.lower() in valid_art_names:
                continue
            return f"Citation oracle claim #{idx + 1} references nonexistent artifact handle {src_v!r}."
        if src_v in valid_art_ids or src_low in valid_art_names:
            continue
        cand = Path(src_v)
        if not cand.is_absolute() and proj_root:
            cand = Path(proj_root) / cand
        if cand.exists():
            continue
        return f"Citation oracle claim #{idx + 1} references unverified/nonexistent source {src_v!r}."
    return None

_CTX_LOCK = threading.Lock()
_PLUGIN_CTX: Any = None
_AUTO_OPEN_LOCK = threading.Lock()
_SESSION_OPEN_LOCKS: dict[str, threading.Lock] = {}


def _session_open_lock(session_id: str) -> threading.Lock:
    key = (session_id or "__default__").strip() or "__default__"
    with _AUTO_OPEN_LOCK:
        lk = _SESSION_OPEN_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _SESSION_OPEN_LOCKS[key] = lk
        return lk


def set_ctx(ctx: Any) -> None:
    """Bind the active PluginContext for handlers like hive_spawn/hive_wake."""
    global _PLUGIN_CTX
    with _CTX_LOCK:
        _PLUGIN_CTX = ctx


def get_ctx() -> Any:
    with _CTX_LOCK:
        return _PLUGIN_CTX


_PROBE_CMD_RE = re.compile(
    r"(?:^|[;&|\s])(?:diff\s+-u|git\s+diff\b|curl\s+|node\s+-e\b|node\s+--(?:check|test)\b|python3?\s+-c\b|python3?\s+-m\s+py_compile\b|pytest\b|npx\s+playwright\b|wc\b|jq\b|csv(?:kit|look|stat)?\b|linkcheck\b|lynx\b)",
    re.IGNORECASE,
)


def _is_verification_probe_cmd(ran_cmd: str) -> bool:
    """Return True when ran_cmd is a recognized exit-0 verification probe."""
    return bool(ran_cmd and _PROBE_CMD_RE.search(ran_cmd))


def _cmd_satisfies_compat(need_cmd: str, ran_cmd: str) -> bool:
    need = (need_cmd or "").strip()
    if not need:
        return True
    if _is_verification_probe_cmd(ran_cmd):
        return True
    fn = getattr(_bus, "_cmd_satisfies", None)
    if callable(fn):
        try:
            return bool(fn(need, ran_cmd))
        except Exception:
            pass
    norm = getattr(_bus, "_norm_cmd", None)
    n_need = norm(need) if callable(norm) else " ".join(need.split())
    n_ran = norm(ran_cmd or "") if callable(norm) else " ".join((ran_cmd or "").split())
    if not n_need:
        return True
    if n_need in n_ran:
        return True
    for sep in ("&&", ";"):
        if sep in n_ran:
            tail = n_ran.split(sep, 1)[1].strip()
            if n_need in tail:
                return True
    return False


def _plugin_module() -> Any:
    pkg = sys.modules.get(__package__) if __package__ else None
    if pkg is None:
        pkg = sys.modules.get("hermes_swarm") or sys.modules.get("packages.plugin") or sys.modules.get("plugin")
    return pkg


def _cleanup_scope_headless_tabs(scope_id: str) -> None:
    if not scope_id:
        return
    candidates = [
        sys.modules.get(__package__) if __package__ else None,
        sys.modules.get("hermes_swarm"),
        sys.modules.get("packages.plugin"),
        sys.modules.get("plugin"),
    ]
    seen: set[int] = set()
    for pkg in candidates:
        if pkg is None or id(pkg) in seen:
            continue
        seen.add(id(pkg))
        fn = getattr(pkg, "cleanup_scope_headless_tabs", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(scope_id)
            return


def _ensure_watchdog_started(ctx: Any) -> None:
    if ctx is None:
        return
    try:
        from . import watchdog as _watchdog
        fn = getattr(_watchdog, "ensure_started", None)
        if callable(fn):
            fn(ctx)
    except Exception as exc:
        logger.debug("watchdog.ensure_started skipped: %s", exc)


def _resolve_watchdog_pause_if_owner(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    session_id: str,
) -> None:
    if not session_id:
        return
    canon = _canonical_session(conn, scope_id, session_id)
    root_id = str(scope_row.get("root_swarm_id") or scope_id)
    root_scope = _bus.scope_get(conn, root_id) if root_id != scope_id else scope_row
    owners = {
        str(scope_row.get("owner_session") or ""),
        str((root_scope or {}).get("owner_session") or ""),
    }
    owners.discard("")
    if canon not in owners and session_id not in owners:
        return
    fn = getattr(_bus, "resolve_watchdog_pause", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            fn(conn, scope_id, canon or session_id)
    mute_fn = getattr(_bus, "scope_set_watchdog_muted", None)
    if callable(mute_fn):
        with contextlib.suppress(Exception):
            mute_fn(conn, scope_id, False)
    wd_get = getattr(_bus, "scope_watchdog_state_get", None)
    wd_set = getattr(_bus, "scope_watchdog_state_set", None)
    if callable(wd_get) and callable(wd_set):
        with contextlib.suppress(Exception):
            st_wd = dict(wd_get(conn, scope_id) or {})
            if st_wd.get("muted"):
                st_wd["muted"] = False
                wd_set(conn, scope_id, st_wd)


_VALID_DOMAINS = frozenset({"software", "research", "planning", "design", "writing", "ops"})
_DOMAIN_ALIASES = {"data": "research", "analytics": "research", "experiments": "research", "l10n": "writing", "localization": "writing"}


def _infer_domain_profile(
    goal: str,
    constraints: str,
    acceptance: str,
    explicit_domain: str = "auto",
    ctx: Any = None,
) -> str:
    """Resolve or infer domain preset ('software', 'research', 'planning', 'design', 'writing', 'ops')."""
    dom = (explicit_domain or "").strip().lower()
    dom = _DOMAIN_ALIASES.get(dom, dom)
    if dom in _VALID_DOMAINS:
        return dom
    blob = f"{goal} {constraints} {acceptance}".lower()
    if any(
        k in blob
        for k in (
            "pytest", "npm ", "server", "api", "endpoint", "repo", "typescript", "python",
            "react", "bug", "refactor", "simulator", "frontend", "backend", "e2e", "unit test",
        )
    ):
        return "software"
    for cand, kws in (
        ("research", ("research", "literature", "survey", "citations", "compare sources", "fact-check", "competitive intel", "benchmark", "dataset", "analytics")),
        ("planning", ("roadmap", "milestone", "strategy", "project plan", "timeline", "risk matrix", "prd", "gtm", "pricing")),
        ("design", ("wireframe", "brand", "typography", "illustration", "figma", "visual layout")),
        ("writing", ("article", "essay", "blog post", "press release", "whitepaper", "copywriting", "localization", "translate")),
        ("ops", ("runbook", "incident", "compliance", "audit", "procurement", "checklist")),
    ):
        if any(k in blob for k in kws):
            return cand
    if ctx is not None and hasattr(ctx, "session_cwd"):
        with contextlib.suppress(Exception):
            cwd = str(ctx.session_cwd() or "").strip()
            if cwd and Path(cwd).is_dir():
                for marker in (".git", "package.json", "pyproject.toml", "Cargo.toml", "go.mod", "Makefile"):
                    if (Path(cwd) / marker).exists():
                        return "software"
    return "software"


def _wake_coordinator_on_leaf_submit(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    canon_caller: str,
    caller_role: str,
    caller_label: str,
    step_id: int,
    summary: str,
    ctx: Any,
) -> dict[str, Any] | None:
    """Coalesce-wake an active @coordinator/@lead (never the root user session) when a leaf submits."""
    if _driver.is_coordinator_role(caller_role):
        return None
    if not scope_row or scope_row.get("state") == "closed" or scope_row.get("closed_ts"):
        return None
    coord = conn.execute(
        "SELECT role_name, child_session FROM roster "
        "WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
        "ORDER BY started_ts ASC LIMIT 1",
        (scope_id,),
    ).fetchone()
    if coord is not None:
        dest_sess = str(coord["child_session"] or "")
        dest_name = str(coord["role_name"] or "coordinator")
        audience = "coordinator"
    elif scope_row.get("parent_scope_id"):
        root_id = str(scope_row.get("root_swarm_id") or scope_id)
        root_sc = _bus.scope_get(conn, root_id) or {}
        root_own = str(root_sc.get("owner_session") or "")
        dest_sess = str(scope_row.get("owner_session") or "")
        if not dest_sess or dest_sess == root_own:
            return None
        dest_name = "coordinator"
        audience = "coordinator"
    else:
        return None
    if not dest_sess or (canon_caller and dest_sess == canon_caller):
        return None
    root_id = str(scope_row.get("root_swarm_id") or scope_id)
    notice = f"@{dest_name} @{caller_label} submitted work: {_driver._clip(summary, 1000)}"
    alloc_ticket = getattr(_driver, "allocate_wake_ticket", None)
    wake_ticket = 0
    if callable(alloc_ticket):
        with contextlib.suppress(Exception):
            wake_ticket = int(alloc_ticket())
    try:
        return _driver.notify_owner_or_wake(
            conn,
            root_id,
            scope_id,
            dest_sess,
            notice,
            ctx=ctx,
            audience=audience,
            ticket=wake_ticket,
            step_id=0,
            by_session=canon_caller,
        )
    except Exception:
        return None


def _db_path() -> str:
    fn = getattr(_bus, "db_path", None)
    if callable(fn):
        try:
            return str(fn())
        except Exception:
            pass
    home = os.environ.get("HERMES_HOME")
    if not home and os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidate = Path(local) / "hermes"
            if candidate.exists():
                home = str(candidate)
    if not home:
        home = str(Path.home() / ".hermes")
    return str(Path(home) / "plugin-data" / "swarm-bus" / "swarm_bus.db")


def _connect() -> Any:
    return _bus.connect(_db_path())


_DEFAULT_DB_PATH_FN = _db_path


def _is_explicit_db_override() -> tuple[bool, str]:
    """Return (is_override, base_or_override_path) honoring test _db_path monkeypatches & env overrides."""
    env_ov = str(os.environ.get("HERMES_SWARM_DB_PATH") or "").strip()
    cur = env_ov or str(_db_path() or "").strip()
    if env_ov:
        return True, cur
    if _db_path is not _DEFAULT_DB_PATH_FN:
        return True, cur
    with contextlib.suppress(Exception):
        bus_fn = getattr(_bus, "db_path", None)
        bus_cur = str(bus_fn() or "").strip() if callable(bus_fn) else ""
        if cur and bus_cur and Path(cur).resolve() != Path(bus_cur).resolve():
            return True, cur
    return False, cur


def _conn_db_file(conn: Any) -> str:
    """Return actual DB file backing conn, falling back to _db_path()."""
    if conn is not None:
        conn_path_fn = getattr(_bus, "_conn_db_path", None)
        if callable(conn_path_fn):
            with contextlib.suppress(Exception):
                raw = str(conn_path_fn(conn) or "").strip()
                if raw and raw not in (":memory:", "file::memory:") and not raw.startswith("file:"):
                    return raw
    return _db_path()


def _partition_owner_for_scope(conn: Any, scope: dict[str, Any] | None = None) -> str:
    """Return root_owner_session iff conn lives in a per-owner partition DB, else ''."""
    if conn is None:
        return ""
    part_fn = getattr(_bus, "_partition_context_for_conn", None)
    if not callable(part_fn) or part_fn(conn) is None:
        return ""
    sc = dict(scope or {})
    root_id = str(sc.get("root_swarm_id") or sc.get("scope_id") or "").strip()
    if root_id:
        root_sc = _bus.scope_get(conn, root_id)
        if isinstance(root_sc, dict) and root_sc.get("owner_session"):
            return str(root_sc["owner_session"]).strip()
    own = str(sc.get("owner_session") or "").strip()
    if own and not sc.get("parent_scope_id"):
        return own
    lineage_fn = getattr(_bus, "lineage_resolve", None)
    if callable(lineage_fn) and root_id:
        with contextlib.suppress(Exception):
            route = lineage_fn(scope_id=root_id)
            if isinstance(route, dict) and route.get("root_owner_session"):
                return str(route["root_owner_session"]).strip()
    return own


def _connect_for_session(
    args: dict[str, Any] | None,
    session_id: str,
    *,
    create_for_owner: bool = False,
) -> tuple[Any | None, Path | None, bool]:
    """Open caller's partitioned DB (or explicit override DB), returning (conn, db_file, should_close)."""
    is_ov, cur = _is_explicit_db_override()
    if is_ov:
        ov_path = Path(cur)
        db_for_fn = getattr(_bus, "db_path_for_session", None)
        if callable(db_for_fn):
            target = db_for_fn(session_id, create_for_owner=create_for_owner, base_db_path=cur, explicit_override=cur)
            if target is not None:
                ov_path = Path(target)
        return _bus.connect(str(ov_path)), ov_path, False

    sess = str(session_id or "").strip()
    if not sess:
        return None, None, False
    explicit_sid = _text((args or {}).get("scope_id"), "scope_id").strip() if isinstance(args, dict) else ""
    target_path: Path | None = None
    resolve_fn = getattr(_bus, "lineage_resolve", None)
    if explicit_sid and callable(resolve_fn):
        route = resolve_fn(sess, scope_id=explicit_sid, base_db_path=cur)
        if isinstance(route, dict) and route.get("db_path"):
            target_path = Path(route["db_path"])
    if target_path is None:
        db_for_fn = getattr(_bus, "db_path_for_session", None)
        if callable(db_for_fn):
            res = db_for_fn(sess, create_for_owner=create_for_owner, base_db_path=cur)
            if res is not None:
                target_path = Path(res)
    if target_path is None:
        return None, None, False
    if not create_for_owner and not target_path.is_file():
        return None, None, False
    try:
        if "pooled" in inspect.signature(_bus.connect).parameters:
            return _bus.connect(target_path, pooled=False), target_path, True
    except Exception:
        pass
    return _bus.connect(target_path), target_path, False


def _no_conn_fail(args: dict[str, Any] | None, *, default_msg: str = "no active scope for this session") -> str:
    explicit = _text((args or {}).get("scope_id"), "scope_id").strip() if isinstance(args, dict) else ""
    if explicit:
        return _fail("Not authorized to access the requested scope.")
    return _fail(default_msg)


class _ToolCtx:
    """Centralized DB/scope/session resolution context for hive_* tool handlers."""

    __slots__ = (
        "args",
        "conn",
        "db_file",
        "close_conn",
        "checkpoint_db",
        "scope_id",
        "scope_row",
        "canon_caller",
        "caller_name",
        "ctx",
        "error",
    )

    def __init__(
        self,
        args: dict[str, Any],
        conn: Any = None,
        db_file: Path | None = None,
        close_conn: bool = False,
        scope_id: str | None = None,
        scope_row: dict[str, Any] | None = None,
        canon_caller: str = "",
        caller_name: str = "owner",
        ctx: Any = None,
        error: str = "",
    ) -> None:
        self.args = args
        self.conn = conn
        self.db_file = db_file
        self.close_conn = close_conn
        self.checkpoint_db: Path | None = None
        self.scope_id = scope_id or ""
        self.scope_row = scope_row or {}
        self.canon_caller = canon_caller
        self.caller_name = caller_name
        self.ctx = ctx
        self.error = error


@contextlib.contextmanager
def _open_tool_ctx(
    raw_args: Any,
    session_id: str = "",
    *,
    create_for_owner: bool = False,
    prefer_owned: bool = False,
    require_scope: bool = True,
    missing_scope_msg: str = "no active scope for this session",
    kwargs: dict[str, Any] | None = None,
):
    """Resolve args, partitioned bus connection, scope, and caller identity with automatic cleanup."""
    args = _unwrap_args(raw_args)
    conn = None
    db_file: Path | None = None
    close_conn = False
    tctx = _ToolCtx(args=args, ctx=(kwargs or {}).get("ctx") or get_ctx())
    try:
        try:
            conn, db_file, close_conn = _connect_for_session(args, session_id, create_for_owner=create_for_owner)
            if conn is None:
                tctx.error = _no_conn_fail(args, default_msg=missing_scope_msg)
                yield tctx
                return
        except Exception as exc:
            tctx.error = _fail(f"bus unavailable: {exc}")
            yield tctx
            return
        tctx.conn = conn
        tctx.db_file = db_file
        tctx.close_conn = close_conn
        if require_scope:
            try:
                scope_id = _resolve_scope_id(conn, args, session_id, prefer_owned=prefer_owned)
            except ValueError as exc:
                tctx.error = _fail(str(exc))
                yield tctx
                return
            if not scope_id:
                tctx.error = _fail(missing_scope_msg)
                yield tctx
                return
            tctx.scope_id = scope_id
            tctx.scope_row = _bus.scope_get(conn, scope_id) or {}
            tctx.canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
            tctx.caller_name = _caller_name(conn, scope_id, session_id)
        yield tctx
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()
        if tctx.checkpoint_db is not None:
            with contextlib.suppress(Exception):
                chk_fn = getattr(_bus, "close_and_checkpoint", None)
                if callable(chk_fn):
                    chk_fn(tctx.checkpoint_db)


def _check_opt_in_before_open(session_id: str, args: dict[str, Any]) -> None:
    """Enforce opt-in gate BEFORE creating any partitioned SQLite files on disk."""
    sess = str(session_id or "").strip()
    if not sess:
        raise ValueError("Not authorized to access the requested scope.")
    pkg = _plugin_module()
    gate_fn = getattr(pkg, "is_swarm_opt_in_allowed", None) if pkg is not None else None
    if callable(gate_fn):
        allowed, gate_reason = gate_fn(sess, args)
        if not allowed:
            raise ValueError(
                gate_reason
                or "Swarm launch blocked: user did not invoke /swarm or explicitly request a swarm."
            )


def _scrub(text: str) -> str:
    out = text or ""
    try:
        path = _db_path()
    except Exception:
        path = ""
    for needle in (path, path.replace("\\", "/") if path else ""):
        if needle:
            out = out.replace(needle, "<bus-db>")
    return out


def _ok(**fields: Any) -> str:
    return json.dumps({"ok": True, **fields})


_ERROR_CODE_RULES: tuple[tuple[str, str, bool], ...] = (
    ("already belongs to another session", "scope_id_conflict", False),
    ("depends_on cycle detected", "invalid_param", False),
    ("only an active @coordinator", "unauthorized", False),
    ("only @coordinator or @lead", "unauthorized", False),
    ("not authorized", "unauthorized", False),
    ("bus unavailable", "bus_unavailable", True),
    ("database is locked", "bus_busy", True),
    ("busy", "bus_busy", True),
    ("timed out", "timeout", True),
    ("timeout", "timeout", True),
    ("internal error", "internal_error", True),
    ("is required", "missing_param", False),
    ("required", "missing_param", False),
    ("must be one of", "invalid_param", False),
    ("must be", "invalid_param", False),
    ("invalid", "invalid_param", False),
    ("unknown", "invalid_param", False),
    ("not found", "not_found", False),
    ("no matching", "not_found", False),
    ("no active scope", "no_scope", False),
    ("already closed", "scope_closed", False),
    ("is closed", "scope_closed", False),
    ("cancelled", "scope_closed", False),
    ("spawn @coordinator first", "coordinator_required", False),
    ("vision-only", "coordinator_required", False),
    ("independent verification required", "verification_required", False),
    ("run verification checks", "evidence_required", False),
    ("already active", "conflict", False),
    ("held by", "conflict", False),
    ("conflict", "conflict", False),
    ("budget", "budget_exceeded", False),
)


def _classify_error(error: str) -> tuple[str, bool]:
    low = str(error or "").lower()
    for needle, code, retryable in _ERROR_CODE_RULES:
        if needle in low:
            return code, retryable
    return "rejected", False


def _fail(error: str, **extra: Any) -> str:
    """Uniform actionable error payload: {ok: False, error, error_code, retryable, hint, ...}."""
    clean = _scrub(error)
    payload: dict[str, Any] = {"ok": False, "error": clean, **extra}
    code, retryable = _classify_error(clean)
    payload.setdefault("error_code", code)
    payload.setdefault("retryable", retryable)
    if "hint" not in payload:
        nxt = extra.get("next")
        if isinstance(nxt, str) and nxt.strip():
            payload["hint"] = nxt.strip()
        elif retryable:
            payload["hint"] = "Transient condition; retry the same call shortly."
    return json.dumps(payload)


def _unwrap_args(raw_args: Any) -> dict[str, Any]:
    """Unwrap accidental {"arguments": {...}} or {"input": {...}} tool wrapper payloads."""
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                raw_args = parsed
        except Exception:
            return {}
    if not isinstance(raw_args, dict):
        return {}
    wrap_keys = ("arguments", "input", "args", "params")
    for wrap_key in wrap_keys:
        inner = raw_args.get(wrap_key)
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except Exception:
                inner = None
        if isinstance(inner, dict) and inner and set(raw_args.keys()) <= set(wrap_keys):
            return dict(inner)
    return dict(raw_args)


def _parse_bool(value: Any, default: bool | None = None) -> bool | None:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off", ""):
            return False
        raise ValueError(f"expected boolean, got {value!r}")
    return bool(value)


def _text(value: Any, field: str, *, limit: int | None = None) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        value = "true" if value else "false"
    elif isinstance(value, (int, float)):
        value = str(value)
    elif not isinstance(value, str):
        raise ValueError(f"{field} must be a string, got {type(value).__name__}")
    return value[:limit] if limit else value


def _int(value: Any, default: int, *, low: int | None = None, high: int | None = None) -> int:
    try:
        out = int(value)
    except (TypeError, ValueError):
        out = default
    if low is not None:
        out = max(low, out)
    if high is not None:
        out = min(high, out)
    return out


def _str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        if s.startswith("[") and s.endswith("]"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
            except Exception:
                pass
        return [part.strip() for part in s.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip()]
    raise ValueError(f"expected list of strings, got {type(value).__name__}")


def _guess_attachment_kind(path_obj: Path) -> str:
    ext = path_obj.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
        return "image"
    if ext in (".diff", ".patch"):
        return "diff"
    if ext == ".log":
        return "log"
    if ext in (".json", ".csv", ".parquet"):
        return "data"
    if ext in (".md", ".txt", ".html"):
        return "report"
    return "file"


def _attachment_inspect_hint(kind: str) -> str:
    return "inspect with vision_analyze" if (kind or "").lower() in ("image", "screenshot", "visual_diff") else "inspect with read_file"


_OUTSIDE_PATH_ERR = "Path is outside the allowed workspace and scratch directories."
_WS_ROOT_KEYS = (
    "cwd",
    "project_root",
    "repo_root",
    "workspace_root",
    "workdir",
    "work_dir",
    "workspace",
    "root_dir",
)
_REAL_SCOPE_PATH_RE = re.compile(r"^(?:[A-Za-z]:[/\\]|/(?!sw-|sp-|scope))")


def _hermes_home_path() -> Path:
    """Resolve current HERMES_HOME directory cleanly."""
    if _path_utils is not None and callable(getattr(_path_utils, "hermes_home", None)):
        with contextlib.suppress(Exception):
            return Path(_path_utils.hermes_home()).expanduser()
    fn = getattr(_driver, "_hermes_home_root", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            raw = str(fn() or "").strip()
            if raw:
                return Path(raw).expanduser()
    home = os.environ.get("HERMES_HOME", "").strip()
    if not home and os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            candidate = Path(local) / "hermes"
            if candidate.exists():
                return candidate
    if home:
        return Path(home).expanduser()
    return Path.home() / ".hermes"


_SYSTEM_WS_DIRS = (
    "/etc/",
    "/usr/",
    "/bin/",
    "/sbin/",
    "/var/",
    "/proc/",
    "/sys/",
    "/dev/",
    "/boot/",
    "/system/",
)
_PROJECT_MARKERS = (".git", "package.json", "pyproject.toml", "Cargo.toml", "go.mod", "Makefile")
_WS_TEXT_LABELED_RE = re.compile(
    r"(?:project[_ ]root|repo[_ ]root|workspace[_ ]root|workspace|workdir|work_dir|cwd|directory|repo)"
    r"\s*[:=]\s*(?:\"([^\"]+)\"|'([^']+)'|`([^`]+)`|([^\s,;()\"'`<>]+))",
    re.IGNORECASE,
)
_WS_TEXT_QUOTED_RE = re.compile(r"(?:[\"'`])((?:[A-Za-z]:[/\\]|/[^/\s])[^\"'`\r\n]+)(?:[\"'`])")
_WS_TEXT_WIN_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]:[/\\][^\s\"'`()\[\]{}<>,;!?]+)")
_WS_TEXT_POSIX_RE = re.compile(r"(?<![:/A-Za-z0-9_.])(/[A-Za-z0-9._~+-]+(?:/[A-Za-z0-9._~+-]+)+)")


_READONLY_DEP_DIRS = frozenset({".venv", "venv", "node_modules", "__pycache__"})


def _has_ntfs_ads_or_trailing_junk(raw_path: str) -> bool:
    """Reject NTFS Alternate Data Streams (file:stream) and Windows trailing dot/space evasions."""
    if _path_utils is not None and callable(getattr(_path_utils, "has_ntfs_ads_or_trailing_junk", None)):
        with contextlib.suppress(Exception):
            return bool(_path_utils.has_ntfs_ads_or_trailing_junk(raw_path))
    s = str(raw_path or "")
    if not s:
        return False
    # Drive prefix X: is allowed at index 1; any other ':' indicates ADS or scheme confusion.
    check_colon = s[2:] if (len(s) >= 2 and s[1] == ":" and s[0].isalpha()) else s
    if ":" in check_colon:
        return True
    if os.name == "nt":
        for seg in s.replace("\\", "/").split("/"):
            if seg and seg not in (".", "..") and (seg.endswith(".") or seg.endswith(" ")):
                return True
    return False


def _is_symlink_or_reparse_point(p: Path) -> bool:
    """Return True if *p* is a POSIX symlink OR Windows NTFS reparse point (junction/symlink)."""
    try:
        if p.is_symlink():
            return True
    except Exception:
        return True
    try:
        st = os.lstat(p)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if bool(getattr(st, "st_file_attributes", 0) & reparse_flag):
            return True
    except FileNotFoundError:
        return False
    except Exception:
        return True
    return False


def _has_reparse_or_symlink_ancestor(p: Path, *, allow_readonly_deps: bool = False) -> bool:
    """Return True if *p* or any component of *p* is a symlink or NTFS reparse point."""
    if _path_utils is not None and callable(getattr(_path_utils, "has_reparse_or_symlink_ancestor", None)):
        with contextlib.suppress(Exception):
            sig = inspect.signature(_path_utils.has_reparse_or_symlink_ancestor)
            if "allow_readonly_deps" in sig.parameters:
                return bool(_path_utils.has_reparse_or_symlink_ancestor(p, allow_readonly_deps=allow_readonly_deps))
            if not allow_readonly_deps:
                return bool(_path_utils.has_reparse_or_symlink_ancestor(p))
    try:
        cur = Path(p.anchor) if p.anchor else Path("/")
        parts = p.parts[1:] if p.anchor else p.parts
        for idx, part in enumerate(parts):
            cur = cur / part
            if os.name != "nt" and idx < 1 and cur.is_symlink():
                continue
            if allow_readonly_deps and str(part or "").strip().lower() in _READONLY_DEP_DIRS and idx < len(parts) - 1:
                continue
            if _is_symlink_or_reparse_point(cur):
                return True
        return False
    except Exception:
        return True


def _is_safe_workspace_dir(p: Path) -> bool:
    """Reject system, symlink/junction, bare-container, home, tempdir root, and Hermes internal runtime dirs."""
    try:
        raw = str(p or "").strip()
        if not raw or raw in ("/", "\\") or len(p.parts) < 2:
            return False
        if any(ch in raw for ch in ("\x00", "\r", "\n", "*", "?", "[", "]")):
            return False
        lex_p = Path(os.path.abspath(os.path.expanduser(raw)))
        if len(lex_p.parts) < 2:
            return False
        if _is_symlink_or_reparse_point(lex_p) or _has_reparse_or_symlink_ancestor(lex_p):
            return False
        res = Path(os.path.realpath(lex_p))
        if len(res.parts) < 2:
            return False
        if _is_symlink_or_reparse_point(res) or _has_reparse_or_symlink_ancestor(res):
            return False

        for cand in (lex_p, res):
            norm = str(cand).replace("\\", "/").lower().rstrip("/") + "/"
            if any(norm.startswith(sp) for sp in _SYSTEM_WS_DIRS):
                return False
            if re.match(r"^[a-z]:/(?:windows|program files|program files \(x86\))/", norm):
                return False
            if len(cand.parts) == 2 and cand.parts[1].lower() in ("users", "home", "tmp", "var", "opt", "mnt"):
                return False

        lex_norm = os.path.normcase(str(lex_p))
        res_norm = os.path.normcase(str(res))
        home_lex = Path(os.path.abspath(os.path.expanduser("~")))
        home_res = Path(os.path.realpath(home_lex))
        temp_lex = Path(os.path.abspath(tempfile.gettempdir()))
        temp_res = Path(os.path.realpath(temp_lex))
        hh_lex = Path(os.path.abspath(_hermes_home_path()))
        hh_res = Path(os.path.realpath(hh_lex))

        for forbidden_root in (home_lex, home_res, temp_lex, temp_res, hh_lex, hh_res):
            f_norm = os.path.normcase(str(forbidden_root))
            if lex_norm == f_norm or res_norm == f_norm:
                return False

        # Never allow any ancestor container that encloses HERMES_HOME or Path.home()
        if _is_path_under_root(hh_res, res) or _is_path_under_root(hh_lex, lex_p):
            return False
        if _is_path_under_root(home_res, res) or _is_path_under_root(home_lex, lex_p):
            return False

        for internal_sub in ("plugin-data", "cache", "sessions", "memories", "blobs", "scratch"):
            sub_lex = Path(os.path.abspath(str(hh_lex / internal_sub)))
            sub_res = Path(os.path.realpath(str(hh_res / internal_sub)))
            for sub_p in (sub_lex, sub_res):
                s_norm = os.path.normcase(str(sub_p))
                if (
                    lex_norm == s_norm
                    or res_norm == s_norm
                    or _is_path_under_root(lex_p, sub_p)
                    or _is_path_under_root(res, sub_p)
                ):
                    return False
        return True
    except Exception:
        return False


def _prefer_repo_root(dir_path: Path) -> Path:
    """Climb at most 3 safe parents when a project marker identifies an enclosing repo root."""
    try:
        stop_norms = {
            os.path.normcase(str(x))
            for x in (Path.home(), _hermes_home_path(), Path(tempfile.gettempdir()))
        }
    except Exception:
        stop_norms = set()
    cur = dir_path
    for _ in range(4):
        if len(cur.parts) < 2 or not _is_safe_workspace_dir(cur):
            break
        if os.path.normcase(str(cur)) in stop_norms:
            break
        try:
            if any((cur / marker).exists() for marker in _PROJECT_MARKERS):
                return cur
        except Exception:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return dir_path


def _resolve_ws_dir_token(
    raw: str,
    *,
    allow_file_parent: bool = True,
    prefer_repo_for_file: bool = True,
    allow_existing_dir_only: bool = False,
) -> str:
    """Validate an explicit filesystem path candidate, returning a workspace dir or ''."""
    s = str(raw or "").strip().strip("\"'`").rstrip(".,;:)]}")
    if not s or "://" in s or any(ch in s for ch in ("\x00", "\r", "\n", "*", "?", "[", "]")):
        return ""
    if s.startswith("//") or not re.match(r"^(?:[A-Za-z]:[/\\]|/|~(?:[/\\]|$))", s):
        return ""
    try:
        abs_p = Path(os.path.abspath(os.path.expanduser(s)))
    except Exception:
        return ""
    if len(abs_p.parts) < 2 or _is_symlink_or_reparse_point(abs_p) or _has_reparse_or_symlink_ancestor(abs_p):
        return ""
    try:
        if abs_p.is_dir():
            if not _is_safe_workspace_dir(abs_p):
                return ""
            out_p = _prefer_repo_root(abs_p) if (prefer_repo_for_file and allow_file_parent) else abs_p
            return str(out_p)
    except Exception:
        return ""
    if allow_existing_dir_only:
        return ""
    looks_like_file = False
    try:
        looks_like_file = abs_p.is_file() or (
            not abs_p.exists()
            and bool(abs_p.suffix)
            and 1 <= len(abs_p.suffix) <= 12
            and not any(ch in abs_p.suffix for ch in ("/", "\\", " "))
        )
    except Exception:
        return ""
    if looks_like_file:
        if not allow_file_parent:
            return ""
        parent = abs_p.parent
        try:
            if parent.is_dir() and _is_safe_workspace_dir(parent):
                return str(_prefer_repo_root(parent) if prefer_repo_for_file else parent)
            if not parent.exists() and not _is_symlink_or_reparse_point(parent) and _is_safe_workspace_dir(parent):
                gp = parent.parent
                if gp != parent and gp.is_dir() and len(gp.parts) >= 3 and _is_safe_workspace_dir(gp):
                    return str(_prefer_repo_root(gp) if prefer_repo_for_file else gp)
        except Exception:
            return ""
        return ""
    parent = abs_p.parent
    try:
        if (
            parent.is_dir()
            and len(parent.parts) >= 2
            and _is_safe_workspace_dir(parent)
            and _is_safe_workspace_dir(abs_p)
        ):
            return str(abs_p)
    except Exception:
        return ""
    return ""


def _iter_text_path_candidates(blob: str) -> list[str]:
    """Yield explicit filesystem path strings mentioned in goal/brief prose cleanly."""
    if not blob:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def _push(tok: str) -> None:
        cleaned = str(tok or "").strip().strip("\"'`").rstrip(".,;:)]}")
        if cleaned and "://" not in cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)

    for m in _WS_TEXT_LABELED_RE.finditer(blob):
        _push(next((g for g in m.groups() if g), ""))
    for m in _WS_TEXT_QUOTED_RE.finditer(blob):
        _push(m.group(1))
    for m in _WS_TEXT_WIN_RE.finditer(blob):
        _push(m.group(1))
    for m in _WS_TEXT_POSIX_RE.finditer(blob):
        start = m.start(1)
        if start >= 2 and blob[start - 2 : start] == "//":
            continue
        _push(m.group(1))
    return out


def _extract_explicit_workspace_root(
    args: dict[str, Any] | None = None,
    *,
    texts: tuple[Any, ...] = (),
    paths: list[str] | tuple[str, ...] = (),
) -> str:
    """Extract an existing project/workspace directory (or dir with existing parent) from args, text, or paths."""
    if isinstance(args, dict):
        for wk in _WS_ROOT_KEYS:
            val = args.get(wk)
            if isinstance(val, str) and val.strip():
                hit = _resolve_ws_dir_token(val, allow_file_parent=False, prefer_repo_for_file=False)
                if hit:
                    return hit
    text_blobs = [str(t or "") for t in texts if t]
    for existing_only in (True, False):
        for blob in text_blobs:
            for cand_tok in _iter_text_path_candidates(blob):
                hit = _resolve_ws_dir_token(
                    cand_tok,
                    allow_file_parent=not existing_only,
                    prefer_repo_for_file=not existing_only,
                    allow_existing_dir_only=existing_only,
                )
                if hit:
                    return hit
    clean_paths = [str(p or "").strip() for p in (paths or ()) if str(p or "").strip()]
    for existing_only in (True, False):
        for raw_p in clean_paths:
            base_p = re.sub(r"[\\/]+\*+.*$", "", raw_p).strip()
            if not base_p or "*" in base_p or "?" in base_p:
                continue
            hit = _resolve_ws_dir_token(
                base_p,
                allow_file_parent=not existing_only,
                prefer_repo_for_file=True,
                allow_existing_dir_only=existing_only,
            )
            if hit:
                return hit
    return ""


def _facts_workspace_roots(
    conn: Any,
    scope_id: str,
    scope: dict[str, Any] | None = None,
) -> list[str]:
    """Read safe existing workspace directory paths saved in hive_memory facts for this scope."""
    if conn is None or not scope_id:
        return []
    out: list[str] = []
    seen_s: set[str] = set()
    target_scopes: list[str] = [scope_id]
    if isinstance(scope, dict):
        for sid_key in ("parent_scope_id", "root_swarm_id"):
            sid = str(scope.get(sid_key) or "").strip()
            if sid and sid not in target_scopes:
                target_scopes.append(sid)

    def _add_fact_dir(raw_val: str) -> None:
        tok = str(raw_val or "").strip()
        if not tok or tok in ("/", "\\"):
            return
        hit = _resolve_ws_dir_token(
            tok,
            allow_file_parent=False,
            prefer_repo_for_file=False,
            allow_existing_dir_only=True,
        )
        if hit:
            nk = os.path.normcase(hit)
            if nk not in seen_s:
                seen_s.add(nk)
                out.append(hit)

    with contextlib.suppress(Exception):
        for sid in target_scopes:
            rows = conn.execute(
                "SELECT key, value_json FROM facts "
                "WHERE scope_id = ? AND status IN ('active', 'verified') "
                "AND lower(key) IN ('workspace', 'project_root', 'repo_root', 'workspace_root', 'cwd', 'workdir', 'work_dir') "
                "ORDER BY id DESC LIMIT 12",
                (sid,),
            ).fetchall()
            for r in rows:
                raw_vj = r["value_json"]
                val = _driver._json_loads(raw_vj, None)
                if val is None and isinstance(raw_vj, str):
                    val = raw_vj.strip().strip('"')
                if isinstance(val, str):
                    _add_fact_dir(val)
                elif isinstance(val, dict):
                    for k in ("path", "root", *_WS_ROOT_KEYS):
                        sub = val.get(k)
                        if isinstance(sub, str) and sub.strip():
                            _add_fact_dir(sub)
            if out:
                break
    return out


def _add_confined_root(
    roots: list[tuple[Path, Path]],
    seen: set[str],
    raw_dir: str,
    *,
    require_workspace_safe: bool = True,
) -> bool:
    """Append (lexical_abs_path, resolved_path) pair for a valid root directory candidate."""
    s = str(raw_dir or "").strip()
    if not s or s in ("/", "\\"):
        return False
    try:
        lex = Path(os.path.abspath(os.path.expanduser(s)))
        if _is_symlink_or_reparse_point(lex) or _has_reparse_or_symlink_ancestor(lex):
            return False
        res = Path(os.path.realpath(lex))
        if _is_symlink_or_reparse_point(res) or _has_reparse_or_symlink_ancestor(res):
            return False
        if require_workspace_safe and not _is_safe_workspace_dir(res):
            return False
    except Exception:
        return False
    key = os.path.normcase(str(res))
    if key not in seen:
        seen.add(key)
        roots.append((lex, res))
    return True


def _is_path_under_root(target: Path, root: Path) -> bool:
    """Case-safe Windows/POSIX containment check for normalized Paths."""
    if _path_utils is not None and callable(getattr(_path_utils, "is_within_root", None)):
        with contextlib.suppress(Exception):
            return bool(_path_utils.is_within_root(target, root))
    try:
        t_norm = os.path.normcase(str(target))
        r_norm = os.path.normcase(str(root))
        return os.path.commonpath([t_norm, r_norm]) == r_norm
    except ValueError:
        return False


def _has_symlink_component(abs_cand: Path, lex_root: Path, *, allow_readonly_deps: bool = False) -> bool:
    """Return True if abs_cand or any path component beneath lex_root is a symlink or NTFS reparse point."""
    try:
        rel = Path(os.path.normcase(str(abs_cand))).relative_to(Path(os.path.normcase(str(lex_root))))
    except ValueError:
        return True
    cur = lex_root
    if _is_symlink_or_reparse_point(cur):
        return True
    for idx, part in enumerate(rel.parts):
        cur = cur / part
        if allow_readonly_deps and str(part or "").strip().lower() in _READONLY_DEP_DIRS and idx < len(rel.parts) - 1:
            continue
        if _is_symlink_or_reparse_point(cur):
            return True
    return False


def _normalize_msys_path(raw_path: str) -> str:
    """Normalize MSYS/Git-Bash '/c/...' drive paths on Windows before Path confinement checks."""
    if _path_utils is not None and callable(getattr(_path_utils, "norm_abs_path", None)):
        s_raw = str(raw_path or "").strip()
        if os.name == "nt" and s_raw.startswith("/") and not s_raw.startswith("//") and re.match(r"^/[a-zA-Z](?:/.*)?$", s_raw):
            with contextlib.suppress(Exception):
                return str(_path_utils.norm_abs_path(s_raw))
    s = str(raw_path or "").strip()
    if os.name == "nt" and s.startswith("/") and not s.startswith("//"):
        m = re.match(r"^/([a-zA-Z])(?:/(.*))?$", s)
        if m:
            drive = m.group(1).lower()
            rest = m.group(2) or ""
            return f"{drive}:/{rest}"
    return s


def _is_disallowed_attachment_file(p: Path) -> bool:
    """Block internal DB/SQLite runtime files from ever being attached as artifacts."""
    low_name = p.name.lower()
    low_suf = p.suffix.lower()
    if low_suf in (".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm"):
        return True
    if low_name.endswith(("-wal", "-shm", "-journal")) and (".db" in low_name or ".sqlite" in low_name):
        return True
    return False


def _allowed_attachment_roots(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    root_id: str,
    *,
    producer_session: str = "",
    step_id: int = 0,
    ctx: Any = None,
    db_file: str = "",
) -> tuple[list[tuple[Path, Path]], list[Path]]:
    """Return (allowed_root_pairs, rel_resolution_bases) for attachment ingestion."""
    roots: list[tuple[Path, Path]] = []
    seen: set[str] = set()
    ws_candidates: list[str] = []

    def _collect_scope_ws(sc_obj: dict[str, Any] | None) -> None:
        if not isinstance(sc_obj, dict):
            return
        for k_obj, k_json in (("loop_spec", "loop_spec_json"), ("vision_anchor", "vision_anchor_json")):
            obj = sc_obj.get(k_obj)
            if not isinstance(obj, dict):
                obj = _driver._json_loads(sc_obj.get(k_json), {})
            if isinstance(obj, dict):
                for wk in _WS_ROOT_KEYS:
                    val = str(obj.get(wk) or "").strip()
                    if val and val not in ("/", "\\"):
                        ws_candidates.append(val)
        sp = str(sc_obj.get("scope_path") or "").strip()
        sc_sid = str(sc_obj.get("scope_id") or "")
        if sp and sp not in ("/", "\\") and (not sc_sid or not sp.endswith(f"/{sc_sid}")):
            if _REAL_SCOPE_PATH_RE.match(sp):
                with contextlib.suppress(Exception):
                    sp_p = Path(os.path.abspath(os.path.expanduser(sp)))
                    if sp_p.is_dir() and _is_safe_workspace_dir(Path(os.path.realpath(sp_p))):
                        ws_candidates.append(sp)

    _collect_scope_ws(scope)
    if not ws_candidates and conn is not None and isinstance(scope, dict):
        cur_pid = str(scope.get("parent_scope_id") or "").strip()
        visited = {scope_id}
        while cur_pid and cur_pid not in visited and len(visited) <= 16:
            visited.add(cur_pid)
            anc = _bus.scope_get(conn, cur_pid)
            if not anc:
                break
            _collect_scope_ws(anc)
            if ws_candidates:
                break
            cur_pid = str(anc.get("parent_scope_id") or "").strip()

    wt_candidates: list[str] = []
    scratch_candidates: list[str] = []
    step_ws_candidates: list[str] = []
    step_granted_files: list[str] = []
    caller_canon = ""
    caller_lane = ""
    caller_is_owner_or_coord = not bool(producer_session)
    if conn is not None and scope_id:
        part_own_dir = _partition_owner_for_scope(conn, scope)
        if producer_session:
            canon = _canonical_session(conn, scope_id, producer_session) or producer_session
            caller_canon = canon
            scope_own = str((scope or {}).get("owner_session") or "")
            m_row = _bus.member_row(conn, scope_id, canon)
            if m_row is None and hasattr(_bus, "resolve_member"):
                with contextlib.suppress(Exception):
                    m_row = _bus.resolve_member(conn, scope_id, producer_session)
            if canon == scope_own or (
                m_row is not None and _driver.is_coordinator_role(str(m_row.get("role_profile") or ""))
            ):
                caller_is_owner_or_coord = True
            if isinstance(m_row, dict):
                wt = str(m_row.get("worktree_path") or "").strip()
                if wt:
                    wt_candidates.append(wt)
                for ap in (_driver._json_loads(m_row.get("allowed_paths_json"), []) or []):
                    if isinstance(ap, str) and ap.strip():
                        step_granted_files.append(ap.strip())
                rname = str(m_row.get("role_name") or "").strip()
                if rname:
                    caller_lane = rname
                if rname and hasattr(_driver, "_lane_scratch_dir"):
                    with contextlib.suppress(Exception):
                        lsd = str(
                            _driver._lane_scratch_dir(
                                scope_id,
                                rname,
                                root_owner_session=part_own_dir,
                                db_path=db_file,
                            )
                            or ""
                        ).strip()
                        if lsd:
                            scratch_candidates.append(lsd)
        with contextlib.suppress(Exception):
            for r in conn.execute(
                "SELECT worktree_path FROM roster WHERE scope_id = ? AND trim(worktree_path) != ''",
                (scope_id,),
            ).fetchall():
                wt = str(r["worktree_path"] or "").strip()
                if wt and wt not in wt_candidates:
                    wt_candidates.append(wt)
        if int(step_id or 0) > 0:
            st = _driver._step_fetch(conn, scope_id, int(step_id))
            if isinstance(st, dict):
                pkt = _driver._json_loads(st.get("work_packet_json"), {})
                st_owner = str(st.get("child_session") or "").strip()
                is_own_step = caller_is_owner_or_coord or not caller_canon or not st_owner or st_owner == caller_canon
                if isinstance(pkt, dict):
                    if is_own_step:
                        sd = str(pkt.get("scratch_dir") or "").strip()
                        if sd:
                            scratch_candidates.append(sd)
                        s_lane = str(pkt.get("lane_key") or st.get("lane_key") or "").strip()
                        if s_lane and not caller_lane:
                            caller_lane = s_lane
                        if s_lane and hasattr(_driver, "_lane_scratch_dir"):
                            with contextlib.suppress(Exception):
                                lsd_st = str(
                                    _driver._lane_scratch_dir(
                                        scope_id,
                                        s_lane,
                                        root_owner_session=part_own_dir,
                                        db_path=db_file,
                                    )
                                    or ""
                                ).strip()
                                if lsd_st and lsd_st not in scratch_candidates:
                                    scratch_candidates.append(lsd_st)
                    wt = str(pkt.get("worktree_path") or "").strip()
                    if wt:
                        wt_candidates.append(wt)
                    for wk in _WS_ROOT_KEYS:
                        val = str(pkt.get(wk) or "").strip()
                        if val and val not in ("/", "\\"):
                            step_ws_candidates.append(val)
                    for ap in (pkt.get("allowed_paths") or []):
                        if isinstance(ap, str) and ap.strip():
                            step_granted_files.append(ap.strip())

    facts_ws_candidates = _facts_workspace_roots(conn, scope_id, scope)

    ctx_cwd = ""
    if ctx is not None and hasattr(ctx, "session_cwd"):
        with contextlib.suppress(Exception):
            ctx_cwd = str(ctx.session_cwd() or "").strip()

    def _is_valid_ws_str(raw_dir: str) -> bool:
        s_ws = str(raw_dir or "").strip()
        if not s_ws or s_ws in ("/", "\\") or _has_ntfs_ads_or_trailing_junk(s_ws):
            return False
        try:
            lex_ws = Path(os.path.abspath(os.path.expanduser(_normalize_msys_path(s_ws))))
            if _is_symlink_or_reparse_point(lex_ws) or _has_reparse_or_symlink_ancestor(lex_ws, allow_readonly_deps=True):
                return False
            res_ws = Path(os.path.realpath(lex_ws))
            return _is_safe_workspace_dir(res_ws)
        except Exception:
            return False

    eff_grant_paths: list[str] = list(step_granted_files)
    if _policies is not None:
        role_for_cap = str((locals().get("m_row") or {}).get("role_profile") or ("coordinator" if caller_is_owner_or_coord else "coder")).strip()
        cap_fn = getattr(_policies, "resolve_effective_capabilities", None)
        if callable(cap_fn):
            with contextlib.suppress(Exception):
                cap_sig = inspect.signature(cap_fn).parameters
                cap_kw: dict[str, Any] = {}
                for k_opt, v_opt in (
                    ("allowed_paths", step_granted_files or None),
                    ("read_only", None),
                    ("worktree_path", wt_candidates[0] if wt_candidates else ""),
                    ("scratch_dir", scratch_candidates[0] if scratch_candidates else ""),
                    ("scope", scope),
                ):
                    if k_opt in cap_sig:
                        cap_kw[k_opt] = v_opt
                cap_res = cap_fn(role_for_cap, **cap_kw)
                for attr in ("write_paths", "review_paths", "allowed_paths", "publish_roots"):
                    vals = getattr(cap_res, attr, None)
                    if vals:
                        eff_grant_paths.extend(str(x) for x in vals if str(x).strip())
        elif hasattr(_policies, "resolve_effective_write_policy"):
            with contextlib.suppress(Exception):
                ewp = _policies.resolve_effective_write_policy(
                    role_for_cap,
                    allowed_paths=step_granted_files or None,
                )
                eff_grant_paths.extend(str(x) for x in (ewp.write_paths or ()) if str(x).strip())
                eff_grant_paths.extend(str(x) for x in (ewp.review_paths or ()) if str(x).strip())

    granted_abs_roots: list[str] = []
    for raw_gp in dict.fromkeys(eff_grant_paths):
        gp_s = _normalize_msys_path(str(raw_gp or "").strip())
        if not gp_s or _has_ntfs_ads_or_trailing_junk(gp_s):
            continue
        # Strip trailing glob segments to find concrete root dir for absolute granted paths.
        gp_base = re.sub(r"[\\/]+\*+.*$", "", gp_s).strip()
        if any(ch in gp_base for ch in "*?["):
            prefix_parts = []
            for seg in gp_base.replace("\\", "/").split("/"):
                if any(ch in seg for ch in "*?["):
                    break
                prefix_parts.append(seg)
            gp_base = "/".join(prefix_parts)
        if not gp_base or gp_base in ("/", "\\"):
            continue
        with contextlib.suppress(Exception):
            gp_p = Path(os.path.expanduser(gp_base))
            if not gp_p.is_absolute():
                continue
            cand_dir = _resolve_ws_dir_token(gp_base, allow_file_parent=True, prefer_repo_for_file=False)
            if not cand_dir:
                abs_gp = Path(os.path.abspath(str(gp_p)))
                dir_try = abs_gp if abs_gp.is_dir() else abs_gp.parent
                if _is_valid_ws_str(str(dir_try)):
                    cand_dir = str(dir_try)
            if cand_dir and _is_valid_ws_str(cand_dir) and cand_dir not in granted_abs_roots:
                granted_abs_roots.append(cand_dir)

    scoped_ws_roots = [
        c for c in (*wt_candidates, *ws_candidates, *step_ws_candidates, *facts_ws_candidates, *granted_abs_roots)
        if _is_valid_ws_str(c)
    ]
    if not scoped_ws_roots and step_granted_files:
        inferred = _extract_explicit_workspace_root(paths=step_granted_files)
        if inferred and _is_valid_ws_str(inferred):
            scoped_ws_roots.append(inferred)

    eff_ws_candidates: list[str] = []
    if not scoped_ws_roots:
        for fb in (ctx_cwd, os.getcwd()):
            if fb and _is_valid_ws_str(fb):
                eff_ws_candidates.append(fb)
                break

    rel_bases: list[Path] = []
    rel_seen: set[str] = set()

    def _add_rel_base(raw_dir: str, *, require_workspace_safe: bool = True) -> None:
        if not raw_dir or raw_dir in ("/", "\\"):
            return
        try:
            bp = Path(os.path.abspath(os.path.expanduser(raw_dir)))
            if _is_symlink_or_reparse_point(bp) or _has_reparse_or_symlink_ancestor(bp):
                return
            res_bp = Path(os.path.realpath(bp))
            if _is_symlink_or_reparse_point(res_bp) or _has_reparse_or_symlink_ancestor(res_bp):
                return
            if require_workspace_safe and not _is_safe_workspace_dir(res_bp):
                return
            bk = os.path.normcase(str(bp))
            if bk not in rel_seen:
                rel_seen.add(bk)
                rel_bases.append(bp)
        except Exception:
            return

    for base_raw in (*scoped_ws_roots, *eff_ws_candidates):
        if _add_confined_root(roots, seen, base_raw, require_workspace_safe=True):
            _add_rel_base(base_raw, require_workspace_safe=True)

    # Include ctx.session_cwd() as a relative resolution base when already confined within scoped roots
    # (never widen confined roots to a test/user home parent directory).
    if ctx_cwd and scoped_ws_roots:
        try:
            ctx_abs = Path(os.path.abspath(os.path.expanduser(ctx_cwd)))
            if not _is_symlink_or_reparse_point(ctx_abs) and not _has_reparse_or_symlink_ancestor(ctx_abs):
                ctx_res = Path(os.path.realpath(ctx_abs))
                if _is_safe_workspace_dir(ctx_res) and any(_is_path_under_root(ctx_res, res_r) for _, res_r in roots):
                    _add_rel_base(ctx_cwd, require_workspace_safe=True)
        except Exception:
            pass

    part_owner = _partition_owner_for_scope(conn, scope)
    scratch_fn = getattr(_bus, "scratch_root_for_owner", None)
    if callable(scratch_fn):
        with contextlib.suppress(Exception):
            sd_owner = str(scratch_fn(part_owner, scope_id, base_db_path=db_file) or "").strip()
            if sd_owner:
                scratch_candidates.append(sd_owner)
    for sc_dir in scratch_candidates:
        if _add_confined_root(roots, seen, sc_dir, require_workspace_safe=False):
            _add_rel_base(sc_dir, require_workspace_safe=False)

    vault_dirs: list[str] = []
    blob_root_fn = getattr(_bus, "blob_root_for_owner", None)
    if callable(blob_root_fn):
        for target_id in dict.fromkeys(x for x in (scope_id, root_id) if x):
            with contextlib.suppress(Exception):
                br = str(blob_root_fn(part_owner, target_id, db_file) or "").strip()
                if br:
                    vault_dirs.append(br)
    vault_fn = getattr(_bus, "blob_vault_dir", None)
    if callable(vault_fn):
        for target_id in dict.fromkeys(x for x in (scope_id, root_id) if x):
            with contextlib.suppress(Exception):
                vd = str(vault_fn(target_id, db_path=db_file, owner_session=part_owner) or "").strip()
                if vd:
                    vault_dirs.append(vd)
    for vd in vault_dirs:
        _add_confined_root(roots, seen, vd, require_workspace_safe=False)

    return roots, rel_bases


def _foreign_lane_scratch_roots(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    *,
    producer_session: str = "",
    db_file: str = "",
) -> list[Path]:
    """Return sibling lane scratch directories to exclude for non-coordinator specialist attachments."""
    if conn is None or not scope_id or not producer_session:
        return []
    canon = _canonical_session(conn, scope_id, producer_session) or producer_session
    scope_own = str((scope or {}).get("owner_session") or "")
    if canon == scope_own:
        return []
    m_self = _bus.member_row(conn, scope_id, canon)
    if m_self is not None and _driver.is_coordinator_role(str(m_self.get("role_profile") or "")):
        return []
    self_lane = str((m_self or {}).get("role_name") or "").strip().lower()
    part_owner = _partition_owner_for_scope(conn, scope)
    excluded: list[Path] = []
    seen_norms: set[str] = set()
    with contextlib.suppress(Exception):
        for r in conn.execute(
            "SELECT child_session, role_name FROM roster WHERE scope_id = ?",
            (scope_id,),
        ).fetchall():
            cs = str(r["child_session"] or "").strip()
            rname = str(r["role_name"] or "").strip()
            if not rname or cs == canon or (self_lane and rname.lower() == self_lane):
                continue
            if hasattr(_driver, "_lane_scratch_dir"):
                raw_d = str(
                    _driver._lane_scratch_dir(
                        scope_id,
                        rname,
                        root_owner_session=part_owner,
                        db_path=db_file,
                    )
                    or ""
                ).strip()
                if raw_d:
                    res = Path(os.path.realpath(os.path.abspath(os.path.expanduser(raw_d))))
                    nk = os.path.normcase(str(res))
                    if nk not in seen_norms:
                        seen_norms.add(nk)
                        excluded.append(res)
    return excluded


def _resolve_confined_attachment_path(
    raw_path: str,
    allowed_roots: list[tuple[Path, Path]],
    rel_bases: list[Path],
    *,
    excluded_roots: list[Path] | None = None,
) -> Path:
    """Resolve raw_path strictly within allowed_roots, rejecting symlinks, junctions, ADS, DBs, and foreign scratch."""
    if _has_ntfs_ads_or_trailing_junk(raw_path):
        raise ValueError(_OUTSIDE_PATH_ERR)
    norm_raw = _normalize_msys_path(raw_path)
    if _has_ntfs_ads_or_trailing_junk(norm_raw):
        raise ValueError(_OUTSIDE_PATH_ERR)
    raw_expanded = Path(os.path.expanduser(norm_raw))
    if _is_symlink_or_reparse_point(raw_expanded):
        raise ValueError(_OUTSIDE_PATH_ERR)
    has_dotdot = ".." in raw_expanded.parts
    if raw_expanded.is_absolute():
        abs_pairs: list[tuple[Path | None, Path]] = [(None, Path(os.path.abspath(str(raw_expanded))))]
    elif rel_bases:
        abs_pairs = [(b, Path(os.path.abspath(str(b / raw_expanded)))) for b in rel_bases]
    else:
        abs_pairs = [(None, Path(os.path.abspath(str(raw_expanded))))]

    chosen_abs: Path | None = None
    chosen_res: Path | None = None
    for base_p, abs_cand in abs_pairs:
        if _is_symlink_or_reparse_point(abs_cand):
            raise ValueError(_OUTSIDE_PATH_ERR)
        lex_hits = [lex_r for lex_r, _ in allowed_roots if _is_path_under_root(abs_cand, lex_r)]
        if lex_hits and any(_has_symlink_component(abs_cand, lr, allow_readonly_deps=True) for lr in lex_hits):
            raise ValueError(_OUTSIDE_PATH_ERR)
        if _has_reparse_or_symlink_ancestor(abs_cand, allow_readonly_deps=True):
            raise ValueError(_OUTSIDE_PATH_ERR)
        try:
            res_cand = Path(os.path.realpath(abs_cand))
        except Exception as exc:
            raise ValueError(_OUTSIDE_PATH_ERR) from exc
        if _is_disallowed_attachment_file(res_cand):
            raise ValueError(_OUTSIDE_PATH_ERR)
        if excluded_roots and any(_is_path_under_root(res_cand, ex_r) for ex_r in excluded_roots):
            raise ValueError(_OUTSIDE_PATH_ERR)
        if has_dotdot and base_p is not None:
            try:
                base_res = Path(os.path.realpath(base_p))
            except Exception as exc:
                raise ValueError(_OUTSIDE_PATH_ERR) from exc
            if not _is_path_under_root(res_cand, base_res):
                continue
        if any(_is_path_under_root(res_cand, res_r) for _, res_r in allowed_roots):
            if chosen_abs is None:
                chosen_abs, chosen_res = abs_cand, res_cand
            if res_cand.is_file():
                chosen_abs, chosen_res = abs_cand, res_cand
                break
            if res_cand.exists() and not chosen_res.is_file():
                chosen_abs, chosen_res = abs_cand, res_cand

    if chosen_abs is None or chosen_res is None:
        raise ValueError(_OUTSIDE_PATH_ERR)
    if _is_symlink_or_reparse_point(chosen_res) or _is_disallowed_attachment_file(chosen_res):
        raise ValueError(_OUTSIDE_PATH_ERR)
    if excluded_roots and any(_is_path_under_root(chosen_res, ex_r) for ex_r in excluded_roots):
        raise ValueError(_OUTSIDE_PATH_ERR)
    if not chosen_res.is_file():
        raise ValueError(f"attachment file not found: {raw_path!r}")
    return chosen_res


def _ingest_attachments(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    raw_attachments: Any,
    *,
    producer_session: str,
    step_id: int = 0,
    attempt: int = 1,
    ctx: Any = None,
) -> list[dict[str, Any]]:
    """Store file/screenshot/diff attachments in the CAS vault and record artifacts cleanly."""
    if raw_attachments is None:
        return []
    if isinstance(raw_attachments, str):
        s = raw_attachments.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                raw_attachments = json.loads(s)
            except Exception:
                raw_attachments = [p.strip() for p in s.split(",") if p.strip()]
        else:
            raw_attachments = [p.strip() for p in s.split(",") if p.strip()]
    if not isinstance(raw_attachments, (list, tuple)):
        raise ValueError(f"attachments must be a list of paths or objects, got {type(raw_attachments).__name__}")
    if not raw_attachments:
        return []

    root_id = str((scope or {}).get("root_swarm_id") or scope_id)
    db_file = _conn_db_file(conn)
    part_owner = _partition_owner_for_scope(conn, scope)
    allowed_roots, rel_bases = _allowed_attachment_roots(
        conn,
        scope or {},
        scope_id,
        root_id,
        producer_session=producer_session,
        step_id=step_id,
        ctx=ctx,
        db_file=db_file,
    )
    excluded_roots = _foreign_lane_scratch_roots(
        conn,
        scope or {},
        scope_id,
        producer_session=producer_session,
        db_file=db_file,
    )

    store_file_fn = getattr(_bus, "blob_store_file", None)
    store_bytes_fn = getattr(_bus, "blob_store_bytes", None)
    art_types = set(getattr(_bus, "ARTIFACT_TYPES", ()) or ())
    art_sig = inspect.signature(_bus.artifact_add)

    out: list[dict[str, Any]] = []
    for item in raw_attachments:
        if isinstance(item, int) and not isinstance(item, bool):
            if conn is None or not scope_id or item <= 0:
                raise ValueError(f"invalid attachment artifact ID: {item!r}")
            row = conn.execute(
                "SELECT id, name, type, mime_type, byte_size, sha256, uri FROM artifacts WHERE scope_id = ? AND id = ?",
                (scope_id, int(item)),
            ).fetchone()
            if row is None:
                raise ValueError(f"attachment artifact #{item} not found in scope {scope_id!r}")
            akind = str(row["type"] or "file").strip().lower() or "file"
            aname = str(row["name"] or f"artifact-{item}").strip()
            auri = str(row["uri"] or "").strip()
            asha = str(row["sha256"] or "").strip()
            out.append(
                {
                    "kind": akind,
                    "name": aname,
                    "path": auri or aname,
                    "uri": auri,
                    "caption": "",
                    "mime": str(row["mime_type"] or ""),
                    "bytes": int(row["byte_size"] or 0),
                    "sha256": asha,
                    "artifact_id": int(row["id"]),
                    "hint": _attachment_inspect_hint(akind),
                }
            )
            continue
        if isinstance(item, str):
            raw_path = item.strip()
            kind = ""
            name = ""
            caption = ""
            inline_text = ""
        elif isinstance(item, dict):
            raw_path = str(item.get("path") or item.get("file_path") or "").strip()
            kind = str(item.get("kind") or item.get("type") or "").strip().lower()
            name = str(item.get("name") or "").strip()
            caption = str(item.get("caption") or "").strip()
            inline_text = str(item.get("text") or item.get("content") or "")
        else:
            raise ValueError("each attachment must be a file path string or {path, kind?, name?, caption?}")

        desc: dict[str, Any]
        if raw_path:
            if raw_path.startswith("swarm-blob://"):
                rest = raw_path[len("swarm-blob://"):]
                if not rest or "\\" in rest or "?" in rest or "#" in rest:
                    raise ValueError("Invalid swarm-blob URI.")
                parts = rest.split("/")
                if len(parts) != 2:
                    raise ValueError("Invalid swarm-blob URI.")
                authority, sha_tail = parts[0].strip(), parts[1].strip()
                safe_root_fn = getattr(_bus, "_safe_blob_root", None)
                expected_auth = (
                    safe_root_fn(root_id)
                    if callable(safe_root_fn)
                    else re.sub(r"[^A-Za-z0-9_.:-]+", "_", root_id).strip("._-") or "scope"
                )
                if not authority or authority != expected_auth:
                    raise ValueError("swarm-blob URI does not belong to this swarm scope.")
                clean_sha = sha_tail.split(".", 1)[0].strip().lower()
                if not re.match(r"^[0-9a-f]{64}$", clean_sha):
                    raise ValueError("Invalid swarm-blob URI digest.")
                inferred_kind = kind or "file"
                desc = {
                    "kind": inferred_kind,
                    "name": name or Path(raw_path).name or "attachment",
                    "path": raw_path,
                    "uri": raw_path,
                    "caption": caption,
                    "mime": "",
                    "bytes": 0,
                    "sha256": clean_sha,
                }
            elif raw_path.startswith(("http://", "https://")):
                inferred_kind = kind or "url"
                desc = {
                    "kind": inferred_kind,
                    "name": name or Path(raw_path).name or "attachment",
                    "path": raw_path,
                    "uri": raw_path,
                    "caption": caption,
                    "mime": "",
                    "bytes": 0,
                    "sha256": "",
                }
            else:
                cand = _resolve_confined_attachment_path(
                    raw_path, allowed_roots, rel_bases, excluded_roots=excluded_roots
                )
                inferred_kind = kind or _guess_attachment_kind(cand)
                if callable(store_file_fn):
                    sf_kw: dict[str, Any] = {
                        "kind": inferred_kind,
                        "name": name or cand.name,
                        "caption": caption,
                        "db_path": db_file,
                    }
                    if part_owner and "owner_session" in inspect.signature(store_file_fn).parameters:
                        sf_kw["owner_session"] = part_owner
                    desc = dict(store_file_fn(cand, root_id, **sf_kw))
                else:
                    desc = {
                        "kind": inferred_kind,
                        "name": name or cand.name,
                        "path": str(cand),
                        "uri": str(cand),
                        "caption": caption,
                        "mime": "",
                        "bytes": int(cand.stat().st_size),
                        "sha256": "",
                    }
        elif inline_text:
            inferred_kind = kind or "report"
            if callable(store_bytes_fn):
                sb_kw: dict[str, Any] = {
                    "kind": inferred_kind,
                    "name": name or f"{inferred_kind}.txt",
                    "caption": caption,
                    "db_path": db_file,
                }
                if part_owner and "owner_session" in inspect.signature(store_bytes_fn).parameters:
                    sb_kw["owner_session"] = part_owner
                desc = dict(
                    store_bytes_fn(
                        inline_text.encode("utf-8", errors="replace"),
                        root_id,
                        **sb_kw,
                    )
                )
            else:
                desc = {
                    "kind": inferred_kind,
                    "name": name or f"{inferred_kind}.txt",
                    "path": "",
                    "uri": "",
                    "caption": caption,
                    "mime": "text/plain",
                    "bytes": len(inline_text.encode("utf-8", errors="replace")),
                    "sha256": "",
                }
        else:
            raise ValueError("attachment requires a valid 'path'")

        dkind = str(desc.get("kind") or kind or "file").lower()
        desc["kind"] = dkind
        desc["hint"] = _attachment_inspect_hint(dkind)
        art_tv = dkind if dkind in art_types else ("delta" if dkind in ("diff", "file") else "evidence")
        art_name = str(desc.get("name") or f"{dkind}:{len(out) + 1}")[:128]
        art_slug = art_name.split("#", 1)[0].strip() if "#" in art_name else art_name
        art_slug = art_slug[:128] or f"{dkind}:{len(out) + 1}"
        art_meta = {
            "kind": dkind,
            "path": str(desc.get("path") or ""),
            "mime": str(desc.get("mime") or ""),
            "bytes": int(desc.get("bytes") or 0),
            "sha256": str(desc.get("sha256") or ""),
            "uri": str(desc.get("uri") or ""),
            "caption": str(desc.get("caption") or ""),
        }
        art_kw: dict[str, Any] = {
            "type_value": art_tv,
            "body": str(desc.get("caption") or desc.get("path") or desc.get("uri") or ""),
            "meta": art_meta,
            "step_id": int(step_id or 0),
            "attempt": max(1, int(attempt or 1)),
        }
        for k_opt, v_opt in (
            ("mime_type", desc.get("mime") or ""),
            ("byte_size", int(desc.get("bytes") or 0)),
            ("sha256", desc.get("sha256") or ""),
            ("uri", desc.get("uri") or ""),
        ):
            if k_opt in art_sig.parameters:
                art_kw[k_opt] = v_opt
        with contextlib.suppress(Exception):
            art_res = _bus.artifact_add(conn, scope_id, producer_session or "owner", art_slug, **art_kw)
            if isinstance(art_res, dict) and art_res.get("id"):
                desc["artifact_id"] = int(art_res["id"])
        out.append(desc)
    return out


def _record_attachments_message_link(conn: Any, attachments: list[dict[str, Any]], message_id: int) -> None:
    if not (attachments and message_id):
        return
    art_ids = [int(a["artifact_id"]) for a in attachments if isinstance(a, dict) and a.get("artifact_id")]
    if not art_ids:
        return
    with contextlib.suppress(Exception):
        ph = ",".join("?" for _ in art_ids)
        _driver._db_write(
            conn,
            lambda: conn.execute(
                f"UPDATE artifacts SET message_id = ? WHERE id IN ({ph})",
                (int(message_id), *art_ids),
            ),
        )


def _is_session_authorized_for_scope(conn: Any, target_scope_id: str, session_id: str) -> bool:
    """Delegate scope authorization to canonical bus.is_session_authorized_for_scope."""
    auth_fn = getattr(_bus, "is_session_authorized_for_scope", None)
    if callable(auth_fn):
        return bool(auth_fn(conn, target_scope_id, session_id))
    sess = str(session_id or "").strip()
    if not sess or not target_scope_id or conn is None:
        return False
    sc = _bus.scope_get(conn, target_scope_id)
    if not isinstance(sc, dict):
        return False
    if sess == str(sc.get("owner_session") or ""):
        return True
    canon = _canonical_session(conn, target_scope_id, sess)
    if _bus.member_row(conn, target_scope_id, canon or sess) is not None:
        return True
    return False


def _scope_project_root(conn: Any, scope_id: str) -> str:
    """Best-effort project root (loop_spec project_root/cwd) for path normalization."""
    try:
        sc = _bus.scope_get(conn, scope_id) or {}
        lp = _driver._json_loads(sc.get("loop_spec_json"), {})
        if not isinstance(lp, dict):
            return ""
        return str(lp.get("project_root") or lp.get("cwd") or "").strip()
    except Exception:
        return ""


def _resolve_scope_id(conn: Any, args: dict, session_id: str, *, prefer_owned: bool = False) -> str | None:
    explicit = _text(args.get("scope_id"), "scope_id").strip()
    if explicit:
        if not _is_session_authorized_for_scope(conn, explicit, session_id):
            raise ValueError("Not authorized to access the requested scope.")
        return explicit
    if session_id:
        if prefer_owned:
            owned_all = conn.execute(
                "SELECT scope_id, parent_scope_id FROM scopes WHERE owner_session = ? AND state != 'closed' "
                "ORDER BY created_ts DESC",
                (session_id,),
            ).fetchall()
            child_owned = [str(r["scope_id"]) for r in owned_all if r["parent_scope_id"]]
            if len(child_owned) > 1:
                raise ValueError(
                    f"Multiple active child scopes ({', '.join(child_owned[:6])}); pass scope_id explicitly."
                )
        fn = _bus.scope_of_session
        try:
            sig = inspect.signature(fn)
            if "prefer_owned" in sig.parameters:
                sid = fn(conn, session_id, prefer_owned=prefer_owned)
            elif prefer_owned:
                owned = conn.execute(
                    "SELECT scope_id FROM scopes WHERE owner_session = ? AND state != 'closed' "
                    "ORDER BY created_ts DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
                sid = str(owned["scope_id"]) if owned else fn(conn, session_id)
            else:
                sid = fn(conn, session_id)
        except Exception:
            sid = fn(conn, session_id)
        if sid:
            return sid
        row = conn.execute(
            "SELECT scope_id FROM scopes WHERE owner_session = ? AND state != 'closed' "
            "ORDER BY created_ts DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if row:
            return str(row["scope_id"])
        row = conn.execute(
            "SELECT scope_id FROM scopes WHERE owner_session = ? ORDER BY created_ts DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if row:
            return str(row["scope_id"])
    return None


def _git_tree_sha(cwd: str = "") -> str:
    """Canonical repo state fingerprint (delegates to bus.compute_git_tree_sha)."""
    work = cwd or os.getcwd()
    fn = getattr(_bus, "compute_git_tree_sha", None)
    if callable(fn):
        try:
            return str(fn(work) or "")
        except Exception as exc:
            logger.debug("bus.compute_git_tree_sha fallback: %s", exc)
    try:
        head = subprocess.run(
            ["git", "--no-optional-locks", "-C", work, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        if head.returncode != 0:
            return ""
        status = subprocess.run(
            ["git", "--no-optional-locks", "-C", work, "status", "--porcelain"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        diff = subprocess.run(
            ["git", "--no-optional-locks", "-C", work, "diff", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        payload = (head.stdout or "").strip() + "\n" + (status.stdout or "") + "\n" + (diff.stdout or "")
        return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]
    except Exception:
        return ""


def _canonical_session(conn: Any, scope_id: str, session_id: str) -> str:
    if not (scope_id and session_id):
        return session_id
    finder = getattr(_bus, "roster_find_by_session", None)
    if callable(finder):
        row = finder(conn, scope_id, session_id)
        if row and row.get("child_session"):
            return str(row["child_session"])
    return session_id


def _caller_name(conn: Any, scope_id: str, session_id: str) -> str:
    if not session_id:
        return "owner"
    canon = _canonical_session(conn, scope_id, session_id)
    row = conn.execute(
        "SELECT role_name FROM roster WHERE scope_id = ? AND child_session = ?",
        (scope_id, canon),
    ).fetchone()
    if row and row["role_name"]:
        return str(row["role_name"])
    scope = _bus.scope_get(conn, scope_id) or {}
    if session_id == scope.get("owner_session"):
        root_id = str(scope.get("root_swarm_id") or scope_id)
        root_scope = _bus.scope_get(conn, root_id) if root_id != scope_id else scope
        if root_scope and session_id == root_scope.get("owner_session") and not scope.get("parent_scope_id"):
            return "primary"
        return "coordinator"
    return session_id[-8:] if len(session_id) > 8 else session_id


def _active_step_for_session(conn: Any, scope_id: str, session_id: str) -> dict | None:
    if not session_id:
        return None
    canon = _canonical_session(conn, scope_id, session_id)
    mrow = _bus.member_row(conn, scope_id, canon) if canon else None
    sub_id = str((mrow or {}).get("subagent_id") or "")
    ids = tuple(dict.fromkeys(x for x in (canon, session_id, sub_id) if x))
    if not ids:
        return None
    ph = ",".join("?" for _ in ids)
    row = conn.execute(
        f"SELECT * FROM steps WHERE scope_id = ? "
        f"AND (child_session IN ({ph}) OR subagent_id IN ({ph})) "
        "ORDER BY (status = 'active') DESC, (status = 'waiting') DESC, (status = 'pending') DESC, step_id DESC LIMIT 1",
        (scope_id, *ids, *ids),
    ).fetchone()
    return dict(row) if row is not None else None


def _roster_names_map(conn: Any, scope_id: str, scope: dict | None = None) -> dict[str, str]:
    rows = conn.execute(
        "SELECT role_name, role_profile, child_session, state FROM roster "
        "WHERE scope_id = ? AND state != 'retired' ORDER BY started_ts ASC",
        (scope_id,),
    ).fetchall()
    names: dict[str, str] = {}
    for r in rows:
        rn = str(r["role_name"] or "").strip().lower()
        rp = str(r["role_profile"] or "").strip().lower()
        cs = str(r["child_session"] or "")
        if rn and cs:
            names[rn] = cs
        if cs and rp in ("coordinator", "lead"):
            names.setdefault("coordinator", cs)
            names.setdefault("lead", cs)
    sc = scope or _bus.scope_get(conn, scope_id) or {}
    owner = str(sc.get("owner_session") or "")
    if owner:
        names.setdefault("owner", owner)
        names.setdefault("lead", owner)
        if not sc.get("parent_scope_id"):
            names.setdefault("primary", owner)
        names.setdefault("coordinator", owner)
    root_id = str(sc.get("root_swarm_id") or "")
    if root_id:
        root_sc = _bus.scope_get(conn, root_id) or {}
        root_owner = str(root_sc.get("owner_session") or "")
        if root_owner:
            names.setdefault("primary", root_owner)
            names.setdefault("owner", root_owner)
    return names


def _parse_mentions_compat(conn: Any, scope_id: str, body: str, names: dict[str, str]) -> tuple[list[str], bool, str]:
    fn = getattr(_bus, "parse_mentions", None)
    if callable(fn):
        try:
            sig = inspect.signature(fn)
            params = list(sig.parameters)
            if len(params) >= 3 or (params and params[0] == "conn"):
                res = fn(conn, scope_id, body)
            else:
                res = fn(body, names)
            if isinstance(res, tuple) and len(res) == 3:
                return list(res[0]), bool(res[1]), str(res[2] or "")
            if isinstance(res, dict):
                return (
                    list(res.get("sessions") or res.get("targets") or []),
                    bool(res.get("broadcast")),
                    str(res.get("channel") or ""),
                )
        except Exception as exc:
            logger.debug("bus.parse_mentions fallback: %s", exc)
    # Deterministic fallback mirroring bus.parse_mentions
    found: list[str] = []
    broadcast = False
    channel = ""
    for i, ch in enumerate(body or ""):
        if ch != "@":
            continue
        if i and (body[i - 1].isalnum() or body[i - 1] in "_-"):
            continue
        rest = body[i + 1 :]
        token = ""
        if rest.startswith("#"):
            token, rest = "#", rest[1:]
        for nxt in rest:
            if nxt.isalnum() or nxt in "_-":
                token += nxt
            else:
                break
        token = token.lower()
        if not token:
            continue
        if token.startswith("#"):
            cand = token[1:]
            if cand and not channel:
                channel = cand
            continue
        if token == "all":
            broadcast = True
            continue
        hit = names.get(token)
        if hit is None:
            group = [
                sid
                for name, sid in names.items()
                if name.startswith(token + "-") and name[len(token) + 1 :].isdigit()
            ]
            found.extend(group)
        else:
            found.append(hit)
    return list(dict.fromkeys(found)), broadcast, channel


def _resolve_step_id_ref(conn: Any, scope_id: str, ref: Any) -> int:
    """Resolve an integer step ID, numeric string, or @name/lane_key reference into a step_id (0 if unset)."""
    if ref is None or isinstance(ref, bool):
        return 0
    if isinstance(ref, int):
        return max(0, ref)
    s = str(ref).strip()
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    resolver = getattr(_bus, "resolve_step_id_by_name", None)
    if callable(resolver):
        hit = resolver(conn, scope_id, s)
        if hit is not None:
            return int(hit)
    clean = s.lstrip("@#").strip()
    if clean.isdigit():
        return int(clean)
    return 0


_BLIND_VISION_RE = re.compile(
    r"\b(?:"
    r"no\s+vision(?:\s+tool|\s+access)?|"
    r"no\s+vision_analyze|"
    r"without\s+vision(?:\s+inspection)?|"
    r"vision\s+(?:is\s+)?unavailable|"
    r"lacking\s+vision|"
    r"blind\s+(?:pass|verdict)|"
    r"(?:cannot|can['’]?t|unable\s+to|could\s+not|couldn['’]?t|did\s+not|didn['’]?t|haven['’]?t|not\s+able\s+to)\s+"
    r"(?:view|see|inspect|read|open|analyze)\s+(?:the\s+|any\s+)?(?:screenshot|screenshots|image|images|visual|visuals|png|ui\s+frame)"
    r")\b",
    re.IGNORECASE,
)


def _summary_admits_blind_vision(summary: str) -> bool:
    return bool(summary and _BLIND_VISION_RE.search(summary))


def _scope_has_visual_artifacts(conn: Any, scope_id: str, *, stored_atts: list[dict[str, Any]] | None = None) -> bool:
    for att in stored_atts or ():
        if isinstance(att, dict) and str(att.get("kind") or "").lower() in ("screenshot", "image", "visual_diff"):
            return True
    if conn is None or not scope_id:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM artifacts WHERE scope_id = ? "
            "AND (LOWER(type) IN ('screenshot', 'image', 'visual_diff') OR LOWER(mime_type) LIKE 'image/%') "
            "LIMIT 1",
            (scope_id,),
        ).fetchone()
        return row is not None
    except Exception:
        return False


def _retired_addressee_hint(conn: Any, scope_id: str, target_ref: str) -> str:
    """Return active same-role and live teammate suggestions when addressing a retired teammate."""
    if conn is None or not scope_id:
        return ""
    clean = str(target_ref or "").strip().lstrip("@").strip().lower()
    retired_role = ""
    if clean:
        with contextlib.suppress(Exception):
            r_row = conn.execute(
                "SELECT role_profile FROM roster WHERE scope_id = ? AND state = 'retired' "
                "AND (LOWER(role_name) = ? OR child_session = ?) ORDER BY stopped_ts DESC LIMIT 1",
                (scope_id, clean, target_ref),
            ).fetchone()
            if r_row is not None:
                retired_role = str(r_row["role_profile"] or "").strip().lower()
    active_rows = conn.execute(
        "SELECT role_name, role_profile FROM roster WHERE scope_id = ? AND state != 'retired' ORDER BY started_ts ASC",
        (scope_id,),
    ).fetchall()
    same_role: list[str] = []
    live_all: list[str] = []
    for row in active_rows:
        rn = str(row["role_name"] or "").strip()
        rp = str(row["role_profile"] or "").strip().lower()
        if not rn:
            continue
        handle = f"@{rn}"
        if handle not in live_all:
            live_all.append(handle)
        if retired_role and rp == retired_role and handle not in same_role:
            same_role.append(handle)
    parts: list[str] = []
    if same_role:
        parts.append(f"Active {retired_role}: {', '.join(same_role)}.")
    if live_all:
        parts.append(f"Live addressees: {', '.join(live_all)} (or @all).")
    elif not parts:
        parts.append("No other live teammates in scope; use @all or ask @coordinator.")
    return " ".join(parts)


def _parse_json_dict_arg(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("{"):
            with contextlib.suppress(Exception):
                val = json.loads(s)
                if isinstance(val, dict):
                    return val
    return {}


def _parse_json_list_arg(raw: Any) -> list[Any]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, (list, tuple)):
        return list(raw)
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("["):
            with contextlib.suppress(Exception):
                val = json.loads(s)
                if isinstance(val, list):
                    return val
    return [raw] if str(raw).strip() else []


_CONTRACT_TYPE_CHECKS: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list, tuple),
    "object": (dict,),
}


def _validate_contract_requirements(
    args: dict[str, Any],
    packet: dict[str, Any] | None = None,
    *,
    structured_payload: dict[str, Any] | None = None,
) -> list[str]:
    """Validate declarative required_fields / contract_schema; return list of human-readable error strings."""
    pkt = packet if isinstance(packet, dict) else {}
    req_fields: list[str] = []
    for src in (pkt.get("required_fields"), args.get("required_fields")):
        for f in _str_list(src):
            if f not in req_fields:
                req_fields.append(f)
    schema = _parse_json_dict_arg(args.get("contract_schema")) or _parse_json_dict_arg(pkt.get("contract_schema"))
    if isinstance(schema.get("required"), list):
        for f in schema["required"]:
            fs = str(f or "").strip()
            if fs and fs not in req_fields:
                req_fields.append(fs)
    merged: dict[str, Any] = {}
    if isinstance(structured_payload, dict):
        merged.update(structured_payload)
    for k in ("verdict_data", "structured_output"):
        d_val = _parse_json_dict_arg(args.get(k))
        if d_val:
            merged.update(d_val)
    for k in ("checks", "artifacts_produced", "files", "files_changed", "evidence", "evidence_refs", "attachments", "summary", "verdict", "outcome", "status"):
        if k in args and args[k] is not None and args[k] != "":
            merged.setdefault(k, args[k])
    errors: list[str] = []
    for rf in req_fields:
        val = merged.get(rf)
        if val is None or val == "" or val == [] or val == {}:
            errors.append(f"missing required field {rf!r}")
    props_raw = schema.get("properties")
    props = props_raw if isinstance(props_raw, dict) else {}
    for pname, pspec in props.items():
        if pname not in merged or merged[pname] is None or not isinstance(pspec, dict):
            continue
        ptype = str(pspec.get("type") or "").strip().lower()
        if ptype in _CONTRACT_TYPE_CHECKS:
            v = merged[pname]
            if ptype == "integer" and isinstance(v, bool):
                errors.append(f"field {pname!r} must be integer")
            elif ptype == "number" and isinstance(v, bool):
                errors.append(f"field {pname!r} must be number")
            elif not isinstance(v, _CONTRACT_TYPE_CHECKS[ptype]):
                errors.append(f"field {pname!r} must be {ptype}")
    return errors


def hive_submit(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail(
                "no active scope for this session",
                next="Respond directly to the user or launch a team with hive_spawn first.",
            )

        raw_outcome = _text(args.get("outcome"), "outcome").strip().lower()
        raw_status = _text(args.get("status"), "status").strip().lower() or raw_outcome
        raw_verdict = _text(args.get("verdict"), "verdict").strip().upper()
        raw_target = args.get("target") if args.get("target") is not None else args.get("target_step_id")
        target_refs: list[str] = []
        if raw_target is not None:
            if isinstance(raw_target, (list, tuple)):
                target_refs.extend(str(x).strip() for x in raw_target if str(x or "").strip())
            else:
                s_rt = str(raw_target).strip()
                if s_rt:
                    target_refs.extend(part.strip() for part in s_rt.split(",") if part.strip())
        for extra_t in _str_list(args.get("targets")):
            for part in extra_t.split(","):
                p_clean = part.strip()
                if p_clean and p_clean not in target_refs:
                    target_refs.append(p_clean)
        explicit_targets: list[int] = []
        for t_ref in target_refs:
            resolved_t = _resolve_step_id_ref(conn, scope_id, t_ref)
            if resolved_t <= 0:
                return _fail(
                    f"target {t_ref!r} not found in scope {scope_id!r}",
                    next="Pass a live or completed @name target from this swarm.",
                )
            if resolved_t not in explicit_targets:
                explicit_targets.append(resolved_t)
        explicit_target = explicit_targets[0] if explicit_targets else 0

        canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
        caller_member = _bus.member_row(conn, scope_id, canon_caller) if canon_caller else None
        caller_role = str((caller_member or {}).get("role_profile") or "").strip().lower()
        caller_prof = _driver.resolve_role_profile(caller_role) if caller_role else None
        caller_is_coord = _driver.is_coordinator_role(caller_role)
        caller_is_judge = bool(caller_prof and caller_prof.can_judge)

        step_id = _resolve_step_id_ref(conn, scope_id, args.get("step_id"))
        step = _driver._step_fetch(conn, scope_id, step_id) if step_id else _active_step_for_session(conn, scope_id, session_id)
        if not step and caller_is_judge and canon_caller:
            own_j_row = conn.execute(
                "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? "
                "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 WHEN 'pending' THEN 2 WHEN 'done' THEN 3 ELSE 4 END, step_id DESC LIMIT 1",
                (scope_id, canon_caller),
            ).fetchone()
            if own_j_row is not None:
                step = dict(own_j_row)
        judge_without_own_step = False
        if (
            not step
            and explicit_target > 0
            and (bool(raw_verdict) or raw_status in ("pass", "passed", "fail", "failed", "needs_info"))
        ):
            step = _driver._step_fetch(conn, scope_id, explicit_target)
            if step is not None and caller_is_judge:
                judge_without_own_step = True
        if not step:
            return _fail(f"no matching step found in scope {scope_id!r}")
        step_id = int(step["step_id"])

        scope_row = _bus.scope_get(conn, scope_id) or {}
        step_owner = str(step.get("child_session") or "")
        step_role = str(step.get("role_profile") or "").strip().lower()
        step_prof = _driver.resolve_role_profile(step_role)
        step_is_coord = _driver.is_coordinator_role(step_role)
        if session_id and step_owner and canon_caller != step_owner and not judge_without_own_step:
            is_owner_coord = caller_is_coord or canon_caller == str(scope_row.get("owner_session") or "")
            step_label = str(step.get("lane_key") or step.get("name") or step_role or step_owner)
            if is_owner_coord and not step_is_coord:
                return _fail(
                    f"@{step_label} owns that task; use hive_post to ask @{step_label} to submit their own work."
                )
            if not is_owner_coord:
                if caller_is_judge:
                    if explicit_targets:
                        return _fail(
                            f"Your verifier lane has no active step for this session; ask @coordinator to activate your lane before judging @{step_label}.",
                            error_code="invalid_param",
                        )
                    return _fail(
                        f"Pass target='@{step_label}' with outcome='pass'|'fail'|'needs_info' to review @{step_label}'s work."
                    )
                return _fail(
                    f"Cannot submit work owned by @{step_label}; submit only your own work."
                )

        summary = _text(
            args.get("summary")
            if args.get("summary") is not None
            else (args.get("message") if args.get("message") is not None else (args.get("body") or args.get("text"))),
            "summary",
            limit=16000,
        ).strip()
        if not summary:
            return _fail("summary is required", next="Pass summary describing what you did, tested, or encountered.")
        files_raw = args.get("files") if args.get("files") is not None else args.get("files_changed")
        evidence_raw = args.get("evidence") if args.get("evidence") is not None else args.get("evidence_refs")
        files_changed = _str_list(files_raw)
        evidence_refs = _str_list(evidence_raw)
        verdict_data = _parse_json_dict_arg(args.get("verdict_data"))
        checks_list = _parse_json_list_arg(args.get("checks"))
        artifacts_produced = _str_list(args.get("artifacts_produced"))
        structured_output = _parse_json_dict_arg(args.get("structured_output"))
        structured_bundle: dict[str, Any] = {}
        if verdict_data:
            structured_bundle["verdict_data"] = verdict_data
        if checks_list:
            structured_bundle["checks"] = checks_list
        if artifacts_produced:
            structured_bundle["artifacts_produced"] = artifacts_produced
        if structured_output:
            structured_bundle["structured_output"] = structured_output
        ctx = kwargs.get("ctx") or get_ctx()
        submit_attempt_hint = max(1, int(step.get("attempt") or 1))
        stored_atts = _ingest_attachments(
            conn,
            scope_row,
            scope_id,
            args.get("attachments"),
            producer_session=canon_caller or step_owner or "worker",
            step_id=step_id,
            attempt=submit_attempt_hint,
            ctx=ctx,
        )
        if stored_atts and not evidence_refs:
            evidence_refs = [str(a.get("path") or a.get("uri") or a.get("name") or "") for a in stored_atts if a.get("path") or a.get("uri") or a.get("name")]

        is_judge_role = bool(step_prof.can_judge or caller_is_judge)
        coerced_pass_note = ""
        if not is_judge_role and explicit_target <= 0 and not raw_verdict and raw_status in ("pass", "passed"):
            raw_status = "done"
            coerced_pass_note = "Coerced outcome='pass' to 'done' for non-reviewer submission."
        is_verifier = (
            is_judge_role
            or bool(raw_verdict)
            or raw_status in ("pass", "passed", "needs_info")
            or (explicit_target > 0 and raw_status in ("fail", "failed"))
        )

        if is_verifier:
            if is_judge_role and not raw_verdict and raw_status not in ("pass", "passed", "fail", "failed", "needs_info"):
                return _fail(
                    "Verifier/auditor hive_submit requires outcome='pass', 'fail', or 'needs_info'."
                )
            if raw_verdict:
                verdict_val = raw_verdict
            elif raw_status == "needs_info":
                verdict_val = "NEEDS_INFO"
            elif raw_status in ("pass", "passed", "done", "ok"):
                verdict_val = "PASS"
            else:
                verdict_val = "FAIL"
            if verdict_val not in ("PASS", "FAIL", "NEEDS_INFO"):
                return _fail("verdict must be PASS, FAIL, or NEEDS_INFO")
            packet = _driver._json_loads(step.get("work_packet_json"), {})
            if verdict_val != "NEEDS_INFO":
                contract_errs = _validate_contract_requirements(args, packet, structured_payload=structured_bundle)
                if contract_errs:
                    return _fail(
                        "Submission does not satisfy declarative step contract: " + "; ".join(contract_errs),
                        error_code="contract_incomplete",
                        missing=contract_errs,
                        scope_id=scope_id,
                        step_id=step_id,
                        next="Include the required structured fields (verdict_data/checks/structured_output/artifacts_produced) and resubmit.",
                    )
            if explicit_target <= 0:
                explicit_target = int(packet.get("verify_of_step") or packet.get("target_step_id") or 0)
            if explicit_target > 0:
                target_step_id = explicit_target
                standalone = False
            else:
                target_step_id = step_id
                standalone = is_judge_role
            target_step = _driver._step_fetch(conn, scope_id, target_step_id) or step
            target_attempt = int(packet.get("verify_of_attempt") or target_step.get("attempt") or 1)
            judge = canon_caller or session_id or str(step.get("child_session") or "verifier")

            if verdict_val == "PASS":
                eff_judge_role = (caller_role or step_role or "").strip().lower()
                tgt_lbl_low = str(target_step.get("lane_key") or target_step.get("name") or "").strip().lower()
                own_lbl_low = str(step.get("lane_key") or step.get("name") or "").strip().lower()
                is_visual_reviewer = (
                    eff_judge_role in ("critic", "verifier")
                    or (
                        is_judge_role
                        and any(tok in (tgt_lbl_low + " " + own_lbl_low) for tok in ("ui", "visual", "critic", "design"))
                    )
                )
                if (
                    is_visual_reviewer
                    and _summary_admits_blind_vision(summary)
                    and _scope_has_visual_artifacts(conn, scope_id, stored_atts=stored_atts)
                ):
                    return _fail(
                        "Cannot submit verdict='PASS' without inspecting existing UI screenshot/image artifacts.",
                        error_code="blind_visual_verdict",
                        scope_id=scope_id,
                        step_id=step_id,
                        next="Inspect the screenshot artifacts with vision_analyze first, or submit outcome='needs_info' / 'blocked'.",
                    )
                if eff_judge_role in ("verifier", "breaker", "critic") and _read_qa_gate_mode(ctx) != "advisory":
                    has_indep_ev = bool(evidence_refs or stored_atts)
                    if not has_indep_ev:
                        sess_cands = [x for x in (canon_caller, session_id) if x]
                        if sess_cands:
                            ph = ",".join("?" for _ in sess_cands)
                            art_hit = conn.execute(
                                f"SELECT 1 FROM artifacts WHERE scope_id = ? AND producer_session IN ({ph}) "
                                "AND type IN ('evidence', 'report', 'log', 'diff', 'screenshot', 'image') LIMIT 1",
                                (scope_id, *sess_cands),
                            ).fetchone()
                            if art_hit is not None:
                                has_indep_ev = True
                            if not has_indep_ev:
                                with contextlib.suppress(Exception):
                                    ev_hit = conn.execute(
                                        f"SELECT 1 FROM evidence_runs WHERE scope_id = ? AND session_id IN ({ph}) LIMIT 1",
                                        (scope_id, *sess_cands),
                                    ).fetchone()
                                    if ev_hit is not None:
                                        has_indep_ev = True
                    if not has_indep_ev:
                        return _fail(
                            "Sycophancy guard: verifier/breaker/critic cannot submit verdict='PASS' with 0 independent verification evidence or tool-run records.",
                            error_code="sycophancy_guard",
                            scope_id=scope_id,
                            step_id=step_id,
                            next="Run verification commands or attach evidence/artifacts before submitting PASS (or set qa_gate_mode='advisory').",
                        )

            if verdict_val == "NEEDS_INFO":
                _driver._db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET status = 'waiting' WHERE scope_id = ? AND step_id = ?",
                        (scope_id, int(step_id)),
                    ),
                )
                coord_row = conn.execute(
                    "SELECT child_session FROM roster WHERE scope_id = ? "
                    "AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
                    "ORDER BY started_ts ASC LIMIT 1",
                    (scope_id,),
                ).fetchone()
                to_coord = str(coord_row["child_session"]) if coord_row is not None else (str(scope_row.get("owner_session") or "") or None)
                target_label = str(target_step.get("lane_key") or target_step.get("name") or _caller_name(conn, scope_id, session_id))
                ni_audience = "coordinator" if scope_row.get("parent_scope_id") or coord_row is not None else "primary"
                ni_body = f"Needs more info (@{target_label}): {summary}"[:2000]
                msg_id, bseq = 0, 0
                esc_open_fn = getattr(_bus, "escalation_open", None)
                esc_opened = False
                if callable(esc_open_fn):
                    try:
                        esc_res = esc_open_fn(
                            conn,
                            scope_id,
                            step_id=int(step_id),
                            asked_by=canon_caller or judge,
                            question=ni_body,
                            tried=summary[:1000],
                            audience=ni_audience,
                            to_session=to_coord,
                        )
                        if isinstance(esc_res, dict) and int(esc_res.get("message_id") or 0) > 0:
                            msg_id = int(esc_res.get("message_id") or 0)
                            bseq = int(esc_res.get("board_seq") or 0)
                            esc_opened = True
                    except Exception as exc:
                        logger.debug("NEEDS_INFO escalation_open failed (%s): %s", scope_id, exc)
                if not esc_opened:
                    msg_ref = _bus.post_msg(
                        conn,
                        scope_id,
                        sender_session=canon_caller or judge,
                        sender_name=_caller_name(conn, scope_id, session_id),
                        kind="need_decision",
                        body=ni_body,
                        to_session=to_coord,
                        audience=ni_audience,
                    )
                    msg_id, bseq = _driver._unpack_msg_ref(msg_ref)
                _wake_coordinator_on_leaf_submit(
                    conn,
                    scope_id,
                    scope_row,
                    canon_caller,
                    caller_role,
                    _caller_name(conn, scope_id, session_id),
                    step_id,
                    f"Needs more info (@{target_label}): {summary}",
                    ctx,
                )
                _driver.signal_board_event()
                return _ok(
                    scope_id=scope_id,
                    step_id=step_id,
                    target_step_id=target_step_id,
                    verdict="NEEDS_INFO",
                    message_id=msg_id,
                    board_seq=bseq,
                    **({"attachments": stored_atts} if stored_atts else {}),
                    next="End your turn now to wait for the answer.",
                )

            vr_kwargs: dict[str, Any] = {}
            try:
                if "standalone" in inspect.signature(_bus.verdict_record).parameters:
                    vr_kwargs["standalone"] = standalone
            except Exception:
                pass
            all_targets = explicit_targets if explicit_targets else [target_step_id]
            vres: dict[str, Any] | Any = None
            sup_fn = getattr(_bus, "step_supersede_lane_failures", None)
            if len(all_targets) > 1:
                resolved_rows: list[tuple[int, dict[str, Any], int]] = []
                for tid_i in all_targets:
                    t_row = _driver._step_fetch(conn, scope_id, tid_i) or (target_step if tid_i == target_step_id else None)
                    if t_row is None:
                        return _fail(f"no matching target step {tid_i} in scope {scope_id!r}")
                    t_att = int(packet.get("verify_of_attempt") or t_row.get("attempt") or 1)
                    t_role = str(t_row.get("role_profile") or "").strip().lower()
                    t_sa = bool(standalone and _driver.resolve_role_profile(t_role).can_judge) if t_role else False
                    if judge == str(scope_row.get("owner_session") or "") or (not t_sa and judge == str(t_row.get("child_session") or "")):
                        raise ValueError("judge cannot be step author or scope owner_session")
                    resolved_rows.append((int(tid_i), t_row, t_att))
                targets_tag = ", ".join(
                    f"@{str((t_row.get('lane_key') or t_row.get('name') or tid_i)).lstrip('@')} (#{tid_i})"
                    for tid_i, t_row, _ in resolved_rows
                )
                first_tid, first_row, first_att = resolved_rows[0]
                coalesced_summary = f"{summary}\n[Verified targets: {targets_tag}]"
                try:
                    cur_v = _bus.verdict_record(
                        conn,
                        scope_id,
                        first_tid,
                        first_att,
                        judge,
                        verdict_val,
                        coalesced_summary,
                        evidence_refs,
                        **vr_kwargs,
                    )
                except ValueError as exc:
                    msg_e = str(exc)
                    if "cannot judge" in msg_e.lower():
                        return _fail(
                            f"Your role '{caller_role or step_role}' cannot issue verdicts; "
                            "report completion via hive_submit(outcome='done', summary=...) or ask @coordinator to assign a 'verifier'."
                        )
                    raise
                if isinstance(cur_v, dict) and cur_v.get("ok") is False:
                    return json.dumps({**cur_v, "scope_id": scope_id, "step_id": step_id})
                vres = cur_v
                for tid_i, t_row, t_att in resolved_rows[1:]:
                    _bus.artifact_add(
                        conn,
                        scope_id,
                        judge,
                        "verdict",
                        type_value="verdict",
                        body=(f"{verdict_val}: {summary}")[: int(getattr(_bus, "MAX_ARTIFACT_BODY", 16000) or 16000)],
                        meta={
                            "verdict": verdict_val,
                            "evidence_refs": list(evidence_refs or []),
                            "coalesced_targets": [t[0] for t in resolved_rows],
                        },
                        step_id=int(tid_i),
                        attempt=int(t_att),
                    )
                    if verdict_val == "PASS" and str(t_row.get("status") or "") in ("active", "waiting"):
                        _driver._db_write(
                            conn,
                            lambda _tid=int(tid_i): conn.execute(
                                "UPDATE steps SET status = 'done', ended_ts = COALESCE(ended_ts, ?) WHERE scope_id = ? AND step_id = ?",
                                (time.time(), scope_id, _tid),
                            ),
                        )
                    elif verdict_val == "FAIL" and str(t_row.get("status") or "") in ("done", "waiting"):
                        _driver._db_write(
                            conn,
                            lambda _tid=int(tid_i): conn.execute(
                                "UPDATE steps SET status = 'failed', ended_ts = COALESCE(ended_ts, ?) WHERE scope_id = ? AND step_id = ?",
                                (time.time(), scope_id, _tid),
                            ),
                        )
                if verdict_val == "PASS" and callable(sup_fn):
                    for tid_i, t_row, _ in resolved_rows:
                        if tid_i > 0:
                            t_lane = str((t_row or {}).get("lane_key") or (t_row or {}).get("name") or "")
                            t_cs = str((t_row or {}).get("child_session") or "")
                            if t_lane or t_cs:
                                with contextlib.suppress(Exception):
                                    sup_fn(conn, scope_id, t_lane, int(tid_i), child_session=t_cs)
            else:
                for tid_i in all_targets:
                    t_row = _driver._step_fetch(conn, scope_id, tid_i) or target_step
                    t_att = int(packet.get("verify_of_attempt") or (t_row or {}).get("attempt") or 1)
                    if step_id != tid_i and int(packet.get("verify_of_step") or 0) != tid_i:
                        with contextlib.suppress(Exception):
                            _driver._update_step_packet(
                                conn,
                                scope_id,
                                step_id,
                                {"verify_of_step": int(tid_i), "target_step_id": int(tid_i), "verify_of_attempt": int(t_att)},
                            )
                    try:
                        cur_v = _bus.verdict_record(
                            conn,
                            scope_id,
                            tid_i,
                            t_att,
                            judge,
                            verdict_val,
                            summary,
                            evidence_refs,
                            **vr_kwargs,
                        )
                    except ValueError as exc:
                        msg_e = str(exc)
                        if "cannot judge" in msg_e.lower():
                            return _fail(
                                f"Your role '{caller_role or step_role}' cannot issue verdicts; "
                                "report completion via hive_submit(outcome='done', summary=...) or ask @coordinator to assign a 'verifier'."
                            )
                        raise
                    if isinstance(cur_v, dict) and cur_v.get("ok") is False:
                        return json.dumps({**cur_v, "scope_id": scope_id, "step_id": step_id})
                    vres = cur_v
                    if verdict_val == "PASS" and callable(sup_fn) and tid_i > 0:
                        t_lane = str((t_row or {}).get("lane_key") or (t_row or {}).get("name") or "")
                        t_cs = str((t_row or {}).get("child_session") or "")
                        if t_lane or t_cs:
                            with contextlib.suppress(Exception):
                                sup_fn(conn, scope_id, t_lane, int(tid_i), child_session=t_cs)

            if structured_bundle:
                with contextlib.suppress(Exception):
                    v_art_row = conn.execute(
                        "SELECT id, meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'verdict' ORDER BY id DESC LIMIT 1",
                        (scope_id, int(target_step_id)),
                    ).fetchone()
                    if v_art_row is not None:
                        v_meta = _driver._json_loads(v_art_row["meta_json"], {})
                        if isinstance(v_meta, dict):
                            v_meta.update(structured_bundle)
                            _driver._db_write(
                                conn,
                                lambda: conn.execute(
                                    "UPDATE artifacts SET meta_json = ? WHERE id = ?",
                                    (json.dumps(v_meta, ensure_ascii=False), int(v_art_row["id"])),
                                ),
                            )

            # Mark judge step itself done directly without writing a delta artifact
            # (never mark the target builder's step done if judge has no own step row)
            if not judge_without_own_step and (standalone or step_id != target_step_id):
                mark_fn = getattr(_bus, "step_mark_done", None)
                if callable(mark_fn):
                    mark_fn(conn, scope_id, step_id)
                else:
                    _driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET status = 'done', ended_ts = COALESCE(ended_ts, ?) "
                            "WHERE scope_id = ? AND step_id = ?",
                            (time.time(), scope_id, int(step_id)),
                        ),
                    )
            comp_res: dict[str, Any] | None = None
            if standalone:
                with contextlib.suppress(Exception):
                    comp_res = _driver.on_step_completed(ctx, conn, scope_id, step_id)
            if not (isinstance(comp_res, dict) and comp_res.get("action") == "scope_digest_ready"):
                _wake_coordinator_on_leaf_submit(
                    conn,
                    scope_id,
                    scope_row,
                    canon_caller,
                    caller_role,
                    _caller_name(conn, scope_id, session_id),
                    step_id,
                    f"[{verdict_val}] {summary}",
                    ctx,
                )
            return _ok(
                scope_id=scope_id,
                step_id=step_id,
                target_step_id=target_step_id,
                verdict=verdict_val,
                **structured_bundle,
                **({"attachments": stored_atts} if stored_atts else {}),
                next="End your turn cleanly now unless another task is active.",
            )

        status_map = {"completed": "done", "complete": "done", "ok": "done", "success": "done"}
        status_norm = status_map.get(raw_status, raw_status or "done")
        if status_norm not in ("done", "fail", "failed", "blocked"):
            return _fail("outcome must be one of: done, pass, fail, blocked, needs_info")
        if status_norm == "fail":
            status_norm = "failed"

        producer = _canonical_session(conn, scope_id, session_id) or str(step.get("child_session") or "worker")
        base_attempt = max(1, int(step.get("attempt") or 1))
        attempt_cur = base_attempt

        cwd = ""
        if ctx is not None and hasattr(ctx, "session_cwd"):
            try:
                cwd = str(ctx.session_cwd() or "")
            except Exception:
                cwd = ""
        tree_sha = _git_tree_sha(cwd)
        submit_tree_sha = tree_sha
        step_pkt = _driver._json_loads(step.get("work_packet_json"), {})
        if status_norm == "done":
            contract_errs = _validate_contract_requirements(args, step_pkt, structured_payload=structured_bundle)
            if contract_errs:
                return _fail(
                    "Submission does not satisfy declarative step contract: " + "; ".join(contract_errs),
                    error_code="contract_incomplete",
                    missing=contract_errs,
                    scope_id=scope_id,
                    step_id=step_id,
                    next="Include the required structured fields (structured_output/verdict_data/checks/artifacts_produced) and resubmit.",
                )
            cit_err = _validate_citation_oracle_claims(conn, scope_id, scope_row, args)
            if cit_err:
                return _fail(
                    cit_err,
                    error_code="citation_oracle_failed",
                    scope_id=scope_id,
                    step_id=step_id,
                    next="Attach valid claims=[{text, source}] anchored to existing artifacts, files, or URLs.",
                )
        step_eff = _driver.resolve_effective_write_policy(
            step_prof,
            allowed_paths=step_pkt.get("allowed_paths"),
            read_only=step_pkt.get("read_only"),
        )
        need_cmd = str(step.get("evidence_cmd") or "").strip()
        if (
            status_norm == "done"
            and not step_is_coord
            and not is_judge_role
            and step_eff.can_write
            and not caller_is_coord
        ):
            ev_rows = conn.execute(
                "SELECT git_tree_sha, meta_json FROM artifacts "
                "WHERE scope_id = ? AND step_id = ? AND attempt = ? AND type = 'evidence' ORDER BY id DESC",
                (scope_id, step_id, attempt_cur),
            ).fetchall()
            _non_code_roles = frozenset(
                {"briefer", "synthesizer", "documenter", "researcher", "auditor", "secretary", "editor", "librarian", "planner", "strategist", "analyst"}
            )
            needs_ev_check = bool(ev_rows or need_cmd or (step_prof.requires_evidence_by_default and files_changed))
            if needs_ev_check and step_prof.name in _non_code_roles:
                if not need_cmd and not step_prof.requires_evidence_by_default:
                    # Non-code roles without an explicit acceptance_cmd must not be blocked by brownfield repo baseline exits.
                    needs_ev_check = False
                elif stored_atts or evidence_refs:
                    needs_ev_check = False
                else:
                    art_ok = conn.execute(
                        "SELECT 1 FROM artifacts WHERE scope_id = ? AND step_id = ? AND type != 'evidence' LIMIT 1",
                        (scope_id, step_id),
                    ).fetchone()
                    if art_ok is not None:
                        needs_ev_check = False
            if needs_ev_check:
                has_valid_ev = False
                for er in ev_rows:
                    meta = _driver._json_loads(er["meta_json"], {})
                    if meta.get("valid") is False or int(meta.get("returncode", -1)) != 0:
                        continue
                    ev_sha = str(er["git_tree_sha"] or "").strip()
                    if tree_sha:
                        # Require exact SHA match when session cwd is live (or when no explicit evidence SHA was recorded)
                        if (cwd or not ev_sha) and ev_sha != tree_sha:
                            continue
                    if need_cmd and not _cmd_satisfies_compat(need_cmd, str(meta.get("command") or "")):
                        continue
                    if not cwd and ev_sha:
                        submit_tree_sha = ev_sha
                    has_valid_ev = True
                    break
                if not has_valid_ev:
                    ev_problems: list[str] = []
                    for er in ev_rows[:5]:
                        meta = _driver._json_loads(er["meta_json"], {})
                        cmd_s = str(meta.get("command") or "").strip()[:160]
                        if meta.get("stale") or meta.get("valid") is False:
                            by_file = str(
                                meta.get("invalidated_by_file")
                                or meta.get("invalidated_by_path")
                                or meta.get("invalidated_by")
                                or ""
                            ).strip()
                            ev_problems.append(
                                f"evidence {cmd_s or '(check)'} went stale after a later edit"
                                + (f" to {by_file}" if by_file else "")
                            )
                        elif int(meta.get("returncode", -1)) != 0:
                            ev_problems.append(f"evidence {cmd_s or '(check)'} exited {meta.get('returncode')}")
                        elif need_cmd and not _cmd_satisfies_compat(need_cmd, cmd_s):
                            ev_problems.append(f"evidence {cmd_s or '(check)'} does not match required {need_cmd!r}")
                        elif tree_sha:
                            ev_problems.append(f"evidence {cmd_s or '(check)'} ran on an older working tree")
                    if not ev_rows:
                        ev_problems.append("no passing verification run recorded for this attempt")
                    return _fail(
                        f"Run verification checks ({step.get('evidence_cmd') or 'tests/checks'}) after your latest edits "
                        "before calling hive_submit(outcome='done').",
                        reason="; ".join(ev_problems)[:600],
                        next="Re-run the verification command now (exit 0), then call hive_submit again.",
                    )

        submit_kwargs: dict[str, Any] = {}
        try:
            if "attempt_override" in inspect.signature(_bus.step_submit).parameters:
                submit_kwargs["attempt_override"] = attempt_cur
        except Exception:
            pass
        sres = _bus.step_submit(
            conn,
            scope_id,
            step_id,
            producer,
            status_norm,
            summary,
            files_changed,
            evidence_refs,
            submit_tree_sha,
            **submit_kwargs,
        )
        if isinstance(sres, dict) and sres.get("ok") is False:
            return json.dumps({**sres, "scope_id": scope_id, "step_id": step_id})
        if status_norm == "done" and structured_bundle:
            with contextlib.suppress(Exception):
                _bus.artifact_add(
                    conn,
                    scope_id,
                    producer,
                    f"structured-output-{step_id}",
                    type_value="report",
                    body=json.dumps(structured_bundle, ensure_ascii=False)[:16000],
                    meta={"kind": "structured_output", **structured_bundle},
                    step_id=step_id,
                    attempt=attempt_cur,
                )
        if status_norm == "done" and isinstance(sres, dict):
            gate = sres.get("gate")
            if (
                isinstance(gate, dict)
                and gate.get("evidence_ok") is False
                and not step_is_coord
                and not is_judge_role
                and step_eff.can_write
                and not caller_is_coord
            ):
                return _fail(
                    str(gate.get("reason") or "missing valid exit=0 evidence"),
                    scope_id=scope_id,
                    step_id=step_id,
                    next="Run verification checks after your latest edits and retry hive_submit.",
                )

        if status_norm == "done":
            rel_member_fn = getattr(_bus, "claim_release_for_member", None)
            caller_lbl = _caller_name(conn, scope_id, session_id)
            if callable(rel_member_fn):
                with contextlib.suppress(Exception):
                    rel_member_fn(
                        conn,
                        scope_id,
                        caller_lbl or str(step.get("lane_key") or ""),
                        session_id=canon_caller or session_id,
                    )
                if step_owner and step_owner not in {canon_caller, session_id}:
                    with contextlib.suppress(Exception):
                        rel_member_fn(conn, scope_id, str(step.get("lane_key") or ""), session_id=step_owner)
                with contextlib.suppress(Exception):
                    rel_member_fn(conn, scope_id, f"step:{step_id}", session_id=f"step:{step_id}")
            elif hasattr(_bus, "claim_release_all"):
                for sid_rel in {x for x in (canon_caller, session_id, step_owner, f"step:{step_id}") if x}:
                    with contextlib.suppress(Exception):
                        _bus.claim_release_all(conn, scope_id, sid_rel)

        merge_q_res: dict[str, Any] | None = None
        handback_files: list[dict[str, Any]] = []
        if status_norm == "done":
            wt_member = _bus.member_row(conn, scope_id, canon_caller or session_id) if (canon_caller or session_id) else None
            wt_path = str((wt_member or {}).get("worktree_path") or step_pkt.get("worktree_path") or "").strip()
            wt_branch = str(step_pkt.get("branch_name") or "").strip()
            proj_root_wt = str(step_pkt.get("project_root") or _scope_project_root(conn, scope_id) or "").strip()
            if wt_path and hasattr(_driver, "collect_worktree_handback_files"):
                with contextlib.suppress(Exception):
                    handback_files = _driver.collect_worktree_handback_files(
                        conn,
                        scope_id,
                        step_id,
                        str(step.get("lane_key") or step.get("name") or caller_lbl or f"step-{step_id}"),
                        wt_path,
                        float(step.get("started_ts") or 0.0),
                        project_root=proj_root_wt,
                    )
            if wt_path and wt_branch and hasattr(_driver, "enqueue_and_rebase_worktree"):
                if proj_root_wt:
                    try:
                        merge_q_res = _driver.enqueue_and_rebase_worktree(
                            conn,
                            scope_id,
                            step_id,
                            str(step.get("lane_key") or step.get("name") or caller_lbl or f"step-{step_id}"),
                            wt_branch,
                            wt_path,
                            proj_root_wt,
                            _bus_root_for_conn(conn),
                            base_sha=str(step_pkt.get("base_sha") or ""),
                        )
                    except Exception as mq_exc:
                        logger.warning("enqueue_and_rebase_worktree failed: %s", mq_exc)

        _driver.signal_board_event()
        _wake_coordinator_on_leaf_submit(
            conn,
            scope_id,
            scope_row,
            canon_caller,
            caller_role,
            _caller_name(conn, scope_id, session_id),
            step_id,
            f"{status_norm}: {summary}",
            ctx,
        )
        final_status = sres.get("status", status_norm) if isinstance(sres, dict) else status_norm
        return _ok(
            scope_id=scope_id,
            step_id=step_id,
            status=final_status,
            **({"note": coerced_pass_note} if coerced_pass_note else {}),
            **({"attachments": stored_atts} if stored_atts else {}),
            **({"handback_files": handback_files} if handback_files else {}),
            **({"merge_queue": merge_q_res} if merge_q_res else {}),
            **({"conflict": True, "conflict_files": list(merge_q_res.get("conflict_files") or [])} if (merge_q_res and merge_q_res.get("conflict")) else {}),
            next="End your turn now to wait for review or follow-up updates.",
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_submit failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def _open_decision_escalation_impl(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    session_id: str,
    question: str,
    *,
    tried: str = "",
    to_ref: str = "",
    req_aud: str = "",
    step_id: int = 0,
    ctx: Any = None,
) -> str:
    """Open a need_decision escalation routed cleanly by scope authority, with HTML notice framing."""
    root_id = str(scope.get("root_swarm_id") or scope_id)
    root_scope = _bus.scope_get(conn, root_id) if root_id != scope_id else scope
    root_owner = str((root_scope or scope).get("owner_session") or "")
    canon_caller = _canonical_session(conn, scope_id, session_id)
    is_root_owner = (not canon_caller) or (canon_caller == root_owner)
    if not is_root_owner and (to_ref.lower() == "human" or req_aud == "human"):
        to_ref = ""
        req_aud = ""
    esc_fn = getattr(_bus, "escalation_open", None)
    if callable(esc_fn):
        esc_kw: dict[str, Any] = {
            "step_id": step_id,
            "asked_by": canon_caller or "unknown",
            "question": question,
            "tried": tried,
            "to": to_ref,
        }
        sig = inspect.signature(esc_fn)
        if "audience" in sig.parameters:
            esc_kw["audience"] = req_aud or ("human" if (is_root_owner and to_ref.lower() == "human") else "")
        res = esc_fn(conn, scope_id, **esc_kw)
        holder = str((res or {}).get("holder") or scope.get("owner_session") or "")
        aud = str((res or {}).get("audience") or "coordinator")
        msg_id = int((res or {}).get("message_id") or 0)
        bseq = int((res or {}).get("board_seq") or 0)
        notify_target = root_owner if holder in ("owner", "primary", "") else holder
        if aud != "human" and notify_target:
            notice_parts = [f"scope={scope_id}", "kind=escalation", f"msg_id={msg_id}"]
            if bseq:
                notice_parts.append(f"bseq={bseq}")
            if step_id:
                notice_parts.append(f"step={step_id}")
            esc_notice = (
                f"[System note: swarm {' '.join(notice_parts)}]\n"
                f"Decision needed (#{bseq or msg_id}): {question}"
                + (f" | tried: {tried}" if tried else "")
            )
            _driver.notify_owner_or_wake(
                conn,
                root_id,
                scope_id,
                notify_target,
                esc_notice,
                ctx=ctx,
                audience=aud,
                ticket=msg_id,
                board_seq=bseq,
                step_id=step_id,
                by_session=canon_caller,
            )
        _driver.signal_board_event()
        return json.dumps({"ok": True, "scope_id": scope_id, "step_id": step_id, **(res if isinstance(res, dict) else {"state": "open"})})

    target_scope = scope_id
    holder = str(scope.get("owner_session") or "owner")
    if session_id and session_id == scope.get("owner_session") and scope.get("parent_scope_id"):
        target_scope = str(scope["parent_scope_id"])
        parent_scope = _bus.scope_get(conn, target_scope) or {}
        holder = str(parent_scope.get("owner_session") or "owner")
    elif not scope.get("parent_scope_id") and session_id == scope.get("owner_session"):
        holder = "owner"

    esc_obj = {
        "state": "open",
        "question": question,
        "tried": tried,
        "opened_by": canon_caller or "unknown",
        "holder": holder,
        "opened_ts": time.time(),
    }
    if step_id:
        _driver._db_write(
            conn,
            lambda: conn.execute(
                "UPDATE steps SET status = 'waiting', escalation_json = ? WHERE scope_id = ? AND step_id = ?",
                (json.dumps(esc_obj), scope_id, step_id),
            ),
        )

    sender_name = _caller_name(conn, scope_id, session_id)
    body = f"Decision needed: {question}"
    if tried:
        body += f" | tried: {tried}"
    msg_ref = _bus.post_msg(
        conn,
        target_scope,
        sender_session=canon_caller or sender_name,
        sender_name=sender_name,
        kind="need_decision",
        body=body[:2000],
        to_session=None if holder == "owner" else holder,
    )
    msg_id, bseq = _driver._unpack_msg_ref(msg_ref)
    _driver.signal_board_event()
    return _ok(
        scope_id=scope_id,
        target_scope=target_scope,
        step_id=step_id,
        holder=holder,
        message_id=msg_id,
        board_seq=bseq,
    )


def _resolve_escalation_msg_impl(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    session_id: str,
    msg_seq: int,
    answer: str,
    *,
    ctx: Any = None,
) -> str:
    """Resolve an open need_decision message by message id or board_seq and wake its requester."""
    root_id = str(scope.get("root_swarm_id") or scope_id)
    try:
        mrow = conn.execute(
            "SELECT id, sender_session FROM messages "
            "WHERE scope_id = ? AND kind = 'need_decision' AND (id = ? OR board_seq = ?) "
            "ORDER BY id DESC LIMIT 1",
            (scope_id, msg_seq, msg_seq),
        ).fetchone()
    except Exception:
        mrow = conn.execute(
            "SELECT id, sender_session FROM messages "
            "WHERE scope_id = ? AND kind = 'need_decision' AND id = ? LIMIT 1",
            (scope_id, msg_seq),
        ).fetchone()
    raw_msg_id = int(mrow["id"]) if mrow is not None else msg_seq
    asked_sid = str(mrow["sender_session"] or "") if mrow is not None else ""
    canon_resolver = _canonical_session(conn, scope_id, session_id) if session_id else ""
    resolver_actor = canon_resolver or session_id or "owner"
    res = _bus.escalation_resolve_msg(conn, scope_id, raw_msg_id, resolver_actor, answer)
    if isinstance(res, dict) and res.get("ok") is False:
        return json.dumps({**res, "scope_id": scope_id, "message_id": raw_msg_id})
    resolver_ids = {s for s in (canon_resolver, session_id) if s}
    if asked_sid and asked_sid not in resolver_ids:
        _driver.wake_teammate(
            root_id,
            scope_id,
            asked_sid,
            f"Decision resolved (#{msg_seq}): {answer}",
            ctx=ctx,
            conn=conn,
            by_session=resolver_actor,
            reason="escalation_resolved",
            bypass_breaker=True,
        )
    _driver.signal_board_event()
    return _ok(scope_id=scope_id, message_id=raw_msg_id, resolved=True, result=res)


def hive_escalate(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        scope = _bus.scope_get(conn, scope_id)
        if not scope:
            return _fail(f"scope {scope_id!r} not found")

        action = _text(args.get("action"), "action").strip().lower()
        if not action:
            action = "open" if args.get("question") else "list"

        step_id = _int(args.get("step_id"), 0, low=0)
        if not step_id and action in ("open", "up", "resolve"):
            step = _active_step_for_session(conn, scope_id, session_id)
            if step:
                step_id = int(step["step_id"])

        if action == "list":
            rows = conn.execute(
                "SELECT step_id, name, status, escalation_json FROM steps "
                "WHERE scope_id = ? AND escalation_json IS NOT NULL AND escalation_json != '' "
                "ORDER BY step_id DESC LIMIT 20",
                (scope_id,),
            ).fetchall()
            items = []
            for r in rows:
                esc = _driver._json_loads(r["escalation_json"], {})
                if esc:
                    items.append({"step_id": int(r["step_id"]), "name": r["name"], "status": r["status"], **esc})
            return _ok(scope_id=scope_id, escalations=items)

        if action == "open":
            question = _text(args.get("question"), "question", limit=8000).strip()
            tried = _text(args.get("tried"), "tried", limit=8000).strip()
            if not question:
                return _fail("question is required for action='open'")
            to_ref = _text(args.get("to"), "to").strip()
            req_aud = _text(args.get("audience"), "audience").strip().lower()
            ctx = kwargs.get("ctx") or get_ctx()
            return _open_decision_escalation_impl(
                conn,
                scope,
                scope_id,
                session_id,
                question,
                tried=tried,
                to_ref=to_ref,
                req_aud=req_aud,
                step_id=step_id,
                ctx=ctx,
            )

        if action == "up":
            if not step_id:
                return _fail("step_id is required for action='up'")
            step = _driver._step_fetch(conn, scope_id, step_id)
            if not step:
                return _fail(f"step {step_id} not found")
            esc_obj = _driver._json_loads(step.get("escalation_json"), {})
            parent_scope_id = scope.get("parent_scope_id")
            root_id = str(scope.get("root_swarm_id") or scope_id)
            if parent_scope_id:
                parent_scope = _bus.scope_get(conn, parent_scope_id) or {}
                new_holder = str(parent_scope.get("owner_session") or "owner")
                dest_scope = str(parent_scope_id)
                aud = "coordinator" if parent_scope.get("parent_scope_id") else "primary"
            else:
                new_holder = str(scope.get("owner_session") or "owner")
                dest_scope = scope_id
                aud = "primary"
            esc_obj["holder"] = new_holder
            esc_obj["audience"] = aud
            esc_obj["escalated_up_ts"] = time.time()
            esc_mid = int(esc_obj.get("message_id") or esc_obj.get("msg_id") or 0)
            res_by = _canonical_session(conn, scope_id, session_id) or session_id or "escalated_up"
            step_holder = str(step.get("child_session") or esc_obj.get("asked_by") or "")

            def _up_db() -> None:
                conn.execute(
                    "UPDATE steps SET escalation_json = ? WHERE scope_id = ? AND step_id = ?",
                    (json.dumps(esc_obj), scope_id, step_id),
                )
                now_up = time.time()
                if esc_mid:
                    conn.execute(
                        "UPDATE messages SET resolved_ts = COALESCE(resolved_ts, ?), resolved_by = COALESCE(NULLIF(resolved_by, ''), ?) "
                        "WHERE scope_id = ? AND id = ? AND kind = 'need_decision' AND resolved_ts IS NULL AND lower(audience) != 'human'",
                        (now_up, res_by, scope_id, esc_mid),
                    )
                elif step_holder:
                    conn.execute(
                        "UPDATE messages SET resolved_ts = COALESCE(resolved_ts, ?), resolved_by = COALESCE(NULLIF(resolved_by, ''), ?) "
                        "WHERE scope_id = ? AND kind = 'need_decision' AND sender_session = ? "
                        "AND resolved_ts IS NULL AND lower(audience) != 'human'",
                        (now_up, res_by, scope_id, step_holder),
                    )

            _driver._db_write(conn, _up_db)
            msg_body = f"[escalated from {scope_id} step={step_id}] {esc_obj.get('question', '')}"[:2000]
            msg_ref = _bus.post_msg(
                conn,
                dest_scope,
                sender_session=session_id or "lead",
                sender_name=_caller_name(conn, scope_id, session_id),
                kind="need_decision",
                body=msg_body,
                to_session=None if new_holder == "owner" else new_holder,
                audience=aud,
            )
            msg_id, bseq = _driver._unpack_msg_ref(msg_ref)
            ctx = kwargs.get("ctx") or get_ctx()
            if new_holder and new_holder != "owner":
                _driver.notify_owner_or_wake(
                    conn,
                    root_id,
                    dest_scope,
                    new_holder,
                    msg_body,
                    ctx=ctx,
                    audience=aud,
                    ticket=msg_id,
                    board_seq=bseq,
                    step_id=step_id,
                    by_session=session_id,
                )
            return _ok(scope_id=scope_id, target_scope=dest_scope, step_id=step_id, holder=new_holder, message_id=msg_id)

        if action == "resolve":
            answer = _text(args.get("answer"), "answer", limit=8000).strip()
            msg_seq = _int(args.get("message_id") or args.get("seq"), 0, low=0)
            if not answer:
                return _fail("answer is required for action='resolve'")
            ctx = kwargs.get("ctx") or get_ctx()
            root_id = str(scope.get("root_swarm_id") or scope_id)
            if step_id:
                step_before = _driver._step_fetch(conn, scope_id, step_id) or {}
                esc_before = _driver._json_loads(step_before.get("escalation_json"), {})
                res = _bus.escalation_resolve(conn, scope_id, step_id, session_id or "owner", answer)
                if isinstance(res, dict) and res.get("ok") is False:
                    return json.dumps({**res, "scope_id": scope_id, "step_id": step_id})
                blocked_sid = str(esc_before.get("asked_by") or step_before.get("child_session") or "")
                if blocked_sid and blocked_sid != session_id:
                    _driver.wake_teammate(
                        root_id,
                        scope_id,
                        blocked_sid,
                        f"Decision resolved: {answer}",
                        ctx=ctx,
                        conn=conn,
                        by_session=session_id or "coordinator",
                        reason="escalation_resolved",
                        step_id=step_id,
                        bypass_breaker=True,
                    )
                _driver.signal_board_event()
                return _ok(scope_id=scope_id, step_id=step_id, resolved=True, result=res)
            if msg_seq and hasattr(_bus, "escalation_resolve_msg"):
                return _resolve_escalation_msg_impl(
                    conn,
                    scope,
                    scope_id,
                    session_id,
                    msg_seq,
                    answer,
                    ctx=ctx,
                )
            return _fail("step_id (or message_id) and answer are required for action='resolve'")

        return _fail("action must be one of: open, resolve, up, list")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_escalate failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def hive_inbox(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        channel = _text(args.get("channel"), "channel").strip() or "main"
        thread_id = _text(args.get("thread_id"), "thread_id", limit=128).strip()
        pinned_only = bool(_parse_bool(args.get("pinned_only"), False))
        limit = _int(args.get("limit"), 40, low=1, high=200)
        raw_since = args.get("since_seq")
        since_seq = _int(raw_since, 0, low=0) if raw_since is not None else None
        raw_before = args.get("before_seq")
        before_seq = _int(raw_before, 0, low=0) if raw_before is not None else None
        kinds_filter = [k.strip().lower() for k in _str_list(args.get("kinds")) if k.strip()]
        from_member = _text(args.get("from_member"), "from_member", limit=128).strip().lstrip("@")
        max_chars = _int(args.get("max_chars"), 16000, low=200, high=200000)
        compact = bool(_parse_bool(args.get("compact"), False))
        advance_parsed = _parse_bool(args.get("advance"), True)
        advance = True if advance_parsed is None else bool(advance_parsed)

        inbox_kwargs: dict[str, Any] = {
            "since_seq": since_seq,
            "channel": channel,
            "limit": limit,
            "advance": advance,
        }
        inbox_params = inspect.signature(_bus.inbox_bounded).parameters
        supports_thread = "thread_id" in inbox_params
        supports_pinned = "pinned_only" in inbox_params
        supports_kinds = "kinds" in inbox_params
        supports_from = "from_member" in inbox_params
        supports_before = "before_seq" in inbox_params
        supports_max_chars = "max_chars" in inbox_params
        supports_compact = "compact" in inbox_params
        if supports_thread and thread_id:
            inbox_kwargs["thread_id"] = thread_id
        if supports_pinned and pinned_only:
            inbox_kwargs["pinned_only"] = True
        if supports_kinds and kinds_filter:
            inbox_kwargs["kinds"] = kinds_filter
        if supports_from and from_member:
            inbox_kwargs["from_member"] = from_member
        if supports_before and before_seq is not None and before_seq > 0:
            inbox_kwargs["before_seq"] = before_seq
        if supports_max_chars:
            inbox_kwargs["max_chars"] = max_chars
        if supports_compact and compact:
            inbox_kwargs["compact"] = True

        res = _bus.inbox_bounded(
            conn,
            scope_id,
            session_id or "owner",
            **inbox_kwargs,
        )
        if isinstance(res, dict):
            msgs = res.get("messages")
            truncated_by_budget = bool(res.get("has_more"))
            if isinstance(msgs, list):
                if thread_id and not supports_thread:
                    msgs = [m for m in msgs if isinstance(m, dict) and str(m.get("thread_id") or "") == thread_id]
                if pinned_only and not supports_pinned:
                    msgs = [m for m in msgs if isinstance(m, dict) and bool(m.get("pinned"))]
                if kinds_filter and not supports_kinds:
                    k_set = set(kinds_filter)
                    msgs = [m for m in msgs if isinstance(m, dict) and str(m.get("kind") or "").strip().lower() in k_set]
                if from_member and not supports_from:
                    fm_low = from_member.lower()
                    msgs = [
                        m for m in msgs
                        if isinstance(m, dict)
                        and fm_low in {
                            str(m.get("sender_name") or "").strip().lstrip("@").lower(),
                            str(m.get("from") or "").strip().lstrip("@").lower(),
                            str(m.get("sender_session") or "").strip().lower(),
                        }
                    ]
                if before_seq is not None and before_seq > 0 and not supports_before:
                    msgs = [
                        m for m in msgs
                        if isinstance(m, dict)
                        and int(m.get("board_seq") or m.get("seq") or m.get("id") or 0) < before_seq
                    ]
                norm_msgs: list[dict[str, Any]] = []
                char_budget = 0
                for m in msgs:
                    if not isinstance(m, dict):
                        continue
                    m.pop("attachments_json", None)
                    if not m.get("board_seq") and m.get("id"):
                        m["board_seq"] = _driver._board_seq_for(conn, int(m["id"]))
                    m["seq"] = m.get("board_seq") or m.get("id")
                    atts = m.get("attachments")
                    if isinstance(atts, list):
                        for att in atts:
                            if isinstance(att, dict) and not att.get("hint"):
                                att["hint"] = _attachment_inspect_hint(str(att.get("kind") or "file"))
                    body_txt = str(m.get("body") or "")
                    if compact:
                        if not m.get("preview") and body_txt:
                            m["preview"] = _driver._clip(body_txt, 320)
                        if m.get("preview") or m.get("attachments") or m.get("artifact_id"):
                            m.pop("body", None)
                        est_len = len(str(m.get("preview") or "")) + 80
                    else:
                        est_len = len(body_txt) + 80
                    if norm_msgs and (char_budget + est_len) > max_chars:
                        truncated_by_budget = True
                        break
                    char_budget += est_len
                    norm_msgs.append(m)
                res["messages"] = norm_msgs
                if norm_msgs:
                    seqs = [int(m.get("seq") or 0) for m in norm_msgs if int(m.get("seq") or 0) > 0]
                    if seqs:
                        res.setdefault("next_since_seq", max(seqs))
            if truncated_by_budget:
                res["has_more"] = True
            else:
                res.setdefault("has_more", False)
            sc = _bus.scope_get(conn, scope_id) or {}
            root_id = str(sc.get("root_swarm_id") or scope_id)
            bhead = _driver._root_board_head(conn, root_id, scope_id, int(res.get("head_seq") or 0))
            if bhead:
                res["head_seq"] = bhead
            res.pop("board_head_seq", None)
            return json.dumps({"ok": True, **res, "scope_id": scope_id})
        return _ok(scope_id=scope_id, messages=res)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_inbox failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def _retired_mention_match(conn: Any, scope_id: str, body: str) -> str | None:
    rows = conn.execute(
        "SELECT role_name FROM roster WHERE scope_id = ? AND state = 'retired'",
        (scope_id,),
    ).fetchall()
    retired = {str(r["role_name"] or "").strip().lower() for r in rows if r["role_name"]}
    if not retired:
        return None
    for i, ch in enumerate(body or ""):
        if ch != "@" or (i and (body[i - 1].isalnum() or body[i - 1] in "_-")):
            continue
        rest = body[i + 1 :]
        if rest.startswith("#"):
            continue
        tok = ""
        for nxt in rest:
            if nxt.isalnum() or nxt in "_-":
                tok += nxt
            else:
                break
        if tok.lower() in retired:
            return tok
    return None


_DECORATOR_TOKENS = frozenset(
    {
        "dataclass",
        "property",
        "staticmethod",
        "classmethod",
        "pytest",
        "override",
        "functools",
        "abstractmethod",
        "validator",
    }
)
_LEADING_AT_RE = re.compile(r"^\s*@([A-Za-z][A-Za-z0-9_-]*)(?=[\s,:!?.]|$)")


def _leading_unknown_mention(body: str, names: dict[str, str]) -> str | None:
    m = _LEADING_AT_RE.match(body or "")
    if not m:
        return None
    tok = m.group(1)
    low = tok.lower()
    if low in _DECORATOR_TOKENS or low == "all" or low in names:
        return None
    return tok


def hive_post(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        explicit_to = _text(
            args.get("to") if args.get("to") is not None else (args.get("recipient") or args.get("target")),
            "to",
        ).strip()
        raw_body = args.get("message")
        if raw_body is None:
            raw_body = args.get("body")
        if raw_body is None:
            raw_body = args.get("text")
        if raw_body is None:
            raw_body = args.get("content")
        pre_body = _text(raw_body, "message", limit=4000).strip()
        if not scope_id and session_id:
            cand_sid = _resolve_reopenable_root_scope_id(conn, session_id)
            if cand_sid and _targets_coordinator_or_all(conn, cand_sid, explicit_to, pre_body):
                scope_id = cand_sid
        if not scope_id:
            return _fail("no active scope for this session", next="Start a swarm with hive_spawn or reply directly.")
        scope = _bus.scope_get(conn, scope_id) or {}
        if not scope:
            return _fail(f"scope {scope_id!r} not found")
        ctx = kwargs.get("ctx") or get_ctx()
        auto_reopened = False
        reopened_coord_sess = ""
        if scope.get("state") == "closed" or scope.get("closed_ts"):
            canon_pre = _canonical_session(conn, scope_id, session_id) if session_id else ""
            scope_own = str(scope.get("owner_session") or "")
            is_root_own = bool(
                not scope.get("parent_scope_id")
                and str(scope.get("closed_by") or "").strip().lower() != "cancelled"
                and session_id
                and scope_own
                and canon_pre == scope_own
            )
            if is_root_own and _targets_coordinator_or_all(conn, scope_id, explicit_to, pre_body):
                rres = _reopen_scope_runtime(
                    conn,
                    scope,
                    scope_id,
                    caller_session=canon_pre or session_id,
                    reason=pre_body[:240],
                    ctx=ctx,
                )
                if not (isinstance(rres, dict) and rres.get("ok")):
                    return _fail("swarm is already closed")
                scope = _bus.scope_get(conn, scope_id) or scope
                auto_reopened = True
                reopened_coord_sess = str(rres.get("coordinator_session") or "").strip()
            else:
                return _fail("swarm is already closed")
        root_id = str(scope.get("root_swarm_id") or scope_id)
        root_scope = _bus.scope_get(conn, root_id) if root_id != scope_id else scope
        root_owner = str((root_scope or scope).get("owner_session") or "")
        supports_spill = hasattr(_bus, "blob_store_bytes") and "attachments" in inspect.signature(_bus.post_msg).parameters
        max_body = int(getattr(_bus, "MAX_BODY", 64000) or 64000)
        msg_cap = 262144 if supports_spill else max_body
        body = _text(raw_body, "message", limit=msg_cap).strip()
        if not body:
            return _fail("message is required", next="Pass message text to post on the board.")
        resolves_ref = _int(args.get("resolves"), 0, low=0)
        is_decision = (bool(_parse_bool(args.get("decision"), False)) or explicit_to.lower() == "human") and not bool(resolves_ref)
        grant_paths = _str_list(args.get("grant_paths"))
        thread_id = _text(args.get("thread_id"), "thread_id", limit=128).strip()
        reply_to = _int(args.get("reply_to"), 0, low=0)
        urgency = _text(args.get("urgency"), "urgency", limit=32).strip().lower() or "normal"
        if urgency not in ("low", "normal", "high", "urgent", "blocking"):
            return _fail("urgency must be 'normal', 'high', or 'blocking'")
        if urgency == "blocking" and "blocking" not in set(getattr(_bus, "URGENCIES", ("low", "normal", "high", "urgent"))):
            urgency = "urgent"
        pin = bool(_parse_bool(args.get("pin"), False))
        if grant_paths and (is_decision or resolves_ref):
            return _fail("grant_paths cannot be combined with decision or resolves")

        ctx = kwargs.get("ctx") or get_ctx()
        if resolves_ref and hasattr(_bus, "escalation_resolve_msg"):
            return _resolve_escalation_msg_impl(
                conn,
                scope,
                scope_id,
                session_id,
                resolves_ref,
                body,
                ctx=ctx,
            )

        canon_sender = _canonical_session(conn, scope_id, session_id)
        caller_step = _active_step_for_session(conn, scope_id, session_id)
        caller_step_id = int((caller_step or {}).get("step_id") or 0)
        caller_attempt = max(1, int((caller_step or {}).get("attempt") or 1))
        stored_atts = _ingest_attachments(
            conn,
            scope,
            scope_id,
            args.get("attachments"),
            producer_session=canon_sender or session_id or "owner",
            step_id=caller_step_id,
            attempt=caller_attempt,
            ctx=ctx,
        )

        if is_decision:
            return _open_decision_escalation_impl(
                conn,
                scope,
                scope_id,
                session_id,
                body,
                to_ref=explicit_to,
                step_id=caller_step_id,
                ctx=ctx,
            )

        raw_kind = _text(args.get("kind"), "kind").strip().lower()
        if not raw_kind:
            kind = "steer" if grant_paths else "info"
        elif raw_kind in ("info", "need_decision", "verdict", "steer"):
            kind = raw_kind
        else:
            kind = "info"
        channel = _text(args.get("channel"), "channel").strip().lower() or "main"
        sender_name = _caller_name(conn, scope_id, session_id)
        names = _roster_names_map(conn, scope_id, scope)

        self_sids = {s for s in (canon_sender, session_id) if s}
        targets: list[str | None] = []
        if explicit_to:
            explicit_clean = explicit_to.lstrip("@").strip()
            low = explicit_clean.lower()
            if low in ("all", "*", "broadcast"):
                targets = [None]
            elif low in names:
                targets = [names[low]]
            else:
                resolver = getattr(_bus, "resolve_member", None)
                hit = resolver(conn, scope_id, explicit_clean) if callable(resolver) else None
                if isinstance(hit, dict) and hit.get("child_session"):
                    if str(hit.get("state") or "").lower() == "retired":
                        hint = _retired_addressee_hint(conn, scope_id, explicit_clean)
                        return _fail(
                            f"addressee {explicit_to!r} is retired in scope {scope_id!r}. {hint}".strip()
                        )
                    targets = [str(hit["child_session"])]
                else:
                    matched = [
                        sid
                        for sid in names.values()
                        if sid in (explicit_to, explicit_clean) or sid.endswith(explicit_clean)
                    ]
                    if not matched:
                        return _fail(f"no live member matching {explicit_to!r} in scope {scope_id!r}")
                    targets = [matched[0]]
        else:
            mentioned_sessions, is_broadcast, mention_ch = _parse_mentions_compat(conn, scope_id, body, names)
            if mention_ch and channel == "main":
                channel = mention_ch
            if is_broadcast:
                targets = [None]
            elif mentioned_sessions:
                filtered_mentions = [s for s in mentioned_sessions if s not in self_sids]
                targets = filtered_mentions if filtered_mentions else [None]
            else:
                retired_tok = _retired_mention_match(conn, scope_id, body)
                if retired_tok:
                    hint = _retired_addressee_hint(conn, scope_id, retired_tok)
                    return _fail(
                        f"addressee @{retired_tok} is retired in scope {scope_id!r}. {hint}".strip()
                    )
                unknown_tok = _leading_unknown_mention(body, names)
                if unknown_tok:
                    live_refs = ", ".join(f"@{k}" for k in sorted(names)) or "(none)"
                    return _fail(
                        f"unknown addressee @{unknown_tok!r} in scope {scope_id!r}. "
                        f"Live addressees: {live_refs} (or @all)."
                    )
                targets = [None]

        if kind == "steer" and (len(targets) != 1 or targets[0] is None):
            return _fail("steering/grant_paths requires a single addressee (pass 'to' or @name)")

        canon_member = _bus.member_row(conn, scope_id, canon_sender) if canon_sender else None
        canon_role = str((canon_member or {}).get("role_profile") or "").strip().lower()
        is_authority_sender = bool(
            canon_sender
            and (
                canon_sender in {str(scope.get("owner_session") or ""), root_owner}
                or _driver.is_coordinator_role(canon_role)
            )
        )
        granted_paths: list[str] = []
        post_body = body
        if grant_paths:
            if not is_authority_sender:
                return _fail("only scope owner or coordinator may pass grant_paths")
            if kind != "steer":
                return _fail("grant_paths requires kind='steer'")
            concrete_targets = [t for t in targets if t and t not in self_sids]
            if len(concrete_targets) != 1:
                return _fail("grant_paths requires a single live teammate addressee (pass 'to' or single @name)")
            t_sess = concrete_targets[0]
            grant_fn = getattr(_bus, "grant_member_paths", None)
            if callable(grant_fn):
                gres = grant_fn(conn, scope_id, t_sess, grant_paths)
                if isinstance(gres, dict) and gres.get("ok") is False:
                    return json.dumps({**gres, "scope_id": scope_id})
                if isinstance(gres, dict) and gres.get("allowed_paths"):
                    granted_paths = list(gres["allowed_paths"])
                else:
                    granted_paths = list(grant_paths)
            else:
                mrow = _bus.member_row(conn, scope_id, t_sess) or {}
                prev_p = _driver._json_loads(mrow.get("allowed_paths_json"), [])
                merged_p = list(dict.fromkeys([*(str(x) for x in prev_p if x), *grant_paths]))
                _driver._db_write(
                    conn,
                    lambda ts=t_sess, mp=merged_p: conn.execute(
                        "UPDATE roster SET allowed_paths_json = ? WHERE scope_id = ? AND child_session = ?",
                        (json.dumps(mp), scope_id, ts),
                    ),
                )
                granted_paths = merged_p
            post_body = f"{body}\nGranted writable paths: {', '.join(grant_paths)}"
            if not supports_spill and max_body > 0:
                post_body = post_body[:max_body]

        if kind == "steer":
            _resolve_watchdog_pause_if_owner(conn, scope_id, scope, session_id)

        post_sig = inspect.signature(_bus.post_msg).parameters
        post_extra: dict[str, Any] = {}
        if stored_atts and "attachments" in post_sig:
            post_extra["attachments"] = stored_atts
        if reply_to and "reply_to" in post_sig:
            post_extra["reply_to"] = reply_to
        if thread_id and "thread_id" in post_sig:
            post_extra["thread_id"] = thread_id
        if urgency != "normal" and "urgency" in post_sig:
            post_extra["urgency"] = urgency
        if pin and "pin" in post_sig:
            post_extra["pin"] = True

        msg_refs = [
            _driver._unpack_msg_ref(
                _bus.post_msg(
                    conn,
                    scope_id,
                    sender_session=canon_sender or sender_name,
                    sender_name=sender_name,
                    kind=kind,
                    body=post_body,
                    to_session=target,
                    channel=channel,
                    **post_extra,
                )
            )
            for target in targets
        ]
        msg_ids = [m for m, _ in msg_refs]
        board_seqs = [b for _, b in msg_refs]
        if stored_atts and msg_ids:
            _record_attachments_message_link(conn, stored_atts, msg_ids[0])

        att_wake_suffix = ""
        if stored_atts:
            att_notes = [
                f"[{a.get('kind', 'file')}: {a.get('name', 'file')} ({a.get('path') or a.get('uri')}) — {a.get('hint', 'inspect with read_file')}]"
                for a in stored_atts
            ]
            att_wake_suffix = "\nAttachments: " + " ".join(att_notes)

        woke_names: list[str] = []
        woke_sessions: set[str] = set()
        session_labels = _driver._scope_session_labels(conn, scope_id, scope)
        # Concrete non-None addressees wake automatically; @all (None) and self never wake
        for target_sess, (mid, bseq) in zip(targets, msg_refs):
            if not target_sess or target_sess in self_sids:
                continue
            has_open_direct = False
            if not is_authority_sender and canon_sender:
                try:
                    row_nd = conn.execute(
                        "SELECT 1 FROM messages WHERE scope_id = ? AND kind = 'need_decision' "
                        "AND sender_session = ? AND to_session = ? "
                        "AND resolved_ts IS NULL AND lower(audience) != 'human' LIMIT 1",
                        (scope_id, target_sess, canon_sender),
                    ).fetchone()
                    has_open_direct = row_nd is not None
                except Exception as exc:
                    logger.debug("need_decision direct lookup skipped (%s): %s", scope_id, exc)
            if (is_authority_sender or has_open_direct) and hasattr(_bus, "escalation_resolve_for_session"):
                try:
                    _bus.escalation_resolve_for_session(conn, scope_id, target_sess, canon_sender)
                except Exception as exc:
                    logger.debug("escalation_resolve_for_session failed (%s / %s): %s", scope_id, target_sess, exc)
            if is_authority_sender:
                react_fn = getattr(_bus, "step_reactivate_blocked_for_member", None)
                if callable(react_fn):
                    with contextlib.suppress(Exception):
                        react_cnt = int(react_fn(conn, scope_id, target_sess) or 0)
                        if react_cnt > 0:
                            _resolve_watchdog_pause_if_owner(conn, scope_id, scope, session_id)
            wake_kw: dict[str, Any] = {}
            if auto_reopened and target_sess == reopened_coord_sess and "bypass_breaker" in inspect.signature(_driver.notify_owner_or_wake).parameters:
                wake_kw["bypass_breaker"] = True
            wres = _driver.notify_owner_or_wake(
                conn,
                root_id,
                scope_id,
                target_sess,
                f"From @{sender_name} (#{bseq}): {post_body}{att_wake_suffix}",
                ctx=ctx,
                ticket=mid,
                board_seq=bseq,
                by_session=canon_sender or sender_name,
                **wake_kw,
            )
            if wres.get("woke") or wres.get("steered") or wres.get("queued"):
                woke_sessions.add(target_sess)
                lbl = (session_labels.get(target_sess) or target_sess[-8:]).lstrip("@")
                handle = f"@{lbl}" if lbl else "@teammate"
                if handle not in woke_names:
                    woke_names.append(handle)
        if auto_reopened and reopened_coord_sess and reopened_coord_sess not in woke_sessions and reopened_coord_sess not in self_sids:
            mid0, bseq0 = msg_refs[0]
            wake_kw2: dict[str, Any] = {}
            if "bypass_breaker" in inspect.signature(_driver.notify_owner_or_wake).parameters:
                wake_kw2["bypass_breaker"] = True
            wres2 = _driver.notify_owner_or_wake(
                conn,
                root_id,
                scope_id,
                reopened_coord_sess,
                f"From @{sender_name} (#{bseq0}): {post_body}{att_wake_suffix}",
                ctx=ctx,
                ticket=mid0,
                board_seq=bseq0,
                by_session=canon_sender or sender_name,
                **wake_kw2,
            )
            if wres2.get("woke") or wres2.get("steered") or wres2.get("queued"):
                lbl2 = (session_labels.get(reopened_coord_sess) or reopened_coord_sess[-8:]).lstrip("@")
                handle2 = f"@{lbl2}" if lbl2 else "@coordinator"
                if handle2 not in woke_names:
                    woke_names.append(handle2)
        _driver.signal_board_event()
        return _ok(
            scope_id=scope_id,
            message_id=msg_ids[0],
            board_seq=board_seqs[0],
            channel=channel,
            woke=woke_names,
            **({"reopened": True} if auto_reopened else {}),
            **({"granted_paths": granted_paths} if granted_paths else {}),
            **({"attachments": stored_atts} if stored_atts else {}),
            **({"thread_id": thread_id} if thread_id else {}),
            **({"reply_to": reply_to} if reply_to else {}),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_post failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def hive_claim(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        action = _text(args.get("action"), "action").strip().lower()
        if action == "list":
            now = time.time()
            rows = conn.execute(
                "SELECT item, holder_session, lease_gen, expires_ts FROM claims "
                "WHERE scope_id = ? AND expires_ts > ? ORDER BY ts DESC LIMIT 50",
                (scope_id, now),
            ).fetchall()
            claims = [
                {
                    "item": r["item"],
                    "holder_session": r["holder_session"],
                    "lease_gen": r["lease_gen"],
                    "expires_in": max(0, int(r["expires_ts"] - now)),
                }
                for r in rows
            ]
            return _ok(scope_id=scope_id, claims=claims)

        item = _text(args.get("item"), "item").strip()
        if not item:
            return _fail(f"item is required for action={action!r}")
        holder = session_id or _caller_name(conn, scope_id, session_id)

        if action == "claim":
            ttl = _int(args.get("ttl"), 600, low=10, high=3600)
            res = _bus.claim_upsert(conn, scope_id, item, holder, ttl=ttl)
            if isinstance(res, dict):
                return json.dumps({**res, "scope_id": scope_id})
            return _ok(scope_id=scope_id, item=item, claimed=True)

        if action == "release":
            res = _bus.claim_release(conn, scope_id, item, holder)
            if isinstance(res, dict):
                return json.dumps({**res, "scope_id": scope_id})
            return _ok(scope_id=scope_id, item=item, released=True)

        return _fail("action must be one of: claim, release, list")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_claim failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def _current_session_key() -> str:
    try:
        from gateway.session_context import get_session_env

        val = str(get_session_env("HERMES_SESSION_KEY") or "").strip()
        if val:
            return val
    except Exception:
        pass
    return str(os.environ.get("HERMES_SESSION_KEY") or "").strip()


_DYNAMIC_ORCHESTRATION_GUIDANCE = (
    "Vision-Only Primary active: launch @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...) "
    "and stay strictly at user vision, steering @coordinator, and judging proof — leave coding, builds, tests, "
    "and browsers to the swarm (including on completion; push gaps back via hive_post(to='coordinator', ...), which reopens automatically). "
    "@coordinator may delegate Coordinator Helpers (lead nested sub-swarms via parent_scope_id, planner, secretary) on large builds. "
    "Roles are role= parameter values (not tool names); run one hive_spawn per tool call. "
    "Live hive_* schemas and runtime rules take precedence over older notes."
)


def _resolve_reopenable_root_scope_id(conn: Any, session_id: str) -> str | None:
    """Return latest non-cancelled closed root scope owned by session_id, if any."""
    sess = str(session_id or "").strip()
    if conn is None or not sess:
        return None
    try:
        row = conn.execute(
            "SELECT scope_id FROM scopes "
            "WHERE owner_session = ? AND parent_scope_id IS NULL "
            "AND state = 'closed' AND lower(COALESCE(closed_by, '')) != 'cancelled' "
            "ORDER BY COALESCE(closed_ts, created_ts) DESC LIMIT 1",
            (sess,),
        ).fetchone()
        return str(row["scope_id"]) if row and row["scope_id"] else None
    except Exception:
        return None


def _targets_coordinator_or_all(conn: Any, scope_id: str | None, explicit_to: str, body: str) -> bool:
    """Return True when post targets @coordinator, a scope coordinator/lead handle, or @all."""
    coord_names: set[str] = {"coordinator", "all", "*"}
    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            for r in conn.execute(
                "SELECT role_name FROM roster WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead')",
                (scope_id,),
            ).fetchall():
                rn = str(r["role_name"] or "").strip().lstrip("@").lower()
                if rn:
                    coord_names.add(rn)
    exp_clean = str(explicit_to or "").strip().lstrip("@").lower()
    if exp_clean:
        return exp_clean in coord_names
    for tok in re.findall(r"(?<![A-Za-z0-9._-])@([A-Za-z0-9][A-Za-z0-9_-]*)", str(body or "")):
        if tok.lower() in coord_names:
            return True
    return False


def _reopen_scope_runtime(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    *,
    caller_session: str,
    reason: str = "",
    ctx: Any = None,
) -> dict[str, Any]:
    """Reopen a closed root scope via bus.scope_reopen, clear runtime retire state, and emit desktop event."""
    reopen_fn = getattr(_bus, "scope_reopen", None)
    if not callable(reopen_fn):
        return {"ok": False, "error": "scope_reopen unavailable"}
    reopen_res = reopen_fn(conn, scope_id, reopened_by=caller_session, reason=reason)
    if not (isinstance(reopen_res, dict) and reopen_res.get("ok")):
        return reopen_res if isinstance(reopen_res, dict) else {"ok": False, "error": "unable to reopen scope"}
    coord_sess = str(reopen_res.get("coordinator_session") or "").strip()
    coord_name = str(reopen_res.get("coordinator_name") or "coordinator").strip() or "coordinator"
    root_id = str(reopen_res.get("root_swarm_id") or scope.get("root_swarm_id") or scope_id)
    if coord_sess and hasattr(_driver, "clear_intentional_cancel"):
        with contextlib.suppress(Exception):
            _driver.clear_intentional_cancel(coord_sess, scope_id=scope_id)
    _driver.remember_scope_owner(root_id)
    if ctx is not None:
        _ensure_watchdog_started(ctx)
    reopen_owner = _partition_owner_for_scope(conn, scope) or str(scope.get("owner_session") or "")
    with contextlib.suppress(Exception):
        _driver._publish_lifecycle_event(
            "lifecycle.scope_reopened",
            root_id,
            scope_id,
            caller_session or "owner",
            {"state": "open", "event": "scope_reopened", "reason": str(reason or "")[:240], "coordinator": coord_name},
            root_owner_session=reopen_owner,
        )
    _driver.signal_board_event()
    return reopen_res


def _check_scope_id_lineage_conflict(
    explicit_scope_id: str,
    *,
    expected_root_owner: str,
    expected_root_swarm_id: str = "",
) -> str | None:
    """Return a conflict error if explicit_scope_id is already owned by a different root session."""
    sc_id = str(explicit_scope_id or "").strip()
    if not sc_id:
        return None
    lineage_fn = getattr(_bus, "lineage_resolve", None)
    if not callable(lineage_fn):
        return None
    _, ov_cur = _is_explicit_db_override()
    lin = lineage_fn(scope_id=sc_id, base_db_path=ov_cur)
    if not isinstance(lin, dict):
        return None
    lin_owner = str(lin.get("root_owner_session") or "").strip()
    lin_root = str(lin.get("root_swarm_id") or "").strip()
    if lin_owner and expected_root_owner and lin_owner != expected_root_owner:
        return f"Scope ID {sc_id!r} already belongs to another session."
    if expected_root_swarm_id and lin_root and lin_root != expected_root_swarm_id:
        return f"Scope ID {sc_id!r} already belongs to another session."
    return None


def _open_scope_impl(
    conn: Any,
    args: dict[str, Any],
    *,
    session_id: str = "",
    ctx: Any = None,
    auto_reuse_existing: bool = False,
) -> dict[str, Any]:
    """Open a coordination scope cleanly (shared between hive_scope(open) and hive_spawn auto-open)."""
    sess = str(session_id or "").strip()
    if not sess:
        raise ValueError("Not authorized to access the requested scope.")
    tier = (_text(args.get("tier"), "tier").strip().upper() or "B")
    if tier not in ("A", "B", "C"):
        raise ValueError("tier must be A, B, or C")
    parent_scope_id = _text(args.get("parent_scope_id"), "parent_scope_id").strip() or None
    explicit_scope_id = _text(args.get("scope_id"), "scope_id").strip()
    if parent_scope_id:
        if not _is_session_authorized_for_scope(conn, parent_scope_id, sess):
            raise ValueError("Not authorized to access the requested scope.")
        parent_scope = _bus.scope_get(conn, parent_scope_id)
        if not parent_scope:
            raise ValueError("Not authorized to access the requested scope.")
        root_swarm_id = str(parent_scope.get("root_swarm_id") or parent_scope_id)
        canon_par = _canonical_session(conn, parent_scope_id, sess)
        par_member = _bus.member_row(conn, parent_scope_id, canon_par) if canon_par else None
        if (
            par_member is None
            and parent_scope.get("parent_scope_id")
            and canon_par
            and canon_par == str(parent_scope.get("owner_session") or "")
        ):
            par_member = _bus.roster_find_in_tree(conn, root_swarm_id, canon_par)
        par_state = str((par_member or {}).get("state") or "").strip().lower()
        par_role = str((par_member or {}).get("role_profile") or "").strip().lower()
        if par_member is None or par_state == "retired" or not _driver.is_coordinator_role(par_role):
            raise ValueError("Only @coordinator or @lead may open nested sub-swarms.")
        parent_root_owner = _partition_owner_for_scope(conn, parent_scope) or str(parent_scope.get("owner_session") or "")
        if explicit_scope_id:
            conflict = _check_scope_id_lineage_conflict(
                explicit_scope_id,
                expected_root_owner=parent_root_owner or sess,
                expected_root_swarm_id=root_swarm_id,
            )
            if conflict:
                raise ValueError(conflict)
    else:
        pkg = _plugin_module()
        gate_fn = getattr(pkg, "is_swarm_opt_in_allowed", None) if pkg is not None else None
        if callable(gate_fn):
            allowed, gate_reason = gate_fn(sess, args)
            if not allowed:
                raise ValueError(
                    gate_reason
                    or "Swarm launch blocked: user did not invoke /swarm or explicitly request a swarm."
                )
        if explicit_scope_id:
            conflict = _check_scope_id_lineage_conflict(explicit_scope_id, expected_root_owner=sess)
            if conflict:
                raise ValueError(conflict)
        root_swarm_id = explicit_scope_id or f"sw-{uuid.uuid4().hex[:10]}"

    vision_anchor = {
        "goal": _text(args.get("goal"), "goal", limit=65536).strip(),
        "constraints": _text(args.get("constraints"), "constraints", limit=65536).strip(),
        "acceptance": _text(args.get("acceptance"), "acceptance", limit=65536).strip(),
    }
    max_members = _int(args.get("max_members"), 0, low=0)
    tree_cap = _int(args.get("tree_cap"), 0, low=0)
    record_globs = _str_list(args.get("record_globs"))
    parent_step_id = _int(args.get("parent_step_id"), 0, low=0) or None
    workstream = _text(args.get("workstream"), "workstream", limit=80).strip()
    owner_ref = _text(args.get("owner"), "owner", limit=120).strip()
    # Root opens ALWAYS bind owner_session to the caller so foreign owner= values cannot hijack lineage.
    owner_session = sess
    if owner_ref and parent_scope_id:
        m_own = _bus.resolve_member(conn, parent_scope_id, owner_ref)
        owner_session = str((m_own or {}).get("child_session") or owner_ref)

    explicit_domain = _text(args.get("domain"), "domain", limit=32).strip().lower() or "auto"
    eff_domain = _infer_domain_profile(
        vision_anchor["goal"], vision_anchor["constraints"], vision_anchor["acceptance"], explicit_domain, ctx
    )
    loop_spec: dict[str, Any] = {"tier": tier, "domain_profile": eff_domain}
    if workstream:
        loop_spec["workstream"] = workstream
    if tree_cap > 0:
        loop_spec["tree_cap"] = tree_cap
    if record_globs:
        loop_spec["record_globs"] = record_globs
    if not parent_scope_id:
        loop_spec["opt_in"] = True
    route_key = _current_session_key()
    if route_key:
        loop_spec["owner_route_key"] = route_key
    raw_open_paths: list[str] = []
    with contextlib.suppress(Exception):
        raw_open_paths = _str_list(args.get("paths") if args.get("paths") is not None else args.get("allowed_paths"))
    inferred_root = _extract_explicit_workspace_root(
        args,
        texts=(
            vision_anchor["goal"],
            _text(args.get("brief"), "brief", limit=65536).strip(),
            _text(args.get("objective"), "objective", limit=65536).strip(),
            vision_anchor["constraints"],
            vision_anchor["acceptance"],
        ),
        paths=raw_open_paths,
    )
    if not inferred_root and parent_scope_id:
        p_lp = _driver._json_loads((locals().get("parent_scope") or {}).get("loop_spec_json"), {})
        if isinstance(p_lp, dict):
            for wk in ("project_root", "cwd", *_WS_ROOT_KEYS):
                val = str(p_lp.get(wk) or "").strip()
                if val and val not in ("/", "\\"):
                    inferred_root = val
                    break
    if inferred_root:
        loop_spec.setdefault("project_root", inferred_root)
        loop_spec.setdefault("cwd", inferred_root)

    open_kwargs: dict[str, Any] = {
        "root_swarm_id": root_swarm_id,
        "parent_scope_id": parent_scope_id,
        "parent_step_id": parent_step_id,
        "owner_session": owner_session,
        "tier": tier,
        "vision_anchor": vision_anchor,
        "plan_json": {},
        "loop_spec": loop_spec,
        "max_members": max_members,
    }
    explicit_scope_id = _text(args.get("scope_id"), "scope_id").strip()
    if explicit_scope_id:
        existing_sc = _bus.scope_get(conn, explicit_scope_id)
        if existing_sc is not None and not _is_session_authorized_for_scope(conn, explicit_scope_id, sess):
            raise ValueError("Not authorized to access the requested scope.")
    sig = inspect.signature(_bus.scope_open)
    if explicit_scope_id and "scope_id" in sig.parameters:
        open_kwargs["scope_id"] = explicit_scope_id
    if "domain_profile" in sig.parameters:
        open_kwargs["domain_profile"] = eff_domain
    if "tree_cap" in sig.parameters and tree_cap > 0:
        open_kwargs["tree_cap"] = tree_cap

    req_pack_id = _text(args.get("domain_pack"), "domain_pack", limit=64).strip()
    detected_pack: dict[str, Any] = {}
    if _domain_packs is not None:
        if req_pack_id and callable(getattr(_domain_packs, "get_domain_pack", None)):
            detected_pack = dict(_domain_packs.get_domain_pack(req_pack_id) or {})
        if not detected_pack and callable(getattr(_domain_packs, "auto_detect_domain_pack", None)):
            detected_pack = dict(
                _domain_packs.auto_detect_domain_pack(
                    vision_anchor.get("goal", ""),
                    domain_hint=(req_pack_id or eff_domain or None),
                )
                or {}
            )
    resolved_pack_id = req_pack_id or str(detected_pack.get("id") or detected_pack.get("pack_id") or "").strip()
    raw_oracle = args.get("oracle_manifest")
    if isinstance(raw_oracle, dict):
        oracle_manifest_obj = raw_oracle
    elif isinstance(detected_pack.get("oracle_manifest"), dict):
        oracle_manifest_obj = dict(detected_pack["oracle_manifest"])
    else:
        oracle_manifest_obj = {}

    if auto_reuse_existing and not parent_scope_id and not explicit_scope_id and owner_session:
        with _session_open_lock(owner_session):
            get_or_open = getattr(_bus, "scope_get_or_open_root", None)
            if callable(get_or_open):
                g_sig = inspect.signature(get_or_open)
                filtered_kw = {k: v for k, v in open_kwargs.items() if k in g_sig.parameters}
                raw_res = get_or_open(conn, **filtered_kw)
                if isinstance(raw_res, tuple):
                    scope_row_d, created_root = raw_res
                    scope = dict(scope_row_d or {})
                    if not created_root:
                        scope["reused_existing"] = True
                else:
                    scope = raw_res if isinstance(raw_res, dict) else {"scope": raw_res}
            else:
                existing = conn.execute(
                    "SELECT * FROM scopes WHERE owner_session = ? AND parent_scope_id IS NULL "
                    "AND state = 'open' AND closed_ts IS NULL ORDER BY created_ts DESC LIMIT 1",
                    (owner_session,),
                ).fetchone()
                if existing is not None:
                    scope = dict(existing)
                    scope["reused_existing"] = True
                else:
                    scope = _bus.scope_open(conn, **open_kwargs)
    else:
        scope = _bus.scope_open(conn, **open_kwargs)
    actual_sid = str((scope or {}).get("scope_id") or "")
    if actual_sid and (resolved_pack_id or oracle_manifest_obj):
        with contextlib.suppress(Exception):
            sc_cols = {r[1] for r in conn.execute("PRAGMA table_info(scopes)").fetchall()}
            updates_sc: list[str] = []
            params_sc: list[Any] = []
            if resolved_pack_id and "domain_pack" in sc_cols and not (scope or {}).get("domain_pack"):
                updates_sc.append("domain_pack = ?")
                params_sc.append(resolved_pack_id)
                if isinstance(scope, dict):
                    scope["domain_pack"] = resolved_pack_id
            if oracle_manifest_obj and "oracle_manifest_json" in sc_cols:
                updates_sc.append("oracle_manifest_json = ?")
                params_sc.append(json.dumps(oracle_manifest_obj))
                if isinstance(scope, dict):
                    scope["oracle_manifest_json"] = json.dumps(oracle_manifest_obj)
            if updates_sc:
                params_sc.append(actual_sid)
                _driver._db_write(
                    conn,
                    lambda: conn.execute(
                        f"UPDATE scopes SET {', '.join(updates_sc)} WHERE scope_id = ?",
                        tuple(params_sc),
                    ),
                )
    actual_root = str((scope or {}).get("root_swarm_id") or (scope or {}).get("scope_id") or root_swarm_id)
    _driver.remember_scope_owner(actual_root)
    if ctx is not None:
        _ensure_watchdog_started(ctx)
    return scope if isinstance(scope, dict) else {"scope": scope}


def _all_steps_done_and_verified(conn: Any, scope_id: str) -> bool:
    """True when no open/failed/blocked steps remain and every done writer step has valid exit=0 evidence or PASS verdict."""
    rows = conn.execute(
        "SELECT step_id, status, role_profile, requires_verdict FROM steps WHERE scope_id = ?",
        (scope_id,),
    ).fetchall()
    if not rows:
        return False
    done_rows = []
    for r in rows:
        st = str(r["status"] or "").lower()
        if st in ("pending", "active", "waiting", "failed", "blocked"):
            return False
        if st == "done":
            done_rows.append(dict(r))
    if not done_rows:
        return False
    for dr in done_rows:
        sid = int(dr["step_id"])
        rp = str(dr.get("role_profile") or "").strip().lower()
        prof = _driver.resolve_role_profile(rp)
        if _driver.is_coordinator_role(rp) or prof.can_judge or not prof.allow_write:
            continue
        has_pass = False
        for vrow in conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'verdict' ORDER BY id DESC LIMIT 10",
            (scope_id, sid),
        ).fetchall():
            if "PASS" in str(_driver._json_loads(vrow["meta_json"], {}).get("verdict") or "").upper():
                has_pass = True
                break
        if has_pass:
            continue
        has_ev = False
        for erow in conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'evidence' ORDER BY id DESC LIMIT 10",
            (scope_id, sid),
        ).fetchall():
            meta = _driver._json_loads(erow["meta_json"], {})
            if meta.get("valid") is not False and int(meta.get("returncode", -1)) == 0:
                has_ev = True
                break
        if int(dr.get("requires_verdict") or 0) == 1:
            return False
        if not has_ev and prof.requires_evidence_by_default:
            # If the step has a delta artifact without evidence, fail closed unless evidence exists
            has_delta = (
                conn.execute(
                    "SELECT 1 FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'delta' LIMIT 1",
                    (scope_id, sid),
                ).fetchone()
                is not None
            )
            if has_delta:
                return False
    return True


def _settled_non_coord_targets(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Return (retirable_names, skipped_info) for non-coordinator settled teammates in scope_id."""
    scope_own = str((scope_row or {}).get("owner_session") or "")
    steps = _driver._steps_in_scope(conn, scope_id)
    by_sess: dict[str, list[dict[str, Any]]] = {}
    by_lane: dict[str, list[dict[str, Any]]] = {}
    for st in steps:
        cs = str(st.get("child_session") or "").strip()
        lk = str(st.get("lane_key") or st.get("name") or "").strip().lower()
        if cs:
            by_sess.setdefault(cs, []).append(st)
        if lk:
            by_lane.setdefault(lk, []).append(st)
    ready_names: list[str] = []
    skipped: list[dict[str, Any]] = []
    terminal_sts = {"done", "skipped", "cancelled"}
    for r in _bus.roster_list(conn, scope_id):
        cs = str(r.get("child_session") or "").strip()
        rname = str(r.get("role_name") or "").strip()
        rprof = str(r.get("role_profile") or "").strip().lower()
        rstate = str(r.get("state") or "").strip().lower()
        if not cs or rstate == "retired":
            continue
        if cs == scope_own or _driver.is_coordinator_role(rprof):
            continue
        if rstate in ("active", "spawning"):
            skipped.append({"target": rname or cs, "reason": f"member is {rstate}"})
            continue
        owned = by_sess.get(cs) or (by_lane.get(rname.lower(), []) if rname else [])
        if not owned:
            continue
        open_owned = [st for st in owned if str(st.get("status") or "").lower() not in terminal_sts]
        if open_owned:
            skipped.append({"target": rname or cs, "reason": "has non-terminal steps"})
            continue
        ready_names.append(rname or cs)
    return ready_names, skipped


def _has_dag_cycle(conn: Any, scope_id: str, target_step_id: int, new_dep_ids: list[int]) -> bool:
    """Return True if assigning `new_dep_ids` as prerequisites of `target_step_id` introduces a DAG cycle."""
    if not new_dep_ids or target_step_id <= 0 or conn is None or not scope_id:
        return False
    clean_deps = [int(d) for d in new_dep_ids if int(d or 0) > 0]
    if target_step_id in clean_deps:
        return True
    adj: dict[int, list[int]] = {}
    with contextlib.suppress(Exception):
        for r in conn.execute("SELECT step_id, depends_on_json FROM steps WHERE scope_id = ?", (scope_id,)).fetchall():
            sid_i = int(r["step_id"] or 0)
            expr = _driver._load_depends_on_expr(r["depends_on_json"])
            adj[sid_i] = list(_driver._dep_step_ids(expr))
    seen: set[int] = set()
    stack = list(clean_deps)
    while stack:
        cur = stack.pop()
        if cur == target_step_id:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        for nxt in adj.get(cur, ()):
            if nxt not in seen:
                stack.append(nxt)
    return False


def generate_morning_digest(store: Any, campaign_id: str, *, conn: Any = None, ctx: Any = None) -> dict[str, Any]:
    """Compile a concise morning_digest.md artifact and post a display card via ctx.post_card when available."""
    c = conn or getattr(store, "conn", None) or (store if hasattr(store, "execute") else None)
    close_c = False
    if c is None and isinstance(store, (str, Path)):
        c = _bus.connect(str(store))
        close_c = True
    if c is None:
        return {"ok": False, "error": "no store connection for morning digest"}
    try:
        camp_get = getattr(_bus, "campaign_get", None)
        camp = camp_get(c, campaign_id) if callable(camp_get) else None
        if not isinstance(camp, dict):
            return {"ok": False, "error": f"campaign {campaign_id!r} not found"}
        scope_id = str(camp.get("scope_id") or camp.get("root_swarm_id") or "").strip()
        cap_fn = getattr(_bus, "build_epoch_capsule", None)
        capsule = cap_fn(c, campaign_id) if callable(cap_fn) else ""
        bl_fn = getattr(_bus, "backlog_list", None)
        backlog = bl_fn(c, campaign_id) if callable(bl_fn) else []
        bl_done = sum(1 for b in (backlog or []) if isinstance(b, dict) and str(b.get("status") or "").lower() == "done")
        bl_open = sum(1 for b in (backlog or []) if isinstance(b, dict) and str(b.get("status") or "").lower() in ("pending", "active", "open"))
        md_lines = [
            f"# Morning Executive Brief — {camp.get('goal') or campaign_id}",
            f"- **Campaign:** `{campaign_id}` | **Mode:** `{camp.get('mode', 'bounded')}` | **State:** `{camp.get('state', 'open')}`",
            f"- **Epochs:** {int(camp.get('current_epoch') or 0)} / {int(camp.get('max_epochs') or 1)} | **Backlog:** {bl_done} done, {bl_open} open",
        ]
        if capsule:
            md_lines.extend(["", "## Institutional Memory Capsule", str(capsule)[:4000]])
        digest_md = "\n".join(md_lines)
        art_id = 0
        if scope_id:
            with contextlib.suppress(Exception):
                art = _bus.artifact_add(
                    c,
                    scope_id,
                    str(camp.get("owner_session") or "coordinator"),
                    "morning_digest.md",
                    type_value="report",
                    body=digest_md,
                    meta={"campaign_id": campaign_id},
                )
                art_id = int((art or {}).get("id") or 0)
        card_posted = False
        if ctx is not None and callable(getattr(ctx, "post_card", None)):
            with contextlib.suppress(Exception):
                ctx.post_card(
                    title=f"Morning Brief — {str(camp.get('goal') or campaign_id)[:60]}",
                    body=digest_md,
                    metadata={"campaign_id": campaign_id, "artifact_id": art_id},
                )
                card_posted = True
        return {
            "ok": True,
            "campaign_id": campaign_id,
            "scope_id": scope_id,
            "artifact_id": art_id,
            "card_posted": card_posted,
            "digest": digest_md,
        }
    finally:
        if close_c and c is not None:
            with contextlib.suppress(Exception):
                c.close()


def _handback_scope_worktrees(conn: Any, target_sid: str) -> None:
    """Persist modified files from member worktrees into swarm handback storage before teardown."""
    if conn is None or not target_sid or not hasattr(_driver, "collect_worktree_handback_files"):
        return
    wt_proj = _scope_project_root(conn, target_sid)
    with contextlib.suppress(Exception):
        rows = conn.execute(
            "SELECT role_name, child_session, worktree_path, started_ts FROM roster "
            "WHERE scope_id = ? AND COALESCE(worktree_path, '') != ''",
            (target_sid,),
        ).fetchall()
        for r in rows:
            wt_p = str(r["worktree_path"] or "").strip()
            if not wt_p:
                continue
            cs = str(r["child_session"] or "").strip()
            lbl = str(r["role_name"] or cs or target_sid).strip()
            step_row = conn.execute(
                "SELECT step_id, started_ts FROM steps WHERE scope_id = ? AND child_session = ? ORDER BY step_id DESC LIMIT 1",
                (target_sid, cs),
            ).fetchone()
            sid_i = int(step_row["step_id"]) if step_row is not None else 0
            since_ts = float((step_row["started_ts"] if step_row is not None else None) or r["started_ts"] or 0.0)
            with contextlib.suppress(Exception):
                _driver.collect_worktree_handback_files(
                    conn,
                    target_sid,
                    sid_i,
                    lbl,
                    wt_p,
                    since_ts,
                    project_root=wt_proj,
                )


def hive_scope(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    action = _text(args.get("action"), "action").strip().lower()
    if action == "list":
        action = "status"
    is_root_open = action in ("open", "campaign_open") and not _text(args.get("parent_scope_id"), "parent_scope_id").strip()
    if action == "open" and is_root_open:
        try:
            _check_opt_in_before_open(session_id, args)
            conflict = _check_scope_id_lineage_conflict(
                _text(args.get("scope_id"), "scope_id").strip(),
                expected_root_owner=str(session_id or "").strip(),
            )
            if conflict:
                return _fail(conflict, error_code="scope_id_conflict")
        except ValueError as exc:
            return _fail(str(exc))
    conn = None
    db_file: Path | None = None
    close_conn = False
    checkpoint_db: Path | None = None
    try:
        conn, db_file, close_conn = _connect_for_session(args, session_id, create_for_owner=is_root_open)
        if conn is None:
            if action == "open":
                return _fail("Not authorized to access the requested scope.")
            return _no_conn_fail(args, default_msg="no active scope for this session (call hive_scope(action='open') first)")
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        if action == "open":
            ctx = kwargs.get("ctx") or get_ctx()
            scope = _open_scope_impl(
                conn,
                args,
                session_id=session_id,
                ctx=ctx,
                auto_reuse_existing=not bool(_parse_bool(args.get("force_new"), False)),
            )
            va = _driver._json_loads(scope.get("vision_anchor_json"), {})
            lp = _driver._json_loads(scope.get("loop_spec_json"), {})
            goal_str = str((va.get("goal") if isinstance(va, dict) else "") or "")
            is_child_open = bool(scope.get("parent_scope_id"))
            open_next = (
                "Spawn domain specialists with hive_spawn(name, role, brief, paths)."
                if is_child_open
                else "Spawn @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...)."
            )
            return _ok(
                scope_id=scope.get("scope_id"),
                state=scope.get("state") or "open",
                domain=scope.get("domain_profile") or lp.get("domain_profile") or "auto",
                **({"domain_pack": scope["domain_pack"]} if scope.get("domain_pack") else {}),
                goal=goal_str,
                **({"parent_scope_id": scope["parent_scope_id"]} if scope.get("parent_scope_id") else {}),
                **({"reused_existing": True} if scope.get("reused_existing") else {"orchestration_guidance": _DYNAMIC_ORCHESTRATION_GUIDANCE}),
                next=open_next,
            )

        if action in (
            "campaign_open",
            "campaign_status",
            "campaign_next_epoch",
            "campaign_pause",
            "campaign_resume",
            "backlog_add",
            "backlog_list",
        ):
            ctx = kwargs.get("ctx") or get_ctx()
            camp_id = _text(args.get("campaign_id") or args.get("scope_id"), "campaign_id", limit=128).strip()
            if action == "campaign_open":
                open_fn = getattr(_bus, "campaign_open", None)
                if not callable(open_fn):
                    return _fail("campaign engine unavailable in bus", error_code="unsupported")
                goal_txt = _text(args.get("goal"), "goal", limit=16000).strip() or "Continuous autonomous campaign"
                mode = _text(args.get("mode"), "mode", limit=32).strip().lower() or "bounded"
                max_ep = _int(args.get("max_epochs"), 5, low=0)
                max_cost = float(args.get("max_cost_usd") or 0.0)
                target_metric = args.get("target_metric") if isinstance(args.get("target_metric"), dict) else None
                sc_id = _resolve_scope_id(conn, args, session_id, prefer_owned=True) or ""
                if not sc_id:
                    sc_obj = _open_scope_impl(conn, {"goal": goal_txt, "domain": args.get("domain") or "auto"}, session_id=session_id, ctx=ctx, auto_reuse_existing=True)
                    sc_id = str(sc_obj.get("scope_id") or "")
                camp_res = open_fn(
                    conn,
                    scope_id=sc_id,
                    goal=goal_txt,
                    mode=mode,
                    max_epochs=max_ep,
                    max_cost_usd=max_cost,
                    target_metric=target_metric,
                    owner_session=session_id or "owner",
                )
                bl_fn = getattr(_bus, "backlog_add", None)
                added_bl = []
                if callable(bl_fn):
                    cid = str((camp_res or {}).get("campaign_id") or camp_id or sc_id)
                    for item in _str_list(args.get("backlog_items")):
                        added_bl.append(bl_fn(conn, cid, item))
                ep_fn = getattr(_bus, "epoch_start", None)
                if callable(ep_fn):
                    with contextlib.suppress(Exception):
                        ep_fn(conn, str((camp_res or {}).get("campaign_id") or camp_id or sc_id))
                _driver.signal_board_event()
                return _ok(action="campaign_open", scope_id=sc_id, campaign=camp_res, backlog_added=len(added_bl))

            cget_fn = getattr(_bus, "campaign_get", None)
            clist_fn = getattr(_bus, "campaign_list", None)
            sc_id = _resolve_scope_id(conn, args, session_id, prefer_owned=True) or ""
            if not camp_id and callable(clist_fn):
                camps = clist_fn(conn, scope_id=sc_id) if sc_id else clist_fn(conn)
                if camps:
                    camp_id = str(camps[0].get("campaign_id") or "")
            if action == "campaign_status":
                camp = cget_fn(conn, camp_id) if (callable(cget_fn) and camp_id) else None
                brk_fn = getattr(_bus, "check_epoch_breakers", None)
                brk = brk_fn(conn, camp_id) if (callable(brk_fn) and camp_id) else None
                bl_fn = getattr(_bus, "backlog_list", None)
                bl = bl_fn(conn, camp_id) if (callable(bl_fn) and camp_id) else []
                return _ok(action="campaign_status", campaign_id=camp_id, scope_id=sc_id, campaign=camp, breakers=brk, backlog=bl)
            if not camp_id:
                return _fail("campaign_id is required (no active campaign found)")
            if action == "campaign_next_epoch":
                ep_close = getattr(_bus, "epoch_close", None)
                ep_start = getattr(_bus, "epoch_start", None)
                brk_fn = getattr(_bus, "check_epoch_breakers", None)
                if callable(ep_close):
                    with contextlib.suppress(Exception):
                        ep_close(conn, camp_id, summary=_text(args.get("summary"), "summary", limit=8000).strip())
                brk = brk_fn(conn, camp_id) if callable(brk_fn) else {}
                if isinstance(brk, dict) and brk.get("tripped"):
                    upd_fn = getattr(_bus, "campaign_update", None)
                    if callable(upd_fn):
                        upd_fn(conn, camp_id, state="paused", pause_reason=str(brk.get("reason") or "breaker_tripped"))
                    dig = generate_morning_digest(conn, camp_id, conn=conn, ctx=ctx)
                    return _ok(action="campaign_next_epoch", campaign_id=camp_id, paused=True, breakers=brk, digest=dig)
                next_ep = ep_start(conn, camp_id) if callable(ep_start) else None
                _driver.signal_board_event()
                return _ok(action="campaign_next_epoch", campaign_id=camp_id, epoch=next_ep)
            if action in ("campaign_pause", "campaign_resume"):
                upd_fn = getattr(_bus, "campaign_update", None)
                if not callable(upd_fn):
                    return _fail("campaign_update unavailable")
                new_state = "paused" if action == "campaign_pause" else "active"
                res_u = upd_fn(conn, camp_id, state=new_state)
                dig = generate_morning_digest(conn, camp_id, conn=conn, ctx=ctx) if new_state == "paused" else None
                _driver.signal_board_event()
                return _ok(action=action, campaign_id=camp_id, state=new_state, campaign=res_u, **({"digest": dig} if dig else {}))
            if action == "backlog_add":
                bl_fn = getattr(_bus, "backlog_add", None)
                if not callable(bl_fn):
                    return _fail("backlog_add unavailable")
                items = _str_list(args.get("backlog_items"))
                if not items and args.get("summary"):
                    items = [_text(args.get("summary"), "summary", limit=4000).strip()]
                added = [bl_fn(conn, camp_id, it) for it in items if it]
                return _ok(action="backlog_add", campaign_id=camp_id, added=added, count=len(added))
            if action == "backlog_list":
                bl_fn = getattr(_bus, "backlog_list", None)
                items = bl_fn(conn, camp_id) if callable(bl_fn) else []
                return _ok(action="backlog_list", campaign_id=camp_id, items=items, count=len(items or []))

        scope_id = _resolve_scope_id(conn, args, session_id, prefer_owned=True)
        if not scope_id and action == "reopen" and session_id:
            scope_id = _resolve_reopenable_root_scope_id(conn, session_id)
        if not scope_id:
            return _fail("no active scope for this session (call hive_scope(action='open') first)")

        if action in ("suspend", "resume"):
            scope = _bus.scope_get(conn, scope_id)
            if not scope:
                return _fail(f"scope {scope_id!r} not found")
            st_cur = str(scope.get("state") or "open").strip().lower()
            if st_cur in ("closed", "cancelled"):
                return _fail(f"scope {scope_id!r} is {st_cur}; cannot {action}")
            canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
            if session_id:
                is_priv, _ = _is_task_owner_or_coord(conn, scope_id, scope, canon_caller)
                if not is_priv:
                    return _fail(f"Only the swarm owner or @coordinator may {action} this swarm.", error_code="unauthorized")
            is_susp = action == "suspend"
            lp = _driver._json_loads(scope.get("loop_spec_json"), {})
            if not isinstance(lp, dict):
                lp = {}
            lp["suspended"] = is_susp
            lp["primary_unlocked"] = is_susp
            lp["suspended_ts" if is_susp else "resumed_ts"] = time.time()
            reason = _text(args.get("reason") or args.get("summary"), "reason", limit=2000).strip()
            if reason:
                lp["suspend_reason" if is_susp else "resume_reason"] = reason
            _driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE scopes SET loop_spec_json = ? WHERE scope_id = ?",
                    (json.dumps(lp, ensure_ascii=False), scope_id),
                ),
            )
            mute_fn = getattr(_bus, "scope_set_watchdog_muted", None)
            if callable(mute_fn):
                with contextlib.suppress(Exception):
                    mute_fn(conn, scope_id, is_susp)
            pkg = _plugin_module()
            susp_hook = getattr(pkg, "set_scope_suspended", None) if pkg is not None else None
            if callable(susp_hook):
                with contextlib.suppress(Exception):
                    susp_hook(scope_id, is_susp)
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                action=action,
                suspended=is_susp,
                primary_unlocked=is_susp,
                state=st_cur,
            )

        if action == "audit_verify":
            av_fn = getattr(_bus, "audit_verify", None)
            if not callable(av_fn):
                return _fail("audit_verify unavailable in bus")
            av_res = av_fn(conn, scope_id=scope_id)
            av_d = {k: v for k, v in av_res.items() if k not in ("action", "scope_id")} if isinstance(av_res, dict) else {"result": av_res}
            return _ok(action="audit_verify", scope_id=scope_id, **av_d)

        if action == "approvals_list":
            pa_list = getattr(_bus, "pending_action_list", None)
            if not callable(pa_list):
                return _fail("pending_action_list unavailable in bus")
            st_flt = _text(args.get("status"), "status", limit=32).strip()
            items = pa_list(conn, scope_id, status=st_flt)
            return _ok(action="approvals_list", scope_id=scope_id, approvals=list(items or []), count=len(items or []))

        if action == "approval_resolve":
            pa_res_fn = getattr(_bus, "pending_action_resolve", None)
            if not callable(pa_res_fn):
                return _fail("pending_action_resolve unavailable in bus")
            approval_id = _int(args.get("approval_id"), 0, low=0)
            if approval_id <= 0:
                return _fail("approval_id is required for action='approval_resolve'")
            scope_row = _bus.scope_get(conn, scope_id) or {}
            canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
            if session_id:
                cm = _bus.member_row(conn, scope_id, canon_caller)
                c_role = str((cm or {}).get("role_profile") or "").strip().lower()
                is_auth = bool(
                    canon_caller == str(scope_row.get("owner_session") or "")
                    or session_id == str(scope_row.get("owner_session") or "")
                    or _driver.is_coordinator_role(c_role)
                )
                if not is_auth:
                    return _fail("only the scope owner or coordinator may resolve pending approvals", error_code="unauthorized")
            dec_raw = _text(args.get("status") or args.get("decision") or args.get("outcome"), "status", limit=32).strip().lower()
            dec_map = {"approve": "approved", "approved": "approved", "reject": "rejected", "rejected": "rejected", "deny": "rejected", "denied": "rejected"}
            target_st = dec_map.get(dec_raw, "approved" if not dec_raw else "")
            if not target_st:
                return _fail("status must be 'approved' or 'rejected' for action='approval_resolve'")
            reason = _text(args.get("summary") or args.get("reason"), "summary", limit=2000).strip()
            r_res = pa_res_fn(conn, approval_id, status=target_st, actor_session=canon_caller or session_id or "owner", reason=reason)
            if isinstance(r_res, dict) and not r_res.get("ok", True):
                return _fail(str(r_res.get("error") or "approval_resolve failed"), scope_id=scope_id)
            _driver.signal_board_event()
            r_d = {k: v for k, v in r_res.items() if k not in ("action", "scope_id", "approval_id")} if isinstance(r_res, dict) else {"result": r_res}
            return _ok(action="approval_resolve", scope_id=scope_id, approval_id=approval_id, **r_d)

        if action == "fork":
            fk_fn = getattr(_bus, "fork_scope_from_seq", None)
            if not callable(fk_fn):
                return _fail("fork_scope_from_seq unavailable in bus")
            scope_row = _bus.scope_get(conn, scope_id) or {}
            canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
            if session_id:
                cm = _bus.member_row(conn, scope_id, canon_caller)
                c_role = str((cm or {}).get("role_profile") or "").strip().lower()
                is_auth = bool(
                    canon_caller == str(scope_row.get("owner_session") or "")
                    or session_id == str(scope_row.get("owner_session") or "")
                    or _driver.is_coordinator_role(c_role)
                )
                if not is_auth:
                    return _fail("only the scope owner or coordinator may fork a scope", error_code="unauthorized")
            from_seq = _int(args.get("from_seq"), 0, low=0)
            if from_seq <= 0:
                row_seq = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM messages WHERE scope_id = ?", (scope_id,)).fetchone()
                from_seq = int((row_seq[0] if row_seq else 0) or 0)
            steer_note = _text(args.get("steer_note") or args.get("summary"), "steer_note", limit=4000).strip() or None
            override_goal = _text(args.get("goal"), "goal", limit=8000).strip() or None
            fk_res = fk_fn(conn, scope_id, from_seq, override_goal=override_goal, steer_note=steer_note)
            if isinstance(fk_res, dict) and not fk_res.get("ok", True):
                return _fail(str(fk_res.get("error") or "fork failed"), scope_id=scope_id)
            _driver.signal_board_event()
            fk_d = {k: v for k, v in fk_res.items() if k not in ("action", "source_scope_id")} if isinstance(fk_res, dict) else {"result": fk_res}
            return _ok(action="fork", source_scope_id=scope_id, from_seq=from_seq, **fk_d)

        if action == "integrate":
            scope_row = _bus.scope_get(conn, scope_id) or {}
            canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
            if session_id:
                cm = _bus.member_row(conn, scope_id, canon_caller)
                c_role = str((cm or {}).get("role_profile") or "").strip().lower()
                is_auth = bool(
                    canon_caller == str(scope_row.get("owner_session") or "")
                    or session_id == str(scope_row.get("owner_session") or "")
                    or _driver.is_coordinator_role(c_role)
                )
                if not is_auth:
                    return _fail("only the scope owner or coordinator may integrate worktrees", error_code="unauthorized")
            int_fn = getattr(_driver, "integrate_scope_worktrees", None)
            if not callable(int_fn):
                return _fail("integrate_scope_worktrees unavailable")
            int_res = int_fn(conn, scope_id, bus_root=_bus_root_for_conn(conn), project_root=_scope_project_root(conn, scope_id))
            _driver.signal_board_event()
            int_d = {k: v for k, v in int_res.items() if k not in ("action", "scope_id")} if isinstance(int_res, dict) else {"result": int_res}
            return _ok(action="integrate", scope_id=scope_id, **int_d)

        if action in ("retire", "cancel"):
            raw_target = _text(args.get("target") or args.get("member"), "target").strip()
            raw_targets = _str_list(args.get("targets"))
            target_clean = raw_target.lstrip("@").strip().lower()
            is_all_settled = action == "retire" and target_clean == "all_settled" and not raw_targets
            is_scope_cancel = action == "cancel" and (not target_clean or target_clean in ("*", "scope", "all"))
            if action == "retire" and not raw_target and not raw_targets:
                return _fail("target (@name or 'all_settled') or targets=[...] is required for action='retire'")
            scope_row = _bus.scope_get(conn, scope_id) or {}
            canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
            if session_id:
                caller_member = _bus.member_row(conn, scope_id, canon_caller)
                caller_role = str((caller_member or {}).get("role_profile") or "").strip().lower()
                is_owner_coord = bool(
                    canon_caller == str(scope_row.get("owner_session") or "")
                    or session_id == str(scope_row.get("owner_session") or "")
                    or _driver.is_coordinator_role(caller_role)
                )
                if not is_owner_coord:
                    return _fail(f"only the scope owner or coordinator may {action} teammates")
            reason = _text(args.get("summary") or args.get("message") or args.get("reason"), "summary", limit=8000).strip() or "cancelled"
            ctx = kwargs.get("ctx") or get_ctx()
            if action == "retire" and (is_all_settled or bool(raw_targets)):
                batch_list: list[str] = []
                skipped_batch: list[dict[str, Any]] = []
                if is_all_settled:
                    batch_list, skipped_batch = _settled_non_coord_targets(conn, scope_id, scope_row)
                else:
                    combined = [*raw_targets]
                    if raw_target and raw_target not in combined and target_clean != "all_settled":
                        combined.insert(0, raw_target)
                    seen_t: set[str] = set()
                    for item in combined:
                        k = item.lstrip("@").strip().lower()
                        if k and k not in seen_t:
                            seen_t.add(k)
                            batch_list.append(item)
                retired_ok: list[str] = []
                already_ret: list[str] = []
                batch_errs: list[dict[str, Any]] = []
                for t_item in batch_list:
                    r_sub = _driver.wake_member(
                        ctx,
                        conn,
                        scope_id,
                        t_item,
                        "retire",
                        message=reason,
                        by_session=session_id,
                    )
                    lbl = t_item.lstrip("@").strip()
                    if isinstance(r_sub, dict) and r_sub.get("ok"):
                        retired_ok.append(str(r_sub.get("target") or lbl))
                    elif isinstance(r_sub, dict) and "retired" in str(r_sub.get("error") or "").lower():
                        already_ret.append(lbl)
                    else:
                        batch_errs.append({"target": lbl, "error": str((r_sub or {}).get("error") or "retire failed")})
                if retired_ok:
                    _driver.signal_board_event()
                return _ok(
                    scope_id=scope_id,
                    action="retire",
                    **({"target": "all_settled"} if is_all_settled else {}),
                    retired=retired_ok,
                    count=len(retired_ok),
                    **({"already_retired": already_ret} if already_ret else {}),
                    **({"skipped": skipped_batch} if skipped_batch else {}),
                    **({"errors": batch_errs} if batch_errs else {}),
                )
            if is_scope_cancel:
                cancel_fn = getattr(_bus, "scope_cancel", None)
                c_res: dict[str, Any] = {}
                if callable(cancel_fn):
                    c_res = dict(cancel_fn(conn, scope_id, reason=reason) or {})
                else:
                    c_res = dict(_bus.scope_close(conn, scope_id, canon_caller or session_id or "owner", summary=reason, force=True) or {})
                    mute_fn = getattr(_bus, "scope_set_watchdog_muted", None)
                    if callable(mute_fn):
                        with contextlib.suppress(Exception):
                            mute_fn(conn, scope_id, True)
                affected_scopes = list(c_res.get("scope_ids") or [scope_id])
                affected_sids = list(c_res.get("session_ids") or [])
                excl_callers = {s for s in (canon_caller, session_id) if s}
                silence_res = _driver._silence_scope_runtime(
                    scope_id,
                    conn=conn,
                    session_ids=affected_sids,
                    scope_ids=affected_scopes,
                    exclude_session=canon_caller or session_id,
                    exclude_sessions=excl_callers,
                )
                for csid in affected_scopes:
                    _cleanup_scope_headless_tabs(csid)
                    _handback_scope_worktrees(conn, csid)
                    if hasattr(_driver, "cleanup_scope_worktrees"):
                        wt_proj = _scope_project_root(conn, csid)
                        if wt_proj:
                            with contextlib.suppress(Exception):
                                _driver.cleanup_scope_worktrees(wt_proj, _bus_root_for_conn(conn), csid)
                root_id = str(scope_row.get("root_swarm_id") or scope_id)
                cancel_owner = _partition_owner_for_scope(conn, scope_row) or str(scope_row.get("owner_session") or "")
                with contextlib.suppress(Exception):
                    _driver._publish_lifecycle_event(
                        "lifecycle.scope_cancel",
                        root_id,
                        scope_id,
                        canon_caller or session_id or "owner",
                        {"reason": reason, **silence_res},
                        root_owner_session=cancel_owner,
                    )
                _driver.signal_board_event()
                if not _is_explicit_db_override()[0] and db_file is not None:
                    checkpoint_db = db_file
                return _ok(
                    scope_id=scope_id,
                    action="cancel",
                    cancelled=True,
                    silenced=True,
                    runners_cancelled=int(silence_res.get("runners_cancelled") or 0),
                    timers_cancelled=int(silence_res.get("timers_cancelled") or 0),
                )
            res = _driver.wake_member(
                ctx,
                conn,
                scope_id,
                raw_target,
                action,
                message=reason,
                by_session=session_id,
            )
            if isinstance(res, dict) and res.get("ok"):
                _driver.signal_board_event()
            return json.dumps(res)

        if action == "status":
            scope = _bus.scope_get(conn, scope_id)
            if not scope:
                return _fail(f"scope {scope_id!r} not found")
            root_id = str(scope.get("root_swarm_id") or scope_id)
            budget = _bus.budget_check(conn, root_id, scope_id)
            compact = bool(_parse_bool(args.get("compact"), False))
            status_limit = _int(args.get("limit"), 0, low=0)
            step_sql = (
                "SELECT step_id, name, role_profile, status, attempt, max_attempts, lane_key, child_session "
                "FROM steps WHERE scope_id = ? ORDER BY step_id ASC"
            )
            step_rows = (
                conn.execute(f"{step_sql} LIMIT ?", (scope_id, status_limit)).fetchall()
                if status_limit > 0
                else conn.execute(step_sql, (scope_id,)).fetchall()
            )
            counts = {"pending": 0, "active": 0, "waiting": 0, "done": 0, "failed": 0, "blocked": 0, "skipped": 0, "cancelled": 0}
            steps_out = []
            for r in step_rows:
                st = str(r["status"] or "pending")
                if st in counts:
                    counts[st] += 1
                if not compact:
                    steps_out.append({
                        "step_id": int(r["step_id"]),
                        "name": r["name"],
                        "role": r["role_profile"],
                        "status": st,
                        "attempt": int(r["attempt"] or 0),
                        "max_attempts": int(r["max_attempts"] or 3),
                    })
            member_sql = (
                "SELECT role_name, role_profile, state, child_session, tip_session_id, subagent_id, owner_pid, last_seen_ts, started_ts "
                "FROM roster WHERE scope_id = ? ORDER BY started_ts DESC"
            )
            member_rows = (
                conn.execute(f"{member_sql} LIMIT ?", (scope_id, status_limit)).fetchall()
                if status_limit > 0
                else conn.execute(member_sql, (scope_id,)).fetchall()
            )
            member_counts = {"active": 0, "spawning": 0, "waiting": 0, "error": 0, "retired": 0}
            session_labels: dict[str, str] = {}
            root_sc = _bus.scope_get(conn, root_id) if root_id != scope_id else scope
            root_owner = str((root_sc or scope).get("owner_session") or "")
            scope_owner = str(scope.get("owner_session") or "")
            if root_owner:
                session_labels[root_owner] = "primary"
            if scope_owner and scope_owner != root_owner:
                session_labels[scope_owner] = "coordinator"
            members = []
            now = time.time()
            cur_pid = os.getpid()
            pid_alive_fn = getattr(_bus, "_pid_is_alive", None)
            orphaned_count = 0
            for r in member_rows:
                mst = str(r["state"] or "")
                if mst in member_counts:
                    member_counts[mst] += 1
                rn = str(r["role_name"] or "")
                cs = str(r["child_session"] or "")
                tip = str(r["tip_session_id"] or "")
                sub_id = str(r["subagent_id"] or "")
                if rn and cs:
                    session_labels[cs] = rn
                if rn and tip:
                    session_labels[tip] = rn
                is_live_rt = False
                if cs and hasattr(_driver, "_is_live_in_runtime"):
                    with contextlib.suppress(Exception):
                        is_live_rt, _ = _driver._is_live_in_runtime(scope_id, cs, sub_id)
                opid = int(r["owner_pid"] or 0)
                pid_dead = bool(
                    opid > 0
                    and opid != cur_pid
                    and callable(pid_alive_fn)
                    and not pid_alive_fn(opid)
                )
                last_seen = float(r["last_seen_ts"] if r["last_seen_ts"] is not None else (r["started_ts"] or 0.0))
                if mst in ("retired", "dormant"):
                    rt_liveness = "parked"
                    is_orphan = False
                elif pid_dead and mst in ("active", "spawning"):
                    rt_liveness = "orphaned_pid"
                    is_orphan = True
                elif is_live_rt:
                    rt_liveness = "live"
                    is_orphan = False
                elif mst in ("active", "spawning") and last_seen > 0.0 and (now - last_seen) > 45.0:
                    rt_liveness = "stale"
                    is_orphan = True
                else:
                    rt_liveness = "parked"
                    is_orphan = False
                if is_orphan:
                    orphaned_count += 1
                if not compact:
                    members.append({
                        "name": rn,
                        "role": r["role_profile"],
                        "state": mst,
                        "runtime_liveness": rt_liveness,
                        "orphaned": is_orphan,
                    })
            # D1: never report an empty claim list while claim rows exist. Live leases sort first;
            # expired ones stay visible (live=false) instead of silently vanishing from status.
            claim_rows = conn.execute(
                "SELECT item, holder_session, lease_gen, expires_ts, ts FROM claims "
                "WHERE scope_id = ? ORDER BY CASE WHEN expires_ts > ? THEN 0 ELSE 1 END, ts DESC",
                (scope_id, now),
            ).fetchall()
            claims = [] if compact else [
                {
                    "item": r["item"],
                    "holder": session_labels.get(str(r["holder_session"] or ""), (r["holder_session"] or "")[-8:]),
                    "expires_in": max(0, int(r["expires_ts"] - now)),
                    "live": bool(float(r["expires_ts"] or 0) > now),
                }
                for r in claim_rows
            ]
            child_scopes = [
                {"scope_id": r["scope_id"], "state": r["state"]}
                for r in conn.execute(
                    "SELECT scope_id, state FROM scopes WHERE parent_scope_id = ? ORDER BY created_ts ASC",
                    (scope_id,),
                ).fetchall()
            ]
            raw_head = _bus.head_seq(conn, scope_id) if hasattr(_bus, "head_seq") else 0
            va_raw = _driver._json_loads(scope.get("vision_anchor_json"), {})
            lp_raw = _driver._json_loads(scope.get("loop_spec_json"), {})
            goal_str = str(va_raw.get("goal") or "") if isinstance(va_raw, dict) else str(va_raw or "")
            verdict_rows = conn.execute(
                "SELECT id, step_id, producer_session, body, meta_json FROM artifacts "
                "WHERE scope_id = ? AND type = 'verdict' ORDER BY id DESC LIMIT 100",
                (scope_id,),
            ).fetchall()
            structured_verdicts: list[dict[str, Any]] = []
            if not compact:
                for vr in verdict_rows:
                    vm = _driver._json_loads(vr["meta_json"], {})
                    prod_s = str(vr["producer_session"] or "")
                    sv_entry: dict[str, Any] = {
                        "artifact_id": int(vr["id"]),
                        "step_id": int(vr["step_id"] or 0),
                        "judge": session_labels.get(prod_s, prod_s[-8:] if len(prod_s) > 8 else prod_s),
                        "verdict": str(vm.get("verdict") or ""),
                    }
                    for fk in ("verdict_data", "checks", "structured_output", "artifacts_produced"):
                        if vm.get(fk):
                            sv_entry[fk] = vm[fk]
                    structured_verdicts.append(sv_entry)

            payload: dict[str, Any] = {
                "scope_id": scope_id,
                "root_swarm_id": root_id,
                "parent_scope_id": scope.get("parent_scope_id"),
                "depth": int(scope.get("depth") or 0),
                "state": scope.get("state") or "open",
                "suspended": bool(isinstance(lp_raw, dict) and lp_raw.get("suspended")),
                "head_seq": _driver._root_board_head(conn, root_id, scope_id, raw_head),
                "goal_preview": _driver._clip(goal_str, 320),
                **({"vision_anchor": va_raw} if _parse_bool(args.get("include_vision"), False) else {}),
                "budget": budget,
                "counts": counts,
                "member_counts": member_counts,
                "orphaned": orphaned_count > 0,
                "orphaned_count": orphaned_count,
                "child_scopes": child_scopes,
            }
            if compact:
                payload["compact"] = True
                payload["claims_count"] = len(claim_rows)
                payload["verdicts_count"] = len(verdict_rows)
            else:
                payload["steps"] = steps_out
                payload["members"] = members
                payload["claims"] = claims
                if structured_verdicts:
                    payload["structured_verdicts"] = structured_verdicts
            inc_ch_raw = args.get("include_claim_history")
            inc_ch = _parse_bool(inc_ch_raw, None)
            if (inc_ch is True) or (inc_ch is None and not compact):
                ch_fn = getattr(_bus, "claim_history_list", None)
                if callable(ch_fn):
                    with contextlib.suppress(Exception):
                        ch_rows = list(ch_fn(conn, scope_id, limit=50 if inc_ch is True else 15) or [])
                        if ch_rows or inc_ch is True:
                            payload["claim_history"] = ch_rows
            if _parse_bool(args.get("include_messages"), False):
                try:
                    msgs = conn.execute(
                        "SELECT id, COALESCE(NULLIF(board_seq, 0), id) AS bseq, "
                        "sender_session, sender_name, to_session, kind, channel, body FROM messages "
                        "WHERE scope_id = ? ORDER BY id DESC LIMIT 40",
                        (scope_id,),
                    ).fetchall()
                except Exception:
                    msgs = conn.execute(
                        "SELECT id, id AS bseq, sender_session, sender_name, to_session, kind, channel, body "
                        "FROM messages WHERE scope_id = ? ORDER BY id DESC LIMIT 40",
                        (scope_id,),
                    ).fetchall()

                def _lbl(sess: str, raw_name: str = "") -> str:
                    if sess and sess in session_labels:
                        return session_labels[sess]
                    rn = (raw_name or "").strip()
                    if rn and (not sess or rn != sess[-8:]):
                        return rn
                    return sess[-8:] if sess else rn

                payload["messages"] = [
                    {
                        "seq": int(m["bseq"]),
                        "id": int(m["bseq"]),
                        "db_id": int(m["id"]),
                        "board_seq": int(m["bseq"]),
                        "from": _lbl(str(m["sender_session"] or ""), str(m["sender_name"] or "")),
                        **({"to": _lbl(str(m["to_session"] or ""))} if m["to_session"] else {}),
                        "kind": m["kind"],
                        "channel": m["channel"],
                        "preview": _driver._clip(str(m["body"] or ""), 320),
                    }
                    for m in reversed(msgs)
                ]
            cp_sum_fn = getattr(_bus, "campaign_pending_summary", None)
            if callable(cp_sum_fn):
                with contextlib.suppress(Exception):
                    cp_sum = cp_sum_fn(conn, scope_id)
                    if isinstance(cp_sum, dict) and int(cp_sum.get("pending_backlog_count") or 0) > 0:
                        payload["campaign_pending_backlog"] = cp_sum
                        payload["next_action"] = str(cp_sum.get("next_action") or "hive_scope(action='campaign_next_epoch')")
            return _ok(**payload)

        if action == "close":
            scope = _bus.scope_get(conn, scope_id)
            if not scope:
                return _fail(f"scope {scope_id!r} not found")
            summary = _text(args.get("summary"), "summary", limit=16000).strip()
            force = bool(_parse_bool(args.get("force"), False))
            ctx = kwargs.get("ctx") or get_ctx()
            canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
            caller_member = _bus.member_row(conn, scope_id, canon_caller) if canon_caller else None
            caller_is_coord = bool(
                caller_member
                and str(caller_member.get("state") or "") != "retired"
                and _driver.is_coordinator_role(caller_member.get("role_profile"))
            )
            if session_id:
                scope_owner = str(scope.get("owner_session") or "")
                is_direct_owner = bool(scope_owner and (canon_caller == scope_owner or session_id == scope_owner))
                is_ancestor_owner = False
                if not is_direct_owner and scope.get("parent_scope_id") and force:
                    cur_pid = str(scope.get("parent_scope_id") or "")
                    seen_p: set[str] = set()
                    while cur_pid and cur_pid not in seen_p:
                        seen_p.add(cur_pid)
                        psc = _bus.scope_get(conn, cur_pid)
                        if not psc:
                            break
                        p_own = str(psc.get("owner_session") or "")
                        if p_own and (canon_caller == p_own or session_id == p_own):
                            is_ancestor_owner = True
                            break
                        cur_pid = str(psc.get("parent_scope_id") or "")
                if not (is_direct_owner or is_ancestor_owner or caller_is_coord):
                    return _fail(
                        "Only the swarm owner or coordinator may close this swarm; call hive_submit(outcome='done') instead."
                    )

            if not force:
                unsub_fn = getattr(_bus, "scope_active_unsubmitted_with_work", None)
                if callable(unsub_fn):
                    active_work = unsub_fn(conn, scope_id)
                    if active_work:
                        def _fmt_unsub(w: dict[str, Any]) -> str:
                            arts = [
                                (str(a.get("name") or a.get("type") or a.get("id") or "") if isinstance(a, dict) else str(a))
                                for a in (w.get("artifacts") or [])
                            ]
                            art_txt = ", ".join(x for x in arts if x)[:80] or "artifact"
                            lbl = str(w.get("member_name") or w.get("lane_key") or w.get("step_id") or "").lstrip("@")
                            return f"@{lbl} (step #{w.get('step_id')}: {art_txt})"

                        labels = ", ".join(_fmt_unsub(w) for w in active_work[:8])
                        return _fail(
                            f"Active teammates have unsubmitted work/artifacts in {scope_id!r}: {labels}. "
                            "Wait for them to call hive_submit or nudge via hive_post (use force=True only to discard).",
                            error_code="active_unsubmitted_work",
                            scope_id=scope_id,
                            active_work=active_work,
                        )
            if not force and not scope.get("parent_scope_id"):
                vsum_fn = getattr(_bus, "scope_verification_summary", None)
                if callable(vsum_fn):
                    vsum = vsum_fn(conn, scope_id)
                    if (
                        isinstance(vsum, dict)
                        and vsum.get("has_writer_steps")
                        and not (vsum.get("has_judge_pass") or vsum.get("has_converged_review"))
                    ):
                        return _fail(
                            "Independent verification required before closing: spawn an independent verifier/breaker/critic lane "
                            "(or converge a hive_review) and record a PASS verdict before calling hive_scope(action='close')."
                        )

            stored_atts = _ingest_attachments(
                conn,
                scope,
                scope_id,
                args.get("attachments"),
                producer_session=canon_caller or session_id or "owner",
                step_id=0,
                attempt=1,
                ctx=ctx,
            )

            # When @coordinator closes cleanly after all non-coordinator tasks are terminal, mark its own step done first
            if caller_is_coord:
                coord_steps = conn.execute(
                    "SELECT step_id, child_session, role_profile, status FROM steps WHERE scope_id = ?",
                    (scope_id,),
                ).fetchall()
                non_coord_open = any(
                    not _driver.is_coordinator_role(r["role_profile"])
                    and str(r["status"] or "").lower() not in ("done", "passed", "skipped", "cancelled")
                    for r in coord_steps
                )
                if not non_coord_open:
                    coord_ids = {s for s in (canon_caller, session_id) if s}
                    for cs_row in coord_steps:
                        if (
                            _driver.is_coordinator_role(cs_row["role_profile"])
                            and str(cs_row["child_session"] or "") in coord_ids
                            and str(cs_row["status"] or "").lower() in ("pending", "active", "waiting")
                        ):
                            _driver._mark_step_terminal(conn, scope_id, int(cs_row["step_id"]), "done")

            mark_fn = getattr(_bus, "scope_mark_closing", None)
            reopen_fn = getattr(_bus, "scope_reopen_from_closing", None)
            eff_force = force
            mark_res: dict[str, Any] = {}
            if callable(mark_fn):
                mark_res = mark_fn(conn, scope_id, force=eff_force)
                if isinstance(mark_res, dict) and mark_res.get("ok") is False:
                    if not eff_force and not mark_res.get("open") and _all_steps_done_and_verified(conn, scope_id):
                        eff_force = True
                        mark_res = mark_fn(conn, scope_id, force=True)
                    if isinstance(mark_res, dict) and mark_res.get("ok") is False:
                        return json.dumps({**mark_res, "scope_id": scope_id})
            descendants = list(mark_res.get("descendants") or []) if isinstance(mark_res, dict) else []
            excl_callers = {s for s in (canon_caller, session_id) if s}
            for target_sid in [*descendants, scope_id]:
                _driver.cancel_scope_runners(
                    target_sid,
                    reason="scope_closed",
                    mark_intentional="retire",
                    drain_s=1.5,
                    exclude_session=canon_caller or session_id,
                    exclude_sessions=excl_callers,
                )

            def _rollback_closing(target_list: list[str]) -> None:
                for r_sid in target_list:
                    try:
                        if callable(reopen_fn):
                            reopen_fn(conn, r_sid)
                        else:
                            _driver._reopen_closing_scope(conn, r_sid)
                    except Exception as rb_exc:
                        logger.warning("scope_reopen_from_closing failed for %s: %s", r_sid, rb_exc)

            for child_sid in descendants:
                try:
                    cres = _bus.scope_close(
                        conn,
                        child_sid,
                        canon_caller or session_id or "owner",
                        summary=summary or f"Closed with parent scope {scope_id}",
                        force=eff_force,
                    )
                    if isinstance(cres, dict) and cres.get("ok") is False:
                        logger.warning("child scope_close failed for %s: %s", child_sid, cres)
                        _rollback_closing([scope_id, *descendants])
                        return json.dumps({**cres, "scope_id": child_sid})
                except Exception as child_exc:
                    logger.warning("child scope_close exception for %s: %s", child_sid, child_exc)
                    _rollback_closing([scope_id, *descendants])
                    return _fail(f"child scope_close failed for {child_sid}: {child_exc}")
            close_kwargs: dict[str, Any] = {"summary": summary, "force": eff_force}
            try:
                if "pre_force_verified" in inspect.signature(_bus.scope_close).parameters:
                    close_kwargs["pre_force_verified"] = True if eff_force else mark_res.get("pre_force_verified")
            except Exception as sig_exc:
                logger.debug("scope_close signature inspection failed: %s", sig_exc)
            try:
                res = _bus.scope_close(conn, scope_id, canon_caller or session_id or "owner", **close_kwargs)
            except Exception:
                _rollback_closing([scope_id, *descendants])
                raise
            if isinstance(res, dict) and res.get("ok") is False:
                if not eff_force and not res.get("open") and _all_steps_done_and_verified(conn, scope_id):
                    close_kwargs["force"] = True
                    if "pre_force_verified" in close_kwargs:
                        close_kwargs["pre_force_verified"] = True
                    res = _bus.scope_close(conn, scope_id, canon_caller or session_id or "owner", **close_kwargs)
                if isinstance(res, dict) and res.get("ok") is False:
                    _rollback_closing([scope_id, *descendants])
                    return json.dumps({**res, "scope_id": scope_id})
            for closed_sid in [*descendants, scope_id]:
                _cleanup_scope_headless_tabs(closed_sid)
                _handback_scope_worktrees(conn, closed_sid)
                wt_proj = _scope_project_root(conn, closed_sid)
                if wt_proj and hasattr(_driver, "integrate_scope_worktrees"):
                    with contextlib.suppress(Exception):
                        _driver.integrate_scope_worktrees(conn, closed_sid, bus_root=_bus_root_for_conn(conn), project_root=wt_proj)
                if hasattr(_driver, "cleanup_scope_worktrees"):
                    if wt_proj:
                        with contextlib.suppress(Exception):
                            _driver.cleanup_scope_worktrees(wt_proj, _bus_root_for_conn(conn), closed_sid)
            if _playbooks is not None and hasattr(_driver, "_runtime_cfg_flag") and _driver._runtime_cfg_flag(ctx, "playbooks_opt_in", False):
                with contextlib.suppress(Exception):
                    pb_db = os.path.join(_bus_root_for_conn(conn), "playbooks.db")
                    rec_fn = getattr(_playbooks, "record_candidate_rule", None)
                    san_fn = getattr(_playbooks, "sanitize_playbook_guidance", None)
                    if pb_db and callable(rec_fn):
                        dom_pb = str(scope.get("domain_pack") or scope.get("domain_profile") or "general").strip()
                        fail_rows = conn.execute(
                            "SELECT name, role_profile, attempt FROM steps WHERE scope_id = ? AND attempt >= 2 LIMIT 5",
                            (scope_id,),
                        ).fetchall()
                        for fr in fail_rows:
                            raw_g = f"Lane {fr['name']} ({fr['role_profile']}) retried {fr['attempt']}x; split scope or run checks earlier."
                            clean_g = str(san_fn(raw_g) or "").strip() if callable(san_fn) else raw_g
                            if clean_g:
                                rec_fn(pb_db, dom_pb, trigger_pattern=f"retry:{fr['role_profile']}", guidance=clean_g)
            _driver._silence_scope_runtime(
                scope_id,
                conn=conn,
                scope_ids=[*descendants, scope_id],
                exclude_session=canon_caller or session_id,
                exclude_sessions=excl_callers,
            )

            # Preserve dormant state set by bus.scope_close; only fallback non-dormant open states if needed.
            with contextlib.suppress(Exception):
                fallback_state = (
                    "retired"
                    if str((res or {}).get("closed_by") or "").strip().lower() == "cancelled"
                    else str(getattr(_bus, "STATE_DORMANT", "retired") or "retired")
                )
                _driver._db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE roster SET state = ?, stopped_ts = COALESCE(stopped_ts, ?) "
                        "WHERE scope_id = ? AND state NOT IN ('retired', 'dormant')",
                        (fallback_state, time.time(), scope_id),
                    ),
                )

            root_id = str(scope.get("root_swarm_id") or scope_id)
            root_scope = _bus.scope_get(conn, root_id) if root_id != scope_id else scope
            root_owner = str((root_scope or scope).get("owner_session") or "")
            is_verified = bool((res or {}).get("verified", not force)) if isinstance(res, dict) else (not force)
            rollup_res: dict[str, Any] | None = None

            # Child scope rollup -> unblock parent tasks if verified
            if scope.get("parent_scope_id"):
                rollup_fn = getattr(_bus, "scope_rollup_to_parent", None)
                if callable(rollup_fn):
                    with contextlib.suppress(Exception):
                        r_info = rollup_fn(conn, scope_id, summary=summary, verified=is_verified)
                        if isinstance(r_info, dict) and r_info.get("rolled_up") and r_info.get("parent_scope_id"):
                            rollup_res = r_info
                            p_sid = str(r_info["parent_scope_id"])
                            p_sc = _bus.scope_get(conn, p_sid) or {}
                            for nr_id in (r_info.get("newly_ready_steps") or []):
                                nr_row = _driver._step_fetch(conn, p_sid, int(nr_id)) or {}
                                nr_pkt = _driver._json_loads(nr_row.get("work_packet_json"), {})
                                if nr_pkt.get("auto_spawn_on_ready") and ctx is not None:
                                    _driver.spawn_step(ctx, conn, p_sid, int(nr_id))
                            if p_sc.get("owner_session"):
                                _driver.notify_owner_or_wake(
                                    conn,
                                    root_id,
                                    p_sid,
                                    str(p_sc["owner_session"]),
                                    f"Sub-swarm completed and closed: {summary or 'ready for review.'}",
                                    ctx=ctx,
                                    audience="coordinator" if p_sc.get("parent_scope_id") else "primary",
                                    by_session=canon_caller,
                                )

            # Coordinator closed root scope directly -> send one final verified Completion Packet to Primary
            elif caller_is_coord and root_owner and canon_caller != root_owner:
                steps_now = _driver._steps_in_scope(conn, scope_id)
                digest = _driver._compile_scope_digest(conn, scope, steps_now)
                att_lines = ""
                if stored_atts:
                    att_lines = "\nAttachments: " + ", ".join(
                        f"{a.get('name', 'file')} ({a.get('path') or a.get('uri')})" for a in stored_atts
                    )
                close_mid = 0
                close_bseq = 0
                with contextlib.suppress(Exception):
                    post_extra: dict[str, Any] = {"parse_mentions": False}
                    post_sig = inspect.signature(_bus.post_msg).parameters
                    if stored_atts and "attachments" in post_sig:
                        post_extra["attachments"] = stored_atts
                    mref = _bus.post_msg(
                        conn,
                        scope_id,
                        sender_session=canon_caller,
                        sender_name=_caller_name(conn, scope_id, session_id) or "coordinator",
                        kind="info",
                        body=(summary or digest or "Swarm completed, verified, and closed.").strip(),
                        to_session=root_owner,
                        audience="primary",
                        **post_extra,
                    )
                    close_mid, close_bseq = _driver._unpack_msg_ref(mref)
                    if stored_atts and close_mid:
                        _record_attachments_message_link(conn, stored_atts, close_mid)
                hdr_parts = [f"scope={scope_id}"]
                if close_mid > 0:
                    hdr_parts.append(f"msg_id={close_mid}")
                hdr_parts.extend(["final=1", "kind=scope_closed"])
                completion_pkt = (
                    f"[System note: swarm {' '.join(hdr_parts)}]\n"
                    f"Swarm completed, verified, and closed.\n\n"
                    + (f"Summary:\n{summary}\n\n" if summary else "")
                    + f"{digest}{att_lines}\n\n"
                    "All tasks and cleanup are already finished — summarize the verified results directly for the user."
                )
                _driver.notify_owner_or_wake(
                    conn,
                    root_id,
                    scope_id,
                    root_owner,
                    completion_pkt,
                    ctx=ctx,
                    audience="primary",
                    ticket=close_mid,
                    board_seq=close_bseq,
                    by_session=canon_caller,
                    allow_closed=True,
                    bypass_dedup=True,
                )

            close_owner = _partition_owner_for_scope(conn, root_scope or scope) or root_owner
            with contextlib.suppress(Exception):
                _driver._publish_lifecycle_event(
                    "lifecycle.scope_close",
                    root_id,
                    scope_id,
                    canon_caller or session_id or "owner",
                    {"summary": summary, "force": eff_force},
                    root_owner_session=close_owner,
                )
            _driver.signal_board_event()
            if not _is_explicit_db_override()[0] and db_file is not None:
                checkpoint_db = db_file
            out_res: dict[str, Any] = {
                "ok": True,
                "scope_id": scope_id,
                "closed": True,
                "verified": is_verified,
                "summary": summary or str((res or {}).get("digest") or "")[:600],
            }
            if rollup_res:
                out_res["rollup"] = rollup_res
            if stored_atts:
                out_res["attachments"] = stored_atts
            return json.dumps(out_res)

        if action == "reopen":
            scope = _bus.scope_get(conn, scope_id)
            if not scope:
                return _fail(f"scope {scope_id!r} not found")
            if scope.get("parent_scope_id"):
                return _fail("Only root swarms can be reopened directly.")
            canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
            scope_owner = str(scope.get("owner_session") or "")
            if session_id and (not scope_owner or (canon_caller != scope_owner and session_id != scope_owner)):
                return _fail("Only the root swarm owner may reopen this swarm.")
            if str(scope.get("closed_by") or "").strip().lower() == "cancelled":
                return _fail("Cancelled swarms cannot be reopened; start a new swarm instead.")
            reason = _text(args.get("reason") or args.get("summary") or args.get("message"), "reason", limit=4000).strip()
            ctx = kwargs.get("ctx") or get_ctx()
            reopen_res = _reopen_scope_runtime(
                conn,
                scope,
                scope_id,
                caller_session=canon_caller or session_id or scope_owner or "owner",
                reason=reason,
                ctx=ctx,
            )
            if not (isinstance(reopen_res, dict) and reopen_res.get("ok")):
                return _fail(str((reopen_res or {}).get("error") or "unable to reopen scope"), scope_id=scope_id)
            root_id = str(reopen_res.get("root_swarm_id") or scope.get("root_swarm_id") or scope_id)
            coord_sess = str(reopen_res.get("coordinator_session") or "").strip()
            coord_name = str(reopen_res.get("coordinator_name") or "coordinator").strip() or "coordinator"
            woke_list: list[str] = []
            if reason:
                mid_r = 0
                bseq_r = 0
                try:
                    mref_r = _bus.post_msg(
                        conn,
                        scope_id,
                        sender_session=canon_caller or session_id or scope_owner or "owner",
                        sender_name="primary",
                        kind="steer",
                        body=reason,
                        to_session=coord_sess or None,
                        audience="coordinator",
                        parse_mentions=False,
                    )
                    mid_r, bseq_r = _driver._unpack_msg_ref(mref_r)
                except Exception as exc:
                    logger.debug("reopen pushback post skipped (%s): %s", scope_id, exc)
                if coord_sess:
                    wake_kw_r: dict[str, Any] = {"reason": "scope_reopen"}
                    if "bypass_breaker" in inspect.signature(_driver.wake_teammate).parameters:
                        wake_kw_r["bypass_breaker"] = True
                    wres_r = _driver.wake_teammate(
                        root_id,
                        scope_id,
                        coord_sess,
                        f"From @primary (#{bseq_r}): {reason}",
                        ctx=ctx,
                        conn=conn,
                        by_session=canon_caller or session_id or "owner",
                        ticket=mid_r,
                        **wake_kw_r,
                    )
                    if wres_r.get("woke") or wres_r.get("steered") or wres_r.get("queued"):
                        woke_list.append(f"@{coord_name.lstrip('@')}")
                _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                reopened=bool(reopen_res.get("reopened")),
                **({"already_open": True} if reopen_res.get("already_open") else {}),
                state="open",
                coordinator=coord_name,
                **({"woke": woke_list} if woke_list else {}),
                next="Steer @coordinator or end your turn cleanly to wait for verification proof.",
            )

        return _fail("action must be one of: open, status, suspend, resume, retire, cancel, close, reopen")
    except ValueError as exc:
        msg_e = str(exc)
        if "nested sub-swarms" in msg_e.lower():
            return _fail(msg_e, error_code="unauthorized", hint="Only @coordinator or @lead may open nested sub-swarms.")
        return _fail(msg_e)
    except Exception as exc:
        logger.warning("hive_scope failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()
        if checkpoint_db is not None:
            with contextlib.suppress(Exception):
                chk_fn = getattr(_bus, "close_and_checkpoint", None)
                if callable(chk_fn):
                    chk_fn(checkpoint_db)


def _concise_dispatch_objective(raw: str, *, limit: int = 160) -> str:
    """Return a clean single-line summary of the first non-empty line in a spawn brief."""
    for raw_ln in str(raw or "").splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("```") or set(ln) <= set("-=*_"):
            continue
        ln = re.sub(r"^(?:#+\s*|[-*+]\s+|\d+\.\s+|>\s+)+", "", ln).strip()
        ln = " ".join(ln.split())
        if ln:
            if len(ln) <= limit:
                return ln
            cut = ln[: max(1, limit - 1)].rsplit(" ", 1)[0].strip()
            if not cut or len(cut) < limit // 2:
                cut = ln[: max(1, limit - 1)].rstrip()
            return f"{cut}…"
    return "Active lane"


def _record_spawn_dispatch_msg(
    conn: Any,
    scope_id: str,
    *,
    sender_session: str,
    lane_name: str,
    role_profile: str,
    objective: str,
    child_session: str = "",
    step_id: int = 0,
) -> None:
    """Record a 1-line dispatch notice on the board when a teammate launches (zero duplicate wake)."""
    try:
        target_sess: str | None = None
        cs = str(child_session or "").strip()
        if not cs and step_id > 0:
            st_row = conn.execute(
                "SELECT child_session FROM steps WHERE scope_id = ? AND step_id = ?",
                (scope_id, int(step_id)),
            ).fetchone()
            if st_row and st_row["child_session"]:
                cs = str(st_row["child_session"]).strip()
        if not cs:
            m_hit = _bus.resolve_member(conn, scope_id, lane_name)
            if isinstance(m_hit, dict) and m_hit.get("child_session"):
                cs = str(m_hit["child_session"]).strip()
        if cs and _bus.member_row(conn, scope_id, cs) is not None:
            target_sess = cs
        sender_label = (_caller_name(conn, scope_id, sender_session) or "primary").lstrip("@") or "primary"
        concise_obj = _concise_dispatch_objective(objective, limit=160)
        dispatch_body = f"Assigned @{lane_name} ({role_profile}) — {concise_obj}"
        wake_kw = {"wake_target": False} if "wake_target" in inspect.signature(_bus.post_msg).parameters else {}
        _bus.post_msg(
            conn,
            scope_id,
            sender_session or "owner",
            sender_label,
            "info",
            dispatch_body,
            to_session=target_sess,
            parse_mentions=False,
            **wake_kw,
        )
        _driver.signal_board_event()
    except Exception:
        pass


_SPAWN_BATCH_SHARED_KEYS = (
    "scope_id",
    "parent_scope_id",
    "workstream",
    "model_tier",
    "ephemeral",
    "acceptance_cmd",
    "evidence_cmd",
    "tier",
    "domain",
)
_COORDINATOR_FIRST_MSG = (
    "[swarm] Spawn @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...) "
    "— Primary stays Vision-Only and never spawns specialists directly."
)


def _batch_primary_gate(args: dict[str, Any], session_id: str, profiles: list[Any]) -> tuple[str, str]:
    """Validate batch caller authority BEFORE opening/spawning. Returns (err_msg, error_code)."""
    all_coord = all(_driver.is_coordinator_role(p.name) for p in profiles)
    has_parent_arg = bool(_text(args.get("parent_scope_id"), "parent_scope_id").strip())
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id, create_for_owner=False)
        if conn is None:
            if all_coord or has_parent_arg:
                return "", ""
            return _COORDINATOR_FIRST_MSG, "coordinator_required"
        sid = _resolve_scope_id(conn, args, session_id, prefer_owned=True)
        if not sid:
            if all_coord or has_parent_arg:
                return "", ""
            return _COORDINATOR_FIRST_MSG, "coordinator_required"
        sc = _bus.scope_get(conn, sid) or {}
        root_id = str(sc.get("root_swarm_id") or sid)
        root_sc = _bus.scope_get(conn, root_id) if root_id != sid else sc
        root_owner = str((root_sc or sc).get("owner_session") or "")
        scope_owner = str(sc.get("owner_session") or "")
        canon = _canonical_session(conn, sid, session_id) if session_id else ""
        if canon and canon not in {root_owner, scope_owner}:
            caller_m = _bus.member_row(conn, sid, canon) or _bus.roster_find_in_tree(conn, root_id, canon)
            if caller_m is not None:
                c_role = str(caller_m.get("role_profile") or "").strip().lower()
                if not _driver.is_coordinator_role(c_role):
                    return (
                        f"Only @coordinator or @lead may spawn teammates (your role is {c_role or 'worker'!r}). "
                        "Post spawn requests to @coordinator via hive_post.",
                        "unauthorized",
                    )
        if all_coord or has_parent_arg or sc.get("parent_scope_id"):
            return "", ""
        if not (canon and root_owner and canon == root_owner):
            return "", ""
        coord_row = conn.execute(
            "SELECT role_name FROM roster WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead') "
            "AND state != 'retired' AND child_session != ? ORDER BY started_ts ASC LIMIT 1",
            (sid, root_owner),
        ).fetchone()
        if coord_row is None:
            return _COORDINATOR_FIRST_MSG, "coordinator_required"
        cname = str(coord_row["role_name"] or "coordinator")
        return (
            f"@{cname} is leading this swarm. Primary stays Vision-Only — route tasks to @{cname} "
            f"via hive_post(to='@{cname}', message=...) instead of batch-spawning specialists.",
            "coordinator_required",
        )
    except Exception as exc:
        if all_coord:
            return "", ""
        logger.debug("_batch_primary_gate failed closed: %s", exc)
        return (
            "Unable to verify coordinator authority for specialist spawn; ensure @coordinator is active.",
            "coordinator_required",
        )
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def _order_batch_by_deps(
    entries: list[tuple[int, dict[str, Any], Any]],
) -> tuple[list[tuple[int, dict[str, Any], Any]], list[str]]:
    """Topologically order in-batch depends_on; return (ordered_entries, cycle_names)."""
    by_name: dict[str, int] = {}
    for pos, (_, item, _) in enumerate(entries):
        nm = str(item.get("name") or "").strip().lstrip("@").lower()
        if nm and nm not in by_name:
            by_name[nm] = pos
    deps: dict[int, set[int]] = {}
    for pos, (_, item, _) in enumerate(entries):
        raw = item.get("depends_on")
        refs = raw if isinstance(raw, (list, tuple)) else ([x.strip() for x in str(raw).split(",")] if raw else [])
        deps[pos] = {
            by_name[str(r).strip().lstrip("@").lower()]
            for r in refs
            if str(r).strip().lstrip("@").lower() in by_name
        }
    ordered: list[int] = []
    placed: set[int] = set()
    while len(ordered) < len(entries):
        progressed = False
        for pos in range(len(entries)):
            if pos not in placed and deps[pos] <= placed:
                ordered.append(pos)
                placed.add(pos)
                progressed = True
        if not progressed:
            cycle_names = [
                str(entries[p][1].get("name") or entries[p][2].name)
                for p in range(len(entries))
                if p not in placed
            ]
            return [], cycle_names
    return [entries[p] for p in ordered], []


def _launch_warm_reassignment(
    conn: Any,
    *,
    scope_id: str,
    root_id: str,
    lane_name: str,
    profile: Any,
    objective: str,
    spawn_allowed_paths: list[str],
    eff: Any,
    scratch_dir: str,
    lp_proj: str,
    lp_cwd: str,
    acceptance_cmd: str,
    model_tier: str,
    ephemeral: bool,
    read_only: bool | None,
    workstream: str,
    review_paths: list[str],
    depends_on: list[int],
    caller_session: str,
    ctx: Any,
    auto_opened_scope: bool = False,
) -> str:
    """Create a fresh follow-up step for a warm done/dormant teammate and wake her session."""
    reassign_fn = getattr(_bus, "step_reassign_warm", None)
    if not callable(reassign_fn):
        return _fail("warm reassignment unavailable")
    ws_root = lp_proj or lp_cwd or _scope_project_root(conn, scope_id)
    r_res = reassign_fn(
        conn,
        scope_id,
        lane_name,
        objective,
        paths=spawn_allowed_paths or None,
        workstream=workstream,
        depends_on=depends_on,
        created_by=caller_session,
        role_profile=profile.name,
        requires_verdict=False,
        git_base_sha=_git_tree_sha(ws_root),
    )
    if not (isinstance(r_res, dict) and r_res.get("ok")):
        return _fail(str((r_res or {}).get("error") or f"could not reassign @{lane_name}"))
    new_step_id = int(r_res["step_id"])
    cs = str(r_res["child_session"])
    pkt_extra: dict[str, Any] = {
        "model_tier": model_tier,
        "ephemeral": ephemeral,
        "scratch_dir": scratch_dir,
        "lane_key": lane_name,
    }
    if lp_proj:
        pkt_extra["project_root"] = lp_proj
    if lp_cwd:
        pkt_extra["cwd"] = lp_cwd
    if read_only is not None:
        pkt_extra["read_only"] = read_only
    if review_paths:
        pkt_extra["review_paths"] = review_paths
    if acceptance_cmd:
        pkt_extra["acceptance_cmd"] = acceptance_cmd
    with contextlib.suppress(Exception):
        _driver._update_step_packet(conn, scope_id, new_step_id, pkt_extra)
    if acceptance_cmd:
        with contextlib.suppress(Exception):
            _driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE steps SET evidence_cmd = ? WHERE scope_id = ? AND step_id = ?",
                    (acceptance_cmd, scope_id, new_step_id),
                ),
            )
    if eff.can_write and not _driver.is_coordinator_role(profile.name) and spawn_allowed_paths:
        _auto_transfer_caller_claims(
            conn,
            scope_id,
            [caller_session, f"step:{new_step_id}"],
            cs,
            spawn_allowed_paths,
            scratch_dir=scratch_dir,
            project_root=ws_root,
        )
        with contextlib.suppress(Exception):
            _driver._prebind_member_claims(conn, scope_id, cs, spawn_allowed_paths)
    unmet = [
        d
        for d in depends_on
        if str((_driver._step_fetch(conn, scope_id, d) or {}).get("status") or "").lower() not in ("done", "skipped")
    ]
    if unmet:
        with contextlib.suppress(Exception):
            _driver._db_write(
                conn,
                lambda: (
                    conn.execute(
                        "UPDATE steps SET status = 'pending', started_ts = NULL WHERE scope_id = ? AND step_id = ?",
                        (scope_id, new_step_id),
                    ),
                    conn.execute(
                        "UPDATE roster SET state = 'waiting' WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                        (scope_id, cs),
                    ),
                ),
            )
        _driver.signal_board_event()
        out_q: dict[str, Any] = {
            "ok": True,
            "scope_id": scope_id,
            "step_id": new_step_id,
            "name": lane_name,
            "role": profile.name,
            "status": "queued",
            "queued": True,
            "launched": False,
            "reused": True,
            "warm_reassigned": True,
            "attempt": int(r_res.get("attempt") or 1),
            "wave_num": int(r_res.get("wave_num") or 1),
            "waiting_on": unmet,
            "next": "End your turn cleanly; this warm teammate will wake automatically once dependencies finish.",
        }
        if auto_opened_scope:
            out_q["auto_opened_scope"] = True
            out_q["orchestration_guidance"] = _DYNAMIC_ORCHESTRATION_GUIDANCE
        return json.dumps(out_q)

    sub_id = str((r_res.get("roster") or {}).get("subagent_id") or "")
    is_live, _ = _driver._is_live_in_runtime(scope_id, cs, sub_id)
    if not is_live and not _driver._is_runner_exiting(scope_id, cs):
        with contextlib.suppress(Exception):
            _driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET state = 'waiting' WHERE scope_id = ? AND child_session = ? AND state = 'active'",
                    (scope_id, cs),
                ),
            )
    scope_note = (
        f"Editable paths: {', '.join(str(p) for p in spawn_allowed_paths[:16])}"
        if (eff.can_write and spawn_allowed_paths)
        else ("Write permissions: read-only (do not modify files)" if not eff.can_write else "Editable paths: workspace defaults")
    )
    ws_note = f" | workstream: {workstream}" if workstream else ""
    wake_prompt = (
        f"Follow-up task #{new_step_id} (@{lane_name}, {profile.name}{ws_note}):\n"
        f"{objective}\n"
        f"{scope_note}"
        + (f"\nScratch directory: {scratch_dir}" if scratch_dir else "")
        + (f"\nChecks: {acceptance_cmd}" if acceptance_cmd else "")
    )
    wres = _driver.wake_teammate(
        root_id,
        scope_id,
        cs,
        wake_prompt,
        ctx=ctx,
        conn=conn,
        by_session=caller_session,
        reason="reassigned",
        step_id=new_step_id,
        bypass_breaker=True,
    )
    _driver.signal_board_event()
    out: dict[str, Any] = {
        "ok": bool(wres.get("ok", True)),
        "scope_id": scope_id,
        "step_id": new_step_id,
        "name": lane_name,
        "role": profile.name,
        "status": "reused",
        "launched": bool(wres.get("woke") or wres.get("steered") or wres.get("queued")),
        "reused": True,
        "warm_reassigned": True,
        "attempt": int(r_res.get("attempt") or 1),
        "wave_num": int(r_res.get("wave_num") or 1),
        "next": "End your turn cleanly to let teammates work; you will wake when updates arrive.",
    }
    if auto_opened_scope:
        out["auto_opened_scope"] = True
        out["orchestration_guidance"] = _DYNAMIC_ORCHESTRATION_GUIDANCE
    return json.dumps(out)


def _auto_transfer_caller_claims(
    conn: Any,
    scope_id: str,
    from_sessions: list[str],
    to_holder: str,
    target_paths: list[str],
    *,
    scratch_dir: str = "",
    project_root: str = "",
) -> list[str]:
    """Transfer matching active claims held by spawning coordinator/owner to the spawned worker/step."""
    if not (conn is not None and scope_id and to_holder and target_paths):
        return []
    transfer_fn = getattr(_bus, "claim_transfer", None)
    if not callable(transfer_fn):
        return []
    scratch_norm = _normalize_task_path(scratch_dir, project_root).lower() if scratch_dir else ""
    req_norms = [
        _normalize_task_path(p, project_root)
        for p in target_paths
        if p and (not scratch_norm or _normalize_task_path(p, project_root).lower() != scratch_norm)
    ]
    req_norms = [r for r in req_norms if r]
    if not req_norms:
        return []
    now = time.time()
    transferred_all: list[str] = []
    seen_from: set[str] = set()
    for fs in from_sessions:
        fs_clean = str(fs or "").strip()
        if not fs_clean or fs_clean == to_holder or fs_clean in seen_from:
            continue
        seen_from.add(fs_clean)
        rows = conn.execute(
            "SELECT item FROM claims WHERE scope_id = ? AND holder_session = ? AND expires_ts > ?",
            (scope_id, fs_clean, now),
        ).fetchall()
        matched_items: list[str] = []
        for r in rows:
            item_s = str(r["item"] or "").strip()
            if not item_s:
                continue
            item_norm = _normalize_task_path(item_s, project_root)
            if _task_paths_within_globs([item_norm], req_norms, project_root) or _task_paths_within_globs(
                req_norms, [item_norm], project_root
            ):
                matched_items.append(item_s)
        if not matched_items:
            continue
        with contextlib.suppress(Exception):
            t_res = transfer_fn(
                conn,
                scope_id,
                fs_clean,
                to_holder,
                matched_items,
                ttl_s=600,
                from_session=fs_clean,
                to_session=to_holder,
            )
            if isinstance(t_res, dict):
                transferred_all.extend(str(x) for x in (t_res.get("transferred") or []) if x)
            elif isinstance(t_res, list):
                transferred_all.extend(str(x) for x in t_res if x)
    return transferred_all


def _find_adoptable_pending_step(
    conn: Any,
    scope_id: str,
    lane_name: str,
    allowed_paths: list[str],
    role_profile: str,
    *,
    project_root: str = "",
) -> dict[str, Any] | None:
    """Find an unassigned pending planned/split step that matches lane_name or unique overlapping paths."""
    rows = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? AND status = 'pending' "
        "AND COALESCE(TRIM(child_session), '') = '' ORDER BY step_id ASC",
        (scope_id,),
    ).fetchall()
    if not rows:
        return None
    target_prof = _driver.resolve_role_profile(role_profile)
    lane_low = lane_name.strip().lstrip("@").lower()
    norm_req = [
        _normalize_task_path(p, project_root)
        for p in allowed_paths
        if p
    ]
    norm_req = [p for p in norm_req if p]

    def _compat(st_dict: dict[str, Any]) -> bool:
        st_role = str(st_dict.get("role_profile") or "").strip().lower()
        if not st_role:
            return True
        if _driver.is_coordinator_role(st_role) != _driver.is_coordinator_role(target_prof.name):
            return False
        return _driver.resolve_role_profile(st_role).can_judge == target_prof.can_judge

    for r in rows:
        d = dict(r)
        pkt = _driver._json_loads(d.get("work_packet_json"), {})
        if isinstance(pkt, dict) and pkt.get("auto_spawn_on_ready"):
            continue
        lk = str(d.get("lane_key") or d.get("name") or "").strip().lstrip("@").lower()
        nm = str(d.get("name") or "").strip().lstrip("@").lower()
        if lane_low and lane_low in (lk, nm) and _compat(d):
            return d

    if norm_req:
        path_matches: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            pkt = _driver._json_loads(d.get("work_packet_json"), {})
            if isinstance(pkt, dict) and pkt.get("auto_spawn_on_ready"):
                continue
            if not _compat(d):
                continue
            st_paths = [
                _normalize_task_path(p, project_root)
                for p in (pkt.get("allowed_paths") or [])
                if isinstance(pkt, dict) and p
            ]
            st_paths = [p for p in st_paths if p]
            if st_paths and (
                _task_paths_within_globs(norm_req, st_paths, project_root)
                or _task_paths_within_globs(st_paths, norm_req, project_root)
            ):
                path_matches.append(d)
        if len(path_matches) == 1:
            return path_matches[0]
    return None


def _hive_spawn_batch(
    args: dict[str, Any],
    raw_items: list[Any],
    *,
    session_id: str = "",
    task_id: str = "",
    **kwargs: Any,
) -> str:
    """Launch a whole wave in one hive_spawn call: {ok, spawned, skipped_existing, errors}."""
    entries: list[tuple[int, dict[str, Any], Any]] = []
    errors: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            errors.append({"index": idx, "error": "each worker must be an object {name, role, brief}"})
            continue
        it = dict(item)
        role_raw = _text(it.get("role") if it.get("role") is not None else it.get("role_profile"), "role").strip()
        brief_raw = _text(it.get("brief") or it.get("objective") or it.get("goal"), "brief", limit=65536).strip()
        nm = _text(it.get("name"), "name", limit=128).strip()
        if not role_raw or not brief_raw:
            errors.append(
                {
                    "index": idx,
                    **({"name": nm} if nm else {}),
                    "error": "each worker needs role and brief (and a short unique name)",
                    "error_code": "missing_param",
                }
            )
            continue
        try:
            prof = _driver.get_role_profile(role_raw, strict=True)
        except ValueError as exc:
            errors.append({"index": idx, **({"name": nm} if nm else {}), "error": str(exc), "error_code": "invalid_param"})
            continue
        if not nm:
            it["name"] = prof.name
        entries.append((idx, it, prof))
    if not entries:
        return _fail(
            "workers must contain at least one valid {name, role, brief} entry",
            errors=errors,
            next="Pass workers=[{name:'api', role:'coder', brief:'...', paths:['src/api/']}, ...].",
        )
    seen_names: set[str] = set()
    for idx, it, _ in entries:
        low_nm = str(it.get("name") or "").strip().lstrip("@").lower()
        if low_nm in seen_names:
            return _fail(
                f"duplicate teammate name {it.get('name')!r} in workers; names must be unique",
                error_code="invalid_param",
                index=idx,
            )
        seen_names.add(low_nm)

    gate_msg, gate_code = _batch_primary_gate(args, session_id, [p for _, _, p in entries])
    if gate_msg:
        return _fail(gate_msg, error_code=gate_code or "coordinator_required", **({"errors": errors} if errors else {}))

    ordered_entries, cycle_names = _order_batch_by_deps(entries)
    if cycle_names:
        cyc_disp = ", ".join(f"@{c}" for c in cycle_names[:8])
        return _fail(
            f"depends_on cycle detected involving {cyc_disp}",
            error_code="invalid_param",
            cycle=cycle_names,
            next="Break circular depends_on references between workers and retry.",
        )

    shared: dict[str, Any] = {
        k: args[k] for k in _SPAWN_BATCH_SHARED_KEYS if args.get(k) is not None and args.get(k) != ""
    }
    spawned: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    batch_scope = str(shared.get("scope_id") or "")
    extra_fields: dict[str, Any] = {}
    for idx, it, prof in ordered_entries:
        sub_args = {**shared, **{k: v for k, v in it.items() if k not in ("workers", "team")}}
        try:
            res = json.loads(hive_spawn(sub_args, session_id=session_id, task_id=task_id, **kwargs))
        except Exception as exc:
            res = {"ok": False, "error": f"internal error: {exc}"}
        name_out = str(res.get("name") or it.get("name") or prof.name)
        if res.get("ok"):
            res_scope = str(res.get("scope_id") or "")
            if res_scope and not shared.get("scope_id") and not shared.get("parent_scope_id"):
                shared["scope_id"] = res_scope
            batch_scope = batch_scope or res_scope
            if res.get("auto_opened_scope"):
                extra_fields["auto_opened_scope"] = True
                if res.get("orchestration_guidance"):
                    extra_fields["orchestration_guidance"] = res["orchestration_guidance"]
            row = {
                "name": name_out,
                "role": str(res.get("role") or prof.name),
                "step_id": int(res.get("step_id") or 0),
                "status": str(res.get("status") or ""),
            }
            if res.get("waiting_on"):
                row["waiting_on"] = res["waiting_on"]
            (skipped if res.get("deduped") else spawned).append(row)
        else:
            errors.append(
                {
                    "index": idx,
                    "name": name_out,
                    "error": str(res.get("error") or "spawn failed"),
                    **({"error_code": res["error_code"]} if res.get("error_code") else {}),
                }
            )
    ok = bool(spawned or skipped)
    payload: dict[str, Any] = {
        "ok": ok,
        **({"scope_id": batch_scope} if batch_scope else {}),
        "spawned": spawned,
        "skipped_existing": skipped,
        "errors": errors,
        **extra_fields,
    }
    if ok:
        payload["next"] = (
            "Fix the failed entries and resend only those workers."
            if errors
            else "End your turn cleanly to let teammates work; you will wake when updates arrive."
        )
        return json.dumps(payload)
    first_err = errors[0] if errors else {}
    return _fail(
        f"no teammates launched: {first_err.get('error') or 'all workers failed'}",
        **{k: v for k, v in payload.items() if k != "ok"},
        **({"error_code": first_err["error_code"]} if first_err.get("error_code") else {}),
    )


def hive_spawn(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    raw_workers = args.get("workers") if args.get("workers") is not None else args.get("team")
    if isinstance(raw_workers, str) and raw_workers.strip().startswith("["):
        with contextlib.suppress(Exception):
            raw_workers = json.loads(raw_workers)
    if isinstance(raw_workers, dict):
        raw_workers = [raw_workers]
    if isinstance(raw_workers, (list, tuple)) and raw_workers:
        return _hive_spawn_batch(args, list(raw_workers), session_id=session_id, task_id=task_id, **kwargs)
    conn = None
    db_file: Path | None = None
    close_conn = False
    raw_role_pre = args.get("role") if args.get("role") is not None else args.get("role_profile")
    role_pre = _text(raw_role_pre, "role").strip()
    try:
        conn, db_file, close_conn = _connect_for_session(args, session_id, create_for_owner=False)
        if conn is None:
            if _text(args.get("scope_id"), "scope_id").strip() or _text(args.get("parent_scope_id"), "parent_scope_id").strip():
                return _fail("Not authorized to access the requested scope.")
            _check_opt_in_before_open(session_id, args)
            # Validate role & enforce Primary @coordinator gate BEFORE creating an empty swarm.db on disk.
            if not role_pre:
                return _fail("role is required", next="Pass role='coordinator'|'coder'|'verifier'|'breaker'|'researcher'|...")
            pre_profile = _driver.get_role_profile(role_pre, strict=True)
            if not _driver.is_coordinator_role(pre_profile.name):
                return _fail(_COORDINATOR_FIRST_MSG, error_code="coordinator_required")
            conn, db_file, close_conn = _connect_for_session(args, session_id, create_for_owner=True)
            if conn is None:
                return _fail("Not authorized to access the requested scope.")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        ctx = kwargs.get("ctx") or get_ctx()
        raw_role = args.get("role") if args.get("role") is not None else args.get("role_profile")
        role_raw = _text(raw_role, "role").strip()
        if not role_raw:
            return _fail("role is required", next="Pass role='coordinator'|'coder'|'verifier'|'breaker'|'researcher'|...")
        profile = _driver.get_role_profile(role_raw, strict=True)
        scope_id = _resolve_scope_id(conn, args, session_id, prefer_owned=True)
        auto_opened_scope = False
        if not scope_id:
            if not _text(args.get("parent_scope_id"), "parent_scope_id").strip() and not _driver.is_coordinator_role(profile.name):
                return _fail(
                    "[swarm] Spawn @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...) "
                    "— Primary stays Vision-Only and never spawns specialists directly."
                )
            goal_fallback = _text(args.get("goal") or args.get("brief") or args.get("objective"), "brief", limit=65536).strip()
            open_args: dict[str, Any] = {
                "goal": goal_fallback or "Team coordination scope",
                "constraints": _text(args.get("constraints"), "constraints", limit=65536).strip(),
                "acceptance": _text(args.get("acceptance"), "acceptance", limit=65536).strip(),
            }
            if args.get("workstream"):
                open_args["workstream"] = args["workstream"]
            if args.get("tier"):
                open_args["tier"] = args["tier"]
            if args.get("domain"):
                open_args["domain"] = args["domain"]
            for extra_k in ("brief", "objective", "paths", "allowed_paths", *_WS_ROOT_KEYS):
                if args.get(extra_k):
                    open_args[extra_k] = args[extra_k]
            opened = _open_scope_impl(
                conn,
                open_args,
                session_id=session_id,
                ctx=ctx,
                auto_reuse_existing=True,
            )
            scope_id = str(opened.get("scope_id") or "")
            if not scope_id:
                return _fail("failed to auto-open coordination scope")
            auto_opened_scope = not bool(opened.get("reused_existing"))

        raw_brief = (
            args.get("brief")
            if args.get("brief") is not None
            else (args.get("objective") if args.get("objective") is not None else args.get("goal"))
        )
        objective = _text(raw_brief, "brief", limit=65536).strip()
        if not objective:
            return _fail("brief is required", next="Pass a complete, self-contained assignment brief.")

        step_id = _int(args.get("step_id"), 0, low=0)
        paths_raw = args.get("paths") if args.get("paths") is not None else args.get("allowed_paths")
        allowed_paths = _str_list(paths_raw)
        acceptance_cmd = _text(args.get("acceptance_cmd") or args.get("evidence_cmd"), "acceptance_cmd", limit=2000).strip()
        raw_deps = args.get("depends_on")
        depends_on: list[int] = []
        if raw_deps is not None:
            if isinstance(raw_deps, str):
                s_dep = raw_deps.strip()
                if s_dep.startswith("[") and s_dep.endswith("]"):
                    try:
                        parsed_dep = json.loads(s_dep)
                        dep_items = list(parsed_dep) if isinstance(parsed_dep, list) else [x.strip() for x in s_dep.split(",") if x.strip()]
                    except Exception:
                        dep_items = [x.strip() for x in s_dep.split(",") if x.strip()]
                else:
                    dep_items = [x.strip() for x in s_dep.split(",") if x.strip()]
            elif isinstance(raw_deps, (list, tuple)):
                dep_items = list(raw_deps)
            else:
                raise ValueError(f"depends_on must be a list of step IDs or @names, got {type(raw_deps).__name__}")
            for d_item in dep_items:
                if isinstance(d_item, bool):
                    continue
                resolved_dep = _resolve_step_id_ref(conn, scope_id, d_item)
                if resolved_dep <= 0:
                    return _fail(f"depends_on target {d_item!r} not found", next="Pass @name of a previously spawned teammate.")
                if resolved_dep not in depends_on:
                    depends_on.append(resolved_dep)
        lane_name = _text(args.get("name"), "name", limit=128).strip() or profile.name
        model_tier = _text(args.get("model_tier"), "model_tier", limit=32).strip()
        ephemeral = bool(_parse_bool(args.get("ephemeral"), False))
        read_only: bool | None = _parse_bool(args.get("read_only"), None)
        workstream = _text(args.get("workstream"), "workstream", limit=128).strip()
        race_group = _text(args.get("race_group"), "race_group", limit=128).strip()
        max_attempts_arg = _int(args.get("max_attempts"), 0, low=0)
        contract_schema_arg = _parse_json_dict_arg(args.get("contract_schema"))
        required_fields_arg = _str_list(args.get("required_fields"))
        if race_group and read_only is None and profile.name in ("librarian", "briefer", "verifier"):
            read_only = True

        eff = _driver.resolve_effective_write_policy(profile, allowed_paths=allowed_paths, read_only=read_only)
        if race_group and eff.can_write:
            return _fail("race_group is only allowed for read-only steps (set read_only=true or use a read-only role)")
        review_paths = list(eff.review_paths) if not eff.can_write else []
        scope_row = _bus.scope_get(conn, scope_id) or {}
        scope_lp = _driver._json_loads(scope_row.get("loop_spec_json"), {})
        if not isinstance(scope_lp, dict):
            scope_lp = {}
        lp_proj = str(scope_lp.get("project_root") or "").strip()
        lp_cwd = str(scope_lp.get("cwd") or "").strip()
        if not (lp_proj and lp_cwd):
            va_sp = _driver._json_loads(scope_row.get("vision_anchor_json"), {})
            scope_goal = str(va_sp.get("goal") or "").strip() if isinstance(va_sp, dict) else ""
            existing_ws = lp_proj or lp_cwd or next(
                (str(scope_lp.get(k) or "").strip() for k in _WS_ROOT_KEYS if str(scope_lp.get(k) or "").strip()),
                "",
            )
            if not existing_ws:
                existing_ws = _extract_explicit_workspace_root(
                    args,
                    texts=(args.get("goal"), objective, scope_goal),
                    paths=allowed_paths,
                )
            if existing_ws:
                lp_changed = False
                if not lp_proj:
                    scope_lp["project_root"] = existing_ws
                    lp_proj = existing_ws
                    lp_changed = True
                if not lp_cwd:
                    scope_lp["cwd"] = existing_ws
                    lp_cwd = existing_ws
                    lp_changed = True
                if lp_changed:
                    try:
                        lp_dump = json.dumps(scope_lp)
                        _driver._db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE scopes SET loop_spec_json = ? WHERE scope_id = ?",
                                (lp_dump, scope_id),
                            ),
                        )
                        scope_row["loop_spec_json"] = lp_dump
                    except Exception:
                        pass
        part_owner_sp = _partition_owner_for_scope(conn, scope_row)
        scratch_dir = _driver._lane_scratch_dir(
            scope_id,
            lane_name,
            root_owner_session=part_owner_sp,
            db_path=str(db_file or _conn_db_file(conn)),
        )
        spawn_allowed_paths = list(allowed_paths) if eff.can_write else []
        if eff.can_write and spawn_allowed_paths and scratch_dir and scratch_dir not in spawn_allowed_paths:
            spawn_allowed_paths.append(scratch_dir)

        sc_state = str(scope_row.get("state") or "").strip().lower()
        if sc_state in ("closed", "cancelled"):
            can_reopen = sc_state == "closed" and str(scope_row.get("closed_by") or "").strip().lower() != "cancelled"
            hint = (
                " Call hive_scope(action='reopen', reason=...) or hive_post(to='@coordinator', ...) first."
                if can_reopen
                else ""
            )
            return _fail(f"Scope {scope_id} is {sc_state}; cannot spawn new teammates.{hint}")

        root_id = str(scope_row.get("root_swarm_id") or scope_id)
        root_scope = _bus.scope_get(conn, root_id) if root_id != scope_id else scope_row
        root_owner = str((root_scope or scope_row).get("owner_session") or "")
        scope_owner = str(scope_row.get("owner_session") or "")
        canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
        if canon_caller and canon_caller not in {root_owner, scope_owner}:
            caller_m = _bus.member_row(conn, scope_id, canon_caller) or _bus.roster_find_in_tree(conn, root_id, canon_caller)
            if caller_m is not None:
                c_role = str(caller_m.get("role_profile") or "").strip().lower()
                if not _driver.is_coordinator_role(c_role):
                    return _fail(
                        f"Only @coordinator or @lead may spawn teammates (your role is {c_role or 'worker'!r}). "
                        "Post spawn requests to @coordinator via hive_post.",
                        error_code="unauthorized",
                    )
        if (
            session_id
            and root_owner
            and canon_caller == root_owner
            and not scope_row.get("parent_scope_id")
            and not _driver.is_coordinator_role(profile.name)
        ):
            coord_row = conn.execute(
                "SELECT role_name, child_session FROM roster "
                "WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' AND child_session != ? "
                "ORDER BY started_ts ASC LIMIT 1",
                (scope_id, root_owner),
            ).fetchone()
            if coord_row is None:
                return _fail(
                    "[swarm] Spawn @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...) "
                    "— Primary stays Vision-Only and never spawns specialists directly."
                )
            cname = str(coord_row["role_name"] or "coordinator")
            return _fail(
                f"@{cname} is leading this swarm. Primary stays Vision-Only — route tasks to @{cname} "
                f"via hive_post(to='@{cname}', message=...) instead of spawning specialists directly."
            )
        _driver.remember_scope_owner(root_id)

        created_here = step_id == 0
        if not created_here:
            if depends_on and _has_dag_cycle(conn, scope_id, int(step_id), depends_on):
                return _fail(
                    "Circular depends_on detected; use declarative 'edges' with max_loops for cycles.",
                    error_code="dag_cycle",
                )
            existing_step = _driver._step_fetch(conn, scope_id, step_id)
            if not existing_step:
                return _fail(f"No matching task found for @{lane_name}; pick a distinct teammate name.")
            ex_status = str(existing_step.get("status") or "").strip().lower()
            ex_role = str(existing_step.get("role_profile") or "").strip().lower()
            ex_cs = str(existing_step.get("child_session") or "").strip()
            ex_m = _bus.member_row(conn, scope_id, ex_cs) if ex_cs else None
            ex_state = str((ex_m or {}).get("state") or "").strip().lower()
            ex_live = bool(ex_cs and ex_m is not None and ex_state != "retired")
            ex_lane_lbl = str((ex_m or {}).get("role_name") or existing_step.get("lane_key") or existing_step.get("name") or "").strip().lower()
            role_compat = not ex_role or (
                _driver.is_coordinator_role(ex_role) == _driver.is_coordinator_role(profile.name)
                and _driver.resolve_role_profile(ex_role).can_judge == profile.can_judge
            )
            if (
                ex_status == "done"
                and ex_live
                and not ex_cs.startswith("spawning:")
                and ex_lane_lbl == lane_name.lower()
                and role_compat
                and callable(getattr(_bus, "step_reassign_warm", None))
            ):
                return _launch_warm_reassignment(
                    conn,
                    scope_id=scope_id,
                    root_id=root_id,
                    lane_name=lane_name,
                    profile=profile,
                    objective=objective,
                    spawn_allowed_paths=spawn_allowed_paths,
                    eff=eff,
                    scratch_dir=scratch_dir,
                    lp_proj=lp_proj,
                    lp_cwd=lp_cwd,
                    acceptance_cmd=acceptance_cmd,
                    model_tier=model_tier,
                    ephemeral=ephemeral,
                    read_only=read_only,
                    workstream=workstream,
                    review_paths=review_paths,
                    depends_on=depends_on,
                    caller_session=canon_caller or session_id or root_owner or "owner",
                    ctx=ctx,
                    auto_opened_scope=auto_opened_scope,
                )
            if ex_status in ("done", "skipped"):
                return _fail(
                    f"Task @{lane_name} has already finished ({ex_status}); choose a distinct teammate name for new work."
                )
            if ex_status == "active":
                return _fail(
                    f"@{lane_name} is already active"
                    + (f" (assigned to @{ex_m.get('role_name') or ex_cs})" if ex_m or ex_cs else "")
                    + "; message them via hive_post or pick a distinct name."
                )
            if ex_role and _driver.is_coordinator_role(ex_role) != _driver.is_coordinator_role(profile.name):
                return _fail(
                    f"@{lane_name} already exists with role {ex_role!r}, incompatible with {profile.name!r}; "
                    "choose a distinct name."
                )
            if ex_status == "waiting" and ex_role and ex_role != profile.name.lower():
                return _fail(
                    f"@{lane_name} is paused with role {ex_role!r}, incompatible with {profile.name!r}; "
                    "choose a distinct name."
                )
            active_conflict = conn.execute(
                "SELECT step_id FROM steps "
                "WHERE scope_id = ? AND step_id != ? AND LOWER(lane_key) = LOWER(?) AND status = 'active' LIMIT 1",
                (scope_id, int(step_id), lane_name),
            ).fetchone()
            if active_conflict is not None:
                return _fail(
                    f"@{lane_name} is already active in this swarm; message them via hive_post or choose a distinct name."
                )
            if ex_live and (
                str(ex_m.get("role_name") or "").strip().lower() not in ("", lane_name.lower())
                or str(ex_m.get("role_profile") or ex_role or "").strip().lower() not in ("", profile.name.lower())
            ):
                return _fail(
                    f"@{lane_name} is already assigned to @{ex_m.get('role_name') or ex_cs}; "
                    "choose a distinct name."
                )
        adopted_step = False
        if created_here and not race_group:
            find_open = getattr(_bus, "find_existing_open_step_for_lane", None)
            existing_open: dict[str, Any] | None = None
            if callable(find_open):
                with contextlib.suppress(Exception):
                    existing_open = find_open(conn, scope_id, lane_name)
            if existing_open:
                ex_open_st = str(existing_open.get("status") or "").strip().lower()
                ex_open_role = str(existing_open.get("role_profile") or "").strip().lower()
                ex_open_id = int(existing_open.get("step_id") or 0)
                ex_open_cs = str(existing_open.get("child_session") or "").strip()
                ex_open_pkt = _driver._json_loads(existing_open.get("work_packet_json"), {})
                if ex_open_role and ex_open_role != profile.name.lower():
                    return _fail(
                        f"@{lane_name} already has open task #{ex_open_id} with role {ex_open_role!r}; choose a distinct name.",
                        error_code="conflict",
                        step_id=ex_open_id,
                    )
                if (
                    ex_open_st == "pending"
                    and not ex_open_cs
                    and not (isinstance(ex_open_pkt, dict) and ex_open_pkt.get("auto_spawn_on_ready"))
                ):
                    # C1: Adopt unassigned planned/split pending step and launch it!
                    step_id = ex_open_id
                    created_here = False
                    adopted_step = True
                else:
                    return json.dumps(
                        {
                            "ok": True,
                            "deduped": True,
                            "scope_id": scope_id,
                            "step_id": ex_open_id,
                            "name": lane_name,
                            "role": ex_open_role or profile.name,
                            "status": {"active": "already_active", "pending": "queued"}.get(ex_open_st, ex_open_st or "open"),
                            "launched": ex_open_st == "active",
                            "next": (
                                f"@{lane_name} already has open task #{ex_open_id} ({ex_open_st}); "
                                f"add work via hive_post(to='@{lane_name}', message=...) instead of spawning again."
                            ),
                        }
                    )
            if created_here:
                adopt_cand = _find_adoptable_pending_step(
                    conn,
                    scope_id,
                    lane_name,
                    allowed_paths,
                    profile.name,
                    project_root=lp_proj or lp_cwd,
                )
                if adopt_cand is not None:
                    step_id = int(adopt_cand["step_id"])
                    created_here = False
                    adopted_step = True
        if created_here and not race_group:
            row_wm = conn.execute(
                "SELECT * FROM roster WHERE scope_id = ? AND state != 'retired' "
                "AND (LOWER(TRIM(COALESCE(role_name, ''))) = LOWER(?) OR child_session = ?) "
                "ORDER BY started_ts DESC LIMIT 1",
                (scope_id, lane_name, lane_name),
            ).fetchone()
            if row_wm is not None:
                wm_cs = str(row_wm["child_session"] or "").strip()
                wm_state = str(row_wm["state"] or "").strip().lower()
                wm_role = str(row_wm["role_profile"] or "").strip().lower()
                if (
                    wm_cs
                    and not wm_cs.startswith("spawning:")
                    and wm_state not in ("retired", "spawning")
                    and callable(getattr(_bus, "step_reassign_warm", None))
                ):
                    if wm_role and (
                        _driver.is_coordinator_role(wm_role) != _driver.is_coordinator_role(profile.name)
                        or _driver.resolve_role_profile(wm_role).can_judge != profile.can_judge
                    ):
                        return _fail(
                            f"@{lane_name} already exists with role {wm_role!r}, incompatible with {profile.name!r}; "
                            "choose a distinct name.",
                            error_code="conflict",
                        )
                    return _launch_warm_reassignment(
                        conn,
                        scope_id=scope_id,
                        root_id=root_id,
                        lane_name=lane_name,
                        profile=profile,
                        objective=objective,
                        spawn_allowed_paths=spawn_allowed_paths,
                        eff=eff,
                        scratch_dir=scratch_dir,
                        lp_proj=lp_proj,
                        lp_cwd=lp_cwd,
                        acceptance_cmd=acceptance_cmd,
                        model_tier=model_tier,
                        ephemeral=ephemeral,
                        read_only=read_only,
                        workstream=workstream,
                        review_paths=review_paths,
                        depends_on=depends_on,
                        caller_session=canon_caller or session_id or root_owner or "owner",
                        ctx=ctx,
                        auto_opened_scope=auto_opened_scope,
                    )
        wt_info: dict[str, Any] = {}
        if (created_here or adopted_step) and eff.can_write and not _driver.is_coordinator_role(profile.name):
            raw_iso = _text(args.get("isolation_mode") or args.get("isolation"), "isolation_mode", limit=32).strip().lower()
            iso_mode = raw_iso
            if not iso_mode and profile.name in ("ops", "devops", "verifier", "auditor"):
                iso_mode = "shared_claims"
            if not iso_mode and ctx is not None and hasattr(ctx, "get_config"):
                with contextlib.suppress(Exception):
                    iso_mode = str(ctx.get_config("swarm_isolation_mode") or ctx.get_config("isolation_mode") or "").strip().lower()
            iso_mode = iso_mode or "auto"
            wt_proj = str(lp_proj or lp_cwd or "").strip()
            if iso_mode in ("worktree", "auto") and wt_proj and hasattr(_driver, "provision_worker_worktree"):
                with contextlib.suppress(Exception):
                    cand_wt = _driver.provision_worker_worktree(wt_proj, _bus_root_for_conn(conn), scope_id, lane_name)
                    if isinstance(cand_wt, dict) and cand_wt.get("mode") == "worktree" and cand_wt.get("worktree_path"):
                        wt_info = cand_wt
        if created_here:
            if profile.can_judge:
                req_verdict = False
            elif "requires_verdict" in args and args["requires_verdict"] is not None:
                req_verdict = bool(args["requires_verdict"])
            else:
                req_verdict = False
            step_id = _driver._create_step(
                conn,
                scope_id,
                name=lane_name,
                role_profile=profile.name,
                objective=objective,
                allowed_paths=spawn_allowed_paths,
                acceptance_cmd=acceptance_cmd,
                depends_on=depends_on,
                requires_verdict=req_verdict,
                lane_key=lane_name,
                race_group=race_group,
                extra_packet={
                    "model_tier": model_tier,
                    "ephemeral": ephemeral,
                    "scratch_dir": scratch_dir,
                    **({"project_root": lp_proj} if lp_proj else {}),
                    **({"cwd": lp_cwd} if lp_cwd else {}),
                    **({"read_only": read_only} if read_only is not None else {}),
                    **({"workstream": workstream} if workstream else {}),
                    **({"race_group": race_group} if race_group else {}),
                    **({"review_paths": review_paths} if review_paths else {}),
                    **({"contract_schema": contract_schema_arg} if contract_schema_arg else {}),
                    **({"required_fields": required_fields_arg} if required_fields_arg else {}),
                    **({"worktree_path": wt_info["worktree_path"], "branch_name": wt_info["branch_name"], "base_sha": wt_info.get("base_sha", "")} if wt_info else {}),
                },
            )
            if max_attempts_arg > 0:
                with contextlib.suppress(Exception):
                    _driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET max_attempts = ? WHERE scope_id = ? AND step_id = ?",
                            (max_attempts_arg, scope_id, int(step_id)),
                        ),
                    )
        elif adopted_step and step_id > 0:
            def _adopt_step_tx() -> None:
                sets = ["name = ?", "lane_key = ?", "role_profile = ?"]
                params_ad: list[Any] = [lane_name, lane_name, profile.name]
                if acceptance_cmd:
                    sets.append("evidence_cmd = ?")
                    params_ad.append(acceptance_cmd)
                if depends_on:
                    sets.append("depends_on_json = ?")
                    params_ad.append(json.dumps(depends_on))
                if max_attempts_arg > 0:
                    sets.append("max_attempts = ?")
                    params_ad.append(max_attempts_arg)
                params_ad.extend([scope_id, int(step_id)])
                conn.execute(
                    f"UPDATE steps SET {', '.join(sets)} WHERE scope_id = ? AND step_id = ?",
                    tuple(params_ad),
                )

            _driver._db_write(conn, _adopt_step_tx)

        spawn_overrides: dict[str, Any] = {
            "role_profile": profile.name,
            "lane_key": lane_name,
            "ephemeral": ephemeral,
            "caller_session": session_id,
            **({"queue_if_unmet": True} if (created_here or adopted_step) else {"explicit_step_id": True}),
        }
        if spawn_allowed_paths:
            spawn_overrides["allowed_paths"] = spawn_allowed_paths
        if model_tier:
            spawn_overrides["model_tier"] = model_tier
        if read_only is not None:
            spawn_overrides["read_only"] = read_only
        if workstream:
            spawn_overrides["workstream"] = workstream
        if race_group:
            spawn_overrides["race_group"] = race_group
        if wt_info:
            spawn_overrides["worktree_path"] = wt_info["worktree_path"]
        if not created_here and (objective or adopted_step):
            retry_pkt: dict[str, Any] = {}
            if objective:
                retry_pkt["objective"] = objective
            if spawn_allowed_paths:
                retry_pkt["allowed_paths"] = spawn_allowed_paths
            if workstream:
                retry_pkt["workstream"] = workstream
            if model_tier:
                retry_pkt["model_tier"] = model_tier
            if scratch_dir:
                retry_pkt["scratch_dir"] = scratch_dir
            if read_only is not None:
                retry_pkt["read_only"] = read_only
            if review_paths:
                retry_pkt["review_paths"] = review_paths
            if contract_schema_arg:
                retry_pkt["contract_schema"] = contract_schema_arg
            if required_fields_arg:
                retry_pkt["required_fields"] = required_fields_arg
            if wt_info:
                retry_pkt["worktree_path"] = wt_info["worktree_path"]
                retry_pkt["branch_name"] = wt_info["branch_name"]
                retry_pkt["base_sha"] = wt_info.get("base_sha", "")
            if retry_pkt:
                with contextlib.suppress(Exception):
                    _driver._update_step_packet(conn, scope_id, int(step_id), retry_pkt)
        # B4: Auto-transfer matching claims held by spawning coordinator/owner to step:{step_id} before spawn_step.
        if eff.can_write and not _driver.is_coordinator_role(profile.name) and spawn_allowed_paths and step_id > 0:
            _auto_transfer_caller_claims(
                conn,
                scope_id,
                [x for x in (canon_caller, session_id, scope_owner, root_owner) if x],
                f"step:{step_id}",
                spawn_allowed_paths,
                scratch_dir=scratch_dir,
                project_root=lp_proj or lp_cwd,
            )
        res = _driver.spawn_step(ctx, conn, scope_id, step_id, **spawn_overrides)
        if isinstance(res, dict) and res.get("ok"):
            wt_cs = str(res.get("child_session") or "").strip()
            if wt_cs and step_id > 0 and eff.can_write and spawn_allowed_paths:
                _auto_transfer_caller_claims(
                    conn,
                    scope_id,
                    [f"step:{step_id}", *(x for x in (canon_caller, session_id) if x)],
                    wt_cs,
                    spawn_allowed_paths,
                    scratch_dir=scratch_dir,
                    project_root=lp_proj or lp_cwd,
                )
            if wt_info:
                try:
                    wt_cs = str(res.get("child_session") or "").strip()
                    if wt_cs:
                        _driver._db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE roster SET worktree_path = ? WHERE scope_id = ? AND child_session = ?",
                                (wt_info["worktree_path"], scope_id, wt_cs),
                            ),
                        )
                    else:
                        _driver._db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE roster SET worktree_path = ? WHERE scope_id = ? AND LOWER(TRIM(COALESCE(role_name, ''))) = LOWER(?) AND state != 'retired'",
                                (wt_info["worktree_path"], scope_id, lane_name),
                            ),
                        )
                except Exception as wt_exc:
                    logger.warning("Failed to persist roster.worktree_path for %s/%s: %s", scope_id, lane_name, wt_exc)
            _resolve_watchdog_pause_if_owner(conn, scope_id, scope_row, session_id)
            sup_fn = getattr(_bus, "step_supersede_lane_failures", None)
            if callable(sup_fn) and step_id > 0:
                with contextlib.suppress(Exception):
                    sup_fn(conn, scope_id, lane_name, int(step_id), child_session=str(res.get("child_session") or ""))
            is_queued = bool(res.get("queued"))
            if bool(res.get("launched")) and not is_queued and not bool(res.get("reused")):
                _record_spawn_dispatch_msg(
                    conn,
                    str(res.get("scope_id") or scope_id),
                    sender_session=canon_caller or session_id or root_owner or "owner",
                    lane_name=str(res.get("lane_key") or lane_name),
                    role_profile=str(res.get("role_profile") or profile.name),
                    objective=objective,
                    child_session=str(res.get("child_session") or ""),
                    step_id=int(res.get("step_id") or step_id),
                )
            slim: dict[str, Any] = {
                "ok": True,
                "scope_id": res.get("scope_id") or scope_id,
                "step_id": int(res.get("step_id") or step_id),
                "name": str(res.get("lane_key") or lane_name),
                "role": str(res.get("role_profile") or profile.name),
                "status": "queued" if is_queued else ("reused" if res.get("reused") else ("launched" if res.get("launched") else "planned")),
                "launched": bool(res.get("launched")),
                "next": "End your turn cleanly to let teammates work; you will wake when updates arrive.",
            }
            if is_queued:
                slim["queued"] = True
                if res.get("waiting_on"):
                    slim["waiting_on"] = res["waiting_on"]
            if race_group:
                slim["race_group"] = race_group
            if wt_info:
                slim["worktree_path"] = wt_info["worktree_path"]
                slim["branch_name"] = wt_info["branch_name"]
            if res.get("reused"):
                slim["reused"] = True
            if auto_opened_scope:
                slim["auto_opened_scope"] = True
                slim["orchestration_guidance"] = _DYNAMIC_ORCHESTRATION_GUIDANCE
            if adopted_step:
                slim["adopted_step"] = True
            return json.dumps(slim)
        if (
            created_here
            and isinstance(res, dict)
            and not res.get("ok")
            and not res.get("deferred_to_parent")
        ):
            try:
                cur = _driver._db_write(
                    conn,
                    lambda: conn.execute(
                        "DELETE FROM steps WHERE scope_id = ? AND step_id = ? "
                        "AND status = 'pending' AND (child_session IS NULL OR child_session = '')",
                        (scope_id, int(step_id)),
                    ),
                )
                if cur.rowcount:
                    res["cleaned_up_step"] = True
            except Exception:
                pass
        if isinstance(res, dict):
            err_payload = dict(res)
            err_payload.pop("launch_spec", None)
            if auto_opened_scope:
                err_payload["auto_opened_scope"] = True
            return json.dumps(err_payload)
        return json.dumps(res)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_spawn failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def hive_wake(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id, prefer_owned=True)
        if not scope_id:
            return _fail("no active scope for this session")
        target = _text(args.get("target") or args.get("member"), "target").strip()
        action = _text(args.get("action"), "action").strip().lower()
        message = _text(args.get("message") or args.get("reason"), "message", limit=8000).strip()
        if not action or (not target and action != "wait"):
            return _fail("target and action are required")
        if action == "wait" and not target:
            target = "*"
        timeout_s = _int(args.get("timeout_s"), 30, low=1, high=60)
        grant_paths = _str_list(args.get("grant_paths"))
        ctx = kwargs.get("ctx") or get_ctx()
        wake_kwargs: dict[str, Any] = {"message": message, "timeout_s": timeout_s, "by_session": session_id}
        if grant_paths:
            wake_kwargs["grant_paths"] = grant_paths
        res = _driver.wake_member(ctx, conn, scope_id, target, action, **wake_kwargs)
        if action == "steer" and isinstance(res, dict) and res.get("ok"):
            sc_row = _bus.scope_get(conn, scope_id) or {}
            _resolve_watchdog_pause_if_owner(conn, scope_id, sc_row, session_id)
        return json.dumps(res)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_wake failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def _parse_anchor(raw: Any) -> dict[str, Any]:
    """Normalize a line range, bbox string, or JSON anchor into a dict."""
    if isinstance(raw, dict):
        return dict(raw)
    txt = str(raw or "").strip()
    if not txt:
        return {}
    if txt.startswith("{"):
        try:
            parsed = json.loads(txt)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    m_lines = re.match(r"^[Ll]?(\d+)\s*[-:]\s*[Ll]?(\d+)$", txt)
    if m_lines:
        return {"line_range": [int(m_lines.group(1)), int(m_lines.group(2))]}
    m_box = re.match(r"^bbox\s*:\s*([0-9.,\s-]+)$", txt, re.IGNORECASE)
    if m_box:
        nums: list[float] = []
        for part in m_box.group(1).split(","):
            part_s = part.strip()
            if part_s:
                try:
                    nums.append(float(part_s))
                except ValueError:
                    pass
        if nums:
            return {"bbox": nums[:4]}
    return {"ref": txt[:256]}


_FALLBACK_FACT_KINDS = ("env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention")


_MEMORY_ACTION_ALIASES: dict[str, str] = {
    "list": "query",
    "get": "query",
    "read": "query",
    "search": "query",
    "find": "query",
    "lookup": "query",
    "set": "put",
    "add": "put",
    "store": "put",
    "write": "put",
    "save": "put",
    "record": "put",
    "update": "put",
    "confirm": "verify",
    "dispute": "verify",
    "delete": "retract",
    "remove": "retract",
    "forget": "retract",
}


def _memory_valid_kinds() -> tuple[str, ...]:
    schema_kinds = (
        getattr(_schemas, "HIVE_MEMORY", {})
        .get("parameters", {})
        .get("properties", {})
        .get("kind", {})
        .get("enum")
    )
    if isinstance(schema_kinds, (list, tuple)) and schema_kinds:
        return tuple(str(k).strip().lower() for k in schema_kinds if str(k).strip())
    return _FALLBACK_FACT_KINDS


def _parse_memory_confidence(raw_val: Any, *, default: float, field: str = "confidence") -> float:
    if raw_val is None:
        return default
    if isinstance(raw_val, bool):
        raise ValueError(f"{field} must be a finite number between 0.0 and 1.0, not bool")
    try:
        val = float(raw_val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a finite number between 0.0 and 1.0") from exc
    if math.isnan(val) or math.isinf(val) or val < 0.0 or val > 1.0:
        raise ValueError(f"{field} must be a finite number between 0.0 and 1.0")
    return val


def _is_binary_artifact_bytes(raw_bytes: bytes, *, mime: str = "", max_bytes: int = 262144) -> bool:
    if b"\x00" in raw_bytes[:8192]:
        return True
    low_mime = (mime or "").strip().lower()
    if low_mime.startswith(("image/", "audio/", "video/", "application/pdf", "application/zip", "application/x-", "font/")):
        return True
    try:
        raw_bytes.decode("utf-8", errors="strict")
        return False
    except UnicodeDecodeError as exc:
        # Allow a valid multi-byte UTF-8 sequence split cleanly at the read cap.
        if len(raw_bytes) >= max_bytes and exc.start >= len(raw_bytes) - 3:
            try:
                raw_bytes[: exc.start].decode("utf-8", errors="strict")
                return False
            except UnicodeDecodeError:
                return True
        return True


def _read_artifact_bytes(
    conn: Any,
    row: dict[str, Any],
    *,
    max_bytes: int = 262144,
    owner_session: str = "",
    root_id: str = "",
) -> tuple[bytes | None, str]:
    """Resolve raw artifact bytes (CAS blob URI or workspace path), else fall back to inline body."""
    meta = _driver._json_loads(row.get("meta_json"), {})
    candidates = [str(row.get("uri") or "").strip(), str(meta.get("uri") or "").strip(), str(meta.get("path") or "").strip()]
    db_file = Path(_conn_db_file(conn))
    eff_root = str(root_id or row.get("scope_id") or "").strip()
    resolve_fn = getattr(_bus, "blob_resolve", None)
    uri_fn = getattr(_bus, "blob_path_for_uri", None)
    for cand in candidates:
        if not cand:
            continue
        p: Path | None = None
        if cand.startswith("swarm-blob://") and callable(uri_fn):
            with contextlib.suppress(Exception):
                kw_uri: dict[str, Any] = {"db_path": db_file}
                if owner_session and "owner_session" in inspect.signature(uri_fn).parameters:
                    kw_uri["owner_session"] = owner_session
                resolved_u = uri_fn(cand, **kw_uri)
                p = Path(str(resolved_u)) if resolved_u is not None else None
        elif cand.startswith("sha256:") and callable(resolve_fn):
            with contextlib.suppress(Exception):
                kw_res: dict[str, Any] = {"db_path": db_file}
                if owner_session and "owner_session" in inspect.signature(resolve_fn).parameters:
                    kw_res["owner_session"] = owner_session
                resolved_s = resolve_fn(eff_root, cand.split(":", 1)[1], **kw_res)
                p = Path(str(resolved_s)) if resolved_s is not None else None
        else:
            p = Path(cand)
        if p is not None and not p.is_symlink() and p.is_file():
            try:
                return p.read_bytes()[:max_bytes], ""
            except Exception:
                continue
    return None, str(row.get("body") or "")


def _read_artifact_text(
    conn: Any,
    row: dict[str, Any],
    *,
    max_bytes: int = 262144,
    owner_session: str = "",
    root_id: str = "",
) -> str:
    """Resolve UTF-8 text body for an artifact row (CAS blob URI, workspace path, or inline body)."""
    raw_bytes, inline_body = _read_artifact_bytes(
        conn,
        row,
        max_bytes=max_bytes,
        owner_session=owner_session,
        root_id=root_id,
    )
    if raw_bytes is None:
        return inline_body
    meta = _driver._json_loads(row.get("meta_json"), {})
    mime = str(row.get("mime_type") or meta.get("mime") or "")
    if _is_binary_artifact_bytes(raw_bytes, mime=mime, max_bytes=max_bytes):
        return ""
    return raw_bytes.decode("utf-8", errors="replace")


def hive_memory(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        action = _text(args.get("action"), "action", limit=32).strip().lower()
        if not action:
            # Default: key+value -> put; fact_id+verdict -> verify; otherwise read facts.
            if _text(args.get("key"), "key", limit=160).strip() and args.get("value") is not None:
                action = "put"
            elif args.get("fact_id") is not None and args.get("verdict") is not None:
                action = "verify"
            else:
                action = "query"
        action = _MEMORY_ACTION_ALIASES.get(action, action)
        if action not in ("put", "query", "verify", "retract"):
            return _fail(
                f"unknown action {action!r} for hive_memory",
                valid_values=["query", "put", "verify", "retract"],
                next="Use hive_memory(action='query') to read facts or action='put' with key+value to record one.",
            )
        project_key = _text(args.get("project_key"), "project_key", limit=160).strip()
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail(
                "no active scope for this session",
                next="Open or join a swarm first.",
            )
        canon_caller = _canonical_session(conn, scope_id, session_id) if (scope_id and session_id) else (session_id or "")
        caller_name = _caller_name(conn, scope_id, session_id) if scope_id else (session_id or "owner")
        valid_kinds = _memory_valid_kinds()

        if action == "put":
            key = _text(args.get("key"), "key", limit=160).strip()
            raw_val = args.get("value")
            if not key or raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
                return _fail(
                    "key and non-empty value are required for action='put'",
                    next="Pass key='...' and value='...' with an optional evidence_ref.",
                )
            val: Any = raw_val
            if isinstance(raw_val, str) and raw_val.strip().startswith(("{", "[")):
                with contextlib.suppress(Exception):
                    val = json.loads(raw_val)
            raw_kind = args.get("kind")
            if raw_kind is not None and not isinstance(raw_kind, str):
                return _fail(f"invalid kind {raw_kind!r}; expected one of: {', '.join(valid_kinds)}")
            kind = _text(raw_kind, "kind", limit=48).strip().lower() or "env"
            if kind not in valid_kinds:
                return _fail(f"invalid kind {raw_kind!r}; expected one of: {', '.join(valid_kinds)}")
            namespace = _text(args.get("namespace"), "namespace", limit=64).strip().lower() or "workspace"
            confidence = _parse_memory_confidence(args.get("confidence"), default=0.8, field="confidence")
            evidence_ref = _text(args.get("evidence_ref"), "evidence_ref", limit=512).strip()
            supersedes_id = _int(args.get("fact_id"), 0, low=0)
            res = _bus.fact_put(
                conn,
                scope_id,
                key,
                val,
                kind=kind,
                namespace=namespace,
                confidence=confidence,
                author_session=canon_caller or session_id,
                author_name=caller_name,
                evidence_ref=evidence_ref,
                project_key=project_key,
                supersedes_id=supersedes_id,
            )
            if isinstance(res, dict) and not res.get("ok", True):
                return _fail(str(res.get("error") or "invalid fact"), scope_id=scope_id)
            ctx = kwargs.get("ctx") or get_ctx()
            woken_subs = _driver.wake_fact_subscribers(ctx, conn, scope_id, res["key"], res["value"])
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                fact_id=res["id"],
                key=res["key"],
                value=res["value"],
                kind=res["kind"],
                namespace=res["namespace"],
                confidence=res["confidence"],
                status=res["status"],
                **({"woken_subscribers": woken_subs} if woken_subs else {}),
            )

        if action == "query":
            namespace = _text(args.get("namespace"), "namespace", limit=64).strip().lower() or None
            raw_kind = args.get("kind")
            if raw_kind is not None and not isinstance(raw_kind, str):
                return _fail(f"invalid kind {raw_kind!r}; expected one of: {', '.join(valid_kinds)}")
            kind = _text(raw_kind, "kind", limit=48).strip().lower() or None
            if kind and kind not in valid_kinds:
                return _fail(f"invalid kind {raw_kind!r}; expected one of: {', '.join(valid_kinds)}")
            since_id = _int(args.get("since_id"), 0, low=0)
            raw_min = args.get("min_confidence") if args.get("min_confidence") is not None else args.get("confidence")
            min_conf = _parse_memory_confidence(raw_min, default=0.0, field="min_confidence")
            limit = _int(args.get("limit"), 50, low=1, high=100)
            fts_query = _text(args.get("query"), "query", limit=512).strip()
            max_tokens = _int(args.get("max_tokens"), 1500, low=100, high=8000)
            search_fn = getattr(_bus, "fact_search", None)
            if fts_query and callable(search_fn):
                res = search_fn(
                    conn,
                    scope_id,
                    fts_query,
                    max_tokens=max_tokens,
                    namespace=namespace,
                    kind=kind,
                )
                if isinstance(res, list):
                    res = {"facts": res, "has_more": False, "last_id": since_id}
            else:
                res = _bus.fact_query(
                    conn,
                    scope_id,
                    namespace=namespace,
                    kind=kind,
                    since_id=since_id,
                    min_confidence=min_conf,
                    include_project_key=project_key,
                    limit=limit,
                )
            calm_facts = [
                {
                    "fact_id": f["id"],
                    "key": f["key"],
                    "value": f["value"],
                    "kind": f["kind"],
                    "namespace": f["namespace"],
                    "confidence": f["confidence"],
                    "status": f["status"],
                    "author": f.get("author_name") or "",
                    **({"evidence_ref": f["evidence_ref"]} if f.get("evidence_ref") else {}),
                }
                for f in (res.get("facts") or [])
            ]
            key_filter = _text(args.get("key"), "key", limit=160).strip().lower()
            if key_filter:
                calm_facts = [
                    f for f in calm_facts if str(f.get("key") or "").lower().startswith(key_filter)
                ] or [f for f in calm_facts if key_filter in str(f.get("key") or "").lower()]
            return _ok(
                **({"scope_id": scope_id} if scope_id else {}),
                facts=calm_facts,
                count=len(calm_facts),
                has_more=bool(res.get("has_more")),
                last_id=int(res.get("last_id") or since_id),
            )

        if action == "verify":
            fact_id = _int(args.get("fact_id"), 0, low=0)
            if fact_id <= 0:
                return _fail("fact_id is required for action='verify'", next="Pass fact_id from hive_memory(action='query').")
            verdict = _text(args.get("verdict"), "verdict", limit=32).strip().lower() or "confirmed"
            evidence_ref = _text(args.get("evidence_ref"), "evidence_ref", limit=512).strip()
            res = _bus.fact_verify(
                conn,
                scope_id,
                fact_id,
                verdict=verdict,
                evidence_ref=evidence_ref,
                author_session=canon_caller or session_id,
                author_name=caller_name,
            )
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                fact_id=res["id"],
                key=res["key"],
                status=res["status"],
                confidence=res["confidence"],
            )

        if action == "retract":
            fact_id = _int(args.get("fact_id"), 0, low=0)
            if fact_id <= 0:
                return _fail("fact_id is required for action='retract'", next="Pass fact_id from hive_memory(action='query').")
            reason = _text(args.get("reason") or args.get("body"), "reason", limit=512).strip()
            res = _bus.fact_retract(conn, scope_id, fact_id, reason=reason, author_session=canon_caller or session_id)
            _driver.signal_board_event()
            return _ok(scope_id=scope_id, fact_id=res["id"], key=res["key"], status=res["status"])

        return _fail("action must be one of: put, query, verify, retract")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_memory failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def hive_artifact(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        action = _text(args.get("action"), "action", limit=32).strip().lower()
        if not action:
            return _fail("action is required", next="Pass action='publish'|'list'|'fetch'|'slice'|'annotate'.")
        scope_row = _bus.scope_get(conn, scope_id) or {}
        canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
        caller_name = _caller_name(conn, scope_id, session_id)
        ctx = kwargs.get("ctx") or get_ctx()
        labels = _driver._scope_session_labels(conn, scope_id, scope_row)

        if action == "publish":
            kind = _text(args.get("kind"), "kind", limit=32).strip().lower() or "file"
            name = _text(args.get("name"), "name", limit=128).strip()
            path_s = _text(args.get("path"), "path", limit=1024).strip()
            content = _text(args.get("content"), "content", limit=262144)
            body_note = _text(args.get("body"), "body", limit=4000).strip()
            if not path_s and not content:
                return _fail(
                    "path or content is required for action='publish'",
                    next="Pass a workspace/scratch file path or inline text content.",
                )
            item: dict[str, Any] = {"kind": kind}
            if path_s:
                item["path"] = path_s
            else:
                item["text"] = content
            if name:
                item["name"] = name
            if body_note:
                item["caption"] = body_note
            caller_step = _active_step_for_session(conn, scope_id, session_id)
            stored_atts = _ingest_attachments(
                conn,
                scope_row,
                scope_id,
                [item],
                producer_session=canon_caller or session_id or "worker",
                step_id=int((caller_step or {}).get("step_id") or 0),
                attempt=max(1, int((caller_step or {}).get("attempt") or 1)),
                ctx=ctx,
            )
            desc = stored_atts[0]
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                artifact_id=desc.get("artifact_id"),
                name=desc.get("name"),
                kind=desc.get("kind"),
                mime=desc.get("mime") or "",
                bytes=int(desc.get("bytes") or 0),
                sha256=desc.get("sha256") or "",
                path=desc.get("path") or "",
                uri=desc.get("uri") or "",
                preview=body_note or _driver._clip(content, 240),
            )

        if action == "list":
            kind_filter = _text(args.get("kind"), "kind", limit=32).strip().lower()
            limit = _int(args.get("limit"), 30, low=1, high=100)
            rows = _bus.artifact_list(conn, scope_id, limit=min(200, limit * 3 if kind_filter else limit))
            ann_counts: dict[int, int] = {}
            with contextlib.suppress(Exception):
                for ac in conn.execute(
                    "SELECT artifact_id, COUNT(*) AS cnt FROM artifact_annotations WHERE scope_id = ? GROUP BY artifact_id",
                    (scope_id,),
                ).fetchall():
                    ann_counts[int(ac["artifact_id"])] = int(ac["cnt"] or 0)
            items: list[dict[str, Any]] = []
            for r in rows:
                meta = _driver._json_loads(r.get("meta_json"), {})
                rk = str(meta.get("kind") or r.get("type") or "file").lower()
                if kind_filter and kind_filter not in (rk, str(r.get("type") or "").lower()):
                    continue
                aid = int(r["id"])
                prod = str(r.get("producer_session") or "")
                pname = labels.get(prod) or (prod[-8:] if len(prod) > 8 else prod)
                items.append(
                    {
                        "artifact_id": aid,
                        "name": str(r.get("name") or f"artifact-{aid}"),
                        "kind": rk,
                        "mime": str(r.get("mime_type") or meta.get("mime") or ""),
                        "bytes": int(r.get("byte_size") or meta.get("bytes") or 0),
                        "version": int(r.get("version") or 1),
                        "step_id": int(r.get("step_id") or 0),
                        "producer": pname,
                        "annotations_count": ann_counts.get(aid, 0),
                        "uri": str(r.get("uri") or meta.get("uri") or meta.get("path") or ""),
                        "preview": _driver._clip(str(r.get("body") or ""), 200),
                    }
                )
                if len(items) >= limit:
                    break
            return _ok(scope_id=scope_id, artifacts=items, count=len(items))

        if action == "get":
            action = "fetch"
        if action in ("fetch", "slice"):
            artifact_id = _int(args.get("artifact_id"), 0, low=0)
            art_name_arg = _text(args.get("name"), "name", limit=256).strip()
            art_uri_arg = _text(args.get("uri") or args.get("path"), "uri", limit=512).strip()
            art_ver_arg = _int(args.get("version"), 0, low=0)
            row = None
            if artifact_id > 0:
                row = conn.execute("SELECT * FROM artifacts WHERE scope_id = ? AND id = ?", (scope_id, artifact_id)).fetchone()
            elif art_name_arg or art_uri_arg:
                cands = conn.execute(
                    "SELECT * FROM artifacts WHERE scope_id = ? ORDER BY version DESC, id DESC LIMIT 250",
                    (scope_id,),
                ).fetchall()
                n_low = art_name_arg.lower()
                u_low = art_uri_arg.lower()
                for cand in cands:
                    c_ver = int(cand["version"] or 1)
                    if art_ver_arg > 0 and c_ver != art_ver_arg:
                        continue
                    c_name = str(cand["name"] or "").strip()
                    c_uri = str(cand["uri"] or "").strip()
                    c_meta = _driver._json_loads(cand["meta_json"], {})
                    c_path = str(c_meta.get("path") or c_meta.get("uri") or "").strip()
                    if n_low and (c_name.lower() == n_low or Path(c_name).name.lower() == n_low):
                        row = cand
                        break
                    if u_low and u_low in {c_uri.lower(), c_path.lower()}:
                        row = cand
                        break
                if row is not None:
                    artifact_id = int(row["id"])
            else:
                return _fail(
                    "artifact_id, name, or uri is required",
                    next="Call hive_artifact(action='list') to look up artifact_id or name.",
                )
            if row is None:
                ref_desc = f"#{artifact_id}" if artifact_id > 0 else repr(art_name_arg or art_uri_arg)
                return _fail(f"artifact {ref_desc} not found", next="Call hive_artifact(action='list') to verify IDs/names.")
            rd = dict(row)
            meta = _driver._json_loads(rd.get("meta_json"), {})
            rk = str(meta.get("kind") or rd.get("type") or "file").lower()
            mime = str(rd.get("mime_type") or meta.get("mime") or "")
            is_image = mime.startswith("image/") or rk in ("image", "screenshot", "visual_diff")
            annotations = _bus.artifact_annotations_list(conn, scope_id, artifact_id)

            part_owner_art = _partition_owner_for_scope(conn, scope_row)
            root_id_art = str(scope_row.get("root_swarm_id") or scope_id)

            if action == "slice":
                if is_image:
                    return _fail(
                        "Cannot line-slice an image artifact.",
                        next="Inspect image artifacts with vision_analyze on path/uri.",
                    )
                raw_bytes, inline_body = _read_artifact_bytes(
                    conn,
                    rd,
                    owner_session=part_owner_art,
                    root_id=root_id_art,
                )
                if raw_bytes is not None:
                    if _is_binary_artifact_bytes(raw_bytes, mime=mime):
                        return _fail("Cannot line-slice a binary artifact.")
                    txt = raw_bytes.decode("utf-8", errors="replace")
                else:
                    if not inline_body and mime.strip().lower().startswith(("application/octet-stream", "audio/", "video/")):
                        return _fail("Cannot line-slice a binary artifact.")
                    txt = inline_body
                lines = txt.splitlines()
                total_lines = len(lines)
                start_line = _int(args.get("start_line"), 1, low=1)
                default_end = min(total_lines, start_line + 199) if total_lines else start_line
                end_line = _int(args.get("end_line"), default_end, low=start_line)
                if end_line - start_line + 1 > 400:
                    end_line = start_line + 399
                sliced = lines[start_line - 1 : end_line]
                return _ok(
                    scope_id=scope_id,
                    artifact_id=artifact_id,
                    name=str(rd.get("name") or f"artifact-{artifact_id}"),
                    start_line=start_line,
                    end_line=min(end_line, total_lines) if total_lines else start_line,
                    total_lines=total_lines,
                    truncated=end_line < total_lines,
                    text="\n".join(sliced),
                )

            prod = str(rd.get("producer_session") or "")
            out: dict[str, Any] = {
                "artifact_id": artifact_id,
                "name": str(rd.get("name") or f"artifact-{artifact_id}"),
                "kind": rk,
                "mime": mime,
                "bytes": int(rd.get("byte_size") or meta.get("bytes") or 0),
                "version": int(rd.get("version") or 1),
                "sha256": str(rd.get("sha256") or meta.get("sha256") or ""),
                "path": str(meta.get("path") or rd.get("uri") or ""),
                "uri": str(rd.get("uri") or meta.get("uri") or ""),
                "producer": labels.get(prod) or (prod[-8:] if len(prod) > 8 else prod),
                "annotations": annotations,
            }
            if is_image:
                out["hint"] = "Image artifact — inspect visually using vision_analyze(image_path=path)."
            else:
                txt = _read_artifact_text(
                    conn,
                    rd,
                    max_bytes=32768,
                    owner_session=part_owner_art,
                    root_id=root_id_art,
                )
                lines = txt.splitlines()
                out["line_count"] = len(lines)
                out["content"] = _driver._clip(txt, 16000)
                out["truncated"] = len(txt) > 16000
                if out["truncated"]:
                    out["next"] = (
                        f"Use hive_artifact(action='slice', artifact_id={int(artifact_id or 0)}, "
                        "start_line=..., end_line=...) to read the rest."
                    )
            return _ok(scope_id=scope_id, **out)

        if action == "annotate":
            artifact_id = _int(args.get("artifact_id"), 0, low=0)
            art_name_arg = _text(args.get("name"), "name", limit=256).strip()
            art_uri_arg = _text(args.get("uri") or args.get("path"), "uri", limit=512).strip()
            art_ver_arg = _int(args.get("version"), 0, low=0)
            if artifact_id <= 0 and (art_name_arg or art_uri_arg):
                cands = conn.execute(
                    "SELECT id, name, uri, version, meta_json FROM artifacts WHERE scope_id = ? ORDER BY version DESC, id DESC LIMIT 250",
                    (scope_id,),
                ).fetchall()
                n_low = art_name_arg.lower()
                u_low = art_uri_arg.lower()
                for cand in cands:
                    if art_ver_arg > 0 and int(cand["version"] or 1) != art_ver_arg:
                        continue
                    c_name = str(cand["name"] or "").strip()
                    c_uri = str(cand["uri"] or "").strip()
                    c_meta = _driver._json_loads(cand["meta_json"], {})
                    c_path = str(c_meta.get("path") or c_meta.get("uri") or "").strip()
                    if (n_low and (c_name.lower() == n_low or Path(c_name).name.lower() == n_low)) or (
                        u_low and u_low in {c_uri.lower(), c_path.lower()}
                    ):
                        artifact_id = int(cand["id"])
                        break
            body = _text(args.get("body"), "body", limit=16000).strip()
            if artifact_id <= 0 or not body:
                return _fail("artifact_id (or name/uri) and non-empty body are required for action='annotate'")
            severity = _text(args.get("severity"), "severity", limit=32).strip().lower() or "nit"
            anchor = _parse_anchor(args.get("anchor"))
            res = _bus.artifact_annotate(
                conn,
                scope_id,
                artifact_id,
                body=body,
                severity=severity,
                anchor=anchor,
                author_session=canon_caller or session_id,
                author_name=caller_name,
            )
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                annotation_id=res["id"],
                artifact_id=res["artifact_id"],
                severity=res["severity"],
                anchor=res["anchor"],
                body=res["body"],
            )

        return _fail("action must be one of: publish, list, fetch, slice, annotate")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_artifact failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def _is_task_owner_or_coord(
    conn: Any,
    scope_id: str,
    scope_row: dict[str, Any],
    canon_caller: str,
) -> tuple[bool, dict[str, Any] | None]:
    """Return (is_owner_or_coordinator, caller_member_row)."""
    caller_member = _bus.member_row(conn, scope_id, canon_caller) if canon_caller else None
    caller_role = str((caller_member or {}).get("role_profile") or "").strip().lower()
    if not canon_caller:
        return False, caller_member
    root_id = str(scope_row.get("root_swarm_id") or scope_id)
    root_sc = _bus.scope_get(conn, root_id) if root_id != scope_id else scope_row
    root_owner = str((root_sc or scope_row).get("owner_session") or "")
    scope_owner = str(scope_row.get("owner_session") or "")
    is_priv = _driver.is_coordinator_role(caller_role) or (canon_caller in {root_owner, scope_owner})
    return is_priv, caller_member


def _normalize_task_path(raw_p: Any, project_root: str = "") -> str:
    """Normalize a claim/task path or glob to POSIX forward-slash form; return '' on '..' traversal."""
    s = str(raw_p or "").strip()
    if not s:
        return ""
    if ".." in [p for p in s.replace("\\", "/").split("/") if p]:
        return ""
    norm_fn = getattr(_bus, "claim_normalize_path", None)
    if project_root and callable(norm_fn):
        with contextlib.suppress(Exception):
            s = norm_fn(s, project_root)
    s = s.replace("\\", "/")
    while "//" in s:
        s = s.replace("//", "/")
    while s.startswith("./"):
        s = s[2:]
    if len(s) > 1:
        s = s.rstrip("/")
    parts = [p for p in s.split("/") if p]
    if ".." in parts:
        return ""
    return s


def _caller_task_write_globs(
    conn: Any,
    scope_id: str,
    canon_caller: str,
    caller_member: dict[str, Any] | None,
    *,
    parent_step: dict[str, Any] | None = None,
) -> tuple[bool, list[str]]:
    """Return (can_write, existing_allowed_globs) for a non-coordinator/non-owner caller."""
    c_role = str((caller_member or {}).get("role_profile") or (parent_step or {}).get("role_profile") or "coder").strip().lower()
    c_prof = _driver.resolve_role_profile(c_role)
    if not c_prof.allow_scoped_write or c_prof.can_judge:
        return False, []
    p_pkt = _driver._json_loads((parent_step or {}).get("work_packet_json"), {})
    if isinstance(p_pkt, dict) and p_pkt.get("read_only"):
        return False, []
    raw_globs: list[str] = []
    if isinstance(p_pkt, dict):
        raw_globs.extend(str(x) for x in (p_pkt.get("allowed_paths") or []) if x)
    if caller_member is not None:
        m_paths = _driver._json_loads(caller_member.get("allowed_paths_json"), [])
        if isinstance(m_paths, list):
            raw_globs.extend(str(x) for x in m_paths if x)
    if canon_caller:
        act = _active_step_for_session(conn, scope_id, canon_caller)
        if act is not None:
            a_pkt = _driver._json_loads(act.get("work_packet_json"), {})
            if isinstance(a_pkt, dict):
                raw_globs.extend(str(x) for x in (a_pkt.get("allowed_paths") or []) if x)
    return True, list(dict.fromkeys(raw_globs))


def _task_paths_within_globs(requested: list[str], auth_globs: list[str], project_root: str = "") -> bool:
    """Return True iff every path/glob in requested is strictly contained in auth_globs."""
    if not requested:
        return True
    if not auth_globs:
        return False
    norm_auth = [g for g in (_normalize_task_path(ag, project_root) for ag in auth_globs) if g]
    if not norm_auth:
        return False
    for raw_rp in requested:
        rp = _normalize_task_path(raw_rp, project_root)
        if not rp:
            return False
        rp_l = rp.lower()
        rp_is_glob = any(c in rp_l for c in "*?[")
        covered = False
        for ag in norm_auth:
            ag_l = ag.lower()
            if rp_l == ag_l:
                covered = True
                break
            if rp_is_glob:
                if ag_l == "**":
                    covered = True
                    break
                if ag_l.endswith("/**"):
                    pref = ag_l[:-3].rstrip("/")
                    if pref and rp_l.startswith(pref + "/"):
                        covered = True
                        break
                elif ag_l.endswith("/*"):
                    pref = ag_l[:-2].rstrip("/")
                    if pref and "**" not in rp_l and rp_l.startswith(pref + "/") and "/" not in rp_l[len(pref) + 1 :]:
                        covered = True
                        break
            else:
                if ag_l == "**":
                    covered = True
                    break
                if ag_l.endswith("/**"):
                    pref = ag_l[:-3].rstrip("/")
                    if pref and (rp_l == pref or rp_l.startswith(pref + "/")):
                        covered = True
                        break
                elif any(c in ag_l for c in "*?["):
                    if fnmatch.fnmatch(rp_l, ag_l):
                        covered = True
                        break
                    with contextlib.suppress(Exception):
                        if PurePosixPath(rp_l).match(ag_l):
                            covered = True
                            break
                else:
                    p_clean = ag_l.rstrip("/")
                    if p_clean and (rp_l == p_clean or rp_l.startswith(p_clean + "/")):
                        covered = True
                        break
        if not covered:
            return False
    return True


def hive_task(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        action = _text(args.get("action"), "action", limit=32).strip().lower()
        if not action:
            return _fail("action is required", next="Pass action='dag'|'claim'|'split'|'lease'|'checkpoint'.")
        scope_row = _bus.scope_get(conn, scope_id) or {}
        canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
        caller_name = _caller_name(conn, scope_id, session_id)
        labels = _driver._scope_session_labels(conn, scope_id, scope_row)

        if action == "dag":
            flt = _text(args.get("filter"), "filter", limit=24).strip().lower() or "all"
            if flt not in ("ready", "mine", "all"):
                return _fail("filter must be one of: ready, mine, all")
            limit = _int(args.get("limit"), 50, low=1, high=100)
            steps = _driver._steps_in_scope(conn, scope_id)
            smap = {int(s["step_id"]): str(s.get("status") or "pending").lower() for s in steps}
            name_by_id = {int(s["step_id"]): str(s.get("lane_key") or s.get("name") or s["step_id"]) for s in steps}
            nodes: list[dict[str, Any]] = []
            for s in steps:
                sid_i = int(s["step_id"])
                st_val = smap[sid_i]
                cs = str(s.get("child_session") or "")
                dep_expr = _driver._load_depends_on_expr(s.get("depends_on_json"))
                dep_ids = _driver._dep_step_ids(dep_expr)
                is_ready = bool(st_val == "pending" and not cs and _driver._deps_satisfied_compat(s, smap))
                is_mine = bool(canon_caller and cs == canon_caller)
                if flt == "ready" and not is_ready:
                    continue
                if flt == "mine" and not is_mine:
                    continue
                pkt = _driver._json_loads(s.get("work_packet_json"), {})
                blocked_by = [f"@{name_by_id[d]}" if d in name_by_id else f"#{d}" for d in dep_ids if smap.get(d) not in ("done", "skipped")]
                nodes.append(
                    {
                        "step_id": sid_i,
                        "name": name_by_id[sid_i],
                        "role": str(s.get("role_profile") or ""),
                        "status": st_val,
                        "ready": is_ready,
                        "blocked_by": blocked_by,
                        "paths": list(pkt.get("allowed_paths") or []),
                        "owner": labels.get(cs) if cs else None,
                    }
                )
                if len(nodes) >= limit:
                    break
            return _ok(scope_id=scope_id, filter=flt, nodes=nodes, count=len(nodes))

        if action == "claim":
            task_ref = args.get("task")
            target_sid = _resolve_step_id_ref(conn, scope_id, task_ref) if task_ref is not None and str(task_ref).strip() else 0
            if task_ref is not None and str(task_ref).strip() and target_sid <= 0:
                return _fail(
                    f"task {task_ref!r} not found in scope {scope_id!r}",
                    next="Call hive_task(action='dag', filter='ready') to find claimable tasks.",
                )
            role_filter = _text(args.get("role"), "role", limit=64).strip()
            extra_paths = _str_list(args.get("paths"))
            is_owner_or_coord, caller_member = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
            if extra_paths and not is_owner_or_coord:
                can_w, auth_globs = _caller_task_write_globs(conn, scope_id, canon_caller, caller_member)
                proj_root_claim = _scope_project_root(conn, scope_id)
                if not can_w or not _task_paths_within_globs(extra_paths, auth_globs, proj_root_claim):
                    return _fail(
                        "Only @coordinator or scope owner can expand task allowed_paths beyond your existing scope.",
                        error_code="unauthorized",
                        next="Omit paths= when claiming an existing task, or ask @coordinator to grant paths via hive_post.",
                    )
            claimer = canon_caller or session_id or "worker"
            affinity_note: list[dict[str, Any]] = []
            aff_fn = getattr(_bus, "score_warm_affinity", None)
            if target_sid <= 0 and callable(aff_fn):
                with contextlib.suppress(Exception):
                    affinity_note = list(
                        aff_fn(conn, scope_id, required_paths=extra_paths or None, required_role=role_filter or None) or []
                    )
            res = _bus.step_claim_ready(conn, scope_id, claimer, step_id=target_sid, role_profile=role_filter)
            if not res.get("claimed"):
                return _fail(
                    str(res.get("error") or "no matching ready unassigned task"),
                    scope_id=scope_id,
                    next="Call hive_task(action='dag', filter='ready') to inspect available tasks.",
                )
            claimed_step = res.get("step") or _driver._step_fetch(conn, scope_id, int(res["step_id"])) or {}
            c_sid = int(claimed_step.get("step_id") or res["step_id"])
            c_pkt = _driver._json_loads(claimed_step.get("work_packet_json"), {})
            c_prof = _driver.get_role_profile(str(claimed_step.get("role_profile") or "coder"))
            merged_paths = list(dict.fromkeys([*(str(x) for x in (c_pkt.get("allowed_paths") or []) if x), *extra_paths]))
            eff = _driver.resolve_effective_write_policy(c_prof, allowed_paths=merged_paths or None, read_only=c_pkt.get("read_only"))
            bound_paths: list[str] = []
            if eff.can_write and merged_paths:
                bound, c_notes = _driver._prebind_member_claims(conn, scope_id, claimer, merged_paths)
                if c_notes and not bound:
                    logger.debug("claim prebind note on hive_task(claim): %s", c_notes)
                bound_paths = merged_paths
                if merged_paths != list(c_pkt.get("allowed_paths") or []):
                    _driver._update_step_packet(conn, scope_id, c_sid, {"allowed_paths": merged_paths})
                if _bus.member_row(conn, scope_id, claimer) is not None:
                    with contextlib.suppress(Exception):
                        _driver._db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE roster SET allowed_paths_json = ? WHERE scope_id = ? AND child_session = ?",
                                (json.dumps(merged_paths), scope_id, claimer),
                            ),
                        )
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                claimed=True,
                step_id=c_sid,
                name=str(claimed_step.get("lane_key") or claimed_step.get("name") or f"task-{c_sid}"),
                role=str(claimed_step.get("role_profile") or ""),
                status="active",
                paths=bound_paths,
                **({"warm_affinity_top": affinity_note[:3]} if affinity_note else {}),
            )

        if action == "split":
            task_ref = args.get("task")
            parent_sid = (
                _resolve_step_id_ref(conn, scope_id, task_ref)
                if task_ref is not None and str(task_ref).strip()
                else int((_active_step_for_session(conn, scope_id, session_id) or {}).get("step_id") or 0)
            )
            if parent_sid <= 0:
                return _fail("task (@name or ID) is required to split", next="Call hive_task(action='dag') to inspect task IDs.")
            parent_step = _driver._step_fetch(conn, scope_id, parent_sid)
            if not parent_step:
                return _fail(f"task #{parent_sid} not found in scope {scope_id!r}", next="Call hive_task(action='dag') to inspect task IDs.")
            if _driver.is_coordinator_role(str(parent_step.get("role_profile") or "")):
                return _fail(
                    "Cannot split @coordinator's orchestration step; use hive_task(action='plan_steps') or hive_spawn instead.",
                    error_code="invalid_param",
                    step_id=parent_sid,
                    next="Call hive_task(action='plan_steps', steps=[...]) to declare planned DAG steps, or hive_spawn(workers=[...]) to launch teammates.",
                )
            is_owner_or_coord, caller_member = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
            parent_pkt = _driver._json_loads(parent_step.get("work_packet_json"), {})
            parent_allowed = [str(x) for x in (parent_pkt.get("allowed_paths") or []) if x] if isinstance(parent_pkt, dict) else []
            can_split_write, split_auth_globs = (True, [])
            proj_root_split = _scope_project_root(conn, scope_id)
            if not is_owner_or_coord:
                p_owner = str(parent_step.get("child_session") or "").strip()
                if p_owner and p_owner != canon_caller:
                    return _fail(
                        "Only the assigned teammate or @coordinator may split this task.",
                        error_code="unauthorized",
                    )
                can_split_write, split_auth_globs = _caller_task_write_globs(
                    conn,
                    scope_id,
                    canon_caller,
                    caller_member,
                    parent_step=parent_step,
                )
            raw_subs = args.get("subtasks")
            if isinstance(raw_subs, str):
                with contextlib.suppress(Exception):
                    raw_subs = json.loads(raw_subs)
            if not isinstance(raw_subs, list) or not raw_subs:
                return _fail("subtasks must be a non-empty list for action='split'")
            sub_idx_by_name: dict[str, int] = {}
            for idx, item in enumerate(raw_subs):
                if isinstance(item, dict) and item.get("name"):
                    sub_idx_by_name[str(item["name"]).strip().lstrip("@").lower()] = idx
            norm_subs: list[dict[str, Any]] = []
            for idx, raw_item in enumerate(raw_subs):
                if not isinstance(raw_item, dict):
                    return _fail(f"subtasks[{idx}] must be an object")
                sname = _text(raw_item.get("name"), "name", limit=128).strip() or f"sub-{idx + 1}"
                sobj = _text(raw_item.get("objective"), "objective", limit=16000).strip() or sname
                srole_raw = _text(raw_item.get("role"), "role", limit=64).strip()
                spaths = _str_list(raw_item.get("paths"))
                pkt: dict[str, Any] = {"objective": sobj}
                if not is_owner_or_coord:
                    if spaths:
                        if not can_split_write or not _task_paths_within_globs(spaths, split_auth_globs, proj_root_split):
                            return _fail(
                                "Only @coordinator or scope owner can grant paths outside your existing allowed_paths.",
                                error_code="unauthorized",
                                next="Keep split subtask paths within your assigned allowed_paths or omit paths to inherit them.",
                            )
                        pkt["allowed_paths"] = spaths
                    elif parent_allowed or split_auth_globs:
                        pkt["allowed_paths"] = list(parent_allowed or split_auth_globs)
                    if not can_split_write or (isinstance(parent_pkt, dict) and parent_pkt.get("read_only")):
                        pkt["read_only"] = True
                elif spaths:
                    pkt["allowed_paths"] = spaths
                dep_indices: list[int] = []
                ext_deps: list[int] = []
                for dep in _str_list(raw_item.get("depends_on")):
                    dclean = dep.strip().lstrip("@").lower()
                    if dclean in sub_idx_by_name:
                        if sub_idx_by_name[dclean] < idx:
                            dep_indices.append(sub_idx_by_name[dclean])
                        else:
                            return _fail(
                                f"subtask dependency {dep!r} creates a forward/self cycle within split",
                                next="Subtask dependencies may only reference earlier subtasks or live steps.",
                            )
                    else:
                        did = _resolve_step_id_ref(conn, scope_id, dep)
                        if did <= 0:
                            return _fail(f"subtask dependency {dep!r} not found", next="Pass earlier subtask names or live @names.")
                        ext_deps.append(did)
                if ext_deps and _has_dag_cycle(conn, scope_id, parent_sid, ext_deps):
                    return _fail(
                        "Circular depends_on detected; use declarative 'edges' with max_loops for cycles.",
                        error_code="dag_cycle",
                    )
                entry: dict[str, Any] = {"name": sname, "objective": sobj, "work_packet": pkt}
                if srole_raw:
                    entry["role_profile"] = _driver.get_role_profile(srole_raw, strict=True).name
                if dep_indices:
                    entry["depends_on_indices"] = dep_indices
                if ext_deps:
                    entry["depends_on"] = ext_deps
                if isinstance(raw_item.get("edges"), list):
                    entry["edges"] = raw_item["edges"]
                if isinstance(raw_item.get("subscribe_facts"), list):
                    entry["subscribe_facts"] = _str_list(raw_item["subscribe_facts"])
                norm_subs.append(entry)
            res = _bus.step_split(conn, scope_id, parent_sid, norm_subs, actor_session=canon_caller or session_id)
            if isinstance(res, dict) and not res.get("ok", True):
                return _fail(str(res.get("error") or "step split failed"), scope_id=scope_id)
            if isinstance(res, dict):
                created_list = res.get("steps") or []
                for idx_c, c_step in enumerate(created_list):
                    if idx_c < len(norm_subs):
                        sub_spec = norm_subs[idx_c]
                        if "edges" in sub_spec or "subscribe_facts" in sub_spec:
                            with contextlib.suppress(Exception):
                                cols_s = {r[1] for r in conn.execute("PRAGMA table_info(steps)").fetchall()}
                                if "edges_json" in cols_s and "edges" in sub_spec:
                                    _driver._db_write(conn, lambda _sid=int(c_step["step_id"]), _ed=json.dumps(sub_spec["edges"]): conn.execute("UPDATE steps SET edges_json = ? WHERE scope_id = ? AND step_id = ?", (_ed, scope_id, _sid)))
                                if "subscribe_facts_json" in cols_s and "subscribe_facts" in sub_spec:
                                    _driver._db_write(conn, lambda _sid=int(c_step["step_id"]), _sf=json.dumps(sub_spec["subscribe_facts"]): conn.execute("UPDATE steps SET subscribe_facts_json = ? WHERE scope_id = ? AND step_id = ?", (_sf, scope_id, _sid)))
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                parent_step_id=parent_sid,
                created_steps=[
                    {"step_id": int(s["step_id"]), "name": str(s["name"]), "role": str(s["role_profile"])}
                    for s in (res.get("steps") or [])
                ],
                rewired_steps=list(res.get("rewired_steps") or []),
            )

        if action == "lease":
            op = _text(args.get("op"), "op", limit=24).strip().lower()
            paths = _str_list(args.get("paths"))
            if op not in ("renew", "release", "transfer", "history"):
                return _fail("op must be one of: renew, release, transfer, history")
            if op == "history":
                ch_fn = getattr(_bus, "claim_history_list", None)
                if not callable(ch_fn):
                    return _ok(scope_id=scope_id, op="history", history=[], count=0)
                hist_limit = _int(args.get("limit"), 50, low=1, high=200)
                ch_sig = inspect.signature(ch_fn).parameters
                ch_kw: dict[str, Any] = {}
                if "limit" in ch_sig:
                    ch_kw["limit"] = hist_limit
                if "item" in ch_sig and paths:
                    ch_kw["item"] = paths[0]
                rows_h = list(ch_fn(conn, scope_id, **ch_kw) or [])
                return _ok(scope_id=scope_id, op="history", history=rows_h, count=len(rows_h))
            release_all = bool(_parse_bool(args.get("all"), False))
            task_rel_ref = args.get("task")
            if not paths and not (op == "release" and (release_all or (task_rel_ref is not None and str(task_rel_ref).strip()))):
                return _fail("paths is required for action='lease'")
            ttl_s = _int(args.get("ttl_s"), 600, low=30, high=3600)
            holder = canon_caller or session_id or caller_name
            if op == "renew":
                renewed: list[str] = []
                conflicts: list[Any] = []
                for p in paths:
                    r = _bus.claim_upsert(conn, scope_id, p, holder, ttl=ttl_s)
                    if r.get("ok", True):
                        renewed.append(p)
                    else:
                        conflicts.append(r)
                _driver.signal_board_event()
                if conflicts and not renewed:
                    return _fail(f"lease conflict on {paths[0]!r}", conflicts=conflicts)
                return _ok(scope_id=scope_id, op="renew", renewed=renewed, **({"conflicts": conflicts} if conflicts else {}))
            if op == "release":
                rel_holders = [h for h in dict.fromkeys((canon_caller, session_id)) if h]
                if not rel_holders and not (task_rel_ref is not None and str(task_rel_ref).strip()):
                    return _fail("caller session_id is required for op='release'")
                if not paths and (release_all or (task_rel_ref is not None and str(task_rel_ref).strip())):
                    rel_targets: list[str] = []
                    if task_rel_ref is not None and str(task_rel_ref).strip():
                        rel_sid = _resolve_step_id_ref(conn, scope_id, task_rel_ref)
                        if rel_sid > 0:
                            rel_targets.append(f"step:{rel_sid}")
                            st_r = _driver._step_fetch(conn, scope_id, rel_sid) or {}
                            if st_r.get("child_session"):
                                rel_targets.append(str(st_r["child_session"]))
                    else:
                        rel_targets.extend(rel_holders)
                    released_bulk: list[str] = []
                    now_rel = time.time()
                    for rh in dict.fromkeys(rel_targets):
                        for cr in conn.execute(
                            "SELECT item FROM claims WHERE scope_id = ? AND holder_session = ? AND expires_ts > ?",
                            (scope_id, rh, now_rel),
                        ).fetchall():
                            it_s = str(cr["item"] or "")
                            if it_s and it_s not in released_bulk:
                                released_bulk.append(it_s)
                        if hasattr(_bus, "claim_release_all_for_session"):
                            _bus.claim_release_all_for_session(conn, scope_id, rh)
                        elif hasattr(_bus, "claim_release_all"):
                            _bus.claim_release_all(conn, scope_id, rh)
                    _driver.signal_board_event()
                    return _ok(scope_id=scope_id, op="release", all=release_all, released=released_bulk, count=len(released_bulk))
                rel_kw: dict[str, Any] = {}
                with contextlib.suppress(Exception):
                    if "project_root" in inspect.signature(_bus.claim_release).parameters:
                        proj_root_rel = _scope_project_root(conn, scope_id)
                        if proj_root_rel:
                            rel_kw["project_root"] = proj_root_rel
                released: list[str] = []
                not_held: list[Any] = []
                held_claims: list[Any] = []
                for p in paths:
                    rel_ok = False
                    last_err = f"{p!r} is not held by you"
                    for rh in rel_holders:
                        r = _bus.claim_release(conn, scope_id, p, rh, **rel_kw)
                        if isinstance(r, dict) and r.get("ok", True):
                            rel_ok = True
                            break
                        if isinstance(r, dict) and r.get("error"):
                            last_err = str(r["error"])
                        if isinstance(r, dict) and isinstance(r.get("held_claims"), list):
                            for hc in r["held_claims"]:
                                if hc not in held_claims:
                                    held_claims.append(hc)
                    if rel_ok:
                        released.append(p)
                    else:
                        not_held.append({"item": p, "error": last_err})
                if not released:
                    return _fail(
                        str(not_held[0]["error"]) if not_held else f"lease release failed for {paths[0]!r}",
                        scope_id=scope_id,
                        op="release",
                        released=[],
                        not_held=not_held,
                        held_claims=held_claims[:50],
                        error_code="not_held",
                        next=(
                            "Release one of your held_claims exactly as listed."
                            if held_claims
                            else "You hold no leases in this swarm; nothing to release."
                        ),
                    )
                _driver.signal_board_event()
                return _ok(
                    scope_id=scope_id,
                    op="release",
                    released=released,
                    **({"not_held": not_held, "held_claims": held_claims[:50]} if not_held else {}),
                )
            caller_holder = canon_caller or session_id
            if not caller_holder:
                return _fail("caller session_id is required for op='transfer'")
            to_ref = _text(args.get("to"), "to", limit=128).strip()
            if not to_ref:
                return _fail("to (@name) is required for op='transfer'")
            to_member = _bus.resolve_member(conn, scope_id, to_ref.lstrip("@"))
            if not to_member or str(to_member.get("state") or "") == "retired":
                return _fail(f"recipient {to_ref!r} not found or retired in scope {scope_id!r}")
            to_sess = str(to_member["child_session"])
            res = _bus.claim_transfer(
                conn,
                scope_id,
                caller_holder,
                to_sess,
                paths,
                ttl_s=ttl_s,
                from_session=caller_holder,
                to_session=to_sess,
            )
            t_lbl = f"@{to_member.get('role_name') or to_ref.lstrip('@')}"
            if isinstance(res, dict):
                transferred = list(res.get("transferred") or [])
                conflicts = list(res.get("conflicts") or [])
                if not res.get("ok", True) or not transferred:
                    return _fail(
                        str(res.get("error") or f"lease transfer failed for {paths[0]!r}"),
                        scope_id=scope_id,
                        op="transfer",
                        to=t_lbl,
                        transferred=transferred,
                        **({"conflicts": conflicts} if conflicts else {}),
                    )
                _driver.signal_board_event()
                return _ok(
                    scope_id=scope_id,
                    op="transfer",
                    to=t_lbl,
                    transferred=transferred,
                    **({"conflicts": conflicts} if conflicts else {}),
                )
            if not res:
                return _fail(f"lease transfer failed for {paths[0]!r}", scope_id=scope_id, op="transfer", to=t_lbl)
            _driver.signal_board_event()
            return _ok(scope_id=scope_id, op="transfer", to=t_lbl, transferred=res)

        if action == "checkpoint":
            task_ref = args.get("task")
            st = (
                _driver._step_fetch(conn, scope_id, _resolve_step_id_ref(conn, scope_id, task_ref))
                if (task_ref is not None and str(task_ref).strip())
                else _active_step_for_session(conn, scope_id, session_id)
            )
            if not st:
                return _fail("no matching task found for checkpoint", next="Claim or check your task via hive_task(action='dag').")
            summary = _text(args.get("summary"), "summary", limit=8000).strip()
            if not summary:
                return _fail("summary is required for action='checkpoint'")
            files_l = _str_list(args.get("files"))
            st_id = int(st["step_id"])
            att = max(1, int(st.get("attempt") or 1))
            art = _bus.artifact_add(
                conn,
                scope_id,
                canon_caller or session_id or caller_name,
                f"checkpoint-{st_id}",
                type_value="delta" if files_l else "report",
                body=summary,
                meta={"kind": "checkpoint", "files": files_l},
                step_id=st_id,
                attempt=att,
            )
            _driver._update_step_packet(conn, scope_id, st_id, {"checkpoint": summary[:1000]})
            _driver.signal_board_event()
            return _ok(scope_id=scope_id, step_id=st_id, checkpointed=True, artifact_id=art.get("id"))

        if action == "adopt_winner":
            is_owner_or_coord, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
            if session_id and not is_owner_or_coord:
                return _fail("Only @coordinator or scope owner may adopt a race_group winner.", error_code="unauthorized")
            race_group = _text(args.get("race_group"), "race_group", limit=64).strip()
            win_ref = args.get("winner_step_id") if args.get("winner_step_id") is not None else args.get("task")
            win_sid = _resolve_step_id_ref(conn, scope_id, win_ref)
            if win_sid <= 0:
                return _fail("winner_step_id (or task) is required for action='adopt_winner'")
            win_step = _driver._step_fetch(conn, scope_id, win_sid)
            if not win_step:
                return _fail(f"winner step #{win_sid} not found in scope {scope_id!r}")
            if not race_group:
                race_group = str(win_step.get("race_group") or "").strip()
            if not race_group:
                return _fail("race_group is required (or winner step must belong to a race_group)")
            if str(win_step.get("race_group") or "").strip() != race_group:
                return _fail(f"step #{win_sid} does not belong to race_group {race_group!r}")
            racers = conn.execute(
                "SELECT step_id, status, child_session, lane_key FROM steps WHERE scope_id = ? AND race_group = ?",
                (scope_id, race_group),
            ).fetchall()
            if str(win_step.get("status") or "").lower() != "done":
                _driver._mark_step_terminal(conn, scope_id, win_sid, "done")
            pruned_ids: list[int] = []
            for r_row in racers:
                r_sid = int(r_row["step_id"])
                if r_sid == win_sid:
                    continue
                if str(r_row["status"] or "").lower() not in ("done", "skipped", "cancelled"):
                    _driver._mark_step_terminal(conn, scope_id, r_sid, "skipped")
                pruned_ids.append(r_sid)
                r_cs = str(r_row["child_session"] or "").strip()
                if r_cs:
                    with contextlib.suppress(Exception):
                        _driver.wake_member(
                            ctx,
                            conn,
                            scope_id,
                            r_cs,
                            "retire",
                            message=f"Lost race_group '{race_group}' to step #{win_sid}",
                            by_session=session_id,
                        )
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                action="adopt_winner",
                race_group=race_group,
                winner_step_id=win_sid,
                pruned_step_ids=pruned_ids,
            )

        if action == "plan_steps":
            is_owner_or_coord, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
            if session_id and not is_owner_or_coord:
                return _fail("Only @coordinator or scope owner may plan_steps.", error_code="unauthorized")
            raw_steps = args.get("steps") if args.get("steps") is not None else args.get("subtasks")
            if isinstance(raw_steps, str):
                with contextlib.suppress(Exception):
                    raw_steps = json.loads(raw_steps)
            if not isinstance(raw_steps, list) or not raw_steps:
                return _fail("steps (or subtasks) must be a non-empty list for action='plan_steps'")
            idx_by_name: dict[str, int] = {}
            for idx, it in enumerate(raw_steps):
                if isinstance(it, dict) and it.get("name"):
                    idx_by_name[str(it["name"]).strip().lstrip("@").lower()] = idx
            norm_specs: list[dict[str, Any]] = []
            for idx, raw_it in enumerate(raw_steps):
                if not isinstance(raw_it, dict):
                    return _fail(f"steps[{idx}] must be an object")
                sname = _text(raw_it.get("name"), "name", limit=128).strip() or f"step-{idx + 1}"
                sobj = _text(raw_it.get("objective") or raw_it.get("brief"), "objective", limit=16000).strip() or sname
                srole_raw = _text(raw_it.get("role") or raw_it.get("role_profile"), "role", limit=64).strip() or "coder"
                sprof = _driver.get_role_profile(srole_raw, strict=True)
                spaths = _str_list(raw_it.get("paths") if raw_it.get("paths") is not None else raw_it.get("allowed_paths"))
                s_ro = _parse_bool(raw_it.get("read_only"), None)
                s_ws = _text(raw_it.get("workstream"), "workstream", limit=128).strip()
                s_acc = _text(raw_it.get("acceptance_cmd") or raw_it.get("evidence_cmd"), "acceptance_cmd", limit=2000).strip()
                s_cs = _parse_json_dict_arg(raw_it.get("contract_schema"))
                s_rf = _str_list(raw_it.get("required_fields"))
                pkt: dict[str, Any] = {"objective": sobj}
                if spaths:
                    pkt["allowed_paths"] = spaths
                if s_ro is not None:
                    pkt["read_only"] = s_ro
                if s_ws:
                    pkt["workstream"] = s_ws
                if s_acc:
                    pkt["acceptance_cmd"] = s_acc
                if s_cs:
                    pkt["contract_schema"] = s_cs
                if s_rf:
                    pkt["required_fields"] = s_rf
                dep_indices: list[int] = []
                ext_deps: list[int] = []
                for dep in _str_list(raw_it.get("depends_on")):
                    dclean = dep.strip().lstrip("@").lower()
                    if dclean in idx_by_name:
                        if idx_by_name[dclean] < idx:
                            dep_indices.append(idx_by_name[dclean])
                        else:
                            return _fail(
                                f"step dependency {dep!r} creates a forward/self cycle within plan_steps",
                                error_code="dag_cycle",
                            )
                    else:
                        did = _resolve_step_id_ref(conn, scope_id, dep)
                        if did <= 0:
                            return _fail(f"step dependency {dep!r} not found", next="Pass earlier step names or live @names.")
                        ext_deps.append(did)
                norm_specs.append({
                    "name": sname,
                    "lane_key": sname,
                    "role_profile": sprof.name,
                    "objective": sobj,
                    "allowed_paths": spaths,
                    "acceptance_cmd": s_acc,
                    "work_packet": pkt,
                    "depends_on": ext_deps,
                    "depends_on_indices": dep_indices,
                })
            plan_fn = getattr(_bus, "plan_steps", None)
            created_planned: list[dict[str, Any]] = []
            if callable(plan_fn):
                p_res = plan_fn(conn, scope_id, norm_specs, actor_session=canon_caller or session_id)
                if isinstance(p_res, dict) and not p_res.get("ok", True):
                    return _fail(str(p_res.get("error") or "plan_steps failed"), scope_id=scope_id)
                raw_created = (p_res.get("steps") if isinstance(p_res, dict) else p_res) or []
                created_planned = [
                    {
                        "step_id": int(s["step_id"]),
                        "name": str(s.get("lane_key") or s.get("name") or ""),
                        "role": str(s.get("role_profile") or ""),
                    }
                    for s in raw_created
                    if isinstance(s, dict)
                ]
            else:
                created_ids: list[int] = []
                for spec in norm_specs:
                    deps_resolved = list(spec["depends_on"])
                    for di in spec["depends_on_indices"]:
                        if 0 <= di < len(created_ids):
                            deps_resolved.append(created_ids[di])
                    sid_new = _driver._create_step(
                        conn,
                        scope_id,
                        name=spec["name"],
                        role_profile=spec["role_profile"],
                        objective=spec["objective"],
                        allowed_paths=spec["allowed_paths"],
                        acceptance_cmd=spec["acceptance_cmd"],
                        depends_on=deps_resolved,
                        requires_verdict=False,
                        lane_key=spec["lane_key"],
                        extra_packet={k: v for k, v in spec["work_packet"].items() if k not in ("objective", "allowed_paths")},
                    )
                    created_ids.append(int(sid_new))
                    created_planned.append({
                        "step_id": int(sid_new),
                        "name": spec["name"],
                        "role": spec["role_profile"],
                    })
            _driver.signal_board_event()
            return _ok(scope_id=scope_id, action="plan_steps", planned=created_planned, count=len(created_planned))

        if action in ("cancel", "reparent", "skip", "requeue"):
            is_owner_or_coord, _ = _is_task_owner_or_coord(conn, scope_id, scope_row, canon_caller)
            if session_id and not is_owner_or_coord:
                return _fail(f"Only @coordinator or scope owner may {action} tasks.", error_code="unauthorized")
            task_ref = args.get("task") if args.get("task") is not None else args.get("step_id")
            target_sid = _resolve_step_id_ref(conn, scope_id, task_ref)
            if target_sid <= 0:
                return _fail(f"task {task_ref!r} not found in scope {scope_id!r}", next="Call hive_task(action='dag') to inspect task IDs.")
            target_step = _driver._step_fetch(conn, scope_id, target_sid)
            if not target_step:
                return _fail(f"task #{target_sid} not found in scope {scope_id!r}")
            reason_t = _text(args.get("summary") or args.get("reason"), "summary", limit=2000).strip()

            if action == "cancel":
                cancel_fn = getattr(_bus, "step_cancel", None)
                if callable(cancel_fn):
                    c_res = cancel_fn(conn, scope_id, target_sid, actor_session=canon_caller or session_id, reason=reason_t)
                    if isinstance(c_res, dict) and not c_res.get("ok", True):
                        return _fail(str(c_res.get("error") or "step cancel failed"), scope_id=scope_id)
                else:
                    _driver._mark_step_terminal(conn, scope_id, target_sid, "cancelled")
                if hasattr(_bus, "claim_release_all"):
                    with contextlib.suppress(Exception):
                        _bus.claim_release_all(conn, scope_id, f"step:{target_sid}")
                _driver.signal_board_event()
                return _ok(scope_id=scope_id, action="cancel", step_id=target_sid, status="cancelled")

            if action == "skip":
                skip_fn = getattr(_bus, "step_skip", None)
                if callable(skip_fn):
                    s_res = skip_fn(conn, scope_id, target_sid, actor_session=canon_caller or session_id, reason=reason_t)
                    if isinstance(s_res, dict) and not s_res.get("ok", True):
                        return _fail(str(s_res.get("error") or "step skip failed"), scope_id=scope_id)
                else:
                    _driver._mark_step_terminal(conn, scope_id, target_sid, "skipped")
                if hasattr(_bus, "claim_release_all"):
                    with contextlib.suppress(Exception):
                        _bus.claim_release_all(conn, scope_id, f"step:{target_sid}")
                _driver.signal_board_event()
                return _ok(scope_id=scope_id, action="skip", step_id=target_sid, status="skipped")

            if action == "reparent":
                raw_deps_rp = args.get("depends_on")
                new_deps: list[int] = []
                for dep in _str_list(raw_deps_rp):
                    did = _resolve_step_id_ref(conn, scope_id, dep)
                    if did <= 0:
                        return _fail(f"depends_on target {dep!r} not found", next="Pass valid step IDs or @names.")
                    if did not in new_deps:
                        new_deps.append(did)
                if new_deps and _has_dag_cycle(conn, scope_id, target_sid, new_deps):
                    return _fail("Circular depends_on detected; cannot reparent.", error_code="dag_cycle")
                rep_fn = getattr(_bus, "step_reparent", None)
                if callable(rep_fn):
                    r_res = rep_fn(conn, scope_id, target_sid, new_deps, actor_session=canon_caller or session_id)
                    if isinstance(r_res, dict) and not r_res.get("ok", True):
                        return _fail(str(r_res.get("error") or "step reparent failed"), scope_id=scope_id)
                else:
                    _driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET depends_on_json = ? WHERE scope_id = ? AND step_id = ?",
                            (json.dumps(new_deps), scope_id, target_sid),
                        ),
                    )
                _driver.signal_board_event()
                return _ok(scope_id=scope_id, action="reparent", step_id=target_sid, depends_on=new_deps)

            # action == "requeue"
            cur_st = str(target_step.get("status") or "").lower()
            is_step_orphaned = bool(int(target_step.get("orphaned") or 0))
            if not is_step_orphaned and cur_st == "active":
                cs_step = str(target_step.get("child_session") or "").strip()
                if cs_step:
                    mr_step = _bus.member_row(conn, scope_id, cs_step)
                    if mr_step is not None:
                        pid_step = int(mr_step.get("owner_pid") or 0)
                        ep_step = str(mr_step.get("boot_epoch_id") or "").strip()
                        if (
                            int(mr_step.get("orphaned") or 0) == 1
                            or (ep_step and ep_step != _bus.BOOT_EPOCH_ID)
                            or (pid_step > 0 and pid_step != os.getpid() and not _bus._pid_is_alive(pid_step))
                        ):
                            is_step_orphaned = True
            if cur_st == "active" and not is_step_orphaned:
                return _fail(f"task #{target_sid} is currently active; cancel or wait for submission before requeuing.")
            cur_att = max(0, int(target_step.get("attempt") or 0))
            cur_max = max(1, int(target_step.get("max_attempts") or 2))
            new_max = max(cur_max, cur_att + 1)

            def _requeue_tx() -> None:
                cols_st = set(_bus._cols(conn, "steps")) if hasattr(_bus, "_cols") else set()
                orph_sql = ", orphaned = 0" if "orphaned" in cols_st else ""
                conn.execute(
                    f"UPDATE steps SET status = 'pending', child_session = NULL, subagent_id = NULL, "
                    f"started_ts = NULL, ended_ts = NULL, escalation_json = NULL, max_attempts = ?{orph_sql} "
                    f"WHERE scope_id = ? AND step_id = ?",
                    (new_max, scope_id, target_sid),
                )

            _driver._db_write(conn, _requeue_tx)
            _driver.signal_board_event()
            return _ok(scope_id=scope_id, action="requeue", step_id=target_sid, status="pending", max_attempts=new_max, recovered_orphan=is_step_orphaned)

        return _fail("action must be one of: dag, claim, split, plan_steps, lease, checkpoint, adopt_winner, cancel, reparent, skip, requeue")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_task failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def hive_review(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args = _unwrap_args(args)
    conn = None
    close_conn = False
    try:
        conn, _, close_conn = _connect_for_session(args, session_id)
        if conn is None:
            return _no_conn_fail(args)
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        action = _text(args.get("action"), "action", limit=32).strip().lower()
        if not action:
            return _fail("action is required", next="Pass action='open'|'critique'|'vote'|'resolve'|'status'.")
        scope_row = _bus.scope_get(conn, scope_id) or {}
        root_id = str(scope_row.get("root_swarm_id") or scope_id)
        canon_caller = _canonical_session(conn, scope_id, session_id) if session_id else ""
        caller_name = _caller_name(conn, scope_id, session_id)
        ctx = kwargs.get("ctx") or get_ctx()
        labels = _driver._scope_session_labels(conn, scope_id, scope_row)

        if action == "open":
            art_ref = _text(args.get("artifact_ref"), "artifact_ref", limit=256).strip()
            if not art_ref:
                return _fail("artifact_ref is required for action='open'")
            reviewers = _str_list(args.get("reviewers"))
            rubric = _str_list(args.get("rubric"))
            q_mode = _text(args.get("quorum_mode"), "quorum_mode", limit=24).strip().lower() or "majority"
            min_v = _int(args.get("min_votes"), 0, low=0)
            of_n = max(1, min_v, len(reviewers))
            if min_v > 0:
                need_app = min_v
            elif q_mode == "unanimous":
                need_app = of_n
            elif q_mode == "super":
                need_app = max(1, (2 * of_n + 2) // 3)
            else:
                need_app = (of_n // 2) + 1 if of_n > 1 else 1
            blind = bool(_parse_bool(args.get("blind"), True))
            ab_swap = bool(_parse_bool(args.get("ab_swap"), False))
            max_rounds = _int(args.get("max_rounds"), 2, low=1)
            cross_family_judge = ""
            if _policies is not None and callable(getattr(_policies, "infer_model_family", None)):
                author_row = _bus.member_row(conn, scope_id, canon_caller or session_id) if (canon_caller or session_id) else None
                author_fam = _policies.infer_model_family(str((author_row or {}).get("model") or ""))
                if author_fam != "unknown" and not reviewers:
                    roster_cands = conn.execute(
                        "SELECT role_name, child_session, model FROM roster WHERE scope_id = ? AND state != 'retired'",
                        (scope_id,),
                    ).fetchall()
                    for rc in roster_cands:
                        rc_cs = str(rc["child_session"] or "")
                        if rc_cs and rc_cs not in {canon_caller, session_id}:
                            if _policies.infer_model_family(str(rc["model"] or "")) not in ("unknown", author_fam):
                                cross_family_judge = str(rc["role_name"] or rc_cs)
                                reviewers = [cross_family_judge]
                                break
            res = _bus.review_open(
                conn,
                scope_id,
                art_ref,
                author_session=canon_caller or session_id,
                author_name=caller_name,
                rubric=rubric,
                reviewers=reviewers,
                quorum={"approve": need_app, "of": of_n},
                blind=blind,
                max_rounds=max_rounds,
            )
            if isinstance(res, dict) and not res.get("ok", True):
                return _fail(str(res.get("error") or "review open failed"), scope_id=scope_id)
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                review_id=res["review_id"],
                artifact_ref=res["artifact_ref"],
                state=res["state"],
                round=res["round"],
                max_rounds=res["max_rounds"],
                quorum=res["quorum"],
                blind=res["blind"],
                ab_swap=ab_swap,
                **({"cross_family_judge": cross_family_judge} if cross_family_judge else {}),
                reviewers=[f"@{labels.get(r, r)}" if r in labels else r for r in (res.get("reviewers") or [])],
            )

        if action == "critique":
            review_id = _int(args.get("review_id"), 0, low=0)
            body = _text(args.get("body"), "body", limit=4000).strip()
            if review_id <= 0 or not body:
                return _fail("review_id and non-empty body are required for action='critique'")
            verdict_data = _parse_json_dict_arg(args.get("verdict_data"))
            checks_list = _parse_json_list_arg(args.get("checks"))
            artifacts_produced = _str_list(args.get("artifacts_produced"))
            structured_output = _parse_json_dict_arg(args.get("structured_output"))
            s_bundle = {
                k: v
                for k, v in (
                    ("verdict_data", verdict_data),
                    ("checks", checks_list),
                    ("artifacts_produced", artifacts_produced),
                    ("structured_output", structured_output),
                )
                if v
            }
            c_errs = _validate_contract_requirements(args, structured_payload=s_bundle)
            if c_errs:
                return _fail(
                    "Review critique does not satisfy contract: " + "; ".join(c_errs),
                    error_code="contract_incomplete",
                    missing=c_errs,
                    scope_id=scope_id,
                )
            severity = _text(args.get("severity"), "severity", limit=24).strip().lower() or "nit"
            target_s = _text(args.get("target"), "target", limit=256).strip()
            findings = [{"target": target_s, "severity": severity, "summary": body}] if target_s else []
            anchor = _parse_anchor(target_s) if target_s else {}
            res = _bus.review_critique(
                conn,
                scope_id,
                review_id,
                reviewer_session=canon_caller or session_id or caller_name,
                reviewer_name=caller_name,
                summary=body,
                findings=findings,
                severity=severity,
                anchor=anchor,
            )
            if isinstance(res, dict) and not res.get("ok", True):
                return _fail(str(res.get("error") or "review critique failed"), scope_id=scope_id)
            _driver.signal_board_event()
            return _ok(
                scope_id=scope_id,
                review_id=res["review_id"],
                state=res["state"],
                round=res["round"],
                change_requests_count=len(res.get("change_requests") or []),
                **s_bundle,
            )

        if action == "vote":
            review_id = _int(args.get("review_id"), 0, low=0)
            decision = _text(args.get("decision"), "decision", limit=32).strip().lower()
            if review_id <= 0 or not decision:
                return _fail("review_id and decision are required for action='vote'")
            body = _text(args.get("body"), "body", limit=4000).strip()
            verdict_data = _parse_json_dict_arg(args.get("verdict_data"))
            checks_list = _parse_json_list_arg(args.get("checks"))
            artifacts_produced = _str_list(args.get("artifacts_produced"))
            structured_output = _parse_json_dict_arg(args.get("structured_output"))
            s_bundle = {
                k: v
                for k, v in (
                    ("verdict_data", verdict_data),
                    ("checks", checks_list),
                    ("artifacts_produced", artifacts_produced),
                    ("structured_output", structured_output),
                )
                if v
            }
            c_errs = _validate_contract_requirements(args, structured_payload=s_bundle)
            if c_errs:
                return _fail(
                    "Review vote does not satisfy contract: " + "; ".join(c_errs),
                    error_code="contract_incomplete",
                    missing=c_errs,
                    scope_id=scope_id,
                )
            res = _bus.review_vote(
                conn,
                scope_id,
                review_id,
                reviewer_session=canon_caller or session_id or caller_name,
                reviewer_name=caller_name,
                decision=decision,
                rationale=body,
            )
            if isinstance(res, dict) and not res.get("ok", True):
                return _fail(str(res.get("error") or "review vote failed"), scope_id=scope_id)
            if s_bundle:
                with contextlib.suppress(Exception):
                    _bus.artifact_add(
                        conn,
                        scope_id,
                        canon_caller or session_id or caller_name,
                        f"review-{review_id}-vote",
                        type_value="verdict",
                        body=json.dumps({"decision": decision, "rationale": body, **s_bundle}, ensure_ascii=False)[:16000],
                        meta={"kind": "review_vote", "review_id": review_id, "decision": decision, **s_bundle},
                    )
            _driver.signal_board_event()
            r_state = str(res.get("state") or "")
            author_sid = str(res.get("author_session") or "")
            if r_state in ("changes_requested", "escalated", "converged") and author_sid and author_sid not in {canon_caller, session_id}:
                with contextlib.suppress(Exception):
                    _driver.notify_owner_or_wake(
                        conn,
                        root_id,
                        scope_id,
                        author_sid,
                        f"Review #{res['review_id']} ({res['artifact_ref']}) reached state='{r_state}'.",
                        ctx=ctx,
                        by_session=canon_caller or caller_name,
                    )
            return _ok(
                scope_id=scope_id,
                review_id=res["review_id"],
                state=r_state,
                round=res["round"],
                votes_cast_count=res["votes_cast_count"],
                votes_expected=res["votes_expected"],
                sealed=res["sealed"],
                quorum=res["quorum"],
                **s_bundle,
            )

        if action == "resolve":
            review_id = _int(args.get("review_id"), 0, low=0)
            if review_id <= 0:
                return _fail("review_id is required for action='resolve'")
            body = _text(args.get("body") or args.get("target"), "body", limit=2000).strip()
            res = _bus.review_resolve(
                conn,
                scope_id,
                review_id,
                actor_session=canon_caller or session_id,
                resolution=body,
                next_round=True,
            )
            if isinstance(res, dict) and not res.get("ok", True):
                return _fail(str(res.get("error") or "review resolve failed"), scope_id=scope_id)
            _driver.signal_board_event()
            open_crs = sum(1 for c in (res.get("change_requests") or []) if isinstance(c, dict) and not c.get("resolved"))
            return _ok(
                scope_id=scope_id,
                review_id=res["review_id"],
                state=res["state"],
                round=res["round"],
                open_change_requests=open_crs,
            )

        if action == "status":
            review_id = _int(args.get("review_id"), 0, low=0)
            art_ref = _text(args.get("artifact_ref"), "artifact_ref", limit=256).strip()
            res = _bus.review_status(
                conn,
                scope_id,
                review_id,
                artifact_ref=art_ref,
                viewer_session=canon_caller or session_id,
            )
            return json.dumps(res)

        return _fail("action must be one of: open, critique, vote, resolve, status")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_review failed: %s", exc)
        return _fail(f"internal error: {exc}")
    finally:
        if close_conn and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


TOOL_HANDLERS = {
    "hive_submit": hive_submit,
    "hive_post": hive_post,
    "hive_inbox": hive_inbox,
    "hive_memory": hive_memory,
    "hive_artifact": hive_artifact,
    "hive_task": hive_task,
    "hive_review": hive_review,
    "hive_scope": hive_scope,
    "hive_spawn": hive_spawn,
}

LEGACY_TOOL_HANDLERS = {
    "hive_escalate": hive_escalate,
    "hive_claim": hive_claim,
    "hive_wake": hive_wake,
}

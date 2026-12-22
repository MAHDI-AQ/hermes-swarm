"""Wave 28.4 — 3-tier file-brain layout, single-writer ownership and atomic IO.

Tier 1 — Durable Project & Domain Cortex (``<project_or_space>/.swarm/brain/``)::

    NORTH_STAR.md          single writer: Primary
    ledger.json            single transactional writer: :mod:`._brain.ledger` under lock
    HANDOVER.md            single writer: Primary (rolling shift handovers)
    domains/<slug>/BRIEF.md  single writer: that domain's owner

Tier 2 — Active Mission & Workstream Desks (``plugin-data/hermes-swarm/missions/<scope_id>/``)::

    coordinator/PLAN.json, FOCUS.md, OPS_LOG.md      single writer: @coordinator
    workstreams/<ws_slug>/WS_PLAN.md, RESEARCH.md, EVIDENCE.md
                                                     single writer: that workstream's @lead

Tier 3 — Dispensable Worker "Flight Recorder" Leases (``.../<scope_id>/leases/<step>_<role>_<hash4>/``)::

    COMPASS.md, CHECKLIST.json, NOTES.md, raw_logs/  single writer: that exact worker session

Helpers (``@briefer``, ``@chore``, ``@toolsmith``, ``@secretary``, ``@refinery``,
``@stewards``) are STATELESS: they never get a lease directory.

Every file writer is atomic (temp file + fsync + ``os.replace``) and serialized by an
OS advisory file lock stored outside the user's git tree, so a crash or a concurrent
reader never observes a half-written file.
"""

from __future__ import annotations

from collections.abc import Mapping
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import weakref
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

try:  # pragma: no cover - platform switch
    import fcntl  # type: ignore
except Exception:  # pragma: no cover - Windows
    fcntl = None  # type: ignore

try:  # pragma: no cover - platform switch
    import msvcrt  # type: ignore
except Exception:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore

# ── canonical names ─────────────────────────────────────────────────────────
SWARM_DIRNAME = ".swarm"
BRAIN_DIRNAME = "brain"
NORTH_STAR_FILENAME = "NORTH_STAR.md"
LEDGER_FILENAME = "ledger.json"
OUTCOMES_FILENAME = "outcomes.json"
HANDOVER_FILENAME = "HANDOVER.md"
ARCHIVE_DIRNAME = "archive"
DOMAINS_DIRNAME = "domains"
BRIEF_FILENAME = "BRIEF.md"

MISSIONS_DIRNAME = "missions"
COORDINATOR_DIRNAME = "coordinator"
WORKSTREAMS_DIRNAME = "workstreams"
LEASES_DIRNAME = "leases"
CARRY_DIRNAME = "_carry"
PLAN_FILENAME = "PLAN.json"
FOCUS_FILENAME = "FOCUS.md"
OPS_LOG_FILENAME = "OPS_LOG.md"
WS_PLAN_FILENAME = "WS_PLAN.md"
RESEARCH_FILENAME = "RESEARCH.md"
EVIDENCE_FILENAME = "EVIDENCE.md"

COMPASS_FILENAME = "COMPASS.md"
CHECKLIST_FILENAME = "CHECKLIST.json"
NOTES_FILENAME = "NOTES.md"
RAW_LOGS_DIRNAME = "raw_logs"

#: Helper roles are explicitly STATELESS: zero personal lease directory.
HELPER_ROLES: frozenset[str] = frozenset(
    {"briefer", "chore", "toolsmith", "secretary", "refinery", "stewards"}
)
STATELESS_ROLES: frozenset[str] = HELPER_ROLES
_HELPER_ALIASES: frozenset[str] = frozenset({"steward", "helper", "helpers"})

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SAFE_SEG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

DEFAULT_HANDOVER_MAX_ENTRIES = 10


# ── sibling plugin-module bridge ────────────────────────────────────────────
def _plugin_module(name: str) -> Any:
    """Import a sibling plugin module in package or flat/bare mode."""
    pkg_root = (__package__ or "").rpartition(".")[0]
    if pkg_root:
        try:
            return __import__(f"{pkg_root}.{name}", fromlist=["*"])
        except ImportError:
            pass
    root_s = str(Path(__file__).resolve().parent.parent)
    if root_s not in sys.path:
        sys.path.insert(0, root_s)
    return __import__(name, fromlist=["*"])


def default_bus_root() -> Path:
    """``<hermes_home>/plugin-data/swarm-bus`` resolved through ``path_utils`` when present."""
    try:
        pu = _plugin_module("path_utils")
        fn = getattr(pu, "swarm_bus_root", None)
        if callable(fn):
            return Path(fn())
    except Exception:
        pass
    env_home = str(os.environ.get("HERMES_HOME") or "").strip()
    home = Path(env_home).expanduser() if env_home else Path.home() / ".hermes"
    return home / "plugin-data" / "swarm-bus"


# ── time helpers ────────────────────────────────────────────────────────────
def utc_ts() -> float:
    return time.time()


def now_iso(ts: float | None = None) -> str:
    val = utc_ts() if ts is None else float(ts)
    return datetime.fromtimestamp(val, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def month_key(ts: float | None = None) -> str:
    val = utc_ts() if ts is None else float(ts)
    return datetime.fromtimestamp(val, tz=timezone.utc).strftime("%Y-%m")


def realpath_str(path: str | os.PathLike[str]) -> str:
    try:
        return os.path.realpath(os.fspath(path))
    except OSError:
        return os.path.abspath(os.fspath(path))


# ── slugs & segments ────────────────────────────────────────────────────────
def slugify(text: Any, *, fallback: str = "item", max_len: int = 48) -> str:
    raw = str(text or "").strip().lower()
    slug = _SLUG_RE.sub("-", raw).strip("-")
    slug = slug[:max_len].strip("-")
    return slug or fallback


def domain_slug(domain: Any, *, fallback: str = "general") -> str:
    return slugify(domain, fallback=fallback, max_len=48)


def ws_slug(name: Any, *, fallback: str = "general") -> str:
    return slugify(name, fallback=fallback, max_len=40)


def normalize_role(role: Any) -> str:
    return str(role or "").strip().lstrip("@").strip().lower()


def role_slug(role: Any, *, fallback: str = "agent") -> str:
    return slugify(normalize_role(role), fallback=fallback, max_len=32)


def step_slug(step_id: Any, *, fallback: str = "step") -> str:
    raw = str(step_id or "").strip()
    slug = _SLUG_RE.sub("-", raw.lower()).strip("-")[:48].strip("-")
    if slug:
        return slug
    if raw:
        return "s" + hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:8]
    return fallback


#: Pseudo-scope selector IDs that must NEVER materialize as mission/scope directories.
INVALID_SCOPE_IDS: frozenset[str] = frozenset({"all", "*", "__all__"})

#: Exact boilerplate/placeholder tokens rejected from substantive Brain markdown & ledger entries.
_PLACEHOLDER_EXACT: frozenset[str] = frozenset(
    {
        "-",
        "--",
        "...",
        "…",
        "n/a",
        "na",
        "none",
        "null",
        "nil",
        "todo",
        "tbd",
        "fixme",
        "placeholder",
        "lorem ipsum",
        "<todo>",
        "<tbd>",
        "<placeholder>",
        "[todo]",
        "[tbd]",
        "[placeholder]",
        "scope close",
        "scope pause",
        "scope suspend",
        "scope wrap",
        "example requirement",
        "sample requirement",
        "continue from the handoff",
        "continue the active lane from the post-compaction digest.",
        "resume from the latest handover entry and continue the active lane.",
    }
)
_PLACEHOLDER_PREFIXES: tuple[str, ...] = (
    "(none",
    "(no summary",
    "(no findings",
    "(no evidence",
    "(unassigned",
    "(project)",
    "(state the",
    "(define the",
    "(signed interface",
    "(workstream checklist",
    "(deliverable objective",
    "(anything outside",
    "(read .swarm",
    "(the executive",
    "(the milestone",
    "(rules that",
    "(explicitly out",
    "(durable architecture",
    "(verified facts",
    "(ram-first single-wave",
    "(who is doing",
    "(current session",
    "(workspace defaults",
)
_BOILERPLATE_HANDOVER_RE = re.compile(
    r"^(?:"
    r"scope\s+(?:close|closed|pause|paused|suspend|suspended|wrap|wrapped)\.?$"
    r"|user\s+requested\s+/swarm\s+\S+\s+before\s+shift\s+end\.?$"
    r"|shift\s+(?:handover|end|start)\.?$"
    r"|handover\s+entry\.?$"
    r")",
    re.IGNORECASE,
)


def is_invalid_scope_id(scope_id: Any) -> bool:
    """True when *scope_id* is empty or a reserved pseudo-scope selector (e.g. ``'all'``)."""
    raw = str(scope_id or "").strip()
    if not raw:
        return True
    return raw.lower() in INVALID_SCOPE_IDS


def is_placeholder_text(value: Any) -> bool:
    """True when *value* is empty, a template marker, or generic placeholder slop."""
    s = " ".join(str(value or "").strip().split())
    if not s:
        return True
    low = s.lstrip("-*+• ").strip().lower()
    if not low:
        return True
    if low in _PLACEHOLDER_EXACT:
        return True
    if any(low.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES):
        return True
    if re.fullmatch(r"[\s\-_.*#•:;|/\\]+", low):
        return True
    return False


def is_boilerplate_handover_text(value: Any) -> bool:
    """True when *value* is placeholder text or a generic auto-generated handover stub."""
    if is_placeholder_text(value):
        return True
    s = " ".join(str(value or "").strip().split())
    return bool(_BOILERPLATE_HANDOVER_RE.match(s))


def scope_segment(scope_id: Any) -> str:
    """Safe single path segment for ``scope_id`` (no traversal, rejects ``'all'`` pseudo-scope)."""
    raw = str(scope_id or "").strip()
    if not raw:
        raise ValueError("scope_id is required")
    if raw.lower() in INVALID_SCOPE_IDS:
        raise ValueError(f"invalid scope_id (pseudo-scope selector is forbidden): {raw!r}")
    if raw not in (".", "..") and _SAFE_SEG_RE.match(raw):
        return raw
    slug = slugify(raw, fallback="", max_len=64)
    if slug and slug.lower() not in INVALID_SCOPE_IDS:
        suffix = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:4]
        return f"{slug}-{suffix}"
    raise ValueError(f"scope_id cannot be mapped to a safe path segment: {raw!r}")


def is_helper_role(role: Any) -> bool:
    """True when *role* names a stateless Helper (zero lease directory)."""
    norm = normalize_role(role)
    if not norm:
        return False
    slug = _SLUG_RE.sub("-", norm).strip("-")
    if slug in HELPER_ROLES or slug in _HELPER_ALIASES:
        return True
    if slug.startswith("helper") or slug.startswith("stewards"):
        return True
    return False


# ── atomic IO & cross-process locks ─────────────────────────────────────────
_PROCESS_LOCKS: weakref.WeakValueDictionary[str, threading.RLock] = weakref.WeakValueDictionary()
_PROCESS_LOCKS_GUARD = threading.Lock()
_THREAD_LOCAL = threading.local()


def _get_rlock(key: str) -> threading.RLock:
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PROCESS_LOCKS[key] = lock
        return lock


_LOCK_PRUNE_LAST_TS = 0.0
_LOCK_PRUNE_INTERVAL_S = 3600.0
_LOCK_STALE_AGE_S = 86400.0


def _brain_lock_dir() -> Path:
    """Resolve brain lock dir under ``external_state_root()/tmp/brain-locks`` (never ``<REPO_ROOT>``)."""
    try:
        lock_dir = external_state_root() / "tmp" / "brain-locks"
    except Exception:
        lock_dir = Path(tempfile.gettempdir()) / "hermes-swarm-brain-locks"
    return lock_dir


def _prune_stale_locks(lock_dir: Path) -> None:
    global _LOCK_PRUNE_LAST_TS
    now = time.time()
    if now - _LOCK_PRUNE_LAST_TS < _LOCK_PRUNE_INTERVAL_S:
        return
    _LOCK_PRUNE_LAST_TS = now
    with contextlib.suppress(OSError):
        cutoff = now - _LOCK_STALE_AGE_S
        for entry in lock_dir.iterdir():
            if entry.suffix == ".lock" and entry.is_file():
                with contextlib.suppress(OSError):
                    if entry.stat().st_mtime < cutoff:
                        entry.unlink()


def _lock_file_for(path: Path) -> Path:
    """Lock files live under external ``plugin-data/.../state/tmp/brain-locks``, never inside git trees."""
    lock_dir = _brain_lock_dir()
    _prune_stale_locks(lock_dir)
    key = hashlib.sha256(os.path.normcase(realpath_str(path)).encode("utf-8", "replace")).hexdigest()[:24]
    return lock_dir / f"{key}.lock"


def _acquire_os_lock(fh: Any, *, timeout: float, poll: float) -> None:
    deadline = time.monotonic() + max(0.05, float(timeout))
    if fcntl is not None:
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for file lock")
                time.sleep(poll)
    elif msvcrt is not None:  # pragma: no cover - Windows
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for file lock")
                time.sleep(poll)
    else:  # pragma: no cover - exotic platform
        return


def _release_os_lock(fh: Any) -> None:
    with contextlib.suppress(Exception):
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        elif msvcrt is not None:  # pragma: no cover - Windows
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def file_lock(path: str | os.PathLike[str], *, timeout: float = 20.0, poll: float = 0.005):
    """Reentrant (per-thread) + cross-process advisory lock for *path*."""
    target = Path(path).expanduser()
    lock_file = _lock_file_for(target)
    with contextlib.suppress(OSError):
        lock_file.parent.mkdir(parents=True, exist_ok=True)
    rlock = _get_rlock(str(lock_file))
    rlock.acquire()
    depths = getattr(_THREAD_LOCAL, "depths", None)
    if depths is None:
        depths = {}
        _THREAD_LOCAL.depths = depths
    key = str(lock_file)
    depth = int(depths.get(key, 0))
    fh = None
    try:
        if depth == 0:
            fh = open(lock_file, "a+b")
            try:
                _acquire_os_lock(fh, timeout=timeout, poll=poll)
            except Exception:
                with contextlib.suppress(Exception):
                    fh.close()
                fh = None
                raise
        depths[key] = depth + 1
        yield target
    finally:
        depths[key] = max(int(depths.get(key, 1)) - 1, 0)
        if depth == 0 and fh is not None:
            try:
                _release_os_lock(fh)
            finally:
                with contextlib.suppress(Exception):
                    fh.close()
        rlock.release()


def read_text(path: str | os.PathLike[str], default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default


def read_json(path: str | os.PathLike[str], default: Any = None) -> Any:
    raw = read_text(path, "")
    if not raw.strip():
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def atomic_write_text(path: str | os.PathLike[str], text: Any) -> bool:
    """Write *text* to *path* atomically (temp file + fsync + ``os.replace``)."""
    target = Path(path).expanduser()
    tmp = target.parent / (
        f".{target.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp"
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        data = str(text).encode("utf-8", errors="replace")
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            with contextlib.suppress(OSError):
                os.fsync(fh.fileno())
        os.replace(tmp, target)
        return True
    except OSError:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
        return False


def atomic_write_json(path: str | os.PathLike[str], data: Any) -> bool:
    try:
        text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    except (TypeError, ValueError):
        return False
    return atomic_write_text(path, text)


def atomic_append_text(path: str | os.PathLike[str], text: Any, *, ensure_newline: bool = True) -> bool:
    """Append under the file lock by rewriting atomically, so no line is ever lost."""
    target = Path(path).expanduser()
    chunk = str(text)
    if ensure_newline and chunk and not chunk.endswith("\n"):
        chunk += "\n"
    with file_lock(target):
        existing = read_text(target, "")
        if existing and not existing.endswith("\n"):
            existing += "\n"
        return atomic_write_text(target, existing + chunk)


def remove_tree(path: str | os.PathLike[str]) -> bool:
    """Best-effort recursive delete; returns True when the tree is gone."""
    target = Path(path).expanduser()
    if not target.exists():
        return True
    try:
        if target.resolve() == Path(target.resolve().anchor):
            return False
    except OSError:
        return False
    if target.is_symlink() or target.is_file():
        with contextlib.suppress(OSError):
            target.unlink()
        return not target.exists()

    def _onexc(func: Any, p: Any, _exc: Any) -> None:
        with contextlib.suppress(OSError):
            os.chmod(p, 0o700)
            func(p)

    for _ in range(3):
        try:
            try:
                shutil.rmtree(target, onexc=_onexc)
            except TypeError:  # Python < 3.12
                shutil.rmtree(target, onerror=_onexc)
        except OSError:
            pass
        if not target.exists():
            return True
        time.sleep(0.02)
    return not target.exists()


# ── Tier 1: durable project & domain cortex ─────────────────────────────────
_NORTH_STAR_PLACEHOLDER = "(the executive project vision, written and kept current by Primary)"
_GENERIC_TOP_DIRS = frozenset({
    "", ".", "..", ".git", ".swarm", ".venv", "venv", "node_modules", "__pycache__",
    "src", "lib", "app", "pkg", "cmd", "test", "tests", "docs", "doc", "scripts", "build", "dist",
})
_SUBFOLDER_GOAL_RE = re.compile(
    r"(?:subfolder|subdirectory|subdir|folder|directory)\s+[`'\"“”]?([A-Za-z0-9][A-Za-z0-9._-]{0,63})(?:/|[`'\"“”])",
    re.IGNORECASE,
)


def build_north_star(
    primary_session: str = "",
    domain: str = "",
    *,
    vision_anchor: str = "",
    contracts: list[str] | tuple[str, ...] | None = None,
    deliverable_root: str = "",
    scope_id: str = "",
) -> str:
    session = str(primary_session or "").strip() or "(unassigned)"
    domain_txt = str(domain or "").strip() or "(project)"
    clean_vision = " ".join(str(vision_anchor or "").split()).strip()
    if clean_vision:
        vision_line = f"- {clean_vision[:500]}"
    else:
        vision_line = f"- {_NORTH_STAR_PLACEHOLDER}"
    clean_contracts = [str(c).strip()[:240] for c in (contracts or ()) if str(c or "").strip()]
    inv_block = (
        "\n".join(f"- {c}" for c in clean_contracts[:16])
        if clean_contracts
        else "- (rules that must never be violated)"
    )
    meta_lines: list[str] = []
    if str(deliverable_root or "").strip():
        meta_lines.append(f"Deliverable root: {str(deliverable_root).strip()}")
    if str(scope_id or "").strip():
        meta_lines.append(f"Scope: {str(scope_id).strip()}")
    meta_block = ("\n".join(meta_lines) + "\n") if meta_lines else ""
    return (
        "# North Star\n"
        "\n"
        "<!-- hermes-swarm:brain:single-writer=primary -->\n"
        f"Primary session: {session}\n"
        f"Domain: {domain_txt}\n"
        f"{meta_block}"
        "\n"
        "## Vision\n"
        f"{vision_line}\n"
        "\n"
        "## Current Milestone Horizon\n"
        "- (the milestone horizon in flight right now)\n"
        "\n"
        "## Architectural Invariants\n"
        f"{inv_block}\n"
        "\n"
        "## Out-of-Scope Fence\n"
        "- (explicitly out of scope: escalate instead of drifting here)\n"
    )


def format_handover_meta(*, scope_id: Any = "", deliverable_root: Any = "") -> str:
    """Format a machine-readable HTML metadata comment for handover entries."""
    meta: dict[str, str] = {}
    sid = str(scope_id or "").strip()
    droot = str(deliverable_root or "").strip()
    if sid:
        meta["scope_id"] = sid
    if droot:
        meta["deliverable_root"] = droot
    if not meta:
        return ""
    return f"<!-- hermes-swarm:meta {json.dumps(meta, ensure_ascii=False, sort_keys=True)} -->"


def resolve_deliverable_root(
    project_root: str | os.PathLike[str] | None,
    *,
    goal: str = "",
    paths: list[str] | tuple[str, ...] | None = None,
    steps: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...] | None = None,
    allow_missing: bool = False,
) -> str:
    """Resolve greenfield deliverable subfolder inside *project_root* when unambiguous (EL-19 safe).

    Falls back to *project_root* unless all concrete step/claim paths share a single non-generic
    subdirectory inside *project_root* (or the goal explicitly names a subfolder directly inside
    *project_root*). When *allow_missing* is True, accepts a safe non-generic child directory path
    that does not exist on disk yet (rejecting files, hidden dirs, traversal, and symlink escapes).
    """
    raw_root = str(project_root or "").strip()
    if not raw_root:
        return ""
    try:
        base = Path(raw_root).resolve()
    except OSError:
        return raw_root
    if not base.is_dir():
        return raw_root

    def _safe_child(name: str) -> Path | None:
        seg = str(name or "").strip().strip("/\\")
        if (
            not seg
            or seg.startswith(".")
            or seg.lower() in _GENERIC_TOP_DIRS
            or "/" in seg
            or "\\" in seg
            or ".." in seg
        ):
            return None
        try:
            cand = (base / seg).resolve()
            if cand == base or not cand.is_relative_to(base):
                return None
            if cand.is_dir():
                return cand
            if allow_missing and not cand.exists():
                return cand
        except (OSError, ValueError):
            return None
        return None

    # 1. Explicit single shared top-level directory across step/claim paths.
    collected: list[str] = [str(p or "").strip() for p in (paths or ()) if str(p or "").strip()]
    for st in steps or ():
        if not isinstance(st, Mapping):
            continue
        raw_wp = st.get("work_packet_json") or st.get("work_packet")
        wp: Mapping[str, Any] = {}
        if isinstance(raw_wp, Mapping):
            wp = raw_wp
        elif isinstance(raw_wp, str) and raw_wp.strip():
            with contextlib.suppress(Exception):
                parsed = json.loads(raw_wp)
                if isinstance(parsed, Mapping):
                    wp = parsed
        for key in ("allowed_paths", "paths", "review_paths"):
            vals = wp.get(key)
            if isinstance(vals, (list, tuple)):
                collected.extend(str(v or "").strip() for v in vals if str(v or "").strip())
    top_dirs: set[str] = set()
    for p_raw in collected:
        norm = p_raw.replace("\\", "/")
        if norm.startswith("/") or re.match(r"^[A-Za-z]:/", norm):
            try:
                rel = Path(p_raw).resolve().relative_to(base)
                parts = rel.parts
            except (OSError, ValueError):
                continue
        else:
            parts = tuple(seg for seg in norm.split("/") if seg and seg != ".")
        if len(parts) >= 2 and parts[0].lower() not in (".swarm", "scratch"):
            top_dirs.add(parts[0])
    if len(top_dirs) == 1:
        only = next(iter(top_dirs))
        cand = _safe_child(only)
        if cand is not None:
            return str(cand)

    # 2. Explicit subfolder token named in goal (e.g. "inside a new subfolder `my-app/`").
    m = _SUBFOLDER_GOAL_RE.search(str(goal or ""))
    if m:
        cand = _safe_child(m.group(1))
        if cand is not None:
            return str(cand)

    return str(base)


def seed_north_star_if_placeholder(
    brain_dir_or_root: str | os.PathLike[str],
    *,
    primary_session: str = "",
    domain: str = "",
    vision_anchor: str = "",
    contracts: list[str] | tuple[str, ...] | None = None,
    deliverable_root: str = "",
    scope_id: str = "",
) -> bool:
    """Deterministically seed ``NORTH_STAR.md`` if missing or still holding placeholder text."""
    clean_vision = " ".join(str(vision_anchor or "").split()).strip()
    if not clean_vision:
        return False
    bd = resolve_brain_dir(brain_dir_or_root)
    if bd is None:
        return False
    ns_path = bd / NORTH_STAR_FILENAME
    try:
        if ns_path.exists():
            existing = ns_path.read_text(encoding="utf-8", errors="replace")
            if _NORTH_STAR_PLACEHOLDER not in existing:
                return False
        ns_path.parent.mkdir(parents=True, exist_ok=True)
        return bool(
            atomic_write_text(
                ns_path,
                build_north_star(
                    primary_session=primary_session,
                    domain=domain,
                    vision_anchor=clean_vision,
                    contracts=contracts,
                    deliverable_root=deliverable_root,
                    scope_id=scope_id,
                ),
            )
        )
    except OSError:
        return False


def append_ledger_outcome(
    brain_dir_or_root: str | os.PathLike[str],
    entry: Mapping[str, Any],
    *,
    max_entries: int = 200,
) -> dict[str, Any]:
    """Idempotently append/update a scope outcome record in ``outcomes.json`` (atomic, zero LLM).

    Kept strictly separate from ``ledger.json`` (requirement items owned by ``_brain/ledger.py``)
    so the two schemas never clobber or silently drop each other.
    """
    scope_id = str(entry.get("scope_id") or "").strip()
    if not scope_id:
        return {"ok": False, "error": "missing_scope_id"}
    bd = resolve_brain_dir(brain_dir_or_root)
    if bd is None:
        return {"ok": False, "error": "invalid_brain_dir"}
    outcomes_path = bd / OUTCOMES_FILENAME
    try:
        outcomes_path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(outcomes_path):
            rows: list[dict[str, Any]] = []
            if outcomes_path.exists():
                with contextlib.suppress(Exception):
                    loaded = json.loads(outcomes_path.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(loaded, list):
                        rows = [dict(r) for r in loaded if isinstance(r, Mapping)]
            rec = dict(entry)
            rec["scope_id"] = scope_id
            rows = [r for r in rows if str(r.get("scope_id") or "") != scope_id]
            rows.append(rec)
            cap = max(1, int(max_entries or 200))
            if len(rows) > cap:
                rows = rows[-cap:]
            ok = atomic_write_text(outcomes_path, json.dumps(rows, indent=2, sort_keys=True, default=str) + "\n")
        return {"ok": bool(ok), "path": str(outcomes_path), "count": len(rows)}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def build_proof_capsule(
    scope_id: str,
    *,
    deliverable_root: str = "",
    verified: bool = False,
    cancelled: bool = False,
    summary: str = "",
    deliverables_count: int = 0,
    proof_artifacts: list[dict[str, Any]] | None = None,
    checks_count: int = 0,
    ts: float | None = None,
) -> dict[str, Any]:
    """Build a compact deterministic proof capsule summarizing a closed scope (zero LLM)."""
    proof_list = [p for p in (proof_artifacts or []) if isinstance(p, Mapping)]
    refs = [
        {
            "id": p.get("id"),
            "name": str(p.get("name") or "")[:120],
            "type": str(p.get("type") or "")[:32],
            "mime_type": str(p.get("mime_type") or "")[:64],
        }
        for p in proof_list[:12]
    ]
    return {
        "schema": "proof_capsule.v1",
        "scope_id": str(scope_id or ""),
        "deliverable_root": str(deliverable_root or ""),
        "verified": bool(verified) and not bool(cancelled),
        "cancelled": bool(cancelled),
        "summary": " ".join(str(summary or "").split()).strip()[:300],
        "deliverables_count": max(0, int(deliverables_count or 0)),
        "proof_count": len(proof_list),
        "checks_count": max(0, int(checks_count or 0)),
        "proof_refs": refs,
        "ts": float(ts if ts is not None else time.time()),
    }


def build_handover_header(primary_session: str = "") -> str:
    session = str(primary_session or "").strip() or "(unassigned)"
    return (
        "# Handover\n"
        "\n"
        "<!-- hermes-swarm:brain:single-writer=primary -->\n"
        f"Primary session: {session}\n"
        "Rolling window of the latest shift handovers; older entries roll into "
        "`archive/handover-YYYY-MM.md`.\n"
    )


def build_domain_brief(domain: str) -> str:
    slug = domain_slug(domain)
    label = str(domain or "").strip() or slug
    return (
        f"# Domain Brief — {label}\n"
        "\n"
        f"<!-- hermes-swarm:brain:single-writer=domain:{slug} -->\n"
        f"Domain: {slug}\n"
        "\n"
        "## Architecture & Runbooks\n"
        "- (durable architecture notes, SSH commands and working runbooks for this domain)\n"
        "\n"
        "## Verified Domain Facts\n"
        "- (verified facts distilled from closed workstreams)\n"
    )


def _hermes_home() -> Path:
    """Resolve ``$HERMES_HOME`` directly so throwaway test/benchmark homes stay isolated."""
    env_home = str(os.environ.get("HERMES_HOME") or "").strip()
    return Path(env_home).expanduser() if env_home else Path.home() / ".hermes"


def external_state_root(
    *,
    hermes_home: str | os.PathLike[str] | None = None,
) -> Path:
    """Canonical runtime state root under ``$HERMES_HOME/plugin-data/hermes-swarm/state``.

    Delegates to ``path_utils.hermes_swarm_state_root()`` (EL-13).
    """
    base_home = Path(hermes_home).expanduser() if hermes_home is not None else _hermes_home()
    pu = _plugin_module("path_utils")
    if pu is not None and callable(getattr(pu, "hermes_swarm_state_root", None)):
        with contextlib.suppress(Exception):
            return Path(pu.hermes_swarm_state_root(base_home))
    return base_home / "plugin-data" / "hermes-swarm" / "state"


def external_project_state_dir(project_root: str | os.PathLike[str] | None = None) -> Path:
    """Project-durable external state dir under ``$HERMES_HOME/plugin-data/hermes-swarm/state/projects/<hash12>/``.

    Holds cross-scope durable project state (``wiki/``, ``brain/{NORTH_STAR,HANDOVER,ledger}``,
    ``rubrics/``, ``outbox/``, ``quarantine/``). Pure path resolver (never creates directories).
    """
    return external_scope_state_dir(scope_id=None, project_root=project_root)


def external_scope_state_dir(
    scope_id: Any = None,
    project_root: str | os.PathLike[str] | None = None,
    *,
    hermes_home: str | os.PathLike[str] | None = None,
) -> Path:
    """External state dir under ``$HERMES_HOME/plugin-data/hermes-swarm/state/`` (zero repo pollution).

    2-tier external layout:
    - **Scope-ephemeral state** (``leases/``, ``close_hooks/``, ``port_leases.sqlite``):
      when *scope_id* is given, resolves to ``.../state/scopes/<scope_id>/``.
    - **Project-durable state** (``wiki/``, ``brain/{NORTH_STAR,HANDOVER,ledger}``,
      ``rubrics/``, ``outbox/``, ``quarantine/``): when *scope_id* is omitted/``None``,
      derives a stable 12-char hash slug from resolved *project_root* under
      ``.../state/projects/<hash12>/``.

    Pure path resolver (never creates directories).
    """
    state_root = external_state_root(hermes_home=hermes_home)
    raw_scope = str(scope_id or "").strip() if scope_id is not None else ""
    if raw_scope:
        return state_root / "scopes" / scope_segment(raw_scope)
    if project_root is not None and str(project_root).strip():
        resolved = os.path.normcase(realpath_str(project_root))
        h12 = hashlib.sha256(resolved.encode("utf-8", "replace")).hexdigest()[:12]
        return state_root / "projects" / h12
    return state_root / "projects" / "default"


def resolve_project_swarm_dir(
    project_root_or_space: str | os.PathLike[str],
    *,
    in_repo_state: bool | None = None,
    swarm_dir: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve the **project-durable** swarm state dir (always omits ``scope_id``)."""
    return resolve_swarm_dir(
        project_root_or_space,
        scope_id=None,
        in_repo_state=in_repo_state,
        swarm_dir=swarm_dir,
    )


def _is_external_state_dir(p: Path) -> bool:
    """True when *p* already points at ``.../plugin-data/hermes-swarm/state/(scopes|projects)/<id>``
    (or legacy ``.../plugins/hermes-swarm/state/(scopes|projects)/<id>``).
    """
    try:
        return (
            p.parent.name.lower() in ("scopes", "projects")
            and p.parent.parent.name.lower() == "state"
            and p.parent.parent.parent.name.lower() == "hermes-swarm"
            and p.parent.parent.parent.parent.name.lower() in ("plugin-data", "plugins")
        )
    except Exception:
        return False


def resolve_swarm_dir(
    project_root_or_space: str | os.PathLike[str],
    scope_id: Any = None,
    in_repo_state: bool | None = None,
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    hermes_home: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve the swarm state dir for *project_root_or_space*.

    Returns ``<project_root>/.swarm`` only when *in_repo_state* is ``True`` or when
    ``<project_root>/.swarm`` already exists (with *in_repo_state* unset). Clean repos
    without pre-existing ``.swarm/`` route to :func:`external_scope_state_dir` under
    ``$HERMES_HOME/plugin-data/hermes-swarm/state/...`` so zero ``.swarm/`` files pollute
    deliverables. Never creates directories.
    """
    p = Path(project_root_or_space).expanduser()
    name = p.name.lower()
    if name == SWARM_DIRNAME:
        return p
    if name == BRAIN_DIRNAME and (p.parent.name.lower() == SWARM_DIRNAME or _is_external_state_dir(p.parent)):
        return p.parent
    if _is_external_state_dir(p):
        return p
    if swarm_dir is not None:
        return Path(swarm_dir).expanduser()
    if in_repo_state is True or (in_repo_state is None and (p / SWARM_DIRNAME).exists()):
        return p / SWARM_DIRNAME
    return external_scope_state_dir(scope_id=scope_id, project_root=p, hermes_home=hermes_home)


def brain_dir(
    project_root_or_space: str | os.PathLike[str],
    scope_id: Any = None,
    in_repo_state: bool | None = None,
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
) -> Path:
    """``<swarm_state_dir>/brain`` (in-repo ``.swarm/brain`` only when opted in or pre-existing)."""
    p = Path(project_root_or_space).expanduser()
    if p.name.lower() == BRAIN_DIRNAME and (p.parent.name.lower() == SWARM_DIRNAME or _is_external_state_dir(p.parent)):
        return p
    return (
        resolve_swarm_dir(p, scope_id=scope_id, in_repo_state=in_repo_state, swarm_dir=swarm_dir)
        / BRAIN_DIRNAME
    )


def resolve_brain_dir(
    target: str | os.PathLike[str],
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    scope_id: Any = None,
    in_repo_state: bool | None = None,
) -> Path:
    """Forgiving resolver: project root, ``.swarm`` dir, external state dir, brain dir, or any brain file."""
    p = Path(target).expanduser()
    if p.name.lower() in (LEDGER_FILENAME, HANDOVER_FILENAME, NORTH_STAR_FILENAME):
        p = p.parent
    if (p / SWARM_DIRNAME).is_dir():
        return p / SWARM_DIRNAME / BRAIN_DIRNAME
    if p.name.lower() == SWARM_DIRNAME or _is_external_state_dir(p):
        return p / BRAIN_DIRNAME
    if p.name.lower() == BRAIN_DIRNAME:
        return p
    if (
        (p / NORTH_STAR_FILENAME).is_file()
        or (p / HANDOVER_FILENAME).is_file()
        or (p / LEDGER_FILENAME).is_file()
        or (p / DOMAINS_DIRNAME).is_dir()
    ):
        return p
    if swarm_dir is not None:
        return Path(swarm_dir).expanduser() / BRAIN_DIRNAME
    return resolve_swarm_dir(p, scope_id=scope_id, in_repo_state=in_repo_state) / BRAIN_DIRNAME


def domains_dir(
    project_root_or_space: str | os.PathLike[str],
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    scope_id: Any = None,
    in_repo_state: bool | None = None,
) -> Path:
    return (
        brain_dir(project_root_or_space, scope_id=scope_id, in_repo_state=in_repo_state, swarm_dir=swarm_dir)
        / DOMAINS_DIRNAME
    )


def domain_brief_path(
    project_root_or_space: str | os.PathLike[str],
    domain: Any,
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    scope_id: Any = None,
    in_repo_state: bool | None = None,
) -> Path:
    return (
        domains_dir(project_root_or_space, swarm_dir=swarm_dir, scope_id=scope_id, in_repo_state=in_repo_state)
        / domain_slug(domain)
        / BRIEF_FILENAME
    )


def tier1_paths(
    project_root_or_space: str | os.PathLike[str],
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    domain: Any = "",
    scope_id: Any = None,
    in_repo_state: bool | None = None,
) -> dict[str, Path | None]:
    bd = brain_dir(project_root_or_space, scope_id=scope_id, in_repo_state=in_repo_state, swarm_dir=swarm_dir)
    dom = str(domain or "").strip()
    return {
        "brain_dir": bd,
        "north_star": bd / NORTH_STAR_FILENAME,
        "ledger": bd / LEDGER_FILENAME,
        "handover": bd / HANDOVER_FILENAME,
        "domains_dir": bd / DOMAINS_DIRNAME,
        "domain_brief": (bd / DOMAINS_DIRNAME / domain_slug(dom) / BRIEF_FILENAME) if dom else None,
    }


def ensure_project_brain(
    project_root_or_space: str | os.PathLike[str],
    primary_session: str = "",
    domain: Any = "",
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    scope_id: Any = None,
    in_repo_state: bool | None = None,
    deliverable_root: str | os.PathLike[str] | None = None,
    goal: str = "",
    paths: list[str] | tuple[str, ...] | None = None,
    steps: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...] | None = None,
) -> dict[str, Any]:
    """Idempotently provision Tier 1; never clobbers an existing writer's file.

    A missing or unwritable project root is a hard no-op: the brain never creates
    the project directory (or a ``.swarm`` tree) for a workspace that does not exist.
    Clean repos without a pre-existing ``.swarm/`` route to the external state dir
    under ``$HERMES_HOME/plugin-data/hermes-swarm/state/...``, anchored to the
    resolved ``deliverable_root`` so sibling projects never share one parent brain.
    """
    raw_root = str(project_root_or_space or "").strip()
    if not raw_root:
        return {"ok": False, "error": "project root is required", "brain_dir": ""}
    root_path = Path(raw_root).expanduser()
    if not root_path.is_dir():
        return {
            "ok": False,
            "error": f"project root is missing: {root_path}",
            "brain_dir": str(brain_dir(root_path, scope_id=scope_id, in_repo_state=in_repo_state, swarm_dir=swarm_dir)),
        }
    anchor_str = str(deliverable_root or "").strip()
    if anchor_str:
        try:
            anchor_cand = Path(anchor_str).expanduser().resolve()
            base_res = root_path.resolve()
            if anchor_cand != base_res and anchor_cand.is_relative_to(base_res):
                anchor_root = str(anchor_cand)
            elif anchor_cand.is_dir():
                anchor_root = str(anchor_cand)
            else:
                anchor_root = str(base_res)
        except OSError:
            anchor_root = str(root_path)
    elif goal or paths or steps:
        anchor_root = resolve_deliverable_root(
            root_path, goal=goal, paths=paths, steps=steps, allow_missing=True
        )
    else:
        anchor_root = str(root_path)
    anchor_path = Path(anchor_root)
    use_external_for_missing = (
        not anchor_path.is_dir()
        and in_repo_state is not True
        and not (root_path / SWARM_DIRNAME).exists()
        and swarm_dir is None
    )
    if use_external_for_missing:
        bd = external_scope_state_dir(scope_id=scope_id, project_root=anchor_path) / BRAIN_DIRNAME
        dom_s = str(domain or "").strip()
        paths = {
            "brain_dir": bd,
            "north_star": bd / NORTH_STAR_FILENAME,
            "ledger": bd / LEDGER_FILENAME,
            "handover": bd / HANDOVER_FILENAME,
            "domains_dir": bd / DOMAINS_DIRNAME,
            "domain_brief": (bd / DOMAINS_DIRNAME / domain_slug(dom_s) / BRIEF_FILENAME) if dom_s else None,
        }
    else:
        effective_root = anchor_path if anchor_path.is_dir() else root_path
        paths = tier1_paths(
            effective_root,
            swarm_dir=swarm_dir,
            domain=domain,
            scope_id=scope_id,
            in_repo_state=in_repo_state,
        )
    bd = paths["brain_dir"]
    assert bd is not None
    created: list[str] = []
    try:
        bd.mkdir(parents=True, exist_ok=True)
        (bd / DOMAINS_DIRNAME).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "error": f"cannot create brain dir: {exc}", "brain_dir": str(bd)}

    def _ensure(path: Path | None, text: str) -> None:
        if path is None or path.exists():
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        if atomic_write_text(path, text):
            created.append(str(path))

    _ensure(
        paths["north_star"],
        build_north_star(
            primary_session=primary_session,
            domain=domain,
            deliverable_root=anchor_root if anchor_root != str(root_path) else "",
            scope_id=str(scope_id or ""),
        ),
    )
    _ensure(paths["ledger"], "[]\n")
    _ensure(paths["handover"], build_handover_header(primary_session=primary_session))
    if str(domain or "").strip():
        _ensure(paths["domain_brief"], build_domain_brief(domain))

    return {
        "ok": True,
        "brain_dir": str(bd),
        "deliverable_root": anchor_root,
        "north_star": str(paths["north_star"]),
        "ledger": str(paths["ledger"]),
        "handover": str(paths["handover"]),
        "domains_dir": str(paths["domains_dir"]),
        "domain_brief": str(paths["domain_brief"]) if paths["domain_brief"] is not None else None,
        "primary_session": str(primary_session or ""),
        "domain": domain_slug(domain) if str(domain or "").strip() else "",
        "created": created,
        "owners": {
            "north_star": "primary",
            "ledger": "ledger",
            "handover": "primary",
            "domain_brief": f"domain:{domain_slug(domain)}" if str(domain or "").strip() else None,
        },
    }


# ── Tier 2: missions & workstream desks ─────────────────────────────────────
def data_root(bus_root: str | os.PathLike[str] | None = None) -> Path:
    """Mission storage root unified under ``plugin-data/hermes-swarm/state``.

    When *bus_root* is the standard legacy ``.../plugin-data/swarm-bus`` root this
    resolves to ``.../plugin-data/hermes-swarm/state``; any other explicit root keeps
    ``missions/`` under itself so throwaway test roots stay self-contained.
    """
    root = Path(bus_root).expanduser() if bus_root is not None else default_bus_root()
    if root.name.lower() == "swarm-bus":
        return root.parent / "hermes-swarm" / "state"
    return root


def legacy_mission_root(
    bus_root: str | os.PathLike[str] | None = None,
    scope_id: Any = None,
) -> Path | None:
    """Return pre-v0.35.0 ``plugin-data/hermes-swarm/missions/<scope_id>`` if present."""
    if scope_id is None and bus_root is not None:
        bus_root, scope_id = None, bus_root
    if is_invalid_scope_id(scope_id):
        return None
    root = Path(bus_root).expanduser() if bus_root is not None else default_bus_root()
    if root.name.lower() != "swarm-bus":
        return None
    cand = root.parent / "hermes-swarm" / MISSIONS_DIRNAME / scope_segment(scope_id)
    return cand if cand.exists() else None


def missions_root(bus_root: str | os.PathLike[str] | None = None, *, create: bool = False) -> Path:
    root = data_root(bus_root) / MISSIONS_DIRNAME
    if create:
        with contextlib.suppress(OSError):
            root.mkdir(parents=True, exist_ok=True)
    return root


def mission_root(
    bus_root: str | os.PathLike[str] | None = None,
    scope_id: Any = None,
    *,
    create: bool = False,
) -> Path:
    """``<missions_root>/<scope_id>``. ``mission_root(scope_id)`` uses the default bus root."""
    if scope_id is None and bus_root is not None:
        bus_root, scope_id = None, bus_root
    if is_invalid_scope_id(scope_id):
        raise ValueError(f"invalid scope_id for mission_root: {scope_id!r}")
    seg = scope_segment(scope_id)
    mroot = missions_root(bus_root, create=create)
    root = mroot / seg
    if not create and not root.exists():
        legacy = legacy_mission_root(bus_root, scope_id)
        if legacy is not None:
            return legacy
    try:
        mroot_res = Path(realpath_str(mroot))
        root_res = Path(realpath_str(root))
        if root_res == mroot_res or mroot_res not in root_res.parents:
            raise ValueError(f"mission_root escapes missions root: {scope_id!r}")
    except OSError as exc:
        raise ValueError(f"cannot validate mission_root path: {exc}") from exc
    if create:
        with contextlib.suppress(OSError):
            root.mkdir(parents=True, exist_ok=True)
    return root


def coordinator_dir(bus_root: str | os.PathLike[str] | None, scope_id: Any, *, create: bool = False) -> Path:
    path = mission_root(bus_root, scope_id, create=create) / COORDINATOR_DIRNAME
    if create:
        with contextlib.suppress(OSError):
            path.mkdir(parents=True, exist_ok=True)
    return path


def workstream_dir(
    bus_root: str | os.PathLike[str] | None,
    scope_id: Any,
    ws_slug: Any,
    *,
    create: bool = False,
) -> Path:
    seg = ws_slug_of(ws_slug)
    path = mission_root(bus_root, scope_id, create=create) / WORKSTREAMS_DIRNAME / seg
    if create:
        with contextlib.suppress(OSError):
            path.mkdir(parents=True, exist_ok=True)
    return path


def ws_slug_of(name: Any) -> str:
    """Normalize a workstream slug without clobbering *ws_slug* the function."""
    return ws_slug(name, fallback="general")


def leases_root(bus_root: str | os.PathLike[str] | None, scope_id: Any, *, create: bool = False) -> Path:
    path = mission_root(bus_root, scope_id, create=create) / LEASES_DIRNAME
    if create:
        with contextlib.suppress(OSError):
            path.mkdir(parents=True, exist_ok=True)
    return path


def lease_id(step_id: Any, role: Any) -> str:
    """Stable ``<step_id>_<role>_<hash4>`` lease identifier."""
    rs = role_slug(role)
    ss = step_slug(step_id)
    raw = f"{str(step_id or '').strip()}|{rs}"
    h = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:4]
    return f"{ss}_{rs}_{h}"


def lease_dir(bus_root: str | os.PathLike[str] | None, scope_id: Any, step_id: Any, role: Any) -> Path | None:
    """Lease directory for a Worker/Judge seat; ``None`` for stateless Helpers.

    Wave 30.1C: a ``ram_ephemeral`` scope has no on-disk lease folder at all, so ``None`` is
    returned and the caller keeps COMPASS/CHECKLIST/NOTES in the in-memory brain state until
    the scope auto-promotes to ``disk_durable``.
    """
    if is_helper_role(role):
        return None
    with contextlib.suppress(Exception):
        if resolve_scope_storage_mode(scope_id, bus_root) == "ram_ephemeral":
            return None
    return leases_root(bus_root, scope_id) / lease_id(step_id, role)


def raw_logs_dir(bus_root: str | os.PathLike[str] | None, scope_id: Any, step_id: Any, role: Any) -> Path | None:
    ldir = lease_dir(bus_root, scope_id, step_id, role)
    return None if ldir is None else ldir / RAW_LOGS_DIRNAME


# ── single-writer ownership ─────────────────────────────────────────────────
_OWNER_ALIASES: dict[str, frozenset[str]] = {
    "primary": frozenset({"primary", "scope_close", "handover"}),
    "ledger": frozenset({"ledger", "ledger.py", "_brain.ledger"}),
    "coordinator": frozenset({"coordinator"}),
    "brain_fold": frozenset({"brain_fold", "coordinator", "system"}),
}


def owner_for(path: str | os.PathLike[str]) -> str | None:
    """Return the single writer key that owns *path*, or ``None`` when unowned."""
    p = Path(path)
    parts = list(p.parts)
    lower = [seg.lower() for seg in parts]
    for i in range(len(parts) - 2, -1, -1):
        is_in_repo_brain = lower[i] == SWARM_DIRNAME and lower[i + 1] == BRAIN_DIRNAME
        is_ext_brain = (
            i >= 3
            and lower[i + 1] == BRAIN_DIRNAME
            and lower[i - 1] in ("scopes", "projects")
            and lower[i - 2] == "state"
            and lower[i - 3] == "hermes-swarm"
        )
        if is_in_repo_brain or is_ext_brain:
            rel = parts[i + 2 :]
            if not rel:
                return None
            head = rel[0].lower()
            if head == NORTH_STAR_FILENAME.lower():
                return "primary"
            if head == LEDGER_FILENAME.lower():
                return "ledger"
            if head == HANDOVER_FILENAME.lower() or head == ARCHIVE_DIRNAME:
                return "primary"
            if head == DOMAINS_DIRNAME and len(rel) >= 2:
                return f"domain:{domain_slug(rel[1])}"
            return None
    for i in range(len(parts) - 3, -1, -1):
        if lower[i] == MISSIONS_DIRNAME:
            rel = parts[i + 2 :]
            if not rel:
                return None
            head = rel[0].lower()
            if head == COORDINATOR_DIRNAME:
                return "coordinator"
            if head == WORKSTREAMS_DIRNAME and len(rel) >= 2:
                return f"lead:{ws_slug_of(rel[1])}"
            if head == LEASES_DIRNAME and len(rel) >= 2:
                return f"worker:{rel[1]}"
            if head == CARRY_DIRNAME:
                return "brain_fold"
            return None
    return None


def lead_owner(ws: Any) -> str:
    return f"lead:{ws_slug_of(ws)}"


def worker_owner(lease_path_or_id: Any) -> str:
    raw = str(lease_path_or_id or "").strip()
    p = Path(raw)
    if p.parent.name.lower() == LEASES_DIRNAME:
        return f"worker:{p.name}"
    is_path = "/" in raw or "\\" in raw
    return f"worker:{p.name if raw and is_path else raw}"


def check_writer(path: str | os.PathLike[str], writer_id: Any, *, strict: bool = False) -> bool:
    owner = owner_for(path)
    if owner is None:
        return not strict
    wid = normalize_role(writer_id)
    own = owner.strip().lstrip("@").lower()
    if wid == own:
        return True
    return wid in _OWNER_ALIASES.get(own, frozenset())


def assert_writer(path: str | os.PathLike[str], writer_id: Any, *, strict: bool = True) -> bool:
    if check_writer(path, writer_id, strict=strict):
        return True
    raise PermissionError(
        f"single-writer violation: {path} is owned by {owner_for(path)!r}, not {writer_id!r}"
    )


def write_owned(path: str | os.PathLike[str], writer_id: Any, text: Any) -> bool:
    assert_writer(path, writer_id)
    return atomic_write_text(path, text)


def append_owned(path: str | os.PathLike[str], writer_id: Any, text: Any) -> bool:
    assert_writer(path, writer_id)
    return atomic_append_text(path, text)


def ownership_report(paths: Iterable[str | os.PathLike[str]]) -> dict[str, list[str]]:
    report: dict[str, list[str]] = {}
    for p in paths:
        owner = owner_for(p) or "unowned"
        report.setdefault(owner, []).append(str(p))
    return report


# ═══════════════════════════════════════════════════════════════════════════
# Wave 30.1C — RAM-First Ephemeral Brain + seamless disk promotion
# ═══════════════════════════════════════════════════════════════════════════
# Short single-wave scopes keep COMPASS / CHECKLIST / Ruled-Out Dead Ends 100%
# in memory (zero lease scratchpad files, zero COMPASS/NOTES read+write turns).
# Long-horizon scopes (coordinator, multi-workstream, iterative_refinement,
# magentic, multi-round campaigns, post_compaction, retry/replacement) are
# classified ``disk_durable`` and get the full 3-tier physical durability.

_RAM_LOCK = threading.RLock()
_RAM_BRAIN_MAX = 256
_SCOPE_MODE_OVERRIDES_MAX = 512
_SCOPE_MARKER_MAX = 512
_RAM_BRAIN: OrderedDict[str, dict[str, Any]] = OrderedDict()
_SCOPE_MODE_OVERRIDES: OrderedDict[str, str] = OrderedDict()
_COMPACTED_SCOPES: OrderedDict[str, None] = OrderedDict()
_PROMOTED_SCOPES: OrderedDict[str, None] = OrderedDict()


def _lru_put(mapping: OrderedDict[str, Any], key: str, value: Any, max_size: int) -> None:
    mapping[key] = value
    mapping.move_to_end(key)
    while len(mapping) > max_size:
        mapping.popitem(last=False)


def _lru_mark(mapping: OrderedDict[str, None], key: str, max_size: int) -> None:
    mapping[key] = None
    mapping.move_to_end(key)
    while len(mapping) > max_size:
        mapping.popitem(last=False)

_PROMOTING_TOPOLOGIES = frozenset({"iterative_refinement", "magentic"})
_RETRY_STATUSES = frozenset({"failed", "replaced", "retry", "retried", "blocked"})
_WAVE_MARKER_KEYS = ("wave", "wave_index", "round", "round_index", "epoch", "epoch_index")


def _parse_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            pass
    return {}


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in ("1", "true", "yes", "on", "y", "t")


def _int_or_zero(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _step_workstream(step: dict[str, Any]) -> str:
    pkt = _parse_json_obj(step.get("work_packet_json") or step.get("work_packet"))
    return str(step.get("workstream") or pkt.get("workstream") or "").strip().lower()


def _step_is_retry(step: dict[str, Any]) -> bool:
    if not isinstance(step, dict):
        return False
    if _int_or_zero(step.get("attempt") or 1) > 1:
        return True
    if _int_or_zero(step.get("previous_attempt")) > 0 or _int_or_zero(step.get("retry_count")) > 0:
        return True
    status = str(step.get("status") or "").strip().lower()
    if status in _RETRY_STATUSES:
        return True
    pkt = _parse_json_obj(step.get("work_packet_json") or step.get("work_packet"))
    if any(_as_bool(pkt.get(k)) for k in ("retry", "replaced", "is_retry", "promote_to_disk")):
        return True
    return _int_or_zero(pkt.get("attempt") or 1) > 1


def _scope_has_campaign_markers(scope: dict[str, Any], lp: dict[str, Any]) -> bool:
    merged = {**lp, **{k: scope.get(k) for k in scope if k not in ("loop_spec_json", "vision_anchor_json")}}
    if _int_or_zero(merged.get("max_epochs")) > 1 or _int_or_zero(merged.get("epoch")) > 1 or _int_or_zero(merged.get("round")) > 1:
        return True
    if str(merged.get("mode") or "").strip().lower() in ("metric", "overnight", "campaign"):
        return True
    for key in ("campaign_id", "campaign", "campaign_rounds", "rounds", "waves", "wave_count", "multi_round", "multi_wave"):
        val = merged.get(key)
        if key in ("multi_round", "multi_wave"):
            if _as_bool(val):
                return True
        elif isinstance(val, (int, float)) and not isinstance(val, bool) and int(val) > 1:
            return True
        elif isinstance(val, (list, tuple)) and len(val) > 1:
            return True
        elif str(val or "").strip() and key in ("campaign_id", "campaign"):
            return True
    return False


def brain_storage_mode(scope: Any, steps: Any = None, *, force_disk: bool = False) -> str:
    """Classify a scope as ``"ram_ephemeral"`` or ``"disk_durable"`` (frozen v30 contract).

    Default is ``ram_ephemeral`` for a single-wave DAG with ``needs_coordinator=False``. It
    auto-promotes to ``disk_durable`` on ``post_compaction``, any step retry/replacement,
    ``needs_coordinator=True``, multiple workstreams, ``iterative_refinement``/``magentic``
    topologies, and multi-round campaigns.
    """
    if force_disk:
        return "disk_durable"
    scope_d = scope if isinstance(scope, dict) else {}
    lp = _parse_json_obj(scope_d.get("loop_spec_json")) or _parse_json_obj(scope_d.get("loop_spec"))
    merged = dict(lp)
    for key in ("needs_coordinator", "topology", "selected_topology", "orchestration_mode", "mode", "campaign_id", "max_epochs"):
        if key in scope_d and scope_d.get(key) is not None:
            merged.setdefault(key, scope_d[key])
    sid = str(scope_d.get("scope_id") or "").strip()
    if sid and (sid in _COMPACTED_SCOPES or sid in _PROMOTED_SCOPES):
        return "disk_durable"
    with _RAM_LOCK:
        override = _SCOPE_MODE_OVERRIDES.get(sid) if sid else None
    if override == "disk_durable":
        return "disk_durable"
    if override == "ram_ephemeral":
        return "ram_ephemeral"
    if _as_bool(merged.get("needs_coordinator")):
        return "disk_durable"
    if str(merged.get("launch_mode") or "").strip().lower() == "coordinator":
        return "disk_durable"
    topo = str(
        merged.get("topology") or merged.get("selected_topology") or merged.get("orchestration_mode") or ""
    ).strip().lower().replace("-", "_").replace(" ", "_")
    if topo in _PROMOTING_TOPOLOGIES:
        return "disk_durable"
    if _scope_has_campaign_markers(scope_d, lp):
        return "disk_durable"
    # Multi-workstream scopes always get physical durability.
    workstreams: set[str] = set()
    ws_raw = scope_d.get("workstreams")
    if isinstance(ws_raw, (list, tuple, set)):
        workstreams.update(str(w or "").strip().lower() for w in ws_raw if str(w or "").strip())
    plan = _parse_json_obj(scope_d.get("plan_json"))
    if isinstance(plan.get("workstreams"), (list, tuple)):
        workstreams.update(str(w or "").strip().lower() for w in plan.get("workstreams") or [] if str(w or "").strip())
    if len(workstreams) > 1:
        return "disk_durable"
    steps_list = [s for s in (steps or []) if isinstance(s, dict)] if isinstance(steps, (list, tuple, set)) else []
    for step in steps_list:
        if _step_is_retry(step):
            return "disk_durable"
        ws = _step_workstream(step)
        if ws:
            workstreams.add(ws)
        for key in _WAVE_MARKER_KEYS:
            if _int_or_zero(step.get(key)) > 1:
                return "disk_durable"
        pkt = _parse_json_obj(step.get("work_packet_json") or step.get("work_packet"))
        for key in _WAVE_MARKER_KEYS:
            if _int_or_zero(pkt.get(key)) > 1:
                return "disk_durable"
    if len(workstreams) > 1:
        return "disk_durable"
    return "ram_ephemeral"


def register_scope_storage_mode(scope_id: Any, mode: str | None = None) -> str:
    """Pin/reset a scope's storage mode (``None`` clears the override)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return ""
    with _RAM_LOCK:
        if mode is None:
            _SCOPE_MODE_OVERRIDES.pop(sid, None)
        else:
            norm = str(mode).strip().lower()
            if norm in ("ram_ephemeral", "disk_durable"):
                _lru_put(_SCOPE_MODE_OVERRIDES, sid, norm, _SCOPE_MODE_OVERRIDES_MAX)
                if norm == "disk_durable":
                    _lru_mark(_PROMOTED_SCOPES, sid, _SCOPE_MARKER_MAX)
                return norm
    return str(mode or "").strip().lower()


def note_scope_compaction(scope_id: Any, *, bus_root: Any = None) -> str:
    """Promote a scope to ``disk_durable`` after context compaction (flushes RAM state)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return ""
    with _RAM_LOCK:
        _lru_mark(_COMPACTED_SCOPES, sid, _SCOPE_MARKER_MAX)
        _lru_mark(_PROMOTED_SCOPES, sid, _SCOPE_MARKER_MAX)
        _lru_put(_SCOPE_MODE_OVERRIDES, sid, "disk_durable", _SCOPE_MODE_OVERRIDES_MAX)
    flush_ram_brain_to_disk(sid, bus_root=bus_root, reason="post_compaction")
    return "disk_durable"


def _scope_row_and_steps_from_db(
    scope_id: str,
    bus_root: Any = None,
    *,
    conn: Any = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read-only lookup of one scope row + its steps (fail-safe; never writes)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {}, []
    if conn is not None:
        try:
            row = conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (sid,)).fetchone()
            if row is not None:
                scope = dict(row)
                steps = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM steps WHERE scope_id = ? ORDER BY step_id ASC", (sid,)
                    ).fetchall()
                ]
                return scope, steps
        except Exception:
            pass
        return {}, []
    roots: list[Path] = []
    if str(os.environ.get("HERMES_SWARM_DB_PATH") or "").strip():
        db_env = Path(str(os.environ["HERMES_SWARM_DB_PATH"])).expanduser()
        if db_env.is_file():
            roots.append(db_env)
    base = Path(bus_root).expanduser() if bus_root is not None else default_bus_root()
    bus_dir = base if (base.is_dir() or base.suffix.lower() != ".db") else base.parent
    roots.append(base / "swarm_bus.db" if base.is_dir() or base.suffix.lower() != ".db" else base)
    # Also scan sharded session DBs under <bus_dir>/sessions/<id>/swarm.db (bounded).
    sessions_dir = bus_dir / "sessions"
    if sessions_dir.is_dir():
        try:
            with os.scandir(sessions_dir) as it:
                for idx, entry in enumerate(it):
                    if idx >= 128 or not entry.is_dir(follow_symlinks=False):
                        continue
                    shard = Path(entry.path) / "swarm.db"
                    if shard.is_file():
                        roots.append(shard)
                    shard_alt = Path(entry.path) / "swarm_bus.db"
                    if shard_alt.is_file():
                        roots.append(shard_alt)
        except OSError:
            pass
    for db_path in roots:
        if not db_path.is_file():
            continue
        try:
            uri = db_path.resolve().as_uri() + "?mode=ro"
            c = sqlite3.connect(uri, uri=True, timeout=0.25)
            c.row_factory = sqlite3.Row
            try:
                row = c.execute("SELECT * FROM scopes WHERE scope_id = ?", (sid,)).fetchone()
                if row is None:
                    continue
                scope = dict(row)
                steps = [
                    dict(r)
                    for r in c.execute(
                        "SELECT * FROM steps WHERE scope_id = ? ORDER BY step_id ASC", (sid,)
                    ).fetchall()
                ]
                return scope, steps
            finally:
                c.close()
        except Exception:
            continue
    return {}, []


def _explicit_single_wave(scope: dict[str, Any]) -> bool:
    """True when the scope row explicitly declares the lean Primary-direct contract."""
    if not isinstance(scope, dict) or not scope:
        return False
    lp = _parse_json_obj(scope.get("loop_spec_json")) or _parse_json_obj(scope.get("loop_spec"))
    if lp.get("needs_coordinator") is False or scope.get("needs_coordinator") is False:
        return True
    if str(lp.get("launch_mode") or "").strip().lower() == "primary_direct":
        return True
    if str(scope.get("launch_mode") or "").strip().lower() == "primary_direct":
        return True
    return False


def resolve_scope_storage_mode(
    scope_id: Any,
    bus_root: Any = None,
    *,
    steps: Any = None,
    force_disk: bool = False,
    conn: Any = None,
) -> str:
    """Resolve the live storage mode for *scope_id* (auto-promotes + flushes RAM state).

    Legacy/low-level callers without a scope row in the bus DB stay ``disk_durable`` so the
    direct durable-path APIs keep their historical behaviour.
    """
    sid = str(scope_id or "").strip()
    if not sid or force_disk:
        return "disk_durable"
    with _RAM_LOCK:
        if sid in _COMPACTED_SCOPES or sid in _PROMOTED_SCOPES:
            return "disk_durable"
        override = _SCOPE_MODE_OVERRIDES.get(sid)
    if override == "ram_ephemeral":
        return "ram_ephemeral"
    if override == "disk_durable":
        return "disk_durable"
    scope, db_steps = _scope_row_and_steps_from_db(sid, bus_root, conn=conn)
    if not scope:
        return "disk_durable"
    use_steps = steps if steps is not None else db_steps
    # A scope that never declared the lean contract (legacy rows / tests) keeps disk brains.
    if not _explicit_single_wave(scope):
        mode = brain_storage_mode(scope, use_steps)
        if mode == "ram_ephemeral":
            return "disk_durable"
    mode = brain_storage_mode(scope, use_steps)
    if mode == "disk_durable":
        with _RAM_LOCK:
            was_ram = sid in _RAM_BRAIN
            _lru_mark(_PROMOTED_SCOPES, sid, _SCOPE_MARKER_MAX)
        if was_ram:
            flush_ram_brain_to_disk(sid, bus_root=bus_root, scope=scope, reason="promotion")
    return mode


# ── in-memory brain state ───────────────────────────────────────────────────
def _norm_checklist_items(items: Any, *, objective: str = "") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(items, (str, dict)):
        items = [items]
    for raw in items or []:
        if isinstance(raw, str):
            text = raw.strip()
            if text:
                out.append({"item": text, "done": False, "proof": ""})
        elif isinstance(raw, dict):
            text = str(raw.get("item") or raw.get("title") or raw.get("text") or "").strip()
            if text:
                out.append(
                    {
                        "item": text,
                        "done": bool(raw.get("done")),
                        "proof": str(raw.get("proof") or raw.get("evidence") or ""),
                    }
                )
    if not out and str(objective or "").strip():
        out.append({"item": str(objective).strip(), "done": False, "proof": ""})
    return out


def _dedupe_strs(values: Any) -> list[str]:
    out: list[str] = []
    items = values if isinstance(values, (list, tuple, set)) else ([values] if values else [])
    for raw in items:
        for line in str(raw or "").splitlines():
            text = line.strip().lstrip("-*+ ").strip()
            if text and text not in out:
                out.append(text)
    return out


def ram_brain_state(scope_id: Any, *, create: bool = False) -> dict[str, Any]:
    """Return the in-memory brain state for *scope_id* (optionally creating it)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {}
    with _RAM_LOCK:
        st = _RAM_BRAIN.get(sid)
        if st is None and create:
            st = {
                "scope_id": sid,
                "project_root": "",
                "objective": "",
                "goal": "",
                "leases": {},
                "steps": {},
                "dead_ends": [],
                "findings": [],
                "evidence": [],
                "carry": {},
                "created_ts": utc_ts(),
            }
            _lru_put(_RAM_BRAIN, sid, st, _RAM_BRAIN_MAX)
        elif st is not None:
            _RAM_BRAIN.move_to_end(sid)
        return dict(st) if st is not None else {}


def ram_brain_init(scope_id: Any, *, project_root: str = "", goal: str = "", scope: Any = None) -> dict[str, Any]:
    """Initialise/merge the RAM brain for a single-wave scope."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {}
    with _RAM_LOCK:
        st = _RAM_BRAIN.get(sid)
        if st is None:
            st = {
                "scope_id": sid,
                "project_root": "",
                "objective": "",
                "goal": "",
                "leases": {},
                "steps": {},
                "dead_ends": [],
                "findings": [],
                "evidence": [],
                "carry": {},
                "created_ts": utc_ts(),
            }
            _lru_put(_RAM_BRAIN, sid, st, _RAM_BRAIN_MAX)
        else:
            _RAM_BRAIN.move_to_end(sid)
        root = str(project_root or "").strip()
        if not root and isinstance(scope, dict):
            lp = _parse_json_obj(scope.get("loop_spec_json")) or _parse_json_obj(scope.get("loop_spec"))
            root = str(lp.get("project_root") or lp.get("cwd") or "").strip()
        if root and not st.get("project_root"):
            st["project_root"] = root
        g = str(goal or "").strip()
        if not g and isinstance(scope, dict):
            va = _parse_json_obj(scope.get("vision_anchor_json")) or _parse_json_obj(scope.get("vision_anchor"))
            g = str(va.get("goal") or va.get("objective") or va or "").strip() if isinstance(va, dict) else str(va or "").strip()
        if g and not st.get("goal"):
            st["goal"] = g
        return dict(st)


def ram_brain_register_step(
    scope_id: Any,
    step_id: Any,
    *,
    role: str = "",
    lane_key: str = "",
    objective: str = "",
    allowed_paths: Any = None,
    reporting_line: str = "",
    dead_ends: Any = None,
    checklist: Any = None,
    project_root: str = "",
    goal: str = "",
) -> dict[str, Any]:
    """Upsert one seat's COMPASS/CHECKLIST/Ruled-Out Dead Ends in RAM (zero disk writes)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {}
    ram_brain_init(sid, project_root=project_root, goal=goal)
    role_s = str(role or lane_key or "worker").strip()
    try:
        lid = lease_id(step_id, role_s)
    except ValueError:
        lid = f"{step_slug(step_id)}_{role_slug(role_s)}"
    with _RAM_LOCK:
        st = _RAM_BRAIN[sid]
        leases = st.setdefault("leases", {})
        rec = leases.get(lid)
        if not isinstance(rec, dict):
            rec = {
                "lease_id": lid,
                "step_id": str(step_id),
                "role": role_s,
                "lane_key": str(lane_key or "").strip(),
                "objective": "",
                "allowed_paths": [],
                "reporting_line": reporting_line or "@coordinator",
                "checklist": [],
                "notes": [],
                "dead_ends": [],
                "findings": [],
                "evidence": [],
                "folded": [],
            }
            leases[lid] = rec
        if objective:
            rec["objective"] = str(objective).strip()
        if lane_key:
            rec["lane_key"] = str(lane_key).strip()
        if allowed_paths:
            rec["allowed_paths"] = [str(p) for p in allowed_paths if str(p or "").strip()]
        if reporting_line:
            rec["reporting_line"] = str(reporting_line)
        inherited = _dedupe_strs(st.get("dead_ends"))
        for d in _dedupe_strs(dead_ends):
            if d not in rec["dead_ends"]:
                rec["dead_ends"].append(d)
            if d not in st.setdefault("dead_ends", []):
                st["dead_ends"].append(d)
        for d in inherited:
            if d not in rec["dead_ends"]:
                rec["dead_ends"].append(d)
        if checklist is not None:
            rec["checklist"] = _norm_checklist_items(checklist, objective=str(rec.get("objective") or objective))
        elif not rec.get("checklist") and objective:
            rec["checklist"] = _norm_checklist_items(None, objective=objective)
        st.setdefault("steps", {})[f"{step_id}"] = lid
        return dict(rec)


def ram_brain_list_seats(scope_id: Any) -> list[dict[str, Any]]:
    st = ram_brain_state(scope_id)
    leases = st.get("leases") if isinstance(st.get("leases"), dict) else {}
    return [dict(v) for v in leases.values() if isinstance(v, dict)]


def ram_brain_view(scope_id: Any, *, step_id: Any = None, role: str = "", lane_key: str = "") -> dict[str, Any]:
    """Return the seat view used by pulses/packets (objective, allowed, checklist, dead ends)."""
    st = ram_brain_state(scope_id)
    if not st:
        return {}
    leases = st.get("leases") if isinstance(st.get("leases"), dict) else {}
    rec: dict[str, Any] | None = None
    if step_id is not None and str(step_id).strip():
        for cand in leases.values():
            if isinstance(cand, dict) and str(cand.get("step_id")) == str(step_id):
                rec = cand
                break
    if rec is None and (lane_key or role):
        want_lane = str(lane_key or "").strip().lower().lstrip("@")
        want_role = str(role or "").strip().lower()
        for cand in leases.values():
            if not isinstance(cand, dict):
                continue
            if want_lane and str(cand.get("lane_key") or "").strip().lower() == want_lane:
                rec = cand
                break
            if want_role and str(cand.get("role") or "").strip().lower() == want_role:
                rec = cand
                break
    if rec is None and len(leases) == 1:
        rec = next(iter(leases.values()))
    if rec is None:
        return {}
    out = dict(rec)
    out.setdefault("dead_ends", [])
    out.setdefault("checklist", [])
    out["scope_dead_ends"] = list(st.get("dead_ends") or [])
    return out


def ram_brain_record_fold(
    scope_id: Any,
    step_id: Any,
    role: str,
    *,
    outcome: str = "done",
    dead_ends: Any = None,
    findings: Any = None,
    evidence: Any = None,
    attempt: int | None = None,
) -> dict[str, Any]:
    """Fold one seat's RAM lease into RAM scope state (mirrors disk fold-up with zero IO)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {"ok": False, "error": "scope_id required"}
    st = ram_brain_init(sid)
    with _RAM_LOCK:
        st = _RAM_BRAIN[sid]
        leases = st.setdefault("leases", {})
        try:
            lid = lease_id(step_id, role)
        except ValueError:
            lid = ""
        rec = leases.get(lid) if lid else None
        if not isinstance(rec, dict):
            # match by step_id as fallback
            for cand in leases.values():
                if isinstance(cand, dict) and str(cand.get("step_id")) == str(step_id):
                    rec = cand
                    lid = str(cand.get("lease_id") or lid)
                    break
        if not isinstance(rec, dict):
            rec = {"lease_id": lid, "step_id": str(step_id), "role": str(role), "checklist": [], "notes": [], "dead_ends": [], "findings": [], "evidence": [], "folded": []}
            if lid:
                leases[lid] = rec
        check_done = [it for it in (rec.get("checklist") or []) if isinstance(it, dict) and it.get("done")]
        f_lines = _dedupe_strs(findings) + [
            f"{str(it.get('item') or '').strip()}" + (f" — proof: {str(it.get('proof') or '').strip()}" if str(it.get('proof') or '').strip() else "")
            for it in check_done
            if str(it.get("item") or "").strip()
        ]
        e_lines = _dedupe_strs(evidence) + [
            f"{str(it.get('item') or '').strip()}: {str(it.get('proof') or '').strip()}"
            for it in check_done
            if str(it.get("proof") or "").strip()
        ]
        d_lines = _dedupe_strs(dead_ends) + _dedupe_strs(rec.get("dead_ends"))
        for d in d_lines:
            if d not in st["dead_ends"]:
                st["dead_ends"].append(d)
        for f in f_lines:
            if f and f not in st["findings"]:
                st["findings"].append(f)
        for e in e_lines:
            if e and e not in st["evidence"]:
                st["evidence"].append(e)
        att = int(attempt) if attempt is not None else max(1, int(rec.get("last_attempt") or 1))
        rec.setdefault("folded", []).append({"attempt": att, "outcome": str(outcome), "folded_ts": utc_ts(), "lease_id": lid})
        rec["last_attempt"] = max(int(rec.get("last_attempt") or 0), att)
        carry = st.setdefault("carry", {})
        if lid:
            carry[lid] = {"dead_ends": list(st["dead_ends"]), "last_attempt": att, "ws_slug": rec.get("ws_slug") or "general"}
        return {
            "ok": True,
            "ram_ephemeral": True,
            "lease_id": lid,
            "lease_dir": "",
            "attempt": att,
            "outcome": str(outcome),
            "findings": _dedupe_strs(f_lines),
            "evidence_lines": _dedupe_strs(e_lines),
            "dead_ends": _dedupe_strs(d_lines),
            "carried_dead_ends": list(st["dead_ends"]),
            "deleted": False,
            "deleted_lease_dir": False,
        }


def ram_brain_dead_ends(scope_id: Any) -> list[str]:
    st = ram_brain_state(scope_id)
    return _dedupe_strs(st.get("dead_ends")) if st else []


def ram_brain_findings(scope_id: Any) -> list[str]:
    st = ram_brain_state(scope_id)
    return _dedupe_strs(st.get("findings")) if st else []


def ram_brain_evidence(scope_id: Any) -> list[str]:
    st = ram_brain_state(scope_id)
    return _dedupe_strs(st.get("evidence")) if st else []


def clear_ram_brain(scope_id: Any) -> None:
    sid = str(scope_id or "").strip()
    if not sid:
        return
    with _RAM_LOCK:
        _RAM_BRAIN.pop(sid, None)
        _SCOPE_MODE_OVERRIDES.pop(sid, None)
        _COMPACTED_SCOPES.pop(sid, None)
        _PROMOTED_SCOPES.pop(sid, None)


def reset_ram_brain_for_tests() -> None:
    with _RAM_LOCK:
        _RAM_BRAIN.clear()
        _SCOPE_MODE_OVERRIDES.clear()
        _COMPACTED_SCOPES.clear()
        _PROMOTED_SCOPES.clear()


def _render_ram_compass(rec: dict[str, Any], scope_id: str) -> str:
    dead = _dedupe_strs(rec.get("dead_ends"))
    return (
        f"# Compass — {rec.get('step_id') or ''} · {rec.get('role') or 'worker'}\n\n"
        f"<!-- hermes-swarm:brain:ram-first scope={scope_id} -->\n"
        f"## 2. My Exact Deliverable Objective\n{str(rec.get('objective') or '').strip()}\n\n"
        f"## 3. My Allowed Paths / Remote SSH Target\n"
        f"- Allowed paths: {', '.join(rec.get('allowed_paths') or []) or '(workspace defaults)'}\n\n"
        f"## 5. My Reporting Line (@lead / @coordinator)\n- Report to: {rec.get('reporting_line') or '@coordinator'}\n\n"
        f"## Ruled-Out Dead Ends\n" + ("\n".join(f"- {d}" for d in dead) if dead else "- (none recorded)") + "\n"
    )


def flush_ram_brain_to_disk(
    scope_id: Any,
    *,
    bus_root: Any = None,
    project_root: str = "",
    deliverable_root: str = "",
    scope: Any = None,
    reason: str = "",
) -> dict[str, Any]:
    """Materialise RAM brain state to ``.swarm/brain/*`` + lease files (promotion/close)."""
    sid = str(scope_id or "").strip()
    if is_invalid_scope_id(sid):
        return {"ok": False, "error": f"invalid scope_id: {sid!r}"}
    with _RAM_LOCK:
        st = dict(_RAM_BRAIN.get(sid) or {})
    if not st:
        return {"ok": True, "scope_id": sid, "flushed": False, "reason": "empty"}
    root = str(project_root or st.get("project_root") or "").strip()
    droot = str(deliverable_root or st.get("deliverable_root") or "").strip()
    lp: dict[str, Any] = {}
    if isinstance(scope, dict):
        lp = _parse_json_obj(scope.get("loop_spec_json")) or _parse_json_obj(scope.get("loop_spec"))
        if not root:
            root = str(lp.get("project_root") or lp.get("cwd") or "").strip()
        if not droot:
            droot = str(lp.get("deliverable_root") or "").strip()
    written: list[str] = []
    if root and Path(root).is_dir():
        raw_goal = str(st.get("goal") or st.get("objective") or lp.get("goal") or "").strip()
        goal_txt = "" if is_boilerplate_handover_text(raw_goal) else raw_goal
        if not droot and goal_txt:
            droot = resolve_deliverable_root(root, goal=goal_txt, allow_missing=True)
        # Project-durable Tier-1 brain (HANDOVER.md / ledger.json / NORTH_STAR.md) resolves
        # without scope_id anchored to deliverable_root so sibling projects never collide,
        # while scope-ephemeral leases below stay isolated under leases_root(bus_root, sid).
        info = ensure_project_brain(root, deliverable_root=droot or None, goal=goal_txt)
        if info.get("ok"):
            written.extend(info.get("created") or [])
        effective_droot = str(info.get("deliverable_root") or droot or root)
        bd = Path(info.get("brain_dir") or brain_dir(root))
        dead = [d for d in _dedupe_strs(st.get("dead_ends")) if not is_placeholder_text(d)]
        findings = [f for f in _dedupe_strs(st.get("findings")) if not is_placeholder_text(f)]
        # On scope_close/cancel/stop, require real substantive output (findings or dead ends)
        # before emitting a Handover entry — never write a goal-only placeholder handover.
        is_closing_flush = str(reason or "").strip().lower() in ("scope_close", "cancel", "cancelled", "stop", "stopped")
        has_handover_body = bool(findings or dead or (goal_txt and not is_closing_flush))
        if has_handover_body:
            iso = now_iso()
            lines = [f"## Handover — {iso} — scope {sid} (RAM flush: {reason or 'promotion'})"]
            meta_line = format_handover_meta(scope_id=sid, deliverable_root=effective_droot)
            if meta_line:
                lines.extend(["", meta_line])
            if goal_txt:
                lines.extend(["", "### Summary", goal_txt])
            if findings:
                lines.extend(["", "### Completed & Verified"])
                lines.extend(f"- {f}" for f in findings[:16])
            if dead:
                lines.extend(["", "### Ruled-Out Dead Ends"])
                lines.extend(f"- {d}" for d in dead[:16])
            block = "\n".join(lines).strip() + "\n"
            handover_path = bd / HANDOVER_FILENAME
            existing = read_text(handover_path, "")
            if not existing.strip():
                existing = build_handover_header().rstrip() + "\n\n"
            if block not in existing:
                if atomic_write_text(handover_path, existing.rstrip() + "\n\n" + block):
                    written.append(str(handover_path))
    leases = st.get("leases") if isinstance(st.get("leases"), dict) else {}
    lroot = leases_root(bus_root, sid)
    lroot_res = Path(realpath_str(lroot))
    for rec in leases.values():
        if not isinstance(rec, dict):
            continue
        lid = str(rec.get("lease_id") or "").strip()
        if not lid or lid in (".", "..") or not _SAFE_SEG_RE.match(lid):
            continue
        ldir = lroot / lid
        try:
            ldir_res = Path(realpath_str(ldir))
            if ldir_res == lroot_res or lroot_res not in ldir_res.parents:
                continue
        except OSError:
            continue
        try:
            ldir.mkdir(parents=True, exist_ok=True)
            (ldir / RAW_LOGS_DIRNAME).mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        compass_path = ldir / COMPASS_FILENAME
        if not compass_path.exists() and atomic_write_text(compass_path, _render_ram_compass(rec, sid)):
            written.append(str(compass_path))
        checklist_path = ldir / CHECKLIST_FILENAME
        if not checklist_path.exists() and atomic_write_json(checklist_path, rec.get("checklist") or []):
            written.append(str(checklist_path))
        notes_path = ldir / NOTES_FILENAME
        if not notes_path.exists():
            notes_lines = ["# Notes — RAM-first brain (promoted to disk)", "", "## Observations"]
            notes_lines.extend(f"- {n}" for n in (rec.get("notes") or []))
            notes_lines += ["", "## Ruled-Out Dead Ends"]
            notes_lines.extend(f"- {d}" for d in _dedupe_strs(rec.get("dead_ends")))
            if atomic_write_text(notes_path, "\n".join(notes_lines).rstrip() + "\n"):
                written.append(str(notes_path))
    with _RAM_LOCK:
        if sid in _RAM_BRAIN:
            _RAM_BRAIN[sid]["flushed"] = True
            _RAM_BRAIN[sid]["flushed_ts"] = utc_ts()
    return {"ok": True, "scope_id": sid, "flushed": True, "reason": reason, "written": written}


def promote_scope_to_disk(
    scope_id: Any,
    *,
    reason: str = "",
    bus_root: Any = None,
    project_root: str = "",
    scope: Any = None,
    steps: Any = None,
) -> dict[str, Any]:
    """Explicitly promote a RAM scope to ``disk_durable`` and flush its brain state."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {"ok": False, "error": "scope_id required"}
    with _RAM_LOCK:
        _lru_mark(_PROMOTED_SCOPES, sid, _SCOPE_MARKER_MAX)
        _lru_put(_SCOPE_MODE_OVERRIDES, sid, "disk_durable", _SCOPE_MODE_OVERRIDES_MAX)
    res = flush_ram_brain_to_disk(sid, bus_root=bus_root, project_root=project_root, scope=scope, reason=reason)
    res["mode"] = "disk_durable"
    return res


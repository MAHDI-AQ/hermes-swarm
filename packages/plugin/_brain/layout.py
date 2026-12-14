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

import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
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


def scope_segment(scope_id: Any) -> str:
    """Safe single path segment for ``scope_id`` (no traversal, stable fallback)."""
    raw = str(scope_id or "").strip()
    if raw and raw not in (".", "..") and _SAFE_SEG_RE.match(raw):
        return raw
    slug = slugify(raw, fallback="", max_len=64)
    if not raw:
        raise ValueError("scope_id is required")
    if slug:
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
_PROCESS_LOCKS: dict[str, threading.RLock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()
_THREAD_LOCAL = threading.local()


def _get_rlock(key: str) -> threading.RLock:
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PROCESS_LOCKS[key] = lock
        return lock


def _lock_file_for(path: Path) -> Path:
    """Lock files live in the OS temp dir, never inside the user's git tree."""
    lock_dir = Path(tempfile.gettempdir()) / "hermes-swarm-brain-locks"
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
def build_north_star(primary_session: str = "", domain: str = "") -> str:
    session = str(primary_session or "").strip() or "(unassigned)"
    domain_txt = str(domain or "").strip() or "(project)"
    return (
        "# North Star\n"
        "\n"
        "<!-- hermes-swarm:brain:single-writer=primary -->\n"
        f"Primary session: {session}\n"
        f"Domain: {domain_txt}\n"
        "\n"
        "## Vision\n"
        "- (the executive project vision, written and kept current by Primary)\n"
        "\n"
        "## Current Milestone Horizon\n"
        "- (the milestone horizon in flight right now)\n"
        "\n"
        "## Architectural Invariants\n"
        "- (rules that must never be violated)\n"
        "\n"
        "## Out-of-Scope Fence\n"
        "- (explicitly out of scope: escalate instead of drifting here)\n"
    )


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


def resolve_swarm_dir(
    project_root_or_space: str | os.PathLike[str],
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
) -> Path:
    p = Path(project_root_or_space).expanduser()
    name = p.name.lower()
    if name == SWARM_DIRNAME:
        return p
    if name == BRAIN_DIRNAME and p.parent.name.lower() == SWARM_DIRNAME:
        return p.parent
    if swarm_dir is not None:
        return Path(swarm_dir).expanduser()
    return p / SWARM_DIRNAME


def brain_dir(
    project_root_or_space: str | os.PathLike[str],
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
) -> Path:
    """``<project_or_space>/.swarm/brain`` (or the explicit *swarm_dir* + ``/brain``)."""
    p = Path(project_root_or_space).expanduser()
    if p.name.lower() == BRAIN_DIRNAME and p.parent.name.lower() == SWARM_DIRNAME:
        return p
    return resolve_swarm_dir(p, swarm_dir=swarm_dir) / BRAIN_DIRNAME


def resolve_brain_dir(target: str | os.PathLike[str], *, swarm_dir: str | os.PathLike[str] | None = None) -> Path:
    """Forgiving resolver: project root, ``.swarm`` dir, brain dir, or any brain file."""
    p = Path(target).expanduser()
    if p.name.lower() in (LEDGER_FILENAME, HANDOVER_FILENAME, NORTH_STAR_FILENAME):
        p = p.parent
    if (p / SWARM_DIRNAME).is_dir():
        return p / SWARM_DIRNAME / BRAIN_DIRNAME
    if p.name.lower() == SWARM_DIRNAME:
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
    return p / SWARM_DIRNAME / BRAIN_DIRNAME


def domains_dir(
    project_root_or_space: str | os.PathLike[str],
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
) -> Path:
    return brain_dir(project_root_or_space, swarm_dir=swarm_dir) / DOMAINS_DIRNAME


def domain_brief_path(
    project_root_or_space: str | os.PathLike[str], domain: Any, *, swarm_dir: str | os.PathLike[str] | None = None
) -> Path:
    return domains_dir(project_root_or_space, swarm_dir=swarm_dir) / domain_slug(domain) / BRIEF_FILENAME


def tier1_paths(
    project_root_or_space: str | os.PathLike[str], *, swarm_dir: str | os.PathLike[str] | None = None, domain: Any = ""
) -> dict[str, Path | None]:
    bd = brain_dir(project_root_or_space, swarm_dir=swarm_dir)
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
) -> dict[str, Any]:
    """Idempotently provision Tier 1; never clobbers an existing writer's file.

    A missing or unwritable project root is a hard no-op: the brain never creates
    the project directory (or a ``.swarm`` tree) for a workspace that does not exist.
    """
    raw_root = str(project_root_or_space or "").strip()
    if not raw_root:
        return {"ok": False, "error": "project root is required", "brain_dir": ""}
    root_path = Path(raw_root).expanduser()
    if not root_path.is_dir():
        return {
            "ok": False,
            "error": f"project root is missing: {root_path}",
            "brain_dir": str(brain_dir(root_path, swarm_dir=swarm_dir)),
        }
    paths = tier1_paths(project_root_or_space, swarm_dir=swarm_dir, domain=domain)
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

    _ensure(paths["north_star"], build_north_star(primary_session=primary_session, domain=domain))
    _ensure(paths["ledger"], "[]\n")
    _ensure(paths["handover"], build_handover_header(primary_session=primary_session))
    if str(domain or "").strip():
        _ensure(paths["domain_brief"], build_domain_brief(domain))

    return {
        "ok": True,
        "brain_dir": str(bd),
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
    """Mission storage root.

    The plan stores missions at ``plugin_data_dir("hermes-swarm") / "missions"``.
    When *bus_root* is the standard ``.../plugin-data/swarm-bus`` root this resolves
    to its sibling ``.../plugin-data/hermes-swarm``; any other explicit root keeps
    ``missions/`` under itself so throwaway test roots stay self-contained.
    """
    root = Path(bus_root).expanduser() if bus_root is not None else default_bus_root()
    if root.name.lower() == "swarm-bus":
        return root.parent / "hermes-swarm"
    return root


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
    seg = scope_segment(scope_id)
    root = missions_root(bus_root, create=create) / seg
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
    """Lease directory for a Worker/Judge seat; ``None`` for stateless Helpers."""
    if is_helper_role(role):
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
        if lower[i] == SWARM_DIRNAME and lower[i + 1] == BRAIN_DIRNAME:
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

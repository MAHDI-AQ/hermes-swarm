"""Verified per-repo toolchain facts promoted into ``playbooks.db`` (v26.0 Wave 3.3).

The Reflexion playbook store (top-level ``playbooks.py``) learns *guidance*; this module owns the
small, factual half of the same database — the environment discovery a later swarm on the same
repository would otherwise repeat:

* ``package_manager`` — the lockfile that actually exists (``uv``/``poetry``/``pnpm``/``npm``/…),
* ``test_cmd`` — the canonical test command for the detected layout,
* ``build_layout`` — where source lives (``src``, ``packages``, ``app``, ``lib``, repo root).

Facts are only promoted on a **verified** close (``promote_on_verified_close``): an unverified
close teaches nothing, so a broken guess can never become a silently trusted default. Reads are
best-effort and degrade to ``None`` instead of raising: a missing table, a locked database, or an
unreadable file must never block a swarm.

The module is deliberately stdlib-only at import time so tests and the plugin loader can import it
without a bound facade; the bus root/path helpers are resolved lazily.
"""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

#: ``repo_toolchain`` answers "what worked here before", never "what to write": the shape is a
#: flat, inspectable row keyed by the canonical repository path so a pruned/reopened repo hits.
_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS repo_toolchain (
        repo_key TEXT PRIMARY KEY,
        repo_label TEXT NOT NULL DEFAULT '',
        package_manager TEXT NOT NULL DEFAULT '',
        test_cmd TEXT NOT NULL DEFAULT '',
        build_layout TEXT NOT NULL DEFAULT '',
        evidence_json TEXT NOT NULL DEFAULT '{}',
        verified INTEGER NOT NULL DEFAULT 0,
        source_scope_id TEXT NOT NULL DEFAULT '',
        hits INTEGER NOT NULL DEFAULT 0,
        promoted_ts REAL NOT NULL DEFAULT 0,
        updated_ts REAL NOT NULL DEFAULT 0,
        schema_version INTEGER NOT NULL DEFAULT 1
    )""",
    "CREATE INDEX IF NOT EXISTS idx_rt_verified ON repo_toolchain(verified, updated_ts DESC)",
)

#: Lockfile → package manager. Ordered: the first existing marker wins, so a repo carrying both
#: ``package-lock.json`` and ``pnpm-lock.yaml`` is treated as pnpm (the stricter lockfile).
_LOCKFILES: tuple[tuple[str, str], ...] = (
    ("pnpm-lock.yaml", "pnpm"),
    ("bun.lockb", "bun"),
    ("yarn.lock", "yarn"),
    ("package-lock.json", "npm"),
    ("uv.lock", "uv"),
    ("poetry.lock", "poetry"),
    ("Pipfile.lock", "pipenv"),
    ("Cargo.lock", "cargo"),
    ("go.sum", "go"),
    ("Gemfile.lock", "bundler"),
    ("composer.lock", "composer"),
)

#: Source roots that describe the layout when present.
_LAYOUT_MARKERS: tuple[str, ...] = ("src", "packages", "apps", "app", "lib", "cmd", "internal")


def _now() -> float:
    return time.time()


def resolve_db_path(bus_root: str | os.PathLike[str] | None = None) -> Path:
    """Resolve ``playbooks.db`` next to the swarm bus (or under ``HERMES_HOME``).

    Accepts a bus root directory, a database file inside it, or a per-root partition path; mirrors
    ``playbooks.resolve_playbooks_db_path`` without importing it, so this module loads standalone.
    """
    if bus_root is not None and str(bus_root).strip():
        p = Path(os.fspath(bus_root)).expanduser()
        if p.name == "playbooks.db":
            return p
        if p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            p = p.parent
        if p.parent.name == "sessions":
            p = p.parent.parent
        return p / "playbooks.db"
    hh = os.environ.get("HERMES_HOME")
    if hh:
        base = Path(hh)
    elif os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        win_base = (Path(local) / "hermes") if local else (Path.home() / "AppData" / "Local" / "hermes")
        base = win_base if win_base.exists() else (Path.home() / ".hermes")
    else:
        base = Path.home() / ".hermes"
    return base / "plugin-data" / "swarm-bus" / "playbooks.db"


def repo_key_for(project_root: str | os.PathLike[str] | None) -> str:
    """Canonical, case-stable key for a repository path (POSIX separators, no trailing slash)."""
    raw = str(project_root or "").strip()
    if not raw:
        return ""
    try:
        p = Path(raw).expanduser().resolve()
    except Exception:
        return raw.replace("\\", "/").rstrip("/")
    return p.as_posix().rstrip("/")


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the ``repo_toolchain`` table; idempotent and additive to the playbook DB."""
    for stmt in _SCHEMA_STATEMENTS:
        conn.execute(stmt)


def _reflexion_module() -> Any:
    """Resolve the top-level ``playbooks.py`` (the Reflexion guidance store) lazily."""
    pkg = (__package__ or "").rpartition(".")[0]
    for name in (f"{pkg}.playbooks" if pkg else "", "hermes_swarm.playbooks", "playbooks"):
        if not name:
            continue
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


def ensure_rules_schema(conn: sqlite3.Connection) -> bool:
    """Create the Reflexion ``playbook_rules`` table beside ``repo_toolchain`` (idempotent).

    Both halves live in one ``playbooks.db``: opening the toolchain half must not leave a DB where
    a later ``promote_eligible_rules`` fails with "no such table" just because facts were written
    first. Returns True when the rules schema is present.
    """
    mod = _reflexion_module()
    fn = getattr(mod, "ensure_playbooks_schema", None) if mod is not None else None
    if callable(fn):
        try:
            fn(conn)
            return True
        except Exception:
            return False
    return False


def promote_reflexion_rules(
    db_path: str | os.PathLike[str] | None = None,
    *,
    bus_root: str | os.PathLike[str] | None = None,
) -> int:
    """Promote quarantined Reflexion rules that have earned promotion (CTX-07).

    Called from a verified ``scope_close`` (through :func:`promote_on_verified_close`): a rule that
    succeeded twice becomes active alongside the repo toolchain facts, closing the learning loop
    instead of leaving every rule permanently quarantined.
    """
    mod = _reflexion_module()
    promote_fn = getattr(mod, "promote_eligible_rules", None) if mod is not None else None
    if not callable(promote_fn):
        return 0
    target = Path(db_path) if db_path is not None else resolve_db_path(bus_root)
    try:
        if not target.parent.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
        tmp_c = connect(target)
        try:
            ensure_rules_schema(tmp_c)
        finally:
            tmp_c.close()
        return int(promote_fn(str(target)) or 0)
    except Exception:
        return 0


def connect(db_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    """Open (and migrate) the playbooks database, creating parent directories."""
    target = Path(db_path) if db_path is not None else resolve_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA journal_size_limit=33554432")
    ensure_schema(conn)
    ensure_rules_schema(conn)
    return conn


def _read_text(path: Path, limit: int = 400_000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit]
    except Exception:
        return ""


def _detect_package_manager(root: Path) -> str:
    for name, manager in _LOCKFILES:
        if (root / name).is_file():
            return manager
    # A pyproject without a lockfile is still pip/uv land; say so plainly instead of guessing "none".
    if (root / "pyproject.toml").is_file() or (root / "setup.py").is_file():
        return "pip"
    if (root / "package.json").is_file():
        return "npm"
    return ""


def _detect_test_cmd(root: Path, package_manager: str) -> str:
    pkg_json = root / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(_read_text(pkg_json, 200_000) or "{}")
        except Exception:
            pkg = {}
        scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
        test_script = str((scripts or {}).get("test") or "").strip() if isinstance(scripts, dict) else ""
        if test_script and "no test specified" not in test_script.lower():
            if package_manager == "pnpm":
                return "pnpm test"
            if package_manager == "yarn":
                return "yarn test"
            if package_manager == "bun":
                return "bun test"
            return "npm test"
    if (root / "pyproject.toml").is_file() or (root / "pytest.ini").is_file() or (root / "tests").is_dir():
        if (root / "pyproject.toml").is_file() and "pytest" in _read_text(root / "pyproject.toml").lower():
            return "pytest -q"
        if (root / "tests").is_dir() or (root / "pytest.ini").is_file():
            return "pytest -q"
    if (root / "Cargo.toml").is_file():
        return "cargo test"
    if (root / "go.mod").is_file():
        return "go test ./..."
    makefile = root / "Makefile"
    if makefile.is_file():
        text = _read_text(makefile, 64_000)
        for line in text.splitlines():
            if line.rstrip().endswith(":") and line.split(":", 1)[0].strip() == "test":
                return "make test"
    return ""


def _detect_layout(root: Path) -> str:
    present = [name for name in _LAYOUT_MARKERS if (root / name).is_dir()]
    if "src" in present:
        return "src"
    if "packages" in present:
        return "packages"
    if "apps" in present:
        return "apps"
    if present:
        return present[0]
    return "flat"


def detect_facts(project_root: str | os.PathLike[str] | None) -> dict[str, Any]:
    """Deterministic environment facts for ``project_root`` (never raises, never calls a model)."""
    raw = str(project_root or "").strip()
    if not raw:
        return {"repo_key": "", "package_manager": "", "test_cmd": "", "build_layout": ""}
    root = Path(raw).expanduser()
    try:
        root = root.resolve()
    except Exception:
        pass
    exists = root.is_dir()
    manager = _detect_package_manager(root) if exists else ""
    return {
        "repo_key": repo_key_for(root),
        "repo_label": root.name,
        "package_manager": manager,
        "test_cmd": _detect_test_cmd(root, manager) if exists else "",
        "build_layout": _detect_layout(root) if exists else "",
    }


def record_repo_toolchain(
    target: Any,
    facts: dict[str, Any],
    *,
    source_scope_id: str = "",
    verified: bool = True,
) -> dict[str, Any]:
    """Upsert one repository's facts. ``target`` is a path (``playbooks.db``) or an open connection.

    Unverified facts are stored with ``verified=0`` so they can be inspected but are never served
    as a trusted default by :func:`lookup_repo_toolchain`.
    """
    if not isinstance(facts, dict):
        return {"ok": False, "error": "facts must be a dict"}
    key = str(facts.get("repo_key") or "").strip()
    if not key:
        return {"ok": False, "error": "repo_key is required"}
    own_conn = isinstance(target, (str, os.PathLike)) or target is None
    conn = connect(target) if own_conn else target
    try:
        now = _now()
        evidence = {
            k: str(facts.get(k) or "")
            for k in ("package_manager", "test_cmd", "build_layout")
            if str(facts.get(k) or "").strip()
        }
        row = conn.execute("SELECT hits, promoted_ts FROM repo_toolchain WHERE repo_key=?", (key,)).fetchone()
        hits = int((row["hits"] if row else 0) or 0) + 1
        promoted = float((row["promoted_ts"] if row else 0) or 0) or now
        conn.execute(
            "INSERT INTO repo_toolchain(repo_key, repo_label, package_manager, test_cmd, build_layout,"
            " evidence_json, verified, source_scope_id, hits, promoted_ts, updated_ts, schema_version)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(repo_key) DO UPDATE SET repo_label=excluded.repo_label,"
            " package_manager=CASE WHEN excluded.package_manager!='' THEN excluded.package_manager ELSE repo_toolchain.package_manager END,"
            " test_cmd=CASE WHEN excluded.test_cmd!='' THEN excluded.test_cmd ELSE repo_toolchain.test_cmd END,"
            " build_layout=CASE WHEN excluded.build_layout!='' THEN excluded.build_layout ELSE repo_toolchain.build_layout END,"
            " evidence_json=excluded.evidence_json, verified=excluded.verified,"
            " source_scope_id=excluded.source_scope_id, hits=excluded.hits, updated_ts=excluded.updated_ts",
            (
                key,
                str(facts.get("repo_label") or ""),
                str(facts.get("package_manager") or ""),
                str(facts.get("test_cmd") or ""),
                str(facts.get("build_layout") or ""),
                json.dumps(evidence, ensure_ascii=False),
                1 if verified else 0,
                str(source_scope_id or ""),
                hits,
                promoted,
                now,
                SCHEMA_VERSION,
            ),
        )
        conn.commit()
        return {"ok": True, "repo_key": key, "hits": hits, "verified": bool(verified)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        if own_conn:
            try:
                conn.close()
            except Exception:
                pass


def lookup_repo_toolchain(target: Any, repo_key: str) -> dict[str, Any] | None:
    """Return the verified facts for ``repo_key``, or ``None`` when nothing trusted exists."""
    key = str(repo_key or "").strip()
    if not key:
        return None
    own_conn = isinstance(target, (str, os.PathLike)) or target is None
    try:
        conn = connect(target) if own_conn else target
    except Exception:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM repo_toolchain WHERE repo_key=? AND verified=1 LIMIT 1", (key,)
        ).fetchone()
        if row is None:
            return None
        out = dict(row)
        try:
            out["evidence"] = json.loads(str(out.get("evidence_json") or "{}"))
        except Exception:
            out["evidence"] = {}
        return out
    except Exception:
        return None
    finally:
        if own_conn:
            try:
                conn.close()
            except Exception:
                pass


def record_injected_rule_outcomes(
    db_path: str | os.PathLike[str] | None = None,
    rule_ids: Any = None,
    *,
    regressed: bool = False,
    bus_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Record verdict outcomes for the rules a packet injected into a step (CTX-07, second half).

    ``rule_ids`` is the ``playbook_rule_ids`` list persisted on the step packet by
    ``compile_work_packet``. A PASS counts as a success run (feeding promotion), a FAIL as a
    regression (two regressions demote the rule). Never raises.
    """
    mod = _reflexion_module()
    record_fn = getattr(mod, "record_rule_outcome", None) if mod is not None else None
    if not callable(record_fn):
        return {"ok": False, "error": "playbooks module unavailable", "recorded": 0}
    try:
        ids = [int(r) for r in (rule_ids or []) if int(r or 0) > 0]
    except (TypeError, ValueError):
        ids = []
    if not ids:
        return {"ok": True, "recorded": 0, "rules": []}
    target = Path(db_path) if db_path is not None else resolve_db_path(bus_root)
    out: dict[str, Any] = {"ok": True, "recorded": 0, "rules": [], "errors": []}
    for rid in dict.fromkeys(ids):
        try:
            res = record_fn(str(target), int(rid), regressed=bool(regressed))
            out["rules"].append(res)
            if isinstance(res, dict) and res.get("ok"):
                out["recorded"] += 1
        except Exception as exc:
            out["errors"].append(f"#{rid}: {exc}")
    out["ok"] = not out["errors"]
    return out


def promote_on_verified_close(
    project_root: str | os.PathLike[str] | None,
    *,
    db_path: str | os.PathLike[str] | None = None,
    bus_root: str | os.PathLike[str] | None = None,
    scope_id: str = "",
    verified: bool = False,
) -> dict[str, Any] | None:
    """Promote facts only for a verified close; unverified closes teach nothing."""
    if not verified:
        return None
    facts = detect_facts(project_root)
    if not facts.get("repo_key"):
        return None
    target = db_path if db_path is not None else resolve_db_path(bus_root)
    res = record_repo_toolchain(target, facts, source_scope_id=scope_id, verified=True)
    # CTX-07: a verified close is the promotion gate for *both* halves of playbooks.db — repo
    # facts and the Reflexion rules that earned a second success — so verified guidance activates
    # alongside the toolchain instead of staying quarantined forever.
    promoted_rules = promote_reflexion_rules(target)
    return {
        "ok": bool(res.get("ok")),
        "path": str(target),
        "promoted_rules": promoted_rules,
        **facts,
        **res,
    }

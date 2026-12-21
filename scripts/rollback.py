#!/usr/bin/env python3
"""Roll the installed Hermes Swarm plugin back to a previous release, and drill it.

    python scripts/rollback.py --to v24.0.0                  # restore that release
    python scripts/rollback.py --to ./dist/hermes-swarm-24   # restore a directory/archive tree
    python scripts/rollback.py --to v24.0.0 --dry-run        # print the plan, change nothing
    python scripts/rollback.py --drill --to v24.0.0 --candidate .   # two-version drill

``--to`` accepts a git ref (``git archive`` is extracted to a temp dir) or a
directory that contains ``plugin.yaml`` (unified root layout; legacy
``scripts/install.py`` + ``packages/plugin`` trees remain supported for
pre-v0.31 rollbacks).

What a rollback does (OPS-04)
-----------------------------
1. reads the installed version and the target release version;
2. refuses while a live gateway/desktop pid serves this ``HERMES_HOME`` (exit 4);
3. copies the live bus database and proves the *target* code boots against it —
   ``bus.connect`` + ``scope_open`` + ``scope_get`` round-trip on the copy — before
   any file is replaced (exit 5 when the target cannot read the current schema);
4. snapshots the current plugin, desktop half, skills, and ``config.yaml`` under
   ``$HERMES_HOME/.hermes-swarm-backups/<stamp>-<version>/``;
5. installs the target release with that release's own ``install.py`` and runs
   ``--verify``;
6. if verify fails, restores the snapshot and says so (a rollback is itself
   reversible — that is the roll-forward path);
7. re-runs the DB round-trip against the installed target build.

Exit codes
    0  OK
    1  ERROR (install or verify failed; the snapshot was restored unless stated)
    2  DEPENDENCY_MISSING (PyYAML missing; nothing was changed)
    4  LIVE_PROCESS (a live pid owns this home; nothing was changed)
    5  SCHEMA_INCOMPATIBLE (target code cannot read the current bus database)

The runbook — what to run, what to expect, and how to roll forward again — is in
``docs/ROLLBACK.md``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import _prereq  # noqa: E402

_DEFAULT_SKILLS = ("swarm", "swarm-cooperation")


def _load_path_utils():
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    try:
        import path_utils as _pu  # type: ignore[import-not-found]
        return _pu
    except Exception:
        return None


def _resolve_home(raw: str | Path | None) -> Path:
    if raw:
        return Path(raw).expanduser().resolve()
    pu = _load_path_utils()
    if pu is not None and callable(getattr(pu, "resolve_hermes_home", None)):
        return pu.resolve_hermes_home().resolve()
    env = (os.environ.get("HERMES_HOME") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return (Path(os.environ["LOCALAPPDATA"]) / "hermes").resolve()
    return (Path.home() / ".hermes").resolve()


def _skill_names(home: Path) -> list[str]:
    names = list(_DEFAULT_SKILLS)
    manifest = home / "plugins" / ID / ".install-manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            for item in data.get("skills") or []:
                s = str(item).strip()
                if s and s not in names:
                    names.append(s)
        except Exception:
            pass
    return names


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    if os.name == "nt":
        is_junc = getattr(os.path, "isjunction", None)
        if callable(is_junc) and is_junc(path):
            return True
    return False


def _remove_path_safely(path: Path) -> None:
    if not path.exists() and not _is_link_or_junction(path):
        return
    if _is_link_or_junction(path):
        try:
            path.unlink()
        except OSError:
            os.rmdir(path)
    elif path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    pu = _load_path_utils()
    if pu is not None and callable(getattr(pu, "pid_is_alive", None)):
        try:
            return bool(pu.pid_is_alive(int(pid)))
        except Exception:
            pass
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        ERROR_ACCESS_DENIED = 5
        STILL_ACTIVE = 259
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_bool
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _live_processes(home: Path) -> list[dict[str, Any]]:
    live: list[dict[str, Any]] = []
    for rel, kind in (("gateway.pid", "gateway"), ("desktop.pid", "desktop")):
        pidfile = home / rel
        if not pidfile.is_file():
            continue
        try:
            text = pidfile.read_text(encoding="utf-8", errors="ignore").strip()
            pid = int(json.loads(text)["pid"]) if text.startswith("{") else int(text.split()[0])
        except Exception:
            continue
        if _pid_alive(pid):
            live.append({"kind": kind, "pid": pid, "pidfile": str(pidfile)})
    return live

ID = "hermes-swarm"
BACKUP_DIRNAME = ".hermes-swarm-backups"
DB_REL = Path("plugin-data") / "swarm-bus" / "swarm_bus.db"
MANIFEST_NAME = ".install-manifest.json"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_DEPENDENCY = _prereq.EXIT_DEPENDENCY
EXIT_LIVE = 4
EXIT_SCHEMA = 5

_VERSION_RE = re.compile(r'^version:\s*["\']?([^"\'\s#]+)', re.MULTILINE)


class RollbackError(RuntimeError):
    def __init__(self, code: str, message: str, *, next_step: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.next_step = next_step


# ----------------------------------------------------------------------- helpers


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("HERMES_DISABLE_LAZY_INSTALLS", "1")
    return env


def _run(
    argv: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 600,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = _env()
    if env_extra:
        env.update(env_extra)
    nt_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if (os.name == "nt" and getattr(subprocess, "CREATE_NO_WINDOW", 0)) else {}
    return subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
        check=False,
        **nt_kw,
    )


def _read_version(tree: Path) -> str:
    """Version from ``plugin.yaml`` (regex, no PyYAML needed).

    Accepts either a unified root plugin directory (``plugin.yaml``) or a legacy
    release tree whose manifest sits at ``packages/plugin/plugin.yaml``.
    """
    for candidate in (tree / "plugin.yaml", tree / "packages" / "plugin" / "plugin.yaml"):
        ver = _read_yaml_version(candidate)
        if ver:
            return ver
    return ""


def _read_yaml_version(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = _VERSION_RE.search(text)
    return match.group(1).strip() if match else ""


def installed_version(home: Path) -> str:
    ver = _read_yaml_version(home / "plugins" / ID / "plugin.yaml")
    if ver:
        return ver
    # Note: legacy fallback only for pre-v0.31 installs that still carry .hermes-package.json.
    try:
        data = json.loads((home / "desktop-plugins" / ID / ".hermes-package.json").read_text(encoding="utf-8"))
        return str(data.get("version") or "")
    except Exception:
        return ""


_GIT_SCRUB_KEYS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_PREFIX",
    "GIT_SUPER_PREFIX",
)

_UNIFIED_IGNORE = shutil.ignore_patterns(
    ".git",
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".pytest_cache",
    ".venv*",
    "node_modules",
    "pytest-of-*",
    "swarm-golden-repo-*",
    "*.db",
    "*.db-wal",
    "*.db-shm",
)


def _scrubbed_git_env() -> dict[str, str]:
    pu = _load_path_utils()
    if pu is not None and callable(getattr(pu, "scrubbed_git_env", None)):
        return pu.scrubbed_git_env()
    env = {k: v for k, v in _env().items() if k not in _GIT_SCRUB_KEYS}
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    return env


def _bus_dir_for(tree: Path) -> Path:
    if (tree / "bus.py").is_file():
        return tree
    return tree / "packages" / "plugin"


def resolve_source(spec: str) -> tuple[Path, Path | None]:
    """Return ``(tree, temp_dir_to_clean)`` for a directory or a git ref."""
    candidate = Path(spec).expanduser()
    if candidate.is_dir() and (candidate / "plugin.yaml").is_file():
        return candidate.resolve(), None
    if candidate.is_dir() and (candidate / "scripts" / "install.py").is_file():
        return candidate.resolve(), None
    if candidate.is_dir() and (candidate / "packages" / "plugin" / "plugin.yaml").is_file():
        return candidate.resolve(), None
    # Treat it as a git ref: `git archive` is read-only and works with no worktree.
    tmp = Path(tempfile.mkdtemp(prefix="swarm-rollback-"))
    try:
        pu = _load_path_utils()
        git_env = _scrubbed_git_env()
        git_prefix = pu.git_cmd_prefix() if (pu is not None and callable(getattr(pu, "git_cmd_prefix", None))) else ["git"]
        nt_kw = pu.subprocess_nt_kwargs() if (pu is not None and callable(getattr(pu, "subprocess_nt_kwargs", None))) else {}
        proc = subprocess.run(
            [*git_prefix, "-C", str(REPO_ROOT), "archive", "--format=tar", spec],
            capture_output=True,
            check=False,
            timeout=300,
            env=git_env,
            **nt_kw,
        )
        if proc.returncode != 0 or not proc.stdout:
            raise RollbackError(
                "SOURCE_UNRESOLVED",
                f"cannot resolve {spec!r} as a directory or git ref: "
                f"{(proc.stderr or b'').decode('utf-8', 'replace').strip()[:300]}",
                next_step="pass --to <dir-with-plugin.yaml> or a tagged git ref",
            )
        import io

        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tar:
            try:
                tar.extractall(tmp, filter="data")
            except TypeError:
                tar.extractall(tmp)
    except RollbackError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RollbackError(
            "SOURCE_UNRESOLVED",
            f"cannot extract git ref {spec!r}: {type(exc).__name__}: {exc}",
            next_step="check `git tag --list` and retry",
        ) from None
    has_unified = (tmp / "plugin.yaml").is_file() and (tmp / "bus.py").is_file()
    has_legacy = (tmp / "scripts" / "install.py").is_file()
    if not (has_unified or has_legacy):
        shutil.rmtree(tmp, ignore_errors=True)
        raise RollbackError(
            "SOURCE_INVALID",
            f"{spec!r} does not contain a unified root plugin.yaml+bus.py or legacy scripts/install.py",
            next_step="roll back with a release tree, not an arbitrary archive",
        )
    return tmp, tmp


def db_path(home: Path) -> Path:
    """Mirror of ``path_utils.bus_dir()`` so no plugin import is needed."""
    return home / DB_REL


# -------------------------------------------------------------------- DB probe


_PROBE_SRC = r"""
import json, sys
plugin_dir, db_copy = sys.argv[1], sys.argv[2]
sys.path.insert(0, plugin_dir)
out = {"ok": False}
try:
    import bus
    conn = bus.connect(db_copy)
    bus.scope_open(
        conn,
        root_swarm_id="sw_rollback_probe",
        owner_session="rollback_probe",
        tier="B",
        vision_anchor="rollback drill probe",
        scope_id="sw_rollback_probe",
    )
    got = bus.scope_get(conn, "sw_rollback_probe")
    out["scope_id"] = str((got or {}).get("scope_id") or "")
    out["state"] = str((got or {}).get("state") or "")
    out["ok"] = out["scope_id"] == "sw_rollback_probe"
    close = getattr(bus, "close_all", None)
    if callable(close):
        close()
except Exception as exc:
    out["error"] = f"{type(exc).__name__}: {exc}"
print(json.dumps(out))
"""


def probe_db(plugin_dir: Path, db: Path) -> dict:
    """Round-trip one scope through *plugin_dir*'s bus against a copy of *db*.

    The live database is never opened for writing: the file (plus WAL/SHM) is
    copied to a scratch directory and the probe runs there.
    """
    if not db.is_file():
        return {"ok": True, "skipped": "no bus database yet (a fresh install has none)"}
    scratch = Path(tempfile.mkdtemp(prefix="swarm-rollback-db-"))
    copy = scratch / db.name
    try:
        shutil.copy2(db, copy)
        for suffix in ("-wal", "-shm"):
            side = db.with_name(db.name + suffix)
            if side.is_file():
                shutil.copy2(side, copy.with_name(copy.name + suffix))
        proc = _run([sys.executable, "-c", _PROBE_SRC, str(plugin_dir), str(copy)], timeout=180)
        line = (proc.stdout or "").strip().splitlines()[-1] if (proc.stdout or "").strip() else ""
        try:
            payload = json.loads(line) if line.startswith("{") else {}
        except Exception:
            payload = {}
        if not payload:
            payload = {
                "ok": False,
                "error": ((proc.stderr or proc.stdout or "").strip().splitlines() or ["probe produced no JSON"])[-1],
            }
        return payload
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


_SEED_SRC = r"""
import json, os, sys
plugin_dir, db, scope = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, plugin_dir)
out = {"ok": False}
try:
    import bus
    os.makedirs(os.path.dirname(db), exist_ok=True)
    conn = bus.connect(db)
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="drill_owner",
        tier="B",
        vision_anchor="rollback drill anchor",
        scope_id=scope,
    )
    out["ok"] = bus.scope_get(conn, scope) is not None
    close = getattr(bus, "close_all", None)
    if callable(close):
        close()
except Exception as exc:
    out["error"] = f"{type(exc).__name__}: {exc}"
print(json.dumps(out))
"""


def seed_scope(home: Path, plugin_dir: Path, scope_id: str = "sw_drill_anchor") -> dict:
    """Create one real scope in the drill home so the rollback probe has a database."""
    db = db_path(home)
    try:
        db.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    proc = _run([sys.executable, "-c", _SEED_SRC, str(plugin_dir), str(db), scope_id], timeout=180)
    line = (proc.stdout or "").strip().splitlines()
    try:
        payload = json.loads(line[-1]) if line else {}
    except Exception:
        payload = {}
    if not payload:
        payload = {"ok": False, "error": ((proc.stderr or "").strip().splitlines() or ["seed produced no JSON"])[-1]}
    return payload


# --------------------------------------------------------------------- snapshot


def snapshot(home: Path, *, label: str) -> Path:
    """Copy the installed halves, skills, and config into a restore point."""
    dest = home / BACKUP_DIRNAME / f"{_stamp()}-{label or 'unknown'}"
    dest.mkdir(parents=True, exist_ok=True)
    pairs = [
        (home / "plugins" / ID, dest / "plugin"),
        (home / "desktop-plugins" / ID, dest / "desktop"),
    ]
    for name in _skill_names(home):
        pairs.append((home / "skills" / name, dest / "skills" / name))
    copied: list[str] = []
    for src, dst in pairs:
        if not src.is_dir():
            continue
        shutil.copytree(src, dst)
        copied.append(src.relative_to(home).as_posix())
    cfg = home / "config.yaml"
    if cfg.is_file():
        shutil.copy2(cfg, dest / "config.yaml")
        copied.append("config.yaml")
    (dest / "receipt.json").write_text(
        json.dumps(
            {
                "plugin": ID,
                "label": label,
                "version": installed_version(home),
                "created_at": _utc(),
                "restored_paths": copied,
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return dest


def restore(home: Path, backup: Path) -> list[str]:
    """Put a snapshot back in place. Best effort; returns the paths restored."""
    restored: list[str] = []
    pairs = [("plugin", home / "plugins" / ID), ("desktop", home / "desktop-plugins" / ID)]
    for name in _skill_names(home):
        pairs.append((f"skills/{name}", home / "skills" / name))
    for rel, target in pairs:
        src = backup / rel
        if not src.is_dir():
            continue
        _remove_path_safely(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, target)
        restored.append(target.relative_to(home).as_posix())
    cfg = backup / "config.yaml"
    if cfg.is_file():
        shutil.copy2(cfg, home / "config.yaml")
        restored.append("config.yaml")
    return restored


# ---------------------------------------------------------------------- actions


def _installer_supports_home_flag(tree: Path) -> bool:
    """Older releases may predate ``install.py --hermes-home``.

    A rollback must be able to target a tagged release, not only a tree built from
    the current branch. Probe the target installer's own help; when the flag is
    absent, pass the home through ``HERMES_HOME`` instead.
    """
    proc = _run(
        [sys.executable, str(tree / "scripts" / "install.py"), "--help"],
        cwd=tree,
        timeout=120,
    )
    return "--hermes-home" in f"{proc.stdout}\n{proc.stderr}"


def _install_unified(from_tree: Path, home: Path) -> int:
    target = home / "plugins" / ID
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _remove_path_safely(target)
        shutil.copytree(from_tree, target, ignore=_UNIFIED_IGNORE)
    except OSError as exc:
        print(f"ERROR: unified install failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(f"installed unified plugin tree into {target} ({_read_version(target)})")
    return EXIT_OK


def _verify_unified(tree: Path, home: Path) -> int:
    target = home / "plugins" / ID
    expected_ver = _read_version(tree)
    problems: list[str] = []
    for rel in ("plugin.yaml", "__init__.py", "bus.py", "dashboard/plugin_api.py", "desktop/plugin.js"):
        if not (target / rel).is_file():
            problems.append(f"missing {rel} under {target}")
    installed_ver = _read_version(target)
    if expected_ver and installed_ver != expected_ver:
        problems.append(f"installed version {installed_ver!r} != target {expected_ver!r}")
    bundle = target / "desktop" / "plugin.js"
    if expected_ver and bundle.is_file():
        text = bundle.read_text(encoding="utf-8", errors="ignore")
        if not re.search(rf"PLUGIN_VERSION_FALLBACK\s*=\s*['\"]{re.escape(expected_ver)}['\"]", text):
            problems.append(f"desktop/plugin.js version does not match {expected_ver}")
    if problems:
        for p in problems:
            print(f"ERROR: verify failed: {p}", file=sys.stderr)
        return EXIT_ERROR
    print(f"verify: OK ({target} at {installed_ver})")
    return EXIT_OK


def _install(from_tree: Path, home: Path, *, run_verify: bool) -> int:
    legacy = from_tree / "scripts" / "install.py"
    if not legacy.is_file():
        rc = _install_unified(from_tree, home)
        if rc == EXIT_OK and run_verify:
            return _verify_unified(from_tree, home)
        return rc
    args = [sys.executable, str(legacy)]
    env_extra: dict[str, str] = {}
    if _installer_supports_home_flag(from_tree):
        args.extend(["--hermes-home", str(home)])
    else:
        env_extra["HERMES_HOME"] = str(home)
    if run_verify:
        args.insert(2, "--verify")
    proc = _run(args, cwd=from_tree, env_extra=env_extra)
    sys.stdout.write(proc.stdout or "")
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr or "")
    return proc.returncode


def _install_and_verify(tree: Path, home: Path) -> int:
    """Install first, then verify — ``install.py --verify`` alone never copies files."""
    rc = _install(tree, home, run_verify=False)
    if rc != 0:
        return rc
    return _verify(tree, home)


def _verify(tree: Path, home: Path) -> int:
    legacy = tree / "scripts" / "install.py"
    if not legacy.is_file():
        return _verify_unified(tree, home)
    args = [sys.executable, str(legacy), "--verify"]
    env_extra: dict[str, str] = {}
    if _installer_supports_home_flag(tree):
        args.extend(["--hermes-home", str(home)])
    else:
        env_extra["HERMES_HOME"] = str(home)
    proc = _run(args, cwd=tree, env_extra=env_extra)
    sys.stdout.write(proc.stdout or "")
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr or "")
    return proc.returncode


def _refuse_if_live(home: Path, *, force: bool) -> int:
    live = _live_processes(home)
    if not live or force:
        return EXIT_OK
    print(f"ERROR: rollback refused (exit {EXIT_LIVE} / LIVE_PROCESS).", file=sys.stderr)
    for item in live:
        print(f"  - live {item['kind']} pid={item['pid']} (from {item['pidfile']})", file=sys.stderr)
    print(
        "  - Stop the gateway and quit Hermes Desktop, then re-run.\n"
        "  - Nothing was changed; the installed version is untouched.",
        file=sys.stderr,
    )
    return EXIT_LIVE


def rollback(*, to_spec: str, home: Path, dry_run: bool, force: bool, allow_schema: bool) -> int:
    tree, temp = resolve_source(to_spec)
    try:
        target_ver = _read_version(tree)
        current_ver = installed_version(home)
        if not target_ver:
            raise RollbackError(
                "SOURCE_INVALID",
                f"{tree} declares no version in plugin.yaml",
                next_step="use a release tree with a versioned plugin.yaml",
            )
        print(f"rollback: {current_ver or '(not installed)'} -> {target_ver}  (source={tree})")
        if current_ver and current_ver == target_ver:
            print(f"note: installed and target versions are identical ({target_ver}); "
                  f"the files are still replaced from the target tree")
        if current_ver and _version_tuple(target_ver) > _version_tuple(current_ver):
            print(f"note: {target_ver} is newer than {current_ver}: this run is an upgrade, not a rollback")

        rc = _refuse_if_live(home, force=force)
        if rc != EXIT_OK:
            return rc

        db = db_path(home)
        pre = probe_db(_bus_dir_for(tree), db)
        if pre.get("skipped"):
            print(f"db: {pre['skipped']}")
        elif pre.get("ok"):
            print(f"db: target code round-tripped scope {pre.get('scope_id')} on a copy of the current database")
        elif allow_schema:
            print(f"db: target code could not read the current database ({pre.get('error')}); "
                  f"continuing because --allow-schema-downgrade was passed", file=sys.stderr)
        else:
            print(f"ERROR: rollback blocked (exit {EXIT_SCHEMA} / SCHEMA_INCOMPATIBLE).", file=sys.stderr)
            print(f"  - {target_ver} cannot open the current bus database: {pre.get('error')}", file=sys.stderr)
            print(
                "  - The live database was not modified and the install was not touched.\n"
                "  - Restore that database from a pre-upgrade backup, or pass\n"
                "    --allow-schema-downgrade if you accept a possibly unreadable history.",
                file=sys.stderr,
            )
            return EXIT_SCHEMA

        if dry_run:
            print(f"files: would snapshot the current install under {home / BACKUP_DIRNAME}")
            print(f"files: would install {target_ver} from {tree}")
            print("verify: would verify the unified plugin root (or legacy install.py --verify)")
            print("\nDry run — nothing was changed.")
            return EXIT_OK

        backup = snapshot(home, label=current_ver or "unversioned")
        print(f"backup: {backup}")

        install_rc = _install(tree, home, run_verify=False)
        if install_rc != 0:
            restored = restore(home, backup)
            print(
                f"ERROR: install of {target_ver} exited {install_rc} (exit {EXIT_ERROR} / ERROR).",
                file=sys.stderr,
            )
            print(f"  - restored: {', '.join(restored) or 'nothing'}", file=sys.stderr)
            return EXIT_ERROR

        verify_rc = _verify(tree, home)
        if verify_rc != 0:
            restored = restore(home, backup)
            print(
                f"ERROR: {target_ver} installed but --verify exited {verify_rc} "
                f"(exit {EXIT_ERROR} / ERROR).",
                file=sys.stderr,
            )
            print(
                f"  - restored the previous install from {backup}: {', '.join(restored) or 'nothing'}\n"
                f"  - installed version is now {installed_version(home) or '(unknown)'}",
                file=sys.stderr,
            )
            return EXIT_ERROR

        post = probe_db(home / "plugins" / ID, db)
        if post.get("skipped"):
            print(f"db: {post['skipped']}")
        elif post.get("ok"):
            print(f"db: downgraded build round-tripped scope {post.get('scope_id')} ({post.get('state')})")
        else:
            print(
                f"WARN: the downgraded build failed the DB round-trip ({post.get('error')}); "
                f"files verify green, roll forward with `hermes plugins update hermes-swarm` or dev-link if needed",
                file=sys.stderr,
            )

        print(f"rollback: OK (installed {installed_version(home) or target_ver}, backup {backup})")
        print("next: open a NEW chat (plugin tools load per session); roll forward with `hermes plugins update hermes-swarm`")
        return EXIT_OK
    finally:
        if temp is not None:
            shutil.rmtree(temp, ignore_errors=True)


def _version_tuple(value: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in re.split(r"[.+-]", value or ""):
        if chunk.isdigit():
            parts.append(int(chunk))
        elif parts:
            break
    return tuple(parts) or (0,)


def drill(*, previous_spec: str, candidate_spec: str, home: Path, force: bool, keep: bool) -> int:
    """install previous -> upgrade to candidate -> roll back -> verify + DB round-trip."""
    previous, prev_tmp = resolve_source(previous_spec)
    candidate, cand_tmp = resolve_source(candidate_spec)
    created_home = not home.exists()
    try:
        prev_ver = _read_version(previous)
        cand_ver = _read_version(candidate)
        if not prev_ver or not cand_ver:
            raise RollbackError(
                "SOURCE_INVALID",
                "both drill trees must declare a version in plugin.yaml",
                next_step="pass two release trees with plugin.yaml versions",
            )
        print(f"drill: {prev_ver} -> {cand_ver} -> {prev_ver}  (home={home})")
        home.mkdir(parents=True, exist_ok=True)

        print(f"stage 1/4 install {prev_ver}")
        rc = _install_and_verify(previous, home)
        if rc != 0 or installed_version(home) != prev_ver:
            print(f"ERROR: install of {prev_ver} failed (rc={rc}, installed={installed_version(home)})", file=sys.stderr)
            return EXIT_ERROR

        seeded = seed_scope(home, home / "plugins" / ID)
        if not seeded.get("ok"):
            print(f"ERROR: could not seed a drill scope in the bus: {seeded.get('error')}", file=sys.stderr)
            return EXIT_ERROR
        print(f"stage 2/4 upgrade to {cand_ver}")
        rc = _install_and_verify(candidate, home)
        if rc != 0 or installed_version(home) != cand_ver:
            print(f"ERROR: upgrade to {cand_ver} failed (rc={rc}, installed={installed_version(home)})", file=sys.stderr)
            return EXIT_ERROR

        print(f"stage 3/4 roll back to {prev_ver}")
        rc = rollback(
            to_spec=str(previous),
            home=home,
            dry_run=False,
            force=force,
            allow_schema=False,
        )
        if rc != 0:
            print(f"ERROR: rollback to {prev_ver} exited {rc}", file=sys.stderr)
            return rc
        if installed_version(home) != prev_ver:
            print(
                f"ERROR: installed version is {installed_version(home)!r} after rollback, expected {prev_ver!r}",
                file=sys.stderr,
            )
            return EXIT_ERROR

        print(f"stage 4/4 verify {prev_ver} and round-trip one scope on the downgraded build")
        rc = _verify(previous, home)
        if rc != 0:
            print(f"ERROR: verify after rollback exited {rc}", file=sys.stderr)
            return EXIT_ERROR
        probe = probe_db(home / "plugins" / ID, db_path(home))
        if not probe.get("ok") and not probe.get("skipped"):
            print(f"ERROR: DB round-trip failed after rollback: {probe.get('error')}", file=sys.stderr)
            return EXIT_ERROR
        print(f"drill: OK ({prev_ver} -> {cand_ver} -> {prev_ver})")
        return EXIT_OK
    finally:
        for tmp in (prev_tmp, cand_tmp):
            if tmp is not None:
                shutil.rmtree(tmp, ignore_errors=True)
        if created_home and not keep:
            shutil.rmtree(home, ignore_errors=True)


# ------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Roll the installed Hermes Swarm plugin back to a previous release.")
    parser.add_argument("--to", required=True, help="Previous release: git ref or a directory with plugin.yaml (or legacy scripts/install.py)")
    parser.add_argument("--candidate", default="", help="With --drill: the newer tree to upgrade to first")
    parser.add_argument("--drill", action="store_true", help="Run install -> upgrade -> rollback -> verify -> DB probe")
    parser.add_argument("--hermes-home", default="", help="Override target $HERMES_HOME directory")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan and the DB probe; change nothing")
    parser.add_argument("--force", action="store_true", help="Continue even while a live pid owns this home")
    parser.add_argument(
        "--allow-schema-downgrade",
        action="store_true",
        help="Install the target even when it cannot read the current bus database",
    )
    parser.add_argument("--keep", action="store_true", help="With --drill: keep the temporary HERMES_HOME")
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if callable(rec):
            try:
                rec(encoding="utf-8", errors="replace")
            except Exception:
                pass
    args = parser.parse_args(argv)

    missing = _prereq.missing_requirements()
    if missing and not args.dry_run:
        print(_prereq.format_missing(missing), file=sys.stderr)
        return EXIT_DEPENDENCY

    home = _resolve_home(args.hermes_home)
    try:
        if args.drill:
            return drill(
                previous_spec=args.to,
                candidate_spec=args.candidate or str(REPO_ROOT),
                home=home,
                force=args.force,
                keep=args.keep,
            )
        return rollback(
            to_spec=args.to,
            home=home,
            dry_run=args.dry_run,
            force=args.force,
            allow_schema=args.allow_schema_downgrade,
        )
    except RollbackError as exc:
        print(f"ERROR: {exc.code} — {exc}", file=sys.stderr)
        if exc.next_step:
            print(f"  next: {exc.next_step}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
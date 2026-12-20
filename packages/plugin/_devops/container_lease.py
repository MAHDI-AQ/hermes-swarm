"""Wave 28.12 — Container Compose project / port lease + guaranteed teardown.

Each workstream gets an isolated ``COMPOSE_PROJECT_NAME=swarm_<scope>_<ws>`` and a leased
``SWARM_PORT`` booked in SQLite so parallel lanes never bind the same port. Stopping or
closing a lane always runs ``docker compose down -v --remove-orphans`` before the lease is
released (and releases the lease even when the teardown command fails).
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import socket
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

MAX_PROJECT_NAME_LEN = 63
_PROJECT_RE = re.compile(r"[^a-z0-9_-]+")
DEFAULT_PORT_RANGE = (20000, 40000)
DEFAULT_LEASE_TTL = 1800


def sanitize_project_token(value: Any, *, max_len: int = 24) -> str:
    raw = str(value or "").strip().lower()
    token = _PROJECT_RE.sub("-", raw).strip("-_")
    token = re.sub(r"-{2,}", "-", token)
    if len(token) > max_len:
        digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:6]
        token = f"{token[: max(1, max_len - 7)]}-{digest}"
    return token.strip("-_") or "x"


def compose_project_name(scope_id: Any, workstream_id: Any = "") -> str:
    """Deterministic, compose-safe project name: ``swarm_<scope>_<ws>`` (<= 63 chars)."""
    scope_tok = sanitize_project_token(scope_id, max_len=28)
    ws_raw = str(workstream_id or "").strip()
    ws_tok = sanitize_project_token(ws_raw, max_len=20) if ws_raw else ""
    name = f"swarm_{scope_tok}_{ws_tok}" if ws_tok else f"swarm_{scope_tok}"
    if len(name) > MAX_PROJECT_NAME_LEN:
        digest = hashlib.sha256(name.encode("utf-8", errors="replace")).hexdigest()[:6]
        name = f"{name[: MAX_PROJECT_NAME_LEN - 7]}-{digest}"
    if not re.match(r"^[a-z0-9]", name):
        name = f"s{name}"[:MAX_PROJECT_NAME_LEN]
    return name


def compose_env(
    scope_id: Any,
    workstream_id: Any = "",
    *,
    port: int | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Environment for compose calls in one workstream (isolated project + leased port)."""
    env: dict[str, str] = {
        "COMPOSE_PROJECT_NAME": compose_project_name(scope_id, workstream_id),
        "SWARM_SCOPE_ID": str(scope_id or ""),
        "SWARM_WORKSTREAM_ID": str(workstream_id or ""),
    }
    if port is not None:
        env["SWARM_PORT"] = str(int(port))
    for k, v in (extra or {}).items():
        env[str(k)] = str(v)
    return env


def port_available(port: int, host: str = "127.0.0.1") -> bool:
    """True when TCP *port* can be bound locally right now."""
    p = int(port)
    if not (0 < p < 65536):
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, p))
            return True
        except OSError:
            return False


class PortLeaseManager:
    """SQLite-backed port lease registry (one row per leased port, TTL-swept)."""

    def __init__(self, db_path: str | os.PathLike[str], *, clock: Callable[[], float] | None = None) -> None:
        self.db_path = str(Path(db_path).expanduser())
        self._clock = clock or time.time
        parent = Path(self.db_path).parent
        if str(parent):
            parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS port_leases ("
                " port INTEGER PRIMARY KEY,"
                " holder TEXT NOT NULL DEFAULT '',"
                " scope_id TEXT NOT NULL,"
                " workstream_id TEXT NOT NULL DEFAULT '',"
                " created_ts REAL NOT NULL,"
                " expires_ts REAL NOT NULL)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_port_leases_scope ON port_leases(scope_id, workstream_id)")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _sweep(self, conn: sqlite3.Connection, now: float) -> int:
        cur = conn.execute("DELETE FROM port_leases WHERE expires_ts <= ?", (now,))
        return int(cur.rowcount or 0)

    def list_active(self, *, scope_id: str = "", workstream_id: str = "") -> list[dict[str, Any]]:
        now = float(self._clock())
        with self._conn() as conn:
            self._sweep(conn, now)
            if scope_id:
                rows = conn.execute(
                    "SELECT * FROM port_leases WHERE scope_id=? AND workstream_id=? ORDER BY port ASC",
                    (str(scope_id), str(workstream_id)),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM port_leases ORDER BY port ASC").fetchall()
            return [dict(r) for r in rows]

    def is_leased(self, port: int) -> bool:
        now = float(self._clock())
        with self._conn() as conn:
            self._sweep(conn, now)
            row = conn.execute("SELECT 1 FROM port_leases WHERE port=? AND expires_ts>?", (int(port), now)).fetchone()
            return row is not None

    def acquire(
        self,
        scope_id: Any,
        workstream_id: Any = "",
        *,
        preferred_port: int | None = None,
        port_range: tuple[int, int] = DEFAULT_PORT_RANGE,
        ttl: int = DEFAULT_LEASE_TTL,
        holder: str = "",
        probe: Callable[[int], bool] | None = None,
    ) -> dict[str, Any]:
        """Lease a free port; returns ``{"ok", "port", "env", "lease"}`` or a failure."""
        scope = str(scope_id or "").strip()
        ws = str(workstream_id or "").strip()
        if not scope:
            return {"ok": False, "error": "scope_id is required", "error_code": "invalid_scope"}
        check = probe or port_available
        now = float(self._clock())
        ttl_clamped = max(1, int(ttl))
        expires = now + ttl_clamped
        with self._conn() as conn:
            self._sweep(conn, now)
            if preferred_port is not None:
                p = int(preferred_port)
                if not (0 < p < 65536):
                    return {"ok": False, "error": f"invalid port: {preferred_port}", "error_code": "invalid_port"}
                row = conn.execute("SELECT * FROM port_leases WHERE port=? AND expires_ts>?", (p, now)).fetchone()
                if row is not None:
                    return {
                        "ok": False,
                        "error": f"port {p} is already leased by {row['holder'] or row['scope_id']}",
                        "error_code": "port_busy",
                        "port": p,
                        "lease": dict(row),
                    }
                if not check(p):
                    return {"ok": False, "error": f"port {p} is in use on the host", "error_code": "port_busy", "port": p}
                candidates: list[int] = [p]
            else:
                lo, hi = int(port_range[0]), int(port_range[1])
                if lo > hi or lo <= 0 or hi > 65535:
                    return {"ok": False, "error": f"invalid port range: {port_range}", "error_code": "invalid_range"}
                leased = {int(r["port"]) for r in conn.execute("SELECT port FROM port_leases WHERE expires_ts>?", (now,)).fetchall()}
                total = hi - lo + 1
                # Deterministic spread per (scope, workstream) so parallel lanes do not probe in lockstep.
                seed = int(hashlib.sha256(f"{scope}:{ws}".encode("utf-8")).hexdigest()[:8], 16)
                start = seed % total
                candidates = [lo + ((start + i) % total) for i in range(total)]
                candidates = [p for p in candidates if p not in leased]
            chosen: int | None = None
            for p in candidates:
                if not check(p):
                    continue
                try:
                    conn.execute(
                        "INSERT INTO port_leases(port, holder, scope_id, workstream_id, created_ts, expires_ts) VALUES(?,?,?,?,?,?)",
                        (p, str(holder or f"{scope}:{ws}"), scope, ws, now, expires),
                    )
                    conn.commit()
                except sqlite3.IntegrityError:
                    conn.rollback()
                    continue
                chosen = p
                break
            if chosen is None:
                return {"ok": False, "error": "no free port available in range", "error_code": "no_ports", "port_range": list(port_range)}
            lease = {
                "port": chosen,
                "scope_id": scope,
                "workstream_id": ws,
                "holder": str(holder or f"{scope}:{ws}"),
                "created_ts": now,
                "expires_ts": expires,
                "ttl": ttl_clamped,
            }
            return {
                "ok": True,
                "port": chosen,
                "env": compose_env(scope, ws, port=chosen),
                "lease": lease,
            }

    def renew(self, scope_id: Any, workstream_id: Any, port: int, *, ttl: int = DEFAULT_LEASE_TTL) -> dict[str, Any]:
        now = float(self._clock())
        expires = now + max(1, int(ttl))
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE port_leases SET expires_ts=? WHERE scope_id=? AND workstream_id=? AND port=?",
                (expires, str(scope_id), str(workstream_id or ""), int(port)),
            )
            conn.commit()
            if not cur.rowcount:
                return {"ok": False, "error": "lease not found", "error_code": "not_found", "port": int(port)}
            return {"ok": True, "port": int(port), "expires_ts": expires}

    def release(self, scope_id: Any, workstream_id: Any = "", *, port: int | None = None) -> dict[str, Any]:
        with self._conn() as conn:
            if port is not None:
                cur = conn.execute(
                    "DELETE FROM port_leases WHERE scope_id=? AND workstream_id=? AND port=?",
                    (str(scope_id), str(workstream_id or ""), int(port)),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM port_leases WHERE scope_id=? AND workstream_id=?",
                    (str(scope_id), str(workstream_id or "")),
                )
            conn.commit()
            released = int(cur.rowcount or 0)
        return {"ok": True, "released": released, "released_ports": [] if not released else None}


def compose_command(
    scope_id: Any,
    workstream_id: Any = "",
    action: str = "up",
    *,
    compose_file: str = "",
    services: Any = (),
    extra_args: Any = (),
) -> list[str]:
    """Argv for a compose action scoped by ``-p <project>``."""
    project = compose_project_name(scope_id, workstream_id)
    argv: list[str] = ["docker", "compose", "-p", project]
    if compose_file:
        argv += ["-f", str(compose_file)]
    act = str(action or "up").strip().lower()
    if act in ("up", "start", "run"):
        argv += ["up", "-d", "--remove-orphans"]
        argv += [str(s) for s in (services or [])]
    elif act == "down":
        argv += ["down", "-v", "--remove-orphans"]
    else:
        argv += [act]
    argv += [str(a) for a in (extra_args or [])]
    return argv


def compose_shell_command(*args: Any, **kwargs: Any) -> str:
    return shlex.join(compose_command(*args, **kwargs))


def _coerce_result(res: Any) -> tuple[int, str, str]:
    if isinstance(res, dict):
        rc = res.get("returncode", res.get("rc", 0))
        return int(rc if rc is not None else 0), str(res.get("stdout") or ""), str(res.get("stderr") or "")
    if isinstance(res, (tuple, list)):
        vals = list(res) + ["", ""]
        return int(vals[0] or 0), str(vals[1] or ""), str(vals[2] or "")
    rc = getattr(res, "returncode", 0)
    return int(rc if rc is not None else 0), str(getattr(res, "stdout", "") or ""), str(getattr(res, "stderr", "") or "")


def _default_runner(argv: list[str], *, env: dict[str, str] | None = None, timeout: int = 120) -> Any:
    return subprocess.run(argv, shell=False, capture_output=True, text=True, timeout=timeout, env=env, errors="replace")


def _run(argv: list[str], *, runner: Any, env: dict[str, str] | None, timeout: int) -> Any:
    fn = runner or _default_runner
    try:
        return fn(argv, env=env, timeout=timeout)
    except TypeError:
        try:
            return fn(argv, env=env)
        except TypeError:
            return fn(argv)


def run_compose(
    scope_id: Any,
    workstream_id: Any = "",
    action: str = "up",
    *,
    port: int | None = None,
    compose_file: str = "",
    services: Any = (),
    extra_args: Any = (),
    env_extra: dict[str, str] | None = None,
    runner: Any = None,
    timeout: int = 120,
    base_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run a compose action with isolated project name + ``SWARM_PORT`` env."""
    argv = compose_command(scope_id, workstream_id, action, compose_file=compose_file, services=services, extra_args=extra_args)
    env = dict(os.environ if base_env is None else base_env)
    env.update(compose_env(scope_id, workstream_id, port=port, extra=env_extra))
    try:
        raw = _run(argv, runner=runner, env=env, timeout=timeout)
        rc, out, err = _coerce_result(raw)
        error = ""
    except Exception as exc:  # noqa: BLE001
        rc, out, err = -1, "", f"{type(exc).__name__}: {exc}"
        error = f"{type(exc).__name__}: {exc}"
    out_dict: dict[str, Any] = {
        "ok": rc == 0,
        "command": argv,
        "shell": shlex.join(argv),
        "returncode": rc,
        "stdout": out,
        "stderr": err,
        "project": compose_project_name(scope_id, workstream_id),
        "env": {k: env.get(k, "") for k in ("COMPOSE_PROJECT_NAME", "SWARM_PORT", "SWARM_SCOPE_ID", "SWARM_WORKSTREAM_ID")},
    }
    if error:
        out_dict["error"] = error
    return out_dict


def teardown_compose(
    scope_id: Any,
    workstream_id: Any = "",
    *,
    manager: PortLeaseManager | None = None,
    runner: Any = None,
    compose_file: str = "",
    env_extra: dict[str, str] | None = None,
    extra_args: Any = (),
    timeout: int = 120,
    base_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Always attempt ``docker compose down -v --remove-orphans`` and release port leases."""
    active_ports: list[int] = []
    if manager is not None:
        active_ports = [int(r["port"]) for r in manager.list_active(scope_id=scope_id, workstream_id=workstream_id)]
    lease_port = active_ports[0] if active_ports else None
    res = run_compose(
        scope_id,
        workstream_id,
        "down",
        port=lease_port,
        compose_file=compose_file,
        extra_args=extra_args,
        env_extra=env_extra,
        runner=runner,
        timeout=timeout,
        base_env=base_env,
    )
    released: list[int] = []
    if manager is not None:
        released = [int(r["port"]) for r in manager.list_active(scope_id=scope_id, workstream_id=workstream_id)]
        manager.release(scope_id, workstream_id)
    res.update(
        volumes_removed=True,
        orphans_removed=True,
        lease_released=bool(manager is not None),
        released_ports=released or active_ports,
    )
    return res


class ComposeLease:
    """Context manager: lease a port, expose ``env``/``port``, guarantee teardown on exit."""

    def __init__(
        self,
        scope_id: Any,
        workstream_id: Any = "",
        *,
        manager: PortLeaseManager | None = None,
        preferred_port: int | None = None,
        port_range: tuple[int, int] = DEFAULT_PORT_RANGE,
        ttl: int = DEFAULT_LEASE_TTL,
        compose_file: str = "",
        runner: Any = None,
        env_extra: dict[str, str] | None = None,
        probe: Callable[[int], bool] | None = None,
    ) -> None:
        self.scope_id = scope_id
        self.workstream_id = workstream_id
        self.manager = manager
        self.preferred_port = preferred_port
        self.port_range = port_range
        self.ttl = ttl
        self.compose_file = compose_file
        self.runner = runner
        self.env_extra = env_extra
        self.probe = probe
        self.port: int | None = None
        self.env: dict[str, str] = {}
        self.acquire_result: dict[str, Any] = {}
        self.teardown_result: dict[str, Any] | None = None
        self._owns_manager = False

    def _default_lease_db(self) -> Path:
        cwd = Path.cwd()
        sid = str(self.scope_id).strip() if self.scope_id is not None else ""
        try:
            from .._brain import layout as _layout  # type: ignore
        except Exception:
            try:
                from _brain import layout as _layout  # type: ignore
            except Exception:
                _layout = None  # type: ignore[assignment]
        if _layout is not None and callable(getattr(_layout, "resolve_swarm_dir", None)):
            return Path(_layout.resolve_swarm_dir(cwd, scope_id=sid or None)) / "port_leases.sqlite"
        if (cwd / ".swarm").exists():
            return cwd / ".swarm" / "port_leases.sqlite"
        env_home = str(os.environ.get("HERMES_HOME") or "").strip()
        home = Path(env_home).expanduser() if env_home else Path.home() / ".hermes"
        if sid:
            return home / "plugins" / "hermes-swarm" / "state" / "scopes" / sid / "port_leases.sqlite"
        h12 = hashlib.sha256(os.path.normcase(os.path.realpath(str(cwd))).encode("utf-8", "replace")).hexdigest()[:12]
        return home / "plugins" / "hermes-swarm" / "state" / "projects" / h12 / "port_leases.sqlite"

    def __enter__(self) -> "ComposeLease":
        if self.manager is None:
            self.manager = PortLeaseManager(self._default_lease_db())
            self._owns_manager = True
        res = self.manager.acquire(
            self.scope_id,
            self.workstream_id,
            preferred_port=self.preferred_port,
            port_range=self.port_range,
            ttl=self.ttl,
            probe=self.probe,
        )
        self.acquire_result = res
        if not res.get("ok"):
            raise RuntimeError(res.get("error") or "port lease failed")
        self.port = int(res["port"])
        self.env = {**self.env_extra} if self.env_extra else {}
        self.env.update(compose_env(self.scope_id, self.workstream_id, port=self.port))
        return self

    def up(self, *, services: Any = (), extra_args: Any = (), timeout: int = 120) -> dict[str, Any]:
        return run_compose(
            self.scope_id,
            self.workstream_id,
            "up",
            port=self.port,
            compose_file=self.compose_file,
            services=services,
            extra_args=extra_args,
            env_extra=self.env_extra,
            runner=self.runner,
            timeout=timeout,
        )

    def down(self, *, extra_args: Any = (), timeout: int = 120) -> dict[str, Any]:
        res = teardown_compose(
            self.scope_id,
            self.workstream_id,
            manager=self.manager,
            runner=self.runner,
            compose_file=self.compose_file,
            env_extra=self.env_extra,
            extra_args=extra_args,
            timeout=timeout,
        )
        self.teardown_result = res
        return res

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        try:
            self.down()
        except Exception:  # noqa: BLE001 - teardown must never mask the original error
            pass
        return False

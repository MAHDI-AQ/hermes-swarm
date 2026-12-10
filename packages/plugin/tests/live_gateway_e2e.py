"""Real live-gateway E2E harness (ephemeral uvicorn + plugin_api + board_state + SQLite + Playwright).

Boots a REAL ephemeral ``uvicorn`` FastAPI server on ``127.0.0.1:0`` (OS-assigned free port)
mounting ``packages/plugin/dashboard/plugin_api.py`` at ``/api/plugins/hermes-swarm`` against a
temporary isolated ``HERMES_HOME`` (``swarm.db`` / ``swarm_bus.db`` + ``state.db`` + real
``board_state.py`` + real ``EVENT_HUB`` + real ``LIVE_MEMBER_STREAM``).

Verifies:
1. Direct live HTTP + WS + SSE (always runs, even on headless CI boxes without Playwright):
   - WS ``ready -> hello`` on real ``hive_scope(open)``
   - WS ``patch`` on real ``hive_post`` + ``hive_submit``
   - WS ``lane_delta`` streaming from real ``LIVE_MEMBER_STREAM`` token/tool deltas
   - ``POST /say`` round-trip, ``GET /transcript``, ``GET /flamegraph``, ``GET /replay``,
     ``POST /fork``, ``GET /artifact``, ``GET /audit/verify``
   - Real SSE ``GET /events`` stream
2. Real headless Chromium Desktop E2E via ``node packages/desktop/tests/live_e2e.mjs BASE_URL SESSION_ID SCOPE_ID``:
   - Mounts the real compiled ``packages/desktop/plugin.js`` pointing ``ctx.rest`` and ``ctx.socket('/ws')``
     directly at the live uvicorn server with ZERO stubbed API responses
   - Launches Chromium with ``--mute-audio`` and guaranteed Windows process-tree cleanup
   - Skips cleanly on headless CI boxes where Playwright/Chromium is unavailable

Run with pytest:
    pytest packages/plugin/tests/live_gateway_e2e.py -v --tb=short -p no:cacheprovider

Run standalone:
    python packages/plugin/tests/live_gateway_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
import websockets
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

TESTS_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = TESTS_DIR.parent
PACKAGES_DIR = PLUGIN_DIR.parent
REPO_ROOT = PACKAGES_DIR.parent
DESKTOP_TESTS_DIR = PACKAGES_DIR / "desktop" / "tests"
LIVE_E2E_MJS = DESKTOP_TESTS_DIR / "live_e2e.mjs"

if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))


class _DummyCtx:
    """Minimal plugin registration host context for driving real hive_* tools in E2E tests."""

    def __init__(self, session_id: str, cwd: Path) -> None:
        self.session_id = session_id
        self.cwd = str(cwd)
        self.tools: dict[str, Any] = {}
        self.hooks: dict[str, list[Any]] = {}
        self.commands: dict[str, dict[str, Any]] = {}
        self.middlewares: dict[str, list[Any]] = {}

    def register_tool(self, *, name, description="", parameters=None, handler=None, schema=None, **_kw):
        self.tools[str(name)] = {
            "name": str(name),
            "description": description,
            "parameters": parameters,
            "schema": schema,
            "handler": handler,
        }

    def register_hook(self, event, fn):
        self.hooks.setdefault(str(event), []).append(fn)

    def register_command(self, name, handler, description="", args_usage="", **_kw):
        self.commands[str(name)] = {"handler": handler, "description": description, "args_usage": args_usage}

    def register_middleware(self, kind, fn, **_kw):
        self.middlewares.setdefault(str(kind), []).append(fn)

    def register_skill(self, *_a, **_kw):
        return None


def _call_tool(ctx: _DummyCtx, name: str, args: dict[str, Any], *, session_id: str) -> dict[str, Any]:
    entry = ctx.tools.get(name)
    if not entry:
        raise KeyError(f"Tool not registered: {name}")
    raw = entry["handler"](args, session_id=session_id)
    return json.loads(raw) if isinstance(raw, str) else raw


def _init_state_db(state_path: Path) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(state_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                model TEXT,
                tool_call_count INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0.0,
                input_tokens INTEGER DEFAULT 0,
                cache_read_tokens INTEGER DEFAULT 0,
                cache_write_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                reasoning_tokens INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS session_model_usage (
                session_id TEXT,
                model TEXT,
                input_tokens INTEGER DEFAULT 0,
                cache_read_tokens INTEGER DEFAULT 0,
                cache_write_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                reasoning_tokens INTEGER DEFAULT 0,
                api_call_count INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0.0,
                first_seen REAL,
                last_seen REAL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT,
                content TEXT,
                tool_call_id TEXT,
                tool_calls TEXT,
                tool_name TEXT,
                tool_call_labels TEXT,
                timestamp REAL,
                finish_reason TEXT,
                reasoning TEXT,
                reasoning_content TEXT,
                display_kind TEXT,
                display_metadata TEXT
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def _seed_coder_transcript(state_path: Path, coder_session: str, marker: str) -> None:
    now = time.time()
    conn = sqlite3.connect(str(state_path))
    try:
        conn.execute(
            "INSERT OR REPLACE INTO sessions(id, model, tool_call_count, estimated_cost_usd, input_tokens, cache_read_tokens, output_tokens) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (coder_session, "gemini-3-pro-high", 6, 0.14, 12000, 9600, 1800),
        )
        conn.execute(
            "INSERT INTO session_model_usage(session_id, model, input_tokens, cache_read_tokens, output_tokens, api_call_count, estimated_cost_usd, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (coder_session, "gemini-3-pro-high", 12000, 9600, 1800, 4, 0.14, now - 30.0, now),
        )
        conn.execute(
            "INSERT INTO messages(session_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
            (coder_session, "user", "Implement the solver patch and verify all tests pass.", now - 25.0),
        )
        conn.execute(
            "INSERT INTO messages(session_id, role, content, reasoning, tool_calls, tool_call_labels, timestamp, finish_reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                coder_session,
                "assistant",
                f"Checking live gateway transcript marker: {marker}",
                "Inspecting step dependencies and running verification commands.",
                json.dumps([{"id": "tc-seed-1", "name": "terminal", "arguments": json.dumps({"command": "pytest -q"})}]),
                json.dumps({"tc-seed-1": [{"name": "terminal", "emoji": "⚡", "text": "pytest -q", "preview": "passed"}]}),
                now - 15.0,
                "stop",
            ),
        )
        conn.execute(
            "INSERT INTO messages(session_id, role, tool_call_id, tool_name, content, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (coder_session, "tool", "tc-seed-1", "terminal", "12 passed in 0.42s", now - 14.0),
        )
        conn.commit()
    finally:
        conn.close()


def _detect_playwright_and_chromium(host_env: dict[str, str]) -> tuple[bool, str]:
    """Check whether Node + Playwright + esbuild + Chromium are available for browser E2E."""
    node_bin = shutil.which("node")
    if not node_bin:
        return False, "node executable not found on PATH"
    if not LIVE_E2E_MJS.is_file():
        return False, f"live_e2e.mjs missing at {LIVE_E2E_MJS}"

    local_nm = DESKTOP_TESTS_DIR / "node_modules"
    hermes_home = Path(
        host_env.get("HERMES_HOME")
        or (
            Path(host_env["LOCALAPPDATA"]) / "hermes"
            if os.name == "nt" and host_env.get("LOCALAPPDATA")
            else Path.home() / ".hermes"
        )
    )
    hermes_agent = hermes_home / "hermes-agent"
    app_nm = Path(host_env.get("HERMES_DESKTOP_NODE_MODULES") or (hermes_agent / "apps" / "desktop" / "node_modules"))
    pnpm_dir = hermes_agent / "node_modules" / ".pnpm"

    def _has_pkg(pkg: str, subpath: str) -> bool:
        for base in (local_nm, app_nm, pnpm_dir / "node_modules"):
            if (base / subpath).is_file():
                return True
        if pnpm_dir.is_dir():
            for child in pnpm_dir.iterdir():
                if child.name.startswith(f"{pkg}@") and (child / "node_modules" / subpath).is_file():
                    return True
        return False

    has_pw = _has_pkg("playwright", "playwright/index.mjs") or _has_pkg("playwright", "playwright/index.js")
    has_esbuild = _has_pkg("esbuild", "esbuild/lib/main.js")
    if not has_pw or not has_esbuild:
        return False, f"Playwright ({has_pw}) or esbuild ({has_esbuild}) unavailable"

    # Check Chromium binary
    ms_roots = [
        Path(host_env["LOCALAPPDATA"]) / "ms-playwright" if host_env.get("LOCALAPPDATA") else None,
        Path.home() / ".cache" / "ms-playwright",
    ]
    for root in ms_roots:
        if root is None or not root.is_dir():
            continue
        for d in sorted(root.iterdir(), reverse=True):
            if d.name.startswith("chromium-"):
                exe = d / ("chrome-win64/chrome.exe" if os.name == "nt" else "chrome-linux/chrome")
                if exe.is_file():
                    return True, str(exe)
            if d.name.startswith("chromium_headless_shell-"):
                exe = d / (
                    "chrome-headless-shell-win64/chrome-headless-shell.exe"
                    if os.name == "nt"
                    else "chrome-headless-shell-linux/chrome-headless-shell"
                )
                if exe.is_file():
                    return True, str(exe)
    for sys_chrome in (
        Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
        Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
        Path("/usr/bin/google-chrome"),
        Path("/usr/bin/chromium"),
    ):
        if sys_chrome.is_file():
            return True, str(sys_chrome)
    return False, "Chromium executable not found"


class _LiveGatewayServer:
    """Manages an isolated temp Hermes environment + real uvicorn server on 127.0.0.1:0."""

    def __init__(self, tmp_root: Path, session_id: str, scope_id: str) -> None:
        self.tmp_root = tmp_root
        self.session_id = session_id
        self.scope_id = scope_id
        self.coord_session = f"{session_id}_coord"
        self.coder_session = f"{session_id}_coder"
        self.host_env = dict(os.environ)

        self.hh_dir = tmp_root / "hermes"
        self.ws_dir = tmp_root / "workspace"
        self.hh_dir.mkdir(parents=True, exist_ok=True)
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.state_db = self.hh_dir / "state.db"
        _init_state_db(self.state_db)

        self._saved_env: dict[str, str | None] = {}
        self._saved_cwd: str = os.getcwd()
        self._sock: socket.socket | None = None
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

        self.base_url: str = ""
        self.api_base: str = ""
        self.ws_api_base: str = ""
        self.ctx: _DummyCtx | None = None
        self.room_meta: dict[str, Any] = {}

    def _set_env(self, key: str, val: str | None) -> None:
        if key not in self._saved_env:
            self._saved_env[key] = os.environ.get(key)
        if val is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = val

    def open_room(self, session_id: str | None = None, scope_id: str | None = None) -> dict[str, Any]:
        from plugin import bus
        from plugin.dashboard import plugin_api

        sid = (session_id or self.session_id).strip()
        sc = (scope_id or self.scope_id).strip()
        coord_s = f"{sid}_coord"
        coder_s = f"{sid}_coder"
        assert self.ctx is not None

        res = _call_tool(
            self.ctx,
            "hive_scope",
            {
                "action": "open",
                "scope_id": sc,
                "vision_anchor": "Live Gateway E2E Verification Swarm",
                "force": True,
            },
            session_id=sid,
        )
        if not res.get("ok"):
            return {"ok": False, "error": f"hive_scope(open) failed: {res}"}

        db_file = bus.db_path_for_owner(sid)
        conn = bus.connect(db_file)
        try:
            now = time.time()
            bus.roster_upsert(conn, sc, coord_s, role_name="coordinator", role_profile="coordinator", state="active")
            bus.roster_upsert(conn, sc, coder_s, role_name="coder", role_profile="coder", state="active")
            bus.lineage_register(coord_s, sid, sc, sc, base_db_path=db_file)
            bus.lineage_register(coder_s, sid, sc, sc, base_db_path=db_file)

            s1 = bus.step_create(
                conn,
                sc,
                "build-solver",
                role_profile="coder",
                work_packet={"goal": "Build live E2E solver", "workstream_id": "ws-core"},
            )
            s2 = bus.step_create(
                conn,
                sc,
                "verify-solver",
                role_profile="verifier",
                depends_on=[s1],
                work_packet={"goal": "Verify solver outputs", "workstream_id": "ws-core"},
            )
            conn.execute(
                "UPDATE steps SET child_session=?, status='running', started_ts=? WHERE scope_id=? AND step_id=?",
                (coder_s, now - 12.0, sc, s1),
            )
            conn.execute(
                "UPDATE steps SET started_ts=? WHERE scope_id=? AND step_id=?",
                (now - 4.0, sc, s2),
            )
            art_marker = "LIVE_E2E_ARTIFACT_DIFF_CONTENT_v23"
            art_res = bus.artifact_add(
                conn,
                sc,
                coder_s,
                "solver-live-patch.diff",
                "diff",
                f"--- a/src/solver.py\n+++ b/src/solver.py\n@@ -1,2 +1,3 @@\n+# {art_marker}\n+EPSILON = 1e-6\n",
                step_id=s1,
            )
            art_id = int(art_res["id"] if isinstance(art_res, dict) else art_res)
            bus.fact_put(conn, sc, "live.e2e.stack", "fastapi+uvicorn+sqlite", author_session=coord_s, author_name="coordinator")
            bus.audit_append(
                conn,
                sc,
                actor_session=sid,
                role="primary",
                event_type="scope.open",
                decision="allow",
                reason="Live gateway E2E room opened",
            )
            conn.commit()
        finally:
            bus.close_pooled(db_file)

        tx_marker = "LIVE_E2E_TRANSCRIPT_ITEM_OK"
        _seed_coder_transcript(self.state_db, coder_s, tx_marker)

        eh = plugin_api._board_state()._event_hub_module()
        if eh is not None and getattr(eh, "EVENT_HUB", None) is not None:
            eh.EVENT_HUB.publish(
                "scope.opened",
                root_swarm_id=sc,
                scope_id=sc,
                session_id=sid,
                payload={"scope_id": sc, "root_swarm_id": sc, "owner_session": sid},
            )

        meta = {
            "ok": True,
            "session_id": sid,
            "scope_id": sc,
            "coord_session": coord_s,
            "coder_session": coder_s,
            "step1_id": int(s1),
            "step2_id": int(s2),
            "artifact_id": int(art_id),
            "artifact_marker": art_marker,
            "transcript_marker": tx_marker,
        }
        self.room_meta[sc] = meta
        return meta

    def post_and_submit(self, session_id: str | None = None, scope_id: str | None = None) -> dict[str, Any]:
        from plugin import bus
        from plugin.dashboard import plugin_api

        sid = (session_id or self.session_id).strip()
        sc = (scope_id or self.scope_id).strip()
        meta = self.room_meta.get(sc) or {}
        coder_s = str(meta.get("coder_session") or f"{sid}_coder")
        step1_id = int(meta.get("step1_id") or 1)
        assert self.ctx is not None

        post_marker = "LIVE_E2E_HIVE_POST_UPDATE_OK"
        post_res = _call_tool(
            self.ctx,
            "hive_post",
            {
                "to": "coordinator",
                "kind": "info",
                "message": f"{post_marker} — solver step ready for review",
            },
            session_id=coder_s,
        )
        submit_res = _call_tool(
            self.ctx,
            "hive_submit",
            {
                "outcome": "done",
                "step_id": step1_id,
                "summary": "LIVE_E2E_HIVE_SUBMIT_DONE — solver patch completed",
                "evidence": ["pytest -q -> 12 passed"],
            },
            session_id=coder_s,
        )

        # Record a span.* sub-span event so /flamegraph exposes both step spans & child tool sub-spans
        db_file = bus.db_path_for_owner(sid)
        conn = bus.connect(db_file)
        try:
            bus.event_append(
                conn,
                sc,
                "span.tool",
                actor=coder_s,
                payload={"step_id": step1_id, "tool_name": "pytest", "duration_ms": 420, "tokens": 640},
            )
            conn.commit()
        finally:
            bus.close_pooled(db_file)

        eh = plugin_api._board_state()._event_hub_module()
        if eh is not None and getattr(eh, "EVENT_HUB", None) is not None:
            eh.EVENT_HUB.publish(
                "board.posted",
                root_swarm_id=sc,
                scope_id=sc,
                session_id=coder_s,
                payload={"scope_id": sc, "root_swarm_id": sc},
            )
        return {
            "ok": True,
            "post_marker": post_marker,
            "post_res": post_res,
            "submit_res": submit_res,
        }

    def stream_delta(
        self,
        session_id: str | None = None,
        scope_id: str | None = None,
        coder_session: str | None = None,
    ) -> dict[str, Any]:
        from plugin.dashboard import plugin_api

        sid = (session_id or self.session_id).strip()
        sc = (scope_id or self.scope_id).strip()
        meta = self.room_meta.get(sc) or {}
        coder_s = (coder_session or str(meta.get("coder_session") or f"{sid}_coder")).strip()

        thinking_marker = "LIVE_E2E_THINKING_DELTA_STREAM"
        draft_marker = "LIVE_E2E_ASSISTANT_TOKEN_DELTA"
        eh = plugin_api._board_state()._event_hub_module()
        if eh is None:
            return {"ok": False, "error": "event_hub unavailable"}

        eh.stream_set_thinking(
            coder_s,
            f"{thinking_marker}: verifying narrowphase convergence.",
            root_swarm_id=sc,
            scope_id=sc,
        )
        eh.stream_set_text(
            coder_s,
            f"{draft_marker}: streaming live over WebSocket lane_delta.",
            root_swarm_id=sc,
            scope_id=sc,
        )
        eh.stream_tool_start(
            coder_s,
            "tc-live-e2e-1",
            "terminal",
            label="Running live E2E verification",
            root_swarm_id=sc,
            scope_id=sc,
        )
        return {
            "ok": True,
            "coder_session": coder_s,
            "thinking_marker": thinking_marker,
            "draft_marker": draft_marker,
        }

    def start(self) -> None:
        import plugin as init
        from plugin import board_state, loop_driver, tools, watchdog
        from plugin.dashboard import plugin_api

        self._set_env("HERMES_HOME", str(self.hh_dir))
        self._set_env("HERMES_SWARM_DB_PATH", None)
        self._set_env("HERMES_SESSION_ID", self.session_id)
        self._set_env("HERMES_SESSION_KEY", None)
        self._set_env("HERMES_SWARM_VIEWER_TOKEN", None)
        self._set_env("HERMES_SWARM_VIEWER_SECRET", None)
        os.chdir(self.ws_dir)

        loop_driver.reset_runtime_for_start()
        board_state.clear_slice_cache()
        board_state.clear_audit_cache()
        eh = plugin_api._board_state()._event_hub_module()
        if eh is not None and getattr(eh, "LIVE_MEMBER_STREAM", None) is not None:
            eh.LIVE_MEMBER_STREAM.clear_session(self.coder_session)
            eh.LIVE_MEMBER_STREAM.clear_session(self.coord_session)

        self.ctx = _DummyCtx(self.session_id, self.ws_dir)
        init.register(self.ctx)
        tools.set_ctx(self.ctx)
        watchdog.set_plugin_ctx(self.ctx)

        app = FastAPI(title="hermes-swarm-live-e2e")
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        app.include_router(plugin_api.router, prefix="/api/plugins/hermes-swarm")

        @app.post("/__e2e/open_room")
        def _e2e_open_room(body: dict[str, Any] | None = None) -> dict[str, Any]:
            b = body or {}
            return self.open_room(b.get("session_id"), b.get("scope_id"))

        @app.post("/__e2e/post_and_submit")
        def _e2e_post_and_submit(body: dict[str, Any] | None = None) -> dict[str, Any]:
            b = body or {}
            return self.post_and_submit(b.get("session_id"), b.get("scope_id"))

        @app.post("/__e2e/stream_delta")
        def _e2e_stream_delta(body: dict[str, Any] | None = None) -> dict[str, Any]:
            b = body or {}
            return self.stream_delta(b.get("session_id"), b.get("scope_id"), b.get("coder_session"))

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        port = int(sock.getsockname()[1])
        self._sock = sock

        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
            ws="auto",
        )
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None  # type: ignore[assignment]
        self._server = server

        def _serve() -> None:
            server.run(sockets=[sock])

        t = threading.Thread(target=_serve, name="uvicorn-live-e2e", daemon=True)
        t.start()
        self._thread = t

        deadline = time.monotonic() + 10.0
        while not server.started:
            if not t.is_alive():
                raise RuntimeError("uvicorn live E2E server exited before starting")
            if time.monotonic() > deadline:
                raise TimeoutError("Timed out waiting for uvicorn live E2E server to start")
            time.sleep(0.02)

        self.base_url = f"http://127.0.0.1:{port}"
        self.api_base = f"{self.base_url}/api/plugins/hermes-swarm"
        self.ws_api_base = f"ws://127.0.0.1:{port}/api/plugins/hermes-swarm"

    def stop(self) -> None:
        from plugin import bus, watchdog

        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        try:
            watchdog.stop(timeout_s=2.0)
        except Exception:
            pass
        try:
            bus.close_pooled()
        except Exception:
            pass
        try:
            inv_lin = getattr(bus, "_invalidate_lineage_writer_locked", None)
            if callable(inv_lin):
                inv_lin()
        except Exception:
            pass
        try:
            os.chdir(self._saved_cwd)
        except OSError:
            pass
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@contextmanager
def live_gateway_server(tmp_root: Path, *, session_id: str, scope_id: str):
    srv = _LiveGatewayServer(tmp_root, session_id=session_id, scope_id=scope_id)
    srv.start()
    try:
        yield srv
    finally:
        srv.stop()


async def _recv_until(ws, predicate, *, timeout_s: float = 8.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    seen: list[str] = []
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise AssertionError(f"Timed out waiting for WS frame; seen types={seen}")
        raw = await asyncio.wait_for(ws.recv(), timeout=rem)
        msg = json.loads(raw)
        seen.append(str(msg.get("type")))
        if predicate(msg):
            return msg


async def _run_direct_http_ws_sse_checks(srv: _LiveGatewayServer) -> None:
    """Exercise real TCP HTTP, WebSocket, and SSE endpoints directly against live uvicorn."""
    sid = srv.session_id
    sc = srv.scope_id
    ws_url = f"{srv.ws_api_base}/ws?viewer={sid}&scope_id=all"

    async with websockets.connect(ws_url, open_timeout=8.0, close_timeout=3.0) as ws:
        # 1. Pre-room WS frame is real `ready` (ok: false)
        ready_frame = await _recv_until(ws, lambda m: m.get("type") == "ready")
        assert ready_frame.get("ok") is False, f"Expected pre-room ready(ok=False), got {ready_frame}"

        # 2. Real hive_scope(open) -> real WS `hello`
        open_res = srv.open_room(sid, sc)
        assert open_res.get("ok") is True, open_res
        hello_frame = await _recv_until(ws, lambda m: m.get("type") == "hello")
        assert hello_frame["state"]["ok"] is True
        assert hello_frame["state"]["root_swarm"]["id"] == sc
        assert len(hello_frame["state"]["members"]) >= 2

        # 3. Real hive_post + hive_submit -> real WS `patch`
        post_res = srv.post_and_submit(sid, sc)
        assert post_res.get("ok") is True
        patch_frame = await _recv_until(ws, lambda m: m.get("type") == "patch")
        assert patch_frame.get("changed_slices") or patch_frame.get("data")

        # 4. Subscribe to @coder lane + real LIVE_MEMBER_STREAM deltas -> real WS `lane_delta`
        coder_s = str(open_res["coder_session"])
        await ws.send(json.dumps({"type": "subscribe", "watched_session": coder_s}))
        _ = await _recv_until(ws, lambda m: m.get("type") == "lane_delta" and m.get("session_id") == coder_s)

        stream_res = srv.stream_delta(sid, sc, coder_s)
        assert stream_res.get("ok") is True
        delta_frame = await _recv_until(
            ws,
            lambda m: m.get("type") == "lane_delta"
            and isinstance(m.get("live_stream"), dict)
            and stream_res["thinking_marker"] in str(m["live_stream"].get("thinking_text") or "")
            and stream_res["draft_marker"] in str(m["live_stream"].get("assistant_draft") or ""),
        )
        assert delta_frame["live_stream"]["active_tools"], "Expected active_tools in live_stream lane_delta"

    # 5. Live HTTP endpoints against real SQLite + board_state
    with httpx.Client(timeout=10.0) as client:
        # GET /state
        st = client.get(f"{srv.api_base}/state", params={"viewer": sid, "scope_id": sc})
        assert st.status_code == 200 and st.json()["ok"] is True and st.json()["v"] == 3

        # POST /say round-trip
        say_marker = "DIRECT_LIVE_SAY_ROUNDTRIP_MSG"
        say_r = client.post(
            f"{srv.api_base}/say",
            json={"viewer": sid, "scope_id": sc, "to": coder_s, "kind": "steer", "body": say_marker, "wake": False},
        )
        assert say_r.status_code == 200 and say_r.json()["ok"] is True and int(say_r.json()["seq"]) > 0
        st2 = client.get(f"{srv.api_base}/state", params={"viewer": sid, "scope_id": sc}).json()
        assert any(say_marker in str(m.get("body") or "") for m in st2.get("messages") or [])

        # GET /transcript
        tx_r = client.get(
            f"{srv.api_base}/transcript",
            params={"viewer": sid, "member": coder_s, "scope_id": sc, "include_tools": "true"},
        )
        tx_data = tx_r.json()
        assert tx_r.status_code == 200 and tx_data["ok"] is True
        assert any(open_res["transcript_marker"] in str(it.get("content") or "") for it in tx_data["items"])

        # GET /flamegraph
        fg_r = client.get(f"{srv.api_base}/flamegraph", params={"viewer": sid, "scope_id": sc})
        fg_data = fg_r.json()
        assert fg_r.status_code == 200 and fg_data["ok"] is True
        assert any(sp.get("is_critical_path") for sp in fg_data["spans"])
        assert any(str(sp.get("kind") or "").startswith("span.") for sp in fg_data["spans"])

        # GET /replay
        rp_r = client.get(f"{srv.api_base}/replay", params={"viewer": sid, "scope_id": sc, "seq": 100})
        rp_data = rp_r.json()
        assert rp_r.status_code == 200 and rp_data["ok"] is True and len(rp_data.get("messages") or []) >= 1

        # POST /fork
        fk_r = client.post(
            f"{srv.api_base}/fork",
            json={"viewer": sid, "scope_id": sc, "at_seq": 1, "steer_note": "Direct Python E2E fork"},
        )
        fk_data = fk_r.json()
        forked_id = fk_data.get("forked_scope_id") or fk_data.get("scope_id") or ""
        assert fk_r.status_code == 200 and fk_data["ok"] is True and forked_id and forked_id != sc

        # GET /artifact
        art_r = client.get(f"{srv.api_base}/artifact", params={"viewer": sid, "swarm": sc, "id": open_res["artifact_id"]})
        art_data = art_r.json()
        assert art_r.status_code == 200 and art_data["ok"] is True, art_data
        assert open_res["artifact_marker"] in str(art_data.get("text") or "")

        # GET /audit/verify
        aud_r = client.get(f"{srv.api_base}/audit/verify", params={"viewer": sid, "swarm": sc, "scope_id": sc})
        aud_data = aud_r.json()
        assert aud_r.status_code == 200 and aud_data["ok"] is True, aud_data
        assert aud_data["verified"] is True and int(aud_data["entries"]) >= 1

        # 6. Real SSE /events stream
        got_retry = False
        got_state_event = False
        got_state_json = False
        with client.stream("GET", f"{srv.api_base}/events", params={"viewer": sid, "swarm": sc, "scope_id": sc}) as sse:
            assert sse.status_code == 200
            for raw_line in sse.iter_lines():
                line = raw_line.strip()
                if line.startswith("retry:"):
                    got_retry = True
                elif line == "event: state":
                    got_state_event = True
                elif line.startswith("data:") and got_state_event:
                    parsed = json.loads(line[5:].strip())
                    if isinstance(parsed, dict) and parsed.get("swarm_id") == sc or parsed.get("room") or "head_seq" in parsed or "watermark" in parsed:
                        got_state_json = True
                        break
        assert got_retry and got_state_event and got_state_json, (
            f"SSE /events check failed: retry={got_retry}, event={got_state_event}, json={got_state_json}"
        )


def test_live_gateway_e2e_http_ws_sse(tmp_path: Path) -> None:
    """Always-run live uvicorn HTTP + WS + SSE E2E verification (no browser required)."""
    with live_gateway_server(tmp_path, session_id="sess_live_http_pri", scope_id="sw-live-http") as srv:
        asyncio.run(_run_direct_http_ws_sse_checks(srv))


def test_live_gateway_e2e(tmp_path: Path) -> None:
    """Full live uvicorn + Playwright Chromium E2E mounting real packages/desktop/plugin.js."""
    host_env = dict(os.environ)
    pw_ok, pw_detail = _detect_playwright_and_chromium(host_env)
    if not pw_ok:
        pytest.skip(f"Playwright/Chromium unavailable on this host ({pw_detail}); HTTP+WS+SSE covered by test_live_gateway_e2e_http_ws_sse")

    session_id = "sess_live_browser_pri"
    scope_id = "sw-live-browser"
    with live_gateway_server(tmp_path, session_id=session_id, scope_id=scope_id) as srv:
        # Preserve original host HERMES_HOME / LOCALAPPDATA for Node so Playwright/Chromium resolve cleanly
        node_env = dict(srv.host_env)
        proc = subprocess.run(
            ["node", str(LIVE_E2E_MJS), srv.base_url, session_id, scope_id],
            cwd=str(REPO_ROOT),
            env=node_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        assert proc.returncode == 0, (
            f"live_e2e.mjs failed (exit={proc.returncode})\n"
            f"--- STDOUT ---\n{proc.stdout}\n"
            f"--- STDERR ---\n{proc.stderr}"
        )
        assert "ALL LIVE E2E CHECKS PASSED" in proc.stdout, proc.stdout


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="hsw-live-e2e-", ignore_cleanup_errors=True) as td:
        base = Path(td)
        print("[1/2] Running live uvicorn HTTP + WS + SSE verification...")
        test_live_gateway_e2e_http_ws_sse(base / "http_ws_sse")
        print("ok   Live uvicorn HTTP + WS + SSE checks passed")

        pw_ok, pw_detail = _detect_playwright_and_chromium(dict(os.environ))
        if not pw_ok:
            print(f"SKIP Playwright browser phase ({pw_detail})")
            return 0
        print(f"[2/2] Running live uvicorn + Playwright Chromium E2E ({pw_detail})...")
        test_live_gateway_e2e(base / "browser")
        print("ok   Live uvicorn + Playwright Chromium E2E passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

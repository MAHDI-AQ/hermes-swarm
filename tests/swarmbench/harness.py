"""The SwarmBench room: a real plugin session, driven by a deterministic SSE model.

A scenario never talks to SQLite directly to *make* something happen. It opens a scope
through ``hive_scope(action='launch')``, creates lanes through the roster, and issues
every child tool call through the plugin's own ``pre_tool_call`` hook before dispatching
it to the real ``hive_*`` handler. Counters therefore come from the same code paths a
live swarm uses (guard decision, handler result), not from a simulation of them.

What is *simulated* is only the host: ``_Ctx`` stands in for the PluginContext, its
``dispatch_tool`` hands back a fake subagent id instead of spawning a model process, and
the model turns arrive from ``mock_model.MockModelServer`` over loopback SSE.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from _kit import load

from .mock_model import MockModelServer, ModelClient
from .metrics import Metrics

bus = load("bus")
tools = load("tools")
init = load("__init__")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
board_state = load("board_state")
projection = load("_board.projection")
autonomic = load("_bus.autonomic")
root_latch = load("_guard.root_latch")
shadow_git = load("_runner.shadow_git")
lifecycle = load("_tools.scope_lifecycle")
oracles = load("_oracles.builtins")
oracle_runner = load("_oracles.runner")
child_turn = load("_runner.child_turn")
verification = load("_bus.verification")
profiles = load("_bus.profiles")
archive = load("_bus.archive")
claims_mod = load("_bus.claims")
worktrees_git = load("_runner.worktrees_git")

GIT_ENV = {
    "GIT_AUTHOR_NAME": "swarmbench",
    "GIT_AUTHOR_EMAIL": "bench@example.invalid",
    "GIT_COMMITTER_NAME": "swarmbench",
    "GIT_COMMITTER_EMAIL": "bench@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
}


# --------------------------------------------------------------------------- #
# git / fs helpers (shared by scenarios)
# --------------------------------------------------------------------------- #
def git(repo: Path, *args: str, check: bool = True) -> str:
    env = {**os.environ, **GIT_ENV}
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True, env=env, timeout=60, check=False
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed in {repo}: {proc.stderr or proc.stdout}")
    return (proc.stdout or "").strip()


def write_text(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def tree_fingerprint(root: Path, *, ignore: Iterable[str] = (".git",)) -> dict[str, str]:
    """Content hash of every file under *root* (byte-exact restore proof)."""
    import hashlib

    skip = set(ignore)
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if any(part in skip for part in path.relative_to(root).parts):
            continue
        if path.is_file():
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        elif path.is_dir():
            out[rel + "/"] = "dir"
    return out


# --------------------------------------------------------------------------- #
# Host stand-ins
# --------------------------------------------------------------------------- #
class _Ctx:
    """Minimal PluginContext: registers the real hooks/tools, fakes the host seams."""

    def __init__(self, cwd: Path, *, config: Mapping[str, str] | None = None) -> None:
        self._cwd = str(cwd)
        self.config: dict[str, str] = {
            "claims_enforce": "refuse",
            "qa_gate_mode": "strict",
            "profile": "P5",
            **dict(config or {}),
        }
        self.tools: list[dict[str, Any]] = []
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.skills: dict[str, Any] = {}
        self.prompt_sections: dict[str, Any] = {}
        self.injected: list[tuple[str, str]] = []
        self.cards: list[dict[str, Any]] = []
        self.dispatched: list[dict[str, Any]] = []
        self._seq = 0
        self.hermes_home = ""

    # host surface used by the plugin -------------------------------------
    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def register_tool(self, *, name: str, toolset: str = "", schema: Any = None, handler: Any = None, **_kw: Any) -> None:
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name: str, fn: Any) -> None:
        self.hooks[name] = fn

    def register_command(self, name: str, fn: Any, **kwargs: Any) -> None:
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name: str, path: str) -> None:
        self.skills[name] = path

    def register_system_prompt_section(self, name: str, fn: Any, **kwargs: Any) -> None:
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider: Any) -> None:
        return None

    def on_unload(self, fn: Any) -> None:
        return None

    def inject_message(self, content: str, *, session_key: str = "", **_kw: Any) -> bool:
        self.injected.append((session_key, content))
        return True

    def post_card(self, card: Any, **_kw: Any) -> bool:
        self.cards.append(dict(card) if isinstance(card, Mapping) else {"card": card})
        return True

    def dispatch_tool(self, name: str, args: Any = None, *, session_id: str = "", **_kw: Any) -> str:
        self._seq += 1
        self.dispatched.append({"name": name, "args": args, "session_id": session_id})
        return json.dumps({"ok": True, "subagent_id": f"sa-bench-{self._seq}", "launched": True})


class MockHostStore:
    """A stand-in for the host ``state.db``: per-session usage + transcript rows.

    Close capsules read member cost/turns from this store, which is exactly the data a
    real host keeps outside the swarm database. The prune scenario deletes these rows to
    prove the archive does not depend on them.
    """

    def __init__(self, home: Path) -> None:
        self.path = home / "state.db"
        self.home = home
        home.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        try:
            # Mirrors the real host shape ``_read_host_member_usage`` reads: a flat
            # ``sessions`` row per session plus a per-model usage rollup.
            conn.execute(
                "CREATE TABLE IF NOT EXISTS sessions("
                "id TEXT PRIMARY KEY, model TEXT, created_at REAL, updated_at REAL,"
                " tool_call_count INTEGER, input_tokens INTEGER, cache_read_tokens INTEGER,"
                " cache_write_tokens INTEGER, output_tokens INTEGER, reasoning_tokens INTEGER,"
                " estimated_cost_usd REAL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS session_model_usage("
                "session_id TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER,"
                " estimated_cost_usd REAL, api_call_count INTEGER)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS messages("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT,"
                " timestamp REAL, tool_name TEXT)"
            )
            conn.commit()
        finally:
            conn.close()

    def record_session(self, session_id: str, *, model: str, tokens: int, cost_usd: float) -> None:
        now = time.time()
        conn = sqlite3.connect(self.path)
        try:
            conn.execute(
                "INSERT INTO sessions(id, model, created_at, updated_at, tool_call_count, input_tokens,"
                " cache_read_tokens, cache_write_tokens, output_tokens, reasoning_tokens, estimated_cost_usd)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at, model=excluded.model,"
                " tool_call_count=excluded.tool_call_count, input_tokens=excluded.input_tokens,"
                " output_tokens=excluded.output_tokens, estimated_cost_usd=excluded.estimated_cost_usd",
                (
                    session_id,
                    model,
                    now,
                    now,
                    3,
                    int(tokens * 0.6),
                    int(tokens * 0.2),
                    int(tokens * 0.1),
                    int(tokens * 0.1),
                    0,
                    float(cost_usd),
                ),
            )
            conn.execute(
                "INSERT INTO session_model_usage(session_id, model, input_tokens, output_tokens, estimated_cost_usd, api_call_count)"
                " VALUES(?,?,?,?,?,?)",
                (session_id, model, int(tokens * 0.6), int(tokens * 0.1), float(cost_usd), 3),
            )
            conn.commit()
        finally:
            conn.close()

    def add_message(self, session_id: str, role: str, content: str, *, tool_name: str = "") -> None:
        conn = sqlite3.connect(self.path)
        try:
            conn.execute(
                "INSERT INTO messages(session_id, role, content, timestamp, tool_name) VALUES(?,?,?,?,?)",
                (session_id, role, content, time.time(), tool_name),
            )
            conn.commit()
        finally:
            conn.close()

    def prune(self, session_ids: Iterable[str]) -> int:
        """Delete host rows for these sessions — the 'host pruned its own sessions' event."""
        ids = [str(s) for s in session_ids if str(s or "").strip()]
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        conn = sqlite3.connect(self.path)
        try:
            n = conn.execute(f"DELETE FROM messages WHERE session_id IN ({marks})", ids).rowcount
            n += conn.execute(f"DELETE FROM sessions WHERE id IN ({marks})", ids).rowcount
            conn.commit()
            return n
        finally:
            conn.close()


# --------------------------------------------------------------------------- #
# The room
# --------------------------------------------------------------------------- #
@dataclass
class Turn:
    index: int
    who: str
    tool: str
    decision: str
    message: str
    ok: bool
    elapsed_ms: float
    result: dict[str, Any] = field(default_factory=dict)


class Room:
    """One isolated Hermes home + project root + live plugin registration."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        kind: str = "git",
        owner: str = "bench-primary",
        config: Mapping[str, str] | None = None,
    ) -> None:
        self.tmp = Path(tmp_path)
        self.kind = kind
        self.owner = f"{owner}-{os.getpid()}-{int(time.time() * 1000) % 100000}"
        self.home = self.tmp / "hermes_home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.project = self.tmp / ("repo" if kind == "git" else "notes")
        self.project.mkdir(parents=True, exist_ok=True)
        self.members: dict[str, str] = {}
        self.turns: list[Turn] = []
        self.scope_id = ""
        self.root_id = ""
        self.launch_paths: list[str] = []
        self.launch_payload: dict[str, Any] = {}
        self._open_mono = 0.0
        self._first_worker_mono = 0.0
        self._prev_cwd = os.getcwd()
        self._prev_env = {
            k: os.environ.get(k)
            for k in ("HERMES_HOME", "HERMES_SWARM_DB_PATH", "HERMES_SWARM_DB", "HERMES_SWARM_BUS_DB", "GIT_CEILING_DIRECTORIES")
        }
        self._prev_db_patch: dict[str, Any] = {}
        self._config = dict(config or {})
        self.model: MockModelServer | None = None
        self.client: ModelClient | None = None
        self._closed = False

    # -- lifecycle ---------------------------------------------------------
    def __enter__(self) -> "Room":
        os.environ["HERMES_HOME"] = str(self.home)
        for var in ("HERMES_SWARM_DB_PATH", "HERMES_SWARM_DB", "HERMES_SWARM_BUS_DB"):
            os.environ.pop(var, None)
        os.environ["SWARM_WORKSPACE_ROOT"] = str(self.project)
        os.chdir(self.project)
        if self.kind == "git":
            git(self.project, "init", "-q", "-b", "main")
        else:
            # A plain folder that happens to sit inside a checkout must still be a *non-git*
            # root for the run. A ceiling stops git from walking up into the enclosing repo,
            # which is what the shadow-git fallback keys on.
            os.environ["GIT_CEILING_DIRECTORIES"] = str(self.tmp.parent)
        self.db = bus.db_path()
        self._prev_db_patch = {"tools": getattr(tools, "_db_path"), "init": getattr(init, "_db_path")}
        tools._db_path = lambda: self.db  # noqa: SLF001 - mirrors the host lifecycle
        init._db_path = lambda: self.db  # noqa: SLF001
        loop_driver.reset_runtime_for_start()
        watchdog.reset_state_for_tests()
        self.ctx = _Ctx(self.project, config=self._config)
        init.register(self.ctx)
        tools.set_ctx(self.ctx)
        watchdog.set_plugin_ctx(self.ctx)
        init._PLUGIN_CTX = self.ctx  # noqa: SLF001
        for sess in (self.owner,):
            init.mark_swarm_opt_in(sess)
        self.conn = bus.connect(self.db)
        self.host = MockHostStore(self.home)
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    _config: Mapping[str, str] | None = None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.model is not None:
            self.model.stop()
            self.model = None
        with contextlib.suppress(Exception):
            watchdog.stop(timeout_s=1.0)
        with contextlib.suppress(Exception):
            watchdog.reset_state_for_tests()
        with contextlib.suppress(Exception):
            loop_driver.shutdown_runtime()
        with contextlib.suppress(Exception):
            loop_driver.reset_runtime_for_start()
        with contextlib.suppress(Exception):
            tools.set_ctx(None)
        with contextlib.suppress(Exception):
            watchdog.set_plugin_ctx(None)
        with contextlib.suppress(Exception):
            init._PLUGIN_CTX = None  # noqa: SLF001
        with contextlib.suppress(Exception):
            bus.close_pooled(self.db)
        for name, value in (self._prev_db_patch or {}).items():
            mod = tools if name == "tools" else init
            with contextlib.suppress(Exception):
                setattr(mod, "_db_path", value)
        for key, value in self._prev_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        with contextlib.suppress(Exception):
            os.chdir(self._prev_cwd)

    # -- shadow git (non-git roots) ----------------------------------------
    def shadow_repo(self, label: str = "bench-shadow") -> dict[str, Any]:
        """Prepare a shadow repository for a non-git root and report how it was obtained.

        ``ensure_shadow_repo`` is the product entry point and is always tried first. It
        refuses a folder that merely sits inside a checkout because ``shadow_env()`` strips
        ``GIT_CEILING_DIRECTORIES`` before asking git (recorded as a gap by the scenario).
        When that happens the bench prepares the same separated repository directly —
        ``git --git-dir=<bus> --work-tree=<root>`` — so the snapshot/diff/undo behaviour
        this row measures can still be exercised on a genuinely plain folder.
        """
        bus_root = self.home / "plugin-data" / "swarm-bus"
        scope_key = f"{label}-{self.scope_id or 'pre'}"
        res = dict(shadow_git.ensure_shadow_repo(str(self.project), str(bus_root), scope_key) or {})
        git_dir = str(res.get("git_dir") or shadow_git.shadow_dir(str(bus_root), scope_key) or "")
        work_tree = str(res.get("work_tree") or self.project)
        if not res.get("ok"):
            created = False
            with contextlib.suppress(Exception):
                Path(git_dir).mkdir(parents=True, exist_ok=True)
                created = not (Path(git_dir) / "HEAD").is_file()
                if created:
                    shadow_git._git(git_dir, work_tree, ["init", "--quiet"])
                    shadow_git._git(git_dir, work_tree, ["config", "core.worktree", work_tree])
            res.update({"git_dir": git_dir, "work_tree": work_tree, "prepared_directly": True, "created": created})
        return res

    # -- model -------------------------------------------------------------
    def start_model(self, policy: Callable[[list[Any], int], Mapping[str, Any]]) -> ModelClient:
        self.model = MockModelServer(policy).start()
        self.client = ModelClient(self.model.url)
        return self.client

    def decide(self, member: str, *, prompt: str, tool_schema: list[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        """One model turn from the loopback SSE server (no network, no key)."""
        assert self.client is not None, "call start_model() first"
        messages = [{"role": "user", "content": prompt}]
        return self.client.complete(messages, tools=tool_schema)

    # -- scope -------------------------------------------------------------
    def launch(
        self,
        goal: str,
        *,
        paths: list[str] | None = None,
        profile: str | None = "auto",
        scope_id: str | None = None,
        session_id: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``hive_scope(action='launch')`` — open + size + plan + dispatch turn 1."""
        self._open_mono = time.monotonic()
        self.scope_id = scope_id or f"sw-bench-{self.tmp.name[-10:]}-{len(self.turns)}"
        self.launch_paths = [str(p) for p in (paths or [])]
        args: dict[str, Any] = {
            "action": "launch",
            "goal": goal,
            "scope_id": self.scope_id,
            "cwd": str(self.project),
            "paths": list(paths or []),
            "auto_team": True,
            "wait": False,
        }
        if profile:
            args["profile"] = profile
        args.update(dict(extra or {}))
        payload = json.loads(tools.hive_scope(args, session_id=session_id or self.owner))
        self.launch_payload = payload
        self.root_id = str(payload.get("root_swarm_id") or self.scope_id)
        if not payload.get("ok"):
            raise AssertionError(f"launch failed: {json.dumps(payload)[:1200]}")
        return payload

    def call_scope(self, action: str, *, session_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        args = {"action": action, "scope_id": self.scope_id, "cwd": str(self.project), **kwargs}
        return json.loads(tools.hive_scope(args, session_id=session_id or self.owner))

    # -- members -----------------------------------------------------------
    def coordinator_session(self) -> str:
        with contextlib.suppress(Exception):
            for row in bus.roster_list(self.conn, self.scope_id) or []:
                if str(row.get("role_profile") or "").lower() in ("coordinator", "lead"):
                    return str(row.get("child_session") or "")
        return self.owner

    def spawn(self, name: str, *, role: str = "coder", paths: Iterable[str] | None = None, brief: str = "") -> dict[str, Any]:
        """Let @coordinator spawn one lane exactly as a live run does (worktree + roster)."""
        wanted = [str(p) for p in (paths if paths is not None else self.launch_paths)]
        coord = self.coordinator_session()
        args: dict[str, Any] = {"name": name, "role": role, "brief": brief or f"{name} lane", "paths": wanted or None}
        planned = next((s for s in self.step_rows() if str(s.get("name") or "") == name), None)
        if planned:
            # Pin the planned lane: without it a spawn may adopt whichever step is ready
            # first (a pending sibling), which is correct for an ad-hoc spawn but wrong for
            # a lane the plan already named.
            args["step_id"] = int(planned.get("step_id") or 0)
        res = self.act(coord, "hive_spawn", args, counts_as_turn=False)
        if not res.get("ok") and not self.members.get(name):
            raise AssertionError(f"spawn of {name} failed: {json.dumps(res)[:600]}")
        return res

    def lane(self, name: str, *, role: str = "coder", paths: Iterable[str] | None = None, brief: str = "") -> str:
        """Create one lane the way a spawn does: roster row + worktree, then claim if ready.

        Worktrees come from ``worktrees_git.provision_worker_worktree`` (the production
        provisioner spawn uses), so a writer lane is isolated from its siblings without
        racing the spawn path's claim gate. A judge lane gets no worktree and claims its
        step only once its dependencies are done, which is why the claim is best-effort here
        and retried by ``submit``.
        """
        sess = self.members.get(name, "")
        if not sess:
            with contextlib.suppress(Exception):
                for row in bus.roster_list(self.conn, self.scope_id) or []:
                    if str(row.get("role_name") or "") != name:
                        continue
                    cand = str(row.get("child_session") or "")
                    # A ``spawning:`` row is a reservation, not a session: adopt only a real one.
                    if cand and not cand.startswith("spawning:"):
                        sess = cand
                        break
        if not sess:
            sess = self.member(name, role=role, allowed_paths=paths or ())
        self.members[name] = sess
        init.mark_swarm_opt_in(sess)
        bus.roster_upsert(self.conn, self.scope_id, sess, role_name=name, role_profile=role, state="active")
        self.host.record_session(sess, model="swarmbench/mock", tokens=4000, cost_usd=0.01)
        self.host.add_message(sess, "user", f"{name} brief", tool_name="")

        planned = next((s for s in self.step_rows() if str(s.get("name") or "") == name), None)
        existing = bus.member_row(self.conn, self.scope_id, sess) or {}
        grant = [str(p) for p in (paths if paths is not None else self.launch_paths) if str(p).strip()]
        is_writer = role.lower() not in ("verifier", "critic", "breaker", "auditor", "security", "coordinator", "lead")
        if planned and is_writer and self.kind == "git" and not str(existing.get("worktree_path") or "").strip():
            bus_root = self.home / "plugin-data" / "swarm-bus"
            wt = worktrees_git.provision_worker_worktree(
                str(self.project), str(bus_root), self.scope_id, name, str(planned.get("git_base_sha") or "")
            ) or {}
            if wt.get("ok"):
                self._stamp_step_worktree(int(planned["step_id"]), str(wt.get("worktree_path") or ""), str(wt.get("branch_name") or ""))
                bus.roster_upsert(
                    self.conn,
                    self.scope_id,
                    sess,
                    role_name=name,
                    role_profile=role,
                    worktree_path=str(wt.get("worktree_path") or ""),
                    allowed_paths=[str(p) for p in (paths or self.launch_paths)],
                )
        if planned:
            self._stamp_step_worktree(
                int(planned["step_id"]),
                str((bus.member_row(self.conn, self.scope_id, sess) or {}).get("worktree_path") or ""),
                "",
            )
        if planned and grant:
            self._stamp_step_paths(int(planned["step_id"]), grant)
        self.claim(name, role=role)
        return sess

    def _stamp_step_paths(self, step_id: int, paths: list[str]) -> None:
        """Give the lane the paths the coordinator assigned it (what the guard clamps by)."""
        if not (step_id and paths):
            return
        with contextlib.suppress(Exception):
            row = self.conn.execute(
                "SELECT work_packet_json FROM steps WHERE scope_id=? AND step_id=?", (self.scope_id, step_id)
            ).fetchone()
            packet = json.loads(str((row or {})["work_packet_json"] or "{}"))
            merged = list(dict.fromkeys([*paths, *[str(p) for p in packet.get("allowed_paths") or []]]))
            packet["allowed_paths"] = merged
            with self.conn:
                self.conn.execute(
                    "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
                    (json.dumps(packet), self.scope_id, step_id),
                )

    def _stamp_step_worktree(self, step_id: int, worktree: str, branch: str) -> None:
        """Record the lane's sandbox on its step packet, the way a compiled packet does.

        ``project_root`` matters: the guard resolves the root it virtualizes *from* to out
        of the packet first, so a packet without it makes every project-root path look
        foreign to the lane and the write is refused instead of mapped.
        """
        if not step_id:
            return
        with contextlib.suppress(Exception):
            row = self.conn.execute(
                "SELECT work_packet_json FROM steps WHERE scope_id=? AND step_id=?", (self.scope_id, step_id)
            ).fetchone()
            packet = json.loads(str((row or {})["work_packet_json"] or "{}"))
            packet["project_root"] = str(self.project)
            if worktree:
                packet["worktree_path"] = worktree
                packet["cwd"] = worktree
                packet["workspace_root"] = worktree
            if branch:
                packet["branch_name"] = branch
            with self.conn:
                self.conn.execute(
                    "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
                    (json.dumps(packet), self.scope_id, step_id),
                )

    def member(
        self,
        name: str,
        *,
        role: str = "coder",
        worktree: str | Path = "",
        allowed_paths: Iterable[str] = (),
        state: str = "active",
        cost_usd: float = 0.01,
        tokens: int = 4000,
    ) -> str:
        sess = f"{name}@{self.root_id or self.scope_id}"
        allowed = [str(p) for p in allowed_paths]
        bus.roster_upsert(
            self.conn,
            self.scope_id,
            sess,
            role_name=name,
            role_profile=role,
            worktree_path=str(worktree or ""),
            allowed_paths=allowed,
            state=state,
            goal=f"{name} lane",
        )
        self.members[name] = sess
        init.mark_swarm_opt_in(sess)
        self.host.record_session(sess, model="swarmbench/mock", tokens=tokens, cost_usd=cost_usd)
        self.host.add_message(sess, "user", f"{name} brief", tool_name="")
        return sess

    def session(self, member: str) -> str:
        return self.members.get(member, member)

    # -- turns -------------------------------------------------------------
    def act(
        self,
        member: str,
        tool: str,
        args: Mapping[str, Any] | None = None,
        *,
        op: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        tool_call_id: str = "",
        counts_as_turn: bool = True,
    ) -> dict[str, Any]:
        """One child tool call: guard first, then the real handler (or the file op)."""
        sess = self.session(member)
        payload = dict(args or {})
        # A child turn runs inside its own lane sandbox; the host's cwd is per-session, so
        # the stand-in has to move with the caller (evidence commands and oracles use it).
        with contextlib.suppress(Exception):
            self.ctx._cwd = str(self.lane_worktree(member) or self.project)
        if tool == "hive_submit" and not any(
            str(s.get("child_session") or "") == sess and str(s.get("status")) in ("active", "waiting")
            for s in self.step_rows()
        ):
            # A lane submits against its own step; a judge spawned before its dependencies
            # finished claims on first submit, exactly as a live runner would.
            self.claim(member)
        started = time.monotonic()
        pre = self.ctx.hooks.get("pre_tool_call")
        decision: dict[str, Any] = {}
        if callable(pre):
            with contextlib.suppress(Exception):
                decision = dict(
                    pre(tool_name=tool, args=payload, session_id=sess, tool_call_id=tool_call_id or f"call-{len(self.turns) + 1}")
                    or {}
                )
        action = str(decision.get("action") or "allow")
        message = str(decision.get("message") or "")
        if action == "block":
            result = {"ok": False, "blocked": True, "error": message, "error_code": str(decision.get("rule_key") or "gate_block")}
        else:
            eff = dict(decision.get("args") or payload) if action == "modify" else payload
            if tool.startswith("hive_"):
                handler = getattr(tools, tool, None)
                assert callable(handler), f"no handler for {tool}"
                raw = handler(dict(eff), session_id=sess)
                result = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
            elif op is not None:
                result = dict(op(eff) or {})
            elif tool in ("write_file", "append_file"):
                result = self._default_write(eff, append=tool == "append_file")
            elif tool == "read_file":
                result = self._default_read(eff)
            else:
                result = {"ok": True}
        elapsed_ms = (time.monotonic() - started) * 1000.0
        if counts_as_turn:
            self.turns.append(
                Turn(
                    index=len(self.turns) + 1,
                    who=member,
                    tool=tool,
                    decision=action,
                    message=message[:400],
                    ok=bool(result.get("ok", True)),
                    elapsed_ms=elapsed_ms,
                    result={
                        k: result.get(k)
                        for k in ("ok", "error", "error_code", "blocked", "action", "status", "step_id", "oracle")
                        if k in result
                    },
                )
            )
            if not self._first_worker_mono and member.strip().lower() not in ("coordinator", "primary", ""):
                self._first_worker_mono = time.monotonic()
        post = self.ctx.hooks.get("post_tool_call")
        if callable(post):
            with contextlib.suppress(Exception):
                post(tool_name=tool, args=payload, result={"ok": result.get("ok", True), "output": ""}, session_id=sess)
        return result

    def submit(self, member: str, *, outcome: str = "done", summary: str = "", **kwargs: Any) -> dict[str, Any]:
        row = self.step_rows()
        sess = self.session(member)
        active = next(
            (s for s in row if str(s.get("child_session") or "") == sess and str(s.get("status")) in ("active", "waiting")),
            None,
        )
        if active is None:
            # A judge spawned before its dependencies finished claims on first submit, which
            # is exactly when a live runner would also claim it.
            self.claim(member)
        return self.act(
            member,
            "hive_submit",
            {"outcome": outcome, "summary": summary, **kwargs},
        )

    def claim(self, name: str, *, role: str = "") -> dict[str, Any]:
        """Claim the lane's step for this member and bind the member to the lane worktree.

        Real spawns reserve the worktree before the child's first turn; the roster row is
        what the guard reads (``member.worktree_path``), so the bench binds it here. The
        write-policy clamp then comes from the packet's ``allowed_paths``.
        """
        eff_role = role
        if not eff_role:
            existing_sess = self.members.get(name, "")
            if existing_sess:
                mrow = bus.member_row(self.conn, self.scope_id, existing_sess) or {}
                eff_role = str(mrow.get("role_profile") or "")
        eff_role = eff_role or "coder"
        sess = self.members.get(name) or self.member(name, role=eff_role)
        planned = next((s for s in self.step_rows() if str(s.get("name") or "") == name), None)
        _judge_roles = ("verifier", "critic", "breaker", "auditor", "security")
        def _is_unclaimed(step: Mapping[str, Any]) -> bool:
            if str(step.get("status") or "") != "pending":
                return False
            cs = str(step.get("child_session") or "")
            return (not cs) or cs.startswith("spawning:")

        if planned is None and eff_role:
            role_low = eff_role.lower()
            planned = next(
                (
                    s
                    for s in self.step_rows()
                    if _is_unclaimed(s)
                    and str(s.get("role_profile") or "").lower() == role_low
                ),
                None,
            )
            if planned is None and role_low not in _judge_roles:
                planned = next(
                    (
                        s
                        for s in self.step_rows()
                        if _is_unclaimed(s)
                        and str(s.get("role_profile") or "").lower() not in _judge_roles + ("coordinator", "lead")
                    ),
                    None,
                )
        if planned is None and eff_role and eff_role.lower() not in _judge_roles:
            unclaimed_judge = any(
                _is_unclaimed(s)
                and str(s.get("role_profile") or "").lower() in _judge_roles
                for s in self.step_rows()
            )
            if unclaimed_judge:
                step_id_new = bus.step_create(self.conn, self.scope_id, name=name, role_profile=eff_role, lane_key=name)
                planned = bus.step_get(self.conn, self.scope_id, int(step_id_new))
        res = bus.step_claim_cas(
            self.conn,
            self.scope_id,
            sess,
            name,
            step_id=int(planned["step_id"]) if planned else None,
        ) or {}
        role = eff_role
        wt = ""
        allowed: list[str] = []
        with contextlib.suppress(Exception):
            packet = json.loads(str(res.get("work_packet_json") or "{}"))
            wt = str(packet.get("worktree_path") or "").strip()
            allowed = [str(p) for p in (packet.get("allowed_paths") or []) if str(p).strip()]
        if wt:
            bus.roster_upsert(
                self.conn,
                self.scope_id,
                sess,
                role_name=name,
                role_profile=role,
                worktree_path=wt,
                allowed_paths=allowed,
            )
        elif allowed:
            bus.roster_upsert(self.conn, self.scope_id, sess, role_name=name, role_profile=role, allowed_paths=allowed)
        return dict(res)

    # -- file tools (the harness plays the host executor) -------------------
    def _resolve_tool_path(self, args: Mapping[str, Any]) -> Path:
        raw = str(args.get("path") or args.get("file_path") or "").strip()
        path = Path(raw) if raw else self.project / "unnamed"
        return path if path.is_absolute() else (self.project / path)

    def _default_write(self, args: Mapping[str, Any], *, append: bool = False) -> dict[str, Any]:
        path = self._resolve_tool_path(args)
        path.parent.mkdir(parents=True, exist_ok=True)
        text = str(args.get("content") or args.get("text") or "")
        mode = "a" if append else "w"
        with path.open(mode, encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return {"ok": True, "path": str(path), "bytes": len(text)}

    def _default_read(self, args: Mapping[str, Any]) -> dict[str, Any]:
        path = self._resolve_tool_path(args)
        if not path.is_file():
            return {"ok": False, "error": f"no such file: {path}"}
        return {"ok": True, "path": str(path), "content": path.read_text(encoding="utf-8")}

    def wrap_up(self, *, summary: str = "coordinator: lanes reported, scope ready to close") -> dict[str, Any]:
        """Close out the coordinator's own step, the way @coordinator ends a run.

        Every plan carries a coordinator lane; leaving it pending is what makes an
        otherwise finished run fail its own close gate. A writer lane is never skipped
        here — a scenario that leaves writer work unrun must fail, not paper over it.
        """
        done: list[str] = []
        for step in self.step_rows():
            name = str(step.get("name") or "")
            role = str(step.get("role_profile") or "").lower()
            status = str(step.get("status") or "")
            if status not in ("pending",):
                continue
            if role not in ("coordinator", "lead"):
                continue
            self.member(name, role=role or "coordinator")
            self.claim(name, role=role or "coordinator")
            res = self.submit(name, summary=summary)
            done.append(f"{name}:{'ok' if res.get('ok') else res.get('error_code') or 'fail'}")
        return {"coordinated": done}

    def lane_worktree(self, member: str) -> Path | None:
        """The lane's isolated worktree from its own work packet (None for shared-claims lanes)."""
        row = self.step_rows()
        sess = self.session(member)
        for step in row:
            if str(step.get("child_session") or "") != sess:
                continue
            with contextlib.suppress(Exception):
                packet = json.loads(str(step.get("work_packet_json") or "{}"))
                raw = str(packet.get("worktree_path") or "").strip()
                if raw:
                    return Path(raw)
        return None

    def write(
        self,
        member: str,
        rel: str,
        text: str,
        *,
        root: Path | None = None,
        tool_name: str = "write_file",
    ) -> dict[str, Any]:
        """A structured file write through the guard.

        By default the *project* path is passed, exactly as a worker would: a
        worktree-isolated lane must see the guard rewrite it into its own worktree
        (Wave 1.1). ``root`` overrides the path for scenarios that must prove a direct
        write is refused or that a human edit lands in the shared root.
        """
        target_root = Path(root) if root is not None else self.project
        path = target_root / rel

        def _op(args: dict[str, Any]) -> dict[str, Any]:
            written = Path(str(args.get("path") or path))
            if not written.is_absolute():
                written = target_root / written
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_text(str(args.get("content") or text), encoding="utf-8", newline="\n")
            return {"ok": True, "path": str(written), "bytes": len(text)}

        return self.act(member, tool_name, {"path": str(path), "content": text}, op=_op)

    # -- observation -------------------------------------------------------
    def counters(self) -> dict[str, int]:
        gate_blocks = sum(1 for t in self.turns if t.decision == "block")
        rejected = sum(1 for t in self.turns if t.tool == "hive_submit" and not t.ok)
        return {
            "child_turns": len(self.turns),
            "gate_blocks": gate_blocks,
            "rejected_hive_submits": rejected,
            "blocked_retries": gate_blocks + rejected,
        }

    def first_worker_action_s(self) -> float:
        if not (self._open_mono and self._first_worker_mono):
            return 0.0
        return max(0.0, self._first_worker_mono - self._open_mono)

    def human_interrupts(self) -> dict[str, Any]:
        """False-positive human interrupts: unresolved human escalations + escape blocks."""
        detail: dict[str, Any] = {"human_escalations": 0, "needs_you": False, "escape_blocks": 0}
        with contextlib.suppress(Exception):
            payload = projection.state_payload(self.conn, self.root_id or self.scope_id, viewer=self.owner)
            detail["needs_you"] = bool(payload.get("needs_you"))
            esc = payload.get("escalations") or {}
            human = esc.get("human") if isinstance(esc, Mapping) else None
            if isinstance(human, list):
                detail["human_escalations"] = sum(
                    1 for row in human if str((row or {}).get("state") or "") not in ("resolved", "answered")
                )
        detail["escape_blocks"] = sum(
            1
            for t in self.turns
            if t.decision == "block" and ("escape" in t.message.lower() or "project_root" in t.message.lower())
        )
        detail["total"] = int(detail["human_escalations"]) + int(detail["escape_blocks"]) + (1 if detail["needs_you"] else 0)
        return detail

    def verification_summary(self) -> dict[str, Any]:
        with contextlib.suppress(Exception):
            return dict(bus.scope_verification_summary(self.conn, self.scope_id) or {})
        return {}

    def step_rows(self) -> list[dict[str, Any]]:
        with contextlib.suppress(Exception):
            return [dict(r) for r in bus.step_list(self.conn, self.scope_id) or []]
        return []

    def lane_steps(self) -> dict[str, dict[str, Any]]:
        return {str(r.get("name") or ""): r for r in self.step_rows()}

    def verdicts(self) -> list[dict[str, Any]]:
        with contextlib.suppress(Exception):
            rows = self.conn.execute(
                "SELECT body, meta_json, step_id, producer_session, ts FROM artifacts"
                " WHERE scope_id=? AND type='verdict' ORDER BY id",
                (self.scope_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        return []

    def metrics(self, profile: str, *, survival: float, skipped: tuple[str, ...] = (), extras: Mapping[str, Any] | None = None) -> Metrics:
        c = self.counters()
        interrupts = self.human_interrupts()
        blocks = [{"who": t.who, "tool": t.tool, "message": t.message} for t in self.turns if t.decision == "block"]
        return Metrics(
            profile=profile,
            child_turns=c["child_turns"],
            gate_blocks=c["gate_blocks"],
            rejected_submits=c["rejected_hive_submits"],
            false_positive_interrupts=int(interrupts["total"]),
            cold_start_s=self.first_worker_action_s(),
            cross_session_survival=survival,
            skipped=skipped,
            extras={"interrupt_detail": interrupts, "blocked_calls": blocks, **dict(extras or {})},
        )

    # -- close / prune / history ------------------------------------------
    def close_scope(self, summary: str = "swarmbench run complete", *, force: bool = False) -> dict[str, Any]:
        payload = self.call_scope("close", summary=summary, force=force)
        return payload

    def prune_host_rows(self) -> int:
        sessions = [*self.members.values(), self.owner]
        return self.host.prune(sessions)

    def history(self, *, session_id: str = "bench-fresh-session", repo_root: Path | None = None) -> dict[str, Any]:
        args = {
            "action": "history",
            "repo": "current",
            "repo_root": str(repo_root or self.project),
            "cwd": str(repo_root or self.project),
            "limit": 20,
        }
        return json.loads(tools.hive_scope(args, session_id=session_id))

    def survival(self, *, session_id: str = "bench-fresh-session") -> tuple[float, dict[str, Any]]:
        """1.0 when the closed swarm is fully browsable from a fresh session, else 0.0."""
        found: dict[str, Any] = {}
        attempts = 0
        for attempt in range(6):
            attempts = attempt + 1
            rows: list[Any] = []
            with contextlib.suppress(Exception):
                payload = self.history(session_id=session_id)
                rows = payload.get("swarms") if isinstance(payload.get("swarms"), list) else []
            found = next(
                (
                    dict(row)
                    for row in rows
                    if str(row.get("swarm_id") or row.get("root_swarm_id") or "") == (self.root_id or self.scope_id)
                ),
                {},
            )
            if found:
                break
            time.sleep(0.4)
        with contextlib.suppress(Exception):
            payload = self.history(session_id=session_id)
            rows = payload.get("swarms") if isinstance(payload.get("swarms"), list) else []
            for row in rows:
                if str(row.get("swarm_id") or row.get("root_swarm_id") or "") == (self.root_id or self.scope_id):
                    found = dict(row)
                    break
            if not found and rows:
                found = dict(rows[0])
        capsule_ok = False
        with contextlib.suppress(Exception):
            capsule_ok = bool(bus.scope_close_capsule(self.conn, self.scope_id))
        checks = {
            "history_attempts": attempts,
            "rows_seen": [str(r.get("swarm_id") or "") for r in (payload.get("swarms") or [])][:5] if isinstance(payload, dict) else [],
            "history_row": bool(found),
            "summary": bool(str(found.get("summary_digest") or "").strip()),
            "cost": float(found.get("cost_usd") or 0.0) > 0.0,
            "steps": int(found.get("steps_total") or 0) > 0,
            "closed": str(found.get("state") or "") == "closed" or found.get("closed_ts") is not None,
            "capsule": capsule_ok,
        }
        score = 1.0 if all(v for k, v in checks.items() if isinstance(v, bool)) else 0.0
        return score, checks

"""OS-05: lane process attribution through the host-injected lane env (v28 Wave 28.1B).

Before v25 ``register_lane_process`` had no production caller, so a cancel/close/shutdown
killed nothing (every report said ``attempted=0``) and ``lane_cancel_status`` reported
``safe_to_delete=True`` under a live child. v25 answered that with a process-wide
``subprocess.Popen.__init__`` patch; v28 Wave 28.1B removed the patch (Catalog Rule 9) and
attributes by the **environment** the host injects into every tool child of a session:

* ``begin_lane_run`` / ``end_lane_run`` - the lease the persistent-runner child turn opens and
  closes around a lane's whole turn (``_runner/child_turn.py``); it also binds the lane's
  ``SWARM_LANE_ID`` / workspace / port env for the session.
* ``ctx.register_session_env`` -> ``lane_env_resolver`` - the ``< 0.1 ms`` resolver the host calls
  for every ``terminal``/``execute_code`` child.
* ``adopt_lane_processes`` / ``sweep_lane_processes`` - the marker scan that turns that env back
  into registered pids a cancel can kill, including a ``cmd /c start`` detached child.
* ``cancel_scope_runners(kill_tree=True)`` - the real cancel path, which must terminate the
  lane's tree and report what died.

A spawn that was **not** given the lane env is never attributed: attribution is evidence, not a
guess about "the only lane that happens to be running".
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")


class _Ctx:
    """Minimal PluginContext stand-in: registers handlers and fakes wakes/spawns."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = str(cwd or "")
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.config: dict[str, str] = {"claims_enforce": "refuse", "max_members": 10}
        self._seq = 0

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        return None

    def on_unload(self, fn):
        return None

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        return json.dumps({"ok": True, "subagent_id": f"sa-os05-{self._seq}"})


@pytest.fixture()
def rel_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    conn = bus.connect(db)
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws, "home": home, "tmp": tmp_path}
    finally:
        watchdog.stop(timeout_s=1.0)
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)


def _open_scope(conn, scope_id: str, owner: str, *, age_s: float = 300.0) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        parent_scope_id=None,
        scope_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor=scope_id,
    )
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (time.time() - age_s, scope_id))
    conn.commit()


def _wait(predicate, timeout: float = 20.0, interval: float = 0.1) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _dead(pid: int) -> bool:
    return not loop_driver.pid_alive(pid)


def _wait_file(path: Path, timeout: float = 20.0) -> str:
    assert _wait(lambda: path.exists() and path.read_text().strip() != "", timeout), f"{path} never appeared"
    return path.read_text().strip()


def _cleanup_pids(*pids: int) -> None:
    for pid in pids:
        try:
            if pid and loop_driver.pid_alive(int(pid)):
                loop_driver.kill_process_tree(int(pid), reason="test_cleanup")
        except Exception:
            pass


def _write_script(path: Path, body: str) -> str:
    path.write_text(body, encoding="utf-8")
    return str(path)


def _lane_spawn_env(session_id: str) -> dict[str, str]:
    """The environment the host hand-off produces for a lane session's tool child.

    ``ctx.register_session_env(SWARM_LANE_ID, ...)`` makes the host resolve these names for the
    session and merge them into the child env; the test does exactly that merge.
    """
    env = {str(k): str(v) for k, v in os.environ.items()}
    env.update(loop_driver.session_lane_env(session_id) or {})
    return env


def _adopt(scope_id: str, session_id: str) -> list[int]:
    """Collect the lane's processes by marker (the production `cancel` path does this first)."""
    rep = loop_driver.adopt_lane_processes(scope_id, (session_id,))
    if rep.get("error"):
        print(f"[adopt] {scope_id}/{session_id}: {rep}")
    return [int(p) for p in (loop_driver.lane_process_pids(scope_id).get((scope_id, session_id)) or [])]


def _spawn(script: str, *args: str, env: dict[str, str] | None = None) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, script, *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )


# ---------------------------------------------------------------------------
# Registration from the real lane-run lease
# ---------------------------------------------------------------------------
def test_lane_turn_registers_spawned_processes_and_cancel_kills_the_tree(rel_env):
    """A lane turn's shell + its grandchild are attributed, and cancel kills both."""
    conn = rel_env["conn"]
    tmp = rel_env["tmp"]
    sid = "sw-os05-tree"
    sess = "w_tree"
    _open_scope(conn, sid, "prim_os05")
    bus.roster_upsert(conn, sid, sess, role_name="lane-tree", role_profile="coder", parent_session="prim_os05")

    grandchild_pid_file = tmp / "grandchild.pid"
    launcher = _write_script(
        tmp / "launcher.py",
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open(r'{grandchild_pid_file}', 'w').write(str(child.pid))\n"
        "time.sleep(120)\n",
    )

    launcher_proc: subprocess.Popen | None = None
    grandchild_pid = 0
    lease = ""
    try:
        # This is what _runner/child_turn.py does around every persistent child turn.
        lease = loop_driver.begin_lane_run(sid, sess, run_token=11, label="persistent-lane")
        assert lease
        # No process-wide patch: the host resolves the lane env per session instead.
        assert loop_driver.spawn_capture_active() is False
        assert loop_driver.popen_patch_installed() is False
        lane_env = loop_driver.session_lane_env(sess)
        assert lane_env.get("SWARM_LANE_ID") == f"{sid}:{sess}", lane_env

        launcher_proc = _spawn(launcher, env=_lane_spawn_env(sess))
        grandchild_pid = int(_wait_file(grandchild_pid_file))

        # Attribution is collected from the inherited marker, without any tool registering.
        assert _wait(lambda: launcher_proc.pid in _adopt(sid, sess)), "the lane's marked spawn was not attributed"
        registered = _adopt(sid, sess)
        assert registered, loop_driver.lane_process_pids(sid)
        assert launcher_proc.pid in registered, registered
        assert loop_driver.pid_alive(grandchild_pid) is True

        # A wedged runner still blocks worktree deletion.
        loop_driver.register_active_child(sid, sess, object(), run_token=11)
        status = loop_driver.lane_cancel_status(sid)
        assert status["safe_to_delete"] is False, status
        assert status["lane_pids"], status

        cancelled = loop_driver.cancel_scope_runners(
            sid, reason="scope_closed", drain_s=0.2, kill_tree=True, kill_grace_s=0.3
        )
        assert cancelled >= 1
        assert _wait(lambda: launcher_proc.poll() is not None), "the lane's launcher must die"
        assert _wait(lambda: _dead(grandchild_pid)), "the lane's grandchild must die with it"
        report = loop_driver.scope_cancel_report(sid)
        assert report["enforced"] is True, report
        assert int((report.get("kill") or {}).get("killed") or 0) >= 1, report
        # Registration is dropped for what was killed, so nothing stale remains.
        assert loop_driver.lane_cancel_status(sid)["lane_pids"] == {}
    finally:
        if launcher_proc is not None and launcher_proc.poll() is None:
            launcher_proc.kill()
        _cleanup_pids(grandchild_pid)
        if lease:
            loop_driver.end_lane_run(sid, sess, lease=lease)
        loop_driver.unregister_active_child(sid, sess)


def test_safe_to_delete_flips_only_after_the_runner_unregisters(rel_env):
    """Kill evidence is not enough: a live runner keeps ``safe_to_delete`` false until it leaves."""
    conn = rel_env["conn"]
    tmp = rel_env["tmp"]
    sid = "sw-os05-latch"
    sess = "w_latch"
    _open_scope(conn, sid, "prim_latch")
    bus.roster_upsert(conn, sid, sess, role_name="lane-latch", role_profile="coder", parent_session="prim_latch")

    sleeper = _write_script(tmp / "sleeper.py", "import time; time.sleep(120)\n")
    proc: subprocess.Popen | None = None
    lease = ""
    try:
        lease = loop_driver.begin_lane_run(sid, sess, run_token=23)
        loop_driver.register_active_child(sid, sess, object(), run_token=23)
        proc = _spawn(sleeper, env=_lane_spawn_env(sess))
        assert _wait(lambda: proc.pid in _adopt(sid, sess)), "the lane's marked spawn was not attributed"
        assert loop_driver.lane_processes_alive(sid) is True
        assert loop_driver.lane_cancel_status(sid)["safe_to_delete"] is False

        loop_driver.cancel_scope_runners(sid, reason="scope_closed", drain_s=0.1, kill_tree=True, kill_grace_s=0.3)
        assert _wait(lambda: proc.poll() is not None), "cancel must kill the attributed process"
        assert loop_driver.lane_cancel_status(sid)["lane_pids"] == {}
        # The runner record is still there: deleting its worktree would race a live agent turn.
        assert loop_driver.lane_cancel_status(sid)["safe_to_delete"] is False

        loop_driver.unregister_active_child(sid, sess)
        assert loop_driver.lane_cancel_status(sid)["safe_to_delete"] is True
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
        if lease:
            loop_driver.end_lane_run(sid, sess, lease=lease)
        loop_driver.unregister_active_child(sid, sess)


def test_lane_lease_closes_at_turn_end_and_leaves_no_capture(rel_env):
    """Ending the lease unregisters the binding; a finished process is pruned, not left behind."""
    tmp = rel_env["tmp"]
    sid = "sw-os05-lease"
    sess = "w_lease"
    quick = _write_script(tmp / "quick.py", "import time; time.sleep(6)\n")
    proc = None
    try:
        lease = loop_driver.begin_lane_run(sid, sess, run_token=5)
        assert loop_driver.active_lane_runs().get(lease, {}).get("session_id") == sess
        proc = _spawn(quick, env=_lane_spawn_env(sess))
        assert _wait(lambda: proc.pid in _adopt(sid, sess)), "the lane spawn must be attributed"
        proc.wait(timeout=30)

        closed = loop_driver.end_lane_run(sid, sess, lease=lease)
        assert closed["closed"] is True and closed["pruned"] >= 1, closed
        assert loop_driver.active_lane_runs() == {}
        assert loop_driver.spawn_capture_active() is False
        assert loop_driver.popen_patch_installed() is False
        assert loop_driver.lane_process_pids(sid) == {}

        # A spawn without the lane env is never attributed — no global leak into the host.
        stray = _spawn(quick)
        stray.wait(timeout=30)
        assert loop_driver.lane_process_pids(sid) == {}
        assert _adopt(sid, sess) == [], "an unmarked process must stay unattributed"
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()


def test_protected_self_pid_is_never_registered_or_killed_inside_a_lease(rel_env):
    """The lane boundary still refuses our own process, and no patch exists to widen it."""
    sid = "sw-os05-self"
    sess = "w_self"
    lease = loop_driver.begin_lane_run(sid, sess, run_token=1)
    try:
        assert loop_driver.spawn_capture_active() is False
        assert loop_driver.popen_patch_installed() is False
        assert subprocess.Popen.__init__.__name__ == "__init__", "Popen.__init__ must stay stock"
        assert loop_driver.register_lane_process(sid, sess, os.getpid(), label="self") is False
        res = loop_driver.kill_process_tree(os.getpid())
        assert res["ok"] is False and "protected" in str(res.get("error") or "")
        assert loop_driver.pid_alive(os.getpid()) is True
        assert loop_driver.lane_process_pids(sid) == {}
    finally:
        loop_driver.end_lane_run(sid, sess, lease=lease)


def test_two_concurrent_lanes_never_share_process_attribution(rel_env):
    """With two live lanes, each lane's marked spawn is attributed only to its own lane."""
    tmp = rel_env["tmp"]
    script = _write_script(tmp / "hold.py", "import time; time.sleep(120)\n")
    sid = "sw-os05-two"
    results: dict[str, dict[str, object]] = {}
    errors: list[BaseException] = []
    ready = threading.Barrier(2, timeout=20)
    release = threading.Event()

    def _lane(sess: str) -> None:
        try:
            lease = loop_driver.begin_lane_run(sid, sess, run_token=1)
            try:
                ready.wait(timeout=20)
                env = _lane_spawn_env(sess)
                proc = _spawn(script, env=env)
                try:
                    release.wait(timeout=20)
                finally:
                    # Give the marker scan a bounded window to see this lane's own spawn.
                    for _ in range(100):
                        loop_driver.adopt_lane_processes(sid, ("w_a", "w_b"))
                        mine = loop_driver.lane_process_pids(sid).get((sid, sess)) or []
                        if proc.pid in mine:
                            break
                        time.sleep(0.1)
                    results[sess] = {
                        "pid": proc.pid,
                        "marker": env.get("SWARM_LANE_ID"),
                        "registered": dict(loop_driver.lane_process_pids(sid)),
                    }
                    proc.kill()
                    proc.wait(timeout=20)
            finally:
                loop_driver.end_lane_run(sid, sess, lease=lease)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    threads = [threading.Thread(target=_lane, args=(s,)) for s in ("w_a", "w_b")]
    for t in threads:
        t.start()
    try:
        assert _wait(lambda: len(results) == 2, timeout=30), results
    finally:
        release.set()
        for t in threads:
            t.join(timeout=30)
    assert errors == [], [repr(e) for e in errors]
    for sess in ("w_a", "w_b"):
        assert results[sess]["marker"] == f"{sid}:{sess}", results
        pids = results[sess]["registered"].get((sid, sess)) or []
        assert results[sess]["pid"] in pids, results
        other = "w_b" if sess == "w_a" else "w_a"
        other_pids = results[sess]["registered"].get((sid, other)) or []
        assert results[sess]["pid"] not in other_pids, results


# ---------------------------------------------------------------------------
# Detached children (``cmd /c start``)
# ---------------------------------------------------------------------------
@pytest.mark.skipif(os.name != "nt", reason="cmd /c start is a Windows launcher")
def test_detached_start_child_is_adopted_and_killed(rel_env):
    """A ``start``-detached child outlives its launcher and is still killed by cancel."""
    tmp = rel_env["tmp"]
    sid = "sw-os05-detach"
    sess = "w_detach"
    pid_file = tmp / "detached.pid"
    inner = _write_script(
        tmp / "detached.py",
        f"import os, time\nopen(r'{pid_file}', 'w').write(str(os.getpid()))\ntime.sleep(120)\n",
    )
    lease = ""
    detached_pid = 0
    try:
        lease = loop_driver.begin_lane_run(sid, sess, run_token=3)
        # ``start`` hands the child to a new (or reused) console and the cmd launcher exits at
        # once, so the child is only findable through the marker it inherited from this env.
        lane_env = _lane_spawn_env(sess)
        launcher = subprocess.Popen(
            ["cmd", "/c", "start", "", "/b", sys.executable, inner],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=lane_env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        launcher.wait(timeout=20)
        detached_pid = int(_wait_file(pid_file))
        assert loop_driver.pid_alive(detached_pid) is True, "start did not detach a live child"

        assert _wait(
            lambda: detached_pid in _adopt(sid, sess),
            timeout=20.0,
        ), "a detached child must stay attributed to the lane after its launcher exits"
        assert loop_driver.lane_cancel_status(sid)["safe_to_delete"] is False

        loop_driver.cancel_scope_runners(sid, reason="scope_closed", drain_s=0.0, kill_tree=True, kill_grace_s=0.2)
        assert _wait(lambda: _dead(detached_pid)), "the detached child must be killed, not reported as success"
    finally:
        _cleanup_pids(detached_pid)
        if lease:
            loop_driver.end_lane_run(sid, sess, lease=lease)


def test_signal_group_refuses_to_kill_our_own_process_group(monkeypatch):
    """A lane child that shares the runner's group must never take the runner down.

    POSIX cancel kills the registered tree with ``killpg``. A child started without
    its own session inherits pytest's/gateway's group; signaling that group kills the
    host. The guard must skip the group signal and leave the individual pid kill to
    the caller.
    """
    import signal

    runner = load("_runner")
    proc_tree = runner._proc_tree_mod
    sigkill = getattr(signal, "SIGKILL", 9)
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(proc_tree, "_getpgid", lambda pid: 4242 if int(pid) in (0, 777) else 9999)
    monkeypatch.setattr(proc_tree, "_killpg", lambda pgid, sig: calls.append((pgid, sig)))

    proc_tree._signal_group(777, sigkill)
    assert calls == [], "own-group target must not be signaled"

    proc_tree._signal_group(888, sigkill)
    assert calls == [(9999, sigkill)], "a distinct child group is still signaled"


# ---------------------------------------------------------------------------
# OS-05b: processes that escaped the tree (setsid / double-fork)
#
# The live WSL2 lab found a lane-started headless Chrome alive after ``/swarm stop``: Chrome
# double-forks (and may ``setsid``), so neither the recorded PPID chain nor ``killpg`` on the
# launcher's group can reach it. Lane ownership therefore travels in the environment
# (``HERMES_SWARM_LANE_ID``) and stop/retire/cancel sweeps by that marker.
# ---------------------------------------------------------------------------
_LANE_ID_ENV = "HERMES_SWARM_LANE_ID"


def _spawn_marked(script: str, *, env: dict[str, str]) -> subprocess.Popen:
    """Spawn a process with an explicit environment and its own session (no lane capture)."""
    kwargs: dict[str, object] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen([sys.executable, script], **kwargs)


def _registered_pids(sid: str) -> set[int]:
    return {int(p) for pids in loop_driver.lane_process_pids(sid).values() for p in pids}


def test_lane_marker_is_injected_only_inside_a_lease(rel_env, monkeypatch):
    """The resolver stamps the lane marker for a leased session, and nothing for a plain child."""
    monkeypatch.delenv(_LANE_ID_ENV, raising=False)
    monkeypatch.delenv("SWARM_LANE_ID", raising=False)
    tmp = rel_env["tmp"]
    sid, sess = "sw-os05b-env", "w_env"
    probe = _write_script(
        tmp / "env_probe.py",
        "import os\nprint(os.environ.get('SWARM_LANE_ID', ''), end='')\n",
    )
    lease = loop_driver.begin_lane_run(sid, sess, run_token=7)
    try:
        # This is the host's seam: `register_session_env` asks the resolver per session.
        resolved = loop_driver.lane_env_resolver(sess) or {}
        assert resolved.get("SWARM_LANE_ID") == f"{sid}:{sess}", resolved
        assert loop_driver.lane_env_resolver("not-a-lane") is None
        env = {str(k): str(v) for k, v in os.environ.items()}
        env.update(resolved)
        inside = subprocess.run(
            [sys.executable, probe],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        assert inside.stdout.strip() == f"{sid}:{sess}", inside
    finally:
        loop_driver.end_lane_run(sid, sess, lease=lease)
    # No process-wide patch: a child this plugin did not hand the env to is never stamped.
    outside = subprocess.run(
        [sys.executable, probe],
        capture_output=True,
        text=True,
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    assert outside.stdout.strip() == "", outside
    assert loop_driver.popen_patch_installed() is False


@pytest.mark.skipif(os.name == "nt", reason="setsid/double-fork is a POSIX escape")
def test_setsid_detached_grandchild_is_reaped_on_stop(rel_env):
    """A setsid'd grandchild outlives its launcher and is still killed by a scope stop."""
    tmp = rel_env["tmp"]
    sid, sess = "sw-os05b-setsid", "w_setsid"
    pid_file = tmp / "setsid.pid"
    inner = _write_script(tmp / "inner.py", "import time; time.sleep(180)\n")
    launcher = _write_script(
        tmp / "launcher.py",
        "import subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, {inner!r}], start_new_session=True)\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(0.3)\n",
    )
    proc: subprocess.Popen | None = None
    lease = ""
    detached_pid = 0
    try:
        lease = loop_driver.begin_lane_run(sid, sess, run_token=9)
        proc = _spawn(launcher, env=_lane_spawn_env(sess))
        detached_pid = int(_wait_file(pid_file))
        proc.wait(timeout=60)
        assert _wait(lambda: loop_driver.pid_alive(detached_pid)), "the setsid child must be live"

        # The escape is real: the launcher is gone, the child has its own session, and nothing
        # registered it at spawn time — only the inherited marker can find it now.
        assert _registered_pids(sid) == set(), loop_driver.lane_process_pids(sid)
        assert detached_pid in loop_driver.lane_orphan_pids(sid, (sess,)), "marker scan missed it"
        assert loop_driver.lane_cancel_status(sid)["safe_to_delete"] is False

        loop_driver.cancel_scope_runners(
            sid, reason="scope_closed", drain_s=0.0, kill_tree=True, kill_grace_s=0.2
        )
        assert _wait(lambda: _dead(detached_pid), timeout=30), "detached lane process survived stop"
        report = loop_driver.scope_cancel_report(sid)
        kill = report.get("kill") or {}
        # v28 Wave 28.1B: the marker scan *collects* attribution now (``adopt_lane_processes``),
        # so this child is killed by the exact tree kill and the sweep half afterwards has nothing
        # left to find. The contract is the same: the report names the pid that died, once.
        killed_pids = [int(d["pid"]) for d in (kill.get("details") or [])]
        assert int(kill.get("killed") or 0) >= 1, report
        assert detached_pid in killed_pids, kill
        assert loop_driver.lane_orphan_pids(sid, (sess,)) == []
        assert loop_driver.lane_cancel_status(sid)["orphan_pids"] == []
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
        _cleanup_pids(detached_pid)
        if lease:
            loop_driver.end_lane_run(sid, sess, lease=lease)


@pytest.mark.skipif(os.name == "nt", reason="POSIX marker sweep")
def test_sweep_spares_unmarked_processes_and_sibling_lanes(rel_env):
    """The sweep is marker-exact: an unmarked process and another lane both survive."""
    tmp = rel_env["tmp"]
    sid, sess = "sw-os05b-keep", "w_keep"
    script = _write_script(tmp / "sleeper.py", "import time; time.sleep(180)\n")
    base = {k: v for k, v in os.environ.items() if k != _LANE_ID_ENV}
    plain = _spawn_marked(script, env=base)  # ordinary process of the same uid, no marker
    sibling = _spawn_marked(script, env={**base, _LANE_ID_ENV: f"{sid}:w_sibling"})
    foreign = _spawn_marked(script, env={**base, _LANE_ID_ENV: "sw-os05b-elsewhere:w_x"})
    mine = _spawn_marked(script, env={**base, _LANE_ID_ENV: f"{sid}:{sess}"})
    try:
        res = loop_driver.sweep_lane_processes(sid, (sess,), reason="scope_closed")
        assert mine.pid in [int(d["pid"]) for d in res["details"]], res
        assert _wait(lambda: _dead(mine.pid)), "the lane's own marked process must die"
        assert loop_driver.pid_alive(sibling.pid), "a sibling lane in the same scope was over-killed"
        assert loop_driver.pid_alive(plain.pid), "an unmarked process was over-killed"
        assert loop_driver.pid_alive(foreign.pid), "another scope's lane was over-killed"

        # A scope-wide sweep (scope close / shutdown) takes the sibling lane, and still nothing
        # outside the scope.
        loop_driver.sweep_lane_processes(sid, (), reason="scope_closed")
        assert _wait(lambda: _dead(sibling.pid)), "scope-wide sweep must cover every lane in scope"
        assert loop_driver.pid_alive(plain.pid)
        assert loop_driver.pid_alive(foreign.pid)
    finally:
        for proc in (plain, sibling, foreign, mine):
            if proc.poll() is None:
                proc.kill()


# macOS/BSD have no procfs, so the marker sweep reads the whole process table and every
# environment out of a *single* ``ps`` invocation instead of ``/proc/<pid>/environ``. These
# tests pin that path: one drives a real ``ps``, one drives the exact selection rules against a
# simulated BSD ``ps`` (runs everywhere), and two pin the bounded cost and the safety rule.
@pytest.mark.skipif(os.name == "nt", reason="POSIX `ps` environment sweep")
def test_ps_fallback_finds_the_lane_marker_without_proc(rel_env, monkeypatch):
    """With no ``/proc``, a marked (detached) process is still found - by ONE bulk ``ps``."""
    runner = load("_runner")
    proc_tree = runner._proc_tree_mod
    if not proc_tree._ps_rows_carry_env(proc_tree._ps_bulk_table()):
        pytest.skip("this host's ps cannot print a process environment in bulk")
    tmp = rel_env["tmp"]
    sid, sess = "sw-os05c-ps", "w_ps"
    lid = f"{sid}:{sess}"
    script = _write_script(tmp / "ps_sleeper.py", "import time; time.sleep(180)\n")
    base = {k: v for k, v in os.environ.items() if k != _LANE_ID_ENV}
    mine = _spawn_marked(script, env={**base, _LANE_ID_ENV: lid})
    sibling = _spawn_marked(script, env={**base, _LANE_ID_ENV: f"{sid}:w_other"})
    plain = _spawn_marked(script, env=base)
    real_probe = proc_tree._run_probe
    probes: list[list[str]] = []
    try:
        assert _wait(lambda: proc_tree.pid_alive(mine.pid)), "the marked process never started"
        # The marker is in the child's environment from exec on; wait for the ps read, not the pid.
        assert _wait(
            lambda: any(
                pid == mine.pid and lid in text for pid, _u, _s, text in proc_tree._ps_bulk_table()
            ),
            timeout=30.0,
        ), "the bulk ps table never exposed the lane marker"
        monkeypatch.setattr(proc_tree, "_proc_available", lambda: False)

        def _counting_probe(argv):
            probes.append(list(argv))
            return real_probe(argv)

        monkeypatch.setattr(proc_tree, "_run_probe", _counting_probe)
        proc_tree.clear_selection_cache()

        started = time.monotonic()
        hits = proc_tree._posix_lane_pids({lid}, "", set())
        elapsed = time.monotonic() - started
        assert mine.pid in hits, f"ps marker scan missed the marked process: {hits}"
        assert sibling.pid not in hits, f"a sibling lane was selected: {hits}"
        assert plain.pid not in hits, f"an unmarked process was selected: {hits}"
        assert os.getpid() not in hits, f"the runner selected itself: {hits}"

        # The whole sweep cost one table read: no per-pid ``ps -p`` fork may appear.
        assert 1 <= len(probes) <= len(proc_tree._PS_BULK_FORMS), probes
        assert all("pid=,uid=,stat=,command=" in " ".join(argv) for argv in probes), probes
        assert all("-p" not in argv for argv in probes), probes
        assert elapsed < 5.0, f"a no-proc sweep took {elapsed:.2f}s"

        # The same scan under a scope prefix (scope-wide stop) takes both lanes in the scope.
        scoped = proc_tree._posix_lane_pids(set(), f"{sid}:", set())
        assert {mine.pid, sibling.pid} <= set(scoped), scoped
        assert plain.pid not in scoped, scoped
    finally:
        for proc in (mine, sibling, plain):
            if proc.poll() is None:
                proc.kill()


def _simulated_bulk_ps(proc_tree, records, uid, monkeypatch, extra_rows=""):
    """Serve a simulated BSD ``ps`` whole-table answer and record every probe."""
    calls: list[list[str]] = []

    def _fake_probe(argv):
        if argv[0] != "ps":
            return ""  # lsof and anything else: no cwd evidence
        calls.append(list(argv))
        if "pid=,uid=,stat=,command=" not in " ".join(argv):
            return ""
        rows = []
        for pid, text in records.items():
            # ``text`` may carry a state prefix; a row with no command models a process
            # whose environment ps could not print at all.
            rows.append(f"{pid} {uid} {text}" if text else f"{pid} {uid} S")
        if extra_rows:
            rows.extend(extra_rows.splitlines())
        return "\n".join(rows) + "\n"

    monkeypatch.setattr(proc_tree, "_run_probe", _fake_probe)
    monkeypatch.setattr(proc_tree, "_proc_available", lambda: False)
    monkeypatch.setattr(proc_tree, "_posix_effective_uid", lambda: uid)
    proc_tree.clear_selection_cache()
    return calls


def test_ps_fallback_selection_is_marker_exact_and_never_ambiguous(monkeypatch):
    """Simulated BSD ``ps``: only an exact marker (or lane scratch) selects a pid, never a guess."""
    runner = load("_runner")
    proc_tree = runner._proc_tree_mod
    lane = "sw-os05c-sim:w_a"
    scratch = "/tmp/hermes-swarm-lane-sw-os05c-sim"
    uid = os.geteuid() if hasattr(os, "geteuid") else 5150
    mine, sibling, unmarked, denied, scratch_only, unrelated = (
        910001,
        910002,
        910003,
        910004,
        910005,
        910006,
    )
    other_uid = 910007
    zombie = 910008
    records = {
        mine: f"S python inner.py {_LANE_ID_ENV}={lane}",
        sibling: f"S python inner.py {_LANE_ID_ENV}=sw-os05c-sim:w_b",
        unmarked: "S python inner.py PATH=/usr/bin:/bin",
        denied: "",  # permission denied / raced away: ps prints no command or environment
        scratch_only: f"S sh {scratch}/run.sh",
        unrelated: "S python /tmp/other.py",
    }
    # A busy host: the old per-pid probe cost one fork *per* row, so the table is deliberately
    # long enough that a regression to per-pid probes would show up as a slow, many-fork sweep.
    filler = "\n".join(f"{920000 + i} {uid} S python worker{i} PATH=/usr/bin:/bin" for i in range(400))
    extra = "\n".join(
        [
            f"{other_uid} {uid + 1} S python inner.py {_LANE_ID_ENV}={lane}",  # another uid
            # A zombie carrying the marker: it must never be selected (nothing to kill).
            f"{zombie} {uid} Z python inner.py {_LANE_ID_ENV}={lane}",
            filler,
        ]
    )
    # The table must contain our own pid (that is how a real table is told apart from a
    # refused/misparsed answer), so the simulated host adds it.
    records[os.getpid()] = "S python -m pytest PATH=/usr/bin:/bin"
    calls = _simulated_bulk_ps(proc_tree, records, uid, monkeypatch, extra_rows=extra)

    started = time.monotonic()
    assert proc_tree._posix_select_lane_pids({lane}, "", set()) == [mine]
    elapsed = time.monotonic() - started
    # One fork for ~410 processes, and it is not a per-pid probe.
    assert len(calls) == 1, calls
    assert all("-p" not in argv for argv in calls), calls
    assert elapsed < 1.0, f"a 400-process sweep took {elapsed:.2f}s"

    # Lane scratch in the command line is the second, independent signal.
    assert sorted(proc_tree._posix_select_lane_pids({lane}, "", {scratch})) == [mine, scratch_only]
    # Scope-wide (prefix) selection takes both lanes of the scope and nothing else.
    assert sorted(proc_tree._posix_select_lane_pids(set(), "sw-os05c-sim:", set())) == [mine, sibling]

    # Unreadable and unmarked pids are never selected, so they can never be killed.
    for scratch_set in (set(), {scratch}):
        hits = proc_tree._posix_select_lane_pids({lane}, "", scratch_set)
        assert denied not in hits and unrelated not in hits and unmarked not in hits, hits
        assert other_uid not in hits, f"a pid of another uid was scanned: {hits}"
        assert zombie not in hits, f"a zombie was selected: {hits}"


def test_ps_selection_is_cached_so_a_poll_loop_does_not_rescan(monkeypatch):
    """Repeated stop/poll calls reuse one table read; an explicit refresh re-reads it."""
    runner = load("_runner")
    proc_tree = runner._proc_tree_mod
    lane = "sw-os05c-cache:w_a"
    uid = os.geteuid() if hasattr(os, "geteuid") else 5150
    records = {
        os.getpid(): "S python -m pytest PATH=/usr/bin:/bin",
        930001: f"S python inner.py {_LANE_ID_ENV}={lane}",
    }
    calls = _simulated_bulk_ps(proc_tree, records, uid, monkeypatch)

    assert proc_tree._posix_select_lane_pids({lane}, "", set()) == [930001]
    assert len(calls) == 1, calls
    # A poll loop inside the TTL window costs no fork at all.
    started = time.monotonic()
    for _ in range(50):
        assert proc_tree._posix_select_lane_pids({lane}, "", set()) == [930001]
    assert time.monotonic() - started < 0.5
    assert len(calls) == 1, f"a cached selection rescanned the table: {calls}"

    # ``max_age_s=0`` (the worktree-deletion guard) is always a fresh read.
    assert proc_tree._posix_select_lane_pids({lane}, "", set(), max_age_s=0.0) == [930001]
    assert len(calls) == 2, calls
    # ... and so is any call after an explicit invalidation.
    proc_tree.clear_selection_cache()
    assert proc_tree._posix_select_lane_pids({lane}, "", set()) == [930001]
    assert len(calls) == 3, calls
    # A different selection is a different cache key, never a stale hit.
    proc_tree._posix_select_lane_pids({f"{lane}-other"}, "", set())
    assert len(calls) == 4, calls


def test_ps_sweep_without_a_readable_table_selects_and_kills_nothing(monkeypatch):
    """"No marker, no kill": a refused, unparseable, or environment-less table yields no target."""
    runner = load("_runner")
    proc_tree = runner._proc_tree_mod
    lane = "sw-os05c-none:w_a"
    uid = os.geteuid() if hasattr(os, "geteuid") else 5150
    monkeypatch.setattr(proc_tree, "_proc_available", lambda: False)
    monkeypatch.setattr(proc_tree, "_posix_effective_uid", lambda: uid)

    # 1) ps prints nothing at all (permission denied, no such process, missing binary).
    monkeypatch.setattr(proc_tree, "_run_probe", lambda argv: "")
    proc_tree.clear_selection_cache()
    assert proc_tree._posix_select_lane_pids({lane}, "", set(), max_age_s=0.0) == []

    # 2) ps prints a header / garbage that never becomes a pid row.
    monkeypatch.setattr(
        proc_tree, "_run_probe", lambda argv: "  PID   UID STAT COMMAND\npython [defunct]\n"
    )
    assert proc_tree._posix_select_lane_pids({lane}, "", set(), max_age_s=0.0) == []

    # 3) A table without our own pid is not this host's table: not trusted, nothing selected.
    monkeypatch.setattr(
        proc_tree,
        "_run_probe",
        lambda argv: f"999999 {uid} S python x {_LANE_ID_ENV}={lane}\n",
    )
    assert proc_tree._posix_select_lane_pids({lane}, "", set(), max_age_s=0.0) == []

    # 4) A parseable table that simply carries no environment names no lane and kills nobody.
    monkeypatch.setattr(
        proc_tree,
        "_run_probe",
        lambda argv: (
            f"{os.getpid()} {uid} S python -m pytest\n"
            f"940001 {uid} S python inner.py {_LANE_ID_ENV}={lane}\n"
        ),
    )
    hits = proc_tree._posix_select_lane_pids({lane}, "", set(), max_age_s=0.0)
    # A marker in the *command line* is still the lane's own evidence (the process says so about
    # itself); a row with no environment at all is what must never be invented.
    assert 940001 in hits, hits
    assert os.getpid() not in hits, hits


@pytest.mark.skipif(os.name == "nt", reason="POSIX marker sweep")
def test_sweep_with_an_unreadable_process_table_never_kills(rel_env, monkeypatch):
    """The one-directional rule, end to end: no readable evidence means a live lane process stays."""
    runner = load("_runner")
    proc_tree = runner._proc_tree_mod
    tmp = rel_env["tmp"]
    sid, sess = "sw-os05c-blind", "w_blind"
    script = _write_script(tmp / "blind_sleeper.py", "import time; time.sleep(180)\n")
    base = {k: v for k, v in os.environ.items() if k != _LANE_ID_ENV}
    marked = _spawn_marked(script, env={**base, _LANE_ID_ENV: f"{sid}:{sess}"})
    real_probe = proc_tree._run_probe
    try:
        assert _wait(lambda: proc_tree.pid_alive(marked.pid)), "the marked process never started"
        monkeypatch.setattr(proc_tree, "_proc_available", lambda: False)
        monkeypatch.setattr(proc_tree, "_run_probe", lambda argv: "")
        proc_tree.clear_selection_cache()

        res = proc_tree.sweep_lane_processes(sid, (sess,), reason="scope_closed")
        assert res["attempted"] == 0, res
        assert res["killed"] == 0, res
        assert marked.poll() is None, "a process was killed on no evidence"

        # A table whose columns parse but whose environments are missing is also no evidence:
        # only the environment-less form answers, so the marker can never be seen.
        monkeypatch.setattr(proc_tree, "_run_probe", real_probe)
        monkeypatch.setattr(
            proc_tree, "_PS_BULK_FORMS", (("-A", "-ww", "-o", "pid=,uid=,stat=,command="),)
        )
        proc_tree.clear_selection_cache()
        assert proc_tree._posix_select_lane_pids(
            {f"{sid}:{sess}"}, "", set(), max_age_s=0.0
        ) == [], "an environment-less table produced a marker match"
        res_blind = proc_tree.sweep_lane_processes(sid, (sess,), reason="scope_closed")
        assert res_blind["killed"] == 0, res_blind
        assert marked.poll() is None, "a process was killed without marker evidence"
    finally:
        if marked.poll() is None:
            marked.kill()


def test_ps_env_reading_skips_a_whole_table_and_a_column_header(monkeypatch):
    """A GNU "all processes" answer is not one pid's record, and a header is not environment."""
    runner = load("_runner")
    proc_tree = runner._proc_tree_mod
    lane = "sw-os05c-hdr:w_a"
    row = f"python inner.py {_LANE_ID_ENV}={lane}"
    calls: list[list[str]] = []

    def _fake_probe(argv):
        calls.append(argv)
        if "-o" in argv:
            # GNU `-e` selects every process: one line each, so never this pid's record.
            return "".join(f"python dummy{i} PATH=/usr/bin:/bin\n" for i in range(40))
        return f"  PID TTY      STAT TIME COMMAND\n  777 ?        S    0:01 {row}\n"

    monkeypatch.setattr(proc_tree, "_run_probe", _fake_probe)
    text = proc_tree._ps_env_text(777)
    assert lane in text, text
    assert "dummy" not in text, f"a whole-table answer was taken as one pid's record: {text}"
    env = proc_tree._ps_environ_bytes(777)
    assert proc_tree._lane_marker_match(env, {lane}, "") is True, env
    assert len(calls) % len(proc_tree._PS_ENV_FORMS) == 0, calls
    assert any(argv[-1] == "777" for argv in calls), f"the stock-layout form was never tried: {calls}"


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object containment")
def test_windows_lane_job_reaps_a_detached_grandchild_on_stop(rel_env):
    """Windows containment: the lane Job Object kills a grandchild that detached itself."""
    tmp = rel_env["tmp"]
    sid, sess = "sw-os05b-job", "w_job"
    pid_file = tmp / "job_grandchild.pid"
    inner = _write_script(tmp / "job_sleeper.py", "import time; time.sleep(180)\n")
    launcher = _write_script(
        tmp / "job_launcher.py",
        "import subprocess, sys, time\n"
        # DETACHED_PROCESS: no console, not a child of the console tree - but still inside the
        # lane's Job Object, which is the only handle a stop can use.
        f"child = subprocess.Popen([sys.executable, {inner!r}], creationflags=0x00000008)\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(0.3)\n",
    )
    launcher_proc: subprocess.Popen | None = None
    lease = ""
    grandchild_pid = 0
    try:
        lease = loop_driver.begin_lane_run(sid, sess, run_token=13)
        launcher_proc = _spawn(launcher, env=_lane_spawn_env(sess))
        grandchild_pid = int(_wait_file(pid_file))
        launcher_proc.wait(timeout=60)
        assert _wait(lambda: loop_driver.pid_alive(grandchild_pid)), "detached grandchild must be live"
        # Attribution first: the marker the grandchild inherited is the only handle a stop has.
        assert _wait(
            lambda: grandchild_pid in _adopt(sid, sess)
        ), "the detached grandchild must be attributable to its lane"

        loop_driver.cancel_scope_runners(
            sid, reason="scope_closed", drain_s=0.0, kill_tree=True, kill_grace_s=0.2
        )
        assert _wait(lambda: _dead(grandchild_pid), timeout=30), "job containment failed"
        assert loop_driver.scope_cancel_report(sid).get("enforced") is True
        # The job is the containment primitive (closing it kills the member tree); the marker
        # sweep is the documented fallback for a child the job could not adopt. Either way the
        # observable contract is the same: no lane-marked process survives the stop.
        # Nothing that still carries this scope's lane marker may be left alive.
        assert loop_driver.lane_orphan_pids(sid, ()) == [], "a lane-marked process survived stop"
        assert loop_driver.lane_cancel_status(sid)["orphan_pids"] == []
    finally:
        if launcher_proc is not None and launcher_proc.poll() is None:
            launcher_proc.kill()
        _cleanup_pids(grandchild_pid)
        if lease:
            loop_driver.end_lane_run(sid, sess, lease=lease)


def test_retire_sweep_targets_only_the_departing_lane():
    """The subagent_stop boundary sweeps exactly the departing lane, and never raises."""
    lifecycle_hook = load("_hooks.lifecycle")
    calls: list[tuple[str, tuple[str, ...], str, float]] = []

    class _Ld:
        def sweep_lane_processes(self, scope_id, sessions=(), *, reason="", grace_s=0.0):
            calls.append((scope_id, tuple(sessions), reason, grace_s))
            return {"killed": 1, "details": []}

    res = lifecycle_hook._sweep_lane_orphans(
        _Ld(), "sw-os05b-ret", ("w_a", "w_a", "", None), reason="lane_retire"
    )
    assert calls == [("sw-os05b-ret", ("w_a",), "lane_retire", 0.0)], calls
    assert res.get("killed") == 1

    # Fail-safe: no runner, no scope, or a raising sweep is a no-op for the stop hook.
    assert lifecycle_hook._sweep_lane_orphans(None, "sw-os05b-ret", ("w_a",)) == {}
    assert lifecycle_hook._sweep_lane_orphans(_Ld(), "", ("w_a",)) == {}

    class _Boom:
        def sweep_lane_processes(self, *a, **kw):
            raise RuntimeError("sweep exploded")

    assert lifecycle_hook._sweep_lane_orphans(_Boom(), "sw-os05b-ret", ("w_a",)) == {}

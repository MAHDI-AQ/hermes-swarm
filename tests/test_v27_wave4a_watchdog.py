"""v27 Wave 4A - watchdog lifecycle guards.

Covers the four sweep-level behaviours this wave added to ``packages/plugin/_watchdog``:

* **LIFE2-07** - a ``project_root`` that moved or vanished mid-run pauses the scope
  (``paused_workspace_missing``, never a close), emits exactly one ``scope.paused`` event and
  keeps the normal S1-S5 rules out of the scope on every later sweep.
* **LIFE2-09** - Tier-2 retention now GCs ``refs/heads/swarm/*`` branches, but only the ones
  git reports fully merged into the base branch; unmerged lanes and non-``swarm/`` refs stay.
* **SILENT-05** - a step whose lane/pod is paused is intentionally idle: it is not nudged,
  revived or escalated, and the skip is reported as a diagnostic instead of an orphan.
* **SILENT-04** - a campaign epoch whose every task finished is advanced by the sweep when the
  coordinator LLM never calls ``campaign_next_epoch``; one advance per epoch, never churned.

Everything here is DB + local git only: no LLM calls, no network.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
retention = load("_watchdog.retention")

GIT = shutil.which("git")
needs_git = pytest.mark.skipif(GIT is None, reason="git executable is not on PATH")

SESSIONS = ("v27a_pri", "v27a_coord", "v27a_worker")


class _Ctx:
    """Minimal PluginContext stand-in: registers handlers, fakes wakes/spawns."""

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
        return json.dumps({"ok": True, "subagent_id": f"sa-v27a-{self._seq}"})


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    retention._reset_branch_gc_throttle()
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    for sess in SESSIONS:
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    wakes: list[tuple] = []

    def _wake(*_a, **_kw):
        wakes.append((_a, _kw))
        return {"ok": True, "woke": True}

    # Every nudge transport succeeds unless a test overrides it, so "not nudged" is a
    # property of the sweep and never of a broken transport.
    monkeypatch.setattr(loop_driver, "wake_teammate", _wake)
    monkeypatch.setattr(loop_driver, "notify_owner_or_wake", _wake)
    monkeypatch.setattr(loop_driver, "replay_pending_wakes", lambda *_a, **_kw: [])
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws, "tmp": tmp_path, "wakes": wakes}
    finally:
        bus.set_limits(spawn_depth=0)
        watchdog.stop(timeout_s=1.0)
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _open_scope(conn, scope_id: str, *, owner: str = "v27a_pri", project_root: str = "", age_s: float = 300.0) -> None:
    loop_spec: dict[str, object] = {}
    if project_root:
        loop_spec = {"project_root": project_root, "cwd": project_root}
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        scope_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor={"goal": "ship the wave"},
        loop_spec=loop_spec or None,
    )
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (time.time() - float(age_s), scope_id))
    conn.commit()


def _parked_worker(conn, scope_id: str, *, lane: str = "coder-1", turn_end_age_s: float = 120.0) -> int:
    """A worker whose turn ended while its step is still ``active`` - S3's nudge target."""
    bus.roster_upsert(conn, scope_id, "v27a_coord", role_name="coordinator", role_profile="coordinator", parent_session="v27a_pri")
    bus.roster_park(conn, scope_id, "v27a_coord", next_state="waiting")
    bus.roster_upsert(conn, scope_id, "v27a_worker", role_name=lane, role_profile="coder", parent_session="v27a_coord")
    step_id = int(bus.step_create(conn, scope_id, name=lane, role_profile="coder", work_packet={"objective": "Build"}, lane_key=lane))
    bus.step_claim_cas(conn, scope_id, "v27a_worker", role_name=lane, step_id=step_id)
    bus.roster_park(conn, scope_id, "v27a_worker", next_state="waiting")
    stamp = time.time() - float(turn_end_age_s)
    conn.execute(
        "UPDATE roster SET last_turn_end_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='v27a_worker'",
        (stamp, stamp, scope_id),
    )
    conn.commit()
    return step_id


def _rules(actions) -> list[str]:
    return [str(a.get("rule") or "") for a in actions or []]


def _events(conn, scope_id: str, event_type: str = "") -> list[dict]:
    return bus.events_since(conn, scope_id, 0, event_type=event_type, limit=200)


# ---------------------------------------------------------------------------
# LIFE2-07 - vanished project_root
# ---------------------------------------------------------------------------
def test_life2_07_vanished_project_root_pauses_scope_with_one_event(env):
    conn, ctx, tmp = env["conn"], env["ctx"], env["tmp"]
    sid = "sw-v27a-vanished"
    root = tmp / "repo_v27a"
    root.mkdir(parents=True, exist_ok=True)
    _open_scope(conn, sid, project_root=str(root))
    step_id = _parked_worker(conn, sid)

    # Sanity: a healthy root keeps the scope sweepable (the parked lane is a normal S3 case).
    t0 = time.time()
    watchdog.run_once(conn, ctx=ctx, now=t0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    assert bus.scope_is_paused(conn, sid) is False

    # The folder is moved/deleted mid-run.
    shutil.rmtree(root)
    actions = watchdog.run_once(conn, ctx=ctx, now=t0 + 10.0, runtime_snapshot={}, live_activity={}, budget_s=5.0)

    paused = [a for a in actions if a.get("rule") == "workspace_missing"]
    assert paused, actions
    assert paused[0]["project_root"] == str(root)
    assert paused[0]["reason"] == "paused_workspace_missing"
    assert paused[0]["paused"] is True, paused[0]
    assert paused[0]["scope_id"] == sid

    row = conn.execute("SELECT state, closed_ts, loop_spec_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
    assert str(row["state"]) != "closed" and row["closed_ts"] is None, dict(row)
    assert json.loads(str(row["loop_spec_json"] or "{}")).get("suspend_reason") == "paused_workspace_missing"
    assert bus.scope_is_paused(conn, sid) is True
    # The step was parked by the pause, never failed or closed.
    assert str(conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (sid, step_id)).fetchone()["status"]) == "paused"

    evts = _events(conn, sid, "scope.paused")
    assert len(evts) == 1, evts
    payload = evts[0]["payload"]
    assert payload["reason"] == "paused_workspace_missing"
    assert payload["project_root"] == str(root)
    assert payload["root_owner_session"] == "v27a_pri"
    st = bus.scope_watchdog_state_get(conn, sid) or {}
    assert st["workspace_missing"]["root"] == str(root)

    # Idempotent: the second sweep neither re-pauses nor re-emits and runs no normal rules.
    second = watchdog.run_once(conn, ctx=ctx, now=t0 + 60.0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    assert second == [], second
    assert len(_events(conn, sid, "scope.paused")) == 1
    assert not any(r in ("parked_active_step", "all_parked_scope_ready") for r in _rules(second))
    assert watchdog.get_status()["workspace_missing_paused"] >= 1


def test_life2_07_pause_failure_never_raises_and_never_loops(env, monkeypatch):
    """A bus whose ``scope_pause`` blows up must not kill the sweep (or re-emit forever)."""
    conn, ctx, tmp = env["conn"], env["ctx"], env["tmp"]
    sid = "sw-v27a-vanish-boom"
    root = tmp / "repo_boom"
    root.mkdir(parents=True, exist_ok=True)
    _open_scope(conn, sid, project_root=str(root))
    _parked_worker(conn, sid)

    def _boom(*_a, **_kw):
        raise RuntimeError("synthetic pause failure")

    monkeypatch.setattr(bus, "scope_pause", _boom)
    t0 = time.time()
    # Observe the healthy root once (EL-01: LIFE2-07 only fires on a previously-seen vanished root).
    watchdog.run_once(conn, ctx=ctx, now=t0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    shutil.rmtree(root)
    actions = watchdog.run_once(conn, ctx=ctx, now=t0 + 25.0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    paused = [a for a in actions if a.get("rule") == "workspace_missing"]
    assert paused and paused[0]["paused"] is False and "synthetic pause failure" in str(paused[0].get("error") or "")
    # The marker still latches, so the next sweep stays quiet instead of retrying every tick.
    assert watchdog.run_once(conn, ctx=ctx, now=t0 + 55.0, runtime_snapshot={}, live_activity={}, budget_s=5.0) == []
    assert len(_events(conn, sid, "scope.paused")) == 1


def test_life2_07_restored_root_clears_the_marker(env):
    """Once the folder is back the marker is dropped, so a *later* vanish reports again."""
    conn, ctx, tmp = env["conn"], env["ctx"], env["tmp"]
    sid = "sw-v27a-restored"
    root = tmp / "repo_restore"
    root.mkdir(parents=True, exist_ok=True)
    _open_scope(conn, sid, project_root=str(root))
    t0 = time.time()
    # Observe the healthy root once before deleting it (EL-01).
    watchdog.run_once(conn, ctx=ctx, now=t0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    shutil.rmtree(root)
    watchdog.run_once(conn, ctx=ctx, now=t0 + 25.0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    assert bus.scope_watchdog_state_get(conn, sid)["workspace_missing"]

    # Operator restores the folder and resumes; the next sweep clears the stale marker.
    root.mkdir(parents=True, exist_ok=True)
    bus.scope_resume(conn, sid, reason="folder restored")
    watchdog.run_once(conn, ctx=ctx, now=t0 + 30.0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    assert not (bus.scope_watchdog_state_get(conn, sid) or {}).get("workspace_missing")


# ---------------------------------------------------------------------------
# SILENT-05 - paused pods are intentionally idle
# ---------------------------------------------------------------------------
def test_silent_05_paused_pod_step_is_not_nudged(env):
    conn, ctx = env["conn"], env["ctx"]
    sid = "sw-v27a-pod"
    _open_scope(conn, sid)
    step_id = _parked_worker(conn, sid, lane="pod-lane")

    bus.pod_set_paused(conn, sid, "pod-lane", paused=True)
    t0 = time.time()
    acts = watchdog.run_once(conn, ctx=ctx, now=t0, runtime_snapshot={}, live_activity={}, budget_s=5.0)

    assert "parked_active_step" not in _rules(acts), acts
    diag = [a for a in acts if a.get("rule") == "paused_pod_idle"]
    assert diag, acts
    assert diag[0]["diagnostic"] is True
    assert diag[0]["step_ids"] == [step_id]
    assert diag[0]["paused_pods"] == ["pod-lane"]
    assert env["wakes"] == [], env["wakes"]
    assert str(conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (sid, step_id)).fetchone()["status"]) == "active"

    # Resume the pod: the very next sweep nudges again (nothing was consumed while paused).
    bus.pod_set_paused(conn, sid, "pod-lane", paused=False)
    acts2 = watchdog.run_once(conn, ctx=ctx, now=t0 + 40.0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    assert "parked_active_step" in _rules(acts2), acts2
    assert "paused_pod_idle" not in _rules(acts2)
    assert env["wakes"], "a resumed pod must be nudged again"


def test_silent_05_paused_pod_member_is_not_revived(env):
    """A silent member in a paused pod is idle by design, not a zombie to reclaim."""
    conn, ctx = env["conn"], env["ctx"]
    sid = "sw-v27a-pod-zombie"
    _open_scope(conn, sid)
    step_id = _parked_worker(conn, sid, lane="pod-zombie")
    # Make the member look like a stale active zombie instead of a parked worker.
    conn.execute(
        "UPDATE roster SET state='active', started_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='v27a_worker'",
        (time.time() - 400, time.time() - 400, sid),
    )
    conn.commit()
    bus.pod_set_paused(conn, sid, "pod-zombie", paused=True)

    acts = watchdog.run_once(conn, ctx=ctx, now=time.time(), runtime_snapshot={}, live_activity={}, budget_s=5.0)
    assert "zombie_active_member" not in _rules(acts), acts
    diag = next((a for a in acts if a.get("rule") == "paused_pod_idle"), None)
    assert diag is not None, acts
    assert "v27a_worker" in diag["member_sessions"], diag
    member = bus.member_row(conn, sid, "v27a_worker")
    assert str(member["state"]) == "active", "the paused lane must not be parked by the sweep"
    assert str(conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (sid, step_id)).fetchone()["status"]) == "active"


# ---------------------------------------------------------------------------
# SILENT-04 - sweep-backup campaign epoch advancement
# ---------------------------------------------------------------------------
def test_silent_04_watchdog_advances_a_finished_campaign_epoch_once(env):
    conn, ctx = env["conn"], env["ctx"]
    sid = "sw-v27a-campaign"
    _open_scope(conn, sid)
    camp = bus.campaign_open(conn, scope_id=sid, goal="keep shipping", mode="bounded", max_epochs=3)
    cid = str(camp["campaign_id"])
    bus.epoch_start(conn, cid)
    bus.backlog_add(conn, cid, "next round: harden the parser")
    step_id = int(bus.step_create(conn, sid, name="round-1", role_profile="coder", work_packet={"objective": "round one"}))
    bus.step_submit(conn, sid, step_id, "round-1", status="done", summary="round one landed")

    t0 = time.time()
    conn.execute("UPDATE epochs SET started_ts=? WHERE campaign_id=? AND epoch_num=1", (t0 - 120.0, cid))
    conn.execute("UPDATE steps SET ended_ts=? WHERE scope_id=? AND step_id=?", (t0 - 30.0, sid, step_id))
    conn.commit()

    acts = watchdog.run_once(conn, ctx=ctx, now=t0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    adv = [a for a in acts if a.get("rule") == "campaign_epoch_advance"]
    assert adv, acts
    assert adv[0]["advanced"] is True and adv[0]["epoch"] == 1 and adv[0]["next_epoch"] == 2
    assert int(bus.campaign_get(conn, cid)["current_epoch"]) == 2
    epochs = {int(r["epoch_num"]): str(r["state"]) for r in conn.execute("SELECT epoch_num, state FROM epochs WHERE campaign_id=? ORDER BY epoch_num", (cid,)).fetchall()}
    assert epochs == {1: "passed", 2: "active"}, epochs
    assert len(_events(conn, sid, "campaign.epoch_advanced")) == 1

    # The latch holds: the new epoch has no finished work, so nothing advances again.
    acts2 = watchdog.run_once(conn, ctx=ctx, now=t0 + 30.0, runtime_snapshot={}, live_activity={}, budget_s=5.0)
    assert "campaign_epoch_advance" not in _rules(acts2), acts2
    assert int(bus.campaign_get(conn, cid)["current_epoch"]) == 2
    assert watchdog.get_status()["campaign_epoch_advanced"] == 1


def test_silent_04_unfinished_campaign_is_left_to_the_team(env):
    """Pending work or a dead campaign never triggers an advance from the sweep."""
    conn, ctx = env["conn"], env["ctx"]
    sid = "sw-v27a-campaign-open"
    _open_scope(conn, sid)
    camp = bus.campaign_open(conn, scope_id=sid, goal="still working", mode="bounded", max_epochs=5)
    cid = str(camp["campaign_id"])
    bus.epoch_start(conn, cid)
    bus.backlog_add(conn, cid, "pending item")
    bus.step_create(conn, sid, name="round-1", role_profile="coder", work_packet={"objective": "round one"})

    acts = watchdog.run_once(conn, ctx=ctx, now=time.time(), runtime_snapshot={}, live_activity={}, budget_s=5.0)
    assert "campaign_epoch_advance" not in _rules(acts), acts
    assert int(bus.campaign_get(conn, cid)["current_epoch"]) == 1


# ---------------------------------------------------------------------------
# LIFE2-09 - GC merged swarm branches
# ---------------------------------------------------------------------------
def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env_vars = {
        **os.environ,
        "GIT_AUTHOR_NAME": "swarm-test",
        "GIT_AUTHOR_EMAIL": "swarm@example.com",
        "GIT_COMMITTER_NAME": "swarm-test",
        "GIT_COMMITTER_EMAIL": "swarm@example.com",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env_vars, timeout=120)
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr or proc.stdout}")
    return proc


def _make_repo(tmp: Path, name: str = "repo") -> Path:
    repo = tmp / name
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.email", "swarm@example.com")
    _git(repo, "config", "user.name", "swarm-test")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _commit_on(repo: Path, branch: str, filename: str, text: str, *, start_from: str = "main") -> None:
    _git(repo, "checkout", "-q", "-B", branch, start_from)
    (repo / filename).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"work on {branch}")


def _merge_into_main(repo: Path, branch: str) -> None:
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "--no-ff", "-q", "-m", f"merge {branch}", branch)


def _heads(repo: Path) -> set[str]:
    out = _git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").stdout
    return {ln.strip() for ln in out.splitlines() if ln.strip()}


@needs_git
def test_life2_09_gc_deletes_only_merged_swarm_branches(tmp_path):
    repo = _make_repo(tmp_path)
    _commit_on(repo, "swarm/sw-v27a/lane-merged", "merged.txt", "landed\n")
    _merge_into_main(repo, "swarm/sw-v27a/lane-merged")
    _commit_on(repo, "swarm/sw-v27a/lane-unmerged", "unmerged.txt", "never landed\n")
    _commit_on(repo, "feature/keep", "feature.txt", "product work\n")
    _merge_into_main(repo, "feature/keep")
    _git(repo, "checkout", "-q", "main")

    report = retention.gc_merged_swarm_branches(str(repo), min_age_s=0)
    assert report["base"] == "main"
    assert report["deleted"] == ["swarm/sw-v27a/lane-merged"], report
    assert report["count"] == 1
    assert report["kept_unmerged"] == ["swarm/sw-v27a/lane-unmerged"]

    heads = _heads(repo)
    assert "swarm/sw-v27a/lane-merged" not in heads
    assert "swarm/sw-v27a/lane-unmerged" in heads
    assert "feature/keep" in heads, "a non-swarm ref must never be touched"
    assert "main" in heads


@needs_git
def test_life2_09_gc_respects_the_age_window_and_checked_out_branches(tmp_path):
    repo = _make_repo(tmp_path)
    _commit_on(repo, "swarm/sw-v27a/lane-fresh", "fresh.txt", "just landed\n")
    _merge_into_main(repo, "swarm/sw-v27a/lane-fresh")
    _commit_on(repo, "swarm/sw-v27a/lane-wt", "wt.txt", "in a worktree\n")
    _merge_into_main(repo, "swarm/sw-v27a/lane-wt")
    _git(repo, "checkout", "-q", "main")
    wt = tmp_path / "wt-lane"
    _git(repo, "worktree", "add", "-q", str(wt), "swarm/sw-v27a/lane-wt")

    # Nothing is Tier-2 old yet: the fresh lane is too young and the checked-out one is owned.
    young = retention.gc_merged_swarm_branches(str(repo), min_age_s=10 ** 9)
    assert young["count"] == 0
    assert young["kept_young"] == ["swarm/sw-v27a/lane-fresh"], young
    assert young["kept_checked_out"] == ["swarm/sw-v27a/lane-wt"], young
    assert {"swarm/sw-v27a/lane-fresh", "swarm/sw-v27a/lane-wt"} <= _heads(repo)

    # Aged out, but the checkout still owns its branch.
    aged = retention.gc_merged_swarm_branches(str(repo), min_age_s=0)
    assert aged["deleted"] == ["swarm/sw-v27a/lane-fresh"], aged
    assert aged["kept_checked_out"] == ["swarm/sw-v27a/lane-wt"]
    assert "swarm/sw-v27a/lane-wt" in _heads(repo)


@needs_git
def test_life2_09_retention_pass_gcs_the_recorded_project_root(env):
    conn, tmp = env["conn"], env["tmp"]
    repo = _make_repo(tmp, name="repo_gc")
    _commit_on(repo, "swarm/sw-v27a/lane-merged", "a.txt", "a\n")
    _merge_into_main(repo, "swarm/sw-v27a/lane-merged")
    _commit_on(repo, "swarm/sw-v27a/lane-kept", "b.txt", "b\n")
    _git(repo, "checkout", "-q", "main")
    sid = "sw-v27a-gc"
    _open_scope(conn, sid, project_root=str(repo))

    retention._reset_branch_gc_throttle()
    report = retention.maybe_gc_merged_swarm_branches(conn, force=True, min_age_s=0)
    assert report["deleted"] == 1, report
    assert report["branches"] == ["swarm/sw-v27a/lane-merged"], report
    assert [os.path.normcase(p) for p in report["roots"]] == [os.path.normcase(str(repo))], report
    heads = _heads(repo)
    assert "swarm/sw-v27a/lane-merged" not in heads and "swarm/sw-v27a/lane-kept" in heads
    assert watchdog.get_status()["branch_gc"]["deleted"] == 1

    # Hourly throttle: a second pass in the same tick does no git work at all.
    assert retention.maybe_gc_merged_swarm_branches(conn)["skipped"] == "throttled"

    # Fail-safe: a recorded root that vanished is reported as root_missing, never raised.
    gone_root = tmp / "gone_repo"
    gone_root.mkdir()
    _open_scope(conn, "sw-v27a-gc-gone", project_root=str(gone_root))
    shutil.rmtree(gone_root)
    gone = retention.maybe_gc_merged_swarm_branches(conn, force=True, min_age_s=0)
    assert [r.get("skipped") for r in gone["reports"] if r.get("root") == str(gone_root)] == [["root_missing"]], gone
    assert gone["ok"] is False


@needs_git
def test_life2_09_gc_never_raises_on_a_non_repo(tmp_path):
    plain = tmp_path / "not_a_repo"
    plain.mkdir(parents=True, exist_ok=True)
    report = retention.gc_merged_swarm_branches(str(plain), min_age_s=0)
    assert report["ok"] is False
    assert report["count"] == 0
    assert report["deleted"] == []
    missing = retention.gc_merged_swarm_branches(str(tmp_path / "nope"), min_age_s=0)
    assert missing["ok"] is False and "root_missing" in missing["skipped"]

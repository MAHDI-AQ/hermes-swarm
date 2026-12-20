"""v25 governance P0 regressions: independent verification, skip honesty, depth, writes.

Each test attacks a governance bypass that previously produced a false ``verified=true``
or an unbounded/behaving-differently spawn tree, and keeps a positive control:

| id | boundary |
|---|---|
| VER-01 | a can_judge agent's PASS on its own QA step never verifies a writer step / never opens the close gate |
| VER-02 | a skipped writer step that produced a delta is unverified work and blocks close (unless independently PASSed) |
| VER-03 | one PASS verifies exactly one writer step; a second writer step still blocks |
| DEP-01 | max_spawn_depth=4 allows scope depth 4 and refuses depth 5 (no off-by-one) |
| DEP-02 | hive_spawn enforces the same depth policy and depth-limit helpers are leaves |
| WR-01 | a can_judge role is read-only regardless of read_only=false, and hive_spawn refuses it |
| T3-01 | Tier-3 self-approval is refused; a host-attested approval succeeds exactly once; terminal transitions stick |
"""

from __future__ import annotations

import json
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
        self.config: dict[str, str] = {"claims_enforce": "refuse"}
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
        return json.dumps({"ok": True, "subagent_id": f"sa-gov-{self._seq}"})


_SESSIONS = (
    "gov_pri",
    "gov_coord",
    "gov_worker",
    "gov_ver",
    "gov_d1",
    "gov_d2",
    "gov_d3",
    "gov_d4",
)


@pytest.fixture()
def gov_env(tmp_path, monkeypatch):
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
    for sess in _SESSIONS:
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws}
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
def _open_root(conn, scope_id: str = "sw-gov", owner: str = "gov_pri") -> None:
    bus.scope_open(conn, root_swarm_id=scope_id, scope_id=scope_id, owner_session=owner, tier="B", vision_anchor=scope_id)


def _writer_step(conn, scope_id: str, *, session: str, name: str, evidence: bool = True) -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="coder", parent_session="gov_coord")
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="coder", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    bus.artifact_add(conn, scope_id, session, f"{name}.diff", type_value="delta", body="diff --git", step_id=step_id, attempt=1)
    if evidence:
        bus.evidence_record(conn, scope_id, step_id, 1, session, "pytest -q", 0, git_tree_sha="")
    bus.step_submit(conn, scope_id, step_id, session, "done", summary=f"{name} implemented",
                    files_changed=[f"src/{name}.py"], git_tree_sha="")
    return step_id


def _judge_step(conn, scope_id: str, *, session: str, name: str = "qa") -> int:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="verifier", parent_session="gov_coord")
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="verifier", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (time.time(), scope_id, step_id))
    conn.commit()
    return step_id


def _park_roster(conn, scope_id: str) -> None:
    conn.execute("UPDATE roster SET state='waiting' WHERE scope_id=?", (scope_id,))
    conn.commit()


def _close(session: str, scope_id: str, **extra) -> dict:
    payload = {"action": "close", "scope_id": scope_id, "summary": "closing", **extra}
    return json.loads(tools.hive_scope(payload, session_id=session))


# ---------------------------------------------------------------------------
# VER-01: verifier self-PASS never verifies a writer step
# ---------------------------------------------------------------------------
def test_ver01_verifier_self_pass_is_not_independent_verification(gov_env):
    conn = gov_env["conn"]
    root = "sw-gov-ver01"
    _open_root(conn, root)
    _writer_step(conn, root, session="gov_worker", name="api")
    qa_step = _judge_step(conn, root, session="gov_ver")

    verdict = bus.verdict_record(conn, root, qa_step, 1, "gov_ver", "PASS", "All green", standalone=True)
    assert verdict["ok"] is True and verdict["self_verdict"] is True and verdict["verifies"] is False

    vsum = bus.scope_verification_summary(conn, root)
    assert vsum["has_writer_steps"] is True
    assert vsum["has_judge_pass"] is False, vsum
    assert vsum["judge_pass_steps"] == [], vsum
    assert "api" in vsum["writer_steps"]

    qa = bus.step_qa_gate(conn, root, bus.step_get(conn, root, 1))
    assert qa["applicable"] is True and qa["verdict_ok"] is False, qa

    _park_roster(conn, root)
    out = _close("gov_pri", root)
    assert out["ok"] is False and out.get("error_code") == "verification_gate", out

    # Positive control: a real independent PASS on the writer step opens the gate.
    bus.verdict_record(conn, root, 1, 1, "gov_ver", "PASS", "api verified independently")
    assert bus.scope_verification_summary(conn, root)["has_judge_pass"] is True
    assert bus.scope_qa_gate(conn, root)["ok"] is True
    assert _close("gov_pri", root).get("ok") is True


# ---------------------------------------------------------------------------
# VER-02: a skipped writer with a delta is unverified and blocks close
# ---------------------------------------------------------------------------
def test_ver02_skipped_writer_with_delta_blocks_close_until_verified(gov_env):
    conn = gov_env["conn"]
    root = "sw-gov-ver02"
    _open_root(conn, root)
    step_id = _writer_step(conn, root, session="gov_worker", name="api")
    _judge_step(conn, root, session="gov_ver")

    conn.execute("UPDATE steps SET status='skipped', ended_ts=? WHERE scope_id=? AND step_id=?", (time.time(), root, step_id))
    conn.commit()

    vsum = bus.scope_verification_summary(conn, root)
    assert vsum["has_writer_steps"] is True, vsum
    assert vsum["skipped_writer_steps"] == ["api"], vsum
    assert vsum["has_judge_pass"] is False

    gate = bus.step_skip_gate(conn, root, bus.step_get(conn, root, step_id))
    assert gate["applicable"] is True and gate["ok"] is False and gate["skipped_writer"] is True, gate
    qa = bus.scope_qa_gate(conn, root)
    assert qa["ok"] is False and qa["blocking_steps"][0].get("skipped_writer") is True, qa

    _park_roster(conn, root)
    out = _close("gov_pri", root)
    assert out["ok"] is False and out.get("error_code") == "verification_gate", out

    # The bus close path must refuse too (not only the tool), and report the skip.
    bus_res = bus.scope_close(conn, root, closed_by="gov_pri")
    assert bus_res.get("ok") is False and bus_res.get("skipped_writers"), bus_res

    # A direct close with force can discard it, but never reports verified.
    forced = bus.scope_close(conn, root, closed_by="gov_pri", force=True)
    assert forced.get("ok") is True and forced.get("verified") is False, forced


def test_ver02b_skipped_writer_with_independent_pass_closes_verified(gov_env):
    conn = gov_env["conn"]
    root = "sw-gov-ver02b"
    _open_root(conn, root)
    step_id = _writer_step(conn, root, session="gov_worker", name="api")
    _judge_step(conn, root, session="gov_ver")
    conn.execute("UPDATE steps SET status='skipped', ended_ts=? WHERE scope_id=? AND step_id=?", (time.time(), root, step_id))
    conn.commit()

    bus.verdict_record(conn, root, step_id, 1, "gov_ver", "PASS", "skipped work reviewed independently")
    gate = bus.step_skip_gate(conn, root, bus.step_get(conn, root, step_id))
    assert gate["applicable"] is True and gate["ok"] is True, gate

    _park_roster(conn, root)
    out = _close("gov_pri", root)
    assert out.get("ok") is True and out.get("verified") is True, json.dumps(out)


# ---------------------------------------------------------------------------
# VER-03: one PASS verifies one writer step
# ---------------------------------------------------------------------------
def test_ver03_one_pass_does_not_verify_a_second_writer_step(gov_env):
    conn = gov_env["conn"]
    root = "sw-gov-ver03"
    _open_root(conn, root)
    api = _writer_step(conn, root, session="gov_worker", name="api")
    # ui produced a delta but no evidence and no verdict: the only PASS in the scope is about api.
    ui = _writer_step(conn, root, session="gov_d1", name="ui", evidence=False)
    _judge_step(conn, root, session="gov_ver")

    bus.verdict_record(conn, root, api, 1, "gov_ver", "PASS", "api only")

    vsum = bus.scope_verification_summary(conn, root)
    assert vsum["judge_pass_steps"] == ["api:verdict"], vsum
    assert bus.step_qa_gate(conn, root, bus.step_get(conn, root, api))["verdict_ok"] is True
    ui_gate = bus.step_qa_gate(conn, root, bus.step_get(conn, root, ui))
    assert ui_gate["ok"] is False and ui_gate["verdict_ok"] is False, ui_gate
    assert bus.scope_qa_gate(conn, root)["ok"] is False

    _park_roster(conn, root)
    refused = _close("gov_pri", root)
    assert refused.get("ok") is False and refused.get("error_code") == "verification_gate", refused
    assert ui in {int(b.get("step_id") or 0) for b in (refused.get("blocking_steps") or [])}, refused

    # A second, step-attributed PASS is required for the second writer.
    bus.verdict_record(conn, root, ui, 1, "gov_ver", "PASS", "ui only")
    assert bus.scope_qa_gate(conn, root)["ok"] is True
    assert _close("gov_pri", root).get("ok") is True


# ---------------------------------------------------------------------------
# DEP-01: scope depth limit is inclusive
# ---------------------------------------------------------------------------
def test_dep01_max_spawn_depth_four_allows_depth_four(gov_env):
    conn = gov_env["conn"]
    root = "sw-gov-dep01"
    bus.set_limits(spawn_depth=4)
    try:
        _open_root(conn, root)
        parent = root
        for depth in range(1, 5):
            child = f"{root}:d{depth}"
            res = bus.scope_open(conn, root_swarm_id=root, parent_scope_id=parent, owner_session="gov_pri",
                                 scope_id=child, tier="B", vision_anchor=child)
            assert int(res["depth"]) == depth, res
            parent = child
        with pytest.raises(ValueError, match="max_spawn_depth"):
            bus.scope_open(conn, root_swarm_id=root, parent_scope_id=parent, owner_session="gov_pri",
                           scope_id=f"{root}:d5", tier="B", vision_anchor="too deep")
    finally:
        bus.set_limits(spawn_depth=0)


# ---------------------------------------------------------------------------
# DEP-02: hive_spawn honors the same policy; depth-4 helpers are leaves
# ---------------------------------------------------------------------------
def test_dep02_hive_spawn_depth_policy_and_depth4_is_leaf(gov_env, monkeypatch):
    conn = gov_env["conn"]
    root = "sw-gov-dep02"
    bus.set_limits(spawn_depth=4)
    try:
        _open_root(conn, root)
        bus.roster_upsert(conn, root, "gov_coord", role_name="coordinator", role_profile="coordinator", parent_session="gov_pri")
        parent = "gov_coord"
        for depth in range(1, 5):
            sess = f"gov_d{depth}"
            bus.roster_upsert(conn, root, sess, role_name=f"coord{depth}", role_profile="coordinator", parent_session=parent)
            parent = sess

        # gov_d3 sits at agent depth 4 (primary=0, coordinator=1, d1=2, d2=3, d3=4):
        # it is a leaf and cannot create a depth-5 helper.
        deep = json.loads(tools.hive_spawn(
            {"scope_id": root, "name": "kid-too-deep", "role": "coder", "brief": "work"},
            session_id="gov_d3",
        ))
        assert deep.get("ok") is False and deep.get("error_code") == "depth_limit", deep
        assert conn.execute("SELECT COUNT(*) AS n FROM steps WHERE scope_id=? AND lane_key='kid-too-deep'", (root,)).fetchone()["n"] == 0

        # A depth-3 coordinator (gov_d2) is still inside the cap.
        mid = json.loads(tools.hive_spawn(
            {"scope_id": root, "name": "kid-ok", "role": "coder", "brief": "work"},
            session_id="gov_d2",
        ))
        assert mid.get("error_code") != "depth_limit", mid
    finally:
        bus.set_limits(spawn_depth=0)


# ---------------------------------------------------------------------------
# WR-01: judge roles are read-only no matter what the caller asks for
# ---------------------------------------------------------------------------
def test_wr01_judge_role_is_read_only_regardless_of_flag(gov_env):
    policy = tools._driver.resolve_effective_write_policy(
        "verifier", allowed_paths=["src/"], read_only=False,
    )
    assert policy.can_write is False and policy.read_only is True and policy.write_paths == (), policy

    conn = gov_env["conn"]
    root = "sw-gov-wr01"
    _open_root(conn, root)
    bus.roster_upsert(conn, root, "gov_coord", role_name="coordinator", role_profile="coordinator", parent_session="gov_pri")

    res = json.loads(tools.hive_spawn(
        {"scope_id": root, "name": "write-verifier", "role": "verifier", "brief": "verify", "read_only": False, "paths": ["src/"]},
        session_id="gov_coord",
    ))
    assert res.get("ok") is False and res.get("error_code") == "verifier_write_forbidden", res
    assert conn.execute("SELECT COUNT(*) AS n FROM steps WHERE scope_id=? AND lane_key='write-verifier'", (root,)).fetchone()["n"] == 0


# ---------------------------------------------------------------------------
# T3-01: Tier-3 approvals are host-attested, terminal, and room-bound
# ---------------------------------------------------------------------------
def _enqueue(conn, scope_id: str, actor: str, command: str = "git push origin main") -> int:
    entry = {"command": command}
    enq = bus.pending_action_enqueue(
        conn, scope_id, actor_session=actor, tool_name="terminal",
        args_json=json.dumps(entry), args_sha256=hashlib_sha(command), tier=3, reason="Tier-3 git push",
    )
    return int(enq["id"])


def hashlib_sha(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _approval_row(conn, aid: int):
    return conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(aid),)).fetchone()


def test_t3_01_self_approval_refused_host_attested_succeeds_once(gov_env):
    conn = gov_env["conn"]
    root = "sw-gov-t3"
    _open_root(conn, root)

    # The root owner_session is the agent's own session: filing and approving with it is self-approval.
    aid = _enqueue(conn, root, "gov_pri")
    res = json.loads(tools.hive_scope(
        {"action": "approval_resolve", "scope_id": root, "approval_id": aid, "status": "approved"},
        session_id="gov_pri",
    ))
    assert res.get("ok") is False and res.get("error_code") == "unauthorized", res
    assert str(_approval_row(conn, aid)["status"]) == "pending"

    # The bus path refuses the requester too (alias-aware), regardless of owner status.
    direct = bus.pending_action_resolve(conn, aid, status="approved", actor_session="gov_pri")
    assert direct.get("ok") is False and direct.get("error_code") == "self_approval", direct
    assert str(_approval_row(conn, aid)["status"]) == "pending"

    # A host-attested approval succeeds exactly once.
    attest = bus.host_approval_attest(conn, aid, decision="approved", actor_session="host-human", role="owner")
    assert attest.get("ok") is True, attest
    ok = json.loads(tools.hive_scope(
        {"action": "approval_resolve", "scope_id": root, "approval_id": aid, "status": "approved"},
        session_id="gov_pri",
    ))
    assert ok.get("ok") is True, ok
    replay = json.loads(tools.hive_scope(
        {"action": "approval_resolve", "scope_id": root, "approval_id": aid, "status": "approved"},
        session_id="gov_pri",
    ))
    assert replay.get("ok") is False and replay.get("error_code") == "already_resolved", replay

    # The audit row records the real approver role, not a hard-coded "owner".
    audit = conn.execute(
        "SELECT role, event_type FROM audit_chain WHERE args_sha256=? AND event_type LIKE 'approval%' ORDER BY seq DESC LIMIT 1",
        (hashlib_sha("git push origin main"),),
    ).fetchone()
    assert audit is not None and str(audit["role"]) == "owner" and str(audit["event_type"]) == "approval.host_resolve"


def test_t3_02_terminal_transitions_cannot_be_resurrected(gov_env):
    conn = gov_env["conn"]
    root = "sw-gov-t3b"
    _open_root(conn, root)

    rej = _enqueue(conn, root, "gov_worker", "git push --force origin main")
    r1 = bus.pending_action_resolve(conn, rej, status="rejected", actor_session="host-human", actor_role="owner")
    assert r1.get("ok") is True and str(r1.get("status")) == "rejected"
    r2 = bus.pending_action_resolve(conn, rej, status="approved", actor_session="host-human", actor_role="owner")
    assert r2.get("ok") is False and r2.get("error_code") == "already_resolved", r2
    assert str(_approval_row(conn, rej)["status"]) == "rejected"

    sha = hashlib_sha("gh release create v9 --notes hi")
    enq = bus.pending_action_enqueue(
        conn, root, actor_session="gov_worker", tool_name="terminal",
        args_json=json.dumps({"command": "gh release create v9 --notes hi"}), args_sha256=sha, tier=3, reason="release",
    )
    used = int(enq["id"])
    assert bus.pending_action_resolve(conn, used, status="approved", actor_session="host-human", actor_role="owner").get("ok") is True
    assert bus.approval_has_valid(conn, root, tool_name="terminal", args_sha256=sha, consume=True) is True
    assert str(_approval_row(conn, used)["status"]) == "consumed"
    again = bus.pending_action_resolve(conn, used, status="approved", actor_session="host-human", actor_role="owner")
    assert again.get("ok") is False and again.get("error_code") == "already_resolved", again
    assert bus.approval_has_valid(conn, root, tool_name="terminal", args_sha256=sha, consume=True) is False


def test_t3_03_approval_is_room_bound(gov_env):
    conn = gov_env["conn"]
    root = "sw-gov-t3room"
    other = "sw-gov-t3other"
    _open_root(conn, root)
    _open_root(conn, other)
    foreign = _enqueue(conn, other, "gov_worker")

    res = json.loads(tools.hive_scope(
        {"action": "approval_resolve", "scope_id": root, "approval_id": foreign, "status": "approved"},
        session_id="gov_pri",
    ))
    assert res.get("ok") is False and res.get("error_code") == "scope_mismatch", res
    assert str(_approval_row(conn, foreign)["status"]) == "pending"

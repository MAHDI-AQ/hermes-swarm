"""v25 LIFE fixes: per-step/per-scope verification gate, audited roster revival, idempotent submit replay.

Covers:
- LIFE-07 (P0): the independent-verification gate is evaluated per (scope_id, step_id), for pods as well as
  roots. A PASS recorded on one step never verifies another step, and a PASS in a child scope never
  verifies a writer step of the parent (or sibling) scope. Fixtures A-D reproduce the four oracle cases.
- LIFE-01 (P1): roster_upsert / roster_promote_spawn refuse retired -> live transitions unless an explicit
  revive path/flag is used, and always leave an audit_chain row plus an events row behind.
- LIFE-05 (P2): a replayed hive_submit with an identical payload on an already-done step returns the prior
  result (same message id) and does not append a second board message.
"""

from __future__ import annotations

import json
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
        return json.dumps({"ok": True, "subagent_id": f"sa-v25-{self._seq}"})


@pytest.fixture()
def life_env(tmp_path, monkeypatch):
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
    for sess in (
        "sess_a_root", "sess_a_pod", "sess_b_root", "sess_b_pod", "sess_c_root", "sess_c_pod",
        "sess_d_root", "sess_d_pod", "sess_l05",
    ):
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws}
    finally:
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
def _open_scope(conn, scope_id: str, owner: str, *, parent: str = "", root: str = "") -> None:
    bus.scope_open(
        conn,
        root_swarm_id=root or scope_id,
        parent_scope_id=parent or None,
        scope_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor=scope_id,
    )


def _writer_lane(
    conn,
    scope_id: str,
    *,
    session: str,
    name: str,
    evidence: bool = True,
    judge: str = "",
) -> int:
    """Create a coder lane that submits a delta; optionally with evidence and/or an independent PASS."""
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile="coder", parent_session=session)
    if judge:
        bus.roster_upsert(conn, scope_id, judge, role_name=f"verify-{name}", role_profile="verifier", parent_session=session)
    step_id = bus.step_create(conn, scope_id, name=name, role_profile="coder", lane_key=name)
    bus.step_claim_cas(conn, scope_id, session, role_name=name, lane_key=name, step_id=step_id)
    if evidence:
        bus.evidence_record(conn, scope_id, step_id, 1, session, "pytest -q", 0, git_tree_sha="")
    bus.step_submit(
        conn,
        scope_id,
        step_id,
        session,
        "done",
        summary=f"{name} implemented",
        files_changed=[f"src/{name}.py"],
        git_tree_sha="",
    )
    if judge:
        bus.verdict_record(conn, scope_id, step_id, 1, judge, "PASS", body=f"independent PASS for {name}")
    return step_id


def _close(session: str, scope_id: str, **extra) -> dict:
    payload = {"action": "close", "scope_id": scope_id, "summary": "closing", **extra}
    return json.loads(tools.hive_scope(payload, session_id=session))


def _blocking_ids(out: dict) -> set[int]:
    return {int(b.get("step_id") or 0) for b in (out.get("blocking_steps") or [])}


def _message_count(conn, scope_id: str) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (scope_id,)).fetchone()[0])


# ---------------------------------------------------------------------------
# LIFE-07 fixtures A-D
# ---------------------------------------------------------------------------
def test_life07_case_a_child_pass_does_not_verify_root_writer(life_env):
    conn = life_env["conn"]
    root, pod = "sw-v25-a", "sw-v25-a:pod"
    _open_scope(conn, root, "sess_a_root")
    root_step = _writer_lane(conn, root, session="w_a_root", name="api", evidence=False)
    _open_scope(conn, pod, "sess_a_pod", parent=root, root=root)
    pod_step = _writer_lane(conn, pod, session="w_a_pod", name="ui", evidence=True, judge="v_a_pod")

    # The pod's own step is fully verified, so the pod may close verified.
    pod_close = _close("sess_a_pod", pod)
    assert pod_close.get("ok") is True, pod_close
    assert pod_close.get("verified") is True, pod_close

    # Root's own step has a delta but no evidence and no verdict: the close-time gate fails closed ...
    gate = bus.gate_eval(conn, root, root_step, require_delta_evidence=True)
    assert gate["ok"] is False and gate["evidence_ok"] is False, gate
    step_gate = bus.step_qa_gate(conn, root, bus.step_get(conn, root, root_step))
    assert step_gate["applicable"] is True and step_gate["ok"] is False, step_gate

    # ... and the unrelated child PASS cannot launder it.
    qa = bus.scope_qa_gate(conn, root, include_descendants=True)
    assert qa["ok"] is False, qa
    assert any(b["scope_id"] == root and int(b["step_id"]) == root_step for b in qa["blocking_steps"]), qa
    assert all(int(b["step_id"]) != pod_step for b in qa["blocking_steps"]), qa

    root_close = _close("sess_a_root", root)
    assert root_close.get("ok") is False, root_close
    assert str(root_step) in json.dumps(root_close), root_close
    assert bus.scope_get(conn, root)["state"] == "open"


def test_life07_case_b_pod_with_unverified_delta_cannot_close_verified(life_env):
    conn = life_env["conn"]
    root, pod = "sw-v25-b", "sw-v25-b:pod"
    _open_scope(conn, root, "sess_b_root")
    root_step = _writer_lane(conn, root, session="w_b_root", name="api", evidence=False)
    _open_scope(conn, pod, "sess_b_pod", parent=root, root=root)
    pod_step = _writer_lane(conn, pod, session="w_b_pod", name="ui", evidence=False)

    pod_close = _close("sess_b_pod", pod)
    assert pod_close.get("ok") is False, pod_close
    assert pod_close.get("error_code") == "verification_gate", pod_close
    assert _blocking_ids(pod_close) == {pod_step}, pod_close
    assert bus.scope_get(conn, pod)["state"] == "open"

    qa_pod = bus.scope_qa_gate(conn, pod, include_descendants=False)
    assert qa_pod["ok"] is False and {b["step_id"] for b in qa_pod["blocking_steps"]} == {pod_step}, qa_pod

    root_close = _close("sess_b_root", root)
    assert root_close.get("ok") is False, root_close
    assert root_step in _blocking_ids(root_close) and pod_step in _blocking_ids(root_close), root_close


def test_life07_case_c_root_without_delta_still_blocks_on_child(life_env):
    conn = life_env["conn"]
    root, pod = "sw-v25-c", "sw-v25-c:pod"
    _open_scope(conn, root, "sess_c_root")
    _open_scope(conn, pod, "sess_c_pod", parent=root, root=root)
    pod_step = _writer_lane(conn, pod, session="w_c_pod", name="ui", evidence=False)

    pod_close = _close("sess_c_pod", pod)
    assert pod_close.get("ok") is False, pod_close
    assert _blocking_ids(pod_close) == {pod_step}, pod_close

    root_close = _close("sess_c_root", root)
    assert root_close.get("ok") is False, root_close
    assert pod_step in _blocking_ids(root_close), root_close
    assert bus.scope_get(conn, root)["state"] == "open"


def test_life07_case_d_verified_child_lets_clean_root_close(life_env):
    conn = life_env["conn"]
    root, pod = "sw-v25-d", "sw-v25-d:pod"
    _open_scope(conn, root, "sess_d_root")
    _open_scope(conn, pod, "sess_d_pod", parent=root, root=root)
    _writer_lane(conn, pod, session="w_d_pod", name="ui", evidence=True, judge="v_d_pod")

    pod_close = _close("sess_d_pod", pod)
    assert pod_close.get("ok") is True and pod_close.get("verified") is True, pod_close

    assert bus.scope_qa_gate(conn, root, include_descendants=True)["ok"] is True
    root_close = _close("sess_d_root", root)
    assert root_close.get("ok") is True and root_close.get("verified") is True, root_close
    assert bus.scope_get(conn, root)["state"] == "closed"


def test_life07_self_pass_does_not_count_as_verification(life_env):
    """A PASS produced by the step author never counts as independent verification; a judge PASS does."""
    conn = life_env["conn"]
    root = "sw-v25-self"
    _open_scope(conn, root, "sess_d_root")
    bus.roster_upsert(conn, root, "w_self", role_name="api", role_profile="coder", parent_session="sess_d_root")
    bus.roster_upsert(conn, root, "v_real", role_name="verify-api", role_profile="verifier", parent_session="sess_d_root")
    step_id = bus.step_create(conn, root, name="api", role_profile="coder", lane_key="api")
    bus.step_claim_cas(conn, root, "w_self", role_name="api", lane_key="api", step_id=step_id)
    bus.step_submit(conn, root, step_id, "w_self", "done", summary="api implemented", files_changed=["src/api.py"], git_tree_sha="")
    # A self-authored PASS artifact (bypassing verdict_record's guard on purpose) must not satisfy the gate.
    bus.artifact_add(conn, root, "w_self", "self-verdict", type_value="verdict", body="PASS self",
                     meta={"verdict": "PASS"}, step_id=step_id, attempt=1)
    gate = bus.step_qa_gate(conn, root, bus.step_get(conn, root, step_id))
    assert gate["applicable"] is True and gate["ok"] is False, gate
    assert gate["verdict_ok"] is False and gate["evidence_ok"] is False, gate

    out = _close("sess_d_root", root)
    assert out.get("ok") is False and _blocking_ids(out) == {step_id}, out

    # A non-self judge PASS for this attempt is the step-attributed alternative to exit=0 evidence.
    bus.verdict_record(conn, root, step_id, 1, "v_real", "PASS", body="independent PASS for api")
    gate_after = bus.step_qa_gate(conn, root, bus.step_get(conn, root, step_id))
    assert gate_after["ok"] is True and gate_after["judge_session"] == "v_real", gate_after
    assert _close("sess_d_root", root).get("ok") is True


# ---------------------------------------------------------------------------
# LIFE-01: audited roster revival
# ---------------------------------------------------------------------------
def test_life01_roster_writers_refuse_unretire_and_audit(life_env):
    conn = life_env["conn"]
    sid = "sw-v25-l01"
    _open_scope(conn, sid, "sess_a_root")
    bus.roster_upsert(conn, sid, "cs_lane", role_name="lane", role_profile="coder", parent_session="sess_a_root")
    assert bus.roster_upsert(conn, sid, "cs_lane", state="retired")["state"] == "retired"

    def _audit(n_type: str, decision: str = "") -> int:
        sql = "SELECT COUNT(*) FROM audit_chain WHERE scope_id=? AND event_type=?"
        params = [sid, n_type]
        if decision:
            sql += " AND decision=?"
            params.append(decision)
        return int(conn.execute(sql, tuple(params)).fetchone()[0])

    def _events(n_type: str) -> int:
        return len(bus.events_since(conn, scope_id=sid, event_type=n_type))

    # 1. Plain upsert back to active is refused at the storage layer and stays retired.
    refused = bus.roster_upsert(conn, sid, "cs_lane", state="active")
    assert refused.get("revive_refused") is True and refused.get("ok") is False, refused
    assert bus.member_row(conn, sid, "cs_lane")["state"] == "retired"
    assert _audit("roster_revive_refused", "deny") == 1
    assert _events("roster_revive_refused") == 1

    # 2. promote_spawn on the same retired row is refused and audited too.
    promoted = bus.roster_promote_spawn(conn, sid, "placeholder-l01", "cs_lane")
    assert isinstance(promoted, dict) and promoted.get("ok") is False, promoted
    assert bus.member_row(conn, sid, "cs_lane")["state"] == "retired"
    assert _audit("roster_revive_refused", "deny") == 2
    assert _events("roster_revive_refused") == 2

    # 3. Explicit revive flag is the sanctioned path: it transitions and leaves an allow audit + event.
    revived = bus.roster_upsert(conn, sid, "cs_lane", state="active", allow_revive=True)
    assert revived["state"] == "active"
    assert _audit("roster_revived", "allow") == 1
    assert _events("roster_revived") == 1

    # 4. roster_revive itself remains the canonical path for another retired lane.
    bus.roster_upsert(conn, sid, "cs_lane2", role_name="lane2", role_profile="coder", parent_session="sess_a_root")
    bus.roster_upsert(conn, sid, "cs_lane2", state="retired")
    rev = bus.roster_revive(conn, sid, "cs_lane2", reason="warm revive")
    assert rev["ok"] is True and rev["state"] == "waiting", rev
    assert _audit("roster_revived", "allow") == 2
    assert _events("roster_revived") == 2


# ---------------------------------------------------------------------------
# LIFE-05: idempotent submit replay
# ---------------------------------------------------------------------------
def test_life05_submit_replay_is_idempotent(life_env):
    conn = life_env["conn"]
    sid = "sw-v25-l05"
    _open_scope(conn, sid, "sess_l05")
    bus.roster_upsert(conn, sid, "w_l05", role_name="lane", role_profile="coder", parent_session="sess_l05")
    step_id = bus.step_create(conn, sid, name="lane", role_profile="coder", lane_key="lane")
    bus.step_claim_cas(conn, sid, "w_l05", role_name="lane", lane_key="lane", step_id=step_id)
    bus.evidence_record(conn, sid, step_id, 1, "w_l05", "pytest -q", 0, git_tree_sha="")
    init.mark_swarm_opt_in("w_l05")

    args = {
        "scope_id": sid,
        "step_id": step_id,
        "outcome": "done",
        "summary": "lane complete",
        "files": ["src/app.py"],
    }
    before = _message_count(conn, sid)
    first = json.loads(tools.hive_submit(dict(args), session_id="w_l05"))
    assert first.get("ok") is True, first
    after_first = _message_count(conn, sid)
    assert after_first == before + 1, (before, after_first)
    deltas_first = int(conn.execute(
        "SELECT COUNT(*) FROM artifacts WHERE scope_id=? AND step_id=? AND type='delta'", (sid, step_id)
    ).fetchone()[0])

    second = json.loads(tools.hive_submit(dict(args), session_id="w_l05"))
    assert second.get("ok") is True, second
    assert second.get("idempotent_replay") is True, second
    assert second.get("message_id") == first.get("message_id"), (first, second)
    assert _message_count(conn, sid) == after_first, "replayed submit must not append a second board message"
    deltas_second = int(conn.execute(
        "SELECT COUNT(*) FROM artifacts WHERE scope_id=? AND step_id=? AND type='delta'", (sid, step_id)
    ).fetchone()[0])
    assert deltas_second == deltas_first

    # A genuinely distinct submission is still appended (append-only log preserved).
    third = json.loads(tools.hive_submit({**args, "summary": "lane complete with follow-up"}, session_id="w_l05"))
    assert third.get("ok") is True and not third.get("idempotent_replay"), third
    assert _message_count(conn, sid) == after_first + 1

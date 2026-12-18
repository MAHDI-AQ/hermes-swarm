"""v27 Wave 4B — first-class CLI & human steering UX.

What is pinned here:

* **UX-01** — friendly copy: phases read as badges, rounds replace "epoch", messages carry
  short ``#id`` badges and human kind labels.
* **UX-02** — ``/swarm <goal>`` prints progressive phase lines instead of one opaque line.
* **UX-03** — ``/swarm-goal <new goal>`` on a running swarm is a true mid-flight course
  correction (vision anchor rewritten, unstarted work cancelled, completed work kept, one
  pinned ``[Course Correction]`` steer, @coordinator/lane wakes) and only opens a campaign
  when ``--rounds``/``--campaign`` is asked for (deduped per scope).
* **UX-05** — full terminal parity: reply/approve/reject/fork/retire/nudge/pin/pod, with
  zero "open the Desktop" dead ends in command copy.
* **UX-06** — a plain chat reply settles the single ``needs_you`` question through Primary.
* **UX-09** — the close summary names changed paths, passed checks, cost/time and the
  undo/export hints.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from _kit import load as _kit_load

commands = _kit_load("commands")


class _Ctx:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.prompt_sections: dict[str, Any] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict[str, Any]]] = []
        self.dispatch_tool: Any = None

    def inject_message(self, content: str, *, session_key: str = "") -> bool:
        self.injected.append((session_key, content))
        return True

    def register_tool(self, name: str, toolset: str, schema: Any, handler: Any, **_: Any) -> None:
        self.tools[name] = handler

    def register_hook(self, name: str, handler: Any) -> None:
        self.hooks[name] = handler

    def register_command(self, name: str, handler: Any, **kw: Any) -> None:
        self.commands[name] = {"fn": handler, **kw}

    def register_system_prompt_section(self, name: str, fn: Any, **_: Any) -> None:
        self.prompt_sections[name] = fn

    def register_middleware(self, *_: Any, **__: Any) -> None:
        pass

    def register_gateway_router(self, *_: Any, **__: Any) -> None:
        pass

    def register_skill(self, *_: Any, **__: Any) -> None:
        pass


def _reset_session_maps(rs: Any) -> None:
    with rs._OPT_IN_LOCK:
        for attr in (
            "_SWARM_OPT_IN_SESSIONS",
            "_SLASH_OPT_IN_SESSIONS",
            "_SWARM_DISCOVERY_SESSIONS",
            "_OPT_OUT_SESSIONS",
            "_OPT_OUT_HYDRATED",
            "_STICKY_PROMPT_MODE",
            "_TURN_STATUS_ONLY_SESSIONS",
            "_DYN_REMINDER_SENT",
        ):
            cache = getattr(rs, attr, None)
            if cache is not None:
                cache.clear()
        rs._SUSPENDED_SCOPES.clear()
    with rs._ROLE_HINT_LOCK:
        rs._ROLE_HINT_QUEUE.clear()
    with rs._REARM_LOCK:
        rs._REARM.clear()


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text("plugins:\n  enabled:\n    - hermes-swarm\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in ("HERMES_SWARM_BUS_DB", "HERMES_SWARM_BUS_ROOT", "HERMES_SWARM_DB_PATH"):
        monkeypatch.delenv(var, raising=False)

    init = _kit_load("__init__")
    bus = _kit_load("bus")
    tools = _kit_load("tools")
    rs = _kit_load("runtime_state")
    _reset_session_maps(rs)

    ctx = _Ctx()

    def _dispatch_tool(name: str, args: dict[str, Any], session_id: str = "", **kw: Any) -> str:
        ctx.dispatched.append((name, dict(args)))
        fn = getattr(tools, name, None)
        if not callable(fn):
            raise RuntimeError(f"no tool {name}")
        return fn(args, session_id=session_id, **kw)

    ctx.dispatch_tool = _dispatch_tool
    init.register(ctx)
    return {"home": home, "ctx": ctx, "init": init, "bus": bus, "tools": tools, "rs": rs}


def _open(env: dict[str, Any], sid: str, scope_id: str, goal: str = "Add a settings page with tests") -> str:
    env["init"].mark_swarm_opt_in(sid)
    out = env["tools"].hive_scope(
        {"action": "open", "scope_id": scope_id, "goal": goal}, session_id=sid
    )
    data = json.loads(out) if isinstance(out, str) else out
    assert data.get("ok") is True, data
    return data["scope_id"]


def _conn_for(env: dict[str, Any], sid: str) -> Any:
    return env["bus"].connect(env["bus"].db_path_for_owner(sid))


def _swarm(env: dict[str, Any]) -> Any:
    return env["ctx"].commands["swarm"]["fn"]


# ── UX-01: friendly rounds and badges ────────────────────────────────────────


def test_rounds_replace_epochs_and_phases_become_badges():
    labels = commands._labels_mod()
    assert labels is not None, "the board label helpers must be importable"
    assert labels._round_phrase(2, 5) == "Round 2 of 5"
    assert labels._round_phrase(3, 0) == "Round 3 · open-ended"
    assert "Round 2" in labels._round_line({"current_epoch": 2, "max_epochs": 5, "state": "active"})
    assert "epoch" not in labels._round_line({"current_epoch": 2, "max_epochs": 5, "state": "active"}).lower()
    assert labels._phase_badge("running").endswith("running")
    assert labels._phase_badge("finished").endswith("finished")
    assert labels._message_badge("need_decision") == "Ask"
    assert labels._message_badge("steer") == "Steer"
    assert labels._message_badge("verdict") == "Review"
    assert labels._ref_badge(12) == "#12"
    assert labels._ref_badge("#7") == "#7"
    assert labels._ref_badge("sw-abc") == ""
    assert labels._duration_text(201) == "3m 21s"
    assert labels._duration_text(48) == "48s"


def test_status_shows_a_friendly_round_line(env):
    text = commands._render_digest(
        {
            "ok": True,
            "state": "open",
            "goal_preview": "Add a settings page with tests",
            "counts": {"done": 1},
            "steps_total": 3,
            "member_counts": {"active": 1},
            "campaign": {"current_epoch": 2, "max_epochs": 5, "state": "active"},
        }
    )
    assert "Round      2 of 5 · running" in text, text
    assert "epoch" not in text.lower(), text


# ── UX-05: help & verb parsing ───────────────────────────────────────────────


def test_help_advertises_the_cli_steering_verbs_within_budget(env):
    usage = _swarm(env)("help")
    for line in (
        "/swarm <goal>",
        "/swarm status",
        "/swarm reply",
        "/swarm approve",
        "/swarm reject",
        "/swarm nudge",
        "/swarm retire",
        "/swarm pod",
        "/swarm pin",
        "/swarm fork",
        "/swarm pause",
        "/swarm resume",
        "/swarm stop",
    ):
        assert line in usage, f"help must show {line!r}:\n{usage}"
    assert usage.count("\n") <= 14, f"help is a wall again:\n{usage}"
    # Advanced spellings stay unadvertised, exactly like the lifecycle aliases.
    for legacy in ("/swarm-goal", "/swarm-pause", "/swarm-resume", "/swarm-replay", "/swarm-status"):
        assert legacy not in usage, usage
    assert "Desktop" not in usage, usage


def test_steering_verbs_only_win_when_the_shape_names_a_target():
    assert commands._ux_rest("reply #12 keep 3.10") == ("reply", "#12 keep 3.10")
    assert commands._ux_rest("reply @coder keep going") == ("reply", "@coder keep going")
    assert commands._ux_rest("reply yes, ship it") == ("reply", "yes, ship it")
    assert commands._ux_rest("approve #4") == ("approve", "#4")
    assert commands._ux_rest("reject 4 too risky") == ("reject", "4 too risky")
    assert commands._ux_rest("nudge @coder") == ("nudge", "@coder")
    assert commands._ux_rest("retire @coder stale lane") == ("retire", "@coder stale lane")
    assert commands._ux_rest("pin sw-abc123") == ("pin", "sw-abc123")
    assert commands._ux_rest("pin --unpin") == ("pin", "--unpin")
    assert commands._ux_rest("pod pause ingest") == ("pod", "pause ingest")
    assert commands._ux_rest("fork 42 keep the parser") == ("fork", "42 keep the parser")
    # Real goals that merely start with one of the words stay goals.
    assert commands._ux_rest("fork the API into two services") is None
    assert commands._ux_rest("retire the legacy endpoint") is None
    assert commands._ux_rest("pin the header to the top") is None
    assert commands._ux_rest("pod the app for shipping") is None
    assert commands._ux_rest("add a settings page with tests") is None


def test_no_desktop_dead_ends_remain_in_command_copy(env):
    sid = "sess_w4b_copy"
    _open(env, sid, "sw-w4b-copy", goal="Ship the release notes")
    env["tools"].hive_post(
        {"kind": "need_decision", "to": "human", "message": "Should we drop Python 3.10?"},
        session_id=sid,
    )
    status = _swarm(env)("status", session_id=sid)
    history = _swarm(env)("history", session_id=sid)
    paused = _swarm(env)("pause", session_id=sid)
    for label, text in (("status", status), ("history", history), ("pause", paused)):
        assert "Desktop" not in text, f"{label} still points at the Desktop:\n{text}"
        assert "Swarm panel" not in text, f"{label} still points at the Swarm panel:\n{text}"


# ── UX-02: progressive launch lines ─────────────────────────────────────────


class _LaunchCtx:
    def __init__(self, payload: dict[str, Any], cwd: str = "") -> None:
        self.payload = payload
        self.cwd = cwd
        self.injected: list[str] = []

    def session_cwd(self) -> str:
        return self.cwd

    def dispatch_tool(self, name: str, args: dict[str, Any], session_id: str = "", **_: Any) -> str:
        return json.dumps(self.payload)

    def inject_message(self, content: str, *, session_key: str = "") -> bool:
        self.injected.append(content)
        return True


def test_launch_prints_progressive_phase_lines(tmp_path):
    payload = {
        "ok": True,
        "scope_id": "sw-live",
        "profile": {"profile": "P5", "seats": 5},
        "team": {"lanes": ["coordinator", "coder-1", "verifier"], "judges": ["verifier"]},
        "preflight": {"has_git": True, "has_test_suite": True, "runners": ["pytest", "ruff"]},
        "plan": {"planned": True, "created_step_ids": [1, 2, 3]},
        "dispatch": {"ok": True},
    }
    ctx = _LaunchCtx(payload, cwd=str(tmp_path))
    out = commands._launch_swarm(ctx, "add a settings page with tests", inject_key="k1", owner_id="s1")
    assert "launch queued" in out.lower(), out
    lines = out.splitlines()
    assert lines[0].startswith("hermes-swarm: swarm launch queued — Primary is deciding topology"), out
    joined = "\n".join(lines)
    for expected in (
        "✓ Goal understood",
        "✓ Workspace facts",
        "files",
        "● Delivered to Primary",
        "hive_scope(action='launch'",
        "/swarm status",
    ):
        assert expected in joined, f"missing {expected!r}:\n{out}"
    # Primary receives the goal + factual workspace snapshot and initiates the structured launch.
    assert ctx.injected and "add a settings page with tests" in ctx.injected[-1]
    assert "<workspace_facts>" in ctx.injected[-1] and "needs_coordinator" in ctx.injected[-1]
    assert "already launched" not in ctx.injected[-1]


# ── UX-06 / UX-05: reply resolves needs_you ─────────────────────────────────


def test_status_and_reply_survive_a_broken_board_builder(env, monkeypatch):
    """A board render failure must never make the CLI claim nothing is waiting."""
    sid = "sess_w4b_board_down"
    _open(env, sid, "sw-w4b-board-down", goal="Ship the release notes")
    _post_decision(env, sid, "Postgres or SQLite?")

    def _boom() -> Any:
        raise RuntimeError("board builder unavailable")

    monkeypatch.setattr(commands, "_board_mod", _boom)
    digest = _swarm(env)("status", session_id=sid)
    assert "1 decision" in digest and "Postgres or SQLite" in digest, digest
    resolved = _swarm(env)("reply SQLite, keep it simple", session_id=sid)
    assert "Decision answered" in resolved, resolved
    assert "nothing right now" in _swarm(env)("status", session_id=sid)


def _post_decision(env: dict[str, Any], sid: str, question: str) -> dict[str, Any]:
    out = env["tools"].hive_post(
        {"kind": "need_decision", "to": "human", "message": question}, session_id=sid
    )
    data = json.loads(out) if isinstance(out, str) else out
    assert data.get("ok") is True, data
    return data


def test_plain_reply_resolves_the_single_needs_you(env):
    sid = "sess_w4b_plain"
    _open(env, sid, "sw-w4b-plain", goal="Ship the release notes")
    posted = _post_decision(env, sid, "Should we drop Python 3.10 before the release?")

    res = commands.resolve_needs_you(sid, "Keep 3.10 for now, ship the notes.")
    assert res.get("ok") is True, res
    assert res.get("message_id") == posted.get("message_id")
    assert "nothing right now" in _swarm(env)("status", session_id=sid)

    # Repeating the plain reply must not invent a second answer.
    again = commands.resolve_needs_you(sid, "Keep 3.10.")
    assert again.get("ok") is False and again.get("error_code") == "nothing_waiting", again


def test_plain_reply_lists_ambiguity_and_routes_approvals(env):
    sid = "sess_w4b_ambiguous"
    scope_id = _open(env, sid, "sw-w4b-ambiguous", goal="Ship the release notes")
    _post_decision(env, sid, "Postgres or SQLite?")
    _post_decision(env, sid, "Drop 3.10 support?")

    ambiguous = commands.resolve_needs_you(sid, "Either is fine")
    assert ambiguous.get("ok") is False and ambiguous.get("error_code") == "ambiguous", ambiguous
    assert "#" in str(ambiguous.get("summary")), ambiguous

    conn = _conn_for(env, sid)
    try:
        conn.execute("UPDATE messages SET resolved_ts=? WHERE scope_id=? AND kind='need_decision'", (time.time(), scope_id))
        conn.execute(
            "INSERT INTO pending_external_actions "
            "(scope_id, epoch_num, actor_session, tool_name, args_json, args_sha256, tier, reason, status, created_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, 1, sid, "terminal", json.dumps({"command": "git push origin main"}), "a" * 64, 3, "push to main", "pending", time.time()),
        )
        conn.commit()
    finally:
        conn.close()

    approvals = commands.resolve_needs_you(sid, "ok")
    assert approvals.get("ok") is False and approvals.get("error_code") == "approval_pending", approvals
    assert "/swarm approve #" in str(approvals.get("summary")), approvals


def test_reply_by_id_answers_and_reply_at_lane_steers(env):
    sid = "sess_w4b_reply"
    scope_id = _open(env, sid, "sw-w4b-reply", goal="Ship the release notes")
    posted = _post_decision(env, sid, "Postgres or SQLite?")

    out = _swarm(env)(f"reply #{posted['message_id']} SQLite, keep it simple", session_id=sid)
    assert "Decision answered" in out, out
    assert "#" in out and "SQLite" in out, out

    conn = _conn_for(env, sid)
    try:
        env["bus"].roster_upsert(conn, scope_id, "child-w4b-coder", role_name="coder", state="waiting")
        conn.commit()
    finally:
        conn.close()

    steered = _swarm(env)("reply @coder take the smaller diff", session_id=sid)
    assert "Sent to @coder" in steered, steered
    assert "/swarm status" in steered, steered
    conn = _conn_for(env, sid)
    try:
        rows = conn.execute(
            "SELECT kind, body, to_session FROM messages WHERE scope_id=? AND kind='steer' ORDER BY id DESC LIMIT 1",
            (scope_id,),
        ).fetchall()
    finally:
        conn.close()
    assert rows and rows[0][2] == "child-w4b-coder", rows
    assert "smaller diff" in rows[0][1], rows


def test_pod_pause_resume_and_lane_retire_from_the_cli(env):
    sid = "sess_w4b_pod"
    scope_id = _open(env, sid, "sw-w4b-pod", goal="Ship the ingest pipeline")
    conn = _conn_for(env, sid)
    try:
        env["bus"].roster_upsert(conn, scope_id, "child-w4b-pod", role_name="ingest", state="active")
        conn.commit()
    finally:
        conn.close()

    paused = _swarm(env)("pod pause ingest", session_id=sid)
    assert "Pod paused · ingest" in paused, paused
    conn = _conn_for(env, sid)
    try:
        row = conn.execute("SELECT paused_pods_json FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    finally:
        conn.close()
    assert "ingest" in json.loads(row[0] or "[]"), row

    listed = _swarm(env)("pod list", session_id=sid)
    assert "ingest" in listed, listed

    resumed = _swarm(env)("pod resume ingest", session_id=sid)
    assert "Pod resumed · ingest" in resumed, resumed

    retired = _swarm(env)("retire @ingest stale lane", session_id=sid)
    assert "Retired · @ingest" in retired, retired
    conn = _conn_for(env, sid)
    try:
        state = conn.execute(
            "SELECT state FROM roster WHERE scope_id=? AND child_session=?", (scope_id, "child-w4b-pod")
        ).fetchone()[0]
    finally:
        conn.close()
    assert state == "retired", state


def test_pin_keeps_the_current_swarm_in_history(env):
    sid = "sess_w4b_pin"
    scope_id = _open(env, sid, "sw-w4b-pin", goal="Ship the release notes")
    out = _swarm(env)("pin", session_id=sid)
    assert "Pinned" in out and scope_id in out, out
    row = env["bus"].catalog_get(scope_id)
    assert isinstance(row, dict) and row.get("pinned") is True, row

    unpinned = _swarm(env)("pin --unpin", session_id=sid)
    assert "Unpinned" in unpinned, unpinned
    assert env["bus"].catalog_get(scope_id).get("pinned") is False


# ── UX-05: Tier-3 approvals from the terminal ───────────────────────────────

def _seed_approval(env: dict[str, Any], sid: str, scope_id: str) -> int:
    conn = _conn_for(env, sid)
    try:
        cur = conn.execute(
            "INSERT INTO pending_external_actions "
            "(scope_id, epoch_num, actor_session, tool_name, args_json, args_sha256, tier, reason, status, created_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, 1, "child-w4b-coder", "terminal", json.dumps({"command": "git push origin main"}), "b" * 64, 3, "push to main", "pending", time.time()),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def test_approve_and_reject_resolve_tier3_actions(env):
    sid = "sess_w4b_approve"
    scope_id = _open(env, sid, "sw-w4b-approve", goal="Ship the release notes")
    aid = _seed_approval(env, sid, scope_id)

    out = _swarm(env)(f"approve #{aid}", session_id=sid)
    assert "Approval granted" in out, out
    assert "git push origin main" in out or "push to main" in out, out

    conn = _conn_for(env, sid)
    try:
        row = conn.execute("SELECT status FROM pending_external_actions WHERE id=?", (aid,)).fetchone()
        receipt = env["bus"].host_approval_receipt(conn, scope_id, aid)
    finally:
        conn.close()
    assert row[0] == "approved", row
    assert receipt and receipt.get("actor_session") == "host-cli-operator", receipt

    reject_id = _seed_approval(env, sid, scope_id)
    rejected = _swarm(env)(f"reject #{reject_id} not on main yet", session_id=sid)
    assert "Approval refused" in rejected, rejected
    conn = _conn_for(env, sid)
    try:
        assert conn.execute(
            "SELECT status FROM pending_external_actions WHERE id=?", (reject_id,)
        ).fetchone()[0] == "rejected"
    finally:
        conn.close()


def test_approve_refuses_a_chat_that_does_not_own_the_swarm(env):
    owner, intruder = "sess_w4b_owner", "sess_w4b_intruder"
    scope_id = _open(env, owner, "sw-w4b-owner", goal="Ship the release notes")
    aid = _seed_approval(env, owner, scope_id)

    # The intruder has no swarm of their own, so the command cannot even reach the approval.
    out = _swarm(env)(f"approve #{aid}", session_id=intruder)
    assert "No swarm is running" in out, out
    conn = _conn_for(env, owner)
    try:
        assert conn.execute(
            "SELECT status FROM pending_external_actions WHERE id=?", (aid,)
        ).fetchone()[0] == "pending"
    finally:
        conn.close()


# ── UX-03: true mid-flight course correction ────────────────────────────────


def _seed_steps(env: dict[str, Any], sid: str, scope_id: str) -> tuple[int, list[int]]:
    conn = _conn_for(env, sid)
    bus = env["bus"]
    try:
        done = int(bus.step_create(conn, scope_id, "landing-page", role_profile="coder", work_packet={"objective": "landing page"}))
        pending = [
            int(bus.step_create(conn, scope_id, f"pending-{i}", role_profile="coder", work_packet={"objective": f"pending {i}"}))
            for i in range(2)
        ]
        bus.step_mark_done(conn, scope_id, done, "done")
        conn.commit()
        return done, pending
    finally:
        conn.close()


def test_course_correction_reaims_in_place_and_keeps_finished_work(env):
    sid = "sess_w4b_course"
    scope_id = _open(env, sid, "sw-w4b-course", goal="Ship the old checkout flow")
    done_id, pending_ids = _seed_steps(env, sid, scope_id)

    handler = commands._make_swarm_goal_handler(env["ctx"])
    out = handler("Ship the new onboarding flow with a tour", session_id=sid)
    assert "Course corrected" in out, out
    assert "Ship the new onboarding flow" in out, out
    assert "kept" in out.lower() and "replanned" in out.lower(), out
    assert not [d for d in env["ctx"].dispatched if d[1].get("action") == "campaign_open"], (
        "changing the goal must not open a campaign on its own"
    )

    conn = _conn_for(env, sid)
    try:
        anchor = json.loads(conn.execute("SELECT vision_anchor_json FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()[0])
        statuses = {
            int(r["step_id"]): str(r["status"])
            for r in conn.execute("SELECT step_id, status FROM steps WHERE scope_id=?", (scope_id,)).fetchall()
        }
        steer = conn.execute(
            "SELECT body, pinned, urgency FROM messages WHERE scope_id=? AND kind='steer' ORDER BY id DESC LIMIT 1",
            (scope_id,),
        ).fetchone()
    finally:
        conn.close()

    assert anchor["goal"] == "Ship the new onboarding flow with a tour", anchor
    assert anchor["previous_goal"] == "Ship the old checkout flow", anchor
    assert anchor["replan_requested"] is True, anchor
    assert statuses[done_id] == "done", statuses
    assert all(statuses[pid] == "skipped" for pid in pending_ids), statuses
    assert steer is not None and "[Course Correction]" in steer["body"], steer
    assert int(steer["pinned"]) == 1 and str(steer["urgency"]) == "blocking", steer


def test_course_correction_opens_and_dedupes_a_campaign_only_with_rounds(env):
    sid = "sess_w4b_rounds"
    _open(env, sid, "sw-w4b-rounds", goal="Ship the old checkout flow")
    _seed_steps(env, sid, "sw-w4b-rounds")

    handler = commands._make_swarm_goal_handler(env["ctx"])
    first = handler("--rounds 3 Keep improving the onboarding flow", session_id=sid)
    assert "Course corrected" in first and "campaign" in first.lower(), first
    opened = [d for d in env["ctx"].dispatched if d[1].get("action") == "campaign_open"]
    assert opened and opened[-1][1]["max_epochs"] == 3, opened

    second = handler("--rounds 3 Keep improving the onboarding flow", session_id=sid)
    assert "already running" in second, second
    assert len([d for d in env["ctx"].dispatched if d[1].get("action") == "campaign_open"]) == 1, env["ctx"].dispatched


def test_swarm_goal_without_a_running_swarm_still_opens_a_campaign(env):
    handler = commands._make_swarm_goal_handler(env["ctx"])
    out = handler("ship a nightly maintenance loop", session_id="sess_w4b_cold_goal")
    assert "campaign" in out.lower(), out


# ── UX-09: rich close summary ───────────────────────────────────────────────


def _receipt() -> dict[str, Any]:
    return {
        "goal": "Add a settings page with tests",
        "git": {
            "base_sha": "a" * 40,
            "landed_sha": "b" * 40,
            "files": [
                {"path": "src/app/settings.py", "added": 42, "deleted": 3},
                {"path": "tests/test_settings.py", "added": 61, "deleted": 0},
            ],
        },
        "checks": [
            {"cmd": "pytest -q", "exit_code": 0},
            {"cmd": "ruff check .", "exit_code": 0},
        ],
        "verdicts": [{"verdict": "PASS"}],
        "cost": {"cost_usd": 0.42, "tokens": 1200},
        "elapsed_s": 201.0,
    }


def test_summarize_completion_names_paths_checks_cost_and_hints():
    summary = commands._scope_lifecycle_mod().summarize_completion(_receipt(), verified=True)
    assert summary["changed_total"] == 2
    assert [p["path"] for p in summary["changed_paths"]][0] == "tests/test_settings.py"
    assert summary["checks_passed"] == 2 and summary["checks_failed"] == 0
    assert summary["cost_usd"] == pytest.approx(0.42)
    assert summary["elapsed_s"] == pytest.approx(201.0)
    assert "/swarm undo" in summary["undo_hint"]
    assert "/swarm export" in summary["export_hint"]


def test_swarm_stop_renders_the_rich_close_summary(env):
    sid = "sess_w4b_close"
    _open(env, sid, "sw-w4b-close", goal="Add a settings page with tests")
    summary = commands._scope_lifecycle_mod().summarize_completion(_receipt(), verified=True)
    text = commands._render_close_summary({"ok": True, "close_summary": summary})
    for expected in (
        "Swarm stopped — verified ✓",
        "Add a settings page with tests",
        "2 files",
        "settings.py (+42 −3)",
        "2 passed",
        "pytest -q",
        "$0.42",
        "3m 21s",
        "/swarm undo",
        "/swarm export",
        "/swarm <goal> starts a new one",
    ):
        assert expected in text, f"missing {expected!r}:\n{text}"


def test_stop_command_still_ends_the_swarm(env):
    sid = "sess_w4b_stop"
    scope_id = _open(env, sid, "sw-w4b-stop", goal="Add a settings page with tests")
    out = _swarm(env)("stop", session_id=sid)
    assert "stopped" in out.lower(), out
    assert "/swarm <goal>" in out, out
    conn = _conn_for(env, sid)
    try:
        state = conn.execute("SELECT state FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()[0]
    finally:
        conn.close()
    assert state == "closed"

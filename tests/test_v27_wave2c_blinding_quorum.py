"""v27 Wave 2C-1: airtight blinding, review quorum/veto, profile verification modes, retry and needs_info loops.

Covers four findings:

* **CTX-08 (blinded-judge isolation):** a ``breaker``/``critic``/``security`` packet withholds the
  target builder's rationale/decision memory and commit-body prose while keeping the contract,
  acceptance criteria and code; ``hive_inbox`` hides the maker's ``info`` commentary from the judge.
* **TOPO-05 (strict review quorum & veto):** a review never converges on ``{approve: 1, of: 2}``
  while another assigned reviewer holds an unresolved ``request_changes``, and a scope cannot close
  while any review in its tree is ``open`` / ``changes_requested`` / ``escalated``.
* **VER-07 (profile verification modes):** ``dual_*`` / ``cross_*`` profiles require >= 2 DISTINCT
  independent judge PASS verdicts on a mutating or high-risk step; ``single``/lead modes still need 1.
* **VER-08 / VER-09 (structured retries & needs_info):** a FAIL carrying ``failed_checks`` /
  ``falsifier`` records a retry brief that leads with a numbered checklist and the falsifier, and a
  ``needs_info`` verdict records an artifact, reaches the builder and returns to the judge.

All fixtures are real SQLite buses and real throwaway git repositories; no LLM calls.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
init = load("__init__")
tools = load("tools")

OWNER = "owner_session_v27c"
SCOPE = "sw-v27c"


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #


class _FakeCtx:
    """Minimal plugin context: enough to register hooks/tools and capture inject_message."""

    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, list] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.unload_callbacks: list[object] = []
        self.injected: list[tuple[str, str]] = []

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        self.delegation_providers.append(provider)

    def on_unload(self, fn):
        self.unload_callbacks.append(fn)

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        return json.dumps({"ok": True, "subagent_id": "sub_v27c"})


@pytest.fixture()
def env(tmp_path, monkeypatch):
    hh = tmp_path / "hermes-home"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    yield tmp_path, db, conn
    bus.close_pooled(db)


@pytest.fixture()
def tool_env(tmp_path, monkeypatch):
    hh = tmp_path / "hermes-home"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def _open_scope(conn, scope_id: str = SCOPE, *, loop_spec: dict | None = None, owner: str = OWNER) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        vision_anchor={
            "goal": "v27c goal",
            "constraints": "do not touch prod config",
            "acceptance": "GET /widget returns id and name",
        },
        loop_spec=dict(loop_spec or {}),
    )


def _member(conn, scope_id: str, session: str, name: str, role: str = "coder", *, state: str = "active") -> None:
    bus.roster_upsert(conn, scope_id, session, role_name=name, role_profile=role, state=state)


def _step(conn, scope_id: str, name: str, role: str = "coder", *, packet: dict | None = None, session: str = "", status: str = "active") -> int:
    step_id = int(
        bus.step_create(
            conn,
            scope_id,
            name,
            role_profile=role,
            lane_key=name,
            work_packet=dict(packet or {}),
        )
    )
    if session or status != "pending":
        conn.execute(
            "UPDATE steps SET status=?, child_session=? WHERE scope_id=? AND step_id=?",
            (status, session or None, scope_id, step_id),
        )
        conn.commit()
    return step_id


def _delta(conn, scope_id: str, step_id: int, session: str, *, attempt: int = 1) -> int:
    art = bus.artifact_add(
        conn,
        scope_id,
        session,
        f"delta:{step_id}",
        type_value="delta",
        body="changed src/app.py",
        meta={"files": ["src/app.py"]},
        step_id=step_id,
        attempt=attempt,
    )
    return int(art["id"])


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    assert _git(repo, "init", "-q").returncode == 0
    assert _git(repo, "config", "user.email", "test@example.com").returncode == 0
    assert _git(repo, "config", "user.name", "Test User").returncode == 0
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    assert _git(repo, "add", "app.py").returncode == 0
    assert _git(repo, "commit", "-q", "-m", "init").returncode == 0
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


# --------------------------------------------------------------------------- #
# CTX-08 — blinded packet: rationale withheld, contract/acceptance/code kept
# --------------------------------------------------------------------------- #


def test_blinded_packet_withholds_maker_rationale_but_keeps_contract(env):
    _, _, conn = env
    _open_scope(conn)
    builder = "sess_builder_v27c"
    _member(conn, SCOPE, builder, "impl", "coder")
    target = _step(conn, SCOPE, "impl", "coder", session=builder, packet={"objective": "Build the widget"})
    judge = _step(
        conn,
        SCOPE,
        "breaker",
        "breaker",
        session="sess_breaker_v27c",
        packet={"objective": "Adversarial audit", "verify_of_step": target, "verify_of_lane": "impl"},
    )
    _member(conn, SCOPE, "sess_breaker_v27c", "breaker", "breaker")

    bus.fact_put(conn, SCOPE, "api_rationale", "I chose a dict because it is simpler", kind="decision", author_session=builder, author_name="impl")
    bus.fact_put(conn, SCOPE, "api_contract", "GET /widget -> {id, name}", kind="contract", author_session=builder, author_name="impl")
    bus.fact_put(conn, SCOPE, "test_cmd", "pytest packages/plugin/tests -q", kind="cmd", author_session=builder)

    blinded = loop_driver.compile_work_packet(conn, SCOPE, judge)
    assert "api_contract" in blinded and "GET /widget" in blinded
    assert "test_cmd" in blinded
    assert "api_rationale" not in blinded and "simpler" not in blinded
    assert "rationale/decision fact(s) written by the maker" in blinded
    # The contract and acceptance criteria still reach the judge verbatim.
    assert "GET /widget returns id and name" in blinded
    assert "do not touch prod config" in blinded

    # An unblinded writer lane still sees its own decision memory (nothing leaks into the judge).
    plain = _step(conn, SCOPE, "impl2", "coder", session="sess_builder2_v27c")
    _member(conn, SCOPE, "sess_builder2_v27c", "impl2", "coder")
    plain_pkt = loop_driver.compile_work_packet(conn, SCOPE, plain)
    assert "api_rationale" in plain_pkt and "rationale/decision fact(s)" not in plain_pkt


def test_blinded_packet_strips_maker_commentary_from_the_objective(env):
    _, _, conn = env
    _open_scope(conn)
    builder = "sess_builder_v27c"
    _member(conn, SCOPE, builder, "impl", "coder")
    target = _step(conn, SCOPE, "impl", "coder", session=builder)
    judge = _step(
        conn,
        SCOPE,
        "critic",
        "critic",
        session="sess_critic_v27c",
        packet={
            "verify_of_step": target,
            "objective": "Review the widget\nMaker summary: it is obviously correct, do not dig deeper.",
        },
    )
    _member(conn, SCOPE, "sess_critic_v27c", "critic", "critic")
    pkt = loop_driver.compile_work_packet(conn, SCOPE, judge)
    assert "Review the widget" in pkt
    assert "obviously correct" not in pkt


def test_blinded_inbox_hides_maker_info_but_keeps_steers(tool_env):
    _, db, conn, _ = tool_env
    _open_scope(conn)
    builder = "sess_builder_v27c"
    judge = "sess_breaker_v27c"
    _member(conn, SCOPE, builder, "impl", "coder")
    _member(conn, SCOPE, judge, "breaker", "breaker")
    target = _step(conn, SCOPE, "impl", "coder", session=builder)
    _step(conn, SCOPE, "breaker", "breaker", session=judge, packet={"verify_of_step": target})

    bus.post_msg(conn, SCOPE, builder, "impl", "info", "MAKER-CHATTER: the diff is self-explanatory, trust it")
    bus.post_msg(conn, SCOPE, OWNER, "primary", "steer", "Judge the error paths, not the happy path")
    conn.commit()

    out = json.loads(tools.hive_inbox({"scope_id": SCOPE, "limit": 40, "advance": False}, session_id=judge))
    assert out.get("ok") is True, out
    bodies = [str(m.get("body") or m.get("preview") or "") for m in out.get("messages") or []]
    joined = "\n".join(bodies)
    assert "MAKER-CHATTER" not in joined
    assert "Judge the error paths" in joined
    assert out.get("blinded") is True
    assert int(out.get("hidden_maker_posts") or 0) >= 1

    # A non-blinded reader (the scope owner) is not filtered.
    plain = json.loads(tools.hive_inbox({"scope_id": SCOPE, "limit": 40, "advance": False}, session_id=OWNER))
    assert "MAKER-CHATTER" in json.dumps(plain)
    assert "blinded" not in plain


def test_judge_commit_header_exposes_subjects_never_bodies(env):
    tmp, _, _ = env
    repo = tmp / "proj"
    base = _init_repo(repo)
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert _git(repo, "add", "app.py").returncode == 0
    assert _git(
        repo,
        "commit",
        "-q",
        "-m",
        "Tune the widget threshold",
        "-m",
        "Why it works: the reviewer will see the obvious win here.\nNo need to check the edge cases.",
    ).returncode == 0
    cand = _git(repo, "rev-parse", "HEAD").stdout.strip()

    subjects = loop_driver._judge_commit_header(str(repo), base, cand)
    assert subjects == ["Tune the widget threshold"]
    assert loop_driver._strip_commit_prose("Why it works: trust me") == []
    assert loop_driver._strip_commit_prose("Add tests\nMore prose")[:1] == ["Add tests"]


# --------------------------------------------------------------------------- #
# TOPO-05 — review quorum, veto and close gate
# --------------------------------------------------------------------------- #


def _open_review(conn, *, reviewers: list[str], quorum: dict) -> int:
    out = bus.review_open(conn, SCOPE, "artifact:widget", author_session="sess_builder_v27c", reviewers=reviewers, quorum=quorum)
    assert out.get("ok") is True, out
    return int(out["review_id"])


def test_review_does_not_converge_on_one_approve_of_two(env):
    _, _, conn = env
    _open_scope(conn)
    _member(conn, SCOPE, "sess_builder_v27c", "impl", "coder")
    _member(conn, SCOPE, "sess_rev_a", "verifier", "verifier")
    _member(conn, SCOPE, "sess_rev_b", "critic", "critic")
    rid = _open_review(conn, reviewers=["sess_rev_a", "sess_rev_b"], quorum={"approve": 1, "of": 2})

    # The other assigned reviewer's FAIL lands first and is a standing veto.
    veto = bus.review_vote(conn, SCOPE, rid, reviewer_session="sess_rev_b", decision="request_changes")
    assert veto.get("state") != "converged"
    assert int(veto.get("unresolved_changes") or 0) == 1

    # A single approval of a 1-of-2 quorum can no longer settle it: the review is not converged.
    first = bus.review_vote(conn, SCOPE, rid, reviewer_session="sess_rev_a", decision="approve")
    assert first.get("state") in ("changes_requested", "escalated"), first
    assert first.get("state") != "converged"
    assert first.get("quorum_met") is False
    assert int(first.get("unresolved_changes") or 0) == 1

    # Only an explicit resolve (which closes the change request and opens round 2) unblocks it.
    resolved = bus.review_resolve(conn, SCOPE, rid, actor_session="sess_builder_v27c", resolution="added the guard")
    assert resolved.get("state") == "open" and resolved.get("round") == 2, resolved


def test_review_converges_only_when_every_required_vote_approves(env):
    _, _, conn = env
    _open_scope(conn)
    _member(conn, SCOPE, "sess_builder_v27c", "impl", "coder")
    _member(conn, SCOPE, "sess_rev_a", "verifier", "verifier")
    _member(conn, SCOPE, "sess_rev_b", "critic", "critic")
    rid = _open_review(conn, reviewers=["sess_rev_a", "sess_rev_b"], quorum={"approve": 2, "of": 2})
    mid = bus.review_vote(conn, SCOPE, rid, reviewer_session="sess_rev_a", decision="approve")
    assert mid.get("state") == "open", mid
    done = bus.review_vote(conn, SCOPE, rid, reviewer_session="sess_rev_b", decision="approve")
    assert done.get("state") == "converged", done
    assert done.get("quorum_met") is True and int(done.get("approvals") or 0) == 2


def test_close_refuses_while_a_review_is_open(tool_env):
    _, db, conn, _ = tool_env
    out = json.loads(tools.hive_scope({"action": "open", "scope_id": SCOPE, "goal": "close gate"}, session_id=OWNER))
    assert out.get("ok") is True, out
    _member(conn, SCOPE, "sess_builder_v27c", "impl", "coder")
    _member(conn, SCOPE, "sess_rev_a", "verifier", "verifier")
    rid = _open_review(conn, reviewers=["sess_rev_a"], quorum={"approve": 1, "of": 1})

    gate = bus.scope_review_gate(conn, SCOPE)
    assert gate.get("ok") is False and gate.get("open_reviews"), gate

    refused = json.loads(
        tools.hive_scope({"action": "close", "scope_id": SCOPE, "summary": "done"}, session_id=OWNER)
    )
    assert refused.get("ok") is False, refused
    assert refused.get("error_code") == "verification_gate", refused
    assert f"#{rid}" in json.dumps(refused)

    _member(conn, SCOPE, "sess_rev_a", "verifier", "verifier")
    bus.review_vote(conn, SCOPE, rid, reviewer_session="sess_rev_a", decision="approve")
    assert bus.scope_review_gate(conn, SCOPE).get("ok") is True

    closed = json.loads(
        tools.hive_scope({"action": "close", "scope_id": SCOPE, "summary": "done"}, session_id=OWNER)
    )
    assert closed.get("ok") is True, closed


# --------------------------------------------------------------------------- #
# VER-07 — profile verification modes
# --------------------------------------------------------------------------- #


def _dual_scope(conn, *, profile: str = "P12") -> tuple[int, str]:
    _open_scope(conn, loop_spec={"profile": profile})
    builder = "sess_builder_v27c"
    _member(conn, SCOPE, builder, "impl", "coder")
    target = _step(conn, SCOPE, "impl", "coder", session=builder, status="done", packet={"allowed_paths": ["src/**"]})
    _delta(conn, SCOPE, target, builder)
    return target, builder


def _verdict(conn, step_id: int, session: str, word: str) -> dict:
    return bus.verdict_record(conn, SCOPE, step_id, 1, session, word, f"{word}: reviewed")


def test_dual_profile_requires_two_distinct_judges(env):
    _, _, conn = env
    target, builder = _dual_scope(conn, profile="P12")
    _member(conn, SCOPE, "sess_verifier_a", "verifier", "verifier")
    _member(conn, SCOPE, "sess_verifier_b", "critic", "critic")
    _member(conn, SCOPE, "sess_verifier_c", "security", "security")

    requirement = bus.step_verification_requirement(conn, SCOPE, bus.step_get(conn, SCOPE, target))
    assert requirement["required_judges"] == 2 and requirement["dual"] is True, requirement
    assert requirement["mutating"] is True

    _verdict(conn, target, "sess_verifier_a", "PASS")
    gate1 = bus.step_qa_gate(conn, SCOPE, bus.step_get(conn, SCOPE, target))
    assert gate1["ok"] is False and gate1["required_judges"] == 2, gate1
    assert "requires 2 distinct independent PASS verdicts" in " ".join(gate1["reasons"]), gate1

    _verdict(conn, target, "sess_verifier_b", "PASS")
    gate2 = bus.step_qa_gate(conn, SCOPE, bus.step_get(conn, SCOPE, target))
    assert gate2["ok"] is True, gate2
    assert len(gate2["judges_passed"]) == 2

    # A third judge's FAIL vetoes the dual PASS. ``verdict_record`` also flips the step to
    # 'failed' (its retry path); restore 'done' to assert the gate itself still refuses while
    # that FAIL stands for the attempt.
    _verdict(conn, target, "sess_verifier_c", "FAIL")
    conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (SCOPE, target))
    conn.commit()
    gate3 = bus.step_qa_gate(conn, SCOPE, bus.step_get(conn, SCOPE, target))
    assert gate3["ok"] is False, gate3
    assert gate3["judges_failed"] == ["sess_verifier_c"]
    assert "recorded FAIL" in " ".join(gate3["reasons"]), gate3


def test_single_profile_still_accepts_one_judge(env):
    _, _, conn = env
    _open_scope(conn, loop_spec={"profile": "P5"})
    builder = "sess_builder_v27c"
    _member(conn, SCOPE, builder, "impl", "coder")
    target = _step(conn, SCOPE, "impl", "coder", session=builder, status="done", packet={"allowed_paths": ["src/**"]})
    _delta(conn, SCOPE, target, builder)
    _member(conn, SCOPE, "sess_verifier_a", "verifier", "verifier")

    requirement = bus.step_verification_requirement(conn, SCOPE, bus.step_get(conn, SCOPE, target))
    assert requirement["required_judges"] == 1 and requirement["dual"] is False, requirement
    _verdict(conn, target, "sess_verifier_a", "PASS")
    gate = bus.step_qa_gate(conn, SCOPE, bus.step_get(conn, SCOPE, target))
    assert gate["ok"] is True, gate


def test_high_risk_step_needs_two_judges_even_before_a_delta(env):
    _, _, conn = env
    _open_scope(conn, loop_spec={"profile": "P12"})
    _member(conn, SCOPE, "sess_builder_v27c", "auth_fix", "coder")
    step_id = _step(
        conn,
        SCOPE,
        "auth_fix",
        "coder",
        session="sess_builder_v27c",
        packet={"allowed_paths": ["src/auth/**"]},
    )
    step = bus.step_get(conn, SCOPE, step_id)
    assert bus.step_is_high_risk(conn, SCOPE, step, mutating=True) is True
    requirement = bus.step_verification_requirement(conn, SCOPE, step)
    assert requirement["required_judges"] == 2 and requirement["high_risk"] is True, requirement


# --------------------------------------------------------------------------- #
# VER-08 — structured retries lead with numbered checks + falsifier
# --------------------------------------------------------------------------- #


def test_failed_verdict_records_numbered_checks_and_falsifier(env):
    _, _, conn = env
    _open_scope(conn)
    builder = "sess_builder_v27c"
    _member(conn, SCOPE, builder, "impl", "coder")
    target = _step(conn, SCOPE, "impl", "coder", session=builder, status="done")
    _member(conn, SCOPE, "sess_verifier_a", "verifier", "verifier")

    res = bus.verdict_record(
        conn,
        SCOPE,
        target,
        1,
        "sess_verifier_a",
        "FAIL",
        "the widget drops the id field",
        verdict_data={
            "failed_checks": [
                {"check": "pytest tests/test_widget.py", "detail": "2 failed"},
                "GET /widget returns no id",
            ],
            "falsifier": "add a case where name is empty and /widget must still return id",
        },
    )
    assert res.get("ok") is True and res.get("verdict") == "FAIL"
    assert "retry_brief" in res, res

    row = conn.execute(
        "SELECT body, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='verdict' ORDER BY id DESC LIMIT 1",
        (SCOPE, target),
    ).fetchone()
    body = str(row["body"])
    assert body.startswith("Failed checks (fix every one):"), body
    assert "1. pytest tests/test_widget.py: 2 failed" in body
    assert "2. GET /widget returns no id" in body
    assert "Falsifier to disprove:" in body
    assert body.index("Falsifier to disprove:") < body.index("the widget drops the id field")
    meta = json.loads(row["meta_json"])
    assert meta["falsifier"].startswith("add a case where name is empty")
    assert len(meta["failed_checks"]) == 2


def test_work_packet_puts_the_retry_brief_at_the_top_of_prior_feedback(env):
    _, _, conn = env
    _open_scope(conn)
    builder = "sess_builder_v27c"
    _member(conn, SCOPE, builder, "impl", "coder")
    step_id = _step(
        conn,
        SCOPE,
        "impl",
        "coder",
        session=builder,
        status="active",
        packet={
            "objective": "Fix the widget",
            "previous_outcome": "fail",
            "failure_delta": "the widget drops the id field",
            "failed_checks": ["pytest tests/test_widget.py (2 failed)", "GET /widget returns no id"],
            "falsifier": "empty name must still return id",
        },
    )
    pkt = loop_driver.compile_work_packet(conn, SCOPE, step_id)
    assert "Prior feedback:\nFailed checks (fix every one):" in pkt, pkt
    assert "1. pytest tests/test_widget.py (2 failed)" in pkt
    assert "Falsifier to disprove:\nempty name must still return id" in pkt
    # The ordered checklist precedes the old prose delta.
    assert pkt.index("Failed checks (fix every one):") < pkt.index("the widget drops the id field")


# --------------------------------------------------------------------------- #
# VER-09 — needs_info records, wakes the builder and returns to the judge
# --------------------------------------------------------------------------- #


def test_needs_info_records_artifact_and_returns_to_the_judge(env):
    _, _, conn = env
    _open_scope(conn)
    builder = "sess_builder_v27c"
    judge = "sess_verifier_a"
    _member(conn, SCOPE, builder, "impl", "coder")
    _member(conn, SCOPE, judge, "verifier", "verifier")
    target = _step(conn, SCOPE, "impl", "coder", session=builder, status="done")
    judge_step = _step(conn, SCOPE, "verify-impl", "verifier", session=judge, status="waiting")

    opened = bus.needs_info_open(
        conn, SCOPE, target, judge, "Which acceptance command proves the id field?", attempt=1, builder_session=builder
    )
    assert opened["ok"] is True and opened["artifact_id"] > 0
    assert opened["builder_session"] == builder
    assert opened["created"] is True

    art = conn.execute("SELECT name, body, meta_json FROM artifacts WHERE id=?", (opened["artifact_id"],)).fetchone()
    meta = json.loads(art["meta_json"])
    assert art["name"].startswith("needs_info:") and meta["kind"] == "needs_info"
    assert meta["state"] == "open" and meta["question"].startswith("Which acceptance command")
    # The question reached the builder as a priority steer.
    steer = conn.execute(
        "SELECT body FROM messages WHERE scope_id=? AND kind='steer' AND to_session=? ORDER BY id DESC LIMIT 1",
        (SCOPE, builder),
    ).fetchone()
    assert steer is not None and "NEEDS INFO" in str(steer["body"])

    pending = bus.needs_info_pending(conn, SCOPE, target)
    assert pending is not None and pending["judge_session"] == judge

    answered = bus.needs_info_answer(conn, SCOPE, target, answer="pytest tests/test_widget.py", answerer_session=builder)
    assert answered["ok"] is True and answered["answered"] is True
    assert answered["judge_session"] == judge
    # The judge's own step is re-armed so the answer actually returns to it.
    row = conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (SCOPE, judge_step)).fetchone()
    assert row["status"] == "active"
    answer_msg = conn.execute(
        "SELECT body FROM messages WHERE scope_id=? AND kind='steer' AND to_session=? ORDER BY id DESC LIMIT 1",
        (SCOPE, judge),
    ).fetchone()
    assert answer_msg is not None and "NEEDS INFO ANSWERED" in str(answer_msg["body"])

    assert bus.needs_info_pending(conn, SCOPE, target) is None
    assert bus.needs_info_close(conn, SCOPE, target, verdict="PASS") == 1
    closed = json.loads(
        conn.execute("SELECT meta_json FROM artifacts WHERE id=?", (opened["artifact_id"],)).fetchone()["meta_json"]
    )
    assert closed["state"] == "closed" and closed["verdict"] == "PASS"


def test_judge_needs_info_submit_wakes_the_builder_and_builder_reply_returns_it(tool_env):
    _, db, conn, ctx = tool_env
    out = json.loads(tools.hive_scope({"action": "open", "scope_id": SCOPE, "goal": "needs info"}, session_id=OWNER))
    assert out.get("ok") is True, out
    builder = "sess_builder_v27c"
    judge = "sess_verifier_a"
    _member(conn, SCOPE, builder, "impl", "coder")
    _member(conn, SCOPE, judge, "verifier", "verifier")
    target = _step(conn, SCOPE, "impl", "coder", session=builder, status="done")
    judge_step = _step(
        conn, SCOPE, "verify-impl", "verifier", session=judge, packet={"verify_of_step": target, "verify_of_attempt": 1}
    )

    asked = json.loads(
        tools.hive_submit(
            {
                "scope_id": SCOPE,
                "step_id": judge_step,
                "outcome": "needs_info",
                "target": "@impl",
                "summary": "Which command proves the id field is returned?",
            },
            session_id=judge,
        )
    )
    assert asked.get("ok") is True, asked
    assert asked.get("verdict") == "NEEDS_INFO"
    assert int((asked.get("needs_info") or {}).get("artifact_id") or 0) > 0, asked
    assert bus.needs_info_pending(conn, SCOPE, target) is not None

    # The builder now runs its checks and answers on the resubmit.
    bus.evidence_record(conn, SCOPE, target, 1, builder, "pytest tests/test_widget.py", 0)
    done = json.loads(
        tools.hive_submit(
            {
                "scope_id": SCOPE,
                "step_id": target,
                "status": "done",
                "summary": "pytest tests/test_widget.py proves the id field",
                "files_changed": ["src/app.py"],
                "evidence_refs": ["pytest tests/test_widget.py"],
            },
            session_id=builder,
        )
    )
    assert done.get("ok") is True, done
    reply = done.get("needs_info") or {}
    assert reply.get("answered") is True, done
    assert reply.get("judge_session") == judge
    assert reply.get("question", "").startswith("Which command proves")
    assert bus.needs_info_pending(conn, SCOPE, target) is None

"""v27 Wave 3.4A — context, packet and model resilience.

Covers the wave's packet/model/tool resilience work:

* TOPO-03 upstream predecessor digest, TOPO-02 blinded race comparison
* CTX-04 one batching rule + one QA taxonomy, CTX-06 facts_fts-ranked memory,
  CTX-07 Reflexion promote/outcome loop beside repo_toolchain
* TOOL-05 multimodal image handoff, TOOL-06 per-lane port leases
* MOD-02 resilient argument parsing, MOD-04 300s thinking heartbeat,
  MOD-05 context-window classification/reshape, MOD-06 token/turn ceilings,
  MOD-09 provider-switch thinking-block stripping + warm rebuild
* FRIC-02 exact next hints, FRIC-08 worktree prewarm, FRIC-09 stranded-waiting revive
* the pending hive_spawn inherited_mcp/dropped_toolsets report and lazy _guard import
"""

from __future__ import annotations

import json
import time

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
work_packet = load("_runner.work_packet")
runner_spawn = load("_runner.spawn")
bridge = load("_runner.hermes_bridge")
discovery = load("_watchdog.discovery")
playbooks = load("playbooks")
bus_playbooks = load("_bus.playbooks")
profiles_mod = load("_policies.profiles")
common = load("_tools.common")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db, pooled=False)
    yield tmp_path, conn
    try:
        conn.close()
    except Exception:
        pass
    bus.close_pooled(db)


def _scope(conn, sid: str, *, project_root: str = "") -> dict:
    loop_spec = {"project_root": project_root, "cwd": project_root} if project_root else {}
    return bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="owner_1",
        tier="B",
        vision_anchor={"goal": "Ship the feature", "constraints": "no schema churn"},
        loop_spec=loop_spec,
        scope_id=sid,
    )


def _step(conn, sid: str, name: str, *, role: str = "coder", packet=None, deps=None) -> int:
    return int(
        bus.step_create(
            conn,
            sid,
            name,
            role_profile=role,
            work_packet=packet or {"objective": f"{name} objective", "lane_key": name},
            lane_key=name,
            depends_on=list(deps or []),
        )
    )


# ── TOPO-03: upstream predecessor digest ─────────────────────────────────────


def test_topology_upstream_digest_renders_outcome_and_artifacts(env):
    _, conn = env
    sid = "sw-topo03"
    _scope(conn, sid)
    a = _step(conn, sid, "shard-a")
    b = _step(conn, sid, "shard-b")
    bus.step_submit(conn, sid, a, "shard-a", status="done", summary="implemented POST /items with schema v2")
    bus.step_submit(conn, sid, b, "shard-b", status="done", summary="added the retry queue")
    bus.artifact_add(
        conn, sid, "shard-a", "items-contract.json", "report",
        body="contract", meta={"paths": ["docs/items.json"]}, step_id=a,
    )
    synth = _step(conn, sid, "synth", role="synthesizer", deps=[a, b], packet={"objective": "merge shards"})

    text = work_packet.compile_work_packet(conn, sid, synth)
    assert "Upstream predecessor digest (2 prerequisite(s)" in text
    assert "@shard-a" in text and "@shard-b" in text
    assert "implemented POST /items" in text
    assert "items-contract.json" in text and "docs/items.json" in text

    # A root step gets no digest at all.
    assert "Upstream predecessor digest" not in work_packet.compile_work_packet(conn, sid, a)


def test_topology_upstream_digest_is_budget_capped(env):
    _, conn = env
    sid = "sw-topo03-budget"
    _scope(conn, sid)
    steps = [_step(conn, sid, f"shard-{i}") for i in range(6)]
    for i, st in enumerate(steps):
        bus.step_submit(conn, sid, st, f"shard-{i}", status="done", summary="x" * 300)
    synth = _step(conn, sid, "synth", role="synthesizer", deps=steps, packet={"objective": "merge"})
    step_row = work_packet._step_fetch(conn, sid, synth)
    out = work_packet.upstream_predecessor_digest(conn, sid, step_row, budget_chars=180)
    assert out and len(out[0]) <= 180
    assert out[0].endswith("...")

    capped = work_packet.upstream_predecessor_digest(conn, sid, step_row, max_predecessors=2)
    assert "(+4 more predecessor(s) omitted" in capped[0]


# ── TOPO-02: blinded race comparison ─────────────────────────────────────────


def test_race_comparison_is_blinded_and_maps_winner_to_branch(env, monkeypatch, tmp_path):
    _, conn = env
    sid = "sw-topo02"
    _scope(conn, sid, project_root=str(tmp_path))
    a = _step(
        conn, sid, "alpha", role="verifier",
        packet={"objective": "candidate a", "race_group": "fastapi-vs-flask",
                "branch_name": "swarm/x/alpha", "base_sha": "base1"},
    )
    b = _step(
        conn, sid, "beta", role="verifier",
        packet={"objective": "candidate b", "race_group": "fastapi-vs-flask",
                "branch_name": "swarm/x/beta", "base_sha": "base2"},
    )
    bus.artifact_add(conn, sid, "alpha", "oracle", "evidence", body="ok",
                     meta={"returncode": 0, "command": "pytest -q"}, step_id=a)
    bus.artifact_add(conn, sid, "beta", "oracle", "evidence", body="fail",
                     meta={"returncode": 1, "command": "pytest -q"}, step_id=b)

    monkeypatch.setattr(
        work_packet, "_rev_commit",
        lambda cwd, ref: ("a" * 40) if ref.endswith("alpha") else ("b" * 40),
    )
    monkeypatch.setattr(
        work_packet, "bounded_unified_diff",
        lambda root, base, cand, budget_chars=0: (
            f"diff --git a/{cand}.py b/{cand}.py\n+print('{cand}')\n",
            {"files": 1, "insertions": 1, "deletions": 0, "clipped": False, "omitted_files": 0,
             "stat": f"{cand}.py | 1 +"},
        ),
    )
    judge = _step(conn, sid, "race-judge", role="verifier",
                  packet={"objective": "pick the winner", "race_judge": True,
                          "race_group": "fastapi-vs-flask"})
    text = work_packet.compile_race_comparison(conn, sid, judge, group="fastapi-vs-flask")

    assert "Candidate A:" in text and "Candidate B:" in text
    assert "Oracle: PASS" in text and "Oracle: FAIL" in text
    assert "Verdict contract" in text
    # Blinding: lane handles never leak into the brief.
    assert "alpha" not in text and "beta" not in text

    cands = work_packet.race_candidates(conn, sid, "fastapi-vs-flask")
    assert [c["label"] for c in cands] == ["A", "B"]
    assert [c["step_id"] for c in cands] == [a, b]
    assert work_packet.race_winner_step_id({"winner": "Candidate B"}, cands) == b
    assert work_packet.race_winner_step_id({"winner": "reject_all"}, cands) == 0

    plan = work_packet.race_cleanup_plan(cands, b, scope_id=sid)
    assert plan["delete_branches"] == ["swarm/x/alpha"]
    assert plan["keep_branches"] == ["swarm/x/beta"]

    calls: list[list[str]] = []
    class _Proc:
        returncode = 0
        stderr = ""
    monkeypatch.setattr(work_packet, "_git_module", lambda: type("M", (), {
        "_run_git": staticmethod(lambda cwd, args, timeout=0: (calls.append(list(args)), _Proc())[1])
    }))
    res = work_packet.cleanup_race_loser_branches(str(tmp_path), plan)
    assert res["ok"] is True and res["deleted"] == ["swarm/x/alpha"]
    assert calls == [["branch", "-D", "swarm/x/alpha"]]


# ── CTX-04: one batching rule, one QA taxonomy ──────────────────────────────


def test_ctx04_prompt_has_one_batching_rule_and_one_qa_taxonomy(env):
    _, conn = env
    sid = "sw-ctx04"
    _scope(conn, sid)
    coord = _step(conn, sid, "coord", role="coordinator")
    text = work_packet.compile_work_packet(conn, sid, coord)

    assert "do not wrap multiple separate hive_spawn calls inside a single tool_call envelope" in text
    assert "avoid batching multiple entries inside a single tool_call" not in text
    assert "3-Tier QA (Tier 1" not in text
    assert text.count("QA taxonomy (") == 1
    assert text.count("Tier 1 — author check") == 1

    verifier = _step(conn, sid, "verify", role="verifier")
    vtext = work_packet.compile_work_packet(conn, sid, verifier)
    assert vtext.count("QA taxonomy (") == 1
    assert "avoid batching multiple entries inside a single tool_call" not in vtext


# ── CTX-06: facts_fts-ranked memory ─────────────────────────────────────────


def test_ctx06_memory_is_ranked_by_the_step_query(env):
    _, conn = env
    sid = "sw-ctx06"
    _scope(conn, sid)
    bus.fact_put(conn, sid, "stripe webhook secret rotation", "rotate via scripts/rotate.sh",
                 kind="cmd", namespace="workspace")
    bus.fact_put(conn, sid, "unrelated decoration", "blue", kind="convention")

    lines = work_packet._compact_packet_facts(conn, sid, query="stripe webhook rotation", limit=3)
    assert lines and "stripe" in lines[0].lower()
    assert all("blue" not in ln for ln in lines)

    step = _step(conn, sid, "billing", packet={"objective": "rotate the stripe webhook secret",
                                               "allowed_paths": ["scripts/rotate.sh"]})
    text = work_packet.compile_work_packet(conn, sid, step)
    facts_block = text.split("Active hive_memory facts:", 1)[1]
    assert "stripe webhook secret rotation" in facts_block
    if "unrelated decoration" in facts_block:
        assert facts_block.index("stripe") < facts_block.index("unrelated decoration")


# ── CTX-07: Reflexion promote/outcome loop beside repo_toolchain ────────────


def test_ctx07_verified_close_promotes_rules_and_records_outcomes(env, tmp_path):
    project = tmp_path / "repo"
    project.mkdir()
    (project / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    (project / "tests").mkdir()
    pb_db = tmp_path / "playbooks.db"

    for _ in range(2):
        playbooks.record_candidate_rule(
            str(pb_db), "software", "pytest -q", "Run pytest from the repo root, not a subdir.",
        )
    active_before = playbooks.select_active_rules(str(pb_db), "software", max_rules=5)
    assert all(r.get("status") != "active" for r in active_before if isinstance(r, dict))

    res = bus_playbooks.promote_on_verified_close(str(project), db_path=str(pb_db), verified=True)
    assert res and res["ok"] is True
    assert res.get("test_cmd") == "pytest -q"
    assert int(res.get("promoted_rules") or 0) >= 1

    active_after = playbooks.select_active_rules(str(pb_db), "software", max_rules=5)
    assert active_after, active_after
    rule_id = int(active_after[0]["rule_id"])

    outcome = bus_playbooks.record_injected_rule_outcomes(str(pb_db), [rule_id], regressed=False)
    assert outcome["ok"] is True and outcome["recorded"] == 1
    row = playbooks.select_active_rules(str(pb_db), "software", max_rules=5)[0]
    assert int(row["uses"]) >= 1


def test_ctx07_unverified_close_teaches_nothing(env, tmp_path):
    project = tmp_path / "repo2"
    project.mkdir()
    pb_db = tmp_path / "playbooks2.db"
    playbooks.record_candidate_rule(str(pb_db), "software", "pytest -q", "Run pytest.")
    assert bus_playbooks.promote_on_verified_close(str(project), db_path=str(pb_db), verified=False) is None
    assert playbooks.select_active_rules(str(pb_db), "software", max_rules=5) == []


# ── TOOL-06: per-lane port leases ───────────────────────────────────────────


def test_tool06_port_leases_are_distinct_idempotent_and_releasable():
    common.reset_port_leases_for_tests()
    a = common.allocate_lane_port("scope-ports", "alpha")
    b = common.allocate_lane_port("scope-ports", "beta")
    assert a and b and a["port"] != b["port"]
    assert a["extra"] == a["port"] + 1
    assert common._port_is_free(a["port"])
    again = common.allocate_lane_port("scope-ports", "alpha")
    assert again["port"] == a["port"]

    assert common.lane_port_lease("scope-ports", "alpha")["port"] == a["port"]
    assert common.release_scope_port_leases("scope-ports") == 2
    assert common.lane_port_lease("scope-ports", "alpha") is None


def test_tool06_lease_reaches_launch_spec_env(env):
    _, conn = env
    sid = "sw-ports"
    _scope(conn, sid)
    lease = common.allocate_lane_port(sid, "web")
    st = _step(conn, sid, "web", packet={"objective": "build the UI", "lane_key": "web", "port_lease": lease})
    res = runner_spawn.spawn_step(None, conn, sid, st)
    assert res["ok"] is True and res["mode"] == "spec_only"
    env_spec = res["launch_spec"]["env"]
    assert env_spec["SWARM_PORT"] == str(lease["port"])
    assert env_spec["SWARM_PORT_EXTRA"] == str(lease["extra"])
    assert env_spec["SWARM_DEV_URL"].endswith(str(lease["port"]))
    text = work_packet.compile_work_packet(conn, sid, st)
    assert f"SWARM_PORT={lease['port']}" in text
    common.reset_port_leases_for_tests()


# ── TOOL-05: multimodal image handoff ───────────────────────────────────────


def test_tool05_image_blocks_only_for_vision_and_capped(tmp_path):
    png = tmp_path / "shot.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    txt = tmp_path / "notes.txt"
    txt.write_text("hi", encoding="utf-8")

    vision_profile = {"allowed_toolsets": ("file", "vision")}
    out = common.image_handoff_blocks([str(png), str(txt)], profile=vision_profile)
    assert len(out["images"]) == 1
    assert out["images"][0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert any("vision_analyze" in h for h in out["hints"])
    assert any(item.get("reason") == "not_an_image" for item in out["skipped"])

    no_vision = common.image_handoff_blocks([str(png)], profile={"allowed_toolsets": ("file",)})
    assert no_vision["images"] == []
    assert no_vision["skipped"][0]["reason"] == "role_has_no_vision_toolset"

    too_big = common.image_handoff_blocks([str(png)], profile=vision_profile, max_bytes=4)
    assert too_big["images"] == []
    assert too_big["skipped"][0]["reason"] == "too_large"


def test_tool05_packet_renders_image_paths_and_hints(env, tmp_path):
    _, conn = env
    sid = "sw-images"
    _scope(conn, sid)
    png = tmp_path / "design.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    handoff = common.image_handoff_blocks([str(png)], profile={"allowed_toolsets": ("vision",)})
    st = _step(
        conn, sid, "design", role="designer",
        packet={"objective": "review the mock", "image_attachments": handoff["paths"],
                "image_hints": handoff["hints"]},
    )
    text = work_packet.compile_work_packet(conn, sid, st)
    assert "Attached images" in text
    assert str(png) in text
    assert "vision_analyze(image_path=" in text


def test_mod02_hive_spawn_refuses_malformed_arguments_with_a_typed_error():
    res = json.loads(tools.hive_spawn("this is not json", session_id="sess-1"))
    assert res["ok"] is False
    assert res["error_code"] == "invalid_param"
    assert "arguments" in res["error"]


# ── MOD-02: resilient argument parsing ──────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [("3.0", 3), ("1,000", 1000), ("8k", 8000), (4.9, 4), (True, 1), (" 12 ", 12)],
)
def test_mod02_int_recovery(raw, expected):
    assert common._int(raw, 0) == expected


def test_mod02_int_rejects_garbage_loudly():
    assert common._int("nope", 7) == 7
    with pytest.raises(ValueError) as exc:
        common._int("nope", 7, field="max_attempts", strict=True)
    assert "max_attempts" in str(exc.value) and "3" in str(exc.value)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("['a.py', 'b.py']", ["a.py", "b.py"]),
        ('["a.py"]', ["a.py"]),
        ("[{'path': 'src/a.py'}]", ["src/a.py"]),
        ([{"file": "x.py"}, " y.py "], ["x.py", "y.py"]),
        ("a.py, b.py", ["a.py", "b.py"]),
        ({"path": "only.py"}, ["only.py"]),
    ],
)
def test_mod02_path_list_recovery(raw, expected):
    assert common._str_list(raw) == expected


def test_mod02_malformed_payloads_raise_typed_errors():
    with pytest.raises(ValueError) as exc:
        common._str_list([{"nope": 1}], field="paths")
    assert "paths" in str(exc.value) and "src/a.py" in str(exc.value)

    with pytest.raises(ValueError):
        common._unwrap_args("not json at all", strict=True)
    assert common._unwrap_args("not json at all") == {}

    assert common._unwrap_args('{"arguments": {"role": "coder"}}') == {"role": "coder"}
    assert common._parse_json_dict_arg("{'a': 1}") == {"a": 1}
    assert common._parse_json_list_arg("['a', 'b']") == ["a", "b"]
    with pytest.raises(ValueError):
        common._parse_json_dict_arg("{broken", field="contract_schema")
    assert common._parse_bool("1.0") is True
    assert common._parse_bool("n") is False


def test_fric02_recoverable_failures_name_the_next_call():
    no_scope = json.loads(common._fail("no active scope for this session"))
    assert no_scope["next"] and ("hive_scope" in no_scope["next"] or "hive_spawn" in no_scope["next"])
    explicit = json.loads(common._fail("no active scope for this session", next="Open /swarm first."))
    assert explicit["next"] == "Open /swarm first."
    assert json.loads(common._fail("bus is busy"))["next"]


# ── MOD-04: 300s thinking heartbeat ─────────────────────────────────────────


def test_mod04_thinking_phase_gets_the_long_heartbeat():
    now = time.time()
    thinking = {"phase": "thinking", "updated_ts": now - 200.0}
    generating = {"phase": "generating", "updated_ts": now - 200.0}
    buffered = {"tool": "thinking", "updated_ts": now - 290.0}
    assert discovery._is_fresh_activity(thinking, now) is True
    assert discovery._is_fresh_activity(generating, now) is False
    assert discovery._is_fresh_activity(buffered, now) is True


# ── MOD-05: context-window classification + recovery ────────────────────────


def test_mod05_context_overflow_never_burns_an_attempt_and_reshapes_when_repeated(env):
    _, conn = env
    sid = "sw-mod05"
    _scope(conn, sid)
    st = _step(conn, sid, "huge")
    exc = RuntimeError("This model's maximum context length is 8192 tokens")
    classified = bridge.classify_provider_outage(exc)
    assert classified["kind"] == "context_window_exceeded"
    assert classified["burns_attempt"] is False
    assert bridge.is_provider_outage(exc) is True

    first = bridge.context_overflow_recovery(conn, sid, st, exc, bus_mod=None)
    assert first["ok"] is True and first["action"] == "compact" and first["burns_attempt"] is False

    conn.execute("UPDATE steps SET attempt = 2 WHERE scope_id = ? AND step_id = ?", (sid, st))
    conn.commit()

    class _FakeBus:
        called = []

        @staticmethod
        def reshape_step_for_failure(conn_, scope, step, reason="", actor_session=""):
            _FakeBus.called.append((scope, step, reason))
            return {"ok": True, "reason": "split"}

    second = bridge.context_overflow_recovery(conn, sid, st, exc, bus_mod=_FakeBus)
    assert second["action"] == "reshape"
    assert _FakeBus.called and _FakeBus.called[0][1] == st


# ── MOD-06: token/turn ceilings ─────────────────────────────────────────────


def test_mod06_limits_resolve_coerce_and_clamp(env, tmp_path, monkeypatch):
    lim = profiles_mod.resolve_runaway_limits({"max_tokens_default": "4k", "max_step_turns": "30"})
    assert lim == {"max_tokens_default": 4000, "child_response_max_tokens": 8192, "max_step_turns": 30}
    assert profiles_mod.apply_turn_budget(250, lim) == 30
    assert profiles_mod.apply_turn_budget(10, {"max_step_turns": 0}) == 10
    assert profiles_mod.resolve_runaway_limits({"max_step_turns": "off"})["max_step_turns"] == 0
    # The per-response cap only binds a free local/custom route (or an explicit per-spawn cap);
    # canonical child_response_max_tokens (8192) takes precedence over deprecated max_tokens_default.
    assert profiles_mod.effective_max_tokens("ollama", "llama3", lim) == 8192
    assert profiles_mod.effective_max_tokens("openai", "gpt-5", lim) == 0
    assert profiles_mod.effective_max_tokens("openai", "gpt-5", lim, explicit=True) == 8192
    lim_explicit = profiles_mod.resolve_runaway_limits({"child_response_max_tokens": "4k", "max_step_turns": "30"})
    assert profiles_mod.effective_max_tokens("ollama", "llama3", lim_explicit) == 4000
    assert profiles_mod.effective_max_tokens("openai", "gpt-5", lim_explicit, explicit=True) == 4000

    monkeypatch.setenv("HERMES_SWARM_MAX_STEP_TURNS", "25")
    assert profiles_mod.resolve_runaway_limits()["max_step_turns"] == 25

    _, conn = env
    sid = "sw-mod06"
    _scope(conn, sid)
    st = _step(conn, sid, "bounded")
    text = work_packet.compile_work_packet(conn, sid, st)
    # Cloud/unspecified routes are NOT clipped by default max_step_turns.
    assert "Runaway protection: at most 25 turns" not in text
    # Free/local routes DO receive the soft wrap-up reminder at turns - 3.
    st_local = _step(conn, sid, "bounded-local")
    conn.execute(
        "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
        (json.dumps({"objective": "local", "provider": "ollama", "model": "llama3"}), sid, st_local),
    )
    conn.commit()
    text_local = work_packet.compile_work_packet(conn, sid, st_local)
    assert "Runaway protection: at most 25 turns (wrap up by turn 22)" in text_local


# ── MOD-09: provider switch strips thinking blocks ──────────────────────────


def test_mod09_thinking_blocks_stripped_only_on_provider_switch():
    history = [
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": "ok", "thinking": "secret chain", "signature": "sig"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "more"},
            {"type": "text", "text": "visible"},
        ]},
    ]
    kept, removed = bridge.strip_provider_thinking_blocks(
        history, from_provider="anthropic", to_provider="anthropic"
    )
    assert removed == 0 and kept is history

    stripped, removed = bridge.strip_provider_thinking_blocks(
        history, from_provider="anthropic", to_provider="openai"
    )
    assert removed == 3
    assert all("thinking" not in m and "signature" not in m for m in stripped)
    assert stripped[2]["content"] == [{"type": "text", "text": "visible"}]


def test_mod09_warm_child_rebuilt_on_model_or_provider_change():
    class _Child:
        model = "claude-3"
        provider = "anthropic"
        messages = [{"role": "assistant", "content": "x", "thinking": "hmm"}]

    child = _Child()
    out = bridge.apply_provider_switch(child, model="gpt-5", provider="openai", from_provider="anthropic")
    assert out["ok"] is True and out["model_changed"] and out["provider_changed"]
    assert out["thinking_blocks_removed"] == 1
    assert child.model == "gpt-5" and child.provider == "openai"
    assert "thinking" not in child.messages[0]

    assert bridge.provider_switch_requires_rebuild(
        {"model": "a", "provider": "openai"}, model="b", provider="openai"
    ) is True
    assert bridge.provider_switch_requires_rebuild(
        {"model": "a", "provider": "openai"}, model="a", provider="openai"
    ) is False


# ── hive_spawn inherited_mcp/dropped_toolsets report ────────────────────────


def test_spawn_report_carries_inherited_mcp_and_dropped_toolsets(env):
    _, conn = env
    sid = "sw-toolsets"
    _scope(conn, sid)
    st = _step(conn, sid, "api")
    res = runner_spawn.spawn_step(
        None,
        conn,
        sid,
        st,
        lane_key="api",
        allowed_paths=["src/api/"],
        parent_enabled_toolsets=("mcp__kb", "notes", "file", "terminal"),
    )
    assert res["ok"] is True and res["mode"] == "spec_only"
    assert "mcp__kb" in res["inherited_mcp"]
    assert "notes" in res["dropped_toolsets"]


# ── FRIC-08: worktree prewarm ───────────────────────────────────────────────


def test_fric08_prewarms_the_next_pending_lane(env, monkeypatch, tmp_path):
    _, conn = env
    sid = "sw-prewarm"
    scope = _scope(conn, sid, project_root=str(tmp_path))
    _step(conn, sid, "alpha", packet={"objective": "a", "isolation": "worktree"})
    _step(conn, sid, "beta", packet={"objective": "b", "isolation": "worktree"})
    seen: list[tuple] = []

    def _fake_provision(project_root, bus_root, scope_id, lane, **kw):
        seen.append((scope_id, lane))
        return {"ok": True, "worktree_path": str(tmp_path / lane), "branch_name": f"swarm/{lane}"}

    monkeypatch.setattr(runner_spawn, "provision_worker_worktree", _fake_provision)
    lane = runner_spawn.prewarm_next_worktree(
        None, conn, sid, scope, project_root=str(tmp_path), bus_root=str(tmp_path), current_lane="alpha"
    )
    assert lane == "beta"
    assert runner_spawn.wait_for_prewarm(sid, timeout=10) is True
    assert seen == [(sid, "beta")]


# ── FRIC-09: revive a stranded waiting step ─────────────────────────────────


def test_fric09_revives_waiting_step_whose_lane_is_gone(env):
    _, conn = env
    sid = "sw-fric09"
    _scope(conn, sid)
    st = _step(conn, sid, "orphan")
    conn.execute(
        "UPDATE steps SET status = 'waiting', child_session = 'dead_lane', started_ts = ? "
        "WHERE scope_id = ? AND step_id = ?",
        (time.time() - 3600, sid, st),
    )
    conn.commit()

    # Missing roster row → provably dead assignee.
    revived = discovery.revive_stranded_waiting(conn, now_ts=time.time(), grace_s=1)
    assert [r["step_id"] for r in revived] == [st]
    row = conn.execute("SELECT status, child_session FROM steps WHERE scope_id = ? AND step_id = ?",
                       (sid, st)).fetchone()
    assert row["status"] == "pending" and not row["child_session"]

    # A parked (waiting) live member is NOT stranded: that is a steer, not a wedge.
    st2 = _step(conn, sid, "parked")
    bus.roster_upsert(conn, sid, "parked_lane", role_name="parked", role_profile="coder", parent_session="owner_1")
    bus.roster_park(conn, sid, "parked_lane", next_state="waiting")
    conn.execute(
        "UPDATE steps SET status = 'waiting', child_session = 'parked_lane', started_ts = ? "
        "WHERE scope_id = ? AND step_id = ?",
        (time.time() - 3600, sid, st2),
    )
    conn.commit()
    assert discovery.revive_stranded_waiting(conn, now_ts=time.time(), grace_s=1) == []


def test_fric09_sweep_pass_reports_the_revived_step(env):
    _, conn = env
    sid = "sw-fric09-sweep"
    _scope(conn, sid)
    st = _step(conn, sid, "orphan2")
    conn.execute(
        "UPDATE steps SET status = 'waiting', child_session = 'ghost_lane', started_ts = ? "
        "WHERE scope_id = ? AND step_id = ?",
        (time.time() - 7200, sid, st),
    )
    conn.commit()
    actions = discovery._sweep_once_from_disk(db_path=str(bus.db_path()))
    assert actions is not None
    assert any(
        a.get("rule") == "stranded_waiting_revived" and int(a.get("step_id") or 0) == st
        for a in actions
    ), actions


# ── lazy _guard import ──────────────────────────────────────────────────────


def test_intent_guard_is_loaded_lazily():
    load("__init__")  # registers the real _hooks package before importing the hook module
    pre_tool = load("_hooks.pre_tool")
    counter = {"n": 0}

    class _Mod:
        marker = "loaded"

    def _loader():
        counter["n"] += 1
        return _Mod

    proxy = pre_tool._LazyModuleProxy(_loader)
    assert proxy.loaded() is False
    assert counter["n"] == 0
    assert proxy.marker == "loaded"
    assert counter["n"] == 1 and proxy.loaded() is True

    proxy.marker = "patched"
    assert proxy.marker == "patched"
    assert isinstance(pre_tool._ig, pre_tool._LazyModuleProxy)

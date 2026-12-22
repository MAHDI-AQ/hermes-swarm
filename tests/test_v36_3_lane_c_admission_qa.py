"""v0.36.3 Lane C regression suite — digest integrity, pre-open admission, subscribe_facts, visual QA & ROOT UX.

Covers:
1. Non-git `content_sha256` verdict digests use the deliverable root (`worktree_path` ->
   `packet.project_root` -> `target_pkt.project_root` -> `scope_project_root` -> `ctx.session_cwd()` last),
   never colliding across distinct non-git folders that share an identical host cwd.
2. Pre-open launch validation runs `_primary_steps_subtasks(...)` BEFORE `_open_scope_impl(...)`
   for BOTH `needs_coordinator=False` and `needs_coordinator=True` (0 orphaned scopes).
   Explicit `read_only=false` on judge/verifier steps is refused (EL-02).
   `readonly_role_write_paths_forbidden` hint states `read_only=false ONLY on writer/researcher steps, never on verifier/judge`.
   `hive_scope(action='inspect')` distinguishes `scope_profile`/`profile_source` from global `effective_config.default_profile`.
   `campaign_next_epoch` / `campaign_pause` pass `pause_reason` through to `bus.campaign_update(...)`.
3. `subscribe_facts` declared on `HIVE_SCOPE.steps.items.properties` and persisted to `steps.subscribe_facts_json`
   on `hive_scope(action='launch')`; concise 1-line fact-SSOT guidance in primary/coordinator/worker packets;
   `hive_memory(kind='fact')` accepted/aliased to `'contract'` in `schemas.py`, `_tools/collab.py`, and `_tools/submit.py`;
   schema budget invariants hold (`ALL_SCHEMAS <= 14000`, `MICRO_SCHEMA_MAX_TOKENS <= 800`).
4. Domain-aware visual QA wired into `_runner/parallel_verify.py` (calls `_oracles.builtins.run_visual_check`
   when web UI files are present and `not non_code` and `require_visual_qa` is enabled) and concise web-UI-only
   rule in `_runner/packets/judge.py` (strictly silent on backend/knowledge-work tasks).
5. `worker.py` emits exact `Workspace root` path on Turn 1 for `swarm-spaces`/read-only bash workers,
   and `_hooks/pre_tool.py` enriches internal storage blocks with exact workspace root + scratch dir
   while preserving the block invariant.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from _kit import load

bus = load("bus")
schemas = load("schemas")
tools = load("tools")
init = load("__init__")
t_scope = load("_tools.scope")
t_submit = load("_tools.submit")
t_collab = load("_tools.collab")
primary_pkt = load("_runner.packets.primary")
coord_pkt = load("_runner.packets.coordinator")
worker_pkt = load("_runner.packets.worker")
judge_pkt = load("_runner.packets.judge")
parallel_verify = load("_runner.parallel_verify")
builtins_oracle = load("_oracles.builtins")
pre_tool = load("_hooks.pre_tool")


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes-home"
    hh.mkdir()
    proj = tmp_path / "project"
    proj.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(hh / "plugin-data"))
    monkeypatch.setenv("HERMES_SWARM_REQUIRE_OPT_IN", "0")
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))
    conn = bus.connect(db, pooled=False)
    yield SimpleNamespace(conn=conn, db=db, hh=hh, proj=proj, tmp=tmp_path)
    try:
        conn.close()
    except Exception:
        pass
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def _make_ctx(cwd: str):
    return SimpleNamespace(
        session_cwd=lambda: cwd,
        get_config=lambda _k, default=None: default,
    )


def _open_scope_with_member(conn, scope_id: str, owner: str, proj: str, *, member: str, role: str, step_name: str, extra_pkt: dict | None = None):
    bus.scope_open(conn, root_swarm_id=scope_id, scope_id=scope_id, owner_session=owner, loop_spec={"project_root": proj})
    bus.roster_upsert(conn, scope_id, member, role_profile=role, role_name=step_name, worktree_path="")
    pkt = {"project_root": proj, **(extra_pkt or {})}
    step_id = bus.step_create(conn, scope_id, step_name, role_profile=role, lane_key=step_name, work_packet=pkt)
    conn.execute(
        "UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?",
        (member, scope_id, step_id),
    )
    conn.commit()
    return step_id


# ── 1. Non-git content_sha256 digest uses deliverable root, not shared host cwd ──


def test_non_git_verdict_content_sha256_distinct_across_shared_session_cwd(env, monkeypatch):
    shared_cwd = env.tmp / "shared-host-cwd"
    shared_cwd.mkdir()
    (shared_cwd / "host.txt").write_text("identical host file\n", encoding="utf-8")

    proj_a = env.tmp / "deliverable-a"
    proj_b = env.tmp / "deliverable-b"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_a / "report.md").write_text("# Deliverable Alpha\nvalue=100\n", encoding="utf-8")
    (proj_b / "report.md").write_text("# Deliverable Beta\nvalue=999\n", encoding="utf-8")

    monkeypatch.setattr(tools, "get_ctx", lambda: _make_ctx(str(shared_cwd)))
    monkeypatch.setattr(tools, "resolve_agent_cwd", lambda _ctx=None: str(shared_cwd))

    digests: dict[str, str] = {}
    for tag, proj in (("a", proj_a), ("b", proj_b)):
        sid = f"sw-363c-sha-{tag}"
        w_sess = f"w-{tag}"
        j_sess = f"j-{tag}"
        w_step = _open_scope_with_member(env.conn, sid, f"owner-{tag}", str(proj), member=w_sess, role="coder", step_name=f"writer-{tag}")
        env.conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (sid, w_step))
        bus.roster_upsert(env.conn, sid, j_sess, role_profile="verifier", role_name=f"qa-{tag}", worktree_path="")
        j_step = bus.step_create(
            env.conn,
            sid,
            f"qa-{tag}",
            role_profile="verifier",
            lane_key=f"qa-{tag}",
            work_packet={"project_root": str(proj), "verify_of_step": w_step, "verify_of_attempt": 1},
        )
        env.conn.execute(
            "UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?",
            (j_sess, sid, j_step),
        )
        env.conn.commit()
        bus.artifact_add(
            env.conn, sid, w_sess, "submit", type_value="delta", body="wrote report.md",
            meta={"status": "done", "files_changed": ["report.md"]}, step_id=w_step, attempt=1, git_tree_sha="",
        )
        bus.evidence_record(env.conn, sid, j_step, 1, j_sess, "check report.md", 0)
        res = json.loads(
            tools.hive_submit(
                {"scope_id": sid, "outcome": "pass", "summary": f"Verified {tag}", "evidence_refs": ["check report.md: exit 0"]},
                session_id=j_sess,
            )
        )
        assert res["ok"] is True, res
        vrow = env.conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='verdict' ORDER BY id DESC LIMIT 1",
            (sid, w_step),
        ).fetchone()
        assert vrow is not None
        meta = json.loads(vrow["meta_json"])
        digests[tag] = str(meta.get("content_sha256") or "")

    assert digests["a"] and digests["b"], digests
    assert digests["a"] != digests["b"], f"Shared host cwd caused digest collision: {digests}"
    host_digest = t_submit._compute_content_sha256_digest(str(shared_cwd))
    assert digests["a"] != host_digest and digests["b"] != host_digest


# ── 2. Pre-open validation, judge read_only=false refusal, inspect & pause_reason ──


@pytest.mark.parametrize("needs_coordinator", [False, True])
def test_launch_validates_steps_before_opening_scope_zero_orphans(env, needs_coordinator: bool):
    before_count = int(env.conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0])
    args = {
        "action": "launch",
        "goal": "Audit docs and write summary",
        "cwd": str(env.proj),
        "needs_coordinator": needs_coordinator,
        "coordinator_opt_in": needs_coordinator,
        "steps": [
            {"name": "res-1", "role": "researcher", "objective": "Write findings", "paths": ["notes.md"]},
        ],
    }
    res = json.loads(tools.hive_scope(args, session_id=f"owner-preopen-{needs_coordinator}"))
    assert res["ok"] is False
    assert res.get("error_code") == "readonly_role_write_paths_forbidden", res
    msg_blob = f"{res.get('error', '')} {res.get('next', '')}"
    assert "ONLY on writer/researcher steps" in msg_blob
    assert "never on verifier/judge" in msg_blob
    after_count = int(env.conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0])
    assert after_count == before_count, f"Expected 0 orphaned scopes, leaked {after_count - before_count}"


@pytest.mark.parametrize("needs_coordinator", [False, True])
def test_explicit_judge_read_only_false_refused_before_open(env, needs_coordinator: bool):
    before_count = int(env.conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0])
    args = {
        "action": "launch",
        "goal": "Implement module and verify it",
        "cwd": str(env.proj),
        "needs_coordinator": needs_coordinator,
        "coordinator_opt_in": needs_coordinator,
        "steps": [
            {"name": "dev-1", "role": "coder", "objective": "Implement app.py", "paths": ["app.py"]},
            {
                "name": "qa-1",
                "role": "verifier",
                "objective": "Verify app.py",
                "read_only": False,
                "review_paths": ["app.py"],
                "depends_on_indices": [0],
            },
        ],
    }
    res = json.loads(tools.hive_scope(args, session_id=f"owner-jro-{needs_coordinator}"))
    assert res["ok"] is False, res
    err_low = str(res.get("error") or "").lower()
    assert "read_only" in err_low and ("verifier" in err_low or "judge" in err_low), res
    after_count = int(env.conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0])
    assert after_count == before_count


def test_inspect_clarifies_scope_profile_vs_default_profile(env, monkeypatch):
    sid = "sw-363c-inspect"
    bus.scope_open(env.conn, root_swarm_id=sid, scope_id=sid, owner_session="owner-i", loop_spec={"project_root": str(env.proj)})
    t_scope._record_scope_profile(env.conn, sid, profile="P5", source="primary_direct")

    fake_hc = SimpleNamespace(
        get_runtime_config_snapshot=lambda: {"values": {"profile": "P3", "max_tokens": 0}}
    )
    monkeypatch.setattr(t_scope, "_hooks_config_module", lambda: fake_hc)

    res = json.loads(tools.hive_scope({"action": "inspect", "scope_id": sid}, session_id="owner-i"))
    assert res["ok"] is True, res
    assert res["scope_profile"] == "P5"
    assert res["profile_source"] == "primary_direct"
    assert "profile" not in res["effective_config"], res["effective_config"]
    assert res["effective_config"].get("default_profile") == "P3"


def test_campaign_pause_and_next_epoch_pass_pause_reason(env, monkeypatch):
    captured: list[dict] = []

    def fake_update(conn, camp_id, **fields):
        captured.append({"campaign_id": camp_id, **fields})
        return {"ok": True, "campaign_id": camp_id, **fields}

    monkeypatch.setattr(bus, "campaign_update", fake_update)
    monkeypatch.setattr(bus, "campaign_get", lambda _c, cid: {"campaign_id": cid, "scope_id": "sw-363c-camp", "state": "active"})
    monkeypatch.setattr(bus, "campaign_list", lambda _c, scope_id="": [{"campaign_id": "camp-1", "scope_id": scope_id or "sw-363c-camp"}])
    monkeypatch.setattr(bus, "epoch_close", lambda *_a, **_kw: {"ok": True})
    monkeypatch.setattr(bus, "check_epoch_breakers", lambda *_a, **_kw: {"tripped": True, "reason": "cost_breaker"})
    monkeypatch.setattr(t_scope, "generate_morning_digest", lambda *_a, **_kw: "digest")
    bus.scope_open(env.conn, root_swarm_id="sw-363c-camp", scope_id="sw-363c-camp", owner_session="owner-c", loop_spec={"project_root": str(env.proj)})

    r_ep = json.loads(
        tools.hive_scope({"action": "campaign_next_epoch", "scope_id": "sw-363c-camp", "campaign_id": "camp-1"}, session_id="owner-c")
    )
    assert r_ep["ok"] is True and r_ep.get("paused") is True
    assert captured[-1]["pause_reason"] == "cost_breaker"

    r_p = json.loads(
        tools.hive_scope({"action": "campaign_pause", "scope_id": "sw-363c-camp", "campaign_id": "camp-1", "reason": "operator_hold"}, session_id="owner-c")
    )
    assert r_p["ok"] is True
    assert captured[-1]["pause_reason"] == "operator_hold"


# ── 3. subscribe_facts, fact-SSOT guidance, hive_memory(kind='fact') & schema budget ──


def test_subscribe_facts_schema_and_launch_persistence(env):
    step_props = schemas.HIVE_SCOPE["parameters"]["properties"]["steps"]["items"]["properties"]
    assert "subscribe_facts" in step_props
    assert "fact" in schemas.HIVE_MEMORY["parameters"]["properties"]["kind"]["enum"]

    # Hard schema budget invariants
    all_compact = json.dumps(schemas.ALL_SCHEMAS, separators=(",", ":"))
    assert len(all_compact) <= 14_000, f"ALL_SCHEMAS exceeded 14000 bytes: {len(all_compact)}"
    assert schemas.MICRO_SCHEMA_MAX_TOKENS <= 800
    for seat, names in schemas.SEAT_MICRO_SCHEMAS.items():
        toks = schemas.estimate_schema_tokens([schemas.MICRO_SCHEMAS[n] for n in names])
        assert toks <= schemas.MICRO_SCHEMA_MAX_TOKENS, f"{seat}={toks}"

    res = json.loads(
        tools.hive_scope(
            {
                "action": "launch",
                "goal": "Produce canonical pricing sheet and consumer summary",
                "cwd": str(env.proj),
                "needs_coordinator": False,
                "auto_team": True,
                "steps": [
                    {"name": "pricing", "role": "coder", "objective": "Compute canonical prices", "paths": ["prices.json"]},
                    {
                        "name": "summary",
                        "role": "coder",
                        "objective": "Summarize canonical prices",
                        "paths": ["summary.md"],
                        "depends_on_indices": [0],
                        "subscribe_facts": ["pricing.unit_usd", "Pricing.Currency"],
                    },
                ],
            },
            session_id="owner-sf",
        )
    )
    assert res["ok"] is True, res
    sid = res["scope_id"]
    row = env.conn.execute(
        "SELECT subscribe_facts_json FROM steps WHERE scope_id=? AND lane_key='summary'",
        (sid,),
    ).fetchone()
    assert row is not None
    subs = json.loads(row["subscribe_facts_json"] or "[]")
    assert subs == ["pricing.unit_usd", "pricing.currency"], subs


def test_fact_ssot_guidance_in_primary_coordinator_worker_packets():
    p_txt = primary_pkt.primary_turn1_launch_instructions()
    c_txt = coord_pkt.guidance({"is_non_code": True})
    w_txt = worker_pkt.guidance({"can_write": True, "is_non_code": True, "scratch_dir": "/tmp/s"})
    for label, txt in (("primary", p_txt), ("coordinator", c_txt), ("worker", w_txt)):
        assert "subscribe_facts" in txt or "facts=[" in txt, f"{label} missing fact-SSOT rule: {txt}"
        if label in ("primary", "coordinator"):
            assert "depends_on" in txt and "subscribe_facts" in txt and "facts=[" in txt, f"{label}: {txt}"


def test_hive_memory_and_inline_facts_alias_fact_to_contract(env):
    sid = "sw-363c-factkind"
    _open_scope_with_member(env.conn, sid, "owner-f", str(env.proj), member="w-f", role="coder", step_name="w-f")

    put_res = json.loads(
        tools.hive_memory(
            {"action": "put", "scope_id": sid, "key": "pricing.pro_usd", "value": 49, "kind": "fact"},
            session_id="w-f",
        )
    )
    assert put_res["ok"] is True, put_res
    assert put_res["kind"] == "contract", put_res

    q_res = json.loads(
        tools.hive_memory(
            {"action": "query", "scope_id": sid, "kind": "fact"},
            session_id="w-f",
        )
    )
    assert q_res["ok"] is True, q_res
    assert any(f.get("key") == "pricing.pro_usd" for f in q_res.get("facts", [])), q_res

    recorded = t_submit._record_inline_facts(
        env.conn,
        sid,
        [{"key": "pricing.enterprise_usd", "value": 199, "kind": "fact"}],
        producer="w-f",
        caller_name="w-f",
    )
    assert recorded and recorded[0]["kind"] == "contract", recorded


# ── 4. Domain-aware visual QA for web UI verifiers ───────────────────────────


def test_parallel_verify_runs_visual_qa_only_for_web_ui_code_scopes(env, monkeypatch):
    calls: list[dict] = []

    def fake_run_visual_check(plan, manifest, file_paths, base, **kw):
        calls.append({"plan": plan, "file_paths": file_paths, "base": str(base), **kw})
        return {
            "checks": [{"name": "visual_qa", "ok": True, "summary": "rendered cleanly"}],
            "meta": {
                "required": True,
                "ok": True,
                "skipped": False,
                "degraded": False,
                "backend": "fake-chromium",
                "errors": [],
                "resource_errors": [],
                "screenshots": {"desktop": "shot.png"},
            },
            "degraded": False,
        }

    monkeypatch.setattr(builtins_oracle, "run_visual_check", fake_run_visual_check)
    monkeypatch.setattr(builtins_oracle, "visual_qa_gate", lambda *_a, **_kw: True)

    # (a) Knowledge-work scope with HTML snippet must stay silent
    nc_dir = env.tmp / "nc-proj"
    nc_dir.mkdir()
    (nc_dir / "index.html").write_text("<h1>Research memo</h1>", encoding="utf-8")
    bus.scope_open(env.conn, root_swarm_id="sw-363c-nc", scope_id="sw-363c-nc", owner_session="owner-nc", loop_spec={"project_root": str(nc_dir), "domain": "research"}, domain_profile="research")
    nc_step = bus.step_create(env.conn, "sw-363c-nc", "res-1", role_profile="researcher", lane_key="res-1", work_packet={"allowed_paths": ["index.html"]})
    nc_scope = bus.scope_get(env.conn, "sw-363c-nc")
    nc_bundle = parallel_verify.precompute_verify_bundle(env.conn, nc_scope, "sw-363c-nc", nc_step)
    assert calls == [], "Visual QA must stay silent on non-code/knowledge-work scopes"
    assert "Visual QA" not in parallel_verify.render_verify_bundle(nc_bundle)

    # (b) Software web-UI scope triggers run_visual_check and renders result
    web_dir = env.tmp / "web-proj"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<!doctype html><html><body>Hi</body></html>", encoding="utf-8")
    bus.scope_open(env.conn, root_swarm_id="sw-363c-web", scope_id="sw-363c-web", owner_session="owner-web", loop_spec={"project_root": str(web_dir), "domain": "software"}, domain_profile="software")
    w_step = bus.step_create(env.conn, "sw-363c-web", "ui-1", role_profile="coder", lane_key="ui-1", work_packet={"allowed_paths": ["index.html"], "worktree_path": str(web_dir)})
    web_scope = bus.scope_get(env.conn, "sw-363c-web")
    web_bundle = parallel_verify.precompute_verify_bundle(env.conn, web_scope, "sw-363c-web", w_step)
    assert len(calls) == 1, f"Expected 1 visual check call, got {len(calls)}"
    fields = parallel_verify.bundle_to_packet_fields(web_bundle)
    assert fields.get("visual_qa", {}).get("ok") is True
    rendered = parallel_verify.render_verify_bundle(fields)
    assert "Visual QA" in rendered and "shot.png" in rendered


def test_judge_packet_web_ui_rule_silent_on_non_ui_and_knowledge_work():
    nc_secs = "\n\n".join(judge_pkt.review_sections({"is_non_code": True, "review_paths": ["index.html"]}))
    assert "headless browser" not in nc_secs.lower()

    be_secs = "\n\n".join(judge_pkt.review_sections({"is_non_code": False, "review_paths": ["api/server.py"]}))
    assert "headless browser" not in be_secs.lower()

    ui_secs = "\n\n".join(judge_pkt.review_sections({"is_non_code": False, "review_paths": ["src/App.tsx", "index.html"]}))
    assert "headless browser" in ui_secs.lower() and "console" in ui_secs.lower()


# ── 5. Workspace root hint for swarm-spaces bash workers & storage block UX ──


def test_worker_packet_emits_workspace_root_for_bash_researcher():
    space = "/data/hermes/plugin-data/hermes-swarm/state/spaces/sec-audit"
    scratch = "/data/hermes/plugin-data/swarm-bus/sessions/s1"
    pkt = worker_pkt.compose(
        {
            "lane_key": "security-privacy",
            "role": "researcher",
            "can_write": False,
            "is_non_code": False,
            "project_root": space,
            "scratch_dir": scratch,
            "objective": "Audit auth endpoints",
        }
    )
    assert space in pkt
    assert "Workspace root" in pkt


def test_pre_tool_storage_block_message_includes_assigned_root_and_scratch(env):
    space = env.hh / "plugin-data" / "hermes-swarm" / "state" / "spaces" / "sec-audit"
    space.mkdir(parents=True)
    scratch = env.hh / "plugin-data" / "swarm-bus" / "sessions" / "sec-1"
    scratch.mkdir(parents=True)
    sid = "sw-363c-rootux"
    bus.scope_open(env.conn, root_swarm_id=sid, scope_id=sid, owner_session="owner-r", loop_spec={"project_root": str(space)})
    bus.roster_upsert(env.conn, sid, "sec-1", role_profile="researcher", role_name="security-privacy", worktree_path="")
    step_id = bus.step_create(
        env.conn,
        sid,
        "security-privacy",
        role_profile="researcher",
        lane_key="security-privacy",
        work_packet={"project_root": str(space), "scratch_dir": str(scratch)},
    )
    env.conn.execute(
        "UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?",
        ("sec-1", sid, step_id),
    )
    env.conn.commit()

    base_msg = "[swarm] Direct access to internal swarm-bus storage is blocked for all sessions."
    enriched = pre_tool._enrich_storage_block_message(base_msg, "sec-1", (sid, sid))
    assert base_msg in enriched
    assert str(space) in enriched
    assert str(scratch) in enriched
    assert "SWARM_WORKSPACE_ROOT" in enriched

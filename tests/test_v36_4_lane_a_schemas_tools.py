"""v0.36.4 Lane A — failing-first regression suite for schemas, skills, commands & tool errors.

Verifies:
1. schemas.py: plain English ("Also accepts:"), dispute in HIVE_MEMORY desc, @all in HIVE_POST to,
   supermajority in quorum_mode, no Wave-0/Loose-In jargon, hard budgets (9 tools, <=14k chars, micro <=800/775).
2. skills/swarm/SKILL.md & skills/swarm-cooperation/SKILL.md: valid hive_task lease example with op='renew',
   no Sovereign/Stratum 1/concierge/needs_you jargon, line & frontmatter description length locks.
3. commands.py: accurate /swarm stop hint in empty history, no raw module-name errors.
4. _tools/common.py: stale_owner (not submit_stale_owner), verification_gate hint & actionable fix example,
   aligned unauthorized recipient (@coordinator), no SQLite write lock / plugin-data/swarm-bus leaks.
5. _tools/collab.py: supermajority alias accepted in quorum_mode, no (CTX-08) leak.
6. _tools/messaging.py: urgency error lists all accepted values.
7. _tools/submit.py: human-facing error says "Independent evidence required" (keeps error_code="sycophancy_guard").
8. _tools/spawn.py & _tools/scope.py: no EL-02 / Vision-Only / P3 pocket jargon leaks.
9. _tools/scope_lifecycle.py: unverified close does not claim "verified", unpriced $0.0000 renders "unpriced"
   in proof capsule HTML and cost_usd=None + cost_status="unknown" in summarize_completion,
   no "two-phase close" leak.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, load

REPO_ROOT = PLUGIN_DIR
bus = load("bus")
commands = load("commands")
init = load("__init__")
schemas = load("schemas")
collab = load("_tools.collab")
common = load("_tools.common")
messaging = load("_tools.messaging")
scope = load("_tools.scope")
scope_lifecycle = load("_tools.scope_lifecycle")
spawn = load("_tools.spawn")
submit = load("_tools.submit")


# ── 1. schemas.py ────────────────────────────────────────────────────────────


def test_schemas_de_slop_and_hard_budgets() -> None:
    assert len(schemas.ALL_SCHEMAS) == 9
    assert len(json.dumps(schemas.ALL_SCHEMAS, separators=(",", ":"))) <= 14_000
    assert len(json.dumps(schemas.ALL_SCHEMAS)) <= 14_000
    assert schemas.MICRO_SCHEMA_MAX_TOKENS <= 800
    coord_toks = schemas.estimate_schema_tokens(
        [schemas.MICRO_SCHEMAS[n] for n in schemas.SEAT_MICRO_SCHEMAS["coordinator"]]
    )
    assert coord_toks <= 775

    # No "Loose-In" jargon in tool descriptions
    for sc in schemas.ALL_SCHEMAS:
        assert "loose-in" not in sc["description"].lower(), sc["name"]
    assert "also accepts:" in schemas.HIVE_SUBMIT["description"].lower()
    assert "partial" in schemas.HIVE_SUBMIT["description"] and "blocker" in schemas.HIVE_SUBMIT["description"]
    assert "also accepts:" in schemas.HIVE_TASK["description"].lower()

    # HIVE_MEMORY mentions dispute
    assert "dispute" in schemas.HIVE_MEMORY["description"].lower()

    # HIVE_POST 'to' mentions '@all'
    assert "@all" in schemas.HIVE_POST["parameters"]["properties"]["to"]["description"]

    # HIVE_REVIEW quorum_mode includes supermajority and documents 2/3
    qm = schemas.HIVE_REVIEW["parameters"]["properties"]["quorum_mode"]
    assert "super" in qm["enum"]
    assert "supermajority" in qm["enum"]
    assert "2/3" in str(qm.get("description") or "")

    # HIVE_SCOPE steps description uses plain English instead of Wave-0
    steps_desc = schemas.HIVE_SCOPE["parameters"]["properties"]["steps"]["description"]
    assert "wave-0" not in steps_desc.lower()


# ── 2. Skills ────────────────────────────────────────────────────────────────


def test_skills_de_slop_and_length_locks() -> None:
    swarm_path = REPO_ROOT / "skills" / "swarm" / "SKILL.md"
    coop_path = REPO_ROOT / "skills" / "swarm-cooperation" / "SKILL.md"
    swarm_txt = swarm_path.read_text(encoding="utf-8")
    coop_txt = coop_path.read_text(encoding="utf-8")

    s_desc, _ = init._parse_skill_frontmatter(swarm_path)  # noqa: SLF001
    c_desc, _ = init._parse_skill_frontmatter(coop_path)  # noqa: SLF001
    assert len(swarm_txt.splitlines()) <= 30
    assert len(s_desc) == 58
    assert len(coop_txt.splitlines()) <= 18
    assert len(c_desc) == 57

    swarm_low = swarm_txt.lower()
    assert "sovereign limits" not in swarm_low
    assert "stratum 1" not in swarm_low
    assert "needs_you" not in swarm_low
    assert "concierge" not in swarm_low
    assert "wave-1" not in swarm_low

    # Broken example fixed in swarm-cooperation
    assert 'hive_task(action="lease", op="renew", paths=["src/**"])' in coop_txt


# ── 3. commands.py ───────────────────────────────────────────────────────────


def test_commands_history_empty_hint_and_no_module_leaks(monkeypatch: pytest.MonkeyPatch) -> None:
    out = commands._render_history({"swarms": [], "repo": "all"}, {"repo": "all"})  # noqa: SLF001
    assert "cancel with /swarm stop" in out.lower()
    assert "finish a swarm" in out.lower()

    cmd_src = (REPO_ROOT / "commands.py").read_text(encoding="utf-8")
    for leaked in (
        "scope_lifecycle not loaded",
        "spaces resolver not loaded",
        "packs not loaded",
        "bus.replay_state_at_seq not loaded",
        "swarm bus not loaded",
        "advanced-delegation reader unavailable",
    ):
        assert leaked not in cmd_src, f"leaked internal module message: {leaked!r}"


# ── 4. _tools/common.py ──────────────────────────────────────────────────────


def test_common_error_hints_and_fix_examples_clean() -> None:
    assert "stale_owner" in common._NEXT_HINTS  # noqa: SLF001
    assert "submit_stale_owner" not in common._NEXT_HINTS  # noqa: SLF001
    assert "verification_gate" in common._NEXT_HINTS  # noqa: SLF001
    assert "verification_gate" in common._FIX_EXAMPLES_BY_CODE  # noqa: SLF001

    # verification_required / verification_gate fix example must NOT suggest read-only status
    for code in ("verification_required", "verification_gate"):
        ex = json.loads(common._fix_example_for("", code, {}))  # noqa: SLF001
        assert ex.get("action") != "status", f"{code} suggested read-only status: {ex}"

    # unauthorized hint & fix_example align on @coordinator
    assert "@coordinator" in common._NEXT_HINTS["unauthorized"]  # noqa: SLF001
    assert common._FIX_EXAMPLES_BY_CODE["unauthorized"]["to"] == "@coordinator"  # noqa: SLF001

    # No internal storage leaks in _NEXT_HINTS
    for key, val in common._NEXT_HINTS.items():  # noqa: SLF001
        assert "sqlite write lock" not in val.lower(), key
        assert "plugin-data/swarm-bus" not in val.lower(), key


# ── 5. _tools/collab.py, messaging.py, submit.py, spawn.py, scope.py ────────


def test_collab_supermajority_and_no_ctx08_leak(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    collab_src = (REPO_ROOT / "_tools" / "collab.py").read_text(encoding="utf-8")
    assert "(CTX-08)" not in collab_src

    db_path = tmp_path / "swarm_bus.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    conn = bus.connect(db_path)
    try:
        sid = "sw-v364a-rev"
        bus.scope_open(conn, root_swarm_id=sid, owner_session="sess-owner-v364a", tier="B", vision_anchor="test", scope_id=sid)
        bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="sess-owner-v364a")
        bus.roster_upsert(conn, sid, "rev1", role_name="verifier", role_profile="verifier", parent_session="coord")
        bus.roster_upsert(conn, sid, "rev2", role_name="critic", role_profile="critic", parent_session="coord")
        bus.roster_upsert(conn, sid, "rev3", role_name="auditor", role_profile="auditor", parent_session="coord")
        res = json.loads(
            collab.hive_review(
                {
                    "action": "open",
                    "scope_id": sid,
                    "artifact_ref": "art:1",
                    "reviewers": ["rev1", "rev2", "rev3"],
                    "quorum_mode": "supermajority",
                },
                session_id="coord",
            )
        )
        assert res["ok"] is True, res
        # 2/3 of 3 reviewers = 2
        assert res["quorum"]["approve"] == 2
    finally:
        conn.close()


def test_messaging_urgency_error_matches_accepted_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "swarm_bus.db"
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    conn = bus.connect(db_path)
    try:
        sid = "sw-v364a-msg"
        bus.scope_open(conn, root_swarm_id=sid, owner_session="sess-owner-v364a", tier="B", vision_anchor="test", scope_id=sid)
        res = json.loads(
            messaging.hive_post(
                {"scope_id": sid, "to": "@all", "message": "hi", "urgency": "bogus"},
                session_id="sess-owner-v364a",
            )
        )
        assert res["ok"] is False
        for valid in ("low", "normal", "high", "urgent", "blocking"):
            assert valid in res["error"].lower(), res["error"]
    finally:
        conn.close()


def test_submit_spawn_scope_jargon_removed() -> None:
    submit_src = (REPO_ROOT / "_tools" / "submit.py").read_text(encoding="utf-8")
    assert '"Sycophancy guard:' not in submit_src
    assert '"Independent evidence required:' in submit_src
    assert 'error_code="sycophancy_guard"' in submit_src

    spawn_src = (REPO_ROOT / "_tools" / "spawn.py").read_text(encoding="utf-8")
    assert "per EL-02" not in spawn_src
    assert "Primary stays Vision-Only" not in spawn_src
    assert "pocket already runs its" not in spawn_src

    scope_src = (REPO_ROOT / "_tools" / "scope.py").read_text(encoding="utf-8")
    assert "zero silent override per EL-02" not in scope_src
    assert "zero silent strip per EL-02" not in scope_src


# ── 6. _tools/scope_lifecycle.py ─────────────────────────────────────────────


def test_scope_lifecycle_unverified_close_and_unpriced_cost() -> None:
    sl_src = (REPO_ROOT / "_tools" / "scope_lifecycle.py").read_text(encoding="utf-8")
    assert "two-phase close is in flight" not in sl_src
    assert "Swarm completed and closed (unverified)." in sl_src

    # Proof capsule HTML renders "unpriced" when cost_status=unknown & cost_usd=0
    html_unpriced = scope_lifecycle._capsule_html(  # noqa: SLF001
        {"scope_id": "sw-u", "goal": "test", "cost": {"cost_usd": 0.0, "cost_status": "unknown", "tokens": 100}},
        "{}",
    )
    assert "unpriced" in html_unpriced.lower()
    assert "$0.0000" not in html_unpriced

    # When priced > 0, renders dollar figure
    html_priced = scope_lifecycle._capsule_html(  # noqa: SLF001
        {"scope_id": "sw-p", "goal": "test", "cost": {"cost_usd": 0.1234, "cost_status": "priced", "tokens": 100}},
        "{}",
    )
    assert "$0.1234" in html_priced

    # summarize_completion returns None cost_usd + cost_status="unknown" for unpriced 0.0
    sum_unk = scope_lifecycle.summarize_completion(
        {"cost": {"cost_usd": 0.0, "cost_status": "unknown", "tokens": 50}},
        verified=False,
    )
    assert sum_unk["cost_usd"] is None
    assert sum_unk["cost_status"] == "unknown"

    sum_priced = scope_lifecycle.summarize_completion(
        {"cost": {"cost_usd": 0.25, "cost_status": "priced", "tokens": 50}},
        verified=True,
    )
    assert sum_priced["cost_usd"] == pytest.approx(0.25)
    assert sum_priced["cost_status"] == "priced"

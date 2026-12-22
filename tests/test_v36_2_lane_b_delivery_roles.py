"""v0.36.2 Lane B failing-first tests: final delivery, Topic Spaces, domain/roles, toolsets."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, load

bus = load("bus")
policies = load("policies")
runtime_state = load("runtime_state")
hooks = load("hooks")
tools = load("tools")
scope_lifecycle = load("_tools.scope_lifecycle")
confinement_roots = load("_tools.confinement_roots")
resolver = load("_spaces.resolver")
bus_profiles = load("_bus.profiles")
worker_pkt = load("_runner.packets.worker")


def _reset_final_notice_state() -> None:
    with runtime_state._SEEN_STEER_LOCK:  # noqa: SLF001
        runtime_state._FINAL_NOTICES_DELIVERED.clear()  # noqa: SLF001
    pre_llm_mod = sys.modules.get("hermes_swarm_pkg._hooks.pre_llm") or load("_hooks.pre_llm")
    if hasattr(pre_llm_mod, "clear_pending_final_notices"):
        pre_llm_mod.clear_pending_final_notices()


@pytest.fixture()
def lane_b_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    db_path = home / "plugin-data" / "hermes-swarm" / "state" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db_path))
    conn = bus.connect(str(db_path))
    _reset_final_notice_state()
    yield {"home": home, "db": db_path, "conn": conn, "tmp": tmp_path}
    _reset_final_notice_state()
    try:
        bus.close_pooled(db_path)
    except Exception:
        pass
    try:
        conn.close()
    except Exception:
        pass


# ── 1. Final delivery truthfulness ────────────────────────────────────────────


def test_closed_scope_final_notice_without_msg_id_is_not_dropped(lane_b_env):
    conn = lane_b_env["conn"]
    sid = "sc-362b-final-0"
    owner = "owner-362b-0"
    bus.scope_open(conn, root_swarm_id=sid, owner_session=owner, tier="B", scope_id=sid)
    bus.scope_close(conn, sid, summary="Done")

    msg = f"[System note: swarm scope={sid} final=1 kind=scope_closed]\nSummary: Finished."
    reason = hooks._stale_notice_block_reason(conn, owner, msg)  # noqa: SLF001
    assert reason is None, f"legitimate final notice with msg_id<=0 must not be dropped: {reason!r}"


def test_final_delivery_marked_on_post_llm_not_pre_llm(lane_b_env):
    conn = lane_b_env["conn"]
    sid = "sc-362b-post-llm"
    owner = "owner-362b-pl"
    bus.scope_open(conn, root_swarm_id=sid, owner_session=owner, tier="B", scope_id=sid)
    mref = bus.post_msg(
        conn, sid, sender_session="coord-1", sender_name="coordinator",
        kind="info", body="Final report ready", to_session=owner, audience="primary",
    )
    mid = int(mref["id"])
    bus.scope_close(conn, sid, summary="Done")

    msg = f"[System note: swarm scope={sid} msg_id={mid} final=1 kind=scope_closed]\nSummary: Done."

    # pre_llm_call must NOT preemptively mark the final notice as delivered.
    res1 = hooks._on_pre_llm_call(session_id=owner, platform="desktop", user_message=msg)  # noqa: SLF001
    assert res1 is None or res1.get("action") != "block"
    assert hooks._has_final_notice_delivered(owner, sid, mid) is False  # noqa: SLF001

    # An aborted/errored turn must NOT mark it delivered either.
    hooks._on_post_llm_call(session_id=owner, error="timeout")  # noqa: SLF001
    assert hooks._has_final_notice_delivered(owner, sid, mid) is False  # noqa: SLF001

    # Re-queue pending via pre_llm_call, then complete normally via post_llm_call -> NOW delivered.
    res2 = hooks._on_pre_llm_call(session_id=owner, platform="desktop", user_message=msg)  # noqa: SLF001
    assert res2 is None or res2.get("action") != "block"
    hooks._on_post_llm_call(session_id=owner)  # noqa: SLF001
    assert hooks._has_final_notice_delivered(owner, sid, mid) is True  # noqa: SLF001

    # Now a duplicate final notice IS blocked truthfully as already delivered.
    res3 = hooks._on_pre_llm_call(session_id=owner, platform="desktop", user_message=msg)  # noqa: SLF001
    assert isinstance(res3, dict) and res3.get("action") == "block"
    assert "delivered above" in res3.get("message", "").lower()


def test_closed_scope_block_copy_honest_when_nothing_delivered(lane_b_env):
    conn = lane_b_env["conn"]
    sid = "sc-362b-honest-copy"
    owner = "owner-362b-hc"
    bus.scope_open(conn, root_swarm_id=sid, owner_session=owner, tier="B", scope_id=sid)
    bus.scope_close(conn, sid, summary="Done")

    non_final = f"[System note: swarm scope={sid} msg_id=99]\nStale ping."
    reason = hooks._stale_notice_block_reason(conn, owner, non_final)  # noqa: SLF001
    assert isinstance(reason, str) and reason
    assert "delivered above" not in reason.lower(), f"must not claim delivered above: {reason!r}"

    # Once a final notice actually finishes delivery, copy MAY say delivered above.
    hooks._mark_final_notice_delivered(owner, sid, 77)  # noqa: SLF001
    reason_after = hooks._stale_notice_block_reason(conn, owner, non_final)  # noqa: SLF001
    assert isinstance(reason_after, str)
    assert "delivered above" in reason_after.lower()


# ── 2. Topic Spaces, exact paths & deliverables/ honesty ──────────────────────


def test_provision_space_dir_does_not_create_empty_deliverables_dir(lane_b_env):
    sp = lane_b_env["home"] / "swarm-spaces" / "20261222-no-empty-deliv-abc123"
    resolver.provision_space_dir(sp)
    assert sp.is_dir()
    assert (sp / "sources").is_dir()
    assert not (sp / "deliverables").exists(), "empty misleading deliverables/ dir must not be eagerly created"
    assert resolver.space_deliverables(sp) == []

    # When a real deliverable file exists, space_deliverables reports its exact relative path.
    (sp / "deliverables").mkdir()
    (sp / "deliverables" / "report.md").write_text("# Report\n", encoding="utf-8")
    assert resolver.space_deliverables(sp) == ["deliverables/report.md"]


def test_init_space_and_completion_receipt_carry_exact_paths_and_deliverables(lane_b_env):
    conn = lane_b_env["conn"]
    space_dir = lane_b_env["home"] / "swarm-spaces" / "20261222-paths-xyz789"
    resolver.provision_space_dir(space_dir)
    (space_dir / "deliverables").mkdir()
    out_file = space_dir / "deliverables" / "pricing.md"
    out_file.write_text("# Pricing\n", encoding="utf-8")

    init_rec = resolver.init_space(
        topic="Pricing",
        conversation_id="conv-362b-paths",
        home=lane_b_env["home"],
        data_dir=lane_b_env["home"],
        base_db_path=lane_b_env["db"],
    )
    assert init_rec["ok"] is True
    assert init_rec["space_path"] == init_rec["project_root"]
    assert isinstance(init_rec["deliverables"], list)

    sid = "sc-362b-receipt"
    owner = "owner-362b-rec"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session=owner,
        tier="B",
        scope_id=sid,
        loop_spec={"project_root": str(space_dir), "space_path": str(space_dir)},
    )
    bus.artifact_add(
        conn,
        sid,
        producer_session="w-1",
        name="pricing.md",
        type_value="report",
        meta={"path": str(out_file), "uri": str(out_file)},
        uri=str(out_file),
    )
    bus.scope_close(conn, sid, summary="Pricing report delivered")

    receipt = scope_lifecycle.build_completion_receipt(conn, sid, project_root=str(space_dir))
    assert receipt["space_path"] == str(space_dir)
    assert receipt["project_root"] == str(space_dir)
    assert any(d.get("path") == str(out_file) for d in receipt["deliverables"])

    compact = scope_lifecycle._compact_close_receipt(receipt, receipt_artifact_id=1)  # noqa: SLF001
    assert compact["space_path"] == str(space_dir)
    assert compact["project_root"] == str(space_dir)
    assert any(d.get("path") == str(out_file) for d in compact["deliverables"])

    summary = scope_lifecycle.summarize_completion(receipt, verified=True)
    assert summary["space_path"] == str(space_dir)
    assert summary["project_root"] == str(space_dir)
    assert str(out_file) in summary["deliverables"]


def test_resolve_ws_dir_token_handles_verbatim_prefix(lane_b_env, monkeypatch: pytest.MonkeyPatch):
    target = lane_b_env["tmp"] / "real-ws"
    target.mkdir()
    monkeypatch.setattr(confinement_roots, "_is_safe_workspace_dir", lambda _p: True)
    if os.name == "nt":
        verbatim = "\\\\?\\" + str(target)
        assert confinement_roots._resolve_ws_dir_token(verbatim) == str(target)  # noqa: SLF001
        assert confinement_roots._resolve_ws_dir_token("\\\\?\\UNC\\server\\share") == ""  # noqa: SLF001
    assert confinement_roots._resolve_ws_dir_token("//server/share") == ""  # noqa: SLF001


def test_shipped_summary_card_renders_exact_paths_reveal_and_existing_css():
    js_path = PLUGIN_DIR / "desktop-src" / "src" / "07b-overview-workstreams.js"
    styles_path = PLUGIN_DIR / "desktop-src" / "src" / "12-styles.js"
    src = js_path.read_text(encoding="utf-8")
    styles = styles_path.read_text(encoding="utf-8")

    idx = src.index("export const ShippedSummaryCard")
    card = src[idx:]
    assert "space_path" in card
    assert "project_root" in card
    assert "deliverablePaths" in card
    assert "handleReveal" in card
    assert "data-hsw-reveal-folder" in card

    # Every .hsw-* class emitted inside ShippedSummaryCard must exist in 12-styles.js
    emitted = set(re.findall(r"hsw-[a-z0-9-]+", card))
    # Exclude non-class data-hsw-* attribute tokens
    attr_tokens = set(re.findall(r"data-(hsw-[a-z0-9-]+)", card))
    class_tokens = emitted - attr_tokens
    missing = sorted(c for c in class_tokens if f".{c}" not in styles)
    assert missing == [], f"ShippedSummaryCard emits undefined CSS classes: {missing}"


# ── 3. Domain scoring, ROLE_ALIASES & artifact hygiene ────────────────────────


@pytest.mark.parametrize(
    "goal",
    [
        "Produce a quarterly budget and capital allocation report",
        "Compare serverless hosting pricing and TCO budget report",
        "Draft an executive capital report with risk matrix",
    ],
)
def test_infer_domain_profile_no_substring_software_hijack(goal: str):
    dom = tools._infer_domain_profile(goal, "", "")  # noqa: SLF001
    assert dom != "software", f"goal={goal!r} wrongly classified as software"


def test_infer_domain_profile_preserves_software_and_other_domains():
    assert tools._infer_domain_profile("Build Python pytest API endpoint and fix bug", "", "") == "software"  # noqa: SLF001
    assert tools._infer_domain_profile("Synthesize peer-reviewed literature survey on battery chemistry", "", "") == "research"  # noqa: SLF001
    assert tools._infer_domain_profile("Write editorial localization guide and Spanish glossary", "", "") == "writing"  # noqa: SLF001
    assert tools._infer_domain_profile("Design Q3 roadmap and milestone plan", "", "") == "planning"  # noqa: SLF001


def test_new_role_aliases_resolve_to_canonical_profiles():
    expected = {
        "research": "researcher",
        "pricing": "analyst",
        "tco": "analyst",
        "synthesis": "synthesizer",
        "dossier": "researcher",
        "editorial": "editor",
    }
    for alias, canon in expected.items():
        assert policies.ROLE_ALIASES.get(alias) == canon
        assert policies.resolve_role_profile(alias, strict=True).name == canon
        assert canon in policies.ROLE_PROFILES


def test_auto_team_plan_domain_aware_and_backward_compatible():
    sw_plan = bus_profiles.auto_team_plan("P3")
    assert sw_plan["lanes"][0]["role"] == "coder"

    res_plan = bus_profiles.auto_team_plan("P3", domain="research")
    assert res_plan["lanes"][0]["role"] == "researcher"
    assert res_plan["first_turn"]["role"] == "researcher"


def test_worker_guidance_includes_deliverable_hygiene_rule():
    for non_code in (False, True):
        text = worker_pkt.guidance({"can_write": True, "is_non_code": non_code, "scratch_dir": "/tmp/s"})
        assert "@handles" in text and "(Step N)" in text, f"missing deliverable hygiene rule (non_code={non_code}): {text}"


# ── 4. Expanded toolset audit, browser_* enforcement & 'web' on judges ────────


def test_dropped_parent_toolsets_case_insensitive_and_breakdown():
    parent = ["FILE", "Terminal", "mcp__jira", "notes"]
    dropped = policies.dropped_parent_toolsets("researcher", parent)
    # 'FILE' matches researcher's 'file' case-insensitively so must NOT be dropped.
    assert "FILE" not in dropped
    assert "notes" in dropped
    assert "mcp__jira" not in dropped

    # Explicit toolsets restricts mcp__jira -> reported under dropped_mcp, not not_in_role_profile.
    report = policies.toolset_inheritance_report("researcher", parent, explicit_toolsets=["file"])
    assert "mcp__jira" in report["dropped_mcp"]
    assert "mcp__jira" not in report["not_in_role_profile"]
    assert "notes" in report["not_in_role_profile"]
    assert "notes" not in report["dropped_mcp"]

    eff = policies.resolve_effective_capabilities("researcher", parent_toolsets=parent, explicit_toolsets=["file"])
    assert "mcp__jira" in eff.dropped_mcp
    assert "notes" in eff.not_in_role_profile


def test_browser_tool_enforcement_against_allowed_toolsets():
    # coder lacks 'browser' in allowed_toolsets by default
    assert "browser" not in policies.ROLE_PROFILES["coder"].allowed_toolsets
    assert policies.is_browser_tool_allowed("browser_exec", "coder", is_owner=False) is False
    assert policies.is_browser_tool_allowed("browser_navigate", "coder", is_owner=False) is False
    assert policies.is_browser_tool_allowed("browser_exec", "coder", is_owner=True) is True
    assert policies.is_browser_tool_allowed("browser_exec", "coder", allowed_toolsets=["file", "browser"], is_owner=False) is True
    # verifier has 'browser'
    assert policies.is_browser_tool_allowed("browser_exec", "verifier", is_owner=False) is True
    # non-browser tools unaffected
    assert policies.is_browser_tool_allowed("read_file", "coder", is_owner=False) is True


@pytest.mark.parametrize("judge_role", ["verifier", "breaker", "critic"])
def test_judges_have_web_toolset(judge_role: str):
    assert "web" in policies.ROLE_PROFILES[judge_role].allowed_toolsets

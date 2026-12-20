"""Wave 3B — Substantive 3-Tier Brain guards, real ledger transitions & scope confinement.

Hermetic tests using ``tmp_path`` and synthetic identifiers only (zero LLM/network calls).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from _kit import load

brain = load("_brain.__init__")
layout = load("_brain.layout")
ledger = load("_brain.ledger")
lease_desk = load("_brain.lease_desk")
fold_up = load("_brain.fold_up")
shift_ritual = load("_brain.shift_ritual")
recitation = load("_brain.recitation")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_SWARM_DATA_DIR", raising=False)
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    project = tmp_path / "proj-w3b"
    project.mkdir(parents=True, exist_ok=True)
    bus_root = home / "plugin-data" / "swarm-bus"
    bus_root.mkdir(parents=True, exist_ok=True)
    shift_ritual.reset_state()
    layout.reset_ram_brain_for_tests()
    yield {"tmp": tmp_path, "home": home, "project": project, "bus": bus_root, "scope": "scope-w3b"}
    shift_ritual.reset_state()
    layout.reset_ram_brain_for_tests()


# ── 1. Zero-placeholder guards: shift_start_packet & recitation ──────────────
def test_shift_start_packet_empty_on_template_brain(env):
    project = env["project"]
    info = brain.ensure_project_brain(project, primary_session="sess-p", domain="core")
    assert info["ok"]
    bdir = Path(info["brain_dir"])
    assert json.loads((bdir / "ledger.json").read_text(encoding="utf-8")) == []

    # Template-only NORTH_STAR + empty ledger + header-only HANDOVER must inject NOTHING.
    assert shift_ritual.shift_start_packet(project_root=project) == ""
    assert (
        shift_ritual.shift_start_packet_for_session(
            "sess-turn1", project_root=project, is_subagent=False
        )
        == ""
    )

    # Because nothing was emitted, the same session still gets oriented once real facts land.
    ledger.upsert(
        project,
        [
            {
                "id": "REQ-1",
                "domain": "core",
                "requirement": "Persist session checkpoints atomically",
                "acceptance_check": "pytest tests/test_checkpoints.py -q",
            }
        ],
    )
    pkt = shift_ritual.shift_start_packet_for_session(
        "sess-turn1", project_root=project, is_subagent=False
    )
    assert "[SHIFT-START ORIENTATION" in pkt
    assert "REQ-1" in pkt
    assert "Persist session checkpoints atomically" in pkt
    assert "(the milestone horizon" not in pkt.lower()
    assert "(no summary provided)" not in pkt.lower()
    # One-shot per (session, brain_dir) after a real packet was emitted.
    assert (
        shift_ritual.shift_start_packet_for_session(
            "sess-turn1", project_root=project, is_subagent=False
        )
        == ""
    )


def test_recitation_primary_pulse_skips_template_and_empty_ledger(env):
    project = env["project"]
    brain.ensure_project_brain(project, primary_session="sess-p", domain="core")
    pulse = recitation.build_pulse("primary", project_root=str(project))
    assert "(the milestone horizon" not in pulse.lower()
    assert "0/0 verified" not in pulse


# ── 2. Zero-placeholder guards: write_handover_entry / append / fold-up ──────
@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"summary": ""},
        {"summary": "   "},
        {"summary": "TODO"},
        {"summary": "TBD"},
        {"summary": "<placeholder>"},
        {"summary": "(no summary provided)"},
        {"summary": "Scope close"},
        {"summary": "Scope pause", "state": "scope sc-1 action=pause"},
        {
            "summary": "User requested /swarm wrap before shift end",
            "state": "session=s1 scope=sc-1",
            "next_priority": "Resume from the latest HANDOVER entry and continue the active lane.",
        },
        {
            "summary": "Placeholder",
            "completed": ["- (none recorded)"],
            "dead_ends": ["(none yet)"],
            "findings": ["n/a"],
            "next_priority": "Continue from the handoff",
        },
        {
            "ledger_items": [{"id": "BAD-1", "requirement": "TODO"}],
        },
    ],
)
def test_write_handover_entry_rejects_empty_and_boilerplate(env, kwargs):
    project = env["project"]
    res = shift_ritual.write_handover_entry(
        project_root=project,
        event="pause",
        scope_id="sc-empty",
        **kwargs,
    )
    assert res["ok"] is True
    assert res.get("skipped") is True
    assert res.get("reason") == "empty_or_placeholder_handover"
    # Zero filesystem pollution on skipped placeholder calls.
    bdir = layout.brain_dir(project)
    assert not bdir.exists()


def test_write_handover_entry_omits_empty_sections_for_real_content(env):
    project = env["project"]
    res = shift_ritual.write_handover_entry(
        project_root=project,
        event="pause",
        scope_id="sc-real",
        summary="Landed retry backoff for webhook delivery",
        next_priority="Add jitter bounds regression test",
    )
    assert res["ok"] is True and not res.get("skipped")
    entry = res["entry"]
    assert "Landed retry backoff for webhook delivery" in entry
    assert "Add jitter bounds regression test" in entry
    assert "(none recorded)" not in entry
    assert "(no summary provided)" not in entry
    assert "### Ruled-Out Dead Ends" not in entry
    assert "### Folded Verified Findings" not in entry


def test_append_handover_and_add_dead_end_reject_placeholders(env):
    project = env["project"]
    brain.ensure_project_brain(project, primary_session="sess-p", domain="core")
    bad = fold_up.append_handover(
        project,
        "## Handover — 2026-01-01 00:00:00 UTC — scope sc-1\n\n### Summary\n(no summary provided)\n\n### Ruled-Out Dead Ends\n- (none recorded)\n",
    )
    assert bad["ok"] is False and bad.get("skipped") is True
    assert fold_up.read_handover(project)["count"] == 0

    bus = env["bus"]
    scope = env["scope"]
    brain.ensure_mission(bus, scope, workstreams=["core"])
    lease = brain.create_lease(bus, scope, "S-1", "@worker", ws_slug="core", objective="Build parser")
    ldir = Path(lease["lease_dir"])
    assert lease_desk.add_dead_end(ldir, "TODO") is False
    assert lease_desk.add_dead_end(ldir, "(none recorded)") is False
    assert lease_desk.add_dead_end(ldir, "Regex backtracking stalled on nested braces") is True

    # Fold empty lease with no evidence/findings: deletes lease cleanly, writes no empty EVIDENCE stub.
    lease2 = brain.create_lease(bus, scope, "S-2", "@worker", ws_slug="core", objective="Check config")
    ldir2 = Path(lease2["lease_dir"])
    folded = brain.fold_up_lease(bus, scope, "S-2", "@worker", ws_slug="core", outcome="done")
    assert folded["ok"] is True and folded["deleted"] is True and not ldir2.exists()
    ws = brain.workstream_dir(bus, scope, "core")
    assert "(none recorded)" not in (ws / "EVIDENCE.md").read_text(encoding="utf-8")
    assert "(none recorded)" not in (ws / "RESEARCH.md").read_text(encoding="utf-8")


# ── 3. Real ledger upsert/flip transitions & integrity guards ────────────────
def test_ledger_rejects_placeholders_and_wires_scope_step_transitions(env):
    project = env["project"]
    brain.ensure_project_brain(project, primary_session="sess-p", domain="api")

    # Placeholder requirement rejected.
    for bad_req in ("TODO", "TBD", "(none recorded)", "...", "<placeholder>"):
        with pytest.raises(ledger.LedgerError):
            ledger.upsert(project, [{"id": "BAD", "requirement": bad_req}])
    with pytest.raises(ledger.LedgerError):
        ledger.write_ledger(project, [{"id": "BAD", "requirement": "placeholder"}])
    assert ledger.read_ledger(project) == []

    # Placeholder-only plan produces zero stub rows.
    empty_plan = ledger.record_scope_plan(
        project,
        scope_id="sc-plan",
        steps=[{"step_id": 1, "objective": "TODO"}],
        goal="TBD",
        domain="api",
    )
    assert empty_plan["ok"] is True and empty_plan.get("skipped_empty") is True
    assert ledger.read_ledger(project) == []

    # Real scope plan upserts genuine step facts (skipping placeholder step).
    plan = ledger.record_scope_plan(
        project,
        scope_id="sc-plan",
        domain="api",
        steps=[
            {
                "step_id": 1,
                "objective": "Validate cursor pagination bounds",
                "acceptance_check": "pytest tests/test_pagination.py -q",
                "workstream": "api",
            },
            {"step_id": 2, "objective": "(deliverable objective not provided)"},
        ],
    )
    assert plan["ok"] is True
    assert plan["upserted"] == ["sc-plan:1"]
    assert plan["skipped"] == 1

    # Placeholder verifier is refused on flip.
    with pytest.raises(ledger.LedgerError):
        ledger.flip(project, ["sc-plan:1"], verified_by="TODO")
    bad_ver = ledger.record_step_verified(
        project, scope_id="sc-plan", step_id=1, verified_by="n/a"
    )
    assert bad_ver["ok"] is False

    # Real verification flips false -> true with verifier + evidence.
    ver = ledger.record_step_verified(
        project,
        scope_id="sc-plan",
        step_id=1,
        verified_by="verifier-a",
        evidence_ref="pytest tests/test_pagination.py -q",
    )
    assert ver["ok"] is True and ver["flipped"] == ["sc-plan:1"]
    by_id = {it["id"]: it for it in ledger.read_ledger(project)}
    assert by_id["sc-plan:1"]["passes"] is True
    assert by_id["sc-plan:1"]["verified_by"] == "verifier-a"

    # Step missing from ledger is upserted first then flipped atomically when real step facts exist.
    ver2 = ledger.record_step_verified(
        project,
        scope_id="sc-plan",
        step_id=3,
        step={
            "step_id": 3,
            "objective": "Reject negative page sizes with HTTP 400",
            "acceptance_check": "pytest tests/test_pagination.py -k neg -q",
            "workstream": "api",
        },
        verified_by="verifier-b",
        evidence_ref="pytest tests/test_pagination.py -k neg -q",
    )
    assert ver2["ok"] is True
    assert ver2["upserted"] == ["sc-plan:3"]
    assert ver2["flipped"] == ["sc-plan:3"]
    by_id = {it["id"]: it for it in ledger.read_ledger(project)}
    assert by_id["sc-plan:3"]["passes"] is True
    assert by_id["sc-plan:3"]["requirement"] == "Reject negative page sizes with HTTP 400"


def test_handover_and_close_scope_fold_wire_real_ledger_transitions(env):
    project = env["project"]
    bus = env["bus"]
    scope = "sc-close-w3b"

    # Handover wires real ledger upsert + flip atomically.
    ho = shift_ritual.write_handover_entry(
        project_root=project,
        event="checkpoint",
        scope_id=scope,
        summary="Completed schema migration guardrails",
        ledger_items=[
            {"id": "M-10", "domain": "db", "requirement": "Guard against empty rollback SQL"},
            {"id": "M-11", "domain": "db", "requirement": "Verify index creation idempotency"},
        ],
        verified_items=[{"id": "M-10", "evidence_ref": "pytest tests/test_migrations.py -q"}],
        verified_by="verifier-db",
    )
    assert ho["ok"] is True and not ho.get("skipped")
    assert ho["ledger"]["upserted"] == ["M-10", "M-11"]
    assert ho["ledger"]["flipped"] == ["M-10"]
    items = {it["id"]: it for it in ledger.read_ledger(project)}
    assert items["M-10"]["passes"] is True
    assert items["M-11"]["passes"] is False

    # close_scope_fold upserts new verified requirement item (false -> true) & leaves bare unknown IDs alone.
    brain.ensure_mission(bus, scope, workstreams=["db"])
    closed = fold_up.close_scope_fold(
        bus,
        scope,
        project,
        domain="db",
        ledger_items=[{"id": "M-12", "domain": "db", "requirement": "Log migration duration in ms"}],
        verified_items=[
            {"id": "M-11", "verified_by": "verifier-db", "evidence_ref": "pytest -q"},
            {
                "id": "M-13",
                "domain": "db",
                "requirement": "Block destructive DROP without flag",
                "verified_by": "verifier-db",
                "evidence_ref": "pytest tests/test_safety.py -q",
            },
            "NOPE-UNKNOWN",
        ],
        summary="Migration safety workstream closed cleanly",
    )
    assert closed["ok"] is True
    assert set(closed["upserted"]) == {"M-12", "M-13"}
    assert set(closed["flipped"]) == {"M-11", "M-13"}
    assert closed["unknown_verified"] == ["NOPE-UNKNOWN"]
    items = {it["id"]: it for it in ledger.read_ledger(project)}
    assert items["M-11"]["passes"] is True
    assert items["M-12"]["passes"] is False
    assert items["M-13"]["passes"] is True
    assert "NOPE-UNKNOWN" not in items


# ── 4. Invalid "all" pseudo-scope rejection & path confinement ───────────────
@pytest.mark.parametrize("bad_scope", ["all", "ALL", " all ", "*", "__all__", ""])
def test_mission_helpers_reject_all_and_invalid_pseudo_scopes(env, bad_scope):
    bus = env["bus"]
    project = env["project"]

    assert layout.is_invalid_scope_id(bad_scope) is True
    with pytest.raises(ValueError):
        layout.scope_segment(bad_scope)
    with pytest.raises(ValueError):
        layout.mission_root(bus, bad_scope, create=True)
    with pytest.raises(ValueError):
        layout.coordinator_dir(bus, bad_scope, create=True)
    with pytest.raises(ValueError):
        layout.workstream_dir(bus, bad_scope, "core", create=True)
    with pytest.raises(ValueError):
        layout.leases_root(bus, bad_scope, create=True)
    if bad_scope.strip():
        with pytest.raises(ValueError):
            layout.external_scope_state_dir(bad_scope)
        with pytest.raises(ValueError):
            layout.lease_dir(bus, bad_scope, 1, "@worker")

    assert lease_desk.ensure_mission(bus, bad_scope)["ok"] is False
    assert lease_desk.ensure_workstream(bus, bad_scope, "core")["ok"] is False
    assert lease_desk.create_lease(bus, bad_scope, 1, "@worker")["ok"] is False
    assert fold_up.fold_up_lease(bus, bad_scope, 1, "@worker")["ok"] is False
    assert fold_up.close_scope_fold(bus, bad_scope, project)["ok"] is False
    assert shift_ritual.resolve_mission_dir(bus, bad_scope) is None
    assert shift_ritual.resolve_lease_dir(bus_root=bus, scope_id=bad_scope, step_id=1) == ""
    assert shift_ritual.resolve_workstream_dir(bus_root=bus, scope_id=bad_scope, ws_slug="core") == ""
    assert layout.flush_ram_brain_to_disk(bad_scope, bus_root=bus, project_root=str(project))["ok"] is False

    # Confirm missions/all was NEVER created.
    mroot = layout.missions_root(bus)
    assert not (mroot / "all").exists()
    assert not (mroot / "ALL").exists()


def test_path_confinement_blocks_traversal_in_ram_flush_and_lease_lookup(env):
    bus = env["bus"]
    project = env["project"]
    scope = "sc-confine"
    escaped = env["tmp"] / "escape-target"
    escaped.mkdir(parents=True, exist_ok=True)

    # Traversal inside packet lease_dir is rejected.
    trav = str(layout.leases_root(bus, scope) / ".." / ".." / "escape-target")
    assert (
        shift_ritual.resolve_lease_dir(
            step_pkt={"brain_lease_dir": trav}, bus_root=bus, scope_id=scope, step_id=1
        )
        == ""
    )
    assert (
        shift_ritual.resolve_lease_dir(
            step_pkt={"brain_lease_dir": str(escaped)}, bus_root=bus, scope_id=scope, step_id=1
        )
        == ""
    )
    # Foreign directory whose parent happens to be named "leases" is also rejected.
    foreign_lease = env["tmp"] / "foreign" / "leases" / "spoofed_worker_abcd"
    foreign_lease.mkdir(parents=True, exist_ok=True)
    assert (
        shift_ritual.resolve_lease_dir(
            step_pkt={"brain_lease_dir": str(foreign_lease)}, bus_root=bus, scope_id=scope, step_id=1
        )
        == ""
    )
    assert (
        shift_ritual.resolve_lease_dir(
            step_pkt={"brain_lease_dir": str(foreign_lease)}, bus_root=bus, scope_id="", step_id=0
        )
        == ""
    )

    # RAM flush skips unsafe lease_ids and omits boilerplate handover sections.
    layout.ram_brain_init(scope, project_root=str(project), goal="Ship confined flush")
    with layout._RAM_LOCK:
        layout._RAM_BRAIN[scope]["leases"]["evil"] = {
            "lease_id": "../escape-target",
            "step_id": "1",
            "role": "worker",
            "checklist": [],
            "notes": [],
            "dead_ends": [],
        }
    res = layout.flush_ram_brain_to_disk(scope, bus_root=bus, project_root=str(project), reason="test")
    assert res["ok"] is True
    assert not (env["tmp"] / "escape-target" / "COMPASS.md").exists()
    handover_txt = (layout.brain_dir(project) / "HANDOVER.md").read_text(encoding="utf-8")
    assert "Ship confined flush" in handover_txt
    assert "(none recorded)" not in handover_txt

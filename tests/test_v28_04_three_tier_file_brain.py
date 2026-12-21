"""Wave 28.4A — 3-tier file brain core (single-writer ownership + fold-up GC).

Hermetic tests: throwaway ``HERMES_HOME``/bus root, zero LLM/network calls.

| behaviour | test |
|---|---|
| Tier 1/2/3 layout names, idempotent brain, ownership keys | ``test_tier_layout_ensure_brain_and_ownership_keys`` |
| Helpers are stateless and create zero lease dirs | ``test_helpers_are_stateless_and_create_zero_lease_dirs`` |
| Ledger atomic, blocks requirement deletion/rewrite, verified-only flips | ``test_ledger_is_atomic_and_blocks_deletion_and_rewrite`` |
| 0 file-write collisions across Primary/Coordinator/3 Leads/12 Workers |
  ``test_zero_file_write_collisions_across_primary_coordinator_leads_and_workers`` |
| Attempt-2 receives Attempt-1's Ruled-Out Dead Ends | ``test_attempt_two_receives_attempt_one_ruled_out_dead_ends`` |
| scope_close leaves 0 lease folders and retains domain-indexed knowledge | ``test_scope_close_leaves_zero_lease_folders_and_domain_knowledge`` |
| HANDOVER rolling window (10 default, 0 = unlimited) + archive | ``test_handover_rolling_window_and_zero_unlimited`` |
| Fold-up fails safe on a missing/helper lease | ``test_fold_up_is_failsafe_for_missing_and_helper_leases`` |
"""

from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from _kit import load

brain = load("_brain.__init__")
layout = load("_brain.layout")
ledger = load("_brain.ledger")
lease_desk = load("_brain.lease_desk")
fold_up = load("_brain.fold_up")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_SWARM_DATA_DIR", raising=False)
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    bus_root = home / "plugin-data" / "swarm-bus"
    bus_root.mkdir(parents=True, exist_ok=True)
    return {"tmp": tmp_path, "home": home, "project": project, "bus": bus_root, "scope": "scope-284a"}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ── layout / tier naming ────────────────────────────────────────────────────
def test_tier_layout_ensure_brain_and_ownership_keys(env):
    project = env["project"]
    bus = env["bus"]
    scope = env["scope"]

    info = brain.ensure_project_brain(project, primary_session="sess-primary", domain="Inference Cache")
    assert info["ok"], info
    bdir = layout.brain_dir(project)
    assert Path(info["brain_dir"]) == bdir
    assert not (project / ".swarm").exists()
    assert (bdir / "NORTH_STAR.md").is_file()
    assert (bdir / "ledger.json").is_file()
    assert (bdir / "HANDOVER.md").is_file()
    assert (bdir / "domains" / "inference-cache" / "BRIEF.md").is_file()
    assert json.loads(_read(bdir / "ledger.json")) == []
    north = _read(bdir / "NORTH_STAR.md")
    assert "sess-primary" in north and "Out-of-Scope Fence" in north
    assert "inference-cache" in _read(bdir / "domains" / "inference-cache" / "BRIEF.md")

    # Idempotent: a Primary edit to NORTH_STAR.md is never clobbered.
    (bdir / "NORTH_STAR.md").write_text("# North Star\n\nPRIMARY HAND EDIT\n", encoding="utf-8")
    again = brain.ensure_project_brain(project, primary_session="sess-primary", domain="Inference Cache")
    assert again["ok"] and again["created"] == []
    assert "PRIMARY HAND EDIT" in _read(bdir / "NORTH_STAR.md")

    # Single-writer ownership keys for Tier 1.
    assert layout.owner_for(bdir / "NORTH_STAR.md") == "primary"
    assert layout.owner_for(bdir / "HANDOVER.md") == "primary"
    assert layout.owner_for(bdir / "ledger.json") == "ledger"
    assert layout.owner_for(bdir / "domains" / "inference-cache" / "BRIEF.md") == "domain:inference-cache"

    # Tier 2: missions root matches plugin-data/hermes-swarm/state/missions/<scope_id> (EL-26 unified state root).
    mission = brain.mission_root(bus, scope)
    assert mission == env["home"] / "plugin-data" / "hermes-swarm" / "state" / "missions" / scope
    m = brain.ensure_mission(bus, scope, workstreams=["auth", "cache", "docs"])
    assert m["ok"], m
    coord = mission / "coordinator"
    assert (coord / "PLAN.json").is_file()
    assert (coord / "FOCUS.md").is_file()
    assert (coord / "OPS_LOG.md").is_file()
    assert json.loads(_read(coord / "PLAN.json"))["workstreams"] == ["auth", "cache", "docs"]
    ws = brain.workstream_dir(bus, scope, "auth")
    assert ws == mission / "workstreams" / "auth"
    for name in ("WS_PLAN.md", "RESEARCH.md", "EVIDENCE.md"):
        assert (ws / name).is_file()
    assert layout.owner_for(coord / "PLAN.json") == "coordinator"
    assert layout.owner_for(ws / "RESEARCH.md") == "lead:auth"

    # Tier 3: lease id = <step_id>_<role>_<hash4> with the four flight-recorder entries.
    step_id, role = "S-1", "@coder"
    expected = mission / "leases" / layout.lease_id(step_id, role)
    assert layout.lease_dir(bus, scope, step_id, role) == expected
    assert re.fullmatch(r"s-1_coder_[0-9a-f]{4}", expected.name)
    created = brain.create_lease(
        bus,
        scope,
        step_id,
        role,
        ws_slug="auth",
        objective="Fix token refresh",
        allowed_paths=["src/auth/**"],
        reporting_line="@lead (auth)",
    )
    assert created["ok"] and created["attempt"] == 1
    assert Path(created["lease_dir"]) == expected
    assert (expected / "COMPASS.md").is_file()
    assert (expected / "CHECKLIST.json").is_file()
    assert (expected / "NOTES.md").is_file()
    assert (expected / "raw_logs").is_dir()
    compass = _read(expected / "COMPASS.md")
    for section in (
        "1. My Seat & Workstream",
        "2. My Exact Deliverable Objective",
        "3. My Allowed Paths / Remote SSH Target",
        "4. What Is Outside My Scope",
        "5. My Reporting Line",
    ):
        assert section in compass
    assert "Fix token refresh" in compass and "src/auth/**" in compass
    assert layout.owner_for(expected / "COMPASS.md") == f"worker:{expected.name}"


# ── Helpers are stateless ───────────────────────────────────────────────────
def test_helpers_are_stateless_and_create_zero_lease_dirs(env):
    bus = env["bus"]
    scope = env["scope"]
    brain.ensure_mission(bus, scope, workstreams=["auth"])
    mission = brain.mission_root(bus, scope)
    helpers = ["@briefer", "@chore", "@toolsmith", "@secretary", "@refinery", "@stewards"]
    assert set(brain.HELPER_ROLES) == {"briefer", "chore", "toolsmith", "secretary", "refinery", "stewards"}
    for idx, role in enumerate(helpers):
        assert brain.is_helper_role(role) is True
        assert brain.lease_dir(bus, scope, f"H-{idx}", role) is None
        res = brain.create_lease(
            bus, scope, f"H-{idx}", role, ws_slug="auth", objective="One-shot helper micro-packet"
        )
        assert res["ok"] and res["stateless"] is True and res["helper"] is True
        assert res["lease_dir"] is None and res["created"] is False
        folded = brain.fold_up_lease(bus, scope, f"H-{idx}", role, ws_slug="auth")
        assert folded["ok"] and folded["stateless"] is True and folded["deleted"] is False
    # Zero lease directories were ever created for Helpers.
    leases = mission / "leases"
    assert not leases.exists(), "Helpers must never create a lease directory"
    assert list(mission.rglob("COMPASS.md")) == []
    # A real Worker still gets exactly one lease directory.
    worker = brain.create_lease(bus, scope, "S-helper-check", "@worker", ws_slug="auth", objective="real work")
    assert worker["ok"] and not worker["stateless"]
    dirs = [p for p in leases.iterdir() if p.is_dir()]
    assert len(dirs) == 1 and dirs[0] == Path(worker["lease_dir"])


# ── Ledger anti-amnesia & atomicity ─────────────────────────────────────────
def test_ledger_is_atomic_and_blocks_deletion_and_rewrite(env):
    project = env["project"]
    info = brain.ensure_project_brain(project, primary_session="sess-primary", domain="auth")
    bdir = Path(info["brain_dir"])

    ledger.upsert_ledger_items(
        project,
        [
            {
                "id": "M-01",
                "domain": "auth",
                "requirement": "Refresh tokens rotate on use",
                "acceptance_check": "pytest tests/test_auth_tokens.py -q",
            },
            {
                "id": "M-02",
                "domain": "cache",
                "requirement": "Prefix blocks align across workers",
                "acceptance_check": "pytest tests/test_radix_prefix.py -q",
            },
        ],
    )
    items = ledger.read_ledger(project)
    assert [it["id"] for it in items] == ["M-01", "M-02"]
    assert all(it["passes"] is False and it["verified_by"] is None for it in items)
    assert ledger.read_ledger(bdir) == items  # brain dir resolves to the same ledger
    assert ledger.read_ledger(bdir / "ledger.json") == items

    # Anti-amnesia: deleting an existing requirement is refused and disk is untouched.
    with pytest.raises(ledger.LedgerIntegrityError):
        ledger.write_ledger(project, items[:-1])
    # Anti-amnesia: rewriting requirement text is refused.
    rewritten = [dict(items[0], requirement="Ship it (shortcut)"), dict(items[1])]
    with pytest.raises(ledger.LedgerIntegrityError):
        ledger.write_ledger(project, rewritten)
    with pytest.raises(ledger.LedgerIntegrityError):
        ledger.upsert_ledger_items(project, [{"id": "M-01", "requirement": "Different text"}])
    # Requirement text on disk is byte-for-byte intact.
    assert ledger.read_ledger(project)[0]["requirement"] == "Refresh tokens rotate on use"

    # passes cannot flip true -> false, and true requires a verifier.
    flipped = ledger.flip_ledger_items(project, ["M-01"], verified_by="verifier-1", evidence_ref="pytest -q")
    assert len(flipped) == 1 and flipped[0]["passes"] is True
    assert flipped[0]["verified_by"] == "verifier-1" and flipped[0]["evidence_ref"] == "pytest -q"
    with pytest.raises(ledger.LedgerError):
        ledger.flip_ledger_items(project, ["M-02"], verified_by="", strict=True)
    with pytest.raises(ledger.LedgerError):
        ledger.flip_ledger_item(project, "NOPE-99", verified_by="verifier-1")
    verified_items = ledger.read_ledger(project)
    reopened = [dict(verified_items[0], passes=False), dict(verified_items[1])]
    with pytest.raises(ledger.LedgerIntegrityError):
        ledger.write_ledger(project, reopened)
    with pytest.raises(ledger.LedgerIntegrityError):
        ledger.upsert_ledger_items(project, {"id": "M-01", "passes": False})

    # Atomic file: valid pretty JSON, no temp litter in the brain dir.
    on_disk = json.loads(_read(bdir / "ledger.json"))
    assert isinstance(on_disk, list) and [it["id"] for it in on_disk] == ["M-01", "M-02"]
    assert not [name for name in os.listdir(bdir) if name.endswith(".tmp")]

    # Concurrent flips from 8 threads never lose an update (single transactional writer).
    bulk = [
        {"id": f"T-{i:02d}", "domain": "auth", "requirement": f"Atomic requirement {i}", "acceptance_check": "true"}
        for i in range(8)
    ]
    ledger.upsert_ledger_items(project, bulk)

    def _flip(idx: int) -> str:
        out = ledger.flip_ledger_items(project, [f"T-{idx:02d}"], verified_by=f"verifier-{idx}")
        return out[0]["id"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        done_ids = list(pool.map(_flip, range(8)))
    assert sorted(done_ids) == [f"T-{i:02d}" for i in range(8)]
    final = {it["id"]: it for it in ledger.read_ledger(project)}
    assert all(final[f"T-{i:02d}"]["passes"] is True for i in range(8))
    assert len(final) == 10 and final["M-02"]["passes"] is False


# ── 0 file-write collisions across the whole cast ───────────────────────────
def test_zero_file_write_collisions_across_primary_coordinator_leads_and_workers(env):
    project = env["project"]
    bus = env["bus"]
    scope = env["scope"]
    brain.ensure_project_brain(project, primary_session="sess-primary", domain="auth")
    brain.ensure_mission(bus, scope, workstreams=["ws-0", "ws-1", "ws-2"])
    bdir = project / ".swarm" / "brain"
    mission = brain.mission_root(bus, scope)

    north_star = bdir / "NORTH_STAR.md"
    handover = bdir / "HANDOVER.md"
    coord = brain.coordinator_dir(bus, scope)
    leads_ws = [brain.workstream_dir(bus, scope, f"ws-{i}") for i in range(3)]
    workers = []
    for idx in range(12):
        ws = f"ws-{idx % 3}"
        lease = brain.create_lease(
            bus,
            scope,
            f"S-{idx:02d}",
            "@worker",
            ws_slug=ws,
            objective=f"Worker objective {idx}",
            allowed_paths=[f"ws-{idx % 3}/**"],
            reporting_line=f"@lead ({ws})",
        )
        assert lease["ok"]
        workers.append(lease)

    def _primary() -> list[Path]:
        paths: list[Path] = []
        for i in range(12):
            assert layout.write_owned(north_star, "primary", f"# North Star\n\nPRIMARY-TOKEN iteration {i}\n")
        assert layout.append_owned(handover, "primary", "- PRIMARY-TOKEN handover line")
        paths.append(north_star)
        paths.append(handover)
        return paths

    def _coordinator() -> list[Path]:
        plan = coord / "PLAN.json"
        focus = coord / "FOCUS.md"
        ops = coord / "OPS_LOG.md"
        for i in range(12):
            payload = {"scope_id": scope, "workstreams": ["ws-0", "ws-1", "ws-2"], "tick": i}
            assert layout.write_owned(plan, "coordinator", json.dumps(payload, indent=2) + "\n")
            assert layout.write_owned(focus, "coordinator", f"# Focus\n\nCOORDINATOR-TOKEN {i}\n")
            assert layout.append_owned(ops, "coordinator", f"- COORDINATOR-TOKEN ops {i}")
        return [plan, focus, ops]

    def _lead(idx: int) -> list[Path]:
        wsdir = leads_ws[idx]
        owner = layout.lead_owner(f"ws-{idx}")
        plan = wsdir / "WS_PLAN.md"
        research = wsdir / "RESEARCH.md"
        evidence = wsdir / "EVIDENCE.md"
        token = f"LEAD-{idx}"
        assert layout.write_owned(plan, owner, f"# Workstream Plan — ws-{idx}\n\n{token}\n")
        for i in range(12):
            assert layout.append_owned(research, owner, f"- {token} research line {i}")
            assert layout.append_owned(evidence, owner, f"- {token} evidence line {i}")
        return [plan, research, evidence]

    def _worker(idx: int) -> list[Path]:
        lease = workers[idx]
        ldir = Path(lease["lease_dir"])
        owner = layout.worker_owner(ldir)
        token = f"WORKER-{idx:02d}"
        checklist = ldir / "CHECKLIST.json"
        notes = ldir / "NOTES.md"
        raw_log = ldir / "raw_logs" / "cmd_001.log"
        for i in range(12):
            body = json.dumps([{"item": f"{token} item {i}", "done": False, "proof": ""}], indent=2) + "\n"
            assert layout.write_owned(checklist, owner, body)
            assert layout.append_owned(notes, owner, f"- {token} note {i}")
        assert layout.write_owned(raw_log, owner, f"{token} raw log output\n" * 3)
        return [checklist, notes, raw_log]

    tasks = [_primary, _coordinator]
    tasks += [lambda i=i: _lead(i) for i in range(3)]
    tasks += [lambda i=i: _worker(i) for i in range(12)]
    assert len(tasks) == 17
    with ThreadPoolExecutor(max_workers=17) as pool:
        futures = [pool.submit(fn) for fn in tasks]
        written: list[Path] = []
        for fut in futures:
            written.extend(fut.result())

    # Every file has exactly one owner key and the cast covers 17 distinct owners.
    owners = {layout.owner_for(p) for p in written}
    assert None not in owners
    assert len(owners) == 17, sorted(o for o in owners if o)
    assert owners == {
        "primary",
        "coordinator",
        "lead:ws-0",
        "lead:ws-1",
        "lead:ws-2",
        *{f"worker:{Path(w['lease_dir']).name}" for w in workers},
    }
    report = layout.ownership_report(written)
    assert all(len(set(v)) == len(v) for v in report.values())

    # No atomic write or append from one agent leaked into another agent's content.
    assert "PRIMARY-TOKEN" in _read(north_star)
    assert "COORDINATOR-TOKEN" in _read(coord / "OPS_LOG.md")
    assert _read(coord / "OPS_LOG.md").count("COORDINATOR-TOKEN ops") == 12
    for idx in range(3):
        token = f"LEAD-{idx}"
        other = f"LEAD-{(idx + 1) % 3}"
        research = _read(leads_ws[idx] / "RESEARCH.md")
        evidence = _read(leads_ws[idx] / "EVIDENCE.md")
        assert research.count(f"{token} research line") == 12
        assert evidence.count(f"{token} evidence line") == 12
        assert token in _read(leads_ws[idx] / "WS_PLAN.md")
        assert other not in research and other not in evidence
    for idx, lease in enumerate(workers):
        ldir = Path(lease["lease_dir"])
        token = f"WORKER-{idx:02d}"
        notes = _read(ldir / "NOTES.md")
        assert notes.count(f"{token} note") == 12
        assert token in _read(ldir / "CHECKLIST.json")
        assert token in _read(ldir / "raw_logs" / "cmd_001.log")
    assert _read(handover).count("PRIMARY-TOKEN handover line") == 1

    # Single-writer enforcement: cross-owner writes are refused.
    with pytest.raises(PermissionError):
        layout.write_owned(leads_ws[1] / "RESEARCH.md", "lead:ws-0", "clobber")
    with pytest.raises(PermissionError):
        layout.write_owned(north_star, "coordinator", "clobber")
    with pytest.raises(PermissionError):
        layout.write_owned(brain.lease_dir(bus, scope, "S-00", "@worker") / "CHECKLIST.json", "worker:other", "x")
    with pytest.raises(PermissionError):
        layout.write_owned(bdir / "ledger.json", "primary", "[]")
    with pytest.raises(PermissionError):
        layout.write_owned(coord / "FOCUS.md", "lead:ws-0", "x")
    assert layout.assert_writer(leads_ws[1] / "RESEARCH.md", "lead:ws-1") is True
    # 12 distinct worker lease directories, none of them shared.
    lease_dirs = {Path(w["lease_dir"]) for w in workers}
    assert len(lease_dirs) == 12 and all(p.is_dir() for p in lease_dirs)


# ── Attempt-2 carries Attempt-1 dead ends ───────────────────────────────────
def test_attempt_two_receives_attempt_one_ruled_out_dead_ends(env):
    project = env["project"]
    bus = env["bus"]
    scope = env["scope"]
    brain.ensure_project_brain(project, primary_session="sess-primary", domain="auth")
    brain.ensure_mission(bus, scope, workstreams=["auth"])

    step_id, role = "S-auth-1", "@coder"
    first = brain.create_lease(
        bus,
        scope,
        step_id,
        role,
        ws_slug="auth",
        objective="Fix token refresh",
        allowed_paths=["src/auth/**"],
        reporting_line="@lead (auth)",
    )
    assert first["ok"] and first["attempt"] == 1
    ldir = brain.lease_dir(bus, scope, step_id, role)
    assert ldir is not None and Path(first["lease_dir"]) == ldir and ldir.is_dir()

    dead_one = "Rewriting auth middleware broke refresh tokens"
    dead_two = "pytest tests/auth -k legacy hangs on Windows"
    assert lease_desk.add_dead_end(ldir, dead_one)
    assert lease_desk.add_dead_end(ldir, dead_two)
    lease_desk.write_checklist(
        ldir,
        [
            {"item": "Rotate refresh token on use", "done": True, "proof": "pytest tests/test_auth_tokens.py -q"},
            {"item": "Invalidate old refresh token", "done": False, "proof": ""},
        ],
    )
    lease_desk.append_notes(ldir, "- observation: token table lives in src/auth/store.py")

    folded = brain.fold_up_lease(bus, scope, step_id, role, ws_slug="auth", outcome="replaced")
    assert folded["ok"], folded
    assert folded["deleted"] is True and folded["deleted_lease_dir"] is True
    assert not ldir.exists(), "fold-up must delete the dispensable lease immediately"
    assert set(folded["dead_ends"]) == {dead_one, dead_two}
    ws = brain.workstream_dir(bus, scope, "auth")
    research = _read(ws / "RESEARCH.md")
    evidence = _read(ws / "EVIDENCE.md")
    assert dead_one in research and dead_two in research
    assert "attempt 1" in research and "Fold-Up" in research
    assert "pytest tests/test_auth_tokens.py -q" in evidence
    assert "token table lives in src/auth/store.py" in research
    leases_dir = brain.mission_root(bus, scope) / "leases"
    assert not leases_dir.exists() or not any(p.is_dir() for p in leases_dir.iterdir())

    # Attempt 2 is provisioned automatically and its COMPASS carries the dead ends.
    second = brain.create_lease(
        bus, scope, step_id, role, ws_slug="auth", objective="Fix token refresh (attempt 2)"
    )
    assert second["ok"] and second["attempt"] == 2
    assert Path(second["lease_dir"]) == ldir and ldir.is_dir()
    compass = _read(ldir / "COMPASS.md")
    assert dead_one in compass and dead_two in compass
    assert "Ruled-Out Dead Ends" in compass and "Carried From Earlier Attempts" in compass
    assert "attempt 2" in compass and "Fix token refresh (attempt 2)" in compass
    assert set(second["carried_dead_ends"]) == {dead_one, dead_two}

    # Attempt 2 folds cleanly too: its lease disappears and dead ends accumulate.
    folded2 = brain.fold_up_lease(bus, scope, step_id, role, ws_slug="auth", outcome="done")
    assert folded2["ok"] and folded2["deleted"] is True and not ldir.exists()
    assert set(folded2["carried_dead_ends"]) == {dead_one, dead_two}
    assert not any(p.is_dir() for p in leases_dir.iterdir())


# ── scope_close leaves 0 lease folders + clean domain knowledge ─────────────
def test_scope_close_leaves_zero_lease_folders_and_domain_knowledge(env):
    project = env["project"]
    bus = env["bus"]
    scope = env["scope"]
    info = brain.ensure_project_brain(project, primary_session="sess-primary", domain="auth")
    assert info["ok"]
    bdir = Path(info["brain_dir"])
    brain.ensure_mission(bus, scope, workstreams=["auth", "cache"])
    ledger.upsert_ledger_items(
        project,
        [
            {
                "id": "M-01",
                "domain": "auth",
                "requirement": "Refresh tokens rotate on use",
                "acceptance_check": "pytest tests/test_auth_tokens.py -q",
            },
            {
                "id": "M-02",
                "domain": "cache",
                "requirement": "Prefix blocks align across parallel workers",
                "acceptance_check": "pytest tests/test_radix_prefix.py -q",
            },
        ],
    )

    # 3 workers across 2 workstreams produce knowledge + dead ends via fold-up.
    leases = []
    for idx, (ws, dead) in enumerate(
        [
            ("auth", "Do not rewrite auth middleware wholesale"),
            ("auth", "Do not store refresh tokens in localStorage"),
            ("cache", "Do not hash the full prompt on every request"),
        ]
    ):
        ldir = Path(
            brain.create_lease(
                bus,
                scope,
                f"S-close-{idx}",
                "@worker",
                ws_slug=ws,
                objective=f"Objective {idx}",
                reporting_line=f"@lead ({ws})",
            )["lease_dir"]
        )
        lease_desk.add_dead_end(ldir, dead)
        lease_desk.write_checklist(
            ldir,
            [{"item": f"Deliverable {idx}", "done": True, "proof": f"pytest tests/test_{ws}_{idx}.py -q"}],
        )
        folded = brain.fold_up_lease(bus, scope, f"S-close-{idx}", "@worker", ws_slug=ws, outcome="done")
        assert folded["ok"] and folded["deleted"] is True
        leases.append(ldir)

    mission = brain.mission_root(bus, scope)
    assert mission.is_dir()
    assert (mission / "leases").is_dir()
    assert not any(p.is_dir() for p in (mission / "leases").iterdir())
    assert (brain.workstream_dir(bus, scope, "auth") / "RESEARCH.md").is_file()

    closed = brain.close_scope_fold(
        bus,
        scope,
        project,
        domain="auth",
        verified_items=[
            {"id": "M-01", "verified_by": "verifier-1", "evidence_ref": "pytest tests/test_auth_tokens.py -q"}
        ],
        summary="Auth refresh hardening landed and verified",
        state="local only; no remote SSH host leased",
        next_priority="Align cache prefix blocks",
        dead_ends=["Never rewrite auth middleware wholesale again"],
    )
    assert closed["ok"], closed
    assert closed["flipped"] == ["M-01"]
    assert closed["removed"] is True
    assert closed["leases_remaining"] == 0
    assert "auth" in closed["domains_updated"] and closed["pending_cartographer"] == ["auth"]
    # Mission tree and every lease folder are gone from disk.
    assert not mission.exists(), "scope_close must remove missions/<scope_id>/"
    assert not brain.mission_root(bus, scope).exists()
    missions_root = brain.missions_root(bus)
    assert not list(missions_root.rglob("COMPASS.md")) if missions_root.exists() else True
    assert not list(missions_root.rglob("leases")) if missions_root.exists() else True

    # Ledger flipped only the verified item, with verifier + evidence persisted.
    items = {it["id"]: it for it in brain.read_ledger(project)}
    assert items["M-01"]["passes"] is True
    assert items["M-01"]["verified_by"] == "verifier-1"
    assert items["M-01"]["evidence_ref"] == "pytest tests/test_auth_tokens.py -q"
    assert items["M-02"]["passes"] is False and items["M-02"]["verified_by"] is None

    # Clean domain-indexed knowledge survives in Tier 1.
    brief = bdir / "domains" / "auth" / "BRIEF.md"
    assert brief.is_file()
    brief_text = _read(brief)
    assert "Scope scope-284a — closed" in brief_text
    assert "M-01 — Refresh tokens rotate on use" in brief_text
    assert "Deliverable 0 — proof: pytest tests/test_auth_0.py -q" in brief_text
    assert "Do not rewrite auth middleware wholesale" in brief_text
    handover = _read(bdir / "HANDOVER.md")
    assert "## Handover" in handover and "scope scope-284a" in handover
    assert "Auth refresh hardening landed and verified" in handover
    assert "M-01 — Refresh tokens rotate on use" in handover
    assert "Align cache prefix blocks" in handover
    assert "Ruled-Out Dead Ends" in handover
    assert "Do not rewrite auth middleware wholesale" in handover
    assert "Never rewrite auth middleware wholesale again" in handover
    # Tier 1 files themselves are intact and mission-free.
    assert (bdir / "NORTH_STAR.md").is_file() and (bdir / "ledger.json").is_file()
    assert not (bdir / "leases").exists() and not (bdir / "workstreams").exists()

    # Calling close again with nothing new is idempotent (no duplicate handover entry).
    ledger_snapshot = brain.read_ledger(project)
    again = brain.close_scope_fold(bus, scope, project)
    assert again["ok"] and again["already_closed"] is True and again["removed"] is False
    assert _read(bdir / "HANDOVER.md").count("## Handover —") == 1
    assert brain.read_ledger(project) == ledger_snapshot


# ── HANDOVER rolling window ─────────────────────────────────────────────────
def test_handover_rolling_window_and_zero_unlimited(env):
    project = env["project"]
    info = brain.ensure_project_brain(project, primary_session="sess-primary", domain="auth")
    bdir = Path(info["brain_dir"])
    base = 1765670000.0  # 2025-12-14 UTC
    for i in range(12):
        res = brain.append_handover(
            project,
            f"## Handover — {layout.now_iso(base + i * 3600)} — entry-{i:02d}\n\n- body {i}\n",
            max_entries=10,
            ts=base + i * 3600,
        )
        assert res["ok"], res
    ho = brain.read_handover(project)
    assert ho["count"] == 10
    joined = "\n\n".join(ho["entries"])
    assert "entry-00" not in joined and "entry-01" not in joined
    assert "entry-02" in joined and "entry-11" in joined
    archive = bdir / "archive" / "handover-2025-12.md"
    assert archive.is_file()
    archived = _read(archive)
    assert "entry-00" in archived and "entry-01" in archived and "entry-02" not in archived

    # 0 = unlimited: no further entries are dropped or archived.
    for i in range(12, 20):
        res = brain.append_handover(
            project,
            f"## Handover — {layout.now_iso(base + i * 3600)} — entry-{i:02d}\n\n- body {i}\n",
            max_entries=0,
            ts=base + i * 3600,
        )
        assert res["ok"] and res["max_entries"] == 0 and res["archived_count"] == 0
    ho2 = brain.read_handover(project)
    assert ho2["count"] == 18
    assert "entry-02" in ho2["entries"][0] and "entry-19" in ho2["entries"][-1]
    assert _read(archive).count("entry-") == 2


# ── fold-up fail-safe ───────────────────────────────────────────────────────
def test_ensure_project_brain_is_noop_for_missing_or_non_directory_root(env, tmp_path):
    missing = tmp_path / "does-not-exist"
    info = brain.ensure_project_brain(missing)
    assert info["ok"] is False and "missing" in info["error"].lower()
    assert not missing.exists()

    not_a_dir = tmp_path / "plain-file.txt"
    not_a_dir.write_text("keep\n", encoding="utf-8")
    file_info = brain.ensure_project_brain(not_a_dir)
    assert file_info["ok"] is False
    assert not_a_dir.read_text(encoding="utf-8") == "keep\n"
    assert not (tmp_path / ".swarm").exists()


def test_fold_up_is_failsafe_for_missing_and_helper_leases(env):
    bus = env["bus"]
    scope = env["scope"]
    missing = brain.fold_up_lease(bus, scope, "S-missing", "@worker", ws_slug="auth")
    assert missing["ok"] is False and "not found" in missing["error"]
    assert not brain.mission_root(bus, scope).exists()

    helper = brain.fold_up_lease(bus, scope, "S-helper", "@refinery", ws_slug="auth")
    assert helper["ok"] is True and helper["stateless"] is True and helper["deleted"] is False
    assert not brain.mission_root(bus, scope).exists()
    # Missing lease directory does not create the workstream tree either.
    assert brain.mission_root(bus, scope).exists() is False

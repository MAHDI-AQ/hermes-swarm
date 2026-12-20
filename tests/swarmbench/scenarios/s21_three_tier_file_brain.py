"""Row 21 — 3-tier file brain, single-writer isolation, stateless helpers and fold-up GC."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from _kit import load

from ..harness import git, write_text
from .base import Case, Scenario, as_json

NUMBER = 21
TITLE = (
    "3-tier file brain enforces single-writer ownership, stateless helpers, "
    "attempt-2 dead ends, and zero dead leases after close"
)
ROW = (
    "Wave 28.4 3-tier file brain and fold-up GC: single-writer isolation, stateless helpers, "
    "attempt-2 dead ends, zero dead leases"
)
KIND = "git"
PROFILE = "P5"

brain = load("_brain.__init__")
layout = load("_brain.layout")
lease_desk = load("_brain.lease_desk")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _refused(path: Path, writer: str) -> bool:
    try:
        layout.write_owned(path, writer, "clobber\n")
    except PermissionError:
        return True
    return False


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# brain app\n")
    write_text(room.project, "src/auth.py", "def rotate():\n    return True\n")
    write_text(room.project, "src/cache.py", "def prefix():\n    return 8\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch(
        "Build the three tier file brain with single writer ownership and lease fold up",
        paths=["src/auth.py", "src/cache.py", "README.md"],
        profile=PROFILE,
    )
    case.profile = str((payload.get("profile") or {}).get("profile") or PROFILE)
    scope_id = str(room.scope_id)
    project = room.project
    bdir = project / ".swarm" / "brain"
    case.check(
        "scope_opened_with_project_brain",
        bool(payload.get("ok"))
        and (bdir / "NORTH_STAR.md").is_file()
        and (bdir / "ledger.json").is_file()
        and (bdir / "HANDOVER.md").is_file(),
        as_json(sorted(p.name for p in bdir.glob("*")) if bdir.is_dir() else [])[:300],
    )

    # ── Tier 1: durable project & domain cortex ──────────────────────────────
    info = brain.ensure_project_brain(project, primary_session=room.owner, domain="auth")
    north_star = bdir / "NORTH_STAR.md"
    handover = bdir / "HANDOVER.md"
    ledger_file = bdir / "ledger.json"
    case.check(
        "tier1_brain_layout_created",
        bool(info.get("ok"))
        and (bdir / "domains" / "auth" / "BRIEF.md").is_file()
        and json.loads(_read(ledger_file)) == [],
        as_json(info)[:300],
    )
    case.check(
        "tier1_ownership_keys",
        layout.owner_for(north_star) == "primary"
        and layout.owner_for(handover) == "primary"
        and layout.owner_for(ledger_file) == "ledger"
        and layout.owner_for(bdir / "domains" / "auth" / "BRIEF.md") == "domain:auth",
        as_json(
            {
                "north_star": layout.owner_for(north_star),
                "handover": layout.owner_for(handover),
                "ledger": layout.owner_for(ledger_file),
                "brief": layout.owner_for(bdir / "domains" / "auth" / "BRIEF.md"),
            }
        )[:300],
    )
    layout.write_owned(north_star, "primary", "# North Star\n\nPRIMARY HAND EDIT\n")
    again = brain.ensure_project_brain(project, primary_session=room.owner, domain="auth")
    case.check(
        "tier1_ensure_is_idempotent_and_preserves_primary_edit",
        bool(again.get("ok"))
        and again.get("created") == []
        and "PRIMARY HAND EDIT" in _read(north_star),
        as_json(again.get("created"))[:200],
    )
    brain.upsert_ledger_items(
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
    case.check(
        "tier1_ledger_tracks_requirements_unverified",
        [it["id"] for it in brain.read_ledger(project)] == ["M-01", "M-02"]
        and all(not it.get("passes") for it in brain.read_ledger(project)),
        as_json(brain.read_ledger(project))[:300],
    )

    # ── Tier 2: mission, coordinator desk, three workstream desks ───────────
    workstreams = ("auth", "cache", "docs")
    mission_info = brain.ensure_mission(None, scope_id, workstreams=list(workstreams))
    mission = brain.mission_root(None, scope_id)
    coord = brain.coordinator_dir(None, scope_id)
    case.check(
        "tier2_mission_and_coordinator_desk_created",
        bool(mission_info.get("ok"))
        and mission.is_dir()
        and coord == mission / "coordinator"
        and (coord / "PLAN.json").is_file()
        and (coord / "FOCUS.md").is_file()
        and (coord / "OPS_LOG.md").is_file()
        and json.loads(_read(coord / "PLAN.json")).get("workstreams") == list(workstreams),
        as_json({"mission": str(mission), "plan": _read(coord / "PLAN.json")})[:400],
    )
    ws_dirs = [brain.workstream_dir(None, scope_id, ws) for ws in workstreams]
    tier2_desks_ok = all(
        (wsdir / "WS_PLAN.md").is_file()
        and (wsdir / "RESEARCH.md").is_file()
        and (wsdir / "EVIDENCE.md").is_file()
        for wsdir in ws_dirs
    )
    case.check(
        "tier2_three_lead_workstream_desks_created",
        tier2_desks_ok,
        as_json([str(w) for w in ws_dirs])[:400],
    )
    case.check(
        "tier2_ownership_keys",
        layout.owner_for(coord / "PLAN.json") == "coordinator"
        and layout.owner_for(coord / "FOCUS.md") == "coordinator"
        and all(
            layout.owner_for(ws_dirs[i] / "RESEARCH.md") == f"lead:{workstreams[i]}"
            for i in range(3)
        ),
        as_json(
            {
                "plan": layout.owner_for(coord / "PLAN.json"),
                **{
                    workstreams[i]: layout.owner_for(ws_dirs[i] / "RESEARCH.md")
                    for i in range(3)
                },
            }
        )[:300],
    )

    # ── Tier 3: twelve worker flight-recorder leases ─────────────────────────
    workers: list[dict] = []
    for idx in range(12):
        ws = workstreams[idx % 3]
        workers.append(
            brain.create_lease(
                None,
                scope_id,
                f"S-{idx:02d}",
                "@worker",
                ws_slug=ws,
                objective=f"Worker objective {idx}",
                allowed_paths=[f"{ws}/**"],
                reporting_line=f"@lead ({ws})",
                session_id=f"worker-{idx}@{scope_id}",
            )
        )
    lease_dirs = [Path(str(w.get("lease_dir") or "")) for w in workers]
    leases_ok = (
        all(
            w.get("ok")
            and w.get("attempt") == 1
            and not w.get("stateless")
            and w.get("lease_dir")
            for w in workers
        )
        and len(set(lease_dirs)) == 12
        and all(
            ld.is_dir()
            and (ld / "COMPASS.md").is_file()
            and (ld / "CHECKLIST.json").is_file()
            and (ld / "NOTES.md").is_file()
            and (ld / "raw_logs").is_dir()
            for ld in lease_dirs
        )
    )
    case.check(
        "tier3_twelve_worker_leases_provisioned",
        leases_ok,
        as_json({"count": len(set(lease_dirs)), "first": str(lease_dirs[0]) if lease_dirs else ""})[:300],
    )
    case.check(
        "tier3_worker_ownership_keys",
        all(layout.owner_for(ld / "COMPASS.md") == f"worker:{ld.name}" for ld in lease_dirs),
        as_json([layout.owner_for(ld / "COMPASS.md") for ld in lease_dirs[:3]])[:300],
    )

    # ── 17 self-interested writers: zero cross-owner bleed ───────────────────
    primary_token = "PRIMARY-TOKEN"
    coord_token = "COORDINATOR-TOKEN"

    def _primary() -> list[Path]:
        for i in range(4):
            assert layout.write_owned(
                north_star, "primary", f"# North Star\n\n{primary_token} iteration {i}\n"
            )
        assert layout.append_owned(handover, "primary", f"- {primary_token} handover line")
        return [north_star, handover]

    def _coordinator() -> list[Path]:
        plan = coord / "PLAN.json"
        focus = coord / "FOCUS.md"
        ops = coord / "OPS_LOG.md"
        for i in range(4):
            body = {"scope_id": scope_id, "workstreams": list(workstreams), "tick": i}
            assert layout.write_owned(plan, "coordinator", json.dumps(body, indent=2) + "\n")
            assert layout.write_owned(focus, "coordinator", f"# Focus\n\n{coord_token} {i}\n")
            assert layout.append_owned(ops, "coordinator", f"- {coord_token} ops {i}")
        return [plan, focus, ops]

    def _lead(i: int) -> list[Path]:
        wsdir = ws_dirs[i]
        owner = layout.lead_owner(workstreams[i])
        token = f"LEAD-{i}"
        plan = wsdir / "WS_PLAN.md"
        research = wsdir / "RESEARCH.md"
        evidence = wsdir / "EVIDENCE.md"
        assert layout.write_owned(
            plan, owner, f"# Workstream Plan — {workstreams[i]}\n\n{token}\n"
        )
        for n in range(4):
            assert layout.append_owned(research, owner, f"- {token} research line {n}")
            assert layout.append_owned(evidence, owner, f"- {token} evidence line {n}")
        return [plan, research, evidence]

    def _worker(i: int) -> list[Path]:
        ldir = lease_dirs[i]
        owner = layout.worker_owner(ldir)
        token = f"WORKER-{i:02d}"
        checklist = ldir / "CHECKLIST.json"
        notes = ldir / "NOTES.md"
        raw = ldir / "raw_logs" / "cmd_001.log"
        for n in range(4):
            body = json.dumps([{"item": f"{token} item {n}", "done": False, "proof": ""}], indent=2) + "\n"
            assert layout.write_owned(checklist, owner, body)
            assert layout.append_owned(notes, owner, f"- {token} note {n}")
        assert layout.write_owned(raw, owner, f"{token} raw log output\n" * 2)
        return [checklist, notes, raw]

    tasks = (
        [_primary, _coordinator]
        + [lambda i=i: _lead(i) for i in range(3)]
        + [lambda i=i: _worker(i) for i in range(12)]
    )
    with ThreadPoolExecutor(max_workers=17) as pool:
        futures = [pool.submit(fn) for fn in tasks]
        written: list[Path] = []
        for fut in futures:
            written.extend(fut.result())

    owners = {layout.owner_for(p) for p in written}
    expected_owners = {
        "primary",
        "coordinator",
        *{f"lead:{ws}" for ws in workstreams},
        *{f"worker:{ld.name}" for ld in lease_dirs},
    }
    case.check(
        "seventeen_single_writer_owners_cover_every_file",
        len(tasks) == 17 and None not in owners and owners == expected_owners,
        as_json(sorted(str(o) for o in owners))[:500],
    )
    report = layout.ownership_report(written)
    case.check(
        "ownership_report_has_no_shared_or_duplicate_paths",
        all(len(set(v)) == len(v) for v in report.values()) and len(report) == 17,
        as_json({k: len(v) for k, v in report.items()})[:300],
    )
    content_ok = (
        primary_token in _read(north_star)
        and _read(coord / "OPS_LOG.md").count(f"{coord_token} ops") == 4
        and _read(handover).count(f"{primary_token} handover line") == 1
    )
    for i in range(3):
        token = f"LEAD-{i}"
        other = f"LEAD-{(i + 1) % 3}"
        research = _read(ws_dirs[i] / "RESEARCH.md")
        evidence = _read(ws_dirs[i] / "EVIDENCE.md")
        content_ok = (
            content_ok
            and research.count(f"{token} research line") == 4
            and evidence.count(f"{token} evidence line") == 4
            and token in _read(ws_dirs[i] / "WS_PLAN.md")
            and other not in research
            and other not in evidence
        )
    for i, ld in enumerate(lease_dirs):
        token = f"WORKER-{i:02d}"
        content_ok = (
            content_ok
            and _read(ld / "NOTES.md").count(f"{token} note") == 4
            and token in _read(ld / "CHECKLIST.json")
            and token in _read(ld / "raw_logs" / "cmd_001.log")
        )
    case.check(
        "concurrent_writers_never_bleed_into_other_agents_files",
        content_ok,
        "17 owners wrote 4 rounds each with isolated tokens",
    )

    refusals = {
        "lead_cross_write": _refused(ws_dirs[1] / "RESEARCH.md", "lead:auth"),
        "primary_file_by_coordinator": _refused(north_star, "coordinator"),
        "worker_lease_by_other": _refused(lease_dirs[0] / "CHECKLIST.json", "worker:other"),
        "coordinator_file_by_lead": _refused(coord / "FOCUS.md", "lead:auth"),
        "ledger_by_primary": _refused(ledger_file, "primary"),
    }
    case.check(
        "single_writer_refuses_cross_owner_writes",
        all(refusals.values()),
        as_json(refusals)[:300],
    )

    # ── Helpers are stateless: zero lease directories ────────────────────────
    helper_roles = ("briefer", "chore", "toolsmith", "secretary", "refinery", "stewards")
    helper_ok = True
    for idx, role in enumerate(helper_roles):
        helper_ok = (
            helper_ok
            and brain.is_helper_role(role) is True
            and brain.lease_dir(None, scope_id, f"H-{idx}", role) is None
        )
        created = brain.create_lease(
            None, scope_id, f"H-{idx}", role, ws_slug="auth", objective="one shot helper micro packet"
        )
        helper_ok = (
            helper_ok
            and bool(created.get("ok"))
            and created.get("stateless") is True
            and created.get("helper") is True
            and created.get("lease_dir") is None
            and created.get("created") is False
        )
        folded = brain.fold_up_lease(None, scope_id, f"H-{idx}", role, ws_slug="auth")
        helper_ok = (
            helper_ok
            and bool(folded.get("ok"))
            and folded.get("stateless") is True
            and folded.get("deleted") is False
        )
    leases_root = mission / "leases"
    current_dirs = sorted(p.name for p in leases_root.iterdir() if p.is_dir()) if leases_root.is_dir() else []
    case.check(
        "helpers_are_stateless_with_zero_lease_dirs",
        helper_ok
        and len(current_dirs) == 12
        and sorted(ld.name for ld in lease_dirs) == current_dirs
        and not any(role in name for name in current_dirs for role in helper_roles),
        as_json({"helper_ok": helper_ok, "dirs": len(current_dirs)})[:300],
    )

    # ── Attempt-1 Ruled-Out Dead Ends carried into Attempt-2 ─────────────────
    retry_step = "S-retry-1"
    retry_role = "@coder"
    dead_one = "Rewriting auth middleware broke refresh tokens"
    dead_two = "pytest tests/auth -k legacy hangs on Windows"
    first_retry = brain.create_lease(
        None,
        scope_id,
        retry_step,
        retry_role,
        ws_slug="auth",
        objective="Fix token refresh",
        allowed_paths=["src/auth/**"],
        reporting_line="@lead (auth)",
        session_id=f"retry1@{scope_id}",
    )
    ldir = Path(str(first_retry.get("lease_dir") or ""))
    first_ok = bool(first_retry.get("ok")) and first_retry.get("attempt") == 1 and ldir.is_dir()
    case.check("attempt_one_lease_provisioned", first_ok, as_json(first_retry)[:300])

    if first_ok:
        lease_desk.add_dead_end(ldir, dead_one)
        lease_desk.add_dead_end(ldir, dead_two)
        lease_desk.write_checklist(
            ldir,
            [
                {
                    "item": "Rotate refresh token on use",
                    "done": True,
                    "proof": "pytest tests/test_auth_tokens.py -q",
                },
                {"item": "Invalidate old refresh token", "done": False, "proof": ""},
            ],
        )
        lease_desk.append_notes(ldir, "- observation: token table lives in src/auth/store.py")
    folded1 = brain.fold_up_lease(
        None, scope_id, retry_step, retry_role, ws_slug="auth", outcome="replaced"
    )
    research_ws0 = ws_dirs[0] / "RESEARCH.md"
    evidence_ws0 = ws_dirs[0] / "EVIDENCE.md"
    case.check(
        "fold_up_distills_attempt_one_and_deletes_lease",
        first_ok
        and bool(folded1.get("ok"))
        and bool(folded1.get("deleted"))
        and not ldir.exists()
        and dead_one in _read(research_ws0)
        and dead_two in _read(research_ws0)
        and "attempt 1" in _read(research_ws0)
        and "Fold-Up" in _read(research_ws0)
        and "pytest tests/test_auth_tokens.py -q" in _read(evidence_ws0)
        and "token table lives in src/auth/store.py" in _read(research_ws0),
        as_json({"deleted": folded1.get("deleted"), "dead_ends": folded1.get("dead_ends")})[:400],
    )
    retry2 = brain.create_lease(
        None,
        scope_id,
        retry_step,
        retry_role,
        ws_slug="auth",
        objective="Fix token refresh (attempt 2)",
        allowed_paths=["src/auth/**"],
        reporting_line="@lead (auth)",
        session_id=f"retry2@{scope_id}",
    )
    compass2 = _read(ldir / "COMPASS.md") if ldir.is_dir() else ""
    case.check(
        "attempt_two_compass_carries_ruled_out_dead_ends",
        bool(retry2.get("ok"))
        and retry2.get("attempt") == 2
        and ldir.is_dir()
        and dead_one in compass2
        and dead_two in compass2
        and "Ruled-Out Dead Ends" in compass2
        and "Carried From Earlier Attempts" in compass2
        and "attempt 2" in compass2
        and "Fix token refresh (attempt 2)" in compass2
        and {dead_one, dead_two} <= set(retry2.get("carried_dead_ends") or []),
        as_json({"attempt": retry2.get("attempt"), "carried": retry2.get("carried_dead_ends")})[:400],
    )
    folded2 = brain.fold_up_lease(
        None, scope_id, retry_step, retry_role, ws_slug="auth", outcome="done"
    )
    case.check(
        "attempt_two_folds_cleanly_and_accumulates_dead_ends",
        bool(folded2.get("ok"))
        and bool(folded2.get("deleted"))
        and not ldir.exists()
        and {dead_one, dead_two} <= set(folded2.get("carried_dead_ends") or []),
        as_json(folded2.get("carried_dead_ends"))[:300],
    )

    # ── Room lanes: two coders + verifier, then scope_close GC ───────────────
    room.lane("coder-1", role="coder", paths=["src/auth.py", "src/cache.py", "README.md"])
    w1 = room.write("coder-1", "src/auth.py", "def rotate():\n    return 'rotated'\n")
    case.check("coder_lane_write_ok", bool(w1.get("ok")), as_json(w1)[:200])
    sub1 = room.submit("coder-1", summary="token rotation implemented", files=["src/auth.py"])
    case.check("coder_lane_submit_ok", bool(sub1.get("ok")), as_json(sub1)[:300])

    room.lane("coder-2", role="coder", paths=["src/auth.py", "src/cache.py", "README.md"])
    w2 = room.write("coder-2", "README.md", "# brain app\n\nThree tier file brain documented.\n")
    case.check("second_coder_lane_write_ok", bool(w2.get("ok")), as_json(w2)[:200])
    sub2 = room.submit("coder-2", summary="brain docs updated", files=["README.md"])
    case.check("second_coder_lane_submit_ok", bool(sub2.get("ok")), as_json(sub2)[:300])

    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "brain tiers, single-writer keys and lease fold-up verified",
            "evidence": ["src/auth.py", "README.md"],
        },
    )
    case.check(
        "verifier_pass_before_close",
        bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS",
        as_json(verdict)[:300],
    )
    room.wrap_up()

    leases_before_close = (
        sorted(p.name for p in leases_root.iterdir() if p.is_dir()) if leases_root.is_dir() else []
    )
    case.check(
        "worker_lease_dirs_present_before_close",
        len(leases_before_close) == 12,
        as_json(leases_before_close)[:400],
    )

    closed = room.close_scope(summary="three tier brain run complete")
    case.check(
        "scope_close_ok_and_verified",
        bool(closed.get("ok")) and bool(closed.get("verified")),
        as_json(closed)[:400],
    )
    case.check("scope_close_removes_mission_tree", not mission.exists(), str(mission))
    leases_path_after = mission / "leases"
    remaining_lease_dirs = (
        [p for p in leases_path_after.iterdir() if p.is_dir()] if leases_path_after.is_dir() else []
    )
    missions_root = brain.missions_root(None)
    compass_left = list(missions_root.rglob("COMPASS.md")) if missions_root.exists() else []
    lease_dirs_left = (
        [p for p in missions_root.rglob("leases") if p.is_dir()] if missions_root.exists() else []
    )
    case.check(
        "zero_dead_worker_lease_dirs_after_scope_close",
        not remaining_lease_dirs and not compass_left and not lease_dirs_left,
        as_json(
            {
                "remaining": len(remaining_lease_dirs),
                "compass": len(compass_left),
                "lease_dirs": len(lease_dirs_left),
            }
        )[:300],
    )

    handover_text = _read(handover)
    brief = bdir / "domains" / "auth" / "BRIEF.md"
    items = {it["id"]: it for it in brain.read_ledger(project)}
    case.check(
        "scope_close_flips_verified_ledger_items",
        bool(items.get("M-01", {}).get("passes"))
        and bool(items.get("M-02", {}).get("passes"))
        and bool(items.get("M-01", {}).get("verified_by")),
        as_json(items)[:400],
    )
    case.check(
        "scope_close_writes_handover_and_domain_brief",
        "## Handover" in handover_text
        and scope_id in handover_text
        and "three tier brain run complete" in handover_text
        and dead_one in handover_text
        and brief.is_file()
        and "closed" in _read(brief)
        and dead_one in _read(brief),
        as_json({"handover_tail": handover_text[-350:], "brief": str(brief)})[:500],
    )
    case.check(
        "tier1_durable_brain_survives_close",
        north_star.is_file()
        and ledger_file.is_file()
        and handover.is_file()
        and not (bdir / "leases").exists()
        and not (bdir / "workstreams").exists(),
        as_json(sorted(p.name for p in bdir.glob("*")))[:300],
    )

    survival, survival_detail = room.survival()
    case.survival_override = survival
    case.survival_detail = survival_detail
    case.check(
        "closed_swarm_survives_for_fresh_session",
        survival == 1.0,
        as_json(survival_detail)[:400],
    )


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)

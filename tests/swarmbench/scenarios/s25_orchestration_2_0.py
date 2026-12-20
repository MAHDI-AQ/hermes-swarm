"""Row 25 — Orchestration 2.0: P4-Ring, shared context pack, bounty racing, chore sweep, workstream harvest."""

from __future__ import annotations

import json

from _kit import load, REPO_ROOT

from ..harness import bus, git, write_text
from .base import Case, Scenario, as_json

profiles = load("_bus.profiles")
shared_context = load("_runner.shared_context")
work_packet_mod = load("_runner.work_packet")
chore_crew = load("_runner.chore_crew")
bounty = load("_protocols.bounty_board")
outer_loop = load("_runner.outer_loop")
event_hub = load("event_hub")
board_state = load("board_state")

NUMBER = 25
TITLE = "Orchestration 2.0: coupling-aware P4-Ring, shared Turn-0 context, bounty racing, @chore sweep, workstream harvest"
ROW = "Wave 28.8 Orchestration 2.0: Coupling-Aware P4-Ring single-builder spine selection, Shared Turn-0 Context Pack cutting duplicate worker read_file/rg calls >= 35%, Open Bounty instant sibling cancellation, post-wave @chore auto-formatting sweep, and single-workstream [Land Workstream Now] Partial Harvest"
KIND = "git"
PROFILE = "P5"

SEQUENTIAL_GOAL = (
    "Migrate the state machine sequentially: each step depends on the previous; "
    "one after another then pass the result before moving on through lexer parser ast and compiler pipeline."
)
SEQUENTIAL_PATHS = [
    "packages/plugin/lexer.py",
    "packages/plugin/parser.py",
    "packages/plugin/evaluator.py",
    "packages/plugin/codegen.py",
]
WIDE_GOAL = (
    "Build independent parallel workstreams across modules and packages: auth, ui, api, docs, cli, storage "
    "each module independent, every surface, end-to-end."
)
WIDE_PATHS = [
    "packages/auth/a.py",
    "packages/ui/b.js",
    "packages/api/c.py",
    "packages/cli/d.py",
    "packages/docs/e.md",
    "services/storage/f.py",
]


def _make_context_project(room) -> None:
    write_text(room.project, "src/alpha.py", "def alpha_handler(value):\n    return value + 1\n\nclass AlphaEngine:\n    def run(self):\n        return alpha_handler(1)\n")
    write_text(room.project, "src/beta.py", "def beta_handler(items):\n    return [x for x in items if x]\n")
    write_text(room.project, "docs/guide.md", "# Guide\n\n## Alpha usage\n\nCall alpha_handler.\n")
    write_text(room.project, "pyproject.toml", "[tool.pytest.ini_options]\ntestpaths = ['tests']\n\n[tool.ruff]\nline-length = 100\n")
    write_text(room.project, ".swarm/brain/domains/core.md", "# Core domain brief\n\nalpha_handler owns the core arithmetic path.\n")
    write_text(room.project, "src/app.py", "def run():\n    print('DEBUG value', 1)\n    return 1\n")
    write_text(room.project, "README.md", "# Orchestration 2.0\n")


def _commit_on_branch(repo, base_branch: str, branch: str, files: dict[str, str], message: str) -> str:
    git(repo, "checkout", "-q", "-b", branch)
    for rel, body in files.items():
        write_text(repo, rel, body)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", base_branch)
    return sha


def _make_workstream_repo(room):
    repo = room.tmp / "workstream-repo"
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    write_text(repo, "base.txt", "base\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return repo


def _make_chore_project(room):
    proj = room.tmp / "chore-proj"
    write_text(proj, "pyproject.toml", "[tool.ruff]\nline-length = 100\n")
    write_text(proj, "package.json", json.dumps({"devDependencies": {"prettier": "^3.0.0"}}))
    write_text(
        proj,
        "src/a.py",
        "def add(x, y):\n    print('DEBUG add', x, y)\n    result = x + y\n    print(result)\n    return result\n",
    )
    write_text(
        proj,
        "src/b.js",
        "export function add(x, y) {\n  console.log('debug add', x, y);\n  debugger;\n  return x + y;\n}\n",
    )
    return proj


def _set_scope_project_root(room) -> None:
    with room.conn:
        row = room.conn.execute("SELECT loop_spec_json FROM scopes WHERE scope_id=?", (room.scope_id,)).fetchone()
        spec = json.loads(str((row or {})["loop_spec_json"] or "{}"))
        spec["project_root"] = str(room.project)
        room.conn.execute(
            "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
            (json.dumps(spec), room.scope_id),
        )
        room.conn.commit()


def run(room, case: Case) -> None:
    _make_context_project(room)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch(
        "Orchestration 2.0: coupling-aware topology, shared context, bounty racing, chore sweep and workstream landing",
        paths=["src/alpha.py", "src/beta.py", "src/app.py", "README.md"],
        profile="P5",
        extra={"tier": "A"},
    )
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")
    root = room.root_id or room.scope_id
    _set_scope_project_root(room)

    # ── Coupling-aware topology law: P4-Ring single-builder spine ────────────
    ring = profiles.coupling_topology(SEQUENTIAL_GOAL, paths=SEQUENTIAL_PATHS)
    composition = ring.get("composition") or []
    builders = [c for c in composition if not c.get("read_only")]
    scouts = [c for c in composition if c.get("read_only")]
    case.check(
        "coupling_p4_ring_law",
        ring.get("law") == "p4_ring"
        and ring.get("topology") == "P4-Ring"
        and int(ring.get("seats") or 0) == 4
        and ring.get("single_writer") is True,
        as_json(ring)[:500],
    )
    case.check(
        "p4_ring_single_builder_spine",
        len(builders) == 1
        and int(builders[0].get("count") or 0) == 1
        and builders[0].get("continuous") is True
        and sum(int(c.get("count") or 0) for c in scouts) == 3
        and int(ring.get("read_only_scouts") or 0) == 3,
        as_json({"composition": composition, "read_only_scouts": ring.get("read_only_scouts")})[:500],
    )
    trivial = profiles.coupling_topology("Fix a typo in README.md", paths=["README.md"])
    wide = profiles.coupling_topology(WIDE_GOAL, paths=WIDE_PATHS)
    again = profiles.coupling_topology(WIDE_GOAL, paths=WIDE_PATHS)
    case.check(
        "coupling_law_is_aware_and_deterministic",
        trivial.get("law") == "solo_turbo"
        and trivial.get("seats") == 1
        and wide.get("law") == "wide"
        and wide.get("seats", 0) >= 7
        and int(wide.get("workstreams") or 0) >= 2
        and again == wide
        and profiles.select_topology is profiles.coupling_topology,
        as_json({"trivial": trivial.get("law"), "wide": wide.get("law"), "wide_seats": wide.get("seats")})[:400],
    )

    # ── Shared Turn-0 Workspace Context Pack: mounted and deduping reads ─────
    pack = shared_context.build_shared_context_pack(
        room.scope_id, str(room.project), ["src/alpha.py", "src/beta.py"], budget_chars=4000, use_cache=False
    )
    pack2 = shared_context.build_shared_context_pack(
        room.scope_id + "-repeat", str(room.project), ["src/alpha.py", "src/beta.py"], budget_chars=4000, use_cache=False
    )
    case.check(
        "shared_context_pack_deterministic_and_budgeted",
        pack.get("used_chars", 999999) <= int(pack.get("budget_chars") or 0)
        and pack.get("used_chars") == len(pack.get("text") or "")
        and "src/alpha.py" in (pack.get("tree") or "")
        and str((pack.get("excerpts") or {}).get("src/alpha.py") or "").startswith("def alpha_handler")
        and "fn:alpha_handler" in ((pack.get("symbols") or {}).get("src/alpha.py") or [])
        and (pack.get("domain_briefs") or [{}])[0].get("name") == "core.md"
        and "pytest" in ((pack.get("toolchain") or {}).get("tools") or [])
        and "ruff" in ((pack.get("toolchain") or {}).get("tools") or [])
        and pack.get("text") == pack2.get("text")
        and pack.get("analysis_ts") == 0.0
        and shared_context.PACK_HEADING.startswith("Shared Turn-0 Workspace Context Pack"),
        as_json(
            {
                "used": pack.get("used_chars"),
                "budget": pack.get("budget_chars"),
                "symbols": pack.get("symbols"),
                "toolchain": pack.get("toolchain"),
                "analysis_ts": pack.get("analysis_ts"),
            }
        )[:500],
    )

    cache = shared_context.ScoutReadCache(room.scope_id + "-reads", pack)
    calls = [
        ("read_file", {"path": "src/alpha.py"}),
        ("read_file", {"path": "src/beta.py"}),
        ("rg", {"pattern": "alpha_handler", "path": "src"}),
    ]
    executed: list[str] = []

    def _executor():
        executed.append("disk")
        return "disk"

    served = []
    for sess in ("t1", "t2", "t3", "t4"):
        for tool, args in calls:
            served.append(cache.execute(sess, tool, args, _executor))
    total = 4 * len(calls)
    reduction = cache.reduction_pct(naive_calls=total)
    case.check(
        "shared_context_cache_cuts_duplicate_reads_35pct",
        len(served) == total
        and all(r.get("source") == "pack" and r.get("covered") is True for r in served)
        and cache.stats.get("calls_total") == total
        and cache.stats.get("executed") == 0
        and executed == []
        and cache.stats.get("served_from_pack") == total
        and cache.stats.get("duplicate_calls_avoided") == 9
        and reduction >= 35.0
        and cache.covered("read_file", {"path": "src/alpha.py"}) is True
        and cache.covered("rg", {"pattern": "nonexistent_symbol_xyz"}) is False,
        as_json({"stats": cache.stats, "reduction_pct": reduction})[:500],
    )

    step_rows = room.step_rows()
    step_by_name = {str(s.get("name") or ""): s for s in step_rows}
    st_a = int((step_by_name.get("coder-1") or {}).get("step_id") or 0)
    st_b = int((step_by_name.get("coder-2") or {}).get("step_id") or 0)
    section = shared_context.packet_section(
        room.conn,
        room.scope_id,
        str(room.project),
        shared_context.scope_target_paths(room.conn, room.scope_id),
        budget_chars=8000,
    )
    pkt_a = work_packet_mod.compile_work_packet(room.conn, room.scope_id, st_a)
    pkt_b = work_packet_mod.compile_work_packet(room.conn, room.scope_id, st_b)
    case.check(
        "shared_context_pack_mounted_in_stratum1",
        shared_context.PACK_HEADING in pkt_a
        and "alpha_handler" in pkt_a
        and bool(section)
        and section in pkt_a
        and section in pkt_b,
        as_json({"section_chars": len(section), "heading": shared_context.PACK_HEADING})[:400],
    )

    # ── Open Bounty Board: first proof cancels siblings instantly ────────────
    opened = bounty.open_bounty(
        room.conn,
        room.scope_id,
        "find auth token verifier",
        strategies=["direct_scan", "symbol_search", "dependency_trace"],
        created_by=room.owner,
    )
    bounty_steps = opened.get("steps") or []
    case.check(
        "open_bounty_opens_race",
        bool(opened.get("ok"))
        and 2 <= int(opened.get("racer_count") or 0) <= 4
        and str(opened.get("race_group") or "").startswith("bounty:")
        and len(bounty_steps) == 3
        and len({s.get("strategy") for s in bounty_steps}) == 3
        and all(
            str((next((r for r in room.step_rows() if int(r.get("step_id") or 0) == int(s.get("step_id") or 0)), {}) or {}).get("race_group") or "")
            == opened.get("race_group")
            for s in bounty_steps
        ),
        as_json(opened)[:500],
    )
    for idx, s in enumerate(bounty_steps):
        with room.conn:
            room.conn.execute(
                "UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?",
                (f"racer-{idx}", room.scope_id, int(s["step_id"])),
            )
            room.conn.commit()
    hub = event_hub.EVENT_HUB
    sub_id, sync_ev = hub.subscribe_sync(root, event_types={"step.cancelled", "bounty.cancelled"})
    cancelled_hook: list[tuple[str, str]] = []
    winner_step = int(bounty_steps[0]["step_id"])
    try:
        proof = bounty.claim_bounty_proof(
            room.conn,
            room.scope_id,
            opened["bounty_id"],
            winner_step,
            "src/auth.py:10 verify_token() proves it",
            verified=True,
            by_session="racer-0",
            canceller=lambda scope_id, cs, item: cancelled_hook.append((scope_id, cs)),
        )
    finally:
        hub.unsubscribe_sync(sub_id)
    live = {int(s.get("step_id") or 0): str(s.get("status") or "") for s in room.step_rows()}
    state = bounty.bounty_state(room.conn, room.scope_id, opened["bounty_id"])
    case.check(
        "open_bounty_cancels_siblings_instantly",
        bool(proof.get("ok"))
        and proof.get("accepted") is True
        and proof.get("state") == "won"
        and int(proof.get("winner_step_id") or 0) == winner_step
        and int(proof.get("cancelled_count") or 0) == 2
        and proof.get("instant") is True
        and sync_ev.is_set()
        and sorted(cs for _scope, cs in cancelled_hook) == ["racer-1", "racer-2"]
        and live.get(winner_step) == "done"
        and all(live.get(int(s["step_id"])) == "skipped" for s in bounty_steps[1:])
        and state.get("state") == "won"
        and int(state.get("cancelled_count") or 0) == 2
        and [b.get("bounty_id") for b in bounty.bounty_board(room.conn, room.scope_id)] == [opened["bounty_id"]],
        as_json({"proof": {k: proof.get(k) for k in ("state", "cancelled_count", "instant")}, "live": live, "state": state})[:500],
    )

    # ── First-class workstream + single-workstream [Land Workstream Now] ─────
    ws_repo = _make_workstream_repo(room)
    ui_ws = bus.workstream_create(
        room.conn, room.scope_id, "ui", title="UI & Design", lead_session=room.owner,
        owned_globs=["ui/**"],
    )
    api_ws = bus.workstream_create(
        room.conn, room.scope_id, "api", title="API", lead_session=room.owner,
        owned_globs=["api/**"],
    )
    ui_branch = f"swarm/{room.scope_id}/ws/ui"
    api_branch = f"swarm/{room.scope_id}/ws/api"
    ui_sha = _commit_on_branch(ws_repo, "main", ui_branch, {"ui/panel.js": "export const Panel = () => null\n"}, "ui work")
    api_sha = _commit_on_branch(ws_repo, "main", api_branch, {"api/route.py": "def route(): return 'ok'\n"}, "api work")
    board = board_state.state_payload(room.conn, root, viewer=room.owner, scope_id=room.scope_id, board_limit=60)
    records = board.get("workstream_records") or []
    ui_rec = next((r for r in records if r.get("slug") == "ui"), {})
    land_action = ui_rec.get("land_action") or {}
    case.check(
        "workstream_bound_and_land_action_exposed",
        bool(ui_ws.get("ok"))
        and bool(api_ws.get("ok"))
        and ui_ws.get("channel") == "ws:ui"
        and ui_ws.get("staging_branch") == ui_branch
        and land_action.get("label") == "Land Workstream Now"
        and land_action.get("command") == "/swarm land --workstream ui"
        and ui_rec.get("integrate_branch") == ui_branch
        and int(board.get("counts", {}).get("workstream_records") or 0) >= 2,
        as_json({"ui_ws": ui_ws, "land_action": land_action, "records": [r.get("slug") for r in records]})[:500],
    )
    land = bus.workstream_land(
        room.conn, room.scope_id, "ui", project_root=str(ws_repo), actor_session=room.owner
    )
    manifest_row = room.conn.execute(
        "SELECT body FROM artifacts WHERE scope_id=? AND name='workstream_land:ui' ORDER BY id DESC LIMIT 1",
        (room.scope_id,),
    ).fetchone()
    manifest = json.loads(str(manifest_row["body"])) if manifest_row else {}
    case.check(
        "single_workstream_partial_harvest_lands_independently",
        bool(land.get("ok"))
        and int(land.get("landed_count") or 0) == 1
        and (land.get("landed") or [{}])[0].get("branch") == ui_branch
        and (land.get("landed") or [{}])[0].get("commit") == land.get("head_after")
        and (ws_repo / "ui" / "panel.js").exists()
        and not (ws_repo / "api" / "route.py").exists()
        and land.get("scope_stays_open") is True
        and str((bus.scope_get(room.conn, room.scope_id) or {}).get("state") or "") == "open"
        and (bus.workstream_get(room.conn, room.scope_id, "ui") or {}).get("state") == "landed"
        and bool((bus.workstream_get(room.conn, room.scope_id, "ui") or {}).get("verified"))
        and (bus.workstream_get(room.conn, room.scope_id, "api") or {}).get("state") != "landed"
        and manifest.get("workstream") == "ui"
        and manifest.get("landed_count") == 1
        and api_sha != ui_sha,
        as_json({"land": land, "manifest": manifest, "ui_state": (bus.workstream_get(room.conn, room.scope_id, "ui") or {}).get("state")})[:600],
    )
    desktop_src = (REPO_ROOT / "packages" / "desktop" / "src" / "07b-overview-workstreams.js").read_text(encoding="utf-8")
    case.check(
        "workstream_land_ui_contract_present",
        "Land Workstream Now" in desktop_src
        and "data-ws-land" in desktop_src
        and "workstream_records" in desktop_src
        and "contract_gate" in desktop_src,
        f"07b-overview-workstreams.js bytes={len(desktop_src)}",
    )

    # ── Post-wave @chore auto-formatting sweep (real helper + outer-loop) ────
    chore_proj = _make_chore_project(room)
    which = lambda tool: f"/fake/bin/{tool}" if tool in ("ruff", "prettier") else ""
    specs = chore_crew.detect_formatters(str(chore_proj), ["src/a.py", "src/b.js"], which_fn=which)
    by_name = {s.get("name"): s for s in specs}
    ran_cmds: list[list[str]] = []

    def _fake_runner(cmd, cwd, timeout=60):
        ran_cmds.append(list(cmd))
        return 0, "ok", ""

    sweep = chore_crew.run_post_wave_chore(
        str(chore_proj), ["src/a.py", "src/b.js"], runner=_fake_runner, which_fn=which, timeout=10
    )
    py_after = (chore_proj / "src" / "a.py").read_text(encoding="utf-8")
    js_after = (chore_proj / "src" / "b.js").read_text(encoding="utf-8")
    tools_ran = {r.get("tool") for r in sweep.get("ran") or []}
    ruff_cmd = next((r.get("cmd") for r in sweep.get("ran") or [] if r.get("tool") == "ruff"), [])
    prettier_cmd = next((r.get("cmd") for r in sweep.get("ran") or [] if r.get("tool") == "prettier"), [])
    case.check(
        "post_wave_chore_formats_and_cleans_debug",
        getattr(chore_crew, "run_post_wave_chore", None) is chore_crew.run_chore_sweep
        and "ruff" in by_name
        and "ruff-check-fix" in by_name
        and "prettier" in by_name
        and by_name["ruff"].get("files") == ["src/a.py"]
        and by_name["prettier"].get("files") == ["src/b.js"]
        and bool(sweep.get("ok"))
        and {"ruff", "ruff-check-fix", "prettier"} <= tools_ran
        and ruff_cmd[:2] == ["ruff", "format"]
        and "src/a.py" in ruff_cmd
        and "src/b.js" not in ruff_cmd
        and prettier_cmd[:1] == ["prettier"]
        and "--write" in prettier_cmd
        and "src/b.js" in prettier_cmd
        and "DEBUG add" not in py_after
        and "print(result)" in py_after
        and "console.log('debug add'" not in js_after
        and "debugger" not in js_after
        and int((sweep.get("debug_cleanup") or {}).get("removed_count") or 0) == 3
        and bool((sweep.get("parity") or {}).get("ok")),
        as_json({"ran": sweep.get("ran"), "debug": sweep.get("debug_cleanup"), "parity": sweep.get("parity")})[:600],
    )

    # Complete the swarm's planned writer/coordinator steps, then the post-wave outer-loop hook
    # fires on the last completed step and sweeps the scope project root.
    for name in ("coder-2", "verifier-1"):
        row = next((s for s in room.step_rows() if str(s.get("name") or "") == name), None)
        if row and str(row.get("status") or "") == "pending":
            bus.step_skip(room.conn, room.scope_id, int(row["step_id"]), reason="not needed for this lane", actor_session=room.owner)
    room.lane("coder-1", role="coder", paths=["src/alpha.py", "src/beta.py", "src/app.py"])
    room.write("coder-1", "README.md", "# Orchestration 2.0\n\n- lanes verified\n")
    writer_submit = room.submit("coder-1", summary="orchestration notes landed", files=["README.md"])
    wrap = room.wrap_up()
    case.check(
        "lane_write_submit_and_coordinator_closeout",
        bool(writer_submit.get("ok")) and bool(wrap.get("coordinated")),
        as_json({"submit": writer_submit, "wrap": wrap})[:400],
    )
    research_step = bus.step_create(
        room.conn,
        room.scope_id,
        name="research-lane",
        role_profile="researcher",
        work_packet={"objective": "post-wave chore sweep", "project_root": str(room.project)},
    )
    bus.step_mark_done(room.conn, room.scope_id, research_step, status="done")
    hook = outer_loop.on_step_completed(room.ctx, room.conn, room.scope_id, research_step)
    app_after = (room.project / "src" / "app.py").read_text(encoding="utf-8")
    chore_art = room.conn.execute(
        "SELECT body FROM artifacts WHERE scope_id=? AND name LIKE 'chore_sweep:%' ORDER BY id DESC LIMIT 1",
        (room.scope_id,),
    ).fetchone()
    hook_chore = hook.get("chore") or {}
    case.check(
        "outer_loop_post_wave_runs_chore_sweep",
        bool(hook.get("ok"))
        and hook.get("action") == "scope_digest_ready"
        and bool(hook_chore)
        and int(hook_chore.get("debug_prints_removed") or 0) >= 1
        and hook_chore.get("parity_ok") is True
        and "DEBUG value" not in app_after
        and bool(chore_art),
        as_json({"action": hook.get("action"), "reason": hook.get("reason"), "chore": hook_chore, "app": app_after, "steps": [(s.get("name"), s.get("status")) for s in room.step_rows()]})[:500],
    )

    # ── Final independent verifier lane records PASS ─────────────────────────
    verdict_step = bus.step_create(
        room.conn,
        room.scope_id,
        name="verifier-final",
        role_profile="verifier",
        work_packet={"objective": "Independently verify Orchestration 2.0 deliverables"},
    )
    case.check("verifier_step_created", int(verdict_step or 0) > 0, str(verdict_step))
    verifier_sess = room.lane("verifier-final", role="verifier")
    verdict = room.act(
        "verifier-final",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "P4-Ring, shared context, bounty race, chore sweep and workstream harvest verified",
            "evidence": ["oracle:builtin", "README.md"],
        },
    )
    case.check(
        "independent_verdict_recorded",
        bool(verdict.get("ok")) and bool(verifier_sess),
        as_json(verdict)[:300],
    )
    case.check("verifier_session_bound", bool(verifier_sess), str(verifier_sess))


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)

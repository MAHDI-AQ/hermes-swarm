"""Wave 28.4B: 3-tier file brain lifecycle wiring (focused fake-scope/DB tests).

Covers the runner/hook/tool/board seam over the sibling-built ``_brain`` package:
* project brain created on scope open;
* Tier-3 leases for Workers and Judges (never Helpers), exposed as ``SWARM_LEASE_DIR``;
* Attempt-2 gets Attempt-1's Ruled-Out Dead Ends through COMPASS and the work packet;
* terminal submit / retire folds the lease up and GCs it;
* scope_close folds verified workstreams, flips the ledger, invokes the optional
  cartographer hook, and removes the mission tree;
* board projection exposes brain/lease paths and ledger status;
* every seam is fail-safe when ``_brain`` is unavailable.
"""
from __future__ import annotations

import json
import shutil
import sys
import types
from pathlib import Path

import pytest

from _kit import PKG, load

bus = load("bus")
tools = load("tools")
init = load("__init__")
lifecycle = load("_hooks.lifecycle")
loop_driver = load("loop_driver")
board_state = load("board_state")
projection = load("_board.projection")
runner_spawn = load("_runner.spawn")
wake_steer = load("_runner.wake_steer")
proc_tree = load("_runner.proc_tree")

HELPER_ROLES = ("briefer", "chore", "toolsmith", "secretary", "refinery", "stewards")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    conn = bus.connect(db)
    yield db, conn
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def _reset_brain_caches() -> None:
    for mod in (lifecycle, runner_spawn, projection):
        fn = getattr(mod, "_brain_reset_cache", None)
        if callable(fn):
            fn()


@pytest.fixture
def fake_brain(tmp_path, monkeypatch):
    """Install a faithful fake ``_brain`` package (same public signatures as Wave 28.4A)."""
    data_root = tmp_path / "plugin-data" / "hermes-swarm"
    missions_root = data_root / "missions"
    calls: dict[str, list] = {
        "ensure": [],
        "create_lease": [],
        "fold": [],
        "close": [],
        "flip": [],
        "carto": [],
    }

    def _mission(bus_root, scope_id):
        if scope_id is None and bus_root is not None:
            scope_id = bus_root
        return missions_root / str(scope_id)

    def ensure_project_brain(project_root_or_space, primary_session="", domain="", *, swarm_dir=None):
        root = Path(project_root_or_space)
        bd = root / ".swarm" / "brain"
        bd.mkdir(parents=True, exist_ok=True)
        (bd / "domains").mkdir(parents=True, exist_ok=True)
        for fname, body in (
            ("NORTH_STAR.md", "# North Star\n"),
            ("ledger.json", "[]\n"),
            ("HANDOVER.md", "# Handover\n"),
        ):
            if not (bd / fname).exists():
                (bd / fname).write_text(body, encoding="utf-8")
        calls["ensure"].append({"project_root": str(root), "primary_session": primary_session})
        return {"ok": True, "brain_dir": str(bd)}

    def brain_dir(project_root_or_space, *, swarm_dir=None):
        return Path(project_root_or_space) / ".swarm" / "brain"

    def mission_root(bus_root=None, scope_id=None, *, create=False):
        p = _mission(bus_root, scope_id)
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    def workstream_dir(bus_root, scope_id, ws_slug, *, create=False):
        p = mission_root(bus_root, scope_id) / "workstreams" / str(ws_slug)
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    def lease_dir(bus_root, scope_id, step_id, role):
        if str(role).lower() in HELPER_ROLES:
            return None
        return mission_root(bus_root, scope_id) / "leases" / f"{step_id}_{role}_fake"

    def create_lease(
        bus_root,
        scope_id,
        step_id,
        role,
        *,
        attempt=None,
        ws_slug="",
        objective="",
        allowed_paths=None,
        dead_ends=None,
        notes="",
        **extra,
    ):
        rec = {
            "scope_id": str(scope_id),
            "step_id": int(step_id),
            "role": str(role),
            "attempt": attempt,
            "ws_slug": ws_slug,
            "objective": objective,
            "allowed_paths": list(allowed_paths or []),
            "dead_ends": [str(x) for x in (dead_ends or [])],
        }
        calls["create_lease"].append(rec)
        if str(role).lower() in HELPER_ROLES:
            return {"ok": True, "stateless": True, "lease_dir": None, "lease_id": None}
        ld = lease_dir(bus_root, scope_id, step_id, role)
        assert ld is not None
        ld.mkdir(parents=True, exist_ok=True)
        (ld / "raw_logs").mkdir(exist_ok=True)
        dead = rec["dead_ends"]
        compass = "# Compass\n\n## 2. My Exact Deliverable Objective\n" + str(objective or "")
        if dead:
            compass += "\n\n## Ruled-Out Dead Ends (Carried From Earlier Attempts)\n" + "\n".join(
                f"- {d}" for d in dead
            )
        else:
            compass += "\n\n## Ruled-Out Dead Ends\n- (none recorded)"
        (ld / "COMPASS.md").write_text(compass + "\n", encoding="utf-8")
        (ld / "NOTES.md").write_text("# Notes\n\n## Ruled-Out Dead Ends\n", encoding="utf-8")
        (ld / "CHECKLIST.json").write_text("[]\n", encoding="utf-8")
        return {
            "ok": True,
            "stateless": False,
            "lease_dir": str(ld),
            "lease_id": ld.name,
            "attempt": attempt or 1,
            "carried_dead_ends": dead,
            "files": {"compass": str(ld / "COMPASS.md")},
        }

    def fold_up_lease(
        bus_root,
        scope_id,
        step_id,
        role,
        ws_slug="",
        *,
        lease_path=None,
        outcome="done",
        dead_ends=None,
        findings=None,
        evidence=None,
        attempt=None,
        remove=True,
    ):
        ldir = Path(lease_path) if lease_path else lease_dir(bus_root, scope_id, step_id, role)
        dead = [str(x) for x in (dead_ends or [])] or ["attempt-1 dead end: plaintext lock retried in vain"]
        rec = {
            "scope_id": str(scope_id),
            "step_id": int(step_id),
            "role": str(role),
            "lease_path": str(ldir) if ldir else "",
            "outcome": str(outcome),
            "ws_slug": ws_slug,
            "attempt": attempt,
            "dead_ends": dead,
        }
        calls["fold"].append(rec)
        if str(role).lower() in HELPER_ROLES:
            return {"ok": True, "stateless": True, "helper": True, "deleted": False, "dead_ends": []}
        deleted = False
        if ldir is not None and ldir.is_dir() and remove:
            shutil.rmtree(ldir, ignore_errors=True)
            deleted = not ldir.is_dir()
        return {
            "ok": True,
            "lease_dir": str(ldir) if ldir else "",
            "dead_ends": dead,
            "deleted": deleted,
            "deleted_lease_dir": deleted,
        }

    def close_scope_fold(
        bus_root,
        scope_id,
        project_root=None,
        *,
        brain_dir=None,
        verified_ids=None,
        verified_items=None,
        domains=None,
        summary="",
        verified_by="scope_close",
        **kwargs,
    ):
        calls["close"].append(
            {
                "bus_root": bus_root,
                "scope_id": str(scope_id),
                "project_root": str(project_root or ""),
                "verified_ids": list(verified_ids or []),
                "domains": list(domains or []),
                "summary": summary,
                "verified_by": verified_by,
            }
        )
        return {
            "ok": True,
            "verified_workstreams": list(domains or []),
            "domains_updated": list(domains or []),
            "handover_path": str(Path(project_root or ".") / ".swarm" / "brain" / "HANDOVER.md"),
            "flipped": [],
        }

    def _ledger_path(target):
        p = Path(target)
        if p.name.lower() == "ledger.json":
            return p
        if p.name.lower() == "brain":
            return p / "ledger.json"
        if (p / ".swarm" / "brain").is_dir():
            return p / ".swarm" / "brain" / "ledger.json"
        return p / ".swarm" / "brain" / "ledger.json"

    def read_ledger(target):
        lp = _ledger_path(target)
        if not lp.is_file():
            return []
        raw = json.loads(lp.read_text(encoding="utf-8") or "[]")
        return raw if isinstance(raw, list) else []

    def flip_ledger_items(target, item_ids, *, verified_by="", evidence_ref=None, passes=True, strict=True):
        lp = _ledger_path(target)
        entries = read_ledger(target)
        ids = {str(i) for i in (item_ids or [])}
        calls["flip"].append({"target": str(target), "ids": sorted(ids), "verified_by": verified_by})
        for e in entries:
            if isinstance(e, dict) and str(e.get("id")) in ids:
                e["passes"] = bool(passes)
                e["verified_by"] = verified_by or "verified"
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text(json.dumps(entries, indent=2), encoding="utf-8")
        return [e for e in entries if isinstance(e, dict) and str(e.get("id")) in ids]

    def carto_on_close(*args, **kwargs):
        calls["carto"].append({"args": [str(a)[:120] for a in args], "kwargs": sorted(kwargs)})
        return {"ok": True}

    root_mod = types.ModuleType(f"{PKG}._brain")
    for fn in (
        ensure_project_brain,
        brain_dir,
        mission_root,
        workstream_dir,
        lease_dir,
        create_lease,
        fold_up_lease,
        close_scope_fold,
        read_ledger,
        flip_ledger_items,
    ):
        setattr(root_mod, fn.__name__, fn)
    root_mod.__path__ = []
    submods = {}
    for sub in ("layout", "lease_desk", "fold_up", "ledger"):
        m = types.ModuleType(f"{PKG}._brain.{sub}")
        m.__package__ = f"{PKG}._brain"
        submods[sub] = m
    for name, mod in {f"{PKG}._brain": root_mod, **{m.__name__: m for m in submods.values()}}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    carto_mod = types.ModuleType(f"{PKG}._stewards.cartographer")
    carto_mod.on_scope_close = carto_on_close
    monkeypatch.setitem(sys.modules, f"{PKG}._stewards.cartographer", carto_mod)
    _reset_brain_caches()
    yield {
        "calls": calls,
        "mission_root": mission_root,
        "lease_dir": lease_dir,
        "data_root": data_root,
    }
    _reset_brain_caches()


def _scope(conn, tmp_path, scope_id="sc_brain", root="sw_brain", owner="primary"):
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)
    sc = bus.scope_open(
        conn,
        root_swarm_id=root,
        owner_session=owner,
        tier="B",
        vision_anchor="Build the project",
        scope_id=scope_id,
        loop_spec={"project_root": str(proj)},
    )
    return sc, proj


def _step(conn, scope_id, name, role="coder", *, lane_key=None, packet=None):
    wp = {
        "objective": f"Deliver {name}",
        "workstream": "auth",
        "project_root": str(next(iter([""]), "")),
    }
    if packet:
        wp.update(packet)
    return bus.step_create(conn, scope_id, name=name, role_profile=role, lane_key=lane_key or name, work_packet=wp)


def test_scope_open_creates_project_brain(tmp_path, env, fake_brain):
    _, conn = env
    sc, proj = _scope(conn, tmp_path, scope_id="sc_open", root="sw_open")
    assert (proj / ".swarm" / "brain" / "NORTH_STAR.md").is_file()
    assert fake_brain["calls"]["ensure"], "ensure_project_brain must run on scope open"
    assert fake_brain["calls"]["ensure"][-1]["project_root"] == str(proj)
    assert sc["scope_id"] == "sc_open"


def test_worker_and_judge_get_lease_helpers_stay_stateless(tmp_path, env, fake_brain):
    _, conn = env
    sc, proj = _scope(conn, tmp_path, scope_id="sc_lease", root="sw_lease")
    sid = sc["scope_id"]
    worker_step = _step(conn, sid, "coder-1", role="coder", packet={"project_root": str(proj)})
    res = runner_spawn.spawn_step(None, conn, sid, worker_step)
    assert res["ok"] is True and res["mode"] == "spec_only"
    lease_env = res["launch_spec"]["env"]["SWARM_LEASE_DIR"]
    assert lease_env and Path(lease_env).is_dir()
    assert (Path(lease_env) / "COMPASS.md").is_file()
    assert res["launch_spec"]["brain_lease_dir"] == lease_env
    assert "SWARM_LEASE_DIR" in res["launch_spec"]["context"]
    packet_row = bus.step_get(conn, sid, worker_step) or {}
    pkt = json.loads(packet_row.get("work_packet_json") or "{}")
    assert pkt["brain_lease_dir"] == lease_env
    assert pkt["brain_project_dir"].endswith("brain")
    assert pkt["brain_workstream_dir"]
    assert pkt["brain_seat_tier"] == "worker"
    assert any(c["role"] == "coder" for c in fake_brain["calls"]["create_lease"])

    judge_step = _step(conn, sid, "verify-1", role="verifier", packet={"project_root": str(proj)})
    jres = runner_spawn.spawn_step(None, conn, sid, judge_step)
    jlease = jres["launch_spec"]["env"]["SWARM_LEASE_DIR"]
    assert jlease and Path(jlease).is_dir()
    assert any(c["role"] == "verifier" for c in fake_brain["calls"]["create_lease"])

    before_helpers = len(fake_brain["calls"]["create_lease"])
    for role in HELPER_ROLES:
        step = _step(conn, sid, f"help-{role}", role=role, packet={"project_root": str(proj)})
        hres = runner_spawn.spawn_step(None, conn, sid, step)
        assert hres["ok"] is True and hres["mode"] == "spec_only"
        assert "SWARM_LEASE_DIR" not in (hres["launch_spec"].get("env") or {}), f"{role} must be stateless"
        assert "brain_lease_dir" not in hres
        hpkt = json.loads((bus.step_get(conn, sid, step) or {}).get("work_packet_json") or "{}")
        assert "brain_lease_dir" not in hpkt and "lease_dir" not in hpkt
        assert hpkt.get("brain_seat_tier") == "helper"
    # Helpers never even reach create_lease.
    assert len(fake_brain["calls"]["create_lease"]) == before_helpers
    lease_root = fake_brain["mission_root"](None, sid) / "leases"
    assert not lease_root.exists() or all("verifier" in p.name or "coder" in p.name for p in lease_root.iterdir())


def test_wake_binds_lease_dir_through_register_session_env(tmp_path, env, fake_brain):
    _, conn = env
    sc, proj = _scope(conn, tmp_path, scope_id="sc_wake", root="sw_wake")
    sid = sc["scope_id"]
    lane = "coder-w"
    step_id = _step(conn, sid, lane, role="coder", packet={"project_root": str(proj)})
    res = runner_spawn.spawn_step(None, conn, sid, step_id)
    lease = res["launch_spec"]["env"]["SWARM_LEASE_DIR"]
    bus.roster_upsert(conn, sid, lane, role_name=lane, role_profile="coder", parent_session="primary")
    bus.step_claim_cas(conn, sid, lane, role_name=lane, lane_key=lane)
    member = bus.member_row(conn, sid, lane)
    wake_steer._bind_wake_brain_env(conn, sid, lane, member, step_id=step_id)
    resolved = proc_tree.lane_env_resolver(lane) or {}
    assert resolved.get("SWARM_LEASE_DIR") == lease
    assert resolved.get("SWARM_LANE_ID") == f"{sid}:{lane}"


def test_attempt_2_compass_and_packet_carry_ruled_out_dead_ends(tmp_path, env, fake_brain):
    _, conn = env
    sc, proj = _scope(conn, tmp_path, scope_id="sc_a2", root="sw_a2")
    sid = sc["scope_id"]
    dead = ["do not use a global sqlite lock", "raw TCP probe hangs"]
    step_id = _step(
        conn,
        sid,
        "coder-a2",
        role="coder",
        packet={
            "project_root": str(proj),
            "brain_ruled_out_dead_ends": dead,
            "workstream": "auth",
        },
    )
    conn.execute("UPDATE steps SET attempt = 2 WHERE scope_id = ? AND step_id = ?", (sid, step_id))
    conn.commit()
    res = runner_spawn.spawn_step(None, conn, sid, step_id)
    assert res["ok"] is True and res["mode"] == "spec_only"
    lease = Path(res["launch_spec"]["env"]["SWARM_LEASE_DIR"])
    compass = (lease / "COMPASS.md").read_text(encoding="utf-8")
    for d in dead:
        assert d in compass
    context = res["launch_spec"]["context"]
    assert "Ruled-Out Dead Ends" in context
    for d in dead:
        assert d in context
    recorded = [c for c in fake_brain["calls"]["create_lease"] if c["step_id"] == step_id]
    assert recorded and set(dead) <= set(recorded[-1]["dead_ends"])
    folds = [f for f in fake_brain["calls"]["fold"] if f["step_id"] == step_id]
    assert folds and folds[-1]["outcome"] == "replaced"


def test_hive_submit_done_folds_lease_and_persists_dead_ends(tmp_path, env, fake_brain):
    _, conn = env
    sc, proj = _scope(conn, tmp_path, scope_id="sc_sub", root="sw_sub")
    sid = sc["scope_id"]
    lane = "coder-sub"
    step_id = _step(conn, sid, lane, role="coder", packet={"project_root": str(proj)})
    bus.roster_upsert(conn, sid, lane, role_name=lane, role_profile="coder", parent_session="primary")
    spawned = runner_spawn.spawn_step(None, conn, sid, step_id)
    lease = Path(spawned["launch_spec"]["env"]["SWARM_LEASE_DIR"])
    assert lease.is_dir()
    bus.step_claim_cas(conn, sid, lane, role_name=lane, lane_key=lane)
    out = json.loads(
        tools.hive_submit(
            {"scope_id": sid, "step_id": step_id, "outcome": "done", "summary": "auth shipped"},
            session_id=lane,
        )
    )
    assert out.get("ok") is True, out
    folds = [f for f in fake_brain["calls"]["fold"] if f["step_id"] == step_id and f["role"] == "coder"]
    assert folds, "submit done must fold the Worker lease"
    assert folds[-1]["outcome"] == "done"
    assert not lease.exists(), "fold-up must delete the dispensable lease directory"
    pkt = json.loads((bus.step_get(conn, sid, step_id) or {}).get("work_packet_json") or "{}")
    assert pkt.get("brain_ruled_out_dead_ends")


def test_scope_close_folds_flips_invokes_cartographer_and_removes_mission(tmp_path, env, fake_brain):
    _, conn = env
    sc, proj = _scope(conn, tmp_path, scope_id="sc_close", root="sw_close")
    sid = sc["scope_id"]
    step_id = _step(conn, sid, "coder-close", role="coder", packet={"project_root": str(proj), "workstream": "auth"})
    runner_spawn.spawn_step(None, conn, sid, step_id)
    bus.step_mark_done(conn, sid, step_id, status="done")
    ledger_path = proj / ".swarm" / "brain" / "ledger.json"
    ledger_path.write_text(
        json.dumps(
            [
                {"id": "M-01", "domain": "auth", "requirement": "Auth works", "acceptance_check": "pytest", "passes": False},
                {"id": "M-02", "domain": "billing", "requirement": "Billing works", "acceptance_check": "pytest", "passes": False},
            ]
        ),
        encoding="utf-8",
    )
    mission = fake_brain["mission_root"](None, sid)
    assert mission.is_dir()
    res = lifecycle.brain_on_scope_close(
        conn,
        sid,
        result={"verified": True, "closed_by": "owner", "summary": "all verified"},
        summary="all verified",
    )
    assert res.get("ok") is True
    assert any(c["scope_id"] == sid for c in fake_brain["calls"]["close"])
    close_call = [c for c in fake_brain["calls"]["close"] if c["scope_id"] == sid][-1]
    assert close_call["verified_ids"] == ["M-01"]
    assert close_call["domains"] == ["auth"]
    assert fake_brain["calls"]["flip"], "verified ledger item must be flipped"
    flipped_ids = set().union(*(set(f["ids"]) for f in fake_brain["calls"]["flip"]))
    assert "M-01" in flipped_ids and "M-02" not in flipped_ids
    ledger_after = json.loads(ledger_path.read_text(encoding="utf-8"))
    by_id = {e["id"]: e for e in ledger_after}
    assert by_id["M-01"]["passes"] is True
    assert by_id["M-02"]["passes"] is False
    # Phase B: duplicate synchronous cartographer invocation removed from lifecycle.py
    # (stewards dispatch asynchronously via live_wiring.py when enabled).
    assert not fake_brain["calls"]["carto"]
    assert not mission.exists(), "mission tree (leases included) must be removed on close"
    assert (proj / ".swarm" / "brain").is_dir(), "durable project brain must remain"


def test_bus_scope_close_wrapper_runs_close_fold(tmp_path, env, fake_brain):
    _, conn = env
    sc, proj = _scope(conn, tmp_path, scope_id="sc_wrap", root="sw_wrap")
    sid = sc["scope_id"]
    mission = fake_brain["mission_root"](None, sid, create=True)
    (mission / "leases" / "1_coder_abcd").mkdir(parents=True)
    closed = bus.scope_close(conn, sid, "primary", summary="wrapped close", force=True)
    assert isinstance(closed, dict)
    assert any(c["scope_id"] == sid for c in fake_brain["calls"]["close"])
    assert not mission.exists()


def test_board_projection_exposes_brain_and_lease_paths(tmp_path, env, fake_brain):
    _, conn = env
    sc, proj = _scope(conn, tmp_path, scope_id="sc_proj", root="sw_proj", owner="owner_p")
    sid = sc["scope_id"]
    step_id = _step(conn, sid, "coder-p", role="coder", packet={"project_root": str(proj), "workstream": "auth"})
    spawned = runner_spawn.spawn_step(None, conn, sid, step_id)
    lease = spawned["launch_spec"]["env"]["SWARM_LEASE_DIR"]
    payload = board_state.state_payload(conn, "sw_proj", viewer="owner_p", scope_id=sid)
    assert payload["ok"] is True
    brain = payload["brain"]
    assert brain["available"] is True
    assert brain["project_dir"].endswith("brain")
    assert brain["mission_dir"]
    assert brain["lease_count"] >= 1
    assert brain["leases_on_disk"] >= 1
    assert any(l["step_id"] == step_id and l["lease_dir"] == lease and l["exists"] for l in brain["leases"])
    assert payload["status"]["brain"]["lease_count"] == brain["lease_count"]
    assert "brain" in payload["slice_revs"]


def test_fail_safe_when_brain_is_unavailable(tmp_path, env, fake_brain, monkeypatch):
    _, conn = env
    sc, proj = _scope(conn, tmp_path, scope_id="sc_nobrain", root="sw_nobrain")
    sid = sc["scope_id"]
    # Hide the brain from every adapter.
    for mod in (lifecycle, runner_spawn, projection):
        monkeypatch.setattr(mod, "_brain_modules", lambda: [])
    for mod in (lifecycle, runner_spawn):
        monkeypatch.setattr(mod, "_brain_fn", lambda *a, **k: None)
    step_id = _step(conn, sid, "coder-nb", role="coder", packet={"project_root": str(proj)})
    res = runner_spawn.spawn_step(None, conn, sid, step_id)
    assert res["ok"] is True and res["mode"] == "spec_only"
    assert "SWARM_LEASE_DIR" not in (res["launch_spec"].get("env") or {})
    payload = board_state.state_payload(conn, "sw_nobrain", viewer="primary", scope_id=sid)
    assert payload["ok"] is True
    assert payload["brain"]["available"] is False
    assert payload["brain"]["lease_count"] == 0
    assert board_state.state_payload(conn, "sw_nobrain", viewer="primary", scope_id=sid)["ok"] is True
    # close fold is a safe no-op
    close_res = lifecycle.brain_on_scope_close(conn, sid, result={"verified": True, "summary": "noop"})
    assert isinstance(close_res, dict)

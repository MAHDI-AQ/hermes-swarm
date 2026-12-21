"""v0.35.2 Lane F5 reality regression tests: schema parity, close proof retention,
shadow/unborn git undo + keep_paths + scope.undo event, proof capsule shadow diffs,
hive_artifact type alias, and hive_claim signal_board_event.

Hermetic tests using ``tmp_path`` only (EL-15 / EL-20 safe).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from _kit import load

bus = load("bus")
schemas = load("schemas")
tools = load("tools")
scope_lc = load("_tools.scope_lifecycle")
sg = load("_runner.shadow_git")

PRIMARY = "sess_f5_primary"


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "project"
    proj.mkdir(parents=True, exist_ok=True)
    db = home / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setenv("SWARM_WORKSPACE_ROOT", str(proj))
    monkeypatch.delenv("HERMES_SWARM_OPT_IN", raising=False)
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))
    conn = bus.connect(str(db))
    yield {"home": home, "proj": proj, "db": db, "conn": conn}
    conn.close()
    bus.close_pooled(str(db))


# ── 1. Strict MICRO <= FULL schema parity + promoted live params ─────────────


def test_f5_micro_schemas_are_strict_subsets_of_full_schemas():
    pairs = [
        (schemas.HIVE_SUBMIT, schemas.MICRO_SUBMIT),
        (schemas.HIVE_POST, schemas.MICRO_POST),
        (schemas.HIVE_INBOX, schemas.MICRO_INBOX),
        (schemas.HIVE_MEMORY, schemas.MICRO_MEMORY),
        (schemas.HIVE_ARTIFACT, schemas.MICRO_ARTIFACT),
        (schemas.HIVE_TASK, schemas.MICRO_TASK),
        (schemas.HIVE_REVIEW, schemas.MICRO_REVIEW),
        (schemas.HIVE_SCOPE, schemas.MICRO_SCOPE),
        (schemas.HIVE_SPAWN, schemas.MICRO_SPAWN),
    ]
    for full, micro in pairs:
        fp = full["parameters"]["properties"]
        mp = micro["parameters"]["properties"]
        extra = set(mp) - set(fp)
        assert not extra, f"{micro['name']} has props missing from FULL: {sorted(extra)}"
        for key in set(fp) & set(mp):
            assert fp[key].get("type") == mp[key].get("type"), (
                f"{full['name']}.{key} type drift: full={fp[key].get('type')} micro={mp[key].get('type')}"
            )

    # Confirm MICRO-parity promoted props exist in FULL schemas while preserving cold-chat diet.
    assert {"artifacts", "checklist_completed", "handoff"} <= set(
        schemas.HIVE_SUBMIT["parameters"]["properties"]
    )
    assert {"summary"} <= set(schemas.HIVE_SCOPE["parameters"]["properties"])
    assert len(schemas.HIVE_SCOPE["parameters"]["properties"]) <= 25
    assert {"helper", "brief"} <= set(schemas.HIVE_TASK["parameters"]["properties"])


# ── 2. Close echo > 4KB retains compact proof_artifacts + logs receipt_error ─


def test_f5_close_echo_retains_compact_proof_refs_when_over_4kb(env, monkeypatch):
    sid = "sw-f5-close"
    bus.scope_open(env["conn"], root_swarm_id=sid, owner_session=PRIMARY, vision_anchor="close echo", scope_id=sid,
                   loop_spec={"project_root": str(env["proj"])})
    env["conn"].commit()

    big_proofs = [
        {"id": i + 1, "artifact_id": i + 1, "name": f"shot_{i}.png", "kind": "screenshot", "caption": "x" * 900}
        for i in range(10)
    ]
    fake_receipt = {
        "schema": "hermes-swarm/completion-receipt@1",
        "scope_id": sid,
        "state": "closed",
        "verified": True,
        "summary": "S" * 1200,
        "deliverables_count": 10,
        "proof_artifacts": big_proofs,
        "run_cmd": "node scripts/serve.mjs",
        "cost": {"cost_usd": 0.0, "tokens": 1234, "calls": 5},
        "git": {"base_sha": "aaa", "landed_sha": "bbb", "files": [{"path": f"f{i}.js"} for i in range(30)]},
        "checks": {"total": 2, "passed": 2, "failed": 0},
        "verdicts": [{"verdict": "PASS", "self_verdict": False}],
    }
    monkeypatch.setattr(
        scope_lc,
        "record_scope_git_landing",
        lambda *a, **kw: {"ok": True, "receipt_artifact_id": 77, "base_sha": "aaa", "landed_sha": "bbb", "receipt": fake_receipt},
    )
    out = json.loads(tools.hive_scope({"action": "close", "scope_id": sid, "force": True, "summary": "S" * 1200}, session_id=PRIMARY))
    assert out["ok"] is True
    assert out["closed"] is True
    assert out["receipt_artifact_id"] == 77
    assert out["proof_artifacts"], "proof_artifacts must NOT be wiped to [] on >4KB trim!"
    assert len(out["proof_artifacts"]) <= 4
    assert set(out["proof_artifacts"][0].keys()) <= {"id", "artifact_id", "name", "kind", "type"}


# ── 3. Unborn git repo routes to shadow undo, passes keep_paths, emits event ─


def test_f5_shadow_undo_passes_keep_paths_handles_unborn_and_emits_event(env):
    sid = "sw-f5-undo"
    proj = env["proj"]
    bus_root = env["home"] / "plugin-data" / "swarm-bus"
    (proj / "app.js").write_text("base\n", encoding="utf-8")
    (proj / "keep.txt").write_text("keep-base\n", encoding="utf-8")

    # Ensure shadow baseline BEFORE creating an unborn .git dir.
    ens = sg.ensure_shadow_repo(proj, bus_root, sid, commit_baseline=True)
    assert ens["ok"] is True, ens

    # Simulate an unborn git repo (git init with zero commits / no HEAD).
    init_res = subprocess.run(["git", "init", "-q"], cwd=str(proj), capture_output=True, text=True)
    assert init_res.returncode == 0
    (proj / "app.js").write_text("swarm-edit\n", encoding="utf-8")
    (proj / "keep.txt").write_text("operator-keep\n", encoding="utf-8")

    bus.scope_open(env["conn"], root_swarm_id=sid, owner_session=PRIMARY, vision_anchor="undo test", scope_id=sid,
                   loop_spec={"project_root": str(proj)})
    env["conn"].commit()

    # Proof capsule picks up shadow_git files/diffs on unborn/non-git repo.
    cap = scope_lc.build_proof_capsule(env["conn"], sid, project_root=str(proj))
    assert cap["ok"] is True
    assert cap["data"]["git"].get("shadow") is True
    assert any("app.js" in str(f.get("path") or "") for f in cap["data"]["git"].get("files") or [])

    # undo_scope_git routes unborn repo to _undo_shadow_git and passes keep_paths directly to sg.undo.
    sg_live = scope_lc._shadow_git_module()
    orig_undo = sg_live.undo
    seen_keep: list[tuple[str, ...]] = []

    def _spy_undo(git_dir, work_tree, **kw):
        seen_keep.append(tuple(kw.get("keep_paths") or ()))
        return orig_undo(git_dir, work_tree, **kw)

    with mock.patch.object(sg_live, "undo", side_effect=_spy_undo):
        undone = scope_lc.undo_scope_git(env["conn"], sid, keep_paths=["keep.txt"], force=True, project_root=str(proj))

    assert undone["ok"] is True, undone
    assert undone.get("method") == "shadow-restore"
    assert seen_keep == [("keep.txt",)], seen_keep
    assert (proj / "app.js").read_text(encoding="utf-8") == "base\n"
    assert (proj / "keep.txt").read_text(encoding="utf-8") == "operator-keep\n"

    # Verify scope.undo event persisted for @calibrator.
    ev = env["conn"].execute(
        "SELECT event_type, payload_json FROM events WHERE scope_id=? AND event_type='scope.undo' ORDER BY seq DESC LIMIT 1",
        (sid,),
    ).fetchone()
    assert ev is not None
    assert json.loads(ev["payload_json"])["method"] == "shadow-restore"


# ── 4. hive_artifact accepts type= alias & hive_claim signals board event ────


def test_f5_artifact_type_alias_and_claim_signals_board_event(env):
    sid = "sw-f5-collab"
    bus.scope_open(env["conn"], root_swarm_id=sid, owner_session=PRIMARY, vision_anchor="collab test", scope_id=sid)
    env["conn"].commit()

    pub = json.loads(
        tools.hive_artifact(
            {"action": "publish", "scope_id": sid, "type": "report", "name": "summary.md", "content": "all green"},
            session_id=PRIMARY,
        )
    )
    assert pub["ok"] is True, pub
    assert pub["kind"] == "report"

    lst = json.loads(tools.hive_artifact({"action": "list", "scope_id": sid, "type": "report"}, session_id=PRIMARY))
    assert lst["ok"] is True and len(lst["artifacts"]) == 1

    with mock.patch.object(tools._driver, "signal_board_event") as sig:
        cl = json.loads(tools.hive_claim({"action": "claim", "scope_id": sid, "item": "src/a.py"}, session_id=PRIMARY))
        assert cl["ok"] is True
        rl = json.loads(tools.hive_claim({"action": "release", "scope_id": sid, "item": "src/a.py"}, session_id=PRIMARY))
        assert rl["ok"] is True
        assert sig.call_count == 2

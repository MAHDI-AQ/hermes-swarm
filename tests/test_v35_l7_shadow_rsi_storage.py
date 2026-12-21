"""v0.35.0 L7 — Shadow RSI default, subfolder Brain anchoring, deterministic seeding & unified state root."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
import path_utils  # noqa: E402
from _brain import layout as brain_layout  # noqa: E402
from _bus import blobs as bus_blobs  # noqa: E402
from _hooks import live_wiring  # noqa: E402
from _hooks import middleware as hooks_mw  # noqa: E402
from _stewards import coach, kaizen, warden  # noqa: E402


def _read_plugin_yaml_rsi_default() -> str:
    txt = (REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8")
    lines = txt.splitlines()
    for i, ln in enumerate(lines):
        if ln.strip() == "rsi_mode:":
            for nxt in lines[i + 1 : i + 8]:
                if nxt.strip().startswith("default:"):
                    return nxt.split(":", 1)[1].strip().strip("\"'")
    return ""


def test_l7_default_rsi_mode_is_shadow_and_keeps_live_injection_opt_in(tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_SWARM_RSI_MODE", raising=False)
    assert warden.DEFAULT_RSI_MODE == "propose_only"
    assert warden.resolve_rsi_mode() == "propose_only"
    assert warden.resolve_rsi_tier() == "shadow"
    assert _read_plugin_yaml_rsi_default() == "shadow"
    # Live packet/launch mutations remain strictly opt-in (`active` / `canary_auto` only).
    assert coach.load_coach_lessons_for_packet(tmp_path, "coder")["lessons"] == []
    assert kaizen.load_kaizen_hints_for_launch(tmp_path) == {}
    # Explicit `off` still disables RSI completely.
    assert warden.resolve_rsi_mode("off") == "off"
    assert warden.resolve_rsi_tier("off") == "off"


def test_l7_shadow_rsi_observes_outcomes_on_close_without_prompt_mutation(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    monkeypatch.delenv("HERMES_SWARM_RSI_MODE", raising=False)
    proj = tmp_path / "repo"
    proj.mkdir()
    db_file = tmp_path / "bus.db"
    conn = bus.connect(db_file)
    observed_calls: list[dict[str, Any]] = []
    dispatched_modes: list[str] = []

    class _FakeDisp:
        @staticmethod
        def hydrate_steward_event(_conn, _scope, scope_id, project_root, **kw):
            return {"scope_id": scope_id, "project_root": project_root, "baseline_metrics": {"retries": 2}, **kw}

        @staticmethod
        def evaluate_triggers(_ev):
            return [{"steward": "coach", "trigger": "high_retries"}]

        @staticmethod
        def dispatch(_ctx, _ev, *, project_root="", conn=None, config=None, defer=False):
            dispatched_modes.append(str((config or {}).get("rsi_mode") or ""))
            return {"ok": True, "mode": (config or {}).get("rsi_mode")}

    class _FakeLedger:
        @staticmethod
        def observe_run_outcome(_conn, *, project_root="", scope_id="", metrics=None):
            observed_calls.append({"project_root": project_root, "scope_id": scope_id, "metrics": metrics})
            return {"ok": True, "observed": []}

    orig_mod = live_wiring._mod  # noqa: SLF001

    def _fake_mod(name: str):
        if name == "_stewards.dispatcher":
            return _FakeDisp
        if name == "_stewards.canary_ledger":
            return _FakeLedger
        return orig_mod(name)

    monkeypatch.setattr(live_wiring, "_mod", _fake_mod)
    monkeypatch.setattr(live_wiring, "_runtime_cfg", lambda: {})
    try:
        sc = "sw-l7-shadow"
        bus.scope_open(conn, root_swarm_id=sc, owner_session="own-1", tier="B", vision_anchor="Ship app", scope_id=sc)
        res = live_wiring.steward_post_close_dispatch(
            conn, {"owner_session": "own-1"}, sc, str(proj), ctx=object(), verified=True
        )
        assert res["ok"] is True
        if res.get("thread") is not None:
            res["thread"].join(timeout=3.0)
        assert len(observed_calls) == 1
        assert observed_calls[0]["scope_id"] == sc
        assert dispatched_modes == ["propose_only"]
    finally:
        bus.close_pooled(db_file)


def test_l7_resolve_deliverable_root_anchors_subfolder_and_blocks_escape(tmp_path):
    parent = tmp_path / "monorepo"
    sub = parent / "my-new-app"
    sub.mkdir(parents=True)
    # 1. Shared top-level path across steps resolves to deliverable subfolder.
    steps = [
        {"work_packet_json": json.dumps({"paths": ["my-new-app/src/core.js", "my-new-app/tests/core.test.mjs"]})},
        {"work_packet_json": json.dumps({"paths": ["my-new-app/src/ui.js"]})},
    ]
    assert brain_layout.resolve_deliverable_root(parent, steps=steps) == str(sub.resolve())
    # 2. Explicit subfolder mention in goal resolves cleanly.
    assert (
        brain_layout.resolve_deliverable_root(parent, goal="Build a CLI inside a new subfolder `my-new-app/`")
        == str(sub.resolve())
    )
    # 3. Traversal attempt is rejected (EL-19) and falls back to parent.
    assert (
        brain_layout.resolve_deliverable_root(parent, goal="Build inside subfolder ../outside/")
        == str(parent.resolve())
    )
    # 4. Generic single `src/` dir does NOT hijack root.
    (parent / "src").mkdir()
    assert (
        brain_layout.resolve_deliverable_root(parent, paths=["src/a.py", "src/b.py"])
        == str(parent.resolve())
    )


def test_l7_close_hooks_seed_north_star_ledger_and_proof_capsule(tmp_path, monkeypatch):
    hh = tmp_path / "hh"
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.delenv("HERMES_SWARM_RSI_MODE", raising=False)
    parent = tmp_path / "workspace"
    app = parent / "demo-service"
    app.mkdir(parents=True)
    db_file = tmp_path / "close.db"
    conn = bus.connect(db_file)
    try:
        sc = "sw-l7-close"
        bus.scope_open(
            conn,
            root_swarm_id=sc,
            owner_session="own-close",
            tier="B",
            vision_anchor="Build demo-service REST API inside subfolder demo-service/",
            scope_id=sc,
        )
        conn.execute(
            "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
            (json.dumps({"project_root": str(parent)}), sc),
        )
        conn.execute(
            "INSERT INTO artifacts(scope_id, type, name, producer_session, meta_json, created_ts) VALUES(?, 'file', 'server.py', 'own-close', '{}', 1.0)",
            (sc,),
        )
        conn.execute(
            "INSERT INTO artifacts(scope_id, type, name, producer_session, meta_json, created_ts) VALUES(?, 'screenshot', 'home.png', 'own-close', ?, 2.0)",
            (sc, json.dumps({"mime_type": "image/png"})),
        )
        conn.execute(
            "INSERT INTO artifacts(scope_id, type, name, producer_session, meta_json, created_ts) VALUES(?, 'evidence', 'pytest', 'own-close', '{}', 3.0)",
            (sc,),
        )
        conn.commit()
        monkeypatch.setattr(live_wiring, "_runtime_cfg", lambda: {})
        monkeypatch.setattr(
            live_wiring,
            "steward_post_close_dispatch",
            lambda *_a, **_kw: {"ok": True, "triggers": [{"steward": "coach"}], "scheduled": "test"},
        )
        out = live_wiring.run_close_time_hooks(
            conn, sc, result={"verified": True, "summary": "All API checks passed", "closed_by": "primary"}
        )
        assert out["deliverable_root"] == str(app.resolve())
        assert out["proof_capsule"]["schema"] == "proof_capsule.v1"
        assert out["proof_capsule"]["verified"] is True
        assert out["proof_capsule"]["deliverables_count"] == 1
        assert out["proof_capsule"]["proof_count"] == 1
        assert out["proof_capsule"]["checks_count"] == 1
        assert out["roi"]["north_star_seeded"] is True
        assert out["roi"]["ledger_updated"] is True
        assert out["roi"]["proof_capsule_present"] is True
        assert out["roi"]["rsi_mode"] == "shadow"

        proj_dir = Path(brain_layout.resolve_swarm_dir(app))
        ns_txt = (proj_dir / "brain" / "NORTH_STAR.md").read_text(encoding="utf-8")
        assert "Build demo-service REST API" in ns_txt
        assert brain_layout._NORTH_STAR_PLACEHOLDER not in ns_txt  # noqa: SLF001
        # Must NOT overwrite a Primary-authored NORTH_STAR.md.
        custom = "# North Star\n\n## Vision\n- Handcrafted custom vision\n"
        (proj_dir / "brain" / "NORTH_STAR.md").write_text(custom, encoding="utf-8")
        assert brain_layout.seed_north_star_if_placeholder(proj_dir, vision_anchor="Should not overwrite") is False
        assert (proj_dir / "brain" / "NORTH_STAR.md").read_text(encoding="utf-8") == custom

        outcomes = json.loads((proj_dir / "brain" / "outcomes.json").read_text(encoding="utf-8"))
        assert len(outcomes) == 1 and outcomes[0]["scope_id"] == sc and outcomes[0]["proof_count"] == 1
    finally:
        bus.close_pooled(db_file)


def test_l7_unified_state_root_and_legacy_read_fallback(tmp_path, monkeypatch):
    hh = tmp_path / "hh"
    monkeypatch.setenv("HERMES_HOME", str(hh))
    state_root = path_utils.hermes_swarm_state_root()
    assert state_root == hh / "plugin-data" / "hermes-swarm" / "state"
    assert path_utils.hermes_swarm_tmp_root() == state_root / "tmp"
    assert bus_blobs._mem_blobs_dir() == state_root / "tmp" / "mem-blobs"  # noqa: SLF001
    assert brain_layout.external_state_root() == state_root
    # Standard swarm-bus root now maps missions under state/missions/.
    bus_r = path_utils.swarm_bus_root()
    assert brain_layout.data_root(bus_r) == state_root
    assert brain_layout.mission_root(bus_r, "sw-new") == state_root / "missions" / "sw-new"
    # Pre-v0.35.0 legacy mission dir still resolves via legacy_mission_root / read-fallback.
    legacy_dir = hh / "plugin-data" / "hermes-swarm" / "missions" / "sw-old"
    legacy_dir.mkdir(parents=True)
    assert brain_layout.legacy_mission_root(bus_r, "sw-old") == legacy_dir
    assert brain_layout.mission_root(bus_r, "sw-old", create=False) == legacy_dir
    # Space guard recognizes both unified `state/spaces/` and legacy `spaces/`.
    assert hooks_mw._looks_like_topic_space(str(state_root / "spaces" / "s1" / "a.md")) is True  # noqa: SLF001
    assert hooks_mw._looks_like_topic_space(str(hh / "plugin-data" / "hermes-swarm" / "spaces" / "s1" / "a.md")) is True  # noqa: SLF001

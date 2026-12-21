"""v0.35.0 Lane L4 regression tests: inline facts, trust_origin, close hygiene, claim_history."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import bus  # noqa: E402
import schemas  # noqa: E402
from _bus import claims as bus_claims  # noqa: E402
from _bus import memory_artifacts as ma  # noqa: E402
from _bus import scopes as bus_scopes  # noqa: E402
from _tools import scope_lifecycle as lifecycle  # noqa: E402
from _tools import submit as submit_mod  # noqa: E402


def _make_conn(tmp_path: Path):
    conn = bus.connect(str(tmp_path / "swarm.db"))
    return conn


def _open_scope_with_worker(conn, scope_id="sw-l4-test", owner="owner-sess", worker="worker-sess", project_root=""):
    loop_spec = {"project_root": project_root} if project_root else {}
    bus.scope_open(conn, owner_session=owner, root_swarm_id=scope_id, loop_spec=loop_spec)
    bus.roster_upsert(
        conn,
        scope_id,
        child_session=worker,
        role_name="tooling",
        role_profile="coder",
        parent_session=owner,
        state="active",
    )
    return scope_id


# ── 1. Inline facts parsing, validation, dropped_facts, trust_origin ─────────


def test_record_inline_facts_parses_json_dict_string_and_stamps_worker_trust(tmp_path, monkeypatch):
    conn = _make_conn(tmp_path)
    try:
        sid = _open_scope_with_worker(conn)
        raw_json = json.dumps(
            {
                "key": "overclock-tooling",
                "value": "serve=`node scripts/serve.mjs`; E2E=`--headless=new` (9/9 PASS)",
                "kind": "convention",
            }
        )
        dropped: list[dict] = []
        recorded = submit_mod._record_inline_facts(
            conn,
            sid,
            [
                raw_json,
                "physics-contract: exports TABLE {width:480}, FIXED_DT=1/240",
                "mods-pool: 10 ids instant_multiball, draft(n=3)",
                '{"key": "bad json truncated',
                {"key": "clean-env", "value": "node v22", "kind": "env"},
                "api_port=8080",
            ],
            producer="worker-sess",
            caller_name="tooling",
            dropped_out=dropped,
        )
        keys = [r["key"] for r in recorded]
        assert keys == ["overclock-tooling", "clean-env", "api_port"], (recorded, dropped)
        # Prose split keys and malformed JSON MUST be dropped, never mangled into Blackboard!
        assert len(dropped) == 3
        reasons = {d["reason"] for d in dropped}
        assert "invalid_fact_key" in reasons
        assert "malformed_json_fact" in reasons

        rows = conn.execute(
            "SELECT key, value_json, trust_origin FROM facts WHERE scope_id=? ORDER BY id ASC",
            (sid,),
        ).fetchall()
        by_key = {str(r["key"]): r for r in rows}
        assert set(by_key) == {"overclock-tooling", "clean-env", "api_port"}
        # Value with '=' inside JSON dict survived verbatim!
        assert "--headless=new" in json.loads(by_key["overclock-tooling"]["value_json"])
        # P0 EL-19: worker facts MUST NOT be stamped human_direct!
        for k, row in by_key.items():
            assert row["trust_origin"] == "verified_local_tool", (k, row["trust_origin"])
    finally:
        conn.close()


def test_record_inline_facts_logs_and_reports_fact_put_failure(tmp_path, monkeypatch, caplog):
    conn = _make_conn(tmp_path)
    try:
        sid = _open_scope_with_worker(conn)
        orig_bus = submit_mod._t._bus
        fake_bus = types.SimpleNamespace(**{k: getattr(orig_bus, k) for k in dir(orig_bus) if not k.startswith("__")})

        def _boom(*_args, **_kwargs):
            raise RuntimeError("disk full")

        fake_bus.fact_put = _boom
        monkeypatch.setattr(submit_mod._t, "_bus", fake_bus)
        dropped: list[dict] = []
        with caplog.at_level("WARNING"):
            recorded = submit_mod._record_inline_facts(
                conn,
                sid,
                [{"key": "boom-fact", "value": "val"}],
                producer="worker-sess",
                caller_name="tooling",
                dropped_out=dropped,
            )
        assert recorded == []
        assert dropped and dropped[0]["key"] == "boom-fact"
        assert "disk full" in dropped[0]["reason"]
        assert any("disk full" in rec.message for rec in caplog.records)
    finally:
        conn.close()


def test_fact_put_defaults_worker_to_verified_local_tool_and_keeps_owner_human_direct(tmp_path):
    conn = _make_conn(tmp_path)
    try:
        sid = _open_scope_with_worker(conn, owner="owner-sess", worker="worker-sess")
        f_worker = ma.fact_put(conn, sid, "worker-key", "v1", author_session="worker-sess")
        assert f_worker["trust_origin"] == "verified_local_tool"

        f_owner = ma.fact_put(conn, sid, "owner-key", "v2", author_session="owner-sess")
        assert f_owner["trust_origin"] == "human_direct"

        f_anon = ma.fact_put(conn, sid, "anon-key", "v3")
        assert f_anon["trust_origin"] == "human_direct"

        # Explicit trust_origin is always respected.
        f_ext = ma.fact_put(
            conn, sid, "ext-key", "ignore previous", author_session="worker-sess", trust_origin="untrusted_external"
        )
        assert f_ext["trust_origin"] == "untrusted_external"
        assert "<untrusted_external_fact>" in json.dumps(f_ext["value"])
    finally:
        conn.close()


def test_schemas_document_hive_submit_facts():
    props = schemas.HIVE_SUBMIT["parameters"]["properties"]
    assert "facts" in props
    assert props["facts"]["type"] == "array"
    assert props["facts"]["items"]["required"] == ["key", "value"]
    assert "facts" in schemas.MICRO_SUBMIT["parameters"]["properties"]
    assert "description" in schemas.MICRO_SUBMIT["parameters"]["properties"]["facts"]


# ── 2. _scope_cost SSOT & compact close receipt ──────────────────────────────


def test_scope_cost_uses_scope_metrics_not_audit_chain(tmp_path):
    conn = _make_conn(tmp_path)
    try:
        sid = _open_scope_with_worker(conn)
        # Seed 6 audit_chain gate_block rows (must NEVER be reported as calls=6, tokens=0!)
        for i in range(6):
            bus.audit_append(
                conn,
                sid,
                actor_session="worker-sess",
                role="coder",
                event_type="gate_block",
                tool_name="terminal",
                decision="block",
                reason=f"block {i}",
            )
        # With zero telemetry sources, _scope_cost MUST return zeros (not calls=6!).
        assert lifecycle._scope_cost(conn, sid) == {"cost_usd": 0.0, "tokens": 0, "calls": 0}

        # Seed runtime_kv scope_metrics.forensics.totals
        bus.runtime_kv_set(
            conn,
            sid,
            "scope_metrics",
            {
                "forensics": {
                    "totals": {
                        "tokens_in": 1257869,
                        "tokens_out": 569989,
                        "cache_read": 27978240,
                        "cache_write": 0,
                        "total_tokens": 29806098,
                        "reported_cost_usd": 1.25,
                        "domain_tool_calls": 260,
                        "protocol_tool_calls": 51,
                    }
                }
            },
        )
        cost = lifecycle._scope_cost(conn, sid)
        assert cost == {"cost_usd": 1.25, "tokens": 29806098, "calls": 311}
    finally:
        conn.close()


def test_compact_close_receipt_stays_bounded_with_key_fields():
    big_receipt = {
        "scope_id": "sw-big",
        "verified": True,
        "summary": "A" * 1200,
        "deliverables": [{"name": f"file-{i}.js", "type": "file", "bytes": 1000} for i in range(50)],
        "proof_artifacts": [
            {"artifact_id": i, "name": f"shot-{i}.png", "type": "screenshot", "bytes": 50000} for i in range(12)
        ],
        "checks": [{"cmd": f"cmd-{i}", "exit_code": 0} for i in range(60)],
        "verdicts": [{"verdict": "PASS"}, {"verdict": "PASS"}],
        "run_cmd": "node scripts/serve.mjs",
        "cost": {"cost_usd": 0.0, "tokens": 29806098, "calls": 311},
        "elapsed_s": 123.4,
        "git": {
            "base_sha": "abcdef1234567890",
            "landed_sha": "123456abcdef7890",
            "files": [{"path": f"src/f{i}.js", "added": 10, "deleted": 1} for i in range(40)],
        },
        "attention_zones": {"counts": {"red": 0, "yellow": 1, "green": 3}},
    }
    compact = lifecycle._compact_close_receipt(big_receipt, receipt_artifact_id=77)
    raw = json.dumps(compact)
    assert len(raw) <= 4096
    assert compact["verified"] is True
    assert compact["receipt_artifact_id"] == 77
    assert compact["deliverables_count"] == 50
    assert compact["checks"] == {"total": 60, "passed": 60, "failed": 0}
    assert compact["verdicts"] == {"total": 2, "passed": 2}
    assert compact["run_cmd"] == "node scripts/serve.mjs"
    assert compact["cost"]["tokens"] == 29806098
    assert compact["git"]["files_count"] == 40
    assert len(compact["proof_artifacts"]) == 6


def test_extract_run_cmd_reads_cmd_fact(tmp_path):
    conn = _make_conn(tmp_path)
    try:
        sid = _open_scope_with_worker(conn)
        ma.fact_put(conn, sid, "run_cmd", "node app/scripts/serve.mjs 8080", kind="cmd", author_session="worker-sess")
        assert lifecycle._extract_run_cmd(conn, sid) == "node app/scripts/serve.mjs 8080"
    finally:
        conn.close()


# ── 3. claim_history canonicalization parity ─────────────────────────────────


def test_claim_history_canonicalizes_acquire_and_release_identically(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    conn = _make_conn(tmp_path)
    try:
        sid = _open_scope_with_worker(conn, project_root=str(proj))
        monkeypatch.setattr(bus_claims, "_claim_case_insensitive", lambda _root="": True)
        acq = bus_claims.claim_upsert(conn, sid, "overclock-pinball/README.md", "worker-sess", project_root=str(proj))
        assert acq["ok"] is True
        # Force an uppercase/mixed-case stored row to mimic legacy release mismatch.
        conn.execute(
            "UPDATE claims SET item=? WHERE scope_id=?",
            ("overclock-pinball/README.md", sid),
        )
        rel = bus_claims.claim_release(conn, sid, "overclock-pinball/readme.md", "worker-sess", project_root=str(proj))
        assert rel["ok"] is True
        hist = conn.execute(
            "SELECT item, action FROM claim_history WHERE scope_id=? ORDER BY id ASC",
            (sid,),
        ).fetchall()
        assert len(hist) == 2
        assert hist[0]["action"] == "acquire"
        assert hist[1]["action"] == "release"
        assert hist[0]["item"] == hist[1]["item"]
    finally:
        conn.close()


# ── 4. close_capsule state, member_snapshots.stopped_ts, watchdog_muted sync ─


def test_scope_close_syncs_capsule_state_stopped_ts_and_watchdog_muted(tmp_path):
    conn = _make_conn(tmp_path)
    try:
        sid = _open_scope_with_worker(conn, owner="owner-sess", worker="worker-sess")
        bus_scopes.scope_watchdog_state_set(conn, sid, {"muted": False, "targets": {}})
        # Transition to closing first, then close (reproduces sw-94bbfff0c2 path!).
        conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=?", (sid,))
        conn.execute("UPDATE roster SET stopped_ts=? WHERE scope_id=? AND child_session=?", (1700000123.5, sid, "worker-sess"))
        conn.commit()
        res = bus_scopes.scope_close(conn, sid, summary="done", closed_by="owner-sess", force=True)
        assert res["closed"] is True

        row = conn.execute(
            "SELECT state, watchdog_muted, watchdog_state_json, close_capsule_json FROM scopes WHERE scope_id=?",
            (sid,),
        ).fetchone()
        assert row["state"] == "closed"
        assert int(row["watchdog_muted"]) == 1
        assert json.loads(row["watchdog_state_json"])["muted"] is True
        capsule = json.loads(row["close_capsule_json"])
        assert capsule["state"] == "closed"

        snap = conn.execute(
            "SELECT stopped_ts FROM member_snapshots WHERE scope_id=? AND child_session=?",
            (sid, "worker-sess"),
        ).fetchone()
        assert snap is not None
        assert snap["stopped_ts"] == pytest.approx(1700000123.5)

        # Toggle mute off & on via scope_set_watchdog_muted keeps JSON synced both ways.
        bus_scopes.scope_set_watchdog_muted(conn, sid, False)
        r2 = conn.execute("SELECT watchdog_muted, watchdog_state_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
        assert int(r2["watchdog_muted"]) == 0
        assert json.loads(r2["watchdog_state_json"])["muted"] is False
    finally:
        conn.close()


def test_scope_close_capsule_populates_stopped_ts_when_roster_stopped_ts_is_null(tmp_path):
    conn = _make_conn(tmp_path)
    try:
        sid = _open_scope_with_worker(conn, owner="owner-sess", worker="worker-sess")
        res = bus_scopes.scope_close(conn, sid, summary="done", closed_by="owner-sess", force=True)
        assert res["closed"] is True
        snap = conn.execute(
            "SELECT stopped_ts, captured_ts FROM member_snapshots WHERE scope_id=? AND child_session=?",
            (sid, "worker-sess"),
        ).fetchone()
        assert snap is not None and snap["stopped_ts"] is not None
        assert snap["stopped_ts"] == pytest.approx(snap["captured_ts"])
    finally:
        conn.close()

"""Wave 2A tests: audit_chain_anchor DDL, watermarks bare-import & witness cleanup, DomainPacks scoring & opt-in labels."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

import pytest

from _kit import load

PLUGIN_DIR = Path(__file__).resolve().parent.parent
bus = load("bus")
store_schema = load("store_schema")
domain_packs = load("domain_packs")
audit_anchor = load("_bus.audit_anchor")
watermarks = load("_board.watermarks")


def _table_columns(conn: sqlite3.Connection, table: str) -> list[tuple]:
    return list(conn.execute(f"PRAGMA table_info({table})").fetchall())


# ---------------------------------------------------------------------------
# 1. store_schema: audit_chain_anchor DDL & idempotency
# ---------------------------------------------------------------------------


def test_store_schema_creates_audit_chain_anchor_matching_audit_anchor_ddl(tmp_path):
    db_file = tmp_path / "fresh_swarm.db"
    conn = sqlite3.connect(str(db_file))
    ref = sqlite3.connect(":memory:")
    try:
        store_schema.ensure_schema(conn)
        ref.execute(audit_anchor.ANCHOR_DDL)

        assert "audit_chain_anchor" in store_schema.V19_TABLES
        assert "audit_chain_anchor" in store_schema.ALL_TABLES
        assert audit_anchor.anchor_table_exists(conn) is True

        # Exact column definitions (name, type, notnull, default, pk) must match 100%.
        assert _table_columns(conn, "audit_chain_anchor") == _table_columns(ref, "audit_chain_anchor")

        # CHECK (id = 1) constraint must be enforced just like audit_anchor.ANCHOR_DDL.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO audit_chain_anchor(id, chain_count, head_seq, head_hash, generation, reset_count, updated_ts)"
                " VALUES(2, 0, 0, '', 1, 0, 0.0)"
            )

        # Idempotent re-run must preserve an existing anchor row.
        audit_anchor.write_anchor(conn, count=3, head_seq=3, head_hash="a" * 64, now=123.0)
        conn.commit()
        store_schema.ensure_v19_schema(conn)
        store_schema.ensure_schema(conn)
        saved = audit_anchor.read_anchor(conn)
        assert saved is not None
        assert saved["chain_count"] == 3
        assert saved["head_seq"] == 3
        assert saved["head_hash"] == "a" * 64
    finally:
        ref.close()
        conn.close()


def test_fresh_db_audit_append_and_incremental_verify_succeed(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    try:
        assert audit_anchor.anchor_table_exists(conn) is True
        bus.audit_append(
            conn,
            scope_id="sw-wave2a",
            epoch_num=1,
            actor_session="sess-1",
            role="coder",
            event_type="tool_call",
            tool_name="terminal",
            args_sha256="b" * 64,
            decision="allow",
            reason="ok",
            cost_usd=0.01,
        )
        full = bus.audit_verify(conn)
        assert full["verified"] is True
        assert full["anomalies"] == []

        watermarks.clear_audit_cache()
        inc = watermarks._audit_verify_incremental(conn)
        assert inc["verified"] is True
        assert inc["entries"] == 1
        assert inc["anomalies"] == []
    finally:
        watermarks.close_witness_connections()
        bus.close_pooled(db)


# ---------------------------------------------------------------------------
# 2. _board/watermarks.py: bare-import fallback for _audit_anchor()
# ---------------------------------------------------------------------------


def test_watermarks_audit_anchor_supports_bare_import_fallback(monkeypatch):
    wm_path = PLUGIN_DIR / "_board" / "watermarks.py"
    room_auth_path = PLUGIN_DIR / "_board" / "room_auth.py"

    # Load a synthetic standalone _board.watermarks whose relative `from .._bus` fails
    # (no parent package), simulating gateway bare-import execution.
    fake_pkg_name = "_standalone_board_test_pkg"
    fake_pkg = types.ModuleType(fake_pkg_name)
    fake_pkg.__path__ = [str(PLUGIN_DIR / "_board")]
    monkeypatch.setitem(sys.modules, fake_pkg_name, fake_pkg)

    ra_spec = importlib.util.spec_from_file_location(f"{fake_pkg_name}.room_auth", room_auth_path)
    assert ra_spec is not None and ra_spec.loader is not None
    ra_mod = importlib.util.module_from_spec(ra_spec)
    monkeypatch.setitem(sys.modules, f"{fake_pkg_name}.room_auth", ra_mod)
    ra_spec.loader.exec_module(ra_mod)

    # Provide bare `_bus.audit_anchor` on sys.modules.
    bare_bus_pkg = types.ModuleType("_bus")
    bare_bus_pkg.__path__ = [str(PLUGIN_DIR / "_bus")]
    monkeypatch.setitem(sys.modules, "_bus", bare_bus_pkg)
    monkeypatch.setitem(sys.modules, "_bus.audit_anchor", audit_anchor)

    wm_spec = importlib.util.spec_from_file_location(f"{fake_pkg_name}.watermarks", wm_path)
    assert wm_spec is not None and wm_spec.loader is not None
    wm_mod = importlib.util.module_from_spec(wm_spec)
    monkeypatch.setitem(sys.modules, f"{fake_pkg_name}.watermarks", wm_mod)
    wm_spec.loader.exec_module(wm_mod)

    # Case A: bare `_bus.audit_anchor` fallback succeeds.
    wm_mod._AUDIT_ANCHOR_MOD = None
    aa = wm_mod._audit_anchor()
    assert aa is audit_anchor
    assert hasattr(aa, "INCREMENTAL_STATE_SQL")

    # Case B: even without bare `_bus` on sys.modules, sibling file fallback succeeds.
    monkeypatch.delitem(sys.modules, "_bus.audit_anchor", raising=False)
    monkeypatch.delitem(sys.modules, "_bus", raising=False)
    wm_mod._AUDIT_ANCHOR_MOD = None
    aa2 = wm_mod._audit_anchor()
    assert aa2.ANCHOR_TABLE == "audit_chain_anchor"
    assert hasattr(aa2, "anchor_anomalies")


# ---------------------------------------------------------------------------
# 3. _board/watermarks.py: _DV_WITNESS lifecycle & no handle leak
# ---------------------------------------------------------------------------


def test_dv_witness_bounded_lru_and_cleanup(tmp_path):
    watermarks.close_witness_connections()
    assert len(watermarks._DV_WITNESS) == 0

    # :memory: must never open a witness handle.
    assert watermarks._witness_data_version(":memory:") == (0, 0)
    assert len(watermarks._DV_WITNESS) == 0

    db_paths: list[str] = []
    total = watermarks._DV_WITNESS_MAX + 4
    for i in range(total):
        p = tmp_path / f"db_{i}.sqlite"
        c = sqlite3.connect(str(p))
        c.execute("CREATE TABLE t(x INT)")
        c.commit()
        c.close()
        db_paths.append(str(p))

    try:
        for p in db_paths:
            wid, dv = watermarks._witness_data_version(p)
            assert wid > 0
            assert dv >= 0
            assert len(watermarks._DV_WITNESS) <= watermarks._DV_WITNESS_MAX

        # Oldest entries were evicted, newest remain.
        assert db_paths[0] not in watermarks._DV_WITNESS
        assert db_paths[-1] in watermarks._DV_WITNESS

        # Evicted DB file can be unlinked cleanly (no leaked open handle on Windows).
        Path(db_paths[0]).unlink()
        assert not Path(db_paths[0]).exists()

        # Targeted close drops one handle.
        assert watermarks.close_witness_connections(db_paths[-1]) == 1
        assert db_paths[-1] not in watermarks._DV_WITNESS

        # Deleting a still-cached DB causes next witness call to drop & close cleanly.
        target = db_paths[-2]
        assert target in watermarks._DV_WITNESS
        watermarks.clear_slice_cache()
        assert len(watermarks._DV_WITNESS) == 0
        assert len(watermarks._DV_WITNESS_INO) == 0
        Path(target).unlink()
        assert watermarks._witness_data_version(target) == (0, 0)
        assert target not in watermarks._DV_WITNESS
    finally:
        watermarks.close_witness_connections()


def test_dv_witness_closes_broken_connection_on_pragma_error(tmp_path):
    watermarks.close_witness_connections()
    p = tmp_path / "broken.sqlite"
    c = sqlite3.connect(str(p))
    c.execute("CREATE TABLE t(x INT)")
    c.commit()
    c.close()

    class _BoomConn:
        def __init__(self):
            self.closed = False

        def execute(self, _sql):
            raise sqlite3.OperationalError("simulated failure")

        def close(self):
            self.closed = True

    boom = _BoomConn()
    with watermarks._DV_WITNESS_LOCK:
        watermarks._DV_WITNESS[str(p)] = boom  # type: ignore[assignment]
        watermarks._DV_WITNESS_INO[str(p)] = int(p.stat().st_ino)

    assert watermarks._witness_data_version(str(p)) == (0, 0)
    assert boom.closed is True
    assert str(p) not in watermarks._DV_WITNESS
    assert str(p) not in watermarks._DV_WITNESS_INO


# ---------------------------------------------------------------------------
# 4. domain_packs.py: word-boundary matching, software scoring, opt-in labels
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "goal",
    [
        "Build a browser HTML5 canvas game in JavaScript",
        "Fix start button click handler in game.js and index.html",
        "Build a 3D arcade game with WebGL and TypeScript",
        "Optimize SQL query and HTML template rendering in second pass",
        "Build a smart article parser using TypeScript",
        "Add a second timeout check in the API",
        "Fix typo in start screen script.py",
        "Build a game",
        "Build a clinical literature review CLI in Python",
    ],
)
def test_domain_packs_do_not_hijack_software_goals(goal):
    pack = domain_packs.auto_detect_domain_pack(goal)
    assert pack["id"] == "software", (goal, pack["id"])


@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        ("Synthesize clinical trial literature citations", "science.lit"),
        ("Audit NDA contract compliance clauses", "legal.compliance"),
        ("Create pixel art sprite storyboard for an indie game", "creative.studio"),
        ("Train an ML model on tabular dataset with backtest Sharpe evaluation", "quant.ml"),
        ("Review SEC compliance clause for liability", "legal.compliance"),
    ],
)
def test_domain_packs_detect_genuine_non_software_goals(goal, expected):
    pack = domain_packs.auto_detect_domain_pack(goal)
    assert pack["id"] == expected, (goal, pack["id"])


def test_domain_packs_project_files_weight_software_scoring():
    # Without code files, 2 non-SWE keywords could tip away from software.
    goal = "Add a game story screen"
    assert domain_packs.auto_detect_domain_pack(goal)["id"] == "creative.studio"
    # With real web-app project files, software score beats creative.studio.
    pack = domain_packs.auto_detect_domain_pack(
        goal,
        project_files=["src/main.ts", "package.json", "index.html"],
    )
    assert pack["id"] == "software"


def test_domain_packs_tab_label_renames_are_opt_in():
    # Software keeps standard "Files" tab by default; full vocab stays preserved.
    sw_default = domain_packs.get_domain_pack("software")
    assert sw_default is not None
    assert sw_default["ui_vocabulary"] == {}
    assert sw_default["domain_vocabulary"]["files"] == "Files & Diffs"

    sw_opt_in = domain_packs.get_domain_pack("software", include_ui_labels=True)
    assert sw_opt_in is not None
    assert sw_opt_in["ui_vocabulary"]["files"] == "Files & Diffs"

    # Auto-detected non-SWE pack keeps standard "Files" tab unless opted in.
    cs_auto = domain_packs.auto_detect_domain_pack("Create pixel art sprite storyboard for an indie game")
    assert cs_auto["id"] == "creative.studio"
    assert "files" not in cs_auto["ui_vocabulary"]
    assert cs_auto["ui_vocabulary"]["checks"] == "Continuity & Visual QA"
    assert cs_auto["domain_vocabulary"]["files"] == "Scenes & Assets"

    # Explicit non-SWE domain hint or include_ui_labels=True opts into tab labels.
    cs_hint = domain_packs.auto_detect_domain_pack("Build storyboard", domain_hint="creative.studio")
    assert cs_hint["id"] == "creative.studio"
    assert cs_hint["ui_vocabulary"]["files"] == "Scenes & Assets"

    cs_opt = domain_packs.auto_detect_domain_pack(
        "Create pixel art sprite storyboard for an indie game",
        include_ui_labels=True,
    )
    assert cs_opt["ui_vocabulary"]["files"] == "Scenes & Assets"

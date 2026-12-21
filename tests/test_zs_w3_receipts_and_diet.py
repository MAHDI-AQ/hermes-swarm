"""Operation Zero-Slop Wave ZS-W3 Lane W3-C tests: receipts, capabilities diet, and annotate echo.

Covers:
- [COPY-01] ``_runner/receipts.py`` canonical launch receipts & swarm notices
  (internal wakes preserve ``[System note: swarm ...]``; user-visible receipts strip clutter).
- [AUX-03] ``hive_scope(action='capabilities')`` returns ``< 8 KB`` compact catalog by default;
  ``detail=True`` / ``verbose=True`` returns full verbose metadata.
- [AUX-07] ``hive_artifact(action='annotate')`` returns compact ``{note_chars, preview, truncated}``
  echo while persisting the full 12 KB note body in SQLite.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
commands = load("commands")
init = load("__init__")
receipts = load("_runner.receipts")

_RAW_CLUTTER_RE = re.compile(r"\b(?:scope|msg_id|kind|final|rule)=", re.IGNORECASE)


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
    init._PLUGIN_CTX = None


# ── [COPY-01] receipts & swarm notices ───────────────────────────────────────


def test_format_launch_receipt_workflow_strips_clutter_and_renders_phases():
    out = receipts.format_launch_receipt(
        goal="scope=sw-99 kind=wake final=1 rule=r1 Ship dark mode toggle",
        profile="P5",
        seats=5,
        lanes=["coder-1", "ui-1"],
        planned_count=3,
        preflight={"has_git": True, "has_test_suite": True, "runners": ["pytest"]},
        judges=["verifier"],
        workflow="tdd",
        topology="pyramid",
        run_mode="room",
    )
    assert "hermes-swarm: swarm launch queued" in out
    assert "Ship dark mode toggle" in out
    assert "Workflow — tdd" in out
    assert "Team sized — P5 (5 seats) · 2 lane(s)" in out
    assert "Topology — pyramid (this run)" in out
    assert "Mode — interaction room (this run)" in out
    assert "3 task(s) queued" in out
    assert "@coder-1, @ui-1 with @verifier judging" in out
    assert not _RAW_CLUTTER_RE.search(out), out
    assert "[System note:" not in out


def test_format_launch_receipt_primary_handoff_and_commands_delegation():
    primary_out = receipts.format_launch_receipt(
        goal="Refactor parser error handling",
        workspace_line="greenfield (isolated Topic Space)",
        primary_handoff=True,
    )
    assert primary_out.splitlines() == [
        "hermes-swarm: swarm launch queued",
        "  ✓ Goal — Refactor parser error handling",
        "  ✓ Workspace — greenfield (isolated Topic Space)",
        "  ● Handed to Primary — launching team now",
    ]
    assert not _RAW_CLUTTER_RE.search(primary_out), primary_out

    cmd_out = commands._launch_progress_lines(
        goal="Add billing webhook scope=sw-1 final=1",
        bits={"profile": "P3", "seats": 3},
        lanes=["api"],
        plan={"created_step_ids": [101, 102]},
        preflight={"has_git": True, "runners": ["pytest"]},
        judges=["verifier"],
        workflow="bugfix",
        topology="flat",
        run_mode="pyramid",
    )
    assert "Workflow — bugfix" in cmd_out
    assert "Add billing webhook" in cmd_out
    assert "2 task(s) queued" in cmd_out
    assert not _RAW_CLUTTER_RE.search(cmd_out), cmd_out


def test_format_swarm_notice_internal_vs_user_visible():
    internal = receipts.format_swarm_notice(
        "Team finished checks.",
        scope_id="sw-copy01",
        msg_id=42,
        step_id=7,
        kind="status",
        final=True,
        rule="done_gate",
        internal_header=True,
    )
    assert internal.startswith("[System note: swarm scope=sw-copy01 msg_id=42 step=7 final=1 kind=status rule=done_gate]\n")
    assert internal.endswith("Team finished checks.")
    assert init._parse_swarm_notice(internal) == ("sw-copy01", 42, 7, True)
    assert init._parse_swarm_notice_details(internal) == ("sw-copy01", 42, 7, True, True)

    # User-visible variant strips every legacy header form and raw key=value clutter.
    for sample in (
        internal,
        "<!-- swarm scope=sw-copy01 msg_id=7 step=2 -->\nkind=info Build passed.",
        "[swarm-notice scope=sw-copy01 msg_id=9 final=1 rule=r2] All checks green.",
    ):
        visible = receipts.format_swarm_notice(sample, internal_header=False)
        assert "[System note:" not in visible
        assert "<!--" not in visible
        assert "[swarm-notice" not in visible
        assert not _RAW_CLUTTER_RE.search(visible), visible
        assert visible


# ── [AUX-03] capabilities compact catalog (< 8 KB default, detail=True full) ─


def test_capabilities_default_under_8kb_and_detail_preserves_full_catalog(env):
    raw_default = tools.hive_scope({"action": "capabilities"})
    default_bytes = len(raw_default.encode("utf-8"))
    assert default_bytes < 8192, f"default capabilities exceeded 8 KB: {default_bytes} B"

    compact = json.loads(raw_default)
    assert compact["ok"] is True and compact["action"] == "capabilities"
    assert compact["detail"] is False
    assert compact["truncated"] is True
    assert compact["count"] >= 1
    assert compact["total_count"] > compact["count"]
    assert len(compact["intents"]) == 6
    assert len(compact["intent_ids"]) == 6
    assert sum(compact["intent_counts"].values()) == compact["total_count"]
    assert "interaction_mode_contract" not in compact
    assert "proactive_suggestions_contract" not in compact
    expected_keys = {"id", "title", "intent", "enabled", "summary"}
    assert all(set(item.keys()) == expected_keys for item in compact["features"])

    # String "false" must stay compact (not truthy).
    raw_false = tools.hive_scope({"action": "capabilities", "detail": "false"})
    assert len(raw_false.encode("utf-8")) < 8192
    assert json.loads(raw_false)["detail"] is False

    # detail=True returns the full verbose catalog without dropping entries or contracts.
    raw_full = tools.hive_scope({"action": "capabilities", "detail": True})
    full_bytes = len(raw_full.encode("utf-8"))
    full = json.loads(raw_full)
    assert full["ok"] is True and full["detail"] is True
    assert full_bytes > 30_000, f"expected full catalog > 30 KB, got {full_bytes} B"
    assert full["count"] == compact["total_count"]
    assert "interaction_mode_contract" in full
    assert "proactive_suggestions_contract" in full
    assert "keywords" in full["features"][0]
    assert "invocation" in full["features"][0]

    # Filtered lookup stays under 8 KB and retains interaction_mode_contract.
    raw_filt = tools.hive_scope(
        {"action": "capabilities", "intent": "DevOps & Incidents", "query": "incident response"}
    )
    assert len(raw_filt.encode("utf-8")) < 8192
    filt = json.loads(raw_filt)
    assert filt["ok"] is True and filt["count"] >= 1
    assert filt["interaction_mode_contract"]["subagents_may_message_human"] is False

    # Zero-match miss remains compact.
    raw_miss = tools.hive_scope({"action": "capabilities", "query": "zzqxyznonexistent"})
    assert len(raw_miss) <= 450


# ── [AUX-07] hive_artifact(action='annotate') compact echo ───────────────────


def test_artifact_annotate_compact_echo_preserves_full_db_body(env):
    sid = "sw-w3c-ann"
    pri = "prim_w3c"
    conn = env["conn"]
    bus.scope_open(conn, root_swarm_id=sid, owner_session=pri, tier="B", vision_anchor="Annotate diet", scope_id=sid)
    conn.commit()

    pub = json.loads(
        tools.hive_artifact(
            {"action": "publish", "scope_id": sid, "name": "report.md", "content": "line 1\nline 2\nline 3\n"},
            session_id=pri,
        )
    )
    assert pub["ok"] is True
    art_id = pub["artifact_id"]

    long_note = ("Finding detail: " + ("x" * 104)) * 100  # 12,000 chars
    assert len(long_note) == 12_000
    raw_ann = tools.hive_artifact(
        {
            "action": "annotate",
            "scope_id": sid,
            "artifact_id": art_id,
            "severity": "blocker",
            "anchor": "L1-L2",
            "body": long_note,
        },
        session_id=pri,
    )
    assert len(raw_ann.encode("utf-8")) < 1024, f"annotate echo too large: {len(raw_ann)} B"

    ann = json.loads(raw_ann)
    assert ann["ok"] is True
    assert "body" not in ann
    assert ann["artifact_id"] == art_id
    assert ann["annotation_id"] > 0
    assert ann["severity"] == "blocker"
    assert ann["anchor"] == {"line_range": [1, 2]}
    assert ann["note_chars"] == 12_000
    assert ann["truncated"] is True
    assert ann["preview"] == long_note[:240] + "…"

    # Short annotation is not truncated and still omits raw verbatim body field.
    short_note = "Looks crisp."
    ann_short = json.loads(
        tools.hive_artifact(
            {"action": "annotate", "scope_id": sid, "artifact_id": art_id, "severity": "nit", "body": short_note},
            session_id=pri,
        )
    )
    assert ann_short["ok"] is True and "body" not in ann_short
    assert ann_short["note_chars"] == len(short_note)
    assert ann_short["preview"] == short_note
    assert ann_short["truncated"] is False

    # Full 12,000-char body is still stored intact in SQLite (and framed on fetch per EL-19).
    rows = conn.execute(
        "SELECT body FROM artifact_annotations WHERE artifact_id = ? ORDER BY id ASC",
        (art_id,),
    ).fetchall()
    db_bodies = [str(r["body"] or "") for r in rows]
    assert long_note in db_bodies
    assert short_note in db_bodies
    fetched = json.loads(tools.hive_artifact({"action": "fetch", "scope_id": sid, "artifact_id": art_id}, session_id=pri))
    assert fetched["ok"] is True
    bodies = [str(item.get("body") or "") for item in fetched["annotations"]]
    assert any(long_note in b for b in bodies)
    assert any(short_note in b for b in bodies)

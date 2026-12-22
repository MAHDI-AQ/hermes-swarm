"""Wave 28.20 — Zero-Fatigue Human Review UX, Interactive Diff Workbench & Visual Outbox.

Hermetic tests: throwaway ``HERMES_HOME`` / SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| Anti-gold-plating gate parks out-of-scope files + prose bloat into ``parked_followups[]`` | ``test_anti_gold_plating_gate_parks_out_of_scope_and_prose_bloat`` |
| 🔴/🟡/🟢 Attention-Zone receipt (Red first, Yellow why tour, Green collapsed boilerplate) | ``test_attention_zone_receipt_zones_and_momentum_chips`` |
| Completion receipt + scope_lifecycle grouping carries zones and parked follow-ups | ``test_completion_receipt_carries_attention_zones_and_parked_followups`` |
| Inline diff comments route to @coder as ``[Request Changes (N comments)]`` + retry-safe | ``test_inline_diff_comments_route_to_coder_and_retry_is_safe`` |
| ``POST /artifact/inline-edit`` owner-authenticated quick-edit lands artifact + file, conflict 409 | ``test_artifact_inline_edit_owner_auth_landing_and_conflict`` |
| Visual Outbox cards (IaC file + MCP/API DB) batch approve + override + compensating descriptors | ``test_outbox_cards_batch_approve_and_override`` |
| ``/swarm undo --external`` compensating undo is idempotent and CLI flag is detected | ``test_external_undo_compensates_and_is_idempotent`` |
| Desktop sources/bundle wire prose diff, attention zones, outbox tray | ``test_desktop_sources_wire_review_ux_and_outbox`` |
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
lifecycle = load("_tools.scope_lifecycle")
verification = load("_bus.verification")
governance = load("_bus.governance")
routes = load("dashboard.routes_write")
plugin_api = load("dashboard.plugin_api")

PLUGIN_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_DIR


class _FakeState:
    def __init__(self, session_id: str = ""):
        if session_id:
            self.session_id = session_id


class _FakeRequest:
    def __init__(self, *, session_id: str = "", body: dict | None = None, headers: dict | None = None):
        self.headers = dict(headers or {})
        self.state = _FakeState(session_id)
        self.query_params: dict[str, str] = {}
        self._body = dict(body or {})
        self.status_code = 200

    async def json(self):
        return self._body


class _FakeResponse:
    def __init__(self):
        self.status_code = 200
        self.headers: dict[str, str] = {}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    conn = bus.connect(db)
    yield {"db": db, "conn": conn, "tmp": tmp_path}
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def _seed_room(env, root: str = "sw_root_2820", *, allowed_paths=None, project: Path | None = None):
    conn = env["conn"]
    proj = project or (env["tmp"] / "project")
    proj.mkdir(parents=True, exist_ok=True)
    loop_spec = {"project_root": str(proj), "cwd": str(proj)}
    if allowed_paths:
        loop_spec["allowed_paths"] = list(allowed_paths)
    bus.scope_open(
        conn,
        root_swarm_id=root,
        owner_session="owner_1",
        tier="B",
        vision_anchor={"goal": "Ship review UX", "constraints": "stay in scope"},
        scope_id=root,
        loop_spec=loop_spec,
    )
    return root, proj


# ── Anti-Gold-Plating + Attention Zones ─────────────────────────────────────


def test_anti_gold_plating_gate_parks_out_of_scope_and_prose_bloat(env):
    conn = env["conn"]
    root, proj = _seed_room(env, allowed_paths=["src/auth/**", "docs/**"])
    gate = verification.anti_gold_plating_gate(
        conn,
        root,
        changed_files=[
            {"path": "src/auth/login.py", "added": 24, "deleted": 3},
            {"path": "src/marketing/landing.py", "added": 90, "deleted": 0},
            {"path": "docs/guide.md", "added": 420, "deleted": 0},
        ],
        project_root=str(proj),
    )
    assert gate["ok"] is True
    assert gate["within_scope"] is False
    assert "src/marketing/landing.py" in gate["out_of_scope_files"]
    assert "src/marketing/landing.py" not in gate["in_scope_files"]
    assert "src/auth/login.py" in gate["in_scope_files"]
    parked = {p["path"]: p for p in gate["parked_followups"]}
    assert parked["src/marketing/landing.py"]["kind"] == "out_of_scope_file"
    assert parked["docs/guide.md"]["kind"] == "prose_bloat"
    assert "420" in parked["docs/guide.md"]["reason"]
    # An exactly-requested prose file is not bloat.
    clean = verification.anti_gold_plating_gate(
        conn,
        root,
        changed_files=[{"path": "docs/guide.md", "added": 420, "deleted": 0}],
        requested_paths=["docs/guide.md"],
    )
    assert clean["parked_followups"] == [] and clean["within_scope"] is True
    # Aliases stay callable for dispatchers.
    assert verification.check_gold_plating(conn, root, changed_files=[]).get("ok") is True


def test_attention_zone_receipt_zones_and_momentum_chips():
    receipt = {
        "goal": "Rotate tokens",
        "summary": "Auth token rotation [Estimate / Assumption] latency assumed 120ms",
        "git": {
            "files": [
                {"path": "src/auth/login.py", "added": 30, "deleted": 4},
                {"path": "src/pricing/ledger.py", "added": 12, "deleted": 0},
                {"path": "src/ui/button.py", "added": 8, "deleted": 0},
                {"path": "src/old_panel.py", "added": 0, "deleted": 40},
            ]
        },
        "steps": [
            {"name": "rotate-tokens", "status": "done", "role_profile": "coder"},
            {"name": "billing-check", "status": "failed", "reason": "invoice math mismatch"},
        ],
        "checks": [
            {"name": "pytest", "ok": True, "command": "pytest -q"},
            {"name": "lint", "ok": False, "command": "ruff check"},
        ],
        "verdicts": [
            {"verdict": "pass", "judge": "judge_1"},
            {"verdict": "reject", "judge": "judge_2", "reason": "legal clause missing"},
        ],
        "parked_followups": [
            {"path": "src/marketing/landing.py", "kind": "out_of_scope_file", "reason": "unrequested bloat"}
        ],
    }
    zones = verification.attention_zone_receipt(receipt, scope_id="sw_root", verified=False)
    assert zones["ok"] is True
    assert zones["order"] == ["red", "yellow", "green"]
    assert zones["show_first"] == "red"
    red = zones["red"]
    assert zones["zones"]["red"]["emoji"] == "🔴"
    # Red first: auth/money/legal/deletion/estimate markers are all in Red, never buried.
    red_text = " ".join(f"{it.get('title')} {it.get('detail')} {it.get('path', '')}" for it in red).lower()
    for needle in ("auth/login.py", "ledger.py", "old_panel.py", "legal", "estimate", "parked"):
        assert needle in red_text, (needle, red_text)
    # Yellow items carry a 1-sentence Why tour.
    assert zones["yellow"], zones["counts"]
    for it in zones["yellow"]:
        assert isinstance(it["why"], str) and len(it["why"]) > 8
    # Green holds verified/passed boilerplate and is auto-collapsed.
    green = zones["green"]
    assert green and all(it["collapsed"] is True and it["verified"] is True for it in green)
    assert any(it["kind"] == "check" for it in green)
    assert zones["counts"]["red"] == len(zones["red"])
    assert zones["momentum_chips"]
    assert any(c["action"] == "approve_all" for c in zones["momentum_chips"])


def test_completion_receipt_carries_attention_zones_and_parked_followups(env):
    conn = env["conn"]
    root, proj = _seed_room(env, allowed_paths=["src/app/**"])
    bus.roster_upsert(conn, root, "coder_1", role_name="coder", role_profile="coder", parent_session="owner_1")
    bus.step_create(
        conn,
        root,
        name="edit-app",
        role_profile="coder",
        work_packet={"allowed_paths": ["src/app/**"], "project_root": str(proj)},
    )
    receipt = lifecycle.build_completion_receipt(conn, root, project_root=str(proj))
    assert "parked_followups" in receipt
    assert "attention_zones" in receipt
    zones = receipt["attention_zones"]
    assert zones["order"] == ["red", "yellow", "green"]
    assert "zones" in zones and "momentum_chips" in zones
    assert isinstance(lifecycle.group_receipt_attention_zones(receipt, scope_id=root)["counts"], dict)


# ── Inline diff comments + POST /artifact/inline-edit ───────────────────────


def test_inline_diff_comments_route_to_coder_and_retry_is_safe(env):
    conn = env["conn"]
    root, proj = _seed_room(env, allowed_paths=["src/**"])
    bus.roster_upsert(conn, root, "coder_1", role_name="coder", role_profile="coder", parent_session="owner_1")
    art = bus.artifact_add(
        conn,
        root,
        "coder_1",
        "src/auth/login.py",
        type_value="diff",
        body="--- a/src/auth/login.py\n+++ b/src/auth/login.py\n@@ -1 +1 @@\n-return False\n+return True\n",
        meta={},
    )
    request = _FakeRequest(session_id="owner_1")
    payload = {
        "viewer": "owner_1",
        "swarm": root,
        "action": "request_changes",
        "artifact_id": int(art["id"]),
        "request_id": "rev-1",
        "comments": [
            {"path": "src/auth/login.py", "line": 4, "side": "new", "severity": "blocker", "body": "Keep the audit log call."},
            {"path": "src/auth/login.py", "line": 2, "side": "old", "body": "Rename this helper."},
        ],
    }
    first = routes.say(payload, request=request)
    assert first["ok"] is True, first
    assert first["label"] == "[Request Changes (2 comments)]"
    assert first["comments"] == 2
    assert first["annotation_count"] == 2
    assert first["to_session"] == "coder_1"
    assert "[Request Changes (2 comments)]" in first["body"]
    msg = conn.execute(
        "SELECT kind, body, to_session FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT 1", (root,)
    ).fetchone()
    assert msg is not None and "[Request Changes (2 comments)]" in (msg["body"] or "")
    msg_count = int(conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (root,)).fetchone()[0])
    # Retry with the same request_id replays the result instead of double-posting.
    retry = routes.say(payload, request=request)
    assert retry["ok"] is True and retry.get("replayed") is True
    assert int(conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (root,)).fetchone()[0]) == msg_count
    # A worker session cannot post review comments.
    denied = routes.say(
        {**payload, "viewer": "coder_1", "request_id": "rev-2"},
        request=_FakeRequest(session_id="coder_1"),
    )
    assert denied["ok"] is False and "primary owner" in (denied.get("error") or "")


def test_artifact_inline_edit_owner_auth_landing_and_conflict(env):
    conn = env["conn"]
    root, proj = _seed_room(env, allowed_paths=["src/**"])
    bus.roster_upsert(conn, root, "coder_1", role_name="coder", role_profile="coder", parent_session="owner_1")
    src = proj / "src" / "calc.py"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    art = bus.artifact_add(
        conn,
        root,
        "coder_1",
        "diff/calc.py.diff",
        type_value="diff",
        body="def add(a, b):\n    return a - b\n",
        meta={},
    )
    body = {
        "viewer": "owner_1",
        "swarm": root,
        "artifact_id": int(art["id"]),
        "path": "src/calc.py",
        "line": 2,
        "old_text": "    return a - b",
        "new_text": "    return a + b",
    }
    resp = _FakeResponse()
    out = asyncio.run(routes.artifact_inline_edit(_FakeRequest(session_id="owner_1", body=body), resp))
    assert out["ok"] is True, out
    assert out["applied"] == 1 and out["landed"] is True
    assert out["file_written"] is True and out["artifact_updated"] is True
    assert "return a + b" in src.read_text(encoding="utf-8")
    new_art = conn.execute("SELECT body, meta_json FROM artifacts WHERE id=?", (int(out["artifact_id"]),)).fetchone()
    assert new_art is not None and "return a + b" in (new_art["body"] or "")
    assert json.loads(new_art["meta_json"]).get("inline_edit") is True

    # Stale/conflicting old_text refuses with 409 edit_conflict and leaves the file untouched.
    conflict = asyncio.run(
        routes.artifact_inline_edit(
            _FakeRequest(
                session_id="owner_1",
                body={**body, "old_text": "    return a - b", "new_text": "    return 0"},
            ),
            _FakeResponse(),
        )
    )
    assert conflict["ok"] is False and conflict["error_code"] == "edit_conflict"
    assert conflict["http_status"] == 409
    assert "return a + b" in src.read_text(encoding="utf-8")

    # A non-owner / unauthenticated request is refused.
    denied = asyncio.run(
        routes.artifact_inline_edit(
            _FakeRequest(session_id="coder_1", body={**body, "viewer": "coder_1", "line": 2, "new_text": "    return 99"}),
            _FakeResponse(),
        )
    )
    assert denied["ok"] is False
    forged = asyncio.run(routes.artifact_inline_edit(_FakeRequest(body=body), _FakeResponse()))
    assert forged["ok"] is False
    assert hasattr(routes, "artifact_inline_edit")
    assert plugin_api._routes_write.artifact_inline_edit is routes.artifact_inline_edit


# ── Visual Outbox + compensating external undo ──────────────────────────────


def test_outbox_cards_batch_approve_and_override(env):
    conn = env["conn"]
    root, proj = _seed_room(env, allowed_paths=["infra/**"])
    outbox = proj / ".swarm" / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    iac_card = {
        "id": "iac-apply-abc",
        "kind": "iac_action",
        "type": "iac",
        "tier": 3,
        "requires_approval": True,
        "status": "pending",
        "created_ts": 1700000000.0,
        "command": "terraform apply -auto-approve",
        "tool": "terraform",
        "verb": "apply",
        "plan_summary": "Plan: 1 to add, 0 to change, 0 to destroy.",
        "plan_diff": "--- a/infra/main.tf\n+++ b/infra/main.tf\n@@ -1 +1 @@\n+resource aws_s3_bucket logs {}\n",
        "reason": "staged terraform apply",
    }
    (outbox / "iac-pending.json").write_text(json.dumps(iac_card), encoding="utf-8")
    api_stage = governance.outbox_stage(
        conn,
        root,
        project_root=str(proj),
        kind="api",
        tool_name="stripe.refund",
        args={"method": "POST", "url": "https://api.example/v1/refunds", "amount_cents": 500},
        command="stripe POST /v1/refunds",
        reason="refund duplicate invoice",
        actor_session="coder_1",
    )
    assert api_stage["ok"] is True
    mcp_stage = governance.outbox_stage(
        conn,
        root,
        project_root=str(proj),
        kind="mcp",
        tool_name="mcp__github__create_issue",
        args={"title": "Fix login", "repo": "acme/app"},
        command="mcp github create_issue",
        reason="open tracking issue",
        actor_session="coder_1",
    )
    assert mcp_stage["ok"] is True

    cards = governance.outbox_cards(conn, root, project_root=str(proj))
    assert len(cards) == 3, [c.get("card_id") for c in cards]
    by_kind = {c["kind"]: c for c in cards}
    assert set(by_kind) == {"iac", "api", "mcp"}
    assert by_kind["iac"]["plan_diff"] and by_kind["iac"]["editable"] is True
    assert by_kind["iac"]["source"] == "outbox_file"
    assert all(c["dry_run"] is True and c["requires_approval"] is True for c in cards)
    assert all(isinstance(c["compensation"], dict) for c in cards)

    api_id = str(by_kind["api"]["approval_id"])
    result = governance.outbox_batch_approve(
        conn,
        root,
        None,
        project_root=str(proj),
        actor_session="owner_1",
        execute=True,
        overrides={api_id: {"command": "stripe POST /v1/refunds (edited dry-run)"}},
    )
    assert result["ok"] is True
    assert result["count"] == 3
    assert result["executed_count"] == 0
    assert result["dry_run"] is True
    assert result["execution_mode"] == "dry_run"
    assert len(result["compensation_descriptors"]) == 3
    comp_kinds = {c["kind"] for c in result["compensation_descriptors"]}
    assert comp_kinds == {"iac", "api", "mcp"}
    api_comp = next(c for c in result["compensation_descriptors"] if c["kind"] == "api")
    assert api_comp["method"] == "DELETE"
    assert api_comp["action"] in ("delete_created_resource", "restore_previous_state")
    iac_comp = next(c for c in result["compensation_descriptors"] if c["kind"] == "iac")
    assert "destroy" in iac_comp["command"]
    mcp_comp = next(c for c in result["compensation_descriptors"] if c["kind"] == "mcp")
    assert mcp_comp["action"] == "invoke_inverse"

    # Edited command persisted on the DB card; file card marked approved_dry_run (no executor supplied).
    row = conn.execute("SELECT status, args_json FROM pending_external_actions WHERE id=?", (int(api_id),)).fetchone()
    assert row["status"] == "approved"
    assert "edited dry-run" in row["args_json"]
    stored_iac = json.loads((outbox / "iac-pending.json").read_text(encoding="utf-8"))
    assert stored_iac["status"] == "approved_dry_run"

    # Second batch approve of the same cards is a no-op (approvals are terminal).
    again = governance.outbox_batch_approve(conn, root, None, project_root=str(proj), actor_session="owner_1")
    assert again["count"] == 0 and again["skipped"] == []


def test_external_undo_compensates_and_is_idempotent(env):
    conn = env["conn"]
    root, proj = _seed_room(env, allowed_paths=["infra/**"])
    staged_cards = [
        ("api", "stripe.refund", {"method": "POST", "url": "https://api.example/v1/refunds/1"}),
        ("mcp", "mcp__slack__post_message", {"channel": "ops", "text": "deploy done"}),
    ]
    for kind, tool, args in staged_cards:
        staged = governance.outbox_stage(
            conn, root, project_root=str(proj), kind=kind, tool_name=tool, args=args,
            command=f"{tool} run", reason="external mutation", actor_session="coder_1",
        )
        assert staged["ok"]
    approve = governance.outbox_batch_approve(conn, root, None, project_root=str(proj), actor_session="owner_1", execute=True)
    assert approve["count"] == 2

    # Dry-run records descriptors without mutating their status.
    dry = lifecycle.undo_scopes(conn, scope_id=root, external=True, dry_run=True)
    assert dry["ok"] is True and dry["external"] is True and dry.get("noop") is not True
    assert dry["compensated_count"] == 2
    assert all(d["compensated"] is False for d in dry["descriptors"])
    assert governance.outbox_compensations(conn, root, pending_only=True)

    # `/swarm undo --external`: the command layer parses --external into `rest` but forwards
    # only the legacy kwargs; undo_scopes detects the caller's flag and compensates.
    def _cli_call_like_undo_text():
        rest = "--external"
        return lifecycle.undo_scopes(conn, scope_id=root)

    undone = _cli_call_like_undo_text()
    assert undone["ok"] is True and undone["external"] is True
    assert undone["method"] == "compensating_external"
    assert undone["compensated_count"] == 2
    assert undone["scopes"][0]["reverted_count"] == 2
    descriptor_ids = {d["descriptor_id"] for d in undone["descriptors"]}
    assert len(descriptor_ids) == 2
    assert governance.outbox_compensations(conn, root, pending_only=True) == []
    receipt_row = conn.execute(
        "SELECT name, body FROM artifacts WHERE scope_id=? AND name='external-undo-receipt.json' ORDER BY id DESC LIMIT 1",
        (root,),
    ).fetchone()
    assert receipt_row is not None
    assert json.loads(receipt_row["body"])["external"] is True

    # Idempotent: a second undo is a typed no-op.
    again = lifecycle.undo_scopes(conn, scope_id=root, external=True)
    assert again["ok"] is True and again["noop"] is True and again["compensated_count"] == 0


def test_outbox_routes_actions_use_owner_auth(env):
    conn = env["conn"]
    root, proj = _seed_room(env, allowed_paths=["infra/**"])
    staged = governance.outbox_stage(
        conn, root, project_root=str(proj), kind="api", tool_name="api.deploy",
        args={"method": "POST", "url": "https://api.example/deploy"}, command="api deploy", actor_session="coder_1",
    )
    assert staged["ok"]
    request = _FakeRequest(session_id="owner_1")
    listed = routes.say({"viewer": "owner_1", "swarm": root, "action": "outbox_list"}, request=request)
    assert listed["ok"] is True and listed["count"] == 1
    assert listed["cards"][0]["editable"] is True
    approved = routes.say(
        {"viewer": "owner_1", "swarm": root, "action": "outbox_batch_approve", "all": True, "execute": True},
        request=request,
    )
    assert approved["ok"] is True and approved["count"] == 1
    assert approved["compensation_descriptors"]
    undone = routes.say(
        {"viewer": "owner_1", "swarm": root, "action": "undo_scope", "external": True},
        request=request,
    )
    assert undone["ok"] is True and undone["compensated_count"] == 1
    denied = routes.say(
        {"viewer": "coder_1", "swarm": root, "action": "outbox_list"},
        request=_FakeRequest(session_id="coder_1"),
    )
    assert denied["ok"] is False


# ── Desktop source/bundle contract ──────────────────────────────────────────


def test_desktop_sources_wire_review_ux_and_outbox():
    md = (PLUGIN_DIR / "desktop-src" / "src" / "04-markdown.js").read_text(encoding="utf-8")
    rev = (PLUGIN_DIR / "desktop-src" / "src" / "07f-reversibility.js").read_text(encoding="utf-8")
    panel = (PLUGIN_DIR / "desktop-src" / "src" / "11-panel.js").read_text(encoding="utf-8")
    outbox = (PLUGIN_DIR / "desktop-src" / "src" / "07g-outbox.js").read_text(encoding="utf-8")
    i18n = (PLUGIN_DIR / "desktop-src" / "src" / "13-i18n.js").read_text(encoding="utf-8")
    bundle = (PLUGIN_DIR / "desktop" / "plugin.js").read_text(encoding="utf-8")

    # 04-markdown: prose diff toggle + line comments + quick edit + retry.
    assert "data-hsw-diff-prose-toggle" in md and "hsw-prose-diff" in md
    assert "data-hsw-comment-input" in md and "data-hsw-quick-edit-apply" in md
    assert "[Request Changes (" in md and "/artifact/inline-edit" in md
    assert "data-hsw-request-changes-retry" in md and "action: 'request_changes'" in md
    # 07f: Red/Yellow/Green attention zones + external undo.
    assert "AttentionZoneReceipt" in rev and "🔴" in rev and "🟡" in rev and "🟢" in rev
    assert "data-attention-zone" in rev and "data-parked-followups" in rev and "data-momentum-chips" in rev
    assert "UndoExternalButton" in rev and "external: true" in rev and "/swarm undo --external" in rev
    # 07c-overview-panels: OutboxTray mounted inside Overview (calm tabs); 07g-outbox: visual tray with GET /outbox + batch approve + undo (copy in 13-i18n).
    overview_panels = (PLUGIN_DIR / "desktop-src" / "src" / "07c-overview-panels.js").read_text(encoding="utf-8")
    assert "OutboxTray" in overview_panels and "hsw-outbox" in outbox
    assert "hsw-outbox" in outbox and "Approve & Execute All" in i18n
    assert "outbox_batch_approve" in outbox and "/outbox" in outbox and "outbox_list" in outbox
    assert "data-outbox-action\": 'approve-execute-all'" in outbox or "approve-execute-all" in outbox
    assert "undo_scope" in outbox and "external: true" in outbox and "/swarm undo --external" in outbox
    # Rebuilt bundle contains the modules (and passes node --check in the desktop check step).
    assert "hsw-outbox" in bundle and "hsw-attn-zones" in bundle and "hsw-prose-diff" in bundle
    assert "OutboxTray" in bundle and "AttentionZoneReceipt" in bundle

"""Row 41 — Wave 28.20 zero-fatigue Review UX, inline diff workbench and Visual Outbox.

All assertions run against the live room database and project tree:

* the anti-gold-plating gate parks out-of-scope files and unrequested prose bloat into
  ``parked_followups[]`` while keeping requested edits in scope;
* the 🔴/🟡/🟢 Attention-Zone receipt shows Red first (auth/money/legal/deletions/estimates/
  parked work), gives Yellow items a one-sentence reason and collapses verified Green
  boilerplate, and the completion receipt carries zones + parked follow-ups;
* review comments route to ``@coder`` as ``[Request Changes (N comments)]`` and a retried
  request_id replays instead of double-posting, while workers are refused;
* ``POST /artifact/inline-edit`` is owner-authenticated, lands the artifact + file, and a
  stale edit refuses with 409 ``edit_conflict`` without touching the file;
* the Visual Outbox lists IaC/API/MCP cards, batch-approves with overrides and compensation
  descriptors, and ``/swarm undo --external`` compensates idempotently with a receipt.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, Scenario, as_json

governance = load("_bus.governance")
lifecycle = load("_tools.scope_lifecycle")
verification = load("_bus.verification")
routes = load("dashboard.routes_write")
plugin_api = load("dashboard.plugin_api")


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


def _settle(room, case: Case) -> None:
    with room.conn:
        for step in room.step_rows():
            role = str(step.get("role_profile") or "").lower()
            if role in ("coordinator", "verifier"):
                continue
            if str(step.get("status") or "") != "done":
                room.conn.execute(
                    "UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?",
                    (room.scope_id, step["step_id"]),
                )
    room.conn.commit()
    verifier = next(
        (
            s
            for s in room.step_rows()
            if str(s.get("role_profile") or "").lower() == "verifier"
            and str(s.get("status") or "") != "done"
        ),
        None,
    )
    if verifier:
        room.lane(str(verifier["name"]), role="verifier")
        passed = room.submit(
            str(verifier["name"]),
            verdict="PASS",
            target="coder-1",
            summary="review UX, inline diff edit and outbox approvals verified",
            evidence=["README.md"],
        )
        case.check("verifier_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    room.launch("Ship zero-fatigue review UX", paths=["README.md"], profile="P5")
    conn = room.conn
    project = room.project

    scope_id = "sw-2820-41"
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="owner_1",
        tier="B",
        vision_anchor={"goal": "Ship review UX", "constraints": "stay in scope"},
        scope_id=scope_id,
        loop_spec={
            "project_root": str(project),
            "cwd": str(project),
            "allowed_paths": ["src/auth/**", "docs/**", "infra/**"],
        },
    )
    bus.roster_upsert(conn, scope_id, "coder_1", role_name="coder", role_profile="coder", parent_session="owner_1")

    # ── anti-gold-plating gate parks out-of-scope files and prose bloat ──────
    gate = verification.anti_gold_plating_gate(
        conn,
        scope_id,
        changed_files=[
            {"path": "src/auth/login.py", "added": 24, "deleted": 3},
            {"path": "src/marketing/landing.py", "added": 90, "deleted": 0},
            {"path": "docs/guide.md", "added": 420, "deleted": 0},
        ],
        project_root=str(project),
    )
    parked_by_path = {p.get("path"): p for p in (gate.get("parked_followups") or [])}
    case.extras["gold_plating"] = {
        "within_scope": gate.get("within_scope"),
        "out_of_scope": gate.get("out_of_scope_files"),
        "parked": sorted(parked_by_path),
    }
    case.check("gold_plating_gate_ok_and_flags_out_of_scope", gate.get("ok") is True and gate.get("within_scope") is False and "src/marketing/landing.py" in (gate.get("out_of_scope_files") or []), as_json(gate)[:400])
    case.check("gold_plating_keeps_in_scope_file", "src/auth/login.py" in (gate.get("in_scope_files") or []) and "src/marketing/landing.py" not in (gate.get("in_scope_files") or []), as_json(gate.get("in_scope_files")))
    case.check("gold_plating_parks_out_of_scope_and_prose_bloat", parked_by_path.get("src/marketing/landing.py", {}).get("kind") == "out_of_scope_file" and parked_by_path.get("docs/guide.md", {}).get("kind") == "prose_bloat" and "420" in str(parked_by_path.get("docs/guide.md", {}).get("reason")), as_json(parked_by_path)[:400])
    clean_gate = verification.anti_gold_plating_gate(
        conn,
        scope_id,
        changed_files=[{"path": "docs/guide.md", "added": 420, "deleted": 0}],
        requested_paths=["docs/guide.md"],
    )
    case.check("requested_prose_file_is_not_bloat", clean_gate.get("parked_followups") == [] and clean_gate.get("within_scope") is True, as_json(clean_gate)[:300])

    # ── 🔴/🟡/🟢 Attention-Zone receipt ───────────────────────────────────────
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
    zones = verification.attention_zone_receipt(receipt, scope_id=scope_id, verified=False)
    red_text = " ".join(
        f"{it.get('title')} {it.get('detail')} {it.get('path', '')}" for it in (zones.get("red") or [])
    ).lower()
    case.extras["zones"] = {"order": zones.get("order"), "counts": zones.get("counts"), "show_first": zones.get("show_first")}
    case.check("attention_zones_order_and_red_first", zones.get("ok") is True and zones.get("order") == ["red", "yellow", "green"] and zones.get("show_first") == "red", as_json(zones.get("order")))
    case.check("red_zone_never_buries_risk", all(n in red_text for n in ("auth/login.py", "ledger.py", "old_panel.py", "legal", "estimate", "parked")), red_text[:400])
    case.check("yellow_zone_explains_why", bool(zones.get("yellow")) and all(isinstance(it.get("why"), str) and len(it.get("why")) > 8 for it in zones.get("yellow") or []), as_json(zones.get("yellow"))[:300])
    green = zones.get("green") or []
    case.check("green_zone_is_collapsed_verified_boilerplate", bool(green) and all(it.get("collapsed") is True and it.get("verified") is True for it in green) and any(it.get("kind") == "check" for it in green), as_json(green)[:300])
    case.check("momentum_chips_offer_approve_all", any(c.get("action") == "approve_all" for c in (zones.get("momentum_chips") or [])), as_json(zones.get("momentum_chips"))[:300])

    bus.step_create(
        conn,
        scope_id,
        name="edit-app",
        role_profile="coder",
        work_packet={"allowed_paths": ["src/auth/**"], "project_root": str(project)},
    )
    completion = lifecycle.build_completion_receipt(conn, scope_id, project_root=str(project))
    grouped = lifecycle.group_receipt_attention_zones(completion, scope_id=scope_id)
    case.check("completion_receipt_carries_zones_and_parked_followups", "parked_followups" in completion and "attention_zones" in completion and completion["attention_zones"].get("order") == ["red", "yellow", "green"] and isinstance(grouped.get("counts"), dict), as_json(sorted(completion.keys()))[:300])

    # ── inline diff comments route to @coder, retry-safe ─────────────────────
    art = bus.artifact_add(
        conn,
        scope_id,
        "coder_1",
        "src/auth/login.py",
        type_value="diff",
        body="--- a/src/auth/login.py\n+++ b/src/auth/login.py\n@@ -1 +1 @@\n-return False\n+return True\n",
        meta={},
    )
    comment_payload = {
        "viewer": "owner_1",
        "swarm": scope_id,
        "action": "request_changes",
        "artifact_id": int(art["id"]),
        "request_id": "rev-41",
        "comments": [
            {"path": "src/auth/login.py", "line": 4, "side": "new", "severity": "blocker", "body": "Keep the audit log call."},
            {"path": "src/auth/login.py", "line": 2, "side": "old", "body": "Rename this helper."},
        ],
    }
    first = routes.say(comment_payload, request=_FakeRequest(session_id="owner_1"))
    case.extras["review"] = {"ok": first.get("ok"), "label": first.get("label"), "comments": first.get("comments")}
    case.check("inline_comments_route_to_coder", first.get("ok") is True and first.get("label") == "[Request Changes (2 comments)]" and first.get("comments") == 2 and first.get("annotation_count") == 2 and first.get("to_session") == "coder_1", as_json(first)[:400])
    msg = conn.execute(
        "SELECT kind, body, to_session FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT 1", (scope_id,)
    ).fetchone()
    case.check("inline_comments_persisted_as_message", msg is not None and "[Request Changes (2 comments)]" in str(msg["body"] or ""), str(msg)[:250])
    msg_count = int(conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (scope_id,)).fetchone()[0])
    retry = routes.say(comment_payload, request=_FakeRequest(session_id="owner_1"))
    case.check("review_retry_is_replayed_not_duplicated", retry.get("ok") is True and retry.get("replayed") is True and int(conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=?", (scope_id,)).fetchone()[0]) == msg_count, as_json(retry)[:300])
    denied = routes.say({**comment_payload, "viewer": "coder_1", "request_id": "rev-41b"}, request=_FakeRequest(session_id="coder_1"))
    case.check("worker_cannot_post_review_comments", denied.get("ok") is False and "primary owner" in str(denied.get("error") or ""), as_json(denied)[:300])

    # ── POST /artifact/inline-edit: owner-auth landing + 409 conflict ────────
    src = project / "src" / "calc.py"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    diff_art = bus.artifact_add(
        conn,
        scope_id,
        "coder_1",
        "diff/calc.py.diff",
        type_value="diff",
        body="def add(a, b):\n    return a - b\n",
        meta={},
    )
    edit_body = {
        "viewer": "owner_1",
        "swarm": scope_id,
        "artifact_id": int(diff_art["id"]),
        "path": "src/calc.py",
        "line": 2,
        "old_text": "    return a - b",
        "new_text": "    return a + b",
    }
    edited = asyncio.run(routes.artifact_inline_edit(_FakeRequest(session_id="owner_1", body=edit_body), _FakeResponse()))
    case.extras["inline_edit"] = {"ok": edited.get("ok"), "applied": edited.get("applied"), "landed": edited.get("landed")}
    case.check("inline_edit_lands_file_and_artifact", edited.get("ok") is True and edited.get("applied") == 1 and edited.get("landed") is True and edited.get("file_written") is True and edited.get("artifact_updated") is True, as_json(edited)[:400])
    case.check("inline_edit_writes_the_source_file", "return a + b" in src.read_text(encoding="utf-8"), src.read_text(encoding="utf-8")[:200])
    new_art = conn.execute("SELECT body, meta_json FROM artifacts WHERE id=?", (int(edited.get("artifact_id") or 0),)).fetchone()
    case.check("inline_edit_updates_artifact_body_and_meta", new_art is not None and "return a + b" in str(new_art["body"] or "") and json.loads(str(new_art["meta_json"] or "{}")).get("inline_edit") is True, str(new_art)[:250])
    conflict = asyncio.run(
        routes.artifact_inline_edit(
            _FakeRequest(session_id="owner_1", body={**edit_body, "old_text": "    return a - b", "new_text": "    return 0"}),
            _FakeResponse(),
        )
    )
    case.check("inline_edit_stale_text_refuses_409", conflict.get("ok") is False and conflict.get("error_code") == "edit_conflict" and conflict.get("http_status") == 409 and "return a + b" in src.read_text(encoding="utf-8"), as_json(conflict)[:300])
    unauthorized = asyncio.run(
        routes.artifact_inline_edit(
            _FakeRequest(session_id="coder_1", body={**edit_body, "viewer": "coder_1", "new_text": "    return 99"}),
            _FakeResponse(),
        )
    )
    case.check("inline_edit_refuses_non_owner", unauthorized.get("ok") is False, as_json(unauthorized)[:300])
    case.check("inline_edit_route_wired_in_plugin_api", routes.artifact_inline_edit is getattr(plugin_api._routes_write, "artifact_inline_edit", None), "route identity")

    # ── Visual Outbox: cards, batch approve with override, compensations ─────
    outbox_dir = project / ".swarm" / "outbox"
    outbox_dir.mkdir(parents=True, exist_ok=True)
    iac_card = {
        "id": "iac-apply-41",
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
    (outbox_dir / "iac-pending.json").write_text(json.dumps(iac_card), encoding="utf-8")
    api_stage = governance.outbox_stage(
        conn,
        scope_id,
        project_root=str(project),
        kind="api",
        tool_name="stripe.refund",
        args={"method": "POST", "url": "https://api.example/v1/refunds", "amount_cents": 500},
        command="stripe POST /v1/refunds",
        reason="refund duplicate invoice",
        actor_session="coder_1",
    )
    mcp_stage = governance.outbox_stage(
        conn,
        scope_id,
        project_root=str(project),
        kind="mcp",
        tool_name="mcp__github__create_issue",
        args={"title": "Fix login", "repo": "acme/app"},
        command="mcp github create_issue",
        reason="open tracking issue",
        actor_session="coder_1",
    )
    case.check("outbox_stages_api_and_mcp", bool(api_stage.get("ok")) and bool(mcp_stage.get("ok")), as_json({"api": api_stage.get("ok"), "mcp": mcp_stage.get("ok")}))
    cards = governance.outbox_cards(conn, scope_id, project_root=str(project))
    by_kind = {c.get("kind"): c for c in cards}
    case.extras["outbox_cards"] = sorted(by_kind)
    case.check("outbox_lists_three_kinds", len(cards) == 3 and set(by_kind) == {"iac", "api", "mcp"}, as_json(sorted(by_kind)))
    case.check("outbox_cards_are_dry_run_editable_with_compensation", all(c.get("dry_run") is True and c.get("requires_approval") is True and isinstance(c.get("compensation"), dict) for c in cards) and by_kind.get("iac", {}).get("editable") is True and bool(by_kind.get("iac", {}).get("plan_diff")), as_json([(c.get("kind"), c.get("dry_run"), c.get("editable")) for c in cards]))
    listed_route = routes.say({"viewer": "owner_1", "swarm": scope_id, "action": "outbox_list"}, request=_FakeRequest(session_id="owner_1"))
    case.check("outbox_list_route_owner_authenticated", listed_route.get("ok") is True and listed_route.get("count") == 3, as_json(listed_route)[:250])
    denied_outbox = routes.say({"viewer": "coder_1", "swarm": scope_id, "action": "outbox_list"}, request=_FakeRequest(session_id="coder_1"))
    case.check("outbox_route_refuses_worker", denied_outbox.get("ok") is False, as_json(denied_outbox)[:250])
    api_id = str(by_kind.get("api", {}).get("approval_id") or "")
    approved = governance.outbox_batch_approve(
        conn,
        scope_id,
        None,
        project_root=str(project),
        actor_session="owner_1",
        execute=True,
        overrides={api_id: {"command": "stripe POST /v1/refunds (edited dry-run)"}},
    )
    comps = approved.get("compensation_descriptors") or []
    case.extras["outbox_approval"] = {"count": approved.get("count"), "executed": approved.get("executed_count"), "compensations": len(comps)}
    case.check("outbox_batch_approve_executes_three", approved.get("ok") is True and approved.get("count") == 3 and approved.get("executed_count") == 3 and len(comps) == 3, as_json(approved)[:400])
    case.check("outbox_compensation_descriptors_cover_all_kinds", {c.get("kind") for c in comps} == {"iac", "api", "mcp"} and any(c.get("kind") == "api" and c.get("method") == "DELETE" for c in comps) and any(c.get("kind") == "iac" and "destroy" in str(c.get("command") or "") for c in comps) and any(c.get("kind") == "mcp" and c.get("action") == "invoke_inverse" for c in comps), as_json(comps)[:400])
    api_row = conn.execute("SELECT status, args_json FROM pending_external_actions WHERE id=?", (int(api_id or 0),)).fetchone()
    stored_iac = json.loads((outbox_dir / "iac-pending.json").read_text(encoding="utf-8"))
    case.check("outbox_override_and_file_status_persisted", api_row is not None and api_row["status"] == "consumed" and "edited dry-run" in str(api_row["args_json"] or "") and stored_iac.get("status") == "executed", str(api_row)[:250])
    again = governance.outbox_batch_approve(conn, scope_id, None, project_root=str(project), actor_session="owner_1")
    case.check("outbox_second_approve_is_noop", again.get("count") == 0, as_json({"count": again.get("count"), "skipped": again.get("skipped")}))

    # ── /swarm undo --external compensates and is idempotent ─────────────────
    dry = lifecycle.undo_scopes(conn, scope_id=scope_id, external=True, dry_run=True)
    case.check("external_undo_dry_run_lists_compensations", dry.get("ok") is True and dry.get("external") is True and dry.get("compensated_count") == 3 and all(d.get("compensated") is False for d in dry.get("descriptors") or []), as_json(dry)[:400])
    case.check("compensations_pending_before_undo", bool(governance.outbox_compensations(conn, scope_id, pending_only=True)), "pending compensations present")
    undone = lifecycle.undo_scopes(conn, scope_id=scope_id, external=True)
    case.extras["external_undo"] = {"method": undone.get("method"), "compensated": undone.get("compensated_count")}
    case.check("external_undo_compensates_all", undone.get("ok") is True and undone.get("external") is True and undone.get("method") == "compensating_external" and undone.get("compensated_count") == 3, as_json(undone)[:400])
    case.check("external_undo_clears_pending_compensations", governance.outbox_compensations(conn, scope_id, pending_only=True) == [], "queue drained")
    receipt_row = conn.execute(
        "SELECT name, body FROM artifacts WHERE scope_id=? AND name='external-undo-receipt.json' ORDER BY id DESC LIMIT 1",
        (scope_id,),
    ).fetchone()
    case.check("external_undo_writes_receipt_artifact", receipt_row is not None and json.loads(str(receipt_row["body"])).get("external") is True, str(receipt_row)[:250])
    undo_again = lifecycle.undo_scopes(conn, scope_id=scope_id, external=True)
    case.check("external_undo_second_call_noop", undo_again.get("ok") is True and undo_again.get("noop") is True and undo_again.get("compensated_count") == 0, as_json(undo_again)[:300])

    _settle(room, case)


SCENARIO = Scenario(
    number=41,
    title="Review UX parks gold-plating, renders Red/Yellow/Green zones and lands inline edits, while the Outbox batch-approves and undoes externally",
    row="Wave 28.20 Review UX & Outbox (Anti-Gold-Plating gate + parked_followups[], Red/Yellow/Green Attention-Zone Receipt, interactive diff comments & POST /artifact/inline-edit, Outbox batch approval + /swarm undo --external)",
    kind="git",
    run=run,
    profile="P5",
    strict_close=True,
)

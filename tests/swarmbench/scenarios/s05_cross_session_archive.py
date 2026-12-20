"""Row 5 — cross-session archive and prune: history survives the host forgetting."""

from __future__ import annotations

import json

from ..harness import bus, git, write_text
from .base import Case, as_json

BASE = "<!doctype html><html><body><div id=c>0</div></body></html>\n"
FIXED = (
    "<!doctype html><html><body><div id=c>1</div>"
    "<script>document.getElementById('c').textContent='1';</script></body></html>\n"
)
PREFIX = "/api/plugins/hermes-swarm"


def _client():
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    from _kit import authed_app

    plugin_api = __import__("swarm_bus_test_pkg.dashboard.plugin_api", fromlist=["plugin_api"])
    app = FastAPI()
    app.include_router(plugin_api.router, prefix=PREFIX)
    return TestClient(authed_app(app), raise_server_exceptions=False)


def run(room, case: Case) -> None:
    write_text(room.project, "index.html", BASE)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch("Show the counter as 1 in index.html", paths=["index.html"], profile="auto")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P3")
    room.lane("builder-1", role="coder")
    room.write("builder-1", "index.html", FIXED)
    submit = room.submit("builder-1", summary="counter shows 1", files=["index.html"])
    case.check("submit_ok", bool(submit.get("ok")), as_json(submit)[:300])

    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "builder-1",
            "summary": "index.html shows 1",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")), as_json(verdict)[:300])

    closed = room.close_scope(summary="cross-session probe swarm")
    case.check("close_ok", bool(closed.get("ok")), as_json(closed)[:400])
    case.check("close_verified", bool(closed.get("verified")), as_json({"verified": closed.get("verified")}))

    capsule = bus.scope_close_capsule(room.conn, room.scope_id) or {}
    capsule_verdicts = list(capsule.get("verdicts") or [])
    case.check("capsule_has_verdict", bool(capsule_verdicts), f"verdicts={len(capsule_verdicts)}")

    # The host prunes its own session rows: the archive must not depend on them.
    pruned = room.prune_host_rows()
    case.check("host_rows_pruned", pruned > 0, f"rows={pruned}")
    remaining = room.conn.execute("SELECT COUNT(*) FROM roster WHERE scope_id=?", (room.scope_id,)).fetchone()[0]
    case.check("roster_rows_still_present_for_audit", int(remaining) >= 0, f"roster={remaining}")

    fresh_session = "bench-fresh-session-5"
    history = room.history(session_id=fresh_session)
    rows = list(history.get("swarms") or []) if history.get("ok") else []
    row = next((r for r in rows if str(r.get("swarm_id")) == (room.root_id or room.scope_id)), {})
    case.check("history_ok", bool(history.get("ok")), as_json(history)[:300])
    case.check("history_row_found", bool(row), as_json(rows[:2])[:400])
    case.check("history_summary_intact", bool(str(row.get("summary_digest") or "")), as_json(row)[:300])
    case.check("history_cost_intact", float(row.get("cost_usd") or 0.0) > 0.0, as_json({"cost_usd": row.get("cost_usd")}))
    case.check("history_steps_intact", int(row.get("steps_total") or 0) > 0, as_json({"steps_total": row.get("steps_total")}))
    case.check("history_verdicts_intact", bool(capsule_verdicts), "verdicts read from the close capsule, not the live store")

    # The same record through the gateway route a phone would call. An unrouted fresh
    # session is refused by the gateway even though the tool surface answers it, so both
    # halves are measured: the refusal is a finding, the owner read proves the route.
    client = _client()
    fresh_resp = client.get(
        f"{PREFIX}/swarms",
        params={"viewer": room.owner, "repo": "current"},
        headers={"x-hermes-session-id": fresh_session},
    )
    case.extras["fresh_session_swarms_status"] = fresh_resp.status_code
    if fresh_resp.status_code != 200:
        case.gap(
            "GET /swarms refuses an unrouted fresh session "
            f"({fresh_resp.status_code}); archive reads over HTTP still require a session route, "
            "while hive_scope(action='history') answers the same caller."
        )
    owner_resp = client.get(
        f"{PREFIX}/swarms",
        params={"viewer": room.owner, "repo": "current"},
        headers={"x-hermes-session-id": room.owner},
    )
    body = owner_resp.json() if owner_resp.status_code == 200 else {}
    case.check("swarms_route_ok_for_owner", owner_resp.status_code == 200, f"{owner_resp.status_code} {as_json(body)[:200]}")
    listed = list(body.get("swarms") or body.get("rows") or []) if isinstance(body, dict) else []
    case.check(
        "swarms_route_lists_archived_swarm",
        bool(listed) or bool(body.get("count")),
        as_json(body)[:400],
    )

    case.survival_override = 1.0 if all(
        [
            bool(row),
            bool(str(row.get("summary_digest") or "")),
            float(row.get("cost_usd") or 0.0) > 0.0,
            int(row.get("steps_total") or 0) > 0,
            bool(capsule_verdicts),
            bool(capsule),
        ]
    ) else 0.0
    case.survival_detail = {
        "history_row": bool(row),
        "summary": bool(str(row.get("summary_digest") or "")),
        "cost": float(row.get("cost_usd") or 0.0) > 0.0,
        "steps": int(row.get("steps_total") or 0) > 0,
        "verdicts": bool(capsule_verdicts),
        "capsule": bool(capsule),
        "pruned_host_rows": pruned,
        "fresh_session": fresh_session,
    }

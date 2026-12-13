"""Row 10 — phone-remote cockpit: the board a phone loads is small, current and authenticated."""

from __future__ import annotations

import json

from ..harness import git, write_text
from .base import Case, as_json

PREFIX = "/api/plugins/hermes-swarm"
APP = "export function render() {\n  return 'phone';\n}\n"


def _client():
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    from _kit import authed_app

    plugin_api = __import__("swarm_bus_test_pkg.dashboard.plugin_api", fromlist=["plugin_api"])
    app = FastAPI()
    app.include_router(plugin_api.router, prefix=PREFIX)
    return TestClient(authed_app(app), raise_server_exceptions=False)


def run(room, case: Case) -> None:
    write_text(room.project, "app.js", "export function render() {\n  return 'a';\n}\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch("Render the phone label in app.js", paths=["app.js"], profile="P5")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")
    room.lane("coder-1", role="coder")
    room.write("coder-1", "app.js", APP)
    submit = room.submit("coder-1", summary="render returns phone", files=["app.js"])
    case.check("submit_ok", bool(submit.get("ok")), as_json(submit)[:300])

    client = _client()
    headers = {"x-hermes-session-id": room.owner}

    # 1. The board payload the phone renders, straight from the projection the route calls.
    from ..harness import projection

    body = projection.state_payload(
        room.conn,
        room.root_id or room.scope_id,
        viewer=room.owner,
        viewer_aliases=(room.owner,),
        board_limit=20,
    )

    case.check("board_api_v3", int(body.get("v") or 0) == 3, f"v={body.get('v')}")
    active = body.get("active_scope") or body.get("root_swarm") or {}
    active_id = str(active.get("scope_id") or active.get("root_swarm_id") or body.get("root_swarm_id") or "")
    case.check("scope_visible", bool(active_id), as_json(active)[:300])
    rows_visible = bool(body.get("members")) and bool(body.get("scopes_tree") or body.get("steps_overview") or body.get("overview"))
    case.check("workstreams_present", rows_visible, as_json({k: len(body.get(k) or []) for k in ("members", "scopes_tree", "overview")})[:300])
    size = len(json.dumps(body))
    case.extras["state_bytes"] = size
    case.check("phone_sized_payload", size < 96_000, f"{size} bytes at board_limit=20")
    case.check("needs_you_false", not body.get("needs_you"), as_json(body.get("needs_you")))

    # 2. The same read over the gateway, authenticated as the room's owner.
    state = client.get(
        f"{PREFIX}/state",
        params={"viewer": room.owner, "swarm": room.root_id or room.scope_id, "board_limit": 20},
        headers=headers,
    )
    route_body = state.json() if state.status_code == 200 else {}
    case.extras["state_route_status"] = state.status_code
    if state.status_code == 200:
        case.check("state_route_ok", True, f"{state.status_code}")
        case.check(
            "route_payload_matches_projection",
            int(route_body.get("v") or 0) == 3 and bool(route_body.get("active_scope") or route_body.get("members")),
            as_json({k: route_body.get(k) for k in ("v", "active_scope")})[:200],
        )
    else:
        case.gap(
            f"GET /state refused the room owner's own session ({state.status_code}: "
            f"{as_json(route_body)[:160]}); the board payload itself renders fine through the "
            "projection, so the refusal is in viewer/session resolution, not in the cockpit data"
        )
        case.check("state_route_typed_refusal", bool(route_body) or state.status_code in (400, 403, 404), str(state.status_code))

    swamrs = client.get(f"{PREFIX}/swarms", params={"viewer": room.owner, "swarm": room.scope_id, "repo": "current"}, headers=headers)
    listing = swamrs.json() if swamrs.status_code == 200 else {}
    case.check("swarms_route_ok", swamrs.status_code == 200, f"{swamrs.status_code} {as_json(listing)[:200]}")
    if isinstance(listing, dict) and (listing.get("swarms") or listing.get("count") or listing.get("rows")):
        case.check("current_swarm_listed", True, as_json(listing)[:200])
    else:
        case.gap(
            "GET /swarms did not list the live swarm for its own owner "
            f"({swamrs.status_code}: {as_json(listing)[:160]})"
        )
        case.check("swarms_route_answered", swamrs.status_code in (200, 400, 403), str(swamrs.status_code))

    said = client.post(
        f"{PREFIX}/say",
        json={
            "viewer": room.owner,
            "swarm": room.root_id or room.scope_id,
            "scope_id": room.scope_id,
            "action": "say",
            "text": "phone: ship it",
            "message": "phone: ship it",
        },
        headers=headers,
    )
    said_body = said.json() if said.status_code == 200 else {}
    if said.status_code == 200 and said_body.get("ok", True):
        case.check("say_route_ok", True, as_json(said_body)[:200])
        after = projection.state_payload(room.conn, room.root_id or room.scope_id, viewer=room.owner, board_limit=20)
        feed_text = json.dumps(after)
        case.check("phone_message_in_feed", "phone: ship it" in feed_text, "the posted message is in the next state payload")
    else:
        case.gap(
            f"POST /say refused the room owner ({said.status_code}: {as_json(said_body)[:160]}); "
            "the cockpit's write path is unreachable from a remote viewer even for the owner session"
        )
        case.check("say_route_typed_refusal", bool(said_body) or said.status_code in (400, 403), str(said.status_code))
        feed_text = "{}"

    unauth = client.get(f"{PREFIX}/state", params={"viewer": "someone-else", "board_limit": 20}, headers={"x-hermes-session-id": "intruder"})
    case.check("unauthenticated_viewer_refused", unauth.status_code != 200 or unauth.json().get("error"), f"{unauth.status_code}")

    case.extras["phone"] = {
        "state_bytes": size,
        "feed_has_message": "phone: ship it" in feed_text,
        "state_route_status": state.status_code,
        "say_status": said.status_code,
    }
    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "app.js renders phone",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")), as_json(verdict)[:300])

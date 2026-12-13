"""v26 Wave 4 — SwarmBench production gaps 5, 7 and 8, closed with regression tests.

Each test drives the production code path the bench recorded (the guard hook, the gateway
routes) and asserts both halves of the fix: the owner/judge path now works, and the caller the
fence exists for (a routed leaf worker) is still refused.

5. A judge's report write is refused in a non-git scope because the Wave 1.1 scratch-to-artifact
   route needs a lane scratch dir. The plugin now mints the confined per-owner/per-scope scratch
   it owns, so the report is routed and published as a CAS artifact — a write outside the
   project root is still refused, so the route never widens into a general write grant.
7. ``GET /swarms`` refused an unrouted fresh Primary session (403) while
   ``hive_scope(action='history')`` answered the same caller. The archive surface is now keyed on
   the *authenticated* session, and ``archive_owner_check`` still fences a routed worker.
8. ``POST /say`` returned 400 for the room owner's own session: a room-wide message carries no
   ``to``. The owner can now speak into the room; a worker's ``/say`` is still refused.
"""

from __future__ import annotations

import json

from _kit import authed_app, load
from swarmbench.harness import Room

PREFIX = "/api/plugins/hermes-swarm"
STALE_OWNER_VIEWER = "bench-owner-from-a-previous-session"


def _client():
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    plugin_api = load("dashboard.plugin_api")
    app = FastAPI()
    app.include_router(plugin_api.router, prefix=PREFIX)
    return TestClient(authed_app(app), raise_server_exceptions=False)


def _hooks():
    """The pre-tool module the guard actually runs, so its module facades can be patched."""
    return load("_hooks.pre_tool")


def _artifact_names(room, like: str) -> list[str]:
    rows = room.conn.execute(
        "SELECT name FROM artifacts WHERE scope_id=? AND name LIKE ? ORDER BY id",
        (room.scope_id, like),
    ).fetchall()
    return [str(r[0]) for r in rows]


# ---------------------------------------------------------------- gap 5


def test_gap5_judge_report_routes_to_cas_without_lane_scratch(tmp_path, monkeypatch):
    """A non-git lane with no scratch dir still publishes the judge's report."""
    with Room(tmp_path, kind="non-git") as room:
        room.launch("Synthesize the notes into notes.md", paths=["notes.md"], profile="P5")
        room.lane("verifier-1", role="verifier")
        # The condition the bench recorded: nothing hands this lane a scratch directory (no
        # worktree in a non-git scope, no scratch_dir in its packet, no session scratch tree).
        pre_tool = _hooks()
        monkeypatch.setattr(pre_tool._rs, "_step_scratch_dir", lambda *a, **k: "")
        monkeypatch.setattr(pre_tool._ig, "_caller_own_scratch_dirs", lambda *a, **k: [])

        report = room.write("verifier-1", "verification-report.md", "# Verification\n\n- passes\n")
        assert report.get("ok") is True, report
        assert _artifact_names(room, "verification%"), "the report was not published as an artifact"
        # It is a routed artifact, never a project-root write.
        assert not (room.project / "verification-report.md").exists()
        assert "scratch" in str(report.get("path") or "").lower(), report.get("path")
        # The routed write stays inside the swarm bus, not the caller's folder.
        written = str(report.get("path") or "")
        assert str(room.project) not in written, written


def test_gap5_judge_still_cannot_write_outside_the_project_root(tmp_path, monkeypatch):
    """The minted scratch is a route for the report, not a general write permission."""
    with Room(tmp_path, kind="non-git") as room:
        room.launch("Synthesize the notes into notes.md", paths=["notes.md"], profile="P5")
        room.lane("verifier-1", role="verifier")
        pre_tool = _hooks()
        monkeypatch.setattr(pre_tool._rs, "_step_scratch_dir", lambda *a, **k: "")
        monkeypatch.setattr(pre_tool._ig, "_caller_own_scratch_dirs", lambda *a, **k: [])

        escape = room.write("verifier-1", "../escape.md", "# nope\n")
        assert escape.get("ok") is not True, escape
        assert "write_file" in json.dumps(escape) or escape.get("blocked"), escape
        assert not (room.project.parent / "escape.md").exists()


# ---------------------------------------------------------------- gap 7


def test_gap7_swarms_answers_unrouted_fresh_primary_and_refuses_a_worker(tmp_path):
    """The archive reads the authenticated Primary; a routed lane stays fenced."""
    with Room(tmp_path, kind="git") as room:
        room.launch("Show the counter as 1", paths=["index.html"], profile="P3")
        lane = room.lane("builder-1", role="coder")
        room.write("builder-1", "index.html", "<html><body><div id=c>1</div></body></html>\n")
        room.submit("builder-1", summary="counter shows 1", files=["index.html"])
        room.close_scope(summary="gap 7 probe")

        client = _client()
        fresh = "bench-fresh-session-7"
        resp = client.get(
            f"{PREFIX}/swarms",
            params={"viewer": STALE_OWNER_VIEWER, "repo": "current"},
            headers={"x-hermes-session-id": fresh},
        )
        assert resp.status_code == 200, f"{resp.status_code} {resp.text[:300]}"
        body = resp.json()
        assert body.get("ok") is True, body
        assert body.get("count") or body.get("swarms"), body

        # The same route, called by a routed leaf worker, is refused before any catalog row.
        worker = client.get(
            f"{PREFIX}/swarms",
            params={"viewer": lane, "repo": "current"},
            headers={"x-hermes-session-id": lane},
        )
        assert worker.status_code == 403, f"{worker.status_code} {worker.text[:300]}"
        assert worker.json().get("refused") is True or worker.json().get("error_code") == "forbidden"
        assert not worker.json().get("swarms"), worker.json()


# ---------------------------------------------------------------- gap 8


def test_gap8_owner_can_say_into_the_room_and_a_worker_cannot(tmp_path):
    """A room-wide ``/say`` posts for the owner and is still refused for a worker."""
    with Room(tmp_path, kind="git") as room:
        room.launch("Render the phone label", paths=["app.js"], profile="P5")
        lane = room.lane("coder-1", role="coder")
        client = _client()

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
            headers={"x-hermes-session-id": room.owner},
        )
        assert said.status_code == 200, f"{said.status_code} {said.text[:300]}"
        payload = said.json()
        assert payload.get("ok") is True, payload
        assert payload.get("to") == "" and payload.get("room_wide") is True, payload
        rows = room.conn.execute(
            "SELECT body FROM messages WHERE scope_id=? AND body LIKE '%phone: ship it%'",
            (room.scope_id,),
        ).fetchall()
        assert rows, "the message was not appended to the room"

        refused = client.post(
            f"{PREFIX}/say",
            json={
                "viewer": lane,
                "swarm": room.root_id or room.scope_id,
                "scope_id": room.scope_id,
                "action": "say",
                "text": "worker pretending to be the human",
            },
            headers={"x-hermes-session-id": lane},
        )
        assert refused.status_code == 403, f"{refused.status_code} {refused.text[:300]}"
        assert refused.json().get("refused") is True, refused.json()
        leaked = room.conn.execute(
            "SELECT body FROM messages WHERE scope_id=? AND body LIKE '%worker pretending%'",
            (room.scope_id,),
        ).fetchall()
        assert not leaked, "a worker's message reached the room"


def test_gap8_lane_targeted_say_still_requires_a_recipient(tmp_path):
    """Only a journey-less ``say`` is room-wide; a wake still names its lane."""
    with Room(tmp_path, kind="git") as room:
        room.launch("Render the phone label", paths=["app.js"], profile="P5")
        room.lane("coder-1", role="coder")
        client = _client()
        wake = client.post(
            f"{PREFIX}/say",
            json={"viewer": room.owner, "action": "wake", "swarm": room.root_id or room.scope_id},
            headers={"x-hermes-session-id": room.owner},
        )
        assert wake.status_code == 400, f"{wake.status_code} {wake.text[:200]}"
        assert wake.json().get("error_code") == "invalid_request", wake.json()

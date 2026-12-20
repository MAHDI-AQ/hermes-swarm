"""v25.2 Wave 2.1 user surface: `/swarm history`, Past Swarms API, pin/unpin.

Contracts covered here (the archive/list backend itself is covered by
``test_v25_2_cross_session_history.py``):

* ``/swarm history`` parses its own flags before goal dispatch and never launches a swarm;
  ``--inspect`` calls ``hive_scope(action='inspect_archive')`` with the requested id.
* a worker's history read is refused with the owner-only copy, not a stack trace or empty list.
* ``GET /swarms/detail`` is owner-scoped, additive to Board API v3, returns verdicts/diffs/SHAs
  and refuses a routed worker.
* ``POST /swarms/pin`` persists the pin as catalog metadata, requires an authenticated mutation,
  and refuses a worker before touching the catalog.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
commands = load("commands")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    local = tmp_path / "localappdata"
    home.mkdir(parents=True, exist_ok=True)
    local.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    yield SimpleNamespace(tmp=tmp_path, conn=conn, db=db, base=Path(db).parent)
    with contextlib.suppress(Exception):
        bus.close_lineage_writer()
    bus.close_pooled(db)


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    path = tmp_path / name
    path.mkdir(parents=True, exist_ok=True)
    (path / "README.md").write_text("seed\n", encoding="utf-8")
    return path


def _open(repo: Path, session: str, *, goal: str = "ship the parser fix", **extra) -> dict:
    args = {"action": "open", "goal": goal, "cwd": str(repo)}
    args.update(extra)
    return json.loads(tools.hive_scope(args, session_id=session))


def _close(session: str, **extra) -> dict:
    return json.loads(tools.hive_scope({"action": "close", **extra}, session_id=session))


class _Req:
    """Duck-typed request: host-attested state only when ``hosted``; loopback peer."""

    def __init__(self, *, body: dict | None = None, session_id: str = "", hosted: bool = False) -> None:
        self.headers: dict[str, str] = {}
        self.query_params: dict[str, str] = {}
        self.client = SimpleNamespace(host="127.0.0.1")
        state = SimpleNamespace()
        if session_id:
            state.session_id = session_id
        if hosted:
            state.hosted_http_authenticated = True
        self.state = state
        self._body = dict(body or {})

    async def json(self) -> dict:
        return dict(self._body)


class _Resp:
    def __init__(self) -> None:
        self.status_code = 200
        self.headers: dict[str, str] = {}


def _archive_one(env, *, goal: str = "ship the parser fix", session: str = "sess_owner") -> dict:
    opened = _open(_repo(env.tmp), session, goal=goal)
    _close(session)
    return opened


# ── command parsing ───────────────────────────────────────────────────────────


def test_history_flags_parse_without_stealing_goals():
    opts, err = commands._parse_history_args("--all --mine --pinned --limit=7 parser")
    assert err == ""
    assert opts == {
        "repo": "all",
        "query": "parser",
        "mine_only": True,
        "pinned": True,
        "limit": 7,
        "inspect": "",
        "help": False,
    }
    inspect, err = commands._parse_history_args("--inspect sw-abc123")
    assert err == "" and inspect["inspect"] == "sw-abc123"
    bad, err = commands._parse_history_args("--limit")
    assert bad is None and "number" in err
    unknown, err = commands._parse_history_args("--nope")
    assert unknown is None and "unknown option" in err


def test_history_verb_detection_keeps_free_text_goals():
    assert commands._history_rest("history --all") == "--all"
    assert commands._history_rest("history parser fix") == "parser fix"
    assert commands._history_rest("past") == ""
    assert commands._history_rest("past --mine") == "--mine"
    # A goal that merely starts with the alias must stay a goal.
    assert commands._history_rest("past the tests") is None
    assert commands._history_rest("add a history page") is None


class _Ctx:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[tuple[str, dict, str]] = []

    def dispatch_tool(self, name: str, args: dict, session_id: str = "") -> str:
        self.calls.append((name, dict(args), session_id))
        return json.dumps(self.payload)


def test_history_handler_dispatches_history_and_formats_rows():
    ctx = _Ctx(
        {
            "ok": True,
            "repo": "all",
            "repo_label": "",
            "count": 1,
            "swarms": [
                {
                    "swarm_id": "sw-old-1",
                    "goal": "ship the parser fix",
                    "state": "closed",
                    "verified": True,
                    "steps_done": 4,
                    "steps_total": 5,
                    "cost_usd": 1.25,
                    "pinned": True,
                    "closed_at": "2026-12-01T12:00:00Z",
                }
            ],
        }
    )
    handler = commands._make_swarm_launch_handler(ctx)
    out = handler("history --all", session_id="sess_owner")
    assert ctx.calls and ctx.calls[0][0] == "hive_scope"
    assert ctx.calls[0][1]["action"] == "history"
    assert ctx.calls[0][1]["repo"] == "all"
    assert "Past swarms" in out and "ship the parser fix" in out
    assert "★" in out and "4/5 tasks" in out and "$1.25" in out
    # No swarm launch happened for the verb.
    assert "swarm launch queued" not in out


def test_history_inspect_dispatches_inspect_archive():
    ctx = _Ctx(
        {
            "ok": True,
            "target_swarm_id": "sw-old-1",
            "swarm": {"root_swarm_id": "sw-old-1", "goal": "ship the parser fix", "steps_done": 4, "steps_total": 5},
            "goal": "ship the parser fix",
            "state": "closed",
            "verified": True,
            "available": True,
            "summary": "Parser rewritten.",
            "verdicts": [{"step_id": 3, "judge": "judge0001", "verdict": "pass"}],
            "artifacts": [{"name": "src/parser.py.diff", "type": "diff"}],
            "steps": {"done": 4},
            "git_base_sha": "abc123def456",
            "git_landed_sha": "def456abc123",
        }
    )
    handler = commands._make_swarm_launch_handler(ctx)
    out = handler("history --inspect sw-old-1", session_id="sess_owner")
    assert ctx.calls[0][1]["action"] == "inspect_archive"
    assert ctx.calls[0][1]["target_swarm_id"] == "sw-old-1"
    assert "src/parser.py.diff" in out and "verdicts" in out and "abc123def456" in out


def test_history_handler_refuses_a_worker_clearly():
    ctx = _Ctx(
        {
            "ok": False,
            "error": "Cross-session history is owner-only; a swarm worker cannot read archived swarms.",
            "error_code": "unauthorized",
        }
    )
    handler = commands._make_swarm_launch_handler(ctx)
    out = handler("history", session_id="sess_worker")
    assert "owner-only" in out
    assert "cannot read" in out
    assert "Traceback" not in out


# ── GET /swarms/detail ────────────────────────────────────────────────────────


def _api():
    return load("dashboard.plugin_api")


def test_swarms_detail_serves_verdicts_and_diffs(env):
    api = _api()
    opened = _archive_one(env)
    resp = _Resp()
    out = api.swarms_detail(
        swarm_id=opened["scope_id"], viewer="sess_owner", request=_Req(), response=resp
    )
    assert out["ok"] is True
    assert out["v"] == 3
    assert out["generated_at"]
    assert out["target_swarm_id"] == opened["scope_id"]
    assert out["summary_digest"] == "" or isinstance(out["summary_digest"], str)
    assert "verdicts" in out and "artifacts" in out and "steps" in out
    assert out["git_base_sha"] is not None
    assert resp.status_code == 200
    assert callable(api.swarms_detail)
    assert any(getattr(r, "path", "") == "/swarms/detail" for r in api.router.routes)


def test_swarms_detail_refuses_a_worker_and_validates_input(env):
    api = _api()
    opened = _open(_repo(env.tmp), "sess_owner")
    bus.roster_upsert(
        env.conn,
        opened["scope_id"],
        "cs_worker3",
        role_name="verifier",
        role_profile="verifier",
        parent_session="sess_owner",
    )
    resp = _Resp()
    refused = api.swarms_detail(
        swarm_id=opened["scope_id"], viewer="cs_worker3", request=_Req(), response=resp
    )
    assert refused["ok"] is False and refused["refused"] is True
    assert resp.status_code == 403

    bad = _Resp()
    missing = api.swarms_detail(swarm_id="", viewer="sess_owner", request=_Req(), response=bad)
    assert missing["ok"] is False and missing["error_code"] == "invalid_request"
    assert bad.status_code == 400

    absent = _Resp()
    none = api.swarms_detail(swarm_id="sw-nope", viewer="sess_owner", request=_Req(), response=absent)
    assert none["ok"] is False and none["error_code"] == "not_found"
    assert absent.status_code == 404


# ── POST /swarms/pin ─────────────────────────────────────────────────────────


def test_pin_and_unpin_persist_on_the_catalog(env):
    api = _api()
    opened = _archive_one(env)
    sid = opened["scope_id"]

    pin = asyncio.run(
        api.swarms_pin(
            _Req(body={"viewer": "sess_owner", "swarm_id": sid, "pinned": True}, hosted=True),
            _Resp(),
        )
    )
    assert pin["ok"] is True and pin["pinned"] is True and pin["v"] == 3
    assert bus.catalog_get(sid)["pinned"] is True

    unpin = asyncio.run(
        api.swarms_pin(
            _Req(body={"viewer": "sess_owner", "swarm_id": sid, "pinned": False}, hosted=True),
            _Resp(),
        )
    )
    assert unpin["ok"] is True and unpin["pinned"] is False
    assert bus.catalog_get(sid)["pinned"] is False
    assert any(getattr(r, "path", "") == "/swarms/pin" for r in api.router.routes)


def test_pin_works_from_a_later_primary_session(env):
    """History exists for a fresh chat: pinning a past swarm is not tied to the opener's session id."""
    api = _api()
    opened = _archive_one(env)
    out = asyncio.run(
        api.swarms_pin(
            _Req(body={"viewer": "sess_later", "swarm_id": opened["scope_id"], "pinned": True}, hosted=True),
            _Resp(),
        )
    )
    assert out["ok"] is True and out["pinned"] is True
    assert bus.catalog_get(opened["scope_id"])["pinned"] is True


def test_pin_requires_an_authenticated_mutation(env):
    api = _api()
    opened = _archive_one(env)
    resp = _Resp()
    out = asyncio.run(
        api.swarms_pin(
            _Req(body={"viewer": "sess_owner", "swarm_id": opened["scope_id"], "pinned": True}, hosted=False),
            resp,
        )
    )
    assert out["ok"] is False
    assert resp.status_code == 403
    assert bus.catalog_get(opened["scope_id"])["pinned"] is False


def test_pin_refuses_a_worker_and_rejects_bad_flags(env):
    api = _api()
    opened = _open(_repo(env.tmp), "sess_owner")
    bus.roster_upsert(
        env.conn,
        opened["scope_id"],
        "cs_worker4",
        role_name="verifier",
        role_profile="verifier",
        parent_session="sess_owner",
    )
    resp = _Resp()
    refused = asyncio.run(
        api.swarms_pin(
            _Req(body={"viewer": "cs_worker4", "swarm_id": opened["scope_id"], "pinned": True}, hosted=True),
            resp,
        )
    )
    assert refused["ok"] is False and refused["refused"] is True
    assert resp.status_code == 403
    assert bus.catalog_get(opened["scope_id"])["pinned"] is False

    bad = _Resp()
    invalid = asyncio.run(
        api.swarms_pin(
            _Req(body={"viewer": "sess_owner", "swarm_id": opened["scope_id"], "pinned": "maybe"}, hosted=True),
            bad,
        )
    )
    assert invalid["ok"] is False and invalid["error_code"] == "invalid_request"
    assert bad.status_code == 400

    missing = _Resp()
    absent = asyncio.run(
        api.swarms_pin(
            _Req(body={"viewer": "sess_owner", "swarm_id": "sw-nope", "pinned": True}, hosted=True),
            missing,
        )
    )
    assert absent["ok"] is False and absent["error_code"] == "not_found"
    assert missing.status_code == 404

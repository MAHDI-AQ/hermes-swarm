"""4.0.4 / 4.1.0 contracts: the shipped surface the older suites never covered.

First the four things that existed only in an installed copy — ``hive_release``,
the coordinator that bootstraps its own room, a board server that reuses the
one already listening, and the dashboard's ``/telemetry`` reader — so the next
reconcile is a regression, not an archaeology exercise.

Then wave 1 of docs/PARITY.md: the cursor-free read (``hive_read``), ``@name``
routing in a post body, and an explicit close (``hive_close``) so "finished" is
something a member wrote rather than something a reader inferred.

Topology under test: primary (chat, silent) → coordinator → workers.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3

from _kit import PLUGIN_DIR
from _kit import load as _load


# ── helpers ─────────────────────────────────────────────────────────────────


def _wire(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    init = _load("__init__")
    init._REARM.clear()
    return tools, init


def _spawn(init, parent: str, child: str, role: str, goal: str = "work", subagent: str = "sa"):
    init._on_subagent_start(
        parent_session_id=parent,
        parent_turn_id=f"{parent}:t",
        child_session_id=child,
        child_subagent_id=f"{subagent}-{child[-4:]}",
        child_role=role,
        child_goal=goal,
    )


def _wave(tmp_path, monkeypatch):
    """A room with a coordinator and one worker under it, built by the hooks."""
    tools, init = _wire(tmp_path, monkeypatch)
    parent, coord, worker = "sess-parent", "sess-coord", "sess-worker"
    _spawn(init, parent, coord, "coordinator", "own the wave", "sa-c")
    _spawn(init, coord, worker, "backend", "one lane", "sa-w")
    return tools, init, parent, coord, worker


def _dashboard_api(monkeypatch):
    """Load the dashboard API without its HTTP host (the loader wants fastapi)."""
    import importlib.util
    import sys
    import types

    if "fastapi" not in sys.modules:
        try:
            import fastapi  # noqa: F401
        except Exception:
            shim = types.ModuleType("fastapi")

            class _Router:
                def get(self, path):  # noqa: D401 - decorator-shaped stub
                    def deco(fn):
                        return fn

                    return deco

                # the decorator surface the module touches: reads and the owner
                # actions (say/release/retire/close)
                post = put = delete = get

            shim.APIRouter = _Router
            monkeypatch.setitem(sys.modules, "fastapi", shim)

    path = PLUGIN_DIR / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("swarm_plugin_api_v404", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── 1. hive_release: the name agents reach for first ────────────────────────


def test_hive_release_frees_a_claim_and_takes_the_alias_words(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    held = json.loads(
        tools.hive_claim({"action": "claim", "item": "Handler.java", "ttl": 600}, session_id=worker)
    )
    assert held["ok"] is True
    # 4.8.0: the claim key is the holder's session id, so a rename cannot
    # orphan it; the lane label is rendered from the roster instead.
    assert held["holder"] == worker
    assert held["holder_label"] == "backend"
    # nobody else can drop a claim they do not hold
    other = json.loads(tools.hive_release({"item": "Handler.java"}, session_id=coord))
    assert other["ok"] is False and "not held by you" in other["error"]

    # the holder releases it, through the argument word it actually typed
    out = json.loads(tools.hive_release({"resource": "Handler.java"}, session_id=worker))
    assert out["ok"] is True and out["item"] == "Handler.java"

    left = json.loads(tools.hive_claim({"action": "list"}, session_id=worker))
    assert left["claims"] == []


def test_hive_release_accepts_key_and_reports_an_unheld_item(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    assert json.loads(
        tools.hive_claim({"action": "claim", "item": "db/schema.sql"}, session_id=worker)
    )["ok"] is True
    assert json.loads(tools.hive_release({"key": "db/schema.sql"}, session_id=worker))["ok"] is True

    nothing = json.loads(tools.hive_release({"item": "db/schema.sql"}, session_id=worker))
    assert nothing["ok"] is False and "not held by you" in nothing["error"]


# ── 2. only a coordinator registration opens a room ─────────────────────────


def test_only_a_coordinator_registration_bootstraps_the_room(tmp_path, monkeypatch):
    """A specialist may never open a room by asking for one; the coordinator may.

    That asymmetry is what keeps the election honest: the room exists because a
    wave has an owner, not because somebody wanted a mailbox.
    """
    tools, _ = _wire(tmp_path, monkeypatch)

    refused = json.loads(
        tools.hive_register({"role": "specialist", "goal": "lane"}, session_id="sess-fresh")
    )
    assert refused["ok"] is False
    assert "no swarm room" in refused["error"] and "coordinator" in refused["error"]

    opened = json.loads(
        tools.hive_register({"role": "coordinator", "goal": "wave"}, session_id="sess-fresh")
    )
    assert opened["ok"] is True
    assert opened["swarm_id"] == "sess-fresh" and opened["you_are"] == "coordinator"
    assert opened["delegate_context"].startswith("You are the COORDINATOR")

    # the slot it holds is the room's one coordinator: a second is refused
    twin = json.loads(
        tools.hive_register({"role": "coordinator", "goal": "wave 2"}, session_id="sess-fresh")
    )
    assert twin["ok"] is False and "already registered" in twin["error"]


def test_the_bootstrapped_room_is_the_sessions_own(tmp_path, monkeypatch):
    tools, _ = _wire(tmp_path, monkeypatch)
    json.loads(tools.hive_register({"role": "coordinator", "goal": "wave"}, session_id="sess-solo"))

    st = json.loads(tools.hive_status({}, session_id="sess-solo"))
    assert st["ok"] is True
    assert st["swarm_id"] == "sess-solo"
    assert st["viewer"]["is_primary"] is True and st["viewer"]["role"] == "primary"
    assert st["budget"]["pending"] == 1 and st["budget"]["active"] == 0
    # a planned slot is a plan, not a child
    assert st["members_total"] == 0


# ── 3. a second board start reuses the server that is already listening ─────


def test_a_second_board_start_reuses_the_live_one(tmp_path, monkeypatch):
    """A short-lived caller must not bind a new port and overwrite the port file.

    The published ``pid`` is the evidence: after ``start()`` returns the running
    server, the file still names the foreign process and this process holds no
    socket of its own.
    """
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    board = _load("board_server")
    board.stop()  # a previous test may have left this module holding a server

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = int(listener.getsockname()[1])
    foreign = {
        "ok": True,
        "host": "127.0.0.1",
        "port": port,
        "pid": os.getpid() + 1,  # somebody else
        "base": f"http://127.0.0.1:{port}",
        # 4.9.0: no standalone token key — the URL is where a consumer finds it.
        "state_url": f"http://127.0.0.1:{port}/state?k=foreign-token",
        "started_at": "2026-12-05T00:00:00+03:00",
        "version": board.API_VERSION,
    }
    try:
        board.state_path().parent.mkdir(parents=True, exist_ok=True)
        board.state_path().write_text(json.dumps(foreign), encoding="utf-8")

        out = board.start()

        assert out["ok"] is True and out.get("already_running") is True
        assert int(out["port"]) == port and out["token"] == "foreign-token"
        assert board.info() == {}  # nothing was bound in this process
        published = json.loads(board.state_path().read_text(encoding="utf-8"))
        assert published["pid"] == foreign["pid"] and int(published["port"]) == port
    finally:
        listener.close()
        board.stop()


# ── 4. telemetry: the room joined to Hermes' billable counters ──────────────

_USAGE_SCHEMA = """
CREATE TABLE session_model_usage (
    session_id TEXT, model TEXT,
    input_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
    output_tokens INTEGER, reasoning_tokens INTEGER, api_call_count INTEGER,
    estimated_cost_usd REAL, first_seen REAL, last_seen REAL
)
"""


def _usage_db(path, rows):
    con = sqlite3.connect(path)
    con.execute(_USAGE_SCHEMA)
    con.executemany(
        "INSERT INTO session_model_usage VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows
    )
    con.commit()
    con.close()


def test_telemetry_joins_members_to_their_billable_counters(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    api = _dashboard_api(monkeypatch)
    bus_path = tmp_path / "t.db"
    state_db = tmp_path / "state.db"
    _usage_db(
        state_db,
        [
            (worker, "m1", 100, 300, 50, 200, 0, 2, 0.50, 1000.0, 1010.0),
            (coord, "m1", 10, 0, 0, 5, 0, 1, 0.01, 1000.0, 1002.0),
            (parent, "m2", 7, 3, 0, 4, 0, 1, 0.00, 1000.0, 1001.0),
        ],
    )
    monkeypatch.setattr(api, "_bus_db", lambda: bus_path)
    monkeypatch.setattr(api, "_state_db", lambda: state_db)

    out = api.telemetry(viewer=parent)

    assert out["ok"] is True and out["swarm_id"] == parent
    totals = out["totals"]
    # proc = pure + cached + cache_write + output, summed over the room AND the viewer
    assert totals["proc"] == (100 + 300 + 50 + 200) + (10 + 5) + (7 + 3 + 4)
    assert totals["out"] == 200 + 5 + 4
    assert totals["calls"] == 4
    assert abs(totals["cacheHitRate"] - (303 / 420)) < 1e-9
    by_session = {m["session"]: m for m in out["members"]}
    assert by_session[worker]["telemetry"]["proc"] == 650
    assert by_session[worker]["telemetry"]["models"] == ["m1"]
    assert out["primary"]["session"] == parent
    # the honesty clause: Hermes stores no per-call context size, so none is invented
    assert out["note"].startswith("context usage is not reported")


def test_telemetry_reads_without_writing_and_refuses_a_missing_store(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    api = _dashboard_api(monkeypatch)
    bus_path = tmp_path / "t.db"
    state_db = tmp_path / "state.db"
    _usage_db(state_db, [(worker, "m1", 5, 0, 0, 1, 0, 1, 0.0, 1.0, 2.0)])
    monkeypatch.setattr(api, "_bus_db", lambda: bus_path)
    monkeypatch.setattr(api, "_state_db", lambda: state_db)

    before = state_db.stat().st_mtime_ns
    assert api.telemetry(viewer=parent)["ok"] is True
    assert state_db.stat().st_mtime_ns == before  # opened mode=ro

    con = sqlite3.connect(state_db)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()
    assert tables == {"session_model_usage"}

    monkeypatch.setattr(api, "_state_db", lambda: tmp_path / "absent.db")
    missing = api.telemetry(viewer=parent)
    assert missing["ok"] is False and "absent.db not found" in missing["error"]


# ── 5. hive_read: the board without the mailbox ────────────────────────────


def test_hive_read_does_not_consume_the_mailbox(tmp_path, monkeypatch):
    """A read is a read: the cursor only moves when hive_inbox is called."""
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    posted = json.loads(
        tools.hive_post(
            {"kind": "directive", "subject": "cast then re-run", "body": "utf8mb3.", "to": "backend"},
            session_id=coord,
        )
    )
    assert posted["ok"] is True

    first = json.loads(tools.hive_inbox({}, session_id=worker))
    assert first["count"] == 1  # the mailbox delivered it and moved the cursor

    board = json.loads(tools.hive_read({}, session_id=worker))
    assert board["ok"] is True and board["count"] == 1
    assert [m["subject"] for m in board["messages"]] == ["cast then re-run"]
    assert board["viewer"]["unread"] == 0  # reading the board consumed nothing
    assert board["note"].startswith("cursor-free")

    assert json.loads(tools.hive_inbox({}, session_id=worker))["count"] == 0


def test_hive_read_pages_by_seq_and_searches(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    for i in range(5):
        assert json.loads(
            tools.hive_post(
                {"kind": "progress", "subject": f"step {i}", "body": f"row {i} touched"},
                session_id=coord,
            )
        )["ok"] is True

    page = json.loads(tools.hive_read({"limit": 2}, session_id=worker))
    assert page["count"] == 2 and page["more"] is True
    assert page["head_seq"] == 5 and page["message_count"] == 5

    rest = json.loads(tools.hive_read({"since": page["next_since"], "limit": 10}, session_id=worker))
    seqs = [m["seq"] for m in rest["messages"]]
    assert seqs == [3, 4, 5] and rest["more"] is False
    assert rest["next_since"] == 5

    found = json.loads(tools.hive_read({"query": "step 3"}, session_id=worker))
    assert found["count"] == 1 and found["messages"][0]["subject"] == "step 3"

    empty = json.loads(tools.hive_read({"query": "nothing here"}, session_id=worker))
    assert empty["ok"] is True and empty["count"] == 0 and empty["next_since"] == 0


def test_hive_read_is_room_wide_and_never_writes(tmp_path, monkeypatch):
    """One room, one owner: the board is shared, the mailbox is not."""
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(
        tools.hive_post(
            {"kind": "need_decision", "subject": "ship it?", "body": "blocked", "to": "coordinator"},
            session_id=worker,
        )
    )

    # the coordinator's board view includes the mail it was addressed
    seen = json.loads(tools.hive_read({}, session_id=coord))
    assert [m["subject"] for m in seen["messages"]] == ["ship it?"]
    assert json.loads(tools.hive_inbox({}, session_id=coord))["count"] == 1

    conn = _load("bus").connect(str(tmp_path / "t.db"))
    try:
        before = conn.execute(
            "SELECT child_session, last_read FROM cursors ORDER BY child_session"
        ).fetchall()
        assert json.loads(tools.hive_read({"limit": 200}, session_id=coord))["ok"] is True
        after = conn.execute(
            "SELECT child_session, last_read FROM cursors ORDER BY child_session"
        ).fetchall()
    finally:
        conn.close()
    assert [tuple(r) for r in before] == [tuple(r) for r in after]


# ── 6. @mentions route like `to=`, without the extra argument ──────────────


def _two_workers(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    tester = "sess-tester"
    _spawn(init, coord, tester, "tester", "verify the lane", "sa-t")
    return tools, init, parent, coord, worker, tester


def test_a_body_mention_addresses_the_member_it_names(tmp_path, monkeypatch):
    tools, init, parent, coord, worker, tester = _two_workers(tmp_path, monkeypatch)

    out = json.loads(
        tools.hive_post(
            {"kind": "finding", "subject": "schema moved", "body": "@tester the migration landed"},
            session_id=coord,
        )
    )
    assert out["ok"] is True
    assert out["mentions"] == ["tester"]
    # one addressee keeps the single-target shape: `to`, not `to_sessions`
    assert out["to"] == tester and out["message_id"]

    assert json.loads(tools.hive_inbox({}, session_id=tester))["count"] == 1
    # the sibling that was not named got nothing: a mention is not a broadcast
    assert json.loads(tools.hive_inbox({}, session_id=worker))["count"] == 0


def test_to_overrides_a_mention(tmp_path, monkeypatch):
    tools, init, parent, coord, worker, tester = _two_workers(tmp_path, monkeypatch)

    out = json.loads(
        tools.hive_post(
            {"kind": "directive", "body": "@tester ignore this - it is for backend", "to": "backend"},
            session_id=coord,
        )
    )
    assert out["ok"] is True
    assert "mentions" not in out
    assert json.loads(tools.hive_inbox({}, session_id=worker))["count"] == 1
    assert json.loads(tools.hive_inbox({}, session_id=tester))["count"] == 0


def test_two_mentions_address_two_members_in_one_post(tmp_path, monkeypatch):
    tools, init, parent, coord, worker, tester = _two_workers(tmp_path, monkeypatch)

    out = json.loads(
        tools.hive_post(
            {"kind": "directive", "body": "@backend @tester pair on the cast"},
            session_id=coord,
        )
    )
    assert out["ok"] is True
    assert sorted(out["to_sessions"]) == sorted([worker, tester])
    assert len(out["message_ids"]) == 2
    assert json.loads(tools.hive_inbox({}, session_id=worker))["count"] == 1
    assert json.loads(tools.hive_inbox({}, session_id=tester))["count"] == 1


def test_a_worker_cannot_mention_the_primary_and_an_unknown_name_refuses(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    fenced = json.loads(
        tools.hive_post({"kind": "finding", "body": "@primary look at this"}, session_id=worker)
    )
    assert fenced["ok"] is False and "does not address the primary" in fenced["error"]

    ghost = json.loads(tools.hive_post({"kind": "finding", "body": "@ghost hi"}, session_id=coord))
    assert ghost["ok"] is False and "no live member matching" in ghost["error"]
    # a refused post is not half-written
    assert json.loads(tools.hive_read({}, session_id=coord))["count"] == 0


def test_an_email_address_is_not_a_mention(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    out = json.loads(
        tools.hive_post(
            {"kind": "finding", "body": "mail mahdialmisken@gmail.com if the build breaks"},
            session_id=coord,
        )
    )
    assert out["ok"] is True
    assert "mentions" not in out  # it went to the room, not to a member called gmail.com


# ── 7. hive_close: "done" becomes a stamp someone wrote ────────────────────


def test_close_stamps_the_room_and_silences_every_wake(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    closed = json.loads(tools.hive_close({"reason": "lane landed"}, session_id=coord))
    assert closed["ok"] is True
    assert closed["closed"] is True and closed["already"] is False
    assert closed["run_status"] == "closed" and closed["closed_by"].startswith("coordinator")

    # idempotent, and the first stamp wins
    again = json.loads(tools.hive_close({}, session_id=parent))
    assert again["already"] is True and again["closed_at"] == closed["closed_at"]

    st = json.loads(tools.hive_status({}, session_id=parent))
    assert st["closed"] is True and st["run_status"] == "closed"

    # a closed wave takes no new members
    late = json.loads(tools.hive_register({"role": "worker", "goal": "late"}, session_id=coord))
    assert late["ok"] is False and "closed" in late["error"]

    # and nothing wakes anybody afterwards
    assert json.loads(
        tools.hive_post(
            {"kind": "need_decision", "subject": "one more thing", "body": "?", "to": "primary"},
            session_id=coord,
        )
    )["ok"] is True
    assert init._on_pre_llm_call(session_id=parent) is None


def test_only_the_primary_or_the_coordinator_closes(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    out = json.loads(tools.hive_close({}, session_id=worker))
    assert out["ok"] is False and "only the primary or the coordinator" in out["error"]
    assert json.loads(tools.hive_status({}, session_id=parent))["closed"] is False


def test_a_postmortem_note_still_lands_in_a_closed_room(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(tools.hive_close({}, session_id=parent))
    out = json.loads(
        tools.hive_post({"kind": "finding", "subject": "what broke", "body": "the cast"}, session_id=coord)
    )
    assert out["ok"] is True
    board = json.loads(tools.hive_read({}, session_id=parent))
    assert [m["subject"] for m in board["messages"]] == ["wave closed", "what broke"]

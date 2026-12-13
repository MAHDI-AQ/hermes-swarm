"""v27 Wave 4A / SILENT-04 — autonomous multi-round campaigns.

When every step of the current round is terminal and verified while an ``active`` campaign
exists for the scope, the outer loop must:

* converge-check the round (no open escalation, every deliverable lane verified),
* respect the cost cap and the epoch cap,
* always leave a non-empty ``morning_digest`` on the campaign row (advance *and* stop paths),
* advance to the next epoch through the same bus primitives
  ``hive_scope(action="campaign_next_epoch")`` uses (``epoch_close`` -> breakers ->
  ``epoch_start``), and never start that round when a cap/breaker says stop.

No LLM calls: the runner hook is driven directly against a temporary bus.
"""

from __future__ import annotations

import pytest

from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    yield conn
    bus.close_pooled(db)


def _scope_with_campaign(
    conn,
    *,
    scope_id: str,
    max_epochs: int = 2,
    max_cost_usd: float = 0.0,
    start_epoch: bool = True,
) -> str:
    """Open a root scope with an active bounded campaign (and its first epoch)."""
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="coord",
        tier="A",
        vision_anchor="Ship the multi-round campaign",
        scope_id=scope_id,
    )
    camp = bus.campaign_open(
        conn,
        scope_id=scope_id,
        owner_session="coord",
        goal="Ship the multi-round campaign",
        mode="bounded",
        max_epochs=max_epochs,
        max_cost_usd=max_cost_usd,
    )
    cid = str(camp["campaign_id"])
    if start_epoch:
        assert bus.epoch_start(conn, cid, scope_id=scope_id)["epoch_num"] == 1
    return cid


def _epoch_rows(conn, cid: str) -> dict[int, dict]:
    rows = conn.execute("SELECT * FROM epochs WHERE campaign_id = ? ORDER BY epoch_num ASC", (cid,)).fetchall()
    return {int(r["epoch_num"]): dict(r) for r in rows}


def test_silent04_round_advances_epoch_and_persists_morning_digest(env):
    conn = env
    sid = "sc_silent04_advance"
    cid = _scope_with_campaign(conn, scope_id=sid, max_epochs=2)

    s1 = bus.step_create(conn, sid, name="lane-a", role_profile="coder", lane_key="lane-a")
    s2 = bus.step_create(conn, sid, name="lane-b", role_profile="coder", lane_key="lane-b")
    bus.step_submit(conn, sid, s1, "coord", "done", summary="lane a landed")
    bus.step_submit(conn, sid, s2, "coord", "done", summary="lane b landed")

    # The last verified step of round 1 wakes the runner: the round converges and the campaign
    # rolls over into round 2 with no operator turn.
    res = loop_driver.on_step_completed(None, conn, sid, s2)

    assert res["action"] == "scope_digest_ready"
    advanced = res["campaign"]
    assert advanced["action"] == "campaign_round_advanced"
    assert advanced["epoch"] == 1 and advanced["next_epoch"] == 2

    camp = bus.campaign_get(conn, cid)
    assert camp["state"] == "active"
    assert int(camp["current_epoch"]) == 2
    assert str(camp["morning_digest"] or "").strip()
    assert "epoch 2" in camp["morning_digest"]

    epochs = _epoch_rows(conn, cid)
    assert epochs[1]["state"] == "passed"
    assert epochs[2]["state"] == "active"
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE scope_id = ? AND event_type = ?",
        (sid, loop_driver.CAMPAIGN_ROUND_EVENT),
    ).fetchone()[0] == 1

    # A duplicate hook call for the same terminal step (subagent_stop + hive_submit) must not
    # close round 2 and hand out a third epoch.
    dup = loop_driver.on_step_completed(None, conn, sid, s2)
    assert dup["campaign"]["action"] == "campaign_round_already_advanced"
    assert int(bus.campaign_get(conn, cid)["current_epoch"]) == 2
    assert set(_epoch_rows(conn, cid)) == {1, 2}

    # Round 2 works and converges, but max_epochs=2 means there is no round 3: the campaign stops
    # with a digest instead of starting another epoch.
    s3 = bus.step_create(conn, sid, name="lane-c", role_profile="coder", lane_key="lane-c")
    bus.step_submit(conn, sid, s3, "coord", "done", summary="lane c landed")
    stopped_res = loop_driver.on_step_completed(None, conn, sid, s3)

    stopped = stopped_res["campaign"]
    assert stopped["action"] == "campaign_round_stopped"
    assert stopped["state"] == "completed"
    assert "epoch_cap" in stopped["breakers"]

    final = bus.campaign_get(conn, cid)
    assert final["state"] == "completed"
    assert int(final["current_epoch"]) == 2
    assert final["ended_ts"]
    assert "epoch_cap" in final["morning_digest"]
    assert 3 not in _epoch_rows(conn, cid)


def test_silent04_cost_cap_pauses_with_digest_and_starts_no_next_round(env):
    conn = env
    sid = "sc_silent04_cost"
    cid = _scope_with_campaign(conn, scope_id=sid, max_epochs=5, max_cost_usd=1.0)

    # The round's spend is already booked against the campaign budget.
    bus.campaign_update(conn, cid, total_cost_usd=1.25)

    s1 = bus.step_create(conn, sid, name="lane-a", role_profile="coder", lane_key="lane-a")
    bus.step_submit(conn, sid, s1, "coord", "done", summary="lane a landed")

    res = loop_driver.on_step_completed(None, conn, sid, s1)

    stopped = res["campaign"]
    assert stopped["action"] == "campaign_round_stopped"
    assert stopped["state"] == "paused"
    assert "cost_cap" in stopped["breakers"]

    camp = bus.campaign_get(conn, cid)
    assert camp["state"] == "paused"
    assert int(camp["current_epoch"]) == 1
    assert str(camp["morning_digest"] or "").strip()
    assert "cost_cap" in camp["morning_digest"]
    assert 2 not in _epoch_rows(conn, cid)


def test_silent04_scope_without_campaign_is_unchanged(env):
    conn = env
    sid = "sc_silent04_single"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="coord", tier="A", vision_anchor="One round", scope_id=sid)
    s1 = bus.step_create(conn, sid, name="solo", role_profile="coder", lane_key="solo")
    bus.step_submit(conn, sid, s1, "coord", "done", summary="solo landed")

    res = loop_driver.on_step_completed(None, conn, sid, s1)

    assert res["action"] == "scope_digest_ready"
    assert res["digest"]
    assert "campaign" not in res
    assert bus.campaign_list(conn, scope_id=sid) == []
    assert bus.scope_get(conn, sid)["state"] == "open"
    assert conn.execute("SELECT COUNT(*) FROM epochs").fetchone()[0] == 0


def test_silent04_paused_campaign_is_not_advanced(env):
    conn = env
    sid = "sc_silent04_paused"
    cid = _scope_with_campaign(conn, scope_id=sid, max_epochs=4)
    bus.campaign_update(conn, cid, state="paused")

    s1 = bus.step_create(conn, sid, name="lane-a", role_profile="coder", lane_key="lane-a")
    bus.step_submit(conn, sid, s1, "coord", "done", summary="lane a landed")

    res = loop_driver.on_step_completed(None, conn, sid, s1)

    assert "campaign" not in res
    camp = bus.campaign_get(conn, cid)
    assert camp["state"] == "paused"
    assert int(camp["current_epoch"]) == 1
    assert not str(camp["morning_digest"] or "").strip()
    assert set(_epoch_rows(conn, cid)) == {1}


def test_silent04_unconverged_round_does_not_advance(env):
    conn = env

    # (a) A done lane that produced no evidence for its declared acceptance command is not
    #     verified, so the round has not converged: the campaign is left untouched.
    sid = "sc_silent04_unverified"
    cid = _scope_with_campaign(conn, scope_id=sid, max_epochs=3)
    s1 = bus.step_create(
        conn, sid, name="lane-a", role_profile="coder", lane_key="lane-a", evidence_cmd="pytest -q"
    )
    bus.step_submit(conn, sid, s1, "coord", "done", summary="claimed done, no evidence")

    res = loop_driver.on_step_completed(None, conn, sid, s1)

    waiting = res["campaign"]
    assert waiting["action"] == "campaign_round_waiting"
    assert "unverified" in waiting["reason"]
    camp = bus.campaign_get(conn, cid)
    assert camp["state"] == "active"
    assert int(camp["current_epoch"]) == 1
    assert not str(camp["morning_digest"] or "").strip()
    assert set(_epoch_rows(conn, cid)) == {1}

    # (b) An open escalation on a terminal lane blocks convergence for the same reason.
    sid2 = "sc_silent04_escalated"
    cid2 = _scope_with_campaign(conn, scope_id=sid2, max_epochs=3)
    s2 = bus.step_create(conn, sid2, name="lane-b", role_profile="coder", lane_key="lane-b")
    bus.step_submit(conn, sid2, s2, "coord", "done", summary="lane b landed")
    bus.escalation_open(conn, sid2, step_id=s2, asked_by="coord", question="Which schema wins?")
    steps = loop_driver._steps_in_scope(conn, sid2)

    assert "open escalation" in loop_driver._campaign_round_gap(conn, sid2, steps)
    direct = loop_driver._campaign_round_complete(None, conn, bus.scope_get(conn, sid2), steps)
    assert direct["action"] == "campaign_round_waiting"
    camp2 = bus.campaign_get(conn, cid2)
    assert int(camp2["current_epoch"]) == 1
    assert set(_epoch_rows(conn, cid2)) == {1}

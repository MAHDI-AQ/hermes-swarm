"""One room-scoped clock for ``/replay``: messages and events share a single cut.

The bus keeps two independent counters: ``messages.board_seq`` is per root swarm
(1..N, monotonic per room) while ``events.seq`` is DB-global (every room's events
share one sequence). Applying a caller's ``seq`` to both columns made a replay at
``seq=3`` return messages whose producing events were numbered 6 and 7 - or made
the cut move when an *unrelated* room appended events (API-08).

This module fixes the cut without a schema change:

* ``seq`` means the requested room's per-root **board clock** (``messages.board_seq``),
  the same clock ``/state`` shows and ``/say`` returns.
* Events are numbered per room too, by their own ``seq`` rank inside the room, so
  another room's writes never consume positions in this room's window.
* Both tables are then bounded by a single ``cutoff_ts``: the latest timestamp among
  everything the cut admits. Events up to that instant are included, which is
  exactly "every message's producing event is present, and nothing from the future".

``cutoff_ts`` is what fork uses (``fork_scope_from_seq`` seeds facts and
``git_base_sha`` by ``created_ts <= cutoff_ts``), so a counterfactual is seeded from
one instant instead of two mismatched counters.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ._ref import bus_ref as _b

#: Tolerance for float timestamps written by different call sites.
_TS_EPS = 1e-6


def board_seq_expr() -> str:
    """SQL expression for a message's room clock (legacy rows fall back to ``id``)."""
    return "COALESCE(NULLIF(board_seq, 0), id)"


def room_event_rows(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    """Every event of *this* room in ``seq`` order, with a 1-based ``room_seq`` rank."""
    rows = conn.execute(
        "SELECT * FROM events WHERE scope_id=? ORDER BY seq ASC",
        (scope_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for idx, r in enumerate(rows, start=1):
        d = dict(r)
        d["room_seq"] = idx
        d["payload"] = _b._parse_meta(d.get("payload_json"))
        out.append(d)
    return out


def _event_ts(ev: dict[str, Any]) -> float:
    try:
        return float(ev.get("ts") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def replay_state_at_seq(conn: sqlite3.Connection, scope_id: str, at_seq: int) -> dict[str, Any]:
    """Reconstruct messages, steps, facts, events, and git_tree_sha at ``at_seq``.

    The cut is expressed once, as ``cutoff_ts``, and applied to both tables.
    """
    sc = _b.scope_get(conn, scope_id)
    if sc is None:
        return {"ok": False, "error": f"no such scope {scope_id!r}", "error_code": "scope_not_found"}

    seq_cap = max(0, int(at_seq or 0))
    bseq = board_seq_expr()
    msg_rows = [
        dict(r)
        for r in conn.execute(
            f"SELECT * FROM messages WHERE scope_id=? AND {bseq}<=? ORDER BY {bseq} ASC, id ASC",
            (scope_id, seq_cap),
        ).fetchall()
    ]

    events_all = room_event_rows(conn, scope_id)
    admitted_events = [ev for ev in events_all if int(ev["room_seq"]) <= seq_cap]

    ts_candidates = [_event_ts(ev) for ev in admitted_events]
    for m in msg_rows:
        try:
            ts_candidates.append(float(m.get("ts") or 0.0))
        except (TypeError, ValueError):
            continue
    ts_candidates = [t for t in ts_candidates if t > 0.0]
    # Nothing admitted (``seq <= 0`` or an empty room) means nothing has happened yet on
    # this room's clock: the cut is the epoch, so no event, step, fact or git sha leaks in.
    cutoff_ts = max(ts_candidates) if ts_candidates else 0.0

    # Same cut for events: everything at or before the instant the board reached.
    ev_rows = [
        {k: v for k, v in ev.items() if k != "room_seq"}
        for ev in events_all
        if int(ev["room_seq"]) <= seq_cap or _event_ts(ev) <= cutoff_ts + _TS_EPS
    ]

    step_rows: list[dict[str, Any]] = []
    for r in conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall():
        d = dict(r)
        st_ts = float(d.get("started_ts") or 0.0)
        if st_ts and st_ts > cutoff_ts + _TS_EPS:
            continue
        if d.get("ended_ts") and float(d["ended_ts"]) > cutoff_ts + _TS_EPS:
            d["status"] = "active"
            d["ended_ts"] = None
        step_rows.append(d)

    fact_rows: list[dict[str, Any]] = []
    seen_fkeys: set[str] = set()
    for r in conn.execute(
        "SELECT * FROM facts WHERE scope_id=? AND created_ts<=? AND status IN ('active', 'verified', 'superseded') "
        "ORDER BY id DESC",
        (scope_id, cutoff_ts + _TS_EPS),
    ).fetchall():
        fk = str(r["key"] or "").strip().lower()
        if fk in seen_fkeys:
            continue
        seen_fkeys.add(fk)
        fact_rows.append(_b._format_fact(r))
    fact_rows.reverse()

    art_row = conn.execute(
        "SELECT git_tree_sha FROM artifacts WHERE scope_id=? AND created_ts<=? AND git_tree_sha!='' "
        "ORDER BY id DESC LIMIT 1",
        (scope_id, cutoff_ts + _TS_EPS),
    ).fetchone()
    git_sha = str(art_row["git_tree_sha"]) if art_row is not None else ""
    if not git_sha:
        for s in reversed(step_rows):
            if str(s.get("git_base_sha") or "").strip():
                git_sha = str(s["git_base_sha"]).strip()
                break

    member_rows: list[dict[str, Any]] = []
    for r in conn.execute(
        "SELECT * FROM roster WHERE scope_id=? ORDER BY started_ts ASC",
        (scope_id,),
    ).fetchall():
        md = dict(r)
        m_start = float(md.get("started_ts") or 0.0)
        if m_start and m_start > cutoff_ts + _TS_EPS:
            continue
        if cutoff_ts <= 0.0 and not m_start:
            continue
        m_stop = md.get("stopped_ts")
        if m_stop is not None and float(m_stop) > cutoff_ts + _TS_EPS:
            md["state"] = "active"
            md["stopped_ts"] = None
        member_rows.append(md)

    event_seqs = [int(ev["seq"]) for ev in ev_rows if ev.get("seq") is not None]
    return {
        "ok": True,
        "scope_id": scope_id,
        "at_seq": seq_cap,
        "seq_clock": "board_seq",
        "event_clock": "room_seq",
        "event_boundary_seq": max(event_seqs) if event_seqs else 0,
        "events_total": len(events_all),
        "messages_total": len(msg_rows),
        "cutoff_ts": cutoff_ts,
        "git_tree_sha": git_sha,
        "messages": msg_rows,
        "members": member_rows,
        "steps": step_rows,
        "facts": fact_rows,
        "events": ev_rows,
    }

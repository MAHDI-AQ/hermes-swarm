"""Open Bounty Board — parallel strategy racing with instant sibling cancellation (Wave 28.8).

A tough search or falsification target opens a *bounty*: 2-4 diverse read-only strategy steps
(``direct_scan``, ``symbol_search``, ``dependency_trace``, ``falsification_probe``) race in the
same ``race_group``. The first verified proof wins; every redundant sibling is cancelled in the
same call by marking its step ``skipped`` and publishing a protected ``step.cancelled`` /
``bounty.cancelled`` event on ``EVENT_HUB`` so live watchers and runners stop immediately.
"""
from __future__ import annotations

import contextlib
import json
import re
import sys
import threading
import time
from typing import Any, Callable

#: Diverse read-only strategies a bounty can race (2-4 selected per bounty).
BOUNTY_STRATEGIES: tuple[str, ...] = (
    "direct_scan",
    "symbol_search",
    "dependency_trace",
    "falsification_probe",
)

_STRATEGY_PROMPTS: dict[str, str] = {
    "direct_scan": "Walk the target files breadth-first and report exact path:line proof.",
    "symbol_search": "Search symbols/headings and names using the Shared Turn-0 Context Pack symbol map.",
    "dependency_trace": "Trace callers/callees and imports around the target to prove the causal path.",
    "falsification_probe": "Try to falsify the hypothesis with a minimal counter-example or failing check.",
}

_STRATEGY_ROLES: dict[str, str] = {
    "direct_scan": "researcher",
    "symbol_search": "librarian",
    "dependency_trace": "analyst",
    "falsification_probe": "critic",
}

_TERMINAL = ("done", "skipped", "failed", "cancelled")
_CANCELLERS: dict[str, Callable[..., Any]] = {}
_LOCK = threading.RLock()


def _bus_mod() -> Any:
    for mod in list(sys.modules.values()):
        name = str(getattr(mod, "__name__", "") or "")
        if name.endswith(".bus") or name == "bus":
            if hasattr(mod, "step_create") and hasattr(mod, "step_siblings_in_race_group"):
                return mod
    try:
        from .. import bus as _b  # type: ignore[import-not-found]

        return _b
    except Exception:
        pass
    try:
        import bus as _b  # type: ignore[no-redef]

        return _b
    except Exception:
        return None


def _event_hub() -> Any:
    try:
        from ..event_hub import EVENT_HUB as hub  # type: ignore[import-not-found]

        return hub
    except Exception:
        pass
    try:
        from event_hub import EVENT_HUB as hub  # type: ignore[no-redef]

        return hub
    except Exception:
        pass
    for mod in list(sys.modules.values()):
        name = str(getattr(mod, "__name__", "") or "")
        if name.endswith("event_hub") and hasattr(mod, "EVENT_HUB"):
            return mod.EVENT_HUB
    return None


def _now() -> float:
    bus_m = _bus_mod()
    if bus_m is not None:
        with contextlib.suppress(Exception):
            return float(bus_m._now())
    return time.time()


def _run_immediate(conn: Any, fn: Callable[[], Any]) -> Any:
    bus_m = _bus_mod()
    if bus_m is not None:
        with contextlib.suppress(Exception):
            return bus_m._run_immediate(conn, fn)
    try:
        out = fn()
        conn.commit()
        return out
    except Exception:
        with contextlib.suppress(Exception):
            conn.rollback()
        raise


def _slug(text: Any, fallback: str = "target") -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(text or "").strip().lower()).strip("-._")
    return (s or fallback)[:32]


def _kv_key(scope_id: str, bounty_id: str) -> str:
    return f"bounty:{scope_id}:{bounty_id}"


def _kv_put(conn: Any, scope_id: str, bounty_id: str, record: dict[str, Any]) -> None:
    payload = json.dumps(record, ensure_ascii=False)
    now = _now()

    def _op() -> None:
        with contextlib.suppress(Exception):
            conn.execute(
                "INSERT INTO runtime_kv(scope_id, key, value_json, updated_ts) VALUES(?, ?, ?, ?)"
                " ON CONFLICT(scope_id, key) DO UPDATE SET value_json=excluded.value_json, updated_ts=excluded.updated_ts",
                (str(scope_id), _kv_key(scope_id, bounty_id), payload, now),
            )

    _run_immediate(conn, _op)


def _kv_get(conn: Any, scope_id: str, bounty_id: str) -> dict[str, Any]:
    try:
        row = conn.execute(
            "SELECT value_json FROM runtime_kv WHERE scope_id=? AND key=?",
            (str(scope_id), _kv_key(scope_id, bounty_id)),
        ).fetchone()
    except Exception:
        return {}
    if row is None:
        return {}
    try:
        val = json.loads(row[0] if not hasattr(row, "keys") else row["value_json"])
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _kv_list(conn: Any, scope_id: str) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT key, value_json FROM runtime_kv WHERE scope_id=? AND key LIKE 'bounty:%' ORDER BY key ASC",
            (str(scope_id),),
        ).fetchall()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        raw = r[1] if not hasattr(r, "keys") else r["value_json"]
        try:
            val = json.loads(raw)
            if isinstance(val, dict):
                out.append(val)
        except Exception:
            continue
    return out


def register_bounty_canceller(scope_id: str, fn: Callable[..., Any] | None) -> None:
    """Register a runtime canceller called instantly for every redundant sibling of *scope_id*."""
    with _LOCK:
        if fn is None:
            _CANCELLERS.pop(str(scope_id), None)
        else:
            _CANCELLERS[str(scope_id)] = fn


def _publish(hub: Any, event_type: str, *, scope_id: str, root_swarm_id: str = "", session_id: str = "", payload: dict[str, Any]) -> int:
    if hub is None:
        return 0
    with contextlib.suppress(Exception):
        return int(
            hub.publish(
                event_type,
                root_swarm_id=str(root_swarm_id or ""),
                scope_id=str(scope_id or ""),
                session_id=str(session_id or ""),
                payload=dict(payload),
            )
            or 0
        )
    return 0


def _root_for(conn: Any, scope_id: str) -> str:
    with contextlib.suppress(Exception):
        row = conn.execute("SELECT root_swarm_id FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
        if row is not None:
            return str(row[0] if not hasattr(row, "keys") else row["root_swarm_id"] or scope_id)
    return scope_id


def open_bounty(
    conn: Any,
    scope_id: str,
    target: str,
    *,
    strategies: list[str] | tuple[str, ...] | None = None,
    created_by: str = "",
    evidence_cmd: str = "",
    title: str = "",
    max_racers: int = 4,
    work_packet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Open an Open Bounty: create 2-4 diverse read-only racing strategy steps."""
    sid = str(scope_id or "").strip()
    tgt = str(target or "").strip()
    if not sid or not tgt:
        return {"ok": False, "error": "scope_id and target are required"}
    bus_m = _bus_mod()
    if bus_m is None:
        return {"ok": False, "error": "swarm bus unavailable"}
    try:
        scope = bus_m.scope_get(conn, sid)
    except Exception:
        scope = None
    if not scope:
        return {"ok": False, "error": f"scope {sid!r} not found"}
    picks: list[str] = []
    for raw in (strategies or BOUNTY_STRATEGIES):
        st = str(raw or "").strip().lower().replace("-", "_")
        if st in BOUNTY_STRATEGIES and st not in picks:
            picks.append(st)
    if not picks:
        picks = list(BOUNTY_STRATEGIES[:3])
    limit = max(2, min(4, int(max_racers or 4)))
    if len(picks) > limit:
        picks = picks[:limit]
    while len(picks) < 2:
        for st in BOUNTY_STRATEGIES:
            if st not in picks:
                picks.append(st)
            if len(picks) >= 2:
                break
    existing = _kv_list(conn, sid)
    bounty_id = f"{_slug(tgt)}-{len(existing) + 1}"
    race_group = f"bounty:{bounty_id}"
    base_pkt = dict(work_packet or {})
    steps: list[dict[str, Any]] = []
    for st in picks:
        role = _STRATEGY_ROLES.get(st, "researcher")
        objective = (
            f"Open Bounty {bounty_id}: {tgt}. Strategy={st}. {_STRATEGY_PROMPTS.get(st, '')} "
            "Read-only: report a concrete proof (path:line + evidence) via hive_submit(outcome='done')."
        )
        pkt = {
            **base_pkt,
            "objective": objective,
            "read_only": True,
            "race_group": race_group,
            "bounty_id": bounty_id,
            "bounty_strategy": st,
            "target": tgt,
            "workstream": str(base_pkt.get("workstream") or "bounty"),
        }
        try:
            step_id = int(
                bus_m.step_create(
                    conn,
                    sid,
                    name=objective[:80],
                    role_profile=role,
                    work_packet=pkt,
                    race_group=race_group,
                    lane_key=f"{bounty_id}-{st}",
                    evidence_cmd=str(evidence_cmd or ""),
                )
                or 0
            )
        except Exception as exc:
            return {"ok": False, "error": f"failed to create bounty step: {exc}", "bounty_id": bounty_id}
        steps.append(
            {
                "step_id": step_id,
                "strategy": st,
                "role": role,
                "read_only": True,
                "lane_key": f"{bounty_id}-{st}",
                "status": "pending",
            }
        )
    record = {
        "v": 1,
        "bounty_id": bounty_id,
        "race_group": race_group,
        "scope_id": sid,
        "target": tgt,
        "title": str(title or tgt)[:160],
        "strategies": picks,
        "steps": steps,
        "racer_count": len(steps),
        "created_by": str(created_by or ""),
        "state": "open",
        "winner_step_id": 0,
        "proof": "",
        "created_ts": _now(),
        "closed_ts": 0.0,
    }
    _kv_put(conn, sid, bounty_id, record)
    hub = _event_hub()
    _publish(
        hub,
        "bounty.opened",
        scope_id=sid,
        root_swarm_id=_root_for(conn, sid),
        payload={"scope_id": sid, "bounty_id": bounty_id, "race_group": race_group, "strategies": picks, "steps": steps},
    )
    return {"ok": True, **record}


def bounty_state(conn: Any, scope_id: str, bounty_id: str) -> dict[str, Any]:
    """Current bounty state, merging live step statuses from the bus."""
    rec = _kv_get(conn, scope_id, bounty_id)
    if not rec:
        return {"ok": False, "error": "bounty_not_found", "bounty_id": bounty_id, "scope_id": scope_id}
    live: dict[int, dict[str, Any]] = {}
    with contextlib.suppress(Exception):
        for row in conn.execute(
            "SELECT step_id, status, child_session, lane_key FROM steps WHERE scope_id=? AND race_group=?",
            (scope_id, rec.get("race_group") or ""),
        ).fetchall():
            d = dict(row) if hasattr(row, "keys") else {"step_id": row[0], "status": row[1], "child_session": row[2], "lane_key": row[3]}
            live[int(d.get("step_id") or 0)] = d
    steps = []
    for s in rec.get("steps") or []:
        sid_step = int((s or {}).get("step_id") or 0)
        cur = live.get(sid_step) or {}
        steps.append({**s, "status": str(cur.get("status") or s.get("status") or "pending"), "child_session": str(cur.get("child_session") or "")})
    return {"ok": True, **rec, "steps": steps, "live": bool(steps)}


def bounty_board(conn: Any, scope_id: str, *, state: str = "") -> list[dict[str, Any]]:
    """All bounties for one scope (deterministic order)."""
    out: list[dict[str, Any]] = []
    for rec in _kv_list(conn, str(scope_id or "")):
        if state and str(rec.get("state") or "") != state:
            continue
        with contextlib.suppress(Exception):
            st = bounty_state(conn, scope_id, str(rec.get("bounty_id") or ""))
            out.append(st if st.get("ok") else rec)
            continue
        out.append(rec)
    out.sort(key=lambda r: str(r.get("bounty_id") or ""))
    return out


def _set_step_status(conn: Any, scope_id: str, step_id: int, status: str) -> bool:
    bus_m = _bus_mod()
    if bus_m is not None:
        fn = getattr(bus_m, "step_mark_done", None)
        if callable(fn):
            try:
                fn(conn, scope_id, int(step_id), status=status)
                return True
            except Exception:
                pass
    now = _now()

    def _op() -> None:
        conn.execute(
            "UPDATE steps SET status=?, ended_ts=COALESCE(ended_ts, ?) WHERE scope_id=? AND step_id=?",
            (str(status), now, str(scope_id), int(step_id)),
        )

    with contextlib.suppress(Exception):
        _run_immediate(conn, _op)
        return True
    return False


def claim_bounty_proof(
    conn: Any,
    scope_id: str,
    bounty_id: str,
    step_id: int,
    proof: str = "",
    *,
    verified: bool = True,
    evidence: str = "",
    by_session: str = "",
    artifact_id: int = 0,
    canceller: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """First verified proof wins; every redundant sibling is cancelled immediately."""
    sid = str(scope_id or "").strip()
    rec = _kv_get(conn, sid, bounty_id)
    if not rec:
        return {"ok": False, "error": "bounty_not_found", "bounty_id": bounty_id, "scope_id": sid}
    if str(rec.get("state") or "") in ("won", "closed"):
        return {
            "ok": True,
            "bounty_id": bounty_id,
            "state": rec.get("state"),
            "already_closed": True,
            "winner_step_id": int(rec.get("winner_step_id") or 0),
            "cancelled": [],
            "cancelled_count": 0,
        }
    win_sid = int(step_id or 0)
    step_ids = {int((s or {}).get("step_id") or 0) for s in (rec.get("steps") or [])}
    if win_sid and step_ids and win_sid not in step_ids:
        return {"ok": False, "error": "step_not_in_bounty", "bounty_id": bounty_id, "step_id": win_sid}
    if not verified:
        rec["last_unverified_attempt"] = {"step_id": win_sid, "proof": str(proof)[:1000], "ts": _now()}
        _kv_put(conn, sid, bounty_id, rec)
        return {"ok": True, "bounty_id": bounty_id, "accepted": False, "state": "open", "winner_step_id": 0, "cancelled": []}

    race_group = str(rec.get("race_group") or f"bounty:{bounty_id}")
    hub = _event_hub()
    root_id = _root_for(conn, sid)
    cancelled: list[dict[str, Any]] = []
    # 1. Winner → done (except when a proof is recorded for a step that is already done).
    _set_step_status(conn, sid, win_sid, "done")
    # 2. Every non-terminal sibling → skipped + instant cancellation event.
    siblings: list[dict[str, Any]] = []
    bus_m = _bus_mod()
    if bus_m is not None and callable(getattr(bus_m, "step_siblings_in_race_group", None)):
        with contextlib.suppress(Exception):
            siblings = list(bus_m.step_siblings_in_race_group(conn, sid, race_group, exclude_step_id=win_sid) or [])
    if not siblings:
        with contextlib.suppress(Exception):
            for row in conn.execute(
                "SELECT step_id, status, child_session, lane_key, work_packet_json FROM steps WHERE scope_id=? AND race_group=? AND step_id!=?",
                (sid, race_group, win_sid),
            ).fetchall():
                siblings.append(dict(row) if hasattr(row, "keys") else {"step_id": row[0], "status": row[1], "child_session": row[2], "lane_key": row[3]})
    fn = canceller or _CANCELLERS.get(sid)
    events_sent = 0
    for sib in siblings:
        sib_sid = int((sib or {}).get("step_id") or 0)
        st = str((sib or {}).get("status") or "").lower()
        if not sib_sid or st in _TERMINAL:
            continue
        sib_cs = str((sib or {}).get("child_session") or "").strip()
        pkt_raw = (sib or {}).get("work_packet_json") or ""
        sib_strategy = ""
        with contextlib.suppress(Exception):
            pkt = json.loads(pkt_raw) if isinstance(pkt_raw, str) and pkt_raw.strip() else {}
            sib_strategy = str(pkt.get("bounty_strategy") or "")
        _set_step_status(conn, sid, sib_sid, "skipped")
        item = {
            "step_id": sib_sid,
            "child_session": sib_cs,
            "strategy": sib_strategy,
            "lane_key": str((sib or {}).get("lane_key") or ""),
            "reason": f"lost bounty {bounty_id} to step #{win_sid}",
        }
        cancelled.append(item)
        payload = {
            "scope_id": sid,
            "bounty_id": bounty_id,
            "race_group": race_group,
            "winner_step_id": win_sid,
            "cancelled_step_id": sib_sid,
            "child_session": sib_cs,
            "strategy": sib_strategy,
            "reason": item["reason"],
        }
        # Protected `step.` prefix wakes SSE/WS sync subscribers immediately; `bounty.cancelled`
        # is the semantic signal dedicated consumers subscribe to.
        events_sent += 1 if _publish(hub, "step.cancelled", scope_id=sid, root_swarm_id=root_id, session_id=sib_cs, payload=payload) else 0
        _publish(hub, "bounty.cancelled", scope_id=sid, root_swarm_id=root_id, session_id=sib_cs, payload=payload)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(sid, sib_cs, item)
    rec.update(
        {
            "state": "won",
            "winner_step_id": win_sid,
            "proof": str(proof)[:4000],
            "evidence": str(evidence)[:2000],
            "artifact_id": int(artifact_id or 0),
            "won_by_session": str(by_session or ""),
            "cancelled": cancelled,
            "cancelled_count": len(cancelled),
            "closed_ts": _now(),
        }
    )
    _kv_put(conn, sid, bounty_id, rec)
    _publish(
        hub,
        "bounty.won",
        scope_id=sid,
        root_swarm_id=root_id,
        session_id=str(by_session or ""),
        payload={
            "scope_id": sid,
            "bounty_id": bounty_id,
            "race_group": race_group,
            "winner_step_id": win_sid,
            "cancelled_step_ids": [c["step_id"] for c in cancelled],
            "cancelled_count": len(cancelled),
            "proof": str(proof)[:500],
        },
    )
    return {
        "ok": True,
        "accepted": True,
        "bounty_id": bounty_id,
        "race_group": race_group,
        "state": "won",
        "winner_step_id": win_sid,
        "proof": str(proof)[:4000],
        "cancelled": cancelled,
        "cancelled_count": len(cancelled),
        "instant": True,
        "events_published": events_sent,
    }


def bounty_on_step_completed(
    conn: Any,
    scope_id: str,
    step_id: int,
    race_group: str = "",
    *,
    proof: str = "",
    canceller: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Runner hook: if *step_id* belongs to an open bounty, settle it and cancel siblings."""
    rg = str(race_group or "").strip()
    if not rg:
        with contextlib.suppress(Exception):
            row = conn.execute("SELECT race_group FROM steps WHERE scope_id=? AND step_id=?", (scope_id, int(step_id))).fetchone()
            if row is not None:
                rg = str(row[0] or "")
    if not rg.startswith("bounty:"):
        return {"ok": True, "bounty": False}
    bounty_id = rg.split("bounty:", 1)[1].strip()
    rec = _kv_get(conn, scope_id, bounty_id)
    if not rec:
        return {"ok": True, "bounty": False}
    if str(rec.get("state") or "") != "open":
        return {"ok": True, "bounty": True, "already_closed": True, "bounty_id": bounty_id}
    res = claim_bounty_proof(conn, scope_id, bounty_id, int(step_id), proof, canceller=canceller)
    return {"ok": bool(res.get("ok")), "bounty": True, **res}


__all__ = [
    "BOUNTY_STRATEGIES",
    "bounty_board",
    "bounty_on_step_completed",
    "bounty_state",
    "claim_bounty_proof",
    "open_bounty",
    "race_bounty",
    "register_bounty_canceller",
    "submit_bounty_proof",
]

#: Convenience aliases.
race_bounty = open_bounty
submit_bounty_proof = claim_bounty_proof

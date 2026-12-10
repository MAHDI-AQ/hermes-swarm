"""Lazy legacy v6 -> v7/v8 SQLite table migration helpers (loaded only when user_version < 7 or v6 tables exist)."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

LEGACY_TABLES: tuple[str, ...] = (
    "counters", "wakes", "acked", "threads", "notes", "escalations", "slots", "swarms", "members",
)
SHARED_TABLES: tuple[str, ...] = ("steps", "roster", "messages", "cursors", "claims", "artifacts", "events")
_STEP_STATUSES = frozenset({"pending", "active", "waiting", "done", "failed", "blocked", "skipped"})
_ROSTER_STATES = frozenset({"spawning", "active", "waiting", "idle", "sleeping", "error", "retired"})
_DONE_WORDS = frozenset({"done", "completed", "complete", "ok", "success", "passed"})
_KEEP_KINDS = frozenset({"need_decision", "verdict", "steer"})
_ART_MAP = {
    "context_pack": "context_pack",
    "plan": "context_pack",
    "hypothesis": "hypothesis",
    "verdict": "verdict",
    "evidence": "evidence",
    "scope_digest": "scope_digest",
    "handoff": "scope_digest",
}


def _cols(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def _objects(conn: sqlite3.Connection) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {"table": set(), "view": set(), "trigger": set()}
    for kind, name in conn.execute("SELECT type, name FROM sqlite_master"):
        if kind in out:
            out[kind].add(name)
    return out


def _fetch_all(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    cur = conn.execute(f'SELECT * FROM "{table}"')
    cols = [d[0] for d in (cur.description or ())]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _migrate_swarms_and_slots(conn: sqlite3.Connection, tables: set[str]) -> None:
    notes_by: dict[str, dict[str, str]] = {}
    handoffs: dict[str, str] = {}
    if "notes" in tables:
        for r in _fetch_all(conn, "notes"):
            sid, key, val = str(r.get("swarm_id") or ""), str(r.get("key") or ""), str(r.get("value") or "")
            if key == "handoff":
                handoffs[sid] = val
            else:
                notes_by.setdefault(sid, {})[key] = val
    threads_by: dict[str, list[dict[str, Any]]] = {}
    if "threads" in tables:
        for r in _fetch_all(conn, "threads"):
            threads_by.setdefault(str(r.get("swarm_id") or ""), []).append(
                {
                    "id": r.get("thread_id") or "",
                    "title": r.get("title") or "",
                    "owner": r.get("owner") or "",
                    "state": r.get("state") or "",
                }
            )
    if "swarms" in tables:
        for r in _fetch_all(conn, "swarms"):
            sid = str(r["swarm_id"])
            goal, acc, tmpl = str(r.get("goal") or ""), str(r.get("acceptance") or ""), str(r.get("template") or "")
            vision = json.dumps({"goal": goal, "acceptance": acc}, ensure_ascii=False) if (goal or acc) else "{}"
            plan: dict[str, Any] = {}
            if tmpl and tmpl != "auto":
                plan["template"] = tmpl
            if threads_by.get(sid):
                plan["threads"] = threads_by[sid]
            if notes_by.get(sid):
                plan["notes"] = notes_by[sid]
            summary = (
                str(r.get("summary") or "")
                or handoffs.get(sid)
                or (f"migrated {len(notes_by[sid])} v6 notes" if notes_by.get(sid) else "")
            )
            closed_ts = r.get("closed_ts")
            conn.execute(
                "INSERT OR IGNORE INTO scopes(scope_id, root_swarm_id, parent_scope_id, parent_step_id,"
                " scope_path, depth, owner_session, tier, vision_anchor_json, plan_json, loop_spec_json,"
                " max_members, state, created_ts, closed_ts, closed_by, summary)"
                " VALUES(?, ?, ?, NULL, '/', 0, ?, ?, ?, ?, '{}', ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    str(r.get("root_swarm_id") or sid),
                    (r.get("parent_swarm_id") or None),
                    str(r.get("owner_session") or r.get("parent_session") or ""),
                    str(r.get("tier") or "B"),
                    vision,
                    json.dumps(plan, ensure_ascii=False) if plan else "{}",
                    int(r.get("max_members") or 0),
                    "closed" if closed_ts else "open",
                    float(r.get("created_ts") or 0.0),
                    closed_ts,
                    r.get("closed_by"),
                    summary,
                ),
            )
    if "slots" in tables:
        for r in _fetch_all(conn, "slots"):
            if r.get("slot_id") is None or not str(r["slot_id"]).isdigit():
                continue
            raw = str(r.get("status") or "pending").strip().lower()
            status = "failed" if raw == "departed" else (raw if raw in _STEP_STATUSES else "pending")
            dep = int(r.get("depends_on") or 0)
            pkt = {"objective": str(r.get("goal") or ""), "brief": str(r.get("brief") or "")}
            for k in ("outputs", "gate"):
                if r.get(k):
                    pkt[k] = str(r[k])
            conn.execute(
                "INSERT OR IGNORE INTO steps(step_id, scope_id, name, role_profile, kind, status, attempt,"
                " max_attempts, depends_on_json, work_packet_json, requires_verdict, evidence_cmd, git_base_sha,"
                " child_session, subagent_id, lane_key, started_ts, ended_ts, escalation_json)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, 2, ?, ?, 0, '', '', ?, NULL, ?, ?, ?, NULL)",
                (
                    int(r["slot_id"]),
                    str(r["swarm_id"]),
                    str(r.get("role") or ""),
                    str(r.get("role_kind") or "").strip() or "coder",
                    str(r.get("kind") or "lane"),
                    status,
                    max(1, int(r.get("attempt") or 1)),
                    json.dumps([dep]) if dep > 0 else "[]",
                    json.dumps(pkt, ensure_ascii=False),
                    r.get("child_session"),
                    r.get("lane_key"),
                    r.get("started_ts") if r.get("started_ts") is not None else r.get("claimed_ts"),
                    r.get("ended_ts"),
                ),
            )
    if "_v6_steps" in tables:
        for r in _fetch_all(conn, "_v6_steps"):
            raw = str(r.get("status") or "pending").strip().lower()
            status = (
                "pending"
                if raw == "ready"
                else ("failed" if raw == "departed" else (raw if raw in _STEP_STATUSES else "pending"))
            )
            conn.execute(
                "INSERT OR IGNORE INTO steps(step_id, scope_id, name, role_profile, kind, status, attempt,"
                " max_attempts, depends_on_json, work_packet_json, requires_verdict, evidence_cmd, git_base_sha,"
                " child_session, subagent_id, lane_key, started_ts, ended_ts, escalation_json)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(r["step_id"]),
                    str(r.get("scope_id") or r.get("swarm_id") or ""),
                    str(r.get("name") or ""),
                    str(r.get("role_profile") or r.get("role") or "coder"),
                    str(r.get("kind") or "lane"),
                    status,
                    max(1, int(r.get("attempt") or 1)),
                    max(1, int(r.get("max_attempts") or 2)),
                    str(r.get("depends_on_json") or "[]"),
                    str(r.get("work_packet_json") or "{}"),
                    int(r.get("requires_verdict") or 0),
                    str(r.get("evidence_cmd") or ""),
                    str(r.get("git_base_sha") or ""),
                    r.get("child_session") or r.get("assigned_session") or None,
                    r.get("subagent_id") or None,
                    r.get("lane_key") or None,
                    r.get("started_ts") or r.get("created_ts"),
                    r.get("ended_ts"),
                    r.get("escalation_json"),
                ),
            )


def _migrate_rest(
    conn: sqlite3.Connection,
    tables: set[str],
    normalize_claim_fn: Callable[[str], str],
) -> None:
    if "_v6_roster" in tables or "members" in tables:
        src_r = "_v6_roster" if "_v6_roster" in tables else "members"
        for r in _fetch_all(conn, src_r):
            sid = str(r.get("swarm_id") or r.get("scope_id") or "")
            rs, st = str(r.get("state") or "").strip().lower(), str(r.get("status") or "").strip().lower()
            state = (
                rs
                if rs in _ROSTER_STATES
                else ("retired" if st == "departed" else ("idle" if st in _DONE_WORDS else "active"))
            )
            conn.execute(
                "INSERT OR IGNORE INTO roster(scope_id, child_session, subagent_id, role_name, role_profile,"
                " parent_session, model, provider, worktree_path, ephemeral, state, channels, started_ts, last_seen_ts, stopped_ts)"
                " VALUES(?, ?, ?, ?, ?, ?, '', '', '', 0, ?, ?, ?, ?, ?)",
                (
                    sid,
                    str(r.get("child_session") or r.get("session_id") or ""),
                    r.get("child_subagent") or r.get("subagent_id"),
                    str(r.get("role_name") or r.get("role") or r.get("name") or ""),
                    str(r.get("role_profile") or r.get("role_kind") or r.get("role") or "").strip() or "coder",
                    str(r.get("parent_session") or ""),
                    state,
                    str(r.get("channels") or "*"),
                    float(r.get("started_ts") or r.get("last_seen_ts") or 0.0),
                    r.get("last_seen_ts"),
                    r.get("stopped_ts") or r.get("retired_ts"),
                ),
            )
    acked_ts = {
        (
            str(a.get("swarm_id") or a.get("scope_id") or ""),
            str(a.get("child_session") or a.get("session_id") or ""),
            int(a["seq"]),
        ): float(a["ts"])
        for a in (_fetch_all(conn, "acked") if "acked" in tables else ())
    }
    if "_v6_messages" in tables:
        for r in _fetch_all(conn, "_v6_messages"):
            rk = str(r.get("kind") or "info").strip().lower()
            kind = rk if rk in _KEEP_KINDS else "info"
            subj, body = str(r.get("subject") or "").strip(), str(r.get("body") or "")
            if subj and not body.startswith(f"[{subj}]"):
                body = f"[{subj}] {body}" if body else f"[{subj}]"
            sid, to_s, mid = (
                str(r.get("swarm_id") or r.get("scope_id") or ""),
                r.get("to_child") or r.get("to_session"),
                int(r.get("id") or r.get("seq") or 0),
            )
            conn.execute(
                "INSERT OR IGNORE INTO messages(id, scope_id, sender_session, sender_name, kind, body,"
                " to_session, channel, verdict_of_step, verdict_of_attempt, steer_delivered_ts, ts)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    mid,
                    sid,
                    str(r.get("sender_session") or ""),
                    str(r.get("sender") or r.get("sender_name") or ""),
                    kind,
                    body,
                    to_s,
                    str(r.get("channel") or "main") or "main",
                    int(r.get("verdict_of") or r.get("verdict_of_step") or 0),
                    acked_ts.get((sid, str(to_s or ""), mid), acked_ts.get(("", str(to_s or ""), mid)))
                    if kind == "steer"
                    else None,
                    float(r.get("ts") or 0.0),
                ),
            )
    if "_v6_cursors" in tables:
        for r in _fetch_all(conn, "_v6_cursors"):
            conn.execute(
                "INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, ?, ?)",
                (
                    str(r.get("swarm_id") or r.get("scope_id") or ""),
                    str(r.get("child_session") or ""),
                    str(r.get("channel") or "*"),
                    int(r.get("last_read") or 0),
                ),
            )
    if "_v6_claims" in tables:
        for r in sorted(
            _fetch_all(conn, "_v6_claims"),
            key=lambda x: float(x.get("ts") or x.get("claimed_ts") or 0.0),
        ):
            item = normalize_claim_fn(str(r.get("item") or ""))
            if item:
                conn.execute(
                    "INSERT INTO claims(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts)"
                    " VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(scope_id, item) DO UPDATE SET"
                    " holder_session=excluded.holder_session, lease_gen=excluded.lease_gen,"
                    " expires_ts=excluded.expires_ts, heartbeat_ts=excluded.heartbeat_ts, ts=excluded.ts"
                    " WHERE excluded.ts >= claims.ts",
                    (
                        str(r.get("swarm_id") or r.get("scope_id") or ""),
                        item,
                        str(r.get("holder") or r.get("holder_session") or ""),
                        max(1, int(r.get("lease_gen") or 1)),
                        float(
                            r.get("expires_ts")
                            or (float(r.get("claimed_ts") or 0.0) + float(r.get("ttl_seconds") or 600))
                        ),
                        r.get("heartbeat_ts"),
                        float(r.get("ts") or r.get("claimed_ts") or 0.0),
                    ),
                )
    if "_v6_artifacts" in tables:
        for r in _fetch_all(conn, "_v6_artifacts"):
            ot = str(r.get("type") or "delta").strip().lower()
            mt = _ART_MAP.get(ot, "delta")
            raw_m = str(r.get("meta") or r.get("meta_json") or "").strip()
            meta_obj: dict[str, Any] = {}
            if raw_m:
                try:
                    p = json.loads(raw_m)
                    meta_obj = p if isinstance(p, dict) else {"raw_meta": p}
                except Exception:
                    meta_obj = {"raw_meta": raw_m}
            if mt != ot:
                meta_obj.setdefault("v6_type", ot)
            conn.execute(
                "INSERT OR IGNORE INTO artifacts(id, scope_id, step_id, attempt, name, type, body,"
                " meta_json, git_tree_sha, producer_session, created_ts) VALUES(?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)",
                (
                    int(r.get("id") or r.get("artifact_id") or 0),
                    str(r.get("swarm_id") or r.get("scope_id") or ""),
                    int(r.get("step_id") or 0),
                    max(1, int(r.get("attempt") or 1)),
                    str(r.get("name") or r.get("path") or "artifact"),
                    mt,
                    str(r.get("body") or ""),
                    json.dumps(meta_obj, ensure_ascii=False) if meta_obj else "{}",
                    str(r.get("producer") or r.get("author_session") or r.get("producer_session") or ""),
                    float(r.get("created_ts") or 0.0),
                ),
            )
    if "escalations" in tables:
        for r in _fetch_all(conn, "escalations"):
            sid, step_id = str(r.get("swarm_id") or r.get("scope_id") or ""), int(r.get("step_id") or 0)
            q, tried = str(r.get("question") or ""), str(r.get("tried") or "")
            conn.execute(
                "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, to_session, channel, ts)"
                " VALUES(?, ?, ?, 'need_decision', ?, ?, 'main', ?)",
                (
                    sid,
                    str(r.get("asked_by") or ""),
                    str(r.get("asked_by") or ""),
                    f"{q} (tried: {tried})" if tried else q,
                    str(r.get("holder") or "") or None,
                    float(r.get("created_ts") or 0.0),
                ),
            )
            if step_id > 0:
                esc_json = json.dumps(
                    {
                        "state": str(r.get("state") or "open"),
                        "holder": str(r.get("holder") or ""),
                        "asked_by": str(r.get("asked_by") or ""),
                        "question": q,
                        "tried": tried,
                        "answer": str(r.get("answer") or ""),
                        "created_ts": r.get("created_ts"),
                        "updated_ts": r.get("updated_ts"),
                        "resolved_ts": r.get("resolved_ts"),
                    },
                    ensure_ascii=False,
                )
                conn.execute(
                    "UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?",
                    (esc_json, sid, step_id),
                )


def migrate_legacy_v6(
    conn: sqlite3.Connection,
    *,
    ensure_base_schema_fn: Callable[[sqlite3.Connection], None],
    normalize_claim_fn: Callable[[str], str],
    backfill_board_seq_fn: Callable[[sqlite3.Connection], None],
) -> bool:
    """Execute legacy v6 -> v7/v8 table migration inside an active BEGIN IMMEDIATE transaction."""
    objs = _objects(conn)
    tables = objs["table"]
    for trig in ("trg_messages_trail", "trg_events_trail", *objs["trigger"]):
        conn.execute(f'DROP TRIGGER IF EXISTS "{trig}"')
    for view in ("trail", *objs["view"]):
        conn.execute(f'DROP VIEW IF EXISTS "{view}"')
    for tbl in SHARED_TABLES:
        if tbl in tables and f"_v6_{tbl}" not in tables and "scope_id" not in _cols(conn, tbl):
            conn.execute(f'ALTER TABLE "{tbl}" RENAME TO "_v6_{tbl}"')
    ensure_base_schema_fn(conn)
    tables_now = _objects(conn)["table"]
    if "swarms" in tables_now or "slots" in tables_now or "_v6_steps" in tables_now:
        _migrate_swarms_and_slots(conn, tables_now)
    _migrate_rest(conn, tables_now, normalize_claim_fn)
    backfill_board_seq_fn(conn)
    for tbl in SHARED_TABLES:
        conn.execute(f'DROP TABLE IF EXISTS "_v6_{tbl}"')
    for tbl in LEGACY_TABLES:
        conn.execute(f'DROP TABLE IF EXISTS "{tbl}"')
    return True

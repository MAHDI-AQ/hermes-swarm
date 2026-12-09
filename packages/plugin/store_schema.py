"""Swarm bus SQLite schema (10 tables, 0 views, 0 counters) and zero-payload lineage router schema."""
from __future__ import annotations

import json, os, sqlite3, time
from typing import Any

SCHEMA_VERSION = 7
LINEAGE_SCHEMA_VERSION = 1
LINEAGE_TABLES = ("session_routes", "active_roots", "scope_routes")
LINEAGE_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS session_routes (
        session_id TEXT PRIMARY KEY,
        tip_session_id TEXT NOT NULL DEFAULT '',
        root_owner_session TEXT NOT NULL,
        root_swarm_id TEXT NOT NULL,
        scope_id TEXT NOT NULL,
        db_relpath TEXT NOT NULL,
        updated_ts REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_sr_tip ON session_routes(tip_session_id)",
    "CREATE INDEX IF NOT EXISTS idx_sr_owner ON session_routes(root_owner_session, updated_ts DESC)",
    """CREATE TABLE IF NOT EXISTS active_roots (
        root_owner_session TEXT PRIMARY KEY,
        root_swarm_id TEXT NOT NULL,
        db_relpath TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'open',
        updated_ts REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_ar_state ON active_roots(state, updated_ts DESC)",
    """CREATE TABLE IF NOT EXISTS scope_routes (
        scope_id TEXT PRIMARY KEY,
        root_owner_session TEXT NOT NULL,
        root_swarm_id TEXT NOT NULL,
        db_relpath TEXT NOT NULL,
        updated_ts REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_scr_owner ON scope_routes(root_owner_session, updated_ts DESC)",
)
SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS scopes (
        scope_id TEXT PRIMARY KEY, root_swarm_id TEXT NOT NULL, parent_scope_id TEXT,
        parent_step_id INTEGER, scope_path TEXT NOT NULL DEFAULT '/', depth INTEGER NOT NULL DEFAULT 0,
        owner_session TEXT NOT NULL DEFAULT '', tier TEXT NOT NULL DEFAULT 'B',
        vision_anchor_json TEXT NOT NULL DEFAULT '{}', plan_json TEXT NOT NULL DEFAULT '{}',
        loop_spec_json TEXT NOT NULL DEFAULT '{}', max_members INTEGER NOT NULL DEFAULT 0,
        state TEXT NOT NULL DEFAULT 'open', created_ts REAL NOT NULL,
        closed_ts REAL, closed_by TEXT, summary TEXT NOT NULL DEFAULT '',
        watchdog_state_json TEXT NOT NULL DEFAULT '{}', watchdog_muted INTEGER NOT NULL DEFAULT 0,
        domain_profile TEXT NOT NULL DEFAULT 'auto'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_scopes_root ON scopes(root_swarm_id, parent_scope_id)",
    "CREATE INDEX IF NOT EXISTS idx_scopes_owner ON scopes(owner_session, created_ts)",
    """CREATE TABLE IF NOT EXISTS steps (
        step_id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
        name TEXT NOT NULL DEFAULT '', role_profile TEXT NOT NULL DEFAULT 'coder',
        kind TEXT NOT NULL DEFAULT 'lane', status TEXT NOT NULL DEFAULT 'pending',
        attempt INTEGER NOT NULL DEFAULT 1, max_attempts INTEGER NOT NULL DEFAULT 2,
        depends_on_json TEXT NOT NULL DEFAULT '[]', work_packet_json TEXT NOT NULL DEFAULT '{}',
        requires_verdict INTEGER NOT NULL DEFAULT 0, evidence_cmd TEXT NOT NULL DEFAULT '',
        git_base_sha TEXT NOT NULL DEFAULT '', child_session TEXT, subagent_id TEXT,
        lane_key TEXT, started_ts REAL, ended_ts REAL, escalation_json TEXT,
        race_group TEXT NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX IF NOT EXISTS idx_steps_scope ON steps(scope_id, status, step_id)",
    """CREATE TABLE IF NOT EXISTS roster (
        scope_id TEXT NOT NULL, child_session TEXT NOT NULL, subagent_id TEXT,
        role_name TEXT NOT NULL DEFAULT '', role_profile TEXT NOT NULL DEFAULT 'coder',
        parent_session TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
        provider TEXT NOT NULL DEFAULT '', worktree_path TEXT NOT NULL DEFAULT '',
        ephemeral INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'active',
        channels TEXT NOT NULL DEFAULT '*', started_ts REAL NOT NULL,
        last_seen_ts REAL, stopped_ts REAL,
        goal TEXT NOT NULL DEFAULT '', context TEXT NOT NULL DEFAULT '',
        toolsets_json TEXT NOT NULL DEFAULT '[]', endpoint TEXT NOT NULL DEFAULT '',
        tip_session_id TEXT NOT NULL DEFAULT '', allowed_paths_json TEXT NOT NULL DEFAULT '[]',
        wake_count INTEGER NOT NULL DEFAULT 0, last_turn_end_ts REAL,
        last_wake_seq INTEGER NOT NULL DEFAULT 0, root_parent_session_id TEXT NOT NULL DEFAULT '',
        pending_wake INTEGER NOT NULL DEFAULT 0, compaction_count INTEGER NOT NULL DEFAULT 0,
        owner_pid INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (scope_id, child_session)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_roster_child ON roster(child_session)",
    """CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
        sender_session TEXT NOT NULL DEFAULT '', sender_name TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'info', body TEXT NOT NULL, to_session TEXT,
        channel TEXT NOT NULL DEFAULT 'main', verdict_of_step INTEGER NOT NULL DEFAULT 0,
        verdict_of_attempt INTEGER NOT NULL DEFAULT 0, steer_delivered_ts REAL, ts REAL NOT NULL,
        audience TEXT NOT NULL DEFAULT '', resolved_ts REAL, resolved_by TEXT NOT NULL DEFAULT '',
        board_seq INTEGER NOT NULL DEFAULT 0,
        attachments_json TEXT NOT NULL DEFAULT '[]', reply_to INTEGER NOT NULL DEFAULT 0,
        thread_id TEXT NOT NULL DEFAULT '', urgency TEXT NOT NULL DEFAULT 'normal',
        pinned INTEGER NOT NULL DEFAULT 0, wake_exempt INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_messages_scope ON messages(scope_id, id)",
    "CREATE TABLE IF NOT EXISTS cursors (scope_id TEXT NOT NULL, child_session TEXT NOT NULL, channel TEXT NOT NULL DEFAULT '*', last_read INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (scope_id, child_session, channel))",
    "CREATE TABLE IF NOT EXISTS claims (scope_id TEXT NOT NULL, item TEXT NOT NULL, holder_session TEXT NOT NULL, lease_gen INTEGER NOT NULL DEFAULT 1, expires_ts REAL NOT NULL, heartbeat_ts REAL, ts REAL NOT NULL, PRIMARY KEY (scope_id, item))",
    """CREATE TABLE IF NOT EXISTS artifacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
        step_id INTEGER NOT NULL DEFAULT 0, attempt INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL, type TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
        meta_json TEXT NOT NULL DEFAULT '{}', git_tree_sha TEXT NOT NULL DEFAULT '',
        producer_session TEXT NOT NULL, created_ts REAL NOT NULL,
        mime_type TEXT NOT NULL DEFAULT '', byte_size INTEGER NOT NULL DEFAULT 0,
        sha256 TEXT NOT NULL DEFAULT '', uri TEXT NOT NULL DEFAULT '',
        message_id INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1,
        UNIQUE (scope_id, producer_session, step_id, name, attempt, version)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_artifacts_step ON artifacts(scope_id, step_id, attempt, id DESC)",
    """CREATE TABLE IF NOT EXISTS facts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
        project_key TEXT NOT NULL DEFAULT '', namespace TEXT NOT NULL DEFAULT 'workspace',
        key TEXT NOT NULL, value_json TEXT NOT NULL DEFAULT '{}',
        kind TEXT NOT NULL DEFAULT 'env', confidence REAL NOT NULL DEFAULT 0.8,
        status TEXT NOT NULL DEFAULT 'active', author_session TEXT NOT NULL DEFAULT '',
        author_name TEXT NOT NULL DEFAULT '', evidence_ref TEXT NOT NULL DEFAULT '',
        supersedes_id INTEGER NOT NULL DEFAULT 0, created_ts REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_facts_scope ON facts(scope_id, status, namespace, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_facts_project ON facts(project_key, status, id DESC)",
    """CREATE TABLE IF NOT EXISTS artifact_annotations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
        artifact_id INTEGER NOT NULL, author_session TEXT NOT NULL DEFAULT '',
        author_name TEXT NOT NULL DEFAULT '', severity TEXT NOT NULL DEFAULT 'nit',
        anchor_json TEXT NOT NULL DEFAULT '{}', body TEXT NOT NULL DEFAULT '',
        resolved INTEGER NOT NULL DEFAULT 0, created_ts REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_art_ann_scope ON artifact_annotations(scope_id, artifact_id, id ASC)",
    """CREATE TABLE IF NOT EXISTS reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
        artifact_ref TEXT NOT NULL, author_session TEXT NOT NULL DEFAULT '',
        author_name TEXT NOT NULL DEFAULT '', rubric_json TEXT NOT NULL DEFAULT '[]',
        reviewers_json TEXT NOT NULL DEFAULT '[]', quorum_json TEXT NOT NULL DEFAULT '{}',
        blind INTEGER NOT NULL DEFAULT 1, round INTEGER NOT NULL DEFAULT 1,
        max_rounds INTEGER NOT NULL DEFAULT 2, state TEXT NOT NULL DEFAULT 'open',
        votes_json TEXT NOT NULL DEFAULT '[]', crs_json TEXT NOT NULL DEFAULT '[]',
        created_ts REAL NOT NULL, updated_ts REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_reviews_scope ON reviews(scope_id, artifact_ref, state, id DESC)",
)
SCHEMA_V7 = ";\n".join(SCHEMA_STATEMENTS) + ";\n"
V7_TABLES = ("scopes", "steps", "roster", "messages", "cursors", "claims", "artifacts")
V12_TABLES = ("facts", "artifact_annotations", "reviews")
V18_TABLES = ("campaigns", "epochs", "backlog_items", "events")
V19_TABLES = ("merge_queue", "pending_external_actions", "audit_chain")
ALL_TABLES = V7_TABLES + V12_TABLES + V18_TABLES + V19_TABLES
_SHARED_TABLES = ("steps", "roster", "messages", "cursors", "claims", "artifacts")
_LEGACY_TABLES = ("counters", "wakes", "acked", "events", "threads", "notes", "escalations", "slots", "swarms", "members")
_STEP_STATUSES = frozenset({"pending", "active", "waiting", "done", "failed", "blocked", "skipped"})
_ROSTER_STATES = frozenset({"spawning", "active", "waiting", "idle", "sleeping", "error", "retired"})
_V71_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "roster": (
        ("goal", "TEXT NOT NULL DEFAULT ''"),
        ("context", "TEXT NOT NULL DEFAULT ''"),
        ("toolsets_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("endpoint", "TEXT NOT NULL DEFAULT ''"),
        ("tip_session_id", "TEXT NOT NULL DEFAULT ''"),
        ("allowed_paths_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("wake_count", "INTEGER NOT NULL DEFAULT 0"),
        ("last_turn_end_ts", "REAL"),
        ("last_wake_seq", "INTEGER NOT NULL DEFAULT 0"),
        ("root_parent_session_id", "TEXT NOT NULL DEFAULT ''"),
        ("pending_wake", "INTEGER NOT NULL DEFAULT 0"),
        ("compaction_count", "INTEGER NOT NULL DEFAULT 0"),
        ("owner_pid", "INTEGER NOT NULL DEFAULT 0"),
    ),
    "messages": (
        ("audience", "TEXT NOT NULL DEFAULT ''"),
        ("resolved_ts", "REAL"),
        ("resolved_by", "TEXT NOT NULL DEFAULT ''"),
        ("board_seq", "INTEGER NOT NULL DEFAULT 0"),
    ),
}
_V10_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "steps": (
        ("race_group", "TEXT NOT NULL DEFAULT ''"),
    ),
    "messages": (
        ("attachments_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("reply_to", "INTEGER NOT NULL DEFAULT 0"),
        ("thread_id", "TEXT NOT NULL DEFAULT ''"),
        ("urgency", "TEXT NOT NULL DEFAULT 'normal'"),
        ("pinned", "INTEGER NOT NULL DEFAULT 0"),
    ),
    "artifacts": (
        ("mime_type", "TEXT NOT NULL DEFAULT ''"),
        ("byte_size", "INTEGER NOT NULL DEFAULT 0"),
        ("sha256", "TEXT NOT NULL DEFAULT ''"),
        ("uri", "TEXT NOT NULL DEFAULT ''"),
        ("message_id", "INTEGER NOT NULL DEFAULT 0"),
        ("version", "INTEGER NOT NULL DEFAULT 1"),
    ),
}
_V11_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "scopes": (
        ("watchdog_state_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("watchdog_muted", "INTEGER NOT NULL DEFAULT 0"),
        ("domain_profile", "TEXT NOT NULL DEFAULT 'auto'"),
    ),
}
_V12_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "messages": (
        ("wake_exempt", "INTEGER NOT NULL DEFAULT 0"),
    ),
}
_V18_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "steps": (
        ("edges_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("subscribe_facts_json", "TEXT NOT NULL DEFAULT '[]'"),
    ),
    "scopes": (
        ("budget_json", "TEXT NOT NULL DEFAULT '{}'"),
    ),
}
_V19_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "scopes": (
        ("domain_pack", "TEXT NOT NULL DEFAULT ''"),
        ("oracle_manifest_json", "TEXT NOT NULL DEFAULT '{}'"),
    ),
    "steps": (
        ("author_model_family", "TEXT NOT NULL DEFAULT ''"),
    ),
}
_V20_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "scopes": (
        ("paused_pods_json", "TEXT NOT NULL DEFAULT '[]'"),
    ),
}
_DONE_WORDS = frozenset({"done", "completed", "complete", "ok", "success", "passed"})
_KEEP_KINDS = frozenset({"need_decision", "verdict", "steer"})
_ART_MAP = {"context_pack": "context_pack", "plan": "context_pack", "hypothesis": "hypothesis",
            "verdict": "verdict", "evidence": "evidence", "scope_digest": "scope_digest", "handoff": "scope_digest"}


def normalize_claim_item(item: str) -> str:
    """Windows-normalize a claim path/item so separators and casing cannot alias."""
    raw = str(item or "").strip()
    return os.path.normcase(os.path.normpath(raw)) if raw else ""


def _cols(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}

def _objects(conn: sqlite3.Connection) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {"table": set(), "view": set(), "trigger": set()}
    for kind, name in conn.execute("SELECT type, name FROM sqlite_master"):
        if kind in out:
            out[kind].add(name)
    return out


def _begin_immediate(conn: sqlite3.Connection, attempts: int = 16) -> None:
    if conn.in_transaction:
        conn.commit()
    last: Exception | None = None
    for i in range(attempts):
        try:
            conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            last = exc
            time.sleep(0.015 * (i + 1))
    raise last if last else sqlite3.OperationalError("BEGIN IMMEDIATE failed")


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
                {"id": r.get("thread_id") or "", "title": r.get("title") or "",
                 "owner": r.get("owner") or "", "state": r.get("state") or ""}
            )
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
        summary = str(r.get("summary") or "") or handoffs.get(sid) or (f"migrated {len(notes_by[sid])} v6 notes" if notes_by.get(sid) else "")
        closed_ts = r.get("closed_ts")
        conn.execute(
            "INSERT OR IGNORE INTO scopes(scope_id, root_swarm_id, parent_scope_id, parent_step_id,"
            " scope_path, depth, owner_session, tier, vision_anchor_json, plan_json, loop_spec_json,"
            " max_members, state, created_ts, closed_ts, closed_by, summary)"
            " VALUES(?, ?, ?, NULL, '/', 0, ?, ?, ?, ?, '{}', ?, ?, ?, ?, ?, ?)",
            (sid, str(r.get("root_swarm_id") or sid), (r.get("parent_swarm_id") or None),
             str(r.get("owner_session") or r.get("parent_session") or ""), str(r.get("tier") or "B"),
             vision, json.dumps(plan, ensure_ascii=False) if plan else "{}", int(r.get("max_members") or 0),
             "closed" if closed_ts else "open", float(r.get("created_ts") or 0.0), closed_ts, r.get("closed_by"), summary),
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
                (int(r["slot_id"]), str(r["swarm_id"]), str(r.get("role") or ""),
                 str(r.get("role_kind") or "").strip() or "coder", str(r.get("kind") or "lane"), status,
                 max(1, int(r.get("attempt") or 1)), json.dumps([dep]) if dep > 0 else "[]",
                 json.dumps(pkt, ensure_ascii=False), r.get("child_session"), r.get("lane_key"),
                 r.get("started_ts") if r.get("started_ts") is not None else r.get("claimed_ts"), r.get("ended_ts")),
            )
    if "_v6_steps" in tables:
        for r in _fetch_all(conn, "_v6_steps"):
            raw = str(r.get("status") or "pending").strip().lower()
            status = "pending" if raw == "ready" else ("failed" if raw == "departed" else (raw if raw in _STEP_STATUSES else "pending"))
            conn.execute(
                "INSERT OR IGNORE INTO steps(step_id, scope_id, name, role_profile, kind, status, attempt,"
                " max_attempts, depends_on_json, work_packet_json, requires_verdict, evidence_cmd, git_base_sha,"
                " child_session, subagent_id, lane_key, started_ts, ended_ts, escalation_json)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (int(r["step_id"]), str(r.get("scope_id") or r.get("swarm_id") or ""), str(r.get("name") or ""),
                 str(r.get("role_profile") or r.get("role") or "coder"), str(r.get("kind") or "lane"), status,
                 max(1, int(r.get("attempt") or 1)), max(1, int(r.get("max_attempts") or 2)),
                 str(r.get("depends_on_json") or "[]"), str(r.get("work_packet_json") or "{}"),
                 int(r.get("requires_verdict") or 0), str(r.get("evidence_cmd") or ""), str(r.get("git_base_sha") or ""),
                 r.get("child_session") or r.get("assigned_session") or None, r.get("subagent_id") or None,
                 r.get("lane_key") or None, r.get("started_ts") or r.get("created_ts"), r.get("ended_ts"), r.get("escalation_json")),
            )


def _migrate_rest(conn: sqlite3.Connection, tables: set[str]) -> None:
    if "_v6_roster" in tables or "members" in tables:
        src_r = "_v6_roster" if "_v6_roster" in tables else "members"
        for r in _fetch_all(conn, src_r):
            sid = str(r.get("swarm_id") or r.get("scope_id") or "")
            rs, st = str(r.get("state") or "").strip().lower(), str(r.get("status") or "").strip().lower()
            state = rs if rs in _ROSTER_STATES else ("retired" if st == "departed" else ("idle" if st in _DONE_WORDS else "active"))
            conn.execute(
                "INSERT OR IGNORE INTO roster(scope_id, child_session, subagent_id, role_name, role_profile,"
                " parent_session, model, provider, worktree_path, ephemeral, state, channels, started_ts, last_seen_ts, stopped_ts)"
                " VALUES(?, ?, ?, ?, ?, ?, '', '', '', 0, ?, ?, ?, ?, ?)",
                (sid, str(r.get("child_session") or r.get("session_id") or ""),
                 r.get("child_subagent") or r.get("subagent_id"), str(r.get("role_name") or r.get("role") or r.get("name") or ""),
                 str(r.get("role_profile") or r.get("role_kind") or r.get("role") or "").strip() or "coder",
                 str(r.get("parent_session") or ""), state, str(r.get("channels") or "*"),
                 float(r.get("started_ts") or r.get("last_seen_ts") or 0.0), r.get("last_seen_ts"), r.get("stopped_ts") or r.get("retired_ts")),
            )
    acked_ts = {(str(a.get("swarm_id") or a.get("scope_id") or ""), str(a.get("child_session") or a.get("session_id") or ""), int(a["seq"])): float(a["ts"])
                for a in (_fetch_all(conn, "acked") if "acked" in tables else ())}
    if "_v6_messages" in tables:
        for r in _fetch_all(conn, "_v6_messages"):
            rk = str(r.get("kind") or "info").strip().lower()
            kind = rk if rk in _KEEP_KINDS else "info"
            subj, body = str(r.get("subject") or "").strip(), str(r.get("body") or "")
            if subj and not body.startswith(f"[{subj}]"):
                body = f"[{subj}] {body}" if body else f"[{subj}]"
            sid, to_s, mid = str(r.get("swarm_id") or r.get("scope_id") or ""), r.get("to_child") or r.get("to_session"), int(r.get("id") or r.get("seq"))
            conn.execute(
                "INSERT OR IGNORE INTO messages(id, scope_id, sender_session, sender_name, kind, body,"
                " to_session, channel, verdict_of_step, verdict_of_attempt, steer_delivered_ts, ts)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (mid, sid, str(r.get("sender_session") or ""), str(r.get("sender") or r.get("sender_name") or ""), kind, body,
                 to_s, str(r.get("channel") or "main") or "main", int(r.get("verdict_of") or r.get("verdict_of_step") or 0),
                 acked_ts.get((sid, str(to_s or ""), mid), acked_ts.get(("", str(to_s or ""), mid))) if kind == "steer" else None,
                 float(r.get("ts") or 0.0)),
            )
    if "_v6_cursors" in tables:
        for r in _fetch_all(conn, "_v6_cursors"):
            conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, ?, ?)",
                         (str(r.get("swarm_id") or r.get("scope_id") or ""), str(r.get("child_session") or ""), str(r.get("channel") or "*"), int(r.get("last_read") or 0)))
    if "_v6_claims" in tables:
        for r in sorted(_fetch_all(conn, "_v6_claims"), key=lambda x: float(x.get("ts") or x.get("claimed_ts") or 0.0)):
            item = normalize_claim_item(str(r.get("item") or ""))
            if item:
                conn.execute(
                    "INSERT INTO claims(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts)"
                    " VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(scope_id, item) DO UPDATE SET"
                    " holder_session=excluded.holder_session, lease_gen=excluded.lease_gen,"
                    " expires_ts=excluded.expires_ts, heartbeat_ts=excluded.heartbeat_ts, ts=excluded.ts WHERE excluded.ts >= claims.ts",
                    (str(r.get("swarm_id") or r.get("scope_id") or ""), item, str(r.get("holder") or r.get("holder_session") or ""),
                     max(1, int(r.get("lease_gen") or 1)),
                     float(r.get("expires_ts") or (float(r.get("claimed_ts") or 0.0) + float(r.get("ttl_seconds") or 600))),
                     r.get("heartbeat_ts"), float(r.get("ts") or r.get("claimed_ts") or 0.0)),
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
                (int(r.get("id") or r.get("artifact_id")), str(r.get("swarm_id") or r.get("scope_id") or ""), int(r.get("step_id") or 0),
                 max(1, int(r.get("attempt") or 1)), str(r.get("name") or r.get("path") or "artifact"), mt,
                 str(r.get("body") or ""), json.dumps(meta_obj, ensure_ascii=False) if meta_obj else "{}",
                 str(r.get("producer") or r.get("author_session") or r.get("producer_session") or ""), float(r.get("created_ts") or 0.0)),
            )
    if "escalations" in tables:
        for r in _fetch_all(conn, "escalations"):
            sid, step_id = str(r.get("swarm_id") or r.get("scope_id") or ""), int(r.get("step_id") or 0)
            q, tried = str(r.get("question") or ""), str(r.get("tried") or "")
            conn.execute(
                "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, to_session, channel, ts)"
                " VALUES(?, ?, ?, 'need_decision', ?, ?, 'main', ?)",
                (sid, str(r.get("asked_by") or ""), str(r.get("asked_by") or ""),
                 f"{q} (tried: {tried})" if tried else q, str(r.get("holder") or "") or None, float(r.get("created_ts") or 0.0)),
            )
            if step_id > 0:
                esc_json = json.dumps({
                    "state": str(r.get("state") or "open"), "holder": str(r.get("holder") or ""),
                    "asked_by": str(r.get("asked_by") or ""), "question": q, "tried": tried,
                    "answer": str(r.get("answer") or ""), "created_ts": r.get("created_ts"),
                    "updated_ts": r.get("updated_ts"), "resolved_ts": r.get("resolved_ts"),
                }, ensure_ascii=False)
                conn.execute("UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?", (esc_json, sid, step_id))

def _backfill_board_seq(conn: sqlite3.Connection) -> None:
    if "messages" not in _objects(conn)["table"] or "board_seq" not in _cols(conn, "messages"):
        return
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_scope_bseq ON messages(scope_id, board_seq)")
    if conn.execute("SELECT 1 FROM messages WHERE COALESCE(board_seq, 0) <= 0 LIMIT 1").fetchone() is None:
        return
    rows = conn.execute(
        "SELECT m.id, COALESCE(NULLIF(s.root_swarm_id, ''), m.scope_id) AS root_id, COALESCE(m.board_seq, 0) AS bseq"
        " FROM messages m LEFT JOIN scopes s ON m.scope_id=s.scope_id ORDER BY m.id ASC"
    ).fetchall()
    max_by_root: dict[str, int] = {}
    for _, rid, bseq in rows:
        rkey = str(rid)
        if int(bseq or 0) > max_by_root.get(rkey, 0):
            max_by_root[rkey] = int(bseq)
    updates: list[tuple[int, int]] = []
    for mid, rid, bseq in rows:
        if int(bseq or 0) <= 0:
            rkey = str(rid)
            nxt = max_by_root.get(rkey, 0) + 1
            max_by_root[rkey] = nxt
            updates.append((nxt, int(mid)))
    if updates:
        conn.executemany("UPDATE messages SET board_seq=? WHERE id=?", updates)


def ensure_v10_columns(conn: sqlite3.Connection) -> None:
    """Idempotently add v10.0 additive columns, indexes, and append-only artifact version key."""
    for table, specs in _V10_COLUMNS.items():
        existing = _cols(conn, table)
        if not existing:
            continue
        for col, ddl in specs:
            if col not in existing:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {ddl}')
    art_ddl = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='artifacts'").fetchone()
    if art_ddl and ", version)" not in str(art_ddl[0] or "").lower():
        for stmt in (
            "DROP TABLE IF EXISTS _v10_artifacts_new",
            """CREATE TABLE _v10_artifacts_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
                step_id INTEGER NOT NULL DEFAULT 0, attempt INTEGER NOT NULL DEFAULT 1,
                name TEXT NOT NULL, type TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
                meta_json TEXT NOT NULL DEFAULT '{}', git_tree_sha TEXT NOT NULL DEFAULT '',
                producer_session TEXT NOT NULL, created_ts REAL NOT NULL,
                mime_type TEXT NOT NULL DEFAULT '', byte_size INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT NOT NULL DEFAULT '', uri TEXT NOT NULL DEFAULT '',
                message_id INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1,
                UNIQUE (scope_id, producer_session, step_id, name, attempt, version)
            )""",
            """INSERT INTO _v10_artifacts_new(
                id, scope_id, step_id, attempt, name, type, body, meta_json,
                git_tree_sha, producer_session, created_ts, mime_type, byte_size,
                sha256, uri, message_id, version
            )
            SELECT
                id, scope_id, step_id, attempt, name, type, body, meta_json,
                git_tree_sha, producer_session, created_ts, mime_type, byte_size,
                sha256, uri, message_id, COALESCE(version, 1)
            FROM artifacts""",
            "DROP TABLE artifacts",
            "ALTER TABLE _v10_artifacts_new RENAME TO artifacts",
            "CREATE INDEX IF NOT EXISTS idx_artifacts_step ON artifacts(scope_id, step_id, attempt, id DESC)",
        ):
            conn.execute(stmt)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_steps_race ON steps(scope_id, race_group, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(scope_id, thread_id, pinned, id)")
    ensure_v11_columns(conn)


def ensure_v11_columns(conn: sqlite3.Connection) -> None:
    """Idempotently add v11.0 persistent watchdog state and domain_profile columns on scopes."""
    for table, specs in _V11_COLUMNS.items():
        existing = _cols(conn, table)
        if not existing:
            continue
        for col, ddl in specs:
            if col not in existing:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {ddl}')
    ensure_v12_schema(conn)


def ensure_lineage_schema(conn: sqlite3.Connection) -> None:
    """Idempotently initialize zero-payload session_lineage.db routing tables under BEGIN IMMEDIATE."""
    need_tx = not conn.in_transaction
    if need_tx:
        _begin_immediate(conn)
    try:
        for stmt in LINEAGE_SCHEMA_STATEMENTS:
            conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {LINEAGE_SCHEMA_VERSION}")
        if need_tx:
            conn.commit()
    except Exception:
        if need_tx and conn.in_transaction:
            conn.rollback()
        raise


def ensure_v12_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure v12.0 ADE tables (facts, artifact_annotations, reviews) and indexes exist."""
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_artifacts_sha ON artifacts(scope_id, sha256)",
        """CREATE TABLE IF NOT EXISTS facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
            project_key TEXT NOT NULL DEFAULT '', namespace TEXT NOT NULL DEFAULT 'workspace',
            key TEXT NOT NULL, value_json TEXT NOT NULL DEFAULT '{}',
            kind TEXT NOT NULL DEFAULT 'env', confidence REAL NOT NULL DEFAULT 0.8,
            status TEXT NOT NULL DEFAULT 'active', author_session TEXT NOT NULL DEFAULT '',
            author_name TEXT NOT NULL DEFAULT '', evidence_ref TEXT NOT NULL DEFAULT '',
            supersedes_id INTEGER NOT NULL DEFAULT 0, created_ts REAL NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_facts_scope ON facts(scope_id, status, namespace, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_facts_project ON facts(project_key, status, id DESC)",
        """CREATE TABLE IF NOT EXISTS artifact_annotations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
            artifact_id INTEGER NOT NULL, author_session TEXT NOT NULL DEFAULT '',
            author_name TEXT NOT NULL DEFAULT '', severity TEXT NOT NULL DEFAULT 'nit',
            anchor_json TEXT NOT NULL DEFAULT '{}', body TEXT NOT NULL DEFAULT '',
            resolved INTEGER NOT NULL DEFAULT 0, created_ts REAL NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_art_ann_scope ON artifact_annotations(scope_id, artifact_id, id ASC)",
        """CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
            artifact_ref TEXT NOT NULL, author_session TEXT NOT NULL DEFAULT '',
            author_name TEXT NOT NULL DEFAULT '', rubric_json TEXT NOT NULL DEFAULT '[]',
            reviewers_json TEXT NOT NULL DEFAULT '[]', quorum_json TEXT NOT NULL DEFAULT '{}',
            blind INTEGER NOT NULL DEFAULT 1, round INTEGER NOT NULL DEFAULT 1,
            max_rounds INTEGER NOT NULL DEFAULT 2, state TEXT NOT NULL DEFAULT 'open',
            votes_json TEXT NOT NULL DEFAULT '[]', crs_json TEXT NOT NULL DEFAULT '[]',
            created_ts REAL NOT NULL, updated_ts REAL NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_reviews_scope ON reviews(scope_id, artifact_ref, state, id DESC)",
    ):
        conn.execute(stmt)
    for table, specs in _V12_COLUMNS.items():
        existing = _cols(conn, table)
        if not existing:
            continue
        for col, ddl in specs:
            if col not in existing:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {ddl}')


def ensure_v18_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure v18.0 epoch, cyclic graph, FTS5 memory, budget, and event ledger schema."""
    for stmt in (
        """CREATE TABLE IF NOT EXISTS campaigns (
            campaign_id TEXT PRIMARY KEY,
            scope_id TEXT NOT NULL DEFAULT '',
            root_swarm_id TEXT NOT NULL DEFAULT '',
            owner_session TEXT NOT NULL DEFAULT '',
            goal TEXT NOT NULL DEFAULT '',
            mode TEXT NOT NULL DEFAULT 'bounded',
            target_metric_json TEXT NOT NULL DEFAULT '{}',
            max_epochs INTEGER NOT NULL DEFAULT 10,
            max_wall_seconds REAL NOT NULL DEFAULT 0.0,
            max_cost_usd REAL NOT NULL DEFAULT 0.0,
            base_branch TEXT NOT NULL DEFAULT '',
            campaign_branch TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'active',
            invariants_json TEXT NOT NULL DEFAULT '[]',
            signature_hash TEXT NOT NULL DEFAULT '',
            current_epoch INTEGER NOT NULL DEFAULT 0,
            total_cost_usd REAL NOT NULL DEFAULT 0.0,
            capsule_text TEXT NOT NULL DEFAULT '',
            morning_digest TEXT NOT NULL DEFAULT '',
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL,
            ended_ts REAL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_campaigns_scope ON campaigns(scope_id, state, created_ts DESC)",
        """CREATE TABLE IF NOT EXISTS epochs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id TEXT NOT NULL,
            epoch_num INTEGER NOT NULL,
            scope_id TEXT NOT NULL DEFAULT '',
            coordinator_session TEXT NOT NULL DEFAULT '',
            branch_name TEXT NOT NULL DEFAULT '',
            base_sha TEXT NOT NULL DEFAULT '',
            end_sha TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'active',
            outcome TEXT NOT NULL DEFAULT '',
            metric_value REAL,
            metric_delta REAL,
            cost_usd REAL NOT NULL DEFAULT 0.0,
            wall_seconds REAL NOT NULL DEFAULT 0.0,
            files_changed_json TEXT NOT NULL DEFAULT '[]',
            error_signature TEXT NOT NULL DEFAULT '',
            lessons_json TEXT NOT NULL DEFAULT '[]',
            summary TEXT NOT NULL DEFAULT '',
            started_ts REAL NOT NULL,
            ended_ts REAL,
            UNIQUE (campaign_id, epoch_num)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_epochs_camp ON epochs(campaign_id, epoch_num DESC)",
        """CREATE TABLE IF NOT EXISTS backlog_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            priority INTEGER NOT NULL DEFAULT 50,
            status TEXT NOT NULL DEFAULT 'pending',
            source TEXT NOT NULL DEFAULT 'initial',
            epoch_num INTEGER NOT NULL DEFAULT 0,
            files_hint_json TEXT NOT NULL DEFAULT '[]',
            signature_hash TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_backlog_camp ON backlog_items(campaign_id, status, priority ASC, id ASC)",
        """CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            scope_id TEXT NOT NULL DEFAULT '',
            epoch_num INTEGER NOT NULL DEFAULT 0,
            event_type TEXT NOT NULL,
            actor TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}'
        )""",
        "CREATE INDEX IF NOT EXISTS idx_events_scope ON events(scope_id, seq ASC)",
    ):
        conn.execute(stmt)
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5("
            "fact_id UNINDEXED, scope_id UNINDEXED, namespace, key, value_text, kind)"
        )
    except sqlite3.OperationalError:
        pass
    for table, specs in _V18_COLUMNS.items():
        existing = _cols(conn, table)
        if not existing:
            continue
        for col, ddl in specs:
            if col not in existing:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {ddl}')


def ensure_v19_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure v19.0 merge_queue, pending_external_actions, audit_chain, and additive columns."""
    for stmt in (
        """CREATE TABLE IF NOT EXISTS merge_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT NOT NULL DEFAULT '',
            step_id INTEGER NOT NULL DEFAULT 0,
            lane_name TEXT NOT NULL DEFAULT '',
            branch_name TEXT NOT NULL DEFAULT '',
            base_sha TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'queued',
            conflict_files_json TEXT NOT NULL DEFAULT '[]',
            resolution_summary TEXT NOT NULL DEFAULT '',
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_mq_scope ON merge_queue(scope_id, state, id ASC)",
        """CREATE TABLE IF NOT EXISTS pending_external_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT NOT NULL DEFAULT '',
            epoch_num INTEGER NOT NULL DEFAULT 0,
            actor_session TEXT NOT NULL DEFAULT '',
            tool_name TEXT NOT NULL DEFAULT '',
            args_json TEXT NOT NULL DEFAULT '{}',
            args_sha256 TEXT NOT NULL DEFAULT '',
            tier INTEGER NOT NULL DEFAULT 3,
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_ts REAL NOT NULL,
            resolved_ts REAL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_pea_scope ON pending_external_actions(scope_id, status, id ASC)",
        """CREATE TABLE IF NOT EXISTS audit_chain (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            scope_id TEXT NOT NULL DEFAULT '',
            epoch_num INTEGER NOT NULL DEFAULT 0,
            actor_session TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT '',
            event_type TEXT NOT NULL DEFAULT '',
            tool_name TEXT NOT NULL DEFAULT '',
            args_sha256 TEXT NOT NULL DEFAULT '',
            decision TEXT NOT NULL DEFAULT 'allow',
            reason TEXT NOT NULL DEFAULT '',
            cost_usd REAL NOT NULL DEFAULT 0.0,
            prev_hash TEXT NOT NULL DEFAULT '',
            entry_hash TEXT NOT NULL DEFAULT ''
        )""",
        "CREATE INDEX IF NOT EXISTS idx_audit_scope ON audit_chain(scope_id, seq ASC)",
    ):
        conn.execute(stmt)
    for table, specs in _V19_COLUMNS.items():
        existing = _cols(conn, table)
        if not existing:
            continue
        for col, ddl in specs:
            if col not in existing:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {ddl}')


def ensure_v20_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure v20.0 additive columns (scopes.paused_pods_json)."""
    for table, specs in _V20_COLUMNS.items():
        existing = _cols(conn, table)
        if not existing:
            continue
        for col, ddl in specs:
            if col not in existing:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {ddl}')


def ensure_v7_columns(conn: sqlite3.Connection) -> None:
    """Idempotently add v7.1/v7.2/v10.0 additive columns, indexes, and per-root board_seq backfill."""
    for table, specs in _V71_COLUMNS.items():
        existing = _cols(conn, table)
        if not existing:
            continue
        for col, ddl in specs:
            if col not in existing:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {ddl}')
    conn.execute("CREATE INDEX IF NOT EXISTS idx_roster_tip ON roster(tip_session_id)")
    ensure_v10_columns(conn)
    _backfill_board_seq(conn)


_ensure_v7_columns = ensure_v7_columns


def migrate_v6_to_v7(conn: sqlite3.Connection) -> bool:
    """Idempotently initialize v7 schema or migrate a v6/hybrid DB in place under BEGIN IMMEDIATE."""
    _begin_immediate(conn)
    try:
        objs = _objects(conn)
        tables = objs["table"]
        legacy_present = tables & set(_LEGACY_TABLES)
        if not legacy_present and ("scopes" in tables or not tables):
            for stmt in SCHEMA_STATEMENTS:
                conn.execute(stmt)
            ensure_v7_columns(conn)
            ensure_v18_schema(conn)
            ensure_v19_schema(conn)
            ensure_v20_schema(conn)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
            return False

        for trig in ("trg_messages_trail", "trg_events_trail", *objs["trigger"]):
            conn.execute(f'DROP TRIGGER IF EXISTS "{trig}"')
        for view in ("trail", *objs["view"]):
            conn.execute(f'DROP VIEW IF EXISTS "{view}"')
        for tbl in _SHARED_TABLES:
            if tbl in tables and f"_v6_{tbl}" not in tables and "scope_id" not in _cols(conn, tbl):
                conn.execute(f'ALTER TABLE "{tbl}" RENAME TO "_v6_{tbl}"')
        for stmt in SCHEMA_STATEMENTS:
            conn.execute(stmt)
        ensure_v7_columns(conn)
        tables_now = _objects(conn)["table"]
        if "swarms" in tables_now or "slots" in tables_now or "_v6_steps" in tables_now:
            _migrate_swarms_and_slots(conn, tables_now)
        _migrate_rest(conn, tables_now)
        _backfill_board_seq(conn)
        for tbl in _SHARED_TABLES:
            conn.execute(f'DROP TABLE IF EXISTS "_v6_{tbl}"')
        for tbl in _LEGACY_TABLES:
            conn.execute(f'DROP TABLE IF EXISTS "{tbl}"')
        ensure_v18_schema(conn)
        ensure_v19_schema(conn)
        ensure_v20_schema(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
        return True
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise

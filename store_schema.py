"""Swarm bus SQLite schema (v12 + v24 scale tables: 25 tables, 0 views, 0 triggers) and zero-payload lineage router schema."""
from __future__ import annotations

import importlib.util
import os
import random
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 12
#: Additive lineage revision. v1 = zero-payload routing; v2 adds ``swarm_catalog`` and
#: ``workspace_locks`` for cross-session history and the same-repo collision guard (plus the
#: additive Wave 28.3 ``space_bindings`` table for conversation -> Topic/Named Space bindings).
#: The v2 DDL lives in ``_bus/lineage.py`` (``ensure_lineage_v2``) so it has exactly one owner;
#: this module keeps the base routing statements and the version every reader must agree on.
LINEAGE_SCHEMA_VERSION = 2
LINEAGE_TABLES = (
    "session_routes",
    "active_roots",
    "scope_routes",
    "swarm_catalog",
    "workspace_locks",
    "space_bindings",
)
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
        domain_profile TEXT NOT NULL DEFAULT 'auto',
        budget_json TEXT NOT NULL DEFAULT '{}',
        domain_pack TEXT NOT NULL DEFAULT '',
        oracle_manifest_json TEXT NOT NULL DEFAULT '{}',
        paused_pods_json TEXT NOT NULL DEFAULT '[]',
        close_capsule_json TEXT NOT NULL DEFAULT '{}'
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
        race_group TEXT NOT NULL DEFAULT '',
        edges_json TEXT NOT NULL DEFAULT '[]',
        subscribe_facts_json TEXT NOT NULL DEFAULT '[]',
        author_model_family TEXT NOT NULL DEFAULT '',
        orphaned INTEGER NOT NULL DEFAULT 0,
        wave_num INTEGER NOT NULL DEFAULT 1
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
        boot_epoch_id TEXT NOT NULL DEFAULT '',
        orphaned INTEGER NOT NULL DEFAULT 0,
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
    """CREATE TABLE IF NOT EXISTS claim_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scope_id TEXT NOT NULL,
        item TEXT NOT NULL,
        holder_session TEXT NOT NULL DEFAULT '',
        holder_name TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL,
        actor_session TEXT NOT NULL DEFAULT '',
        lease_gen INTEGER NOT NULL DEFAULT 1,
        ts REAL NOT NULL,
        expires_ts REAL NOT NULL DEFAULT 0.0,
        meta_json TEXT NOT NULL DEFAULT '{}'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_claim_history_scope ON claim_history(scope_id, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_claim_history_item ON claim_history(scope_id, item, id DESC)",
    """CREATE TABLE IF NOT EXISTS worktrees (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scope_id TEXT NOT NULL,
        step_id INTEGER NOT NULL DEFAULT 0,
        lane_key TEXT NOT NULL DEFAULT '',
        wt_path TEXT NOT NULL DEFAULT '',
        branch_name TEXT NOT NULL DEFAULT '',
        base_sha TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active',
        created_ts REAL NOT NULL,
        cleaned_ts REAL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_worktrees_scope ON worktrees(scope_id, status, step_id)",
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
        supersedes_id INTEGER NOT NULL DEFAULT 0,
        trust_origin TEXT NOT NULL DEFAULT 'human_direct', created_ts REAL NOT NULL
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
        blind_round INTEGER NOT NULL DEFAULT 0, protected_dissent INTEGER NOT NULL DEFAULT 0,
        commitments_json TEXT NOT NULL DEFAULT '[]', dissents_json TEXT NOT NULL DEFAULT '[]',
        created_ts REAL NOT NULL, updated_ts REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_reviews_scope ON reviews(scope_id, artifact_ref, state, id DESC)",
    """CREATE TABLE IF NOT EXISTS scope_counters (
        root_swarm_id TEXT PRIMARY KEY,
        next_board_seq INTEGER NOT NULL DEFAULT 0,
        claims_version INTEGER NOT NULL DEFAULT 0,
        updated_ts REAL NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS runtime_kv (
        scope_id TEXT NOT NULL,
        key TEXT NOT NULL,
        value_json TEXT NOT NULL,
        updated_ts REAL NOT NULL DEFAULT 0,
        PRIMARY KEY(scope_id, key)
    )""",
    """CREATE TABLE IF NOT EXISTS member_snapshots (
        scope_id TEXT NOT NULL,
        child_session TEXT NOT NULL,
        root_swarm_id TEXT NOT NULL DEFAULT '',
        tip_session_id TEXT NOT NULL DEFAULT '',
        role_name TEXT NOT NULL DEFAULT '',
        role_profile TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        input_tokens INTEGER NOT NULL DEFAULT 0,
        cached_tokens INTEGER NOT NULL DEFAULT 0,
        cache_write_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        reasoning_tokens INTEGER NOT NULL DEFAULT 0,
        calls INTEGER NOT NULL DEFAULT 0,
        tool_calls INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0.0,
        turns INTEGER NOT NULL DEFAULT 0,
        deliverables_json TEXT NOT NULL DEFAULT '[]',
        digest_json TEXT NOT NULL DEFAULT '{}',
        source TEXT NOT NULL DEFAULT '',
        started_ts REAL NOT NULL DEFAULT 0.0,
        stopped_ts REAL,
        captured_ts REAL NOT NULL,
        PRIMARY KEY (scope_id, child_session)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_member_snapshots_root ON member_snapshots(root_swarm_id, scope_id)",
    "CREATE INDEX IF NOT EXISTS idx_member_snapshots_session ON member_snapshots(child_session)",
)
SCHEMA_V9 = ";\n".join(SCHEMA_STATEMENTS) + ";\n"
SCHEMA_V8 = SCHEMA_V9
SCHEMA_V7 = SCHEMA_V9
V7_TABLES = ("scopes", "steps", "roster", "messages", "cursors", "claims", "artifacts")
V12_TABLES = ("facts", "artifact_annotations", "reviews")
V18_TABLES = ("campaigns", "epochs", "backlog_items", "events")
V19_TABLES = ("merge_queue", "pending_external_actions", "audit_chain", "audit_chain_anchor")
V8_TABLES = ("claim_history", "worktrees")
V24_TABLES = ("scope_counters", "runtime_kv")
V9_TABLES = ("member_snapshots",)
#: Wave 28.7 (Board 2.0) additive table: zero-token reactions on board messages.
V10_TABLES = ("message_reactions",)
#: Wave 28.8 (Orchestration 2.0) additive table: first-class workstreams.
V11_TABLES = ("workstreams",)
#: Wave 28.16 (Steward Guild RSI) additive table: 3-run canary probation ledger.
V12_RSI_TABLES = ("rsi_mutations",)
#: Alias kept for callers that name the table group after the Steward Guild.
STEWARD_RSI_TABLES = V12_RSI_TABLES
ALL_TABLES = (
    V7_TABLES
    + V12_TABLES
    + V18_TABLES
    + V19_TABLES
    + V8_TABLES
    + V24_TABLES
    + V9_TABLES
    + V10_TABLES
    + V11_TABLES
    + V12_RSI_TABLES
)
_SHARED_TABLES = ("steps", "roster", "messages", "cursors", "claims", "artifacts", "events")
_LEGACY_TABLES = ("counters", "wakes", "acked", "threads", "notes", "escalations", "slots", "swarms", "members")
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
    "facts": (
        ("trust_origin", "TEXT NOT NULL DEFAULT 'human_direct'"),
    ),
    # Wave 28.10: blind commit-before-read rounds and the Protected Minority Dissent Box.
    "reviews": (
        ("blind_round", "INTEGER NOT NULL DEFAULT 0"),
        ("protected_dissent", "INTEGER NOT NULL DEFAULT 0"),
        ("commitments_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("dissents_json", "TEXT NOT NULL DEFAULT '[]'"),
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
_V8_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "roster": (
        ("boot_epoch_id", "TEXT DEFAULT ''"),
        ("owner_pid", "INTEGER DEFAULT 0"),
        ("orphaned", "INTEGER DEFAULT 0"),
    ),
    "steps": (
        ("orphaned", "INTEGER DEFAULT 0"),
        ("wave_num", "INTEGER DEFAULT 1"),
    ),
}
#: v9.0 dual-database lifecycle sync: the close capsule lives beside the scope row, and the
#: per-member telemetry snapshot is a child table (``member_snapshots``). Both are additive: a v8
#: reader that never selects the column keeps working against an upgraded database.
_V9_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "scopes": (
        ("close_capsule_json", "TEXT NOT NULL DEFAULT '{}'"),
    ),
}
#: Wave 28.7 (Board 2.0) additive messaging columns. ``channel`` already exists on the
#: base messages table; it is listed here as well so pre-channel databases upgrade in
#: the same idempotent pass.
_V10_MESSAGE_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "messages": (
        ("channel", "TEXT NOT NULL DEFAULT 'main'"),
        ("thread_kind", "TEXT NOT NULL DEFAULT ''"),
        ("mentions_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("cc_mentions_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("read_by_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("acted_by_json", "TEXT NOT NULL DEFAULT '{}'"),
    ),
}
_V10_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS message_reactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scope_id TEXT NOT NULL,
        message_id INTEGER NOT NULL,
        reaction TEXT NOT NULL DEFAULT '',
        actor_session TEXT NOT NULL DEFAULT '',
        actor_name TEXT NOT NULL DEFAULT '',
        ts REAL NOT NULL,
        UNIQUE (scope_id, message_id, actor_session)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_message_reactions_msg ON message_reactions(scope_id, message_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_message_reactions_actor ON message_reactions(scope_id, actor_session, ts DESC)",
)
#: Wave 28.8 (Orchestration 2.0, schema v11): first-class workstream containers.
_V11_WORKSTREAM_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS workstreams (
        ws_id TEXT PRIMARY KEY,
        scope_id TEXT,
        slug TEXT,
        title TEXT,
        lead_session TEXT,
        owned_globs_json TEXT,
        integrate_branch TEXT,
        contract_ids_json TEXT,
        state TEXT,
        verified INTEGER DEFAULT 0,
        health_json TEXT,
        created_ts REAL,
        updated_ts REAL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_workstreams_scope ON workstreams(scope_id, state)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_workstreams_slug ON workstreams(scope_id, slug)",
)
#: Wave 28.16 (Steward Guild RSI, schema v12): canary probation ledger for every
#: ``@warden``-approved Steward mutation. ``before_snapshot`` holds the exact pre-edit
#: text (``before_existed=0`` when the target did not exist) so a regression can be
#: rolled back atomically to the byte. ``status`` is one of ``proposed``, ``canary``,
#: ``promoted``, ``auto_reverted``, ``rejected`` or ``reverted``.
_V12_RSI_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS rsi_mutations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scope_id TEXT NOT NULL DEFAULT '',
        root_swarm_id TEXT NOT NULL DEFAULT '',
        project_root TEXT NOT NULL DEFAULT '',
        steward TEXT NOT NULL DEFAULT '',
        target_path TEXT NOT NULL DEFAULT '',
        proposal_json TEXT NOT NULL DEFAULT '{}',
        before_snapshot TEXT NOT NULL DEFAULT '',
        after_snapshot TEXT NOT NULL DEFAULT '',
        before_existed INTEGER NOT NULL DEFAULT 0,
        before_sha256 TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'proposed',
        rsi_mode TEXT NOT NULL DEFAULT 'canary_auto',
        baseline_metrics_json TEXT NOT NULL DEFAULT '{}',
        observed_metrics_json TEXT NOT NULL DEFAULT '{}',
        required_runs INTEGER NOT NULL DEFAULT 3,
        matching_runs INTEGER NOT NULL DEFAULT 0,
        undo_count INTEGER NOT NULL DEFAULT 0,
        regression_count INTEGER NOT NULL DEFAULT 0,
        signature_hash TEXT NOT NULL DEFAULT '',
        reason TEXT NOT NULL DEFAULT '',
        meta_json TEXT NOT NULL DEFAULT '{}',
        created_ts REAL NOT NULL,
        updated_ts REAL NOT NULL,
        decided_ts REAL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_rsi_mutations_scope ON rsi_mutations(scope_id, status, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_rsi_mutations_steward ON rsi_mutations(steward, status, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_rsi_mutations_signature ON rsi_mutations(signature_hash, status)",
)


def _strip_claim_trailing_wildcards(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    fwd = txt.replace("\\", "/")
    is_unc = fwd.startswith("//")
    while True:
        if fwd in ("/", "/*", "/**"):
            return "/"
        if len(fwd) == 2 and fwd[1] == ":" and fwd[0].isalpha():
            return fwd + "/"
        if len(fwd) >= 3 and fwd[1] == ":" and fwd[0].isalpha() and fwd[2:] in ("/", "/*", "/**", "/*/"):
            return fwd[:2] + "/"
        if fwd in (".", "./", "./*", "./**", "*", "**"):
            return "."
        if fwd.endswith("/**"):
            fwd = fwd[:-3] or "/"
            continue
        if fwd.endswith("/*"):
            fwd = fwd[:-2] or "/"
            continue
        if len(fwd) > 1 and fwd.endswith("/"):
            if not (is_unc and fwd.count("/") <= 3):
                fwd = fwd.rstrip("/") or "/"
                continue
        break
    return fwd


def normalize_claim_item(item: str) -> str:
    """Canonicalize a claim path/glob so dir, dir/, dir/*, and dir/** produce identical keys.

    Canonical Unicode (NFC) and POSIX forward slashes (``/``) are applied so an NFD spelling
    typed on macOS, a Windows backslash spelling, and an NFC spelling elsewhere compare equal.
    Casing is deliberately *preserved* here: the stored claim row keeps the holder's display
    spelling, and case folding happens only in comparison keys (``path_utils.path_compare_key``).
    """
    import posixpath
    import re as _re

    cleaned = _strip_claim_trailing_wildcards(item)
    if not cleaned:
        return ""
    s = unicodedata.normalize("NFC", cleaned).replace("\\", "/")
    # Strip Win32 verbatim extended-length prefixes (//?/UNC/server/share or //?/C:/...).
    if s.lower().startswith("//?/unc/"):
        s = "//" + s[8:]
    elif s.startswith("//?/") and len(s) >= 6 and s[4].isalpha() and s[5] == ":":
        s = s[4:]
    # Normalize MSYS/Git-Bash drive prefix /c/foo -> C:/foo.
    m_msys = _re.match(r"^/([a-zA-Z])(/.*)?$", s)
    if m_msys and os.name == "nt":
        s = f"{m_msys.group(1).upper()}:{m_msys.group(2) or '/'}"
    # Preserve drive prefix / UNC root while collapsing '.' / '..' / duplicate slashes.
    m_drv = _re.match(r"^([a-zA-Z]:)(/.*)?$", s)
    if m_drv:
        drv = m_drv.group(1)
        rest = posixpath.normpath(m_drv.group(2) or "/")
        return drv + (rest if rest.startswith("/") else "/" + rest)
    if s.startswith("//"):
        normed = "//" + posixpath.normpath(s[2:].lstrip("/"))
        return normed
    return posixpath.normpath(s)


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
        conn.rollback()
    last: Exception | None = None
    for i in range(max(1, int(attempts or 1))):
        try:
            conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "locked" not in msg and "busy" not in msg:
                raise
            last = exc
            base = min(0.5, 0.01 * (2 ** min(i, 6)))
            time.sleep(base * (0.75 + 0.5 * random.random()))
    raise last if last else sqlite3.OperationalError("BEGIN IMMEDIATE failed")


def _load_legacy_migrate() -> Any:
    try:
        from . import legacy_v6_migrate as _lm
        return _lm
    except ImportError:
        existing = sys.modules.get("hermes_swarm_legacy_v6_migrate") or sys.modules.get("legacy_v6_migrate")
        if existing is not None:
            return existing
        fp = Path(__file__).resolve().parent / "legacy_v6_migrate.py"
        spec = importlib.util.spec_from_file_location("hermes_swarm_legacy_v6_migrate", fp)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["hermes_swarm_legacy_v6_migrate"] = mod
        spec.loader.exec_module(mod)
        return mod


def _apply_additive_columns(conn: sqlite3.Connection, col_map: dict[str, tuple[tuple[str, str], ...]]) -> None:
    for table, specs in col_map.items():
        existing = _cols(conn, table)
        if not existing:
            continue
        for col, ddl in specs:
            if col not in existing:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {ddl}')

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
        # v2 (catalog + workspace locks) has one owner: ``_bus/lineage.ensure_lineage_v2``. Imported
        # lazily so this module stays importable on its own (tests, tooling) without the bus package.
        try:
            from ._bus.lineage import ensure_lineage_v2 as _ensure_lineage_v2

            _ensure_lineage_v2(conn)
        except Exception:
            pass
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
            supersedes_id INTEGER NOT NULL DEFAULT 0,
            trust_origin TEXT NOT NULL DEFAULT 'human_direct', created_ts REAL NOT NULL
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
            blind_round INTEGER NOT NULL DEFAULT 0, protected_dissent INTEGER NOT NULL DEFAULT 0,
            commitments_json TEXT NOT NULL DEFAULT '[]', dissents_json TEXT NOT NULL DEFAULT '[]',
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
        "CREATE INDEX IF NOT EXISTS idx_audit_actor_ts ON audit_chain(actor_session, ts)",
        """CREATE TABLE IF NOT EXISTS audit_chain_anchor (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            chain_count INTEGER NOT NULL,
            head_seq INTEGER NOT NULL,
            head_hash TEXT NOT NULL,
            generation INTEGER NOT NULL DEFAULT 1,
            reset_count INTEGER NOT NULL DEFAULT 0,
            updated_ts REAL NOT NULL
        )""",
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
    _apply_additive_columns(conn, _V20_COLUMNS)


def ensure_v8_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure v8 claim_history, worktrees, boot_epoch_id, orphaned, and wave_num columns."""
    for stmt in (
        """CREATE TABLE IF NOT EXISTS claim_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT NOT NULL,
            item TEXT NOT NULL,
            holder_session TEXT NOT NULL DEFAULT '',
            holder_name TEXT NOT NULL DEFAULT '',
            action TEXT NOT NULL,
            actor_session TEXT NOT NULL DEFAULT '',
            lease_gen INTEGER NOT NULL DEFAULT 1,
            ts REAL NOT NULL,
            expires_ts REAL NOT NULL DEFAULT 0.0,
            meta_json TEXT NOT NULL DEFAULT '{}'
        )""",
        "CREATE INDEX IF NOT EXISTS idx_claim_history_scope ON claim_history(scope_id, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_claim_history_item ON claim_history(scope_id, item, id DESC)",
        """CREATE TABLE IF NOT EXISTS worktrees (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope_id TEXT NOT NULL,
            step_id INTEGER NOT NULL DEFAULT 0,
            lane_key TEXT NOT NULL DEFAULT '',
            wt_path TEXT NOT NULL DEFAULT '',
            branch_name TEXT NOT NULL DEFAULT '',
            base_sha TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            created_ts REAL NOT NULL,
            cleaned_ts REAL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_worktrees_scope ON worktrees(scope_id, status, step_id)",
    ):
        conn.execute(stmt)
    _apply_additive_columns(conn, _V8_COLUMNS)


def ensure_v24_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure v24 scale tables (scope_counters and runtime_kv)."""
    for stmt in (
        """CREATE TABLE IF NOT EXISTS scope_counters (
            root_swarm_id TEXT PRIMARY KEY,
            next_board_seq INTEGER NOT NULL DEFAULT 0,
            claims_version INTEGER NOT NULL DEFAULT 0,
            updated_ts REAL NOT NULL DEFAULT 0
        )""",
        """CREATE TABLE IF NOT EXISTS runtime_kv (
            scope_id TEXT NOT NULL,
            key TEXT NOT NULL,
            value_json TEXT NOT NULL,
            updated_ts REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(scope_id, key)
        )""",
    ):
        conn.execute(stmt)


def ensure_v9_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure the v9.0 dual-database lifecycle tables (``member_snapshots``, capsule column)."""
    for stmt in (
        """CREATE TABLE IF NOT EXISTS member_snapshots (
            scope_id TEXT NOT NULL,
            child_session TEXT NOT NULL,
            root_swarm_id TEXT NOT NULL DEFAULT '',
            tip_session_id TEXT NOT NULL DEFAULT '',
            role_name TEXT NOT NULL DEFAULT '',
            role_profile TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            input_tokens INTEGER NOT NULL DEFAULT 0,
            cached_tokens INTEGER NOT NULL DEFAULT 0,
            cache_write_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            reasoning_tokens INTEGER NOT NULL DEFAULT 0,
            calls INTEGER NOT NULL DEFAULT 0,
            tool_calls INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL NOT NULL DEFAULT 0.0,
            turns INTEGER NOT NULL DEFAULT 0,
            deliverables_json TEXT NOT NULL DEFAULT '[]',
            digest_json TEXT NOT NULL DEFAULT '{}',
            source TEXT NOT NULL DEFAULT '',
            started_ts REAL NOT NULL DEFAULT 0.0,
            stopped_ts REAL,
            captured_ts REAL NOT NULL,
            PRIMARY KEY (scope_id, child_session)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_member_snapshots_root ON member_snapshots(root_swarm_id, scope_id)",
        "CREATE INDEX IF NOT EXISTS idx_member_snapshots_session ON member_snapshots(child_session)",
    ):
        conn.execute(stmt)
    _apply_additive_columns(conn, _V9_COLUMNS)


def ensure_v10_board_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure Wave 28.7 (schema v10) Board 2.0 messaging columns and reactions table."""
    for stmt in _V10_SCHEMA_STATEMENTS:
        conn.execute(stmt)
    _apply_additive_columns(conn, _V10_MESSAGE_COLUMNS)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_channel ON messages(scope_id, channel, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_thread_kind ON messages(scope_id, thread_kind, thread_id)")


def ensure_v11_workstreams_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure Wave 28.8 (schema v11) first-class workstreams table and indexes."""
    for stmt in _V11_WORKSTREAM_SCHEMA_STATEMENTS:
        conn.execute(stmt)


def ensure_v12_rsi_schema(conn: sqlite3.Connection) -> None:
    """Idempotently ensure Wave 28.16 (schema v12) ``rsi_mutations`` canary ledger table."""
    for stmt in _V12_RSI_SCHEMA_STATEMENTS:
        conn.execute(stmt)


def ensure_v7_columns(conn: sqlite3.Connection) -> None:
    """Idempotently add v7.1/v7.2/v10.0 additive columns, indexes, and per-root board_seq backfill."""
    _apply_additive_columns(conn, _V71_COLUMNS)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_roster_tip ON roster(tip_session_id)")
    ensure_v10_columns(conn)
    _backfill_board_seq(conn)
    ensure_v10_board_schema(conn)


_ensure_v7_columns = ensure_v7_columns


def _ensure_all_v8(conn: sqlite3.Connection) -> None:
    for stmt in SCHEMA_STATEMENTS:
        conn.execute(stmt)
    ensure_v7_columns(conn)
    ensure_v18_schema(conn)
    ensure_v19_schema(conn)
    ensure_v20_schema(conn)
    ensure_v8_schema(conn)
    ensure_v24_schema(conn)
    ensure_v9_schema(conn)
    ensure_v11_workstreams_schema(conn)
    ensure_v12_rsi_schema(conn)


def ensure_schema(conn: sqlite3.Connection) -> bool:
    """Idempotently initialize v8 schema or upgrade legacy v6/v7/hybrid DBs under BEGIN IMMEDIATE."""
    _begin_immediate(conn)
    try:
        uv_row = conn.execute("PRAGMA user_version").fetchone()
        user_ver = int(uv_row[0] if uv_row else 0)
        objs = _objects(conn)
        tables = objs["table"]
        legacy_present = bool(tables & set(_LEGACY_TABLES))
        has_v6_shared = any(
            tbl in tables and "scope_id" not in _cols(conn, tbl)
            for tbl in _SHARED_TABLES
        )
        if (user_ver < 7 and (legacy_present or has_v6_shared)) or legacy_present or has_v6_shared:
            legacy_mod = _load_legacy_migrate()
            legacy_mod.migrate_legacy_v6(
                conn,
                ensure_base_schema_fn=_ensure_all_v8,
                normalize_claim_fn=normalize_claim_item,
                backfill_board_seq_fn=_backfill_board_seq,
            )
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
            return True
        _ensure_all_v8(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
        return False
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


migrate_v6_to_v7 = ensure_schema
migrate_to_v8 = ensure_schema

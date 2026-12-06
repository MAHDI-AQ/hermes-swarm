"""The board's payload, in one place, with no transport attached.

This module is the whole read side of the desktop half: given an open v7.0 bus
connection and a room, it answers the document the panel renders. It owns no
socket, mints no token, starts no thread and writes nothing — every query is
strictly read-only against the 7-table ``SCHEMA_V7`` store, so a board left open
on a screen can never advance a cursor or mutate state.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# The store is a module, not a package: the plugin loads it as part of itself,
# and the dashboard API loads this file by path (it has no package to be part
# of). One key, so both doors get the same object — bus keeps process state.
BUS_MODULE_KEY = "hermes_swarm_bus_for_api"

API_VERSION = 3
FEED_LIMIT = 200
STALL_AFTER_SECONDS = 900

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")


def load_bus():
    """``bus.py`` beside this file, loaded once per process."""
    if BUS_MODULE_KEY in sys.modules:
        return sys.modules[BUS_MODULE_KEY]
    path = Path(__file__).resolve().parent / "bus.py"
    spec = importlib.util.spec_from_file_location(BUS_MODULE_KEY, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[BUS_MODULE_KEY] = module
    spec.loader.exec_module(module)
    return module


try:  # loaded as part of the plugin package
    from . import bus as _bus
except ImportError:  # loaded by path, by the dashboard API
    _bus = None  # lazy-loaded via load_bus() only when a caller needs bus helpers


def _short(session: str, n: int = 8) -> str:
    return session[-n:] if len(session) > n else session


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _json_load(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        return Path(env)
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            candidate = Path(local_app) / "hermes"
            if candidate.exists():
                return candidate
    return Path.home() / ".hermes"


def _state_db_path() -> Path:
    return _hermes_home() / "state.db"


def _live_telemetry_fn():
    """Return ``__init__.get_live_telemetry`` if the plugin module is loaded."""
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        fn = getattr(mod, "get_live_telemetry", None)
        if callable(fn) and (
            getattr(mod, "PLUGIN_NAME", None) in ("hermes-swarm", "swarm-bus")
            or getattr(mod, "VERSION", None) is not None
        ):
            return fn
    return None


def _ends_with_question(text: str) -> bool:
    """True iff text ends with '?' outside fenced/inline code blocks and blockquotes."""
    if not text:
        return False
    stripped = _FENCED_CODE_RE.sub("", str(text))
    kept_lines = [
        line for line in stripped.splitlines()
        if not line.lstrip().startswith(">")
    ]
    cleaned = _INLINE_CODE_RE.sub("", "\n".join(kept_lines)).strip()
    return cleaned.endswith("?")


def _gate_label(requires_verdict: Any, evidence_cmd: Any) -> str:
    parts: list[str] = []
    if requires_verdict:
        parts.append("verdict")
    cmd = str(evidence_cmd or "").strip()
    if cmd:
        parts.append(f"cmd:{cmd[:28]}")
    return " + ".join(parts)


def _viewer_belongs_to_root(conn: Any, root_swarm_id: str, viewer: str) -> bool:
    if not root_swarm_id or not viewer:
        return False
    row = conn.execute(
        "SELECT 1 FROM scopes WHERE root_swarm_id=? AND owner_session=? LIMIT 1",
        (root_swarm_id, viewer),
    ).fetchone()
    if row is not None:
        return True
    row = conn.execute(
        "SELECT 1 FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
        "WHERE s.root_swarm_id=? AND r.child_session=? LIMIT 1",
        (root_swarm_id, viewer),
    ).fetchone()
    return row is not None


def _resolve_root_ref(conn: Any, swarm_ref: str) -> str | None:
    if not swarm_ref:
        return None
    row = conn.execute(
        "SELECT root_swarm_id FROM scopes "
        "WHERE root_swarm_id=? OR scope_id=? "
        "ORDER BY depth ASC, created_ts DESC LIMIT 1",
        (swarm_ref, swarm_ref),
    ).fetchone()
    if row is not None:
        return str(row[0])
    if len(swarm_ref) >= 4:
        rows = conn.execute(
            "SELECT DISTINCT root_swarm_id FROM scopes "
            "WHERE root_swarm_id LIKE ? ORDER BY created_ts DESC LIMIT 2",
            (f"%{swarm_ref}",),
        ).fetchall()
        if len(rows) == 1:
            return str(rows[0][0])
    return None


def resolve_room(conn: Any, swarm_ref: str = "", viewer: str = "") -> str | None:
    """Strictly resolve the root swarm for ``viewer`` (and optional ``swarm_ref``).

    NEVER falls back to the newest room when ``viewer`` is empty or unknown.
    Returns ``None`` unless ``viewer`` matches a valid scope's ``owner_session``
    or roster ``child_session``. When ``swarm_ref`` is provided, ``viewer`` MUST
    belong to that ``root_swarm_id``.
    """
    ref = (swarm_ref or "").strip()
    who = (viewer or "").strip()
    if not who:
        return None

    if ref:
        root_id = _resolve_root_ref(conn, ref)
        if not root_id:
            return None
        return root_id if _viewer_belongs_to_root(conn, root_id, who) else None

    # Primary/root owner first (prefer open, newest)
    row = conn.execute(
        "SELECT root_swarm_id FROM scopes WHERE owner_session=? AND depth=0 "
        "ORDER BY (state='open') DESC, created_ts DESC LIMIT 1",
        (who,),
    ).fetchone()
    if row is not None:
        return str(row[0])

    # Roster member (prefer open scope, non-retired, newest)
    row = conn.execute(
        "SELECT s.root_swarm_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
        "WHERE r.child_session=? "
        "ORDER BY (s.state='open') DESC, (r.state!='retired') DESC, r.started_ts DESC LIMIT 1",
        (who,),
    ).fetchone()
    if row is not None:
        return str(row[0])

    # Sub-scope owner
    row = conn.execute(
        "SELECT root_swarm_id FROM scopes WHERE owner_session=? "
        "ORDER BY (state='open') DESC, created_ts DESC LIMIT 1",
        (who,),
    ).fetchone()
    return str(row[0]) if row is not None else None


def head_seq_for_root(conn: Any, root_swarm_id: str) -> str:
    """Composite mutation watermark across scopes, steps, messages, artifacts, claims, roster."""
    scope_rows = conn.execute(
        "SELECT scope_id, state, COALESCE(closed_ts,0), COALESCE(plan_json,''), "
        "COALESCE(summary,''), COALESCE(vision_anchor_json,'') "
        "FROM scopes WHERE root_swarm_id=? ORDER BY scope_id ASC",
        (root_swarm_id,),
    ).fetchall()
    if not scope_rows:
        return "0:empty"

    scope_ids = [str(r[0]) for r in scope_rows]
    marks = ",".join("?" * len(scope_ids))
    h = hashlib.sha256()

    for r in scope_rows:
        h.update(f"sc:{r[0]}:{r[1]}:{r[2]}:{len(str(r[3]))}:{len(str(r[4]))}:{len(str(r[5]))}|".encode("utf-8"))

    msg_row = conn.execute(
        f"SELECT COUNT(*), COALESCE(MAX(id),0) FROM messages WHERE scope_id IN ({marks})",
        scope_ids,
    ).fetchone()
    msg_cnt = int(msg_row[0]) if msg_row else 0
    msg_max = int(msg_row[1]) if msg_row else 0
    h.update(f"msg:{msg_cnt}:{msg_max}|".encode("utf-8"))

    for r in conn.execute(
        f"SELECT step_id, status, attempt, max_attempts, COALESCE(child_session,''), "
        f"COALESCE(started_ts,0), COALESCE(ended_ts,0), COALESCE(escalation_json,'') "
        f"FROM steps WHERE scope_id IN ({marks}) ORDER BY step_id ASC",
        scope_ids,
    ):
        h.update(f"st:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}:{r[5]}:{r[6]}:{len(str(r[7]))}|".encode("utf-8"))

    for r in conn.execute(
        f"SELECT scope_id, child_session, state, COALESCE(last_seen_ts,0), COALESCE(stopped_ts,0) "
        f"FROM roster WHERE scope_id IN ({marks}) ORDER BY scope_id ASC, child_session ASC",
        scope_ids,
    ):
        h.update(f"ro:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}|".encode("utf-8"))

    for r in conn.execute(
        f"SELECT scope_id, item, holder_session, lease_gen, expires_ts, COALESCE(heartbeat_ts,0), ts "
        f"FROM claims WHERE scope_id IN ({marks}) ORDER BY scope_id ASC, item ASC",
        scope_ids,
    ):
        h.update(f"cl:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}:{r[5]}:{r[6]}|".encode("utf-8"))

    art_row = conn.execute(
        f"SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(MAX(created_ts),0) "
        f"FROM artifacts WHERE scope_id IN ({marks})",
        scope_ids,
    ).fetchone()
    if art_row:
        h.update(f"ar:{art_row[0]}:{art_row[1]}:{art_row[2]}|".encode("utf-8"))

    return f"{msg_max}:{h.hexdigest()[:12]}"


def _scope_cost_map(conn: Any, scope_rows: list[dict[str, Any]]) -> dict[str, float]:
    """Best-effort read-only cost lookup per scope_id from live telemetry and state.db."""
    costs: dict[str, float] = {s["scope_id"]: 0.0 for s in scope_rows}
    if not scope_rows:
        return costs

    live_fn = _live_telemetry_fn()
    if live_fn is not None:
        try:
            live = live_fn()
            if isinstance(live, dict):
                scopes_live = live.get("scopes") if isinstance(live.get("scopes"), dict) else live
                for sid in list(costs):
                    entry = scopes_live.get(sid)
                    if isinstance(entry, dict):
                        costs[sid] += float(entry.get("cost_usd") or entry.get("estimated_cost_usd") or entry.get("cost") or 0.0)
        except Exception:
            pass

    state_path = _state_db_path()
    if not state_path.exists():
        return costs

    scope_ids = [s["scope_id"] for s in scope_rows]
    marks = ",".join("?" * len(scope_ids))
    sessions_by_scope: dict[str, set[str]] = {sid: set() for sid in scope_ids}
    all_sessions: set[str] = set()
    for r in conn.execute(
        f"SELECT scope_id, child_session FROM roster WHERE scope_id IN ({marks})",
        scope_ids,
    ):
        sid = str(r[0])
        cs = str(r[1] or "")
        if cs:
            sessions_by_scope.setdefault(sid, set()).add(cs)
            all_sessions.add(cs)

    if not all_sessions:
        return costs

    try:
        sconn = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
        sconn.execute("PRAGMA busy_timeout=5000")
        try:
            s_list = sorted(all_sessions)
            s_marks = ",".join("?" * len(s_list))
            session_costs: dict[str, float] = {}
            for sess_id, cost_val in sconn.execute(
                f"SELECT session_id, COALESCE(SUM(estimated_cost_usd),0.0) "
                f"FROM session_model_usage WHERE session_id IN ({s_marks}) GROUP BY session_id",
                s_list,
            ):
                session_costs[str(sess_id)] = float(cost_val or 0.0)
            for sid, sess_set in sessions_by_scope.items():
                db_cost = sum(session_costs.get(cs, 0.0) for cs in sess_set)
                # Prefer max of DB and live to avoid double counting while catching active sessions
                costs[sid] = round(max(costs.get(sid, 0.0), db_cost), 4)
        finally:
            sconn.close()
    except Exception:
        pass
    return costs


def _step_to_overview_state(step: dict[str, Any], has_evidence: bool = False) -> str:
    raw = str(step.get("status") or "pending").lower()
    if raw in ("done", "skipped"):
        return "done"
    if raw in ("waiting", "failed"):
        return "blocked"
    if raw == "active":
        profile = str(step.get("role_profile") or "").lower()
        if profile == "verifier" or (step.get("requires_verdict") and has_evidence):
            return "review"
        return "active"
    return "queued"


def _normalize_thread_state(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if s in ("done", "closed", "completed", "skipped"):
        return "done"
    if s in ("blocked", "waiting", "failed"):
        return "blocked"
    if s in ("review", "verifying"):
        return "review"
    if s in ("active", "running", "in_progress"):
        return "active"
    return "queued"


def _scope_label(row: dict[str, Any], step_names_by_id: dict[int, str]) -> str:
    pstep = row.get("parent_step_id")
    if pstep and int(pstep) in step_names_by_id:
        return step_names_by_id[int(pstep)]
    path = str(row.get("scope_path") or "").strip("/")
    if path:
        return path.split("/")[-1]
    if int(row.get("depth") or 0) == 0:
        return "Primary"
    return str(row.get("tier") or _short(row["scope_id"]))


def state_payload(
    conn: Any,
    root_swarm_id: str,
    viewer: str = "",
    scope_id: str = "",
    feed_limit: int = FEED_LIMIT,
) -> dict:
    """Everything the v7.0 board renders for ``root_swarm_id`` and ``active_scope``."""
    now = time.time()
    scope_sql_rows = conn.execute(
        "SELECT scope_id, root_swarm_id, parent_scope_id, parent_step_id, scope_path, "
        "depth, owner_session, tier, vision_anchor_json, plan_json, loop_spec_json, "
        "max_members, state, created_ts, closed_ts, closed_by, summary "
        "FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC, scope_id ASC",
        (root_swarm_id,),
    ).fetchall()
    if not scope_sql_rows:
        return no_room(viewer)

    all_scope_ids = [str(r["scope_id"]) for r in scope_sql_rows]
    marks = ",".join("?" * len(all_scope_ids))

    # Fetch all steps across the root tree once for sub-progress + tree labels
    all_steps_rows = conn.execute(
        f"SELECT step_id, scope_id, name, role_profile, kind, status, attempt, max_attempts, "
        f"depends_on_json, work_packet_json, requires_verdict, evidence_cmd, git_base_sha, "
        f"child_session, subagent_id, lane_key, started_ts, ended_ts, escalation_json "
        f"FROM steps WHERE scope_id IN ({marks}) ORDER BY step_id ASC",
        all_scope_ids,
    ).fetchall()

    steps_by_scope: dict[str, list[dict[str, Any]]] = {sid: [] for sid in all_scope_ids}
    step_by_id: dict[int, dict[str, Any]] = {}
    step_names_by_id: dict[int, str] = {}
    for sr in all_steps_rows:
        d = dict(sr)
        steps_by_scope.setdefault(str(d["scope_id"]), []).append(d)
        sid_int = int(d["step_id"])
        step_by_id[sid_int] = d
        step_names_by_id[sid_int] = str(d.get("name") or f"step-{sid_int}")

    raw_scopes: list[dict[str, Any]] = []
    scope_map: dict[str, dict[str, Any]] = {}
    root_scope: dict[str, Any] | None = None
    for r in scope_sql_rows:
        d = dict(r)
        d["vision_anchor"] = _json_load(d.get("vision_anchor_json"), {})
        d["plan"] = _json_load(d.get("plan_json"), {})
        d["loop_spec"] = _json_load(d.get("loop_spec_json"), {})
        d["label"] = _scope_label(d, step_names_by_id)
        raw_scopes.append(d)
        scope_map[str(d["scope_id"])] = d
        if root_scope is None or int(d.get("depth") or 0) == 0 or str(d["scope_id"]) == root_swarm_id:
            if int(d.get("depth") or 0) == 0 or root_scope is None:
                root_scope = d
    assert root_scope is not None

    scope_costs = _scope_cost_map(conn, raw_scopes)

    # Recursive cost helper per scope subtree
    children_by_parent: dict[str, list[str]] = {}
    child_scope_by_parent_step: dict[int, dict[str, Any]] = {}
    for sc in raw_scopes:
        psid = sc.get("parent_scope_id")
        if psid:
            children_by_parent.setdefault(str(psid), []).append(str(sc["scope_id"]))
        pstep = sc.get("parent_step_id")
        if pstep is not None:
            child_scope_by_parent_step[int(pstep)] = sc

    def _subtree_cost(sid: str) -> float:
        total = float(scope_costs.get(sid, 0.0))
        for cid in children_by_parent.get(sid, []):
            total += _subtree_cost(cid)
        return round(total, 4)

    # Fetch per-scope counts across the whole root tree for scopes_tree & tree_counts
    roster_counts_by_scope: dict[str, tuple[int, int]] = {}
    for rc_row in conn.execute(
        f"SELECT scope_id, COUNT(*), COALESCE(SUM(CASE WHEN state='active' THEN 1 ELSE 0 END), 0) "
        f"FROM roster WHERE scope_id IN ({marks}) GROUP BY scope_id",
        all_scope_ids,
    ):
        roster_counts_by_scope[str(rc_row[0])] = (int(rc_row[1] or 0), int(rc_row[2] or 0))

    msg_counts_by_scope: dict[str, int] = {}
    for mc_row in conn.execute(
        f"SELECT scope_id, COUNT(*) FROM messages WHERE scope_id IN ({marks}) GROUP BY scope_id",
        all_scope_ids,
    ):
        msg_counts_by_scope[str(mc_row[0])] = int(mc_row[1] or 0)

    claim_counts_by_scope: dict[str, int] = {}
    for cc_row in conn.execute(
        f"SELECT scope_id, COUNT(*) FROM claims WHERE scope_id IN ({marks}) AND expires_ts>? GROUP BY scope_id",
        (*all_scope_ids, now),
    ):
        claim_counts_by_scope[str(cc_row[0])] = int(cc_row[1] or 0)

    artifact_counts_by_scope: dict[str, int] = {}
    for ac_row in conn.execute(
        f"SELECT scope_id, COUNT(*) FROM artifacts WHERE scope_id IN ({marks}) GROUP BY scope_id",
        all_scope_ids,
    ):
        artifact_counts_by_scope[str(ac_row[0])] = int(ac_row[1] or 0)

    scopes_tree: list[dict[str, Any]] = []
    for sc in raw_scopes:
        sid = str(sc["scope_id"])
        sc_steps = steps_by_scope.get(sid, [])
        pstep = sc.get("parent_step_id")
        parent_step = step_by_id.get(int(pstep)) if pstep is not None else None
        m_cnt, a_cnt = roster_counts_by_scope.get(sid, (0, 0))
        scopes_tree.append(
            {
                "scope_id": sid,
                "root_swarm_id": str(sc["root_swarm_id"]),
                "parent_scope_id": sc.get("parent_scope_id"),
                "parent_step_id": sc.get("parent_step_id"),
                "scope_path": sc.get("scope_path") or "",
                "label": sc["label"],
                "depth": int(sc.get("depth") or 0),
                "owner_session": sc.get("owner_session") or "",
                "tier": sc.get("tier") or "B",
                "state": sc.get("state") or "open",
                "max_members": int(sc.get("max_members") or 0),
                "created_ts": sc.get("created_ts"),
                "closed_ts": sc.get("closed_ts"),
                "closed_by": sc.get("closed_by"),
                "summary": sc.get("summary") or "",
                "attempt": int(parent_step["attempt"]) if parent_step else 1,
                "max_attempts": int(parent_step["max_attempts"]) if parent_step else int((sc["loop_spec"] or {}).get("max_attempts") or 1),
                "cost_usd": _subtree_cost(sid),
                "children": children_by_parent.get(sid, []),
                "member_count": m_cnt,
                "active_count": a_cnt,
                "step_count": len(sc_steps),
                "message_count": msg_counts_by_scope.get(sid, 0),
                "claim_count": claim_counts_by_scope.get(sid, 0),
                "artifact_count": artifact_counts_by_scope.get(sid, 0),
                "step_counts": {
                    "total": len(sc_steps),
                    "done": sum(1 for x in sc_steps if x["status"] in ("done", "skipped")),
                    "active": sum(1 for x in sc_steps if x["status"] == "active"),
                    "waiting": sum(1 for x in sc_steps if x["status"] == "waiting"),
                    "failed": sum(1 for x in sc_steps if x["status"] == "failed"),
                },
            }
        )

    tree_counts = {
        "scopes": len(scopes_tree),
        "members": sum(s["member_count"] for s in scopes_tree),
        "active": sum(s["active_count"] for s in scopes_tree),
        "pending": sum(1 for x in all_steps_rows if x["status"] == "pending"),
        "steps": len(all_steps_rows),
        "messages": sum(s["message_count"] for s in scopes_tree),
        "claims": sum(s["claim_count"] for s in scopes_tree),
        "artifacts": sum(s["artifact_count"] for s in scopes_tree),
    }

    req_scope = (scope_id or "").strip()
    is_all_scopes = req_scope.lower() == "all"
    active_row = scope_map.get(req_scope) if (not is_all_scopes and req_scope and req_scope in scope_map) else root_scope
    active_scope_id = "all" if is_all_scopes else str(active_row["scope_id"])
    target_scope_ids = list(all_scope_ids) if is_all_scopes else [active_scope_id]
    target_marks = ",".join("?" * len(target_scope_ids))

    # Build breadcrumbs from root down to active_row
    breadcrumbs: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = active_row
    seen_crumbs: set[str] = set()
    while cur is not None and str(cur["scope_id"]) not in seen_crumbs:
        seen_crumbs.add(str(cur["scope_id"]))
        pstep = cur.get("parent_step_id")
        parent_step = step_by_id.get(int(pstep)) if pstep is not None else None
        breadcrumbs.append(
            {
                "scope_id": str(cur["scope_id"]),
                "label": cur["label"],
                "depth": int(cur.get("depth") or 0),
                "tier": cur.get("tier") or "B",
                "state": cur.get("state") or "open",
                "attempt": int(parent_step["attempt"]) if parent_step else 1,
                "max_attempts": int(parent_step["max_attempts"]) if parent_step else int((cur["loop_spec"] or {}).get("max_attempts") or 1),
            }
        )
        psid = cur.get("parent_scope_id")
        cur = scope_map.get(str(psid)) if psid else None
    breadcrumbs.reverse()

    active_scope = {
        "scope_id": active_scope_id,
        "root_swarm_id": str(active_row["root_swarm_id"]),
        "parent_scope_id": None if is_all_scopes else active_row.get("parent_scope_id"),
        "parent_step_id": None if is_all_scopes else active_row.get("parent_step_id"),
        "scope_path": "/" if is_all_scopes else (active_row.get("scope_path") or ""),
        "label": "All Scopes" if is_all_scopes else active_row["label"],
        "depth": 0 if is_all_scopes else int(active_row.get("depth") or 0),
        "owner_session": active_row.get("owner_session") or "",
        "tier": active_row.get("tier") or "B",
        "state": active_row.get("state") or "open",
        "vision_anchor": active_row["vision_anchor"],
        "plan": active_row["plan"],
        "loop_spec": active_row["loop_spec"],
        "max_members": int(active_row.get("max_members") or 0),
        "created_ts": active_row.get("created_ts"),
        "closed_ts": active_row.get("closed_ts"),
        "closed_by": active_row.get("closed_by"),
        "summary": active_row.get("summary") or "",
        "cost_usd": _subtree_cost(str(root_scope["scope_id"]) if is_all_scopes else active_scope_id),
        "breadcrumbs": breadcrumbs,
    }

    # Build tree-wide session label/profile lookup for accurate cross-scope attribution
    role_label_by_session: dict[str, str] = {}
    role_profile_by_session: dict[str, str] = {}
    all_roster_rows = conn.execute(
        f"SELECT scope_id, child_session, subagent_id, role_name, role_profile, parent_session, "
        f"model, provider, worktree_path, ephemeral, state, channels, started_ts, last_seen_ts, stopped_ts "
        f"FROM roster WHERE scope_id IN ({marks}) ORDER BY started_ts ASC",
        all_scope_ids,
    ).fetchall()
    for rr in all_roster_rows:
        cs = str(rr["child_session"])
        role_label_by_session[cs] = str(rr["role_name"] or _short(cs))
        role_profile_by_session[cs] = str(rr["role_profile"] or "")

    target_scope_set = set(target_scope_ids)
    roster_rows = [rr for rr in all_roster_rows if str(rr["scope_id"]) in target_scope_set]

    cursor_max_by_session: dict[str, int] = {}
    for crow in conn.execute(
        f"SELECT child_session, COALESCE(MAX(last_read), 0) FROM cursors "
        f"WHERE scope_id IN ({target_marks}) GROUP BY child_session",
        target_scope_ids,
    ):
        cursor_max_by_session[str(crow[0])] = int(crow[1] or 0)

    active_steps_raw = (
        [dict(sr) for sr in all_steps_rows]
        if is_all_scopes
        else steps_by_scope.get(active_scope_id, [])
    )
    step_goal_by_child: dict[str, str] = {}
    for st in active_steps_raw:
        cs = str(st.get("child_session") or "")
        if cs:
            wp = _json_load(st.get("work_packet_json"), {})
            if isinstance(wp, dict):
                step_goal_by_child[cs] = str(wp.get("objective") or wp.get("brief") or "")

    members: list[dict[str, Any]] = []
    for r in roster_rows:
        d = dict(r)
        row_scope_id = str(d["scope_id"])
        row_scope = scope_map.get(row_scope_id) or root_scope
        sid = str(d["child_session"])
        role_name = str(d.get("role_name") or _short(sid))
        profile = str(d.get("role_profile") or "")
        m_state = str(d.get("state") or "active").lower()
        coarse_status = "active" if m_state == "active" else ("departed" if m_state == "retired" else "done")
        last_seen_ts = d.get("last_seen_ts")
        quiet_s = max(0, int(now - float(last_seen_ts))) if last_seen_ts else None
        stalled = bool(m_state == "active" and quiet_s is not None and quiet_s >= STALL_AFTER_SECONDS)
        last_read = cursor_max_by_session.get(sid, 0)
        unread_cnt = int(
            conn.execute(
                f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({target_marks}) AND id>? "
                "AND sender_session!=? AND (to_session IS NULL OR to_session='' OR to_session=?)",
                (*target_scope_ids, last_read, sid, sid),
            ).fetchone()[0]
        )
        members.append(
            {
                "scope_id": row_scope_id,
                "scope_label": row_scope["label"],
                "scope_depth": int(row_scope.get("depth") or 0),
                "session": sid,
                "child": _short(sid),
                "subagent_id": d.get("subagent_id") or "",
                "role": role_name,
                "name": role_name,
                "kind": profile,
                "role_profile": profile,
                "status": coarse_status,
                "status_raw": m_state,
                "state": m_state,
                "parent_session": d.get("parent_session") or "",
                "model": d.get("model") or "",
                "provider": d.get("provider") or "",
                "worktree_path": d.get("worktree_path") or "",
                "ephemeral": bool(d.get("ephemeral")),
                "goal": step_goal_by_child.get(sid, ""),
                "unread": unread_cnt,
                "last_read": last_read,
                "last_seen_s": quiet_s,
                "last_seen_ts": last_seen_ts,
                "started_ts": d.get("started_ts"),
                "stopped_ts": d.get("stopped_ts"),
                "quiet_s": quiet_s,
                "stalled": stalled,
                "channels": d.get("channels") or "main",
            }
        )
    if is_all_scopes:
        members.sort(
            key=lambda m: (
                0 if m["state"] == "active" else (1 if m["state"] in ("idle", "sleeping") else 2),
                int(m.get("scope_depth") or 0),
                float(m.get("started_ts") or 0),
            )
        )

    # Artifacts for target_scope_ids
    artifact_rows = conn.execute(
        f"SELECT id, scope_id, step_id, attempt, name, type, body, meta_json, "
        f"git_tree_sha, producer_session, created_ts "
        f"FROM artifacts WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 100",
        target_scope_ids,
    ).fetchall()
    artifacts: list[dict[str, Any]] = []
    evidence_steps: set[int] = set()
    verdict_steps: set[int] = set()
    for ar in artifact_rows:
        ad = dict(ar)
        stype = str(ad.get("type") or "")
        st_id = int(ad.get("step_id") or 0)
        if stype in ("evidence", "delta") and st_id:
            evidence_steps.add(st_id)
        if stype == "verdict" and st_id:
            verdict_steps.add(st_id)
        ad_scope_id = str(ad["scope_id"])
        ad_scope = scope_map.get(ad_scope_id) or root_scope
        artifacts.append(
            {
                "id": int(ad["id"]),
                "scope_id": ad_scope_id,
                "scope_label": ad_scope["label"],
                "step_id": st_id,
                "attempt": int(ad.get("attempt") or 1),
                "name": str(ad.get("name") or ""),
                "type": stype,
                "body": str(ad.get("body") or ""),
                "meta": _json_load(ad.get("meta_json"), {}),
                "git_tree_sha": str(ad.get("git_tree_sha") or ""),
                "producer_session": str(ad.get("producer_session") or ""),
                "producer_label": role_label_by_session.get(
                    str(ad.get("producer_session") or ""),
                    _short(str(ad.get("producer_session") or "")),
                ),
                "created_ts": ad.get("created_ts"),
            }
        )

    # Steps for target_scope_ids (with child_scope_id & sub_progress)
    steps: list[dict[str, Any]] = []
    for st in active_steps_raw:
        sid_int = int(st["step_id"])
        st_scope_id = str(st["scope_id"])
        st_scope = scope_map.get(st_scope_id) or root_scope
        wp = _json_load(st.get("work_packet_json"), {})
        if not isinstance(wp, dict):
            wp = {}
        deps = _json_load(st.get("depends_on_json"), [])
        if not isinstance(deps, list):
            deps = []
        esc = _json_load(st.get("escalation_json"), None)
        started = st.get("started_ts")
        ended = st.get("ended_ts")
        age_s = max(0, int((ended or now) - float(started))) if started else None

        child_sc = child_scope_by_parent_step.get(sid_int)
        child_scope_id: str | None = str(child_sc["scope_id"]) if child_sc else None
        sub_progress: dict[str, Any] | None = None
        sub_steps: list[dict[str, Any]] = []
        if child_sc is not None:
            cs_id = str(child_sc["scope_id"])
            cs_steps = steps_by_scope.get(cs_id, [])
            cs_done = sum(1 for x in cs_steps if x["status"] in ("done", "skipped"))
            cs_total = len(cs_steps)
            cs_attempt = int(st.get("attempt") or 1)
            cs_max = int(st.get("max_attempts") or 2)
            parent_closed = bool(st_scope.get("state") == "closed" or st_scope.get("closed_ts") is not None)
            child_closed = bool(child_sc.get("state") == "closed" or child_sc.get("closed_ts") is not None)
            step_terminal = str(st.get("status") or "") in ("done", "skipped")
            cs_frozen = False if (parent_closed or child_closed or step_terminal) else bool(
                (st["status"] in ("waiting", "failed") and cs_attempt >= cs_max)
                or any(
                    x["status"] in ("waiting", "failed") and int(x.get("attempt") or 1) >= int(x.get("max_attempts") or 2)
                    for x in cs_steps
                )
                or (isinstance(esc, dict) and esc.get("frozen"))
            )
            sub_progress = {
                "done": cs_done,
                "total": cs_total,
                "attempt": cs_attempt,
                "max_attempts": cs_max,
                "frozen": cs_frozen,
                "cost_usd": _subtree_cost(cs_id),
            }
            for x in cs_steps:
                x_wp = _json_load(x.get("work_packet_json"), {})
                sub_steps.append(
                    {
                        "id": int(x["step_id"]),
                        "name": str(x.get("name") or ""),
                        "role_profile": str(x.get("role_profile") or ""),
                        "status": str(x.get("status") or "pending"),
                        "attempt": int(x.get("attempt") or 1),
                        "max_attempts": int(x.get("max_attempts") or 2),
                        "goal": str(x_wp.get("objective") or x_wp.get("brief") or "") if isinstance(x_wp, dict) else "",
                    }
                )

        steps.append(
            {
                "id": sid_int,
                "step_id": sid_int,
                "scope_id": st_scope_id,
                "scope_label": st_scope["label"],
                "scope_depth": int(st_scope.get("depth") or 0),
                "name": str(st.get("name") or ""),
                "role": str(st.get("name") or ""),
                "role_profile": str(st.get("role_profile") or ""),
                "kind": str(st.get("kind") or "lane"),
                "status": str(st.get("status") or "pending"),
                "state": str(st.get("status") or "pending"),
                "attempt": int(st.get("attempt") or 1),
                "max_attempts": int(st.get("max_attempts") or 2),
                "depends_on": deps,
                "goal": str(wp.get("objective") or wp.get("brief") or ""),
                "requires_verdict": bool(st.get("requires_verdict")),
                "evidence_cmd": str(st.get("evidence_cmd") or ""),
                "gate": _gate_label(st.get("requires_verdict"), st.get("evidence_cmd")),
                "assignee": str(st.get("child_session") or ""),
                "assignee_label": role_label_by_session.get(str(st.get("child_session") or ""), ""),
                "subagent_id": str(st.get("subagent_id") or ""),
                "lane_key": str(st.get("lane_key") or ""),
                "started_ts": started,
                "ended_ts": ended,
                "age_s": age_s,
                "escalation": esc,
                "child_scope_id": child_scope_id,
                "sub_progress": sub_progress,
                "sub_steps": sub_steps,
            }
        )

    if is_all_scopes:
        steps.sort(
            key=lambda s: (
                0 if s["status"] == "active" else (1 if s["status"] in ("waiting", "failed") else (2 if s["status"] == "pending" else 3)),
                int(s.get("scope_depth") or 0),
                int(s["step_id"]),
            )
        )

    # Messages for target_scope_ids
    total_messages = int(
        conn.execute(f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({target_marks})", target_scope_ids).fetchone()[0]
    )
    scope_msg_max = int(
        conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM messages WHERE scope_id IN ({target_marks})", target_scope_ids).fetchone()[0]
    )
    msg_rows = conn.execute(
        f"SELECT id, scope_id, sender_session, sender_name, kind, body, to_session, channel, "
        f"verdict_of_step, verdict_of_attempt, steer_delivered_ts, ts "
        f"FROM messages WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT ?",
        (*target_scope_ids, int(feed_limit or FEED_LIMIT)),
    ).fetchall()
    messages: list[dict[str, Any]] = []
    for mr in reversed(msg_rows):
        md = dict(mr)
        m_scope_id = str(md["scope_id"])
        m_scope = scope_map.get(m_scope_id) or root_scope
        ss = str(md.get("sender_session") or "")
        sn = str(md.get("sender_name") or _short(ss))
        to_s = md.get("to_session")
        messages.append(
            {
                "seq": int(md["id"]),
                "scope_id": m_scope_id,
                "scope_label": m_scope["label"],
                "scope_depth": int(m_scope.get("depth") or 0),
                "sender": f"{sn} {_short(ss)}".strip() if ss else sn,
                "sender_session": ss,
                "sender_name": sn,
                "sender_role": sn,
                "kind": str(md.get("kind") or "info"),
                "body": str(md.get("body") or ""),
                "to": to_s,
                "to_session": to_s,
                "to_label": role_label_by_session.get(str(to_s), _short(str(to_s))) if to_s else None,
                "channel": str(md.get("channel") or "main"),
                "verdict_of_step": int(md.get("verdict_of_step") or 0),
                "verdict_of_attempt": int(md.get("verdict_of_attempt") or 0),
                "steer_delivered_ts": md.get("steer_delivered_ts"),
                "ts": md.get("ts"),
            }
        )

    # Claims for target_scope_ids
    claim_rows = conn.execute(
        f"SELECT scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts "
        f"FROM claims WHERE scope_id IN ({target_marks}) AND expires_ts>? ORDER BY ts ASC",
        (*target_scope_ids, now),
    ).fetchall()
    claims: list[dict[str, Any]] = []
    for cr in claim_rows:
        cd = dict(cr)
        c_scope_id = str(cd["scope_id"])
        c_scope = scope_map.get(c_scope_id) or root_scope
        hs = str(cd.get("holder_session") or "")
        claims.append(
            {
                "scope_id": c_scope_id,
                "scope_label": c_scope["label"],
                "item": str(cd["item"]),
                "holder": hs,
                "holder_session": hs,
                "holder_label": role_label_by_session.get(hs, _short(hs)),
                "lease_gen": int(cd.get("lease_gen") or 1),
                "expires_ts": cd.get("expires_ts"),
                "expires_in": max(0, int(float(cd.get("expires_ts") or now) - now)),
                "heartbeat_ts": cd.get("heartbeat_ts"),
                "ts": cd.get("ts"),
            }
        )

    # Deterministic overview (zero LLM calls)
    va = active_row["vision_anchor"] if isinstance(active_row["vision_anchor"], dict) else {}
    root_va = root_scope["vision_anchor"] if isinstance(root_scope["vision_anchor"], dict) else {}
    plan = active_row["plan"] if isinstance(active_row["plan"], dict) else {}
    root_plan = root_scope["plan"] if isinstance(root_scope["plan"], dict) else {}
    goal = str(
        va.get("goal")
        or va.get("objective")
        or plan.get("goal")
        or plan.get("objective")
        or root_va.get("goal")
        or root_va.get("objective")
        or root_plan.get("goal")
        or root_plan.get("objective")
        or active_row.get("summary")
        or ""
    )

    overview_tasks: list[dict[str, Any]] = []
    for st in steps:
        ov_state = _step_to_overview_state(st, has_evidence=(st["id"] in evidence_steps))
        overview_tasks.append(
            {
                "id": st["id"],
                "scope_id": st["scope_id"],
                "scope_label": st["scope_label"],
                "title": st["name"] or st["goal"] or f"step-{st['id']}",
                "goal": st["goal"],
                "state": ov_state,
                "role_profile": st["role_profile"],
                "attempt": st["attempt"],
                "max_attempts": st["max_attempts"],
                "child_scope_id": st["child_scope_id"],
                "sub_progress": st["sub_progress"],
            }
        )

    # Planned tasks in plan_json not yet materialized as steps
    existing_step_names = {str(st["name"]).lower() for st in steps if st.get("name")}
    raw_plan_tasks = plan.get("tasks") or plan.get("steps") or []
    if isinstance(raw_plan_tasks, list):
        for idx, pt in enumerate(raw_plan_tasks):
            if isinstance(pt, dict):
                title = str(pt.get("name") or pt.get("title") or pt.get("role") or f"task-{idx + 1}")
                if title.lower() in existing_step_names:
                    continue
                overview_tasks.append(
                    {
                        "id": pt.get("id") or f"plan-{idx + 1}",
                        "title": title,
                        "goal": str(pt.get("goal") or pt.get("objective") or ""),
                        "state": _normalize_thread_state(str(pt.get("state") or pt.get("status") or "queued")),
                        "role_profile": str(pt.get("role_profile") or ""),
                        "attempt": 1,
                        "max_attempts": int(pt.get("max_attempts") or 2),
                        "child_scope_id": None,
                        "sub_progress": None,
                    }
                )

    overview_threads: list[dict[str, Any]] = []
    raw_threads = plan.get("threads")
    if isinstance(raw_threads, list) and raw_threads:
        for idx, th in enumerate(raw_threads):
            if isinstance(th, dict):
                overview_threads.append(
                    {
                        "id": str(th.get("thread_id") or th.get("id") or f"thread-{idx + 1}"),
                        "title": str(th.get("title") or th.get("name") or th.get("id") or ""),
                        "state": _normalize_thread_state(str(th.get("state") or "queued")),
                        "owner": str(th.get("owner") or ""),
                        "scope_id": str(th.get("scope_id") or active_scope_id),
                    }
                )
    else:
        # Derive threads deterministically from child scopes + steps
        thread_scopes = (
            [cs_id for cs_id in all_scope_ids if cs_id != str(root_scope["scope_id"])]
            if is_all_scopes
            else children_by_parent.get(active_scope_id, [])
        )
        for cs_id in thread_scopes:
            cs = scope_map.get(cs_id)
            if not cs:
                continue
            cs_steps = steps_by_scope.get(cs_id, [])
            if cs["state"] == "closed":
                t_state = "done"
            elif any(x["status"] in ("waiting", "failed") for x in cs_steps):
                t_state = "blocked"
            elif any(x["status"] == "active" and x["role_profile"] == "verifier" for x in cs_steps):
                t_state = "review"
            elif any(x["status"] == "active" for x in cs_steps):
                t_state = "active"
            elif cs_steps and all(x["status"] in ("done", "skipped") for x in cs_steps):
                t_state = "done"
            else:
                t_state = "queued"
            overview_threads.append(
                {
                    "id": cs_id,
                    "title": cs["label"],
                    "state": t_state,
                    "owner": str(cs.get("owner_session") or ""),
                    "scope_id": cs_id,
                    "done": sum(1 for x in cs_steps if x["status"] in ("done", "skipped")),
                    "total": len(cs_steps),
                }
            )
        if not overview_threads or is_all_scopes:
            for st in steps:
                if is_all_scopes and st["child_scope_id"]:
                    continue
                overview_threads.append(
                    {
                        "id": f"step-{st['id']}",
                        "title": st["name"] or st["goal"] or f"step-{st['id']}",
                        "state": _step_to_overview_state(st, has_evidence=(st["id"] in evidence_steps)),
                        "owner": st["assignee_label"] or st["assignee"],
                        "scope_id": st["scope_id"],
                        "scope_label": st["scope_label"],
                    }
                )

    # needs_you: True iff Primary/Coordinator's last message/reply ends with '?' outside code blocks/quotes
    owner_sessions = {
        str(sc.get("owner_session") or "")
        for sc in (raw_scopes if is_all_scopes else [root_scope, active_row])
    } - {""}
    coord_sessions = {
        sid for sid, prof in role_profile_by_session.items()
        if prof.lower() in ("coordinator", "lead", "cto", "manager")
    }
    authority_sessions = owner_sessions | coord_sessions
    authority_names = {"primary", "coordinator", "lead", "owner", "manager", "cto"}
    last_authority_msg = None
    for m_row in conn.execute(
        f"SELECT id, sender_session, sender_name, body FROM messages WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 50",
        target_scope_ids,
    ):
        ss = str(m_row["sender_session"] or "")
        sn = str(m_row["sender_name"] or "").strip().lower()
        if ss in authority_sessions or sn in authority_names:
            last_authority_msg = str(m_row["body"] or "")
            break
    needs_you = _ends_with_question(last_authority_msg) if last_authority_msg is not None else False

    overview = {
        "goal": goal,
        "vision_anchor": va or root_va,
        "tasks": overview_tasks,
        "threads": overview_threads,
        "needs_you": needs_you,
    }

    # Viewer identity & unread
    root_owner = str(root_scope.get("owner_session") or "")
    eff_viewer = (viewer or "").strip() or root_owner
    is_primary = bool(eff_viewer and eff_viewer == root_owner)
    viewer_role = "primary" if is_primary else "child"
    for m in members:
        if m["session"] == eff_viewer:
            viewer_role = m["role"]
            break
    if viewer_role == "child" and eff_viewer == active_row.get("owner_session"):
        viewer_role = "coordinator" if int(active_row.get("depth") or 0) > 0 else "primary"
    viewer_last_read = cursor_max_by_session.get(eff_viewer, 0)
    viewer_unread = int(
        conn.execute(
            f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({target_marks}) AND id>? "
            "AND sender_session!=? AND (to_session IS NULL OR to_session='' OR to_session=?)",
            (*target_scope_ids, viewer_last_read, eff_viewer, eff_viewer),
        ).fetchone()[0]
    )

    members_active = sum(1 for m in members if m["state"] == "active")
    members_pending = sum(1 for s in steps if s["status"] == "pending")
    closed = bool(active_row.get("state") == "closed" or active_row.get("closed_ts") is not None)
    if closed:
        run_status = "closed"
    elif not members and not steps:
        run_status = "empty"
    elif members_active > 0 or any(s["status"] == "active" for s in steps):
        run_status = "running"
    elif steps and all(s["status"] in ("done", "skipped") for s in steps):
        run_status = "done"
    else:
        run_status = "idle"

    waiting_steps = sum(1 for s in steps if s["status"] == "waiting")
    need_decisions = sum(1 for m in messages if m["kind"] == "need_decision")
    verdict_req_done = [s for s in steps if s["status"] == "done" and s["requires_verdict"]]
    unverified_cnt = sum(1 for s in verdict_req_done if s["id"] not in verdict_steps)
    repeated_cnt = sum(1 for s in steps if s["attempt"] > 1)

    metrics = {
        "steps": {
            "total": len(steps),
            "done": sum(1 for s in steps if s["status"] in ("done", "skipped")),
            "active": sum(1 for s in steps if s["status"] == "active"),
            "waiting": waiting_steps,
            "failed": sum(1 for s in steps if s["status"] == "failed"),
        },
        "unverified_completion_rate": (
            round(unverified_cnt / len(verdict_req_done), 3) if verdict_req_done else None
        ),
        "redundant_work_rate": round(repeated_cnt / len(steps), 3) if steps else None,
    }

    root_swarm_info = {
        "id": str(root_scope["root_swarm_id"]),
        "short": _short(str(root_scope["root_swarm_id"])),
        "owner": root_owner,
        "owner_short": _short(root_owner),
        "parent": root_owner,
        "parent_short": _short(root_owner),
    }

    return {
        "ok": True,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "root_swarm": root_swarm_info,
        "swarm": root_swarm_info,
        "active_scope": active_scope,
        "scopes_tree": scopes_tree,
        "overview": overview,
        "viewer": {
            "session": eff_viewer,
            "child": _short(eff_viewer),
            "role": viewer_role,
            "is_primary": is_primary,
            "is_coordinator": (not is_primary) and role_profile_by_session.get(eff_viewer, "").lower() in ("coordinator", "lead", "cto", "manager"),
            "unread": viewer_unread,
            "last_read": viewer_last_read,
        },
        "status": {
            "members_active": members_active,
            "members_total": len(members),
            "members_pending": members_pending,
            "head_seq": scope_msg_max,
            "message_count": total_messages,
            "run_status": run_status,
            "closed": closed,
            "closed_at": active_row.get("closed_ts"),
            "closed_by": active_row.get("closed_by"),
            "stalled": [m["session"] for m in members if m["stalled"]],
            "threads": {"total": len(overview_threads), "items": overview_threads},
        },
        "counts": {
            "messages": total_messages,
            "members": len(members),
            "active": members_active,
            "pending": members_pending,
            "steps": len(steps),
            "claims": len(claims),
            "artifacts": len(artifacts),
            "threads": len(overview_threads),
        },
        "tree_counts": tree_counts,
        "members": members,
        "steps": steps,
        "messages": messages,
        "claims": claims,
        "artifacts": artifacts,
        "awaiting": {
            "steps": waiting_steps,
            "escalations": need_decisions,
            "needs_you": needs_you,
            "total": waiting_steps + (1 if needs_you else 0),
        },
        "metrics": metrics,
        "head_seq": scope_msg_max,
        "watermark": head_seq_for_root(conn, str(root_scope["root_swarm_id"])),
    }


def stream_payload(conn: Any, room: str, head: int | str) -> dict:
    """Counts for one SSE frame — strictly read-only across the root swarm tree."""
    now = time.time()
    scope_rows = conn.execute(
        "SELECT scope_id FROM scopes WHERE root_swarm_id=?",
        (room,),
    ).fetchall()
    scope_ids = [str(r[0]) for r in scope_rows]
    if not scope_ids:
        counts = {"messages": 0, "members": 0, "active": 0, "claims": 0, "steps": 0, "artifacts": 0}
        return {
            "ok": True,
            "v": API_VERSION,
            "generated_at": now_iso(),
            "swarm": {"id": room, "short": _short(room)},
            "head": head,
            "active": 0,
            "members": 0,
            "counts": counts,
        }
    marks = ",".join("?" * len(scope_ids))
    msg_cnt = int(conn.execute(f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    total_members = int(conn.execute(f"SELECT COUNT(*) FROM roster WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    active_members = int(
        conn.execute(f"SELECT COUNT(*) FROM roster WHERE scope_id IN ({marks}) AND state='active'", scope_ids).fetchone()[0]
    )
    claims_cnt = int(
        conn.execute(f"SELECT COUNT(*) FROM claims WHERE scope_id IN ({marks}) AND expires_ts>?", (*scope_ids, now)).fetchone()[0]
    )
    steps_cnt = int(conn.execute(f"SELECT COUNT(*) FROM steps WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    artifacts_cnt = int(conn.execute(f"SELECT COUNT(*) FROM artifacts WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    counts = {
        "messages": msg_cnt,
        "members": total_members,
        "active": active_members,
        "claims": claims_cnt,
        "steps": steps_cnt,
        "artifacts": artifacts_cnt,
    }
    return {
        "ok": True,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "swarm": {"id": room, "short": _short(room)},
        "head": head,
        "active": active_members,
        "members": total_members,
        "counts": counts,
    }


def refused(reason: str) -> dict:
    """A read the caller may not make: a refusal the UI can render, not an error dump."""
    return {
        "ok": False,
        "refused": True,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "error": reason,
        "swarms": [],
    }


def no_room(viewer: str = "") -> dict:
    """This session has no room — an answer, not a transport error."""
    return {
        "ok": False,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "error": (
            "no swarm room in this session yet" if viewer else "viewer session is required"
        ),
        "swarms": [],
    }


def payload_for(
    conn: Any,
    swarm_ref: str = "",
    viewer: str = "",
    scope_id: str = "",
    owner: bool = False,
) -> tuple[dict, bool]:
    """``(payload, refused)`` for one read — strictly scoped to ``viewer``."""
    del owner  # ownership/membership is enforced directly by resolve_room
    who = (viewer or "").strip()
    if not who:
        return no_room(""), False
    room = resolve_room(conn, swarm_ref=swarm_ref, viewer=who)
    if not room:
        return no_room(who), False
    return state_payload(conn, room, viewer=who, scope_id=(scope_id or "").strip()), False

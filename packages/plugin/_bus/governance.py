"""Swarm bus submodule: governance."""
from __future__ import annotations

import hashlib, json, os, sqlite3, threading
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b
from . import audit_anchor
from .audit_anchor import AuditChainTamperedError

def _format_merge_queue_row(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    cf = _b._decode_json_val(d.get("conflict_files_json"))
    d["conflict_files"] = cf if isinstance(cf, list) else []
    return d

def merge_queue_enqueue(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    lane_name: str,
    branch_name: str,
    base_sha: str = "",
    *,
    state: str = "queued",
    conflict_files: list[str] | None = None,
) -> dict[str, Any]:
    now = _b._now()
    cf_json = json.dumps([str(x).strip() for x in (conflict_files or []) if str(x or "").strip()], ensure_ascii=False)

    def _op() -> dict[str, Any]:
        qid = int(conn.execute(
            "INSERT INTO merge_queue(scope_id, step_id, lane_name, branch_name, base_sha, state, conflict_files_json, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(scope_id or ""), int(step_id or 0), str(lane_name or "").strip()[:128], str(branch_name or "").strip()[:160],
             str(base_sha or "").strip()[:64], str(state or "queued").strip().lower(), cf_json, now, now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM merge_queue WHERE id=?", (qid,)).fetchone()
        assert row is not None
        out = _format_merge_queue_row(row)
        out["ok"] = True
        return out

    return _b._run_immediate(conn, _op)

def merge_queue_list(conn: sqlite3.Connection, scope_id: str, *, state: str = "", limit: int = 100) -> list[dict[str, Any]]:
    sql = "SELECT * FROM merge_queue WHERE scope_id=?"
    params: list[Any] = [str(scope_id or "")]
    if state:
        sql += " AND state=?"
        params.append(str(state).strip().lower())
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(1, min(int(limit or 100), 300)))
    return [_format_merge_queue_row(r) for r in conn.execute(sql, params).fetchall()]

def merge_queue_update(
    conn: sqlite3.Connection,
    queue_id: int,
    *,
    state: str = "",
    conflict_files: list[str] | None = None,
    resolution_summary: str = "",
) -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM merge_queue WHERE id=?", (int(queue_id),)).fetchone()
        if row is None:
            return {"ok": False, "error": f"merge_queue #{queue_id} not found"}
        st = (state or str(row["state"])).strip().lower()
        cf_json = json.dumps([str(x).strip() for x in conflict_files if str(x or "").strip()], ensure_ascii=False) if conflict_files is not None else str(row["conflict_files_json"] or "[]")
        res_s = str(resolution_summary or row["resolution_summary"] or "").strip()[:2000]
        conn.execute(
            "UPDATE merge_queue SET state=?, conflict_files_json=?, resolution_summary=?, updated_ts=? WHERE id=?",
            (st, cf_json, res_s, _b._now(), int(queue_id)),
        )
        updated = conn.execute("SELECT * FROM merge_queue WHERE id=?", (int(queue_id),)).fetchone()
        assert updated is not None
        out = _format_merge_queue_row(updated)
        out["ok"] = True
        return out

    return _b._run_immediate(conn, _op)

def pending_action_enqueue(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    epoch_num: int = 0,
    actor_session: str = "",
    tool_name: str = "",
    args_json: str = "{}",
    args_sha256: str = "",
    tier: int = 3,
    reason: str = "",
) -> dict[str, Any]:
    raw_args = args_json if isinstance(args_json, str) else _b._to_json(args_json, "{}")
    sha = (args_sha256 or hashlib.sha256(raw_args.encode("utf-8")).hexdigest()).strip()[:64]
    now = _b._now()

    def _op() -> dict[str, Any]:
        aid = int(conn.execute(
            "INSERT INTO pending_external_actions(scope_id, epoch_num, actor_session, tool_name, args_json, args_sha256, tier, reason, status, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
            (str(scope_id or ""), int(epoch_num or 0), str(actor_session or ""), str(tool_name or ""),
             raw_args[:16000], sha, int(tier or 3), str(reason or "").strip()[:1000], now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (aid,)).fetchone()
        assert row is not None
        out = dict(row)
        out["ok"] = True
        return out

    return _b._run_immediate(conn, _op)

def pending_action_list(conn: sqlite3.Connection, scope_id: str = "", *, status: str = "", limit: int = 100) -> list[dict[str, Any]]:
    sql = "SELECT * FROM pending_external_actions WHERE 1=1"
    params: list[Any] = []
    if scope_id:
        sql += " AND scope_id=?"
        params.append(str(scope_id))
    if status:
        sql += " AND status=?"
        params.append(str(status).strip().lower())
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(1, min(int(limit or 100), 300)))
    return [dict(r) for r in conn.execute(sql, params).fetchall()]

_HOST_APPROVAL_KEY = "host_approval:{approval_id}"

_APPROVAL_STATUS_ALIASES = {
    "approve": "approved", "approved": "approved", "allow": "approved", "allowed": "approved",
    "reject": "rejected", "rejected": "rejected", "deny": "rejected", "denied": "rejected",
}


def _normalize_approval_status(status: str) -> str:
    raw = str(status or "approved").strip().lower()
    return _APPROVAL_STATUS_ALIASES.get(raw, raw)


def _scope_root_of(conn: sqlite3.Connection, scope_id: str) -> str:
    sc = str(scope_id or "").strip()
    if not sc:
        return ""
    row = conn.execute("SELECT root_swarm_id FROM scopes WHERE scope_id=?", (sc,)).fetchone()
    return str((row["root_swarm_id"] if row is not None else "") or sc).strip()


def _approval_actor_aliases(conn: sqlite3.Connection, scope_id: str, session_id: str) -> set[str]:
    """Every id a roster member answers to in this scope (child/tip/subagent)."""
    sess = str(session_id or "").strip()
    if not sess:
        return set()
    acc = {sess}
    try:
        rows = conn.execute(
            "SELECT child_session, tip_session_id, subagent_id FROM roster WHERE scope_id=?"
            " AND (child_session=? OR tip_session_id=? OR COALESCE(subagent_id, '')=?)",
            (str(scope_id or ""), sess, sess, sess),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    for r in rows:
        for col in ("child_session", "tip_session_id", "subagent_id"):
            val = str(r[col] or "").strip()
            if val:
                acc.add(val)
    return acc


def host_approval_attest(
    conn: sqlite3.Connection,
    approval_id: int,
    *,
    decision: str = "approved",
    actor_session: str = "host",
    role: str = "human",
    scope_id: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Record a host-channel approval receipt for a Tier-3 pending action.

    Only a host surface (the human approval prompt, an authenticated dashboard, or a CLI run by
    the operator) is expected to call this. It is deliberately **not** exposed as a ``hive_*``
    tool, so an agent cannot mint the receipt that ``hive_scope(action='approval_resolve')``
    requires as proof that a human attested the decision.
    """
    norm = _normalize_approval_status(decision)
    if norm not in ("approved", "rejected"):
        return {"ok": False, "error": "decision must be 'approved' or 'rejected'", "error_code": "invalid_param"}
    row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(approval_id),)).fetchone()
    if row is None:
        return {"ok": False, "error": f"pending_action #{approval_id} not found", "error_code": "not_found"}
    sc = str(scope_id or row["scope_id"] or "").strip()
    payload = {
        "approval_id": int(approval_id),
        "scope_id": sc,
        "status": norm,
        "actor_session": str(actor_session or "host").strip()[:128],
        "role": str(role or "human").strip()[:64] or "human",
        "reason": str(reason or "")[:1000],
        "ts": _b._now(),
    }
    _b.runtime_kv_set(conn, sc, _HOST_APPROVAL_KEY.format(approval_id=int(approval_id)), payload)
    return {"ok": True, **payload}


def host_approval_receipt(conn: sqlite3.Connection, scope_id: str, approval_id: int) -> dict[str, Any] | None:
    """Return the host-channel attestation receipt for a pending action, if one was recorded."""
    key = _HOST_APPROVAL_KEY.format(approval_id=int(approval_id or 0))
    candidates = [str(scope_id or "").strip()]
    sc = candidates[0]
    if sc:
        root = _scope_root_of(conn, sc)
        if root and root not in candidates:
            candidates.append(root)
    for cand in candidates:
        if not cand:
            continue
        val = _b.runtime_kv_get(conn, cand, key)
        if isinstance(val, dict):
            return val
    return None


def pending_action_resolve(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    status: str = "approved",
    actor_session: str = "",
    reason: str = "",
    scope_id: str = "",
    actor_role: str = "",
    host_attested: bool = False,
) -> dict[str, Any]:
    """Resolve one Tier-3 pending action; terminal, room-bound, and never self-approved.

    Guards (all enforced in the same transaction as the write):

    - only a ``pending`` row transitions; ``approved``/``rejected``/``consumed`` are terminal,
      so a rejected or consumed approval can never be re-approved or resurrected;
    - when ``scope_id`` is given the row must live under the same root swarm (room match);
    - the actor must be independent of the requester unless the decision came from the
      host-attested channel (``host_attested=True``);
    - the audit row records the actor's real role, not a hard-coded ``owner``.
    """
    norm = _normalize_approval_status(status)

    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(action_id),)).fetchone()
        if row is None:
            return {"ok": False, "error": f"pending_action #{action_id} not found", "error_code": "not_found"}
        cur = str(row["status"] or "pending").strip().lower()
        if cur != "pending":
            return {
                "ok": False,
                "error": (
                    f"pending action #{int(action_id)} is already {cur}; approval decisions are terminal "
                    "and single-use (a resolved approval cannot be re-approved or resurrected)"
                ),
                "error_code": "already_resolved",
                "status": cur,
                "terminal": True,
            }
        requested = str(scope_id or "").strip()
        row_scope = str(row["scope_id"] or "").strip()
        if requested:
            if _scope_root_of(conn, requested) != _scope_root_of(conn, row_scope):
                return {
                    "ok": False,
                    "error": (
                        f"pending action #{int(action_id)} belongs to a different room; "
                        "an approver can only resolve approvals in its own root swarm"
                    ),
                    "error_code": "scope_mismatch",
                }
        requester = str(row["actor_session"] or "").strip()
        actor = str(actor_session or "").strip()
        if actor and requester and not host_attested:
            actor_ids = _approval_actor_aliases(conn, row_scope or requested, actor)
            requester_ids = _approval_actor_aliases(conn, row_scope or requested, requester) | {requester}
            if actor_ids & requester_ids:
                return {
                    "ok": False,
                    "error": (
                        "self-approval refused: the pending action was filed by this session; "
                        "an independent human/host-attested approver must resolve it"
                    ),
                    "error_code": "self_approval",
                }
        now = _b._now()
        cur_upd = conn.execute(
            "UPDATE pending_external_actions SET status=?, resolved_ts=? WHERE id=? AND status='pending'",
            (norm, now, int(action_id)),
        )
        if int(cur_upd.rowcount or 0) != 1:
            return {
                "ok": False,
                "error": f"pending action #{int(action_id)} was resolved by another actor",
                "error_code": "already_resolved",
                "terminal": True,
            }
        updated = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(action_id),)).fetchone()
        assert updated is not None
        out = dict(updated)
        out["ok"] = True
        return out

    res = _b._run_immediate(conn, _op)
    if res.get("ok"):
        audit_append(
            conn,
            scope_id=str(res.get("scope_id") or ""),
            epoch_num=int(res.get("epoch_num") or 0),
            actor_session=actor_session or ("host" if host_attested else "approver"),
            role=(str(actor_role or "").strip()[:64] or ("host" if host_attested else "approver")),
            event_type="approval.host_resolve" if host_attested else "approval.resolve",
            tool_name=str(res.get("tool_name") or ""),
            args_sha256=str(res.get("args_sha256") or ""),
            decision=norm,
            reason=reason or f"action #{action_id} {norm}",
        )
    return res


def approval_has_valid(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    tool_name: str,
    args_sha256: str,
    consume: bool = True,
    ttl_s: float = 3600.0,
) -> bool:
    """Atomically verify (and optionally consume single-use) a fresh human approval for (scope_id, tool_name, args_sha256)."""
    sc_id = str(scope_id or "").strip()
    tname = str(tool_name or "").strip()
    sha = str(args_sha256 or "").strip().lower()
    if not (sc_id and tname and sha):
        return False
    now = _b._now()
    cutoff = now - max(1.0, float(ttl_s or 3600.0))

    def _op() -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM pending_external_actions"
            " WHERE scope_id=? AND tool_name=? AND lower(args_sha256)=? AND status='approved'"
            " AND COALESCE(resolved_ts, created_ts) >= ?"
            " ORDER BY id DESC LIMIT 1",
            (sc_id, tname, sha, cutoff),
        ).fetchone()
        if row is None:
            return None
        if consume:
            cur = conn.execute(
                "UPDATE pending_external_actions SET status='consumed', resolved_ts=? WHERE id=? AND status='approved'",
                (now, int(row["id"])),
            )
            if int(cur.rowcount or 0) != 1:
                return None
        return dict(row)

    matched = _b._run_immediate(conn, _op) if consume else (
        dict(r) if (r := conn.execute(
            "SELECT * FROM pending_external_actions"
            " WHERE scope_id=? AND tool_name=? AND lower(args_sha256)=? AND status='approved'"
            " AND COALESCE(resolved_ts, created_ts) >= ?"
            " ORDER BY id DESC LIMIT 1",
            (sc_id, tname, sha, cutoff),
        ).fetchone()) is not None else None
    )
    if matched is None:
        return False
    if consume:
        try:
            audit_append(
                conn,
                scope_id=sc_id,
                epoch_num=int(matched.get("epoch_num") or 0),
                actor_session=str(matched.get("actor_session") or "owner"),
                role="owner",
                event_type="tier3_approved_exec",
                tool_name=tname,
                args_sha256=sha,
                decision="allow",
                reason=f"consumed approval #{int(matched['id'])}",
            )
        except Exception:
            pass
    return True


def pending_action_record_decision(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    actor_session: str = "",
    tool_name: str = "",
    args_sha256: str = "",
    status: str = "approved",
    reason: str = "",
    args_json: str = "",
    epoch_num: int = 0,
    tier: int = 3,
) -> dict[str, Any]:
    """Persist an interactive Tier-3 approval/rejection decision cleanly in pending_external_actions."""
    sc_id = str(scope_id or "").strip()
    tname = str(tool_name or "").strip()
    sha = str(args_sha256 or "").strip().lower()
    norm = str(status or "approved").strip().lower()
    if norm in ("approve", "approved", "allow", "once", "always"):
        norm = "approved"
    elif norm in ("reject", "rejected", "deny", "denied"):
        norm = "rejected"
    if not (sc_id and tname and sha):
        return {"ok": False, "error": "scope_id, tool_name, and args_sha256 are required"}
    now = _b._now()

    def _op() -> dict[str, Any]:
        existing = conn.execute(
            "SELECT id FROM pending_external_actions"
            " WHERE scope_id=? AND tool_name=? AND lower(args_sha256)=? AND status='pending'"
            " ORDER BY id DESC LIMIT 1",
            (sc_id, tname, sha),
        ).fetchone()
        if existing is not None:
            aid = int(existing["id"])
            conn.execute(
                "UPDATE pending_external_actions SET status=?, resolved_ts=?, reason=CASE WHEN ?!='' THEN ? ELSE reason END WHERE id=? AND status='pending'",
                (norm, now, str(reason or "")[:1000], str(reason or "")[:1000], aid),
            )
        else:
            aid = int(conn.execute(
                "INSERT INTO pending_external_actions(scope_id, epoch_num, actor_session, tool_name, args_json, args_sha256, tier, reason, status, created_ts, resolved_ts)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sc_id, int(epoch_num or 0), str(actor_session or ""), tname,
                 str(args_json or "{}")[:16000], sha, int(tier or 3), str(reason or "").strip()[:1000], norm, now, now),
            ).lastrowid or 0)
        row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (aid,)).fetchone()
        assert row is not None
        out = dict(row)
        out["ok"] = True
        return out

    res = _b._run_immediate(conn, _op)
    if res.get("ok"):
        try:
            audit_append(
                conn,
                scope_id=sc_id,
                epoch_num=int(res.get("epoch_num") or 0),
                actor_session=actor_session or "host",
                role="human",
                event_type="approval.interactive_decision",
                tool_name=tname,
                args_sha256=sha,
                decision=norm,
                reason=reason or f"interactive decision {norm}",
            )
        except Exception:
            pass
    return res

def _compute_audit_hash(
    prev_hash: str,
    ts: float,
    scope_id: str,
    epoch_num: int,
    actor_session: str,
    role: str,
    event_type: str,
    tool_name: str,
    args_sha256: str,
    decision: str,
    reason: str,
    cost_usd: float,
) -> str:
    payload = (
        f"{prev_hash}|{ts:.6f}|{scope_id}|{epoch_num}|{actor_session}|{role}|"
        f"{event_type}|{tool_name}|{args_sha256}|{decision}|{reason}|{cost_usd:.6f}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

_RECEIPT_LOCK = threading.Lock()


def write_epoch_receipt(receipt_path: str | os.PathLike[str], payload: dict[str, Any]) -> str:
    """Append a tamper-evident JSONL receipt entry and return its payload SHA-256."""
    p = Path(receipt_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    record = dict(payload or {})
    record.setdefault("ts", _b._now())
    raw = json.dumps(record, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    record["payload_sha256"] = digest
    line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
    # Audit appends happen from concurrent workers; a line must stay one line.
    with _RECEIPT_LOCK:
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(line)
    return digest

def audit_append(
    conn: sqlite3.Connection,
    scope_id: str = "",
    *,
    epoch_num: int = 0,
    actor_session: str = "",
    role: str = "",
    event_type: str = "",
    tool_name: str = "",
    args_sha256: str = "",
    decision: str = "allow",
    reason: str = "",
    cost_usd: float = 0.0,
    ts: float | None = None,
    receipt_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Append a SHA-256 hash-chained audit entry under BEGIN IMMEDIATE with denial-spike detection."""
    eff_ts = float(ts) if ts is not None else _b._now()
    sc = str(scope_id or "")
    ep = int(epoch_num or 0)
    actor = str(actor_session or "")[:128]
    rl = str(role or "")[:64]
    ev_t = str(event_type or "")[:128]
    tname = str(tool_name or "")[:128]
    asha = str(args_sha256 or "")[:64]
    dec = str(decision or "allow").strip().lower()[:32]
    rsn = str(reason or "")[:1000]
    cost = float(cost_usd or 0.0)
    auto_receipt = None if receipt_path is not None else audit_anchor.auto_receipt_path(conn)
    anchor_state: dict[str, Any] = {"reset": False, "generation": 0}

    def _op() -> dict[str, Any]:
        # v25 DATA-07: the persisted anchor is validated *before* the insert and rewritten
        # in the same transaction. A chain that diverges from the anchor is never extended
        # nor silently re-anchored: the append fails closed with a typed error.
        if not audit_anchor.anchor_table_exists(conn):
            try:
                audit_anchor.ensure_anchor_table(conn)
            except sqlite3.Error:
                pass
        anchor = audit_anchor.read_anchor(conn)
        live = audit_anchor.live_chain_state(conn)
        reset = False
        if anchor is None or int(anchor.get("chain_count") or 0) == 0:
            # Trust-on-first-use for a chain written before this release, or a fresh DB.
            anomalies: list[str] = []
        elif int(live.get("count") or 0) == 0:
            # A fully emptied chain has no surviving history to anchor; restart it and
            # record the generation bump (the external receipt is archived, not deleted).
            anomalies = []
            reset = True
        else:
            anomalies = audit_anchor.anchor_anomalies(
                anchor,
                count=int(live.get("count") or 0),
                head_seq=int(live.get("head_seq") or 0),
                head_hash=str(live.get("head_hash") or ""),
            )
        if anomalies:
            return {
                "ok": False,
                "error": "audit_chain does not match its persisted anchor; refusing to extend a tampered chain",
                "error_code": audit_anchor.ERROR_TAMPERED,
                "retryable": False,
                "anomalies": anomalies,
                "anchor": anchor,
                "live": live,
            }
        prev_h = str(live.get("head_hash") or "") or audit_anchor.ZERO_HASH
        entry_h = _compute_audit_hash(prev_h, eff_ts, sc, ep, actor, rl, ev_t, tname, asha, dec, rsn, cost)
        seq = int(conn.execute(
            "INSERT INTO audit_chain(ts, scope_id, epoch_num, actor_session, role, event_type, tool_name, args_sha256, decision, reason, cost_usd, prev_hash, entry_hash)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (eff_ts, sc, ep, actor, rl, ev_t, tname, asha, dec, rsn, cost, prev_h, entry_h),
        ).lastrowid or 0)
        new_anchor = audit_anchor.write_anchor(
            conn,
            count=int(live.get("count") or 0) + 1,
            head_seq=seq,
            head_hash=entry_h,
            reset=reset,
        )
        anchor_state["reset"] = bool(reset)
        anchor_state["generation"] = int(new_anchor.get("generation") or 0)
        denial_spike = False
        if dec in ("block", "blocked", "deny", "denied") and actor:
            cnt = int(conn.execute(
                "SELECT COUNT(*) AS n FROM audit_chain WHERE actor_session=? AND decision IN ('block', 'blocked', 'deny', 'denied') AND ts>=?",
                (actor, eff_ts - 60.0),
            ).fetchone()["n"])
            denial_spike = cnt >= 5
        row = conn.execute("SELECT * FROM audit_chain WHERE seq=?", (seq,)).fetchone()
        assert row is not None
        out = dict(row)
        out["ok"] = True
        out["denial_spike"] = denial_spike
        out["anchor"] = new_anchor
        out["anchor_reset"] = bool(reset)
        return out

    res = _b._run_immediate(conn, _op)
    # Only write the external receipt once the row is actually durable; a nested call
    # (savepoint) defers to the outer commit, so its receipt is skipped.
    if receipt_path is None and res.get("ok") and not getattr(conn, "in_transaction", False):
        target = auto_receipt
        if target is not None:
            try:
                if anchor_state.get("reset"):
                    audit_anchor.rotate_receipt(target, int(anchor_state.get("generation") or 0))
                write_epoch_receipt(target, {
                    "seq": res["seq"],
                    "scope_id": sc,
                    "event_type": ev_t,
                    "decision": dec,
                    "entry_hash": res["entry_hash"],
                    "prev_hash": res["prev_hash"],
                    "generation": int(anchor_state.get("generation") or 0),
                })
            except Exception:
                pass
    elif receipt_path is not None and res.get("ok") and not getattr(conn, "in_transaction", False):
        try:
            write_epoch_receipt(receipt_path, {
                "seq": res["seq"],
                "scope_id": sc,
                "event_type": ev_t,
                "decision": dec,
                "entry_hash": res["entry_hash"],
                "prev_hash": res["prev_hash"],
                "generation": int(anchor_state.get("generation") or 0),
            })
        except Exception:
            pass
    return res

def _scan_chain(conn: sqlite3.Connection, scope_id: str | None = None) -> dict[str, Any]:
    """Hash-scan the whole ``audit_chain`` prefix (no anchor/receipt input)."""
    rows = [dict(r) for r in conn.execute("SELECT * FROM audit_chain ORDER BY seq ASC").fetchall()]
    expected_prev = audit_anchor.ZERO_HASH
    anomalies: list[str] = []
    broken_seq: int | None = None
    verified = True
    denials_by_actor: dict[str, list[float]] = {}
    scope_entries = 0
    chain_hashes: dict[int, str] = {}
    prev_seq = 0

    for r in rows:
        seq = int(r["seq"])
        prev_h = str(r["prev_hash"] or "")
        entry_h = str(r["entry_hash"] or "")
        chain_hashes[seq] = entry_h
        recomputed = _compute_audit_hash(
            prev_h,
            float(r["ts"] or 0.0),
            str(r["scope_id"] or ""),
            int(r["epoch_num"] or 0),
            str(r["actor_session"] or ""),
            str(r["role"] or ""),
            str(r["event_type"] or ""),
            str(r["tool_name"] or ""),
            str(r["args_sha256"] or ""),
            str(r["decision"] or ""),
            str(r["reason"] or ""),
            float(r["cost_usd"] or 0.0),
        )
        if prev_h != expected_prev or entry_h != recomputed:
            if verified:
                verified = False
                broken_seq = seq
                anomalies.append(f"hash_mismatch_seq_{seq}")
        elif prev_seq and seq != prev_seq + 1:
            # Consecutive surviving rows must be adjacent. A gap means rows were removed
            # (and possibly re-linked) without disturbing the head.
            if verified:
                verified = False
                broken_seq = seq
            anomalies.append(f"seq_gap_{prev_seq}_{seq}")
        expected_prev = entry_h
        prev_seq = seq
        if scope_id is None or str(r["scope_id"] or "") == str(scope_id):
            scope_entries += 1
            dec = str(r["decision"] or "").lower()
            act = str(r["actor_session"] or "")
            if dec in ("block", "blocked", "deny", "denied") and act:
                ts_list = denials_by_actor.setdefault(act, [])
                cur_ts = float(r["ts"] or 0.0)
                ts_list.append(cur_ts)
                recent = [t for t in ts_list if cur_ts - t <= 60.0]
                denials_by_actor[act] = recent
                if len(recent) >= 5 and "possible_prompt_injection" not in anomalies:
                    anomalies.append("possible_prompt_injection")

    return {
        "rows": rows,
        "verified": verified,
        "broken_seq": broken_seq,
        "anomalies": anomalies,
        "chain_hashes": chain_hashes,
        "entries": scope_entries,
    }


def _receipt_anomalies(
    receipt_path: str | os.PathLike[str] | None,
    chain_hashes: dict[int, str],
) -> list[str]:
    """Compare the external JSONL receipt anchor against the live chain hashes."""
    if receipt_path is None:
        return []
    path = Path(receipt_path)
    if not path.is_file():
        return []
    out: list[str] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            r_seq = int(rec.get("seq") or 0)
            r_hash = str(rec.get("entry_hash") or "")
            if r_seq > 0 and r_hash and chain_hashes.get(r_seq) != r_hash:
                out.append(f"receipt_mismatch_seq_{r_seq}")
    except Exception as exc:
        out.append(f"receipt_parse_error:{exc}")
    return out


def audit_verify(
    conn: sqlite3.Connection,
    scope_id: str | None = None,
    receipt_path: str | os.PathLike[str] | None = None,
    *,
    auto_receipt: bool = True,
) -> dict[str, Any]:
    """Verify SHA-256 chain integrity, the persisted chain anchor, and the receipt anchor.

    Fails closed: ``verified`` is ``False`` (with ``error_code`` set) when the row hashes do
    not recompute, when the live chain disagrees with the persisted ``(count, head)`` anchor
    (truncation / extension / reordering / head rewrite), when a non-empty chain has no
    anchor, or when the external receipt disagrees with a row hash.

    ``receipt_path`` defaults to ``<db_dir>/audit_receipts.jsonl`` (see
    :func:`packages.plugin._bus.audit_anchor.auto_receipt_path`) so production callers that
    pass nothing still get the file-level anchor.
    """
    scan = _scan_chain(conn, scope_id)
    rows = scan["rows"]
    verified = bool(scan["verified"])
    anomalies: list[str] = list(scan["anomalies"])
    anchor = audit_anchor.read_anchor(conn)
    live = {
        "count": len(rows),
        "head_seq": int(rows[-1]["seq"]) if rows else 0,
        "head_hash": str(rows[-1]["entry_hash"] or "") if rows else "",
    }
    anchor_anoms = audit_anchor.anchor_anomalies(anchor, **live)
    if anchor_anoms:
        verified = False
        for a in anchor_anoms:
            if a not in anomalies:
                anomalies.append(a)

    rp = receipt_path
    if rp is None and auto_receipt:
        rp = audit_anchor.auto_receipt_path(conn)
    receipt_anoms = _receipt_anomalies(rp, scan["chain_hashes"])
    if receipt_anoms:
        verified = False
        anomalies.extend(receipt_anoms)

    error_code = ""
    if not verified:
        error_code = (
            audit_anchor.ERROR_ANCHOR_MISSING
            if anchor is None and all(a == audit_anchor.ERROR_ANCHOR_MISSING for a in anchor_anoms)
            else audit_anchor.ERROR_TAMPERED
        )
    return {
        "verified": verified,
        "entries": scan["entries"] if scope_id is not None else len(rows),
        "total_chain_entries": len(rows),
        "broken_seq": scan["broken_seq"],
        "anomalies": anomalies,
        "error_code": error_code,
        "anchored": anchor is not None,
        "anchor": anchor,
    }


def audit_verify_strict(
    conn: sqlite3.Connection,
    scope_id: str | None = None,
    receipt_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Like :func:`audit_verify`, but raises :class:`AuditChainTamperedError` on failure."""
    res = audit_verify(conn, scope_id, receipt_path)
    if not res.get("verified"):
        raise audit_anchor.AuditChainTamperedError(
            "audit_chain failed integrity verification",
            anomalies=res.get("anomalies") or [],
            error_code=str(res.get("error_code") or audit_anchor.ERROR_TAMPERED),
            anchor=res.get("anchor"),
            broken_seq=res.get("broken_seq"),
        )
    return res


def audit_chain_reanchor(
    conn: sqlite3.Connection,
    *,
    reason: str = "",
    scope_id: str | None = None,
) -> dict[str, Any]:
    """Explicitly re-seed the persisted anchor after a full hash re-verification.

    Operational escape hatch for restore/compaction; never re-anchors a chain whose row
    hashes do not recompute. Returns ``{"ok": False, "error_code": "audit_chain_tampered"}``
    (never raises) when the chain itself is broken.
    """
    scan = _scan_chain(conn, scope_id)
    if not scan["verified"]:
        return {
            "ok": False,
            "error": f"refusing to re-anchor a broken audit_chain: {reason or 'no reason given'}",
            "error_code": audit_anchor.ERROR_TAMPERED,
            "retryable": False,
            "anomalies": list(scan["anomalies"]),
            "broken_seq": scan["broken_seq"],
        }
    rows = scan["rows"]
    live = {
        "count": len(rows),
        "head_seq": int(rows[-1]["seq"]) if rows else 0,
        "head_hash": str(rows[-1]["entry_hash"] or "") if rows else "",
    }

    def _op() -> dict[str, Any]:
        audit_anchor.ensure_anchor_table(conn)
        anchored = audit_anchor.write_anchor(
            conn,
            count=int(live["count"]),
            head_seq=int(live["head_seq"]),
            head_hash=str(live["head_hash"]),
        )
        return {
            "ok": True,
            "anchor": anchored,
            "reason": str(reason or "")[:500],
            "anomalies": [],
        }

    return _b._run_immediate(conn, _op)

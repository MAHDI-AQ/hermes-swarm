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


def _atomic_write_utf8(target: Path, content: str) -> None:
    """Atomic UTF-8 LF write with short unique temp suffix, fsync, and cleanup on failure."""
    import secrets as _secrets

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{os.getpid():x}-{_secrets.token_hex(3)}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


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
        with open(p, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
    return digest

_NON_SECURITY_SPIKE_EVENT_TYPES = frozenset({"budget_freeze", "outbox_staged", "scope_paused"})


def _publish_governance_event(event_type: str, root_id: str, scope_id: str, payload: dict[str, Any] | None = None) -> None:
    """Best-effort EVENT_HUB publish for governance/outbox/approval mutations."""
    try:
        import event_hub as _eh

        pub = getattr(getattr(_eh, "EVENT_HUB", None), "publish", None)
        if callable(pub):
            pub(
                str(event_type),
                root_swarm_id=str(root_id or scope_id or ""),
                scope_id=str(scope_id or root_id or ""),
                payload=dict(payload or {}),
            )
    except Exception:
        pass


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
    rl = str(role or "").strip()[:64]
    if not rl:
        low_actor = actor.lower()
        if not low_actor or low_actor in ("system", "watchdog", "cron"):
            rl = "system"
        elif low_actor in ("host", "primary", "owner", "human", "user"):
            rl = "human"
        else:
            rl = "agent"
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
            now=eff_ts,
            reset=reset,
        )
        anchor_state["reset"] = bool(reset)
        anchor_state["generation"] = int(new_anchor.get("generation") or 0)
        denial_spike = False
        if dec in ("block", "blocked", "deny", "denied") and actor and ev_t not in _NON_SECURITY_SPIKE_EVENT_TYPES:
            ph_ns = ",".join("?" * len(_NON_SECURITY_SPIKE_EVENT_TYPES))
            cnt = int(conn.execute(
                f"SELECT COUNT(*) AS n FROM audit_chain WHERE scope_id=? AND actor_session=?"
                f" AND decision IN ('block', 'blocked', 'deny', 'denied')"
                f" AND event_type NOT IN ({ph_ns}) AND ts>=?",
                (sc, actor, *_NON_SECURITY_SPIKE_EVENT_TYPES, eff_ts - 60.0),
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
            except Exception as exc:
                import logging as _logging
                _logging.getLogger("hermes_swarm.audit").warning("audit_receipt write failed: %s", exc)
    elif receipt_path is not None and res.get("ok") and not getattr(conn, "in_transaction", False):
        try:
            if anchor_state.get("reset"):
                audit_anchor.rotate_receipt(receipt_path, int(anchor_state.get("generation") or 0))
            write_epoch_receipt(receipt_path, {
                "seq": res["seq"],
                "scope_id": sc,
                "event_type": ev_t,
                "decision": dec,
                "entry_hash": res["entry_hash"],
                "prev_hash": res["prev_hash"],
                "generation": int(anchor_state.get("generation") or 0),
            })
        except Exception as exc:
            import logging as _logging
            _logging.getLogger("hermes_swarm.audit").warning("audit_receipt write failed: %s", exc)
    return res

def _scan_chain(conn: sqlite3.Connection, scope_id: str | None = None) -> dict[str, Any]:
    """Hash-scan the whole ``audit_chain`` prefix (no anchor/receipt input)."""
    rows = [dict(r) for r in conn.execute("SELECT * FROM audit_chain ORDER BY seq ASC").fetchall()]
    expected_prev = audit_anchor.ZERO_HASH
    anomalies: list[str] = []
    behavioral_alerts: list[str] = []
    broken_seq: int | None = None
    verified = True
    denials_by_actor: dict[tuple[str, str], list[float]] = {}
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
            ev_t = str(r["event_type"] or "")
            r_sc = str(r["scope_id"] or "")
            if dec in ("block", "blocked", "deny", "denied") and act and ev_t not in _NON_SECURITY_SPIKE_EVENT_TYPES:
                dkey = (r_sc, act)
                ts_list = denials_by_actor.setdefault(dkey, [])
                cur_ts = float(r["ts"] or 0.0)
                ts_list.append(cur_ts)
                recent = [t for t in ts_list if cur_ts - t <= 60.0]
                denials_by_actor[dkey] = recent
                if len(recent) >= 5 and "possible_prompt_injection" not in behavioral_alerts:
                    behavioral_alerts.append("possible_prompt_injection")

    return {
        "rows": rows,
        "verified": verified,
        "broken_seq": broken_seq,
        "anomalies": anomalies,
        "behavioral_alerts": behavioral_alerts,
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
        raw_lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        for idx, line in enumerate(raw_lines):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as exc:
                # Tolerate a single truncated/torn EOF crash line without bricking verify forever.
                if idx == len(raw_lines) - 1:
                    import logging as _logging
                    _logging.getLogger("hermes_swarm.audit").warning("audit_receipt ignored torn EOF line: %s", exc)
                    continue
                out.append(f"receipt_parse_error:{exc}")
                return out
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
    reset_count = int((anchor or {}).get("reset_count") or 0)
    chain_reset_detected = bool(reset_count > 0 or (anchor is not None and int(anchor.get("chain_count") or 0) > 0 and len(rows) == 0))
    return {
        "verified": verified,
        "entries": scan["entries"] if scope_id is not None else len(rows),
        "total_chain_entries": len(rows),
        "broken_seq": scan["broken_seq"],
        "anomalies": anomalies,
        "behavioral_alerts": list(scan.get("behavioral_alerts") or []),
        "chain_reset_detected": chain_reset_detected,
        "reset_count": reset_count,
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


# ---------------------------------------------------------------------------
# Wave 28.20 — Visual Outbox staging cards, batch approval & compensating undo
# ---------------------------------------------------------------------------
_OUTBOX_COMP_KEY = "outbox_compensations"
_HTTP_VERBS = ("POST", "PUT", "PATCH", "DELETE")
_IAC_TOOLS = ("terraform", "tofu", "kubectl", "helm", "ansible", "aws", "gcloud", "az", "pulumi")


def _outbox_parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        val = json.loads(str(raw or "{}"))
        return val if isinstance(val, dict) else {"value": val}
    except Exception:
        return {"raw": str(raw or "")}


def _outbox_infer_kind(tool_name: str, args: dict[str, Any], *, record_kind: str = "") -> str:
    explicit = str(record_kind or args.get("kind") or args.get("card_kind") or "").strip().lower()
    if explicit in ("iac", "iac_action", "terraform", "infra"):
        return "iac"
    if explicit in ("mcp", "mcp_tool", "tool"):
        return "mcp"
    if explicit in ("api", "http", "rest", "external_api"):
        return "api"
    if explicit:
        return explicit
    blob = f"{tool_name} {args.get('command') or args.get('cmd') or ''} {args.get('tool') or ''}".lower()
    if any(tok in blob for tok in _IAC_TOOLS):
        return "iac"
    if tool_name.lower().startswith("mcp") or "__" in tool_name.lower() or args.get("mcp"):
        return "mcp"
    if str(args.get("method") or "").upper() in _HTTP_VERBS or args.get("url") or args.get("endpoint"):
        return "api"
    return "external"


def _outbox_compensation_for_card(card: dict[str, Any]) -> dict[str, Any]:
    args = card.get("args") if isinstance(card.get("args"), dict) else {}
    explicit = card.get("compensation") if isinstance(card.get("compensation"), dict) else args.get("compensation")
    comp: dict[str, Any] = dict(explicit) if isinstance(explicit, dict) else {}
    kind = str(card.get("kind") or "external").strip().lower()
    comp.setdefault("kind", kind)
    comp.setdefault("action", comp.get("compensating_action") or "manual_rollback")
    cmd = str(card.get("command") or args.get("command") or args.get("cmd") or "")
    if kind == "iac":
        inv = str(args.get("undo_command") or args.get("inverse_command") or comp.get("command") or "")
        if not inv:
            if args.get("method") or args.get("url"):
                inv = cmd
            elif " apply" in f" {cmd}":
                inv = cmd.replace(" apply", " destroy", 1)
            elif "delete" in cmd.lower() or "destroy" in cmd.lower():
                inv = f"restore previous state captured by plan: {cmd}"
            else:
                inv = cmd
        comp["action"] = comp.get("action") if comp.get("action") != "manual_rollback" else "revert_iac"
        comp.setdefault("command", inv)
        comp.setdefault("target", cmd)
        comp.setdefault("note", "re-apply the inverse IaC plan/destroy to roll back the staged apply")
    elif kind == "api":
        method = str(args.get("method") or card.get("method") or "POST").upper()
        url = str(args.get("url") or args.get("endpoint") or args.get("target") or comp.get("target") or "")
        if comp.get("action") == "manual_rollback":
            comp["action"] = "delete_created_resource" if method == "POST" else "restore_previous_state"
        comp.setdefault("method", "DELETE" if method == "POST" else "PATCH")
        comp.setdefault("target", url)
        comp.setdefault(
            "inverse",
            {
                "method": "DELETE" if method == "POST" else "PATCH",
                "url": url,
                "restore": args.get("previous_state") or args.get("previous_body") or args.get("body"),
            },
        )
    elif kind == "mcp":
        tool = str(card.get("tool_name") or args.get("tool") or args.get("tool_name") or comp.get("tool") or "mcp.tool")
        if comp.get("action") == "manual_rollback":
            comp["action"] = "invoke_inverse"
        comp.setdefault("tool", tool)
        comp.setdefault("target", tool)
        comp.setdefault(
            "inverse",
            args.get("inverse_args") or {"tool": tool, "undo": True, "original_args": args},
        )
    else:
        comp.setdefault("tool", str(card.get("tool_name") or args.get("tool") or ""))
        comp.setdefault("target", str(args.get("target") or args.get("url") or cmd))
    comp.setdefault("card_id", card.get("card_id"))
    comp.setdefault("descriptor_id", f"comp:{card.get('card_id')}")
    comp.setdefault("scope_id", str(card.get("scope_id") or ""))
    comp.setdefault("title", str(card.get("title") or comp.get("target") or comp.get("tool") or "external mutation"))
    comp.setdefault("status", "pending")
    comp.setdefault("created_ts", _b._now())
    comp.setdefault("dry_run", True)
    comp.setdefault("idempotent", True)
    return comp


def _outbox_read_comp_store(conn: sqlite3.Connection, root_id: str) -> dict[str, Any]:
    raw = _b.runtime_kv_get(conn, root_id, _OUTBOX_COMP_KEY, default={})
    if isinstance(raw, dict):
        return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
    if isinstance(raw, list):
        out: dict[str, Any] = {}
        for item in raw:
            if isinstance(item, dict):
                key = str(item.get("descriptor_id") or item.get("id") or len(out))
                out[key] = dict(item)
        return out
    return {}


def _outbox_write_comp_store(conn: sqlite3.Connection, root_id: str, store: dict[str, Any]) -> None:
    _b.runtime_kv_set(conn, root_id, _OUTBOX_COMP_KEY, store)


def _outbox_card_from_action(row: dict[str, Any]) -> dict[str, Any]:
    args = _outbox_parse_args(row.get("args_json"))
    tool = str(row.get("tool_name") or "").strip()
    kind = _outbox_infer_kind(tool, args, record_kind=str(args.get("record_kind") or ""))
    command = str(args.get("command") or args.get("cmd") or args.get("operation") or tool)
    plan_diff = str(args.get("plan_diff") or args.get("diff") or "")
    title = str(args.get("title") or args.get("summary") or command or tool)
    card: dict[str, Any] = {
        "card_id": int(row.get("id") or 0),
        "approval_id": int(row.get("id") or 0),
        "source": "pending_action",
        "scope_id": str(row.get("scope_id") or ""),
        "kind": kind,
        "tool_name": tool,
        "title": title,
        "command": command,
        "args": args,
        "args_json": str(row.get("args_json") or "{}"),
        "args_sha256": str(row.get("args_sha256") or ""),
        "plan_diff": plan_diff,
        "plan_summary": str(args.get("plan_summary") or ""),
        "reason": str(row.get("reason") or ""),
        "status": str(row.get("status") or "pending").strip().lower(),
        "created_ts": float(row.get("created_ts") or 0.0),
        "dry_run": True,
        "editable": True,
        "requires_approval": True,
        "is_dry_run_card": True,
        "selected": str(row.get("status") or "").strip().lower() == "pending",
    }
    card["compensation"] = _outbox_compensation_for_card(card)
    return card


def _outbox_card_from_file(record: dict[str, Any], path: Path, project_root: Path) -> dict[str, Any]:
    command = str(record.get("command") or record.get("cmd") or "")
    kind = _outbox_infer_kind(str(record.get("tool") or ""), record, record_kind=str(record.get("kind") or record.get("type") or "iac"))
    stem = path.stem
    plan_diff = str(record.get("plan_diff") or record.get("diff") or "")
    if not plan_diff:
        for cand in (path.with_suffix(".diff"), path.with_suffix(".patch")):
            if cand.is_file():
                try:
                    plan_diff = cand.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    plan_diff = ""
                break
    if not plan_diff and isinstance(record.get("attachments"), list):
        for att in record.get("attachments") or []:
            if isinstance(att, dict):
                rel = str(att.get("path") or att.get("name") or "")
                if rel:
                    cand = project_root / rel
                    if cand.is_file():
                        try:
                            plan_diff = cand.read_text(encoding="utf-8", errors="replace")[:200_000]
                        except Exception:
                            pass
                        break
    rec_kind = str(record.get("kind") or "")
    title = str(record.get("title") or record.get("summary") or command or record.get("id") or stem)
    card: dict[str, Any] = {
        "card_id": f"file:{path.name}",
        "approval_id": int(record.get("approval_id") or 0),
        "source": "outbox_file",
        "scope_id": str(record.get("scope_id") or ""),
        "kind": kind if kind != "external" else "iac",
        "record_kind": rec_kind,
        "tool_name": str(record.get("tool") or record.get("tool_name") or kind),
        "title": title,
        "command": command,
        "args": {k: record[k] for k in ("tool", "verb", "subverb", "context", "plan_summary") if k in record},
        "plan_diff": plan_diff,
        "plan_summary": str(record.get("plan_summary") or ""),
        "reason": str(record.get("reason") or ""),
        "status": str(record.get("status") or "pending").strip().lower(),
        "created_ts": float(record.get("created_ts") or 0.0),
        "path": str(path.relative_to(project_root).as_posix()) if project_root in path.parents else path.name,
        "outbox_diff_path": str(record.get("diff_path") or ""),
        "dry_run": True,
        "editable": True,
        "requires_approval": True,
        "is_dry_run_card": True,
        "selected": str(record.get("status") or "pending").strip().lower() == "pending",
    }
    card["compensation"] = _outbox_compensation_for_card(card)
    return card


def _outbox_file_records(project_root: Any) -> list[tuple[Path, dict[str, Any]]]:
    root = Path(project_root).expanduser() if str(project_root or "").strip() else None
    if root is None:
        return []
    outbox_dir = root / ".swarm" / "outbox"
    if not outbox_dir.is_dir():
        return []
    rows: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(outbox_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict):
            rows.append((path, data))
    return rows


def outbox_cards(
    conn: sqlite3.Connection,
    scope_id: str = "",
    *,
    project_root: Any = "",
    status: str = "",
    include_resolved: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Editable dry-run cards for pending MCP/API mutations and ``.swarm/outbox/`` IaC plans."""
    root = _scope_root_of(conn, scope_id) if scope_id else str(scope_id or "")
    rows: list[sqlite3.Row] = []
    try:
        if root:
            rows = conn.execute(
                "SELECT a.* FROM pending_external_actions a JOIN scopes s ON s.scope_id=a.scope_id"
                " WHERE s.root_swarm_id=? ORDER BY a.id ASC LIMIT ?",
                (root, max(1, int(limit or 200))),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM pending_external_actions ORDER BY id ASC LIMIT ?",
                (max(1, int(limit or 200)),),
            ).fetchall()
    except sqlite3.Error:
        rows = []
    cards: list[dict[str, Any]] = []
    by_action_id: dict[int, dict[str, Any]] = {}
    all_action_ids: set[int] = set()
    for r in rows:
        card = _outbox_card_from_action(dict(r))
        aid_int = int(card.get("approval_id") or 0)
        if aid_int:
            all_action_ids.add(aid_int)
        st = card["status"]
        if status and st != str(status).strip().lower():
            continue
        if not include_resolved and st not in ("pending", "approved"):
            continue
        by_action_id[aid_int] = card
        cards.append(card)
    project = Path(project_root).expanduser() if str(project_root or "").strip() else None
    if project is not None:
        for path, record in _outbox_file_records(project):
            approval_id = int(record.get("approval_id") or 0)
            if approval_id and approval_id in all_action_ids:
                # The DB row is canonical (even after it resolves); attach the card file path.
                card = by_action_id.get(approval_id)
                if card is None:
                    continue
                card["file_path"] = str(path.relative_to(project).as_posix()) if project in path.parents else path.name
                if not card.get("plan_diff"):
                    diff_path = path.with_suffix(".diff")
                    if diff_path.is_file():
                        try:
                            card["plan_diff"] = diff_path.read_text(encoding="utf-8", errors="replace")[:200_000]
                        except Exception:
                            pass
                continue
            card = _outbox_card_from_file(record, path, project)
            st = card["status"]
            if status and st != str(status).strip().lower():
                continue
            if not include_resolved and st not in ("pending", "approved"):
                continue
            cards.append(card)
    cards.sort(key=lambda c: (0 if c.get("status") == "pending" else 1, -float(c.get("created_ts") or 0)))
    return cards[: max(1, int(limit or 200))]


def outbox_list(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    """Alias for :func:`outbox_cards` (tray/list spelling)."""
    return outbox_cards(*args, **kwargs)


def outbox_stage(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    project_root: Any = "",
    kind: str = "external",
    tool_name: str = "",
    args: Any = None,
    command: str = "",
    plan_diff: str = "",
    reason: str = "",
    actor_session: str = "",
    title: str = "",
    compensation: dict[str, Any] | None = None,
    epoch_num: int = 0,
    tier: int = 3,
) -> dict[str, Any]:
    """Stage one external MCP/API/IaC mutation as a pending DB action + editable dry-run card."""
    payload = _outbox_parse_args(args if args is not None else {})
    kin = _outbox_infer_kind(str(tool_name or ""), payload, record_kind=str(kind or ""))
    payload.setdefault("kind", kin)
    if command:
        payload.setdefault("command", command)
    if plan_diff:
        payload.setdefault("plan_diff", plan_diff)
    if title:
        payload.setdefault("title", title)
    if isinstance(compensation, dict):
        payload.setdefault("compensation", compensation)
    tool = str(tool_name or payload.get("tool") or payload.get("tool_name") or f"{kin}.mutation").strip()
    args_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    res = pending_action_enqueue(
        conn,
        scope_id,
        epoch_num=epoch_num,
        actor_session=actor_session,
        tool_name=tool,
        args_json=args_json,
        tier=tier,
        reason=reason or f"staged {kin} mutation for Outbox review",
    )
    if not res.get("ok"):
        return res
    card = _outbox_card_from_action(dict(res))
    outbox_path = ""
    if str(project_root or "").strip():
        try:
            root = Path(project_root).expanduser()
            outbox_dir = root / ".swarm" / "outbox"
            outbox_dir.mkdir(parents=True, exist_ok=True)
            stem = f"outbox-{kin}-{int(res.get('id') or 0)}"
            document = {
                **card,
                "kind": kin,
                "id": f"outbox-{int(res.get('id') or 0)}",
                "approval_id": int(res.get("id") or 0),
                "status": "pending",
                "created_ts": float(res.get("created_ts") or _b._now()),
                "editable": True,
                "requires_approval": True,
            }
            jpath = outbox_dir / f"{stem}.json"
            _atomic_write_utf8(jpath, json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False))
            if plan_diff:
                dpath = outbox_dir / f"{stem}.diff"
                _atomic_write_utf8(dpath, plan_diff)
                document["outbox_diff_path"] = str(dpath.relative_to(root).as_posix())
                outbox_path = str(jpath.relative_to(root).as_posix())
                card["outbox_diff_path"] = document["outbox_diff_path"]
            else:
                outbox_path = str(jpath.relative_to(root).as_posix())
            card["file_path"] = outbox_path
        except Exception:
            outbox_path = ""
    return {"ok": True, "card": card, "action": dict(res), "approval_id": int(res.get("id") or 0), "outbox_path": outbox_path}


def _outbox_normalize_ids(card_ids: Any) -> list[str]:
    if card_ids is None:
        return []
    if isinstance(card_ids, (str, int)):
        card_ids = [card_ids]
    out: list[str] = []
    for cid in card_ids or []:
        s = str(cid or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def _outbox_match_card(card: dict[str, Any], wanted: set[str]) -> bool:
    cands = {
        str(card.get("card_id") or ""),
        str(card.get("approval_id") or ""),
        f"action:{card.get('approval_id')}",
        f"#{card.get('approval_id')}",
        str(card.get("file_path") or ""),
        str(card.get("path") or ""),
    }
    return bool(cands & wanted)


def _outbox_apply_override_db(conn: sqlite3.Connection, action_id: int, override: dict[str, Any]) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(action_id),)).fetchone()
    if row is None:
        return None
    args = _outbox_parse_args(row["args_json"])
    if isinstance(override.get("args"), dict):
        args.update(override["args"])
    for key in ("command", "plan_diff", "title", "tool_name", "reason"):
        if override.get(key) is not None and str(override.get(key)).strip() != "":
            if key == "tool_name":
                continue
            args[key] = override[key]
    if override.get("args_json") is not None and isinstance(override["args_json"], str):
        raw = override["args_json"]
        args = _outbox_parse_args(raw)
    args_json = json.dumps(args, ensure_ascii=False, sort_keys=True)
    sha = hashlib.sha256(args_json.encode("utf-8")).hexdigest()
    tool = str(override.get("tool_name") or row["tool_name"] or "").strip()
    reason = str(override.get("reason") or row["reason"] or "").strip()[:1000]
    now = _b._now()

    def _op() -> dict[str, Any]:
        conn.execute(
            "UPDATE pending_external_actions SET tool_name=?, args_json=?, args_sha256=?, reason=? WHERE id=? AND status='pending'",
            (tool, args_json[:16000], sha, reason, int(action_id)),
        )
        updated = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(action_id),)).fetchone()
        return dict(updated) if updated is not None else {}

    with contextlib_suppress_sqlite():
        return _b._run_immediate(conn, _op)


class contextlib_suppress_sqlite:
    """Tiny context manager: ignore sqlite errors during best-effort override updates."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return bool(exc_type and issubclass(exc_type, sqlite3.Error))


def _outbox_override_for(overrides: Any, card: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(overrides, dict):
        if isinstance(overrides, list):
            for item in overrides:
                if isinstance(item, dict) and _outbox_match_card(card, {str(item.get("card_id") or item.get("id") or "")}):
                    return dict(item)
        return {}
    keys = [
        str(card.get("card_id")),
        str(card.get("approval_id")),
        f"action:{card.get('approval_id')}",
        f"#{card.get('approval_id')}",
        str(card.get("file_path") or ""),
        str(card.get("path") or ""),
    ]
    found: dict[str, Any] = {}
    for k in keys:
        if k and isinstance(overrides.get(k), dict):
            found.update(overrides[k])
    return found


def outbox_batch_approve(
    conn: sqlite3.Connection,
    scope_id: str = "",
    card_ids: Any = None,
    *,
    project_root: Any = "",
    actor_session: str = "host",
    reason: str = "Approved & executed from Visual Outbox",
    execute: bool = True,
    overrides: Any = None,
    executor: Any = None,
) -> dict[str, Any]:
    """Approve every selected editable card in one batch and record compensating descriptors."""
    root = _scope_root_of(conn, scope_id) if scope_id else str(scope_id or "")
    cards = outbox_cards(conn, root, project_root=project_root, include_resolved=False)
    wanted = _outbox_normalize_ids(card_ids)
    if want_all := (not wanted or wanted == ["all"] or wanted == ["*"]):
        targets = [c for c in cards if c.get("status") == "pending"]
    else:
        wset = set(wanted)
        targets = [c for c in cards if _outbox_match_card(c, wset)]
    approved: list[dict[str, Any]] = []
    executed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    comps: list[dict[str, Any]] = []

    for card in targets:
        st = str(card.get("status") or "").strip().lower()
        if st != "pending":
            skipped.append({"card_id": card.get("card_id"), "reason": f"status is {st or 'unknown'}, not pending"})
            continue
        override = _outbox_override_for(overrides, card)
        if card.get("source") == "pending_action":
            aid = int(card.get("approval_id") or 0)
            if override and not _outbox_apply_override_db(conn, aid, override):
                skipped.append({"card_id": card.get("card_id"), "reason": "pending action vanished during edit"})
                continue
            if override:
                # Refresh card from the edited row before approving.
                row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (aid,)).fetchone()
                if row is not None:
                    card = _outbox_card_from_action(dict(row))
                    card["file_path"] = card.get("file_path") or ""
            sc_for_row = str(card.get("scope_id") or root)
            try:
                host_approval_attest(
                    conn,
                    aid,
                    decision="approved",
                    actor_session=str(actor_session or "host"),
                    role="human",
                    scope_id=root or sc_for_row,
                    reason=reason,
                )
                res = pending_action_resolve(
                    conn,
                    aid,
                    status="approved",
                    actor_session=str(actor_session or "host"),
                    reason=reason,
                    scope_id=root or sc_for_row,
                    actor_role="human",
                    host_attested=True,
                )
            except Exception as exc:
                skipped.append({"card_id": card.get("card_id"), "reason": f"approval failed: {type(exc).__name__}: {exc}"})
                continue
            if not isinstance(res, dict) or not res.get("ok"):
                skipped.append({"card_id": card.get("card_id"), "reason": str((res or {}).get("error") or "approval rejected")})
                continue
            card = {**card, "status": "approved", "approved_ts": _b._now(), "selected": False}
            approved.append(card)
            if execute:
                if callable(executor):
                    try:
                        exec_res = executor(card) or {"ok": True}
                    except Exception as exc:
                        exec_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                    if exec_res.get("ok", True):
                        with contextlib_suppress_sqlite():
                            def _mark_exec() -> None:
                                conn.execute(
                                    "UPDATE pending_external_actions SET status='consumed', resolved_ts=? WHERE id=? AND status='approved'",
                                    (_b._now(), aid),
                                )
                            _b._run_immediate(conn, _mark_exec)
                        card = {**card, "status": "executed", "executed_ts": _b._now(), "execution": exec_res, "dry_run": False, "execution_mode": "live"}
                        executed.append(card)
                    else:
                        card["execution_error"] = str(exec_res.get("error") or "executor failed")
                else:
                    # Honest dry-run: NEVER claim executed / consumed when no executor ran!
                    card = {
                        **card,
                        "status": "approved_dry_run",
                        "dry_run": True,
                        "execution_mode": "dry_run",
                        "execution": {"ok": True, "dry_run": True, "execution_mode": "dry_run"},
                    }
                    approved[-1] = card
        else:
            # File-backed IaC card: apply editable overrides and flip status atomically.
            path = None
            proj = Path(project_root).expanduser() if str(project_root or "").strip() else None
            if proj is not None:
                rel = str(card.get("path") or card.get("file_path") or "")
                if rel:
                    cand = proj / rel
                    if cand.is_file() and (proj / ".swarm" / "outbox") in cand.resolve().parents:
                        path = cand
            if path is None:
                skipped.append({"card_id": card.get("card_id"), "reason": "outbox card file not found"})
                continue
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                skipped.append({"card_id": card.get("card_id"), "reason": f"unreadable outbox card: {exc}"})
                continue
            if isinstance(override.get("args"), dict):
                record.update(override["args"])
            for key in ("command", "plan_diff", "title", "reason"):
                if override.get(key) is not None and str(override.get(key)).strip() != "":
                    record[key] = override[key]
            if override.get("args_json"):
                record.update(_outbox_parse_args(override["args_json"]))
            is_live_exec = bool(execute and callable(executor))
            record["status"] = "executed" if is_live_exec else ("approved_dry_run" if execute else "approved")
            record["approved_ts"] = _b._now()
            if is_live_exec:
                record["executed_ts"] = _b._now()
            elif execute:
                record["dry_run"] = True
                record["execution_mode"] = "dry_run"
            _atomic_write_utf8(path, json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False))
            refreshed = _outbox_card_from_file(record, path, proj) if proj is not None else card
            refreshed["status"] = str(record["status"])
            if execute and not is_live_exec:
                refreshed["dry_run"] = True
                refreshed["execution_mode"] = "dry_run"
            approved.append(refreshed)
            if is_live_exec:
                executed.append(refreshed)
            card = refreshed

        comp = _outbox_compensation_for_card(card)
        comp["status"] = "pending"
        comp["approved_ts"] = _b._now()
        comps.append(comp)
        if root:
            store = _outbox_read_comp_store(conn, root)
            store[str(comp["descriptor_id"])] = comp
            _outbox_write_comp_store(conn, root, store)
        with contextlib_suppress_sqlite():
            audit_append(
                conn,
                scope_id=str(card.get("scope_id") or root),
                epoch_num=int(card.get("epoch_num") or 0) if isinstance(card.get("epoch_num"), (int, float)) else 0,
                actor_session=str(actor_session or "host"),
                role="human",
                event_type="outbox.batch_approve",
                tool_name=str(card.get("tool_name") or card.get("kind") or ""),
                args_sha256=str(card.get("args_sha256") or ""),
                decision="allow",
                reason=reason,
            )

    is_dry_run = bool(execute and not callable(executor))
    _publish_governance_event(
        "governance.outbox_approved",
        root,
        root,
        {"count": len(approved), "executed_count": len(executed), "dry_run": is_dry_run},
    )
    return {
        "ok": True,
        "scope_id": root,
        "approved": approved,
        "executed": executed,
        "skipped": skipped,
        "compensation_descriptors": comps,
        "count": len(approved),
        "executed_count": len(executed),
        "dry_run": is_dry_run,
        "execution_mode": "dry_run" if is_dry_run else ("live" if (execute and callable(executor)) else "approve_only"),
        "all_selected": bool(want_all),
        "execute": bool(execute),
    }


def outbox_batch_reject(
    conn: sqlite3.Connection,
    scope_id: str = "",
    card_ids: Any = None,
    *,
    project_root: Any = "",
    actor_session: str = "host",
    reason: str = "Rejected from Visual Outbox",
) -> dict[str, Any]:
    """Reject selected pending Outbox cards in one batch (terminal, no compensation)."""
    root = _scope_root_of(conn, scope_id) if scope_id else str(scope_id or "")
    cards = outbox_cards(conn, root, project_root=project_root, include_resolved=False)
    wanted = _outbox_normalize_ids(card_ids)
    want_all = not wanted or wanted == ["all"] or wanted == ["*"]
    wset = set(wanted)
    targets = [c for c in cards if c.get("status") == "pending" and (want_all or _outbox_match_card(c, wset))]
    rejected: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for card in targets:
        if card.get("source") == "pending_action":
            aid = int(card.get("approval_id") or 0)
            res = pending_action_resolve(
                conn,
                aid,
                status="rejected",
                actor_session=str(actor_session or "host"),
                reason=reason,
                scope_id=root or "",
                actor_role="human",
                host_attested=True,
            )
            if not isinstance(res, dict) or not res.get("ok"):
                skipped.append({"card_id": card.get("card_id"), "reason": str((res or {}).get("error") or "reject failed")})
                continue
            rejected.append({**card, "status": "rejected"})
        else:
            proj = Path(project_root).expanduser() if str(project_root or "").strip() else None
            rel = str(card.get("path") or card.get("file_path") or "")
            cand = (proj / rel) if (proj is not None and rel) else None
            if cand is None or not cand.is_file():
                skipped.append({"card_id": card.get("card_id"), "reason": "outbox card file not found"})
                continue
            try:
                record = json.loads(cand.read_text(encoding="utf-8"))
                record["status"] = "rejected"
                record["rejected_ts"] = _b._now()
                _atomic_write_utf8(cand, json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False))
                rejected.append({**card, "status": "rejected"})
            except Exception as exc:
                skipped.append({"card_id": card.get("card_id"), "reason": f"unreadable outbox card: {exc}"})
    return {"ok": True, "scope_id": root, "rejected": rejected, "skipped": skipped, "count": len(rejected)}


def outbox_compensations(
    conn: sqlite3.Connection,
    scope_id: str = "",
    *,
    status: str = "",
    pending_only: bool = False,
) -> list[dict[str, Any]]:
    """List stored compensating-undo descriptors for the room's approved external mutations."""
    root = _scope_root_of(conn, scope_id) if scope_id else str(scope_id or "")
    if not root:
        return []
    store = _outbox_read_comp_store(conn, root)
    out: list[dict[str, Any]] = []
    for comp in store.values():
        st = str(comp.get("status") or "pending").lower()
        if status and st != str(status).strip().lower():
            continue
        if pending_only and st in ("compensated", "undone"):
            continue
        out.append(comp)
    out.sort(key=lambda c: float(c.get("created_ts") or 0))
    return out


def outbox_mark_compensated(
    conn: sqlite3.Connection,
    scope_id: str = "",
    descriptor_ids: Any = None,
    *,
    dry_run: bool = False,
    actor_session: str = "host",
    project_root: Any = "",
) -> dict[str, Any]:
    """Compensate (or dry-run) stored Outbox descriptors; idempotent and terminal per descriptor."""
    root = _scope_root_of(conn, scope_id) if scope_id else str(scope_id or "")
    store = _outbox_read_comp_store(conn, root) if root else {}
    wanted = set(_outbox_normalize_ids(descriptor_ids))
    results: list[dict[str, Any]] = []
    compensated: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    now = _b._now()
    for did, comp in store.items():
        if wanted and did not in wanted and str(comp.get("card_id")) not in wanted:
            continue
        st = str(comp.get("status") or "pending").lower()
        if st in ("compensated", "undone"):
            skipped.append({"descriptor_id": did, "reason": f"already {st}"})
            continue
        row = {
            "descriptor_id": did,
            "card_id": comp.get("card_id"),
            "kind": comp.get("kind"),
            "action": comp.get("action"),
            "target": comp.get("target"),
            "command": comp.get("command"),
            "tool": comp.get("tool"),
            "method": comp.get("method"),
            "inverse": comp.get("inverse"),
            "dry_run": bool(dry_run),
            "ok": True,
            "compensated": not dry_run,
        }
        results.append(row)
        if not dry_run:
            comp = {**comp, "status": "compensated", "compensated_ts": now, "compensated_by": str(actor_session or "host")}
            store[did] = comp
            compensated.append(dict(comp))
        else:
            compensated.append({**comp, "would_compensate": True})
    if root and not dry_run and compensated:
        _outbox_write_comp_store(conn, root, store)
        with contextlib_suppress_sqlite():
            audit_append(
                conn,
                scope_id=root,
                actor_session=str(actor_session or "host"),
                role="human",
                event_type="outbox.external_undo",
                decision="allow",
                reason=f"compensated {len(compensated)} external outbox mutation(s)",
            )
    # Refresh any file-backed card records as compensated when a project root is known.
    if not dry_run and compensated and str(project_root or "").strip():
        proj = Path(project_root).expanduser()
        for comp in compensated:
            cid = str(comp.get("card_id") or "")
            if not cid.startswith("file:"):
                continue
            name = cid.split(":", 1)[1]
            cand = proj / ".swarm" / "outbox" / name
            if not cand.is_file():
                continue
            try:
                rec = json.loads(cand.read_text(encoding="utf-8"))
                rec["status"] = "compensated"
                rec["compensated_ts"] = now
                _atomic_write_utf8(cand, json.dumps(rec, indent=2, sort_keys=True, ensure_ascii=False))
            except Exception:
                pass
    return {
        "ok": True,
        "scope_id": root,
        "dry_run": bool(dry_run),
        "descriptors": results,
        "compensated": compensated,
        "skipped": skipped,
        "compensated_count": len(compensated),
        "remaining": len([c for c in store.values() if str(c.get("status") or "pending").lower() == "pending"]),
    }

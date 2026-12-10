"""Swarm bus submodule: governance."""
from __future__ import annotations

import hashlib, json, os, sqlite3
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b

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

def pending_action_resolve(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    status: str = "approved",
    actor_session: str = "",
    reason: str = "",
) -> dict[str, Any]:
    norm = str(status or "approved").strip().lower()
    if norm in ("approve", "approved"):
        norm = "approved"
    elif norm in ("reject", "rejected", "deny", "denied"):
        norm = "rejected"

    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(action_id),)).fetchone()
        if row is None:
            return {"ok": False, "error": f"pending_action #{action_id} not found"}
        now = _b._now()
        conn.execute(
            "UPDATE pending_external_actions SET status=?, resolved_ts=? WHERE id=?",
            (norm, now, int(action_id)),
        )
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
            actor_session=actor_session or "owner",
            role="owner",
            event_type="approval.resolve",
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
                "UPDATE pending_external_actions SET status=?, resolved_ts=?, reason=CASE WHEN ?!='' THEN ? ELSE reason END WHERE id=?",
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
                actor_session=actor_session or "owner",
                role="owner",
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

    def _op() -> dict[str, Any]:
        last = conn.execute("SELECT entry_hash FROM audit_chain ORDER BY seq DESC LIMIT 1").fetchone()
        prev_h = str(last["entry_hash"]) if last is not None else ("0" * 64)
        entry_h = _compute_audit_hash(prev_h, eff_ts, sc, ep, actor, rl, ev_t, tname, asha, dec, rsn, cost)
        seq = int(conn.execute(
            "INSERT INTO audit_chain(ts, scope_id, epoch_num, actor_session, role, event_type, tool_name, args_sha256, decision, reason, cost_usd, prev_hash, entry_hash)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (eff_ts, sc, ep, actor, rl, ev_t, tname, asha, dec, rsn, cost, prev_h, entry_h),
        ).lastrowid or 0)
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
        return out

    res = _b._run_immediate(conn, _op)
    if receipt_path is not None and res.get("ok"):
        try:
            write_epoch_receipt(receipt_path, {
                "seq": res["seq"],
                "scope_id": sc,
                "event_type": ev_t,
                "decision": dec,
                "entry_hash": res["entry_hash"],
                "prev_hash": res["prev_hash"],
            })
        except Exception:
            pass
    return res

def audit_verify(
    conn: sqlite3.Connection,
    scope_id: str | None = None,
    receipt_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Verify full SHA-256 audit_chain integrity, optional external JSONL receipt anchor, and denial spikes."""
    rows = conn.execute("SELECT * FROM audit_chain ORDER BY seq ASC").fetchall()
    expected_prev = "0" * 64
    anomalies: list[str] = []
    broken_seq: int | None = None
    verified = True
    denials_by_actor: dict[str, list[float]] = {}
    scope_entries = 0
    chain_hashes: dict[int, str] = {}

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
        expected_prev = entry_h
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

    if receipt_path is not None and Path(receipt_path).is_file():
        try:
            for line in Path(receipt_path).read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                r_seq = int(rec.get("seq") or 0)
                r_hash = str(rec.get("entry_hash") or "")
                if r_seq > 0 and r_hash and chain_hashes.get(r_seq) != r_hash:
                    verified = False
                    anomalies.append(f"receipt_mismatch_seq_{r_seq}")
        except Exception as exc:
            verified = False
            anomalies.append(f"receipt_parse_error:{exc}")

    return {
        "verified": verified,
        "entries": scope_entries if scope_id is not None else len(rows),
        "total_chain_entries": len(rows),
        "broken_seq": broken_seq,
        "anomalies": anomalies,
    }

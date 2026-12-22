"""Swarm bus submodule: campaigns_audit."""
from __future__ import annotations

import hashlib, json, math, os, sqlite3, uuid
from collections.abc import Mapping
from typing import Any

from ._ref import bus_ref as _b


def _publish_camp_event(
    event_type: str, root_swarm_id: str, scope_id: str, payload: dict[str, Any] | None = None
) -> None:
    hub = getattr(_b, "EVENT_HUB", None)
    publish = getattr(hub, "publish", None)
    if not callable(publish):
        return
    r_id = str(root_swarm_id or scope_id or "")
    s_id = str(scope_id or r_id)
    if not (r_id or s_id):
        return
    try:
        publish(event_type, root_swarm_id=r_id, scope_id=s_id, payload=dict(payload or {}))
    except Exception:
        pass

def _budget_snapshot(conn: sqlite3.Connection, root_swarm_id: str, scope_id: str, max_members_override: int | None = None) -> dict[str, Any]:
    root, scope = _b.scope_get(conn, root_swarm_id), _b.scope_get(conn, scope_id)
    tree_live = int(conn.execute("SELECT COUNT(*) AS n FROM roster r JOIN scopes s ON r.scope_id=s.scope_id WHERE s.root_swarm_id=? AND r.state NOT IN ('retired', 'dormant')", (root_swarm_id,)).fetchone()["n"])
    scope_live = int(conn.execute("SELECT COUNT(*) AS n FROM roster WHERE scope_id=? AND state NOT IN ('retired', 'dormant')", (scope_id,)).fetchone()["n"])
    pending = int(conn.execute("SELECT COUNT(*) AS n FROM steps WHERE scope_id=? AND status='pending'", (scope_id,)).fetchone()["n"])
    is_tier_c = bool(root and (str(root.get("tier") or "").upper() == "C"
                               or conn.execute("SELECT 1 FROM scopes WHERE root_swarm_id=? AND parent_scope_id IS NOT NULL LIMIT 1", (root_swarm_id,)).fetchone()))
    if max_members_override is not None:
        ov = int(max_members_override)
        default_cap = 0 if ov <= 0 else ov
    elif _b._TREE_CAP_CONFIGURED:
        default_cap = _b.TREE_CAP
    elif _b.SWARM_MAX_MEMBERS <= 0:
        default_cap = 0
    else:
        default_cap = _b.SWARM_MAX_MEMBERS
    tree_cap = int(root["max_members"] or 0) if (root and int(root["max_members"] or 0) > 0) else default_cap
    scope_cap = int(scope["max_members"] or 0) if (scope and int(scope["max_members"] or 0) > 0) else tree_cap
    ok = (tree_cap <= 0 or tree_live < tree_cap) and (scope_cap <= 0 or scope_live < scope_cap)
    free = 999999 if tree_cap <= 0 else max(0, tree_cap - tree_live)
    return {
        "ok": ok, "allowed": ok, "root_swarm_id": root_swarm_id, "scope_id": scope_id,
        "tree_live": tree_live, "tree_cap": tree_cap,
        "scope_live": scope_live, "scope_cap": scope_cap, "pending": pending,
        "free": free, "unlimited": tree_cap <= 0,
        "children_max": _b.CHILDREN_MAX, "spawn_depth": _b.DEPTH_LIMIT,
    }

def budget_check(conn: sqlite3.Connection, root_swarm_id: str, scope_id: str) -> dict[str, Any]:
    """Atomic tree-wide and scope-local live member cap check under BEGIN IMMEDIATE."""
    return _b._run_immediate(conn, lambda: _budget_snapshot(conn, root_swarm_id, scope_id))

def _ensure_campaign_pause_reason_column(conn: sqlite3.Connection) -> bool:
    """Idempotently ensure ``campaigns.pause_reason`` exists on legacy/pre-migration DBs."""
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(campaigns)").fetchall()}
    except sqlite3.Error:
        return False
    if "pause_reason" in cols:
        return True
    try:
        conn.execute("ALTER TABLE campaigns ADD COLUMN pause_reason TEXT NOT NULL DEFAULT ''")
        return True
    except sqlite3.Error:
        return False


def _campaign_has_pause_reason_column(conn: sqlite3.Connection) -> bool:
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(campaigns)").fetchall()}
        return "pause_reason" in cols
    except sqlite3.Error:
        return False


def _format_campaign(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    d["target_metric"] = _b._parse_meta(d.get("target_metric_json"))
    inv = _b._decode_json_val(d.get("invariants_json"))
    d["invariants"] = inv if isinstance(inv, list) else []
    d.setdefault("pause_reason", "")
    return d

def _format_epoch(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    fc = _b._decode_json_val(d.get("files_changed_json"))
    ls = _b._decode_json_val(d.get("lessons_json"))
    d["files_changed"] = fc if isinstance(fc, list) else []
    d["lessons"] = ls if isinstance(ls, list) else []
    return d

def _format_backlog_item(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    fh = _b._decode_json_val(d.get("files_hint_json"))
    d["files_hint"] = fh if isinstance(fh, list) else []
    d["meta"] = _b._parse_meta(d.get("meta_json"))
    return d

def campaign_open(
    conn: sqlite3.Connection,
    *,
    campaign_id: str = "",
    scope_id: str = "",
    root_swarm_id: str = "",
    owner_session: str = "",
    goal: str = "",
    mode: str = "bounded",
    target_metric: Any = None,
    max_epochs: int = 0,
    max_wall_seconds: float = 0.0,
    max_cost_usd: float = 0.0,
    base_branch: str = "",
    campaign_branch: str = "",
    invariants: list[str] | None = None,
) -> dict[str, Any]:
    cid = (campaign_id or f"camp-{uuid.uuid4().hex[:10]}").strip()[:96]
    eff_mode = str(mode or "bounded").strip().lower()
    if eff_mode not in ("bounded", "metric", "overnight"):
        eff_mode = "bounded"
    clean_goal = str(goal or "").strip()
    inv_list = [str(x).strip() for x in (invariants or []) if str(x or "").strip()]
    sig = hashlib.sha256(f"{cid}|{clean_goal}|{'|'.join(inv_list)}".encode("utf-8")).hexdigest()[:16]
    tm_json = _b._to_json(target_metric if isinstance(target_metric, dict) else ({"expr": str(target_metric)} if target_metric else {}), "{}")
    c_branch = (campaign_branch or f"swarm/{cid}").strip()[:128]
    now = _b._now()

    def _op() -> dict[str, Any]:
        conn.execute(
            "INSERT INTO campaigns(campaign_id, scope_id, root_swarm_id, owner_session, goal, mode, target_metric_json,"
            " max_epochs, max_wall_seconds, max_cost_usd, base_branch, campaign_branch, state, invariants_json,"
            " signature_hash, current_epoch, total_cost_usd, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, 0, 0.0, ?, ?)"
            " ON CONFLICT(campaign_id) DO UPDATE SET updated_ts=excluded.updated_ts",
            (cid, str(scope_id or ""), str(root_swarm_id or scope_id or ""), str(owner_session or ""), clean_goal, eff_mode,
             tm_json, max(0, int(max_epochs if max_epochs is not None else 0)), max(0.0, float(max_wall_seconds or 0.0)), max(0.0, float(max_cost_usd or 0.0)),
             str(base_branch or ""), c_branch, json.dumps(inv_list, ensure_ascii=False), sig, now, now),
        )
        row = conn.execute("SELECT * FROM campaigns WHERE campaign_id=?", (cid,)).fetchone()
        assert row is not None
        out = _format_campaign(row)
        out["ok"] = True
        _publish_camp_event("campaign.opened", str(root_swarm_id or scope_id or ""), str(scope_id or ""), {"campaign_id": cid, "state": "active"})
        return out

    return _b._run_immediate(conn, _op)

def campaign_get(conn: sqlite3.Connection, campaign_id: str) -> dict[str, Any] | None:
    if not campaign_id:
        return None
    row = conn.execute("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
    return _format_campaign(row) if row is not None else None

def campaign_for_scope(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any] | None:
    if not scope_id:
        return None
    row = conn.execute(
        "SELECT * FROM campaigns WHERE scope_id=? OR root_swarm_id=? ORDER BY updated_ts DESC, created_ts DESC LIMIT 1",
        (scope_id, scope_id),
    ).fetchone()
    return _format_campaign(row) if row is not None else None

def campaign_pending_summary(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    """Return {campaign_id, current_epoch, pending_backlog_count, next_action} for scope_id."""
    camp = campaign_for_scope(conn, scope_id)
    if camp is None:
        return {"campaign_id": "", "current_epoch": 0, "pending_backlog_count": 0, "next_action": ""}
    cid = str(camp["campaign_id"])
    cur_ep = int(camp.get("current_epoch") or 0)
    max_ep = int(camp.get("max_epochs") or 0)
    cnt_row = conn.execute(
        "SELECT COUNT(*) AS n FROM backlog_items WHERE campaign_id=? AND status='pending'",
        (cid,),
    ).fetchone()
    pending_cnt = int(cnt_row["n"] or 0) if cnt_row is not None else 0
    can_advance = str(camp.get("state") or "") == "active" and (max_ep <= 0 or cur_ep < max_ep)
    next_act = "hive_scope(action='campaign_next_epoch')" if (pending_cnt > 0 and can_advance) else ""
    return {
        "campaign_id": cid,
        "current_epoch": cur_ep,
        "pending_backlog_count": pending_cnt,
        "next_action": next_act,
    }

def campaign_list(conn: sqlite3.Connection, *, scope_id: str = "", state: str = "", limit: int = 50) -> list[dict[str, Any]]:
    sql = "SELECT * FROM campaigns WHERE 1=1"
    params: list[Any] = []
    if scope_id:
        sql += " AND (scope_id=? OR root_swarm_id=?)"
        params.extend([scope_id, scope_id])
    if state:
        sql += " AND state=?"
        params.append(state.strip().lower())
    sql += " ORDER BY updated_ts DESC LIMIT ?"
    params.append(max(1, min(int(limit or 50), 200)))
    return [_format_campaign(r) for r in conn.execute(sql, params).fetchall()]

def campaign_update(conn: sqlite3.Connection, campaign_id: str, **fields: Any) -> dict[str, Any]:
    allowed = {
        "scope_id", "root_swarm_id", "owner_session", "goal", "mode", "state",
        "max_epochs", "max_wall_seconds", "max_cost_usd", "base_branch", "campaign_branch",
        "current_epoch", "total_cost_usd", "capsule_text", "morning_digest", "pause_reason", "ended_ts",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not campaign_id:
        return {"ok": False, "error": "campaign_id is required"}

    def _op() -> dict[str, Any]:
        if campaign_get(conn, campaign_id) is None:
            return {"ok": False, "error": f"campaign {campaign_id!r} not found"}
        if "pause_reason" in updates:
            updates["pause_reason"] = str(updates["pause_reason"] or "").strip()[:400]
            if not _ensure_campaign_pause_reason_column(conn):
                updates.pop("pause_reason", None)
        elif updates.get("state") == "active" and _campaign_has_pause_reason_column(conn):
            updates["pause_reason"] = ""
        updates["updated_ts"] = _b._now()
        if updates.get("state") in ("completed", "converged", "cancelled") and "ended_ts" not in updates:
            updates["ended_ts"] = _b._now()
        cols = ", ".join(f"{k}=?" for k in updates)
        conn.execute(f"UPDATE campaigns SET {cols} WHERE campaign_id=?", (*updates.values(), campaign_id))
        out = campaign_get(conn, campaign_id)
        assert out is not None
        out["ok"] = True
        _publish_camp_event("campaign.updated", str(out.get("root_swarm_id") or out.get("scope_id") or ""), str(out.get("scope_id") or ""), {"campaign_id": campaign_id, "state": str(out.get("state") or "")})
        return out

    return _b._run_immediate(conn, _op)

def epoch_start(
    conn: sqlite3.Connection,
    campaign_id: str,
    *,
    scope_id: str = "",
    coordinator_session: str = "",
    branch_name: str = "",
    base_sha: str = "",
) -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        camp = campaign_get(conn, campaign_id)
        if camp is None:
            return {"ok": False, "error": f"campaign {campaign_id!r} not found"}
        mx = conn.execute("SELECT COALESCE(MAX(epoch_num), 0) AS n FROM epochs WHERE campaign_id=?", (campaign_id,)).fetchone()
        ep_num = max(int(camp.get("current_epoch") or 0), int(mx["n"] or 0) if mx else 0) + 1
        now = _b._now()
        eff_scope = str(scope_id or camp.get("scope_id") or "")
        conn.execute(
            "INSERT INTO epochs(campaign_id, epoch_num, scope_id, coordinator_session, branch_name, base_sha, state, started_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, 'active', ?)",
            (campaign_id, ep_num, eff_scope, str(coordinator_session or ""), str(branch_name or camp.get("campaign_branch") or ""), str(base_sha or ""), now),
        )
        conn.execute(
            "UPDATE campaigns SET current_epoch=?, scope_id=CASE WHEN ?='' THEN scope_id ELSE ? END, state='active', updated_ts=? WHERE campaign_id=?",
            (ep_num, eff_scope, eff_scope, now, campaign_id),
        )
        ep_row = conn.execute("SELECT * FROM epochs WHERE campaign_id=? AND epoch_num=?", (campaign_id, ep_num)).fetchone()
        assert ep_row is not None
        _publish_camp_event("campaign.epoch_started", str(camp.get("root_swarm_id") or eff_scope), eff_scope, {"campaign_id": campaign_id, "epoch_num": ep_num})
        return {"ok": True, "campaign_id": campaign_id, "epoch_num": ep_num, "epoch": _format_epoch(ep_row)}

    return _b._run_immediate(conn, _op)

def epoch_close(
    conn: sqlite3.Connection,
    campaign_id: str,
    epoch_num: int = 0,
    *,
    state: str = "passed",
    outcome: str = "",
    metric_value: float | None = None,
    cost_usd: float = 0.0,
    wall_seconds: float = 0.0,
    files_changed: list[str] | None = None,
    error_signature: str = "",
    lessons: list[str] | None = None,
    summary: str = "",
    end_sha: str = "",
) -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        camp = campaign_get(conn, campaign_id)
        if camp is None:
            return {"ok": False, "error": f"campaign {campaign_id!r} not found"}
        ep_n = int(epoch_num or camp.get("current_epoch") or 0)
        if ep_n <= 0:
            r = conn.execute("SELECT epoch_num FROM epochs WHERE campaign_id=? ORDER BY epoch_num DESC LIMIT 1", (campaign_id,)).fetchone()
            ep_n = int(r["epoch_num"]) if r else 0
        ep_row = conn.execute("SELECT * FROM epochs WHERE campaign_id=? AND epoch_num=?", (campaign_id, ep_n)).fetchone()
        if ep_row is None:
            return {"ok": False, "error": f"epoch {ep_n} not found in {campaign_id!r}"}
        prev_m = conn.execute(
            "SELECT metric_value FROM epochs WHERE campaign_id=? AND epoch_num<? AND metric_value IS NOT NULL ORDER BY epoch_num DESC LIMIT 1",
            (campaign_id, ep_n),
        ).fetchone()
        m_val: float | None = None
        if metric_value is not None and not isinstance(metric_value, bool):
            try:
                _mv_f = float(metric_value)
                if math.isfinite(_mv_f):
                    m_val = _mv_f
            except (TypeError, ValueError):
                m_val = None
        m_delta = (m_val - float(prev_m["metric_value"])) if (m_val is not None and prev_m is not None and prev_m["metric_value"] is not None) else None
        now = _b._now()
        ep_cost = max(0.0, float(cost_usd or 0.0))
        wall = max(0.0, float(wall_seconds or (now - float(ep_row["started_ts"] or now))))
        fc_list = sorted(dict.fromkeys(str(x).strip() for x in (files_changed or []) if str(x or "").strip()))
        ls_list = [str(x).strip()[:240] for x in (lessons or []) if str(x or "").strip()]
        conn.execute(
            "UPDATE epochs SET state=?, outcome=?, metric_value=?, metric_delta=?, cost_usd=?, wall_seconds=?,"
            " files_changed_json=?, error_signature=?, lessons_json=?, summary=?, end_sha=?, ended_ts=?"
            " WHERE campaign_id=? AND epoch_num=?",
            (
                str(state or "passed").strip().lower(), str(outcome or state or "passed").strip()[:128],
                m_val, m_delta, ep_cost, wall, json.dumps(fc_list, ensure_ascii=False),
                str(error_signature or "").strip()[:240], json.dumps(ls_list, ensure_ascii=False),
                str(summary or "").strip()[:2000], str(end_sha or "").strip()[:64], now, campaign_id, ep_n,
            ),
        )
        new_total = float(camp.get("total_cost_usd") or 0.0) + ep_cost
        conn.execute("UPDATE campaigns SET total_cost_usd=?, updated_ts=? WHERE campaign_id=?", (new_total, now, campaign_id))
        updated_ep = conn.execute("SELECT * FROM epochs WHERE campaign_id=? AND epoch_num=?", (campaign_id, ep_n)).fetchone()
        assert updated_ep is not None
        capsule = build_epoch_capsule(conn, campaign_id)
        conn.execute("UPDATE campaigns SET capsule_text=?, updated_ts=? WHERE campaign_id=?", (capsule, now, campaign_id))
        breakers = check_epoch_breakers(conn, campaign_id)
        return {"ok": True, "epoch": _format_epoch(updated_ep), "capsule": capsule, "breakers": breakers}

    return _b._run_immediate(conn, _op)

def backlog_add(
    conn: sqlite3.Connection,
    campaign_id: str,
    title: str,
    *,
    description: str = "",
    priority: int = 50,
    source: str = "initial",
    epoch_num: int = 0,
    files_hint: list[str] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean_title = str(title or "").strip()[:240]
    if not (campaign_id and clean_title):
        return {"ok": False, "error": "campaign_id and title are required"}
    sig = hashlib.sha256(clean_title.lower().encode("utf-8")).hexdigest()[:16]
    fh_json = json.dumps([str(x).strip() for x in (files_hint or []) if str(x or "").strip()], ensure_ascii=False)
    m_json = _b._to_json(meta or {}, "{}")
    now = _b._now()

    def _op() -> dict[str, Any]:
        dup = conn.execute(
            "SELECT * FROM backlog_items WHERE campaign_id=? AND signature_hash=? AND status IN ('pending', 'active', 'done', 'rejected', 'wontfix') LIMIT 1",
            (campaign_id, sig),
        ).fetchone()
        if dup is not None:
            return {"ok": True, "deduplicated": True, "item": _format_backlog_item(dup)}
        bid = int(conn.execute(
            "INSERT INTO backlog_items(campaign_id, title, description, priority, status, source, epoch_num, files_hint_json, signature_hash, meta_json, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)",
            (campaign_id, clean_title, str(description or "").strip()[:2000], int(priority or 50), str(source or "initial"),
             int(epoch_num or 0), fh_json, sig, m_json, now, now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM backlog_items WHERE id=?", (bid,)).fetchone()
        assert row is not None
        return {"ok": True, "deduplicated": False, "item": _format_backlog_item(row)}

    return _b._run_immediate(conn, _op)

def backlog_list(conn: sqlite3.Connection, campaign_id: str, *, status: str = "", limit: int = 100) -> list[dict[str, Any]]:
    if not campaign_id:
        return []
    sql = "SELECT * FROM backlog_items WHERE campaign_id=?"
    params: list[Any] = [campaign_id]
    if status:
        sql += " AND status=?"
        params.append(status.strip().lower())
    sql += " ORDER BY priority ASC, id ASC LIMIT ?"
    params.append(max(1, min(int(limit or 100), 300)))
    return [_format_backlog_item(r) for r in conn.execute(sql, params).fetchall()]

def backlog_update(
    conn: sqlite3.Connection,
    item_id: int = 0,
    *,
    backlog_item_id: int | None = None,
    status: str = "",
    priority: int | None = None,
    epoch_num: int | None = None,
    meta_patch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    target_id = int(backlog_item_id if backlog_item_id is not None else item_id)
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM backlog_items WHERE id=?", (target_id,)).fetchone()
        if row is None:
            return {"ok": False, "error": f"backlog item #{target_id} not found"}
        st = (status or str(row["status"])).strip().lower()
        prio = int(priority) if priority is not None else int(row["priority"])
        ep = int(epoch_num) if epoch_num is not None else int(row["epoch_num"] or 0)
        meta = _b._parse_meta(row["meta_json"])
        if isinstance(meta_patch, dict):
            meta.update(meta_patch)
        conn.execute(
            "UPDATE backlog_items SET status=?, priority=?, epoch_num=?, meta_json=?, updated_ts=? WHERE id=?",
            (st, prio, ep, json.dumps(meta, ensure_ascii=False), _b._now(), target_id),
        )
        out = conn.execute("SELECT * FROM backlog_items WHERE id=?", (target_id,)).fetchone()
        assert out is not None
        return {"ok": True, "item": _format_backlog_item(out)}

    return _b._run_immediate(conn, _op)

def build_epoch_capsule(conn: sqlite3.Connection, campaign_id: str, *, max_bytes: int = 6144) -> str:
    """Compile <=6 KB Institutional Memory Capsule for fresh epoch coordinator rotation."""
    camp = campaign_get(conn, campaign_id)
    if camp is None:
        return ""
    lines: list[str] = [
        f"# Campaign `{campaign_id}` ({camp['mode']} · Epoch {int(camp.get('current_epoch') or 0)}/{int(camp.get('max_epochs') or 0)})",
        f"**Goal:** {camp['goal'][:400]}",
    ]
    if camp.get("invariants"):
        lines.append("**Non-Negotiables:** " + "; ".join(str(x)[:120] for x in camp["invariants"][:6]))
    epochs = [
        _format_epoch(r)
        for r in conn.execute("SELECT * FROM epochs WHERE campaign_id=? ORDER BY epoch_num DESC LIMIT 6", (campaign_id,)).fetchall()
    ]
    if epochs:
        lines.append("\n## Recent Epochs")
        for ep in reversed(epochs):
            mv = f"{ep['metric_value']:.4g}" if ep["metric_value"] is not None else "-"
            md = f"{ep['metric_delta']:+.4g}" if ep["metric_delta"] is not None else "-"
            lines.append(f"- E{ep['epoch_num']} [{ep['state']}] metric={mv} (Δ{md}) cost=${ep['cost_usd']:.2f}: {ep['summary'][:140]}")
        lessons = []
        for ep in epochs:
            for l in ep["lessons"]:
                if l not in lessons:
                    lessons.append(l)
        if lessons:
            lines.append("\n## Verified Invariants & Lessons")
            lines.extend(f"- {l[:160]}" for l in lessons[:8])
    pending = backlog_list(conn, campaign_id, status="pending", limit=8)
    if pending:
        lines.append("\n## Next Backlog Slices")
        for b in pending:
            lines.append(f"- #{b['id']} (p={b['priority']}): {b['title'][:120]}")
    text = "\n".join(lines)
    raw = text.encode("utf-8")
    if len(raw) > max_bytes:
        text = raw[: max(64, max_bytes - 4)].decode("utf-8", errors="ignore").rstrip() + "\n..."
    return text

def check_epoch_breakers(conn: sqlite3.Connection, campaign_id: str, *, epsilon: float = 0.005) -> dict[str, Any]:
    """Evaluate 4 deterministic overnight circuit breakers: oscillation, diminishing returns, 2x failure streak, and caps."""
    camp = campaign_get(conn, campaign_id)
    if camp is None:
        return {"tripped": False, "breakers": [], "reason": "campaign_not_found", "recommended_state": "active", "campaign_id": campaign_id}
    closed = [
        _format_epoch(r)
        for r in conn.execute(
            "SELECT * FROM epochs WHERE campaign_id=? AND state!='active' ORDER BY epoch_num ASC",
            (campaign_id,),
        ).fetchall()
    ]
    breakers: list[str] = []
    rec_state = "active"

    # 1. Oscillation / ping-pong A -> B -> A
    if len(closed) >= 3:
        e_prev2, e_prev1, e_cur = closed[-3], closed[-2], closed[-1]
        sig2 = (tuple(e_prev2["files_changed"]), e_prev2.get("error_signature") or "")
        sig1 = (tuple(e_prev1["files_changed"]), e_prev1.get("error_signature") or "")
        sig0 = (tuple(e_cur["files_changed"]), e_cur.get("error_signature") or "")
        non_empty = bool(sig0[0] or sig0[1])
        if non_empty and sig0 == sig2 and sig0 != sig1:
            breakers.append("oscillation")
            rec_state = "paused"
        elif e_cur["metric_value"] is not None and e_prev1["metric_value"] is not None and e_prev2["metric_value"] is not None:
            d1 = float(e_prev1["metric_value"]) - float(e_prev2["metric_value"])
            d0 = float(e_cur["metric_value"]) - float(e_prev1["metric_value"])
            if d1 * d0 < 0 and abs(float(e_cur["metric_value"]) - float(e_prev2["metric_value"])) < epsilon and sig0[0] and sig0[0] == sig2[0]:
                breakers.append("oscillation")
                rec_state = "paused"

    # 2. Diminishing returns (< epsilon over 3 consecutive closed epochs)
    if len(closed) >= 3:
        tail3 = closed[-3:]
        if all(ep["metric_delta"] is not None and abs(float(ep["metric_delta"])) < float(epsilon) for ep in tail3):
            breakers.append("diminishing_returns")
            if rec_state == "active":
                rec_state = "converged"

    # 3. 2 consecutive failed epochs
    if len(closed) >= 2 and all(ep["state"] in ("failed", "error") for ep in closed[-2:]):
        breakers.append("consecutive_failures")
        rec_state = "paused"

    # 4. Budget / Epoch / Wall cap
    max_cost = float(camp.get("max_cost_usd") or 0.0)
    if max_cost > 0 and float(camp.get("total_cost_usd") or 0.0) >= max_cost:
        breakers.append("cost_cap")
        rec_state = "paused"
    max_ep = int(camp.get("max_epochs") or 0)
    if max_ep > 0 and int(camp.get("current_epoch") or 0) >= max_ep:
        breakers.append("epoch_cap")
        if rec_state == "active":
            rec_state = "completed"
    max_wall = float(camp.get("max_wall_seconds") or 0.0)
    if max_wall > 0 and (_b._now() - float(camp.get("created_ts") or _b._now())) >= max_wall:
        breakers.append("wall_cap")
        if rec_state == "active":
            rec_state = "paused"

    return {
        "tripped": bool(breakers),
        "breakers": breakers,
        "reason": ", ".join(breakers) if breakers else "",
        "recommended_state": rec_state,
        "campaign_id": campaign_id,
    }

def _merge_cost_status_local(*statuses: Any) -> str:
    """Reuse ``_board.telemetry_shared.merge_cost_status`` (priced > estimated > unknown)."""
    try:
        from _board.telemetry_shared import merge_cost_status as _shared_mcs
        return _shared_mcs(*statuses)
    except Exception:
        best = "unknown"
        for raw in statuses:
            s = str(raw or "").strip().lower()
            if s in ("priced", "reported"):
                return "priced"
            if s in ("estimated", "api_equiv_estimated"):
                best = "estimated"
        return best


def _norm_changed_path(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        p = os.path.normcase(os.path.normpath(os.path.abspath(s)))
    except Exception:
        p = os.path.normpath(s)
    return p.replace("\\", "/")


def record_usage_and_check_budget(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    cost_usd: float = 0.0,
    cost_status: str = "",
    uncached_tokens: int = 0,
    wall_seconds: float = 0.0,
    compute_seconds: float = 0.0,
    files_changed: int = 0,
    files_changed_paths: list[str] | tuple[str, ...] | None = None,
    write_calls: int = 0,
    loc_churn: int = 0,
    tool_errors: int = 0,
    command_nonzero: int = 0,
    policy_blocks: int = 0,
    tool_failures: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    reasoning_tokens: int = 0,
    total_tokens: int = 0,
    limits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Accumulate 5D blast-radius budget usage on scope_id and return ok | warn_80 | freeze_100."""
    if not scope_id:
        return {"ok": False, "status": "ok", "error": "scope_id is required"}

    dim_map = {
        "cost_usd": "max_cost_usd",
        "uncached_tokens": "max_uncached_tokens",
        "wall_seconds": "max_wall_seconds",
        "files_changed": "max_files_changed",
        "loc_churn": "max_loc_churn",
        "tool_errors": "max_tool_errors",
    }

    def _eval(usage: dict[str, Any], eff_lim: dict[str, Any]) -> tuple[str, list[str], list[str]]:
        warned: list[str] = []
        exceeded: list[str] = []
        for ukey, lkey in dim_map.items():
            lim_val = float(eff_lim.get(lkey) or eff_lim.get(ukey) or 0.0)
            if lim_val <= 0:
                continue
            cur_val = float(usage.get(ukey) or 0.0)
            if cur_val >= lim_val:
                exceeded.append(ukey)
            elif cur_val >= 0.8 * lim_val:
                warned.append(ukey)
        status = "freeze_100" if exceeded else ("warn_80" if warned else "ok")
        return status, warned, exceeded

    norm_paths = [np for p in (files_changed_paths or ()) if (np := _norm_changed_path(p))]
    # NC-5: Zero-delta read-only fast path (ZERO BEGIN IMMEDIATE writes!)
    has_delta = (
        max(0.0, float(cost_usd or 0.0)) > 0.0
        or max(0, int(uncached_tokens or 0)) > 0
        or max(0, int(cache_read_tokens or 0)) > 0
        or max(0, int(cache_write_tokens or 0)) > 0
        or max(0, int(reasoning_tokens or 0)) > 0
        or max(0, int(total_tokens or 0)) > 0
        or max(0.0, float(wall_seconds or 0.0)) > 0.0
        or max(0.0, float(compute_seconds or 0.0)) > 0.0
        or max(0, int(files_changed or 0)) > 0
        or bool(norm_paths)
        or max(0, int(write_calls or 0)) > 0
        or max(0, int(loc_churn or 0)) > 0
        or max(0, int(tool_errors or 0)) > 0
        or max(0, int(command_nonzero or 0)) > 0
        or max(0, int(policy_blocks or 0)) > 0
        or max(0, int(tool_failures or 0)) > 0
        or (isinstance(limits, dict) and bool(limits))
    )
    if not has_delta:
        sc_ro = _b.scope_get(conn, scope_id)
        if sc_ro is None:
            return {"ok": False, "status": "ok", "error": f"no such scope {scope_id!r}"}
        bud = _b._parse_meta(sc_ro.get("budget_json"))
        usage = bud.get("usage") if isinstance(bud.get("usage"), dict) else {}
        eff_lim = bud.get("limits") if isinstance(bud.get("limits"), dict) else {}
        status, warned, exceeded = _eval(usage, eff_lim)
        return {"ok": True, "scope_id": scope_id, "status": status, "usage": usage, "limits": eff_lim, "warned": warned, "exceeded": exceeded}

    def _op() -> dict[str, Any]:
        sc = _b.scope_get(conn, scope_id)
        if sc is None:
            return {"ok": False, "status": "ok", "error": f"no such scope {scope_id!r}"}
        bud = _b._parse_meta(sc.get("budget_json"))
        usage = bud.get("usage") if isinstance(bud.get("usage"), dict) else {}
        eff_lim = bud.get("limits") if isinstance(bud.get("limits"), dict) else {}
        if isinstance(limits, dict):
            for k, v in limits.items():
                if v is not None:
                    eff_lim[str(k)] = float(v)
        d_cost = max(0.0, float(cost_usd or 0.0))
        d_unc = max(0, int(uncached_tokens or 0))
        d_cr = max(0, int(cache_read_tokens or 0))
        d_cw = max(0, int(cache_write_tokens or 0))
        d_rs = max(0, int(reasoning_tokens or 0))
        d_tot = max(0, int(total_tokens or 0)) or (d_unc + d_cr)
        d_wall = max(0.0, float(wall_seconds or 0.0))
        d_comp = max(0.0, float(compute_seconds or 0.0))
        d_files = max(0, int(files_changed or 0))
        d_writes = max(0, int(write_calls or 0))
        d_cnz = max(0, int(command_nonzero or 0))
        d_pblk = max(0, int(policy_blocks or 0))
        d_tfail = max(0, int(tool_failures or 0))
        d_err = max(0, int(tool_errors or 0))
        if d_err == 0 and (d_cnz or d_pblk or d_tfail):
            d_err = d_cnz + d_pblk + d_tfail

        prev_cost = float(usage.get("cost_usd") or 0.0)
        new_cost = prev_cost + d_cost
        usage["cost_usd"] = new_cost
        usage["uncached_tokens"] = int(usage.get("uncached_tokens") or 0) + d_unc
        usage["cache_read_tokens"] = int(usage.get("cache_read_tokens") or 0) + d_cr
        usage["cache_write_tokens"] = int(usage.get("cache_write_tokens") or 0) + d_cw
        usage["reasoning_tokens"] = int(usage.get("reasoning_tokens") or 0) + d_rs
        usage["tokens"] = int(usage.get("tokens") or 0) + d_tot
        if new_cost > 0.0:
            inc_cs = _merge_cost_status_local(cost_status) if d_cost > 0.0 else "unknown"
            if d_cost > 0.0 and inc_cs == "unknown":
                inc_cs = "priced"
            prev_cs = _merge_cost_status_local(usage.get("cost_status")) if prev_cost > 0.0 else "unknown"
            merged_cs = _merge_cost_status_local(prev_cs, inc_cs)
            usage["cost_status"] = merged_cs if merged_cs in ("priced", "estimated") else "priced"
        else:
            usage["cost_status"] = "unknown"

        # wall_seconds is strictly elapsed wall-clock time; summed worker durations live in compute_seconds.
        usage["compute_seconds"] = float(usage.get("compute_seconds") or 0.0) + d_comp
        if d_wall > 0.0:
            usage["wall_seconds"] = float(usage.get("wall_seconds") or 0.0) + d_wall
        else:
            try:
                created_ts = float(sc.get("created_ts") or 0.0)
            except (TypeError, ValueError):
                created_ts = 0.0
            try:
                end_ts = float(sc.get("closed_ts") or _b._now())
            except (TypeError, ValueError):
                end_ts = float(_b._now())
            if created_ts > 0.0 and end_ts >= created_ts:
                usage["wall_seconds"] = max(float(usage.get("wall_seconds") or 0.0), end_ts - created_ts)
            else:
                usage["wall_seconds"] = float(usage.get("wall_seconds") or 0.0)

        if norm_paths:
            seen_list = list(usage.get("files_changed_paths") or [])
            seen_set = set(str(x) for x in seen_list if x)
            for np in norm_paths:
                if np not in seen_set:
                    seen_set.add(np)
                    if len(seen_list) < 512:
                        seen_list.append(np)
            usage["files_changed_paths"] = seen_list
            usage["files_changed"] = max(int(usage.get("files_changed") or 0), len(seen_set))
        elif d_files > 0:
            usage["files_changed"] = int(usage.get("files_changed") or 0) + d_files
        else:
            usage["files_changed"] = int(usage.get("files_changed") or 0)
        usage["write_calls"] = int(usage.get("write_calls") or 0) + (d_writes or (d_files if not norm_paths else 0))
        usage["loc_churn"] = int(usage.get("loc_churn") or 0) + max(0, int(loc_churn or 0))
        usage["tool_errors"] = int(usage.get("tool_errors") or 0) + d_err
        usage["command_nonzero"] = int(usage.get("command_nonzero") or 0) + d_cnz
        usage["policy_blocks"] = int(usage.get("policy_blocks") or 0) + d_pblk
        usage["tool_failures"] = int(usage.get("tool_failures") or 0) + d_tfail

        status, warned, exceeded = _eval(usage, eff_lim)
        new_bud = dict(bud)
        new_bud.update({"usage": usage, "limits": eff_lim, "status": status, "updated_ts": _b._now()})
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(new_bud, ensure_ascii=False), scope_id))
        return {"ok": True, "scope_id": scope_id, "status": status, "usage": usage, "limits": eff_lim, "warned": warned, "exceeded": exceeded}

    return _b._run_immediate(conn, _op)


_BUDGET_LIMIT_ALIASES: dict[str, str] = {
    "max_errors": "max_tool_errors",
    "max_tokens": "max_tokens",
    "max_uncached_tokens": "max_uncached_tokens",
    "max_cost_usd": "max_cost_usd",
    "max_wall_seconds": "max_wall_seconds",
    "max_files_changed": "max_files_changed",
    "max_loc_churn": "max_loc_churn",
    "max_tool_errors": "max_tool_errors",
    "max_wakes_per_member": "max_wakes_per_member",
    "max_step_turns": "max_step_turns",
    "max_attempts": "max_attempts",
}
_BUDGET_DIM_PAIRS: tuple[tuple[str, str], ...] = (
    ("cost_usd", "max_cost_usd"),
    ("uncached_tokens", "max_uncached_tokens"),
    ("uncached_tokens", "max_tokens"),
    ("wall_seconds", "max_wall_seconds"),
    ("files_changed", "max_files_changed"),
    ("loc_churn", "max_loc_churn"),
    ("tool_errors", "max_tool_errors"),
)
_BUDGET_NUMERIC_CLEAR_KEYS: tuple[str, ...] = (
    "max_tokens",
    "max_uncached_tokens",
    "max_cost_usd",
    "max_wall_seconds",
    "max_files_changed",
    "max_loc_churn",
    "max_tool_errors",
)


def _num_float(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    try:
        f = float(val)
        return 0.0 if (math.isnan(f) or math.isinf(f) or f < 0.0) else f
    except (TypeError, ValueError):
        return 0.0


def build_budget_summary(
    scope_row_or_conn: Any,
    scope_id: str | None = None,
    *,
    runtime_cfg: Mapping[str, Any] | None = None,
    token_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Canonical ``budget_summary`` contract shared by hive_scope, /state, /telemetry & Desktop UI.

    Accepts either ``build_budget_summary(scope_row, runtime_cfg=..., token_summary=...)``
    or ``build_budget_summary(conn, scope_id, runtime_cfg=..., token_summary=...)``.
    When ``token_summary`` reports real tokens (> 0), it is authoritative for display token totals
    and splits (zero ``max()`` blending against stale async ``budget_json``).
    """
    if isinstance(scope_row_or_conn, Mapping) or scope_row_or_conn is None:
        sc = scope_row_or_conn if isinstance(scope_row_or_conn, Mapping) else {}
    elif scope_id:
        fetched = _b.scope_get(scope_row_or_conn, str(scope_id))
        sc = fetched if isinstance(fetched, Mapping) else {}
    else:
        sc = {}
    rc = runtime_cfg if isinstance(runtime_cfg, Mapping) else {}
    ts_in = token_summary if isinstance(token_summary, Mapping) else {}
    bud = _b._parse_meta(sc.get("budget_json")) if sc else {}
    raw_lim = bud.get("limits") if isinstance(bud.get("limits"), Mapping) else {}
    raw_use = bud.get("usage") if isinstance(bud.get("usage"), Mapping) else {}
    env_meta = bud.get("launch_envelope") if isinstance(bud.get("launch_envelope"), Mapping) else {}

    eff_cost_lim = _num_float(raw_lim.get("max_cost_usd") or raw_lim.get("cost_usd"))
    eff_tok_lim = int(_num_float(raw_lim.get("max_tokens")))
    eff_unc_lim = int(_num_float(raw_lim.get("max_uncached_tokens") or raw_lim.get("uncached_tokens")))
    eff_wall_lim = _num_float(raw_lim.get("max_wall_seconds") or raw_lim.get("wall_seconds"))
    eff_files_lim = int(_num_float(raw_lim.get("max_files_changed") or raw_lim.get("files_changed")))
    eff_loc_lim = int(_num_float(raw_lim.get("max_loc_churn") or raw_lim.get("loc_churn")))
    eff_err_lim = int(_num_float(raw_lim.get("max_tool_errors") or raw_lim.get("tool_errors")))

    cfg_applied = False
    if eff_cost_lim <= 0.0 and _num_float(rc.get("max_cost_usd_default")) > 0.0:
        eff_cost_lim = _num_float(rc.get("max_cost_usd_default"))
        cfg_applied = True
    if eff_tok_lim <= 0 and int(_num_float(rc.get("max_scope_tokens_default"))) > 0:
        eff_tok_lim = int(_num_float(rc.get("max_scope_tokens_default")))
        cfg_applied = True
    if eff_unc_lim <= 0 and int(_num_float(rc.get("scope_max_uncached_tokens_default"))) > 0:
        eff_unc_lim = int(_num_float(rc.get("scope_max_uncached_tokens_default")))
        cfg_applied = True

    limits_out = {
        "max_tokens": eff_tok_lim,
        "max_uncached_tokens": eff_unc_lim,
        "max_cost_usd": round(eff_cost_lim, 6),
        "max_wall_seconds": round(eff_wall_lim, 3),
        "max_files_changed": eff_files_lim,
        "max_loc_churn": eff_loc_lim,
        "max_tool_errors": eff_err_lim,
    }
    ts_in_tok = int(_num_float(ts_in.get("input_tokens")))
    ts_out_tok = int(_num_float(ts_in.get("output_tokens")))
    ts_cr_tok = int(_num_float(ts_in.get("cache_read_tokens")))
    ts_cw_tok = int(_num_float(ts_in.get("cache_write_tokens")))
    ts_rs_tok = int(_num_float(ts_in.get("reasoning_tokens")))
    ts_total = ts_in_tok + ts_out_tok + ts_cr_tok + ts_cw_tok
    if ts_total > 0:
        uncached_used = ts_in_tok + ts_out_tok
        cache_read_used = ts_cr_tok
        cache_write_used = ts_cw_tok
        reasoning_used = ts_rs_tok
        total_tokens_used = ts_total
    else:
        uncached_used = int(_num_float(raw_use.get("uncached_tokens")))
        cache_read_used = int(_num_float(raw_use.get("cache_read_tokens")))
        cache_write_used = int(_num_float(raw_use.get("cache_write_tokens")))
        reasoning_used = int(_num_float(raw_use.get("reasoning_tokens")))
        total_tokens_used = int(_num_float(raw_use.get("tokens"))) or (uncached_used + cache_read_used + cache_write_used)
    ts_cost = _num_float(ts_in.get("estimated_cost_usd") or ts_in.get("cost_usd") or ts_in.get("estimated_api_equiv_usd"))
    cost_used = round(ts_cost if ts_cost > 0 else _num_float(raw_use.get("cost_usd")), 6)
    if cost_used <= 0.0:
        cost_status = "unknown"
    else:
        merged_cs = _merge_cost_status_local(
            ts_in.get("cost_status") if ts_in else "",
            raw_use.get("cost_status"),
        )
        cost_status = merged_cs if merged_cs in ("priced", "estimated") else "priced"
    usage_out = {
        "tokens": total_tokens_used,
        "uncached_tokens": uncached_used,
        "cache_read_tokens": cache_read_used,
        "cache_write_tokens": cache_write_used,
        "reasoning_tokens": reasoning_used,
        "cost_usd": cost_used,
        "cost_status": cost_status,
        "wall_seconds": round(_num_float(raw_use.get("wall_seconds")), 3),
        "compute_seconds": round(_num_float(raw_use.get("compute_seconds")), 3),
        "files_changed": int(_num_float(raw_use.get("files_changed"))),
        "write_calls": int(_num_float(raw_use.get("write_calls"))),
        "loc_churn": int(_num_float(raw_use.get("loc_churn"))),
        "tool_errors": int(_num_float(raw_use.get("tool_errors"))),
        "command_nonzero": int(_num_float(raw_use.get("command_nonzero"))),
        "policy_blocks": int(_num_float(raw_use.get("policy_blocks"))),
        "tool_failures": int(_num_float(raw_use.get("tool_failures"))),
    }

    has_any_limit = any(float(v or 0) > 0 for v in limits_out.values())
    if not has_any_limit:
        unlimited = True
        pct_used: float | None = None
        binding_dim = ""
        phase = "unlimited"
        status = "ok"
        source = "none"
    else:
        unlimited = False
        best_ratio = 0.0
        binding_dim = ""
        for ukey, lkey in _BUDGET_DIM_PAIRS:
            lim_v = float(limits_out.get(lkey) or 0)
            if lim_v <= 0:
                continue
            cur_v = float(usage_out.get(ukey) or 0)
            r = cur_v / lim_v
            if r >= best_ratio or not binding_dim:
                best_ratio = r
                binding_dim = lkey
        pct_used = round(best_ratio * 100.0, 2)
        if best_ratio >= 1.0:
            phase, status = "exhausted", "freeze_100"
        elif best_ratio >= 0.85:
            phase, status = "wrapup", "reserve_locked"
        elif best_ratio >= 0.80:
            phase, status = "downshift", "warn_80"
        elif best_ratio >= 0.75:
            phase, status = "downshift", "ok"
        else:
            phase, status = "ok", "ok"
        if str(bud.get("limit_source") or "").strip():
            source = str(bud.get("limit_source")).strip()
        elif env_meta and env_meta.get("enforced", True) and not raw_lim.get("_explicit"):
            source = "launch_envelope"
        elif cfg_applied and not any(float(raw_lim.get(k) or 0) > 0 for k in _BUDGET_NUMERIC_CLEAR_KEYS):
            source = "config"
        else:
            source = "explicit"

    explicit_status = str(bud.get("status") or "").strip()
    if explicit_status == "ok" and bool(bud.get("frozen") is False) and not unlimited and status == "freeze_100":
        frozen = False
    else:
        frozen = bool(status == "freeze_100")
    freeze_reason = str(bud.get("freeze_reason") or "")
    if frozen and not freeze_reason and binding_dim:
        freeze_reason = f"{binding_dim} limit reached ({pct_used}%)"
    freeze_action = str(
        raw_lim.get("freeze_action")
        or bud.get("freeze_action")
        or rc.get("budget_freeze_action")
        or "pause_workers"
    ).strip().lower()
    if freeze_action not in ("warn", "pause_workers", "pause_all"):
        freeze_action = "pause_workers"

    return {
        "unlimited": unlimited,
        "status": status,
        "phase": phase,
        "frozen": frozen,
        "budget_frozen": frozen,
        "freeze_reason": freeze_reason if frozen else "",
        "reserve_locked": bool(status == "reserve_locked" or phase == "wrapup"),
        "limits": limits_out,
        "usage": usage_out,
        "pct_used": pct_used,
        "binding_dim": binding_dim,
        "binding_limit": binding_dim,
        "cost_status": cost_status,
        "source": source,
        "freeze_action": freeze_action,
    }


def budget_update_scope_limits(
    conn: sqlite3.Connection,
    scope_id: str,
    patch: Mapping[str, Any] | None = None,
    *,
    clear_all: bool = False,
    raise_multiplier: float | None = None,
    unfreeze: bool = True,
) -> dict[str, Any]:
    """Atomically update, multiply, or clear a scope's budget limits and optionally unfreeze."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {"ok": False, "error": "scope_id is required"}

    def _op() -> dict[str, Any]:
        sc = _b.scope_get(conn, sid)
        if sc is None:
            return {"ok": False, "error": f"no such scope {sid!r}", "error_code": "scope_not_found"}
        bud = _b._parse_meta(sc.get("budget_json"))
        usage = dict(bud.get("usage")) if isinstance(bud.get("usage"), Mapping) else {}
        limits = dict(bud.get("limits")) if isinstance(bud.get("limits"), Mapping) else {}
        env_meta = dict(bud.get("launch_envelope")) if isinstance(bud.get("launch_envelope"), Mapping) else None

        if clear_all:
            for k in _BUDGET_NUMERIC_CLEAR_KEYS:
                limits[k] = 0
            limits["_explicit"] = True
            bud["limit_source"] = "explicit"
            if env_meta is not None:
                env_meta["enforced"] = False
                bud["launch_envelope"] = env_meta

        if raise_multiplier is not None:
            mult = _num_float(raise_multiplier)
            if mult > 0.0:
                for ukey, lkey in _BUDGET_DIM_PAIRS:
                    cur_lim = _num_float(limits.get(lkey))
                    if cur_lim <= 0.0:
                        continue
                    cur_use = _num_float(usage.get(ukey))
                    base = max(cur_lim, cur_use) if cur_use >= cur_lim else cur_lim
                    new_val = base * mult
                    if lkey in ("max_cost_usd", "max_wall_seconds"):
                        limits[lkey] = round(new_val, 6)
                    else:
                        limits[lkey] = int(math.ceil(new_val))
                limits["_explicit"] = True
                bud["limit_source"] = "explicit"

        if isinstance(patch, Mapping):
            for raw_k, raw_v in patch.items():
                if raw_v is None:
                    continue
                k_low = str(raw_k).strip().lower()
                if k_low == "freeze_action":
                    fa = str(raw_v).strip().lower()
                    if fa in ("warn", "pause_workers", "pause_all"):
                        limits["freeze_action"] = fa
                        bud["freeze_action"] = fa
                    continue
                canon_k = _BUDGET_LIMIT_ALIASES.get(k_low)
                if not canon_k:
                    continue
                val = _num_float(raw_v)
                limits[canon_k] = round(val, 6) if canon_k in ("max_cost_usd", "max_wall_seconds") else int(val)
                limits["_explicit"] = True
                bud["limit_source"] = "explicit"
                if env_meta is not None:
                    env_meta["enforced"] = False
                    bud["launch_envelope"] = env_meta

        bud["limits"] = limits
        bud["usage"] = usage
        if unfreeze:
            bud["status"] = "ok"
            bud["frozen"] = False
            bud["freeze_reason"] = ""
            bud["reserve_locked"] = False
        bud["updated_ts"] = _b._now()

        conn.execute(
            "UPDATE scopes SET budget_json=? WHERE scope_id=?",
            (json.dumps(bud, ensure_ascii=False), sid),
        )
        updated = _b.scope_get(conn, sid)
        summary = build_budget_summary(updated)
        _publish_camp_event("budget.updated", str((updated or {}).get("root_swarm_id") or sid), sid, {"status": str(bud.get("status") or "ok"), "frozen": bool(bud.get("frozen"))})
        return {
            "ok": True,
            "scope_id": sid,
            "limits": summary["limits"],
            "usage": summary["usage"],
            "status": summary["status"],
            "unfrozen": bool(unfreeze),
            "budget_summary": summary,
        }

    return _b._run_immediate(conn, _op)

def event_append(
    conn: sqlite3.Connection,
    scope_id: str,
    event_type: str,
    *,
    epoch_num: int = 0,
    actor: str = "",
    payload: Any = None,
    ts: float | None = None,
) -> int:
    """Append an immutable event row to the events ledger and return its monotonic seq."""
    if not event_type:
        raise ValueError("event_type is required")
    eff_ts = float(ts) if ts is not None else _b._now()
    p_json = _b._to_json(payload if payload is not None else {}, "{}")
    return int(_b._run_immediate(conn, lambda: int(
        conn.execute(
            "INSERT INTO events(ts, scope_id, epoch_num, event_type, actor, payload_json) VALUES(?, ?, ?, ?, ?, ?)",
            (eff_ts, str(scope_id or ""), int(epoch_num or 0), str(event_type)[:128], str(actor or "")[:128], p_json),
        ).lastrowid or 0
    )))

def events_since(
    conn: sqlite3.Connection,
    scope_id: str = "",
    since_seq: int = 0,
    *,
    event_type: str = "",
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Read immutable events monotonically after since_seq."""
    sql = "SELECT * FROM events WHERE seq>?"
    params: list[Any] = [max(0, int(since_seq or 0))]
    if scope_id:
        sql += " AND scope_id=?"
        params.append(scope_id)
    if event_type:
        sql += " AND event_type=?"
        params.append(event_type)
    sql += " ORDER BY seq ASC LIMIT ?"
    params.append(max(1, min(int(limit or 200), 1000)))
    out: list[dict[str, Any]] = []
    for r in conn.execute(sql, params).fetchall():
        d = dict(r)
        d["payload"] = _b._parse_meta(d.get("payload_json"))
        out.append(d)
    return out

"""Swarm bus submodule: messaging."""
from __future__ import annotations

import json, os, sqlite3
from typing import Any

from ._ref import bus_ref as _b
from .pool import DEFAULT_CHANNEL, PREVIEW_BODY_CHARS

def _roster_names(conn: sqlite3.Connection, scope_id: str) -> dict[str, str]:
    names = {str(r["role_name"] or "").strip().lower(): str(r["child_session"])
             for r in conn.execute("SELECT role_name, child_session FROM roster WHERE scope_id=? AND state!='retired'", (scope_id,))
             if (r["role_name"] or "").strip()}
    scope = _b.scope_get(conn, scope_id)
    if scope:
        if scope.get("owner_session"):
            if int(scope.get("depth") or 0) > 0:
                names.setdefault("coordinator", str(scope["owner_session"]))
                names.setdefault("lead", str(scope["owner_session"]))
            else:
                names.setdefault("primary", str(scope["owner_session"]))
                names.setdefault("owner", str(scope["owner_session"]))
        root = _b.scope_get(conn, str(scope["root_swarm_id"]))
        if root and root.get("owner_session"):
            names.setdefault("primary", str(root["owner_session"]))
            names.setdefault("owner", str(root["owner_session"]))
    return names

def _parse_mentions(text: str, names: dict[str, str]) -> tuple[list[str], bool, str]:
    """Extract (sessions, broadcast, channel) from @name, @group, @all, @#channel."""
    found, broadcast, channel, body = [], False, "", text or ""
    for i, ch in enumerate(body):
        if ch != "@" or (i and (body[i - 1].isalnum() or body[i - 1] in "_-")):
            continue
        rest = body[i + 1 :]
        token = "#" if rest.startswith("#") else ""
        for nxt in (rest[1:] if token else rest):
            if not (nxt.isalnum() or nxt in "_-"):
                break
            token += nxt
        token = token.lower()
        if token.startswith("#") and token[1:] and not channel:
            channel = token[1:]
        elif token == "all":
            broadcast = True
        elif token in names:
            found.append(names[token])
        elif token:
            found.extend(sid for n, sid in names.items() if n.startswith(token + "-") and n[len(token) + 1 :].isdigit())
    return list(dict.fromkeys(found)), broadcast, channel

parse_mentions = _parse_mentions

def _resolve_sender_name(
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str,
    *,
    scope: dict[str, Any] | None = None,
    member: dict[str, Any] | None = None,
) -> str:
    """Resolve human-readable sender label from roster or scope owner before [-8:] fallback."""
    sid = (session_id or "").strip()
    if not sid:
        return "system"
    m = member if member is not None else _b.member_row(conn, scope_id, sid)
    if m and (m.get("role_name") or "").strip():
        return str(m["role_name"]).strip()
    sc = scope if scope is not None else _b.scope_get(conn, scope_id)
    if sc:
        if sid == str(sc.get("owner_session") or ""):
            return "coordinator" if int(sc.get("depth") or 0) > 0 else "primary"
        root_id = str(sc.get("root_swarm_id") or "")
        if root_id and root_id != scope_id:
            root = _b.scope_get(conn, root_id)
            if root and sid == str(root.get("owner_session") or ""):
                return "primary"
        if sc.get("parent_scope_id"):
            parent = _b.scope_get(conn, str(sc["parent_scope_id"]))
            if parent and sid == str(parent.get("owner_session") or ""):
                return "coordinator" if int(parent.get("depth") or 0) > 0 else "primary"
        if root_id:
            tm = _b.roster_find_in_tree(conn, root_id, sid)
            if tm and (tm.get("role_name") or "").strip():
                return str(tm["role_name"]).strip()
    return sid[-8:]

class MsgRef(int):
    """int subclass holding internal message id while exposing per-root board_seq and dict access."""
    board_seq: int

    def __new__(cls, msg_id: int, board_seq: int = 0) -> "MsgRef":
        obj = super().__new__(cls, int(msg_id))
        obj.board_seq = int(board_seq or msg_id)
        return obj

    @property
    def id(self) -> int:
        return int(self)

    def __getitem__(self, key: str) -> int:
        if key == "id":
            return int(self)
        if key == "board_seq":
            return self.board_seq
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key == "id":
            return int(self)
        if key == "board_seq":
            return self.board_seq
        return default

    def __contains__(self, key: object) -> bool:
        return key in ("id", "board_seq")

def board_seq_for_msg(conn: sqlite3.Connection, msg_id: int) -> int:
    """Return per-root board_seq for an internal message id."""
    if int(msg_id or 0) <= 0:
        return 0
    row = conn.execute("SELECT board_seq FROM messages WHERE id=?", (int(msg_id),)).fetchone()
    return int(row["board_seq"] or msg_id) if row else 0

def board_head_seq(conn: sqlite3.Connection, scope_id: str) -> int:
    """Return highest per-root board_seq (1..N) across a swarm tree."""
    sc = _b.scope_get(conn, scope_id)
    root_id = str(sc.get("root_swarm_id") or scope_id) if sc else scope_id
    row = conn.execute(
        "SELECT COALESCE(MAX(CASE WHEN m.board_seq>0 THEN m.board_seq ELSE m.id END), 0) AS n"
        " FROM messages m LEFT JOIN scopes s ON m.scope_id=s.scope_id"
        " WHERE COALESCE(NULLIF(s.root_swarm_id, ''), m.scope_id)=?",
        (root_id,),
    ).fetchone()
    return int(row["n"]) if row else 0

def _normalize_attachments(raw: Any) -> list[dict[str, Any]]:
    if not raw or not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        desc: dict[str, Any] = {}
        for k in ("artifact_id", "sha256", "kind", "name", "mime", "bytes", "path", "uri", "caption"):
            if k in item and item[k] not in (None, ""):
                desc[k] = int(item[k]) if k in ("artifact_id", "bytes") else str(item[k])
        if desc:
            out.append(desc)
    return out

def _next_board_seq(conn: sqlite3.Connection, root_id: str) -> int:
    """O(1) monotonic board_seq allocator backed by scope_counters (seeds once from legacy messages if absent)."""
    now = _b._now()
    if _b._SQLITE_HAS_RETURNING:
        row = conn.execute(
            "UPDATE scope_counters SET next_board_seq = next_board_seq + 1, updated_ts = ?"
            " WHERE root_swarm_id = ? RETURNING next_board_seq",
            (now, root_id),
        ).fetchone()
        if row is not None:
            return int(row[0])
    else:
        cur = conn.execute(
            "UPDATE scope_counters SET next_board_seq = next_board_seq + 1, updated_ts = ? WHERE root_swarm_id = ?",
            (now, root_id),
        )
        if int(cur.rowcount or 0) == 1:
            row = conn.execute("SELECT next_board_seq FROM scope_counters WHERE root_swarm_id = ?", (root_id,)).fetchone()
            if row is not None:
                return int(row[0])
    # First-time seed from legacy messages for this root_swarm_id
    legacy_row = conn.execute(
        "SELECT COALESCE(MAX(m.board_seq), 0) AS n FROM messages m LEFT JOIN scopes s ON m.scope_id=s.scope_id"
        " WHERE COALESCE(NULLIF(s.root_swarm_id, ''), m.scope_id)=?",
        (root_id,),
    ).fetchone()
    seed_val = int(legacy_row["n"] if legacy_row else 0) + 1
    conn.execute(
        "INSERT INTO scope_counters(root_swarm_id, next_board_seq, claims_version, updated_ts) VALUES(?, ?, 0, ?)"
        " ON CONFLICT(root_swarm_id) DO UPDATE SET next_board_seq = MAX(scope_counters.next_board_seq, excluded.next_board_seq - 1) + 1, updated_ts = excluded.updated_ts",
        (root_id, seed_val, now),
    )
    row = conn.execute("SELECT next_board_seq FROM scope_counters WHERE root_swarm_id = ?", (root_id,)).fetchone()
    return int(row[0]) if row is not None else seed_val


def post_msg(conn: sqlite3.Connection, scope_id: str, sender_session: str, sender_name: str, kind: str, body: str,
             *, to_session: str | None = None, channel: str = DEFAULT_CHANNEL, verdict_of_step: int = 0,
             verdict_of_attempt: int = 0, audience: str = "", parse_mentions: bool = True,
             attachments: list[dict[str, Any]] | None = None, reply_to: int = 0, thread_id: str = "",
             urgency: str = "normal", pin: bool = False, wake_target: bool = True) -> MsgRef:
    if kind not in _b.MESSAGE_KINDS:
        raise ValueError(f"kind must be one of {', '.join(_b.MESSAGE_KINDS)}")
    att_list = _normalize_attachments(attachments)
    raw_body = (body or "").strip()
    if not raw_body and not att_list:
        raise ValueError("body is required when no attachments are provided")
    if not raw_body and att_list:
        names = ", ".join(str(a.get("name") or a.get("kind") or "attachment") for a in att_list[:4])
        raw_body = f"Attached {len(att_list)} item(s): {names}"
    aud = (audience or "").strip().lower()
    if aud not in _b.AUDIENCES:
        raise ValueError(f"invalid audience {audience!r}")
    urg = (urgency or "normal").strip().lower()
    if urg not in _b.URGENCIES:
        raise ValueError(f"invalid urgency {urgency!r}")
    reply_id = max(0, int(reply_to or 0))
    req_thread = (thread_id or "").strip()[:128]
    pinned_int = 1 if pin else 0
    wake_exempt_int = 0 if wake_target else 1
    # B-04: Hoist >MAX_BODY CAS spill OUTSIDE BEGIN IMMEDIATE and resolve root_owner so blobs land in owner partition.
    pre_stored_body = raw_body
    pre_spill_desc: dict[str, Any] | None = None
    if len(raw_body) > _b.MAX_BODY:
        pre_scope = _b.scope_get(conn, scope_id)
        if pre_scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        pre_root_id = str(pre_scope.get("root_swarm_id") or scope_id)
        pre_root_owner = _b._scope_root_owner(conn, scope_id)
        pre_spill_desc = _b.blob_store_bytes(
            raw_body.encode("utf-8", errors="replace"),
            pre_root_id,
            ext=".md",
            kind="report",
            name="message_full.md",
            mime="text/markdown",
            caption=f"Full message body ({len(raw_body)} chars)",
            db_path=_b._conn_db_path(conn),
            owner_session=pre_root_owner,
        )
        keep_n = max(64, _b.MAX_BODY - 180)
        pre_stored_body = raw_body[:keep_n].rstrip() + f"\n\n[Body truncated at {keep_n} chars; full {len(raw_body)} chars stored in CAS {pre_spill_desc['sha256'][:12]}]"

    def _op() -> tuple[MsgRef, str, str | None, list[dict[str, Any]]]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        root_id = str(scope.get("root_swarm_id") or scope_id)
        stored_body = pre_stored_body
        local_atts = [dict(a) for a in att_list]
        if pre_spill_desc is not None:
            local_atts.append(dict(pre_spill_desc))
        chan = _b.normalise_channel(channel)
        sm = _b.member_row(conn, scope_id, sender_session) if sender_session else None
        sender_ids = {x for x in (sender_session, str(sm["child_session"]) if sm else "") if x}
        if parse_mentions:
            named, _bcast, named_chan = _parse_mentions(stored_body, _roster_names(conn, scope_id))
            named = [x for x in named if x not in sender_ids]
        else:
            named, named_chan = [], ""
        if named_chan and chan == _b.DEFAULT_CHANNEL:
            chan = _b.normalise_channel(named_chan)
        target = to_session or (named[0] if named else None)
        if target:
            tm = _b.member_row(conn, scope_id, target)
            if tm is not None:
                if tm.get("state") == _b.STATE_RETIRED:
                    raise ValueError(f"addressee {target!r} is retired in scope {scope_id!r}")
                target = str(tm["child_session"])
            else:
                root = _b.scope_get(conn, str(scope["root_swarm_id"]))
                parent = _b.scope_get(conn, str(scope["parent_scope_id"])) if scope.get("parent_scope_id") else None
                owners = {x for x in (scope.get("owner_session"), root.get("owner_session") if root else None, parent.get("owner_session") if parent else None) if x}
                if target not in owners:
                    raise ValueError(f"addressee {target!r} is not a live member of scope {scope_id!r}")
        eff_thread = req_thread
        if reply_id > 0 and not eff_thread:
            prow = conn.execute(
                "SELECT id, board_seq, thread_id FROM messages WHERE scope_id=? AND (id=? OR board_seq=?) ORDER BY (id=?) DESC LIMIT 1",
                (scope_id, reply_id, reply_id, reply_id),
            ).fetchone()
            if prow is not None:
                eff_thread = str(prow["thread_id"] or "").strip()[:128] or f"thread-{int(prow['board_seq'] or prow['id'])}"
            else:
                eff_thread = f"thread-{reply_id}"
        now = _b._now()
        bseq = _next_board_seq(conn, root_id)
        msg_id = int(conn.execute(
            "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, to_session, channel, verdict_of_step, verdict_of_attempt, ts, audience, board_seq, attachments_json, reply_to, thread_id, urgency, pinned, wake_exempt)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, sender_session or "", (sender_name or "")[:128], kind, stored_body, target, chan,
             int(verdict_of_step or 0), int(verdict_of_attempt or 0), now, aud, bseq,
             json.dumps(local_atts, ensure_ascii=False), reply_id, eff_thread, urg, pinned_int, wake_exempt_int),
        ).lastrowid or 0)
        art_producer = sender_session or str(scope.get("owner_session") or "") or "system"
        atts_changed = False
        for idx, desc in enumerate(local_atts):
            if "artifact_id" not in desc and any(desc.get(k) for k in ("sha256", "path", "uri", "name")):
                akind = str(desc.get("kind") or "file").strip().lower()
                if akind not in _b.ARTIFACT_TYPES:
                    akind = "file"
                aname = str(desc.get("name") or f"attachment-{msg_id}-{idx}")[:128]
                art = _b.artifact_add(
                    conn,
                    scope_id,
                    art_producer,
                    aname,
                    type_value=akind,
                    body=str(desc.get("caption") or "")[:_b.MAX_ARTIFACT_BODY],
                    meta={"source": "message", "message_id": msg_id, "path": str(desc.get("path") or ""), "caption": str(desc.get("caption") or "")},
                    step_id=0,
                    attempt=1,
                    mime_type=str(desc.get("mime") or ""),
                    byte_size=int(desc.get("bytes") or 0),
                    sha256=str(desc.get("sha256") or ""),
                    uri=str(desc.get("uri") or ""),
                    message_id=msg_id,
                )
                desc["artifact_id"] = int(art["id"])
                if art.get("name"):
                    desc["name"] = str(art["name"])
                atts_changed = True
        if atts_changed:
            conn.execute("UPDATE messages SET attachments_json=? WHERE id=?", (json.dumps(local_atts, ensure_ascii=False), msg_id))
        if str(scope.get("state") or "open") != "open":
            conn.execute(
                "DELETE FROM messages WHERE scope_id=? AND NOT (kind='need_decision' AND resolved_ts IS NULL)"
                " AND id NOT IN (SELECT id FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT ?)",
                (scope_id, scope_id, _b.RETAIN_MESSAGES),
            )
        if sender_session:
            conn.execute("UPDATE roster SET last_seen_ts=? WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?))",
                         (now, scope_id, sender_session, sender_session))
        return MsgRef(msg_id, bseq), root_id, target, local_atts
    ref, root_id, target, final_atts = _b._run_immediate(conn, _op)
    _b._publish_scope_event(
        conn,
        "board.post",
        root_swarm_id=root_id,
        scope_id=scope_id,
        session_id=sender_session or "",
        payload={
            "scope_id": scope_id,
            "message_id": int(ref),
            "board_seq": ref.board_seq,
            "kind": kind,
            "sender_name": (sender_name or "")[:128],
            "to_session": target,
            "audience": aud,
            "urgency": urg,
            "pinned": bool(pinned_int),
            "wake_exempt": bool(wake_exempt_int),
            "reply_to": reply_id,
            "attachments": final_atts,
        },
    )
    return ref

def mark_steer_delivered(conn: sqlite3.Connection, scope_id: str, msg_ids: list[int]) -> int:
    if not msg_ids:
        return 0
    return int(_b._run_immediate(conn, lambda: int(conn.execute(
        f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND kind='steer' AND id IN ({','.join('?' * len(msg_ids))})",
        (_b._now(), scope_id, *[int(x) for x in msg_ids]),
    ).rowcount or 0)))

def unread_mentions_for(conn: sqlite3.Connection, scope_id: str, session_id: str, *, after_seq: int = 0, include_broadcast: bool = False) -> list[dict[str, Any]]:
    """Return unread direct/@mention messages for session_id (excludes @all unless include_broadcast=True)."""
    if not (scope_id and session_id):
        return []
    m = _b.member_row(conn, scope_id, session_id)
    canon = str(m["child_session"]) if m else session_id
    tip = str(m.get("tip_session_id") or "") if m else ""
    ids = tuple(dict.fromkeys(x for x in (canon, session_id, tip) if x))
    ph = ",".join("?" * len(ids))
    cur_row = conn.execute(f"SELECT COALESCE(MAX(last_read), 0) AS n FROM cursors WHERE scope_id=? AND child_session IN ({ph})", (scope_id, *ids)).fetchone()
    floor = max(int(after_seq or 0), int(cur_row["n"]) if cur_row else 0, int(m.get("last_wake_seq") or 0) if m else 0)
    rows = conn.execute(f"SELECT * FROM messages WHERE scope_id=? AND id>? AND COALESCE(wake_exempt, 0)=0 AND sender_session NOT IN ({ph}) ORDER BY id ASC",
                        (scope_id, floor, *ids)).fetchall()
    names = _roster_names(conn, scope_id)
    out: list[dict[str, Any]] = []
    for r in rows:
        to_s = str(r["to_session"] or "")
        if to_s:
            hit = to_s in ids
        else:
            targets, bcast, _ = parse_mentions(str(r["body"] or ""), names)
            hit = any(x in targets for x in ids) or (include_broadcast and bcast)
        if hit:
            d = dict(r)
            d["board_seq"] = int(d.get("board_seq") or 0) or int(d.get("id") or 0)
            out.append(d)
    return out

_UNREAD_FILTER = (
    "m.scope_id=? AND m.sender_session!=? AND (m.to_session IS NULL OR m.to_session='' OR m.to_session=?) "
    "AND ((m.kind='steer' AND m.steer_delivered_ts IS NULL) OR (m.kind!='steer' AND m.id > COALESCE(("
    "SELECT MAX(c.last_read) FROM cursors c WHERE c.scope_id=m.scope_id AND c.child_session=? AND (c.channel='*' OR c.channel=m.channel)), 0)))"
)

def head_seq(conn: sqlite3.Connection, scope_id: str) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) AS n FROM messages WHERE scope_id=?", (scope_id,)).fetchone()
    return int(row["n"]) if row else 0

def inbox_bounded(
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str,
    *,
    since_seq: int | None = None,
    before_seq: int | None = None,
    channel: str = DEFAULT_CHANNEL,
    limit: int = 40,
    advance: bool = True,
    preview_chars: int = PREVIEW_BODY_CHARS,
    max_chars: int = 0,
    compact: bool = False,
    thread_id: str | None = None,
    pinned_only: bool = False,
    min_urgency: str | None = None,
    kinds: list[str] | tuple[str, ...] | None = None,
    from_member: str | None = None,
) -> dict[str, Any]:
    """Bounded inbox read: defaults limit=40 (max 200), cursor/kinds/from_member/before_seq/max_chars/compact."""
    lim = max(1, min(int(limit or 40), 200))
    raw_ch = (channel or "").strip()
    chan = "" if raw_ch in ("", _b.CURSOR_ALL) else _b.normalise_channel(raw_ch)
    m = _b.member_row(conn, scope_id, session_id) if session_id else None
    canon = str(m["child_session"]) if m else session_id
    extra_clauses, extra_params = "", []
    if thread_id:
        extra_clauses += " AND m.thread_id=?"
        extra_params.append(str(thread_id).strip()[:128])
    if pinned_only:
        extra_clauses += " AND COALESCE(m.pinned, 0)=1"
    if min_urgency:
        min_rank = _b._URGENCY_RANK.get(str(min_urgency).strip().lower(), 1)
        allowed_u = [u for u, r in _b._URGENCY_RANK.items() if r >= min_rank]
        extra_clauses += f" AND COALESCE(NULLIF(lower(m.urgency), ''), 'normal') IN ({','.join('?' * len(allowed_u))})"
        extra_params.extend(allowed_u)
    if kinds:
        clean_kinds = [str(k or "").strip().lower() for k in kinds if str(k or "").strip()]
        if clean_kinds:
            extra_clauses += f" AND lower(m.kind) IN ({','.join('?' * len(clean_kinds))})"
            extra_params.extend(clean_kinds)
    if from_member:
        fm_raw = str(from_member).strip()
        fm_clean = fm_raw.lstrip("@").strip()
        fm_m = _b.member_row(conn, scope_id, fm_raw) or _b.resolve_member(conn, scope_id, fm_clean)
        fm_ids = tuple(dict.fromkeys(x for x in (
            fm_raw, fm_clean,
            str(fm_m.get("child_session") or "") if fm_m else "",
            str(fm_m.get("tip_session_id") or "") if fm_m else "",
            str(fm_m.get("role_name") or "") if fm_m else "",
        ) if x))
        if fm_ids:
            ph_fm = ",".join("?" * len(fm_ids))
            extra_clauses += f" AND (m.sender_session IN ({ph_fm}) OR lower(m.sender_name)=lower(?))"
            extra_params.extend([*fm_ids, fm_clean])
    if before_seq is not None and int(before_seq) > 0:
        extra_clauses += " AND COALESCE(NULLIF(m.board_seq, 0), m.id) < ?"
        extra_params.append(int(before_seq))
    if since_seq is not None:
        seq_floor = max(0, int(since_seq))
        sql = (
            "SELECT * FROM messages m WHERE m.scope_id=? AND m.sender_session!=?"
            " AND (m.to_session IS NULL OR m.to_session='' OR m.to_session=?)"
            " AND COALESCE(NULLIF(m.board_seq, 0), m.id) > ?"
            + (" AND m.channel=?" if chan else "")
            + extra_clauses
        )
        params: list[Any] = [scope_id, canon, canon, seq_floor] + ([chan] if chan else []) + extra_params
        order_by = " ORDER BY COALESCE(NULLIF(m.board_seq, 0), m.id) ASC, m.id ASC LIMIT ?"
    else:
        sql = "SELECT * FROM messages m WHERE " + _UNREAD_FILTER + (" AND m.channel=?" if chan else "") + extra_clauses
        params = [scope_id, canon, canon, canon] + ([chan] if chan else []) + extra_params
        order_by = " ORDER BY m.id ASC LIMIT ?"
    rows = conn.execute(sql + order_by, (*params, lim + 1)).fetchall()
    has_more, msgs, steer_ids, max_non_steer = len(rows) > lim, [], [], 0
    truncated_ids: list[int] = []
    budget_chars = max(0, int(max_chars or 0))
    used_chars = 0
    for r in rows[:lim]:
        d = dict(r)
        msg_id_int = int(d.get("id") or 0)
        bseq = int(d.get("board_seq") or 0) or msg_id_int
        d["board_seq"] = bseq
        raw_body = str(d.get("body") or "")
        compact_ws = " ".join(raw_body.split())
        d["truncated"] = len(compact_ws) > preview_chars
        d["preview"] = (compact_ws[: max(1, preview_chars - 3)].rstrip() + "...") if d["truncated"] else compact_ws
        try:
            atts = json.loads(d.get("attachments_json") or "[]")
            d["attachments"] = atts if isinstance(atts, list) else []
        except Exception:
            d["attachments"] = []
        art_ptr = 0
        cas_ptr = ""
        for att in d["attachments"]:
            if isinstance(att, dict):
                if not art_ptr and att.get("artifact_id"):
                    try:
                        art_ptr = int(att["artifact_id"])
                    except Exception:
                        pass
                if not cas_ptr and (att.get("cas_sha256") or att.get("sha256")):
                    cas_ptr = str(att.get("cas_sha256") or att.get("sha256") or "")
        d["pointer"] = {"seq": bseq, "id": msg_id_int, "artifact_id": art_ptr, "cas": cas_ptr}
        d["reply_to"] = int(d.get("reply_to") or 0)
        d["thread_id"] = str(d.get("thread_id") or "")
        d["urgency"] = str(d.get("urgency") or "normal")
        d["pinned"] = bool(int(d.get("pinned") or 0))
        if compact:
            d["body"] = ""
            d["body_omitted"] = True
            d["truncated"] = True
            truncated_ids.append(msg_id_int)
        elif budget_chars > 0:
            rem = budget_chars - used_chars
            if rem <= 0:
                d["body"] = ""
                d["body_omitted"] = True
                d["truncated"] = True
                truncated_ids.append(msg_id_int)
            elif len(raw_body) > rem:
                d["body"] = raw_body[: max(0, rem - 3)].rstrip() + ("..." if rem > 3 else "")
                d["body_omitted"] = True
                d["truncated"] = True
                truncated_ids.append(msg_id_int)
                used_chars = budget_chars
            else:
                d["body_omitted"] = False
                used_chars += len(raw_body)
        else:
            d["body_omitted"] = False
        msgs.append(d)
        if d["kind"] == "steer":
            steer_ids.append(msg_id_int)
        else:
            max_non_steer = max(max_non_steer, msg_id_int)
    if advance and msgs:
        def _ack() -> None:
            if max_non_steer:
                conn.execute("INSERT INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, ?, ?) ON CONFLICT(scope_id, child_session, channel) DO UPDATE SET last_read=MAX(cursors.last_read, excluded.last_read)",
                             (scope_id, canon, chan or _b.CURSOR_ALL, max_non_steer))
            if steer_ids:
                conn.execute(f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND id IN ({','.join('?' * len(steer_ids))})",
                             (_b._now(), scope_id, *steer_ids))
        _b._run_immediate(conn, _ack)
    b_head = board_head_seq(conn, scope_id)
    next_since = int(msgs[-1]["board_seq"]) if msgs else (max(0, int(since_seq)) if since_seq is not None else b_head)
    return {
        "messages": msgs,
        "count": len(msgs),
        "has_more": has_more,
        "channel": chan or _b.CURSOR_ALL,
        "head_seq": head_seq(conn, scope_id),
        "board_head_seq": b_head,
        "next_since_seq": next_since,
        "truncated_ids": truncated_ids,
    }

def _resolve_non_human_escalations_tx(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    step_id: int = 0,
    target_sessions: tuple[str, ...] = (),
    msg_id: int = 0,
    by_session: str = "resolved",
    now: float = 0.0,
    unwait: bool = True,
    only_seen_or_escalations: bool = False,
    seen_floor: int = 0,
) -> int:
    """Atomically resolve open non-human need_decision rows AND matching step escalations inside an active transaction."""
    ts = now or _b._now()
    res_by = (by_session or "resolved")[:120]
    ids = tuple(dict.fromkeys(str(x).strip() for x in (target_sessions or ()) if str(x or "").strip()))
    resolved = 0
    step_rows = conn.execute("SELECT step_id, status, child_session, escalation_json FROM steps WHERE scope_id=? AND escalation_json IS NOT NULL", (scope_id,)).fetchall()
    linked_mids: list[int] = []
    for st in step_rows:
        esc = _b._parse_meta(st["escalation_json"])
        if esc.get("state") == "open" and str(esc.get("audience") or "").lower() != "human":
            smid = int(esc.get("msg_id") or 0)
            if smid > 0:
                linked_mids.append(smid)
    if int(msg_id or 0) > 0:
        resolved += int(conn.execute(
            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
            " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'",
            (ts, res_by, scope_id, int(msg_id)),
        ).rowcount or 0)
    elif ids:
        ph = ",".join("?" * len(ids))
        sql = (
            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
            f" WHERE scope_id=? AND kind='need_decision' AND sender_session IN ({ph}) AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'"
        )
        args: list[Any] = [ts, res_by, scope_id, *ids]
        if only_seen_or_escalations:
            preds = [
                "lower(COALESCE(audience, '')) IN ('coordinator', 'lead', 'primary')",
                "body LIKE '[Escalation%'",
                "body LIKE '[Wake Breaker]%'",
            ]
            if linked_mids:
                preds.append(f"id IN ({','.join('?' * len(linked_mids))})")
                args.extend(linked_mids)
            if int(seen_floor or 0) > 0:
                preds.append("id <= ?")
                args.append(int(seen_floor))
            sql += " AND (" + " OR ".join(preds) + ")"
        resolved += int(conn.execute(sql, tuple(args)).rowcount or 0)
    for st in step_rows:
        esc = _b._parse_meta(st["escalation_json"])
        if esc.get("state") != "open" or str(esc.get("audience") or "").lower() == "human":
            continue
        match = (
            (int(step_id or 0) > 0 and int(st["step_id"]) == int(step_id))
            or (int(msg_id or 0) > 0 and int(esc.get("msg_id") or 0) == int(msg_id))
            or (ids and ((st["child_session"] or "") in ids or (esc.get("asked_by") or "") in ids))
        )
        if not match:
            continue
        esc.update({"state": "resolved", "resolved_by": res_by, "resolved_ts": ts, "updated_ts": ts})
        new_esc = json.dumps(esc, ensure_ascii=False)
        if unwait and st["status"] in ("waiting", "blocked"):
            conn.execute("UPDATE steps SET escalation_json=?, status='active', ended_ts=NULL WHERE scope_id=? AND step_id=?", (new_esc, scope_id, int(st["step_id"])))
        else:
            conn.execute("UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?", (new_esc, scope_id, int(st["step_id"])))
        step_mid = int(esc.get("msg_id") or 0)
        if step_mid > 0 and step_mid != int(msg_id or 0):
            conn.execute(
                "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
                " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'",
                (ts, res_by, scope_id, step_mid),
            )
        resolved += 1
    return resolved

def escalation_target(conn: sqlite3.Connection, scope_id: str, session_id: str) -> str:
    scope = _b.scope_get(conn, scope_id)
    if scope is None:
        return _b.OWNER
    root = _b.scope_get(conn, str(scope["root_swarm_id"]))
    root_owner = (root.get("owner_session") or "") if root else (scope.get("owner_session") or "")
    if not session_id or session_id == root_owner:
        return _b.OWNER
    if session_id == (scope.get("owner_session") or ""):
        parent = _b.scope_get(conn, str(scope["parent_scope_id"])) if scope.get("parent_scope_id") else None
        if parent is not None:
            p_owner = str(parent.get("owner_session") or "")
            if int(parent.get("depth") or 0) > 0 and p_owner:
                return p_owner
            p_coord = conn.execute(
                "SELECT child_session FROM roster WHERE scope_id=? AND state!='retired' AND lower(role_profile) IN ('coordinator','lead')"
                " ORDER BY (state IN ('active','waiting','idle','sleeping','spawning')) DESC, started_ts DESC LIMIT 1",
                (str(parent["scope_id"]),),
            ).fetchone()
            if p_coord and p_coord["child_session"] and str(p_coord["child_session"]) != session_id:
                return str(p_coord["child_session"])
            return p_owner or (root_owner or _b.OWNER)
        return root_owner or _b.OWNER
    row = _b.member_row(conn, scope_id, session_id)
    if row is not None and str(row.get("role_profile") or "").lower() not in ("coordinator", "lead"):
        coord = conn.execute(
            "SELECT child_session FROM roster WHERE scope_id=? AND state!='retired' AND lower(role_profile) IN ('coordinator','lead')"
            " ORDER BY (state IN ('active','waiting','idle','sleeping','spawning')) DESC, started_ts DESC LIMIT 1",
            (scope_id,),
        ).fetchone()
        if coord and coord["child_session"] and str(coord["child_session"]) != str(row["child_session"]):
            return str(coord["child_session"])
        if int(scope.get("depth") or 0) > 0 and scope.get("owner_session"):
            return str(scope["owner_session"])
    return (row.get("parent_session") if row else "") or scope.get("owner_session") or root_owner or _b.OWNER

def escalation_open(conn: sqlite3.Connection, scope_id: str, *, step_id: int = 0,
                    asked_by: str = "", question: str, tried: str = "", to: str = "",
                    audience: str = "", to_session: str | None = None) -> dict[str, Any]:
    question = (question or "").strip()
    if not question:
        raise ValueError("question is required")
    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        root = _b.scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner, scope_owner = str(root.get("owner_session") or ""), str(scope.get("owner_session") or "")
        am = _b.member_row(conn, scope_id, asked_by) if asked_by else None
        canon_asked = str(am["child_session"]) if am else asked_by
        req_to = (to_session or to or "").strip()
        req_to_was_human = req_to.lower().lstrip("@") == "human"
        req_aud = (audience or "").strip().lower()
        is_root_caller = (not canon_asked) or (canon_asked == root_owner)
        if not is_root_caller and req_to_was_human:
            req_to = ""
        if req_to:
            clean_to = req_to.lstrip("@").strip()
            low_to = clean_to.lower()
            if low_to in (_b.OWNER, "human"):
                req_to = _b.OWNER
            else:
                rnames = _roster_names(conn, scope_id)
                if low_to in rnames:
                    req_to = rnames[low_to]
                elif low_to in ("coordinator", "lead"):
                    crow = conn.execute(
                        "SELECT child_session FROM roster WHERE scope_id=? AND state!='retired' AND lower(role_profile) IN ('coordinator','lead')"
                        " ORDER BY (state IN ('active','waiting','idle','sleeping','spawning')) DESC, started_ts DESC LIMIT 1",
                        (scope_id,),
                    ).fetchone()
                    if crow and crow["child_session"]:
                        req_to = str(crow["child_session"])
                else:
                    rm = _b.resolve_member(conn, scope_id, clean_to)
                    if rm is not None and rm.get("state") != _b.STATE_RETIRED:
                        req_to = str(rm["child_session"])
        holder = req_to or escalation_target(conn, scope_id, canon_asked)
        holder = _b.OWNER if holder.lower() in (_b.OWNER, "human") else holder
        has_coord_ancestor = _b._has_coordinator_ancestor(conn, scope_id, scope)
        if is_root_caller and (req_aud == "human" or req_to_was_human):
            aud = "human"
        elif is_root_caller:
            aud = req_aud if req_aud in ("primary", "coordinator", "lead") else "primary"
        elif holder in (_b.OWNER, root_owner):
            aud = req_aud if req_aud in ("primary", "lead", "coordinator") else "primary"
        elif canon_asked == scope_owner:
            if req_aud in ("primary", "lead", "coordinator"):
                aud = req_aud
            else:
                aud = "coordinator" if (int(scope.get("depth") or 0) >= 1 and has_coord_ancestor) else "primary"
        else:
            aud = req_aud if req_aud in ("coordinator", "lead", "primary") else ("coordinator" if (has_coord_ancestor or holder != root_owner) else "primary")
        now, sid = _b._now(), int(step_id or 0)
        if sid <= 0 and canon_asked:
            found = _b.step_for_session(conn, scope_id, canon_asked)
            sid = int(found["step_id"]) if found else 0
        msg_to = None if (holder == _b.OWNER or aud == "human") else holder
        msg_ref = post_msg(conn, scope_id, canon_asked, _resolve_sender_name(conn, scope_id, canon_asked, scope=scope, member=am), "need_decision",
                           question[:_b.MAX_BODY], to_session=msg_to, audience=aud)
        msg_id = int(msg_ref)
        esc = {"state": "open", "holder": holder, "audience": aud, "asked_by": canon_asked, "question": question[:4000],
               "tried": (tried or "")[:4000], "msg_id": msg_id, "board_seq": msg_ref.board_seq, "created_ts": now, "updated_ts": now}
        if sid > 0:
            conn.execute("UPDATE steps SET escalation_json=?, status=CASE WHEN status='active' THEN 'waiting' ELSE status END WHERE scope_id=? AND step_id=?",
                         (json.dumps(esc, ensure_ascii=False), scope_id, sid))
        return {"ok": True, "scope_id": scope_id, "step_id": sid, "holder": holder, "audience": aud,
                "state": "open", "message_id": msg_id, "board_seq": msg_ref.board_seq}
    return _b._run_immediate(conn, _op)

def escalation_resolve(conn: sqlite3.Connection, scope_id: str, step_id: int, by_session: str, answer: str) -> dict[str, Any]:
    """Resolve step escalation; if holder is 'owner', ONLY root_scope.owner_session may resolve."""
    ans = (answer or "").strip()
    if not ans:
        raise ValueError("answer is required")
    def _op() -> dict[str, Any]:
        scope, step = _b.scope_get(conn, scope_id), _b.step_get(conn, scope_id, step_id)
        if scope is None or step is None:
            raise ValueError(f"missing scope or step {step_id}")
        esc = _b._parse_meta(step.get("escalation_json"))
        if esc.get("state") != "open":
            raise ValueError(f"no open escalation on step {step_id}")
        root = _b.scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner, holder = str(root.get("owner_session") or ""), str(esc.get("holder") or "")
        if holder == _b.OWNER:
            if not by_session or by_session != root_owner:
                raise PermissionError("escalation is held by owner: only root_scope.owner_session may resolve it")
        elif not by_session or by_session not in {x for x in (holder, str(scope.get("owner_session") or ""), root_owner) if x}:
            raise PermissionError(f"escalation on step {step_id} is held by {holder!r}")
        now = _b._now()
        esc.update({"state": "resolved", "answer": ans[:8000], "resolved_by": by_session, "resolved_ts": now, "updated_ts": now})
        conn.execute("UPDATE steps SET escalation_json=?, status=CASE WHEN status IN ('waiting', 'blocked') THEN 'active' ELSE status END, ended_ts=CASE WHEN status IN ('waiting', 'blocked') THEN NULL ELSE ended_ts END WHERE scope_id=? AND step_id=?",
                     (json.dumps(esc, ensure_ascii=False), scope_id, int(step_id)))
        mid = int(esc.get("msg_id") or 0)
        if mid > 0:
            conn.execute("UPDATE messages SET resolved_ts=?, resolved_by=? WHERE scope_id=? AND id=? AND resolved_ts IS NULL", (now, by_session, scope_id, mid))
        else:
            asked = str(esc.get("asked_by") or step.get("child_session") or "")
            if asked:
                conn.execute("UPDATE messages SET resolved_ts=?, resolved_by=? WHERE scope_id=? AND kind='need_decision' AND sender_session=? AND resolved_ts IS NULL",
                             (now, by_session, scope_id, asked))
        try:
            post_msg(conn, scope_id, by_session, _resolve_sender_name(conn, scope_id, by_session, scope=scope), "info", f"escalation resolved (step #{step_id}): {ans}"[:_b.MAX_BODY],
                     to_session=str(esc.get("asked_by") or step.get("child_session") or "") or None)
        except Exception:
            pass
        return {"ok": True, "scope_id": scope_id, "step_id": int(step_id), "state": "resolved", "answer": ans[:8000], "resolved_by": by_session}
    return _b._run_immediate(conn, _op)

def escalation_resolve_msg(conn: sqlite3.Connection, scope_id: str, msg_id: int, by_session: str, answer: str = "") -> dict[str, Any]:
    """Resolve a specific need_decision message (enforcing root owner on audience='human')."""
    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        row = conn.execute("SELECT * FROM messages WHERE scope_id=? AND id=? AND kind='need_decision'", (scope_id, int(msg_id))).fetchone()
        if row is None:
            raise ValueError(f"no need_decision message #{msg_id} in scope {scope_id!r}")
        root = _b.scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner, aud = str(root.get("owner_session") or ""), str(row["audience"] or "").lower()
        holder = str(row["to_session"] or "")
        if aud == "human":
            if not by_session or by_session != root_owner:
                raise PermissionError("human-audience escalation may only be resolved by root_scope.owner_session")
        elif not by_session or by_session not in {x for x in (holder, str(scope.get("owner_session") or ""), root_owner) if x}:
            raise PermissionError(f"escalation #{msg_id} cannot be resolved by {by_session!r}")
        now = _b._now()
        conn.execute("UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END WHERE scope_id=? AND id=?",
                     (now, by_session, scope_id, int(msg_id)))
        if aud != "human":
            _resolve_non_human_escalations_tx(conn, scope_id, msg_id=int(msg_id), target_sessions=(str(row["sender_session"] or ""),), by_session=by_session, now=now, unwait=True)
        ans = (answer or "").strip()
        if ans and str(row["sender_session"] or ""):
            try:
                post_msg(conn, scope_id, by_session, _resolve_sender_name(conn, scope_id, by_session, scope=scope), "info", f"reply (#{msg_id}): {ans}"[:_b.MAX_BODY], to_session=str(row["sender_session"]))
            except Exception:
                pass
        return {"ok": True, "scope_id": scope_id, "message_id": int(msg_id), "resolved_by": by_session, "resolved_ts": now}
    return _b._run_immediate(conn, _op)

def scope_has_open_human_escalation(conn: sqlite3.Connection, scope_id: str) -> bool:
    """Return True if scope_id has any unresolved human-audience escalation message or step escalation."""
    if not scope_id:
        return False
    row = conn.execute(
        "SELECT 1 FROM messages WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL AND lower(COALESCE(audience, ''))='human' LIMIT 1",
        (scope_id,),
    ).fetchone()
    if row is not None:
        return True
    for st in conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND escalation_json IS NOT NULL", (scope_id,)).fetchall():
        esc = _b._parse_meta(st["escalation_json"])
        if esc.get("state") == "open" and str(esc.get("audience") or "").lower() == "human":
            return True
    return False

def resolve_watchdog_pause(conn: sqlite3.Connection, scope_id: str, resolver_session: str) -> int:
    """Resolve open [Watchdog Pause] human escalations on scope_id when owner/primary resumes control."""
    if not scope_id:
        return 0
    res_by = (resolver_session or "owner")[:120]
    def _op() -> int:
        now = _b._now()
        return int(conn.execute(
            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
            " WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL"
            " AND lower(COALESCE(audience, ''))='human' AND body LIKE '[Watchdog Pause]%'",
            (now, res_by, scope_id),
        ).rowcount or 0)
    return int(_b._run_immediate(conn, _op))

def escalation_resolve_for_session(conn: sqlite3.Connection, scope_id: str, target_session: str, by_session: str) -> int:
    """Resolve open step/audience escalations (or already-read reports) raised by target_session without wiping unread hive_post reports."""
    if not (scope_id and target_session):
        return 0
    def _op() -> int:
        m = _b.member_row(conn, scope_id, target_session)
        canon = str(m["child_session"]) if m else target_session
        tip = str(m.get("tip_session_id") or "") if m else ""
        sess_ids = tuple(dict.fromkeys(x for x in (canon, target_session, tip) if x))
        by_m = _b.member_row(conn, scope_id, by_session) if by_session else None
        by_ids = tuple(dict.fromkeys(x for x in (by_session, str(by_m["child_session"]) if by_m else "", str(by_m.get("tip_session_id") or "") if by_m else "") if x))
        seen_floor = 0
        if by_ids:
            ph = ",".join("?" * len(by_ids))
            cur_row = conn.execute(f"SELECT COALESCE(MAX(last_read), 0) AS n FROM cursors WHERE scope_id=? AND child_session IN ({ph})", (scope_id, *by_ids)).fetchone()
            seen_floor = max(int(cur_row["n"]) if cur_row else 0, int(by_m.get("last_wake_seq") or 0) if by_m else 0)
        return _resolve_non_human_escalations_tx(
            conn, scope_id, target_sessions=sess_ids, by_session=by_session or "coordinator",
            now=_b._now(), unwait=True, only_seen_or_escalations=True, seen_floor=seen_floor,
        )
    return int(_b._run_immediate(conn, _op))

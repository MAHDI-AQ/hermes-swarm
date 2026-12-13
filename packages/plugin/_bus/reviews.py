"""Swarm bus submodule: reviews."""
from __future__ import annotations

import json, re, sqlite3
from typing import Any

from ._ref import bus_ref as _b

def _review_viewer_aliases(conn: sqlite3.Connection, scope_id: str, session_id: str) -> set[str]:
    clean = (session_id or "").strip()
    if not clean:
        return set()
    aliases = {clean}
    m = _b.member_row(conn, scope_id, clean)
    if m is not None:
        for k in ("child_session", "tip_session_id"):
            if m.get(k):
                aliases.add(str(m[k]))
    return aliases

def _scrub_sealed_reviewer_text(text: str, handles: set[str], session_ids: set[str]) -> str:
    """Scrub blinded reviewer @handles, raw names, and session/tip IDs from sealed CR text."""
    s = str(text or "")
    if not s:
        return s
    for raw_h in sorted((h.strip().lstrip("@") for h in handles if h and h.strip().lstrip("@")), key=len, reverse=True):
        s = re.sub(rf"@{re.escape(raw_h)}(?![A-Za-z0-9_.-])", "[blinded]", s, flags=re.IGNORECASE)
        if len(raw_h) >= 3:
            s = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(raw_h)}(?![A-Za-z0-9_.-])", "[blinded]", s, flags=re.IGNORECASE)
    for raw_sid in sorted((sid.strip() for sid in session_ids if sid and len(sid.strip()) >= 3), key=len, reverse=True):
        s = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(raw_sid)}(?![A-Za-z0-9_.-])", "[blinded]", s)
    return s

def _redact_sealed_cr_entry(
    conn: sqlite3.Connection,
    scope_id: str,
    entry: dict[str, Any],
    *,
    viewer_ids: set[str],
    review_author_ids: set[str],
) -> dict[str, Any]:
    cc = dict(entry)
    cr_sess = str(cc.get("reviewer_session") or "").strip()
    cr_aliases = _review_viewer_aliases(conn, scope_id, cr_sess) if cr_sess else set()
    if cr_sess and (cr_sess in viewer_ids or bool(cr_aliases & viewer_ids)):
        return cc
    raw_name = str(cc.get("reviewer_name") or "").strip()
    handles: set[str] = {raw_name} if raw_name else set()
    sessions: set[str] = set(cr_aliases)
    if cr_sess:
        sessions.add(cr_sess)
        rm = _b.member_row(conn, scope_id, cr_sess)
        if rm is not None:
            for k in ("child_session", "tip_session_id", "subagent_id"):
                if rm.get(k):
                    sessions.add(str(rm[k]))
            if rm.get("role_name"):
                handles.add(str(rm["role_name"]))
    for nk in ("reviewer_label", "reviewer", "author_name", "author_label", "by"):
        if cc.get(nk):
            handles.add(str(cc[nk]))
    for sk in ("author_session",):
        if cc.get(sk):
            sessions.add(str(cc[sk]))
    cc["reviewer_session"] = ""
    cc["reviewer_name"] = "blinded"
    if "author_session" in cc:
        cc["author_session"] = ""
    for nk in ("reviewer_label", "reviewer", "author_name", "author_label", "by"):
        if nk in cc:
            cc[nk] = "blinded"
    if "resolved_by" in cc:
        rb = str(cc.get("resolved_by") or "").strip()
        cc["resolved_by"] = rb if (rb and rb in review_author_ids and rb not in sessions) else ""
    for tf in ("summary", "resolution"):
        if tf in cc and isinstance(cc[tf], str):
            cc[tf] = _scrub_sealed_reviewer_text(cc[tf], handles, sessions)
    if isinstance(cc.get("anchor"), dict):
        cc["anchor"] = {
            ak: (_scrub_sealed_reviewer_text(av, handles, sessions) if isinstance(av, str) else av)
            for ak, av in cc["anchor"].items()
        }
    raw_findings = cc.get("findings")
    if isinstance(raw_findings, list):
        clean_findings: list[Any] = []
        for f in raw_findings:
            if isinstance(f, str):
                clean_findings.append(_scrub_sealed_reviewer_text(f, handles, sessions))
            elif isinstance(f, dict):
                fd = dict(f)
                fd_sess = str(fd.get("reviewer_session") or "").strip()
                if "reviewer_session" in fd and (not fd_sess or fd_sess not in viewer_ids):
                    fd["reviewer_session"] = ""
                    if "reviewer_name" in fd:
                        fd["reviewer_name"] = "blinded"
                for nk in ("author", "author_name", "reviewer_label", "reviewer"):
                    if nk in fd:
                        fd[nk] = "blinded"
                for tf in ("summary", "text", "note", "body", "message", "target", "resolution"):
                    if tf in fd and isinstance(fd[tf], str):
                        fd[tf] = _scrub_sealed_reviewer_text(fd[tf], handles, sessions)
                clean_findings.append(fd)
            else:
                clean_findings.append(f)
        cc["findings"] = clean_findings
    return cc

def _format_review(conn: sqlite3.Connection, r: sqlite3.Row | dict[str, Any], *, viewer_session: str = "") -> dict[str, Any]:
    d = dict(r)
    scope_id = str(d["scope_id"])
    state = str(d.get("state") or "open")
    blind = bool(int(d.get("blind") if d.get("blind") is not None else 1))
    cur_round = int(d.get("round") or 1)
    max_rounds = int(d.get("max_rounds") or 2)
    rubric = _b._decode_json_val(d.get("rubric_json"))
    if not isinstance(rubric, list):
        rubric = []
    reviewers = _b._decode_json_val(d.get("reviewers_json"))
    if not isinstance(reviewers, list):
        reviewers = []
    quorum = _b._parse_meta(d.get("quorum_json"))
    all_votes = _b._decode_json_val(d.get("votes_json"))
    if not isinstance(all_votes, list):
        all_votes = []
    all_crs = _b._decode_json_val(d.get("crs_json"))
    if not isinstance(all_crs, list):
        all_crs = []
    sealed = blind and state == "open"
    viewer_ids = _review_viewer_aliases(conn, scope_id, viewer_session)
    author_ids = _review_viewer_aliases(conn, scope_id, str(d.get("author_session") or ""))
    cur_round_votes = [v for v in all_votes if isinstance(v, dict) and int(v.get("round") or 1) == cur_round]
    if sealed:
        visible_votes = [v for v in all_votes if isinstance(v, dict) and str(v.get("reviewer_session") or "") in viewer_ids]
        visible_crs = [
            _redact_sealed_cr_entry(conn, scope_id, c, viewer_ids=viewer_ids, review_author_ids=author_ids)
            for c in all_crs
            if isinstance(c, dict)
        ]
    else:
        visible_votes = all_votes
        visible_crs = all_crs
    need_approvals = max(1, int(quorum.get("approve") or quorum.get("k") or (len(reviewers) if reviewers else 1)))
    expected_n = max(need_approvals, int(quorum.get("of") or len(reviewers) or need_approvals))
    approvals = sum(1 for v in cur_round_votes if str(v.get("decision") or "") == "approve")
    changes = sum(1 for v in cur_round_votes if str(v.get("decision") or "") == "request_changes")
    return {
        "ok": True,
        "id": int(d["id"]),
        "review_id": int(d["id"]),
        "scope_id": scope_id,
        "artifact_ref": str(d.get("artifact_ref") or ""),
        "author_session": str(d.get("author_session") or ""),
        "author_name": str(d.get("author_name") or ""),
        "rubric": rubric,
        "reviewers": reviewers,
        "quorum": {"approve": need_approvals, "of": expected_n},
        "approvals": approvals,
        # TOPO-05: an unresolved request_changes/FAIL is a veto — the review cannot be
        # called converged on ``{approve: 1, of: 2}`` while a second reviewer says no.
        "unresolved_changes": changes,
        "quorum_met": bool(approvals >= need_approvals and changes == 0),
        "blind": blind,
        "sealed": sealed,
        "round": cur_round,
        "max_rounds": max_rounds,
        "state": state,
        "votes": visible_votes,
        "votes_cast_count": len(cur_round_votes),
        "votes_expected": expected_n,
        "change_requests": visible_crs,
        "created_ts": float(d.get("created_ts") or 0.0),
        "updated_ts": float(d.get("updated_ts") or 0.0),
    }

def review_open(
    conn: sqlite3.Connection,
    scope_id: str,
    artifact_ref: str,
    *,
    author_session: str = "",
    author_name: str = "",
    rubric: list[str] | None = None,
    reviewers: list[str] | None = None,
    quorum: dict[str, Any] | None = None,
    blind: bool = True,
    max_rounds: int = 2,
) -> dict[str, Any]:
    """Open a blinded or transparent structured peer review with quorum convergence tracking."""
    ref_clean = (artifact_ref or "").strip()[:256]
    if not scope_id or not ref_clean:
        raise ValueError("scope_id and artifact_ref are required")
    def _op() -> dict[str, Any]:
        if _b.scope_get(conn, scope_id) is None:
            raise ValueError(f"no such scope {scope_id!r}")
        am = _b.member_row(conn, scope_id, author_session) if author_session else None
        a_canon = str(am["child_session"]) if am else str(author_session or "")
        a_name = (author_name or (str(am.get("role_name") or "") if am else "")).strip()[:128]
        rev_list: list[str] = []
        for r in (reviewers or []):
            rtok = str(r or "").strip()
            if not rtok:
                continue
            rm = _b.resolve_member(conn, scope_id, rtok.lstrip("@"))
            rev_list.append(str(rm["child_session"]) if rm else rtok)
        rev_list = list(dict.fromkeys(rev_list))
        q_raw = dict(quorum or {})
        need_app = max(1, int(q_raw.get("approve") or q_raw.get("k") or (min(len(rev_list), 2) if len(rev_list) >= 2 else (len(rev_list) or 1))))
        of_n = max(need_app, int(q_raw.get("of") or len(rev_list) or need_app))
        q_obj = {"approve": need_app, "of": of_n}
        now = _b._now()
        rid = int(conn.execute(
            "INSERT INTO reviews(scope_id, artifact_ref, author_session, author_name, rubric_json, reviewers_json, quorum_json, blind, round, max_rounds, state, votes_json, crs_json, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 'open', '[]', '[]', ?, ?)",
            (scope_id, ref_clean, a_canon, a_name, json.dumps([str(x) for x in (rubric or [])], ensure_ascii=False),
             json.dumps(rev_list, ensure_ascii=False), json.dumps(q_obj, ensure_ascii=False),
             1 if blind else 0, max(1, int(max_rounds or 2)), now, now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM reviews WHERE id=?", (rid,)).fetchone()
        assert row is not None
        return _format_review(conn, row, viewer_session=a_canon)
    return _b._run_immediate(conn, _op)

def _review_listed_aliases(conn: sqlite3.Connection, scope_id: str, raw_reviewers: Any) -> tuple[list[str], set[str]]:
    rev_list = _b._decode_json_val(raw_reviewers) if isinstance(raw_reviewers, str) else raw_reviewers
    if not isinstance(rev_list, list):
        return [], set()
    clean_list = [str(r).strip() for r in rev_list if str(r or "").strip()]
    aliases: set[str] = set()
    for r in clean_list:
        aliases |= _review_viewer_aliases(conn, scope_id, r)
        if r.startswith("@") or r not in aliases:
            rm = _b.resolve_member(conn, scope_id, r.lstrip("@"))
            if rm is not None:
                for k in ("child_session", "tip_session_id"):
                    if rm.get(k):
                        aliases.add(str(rm[k]))
    return clean_list, aliases

def review_critique(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int,
    *,
    reviewer_session: str,
    reviewer_name: str = "",
    summary: str = "",
    findings: list[dict[str, Any]] | None = None,
    severity: str = "minor",
    anchor: Any = None,
) -> dict[str, Any]:
    """Attach a structured rubric critique / change-request to an active review."""
    if not scope_id or int(review_id or 0) <= 0 or not (reviewer_session or "").strip():
        raise ValueError("scope_id, review_id, and reviewer_session are required")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            raise ValueError(f"review #{review_id} not found in scope {scope_id!r}")
        if str(row["state"]) not in ("open", "changes_requested"):
            raise ValueError(f"review #{review_id} is {row['state']}")
        rm = _b.member_row(conn, scope_id, reviewer_session)
        canon = str(rm["child_session"]) if rm else str(reviewer_session).strip()
        caller_ids = _review_viewer_aliases(conn, scope_id, canon) | _review_viewer_aliases(conn, scope_id, reviewer_session)
        if str(row["author_session"] or "") and (caller_ids & _review_viewer_aliases(conn, scope_id, str(row["author_session"]))):
            return {"ok": False, "error": "Author cannot critique own review."}
        rev_clean, rev_aliases = _review_listed_aliases(conn, scope_id, row["reviewers_json"])
        if rev_clean and not (caller_ids & rev_aliases):
            return {"ok": False, "error": "Only listed reviewers may critique this review."}
        rname = (reviewer_name or (str(rm.get("role_name") or "") if rm else "")).strip()[:128]
        crs = _b._decode_json_val(row["crs_json"])
        if not isinstance(crs, list):
            crs = []
        now = _b._now()
        crs.append({
            "id": len(crs) + 1,
            "round": int(row["round"] or 1),
            "reviewer_session": canon,
            "reviewer_name": rname,
            "summary": (summary or "").strip()[:4000],
            "findings": list(findings or []),
            "severity": _b._norm_ann_severity(severity),
            "anchor": _b._parse_meta(_b._to_json(anchor, "{}")),
            "resolved": False,
            "ts": now,
        })
        conn.execute("UPDATE reviews SET crs_json=?, updated_ts=? WHERE id=?", (json.dumps(crs, ensure_ascii=False), now, int(review_id)))
        updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
        assert updated is not None
        return _format_review(conn, updated, viewer_session=canon)
    return _b._run_immediate(conn, _op)

def review_vote(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int,
    *,
    reviewer_session: str,
    reviewer_name: str = "",
    decision: str,
    rationale: str = "",
) -> dict[str, Any]:
    """Cast a sealed-bid blinded vote and automatically evaluate quorum convergence."""
    if not scope_id or int(review_id or 0) <= 0 or not (reviewer_session or "").strip():
        raise ValueError("scope_id, review_id, and reviewer_session are required")
    d_low = (decision or "").strip().lower()
    if d_low in ("approve", "approved", "pass", "ok", "accept"):
        norm_dec = "approve"
    elif d_low in ("request_changes", "changes_requested", "reject", "fail", "block", "revise"):
        norm_dec = "request_changes"
    elif d_low == "abstain":
        norm_dec = "abstain"
    else:
        raise ValueError(f"invalid review decision {decision!r}")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            raise ValueError(f"review #{review_id} not found in scope {scope_id!r}")
        if str(row["state"]) != "open":
            raise ValueError(f"review #{review_id} is {row['state']} (resolve first for next round)" if row["state"] == "changes_requested" else f"review #{review_id} already {row['state']}")
        rm = _b.member_row(conn, scope_id, reviewer_session)
        canon = str(rm["child_session"]) if rm else str(reviewer_session).strip()
        caller_ids = _review_viewer_aliases(conn, scope_id, canon) | _review_viewer_aliases(conn, scope_id, reviewer_session)
        if str(row["author_session"] or "") and (caller_ids & _review_viewer_aliases(conn, scope_id, str(row["author_session"]))):
            return {"ok": False, "error": "Author cannot vote on own review."}
        rev_clean, rev_aliases = _review_listed_aliases(conn, scope_id, row["reviewers_json"])
        if rev_clean and not (caller_ids & rev_aliases):
            return {"ok": False, "error": "Only listed reviewers may vote on this review."}
        rname = (reviewer_name or (str(rm.get("role_name") or "") if rm else "")).strip()[:128]
        cur_round = int(row["round"] or 1)
        max_rounds = int(row["max_rounds"] or 2)
        votes = _b._decode_json_val(row["votes_json"])
        if not isinstance(votes, list):
            votes = []
        votes = [v for v in votes if isinstance(v, dict) and not (int(v.get("round") or 1) == cur_round and str(v.get("reviewer_session") or "") == canon)]
        now = _b._now()
        votes.append({
            "round": cur_round,
            "reviewer_session": canon,
            "reviewer_name": rname,
            "decision": norm_dec,
            "rationale": (rationale or "").strip()[:4000],
            "ts": now,
        })
        quorum_d = _b._parse_meta(row["quorum_json"])
        rev_list = _b._decode_json_val(row["reviewers_json"])
        if not isinstance(rev_list, list):
            rev_list = []
        need_app = max(1, int(quorum_d.get("approve") or quorum_d.get("k") or (len(rev_list) if rev_list else 1)))
        expected_n = max(need_app, int(quorum_d.get("of") or len(rev_list) or len(votes) or need_app))
        cur_votes = [v for v in votes if int(v.get("round") or 1) == cur_round]
        approvals = sum(1 for v in cur_votes if v.get("decision") == "approve")
        changes = sum(1 for v in cur_votes if v.get("decision") == "request_changes")
        new_state = "open"
        # TOPO-05: a quorum of approvals is NOT convergence while another assigned reviewer
        # holds an unresolved ``request_changes`` / FAIL. ``{approve: 1, of: 2}`` must not
        # settle on one friendly PASS while the other reviewer's veto is on the board.
        if approvals >= need_app and changes == 0:
            new_state = "converged"
        elif changes > (expected_n - need_app) or len(cur_votes) >= expected_n or approvals >= need_app:
            new_state = "escalated" if cur_round >= max_rounds else "changes_requested"
        conn.execute(
            "UPDATE reviews SET votes_json=?, state=?, updated_ts=? WHERE id=?",
            (json.dumps(votes, ensure_ascii=False), new_state, now, int(review_id)),
        )
        updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
        assert updated is not None
        return _format_review(conn, updated, viewer_session=canon)
    return _b._run_immediate(conn, _op)

def _review_can_resolve(conn: sqlite3.Connection, scope_id: str, row: sqlite3.Row, actor_session: str) -> bool:
    clean_actor = (actor_session or "").strip()
    if not clean_actor:
        return False
    caller_ids = _review_viewer_aliases(conn, scope_id, clean_actor)
    if str(row["author_session"] or "").strip():
        if caller_ids & _review_viewer_aliases(conn, scope_id, str(row["author_session"])):
            return True
    _, rev_aliases = _review_listed_aliases(conn, scope_id, row["reviewers_json"])
    if caller_ids & rev_aliases:
        return True
    seen: set[str] = set()
    cur_sid: str | None = scope_id
    for _ in range(16):
        if not cur_sid or cur_sid in seen:
            break
        seen.add(cur_sid)
        sc = _b.scope_get(conn, cur_sid)
        if sc is None:
            break
        owner = str(sc.get("owner_session") or "").strip()
        cur_ids = caller_ids | _review_viewer_aliases(conn, cur_sid, clean_actor)
        if owner and (cur_ids & _review_viewer_aliases(conn, cur_sid, owner)):
            return True
        am = _b.member_row(conn, cur_sid, clean_actor)
        if am is not None:
            rp = str(am.get("role_profile") or "")
            if _b._policies.is_coordinator_role(rp) or _b._policies.resolve_role_profile(rp).can_manage:
                return True
        cur_sid = str(sc.get("parent_scope_id") or "").strip() or None
    return False

def review_resolve(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int,
    *,
    actor_session: str = "",
    resolution: str = "",
    next_round: bool = True,
) -> dict[str, Any]:
    """Mark open review change-requests resolved and optionally open the next review round."""
    if not scope_id or int(review_id or 0) <= 0:
        raise ValueError("scope_id and review_id are required")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            raise ValueError(f"review #{review_id} not found in scope {scope_id!r}")
        if not _review_can_resolve(conn, scope_id, row, actor_session):
            return {"ok": False, "error": "Only the review author, a listed reviewer, or a coordinator may resolve this review."}
        cur_round = int(row["round"] or 1)
        max_rounds = int(row["max_rounds"] or 2)
        now = _b._now()
        crs = _b._decode_json_val(row["crs_json"])
        if not isinstance(crs, list):
            crs = []
        for c in crs:
            if isinstance(c, dict) and not c.get("resolved"):
                c["resolved"] = True
                c["resolved_by"] = (actor_session or "").strip()
                if resolution:
                    c["resolution"] = resolution.strip()[:2000]
                c["resolved_ts"] = now
        if next_round and cur_round < max_rounds and str(row["state"]) in ("changes_requested", "open"):
            new_round = cur_round + 1
            new_state = "open"
        elif not next_round and str(row["state"]) == "changes_requested":
            new_round = cur_round
            new_state = "escalated"
        else:
            new_round = cur_round
            new_state = str(row["state"])
        conn.execute(
            "UPDATE reviews SET crs_json=?, round=?, state=?, updated_ts=? WHERE id=?",
            (json.dumps(crs, ensure_ascii=False), new_round, new_state, now, int(review_id)),
        )
        updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
        assert updated is not None
        return _format_review(conn, updated, viewer_session=actor_session)
    return _b._run_immediate(conn, _op)

def review_status(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int = 0,
    *,
    artifact_ref: str = "",
    viewer_session: str = "",
) -> dict[str, Any]:
    """Return sealed-bid aware status for a specific review or all reviews in scope_id."""
    if not scope_id:
        raise ValueError("scope_id is required")
    if int(review_id or 0) > 0:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            return {"ok": False, "error": f"review #{review_id} not found"}
        return _format_review(conn, row, viewer_session=viewer_session)
    ref_clean = (artifact_ref or "").strip()
    if ref_clean:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND artifact_ref=? ORDER BY id DESC LIMIT 1", (scope_id, ref_clean)).fetchone()
        if row is None:
            return {"ok": False, "error": f"no review for {ref_clean!r}"}
        return _format_review(conn, row, viewer_session=viewer_session)
    rows = conn.execute("SELECT * FROM reviews WHERE scope_id=? ORDER BY id DESC LIMIT 50", (scope_id,)).fetchall()
    items = [_format_review(conn, r, viewer_session=viewer_session) for r in rows]
    return {"ok": True, "scope_id": scope_id, "reviews": items, "count": len(items)}

def review_list(conn: sqlite3.Connection, scope_id: str, *, viewer_session: str = "") -> list[dict[str, Any]]:
    """Return all peer reviews in scope_id (respecting sealed-bid visibility for viewer_session).

    Public ``bus`` facade API (``_bus.PUBLIC_COMPAT_API``): no in-tree caller, kept for
    external consumers and behaviour-pinned by ``tests/test_v25_arch08_dead_code.py``.
    """
    return list(review_status(conn, scope_id, viewer_session=viewer_session).get("reviews") or [])


#: A review in one of these states is unfinished work: it blocks a verified close.
REVIEW_OPEN_STATES = ("open", "changes_requested", "escalated")


def _review_tree_scope_ids(conn: sqlite3.Connection, scope_id: str) -> list[str]:
    """The scope plus every descendant (and, from a root, every scope of the swarm)."""
    root = _b.scope_get(conn, scope_id)
    if root is None:
        return []
    out: list[str] = [scope_id]
    seen: set[str] = {scope_id}
    try:
        for d in _b._scope_descendants_bottom_up(conn, scope_id) or []:
            sid = str((d or {}).get("scope_id") or "").strip()
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
    except Exception:
        pass
    if not str(root.get("parent_scope_id") or "").strip():
        root_id = str(root.get("root_swarm_id") or scope_id).strip()
        for r in conn.execute(
            "SELECT scope_id FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC", (root_id,)
        ).fetchall():
            sid = str(r["scope_id"] or "").strip()
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
    return out


def scope_review_gate(conn: sqlite3.Connection, scope_id: str, *, include_descendants: bool = True) -> dict[str, Any]:
    """TOPO-05 close gate: refuse while any review in the tree is still open.

    An ``open`` review has not finished voting, ``changes_requested`` means a reviewer's
    request is unanswered, and ``escalated`` means the review ran out of rounds — none of
    those is a verified deliverable, so a close that reports ``verified=True`` while one
    exists is a lie. ``force=True`` on the close path bypasses this gate by design (and the
    close is then recorded unverified).
    """
    out: dict[str, Any] = {
        "ok": True,
        "scope_id": scope_id,
        "scope_ids": [],
        "open_reviews": [],
        "reason": "",
    }
    if not scope_id:
        return out
    scopes = _review_tree_scope_ids(conn, scope_id) if include_descendants else [scope_id]
    out["scope_ids"] = list(scopes)
    if not scopes:
        return out
    ph = ",".join("?" * len(scopes))
    rows = conn.execute(
        f"SELECT id, scope_id, state, round, artifact_ref, quorum_json, votes_json"
        f" FROM reviews WHERE scope_id IN ({ph}) ORDER BY id ASC",
        tuple(scopes),
    ).fetchall()
    blockers: list[dict[str, Any]] = []
    for r in rows:
        state = str(r["state"] or "").strip().lower()
        if state not in REVIEW_OPEN_STATES:
            continue
        votes = _b._decode_json_val(r["votes_json"])
        rev_round = int(r["round"] or 1)
        cur = [v for v in votes if isinstance(v, dict) and int(v.get("round") or rev_round) == rev_round] if isinstance(votes, list) else []
        quorum = _b._parse_meta(r["quorum_json"])
        need = max(1, int(quorum.get("approve") or quorum.get("k") or 1))
        blockers.append(
            {
                "scope_id": str(r["scope_id"] or scope_id),
                "review_id": int(r["id"]),
                "state": state,
                "round": rev_round,
                "artifact_ref": str(r["artifact_ref"] or ""),
                "approvals": sum(1 for v in cur if str(v.get("decision") or "") == "approve"),
                "unresolved_changes": sum(1 for v in cur if str(v.get("decision") or "") == "request_changes"),
                "quorum": int(need),
            }
        )
    out["open_reviews"] = blockers
    if blockers:
        out["ok"] = False
        out["reason"] = (
            "review(s) still open: "
            + "; ".join(
                f"#{b['review_id']} in {b['scope_id']} is {b['state']} "
                f"({b['approvals']}/{b['quorum']} approve, {b['unresolved_changes']} unresolved change request(s))"
                for b in blockers[:6]
            )
        )
    return out


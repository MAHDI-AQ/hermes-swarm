"""Swarm bus submodule: reviews."""
from __future__ import annotations

import hashlib, json, re, sqlite3
from typing import Any

from ._ref import bus_ref as _b


def _publish_review_event(
    event_type: str,
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str = "",
    payload: dict[str, Any] | None = None,
) -> None:
    hub = getattr(_b, "EVENT_HUB", None)
    publish = getattr(hub, "publish", None)
    if not callable(publish) or not scope_id:
        return
    try:
        row = conn.execute("SELECT root_swarm_id FROM scopes WHERE scope_id=? LIMIT 1", (scope_id,)).fetchone()
        root_id = str(row[0] or scope_id) if row else str(scope_id)
        publish(event_type, root_swarm_id=root_id, scope_id=str(scope_id), session_id=str(session_id or ""), payload=dict(payload or {}))
    except Exception:
        pass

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

def _rget(row: sqlite3.Row | dict[str, Any], key: str, default: Any = None) -> Any:
    """Read one optional column from a sqlite Row/dict (pre-migration rows may lack it)."""
    try:
        val = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if val is None else val


def _json_list(raw: Any) -> list[Any]:
    val = _b._decode_json_val(raw)
    return val if isinstance(val, list) else []


def review_commitment_hash(summary: str, *, reviewer_session: str = "", round_num: int = 1) -> str:
    """Deterministic Round-1 commitment hash binding reviewer, round and summary text."""
    norm = re.sub(r"\s+", " ", str(summary or "").strip())
    payload = f"r{int(round_num or 1)}:{str(reviewer_session or '').strip()}:{norm}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def review_flip_justification(
    *,
    falsifier: str = "",
    tool_output: str = "",
    new_evidence: str = "",
    verified_tool_output: str = "",
) -> dict[str, Any]:
    """Wave 28.10 anti-fold gate: a Round-2 flip needs a concrete falsifier or new tool output."""
    falsifier_clean = str(falsifier or "").strip()[:2000]
    evidence_clean = str(tool_output or verified_tool_output or new_evidence or "").strip()[:4000]
    return {
        "ok": bool(falsifier_clean or evidence_clean),
        "falsifier": falsifier_clean,
        "tool_output": evidence_clean,
        "requires": "a new verified tool output or a concrete falsifier refuting the round-1 objection",
    }


def _compute_dissents(votes: list[Any]) -> list[dict[str, Any]]:
    """Every Round-1 request_changes objection with no justified Round-2 refutation."""
    clean_votes = [v for v in votes if isinstance(v, dict)]
    by_reviewer: dict[str, list[dict[str, Any]]] = {}
    for v in clean_votes:
        sess = str(v.get("reviewer_session") or "").strip()
        if sess:
            by_reviewer.setdefault(sess, []).append(v)
    out: list[dict[str, Any]] = []
    for sess, rows in by_reviewer.items():
        rows_sorted = sorted(rows, key=lambda x: (int(x.get("round") or 1), float(x.get("ts") or 0.0)))
        r1_objects = [v for v in rows_sorted if int(v.get("round") or 1) == 1 and str(v.get("decision") or "") == "request_changes"]
        if not r1_objects:
            continue
        r1 = r1_objects[-1]
        latest = rows_sorted[-1]
        latest_round = int(latest.get("round") or 1)
        latest_decision = str(latest.get("decision") or "")
        refuted = bool(
            latest_round >= 2
            and latest_decision == "approve"
            and (str(latest.get("falsifier") or "").strip() or str(latest.get("tool_output") or "").strip())
        )
        if refuted:
            continue
        out.append(
            {
                "reviewer_session": sess,
                "reviewer_name": str(r1.get("reviewer_name") or latest.get("reviewer_name") or "").strip()[:128],
                "round": 1,
                "objection": str(r1.get("rationale") or r1.get("summary") or "").strip()[:4000],
                "status": "unrefuted",
                "final_decision": latest_decision or "request_changes",
                "final_round": latest_round,
                "held": bool(latest_decision == "request_changes"),
                "ts": float(r1.get("ts") or 0.0),
            }
        )
    return out


def _format_dissent_box_text(warnings: list[dict[str, Any]]) -> str:
    """Render the Protected Minority Dissent Box included on final receipts."""
    bar = "─" * 56
    lines = [f"┌─ PROTECTED MINORITY DISSENT BOX {bar[:25]}"]
    if not warnings:
        lines.append("│ No unrefuted minority dissent.")
        lines.append(f"└{bar}")
        return "\n".join(lines)
    for i, w in enumerate(warnings):
        if i:
            lines.append(f"├{bar}")
        who = str(w.get("reviewer_name") or w.get("reviewer") or w.get("reviewer_session") or "reviewer").strip()
        if who and not who.startswith("@"):
            who = f"@{who}"
        lines.append(
            f"│ Review #{w.get('review_id', '?')} · {w.get('artifact_ref', '')} · minority {who} · status: {w.get('status', 'unrefuted')}"
        )
        objection = str(w.get("objection") or w.get("rationale") or "(no rationale recorded)").strip()
        lines.append(f"│   Round-1 objection: {objection}")
        final_dec = str(w.get("final_decision") or "").strip()
        if final_dec:
            lines.append(f"│   Final vote: {final_dec} (round {w.get('final_round', '?')})")
    lines.append(f"└{bar}")
    return "\n".join(lines)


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
    blind_round = bool(int(_rget(d, "blind_round", 0) or 0))
    # Wave 28.10: ``blind_round`` seals only Round 1 (commit-before-read); Round 2 is an
    # open cross-examination where peers read each other's Round-1 conclusions.
    sealed = blind and state == "open" and not (blind_round and cur_round >= 2)
    protected_dissent = bool(int(_rget(d, "protected_dissent", 0) or 0)) or blind_round
    all_commitments = _json_list(_rget(d, "commitments_json", "[]"))
    cur_commitments = [c for c in all_commitments if isinstance(c, dict) and int(c.get("round") or 1) == cur_round]
    all_dissents = _json_list(_rget(d, "dissents_json", "[]"))
    if not all_dissents and all_votes:
        all_dissents = _compute_dissents(all_votes)
    viewer_ids = _review_viewer_aliases(conn, scope_id, viewer_session)
    author_ids = _review_viewer_aliases(conn, scope_id, str(d.get("author_session") or ""))
    viewer_committed = any(str(c.get("reviewer_session") or "") in viewer_ids for c in cur_commitments) if viewer_ids else False
    round1_open = bool(blind_round and cur_round == 1 and state == "open")
    is_peer_viewer = bool(viewer_ids) and not (viewer_ids & author_ids) if author_ids else bool(viewer_ids)
    commitments_sealed = bool(round1_open and not viewer_committed)
    commit_required = bool(round1_open and not viewer_committed and is_peer_viewer)
    if commitments_sealed:
        visible_commitments = [c for c in cur_commitments if str(c.get("reviewer_session") or "") in viewer_ids]
    else:
        visible_commitments = cur_commitments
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
        "blind_round": blind_round,
        "protected_dissent": protected_dissent,
        "round": cur_round,
        "max_rounds": max_rounds,
        "state": state,
        "votes": visible_votes,
        "votes_cast_count": len(cur_round_votes),
        "votes_expected": expected_n,
        "change_requests": visible_crs,
        "commitments": visible_commitments,
        "commitments_total": len(cur_commitments),
        "commitments_sealed": commitments_sealed,
        "viewer_committed": viewer_committed,
        "commit_required": commit_required,
        "peer_conclusions_blocked": bool(commitments_sealed),
        "dissent_warnings": [] if sealed else all_dissents,
        "dissent_count": 0 if sealed else len(all_dissents),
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
    blind_round: bool = False,
    protected_dissent: bool | None = None,
) -> dict[str, Any]:
    """Open a blinded or transparent structured peer review with quorum convergence tracking.

    ``blind_round=True`` (Wave 28.10) adds commit-before-read Round 1 isolation and an
    anti-fold Protected Minority Dissent box: peers must persist a Round-1 commitment before
    reading sibling conclusions, and a Round-2 flip from ``request_changes`` to ``approve``
    is refused without a concrete falsifier or verified tool output.
    """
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
        blind_round_flag = bool(blind_round)
        protect_flag = bool(blind_round_flag if protected_dissent is None else protected_dissent)
        rid = int(conn.execute(
            "INSERT INTO reviews(scope_id, artifact_ref, author_session, author_name, rubric_json, reviewers_json, quorum_json, blind, round, max_rounds, state, votes_json, crs_json, blind_round, protected_dissent, commitments_json, dissents_json, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 'open', '[]', '[]', ?, ?, '[]', '[]', ?, ?)",
            (scope_id, ref_clean, a_canon, a_name, json.dumps([str(x) for x in (rubric or [])], ensure_ascii=False),
             json.dumps(rev_list, ensure_ascii=False), json.dumps(q_obj, ensure_ascii=False),
             1 if blind else 0, max(1, int(max_rounds or 2)), 1 if blind_round_flag else 0,
             1 if protect_flag else 0, now, now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM reviews WHERE id=?", (rid,)).fetchone()
        assert row is not None
        _publish_review_event("review.opened", conn, scope_id, a_canon, {"review_id": rid, "state": "open"})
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


def review_commit(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int,
    *,
    reviewer_session: str,
    reviewer_name: str = "",
    summary: str = "",
    commit_hash: str = "",
) -> dict[str, Any]:
    """Persist a blinded Round-1 commitment (hash + summary) before peers may read siblings."""
    if not scope_id or int(review_id or 0) <= 0 or not (reviewer_session or "").strip():
        raise ValueError("scope_id, review_id, and reviewer_session are required")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            return {"ok": False, "error": f"review #{review_id} not found in scope {scope_id!r}", "error_code": "not_found"}
        if not bool(int(_rget(row, "blind_round", 0) or 0)):
            return {"ok": False, "error": "review is not blind_round", "error_code": "not_blind_round"}
        state = str(row["state"] or "")
        if state != "open":
            return {"ok": False, "error": f"review #{review_id} is {state}", "error_code": "review_not_open"}
        cur_round = int(row["round"] or 1)
        if cur_round != 1:
            return {"ok": False, "error": "commit-before-read applies to round 1 only", "error_code": "commit_only_round_1"}
        rm = _b.member_row(conn, scope_id, reviewer_session)
        canon = str(rm["child_session"]) if rm else str(reviewer_session).strip()
        caller_ids = _review_viewer_aliases(conn, scope_id, canon) | _review_viewer_aliases(conn, scope_id, reviewer_session)
        if str(row["author_session"] or "") and (caller_ids & _review_viewer_aliases(conn, scope_id, str(row["author_session"]))):
            return {"ok": False, "error": "Author cannot commit on own review.", "error_code": "author_cannot_commit"}
        rev_clean, rev_aliases = _review_listed_aliases(conn, scope_id, row["reviewers_json"])
        if rev_clean and not (caller_ids & rev_aliases):
            return {"ok": False, "error": "Only listed reviewers may commit to this review.", "error_code": "not_a_reviewer"}
        summary_clean = str(summary or "").strip()[:4000]
        if not summary_clean:
            return {"ok": False, "error": "a non-empty commitment summary is required", "error_code": "summary_required"}
        computed = review_commitment_hash(summary_clean, reviewer_session=canon, round_num=1)
        explicit_hash = str(commit_hash or "").strip()[:128]
        if explicit_hash and explicit_hash != computed:
            return {"ok": False, "error": "commit_hash does not match the commitment summary", "error_code": "commit_hash_mismatch"}
        rname = (reviewer_name or (str(rm.get("role_name") or "") if rm else "")).strip()[:128]
        commitments = _json_list(_rget(row, "commitments_json", "[]"))
        existing = next(
            (
                c for c in commitments
                if isinstance(c, dict)
                and int(c.get("round") or 1) == 1
                and str(c.get("reviewer_session") or "") == canon
            ),
            None,
        )
        if existing is not None:
            updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
            assert updated is not None
            out = _format_review(conn, updated, viewer_session=canon)
            out["commit"] = existing
            out["committed"] = True
            out["already_committed"] = True
            return out
        now = _b._now()
        commitment = {
            "round": 1,
            "reviewer_session": canon,
            "reviewer_name": rname,
            "summary": summary_clean,
            "commit_hash": computed,
            "ts": now,
        }
        commitments.append(commitment)
        conn.execute(
            "UPDATE reviews SET commitments_json=?, updated_ts=? WHERE id=?",
            (json.dumps(commitments, ensure_ascii=False), now, int(review_id)),
        )
        updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
        assert updated is not None
        out = _format_review(conn, updated, viewer_session=canon)
        out["commit"] = commitment
        out["committed"] = True
        out["already_committed"] = False
        _publish_review_event("review.committed", conn, scope_id, canon, {"review_id": int(review_id)})
        return out
    return _b._run_immediate(conn, _op)


def review_read_gate(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int,
    *,
    viewer_session: str = "",
) -> dict[str, Any]:
    """Commit-before-read gate: may *viewer_session* read sibling Round-1 conclusions yet?"""
    if not scope_id or int(review_id or 0) <= 0:
        raise ValueError("scope_id and review_id are required")
    row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
    if row is None:
        return {"ok": False, "error": f"review #{review_id} not found in scope {scope_id!r}", "error_code": "not_found"}
    blind_round = bool(int(_rget(row, "blind_round", 0) or 0))
    cur_round = int(row["round"] or 1)
    state = str(row["state"] or "")
    commitments = _json_list(_rget(row, "commitments_json", "[]"))
    viewer_ids = _review_viewer_aliases(conn, scope_id, viewer_session)
    rm = _b.member_row(conn, scope_id, viewer_session) if viewer_session else None
    if rm is not None and rm.get("child_session"):
        viewer_ids |= {str(rm["child_session"])}
    viewer_committed = any(
        isinstance(c, dict) and int(c.get("round") or 1) == 1 and str(c.get("reviewer_session") or "") in viewer_ids
        for c in commitments
    )
    active = bool(blind_round and cur_round == 1 and state == "open")
    out: dict[str, Any] = {
        "ok": True,
        "scope_id": scope_id,
        "review_id": int(row["id"]),
        "blind_round": blind_round,
        "round": cur_round,
        "state": state,
        "committed": bool(viewer_committed),
        "allowed": True,
        "blocked": False,
        "error_code": "",
        "reason": "",
        "commitments_total": len(commitments),
    }
    if not active:
        out["reason"] = "blind-round gate is not active for this round/state"
        return out
    if viewer_committed:
        out["reason"] = "round-1 commitment is persisted; sibling conclusions are readable"
        return out
    out.update(
        {
            "allowed": False,
            "blocked": True,
            "error_code": "blind_round_commit_required",
            "reason": "Round-1 is blind: persist your own commitment hash and summary before reading sibling conclusions.",
            "required_action": {
                "action": "commit",
                "review_id": int(row["id"]),
                "fields": ["summary"],
                "next": "Call hive_review action='commit' with your Round-1 summary, then re-read.",
            },
        }
    )
    return out


def review_dissent_box(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    review_id: int = 0,
    include_descendants: bool = True,
) -> dict[str, Any]:
    """Protected Minority Dissent Box: every unrefuted Round-1 objection for a scope tree."""
    if not scope_id:
        return {"ok": False, "error": "scope_id is required", "has_dissent": False, "count": 0, "warnings": [], "text": ""}
    if int(review_id or 0) > 0:
        rows = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=? ORDER BY id ASC", (scope_id, int(review_id))).fetchall()
    else:
        scopes = _review_tree_scope_ids(conn, scope_id) if include_descendants else [scope_id]
        if not scopes:
            scopes = [scope_id]
        ph = ",".join("?" * len(scopes))
        rows = conn.execute(f"SELECT * FROM reviews WHERE scope_id IN ({ph}) ORDER BY id ASC", tuple(scopes)).fetchall()
    warnings: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        entries = _json_list(_rget(d, "dissents_json", "[]"))
        if not entries:
            entries = _compute_dissents(_json_list(d.get("votes_json")))
        blind_flag = bool(int(d.get("blind") if d.get("blind") is not None else 1))
        sealed = bool(blind_flag and str(d.get("state") or "") == "open")
        for e in entries:
            if not isinstance(e, dict):
                continue
            w = dict(e)
            w.update(
                {
                    "review_id": int(d["id"]),
                    "scope_id": str(d.get("scope_id") or scope_id),
                    "artifact_ref": str(d.get("artifact_ref") or ""),
                    "state": str(d.get("state") or ""),
                    "blind_round": bool(int(_rget(d, "blind_round", 0) or 0)),
                    "protected": True,
                }
            )
            if sealed:
                w["reviewer_name"] = "minority-reviewer"
                w["reviewer_session"] = "blinded"
            warnings.append(w)
    warnings.sort(key=lambda w: (int(w.get("review_id") or 0), float(w.get("ts") or 0.0)))
    return {
        "ok": True,
        "scope_id": scope_id,
        "review_id": int(review_id or 0),
        "has_dissent": bool(warnings),
        "count": len(warnings),
        "box_title": "PROTECTED MINORITY DISSENT BOX",
        "warnings": warnings,
        "text": _format_dissent_box_text(warnings),
    }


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
        _publish_review_event("review.critiqued", conn, scope_id, canon, {"review_id": int(review_id), "severity": _b._norm_ann_severity(severity)})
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
    falsifier: str = "",
    tool_output: str = "",
    new_evidence: str = "",
    verified_tool_output: str = "",
    evidence_ref: str = "",
) -> dict[str, Any]:
    """Cast a sealed-bid blinded vote and automatically evaluate quorum convergence.

    On a ``blind_round``/protected-dissent review, a Round-2 flip from ``request_changes``
    to ``approve`` is refused unless *falsifier* or *tool_output*/*verified_tool_output* is
    supplied (Wave 28.10 anti-fold gate).
    """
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
        scope_chk = _b.scope_get(conn, scope_id)
        if scope_chk is None or str(scope_chk.get("state") or "").strip().lower() != "open" or scope_chk.get("closed_ts"):
            return {"ok": False, "error_code": "scope_not_open", "error": f"scope {scope_id!r} is closed or cancelled; cannot vote on review #{review_id}"}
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
        blind_round = bool(int(_rget(row, "blind_round", 0) or 0))
        protected_dissent = bool(int(_rget(row, "protected_dissent", 0) or 0)) or blind_round
        votes = _b._decode_json_val(row["votes_json"])
        if not isinstance(votes, list):
            votes = []
        prior_r1_change = any(
            isinstance(v, dict)
            and int(v.get("round") or 1) == 1
            and str(v.get("reviewer_session") or "") == canon
            and str(v.get("decision") or "") == "request_changes"
            for v in votes
        )
        justification = review_flip_justification(
            falsifier=falsifier,
            tool_output=tool_output,
            new_evidence=new_evidence,
            verified_tool_output=verified_tool_output,
        )
        if norm_dec == "approve" and cur_round >= 2 and prior_r1_change and protected_dissent and not justification["ok"]:
            r1_obj = next(
                (
                    str(v.get("rationale") or v.get("summary") or "")
                    for v in votes
                    if isinstance(v, dict)
                    and int(v.get("round") or 1) == 1
                    and str(v.get("reviewer_session") or "") == canon
                    and str(v.get("decision") or "") == "request_changes"
                ),
                "",
            )
            return {
                "ok": False,
                "error": "Unjustified Round-2 flip toward majority consensus: a Round-1 objection cannot be reversed without a new verified tool output or a concrete falsifier refuting it.",
                "error_code": "unjustified_flip",
                "review_id": int(review_id),
                "round": cur_round,
                "requires": justification["requires"],
                "round1_objection": r1_obj.strip()[:1000],
            }
        votes = [v for v in votes if isinstance(v, dict) and not (int(v.get("round") or 1) == cur_round and str(v.get("reviewer_session") or "") == canon)]
        now = _b._now()
        vote_row: dict[str, Any] = {
            "round": cur_round,
            "reviewer_session": canon,
            "reviewer_name": rname,
            "decision": norm_dec,
            "rationale": (rationale or "").strip()[:4000],
            "ts": now,
        }
        if blind_round and cur_round == 1:
            commitments = _json_list(_rget(row, "commitments_json", "[]"))
            existing = next(
                (
                    c for c in commitments
                    if isinstance(c, dict)
                    and int(c.get("round") or 1) == 1
                    and str(c.get("reviewer_session") or "") == canon
                ),
                None,
            )
            if existing is None:
                summary_for_commit = (rationale or "").strip() or f"{norm_dec} ({rname or canon})"
                existing = {
                    "round": 1,
                    "reviewer_session": canon,
                    "reviewer_name": rname,
                    "summary": summary_for_commit[:4000],
                    "commit_hash": review_commitment_hash(summary_for_commit, reviewer_session=canon, round_num=1),
                    "ts": now,
                    "source": "vote",
                }
                commitments.append(existing)
                conn.execute(
                    "UPDATE reviews SET commitments_json=? WHERE id=?",
                    (json.dumps(commitments, ensure_ascii=False), int(review_id)),
                )
            vote_row["commit_hash"] = existing["commit_hash"]
            if existing.get("summary"):
                vote_row["summary"] = existing["summary"]
        if prior_r1_change and norm_dec == "approve" and cur_round >= 2:
            vote_row["flipped_from"] = "request_changes"
            vote_row["flip_justified"] = bool(justification["ok"])
            if justification["falsifier"]:
                vote_row["falsifier"] = justification["falsifier"]
            if justification["tool_output"]:
                vote_row["tool_output"] = justification["tool_output"]
            if str(evidence_ref or "").strip():
                vote_row["evidence_ref"] = str(evidence_ref).strip()[:500]
        votes.append(vote_row)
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
        dissents = _compute_dissents(votes)
        conn.execute(
            "UPDATE reviews SET votes_json=?, state=?, dissents_json=?, updated_ts=? WHERE id=?",
            (json.dumps(votes, ensure_ascii=False), new_state, json.dumps(dissents, ensure_ascii=False), now, int(review_id)),
        )
        updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
        assert updated is not None
        _publish_review_event("review.voted", conn, scope_id, canon, {"review_id": int(review_id), "decision": str(decision or "")})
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
        scope_chk = _b.scope_get(conn, scope_id)
        if scope_chk is None or str(scope_chk.get("state") or "").strip().lower() != "open" or scope_chk.get("closed_ts"):
            return {"ok": False, "error_code": "scope_not_open", "error": f"scope {scope_id!r} is closed or cancelled; cannot resolve review #{review_id}"}
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            raise ValueError(f"review #{review_id} not found in scope {scope_id!r}")
        if str(row["state"] or "") in ("converged", "escalated"):
            return _format_review(conn, row, viewer_session=actor_session)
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
        dissents = _compute_dissents(_json_list(row["votes_json"]))
        conn.execute(
            "UPDATE reviews SET crs_json=?, round=?, state=?, dissents_json=?, updated_ts=? WHERE id=?",
            (json.dumps(crs, ensure_ascii=False), new_round, new_state, json.dumps(dissents, ensure_ascii=False), now, int(review_id)),
        )
        updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
        assert updated is not None
        _publish_review_event("review.resolved", conn, scope_id, actor_session, {"review_id": int(review_id), "state": new_state, "round": new_round})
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


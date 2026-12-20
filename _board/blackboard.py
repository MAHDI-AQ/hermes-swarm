"""Blackboard slice builder and sealed blind-review redaction."""

from __future__ import annotations

import json
import re
from typing import Any

from .room_auth import (
    _json_load,
    normalize_viewer_aliases,
)
from .labels import _clean_preview

def _scrub_sealed_reviewer_text(text: str, handles: set[str], session_ids: set[str]) -> str:
    """Scrub @handle, bare reviewer_name, and session/tip IDs belonging to a blinded reviewer."""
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


def _redact_sealed_review_data(
    raw_votes: list[Any],
    raw_crs: list[Any],
    *,
    is_sealed: bool,
    viewer_aliases: set[str],
    review_author_session: str = "",
    session_aliases_map: dict[str, set[str]] | None = None,
    session_handles_map: dict[str, set[str]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Enforce sealed-bid blinding on review votes and change requests while open."""
    if not is_sealed:
        return (
            [dict(v) for v in raw_votes if isinstance(v, dict)],
            [dict(c) for c in raw_crs if isinstance(c, dict)],
        )
    s_map = session_aliases_map or {}
    h_map = session_handles_map or {}
    visible_votes = [
        dict(v)
        for v in raw_votes
        if isinstance(v, dict)
        and (
            str(v.get("reviewer_session") or "") in viewer_aliases
            or bool(s_map.get(str(v.get("reviewer_session") or "").strip(), set()) & viewer_aliases)
        )
    ]
    visible_crs: list[dict[str, Any]] = []
    for c in raw_crs:
        if not isinstance(c, dict):
            continue
        cc = dict(c)
        cr_sess = str(cc.get("reviewer_session") or "").strip()
        cr_aliases = set(s_map.get(cr_sess, set()))
        if cr_sess:
            cr_aliases.add(cr_sess)
        if cr_sess and (cr_sess in viewer_aliases or bool(cr_aliases & viewer_aliases)):
            visible_crs.append(cc)
            continue
        raw_name = str(cc.get("reviewer_name") or "").strip()
        handles: set[str] = {raw_name} if raw_name else set()
        handles.update(h_map.get(cr_sess, set()))
        sessions: set[str] = set(cr_aliases)
        for nk in ("reviewer_label", "reviewer", "author_name", "author_label", "by"):
            if cc.get(nk):
                handles.add(str(cc[nk]))
        if cc.get("author_session"):
            sessions.add(str(cc["author_session"]))
        cc["reviewer_session"] = ""
        cc["reviewer_name"] = "blinded"
        if "author_session" in cc:
            cc["author_session"] = ""
        for nk in ("reviewer_label", "reviewer", "author_name", "author_label", "by"):
            if nk in cc:
                cc[nk] = "blinded"
        if "resolved_by" in cc:
            rb = str(cc.get("resolved_by") or "").strip()
            cc["resolved_by"] = rb if (rb and rb == review_author_session and rb not in sessions) else ""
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
                    if "reviewer_session" in fd and (not fd_sess or fd_sess not in viewer_aliases):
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
        visible_crs.append(cc)
    return visible_votes, visible_crs


def _build_blackboard_slice(
    conn: Any,
    *,
    wm: dict[str, Any],
    sc_cache: dict[str, Any] | None,
    existing_tables: set[str],
    roster_cols: set[str],
    viewer: str,
    viewer_aliases: tuple[str, ...] | list[str] | set[str] | None,
    root_owner: str,
    root_label: str,
    active_scope_id: str,
    active_row: dict[str, Any],
    va: dict[str, Any],
    root_va: dict[str, Any],
    target_scope_ids: list[str],
    target_marks: str,
    all_roster_rows: list[dict[str, Any]],
    tip_to_canonical: dict[str, str],
    resolve_label: Any,
    timeline_messages: list[dict[str, Any]],
    extra_pins_cached: list[dict[str, Any]],
    check_items_raw: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    human_escalations: list[dict[str, Any]],
    internal_escalations: list[dict[str, Any]],
    escalations_resolved: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build Blackboard slice: open/resolved decisions, contracts, facts, blinded reviews, and checks."""
    # Blackboard slice: open/resolved decisions, contracts, shared facts, blinded/converged reviews, checks
    eff_viewer_rev = (viewer or "").strip() or root_owner
    rev_candidates = normalize_viewer_aliases(eff_viewer_rev, *(viewer_aliases or ()))
    fr_wm_key = (wm["scopes"], wm["roster"], wm["facts_reviews"], tuple(rev_candidates))
    fr_slot = sc_cache.get("facts_reviews_slot") if sc_cache is not None else None
    if fr_slot is not None and fr_slot[0] == fr_wm_key:
        bb_facts, bb_reviews = fr_slot[1]
    else:
        bb_facts: list[dict[str, Any]] = []
        if "facts" in existing_tables:
            for fr in conn.execute(
                f"SELECT id, scope_id, project_key, namespace, key, value_json, kind, confidence, status, "
                f"author_session, author_name, evidence_ref, supersedes_id, created_ts "
                f"FROM facts WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 100",
                target_scope_ids,
            ).fetchall():
                fd = dict(fr)
                au_sess = str(fd.get("author_session") or "")
                au_name = str(fd.get("author_name") or "")
                au_label = resolve_label(au_sess, au_name) if (au_sess or au_name) else "system"
                _conf_raw = fd.get("confidence")
                bb_facts.append(
                    {
                        "id": int(fd["id"]),
                        "scope_id": str(fd["scope_id"]),
                        "project_key": str(fd.get("project_key") or ""),
                        "namespace": str(fd.get("namespace") or "workspace"),
                        "key": str(fd.get("key") or ""),
                        "value": _json_load(fd.get("value_json"), {}),
                        "kind": str(fd.get("kind") or "env"),
                        "confidence": float(_conf_raw) if _conf_raw is not None else 0.8,
                        "status": str(fd.get("status") or "active"),
                        "author_session": au_sess,
                        "author_label": au_label,
                        "evidence_ref": str(fd.get("evidence_ref") or ""),
                        "supersedes_id": int(fd.get("supersedes_id") or 0),
                        "created_ts": fd.get("created_ts"),
                    }
                )

        bb_reviews: list[dict[str, Any]] = []
        if "reviews" in existing_tables:
            viewer_rev_aliases: set[str] = set(rev_candidates)
            roster_aliases_map: dict[str, set[str]] = {}
            roster_handles_map: dict[str, set[str]] = {}
            for rr_m in all_roster_rows:
                cs_r = str(rr_m["child_session"] or "").strip()
                tip_r = str(rr_m["tip_session_id"] or "").strip()
                sub_r = str(rr_m["subagent_id"] or "").strip() if "subagent_id" in roster_cols else ""
                rn_r = str(rr_m["role_name"] or "").strip()
                alias_grp = {x for x in (cs_r, tip_r, sub_r) if x}
                for x in alias_grp:
                    roster_aliases_map.setdefault(x, set()).update(alias_grp)
                    if rn_r:
                        roster_handles_map.setdefault(x, set()).add(rn_r)
                if any(cand in alias_grp for cand in rev_candidates):
                    viewer_rev_aliases.update(alias_grp)
            for cand_v in list(viewer_rev_aliases):
                canon_v = tip_to_canonical.get(cand_v, "")
                if canon_v:
                    viewer_rev_aliases.add(canon_v)
                    viewer_rev_aliases.update(roster_aliases_map.get(canon_v, set()))
            rev_cols_set = {str(c[1]) for c in conn.execute("PRAGMA table_info(reviews)").fetchall()}
            br_sel = "blind_round" if "blind_round" in rev_cols_set else "0 AS blind_round"
            for rr_v in conn.execute(
                f"SELECT id, scope_id, artifact_ref, author_session, author_name, rubric_json, reviewers_json, "
                f"quorum_json, blind, {br_sel}, round, max_rounds, state, votes_json, crs_json, created_ts, updated_ts "
                f"FROM reviews WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 50",
                target_scope_ids,
            ).fetchall():
                rd = dict(rr_v)
                au_sess = str(rd.get("author_session") or "")
                au_name = str(rd.get("author_name") or "")
                raw_votes = _json_load(rd.get("votes_json"), [])
                if not isinstance(raw_votes, list):
                    raw_votes = []
                raw_crs = _json_load(rd.get("crs_json"), [])
                if not isinstance(raw_crs, list):
                    raw_crs = []
                cur_round = int(rd.get("round") or 1)
                cur_round_votes = [v for v in raw_votes if isinstance(v, dict) and int(v.get("round") or 1) == cur_round]
                _blind_raw = rd.get("blind")
                is_blind = bool(int(_blind_raw) if _blind_raw is not None else 1)
                is_blind_round = bool(int(rd.get("blind_round") or 0))
                r_state = str(rd.get("state") or "open").lower()
                # Match _bus/reviews.py:237: blind_round unseals at round >= 2.
                is_sealed = is_blind and r_state == "open" and (not is_blind_round or cur_round < 2)
                vis_votes, vis_crs = _redact_sealed_review_data(
                    raw_votes,
                    raw_crs,
                    is_sealed=is_sealed,
                    viewer_aliases=viewer_rev_aliases,
                    review_author_session=au_sess,
                    session_aliases_map=roster_aliases_map,
                    session_handles_map=roster_handles_map,
                )
                bb_reviews.append(
                    {
                        "id": int(rd["id"]),
                        "scope_id": str(rd["scope_id"]),
                        "artifact_ref": str(rd.get("artifact_ref") or ""),
                        "author_session": au_sess,
                        "author_label": resolve_label(au_sess, au_name) if (au_sess or au_name) else "system",
                        "rubric": _json_load(rd.get("rubric_json"), []),
                        "reviewers": _json_load(rd.get("reviewers_json"), []),
                        "quorum": _json_load(rd.get("quorum_json"), {}),
                        "blind": is_blind,
                        "sealed": is_sealed,
                        "round": cur_round,
                        "max_rounds": int(rd.get("max_rounds") or 2),
                        "state": r_state,
                        "votes_count": len(cur_round_votes),
                        "votes": vis_votes,
                        "change_requests": vis_crs,
                        "created_ts": rd.get("created_ts"),
                        "updated_ts": rd.get("updated_ts"),
                    }
                )
        if sc_cache is not None:
            sc_cache["facts_reviews_slot"] = (fr_wm_key, (bb_facts, bb_reviews))

    bb_contracts: list[dict[str, Any]] = []
    for va_src_lbl, va_src in (("scope", va), ("root", root_va)):
        if not isinstance(va_src, dict):
            continue
        for c_fld, c_title in (
            ("constraints", "Constraints"),
            ("contracts", "Contracts"),
            ("acceptance", "Acceptance Criteria"),
            ("deliverables", "Deliverables"),
            ("non_goals", "Non-Goals"),
        ):
            val = va_src.get(c_fld)
            if val:
                txt = json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)
                key_dupe = f"{c_fld}:{txt}"
                if not any(c.get("_k") == key_dupe for c in bb_contracts):
                    bb_contracts.append(
                        {
                            "id": f"va-{va_src_lbl}-{c_fld}",
                            "title": c_title,
                            "body": txt,
                            "kind": "vision_anchor",
                            "source": va_src_lbl,
                            "author_label": root_label,
                            "seq": 0,
                            "scope_id": active_scope_id,
                            "ts": active_row.get("created_ts"),
                            "_k": key_dupe,
                        }
                    )
    for c_item in bb_contracts:
        c_item.pop("_k", None)

    pinned_src = list(timeline_messages)
    if extra_pins_cached:
        pinned_src.extend(extra_pins_cached)
    for pm in pinned_src:
        if pm.get("pinned"):
            bb_contracts.append(
                {
                    "id": f"pin-{pm['seq']}",
                    "title": f"Pinned by @{pm['sender_label']}",
                    "body": _clean_preview(pm["body"], 240),
                    "kind": "pinned_message",
                    "source": "board",
                    "author_label": pm["sender_label"],
                    "seq": pm["seq"],
                    "scope_id": pm["scope_id"],
                    "ts": pm.get("ts"),
                }
            )
    for ft in bb_facts:
        if ft["status"] == "active" and (ft["namespace"] == "contracts" or ft["kind"] == "contract"):
            val = ft["value"]
            val_txt = json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)
            bb_contracts.append(
                {
                    "id": f"fact-{ft['id']}",
                    "title": ft["key"],
                    "body": val_txt,
                    "kind": "fact_contract",
                    "source": "memory",
                    "author_label": ft["author_label"],
                    "seq": 0,
                    "scope_id": ft["scope_id"],
                    "ts": ft.get("created_ts"),
                }
            )

    steps_with_checks = {int(c["step_id"]) for c in check_items_raw if int(c.get("step_id") or 0) > 0}
    bb_check_items = list(check_items_raw[:50])
    for st_chk in steps:
        if st_chk.get("superseded"):
            continue
        if (st_chk.get("requires_verdict") or st_chk.get("evidence_cmd")) and int(st_chk["id"]) not in steps_with_checks:
            raw_s = str(st_chk.get("status") or "pending").lower()
            c_st = "passed" if raw_s == "done" else ("failed" if raw_s in ("failed", "blocked") else "pending")
            bb_check_items.append(
                {
                    "id": f"step-{st_chk['id']}",
                    "step_id": int(st_chk["id"]),
                    "scope_id": st_chk["scope_id"],
                    "name": st_chk["name"] or st_chk.get("friendly_role") or f"Task #{st_chk['id']}",
                    "kind": "gate",
                    "status": c_st,
                    "cmd": str(st_chk.get("evidence_cmd") or "")[:140],
                    "exit_code": None,
                    "producer_label": st_chk.get("assignee_label") or "",
                    "created_ts": st_chk.get("ended_ts") or st_chk.get("started_ts"),
                }
            )
    bb_checks = {
        "summary": {
            "total": len(bb_check_items),
            "passed": sum(1 for c in bb_check_items if c.get("status") == "passed"),
            "failed": sum(1 for c in bb_check_items if c.get("status") == "failed"),
            "pending": sum(1 for c in bb_check_items if c.get("status") in ("pending", "unknown")),
        },
        "items": bb_check_items[:50],
    }
    blackboard_payload = {
        "open_decisions": sorted([*human_escalations, *internal_escalations], key=lambda d: int(d.get("seq") or 0)),
        "resolved_decisions": sorted([r for r in escalations_resolved if r.get("resolved")], key=lambda d: int(d.get("seq") or 0)),
        "contracts": bb_contracts,
        "facts": bb_facts,
        "reviews": bb_reviews,
        "checks": bb_checks,
    }
    return {
        "bb_facts": bb_facts,
        "bb_reviews": bb_reviews,
        "bb_contracts": bb_contracts,
        "bb_checks": bb_checks,
        "blackboard_payload": blackboard_payload,
    }

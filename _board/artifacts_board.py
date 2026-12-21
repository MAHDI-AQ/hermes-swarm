"""Artifacts, board messages, claims/claim_history, and unified ADE Files & Locks slice builders."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from .room_auth import (
    FEED_LIMIT,
    _json_load,
    _short,
    _table_columns,
)
from .labels import (
    _DELIVERABLE_ARTIFACT_TYPES,
    _HASH_SUFFIX_RE,
    _PROOF_IMAGE_EXTS,
    _PROOF_LOG_EXTS,
    _PROOF_NAME_TOKEN_RE,
    _classify_artifact_presentation,
    _clean_artifact_name,
    _clean_claim_display_path,
    _clean_preview,
    _friendly_kind_label,
    _guess_mime_type,
    _infer_attachment_kind,
    _is_internal_scratch_claim,
    _is_sensitive_index_path,
    _normalized_artifact_stem,
    _slim_attachment_descriptor,
    _truncate_word_boundary,
    classify_artifact_tier,
    guess_mime_and_sha256,
)
from .steps_overview import (
    _SHELL_CD_PREFIX_RE,
    _extract_check_command,
    _humanize_check_name,
)

def _build_overview_claims_summary(
    claims: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    total_raw_evidence: int,
    *,
    max_deliverables: int = 12,
) -> dict[str, Any]:
    """Build compact ``overview.claims_summary`` with crisp counts + up to 12 short previews."""
    compact: list[dict[str, Any]] = []
    for d in deliverables[:max_deliverables]:
        raw_txt = str(d.get("body") or "")
        if not raw_txt and isinstance(d.get("meta"), dict):
            raw_txt = str((d["meta"]).get("summary") or "")
        compact.append(
            {
                "id": d["id"],
                "artifact_id": d["artifact_id"],
                "scope_id": d["scope_id"],
                "scope_label": d.get("scope_label") or "",
                "step_id": int(d.get("step_id") or 0),
                "name": d.get("name") or "",
                "type": d.get("type") or "",
                "kind": d.get("kind") or "file",
                "category": d.get("category") or "diff",
                "tier": d.get("tier") or classify_artifact_tier(d),
                "friendly_kind": d.get("friendly_kind") or "",
                "producer_label": d.get("producer_label") or "",
                "sha256": d.get("sha256") or "",
                "bytes": int(d.get("bytes") or 0),
                "path": d.get("path") or "",
                "uri": d.get("uri") or "",
                "summary": _clean_preview(raw_txt, 160),
                "created_ts": d.get("created_ts"),
            }
        )
    return {
        "active": claims,
        "active_count": len(claims),
        "deliverables": compact,
        "deliverables_count": len(deliverables),
        "deliverables_truncated": len(deliverables) > max_deliverables,
        "raw_evidence_count": int(total_raw_evidence),
    }


def _trim_artifacts_for_payload(
    artifacts: list[dict[str, Any]],
    *,
    max_evidence: int = 30,
) -> list[dict[str, Any]]:
    """Cap raw ``evidence`` rows cleanly at ``max_evidence`` while keeping 100% of deliverables/images/verdicts."""
    out: list[dict[str, Any]] = []
    ev_kept = 0
    for art in artifacts:
        if str(art.get("type") or "").strip().lower() == "evidence":
            if ev_kept >= max_evidence:
                continue
            ev_kept += 1
        out.append(art)
    return out


def _build_artifacts_slice(
    conn: Any,
    *,
    wm: dict[str, Any],
    sc_cache: dict[str, Any] | None,
    art_cols: set[str],
    target_scope_ids: list[str],
    target_marks: str,
    scope_map: dict[str, dict[str, Any]],
    root_scope: dict[str, Any],
    role_label_by_session: dict[str, str],
    tip_to_canonical: dict[str, str],
    lookup_lock_holder: Any,
    ann_counts_by_art: dict[int, int],
) -> dict[str, Any]:
    """Build artifacts, verdicts, checks, and deliverable/evidence counters (cached by watermarks)."""
    # Artifacts for target_scope_ids (cached by (scopes, roster, claims, artifacts) watermarks)
    art_wm_key = (wm["scopes"], wm["roster"], wm["claims"], wm["artifacts"])
    art_slot = sc_cache.get("artifacts_slot") if sc_cache is not None else None
    art_cache_hit = bool(art_slot is not None and art_slot[0] == art_wm_key)
    if art_cache_hit and art_slot is not None:
        (
            artifacts,
            artifacts_by_message_id,
            evidence_steps,
            verdict_steps,
            check_items_raw,
            checks_by_producer,
            deliverables_by_producer,
            research_notes_by_producer,
            total_research_notes,
            verdict_outcomes_by_producer,
            verdicts_list,
            latest_verdict_by_step,
            files_prose_map,
            failed_verdicts_total,
            deliverable_cnt_by_step,
            raw_ev_cnt_by_step,
            total_raw_evidence,
        ) = art_slot[1]
        artifact_rows: list[Any] = []
        seen_check_keys: set[tuple[str, str, str]] = set()
        dedup_art_idx: dict[tuple[Any, ...], tuple[int, tuple[int, int, int, int, int]]] = {}
        dedup_desc_by_idx: dict[int, dict[str, Any] | None] = {}
        ev_included = 0
    else:
        art_mime_col = "mime_type" if "mime_type" in art_cols else "'' AS mime_type"
        art_byte_col = "byte_size" if "byte_size" in art_cols else "0 AS byte_size"
        art_sha_col = "sha256" if "sha256" in art_cols else "'' AS sha256"
        art_uri_col = "uri" if "uri" in art_cols else "'' AS uri"
        art_mid_col = "message_id" if "message_id" in art_cols else "0 AS message_id"
        art_ver_col = "version" if "version" in art_cols else "1 AS version"
        artifact_rows = conn.execute(
            f"SELECT id, scope_id, step_id, attempt, name, type, "
            f"SUBSTR(COALESCE(body,''), 1, 8193) AS body_prefix, "
            f"LENGTH(COALESCE(body,'')) AS body_len, meta_json, "
            f"git_tree_sha, producer_session, created_ts, "
            f"{art_mime_col}, {art_byte_col}, {art_sha_col}, {art_uri_col}, {art_mid_col}, {art_ver_col} "
            f"FROM artifacts WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 400",
            target_scope_ids,
        ).fetchall()
        deliverable_cnt_by_step = {}
        raw_ev_cnt_by_step = {}
        total_raw_evidence = 0
        for ar_cnt_row in conn.execute(
            f"SELECT step_id, type, COUNT(*) FROM artifacts WHERE scope_id IN ({target_marks}) GROUP BY step_id, type",
            target_scope_ids,
        ):
            st_id_k = int(ar_cnt_row[0] or 0)
            a_type_k = str(ar_cnt_row[1] or "")
            cnt_k = int(ar_cnt_row[2] or 0)
            if a_type_k == "evidence":
                total_raw_evidence += cnt_k
                raw_ev_cnt_by_step[st_id_k] = raw_ev_cnt_by_step.get(st_id_k, 0) + cnt_k
            elif a_type_k in _DELIVERABLE_ARTIFACT_TYPES:
                deliverable_cnt_by_step[st_id_k] = deliverable_cnt_by_step.get(st_id_k, 0) + cnt_k
        artifacts = []
        artifacts_by_message_id = {}
        evidence_steps = set()
        verdict_steps = set()
        check_items_raw = []
        checks_by_producer = {}
        deliverables_by_producer = {}
        research_notes_by_producer = {}
        total_research_notes = 0
        verdict_outcomes_by_producer = {}
        verdicts_list = []
        latest_verdict_by_step = {}
        files_prose_map = {}
        failed_verdicts_total = 0
        seen_check_keys = set()
        dedup_art_idx = {}
        dedup_desc_by_idx = {}
        ev_included = 0
    for ar in artifact_rows:
        ad = dict(ar)
        art_id = int(ad["id"])
        stype = str(ad.get("type") or "")
        st_id = int(ad.get("step_id") or 0)
        if stype in ("evidence", "delta") and st_id:
            evidence_steps.add(st_id)
        if stype == "verdict" and st_id:
            verdict_steps.add(st_id)
        raw_meta = ad.get("meta_json")
        parsed_meta = _json_load(raw_meta, {})
        meta_dict = parsed_meta if isinstance(parsed_meta, dict) else {}
        mime_val = str(ad.get("mime_type") or meta_dict.get("mime") or meta_dict.get("mime_type") or "").strip()[:96]
        byte_sz = int(ad.get("byte_size") or meta_dict.get("bytes") or meta_dict.get("byte_size") or ad.get("body_len") or 0)
        sha_val = str(ad.get("sha256") or meta_dict.get("sha256") or "").strip()[:64]
        uri_val = str(ad.get("uri") or meta_dict.get("uri") or meta_dict.get("url") or "").strip()[:300]
        path_val = str(meta_dict.get("path") or meta_dict.get("file_path") or "").strip()[:300]
        caption_val = _clean_preview(str(meta_dict.get("caption") or meta_dict.get("alt") or ""), 160)
        msg_id_val = int(ad.get("message_id") or meta_dict.get("message_id") or 0)
        ver_val = int(ad.get("version") or meta_dict.get("version") or 1)
        raw_art_name = str(ad.get("name") or "")
        art_name = _clean_artifact_name(raw_art_name, path_val, art_id)
        if not mime_val:
            mime_val = _guess_mime_type(path_val or art_name)
        norm_stem = _normalized_artifact_stem(art_name, path_val)
        att_kind = _infer_attachment_kind(mime=mime_val, raw_kind=stype, name=art_name, uri=uri_val, path=path_val)
        body_prefix = str(ad.get("body_prefix") or "")
        body_len = int(ad.get("body_len") or len(body_prefix))
        eff_att_kind, art_category, art_friendly_kind, is_prose_note = _classify_artifact_presentation(
            raw_type=stype,
            att_kind=att_kind,
            name=art_name,
            path=path_val,
            mime=mime_val,
            body_prefix=body_prefix,
        )
        prod_sess = str(ad.get("producer_session") or "")
        prod_label = role_label_by_session.get(prod_sess, _short(prod_sess))
        desc = _slim_attachment_descriptor(
            {
                "artifact_id": art_id,
                "kind": eff_att_kind,
                "name": art_name,
                "mime": mime_val,
                "sha256": sha_val,
                "bytes": byte_sz,
                "path": path_val,
                "uri": uri_val,
                "caption": caption_val,
            },
            fallback_id=art_id,
        )

        ad_scope_id = str(ad["scope_id"])
        ad_scope = scope_map.get(ad_scope_id) or root_scope
        is_compact_ev = bool(stype == "evidence" and ev_included >= 20)
        if stype == "evidence":
            ev_included += 1
        body_limit = 0 if is_compact_ev else (200 if stype == "evidence" else 400)
        meta_str_limit = 120 if stype == "evidence" else 240
        body_display = _truncate_word_boundary(body_prefix, body_limit) if body_limit > 0 else ""
        if is_prose_note and not is_compact_ev:
            files_prose_body = _truncate_word_boundary(body_prefix, 8192)
            files_prose_map[art_id] = (files_prose_body, body_len > 8192)
        if isinstance(parsed_meta, dict):
            meta_val: Any = {}
            for k, v in parsed_meta.items():
                if len(meta_val) >= 8 and k not in ("cmd", "command", "exit_code", "returncode", "verdict", "git_tree_sha", "summary"):
                    meta_val["truncated"] = True
                    continue
                if isinstance(v, str) and len(v) > meta_str_limit:
                    meta_val[k] = v[:meta_str_limit] + "…"
                    meta_val["truncated"] = True
                elif isinstance(v, (dict, list)) and len(json.dumps(v, default=str)) > meta_str_limit:
                    meta_val["truncated"] = True
                else:
                    meta_val[k] = v
        else:
            meta_val = parsed_meta if not isinstance(parsed_meta, str) or len(parsed_meta) <= meta_str_limit else parsed_meta[:meta_str_limit]

        lock_h = lookup_lock_holder(path_val, uri_val, art_name)
        ann_cnt = int(ann_counts_by_art.get(art_id, 0))
        art_tier = classify_artifact_tier(
            stype,
            name=art_name,
            path=path_val,
            mime=mime_val,
            kind=eff_att_kind,
            body_len=body_len,
            meta=meta_dict,
        )
        entry = {
            "id": art_id,
            "artifact_id": art_id,
            "scope_id": ad_scope_id,
            "scope_label": ad_scope["label"],
            "step_id": st_id,
            "attempt": int(ad.get("attempt") or 1),
            "version": ver_val,
            "name": art_name,
            "type": stype,
            "kind": eff_att_kind,
            "category": art_category,
            "tier": art_tier,
            "friendly_kind": art_friendly_kind,
            "mime": mime_val,
            "bytes": byte_sz,
            "byte_size": byte_sz,
            "sha256": sha_val,
            "uri": uri_val,
            "path": path_val,
            "caption": caption_val,
            "message_id": msg_id_val,
            "body": body_display,
            "body_len": body_len,
            "truncated": (body_len > body_limit) if body_limit > 0 else (body_len > 0),
            "meta": meta_val,
            "git_tree_sha": str(ad.get("git_tree_sha") or ""),
            "producer_session": prod_sess,
            "producer_label": prod_label,
            "lock_holder": lock_h,
            "annotations_count": ann_cnt,
            "created_ts": ad.get("created_ts"),
        }

        dedup_desc = desc
        chk_cmd_pre = _extract_check_command(meta_dict, body_prefix) if stype in ("evidence", "verdict") else ""
        if sha_val and norm_stem:
            dkey: tuple[Any, ...] = ("sha", sha_val.lower(), norm_stem)
        elif stype == "evidence":
            norm_ev_key = re.sub(r"\s+", " ", (chk_cmd_pre or body_prefix.strip())).lower()[:300]
            dkey = ("ev", ad_scope_id, raw_art_name.strip().lower(), norm_ev_key)
        else:
            norm_body_key = re.sub(r"\s+", " ", body_prefix.strip())[:300]
            dkey = ("inline", ad_scope_id, stype, raw_art_name.strip().lower(), norm_body_key)
        rank_score = (
            1 if stype != "evidence" else 0,
            1 if "." in os.path.basename(art_name) else 0,
            1 if not _HASH_SUFFIX_RE.search(raw_art_name) else 0,
            ver_val,
            art_id,
        )
        if dkey in dedup_art_idx:
            prev_idx, prev_rank = dedup_art_idx[dkey]
            prev_entry = artifacts[prev_idx]
            if rank_score > prev_rank:
                for keep_fld in ("path", "uri", "caption", "lock_holder"):
                    if not entry.get(keep_fld) and prev_entry.get(keep_fld):
                        entry[keep_fld] = prev_entry[keep_fld]
                entry["annotations_count"] = max(ann_cnt, int(prev_entry.get("annotations_count") or 0))
                artifacts[prev_idx] = entry
                dedup_art_idx[dkey] = (prev_idx, rank_score)
                dedup_desc = desc
                dedup_desc_by_idx[prev_idx] = desc
            else:
                for keep_fld in ("path", "uri", "caption", "lock_holder"):
                    if not prev_entry.get(keep_fld) and entry.get(keep_fld):
                        prev_entry[keep_fld] = entry[keep_fld]
                prev_entry["annotations_count"] = max(ann_cnt, int(prev_entry.get("annotations_count") or 0))
                dedup_desc = dedup_desc_by_idx.get(prev_idx) or desc
            if msg_id_val > 0 and dedup_desc is not None and stype != "evidence":
                artifacts_by_message_id.setdefault(msg_id_val, []).append(dedup_desc)
            continue
        dedup_art_idx[dkey] = (len(artifacts), rank_score)
        dedup_desc_by_idx[len(artifacts)] = desc

        if stype in ("evidence", "verdict"):
            exit_c = meta_dict.get("exit_code") if meta_dict.get("exit_code") is not None else meta_dict.get("returncode")
            vrd_s = str(meta_dict.get("verdict") or "").strip().upper()
            vd_meta_pre = meta_dict.get("verdict_data") if isinstance(meta_dict.get("verdict_data"), dict) else {}
            if not vrd_s and vd_meta_pre:
                vrd_s = str(vd_meta_pre.get("verdict") or vd_meta_pre.get("outcome") or "").strip().upper()
            if stype == "evidence":
                chk_status = "passed" if str(exit_c) == "0" else ("failed" if exit_c is not None else "unknown")
            elif vrd_s:
                # EL-12: trust exact canonical verdict enum strictly; never let body prose override FAIL.
                chk_status = "passed" if vrd_s == "PASS" else "failed"
            else:
                body_up = body_prefix.strip().upper()
                first_line_up = body_up.splitlines()[0].strip() if body_up else ""
                m_vrd = re.match(r"^(?:VERDICT\s*:\s*)?(PASS|FAIL)(?:\s|$|[:.,;—–-])", first_line_up)
                chk_status = (
                    "passed"
                    if (m_vrd and m_vrd.group(1) == "PASS" and not re.search(r"\bFAIL(?:ED|S|URE)?\b", first_line_up))
                    else "failed"
                )
            chk_cmd = chk_cmd_pre
            chk_cmd_display = (_SHELL_CD_PREFIX_RE.sub("", chk_cmd).strip() or chk_cmd)[:140]
            chk_label = _humanize_check_name(art_name, chk_cmd, stype)
            norm_chk_key = re.sub(r"\s+", " ", (chk_cmd or chk_label).strip().lower())
            chk_dedup_key = (
                (ad_scope_id, stype, st_id, norm_chk_key)
                if stype == "verdict"
                else (ad_scope_id, stype, norm_chk_key)
            )
            if chk_dedup_key not in seen_check_keys:
                seen_check_keys.add(chk_dedup_key)
                canon_prod_c = tip_to_canonical.get(prod_sess, prod_sess)
                if canon_prod_c:
                    cbp = checks_by_producer.setdefault(canon_prod_c, {"passed": 0, "failed": 0})
                    if chk_status == "passed":
                        cbp["passed"] += 1
                    elif chk_status == "failed":
                        cbp["failed"] += 1
                    if stype == "verdict":
                        vop = verdict_outcomes_by_producer.setdefault(canon_prod_c, {"passed": 0, "failed": 0})
                        if chk_status == "passed":
                            vop["passed"] += 1
                        elif chk_status == "failed":
                            vop["failed"] += 1
                if stype == "verdict" and chk_status == "failed":
                    failed_verdicts_total += 1
                if stype == "verdict":
                    vd_cand = meta_dict.get("verdict_data")
                    vd_raw: dict[str, Any] = vd_cand if isinstance(vd_cand, dict) else {}
                    checks_raw = meta_dict.get("checks") if isinstance(meta_dict.get("checks"), list) else vd_raw.get("checks")
                    ev_refs_raw = meta_dict.get("evidence_refs")
                    passed_c_raw = vd_raw.get("passed_checks")
                    failed_c_raw = vd_raw.get("failed_checks")
                    blockers_raw = vd_raw.get("blockers")
                    verdict_entry = {
                        "id": art_id,
                        "artifact_id": art_id,
                        "scope_id": ad_scope_id,
                        "step_id": st_id,
                        "attempt": int(ad.get("attempt") or 1),
                        "verdict": vrd_s or ("PASS" if chk_status == "passed" else "FAIL"),
                        "status": chk_status,
                        "producer_session": prod_sess,
                        "producer_label": prod_label,
                        "evidence_refs": list(ev_refs_raw)[:12] if isinstance(ev_refs_raw, list) else [],
                        "verdict_data": vd_raw,
                        "passed_checks": list(passed_c_raw)[:16] if isinstance(passed_c_raw, list) else [],
                        "failed_checks": list(failed_c_raw)[:16] if isinstance(failed_c_raw, list) else [],
                        "falsifier": _clean_preview(str(vd_raw.get("falsifier") or meta_dict.get("falsifier") or ""), 240),
                        "blockers": list(blockers_raw)[:12] if isinstance(blockers_raw, list) else [],
                        "checks": list(checks_raw)[:16] if isinstance(checks_raw, list) else [],
                        "summary": _clean_preview(body_prefix, 240),
                        "created_ts": ad.get("created_ts"),
                    }
                    verdicts_list.append(verdict_entry)
                    if st_id > 0 and st_id not in latest_verdict_by_step:
                        latest_verdict_by_step[st_id] = verdict_entry
                check_items_raw.append(
                    {
                        "id": art_id,
                        "step_id": st_id,
                        "scope_id": ad_scope_id,
                        "name": chk_label,
                        "kind": stype,
                        "status": chk_status,
                        "cmd": chk_cmd_display,
                        "exit_code": exit_c,
                        "producer_label": prod_label,
                        "created_ts": ad.get("created_ts"),
                    }
                )

        if msg_id_val > 0 and dedup_desc is not None and stype != "evidence":
            artifacts_by_message_id.setdefault(msg_id_val, []).append(dedup_desc)
        if art_tier in ("deliverable", "proof") and stype != "evidence":
            canon_prod_d = tip_to_canonical.get(prod_sess, prod_sess)
            if canon_prod_d:
                deliverables_by_producer[canon_prod_d] = deliverables_by_producer.get(canon_prod_d, 0) + 1
        if stype.strip().lower() in ("note", "research", "plan", "context_pack"):
            total_research_notes += 1
            canon_prod_rn = tip_to_canonical.get(prod_sess, prod_sess)
            if canon_prod_rn:
                research_notes_by_producer[canon_prod_rn] = research_notes_by_producer.get(canon_prod_rn, 0) + 1
        artifacts.append(entry)
    if not art_cache_hit and sc_cache is not None:
        sc_cache["artifacts_slot"] = (
            art_wm_key,
            (
                artifacts,
                artifacts_by_message_id,
                evidence_steps,
                verdict_steps,
                check_items_raw,
                checks_by_producer,
                deliverables_by_producer,
                research_notes_by_producer,
                total_research_notes,
                verdict_outcomes_by_producer,
                verdicts_list,
                latest_verdict_by_step,
                files_prose_map,
                failed_verdicts_total,
                deliverable_cnt_by_step,
                raw_ev_cnt_by_step,
                total_raw_evidence,
            ),
        )
    return {
        "artifacts": artifacts,
        "artifacts_by_message_id": artifacts_by_message_id,
        "evidence_steps": evidence_steps,
        "verdict_steps": verdict_steps,
        "check_items_raw": check_items_raw,
        "checks_by_producer": checks_by_producer,
        "deliverables_by_producer": deliverables_by_producer,
        "research_notes_by_producer": research_notes_by_producer,
        "total_research_notes": total_research_notes,
        "verdict_outcomes_by_producer": verdict_outcomes_by_producer,
        "verdicts_list": verdicts_list,
        "latest_verdict_by_step": latest_verdict_by_step,
        "files_prose_map": files_prose_map,
        "failed_verdicts_total": failed_verdicts_total,
        "deliverable_cnt_by_step": deliverable_cnt_by_step,
        "raw_ev_cnt_by_step": raw_ev_cnt_by_step,
        "total_raw_evidence": total_raw_evidence,
    }


def _build_messages_slice(
    conn: Any,
    *,
    wm: dict[str, Any],
    sc_cache: dict[str, Any] | None,
    msg_cols: set[str],
    target_scope_ids: list[str],
    target_marks: str,
    scope_map: dict[str, dict[str, Any]],
    root_scope: dict[str, Any],
    bseq_by_id: dict[int, int],
    resolve_identity: Any,
    artifacts_by_message_id: dict[int, list[dict[str, Any]]],
    eff_board_before: int,
    eff_board_limit: int,
) -> dict[str, Any]:
    """Build paginated board messages, timeline context, escalations, and pinned messages."""
    # Messages for target_scope_ids (cached by (scopes, roster, artifacts, messages, pagination))
    aud_col = "audience" if "audience" in msg_cols else "'' AS audience"
    res_ts_col = "resolved_ts" if "resolved_ts" in msg_cols else "NULL AS resolved_ts"
    res_by_col = "resolved_by" if "resolved_by" in msg_cols else "'' AS resolved_by"
    att_col = "attachments_json" if "attachments_json" in msg_cols else "'[]' AS attachments_json"
    reply_col = "reply_to" if "reply_to" in msg_cols else "0 AS reply_to"
    thread_col = "thread_id" if "thread_id" in msg_cols else "'' AS thread_id"
    urg_col = "urgency" if "urgency" in msg_cols else "'normal' AS urgency"
    pin_col = "pinned" if "pinned" in msg_cols else "0 AS pinned"
    thread_kind_col = "thread_kind" if "thread_kind" in msg_cols else "'' AS thread_kind"
    mentions_col = "mentions_json" if "mentions_json" in msg_cols else "'[]' AS mentions_json"
    cc_col = "cc_mentions_json" if "cc_mentions_json" in msg_cols else "'[]' AS cc_mentions_json"
    read_by_col = "read_by_json" if "read_by_json" in msg_cols else "'{}' AS read_by_json"
    acted_by_col = "acted_by_json" if "acted_by_json" in msg_cols else "'{}' AS acted_by_json"
    msg_select_cols = (
        f"id, scope_id, sender_session, sender_name, kind, body, to_session, channel, "
        f"verdict_of_step, verdict_of_attempt, steer_delivered_ts, ts, "
        f"{aud_col}, {res_ts_col}, {res_by_col}, {att_col}, {reply_col}, {thread_col}, {urg_col}, {pin_col}, "
        f"{thread_kind_col}, {mentions_col}, {cc_col}, {read_by_col}, {acted_by_col}"
    )
    try:
        has_reactions_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_reactions' LIMIT 1"
        ).fetchone() is not None
    except Exception:
        has_reactions_tbl = False
    _REACTION_KINDS = ("ack", "eyes", "approved", "veto", "hold")
    _REACTION_ACTED = frozenset({"approved", "veto", "hold"})
    _DELIVERY_BADGES = {"posted": "Posted", "delivered": "Delivered", "acted": "Acted"}

    def _reactions_for_rows(rows_desc: list[Any]) -> dict[int, list[dict[str, Any]]]:
        out: dict[int, list[dict[str, Any]]] = {}
        if not has_reactions_tbl:
            return out
        ids = sorted({int(r["id"]) for r in rows_desc if r["id"]})
        for start in range(0, len(ids), 200):
            chunk = ids[start : start + 200]
            marks = ",".join("?" * len(chunk))
            try:
                rr_rows = conn.execute(
                    f"SELECT message_id, reaction, actor_session, actor_name, ts FROM message_reactions "
                    f"WHERE message_id IN ({marks}) ORDER BY id ASC",
                    chunk,
                ).fetchall()
            except Exception:
                rr_rows = []
            for rr in rr_rows:
                out.setdefault(int(rr["message_id"]), []).append(
                    {
                        "message_id": int(rr["message_id"]),
                        "reaction": str(rr["reaction"] or ""),
                        "actor_session": str(rr["actor_session"] or ""),
                        "actor_name": str(rr["actor_name"] or ""),
                        "ts": rr["ts"],
                    }
                )
        return out

    def _huddles_for_rows(rows_desc: list[Any]) -> dict[tuple[str, str], dict[str, Any]]:
        out: dict[tuple[str, str], dict[str, Any]] = {}
        keys_by_scope: dict[str, set[str]] = {}
        for rr in rows_desc:
            if str(rr["thread_kind"] or "").strip().lower() != "huddle":
                continue
            tid = str(rr["thread_id"] or "").strip()
            if tid:
                keys_by_scope.setdefault(str(rr["scope_id"]), set()).add(tid)
        for sid, tid_set in keys_by_scope.items():
            tid_list = sorted(tid_set)
            marks = ",".join("?" * len(tid_list))
            try:
                cnt_rows = conn.execute(
                    f"SELECT thread_id, COUNT(*) AS n FROM messages WHERE scope_id=? AND thread_id IN ({marks}) GROUP BY thread_id",
                    (sid, *tid_list),
                ).fetchall()
            except Exception:
                cnt_rows = []
            for cr in cnt_rows:
                tid = str(cr["thread_id"] or "")
                turns = int(cr["n"] or 0)
                cap = 4
                try:
                    kv_row = conn.execute(
                        "SELECT value_json FROM runtime_kv WHERE scope_id=? AND key=?",
                        (sid, f"huddle:{tid}"),
                    ).fetchone()
                    if kv_row is not None:
                        kv_data = _json_load(kv_row["value_json"], {})
                        if isinstance(kv_data, dict) and "max_turns" in kv_data:
                            cap = max(0, int(kv_data.get("max_turns") or 0))
                except Exception:
                    pass
                out[(sid, tid)] = {
                    "turns": turns,
                    "max_turns": cap,
                    "remaining": (None if cap <= 0 else max(0, cap - turns)),
                    "unlimited": cap <= 0,
                    "full": bool(cap > 0 and turns >= cap),
                }
        return out

    def _hydrate_msg_rows(rows_desc: list[Any]) -> tuple[list[dict[str, Any]], int]:
        out_msgs: list[dict[str, Any]] = []
        max_bseq = 0
        reactions_by_mid = _reactions_for_rows(rows_desc)
        huddles_by_key = _huddles_for_rows(rows_desc)
        for mr in reversed(rows_desc):
            md = dict(mr)
            raw_mid = int(md["id"])
            bseq = bseq_by_id.get(raw_mid, raw_mid)
            if bseq > max_bseq:
                max_bseq = bseq
            m_scope_id = str(md["scope_id"])
            m_scope = scope_map.get(m_scope_id) or root_scope
            ss = str(md.get("sender_session") or "")
            sn = str(md.get("sender_name") or "")
            canon_sender_id, sender_label = resolve_identity(ss, sn)
            to_s = md.get("to_session")
            canon_to_id, to_label = resolve_identity(str(to_s)) if to_s else ("", None)
            parsed_atts_raw = _json_load(md.get("attachments_json"), [])
            msg_atts: list[dict[str, Any]] = []
            att_idx_by_key: dict[tuple[Any, ...], int] = {}

            def _append_or_merge_att(desc: dict[str, Any]) -> None:
                keys: list[tuple[Any, ...]] = []
                if int(desc.get("artifact_id") or 0) > 0:
                    keys.append(("id", int(desc["artifact_id"])))
                if desc.get("sha256"):
                    keys.append(("sha", str(desc["sha256"]).lower()))
                keys.append(("ref", str(desc.get("uri") or ""), str(desc.get("path") or ""), str(desc.get("name") or "")))
                for k in keys:
                    if k in att_idx_by_key:
                        existing = msg_atts[att_idx_by_key[k]]
                        for fld in ("artifact_id", "mime", "sha256", "bytes", "path", "uri", "caption", "name"):
                            if not existing.get(fld) and desc.get(fld):
                                existing[fld] = desc[fld]
                        for mk in keys:
                            att_idx_by_key.setdefault(mk, att_idx_by_key[k])
                        return
                idx = len(msg_atts)
                msg_atts.append(desc)
                for k in keys:
                    att_idx_by_key[k] = idx

            if isinstance(parsed_atts_raw, list):
                for ra in parsed_atts_raw:
                    desc = _slim_attachment_descriptor(ra)
                    if desc is not None:
                        _append_or_merge_att(desc)
            for adesc in artifacts_by_message_id.get(raw_mid, ()):
                _append_or_merge_att(dict(adesc))
            b_mentions = _json_load(md.get("mentions_json"), [])
            b_cc = _json_load(md.get("cc_mentions_json"), [])
            b_read_by = _json_load(md.get("read_by_json"), {})
            b_acted_by = _json_load(md.get("acted_by_json"), {})
            if not isinstance(b_mentions, list):
                b_mentions = []
            if not isinstance(b_cc, list):
                b_cc = []
            if not isinstance(b_read_by, dict):
                b_read_by = {}
            if not isinstance(b_acted_by, dict):
                b_acted_by = {}
            b_reactions = reactions_by_mid.get(raw_mid, [])
            b_rcounts = {k: 0 for k in _REACTION_KINDS}
            for rr in b_reactions:
                rk = str(rr.get("reaction") or "").lower()
                if rk in b_rcounts:
                    b_rcounts[rk] += 1
            _reacted_kinds = {str(rr.get("reaction") or "").lower() for rr in b_reactions}
            if b_acted_by or md.get("resolved_ts") or (_reacted_kinds & _REACTION_ACTED):
                b_delivery = "acted"
            elif b_read_by or md.get("steer_delivered_ts") or b_reactions:
                b_delivery = "delivered"
            else:
                b_delivery = "posted"
            b_thread_kind = str(md.get("thread_kind") or "")
            b_thread_id = str(md.get("thread_id") or "")
            b_huddle = (
                huddles_by_key.get((m_scope_id, b_thread_id))
                if b_thread_kind.strip().lower() == "huddle" and b_thread_id
                else None
            )
            out_msgs.append(
                {
                    "seq": bseq,
                    "db_id": raw_mid,
                    "scope_id": m_scope_id,
                    "scope_label": m_scope["label"],
                    "scope_depth": int(m_scope.get("depth") or 0),
                    "sender": sender_label,
                    "sender_session": ss,
                    "sender_canonical": canon_sender_id,
                    "sender_name": sender_label,
                    "sender_role": sender_label,
                    "sender_label": sender_label,
                    "kind": str(md.get("kind") or "info"),
                    "body": str(md.get("body") or ""),
                    "to": to_s,
                    "to_session": to_s,
                    "to_canonical": canon_to_id or None,
                    "to_label": to_label,
                    "channel": str(md.get("channel") or "main"),
                    "verdict_of_step": int(md.get("verdict_of_step") or 0),
                    "verdict_of_attempt": int(md.get("verdict_of_attempt") or 0),
                    "steer_delivered_ts": md.get("steer_delivered_ts"),
                    "ts": md.get("ts"),
                    "audience": str(md.get("audience") or "").strip().lower(),
                    "resolved_ts": md.get("resolved_ts"),
                    "resolved_by": str(md.get("resolved_by") or ""),
                    "attachments": msg_atts,
                    "reply_to": int(md.get("reply_to") or 0),
                    "thread_id": b_thread_id,
                    "thread_kind": b_thread_kind,
                    "huddle": b_huddle,
                    "huddle_status": b_huddle,
                    "huddle_max_turns": int(b_huddle["max_turns"]) if b_huddle else 0,
                    "mentions": b_mentions,
                    "cc_mentions": b_cc,
                    "read_by": b_read_by,
                    "acted_by": b_acted_by,
                    "reactions": b_reactions,
                    "reaction_counts": b_rcounts,
                    "delivery_state": b_delivery,
                    "delivery_badge": _DELIVERY_BADGES.get(b_delivery, "Posted"),
                    "delivery": {"state": b_delivery, "badge": _DELIVERY_BADGES.get(b_delivery, "Posted")},
                    "urgency": str(md.get("urgency") or "normal").strip().lower() or "normal",
                    "pinned": bool(md.get("pinned")),
                }
            )
        return out_msgs, max_bseq

    msgs_wm_key = (wm["scopes"], wm["roster"], wm["artifacts"], wm["messages"], eff_board_before, eff_board_limit)
    msgs_slot = sc_cache.get("messages_slot") if sc_cache is not None else None
    if msgs_slot is not None and msgs_slot[0] == msgs_wm_key:
        (
            total_messages,
            scope_msg_max,
            scope_bseq_max,
            board_has_older,
            board_oldest_id,
            c_messages,
            c_timeline_messages,
            c_esc_messages,
            ctx_msg_count,
            c_extra_pins,
        ) = msgs_slot[1]
        messages = [dict(m) for m in c_messages]
        timeline_messages = messages if (c_timeline_messages is c_messages) else [dict(m) for m in c_timeline_messages]
        esc_messages = list(timeline_messages) if (c_esc_messages is c_timeline_messages) else [dict(m) for m in c_esc_messages]
        extra_pins_cached = list(c_extra_pins)
    else:
        tot_row = conn.execute(
            f"SELECT COUNT(*), COALESCE(MAX(id), 0) FROM messages WHERE scope_id IN ({target_marks})",
            target_scope_ids,
        ).fetchone()
        total_messages = int(tot_row[0] or 0) if tot_row else 0
        scope_msg_max = int(tot_row[1] or 0) if tot_row else 0
        if eff_board_before > 0:
            raw_msg_page = conn.execute(
                f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) AND id<? ORDER BY id DESC LIMIT ?",
                (*target_scope_ids, eff_board_before, eff_board_limit + 1),
            ).fetchall()
        else:
            raw_msg_page = conn.execute(
                f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT ?",
                (*target_scope_ids, eff_board_limit + 1),
            ).fetchall()
        board_has_older = len(raw_msg_page) > eff_board_limit
        msg_rows = list(raw_msg_page[:eff_board_limit])
        messages, page_bseq_max = _hydrate_msg_rows(msg_rows)
        board_oldest_id = int(messages[0]["db_id"]) if messages else 0
        scope_bseq_max = max(
            int(bseq_by_id.get(scope_msg_max, scope_msg_max) if scope_msg_max > 0 else 0),
            page_bseq_max,
        )
        if eff_board_before == 0 and not board_has_older:
            ctx_msg_count = len(msg_rows)
            timeline_messages = messages
        else:
            ctx_msg_rows = conn.execute(
                f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT ?",
                (*target_scope_ids, FEED_LIMIT),
            ).fetchall()
            ctx_msg_count = len(ctx_msg_rows)
            timeline_messages, ctx_bseq_max = _hydrate_msg_rows(ctx_msg_rows)
            scope_bseq_max = max(scope_bseq_max, ctx_bseq_max)
        esc_messages = list(timeline_messages)
        seen_ctx_ids = {int(m["db_id"]) for m in timeline_messages}
        unresolved_cond = "AND resolved_ts IS NULL " if "resolved_ts" in msg_cols else ""
        extra_esc_rows = conn.execute(
            f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) "
            f"AND kind='need_decision' {unresolved_cond}ORDER BY id ASC",
            target_scope_ids,
        ).fetchall()
        missing_esc_rows = [r for r in extra_esc_rows if int(r["id"]) not in seen_ctx_ids]
        if missing_esc_rows:
            extra_esc_msgs, _ = _hydrate_msg_rows(list(reversed(missing_esc_rows)))
            esc_messages = sorted([*extra_esc_msgs, *timeline_messages], key=lambda m: int(m["db_id"]))
        extra_pins_cached = []
        if total_messages > FEED_LIMIT and "pinned" in msg_cols:
            seen_pin_ids = {int(m["db_id"]) for m in timeline_messages}
            extra_pin_rows = conn.execute(
                f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) AND COALESCE(pinned,0)!=0 ORDER BY id DESC LIMIT 50",
                target_scope_ids,
            ).fetchall()
            missing_pin_rows = [r for r in extra_pin_rows if int(r["id"]) not in seen_pin_ids]
            if missing_pin_rows:
                extra_pins_cached, _ = _hydrate_msg_rows(missing_pin_rows)
        if sc_cache is not None:
            sc_cache["messages_slot"] = (
                msgs_wm_key,
                (
                    total_messages,
                    scope_msg_max,
                    scope_bseq_max,
                    board_has_older,
                    board_oldest_id,
                    [dict(m) for m in messages],
                    [dict(m) for m in timeline_messages] if timeline_messages is not messages else None,
                    [dict(m) for m in esc_messages] if esc_messages is not timeline_messages else None,
                    ctx_msg_count,
                    list(extra_pins_cached),
                ),
            )
            # Link shared references cleanly when identical
            s_tuple = sc_cache["messages_slot"][1]
            c_m = s_tuple[5]
            c_tl = c_m if s_tuple[6] is None else s_tuple[6]
            c_es = c_tl if s_tuple[7] is None else s_tuple[7]
            sc_cache["messages_slot"] = (
                msgs_wm_key,
                (s_tuple[0], s_tuple[1], s_tuple[2], s_tuple[3], s_tuple[4], c_m, c_tl, c_es, s_tuple[8], s_tuple[9]),
            )
    return {
        "total_messages": total_messages,
        "scope_msg_max": scope_msg_max,
        "scope_bseq_max": scope_bseq_max,
        "board_has_older": board_has_older,
        "board_oldest_id": board_oldest_id,
        "messages": messages,
        "timeline_messages": timeline_messages,
        "esc_messages": esc_messages,
        "ctx_msg_count": ctx_msg_count,
        "extra_pins_cached": extra_pins_cached,
    }


def _build_claims_and_history_slice(
    conn: Any,
    *,
    now: float,
    sc_cache: dict[str, Any] | None,
    claims_wm_key: tuple[Any, ...],
    existing_tables: set[str],
    cols_map: dict[str, set[str]],
    target_scope_ids: list[str],
    target_marks: str,
    scope_map: dict[str, dict[str, Any]],
    root_scope: dict[str, Any],
    raw_active_claims: list[dict[str, Any]],
    resolve_label: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build hydrated active claims and claim history."""
    # Claims + claim history for target_scope_ids
    claims: list[dict[str, Any]] = []
    for cr in raw_active_claims:
        cd = dict(cr)
        c_scope_id = str(cd["scope_id"])
        c_scope = scope_map.get(c_scope_id) or root_scope
        hs = str(cd.get("holder_session") or "")
        claims.append(
            {
                "scope_id": c_scope_id,
                "scope_label": c_scope["label"],
                "item": str(cd["item"]),
                "display_item": _clean_claim_display_path(str(cd["item"])),
                "holder": hs,
                "holder_session": hs,
                "holder_label": resolve_label(hs),
                "lease_gen": int(cd.get("lease_gen") or 1),
                "expires_ts": cd.get("expires_ts"),
                "expires_in": max(0, int(float(cd.get("expires_ts") or now) - now)),
                "heartbeat_ts": cd.get("heartbeat_ts"),
                "ts": cd.get("ts"),
            }
        )

    ch_slot = sc_cache.get("claim_history_slot") if sc_cache is not None else None
    if ch_slot is not None and ch_slot[0] == claims_wm_key:
        claim_history = ch_slot[1]
    else:
        claim_history = []
        ch_table = "claim_history" if "claim_history" in existing_tables else ("claim_events" if "claim_events" in existing_tables else "")
        if ch_table and target_scope_ids:
            try:
                ch_cols = cols_map.get(ch_table) or _table_columns(conn, ch_table)
                actor_sel = "actor_session" if "actor_session" in ch_cols else "'' AS actor_session"
                exp_sel = "expires_ts" if "expires_ts" in ch_cols else "NULL AS expires_ts"
                act_col = "action" if "action" in ch_cols else ("event_type" if "event_type" in ch_cols else "'' AS action")
                for chr_row in conn.execute(
                    f"SELECT id, scope_id, item, holder_session, lease_gen, {act_col}, {actor_sel}, ts, {exp_sel} "
                    f"FROM {ch_table} WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 100",
                    target_scope_ids,
                ).fetchall():
                    hs_ch = str(chr_row[3] or "")
                    ac_ch = str(chr_row[6] or "")
                    ch_sc = scope_map.get(str(chr_row[1] or "")) or root_scope
                    claim_history.append(
                        {
                            "id": int(chr_row[0]),
                            "scope_id": str(chr_row[1] or ""),
                            "scope_label": ch_sc["label"],
                            "item": str(chr_row[2] or ""),
                            "display_item": _clean_claim_display_path(str(chr_row[2] or "")),
                            "holder_session": hs_ch,
                            "holder_label": resolve_label(hs_ch) if hs_ch else "",
                            "lease_gen": int(chr_row[4] or 1),
                            "action": str(chr_row[5] or ""),
                            "actor_session": ac_ch,
                            "actor_label": resolve_label(ac_ch) if ac_ch else "",
                            "ts": chr_row[7],
                            "expires_ts": chr_row[8],
                        }
                    )
            except Exception:
                claim_history = []
        if sc_cache is not None:
            sc_cache["claim_history_slot"] = (claims_wm_key, claim_history)
    return claims, claim_history


def _resolve_confined_file(base_dir: str, candidate: str) -> tuple[str, str]:
    """Resolve ``candidate`` strictly inside ``base_dir`` (symlink-safe, secret-safe).

    Returns ``(real_file_path, rel_posix_path)`` or ``("", "")`` when rejected.
    """
    base_raw = str(base_dir or "").strip()
    cand_raw = str(candidate or "").strip()
    if not base_raw or not cand_raw or not os.path.isdir(base_raw):
        return "", ""
    try:
        real_base = os.path.realpath(base_raw)
        joined = cand_raw if os.path.isabs(cand_raw) else os.path.join(real_base, cand_raw)
        real_cand = os.path.realpath(joined)
        if os.path.commonpath([real_base, real_cand]) != real_base:
            return "", ""
        rel_posix = os.path.relpath(real_cand, real_base).replace("\\", "/")
    except (OSError, ValueError):
        return "", ""
    if not rel_posix or rel_posix == "." or _is_sensitive_index_path(rel_posix):
        return "", ""
    if not os.path.isfile(real_cand):
        return "", ""
    return real_cand, rel_posix


def _discover_scratch_dirs(
    explicit_dirs: tuple[str, ...] | list[str],
    claims: list[dict[str, Any]],
    claim_history: list[dict[str, Any]],
) -> list[str]:
    """Collect unique existing scratch directories from explicit args and scratch claims."""
    seen: set[str] = set()
    out: list[str] = []

    def _add(raw_dir: str) -> None:
        d = str(raw_dir or "").strip()
        if not d or not os.path.isdir(d):
            return
        real_d = os.path.realpath(d)
        key = real_d.lower() if os.name == "nt" else real_d
        if key not in seen:
            seen.add(key)
            out.append(real_d)

    for d in explicit_dirs or ():
        _add(str(d))
    for rec in list(claims or ()) + list(claim_history or ()):
        raw_item = str(rec.get("item") or "").strip()
        if not raw_item or not _is_internal_scratch_claim(raw_item):
            continue
        if os.path.isdir(raw_item):
            _add(raw_item)
        elif os.path.isfile(raw_item):
            _add(os.path.dirname(raw_item))
    return out


def _index_workspace_deliverables(
    *,
    project_root: str,
    workspace_files: list[str] | None,
    claims: list[dict[str, Any]],
    claim_history: list[dict[str, Any]],
    seen_file_sha_stem: set[tuple[str, str]],
    seen_file_ref: set[tuple[str, str, str]],
    seen_real_paths: set[str],
    lookup_lock_holder: Any,
    max_items: int,
) -> list[dict[str, Any]]:
    """Auto-index real deliverable files referenced by claims or ``workspace_files``."""
    if not project_root or not os.path.isdir(project_root) or max_items <= 0:
        return []
    candidates: list[tuple[str, dict[str, Any]]] = []
    for rec in list(claims or ()) + list(claim_history or ()):
        raw_item = str(rec.get("item") or "").strip()
        if not raw_item or _is_internal_scratch_claim(raw_item):
            continue
        disp = str(rec.get("display_item") or _clean_claim_display_path(raw_item)).strip()
        for cand in (raw_item, disp):
            if cand:
                candidates.append((cand, rec))
    for wf in workspace_files or ():
        wf_s = str(wf or "").strip()
        if wf_s:
            candidates.append((wf_s, {}))
    indexed: list[dict[str, Any]] = []
    for cand, rec in candidates:
        if len(indexed) >= max_items:
            break
        real_path, rel_posix = _resolve_confined_file(project_root, cand)
        if not real_path:
            continue
        rp_key = real_path.lower() if os.name == "nt" else real_path
        if rp_key in seen_real_paths:
            continue
        name_k = os.path.basename(rel_posix)
        ref_k = (rel_posix.lower(), "", name_k.lower())
        abs_ref_k = (real_path.lower(), "", name_k.lower())
        if ref_k in seen_file_ref or abs_ref_k in seen_file_ref:
            seen_real_paths.add(rp_key)
            continue
        mime_k, byte_sz, sha_k = guess_mime_and_sha256(real_path)
        if byte_sz <= 0:
            continue
        stem_k = _normalized_artifact_stem(name_k, rel_posix)
        if sha_k and stem_k and (sha_k.lower(), stem_k) in seen_file_sha_stem:
            seen_real_paths.add(rp_key)
            continue
        seen_real_paths.add(rp_key)
        seen_file_ref.add(ref_k)
        seen_file_ref.add(abs_ref_k)
        if sha_k and stem_k:
            seen_file_sha_stem.add((sha_k.lower(), stem_k))
        _, ext_l = os.path.splitext(name_k.lower())
        is_img = ext_l in _PROOF_IMAGE_EXTS or mime_k.lower().startswith("image/")
        a_type = "image" if is_img else "file"
        tier = "proof" if is_img else "deliverable"
        try:
            created_ts = os.path.getmtime(real_path)
        except OSError:
            created_ts = rec.get("ts")
        holder_lbl = str(rec.get("holder_label") or rec.get("actor_label") or "")
        indexed.append(
            {
                "id": f"ws-{(sha_k[:12] if sha_k else str(len(indexed) + 1))}",
                "name": name_k,
                "friendly_kind": _friendly_kind_label(a_type, a_type),
                "kind": a_type,
                "category": "image" if is_img else "diff",
                "tier": tier,
                "type": a_type,
                "mime": mime_k,
                "sha256": sha_k,
                "bytes": byte_sz,
                "path": rel_posix,
                "uri": "",
                "step_id": 0,
                "producer_label": holder_lbl,
                "lock_holder": lookup_lock_holder(rel_posix, "", name_k),
                "annotations_count": 0,
                "created_ts": created_ts,
                "scope_id": str(rec.get("scope_id") or ""),
                "scope_label": str(rec.get("scope_label") or ""),
                "version": 1,
                "body": "",
                "body_len": byte_sz,
                "truncated": False,
                "meta": {"source": "workspace_index", "rel_path": rel_posix},
            }
        )
    return indexed


def _index_scratch_proofs(
    *,
    scratch_dirs: list[str],
    seen_file_sha_stem: set[tuple[str, str]],
    seen_file_ref: set[tuple[str, str, str]],
    seen_real_paths: set[str],
    max_items: int,
    max_depth: int = 3,
) -> list[dict[str, Any]]:
    """Auto-harvest verified proof artifacts (images/SVGs/proof logs) from scratch dirs."""
    if not scratch_dirs or max_items <= 0:
        return []
    harvested: list[dict[str, Any]] = []
    for sdir in scratch_dirs:
        if len(harvested) >= max_items:
            break
        real_root = os.path.realpath(sdir)
        for cur_root, dirnames, filenames in os.walk(real_root):
            if len(harvested) >= max_items:
                break
            rel_dir = os.path.relpath(cur_root, real_root)
            depth = 0 if rel_dir == "." else len(rel_dir.split(os.sep))
            dirnames[:] = sorted(
                d for d in dirnames
                if d.lower() not in (".git", "node_modules", "__pycache__", ".venv", "venv")
                and depth < max_depth
            )
            for fname in sorted(filenames):
                if len(harvested) >= max_items:
                    break
                _, ext_l = os.path.splitext(fname.lower())
                is_img = ext_l in _PROOF_IMAGE_EXTS
                is_proof_log = ext_l in _PROOF_LOG_EXTS and bool(_PROOF_NAME_TOKEN_RE.search(fname))
                if not (is_img or is_proof_log):
                    continue
                cand_full = os.path.join(cur_root, fname)
                real_path, rel_posix = _resolve_confined_file(real_root, cand_full)
                if not real_path:
                    continue
                rp_key = real_path.lower() if os.name == "nt" else real_path
                if rp_key in seen_real_paths:
                    continue
                ref_k = (real_path.lower(), "", fname.lower())
                rel_ref_k = (rel_posix.lower(), "", fname.lower())
                if ref_k in seen_file_ref or rel_ref_k in seen_file_ref:
                    seen_real_paths.add(rp_key)
                    continue
                mime_k, byte_sz, sha_k = guess_mime_and_sha256(real_path)
                if byte_sz <= 0:
                    continue
                stem_k = _normalized_artifact_stem(fname, rel_posix)
                if sha_k and stem_k and (sha_k.lower(), stem_k) in seen_file_sha_stem:
                    seen_real_paths.add(rp_key)
                    continue
                seen_real_paths.add(rp_key)
                seen_file_ref.add(ref_k)
                seen_file_ref.add(rel_ref_k)
                if sha_k and stem_k:
                    seen_file_sha_stem.add((sha_k.lower(), stem_k))
                a_type = "screenshot" if is_img else "proof_log"
                a_kind = "image" if is_img else "proof_log"
                try:
                    created_ts = os.path.getmtime(real_path)
                except OSError:
                    created_ts = None
                harvested.append(
                    {
                        "id": f"proof-{(sha_k[:12] if sha_k else str(len(harvested) + 1))}",
                        "name": fname,
                        "friendly_kind": _friendly_kind_label(a_kind, a_type),
                        "kind": a_kind,
                        "category": "image" if is_img else "check",
                        "tier": "proof",
                        "type": a_type,
                        "mime": mime_k,
                        "sha256": sha_k,
                        "bytes": byte_sz,
                        "path": real_path,
                        "uri": "",
                        "step_id": 0,
                        "producer_label": "",
                        "lock_holder": "",
                        "annotations_count": 0,
                        "created_ts": created_ts,
                        "scope_id": "",
                        "scope_label": "",
                        "version": 1,
                        "body": "",
                        "body_len": byte_sz,
                        "truncated": False,
                        "meta": {"source": "scratch_proof_index", "rel_path": rel_posix},
                    }
                )
    return harvested


def _build_unified_files_slice(
    *,
    claims: list[dict[str, Any]],
    artifacts: list[dict[str, Any]],
    claim_history: list[dict[str, Any]],
    total_raw_evidence: int,
    files_prose_map: dict[int, tuple[str, bool]],
    timeline_messages: list[dict[str, Any]],
    lookup_lock_holder: Any,
    ann_counts_by_art: dict[int, int],
    project_root: str = "",
    scratch_dirs: tuple[str, ...] | list[str] = (),
    workspace_files: list[str] | None = None,
    max_indexed_deliverables: int = 200,
    max_indexed_proofs: int = 100,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Build deliverables, overview claims_summary, and unified deduplicated ADE Files & Locks slice."""
    deliverables = [
        a for a in artifacts
        if (a.get("tier") or classify_artifact_tier(a)) in ("deliverable", "proof")
    ]
    claims_summary = _build_overview_claims_summary(claims, deliverables, total_raw_evidence)
    claims_summary["history"] = claim_history[:25]
    claims_summary["history_count"] = len(claim_history)

    # Unified deduplicated ADE Files & Locks slice (per v12.0.0 contract; omit internal scratch claims & scope prefixes)
    file_locks = []
    for cl in claims:
        if _is_internal_scratch_claim(cl["item"]):
            continue
        disp_lock = cl.get("display_item") or _clean_claim_display_path(cl["item"])
        file_locks.append(
            {
                "item": disp_lock,
                "path": disp_lock,
                "display_path": disp_lock,
                "scope_id": cl["scope_id"],
                "scope_label": cl["scope_label"],
                "holder": cl["holder"],
                "holder_session": cl["holder_session"],
                "holder_label": cl["holder_label"],
                "expires_in": cl["expires_in"],
                "heartbeat_ts": cl.get("heartbeat_ts"),
                "ts": cl.get("ts"),
            }
        )
    file_items: list[dict[str, Any]] = []
    seen_file_sha_stem: set[tuple[str, str]] = set()
    seen_file_ref: set[tuple[str, str, str]] = set()
    seen_real_paths: set[str] = set()
    for a in artifacts:
        a_type_l = str(a.get("type") or "").strip().lower()
        name_k = str(a.get("name") or "")
        # Exclude internal context_pack (brief:*) and raw auto-captured shell evidence from Files tab
        if a_type_l in ("context_pack", "evidence") or name_k.strip().lower().startswith("brief:"):
            continue
        sha_k = str(a.get("sha256") or "").strip().lower()
        path_k = str(a.get("path") or "")
        uri_k = str(a.get("uri") or "")
        mime_k = str(a.get("mime") or "") or _guess_mime_type(path_k or name_k)
        stem_k = _normalized_artifact_stem(name_k, path_k)
        if sha_k and stem_k:
            seen_file_sha_stem.add((sha_k, stem_k))
        seen_file_ref.add((path_k.lower(), uri_k.lower(), name_k.lower()))
        if path_k and os.path.isabs(path_k):
            rp_k = os.path.realpath(path_k)
            seen_real_paths.add(rp_k.lower() if os.name == "nt" else rp_k)
        fi_body = str(a.get("body") or "")
        fi_trunc = bool(a.get("truncated"))
        if int(a["id"]) in files_prose_map:
            fi_body, fi_trunc = files_prose_map[int(a["id"])]
        a_tier = str(a.get("tier") or "") or classify_artifact_tier(
            a_type_l,
            name=name_k,
            path=path_k,
            mime=mime_k,
            kind=str(a.get("kind") or ""),
            body_len=int(a.get("body_len") or a.get("bytes") or 0),
            meta=a.get("meta"),
        )
        file_items.append(
            {
                "id": a["id"],
                "name": name_k,
                "friendly_kind": a.get("friendly_kind") or _friendly_kind_label(str(a.get("kind") or ""), str(a.get("type") or "")),
                "kind": str(a.get("kind") or "file"),
                "category": str(a.get("category") or "diff"),
                "tier": a_tier,
                "type": str(a.get("type") or "file"),
                "mime": mime_k,
                "sha256": str(a.get("sha256") or ""),
                "bytes": int(a.get("bytes") or 0),
                "path": path_k,
                "uri": uri_k,
                "step_id": int(a.get("step_id") or 0),
                "producer_label": str(a.get("producer_label") or ""),
                "lock_holder": str(a.get("lock_holder") or ""),
                "annotations_count": int(a.get("annotations_count") or 0),
                "created_ts": a.get("created_ts"),
                "scope_id": str(a.get("scope_id") or ""),
                "scope_label": str(a.get("scope_label") or ""),
                "version": int(a.get("version") or 1),
                "body": fi_body,
                "body_len": int(a.get("body_len") or 0),
                "truncated": fi_trunc,
                "meta": a.get("meta"),
            }
        )
    for m_att in reversed(timeline_messages):
        for att_idx, att in enumerate(m_att.get("attachments") or ()):
            if not isinstance(att, dict):
                continue
            sha_k = str(att.get("sha256") or "").strip().lower()
            path_k = str(att.get("path") or "").strip()
            uri_k = str(att.get("uri") or "").strip()
            name_k = _clean_artifact_name(str(att.get("name") or ""), path_k)
            mime_k = str(att.get("mime") or "").strip() or _guess_mime_type(path_k or name_k)
            a_kind = _infer_attachment_kind(
                mime=mime_k,
                raw_kind=str(att.get("kind") or ""),
                name=name_k,
                uri=uri_k,
                path=path_k,
            )
            if a_kind in ("context_pack", "evidence") or name_k.strip().lower().startswith("brief:"):
                continue
            stem_k = _normalized_artifact_stem(name_k, path_k)
            if sha_k and stem_k and (sha_k, stem_k) in seen_file_sha_stem:
                continue
            ref_k = (path_k.lower(), uri_k.lower(), name_k.lower())
            if ref_k in seen_file_ref:
                continue
            if sha_k and stem_k:
                seen_file_sha_stem.add((sha_k, stem_k))
            seen_file_ref.add(ref_k)
            if path_k and os.path.isabs(path_k):
                rp_k = os.path.realpath(path_k)
                seen_real_paths.add(rp_k.lower() if os.name == "nt" else rp_k)
            art_ref_id = int(att.get("artifact_id") or 0)
            att_cat = "image" if a_kind == "image" else ("check" if a_kind == "verdict" else ("note" if a_kind in ("note", "report", "scope_digest") else "diff"))
            att_tier = classify_artifact_tier(
                a_kind,
                name=name_k,
                path=path_k,
                mime=mime_k,
                kind=a_kind,
                body_len=int(att.get("bytes") or 0),
                meta=att,
            )
            file_items.append(
                {
                    "id": art_ref_id if art_ref_id > 0 else f"msg-{m_att['db_id']}-{att_idx}",
                    "name": name_k,
                    "friendly_kind": _friendly_kind_label(a_kind, ""),
                    "kind": a_kind,
                    "category": att_cat,
                    "tier": att_tier,
                    "type": a_kind,
                    "mime": mime_k,
                    "sha256": str(att.get("sha256") or ""),
                    "bytes": int(att.get("bytes") or 0),
                    "path": path_k,
                    "uri": uri_k,
                    "step_id": int(m_att.get("verdict_of_step") or 0),
                    "producer_label": str(m_att.get("sender_label") or ""),
                    "lock_holder": lookup_lock_holder(path_k, uri_k, name_k),
                    "annotations_count": int(ann_counts_by_art.get(art_ref_id, 0)),
                    "created_ts": m_att.get("ts"),
                    "scope_id": str(m_att.get("scope_id") or ""),
                    "scope_label": str(m_att.get("scope_label") or ""),
                    "version": 1,
                    "body": "",
                    "body_len": int(att.get("bytes") or 0),
                    "truncated": False,
                    "meta": {},
                }
            )
    if project_root:
        file_items.extend(
            _index_workspace_deliverables(
                project_root=project_root,
                workspace_files=workspace_files,
                claims=claims,
                claim_history=claim_history,
                seen_file_sha_stem=seen_file_sha_stem,
                seen_file_ref=seen_file_ref,
                seen_real_paths=seen_real_paths,
                lookup_lock_holder=lookup_lock_holder,
                max_items=max_indexed_deliverables,
            )
        )
    resolved_scratch_dirs = _discover_scratch_dirs(scratch_dirs, claims, claim_history)
    if resolved_scratch_dirs:
        file_items.extend(
            _index_scratch_proofs(
                scratch_dirs=resolved_scratch_dirs,
                seen_file_sha_stem=seen_file_sha_stem,
                seen_file_ref=seen_file_ref,
                seen_real_paths=seen_real_paths,
                max_items=max_indexed_proofs,
            )
        )

    proof_gallery = [fi for fi in file_items if fi.get("tier") == "proof"]
    deliverable_items = [fi for fi in file_items if fi.get("tier") == "deliverable"]
    internal_logs = [fi for fi in file_items if fi.get("tier") == "internal"]
    files_counts = {
        "all": len(file_items),
        "images": sum(1 for fi in file_items if fi["kind"] == "image"),
        "notes": sum(1 for fi in file_items if fi.get("category") == "note"),
        "diffs": sum(
            1 for fi in file_items
            if fi["type"] != "evidence"
            and fi.get("category") != "note"
            and fi["kind"] in ("diff", "delta", "file", "log", "scope_digest", "context_pack")
        ),
        "checks": sum(1 for fi in file_items if fi["type"] == "evidence" or fi["kind"] in ("verdict", "evidence")),
        "deliverables": len(deliverable_items),
        "proof": len(proof_gallery),
        "internal": len(internal_logs),
    }
    files_payload = {
        "items": file_items,
        "proof_gallery": proof_gallery,
        "deliverables": deliverable_items,
        "internal_logs": internal_logs,
        "locks": file_locks,
        "counts": files_counts,
    }
    return deliverables, claims_summary, files_payload

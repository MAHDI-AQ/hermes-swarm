"""Swarm bus submodule: memory_artifacts."""
from __future__ import annotations

import json, math, os, re, sqlite3
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b

_SHA_SUFFIX_RE = re.compile(r"#[0-9a-f]{6,16}$", re.IGNORECASE)

def _clean_artifact_name(raw_name: str) -> str:
    clean = _SHA_SUFFIX_RE.sub("", (raw_name or "").strip()).strip()[:128]
    return clean

def _artifact_stem(raw_name: str) -> str:
    clean = _clean_artifact_name(raw_name).lower()
    if not clean:
        return ""
    p = Path(clean)
    if p.suffix and p.stem:
        return p.stem.lower()
    return clean

def _evidence_cmd_key(raw_body: str, raw_meta: dict[str, Any]) -> str:
    cmd = str(raw_meta.get("command") or "").strip()
    if not cmd:
        lines = (raw_body or "").splitlines()
        first = lines[0].strip() if lines else ""
        cmd = first[2:].strip() if first.startswith("$ ") else first
    return _b._norm_cmd(cmd) if cmd else ""

def artifact_add(
    conn: sqlite3.Connection,
    scope_id: str,
    producer_session: str,
    name: str,
    type_value: str = "delta",
    body: str = "",
    meta: Any = None,
    step_id: int = 0,
    attempt: int = 1,
    git_tree_sha: str = "",
    *,
    mime_type: str = "",
    byte_size: int = 0,
    sha256: str = "",
    uri: str = "",
    message_id: int = 0,
) -> dict[str, Any]:
    clean_name, tv = _clean_artifact_name(name), (type_value or "delta").strip().lower()
    if not producer_session or not clean_name or tv not in _b.ARTIFACT_TYPES or len(body or "") > _b.MAX_ARTIFACT_BODY:
        raise ValueError("invalid artifact parameters")
    att, sid, meta_s = max(1, int(attempt or 1)), int(step_id or 0), _b._to_json(meta, "{}")
    mime_s = (mime_type or "").strip()[:128]
    sha_s = (sha256 or "").strip().lower()[:128]
    uri_s = (uri or "").strip()[:512]
    bsize = max(0, int(byte_size or 0)) or len((body or "").encode("utf-8", errors="replace"))
    msg_int = max(0, int(message_id or 0))
    tree_s = (git_tree_sha or "").strip()
    stem = _artifact_stem(clean_name)
    new_meta = _b._parse_meta(meta_s)
    new_cmd_key = _evidence_cmd_key(body or "", new_meta) if (tv == "evidence" and not sha_s) else ""
    new_body_norm = (body or "").strip()
    def _op() -> dict[str, Any]:
        now = _b._now()
        if sha_s and stem:
            same_sha_rows = conn.execute(
                "SELECT * FROM artifacts WHERE scope_id=? AND lower(COALESCE(sha256, ''))=? ORDER BY id DESC",
                (scope_id, sha_s),
            ).fetchall()
            dup = next((r for r in same_sha_rows if _artifact_stem(str(r["name"] or "")) == stem), None)
            if dup is not None:
                dup_id = int(dup["id"])
                dup_name = _clean_artifact_name(str(dup["name"] or "")) or clean_name
                final_name = clean_name if (Path(clean_name).suffix and not Path(dup_name).suffix) else dup_name
                old_tv = str(dup["type"] or "file").strip().lower()
                final_tv = tv if (old_tv == "file" and tv != "file") else old_tv
                merged_meta = _b._parse_meta(dup["meta_json"])
                merged_meta.update({k: v for k, v in new_meta.items() if v not in ("", None)})
                final_meta_s = json.dumps(merged_meta, ensure_ascii=False)
                final_body = (body or "") or str(dup["body"] or "")
                final_mime = mime_s or str(dup["mime_type"] or "")
                final_bsize = bsize or int(dup["byte_size"] or 0)
                final_uri = uri_s or str(dup["uri"] or "")
                final_msg = int(dup["message_id"] or 0) or msg_int
                final_ver = int(dup["version"] or 1)
                try:
                    conn.execute(
                        "UPDATE artifacts SET name=?, type=?, body=?, meta_json=?, git_tree_sha=COALESCE(NULLIF(git_tree_sha, ''), ?),"
                        " created_ts=?, mime_type=?, byte_size=?, uri=?, message_id=? WHERE id=?",
                        (final_name, final_tv, final_body, final_meta_s, tree_s, now, final_mime, final_bsize, final_uri, final_msg, dup_id),
                    )
                except sqlite3.IntegrityError:
                    final_name = dup_name
                    conn.execute(
                        "UPDATE artifacts SET type=?, body=?, meta_json=?, created_ts=?, mime_type=?, byte_size=?, uri=?, message_id=? WHERE id=?",
                        (final_tv, final_body, final_meta_s, now, final_mime, final_bsize, final_uri, final_msg, dup_id),
                    )
                return {
                    "id": dup_id, "name": final_name, "type": final_tv, "step_id": int(dup["step_id"] or sid),
                    "attempt": int(dup["attempt"] or att), "version": final_ver, "replaced": True, "deduplicated": True,
                    "mime_type": final_mime, "byte_size": final_bsize, "sha256": sha_s, "uri": final_uri, "message_id": final_msg,
                }
        elif not sha_s:
            if sid > 0:
                cand_rows = conn.execute(
                    "SELECT * FROM artifacts WHERE scope_id=? AND lower(COALESCE(sha256, ''))='' AND type=?"
                    " AND step_id=? AND attempt=? AND producer_session=? ORDER BY id DESC",
                    (scope_id, tv, sid, att, producer_session),
                ).fetchall()
            else:
                cand_rows = conn.execute(
                    "SELECT * FROM artifacts WHERE scope_id=? AND lower(COALESCE(sha256, ''))='' AND type=?"
                    " AND step_id=0 ORDER BY id DESC",
                    (scope_id, tv),
                ).fetchall()
            dup = None
            for r in cand_rows:
                r_name = _clean_artifact_name(str(r["name"] or ""))
                r_body_norm = str(r["body"] or "").strip()
                if tv == "evidence":
                    r_cmd_key = _evidence_cmd_key(str(r["body"] or ""), _b._parse_meta(r["meta_json"]))
                    if (
                        (r_name == clean_name and (r_body_norm == new_body_norm or sid > 0 or str(r["producer_session"] or "") == producer_session))
                        or (new_cmd_key and r_cmd_key == new_cmd_key)
                    ):
                        dup = r
                        break
                elif r_name == clean_name and r_body_norm == new_body_norm:
                    dup = r
                    break
            if dup is not None:
                dup_id = int(dup["id"])
                dup_name = _clean_artifact_name(str(dup["name"] or "")) or clean_name
                merged_meta = _b._parse_meta(dup["meta_json"])
                merged_meta.update({k: v for k, v in new_meta.items() if v not in ("", None)})
                if tv == "evidence" and new_meta.get("valid") is True and new_meta.get("stale") is not True:
                    merged_meta.pop("stale", None)
                    merged_meta.pop("invalidated_by_tree", None)
                    merged_meta.pop("invalidated_ts", None)
                final_meta_s = json.dumps(merged_meta, ensure_ascii=False)
                final_body = (body or "") if (body or tv == "evidence") else str(dup["body"] or "")
                final_tree = tree_s if tv == "evidence" else (tree_s or str(dup["git_tree_sha"] or ""))
                final_mime = mime_s or str(dup["mime_type"] or "")
                final_bsize = bsize or int(dup["byte_size"] or 0)
                final_uri = uri_s or str(dup["uri"] or "")
                final_msg = int(dup["message_id"] or 0) or msg_int
                final_ver = int(dup["version"] or 1)
                conn.execute(
                    "UPDATE artifacts SET body=?, meta_json=?, git_tree_sha=?, created_ts=?,"
                    " mime_type=?, byte_size=?, uri=?, message_id=? WHERE id=?",
                    (final_body, final_meta_s, final_tree, now, final_mime, final_bsize, final_uri, final_msg, dup_id),
                )
                return {
                    "id": dup_id, "name": dup_name, "type": tv, "step_id": int(dup["step_id"] or sid),
                    "attempt": int(dup["attempt"] or att), "version": final_ver, "replaced": True, "deduplicated": True,
                    "mime_type": final_mime, "byte_size": final_bsize, "sha256": sha_s, "uri": final_uri, "message_id": final_msg,
                }
        row = conn.execute(
            "SELECT id, COALESCE(version, 1) AS version FROM artifacts"
            " WHERE scope_id=? AND producer_session=? AND step_id=? AND name=? AND attempt=?"
            " ORDER BY COALESCE(version, 1) DESC, id DESC LIMIT 1",
            (scope_id, producer_session, sid, clean_name, att),
        ).fetchone()
        next_ver = (int(row["version"] or 1) + 1) if row is not None else 1
        replaced = False
        try:
            art_id = int(conn.execute(
                "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts,"
                " mime_type, byte_size, sha256, uri, message_id, version)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (scope_id, sid, att, clean_name, tv, body or "", meta_s, tree_s, producer_session, now,
                 mime_s, bsize, sha_s, uri_s, msg_int, next_ver),
            ).lastrowid or 0)
        except sqlite3.IntegrityError:
            if row is None:
                raise
            art_id = int(row["id"])
            replaced = True
            conn.execute(
                "UPDATE artifacts SET type=?, body=?, meta_json=?, git_tree_sha=?, created_ts=?,"
                " mime_type=?, byte_size=?, sha256=?, uri=?, message_id=?, version=? WHERE id=?",
                (tv, body or "", meta_s, tree_s, now, mime_s, bsize, sha_s, uri_s, msg_int, next_ver, art_id),
            )
        return {
            "id": art_id, "name": clean_name, "type": tv, "step_id": sid, "attempt": att,
            "version": next_ver, "replaced": replaced, "mime_type": mime_s, "byte_size": bsize,
            "sha256": sha_s, "uri": uri_s, "message_id": msg_int,
        }
    return _b._run_immediate(conn, _op)

def artifact_list(conn: sqlite3.Connection, scope_id: str, *, step_id: int | None = None,
                  attempt: int | None = None, type_value: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM artifacts WHERE scope_id=?", [scope_id]
    for col, val in (("step_id", int(step_id) if step_id is not None else None), ("attempt", int(attempt) if attempt is not None else None), ("type", type_value)):
        if val is not None and val != "":
            sql, params = sql + f" AND {col}=?", [*params, val]
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*params, max(1, int(limit or 200)))).fetchall()]

def artifact_get(conn: sqlite3.Connection, scope_id: str, name: str, step_id: int = 0, attempt: int | None = None) -> dict[str, Any] | None:
    sql = "SELECT * FROM artifacts WHERE scope_id=? AND step_id=? AND name=?" + (" AND attempt=?" if attempt is not None else "")
    params: list[Any] = [scope_id, int(step_id or 0), (name or "").strip()] + ([int(attempt)] if attempt is not None else [])
    row = conn.execute(sql + " ORDER BY COALESCE(version, 1) DESC, id DESC LIMIT 1", params).fetchone()
    return dict(row) if row else None

_ANNOTATION_SEVERITIES = frozenset({"info", "nit", "suggestion", "minor", "major", "blocker"})

def _norm_ann_severity(raw: Any) -> str:
    s = str(raw or "nit").strip().lower()
    if s in ("critical", "error", "blocking"):
        return "blocker"
    return s if s in _ANNOTATION_SEVERITIES else "nit"

def _format_annotation(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    return {
        "id": int(d["id"]),
        "scope_id": str(d["scope_id"]),
        "artifact_id": int(d["artifact_id"]),
        "author_session": str(d.get("author_session") or ""),
        "author_name": str(d.get("author_name") or ""),
        "severity": str(d.get("severity") or "nit"),
        "anchor": _b._parse_meta(d.get("anchor_json")),
        "body": str(d.get("body") or ""),
        "resolved": bool(int(d.get("resolved") or 0)),
        "created_ts": float(d.get("created_ts") or 0.0),
    }

def artifact_annotate(
    conn: sqlite3.Connection,
    scope_id: str,
    artifact_id: int,
    *,
    body: str,
    severity: str = "nit",
    anchor: Any = None,
    author_session: str = "",
    author_name: str = "",
) -> dict[str, Any]:
    """Attach a structured inline/visual annotation to an existing artifact."""
    txt = (body or "").strip()
    if not scope_id or int(artifact_id or 0) <= 0 or not txt:
        raise ValueError("scope_id, artifact_id, and non-empty body are required")
    sev = _norm_ann_severity(severity)
    anchor_s = _b._to_json(anchor, "{}")
    def _op() -> dict[str, Any]:
        art = conn.execute("SELECT id FROM artifacts WHERE scope_id=? AND id=?", (scope_id, int(artifact_id))).fetchone()
        if art is None:
            raise ValueError(f"artifact #{artifact_id} not found in scope {scope_id!r}")
        m = _b.member_row(conn, scope_id, author_session) if author_session else None
        canon = str(m["child_session"]) if m else str(author_session or "")
        aname = (author_name or (str(m.get("role_name") or "") if m else "")).strip()[:128]
        now = _b._now()
        ann_id = int(conn.execute(
            "INSERT INTO artifact_annotations(scope_id, artifact_id, author_session, author_name, severity, anchor_json, body, resolved, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (scope_id, int(artifact_id), canon, aname, sev, anchor_s, txt[:16_000], now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM artifact_annotations WHERE id=?", (ann_id,)).fetchone()
        assert row is not None
        out = _format_annotation(row)
        out["ok"] = True
        return out
    return _b._run_immediate(conn, _op)

def artifact_annotations_list(conn: sqlite3.Connection, scope_id: str, artifact_id: int) -> list[dict[str, Any]]:
    """List annotations for artifact_id inside scope_id in chronological order."""
    if not scope_id or int(artifact_id or 0) <= 0:
        return []
    rows = conn.execute(
        "SELECT * FROM artifact_annotations WHERE scope_id=? AND artifact_id=? ORDER BY id ASC",
        (scope_id, int(artifact_id)),
    ).fetchall()
    return [_format_annotation(r) for r in rows]

def _decode_json_val(raw: str | None) -> Any:
    try:
        return json.loads(raw if raw is not None else "{}")
    except Exception:
        return raw or ""

def _format_fact(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    return {
        "id": int(d["id"]),
        "scope_id": str(d["scope_id"]),
        "project_key": str(d.get("project_key") or ""),
        "namespace": str(d.get("namespace") or "workspace"),
        "key": str(d.get("key") or ""),
        "value": _decode_json_val(d.get("value_json")),
        "kind": str(d.get("kind") or "env"),
        "confidence": float(d.get("confidence") if d.get("confidence") is not None else 0.8),
        "status": str(d.get("status") or "active"),
        "author_session": str(d.get("author_session") or ""),
        "author_name": str(d.get("author_name") or ""),
        "evidence_ref": str(d.get("evidence_ref") or ""),
        "supersedes_id": int(d.get("supersedes_id") or 0),
        "created_ts": float(d.get("created_ts") or 0.0),
    }

FACT_KINDS = frozenset({"env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention"})

def fact_put(
    conn: sqlite3.Connection,
    scope_id: str,
    key: str,
    value: Any,
    *,
    kind: str = "env",
    namespace: str = "workspace",
    confidence: Any = 0.8,
    author_session: str = "",
    author_name: str = "",
    evidence_ref: str = "",
    project_key: str = "",
    supersedes_id: int = 0,
) -> dict[str, Any]:
    """Record a typed workspace/project fact atomically, superseding prior active entries for (scope_id, namespace, key)."""
    clean_key = (key or "").strip()[:160]
    if not scope_id or not clean_key:
        raise ValueError("scope_id and key are required")
    ns = (namespace or "workspace").strip().lower()[:64] or "workspace"
    if kind is None:
        kd = "env"
    elif not isinstance(kind, str):
        return {"ok": False, "error": f"invalid fact kind {kind!r}; expected one of: {', '.join(sorted(FACT_KINDS))}"}
    else:
        kd = kind.strip().lower() or "env"
    if kd not in FACT_KINDS:
        return {"ok": False, "error": f"invalid fact kind {kind!r}; expected one of: {', '.join(sorted(FACT_KINDS))}"}
    if confidence is None:
        conf = 0.8
    elif isinstance(confidence, bool):
        return {"ok": False, "error": "confidence must be a finite number between 0.0 and 1.0"}
    else:
        try:
            conf = float(confidence)
        except (TypeError, ValueError):
            return {"ok": False, "error": "confidence must be a finite number between 0.0 and 1.0"}
        if math.isnan(conf) or math.isinf(conf) or conf < 0.0 or conf > 1.0:
            return {"ok": False, "error": "confidence must be a finite number between 0.0 and 1.0"}
    pk = (project_key or "").strip()[:160]
    val_json = json.dumps(value, ensure_ascii=False)
    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        m = _b.member_row(conn, scope_id, author_session) if author_session else None
        canon = str(m["child_session"]) if m else str(author_session or "")
        aname = (author_name or (str(m.get("role_name") or "") if m else "")).strip()[:128]
        prev_rows = conn.execute(
            "SELECT id FROM facts WHERE scope_id=? AND lower(trim(key))=lower(?) AND status IN ('active', 'verified') ORDER BY id DESC",
            (scope_id, clean_key),
        ).fetchall()
        sup_id = int(supersedes_id or 0) or (int(prev_rows[0]["id"]) if prev_rows else 0)
        if prev_rows:
            conn.execute(
                "UPDATE facts SET status='superseded' WHERE scope_id=? AND lower(trim(key))=lower(?) AND status IN ('active', 'verified')",
                (scope_id, clean_key),
            )
        if int(supersedes_id or 0) > 0:
            conn.execute("UPDATE facts SET status='superseded' WHERE id=? AND scope_id=?", (int(supersedes_id), scope_id))
        now = _b._now()
        fid = int(conn.execute(
            "INSERT INTO facts(scope_id, project_key, namespace, key, value_json, kind, confidence, status, author_session, author_name, evidence_ref, supersedes_id, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)",
            (scope_id, pk, ns, clean_key, val_json, kd, conf, canon, aname, (evidence_ref or "").strip()[:512], sup_id, now),
        ).lastrowid or 0)
        for pr in prev_rows:
            _fts_delete_fact(conn, int(pr["id"]))
        _fts_sync_fact(conn, fid, scope_id, ns, clean_key, val_json, kd)
        row = conn.execute("SELECT * FROM facts WHERE id=?", (fid,)).fetchone()
        assert row is not None
        out = _format_fact(row)
        out["ok"] = True
        return out
    res = _b._run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _b._publish_scope_event(
        conn,
        "fact.put",
        root_swarm_id=str((_b.scope_get(conn, scope_id) or {}).get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        payload={"fact_id": res["id"], "namespace": ns, "key": clean_key, "kind": kd},
    )
    return res

def fact_query(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    namespace: str | None = None,
    kind: str | None = None,
    since_id: int = 0,
    min_confidence: float = 0.0,
    include_project_key: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    """Query active/verified facts monotonically, strictly bounded to scope_id or same root/owner partition."""
    sc_id = str(scope_id or "").strip()
    floor = max(0, int(since_id or 0))
    if not sc_id:
        return {"ok": False, "error": "scope_id is required for fact_query", "facts": [], "count": 0, "has_more": False, "last_id": floor}
    lim = max(1, min(int(limit or 50), 200))
    pk = (include_project_key or "").strip()[:160]
    min_c = max(0.0, float(min_confidence or 0.0))
    scope_row = _b.scope_get(conn, sc_id)
    if pk and scope_row is not None:
        root_id = str(scope_row.get("root_swarm_id") or sc_id).strip()
        root_owner = _b._scope_root_owner(conn, sc_id)
        sql = (
            "SELECT f.* FROM facts f"
            " LEFT JOIN scopes fs ON f.scope_id=fs.scope_id"
            " LEFT JOIN scopes fr ON COALESCE(NULLIF(fs.root_swarm_id, ''), f.scope_id)=fr.scope_id"
            " WHERE (f.scope_id=? OR (f.project_key=? AND f.project_key!=''"
            " AND (COALESCE(NULLIF(fs.root_swarm_id, ''), f.scope_id)=?"
            " OR (? != '' AND COALESCE(NULLIF(fr.owner_session, ''), fs.owner_session, '')=?))))"
            " AND f.status IN ('active', 'verified') AND f.confidence>=? AND f.id>?"
        )
        params: list[Any] = [sc_id, pk, root_id, root_owner, root_owner, min_c, floor]
    else:
        sql = "SELECT f.* FROM facts f WHERE f.scope_id=? AND f.status IN ('active', 'verified') AND f.confidence>=? AND f.id>?"
        params = [sc_id, min_c, floor]
    if namespace:
        sql += " AND f.namespace=?"
        params.append(str(namespace).strip().lower()[:64])
    if kind:
        sql += " AND f.kind=?"
        params.append(str(kind).strip().lower()[:48])
    rows = conn.execute(sql + " ORDER BY f.id ASC", tuple(params)).fetchall()
    if pk and rows and scope_row is not None:
        # Prefer scope-local rows or newest same-owner row per (namespace, key) while preserving ascending ID order.
        by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            k_pair = (str(d["namespace"]), str(d["key"]))
            cur = by_key.get(k_pair)
            if cur is None or (d["scope_id"] == sc_id and cur["scope_id"] != sc_id) or (d["scope_id"] == cur["scope_id"] and int(d["id"]) > int(cur["id"])):
                by_key[k_pair] = d
        deduped = sorted(by_key.values(), key=lambda x: int(x["id"]))
    else:
        deduped = [dict(r) for r in rows]
    has_more = len(deduped) > lim
    items = [_format_fact(r) for r in deduped[:lim]]
    last_id = int(items[-1]["id"]) if items else floor
    return {"ok": True, "scope_id": sc_id, "facts": items, "count": len(items), "has_more": has_more, "last_id": last_id}

def fact_verify(
    conn: sqlite3.Connection,
    scope_id: str,
    fact_id: int,
    *,
    verdict: str = "confirmed",
    evidence_ref: str = "",
    author_session: str = "",
    author_name: str = "",
) -> dict[str, Any]:
    """Confirm or dispute a stored fact and adjust confidence atomically."""
    if not scope_id or int(fact_id or 0) <= 0:
        raise ValueError("scope_id and fact_id are required")
    v_low = (verdict or "confirmed").strip().lower()
    is_confirm = v_low in ("confirmed", "verified", "confirm", "pass", "ok", "true")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM facts WHERE scope_id=? AND id=?", (scope_id, int(fact_id))).fetchone()
        if row is None:
            raise ValueError(f"fact #{fact_id} not found in scope {scope_id!r}")
        cur_conf = float(row["confidence"] if row["confidence"] is not None else 0.8)
        if is_confirm:
            new_status = "verified"
            new_conf = min(1.0, max(cur_conf, 0.95))
        else:
            new_status = "retracted" if v_low == "retracted" else "disputed"
            new_conf = max(0.0, min(cur_conf, 0.25))
        new_ev = (evidence_ref or "").strip()[:512] or str(row["evidence_ref"] or "")
        conn.execute(
            "UPDATE facts SET status=?, confidence=?, evidence_ref=? WHERE id=? AND scope_id=?",
            (new_status, new_conf, new_ev, int(fact_id), scope_id),
        )
        updated = conn.execute("SELECT * FROM facts WHERE id=?", (int(fact_id),)).fetchone()
        assert updated is not None
        out = _format_fact(updated)
        out["ok"] = True
        return out
    return _b._run_immediate(conn, _op)

def fact_retract(conn: sqlite3.Connection, scope_id: str, fact_id: int, *, reason: str = "", author_session: str = "") -> dict[str, Any]:
    """Retract a stale or incorrect fact so subsequent queries stop surfacing it."""
    if not scope_id or int(fact_id or 0) <= 0:
        raise ValueError("scope_id and fact_id are required")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM facts WHERE scope_id=? AND id=?", (scope_id, int(fact_id))).fetchone()
        if row is None:
            raise ValueError(f"fact #{fact_id} not found in scope {scope_id!r}")
        new_ev = (reason or "").strip()[:512] or str(row["evidence_ref"] or "")
        conn.execute("UPDATE facts SET status='retracted', evidence_ref=? WHERE id=? AND scope_id=?", (new_ev, int(fact_id), scope_id))
        updated = conn.execute("SELECT * FROM facts WHERE id=?", (int(fact_id),)).fetchone()
        assert updated is not None
        out = _format_fact(updated)
        out["ok"] = True
        return out
    return _b._run_immediate(conn, _op)

def _fts_delete_fact(conn: sqlite3.Connection, fact_id: int) -> None:
    try:
        conn.execute("DELETE FROM facts_fts WHERE fact_id=?", (int(fact_id),))
    except sqlite3.OperationalError:
        pass

def _fts_sync_fact(conn: sqlite3.Connection, fact_id: int, scope_id: str, namespace: str, key: str, value_json: str, kind: str) -> None:
    try:
        conn.execute("DELETE FROM facts_fts WHERE fact_id=?", (int(fact_id),))
        val_txt = str(_decode_json_val(value_json) or "")[:8000]
        conn.execute(
            "INSERT INTO facts_fts(fact_id, scope_id, namespace, key, value_text, kind) VALUES(?, ?, ?, ?, ?, ?)",
            (int(fact_id), str(scope_id), str(namespace), str(key), val_txt, str(kind)),
        )
    except sqlite3.OperationalError:
        pass

def _backfill_facts_fts(conn: sqlite3.Connection, scope_id: str) -> bool:
    """Ensure active/verified facts for scope_id are indexed in facts_fts; return False if FTS5 unavailable."""
    try:
        conn.execute("SELECT 1 FROM facts_fts LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        return False
    missing = conn.execute(
        "SELECT f.id, f.scope_id, f.namespace, f.key, f.value_json, f.kind FROM facts f"
        " WHERE f.scope_id=? AND f.status IN ('active', 'verified')"
        " AND NOT EXISTS (SELECT 1 FROM facts_fts ff WHERE ff.fact_id=f.id)",
        (scope_id,),
    ).fetchall()
    for r in missing:
        _fts_sync_fact(conn, int(r["id"]), str(r["scope_id"]), str(r["namespace"]), str(r["key"]), str(r["value_json"]), str(r["kind"]))
    return True

def fact_search(
    conn: sqlite3.Connection,
    scope_id: str,
    query: str = "",
    *,
    max_tokens: int = 1500,
    namespace: str | None = None,
    kind: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Relevance-ranked, token-budgeted fact search via FTS5 with graceful LIKE fallback."""
    sc_id = str(scope_id or "").strip()
    if not sc_id:
        return {"ok": False, "error": "scope_id is required", "facts": [], "count": 0, "total_matches": 0, "tokens_est": 0, "used_fts5": False}
    q_raw = str(query or "").strip()
    lim = max(1, min(int(limit or 50), 200))
    tok_budget = max(64, int(max_tokens or 1500))
    ns = str(namespace).strip().lower() if namespace else ""
    kd = str(kind).strip().lower() if kind else ""
    terms = [t for t in re.findall(r"[A-Za-z0-9_.-]+", q_raw) if t]
    rows: list[sqlite3.Row] = []
    used_fts5 = False

    if terms and _backfill_facts_fts(conn, sc_id):
        fts_q = " OR ".join(f'"{t.replace(chr(34), "")}"*' for t in terms[:12])
        sql = (
            "SELECT f.*, bm25(facts_fts) AS rank FROM facts_fts"
            " JOIN facts f ON f.id = facts_fts.fact_id"
            " WHERE facts_fts MATCH ? AND f.scope_id=? AND f.status IN ('active', 'verified')"
        )
        params: list[Any] = [fts_q, sc_id]
        if ns:
            sql += " AND f.namespace=?"
            params.append(ns)
        if kd:
            sql += " AND f.kind=?"
            params.append(kd)
        sql += " ORDER BY rank ASC, f.confidence DESC, f.id DESC LIMIT ?"
        params.append(lim)
        try:
            rows = conn.execute(sql, params).fetchall()
            used_fts5 = True
        except sqlite3.OperationalError:
            rows = []

    if not rows:
        sql = "SELECT * FROM facts WHERE scope_id=? AND status IN ('active', 'verified')"
        params = [sc_id]
        if ns:
            sql += " AND namespace=?"
            params.append(ns)
        if kd:
            sql += " AND kind=?"
            params.append(kd)
        if terms:
            conds = []
            for t in terms[:8]:
                pat = f"%{t}%"
                conds.append("(lower(key) LIKE lower(?) OR lower(value_json) LIKE lower(?) OR lower(namespace) LIKE lower(?) OR lower(kind) LIKE lower(?))")
                params.extend([pat, pat, pat, pat])
            sql += " AND (" + " OR ".join(conds) + ")"
        sql += " ORDER BY confidence DESC, id DESC LIMIT ?"
        params.append(lim)
        rows = conn.execute(sql, params).fetchall()

    packed: list[dict[str, Any]] = []
    tokens_used = 0
    for r in rows:
        item = _format_fact(r)
        est = max(8, (len(item["key"]) + len(str(item["value"])) + 24) // 4)
        if packed and tokens_used + est > tok_budget:
            break
        packed.append(item)
        tokens_used += est
    return {"ok": True, "facts": packed, "count": len(packed), "total_matches": len(rows), "tokens_est": tokens_used, "used_fts5": used_fts5}

def matching_fact_subscribers(conn: sqlite3.Connection, scope_id: str, fact_key: str) -> list[dict[str, Any]]:
    """Return dormant/waiting/pending/blocked steps in scope_id whose subscribe_facts_json matches fact_key."""
    fk = str(fact_key or "").strip().lower()
    if not (scope_id and fk):
        return []
    rows = conn.execute(
        "SELECT s.*, r.state AS roster_state, r.role_name AS roster_role_name"
        " FROM steps s LEFT JOIN roster r ON s.scope_id=r.scope_id AND s.child_session=r.child_session"
        " WHERE s.scope_id=? AND COALESCE(s.subscribe_facts_json, '[]') NOT IN ('', '[]')"
        " AND (s.status IN ('pending', 'waiting', 'blocked') OR r.state IN ('waiting', 'dormant', 'idle', 'sleeping'))"
        " ORDER BY s.step_id ASC",
        (scope_id,),
    ).fetchall()
    matches: list[dict[str, Any]] = []
    for r in rows:
        subs = _decode_json_val(r["subscribe_facts_json"])
        if not isinstance(subs, list):
            continue
        matched = False
        for pat_raw in subs:
            pat = str(pat_raw or "").strip().lower()
            if not pat:
                continue
            if pat == "*" or pat == fk or (pat.endswith("*") and fk.startswith(pat[:-1])):
                matched = True
                break
        if matched:
            d = dict(r)
            d["subscribed_facts"] = subs
            matches.append(d)
    return matches

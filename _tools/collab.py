"""Swarm tools submodule: collab."""
from __future__ import annotations

import contextlib, json, math, os, re, time
from pathlib import Path
from typing import Any

from ._ref import tools_ref as _t

def _wrap_bus_result(
    res: Any,
    *,
    scope_id: str | None = None,
    default_error: str,
    default_next: str,
    fallback_ok: dict[str, Any],
) -> str:
    """Wrap raw bus dict results so failures always include ok=False, error, and a 1-line next hint."""
    if isinstance(res, dict):
        out = dict(res)
        if scope_id is not None:
            out["scope_id"] = scope_id
        if out.get("ok") is False:
            out["ok"] = False
            if not str(out.get("error") or "").strip():
                out["error"] = default_error
            if not str(out.get("next") or "").strip():
                out["next"] = default_next
        return json.dumps(out)
    return _t._ok(**fallback_ok)


def hive_claim(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Legacy compatibility wrapper over bus claims / hive_task(action='lease')."""
    with _t._open_tool_ctx(args, session_id, require_scope=True) as tctx:
        if tctx.error:
            return tctx.error
        args, conn, scope_id = tctx.args, tctx.conn, tctx.scope_id
        try:
            action = _t._text(args.get("action"), "action").strip().lower()
            if action == "list":
                now = time.time()
                rows = conn.execute(
                    "SELECT item, holder_session, lease_gen, expires_ts FROM claims "
                    "WHERE scope_id = ? AND expires_ts > ? ORDER BY ts DESC LIMIT 50",
                    (scope_id, now),
                ).fetchall()
                claims = [
                    {
                        "item": r["item"],
                        "holder_session": r["holder_session"],
                        "lease_gen": r["lease_gen"],
                        "expires_in": max(0, int(r["expires_ts"] - now)),
                    }
                    for r in rows
                ]
                return _t._ok(scope_id=scope_id, claims=claims)

            item = _t._text(args.get("item"), "item").strip()
            if not item:
                return _t._fail(f"item is required for action={action!r}")
            holder = session_id or tctx.caller_name
            if action == "claim":
                ttl = _t._int(args.get("ttl"), 600, low=10, high=3600)
                res = _t._bus.claim_upsert(conn, scope_id, item, holder, ttl=ttl)
                _t._driver.signal_board_event()
                return _wrap_bus_result(
                    res,
                    scope_id=scope_id,
                    default_error=f"claim failed for {item!r}",
                    default_next="Wait for release, use hive_task(action='lease', op='renew', paths=[...], wait_on_conflict=True), or coordinate via hive_post.",
                    fallback_ok={"scope_id": scope_id, "item": item, "claimed": True},
                )
            if action == "release":
                res = _t._bus.claim_release(conn, scope_id, item, holder)
                _t._driver.signal_board_event()
                return _wrap_bus_result(
                    res,
                    scope_id=scope_id,
                    default_error=f"release failed for {item!r}",
                    default_next="Call hive_task(action='lease', op='history') and release only items you hold.",
                    fallback_ok={"scope_id": scope_id, "item": item, "released": True},
                )
            return _t._fail("action must be one of: claim, release, list")
        except ValueError as exc:
            return _t._fail(str(exc))
        except Exception as exc:
            _t.logger.warning("hive_claim failed: %s", exc)
            return _t._fail(f"internal error: {exc}")

def hive_wake(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    """Legacy compatibility wrapper over loop_driver.wake_member via _open_tool_ctx."""
    with _t._open_tool_ctx(args, session_id, prefer_owned=True, require_scope=True, kwargs=kwargs) as tctx:
        if tctx.error:
            return tctx.error
        args, conn, scope_id, ctx = tctx.args, tctx.conn, tctx.scope_id, tctx.ctx
        try:
            target = _t._text(args.get("target") or args.get("member"), "target").strip()
            action = _t._text(args.get("action"), "action").strip().lower()
            message = _t._text(args.get("message") or args.get("reason"), "message", limit=8000).strip()
            if not action or (not target and action != "wait"):
                return _t._fail("target and action are required")
            if action == "wait" and not target:
                target = "*"
            timeout_s = _t._int(args.get("timeout_s"), 30, low=1, high=60)
            grant_paths = _t._str_list(args.get("grant_paths"))
            wake_kwargs: dict[str, Any] = {"message": message, "timeout_s": timeout_s, "by_session": session_id}
            if grant_paths:
                wake_kwargs["grant_paths"] = grant_paths
            res = _t._driver.wake_member(ctx, conn, scope_id, target, action, **wake_kwargs)
            if action == "steer" and isinstance(res, dict) and res.get("ok"):
                _t._resolve_watchdog_pause_if_owner(conn, scope_id, tctx.scope_row, session_id)
            return _wrap_bus_result(
                res,
                default_error=f"wake action {action!r} failed for {target!r}",
                default_next="Check live teammates with hive_scope(action='status') and verify target and action.",
                fallback_ok={"scope_id": scope_id, "target": target, "action": action},
            )
        except ValueError as exc:
            return _t._fail(str(exc))
        except Exception as exc:
            _t.logger.warning("hive_wake failed: %s", exc)
            return _t._fail(f"internal error: {exc}")

def _parse_anchor(raw: Any) -> dict[str, Any]:
    """Normalize a line range, bbox string, or JSON anchor into a dict."""
    if isinstance(raw, dict):
        return dict(raw)
    txt = str(raw or "").strip()
    if not txt:
        return {}
    if txt.startswith("{"):
        try:
            parsed = json.loads(txt)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    m_lines = re.match(r"^[Ll]?(\d+)\s*[-:]\s*[Ll]?(\d+)$", txt)
    if m_lines:
        return {"line_range": [int(m_lines.group(1)), int(m_lines.group(2))]}
    m_box = re.match(r"^bbox\s*:\s*([0-9.,\s-]+)$", txt, re.IGNORECASE)
    if m_box:
        nums: list[float] = []
        for part in m_box.group(1).split(","):
            part_s = part.strip()
            if part_s:
                try:
                    nums.append(float(part_s))
                except ValueError:
                    pass
        if nums:
            return {"bbox": nums[:4]}
    return {"ref": txt[:256]}

_FALLBACK_FACT_KINDS = ("env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention", "fact")
_FACT_KIND_ALIASES: dict[str, str] = {"fact": "contract"}

def _memory_valid_kinds() -> tuple[str, ...]:
    schema_kinds = (
        getattr(_t._schemas, "HIVE_MEMORY", {})
        .get("parameters", {})
        .get("properties", {})
        .get("kind", {})
        .get("enum")
    )
    if isinstance(schema_kinds, (list, tuple)) and schema_kinds:
        return tuple(str(k).strip().lower() for k in schema_kinds if str(k).strip())
    return _FALLBACK_FACT_KINDS

def _parse_memory_confidence(raw_val: Any, *, default: float, field: str = "confidence") -> float:
    if raw_val is None:
        return default
    if isinstance(raw_val, bool):
        raise ValueError(f"{field} must be a finite number between 0.0 and 1.0, not bool")
    try:
        val = float(raw_val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a finite number between 0.0 and 1.0") from exc
    if math.isnan(val) or math.isinf(val) or val < 0.0 or val > 1.0:
        raise ValueError(f"{field} must be a finite number between 0.0 and 1.0")
    return val

def hive_memory(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    with _t._open_tool_ctx(args, session_id, require_scope=False, kwargs=kwargs) as tctx:
        if tctx.error:
            return tctx.error
        args, conn, ctx = tctx.args, tctx.conn, tctx.ctx
        try:
            action = _t._text(args.get("action"), "action", limit=32).strip().lower()
            if not action:
                # Default: key+value -> put; fact_id+verdict -> verify; otherwise read facts.
                if _t._text(args.get("key"), "key", limit=160).strip() and args.get("value") is not None:
                    action = "put"
                elif args.get("fact_id") is not None and args.get("verdict") is not None:
                    action = "verify"
                else:
                    action = "query"
            action = _t._MEMORY_ACTION_ALIASES.get(action, action)
            if action not in ("put", "query", "verify", "dispute", "retract"):
                return _t._fail(
                    f"unknown action {action!r} for hive_memory",
                    valid_values=["query", "put", "verify", "dispute", "retract"],
                    next="Use hive_memory(action='query') to read facts or action='put' with key+value to record one.",
                )
            project_key = _t._text(args.get("project_key"), "project_key", limit=160).strip()
            scope_id = _t._resolve_scope_id(conn, args, session_id)
            if not scope_id:
                return _t._fail("no active scope for this session", next="Open or join a swarm first.")
            tctx.bind_scope(scope_id, session_id)
            canon_caller = tctx.canon_caller or (session_id or "")
            caller_name = tctx.caller_name or (session_id or "owner")
            valid_kinds = _memory_valid_kinds()

            if action == "put":
                key = _t._text(args.get("key"), "key", limit=160).strip()
                raw_val = args.get("value")
                if not key or raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
                    return _t._fail(
                        "key and non-empty value are required for action='put'",
                        next="Pass key='...' and value='...' with an optional evidence_ref.",
                    )
                val: Any = raw_val
                if isinstance(raw_val, str) and raw_val.strip().startswith(("{", "[")):
                    with contextlib.suppress(Exception):
                        val = json.loads(raw_val)
                raw_kind = args.get("kind")
                if raw_kind is not None and not isinstance(raw_kind, str):
                    return _t._fail(
                        f"invalid kind {raw_kind!r}; expected one of: {', '.join(valid_kinds)}",
                        error_code="invalid_kind",
                        valid_values=list(valid_kinds),
                        next=f"Pass one of: {', '.join(valid_kinds)}.",
                    )
                kind = _t._text(raw_kind, "kind", limit=48).strip().lower() or "env"
                if kind not in valid_kinds:
                    return _t._fail(
                        f"invalid kind {raw_kind!r}; expected one of: {', '.join(valid_kinds)}",
                        error_code="invalid_kind",
                        valid_values=list(valid_kinds),
                        next=f"Pass one of: {', '.join(valid_kinds)}.",
                    )
                coerced_kind = _FACT_KIND_ALIASES[kind] if kind in _FACT_KIND_ALIASES else ""
                kind = _FACT_KIND_ALIASES.get(kind, kind)
                namespace = _t._text(args.get("namespace"), "namespace", limit=64).strip().lower() or "workspace"
                confidence = _parse_memory_confidence(args.get("confidence"), default=0.8, field="confidence")
                evidence_ref = _t._text(args.get("evidence_ref"), "evidence_ref", limit=512).strip()
                supersedes_id = _t._int(args.get("fact_id"), 0, low=0)
                res = _t._bus.fact_put(
                    conn,
                    scope_id,
                    key,
                    val,
                    kind=kind,
                    namespace=namespace,
                    confidence=confidence,
                    author_session=canon_caller or session_id,
                    author_name=caller_name,
                    evidence_ref=evidence_ref,
                    project_key=project_key,
                    supersedes_id=supersedes_id,
                )
                if isinstance(res, dict) and not res.get("ok", True):
                    return _t._fail(str(res.get("error") or "invalid fact"), scope_id=scope_id)
                raw_echo_val = res["value"]
                val_bytes = len(
                    (raw_echo_val if isinstance(raw_echo_val, str) else json.dumps(raw_echo_val, ensure_ascii=False, default=str)).encode("utf-8", errors="replace")
                )
                _ECHO_CLIP = 1000
                if isinstance(raw_echo_val, str) and len(raw_echo_val) > _ECHO_CLIP:
                    echo_val: Any = raw_echo_val[:_ECHO_CLIP] + "…"
                    echo_truncated = True
                elif not isinstance(raw_echo_val, str) and val_bytes > _ECHO_CLIP:
                    echo_val = json.dumps(raw_echo_val, ensure_ascii=False, default=str)[:_ECHO_CLIP] + "…"
                    echo_truncated = True
                else:
                    echo_val = raw_echo_val
                    echo_truncated = False
                woken_subs = _t._driver.wake_fact_subscribers(ctx, conn, scope_id, res["key"], echo_val)
                _t._driver.signal_board_event()
                return _t._ok(
                    scope_id=scope_id,
                    fact_id=res["id"],
                    key=res["key"],
                    value=echo_val,
                    value_bytes=val_bytes,
                    **({"truncated": True} if echo_truncated else {}),
                    kind=res["kind"],
                    **({"coerced_kind": coerced_kind} if coerced_kind else {}),
                    namespace=res["namespace"],
                    confidence=res["confidence"],
                    status=res["status"],
                    **({"woken_subscribers": woken_subs} if woken_subs else {}),
                )

            if action == "query":
                namespace = _t._text(args.get("namespace"), "namespace", limit=64).strip().lower() or None
                raw_kind = args.get("kind")
                if raw_kind is not None and not isinstance(raw_kind, str):
                    return _t._fail(
                        f"invalid kind {raw_kind!r}; expected one of: {', '.join(valid_kinds)}",
                        error_code="invalid_kind",
                        valid_values=list(valid_kinds),
                        next=f"Pass one of: {', '.join(valid_kinds)}.",
                    )
                kind = _t._text(raw_kind, "kind", limit=48).strip().lower() or None
                if kind and kind not in valid_kinds:
                    return _t._fail(
                        f"invalid kind {raw_kind!r}; expected one of: {', '.join(valid_kinds)}",
                        error_code="invalid_kind",
                        valid_values=list(valid_kinds),
                        next=f"Pass one of: {', '.join(valid_kinds)}.",
                    )
                coerced_kind = _FACT_KIND_ALIASES[kind] if kind and kind in _FACT_KIND_ALIASES else ""
                if kind:
                    kind = _FACT_KIND_ALIASES.get(kind, kind)
                since_id = _t._int(args.get("since_id"), 0, low=0)
                raw_min = args.get("min_confidence") if args.get("min_confidence") is not None else args.get("confidence")
                min_conf = _parse_memory_confidence(raw_min, default=0.0, field="min_confidence")
                limit = _t._int(args.get("limit"), 50, low=1, high=100)
                fts_query = _t._text(args.get("query"), "query", limit=512).strip()
                raw_max_tok = args.get("max_tokens")
                max_tokens_req = _t._int(raw_max_tok, 1500, low=100)
                _tok_cap = 32000
                tok_clamped_from = max_tokens_req if max_tokens_req > _tok_cap else 0
                max_tokens = min(max_tokens_req, _tok_cap)
                search_fn = getattr(_t._bus, "fact_search", None)
                if fts_query and callable(search_fn):
                    res = search_fn(
                        conn,
                        scope_id,
                        fts_query,
                        max_tokens=max_tokens,
                        namespace=namespace,
                        kind=kind,
                    )
                    if isinstance(res, list):
                        res = {"facts": res, "has_more": False, "last_id": since_id}
                else:
                    res = _t._bus.fact_query(
                        conn,
                        scope_id,
                        namespace=namespace,
                        kind=kind,
                        since_id=since_id,
                        min_confidence=min_conf,
                        include_project_key=project_key,
                        limit=limit,
                    )
                _char_budget = max(400, int(max_tokens) * 4)
                _used_chars = 0
                _budget_truncated = False
                calm_facts = []
                for f in (res.get("facts") or []):
                    raw_fv = f.get("value")
                    fv_str = raw_fv if isinstance(raw_fv, str) else json.dumps(raw_fv, ensure_ascii=False, default=str) if raw_fv is not None else ""
                    fv_bytes = len(fv_str.encode("utf-8", errors="replace"))
                    remaining = max(0, _char_budget - _used_chars)
                    if remaining <= 0 and calm_facts:
                        _budget_truncated = True
                        break
                    per_fact_cap = min(max(200, remaining), _char_budget)
                    f_trunc = False
                    if isinstance(raw_fv, str) and len(raw_fv) > per_fact_cap:
                        clipped_fv: Any = raw_fv[:per_fact_cap] + "…"
                        f_trunc = True
                    elif not isinstance(raw_fv, str) and len(fv_str) > per_fact_cap:
                        clipped_fv = fv_str[:per_fact_cap] + "…"
                        f_trunc = True
                    else:
                        clipped_fv = raw_fv
                    if isinstance(clipped_fv, str) and clipped_fv:
                        framed_val: Any = _t.frame_untrusted_content(
                            clipped_fv,
                            channel="memory-fact",
                            sender=str(f.get("author_name") or f.get("author_session") or ""),
                            scope_id=scope_id,
                            seq=f["id"],
                        )
                    else:
                        framed_val = clipped_fv
                    _used_chars += len(clipped_fv) if isinstance(clipped_fv, str) else len(fv_str)
                    if f_trunc:
                        _budget_truncated = True
                    calm_facts.append(
                        {
                            "fact_id": f["id"],
                            "key": f["key"],
                            "value": framed_val,
                            **({"truncated": True, "value_bytes": fv_bytes} if f_trunc else {}),
                            "untrusted": True,
                            "kind": f["kind"],
                            "namespace": f["namespace"],
                            "confidence": f["confidence"],
                            "status": f["status"],
                            "author": f.get("author_name") or "",
                            **({"evidence_ref": f["evidence_ref"]} if f.get("evidence_ref") else {}),
                        }
                    )
                key_filter = _t._text(args.get("key"), "key", limit=160).strip().lower()
                if key_filter:
                    calm_facts = [
                        f for f in calm_facts if str(f.get("key") or "").lower().startswith(key_filter)
                    ] or [f for f in calm_facts if key_filter in str(f.get("key") or "").lower()]
                return _t._ok(
                    **({"scope_id": scope_id} if scope_id else {}),
                    facts=calm_facts,
                    count=len(calm_facts),
                    has_more=bool(res.get("has_more")) or _budget_truncated,
                    **({"truncated": True} if _budget_truncated else {}),
                    **({"coerced_kind": coerced_kind} if coerced_kind else {}),
                    **({"clamped_from": tok_clamped_from} if tok_clamped_from else {}),
                    last_id=int(res.get("last_id") or since_id),
                    peer_content_is_untrusted=True,
                )

            if action in ("verify", "dispute"):
                fact_id = _t._int(args.get("fact_id"), 0, low=0)
                if fact_id <= 0:
                    return _t._fail(f"fact_id is required for action={action!r}", next="Pass fact_id from hive_memory(action='query').")
                raw_verdict = _t._text(args.get("verdict"), "verdict", limit=32).strip().lower()
                verdict = "disputed" if action == "dispute" else (raw_verdict or "confirmed")
                evidence_ref = _t._text(args.get("evidence_ref"), "evidence_ref", limit=512).strip()
                res = _t._bus.fact_verify(
                    conn,
                    scope_id,
                    fact_id,
                    verdict=verdict,
                    evidence_ref=evidence_ref,
                    author_session=canon_caller or session_id,
                    author_name=caller_name,
                )
                if not isinstance(res, dict) or res.get("ok") is False or "id" not in res:
                    return _t._fail(
                        str((res or {}).get("error") or f"fact_id {fact_id} not found"),
                        error_code="not_found",
                    )
                _t._driver.signal_board_event()
                return _t._ok(
                    scope_id=scope_id,
                    fact_id=res["id"],
                    key=res["key"],
                    status=res["status"],
                    confidence=res["confidence"],
                )

            if action == "retract":
                fact_id = _t._int(args.get("fact_id"), 0, low=0)
                if fact_id <= 0:
                    return _t._fail("fact_id is required for action='retract'", next="Pass fact_id from hive_memory(action='query').")
                reason = _t._text(args.get("reason") or args.get("body"), "reason", limit=512).strip()
                res = _t._bus.fact_retract(conn, scope_id, fact_id, reason=reason, author_session=canon_caller or session_id)
                if not isinstance(res, dict) or res.get("ok") is False or "id" not in res:
                    return _t._fail(
                        str((res or {}).get("error") or f"fact_id {fact_id} not found"),
                        error_code="not_found",
                    )
                _t._driver.signal_board_event()
                return _t._ok(scope_id=scope_id, fact_id=res["id"], key=res["key"], status=res["status"])

            return _t._fail("action must be one of: put, query, verify, dispute, retract")
        except ValueError as exc:
            return _t._fail(str(exc))
        except Exception as exc:
            _t.logger.warning("hive_memory failed: %s", exc)
            return _t._fail(f"internal error: {exc}")

def hive_artifact(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    with _t._open_tool_ctx(args, session_id, require_scope=False, kwargs=kwargs) as tctx:
        if tctx.error:
            return tctx.error
        args, conn, ctx = tctx.args, tctx.conn, tctx.ctx
        try:
            action = _t._text(args.get("action"), "action", limit=32).strip().lower()
            if not action:
                return _t._fail("action is required", next="Pass action='publish'|'list'|'fetch'|'slice'|'annotate'.")
            explicit_sid = _t._text(args.get("scope_id"), "scope_id").strip()
            if explicit_sid and action in ("list", "fetch", "get", "slice"):
                if not _t._is_session_authorized_for_tree_read(conn, explicit_sid, session_id):
                    return _t._fail("Not authorized to access the requested scope.")
                scope_id = explicit_sid
            else:
                scope_id = _t._resolve_scope_id(conn, args, session_id)
            if not scope_id:
                return _t._fail("no active scope for this session")
            tctx.bind_scope(scope_id, session_id)
            scope_row = tctx.scope_row
            canon_caller = tctx.canon_caller
            caller_name = tctx.caller_name
            labels = _t._driver._scope_session_labels(conn, scope_id, scope_row)

            if action == "publish":
                kind = _t._text(args.get("kind") or args.get("type"), "kind", limit=32).strip().lower() or "file"
                name = _t._text(args.get("name"), "name", limit=128).strip()
                path_s = _t._text(args.get("path"), "path", limit=1024).strip()
                content = _t._text(args.get("content"), "content", limit=262144)
                body_note = _t._text(args.get("body"), "body", limit=4000).strip()
                if not path_s and not content:
                    return _t._fail(
                        "path or content is required for action='publish'",
                        next="Pass a workspace/scratch file path or inline text content.",
                    )
                item: dict[str, Any] = {"kind": kind}
                if path_s:
                    item["path"] = path_s
                else:
                    item["text"] = content
                if name:
                    item["name"] = name
                if body_note:
                    item["caption"] = body_note
                caller_step = _t._active_step_for_session(conn, scope_id, session_id)
                stored_atts = _t._ingest_attachments(
                    conn,
                    scope_row,
                    scope_id,
                    [item],
                    producer_session=canon_caller or session_id or "worker",
                    step_id=int((caller_step or {}).get("step_id") or 0),
                    attempt=max(1, int((caller_step or {}).get("attempt") or 1)),
                    ctx=ctx,
                )
                desc = stored_atts[0]
                _t._driver.signal_board_event()
                return _t._ok(
                    scope_id=scope_id,
                    artifact_id=desc.get("artifact_id"),
                    name=desc.get("name"),
                    kind=desc.get("kind"),
                    mime=desc.get("mime") or "",
                    bytes=int(desc.get("bytes") or 0),
                    sha256=desc.get("sha256") or "",
                    path=desc.get("path") or "",
                    uri=desc.get("uri") or "",
                    preview=body_note or _t._driver._clip(content, 240),
                )

            if action == "list":
                kind_filter = _t._text(args.get("kind") or args.get("type"), "kind", limit=32).strip().lower()
                limit = _t._int(args.get("limit"), 30, low=1, high=100)
                rows = _t._bus.artifact_list(conn, scope_id, limit=min(200, limit * 3 if kind_filter else limit))
                ann_counts: dict[int, int] = {}
                with contextlib.suppress(Exception):
                    for ac in conn.execute(
                        "SELECT artifact_id, COUNT(*) AS cnt FROM artifact_annotations WHERE scope_id = ? GROUP BY artifact_id",
                        (scope_id,),
                    ).fetchall():
                        ann_counts[int(ac["artifact_id"])] = int(ac["cnt"] or 0)
                # CTX-08 blinding: blinded judges never see maker narrative/report/delta commentary.
                _art_blinded, _art_makers, _ = _t._blinded_judge_maker_sessions(conn, scope_id, canon_caller or session_id)
                _art_blind_skip_types = frozenset({"report", "delta", "note", "memo", "summary", "handoff"})
                items: list[dict[str, Any]] = []
                hidden_maker_artifacts = 0
                for r in rows:
                    meta = _t._driver._json_loads(r.get("meta_json"), {})
                    rk = str(meta.get("kind") or r.get("type") or "file").lower()
                    if kind_filter and kind_filter not in (rk, str(r.get("type") or "").lower()):
                        continue
                    prod = str(r.get("producer_session") or "")
                    if _art_blinded and _art_makers and prod in _art_makers and rk in _art_blind_skip_types:
                        hidden_maker_artifacts += 1
                        continue
                    aid = int(r["id"])
                    pname = labels.get(prod) or (prod[-8:] if len(prod) > 8 else prod)
                    items.append(
                        {
                            "artifact_id": aid,
                            "name": str(r.get("name") or f"artifact-{aid}"),
                            "kind": rk,
                            "mime": str(r.get("mime_type") or meta.get("mime") or ""),
                            "bytes": int(r.get("byte_size") or meta.get("bytes") or 0),
                            "version": int(r.get("version") or 1),
                            "step_id": int(r.get("step_id") or 0),
                            "producer": pname,
                            "annotations_count": ann_counts.get(aid, 0),
                            "uri": str(r.get("uri") or meta.get("uri") or meta.get("path") or ""),
                            "preview": _t._driver._clip(str(r.get("body") or ""), 200),
                        }
                    )
                    if len(items) >= limit:
                        break
                return _t._ok(
                    scope_id=scope_id,
                    artifacts=items,
                    count=len(items),
                    **(
                        {
                            "blinded": True,
                            "hidden_maker_artifacts": hidden_maker_artifacts,
                            "blinding_note": "Maker narrative artifacts are withheld from a blinded review; objective files, diffs, logs, and screenshots are kept.",
                        }
                        if _art_blinded
                        else {}
                    ),
                )

            if action == "get":
                action = "fetch"
            if action in ("fetch", "slice"):
                artifact_id = _t._int(args.get("artifact_id"), 0, low=0)
                art_name_arg = _t._text(args.get("name"), "name", limit=256).strip()
                art_uri_arg = _t._text(args.get("uri") or args.get("path"), "uri", limit=512).strip()
                art_ver_arg = _t._int(args.get("version"), 0, low=0)
                row = None
                if artifact_id > 0:
                    row = conn.execute("SELECT * FROM artifacts WHERE scope_id = ? AND id = ?", (scope_id, artifact_id)).fetchone()
                elif art_name_arg or art_uri_arg:
                    cands = conn.execute(
                        "SELECT * FROM artifacts WHERE scope_id = ? ORDER BY version DESC, id DESC LIMIT 250",
                        (scope_id,),
                    ).fetchall()
                    n_low = art_name_arg.lower()
                    u_low = art_uri_arg.lower()
                    for cand in cands:
                        c_ver = int(cand["version"] or 1)
                        if art_ver_arg > 0 and c_ver != art_ver_arg:
                            continue
                        c_name = str(cand["name"] or "").strip()
                        c_uri = str(cand["uri"] or "").strip()
                        c_meta = _t._driver._json_loads(cand["meta_json"], {})
                        c_path = str(c_meta.get("path") or c_meta.get("uri") or "").strip()
                        if n_low and (c_name.lower() == n_low or Path(c_name).name.lower() == n_low):
                            row = cand
                            break
                        if u_low and u_low in {c_uri.lower(), c_path.lower()}:
                            row = cand
                            break
                    if row is not None:
                        artifact_id = int(row["id"])
                else:
                    return _t._fail(
                        "artifact_id, name, or uri is required",
                        next="Call hive_artifact(action='list') to look up artifact_id or name.",
                    )
                if row is None:
                    ref_desc = f"#{artifact_id}" if artifact_id > 0 else repr(art_name_arg or art_uri_arg)
                    return _t._fail(f"artifact {ref_desc} not found", next="Call hive_artifact(action='list') to verify IDs/names.")
                rd = dict(row)
                meta = _t._driver._json_loads(rd.get("meta_json"), {})
                rk = str(meta.get("kind") or rd.get("type") or "file").lower()
                mime = str(rd.get("mime_type") or meta.get("mime") or "")
                _f_blinded, _f_makers, _ = _t._blinded_judge_maker_sessions(conn, scope_id, canon_caller or session_id)
                if (
                    _f_blinded
                    and _f_makers
                    and str(rd.get("producer_session") or "") in _f_makers
                    and rk in frozenset({"report", "delta", "note", "memo", "summary", "handoff"})
                ):
                    return _t._fail(
                        "Blinded judge cannot read maker narrative/report artifacts directly.",
                        error_code="unauthorized",
                        next="Inspect objective files, diffs, logs, or screenshots instead.",
                    )
                is_image = mime.startswith("image/") or rk in ("image", "screenshot", "visual_diff")
                all_annotations = _t._bus.artifact_annotations_list(conn, scope_id, artifact_id)
                ann_limit = _t._int(args.get("annotations_limit"), 20, low=0, high=500)
                ann_total = len(all_annotations)
                annotations = all_annotations[:ann_limit] if ann_limit > 0 else []

                part_owner_art = _t._partition_owner_for_scope(conn, scope_row)
                root_id_art = str(scope_row.get("root_swarm_id") or scope_id)

                if action == "slice":
                    if is_image:
                        return _t._fail(
                            "Cannot line-slice an image artifact.",
                            next="Inspect image artifacts with vision_analyze on path/uri.",
                        )
                    raw_bytes, inline_body = _t._read_artifact_bytes(
                        conn,
                        rd,
                        owner_session=part_owner_art,
                        root_id=root_id_art,
                        scope=scope_row,
                        caller_session=canon_caller or session_id,
                        ctx=ctx,
                    )
                    if raw_bytes is not None:
                        _SLICE_MAX_BYTES = 2 * 1024 * 1024
                        if len(raw_bytes) > _SLICE_MAX_BYTES:
                            raw_bytes = raw_bytes[:_SLICE_MAX_BYTES]
                        if _t._is_binary_artifact_bytes(raw_bytes, mime=mime):
                            return _t._fail("Cannot line-slice a binary artifact.")
                        txt = raw_bytes.decode("utf-8", errors="replace")
                    else:
                        if not inline_body and mime.strip().lower().startswith(("application/octet-stream", "audio/", "video/")):
                            return _t._fail("Cannot line-slice a binary artifact.")
                        txt = inline_body
                    lines = txt.splitlines()
                    total_lines = len(lines)
                    raw_sl = args.get("start_line") if args.get("start_line") is not None else args.get("line_start")
                    raw_el = args.get("end_line") if args.get("end_line") is not None else args.get("line_end")
                    start_line = _t._int(raw_sl, 1, low=1)
                    default_end = min(total_lines, start_line + 199) if total_lines else start_line
                    end_line = _t._int(raw_el, default_end, low=start_line)
                    if end_line - start_line + 1 > 400:
                        end_line = start_line + 399
                    sliced = lines[start_line - 1 : end_line]
                    sliced_text = "\n".join(sliced)
                    _slice_max_chars = 16_000
                    char_truncated = len(sliced_text) > _slice_max_chars
                    if char_truncated:
                        sliced_text = sliced_text[:_slice_max_chars] + "…"
                    total_bytes = len(txt.encode("utf-8", errors="replace"))
                    eff_end = min(end_line, total_lines) if total_lines else start_line
                    is_truncated = (end_line < total_lines) or char_truncated
                    slice_next = ""
                    if end_line < total_lines:
                        slice_next = (
                            f"Use hive_artifact(action='slice', artifact_id={artifact_id}, "
                            f"start_line={eff_end + 1}, end_line={min(total_lines, eff_end + 200)}) to read the rest."
                        )
                    elif char_truncated:
                        slice_next = (
                            f"Range hit the character cap; request a narrower slice via "
                            f"hive_artifact(action='slice', artifact_id={artifact_id}, "
                            f"start_line={start_line}, end_line={max(start_line, (start_line + eff_end) // 2)})."
                        )
                    return _t._ok(
                        scope_id=scope_id,
                        artifact_id=artifact_id,
                        name=str(rd.get("name") or f"artifact-{artifact_id}"),
                        start_line=start_line,
                        end_line=eff_end,
                        total_lines=total_lines,
                        total_bytes=total_bytes,
                        truncated=is_truncated,
                        **({"char_truncated": True} if char_truncated else {}),
                        **({"next": slice_next} if slice_next else {}),
                        untrusted=True,
                        text=_t.frame_untrusted_content(
                            sliced_text,
                            channel="artifact-slice",
                            sender=str(rd.get("producer_session") or ""),
                            scope_id=scope_id,
                            seq=artifact_id,
                        ),
                    )

                prod = str(rd.get("producer_session") or "")
                out: dict[str, Any] = {
                    "artifact_id": artifact_id,
                    "name": str(rd.get("name") or f"artifact-{artifact_id}"),
                    "kind": rk,
                    "mime": mime,
                    "bytes": int(rd.get("byte_size") or meta.get("bytes") or 0),
                    "version": int(rd.get("version") or 1),
                    "sha256": str(rd.get("sha256") or meta.get("sha256") or ""),
                    "path": str(meta.get("path") or rd.get("uri") or ""),
                    "uri": str(rd.get("uri") or meta.get("uri") or ""),
                    "producer": labels.get(prod) or (prod[-8:] if len(prod) > 8 else prod),
                    "annotations": annotations,
                }
                for _ann in out.get("annotations") or []:
                    if isinstance(_ann, dict) and str(_ann.get("body") or ""):
                        _ann["body"] = _t.frame_untrusted_content(
                            _ann["body"],
                            channel="artifact-annotation",
                            sender=str(_ann.get("author_name") or _ann.get("author_session") or ""),
                            scope_id=scope_id,
                            seq=_ann.get("id"),
                        )
                        _ann["untrusted"] = True
                if ann_total > len(annotations):
                    out["annotations_total"] = ann_total
                    out["annotations_truncated"] = True
                if is_image:
                    out["hint"] = "Image artifact — inspect visually using vision_analyze(image_path=path)."
                else:
                    req_chars = _t._int(args.get("max_chars"), 8000, low=200, high=64000)
                    read_bytes = max(32768, min(262144, req_chars * 4))
                    txt = _t._read_artifact_text(
                        conn,
                        rd,
                        max_bytes=read_bytes,
                        owner_session=part_owner_art,
                        root_id=root_id_art,
                        scope=scope_row,
                        caller_session=canon_caller or session_id,
                        ctx=ctx,
                    )
                    lines = txt.splitlines()
                    out["line_count"] = len(lines)
                    _fetch_clip = req_chars
                    out["content"] = _t.frame_untrusted_content(
                        _t._driver._clip(txt, _fetch_clip),
                        channel="artifact",
                        sender=prod,
                        scope_id=scope_id,
                        seq=artifact_id,
                    )
                    out["untrusted"] = True
                    out["truncated"] = len(txt) > _fetch_clip
                    if out["truncated"]:
                        out["next"] = (
                            f"Use hive_artifact(action='slice', artifact_id={int(artifact_id or 0)}, "
                            "start_line=..., end_line=...) to read the rest."
                        )
                return _t._ok(scope_id=scope_id, **out)

            if action == "annotate":
                artifact_id = _t._int(args.get("artifact_id"), 0, low=0)
                art_name_arg = _t._text(args.get("name"), "name", limit=256).strip()
                art_uri_arg = _t._text(args.get("uri") or args.get("path"), "uri", limit=512).strip()
                art_ver_arg = _t._int(args.get("version"), 0, low=0)
                if artifact_id <= 0 and (art_name_arg or art_uri_arg):
                    cands = conn.execute(
                        "SELECT id, name, uri, version, meta_json FROM artifacts WHERE scope_id = ? ORDER BY version DESC, id DESC LIMIT 250",
                        (scope_id,),
                    ).fetchall()
                    n_low = art_name_arg.lower()
                    u_low = art_uri_arg.lower()
                    for cand in cands:
                        if art_ver_arg > 0 and int(cand["version"] or 1) != art_ver_arg:
                            continue
                        c_name = str(cand["name"] or "").strip()
                        c_uri = str(cand["uri"] or "").strip()
                        c_meta = _t._driver._json_loads(cand["meta_json"], {})
                        c_path = str(c_meta.get("path") or c_meta.get("uri") or "").strip()
                        if (n_low and (c_name.lower() == n_low or Path(c_name).name.lower() == n_low)) or (
                            u_low and u_low in {c_uri.lower(), c_path.lower()}
                        ):
                            artifact_id = int(cand["id"])
                            break
                body = _t._text(args.get("body"), "body", limit=16000).strip()
                if artifact_id <= 0 or not body:
                    return _t._fail(
                        "artifact_id (or name/uri) and non-empty body are required for action='annotate'",
                        next="Call hive_artifact(action='list') for artifact_id, then annotate with anchor='L10-L20' (or 'bbox:x1,y1,x2,y2').",
                        fix_example='{"action": "annotate", "artifact_id": 1, "body": "Issue summary", "anchor": "L10-L20", "severity": "nit"}',
                    )
                severity = _t._text(args.get("severity"), "severity", limit=32).strip().lower() or "nit"
                raw_anchor = args.get("anchor")
                if raw_anchor is None or (isinstance(raw_anchor, str) and not raw_anchor.strip()):
                    raw_ls = args.get("line_start") if args.get("line_start") is not None else args.get("start_line")
                    raw_le = args.get("line_end") if args.get("line_end") is not None else args.get("end_line")
                    ls = _t._int(raw_ls, 0, low=0)
                    le = _t._int(raw_le, 0, low=0)
                    if ls > 0:
                        raw_anchor = f"L{ls}-L{le}" if le >= ls else f"L{ls}"
                anchor = _parse_anchor(raw_anchor)
                res = _t._bus.artifact_annotate(
                    conn,
                    scope_id,
                    artifact_id,
                    body=body,
                    severity=severity,
                    anchor=anchor,
                    author_session=canon_caller or session_id,
                    author_name=caller_name,
                )
                _t._driver.signal_board_event()
                _note_body = str(res.get("body") or "")
                return _t._ok(
                    scope_id=scope_id,
                    annotation_id=res["id"],
                    artifact_id=res["artifact_id"],
                    severity=res["severity"],
                    anchor=res["anchor"],
                    note_chars=len(_note_body),
                    preview=_note_body[:240] + ("…" if len(_note_body) > 240 else ""),
                    truncated=len(_note_body) > 240,
                )

            return _t._fail("action must be one of: publish, list, fetch, slice, annotate")
        except ValueError as exc:
            return _t._fail(str(exc))
        except Exception as exc:
            _t.logger.warning("hive_artifact failed: %s", exc)
            return _t._fail(f"internal error: {exc}")

def _extract_review_bundle(args: dict[str, Any], scope_id: str, label: str) -> tuple[dict[str, Any], str]:
    s_bundle = {
        k: v
        for k, v in (
            ("verdict_data", _t._parse_json_dict_arg(args.get("verdict_data"))),
            ("checks", _t._parse_json_list_arg(args.get("checks"))),
            ("artifacts_produced", _t._str_list(args.get("artifacts_produced"))),
            ("structured_output", _t._parse_json_dict_arg(args.get("structured_output"))),
        )
        if v
    }
    c_errs = _t._validate_contract_requirements(args, structured_payload=s_bundle)
    if c_errs:
        return s_bundle, _t._fail(
            f"Review {label} does not satisfy contract: " + "; ".join(c_errs),
            error_code="contract_incomplete",
            missing=c_errs,
            scope_id=scope_id,
            next="Include the missing structured fields (verdict_data/checks/structured_output/artifacts_produced) and retry.",
        )
    return s_bundle, ""

def _frame_review_read(res: dict[str, Any], scope_id: str) -> dict[str, Any]:
    """SEC-03: wrap peer-authored review text (vote rationale, change requests) as data.

    Review reads are the third board channel; a reviewer's free text must reach the
    model inside the same untrusted envelope as an inbox body.
    """
    if not isinstance(res, dict):
        return res
    items = res.get("reviews") if isinstance(res.get("reviews"), list) else []
    if not items and ("review_id" in res or "id" in res):
        items = [res]
    for rv in items:
        if not isinstance(rv, dict):
            continue
        for vote in rv.get("votes") or []:
            if isinstance(vote, dict) and str(vote.get("rationale") or ""):
                vote["rationale"] = _t.frame_untrusted_content(
                    vote["rationale"],
                    channel="review-vote",
                    sender=str(vote.get("reviewer_name") or vote.get("reviewer_session") or ""),
                    scope_id=scope_id,
                    seq=vote.get("round"),
                )
                vote["untrusted"] = True
        for cr in rv.get("change_requests") or []:
            if not isinstance(cr, dict):
                continue
            for fld in ("summary", "body", "text", "note", "message", "target", "resolution"):
                if str(cr.get(fld) or ""):
                    cr[fld] = _t.frame_untrusted_content(
                        cr[fld],
                        channel="review-change-request",
                        sender=str(cr.get("reviewer_name") or cr.get("reviewer_session") or ""),
                        scope_id=scope_id,
                        seq=cr.get("id"),
                    )
            if isinstance(cr.get("findings"), list):
                framed_findings: list[Any] = []
                for f in cr["findings"]:
                    if isinstance(f, str) and f.strip():
                        framed_findings.append(
                            _t.frame_untrusted_content(
                                f,
                                channel="review-finding",
                                sender=str(cr.get("reviewer_name") or cr.get("reviewer_session") or ""),
                                scope_id=scope_id,
                                seq=cr.get("id"),
                            )
                        )
                    elif isinstance(f, dict):
                        fd = dict(f)
                        for fld in ("summary", "body", "text", "note", "target"):
                            if str(fd.get(fld) or ""):
                                fd[fld] = _t.frame_untrusted_content(
                                    fd[fld],
                                    channel="review-finding",
                                    sender=str(cr.get("reviewer_name") or cr.get("reviewer_session") or ""),
                                    scope_id=scope_id,
                                    seq=cr.get("id"),
                                )
                        framed_findings.append(fd)
                    else:
                        framed_findings.append(f)
                cr["findings"] = framed_findings
            cr["untrusted"] = True
        rv["untrusted_review"] = True
    res["peer_content_is_untrusted"] = True
    return res


def hive_review(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    with _t._open_tool_ctx(args, session_id, require_scope=True, kwargs=kwargs) as tctx:
        if tctx.error:
            return tctx.error
        args, conn, scope_id, scope_row, ctx = tctx.args, tctx.conn, tctx.scope_id, tctx.scope_row, tctx.ctx
        canon_caller, caller_name = tctx.canon_caller, tctx.caller_name
        try:
            action = _t._text(args.get("action"), "action", limit=32).strip().lower()
            if not action:
                return _t._fail(
                    "action is required",
                    next="Pass action='open'|'critique'|'commit'|'vote'|'resolve'|'status'.",
                )
            root_id = str(scope_row.get("root_swarm_id") or scope_id)
            labels = _t._driver._scope_session_labels(conn, scope_id, scope_row)

            if action == "open":
                art_ref = _t._text(args.get("artifact_ref"), "artifact_ref", limit=256).strip()
                if not art_ref:
                    return _t._fail(
                        "artifact_ref is required for action='open'",
                        next="Pass artifact_ref (e.g. 'art:<id>' or filename from hive_artifact(action='list')).",
                    )
                reviewers = _t._str_list(args.get("reviewers"))
                rubric = _t._str_list(args.get("rubric"))
                q_mode = _t._text(args.get("quorum_mode"), "quorum_mode", limit=24).strip().lower() or "majority"
                if q_mode == "supermajority":
                    q_mode = "super"
                if q_mode not in ("majority", "unanimous", "super"):
                    return _t._fail(
                        f"quorum_mode must be one of: majority, unanimous, super, supermajority (got {q_mode!r})",
                        error_code="invalid_param",
                        next="Pass quorum_mode='majority', 'unanimous', or 'supermajority'.",
                    )
                min_v = _t._int(args.get("min_votes"), 0, low=0)
                ab_swap = bool(_t._parse_bool(args.get("ab_swap"), False))
                if ab_swap and len(reviewers) >= 2:
                    reviewers = list(reversed(reviewers))
                cross_family_judge = ""
                if _t._policies is not None and callable(getattr(_t._policies, "infer_model_family", None)):
                    author_row = _t._bus.member_row(conn, scope_id, canon_caller or session_id) if (canon_caller or session_id) else None
                    author_fam = _t._policies.infer_model_family(str((author_row or {}).get("model") or ""))
                    if author_fam != "unknown" and not reviewers:
                        roster_cands = conn.execute(
                            "SELECT role_name, role_profile, child_session, model FROM roster WHERE scope_id = ? AND state != 'retired'",
                            (scope_id,),
                        ).fetchall()
                        for rc in roster_cands:
                            rc_cs = str(rc["child_session"] or "")
                            rc_prof = _t._driver.get_role_profile(str(rc["role_profile"] or "")) if rc["role_profile"] else None
                            if rc_prof is not None and not bool(getattr(rc_prof, "can_judge", False)):
                                continue
                            if rc_cs and rc_cs not in {canon_caller, session_id}:
                                if _t._policies.infer_model_family(str(rc["model"] or "")) not in ("unknown", author_fam):
                                    cross_family_judge = str(rc["role_name"] or rc_cs)
                                    reviewers = [cross_family_judge]
                                    break
                if reviewers and min_v > len(reviewers):
                    return _t._fail(
                        f"min_votes ({min_v}) cannot exceed number of reviewers ({len(reviewers)})",
                        error_code="invalid_param",
                        next=f"Set min_votes <= {len(reviewers)} or add more reviewers.",
                    )
                of_n = max(1, min_v, len(reviewers))
                if min_v > 0:
                    need_app = min_v
                elif q_mode == "unanimous":
                    need_app = of_n
                elif q_mode == "super":
                    need_app = max(1, (2 * of_n + 2) // 3)
                else:
                    need_app = (of_n // 2) + 1 if of_n > 1 else 1
                blind = bool(_t._parse_bool(args.get("blind"), True))
                max_rounds = _t._int(args.get("max_rounds"), 2, low=1)
                blind_round = bool(_t._parse_bool(args.get("blind_round"), False))
                protected_dissent_raw = args.get("protected_dissent")
                protected_dissent = (
                    bool(_t._parse_bool(protected_dissent_raw, True))
                    if protected_dissent_raw is not None
                    else None
                )
                res = _t._bus.review_open(
                    conn,
                    scope_id,
                    art_ref,
                    author_session=canon_caller or session_id,
                    author_name=caller_name,
                    rubric=rubric,
                    reviewers=reviewers,
                    quorum={"approve": need_app, "of": of_n},
                    blind=blind,
                    max_rounds=max_rounds,
                    blind_round=blind_round,
                    protected_dissent=protected_dissent,
                )
                if isinstance(res, dict) and not res.get("ok", True):
                    return _t._fail(
                        str(res.get("error") or "review open failed"),
                        scope_id=scope_id,
                        next="Verify artifact_ref and reviewer @names, then retry hive_review(action='open', ...).",
                    )
                _t._driver.signal_board_event()
                return _t._ok(
                    scope_id=scope_id,
                    review_id=res["review_id"],
                    artifact_ref=res["artifact_ref"],
                    state=res["state"],
                    round=res["round"],
                    max_rounds=res["max_rounds"],
                    quorum=res["quorum"],
                    blind=res["blind"],
                    blind_round=bool(res.get("blind_round", blind_round)),
                    protected_dissent=bool(res.get("protected_dissent", bool(protected_dissent) or blind_round)),
                    ab_swap=ab_swap,
                    **({"cross_family_judge": cross_family_judge} if cross_family_judge else {}),
                    reviewers=[f"@{labels.get(r, r)}" if r in labels else r for r in (res.get("reviewers") or [])],
                )

            if action == "commit":
                review_id = _t._int(args.get("review_id"), 0, low=0)
                if review_id <= 0:
                    return _t._fail(
                        "review_id is required for action='commit'",
                        next="Call hive_review(action='status') to find the active review_id.",
                    )
                summary = _t._text(args.get("summary") or args.get("body"), "summary", limit=4000).strip()
                if not summary:
                    return _t._fail(
                        "a non-empty summary (or body) is required for action='commit'",
                        next="Persist your Round-1 commitment hash + summary before reading sibling conclusions.",
                    )
                commit_hash = _t._text(args.get("commit_hash"), "commit_hash", limit=128).strip()
                res = _t._bus.review_commit(
                    conn,
                    scope_id,
                    review_id,
                    reviewer_session=canon_caller or session_id or caller_name,
                    reviewer_name=caller_name,
                    summary=summary,
                    commit_hash=commit_hash,
                )
                if isinstance(res, dict) and not res.get("ok", True):
                    return _t._fail(
                        str(res.get("error") or "review commit failed"),
                        scope_id=scope_id,
                        next="Check review state/round via hive_review(action='status', review_id=...) and retry.",
                    )
                _t._driver.signal_board_event()
                commitment = res.get("commit") if isinstance(res.get("commit"), dict) else {}
                return _t._ok(
                    scope_id=scope_id,
                    review_id=res.get("review_id") or res.get("id") or review_id,
                    state=res.get("state") or "",
                    round=res.get("round") or 1,
                    committed=True,
                    already_committed=bool(res.get("already_committed")),
                    commit_hash=str(commitment.get("commit_hash") or ""),
                    commitment=commitment,
                )

            if action == "critique":
                review_id = _t._int(args.get("review_id"), 0, low=0)
                body = _t._text(args.get("body"), "body", limit=4000).strip()
                if review_id <= 0 or not body:
                    return _t._fail(
                        "review_id and non-empty body are required for action='critique'",
                        next="Call hive_review(action='status') for review_id and pass body='...' describing the finding.",
                    )
                s_bundle, c_err = _extract_review_bundle(args, scope_id, "critique")
                if c_err:
                    return c_err
                severity = _t._text(args.get("severity"), "severity", limit=24).strip().lower() or "nit"
                target_s = _t._text(args.get("target"), "target", limit=256).strip()
                findings = [{"target": target_s, "severity": severity, "summary": body}] if target_s else []
                anchor = _parse_anchor(target_s) if target_s else {}
                res = _t._bus.review_critique(
                    conn,
                    scope_id,
                    review_id,
                    reviewer_session=canon_caller or session_id or caller_name,
                    reviewer_name=caller_name,
                    summary=body,
                    findings=findings,
                    severity=severity,
                    anchor=anchor,
                )
                if isinstance(res, dict) and not res.get("ok", True):
                    return _t._fail(
                        str(res.get("error") or "review critique failed"),
                        scope_id=scope_id,
                        next="Check review state/round via hive_review(action='status', review_id=...) and retry.",
                    )
                _t._driver.signal_board_event()
                return _t._ok(
                    scope_id=scope_id,
                    review_id=res["review_id"],
                    state=res["state"],
                    round=res["round"],
                    change_requests_count=len(res.get("change_requests") or []),
                    **s_bundle,
                )

            if action == "vote":
                review_id = _t._int(args.get("review_id"), 0, low=0)
                decision = _t._text(args.get("decision"), "decision", limit=32).strip().lower()
                if review_id <= 0 or not decision:
                    return _t._fail(
                        "review_id and decision are required for action='vote'",
                        next="Pass review_id from hive_review(action='status') and decision='approve'|'changes_requested'|'abstain'.",
                    )
                body = _t._text(args.get("body"), "body", limit=4000).strip()
                s_bundle, c_err = _extract_review_bundle(args, scope_id, "vote")
                if c_err:
                    return c_err
                # Wave 28.10 anti-fold: a Round-2 flip toward approve needs a concrete falsifier
                # or new verified tool output; forward all evidence fields to the reviews API.
                falsifier = _t._text(args.get("falsifier"), "falsifier", limit=2000).strip()
                tool_output = _t._text(args.get("tool_output"), "tool_output", limit=4000).strip()
                if not tool_output:
                    raw_ev = args.get("evidence")
                    if isinstance(raw_ev, (list, tuple)):
                        ev_parts = [_t._text(x, "evidence", limit=4000).strip() for x in raw_ev]
                        tool_output = "\n".join(p for p in ev_parts if p)[:4000]
                    else:
                        tool_output = _t._text(raw_ev, "evidence", limit=4000).strip()
                verified_tool_output = _t._text(
                    args.get("verified_tool_output"), "verified_tool_output", limit=4000
                ).strip()
                new_evidence = _t._text(args.get("new_evidence"), "new_evidence", limit=4000).strip()
                evidence_ref = _t._text(
                    args.get("evidence_ref") or args.get("evidence_ref_id"),
                    "evidence_ref",
                    limit=500,
                ).strip()
                res = _t._bus.review_vote(
                    conn,
                    scope_id,
                    review_id,
                    reviewer_session=canon_caller or session_id or caller_name,
                    reviewer_name=caller_name,
                    decision=decision,
                    rationale=body,
                    falsifier=falsifier,
                    tool_output=tool_output,
                    new_evidence=new_evidence,
                    verified_tool_output=verified_tool_output,
                    evidence_ref=evidence_ref,
                )
                if isinstance(res, dict) and not res.get("ok", True):
                    return _t._fail(
                        str(res.get("error") or "review vote failed"),
                        scope_id=scope_id,
                        next="Check review status and round requirements (e.g. falsifier/evidence for Round-2 vote flip).",
                    )
                if s_bundle:
                    with contextlib.suppress(Exception):
                        _t._bus.artifact_add(
                            conn,
                            scope_id,
                            canon_caller or session_id or caller_name,
                            f"review-{review_id}-vote",
                            type_value="verdict",
                            body=json.dumps({"decision": decision, "rationale": body, **s_bundle}, ensure_ascii=False)[:16000],
                            meta={"kind": "review_vote", "review_id": review_id, "decision": decision, **s_bundle},
                        )
                _t._driver.signal_board_event()
                r_state = str(res.get("state") or "")
                author_sid = str(res.get("author_session") or "")
                if r_state in ("changes_requested", "escalated", "converged") and author_sid and author_sid not in {canon_caller, session_id}:
                    with contextlib.suppress(Exception):
                        _t._driver.notify_owner_or_wake(
                            conn,
                            root_id,
                            scope_id,
                            author_sid,
                            f"Review #{res['review_id']} ({res['artifact_ref']}) reached state='{r_state}'.",
                            ctx=ctx,
                            by_session=canon_caller or caller_name,
                        )
                justification: dict[str, Any] = {}
                for key, val in (
                    ("falsifier", falsifier),
                    ("tool_output", tool_output),
                    ("verified_tool_output", verified_tool_output),
                    ("new_evidence", new_evidence),
                    ("evidence_ref", evidence_ref),
                ):
                    if val:
                        justification[key] = val
                return _t._ok(
                    scope_id=scope_id,
                    review_id=res["review_id"],
                    state=r_state,
                    round=res["round"],
                    votes_cast_count=res["votes_cast_count"],
                    votes_expected=res["votes_expected"],
                    sealed=res["sealed"],
                    quorum=res["quorum"],
                    **(justification or {}),
                    **s_bundle,
                )

            if action == "resolve":
                review_id = _t._int(args.get("review_id"), 0, low=0)
                if review_id <= 0:
                    return _t._fail(
                        "review_id is required for action='resolve'",
                        next="Call hive_review(action='status') to find the review_id to resolve.",
                    )
                body = _t._text(args.get("body") or args.get("target"), "body", limit=2000).strip()
                res = _t._bus.review_resolve(
                    conn,
                    scope_id,
                    review_id,
                    actor_session=canon_caller or session_id,
                    resolution=body,
                    next_round=True,
                )
                if isinstance(res, dict) and not res.get("ok", True):
                    return _t._fail(
                        str(res.get("error") or "review resolve failed"),
                        scope_id=scope_id,
                        next="Check open change requests via hive_review(action='status', review_id=...) and retry as author/coordinator.",
                    )
                _t._driver.signal_board_event()
                open_crs = sum(1 for c in (res.get("change_requests") or []) if isinstance(c, dict) and not c.get("resolved"))
                return _t._ok(
                    scope_id=scope_id,
                    review_id=res["review_id"],
                    state=res["state"],
                    round=res["round"],
                    open_change_requests=open_crs,
                )

            if action == "status":
                review_id = _t._int(args.get("review_id"), 0, low=0)
                art_ref = _t._text(args.get("artifact_ref"), "artifact_ref", limit=256).strip()
                res = _t._bus.review_status(
                    conn,
                    scope_id,
                    review_id,
                    artifact_ref=art_ref,
                    viewer_session=canon_caller or session_id,
                )
                framed = _frame_review_read(res, scope_id)
                return _wrap_bus_result(
                    framed,
                    scope_id=scope_id,
                    default_error="review status lookup failed",
                    default_next="Call hive_review(action='status') without review_id to list reviews in this scope.",
                    fallback_ok={"scope_id": scope_id, "reviews": []},
                )

            return _t._fail(
                "action must be one of: open, critique, commit, vote, resolve, status",
                next="Pass action='open'|'critique'|'commit'|'vote'|'resolve'|'status'.",
            )
        except ValueError as exc:
            return _t._fail(str(exc))
        except Exception as exc:
            _t.logger.warning("hive_review failed: %s", exc)
            return _t._fail(f"internal error: {exc}")

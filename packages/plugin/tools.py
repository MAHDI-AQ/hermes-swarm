"""Fail-safe JSON tool handlers for hermes-swarm v7.0 (8 flat hive_* tools).

Every handler follows ``handler(args: dict, **kwargs) -> str``, returns JSON,
and never raises into the agent loop.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import bus as _bus
from . import loop_driver as _driver

logger = logging.getLogger(__name__)

_CTX_LOCK = threading.Lock()
_PLUGIN_CTX: Any = None


def set_ctx(ctx: Any) -> None:
    """Bind the active PluginContext for handlers like hive_spawn/hive_wake."""
    global _PLUGIN_CTX
    with _CTX_LOCK:
        _PLUGIN_CTX = ctx


def get_ctx() -> Any:
    with _CTX_LOCK:
        return _PLUGIN_CTX


def _db_path() -> str:
    fn = getattr(_bus, "db_path", None)
    if callable(fn):
        try:
            return str(fn())
        except Exception:
            pass
    home = os.environ.get("HERMES_HOME")
    if not home and os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidate = Path(local) / "hermes"
            if candidate.exists():
                home = str(candidate)
    if not home:
        home = str(Path.home() / ".hermes")
    return str(Path(home) / "plugin-data" / "swarm-bus" / "swarm_bus.db")


def _connect() -> Any:
    return _bus.connect(_db_path())


def _scrub(text: str) -> str:
    out = text or ""
    try:
        path = _db_path()
    except Exception:
        path = ""
    for needle in (path, path.replace("\\", "/") if path else ""):
        if needle:
            out = out.replace(needle, "<bus-db>")
    return out


def _ok(**fields: Any) -> str:
    return json.dumps({"ok": True, **fields})


def _fail(error: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": _scrub(error), **extra})


def _text(value: Any, field: str, *, limit: int | None = None) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        value = "true" if value else "false"
    elif isinstance(value, (int, float)):
        value = str(value)
    elif not isinstance(value, str):
        raise ValueError(f"{field} must be a string, got {type(value).__name__}")
    return value[:limit] if limit else value


def _int(value: Any, default: int, *, low: int | None = None, high: int | None = None) -> int:
    try:
        out = int(value)
    except (TypeError, ValueError):
        out = default
    if low is not None:
        out = max(low, out)
    if high is not None:
        out = min(high, out)
    return out


def _str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [s.strip() for s in value.split(",") if s.strip()]
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip()]
    raise ValueError(f"expected list of strings, got {type(value).__name__}")


def _int_list(value: Any) -> list[int]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        out: list[int] = []
        for item in value:
            out.append(int(item))
        return out
    if isinstance(value, int):
        return [value]
    if isinstance(value, str) and value.strip():
        return [int(x.strip()) for x in value.split(",") if x.strip()]
    raise ValueError(f"expected list of integers, got {type(value).__name__}")


def _resolve_scope_id(conn: Any, args: dict, session_id: str, *, prefer_owned: bool = False) -> str | None:
    explicit = _text(args.get("scope_id"), "scope_id").strip()
    if explicit:
        return explicit
    if session_id:
        fn = _bus.scope_of_session
        try:
            sig = inspect.signature(fn)
            if "prefer_owned" in sig.parameters:
                sid = fn(conn, session_id, prefer_owned=prefer_owned)
            elif prefer_owned:
                owned = conn.execute(
                    "SELECT scope_id FROM scopes WHERE owner_session = ? AND state != 'closed' "
                    "ORDER BY created_ts DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
                sid = str(owned["scope_id"]) if owned else fn(conn, session_id)
            else:
                sid = fn(conn, session_id)
        except Exception:
            sid = fn(conn, session_id)
        if sid:
            return sid
        row = conn.execute(
            "SELECT scope_id FROM scopes WHERE owner_session = ? AND state != 'closed' "
            "ORDER BY created_ts DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if row:
            return str(row["scope_id"])
        row = conn.execute(
            "SELECT scope_id FROM scopes WHERE owner_session = ? ORDER BY created_ts DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if row:
            return str(row["scope_id"])
    return None


def _git_tree_sha(cwd: str = "") -> str:
    """Canonical repo state fingerprint (delegates to bus.compute_git_tree_sha)."""
    work = cwd or os.getcwd()
    fn = getattr(_bus, "compute_git_tree_sha", None)
    if callable(fn):
        try:
            return str(fn(work) or "")
        except Exception as exc:
            logger.debug("bus.compute_git_tree_sha fallback: %s", exc)
    try:
        head = subprocess.run(
            ["git", "--no-optional-locks", "-C", work, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        if head.returncode != 0:
            return ""
        status = subprocess.run(
            ["git", "--no-optional-locks", "-C", work, "status", "--porcelain"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        diff = subprocess.run(
            ["git", "--no-optional-locks", "-C", work, "diff", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        payload = (head.stdout or "").strip() + "\n" + (status.stdout or "") + "\n" + (diff.stdout or "")
        return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]
    except Exception:
        return ""


def _caller_name(conn: Any, scope_id: str, session_id: str) -> str:
    if not session_id:
        return "owner"
    row = conn.execute(
        "SELECT role_name FROM roster WHERE scope_id = ? AND child_session = ?",
        (scope_id, session_id),
    ).fetchone()
    if row and row["role_name"]:
        return str(row["role_name"])
    scope = _bus.scope_get(conn, scope_id) or {}
    if session_id == scope.get("owner_session"):
        return "lead"
    return session_id[-8:] if len(session_id) > 8 else session_id


def _active_step_for_session(conn: Any, scope_id: str, session_id: str) -> dict | None:
    if not session_id:
        return None
    row = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? "
        "AND status IN ('active', 'waiting', 'pending') ORDER BY step_id DESC LIMIT 1",
        (scope_id, session_id),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? ORDER BY step_id DESC LIMIT 1",
            (scope_id, session_id),
        ).fetchone()
    return dict(row) if row is not None else None


def _roster_names_map(conn: Any, scope_id: str, scope: dict | None = None) -> dict[str, str]:
    rows = conn.execute(
        "SELECT role_name, child_session, state FROM roster WHERE scope_id = ? AND state != 'retired'",
        (scope_id,),
    ).fetchall()
    names: dict[str, str] = {}
    for r in rows:
        rn = str(r["role_name"] or "").strip().lower()
        cs = str(r["child_session"] or "")
        if rn and cs:
            names[rn] = cs
    owner = str((scope or {}).get("owner_session") or "")
    if owner:
        names.setdefault("owner", owner)
        names.setdefault("lead", owner)
        names.setdefault("coordinator", owner)
    return names


def _parse_mentions_compat(conn: Any, scope_id: str, body: str, names: dict[str, str]) -> tuple[list[str], bool, str]:
    fn = getattr(_bus, "parse_mentions", None)
    if callable(fn):
        try:
            sig = inspect.signature(fn)
            params = list(sig.parameters)
            if len(params) >= 3 or (params and params[0] == "conn"):
                res = fn(conn, scope_id, body)
            else:
                res = fn(body, names)
            if isinstance(res, tuple) and len(res) == 3:
                return list(res[0]), bool(res[1]), str(res[2] or "")
            if isinstance(res, dict):
                return (
                    list(res.get("sessions") or res.get("targets") or []),
                    bool(res.get("broadcast")),
                    str(res.get("channel") or ""),
                )
        except Exception as exc:
            logger.debug("bus.parse_mentions fallback: %s", exc)
    # Deterministic fallback mirroring bus.parse_mentions
    found: list[str] = []
    broadcast = False
    channel = ""
    for i, ch in enumerate(body or ""):
        if ch != "@":
            continue
        if i and (body[i - 1].isalnum() or body[i - 1] in "_-"):
            continue
        rest = body[i + 1 :]
        token = ""
        if rest.startswith("#"):
            token, rest = "#", rest[1:]
        for nxt in rest:
            if nxt.isalnum() or nxt in "_-":
                token += nxt
            else:
                break
        token = token.lower()
        if not token:
            continue
        if token.startswith("#"):
            cand = token[1:]
            if cand and not channel:
                channel = cand
            continue
        if token == "all":
            broadcast = True
            continue
        hit = names.get(token)
        if hit is None:
            group = [
                sid
                for name, sid in names.items()
                if name.startswith(token + "-") and name[len(token) + 1 :].isdigit()
            ]
            found.extend(group)
        else:
            found.append(hit)
    return list(dict.fromkeys(found)), broadcast, channel


def hive_submit(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    try:
        conn = _connect()
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session (pass scope_id explicitly)")

        step_id = _int(args.get("step_id"), 0, low=0)
        step = _driver._step_fetch(conn, scope_id, step_id) if step_id else _active_step_for_session(conn, scope_id, session_id)
        if not step:
            return _fail(f"no matching step found in scope {scope_id!r}")
        step_id = int(step["step_id"])

        raw_status = _text(args.get("status"), "status").strip().lower()
        raw_verdict = _text(args.get("verdict"), "verdict").strip().upper()
        summary = _text(args.get("summary"), "summary", limit=2000).strip()
        if not summary:
            return _fail("summary is required")
        files_changed = _str_list(args.get("files_changed"))
        evidence_refs = _str_list(args.get("evidence_refs"))

        is_verifier = step.get("role_profile") == "verifier" or bool(raw_verdict) or raw_status in ("pass", "passed")
        ctx = kwargs.get("ctx") or get_ctx()

        if is_verifier:
            verdict_val = raw_verdict or ("PASS" if raw_status in ("pass", "passed", "done", "ok") else "FAIL")
            if verdict_val not in ("PASS", "FAIL"):
                return _fail("verdict must be PASS or FAIL")
            packet = _driver._json_loads(step.get("work_packet_json"), {})
            explicit_target = _int(args.get("target_step_id"), 0, low=0) or int(
                packet.get("verify_of_step") or packet.get("target_step_id") or 0
            )
            is_verifier_role = str(step.get("role_profile") or "").lower() == "verifier"
            if explicit_target > 0:
                target_step_id = explicit_target
                standalone = False
            else:
                target_step_id = step_id
                standalone = is_verifier_role
            target_step = _driver._step_fetch(conn, scope_id, target_step_id) or step
            target_attempt = int(packet.get("verify_of_attempt") or target_step.get("attempt") or 1)
            judge = session_id or str(step.get("child_session") or "verifier")

            vr_kwargs: dict[str, Any] = {}
            try:
                if "standalone" in inspect.signature(_bus.verdict_record).parameters:
                    vr_kwargs["standalone"] = standalone
            except Exception:
                pass
            vres = _bus.verdict_record(
                conn,
                scope_id,
                target_step_id,
                target_attempt,
                judge,
                verdict_val,
                summary,
                evidence_refs,
                **vr_kwargs,
            )
            if isinstance(vres, dict) and vres.get("ok") is False:
                return json.dumps({**vres, "scope_id": scope_id, "step_id": step_id})

            # Mark verifier step itself done directly without writing a delta artifact
            # (including standalone FAIL verdicts so the verifier step does not stay active/waiting)
            if standalone or step_id != target_step_id:
                mark_fn = getattr(_bus, "step_mark_done", None)
                if callable(mark_fn):
                    mark_fn(conn, scope_id, step_id)
                else:
                    conn.execute(
                        "UPDATE steps SET status = 'done', ended_ts = COALESCE(ended_ts, ?) "
                        "WHERE scope_id = ? AND step_id = ?",
                        (time.time(), scope_id, int(step_id)),
                    )
                    conn.commit()
            return _ok(
                scope_id=scope_id,
                step_id=step_id,
                target_step_id=target_step_id,
                verdict=verdict_val,
                verdict_result=vres,
            )

        status_map = {"completed": "done", "complete": "done", "ok": "done", "success": "done"}
        status_norm = status_map.get(raw_status, raw_status or "done")
        if status_norm not in ("done", "fail", "failed", "blocked"):
            return _fail("status must be one of: done, fail, pass, blocked")
        if status_norm == "fail":
            status_norm = "failed"

        producer = session_id or str(step.get("child_session") or "worker")
        cwd = ""
        if ctx is not None and hasattr(ctx, "session_cwd"):
            try:
                cwd = str(ctx.session_cwd() or "")
            except Exception:
                cwd = ""
        tree_sha = _git_tree_sha(cwd)
        sres = _bus.step_submit(
            conn,
            scope_id,
            step_id,
            producer,
            status_norm,
            summary,
            files_changed,
            evidence_refs,
            tree_sha,
        )
        if isinstance(sres, dict) and sres.get("ok") is False:
            return json.dumps({**sres, "scope_id": scope_id, "step_id": step_id})

        final_status = sres.get("status", status_norm) if isinstance(sres, dict) else status_norm
        return _ok(
            scope_id=scope_id,
            step_id=step_id,
            status=final_status,
            git_tree_sha=tree_sha,
            submit=sres,
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_submit failed: %s", exc)
        return _fail(f"internal error: {exc}")


def hive_escalate(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _connect()
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        scope = _bus.scope_get(conn, scope_id)
        if not scope:
            return _fail(f"scope {scope_id!r} not found")

        action = _text(args.get("action"), "action").strip().lower()
        if not action:
            action = "open" if args.get("question") else "list"

        step_id = _int(args.get("step_id"), 0, low=0)
        if not step_id and action in ("open", "up", "resolve"):
            step = _active_step_for_session(conn, scope_id, session_id)
            if step:
                step_id = int(step["step_id"])

        if action == "list":
            rows = conn.execute(
                "SELECT step_id, name, status, escalation_json FROM steps "
                "WHERE scope_id = ? AND escalation_json IS NOT NULL AND escalation_json != '' "
                "ORDER BY step_id DESC LIMIT 20",
                (scope_id,),
            ).fetchall()
            items = []
            for r in rows:
                esc = _driver._json_loads(r["escalation_json"], {})
                if esc:
                    items.append({"step_id": int(r["step_id"]), "name": r["name"], "status": r["status"], **esc})
            return _ok(scope_id=scope_id, escalations=items)

        if action == "open":
            question = _text(args.get("question"), "question", limit=1000).strip()
            tried = _text(args.get("tried"), "tried", limit=1000).strip()
            if not question:
                return _fail("question is required for action='open'")
            to_ref = _text(args.get("to"), "to").strip()
            esc_fn = getattr(_bus, "escalation_open", None)
            if callable(esc_fn):
                res = esc_fn(
                    conn,
                    scope_id,
                    step_id=step_id,
                    asked_by=session_id or "unknown",
                    question=question,
                    tried=tried,
                    to=to_ref,
                )
                return json.dumps({"ok": True, "scope_id": scope_id, "step_id": step_id, **(res if isinstance(res, dict) else {"state": "open"})})

            target_scope = scope_id
            holder = str(scope.get("owner_session") or "owner")
            if session_id and session_id == scope.get("owner_session") and scope.get("parent_scope_id"):
                target_scope = str(scope["parent_scope_id"])
                parent_scope = _bus.scope_get(conn, target_scope) or {}
                holder = str(parent_scope.get("owner_session") or "owner")
            elif not scope.get("parent_scope_id") and session_id == scope.get("owner_session"):
                holder = "owner"

            esc_obj = {
                "state": "open",
                "question": question,
                "tried": tried,
                "opened_by": session_id or "unknown",
                "holder": holder,
                "opened_ts": time.time(),
            }
            if step_id:
                conn.execute(
                    "UPDATE steps SET status = 'waiting', escalation_json = ? WHERE scope_id = ? AND step_id = ?",
                    (json.dumps(esc_obj), scope_id, step_id),
                )
                conn.commit()

            sender_name = _caller_name(conn, scope_id, session_id)
            body = f"[escalation step={step_id}] {question}" + (f" | tried: {tried}" if tried else "")
            msg_id = _bus.post_msg(
                conn,
                target_scope,
                sender_session=session_id or sender_name,
                sender_name=sender_name,
                kind="need_decision",
                body=body[:2000],
                to_session=None if holder == "owner" else holder,
            )
            return _ok(scope_id=scope_id, target_scope=target_scope, step_id=step_id, holder=holder, message_id=msg_id)

        if action == "up":
            if not step_id:
                return _fail("step_id is required for action='up'")
            step = _driver._step_fetch(conn, scope_id, step_id)
            if not step:
                return _fail(f"step {step_id} not found")
            esc_obj = _driver._json_loads(step.get("escalation_json"), {})
            parent_scope_id = scope.get("parent_scope_id")
            if parent_scope_id:
                parent_scope = _bus.scope_get(conn, parent_scope_id) or {}
                new_holder = str(parent_scope.get("owner_session") or "owner")
                dest_scope = str(parent_scope_id)
            else:
                new_holder = "owner"
                dest_scope = scope_id
            esc_obj["holder"] = new_holder
            esc_obj["escalated_up_ts"] = time.time()
            conn.execute(
                "UPDATE steps SET escalation_json = ? WHERE scope_id = ? AND step_id = ?",
                (json.dumps(esc_obj), scope_id, step_id),
            )
            conn.commit()
            msg_id = _bus.post_msg(
                conn,
                dest_scope,
                sender_session=session_id or "lead",
                sender_name=_caller_name(conn, scope_id, session_id),
                kind="need_decision",
                body=f"[escalated from {scope_id} step={step_id}] {esc_obj.get('question', '')}"[:2000],
                to_session=None if new_holder == "owner" else new_holder,
            )
            return _ok(scope_id=scope_id, target_scope=dest_scope, step_id=step_id, holder=new_holder, message_id=msg_id)

        if action == "resolve":
            answer = _text(args.get("answer"), "answer", limit=2000).strip()
            if not step_id or not answer:
                return _fail("step_id and answer are required for action='resolve'")
            res = _bus.escalation_resolve(conn, scope_id, step_id, session_id or "owner", answer)
            if isinstance(res, dict) and res.get("ok") is False:
                return json.dumps({**res, "scope_id": scope_id, "step_id": step_id})
            return _ok(scope_id=scope_id, step_id=step_id, resolved=True, result=res)

        return _fail("action must be one of: open, resolve, up, list")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_escalate failed: %s", exc)
        return _fail(f"internal error: {exc}")


def hive_inbox(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _connect()
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        channel = _text(args.get("channel"), "channel").strip() or "main"
        limit = _int(args.get("limit"), 10, low=1, high=25)
        since_seq = _int(args.get("since_seq"), 0, low=0)
        advance = True if args.get("advance") is None else bool(args.get("advance"))
        res = _bus.inbox_bounded(
            conn,
            scope_id,
            session_id or "owner",
            since_seq=since_seq,
            channel=channel,
            limit=limit,
            advance=advance,
        )
        if isinstance(res, dict):
            return json.dumps({"ok": True, **res, "scope_id": scope_id})
        return _ok(scope_id=scope_id, messages=res)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_inbox failed: %s", exc)
        return _fail(f"internal error: {exc}")


def hive_post(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _connect()
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        scope = _bus.scope_get(conn, scope_id) or {}
        body = _text(args.get("body"), "body", limit=2000).strip()
        if not body:
            return _fail("body is required")
        kind = _text(args.get("kind"), "kind").strip().lower() or "info"
        if kind not in ("info", "need_decision", "verdict", "steer"):
            kind = "info"
        channel = _text(args.get("channel"), "channel").strip().lower() or "main"
        explicit_to = _text(args.get("to"), "to").strip()
        sender_name = _caller_name(conn, scope_id, session_id)
        names = _roster_names_map(conn, scope_id, scope)

        targets: list[str | None] = []
        if explicit_to:
            low = explicit_to.lower()
            if low in ("all", "*", "broadcast"):
                targets = [None]
            elif low in names:
                targets = [names[low]]
            else:
                resolver = getattr(_bus, "resolve_member", None)
                hit = resolver(conn, scope_id, explicit_to) if callable(resolver) else None
                if isinstance(hit, dict) and hit.get("child_session"):
                    targets = [str(hit["child_session"])]
                else:
                    # Match session id or suffix directly
                    matched = [
                        sid for sid in names.values() if sid == explicit_to or sid.endswith(explicit_to)
                    ]
                    if not matched:
                        return _fail(f"no live member matching {explicit_to!r} in scope {scope_id!r}")
                    targets = [matched[0]]
        else:
            mentioned_sessions, is_broadcast, mention_ch = _parse_mentions_compat(conn, scope_id, body, names)
            if mention_ch and channel == "main":
                channel = mention_ch
            if is_broadcast:
                targets = [None]
            elif mentioned_sessions:
                targets = list(mentioned_sessions)
            else:
                targets = [None]

        if kind == "steer" and (len(targets) != 1 or targets[0] is None):
            return _fail("kind='steer' requires a single addressee (pass 'to' or @name)")

        msg_ids = [
            _bus.post_msg(
                conn,
                scope_id,
                sender_session=session_id or sender_name,
                sender_name=sender_name,
                kind=kind,
                body=body,
                to_session=target,
                channel=channel,
            )
            for target in targets
        ]
        return _ok(
            scope_id=scope_id,
            message_id=msg_ids[0],
            message_ids=msg_ids,
            channel=channel,
            to_sessions=targets,
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_post failed: %s", exc)
        return _fail(f"internal error: {exc}")


def hive_claim(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _connect()
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id)
        if not scope_id:
            return _fail("no active scope for this session")
        action = _text(args.get("action"), "action").strip().lower()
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
            return _ok(scope_id=scope_id, claims=claims)

        item = _text(args.get("item"), "item").strip()
        if not item:
            return _fail(f"item is required for action={action!r}")
        holder = session_id or _caller_name(conn, scope_id, session_id)

        if action == "claim":
            ttl = _int(args.get("ttl"), 600, low=10, high=3600)
            res = _bus.claim_upsert(conn, scope_id, item, holder, ttl=ttl)
            if isinstance(res, dict):
                return json.dumps({**res, "scope_id": scope_id})
            return _ok(scope_id=scope_id, item=item, claimed=True)

        if action == "release":
            res = _bus.claim_release(conn, scope_id, item, holder)
            if isinstance(res, dict):
                return json.dumps({**res, "scope_id": scope_id})
            return _ok(scope_id=scope_id, item=item, released=True)

        return _fail("action must be one of: claim, release, list")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_claim failed: %s", exc)
        return _fail(f"internal error: {exc}")


def _current_session_key() -> str:
    try:
        from gateway.session_context import get_session_env

        val = str(get_session_env("HERMES_SESSION_KEY") or "").strip()
        if val:
            return val
    except Exception:
        pass
    return str(os.environ.get("HERMES_SESSION_KEY") or "").strip()


def hive_scope(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _connect()
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        action = _text(args.get("action"), "action").strip().lower()

        if action == "open":
            tier = (_text(args.get("tier"), "tier").strip().upper() or "B")
            if tier not in ("A", "B", "C"):
                return _fail("tier must be A, B, or C")
            parent_scope_id = _text(args.get("parent_scope_id"), "parent_scope_id").strip() or None
            if parent_scope_id:
                parent_scope = _bus.scope_get(conn, parent_scope_id)
                if not parent_scope:
                    return _fail(f"parent_scope_id {parent_scope_id!r} not found")
                root_swarm_id = str(parent_scope.get("root_swarm_id") or parent_scope_id)
            else:
                root_swarm_id = _text(args.get("scope_id"), "scope_id").strip() or f"sw-{uuid.uuid4().hex[:10]}"

            vision_anchor = {
                "goal": _text(args.get("goal"), "goal", limit=1000).strip(),
                "constraints": _text(args.get("constraints"), "constraints", limit=1000).strip(),
                "acceptance": _text(args.get("acceptance"), "acceptance", limit=1000).strip(),
            }
            max_members = _int(args.get("max_members"), 0, low=0, high=24)
            parent_step_id = _int(args.get("parent_step_id"), 0, low=0) or None

            loop_spec: dict[str, Any] = {"tier": tier}
            route_key = _current_session_key()
            if route_key:
                loop_spec["owner_route_key"] = route_key

            open_kwargs: dict[str, Any] = {
                "root_swarm_id": root_swarm_id,
                "parent_scope_id": parent_scope_id,
                "parent_step_id": parent_step_id,
                "owner_session": session_id or root_swarm_id,
                "tier": tier,
                "vision_anchor": vision_anchor,
                "plan_json": {},
                "loop_spec": loop_spec,
                "max_members": max_members,
            }
            explicit_scope_id = _text(args.get("scope_id"), "scope_id").strip()
            sig = inspect.signature(_bus.scope_open)
            if explicit_scope_id and "scope_id" in sig.parameters:
                open_kwargs["scope_id"] = explicit_scope_id

            scope = _bus.scope_open(conn, **open_kwargs)
            _driver.remember_scope_owner(root_swarm_id)
            return json.dumps({"ok": True, **scope}) if isinstance(scope, dict) else _ok(scope=scope)

        scope_id = _resolve_scope_id(conn, args, session_id, prefer_owned=True)
        if not scope_id:
            return _fail("no active scope for this session (call hive_scope(action='open') first)")

        if action == "plan":
            raw_steps = args.get("steps")
            if isinstance(raw_steps, str):
                raw_steps = json.loads(raw_steps)
            if not isinstance(raw_steps, list) or not raw_steps:
                return _fail("steps must be a non-empty list of step specs")
            scope_row = _bus.scope_get(conn, scope_id) or {}
            scope_tier = str(scope_row.get("tier") or "B").upper()
            _driver.remember_scope_owner(str(scope_row.get("root_swarm_id") or scope_id))
            created: list[dict[str, Any]] = []
            name_to_id: dict[str, int] = {}
            for idx, item in enumerate(raw_steps):
                if not isinstance(item, dict):
                    return _fail(f"steps[{idx}] must be an object")
                sname = _text(item.get("name"), "name").strip() or f"step-{idx + 1}"
                role_profile = _text(item.get("role_profile") or item.get("role"), "role_profile").strip() or "coder"
                objective = _text(item.get("objective") or item.get("goal"), "objective").strip() or sname
                allowed_paths = _str_list(item.get("allowed_paths"))
                acceptance_cmd = _text(item.get("acceptance_cmd") or item.get("evidence_cmd"), "acceptance_cmd").strip()
                raw_deps = item.get("depends_on") or []
                deps: list[int] = []
                for dep in raw_deps:
                    if isinstance(dep, int):
                        deps.append(dep)
                    elif isinstance(dep, str) and dep in name_to_id:
                        deps.append(name_to_id[dep])
                    elif isinstance(dep, str) and dep.isdigit():
                        deps.append(int(dep))
                canon_role = _driver.get_role_profile(role_profile).name
                if "requires_verdict" in item and item["requires_verdict"] is not None:
                    req_verdict = bool(item["requires_verdict"])
                else:
                    req_verdict = scope_tier in ("B", "C") and canon_role in ("coder", "documenter")
                sid = _driver._create_step(
                    conn,
                    scope_id,
                    name=sname,
                    role_profile=role_profile,
                    objective=objective,
                    allowed_paths=allowed_paths,
                    acceptance_cmd=acceptance_cmd,
                    depends_on=deps,
                    requires_verdict=req_verdict,
                )
                name_to_id[sname] = sid
                created.append({"step_id": sid, "name": sname, "role_profile": role_profile, "depends_on": deps})

            existing_plan = _driver._json_loads(scope_row.get("plan_json"), {})
            existing_plan["steps"] = created
            conn.execute(
                "UPDATE scopes SET plan_json = ? WHERE scope_id = ?",
                (json.dumps(existing_plan), scope_id),
            )
            conn.commit()
            return _ok(scope_id=scope_id, created_steps=created)

        if action == "status":
            scope = _bus.scope_get(conn, scope_id)
            if not scope:
                return _fail(f"scope {scope_id!r} not found")
            root_id = str(scope.get("root_swarm_id") or scope_id)
            budget = _bus.budget_check(conn, root_id, scope_id)
            step_rows = conn.execute(
                "SELECT step_id, name, role_profile, status, attempt, max_attempts, lane_key, child_session "
                "FROM steps WHERE scope_id = ? ORDER BY step_id ASC LIMIT 25",
                (scope_id,),
            ).fetchall()
            counts = {"pending": 0, "active": 0, "waiting": 0, "done": 0, "failed": 0, "skipped": 0}
            steps_out = []
            for r in step_rows:
                st = str(r["status"] or "pending")
                if st in counts:
                    counts[st] += 1
                steps_out.append({
                    "step_id": int(r["step_id"]),
                    "name": r["name"],
                    "role_profile": r["role_profile"],
                    "status": st,
                    "attempt": int(r["attempt"] or 0),
                    "max_attempts": int(r["max_attempts"] or 2),
                    "lane_key": r["lane_key"] or "",
                    "child": (r["child_session"] or "")[-8:] if r["child_session"] else None,
                })
            member_rows = conn.execute(
                "SELECT role_name, role_profile, state, child_session, subagent_id "
                "FROM roster WHERE scope_id = ? ORDER BY started_ts DESC LIMIT 25",
                (scope_id,),
            ).fetchall()
            members = [
                {
                    "name": r["role_name"],
                    "role_profile": r["role_profile"],
                    "state": r["state"],
                    "child": (r["child_session"] or "")[-8:],
                    "subagent_id": r["subagent_id"] or None,
                }
                for r in member_rows
            ]
            now = time.time()
            claim_rows = conn.execute(
                "SELECT item, holder_session, lease_gen, expires_ts FROM claims "
                "WHERE scope_id = ? AND expires_ts > ? ORDER BY ts DESC LIMIT 25",
                (scope_id, now),
            ).fetchall()
            claims = [
                {"item": r["item"], "holder": (r["holder_session"] or "")[-8:], "expires_in": max(0, int(r["expires_ts"] - now))}
                for r in claim_rows
            ]
            child_scopes = [
                {"scope_id": r["scope_id"], "tier": r["tier"], "state": r["state"]}
                for r in conn.execute(
                    "SELECT scope_id, tier, state FROM scopes WHERE parent_scope_id = ? ORDER BY created_ts ASC LIMIT 20",
                    (scope_id,),
                ).fetchall()
            ]
            payload: dict[str, Any] = {
                "scope_id": scope_id,
                "root_swarm_id": root_id,
                "parent_scope_id": scope.get("parent_scope_id"),
                "depth": int(scope.get("depth") or 0),
                "tier": scope.get("tier") or "B",
                "state": scope.get("state") or "open",
                "vision_anchor": _driver._json_loads(scope.get("vision_anchor_json"), {}),
                "budget": budget,
                "counts": counts,
                "steps": steps_out,
                "members": members,
                "claims": claims,
                "child_scopes": child_scopes,
            }
            if args.get("include_messages"):
                msgs = conn.execute(
                    "SELECT id, sender_name, kind, channel, body FROM messages "
                    "WHERE scope_id = ? ORDER BY id DESC LIMIT 10",
                    (scope_id,),
                ).fetchall()
                payload["messages"] = [
                    {
                        "id": int(m["id"]),
                        "from": m["sender_name"],
                        "kind": m["kind"],
                        "channel": m["channel"],
                        "preview": _driver._clip(str(m["body"] or ""), 120),
                    }
                    for m in reversed(msgs)
                ]
            return _ok(**payload)

        if action == "close":
            summary = _text(args.get("summary"), "summary", limit=2000).strip()
            force = bool(args.get("force"))
            res = _bus.scope_close(
                conn,
                scope_id,
                session_id or "owner",
                summary=summary,
                force=force,
            )
            if isinstance(res, dict) and res.get("ok") is False:
                return json.dumps({**res, "scope_id": scope_id})
            return json.dumps({"ok": True, "scope_id": scope_id, **(res if isinstance(res, dict) else {"closed": True})})

        return _fail("action must be one of: open, plan, status, close")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_scope failed: %s", exc)
        return _fail(f"internal error: {exc}")


def hive_spawn(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    try:
        conn = _connect()
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id, prefer_owned=True)
        if not scope_id:
            return _fail("no active scope for this session (call hive_scope(action='open') first)")

        role_raw = _text(args.get("role_profile") or args.get("role"), "role_profile").strip()
        if not role_raw:
            return _fail("role_profile is required")
        profile = _driver.get_role_profile(role_raw, strict=True)
        objective = _text(args.get("objective") or args.get("goal"), "objective", limit=2000).strip()
        if not objective:
            return _fail("objective is required")

        step_id = _int(args.get("step_id"), 0, low=0)
        allowed_paths = _str_list(args.get("allowed_paths"))
        acceptance_cmd = _text(args.get("acceptance_cmd") or args.get("evidence_cmd"), "acceptance_cmd", limit=500).strip()
        depends_on = _int_list(args.get("depends_on"))
        lane_name = _text(args.get("name"), "name", limit=64).strip() or profile.name
        model_tier = _text(args.get("model_tier"), "model_tier", limit=32).strip()
        durable = bool(args.get("durable"))

        scope_row = _bus.scope_get(conn, scope_id) or {}
        scope_tier = str(scope_row.get("tier") or "B").upper()
        _driver.remember_scope_owner(str(scope_row.get("root_swarm_id") or scope_id))

        created_here = step_id == 0
        if created_here:
            if "requires_verdict" in args and args["requires_verdict"] is not None:
                req_verdict = bool(args["requires_verdict"])
            else:
                req_verdict = scope_tier in ("B", "C") and profile.name in ("coder", "documenter")
            step_id = _driver._create_step(
                conn,
                scope_id,
                name=lane_name,
                role_profile=profile.name,
                objective=objective,
                allowed_paths=allowed_paths,
                acceptance_cmd=acceptance_cmd,
                depends_on=depends_on,
                requires_verdict=req_verdict,
                lane_key=lane_name,
                extra_packet={"model_tier": model_tier, "durable": durable},
            )

        ctx = kwargs.get("ctx") or get_ctx()
        res = _driver.spawn_step(
            ctx,
            conn,
            scope_id,
            step_id,
            role_profile=profile.name,
            allowed_paths=allowed_paths or None,
            model_tier=model_tier or None,
            lane_key=lane_name,
            durable=durable,
        )
        if (
            created_here
            and isinstance(res, dict)
            and not res.get("ok")
            and not res.get("deferred_to_parent")
        ):
            try:
                cur = conn.execute(
                    "DELETE FROM steps WHERE scope_id = ? AND step_id = ? "
                    "AND status = 'pending' AND (child_session IS NULL OR child_session = '')",
                    (scope_id, int(step_id)),
                )
                conn.commit()
                if cur.rowcount:
                    res["cleaned_up_step"] = True
            except Exception:
                pass
        return json.dumps(res)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_spawn failed: %s", exc)
        return _fail(f"internal error: {exc}")


def hive_wake(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    try:
        conn = _connect()
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        scope_id = _resolve_scope_id(conn, args, session_id, prefer_owned=True)
        if not scope_id:
            return _fail("no active scope for this session")
        target = _text(args.get("target") or args.get("member"), "target").strip()
        action = _text(args.get("action"), "action").strip().lower()
        message = _text(args.get("message") or args.get("reason"), "message", limit=2000).strip()
        if not target or not action:
            return _fail("target and action are required")
        timeout_s = _int(args.get("timeout_s"), 30, low=1, high=60)
        ctx = kwargs.get("ctx") or get_ctx()
        res = _driver.wake_member(ctx, conn, scope_id, target, action, message=message, timeout_s=timeout_s)
        return json.dumps(res)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("hive_wake failed: %s", exc)
        return _fail(f"internal error: {exc}")


TOOL_HANDLERS = {
    "hive_submit": hive_submit,
    "hive_escalate": hive_escalate,
    "hive_inbox": hive_inbox,
    "hive_post": hive_post,
    "hive_claim": hive_claim,
    "hive_scope": hive_scope,
    "hive_spawn": hive_spawn,
    "hive_wake": hive_wake,
}

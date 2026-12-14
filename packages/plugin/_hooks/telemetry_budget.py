"""Tool activity classification, failure/error streak tracking, budget spans, and API telemetry hooks."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .facade import import_plugin_module as _import_plugin_module

_event_hub = _import_plugin_module(__package__, "event_hub")
_ig = _import_plugin_module(__package__, "intent_guard")
_rs = _import_plugin_module(__package__, "runtime_state")
from .opt_in import _unwrap_tool_call, logger


_STALE_WRITE_LOCKOUT_RE = re.compile(
    r"(?:stale_write_blocked|offset/limit\s+pagination|partial\s+view|has\s+not\s+seen\s+its\s+full\s+current\s+content|without\s+a\s+full\s+view|modified\s+since\s+(?:it\s+was\s+)?last\s+read)",
    re.IGNORECASE,
)
_LOCKOUT_PATH_RE = re.compile(
    r"(?:overwrite|edit|writing|write)\s+(?:['\"]([^'\"\r\n]+?)['\"]|((?:[A-Za-z]:)?[^\r\n'\"]+?)(?=:?\s*$|\s*:\s|\s+[-—–]+\s+|\s*[—–]+\s*|\s*\(|\s+(?:exists|was|has|is)\b))",
    re.IGNORECASE,
)
_TEST_CMD_RE = re.compile(
    r"(?:^|[\s;|&(])(?:pytest|py\.test|unittest|vitest|jest|mocha|playwright|"
    r"node\s+--test|npm\s+test|pnpm\s+test|yarn\s+test)\b",
    re.IGNORECASE,
)


def _short_activity_cmd(cmd: str) -> str:
    s = re.sub(r"^\s*cd\s+(?:\"[^\"]+\"|'[^']+'|\S+)\s*(?:&&|;)\s*", "", str(cmd or "").strip())
    s = " ".join(s.split())
    return s[:36]


def classify_tool_activity(tool_name: str, args: Any = None, *, role_profile: str = "") -> tuple[str, str, str, str]:
    tname, payload = _unwrap_tool_call(tool_name, args)
    tlow = str(tname or "").strip().lower()
    role_low = str(role_profile or "").strip().lower()
    is_qa = role_low in _rs._QA_ROLE_PROFILES
    raw_path = ""
    for k in ("path", "file_path", "target", "notebook_path"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            raw_path = v.strip()
            break
    bname = os.path.basename(raw_path.replace("\\", "/").rstrip("/")) if raw_path else ""

    if tlow in ("read_file", "view_file", "read_media"):
        lbl = f"Reading {bname}" if bname else "Reading file"
        return ("reviewing" if is_qa else "reading"), lbl, bname, "read"
    if tlow == "skill_view":
        sk = str(payload.get("name") or payload.get("skill") or "").strip()[:32]
        return "reading", (f"Reading skill {sk}" if sk else "Reading skill"), sk, "read"
    if tlow == "tool_describe":
        nms = _ig._str_or_list_items(payload.get("names") or payload.get("name") or payload.get("tools"))
        lbl_nm = nms[0][:28] if nms else ""
        return "reading", (f"Inspecting {lbl_nm}" if lbl_nm else "Inspecting schemas"), lbl_nm, "read"
    if tlow in ("patch", "str_replace", "edit_file", "notebook_edit"):
        return "writing", (f"Editing {bname}" if bname else "Editing file"), bname, "edit"
    if tlow in ("write_file", "create_file", "move_file", "copy_file", "delete_file"):
        return "writing", (f"Writing {bname}" if bname else "Writing file"), bname, "write"
    if tlow in ("search_files", "grep", "find_files", "list_dir"):
        pat = str(payload.get("pattern") or payload.get("query") or bname or "").strip()[:32]
        return "searching", (f"Searching {pat}" if pat else "Searching files"), pat, "search"
    if tlow == "tool_search":
        qs = _ig._str_or_list_items(payload.get("queries") or payload.get("query") or payload.get("q"))
        q = qs[0][:32] if qs else ""
        return "searching", (f"Discovering {q}" if q else "Searching tools"), q, "search"
    if tlow == "web_search":
        q = str(payload.get("query") or payload.get("q") or "").strip()[:32]
        return "searching", (f"Searching {q}" if q else "Web search"), q, "search"
    if tlow == "web_fetch":
        urls = payload.get("urls")
        u = str((urls[0] if isinstance(urls, (list, tuple)) and urls else None) or payload.get("url") or "").strip()[:40]
        return "searching", (f"Fetching {u}" if u else "Fetching page"), u, "search"
    if tlow == "browser_exec" or tlow.startswith("browser_"):
        return ("reviewing" if is_qa else "running"), "Browser QA", tlow, "browser"
    if tlow == "vision_analyze":
        return ("reviewing" if is_qa else "reading"), "Inspecting image", bname or "screenshot", "vision"
    if tlow == "execute_code":
        return ("reviewing" if is_qa else "running"), "Running Python", "execute_code", "run"
    if tlow in _rs._SHELL_TOOLS:
        cmd = _ig._terminal_command(payload)
        short = _short_activity_cmd(cmd)
        if cmd and _TEST_CMD_RE.search(cmd):
            lbl = "Verifying tests" if is_qa else "Running tests"
            return ("reviewing" if is_qa else "running"), lbl, short, "test"
        if is_qa:
            return "reviewing", (f"Verifying {short}" if short else "Verifying changes"), short, "run"
        return "running", (f"Running {short}" if short else "Running command"), short, "run"
    if tlow == "hive_post":
        to = str(payload.get("to") or "").strip().lstrip("@")[:24]
        if payload.get("decision") or str(payload.get("kind") or "").strip().lower() == "need_decision":
            return "coordinating", (f"Asking @{to}" if to else "Raising decision"), to, "escalate"
        return "coordinating", (f"Posting to @{to}" if to else "Posting update"), to, "post"
    if tlow == "hive_wake":
        act = str(payload.get("action") or "wake").strip().lower()
        to = str(payload.get("target") or "").strip().lstrip("@")[:24]
        if act == "wait":
            return "waiting_tool", "Waiting on board", to, "wait"
        return "coordinating", (f"Waking @{to}" if to else "Waking teammate"), to, "post"
    if tlow == "hive_spawn":
        batch = payload.get("workers") or payload.get("team")
        if isinstance(batch, (list, tuple)) and batch:
            return "coordinating", f"Spawning {len(batch)} teammates", f"{len(batch)} lanes", "spawn"
        who = str(payload.get("name") or payload.get("role") or payload.get("role_profile") or "").strip().lstrip("@")[:24]
        return "coordinating", (f"Spawning @{who}" if who else "Spawning teammate"), who, "spawn"
    if tlow == "delegate_task":
        who = str(payload.get("goal") or payload.get("role") or "").strip()[:24]
        return "coordinating", "Delegating task", who, "spawn"
    if tlow == "hive_submit":
        out_s = str(payload.get("outcome") or payload.get("status") or payload.get("verdict") or "").strip().lower()
        if is_qa:
            ak = "reviewing"
        elif out_s in ("done", "pass", "passed", "ok", "completed"):
            ak = "done"
        elif out_s in ("blocked", "fail", "failed"):
            ak = "blocked"
        else:
            ak = "coordinating"
        return ak, "Submitting step", out_s, "submit"
    if tlow == "hive_escalate":
        return "coordinating", "Escalating", str(payload.get("to") or payload.get("action") or ""), "escalate"
    if tlow == "hive_scope":
        act = str(payload.get("action") or "status").strip().lower()
        target = str(payload.get("target") or "").strip().lstrip("@")[:24]
        if act in ("retire", "cancel") and target:
            return "coordinating", f"{act.capitalize()} @{target}", target, "coord"
        return "coordinating", f"Scope {act}", target, "coord"
    if tlow in ("hive_inbox", "hive_claim"):
        if tlow == "hive_inbox" and payload.get("wait"):
            return "waiting_tool", "Waiting on inbox", "", "wait"
        return "coordinating", f"Checking {tlow}", "", "coord"
    if tlow == "hive_memory":
        act = str(payload.get("action") or "query").strip().lower()
        key = str(payload.get("key") or payload.get("query") or "").strip()[:24]
        ak = "searching" if act in ("query", "list", "get", "read", "search") else "coordinating"
        return ak, (f"Memory {act}: {key}" if key else f"Memory {act}"), key, "coord"
    if tlow == "hive_artifact":
        act = str(payload.get("action") or "list").strip().lower()
        target_art = str(payload.get("artifact_id") or payload.get("kind") or "").strip()[:24]
        if act in ("list", "fetch", "slice"):
            return "reading", (f"Artifact {act}: {target_art}" if target_art else f"Artifact {act}"), target_art, "read"
        return "writing", (f"Artifact {act}: {target_art}" if target_art else f"Artifact {act}"), target_art, "write"
    if tlow == "hive_task":
        act = str(payload.get("action") or "dag").strip().lower()
        target_task = str(payload.get("task") or payload.get("step_id") or payload.get("task_id") or payload.get("parent_step_id") or "").strip()[:24]
        return "coordinating", (f"Task {act}" if not target_task else f"Task {act} {target_task}"), target_task, "coord"
    if tlow == "hive_review":
        act = str(payload.get("action") or "status").strip().lower()
        target_rev = str(payload.get("review_id") or payload.get("artifact_ref") or "").strip()[:24]
        return "reviewing", (f"Review {act}: {target_rev}" if target_rev else f"Review {act}"), target_rev, "coord"
    return ("reviewing" if is_qa else "running"), f"Running {tname}"[:48], tname, "tool"


def _args_hash(args: Any) -> str:
    try:
        raw = json.dumps(args, sort_keys=True, default=str)
    except Exception:
        raw = str(args)[:256]
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def _failure_streak_get(session_id: str, tool_name: str, args_hash: str) -> int:
    key = (session_id, tool_name, args_hash)
    with _rs._STREAK_LOCK:
        return int(_rs._FAILURE_STREAK.get(key, 0))


def _failure_streak_update(session_id: str, tool_name: str, args_hash: str, failed: bool) -> int:
    key = (session_id, tool_name, args_hash)
    with _rs._STREAK_LOCK:
        if not failed:
            _rs._FAILURE_STREAK.pop(key, None)
            return 0
        val = int(_rs._FAILURE_STREAK.get(key, 0)) + 1
        _rs._FAILURE_STREAK[key] = val
        _rs._FAILURE_STREAK.move_to_end(key)
        while len(_rs._FAILURE_STREAK) > _rs._STREAK_CAP:
            _rs._FAILURE_STREAK.popitem(last=False)
        return val


_ERR_TMP_PATH_RE = re.compile(r"(?:/tmp/|/var/folders/|C:\\Users\\[^\\]+\\AppData\\Local\\Temp\\)[^\s'\"]+", re.IGNORECASE)
_ERR_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_ERR_HEX_RE = re.compile(r"\b0x[0-9a-f]{4,}\b", re.IGNORECASE)
_ERR_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b")
_ERR_LOCAL_PORT_RE = re.compile(r"((?:127\.0\.0\.1|localhost|\[::1\])):\d{2,5}\b", re.IGNORECASE)
_ERR_LINE_COL_RE = re.compile(r"\bline\s+\d+(?:,\s*col(?:umn)?\s+\d+)?", re.IGNORECASE)
_ERR_COLON_LINE_RE = re.compile(r":\d+(?::\d+)?(?=\s|:|$)")


def _extract_error_text(result: Any) -> str:
    if result is None:
        return ""
    if isinstance(result, Mapping):
        for k in ("error", "stderr", "message", "detail", "output", "stdout"):
            val = result.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
        try:
            return json.dumps(result, default=str)[:800]
        except Exception:
            return str(result)[:800]
    if isinstance(result, str):
        s = result.strip()
        if s.startswith("{"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, Mapping):
                    return _extract_error_text(parsed)
            except Exception:
                pass
        return s[:800]
    return str(result)[:800]


def _extract_lockout_path(err_txt: str) -> str:
    m = _LOCKOUT_PATH_RE.search(str(err_txt or ""))
    if not m:
        return ""
    return str(m.group(1) or m.group(2) or "").strip()


def _is_stale_write_lockout_result(result: Any, err_txt: str = "") -> bool:
    if isinstance(result, Mapping) and result.get("stale_write_blocked") is True:
        return True
    elif isinstance(result, str) and result.strip().startswith("{"):
        try:
            parsed = json.loads(result)
            if isinstance(parsed, Mapping) and parsed.get("stale_write_blocked") is True:
                return True
        except Exception:
            pass
    probe = err_txt if err_txt else _extract_error_text(result)
    return bool(probe and _STALE_WRITE_LOCKOUT_RE.search(probe))


def _normalize_error_signature(result: Any, tool_name: str = "", *, args: Any = None) -> tuple[str, str]:
    raw_txt = _extract_error_text(result)
    cleaned = _rs._CTRL_RE.sub("", _rs._ANSI_RE.sub("", str(raw_txt or ""))).strip()
    if _is_stale_write_lockout_result(result, cleaned):
        path_tok = _extract_lockout_path(cleaned).replace("\\", "/").lower()
        if not path_tok and args is not None:
            a = _rs._args_dict(args)
            path_tok = str(a.get("path") or a.get("file_path") or a.get("target_file") or "").strip().replace("\\", "/").lower()
        base_tok = path_tok.rsplit("/", 1)[-1] if path_tok else ""
        norm_key = f"stale_write_lockout:{base_tok or tool_name}"
        sig = hashlib.sha256(f"{tool_name}:{norm_key}".encode("utf-8", errors="ignore")).hexdigest()[:16]
        return sig, _rs._flat(cleaned or norm_key, 140)
    if not cleaned:
        return "", ""
    norm = _ERR_TMP_PATH_RE.sub("<TMP>", cleaned)
    norm = _ERR_UUID_RE.sub("<UUID>", norm)
    norm = _ERR_TS_RE.sub("<TS>", norm)
    norm = _ERR_HEX_RE.sub("<HEX>", norm)
    norm = _ERR_LOCAL_PORT_RE.sub("<LOCAL_PORT>", norm)
    norm = _ERR_LINE_COL_RE.sub("line <N>", norm)
    norm = _ERR_COLON_LINE_RE.sub(":<N>", norm)
    norm = " ".join(norm.split()).lower()[:400]
    if not norm:
        return "", ""
    sig = hashlib.sha256(f"{tool_name}:{norm}".encode("utf-8", errors="ignore")).hexdigest()[:16]
    snippet = _rs._flat(cleaned, 140)
    return sig, snippet


def _consec_err_get(session_id: str, tool_name: str) -> tuple[int, str]:
    with _rs._STREAK_LOCK:
        entry = _rs._CONSEC_ERR.get((session_id, tool_name))
        if not entry:
            return 0, ""
        return int(entry[1]), str(entry[2])


def _consec_err_update(session_id: str, tool_name: str, result: Any, failed: bool, *, args: Any = None) -> int:
    key = (session_id, tool_name)
    if not failed:
        with _rs._STREAK_LOCK:
            _rs._CONSEC_ERR.pop(key, None)
        return 0
    sig, snippet = _normalize_error_signature(result, tool_name=tool_name, args=args)
    if not sig:
        return 0
    with _rs._STREAK_LOCK:
        prev = _rs._CONSEC_ERR.get(key)
        cnt = (int(prev[1]) + 1) if (prev and prev[0] == sig) else 1
        _rs._CONSEC_ERR[key] = (sig, cnt, snippet)
        _rs._CONSEC_ERR.move_to_end(key)
        while len(_rs._CONSEC_ERR) > _rs._STREAK_CAP:
            _rs._CONSEC_ERR.popitem(last=False)
        return cnt


def _consec_err_clear_session(*session_ids: str) -> None:
    sids = {str(s).strip() for s in session_ids if str(s or "").strip()}
    if not sids:
        return
    with _rs._STREAK_LOCK:
        for k in [k for k in _rs._CONSEC_ERR if k[0] in sids]:
            _rs._CONSEC_ERR.pop(k, None)


def _clear_failure_streak_for_session(*session_ids: str) -> None:
    sids = {str(s).strip() for s in session_ids if str(s or "").strip()}
    if not sids:
        return
    with _rs._STREAK_LOCK:
        for k in [k for k in _rs._FAILURE_STREAK if k[0] in sids]:
            _rs._FAILURE_STREAK.pop(k, None)
        for k in [k for k in _rs._CONSEC_ERR if k[0] in sids]:
            _rs._CONSEC_ERR.pop(k, None)


def _failure_streak_reset_session(*session_ids: str) -> int:
    """FRIC-03: drop every loop-entropy failure streak owned by these sessions.

    The breaker answers "did this *identical* call fail the same way three times?" — an edit
    landing between two runs changes the world behind those identical arguments, so an
    `edit → pytest(fail) → edit → pytest(fail)` TDD loop must never accumulate into
    ``CIRCUIT_BREAKER_THRESHOLD`` and block the legitimate retry. Called from the post-tool
    hook the moment a workspace write succeeds; returns how many streaks were cleared.
    """
    sids = {str(s).strip() for s in session_ids if str(s or "").strip()}
    if not sids:
        return 0
    with _rs._STREAK_LOCK:
        keys = [k for k in _rs._FAILURE_STREAK if k[0] in sids]
        for k in keys:
            _rs._FAILURE_STREAK.pop(k, None)
    return len(keys)


def _note_workspace_write_success(*session_ids: str) -> int:
    """FRIC-03 entry point: a landed workspace write resets this session's failed-call streaks."""
    return _failure_streak_reset_session(*session_ids)


# ── FRIC-04: "hive_submit already told this worker, this turn" ────────────────
#
# `hive_submit` rejects a submission with "run verification first"; `_on_pre_verify` then wants
# to append its own "you modified files and cannot finish yet" continue. Both are the same
# instruction in the same turn, so the worker used to read it twice. `hive_submit` cannot know
# the host's own turn counter, so it arms this one-shot flag keyed on ``(child_session,
# step attempt)``; pre-verify consumes it and stays silent for that turn.
#
# One-shot on purpose: a *retry* turn must still be nudged (the v23 C4-REG contract). The flag
# says "a tool call in the turn that just ended already said this", not "never nag again".
#
# Turn scoping: the arming key is the step attempt (a tool handler cannot see the host's turn
# counter), so a bare key would let an arm from turn N silence every later turn of the same
# attempt. Each arm therefore also records the turn marker that was live when it was set
# (``runtime_state``'s pinned turn epoch/start, refreshed by ``subagent_start``); an arm whose
# marker no longer matches the current turn is stale and is dropped, never honoured.
_SUBMIT_NUDGE_LOCK = threading.Lock()
_SUBMIT_NUDGE_TTL_S = 180.0
_SUBMIT_NUDGE_CAP = 512
_SUBMIT_NUDGED: dict[tuple[str, str], tuple[float, tuple[Any, Any]]] = {}


def _turn_marker(session_id: str) -> tuple[Any, Any]:
    """The turn identity of a session (``(epoch, start_ts)``); ``(None, None)`` when unknown."""
    try:
        epoch, started = _rs._turn_epoch_pinned(session_id)
    except Exception:
        return (None, None)
    return (epoch, started)


def swarm_turn_nudge_key(turn_epoch: Any) -> str:
    """Canonical per-turn arming key (``ep:<step attempt>``); the one submit can compute."""
    try:
        epoch = max(1, int(turn_epoch or 1))
    except (TypeError, ValueError):
        epoch = 1
    return f"ep:{epoch}"


def note_submit_evidence_rejection(session_id: str, turn_epoch: Any = 0) -> None:
    """FRIC-04: arm the one-shot flag so pre_verify does not repeat this rejection."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    key = (sid, swarm_turn_nudge_key(turn_epoch))
    now = time.monotonic()
    marker = _turn_marker(sid)
    with _SUBMIT_NUDGE_LOCK:
        if len(_SUBMIT_NUDGED) > _SUBMIT_NUDGE_CAP:
            horizon = now - _SUBMIT_NUDGE_TTL_S
            for stale in [k for k, v in _SUBMIT_NUDGED.items() if float(v[0]) < horizon]:
                _SUBMIT_NUDGED.pop(stale, None)
        _SUBMIT_NUDGED[key] = (now, marker)


def submit_evidence_nudge_armed(session_id: str, turn_epoch: Any = 0) -> bool:
    """FRIC-04: consume the flag; ``True`` means a submit *in this turn* already said it.

    An arm that was recorded in an earlier turn is stale even when the step attempt has not
    moved: the retry turn must be nudged (v23 C4-REG).
    """
    sid = str(session_id or "").strip()
    if not sid:
        return False
    key = (sid, swarm_turn_nudge_key(turn_epoch))
    now = time.monotonic()
    with _SUBMIT_NUDGE_LOCK:
        armed = _SUBMIT_NUDGED.pop(key, None)
    if armed is None:
        return False
    ts, marker = armed[0], armed[1]
    if (now - float(ts or 0.0)) >= _SUBMIT_NUDGE_TTL_S:
        return False
    return marker == _turn_marker(sid)


def reset_submit_evidence_nudges_for_tests() -> None:
    with _SUBMIT_NUDGE_LOCK:
        _SUBMIT_NUDGED.clear()


def record_scope_metric(conn: Any, scope_id: str, key: str, *, inc: float = 1.0, value: float | None = None) -> dict[str, Any]:
    """OBS-09: bump/set one per-scope metric through the bus owner; never raises."""
    fn = getattr(_rs._bus_mod(), "record_scope_metric", None)
    if not callable(fn) or conn is None or not str(scope_id or "").strip():
        return {"ok": False, "error": "metrics_unavailable"}
    try:
        return dict(fn(conn, str(scope_id).strip(), str(key), inc=inc, value=value) or {})
    except Exception as exc:  # a counter must never break the turn it is measuring
        return {"ok": False, "error": f"metrics_write_failed: {type(exc).__name__}"}


def _scope_turn_total(conn: Any, scope_id: str) -> int:
    """How many teammate turns this scope has actually run (one per roster wake)."""
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(wake_count), 0) FROM roster WHERE scope_id = ?",
            (str(scope_id or "").strip(),),
        ).fetchone()
        return max(0, int((row or [0])[0] or 0))
    except Exception:
        return 0


def record_wasted_turn_ratio(conn: Any, scope_id: str) -> dict[str, Any]:
    """OBS-09: refresh ``wasted_turn_ratio`` = ``(gate_blocks + submit_rejections) / turns``.

    ``turns`` is the scope's own wake count, floored by the block counts themselves: a block or
    a rejected submit is proof that at least that many turns ran, so the ratio stays a ratio
    (``<= 1``) even before the roster numbers settle. Both counters are the recorded ones
    (``record_scope_metric``), never re-derived from event payloads.
    """
    sid = str(scope_id or "").strip()
    if conn is None or not sid:
        return {"ok": False, "error": "metrics_unavailable"}
    blocks = rejects = 0
    try:
        stored = _rs._bus_mod().runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}
        if isinstance(stored, dict):
            blocks = int(float(stored.get("gate_blocks") or 0))
            rejects = int(float(stored.get("submit_rejections") or 0))
    except Exception:
        blocks = rejects = 0
    wasted = max(0, blocks) + max(0, rejects)
    turns = max(1, _scope_turn_total(conn, sid), wasted)
    return record_scope_metric(conn, sid, "wasted_turn_ratio", value=round(wasted / turns, 3))


def _check_budget_and_record_span(
    sid: str,
    coords: tuple[str, str] | None,
    *,
    hook_point: str,
    elapsed_s: float | None = None,
    had_err: bool = False,
    cost_usd: float = 0.0,
    uncached_tokens: int = 0,
    files_changed: int = 0,
    loc_churn: int = 0,
    emit_span: bool = True,
    force_flush: bool = False,
) -> str | None:
    """Run O(1) RAM blast-radius budget check (pre) or coalesced 1.0s usage+span buffering (post)."""
    if not coords or not sid:
        return None
    scope_id = str(coords[1] or coords[0] or "").strip()
    if not scope_id:
        return None
    bus_m = _rs._bus_mod()
    if not hasattr(bus_m, "record_usage_and_check_budget"):
        return None
    try:
        has_post_delta = (
            elapsed_s is not None
            or had_err
            or float(cost_usd or 0.0) > 0.0
            or int(uncached_tokens or 0) > 0
            or int(files_changed or 0) > 0
            or int(loc_churn or 0) > 0
            or force_flush
        )
        if not has_post_delta:
            return _rs._SCOPE_USAGE_BUFFER.check_budget(sid, scope_id)

        rc = _rs.get_runtime_config()
        want_span = bool(emit_span and elapsed_s is not None and rc.get("enable_flamegraph_spans", True))
        span_ev: dict[str, Any] | None = None
        if want_span:
            span_ev = {
                "ts": time.time(),
                "scope_id": scope_id,
                "epoch_num": 0,
                "event_type": f"span.{hook_point}",
                "actor": sid,
                "payload": {
                    "duration_ms": round(max(0.0, float(elapsed_s or 0.0)) * 1000.0, 2),
                    "error": bool(had_err),
                },
            }
        return _rs._SCOPE_USAGE_BUFFER.record_delta(
            sid,
            scope_id,
            cost_usd=max(0.0, float(cost_usd or 0.0)),
            uncached_tokens=max(0, int(uncached_tokens or 0)),
            wall_seconds=max(0.0, float(elapsed_s or 0.0)),
            files_changed=max(0, int(files_changed or 0)),
            loc_churn=max(0, int(loc_churn or 0)),
            tool_errors=1 if had_err else 0,
            span_event=span_ev,
            force=bool(force_flush),
        )
    except Exception as exc:
        logger.debug("hermes-swarm budget/span fail-open (%s): %s", hook_point, exc)
    return None


def _on_pre_api_request(*, session_id: str = "", **_: Any) -> None:
    try:
        sid = str(session_id or "").strip()
        if not sid:
            return
        _rs._record_live_llm_session(sid)
        if not _rs._is_in_ram_swarm_maps(sid) and (
            _rs._is_known_cold_session(sid) or _rs._is_non_swarm_seen(sid)
        ):
            return
        canon = _rs._tip_alias_get(sid) or sid
        coords = _rs._resolve_swarm_coords(canon) or _rs._resolve_swarm_coords(sid)
        if not coords:
            return
        with _rs._SPAN_TIMING_LOCK:
            _rs._API_START_TS[canon] = time.monotonic()
            if len(_rs._API_START_TS) > _rs._TELEMETRY_CAP:
                _rs._API_START_TS.popitem(last=False)
        freeze_msg = _check_budget_and_record_span(canon, coords, hook_point="llm_execution")
        if freeze_msg:
            logger.warning("hermes-swarm scope %s frozen on pre_api_request: %s", coords[1], freeze_msg)
            _rs._set_scope_budget_frozen(coords[1], freeze_msg)
        else:
            _rs._set_scope_budget_frozen(coords[1], "")
        _rs._clear_if_settled_stream(canon, sid if sid != canon else "", root_swarm_id=coords[0], scope_id=coords[1], reason="next_turn")
        snap_fn = getattr(_event_hub, "stream_snapshot", None)
        hub = getattr(_event_hub, "EVENT_HUB", None)
        iter_fn = getattr(hub, "stream_begin_iteration", None) if hub is not None else None
        if callable(snap_fn) and callable(iter_fn):
            for target_sid in dict.fromkeys((canon, sid)):
                snap = snap_fn(target_sid)
                if isinstance(snap, Mapping) and not snap.get("settled"):
                    if str(snap.get("assistant_draft") or "") or str(snap.get("thinking_text") or ""):
                        iter_fn(target_sid)
        _rs._set_live_activity(sid, kind="thinking", label="Thinking…", tool="", root_swarm_id=coords[0], scope_id=coords[1])
    except Exception as exc:
        logger.debug("pre_api_request live activity skipped: %s", exc)


def _on_post_api_request(
    *,
    session_id: str = "",
    model: str = "",
    provider: str = "",
    usage: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> None:
    try:
        if not session_id:
            return
        sid_str = str(session_id)
        if not _rs._is_in_ram_swarm_maps(sid_str) and (
            _rs._is_known_cold_session(sid_str) or _rs._is_non_swarm_seen(sid_str)
        ):
            return
        root_id, scope_id, step_id, canon_sid = _rs._resolve_telemetry_target(sid_str)
        if not scope_id and not root_id:
            return
        u = usage if isinstance(usage, Mapping) else {}
        cost_info = _rs._compute_api_request_cost_usd(
            u, model=str(model or ""), response_model=str(kwargs.get("response_model") or ""),
            provider=str(provider or ""), base_url=str(kwargs.get("base_url") or ""),
            api_mode=str(kwargs.get("api_mode") or ""), session_ids=(sid_str, canon_sid),
        )
        eff_sid = canon_sid or sid_str
        in_tok = max(0, int(u.get("input_tokens") or 0))
        out_tok = max(0, int(u.get("output_tokens") or 0))
        cr_tok = max(0, int(u.get("cache_read_tokens") or 0))
        cw_tok = max(0, int(u.get("cache_write_tokens") or 0))
        rs_tok = max(0, int(u.get("reasoning_tokens") or 0))
        if u.get("uncached_tokens") is not None:
            try:
                uncached_tok = max(0, int(u.get("uncached_tokens") or 0))
            except (TypeError, ValueError):
                uncached_tok = max(0, (in_tok - cr_tok) if in_tok >= cr_tok else in_tok) + out_tok + cw_tok
        else:
            uncached_tok = max(0, (in_tok - cr_tok) if in_tok >= cr_tok else in_tok) + out_tok + cw_tok

        cost_delta = 0.0
        with _rs.LIVE_TELEMETRY_LOCK:
            entry = _rs._telemetry_entry(root_id, scope_id, step_id, eff_sid, str(model or ""), str(provider or ""))
            prev_cost = float(entry.get("cost_usd") or 0.0)
            entry["input_tokens"] += in_tok
            entry["output_tokens"] += out_tok
            entry["cache_read_tokens"] += cr_tok
            entry["cache_write_tokens"] += cw_tok
            entry["reasoning_tokens"] += rs_tok
            entry["api_calls"] += 1
            entry["calls"] = entry["api_calls"]
            if cost_info is not None:
                c_kind, c_val = cost_info
                if c_kind == "delta":
                    cost_delta = max(0.0, float(c_val))
                    entry["cost_usd"] = prev_cost + cost_delta
                elif c_kind == "total":
                    new_tot = max(prev_cost, float(c_val))
                    cost_delta = max(0.0, new_tot - prev_cost)
                    entry["cost_usd"] = new_tot
        rev = _rs._bump_live_rev()
        _rs._publish_telemetry_delta(root_id, scope_id, step_id, eff_sid, rev)

        # AIMD recovery & coalesced budget/span recording
        ld = _rs._loop_driver()
        succ_fn = getattr(ld, "note_request_success", None) if ld is not None else None
        if callable(succ_fn):
            try:
                succ_fn(_rs.get_plugin_ctx())
            except Exception:
                pass
        with _rs._SPAN_TIMING_LOCK:
            t0 = _rs._API_START_TS.pop(eff_sid, None)
            if t0 is None and sid_str != eff_sid:
                t0 = _rs._API_START_TS.pop(sid_str, None)
        if t0 is not None or cost_delta > 0.0 or uncached_tok > 0:
            _check_budget_and_record_span(
                eff_sid,
                (root_id, scope_id),
                hook_point="llm_execution",
                elapsed_s=(time.monotonic() - t0) if t0 is not None else 0.0,
                had_err=False,
                cost_usd=cost_delta,
                uncached_tokens=uncached_tok,
                emit_span=(t0 is not None),
            )
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm post_api_request telemetry failed: %s", exc)


def _on_api_request_error(
    *,
    session_id: str = "",
    model: str = "",
    provider: str = "",
    status_code: int | None = None,
    reason: str | None = None,
    error: Any = None,
    **kwargs: Any,
) -> None:
    try:
        if not session_id:
            return
        sid_str = str(session_id)
        if not _rs._is_in_ram_swarm_maps(sid_str) and (
            _rs._is_known_cold_session(sid_str) or _rs._is_non_swarm_seen(sid_str)
        ):
            return
        root_id, scope_id, step_id, canon_sid = _rs._resolve_telemetry_target(sid_str)
        if not scope_id and not root_id:
            return
        err_msg = ""
        if isinstance(error, Mapping):
            err_msg = str(error.get("message") or error.get("type") or "")
        elif error:
            err_msg = str(error)
        is_429 = (
            status_code == 429
            or "429" in str(reason or "")
            or "rate_limit" in str(reason or "").lower()
            or "rate limit" in err_msg.lower()
        )
        eff_sid = canon_sid or sid_str
        with _rs.LIVE_TELEMETRY_LOCK:
            entry = _rs._telemetry_entry(root_id, scope_id, step_id, eff_sid, str(model or ""), str(provider or ""))
            entry["api_errors"] += 1
            if is_429:
                entry["rate_limit_429s"] += 1
                entry["rate_limit_errors"] = entry["rate_limit_429s"]
            if err_msg:
                entry["last_error"] = err_msg[:200]
        rev = _rs._bump_live_rev()
        _rs._publish_telemetry_delta(root_id, scope_id, step_id, eff_sid, rev)

        if is_429:
            ld = _rs._loop_driver()
            backoff_fn = getattr(ld, "note_rate_limit_backoff", None) if ld is not None else None
            if callable(backoff_fn):
                try:
                    ra = float(kwargs.get("retry_after_s") or kwargs.get("retry_after") or 0.0)
                except (TypeError, ValueError):
                    ra = 0.0
                try:
                    backoff_fn(_rs.get_plugin_ctx(), retry_after_s=ra)
                except Exception:
                    pass
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm api_request_error telemetry failed: %s", exc)

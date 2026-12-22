"""Tool activity classification, failure/error streak tracking, budget spans, and API telemetry hooks."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import re
import sys
import threading
import time
from collections import OrderedDict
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


# ── Wave 30.1C: successful submit ends this turn's pre_verify nag ─────────────
# A worker that just submitted successfully must not be nagged by the turn-end verify gate into
# duplicate submits/verification loops. The marker is cleared by any later tool call so a new
# turn's edits are still guarded.
_SUBMIT_OK_LOCK = threading.Lock()
_SUBMIT_OK_TTL_S = 300.0
_SUBMIT_OK: dict[str, float] = {}


def note_submit_success_this_turn(*session_ids: Any) -> None:
    now = time.monotonic()
    ids = [str(s).strip() for s in session_ids if str(s or "").strip()]
    if not ids:
        return
    with _SUBMIT_OK_LOCK:
        if len(_SUBMIT_OK) > 2048:
            horizon = now - _SUBMIT_OK_TTL_S
            for stale in [k for k, v in _SUBMIT_OK.items() if float(v) < horizon]:
                _SUBMIT_OK.pop(stale, None)
        for sid in ids:
            _SUBMIT_OK[sid] = now


def clear_submit_success_turn(*session_ids: Any) -> None:
    ids = [str(s).strip() for s in session_ids if str(s or "").strip()]
    if not ids:
        return
    with _SUBMIT_OK_LOCK:
        for sid in ids:
            _SUBMIT_OK.pop(sid, None)


def submit_success_this_turn(session_id: Any) -> bool:
    """Consume the marker: True when this session submitted successfully in this turn."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _SUBMIT_OK_LOCK:
        ts = _SUBMIT_OK.pop(sid, None)
    if ts is None:
        return False
    return (time.monotonic() - float(ts or 0.0)) < _SUBMIT_OK_TTL_S


def note_tool_after_submit(session_id: Any, tool_name: Any) -> None:
    """Any tool call other than hive_submit ends the post-submit quiet window."""
    name = str(tool_name or "").strip().lower()
    if name in ("hive_submit", "tool_call"):
        return
    clear_submit_success_turn(session_id)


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
    """Return actual LLM call/turn count for ``scope_id`` (never relying solely on ``wake_count``)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return 0
    live_calls = 0
    try:
        with _rs.LIVE_TELEMETRY_LOCK:
            for (sc_k, _, _), ent in _rs.LIVE_TELEMETRY.items():
                if not isinstance(ent, Mapping):
                    continue
                if sc_k == sid or str(ent.get("scope_id") or "") == sid or str(ent.get("root_swarm_id") or "") == sid:
                    live_calls += max(0, int(ent.get("api_calls") or ent.get("calls") or 0))
    except Exception:
        live_calls = 0
    snap_calls = 0
    if conn is not None:
        try:
            snap_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='member_snapshots' LIMIT 1"
            ).fetchone()
            if snap_tbl is not None:
                row = conn.execute(
                    "SELECT COALESCE(SUM(calls), 0) FROM member_snapshots WHERE scope_id = ?",
                    (sid,),
                ).fetchone()
                snap_calls = max(0, int((row or [0])[0] or 0))
        except Exception:
            snap_calls = 0
    wake_total = 0
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT COALESCE(SUM(wake_count), 0) FROM roster WHERE scope_id = ?",
                (sid,),
            ).fetchone()
            wake_total = max(0, int((row or [0])[0] or 0))
        except Exception:
            wake_total = 0
    return max(live_calls, snap_calls, wake_total)


def record_wasted_turn_ratio(conn: Any, scope_id: str) -> dict[str, Any]:
    """OBS-09: refresh ``wasted_turn_ratio`` = ``(gate_blocks + submit_rejections) / llm_calls``.

    Divides recorded friction counters by the scope's actual LLM call count (live telemetry
    ``api_calls`` / ``member_snapshots.calls``, falling back to ``roster.wake_count`` only when
    neither call count is present yet), floored by ``wasted`` so the ratio stays ``<= 1.0``.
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


# ── Wave 28.2A: lean scope budget cap + 15% verification close reserve ────────
#
# A non-zero scope ceiling (``max_cost_usd``/``max_tokens`` on the scope, or the plugin's
# ``max_cost_usd_default``/``max_tokens_default``; ``0`` = unlimited) locks 15% for the
# close: @verifier/@judge roles and @synthesizer may spend the reserve while builders stop
# expanding at 85%. At 75% helpers are downshifted (fast route + clamped effort); at 85%
# the wrap-up directive is recorded and builders are refused further spend.

BUDGET_CLOSE_RESERVE_FRACTION = 0.15
BUDGET_DOWNSHIFT_FRACTION = 0.75
BUDGET_WRAPUP_FRACTION = 0.85
_BUDGET_HELPER_CANONICAL_ROLES = frozenset(
    {"briefer", "chore", "secretary", "refinery", "planner", "librarian"}
)
_BUDGET_HELPER_LEGACY_NAMES = frozenset({"toolsmith", "steward", "stewards"})
_BUDGET_EFFORT_LADDER: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
_BUDGET_MIN_EFFORT_FLOOR = "low"
_BUDGET_TOKEN_OFF = frozenset({"", "0", "off", "none", "unlimited", "false", "no", "disable", "disabled"})
_ROOT_PKG = (__package__ or "").rpartition(".")[0]
_BUDGET_RAM_LOCK = threading.Lock()
_BUDGET_RAM: dict[str, dict[str, Any]] = {}
_BUDGET_PHASE_RECORDED: dict[str, str] = {}
_BUDGET_WRAPUP_NOTIFIED: set[str] = set()
_ACTIVE_BUDGET_SCOPE = ""
_API_HOOK_TLS = threading.local()


@contextlib.contextmanager
def _api_hook_conn_scope(session_id: str):
    """Pool at most one SQLite connection across an entire ``post_api_request`` invocation."""
    prev_slot = getattr(_API_HOOK_TLS, "pool_slot", None)
    slot: dict[str, Any] = {"session_id": str(session_id or ""), "conn": None, "must_close": False}
    _API_HOOK_TLS.pool_slot = slot
    try:
        yield slot
    finally:
        _API_HOOK_TLS.pool_slot = prev_slot
        pooled = slot.get("conn")
        if pooled is not None:
            with contextlib.suppress(Exception):
                _rs._close_conn(pooled, force_close=bool(slot.get("must_close")))


def _borrow_api_conn(session_id: str) -> tuple[Any, bool]:
    """Open (or borrow from the active ``post_api_request`` pool) a hook DB connection."""
    sid = str(session_id or "")
    slot = getattr(_API_HOOK_TLS, "pool_slot", None)
    if isinstance(slot, dict) and slot.get("session_id") == sid:
        if slot.get("conn") is not None:
            return slot["conn"], False
        conn, must_close = _rs._open_hook_conn(session_id)
        if conn is not None:
            slot["conn"] = conn
            slot["must_close"] = must_close
        return conn, False
    return _rs._open_hook_conn(session_id)


def _release_api_conn(conn: Any, must_close: bool) -> None:
    """Release a connection from ``_borrow_api_conn`` unless owned by the active pool."""
    if conn is None:
        return
    slot = getattr(_API_HOOK_TLS, "pool_slot", None)
    if isinstance(slot, dict) and slot.get("conn") is conn:
        return
    _rs._close_conn(conn, force_close=must_close)


def _coerce_nonneg_float(raw: Any, default: float = 0.0) -> float:
    if raw is None or isinstance(raw, bool):
        return float(default)
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return float(default)


def _coerce_nonneg_int(raw: Any, default: int = 0) -> int:
    if raw is None or isinstance(raw, bool):
        return int(default)
    try:
        return max(0, int(float(raw)))
    except (TypeError, ValueError):
        return int(default)


def _parse_token_limit(raw: Any, default: int = 0) -> int:
    """Parse a token ceiling; ``0``/``off``/``unlimited`` = ``0`` (unlimited)."""
    if raw is None or isinstance(raw, bool):
        return int(default)
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    text = str(raw).strip().lower()
    if text in _BUDGET_TOKEN_OFF:
        return 0
    mult = 1
    if text.endswith("k"):
        mult, text = 1000, text[:-1].strip()
    elif text.endswith("m"):
        mult, text = 1_000_000, text[:-1].strip()
    try:
        return max(0, int(float(text) * mult))
    except (TypeError, ValueError):
        return int(default)


def _runtime_config_snapshot() -> dict[str, Any]:
    fn = getattr(_rs, "get_runtime_config", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            cfg = fn()
            if isinstance(cfg, Mapping):
                return dict(cfg)
    return {}


def _cfg_ctx(ctx: Any, key: str) -> Any:
    fn = getattr(ctx, "get_config", None) if ctx is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return fn(key, None)
    return None


def _explicit_tokens_default(runtime_cfg: Any = None, ctx: Any = None) -> int:
    """Whole-scope token budget default (``0`` = unlimited).

    Iteration 7 (A-07): prefers ``max_scope_tokens_default`` / ``HERMES_SWARM_MAX_SCOPE_TOKENS``
    so per-response completion limits (``child_response_max_tokens``) never collide with
    whole-scope token ceilings; falls back to legacy ``max_tokens_default`` / ``HERMES_SWARM_MAX_TOKENS``
    only when explicitly set > 0.
    """
    rc = runtime_cfg if isinstance(runtime_cfg, Mapping) else _runtime_config_snapshot()
    for key in ("max_scope_tokens_default", "scope_max_uncached_tokens_default"):
        if key in rc and rc.get(key) is not None:
            val = _parse_token_limit(rc.get(key), 0)
            if val > 0:
                return val
    for key in ("max_scope_tokens_default", "scope_max_uncached_tokens_default"):
        ctx_val = _cfg_ctx(ctx, key)
        if ctx_val is not None:
            val = _parse_token_limit(ctx_val, 0)
            if val > 0:
                return val
    for env_key in ("HERMES_SWARM_MAX_SCOPE_TOKENS", "HERMES_SWARM_MAX_TOKENS"):
        env_raw = os.environ.get(env_key)
        if env_raw is not None and str(env_raw).strip() != "":
            val = _parse_token_limit(env_raw, 0)
            if val > 0:
                return val
    if "max_tokens_default" in rc and rc.get("max_tokens_default") is not None:
        return _parse_token_limit(rc.get("max_tokens_default"), 0)
    ctx_legacy = _cfg_ctx(ctx, "max_tokens_default")
    if ctx_legacy is not None:
        return _parse_token_limit(ctx_legacy, 0)
    return 0


def _host_module(name: str) -> Any:
    mod = sys.modules.get(name)
    if mod is not None:
        return mod
    with contextlib.suppress(Exception):
        return importlib.import_module(name)
    return None


def _plugin_module(dotted: str) -> Any:
    names = [f"{_ROOT_PKG}.{dotted}"] if _ROOT_PKG else []
    names.append(dotted)
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
        with contextlib.suppress(Exception):
            return importlib.import_module(name)
    with contextlib.suppress(Exception):
        plugin_dir = str(Path(__file__).resolve().parent.parent)
        if plugin_dir not in sys.path:
            sys.path.insert(0, plugin_dir)
        return importlib.import_module(dotted)
    return None


def resolve_scope_budget_cap(limits: Any = None, *, runtime_cfg: Any = None, ctx: Any = None) -> dict[str, Any]:
    """Effective scope ceilings: scope limits override plugin defaults; ``0`` = unlimited."""
    lim = limits if isinstance(limits, Mapping) else {}
    rc = runtime_cfg if isinstance(runtime_cfg, Mapping) else _runtime_config_snapshot()
    scope_cost = _coerce_nonneg_float(lim.get("max_cost_usd"), 0.0)
    if "max_cost_usd_default" in rc:
        default_cost = _coerce_nonneg_float(rc.get("max_cost_usd_default"), 0.0)
    else:
        default_cost = _coerce_nonneg_float(_cfg_ctx(ctx, "max_cost_usd_default"), 0.0)
    cost_cap = scope_cost if scope_cost > 0.0 else default_cost
    scope_tokens = 0
    for key in ("max_tokens", "max_uncached_tokens"):
        val = _parse_token_limit(lim.get(key), 0)
        if val > 0:
            scope_tokens = val
            break
    token_cap = scope_tokens if scope_tokens > 0 else _explicit_tokens_default(rc, ctx)
    has_cap = bool(cost_cap > 0.0 or token_cap > 0)
    return {
        "max_cost_usd": cost_cap,
        "max_tokens": token_cap,
        "cost_unlimited": bool(cost_cap <= 0.0),
        "tokens_unlimited": bool(token_cap <= 0),
        "reserve_active": has_cap,
        "reserve_fraction": BUDGET_CLOSE_RESERVE_FRACTION if has_cap else 0.0,
        "builder_fraction": 1.0 - BUDGET_CLOSE_RESERVE_FRACTION,
        "cost_reserve_usd": round(cost_cap * BUDGET_CLOSE_RESERVE_FRACTION, 6) if cost_cap > 0 else 0.0,
        "cost_builder_cap_usd": round(cost_cap * (1.0 - BUDGET_CLOSE_RESERVE_FRACTION), 6) if cost_cap > 0 else 0.0,
        "tokens_reserve": int(token_cap * BUDGET_CLOSE_RESERVE_FRACTION) if token_cap > 0 else 0,
        "tokens_builder_cap": int(token_cap * (1.0 - BUDGET_CLOSE_RESERVE_FRACTION)) if token_cap > 0 else 0,
        "cost_source": "scope" if scope_cost > 0 else ("config" if cost_cap > 0 else "unlimited"),
        "tokens_source": "scope" if scope_tokens > 0 else ("config" if token_cap > 0 else "unlimited"),
    }


def evaluate_scope_budget(
    usage: Any = None,
    limits: Any = None,
    *,
    runtime_cfg: Any = None,
    ctx: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Classify a scope's usage: ``ok`` → ``downshift`` (75%) → ``wrapup`` (85%) → ``exhausted``."""
    cap = resolve_scope_budget_cap(limits, runtime_cfg=runtime_cfg, ctx=ctx)
    u = usage if isinstance(usage, Mapping) else {}
    cost_used = _coerce_nonneg_float(u.get("cost_usd"), 0.0)
    tok_raw = u.get("uncached_tokens") if u.get("uncached_tokens") is not None else u.get("tokens")
    tok_used = _coerce_nonneg_int(tok_raw, 0)
    cost_ratio = (cost_used / cap["max_cost_usd"]) if cap["max_cost_usd"] > 0 else None
    tok_ratio = (tok_used / cap["max_tokens"]) if cap["max_tokens"] > 0 else None
    ratios = [r for r in (cost_ratio, tok_ratio) if r is not None]
    ratio = max(ratios) if ratios else None
    if ratio is None:
        phase = "unlimited"
    elif ratio >= 1.0:
        phase = "exhausted"
    elif ratio >= BUDGET_WRAPUP_FRACTION:
        phase = "wrapup"
    elif ratio >= BUDGET_DOWNSHIFT_FRACTION:
        phase = "downshift"
    else:
        phase = "ok"
    return {
        "ok": True,
        "limits": cap,
        "usage": {"cost_usd": round(cost_used, 6), "tokens": tok_used},
        "cost_ratio": (round(cost_ratio, 6) if cost_ratio is not None else None),
        "token_ratio": (round(tok_ratio, 6) if tok_ratio is not None else None),
        "ratio": (round(ratio, 6) if ratio is not None else None),
        "percent": (round(ratio * 100.0, 2) if ratio is not None else None),
        "phase": phase,
        "reserve_active": bool(cap["reserve_active"]),
        "reserve_fraction": BUDGET_CLOSE_RESERVE_FRACTION if cap["reserve_active"] else 0.0,
        "builder_fraction": (1.0 - BUDGET_CLOSE_RESERVE_FRACTION) if cap["reserve_active"] else 1.0,
        "builder_cap_usd": cap["cost_builder_cap_usd"],
        "builder_cap_tokens": cap["tokens_builder_cap"],
        "verifier_cap_usd": cap["max_cost_usd"],
        "verifier_cap_tokens": cap["max_tokens"],
        "reserve_remaining_usd": (
            round(max(0.0, cap["max_cost_usd"] - cost_used), 6) if cap["max_cost_usd"] > 0 else None
        ),
        "reserve_remaining_tokens": (max(0, cap["max_tokens"] - tok_used) if cap["max_tokens"] > 0 else None),
        "downshift": phase in ("downshift", "wrapup", "exhausted"),
        "wrapup": phase in ("wrapup", "exhausted"),
        "ts": float(now) if now is not None else time.time(),
    }


def is_reserve_role(role_profile: Any) -> bool:
    """True for the close roles that may spend the 15% reserve (canonical judges + synthesizer)."""
    raw = str(role_profile or "").strip().lower().lstrip("@")
    if not raw:
        return False
    pol = _plugin_module("policies")
    if pol is not None:
        judge_fn = getattr(pol, "is_judge_role", None)
        if callable(judge_fn):
            with contextlib.suppress(Exception):
                if bool(judge_fn(raw)):
                    return True
        res_fn = getattr(pol, "resolve_role_profile", None)
        if callable(res_fn):
            with contextlib.suppress(Exception):
                prof = res_fn(raw)
                if bool(getattr(prof, "can_judge", False)):
                    return True
                if str(getattr(prof, "name", "") or "").lower() == "synthesizer":
                    return True
    return False


def is_helper_role(role_profile: Any) -> bool:
    """True for helper/steward seats that downshift first when a scope reaches 75% spend."""
    raw = str(role_profile or "").strip().lower().lstrip("@")
    if not raw:
        return False
    if raw in _BUDGET_HELPER_LEGACY_NAMES:
        return True
    pol = _plugin_module("policies")
    if pol is not None:
        steward_fn = getattr(pol, "is_steward_role", None)
        if callable(steward_fn):
            with contextlib.suppress(Exception):
                if bool(steward_fn(raw)):
                    return True
        res_fn = getattr(pol, "resolve_role_profile", None)
        if callable(res_fn):
            with contextlib.suppress(Exception):
                prof = res_fn(raw, strict=True)
                if str(getattr(prof, "name", "") or "").lower() in _BUDGET_HELPER_CANONICAL_ROLES:
                    return True
            return False
    return raw in _BUDGET_HELPER_CANONICAL_ROLES


def budget_wrapup_directive(snapshot: Any = None) -> str:
    sn = snapshot if isinstance(snapshot, Mapping) else {}
    limits = sn.get("limits") if isinstance(sn.get("limits"), Mapping) else {}
    reserve = limits.get("cost_reserve_usd") if isinstance(limits, Mapping) else None
    tail = f" (reserve ${float(reserve):.2f})." if isinstance(reserve, (int, float)) and reserve > 0 else "."
    return (
        "[budget] Scope spend reached 85% of its ceiling. The final 15% close reserve is locked "
        "for @verifier/@judge and @synthesizer; builders must stop expanding scope and start "
        "graceful synthesis/verification wrap-up now" + tail
    )


def decide_budget_for_role(snapshot: Any, role_profile: Any = "") -> dict[str, Any]:
    """Role-aware decision: builders stop at 85%, reserve roles may spend the final 15%."""
    sn = snapshot if isinstance(snapshot, Mapping) else evaluate_scope_budget()
    phase = str(sn.get("phase") or "unlimited")
    reserve = is_reserve_role(role_profile)
    helper = is_helper_role(role_profile)
    if phase == "unlimited":
        return {"allowed": True, "phase": phase, "reserve_role": reserve, "helper": helper,
                "downshift": False, "wrapup": False, "reason": "unlimited", "message": "", "snapshot": dict(sn)}
    if phase == "exhausted":
        return {"allowed": False, "phase": phase, "reserve_role": reserve, "helper": helper,
                "downshift": True, "wrapup": True, "reason": "budget_exhausted",
                "message": "[budget] Scope budget cap reached (100%). Report what landed; no further spend is allowed.",
                "snapshot": dict(sn)}
    if phase == "wrapup":
        if reserve:
            return {"allowed": True, "phase": phase, "reserve_role": True, "helper": helper,
                    "downshift": False, "wrapup": True, "reason": "reserve_role_allowed",
                    "message": "[budget] 85% reached: the final 15% close reserve is available to "
                               "@verifier/@judge and @synthesizer; finish verification and synthesis.",
                    "snapshot": dict(sn)}
        return {"allowed": False, "phase": phase, "reserve_role": False, "helper": helper,
                "downshift": True, "wrapup": True, "reason": "reserve_locked",
                "message": budget_wrapup_directive(sn), "snapshot": dict(sn)}
    if phase == "downshift":
        return {"allowed": True, "phase": phase, "reserve_role": reserve, "helper": helper,
                "downshift": True, "wrapup": False, "reason": "downshift_75",
                "message": "[budget] 75% of the scope ceiling reached: helpers downshift to the fast route "
                           "and reasoning effort is clamped; wrap-up starts at 85%.",
                "snapshot": dict(sn)}
    return {"allowed": True, "phase": phase, "reserve_role": reserve, "helper": helper,
            "downshift": False, "wrapup": False, "reason": "ok", "message": "", "snapshot": dict(sn)}


def step_down_effort(
    effort: Any, *, steps: int = 1, model: str = "", provider: str = "", base_url: str = ""
) -> str:
    """Clamp reasoning effort down *steps* on the ladder via public ``agent.reasoning_effort``."""
    req = str(effort or "").strip().lower()
    if not req or int(steps or 0) <= 0:
        return req
    if req not in _BUDGET_EFFORT_LADDER:
        return req
    mod = _host_module("agent.reasoning_effort")
    supported: tuple[str, ...] = ()
    offered = getattr(mod, "offered_effort_levels", None) if mod is not None else None
    if callable(offered):
        with contextlib.suppress(Exception):
            supported = tuple(
                str(x).strip().lower() for x in (offered(provider or None, model or None, base_url or None) or ())
            )
    ladder = _BUDGET_EFFORT_LADDER
    floor_idx = ladder.index(_BUDGET_MIN_EFFORT_FLOOR)
    cur_idx = ladder.index(req)
    target_idx = max(0, cur_idx - int(steps))
    if cur_idx >= floor_idx:
        target_idx = max(target_idx, floor_idx)
    target = ladder[target_idx]
    clamp = getattr(mod, "clamp_effort", None) if mod is not None else None
    if callable(clamp) and supported:
        with contextlib.suppress(Exception):
            clamped = clamp(target, supported)
            if clamped:
                target = str(clamped).strip().lower()
    return target


def _normalize_input_tokens(
    in_tok: int,
    cr_tok: int,
    *,
    model: str = "",
    provider: str = "",
    api_mode: str = "",
) -> int:
    """Return uncached input tokens, subtracting ``cache_read_tokens`` for non-Anthropic payloads."""
    i_tok = max(0, int(in_tok or 0))
    c_tok = max(0, int(cr_tok or 0))
    prov_low = str(provider or "").strip().lower()
    mode_low = str(api_mode or "").strip().lower()
    model_low = str(model or "").strip().lower()
    is_anthropic = "anthropic" in prov_low or "anthropic" in mode_low or "claude" in model_low
    if is_anthropic:
        return i_tok
    return max(0, (i_tok - c_tok) if i_tok >= c_tok else i_tok)


def price_usage_via_host(
    usage_dict: Mapping[str, Any],
    *,
    model: str = "",
    response_model: str = "",
    provider: str = "",
    base_url: str = "",
    api_mode: str = "",
) -> dict[str, Any]:
    """Price one request through public ``agent.usage_pricing.CostResult`` / ``aux_accounting``."""
    eff_model = str(response_model or model or "").strip()
    if not eff_model or not isinstance(usage_dict, Mapping):
        return {"ok": False, "cost_usd": None, "reason": "no_model_or_usage"}
    pricing = _host_module("agent.usage_pricing")
    if pricing is None:
        return {"ok": False, "cost_usd": None, "reason": "usage_pricing_unavailable"}
    try:
        canonical_cls = getattr(pricing, "CanonicalUsage", None)
        estimate = getattr(pricing, "estimate_usage_cost", None)
        normalize = getattr(pricing, "normalize_usage", None)
        if not callable(estimate) or canonical_cls is None:
            return {"ok": False, "cost_usd": None, "reason": "usage_pricing_incomplete"}
        in_tok = _coerce_nonneg_int(usage_dict.get("input_tokens"), 0)
        out_tok = _coerce_nonneg_int(usage_dict.get("output_tokens"), 0)
        cr_tok = _coerce_nonneg_int(usage_dict.get("cache_read_tokens"), 0)
        cw_tok = _coerce_nonneg_int(usage_dict.get("cache_write_tokens"), 0)
        rs_tok = _coerce_nonneg_int(usage_dict.get("reasoning_tokens"), 0)
        if in_tok or out_tok or cr_tok or cw_tok or rs_tok:
            cu = canonical_cls(
                input_tokens=in_tok,
                output_tokens=out_tok,
                cache_read_tokens=cr_tok,
                cache_write_tokens=cw_tok,
                reasoning_tokens=rs_tok,
                request_count=max(1, _coerce_nonneg_int(usage_dict.get("request_count"), 1)),
            )
        elif callable(normalize):
            cu = normalize(dict(usage_dict), provider=provider or None, api_mode=api_mode or None)
        else:
            return {"ok": False, "cost_usd": None, "reason": "no_usage"}
        api_key: Any = None
        aux = _host_module("agent.aux_accounting")
        main_key_fn = getattr(aux, "main_endpoint_pricing_key", None) if aux is not None else None
        if callable(main_key_fn) and base_url:
            with contextlib.suppress(Exception):
                api_key = main_key_fn(base_url or None)
        try:
            result = estimate(
                eff_model, cu, provider=provider or None, base_url=base_url or None, api_key=api_key
            )
        except TypeError:
            result = estimate(eff_model, cu, provider=provider or None, base_url=base_url or None)
        amount = getattr(result, "amount_usd", None)
        return {
            "ok": True,
            "cost_usd": (float(amount) if amount is not None else None),
            "status": str(getattr(result, "status", "") or ""),
            "source": str(getattr(result, "source", "") or ""),
            "label": str(getattr(result, "label", "") or ""),
            "pricing_key": bool(api_key),
            "usage_priced": {
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "cache_read_tokens": cr_tok,
                "cache_write_tokens": cw_tok,
                "reasoning_tokens": rs_tok,
            },
        }
    except Exception as exc:
        return {"ok": False, "cost_usd": None, "reason": f"{type(exc).__name__}: {exc}"[:120]}


def compute_cost_breakdown(
    usage_dict: Mapping[str, Any],
    *,
    model: str = "",
    response_model: str = "",
    provider: str = "",
    base_url: str = "",
    api_mode: str = "",
) -> dict[str, Any]:
    """Wave 29.0: split provider-*reported* USD from deterministic API-equivalent USD.

    ``reported_cost_usd`` is only what the provider/usage payload itself carried; when a custom or
    subscription route omits it, ``estimated_api_equiv_usd`` is priced deterministically through
    Hermes's public ``agent.usage_pricing`` (input, cache write, cache read, output and reasoning
    tokens passed distinctly).  The two fields are never conflated; when pricing is unavailable
    both stay ``None`` and ``cost_basis`` says ``unavailable`` (safe fallback, never raises).
    """
    u = usage_dict if isinstance(usage_dict, Mapping) else {}
    reported: float | None = None
    reported_key = ""
    for key in ("reported_cost_usd", "estimated_cost_usd", "cost_usd", "cost"):
        raw = u.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            reported = max(0.0, float(raw))
            reported_key = key
            break
        except (TypeError, ValueError):
            continue
    priced = price_usage_via_host(
        u, model=model, response_model=response_model, provider=provider,
        base_url=base_url, api_mode=api_mode,
    )
    estimated: float | None = None
    est_raw = priced.get("cost_usd") if isinstance(priced, Mapping) and priced.get("ok") else None
    if est_raw is not None:
        with contextlib.suppress(TypeError, ValueError):
            estimated = max(0.0, float(est_raw))
    if reported is not None and reported > 0.0:
        basis = "reported"
        eff_cost_status = "priced"
    elif estimated is not None and estimated > 0.0:
        basis = "api_equiv_estimated"
        eff_cost_status = "estimated"
    elif reported is not None:
        basis = "reported"
        eff_cost_status = str(priced.get("status") or "") if isinstance(priced, Mapping) else ""
    else:
        basis = "unavailable"
        eff_cost_status = str(priced.get("status") or "") if isinstance(priced, Mapping) else ""
    usage_priced = priced.get("usage_priced") if isinstance(priced, Mapping) else None
    if not isinstance(usage_priced, Mapping):
        usage_priced = {
            "input_tokens": _coerce_nonneg_int(u.get("input_tokens"), 0),
            "output_tokens": _coerce_nonneg_int(u.get("output_tokens"), 0),
            "cache_read_tokens": _coerce_nonneg_int(u.get("cache_read_tokens"), 0),
            "cache_write_tokens": _coerce_nonneg_int(u.get("cache_write_tokens"), 0),
            "reasoning_tokens": _coerce_nonneg_int(u.get("reasoning_tokens"), 0),
        }
    return {
        "ok": bool(reported is not None or estimated is not None),
        "reported_cost_usd": round(reported, 6) if reported is not None else None,
        "reported_cost_key": reported_key,
        "estimated_api_equiv_usd": round(estimated, 6) if estimated is not None else None,
        "cost_basis": basis,
        "cost_source": str(priced.get("source") or "") if isinstance(priced, Mapping) else "",
        "cost_status": eff_cost_status,
        "cost_label": str(priced.get("label") or "") if isinstance(priced, Mapping) else "",
        "pricing_reason": (
            str(priced.get("reason") or "") if isinstance(priced, Mapping) and priced.get("reason") else ""
        ),
        "usage_priced": dict(usage_priced),
    }


# ── Wave 28.14 / Iteration 7: pre-flight cost projection (0 = disabled) ─────
DEFAULT_CONFIRM_ABOVE_USD = 0.0
AUTO_ROUTE_FAST_LOCAL_LABEL = "[Auto-Route Shards to Fast/Local Route]"
_PREFLIGHT_PROMPT_CACHE_CAP = 256
_PREFLIGHT_PROMPT_LOCK = threading.Lock()
_PREFLIGHT_PROMPT_CACHE: "OrderedDict[str, dict[str, Any]]" = OrderedDict()


def resolve_confirm_above_usd(runtime_cfg: Any = None, ctx: Any = None) -> float:
    """Resolve ``confirm_above_usd`` (default ``0.0`` = disabled)."""
    raw: Any = None
    if isinstance(runtime_cfg, Mapping) and runtime_cfg.get("confirm_above_usd") is not None:
        raw = runtime_cfg.get("confirm_above_usd")
    if raw is None and ctx is not None:
        fn = getattr(ctx, "get_config", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                raw = fn("confirm_above_usd", None)
    if raw is None:
        env_raw = os.environ.get("HERMES_SWARM_CONFIRM_ABOVE_USD")
        if env_raw is not None and str(env_raw).strip() != "":
            raw = env_raw
    if raw is None and not isinstance(runtime_cfg, Mapping):
        snap = _runtime_config_snapshot()
        if isinstance(snap, Mapping) and snap.get("confirm_above_usd") is not None:
            raw = snap.get("confirm_above_usd")
    if raw is None:
        return DEFAULT_CONFIRM_ABOVE_USD
    if isinstance(raw, bool):
        return DEFAULT_CONFIRM_ABOVE_USD if raw else 0.0
    text = str(raw).strip().lower()
    if text in ("off", "false", "no", "disable", "disabled"):
        return 0.0
    if text == "":
        return DEFAULT_CONFIRM_ABOVE_USD
    try:
        val = float(text)
    except (TypeError, ValueError):
        return DEFAULT_CONFIRM_ABOVE_USD
    if val != val or val in (float("inf"), float("-inf")):
        return DEFAULT_CONFIRM_ABOVE_USD
    return max(0.0, val)


def estimate_preflight_spend(
    *,
    shards: Any = 1,
    calls_per_shard: Any = 1,
    steps_per_shard: Any = 1,
    usage_per_call: Mapping[str, Any] | None = None,
    input_tokens: Any = 0,
    output_tokens: Any = 0,
    cache_read_tokens: Any = 0,
    cache_write_tokens: Any = 0,
    reasoning_tokens: Any = 0,
    model: str = "",
    response_model: str = "",
    provider: str = "",
    base_url: str = "",
    api_mode: str = "",
    runtime_cfg: Any = None,
    ctx: Any = None,
) -> dict[str, Any]:
    """Project pre-flight spend for a high-fanout workflow via ``agent.usage_pricing``.

    Token counts are per shard-call and multiplied by ``shards * calls_per_shard``; the
    pricing comes from the host's public ``agent.usage_pricing`` module (never hardcoded).
    """
    n_shards = max(1, _coerce_nonneg_int(shards, 1))
    cps = _coerce_nonneg_int(calls_per_shard, 0) or _coerce_nonneg_int(steps_per_shard, 1) or 1
    calls = max(1, n_shards * cps)
    per = dict(usage_per_call) if isinstance(usage_per_call, Mapping) else {}
    def _tok(key: str, fallback: Any) -> int:
        raw = per.get(key) if key in per and per.get(key) is not None else fallback
        return _coerce_nonneg_int(raw, 0)
    inp = _tok("input_tokens", input_tokens)
    out = _tok("output_tokens", output_tokens)
    cr = _tok("cache_read_tokens", cache_read_tokens)
    cw = _tok("cache_write_tokens", cache_write_tokens)
    rs = _tok("reasoning_tokens", reasoning_tokens)
    total_usage = {
        "input_tokens": inp * calls,
        "output_tokens": out * calls,
        "cache_read_tokens": cr * calls,
        "cache_write_tokens": cw * calls,
        "reasoning_tokens": rs * calls,
        "request_count": calls,
    }
    priced = price_usage_via_host(
        total_usage, model=model, response_model=response_model, provider=provider,
        base_url=base_url, api_mode=api_mode,
    )
    cost_usd: float | None = None
    if isinstance(priced, Mapping) and priced.get("ok") and priced.get("cost_usd") is not None:
        with contextlib.suppress(TypeError, ValueError):
            cost_usd = max(0.0, float(priced["cost_usd"]))
    threshold = resolve_confirm_above_usd(runtime_cfg, ctx)
    enabled = threshold > 0.0
    requires = bool(enabled and cost_usd is not None and cost_usd > threshold)
    if cost_usd is None:
        reason = str(priced.get("reason") or "usage_pricing_unavailable") if isinstance(priced, Mapping) else "usage_pricing_unavailable"
    elif not enabled:
        reason = "confirm_disabled"
    elif requires:
        reason = "above_confirm_above_usd"
    else:
        reason = "below_confirm_above_usd"
    return {
        "ok": bool(cost_usd is not None),
        "estimated_usd": round(cost_usd, 6) if cost_usd is not None else None,
        "per_shard_usd": round(cost_usd / n_shards, 6) if cost_usd is not None else None,
        "calls": calls,
        "shards": n_shards,
        "calls_per_shard": cps,
        "usage": total_usage,
        "price": dict(priced) if isinstance(priced, Mapping) else {},
        "confirm_above_usd": threshold,
        "confirm_enabled": enabled,
        "requires_confirmation": requires,
        "reason": reason,
    }


def _preflight_card_payload(
    *, question: str, choices: list[dict[str, Any]], estimated_usd: float,
    confirm_above_usd: float, shards: int, calls: int, workflow_id: str = "",
) -> dict[str, Any]:
    return {
        "type": "budget.preflight_confirm",
        "workflow_id": str(workflow_id or ""),
        "title": "High-fanout spend confirmation",
        "question": question,
        "estimated_usd": round(float(estimated_usd), 6),
        "confirm_above_usd": round(float(confirm_above_usd), 6),
        "shards": int(shards),
        "calls": int(calls),
        "options": choices,
        "auto_route_label": AUTO_ROUTE_FAST_LOCAL_LABEL,
    }


def _emit_preflight_card(card: Mapping[str, Any]) -> bool:
    hub = getattr(_event_hub, "EVENT_HUB", None)
    pub = getattr(hub, "publish", None) if hub is not None else None
    if not callable(pub):
        return False
    try:
        pub(
            "budget.preflight_confirm",
            root_swarm_id=str(card.get("root_swarm_id") or ""),
            scope_id=str(card.get("scope_id") or ""),
            session_id=str(card.get("session_id") or ""),
            payload=dict(card),
        )
        return True
    except Exception:
        return False


def _preflight_action(selected: Any) -> str:
    if isinstance(selected, Mapping):
        vals = [selected.get("value"), selected.get("label"), selected.get("id"), selected.get("choice")]
    elif isinstance(selected, (list, tuple)):
        vals = list(selected)
    else:
        vals = [selected]
    blob = " ".join(str(v or "") for v in vals).strip().lower()
    if not blob:
        return ""
    if any(k in blob for k in ("auto-route", "auto_route", "fast/local", "fast_local", "fast route", "local route", "fast or local")):
        return "auto_route_fast_local"
    if any(k in blob for k in ("proceed", "continue", "confirm", "yes", "run", "full fanout", "approve")):
        return "proceed"
    if any(k in blob for k in ("cancel", "abort", "stop", "no", "decline")):
        return "cancel"
    return ""


def preflight_spend_shield(
    *,
    estimated_usd: Any = None,
    shards: Any = 1,
    calls_per_shard: Any = 1,
    steps_per_shard: Any = 1,
    usage_per_call: Mapping[str, Any] | None = None,
    input_tokens: Any = 0,
    output_tokens: Any = 0,
    cache_read_tokens: Any = 0,
    cache_write_tokens: Any = 0,
    reasoning_tokens: Any = 0,
    model: str = "",
    response_model: str = "",
    provider: str = "",
    base_url: str = "",
    api_mode: str = "",
    runtime_cfg: Any = None,
    ctx: Any = None,
    workflow_id: str = "",
    prompt_once_key: str = "",
    decision: Any = None,
    human_choice: Any = None,
) -> dict[str, Any]:
    """Pre-flight spend shield: estimate, compare to ``confirm_above_usd``, prompt once.

    Above the threshold, prompts once via ``ctx.ask_choice`` (or emits a Cockpit card with
    ``[Auto-Route Shards to Fast/Local Route]`` and returns ``pending_confirmation=True`` when
    no interactive host is available). ``decision``/``human_choice`` apply a supplied answer
    without prompting; ``prompt_once_key``/``workflow_id`` dedupes repeated prompts.
    """
    projection = estimate_preflight_spend(
        shards=shards, calls_per_shard=calls_per_shard, steps_per_shard=steps_per_shard,
        usage_per_call=usage_per_call, input_tokens=input_tokens, output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens, cache_write_tokens=cache_write_tokens,
        reasoning_tokens=reasoning_tokens, model=model, response_model=response_model,
        provider=provider, base_url=base_url, api_mode=api_mode,
        runtime_cfg=runtime_cfg, ctx=ctx,
    )
    threshold_raw = projection.get("confirm_above_usd")
    threshold = float(threshold_raw) if threshold_raw is not None else resolve_confirm_above_usd(runtime_cfg, ctx)
    est: float | None = None
    if estimated_usd is not None and not isinstance(estimated_usd, bool):
        with contextlib.suppress(TypeError, ValueError):
            est = max(0.0, float(estimated_usd))
    if est is None:
        est = projection.get("estimated_usd")
    base: dict[str, Any] = {
        "ok": bool(est is not None),
        "estimated_usd": round(est, 6) if est is not None else None,
        "confirm_above_usd": threshold,
        "projection": projection,
    }
    if est is None:
        base.update({"allowed": True, "confirmed": False, "requires_confirmation": False, "pending_confirmation": False,
                     "action": "allow", "use_fast_route": False, "route": "default",
                     "reason": projection.get("reason") or "usage_pricing_unavailable"})
        return base
    if threshold <= 0.0:
        base.update({"allowed": True, "confirmed": False, "requires_confirmation": False, "pending_confirmation": False,
                     "action": "allow", "use_fast_route": False, "route": "default", "reason": "confirm_disabled"})
        return base
    if est <= threshold:
        base.update({"allowed": True, "confirmed": False, "requires_confirmation": False, "pending_confirmation": False,
                     "action": "allow", "use_fast_route": False, "route": "default", "reason": "below_confirm_above_usd"})
        return base
    cache_key = str(prompt_once_key or workflow_id or "").strip()
    if cache_key:
        with _PREFLIGHT_PROMPT_LOCK:
            cached = _PREFLIGHT_PROMPT_CACHE.get(cache_key)
            if cached is not None:
                out = dict(cached)
                out["cached_prompt"] = True
                out["promotion_route"] = cached.get("route", "default")
                return out
    question = (
        f"Estimated pre-flight spend ${est:.2f} for {projection.get('shards', 1)} shard(s) / "
        f"{projection.get('calls', 1)} call(s) is above confirm_above_usd ${threshold:.2f}. Proceed?"
    )
    choices = [
        {
            "value": "proceed",
            "label": "Proceed with full fanout",
            "description": f"Estimated ${est:.2f} with the current route.",
        },
        {
            "value": "auto_route_fast_local",
            "label": AUTO_ROUTE_FAST_LOCAL_LABEL,
            "description": "Route shards to the fast/local route to cap spend before running.",
        },
        {
            "value": "cancel",
            "label": "Cancel",
            "description": "Stop before spending.",
        },
    ]
    card = _preflight_card_payload(
        question=question, choices=choices, estimated_usd=est, confirm_above_usd=threshold,
        shards=int(projection.get("shards") or 1), calls=int(projection.get("calls") or 1),
        workflow_id=str(workflow_id or ""),
    )
    card_emitted = _emit_preflight_card(card)
    selected: Any = decision if decision is not None else human_choice
    prompt_used = False
    if selected is None:
        ask = getattr(ctx, "ask_choice", None) if ctx is not None else None
        if callable(ask):
            prompt_used = True
            try:
                selected = ask(question, choices)
            except Exception:
                selected = None
        else:
            base.update({
                "allowed": False, "confirmed": False, "requires_confirmation": True,
                "pending_confirmation": True, "action": "pending", "use_fast_route": False,
                "route": "default", "reason": "confirmation_required", "prompt_used": False,
                "card": card, "card_emitted": card_emitted, "question": question, "options": choices,
            })
            if cache_key:
                with _PREFLIGHT_PROMPT_LOCK:
                    _PREFLIGHT_PROMPT_CACHE[cache_key] = dict(base)
                    _PREFLIGHT_PROMPT_CACHE.move_to_end(cache_key)
                    while len(_PREFLIGHT_PROMPT_CACHE) > _PREFLIGHT_PROMPT_CACHE_CAP:
                        _PREFLIGHT_PROMPT_CACHE.popitem(last=False)
            return base
    action = _preflight_action(selected)
    if action == "auto_route_fast_local":
        allowed, confirmed = True, True
        reason, route, fast = "auto_routed_fast_local", "fast_local", True
    elif action == "proceed":
        allowed, confirmed = True, True
        reason, route, fast = "confirmed_by_human", "default", False
    elif action == "cancel" or selected is not None:
        allowed, confirmed = False, False
        reason, route, fast = "user_cancelled", "default", False
    else:
        allowed, confirmed = False, False
        reason, route, fast = "confirmation_declined", "default", False
    base.update({
        "allowed": allowed,
        "confirmed": confirmed,
        "requires_confirmation": True,
        "pending_confirmation": False,
        "action": action or "cancel",
        "use_fast_route": fast,
        "route": route,
        "reason": reason,
        "prompt_used": prompt_used,
        "card": card,
        "card_emitted": card_emitted,
        "question": question,
        "options": choices,
        "requires_human_confirm": True,
    })
    if cache_key:
        with _PREFLIGHT_PROMPT_LOCK:
            _PREFLIGHT_PROMPT_CACHE[cache_key] = dict(base)
            _PREFLIGHT_PROMPT_CACHE.move_to_end(cache_key)
            while len(_PREFLIGHT_PROMPT_CACHE) > _PREFLIGHT_PROMPT_CACHE_CAP:
                _PREFLIGHT_PROMPT_CACHE.popitem(last=False)
    return base


# Backwards-friendly aliases for callers/hosts discovering the Wave 28.14 APIs.
project_preflight_spend = estimate_preflight_spend
preflight_cost_shield = preflight_spend_shield


def reset_preflight_state_for_tests() -> None:
    """Clear the pre-flight prompt-once cache (tests only)."""
    with _PREFLIGHT_PROMPT_LOCK:
        _PREFLIGHT_PROMPT_CACHE.clear()


def note_scope_budget_snapshot(scope_id: str, snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Cache the latest evaluated budget snapshot in RAM for route/effort downshift lookups."""
    sid = str(scope_id or "").strip()
    if not sid or not isinstance(snapshot, Mapping):
        return {}
    rec = dict(snapshot)
    with _BUDGET_RAM_LOCK:
        if sid not in _BUDGET_RAM and len(_BUDGET_RAM) >= 512:
            # LEAK-09: FIFO-evict oldest 128 entries instead of stampede .clear().
            evicted = list(_BUDGET_RAM)[:128]
            for old_sid in evicted:
                _BUDGET_RAM.pop(old_sid, None)
                _BUDGET_PHASE_RECORDED.pop(old_sid, None)
                _BUDGET_WRAPUP_NOTIFIED.discard(old_sid)
        if len(_BUDGET_WRAPUP_NOTIFIED) > 1024:
            for _old_wn in list(_BUDGET_WRAPUP_NOTIFIED)[:256]:
                _BUDGET_WRAPUP_NOTIFIED.discard(_old_wn)
        _BUDGET_RAM[sid] = rec
    return rec


def budget_snapshot_for_scope(scope_id: str) -> dict[str, Any] | None:
    sid = str(scope_id or "").strip()
    if not sid:
        return None
    with _BUDGET_RAM_LOCK:
        rec = _BUDGET_RAM.get(sid)
        return dict(rec) if rec is not None else None


def active_budget_scope() -> str:
    """The most recently observed scope id (fallback when a caller has no scope context)."""
    return _ACTIVE_BUDGET_SCOPE


def set_active_budget_scope(scope_id: str) -> str:
    global _ACTIVE_BUDGET_SCOPE
    sid = str(scope_id or "").strip()
    if sid:
        _ACTIVE_BUDGET_SCOPE = sid
    return _ACTIVE_BUDGET_SCOPE


def reset_budget_state_for_tests() -> None:
    """Clear the in-RAM budget snapshot/phase registry (tests only)."""
    global _ACTIVE_BUDGET_SCOPE
    with _BUDGET_RAM_LOCK:
        _BUDGET_RAM.clear()
        _BUDGET_PHASE_RECORDED.clear()
        _BUDGET_WRAPUP_NOTIFIED.clear()
    _ACTIVE_BUDGET_SCOPE = ""


def scope_budget_snapshot(
    conn: Any,
    scope_id: str,
    *,
    pending_cost: float = 0.0,
    pending_tokens: int = 0,
    runtime_cfg: Any = None,
    ctx: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Read ``scopes.budget_json`` (+ pending RAM deltas) and evaluate the reserve bands."""
    sid = str(scope_id or "").strip()
    usage: dict[str, Any] = {}
    limits: dict[str, Any] = {}
    if conn is not None and sid:
        try:
            row = conn.execute("SELECT budget_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
            raw = None
            if row is not None:
                raw = row["budget_json"] if hasattr(row, "keys") else row[0]
            bud = json.loads(raw) if isinstance(raw, str) and raw.strip() else (dict(raw) if isinstance(raw, Mapping) else {})
            if isinstance(bud, Mapping):
                if isinstance(bud.get("usage"), Mapping):
                    usage = dict(bud["usage"])
                if isinstance(bud.get("limits"), Mapping):
                    limits = dict(bud["limits"])
        except Exception:
            usage, limits = {}, {}
    usage["cost_usd"] = _coerce_nonneg_float(usage.get("cost_usd"), 0.0) + max(0.0, float(pending_cost or 0.0))
    usage["uncached_tokens"] = _coerce_nonneg_int(usage.get("uncached_tokens"), 0) + max(0, int(pending_tokens or 0))
    sn = evaluate_scope_budget(usage, limits, runtime_cfg=runtime_cfg, ctx=ctx, now=now)
    note_scope_budget_snapshot(sid, sn)
    return sn


def _buffer_budget_snapshot(scope_id: str, *, ctx: Any = None) -> dict[str, Any] | None:
    sid = str(scope_id or "").strip()
    if not sid:
        return None
    buf: Any = None
    with contextlib.suppress(Exception):
        buf = _rs._SCOPE_USAGE_BUFFER.snapshot_for(sid)
    if not isinstance(buf, Mapping):
        return None
    base_usage = dict(buf.get("usage") or {}) if isinstance(buf.get("usage"), Mapping) else {}
    limits = dict(buf.get("limits") or {}) if isinstance(buf.get("limits"), Mapping) else {}
    usage = {
        "cost_usd": _coerce_nonneg_float(base_usage.get("cost_usd"), 0.0)
        + _coerce_nonneg_float(buf.get("cost_usd"), 0.0),
        "uncached_tokens": _coerce_nonneg_int(base_usage.get("uncached_tokens"), 0)
        + _coerce_nonneg_int(buf.get("uncached_tokens"), 0),
    }
    return evaluate_scope_budget(usage, limits, ctx=ctx)


def _notify_budget_wrapup(
    conn: Any, scope_id: str, root_id: str, snapshot: Mapping[str, Any], *, ctx: Any = None
) -> bool:
    sid = str(scope_id or "").strip()
    with _BUDGET_RAM_LOCK:
        if sid in _BUDGET_WRAPUP_NOTIFIED:
            return False
        if len(_BUDGET_WRAPUP_NOTIFIED) >= 1024:
            for _old_wn in list(_BUDGET_WRAPUP_NOTIFIED)[:256]:
                _BUDGET_WRAPUP_NOTIFIED.discard(_old_wn)
        _BUDGET_WRAPUP_NOTIFIED.add(sid)
    ld_fn = getattr(_rs, "_loop_driver", None)
    ld = ld_fn() if callable(ld_fn) else None
    fn = getattr(ld, "notify_owner_or_wake", None) if ld is not None else None
    if not callable(fn) or conn is None:
        return False
    owner = ""
    with contextlib.suppress(Exception):
        bus = _rs._bus_mod()
        scope_fn = getattr(bus, "scope_get", None) if bus is not None else None
        scope = scope_fn(conn, sid) if callable(scope_fn) else None
        owner = str((scope or {}).get("owner_session") or "")
    if not owner:
        return False
    try:
        fn(
            conn,
            str(root_id or sid),
            sid,
            owner,
            budget_wrapup_directive(snapshot),
            ctx=ctx if ctx is not None else _rs.get_plugin_ctx(),
            audience="coordinator",
        )
        return True
    except Exception:
        return False


_BUDGET_PHASE_CAP = 512


def _set_budget_phase_recorded_locked(sid: str, phase: str) -> None:
    if sid not in _BUDGET_PHASE_RECORDED and len(_BUDGET_PHASE_RECORDED) >= _BUDGET_PHASE_CAP:
        for _old_bp in list(_BUDGET_PHASE_RECORDED)[:128]:
            _BUDGET_PHASE_RECORDED.pop(_old_bp, None)
    _BUDGET_PHASE_RECORDED[sid] = phase


def record_scope_budget_phase(
    conn: Any,
    scope_id: str,
    snapshot: Mapping[str, Any],
    *,
    root_id: str = "",
    ctx: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Persist a 75%/85% phase transition once (watchdog state + wrap-up event/directive)."""
    sid = str(scope_id or "").strip()
    sn = dict(snapshot) if isinstance(snapshot, Mapping) else {}
    phase = str(sn.get("phase") or "unlimited")
    if not sid:
        return {"ok": False, "error": "scope_id required"}
    note_scope_budget_snapshot(sid, sn)
    with _BUDGET_RAM_LOCK:
        prev = str(_BUDGET_PHASE_RECORDED.get(sid) or "")
        _set_budget_phase_recorded_locked(sid, phase)
    if phase == prev:
        return {"ok": True, "changed": False, "phase": phase}
    record = {
        "phase": phase,
        "ratio": sn.get("ratio"),
        "percent": sn.get("percent"),
        "reserve_fraction": sn.get("reserve_fraction"),
        "reserve_active": sn.get("reserve_active"),
        "builder_cap_usd": sn.get("builder_cap_usd"),
        "verifier_cap_usd": sn.get("verifier_cap_usd"),
        "builder_cap_tokens": sn.get("builder_cap_tokens"),
        "verifier_cap_tokens": sn.get("verifier_cap_tokens"),
        "reserve_remaining_usd": sn.get("reserve_remaining_usd"),
        "downshift": bool(sn.get("downshift")),
        "wrapup": bool(sn.get("wrapup")),
        "directive": budget_wrapup_directive(sn) if phase in ("wrapup", "exhausted") else "",
        "ts": float(now) if now is not None else time.time(),
    }
    if conn is not None and phase in ("downshift", "wrapup"):
        bus = _rs._bus_mod()
        get_fn = getattr(bus, "scope_watchdog_state_get", None) if bus is not None else None
        set_fn = getattr(bus, "scope_watchdog_state_set", None) if bus is not None else None
        if callable(get_fn) and callable(set_fn):
            with contextlib.suppress(Exception):
                st = dict(get_fn(conn, sid) or {})
                st["budget_reserve"] = record
                set_fn(conn, sid, st)
        if phase == "wrapup":
            ev_fn = getattr(bus, "event_append", None) if bus is not None else None
            if callable(ev_fn):
                with contextlib.suppress(Exception):
                    ev_fn(
                        conn,
                        sid,
                        "scope.budget_wrapup",
                        actor="budget",
                        payload={
                            k: record[k]
                            for k in ("phase", "percent", "builder_cap_usd", "verifier_cap_usd", "directive")
                        },
                        ts=record["ts"],
                    )
            _notify_budget_wrapup(conn, sid, root_id, sn, ctx=ctx)
    return {"ok": True, "changed": True, "phase": phase, "record": record}


def downshift_for_budget(
    scope_id: str,
    role_profile: Any = "",
    *,
    conn: Any = None,
    now: float | None = None,
    ctx: Any = None,
) -> dict[str, Any]:
    """Route/effort adjustment for a seat under the scope's current budget phase."""
    sid = str(scope_id or "").strip() or active_budget_scope()
    sn = budget_snapshot_for_scope(sid) if sid else None
    if sn is None and sid and conn is not None:
        sn = scope_budget_snapshot(conn, sid, ctx=ctx, now=now)
    if sn is None:
        sn = evaluate_scope_budget()
    dec = decide_budget_for_role(sn, role_profile)
    phase = str(sn.get("phase") or "unlimited")
    reserve = bool(dec.get("reserve_role"))
    helper = bool(dec.get("helper"))
    use_fast = bool(dec.get("downshift") and not reserve and (helper or phase in ("wrapup", "exhausted")))
    steps = 0
    if dec.get("downshift") and not reserve:
        if phase == "downshift":
            steps = 1
        elif phase in ("wrapup", "exhausted"):
            steps = 1 if helper else 2
    return {
        "ok": True,
        "scope_id": sid,
        "phase": phase,
        "ratio": sn.get("ratio"),
        "percent": sn.get("percent"),
        "allowed": bool(dec.get("allowed")),
        "reserve_role": reserve,
        "helper": helper,
        "downshift": bool(dec.get("downshift")),
        "use_fast_route": use_fast,
        "effort_steps_down": steps,
        "wrapup": bool(dec.get("wrapup")),
        "reason": str(dec.get("reason") or ""),
        "message": str(dec.get("message") or ""),
        "reserve_fraction": sn.get("reserve_fraction"),
        "builder_cap_usd": sn.get("builder_cap_usd"),
        "verifier_cap_usd": sn.get("verifier_cap_usd"),
        "builder_cap_tokens": sn.get("builder_cap_tokens"),
        "verifier_cap_tokens": sn.get("verifier_cap_tokens"),
    }


def _note_pre_api_budget(scope_id: str, session_id: str, *, canon_sid: str = "") -> dict[str, Any]:
    sid = str(scope_id or "").strip()
    if not sid:
        return {}
    set_active_budget_scope(sid)
    sn = _buffer_budget_snapshot(sid, ctx=_rs.get_plugin_ctx())
    if sn is None:
        return {}
    note_scope_budget_snapshot(sid, sn)
    if not sn.get("downshift"):
        return sn
    role = ""
    with contextlib.suppress(Exception):
        role = str(_rs._get_session_role_profile(canon_sid or session_id) or "")
    dec = decide_budget_for_role(sn, role)
    if not dec.get("allowed"):
        logger.warning("hermes-swarm scope %s budget gate (%s): %s", sid, dec.get("reason"), dec.get("message"))
    return sn


def _note_post_api_budget(
    session_id: str, canon_sid: str, root_id: str, scope_id: str, cost_delta: float, uncached_tok: int
) -> dict[str, Any]:
    sid = str(scope_id or "").strip()
    if not sid:
        return {}
    set_active_budget_scope(sid)
    sn = _buffer_budget_snapshot(sid, ctx=_rs.get_plugin_ctx())
    if sn is None:
        return {}
    note_scope_budget_snapshot(sid, sn)
    phase = str(sn.get("phase") or "unlimited")
    with _BUDGET_RAM_LOCK:
        prev = str(_BUDGET_PHASE_RECORDED.get(sid) or "")
        if phase not in ("downshift", "wrapup"):
            if sid not in _BUDGET_PHASE_RECORDED:
                _set_budget_phase_recorded_locked(sid, phase)
            return sn
    if prev == phase:
        return sn
    conn = None
    must_close = False
    try:
        conn, must_close = _borrow_api_conn(session_id)
    except Exception:
        conn = None
    try:
        if conn is not None:
            record_scope_budget_phase(conn, sid, sn, root_id=root_id, ctx=_rs.get_plugin_ctx())
        else:
            with _BUDGET_RAM_LOCK:
                _set_budget_phase_recorded_locked(sid, phase)
    except Exception as exc:
        logger.debug("hermes-swarm budget phase persist skipped (%s): %s", sid, exc)
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                _release_api_conn(conn, must_close)
    return sn


def _handle_quota_429(
    session_id: str,
    root_id: str,
    scope_id: str,
    canon_sid: str,
    *,
    provider: str = "",
    model: str = "",
    retry_after_s: float = 0.0,
    reason: str = "",
) -> dict[str, Any]:
    """Wave 28.2A 429 path: downshift route, rotate credential, or park paused_quota_timer."""
    bridge = _plugin_module("_runner.hermes_bridge")
    if bridge is None:
        return {"ok": False, "error": "hermes_bridge_unavailable"}
    ctx = _rs.get_plugin_ctx()
    decision = bridge.quota_429_decision(
        provider,
        model=model,
        ctx=ctx,
        scope_id=scope_id,
        retry_after_s=retry_after_s,
        now=None,
    )
    if not isinstance(decision, Mapping):
        return {"ok": False, "error": "no_decision"}
    action = str(decision.get("action") or "")
    out: dict[str, Any] = {"ok": True, **dict(decision), "reason_text": str(reason or "")[:120]}
    if action not in ("downshift", "park") or not scope_id or not session_id:
        return out
    conn = None
    must_close = False
    try:
        conn, must_close = _rs._open_unpooled(session_id)
    except Exception:
        conn = None
    try:
        if conn is None:
            return out
        if action == "downshift":
            bus = _rs._bus_mod()
            get_fn = getattr(bus, "scope_watchdog_state_get", None) if bus is not None else None
            set_fn = getattr(bus, "scope_watchdog_state_set", None) if bus is not None else None
            if callable(get_fn) and callable(set_fn):
                with contextlib.suppress(Exception):
                    st = dict(get_fn(conn, scope_id) or {})
                    st["quota_route_downshift"] = {
                        "provider": decision.get("provider"),
                        "route": decision.get("route"),
                        "new_provider": decision.get("new_provider"),
                        "new_model": decision.get("new_model"),
                        "reasoning_effort": decision.get("reasoning_effort"),
                        "used_percent": decision.get("used_percent"),
                        "ts": time.time(),
                    }
                    set_fn(conn, scope_id, st)
        elif action == "park":
            if callable(getattr(bridge, "park_for_quota_timer", None)):
                res = bridge.park_for_quota_timer(
                    conn,
                    str(root_id or scope_id),
                    scope_id,
                    decision,
                    lanes=[canon_sid] if canon_sid else [],
                    ctx=ctx,
                )
                out["parked"] = res
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:160]
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                _rs._close_conn(conn, force_close=must_close)
    return out


def _check_budget_and_record_span(
    sid: str,
    coords: tuple[str, str] | None,
    *,
    hook_point: str,
    elapsed_s: float | None = None,
    had_err: bool = False,
    cost_usd: float = 0.0,
    cost_status: str = "",
    uncached_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    reasoning_tokens: int = 0,
    total_tokens: int = 0,
    files_changed: int = 0,
    files_changed_paths: list[str] | tuple[str, ...] | None = None,
    write_calls: int = 0,
    loc_churn: int = 0,
    command_nonzero: int = 0,
    policy_blocks: int = 0,
    tool_failures: int = 0,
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
        d_cnz = max(0, int(command_nonzero or 0))
        d_pblk = max(0, int(policy_blocks or 0))
        d_tfail = max(0, int(tool_failures or 0))
        err_total = (d_cnz + d_pblk + d_tfail) if (d_cnz or d_pblk or d_tfail) else (1 if had_err else 0)
        has_post_delta = (
            elapsed_s is not None
            or err_total > 0
            or float(cost_usd or 0.0) > 0.0
            or int(uncached_tokens or 0) > 0
            or int(cache_read_tokens or 0) > 0
            or int(cache_write_tokens or 0) > 0
            or int(reasoning_tokens or 0) > 0
            or int(total_tokens or 0) > 0
            or int(files_changed or 0) > 0
            or bool(files_changed_paths)
            or int(write_calls or 0) > 0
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
                    "error": bool(err_total > 0),
                },
            }
        # elapsed_s is a per-worker/per-call duration -> compute_seconds (never summed into wall_seconds).
        return _rs._SCOPE_USAGE_BUFFER.record_delta(
            sid,
            scope_id,
            cost_usd=max(0.0, float(cost_usd or 0.0)),
            cost_status=str(cost_status or ""),
            uncached_tokens=max(0, int(uncached_tokens or 0)),
            cache_read_tokens=max(0, int(cache_read_tokens or 0)),
            cache_write_tokens=max(0, int(cache_write_tokens or 0)),
            reasoning_tokens=max(0, int(reasoning_tokens or 0)),
            total_tokens=max(0, int(total_tokens or 0)),
            wall_seconds=0.0,
            compute_seconds=max(0.0, float(elapsed_s or 0.0)),
            files_changed=max(0, int(files_changed or 0)),
            files_changed_paths=files_changed_paths,
            write_calls=max(0, int(write_calls or 0)),
            loc_churn=max(0, int(loc_churn or 0)),
            tool_errors=err_total,
            command_nonzero=d_cnz,
            policy_blocks=d_pblk,
            tool_failures=d_tfail,
            span_event=span_ev,
            force=bool(force_flush),
        )
    except Exception as exc:
        logger.debug("hermes-swarm budget/span fail-open (%s): %s", hook_point, exc)
    return None


def _on_pre_api_request(*, session_id: str = "", model: str = "", provider: str = "", base_url: str = "", api_mode: str = "", **kwargs: Any) -> None:
    try:
        # Wave 29.5: cache the host's observed route so the launch spend shield prices against
        # the user's actual model/provider instead of guessing or hardcoding one.
        if model or provider or kwargs.get("response_model"):
            from . import live_wiring as _live_wiring

            _live_wiring.note_observed_route(
                model=model,
                provider=provider,
                base_url=base_url,
                api_mode=api_mode,
                response_model=kwargs.get("response_model", ""),
            )
    except Exception:
        pass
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
        # LCK-03 / HSW-03: never log frozen warnings or re-arm freeze cache on closed/cancelled/suspended scopes.
        _scope_inactive = False
        with contextlib.suppress(Exception):
            _c_api, _mc_api = _rs._open_hook_conn(canon, scope_id=coords[1])
            if _c_api is not None:
                try:
                    _sc_api = _rs._scope_get(_c_api, coords[1])
                    if _sc_api:
                        _st_api = str(_sc_api.get("state") or "open").strip().lower()
                        if (
                            _st_api in ("closed", "closing", "cancelled", "canceled", "retired", "suspended")
                            or _sc_api.get("closed_ts")
                            or _rs.is_scope_suspended(_sc_api)
                        ):
                            _scope_inactive = True
                finally:
                    _rs._close_conn(_c_api, force_close=_mc_api)
        if _scope_inactive:
            with contextlib.suppress(Exception):
                from . import db_conn as _dbc_api  # type: ignore[import-not-found]
                _dbc_api.clear_scope_budget_freeze_ram(coords[1])
            return
        freeze_msg = _check_budget_and_record_span(canon, coords, hook_point="llm_execution")
        if freeze_msg:
            logger.warning("hermes-swarm scope %s frozen on pre_api_request: %s", coords[1], freeze_msg)
            _rs._set_scope_budget_frozen(coords[1], freeze_msg)
        else:
            _rs._set_scope_budget_frozen(coords[1], "")
        _note_pre_api_budget(coords[1], sid, canon_sid=canon)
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
    with _api_hook_conn_scope(session_id):
        _on_post_api_request_inner(
            session_id=session_id,
            model=model,
            provider=provider,
            usage=usage,
            **kwargs,
        )


def _on_post_api_request_inner(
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
        if model or provider or kwargs.get("response_model"):
            try:
                from . import live_wiring as _live_wiring

                _live_wiring.note_observed_route(
                    model=model,
                    provider=provider,
                    base_url=kwargs.get("base_url", ""),
                    api_mode=kwargs.get("api_mode", ""),
                    response_model=kwargs.get("response_model", ""),
                )
            except Exception:
                pass
        u = usage if isinstance(usage, Mapping) else {}
        cost_breakdown = compute_cost_breakdown(
            u,
            model=str(model or ""),
            response_model=str(kwargs.get("response_model") or ""),
            provider=str(provider or ""),
            base_url=str(kwargs.get("base_url") or ""),
            api_mode=str(kwargs.get("api_mode") or ""),
        )
        # Single-pass pricing: derive cost_info directly from compute_cost_breakdown instead of
        # re-running _compute_api_request_cost_usd + price_usage_via_host (3x redundant pricing!).
        rep_delta = cost_breakdown.get("reported_cost_usd")
        est_delta = cost_breakdown.get("estimated_api_equiv_usd")
        rep_val: float | None = None
        est_val: float | None = None
        if rep_delta is not None:
            with contextlib.suppress(TypeError, ValueError):
                rep_val = max(0.0, float(rep_delta))
        if est_delta is not None:
            with contextlib.suppress(TypeError, ValueError):
                est_val = max(0.0, float(est_delta))
        cost_info: tuple[str, float] | None = None
        if rep_val is not None and rep_val > 0.0:
            cost_info = ("delta", rep_val)
        elif est_val is not None and est_val > 0.0:
            cost_info = ("delta", est_val)
        elif rep_val is not None:
            cost_info = ("delta", rep_val)
        elif est_val is not None:
            cost_info = ("delta", est_val)
        else:
            db_cost_fn = getattr(_rs, "_state_db_session_cost", None)
            if callable(db_cost_fn):
                db_total = db_cost_fn((sid_str, canon_sid))
                if db_total is not None:
                    with contextlib.suppress(TypeError, ValueError):
                        cost_info = ("total", max(0.0, float(db_total)))
        eff_sid = canon_sid or sid_str
        in_tok = max(0, int(u.get("input_tokens") or 0))
        out_tok = max(0, int(u.get("output_tokens") or 0))
        cr_tok = max(0, int(u.get("cache_read_tokens") or 0))
        cw_tok = max(0, int(u.get("cache_write_tokens") or 0))
        rs_tok = max(0, int(u.get("reasoning_tokens") or 0))
        base_in = _normalize_input_tokens(
            in_tok,
            cr_tok,
            model=str(model or ""),
            provider=str(provider or ""),
            api_mode=str(kwargs.get("api_mode") or ""),
        )
        if u.get("uncached_tokens") is not None:
            try:
                uncached_tok = max(0, int(u.get("uncached_tokens") or 0))
            except (TypeError, ValueError):
                uncached_tok = base_in + out_tok + cw_tok
        else:
            uncached_tok = base_in + out_tok + cw_tok

        cost_delta = 0.0
        with _rs.LIVE_TELEMETRY_LOCK:
            entry = _rs._telemetry_entry(root_id, scope_id, step_id, eff_sid, str(model or ""), str(provider or ""))
            prev_cost = float(entry.get("cost_usd") or 0.0)
            entry["input_tokens"] += base_in
            entry["output_tokens"] += out_tok
            entry["cache_read_tokens"] += cr_tok
            entry["cache_write_tokens"] += cw_tok
            entry["reasoning_tokens"] += rs_tok
            entry["api_calls"] += 1
            entry["calls"] = entry["api_calls"]
            entry["steps"] = max(
                int(entry.get("steps") or 0),
                int(entry.get("tool_calls") or 0),
                int(entry["api_calls"]),
            )
            entry["reported_cost_usd"] = round(float(entry.get("reported_cost_usd") or 0.0) + float(rep_delta or 0.0), 6)
            entry["estimated_api_equiv_usd"] = round(
                float(entry.get("estimated_api_equiv_usd") or 0.0) + float(est_delta or 0.0), 6
            )
            if rep_val is not None and rep_val > 0.0:
                entry["cost_basis"] = "reported"
            elif est_val is not None and est_val > 0.0:
                entry["cost_basis"] = "api_equiv_estimated"
            elif rep_val is not None:
                entry["cost_basis"] = "reported"
            elif est_val is not None:
                entry["cost_basis"] = "api_equiv_estimated"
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
        wall_s = (time.monotonic() - t0) if t0 is not None else 0.0
        if scope_id:
            _record_finops_request_usage(
                sid_str, eff_sid, scope_id, base_in, out_tok, cr_tok, cw_tok, rs_tok, wall_s, cost_breakdown
            )
        if t0 is not None or cost_delta > 0.0 or uncached_tok > 0 or cr_tok > 0 or cw_tok > 0 or rs_tok > 0:
            total_tok = max(0, base_in + cr_tok + out_tok + cw_tok)
            eff_cs = "priced" if (rep_val is not None and rep_val > 0.0) else (
                "estimated" if (est_val is not None and est_val > 0.0) else str(cost_breakdown.get("cost_status") or "")
            )
            _check_budget_and_record_span(
                eff_sid,
                (root_id, scope_id),
                hook_point="llm_execution",
                elapsed_s=wall_s,
                had_err=False,
                cost_usd=cost_delta,
                cost_status=eff_cs,
                uncached_tokens=uncached_tok,
                cache_read_tokens=cr_tok,
                cache_write_tokens=cw_tok,
                reasoning_tokens=rs_tok,
                total_tokens=total_tok,
                emit_span=(t0 is not None),
            )
            _note_post_api_budget(sid_str, canon_sid, root_id, scope_id, cost_delta, uncached_tok)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm post_api_request telemetry failed: %s", exc)


def _record_finops_request_usage(
    sid_str: str,
    eff_sid: str,
    scope_id: str,
    in_tok: int,
    out_tok: int,
    cr_tok: int,
    cw_tok: int,
    rs_tok: int,
    wall_s: float,
    breakdown: Mapping[str, Any],
) -> dict[str, Any]:
    """Wave 29.0: attribute one API response's tokens/time/cost to the scope's FinOps profiler."""
    finops = _plugin_module("_bus.finops_forensics")
    if finops is None or not scope_id:
        return {}
    conn = None
    must_close = False
    try:
        conn, must_close = _borrow_api_conn(sid_str)
    except Exception:
        conn = None
    if conn is None:
        return {}
    try:
        member = None
        with contextlib.suppress(Exception):
            member = _rs._roster_row(conn, scope_id, eff_sid)
        if member is None and eff_sid != sid_str:
            with contextlib.suppress(Exception):
                member = _rs._roster_row(conn, scope_id, sid_str)
        role = str((member or {}).get("role_name") or "")
        profile = str((member or {}).get("role_profile") or "")
        if not profile:
            with contextlib.suppress(Exception):
                profile = str(_rs._get_session_role_profile(eff_sid) or "")
        scope: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            scope = dict(_rs._scope_get(conn, scope_id) or {})
        owner = str(scope.get("owner_session") or "")
        is_orch = bool(
            finops.finops_is_orchestrator(role, profile)
            or (owner and owner in (sid_str, eff_sid))
        )
        bd = breakdown if isinstance(breakdown, Mapping) else {}
        return dict(
            finops.finops_queue_usage(
                scope_id,
                eff_sid,
                tokens_in=in_tok,
                tokens_out=out_tok,
                cache_read=cr_tok,
                cache_write=cw_tok,
                reasoning_tokens=rs_tok,
                wall_active_s=max(0.0, float(wall_s or 0.0)),
                reported_cost_usd=bd.get("reported_cost_usd"),
                estimated_api_equiv_usd=bd.get("estimated_api_equiv_usd"),
                role=role,
                role_profile=profile,
                is_orchestrator=is_orch,
            )
            or {}
        )
    except Exception as exc:
        logger.debug("hermes-swarm finops request attribution skipped: %s", exc)
        return {}
    finally:
        with contextlib.suppress(Exception):
            _release_api_conn(conn, must_close)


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
            try:
                ra = float(kwargs.get("retry_after_s") or kwargs.get("retry_after") or 0.0)
            except (TypeError, ValueError):
                ra = 0.0
            if callable(backoff_fn):
                try:
                    backoff_fn(_rs.get_plugin_ctx(), retry_after_s=ra)
                except Exception:
                    pass
            with contextlib.suppress(Exception):
                _handle_quota_429(
                    sid_str,
                    root_id,
                    scope_id,
                    canon_sid,
                    provider=str(provider or ""),
                    model=str(model or ""),
                    retry_after_s=ra,
                    reason=str(reason or err_msg or ""),
                )
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm api_request_error telemetry failed: %s", exc)

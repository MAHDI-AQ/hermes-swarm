"""Lifecycle hooks, system prompt section, DelegationProvider, and runtime gates for hermes-swarm."""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import event_hub as _event_hub
from . import intent_guard as _ig
from . import policies as _policies
from . import runtime_state as _rs

# ── Message / Notice / Opt-In Parsers ────────────────────────────────────────

_SWARM_HTML_NOTICE_RE = re.compile(r"^<!--\s*swarm\s+([^>]+?)\s*-->", re.IGNORECASE)
_SWARM_NOTICE_KV_RE = re.compile(r"^\[swarm-notice\s+([^\]]+)\]", re.IGNORECASE)
_SYSTEM_NOTE_SWARM_RE = re.compile(r"^\[System\s+note:\s*swarm\s+([^\]]+)\]", re.IGNORECASE)
_ESC_NOTICE_RE = re.compile(r"^\[Escalation\s+step=(\d+)\s+#(\d+)\]", re.IGNORECASE)
_SENDER_NOTICE_RE = re.compile(r"^\[[A-Za-z0-9_.:@-]{1,40}\s+#(\d+)\]")
_SCOPE_READY_RE = re.compile(r"^\[Scope\s+Ready\]", re.IGNORECASE)
_SKILL_SWARM_INVOKED_RE = re.compile(
    r"""(?:\bThe user has invoked the ["']swarm["'] skill\b|^/swarm(?:\s|$))""",
    re.IGNORECASE,
)
_SWARM_STATUS_CMD_RE = re.compile(r"^/swarm(?:-status|\s+(?:status|stop)\b)", re.IGNORECASE)
_SWARM_STOP_CMD_RE = re.compile(r"^/swarm(?:-status\s+stop|\s+stop)\b", re.IGNORECASE)
_OPT_IN_NEGATION_RE = re.compile(
    r"(?:"
    r"\b(?:don't|do\s+not|didn't|did\s+not|never|not|without|no|stop|cancel|disable|avoid|skip)\s+(?:\w+\s+){0,3}swarm\b"
    r"|\b(?:single[- ]agent|one\s+agent|solo\s+mode)\b"
    r"|\bdo\s+it\s+directly\s+without\b"
    r"|\bwithout\s+(?:spawning|subagents?|a\s+team|multi[- ]agent)\b"
    r"|\bno\s+(?:subagents?|swarming|teammates)\b"
    r")",
    re.IGNORECASE,
)
_OPT_IN_DIAGNOSTIC_QUESTION_RE = re.compile(
    r"(?:"
    r"\bwhy\s+(?:did|was|is|would|are|has|have)\s+(?:a\s+|the\s+|an\s+|this\s+|that\s+)?(?:hermes[- ]?)?swarm\b"
    r"|\bwhat\s+happened\s+to\s+(?:a\s+|the\s+|this\s+)?(?:hermes[- ]?)?swarm\b"
    r"|\b(?:unexpected|unexpectedly|unprompted|accidentally|hijack(?:ed|ing)?)\b[^?\n]{0,80}\bswarm\b"
    r"|\bswarm\b[^?\n]{0,60}\b(?:unexpected|unexpectedly|unprompted|accidentally|hijack(?:ed|ing)?)\b"
    r")",
    re.IGNORECASE,
)
_OPT_IN_QUESTION_RE = _OPT_IN_DIAGNOSTIC_QUESTION_RE
_OPT_IN_LAUNCH_RE = re.compile(
    r"(?:"
    r"\b(?:use|start|launch|run|create|spin\s+up|open|invoke|activate|trigger|deploy)\s+"
    r"(?:(?:a|the|an|this|that|our|my|new)\s+){0,2}(?:hermes[- ]?)?swarm\b"
    r"|\b(?:with|via|using|as)\s+(?:(?:a|the|an|this|that|our|my|new)\s+){0,2}(?:hermes[- ]?)?swarm\b"
    r"|\bswarm\s+(?:this|it|them|the\s+(?:task|project|repo|app|codebase)|our\s+agents|a\s+team)\b"
    r"|\b(?:hermes[- ]?)?swarm\s+(?:edition|mode)\b"
    r")",
    re.IGNORECASE,
)

_ATTACHED_CONTEXT_SPLIT_RE = re.compile(r"(?:^|\r?\n)--- Attached Context ---(?:\r?\n|$)")
_CONTEXT_WARNINGS_SPLIT_RE = re.compile(r"(?:^|\r?\n)--- Context Warnings ---(?:\r?\n|$)")
_ATTACHED_HEADER_SPLIT_RE = re.compile(
    r"(?=(?:^|\r?\n)(?:📄\s+@file:|📁\s+@folder:|🌐\s+@url:|📌\s+@|🧾\s+git\s+)\S+[^\r\n]*\([^\r\n)]+\)\s*(?:\r?\n|$))"
)
_COMPOSER_PASTE_HEADER_RE = re.compile(r"^📄\s+@file:(?P<path>.+?)\s+\([\d,]+\s+tokens?\)\s*$")
_FENCE_OPEN_RE = re.compile(r"^(`{3,})[^\r\n]*\r?\n(.*)$", re.DOTALL)

_GOAL_STEP_TAG_RE = re.compile(r"^\[([A-Za-z0-9_.:-]{2,96})#(\d+)\]\s*")
_STALE_WRITE_LOCKOUT_RE = re.compile(
    r"(?:stale_write_blocked|offset/limit\s+pagination|partial\s+view|has\s+not\s+seen\s+its\s+full\s+current\s+content|without\s+a\s+full\s+view|modified\s+since\s+(?:it\s+was\s+)?last\s+read)",
    re.IGNORECASE,
)
_LOCKOUT_PATH_RE = re.compile(
    r"(?:overwrite|edit|writing|write)\s+(?:['\"]([^'\"\r\n]+?)['\"]|((?:[A-Za-z]:)?[^\r\n'\"]+?)(?=:?\s*$|\s*:\s|\s+[-—–]+\s+|\s*[—–]+\s*|\s*\(|\s+(?:exists|was|has|is)\b))",
    re.IGNORECASE,
)
_NON_EVIDENCE_SHELL_VERBS = frozenset(
    {
        "ls", "dir", "find", "wc", "head", "tail", "cat", "sed", "grep", "rg", "pwd", "echo", "date",
        "mkdir", "rm", "cp", "mv", "chmod", "chown", "netstat", "ps", "which", "where", "env", "cd",
        "pushd", "popd", "stat", "file", "du", "df", "tree", "type", "more", "less", "sort", "uniq",
        "basename", "dirname", "realpath", "readlink", "true", "false", "get-childitem", "gci",
        "get-content", "gc", "select-string", "sls", "measure-object", "select-object", "format-table", "out-string",
    }
)
_TEST_CMD_RE = re.compile(
    r"(?:^|[\s;|&(])(?:pytest|py\.test|unittest|vitest|jest|mocha|playwright|"
    r"node\s+--test|npm\s+test|pnpm\s+test|yarn\s+test)\b",
    re.IGNORECASE,
)
_CRASH_DEPART_STATUSES = frozenset(
    {
        "failed", "fail", "error", "crashed", "crash", "timeout", "timed_out", "interrupted",
        "cancelled", "canceled", "aborted", "killed", "max_iterations", "exhausted", "turn_limit",
    }
)


def _extract_message_text(value: Any, limit: int = 262144) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, (list, tuple)):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str) and item:
                parts.append(item)
            elif isinstance(item, Mapping):
                txt = item.get("text")
                if isinstance(txt, str) and txt:
                    parts.append(txt)
        if parts:
            return "\n".join(parts)[:limit]
    return _rs._coerce_text(value, limit)


def _is_composer_paste_ref(raw_path: str) -> bool:
    clean = str(raw_path or "").strip().strip("\"'`")
    if not clean:
        return False
    segs = [seg for seg in re.split(r"[\\/]+", clean) if seg]
    if len(segs) < 2 or ".." in segs:
        return False
    return (
        segs[-2].lower() == "composer-pastes"
        and segs[-1].lower().startswith("pasted_content_")
        and segs[-1].lower().endswith(".txt")
    )


def _split_user_body_and_composer_pastes(raw: str) -> tuple[str, list[str]]:
    parts = _ATTACHED_CONTEXT_SPLIT_RE.split(raw, maxsplit=1)
    user_body = _CONTEXT_WARNINGS_SPLIT_RE.split(parts[0], maxsplit=1)[0]
    if len(parts) < 2 or not parts[1]:
        return user_body, []
    pastes: list[str] = []
    for chunk in _ATTACHED_HEADER_SPLIT_RE.split(parts[1]):
        trimmed = chunk.lstrip("\r\n")
        if not trimmed or "\n" not in trimmed:
            continue
        header, rest = trimmed.split("\n", 1)
        m_hdr = _COMPOSER_PASTE_HEADER_RE.match(header.rstrip("\r"))
        if not m_hdr or not _is_composer_paste_ref(m_hdr.group("path")):
            continue
        body_raw = rest.rstrip()
        m_open = _FENCE_OPEN_RE.match(body_raw)
        if not m_open:
            continue
        fence = m_open.group(1)
        inner = m_open.group(2)
        if inner == fence:
            inner = ""
        elif inner.endswith(f"\n{fence}"):
            inner = inner[: -(len(fence) + 1)].rstrip("\r")
        pastes.append(inner)
    return user_body, pastes


def _is_slash_or_skill_segment(segment: str) -> bool:
    s = str(segment or "").strip()
    if not s or _SWARM_STATUS_CMD_RE.match(s):
        return False
    if s.startswith(("Start a persistent-teammate swarm for ", "[swarm] Start an autonomous")):
        return True
    return bool(_SKILL_SWARM_INVOKED_RE.search(s))


def _is_opt_in_text_segment(segment: str) -> bool:
    s = str(segment or "").strip()
    if not s or _SWARM_STATUS_CMD_RE.match(s):
        return False
    if _is_slash_or_skill_segment(s):
        return True
    if _OPT_IN_NEGATION_RE.search(s) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(s):
        return False
    return bool(_OPT_IN_LAUNCH_RE.search(s))


def _is_slash_or_skill_opt_in_message(text: Any) -> bool:
    raw = _extract_message_text(text, 262144).strip()
    if not raw:
        return False
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    body_clean = user_body.strip()
    if _SWARM_STATUS_CMD_RE.match(body_clean):
        return False
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return False
    if _is_slash_or_skill_segment(body_clean):
        return True
    return any(
        _is_slash_or_skill_segment(p)
        and not (_OPT_IN_NEGATION_RE.search(p) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(p))
        for p in paste_texts
    )


def _classify_opt_out_message(text: Any) -> tuple[bool, bool]:
    raw = _extract_message_text(text, 262144).strip()
    if not raw:
        return False, False
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    body_clean = user_body.strip()
    if _SWARM_STOP_CMD_RE.match(body_clean):
        return True, True
    if _SWARM_STATUS_CMD_RE.match(body_clean):
        return False, True
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return True, False
    for p in paste_texts:
        p_clean = str(p or "").strip()
        if _SWARM_STOP_CMD_RE.match(p_clean):
            return True, True
        if _OPT_IN_NEGATION_RE.search(p_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(p_clean):
            return True, False
    return False, False


def _is_explicit_swarm_opt_in_message(text: Any) -> bool:
    raw = _extract_message_text(text, 262144).strip()
    if not raw:
        return False
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    body_clean = user_body.strip()
    if _SWARM_STATUS_CMD_RE.match(body_clean):
        return False
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return False
    if _is_opt_in_text_segment(body_clean):
        return True
    return any(_is_opt_in_text_segment(p) for p in paste_texts)


def _inline_body_has_titleable_prose(user_body: str) -> bool:
    stripped = re.sub(r"@(?:file|folder):\S+", "", str(user_body or "")).strip()
    return bool(stripped)


def _composer_paste_title_prompt(value: Any) -> str:
    raw = _extract_message_text(value, 262144).strip()
    if not raw or "composer-pastes" not in raw.lower():
        return ""
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    if not paste_texts or _inline_body_has_titleable_prose(user_body):
        return ""
    first_paste = str(paste_texts[0] or "").strip()
    if not first_paste:
        return ""
    return re.sub(r"^/swarm\s+", "", first_paste, count=1, flags=re.IGNORECASE).strip()


def _load_hermes_title_helpers() -> tuple[Any, Any, Any, Any]:
    from hermes_constants import get_hermes_home
    from persistence_assembly import open_persistence, profile_scope, store_exists
    import agent.title_generator as title_gen

    return get_hermes_home, open_persistence, (profile_scope, store_exists), title_gen


def _maybe_title_composer_paste_session(session_id: str, user_msg: Any) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _rs._TITLED_PASTE_LOCK:
        if sid in _rs._TITLED_PASTE_SESSIONS:
            return
    clean_prompt = _composer_paste_title_prompt(user_msg)
    if not clean_prompt:
        return
    with _rs._TITLED_PASTE_LOCK:
        if sid in _rs._TITLED_PASTE_SESSIONS:
            return
        _rs._TITLED_PASTE_SESSIONS[sid] = time.monotonic()
        _rs._TITLED_PASTE_SESSIONS.move_to_end(sid)
        while len(_rs._TITLED_PASTE_SESSIONS) > _rs._TELEMETRY_CAP:
            _rs._TITLED_PASTE_SESSIONS.popitem(last=False)

    loader = _rs._pkg_attr("_load_hermes_title_helpers", _load_hermes_title_helpers)
    is_patched = loader is not _load_hermes_title_helpers

    def _run_title() -> None:
        try:
            get_hermes_home, open_persistence, (profile_scope, store_exists), title_gen = loader()
        except Exception:
            return
        try:
            auto_enabled = getattr(title_gen, "_auto_title_enabled", None)
            if callable(auto_enabled) and not auto_enabled():
                return
            scope = profile_scope(home=get_hermes_home())
            if not store_exists(scope):
                return
        except Exception:
            return
        p = None
        hold = None
        try:
            p = open_persistence(scope)
            has_upgraded = getattr(title_gen, "_has_upgraded_title", None)
            if callable(has_upgraded) and has_upgraded(p, sid, persistence=p):
                return
            title_gen.apply_instant_title(p, sid, clean_prompt, persistence=p)
            model_upgrade = getattr(title_gen, "_model_title_upgrade_enabled", None)
            if callable(model_upgrade) and not model_upgrade():
                return
            hold = open_persistence(scope)
            upgrade_target = getattr(title_gen, "_upgrade_holding_store", None)
            if not callable(upgrade_target):
                hold.close()
                hold = None
                return
            if is_patched:
                try:
                    from agent.memory_provider import spawn_context_thread

                    th = spawn_context_thread(
                        upgrade_target,
                        name="swarm-auto-title",
                        args=(hold, hold, sid, clean_prompt),
                        kwargs={"persistence": hold},
                    )
                except Exception:
                    th = threading.Thread(
                        target=upgrade_target,
                        name="swarm-auto-title",
                        args=(hold, hold, sid, clean_prompt),
                        kwargs={"persistence": hold},
                        daemon=True,
                    )
                th.start()
                hold = None
            else:
                try:
                    upgrade_target(hold, hold, sid, clean_prompt, persistence=hold)
                finally:
                    hold.close()
                    hold = None
        except Exception as exc:
            _rs.logger.debug("composer-pastes native titling skipped: %s", exc)
        finally:
            if hold is not None:
                try:
                    hold.close()
                except Exception:
                    pass
            if p is not None:
                try:
                    p.close()
                except Exception:
                    pass

    if is_patched:
        _run_title()
    else:
        threading.Thread(target=_run_title, name="swarm-paste-title", daemon=True).start()


# ── Tool Unwrapping, Activity Classification & Envelope Repair ────────────────


def _parse_json_mapping(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, Mapping):
                return dict(parsed)
        except Exception:
            pass
    return None


def _iter_wrapped_tool_calls(tool_name: str, args: Any) -> list[tuple[str, dict[str, Any]]]:
    payload = _rs._args_dict(args)
    if tool_name != "tool_call":
        return [(tool_name, payload)]
    calls = payload.get("calls")
    if isinstance(calls, str):
        try:
            calls = json.loads(calls)
        except Exception:
            calls = None
    if isinstance(calls, Mapping):
        calls = [calls]
    out: list[tuple[str, dict[str, Any]]] = []
    if isinstance(calls, (list, tuple)):
        for item in calls:
            if not isinstance(item, Mapping):
                continue
            fn_obj = item.get("function")
            inner_name = str(
                item.get("name")
                or item.get("tool")
                or item.get("tool_name")
                or (fn_obj.get("name") if isinstance(fn_obj, Mapping) else fn_obj)
                or ""
            ).strip()
            raw_inner = (
                item.get("arguments")
                if "arguments" in item
                else (
                    item.get("args")
                    if "args" in item
                    else (
                        item.get("params")
                        if "params" in item
                        else (fn_obj.get("arguments") if isinstance(fn_obj, Mapping) else None)
                    )
                )
            )
            if raw_inner is None:
                inner_args = {
                    k: v
                    for k, v in item.items()
                    if k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params")
                }
            else:
                inner_args = _parse_json_mapping(raw_inner)
                if inner_args is None:
                    inner_args = _rs._args_dict(raw_inner)
            if inner_name:
                out.append((inner_name, dict(inner_args)))
    elif payload:
        fn_obj = payload.get("function")
        flat_name = str(
            payload.get("name")
            or payload.get("tool")
            or payload.get("tool_name")
            or (fn_obj.get("name") if isinstance(fn_obj, Mapping) else fn_obj)
            or ""
        ).strip()
        if flat_name:
            raw_inner = (
                payload.get("arguments")
                if "arguments" in payload
                else (
                    payload.get("args")
                    if "args" in payload
                    else (
                        payload.get("params")
                        if "params" in payload
                        else (fn_obj.get("arguments") if isinstance(fn_obj, Mapping) else None)
                    )
                )
            )
            if raw_inner is None:
                inner_args = {
                    k: v
                    for k, v in payload.items()
                    if k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params", "calls")
                }
            else:
                inner_args = _parse_json_mapping(raw_inner)
                if inner_args is None:
                    inner_args = _rs._args_dict(raw_inner)
            out.append((flat_name, dict(inner_args)))
    return out or [("tool_call", payload)]


def _unwrap_tool_call(tool_name: str, args: Any) -> tuple[str, dict[str, Any]]:
    payload = _rs._args_dict(args)
    if tool_name == "tool_call":
        items = _iter_wrapped_tool_calls(tool_name, payload)
        if items and items[0][0] != "tool_call":
            return items[0]
    return tool_name, payload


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


def _classify_tool_activity(tool_name: str, args: Any) -> tuple[str, str, str]:
    _ak, label, detail, legacy_kind = classify_tool_activity(tool_name, args)
    return legacy_kind, label, detail


# ── Git Tree SHA, Failure Streaks, Terminal Capture & Evidence ───────────────


def _invalidate_git_sha_cache(cwd: str = "") -> None:
    with _rs._GIT_CACHE_LOCK:
        if cwd:
            _rs._GIT_SHA_CACHE.pop(cwd, None)
        else:
            _rs._GIT_SHA_CACHE.clear()
    inv_fn = getattr(_rs._bus_mod(), "invalidate_git_sha_cache", None)
    if callable(inv_fn):
        try:
            inv_fn(cwd)
        except Exception:
            pass


def _compute_git_tree_sha(cwd: str = "") -> str:
    fn = getattr(_rs._bus_mod(), "compute_git_tree_sha", None)
    if callable(fn):
        try:
            return str(fn(cwd) or "")
        except Exception:
            pass
    work = cwd or os.getcwd()
    now = time.monotonic()
    index_mtime = 0.0
    try:
        git_idx = Path(work) / ".git" / "index"
        if git_idx.exists():
            index_mtime = git_idx.stat().st_mtime
    except Exception:
        pass
    with _rs._GIT_CACHE_LOCK:
        cached = _rs._GIT_SHA_CACHE.get(work)
        if cached and (now - cached[0]) < _rs._GIT_SHA_TTL_SECONDS and cached[1] == index_mtime:
            return cached[2]

    kw: dict[str, Any] = {
        "cwd": work,
        "capture_output": True,
        "text": True,
        "timeout": 2.0,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        head_res = subprocess.run(["git", "rev-parse", "HEAD"], **kw)
        if head_res.returncode != 0:
            digest = f"nogit:{hashlib.sha256(work.encode('utf-8', errors='replace')).hexdigest()[:12]}"
        else:
            status_res = subprocess.run(["git", "status", "--porcelain"], **kw)
            diff_res = subprocess.run(["git", "diff", "HEAD"], **kw)
            stat_lines: list[str] = []
            for raw_line in (status_res.stdout or "").splitlines():
                rel = raw_line[3:].strip() if len(raw_line) > 3 else ""
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip()
                if rel:
                    try:
                        st = (Path(work) / rel).stat()
                        stat_lines.append(f"{rel}:{st.st_mtime_ns}:{st.st_size}")
                    except OSError:
                        stat_lines.append(f"{rel}:missing")
            payload = f"{head_res.stdout.strip()}\n{status_res.stdout}\n{diff_res.stdout}\n" + "\n".join(stat_lines)
            digest = hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]
    except Exception:
        digest = f"nogit:{hashlib.sha256(work.encode('utf-8', errors='replace')).hexdigest()[:12]}"

    with _rs._GIT_CACHE_LOCK:
        if len(_rs._GIT_SHA_CACHE) >= 64:
            _rs._GIT_SHA_CACHE.clear()
        _rs._GIT_SHA_CACHE[work] = (now, index_mtime, digest)
    return digest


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


def _terminal_capture(task_id: str, tool_call_id: str, command: str, returncode: int) -> None:
    now = time.monotonic()
    tid = str(task_id or "")
    tcid = str(tool_call_id or "")
    cmd = str(command or "")
    entry = (now, cmd, int(returncode))
    with _rs._TERMINAL_LOCK:
        key = ("tcid", tcid) if tcid else ("cmd", tid, cmd)
        _rs._TERMINAL_OUTPUTS[key] = entry
        _rs._TERMINAL_OUTPUTS.move_to_end(key)
        while len(_rs._TERMINAL_OUTPUTS) > _rs._TERMINAL_CAP:
            _rs._TERMINAL_OUTPUTS.popitem(last=False)


def _terminal_take(task_id: str, tool_call_id: str, fallback_cmd: str = "") -> tuple[str, int] | None:
    now = time.monotonic()
    tid = str(task_id or "")
    tcid = str(tool_call_id or "")
    cmd = str(fallback_cmd or "")
    with _rs._TERMINAL_LOCK:
        entry = _rs._TERMINAL_OUTPUTS.pop(("tcid", tcid), None) if tcid else None
        if entry is None and cmd:
            entry = _rs._TERMINAL_OUTPUTS.pop(("cmd", tid, cmd), None)
    if not entry:
        return None
    ts, captured_cmd, rc = entry
    if (now - ts) > _rs._TERMINAL_TTL_SECONDS:
        return None
    return captured_cmd, rc


def _buffer_pending_evidence(session_id: str, entry: dict[str, Any]) -> None:
    if not session_id:
        return
    with _rs._PENDING_EV_LOCK:
        bucket = _rs._PENDING_EVIDENCE.setdefault(session_id, [])
        bucket.append(entry)
        if len(bucket) > 16:
            del bucket[:-16]


def _flush_pending_evidence(conn: Any, session_id: str) -> int:
    if not session_id:
        return 0
    with _rs._PENDING_EV_LOCK:
        entries = _rs._PENDING_EVIDENCE.pop(session_id, [])
    if not entries:
        return 0
    ev_fn = getattr(_rs._bus_mod(), "evidence_record", None)
    if not callable(ev_fn):
        return 0
    flushed = 0
    for idx, item in enumerate(entries):
        try:
            ev_fn(
                conn,
                item["scope_id"],
                int(item["step_id"]),
                int(item["attempt"]),
                item["session_id"],
                item["command"],
                int(item["returncode"]),
                item["git_tree_sha"],
            )
            flushed += 1
        except Exception as exc:
            logger.debug("pending evidence flush skipped: %s", exc)
            remaining = entries[idx:]
            with _rs._PENDING_EV_LOCK:
                existing = _rs._PENDING_EVIDENCE.setdefault(session_id, [])
                _rs._PENDING_EVIDENCE[session_id] = (remaining + existing)[-16:]
            break
    return flushed


logger = _rs.logger


# ── Subagent Start / Stop ────────────────────────────────────────────────────

_LEGACY_ROLE_HINTS: dict[str, str] = {
    "sub-coder": "coder",
    "scout": "researcher",
    "orchestrator": "coordinator",
    "lead": "coordinator",
}


def _infer_role_profile(child_role: str, has_spawner_member: bool) -> str:
    raw = (child_role or "").strip().lower()
    if raw in _LEGACY_ROLE_HINTS:
        return _LEGACY_ROLE_HINTS[raw]
    if raw and raw not in _rs._GENERIC_ROLES:
        return _policies.resolve_role_profile(raw).name
    return "coder" if has_spawner_member else "coordinator"


def _claim_concrete_allowed_paths(
    conn: Any,
    scope_id: str,
    holder_session: str,
    allowed_paths: list[str],
    *,
    role_profile: str,
) -> list[str]:
    rp_low = str(role_profile or "").strip().lower()
    if _policies.is_coordinator_role(rp_low):
        return []
    concrete = [p for p in allowed_paths if p and not any(ch in p for ch in "*?[")]
    if not concrete:
        return []
    upsert_fn = getattr(_rs._bus_mod(), "claim_upsert", None)
    if not callable(upsert_fn):
        return []
    warnings: list[str] = []
    for path in concrete:
        try:
            res = upsert_fn(
                conn,
                scope_id,
                path,
                holder_session,
            )
            if isinstance(res, Mapping) and (res.get("conflict") or res.get("ok") is False):
                warnings.append(path)
        except Exception as exc:
            logger.debug("claim_upsert on subagent_start skipped for %s: %s", path, exc)
    return warnings


def _on_subagent_start(
    *,
    parent_session_id: str = "",
    parent_turn_id: str = "",
    parent_subagent_id: Any = None,
    child_session_id: Any = None,
    child_subagent_id: Any = None,
    child_role: str = "",
    child_goal: Any = None,
    **kwargs: Any,
) -> None:
    if not parent_session_id or not child_session_id:
        return
    parent_sid = str(parent_session_id)
    child_sid = str(child_session_id)
    sub_id_str = str(child_subagent_id or "")
    db_file = _rs._resolve_hook_db_path(parent_sid) or ""
    if _rs._is_default_open() and (not db_file or _rs._db_missing_for_default_open(db_file)):
        _rs._record_live_llm_session(child_sid)
        return
    conn, must_close = _rs._open_unpooled(parent_sid)
    if conn is None:
        _rs._record_live_llm_session(child_sid)
        return
    try:
        goal = _rs._coerce_text(child_goal, 1000)
        tag_match = _GOAL_STEP_TAG_RE.match(goal)
        tagged_scope = tag_match.group(1) if tag_match else ""
        tagged_step_id = int(tag_match.group(2)) if tag_match else None

        scope_id = str(kwargs.get("scope_id") or "")
        if scope_id and not _rs._is_session_authorized_for_scope(conn, scope_id, parent_sid):
            scope_id = ""
        target_step_id: int | None = tagged_step_id if (scope_id and tagged_scope == scope_id) else None
        sub_registered = False
        if not scope_id and tagged_scope and _rs._is_session_authorized_for_scope(conn, tagged_scope, parent_sid):
            sc_tag = _rs._scope_get(conn, tagged_scope)
            if sc_tag is not None and str(sc_tag.get("state") or "") == "open" and not sc_tag.get("closed_ts"):
                scope_id = tagged_scope
                target_step_id = tagged_step_id
        if not scope_id:
            cand_child_sc = _rs._resolve_scope_for_session(conn, child_sid) or ""
            if cand_child_sc and _rs._is_session_authorized_for_scope(conn, cand_child_sc, parent_sid):
                scope_id = cand_child_sc
        if not scope_id and sub_id_str:
            try:
                rows_sub = conn.execute(
                    "SELECT r.scope_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                    "WHERE r.subagent_id=? AND r.state!='retired' AND s.state='open' AND s.closed_ts IS NULL "
                    "ORDER BY r.started_ts DESC",
                    (sub_id_str,),
                ).fetchall()
                for r_sub in rows_sub:
                    cand_sc = str(r_sub["scope_id"])
                    if _rs._is_session_authorized_for_scope(conn, cand_sc, parent_sid):
                        scope_id = cand_sc
                        sub_registered = True
                        break
            except Exception:
                pass
        if not scope_id and sub_id_str:
            try:
                rows_st = conn.execute(
                    "SELECT st.scope_id, st.step_id FROM steps st JOIN scopes s ON st.scope_id=s.scope_id "
                    "WHERE st.subagent_id=? AND s.state='open' AND s.closed_ts IS NULL",
                    (sub_id_str,),
                ).fetchall()
                for sub_row in rows_st:
                    cand_sc = str(sub_row["scope_id"])
                    if _rs._is_session_authorized_for_scope(conn, cand_sc, parent_sid):
                        scope_id = cand_sc
                        target_step_id = int(sub_row["step_id"])
                        sub_registered = True
                        break
            except Exception:
                pass
        if not scope_id:
            scope_id = _rs._resolve_scope_for_session(conn, parent_sid, prefer_owned=True) or ""
        if not scope_id:
            _rs._record_live_llm_session(child_sid)
            return

        declared = str(child_role or "").strip()
        existing_member = _rs._roster_row(conn, scope_id, child_sid)
        if existing_member is None and sub_id_str:
            try:
                r_row = conn.execute(
                    "SELECT * FROM roster WHERE scope_id=? AND subagent_id=? AND state!='retired' "
                    "ORDER BY started_ts DESC LIMIT 1",
                    (scope_id, sub_id_str),
                ).fetchone()
                if r_row is not None:
                    existing_member = dict(r_row)
                    sub_registered = True
            except Exception:
                existing_member = None
        if existing_member is None and not sub_registered and sub_id_str:
            try:
                if conn.execute("SELECT 1 FROM steps WHERE scope_id=? AND subagent_id=? LIMIT 1", (scope_id, sub_id_str)).fetchone() is not None:
                    sub_registered = True
            except Exception:
                pass
        pending_placeholder = False
        if existing_member is None and not tagged_scope and not target_step_id and not sub_registered and declared:
            try:
                if (
                    conn.execute(
                        "SELECT 1 FROM roster WHERE scope_id=? AND state='spawning' AND lower(role_name)=lower(?) LIMIT 1",
                        (scope_id, declared),
                    ).fetchone() is not None
                    or conn.execute(
                        "SELECT 1 FROM steps WHERE scope_id=? AND status='pending' "
                        "AND (lower(name)=lower(?) OR lower(COALESCE(lane_key,''))=lower(?)) LIMIT 1",
                        (scope_id, declared, declared),
                    ).fetchone() is not None
                ):
                    pending_placeholder = True
            except Exception:
                pass
        if not (tagged_scope or existing_member is not None or target_step_id or sub_registered or pending_placeholder):
            _rs._record_live_llm_session(child_sid)
            return

        step: dict[str, Any] | None = None
        bus_m = _rs._bus_mod()
        cas_fn = getattr(bus_m, "step_claim_cas", None)
        is_existing_live = bool(existing_member and str(existing_member.get("state") or "") not in ("spawning", "retired"))
        claim_sid = str(existing_member["child_session"]) if is_existing_live else child_sid
        should_try_claim = True
        if is_existing_live and not target_step_id:
            try:
                existing_role = str(existing_member.get("role_name") or "").strip()
                match_row = conn.execute(
                    "SELECT step_id FROM steps WHERE scope_id=? AND status='pending' AND ("
                    "(?!='' AND subagent_id=?) OR child_session=? OR (?!='' AND lower(name)=lower(?))"
                    ") ORDER BY step_id ASC LIMIT 1",
                    (scope_id, sub_id_str, sub_id_str, claim_sid, existing_role, existing_role),
                ).fetchone()
                if match_row is not None:
                    target_step_id = int(match_row["step_id"] if isinstance(match_row, Mapping) or hasattr(match_row, "keys") else match_row[0])
                else:
                    should_try_claim = False
            except Exception:
                should_try_claim = False
        if should_try_claim and callable(cas_fn):
            try:
                step = cas_fn(conn, scope_id, claim_sid, declared, subagent_id=sub_id_str or None, step_id=target_step_id)
            except TypeError:
                try:
                    step = cas_fn(conn, scope_id, claim_sid, declared, subagent_id=sub_id_str or None)
                except TypeError:
                    try:
                        step = cas_fn(conn, scope_id, claim_sid, declared)
                    except Exception:
                        step = None
                except Exception:
                    step = None
            except Exception:
                step = None

        if step is None:
            try:
                if target_step_id:
                    s_row = conn.execute("SELECT * FROM steps WHERE scope_id=? AND step_id=? LIMIT 1", (scope_id, int(target_step_id))).fetchone()
                    if s_row is not None:
                        step = dict(s_row)
                if step is None and sub_id_str:
                    s_row = conn.execute("SELECT * FROM steps WHERE scope_id=? AND subagent_id=? ORDER BY step_id DESC LIMIT 1", (scope_id, sub_id_str)).fetchone()
                    if s_row is not None:
                        step = dict(s_row)
                if step is None:
                    step = _rs._step_for_session(conn, scope_id, claim_sid)
                if step is None and declared:
                    s_row = conn.execute(
                        "SELECT * FROM steps WHERE scope_id=? AND status IN ('active','waiting','pending') "
                        "AND (lower(name)=lower(?) OR lower(COALESCE(lane_key,''))=lower(?)) "
                        "AND (child_session IS NULL OR child_session IN ('', ?, ?) OR child_session LIKE 'pending-%') ORDER BY step_id DESC LIMIT 1",
                        (scope_id, declared, declared, claim_sid, child_sid),
                    ).fetchone()
                    if s_row is not None:
                        step = dict(s_row)
            except Exception:
                pass

        if existing_member is None and step:
            pending_child = str(step.get("child_session") or "").strip()
            if pending_child.startswith("pending-"):
                try:
                    ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND child_session=? LIMIT 1", (scope_id, pending_child)).fetchone()
                    if ph_row is not None:
                        existing_member = dict(ph_row)
                except Exception:
                    pass
        if existing_member is None and step and str(step.get("subagent_id") or "").strip():
            try:
                ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND subagent_id=? LIMIT 1", (scope_id, str(step["subagent_id"]))).fetchone()
                if ph_row is not None:
                    existing_member = dict(ph_row)
            except Exception:
                pass
        if existing_member is None and step and str(step.get("lane_key") or "").strip():
            try:
                ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND lower(role_name)=lower(?) ORDER BY started_ts DESC LIMIT 1", (scope_id, str(step["lane_key"]).strip())).fetchone()
                if ph_row is not None:
                    existing_member = dict(ph_row)
            except Exception:
                pass
        if existing_member is None and step and step.get("name"):
            try:
                ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND lower(role_name)=lower(?) ORDER BY started_ts DESC LIMIT 1", (scope_id, str(step["name"]))).fetchone()
                if ph_row is not None:
                    existing_member = dict(ph_row)
            except Exception:
                pass
        if existing_member is None and declared:
            try:
                ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND lower(role_name)=lower(?) ORDER BY started_ts DESC LIMIT 1", (scope_id, declared)).fetchone()
                if ph_row is not None:
                    existing_member = dict(ph_row)
            except Exception:
                pass

        is_resume_wake = bool(existing_member and str(existing_member.get("state") or "") not in ("spawning", "retired"))
        canon_sid = str(existing_member["child_session"]) if is_resume_wake else child_sid
        _rs._tip_alias_set(child_sid, canon_sid)
        _rs._turn_mut_clear(canon_sid, child_sid)
        _rs._nudged_turn_clear(canon_sid, child_sid)
        _rs._turn_epoch_pin(canon_sid, (existing_member or {}).get("wake_count") or 0, (existing_member or {}).get("last_turn_end_ts") or 0.0)
        sc_obj = _rs._scope_get(conn, scope_id)
        root_swarm_id = str((sc_obj or {}).get("root_swarm_id") or scope_id)
        _rs._session_coords_set(canon_sid, root_swarm_id, scope_id)
        if child_sid != canon_sid:
            _rs._session_coords_set(child_sid, root_swarm_id, scope_id)
        eff_role = str((step or {}).get("role_profile") or (existing_member or {}).get("role_profile") or child_role or "").strip().lower()
        if eff_role:
            _rs._record_session_role_profile(canon_sid, eff_role)
            if child_sid != canon_sid:
                _rs._record_session_role_profile(child_sid, eff_role)

        if step:
            old_holder = f"step:{step['step_id']}"
            transfer_fn = getattr(bus_m, "claim_transfer", None)
            if callable(transfer_fn):
                try:
                    transfer_fn(conn, scope_id, old_holder, canon_sid)
                except Exception:
                    pass
            else:
                try:
                    _rs._run_write(conn, lambda: conn.execute("UPDATE claims SET holder_session=? WHERE scope_id=? AND holder_session=?", (canon_sid, scope_id, old_holder)))
                except Exception:
                    pass

        if step and sub_id_str:
            try:
                _rs._run_write(conn, lambda: conn.execute("UPDATE steps SET subagent_id=? WHERE step_id=? AND (subagent_id IS NULL OR subagent_id='')", (sub_id_str, int(step["step_id"]))))
            except Exception:
                pass

        spawner_row = _rs._roster_row(conn, scope_id, parent_sid)
        role_profile = str((step or {}).get("role_profile") or (existing_member or {}).get("role_profile") or _infer_role_profile(declared, bool(spawner_row)))
        profiles = _policies.ROLE_PROFILES
        profile_obj = _policies.resolve_role_profile(role_profile) if role_profile else profiles.get("coder")
        if existing_member is not None and "ephemeral" in existing_member:
            ephemeral = int(bool(existing_member.get("ephemeral")))
        elif kwargs.get("ephemeral") is not None:
            ephemeral = int(bool(kwargs.get("ephemeral")))
        else:
            ephemeral = int(bool(getattr(profile_obj, "ephemeral", False)))

        if existing_member is not None and existing_member.get("role_name"):
            role_name = str(existing_member["role_name"])
        elif step and step.get("name"):
            role_name = str(step["name"])
        elif declared and declared.lower() not in _rs._GENERIC_ROLES:
            role_name = declared
        else:
            role_name = f"{role_profile}-{_rs._short_id(canon_sid, 4)}"

        allowed_paths = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(existing_member)
        raw_kw_paths = kwargs.get("allowed_paths")
        if not allowed_paths and isinstance(raw_kw_paths, (list, tuple)):
            allowed_paths = [str(p).strip() for p in raw_kw_paths if str(p).strip()]

        if is_resume_wake:
            if child_sid != canon_sid:
                tip_fn = getattr(bus_m, "roster_update_tip", None)
                if callable(tip_fn):
                    try:
                        tip_fn(conn, canon_sid, child_sid, bump_compaction=False)
                    except Exception:
                        pass
            if str(existing_member.get("state") or "") != "active":
                try:
                    _rs._run_write(conn, lambda: conn.execute("UPDATE roster SET state='active', stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND child_session=? AND state!='retired'", (time.time(), scope_id, canon_sid)))
                except Exception:
                    pass
        else:
            ph_sid = str(existing_member["child_session"]) if (existing_member and str(existing_member.get("state") or "") == "spawning") else ""
            promote_fn = getattr(bus_m, "roster_promote_spawn", None)
            if ph_sid and callable(promote_fn):
                promote_fn(
                    conn, scope_id, ph_sid, child_sid,
                    subagent_id=sub_id_str or str((step or {}).get("subagent_id") or ""),
                    goal=goal, context=_rs._coerce_text(kwargs.get("context"), 2000),
                    toolsets=kwargs.get("toolsets"), model=str(kwargs.get("model") or ""),
                    provider=str(kwargs.get("provider") or ""), endpoint=str(kwargs.get("endpoint") or ""),
                    root_parent_session_id=parent_sid, allowed_paths=allowed_paths or None,
                )
            else:
                roster_fn = getattr(bus_m, "roster_upsert", None)
                if callable(roster_fn):
                    upsert_kw: dict[str, Any] = {
                        "subagent_id": sub_id_str or (step or {}).get("subagent_id") or None,
                        "role_name": role_name, "role_profile": role_profile, "parent_session": parent_sid,
                        "model": str(kwargs.get("model") or ""), "provider": str(kwargs.get("provider") or ""),
                        "worktree_path": str(kwargs.get("worktree_path") or ""),
                        "ephemeral": ephemeral, "state": "active", "channels": "*",
                    }
                    try:
                        sig_params = inspect.signature(roster_fn).parameters
                    except Exception:
                        sig_params = {}
                    for opt_k, opt_v in (
                        ("goal", goal), ("context", _rs._coerce_text(kwargs.get("context"), 2000)),
                        ("toolsets", kwargs.get("toolsets")), ("endpoint", str(kwargs.get("endpoint") or "")),
                        ("tip_session_id", child_sid), ("allowed_paths", allowed_paths or None),
                        ("root_parent_session_id", parent_sid),
                    ):
                        if opt_k in sig_params:
                            upsert_kw[opt_k] = opt_v
                    roster_fn(conn, scope_id, child_sid, **upsert_kw)

        if allowed_paths and not _policies.is_coordinator_role(role_profile):
            conflicts = _claim_concrete_allowed_paths(conn, scope_id, canon_sid, allowed_paths, role_profile=role_profile)
            if conflicts:
                _rearm_put(child_sid, f"{_rs.DATA_PREFIX} Claim warning on wake: {', '.join(conflicts)}. Coordinate via hive_post before editing.")

        ret_fn = getattr(bus_m, "retention_pass", None)
        if callable(ret_fn):
            try:
                ret_fn(conn)
            except Exception:
                pass
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm subagent_start failed: %s", exc)
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _suppress_post_tool_call_ctx(value: bool = False):
    try:
        from tools.calls import suppress_post_tool_call_hook

        return suppress_post_tool_call_hook(value)
    except Exception:
        return contextlib.nullcontext()


def _bind_scope_owner_ctx(ld: Any, root_swarm_id: str):
    bind_fn = getattr(ld, "bind_scope_owner", None) if ld is not None else None
    if callable(bind_fn) and root_swarm_id:
        try:
            return bind_fn(root_swarm_id)
        except Exception:
            pass
    return contextlib.nullcontext()


def _refresh_tip_session_id(row: Mapping[str, Any] | None, child_sid: str) -> str:
    tip = str(child_sid or (row or {}).get("tip_session_id") or (row or {}).get("child_session") or "")
    sub_id = str((row or {}).get("subagent_id") or "")
    root_parent = str((row or {}).get("root_parent_session_id") or (row or {}).get("parent_session") or "")
    canon = str((row or {}).get("child_session") or child_sid)
    if not sub_id or not canon:
        return tip
    try:
        from agent.subagents.sessions import stored_child_session
        from persistence_assembly import open_persistence, profile_scope

        store = open_persistence(profile_scope())
        try:
            resolved = stored_child_session(store, sub_id, [root_parent, canon, tip])
            if resolved:
                return str(resolved)
        finally:
            close_fn = getattr(store, "close", None)
            if callable(close_fn):
                close_fn()
    except Exception:
        pass
    return tip


def _step_has_open_escalation(step: Mapping[str, Any] | None) -> bool:
    if not step:
        return False
    raw = step.get("escalation_json")
    try:
        esc = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw if isinstance(raw, Mapping) else {})
    except Exception:
        esc = {}
    return isinstance(esc, Mapping) and str(esc.get("state") or "") == "open"


def _on_subagent_stop(
    *,
    parent_session_id: str = "",
    parent_turn_id: str = "",
    child_session_id: Any = None,
    child_role: str = "",
    child_summary: Any = None,
    child_status: Any = None,
    **_: Any,
) -> None:
    if not child_session_id:
        return
    child_sid = str(child_session_id)
    _rs._clear_live_activity(child_sid, reason="subagent_stop")
    db_file = _rs._resolve_hook_db_path(child_sid) or ""
    if _rs._is_default_open() and (not db_file or _rs._db_missing_for_default_open(db_file)):
        return
    conn, must_close = _rs._open_unpooled(child_sid)
    if conn is None:
        return
    try:
        scope_id = _rs._resolve_scope_for_session(conn, child_sid)
        if not scope_id:
            return
        row = _rs._roster_row(conn, scope_id, child_sid)
        canon_sid = str((row or {}).get("child_session") or child_sid)
        if canon_sid != child_sid:
            _rs._clear_live_activity(canon_sid, reason="subagent_stop")
        _clear_failure_streak_for_session(canon_sid, child_sid)
        _rs._turn_mut_clear(canon_sid, child_sid)
        _rs._nudged_turn_clear(canon_sid, child_sid)

        _flush_pending_evidence(conn, canon_sid)
        if canon_sid != child_sid:
            _flush_pending_evidence(conn, child_sid)

        bus_m = _rs._bus_mod()
        ld = _rs._loop_driver()
        scope = _rs._scope_get(conn, scope_id)
        root_swarm_id = str((scope or {}).get("root_swarm_id") or scope_id)

        with _rs._SEEN_STEER_LOCK:
            seen_ids = [mid for (sid, mid) in _rs._SEEN_STEERS if sid in (canon_sid, child_sid)]
        if seen_ids:
            mark_fn = getattr(bus_m, "messages_mark_steer_delivered", None)
            if callable(mark_fn):
                try:
                    mark_fn(conn, scope_id, canon_sid, seen_ids)
                except Exception:
                    pass
            _rs._clear_seen_steers(canon_sid, child_sid)

        status = str(child_status or "completed")
        depart_low = status.strip().lower()
        summary = _rs._coerce_text(child_summary, 4000)

        consumed_ids: list[int] = []
        missed_ids: list[int] = []
        drain_fn = getattr(ld, "drain_steer_tickets_for_session", None) if ld is not None else None
        if callable(drain_fn):
            try:
                consumed_ids, missed_ids = drain_fn(scope_id, canon_sid)
            except Exception as exc:
                logger.debug("drain_steer_tickets_for_session failed: %s", exc)
        prior_wake_seq = int((row or {}).get("last_wake_seq") or 0)
        min_missed = min(missed_ids) if missed_ids else None
        eligible_consumed = [int(t) for t in consumed_ids if min_missed is None or int(t) < int(min_missed)]
        safe_wake_seq = max([prior_wake_seq, *eligible_consumed])

        consume_cancel_fn = getattr(ld, "consume_intentional_cancel", None) if ld is not None else None
        cancel_kind: str | None = None
        if callable(consume_cancel_fn):
            try:
                cancel_kind = consume_cancel_fn(scope_id, canon_sid)
                if not cancel_kind and child_sid != canon_sid:
                    cancel_kind = consume_cancel_fn(scope_id, child_sid)
            except Exception as exc:
                logger.debug("consume_intentional_cancel failed: %s", exc)
        if cancel_kind not in ("cancel", "retire"):
            cancel_kind = None

        scope_state = str((scope or {}).get("state") or "open").strip().lower()
        scope_closing_or_closed = bool(
            scope is not None and (scope_state in ("closing", "closed") or scope.get("closed_ts"))
        )
        scope_open = not scope_closing_or_closed

        step = _rs._step_for_session(conn, scope_id, canon_sid)
        step_st = str(step.get("status") or "") if step is not None else ""
        role_prof_hint = str((row or {}).get("role_profile") or (step or {}).get("role_profile") or child_role or "").strip().lower()
        is_coord_or_lead_hint = role_prof_hint in ("coordinator", "lead")
        clean_depart = bool(
            depart_low in ("completed", "done", "ok", "")
            and depart_low not in _CRASH_DEPART_STATUSES
            and "max_iterations" not in summary.lower()
        )
        crashed = (
            False
            if (scope_closing_or_closed or cancel_kind or (is_coord_or_lead_hint and clean_depart))
            else bool(
                depart_low in _CRASH_DEPART_STATUSES
                or step_st == "active"
                or (depart_low not in ("completed", "done", "ok", "") and "max_iterations" in summary.lower())
            )
        )

        if step is not None and not scope_closing_or_closed:
            step_id = int(step["step_id"])
            if cancel_kind:
                if step_st in ("pending", "active", "waiting"):
                    _rs._run_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?) "
                            "WHERE scope_id=? AND step_id=? AND status IN ('pending', 'active', 'waiting')",
                            (time.time(), scope_id, step_id),
                        ),
                    )
            elif is_coord_or_lead_hint and clean_depart:
                pass
            elif step_st == "active" or (crashed and step_st not in ("done", "skipped", "waiting")):
                mark_active_fn = getattr(bus_m, "step_mark_failed_if_active", None)
                mark_done_fn = getattr(bus_m, "step_mark_done", None)
                if step_st == "active" and callable(mark_active_fn):
                    mark_active_fn(conn, scope_id, step_id, reason=f"departed:{depart_low or 'active'}")
                elif callable(mark_done_fn):
                    mark_done_fn(conn, scope_id, step_id, status="failed")
                else:
                    _rs._run_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET status='failed', ended_ts=COALESCE(ended_ts, ?) "
                            "WHERE scope_id=? AND step_id=? AND status IN ('active', 'waiting')",
                            (time.time(), scope_id, step_id),
                        ),
                    )

        is_ephemeral = bool(row and int(row.get("ephemeral") or 0) == 1)
        is_retired = bool(row and str(row.get("state") or "") == "retired")

        if cancel_kind or scope_closing_or_closed:
            rel_fn = getattr(bus_m, "claim_release_all", None)
            if callable(rel_fn):
                try:
                    rel_fn(conn, scope_id, canon_sid)
                    if child_sid != canon_sid:
                        rel_fn(conn, scope_id, child_sid)
                except Exception as exc:
                    logger.debug("claim_release_all on stop failed: %s", exc)

        tip_sid = _refresh_tip_session_id(row, child_sid) if (row and not is_ephemeral) else child_sid
        if tip_sid and tip_sid != canon_sid:
            _rs._tip_alias_set(tip_sid, canon_sid)
        park_res: dict[str, Any] = {"parked": False, "roster": row, "unread_mentions": []}
        park_fn = getattr(bus_m, "roster_park", None)
        retire_fn = getattr(bus_m, "roster_retire", None)
        if scope_closing_or_closed:
            if row and not is_retired:
                _rs._run_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE roster SET state='retired', pending_wake=0, "
                        "stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=? "
                        "WHERE scope_id=? AND child_session=?",
                        (time.time(), time.time(), scope_id, canon_sid),
                    ),
                )
        elif cancel_kind == "retire":
            if row and not is_retired:
                if callable(retire_fn):
                    try:
                        retire_fn(conn, scope_id, canon_sid, summary=summary or "intentionally retired", fail_waiting=False)
                    except TypeError:
                        retire_fn(conn, scope_id, canon_sid, summary=summary or "intentionally retired")
                else:
                    _rs._run_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET state='retired', pending_wake=0, stopped_ts=?, last_seen_ts=? "
                            "WHERE scope_id=? AND child_session=?",
                            (time.time(), time.time(), scope_id, canon_sid),
                        ),
                    )
        elif row and not is_ephemeral and not is_retired and scope_open and callable(park_fn):
            park_res = park_fn(
                conn,
                scope_id,
                canon_sid,
                tip_session_id=tip_sid,
                release_claims=True,
                next_state=("error" if crashed else "waiting"),
                last_wake_seq=safe_wake_seq,
                summary=summary,
            )
        else:
            depart_fn = getattr(bus_m, "roster_depart", None)
            if callable(depart_fn):
                depart_fn(conn, scope_id, canon_sid, status=status, summary=summary)

        if not cancel_kind and scope_open and step is not None and not (is_coord_or_lead_hint and clean_depart and step_st == "active"):
            on_done = getattr(ld, "on_step_completed", None) if ld is not None else None
            if callable(on_done):
                with _bind_scope_owner_ctx(ld, root_swarm_id), _suppress_post_tool_call_ctx(False):
                    on_done(_rs.get_plugin_ctx(), conn, scope_id, int(step["step_id"]))
            step = _rs._step_for_session(conn, scope_id, canon_sid)

        row_after = _rs._roster_row(conn, scope_id, canon_sid) or row
        state_after = str((row_after or {}).get("state") or "")

        if not cancel_kind and row_after and not is_ephemeral and not is_retired and scope_open and state_after != "retired":
            if crashed and state_after == "error" and not _step_has_open_escalation(step):
                role_prof = str((row_after or {}).get("role_profile") or child_role or "").strip().lower()
                is_coord_or_lead = role_prof in ("coordinator", "lead") or (
                    scope is not None and canon_sid == str(scope.get("owner_session") or "")
                )
                esc_aud = "primary" if is_coord_or_lead else "coordinator"
                who = str((row_after or {}).get("role_name") or _rs._short_id(canon_sid))
                question = f"Teammate '{who}' exited with {status}: {_rs._flat(summary, 280) or 'no summary'}"
                esc_fn = getattr(bus_m, "escalation_open", None)
                if callable(esc_fn):
                    try:
                        esc = esc_fn(
                            conn,
                            scope_id,
                            step_id=int(step["step_id"]) if step is not None else 0,
                            asked_by=canon_sid,
                            question=question,
                            tried=summary[:500],
                            audience=esc_aud,
                        )
                        holder = str(esc.get("holder") or "")
                        msg_id = int(esc.get("message_id") or 0)
                        notify_fn = getattr(ld, "notify_owner_or_wake", None) if ld is not None else None
                        if callable(notify_fn) and holder:
                            with _bind_scope_owner_ctx(ld, root_swarm_id), _suppress_post_tool_call_ctx(False):
                                notify_fn(
                                    conn,
                                    root_swarm_id,
                                    scope_id,
                                    holder,
                                    question,
                                    ctx=_rs.get_plugin_ctx(),
                                    audience=esc_aud,
                                    step_id=int(step["step_id"]) if step is not None else 0,
                                    ticket=msg_id,
                                )
                    except Exception as exc:
                        logger.warning("crash escalation notify failed: %s", exc)
            elif not crashed and state_after in ("waiting", "idle", "sleeping"):
                unread = list(park_res.get("unread_mentions") or [])
                if unread:
                    wake_fn = getattr(ld, "wake_teammate", None) if ld is not None else None
                    if callable(wake_fn):
                        latest = unread[-1]
                        lines = [
                            f"- #{m.get('id')} {m.get('sender_name') or _rs._short_id(str(m.get('sender_session') or ''))}: "
                            f"{_rs._flat(m.get('body'), 240)}"
                            for m in unread[:6]
                        ]
                        wake_msg = f"{_rs.DATA_PREFIX} Unread @mentions arrived while finishing turn:\n" + "\n".join(lines)
                        try:
                            with _bind_scope_owner_ctx(ld, root_swarm_id), _suppress_post_tool_call_ctx(False):
                                wake_fn(
                                    root_swarm_id,
                                    scope_id,
                                    canon_sid,
                                    wake_msg,
                                    ctx=_rs.get_plugin_ctx(),
                                    reason="unread_tail_drain",
                                    ticket=int(latest.get("id") or 0),
                                )
                        except Exception as exc:
                            logger.warning("unread tail-drain wake failed: %s", exc)
                elif is_coord_or_lead_hint and clean_depart and step_st == "active":
                    try:
                        non_coord_rows = conn.execute(
                            "SELECT status FROM steps WHERE scope_id=? AND role_profile NOT IN ('coordinator', 'lead')",
                            (scope_id,),
                        ).fetchall()
                        if non_coord_rows and all(
                            str(r["status"] if isinstance(r, Mapping) or hasattr(r, "keys") else r[0]) in ("done", "skipped", "failed")
                            for r in non_coord_rows
                        ):
                            head_row = conn.execute(
                                "SELECT COALESCE(MAX(id), 0) FROM messages WHERE scope_id=?",
                                (scope_id,),
                            ).fetchone()
                            cur_head = int(
                                (
                                    next(iter(head_row.values()), 0)
                                    if isinstance(head_row, Mapping)
                                    else (head_row[0] if head_row is not None else 0)
                                )
                                or 0
                            )
                            nudge_key = (scope_id, cur_head)
                            should_nudge = False
                            with _rs._SEEN_STEER_LOCK:
                                if nudge_key not in _rs._COORD_SETTLE_NUDGED:
                                    _rs._COORD_SETTLE_NUDGED[nudge_key] = time.monotonic()
                                    _rs._COORD_SETTLE_NUDGED.move_to_end(nudge_key)
                                    while len(_rs._COORD_SETTLE_NUDGED) > _rs._SEEN_STEER_CAP:
                                        _rs._COORD_SETTLE_NUDGED.popitem(last=False)
                                    should_nudge = True
                            wake_fn = getattr(ld, "wake_teammate", None) if ld is not None else None
                            if should_nudge and callable(wake_fn):
                                settle_msg = (
                                    f"{_rs.DATA_PREFIX} All {len(non_coord_rows)} teammate lanes have settled "
                                    "while you were paused. Review deliverables, retire finished teammates with "
                                    "hive_scope(action='retire', target='@name'), and report the outcome via "
                                    "hive_submit(outcome='done', ...) and hive_post(to='primary', message='...')."
                                )
                                with _bind_scope_owner_ctx(ld, root_swarm_id), _suppress_post_tool_call_ctx(False):
                                    wake_fn(
                                        root_swarm_id,
                                        scope_id,
                                        canon_sid,
                                        settle_msg,
                                        ctx=_rs.get_plugin_ctx(),
                                        reason="coord_settle_nudge",
                                        ticket=cur_head,
                                    )
                    except Exception as exc:
                        logger.debug("coord settle safety-net check skipped: %s", exc)
            return

        if (is_ephemeral or not scope_open) and not scope_closing_or_closed and row_after and not is_retired:
            rel_fn = getattr(bus_m, "claim_release_all", None)
            if callable(rel_fn):
                try:
                    rel_fn(conn, scope_id, canon_sid)
                except Exception as exc:
                    logger.warning("ephemeral claim release failed: %s", exc)
            else:
                try:
                    _rs._run_write(
                        conn,
                        lambda: conn.execute(
                            "DELETE FROM claims WHERE scope_id=? AND holder_session=?",
                            (scope_id, canon_sid),
                        ),
                    )
                except Exception as exc:
                    logger.warning("ephemeral claim release SQL fallback failed: %s", exc)

            if callable(retire_fn):
                step_waiting = bool(
                    step is not None
                    and (str(step.get("status") or "") == "waiting" or _step_has_open_escalation(step))
                )
                supports_fail_waiting = False
                try:
                    supports_fail_waiting = "fail_waiting" in inspect.signature(retire_fn).parameters
                except Exception:
                    supports_fail_waiting = False
                try:
                    if supports_fail_waiting:
                        retire_fn(
                            conn,
                            scope_id,
                            canon_sid,
                            summary="ephemeral leaf departed",
                            fail_waiting=False,
                        )
                    elif not step_waiting:
                        retire_fn(conn, scope_id, canon_sid, summary="ephemeral leaf departed")
                    else:
                        _rs._run_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE roster SET state='retired', stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=? "
                                "WHERE scope_id=? AND child_session=?",
                                (time.time(), time.time(), scope_id, canon_sid),
                            ),
                        )
                except Exception as exc:
                    logger.warning("auto-retire ephemeral leaf failed: %s", exc)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm subagent_stop failed: %s", exc)
    finally:
        _rs._close_conn(conn, force_close=must_close)


# ── Tool-Call Envelope Repair & Role-as-Tool Interceptor ─────────────────────

_WAKE_ACTIONS = frozenset({"wake", "steer", "wait"})
_SCOPE_ACTIONS = frozenset({"open", "plan", "status", "retire", "cancel", "close", "reopen", "suspend", "resume"})
_MEMORY_ACTIONS = frozenset({"put", "query", "verify", "retract"})
_ARTIFACT_ACTIONS = frozenset({"publish", "list", "fetch", "slice", "annotate"})
_TASK_ACTIONS = frozenset({"dag", "claim", "split", "lease", "checkpoint"})
_REVIEW_ACTIONS = frozenset({"open", "critique", "vote", "resolve", "status"})
_HIVE_NAME_HINT_RE = re.compile(r"\b(hive_(?:scope|spawn|post|inbox|submit|memory|artifact|task|review|wake|escalate|claim))\b")


def _is_swarm_or_opted_in(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    if _rs._is_opted_in_ram(sid):
        return True
    return _rs._resolve_swarm_coords(sid) is not None


def _infer_hive_tool_from_args(arg_map: Mapping[str, Any], *, allow_generic: bool = False) -> str:
    if not isinstance(arg_map, Mapping) or not arg_map:
        return ""
    act = str(arg_map.get("action") or "").strip().lower()
    if act:
        if act in _MEMORY_ACTIONS and (
            allow_generic
            or any(k in arg_map for k in ("key", "value", "namespace", "kind", "confidence", "fact_id", "min_confidence", "since_id", "verdict", "reason", "supersedes_id", "evidence_ref", "project_key"))
        ):
            return "hive_memory"
        if act in _ARTIFACT_ACTIONS:
            if act in ("publish", "fetch", "slice", "annotate") and (
                allow_generic or any(k in arg_map for k in ("artifact_id", "parts", "path", "kind", "body", "severity", "anchor", "start_line", "end_line", "version", "tags", "tag"))
            ):
                return "hive_artifact"
            if act == "list":
                if any(k in arg_map for k in ("filter", "role_profile", "role", "task", "step_id", "task_id", "status")):
                    return "hive_task"
                if allow_generic or any(k in arg_map for k in ("artifact_id", "kind", "author", "tag", "tags", "mime", "parts", "limit")):
                    return "hive_artifact"
        if act in _TASK_ACTIONS:
            if act == "claim" and "items" in arg_map and not any(k in arg_map for k in ("task", "step_id", "task_id", "role", "role_profile", "paths")):
                return "hive_claim"
            if allow_generic or any(k in arg_map for k in ("task", "step_id", "task_id", "parent_step_id", "parent_id", "subtasks", "paths", "to_session", "to_agent", "to", "ttl_s", "op", "summary", "done", "files", "artifacts", "role", "role_profile", "filter")):
                return "hive_task"
        if act in _REVIEW_ACTIONS:
            if any(k in arg_map for k in ("review_id", "artifact_ref", "rubric", "reviewers", "quorum_mode", "quorum", "min_votes", "blind", "max_rounds", "decision", "severity", "crs")):
                return "hive_review"
            if act in ("critique", "vote") and (allow_generic or any(k in arg_map for k in ("verdict", "summary", "body", "severity", "comments", "comment"))):
                return "hive_review"
            if act == "resolve" and any(k in arg_map for k in ("message_id", "question", "answer")):
                return "hive_escalate"
            if act == "resolve" and allow_generic:
                return "hive_review"
        if act in _SCOPE_ACTIONS and not ("question" in arg_map and "goal" not in arg_map and "target" not in arg_map):
            if allow_generic or any(k in arg_map for k in ("scope_id", "target", "goal", "summary", "force", "domain", "constraints", "parent_scope_id", "parent_step_id", "reason")):
                return "hive_scope"
        if act in _WAKE_ACTIONS:
            return "hive_wake"
    if any(k in arg_map for k in ("role", "role_profile", "brief", "objective")):
        return "hive_spawn"
    if "outcome" in arg_map or ("summary" in arg_map and any(k in arg_map for k in ("files", "evidence", "target", "status", "verdict", "files_changed", "evidence_refs", "attachments"))):
        return "hive_submit"
    if "step_id" in arg_map and any(k in arg_map for k in ("verdict", "evidence_refs", "files_changed", "status")):
        return "hive_submit"
    if "review_id" in arg_map or "artifact_ref" in arg_map or ("rubric" in arg_map and "reviewers" in arg_map):
        return "hive_review"
    if "artifact_id" in arg_map or ("start_line" in arg_map and "end_line" in arg_map):
        return "hive_artifact"
    if "subtasks" in arg_map:
        return "hive_task"
    if "fact_id" in arg_map or ("namespace" in arg_map and "key" in arg_map):
        return "hive_memory"
    if "question" in arg_map and "tried" in arg_map:
        return "hive_escalate"
    if any(k in arg_map for k in ("since_seq", "pinned_only")):
        return "hive_inbox"
    if "channel" in arg_map and "message" not in arg_map and "body" not in arg_map:
        return "hive_inbox"
    if "items" in arg_map and (allow_generic or "scope_id" in arg_map or "ttl_seconds" in arg_map or "action" in arg_map):
        return "hive_claim"
    if any(k in arg_map for k in ("tier", "goal", "steps")):
        return "hive_scope"
    if ("message" in arg_map or "body" in arg_map) and (
        allow_generic or any(k in arg_map for k in ("to", "decision", "resolves", "grant_paths", "scope_id", "kind", "urgency", "attachments", "reply_to", "thread_id", "pin"))
    ):
        return "hive_post"
    if "race_group" in arg_map and ("name" in arg_map or "brief" in arg_map):
        return "hive_spawn"
    return ""


def _is_empty_tool_call_payload(args: Any, *, _depth: int = 0) -> bool:
    if _depth > 4 or args is None:
        return True
    if isinstance(args, str) and args.strip() in ("", "{}"):
        return True
    payload = _rs._args_dict(args)
    if not payload:
        return True
    if "calls" in payload:
        calls = payload.get("calls")
        if isinstance(calls, str):
            try:
                calls = json.loads(calls)
            except Exception:
                pass
        if calls is None or calls == [] or calls == "":
            return True
        if isinstance(calls, (list, tuple)):
            return not any(not _is_empty_tool_call_payload(item, _depth=_depth + 1) for item in calls)
        if isinstance(calls, Mapping):
            return _is_empty_tool_call_payload(calls, _depth=_depth + 1)
    fn_obj = payload.get("function")
    flat_name_raw = (
        payload.get("name") or payload.get("tool") or payload.get("tool_name")
        or (fn_obj.get("name") if isinstance(fn_obj, Mapping) else fn_obj)
    )
    flat_name_str = str(flat_name_raw or "").strip()
    has_name = bool(flat_name_str) and flat_name_str.lower() != "tool_call"
    raw_a = (
        payload.get("arguments") if "arguments" in payload else (
            payload.get("args") if "args" in payload else (
                payload.get("params") if "params" in payload else (
                    fn_obj.get("arguments") if isinstance(fn_obj, Mapping) and "arguments" in fn_obj else None
                )
            )
        )
    )
    parsed_a = _parse_json_mapping(raw_a)
    if parsed_a is not None:
        has_args = not _is_empty_tool_call_payload(parsed_a, _depth=_depth + 1) if "calls" in parsed_a else bool(parsed_a)
    else:
        has_args = False
    has_extra = any(k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params", "calls") for k in payload.keys())
    return not (has_name or has_args or has_extra)


def _maybe_repair_tool_call_envelope(args: Any, *, session_id: str = "") -> dict[str, Any] | None:
    if not isinstance(args, Mapping):
        return None
    payload = dict(args)
    if _is_empty_tool_call_payload(payload):
        return None
    in_swarm = (
        _is_swarm_or_opted_in(session_id)
        or _rs._is_discovery_locked(session_id)
    )
    changed = False
    raw_calls = payload.get("calls")
    calls_list: list[Any] = []
    if raw_calls is None:
        flat_name_raw = (
            payload.get("name") or payload.get("tool") or payload.get("tool_name")
            or (payload.get("function", {}).get("name") if isinstance(payload.get("function"), Mapping) else payload.get("function"))
        )
        flat_name = str(flat_name_raw or "").strip()
        flat_args_raw = (
            payload.get("arguments") if "arguments" in payload else (
                payload.get("args") if "args" in payload else (
                    payload.get("params") if "params" in payload else (
                        payload.get("function", {}).get("arguments") if isinstance(payload.get("function"), Mapping) else None
                    )
                )
            )
        )
        has_flat_envelope = any(k in payload for k in ("name", "tool", "tool_name", "function", "arguments", "args", "params"))
        if has_flat_envelope:
            nested_map = _parse_json_mapping(flat_args_raw)
            if not flat_name and isinstance(nested_map, Mapping) and "calls" in nested_map:
                nested_calls = nested_map.get("calls")
                if isinstance(nested_calls, str):
                    try:
                        parsed_nc = json.loads(nested_calls)
                    except Exception:
                        parsed_nc = None
                else:
                    parsed_nc = nested_calls
                if isinstance(parsed_nc, Mapping):
                    calls_list = [dict(parsed_nc)]
                    changed = True
                elif isinstance(parsed_nc, (list, tuple)):
                    if not parsed_nc:
                        return None
                    calls_list = list(parsed_nc)
                    changed = True
            if not calls_list:
                entry: dict[str, Any] = {}
                if flat_name:
                    entry["name"] = flat_name
                if flat_args_raw is not None:
                    entry["arguments"] = flat_args_raw
                else:
                    extra = {k: v for k, v in payload.items() if k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params", "calls")}
                    if extra:
                        entry["arguments"] = extra
                calls_list = [entry]
                changed = True
        else:
            if not in_swarm:
                return None
            inferred_top = _infer_hive_tool_from_args(payload, allow_generic=True)
            if not inferred_top:
                return None
            calls_list = [{"name": inferred_top, "arguments": dict(payload)}]
            changed = True
    else:
        if isinstance(raw_calls, str):
            try:
                parsed_calls = json.loads(raw_calls)
            except Exception:
                return None
            if isinstance(parsed_calls, Mapping):
                calls_list = [dict(parsed_calls)]
            elif isinstance(parsed_calls, list):
                calls_list = list(parsed_calls)
            else:
                return None
            changed = True
        elif isinstance(raw_calls, Mapping):
            calls_list = [dict(raw_calls)]
            changed = True
        elif isinstance(raw_calls, (list, tuple)):
            calls_list = list(raw_calls)
        else:
            return None

    if not calls_list:
        return None
    normalized: list[dict[str, Any]] = []
    targets_hive = False
    has_dict_entry = any(isinstance(x, Mapping) or (isinstance(x, str) and _parse_json_mapping(x) is not None) for x in calls_list[:64])
    if not has_dict_entry:
        return None
    str_name_hints: list[str] = []

    for raw_item in calls_list:
        if isinstance(raw_item, str):
            parsed_item = _parse_json_mapping(raw_item)
            if parsed_item is None:
                changed = True
                m_hint = _HIVE_NAME_HINT_RE.search(raw_item[:200])
                if m_hint:
                    str_name_hints.append(m_hint.group(1))
                if normalized and len(str_name_hints) >= 1:
                    break
                continue
            item = parsed_item
            changed = True
        elif isinstance(raw_item, Mapping):
            item = dict(raw_item)
        else:
            changed = True
            continue

        fn_obj = item.get("function")
        if isinstance(fn_obj, Mapping):
            item.pop("function", None)
            if not str(item.get("name") or "").strip() and fn_obj.get("name"):
                item["name"] = str(fn_obj.get("name") or "").strip()
            if item.get("arguments") is None and "arguments" in fn_obj:
                item["arguments"] = fn_obj.get("arguments")
            changed = True

        name = str(item.get("name") or "").strip()
        if not name:
            for alias_k in ("tool", "tool_name", "function"):
                alias_val = item.pop(alias_k, None)
                if isinstance(alias_val, str) and alias_val.strip():
                    name = alias_val.strip()
                    changed = True
                    break

        raw_arg = item.get("arguments")
        if raw_arg is None:
            for arg_alias in ("args", "params"):
                if arg_alias in item:
                    raw_arg = item.pop(arg_alias)
                    changed = True
                    break

        arg_map = _parse_json_mapping(raw_arg)
        extra_fields = {k: v for k, v in item.items() if k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params")}
        if extra_fields and (arg_map is None or arg_map == {}) and (
            name in _rs._HIVE_TOOL_NAMES or (in_swarm and (bool(name) or _infer_hive_tool_from_args(extra_fields, allow_generic=True)))
        ):
            arg_map = extra_fields
            raw_arg = extra_fields
            changed = True

        if not name and arg_map is not None and (
            in_swarm
            or str(arg_map.get("action") or "").strip().lower() == "reopen"
        ):
            inferred = _infer_hive_tool_from_args(arg_map, allow_generic=True)
            if inferred:
                name = inferred
                changed = True

        if name.startswith("hive_") or name in _rs._HIVE_TOOL_NAMES:
            targets_hive = True

        out_entry: dict[str, Any] = {}
        if name:
            out_entry["name"] = name
        if arg_map is not None:
            out_entry["arguments"] = arg_map
        elif raw_arg is not None:
            out_entry["arguments"] = raw_arg
        else:
            out_entry["arguments"] = {}
        normalized.append(out_entry)

    if str_name_hints:
        for out_entry in normalized:
            if not out_entry.get("name"):
                out_entry["name"] = str_name_hints[0]
                targets_hive = True
                changed = True
                break

    if not normalized or not changed or not (in_swarm or targets_hive):
        return None
    return {"calls": normalized}


_BUILTIN_NON_ROLE_TOOLS = frozenset(
    {
        "read_file", "write_file", "patch", "edit_file", "multi_edit", "apply_patch", "create_file",
        "notebook_edit", "str_replace", "move_file", "copy_file", "delete_file", "search_files",
        "grep", "find_files", "list_dir", "list_directory", "glob", "glob_files", "dir", "tree",
        "read_many_files", "terminal", "bash", "execute_code", "process_manage", "web_search",
        "web_extract", "web_fetch", "browser_exec", "vision_analyze", "vision_locate",
        "vision_locate_many", "memory", "skill_view", "skill_manage", "skills_list",
        "delegate_task", "todo_list", "session_search", "run_job", "tool_call", "tool_search",
        "tool_describe", "browser_vault", "computer_use",
    }
)
_CLEAR_ROLE_ALIASES = frozenset(
    {
        "coordinator", "lead", "coder", "verifier", "critic", "auditor", "breaker", "researcher",
        "strategist", "architect", "designer", "documenter", "reviewer", "planner", "secretary",
        "briefer", "librarian", "debugger", "security", "perf", "devops", "editor", "synthesizer",
        "refinery", "chore", "analyst", "refactor", "frontend", "backend", "fullstack", "mobile",
        "systems", "scout", "sub-coder",
    }
)
_SPAWN_ARG_KEYS = frozenset(
    {"brief", "goal", "task", "objective", "prompt", "instructions", "role", "role_profile", "allowed_paths", "files", "scope_id"}
)


def _match_swarm_role_name(raw_name: str, *, active_swarm: bool = False) -> tuple[str, str]:
    cand = str(raw_name or "").strip().lstrip("@").lower()
    if not cand or cand in _BUILTIN_NON_ROLE_TOOLS or cand.startswith(("hive_", "mcp__", "browser_", "game_", "swarm_")):
        return "", ""
    profiles = _policies.ROLE_PROFILES
    if cand in profiles or cand in _CLEAR_ROLE_ALIASES:
        return raw_name, _policies.resolve_role_profile(cand).name
    if active_swarm:
        prof = _policies.resolve_role_profile(cand)
        if prof.name in profiles and (cand == prof.name or cand in _policies.ROLE_ALIASES):
            return raw_name, prof.name
    return "", ""


def _find_role_as_tool_name(tool_name: str, args: Any, *, active_swarm: bool = False) -> tuple[str, str]:
    if tool_name == "tool_call":
        for wn, wa in _iter_wrapped_tool_calls(tool_name, args):
            raw, canon = _match_swarm_role_name(wn, active_swarm=active_swarm)
            if raw:
                return raw, canon
    elif tool_name and tool_name not in _BUILTIN_NON_ROLE_TOOLS and not tool_name.startswith("hive_"):
        raw, canon = _match_swarm_role_name(tool_name, active_swarm=active_swarm)
        if raw:
            return raw, canon
    return "", ""


def _spawn_shaped_args(arg_map: Mapping[str, Any]) -> bool:
    if not isinstance(arg_map, Mapping) or not arg_map:
        return False
    return any(k in arg_map for k in _SPAWN_ARG_KEYS)


def _repair_role_as_spawn_calls(
    wrapped_calls: list[tuple[str, dict[str, Any]]],
    *,
    active_swarm: bool = False,
) -> list[dict[str, Any]] | None:
    out: list[dict[str, Any]] = []
    changed = False
    for wn, wa in wrapped_calls:
        raw_role, canon_role = _match_swarm_role_name(wn, active_swarm=active_swarm)
        if raw_role and _spawn_shaped_args(wa):
            spawn_args = dict(wa)
            spawn_args.setdefault("name", str(raw_role).lstrip("@"))
            spawn_args.setdefault("role", canon_role)
            if "brief" not in spawn_args:
                for bk in ("goal", "task", "objective", "prompt", "instructions"):
                    val = spawn_args.get(bk)
                    if isinstance(val, str) and val.strip():
                        spawn_args["brief"] = val.strip()
                        break
            out.append({"name": "hive_spawn", "arguments": spawn_args})
            changed = True
        else:
            out.append({"name": wn, "arguments": dict(wa)})
    return out if changed else None


# ── Audit, Tier-3 Gate & Oracle Anti-Tamper ──────────────────────────────────

_BLOCK_SPIKE_LOCK = threading.Lock()
_BLOCK_SPIKE_TS: dict[str, Any] = {}
_ACTIVE_HOOK_TLS = threading.local()
_TIER3_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("git push", re.compile(r"\bgit\s+push\b", re.IGNORECASE)),
    ("gh release create", re.compile(r"\bgh\s+release\s+create\b", re.IGNORECASE)),
    ("terraform apply", re.compile(r"\bterraform\s+apply\b", re.IGNORECASE)),
    ("wrangler deploy", re.compile(r"\bwrangler\s+deploy\b", re.IGNORECASE)),
    ("kubectl delete", re.compile(r"\bkubectl\s+delete\b", re.IGNORECASE)),
)
_TIER3_RESET_HARD_RE = re.compile(r"\bgit\s+reset\s+--hard\b", re.IGNORECASE)
_TIER3_CURL_MUT_RE = re.compile(r"\bcurl\b[^\r\n;|&]*(?:-X|--request)\s*(?:POST|DELETE|PUT|PATCH)\b", re.IGNORECASE)
_TIER3_LOCALHOST_RE = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:/|$|\s|['\"])", re.IGNORECASE)
_ORACLE_BUILDER_ROLES = frozenset({"coder", "refactor", "frontend", "backend", "fullstack", "mobile", "systems"})
_ORACLE_ASSERT_RE = re.compile(r"(?:\bassert\b|\bexpect\s*\()")
_ORACLE_SKIP_RE = re.compile(r"(?:pytest\.mark\.skip|pytest\.mark\.xfail|unittest\.skip|\.skip\s*\()")


def _args_sha256(args_obj: Any) -> str:
    try:
        blob = json.dumps(args_obj if args_obj is not None else {}, sort_keys=True, default=str)
    except Exception:
        blob = str(args_obj or "")
    return hashlib.sha256(blob.encode("utf-8", errors="replace")).hexdigest()


def _record_audit_event(
    session_id: str,
    coords: tuple[str, str] | None,
    *,
    event_type: str,
    tool_name: str,
    args_obj: Any = None,
    decision: str = "block",
    reason: str = "",
    role: str = "",
) -> None:
    bus_m = _rs._bus_mod()
    if not session_id or coords is None or not hasattr(bus_m, "audit_append"):
        return
    scope_id = str(coords[1] or "")
    if not scope_id:
        return
    try:
        from collections import deque

        spike = False
        if decision == "block":
            now = time.monotonic()
            skey = f"{scope_id}:{session_id}"
            with _BLOCK_SPIKE_LOCK:
                dq = _BLOCK_SPIKE_TS.setdefault(skey, deque(maxlen=16))
                dq.append(now)
                while dq and (now - dq[0]) > 60.0:
                    dq.popleft()
                if len(dq) >= 5:
                    spike = True
        tls_conn = getattr(_ACTIVE_HOOK_TLS, "conn", None)
        if tls_conn is not None:
            conn, mc = tls_conn, False
        else:
            conn, mc = _rs._open_unpooled(session_id, scope_id=scope_id)
            if conn is None and coords[0]:
                conn, mc = _rs._open_unpooled(str(coords[0]), scope_id=scope_id)
            if conn is None:
                conn = bus_m.connect(str(_rs._pkg_attr("_db_path", _rs._db_path)()))
                mc = True
        if conn is None:
            return
        try:
            a_hash = _args_sha256(args_obj)
            bus_m.audit_append(
                conn, scope_id=scope_id, actor_session=session_id, role=role,
                event_type=event_type, tool_name=tool_name, args_sha256=a_hash,
                decision=decision, reason=str(reason or "")[:240],
            )
            if spike:
                bus_m.audit_append(
                    conn, scope_id=scope_id, actor_session=session_id, role=role,
                    event_type="possible_prompt_injection", tool_name=tool_name,
                    args_sha256=a_hash, decision="flag", reason=">=5 blocked tool calls in 60s",
                )
            conn.commit()
        finally:
            if tls_conn is None:
                _rs._close_conn(conn, force_close=mc)
    except Exception as exc:
        logger.debug("hermes-swarm audit_append fail-open: %s", exc)


def _match_tier3_label(cmd: str, *, base_cwd: str = "") -> str:
    if not cmd:
        return ""
    for label, pat in _TIER3_PATTERNS:
        if pat.search(cmd):
            return label
    if _TIER3_RESET_HARD_RE.search(cmd) and "swarm/" not in cmd.lower():
        return "git reset --hard"
    if _TIER3_CURL_MUT_RE.search(cmd) and not _TIER3_LOCALHOST_RE.search(cmd):
        return "external curl mutation"
    return ""


def _check_tier3_gate(
    conn: Any,
    session_id: str,
    coords: tuple[str, str] | None,
    scope_id: str,
    entry_checks: list[dict[str, Any]],
    *,
    role_profile: str = "",
) -> dict[str, Any] | None:
    bus_m = _rs._bus_mod()
    for e in entry_checks:
        if not e["is_shell"]:
            continue
        cmd = e["cmd"]
        label = _match_tier3_label(cmd)
        if not label:
            continue
        wn = e["name"]
        a_hash = _args_sha256(e["args_dict"])
        if hasattr(bus_m, "pending_action_list"):
            try:
                approved = bus_m.pending_action_list(conn, scope_id, status="approved")
                if any(str(row.get("args_sha256") or "") == a_hash for row in (approved or [])):
                    continue
            except Exception:
                pass
        if hasattr(bus_m, "approval_has_valid"):
            try:
                if bus_m.approval_has_valid(conn, scope_id, tool_name=wn, args_sha256=a_hash, consume=True):
                    _record_audit_event(
                        session_id, coords, event_type="tier3_approved_exec",
                        tool_name=wn, args_obj=e["args_dict"], decision="allow",
                        reason=f"Consumed approval for {label}", role=role_profile,
                    )
                    continue
            except Exception:
                pass
        is_overnight = False
        if hasattr(bus_m, "campaign_for_scope"):
            try:
                camp = bus_m.campaign_for_scope(conn, scope_id)
                if isinstance(camp, Mapping) and str(camp.get("mode") or "").lower() == "overnight" and str(camp.get("state") or "").lower() in ("active", "running"):
                    is_overnight = True
            except Exception:
                is_overnight = False
        if is_overnight:
            policy = str(_rs.get_runtime_config().get("tier3_overnight_policy", "queue") or "queue").lower()
            if policy == "queue" and hasattr(bus_m, "pending_action_enqueue"):
                try:
                    bus_m.pending_action_enqueue(
                        conn,
                        scope_id,
                        actor_session=session_id,
                        tool_name=wn,
                        args_json=json.dumps(e["args_dict"], sort_keys=True, default=str)[:4000],
                        args_sha256=a_hash,
                        tier=3,
                        reason=f"Tier-3 {label}",
                    )
                    conn.commit()
                except Exception:
                    pass
                return _block_pre_tool_call(
                    session_id,
                    coords,
                    wn,
                    f"[swarm] Tier-3 action '{label}' queued in Morning Approval Queue (sha256={a_hash[:12]}).",
                    role=role_profile,
                )
            return _block_pre_tool_call(
                session_id,
                coords,
                wn,
                f"[swarm] Tier-3 action '{label}' blocked under overnight policy (sha256={a_hash[:12]}).",
                role=role_profile,
            )
        _record_audit_event(
            session_id,
            coords,
            event_type="tier3_approve",
            tool_name=wn,
            args_obj=e["args_dict"],
            decision="approve",
            reason=f"Tier-3 {label}",
            role=role_profile,
        )
        return {
            "action": "approve",
            "message": f"[swarm] Tier-3 irreversible/external action '{label}' requires parameter-bound approval.",
            "rule_key": f"swarm:tier3:{a_hash[:16]}",
        }
    return None


def _oracle_protected_paths(scope: Mapping[str, Any] | None) -> list[str]:
    paths: list[str] = ["oracles/"]
    if not isinstance(scope, Mapping):
        return paths
    for field in ("oracle_manifest_json", "vision_anchor_json"):
        raw = scope.get(field)
        manifest: Any = {}
        if isinstance(raw, str) and raw.strip():
            try:
                manifest = json.loads(raw)
            except Exception:
                manifest = {}
        elif isinstance(raw, Mapping):
            manifest = raw
        if isinstance(manifest, Mapping):
            for key in ("protected_paths", "oracle_paths", "paths", "acceptance_tests", "protected_tests"):
                vals = manifest.get(key)
                if isinstance(vals, (list, tuple)):
                    for v in vals:
                        sv = str(v or "").strip()
                        if sv and sv not in paths:
                            paths.append(sv)
                elif isinstance(vals, str) and vals.strip() and vals.strip() not in paths:
                    paths.append(vals.strip())
    return paths


def _has_approved_oracle_amendment(conn: Any, scope_id: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM reviews WHERE scope_id=? AND status='approved' AND LOWER(COALESCE(kind,''))='oracle_amendment' LIMIT 1",
            (scope_id,),
        ).fetchone()
        if row is not None:
            return True
    except Exception:
        pass
    try:
        row2 = conn.execute(
            "SELECT 1 FROM messages WHERE scope_id=? AND kind='decision' AND body LIKE '%oracle_amendment%' LIMIT 1",
            (scope_id,),
        ).fetchone()
        return row2 is not None
    except Exception:
        return False


def _oracle_tamper_reason(
    conn: Any,
    scope: Mapping[str, Any] | None,
    scope_id: str,
    wn: str,
    args_dict: Mapping[str, Any],
    targets: list[str],
    *,
    is_mut_shell: bool,
    base_cwd: str = "",
    project_root: str = "",
    target_cwd: str = "",
) -> str | None:
    if not _rs.get_runtime_config().get("oracle_anti_tamper", True):
        return None
    prot = _oracle_protected_paths(scope)
    matched_targets = [
        t for t in targets
        if any(_ig._matches_allowed_target(t, pat, base_cwd, project_root, target_cwd=target_cwd) for pat in prot)
        or "oracles/" in t.replace("\\", "/").lower()
    ]
    if not matched_targets:
        return None
    if _has_approved_oracle_amendment(conn, scope_id):
        return None
    if wn == "delete_file" or is_mut_shell:
        return (
            f"[swarm] Oracle custody guard: mutating/deleting oracle-protected path {matched_targets[0]!r} "
            "is blocked without an approved `oracle_amendment` review."
        )
    if wn in ("edit_file", "patch", "str_replace", "multi_edit", "apply_patch"):
        old_s = str(args_dict.get("target") or args_dict.get("old_string") or args_dict.get("old_str") or "")
        new_s = str(args_dict.get("replacement") or args_dict.get("new_string") or args_dict.get("new_str") or args_dict.get("patch") or args_dict.get("diff") or "")
        if wn in ("patch", "apply_patch") and not old_s and new_s:
            removed_asserts = sum(1 for ln in new_s.splitlines() if ln.startswith("-") and not ln.startswith("---") and _ORACLE_ASSERT_RE.search(ln))
            added_asserts = sum(1 for ln in new_s.splitlines() if ln.startswith("+") and not ln.startswith("+++") and _ORACLE_ASSERT_RE.search(ln))
            added_skips = sum(1 for ln in new_s.splitlines() if ln.startswith("+") and not ln.startswith("+++") and _ORACLE_SKIP_RE.search(ln))
            if added_asserts < removed_asserts or added_skips > 0:
                return (
                    f"[swarm] Oracle custody guard: weakening assertions or adding skip markers in {matched_targets[0]!r} "
                    "is blocked without an approved `oracle_amendment` review."
                )
        else:
            old_c = len(_ORACLE_ASSERT_RE.findall(old_s))
            new_c = len(_ORACLE_ASSERT_RE.findall(new_s))
            if new_c < old_c or (_ORACLE_SKIP_RE.search(new_s) and not _ORACLE_SKIP_RE.search(old_s)):
                return (
                    f"[swarm] Oracle custody guard: weakening assertions or adding skip markers in {matched_targets[0]!r} "
                    "is blocked without an approved `oracle_amendment` review."
                )
    if wn in ("write_file", "create_file"):
        new_c_txt = str(args_dict.get("content") or "")
        if _ORACLE_SKIP_RE.search(new_c_txt):
            return (
                f"[swarm] Oracle custody guard: adding skip markers in {matched_targets[0]!r} "
                "is blocked without an approved `oracle_amendment` review."
            )
        t0 = Path(_ig._from_msys_drive_path(matched_targets[0]))
        if not t0.is_absolute() and (target_cwd or base_cwd or project_root):
            t0 = Path(_ig._from_msys_drive_path(target_cwd or base_cwd or project_root)) / t0
        try:
            if t0.is_file():
                prev_txt = t0.read_text(encoding="utf-8", errors="replace")
                if len(_ORACLE_ASSERT_RE.findall(new_c_txt)) < len(_ORACLE_ASSERT_RE.findall(prev_txt)):
                    return (
                        f"[swarm] Oracle custody guard: deleting assertions in {matched_targets[0]!r} "
                        "is blocked without an approved `oracle_amendment` review."
                    )
        except Exception:
            pass
    return None


def _block_pre_tool_call(
    session_id: str,
    coords: tuple[str, str] | None,
    tool_name: str,
    message: str,
    *,
    role: str = "",
) -> dict[str, str]:
    """Reset any 'running' activity to 'thinking' before returning a pre_tool_call block."""
    if session_id:
        eff_coords = coords or _rs._resolve_swarm_coords(session_id)
        if eff_coords is None:
            try:
                _c, _mc = _rs._open_unpooled(session_id)
                if _c is not None:
                    try:
                        _sc = _rs._resolve_scope_for_session(_c, session_id, prefer_owned=False)
                        if _sc:
                            eff_coords = (_sc, _sc)
                    finally:
                        _rs._close_conn(_c, force_close=_mc)
            except Exception:
                pass
        if eff_coords is not None:
            _rs._set_live_activity(
                session_id,
                kind="thinking",
                label="Thinking…",
                tool=tool_name,
                root_swarm_id=eff_coords[0],
                scope_id=eff_coords[1],
            )
            _record_audit_event(
                session_id,
                eff_coords,
                event_type="gate_block",
                tool_name=tool_name,
                decision="block",
                reason=message,
                role=role,
            )
    return {"action": "block", "message": message}


# ── Budget & Span Folding (CS-2: no global middlewares) ───────────────────────


def _check_budget_and_record_span(
    sid: str,
    coords: tuple[str, str] | None,
    *,
    hook_point: str,
    elapsed_s: float | None = None,
    had_err: bool = False,
) -> str | None:
    """Run blast-radius budget check (pre) or usage+span record (post) for active swarm sessions only."""
    if not coords or not sid:
        return None
    scope_id = str(coords[1] or coords[0] or "").strip()
    if not scope_id:
        return None
    bus_m = _rs._bus_mod()
    if not hasattr(bus_m, "record_usage_and_check_budget"):
        return None
    rc = _rs.get_runtime_config()
    emit_spans = bool(rc.get("enable_flamegraph_spans", True))
    try:
        conn, must_close = _rs._open_unpooled(sid, scope_id=scope_id)
        if conn is None:
            return None
        try:
            if elapsed_s is None:
                bud = bus_m.record_usage_and_check_budget(conn, scope_id)
                if isinstance(bud, Mapping) and bud.get("status") == "freeze_100":
                    if hasattr(bus_m, "campaign_for_scope") and hasattr(bus_m, "campaign_update"):
                        camp = bus_m.campaign_for_scope(conn, scope_id)
                        if isinstance(camp, Mapping) and camp.get("campaign_id"):
                            bus_m.campaign_update(conn, str(camp["campaign_id"]), state="paused")
                    conn.commit()
                    return "[swarm] Blast-radius budget cap (100%) reached; campaign paused."
            else:
                bud = bus_m.record_usage_and_check_budget(
                    conn, scope_id, wall_seconds=max(0.0, elapsed_s), tool_errors=1 if had_err else 0
                )
                if isinstance(bud, Mapping) and bud.get("status") == "warn_80":
                    logger.warning("hermes-swarm scope %s reached 80%% blast-radius budget warning", scope_id)
                if emit_spans and hasattr(bus_m, "event_append"):
                    bus_m.event_append(
                        conn, scope_id, event_type=f"span.{hook_point}", actor=sid,
                        payload={"duration_ms": round(max(0.0, elapsed_s) * 1000.0, 2), "error": had_err},
                    )
                conn.commit()
        finally:
            _rs._close_conn(conn, force_close=must_close)
    except Exception as exc:
        logger.debug("hermes-swarm budget/span fail-open (%s): %s", hook_point, exc)
    return None


def _make_budget_and_span_middleware(hook_point: str):
    """Kept for backwards-compatible direct imports; no longer registered globally on cold sessions."""
    def middleware(*args: Any, **kwargs: Any) -> Any:
        next_fn = None
        next_from_kw = False
        payload: Any = kwargs
        if len(args) >= 2 and callable(args[1]):
            payload, next_fn = args[0], args[1]
        elif len(args) >= 1 and callable(args[0]):
            next_fn = args[0]
            payload = args[1] if len(args) >= 2 else kwargs
        elif callable(kwargs.get("next_call")):
            next_fn = kwargs["next_call"]
            next_from_kw = True
        elif callable(kwargs.get("next_fn")):
            next_fn = kwargs["next_fn"]
            next_from_kw = True

        sid = str((payload.get("session_id") if isinstance(payload, Mapping) else "") or kwargs.get("session_id") or "").strip()
        coords = _rs._resolve_swarm_coords(sid) if sid else None
        t0 = time.monotonic()
        had_err = False
        freeze_msg = _check_budget_and_record_span(sid, coords, hook_point=hook_point)
        if freeze_msg:
            if hook_point == "llm_execution":
                raise RuntimeError(freeze_msg)
            return {"action": "block", "message": freeze_msg}
        try:
            if callable(next_fn):
                if next_from_kw or (args and callable(args[0])):
                    return next_fn()
                return next_fn(payload)
            return None
        except Exception:
            had_err = True
            raise
        finally:
            if coords and not freeze_msg:
                _check_budget_and_record_span(sid, coords, hook_point=hook_point, elapsed_s=time.monotonic() - t0, had_err=had_err)

    return middleware


# ── Pre-Tool Call Gate (B1-SEC fixed: no early return after role repair) ───────


def _on_pre_tool_call(
    *,
    tool_name: str = "",
    args: Any = None,
    session_id: str = "",
    tool_call_id: Any = "",
    **_: Any,
) -> dict[str, Any] | None:
    """Repair malformed tool_call envelopes, enforce circuit breaker, budget, Primary guard, write policy, and claims."""
    try:
        repaired: dict[str, Any] | None = None
        if tool_name == "tool_call" and isinstance(args, Mapping):
            repaired = _maybe_repair_tool_call_envelope(args, session_id=session_id)
        pending_modify = repaired
        eff_args = repaired if repaired is not None else args
        tcid = str(tool_call_id or "").strip()
        u_name, u_args = _unwrap_tool_call(tool_name, eff_args)
        if tool_name == "tool_call" and tcid and u_name:
            _rs._remember_tool_call_inner(session_id, tcid, u_name)

        eff_tool = u_name or tool_name
        wrapped_calls = _iter_wrapped_tool_calls(tool_name, eff_args)

        def _allow_or_modify() -> dict[str, Any] | None:
            return {"action": "modify", "args": pending_modify} if pending_modify is not None else None

        coords = _rs._resolve_swarm_coords(session_id) if session_id else None
        is_swarm = coords is not None
        if is_swarm or _rs._is_opted_in_ram(session_id):
            _rs._record_session_key_binding(session_id)
            if is_swarm and session_id:
                _rs._mark_recent_swarm_session(session_id)
            if session_id and any(wn in _rs._HIVE_TOOL_NAMES for wn, _ in wrapped_calls):
                _rs._clear_non_swarm_seen(session_id)

        if is_swarm and session_id and tool_name:
            with _rs._SPAN_TIMING_LOCK:
                _rs._TOOL_START_TS[(session_id, tcid)] = time.monotonic()
                if len(_rs._TOOL_START_TS) > _rs._TERMINAL_CAP:
                    _rs._TOOL_START_TS.popitem(last=False)
            if all(wn not in ("hive_post", "hive_escalate", "hive_scope") for wn, _ in wrapped_calls):
                freeze_msg = _check_budget_and_record_span(session_id, coords, hook_point="tool_execution")
                if freeze_msg:
                    return _block_pre_tool_call(session_id, coords, eff_tool, freeze_msg)
            for wn, wa in wrapped_calls:
                if wn == "browser_exec" or wn.startswith("browser_"):
                    _rs._record_scope_browser_urls(coords[1], eff_args, wa)
            ak, label, detail, legacy_kind = classify_tool_activity(
                tool_name, eff_args, role_profile=_rs._get_session_role_profile(session_id),
            )
            _rs.touch_live_activity(
                session_id, activity_kind=ak, kind=legacy_kind, label=label, detail=detail,
                tool=eff_tool, root_swarm_id=coords[0], scope_id=coords[1], keep_since_ts=False, min_interval_s=0.0,
            )
            if _rs._mark_tool_call_counted(session_id, tcid):
                _rs._telemetry_bump_tool_call(session_id, tool_kind=ak)

        # 1. In-RAM Loop-Entropy Circuit Breaker
        if (
            is_swarm and session_id and tool_name
            and tool_name not in ("hive_post", "hive_escalate")
            and all(wn not in ("hive_post", "hive_escalate") for wn, _ in wrapped_calls)
        ):
            canon_hint = _rs._tip_alias_get(session_id) or session_id
            ah = _args_hash(eff_args)
            breaker_candidates: list[tuple[str, str]] = [(tool_name, ah)]
            for wn, wa in wrapped_calls:
                if wn and wn != tool_name:
                    breaker_candidates.append((wn, _args_hash(wa)))
            for b_tool, b_ah in breaker_candidates:
                streak = max(_failure_streak_get(canon_hint, b_tool, b_ah), _failure_streak_get(session_id, b_tool, b_ah))
                if streak >= _rs.CIRCUIT_BREAKER_THRESHOLD:
                    return _block_pre_tool_call(
                        session_id, coords, b_tool,
                        f"[swarm] `{b_tool}` failed {streak} consecutive times with identical arguments. "
                        "Try a different approach, or raise the blocker via `hive_post(message=..., decision=True)`.",
                    )
                c_cnt, c_snip = _consec_err_get(canon_hint, b_tool)
                s_cnt, s_snip = _consec_err_get(session_id, b_tool) if canon_hint != session_id else (0, "")
                err_streak = max(c_cnt, s_cnt)
                err_snip = c_snip if c_cnt >= s_cnt else s_snip
                if err_streak >= _rs.CIRCUIT_BREAKER_THRESHOLD:
                    hint = f" ({err_snip})" if err_snip else ""
                    return _block_pre_tool_call(
                        session_id, coords, b_tool,
                        f"[swarm] `{b_tool}` repeated the same normalized error {err_streak} consecutive times{hint}. "
                        "Switch strategy, inspect the root cause, or escalate via `hive_post(message=..., decision=True)`.",
                    )

        # 1b. B1-SEC: Role-as-Tool Interceptor — rewrite in-place and ALWAYS continue through all downstream gates!
        if (
            not _rs._is_opted_out_ram(session_id)
            and not _rs._is_turn_status_only(session_id)
            and (_rs._get_activation_mode() != "slash_only" or _rs._is_slash_or_skill_opted_in(session_id) or is_swarm)
        ):
            bad_role_raw, canon_role = _find_role_as_tool_name(
                tool_name, eff_args, active_swarm=(is_swarm or _rs._is_opted_in_ram(session_id)),
            )
            if bad_role_raw:
                repaired_spawn = (
                    _repair_role_as_spawn_calls(wrapped_calls, active_swarm=(is_swarm or _rs._is_opted_in_ram(session_id)))
                    if tool_name == "tool_call"
                    else None
                )
                if repaired_spawn is not None:
                    base = dict(eff_args) if isinstance(eff_args, Mapping) else {}
                    base["calls"] = repaired_spawn
                    for flat_k in ("name", "tool", "tool_name", "function", "arguments", "args", "params"):
                        base.pop(flat_k, None)
                    pending_modify = base
                    eff_args = base
                    wrapped_calls = _iter_wrapped_tool_calls("tool_call", eff_args)
                    u_name, u_args = _unwrap_tool_call("tool_call", eff_args)
                    eff_tool = u_name or "tool_call"
                else:
                    return _block_pre_tool_call(
                        session_id, coords, eff_tool,
                        f"[swarm] '{bad_role_raw}' is a teammate role, not a Hermes tool name. "
                        f"Spawn teammates with hive_spawn(name='{bad_role_raw}', role='{canon_role}', brief='...').",
                    )

        # 2. Layer-3 Opt-In Gate across ALL wrapped calls (hive_scope(open) / hive_spawn)
        for w_name, w_args in wrapped_calls:
            if w_name in ("hive_scope", "hive_spawn"):
                act = str(w_args.get("action") or "").strip().lower()
                if (w_name == "hive_scope" and act == "open") or w_name == "hive_spawn":
                    if w_name == "hive_scope" and act == "open":
                        _rs._maybe_refresh_config(force=True)
                    allowed, reason = _rs.is_swarm_opt_in_allowed(session_id, w_args)
                    if not allowed:
                        return _block_pre_tool_call(session_id, coords, w_name, reason)

        # 2b. Unconditional DB tamper + swarm-bus isolation + global memory + installed runtime + skill_manage protection
        saw_dev_skill_prot = False
        for w_name, w_args in wrapped_calls:
            if w_name.startswith("hive_") or w_name == "tool_call":
                continue
            w_write = w_name in _rs.WRITE_TOOLS
            w_shell = w_name in _rs._SHELL_TOOLS
            w_exec = w_name == "execute_code"
            w_cmd = _ig._terminal_command(w_args) if w_shell else ""
            w_targets = _ig._write_targets(w_name, w_args) if w_write else []
            if (w_shell and _ig._is_bus_tamper(w_cmd, is_exec_code=w_exec)) or (w_write and _ig._is_bus_db_write_targets(w_targets)):
                return _block_pre_tool_call(
                    session_id, coords, w_name,
                    "[swarm] Direct mutation of swarm_bus.db or internal bus write APIs is "
                    "blocked for all sessions (including Primary). Use `hive_scope`, `hive_spawn`, "
                    "`hive_post`, or `hive_submit` instead.",
                )
            storage_err = _ig._swarm_storage_access_block_reason(
                w_name, w_args, w_args, is_write_tool=w_write, is_shell=w_shell, is_exec_code=w_exec, session_id=session_id,
            )
            if storage_err:
                return _block_pre_tool_call(session_id, coords, w_name, storage_err)
            if _ig._is_memory_tool_swarm_pollution(
                w_name, w_args, is_write_tool=w_write, is_shell=w_shell, is_exec_code=w_exec, write_targets=w_targets, shell_cmd=w_cmd,
            ):
                return _block_pre_tool_call(session_id, coords, w_name, _rs._MEMORY_SWARM_BLOCK_MSG)
            if _ig._is_skill_manage_protected(w_name, w_args):
                return _block_pre_tool_call(
                    session_id, coords, w_name,
                    "[swarm] Modifying bundled `swarm` or `swarm-cooperation` skills via `skill_manage` "
                    "is blocked across all sessions. Plugin updates belong in source control.",
                )
            if (
                (w_write and (_ig._is_installed_plugin_targets(w_targets) or _ig._is_installed_swarm_skill_targets(w_targets)))
                or (w_shell and (_ig._is_installed_plugin_shell_tamper(w_cmd, w_args, is_exec_code=w_exec) or _ig._is_installed_swarm_skill_shell_tamper(w_cmd, w_args, is_exec_code=w_exec)))
            ):
                return _block_pre_tool_call(
                    session_id, coords, w_name,
                    "[swarm] Live-editing installed `plugins/hermes-swarm`, `desktop-plugins/hermes-swarm`, "
                    "or `$HERMES_HOME/skills/swarm*` files is blocked across all sessions.",
                )
            if (w_write and _ig._is_swarm_skill_write_targets(w_targets)) or (w_shell and _ig._is_swarm_skill_shell_tamper(w_cmd, w_args, is_exec_code=w_exec)):
                saw_dev_skill_prot = True

        if saw_dev_skill_prot and _rs._has_open_or_recent_swarm_ro(session_id):
            return _block_pre_tool_call(
                session_id, coords, eff_tool,
                "[swarm] Modifying bundled `swarm` or `swarm-cooperation` skills is blocked while a swarm scope is active or recently closed.",
            )

        if tool_name == "tool_call" and (is_swarm or _rs._is_opted_in_ram(session_id)) and _is_empty_tool_call_payload(eff_args):
            return _block_pre_tool_call(
                session_id, coords, eff_tool,
                "[swarm] Empty or incomplete `tool_call` arguments (likely truncated). "
                "Invoke the target tool directly by name or provide valid JSON like "
                "`{'calls': [{'name': 'hive_post', 'arguments': {'to': 'coordinator', 'message': '...'}}]}`.",
            )

        if all(wn.startswith("hive_") for wn, _ in wrapped_calls):
            return _allow_or_modify()

        if tool_name == "tool_call" and eff_tool == "tool_call" and len(wrapped_calls) == 1:
            return _allow_or_modify()

        entry_checks: list[dict[str, Any]] = []
        for wn, wa in wrapped_calls:
            if not wn or wn.startswith("hive_") or wn == "tool_call":
                continue
            w_args_d = _rs._args_dict(wa) if (wn != tool_name or isinstance(wa, Mapping)) else _rs._args_dict(eff_args)
            w_shell = wn in _rs._SHELL_TOOLS
            w_exec = wn == "execute_code"
            w_shell_args = w_args_d if (wn != tool_name and w_args_d) else eff_args
            w_cmd = _ig._terminal_command(w_shell_args) if w_shell else ""
            w_mut_shell = _ig._is_mutating_execute_code(w_shell_args) if w_exec else (w_shell and _ig._is_mutating_terminal(w_shell_args))
            entry_checks.append(
                {
                    "name": wn, "args": wa, "args_dict": w_args_d, "shell_args": w_shell_args, "cmd": w_cmd,
                    "is_delegate": wn == "delegate_task", "is_write": wn in _rs.WRITE_TOOLS,
                    "is_shell": w_shell, "is_exec": w_exec, "is_mut_shell": w_mut_shell,
                    "is_browser": wn == "browser_exec" or wn.startswith("browser_"),
                    "is_primary_qa_shell": w_shell and _ig._is_primary_disallowed_shell(w_cmd, w_shell_args),
                }
            )

        any_delegate = any(e["is_delegate"] for e in entry_checks)
        any_write = any(e["is_write"] for e in entry_checks)
        any_mut_shell = any(e["is_mut_shell"] for e in entry_checks)
        any_browser = any(e["is_browser"] for e in entry_checks)
        any_primary_qa_shell = any(e["is_primary_qa_shell"] for e in entry_checks)
        any_exec = any(e["is_exec"] for e in entry_checks)
        any_tier3 = any(e["is_shell"] and bool(_match_tier3_label(e["cmd"])) for e in entry_checks)
        saw_primary_disallowed = any(_ig._is_primary_disallowed_action(wn, wa) for wn, wa in wrapped_calls)

        if not session_id:
            return _allow_or_modify()

        if not is_swarm:
            if saw_primary_disallowed and not _rs._is_opted_out_ram(session_id) and not _rs._is_turn_status_only(session_id):
                if _rs._is_user_armed(session_id):
                    return _block_pre_tool_call(session_id, coords, eff_tool, _rs._SWARM_DISCOVERY_BLOCK_MSG)
            return _allow_or_modify()

        if entry_checks and all(_ig._is_active_vault_read(e["name"], e["args_dict"], coords, session_id=session_id) for e in entry_checks):
            return _allow_or_modify()

        if not (saw_primary_disallowed or any_delegate or any_write or any_mut_shell or any_browser or any_primary_qa_shell or any_exec or any_tier3):
            return _allow_or_modify()

        conn, must_close = _rs._open_unpooled(session_id)
        if conn is None:
            return _allow_or_modify()
        prev_tls_conn = getattr(_ACTIVE_HOOK_TLS, "conn", None)
        _ACTIVE_HOOK_TLS.conn = conn
        try:
            scope_id = _rs._resolve_scope_for_session(conn, session_id, prefer_owned=any_delegate)
            if not scope_id:
                return _allow_or_modify()
            scope = _rs._scope_get(conn, scope_id)
            root_id = str((scope or {}).get("root_swarm_id") or scope_id)
            _rs._session_coords_set(session_id, root_id, scope_id)
            if scope and (str(scope.get("state") or "open") in ("closing", "closed", "cancelled", "suspended") or scope.get("closed_ts") or _rs.is_scope_suspended(scope)):
                return _allow_or_modify()

            member = _rs._roster_row(conn, scope_id, session_id)
            canon_sid = str((member or {}).get("child_session") or session_id)
            _rs._session_coords_set(canon_sid, root_id, scope_id)
            step = _rs._step_for_session(conn, scope_id, canon_sid)
            role_profile = str((member or {}).get("role_profile") or (step or {}).get("role_profile") or "").strip().lower()
            if role_profile:
                _rs._record_session_role_profile(canon_sid, role_profile)
                if session_id != canon_sid:
                    _rs._record_session_role_profile(session_id, role_profile)
            is_owner = bool(scope and str(scope.get("owner_session") or "") in (session_id, canon_sid) and not member and not step)

            # 3. delegate_task -> atomic tree budget ceiling + member ban + Vision-Only Primary ban
            if any_delegate:
                budget = _rs._bus_mod().budget_check(conn, root_id, scope_id)
                if isinstance(budget, Mapping) and (not budget.get("ok", True) or budget.get("allowed") is False):
                    live = budget.get("tree_live", budget.get("live", "?"))
                    cap = budget.get("tree_cap", budget.get("max_members", budget.get("cap", "?")))
                    return _block_pre_tool_call(
                        session_id, coords, "delegate_task",
                        f"[swarm] Team member limit reached ({live}/{cap} active members). "
                        "Retire finished teammates with `hive_scope(action='retire', target='@name')` "
                        "or wait for active work to finish before spawning another teammate.",
                    )
                if member is not None:
                    m_canon_role = _policies.resolve_role_profile(role_profile).name if role_profile else ""
                    if _policies.is_coordinator_role(m_canon_role):
                        deleg_msg = f"[swarm] Role '{role_profile or 'coordinator'}' should spawn teammates with `hive_spawn` rather than calling `delegate_task` inside an active swarm."
                    else:
                        deleg_msg = "[swarm] Swarm teammates cannot call `delegate_task`; coordinate with peers or request extra lanes from `@coordinator` via `hive_post(to='@coordinator', message=...)`."
                    return _block_pre_tool_call(session_id, coords, "delegate_task", deleg_msg)
                if is_owner and _rs._is_explicit_swarm_scope(conn, scope):
                    return _block_pre_tool_call(session_id, coords, "delegate_task", _rs._PRIMARY_SPAWN_COORD_BLOCK_MSG)
                if not (any_write or any_mut_shell or any_exec or any_browser or any_primary_qa_shell):
                    return _allow_or_modify()

            # 3b. Tier-3 gate
            tier3_res = _check_tier3_gate(conn, session_id, coords, scope_id, entry_checks, role_profile=role_profile)
            if tier3_res is not None:
                return tier3_res

            # 3c. Active explicit root swarm: Vision-Only Primary
            if is_owner:
                if _rs._is_explicit_swarm_scope(conn, scope) and (
                    saw_primary_disallowed or any_write or any_exec or any_mut_shell or any_browser or any_primary_qa_shell
                ):
                    has_coord = (
                        conn.execute(
                            "SELECT 1 FROM roster WHERE scope_id=? AND state!='retired' AND LOWER(role_profile) IN ('coordinator','lead') LIMIT 1",
                            (scope_id,),
                        ).fetchone() is not None
                    )
                    return _block_pre_tool_call(
                        session_id, coords, eff_tool,
                        _rs._PRIMARY_VISION_BLOCK_MSG if has_coord else _rs._PRIMARY_SPAWN_COORD_BLOCK_MSG,
                    )
                return _allow_or_modify()

            # 4. Table-driven policies.resolve_effective_capabilities / resolve_effective_write_policy
            if role_profile:
                profile = _policies.resolve_role_profile(role_profile)
                canon_role = profile.name
                allowed_paths = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member)
                read_only_flag = _rs._step_or_roster_read_only(step, member)
                project_root = _ig._project_root_for_step(scope, step)
                wt_raw = str((member or {}).get("worktree_path") or "").strip()
                res_caps_fn = getattr(_policies, "resolve_effective_capabilities", None)
                if callable(res_caps_fn):
                    eff = res_caps_fn(
                        profile,
                        allowed_paths=allowed_paths or None,
                        read_only=read_only_flag,
                        worktree_path=wt_raw,
                        project_roots=(project_root,) if project_root else None,
                    )
                else:
                    eff = _policies.resolve_effective_write_policy(profile, allowed_paths=allowed_paths or None, read_only=read_only_flag)
                scratch_dir = _rs._step_scratch_dir(step, eff.write_paths)
                own_scratch_dirs = _ig._caller_own_scratch_dirs(canon_sid, coords, step, member, write_paths=eff.write_paths)
                allow_scratch_only = (
                    not _policies.is_coordinator_role(canon_role)
                    and bool(getattr(profile, "allow_scratch_write", False) or profile.allow_write_by_default or canon_role in ("verifier", "critic", "auditor", "breaker"))
                    and (not allowed_paths or eff.can_write)
                )
                restricted_paths = tuple(eff.write_paths) not in ((), ("**",), ("*",), ("./**",))
                is_clamped = bool(getattr(eff, "clamped", False) or (_policies.is_coordinator_role(canon_role) and not eff.read_only and restricted_paths))
                for e in entry_checks:
                    wn = e["name"]
                    if role_profile in ("coordinator", "lead") and e["is_shell"] and _ig._is_coordinator_sleep_poll(e["cmd"]):
                        return _block_pre_tool_call(
                            session_id, coords, wn,
                            "[swarm] Avoid sleep-polling loops in the terminal. End your turn cleanly — "
                            "your session pauses automatically and wakes when a teammate posts or submits.",
                        )
                    if not (e["is_write"] or e["is_mut_shell"] or e["is_exec"]):
                        continue
                    base_cwd = _ig._session_or_process_cwd(e["args_dict"]) or _ig._session_or_process_cwd(eff_args)
                    eff_cwd = _ig._extract_shell_cd(e["cmd"], base_cwd=base_cwd, project_root=project_root, scratch_dir=scratch_dir) or base_cwd
                    cd_target = eff_cwd if eff_cwd != base_cwd else ""
                    targets = _ig._mut_target_paths(wn, e["shell_args"] if e["is_shell"] else e["args_dict"], is_write_tool=e["is_write"], is_exec_code=e["is_exec"], scratch_dir=scratch_dir)
                    for tgt in targets:
                        unsafe_msg = _ig._has_unsafe_target_path(tgt, worktree_root=wt_raw)
                        if unsafe_msg:
                            return _block_pre_tool_call(session_id, coords, wn, unsafe_msg)
                    if allow_scratch_only and _ig._entry_is_scratch_confined(
                        wn, e["shell_args"] if e["is_shell"] else e["args_dict"], own_scratch_dirs,
                        is_write=e["is_write"], is_shell=e["is_shell"], is_exec=e["is_exec"],
                        scratch_dir=scratch_dir, base_cwd=base_cwd, target_cwd=cd_target, project_root=project_root, target_list=targets,
                        allow_safe_tmp=not bool(wt_raw),
                    ):
                        continue
                    if wt_raw and (e["is_write"] or e["is_mut_shell"] or e["is_exec"]):
                        wt_dirs = _ig._realpath_variants(Path(_ig._from_msys_drive_path(wt_raw)))
                        allowed_wt_dirs = [*wt_dirs, *own_scratch_dirs]
                        if not targets:
                            cwd_to_check = eff_cwd or base_cwd
                            cwd_in_wt = bool(
                                e["is_shell"] and not e["is_exec"] and cwd_to_check
                                and any(cv == d or cv.is_relative_to(d) for cv in _ig._realpath_variants(Path(_ig._from_msys_drive_path(cwd_to_check))) for d in allowed_wt_dirs)
                            )
                            if not cwd_in_wt:
                                return _block_pre_tool_call(session_id, coords, wn, f"[swarm] Worker is worktree-isolated ({wt_raw!r}); could not verify target path for `{wn}`.")
                        for target in targets:
                            if not _ig._is_target_in_dirs(target, allowed_wt_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=cd_target, worktree_root=wt_raw):
                                return _block_pre_tool_call(session_id, coords, wn, f"[swarm] Worker is worktree-isolated: path {target!r} is outside assigned worktree {wt_raw!r} and own scratch.")
                    if canon_role in _ORACLE_BUILDER_ROLES and targets:
                        oracle_err = _oracle_tamper_reason(
                            conn, scope, scope_id, wn, e["args_dict"], targets,
                            is_mut_shell=e["is_mut_shell"], base_cwd=base_cwd, project_root=project_root, target_cwd=cd_target,
                        )
                        if oracle_err:
                            return _block_pre_tool_call(session_id, coords, wn, oracle_err)
                    if e["is_write"] and not eff.can_write:
                        return _block_pre_tool_call(
                            session_id, coords, wn,
                            f"[swarm] Role '{role_profile}' cannot run `{wn}` under its current read-only / path policy. "
                            "Share findings via `hive_post` or `hive_submit`, or request writable paths via `hive_post(message=..., decision=True)`.",
                        )
                    if e["is_mut_shell"] and not eff.can_mutating_shell:
                        if role_profile in ("coordinator", "lead") or _policies.is_coordinator_role(canon_role):
                            mut_msg = f"[swarm] Role '{role_profile}' stays out of implementation/mutating commands. Use read-only commands, or delegate mutating build/test commands to a specialist via `hive_spawn` / `hive_post`."
                        else:
                            mut_msg = f"[swarm] Role '{role_profile}' cannot run mutating shell commands here. Use read-only commands, or ask `@coordinator` via `hive_post(message=..., decision=True)`."
                        return _block_pre_tool_call(session_id, coords, wn, mut_msg)
                    if restricted_paths and (e["is_write"] or ((is_clamped or e["is_exec"]) and e["is_mut_shell"])) and not targets:
                        return _block_pre_tool_call(
                            session_id, coords, wn,
                            f"[swarm] Could not verify target write path(s) for `{wn}` under restricted paths {list(eff.write_paths)} for role '{role_profile}'.",
                        )
                    if targets and restricted_paths:
                        eff_pats = list(eff.write_paths)
                        eff_root = project_root
                        if wt_raw:
                            wt_p = Path(_ig._from_msys_drive_path(wt_raw))
                            pr_roots = [r for r in (project_root, str((scope or {}).get("scope_path") or "").strip(), base_cwd) if r]
                            try:
                                git_ptr = wt_p / ".git"
                                if git_ptr.is_file():
                                    gline = git_ptr.read_text(encoding="utf-8", errors="replace").strip()
                                    if gline.lower().startswith("gitdir:"):
                                        gdir = Path(_ig._from_msys_drive_path(gline.split(":", 1)[1].strip()))
                                        if not gdir.is_absolute():
                                            gdir = (wt_p / gdir).resolve()
                                        if gdir.parent.name == "worktrees" and gdir.parent.parent.name == ".git":
                                            pr_roots.append(str(gdir.parent.parent.parent))
                            except Exception:
                                pass
                            pr_vars = [pv for r in pr_roots for pv in _ig._realpath_variants(Path(_ig._from_msys_drive_path(r)))]
                            eff_pats = []
                            for pat in eff.write_paths:
                                sp = str(pat or "").strip()
                                if not sp:
                                    continue
                                pp = Path(_ig._from_msys_drive_path(sp))
                                rel_found = None
                                if pp.is_absolute() and pr_vars:
                                    for pv in _ig._realpath_variants(pp):
                                        for prv in pr_vars:
                                            if pv == prv or pv.is_relative_to(prv):
                                                rel_found = pv.relative_to(prv)
                                                break
                                        if rel_found is not None:
                                            break
                                if rel_found is not None:
                                    eff_pats.append((wt_p / rel_found).as_posix())
                                else:
                                    eff_pats.append(sp)
                            eff_root = wt_raw
                        for target in targets:
                            if not any(_ig._matches_allowed_target(target, pat, base_cwd, eff_root, target_cwd=cd_target) for pat in eff_pats):
                                return _block_pre_tool_call(
                                    session_id, coords, wn,
                                    f"[swarm] Path {target!r} is outside assigned writable paths {list(eff.write_paths)} for role '{role_profile}'.",
                                )

            # 5. Claims gate
            mode = "warn" if (not _rs._CLAIMS_ENFORCE_OVERRIDE and str((scope or {}).get("tier") or "B").upper() == "A") else (_rs._CLAIMS_ENFORCE_OVERRIDE or "refuse")
            with _rs._CONFIG_LOCK:
                ov = _rs._CLAIMS_ENFORCE_OVERRIDE
            if ov in ("off", "warn", "refuse"):
                mode = ov
            if mode == "off":
                return _allow_or_modify()
            items_scratch = _rs._step_scratch_dir(step, _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member))
            items: list[str] = []
            for e in entry_checks:
                if not (e["is_write"] or e["is_mut_shell"] or e["is_exec"]):
                    continue
                items.extend(_ig._mut_target_paths(e["name"], e["shell_args"] if e["is_shell"] else e["args_dict"], is_write_tool=e["is_write"], is_exec_code=e["is_exec"], scratch_dir=items_scratch))
            items = list(dict.fromkeys(items))
            if not items:
                return _allow_or_modify()
            bus_m = _rs._bus_mod()
            conflict_fn = getattr(bus_m, "claim_conflicts_prefix", None) or getattr(bus_m, "claim_conflicts", None)
            if not callable(conflict_fn):
                return _allow_or_modify()
            conflicts = conflict_fn(conn, scope_id, canon_sid, items)
            if conflicts and mode == "refuse":
                first = conflicts[0]
                holder = first.get("holder_label") or _rs._short_id(str(first.get("holder_session") or first.get("holder") or ""))
                expires_in = first.get("expires_in", "?")
                return _block_pre_tool_call(
                    session_id, coords, eff_tool,
                    f"[swarm] Claim conflict on {first.get('item')!r}: held by {holder} ({expires_in}s left). "
                    "Coordinate via hive_post or wait for release before editing.",
                )
            return _allow_or_modify()
        finally:
            _ACTIVE_HOOK_TLS.conn = prev_tls_conn
            _rs._close_conn(conn, force_close=must_close)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm pre_tool_call error (fail-open): %s", exc)
        return None


# ── Terminal Capture & Post-Tool Hooks ───────────────────────────────────────


def _on_transform_terminal_output(
    *,
    command: str = "",
    output: str = "",
    returncode: int | None = 0,
    task_id: str = "",
    env_type: str = "",
    tool_call_id: Any = "",
    **_: Any,
) -> str | None:
    if returncode is None:
        return None
    try:
        _terminal_capture(task_id, str(tool_call_id or ""), command, int(returncode))
    except Exception as exc:
        logger.warning("hermes-swarm transform_terminal_output capture failed: %s", exc)
    return None


def _extract_terminal_exit_code(result: Any, status: str = "") -> int | None:
    if isinstance(result, Mapping):
        for k in ("exit_code", "returncode", "return_code", "code"):
            val = result.get(k)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
    elif isinstance(result, str) and result.lstrip().startswith("{"):
        try:
            parsed = json.loads(result)
            if isinstance(parsed, Mapping):
                for k in ("exit_code", "returncode", "return_code", "code"):
                    val = parsed.get(k)
                    if isinstance(val, int) and not isinstance(val, bool):
                        return val
        except Exception:
            pass
    if str(status or "").lower() in ("error", "failed", "failure"):
        return 1
    return None


def _is_non_evidence_shell_cmd(cmd: str) -> bool:
    text = str(cmd or "").strip()
    if not text:
        return True
    first_seg = re.split(r"(?:&&|\|\||[;|\n])", text, maxsplit=1)[0].strip()
    toks = first_seg.split()
    if not toks:
        return True
    verb = toks[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb)
    if verb in _NON_EVIDENCE_SHELL_VERBS:
        return True
    if verb == "git" and len(toks) > 1 and toks[1].lower() in ("status", "diff", "log", "show", "branch", "rev-parse"):
        return True
    return False


def _result_is_error(tool_name: str, result: Any, status: str, term_rc: int | None) -> bool:
    if term_rc is not None and term_rc != 0:
        return True
    if str(status or "").lower() in ("error", "failed", "failure"):
        return True
    if isinstance(result, Mapping):
        if result.get("ok") is False or result.get("error"):
            return True
    elif isinstance(result, str):
        s = result.lstrip()
        if s.startswith("{"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, Mapping) and (parsed.get("ok") is False or parsed.get("error")):
                    return True
            except Exception:
                pass
        low = s[:120].lower()
        if low.startswith(("error:", "failed:", "exception:")) and tool_name in _rs.WRITE_TOOLS:
            return True
    return False


def _on_post_tool_call(
    *,
    tool_name: str = "",
    args: Any = None,
    result: Any = None,
    task_id: str = "",
    session_id: str = "",
    tool_call_id: Any = "",
    status: str = "",
    **kwargs: Any,
) -> None:
    try:
        tcid = str(tool_call_id or "").strip()
        if tool_name == "tool_call":
            raw_entries = _iter_wrapped_tool_calls(tool_name, args)
            if len(raw_entries) == 1 and raw_entries[0][0] == "tool_call":
                inner = _rs._take_tool_call_inner(session_id, tcid) if (session_id and tcid) else ""
                if inner:
                    raw_entries = [(inner, raw_entries[0][1])]
            elif session_id and tcid:
                _rs._take_tool_call_inner(session_id, tcid)
        else:
            if session_id and tcid:
                _rs._take_tool_call_inner(session_id, tcid)
            raw_entries = [(tool_name, args)]

        entry_meta: list[dict[str, Any]] = []
        for en, ea in raw_entries:
            e_name = en or tool_name
            e_args = ea if (tool_name == "tool_call" and e_name != "tool_call") else (ea if ea is not None else args)
            e_term = e_name == "terminal"
            e_write = e_name in _rs.WRITE_TOOLS
            e_shell = e_name in _rs._SHELL_TOOLS
            e_exec = e_name == "execute_code"
            e_mut_term = _ig._is_mutating_execute_code(e_args) if e_exec else (e_shell and _ig._is_mutating_terminal(e_args))
            e_cmd = ""
            e_rc: int | None = None
            if e_term:
                raw_cmd = _ig._terminal_command(e_args)
                taken = _terminal_take(task_id, tcid, raw_cmd)
                if taken is not None:
                    e_cmd, e_rc = taken
                else:
                    e_cmd = raw_cmd
                    e_rc = _extract_terminal_exit_code(result, status)
            entry_meta.append(
                {
                    "name": e_name, "args": e_args, "is_term": e_term, "is_write": e_write,
                    "is_shell": e_shell, "is_exec": e_exec, "is_mut_term": e_mut_term,
                    "cmd": e_cmd, "term_rc": e_rc,
                }
            )

        primary = entry_meta[-1] if entry_meta else {
            "name": tool_name, "args": args, "is_term": tool_name == "terminal",
            "is_write": tool_name in _rs.WRITE_TOOLS, "is_shell": tool_name in _rs._SHELL_TOOLS,
            "is_exec": tool_name == "execute_code", "is_mut_term": False, "cmd": "", "term_rc": None,
        }
        resolved_tool = primary["name"]
        eff_args = primary["args"]
        coords = _rs._resolve_swarm_coords(session_id) if session_id else None
        is_swarm = coords is not None

        if is_swarm and session_id and resolved_tool:
            _rs._mark_recent_swarm_session(session_id)
            for em in entry_meta:
                if em["name"] == "browser_exec" or em["name"].startswith("browser_"):
                    _rs._record_scope_browser_urls(coords[1], em["args"], result)
            canon_hint = _rs._tip_alias_get(session_id) or session_id
            failed = any(_result_is_error(em["name"], result, status, em["term_rc"]) for em in entry_meta)
            with _rs._SPAN_TIMING_LOCK:
                t0 = _rs._TOOL_START_TS.pop((session_id, tcid), None)
            if t0 is not None:
                _check_budget_and_record_span(session_id, coords, hook_point="tool_execution", elapsed_s=time.monotonic() - t0, had_err=failed)
            if failed:
                err_snip = _rs._flat(_extract_error_text(result), 80)
                _rs.touch_live_activity(
                    session_id, activity_kind="blocked", kind="thinking", label=f"{resolved_tool} failed",
                    detail=err_snip or f"{resolved_tool} failed", tool=resolved_tool,
                    root_swarm_id=coords[0], scope_id=coords[1], keep_since_ts=False, min_interval_s=0.0, ok=False,
                )
                if _rs._mark_tool_error_counted(session_id, tcid):
                    _rs._telemetry_bump_tool_error(session_id)
            else:
                _rs.touch_live_activity(
                    session_id, activity_kind="thinking", kind="thinking", label="Thinking…",
                    detail="Processing tool result", tool=resolved_tool,
                    root_swarm_id=coords[0], scope_id=coords[1], keep_since_ts=False, min_interval_s=0.0, ok=True,
                )
            _failure_streak_update(canon_hint, resolved_tool, _args_hash(eff_args), failed)
            if any(em["name"] in ("hive_post", "hive_escalate") or (em["is_write"] and not failed) for em in entry_meta):
                _consec_err_clear_session(canon_hint, session_id)
            else:
                _consec_err_update(canon_hint, resolved_tool, result, failed, args=eff_args)

        if session_id:
            for em in entry_meta:
                em_name = em["name"]
                em_args = em["args"]
                em_rc = em["term_rc"]
                act_arg = str(_rs._args_dict(em_args).get("action") or "").strip().lower()
                if em_name in ("hive_scope", "hive_spawn"):
                    _rs._clear_non_swarm_seen(session_id)
                    res_map = _parse_json_mapping(result)
                    if isinstance(res_map, Mapping) and res_map.get("ok") is True:
                        if (em_name == "hive_scope" and act_arg == "open") or em_name == "hive_spawn":
                            sc_id = str(res_map.get("scope_id") or "").strip()
                            r_id = str(res_map.get("root_swarm_id") or "").strip() or sc_id
                            if sc_id:
                                _rs.mark_swarm_opt_in(session_id, user_armed=True)
                                _rs._clear_swarm_discovery(session_id)
                                _rs._session_coords_set(session_id, r_id, sc_id)
                                _rs._record_session_key_binding(session_id)
                                _rs._mark_recent_swarm_session(session_id)
                                _rs._ensure_watchdog_started(_rs.get_plugin_ctx())
                                coords = (r_id, sc_id)
                                is_swarm = True
                        elif em_name == "hive_scope" and act_arg == "cancel":
                            target_arg = str(_rs._args_dict(em_args).get("target") or "").strip().lstrip("@*")
                            if target_arg.lower() in ("", "scope", "all"):
                                _rs.mark_swarm_opt_out(session_id)
                            _rs._mark_recent_swarm_session(session_id)
                        elif em_name == "hive_scope" and act_arg == "close":
                            _rs._clear_swarm_discovery(session_id)
                            _rs._mark_recent_swarm_session(session_id)
                        elif em_name == "hive_scope" and act_arg in ("suspend", "resume"):
                            sc_id = str(res_map.get("scope_id") or (coords[1] if coords else "")).strip()
                            if sc_id:
                                _rs.set_scope_suspended(sc_id, act_arg == "suspend")
                elif (
                    em_name in _rs._DISCOVERY_TOOL_NAMES
                    and str(kwargs.get("platform") or "").strip().lower() != "subagent"
                    and not is_swarm
                    and not _rs._is_opted_out_ram(session_id)
                    and not _rs._is_turn_status_only(session_id)
                    and (_rs._get_activation_mode() != "slash_only" or _rs._is_slash_or_skill_opted_in(session_id))
                    and not _result_is_error(em_name, result, status, em_rc)
                    and _ig._detect_swarm_discovery_target(em_name, em_args)
                ):
                    _rs.mark_swarm_discovery(session_id)
                    if not _rs._is_user_armed(session_id):
                        _rs._role_hint_put(session_id, _rs._SWARM_DISCOVERY_HINT)
                elif (tool_name == "tool_call" or em_name == "tool_call") and not _rs._is_opted_out_ram(session_id):
                    if _result_is_error(em_name, result, status, em_rc):
                        bad_role_raw, canon_role = _find_role_as_tool_name(tool_name, args, active_swarm=(is_swarm or _rs._is_opted_in_ram(session_id)))
                        if bad_role_raw:
                            _rs._role_hint_put(
                                session_id,
                                f"[swarm] '{bad_role_raw}' is a teammate role, not a Hermes tool name. "
                                f"Spawn teammates with hive_spawn(name='{bad_role_raw}', role='{canon_role}', brief='...').",
                            )
                if em["is_write"] and _result_is_error(em_name, result, status, em_rc):
                    err_txt = _extract_error_text(result)
                    if _is_stale_write_lockout_result(result, err_txt):
                        target_p = str(_rs._args_dict(em_args).get("path") or _rs._args_dict(em_args).get("file_path") or "").strip() or _extract_lockout_path(err_txt) or "that file"
                        _rs._role_hint_put(
                            session_id,
                            f"[swarm] write_file hit a Windows read-tracking lockout on '{target_p}'. "
                            "Do NOT re-read or rm the file — use patch(path=..., old_string=..., new_string=...) to update existing files cleanly.",
                        )

        mut_or_term_entries = [em for em in entry_meta if (em["is_term"] or em["is_write"] or em["is_mut_term"])]
        if not session_id or not is_swarm or not mut_or_term_entries:
            return

        for em in mut_or_term_entries:
            if em["is_write"] or em["is_mut_term"]:
                _invalidate_git_sha_cache(_ig._cwd_for_args(em["args"]))

        conn, must_close = _rs._open_unpooled(session_id)
        if conn is None:
            return
        try:
            scope_id = _rs._resolve_scope_for_session(conn, session_id)
            if not scope_id:
                return
            sc_obj = _rs._scope_get(conn, scope_id)
            root_id = str((sc_obj or {}).get("root_swarm_id") or scope_id)
            member = _rs._roster_row(conn, scope_id, session_id)
            canon_sid = str((member or {}).get("child_session") or session_id)
            _rs._session_coords_set(canon_sid, root_id, scope_id)
            if session_id != canon_sid:
                _rs._session_coords_set(session_id, root_id, scope_id)
            if member is not None:
                _rs._touch_roster_debounced(conn, scope_id, canon_sid)
            step = _rs._step_for_session(conn, scope_id, canon_sid)
            if step is None and member is None:
                return

            step_id = int(step["step_id"]) if step is not None else 0
            attempt = _rs._effective_turn_epoch(member, step)
            post_project_root = _ig._project_root_for_step(sc_obj, step)
            post_allowed = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member)
            post_scratch = _rs._step_scratch_dir(step, post_allowed)
            post_scratch_dirs = _ig._caller_own_scratch_dirs(canon_sid, coords, step, member, write_paths=post_allowed)
            for em in mut_or_term_entries:
                em_cwd = _ig._cwd_for_args(em["args"])
                if em["is_mut_term"]:
                    _rs._turn_mut_mark(canon_sid, em_cwd)
                if em["is_write"] or em["is_mut_term"]:
                    mut_targets = _ig._mut_target_paths(em["name"], em["args"], is_write_tool=em["is_write"], is_exec_code=em["is_exec"], scratch_dir=post_scratch)
                    is_pure_doc_edit = (
                        (em["is_write"] or (em["is_shell"] and not em["is_exec"] and not _ig._shell_has_compound_mutation(em["args"])))
                        and bool(mut_targets) and all(_ig._is_pure_doc_path(p) for p in mut_targets)
                    )
                    em_cmd = _ig._terminal_command(em["args"]) if em["is_shell"] else ""
                    em_eff_cwd = _ig._extract_shell_cd(em_cmd, base_cwd=em_cwd, project_root=post_project_root, scratch_dir=post_scratch) or em_cwd
                    em_cd_t = em_eff_cwd if em_eff_cwd != em_cwd else ""
                    is_own_scratch_edit = _ig._entry_is_scratch_confined(
                        em["name"], em["args"], post_scratch_dirs, is_write=em["is_write"], is_shell=em["is_shell"],
                        is_exec=em["is_exec"], scratch_dir=post_scratch, base_cwd=em_cwd, target_cwd=em_cd_t,
                        project_root=post_project_root, target_list=mut_targets,
                    )
                    if not (is_pure_doc_edit or is_own_scratch_edit):
                        inv_fn = getattr(_rs._bus_mod(), "evidence_invalidate", None)
                        if callable(inv_fn):
                            inv_name = os.path.basename(str(mut_targets[0]).replace("\\", "/").rstrip("/"))[:120] if mut_targets else ""
                            inv_tag = f"file:{inv_name}" if inv_name else ""
                            inv_kwargs: dict[str, Any] = {"force": True}
                            try:
                                inv_params = inspect.signature(inv_fn).parameters
                                if "invalidating_file" in inv_params and inv_name:
                                    inv_kwargs["invalidating_file"] = inv_name
                                elif "invalidated_by" in inv_params and inv_name:
                                    inv_kwargs["invalidated_by"] = inv_name
                                elif "reason" in inv_params and inv_name:
                                    inv_kwargs["reason"] = f"edited {inv_name}"
                            except Exception:
                                pass
                            inv_fn(conn, scope_id, step_id, attempt, inv_tag, **inv_kwargs)
                    continue

                tree_sha = _compute_git_tree_sha(em_cwd)
                if em["is_term"] and not _ig._is_spoof_command(em["cmd"]) and not _is_non_evidence_shell_cmd(em["cmd"]):
                    ev_fn = getattr(_rs._bus_mod(), "evidence_record", None)
                    if callable(ev_fn):
                        rc = int(em["term_rc"] if em["term_rc"] is not None else 0)
                        try:
                            ev_fn(conn, scope_id, step_id, attempt, canon_sid, em["cmd"], rc, tree_sha)
                        except Exception as exc:
                            logger.warning("evidence_record buffered after error: %s", exc)
                            _buffer_pending_evidence(
                                canon_sid,
                                {
                                    "scope_id": scope_id, "step_id": step_id, "attempt": attempt,
                                    "session_id": canon_sid, "command": em["cmd"], "returncode": rc, "git_tree_sha": tree_sha,
                                },
                            )
        finally:
            _rs._close_conn(conn, force_close=must_close)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm post_tool_call error (fail-open): %s", exc)


# ── Pre-Verify Gate (C4-REG fixed: SQLite bus state + per-turn LRU) ──────────


def _norm_cmd_str(text: Any) -> str:
    return " ".join(re.sub(r"""["'`]""", "", str(text or "")).split())


def _cwd_for_changed_paths(changed_paths: list[str] | None, *session_ids: str) -> str:
    if not changed_paths:
        mut_cwd = _rs._turn_mut_cwd(*session_ids)
        if mut_cwd:
            return mut_cwd
    cwd = _ig._cwd_for_args({})
    if cwd:
        return cwd
    for raw in changed_paths or []:
        p = Path(str(raw))
        if p.is_absolute() and p.parent.exists():
            return str(p.parent)
    return _rs._turn_mut_cwd(*session_ids)


def _has_valid_current_evidence(
    conn: Any,
    scope_id: str,
    step_id: int,
    attempt: int,
    cur_sha: str,
    required_cmd: str = "",
) -> bool:
    need_norm = _norm_cmd_str(required_cmd)
    rows = conn.execute(
        "SELECT git_tree_sha, meta_json FROM artifacts "
        "WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence' ORDER BY id DESC",
        (scope_id, int(step_id), max(1, int(attempt or 1))),
    ).fetchall()
    for r in rows:
        raw_meta = r["meta_json"] if isinstance(r, Mapping) or hasattr(r, "keys") else r[1]
        raw_sha = r["git_tree_sha"] if isinstance(r, Mapping) or hasattr(r, "keys") else r[0]
        try:
            meta = json.loads(raw_meta or "{}") if isinstance(raw_meta, str) else (raw_meta or {})
        except Exception:
            meta = {}
        if meta.get("valid") is False or int(meta.get("returncode", -1)) != 0:
            continue
        if need_norm and need_norm not in _norm_cmd_str(meta.get("command") or ""):
            continue
        if cur_sha and str(raw_sha or "").strip() != cur_sha:
            continue
        return True
    return False


def _has_current_turn_delta(
    conn: Any,
    scope_id: str,
    step_id: int,
    attempt: int,
    cur_sha: str,
    turn_floor_ts: float = 0.0,
) -> bool:
    row = conn.execute(
        "SELECT git_tree_sha, created_ts FROM artifacts "
        "WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence' ORDER BY id DESC LIMIT 1",
        (scope_id, int(step_id), max(1, int(attempt or 1))),
    ).fetchone()
    if row is None:
        return False
    raw_sha = row["git_tree_sha"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[0]
    created_ts = float((row["created_ts"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[1]) or 0.0)
    if cur_sha and str(raw_sha or "").strip() and str(raw_sha or "").strip() != cur_sha:
        return False
    if turn_floor_ts > 0.0 and created_ts <= turn_floor_ts:
        return False
    return True


def _has_open_need_decision(conn: Any, scope_id: str, canon_sid: str, session_id: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM messages WHERE scope_id=? AND kind='need_decision' "
            "AND sender_session IN (?, ?) AND (resolved_ts IS NULL OR resolved_ts=0) LIMIT 1",
            (scope_id, canon_sid, session_id),
        ).fetchone()
        return row is not None
    except Exception:
        return False


def _on_pre_verify(
    *,
    session_id: str = "",
    platform: str = "",
    model: str = "",
    coding: bool = False,
    attempt: int = 0,
    final_response: str = "",
    changed_paths: list[str] | None = None,
    **kwargs: Any,
) -> dict[str, str] | None:
    """Require valid current-tree verification evidence and hive_submit on mutating turns (SQLite-backed, per-turn LRU)."""
    if not session_id:
        return None
    canon_hint = _rs._tip_alias_get(session_id)
    if not changed_paths and not _rs._turn_mut_has(session_id, canon_hint):
        return None
    if _rs._is_default_open() and _rs._resolve_swarm_coords(session_id) is None and (not canon_hint or _rs._resolve_swarm_coords(canon_hint) is None):
        db_file = _rs._resolve_hook_db_path(session_id) or ""
        if not db_file or _rs._db_missing_for_default_open(db_file) or not _rs._has_open_scopes_ro(db_file):
            return None
    conn, must_close = _rs._open_unpooled(session_id)
    if conn is None:
        return None
    try:
        scope_id = _rs._resolve_scope_for_session(conn, session_id)
        if not scope_id:
            return None
        member = _rs._roster_row(conn, scope_id, session_id)
        canon_sid = str((member or {}).get("child_session") or session_id)
        if not changed_paths and not _rs._turn_mut_has(canon_sid, session_id):
            return None
        step = _rs._step_for_session(conn, scope_id, canon_sid)
        if step is None and member is None:
            return None

        # C4-REG: check SQLite bus state (waiting/blocked/open escalation/need_decision) instead of prose substrings
        if step is not None:
            st_status = str(step.get("status") or "").strip().lower()
            if st_status in ("waiting", "blocked") or _step_has_open_escalation(step):
                return None
        if _has_open_need_decision(conn, scope_id, canon_sid, session_id):
            return None

        role_profile = str((step or {}).get("role_profile") or (member or {}).get("role_profile") or "").strip().lower()
        if not role_profile:
            return None
        profile = _policies.resolve_role_profile(role_profile)
        if profile.can_manage:
            return None
        allowed_paths = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member)
        read_only_flag = _rs._step_or_roster_read_only(step, member)
        eff = _policies.resolve_effective_write_policy(profile, allowed_paths=allowed_paths or None, read_only=read_only_flag)
        if not eff.can_write and not profile.requires_evidence_by_default:
            return None

        cwd = _cwd_for_changed_paths(changed_paths, canon_sid, session_id)
        cur_sha = _compute_git_tree_sha(cwd)
        step_active = step is not None and str(step.get("status") or "") == "active"
        turn_epoch = _rs._effective_turn_epoch(member, step)
        step_req_cmd = _rs._step_acceptance_cmd(step)
        req_cmd = step_req_cmd if step_active else ""
        needs_ev = bool(profile.requires_evidence_by_default or step_req_cmd)

        if not needs_ev:
            ev_ok = True
        elif step_active:
            ev_ok = _has_valid_current_evidence(conn, scope_id, int(step["step_id"]), turn_epoch, cur_sha, required_cmd=req_cmd)
            gate_fn = getattr(_rs._bus_mod(), "gate_eval", None)
            if ev_ok and callable(gate_fn):
                gate = gate_fn(conn, scope_id, int(step["step_id"]))
                if isinstance(gate, Mapping) and not gate.get("evidence_ok", gate.get("ok", True)):
                    ev_ok = False
        else:
            ev_ok = _has_valid_current_evidence(conn, scope_id, int(step["step_id"]), turn_epoch, cur_sha) if step is not None else False
            if not ev_ok:
                ev_ok = _has_valid_current_evidence(conn, scope_id, 0, turn_epoch, cur_sha)
            if not ev_ok and step is not None:
                st_id = int(step["step_id"])
                st_att = max(1, int(step.get("attempt") or 1))
                pinned_ep, pinned_start = _rs._turn_epoch_pinned(canon_sid)
                if pinned_ep is not None and pinned_start is not None:
                    floor_ts = pinned_start
                else:
                    wake_n = int((member or {}).get("wake_count") or 0)
                    floor_ts = max(float((member or {}).get("last_turn_end_ts") or 0.0), float((member or {}).get("last_seen_ts") or 0.0) if wake_n > 0 else 0.0)
                if _has_current_turn_delta(conn, scope_id, st_id, st_att, cur_sha, floor_ts):
                    ev_ok = _has_valid_current_evidence(conn, scope_id, st_id, st_att, cur_sha, required_cmd=step_req_cmd)

        missing: list[str] = []
        if not ev_ok:
            missing.append("run verification checks after your latest edits")
        if step_active:
            if profile.can_judge:
                missing.append("call hive_submit(outcome='pass'|'fail'|'needs_info', summary=..., files=...)")
            else:
                missing.append("call hive_submit(outcome='done', summary=..., files=..., evidence=...)")
        if not missing:
            return None

        # Per-turn LRU: max 1 nudge per turn without killing verification on retries
        turn_key = str(kwargs.get("turn_id") or f"ep:{turn_epoch}:att:{int(attempt or 0)}")
        if _rs._nudged_turn_check_and_mark(canon_sid, turn_key):
            return None

        label = str((step or {}).get("name") or "").strip() or profile.name
        count = len(changed_paths) if changed_paths else 1
        return {
            "action": "continue",
            "message": f"[swarm] {label} modified {count} file(s) and cannot finish yet. Missing: {'; '.join(missing)}.",
        }
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm pre_verify error (fail-open): %s", exc)
        return None
    finally:
        _rs._close_conn(conn, force_close=must_close)


# ── Compaction Rearm, Notice Parsing & pre_llm_call (CS-2, A2-REG, G2) ───────


def _rearm_put(session: str, text: str) -> None:
    if not session or not text:
        return
    now = time.monotonic()
    with _rs._REARM_LOCK:
        if len(_rs._REARM) >= _rs.REARM_CAP:
            oldest = sorted(_rs._REARM.items(), key=lambda kv: kv[1][0])[: _rs.REARM_CAP // 4]
            for key, _ in oldest:
                _rs._REARM.pop(key, None)
        _rs._REARM[session] = (now, text[: _rs.REARM_MAX_CHARS])


def _rearm_take(session: str) -> str | None:
    if not session:
        return None
    with _rs._REARM_LOCK:
        item = _rs._REARM.pop(session, None)
    if not item:
        return None
    stamped, text = item
    if (time.monotonic() - stamped) > _rs.REARM_TTL_SECONDS:
        return None
    return text


def _mark_steer_seen_ram(session_id: str, msg_id: int) -> bool:
    key = (session_id, int(msg_id))
    now = time.monotonic()
    with _rs._SEEN_STEER_LOCK:
        if key in _rs._SEEN_STEERS:
            return False
        _rs._SEEN_STEERS[key] = now
        _rs._SEEN_STEERS.move_to_end(key)
        while len(_rs._SEEN_STEERS) > _rs._SEEN_STEER_CAP:
            _rs._SEEN_STEERS.popitem(last=False)
        return True


def _parse_swarm_notice_details(user_message: Any) -> tuple[str, int, int, bool, bool] | None:
    text = _rs._coerce_text(user_message, 2000).lstrip()
    if not text:
        return None
    m_kv = _SYSTEM_NOTE_SWARM_RE.match(text) or _SWARM_HTML_NOTICE_RE.match(text) or _SWARM_NOTICE_KV_RE.match(text)
    if m_kv:
        kv_str = m_kv.group(1)
        scope_id = ""
        msg_id = 0
        step_id = 0
        is_final = False
        for tok in kv_str.split():
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            v = v.strip().rstrip(",;)")
            if k == "scope":
                scope_id = v
            elif k in ("msg_id", "id") and v.isdigit():
                msg_id = int(v)
            elif k in ("step", "step_ready") and v.isdigit():
                step_id = int(v)
            elif k == "final" and v.lower() in ("1", "true", "yes"):
                is_final = True
        return scope_id, msg_id, step_id, True, is_final
    if not text.startswith("["):
        return None
    m_esc = _ESC_NOTICE_RE.match(text)
    if m_esc:
        return "", int(m_esc.group(2)), int(m_esc.group(1)), False, False
    m_snd = _SENDER_NOTICE_RE.match(text)
    if m_snd:
        return "", int(m_snd.group(1)), 0, False, False
    if _SCOPE_READY_RE.match(text):
        return "", 0, 0, False, False
    return None


def _parse_swarm_notice(user_message: Any) -> tuple[str, int, int, bool] | None:
    details = _parse_swarm_notice_details(user_message)
    return details[:4] if details is not None else None


def _has_final_notice_delivered(session_id: str, scope_id: str, msg_id: int) -> bool:
    if not session_id or not scope_id or msg_id <= 0:
        return False
    canon_hint = _rs._tip_alias_get(session_id) or session_id
    with _rs._SEEN_STEER_LOCK:
        return any(
            (sid, scope_id, int(msg_id)) in _rs._FINAL_NOTICES_DELIVERED
            for sid in dict.fromkeys((session_id, canon_hint))
            if sid
        )


def _mark_final_notice_delivered(session_id: str, scope_id: str, msg_id: int) -> None:
    if not session_id or not scope_id or msg_id <= 0:
        return
    canon_hint = _rs._tip_alias_get(session_id) or session_id
    now = time.monotonic()
    with _rs._SEEN_STEER_LOCK:
        for sid in dict.fromkeys((session_id, canon_hint)):
            if not sid:
                continue
            key = (sid, scope_id, int(msg_id))
            _rs._FINAL_NOTICES_DELIVERED[key] = now
            _rs._FINAL_NOTICES_DELIVERED.move_to_end(key)
        while len(_rs._FINAL_NOTICES_DELIVERED) > _rs._SEEN_STEER_CAP:
            _rs._FINAL_NOTICES_DELIVERED.popitem(last=False)


def _stale_notice_block_reason(conn: Any, session_id: str, user_message: Any) -> str | None:
    details = _parse_swarm_notice_details(user_message)
    if details is None:
        return None
    notice_scope, msg_id, step_id, is_structured, is_final = details
    raw_text = _rs._coerce_text(user_message, 2000).lstrip()
    rest_text = _SYSTEM_NOTE_SWARM_RE.sub("", raw_text, count=1).lstrip()
    rest_text = _SWARM_HTML_NOTICE_RE.sub("", rest_text, count=1).lstrip()
    rest_text = _SWARM_NOTICE_KV_RE.sub("", rest_text, count=1).lstrip()
    is_step_ready_notice = bool(re.search(r"\bstep_ready=\d+", raw_text[:240], re.IGNORECASE))
    is_escalation_notice = bool(
        re.search(r"\bkind=escalation\b", raw_text[:240], re.IGNORECASE)
        or _ESC_NOTICE_RE.match(rest_text)
        or rest_text.lower().startswith("[escalation ")
    )
    try:
        eff_scope = notice_scope or (_rs._resolve_scope_for_session(conn, session_id, prefer_owned=True) or "")
        if not eff_scope:
            return None
        sc = _rs._scope_get(conn, eff_scope)
        is_closed = bool(sc is not None and (str(sc.get("state") or "open") == "closed" or sc.get("closed_ts")))
        if is_closed and not is_final:
            return "Stale swarm notice ignored (scope closed or already resolved)."
        if is_closed and is_final and msg_id <= 0:
            return "Stale swarm notice ignored (scope closed or already resolved)."

        canon_hint = _rs._tip_alias_get(session_id) or session_id
        owner_last_read = 0
        if msg_id > 0:
            try:
                c_row = conn.execute(
                    "SELECT COALESCE(MAX(last_read), 0) AS lr FROM cursors WHERE scope_id=? AND child_session IN (?, ?)",
                    (eff_scope, session_id, canon_hint),
                ).fetchone()
                owner_last_read = int((c_row["lr"] if isinstance(c_row, Mapping) or hasattr(c_row, "keys") else c_row[0]) or 0) if c_row is not None else 0
            except Exception:
                owner_last_read = 0

            msg_row = None
            try:
                msg_row = conn.execute("SELECT id, resolved_ts, kind, resolved_by FROM messages WHERE scope_id=? AND id=? LIMIT 1", (eff_scope, msg_id)).fetchone()
                if msg_row is None:
                    msg_row = conn.execute("SELECT id, resolved_ts, kind, resolved_by FROM messages WHERE scope_id=? AND board_seq=? ORDER BY id DESC LIMIT 1", (eff_scope, msg_id)).fetchone()
            except Exception:
                try:
                    msg_row = conn.execute("SELECT id, resolved_ts, '' AS kind, '' AS resolved_by FROM messages WHERE scope_id=? AND id=? LIMIT 1", (eff_scope, msg_id)).fetchone()
                except Exception:
                    msg_row = None
            db_msg_id = msg_id
            if msg_row is not None:
                is_map = isinstance(msg_row, Mapping) or hasattr(msg_row, "keys")
                db_msg_id = int((msg_row["id"] if is_map else msg_row[0]) or 0) or msg_id
                resolved_ts = msg_row["resolved_ts"] if is_map else msg_row[1]
                msg_kind = str((msg_row["kind"] if is_map else msg_row[2]) or "").strip().lower()
                resolved_by = str((msg_row["resolved_by"] if is_map else msg_row[3]) or "").strip()
                if resolved_ts is not None and float(resolved_ts or 0.0) > 0.0:
                    if is_final or is_escalation_notice or msg_kind != "need_decision":
                        return "Stale swarm notice ignored (scope closed or already resolved)."
                    if resolved_by and resolved_by in (session_id, canon_hint):
                        return "Stale swarm notice ignored (scope closed or already resolved)."
                    if db_msg_id > 0 and owner_last_read >= db_msg_id:
                        return "Stale swarm notice ignored (scope closed or already resolved)."
            if is_closed and is_final:
                if (db_msg_id > 0 and owner_last_read >= db_msg_id) or _has_final_notice_delivered(session_id, eff_scope, db_msg_id):
                    return "Stale swarm notice ignored (scope closed or already resolved)."

        if step_id > 0 and is_step_ready_notice:
            sr_row = conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=? LIMIT 1", (eff_scope, step_id)).fetchone()
            if sr_row is not None:
                st_status = str((sr_row["status"] if isinstance(sr_row, Mapping) or hasattr(sr_row, "keys") else sr_row[0]) or "").strip().lower()
                if st_status in ("done", "cancelled", "failed"):
                    return "Stale swarm notice ignored (scope closed or already resolved)."

        if step_id > 0 and is_escalation_notice:
            st_row = conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=? LIMIT 1", (eff_scope, step_id)).fetchone()
            if st_row is not None:
                raw_esc = st_row["escalation_json"] if isinstance(st_row, Mapping) or hasattr(st_row, "keys") else st_row[0]
                if raw_esc:
                    try:
                        esc = json.loads(raw_esc) if isinstance(raw_esc, str) else raw_esc
                        if isinstance(esc, Mapping) and str(esc.get("state") or "") == "resolved":
                            return "Stale swarm notice ignored (scope closed or already resolved)."
                    except Exception:
                        pass
    except Exception as exc:
        logger.debug("stale notice check fail-open: %s", exc)
    return None


def _on_pre_llm_call(
    *,
    session_id: str = "",
    platform: str = "",
    **kwargs: Any,
) -> dict[str, str] | None:
    """KV-cache safe turn-start hook with O(1) RAM cold-session short-circuit."""
    if not session_id:
        return None
    try:
        rearmed = _rearm_take(session_id)
        role_hint = _rs._role_hint_take(session_id)
        is_subagent = str(platform or "").strip().lower() == "subagent"
        user_msg = kwargs.get("user_message")
        has_notice = _parse_swarm_notice(user_msg) is not None
        if is_subagent or "user_message" in kwargs:
            _rs._record_live_llm_session(session_id)

        # CS-2: O(1) RAM cold-session short-circuit before scanning hist[-120:] or stat'ing config.yaml
        if (
            not is_subagent
            and not rearmed
            and not role_hint
            and not has_notice
            and _rs._is_known_cold_session(session_id)
            and not _rs._is_opted_in_ram(session_id)
            and not _rs._is_discovery_locked(session_id)
            and not _rs._is_opted_out_ram(session_id)
            and not _rs._is_turn_status_only(session_id)
        ):
            u_txt = _extract_message_text(user_msg, 2048).lower()
            if "swarm" not in u_txt and "subagent" not in u_txt and "solo" not in u_txt and "team" not in u_txt:
                return None

        explicit_opt_in = False
        if not is_subagent and "user_message" in kwargs and not has_notice:
            hist = kwargs.get("conversation_history")
            if isinstance(hist, (list, tuple)) and not (_rs._is_opted_in_ram(session_id) or _rs._is_opted_out_ram(session_id)):
                for msg in hist[-120:]:
                    if isinstance(msg, Mapping) and str(msg.get("role") or "").lower() == "user":
                        h_txt = msg.get("content")
                        h_hard_out, _ = _classify_opt_out_message(h_txt)
                        if h_hard_out:
                            _rs.mark_swarm_opt_out(session_id)
                        elif _is_explicit_swarm_opt_in_message(h_txt):
                            _rs.mark_swarm_opt_in(session_id, slash_or_skill=_is_slash_or_skill_opt_in_message(h_txt), user_armed=True)
                            explicit_opt_in = True

            hard_opt_out, status_only = _classify_opt_out_message(user_msg)
            if hard_opt_out:
                _rs.mark_swarm_opt_out(session_id)
                _rs._mark_turn_status_only(session_id, status_only)
                explicit_opt_in = False
                role_hint = ""
            elif status_only:
                _rs._mark_turn_status_only(session_id, True)
                explicit_opt_in = False
            else:
                _rs._mark_turn_status_only(session_id, False)
                if _is_explicit_swarm_opt_in_message(user_msg):
                    was_armed = _rs._is_user_armed(session_id)
                    _rs.mark_swarm_opt_in(session_id, slash_or_skill=_is_slash_or_skill_opt_in_message(user_msg), user_armed=True)
                    explicit_opt_in = True
                    if not was_armed:
                        _rs._role_hint_put(session_id, _rs._SWARM_ARMED_HINT)
                    _maybe_title_composer_paste_session(session_id, user_msg)

        if not (
            rearmed
            or role_hint
            or has_notice
            or explicit_opt_in
            or _rs._is_opted_in_ram(session_id)
            or _rs._is_discovery_locked(session_id)
        ):
            if _rs._resolve_swarm_coords(session_id) is None:
                db_key = _rs._resolve_hook_db_path(session_id) or ""
                _rs._mark_known_cold_session(session_id, _rs._db_file_sig(db_key), db_key)
                return None

        # Only refresh config on active/armed sessions
        _rs._maybe_refresh_config()

        conn, must_close = _rs._open_unpooled(session_id)
        if conn is None:
            parts = [p for p in (role_hint, rearmed) if p]
            return {"context": "\n\n".join(parts)[: _rs.REARM_MAX_CHARS * 2]} if parts else None
        try:
            stale_reason = _stale_notice_block_reason(conn, session_id, user_msg)
            if stale_reason:
                _rs._clear_live_activity(session_id, reason="stale_notice")
                return {"action": "block", "message": stale_reason}
            if has_notice:
                notice_details = _parse_swarm_notice_details(user_msg)
                if notice_details and notice_details[4] and notice_details[1] > 0:
                    eff_sc = notice_details[0] or (_rs._resolve_scope_for_session(conn, session_id, prefer_owned=True) or "")
                    if eff_sc:
                        _mark_final_notice_delivered(session_id, eff_sc, notice_details[1])

            if not is_subagent:
                try:
                    owned = conn.execute("SELECT DISTINCT root_swarm_id FROM scopes WHERE owner_session=? AND state='open'", (session_id,)).fetchall()
                    if owned:
                        ld = _rs._loop_driver()
                        rem_fn = getattr(ld, "remember_scope_owner", None) if ld is not None else None
                        replay_fn = getattr(ld, "replay_pending_wakes", None) if ld is not None else None
                        for r in owned:
                            root_id = str(r[0] if not isinstance(r, Mapping) and not hasattr(r, "keys") else r["root_swarm_id"])
                            if callable(rem_fn):
                                rem_fn(root_id)
                            if callable(replay_fn):
                                now_m = time.monotonic()
                                with _rs._REPLAY_LOCK:
                                    last_try = float(_rs._REPLAY_COOLDOWN.get(root_id, 0.0))
                                    in_cooldown = last_try > 0.0 and (now_m - last_try) < _rs._REPLAY_COOLDOWN_SECONDS
                                if not in_cooldown:
                                    has_pending = (
                                        conn.execute(
                                            "SELECT 1 FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                                            "WHERE s.root_swarm_id=? AND s.state='open' AND r.state IN ('waiting','idle','sleeping') AND r.pending_wake=1 LIMIT 1",
                                            (root_id,),
                                        ).fetchone() is not None
                                    )
                                    if has_pending:
                                        with _rs._REPLAY_LOCK:
                                            _rs._REPLAY_COOLDOWN[root_id] = now_m
                                        try:
                                            params = inspect.signature(replay_fn).parameters
                                        except Exception:
                                            params = {}
                                        if "ctx" in params:
                                            replay_fn(conn, root_id, ctx=_rs.get_plugin_ctx())
                                        else:
                                            replay_fn(conn, root_id)
                except Exception as exc:
                    logger.debug("pre_llm_call root owner rebind/replay skipped: %s", exc)

            scope_id = _rs._resolve_scope_for_session(conn, session_id)
            scope = _rs._scope_get(conn, scope_id) if scope_id else None
            if scope_id and scope:
                root_id = str(scope.get("root_swarm_id") or scope_id)
                if str(scope.get("state") or "") == "open" and not scope.get("closed_ts") and _rs._is_explicit_swarm_scope(conn, scope):
                    _rs._session_coords_set(session_id, root_id, scope_id)
                    _rs._record_session_key_binding(session_id, str(kwargs.get("session_key") or ""))
                    _rs._mark_recent_swarm_session(session_id)
                    if not is_subagent:
                        _rs.mark_swarm_opt_in(session_id, user_armed=True)
                    _rs._set_live_activity(session_id, kind="thinking", label="Thinking…", tool="", root_swarm_id=root_id, scope_id=scope_id)
                    try:
                        ld_rt = _rs._loop_driver()
                        if not bool(getattr(ld_rt, "_SHUTTING_DOWN", False)):
                            wd = _rs._watchdog()
                            ensure_fn = getattr(wd, "ensure_started", None) if wd is not None else None
                            if callable(ensure_fn):
                                ensure_fn(_rs.get_plugin_ctx())
                    except Exception:
                        pass

            steer_line = ""
            if scope_id and not (scope and (str(scope.get("state") or "open") == "closed" or scope.get("closed_ts"))):
                member = _rs._roster_row(conn, scope_id, session_id)
                canon_sid = str((member or {}).get("child_session") or session_id)
                if member is not None:
                    root_id = str((scope or {}).get("root_swarm_id") or scope_id)
                    _rs._session_coords_set(canon_sid, root_id, scope_id)
                    if session_id != canon_sid:
                        _rs._session_coords_set(session_id, root_id, scope_id)
                    _rs._record_session_key_binding(canon_sid, str(kwargs.get("session_key") or ""))
                row = conn.execute(
                    "SELECT id, sender_name, sender_session, body FROM messages "
                    "WHERE scope_id=? AND kind='steer' AND to_session IN (?, ?) "
                    "AND (steer_delivered_ts IS NULL OR steer_delivered_ts=0) ORDER BY id ASC LIMIT 1",
                    (scope_id, canon_sid, session_id),
                ).fetchone()
                if row is not None:
                    msg_id = int(row["id"])
                    if _mark_steer_seen_ram(canon_sid, msg_id):
                        sender = _rs._flat(row["sender_name"] or _rs._short_id(str(row["sender_session"] or "")), 80)
                        order = _rs._flat(row["body"], 1600)
                        steer_line = f'{_rs.DATA_PREFIX} Update from {sender}: "{order}"'

            dyn_reminder = ""
            if not is_subagent:
                with _rs._OPT_IN_LOCK:
                    sticky_val = _rs._STICKY_PROMPT_MODE.get(session_id)
                    prev_dyn = _rs._DYN_REMINDER_SENT.get(session_id)
                if (
                    scope_id and scope and str(scope.get("state") or "") == "open"
                    and not scope.get("closed_ts") and not _rs.is_scope_suspended(scope)
                    and _rs._is_explicit_swarm_scope(conn, scope)
                ):
                    if sticky_val is False and prev_dyn != "open":
                        with _rs._OPT_IN_LOCK:
                            _rs._DYN_REMINDER_SENT[session_id] = "open"
                        dyn_reminder = _rs._DYNAMIC_SWARM_REMINDER
                else:
                    notice_det = _parse_swarm_notice_details(user_msg) if has_notice else None
                    is_final_wake = bool(notice_det and notice_det[4])
                    if is_final_wake and prev_dyn != "closed":
                        with _rs._OPT_IN_LOCK:
                            _rs._DYN_REMINDER_SENT[session_id] = "closed"
                        dyn_reminder = _rs._DYNAMIC_POST_CLOSE_REMINDER

            ctx_parts = [p for p in (role_hint, rearmed, dyn_reminder, steer_line[: _rs.REARM_MAX_CHARS] if steer_line else "") if p]
            if ctx_parts:
                combined = "\n\n".join(ctx_parts)
                return {"context": combined[: max(256, _rs.REARM_MAX_CHARS * 2)]}
            return None
        finally:
            _rs._close_conn(conn, force_close=must_close)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm pre_llm_call error (fail-open): %s", exc)
        return None


def _on_post_compaction(
    *,
    session_id: str = "",
    old_session_id: str = "",
    kind: Any = None,
    reason: Any = None,
    before_tokens: Any = None,
    after_tokens: Any = None,
    messages_removed: Any = None,
    **_: Any,
) -> None:
    try:
        targets = [sid for sid in (session_id, old_session_id) if sid]
        if not targets:
            return None
        conn, must_close = _rs._open_unpooled(session_id)
        if conn is None and old_session_id:
            conn, must_close = _rs._open_unpooled(old_session_id)
        if conn is None:
            return None
        try:
            bus_m = _rs._bus_mod()
            if old_session_id and session_id and old_session_id != session_id:
                tip_fn = getattr(bus_m, "roster_update_tip", None)
                if callable(tip_fn):
                    try:
                        tip_fn(conn, old_session_id, session_id, bump_compaction=True)
                    except Exception:
                        pass
                _rs._tip_alias_set(session_id, _rs._tip_alias_get(old_session_id) or old_session_id)
                if _rs._is_opted_in_ram(old_session_id):
                    _rs.mark_swarm_opt_in(session_id, slash_or_skill=_rs._is_slash_or_skill_opted_in(old_session_id), user_armed=True)
                with _rs._OPT_IN_LOCK:
                    if old_session_id in _rs._STICKY_PROMPT_MODE and session_id not in _rs._STICKY_PROMPT_MODE:
                        _rs._STICKY_PROMPT_MODE[session_id] = _rs._STICKY_PROMPT_MODE[old_session_id]
                        _rs._STICKY_PROMPT_MODE.move_to_end(session_id)
                        while len(_rs._STICKY_PROMPT_MODE) > _rs._TELEMETRY_CAP:
                            _rs._STICKY_PROMPT_MODE.popitem(last=False)

            for sid in dict.fromkeys(targets):
                scope_id = _rs._resolve_scope_for_session(conn, sid, prefer_owned=True)
                if not scope_id:
                    continue
                member = _rs._roster_row(conn, scope_id, sid)
                if member and member.get("child_session"):
                    _rs._tip_alias_set(sid, str(member["child_session"]))
                scope = _rs._scope_get(conn, scope_id)
                if not scope:
                    continue
                root_id = str(scope.get("root_swarm_id") or scope_id)
                _rs._session_coords_set(sid, root_id, scope_id)
                if old_session_id and session_id and old_session_id != session_id:
                    lin_reg = getattr(bus_m, "lineage_register", None)
                    if callable(lin_reg):
                        override = _rs._explicit_db_override()
                        base_db = override or str(_rs._pkg_attr("_db_path", _rs._db_path)())
                        root_owner = str(scope.get("owner_session") or old_session_id).strip()
                        lin_res = getattr(bus_m, "lineage_resolve", None)
                        if callable(lin_res):
                            for q_sid, q_sc in ((old_session_id, root_id), ("", root_id)):
                                try:
                                    prev_route = lin_res(q_sid, scope_id=q_sc, base_db_path=base_db)
                                    if prev_route and prev_route.get("root_owner_session"):
                                        root_owner = str(prev_route["root_owner_session"]).strip()
                                        break
                                except Exception:
                                    pass
                        try:
                            lin_reg(
                                session_id,
                                root_owner,
                                root_id,
                                scope_id,
                                tip_session_id=session_id,
                                db_path=override or None,
                                base_db_path=base_db,
                            )
                        except Exception:
                            pass
                if str(scope.get("state") or "") == "closed":
                    continue
                if not _rs._is_explicit_swarm_scope(conn, scope):
                    continue
                parts: list[str] = [f"swarm ({scope.get('state', 'open')})"]
                anchor_raw = scope.get("vision_anchor_json") or "{}"
                try:
                    anchor = json.loads(anchor_raw) if isinstance(anchor_raw, str) else (anchor_raw or {})
                except Exception:
                    anchor = {}
                goal = _rs._flat(anchor.get("goal") or anchor.get("objective") or "", 640)
                if goal:
                    parts.append(f"goal: {goal}")

                plan_raw = scope.get("plan_json") or "{}"
                try:
                    plan = json.loads(plan_raw) if isinstance(plan_raw, str) else (plan_raw or {})
                except Exception:
                    plan = {}
                if plan:
                    parts.append(f"plan: {_rs._flat(json.dumps(plan, separators=(',', ':')), 880)}")

                step_rows = conn.execute(
                    "SELECT name, status FROM steps "
                    "WHERE scope_id=? AND status IN ('active','waiting','pending') ORDER BY step_id ASC LIMIT 24",
                    (scope_id,),
                ).fetchall()
                if step_rows:
                    step_txt = ", ".join(
                        f"{_rs._flat(r['name'], 96)} ({r['status']})"
                        for r in step_rows
                    )
                    parts.append(f"tasks: {step_txt}")

                claim_rows = conn.execute(
                    "SELECT item, holder_session FROM claims WHERE scope_id=? AND expires_ts>? LIMIT 20",
                    (scope_id, time.time()),
                ).fetchall()
                if claim_rows:
                    c_txt = ", ".join(
                        f"{_rs._flat(r['item'], 128)}@{_rs._short_id(str(r['holder_session']), 6)}"
                        for r in claim_rows
                    )
                    parts.append(f"claims: {c_txt}")

                digest = f"{_rs.DATA_PREFIX} Context summary after compaction: " + " · ".join(parts)
                _rearm_put(sid, _rs._flat(digest, _rs.REARM_MAX_CHARS))
        finally:
            _rs._close_conn(conn, force_close=must_close)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm post_compaction failed: %s", exc)


# ── Lifecycle & API Observers ────────────────────────────────────────────────


def _on_pre_api_request(*, session_id: str = "", **_: Any) -> None:
    try:
        sid = str(session_id or "").strip()
        if not sid:
            return
        _rs._record_live_llm_session(sid)
        canon = _rs._tip_alias_get(sid) or sid
        coords = _rs._resolve_swarm_coords(canon) or _rs._resolve_swarm_coords(sid)
        if not coords:
            return
        with _rs._SPAN_TIMING_LOCK:
            _rs._API_START_TS[canon] = time.monotonic()
            if len(_rs._API_START_TS) > _rs._TELEMETRY_CAP:
                _rs._API_START_TS.popitem(last=False)
        _check_budget_and_record_span(canon, coords, hook_point="llm_execution")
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


def _on_post_llm_call(*, session_id: str = "", **_: Any) -> None:
    try:
        sid = str(session_id or "").strip()
        if not sid:
            return
        canon = _rs._tip_alias_get(sid) or sid
        coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
        if coords is not None or canon in _rs.LIVE_ACTIVITY or sid in _rs.LIVE_ACTIVITY:
            _rs.touch_live_activity(
                canon, activity_kind="waiting_tool", kind="thinking", label="Executing turn…",
                detail="Executing tool calls", tool="", root_swarm_id=coords[0] if coords else "",
                scope_id=coords[1] if coords else "", keep_since_ts=False, min_interval_s=0.0,
            )
    except Exception as exc:
        logger.debug("post_llm_call live activity update skipped: %s", exc)


def _on_session_end(
    *,
    session_id: str = "",
    completed: Any = None,
    failed: Any = None,
    interrupted: Any = None,
    turn_exit_reason: Any = "",
    **_: Any,
) -> None:
    try:
        sid = str(session_id or "").strip()
        if not sid:
            return
        canon = _rs._tip_alias_get(sid) or sid
        coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
        exit_low = str(turn_exit_reason or "").strip().lower()
        is_abort_or_fail = (
            bool(interrupted) or bool(failed) or (completed is False)
            or exit_low in {"interrupted", "aborted", "cancelled", "canceled", "failed", "error"}
        )
        reason = exit_low or ("interrupted" if interrupted else ("failed" if failed else "session_end"))
        _rs._clear_live_activity(canon, sid, reason=reason)
        has_stream = canon in _event_hub.LIVE_MEMBER_STREAM or sid in _event_hub.LIVE_MEMBER_STREAM
        if coords or has_stream:
            r_id = coords[0] if coords else ""
            sc_id = coords[1] if coords else ""
            if is_abort_or_fail:
                clear_targets = [canon]
                if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                    clear_targets.append(sid)
                _rs._clear_member_stream_immediate(*clear_targets, root_swarm_id=r_id, scope_id=sc_id, reason=reason)
            else:
                if canon in _event_hub.LIVE_MEMBER_STREAM:
                    _rs._settle_member_stream(canon, root_swarm_id=r_id, scope_id=sc_id, reason=reason)
                if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                    _rs._settle_member_stream(sid, root_swarm_id=r_id, scope_id=sc_id, reason=reason)
        if coords or has_stream:
            chk_fn = getattr(_rs._bus_mod(), "close_and_checkpoint", None)
            db_target = _rs._resolve_hook_db_path(canon or sid)
            if callable(chk_fn) and db_target and os.path.exists(db_target):
                try:
                    chk_fn(db_target)
                except Exception:
                    pass
    except Exception as exc:
        logger.debug("on_session_end live activity clear skipped: %s", exc)


def _on_agent_loop_stopped(*, session_key: str = "", session_id: str = "", reason: str = "", **_: Any) -> None:
    try:
        for sid in _rs._sessions_for_key_or_id(session_key, session_id):
            canon = _rs._tip_alias_get(sid) or sid
            coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
            _rs._clear_live_activity(canon, sid, reason=str(reason or "loop_stopped"))
            if coords or canon in _event_hub.LIVE_MEMBER_STREAM or sid in _event_hub.LIVE_MEMBER_STREAM:
                r_id = coords[0] if coords else ""
                sc_id = coords[1] if coords else ""
                clear_targets = [canon]
                if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                    clear_targets.append(sid)
                _rs._clear_member_stream_immediate(*clear_targets, root_swarm_id=r_id, scope_id=sc_id, reason=str(reason or "loop_stopped"))
    except Exception as exc:
        logger.debug("agent_loop_stopped live activity clear skipped: %s", exc)


def _on_interim_message(*, session_id: str = "", text: Any = "", already_streamed: bool = False, **_: Any) -> None:
    try:
        sid = str(session_id or "").strip()
        raw_txt = str(text or "").strip()
        if not sid or not raw_txt:
            return
        coords = _rs._resolve_swarm_coords(sid)
        if not coords:
            return
        root_id, scope_id = coords
        canon = _rs._tip_alias_get(sid) or sid
        short = _rs._flat(raw_txt, 80) or "Responding…"
        _rs._set_live_activity(canon, kind="commentary", label=short, detail=_rs._flat(raw_txt, 120), tool="", root_swarm_id=root_id, scope_id=scope_id)
        if not already_streamed:
            _event_hub.stream_set_text(canon, raw_txt, root_swarm_id=root_id, scope_id=scope_id, append=False)
    except Exception as exc:
        logger.debug("on_interim_message skipped: %s", exc)


def _on_session_reset(*, session_id: str = "", old_session_id: str = "", session_key: str = "", **_: Any) -> None:
    try:
        for sid in _rs._sessions_for_key_or_id(session_key, session_id, old_session_id):
            canon = _rs._tip_alias_get(sid) or sid
            coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
            _rs._clear_live_activity(canon, sid, reason="session_reset")
            _clear_failure_streak_for_session(canon, sid)
            _rs._turn_mut_clear(canon, sid)
            _rs._nudged_turn_clear(canon, sid)
            _rs._clear_rearm(canon, sid)
            _rs._clear_seen_steers(canon, sid)
            _rs._clear_opt_in(canon, sid)
            _rs._tip_alias_clear(canon, sid)
            if coords or canon in _event_hub.LIVE_MEMBER_STREAM or sid in _event_hub.LIVE_MEMBER_STREAM:
                r_id = coords[0] if coords else ""
                sc_id = coords[1] if coords else ""
                clear_targets = [canon]
                if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                    clear_targets.append(sid)
                _rs._clear_member_stream_immediate(*clear_targets, root_swarm_id=r_id, scope_id=sc_id, reason="session_reset")
    except Exception as exc:
        logger.debug("on_session_reset cleanup skipped: %s", exc)


def _on_pre_approval_request(*, session_key: str = "", session_id: str = "", command: str = "", description: str = "", **_: Any) -> None:
    try:
        for sid in _rs._sessions_for_key_or_id(session_key, session_id):
            coords = _rs._resolve_swarm_coords(sid)
            if not coords:
                continue
            canon = _rs._tip_alias_get(sid) or sid
            _rs._set_live_activity(canon, kind="approval", label="Awaiting approval…", detail=_rs._flat(description or command, 120), tool="approval", root_swarm_id=coords[0], scope_id=coords[1])
    except Exception as exc:
        logger.debug("pre_approval_request live activity skipped: %s", exc)


def _on_post_approval_response(*, session_key: str = "", session_id: str = "", choice: Any = None, **_: Any) -> None:
    try:
        for sid in _rs._sessions_for_key_or_id(session_key, session_id):
            canon = _rs._tip_alias_get(sid) or sid
            coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
            if coords or canon in _rs.LIVE_ACTIVITY or sid in _rs.LIVE_ACTIVITY:
                _rs._clear_live_activity(canon, sid, reason=f"approval:{choice or 'done'}")
    except Exception as exc:
        logger.debug("post_approval_response live activity clear skipped: %s", exc)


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
        with _rs.LIVE_TELEMETRY_LOCK:
            entry = _rs._telemetry_entry(root_id, scope_id, step_id, eff_sid, str(model or ""), str(provider or ""))
            entry["input_tokens"] += int(u.get("input_tokens") or 0)
            entry["output_tokens"] += int(u.get("output_tokens") or 0)
            entry["cache_read_tokens"] += int(u.get("cache_read_tokens") or 0)
            entry["cache_write_tokens"] += int(u.get("cache_write_tokens") or 0)
            entry["reasoning_tokens"] += int(u.get("reasoning_tokens") or 0)
            entry["api_calls"] += 1
            entry["calls"] = entry["api_calls"]
            if cost_info is not None:
                c_kind, c_val = cost_info
                if c_kind == "delta":
                    entry["cost_usd"] = float(entry.get("cost_usd") or 0.0) + c_val
                elif c_kind == "total":
                    entry["cost_usd"] = max(float(entry.get("cost_usd") or 0.0), c_val)
        rev = _rs._bump_live_rev()
        _rs._publish_telemetry_delta(root_id, scope_id, step_id, eff_sid, rev)

        # AIMD recovery & span recording
        ld = _rs._loop_driver()
        succ_fn = getattr(ld, "note_request_success", None) if ld is not None else None
        if callable(succ_fn):
            try:
                succ_fn(_rs.get_plugin_ctx())
            except Exception:
                pass
        with _rs._SPAN_TIMING_LOCK:
            t0 = _rs._API_START_TS.pop(eff_sid, None)
        if t0 is not None:
            _check_budget_and_record_span(eff_sid, (root_id, scope_id), hook_point="llm_execution", elapsed_s=time.monotonic() - t0, had_err=False)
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


# ── System Prompt Section & DelegationProvider ───────────────────────────────

_ROOT_PROMPT_PREFIX = (
    "You are the Vision-Only Primary for this session: own the user's goal, architecture, and final delivery, "
    "NEVER write code, patch files, run builds/servers/tests/browsers, or call `delegate_task` solo while a swarm "
    "is open (normal tools resume after `hive_scope(action='close')` or suspend).\n"
    "Spawn `@coordinator` via `hive_spawn(name='coordinator', role='coordinator', brief=...)` (with helper roles "
    "like `lead`, `planner`, and `secretary` when helpful), end your turn to wait for `@coordinator`'s updates, "
    "keep replies free of internal IDs/tags, and on completion inspect reported proof read-only or push any fixes "
    "back to `@coordinator` with `hive_post(to='coordinator', ...)` (which reopens `@coordinator` automatically).\n"
    "Never store swarm rules in global persistent memory or edit bundled swarm skills. "
    f"{_rs._AUTHORITY_ORDER}"
)


def _system_prompt_section(session_info: Mapping[str, Any]) -> str:
    """Sticky-per-session prompt section: empty for subagents/non-swarm; frozen after Turn 1 for KV-cache safety."""
    if not isinstance(session_info, Mapping):
        return ""
    if str(session_info.get("platform") or "").strip().lower() == "subagent":
        return ""
    sid = str(session_info.get("session_id") or "").strip()
    if not sid:
        return ""
    with _rs._OPT_IN_LOCK:
        sticky = _rs._STICKY_PROMPT_MODE.get(sid)
    if sticky is not None:
        return _ROOT_PROMPT_PREFIX if sticky else ""

    opted_ram = _rs._is_opted_in_ram(sid)
    result_flag = False
    if opted_ram:
        result_flag = True
    else:
        db_file = _rs._resolve_hook_db_path(sid)
        if db_file and (not _rs._db_missing_for_default_open(db_file) or not _rs._is_default_open()):
            conn, must_close = _rs._open_unpooled(sid)
            if conn is not None:
                try:
                    scope_id = _rs._resolve_scope_for_session(conn, sid, prefer_owned=True)
                    if scope_id:
                        scope = _rs._scope_get(conn, scope_id)
                        result_flag = bool(scope and _rs._is_explicit_swarm_scope(conn, scope))
                except Exception:
                    result_flag = False
                finally:
                    _rs._close_conn(conn, force_close=must_close)

    with _rs._OPT_IN_LOCK:
        _rs._STICKY_PROMPT_MODE[sid] = result_flag
        _rs._STICKY_PROMPT_MODE.move_to_end(sid)
        while len(_rs._STICKY_PROMPT_MODE) > _rs._TELEMETRY_CAP:
            _rs._STICKY_PROMPT_MODE.popitem(last=False)
    return _ROOT_PROMPT_PREFIX if result_flag else ""


def _register_delegation_provider(ctx: Any) -> None:
    try:
        from agent.delegation_provider import DelegationProvider, ROUTE_KEYS
    except ImportError:
        return
    if not hasattr(ctx, "register_delegation_provider"):
        return

    class _SwarmDelegationProvider(DelegationProvider):
        @property
        def name(self) -> str:
            return "hermes-swarm"

        @property
        def display_name(self) -> str:
            return "Hermes Swarm"

        @property
        def summary(self) -> str:
            return "Per-role model, provider, reasoning_effort, and service_tier from swarm_model_tiers."

        def task_parameters(self, config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
            return {
                "role_profile": {
                    "type": "string",
                    "description": (
                        "Swarm role profile (coordinator, lead, briefer, architect, strategist, "
                        "librarian, researcher, coder, debugger, security, perf, devops, "
                        "designer, documenter, editor, synthesizer, auditor, verifier, breaker, "
                        "critic, refinery, planner, secretary, chore, analyst, or domain alias)."
                    ),
                }
            }

        def route_task(self, task: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
            base = {k: v for k, v in config.items() if k in ROUTE_KEYS and k != "service_tier"}
            role = str(task.get("role_profile") or task.get("role") or "").strip().lower()
            settings = self.settings(config)
            backend_tiers = settings.get("tiers") if isinstance(settings.get("tiers"), Mapping) else settings
            with _rs._CONFIG_LOCK:
                plugin_tiers = dict(_rs._MODEL_TIERS)
            tiers: dict[str, Any] = {**plugin_tiers, **(dict(backend_tiers) if isinstance(backend_tiers, Mapping) else {})}
            picked: Mapping[str, Any] | None = None
            if role and isinstance(tiers.get(role), Mapping):
                picked = tiers[role]
            elif role:
                prof = _policies.resolve_role_profile(role)
                tier_key = getattr(prof, "default_model_tier", "") if prof is not None else ""
                if tier_key and isinstance(tiers.get(tier_key), Mapping):
                    picked = tiers[tier_key]
            if isinstance(picked, Mapping):
                for k, v in picked.items():
                    if k in ROUTE_KEYS and v is not None:
                        base[k] = v
            return base

    try:
        ctx.register_delegation_provider(_SwarmDelegationProvider())
    except Exception as exc:
        logger.debug("hermes-swarm DelegationProvider registration skipped: %s", exc)

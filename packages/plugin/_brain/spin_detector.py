"""Wave 28.5 — Anti-hero orchestrator nudge & pure zero-progress spin detection.

**Zero arbitrary command caps.**  Distinct ``ssh`` / ``scp`` / ``docker`` /
compiler / benchmark commands never accumulate toward any warning or block: a
worker may run 100+ consecutive distinct remote commands with zero
interference.  The detector only intervenes when the *identical* tuple

    (normalized tool, normalized args/cmd, normalized failure signature)

repeats ``repeat_error_threshold`` consecutive times (default ``4``,
``0 = unlimited/off``) with zero intervening progress (no file edits, no
``CHECKLIST.json`` / ``NOTES.md`` updates, no successful tool run).

The orchestrator nudge is advisory and never blocks: after ``>= 5`` consecutive
low-level shell commands from ``@coordinator`` without a ``PLAN.json`` /
``FOCUS.md`` update or a specialist dispatch, it emits
``[ORCHESTRATOR FOCUS REMINDER]``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Any

try:
    from . import recitation
except ImportError:  # pragma: no cover - flat fallback
    import recitation  # type: ignore

try:
    from . import layout
except ImportError:  # pragma: no cover - flat fallback
    import layout  # type: ignore

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_TMP_RE = re.compile(r"(?:/tmp/|/var/folders/|C:\\Users\\[^\\]+\\AppData\\Local\\Temp\\)[^\s'\"]+", re.IGNORECASE)
_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_HEX_RE = re.compile(r"\b0x[0-9a-f]{4,}\b", re.IGNORECASE)
_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b")
_PORT_RE = re.compile(r"((?:127\.0\.0\.1|localhost|\[::1\])):\d{2,5}\b", re.IGNORECASE)
_LINE_RE = re.compile(r"\bline\s+\d+(?:,\s*col(?:umn)?\s*\d+)?", re.IGNORECASE)
_COLON_LINE_RE = re.compile(r":\d+(?::\d+)?(?=\s|:|$)")

_SHELL_TOOLS = frozenset({"terminal", "bash", "execute_code", "process_manage", "shell", "run_command"})
_WRITE_TOOLS = frozenset({
    "write_file", "edit_file", "multi_edit", "apply_patch", "create_file",
    "notebook_edit", "str_replace", "patch", "move_file", "copy_file", "delete_file",
})
_COORD_TOOLS = frozenset({
    "hive_spawn", "hive_post", "hive_task", "hive_submit", "hive_scope",
    "hive_escalate", "hive_wake", "delegate_task",
})
_COORD_DOCS = frozenset({"plan.json", "focus.md", "ops_log.md"})
_FREEDOM_VERBS = frozenset({
    "ssh", "scp", "sftp", "rsync", "docker", "docker-compose", "podman", "kubectl",
    "make", "cmake", "ninja", "meson", "bazel", "gcc", "g++", "clang", "clang++",
    "nvcc", "cargo", "rustc", "go", "pytest", "py.test", "tox", "nox",
    "hyperfine", "wrk", "ab", "sysbench", "fio", "iperf", "iperf3",
    "nsys", "ncu", "nvidia-smi", "valgrind", "perf",
})
_FREEDOM_TOKENS = (
    "ssh ", "scp ", "rsync ", "docker ", "docker-compose ", "kubectl ",
    "cmake ", "make ", "nvcc ", "g++ ", "gcc ", "clang ", "cargo ", "rustc ",
    "pytest", "hyperfine", "sysbench", "nvidia-smi", "nsys ", "ncu ",
)

ORCHESTRATOR_NUDGE_AFTER = 5

_LOCK = threading.RLock()
_STATE: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_MAX_SESSIONS = 2048


def _new_state() -> dict[str, Any]:
    return {
        "scope_id": "",
        "last_key": None,
        "count": 0,
        "last_tool": "",
        "last_cmd": "",
        "last_err": "",
        "warned_key": None,
        "pending_key": None,
        "pending_prompt": "",
        "progress_seq": 0,
        "orch_count": 0,
        "orch_nudged": False,
        "orch_last": "",
    }


def _state_for(session_id: str) -> dict[str, Any]:
    sid = str(session_id or "").strip()
    st = _STATE.get(sid)
    if st is None:
        st = _new_state()
        _STATE[sid] = st
    _STATE.move_to_end(sid)
    while len(_STATE) > _MAX_SESSIONS:
        _STATE.popitem(last=False)
    return st


def reset_session(session_id: str | None = None) -> None:
    """Clear spin/orchestrator state for one session (or all when ``None``)."""
    with _LOCK:
        if session_id is None:
            _STATE.clear()
        else:
            _STATE.pop(str(session_id or "").strip(), None)


def bind_scope(session_id: str, scope_id: str) -> None:
    """Reset detector state if this session jumped to a different scope."""
    sid = str(session_id or "").strip()
    sc = str(scope_id or "").strip()
    if not sid or not sc:
        return
    with _LOCK:
        st = _state_for(sid)
        prev = str(st.get("scope_id") or "")
        if prev and prev != sc:
            fresh = _new_state()
            fresh["scope_id"] = sc
            _STATE[sid] = fresh
        else:
            st["scope_id"] = sc


def get_repeat_error_threshold() -> int:
    try:
        return int(recitation.get_repeat_error_threshold())
    except Exception:
        return 4


def _args_dict(args: Any) -> dict[str, Any]:
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        with contextlib.suppress(Exception):
            parsed = json.loads(args)
            if isinstance(parsed, dict):
                return parsed
    return {}


def normalize_command(cmd: Any) -> str:
    text = _CTRL_RE.sub("", _ANSI_RE.sub("", str(cmd or ""))).strip()
    text = " ".join(text.split())
    # Normalize quoting without collapsing distinct commands together.
    text = text.replace("'", '"')
    return text[:1200]


def normalize_tool_args(tool_name: Any, args: Any) -> str:
    d = _args_dict(args)
    tname = str(tool_name or "").strip().lower()
    if tname in _SHELL_TOOLS or not d:
        for key in ("command", "cmd", "script", "code"):
            val = d.get(key)
            if isinstance(val, str) and val.strip():
                base = normalize_command(val)
                wd = str(d.get("workdir") or d.get("cwd") or "").strip()
                return f"{base}|wd={normalize_command(wd)}" if wd else base
    try:
        raw = json.dumps(d, sort_keys=True, default=str)
    except Exception:
        raw = str(d)[:1200]
    return normalize_command(raw)[:1200]


def _extract_error_text(result: Any) -> str:
    if result is None:
        return ""
    if isinstance(result, dict):
        for key in ("error", "stderr", "message", "detail", "output", "stdout"):
            val = result.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        with contextlib.suppress(Exception):
            return json.dumps(result, default=str)[:800]
    if isinstance(result, str):
        s = result.strip()
        if s.startswith("{"):
            with contextlib.suppress(Exception):
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    return _extract_error_text(parsed)
        return s[:1200]
    return str(result)[:800]


def normalize_failure_signature(result: Any, tool_name: str = "", status: str = "", term_rc: Any = None) -> str:
    raw = _extract_error_text(result)
    cleaned = _CTRL_RE.sub("", _ANSI_RE.sub("", str(raw or ""))).strip()
    if not cleaned:
        if str(status or "").strip() or (term_rc not in (None, 0)):
            cleaned = f"{status or ''} rc={term_rc}"
        else:
            return ""
    norm = _TMP_RE.sub("<TMP>", cleaned)
    norm = _UUID_RE.sub("<UUID>", norm)
    norm = _TS_RE.sub("<TS>", norm)
    norm = _HEX_RE.sub("<HEX>", norm)
    norm = _PORT_RE.sub(r"\1:<PORT>", norm)
    norm = _LINE_RE.sub("line <N>", norm)
    norm = _COLON_LINE_RE.sub(":<N>", norm)
    norm = " ".join(norm.split()).lower()[:500]
    if not norm:
        return ""
    digest = hashlib.sha256(f"{str(tool_name or '').lower()}:{norm}".encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"{digest}:{norm[:120]}"


def _error_snippet(result: Any, limit: int = 140) -> str:
    s = " ".join(_CTRL_RE.sub("", _ANSI_RE.sub("", _extract_error_text(result))).split())
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)].rstrip() + "…"


def _command_of(tool_name: Any, args: Any) -> str:
    d = _args_dict(args)
    tname = str(tool_name or "").strip().lower()
    if tname in _SHELL_TOOLS:
        for key in ("command", "cmd", "script"):
            val = d.get(key)
            if isinstance(val, str) and val.strip():
                return normalize_command(val)
    return normalize_tool_args(tool_name, args)


def is_freedom_command(tool_name: Any = "terminal", args: Any = None) -> bool:
    """True for productive SSH/devbox/docker/compiler/benchmark shell work.

    These command families are **never** capped by a semantic error signature:
    distinct remote/build/benchmark commands are advancing work, not spinning.
    """
    cmd = _command_of(tool_name, args)
    if not cmd:
        return False
    first_seg = re.split(r"(?:&&|\|\||[;|\n])", cmd, maxsplit=1)[0].strip()
    toks = first_seg.split()
    if not toks:
        return False
    verb = toks[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb)
    if verb in _FREEDOM_VERBS:
        return True
    low = cmd.lower()
    return any(tok in low for tok in _FREEDOM_TOKENS)


def build_pivot_prompt(tool_name: str, cmd: str, err: str, count: int) -> str:
    return (
        f"[SPIN DETECTED — PIVOT REQUIRED] `{tool_name}` repeated the identical failing call "
        f"{count}x with zero progress: {cmd[:180] or tool_name}"
        + (f" ({err[:120]})" if err else "")
        + '. Log the ruled-out hypothesis in NOTES.md under "Ruled-Out Dead Ends", then pivot '
        "strategy — do not repeat this identical command. If genuinely blocked, call "
        "hive_post(kind='blocker', to='@lead', message=...)."
    )


def build_orchestrator_reminder(count: int, last_cmd: str = "") -> str:
    tail = f" Last command: {last_cmd[:140]}." if last_cmd else ""
    return (
        f"[ORCHESTRATOR FOCUS REMINDER] You have run {count} consecutive low-level shell commands "
        "without updating PLAN.json/FOCUS.md or dispatching a specialist." + tail + " Delegate this "
        "debugging/ops work: spawn or steer @debugger/@devops/@coder via hive_spawn/hive_post "
        "instead of solo-debugging."
    )


def _reset_spin(st: dict[str, Any]) -> None:
    st["last_key"] = None
    st["count"] = 0
    st["last_tool"] = ""
    st["last_cmd"] = ""
    st["last_err"] = ""
    st["warned_key"] = None
    st["pending_key"] = None
    st["pending_prompt"] = ""
    st["progress_seq"] = int(st.get("progress_seq") or 0) + 1


def mark_progress(session_id: str) -> None:
    """Record an intervening edit / CHECKLIST / NOTES / successful action."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _LOCK:
        _reset_spin(_state_for(sid))


def _looks_like_progress(tool_name: str, args: Any, is_write: bool, is_shell: bool) -> bool:
    tname = str(tool_name or "").strip().lower()
    if is_write or tname in _WRITE_TOOLS:
        return True
    if tname in ("hive_post", "hive_spawn", "hive_task", "hive_escalate", "hive_submit"):
        return True
    d = _args_dict(args)
    path_blob = " ".join(
        str(d.get(k) or "") for k in ("path", "file_path", "target_file", "command", "cmd", "script", "code")
    ).lower()
    if "checklist.json" in path_blob or "notes.md" in path_blob:
        return True
    if tname == "hive_scope":
        return True
    return False


def observe_result(
    session_id: str,
    *,
    tool_name: str,
    args: Any = None,
    result: Any = None,
    failed: bool = False,
    status: str = "",
    term_rc: Any = None,
    role_kind: str = "worker",
    is_write: bool = False,
    is_shell: bool = False,
    progress: bool = False,
) -> dict[str, Any]:
    """Record one tool result; returns ``{"intervene": bool, "prompt": str, ...}``.

    Only a Worker's *identical* three-part tuple (tool, normalized args/cmd,
    normalized failure signature) repeated ``>= repeat_error_threshold`` times
    with zero progress intervenes.  Distinct commands reset the tuple and can
    never accumulate.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return {"intervene": False, "count": 0, "prompt": ""}
    threshold = get_repeat_error_threshold()
    tname = str(tool_name or "").strip() or "tool"
    norm_args = normalize_tool_args(tname, args)
    cmd = _command_of(tname, args)

    with _LOCK:
        st = _state_for(sid)
        made_progress = bool(progress) or (not failed)
        if made_progress:
            _reset_spin(st)
            return {"intervene": False, "count": 0, "prompt": "", "reason": "progress"}
        if str(role_kind or "worker").lower() != "worker":
            return {"intervene": False, "count": 0, "prompt": "", "reason": "role"}
        if threshold <= 0:
            return {"intervene": False, "count": 0, "prompt": "", "reason": "disabled"}
        err_sig = normalize_failure_signature(result, tool_name=tname, status=status, term_rc=term_rc)
        key = (tname.lower(), norm_args, err_sig)
        if st.get("last_key") == key:
            st["count"] = int(st.get("count") or 0) + 1
        else:
            st["last_key"] = key
            st["count"] = 1
            st["warned_key"] = None
            st["pending_key"] = None
            st["pending_prompt"] = ""
        st["last_tool"] = tname
        st["last_cmd"] = cmd
        st["last_err"] = _error_snippet(result)
        count = int(st["count"])
        intervening = bool(is_write or _looks_like_progress(tname, args, is_write, is_shell))
        if intervening:
            _reset_spin(st)
            return {"intervene": False, "count": 0, "prompt": "", "reason": "intervening-progress"}
        if count >= threshold and st.get("warned_key") != key:
            prompt = build_pivot_prompt(tname, cmd, st["last_err"], count)
            st["warned_key"] = key
            st["pending_key"] = (tname.lower(), norm_args)
            st["pending_prompt"] = prompt
            return {"intervene": True, "count": count, "prompt": prompt, "key": key}
        return {"intervene": False, "count": count, "prompt": ""}


def pre_tool_block(session_id: str, tool_name: str, args: Any = None) -> str:
    """Return the pending pivot prompt when the next call repeats a spun tuple."""
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    threshold = get_repeat_error_threshold()
    if threshold <= 0:
        return ""
    tname = str(tool_name or "").strip().lower()
    norm_args = normalize_tool_args(tool_name, args)
    with _LOCK:
        st = _state_for(sid)
        pending = st.get("pending_key")
        prompt = str(st.get("pending_prompt") or "")
        if pending and tuple(pending) == (tname, norm_args) and prompt:
            return prompt
    return ""


def observe_orchestrator(
    session_id: str,
    *,
    role_kind: str,
    tool_name: str,
    args: Any = None,
    failed: bool = False,
) -> str:
    """Advisory anti-hero nudge for ``@coordinator``; never blocks."""
    sid = str(session_id or "").strip()
    if not sid or str(role_kind or "").strip().lower() != "coordinator":
        return ""
    tname = str(tool_name or "").strip().lower()
    d = _args_dict(args)
    path_blob = " ".join(str(d.get(k) or "") for k in ("path", "file_path", "command", "cmd")).lower()
    is_doc_update = False
    if tname in _WRITE_TOOLS or "write" in tname or "edit" in tname or "patch" in tname:
        base = str(d.get("path") or d.get("file_path") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
        is_doc_update = base in _COORD_DOCS or ("plan.json" in path_blob or "focus.md" in path_blob)
    elif tname in _SHELL_TOOLS and any(doc in path_blob for doc in _COORD_DOCS):
        if any(tok in path_blob for tok in (">", "tee", "sed -i", "write", "mv ", "cp ", "patch")):
            is_doc_update = True
    is_coord_dispatch = tname in ("hive_spawn", "hive_post") or (
        tname == "hive_task" and "plan" not in path_blob
    )
    with _LOCK:
        st = _state_for(sid)
        if is_doc_update or is_coord_dispatch:
            st["orch_count"] = 0
            st["orch_nudged"] = False
            st["orch_last"] = ""
            return ""
        if tname not in _SHELL_TOOLS:
            return ""
        st["orch_count"] = int(st.get("orch_count") or 0) + 1
        st["orch_last"] = _command_of(tname, args)[:140]
        count = int(st["orch_count"])
        if count >= ORCHESTRATOR_NUDGE_AFTER and not st.get("orch_nudged"):
            st["orch_nudged"] = True
            return build_orchestrator_reminder(count, st["orch_last"])
    return ""


__all__ = [
    "ORCHESTRATOR_NUDGE_AFTER",
    "bind_scope",
    "build_orchestrator_reminder",
    "build_pivot_prompt",
    "get_repeat_error_threshold",
    "is_freedom_command",
    "mark_progress",
    "normalize_command",
    "normalize_failure_signature",
    "normalize_tool_args",
    "observe_orchestrator",
    "observe_result",
    "pre_tool_block",
    "reset_session",
]

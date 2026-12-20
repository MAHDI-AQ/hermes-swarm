"""Child agent live stream callbacks, activity classification & parked RAM release."""

from __future__ import annotations

import contextlib
import itertools
import sys
import threading
import time
from typing import Any

from .state import _PLUGIN_PKG, _event_hub, logger


_LIVE_TOUCH_MIN_INTERVAL_S = 1.5


_GEN_WRITE_TOOLS = frozenset(
    {"write_file", "edit_file", "multi_edit", "apply_patch", "patch", "str_replace", "create_file", "notebook_edit"}
)


_GEN_RUN_TOOLS = frozenset({"terminal", "bash", "execute_code", "process", "process_manage", "run_command"})


def _plugin_pkg_attr(name: str) -> Any:
    """Resolve an attribute from the loaded plugin package (__init__) without importing it."""
    for mod_name in (_PLUGIN_PKG or "", "hermes_swarm", "packages.plugin", "plugin"):
        if not mod_name:
            continue
        pkg = sys.modules.get(mod_name)
        fn = getattr(pkg, name, None) if pkg is not None else None
        if fn is not None:
            return fn
    return None


def _tool_verb(tool_name: str) -> str:
    """Return a clean short verb category for UI tool cards."""
    low = (tool_name or "").strip().lower()
    if low in ("terminal", "shell", "bash", "exec", "run_command", "process", "process_manage"):
        return "Terminal"
    if low in ("read_file", "view_file", "cat", "head"):
        return "Read"
    if low in ("patch", "edit_file", "replace_file_content", "multi_replace_file_content"):
        return "Patch"
    if low in ("write_file", "create_file"):
        return "Write"
    if low in ("search_files", "find_by_name", "grep_search", "grep", "glob", "web_search", "search_web", "web_extract"):
        return "Search"
    if low.startswith("browser") or "playwright" in low:
        return "Browser"
    if low.startswith("vision") or "image" in low:
        return "Vision"
    if low.startswith("hive_"):
        return "Hive"
    if low in ("execute_code", "python"):
        return "Python"
    if low in ("skill_view", "skills_list", "skill_manage"):
        return "Skill"
    if low == "delegate_task":
        return "Delegate"
    return (tool_name or "").strip() or "Tool"


def _tool_preview_str(tool_name: str, preview: Any, args: Any) -> str:
    if preview:
        return str(preview)[:512]
    if isinstance(args, dict):
        for k in ("path", "file_path", "target_file", "Path", "TargetFile", "command", "CommandLine", "query", "pattern", "to", "name"):
            v = args.get(k)
            if v:
                return str(v)[:512]
    return ""


_TOOL_EMOJI_MAP: dict[str, str] = {
    "read_file": "📖",
    "view_file": "📖",
    "write_file": "✏️",
    "edit_file": "✏️",
    "patch": "✏️",
    "search_files": "🔍",
    "grep_search": "🔍",
    "find_by_name": "🔍",
    "web_search": "🌐",
    "web_extract": "🌐",
    "terminal": "⚡",
    "execute_code": "🐍",
    "process": "⚙️",
    "process_manage": "⚙️",
    "delegate_task": "🤝",
    "skill_view": "📚",
    "skills_list": "📚",
}


def _tool_emoji(tool_name: str) -> str:
    low = (tool_name or "").strip().lower()
    mapped = _TOOL_EMOJI_MAP.get(low)
    if mapped:
        return mapped
    if any(k in low for k in ("read", "view", "search", "grep", "find")):
        return "🔍"
    if any(k in low for k in ("write", "edit", "patch", "replace")):
        return "✏️"
    if any(k in low for k in ("term", "exec", "shell", "cmd")):
        return "⚡"
    if low.startswith("browser") or "playwright" in low:
        return "🌐"
    if low.startswith("vision") or "image" in low:
        return "👁️"
    if low.startswith("hive_"):
        return "🐝"
    return "🔧"


def _classify_generating_tool(tool_name: str) -> tuple[str, str, str]:
    """Map a tool whose arguments are still streaming to (activity_kind, label, detail)."""
    t_name = str(tool_name or "").strip()
    classify = _plugin_pkg_attr("classify_tool_activity")
    if callable(classify) and t_name != "tool_call":
        with contextlib.suppress(Exception):
            res = classify(t_name, None)
            if isinstance(res, (tuple, list)) and len(res) >= 3 and res[0]:
                kind = str(res[0])
                if kind in ("reading", "searching", "running", "waiting_tool"):
                    # Arguments are still being drafted; the tool itself has not started yet.
                    return kind, f"Preparing {t_name}", str(res[2] or "")
                return kind, str(res[1] or f"Drafting {t_name}"), str(res[2] or "")
    low = t_name.lower()
    if low == "tool_call":
        return "thinking", "Preparing tool call", ""
    if low.startswith("hive_"):
        return "coordinating", f"Drafting {t_name}", ""
    if low in _GEN_WRITE_TOOLS:
        return "writing", f"Drafting {t_name}", ""
    if low in _GEN_RUN_TOOLS or low.startswith("browser"):
        return "running", f"Preparing {t_name}", ""
    return "thinking", f"Preparing {t_name}" if t_name else "Preparing tool call", ""


def _touch_member_live_activity(
    canon_sid: str,
    *,
    scope_id: str = "",
    activity_kind: str,
    label: str = "",
    detail: str = "",
    tool: str = "",
    throttle: dict[str, float] | None = None,
) -> None:
    """Best-effort live activity heartbeat via the plugin hook layer (throttled for chunk streams)."""
    if not canon_sid:
        return
    if throttle is not None:
        now_m = time.monotonic()
        if now_m - float(throttle.get("ts") or 0.0) < _LIVE_TOUCH_MIN_INTERVAL_S:
            return
        throttle["ts"] = now_m
    touch = _plugin_pkg_attr("touch_live_activity")
    if not callable(touch):
        return
    with contextlib.suppress(Exception):
        touch(
            canon_sid,
            activity_kind=activity_kind,
            label=label,
            detail=detail,
            tool=tool,
            scope_id=scope_id,
        )


def _attach_child_stream_callbacks(
    child: Any,
    root_swarm_id: str,
    scope_id: str,
    canon_sid: str,
) -> None:
    """Wrap ONLY this swarm child's live streaming/reasoning/tool callbacks for LIVE_MEMBER_STREAM & EVENT_HUB."""
    if child is None or not canon_sid or getattr(child, "_hsw_stream_wrapped", False):
        return
    try:
        setattr(child, "_hsw_stream_wrapped", True)
    except Exception:
        return

    tid_lock = threading.Lock()
    active_tids: dict[str, list[str]] = {}
    pending_syn_tids: dict[str, list[str]] = {}
    comp_tids: dict[str, list[str]] = {}
    tid_seq = itertools.count(1)
    streamed_reasoning = {"seen": False}
    live_touch = {"ts": 0.0}

    orig_stream = getattr(child, "stream_delta_callback", None)
    orig_reason = getattr(child, "reasoning_callback", None)
    orig_tgen = getattr(child, "tool_gen_callback", None)
    orig_tprog = getattr(child, "tool_progress_callback", None)
    orig_tstart = getattr(child, "tool_start_callback", None)
    orig_tcomp = getattr(child, "tool_complete_callback", None)

    def _unwrap_tc_name_args(raw_fn: Any, raw_args: Any) -> tuple[str, Any]:
        fn_s = str(raw_fn or "")
        inner_fn = fn_s
        inner_args = raw_args
        if fn_s == "tool_call" and isinstance(raw_args, dict):
            calls = raw_args.get("calls")
            if isinstance(calls, list) and calls and isinstance(calls[0], dict) and calls[0].get("name"):
                inner_fn = str(calls[0]["name"])
                inner_args = calls[0].get("arguments")
        return inner_fn, inner_args

    def _wrapped_stream(text: Any) -> Any:
        chunk = str(text or "")
        if chunk:
            with contextlib.suppress(Exception):
                _event_hub.stream_set_text(
                    canon_sid, chunk, root_swarm_id=root_swarm_id, scope_id=scope_id, append=True
                )
        if callable(orig_stream):
            return orig_stream(text)
        return None

    def _wrapped_reason(text: Any) -> Any:
        chunk = str(text or "")
        if chunk:
            streamed_reasoning["seen"] = True
            with contextlib.suppress(Exception):
                _event_hub.stream_set_thinking(
                    canon_sid, chunk, root_swarm_id=root_swarm_id, scope_id=scope_id, append=True
                )
            _touch_member_live_activity(
                canon_sid,
                scope_id=scope_id,
                activity_kind="thinking",
                label="Reasoning…",
                throttle=live_touch,
            )
        if callable(orig_reason):
            return orig_reason(text)
        return None

    def _wrapped_tgen(tool_name: Any) -> Any:
        t_name = str(tool_name or "")
        with contextlib.suppress(Exception):
            _event_hub.EVENT_HUB.publish(
                "tool.generating",
                root_swarm_id=root_swarm_id,
                scope_id=scope_id,
                session_id=canon_sid,
                payload={"tool_name": t_name},
            )
        if t_name:
            g_kind, g_label, g_detail = _classify_generating_tool(t_name)
            store = getattr(_event_hub, "LIVE_MEMBER_STREAM", None)
            set_gen = getattr(store, "set_generating", None) if store is not None else None
            if callable(set_gen):
                with contextlib.suppress(Exception):
                    set_gen(canon_sid, t_name, g_kind, g_detail, root_swarm_id=root_swarm_id, scope_id=scope_id)
            _touch_member_live_activity(
                canon_sid,
                scope_id=scope_id,
                activity_kind=g_kind,
                label=g_label,
                detail=g_detail,
                tool=t_name,
                throttle=None,
            )
        if callable(orig_tgen):
            return orig_tgen(tool_name)
        return None

    def _wrapped_tprog(event_type: Any, tool_name: Any = None, preview: Any = None, args: Any = None, **kw: Any) -> Any:
        ev = str(event_type or "").strip().lower()
        fn = str(tool_name or "")
        if ev in ("tool.started", "tool_start", "start"):
            inner_fn, inner_args = _unwrap_tc_name_args(fn, args)
            explicit_tid = str(kw.get("tool_call_id") or "").strip()
            tid = explicit_tid or f"{inner_fn or 'tool'}:{next(tid_seq)}"
            if not explicit_tid:
                tid_key = fn or inner_fn or "tool"
                with tid_lock:
                    active_tids.setdefault(tid_key, []).append(tid)
                    pending_syn_tids.setdefault(tid_key, []).append(tid)
            with contextlib.suppress(Exception):
                _event_hub.stream_tool_start(
                    canon_sid,
                    tid,
                    inner_fn or "tool",
                    emoji=_tool_emoji(inner_fn),
                    label=_tool_verb(inner_fn),
                    args_preview=_tool_preview_str(inner_fn, preview, inner_args),
                    root_swarm_id=root_swarm_id,
                    scope_id=scope_id,
                )
        elif ev in ("tool.completed", "tool_complete", "complete", "tool_end", "end", "tool.ended", "tool.error", "error"):
            tid = str(kw.get("tool_call_id") or "").strip()
            if not tid:
                tid_key = fn or "tool"
                with tid_lock:
                    cq = comp_tids.get(tid_key)
                    if cq:
                        tid = cq.pop(0)
                        if not cq:
                            comp_tids.pop(tid_key, None)
                        aq = active_tids.get(tid_key)
                        if aq and tid in aq:
                            aq.remove(tid)
                            if not aq:
                                active_tids.pop(tid_key, None)
                    else:
                        q = active_tids.get(tid_key)
                        if q:
                            tid = q.pop(0)
                            if not q:
                                active_tids.pop(tid_key, None)
                    sq = pending_syn_tids.get(tid_key)
                    if sq and tid in sq:
                        sq.remove(tid)
                        if not sq:
                            pending_syn_tids.pop(tid_key, None)
            is_err = bool(kw.get("is_error")) or ("error" in ev)
            raw_dur = kw.get("duration")
            if raw_dur is None:
                raw_dur = kw.get("duration_s")
            try:
                dur_s = float(raw_dur) if raw_dur is not None and raw_dur != "" else 0.0
                if dur_s != dur_s:  # NaN check
                    dur_s = 0.0
            except (TypeError, ValueError):
                dur_s = 0.0
            with contextlib.suppress(Exception):
                _event_hub.stream_tool_end(
                    canon_sid,
                    tid,
                    ok=not is_err,
                    duration_s=dur_s,
                    root_swarm_id=root_swarm_id,
                    scope_id=scope_id,
                )
        elif ev in ("_thinking", "thinking"):
            txt = str(tool_name if preview is None else preview or "")
            if txt:
                with contextlib.suppress(Exception):
                    _event_hub.stream_set_thinking(
                        canon_sid, txt, root_swarm_id=root_swarm_id, scope_id=scope_id, append=True
                    )
        elif ev == "reasoning.available" and not streamed_reasoning["seen"]:
            txt = str(preview or "")
            if txt:
                with contextlib.suppress(Exception):
                    _event_hub.stream_set_thinking(
                        canon_sid, txt, root_swarm_id=root_swarm_id, scope_id=scope_id, append=False
                    )
        if callable(orig_tprog):
            return orig_tprog(event_type, tool_name, preview, args, **kw)
        return None

    def _wrapped_tstart(tool_call_id: Any, tool_name: Any = None, display_args: Any = None, **kw: Any) -> Any:
        real_tid = str(tool_call_id or "").strip()
        fn = str(tool_name or "")
        inner_fn, inner_args = _unwrap_tc_name_args(fn, display_args)
        tid_key = fn or inner_fn or "tool"
        if real_tid:
            rekeyed = False
            with tid_lock:
                sq = pending_syn_tids.get(tid_key)
                if sq:
                    syn_tid = sq.pop(0)
                    if not sq:
                        pending_syn_tids.pop(tid_key, None)
                    aq = active_tids.get(tid_key) or []
                    if syn_tid in aq:
                        aq[aq.index(syn_tid)] = real_tid
                    else:
                        active_tids.setdefault(tid_key, []).append(real_tid)
                    rekeyed = True
                else:
                    aq = active_tids.setdefault(tid_key, [])
                    if real_tid not in aq:
                        aq.append(real_tid)
            if rekeyed:
                with contextlib.suppress(Exception):
                    _event_hub.stream_rekey_tool(canon_sid, syn_tid, real_tid)
            else:
                with contextlib.suppress(Exception):
                    _event_hub.stream_tool_start(
                        canon_sid,
                        real_tid,
                        inner_fn or "tool",
                        emoji=_tool_emoji(inner_fn),
                        label=_tool_verb(inner_fn),
                        args_preview=_tool_preview_str(inner_fn, None, inner_args),
                        root_swarm_id=root_swarm_id,
                        scope_id=scope_id,
                    )
        if callable(orig_tstart):
            return orig_tstart(tool_call_id, tool_name, display_args, **kw)
        return None

    def _wrapped_tcomp(tool_call_id: Any, tool_name: Any = None, display_args: Any = None, result: Any = None, **kw: Any) -> Any:
        real_tid = str(tool_call_id or "").strip()
        fn = str(tool_name or "")
        if real_tid:
            tid_key = fn or _unwrap_tc_name_args(fn, display_args)[0] or "tool"
            with tid_lock:
                cq = comp_tids.setdefault(tid_key, [])
                if real_tid not in cq:
                    cq.append(real_tid)
        if callable(orig_tcomp):
            return orig_tcomp(tool_call_id, tool_name, display_args, result, **kw)
        return None

    try:
        if callable(orig_tprog):
            orig_flush = getattr(orig_tprog, "_flush", None)
            if callable(orig_flush):
                _wrapped_tprog._flush = orig_flush
        child.stream_delta_callback = _wrapped_stream
        child.reasoning_callback = _wrapped_reason
        child.tool_gen_callback = _wrapped_tgen
        child.tool_progress_callback = _wrapped_tprog
        child.tool_start_callback = _wrapped_tstart
        child.tool_complete_callback = _wrapped_tcomp
    except Exception as exc:
        logger.debug("attach child stream callbacks skipped (%s): %s", canon_sid, exc)


def _release_parked_child_ram(child_obj: Any) -> None:
    """Release heavy in-RAM conversation history references once a worker parks (history lives in state.db)."""
    if child_obj is None:
        return
    with contextlib.suppress(Exception):
        hist = getattr(child_obj, "_delegate_continue_history", None)
        if isinstance(hist, list):
            hist.clear()
    with contextlib.suppress(Exception):
        if hasattr(child_obj, "_delegate_continue_history"):
            child_obj._delegate_continue_history = None

"""Eight-hook native ``Hermes Kanban`` sync through public plugin APIs (Wave 28.21A).

Subscribes every native Kanban observer hook (task lifecycle, worker lifecycle, task
mutation and dispatcher tick), resolves the profile from ``ctx.profile_name`` and mirrors
the authoritative board row through ``ctx.dispatch_tool("kanban_*", ...)``. It never shells
out to a CLI and never reaches into private host attributes, so it works identically from
the interactive CLI, the gateway and headless kanban workers.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from typing import Any, Mapping

__all__ = [
    "KANBAN_HOOKS",
    "PROFILE_ENV",
    "hook_tool_map",
    "profile_name",
    "sync_event",
    "register_kanban_hooks",
    "sync_snapshot",
    "reset_sync_state",
]

#: The 8 native Hermes Kanban observer hooks (hermes_cli.plugins.VALID_HOOKS).
KANBAN_HOOKS: tuple[str, ...] = (
    "kanban_task_claimed",
    "kanban_task_completed",
    "kanban_task_blocked",
    "on_kanban_worker_spawned",
    "on_kanban_worker_exited",
    "on_kanban_worker_stale_claim",
    "on_kanban_task_updated",
    "on_kanban_dispatch_tick",
)

PROFILE_ENV = "HERMES_PROFILE"

#: Hook -> native read tool called through ``ctx.dispatch_tool`` to mirror the committed row.
_HOOK_TOOLS: dict[str, str] = {
    "kanban_task_claimed": "kanban_show",
    "kanban_task_completed": "kanban_show",
    "kanban_task_blocked": "kanban_show",
    "on_kanban_worker_spawned": "kanban_show",
    "on_kanban_worker_exited": "kanban_show",
    "on_kanban_worker_stale_claim": "kanban_show",
    "on_kanban_task_updated": "kanban_show",
    "on_kanban_dispatch_tick": "kanban_list",
}

_SYNC_LOCK = threading.Lock()
_SYNC_LOG: deque[dict[str, Any]] = deque(maxlen=64)
_LAST_BY_TASK: dict[str, dict[str, Any]] = {}


def reset_sync_state() -> None:
    """Test hook: clear the sync ring/snapshot."""
    with _SYNC_LOCK:
        _SYNC_LOG.clear()
        _LAST_BY_TASK.clear()


def hook_tool_map() -> dict[str, str]:
    return dict(_HOOK_TOOLS)


def profile_name(ctx: Any = None) -> str:
    """Active profile name via ``ctx.profile_name`` (never a private attribute)."""
    value: Any = None
    if ctx is not None:
        try:
            value = getattr(ctx, "profile_name", None)
            if callable(value):
                value = value()
        except Exception:
            value = None
    text = str(value or "").strip()
    if text:
        return text
    return str(os.environ.get(PROFILE_ENV) or "default").strip() or "default"


def _parse_dispatch_result(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            return json.loads(text)
        except Exception:
            return {"raw": text[:500]}
    return {} if raw is None else {"raw": str(raw)[:500]}


def _dispatch(ctx: Any, tool: str, args: Mapping[str, Any]) -> tuple[bool, Any, str]:
    dispatch = getattr(ctx, "dispatch_tool", None)
    if not callable(dispatch):
        return False, {}, "host has no dispatch_tool"
    try:
        raw = dispatch(tool, dict(args))
    except Exception as exc:
        return False, {}, f"{type(exc).__name__}: {exc}"
    return True, _parse_dispatch_result(raw), ""


def _tool_args(hook: str, ev: Mapping[str, Any], profile: str) -> tuple[str, dict[str, Any]]:
    tool = _HOOK_TOOLS[hook]
    args: dict[str, Any] = {"profile": profile}
    board = str(ev.get("board") or "").strip()
    if board:
        args["board"] = board
    task_id = ev.get("task_id")
    if tool == "kanban_show":
        if task_id not in (None, ""):
            args["id"] = task_id
        if ev.get("assignee"):
            args["assignee"] = ev["assignee"]
    else:
        args.setdefault("limit", 50)
    return tool, args


def sync_event(ctx: Any, hook: str, event: Any = None, **kwargs: Any) -> dict[str, Any]:
    """Mirror one Kanban hook event through ``kanban_*``; never raises."""
    hook_name = str(hook or "").strip()
    ev: dict[str, Any] = {}
    if isinstance(event, Mapping):
        ev.update(event)
    ev.update(kwargs)
    profile = profile_name(ctx)
    record: dict[str, Any] = {
        "hook": hook_name,
        "profile": profile,
        "board": str(ev.get("board") or ""),
        "task_id": ev.get("task_id"),
        "ok": False,
        "tool": "",
        "ts": time.time(),
    }
    if hook_name not in _HOOK_TOOLS:
        record["error"] = f"unknown kanban hook {hook_name!r}"
    else:
        tool, args = _tool_args(hook_name, ev, profile)
        record["tool"] = tool
        called, parsed, err = _dispatch(ctx, tool, args)
        if not called:
            record["error"] = err or "dispatch_failed"
        else:
            record["ok"] = True if not (isinstance(parsed, Mapping) and parsed.get("ok") is False) else False
            if isinstance(parsed, Mapping) and parsed.get("ok") is False:
                record["error"] = str(parsed.get("error") or "kanban tool reported failure")
            record["result"] = parsed if isinstance(parsed, (dict, list)) else {"value": parsed}
    with _SYNC_LOCK:
        _SYNC_LOG.append(dict(record))
        if ev.get("task_id") not in (None, ""):
            _LAST_BY_TASK[str(ev.get("task_id"))] = dict(record)
    return record


def _make_hook(ctx: Any, hook: str):
    def _hook(**kwargs: Any) -> None:
        try:
            sync_event(ctx, hook, **kwargs)
        except Exception:
            pass

    _hook.__name__ = f"_swarm_kanban_{hook}"
    _hook.__doc__ = f"hermes-swarm Kanban sync observer for {hook}."
    return _hook


def register_kanban_hooks(ctx: Any) -> dict[str, Any]:
    """Register all 8 native Kanban observer hooks; each degrades on an older host."""
    register = getattr(ctx, "register_hook", None)
    out: dict[str, Any] = {"ok": True, "registered": [], "skipped": [], "profile": profile_name(ctx)}
    if not callable(register):
        return {"ok": False, "registered": [], "skipped": list(KANBAN_HOOKS), "reason": "host has no register_hook"}
    for hook in KANBAN_HOOKS:
        try:
            register(hook, _make_hook(ctx, hook))
            out["registered"].append(hook)
        except Exception as exc:
            out["skipped"].append(hook)
            out.setdefault("errors", {})[hook] = f"{type(exc).__name__}: {exc}"
    return out


def sync_snapshot() -> dict[str, Any]:
    """Recent sync records (oldest first) and the latest record per task."""
    with _SYNC_LOCK:
        return {"recent": [dict(r) for r in list(_SYNC_LOG)], "by_task": {k: dict(v) for k, v in _LAST_BY_TASK.items()}}

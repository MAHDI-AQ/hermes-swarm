"""Process-wide realtime pubsub hub, Desktop event bridge, and live member stream ring."""
from __future__ import annotations

import asyncio
import collections
import re
import sys
import threading
import time
import types
import uuid
from typing import Any

_SHARED_MOD_KEY = "_hermes_swarm_shared_event_hub_v8"
_EVENT_SEG_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$")
_COALESCE_EVENTS = frozenset({"stream.delta", "reasoning.delta", "thinking.delta"})
_LOW_PRIO_EVENTS = _COALESCE_EVENTS | frozenset({"telemetry.delta"})
_COALESCE_INTERVAL_S = 0.08
_MAX_STREAM_SESSIONS = 64
_MAX_TEXT_CHARS = 12 * 1024
_MAX_RECENT_TOOLS = 8
_MAX_COALESCED_CHUNK = 4 * 1024


def _safe_event_type(raw: str) -> str:
    txt = re.sub(r"[^A-Za-z0-9_.-]+", "_", (raw or "").strip()).strip(".")
    txt = re.sub(r"\.{2,}", ".", txt)
    if txt and len(txt) <= 120 and _EVENT_SEG_RE.match(txt):
        return txt
    return "swarm.update"


def _tail_cap(text: str, limit: int = _MAX_TEXT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[-limit:]


def _enqueue_coalesced(q: asyncio.Queue[dict[str, Any]], item: dict[str, Any]) -> None:
    if q.full():
        kept: list[dict[str, Any]] = []
        while not q.empty():
            try:
                kept.append(q.get_nowait())
            except Exception:
                break
        drop_idx = next((i for i, ev in enumerate(kept) if str(ev.get("type") or "") in _LOW_PRIO_EVENTS), None)
        if drop_idx is not None:
            dropped = kept.pop(drop_idx)
            item = {**item, "coalesced": int(dropped.get("coalesced", 0)) + 1}
        elif str(item.get("type") or "") in _LOW_PRIO_EVENTS:
            # Queue is full of higher-priority scope/board/lifecycle events: drop low-priority delta instead.
            for ev in kept:
                try:
                    q.put_nowait(ev)
                except Exception:
                    break
            return
        elif kept:
            dropped = kept.pop(0)
            item = {**item, "coalesced": int(dropped.get("coalesced", 0)) + 1}
        for ev in kept:
            try:
                q.put_nowait(ev)
            except Exception:
                break
    try:
        q.put_nowait(item)
    except Exception:
        pass


def _broadcast_desktop(event_type: str, payload: dict[str, Any]) -> None:
    try:
        pe = sys.modules.get("hermes_cli.plugin_events")
        if pe is None:
            import hermes_cli.plugin_events as pe
        fn = getattr(pe, "broadcast_plugin_event", None)
        if not callable(fn):
            return
        # Avoid noisy tracebacks when running outside Gateway (e.g. standalone pytest without tui_gateway/pm)
        # while still honoring any test monkeypatch of broadcast_plugin_event.
        is_monkeypatched = getattr(fn, "__module__", "") != "hermes_cli.plugin_events"
        if not is_monkeypatched and "tui_gateway.server" not in sys.modules:
            return
        fn("hermes-swarm", event_type, payload)
    except Exception:
        pass


class EventHub:
    """Thread-safe and asyncio-loop-safe realtime pubsub hub shared across plugin modules."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._bridge_emit_lock = threading.Lock()
        self._rev: int = 0
        self._root_revs: dict[str, int] = {}
        self._stream_gen: dict[str, int] = {}
        self._subs: dict[str, tuple[str | None, asyncio.Queue[dict[str, Any]], asyncio.AbstractEventLoop | None]] = {}
        self._sync_subs: dict[str, tuple[str | None, threading.Event]] = {}
        self._pending_bridge: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
        self._bridge_timers: dict[tuple[str, str], threading.Timer] = {}

    def get_rev(self, root_swarm_id: str = "") -> int:
        with self._lock:
            if root_swarm_id:
                return int(self._root_revs.get(str(root_swarm_id), 0))
            return int(self._rev)

    def subscribe(
        self,
        root_swarm_id: str | None = None,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        queue_maxsize: int = 32,
    ) -> tuple[str, asyncio.Queue[dict[str, Any]]]:
        """Register an async subscriber queue; root_swarm_id=None subscribes to all swarms."""
        sub_loop = loop
        if sub_loop is None:
            try:
                sub_loop = asyncio.get_running_loop()
            except RuntimeError:
                sub_loop = None
        sub_id = uuid.uuid4().hex
        root_filter = str(root_swarm_id).strip() or None if root_swarm_id else None
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=max(4, int(queue_maxsize or 32)))
        with self._lock:
            self._subs[sub_id] = (root_filter, q, sub_loop)
        return sub_id, q

    def unsubscribe(self, sub_id: str) -> None:
        if not sub_id:
            return
        with self._lock:
            self._subs.pop(sub_id, None)

    def subscribe_sync(self, root_swarm_id: str | None = None) -> tuple[str, threading.Event]:
        """Register a thread-based wakeup Event for sync SSE waiters."""
        sub_id = uuid.uuid4().hex
        root_filter = str(root_swarm_id).strip() or None if root_swarm_id else None
        ev = threading.Event()
        with self._lock:
            self._sync_subs[sub_id] = (root_filter, ev)
        return sub_id, ev

    def unsubscribe_sync(self, sub_id: str) -> None:
        if not sub_id:
            return
        with self._lock:
            self._sync_subs.pop(sub_id, None)

    def _schedule_desktop_bridge(self, event_type: str, session_id: str, wire_payload: dict[str, Any], *, gen: int = 0) -> None:
        key = (session_id or "", event_type)
        if event_type in _COALESCE_EVENTS and session_id:
            with self._lock:
                cur_gen = self._stream_gen.get(session_id, 0)
                if gen < cur_gen:
                    return
                prev_pair = self._pending_bridge.get(key)
                delta = str(wire_payload.get("delta") or "")
                if prev_pair is not None and prev_pair[0] == cur_gen:
                    prev = prev_pair[1]
                    merged_delta = _tail_cap(str(prev.get("delta") or "") + delta, _MAX_COALESCED_CHUNK)
                    self._pending_bridge[key] = (cur_gen, {**prev, **wire_payload, "delta": merged_delta})
                else:
                    self._pending_bridge[key] = (cur_gen, dict(wire_payload))
                if key not in self._bridge_timers:
                    t = threading.Timer(_COALESCE_INTERVAL_S, self._flush_bridge_key, args=(key,))
                    t.daemon = True
                    self._bridge_timers[key] = t
                    t.start()
            return

        # Serialized immediate delivery gated by per-session stream_gen so stale deltas never overtake stream.clear.
        with self._bridge_emit_lock:
            to_flush: list[tuple[tuple[str, str], dict[str, Any]]] = []
            if session_id:
                with self._lock:
                    if event_type in ("tool.start", "tool.complete") and gen < self._stream_gen.get(session_id, 0):
                        return
                    for k in list(self._bridge_timers):
                        if k[0] == session_id:
                            tm = self._bridge_timers.pop(k, None)
                            if tm is not None:
                                tm.cancel()
                            pair = self._pending_bridge.pop(k, None)
                            if pair is not None and event_type != "stream.clear" and pair[0] == self._stream_gen.get(session_id, 0):
                                to_flush.append((k, pair[1]))
                    for k in list(self._pending_bridge):
                        if k[0] == session_id:
                            pair = self._pending_bridge.pop(k, None)
                            if pair is not None and event_type != "stream.clear" and pair[0] == self._stream_gen.get(session_id, 0):
                                to_flush.append((k, pair[1]))
            for k, pending in to_flush:
                _broadcast_desktop(k[1], pending)
            _broadcast_desktop(event_type, wire_payload)

    def _flush_bridge_key(self, key: tuple[str, str]) -> None:
        with self._bridge_emit_lock:
            sess_id = key[0]
            with self._lock:
                self._bridge_timers.pop(key, None)
                pair = self._pending_bridge.pop(key, None)
                if pair is None:
                    return
                gen, payload = pair
                if sess_id and gen != self._stream_gen.get(sess_id, 0):
                    return
            _broadcast_desktop(key[1], payload)

    def publish(
        self,
        event_type: str,
        *,
        root_swarm_id: str = "",
        scope_id: str = "",
        session_id: str = "",
        payload: dict[str, Any] | None = None,
    ) -> int:
        """Increment monotonic revs, notify WS/SSE subscribers, and bridge to Hermes Desktop."""
        safe_type = _safe_event_type(event_type)
        root_key = str(root_swarm_id or "").strip()
        scope_key = str(scope_id or "").strip()
        sess_key = str(session_id or "").strip()
        now = time.time()

        with self._lock:
            self._rev += 1
            rev = self._rev
            if root_key:
                root_rev = self._root_revs.get(root_key, 0) + 1
                self._root_revs[root_key] = root_rev
            else:
                root_rev = 0
            if sess_key and safe_type == "stream.clear":
                self._stream_gen[sess_key] = self._stream_gen.get(sess_key, 0) + 1
                if len(self._stream_gen) > _MAX_STREAM_SESSIONS * 2:
                    self._stream_gen.pop(next(iter(self._stream_gen)), None)
            sess_gen = self._stream_gen.get(sess_key, 0) if sess_key else 0
            matching_async = [
                (q, lp)
                for rf, q, lp in self._subs.values()
                if rf is None or (root_key and rf == root_key) or (scope_key and rf == scope_key)
            ]
            matching_sync = [
                ev
                for rf, ev in self._sync_subs.values()
                if rf is None or (root_key and rf == root_key) or (scope_key and rf == scope_key)
            ]

        event_obj: dict[str, Any] = dict(payload or {})
        event_obj.update(
            {
                "type": safe_type,
                "rev": rev,
                "root_rev": root_rev,
                "root_swarm_id": root_key,
                "scope_id": scope_key,
                "session_id": sess_key,
                "ts": now,
            }
        )

        for q, lp in matching_async:
            if lp is not None and not lp.is_closed():
                try:
                    lp.call_soon_threadsafe(_enqueue_coalesced, q, event_obj)
                except RuntimeError:
                    pass
            elif lp is None:
                # Only touch loop-unbound asyncio.Queue if we are currently inside a running loop thread.
                try:
                    cur_loop = asyncio.get_running_loop()
                except RuntimeError:
                    cur_loop = None
                if cur_loop is not None:
                    _enqueue_coalesced(q, event_obj)

        for ev in matching_sync:
            ev.set()

        self._schedule_desktop_bridge(safe_type, sess_key, event_obj, gen=sess_gen)
        return rev

    def shutdown(self) -> None:
        with self._lock:
            for tm in self._bridge_timers.values():
                try:
                    tm.cancel()
                except Exception:
                    pass
            self._bridge_timers.clear()
            self._pending_bridge.clear()


class LiveMemberStreamStore:
    """Thread-safe bounded LRU ring holding ephemeral live turn thinking/text/tool streams."""

    def __init__(self, max_sessions: int = _MAX_STREAM_SESSIONS) -> None:
        self._lock = threading.RLock()
        self._max = max(8, int(max_sessions or _MAX_STREAM_SESSIONS))
        self._entries: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()

    def _ensure_entry_locked(
        self,
        session_id: str,
        *,
        root_swarm_id: str = "",
        scope_id: str = "",
        now: float,
    ) -> dict[str, Any]:
        entry = self._entries.get(session_id)
        if entry is None:
            if len(self._entries) >= self._max:
                self._entries.popitem(last=False)
            entry = {
                "session_id": session_id,
                "root_swarm_id": str(root_swarm_id or ""),
                "scope_id": str(scope_id or ""),
                "phase": "thinking",
                "thinking_text": "",
                "thinking_started_ts": 0.0,
                "assistant_draft": "",
                "active_tools": {},
                "recent_tools": [],
                "turn_started_ts": now,
                "updated_ts": now,
            }
            self._entries[session_id] = entry
        else:
            self._entries.move_to_end(session_id)
            if root_swarm_id:
                entry["root_swarm_id"] = str(root_swarm_id)
            if scope_id:
                entry["scope_id"] = str(scope_id)
            if not entry.get("turn_started_ts"):
                entry["turn_started_ts"] = now
            entry["updated_ts"] = now
        return entry

    @staticmethod
    def _copy_entry(entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "session_id": entry["session_id"],
            "root_swarm_id": entry["root_swarm_id"],
            "scope_id": entry["scope_id"],
            "phase": entry["phase"],
            "thinking_text": entry["thinking_text"],
            "thinking_started_ts": float(entry.get("thinking_started_ts") or 0.0),
            "assistant_draft": entry["assistant_draft"],
            "active_tools": {k: dict(v) for k, v in entry["active_tools"].items()},
            "recent_tools": [dict(t) for t in entry["recent_tools"]],
            "turn_started_ts": float(entry.get("turn_started_ts") or 0.0),
            "updated_ts": float(entry.get("updated_ts") or 0.0),
        }

    def set_thinking(
        self,
        session_id: str,
        chunk: str,
        *,
        root_swarm_id: str = "",
        scope_id: str = "",
        append: bool = True,
    ) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        now = time.time()
        with self._lock:
            e = self._ensure_entry_locked(sid, root_swarm_id=root_swarm_id, scope_id=scope_id, now=now)
            txt = str(chunk or "")
            e["thinking_text"] = _tail_cap((e["thinking_text"] + txt) if append else txt)
            if not e["thinking_started_ts"]:
                e["thinking_started_ts"] = now
            if not e["active_tools"]:
                e["phase"] = "thinking"
            return self._copy_entry(e)

    def set_text(
        self,
        session_id: str,
        chunk: str,
        *,
        root_swarm_id: str = "",
        scope_id: str = "",
        append: bool = True,
    ) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        now = time.time()
        with self._lock:
            e = self._ensure_entry_locked(sid, root_swarm_id=root_swarm_id, scope_id=scope_id, now=now)
            txt = str(chunk or "")
            e["assistant_draft"] = _tail_cap((e["assistant_draft"] + txt) if append else txt)
            if not e["active_tools"]:
                e["phase"] = "streaming"
            return self._copy_entry(e)

    def tool_start(
        self,
        session_id: str,
        tool_call_id: str,
        tool_name: str,
        *,
        emoji: str = "",
        label: str = "",
        args_preview: str = "",
        root_swarm_id: str = "",
        scope_id: str = "",
    ) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        tid = str(tool_call_id or "").strip() or uuid.uuid4().hex[:10]
        now = time.time()
        with self._lock:
            e = self._ensure_entry_locked(sid, root_swarm_id=root_swarm_id, scope_id=scope_id, now=now)
            e["active_tools"][tid] = {
                "tool_call_id": tid,
                "tool_name": str(tool_name or ""),
                "emoji": str(emoji or ""),
                "label": str(label or tool_name or "Running tool"),
                "args_preview": str(args_preview or "")[:240],
                "started_ts": now,
            }
            e["phase"] = "tool_running"
            return self._copy_entry(e)

    def tool_end(
        self,
        session_id: str,
        tool_call_id: str,
        *,
        ok: bool = True,
        duration_s: float = 0.0,
        root_swarm_id: str = "",
        scope_id: str = "",
    ) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        tid = str(tool_call_id or "").strip()
        now = time.time()
        with self._lock:
            e = self._ensure_entry_locked(sid, root_swarm_id=root_swarm_id, scope_id=scope_id, now=now)
            removed = e["active_tools"].pop(tid, None) if tid else None
            if removed is None and not tid and e["active_tools"]:
                last_k = next(reversed(e["active_tools"]))
                removed = e["active_tools"].pop(last_k, None)
            if removed is not None:
                started = float(removed.get("started_ts") or now)
                dur = float(duration_s) if duration_s else max(0.0, now - started)
                e["recent_tools"].append(
                    {
                        **removed,
                        "ok": bool(ok),
                        "duration_s": round(dur, 3),
                        "ended_ts": now,
                    }
                )
                if len(e["recent_tools"]) > _MAX_RECENT_TOOLS:
                    e["recent_tools"] = e["recent_tools"][-_MAX_RECENT_TOOLS:]
            e["phase"] = "tool_running" if e["active_tools"] else "awaiting_tool"
            return self._copy_entry(e)

    def clear_session(self, session_id: str) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        with self._lock:
            old = self._entries.pop(sid, None)
            return self._copy_entry(old) if old is not None else None

    def snapshot(self, session_id: str) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        with self._lock:
            e = self._entries.get(sid)
            return self._copy_entry(e) if e is not None else None

    def snapshots_for_sessions(self, sids: Any) -> dict[str, dict[str, Any]]:
        wanted = [str(s).strip() for s in (sids or ()) if str(s or "").strip()]
        if not wanted:
            return {}
        with self._lock:
            out: dict[str, dict[str, Any]] = {}
            for sid in wanted:
                e = self._entries.get(sid)
                if e is not None:
                    out[sid] = self._copy_entry(e)
            return out

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def get(self, session_id: str, default: Any = None) -> Any:
        snap = self.snapshot(session_id)
        return snap if snap is not None else default

    def __getitem__(self, session_id: str) -> dict[str, Any]:
        snap = self.snapshot(session_id)
        if snap is None:
            raise KeyError(session_id)
        return snap

    def __contains__(self, session_id: object) -> bool:
        if not isinstance(session_id, str):
            return False
        with self._lock:
            return session_id in self._entries

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._entries.keys())


def _shared_state() -> types.ModuleType:
    existing = sys.modules.get(_SHARED_MOD_KEY)
    if existing is not None:
        return existing
    box = types.ModuleType(_SHARED_MOD_KEY)
    box.EVENT_HUB = EventHub()
    box.LIVE_MEMBER_STREAM = LiveMemberStreamStore()
    return sys.modules.setdefault(_SHARED_MOD_KEY, box)


_BOX = _shared_state()
EVENT_HUB: EventHub = _BOX.EVENT_HUB
LIVE_MEMBER_STREAM: LiveMemberStreamStore = _BOX.LIVE_MEMBER_STREAM


def stream_set_thinking(
    session_id: str,
    chunk: str,
    *,
    root_swarm_id: str = "",
    scope_id: str = "",
    append: bool = True,
) -> dict[str, Any] | None:
    snap = LIVE_MEMBER_STREAM.set_thinking(
        session_id,
        chunk,
        root_swarm_id=root_swarm_id,
        scope_id=scope_id,
        append=append,
    )
    if snap is not None:
        EVENT_HUB.publish(
            "reasoning.delta",
            root_swarm_id=snap["root_swarm_id"],
            scope_id=snap["scope_id"],
            session_id=session_id,
            payload={
                "delta": str(chunk or ""),
                "append": bool(append),
                "phase": snap["phase"],
                "thinking_started_ts": snap["thinking_started_ts"],
                "turn_started_ts": snap["turn_started_ts"],
            },
        )
    return snap


def stream_set_text(
    session_id: str,
    chunk: str,
    *,
    root_swarm_id: str = "",
    scope_id: str = "",
    append: bool = True,
) -> dict[str, Any] | None:
    snap = LIVE_MEMBER_STREAM.set_text(
        session_id,
        chunk,
        root_swarm_id=root_swarm_id,
        scope_id=scope_id,
        append=append,
    )
    if snap is not None:
        EVENT_HUB.publish(
            "stream.delta",
            root_swarm_id=snap["root_swarm_id"],
            scope_id=snap["scope_id"],
            session_id=session_id,
            payload={
                "delta": str(chunk or ""),
                "append": bool(append),
                "phase": snap["phase"],
                "turn_started_ts": snap["turn_started_ts"],
            },
        )
    return snap


def stream_tool_start(
    session_id: str,
    tool_call_id: str,
    tool_name: str,
    *,
    emoji: str = "",
    label: str = "",
    args_preview: str = "",
    root_swarm_id: str = "",
    scope_id: str = "",
) -> dict[str, Any] | None:
    snap = LIVE_MEMBER_STREAM.tool_start(
        session_id,
        tool_call_id,
        tool_name,
        emoji=emoji,
        label=label,
        args_preview=args_preview,
        root_swarm_id=root_swarm_id,
        scope_id=scope_id,
    )
    if snap is not None:
        tid = str(tool_call_id or "").strip()
        tool_entry = snap["active_tools"].get(tid) or next(reversed(snap["active_tools"].values()), {})
        EVENT_HUB.publish(
            "tool.start",
            root_swarm_id=snap["root_swarm_id"],
            scope_id=snap["scope_id"],
            session_id=session_id,
            payload={"phase": snap["phase"], **tool_entry},
        )
    return snap


def stream_tool_end(
    session_id: str,
    tool_call_id: str,
    *,
    ok: bool = True,
    duration_s: float = 0.0,
    root_swarm_id: str = "",
    scope_id: str = "",
) -> dict[str, Any] | None:
    snap = LIVE_MEMBER_STREAM.tool_end(
        session_id,
        tool_call_id,
        ok=ok,
        duration_s=duration_s,
        root_swarm_id=root_swarm_id,
        scope_id=scope_id,
    )
    if snap is not None:
        last_tool = snap["recent_tools"][-1] if snap["recent_tools"] else {"tool_call_id": str(tool_call_id or "")}
        EVENT_HUB.publish(
            "tool.complete",
            root_swarm_id=snap["root_swarm_id"],
            scope_id=snap["scope_id"],
            session_id=session_id,
            payload={"phase": snap["phase"], **last_tool, "ok": bool(ok)},
        )
    return snap


def stream_clear(
    session_id: str,
    *,
    root_swarm_id: str = "",
    scope_id: str = "",
    reason: str = "",
) -> None:
    old = LIVE_MEMBER_STREAM.clear_session(session_id)
    r_id = str(root_swarm_id or (old.get("root_swarm_id") if old else "") or "")
    s_id = str(scope_id or (old.get("scope_id") if old else "") or "")
    if session_id:
        EVENT_HUB.publish(
            "stream.clear",
            root_swarm_id=r_id,
            scope_id=s_id,
            session_id=session_id,
            payload={"reason": str(reason or "")},
        )


def stream_snapshot(session_id: str) -> dict[str, Any] | None:
    return LIVE_MEMBER_STREAM.snapshot(session_id)


def stream_snapshots_for_sessions(sids: Any) -> dict[str, dict[str, Any]]:
    return LIVE_MEMBER_STREAM.snapshots_for_sessions(sids)

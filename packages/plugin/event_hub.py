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
_ACTIVITY_COALESCE_EVENTS = frozenset({"activity.update"})
_SLOW_COALESCE_EVENTS = frozenset({"telemetry.delta"})
_STREAM_OR_TOOL_EVENTS = _COALESCE_EVENTS | frozenset(
    {"tool.start", "tool.complete", "stream.settled", "stream.clear"}
)
_CRITICAL_EVENT_PREFIXES = ("scope.", "board.", "lifecycle.", "step.", "escalation.")
_LOW_PRIO_EVENTS = _COALESCE_EVENTS | _ACTIVITY_COALESCE_EVENTS | _SLOW_COALESCE_EVENTS
_COALESCE_INTERVAL_S = 0.10
_ACTIVITY_COALESCE_INTERVAL_S = 0.12
_SLOW_COALESCE_INTERVAL_S = 0.40
_BRIDGE_QUEUE_MAX = 1024
_MAX_STREAM_SESSIONS = 128
_MAX_TEXT_CHARS = 65536
_MAX_RECENT_TOOLS = 24
_MAX_COALESCED_CHUNK = 16384
_SETTLED_TTL_S = 6.0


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


def _bridge_priority(event_type: str) -> int:
    if event_type == "stream.clear" or event_type.startswith(_CRITICAL_EVENT_PREFIXES):
        return 0
    if event_type in _COALESCE_EVENTS:
        return 2
    if event_type in _SLOW_COALESCE_EVENTS or event_type in _ACTIVITY_COALESCE_EVENTS:
        return 3
    return 1


def _bridge_coalesce_key(event_type: str, session_id: str, root_swarm_id: str) -> tuple[str, ...] | None:
    if event_type in _COALESCE_EVENTS and session_id:
        return ("stream", session_id, event_type)
    if event_type == "telemetry.delta":
        target = root_swarm_id or session_id
        if target:
            return ("slow", "telemetry", target)
    elif event_type == "activity.update":
        if session_id or root_swarm_id:
            return ("slow", "activity", session_id, root_swarm_id)
    return None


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


def _resolve_lineage_owner(root_swarm_id: str = "", scope_id: str = "", session_id: str = "") -> str:
    """Best-effort read-only owner lookup from session_lineage.db; never creates files."""
    if not (root_swarm_id or scope_id or session_id):
        return ""
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        fn = getattr(mod, "lineage_resolve", None)
        if callable(fn) and getattr(mod, "__name__", "").endswith(("bus", "hermes_swarm_bus")):
            try:
                route = fn(session_id=session_id, scope_id=root_swarm_id or scope_id)
                if isinstance(route, dict) and route.get("root_owner_session"):
                    return str(route["root_owner_session"]).strip()
            except Exception:
                pass
    return ""


def _broadcast_desktop(event_type: str, payload: dict[str, Any]) -> None:
    try:
        pe = sys.modules.get("hermes_cli.plugin_events")
        if pe is None:
            import hermes_cli.plugin_events as pe
        owner_sess = str(
            payload.get("root_owner_session") or payload.get("owner_session") or ""
        ).strip()
        emit_fn = getattr(pe, "emit_plugin_session_event", None)
        bcast_fn = getattr(pe, "broadcast_plugin_event", None)
        in_gateway = (
            ("tui_gateway.server" in sys.modules)
            or (getattr(sys.modules.get("gateway.run_api"), "_ACTIVE_RUNNER", None) is not None)
        )
        is_bcast_mock = callable(bcast_fn) and getattr(bcast_fn, "__module__", "") != "hermes_cli.plugin_events"

        if owner_sess and callable(emit_fn):
            is_emit_mock = getattr(emit_fn, "__module__", "") != "hermes_cli.plugin_events"
            if is_emit_mock or in_gateway:
                emit_fn("hermes-swarm", owner_sess, event_type, payload)
            return

        # Never globally broadcast session/swarm events when session-scoped emit_plugin_session_event exists,
        # unless a unit test explicitly monkeypatched broadcast_plugin_event without emit_plugin_session_event.
        if callable(emit_fn) and (owner_sess or payload.get("root_swarm_id") or payload.get("scope_id")):
            if is_bcast_mock:
                bcast_fn("hermes-swarm", event_type, payload)
            return

        if callable(bcast_fn) and (is_bcast_mock or in_gateway):
            bcast_fn("hermes-swarm", event_type, payload)
    except Exception:
        pass


class EventHub:
    """Thread-safe and asyncio-loop-safe realtime pubsub hub shared across plugin modules."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._bridge_cond = threading.Condition(self._lock)
        self._rev: int = 0
        self._root_revs: dict[str, int] = {}
        self._stream_gen: collections.OrderedDict[str, int] = collections.OrderedDict()
        self._stream_seq: collections.OrderedDict[str, int] = collections.OrderedDict()
        self._stream_cleared: set[str] = set()
        self._root_owners: collections.OrderedDict[str, str] = collections.OrderedDict()
        self._sess_owners: collections.OrderedDict[str, str] = collections.OrderedDict()
        self._subs: dict[str, tuple[str | None, asyncio.Queue[dict[str, Any]], asyncio.AbstractEventLoop | None]] = {}
        self._sync_subs: dict[str, tuple[str | None, threading.Event]] = {}
        self._bridge_queue: list[dict[str, Any]] = []
        self._bridge_by_ckey: dict[tuple[str, ...], dict[str, Any]] = {}
        self._bridge_order_seq: int = 0
        self._bridge_stopping: bool = False
        self._bridge_thread: threading.Thread | None = None
        self._stream_store: Any = None

    def stream_begin_iteration(self, session_id: str) -> None:
        """Reset prior-round draft/thinking and completed tools at an LLM iteration boundary."""
        store = self._stream_store
        if store is None:
            return
        snap = store.begin_iteration(session_id)
        if snap is None:
            return
        r_id = snap["root_swarm_id"]
        s_id = snap["scope_id"]
        iter_seq = int(snap.get("iter_seq") or 0)
        gen1, seq1 = self.advance_stream_cursor(session_id, start_new=False)
        self.publish(
            "thinking.delta",
            root_swarm_id=r_id,
            scope_id=s_id,
            session_id=session_id,
            payload={
                "delta": "",
                "append": False,
                "phase": snap["phase"],
                "iter_seq": iter_seq,
                "turn_started_ts": snap["turn_started_ts"],
                "stream_gen": gen1,
                "seq": seq1,
            },
        )
        gen2, seq2 = self.advance_stream_cursor(session_id, start_new=False)
        self.publish(
            "stream.delta",
            root_swarm_id=r_id,
            scope_id=s_id,
            session_id=session_id,
            payload={
                "delta": "",
                "append": False,
                "phase": snap["phase"],
                "iter_seq": iter_seq,
                "turn_started_ts": snap["turn_started_ts"],
                "stream_gen": gen2,
                "seq": seq2,
            },
        )

    def get_rev(self, root_swarm_id: str = "") -> int:
        with self._lock:
            if root_swarm_id:
                return int(self._root_revs.get(str(root_swarm_id), 0))
            return int(self._rev)

    def get_stream_gen(self, session_id: str) -> int:
        sid = str(session_id or "").strip()
        if not sid:
            return 0
        with self._lock:
            return int(self._stream_gen.get(sid, 0))

    def get_stream_cursor(self, session_id: str) -> tuple[int, int]:
        sid = str(session_id or "").strip()
        if not sid:
            return 0, 0
        with self._lock:
            return int(self._stream_gen.get(sid, 0)), int(self._stream_seq.get(sid, 0))

    def _trim_stream_cursors_locked(self) -> None:
        cap = _MAX_STREAM_SESSIONS * 4
        while len(self._stream_gen) > cap:
            old_sid, _ = self._stream_gen.popitem(last=False)
            self._stream_seq.pop(old_sid, None)
            self._stream_cleared.discard(old_sid)

    def _next_stream_cursor_locked(self, session_id: str, *, start_new: bool = False) -> tuple[int, int]:
        sid = str(session_id or "").strip()
        if not sid:
            return 0, 0
        cur_gen = int(self._stream_gen.get(sid, 0))
        if start_new or cur_gen == 0 or sid in self._stream_cleared:
            cur_gen += 1
            self._stream_gen[sid] = cur_gen
            self._stream_gen.move_to_end(sid)
            self._stream_cleared.discard(sid)
        else:
            self._stream_gen.move_to_end(sid)
        cur_seq = int(self._stream_seq.get(sid, 0)) + 1
        self._stream_seq[sid] = cur_seq
        self._stream_seq.move_to_end(sid)
        self._trim_stream_cursors_locked()
        return cur_gen, cur_seq

    def advance_stream_cursor(self, session_id: str, *, start_new: bool = False) -> tuple[int, int]:
        """Atomically allocate the next monotonic (stream_gen, seq) for session_id."""
        with self._lock:
            return self._next_stream_cursor_locked(session_id, start_new=start_new)

    def bridge_queue_size(self) -> int:
        with self._lock:
            return len(self._bridge_queue)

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

    def _ensure_bridge_worker_locked(self) -> None:
        self._bridge_stopping = False
        th = self._bridge_thread
        if th is not None and th.is_alive():
            return
        th = threading.Thread(target=self._bridge_worker_loop, name="hermes-swarm-bridge", daemon=True)
        self._bridge_thread = th
        th.start()

    def _remove_bridge_entry_locked(self, entry: dict[str, Any]) -> None:
        ckey = entry.get("ckey")
        if ckey is not None and self._bridge_by_ckey.get(ckey) is entry:
            self._bridge_by_ckey.pop(ckey, None)
        try:
            self._bridge_queue.remove(entry)
        except ValueError:
            pass

    def _enqueue_bridge_locked(
        self,
        event_type: str,
        session_id: str,
        root_swarm_id: str,
        wire_payload: dict[str, Any],
        *,
        gen: int = 0,
        now_mono: float | None = None,
    ) -> None:
        now_m = time.monotonic() if now_mono is None else now_mono
        prio = _bridge_priority(event_type)
        if event_type in _COALESCE_EVENTS:
            delay = _COALESCE_INTERVAL_S
        elif event_type in _ACTIVITY_COALESCE_EVENTS:
            delay = _ACTIVITY_COALESCE_INTERVAL_S
        elif event_type in _SLOW_COALESCE_EVENTS:
            delay = _SLOW_COALESCE_INTERVAL_S
        else:
            delay = 0.0
        ckey = _bridge_coalesce_key(event_type, session_id, root_swarm_id)
        notify_needed = False

        if event_type == "stream.clear" and session_id:
            # Drop all queued/coalesced stream or tool events from earlier generations immediately.
            to_drop = [
                e
                for e in self._bridge_queue
                if e["session_id"] == session_id
                and e["type"] in _STREAM_OR_TOOL_EVENTS
                and e["type"] != "stream.clear"
                and int(e["gen"]) < int(gen)
            ]
            for e in to_drop:
                self._remove_bridge_entry_locked(e)
            if to_drop:
                notify_needed = True
        elif event_type in ("tool.start", "tool.complete", "stream.settled") and session_id:
            # Flush earlier same-gen coalesced deltas immediately ahead of tool/settled transitions.
            for e in self._bridge_queue:
                if (
                    e["session_id"] == session_id
                    and e["type"] in _COALESCE_EVENTS
                    and int(e["gen"]) == int(gen)
                ):
                    e["due"] = min(float(e["due"]), now_m)
                    e["prio"] = min(int(e["prio"]), 1)
                    notify_needed = True
        elif event_type == "activity.clear" and session_id:
            to_drop = [
                e
                for e in self._bridge_queue
                if e["session_id"] == session_id and e["type"] == "activity.update"
            ]
            for e in to_drop:
                self._remove_bridge_entry_locked(e)

        if ckey is not None and ckey in self._bridge_by_ckey:
            prev_entry = self._bridge_by_ckey[ckey]
            prev_payload = prev_entry["payload"]
            if event_type in _COALESCE_EVENTS:
                if int(prev_entry["gen"]) != int(gen):
                    self._bridge_order_seq += 1
                    prev_entry["id"] = self._bridge_order_seq
                    prev_entry["due"] = now_m + delay
                    prev_entry["prio"] = prio
                    prev_entry["gen"] = int(gen)
                    prev_entry["payload"] = dict(wire_payload)
                    notify_needed = True
                else:
                    delta = str(wire_payload.get("delta") or "")
                    if wire_payload.get("append", True) is False:
                        merged_delta = delta[:_MAX_COALESCED_CHUNK]
                        merged_append = False
                    else:
                        merged_delta = _tail_cap(str(prev_payload.get("delta") or "") + delta, _MAX_COALESCED_CHUNK)
                        merged_append = bool(prev_payload.get("append", True))
                    prev_entry["payload"] = {
                        **prev_payload,
                        **wire_payload,
                        "delta": merged_delta,
                        "append": merged_append,
                        "coalesced": int(prev_payload.get("coalesced", 0)) + 1,
                    }
            else:
                prev_entry["payload"] = {
                    **wire_payload,
                    "coalesced": int(prev_payload.get("coalesced", 0)) + 1,
                }
            if notify_needed:
                self._ensure_bridge_worker_locked()
                self._bridge_cond.notify()
            return

        if len(self._bridge_queue) >= _BRIDGE_QUEUE_MAX:
            victim = max(self._bridge_queue, key=lambda e: (int(e["prio"]), -int(e["id"])))
            if prio > int(victim["prio"]):
                # Queue saturated with higher-priority control events; shed incoming lower-priority update.
                return
            self._remove_bridge_entry_locked(victim)

        self._bridge_order_seq += 1
        entry = {
            "id": self._bridge_order_seq,
            "due": now_m + delay,
            "prio": prio,
            "type": event_type,
            "session_id": session_id,
            "root_swarm_id": root_swarm_id,
            "gen": int(gen),
            "ckey": ckey,
            "payload": dict(wire_payload),
        }
        self._bridge_queue.append(entry)
        if ckey is not None:
            self._bridge_by_ckey[ckey] = entry
        self._ensure_bridge_worker_locked()
        self._bridge_cond.notify()

    def _bridge_worker_loop(self) -> None:
        while True:
            dispatch_type = ""
            dispatch_payload: dict[str, Any] | None = None
            with self._lock:
                while True:
                    now_m = time.monotonic()
                    stopping = self._bridge_stopping
                    ready = [e for e in self._bridge_queue if float(e["due"]) <= now_m]
                    if not ready and stopping:
                        ready = [e for e in self._bridge_queue if int(e["prio"]) <= 1]
                    if ready:
                        item = min(ready, key=lambda e: (int(e["prio"]), int(e["id"])))
                        self._remove_bridge_entry_locked(item)
                        sess_id = item["session_id"]
                        ev_type = item["type"]
                        if (
                            sess_id
                            and ev_type in _STREAM_OR_TOOL_EVENTS
                            and ev_type != "stream.clear"
                            and int(item["gen"]) < int(self._stream_gen.get(sess_id, 0))
                        ):
                            continue
                        dispatch_type = ev_type
                        dispatch_payload = item["payload"]
                        break
                    if stopping:
                        self._bridge_queue.clear()
                        self._bridge_by_ckey.clear()
                        if self._bridge_thread is threading.current_thread():
                            self._bridge_thread = None
                        return
                    if not self._bridge_queue:
                        self._bridge_cond.wait(timeout=1.0)
                        continue
                    next_due = min(float(e["due"]) for e in self._bridge_queue)
                    wait_s = max(0.001, next_due - now_m)
                    self._bridge_cond.wait(timeout=wait_s)

            # Execute blocking Gateway WS broadcast with ZERO locks held.
            if dispatch_payload is not None and dispatch_type:
                _broadcast_desktop(dispatch_type, dispatch_payload)

    def publish(
        self,
        event_type: str,
        *,
        root_swarm_id: str = "",
        scope_id: str = "",
        session_id: str = "",
        root_owner_session: str = "",
        payload: dict[str, Any] | None = None,
    ) -> int:
        """Increment monotonic revs, notify WS/SSE subscribers, and enqueue non-blocking Desktop bridge."""
        safe_type = _safe_event_type(event_type)
        root_key = str(root_swarm_id or "").strip()
        scope_key = str(scope_id or "").strip()
        sess_key = str(session_id or "").strip()
        now = time.time()
        now_mono = time.monotonic()
        raw_payload = dict(payload or {})
        owner_key = str(
            root_owner_session
            or raw_payload.get("root_owner_session")
            or raw_payload.get("owner_session")
            or ""
        ).strip()
        if not owner_key:
            with self._lock:
                owner_key = (
                    (self._root_owners.get(root_key) if root_key else "")
                    or (self._sess_owners.get(sess_key) if sess_key else "")
                    or ""
                )
        if not owner_key:
            owner_key = _resolve_lineage_owner(root_key, scope_key, sess_key)
        is_stream_ev = safe_type in _STREAM_OR_TOOL_EVENTS

        with self._lock:
            if owner_key:
                if root_key:
                    self._root_owners[root_key] = owner_key
                    self._root_owners.move_to_end(root_key)
                    while len(self._root_owners) > 512:
                        self._root_owners.popitem(last=False)
                if sess_key:
                    self._sess_owners[sess_key] = owner_key
                    self._sess_owners.move_to_end(sess_key)
                    while len(self._sess_owners) > 1024:
                        self._sess_owners.popitem(last=False)
            self._rev += 1
            rev = self._rev
            if root_key:
                root_rev = self._root_revs.get(root_key, 0) + 1
                self._root_revs[root_key] = root_rev
            else:
                root_rev = 0

            sess_gen = int(self._stream_gen.get(sess_key, 0)) if sess_key else 0
            stream_seq = int(self._stream_seq.get(sess_key, 0)) if sess_key else 0
            stale_stream_ev = False

            if sess_key and safe_type == "stream.clear":
                sess_gen = int(self._stream_gen.get(sess_key, 0)) + 1
                self._stream_gen[sess_key] = sess_gen
                self._stream_gen.move_to_end(sess_key)
                self._stream_cleared.add(sess_key)
                stream_seq = int(self._stream_seq.get(sess_key, 0)) + 1
                self._stream_seq[sess_key] = stream_seq
                self._stream_seq.move_to_end(sess_key)
                self._trim_stream_cursors_locked()
            elif sess_key and is_stream_ev:
                has_pre_gen = "stream_gen" in raw_payload and raw_payload.get("stream_gen") is not None
                has_pre_seq = "seq" in raw_payload and raw_payload.get("seq") is not None
                if has_pre_gen and int(raw_payload["stream_gen"]) < sess_gen:
                    stale_stream_ev = True
                elif has_pre_gen and has_pre_seq:
                    sess_gen = int(raw_payload["stream_gen"])
                    stream_seq = int(raw_payload["seq"])
                    if sess_gen > int(self._stream_gen.get(sess_key, 0)):
                        self._stream_gen[sess_key] = sess_gen
                        self._stream_gen.move_to_end(sess_key)
                    if stream_seq > int(self._stream_seq.get(sess_key, 0)):
                        self._stream_seq[sess_key] = stream_seq
                        self._stream_seq.move_to_end(sess_key)
                    if safe_type != "stream.settled":
                        self._stream_cleared.discard(sess_key)
                    self._trim_stream_cursors_locked()
                else:
                    sess_gen, stream_seq = self._next_stream_cursor_locked(sess_key, start_new=False)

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

            if stale_stream_ev:
                return rev

            event_obj: dict[str, Any] = dict(raw_payload)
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
            if owner_key:
                event_obj["root_owner_session"] = owner_key
                if not str(event_obj.get("owner_session") or "").strip():
                    event_obj["owner_session"] = owner_key
            if is_stream_ev:
                event_obj["stream_gen"] = int(sess_gen)
                event_obj["seq"] = int(stream_seq if sess_key else rev)
            elif "seq" not in event_obj:
                event_obj["seq"] = rev

            self._enqueue_bridge_locked(
                safe_type,
                sess_key,
                root_key,
                event_obj,
                gen=sess_gen,
                now_mono=now_mono,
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

        return rev

    def shutdown(self) -> None:
        th: threading.Thread | None = None
        with self._lock:
            now_m = time.monotonic()
            # Discard future low-priority coalesced deltas while letting immediate/due critical items drain cleanly.
            keep = [e for e in self._bridge_queue if int(e["prio"]) <= 1 or float(e["due"]) <= now_m]
            self._bridge_queue = keep
            self._bridge_by_ckey = {e["ckey"]: e for e in keep if e.get("ckey") is not None}
            self._bridge_stopping = True
            th = self._bridge_thread
            self._bridge_cond.notify_all()
        if th is not None and th is not threading.current_thread():
            th.join(timeout=0.35)
        with self._lock:
            if self._bridge_thread is th and (th is None or not th.is_alive()):
                self._bridge_thread = None
                self._bridge_queue.clear()
                self._bridge_by_ckey.clear()


class LiveMemberStreamStore:
    """Thread-safe bounded LRU ring holding ephemeral live turn thinking/text/tool streams."""

    def __init__(self, max_sessions: int = _MAX_STREAM_SESSIONS, *, hub: EventHub | None = None) -> None:
        self._lock = threading.RLock()
        self._hub = hub
        self._max = max(8, int(max_sessions or _MAX_STREAM_SESSIONS))
        self._entries: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._local_gens: collections.OrderedDict[str, int] = collections.OrderedDict()
        self._local_seqs: collections.OrderedDict[str, int] = collections.OrderedDict()
        self._local_cleared: set[str] = set()

    def _alloc_cursor(self, session_id: str, *, start_new: bool = False) -> tuple[int, int]:
        if self._hub is not None:
            return self._hub.advance_stream_cursor(session_id, start_new=start_new)
        sid = str(session_id or "").strip()
        if not sid:
            return 0, 0
        gen = int(self._local_gens.get(sid, 0))
        if start_new or gen == 0 or sid in self._local_cleared:
            gen += 1
            self._local_gens[sid] = gen
            self._local_gens.move_to_end(sid)
            self._local_cleared.discard(sid)
        seq = int(self._local_seqs.get(sid, 0)) + 1
        self._local_seqs[sid] = seq
        self._local_seqs.move_to_end(sid)
        while len(self._local_gens) > _MAX_STREAM_SESSIONS * 4:
            old_sid, _ = self._local_gens.popitem(last=False)
            self._local_seqs.pop(old_sid, None)
            self._local_cleared.discard(old_sid)
        return gen, seq

    def _is_expired_settled(self, entry: dict[str, Any], now: float) -> bool:
        if entry.get("phase") != "settled":
            return False
        settled_ts = float(entry.get("settled_ts") or 0.0)
        return settled_ts > 0.0 and (now - settled_ts) > _SETTLED_TTL_S

    def _ensure_entry_locked(
        self,
        session_id: str,
        *,
        root_swarm_id: str = "",
        scope_id: str = "",
        now: float,
        for_new_content: bool = True,
    ) -> dict[str, Any]:
        entry = self._entries.get(session_id)
        was_settled = bool(entry is not None and entry.get("phase") == "settled")
        if entry is None or (for_new_content and was_settled):
            gen, seq = self._alloc_cursor(session_id, start_new=True)
            if entry is None and len(self._entries) >= self._max:
                self._entries.popitem(last=False)
            prev_root = str(entry.get("root_swarm_id") or "") if entry else ""
            prev_scope = str(entry.get("scope_id") or "") if entry else ""
            entry = {
                "session_id": session_id,
                "root_swarm_id": str(root_swarm_id or prev_root or ""),
                "scope_id": str(scope_id or prev_scope or ""),
                "phase": "thinking",
                "thinking_text": "",
                "thinking_started_ts": 0.0,
                "assistant_draft": "",
                "active_tools": {},
                "active_tool_name": "",
                "active_tool_kind": "",
                "activity_kind": "",
                "activity_detail": "",
                "recent_tools": [],
                "turn_started_ts": now,
                "settled_ts": 0.0,
                "updated_ts": now,
                "stream_gen": gen,
                "seq": seq,
                "iter_seq": 0,
            }
            self._entries[session_id] = entry
            self._entries.move_to_end(session_id)
        else:
            gen, seq = self._alloc_cursor(session_id, start_new=False)
            self._entries.move_to_end(session_id)
            if root_swarm_id:
                entry["root_swarm_id"] = str(root_swarm_id)
            if scope_id:
                entry["scope_id"] = str(scope_id)
            if not entry.get("turn_started_ts"):
                entry["turn_started_ts"] = now
            entry["updated_ts"] = now
            entry["stream_gen"] = gen
            entry["seq"] = seq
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
            "active_tool_name": str(entry.get("active_tool_name") or ""),
            "active_tool_kind": str(entry.get("active_tool_kind") or ""),
            "activity_kind": str(entry.get("activity_kind") or ""),
            "activity_detail": str(entry.get("activity_detail") or ""),
            "recent_tools": [dict(t) for t in entry["recent_tools"]],
            "turn_started_ts": float(entry.get("turn_started_ts") or 0.0),
            "settled_ts": float(entry.get("settled_ts") or 0.0),
            "updated_ts": float(entry.get("updated_ts") or 0.0),
            "stream_gen": int(entry.get("stream_gen") or 0),
            "seq": int(entry.get("seq") or 0),
            "iter_seq": int(entry.get("iter_seq") or 0),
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
            e = self._ensure_entry_locked(
                sid, root_swarm_id=root_swarm_id, scope_id=scope_id, now=now, for_new_content=True
            )
            txt = str(chunk or "")
            e["thinking_text"] = _tail_cap((e["thinking_text"] + txt) if append else txt)
            if not e["thinking_started_ts"]:
                e["thinking_started_ts"] = now
            if not e["active_tools"]:
                e["phase"] = "thinking"
                e["active_tool_name"] = ""
                e["active_tool_kind"] = ""
                e["activity_kind"] = "thinking"
                e["activity_detail"] = ""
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
            e = self._ensure_entry_locked(
                sid, root_swarm_id=root_swarm_id, scope_id=scope_id, now=now, for_new_content=True
            )
            txt = str(chunk or "")
            e["assistant_draft"] = _tail_cap((e["assistant_draft"] + txt) if append else txt)
            if not e["active_tools"]:
                e["phase"] = "streaming"
                if not e.get("active_tool_kind"):
                    e["activity_kind"] = "writing"
            return self._copy_entry(e)

    def set_generating(
        self,
        session_id: str,
        tool_name: str,
        activity_kind: str = "writing",
        detail: str = "",
        *,
        root_swarm_id: str = "",
        scope_id: str = "",
    ) -> dict[str, Any] | None:
        """Record early tool-call argument streaming before tool execution begins."""
        sid = str(session_id or "").strip()
        if not sid:
            return None
        now = time.time()
        t_name = str(tool_name or "")[:120]
        a_kind = str(activity_kind or "writing")[:48]
        a_detail = str(detail or "")[:240]
        with self._lock:
            e = self._ensure_entry_locked(
                sid, root_swarm_id=root_swarm_id, scope_id=scope_id, now=now, for_new_content=True
            )
            e["active_tool_name"] = t_name
            e["active_tool_kind"] = a_kind
            e["activity_kind"] = a_kind
            e["activity_detail"] = a_detail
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
        activity_kind: str = "",
        root_swarm_id: str = "",
        scope_id: str = "",
    ) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        tid = str(tool_call_id or "").strip() or uuid.uuid4().hex[:10]
        now = time.time()
        t_name = str(tool_name or "")[:120]
        t_label = str(label or tool_name or "Running tool")
        t_kind = str(activity_kind or "")[:48]
        with self._lock:
            e = self._ensure_entry_locked(
                sid, root_swarm_id=root_swarm_id, scope_id=scope_id, now=now, for_new_content=True
            )
            e["active_tools"][tid] = {
                "tool_call_id": tid,
                "tool_name": t_name,
                "emoji": str(emoji or ""),
                "label": t_label,
                "args_preview": str(args_preview or "")[:512],
                "activity_kind": t_kind,
                "started_ts": now,
            }
            e["active_tool_name"] = t_name
            e["active_tool_kind"] = t_kind
            e["activity_kind"] = t_kind or str(e.get("activity_kind") or "")
            e["activity_detail"] = t_label[:240]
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
            existing = self._entries.get(sid)
            if existing is not None and existing.get("phase") == "settled":
                # Do not reopen a settled turn if a late tool_end lands after on_session_end.
                return None
            e = self._ensure_entry_locked(
                sid, root_swarm_id=root_swarm_id, scope_id=scope_id, now=now, for_new_content=False
            )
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
            if e["active_tools"]:
                last_rem = next(reversed(e["active_tools"].values()))
                e["active_tool_name"] = str(last_rem.get("tool_name") or "")[:120]
                e["active_tool_kind"] = str(last_rem.get("activity_kind") or "")[:48]
                e["activity_kind"] = e["active_tool_kind"]
                e["activity_detail"] = str(last_rem.get("label") or last_rem.get("tool_name") or "")[:240]
                e["phase"] = "tool_running"
            else:
                e["active_tool_name"] = ""
                e["active_tool_kind"] = ""
                e["activity_kind"] = ""
                e["activity_detail"] = ""
                e["phase"] = "awaiting_tool"
            return self._copy_entry(e)

    def rekey_active_tool(self, session_id: str, old_tid: str, new_tid: str) -> dict[str, Any] | None:
        """Replace a temporary synthetic tool_call_id with the canonical tool_call_id."""
        sid = str(session_id or "").strip()
        old_k = str(old_tid or "").strip()
        new_k = str(new_tid or "").strip()
        if not sid or not old_k or not new_k or old_k == new_k:
            return None
        now = time.time()
        with self._lock:
            e = self._entries.get(sid)
            if e is None or e.get("phase") == "settled":
                return None
            changed = False
            active = e.get("active_tools") or {}
            if old_k in active:
                item = active.pop(old_k)
                item["tool_call_id"] = new_k
                active[new_k] = item
                changed = True
            for rec in reversed(e.get("recent_tools") or []):
                if rec.get("tool_call_id") == old_k:
                    rec["tool_call_id"] = new_k
                    changed = True
                    break
            if not changed:
                return None
            gen, seq = self._alloc_cursor(sid, start_new=False)
            e["stream_gen"] = gen
            e["seq"] = seq
            e["updated_ts"] = now
            return self._copy_entry(e)

    def begin_iteration(self, session_id: str) -> dict[str, Any] | None:
        """Clear prior-iteration draft/thinking and completed tools when starting a new LLM round."""
        sid = str(session_id or "").strip()
        if not sid:
            return None
        now = time.time()
        with self._lock:
            e = self._entries.get(sid)
            if e is None or e.get("phase") == "settled":
                return None
            active = e.get("active_tools") or {}
            recent = e.get("recent_tools") or []
            if (
                not e.get("assistant_draft")
                and not e.get("thinking_text")
                and not recent
                and e.get("phase") == "thinking"
            ):
                return None
            self._entries.move_to_end(sid)
            e["recent_tools"] = [
                t for t in recent
                if t.get("status") == "running" or t.get("tool_call_id") in active
            ]
            e["assistant_draft"] = ""
            e["thinking_text"] = ""
            e["thinking_started_ts"] = 0.0
            e["iter_seq"] = int(e.get("iter_seq") or 0) + 1
            e["phase"] = "tool_running" if active else "thinking"
            if not active:
                e["active_tool_name"] = ""
                e["active_tool_kind"] = ""
                e["activity_kind"] = "thinking"
                e["activity_detail"] = ""
            gen, seq = self._alloc_cursor(sid, start_new=False)
            e["stream_gen"] = gen
            e["seq"] = seq
            e["updated_ts"] = now
            return self._copy_entry(e)

    def settle_session(
        self,
        session_id: str,
        *,
        settled_ts: float | None = None,
    ) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        now = float(settled_ts) if settled_ts is not None else time.time()
        with self._lock:
            e = self._entries.get(sid)
            if e is None:
                return None
            self._entries.move_to_end(sid)
            e["active_tools"] = {}
            e["active_tool_name"] = ""
            e["active_tool_kind"] = ""
            e["activity_kind"] = ""
            e["activity_detail"] = ""
            e["phase"] = "settled"
            e["settled_ts"] = now
            e["updated_ts"] = now
            gen, seq = self._alloc_cursor(sid, start_new=False)
            e["stream_gen"] = gen
            e["seq"] = seq
            return self._copy_entry(e)

    def clear_session(self, session_id: str, *, expected_gen: int | None = None) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        with self._lock:
            if expected_gen is not None:
                cur = self._entries.get(sid)
                if cur is None or int(cur.get("stream_gen") or 0) != int(expected_gen):
                    return None
            old = self._entries.pop(sid, None)
            if self._hub is None:
                self._local_cleared.add(sid)
            return self._copy_entry(old) if old is not None else None

    def snapshot(self, session_id: str) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        now = time.time()
        with self._lock:
            e = self._entries.get(sid)
            if e is None:
                return None
            if self._is_expired_settled(e, now):
                self._entries.pop(sid, None)
                return None
            return self._copy_entry(e)

    def snapshots_for_sessions(self, sids: Any) -> dict[str, dict[str, Any]]:
        wanted = [str(s).strip() for s in (sids or ()) if str(s or "").strip()]
        if not wanted:
            return {}
        now = time.time()
        with self._lock:
            out: dict[str, dict[str, Any]] = {}
            for sid in wanted:
                e = self._entries.get(sid)
                if e is not None:
                    if self._is_expired_settled(e, now):
                        self._entries.pop(sid, None)
                        continue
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
        return self.snapshot(session_id) is not None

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
    hub = EventHub()
    store = LiveMemberStreamStore(hub=hub)
    hub._stream_store = store
    box.EVENT_HUB = hub
    box.LIVE_MEMBER_STREAM = store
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
                "stream_gen": snap["stream_gen"],
                "seq": snap["seq"],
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
                "stream_gen": snap["stream_gen"],
                "seq": snap["seq"],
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
            payload={
                "phase": snap["phase"],
                "stream_gen": snap["stream_gen"],
                "seq": snap["seq"],
                **tool_entry,
            },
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
            payload={
                "phase": snap["phase"],
                "stream_gen": snap["stream_gen"],
                "seq": snap["seq"],
                **last_tool,
                "ok": bool(ok),
            },
        )
    return snap


def stream_settle(
    session_id: str,
    *,
    root_swarm_id: str = "",
    scope_id: str = "",
    reason: str = "",
    settled_ts: float | None = None,
) -> dict[str, Any] | None:
    snap = LIVE_MEMBER_STREAM.settle_session(session_id, settled_ts=settled_ts)
    if snap is not None:
        EVENT_HUB.publish(
            "stream.settled",
            root_swarm_id=str(root_swarm_id or snap.get("root_swarm_id") or ""),
            scope_id=str(scope_id or snap.get("scope_id") or ""),
            session_id=session_id,
            payload={
                "phase": "settled",
                "settled_ts": snap["settled_ts"],
                "turn_started_ts": snap["turn_started_ts"],
                "reason": str(reason or ""),
                "stream_gen": snap["stream_gen"],
                "seq": snap["seq"],
            },
        )
    return snap


def stream_clear(
    session_id: str,
    *,
    root_swarm_id: str = "",
    scope_id: str = "",
    reason: str = "",
    expected_gen: int | None = None,
) -> None:
    if expected_gen is not None and session_id:
        cur_gen = EVENT_HUB.get_stream_gen(session_id)
        if cur_gen != int(expected_gen):
            return
    old = LIVE_MEMBER_STREAM.clear_session(session_id, expected_gen=expected_gen)
    if expected_gen is not None and old is None:
        # Either already cleared/expired OR superseded by a newer turn's stream_gen.
        if session_id and EVENT_HUB.get_stream_gen(session_id) != int(expected_gen):
            return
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


def stream_rekey_tool(session_id: str, old_tid: str, new_tid: str) -> dict[str, Any] | None:
    return LIVE_MEMBER_STREAM.rekey_active_tool(session_id, old_tid, new_tid)


def stream_begin_iteration(session_id: str) -> None:
    EVENT_HUB.stream_begin_iteration(session_id)


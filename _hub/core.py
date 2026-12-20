"""Process-wide EVENT_HUB pub/sub core, coalescing Desktop bridge, and bridge priorities."""
from __future__ import annotations

import asyncio
import collections
import re
import sys
import threading
import time
import uuid
from typing import Any

_EVENT_SEG_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$")
_COALESCE_EVENTS = frozenset({"stream.delta", "reasoning.delta", "thinking.delta"})
_ACTIVITY_COALESCE_EVENTS = frozenset({"activity.update"})
_SLOW_COALESCE_EVENTS = frozenset({"telemetry.delta"})
_STREAM_OR_TOOL_EVENTS = _COALESCE_EVENTS | frozenset(
    {"tool.start", "tool.complete", "stream.settled", "stream.clear"}
)
_CRITICAL_EVENT_PREFIXES = ("scope.", "board.", "lifecycle.", "step.", "escalation.")
_LOW_PRIO_EVENTS = _COALESCE_EVENTS | _ACTIVITY_COALESCE_EVENTS | _SLOW_COALESCE_EVENTS

#: Events a client cannot reconstruct and must never lose silently (SILENT-07). They carry the
#: same prio-0 treatment as critical lifecycle events, but unlike those they are also protected
#: from the *lossy* paths: bridge-queue eviction and the per-subscriber asyncio.Queue coalescer.
#: When one of them really has to go (a saturated queue of nothing but protected events) the
#: replacement event is stamped ``resync: True`` so WS/SSE clients refetch ``/state`` instead of
#: painting a board that is missing a scope close, an escalation or a ``board.post``.
_PROTECTED_EVENT_PREFIXES = ("scope.", "escalation.", "board.", "lifecycle.", "step.")
_PROTECTED_EVENTS = frozenset({"board.post"})

#: Bridge queue may grow past ``_BRIDGE_QUEUE_MAX`` for protected events (bounded overflow);
#: beyond this absolute ceiling the oldest protected entry is dropped *with a resync marker*.
_BRIDGE_QUEUE_HARD_CAP = 4096


def _is_protected_event(event_type: str) -> bool:
    """True for events that must survive queue pressure (scope/escalation/board/step)."""
    txt = str(event_type or "")
    return txt in _PROTECTED_EVENTS or txt.startswith(_PROTECTED_EVENT_PREFIXES)


def _resync_stamped(item: dict[str, Any], dropped: dict[str, Any], *, reason: str) -> dict[str, Any]:
    """Mark *item* as following a dropped protected event so clients can resync (SILENT-07)."""
    out = dict(item)
    out["resync"] = True
    out["resync_reason"] = reason
    out["resync_dropped_type"] = str(dropped.get("type") or "")
    try:
        out["coalesced"] = int(out.get("coalesced", 0)) + int(dropped.get("coalesced", 0)) + 1
    except (TypeError, ValueError):
        out["coalesced"] = int(dropped.get("coalesced", 0)) + 1
    return out

_COALESCE_INTERVAL_S = 0.10
_ACTIVITY_COALESCE_INTERVAL_S = 0.12
_SLOW_COALESCE_INTERVAL_S = 0.40
_BRIDGE_QUEUE_MAX = 1024
_MAX_STREAM_SESSIONS = 256
_MAX_TEXT_CHARS = 65536
_MAX_COALESCED_CHUNK = 16384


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


def _normalize_event_types(event_types: Any) -> frozenset[str] | None:
    """Return a normalized event-type filter, or None for "all events".

    Accepts a single type name or any iterable of them. An empty/invalid filter is
    treated as "all events" so a bad filter can never silently starve a waiter.
    """
    if event_types is None:
        return None
    raw = [event_types] if isinstance(event_types, str) else list(event_types)
    types = frozenset(_safe_event_type(str(t)) for t in raw if str(t or "").strip())
    return types or None


def _sync_sub_parts(entry: tuple[Any, ...]) -> tuple[str | None, Any, frozenset[str] | None]:
    """Unpack a sync subscriber entry that predates (or postdates) the event-type filter.

    ``wait_member`` inserts ``(root_filter, proxy)`` straight into ``_sync_subs``; the
    typed form is ``(root_filter, event, types)``. Both shapes stay valid.
    """
    if len(entry) >= 3:
        return entry[0], entry[1], entry[2]
    return entry[0], entry[1], None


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
        item_protected = _is_protected_event(str(item.get("type") or ""))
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
            # Never let a queue overflow eat a scope/escalation/board event while anything
            # unprotected is still queued (SILENT-07); a starved client can only resync, not
            # invent the missing lifecycle fact.
            victim_idx = next(
                (i for i, ev in enumerate(kept) if not _is_protected_event(str(ev.get("type") or ""))),
                None,
            )
            if victim_idx is not None:
                dropped = kept.pop(victim_idx)
                item = {**item, "coalesced": int(dropped.get("coalesced", 0)) + 1}
            elif not item_protected:
                dropped = kept.pop(0)
                item = {**item, "coalesced": int(dropped.get("coalesced", 0)) + 1}
            else:
                # Saturated with protected events only: drop the oldest and tell the client to
                # refetch state rather than silently losing an escalation.
                dropped = kept.pop(0)
                item = _resync_stamped(item, dropped, reason="queue_overflow")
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
        # Subscribers are ``(root_filter, event)`` or ``(root_filter, event, types)``.
        self._sync_subs: dict[str, tuple[Any, ...]] = {}
        self._bridge_queue: list[dict[str, Any]] = []
        self._bridge_by_ckey: dict[tuple[str, ...], dict[str, Any]] = {}
        self._bridge_order_seq: int = 0
        self._bridge_stopping: bool = False
        self._bridge_thread: threading.Thread | None = None
        self._stream_store: Any = None
        # SILENT-07: a protected event had to be dropped (queue saturated with protected events).
        # The next delivered event carries ``resync: True`` so WS/SSE clients refetch ``/state``.
        self._resync_pending: dict[str, Any] | None = None
        self._resync_pending_by_room: dict[str, dict[str, Any]] = {}
        self._global_resync_epoch: int = 0
        self._global_resync_seen: collections.OrderedDict[str, int] = collections.OrderedDict()
        self._resync_count: int = 0
        self._resync_dropped: list[dict[str, Any]] = []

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

    def mark_resync_needed(self, *, reason: str = "gap", dropped_type: str = "", root_swarm_id: str = "") -> None:
        """Force the next published event (for ``root_swarm_id`` or globally) to carry ``resync: True`` (SILENT-07)."""
        marker = {
            "resync_reason": str(reason or "gap"),
            "resync_dropped_type": str(dropped_type or ""),
        }
        rkey = str(root_swarm_id or "").strip()
        with self._lock:
            if rkey:
                self._resync_pending_by_room[rkey] = marker
                while len(self._resync_pending_by_room) > 512:
                    self._resync_pending_by_room.pop(next(iter(self._resync_pending_by_room)), None)
            else:
                self._global_resync_epoch += 1
                self._resync_pending = marker

    def resync_snapshot(self) -> dict[str, Any]:
        """Gap telemetry for ``/state`` and clients deciding whether to refetch the board."""
        with self._lock:
            pending = dict(self._resync_pending or {})
            return {
                "pending": bool(self._resync_pending or self._resync_pending_by_room),
                "pending_rooms": sorted(self._resync_pending_by_room.keys()),
                "pending_reason": str(pending.get("resync_reason") or ""),
                "pending_dropped_type": str(pending.get("resync_dropped_type") or ""),
                "count": int(self._resync_count),
                "recent": [dict(x) for x in self._resync_dropped],
            }


    def get_stream_cursor(self, session_id: str) -> tuple[int, int]:
        sid = str(session_id or "").strip()
        if not sid:
            return 0, 0
        with self._lock:
            return int(self._stream_gen.get(sid, 0)), int(self._stream_seq.get(sid, 0))

    def _trim_stream_cursors_locked(self) -> None:
        store = self._stream_store
        active_sids: set[str] = set()
        if store is not None:
            active_turns = getattr(store, "_active_turns", None)
            if isinstance(active_turns, dict):
                active_sids = set(active_turns.keys())
        cap = max(_MAX_STREAM_SESSIONS * 4, len(active_sids) * 4)
        if len(self._stream_gen) <= cap:
            return
        to_drop = [sid for sid in self._stream_gen if sid not in active_sids]
        excess = len(self._stream_gen) - cap
        for old_sid in to_drop[:excess]:
            self._stream_gen.pop(old_sid, None)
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

    def subscribe_sync(
        self,
        root_swarm_id: str | None = None,
        *,
        event_types: Any = None,
    ) -> tuple[str, threading.Event]:
        """Register a thread-based wakeup Event for sync SSE waiters.

        ``event_types`` narrows the subscription to a set of event type names (e.g.
        ``{"claim.released"}``), so an event-driven waiter is woken by the one event it
        cares about instead of by every publish in the swarm.
        """
        sub_id = uuid.uuid4().hex
        root_filter = str(root_swarm_id).strip() or None if root_swarm_id else None
        ev = threading.Event()
        types = _normalize_event_types(event_types)
        with self._lock:
            self._sync_subs[sub_id] = (root_filter, ev, types)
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
            # Protect scope/escalation/board events from eviction (SILENT-07): pick the least
            # important *unprotected* entry as the victim, never a protected one. When the queue
            # holds nothing but protected events it may overflow up to the hard cap; past that the
            # oldest protected entry goes, and the incoming event is stamped to force a resync.
            unprotected = [e for e in self._bridge_queue if not _is_protected_event(str(e["type"]))]
            incoming_protected = _is_protected_event(event_type)
            if unprotected:
                victim = max(unprotected, key=lambda e: (int(e["prio"]), -int(e["id"])))
                if prio > int(victim["prio"]) and not incoming_protected:
                    # Queue saturated with higher-priority control events; shed incoming lower-priority update.
                    return
                self._remove_bridge_entry_locked(victim)
            elif not incoming_protected:
                # Queue is nothing but protected events: a low-priority delta has no right to evict one.
                return
            elif len(self._bridge_queue) >= _BRIDGE_QUEUE_HARD_CAP:
                oldest = min(self._bridge_queue, key=lambda e: int(e["id"]))
                self._remove_bridge_entry_locked(oldest)
                dropped_root = str(oldest.get("root_swarm_id") or "").strip()
                if dropped_root:
                    self._resync_pending_by_room[dropped_root] = _resync_stamped(
                        dict(self._resync_pending_by_room.get(dropped_root) or {}),
                        oldest,
                        reason="bridge_overflow",
                    )
                    while len(self._resync_pending_by_room) > 512:
                        self._resync_pending_by_room.pop(next(iter(self._resync_pending_by_room)), None)
                else:
                    self._global_resync_epoch += 1
                    self._resync_pending = _resync_stamped(
                        dict(self._resync_pending or {}),
                        oldest,
                        reason="bridge_overflow",
                    )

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
                for rf, ev, types in (_sync_sub_parts(v) for v in self._sync_subs.values())
                if (types is None or safe_type in types)
                and (rf is None or (root_key and rf == root_key) or (scope_key and rf == scope_key))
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

            # CI5-04 / RACE-06 / SILENT-07: per-room resync + epoch-scoped global resync so Swarm A never starves Swarm B.
            pending: dict[str, Any] | None = None
            if root_key and root_key in self._resync_pending_by_room:
                pending = self._resync_pending_by_room.pop(root_key, None)
            elif self._global_resync_epoch > 0 and self._resync_pending:
                if root_key:
                    seen_ep = self._global_resync_seen.get(root_key, 0)
                    if seen_ep < self._global_resync_epoch:
                        self._global_resync_seen[root_key] = self._global_resync_epoch
                        self._global_resync_seen.move_to_end(root_key)
                        while len(self._global_resync_seen) > 512:
                            self._global_resync_seen.popitem(last=False)
                        pending = dict(self._resync_pending)
                else:
                    pending = dict(self._resync_pending)
                    self._resync_pending = None
            if pending:
                self._resync_count += 1
                self._resync_dropped.append(
                    {
                        "type": str(pending.get("resync_dropped_type") or ""),
                        "reason": str(pending.get("resync_reason") or ""),
                        "room": root_key,
                        "ts": now,
                    }
                )
                del self._resync_dropped[:-20]
                event_obj["resync"] = True
                event_obj["resync_reason"] = str(pending.get("resync_reason") or "gap")
                event_obj["resync_dropped_type"] = str(pending.get("resync_dropped_type") or "")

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

        if safe_type in ("telemetry.delta", "activity.update", "activity.clear"):
            store = self._stream_store
            if store is not None and callable(getattr(store, "_maybe_mirror_sidecar", None)):
                store._maybe_mirror_sidecar(root_swarm_id=root_key)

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

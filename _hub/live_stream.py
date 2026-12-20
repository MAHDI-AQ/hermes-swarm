"""LiveMemberStreamStore ring, process singletons, and the ``stream_*`` helper API."""
from __future__ import annotations

import collections
import os
import sys
import threading
import time
import types
import uuid
from typing import Any

from . import sidecar as _sidecar
from .core import EventHub, _MAX_STREAM_SESSIONS, _MAX_TEXT_CHARS, _tail_cap
from .telemetry import _collect_inproc_activity_and_telemetry

_SHARED_MOD_KEY = "_hermes_swarm_shared_event_hub_v8"
_TRIMMED_TEXT_CHARS = 8192
_ACTIVE_TEXT_TRIM_THRESHOLD = 1024
_MAX_RECENT_TOOLS = 24
_SETTLED_TTL_S = 6.0
# One writer may serve several rooms into the same bus dir; its shard must carry all
# of them (never one room overwriting another's snapshot).
_SIDECAR_ROOT_SNAP_TTL_S = 60.0


class LiveMemberStreamStore:
    """Thread-safe stream store decoupling unbounded active-turn liveness from bounded settled text buffers."""

    def __init__(self, max_sessions: int = _MAX_STREAM_SESSIONS, *, hub: EventHub | None = None) -> None:
        self._lock = threading.RLock()
        self._hub = hub
        self._max = max(8, int(max_sessions or _MAX_STREAM_SESSIONS))
        self._entries: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        # Unbounded active-turn liveness metadata (removed only on settle/clear) so >128 concurrent
        # agents never suffer LRU eviction or false watchdog S1 stall detections.
        self._active_turns: dict[str, dict[str, Any]] = {}
        self._local_gens: collections.OrderedDict[str, int] = collections.OrderedDict()
        self._local_seqs: collections.OrderedDict[str, int] = collections.OrderedDict()
        self._local_cleared: set[str] = set()
        self._bus_dir: str = ""
        self._root_bus_dirs: collections.OrderedDict[str, str] = collections.OrderedDict()
        # dkey -> {root_swarm_id: (cached_ts, active_turns, streams)}; keeps a shard
        # carrying every room this writer published into that bus dir.
        self._sidecar_roots: dict[str, dict[str, tuple[float, dict[str, Any], dict[str, Any]]]] = {}

    def bind_bus_dir(self, bus_dir: str | os.PathLike[str] | None, *, root_swarm_id: str = "") -> None:
        dkey = _sidecar._canonical_dir_key(bus_dir)
        rid = str(root_swarm_id or "").strip()
        with self._lock:
            if rid:
                if dkey:
                    self._root_bus_dirs[rid] = dkey
                    self._root_bus_dirs.move_to_end(rid)
                    while len(self._root_bus_dirs) > 256:
                        self._root_bus_dirs.popitem(last=False)
                else:
                    self._root_bus_dirs.pop(rid, None)
            else:
                self._bus_dir = dkey

    def _resolve_sidecar_dir(self, root_swarm_id: str = "") -> str:
        rid = str(root_swarm_id or "").strip()
        if rid:
            d = self._root_bus_dirs.get(rid) or _sidecar._SIDECAR_BOUND_DIRS.get(rid)
            if d:
                return d
        return self._bus_dir or _sidecar._SIDECAR_DEFAULT_DIR

    def _sidecar_snapshot_locked(self, root_swarm_id: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
        rid = str(root_swarm_id or "").strip()
        active_turns: dict[str, Any] = {}
        streams: dict[str, Any] = {}
        for sid, meta in self._active_turns.items():
            if rid and meta.get("root_swarm_id") and str(meta.get("root_swarm_id")) != rid:
                continue
            active_turns[sid] = dict(meta)
            e = self._entries.get(sid)
            if e is not None and e.get("phase") != "settled":
                streams[sid] = {
                    "session_id": e["session_id"],
                    "root_swarm_id": e["root_swarm_id"],
                    "scope_id": e["scope_id"],
                    "phase": e["phase"],
                    "thinking_text": _tail_cap(str(e.get("thinking_text") or ""), _sidecar._SIDECAR_PREVIEW_CHARS),
                    "thinking_started_ts": float(e.get("thinking_started_ts") or 0.0),
                    "assistant_draft": _tail_cap(str(e.get("assistant_draft") or ""), _sidecar._SIDECAR_PREVIEW_CHARS),
                    "active_tools": {k: dict(v) for k, v in (e.get("active_tools") or {}).items()},
                    "active_tool_name": str(e.get("active_tool_name") or ""),
                    "active_tool_kind": str(e.get("active_tool_kind") or ""),
                    "activity_kind": str(e.get("activity_kind") or ""),
                    "activity_detail": str(e.get("activity_detail") or ""),
                    "turn_started_ts": float(e.get("turn_started_ts") or 0.0),
                    "settled_ts": float(e.get("settled_ts") or 0.0),
                    "updated_ts": float(e.get("updated_ts") or 0.0),
                    "stream_gen": int(e.get("stream_gen") or 0),
                    "seq": int(e.get("seq") or 0),
                    "iter_seq": int(e.get("iter_seq") or 0),
                }
        return active_turns, streams

    def _merged_sidecar_snapshot_locked(
        self,
        dkey: str,
        root_swarm_id: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Union this writer's snapshots for *every* room it published into ``dkey``.

        A per-writer shard is a single file, so writing only the room that changed
        last would erase the writer's other rooms. Cache each room's newest snapshot
        and merge them (oldest first, so newer entries win). Caller holds ``self._lock``.
        """
        rid = str(root_swarm_id or "").strip()
        per_dir = self._sidecar_roots.setdefault(dkey, {})
        now = time.time()
        for stale_key in [k for k, v in per_dir.items() if (now - float(v[0])) > _SIDECAR_ROOT_SNAP_TTL_S]:
            per_dir.pop(stale_key, None)
        active_turns, streams = self._sidecar_snapshot_locked(rid)
        if active_turns or streams:
            per_dir[rid] = (now, active_turns, streams)
        else:
            per_dir.pop(rid, None)
        merged_at: dict[str, Any] = {}
        merged_streams: dict[str, Any] = {}
        for key in sorted(per_dir, key=lambda k: float(per_dir[k][0])):
            merged_at.update(per_dir[key][1])
            merged_streams.update(per_dir[key][2])
        return merged_at, merged_streams

    def mirror_sidecar(
        self,
        *,
        bus_dir: str | os.PathLike[str] | None = None,
        telemetry: dict[str, Any] | None = None,
        activity: dict[str, Any] | None = None,
        root_swarm_id: str = "",
        force: bool = False,
    ) -> bool:
        bdir = _sidecar._canonical_dir_key(bus_dir) if bus_dir else self._resolve_sidecar_dir(root_swarm_id)
        if not bdir:
            return False
        with self._lock:
            active_turns, streams = self._merged_sidecar_snapshot_locked(bdir, root_swarm_id)
        if not active_turns and not streams and not activity:
            return _sidecar.write_live_state_sidecar(bdir, None, force=True)
        live_rev, inproc_act, inproc_tele = _collect_inproc_activity_and_telemetry(root_swarm_id)
        eff_act = dict(inproc_act)
        if isinstance(activity, dict):
            eff_act.update(activity)
        eff_tele = inproc_tele
        if isinstance(telemetry, dict):
            eff_tele = telemetry
        hub_rev = self._hub.get_rev(root_swarm_id) if self._hub is not None else 0
        payload = {
            "pid": os.getpid(),
            "updated_ts": time.time(),
            "live_rev": max(live_rev, hub_rev),
            "active_turns": active_turns,
            "streams": streams,
            "activity": eff_act,
            "telemetry": eff_tele,
        }
        return _sidecar.write_live_state_sidecar(bdir, payload, force=force)

    def _maybe_mirror_sidecar(self, *, root_swarm_id: str = "", force: bool = False) -> None:
        bdir = self._resolve_sidecar_dir(root_swarm_id)
        if not bdir:
            return
        try:
            self.mirror_sidecar(bus_dir=bdir, root_swarm_id=root_swarm_id, force=force)
        except Exception:
            pass

    @staticmethod
    def _build_active_meta(entry: dict[str, Any]) -> dict[str, Any]:
        active_tools = entry.get("active_tools") or {}
        tool_names = [
            str(t.get("tool_name") or t.get("name") or "")
            for t in active_tools.values()
            if isinstance(t, dict) and (t.get("tool_name") or t.get("name"))
        ]
        return {
            "session_id": str(entry.get("session_id") or ""),
            "root_swarm_id": str(entry.get("root_swarm_id") or ""),
            "scope_id": str(entry.get("scope_id") or ""),
            "phase": str(entry.get("phase") or ""),
            "active_tool_name": str(entry.get("active_tool_name") or ""),
            "active_tool_names": tool_names,
            "has_active_tools": bool(active_tools),
            "turn_started_ts": float(entry.get("turn_started_ts") or 0.0),
            "updated_ts": float(entry.get("updated_ts") or 0.0),
            "stream_gen": int(entry.get("stream_gen") or 0),
        }

    def _sync_active_turn_locked(self, entry: dict[str, Any]) -> None:
        sid = str(entry.get("session_id") or "")
        if not sid:
            return
        if entry.get("phase") == "settled":
            self._active_turns.pop(sid, None)
        else:
            self._active_turns[sid] = self._build_active_meta(entry)

    def _text_char_limit_locked(self) -> int:
        if len(self._active_turns) > _ACTIVE_TEXT_TRIM_THRESHOLD:
            return _TRIMMED_TEXT_CHARS
        return _MAX_TEXT_CHARS

    def _dynamic_entries_cap_locked(self) -> int:
        return max(self._max, 256, len(self._active_turns) * 2)

    def _evict_settled_locked(self) -> None:
        # LEAK-02: TTL-evict crashed/abandoned unsettled turns older than 30 min so they can never pin RAM forever.
        now_ev = time.time()
        stale_cutoff = now_ev - 1800.0
        stale_sids = [
            sid
            for sid, ent in list(self._active_turns.items())
            if max(float(ent.get("updated_ts") or 0.0), float(ent.get("turn_started_ts") or 0.0)) < stale_cutoff
        ]
        for sid in stale_sids:
            self._active_turns.pop(sid, None)
            ent = self._entries.get(sid)
            if isinstance(ent, dict):
                ent["phase"] = "settled"
        cap = self._dynamic_entries_cap_locked()
        if len(self._entries) > cap:
            # Evict ONLY phase == "settled" entries oldest-first; never evict live active turns.
            settled_keys = [k for k, v in self._entries.items() if v.get("phase") == "settled"]
            for k in settled_keys:
                if len(self._entries) <= cap:
                    break
                self._entries.pop(k, None)
        if len(self._active_turns) > _ACTIVE_TEXT_TRIM_THRESHOLD:
            for e in self._entries.values():
                if len(e.get("thinking_text") or "") > _TRIMMED_TEXT_CHARS:
                    e["thinking_text"] = _tail_cap(e["thinking_text"], _TRIMMED_TEXT_CHARS)
                if len(e.get("assistant_draft") or "") > _TRIMMED_TEXT_CHARS:
                    e["assistant_draft"] = _tail_cap(e["assistant_draft"], _TRIMMED_TEXT_CHARS)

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
        cap = max(_MAX_STREAM_SESSIONS * 4, len(self._active_turns) * 4)
        if len(self._local_gens) > cap:
            to_drop = [k for k in self._local_gens if k not in self._active_turns]
            excess = len(self._local_gens) - cap
            for old_sid in to_drop[:excess]:
                self._local_gens.pop(old_sid, None)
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
            self._sync_active_turn_locked(entry)
            self._evict_settled_locked()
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
            self._sync_active_turn_locked(entry)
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
            # OBS-04: partial streamed-token estimates survive a cancel instead of reading as zero.
            "partial_tokens": int(entry.get("partial_tokens") or 0),
            "partial_thinking_tokens": int(entry.get("partial_thinking_tokens") or 0),
            "partial_flushed_ts": float(entry.get("partial_flushed_ts") or 0.0),
            "partial_flush_reason": str(entry.get("partial_flush_reason") or ""),
        }

    def flush_partial_estimates(self, session_id: str, *, reason: str = "cancelled") -> dict[str, Any] | None:
        """Flush the token estimate of a partially streamed turn (OBS-04).

        A cancelled runner used to drop whatever it had streamed, so the Cockpit showed 0 tokens for
        a turn that really produced (and was billed for) output. The estimate is ``chars/4`` over the
        accumulated draft + thinking text, persisted on the entry and mirrored to the sidecar.
        """
        sid = str(session_id or "").strip()
        if not sid:
            return None
        now = time.time()
        with self._lock:
            e = self._entries.get(sid)
            if e is None:
                return None
            draft = str(e.get("assistant_draft") or "")
            thinking = str(e.get("thinking_text") or "")
            tokens = int(round(len(draft) / 4.0)) if draft else 0
            thinking_tokens = int(round(len(thinking) / 4.0)) if thinking else 0
            e["partial_tokens"] = max(int(e.get("partial_tokens") or 0), tokens)
            e["partial_thinking_tokens"] = max(int(e.get("partial_thinking_tokens") or 0), thinking_tokens)
            e["partial_flushed_ts"] = now
            e["partial_flush_reason"] = str(reason or "cancelled")[:48]
            e["updated_ts"] = now
            snap = self._copy_entry(e)
            root_id = str(snap.get("root_swarm_id") or "")
        self._maybe_mirror_sidecar(root_swarm_id=root_id, force=True)
        return snap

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
            limit = self._text_char_limit_locked()
            e["thinking_text"] = _tail_cap((e["thinking_text"] + txt) if append else txt, limit)
            if not e["thinking_started_ts"]:
                e["thinking_started_ts"] = now
            if not e["active_tools"]:
                e["phase"] = "thinking"
                e["active_tool_name"] = ""
                e["active_tool_kind"] = ""
                e["activity_kind"] = "thinking"
                e["activity_detail"] = ""
            self._sync_active_turn_locked(e)
            snap = self._copy_entry(e)
        self._maybe_mirror_sidecar(root_swarm_id=snap["root_swarm_id"])
        return snap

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
            limit = self._text_char_limit_locked()
            e["assistant_draft"] = _tail_cap((e["assistant_draft"] + txt) if append else txt, limit)
            if not e["active_tools"]:
                e["phase"] = "streaming"
                if not e.get("active_tool_kind"):
                    e["activity_kind"] = "writing"
            self._sync_active_turn_locked(e)
            snap = self._copy_entry(e)
        self._maybe_mirror_sidecar(root_swarm_id=snap["root_swarm_id"])
        return snap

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
            self._sync_active_turn_locked(e)
            snap = self._copy_entry(e)
        self._maybe_mirror_sidecar(root_swarm_id=snap["root_swarm_id"])
        return snap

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
            self._sync_active_turn_locked(e)
            snap = self._copy_entry(e)
        self._maybe_mirror_sidecar(root_swarm_id=snap["root_swarm_id"])
        return snap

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
            self._sync_active_turn_locked(e)
            snap = self._copy_entry(e)
        self._maybe_mirror_sidecar(root_swarm_id=snap["root_swarm_id"])
        return snap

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
            self._sync_active_turn_locked(e)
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
            self._sync_active_turn_locked(e)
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
            self._active_turns.pop(sid, None)
            e = self._entries.get(sid)
            if e is None:
                is_empty = len(self._active_turns) == 0
                snap = None
            else:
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
                self._evict_settled_locked()
                is_empty = len(self._active_turns) == 0
                snap = self._copy_entry(e)
        self._maybe_mirror_sidecar(
            root_swarm_id=str((snap or {}).get("root_swarm_id") or ""),
            force=is_empty,
        )
        return snap

    def clear_session(self, session_id: str, *, expected_gen: int | None = None) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        with self._lock:
            if expected_gen is not None:
                cur = self._entries.get(sid)
                if cur is None or int(cur.get("stream_gen") or 0) != int(expected_gen):
                    return None
            self._active_turns.pop(sid, None)
            old = self._entries.pop(sid, None)
            if self._hub is None:
                self._local_cleared.add(sid)
            is_empty = len(self._active_turns) == 0
            snap = self._copy_entry(old) if old is not None else None
        self._maybe_mirror_sidecar(
            root_swarm_id=str((snap or {}).get("root_swarm_id") or ""),
            force=is_empty,
        )
        return snap

    def _clear_matching(self, field: str, value: str, *, clear_root_meta: bool = False) -> int:
        val = str(value or "").strip()
        if not val:
            return 0
        removed, roots, bound_dir = 0, set(), ""
        with self._lock:
            drop_sids = {k for k, v in self._entries.items() if str(v.get(field) or "").strip() == val}
            drop_sids |= {k for k, v in self._active_turns.items() if str(v.get(field) or "").strip() == val}
            for sid in drop_sids:
                ent = self._entries.pop(sid, None)
                meta = self._active_turns.pop(sid, None)
                removed += 1 if (ent is not None or meta is not None) else 0
                rid = str((ent or meta or {}).get("root_swarm_id") or "").strip()
                if rid:
                    roots.add(rid)
                if self._hub is None:
                    self._local_cleared.add(sid)
            if clear_root_meta:
                for room_map in self._sidecar_roots.values():
                    if isinstance(room_map, dict):
                        room_map.pop(val, None)
                bound_dir = self._root_bus_dirs.pop(val, "")
            is_empty = len(self._active_turns) == 0
        if clear_root_meta and bound_dir:
            _sidecar.write_live_state_sidecar(bound_dir, None, force=is_empty)
        else:
            for rid in roots:
                self._maybe_mirror_sidecar(root_swarm_id=rid, force=is_empty)
        return removed

    def clear_scope(self, scope_id: str) -> int:
        return self._clear_matching("scope_id", scope_id)

    def clear_root(self, root_swarm_id: str) -> int:
        return self._clear_matching("root_swarm_id", root_swarm_id, clear_root_meta=True)

    def has_active_turn(self, session_id: str) -> bool:
        sid = str(session_id or "").strip()
        if not sid:
            return False
        with self._lock:
            return sid in self._active_turns

    def active_turn_meta(self, session_id: str) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        with self._lock:
            meta = self._active_turns.get(sid)
            return dict(meta) if meta is not None else None

    def active_turn_count(self) -> int:
        with self._lock:
            return len(self._active_turns)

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
            self._active_turns.clear()
            self._sidecar_roots.clear()
            dirs = list(dict.fromkeys([d for d in (self._bus_dir, *self._root_bus_dirs.values()) if d]))
        for d in dirs:
            _sidecar.write_live_state_sidecar(d, None, force=True)
        with _sidecar._SIDECAR_LOCK:
            extra_dirs = [
                d
                for d in (_sidecar._SIDECAR_DEFAULT_DIR, *_sidecar._SIDECAR_BOUND_DIRS.values())
                if d and d not in dirs
            ]
        for d in extra_dirs:
            _sidecar.write_live_state_sidecar(d, None, force=True)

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


def bind_live_state_dir(
    bus_dir: str | os.PathLike[str] | None,
    *,
    root_swarm_id: str = "",
) -> None:
    """Bind an ephemeral sidecar directory for cross-process live_state.json mirroring."""
    dkey = _sidecar._canonical_dir_key(bus_dir)
    rid = str(root_swarm_id or "").strip()
    with _sidecar._SIDECAR_LOCK:
        if rid:
            if dkey:
                _sidecar._SIDECAR_BOUND_DIRS[rid] = dkey
            else:
                _sidecar._SIDECAR_BOUND_DIRS.pop(rid, None)
        else:
            _sidecar._SIDECAR_DEFAULT_DIR = dkey
    try:
        LIVE_MEMBER_STREAM.bind_bus_dir(dkey or None, root_swarm_id=rid)
    except Exception:
        pass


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


def stream_has_active_turn(session_id: str) -> bool:
    return LIVE_MEMBER_STREAM.has_active_turn(session_id)


def stream_active_turn_meta(session_id: str) -> dict[str, Any] | None:
    return LIVE_MEMBER_STREAM.active_turn_meta(session_id)


def stream_rekey_tool(session_id: str, old_tid: str, new_tid: str) -> dict[str, Any] | None:
    return LIVE_MEMBER_STREAM.rekey_active_tool(session_id, old_tid, new_tid)


def stream_begin_iteration(session_id: str) -> None:
    EVENT_HUB.stream_begin_iteration(session_id)


def stream_flush_partial_estimates(session_id: str, *, reason: str = "cancelled") -> dict[str, Any] | None:
    """OBS-04: flush the partial token estimate of a cancelled/handed-off streamed turn."""
    return LIVE_MEMBER_STREAM.flush_partial_estimates(session_id, reason=reason)

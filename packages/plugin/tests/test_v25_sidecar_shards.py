"""ARCH-02: per-writer ``live_state`` shards + union reader (multi-process liveness).

Contract under test
-------------------
* A writer publishes ``<bus_dir>/live_state.<pid>.<boot_epoch>.json`` atomically and
  keeps ``<bus_dir>/live_state.json`` as a last-writer compat mirror.
* Readers union every fresh shard (fenced on writer-PID liveness + ``updated_ts``
  age), per session newest wins, and never merge another room's sessions.
* Going idle removes only the writer's own shard/mirror, never a live peer's.

The bug being pinned: before this, one file per bus dir meant the last writer erased
every other process' live turns (A writes, B writes, A disappears from the board).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from _kit import PLUGIN_DIR, load

event_hub = load("event_hub")

SHARD_RE = re.compile(r"^live_state\.(\d+)\.(\d+)\.json$")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _payload(
    pid: int,
    root: str,
    sessions: list[str],
    *,
    ts: float | None = None,
    rev: int = 7,
    boot_epoch: str = "",
) -> dict:
    now = time.time() if ts is None else float(ts)
    turns, streams, activity = {}, {}, {}
    for sid in sessions:
        entry = {
            "session_id": sid,
            "root_swarm_id": root,
            "scope_id": root,
            "phase": "tool_running",
            "active_tool_name": "pytest",
            "active_tool_kind": "terminal",
            "written_by": str(pid),
            "turn_started_ts": now,
            "updated_ts": now,
            "stream_gen": 1,
            "seq": 1,
            "iter_seq": 0,
        }
        turns[sid] = dict(entry)
        streams[sid] = dict(entry)
        activity[sid] = {"phase": "tool_running", "tool": "pytest", "updated_ts": now}
    out = {
        "pid": int(pid),
        "updated_ts": now,
        "live_rev": int(rev),
        "active_turns": turns,
        "streams": streams,
        "activity": activity,
        "telemetry": {
            "scopes": {root: {"input_tokens": 10, "calls": 1}},
            "sessions": {sid: {"input_tokens": 10, "calls": 1} for sid in sessions},
        },
    }
    if boot_epoch:
        out["boot_epoch"] = str(boot_epoch)
    return out


def _shard_names(bus_dir: Path) -> list[str]:
    return sorted(p.name for p in bus_dir.glob("live_state.*.*.json"))


def _shard_pid(name: str) -> int:
    match = SHARD_RE.match(name)
    assert match is not None, f"not a live_state shard: {name}"
    return int(match.group(1))


def _shard_epoch(name: str) -> str:
    match = SHARD_RE.match(name)
    assert match is not None, f"not a live_state shard: {name}"
    return match.group(2)


def _wait_pid_dead(pid: int, *, timeout_s: float = 30.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not event_hub._pid_is_alive(pid):
            return True
        time.sleep(0.05)
    return False


def _wait_file(path: Path, *, timeout_s: float = 60.0) -> str:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if path.exists():
            raw = path.read_text(encoding="utf-8").strip()
            if raw:
                return raw
        time.sleep(0.05)
    raise AssertionError(f"child produced no output at {path}")


_PEER = """
import os, sys, time
with open(sys.argv[1], "w", encoding="utf-8") as fh:
    fh.write(str(os.getpid()))
stop = sys.argv[2]
deadline = time.time() + 120
while time.time() < deadline and not os.path.exists(stop):
    time.sleep(0.05)
"""


class _LivePeer:
    """A real, live foreign PID that reports its own PID and stops on request."""

    def __init__(self, tmp_path: Path, tag: str = "peer") -> None:
        self.pid_file = tmp_path / f"{tag}.pid"
        self.stop_file = tmp_path / f"{tag}.stop"
        self.proc = subprocess.Popen(
            [sys.executable, "-c", _PEER, str(self.pid_file), str(self.stop_file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.pid = int(_wait_file(self.pid_file).strip())

    def stop(self) -> None:
        try:
            self.stop_file.write_text("stop", encoding="utf-8")
        except OSError:
            pass
        try:
            self.proc.wait(timeout=90)
        except Exception:  # pragma: no cover - defensive
            self.proc.kill()
        _wait_pid_dead(self.pid)


_CHILD_WRITER = """
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import event_hub
now = time.time()
entry = {
    "session_id": "sess-child", "root_swarm_id": "sw-proc", "scope_id": "sw-proc",
    "phase": "tool_running", "active_tool_name": "pytest",
    "turn_started_ts": now, "updated_ts": now, "stream_gen": 1, "seq": 1,
}
ok = event_hub.write_live_state_sidecar(
    sys.argv[2],
    {"pid": os.getpid(), "updated_ts": now, "live_rev": 11,
     "active_turns": {"sess-child": dict(entry)},
     "streams": {"sess-child": dict(entry)},
     "activity": {"sess-child": {"phase": "tool_running", "updated_ts": now}}},
    force=True,
)
with open(sys.argv[3], "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"ok": bool(ok), "pid": os.getpid()}))
stop = sys.argv[4]
deadline = time.time() + 120
while time.time() < deadline and not os.path.exists(stop):
    time.sleep(0.05)
"""


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------


def test_arch02_two_writers_union_sees_both_turns_and_shard_naming(tmp_path: Path) -> None:
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    pid_a = os.getpid()
    epoch_a = str(int(time.time()) - 30)
    epoch_b = str(int(time.time()) - 20)
    peer = _LivePeer(tmp_path, "writer_b")
    pid_b = peer.pid
    try:
        assert pid_b != pid_a and event_hub._pid_is_alive(pid_b)

        # A writes a turn, then B writes a turn, to the SAME bus dir.
        assert event_hub.write_live_state_sidecar(
            bus_dir, _payload(pid_a, "sw-A", ["sess-A"], boot_epoch=epoch_a), force=True
        ) is True
        assert event_hub.write_live_state_sidecar(
            bus_dir, _payload(pid_b, "sw-A", ["sess-B"], boot_epoch=epoch_b), force=True
        ) is True

        # 1. Shard naming contract: live_state.<pid>.<boot_epoch>.json, one per writer.
        names = _shard_names(bus_dir)
        assert len(names) == 2, names
        assert all(SHARD_RE.match(n) for n in names), names
        parsed = {_shard_pid(n): _shard_epoch(n) for n in names}
        assert parsed == {pid_a: epoch_a, pid_b: epoch_b}

        # 2. The legacy mirror is still written for old readers / change signals.
        legacy_path = bus_dir / "live_state.json"
        assert legacy_path.exists()
        legacy = event_hub.read_live_state_sidecar(bus_dir)
        assert legacy is not None and int(legacy["pid"]) == pid_b

        # 3. THE FIX: the union reader sees BOTH writers' live turns.
        merged = event_hub.read_live_state_union(bus_dir)
        assert merged is not None
        assert set(merged["active_turns"]) == {"sess-A", "sess-B"}
        assert set(merged["streams"]) == {"sess-A", "sess-B"}
        assert set(merged["activity"]) == {"sess-A", "sess-B"}
        assert merged["shard_count"] == 2
        assert set(merged["pids"]) == {pid_a, pid_b}
        assert merged["streams"]["sess-A"]["written_by"] == str(pid_a)
        assert merged["streams"]["sess-B"]["written_by"] == str(pid_b)
        assert merged["live_rev"] >= 7
        assert set(merged["telemetry"]["sessions"]) == {"sess-A", "sess-B"}

        # 4. Excluding one writer (the caller's own) still returns the peer's turn.
        others = event_hub.read_live_state_union(bus_dir, exclude_pid=pid_a)
        assert others is not None and set(others["active_turns"]) == {"sess-B"}
    finally:
        peer.stop()


def test_arch02_second_process_turn_is_visible_then_pid_fenced(tmp_path: Path) -> None:
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    out_file = tmp_path / "child.out"
    stop_file = tmp_path / "child.stop"
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _CHILD_WRITER,
            str(PLUGIN_DIR),
            str(bus_dir),
            str(out_file),
            str(stop_file),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    child_pid = 0
    try:
        info = json.loads(_wait_file(out_file))
        child_pid = int(info["pid"])
        assert info["ok"] is True and child_pid != os.getpid()
        assert event_hub._pid_is_alive(child_pid)

        # Parent (this process) also owns a live turn in the same bus dir.
        assert event_hub.write_live_state_sidecar(
            bus_dir, _payload(os.getpid(), "sw-proc", ["sess-parent"]), force=True
        ) is True

        # Two real processes, two turns, one bus dir: the reader sees both.
        merged = event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-proc")
        assert merged is not None
        assert set(merged["active_turns"]) == {"sess-child", "sess-parent"}
        assert child_pid in merged["pids"] and os.getpid() in merged["pids"]
        assert merged["active_turns"]["sess-child"]["phase"] == "tool_running"
        # The parent wrote last, so it owns the legacy compat mirror.
        assert int(merged["legacy_pid"]) == os.getpid()

        # The child dies without settling: its shard is fenced immediately and is
        # never deleted by a reader (readers never mutate another writer's files).
        stop_file.write_text("stop", encoding="utf-8")
        child.wait(timeout=90)
        assert _wait_pid_dead(child_pid)

        fenced = event_hub.fresh_live_state_shards(bus_dir)
        assert child_pid not in {item["pid"] for item in fenced}
        assert os.getpid() in {item["pid"] for item in fenced}
        after = event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-proc")
        assert after is not None
        assert set(after["active_turns"]) == {"sess-parent"}
        assert child_pid not in after["pids"]
        shard_pids = {_shard_pid(p.name) for p in bus_dir.glob("live_state.*.*.json")}
        assert child_pid in shard_pids, "reader must not delete a dead writer's shard"
    finally:
        if child.poll() is None:
            try:
                stop_file.write_text("stop", encoding="utf-8")
            except OSError:
                pass
            try:
                child.wait(timeout=30)
            except Exception:  # pragma: no cover - defensive
                child.kill()


def test_arch02_stale_age_and_dead_writer_shards_are_fenced(tmp_path: Path) -> None:
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=60)
    dead_pid = int(dead.pid)
    assert _wait_pid_dead(dead_pid)
    peer = _LivePeer(tmp_path, "old_writer")
    try:
        # A live writer whose snapshot is older than max_age_s.
        assert event_hub.write_live_state_sidecar(
            bus_dir,
            _payload(peer.pid, "sw-A", ["sess-old"], ts=time.time() - 120.0, boot_epoch="101"),
            force=True,
        ) is True
        # A dead writer with a fresh snapshot.
        assert event_hub.write_live_state_sidecar(
            bus_dir, _payload(dead_pid, "sw-A", ["sess-dead"], boot_epoch="202"), force=True
        ) is True
        # The live writer, written last so the compat mirror is also live.
        assert event_hub.write_live_state_sidecar(
            bus_dir,
            _payload(os.getpid(), "sw-A", ["sess-live"], boot_epoch=str(int(time.time()) - 10)),
            force=True,
        ) is True
        assert len(_shard_names(bus_dir)) == 3

        fresh = event_hub.fresh_live_state_shards(bus_dir)
        assert [item["pid"] for item in fresh] == [os.getpid()]
        assert fresh[0]["shard"] == event_hub.shard_filename(os.getpid(), fresh[0]["boot_epoch"])

        merged = event_hub.read_live_state_union(bus_dir)
        assert merged is not None
        assert set(merged["active_turns"]) == {"sess-live"}
        assert merged["shard_count"] == 1
        assert merged["pids"] == [os.getpid()]
        # Files are never deleted by the reader: fencing is a read-time decision.
        assert len(_shard_names(bus_dir)) == 3
    finally:
        peer.stop()


def test_arch02_idle_writer_keeps_foreign_shard_and_mirror(tmp_path: Path) -> None:
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    peer = _LivePeer(tmp_path, "peer_idle")
    try:
        assert event_hub.write_live_state_sidecar(
            bus_dir,
            _payload(os.getpid(), "sw-A", ["sess-mine"], boot_epoch=str(int(time.time()) - 20)),
            force=True,
        ) is True
        assert event_hub.write_live_state_sidecar(
            bus_dir, _payload(peer.pid, "sw-A", ["sess-peer"], boot_epoch="303"), force=True
        ) is True

        # This process goes idle: it must remove only its own shard, never the live peer's.
        assert event_hub.write_live_state_sidecar(bus_dir, None) is True
        names = _shard_names(bus_dir)
        assert len(names) == 1 and _shard_pid(names[0]) == peer.pid
        assert (bus_dir / "live_state.json").exists()

        merged = event_hub.read_live_state_union(bus_dir)
        assert merged is not None and set(merged["active_turns"]) == {"sess-peer"}
    finally:
        peer.stop()


def test_arch02_foreign_room_shard_not_merged_into_another_room(tmp_path: Path) -> None:
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    peer = _LivePeer(tmp_path, "peer_room")
    try:
        assert event_hub.write_live_state_sidecar(
            bus_dir, _payload(peer.pid, "sw-other", ["sess-other"], boot_epoch="404"), force=True
        ) is True
        assert event_hub.write_live_state_sidecar(
            bus_dir,
            _payload(os.getpid(), "sw-room-a", ["sess-a"], boot_epoch=str(int(time.time()) - 20)),
            force=True,
        ) is True

        mine = event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-room-a")
        assert mine is not None
        assert set(mine["active_turns"]) == {"sess-a"}
        assert set(mine["streams"]) == {"sess-a"}
        assert set(mine["activity"]) == {"sess-a"}

        theirs = event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-other")
        assert theirs is not None
        assert set(theirs["active_turns"]) == {"sess-other"}
        assert set(theirs["activity"]) == {"sess-other"}

        # No room filter still unions everything (callers scope it downstream).
        everything = event_hub.read_live_state_union(bus_dir)
        assert everything is not None
        assert set(everything["active_turns"]) == {"sess-a", "sess-other"}
    finally:
        peer.stop()


def test_arch02_board_reader_unions_every_foreign_writer(tmp_path: Path) -> None:
    telemetry = load("_board.telemetry_shared")
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    db_key = str(bus_dir / "swarm_bus.db")
    (bus_dir / "swarm_bus.db").write_bytes(b"")

    peer_one = _LivePeer(tmp_path, "board_one")
    peer_two = _LivePeer(tmp_path, "board_two")
    try:
        pid_one, pid_two = peer_one.pid, peer_two.pid
        assert event_hub.write_live_state_sidecar(
            bus_dir, _payload(pid_one, "sw-board", ["sess-cli"], boot_epoch="505"), force=True
        ) is True
        assert event_hub.write_live_state_sidecar(
            bus_dir, _payload(pid_two, "sw-board", ["sess-desktop"], boot_epoch="606"), force=True
        ) is True
        # This process writes last, so the legacy mirror now belongs to *us* (the
        # exact last-writer case that used to hide every other process).
        assert event_hub.write_live_state_sidecar(
            bus_dir,
            _payload(os.getpid(), "sw-board", ["sess-self"], boot_epoch=str(int(time.time()) - 20)),
            force=True,
        ) is True

        sc = telemetry._read_cross_process_sidecar(db_key, os.getpid(), "sw-board")
        assert isinstance(sc, dict)
        assert set(sc["active_turns"]) == {"sess-cli", "sess-desktop"}
        assert os.getpid() not in sc["pids"]
        assert set(sc["pids"]) == {pid_one, pid_two}
        assert int(sc["pid"]) != os.getpid()
        assert sc["live_rev"] >= 7
        assert set(sc["telemetry"]["sessions"]) == {"sess-cli", "sess-desktop"}

        # Room scoping is threaded through the board reader too.
        sc_other = telemetry._read_cross_process_sidecar(db_key, os.getpid(), "sw-none")
        assert sc_other is None or not sc_other["active_turns"]

        # Nothing foreign alive => no cross-process payload at all.
        peer_one.stop()
        peer_two.stop()
        assert _wait_pid_dead(pid_one) and _wait_pid_dead(pid_two)
        assert telemetry._read_cross_process_sidecar(db_key, os.getpid(), "sw-board") is None
    finally:
        for peer in (peer_one, peer_two):
            if peer.proc.poll() is None:
                peer.stop()


def test_arch02_live_member_stream_mirror_unions_rooms_in_one_shard(tmp_path: Path) -> None:
    hub = event_hub.LIVE_MEMBER_STREAM
    hub.clear()
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    event_hub.bind_live_state_dir(bus_dir)
    try:
        hub.set_text("sess-room-a", "drafting room a", root_swarm_id="sw-room-a", scope_id="sw-room-a")
        hub.set_text("sess-room-b", "drafting room b", root_swarm_id="sw-room-b", scope_id="sw-room-b")
        # One shard per writer: a second room must not overwrite the first.
        assert hub.mirror_sidecar(bus_dir=bus_dir, root_swarm_id="sw-room-b", force=True) is True

        names = _shard_names(bus_dir)
        assert len(names) == 1, names
        assert _shard_pid(names[0]) == os.getpid()
        shard_payload = json.loads((bus_dir / names[0]).read_text(encoding="utf-8"))
        assert set(shard_payload["active_turns"]) == {"sess-room-a", "sess-room-b"}

        only_a = event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-room-a")
        assert only_a is not None and set(only_a["active_turns"]) == {"sess-room-a"}
        only_b = event_hub.read_live_state_union(bus_dir, root_swarm_id="sw-room-b")
        assert only_b is not None and set(only_b["active_turns"]) == {"sess-room-b"}
    finally:
        hub.clear()
        event_hub.bind_live_state_dir(None)

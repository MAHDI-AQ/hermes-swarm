#!/usr/bin/env python3
"""Bench the swarm bus: what one child tool call, one status read, and one
wave's schema surface actually cost.

    python tests/bench_swarm.py

No pytest, no host: it loads the plugin package the way the loader does, builds
a room with five workers, and times the paths that run inside a child's turn.
The numbers this prints are the ones quoted in docs/AUDIT-RECEIPT-*.md.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent / "packages" / "plugin"


def load():
    pkg = types.ModuleType("swarm_bench")
    pkg.__path__ = [str(PLUGIN)]
    pkg.__package__ = "swarm_bench"
    sys.modules["swarm_bench"] = pkg
    spec = importlib.util.spec_from_file_location(
        "swarm_bench", PLUGIN / "__init__.py", submodule_search_locations=[str(PLUGIN)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["swarm_bench"] = module
    spec.loader.exec_module(module)
    return (
        module,
        sys.modules["swarm_bench.bus"],
        sys.modules["swarm_bench.tools"],
        sys.modules["swarm_bench.schemas"],
    )


def timed(label: str, fn, n: int = 40) -> float:
    fn()  # warm the connection cache and the page cache
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    ms = (time.perf_counter() - t0) / n * 1000
    print(f"  {label:52s} {ms:8.2f} ms  x{n}")
    return ms


def main() -> int:
    init, bus, tools, schemas = load()
    tmp = tempfile.mkdtemp(prefix="swarm-bench-")
    db = os.path.join(tmp, "swarm_bus.db")
    tools._db_path = lambda: db

    room = "20261206_120000_bench01"
    conn = bus.connect(db)
    bus.ensure_swarm(conn, room)
    bus.register_child(conn, room, room + "-coord", "s1", "coordinator", "own the wave", "coordinator", room)
    for i in range(5):
        bus.register_child(conn, room, f"{room}-w{i}", f"s{i}", f"lane-{i}", "one lane", "leaf", room + "-coord")
    for i in range(120):
        bus.post(conn, room, f"lane-{i % 5}", "leaf", "finding", f"f{i}", "z" * 250, None,
                 sender_session=f"{room}-w{i % 5}")
    conn.close()

    print("\nlatency (this box, WAL, empty page cache after the warm-up call)")
    hook = timed(
        "transform_tool_result hook (one child tool call)",
        lambda: init._on_transform_tool_result(
            tool_name="read_file", args={"path": "x.py"}, result="ok",
            session_id=f"{room}-w1", status="ok",
        ),
    )
    status_ms = timed("hive_status (5 workers, 120 messages)",
                      lambda: tools.hive_status({}, session_id=f"{room}-coord"))
    timed("hive_inbox (worker)", lambda: tools.hive_inbox({}, session_id=f"{room}-w1"))
    timed("hive_read limit=50", lambda: tools.hive_read({"limit": 50}, session_id=f"{room}-w1"))
    timed("pre_llm_call wake line (primary)", lambda: init._on_pre_llm_call(session_id=room))

    size_5 = len(tools.hive_status({}, session_id=f"{room}-coord"))

    # 30 lanes: the shape a bigger wave takes if the ceiling is raised.
    conn = bus.connect(db)
    big = room + "-big"
    bus.ensure_swarm(conn, big)
    for i in range(30):
        bus.register_child(conn, big, f"{big}-m{i:02d}", f"s{i}", f"lane-{i}", "goal " * 20, "leaf", big)
    for i in range(200):
        bus.post(conn, big, f"lane-{i % 30}", "leaf", "finding", f"subj {i}", "x" * 400, None,
                 sender_session=f"{big}-m{i % 30:02d}")
    size_30 = len(tools.hive_status({}, session_id=big))
    conn.close()

    print("\ncontext cost")
    print(f"  one hive_status @ 5 workers / 120 msgs        {size_5:8d} bytes ({size_5/4:.0f} tok)")
    print(f"  one hive_status @ 30 lanes / 200 msgs         {size_30:8d} bytes ({size_30/4:.0f} tok)")
    schemas_all = [v for k, v in vars(schemas).items() if k.startswith("SWARM_") and isinstance(v, dict)]
    blob = json.dumps(schemas_all)
    print(f"  every tool schema (what the parent carries)   {len(blob):8d} bytes ({len(blob)/4:.0f} tok)")
    leaf_names = {
        "hive_post", "hive_inbox", "hive_read", "hive_board",
        "hive_claim", "hive_release", "hive_status", "hive_trace",
    }
    leaf = json.dumps([s for s in schemas_all if s["name"] in leaf_names])
    print(f"  the 8 a leaf actually uses                    {len(leaf):8d} bytes ({len(leaf)/4:.0f} tok)")
    print(f"  a leaf's share of the union                   {len(leaf)/len(blob)*100:.0f}%")

    print("\nstorage")
    print(f"  db bytes after 320 messages / 6 members       {os.path.getsize(db):8d}")
    conn = bus.connect(db)
    out = bus.retention_pass(conn, force=True)
    conn.close()
    print(f"  after a retention pass (nothing past TTL)     {os.path.getsize(db):8d} "
          f"(rooms trimmed: {out['rooms']})")
    print(f"\n  hook {hook:.2f} ms · status {status_ms:.2f} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

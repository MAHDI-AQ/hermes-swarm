#!/usr/bin/env python3
"""Bench the v7.0 swarm bus: hot hook paths, status/scope reads, and schema token budget.

    python tests/bench_swarm.py

No pytest, no host: loads the plugin package cleanly, builds a scope with five
active workers + steps, and times the paths that run inside a child's turn.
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
    print(f"  {label:54s} {ms:8.2f} ms  x{n}")
    return ms


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="swarm-bench-v7-")
    os.environ["HERMES_HOME"] = tmp
    init, bus, tools, schemas = load()
    db = bus.db_path()
    os.makedirs(os.path.dirname(db), exist_ok=True)
    tools._db_path = lambda: db

    root = "20261206_120000_bench01"
    conn = bus.connect(db)
    scope = bus.scope_open(
        conn,
        root_swarm_id=root,
        owner_session=root,
        tier="B",
        vision_anchor="Bench v7 scope",
        scope_id=root,
    )
    sid = scope["scope_id"]
    bus.roster_upsert(conn, sid, root, role_name="coordinator", role_profile="coordinator", parent_session=root)
    for i in range(5):
        child = f"{root}-w{i}"
        bus.roster_upsert(conn, sid, child, role_name=f"lane-{i}", role_profile="coder", parent_session=root)
        st = bus.step_create(conn, sid, name=f"lane-{i}", role_profile="coder", lane_key=f"lane-{i}")
        bus.step_claim_cas(conn, sid, child, role_name=f"lane-{i}", lane_key=f"lane-{i}")
        _ = st
    for i in range(120):
        bus.post_msg(
            conn,
            sid,
            f"{root}-w{i % 5}",
            f"lane-{i % 5}",
            "info",
            f"finding {i}: " + ("z" * 200),
        )
    bus.close_pooled(db)

    print("\nlatency (WAL, warm connection cache)")
    hook_ms = timed(
        "post_tool_call hook (one child tool call)",
        lambda: init._on_post_tool_call(
            tool_name="read_file", args={"path": "x.py"}, result="ok", session_id=f"{root}-w1"
        ),
    )
    scope_ms = timed(
        "hive_scope status (5 workers, 120 messages)",
        lambda: tools.hive_scope({"action": "status", "scope_id": sid}, session_id=root),
    )
    timed("hive_inbox (worker)", lambda: tools.hive_inbox({"scope_id": sid}, session_id=f"{root}-w1"))
    timed("pre_llm_call wake line (primary)", lambda: init._on_pre_llm_call(session_id=root))

    size_5 = len(tools.hive_scope({"action": "status", "scope_id": sid}, session_id=root))

    # 30 lanes: stress shape
    conn = bus.connect(db)
    big = root + "-big"
    big_scope = bus.scope_open(
        conn, root_swarm_id=big, owner_session=big, tier="C", vision_anchor="Big bench", scope_id=big
    )
    bsid = big_scope["scope_id"]
    for i in range(30):
        c = f"{big}-m{i:02d}"
        bus.roster_upsert(conn, bsid, c, role_name=f"lane-{i}", role_profile="coder", parent_session=big)
        bus.step_create(conn, bsid, name=f"lane-{i}", role_profile="coder", lane_key=f"lane-{i}")
        bus.step_claim_cas(conn, bsid, c, role_name=f"lane-{i}", lane_key=f"lane-{i}")
    for i in range(200):
        bus.post_msg(
            conn, bsid, f"{big}-m{i % 30:02d}", f"lane-{i % 30}", "info", f"subj {i}: " + ("x" * 300)
        )
    bus.close_pooled(db)
    size_30 = len(tools.hive_scope({"action": "status", "scope_id": bsid}, session_id=big))

    print("\ncontext cost")
    print(f"  hive_scope status @ 5 workers / 120 msgs      {size_5:8d} bytes ({size_5/4:.0f} tok)")
    print(f"  hive_scope status @ 30 lanes / 200 msgs       {size_30:8d} bytes ({size_30/4:.0f} tok)")
    all_blob = json.dumps(schemas.ALL_SCHEMAS)
    leaf_blob = json.dumps(schemas.LEAF_SCHEMAS)
    print(f"  all {len(schemas.ALL_SCHEMAS)} schemas (swarm-manage)                {len(all_blob):8d} bytes ({len(all_blob)/4:.0f} tok)")
    print(f"  {len(schemas.LEAF_SCHEMAS)} schemas (swarm-leaf)                      {len(leaf_blob):8d} bytes ({len(leaf_blob)/4:.0f} tok)")
    print(f"  db bytes after 320 messages / 35 members      {os.path.getsize(db):8d}")
    print(f"\n  hook {hook_ms:.2f} ms · scope status {scope_ms:.2f} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

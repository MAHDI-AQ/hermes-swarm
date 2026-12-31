"""Forensic item 7: /state field-level parity for desktop 07*/10* consumers.

The desktop hive/workstream panels read a top-level ``steps`` list from the
/state payload (desktop-src/src/10a-graph-hive.js, 07a/07b/07c). The backend
must surface the real member step list at that key (additive), never omit it.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def test_state_exposes_top_level_steps_for_desktop_consumers(tmp_path: Path) -> None:
    from test_dashboard_api_v3_bridge import _seed, _client, _load_dash

    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    st = client.get(f"/state?run_id={rid}").json()

    steps = st.get("steps")
    assert isinstance(steps, list), "top-level 'steps' must be a list for desktop consumers"
    assert len(steps) == 3, "one step per seeded member"
    assert {s["id"] for s in steps} == {"w1", "w2", "w3"}
    assert all(("state" in s or "status" in s) for s in steps), "10a reads s.status || s.state"
    assert st["overview"]["steps"] == steps


def test_state_empty_run_still_provides_steps_container(tmp_path: Path) -> None:
    from test_dashboard_api_v3_bridge import _client, _load_dash

    client = _client(_load_dash(), tmp_path / "nowhere" / "swarm.db")
    st = client.get("/state").json()
    assert isinstance(st.get("steps"), list)
    assert st["steps"] == []

"""v0.35.0 Lane L8 regression tests — generalized prompts, skills, EL-08 & EL-02 parity.

Verifies:
1. ``skills/swarm/SKILL.md``, ``skills/swarm-cooperation/SKILL.md``, and
   ``_runner/work_packet.py`` carry Wave-0 contract-first parallelism,
   ``>600-900 LOC`` cohesive module splitting, structured ``facts`` guidance,
   omitting ``verdict_data.falsifier`` on ``PASS``, Windows Node ESM
   ``pathToFileURL(p).href``, ``$SCRATCH_DIR`` (never ``/tmp``), and
   target-matched generalized proof artifacts (visual/CLI/API/library).
2. Zero game-specific hardcoding leaks into prompts or bundled skills.
3. Frontmatter ``version: "0.35.0"`` stays intact in both bundled skills.
4. Stratum 0 remains byte-identical across all child seats (``EL-08``) and
   ``warden`` stays strictly read-only without scratch writes (``EL-02``).
5. Non-code / jargon-free worker packets stay free of Node/ESM/git jargon.
6. Live ``compile_work_packet()`` injects the right guidance for coordinator,
   coder, and verifier seats without blowing the packet budget.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _read(rel_path: str) -> str:
    return (REPO_ROOT / rel_path).read_text(encoding="utf-8", errors="replace")


@pytest.mark.parametrize("rel_path", ["skills/swarm/SKILL.md", "skills/swarm-cooperation/SKILL.md"])
def test_skill_frontmatter_version_and_v35_guidance(rel_path: str) -> None:
    text = _read(rel_path)
    low = text.lower()
    manifest_ver = next(
        (ln.split(":", 1)[1].strip().strip("\"'") for ln in _read("plugin.yaml").splitlines() if ln.strip().startswith("version:")),
        "",
    )
    assert manifest_ver and f'version: "{manifest_ver}"' in text, f"{rel_path} version frontmatter drifted from plugin.yaml ({manifest_ver})"
    assert "wave-0 contract-first" in low
    assert "600-900 loc" in low
    assert "pathtofileurl" not in low  # Node-on-Windows hygiene lives in code-scoped work_packet.py, not global skills
    assert "$scratch_dir" in low
    assert "never `/tmp`" in low or "not `/tmp`" in low
    assert 'facts=[{"key":' in text
    assert "verdict_data.falsifier" in text
    assert "pass" in low
    # Target-matched generalized proof artifacts (no game-specific hardcoding)
    for kind in ("visual/web", "cli", "api", "library/data"):
        assert kind in low, f"{rel_path} missing generalized proof target kind {kind!r}"
    for game_word in ("pinball", "arcade", "brick-breaker", "ricochet", "orbital"):
        assert game_word not in low, f"{rel_path} leaked game-specific word {game_word!r}"
    assert "```bash" not in low
    assert " && " not in text


def _setup_packet_scope(tmp_path: pathlib.Path, *, domain: str = "software") -> tuple[object, pathlib.Path, str]:
    import bus

    db_path = tmp_path / "swarm.db"
    conn = bus.connect(db_path)
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    scope_id = "sw-l8test"
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="sess-owner",
        tier="B",
        vision_anchor={
            "goal": "Build a modular multi-interface service with verification",
            "constraints": "stay inside owned paths",
            "acceptance": "all checks pass",
        },
        scope_id=scope_id,
        loop_spec={"project_root": str(proj), "cwd": str(proj), "domain_profile": domain},
    )
    return conn, db_path, scope_id


def test_work_packet_injects_v35_guidance_per_seat(tmp_path: pathlib.Path) -> None:
    import bus
    from _runner import work_packet as wp

    conn, db_path, scope_id = _setup_packet_scope(tmp_path, domain="software")
    try:
        # Coordinator packet: Wave-0 contract-first + >600-900 LOC split + hygiene + proof
        coord_scr = str(tmp_path / "scratch-coord")
        coord_id = bus.step_create(
            conn,
            scope_id,
            name="coordinator",
            role_profile="coordinator",
            lane_key="coordinator",
            work_packet={"objective": "Coordinate parallel delivery", "scratch_dir": coord_scr},
        )
        coord_pkt = wp.compile_work_packet(conn, scope_id, coord_id)
        coord_low = coord_pkt.lower()
        assert "wave-0 contract-first" in coord_low
        assert "600-900 loc" in coord_low
        assert "pathtofileurl" in coord_low
        assert 'facts=[{"key":' in coord_pkt
        assert "visual/web" in coord_low and "cli" in coord_low and "api" in coord_low and "library/data" in coord_low
        assert coord_scr in coord_pkt
        assert "temp=$scratch_dir (never /tmp)" in coord_low
        assert len(coord_pkt) <= wp.WORK_PACKET_MAX_CHARS

        # Coder packet: hygiene + proof + scratch_dir (no falsifier-on-PASS clutter)
        coder_scr = str(tmp_path / "scratch-core")
        coder_id = bus.step_create(
            conn,
            scope_id,
            name="core",
            role_profile="coder",
            lane_key="core",
            work_packet={"objective": "Implement core module", "allowed_paths": ["src/core.py"], "scratch_dir": coder_scr},
        )
        coder_pkt = wp.compile_work_packet(conn, scope_id, coder_id)
        assert "pathtofileurl" in coder_pkt.lower()
        assert 'facts=[{"key":' in coder_pkt
        assert "600-900 loc" in coder_pkt.lower()
        assert "proof: visual/web=" in coder_pkt.lower()
        assert coder_scr in coder_pkt
        assert "omit verdict_data.falsifier on pass" not in coder_pkt.lower()

        # Verifier packet: explicit falsifier-on-PASS rule + proof + read-only project
        ver_scr = str(tmp_path / "scratch-ver")
        ver_id = bus.step_create(
            conn,
            scope_id,
            name="verifier",
            role_profile="verifier",
            lane_key="verifier",
            work_packet={"objective": "Verify deliverables", "read_only": True, "review_paths": ["src/core.py"], "scratch_dir": ver_scr},
        )
        ver_pkt = wp.compile_work_packet(conn, scope_id, ver_id)
        assert "omit verdict_data.falsifier on pass" in ver_pkt.lower()
        assert "never put 'none'" in ver_pkt.lower()
        assert "read-only project:" in ver_pkt.lower()
        assert "proof: visual/web=" in ver_pkt.lower()

        # Zero game-specific hardcoding in generated packets
        for pkt in (coord_pkt, coder_pkt, ver_pkt):
            low = pkt.lower()
            for game_word in ("pinball", "arcade", "brick-breaker", "ricochet", "orbital"):
                assert game_word not in low
    finally:
        bus.close_pooled(db_path)


def test_non_code_worker_stays_jargon_free(tmp_path: pathlib.Path) -> None:
    import bus
    from _runner import work_packet as wp

    conn, db_path, scope_id = _setup_packet_scope(tmp_path, domain="writing")
    try:
        sid = bus.step_create(
            conn,
            scope_id,
            name="writer",
            role_profile="documenter",
            lane_key="writer",
            work_packet={
                "objective": "Draft executive brief",
                "allowed_paths": ["brief.md"],
                "scratch_dir": str(tmp_path / "scratch-writer"),
            },
        )
        pkt = wp.compile_work_packet(conn, scope_id, sid)
        low = pkt.lower()
        assert "pathtofileurl" not in low
        assert "600-900 loc" not in low
    finally:
        bus.close_pooled(db_path)


def test_el08_stratum0_parity_and_el02_warden_readonly() -> None:
    from _runner import hermes_bridge as hb
    from _runner.packets import judge, radix

    expected = radix.stratum0_block(include_schemas=False)
    full = radix.stratum0_block(include_schemas=True)
    # L8 must not have mutated Stratum 0 differently per seat
    prefixes = set()
    for role, toolsets, disabled in (
        ("coordinator", ["swarm-manage", "swarm-collab", "swarm-leaf"], []),
        ("coder", ["swarm-leaf"], ["swarm-manage", "swarm-collab"]),
        ("verifier", ["swarm-leaf"], ["swarm-manage", "swarm-collab"]),
        ("chore", ["swarm-leaf"], ["swarm-manage", "swarm-collab"]),
    ):
        kw = hb._build_child_kwargs(
            goal="goal",
            context=f"{full}\n\n[Stratum 1 — shared constitution + Turn-0 context]\nGoal: x",
            toolsets=toolsets,
            disabled_toolsets=disabled,
            model=None,
            parent_agent=None,
            role=role,
        )
        prefixes.add(str(kw["context"]).split("[Stratum 1", 1)[0].rstrip())
    assert prefixes == {expected}

    warden_g = judge.guidance({"role": "warden", "scratch_dir": "/tmp/s"})
    assert "only in /tmp/s" not in warden_g

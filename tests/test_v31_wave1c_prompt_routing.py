"""v0.31 Wave 1C — System Prompt Budget, Opt-In Ordering, Honest Launch Ack & Greenfield Routing.

Proves:
  1. ``register(ctx)`` registers ``hermes-swarm`` with ``SYSTEM_PROMPT_SECTION_MAX_CHARS`` (1200) and
     ``hermes-swarm-host-defer`` with ``DEFERRED_HIVE_SECTION_MAX_CHARS`` (400); the rendered primary
     system prompt fits comfortably under the cap (``0 < len(text) <= 1080 <= registered_max_chars``),
     stale ``_hooks/state.py`` messages align with ``hive_scope(action='launch', ...)``, and cold
     sessions short-circuit before ``shift_ritual`` touches disk.
  2. ``_hooks/opt_in.py`` checks explicit ``/swarm <goal>`` / skill-marker segments before negation
     or diagnostic regexes so ``/swarm fix the broken swarm tests`` and
     ``/swarm debug error in hermes-swarm`` stay armed, while ``/swarm stop``/``off``/``status``
     and non-slash prose negations still opt out.
  3. ``commands._launch_swarm`` emits a crisp, honest ack without fake ``0 files · 0 dirs`` metrics
     or leaked ``needs_coordinator=...`` syntax; ``/swarm wrap ...``, ``/swarm suggest ...``, and
     ``/swarm help me ...`` launch as goals instead of getting swallowed by ``_qol_dispatch``;
     Primary Turn-1 dispatch and ``_runner/packets/primary.py`` teach native async launch.
  4. ``topology_gate.admit_topology`` on empty greenfield workspaces admits Tier-2 for >= 2 disjoint
     builder steps (including nested ``js/engine/``, ``js/audio/``, ``js/ui/``), honors explicit
     ``needs_coordinator=True``, stays lean Tier-1 by default, and never scans ``$HOME``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _kit import load

bus = load("bus")
init = load("__init__")
commands = load("commands")
pre_llm = load("_hooks.pre_llm")
opt_in = load("_hooks.opt_in")
hook_state = load("_hooks.state")
topology_gate = load("_runner.topology_gate")
primary_packet = load("_runner.packets.primary")


class _RecordingCtx:
    def __init__(self, cwd: str = "") -> None:
        self._cwd = cwd
        self.prompt_sections: dict[str, dict[str, Any]] = {}
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, dict[str, Any]] = {}
        self.injected: list[tuple[str, str]] = []
        self.config: dict[str, Any] = {}

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

    def register_tool(self, *, name: str, toolset: str, schema: Any, handler: Any) -> None:
        pass

    def register_hook(self, name: str, fn: Any) -> None:
        self.hooks[name] = fn

    def register_command(self, name: str, fn: Any, **kwargs: Any) -> None:
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name: str, path: Any, **kwargs: Any) -> None:
        pass

    def register_system_prompt_section(self, name: str, fn: Any, **kwargs: Any) -> None:
        self.prompt_sections[name] = {"fn": fn, **kwargs}

    def on_unload(self, fn: Any) -> None:
        pass

    def inject_message(self, content: str, *, session_key: str = "") -> bool:
        self.injected.append((session_key, content))
        return True


def _clear_opt_in_state() -> None:
    with init._OPT_IN_LOCK:
        init._LIVE_LLM_SESSIONS.clear()
        init._SWARM_OPT_IN_SESSIONS.clear()
        init._SLASH_OPT_IN_SESSIONS.clear()
        init._OPT_OUT_SESSIONS.clear()
        init._TURN_STATUS_ONLY_SESSIONS.clear()
        init._STICKY_PROMPT_MODE.clear()
        init._KNOWN_COLD_SESSIONS.clear()
    with init._ROLE_HINT_LOCK:
        init._ROLE_HINT_QUEUE.clear()


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    _clear_opt_in_state()
    yield
    _clear_opt_in_state()
    init._PLUGIN_CTX = None


# ── 1. System prompt cap, state alignment & cold shift_ritual short-circuit ──


def test_system_prompt_section_fits_registered_max_chars_with_headroom(tmp_path):
    assert init.SYSTEM_PROMPT_SECTION_MAX_CHARS == 1200
    assert init.DEFERRED_HIVE_SECTION_MAX_CHARS == 400
    assert pre_llm.SYSTEM_PROMPT_SECTION_MAX_CHARS == 1200
    assert pre_llm.DEFERRED_HIVE_SECTION_MAX_CHARS == 400

    ctx = _RecordingCtx(cwd=str(tmp_path))
    init.register(ctx)

    main_sec = ctx.prompt_sections["hermes-swarm"]
    defer_sec = ctx.prompt_sections["hermes-swarm-host-defer"]
    assert main_sec["max_chars"] == init.SYSTEM_PROMPT_SECTION_MAX_CHARS == 1200
    assert defer_sec["max_chars"] == init.DEFERRED_HIVE_SECTION_MAX_CHARS == 400

    sid = "sess-wave1c-prompt"
    init.mark_swarm_opt_in(sid, slash_or_skill=True, user_armed=True)
    rendered = main_sec["fn"]({"platform": "desktop", "session_id": sid})
    assert 0 < len(rendered.strip()) <= 1080 < main_sec["max_chars"]
    assert "Primary (orchestrator)" in rendered
    assert "hive_scope(action='launch'" in rendered
    assert "end your turn" in rendered.lower()
    assert "User <-> Primary <-> @coordinator" in rendered
    assert "Never edit files" in rendered

    defer_rendered = defer_sec["fn"]({"platform": "desktop", "session_id": sid})
    assert 0 < len(defer_rendered.strip()) <= defer_sec["max_chars"]

    # Stale state.py messages must align with hive_scope(action='launch', ...) and not contradict prefix.
    for msg in (
        hook_state._SWARM_DISCOVERY_BLOCK_MSG,
        hook_state._PRIMARY_SPAWN_COORD_BLOCK_MSG,
        hook_state._DYNAMIC_SWARM_REMINDER,
    ):
        assert "hive_scope(action='launch'" in msg
        assert "hive_spawn(name='coordinator'" not in msg


def test_cold_session_short_circuits_before_shift_ritual_disk_io(tmp_path, monkeypatch):
    ctx = _RecordingCtx(cwd=str(tmp_path))
    init.register(ctx)
    sid = "sess-cold-no-shift-io"

    # Turn 1 marks the ordinary non-swarm session known-cold.
    assert ctx.hooks["pre_llm_call"](
        session_id=sid,
        platform="desktop",
        user_message="What is 2 + 2?",
        cwd=str(tmp_path),
    ) is None

    # Turn 2 must hit the O(1) RAM cold short-circuit BEFORE calling shift_ritual.
    shift_calls: list[str] = []

    class _SpyShift:
        @staticmethod
        def shift_start_packet_for_session(*args, **kwargs):
            shift_calls.append("called")
            return "should not run"

    monkeypatch.setattr(pre_llm, "_brain_focus_module", lambda name: _SpyShift() if name == "shift_ritual" else None)
    assert ctx.hooks["pre_llm_call"](
        session_id=sid,
        platform="desktop",
        user_message="Tell me a joke about penguins.",
        cwd=str(tmp_path),
    ) is None
    assert shift_calls == []


# ── 2. Opt-in negation ordering bug ──────────────────────────────────────────


@pytest.mark.parametrize(
    "msg",
    [
        "/swarm fix the broken swarm tests",
        "/swarm debug error in hermes-swarm",
        "/swarm investigate crash when using hermes-swarm with subagents",
        "/swarm fix the bug in swarm stop handling without breaking solo mode",
        "/swarm help me refactor auth",
    ],
)
def test_explicit_slash_swarm_goal_is_never_negated_by_goal_words(tmp_path, msg):
    assert opt_in._is_slash_or_skill_opt_in_message(msg) is True
    assert opt_in._is_explicit_swarm_opt_in_message(msg) is True
    assert opt_in._classify_opt_out_message(msg) == (False, False)

    ctx = _RecordingCtx(cwd=str(tmp_path))
    init.register(ctx)
    sid = f"sess-optin-{abs(hash(msg)) % 100000}"
    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=msg)
    assert init._is_user_armed(sid) is True
    assert init._is_opted_out(sid) is False


@pytest.mark.parametrize(
    ("msg", "expected_opt_out"),
    [
        ("/swarm stop", (True, True)),
        ("/swarm off", (True, True)),
        ("/swarm status", (False, True)),
        ("/swarm help", (False, True)),
        ("/swarm help room", (False, True)),
        ("don't use a swarm for this", (True, False)),
        ("why did the swarm start?", (True, False)),
    ],
)
def test_stop_status_and_prose_negation_still_opt_out(msg, expected_opt_out):
    assert opt_in._is_slash_or_skill_opt_in_message(msg) is False
    assert opt_in._is_explicit_swarm_opt_in_message(msg) is False
    assert opt_in._classify_opt_out_message(msg) == expected_opt_out


# ── 3. Honest launch ack, goal-swallowing verbs & async Primary dispatch ─────


def test_launch_ack_is_honest_and_never_leaks_zero_metrics_or_tool_syntax(tmp_path):
    # Non-empty repo without CLI flags -> crisp 3-line ack, no fake 0 files/0 dirs, no tool syntax.
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
    ctx_repo = _RecordingCtx(cwd=str(repo))
    ack = commands._launch_swarm(ctx_repo, "Refactor parser error handling", inject_key="k1", owner_id="s1")

    lines = ack.splitlines()
    assert lines == [
        "hermes-swarm: swarm launch queued",
        "  ✓ Goal — Refactor parser error handling",
        "  ● Handed to Primary — launching team now",
    ]
    assert "0 files" not in ack
    assert "0 dirs" not in ack
    assert "needs_coordinator=" not in ack
    assert "hive_scope(" not in ack

    # Empty greenfield dir -> honest greenfield workspace line, still zero fake metrics/tool syntax.
    empty_dir = tmp_path / "greenfield"
    empty_dir.mkdir()
    ctx_gf = _RecordingCtx(cwd=str(empty_dir))
    ack_gf = commands._launch_swarm(ctx_gf, "Build a retro arcade game", inject_key="k2", owner_id="s2")
    assert "hermes-swarm: swarm launch queued" in ack_gf
    assert "✓ Goal — Build a retro arcade game" in ack_gf
    assert "Workspace — greenfield (isolated Topic Space)" in ack_gf
    assert "● Handed to Primary — launching team now" in ack_gf
    assert "0 files" not in ack_gf
    assert "needs_coordinator=" not in ack_gf

    # Injected Primary dispatch teaches async launch + greenfield/multi-subsystem routing.
    dispatched = ctx_gf.injected[-1][1]
    assert "empty/greenfield -> isolated Topic Space" in dispatched
    assert "hive_scope(action='launch'" in dispatched and "pin_sources" in dispatched
    assert "end your turn" in dispatched.lower() or "and wait" in dispatched.lower()
    assert "Parallel specialists by default" in dispatched
    assert "needs_coordinator=True" in dispatched

    # Primary packet also teaches native async interactive launch.
    pkt_guide = primary_packet.guidance({})
    assert "hive_scope(action='launch'" in pkt_guide and "pin_sources" in pkt_guide
    assert "end your turn immediately" in pkt_guide.lower()
    assert "needs_coordinator=True" in pkt_guide


@pytest.mark.parametrize(
    "goal_args",
    [
        "wrap the API client with retries",
        "suggest a caching design",
        "help me refactor auth",
    ],
)
def test_qol_verbs_do_not_swallow_goal_sentences(tmp_path, goal_args):
    ctx = _RecordingCtx(cwd=str(tmp_path))
    handler = commands._make_swarm_launch_handler(ctx)
    out = handler(goal_args, session_key="k-goal", session_id="s-goal")
    assert out.startswith("hermes-swarm: swarm launch queued"), out
    assert ctx.injected and goal_args in ctx.injected[-1][1]


def test_bare_and_flag_qol_verbs_still_dispatch(tmp_path):
    ctx = _RecordingCtx(cwd=str(tmp_path))
    handler = commands._make_swarm_launch_handler(ctx)

    help_out = handler("help", session_key="k-qol", session_id="s-qol")
    assert "Master Table" in help_out
    room_help = handler("help room", session_key="k-qol", session_id="s-qol")
    assert "room" in room_help.lower()
    suggest_out = handler("suggest", session_key="k-qol", session_id="s-qol")
    assert "suggestions for" in suggest_out.lower()
    wrap_out = handler("wrap --dry", session_key="k-qol", session_id="s-qol")
    assert "wrap" in wrap_out.lower()
    assert ctx.injected == []


# ── 4. Greenfield & multi-subsystem topology admission ───────────────────────


def test_topology_gate_greenfield_disjoint_tier2_coordinator_and_tier1_default(tmp_path):
    gf = tmp_path / "empty_project"
    gf.mkdir()

    # 1. Greenfield + >= 2 disjoint builder steps -> Tier-2 parallel builders (no collapse!).
    steps_3 = [
        {"name": "engine", "role": "coder", "paths": ["js/engine/"], "objective": "Build loop & physics"},
        {"name": "audio", "role": "coder", "paths": ["js/audio/"], "objective": "Build WebAudio synth"},
        {"name": "ui", "role": "coder", "paths": ["js/ui/"], "objective": "Build HUD & menus"},
        {"name": "qa", "role": "verifier", "paths": [], "objective": "Playtest and verify"},
    ]
    adm_3 = topology_gate.admit_topology(project_root=gf, steps=steps_3)
    assert adm_3.file_count == 0
    assert adm_3.tier == "tier_2"
    assert adm_3.needs_coordinator is False
    assert adm_3.collapse_to_pair is False
    assert adm_3.max_workers == 3
    assert adm_3.disjoint_roots == ("js/engine", "js/audio", "js/ui")

    steps_2 = steps_3[:2]
    adm_2 = topology_gate.admit_topology(project_root=gf, steps=steps_2)
    assert adm_2.tier == "tier_2"
    assert adm_2.collapse_to_pair is False
    assert adm_2.max_workers == 2
    assert adm_2.disjoint_roots == ("js/engine", "js/audio")

    # 2. Explicit needs_coordinator=True is honored without requiring operator_opt_in.
    adm_coord = topology_gate.admit_topology(
        project_root=gf,
        args={"needs_coordinator": True, "goal": "Coordinated multi-workstream build"},
    )
    assert adm_coord.tier == "tier_3"
    assert adm_coord.needs_coordinator is True
    assert adm_coord.collapse_to_pair is False

    # 3. Greenfield with neither disjoint steps nor needs_coordinator stays lean Tier-1.
    adm_t1 = topology_gate.admit_topology(project_root=gf, args={"goal": "Build a tiny CLI"})
    assert adm_t1.tier == "tier_1"
    assert adm_t1.needs_coordinator is False
    assert adm_t1.auto_plan_pair is True

    # 4. Overlapping builder steps on greenfield still collapse to Tier-1.
    overlap = [
        {"role": "coder", "paths": ["js/engine/main.js"], "objective": "a"},
        {"role": "coder", "paths": ["js/engine/main.js"], "objective": "b"},
    ]
    adm_overlap = topology_gate.admit_topology(project_root=gf, steps=overlap)
    assert adm_overlap.tier == "tier_1"
    assert adm_overlap.collapse_to_pair is True


def test_measure_workspace_workload_never_scans_home_dir():
    rep = topology_gate.measure_workspace_workload(Path.home())
    assert rep.file_count == 0
    assert rep.total_bytes == 0
    assert rep.est_tokens == 0
    assert rep.top_dirs == ()

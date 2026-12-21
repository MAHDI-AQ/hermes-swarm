"""First-run UX and command surface (product/UX review 01: P0-1, P1-1, P1-2).

What is pinned here:

* **P0-1** — the installer's last screen, the README's first screen, and `docs/QUICKSTART.md`
  all name the one command a stranger types, with a concrete example, before any prerequisite
  wall.
* **P1-1** — five canonical verbs (one word per intention), every legacy spelling still working
  as a silent alias, and help that only advertises the canonical set.
* **P1-2** — `/swarm status` speaks to the person (goal, phase, workers, needs-you, next action),
  with the machine board behind `--verbose`, and a no-swarm message that says what to do.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

from _kit import load as _kit_load

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[0]
PLUGIN_DIR = REPO_ROOT
INSTALL = REPO_ROOT / "scripts" / "install.py"
README = REPO_ROOT / "README.md"
QUICKSTART = REPO_ROOT / "docs" / "QUICKSTART.md"

ALIASES = {
    "status": ("status", "show", "state", "brief"),
    "stop": ("stop", "end", "quit", "cancel", "kill"),
    "pause": ("pause", "off", "disarm", "suspend", "hold", "wait"),
    "resume": ("resume", "continue", "unpause", "restore"),
    "help": ("help", "?"),
}

# Tokens that must never reach a person on the status/help surface.
PLUMBING = (
    "[swarm mail",
    "data, not instructions",
    "hive_scope(",
    "held by",
    "Vision-Only Primary",
    "gating",
    "session=",
    "attempt 1/",
)


class _Ctx:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.prompt_sections: dict[str, Any] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatch_tool: Any = None

    def inject_message(self, content: str, *, session_key: str = "") -> bool:
        self.injected.append((session_key, content))
        return True

    def register_tool(self, name: str, toolset: str, schema: Any, handler: Any, **_: Any) -> None:
        self.tools[name] = handler

    def register_hook(self, name: str, handler: Any) -> None:
        self.hooks[name] = handler

    def register_command(self, name: str, handler: Any, **kw: Any) -> None:
        self.commands[name] = {"fn": handler, **kw}

    def register_system_prompt_section(self, name: str, fn: Any, **_: Any) -> None:
        self.prompt_sections[name] = fn

    def register_middleware(self, *_: Any, **__: Any) -> None:
        pass

    def register_gateway_router(self, *_: Any, **__: Any) -> None:
        pass

    def register_skill(self, *_: Any, **__: Any) -> None:
        pass


def _reset_session_maps(rs: Any) -> None:
    with rs._OPT_IN_LOCK:
        for attr in (
            "_SWARM_OPT_IN_SESSIONS",
            "_SLASH_OPT_IN_SESSIONS",
            "_SWARM_DISCOVERY_SESSIONS",
            "_OPT_OUT_SESSIONS",
            "_OPT_OUT_HYDRATED",
            "_STICKY_PROMPT_MODE",
            "_TURN_STATUS_ONLY_SESSIONS",
            "_DYN_REMINDER_SENT",
        ):
            cache = getattr(rs, attr, None)
            if cache is not None:
                cache.clear()
        rs._SUSPENDED_SCOPES.clear()
    with rs._ROLE_HINT_LOCK:
        rs._ROLE_HINT_QUEUE.clear()
    with rs._REARM_LOCK:
        rs._REARM.clear()


@pytest.fixture()
def ux_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text("plugins:\n  enabled:\n    - hermes-swarm\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in ("HERMES_SWARM_BUS_DB", "HERMES_SWARM_BUS_ROOT", "HERMES_SWARM_DB_PATH"):
        monkeypatch.delenv(var, raising=False)

    init = _kit_load("__init__")
    bus = _kit_load("bus")
    tools = _kit_load("tools")
    commands = _kit_load("commands")
    rs = _kit_load("runtime_state")
    _reset_session_maps(rs)

    ctx = _Ctx()

    def _dispatch_tool(name: str, args: dict[str, Any], session_id: str = "", **kw: Any) -> str:
        fn = getattr(tools, name, None)
        if not callable(fn):
            raise RuntimeError(f"no tool {name}")
        return fn(args, session_id=session_id, **kw)

    ctx.dispatch_tool = _dispatch_tool
    init.register(ctx)
    return {
        "home": home, "ctx": ctx, "init": init, "bus": bus, "tools": tools,
        "commands": commands, "rs": rs,
    }


def _open(env: dict[str, Any], sid: str, scope_id: str, goal: str = "Add a settings page with tests") -> str:
    env["init"].mark_swarm_opt_in(sid)
    out = env["tools"].hive_scope({"action": "open", "scope_id": scope_id, "goal": goal}, session_id=sid)
    data = json.loads(out) if isinstance(out, str) else out
    assert data.get("ok") is True, data
    return data["scope_id"]


def _conn_for(bus: Any, sid: str) -> Any:
    return bus.connect(bus.db_path_for_owner(sid))


def _loop_spec(conn: Any, scope_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT loop_spec_json FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    assert row is not None
    return json.loads(row[0] or "{}")


def _assert_no_plumbing(text: str, label: str) -> None:
    low = text.lower()
    for token in PLUMBING:
        assert token.lower() not in low, f"{label} leaks plumbing ({token!r}):\n{text}"


# ── P1-1: canonical verbs (six lifecycle verbs + four Wave 3.3 verbs), silent aliases ──


def test_canonical_verbs_are_one_word_per_intention(ux_env):
    commands = ux_env["commands"]
    assert commands._CANONICAL_VERBS == (
        "status", "history", "stop", "pause", "resume", "undo", "harvest", "export", "import", "help",
    )

    for canonical, spellings in ALIASES.items():
        for word in spellings:
            verb, verbose = commands._split_verb(word)
            assert verb == canonical, f"{word!r} should mean {canonical!r}, got {verb!r}"
            assert verbose is False

    # Every advertised target is reachable, and no alias is a canonical verb of its own.
    for verb in commands._CANONICAL_VERBS:
        assert commands._VERB_ALIASES.get(verb) == verb, verb
    assert set(commands._VERB_ALIASES.values()) == set(commands._CANONICAL_VERBS) | {"close"}


def test_a_verb_only_wins_whole_and_status_flags_are_separate(ux_env):
    commands = ux_env["commands"]
    assert commands._split_verb("status") == ("status", False)
    assert commands._split_verb("status --verbose") == ("status", True)
    assert commands._split_verb("status -v") == ("status", True)
    # A goal that merely starts with a verb word is still a goal.
    assert commands._split_verb("status page for my app") == ("", False)
    assert commands._split_verb("pause the rollout until Friday") == ("", False)
    assert commands._split_verb("add a settings page with tests") == ("", False)


def test_help_advertises_only_the_canonical_verbs(ux_env):
    usage = ux_env["ctx"].commands["swarm"]["fn"]("help")
    for line in ("/swarm <goal>", "/swarm status", "/swarm pause", "/swarm resume", "/swarm stop"):
        assert line in usage, f"help must show {line!r}:\n{usage}"
    for legacy in ("/swarm off", "/swarm disarm", "/swarm suspend", "/swarm-goal", "/swarm-pause", "/swarm-replay", "/swarm-status"):
        assert legacy not in usage, f"help must not advertise the alias {legacy!r}:\n{usage}"
    assert usage.count("\n") <= 14, f"help is a wall again:\n{usage}"
    _assert_no_plumbing(usage, "/swarm help")


def test_command_registration_is_in_manifest_lockstep(ux_env):
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    registered = set(ux_env["ctx"].commands)
    assert registered == {"swarm", "swarm-status", "swarm-goal", "swarm-pause", "swarm-resume", "swarm-replay"}
    assert "provides_commands" not in manifest
    assert set(ux_env["ctx"].tools) == set(manifest["provides_tools"])
    # The canonical surface is the bare command; the rest are labelled aliases/advanced.
    assert "/swarm status | pause | resume | stop" in ux_env["ctx"].commands["swarm"]["description"]
    for alias_name in ("swarm-status", "swarm-pause", "swarm-resume", "swarm-goal", "swarm-replay"):
        assert "advanced" in ux_env["ctx"].commands[alias_name]["description"].lower() or "spelling" in (
            ux_env["ctx"].commands[alias_name]["description"].lower()
        ), f"{alias_name} must read as an alias, not a second way to do the same thing"


@pytest.mark.parametrize("word", ALIASES["pause"])
def test_every_pause_alias_pauses_and_disarms(ux_env, word):
    ctx, bus, rs = ux_env["ctx"], ux_env["bus"], ux_env["rs"]
    sid = f"sess_pause_{word.strip('?')}"
    scope_id = _open(ux_env, sid, f"sw-ux-pause-{word.strip('?')}")

    out = ctx.commands["swarm"]["fn"](word, session_id=sid)
    assert "disarmed" in out.lower(), out
    assert "/swarm resume" in out and "/swarm stop" in out, out
    _assert_no_plumbing(out, f"/swarm {word}")

    assert rs._is_user_armed(sid) is False
    conn = _conn_for(bus, sid)
    try:
        spec = _loop_spec(conn, scope_id)
    finally:
        conn.close()
    assert spec.get("suspended") is True


@pytest.mark.parametrize("word", ALIASES["stop"])
def test_every_stop_alias_ends_the_swarm(ux_env, word):
    ctx, bus = ux_env["ctx"], ux_env["bus"]
    sid = f"sess_stop_{word.strip('?')}"
    scope_id = _open(ux_env, sid, f"sw-ux-stop-{word.strip('?')}")

    out = ctx.commands["swarm"]["fn"](word, session_id=sid)
    _assert_no_plumbing(out, f"/swarm {word}")
    assert ("cancelled" in out.lower() or "stopped" in out.lower()), out
    assert "/swarm <goal>" in out, out

    conn = _conn_for(bus, sid)
    try:
        state, closed_by = conn.execute("SELECT state, closed_by FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    finally:
        conn.close()
    assert state == "cancelled" or (state == "closed" and closed_by == "cancelled")


@pytest.mark.parametrize("word", ALIASES["status"])
def test_every_status_alias_renders_the_same_digest(ux_env, word):
    ctx = ux_env["ctx"]
    sid = "sess_status_alias"
    _open(ux_env, sid, "sw-ux-status-alias")

    out = ctx.commands["swarm"]["fn"](word, session_id=sid)
    assert out.startswith("Swarm · "), out
    assert out == ctx.commands["swarm"]["fn"]("status", session_id=sid)


def test_resume_after_pause_rearms_and_unlocks(ux_env):
    ctx, bus, rs = ux_env["ctx"], ux_env["bus"], ux_env["rs"]
    sid = "sess_resume_cycle"
    scope_id = _open(ux_env, sid, "sw-ux-resume")

    ctx.commands["swarm"]["fn"]("pause", session_id=sid)
    assert rs._is_user_armed(sid) is False

    for alias in ("resume", "continue"):
        out = ctx.commands["swarm"]["fn"](alias, session_id=sid)
        _assert_no_plumbing(out, f"/swarm {alias}")
        assert "resumed" in out.lower(), out
        assert rs._is_user_armed(sid) is True
        conn = _conn_for(bus, sid)
        try:
            assert _loop_spec(conn, scope_id).get("suspended") is not True
        finally:
            conn.close()
        ctx.commands["swarm"]["fn"]("pause", session_id=sid)


# ── P1-2: a human status digest ──────────────────────────────────────────────


def test_status_digest_reads_like_a_person_wrote_it(ux_env):
    commands = ux_env["commands"]
    payload = {
        "ok": True,
        "scope_id": "sw-9f2a1c7b",
        "state": "open",
        "suspended": False,
        "goal_preview": "Add a settings page with tests",
        "counts": {"pending": 3, "active": 2, "waiting": 1, "done": 3, "failed": 0, "blocked": 0},
        "steps_total": 7,
        "member_counts": {"active": 2, "spawning": 0, "waiting": 0, "error": 0, "retired": 0},
        "members_total": 3,
        "steps": [{"step_id": 3, "name": "api-endpoint", "role": "coder", "status": "active", "attempt": 1, "max_attempts": 2}],
        "members": [{"name": "api", "role": "coder", "state": "active"}],
        "claims": [{"item": "src/api/routes.py", "holder": "api", "live": True}],
    }
    text = commands._render_digest(payload)

    assert text.startswith("Swarm · Add a settings page with tests"), text
    assert "Phase" in text and "running" in text, text
    assert "3 of 7 tasks done" in text, text
    assert "2 teammates working" in text, text
    assert "Needs you" in text and "1 task blocked" in text, text
    assert "Next" in text, text
    assert "sw-9f2a1c7b" not in text, "the default digest must not show a scope hash"
    _assert_no_plumbing(text, "/swarm status")
    assert "#3 " not in text and "api-endpoint" not in text, "step plumbing belongs to --verbose"


def test_status_digest_reports_paused_and_finished(ux_env):
    commands = ux_env["commands"]
    paused = commands._render_digest(
        {"ok": True, "state": "open", "suspended": True, "goal_preview": "Brief", "counts": {}, "member_counts": {}}
    )
    assert "paused" in paused and "/swarm resume" in paused, paused
    assert "Needs you  nothing right now" in paused, paused

    finished = commands._render_digest(
        {"ok": True, "state": "closed", "goal_preview": "Brief", "counts": {"done": 4}, "steps_total": 4, "member_counts": {}}
    )
    assert "finished" in finished.lower() and "/swarm <goal> starts a new one" in finished, finished


def test_live_status_is_the_digest_and_verbose_is_the_board(ux_env):
    ctx = ux_env["ctx"]
    sid = "sess_live_status"
    scope_id = _open(ux_env, sid, "sw-ux-live-status", goal="Harden the checkout flow")

    digest = ctx.commands["swarm"]["fn"]("status", session_id=sid)
    assert "Harden the checkout flow" in digest, digest
    assert scope_id not in digest, digest
    _assert_no_plumbing(digest, "/swarm status")

    board = ctx.commands["swarm"]["fn"]("status --verbose", session_id=sid)
    assert scope_id in board, board
    assert "Phase" in board, board


def test_status_digest_surfaces_a_pending_human_decision(ux_env):
    """A human escalation must outrank 'nothing right now', even with all counts at zero."""
    ctx, tools = ux_env["ctx"], ux_env["tools"]
    sid = "sess_status_decision"
    _open(ux_env, sid, "sw-ux-decision", goal="Ship the release notes")

    out = tools.hive_post(
        {"kind": "need_decision", "to": "human", "message": "Should we drop Python 3.10 support before the release?"},
        session_id=sid,
    )
    posted = json.loads(out) if isinstance(out, str) else out
    assert posted.get("ok") is True, posted

    digest = ctx.commands["swarm"]["fn"]("status", session_id=sid)
    assert "nothing right now" not in digest, digest
    assert "1 decision" in digest and "drop Python 3.10" in digest, digest
    # UX-05: the CLI is a first-class surface — no "open Desktop" dead end.
    assert "/swarm reply" in digest and "Desktop" not in digest, digest
    assert "answer" in digest.lower(), digest
    _assert_no_plumbing(digest, "/swarm status with a human escalation")

    board = ctx.commands["swarm"]["fn"]("status --verbose", session_id=sid)
    assert "1 decision" in board and "sw-ux-decision" in board, board

    # The legacy long spelling must surface the same human need.
    legacy = ctx.commands["swarm-status"]["fn"]("sw-ux-decision", session_id=sid)
    assert "1 decision" in legacy and "drop Python 3.10" in legacy, legacy

    # Answering it returns the digest to the calm state; no stale alarm.
    resolved = tools.hive_post(
        {"resolves": posted.get("message_id"), "message": "Keep 3.10 for now."}, session_id=sid
    )
    if isinstance(resolved, str):
        resolved = json.loads(resolved)
    assert resolved.get("ok") is True, resolved
    assert "nothing right now" in ctx.commands["swarm"]["fn"]("status", session_id=sid)


def test_status_digest_surfaces_a_pending_tier3_approval(ux_env):
    """A pending Tier-3 approval is a human need too, not only a task count."""
    ctx, bus = ux_env["ctx"], ux_env["bus"]
    sid = "sess_status_approval"
    scope_id = _open(ux_env, sid, "sw-ux-approval", goal="Ship the release notes")

    conn = _conn_for(bus, sid)
    try:
        conn.execute(
            "INSERT INTO pending_external_actions "
            "(scope_id, epoch_num, actor_session, tool_name, args_json, args_sha256, tier, reason, status, created_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                scope_id,
                1,
                sid,
                "terminal",
                json.dumps({"command": "git push origin main"}),
                "a" * 64,
                3,
                "push to main",
                "pending",
                time.time(),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    digest = ctx.commands["swarm"]["fn"]("status", session_id=sid)
    assert "nothing right now" not in digest, digest
    assert "1 approval" in digest and "git push origin main" in digest, digest
    assert "approve or reject" in digest.lower(), digest
    _assert_no_plumbing(digest, "/swarm status with a Tier-3 approval")


def test_digest_reads_board_awaiting_without_a_live_board(ux_env):
    commands = ux_env["commands"]
    text = commands._render_digest(
        {
            "ok": True,
            "state": "open",
            "goal_preview": "Add a settings page with tests",
            "counts": {"done": 3, "blocked": 0},
            "steps_total": 7,
            "member_counts": {"active": 2},
            "awaiting": {
                "needs_you": True,
                "human_escalations": [{"summary": "Postgres or SQLite for the new service?"}],
                "pending_approvals": [],
            },
        }
    )
    assert "1 decision" in text and "Postgres or SQLite" in text, text
    assert "nothing right now" not in text, text
    _assert_no_plumbing(text, "digest from board awaiting")

    paused = commands._render_digest(
        {
            "ok": True,
            "state": "open",
            "suspended": True,
            "goal_preview": "Add a settings page with tests",
            "counts": {},
            "member_counts": {},
            "awaiting": {
                "needs_you": True,
                "human_escalations": [{"summary": "Postgres or SQLite for the new service?"}],
                "pending_approvals": [],
            },
        }
    )
    assert "1 decision" in paused and "then /swarm resume" in paused, paused


def test_status_still_renders_when_the_board_read_fails(ux_env, monkeypatch):
    ctx, commands = ux_env["ctx"], ux_env["commands"]
    sid = "sess_status_board_down"
    _open(ux_env, sid, "sw-ux-board-down", goal="Keep status resilient")

    def _boom() -> Any:
        raise RuntimeError("board unavailable")

    monkeypatch.setattr(commands, "_board_mod", _boom)
    out = ctx.commands["swarm"]["fn"]("status", session_id=sid)
    assert out.startswith("Swarm · "), out
    assert "Needs you" in out and "nothing right now" in out, out
    _assert_no_plumbing(out, "/swarm status without a board")


def test_legacy_swarm_status_still_takes_an_id(ux_env):
    """Backward compatibility: `/swarm-status <id>` keeps working for scripts and old habits."""
    ctx, bus = ux_env["ctx"], ux_env["bus"]
    sid = "sess_legacy_status"
    scope_id = _open(ux_env, sid, "sw-ux-legacy-status", goal="Legacy callers")

    out = ctx.commands["swarm-status"]["fn"](scope_id, session_id=sid)
    assert scope_id in out, out
    assert "Legacy callers" in out, out
    _assert_no_plumbing(out, "/swarm-status <id>")


def test_no_swarm_message_tells_the_human_what_to_do(ux_env):
    ctx = ux_env["ctx"]
    out = ctx.commands["swarm"]["fn"]("status", session_id="sess_no_swarm_at_all")
    assert "No swarm is running in this chat yet." in out, out
    assert "/swarm <goal>" in out and "/swarm add a settings page with tests" in out, out
    _assert_no_plumbing(out, "no-swarm status")
    for jargon in ("call hive_scope", "action='open'", "no active scope"):
        assert jargon not in out, out


def test_launch_reply_points_at_the_human_surface(ux_env):
    ctx = ux_env["ctx"]
    out = ctx.commands["swarm"]["fn"]("add a settings page with tests", session_id="sess_launch_ux", session_key="sess_launch_ux")
    assert "launch queued" in out.lower(), out
    assert "handed to primary" in out.lower(), out
    assert "/swarm-status" not in out, out


# ── P1-2 (cont.): the seat profile is visible, or silently absent ────────────

# docs/architecture/08-profile-ladder.md — the presets the plugin ships with.
LADDER = {
    "P3": ("Pocket", 3),
    "P5": ("Squad", 5),
    "P7": ("Team", 7),
    "P9": ("Program", 9),
    "P12": ("Studio", 12),
    "P16": ("Crew", 16),
    "P24": ("Division", 24),
    "P32": ("Enterprise", 32),
    "P48": ("Federation", 48),
    "P64": ("Corporation", 64),
    "P128": ("Portfolio", 128),
}


@pytest.fixture()
def no_profile_module(ux_env, monkeypatch: pytest.MonkeyPatch):
    """Pin the lookup to the in-repo ladder (this checkout ships no host module)."""
    monkeypatch.setattr(ux_env["commands"], "_profile_mod", lambda: None)
    return ux_env


def _digest(**extra: Any) -> dict[str, Any]:
    payload = {
        "ok": True,
        "state": "open",
        "goal_preview": "Add a settings page with tests",
        "counts": {"done": 1},
        "steps_total": 3,
        "member_counts": {"active": 2},
    }
    payload.update(extra)
    return payload


def _profile_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.startswith("Profile")]


def test_seat_ladder_covers_every_documented_preset():
    from _kit import load as _load

    commands = _load("commands")
    assert dict(commands._SEAT_LADDER) == LADDER
    seats = [seats for _, seats in LADDER.values()]
    assert seats == sorted(seats), "the ladder must stay ordered small to large"


@pytest.mark.parametrize("code", list(LADDER))
def test_every_preset_names_itself_and_its_seats(no_profile_module, code):
    name, seats = LADDER[code]
    text = no_profile_module["commands"]._render_digest(_digest(profile=code))
    lines = _profile_lines(text)
    assert lines == [f"Profile    {code} {name} · {seats} seats"], text


def test_profile_is_read_from_the_board_before_config(no_profile_module, monkeypatch: pytest.MonkeyPatch):
    env = no_profile_module
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"swarm_profile": "P3"})
    text = env["commands"]._render_digest(
        _digest(profile={"code": "P12", "name": "Studio", "seats": 12})
    )
    assert "P12 Studio · 12 seats" in text, text
    assert "P3" not in "".join(_profile_lines(text)), text


def test_profile_falls_back_to_config_when_the_board_is_silent(no_profile_module, monkeypatch: pytest.MonkeyPatch):
    env = no_profile_module
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"swarm_profile": "P9"})
    text = env["commands"]._render_digest(_digest())
    assert "Profile    P9 Program · 9 seats" in text, text


def test_profile_accepts_a_preset_name_or_seat_count(no_profile_module, monkeypatch: pytest.MonkeyPatch):
    env = no_profile_module
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"swarm_profile": "studio"})
    assert "P12 Studio · 12 seats" in env["commands"]._render_digest(_digest())

    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"swarm_profile": 128})
    assert "P128 Portfolio · 128 seats" in env["commands"]._render_digest(_digest())


def test_profile_module_is_used_when_config_is_silent(ux_env, monkeypatch: pytest.MonkeyPatch):
    """A host module owns the ladder: its active profile and wider presets are used."""
    env = ux_env
    fake = types.SimpleNamespace(
        PROFILES={**LADDER, "P96": {"display_name": "Syndicate", "seats": 96}},
        current_profile=lambda config=None: "P96",
    )
    monkeypatch.setattr(env["commands"], "_profile_mod", lambda: fake)
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {})
    text = env["commands"]._render_digest(_digest())
    assert "Profile    P96 Syndicate · 96 seats" in text, text


def test_config_beats_the_module_default_but_the_board_beats_both(ux_env, monkeypatch: pytest.MonkeyPatch):
    env = ux_env
    fake = types.SimpleNamespace(PROFILES=LADDER, current_profile=lambda config=None: "P128")
    monkeypatch.setattr(env["commands"], "_profile_mod", lambda: fake)
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"profile": "P9"})
    assert "Profile    P9 Program · 9 seats" in env["commands"]._render_digest(_digest())

    text = env["commands"]._render_digest(_digest(seat_profile="P16"))
    assert "Profile    P16 Crew · 16 seats" in text, text


def test_shipped_ladder_module_is_the_source_of_truth(no_profile_module):
    """The built-in fallback table must stay in lockstep with `_bus/profiles.py`."""
    import importlib

    from _kit import PKG, load as _load

    commands = _load("commands")
    try:
        profiles = importlib.import_module(f"{PKG}._bus.profiles")
    except Exception as exc:  # module not shipped in this tree — nothing to pin
        pytest.skip(f"host profile module absent: {exc}")
    assert tuple(commands._SEAT_LADDER) == tuple(profiles.PROFILE_NAMES)
    for code in profiles.PROFILE_NAMES:
        preset = profiles.PROFILES[code]
        assert commands._SEAT_LADDER[code] == (preset.display_name, preset.seats), code


def test_status_shows_the_profile_the_config_selects(ux_env, monkeypatch: pytest.MonkeyPatch):
    """End-to-end through the real `_bus/profiles.py` ladder and the `profile` setting."""
    env = ux_env
    commands = env["commands"]
    if commands._profile_mod() is None:  # pragma: no cover - host without the module
        pytest.skip("host profile module absent")

    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"profile": "P24"})
    digest = commands._render_digest(_digest())
    assert "Profile    P24 Division · 24 seats" in digest, digest

    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"profile": "p128"})
    assert "Profile    P128 Portfolio · 128 seats" in commands._render_digest(_digest())


def test_status_renders_without_any_profile_source(no_profile_module, monkeypatch: pytest.MonkeyPatch):
    env = no_profile_module
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {})
    text = env["commands"]._render_digest(_digest())
    assert not _profile_lines(text), text
    assert text.startswith("Swarm · "), text
    assert "Phase" in text and "Needs you" in text and "Next" in text, text


def test_unknown_profile_value_is_ignored_not_surfaced(no_profile_module, monkeypatch: pytest.MonkeyPatch):
    env = no_profile_module
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"swarm_profile": "turbo-mode"})
    text = env["commands"]._render_digest(_digest())
    assert not _profile_lines(text), text
    assert "turbo-mode" not in text, text


def test_a_custom_seat_count_still_shows_its_size(no_profile_module, monkeypatch: pytest.MonkeyPatch):
    env = no_profile_module
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"swarm_profile": 21})
    text = env["commands"]._render_digest(_digest())
    assert "Profile    custom · 21 seats" in text, text


def test_profile_lookup_failures_never_break_status(ux_env, monkeypatch: pytest.MonkeyPatch):
    env = ux_env

    def _boom() -> Any:
        raise RuntimeError("no seat module here")

    monkeypatch.setattr(env["commands"], "_profile_mod", _boom)
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"swarm_profile": "P7"})
    text = env["commands"]._render_digest(_digest())
    assert text.startswith("Swarm · "), text
    assert "Needs you" in text, text


def test_live_status_shows_the_profile_and_verbose_keeps_the_board(ux_env, monkeypatch: pytest.MonkeyPatch):
    env = ux_env
    sid = "sess_profile_status"
    scope_id = _open(env, sid, "sw-ux-profile", goal="Harden the checkout flow")
    monkeypatch.setattr(env["rs"], "get_runtime_config", lambda **_: {"swarm_profile": "P24"})

    digest = env["ctx"].commands["swarm"]["fn"]("status", session_id=sid)
    assert "Profile    P24 Division · 24 seats" in digest, digest
    assert scope_id not in digest, digest
    _assert_no_plumbing(digest, "/swarm status with a profile")

    board = env["ctx"].commands["swarm"]["fn"]("status --verbose", session_id=sid)
    assert "Profile    P24 Division · 24 seats" in board, board
    assert scope_id in board and "Phase" in board, board


# ── P0-1: the first-run path ─────────────────────────────────────────────────


def test_installer_last_screen_names_the_command(ux_env, tmp_path: Path):
    """Wave 5: contributor dev-link prints clear linked/verified paths without mutating the repo."""
    home = tmp_path / "fresh_home"
    env = {k: v for k, v in os.environ.items() if k != "HERMES_HOME"}
    env["PYTHONIOENCODING"] = "utf-8"
    dev_link = REPO_ROOT / "scripts" / "dev-link.py"
    linked = subprocess.run(
        [sys.executable, str(dev_link), "--link", "--no-enable", "--hermes-home", str(home)],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=120,
    )
    assert linked.returncode == 0, linked.stdout + linked.stderr
    assert "dev-link: linked" in linked.stdout
    verified = subprocess.run(
        [sys.executable, str(dev_link), "--verify", "--hermes-home", str(home)],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=120,
    )
    assert verified.returncode == 0, verified.stdout + verified.stderr
    subprocess.run(
        [sys.executable, str(dev_link), "--unlink", "--hermes-home", str(home)],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=120,
    )


def test_readme_try_it_block_comes_before_prerequisites():
    text = README.read_text(encoding="utf-8")
    assert "## Try it in 60 seconds" in text
    assert text.index("## Try it in 60 seconds") < text.index("## Prerequisites"), (
        "the quickstart must sit above the prerequisite wall"
    )
    block = text[text.index("## Try it in 60 seconds"): text.index("## Prerequisites")]
    assert "/swarm add a settings page with tests" in block, block
    assert "hermes plugins install" in block or "dev-link.py" in block, block
    assert "docs/QUICKSTART.md" in block, block


def test_quickstart_doc_is_a_five_minute_path():
    text = QUICKSTART.read_text(encoding="utf-8")
    for marker in ("0:00", "1:00", "2:30", "3:30", "4:00", "4:30", "5:00"):
        assert marker in text, f"missing the {marker} step"
    for command in ("/swarm add a settings page with tests", "/swarm status", "/swarm pause", "/swarm resume", "/swarm stop"):
        assert command in text, command
    assert "## Prerequisites" not in text, "the quickstart must not open with a prerequisite wall"
    # Install is the first thing you are told to do.
    first_block = text[text.index("```"): text.index("```", text.index("```") + 3)]
    assert "hermes plugins install" in first_block or "dev-link.py" in first_block, first_block


def test_readme_status_claims_point_at_the_live_ledger():
    """Status bookkeeping must not fossilize: the README is a showcase, docs are the ledger."""
    text = README.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "0/101" not in text, "the README repeats a stale answered count"
    assert "no frozen candidate SHA" not in text, "the ledger has a frozen candidate"
    assert "full v25 audit has not yet been run" not in text
    assert "`19` PASS" not in text and "17 UNVERIFIED" not in text, "quote the checklist, do not fork its totals"
    assert not re.search(r"\b\d{2,4}\s+(?:tests?\s+)?(?:passed|collected|skipped)\b", text), (
        "per-run test counts belong in docs/SUPPORT-MATRIX.md, not the README"
    )
    # It is an independent plugin: the README must not imply a dependency on another project.
    assert "antigravity" not in lowered and "hermes-bridge" not in lowered
    # Status, support, and roadmap claims point at the canonical docs instead of copying them.
    for doc in (
        "docs/ROADMAP.md",
        "docs/SUPPORT-MATRIX.md",
        "docs/QUICKSTART.md",
        "docs/ARCHITECTURE.md",
        "docs/v27/README.md",
        "docs/v28/README.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "PRIVACY.md",
        "LICENSE",
    ):
        assert doc in text, f"README must point at {doc}"
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest.get("version"), "plugin.yaml must define canonical version"
    # Single-source versioning keeps docs free of stale patch literals; CHANGELOG/plugin.yaml carry the exact version.
    assert "plugin.yaml" in text or str(manifest["version"]) in text
    assert "in development" in lowered and ("v28" in lowered or "0." in lowered or "changelog" in lowered)


def test_quickstart_campaign_commands_are_not_called_aliases():
    """`/swarm-goal|pause|resume` are campaign controls, not aliases of the five verbs."""
    text = QUICKSTART.read_text(encoding="utf-8")
    start = text.index("Those five are the whole command surface.")
    para = text[start: text.index("## 5:00", start)]
    for name in ("/swarm-goal", "/swarm-pause", "/swarm-resume"):
        assert name in para, para
    assert "campaign" in para.lower(), para
    assert "they are aliases" not in para.lower(), para

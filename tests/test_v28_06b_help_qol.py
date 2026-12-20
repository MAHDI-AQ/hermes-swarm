"""Wave 28.6B — ``/swarm help``, QoL commands and the Room interaction surface.

Hermetic: throwaway ``HERMES_HOME``, temp project folder, temp SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| `/swarm help` is a categorized Master Table (6 intents) with no legacy aliases | ``test_help_master_table_is_categorized_and_mirrors_six_intents`` |
| `/swarm help <topic>` + typo topic repair + unknown topic hint | ``test_help_topic_focus_and_typo_topic_repair`` |
| `/swarm suggest` yields exactly five tailored commands for this chat/folder | ``test_suggest_returns_exactly_five_tailored_commands`` |
| `/swarm suggest` leads with `needs_you` items when a swarm is waiting | ``test_suggest_leads_with_needs_you_when_a_swarm_is_waiting`` |
| `/swarm dry-run <goal>` is a <=2s, zero-token cast/mode/rubric/spend preview | ``test_dry_run_is_zero_token_two_second_preview`` |
| `/swarm why` explains mode/cast/last calls for a running swarm and says so when none | ``test_why_explains_running_swarm_and_no_swarm`` |
| `/swarm init` asks via ``ctx.ask_choice`` and persists room mode into ``project.yaml`` | ``test_init_interactive_asks_ctx_ask_choice_and_persists_room`` |
| `pyramid` (default) refuses direct say; `room` delivers it via `hive_post` | ``test_say_pyramid_refuses_and_room_delivers`` |
| `/swarm --room <goal>` carries the per-run override into the fused launch | ``test_room_run_flag_sets_interaction_override`` |
| subcommand typos auto-repair; real goal sentences are never rewritten | ``test_subcommand_typo_autorepair_and_goals_untouched`` |
| dashboard `/say` refuses ``direct: true`` in pyramid, accepts it in room, echoes the mode | ``test_routes_write_room_settings_and_pyramid_direct_refusal`` |
| Cockpit Explorer mirrors the catalog and the room composer is mode-gated (EN/AR) | ``test_desktop_explorer_mirrors_catalog_and_room_composer_gating`` |
| every advertised command head is routable and every topic is indexed | ``test_every_advertised_command_head_is_routable`` |
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
commands = load("commands")
cascade = load("_spaces.cascade")
plugin_api = load("dashboard.plugin_api")
routes_write = load("dashboard.routes_write")

REPO_ROOT = Path(__file__).resolve().parents[1]
DESKTOP_SRC = REPO_ROOT / "desktop-src" / "src" / "11-panel.js"
DESKTOP_BOARD = REPO_ROOT / "desktop-src" / "src" / "08-board.js"
DESKTOP_I18N = REPO_ROOT / "desktop-src" / "src" / "13-i18n.js"
DESKTOP_BUNDLE = REPO_ROOT / "desktop" / "plugin.js"

_NUMBERED_RE = re.compile(r"^\s*([1-5])\.\s+(/swarm[^\u2014]*?)\s+\u2014\s", re.MULTILINE)


class _Ctx:
    """Minimal PluginContext stand-in for the Wave 28.6B commands."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = Path(cwd) if cwd is not None else Path.cwd()
        self.calls: list[tuple[str, dict, str]] = []
        self.injected: list[tuple[str, str]] = []
        self.ask_log: list[tuple[str, list]] = []
        self.ask_answers: list[str] = []
        self.config: dict = {}

    def session_cwd(self) -> str:
        return str(self._cwd)

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def dispatch_tool(self, name: str, args: dict | None = None, *, session_id: str = "", **_kw) -> str:
        self.calls.append((name, dict(args or {}), session_id))
        if name == "hive_scope":
            return json.dumps({"ok": False, "error": "no swarm", "error_code": "no_swarm"})
        if name == "hive_post":
            return json.dumps({"ok": True, "message_id": 7, "seq": 7})
        return json.dumps({"ok": True})

    def inject_message(self, content: str, *, session_key: str = "", **_kw) -> bool:
        self.injected.append((session_key, content))
        return True

    def ask_choice(self, question: str, choices: list):
        self.ask_log.append((question, list(choices or [])))
        return self.ask_answers.pop(0) if self.ask_answers else None


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    (project / ".git").mkdir()
    for var in (
        "HERMES_SWARM_DATA_DIR",
        "HERMES_SWARM_PROJECT_STORAGE",
        "HERMES_SWARM_INTERACTION_MODE",
        "HERMES_CONVERSATION_ID",
        "HERMES_SESSION_CONVERSATION_ID",
        "SWARM_WORKSPACE_ROOT",
        "HERMES_SESSION_CWD",
        "HERMES_SWARM_DB_PATH",
        "HERMES_SWARM_DB",
        "HERMES_SWARM_BUS_DB",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    cascade.invalidate_cascade_cache()
    commands._RUN_INTERACTION_OVERRIDE.clear()
    yield {"home": home, "project": project, "tmp": tmp_path}
    commands._RUN_INTERACTION_OVERRIDE.clear()
    cascade.invalidate_cascade_cache()


def _numbered(out: str) -> list[str]:
    return [m.group(2).strip() for m in _NUMBERED_RE.finditer(out)]


# ── /swarm help ───────────────────────────────────────────────────────────────


def test_help_master_table_is_categorized_and_mirrors_six_intents(env):
    ctx = _Ctx(env["project"])
    handler = commands._make_swarm_launch_handler(ctx)
    out = handler("help")
    assert "Master Table" in out
    assert "| intent | commands |" in out
    assert [i["id"] for i in commands.HELP_INTENTS] == [
        "code_ssh_architecture",
        "devops_incidents",
        "research_synthesis",
        "decide_debate",
        "write_document_craft",
        "organize_customize",
    ]
    assert len(commands.HELP_INTENTS) == 6
    for intent in commands.HELP_INTENTS:
        assert intent["title"] in out, intent["title"]
        assert intent["recipes"], intent["id"]
    for line in ("/swarm <goal>", "/swarm status", "/swarm pause", "/swarm resume", "/swarm stop"):
        assert line in out, line
    for legacy in ("/swarm off", "/swarm suspend", "/swarm disarm", "/swarm-goal", "/swarm-pause", "/swarm-replay", "/swarm-status"):
        assert legacy not in out, legacy
    assert out.count("\n") <= 14, "the Master Table must stay a table, not a wall"
    assert "Ctrl+K" in out and "Recipe Explorer" in out
    # Table rows never leak raw pipes from a command spelling.
    for row in (ln for ln in out.splitlines() if ln.startswith("| ")):
        assert row.count("|") == 3, row
    # Host slash-command policy declaration.
    assert commands.QOL_BUSY_POLICY == "dispatch"
    assert commands.SWARM_COMMAND_BUSY_POLICY["swarm"] == "dispatch"
    assert getattr(handler, "busy_policy", "") == "dispatch"
    status_handler = commands._make_swarm_handler(ctx)
    assert getattr(status_handler, "busy_policy", "") == "dispatch"


def test_help_topic_focus_and_typo_topic_repair(env):
    ctx = _Ctx(env["project"])
    handler = commands._make_swarm_launch_handler(ctx)
    room = handler("help room")
    assert "Pyramid and Room interaction modes" in room
    assert "/swarm say" in room and "interaction_mode: room" in room
    assert "help dry-run" not in room
    dry = handler("help dry-run")
    assert "Zero-token preview" in dry and "0 tokens" in dry
    # Typo in the topic is repaired to the nearest help topic.
    assert "Checking progress" in handler("help stauts")
    assert "Zero-token preview" in handler("help dryrun")
    unknown = handler("help nonsense")
    assert "no help topic 'nonsense'" in unknown
    assert "Topics:" in unknown
    # /swarm-status help shows the same Master Table, without advertising the alias.
    status_help = commands._make_swarm_handler(ctx)("help")
    assert "Master Table" in status_help
    assert "/swarm-status" not in status_help


def test_help_intents_mirror_the_feature_catalog(env):
    catalog = commands._feature_catalog_module()
    if catalog is None:
        pytest.skip("Wave 28.6A feature catalog is not present in this tree")
    catalog_intents = [(entry["id"], entry["label"]) for entry in catalog.INTENTS]
    assert [(entry["id"], entry["title"]) for entry in commands.HELP_INTENTS] == catalog_intents
    total = commands._capability_count()
    assert total == len(catalog.ALL_FEATURES) and total > 0
    ctx = _Ctx(env["project"])
    out = commands._make_swarm_launch_handler(ctx)("help")
    assert f"{total} capabilities indexed in the catalog" in out
    # The Cockpit Explorer uses the same canonical six intent ids and labels.
    src = DESKTOP_SRC.read_text(encoding="utf-8")
    for intent_id, label in catalog_intents:
        assert f"id: '{intent_id}'" in src, intent_id
        assert label in src, label


def test_every_advertised_command_head_is_routable(env):
    known = {
        "init", "space", "pack", "help", "suggest", "dry-run", "why", "say", "status", "history",
        "stop", "pause", "resume", "undo", "harvest", "export", "import", "reply", "approve",
        "reject", "fork", "retire", "nudge", "pin", "pod", "<goal>",
        "split", "watch-pr", "save-workflow", "hygiene", "learn-voice", "crystallize",
        "eval", "onboard", "import-memory", "evolution",
    }
    for intent in commands.HELP_INTENTS:
        for cmd, desc in intent["commands"]:
            assert desc, cmd
            assert cmd.startswith("/swarm"), cmd
            head = cmd.split()[1].lower()
            assert head in known, (cmd, head)
    assert set(commands.HELP_TOPICS) == set(commands._HELP_TOPIC_ORDER)


# ── /swarm suggest ────────────────────────────────────────────────────────────


def test_suggest_returns_exactly_five_tailored_commands(env):
    project = env["project"]
    (project / "tests").mkdir()
    (project / "README.md").write_text("# project\n", encoding="utf-8")
    ctx = _Ctx(project)
    handler = commands._make_swarm_launch_handler(ctx)
    out = handler("suggest", session_id="sess-suggest-1")
    assert "hermes-swarm suggestions for project (pyramid mode)" in out
    cmds = _numbered(out)
    assert len(cmds) == 5 and len(set(cmds)) == 5, out
    assert any(c.startswith("/swarm init") for c in cmds), out
    assert any("uncommitted changes" in c for c in cmds), out
    assert any("failing tests" in c for c in cmds), out

    # Once .swarm/ exists, init is no longer suggested.
    (project / ".swarm").mkdir()
    out2 = handler("suggest", session_id="sess-suggest-1")
    cmds2 = _numbered(out2)
    assert len(cmds2) == 5
    assert not any(c.startswith("/swarm init") for c in cmds2), out2


def test_suggest_leads_with_needs_you_when_a_swarm_is_waiting(env, monkeypatch):
    monkeypatch.setattr(commands, "_open_scope_for_session", lambda sid: "sc-waiting")
    monkeypatch.setattr(
        commands,
        "_board_needs_you",
        lambda sid, scope="": {
            "pending_approvals": [
                {"approval_id": "42", "tool_name": "shell", "summary": "run the migration"}
            ]
        },
    )
    ctx = _Ctx(env["project"])
    out = commands._make_swarm_launch_handler(ctx)("suggest", session_id="sess-suggest-2")
    cmds = _numbered(out)
    assert len(cmds) == 5, out
    assert cmds[0].startswith("/swarm approve #42"), out
    assert "/swarm status --verbose" in cmds
    assert "/swarm why" in cmds


# ── /swarm dry-run ────────────────────────────────────────────────────────────


def test_dry_run_is_zero_token_two_second_preview(env):
    project = env["project"]
    (project / ".swarm").mkdir()
    (project / ".swarm" / "project.yaml").write_text(
        "interaction_mode: room\nverification_posture: strict\n", encoding="utf-8"
    )
    cascade.invalidate_cascade_cache()
    ctx = _Ctx(project)
    handler = commands._make_swarm_launch_handler(ctx)
    started = time.monotonic()
    out = handler("dry-run tune the gpu kernel benchmark on the devbox", session_id="sess-dry-1")
    elapsed = time.monotonic() - started
    assert elapsed < 2.0, elapsed
    assert "nothing started, 0 tokens spent" in out
    assert "tune the gpu kernel benchmark on the devbox" in out
    assert "@devops" in out and "(4 seats)" in out
    assert "strict" in out and "blinded judge" in out
    assert "interaction room" in out
    assert "estimate" in out and "cap off (0 = unlimited)" in out
    assert "budget 2000 ms, zero tokens" in out
    assert not ctx.calls, f"dry-run must not dispatch any tool (zero tokens): {ctx.calls}"

    # No cascade file: defaults are pyramid + standard, estimate still shown.
    ctx2 = _Ctx(env["tmp"] / "elsewhere")
    (env["tmp"] / "elsewhere").mkdir(exist_ok=True)
    out2 = commands._make_swarm_launch_handler(ctx2)("dry-run add a settings page with tests", session_id="sess-dry-2")
    assert "interaction pyramid" in out2 and "standard" in out2
    assert "@coder" in out2 and "@verifier" in out2
    assert not ctx2.calls
    usage = commands._make_swarm_launch_handler(ctx2)("dry-run")
    assert "Usage: /swarm dry-run <goal>" in usage


# ── /swarm why ────────────────────────────────────────────────────────────────


def test_why_explains_running_swarm_and_no_swarm(env):
    ctx = _Ctx(env["project"])
    handler = commands._make_swarm_launch_handler(ctx)
    none = handler("why", session_id="sess-why-none")
    assert "no swarm is running" in none
    assert "nothing to explain" in none

    sid = "sess-why-1"
    db = bus.db_path_for_owner(sid)
    conn = bus.connect(db)
    root = "sw-why-6b"
    try:
        bus.scope_open(
            conn, root_swarm_id=root, owner_session=sid, tier="B",
            vision_anchor="Ship the parser fix", scope_id=root,
        )
        bus.roster_upsert(conn, root, "coder-1", role_name="coder", role_profile="coder", parent_session=sid)
        bus.post_msg(conn, root, sid, "coder", "steer", "Focus on the failing parser test")
        conn.commit()
        out = handler("why", session_id=sid)
        assert "what this swarm is doing and why" in out
        assert "Ship the parser fix" in out
        assert "interaction pyramid" in out
        assert "rubric" in out
        assert "@coder" in out
        assert "Focus on the failing parser test" in out
        assert "last calls" in out
    finally:
        bus.close_pooled(db)


# ── /swarm init (interactive ctx.ask_choice) ──────────────────────────────────


def test_init_interactive_asks_ctx_ask_choice_and_persists_room(env):
    project = env["project"]
    (project / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
    ctx = _Ctx(project)
    ctx.ask_answers = ["room", "link"]
    out = commands._make_swarm_launch_handler(ctx)("init", session_id="sess-init-6b")
    assert "Swarm workspace initialized" in out
    assert "mode        room" in out and "saved to " in out and "project.yaml" in out
    assert "linked into " in out and "INSTRUCTIONS.md" in out
    assert len(ctx.ask_log) == 2
    assert "Interaction mode" in ctx.ask_log[0][0]
    assert any(isinstance(c, dict) and c.get("value") == "room" for c in ctx.ask_log[0][1])
    assert "Link existing instruction files" in ctx.ask_log[1][0]
    ext_dir = cascade.resolve_swarm_dir(project)
    swarm_dir = (project / ".swarm") if (project / ".swarm" / "project.yaml").is_file() else ext_dir
    assert "interaction_mode: room" in (swarm_dir / "project.yaml").read_text(encoding="utf-8")
    snap = cascade.resolve_cascade(project_root=project)
    assert snap["config"]["interaction_mode"] == "room"
    assert (swarm_dir / "wiki" / "INSTRUCTIONS.md").is_file()

    # --non-interactive skips the questions entirely.
    ctx2 = _Ctx(project)
    ctx2.ask_answers = ["room", "link"]
    out2 = commands._make_swarm_launch_handler(ctx2)("init --non-interactive", session_id="sess-init-6b2")
    assert "Swarm workspace initialized" in out2
    assert not ctx2.ask_log, "non-interactive init must not prompt"


# ── Room vs Pyramid ───────────────────────────────────────────────────────────


def test_say_pyramid_refuses_and_room_delivers(env):
    project = env["project"]
    ctx = _Ctx(project)
    handler = commands._make_swarm_launch_handler(ctx)
    blocked = handler("say @coordinator keep the API stable", session_id="sess-say-1")
    assert "off in pyramid mode" in blocked
    assert "interaction_mode: room" in blocked
    assert not ctx.calls, "pyramid mode must not post into the room"

    (project / ".swarm").mkdir()
    (project / ".swarm" / "project.yaml").write_text("interaction_mode: room\n", encoding="utf-8")
    cascade.invalidate_cascade_cache()
    said = handler("say @coordinator keep the API stable", session_id="sess-say-1")
    assert "said to @coordinator in the room" in said
    name, args, sid = ctx.calls[-1]
    assert name == "hive_post"
    assert args == {"to": "@coordinator", "message": "keep the API stable", "kind": "steer"}
    assert sid == "sess-say-1"

    # A goal that merely starts with "say " is still a goal, not a room post.
    assert commands._qol_dispatch(ctx, "sess-say-1", "say hello to the new users") is None


def test_say_honours_persisted_run_loop_spec(env):
    """A per-run --room open persists interaction_mode on scope.loop_spec; /swarm say obeys it."""
    sid = "sess-say-loop-6b"
    db = bus.db_path_for_owner(sid)
    conn = bus.connect(db)
    root = "sw-say-loop-6b"
    try:
        bus.scope_open(
            conn, root_swarm_id=root, owner_session=sid, tier="B",
            vision_anchor="Room run", scope_id=root, loop_spec={"interaction_mode": "room"},
        )
        conn.commit()
        ctx = _Ctx(env["project"])
        out = commands._make_swarm_launch_handler(ctx)("say @coder ship it", session_id=sid)
        assert "said to @coder in the room" in out, out
        assert ctx.calls and ctx.calls[-1][0] == "hive_post"
    finally:
        bus.close_pooled(db)


def test_room_run_flag_sets_interaction_override(env):
    ctx = _Ctx(env["project"])
    handler = commands._make_swarm_launch_handler(ctx)
    out = handler("--room audit the docs folder", session_key="key-room-6b", session_id="sess-room-6b")
    assert "queued" in out.lower() or "refused" in out.lower(), out
    assert commands._RUN_INTERACTION_OVERRIDE.get("sess-room-6b") == "room"
    # Wave 29.3: the --room preference is pinned into the Primary dispatch (workspace facts),
    # not turned into a Python-side hive_scope launch before Primary reasons.
    assert [c for c in ctx.calls if c[0] == "hive_scope"] == []
    assert ctx.injected and '"interaction_mode": "room"' in ctx.injected[-1][1]
    # The flag alone explains itself instead of launching.
    bare = handler("--pyramid", session_id="sess-room-6b")
    assert "interaction mode pyramid" in bare


# ── typo auto-repair ──────────────────────────────────────────────────────────


def test_subcommand_typo_autorepair_and_goals_untouched(env):
    assert commands._repair_command_head("stauts")[2] == "status"
    assert commands._repair_command_head("hlep")[2] == "help"
    assert commands._repair_command_head("histroy")[2] == "history"
    assert commands._repair_command_head("dryrun") is None  # already a known spelling of dry-run
    assert commands._repair_command_head("dryrunx")[2] == "dry-run"
    assert commands._repair_command_head("fix the failing tests") is None
    assert commands._repair_command_head("status page for my app") is None

    ctx = _Ctx(env["project"])
    handler = commands._make_swarm_launch_handler(ctx)
    fixed = handler("stauts", session_id="sess-typo-1")
    assert "auto-corrected `stauts` to `status`" in fixed
    h = handler("hlep")
    assert "auto-corrected `hlep` to `help`" in h and "Master Table" in h
    huge = handler("fix the failing tests", session_key="key-typo", session_id="sess-typo-goal")
    assert "auto-corrected" not in huge
    assert "queued" in huge.lower() or "refused" in huge.lower(), huge


# ── dashboard write route: pyramid refuses direct, room accepts ───────────────


def test_routes_write_room_settings_and_pyramid_direct_refusal(env, monkeypatch):
    monkeypatch.delenv("HERMES_SWARM_INTERACTION_MODE", raising=False)
    base = routes_write.room_settings({})
    assert base["ok"] is True and base["interaction_mode"] == "pyramid"
    assert base["room_composer"] is False and base["direct_say"] is False
    assert "Primary" in base["hint"]
    monkeypatch.setenv("HERMES_SWARM_INTERACTION_MODE", "room")
    room = routes_write.room_settings({})
    assert room["interaction_mode"] == "room" and room["room_composer"] is True
    assert "Room mode" in room["hint"]

    db = bus.db_path()
    conn = bus.connect(db)
    root = "sw_room_6b"
    try:
        bus.scope_open(
            conn, root_swarm_id=root, owner_session="owner_6b", tier="B",
            vision_anchor="Room mode test", scope_id=root,
        )
        bus.roster_upsert(conn, root, "owner_6b", role_name="coordinator", role_profile="coordinator", parent_session="owner_6b")
        bus.roster_upsert(conn, root, "coder_6b", role_name="coder", role_profile="coder", parent_session="owner_6b")
        conn.commit()

        def _host(session_id: str):
            return SimpleNamespace(state=SimpleNamespace(session_id=session_id), headers={})

        monkeypatch.setenv("HERMES_SWARM_INTERACTION_MODE", "pyramid")
        denied = plugin_api.say(
            {"viewer": "owner_6b", "swarm": root, "to": "coder_6b", "body": "direct hi", "direct": True},
            request=_host("owner_6b"),
        )
        assert denied["ok"] is False and denied["error_code"] == "forbidden"
        assert "pyramid" in denied["error"]

        normal = plugin_api.say(
            {"viewer": "owner_6b", "swarm": root, "to": "coder_6b", "body": "via Primary"},
            request=_host("owner_6b"),
        )
        assert normal["ok"] is True
        assert normal["interaction_mode"] == "pyramid" and normal["room_composer"] is False

        monkeypatch.setenv("HERMES_SWARM_INTERACTION_MODE", "room")
        direct = plugin_api.say(
            {"viewer": "owner_6b", "swarm": root, "to": "coder_6b", "body": "direct hi", "direct": True},
            request=_host("owner_6b"),
        )
        assert direct["ok"] is True
        assert direct["interaction_mode"] == "room" and direct["room_composer"] is True
    finally:
        bus.close_pooled(db)


# ── Cockpit surfaces: Explorer catalog mirror + Room composer gating ──────────


def test_desktop_explorer_mirrors_catalog_and_room_composer_gating(env):
    src = DESKTOP_SRC.read_text(encoding="utf-8")
    board = DESKTOP_BOARD.read_text(encoding="utf-8")
    for intent in commands.HELP_INTENTS:
        assert f"id: '{intent['id']}'" in src, intent["id"]
        assert intent["title"] in src, intent["title"]
        for label, recipe in intent["recipes"]:
            assert recipe in src, recipe
            assert label in src, label
    # Recipes are tagged with their intent so the palette can group them.
    assert "COCKPIT_RECIPES" in src and "CAPABILITY_INTENTS" in src
    # Capability & Recipe Explorer modal + Ctrl+K / ? Recipe Palette.
    assert "Capability & Recipe Explorer" in src
    assert "data-hsw-explorer" in src
    assert "data-hsw-recipe-palette" in src
    assert "event.key === '?'" in src

    # Room-based composer lives in the Board and is gated on interaction_mode=room.
    assert "resolveInteractionMode" in src and "resolveInteractionMode" in board
    assert "interaction_mode" in board
    assert "d.active_scope && d.active_scope.loop_spec" in board
    assert "resolvedMode === 'room'" in board
    assert "data-hsw-room-composer" in board
    assert "hsw-room-composer" in board
    # EN + AR labels live in the i18n bundle (13-i18n.js) after Wave 4 cleanup.
    i18n_src = DESKTOP_I18N.read_text(encoding="utf-8")
    assert "Room mode" in i18n_src and "وضع الغرفة" in i18n_src
    assert "Send to room" in i18n_src and "أرسل إلى الغرفة" in i18n_src
    assert "Command palette" in i18n_src and "لوحة الأوامر" in i18n_src

    # The shipped bundle carries the rebuilt module.
    if DESKTOP_BUNDLE.is_file():
        bundle = DESKTOP_BUNDLE.read_text(encoding="utf-8")
        assert "data-hsw-room-composer" in bundle
        assert "data-hsw-explorer" in bundle
        assert "data-hsw-recipe-palette" in bundle

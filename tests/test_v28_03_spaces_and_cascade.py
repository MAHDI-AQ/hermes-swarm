"""Wave 28.3 — ``.swarm`` architecture, 3-layer cascade & folderless Topic Spaces.

Hermetic tests: throwaway ``HERMES_HOME``, temp SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| two concurrent folderless chats get isolated Topic Spaces + persisted bindings | ``test_two_concurrent_folderless_chats_get_isolated_topic_spaces`` |
| homeless/default cwd classification | ``test_classify_cwd_marks_homeless_defaults`` |
| Named Space save/attach/detach + ``/swarm space`` command surface | ``test_named_space_save_attach_detach_and_commands`` |
| 3-layer YAML/Markdown cascade hot-reloads on edit without restart | ``test_cascade_hot_reloads_yaml_and_markdown_without_restart`` |
| ``hidden_in_bus`` leaves zero files in project_root | ``test_hidden_in_bus_leaves_zero_files_in_project_root`` |
| ``on_session_delete`` purges unpinned Topic Spaces immediately | ``test_on_session_delete_purges_unpinned_topic_spaces`` |
| pack export excludes personal files + round-trip import | ``test_pack_round_trip_and_excludes_personal_data`` |
| ``/swarm init`` detects instruction files and creates the standard tree | ``test_init_detects_instruction_files_and_writes_standard_tree`` |
| hive_scope open in the default directory binds an isolated Topic Space | ``test_hive_scope_open_in_default_dir_uses_topic_space`` |
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
resolver = load("_spaces.resolver")
cascade = load("_spaces.cascade")
watcher = load("_spaces.watcher")
packs = load("_spaces.packs")
runtime_state = load("runtime_state")
commands = load("commands")
tools = load("tools")


class _Ctx:
    """Minimal PluginContext stand-in."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = str(cwd or "")
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.config: dict[str, object] = {}
        self.plugins: set[str] = set()
        self._seq = 0

    def has_plugin(self, plugin_id: str) -> bool:
        return plugin_id in self.plugins

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        return None

    def on_unload(self, fn):
        return None

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        return json.dumps({"ok": True, "subagent_id": f"sa-v283-{self._seq}"})


@pytest.fixture()
def home_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    default_dir = home / "workspace"
    default_dir.mkdir(parents=True, exist_ok=True)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    for var in (
        "HERMES_SWARM_DATA_DIR",
        "HERMES_SWARM_PROJECT_STORAGE",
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
    monkeypatch.setattr(commands, "_agent_cwd", lambda: default_dir)
    yield {"home": home, "default": default_dir, "project": project, "tmp": tmp_path}
    cascade.invalidate_cascade_cache()
    with contextlib.suppress(Exception):
        bus.close_lineage_writer()


def _tree_files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file())


def test_classify_cwd_marks_homeless_defaults(home_env):
    home = home_env["home"]
    project = home_env["project"]
    assert resolver.classify_cwd("") == "homeless_default"
    assert resolver.classify_cwd(None) == "homeless_default"
    assert resolver.classify_cwd(str(home)) == "homeless_default"
    assert resolver.classify_cwd(str(home / "workspace")) == "homeless_default"
    assert resolver.classify_cwd(str(Path.home())) == "homeless_default"
    assert resolver.classify_cwd(tempfile.gettempdir()) == "homeless_default"
    assert resolver.classify_cwd("/") == "homeless_default"
    assert resolver.classify_cwd(str(project)) == "project"


def test_two_concurrent_folderless_chats_get_isolated_topic_spaces(home_env):
    default_dir = home_env["default"]
    home = home_env["home"]

    def _open(conv: str, session: str, topic: str) -> dict:
        return resolver.resolve_space(
            cwd=str(default_dir), conversation_id=conv, session_id=session, topic=topic
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(_open, "conv-alpha-283", "sess-alpha-283", "Alpha research brief")
        fb = pool.submit(_open, "conv-beta-283", "sess-beta-283", "Beta launch plan")
        a, b = fa.result(), fb.result()

    assert a["ok"] and b["ok"]
    assert a["kind"] == b["kind"] == "topic"
    assert a["space_path"] != b["space_path"], "folderless chats must never share a Topic Space"
    spaces_root = home / "swarm-spaces"
    for rec in (a, b):
        path = Path(rec["space_path"])
        assert path.parent.resolve() == spaces_root.resolve()
        assert (path.name.count("-") >= 2)
        assert (path / "deliverables").is_dir()
        assert (path / "sources").is_dir()
        # v0.31 Pillar 1C: .swarm/* subdirs are created lazily on write, not eagerly stamped.
        assert not (path / ".swarm").exists()
    # Bindings persist in session_lineage.db, one per conversation.
    ba = bus.space_binding_get("conv-alpha-283")
    bb = bus.space_binding_get("conv-beta-283")
    assert ba and ba["space_path"] == a["space_path"] and ba["kind"] == "topic"
    assert bb and bb["space_path"] == b["space_path"] and bb["kind"] == "topic"
    assert ba["space_path"] != bb["space_path"]
    # A second resolve for the same conversation returns the same space (no duplicate).
    again = resolver.resolve_space(
        cwd=str(default_dir), conversation_id="conv-alpha-283", session_id="sess-alpha-283", topic="x"
    )
    assert again["space_path"] == a["space_path"]
    assert again["created"] is False


def test_named_space_save_attach_detach_and_commands(home_env):
    default_dir = home_env["default"]
    home = home_env["home"]
    # Create an ephemeral Topic Space in chat 1, then promote it to a Named Space.
    conv1 = "conv-save-283"
    rec1 = resolver.resolve_space(cwd=str(default_dir), conversation_id=conv1, topic="Client roadmap")
    topic_path = Path(rec1["space_path"])
    saved = resolver.save_space(conv1, "client-roadmap", topic="Client roadmap")
    assert saved["ok"], saved
    named_path = home / "swarm-spaces" / "client-roadmap"
    assert Path(saved["space_path"]) == named_path
    assert named_path.is_dir()
    assert not topic_path.exists(), "promoted Topic Space folder must move into the Named Space"
    binding = bus.space_binding_get(conv1)
    assert binding and binding["kind"] == "named" and binding["pinned"] is True
    assert binding["space_name"] == "client-roadmap"

    # Chat 2 is isolated, then attaches to the Named Space; detach returns it to folderless default.
    conv2 = "conv-attach-283"
    rec2 = resolver.resolve_space(cwd=str(default_dir), conversation_id=conv2, topic="Other work")
    assert rec2["space_path"] != str(named_path)
    attached = resolver.attach_space(conv2, "client-roadmap")
    assert attached["ok"] and attached["space_path"] == str(named_path)
    assert bus.space_binding_get(conv2)["kind"] == "named"
    assert not Path(rec2["space_path"]).exists(), "previous ephemeral topic cleaned on attach"
    det = resolver.detach_space(conv2)
    assert det["ok"] and det["detached"] is True
    assert bus.space_binding_get(conv2) is None

    # /swarm space command surface.
    out_save = commands._space_text(None, "sess-cmd-283", "save cmdspace")
    assert "Named Space saved" in out_save, out_save
    assert (home / "swarm-spaces" / "cmdspace").is_dir()
    out_list = commands._space_text(None, "sess-cmd-283", "list")
    assert "Topic Spaces & Named Spaces" in out_list and "cmdspace" in out_list, out_list
    out_attach = commands._space_text(None, "sess-other-283", "attach cmdspace")
    assert "Attached to Named Space" in out_attach, out_attach
    out_detach = commands._space_text(None, "sess-other-283", "detach")
    assert "Detached from space" in out_detach, out_detach


def test_cascade_hot_reloads_yaml_and_markdown_without_restart(home_env):
    home = home_env["home"]
    project = home_env["project"]
    global_dir = home / "swarm"
    global_dir.mkdir(parents=True, exist_ok=True)
    (global_dir / "config.yaml").write_text(
        "interaction_mode: pyramid\nverification_posture: paranoid\nroutes:\n  default: global-route\n",
        encoding="utf-8",
    )
    (global_dir / "taste.md").write_text("# global taste\nno filler\n", encoding="utf-8")
    (global_dir / "roles").mkdir(exist_ok=True)
    (global_dir / "roles" / "critic.md").write_text("global critic\n", encoding="utf-8")

    swarm_dir = cascade.ensure_swarm_tree(project_root=project)
    assert (swarm_dir / "project.yaml").is_file()
    assert (swarm_dir / "local.yaml").is_file()
    assert (swarm_dir / "PINNED.md").is_file()
    assert "local.yaml" in (swarm_dir / ".gitignore").read_text(encoding="utf-8")
    assert "outbox/" in (swarm_dir / ".gitignore").read_text(encoding="utf-8")
    for sub in ("brain", "roles", "workflows", "rubrics", "templates", "wiki", "tools", "outbox"):
        assert (swarm_dir / sub).is_dir()
    (swarm_dir / "project.yaml").write_text(
        "interaction_mode: room\nroutes:\n  default: project-route\n  coder: project-coder\n",
        encoding="utf-8",
    )
    (swarm_dir / "local.yaml").write_text(
        "routes:\n  default: local-route\n",
        encoding="utf-8",
    )
    (swarm_dir / "PINNED.md").write_text("# PINNED\nRule one: never ship without tests.\n", encoding="utf-8")
    (swarm_dir / "roles").mkdir(exist_ok=True)
    (swarm_dir / "roles" / "critic.md").write_text("project critic\n", encoding="utf-8")

    first = cascade.resolve_cascade(project_root=project)
    cfg = first["config"]
    assert cfg["verification_posture"] == "paranoid"  # inherited from global
    assert cfg["interaction_mode"] == "room"  # project beats global
    assert cfg["routes"]["default"] == "local-route"  # local beats project
    assert cfg["routes"]["coder"] == "project-coder"  # nested deep-merge kept
    assert first["taste_md"].startswith("# global taste")
    assert "Rule one" in first["pinned_md"]
    assert first["roles"]["critic"].strip() == "project critic"
    assert first["layers"]["global"]["verification_posture"] == "paranoid"

    # Per-run override is layer 3 and does not poison the cache.
    run = cascade.resolve_cascade(project_root=project, run_override={"interaction_mode": "flat", "taste_md": "run taste"})
    assert run["config"]["interaction_mode"] == "flat"
    assert run["config"]["routes"]["default"] == "local-route"
    assert run["taste_md"] == "run taste"

    # Edit project.yaml + PINNED.md on disk (size and mtime change) -> hot reload, no restart.
    (swarm_dir / "project.yaml").write_text(
        "interaction_mode: pyramid\nverification_posture: standard\nroutes:\n  default: project-route\n"
        "  coder: project-coder-v2\n",
        encoding="utf-8",
    )
    (swarm_dir / "PINNED.md").write_text(
        "# PINNED\nRule one: never ship without tests.\nRule two: keep secrets out of git.\n",
        encoding="utf-8",
    )
    os.utime(swarm_dir / "PINNED.md", None)
    second = cascade.resolve_cascade(project_root=project)
    assert second["config"]["interaction_mode"] == "pyramid"
    assert second["config"]["routes"]["coder"] == "project-coder-v2"
    assert "Rule two" in second["pinned_md"]
    assert second["config"]["routes"]["default"] == "local-route"
    assert watcher.SIGNATURE_CACHE.reloads >= 2
    assert cascade.cascade_cache_info()["entries"] >= 1
    cascade.invalidate_cascade_cache()


def test_hidden_in_bus_leaves_zero_files_in_project_root(home_env, monkeypatch):
    home = home_env["home"]
    project = home_env["project"]
    (project / "README.md").write_text("# client repo\n", encoding="utf-8")
    (project / "src").mkdir(exist_ok=True)
    (project / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    before = _tree_files(project)

    (home / "swarm").mkdir(parents=True, exist_ok=True)
    (home / "swarm" / "config.yaml").write_text("project_storage: hidden_in_bus\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_SWARM_PROJECT_STORAGE", "hidden_in_bus")

    res = resolver.resolve_space(cwd=str(project), session_id="sess-ghost-283")
    assert res["kind"] == "project" and res["hidden"] is True
    assert res["swarm_dir"].replace("\\", "/").endswith(
        f"plugin-data/hermes-swarm/project-dna/{cascade.project_dna_key(project)}"
    )
    init = resolver.init_space(cwd=str(project), session_id="sess-ghost-283")
    assert init["ok"] and init["hidden"] is True
    dna = Path(res["swarm_dir"])
    assert (dna / "project.yaml").is_file()
    assert (dna / "PINNED.md").is_file()
    for sub in cascade.SWARM_SUBDIRS:
        assert (dna / sub).is_dir()
    # Zero new files inside the client project root.
    assert _tree_files(project) == before
    assert not (project / ".swarm").exists()

    # Cascade reads the Ghost Mode tree and the project root stays untouched.
    (dna / "project.yaml").write_text("interaction_mode: room\n", encoding="utf-8")
    hot = cascade.resolve_cascade(project_root=project)
    assert hot["hidden"] is True
    assert hot["config"]["interaction_mode"] == "room"
    assert _tree_files(project) == before

    # /swarm init command path is equally zero-footprint.
    monkeypatch.setattr(commands, "_agent_cwd", lambda: project)
    out = commands._init_text(None, "sess-ghost-cmd", "")
    assert "Swarm workspace initialized" in out and "hidden_in_bus" in out, out
    assert _tree_files(project) == before


def test_on_session_delete_purges_unpinned_topic_spaces(home_env):
    load("_hooks.lifecycle")  # installs the session-delete purge wrapper
    default_dir = home_env["default"]
    home = home_env["home"]
    conv_ephemeral = "conv-delete-283"
    conv_named = "conv-keep-283"

    ephem = resolver.resolve_space(cwd=str(default_dir), conversation_id=conv_ephemeral, topic="Throwaway")
    ephem_path = Path(ephem["space_path"])
    assert ephem_path.is_dir()

    named_rec = resolver.resolve_space(cwd=str(default_dir), conversation_id=conv_named, topic="Permanent")
    saved = resolver.save_space(conv_named, "survivor-283")
    assert saved["ok"]
    named_path = home / "swarm-spaces" / "survivor-283"
    assert named_path.is_dir()

    runtime_state._on_session_delete(session_id="sess-delete-283", conversation_id=conv_ephemeral)
    assert not ephem_path.exists(), "unpinned ephemeral Topic Space must be purged immediately"
    assert bus.space_binding_get(conv_ephemeral) is None

    runtime_state._on_session_delete(session_id="sess-keep-283", conversation_id=conv_named)
    assert named_path.is_dir(), "pinned Named Space must survive session deletion"
    assert bus.space_binding_get(conv_named)["kind"] == "named"


def test_pack_round_trip_and_excludes_personal_data(home_env):
    home = home_env["home"]
    src = home_env["tmp"] / "src-project"
    dst = home_env["tmp"] / "dst-project"
    src.mkdir()
    dst.mkdir()
    src_swarm = cascade.ensure_swarm_tree(project_root=src)
    (src_swarm / "project.yaml").write_text(
        "interaction_mode: room\nverification_posture: strict\n", encoding="utf-8"
    )
    (src_swarm / "PINNED.md").write_text("# PINNED\nNo personal data.\n", encoding="utf-8")
    (src_swarm / "roles" / "coder.md").write_text("coder role\n", encoding="utf-8")
    (src_swarm / "workflows" / "custom.yaml").write_text("name: custom\nsteps: []\n", encoding="utf-8")
    (src_swarm / "rubrics" / "quality.md").write_text("quality rubric\n", encoding="utf-8")
    (src_swarm / "templates" / "report.md").write_text("report template\n", encoding="utf-8")
    (src_swarm / "wiki" / "MAP.md").write_text("# map\n", encoding="utf-8")
    # Personal / non-portable file that must never leave the machine.
    (src_swarm / "local.yaml").write_text("routes:\n  default: secret-personal-route\n", encoding="utf-8")
    (src_swarm / "outbox" / "card.json").write_text('{"action": "send email"}\n', encoding="utf-8")
    (src_swarm / "tools" / "local_script.py").write_text("print('local')\n", encoding="utf-8")
    (src_swarm / "roles" / "secrets.md").write_text("api_key: sk-test\n", encoding="utf-8")

    pack_file = home_env["tmp"] / "client.swarm.yaml"
    exported = packs.export_pack(pack_file, project_root=src, name="client")
    assert exported["ok"], exported
    assert pack_file.is_file()
    raw = pack_file.read_text(encoding="utf-8")
    assert "secret-personal-route" not in raw
    assert "send email" not in raw
    assert "local_script" not in raw
    assert "sk-test" not in raw
    assert "local.yaml" not in exported["files"]
    assert "outbox/card.json" not in exported["files"]
    assert "tools/local_script.py" not in exported["files"]
    assert "roles/coder.md" in exported["files"]
    assert "roles/secrets.md" not in exported["files"]
    assert "workflows/custom.yaml" in exported["files"]

    imported = packs.import_pack(pack_file, project_root=dst, trust_origin="verified_local_tool")
    assert imported["ok"], imported
    dst_swarm = Path(imported["swarm_dir"])
    assert (dst_swarm / "project.yaml").read_text(encoding="utf-8") == (src_swarm / "project.yaml").read_text(encoding="utf-8")
    assert (dst_swarm / "PINNED.md").read_text(encoding="utf-8") == (src_swarm / "PINNED.md").read_text(encoding="utf-8")
    assert (dst_swarm / "roles" / "coder.md").read_text(encoding="utf-8") == "coder role\n"
    assert (dst_swarm / "workflows" / "custom.yaml").is_file()
    assert (dst_swarm / "rubrics" / "quality.md").is_file()
    assert (dst_swarm / "templates" / "report.md").is_file()
    assert (dst_swarm / "wiki" / "MAP.md").is_file()
    # No personal data imported over the destination's local defaults.
    assert "secret-personal-route" not in (dst_swarm / "local.yaml").read_text(encoding="utf-8")
    assert not (dst_swarm / "roles" / "secrets.md").exists()
    assert not (dst_swarm / "tools" / "local_script.py").exists()

    # Path-traversal entries in a pack are rejected.
    bad = {
        "kind": "swarmpack",
        "schema_version": 1,
        "name": "evil",
        "files": {"../escape.txt": "nope", "local.yaml": "x", "roles/ok.md": "ok"},
    }
    bad_file = home_env["tmp"] / "evil.swarm.yaml"
    bad_file.write_text(cascade.yaml_dump_text(bad), encoding="utf-8")
    dst2 = home_env["tmp"] / "dst2"
    dst2.mkdir()
    res_bad = packs.import_pack(bad_file, project_root=dst2, trust_origin="verified_local_tool")
    assert res_bad["ok"]
    assert not (dst2 / "escape.txt").exists()
    assert "roles/ok.md" in res_bad["files"]
    assert "local.yaml" not in res_bad["files"]

    # Command surface export/import (folderless chat space — lazy .swarm/ initialized via /swarm init before export).
    commands._init_text(None, "sess-pack-283", "")
    out = commands._pack_text(None, "sess-pack-283", f"export {home_env['tmp'] / 'cmd.swarm.yaml'}")
    assert "Swarm pack exported" in out, out
    out2 = commands._pack_text(None, "sess-pack-283", f"import {home_env['tmp'] / 'cmd.swarm.yaml'}")
    assert "Swarm pack imported" in out2, out2


def test_init_detects_instruction_files_and_writes_standard_tree(home_env, monkeypatch):
    project = home_env["project"]
    monkeypatch.setattr(commands, "_agent_cwd", lambda: project)
    (project / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
    (project / ".cursorrules").write_text("rules\n", encoding="utf-8")
    (project / "CLAUDE.md").write_text("# claude\n", encoding="utf-8")
    (project / ".claude").mkdir()
    out = commands._init_text(None, "sess-init-283", "")
    assert "Swarm workspace initialized" in out, out
    for name in ("AGENTS.md", "CLAUDE.md", ".claude", ".cursorrules"):
        assert name in out, out
    assert "optional: /swarm init --link" in out
    # EL-13: clean repos default to external plugin-data state unless in-repo state is configured.
    assert "project.yaml" in out and "local.yaml" in out and "PINNED.md" in out
    ext_swarm_dir = cascade.resolve_swarm_dir(project, home=home_env["home"])
    if (project / ".swarm").is_dir():
        swarm_dir = project / ".swarm"
    else:
        swarm_dir = ext_swarm_dir
    assert swarm_dir.is_dir(), f"neither {project / '.swarm'} nor {ext_swarm_dir} exists"
    assert (swarm_dir / "project.yaml").is_file()
    assert (swarm_dir / "local.yaml").is_file()
    assert (swarm_dir / "PINNED.md").is_file()
    # Optional linking writes the wiki link file.
    out_linked = commands._init_text(None, "sess-init-283", "--link")
    assert "linked into " in out_linked and "INSTRUCTIONS.md" in out_linked, out_linked
    linked = swarm_dir / "wiki" / "INSTRUCTIONS.md"
    assert linked.is_file()
    text = linked.read_text(encoding="utf-8")
    assert "AGENTS.md" in text and ".cursorrules" in text
    # Global library mirrored in HERMES_HOME/swarm.
    gdir = home_env["home"] / "swarm"
    assert (gdir / "config.yaml").is_file()
    assert (gdir / "taste.md").is_file()
    for sub in ("roles", "workflows", "rubrics", "templates", "packs"):
        assert (gdir / sub).is_dir()


def test_hive_scope_open_in_default_dir_uses_topic_space(home_env, monkeypatch):
    init = load("__init__")
    loop_driver = load("loop_driver")
    watchdog = load("watchdog")
    rs = runtime_state
    home = home_env["home"]
    default_dir = home_env["default"]
    db = bus.db_path()
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(db))
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    ctx = _Ctx(cwd=default_dir)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    for sess in ("sess-scope-a", "sess-scope-b"):
        init.mark_swarm_opt_in(sess)
    conn = bus.connect(db)
    try:
        for sess in ("sess-scope-a", "sess-scope-b"):
            out = tools.hive_scope(
                {"action": "open", "goal": f"folderless task {sess}"},
                session_id=sess,
            )
            data = json.loads(out) if isinstance(out, str) else out
            assert data.get("ok"), data
            scope_id = str(data.get("scope_id") or "")
            assert scope_id
            ba = bus.space_binding_get(sess)
            assert ba and ba["kind"] == "topic", ba
            row = bus.scope_get(conn, scope_id)
            spec = json.loads(row.get("loop_spec_json") or "{}")
            assert Path(str(spec.get("project_root") or "")).resolve() == Path(ba["space_path"]).resolve()
            assert spec.get("space_kind") == "topic"
        ba = bus.space_binding_get("sess-scope-a")
        bb = bus.space_binding_get("sess-scope-b")
        assert ba["space_path"] != bb["space_path"]
    finally:
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        with contextlib.suppress(Exception):
            watchdog.stop(timeout_s=1.0)
        with contextlib.suppress(Exception):
            loop_driver.shutdown_runtime()
        with contextlib.suppress(Exception):
            bus.close_pooled(db)

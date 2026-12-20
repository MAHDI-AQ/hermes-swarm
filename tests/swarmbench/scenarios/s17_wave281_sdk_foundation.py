"""Row 17 — Wave 28.1 official SDK foundation.

The row proves the plugin reaches the host only through the documented plugin SDK and
public seams:

* **SDK-04 / SDK-05** — ``open_persistence_reader`` is preferred when a host ships it and
  its repositories answer session/model/transcript reads; a host without it (or a store
  it cannot assemble) degrades to the bounded read-only legacy handle, which never writes.
* **SDK-03 / 28.1B** — no process-wide ``subprocess.Popen.__init__`` monkeypatch: the lane
  env is declared once through ``ctx.register_session_env`` with the seven non-reserved
  names, and the resolver answers from its per-session/conversation maps.
* **SDK-02** — ``hermes_yaml`` is preferred over PyYAML and ``config.yaml`` overrides
  parse through the seam, with no raw ``import yaml`` in the reader.
* **28.1B cwd** — ``resolve_agent_cwd`` prefers the session folder over the gateway
  daemon's own cwd, even when a host resolver would return the daemon dir.
* **28.1B rooms** — ``conversation_id`` keeps a rotated session in its conversation room
  and ``on_session_delete`` / ``on_session_finalize`` drop the lane env and room binding
  immediately.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

from _kit import load

from ..harness import git, init, loop_driver, tools, write_text
from .base import Case, Scenario, as_json

sdk_compat = load("_host.sdk_compat")
runtime_state = load("runtime_state")
hooks_config = load("_hooks.config")
proc_tree = load("_runner.proc_tree")
common = load("_tools.common")

NUMBER = 17
TITLE = "Official SDK seams: open_persistence_reader fallback, register_session_env, hermes_yaml, resolve_agent_cwd, conversation_id and instant session delete"
ROW = (
    "Wave 28.1 official SDK foundation: open_persistence_reader + ctx.register_session_env + "
    "hermes_yaml + resolve_agent_cwd + conversation_id compaction survival + on_session_delete "
    "instant tombstone + zero Popen.__init__ monkeypatching"
)
KIND = "git"
PROFILE = "P5"

CONTRACT = "def version():\n    return 1\n"
EDITED = "def version():\n    return 2\n"
BASE_TEST = "def test_version():\n    assert True\n"

SENTINEL = object()
YAML_KEYS = (
    "persistence_assembly",
    "persistence.conversation.messages",
    "hermes_yaml",
)


class _Record(SimpleNamespace):
    """A ``SessionRecord``-shaped row with the fields the SDK reader reads."""

    def __init__(self, session_id: str) -> None:
        super().__init__(
            id=session_id,
            model="sdk-model",
            tool_call_count=3,
            estimated_cost_usd=0.5,
            input_tokens=11,
            cache_read_tokens=4,
            cache_write_tokens=2,
            output_tokens=5,
            reasoning_tokens=1,
            api_call_count=2,
            message_count=3,
        )


def _transcript_row(row_id: int, role: str, content: str, stamp: float) -> SimpleNamespace:
    return SimpleNamespace(
        id=row_id,
        role=role,
        content=content,
        timestamp=stamp,
        tool_call_id="",
        tool_calls=None,
        tool_name="",
        finish_reason="",
        reasoning="",
        reasoning_content="",
        display_kind="",
        display_metadata=None,
    )


def _fake_sdk_host(*, record: _Record, rows: list[SimpleNamespace], broken: bool = False):
    """A minimal host shipping ``open_persistence_reader`` and its repositories."""

    class _Store:
        def __init__(self) -> None:
            self.sessions = SimpleNamespace(get=self._get)
            self.messages = SimpleNamespace(
                read_transcript_page=self._page,
                read_transcript=lambda sid, read: list(rows),
            )
            self.calls: list[str] = []

        def _get(self, session_id):
            self.calls.append(f"get:{session_id}")
            if broken:
                raise RuntimeError("store unavailable")
            return record if session_id == record.id else None

        def _page(self, session_id, read):
            self.calls.append(f"page:{session_id}")
            page_rows = list(rows)
            if getattr(read, "latest", False):
                page_rows = page_rows[-int(read.limit or len(page_rows)):]
            return SimpleNamespace(rows=page_rows, has_more=False)

    store = _Store()

    class _CM:
        def __enter__(self):
            return store

        def __exit__(self, *exc):
            return False

    module = types.ModuleType("persistence_assembly")
    module.open_persistence_reader = lambda target=None: _CM()
    module.profile_scope = lambda home=None: {"home": str(home or "")}
    messages_mod = types.ModuleType("persistence.conversation.messages")
    messages_mod.TranscriptView = SimpleNamespace(ALL="all")
    messages_mod.TranscriptRead = lambda **kw: SimpleNamespace(**{"limit": None, "latest": False, **kw})
    messages_mod.TranscriptCursor = SimpleNamespace(for_lineage=lambda **kw: kw)
    messages_mod.MessageId = lambda value: value
    return store, module, messages_mod


class _EnvCtx:
    """Minimal PluginContext recording the public session-env declaration."""

    def __init__(self) -> None:
        self.session_env_calls: list[tuple[list[str], object]] = []
        self.hooks: dict[str, object] = {}
        self.emitted: list[tuple[str, str]] = []
        self.injected: list[tuple[str, str]] = []

    def register_session_env(self, names, resolver):
        self.session_env_calls.append((list(names), resolver))

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def emit_to_session(self, session_key, text):
        self.emitted.append((session_key, text))
        return True

    def inject_message(self, text, *, session_key=""):
        self.injected.append((session_key, text))
        return True


def _restore_modules(saved: dict[str, object]) -> None:
    for key, old in saved.items():
        if old is SENTINEL:
            sys.modules.pop(key, None)
        else:
            sys.modules[key] = old  # type: ignore[assignment]
    sdk_compat.reset_for_tests()


def run(room, case: Case) -> None:
    write_text(room.project, "src/app.py", CONTRACT)
    write_text(room.project, "tests/test_app.py", BASE_TEST)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch(
        "Adopt the official Hermes plugin SDK seams across the runner and hooks",
        paths=["src/app.py"],
        profile="P5",
    )
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")
    coder = room.lane("coder-1", role="coder", paths=["src/app.py"])
    host_db = room.host.path

    saved_modules = {key: sys.modules.get(key, SENTINEL) for key in YAML_KEYS}
    try:
        # ── open_persistence_reader: prefer SDK, degrade to read-only legacy ──
        sys.modules["persistence_assembly"] = None  # type: ignore[assignment]
        sdk_compat.reset_for_tests()
        before_digest = hashlib.sha256(host_db.read_bytes()).hexdigest()
        legacy = sdk_compat.state_reader(host_db)
        try:
            legacy_mode = legacy.mode
            legacy_models = legacy.session_models((coder,))
            legacy_rows = legacy.session_rows((coder,))
            legacy_usage = legacy.usage_by_session_model((coder,))
            legacy_page = legacy.transcript_page(coder, limit=5)
        finally:
            legacy.close()
        after_digest = hashlib.sha256(host_db.read_bytes()).hexdigest()
        legacy_usage_row = (legacy_usage.get(coder) or [{}])[0]
        case.check(
            "sdk_reader_falls_back_to_legacy_without_opener",
            legacy_mode == "legacy"
            and legacy_models == {coder: "swarmbench/mock"}
            and int((legacy_rows.get(coder) or {}).get("tool_call_count") or 0) == 3
            and int(legacy_usage_row.get("input_tokens") or 0) >= 2400
            and int(legacy_usage_row.get("api_call_count") or 0) >= 3
            and float(legacy_usage_row.get("estimated_cost_usd") or 0.0) > 0.0
            and bool(legacy_page.get("rows")),
            as_json(
                {
                    "mode": legacy_mode,
                    "models": legacy_models,
                    "rows": legacy_rows.get(coder),
                    "usage": legacy_usage_row,
                    "page_rows": len(legacy_page.get("rows") or []),
                }
            )[:500],
        )
        case.check(
            "sdk_legacy_read_never_writes_the_host_store",
            before_digest == after_digest and not host_db.with_name("state.db-wal").exists(),
            f"sha={before_digest[:12]}->{after_digest[:12]}",
        )

        store, sdk_module, sdk_messages = _fake_sdk_host(
            record=_Record(coder),
            rows=[_transcript_row(1, "user", "hello", 10.0)],
        )
        sys.modules["persistence_assembly"] = sdk_module
        sys.modules["persistence.conversation.messages"] = sdk_messages
        sdk_compat.reset_for_tests()
        sdk_reader = sdk_compat.state_reader(host_db)
        try:
            sdk_mode = sdk_reader.mode
            sdk_models = sdk_reader.session_models((coder,))
            sdk_page = sdk_reader.transcript_page(coder, limit=5)
        finally:
            sdk_reader.close()
        case.check(
            "sdk_reader_prefers_open_persistence_reader",
            sdk_mode == "sdk"
            and sdk_models == {coder: "sdk-model"}
            and any(call.startswith("get:") for call in store.calls),
            as_json({"mode": sdk_mode, "models": sdk_models, "calls": store.calls})[:400],
        )
        case.check(
            "sdk_reader_pages_the_transcript_through_repositories",
            bool(sdk_page.get("rows"))
            and sdk_page["rows"][0]["content"] == "hello"
            and int(sdk_page.get("head") or 0) == 1
            and any(call.startswith("page:") for call in store.calls),
            as_json({"page": sdk_page.get("rows"), "head": sdk_page.get("head"), "calls": store.calls})[:400],
        )

        broken_store, broken_module, broken_messages = _fake_sdk_host(
            record=_Record(coder),
            rows=[_transcript_row(1, "user", "hello", 10.0)],
            broken=True,
        )
        sys.modules["persistence_assembly"] = broken_module
        sys.modules["persistence.conversation.messages"] = broken_messages
        sdk_compat.reset_for_tests()
        broken_reader = sdk_compat.state_reader(host_db)
        try:
            broken_mode = broken_reader.mode
            broken_error = str(broken_reader.last_error or "")
            broken_models = broken_reader.session_models((coder,))
        finally:
            broken_reader.close()
        no_path = sdk_compat.state_reader(None)
        case.check(
            "sdk_broken_store_degrades_to_legacy_and_keeps_the_reason",
            broken_mode == "legacy"
            and bool(broken_error)
            and broken_models == {coder: "swarmbench/mock"}
            and bool(broken_store.calls),
            as_json({"mode": broken_mode, "error": broken_error[:160], "models": broken_models})[:400],
        )
        case.check(
            "sdk_reader_without_path_answers_empty",
            no_path.mode == "none" and no_path.session_rows((coder,)) == {},
            f"mode={no_path.mode}",
        )
    finally:
        _restore_modules(saved_modules)

    # ── ctx.register_session_env: seven names + a cheap resolver ─────────────
    env_ctx = _EnvCtx()
    registered = init._register_lane_session_env(env_ctx)
    expected_names = [
        "SWARM_LANE_ID",
        "SWARM_WORKSPACE_ROOT",
        "SWARM_PORT",
        "SWARM_PORT_EXTRA",
        "SWARM_DEV_URL",
        "SWARM_LEASE_DIR",
        "SWARM_SSH_OPTS",
    ]
    names = list(env_ctx.session_env_calls[0][0]) if env_ctx.session_env_calls else []
    resolver = env_ctx.session_env_calls[0][1] if env_ctx.session_env_calls else None
    case.check(
        "session_env_is_declared_once_with_seven_nonreserved_names",
        registered.get("registered") is True
        and len(env_ctx.session_env_calls) == 1
        and names == expected_names
        and callable(resolver)
        and not any(name.startswith("HERMES_") for name in names),
        as_json({"result": registered, "names": names})[:500],
    )
    degraded_env = init._register_lane_session_env(room.ctx)
    case.check(
        "session_env_registration_degrades_without_host_support",
        degraded_env.get("registered") is False and "register_session_env" in str(degraded_env.get("reason") or ""),
        as_json(degraded_env)[:300],
    )

    loop_driver.reset_process_registry_for_tests()
    lease = loop_driver.begin_lane_run(
        room.scope_id, "w_env_probe", env={"SWARM_PORT": "47123"}
    )
    try:
        resolved_env = (resolver("w_env_probe") or {}) if callable(resolver) else {}
        stranger_env = resolver("not-a-lane-at-all") if callable(resolver) else "missing"
    finally:
        loop_driver.end_lane_run(room.scope_id, "w_env_probe", lease=lease)
        loop_driver.reset_process_registry_for_tests()
    case.check(
        "session_env_resolver_answers_lane_and_none_for_stranger",
        resolved_env.get("SWARM_LANE_ID") == f"{room.scope_id}:w_env_probe"
        and resolved_env.get("SWARM_PORT") == "47123"
        and stranger_env is None,
        as_json({"resolved": resolved_env, "stranger": stranger_env})[:400],
    )

    # ── hermes_yaml: host reader first, config overrides through the seam ────
    yaml_reader = hooks_config._yaml_safe_load()
    config_source = Path(hooks_config.__file__).read_text(encoding="utf-8")
    code_lines = "\n".join(
        line for line in config_source.splitlines() if not line.lstrip().startswith("#")
    )
    raw_yaml_import = re.compile(r"^\s*(?:import\s+yaml\b|from\s+yaml\s+import\b)", re.MULTILINE)
    default_loaded = sdk_compat.yaml_safe_load(
        "plugins:\n  hermes-swarm:\n    config:\n      max_spawn_depth: 7\n"
    )
    case.check(
        "hermes_yaml_seam_is_available_and_parses",
        callable(yaml_reader)
        and isinstance(default_loaded, dict)
        and ((default_loaded.get("plugins") or {}).get("hermes-swarm") or {}).get("config", {}).get("max_spawn_depth") == 7,
        as_json(default_loaded)[:300],
    )
    case.check(
        "config_reader_never_imports_yaml_directly",
        raw_yaml_import.search(code_lines) is None and "_yaml_safe_load" in config_source,
        "config.py uses the SDK seam",
    )
    try:
        fake_yaml = types.ModuleType("hermes_yaml")
        fake_yaml.safe_load = lambda stream: {"from_hermes_yaml": True, "raw": str(stream)[:40]}
        fake_yaml.safe_dump = lambda data, **kw: "dumped"
        sys.modules["hermes_yaml"] = fake_yaml
        sdk_compat.reset_for_tests()
        preferred = sdk_compat.yaml_safe_load("a: 1")
    finally:
        if saved_modules.get("hermes_yaml") is SENTINEL:
            sys.modules.pop("hermes_yaml", None)
        else:
            sys.modules["hermes_yaml"] = saved_modules["hermes_yaml"]  # type: ignore[assignment]
        sdk_compat.reset_for_tests()
    case.check(
        "sdk_yaml_resolver_prefers_hermes_yaml",
        isinstance(preferred, dict) and preferred.get("from_hermes_yaml") is True,
        as_json(preferred)[:300],
    )

    old_home = os.environ.get("HERMES_HOME")
    old_parse_error = hooks_config._YAML_PARSE_ERROR
    tmp_home = room.tmp / "hh-yaml-overrides"
    tmp_home.mkdir(parents=True, exist_ok=True)
    (tmp_home / "config.yaml").write_text(
        "plugins:\n  hermes-swarm:\n    config:\n      max_spawn_depth: 7\n",
        encoding="utf-8",
    )
    try:
        os.environ["HERMES_HOME"] = str(tmp_home)
        hooks_config._YAML_PARSE_ERROR = None
        overrides = hooks_config._read_yaml_plugin_overrides()
        yaml_status = hooks_config.dependency_status().get("pyyaml")
        parse_error = hooks_config.yaml_parse_error()
    finally:
        if old_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = old_home
        hooks_config._YAML_PARSE_ERROR = old_parse_error
    case.check(
        "config_overrides_parse_through_the_yaml_seam",
        overrides == {"max_spawn_depth": 7} and yaml_status == "ok" and parse_error is None,
        as_json({"overrides": overrides, "status": yaml_status, "parse_error": parse_error})[:400],
    )

    # ── resolve_agent_cwd: session folder beats the daemon cwd ───────────────
    session_dir = room.tmp / "session-project"
    session_dir.mkdir(parents=True, exist_ok=True)

    class _SessionCtx:
        def session_cwd(self):
            return str(session_dir)

    case.check(
        "resolve_agent_cwd_prefers_the_session_folder",
        Path(tools.resolve_agent_cwd(_SessionCtx())) == session_dir,
        str(tools.resolve_agent_cwd(_SessionCtx())),
    )
    old_probed = common._HOST_RESOLVE_PROBED
    old_resolver = common._HOST_RESOLVE_AGENT_CWD
    common._HOST_RESOLVE_PROBED = True
    common._HOST_RESOLVE_AGENT_CWD = lambda: Path(os.getcwd())
    try:
        session_wins = Path(tools.resolve_agent_cwd(_SessionCtx())) == session_dir
        host_fallback = Path(tools.resolve_agent_cwd()) == Path(os.getcwd())
    finally:
        common._HOST_RESOLVE_PROBED = old_probed
        common._HOST_RESOLVE_AGENT_CWD = old_resolver
    case.check(
        "resolve_agent_cwd_host_resolver_cannot_hide_the_session_folder",
        session_wins and host_fallback,
        as_json({"session_wins": session_wins, "host_fallback": host_fallback}),
    )
    case.check(
        "resolve_agent_cwd_always_returns_an_absolute_path",
        Path(tools.resolve_agent_cwd()).is_absolute()
        and Path(tools.resolve_agent_cwd(room.ctx)) == Path(room.ctx.session_cwd()),
        str(tools.resolve_agent_cwd(room.ctx)),
    )

    # ── conversation_id: compaction rotation keeps the room and lane env ─────
    conv = "conv-rotated-1"
    before = "w_before"
    after = "w_after_rotation"
    solo = "w_solo"
    loop_driver.reset_process_registry_for_tests()
    lease = loop_driver.begin_lane_run(
        room.scope_id, before, conversation_id=conv, env={"SWARM_PORT": "47123"}
    )
    try:
        conv_of_before = loop_driver.conversation_of_session(before)
        env_before = loop_driver.session_lane_env(before)
        resolver_fn = loop_driver.lane_env_resolver
        rotated_unknown = resolver_fn(after) or {}
        bound_room = runtime_state._bind_conversation_room(after, conv)
        rotated_room = runtime_state._room_key_for_session(after)
        room_members = runtime_state._sessions_in_room(conv)
        solo_room = runtime_state._bind_conversation_room(solo)
        solo_key = runtime_state._room_key_for_session(solo)
    finally:
        loop_driver.end_lane_run(room.scope_id, before, lease=lease)
        runtime_state._forget_session_bindings(before, after, solo, conversation_id=conv)
        loop_driver.reset_process_registry_for_tests()
    case.check(
        "conversation_id_binds_lane_env_for_the_session",
        conv_of_before == conv
        and env_before.get("SWARM_LANE_ID") == f"{room.scope_id}:{before}"
        and env_before.get("SWARM_PORT") == "47123",
        as_json({"conversation": conv_of_before, "env": env_before})[:400],
    )
    case.check(
        "conversation_id_survives_compaction_rotation",
        rotated_unknown == {}
        and bound_room == conv
        and rotated_room == conv
        and before in room_members
        and after in room_members,
        as_json({"room": rotated_room, "members": room_members})[:400],
    )
    case.check(
        "conversation_room_falls_back_to_the_session_id",
        solo_room == solo and solo_key == solo,
        as_json({"room": solo_room, "key": solo_key}),
    )

    # ── on_session_delete / finalize: instant tombstone ──────────────────────
    delete_hook = room.ctx.hooks.get("on_session_delete")
    finalize_hook = room.ctx.hooks.get("on_session_finalize")
    case.check(
        "session_delete_and_finalize_hooks_are_registered",
        callable(delete_hook) and callable(finalize_hook),
        as_json({"delete": callable(delete_hook), "finalize": callable(finalize_hook)}),
    )
    del_conv = "conv-del-1"
    del_lease = loop_driver.begin_lane_run(
        room.scope_id, "w_del", conversation_id=del_conv, env={"SWARM_PORT": "47124"}
    )
    try:
        runtime_state._bind_conversation_room("w_del_peer", del_conv)
        env_before_delete = loop_driver.session_lane_env("w_del")
        if callable(delete_hook):
            delete_hook(session_id="w_del", conversation_id=del_conv)
        env_after_delete = loop_driver.session_lane_env("w_del")
        room_after_delete = runtime_state._room_key_for_session("w_del")
        sessions_after_delete = runtime_state._sessions_in_room(del_conv)
    finally:
        loop_driver.end_lane_run(room.scope_id, "w_del", lease=del_lease)
        runtime_state._forget_session_bindings("w_del", "w_del_peer", conversation_id=del_conv)
        loop_driver.reset_process_registry_for_tests()
    case.check(
        "on_session_delete_is_an_instant_tombstone",
        bool(env_before_delete.get("SWARM_LANE_ID"))
        and env_after_delete == {}
        and room_after_delete == "w_del"
        and sessions_after_delete == (del_conv,),
        as_json(
            {
                "env_before": bool(env_before_delete),
                "env_after": env_after_delete,
                "room": room_after_delete,
                "members": sessions_after_delete,
            }
        )[:400],
    )

    fin_conv = "conv-fin-1"
    fin_lease = loop_driver.begin_lane_run(
        room.scope_id, "w_fin", conversation_id=fin_conv, env={"SWARM_PORT": "47125"}
    )
    try:
        if callable(finalize_hook):
            finalize_hook(session_id="w_fin", conversation_id=fin_conv)
        env_after_finalize = loop_driver.session_lane_env("w_fin")
        sessions_after_finalize = runtime_state._sessions_in_room(fin_conv)
    finally:
        loop_driver.end_lane_run(room.scope_id, "w_fin", lease=fin_lease)
        runtime_state._forget_session_bindings("w_fin", conversation_id=fin_conv)
        loop_driver.reset_process_registry_for_tests()
    case.check(
        "on_session_finalize_drops_lane_env_and_room",
        env_after_finalize == {} and sessions_after_finalize == (fin_conv,),
        as_json({"env": env_after_finalize, "members": sessions_after_finalize})[:300],
    )

    # ── zero process-wide Popen.__init__ monkeypatching ──────────────────────
    stock_popen = subprocess.Popen.__init__
    plugin_dir = Path(init.__file__).resolve().parent
    popen_assignment = re.compile(r"(?:^|[^\w.])(?:subprocess\.)?Popen\.__init__\s*=(?!=)")
    popen_offenders: list[str] = []
    for path in sorted(plugin_dir.rglob("*.py")):
        rel = path.relative_to(plugin_dir)
        if (rel.parts and (rel.parts[0] == "tests" or rel.parts[0].startswith("pytest-of-"))) or "__pycache__" in rel.parts:
            continue
        body = "\n".join(
            line
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if not line.lstrip().startswith("#")
        )
        if popen_assignment.search(body):
            popen_offenders.append(rel.as_posix())
    case.check(
        "zero_process_wide_popen_patch_is_installed",
        subprocess.Popen.__init__ is stock_popen
        and getattr(proc_tree, "_STOCK_POPEN_INIT", None) is stock_popen
        and loop_driver.popen_patch_installed() is False
        and loop_driver.spawn_capture_active() is False,
        as_json(
            {
                "identity": subprocess.Popen.__init__ is stock_popen,
                "stock_seam": getattr(proc_tree, "_STOCK_POPEN_INIT", None) is stock_popen,
                "popen_patch_installed": loop_driver.popen_patch_installed(),
                "spawn_capture_active": loop_driver.spawn_capture_active(),
            }
        )[:400],
    )
    case.check(
        "no_runtime_module_assigns_the_popen_init",
        popen_offenders == [],
        as_json(popen_offenders)[:300],
    )

    # ── the scenario's own product write + verifier PASS ─────────────────────
    write = room.write("coder-1", "src/app.py", EDITED)
    case.check("coder_write_lands", bool(write.get("ok")), as_json(write)[:300])
    submitted = room.submit("coder-1", summary="version() now returns 2 on the SDK seams", files=["src/app.py"])
    case.check("coder_lane_submitted", bool(submitted.get("ok")), as_json(submitted)[:300])

    verdict_sess = room.lane("verifier-1", role="verifier")
    passed = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "SDK seams resolve and app.py returns 2",
            "evidence": ["src/app.py", "tests/test_app.py"],
        },
    )
    case.check("independent_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])
    case.check("verifier_session_bound", bool(verdict_sess), str(verdict_sess))


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)

"""V28.1A — the official Hermes plugin-SDK foundation.

Wave 28.1A replaces the plugin's reach into host internals with the documented plugin API
(``hermes_cli/data/plugin_api.json``) and makes the plugin a Catalog-shaped manifest-v2 package.
Every case below names the defect it exists to catch:

| id | boundary |
|---|---|
| `SDK-01` | one seam: ``host_adapter().sdk`` is the surface consumers ask, and it is the same module every consumer loads |
| `SDK-02` | no migrated runtime file imports ``yaml`` directly (stock Hermes ships ``hermes_yaml``), and ``config.yaml`` overrides still parse |
| `SDK-03` | no migrated file carries ``state.db`` SQL, a hand-built ``mode=ro`` URI or its own ``sqlite3.connect`` of the host store |
| `SDK-04` | persistence degrades: the SDK reader when the host ships ``open_persistence_reader``, the bounded legacy read-only handle when it does not (and when the store is not a full Hermes store) |
| `SDK-05` | the legacy read never writes: no schema change, no new tables, byte-identical file after a full read |
| `SDK-06` | ``plugin.yaml`` is a doctor-shaped manifest v2: versions, capabilities, config_keys, requires_plugins, config_schema types, and tool/hook parity with the code |
| `SDK-07` | ``pyproject.toml`` declares zero dependencies, needs no build backend, and stays in version lockstep |
| `SDK-08` | the model cache expires on ``deadline_clock`` (suspend-aware), never on wall-clock time |
| `SDK-09` | the room telemetry rollup answers from ``state.db`` through the seam — the caller carries no SQL |

``test_v28_01_sdk_foundation.py`` is Wave 28.1B's half of the same wave (lane env, gateway cwd,
conversation rooms); this file is 28.1A's, so neither half rewrites the other's cases.

Scope note (deliberate): ``SDK-02`` asserts *zero* raw ``import yaml`` in the files this wave
migrated. ``domain_packs.py``, ``_board/room_auth.py``, ``_bus/{capacity,steps_dag}.py`` and
``_oracles/builtins.py`` still import PyYAML directly; they belong to later waves and are not
touched here.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import canonical_version, load

PLUGIN_DIR = Path(__file__).resolve().parent.parent
MANIFEST_PATH = PLUGIN_DIR / "plugin.yaml"
PYPROJECT_PATH = PLUGIN_DIR / "pyproject.toml"

#: Every hook this plugin registers. A new registration without a manifest update must fail here.
DECLARED_HOOKS = {
    "pre_tool_call",
    "post_tool_call",
    "transform_terminal_output",
    "subagent_start",
    "subagent_stop",
    "pre_verify",
    "pre_llm_call",
    "post_llm_call",
    "pre_api_request",
    "post_api_request",
    "api_request_error",
    "post_compaction",
    "on_session_end",
    "agent_loop_stopped",
    "on_interim_message",
    "on_session_reset",
    "on_session_delete",
    "on_session_finalize",
    "pre_approval_request",
    "post_approval_response",
    # Native surface: gateway platform events.
    "gateway_platform_event",
}


def _manifest() -> dict:
    yaml = pytest.importorskip("yaml", reason="the test matrix installs PyYAML")
    data = yaml.safe_load(MANIFEST_PATH.read_text(encoding="utf-8")) or {}
    assert isinstance(data, dict)
    return data


def _code_lines(path: Path) -> str:
    """The file with comment-only lines removed (docstrings stay: they are prose, not statements)."""
    return "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
    )


def _make_state_db(
    path: Path,
    *,
    session_id: str = "s1",
    model: str = "legacy-model",
    usage: tuple = (10, 4, 2, 5, 1, 2, 0.25, 100.0, 200.0),
    sessions_extra: tuple = (3, 0.25),
    messages: tuple = ((1, "user", "hello", 100.0), (2, "assistant", "hi", 150.0), (3, "tool", "{}", 200.0)),
    with_usage: bool = True,
) -> Path:
    """A pruned-shape ``state.db``: the tables the plugin reads, no host migrations."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, model TEXT, tool_call_count INTEGER,"
            " estimated_cost_usd REAL, input_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,"
            " output_tokens INTEGER, reasoning_tokens INTEGER, api_call_count INTEGER)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,"
            " content TEXT, timestamp REAL)"
        )
        conn.execute(
            "INSERT INTO sessions (id, model, tool_call_count, estimated_cost_usd) VALUES (?, ?, ?, ?)",
            (session_id, model, int(sessions_extra[0]), float(sessions_extra[1])),
        )
        for row_id, role, content, stamp in messages:
            conn.execute(
                "INSERT INTO messages (id, session_id, role, content, timestamp) VALUES (?, ?, ?, ?, ?)",
                (row_id, session_id, role, content, stamp),
            )
        if with_usage:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS session_model_usage (session_id TEXT, model TEXT,"
                " input_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, output_tokens INTEGER,"
                " reasoning_tokens INTEGER, api_call_count INTEGER, estimated_cost_usd REAL, first_seen REAL,"
                " last_seen REAL)"
            )
            conn.execute(
                "INSERT INTO session_model_usage VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, model, *usage),
            )
        conn.commit()
    finally:
        conn.close()
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ── SDK-01: one seam ─────────────────────────────────────────────────────────


def test_sdk_seam_is_a_single_shared_host_surface(tmp_path, monkeypatch):
    host_adapter = load("_runner.host_adapter")
    sdk_compat = load("_host.sdk_compat")
    adapter = host_adapter.host_adapter()
    seam = adapter.sdk

    assert seam.available() is True
    # One module instance per process, whichever consumer resolved it first.
    assert Path(seam.module().__file__).resolve() == Path(sdk_compat.__file__).resolve()

    caps = seam.capabilities()
    assert caps and all(isinstance(v, bool) for v in caps.values())
    assert {"yaml", "persistence", "sqlite_support", "file_safety", "deadline_clock"} <= set(caps)

    probe = adapter.probe(force=True)
    assert probe["sdk"]["ok"] is True and probe["sdk"]["interface"] == "sdk"
    # The five host-interface seams are unchanged by the SDK wave.
    assert set(probe["seams"]) == {
        "child_runner", "session_persistence", "tool_registry", "daemon_executor", "event_sink",
    }
    assert probe["static_imports"] == 14 and probe["dynamic_paths"] == 16

    # A read-only URI is always a URI, and the clock never goes backwards.
    uri = seam.read_only_db_uri(tmp_path / "some.db")
    assert uri.startswith("file:") and "mode=ro" in uri
    first = seam.deadline_clock()
    assert isinstance(first, float) and seam.deadline_clock() >= first

    # The seam answers from the SDK glue's own resolver, so the test patches that (not the env),
    # and a host profile override cannot make this assertion order-dependent.
    monkeypatch.setattr(sdk_compat, "hermes_home", lambda: tmp_path / "hh")
    assert seam.state_db_path() == tmp_path / "hh" / "state.db"
    data_dir = seam.plugin_data_dir()
    # `plugins.plugin_storage` (real host) or the seam's own fallback: both name the same
    # plugin-data namespace, and creating it must not fail.
    assert data_dir is not None and data_dir.is_dir() and data_dir.name == "hermes-swarm"
    assert (seam.plugin_db_path("swarm_bus.db") or Path("swarm_bus.db")).name == "swarm_bus.db"
    # Redaction is never invented: without a granted host redactor the caller's text is unchanged.
    assert seam.redact("plain text") == "plain text"


# ── SDK-01: the runner never reads host internals ────────────────────────────


def test_runner_never_reads_the_private_cli_ref():
    """``ctx._manager._cli_ref`` is host internals: ``None`` in the gateway, ``hermes chat -q``
    and kanban workers, and a private attribute the host may rename. The bridge must resolve the
    live parent and the parent toolsets through public context attributes only.

    The scan drops strings and comments, so a docstring may *name* the private attribute it
    replaced — only a real attribute access fails this case.
    """
    import io
    import tokenize

    def _code_tokens(path: Path) -> str:
        with path.open("rb") as fh:
            try:
                toks = list(tokenize.tokenize(fh.readline))
            except (tokenize.TokenError, IndentationError) as exc:  # pragma: no cover - syntax gate
                raise AssertionError(f"{path.name} is not tokenizable: {exc}") from exc
        return " ".join(t.string for t in toks if t.type not in (tokenize.STRING, tokenize.COMMENT))

    offenders = []
    for path in sorted(PLUGIN_DIR.rglob("*.py")):
        rel = path.relative_to(PLUGIN_DIR)
        top = rel.parts[0]
        if (
            top in ("tests", "desktop", "desktop-src", "docs", "hermes-swarm-brain-locks")
            or top.startswith(".")
            or top.startswith("pytest-of-")
            or top.startswith("swarm-golden-repo-")
            or "__pycache__" in rel.parts
        ):
            continue
        if "_cli_ref" in _code_tokens(path):
            offenders.append(rel.as_posix())
    assert offenders == [], f"host internals still read in: {offenders}"


def test_bridge_resolves_the_parent_without_a_manager():
    """A context that refuses ``_manager`` (as the gateway's would, had it no CLI ref) must still
    resolve: the bridge asks the context's own agent slot, never the host's private chain."""
    bridge = load("_runner.hermes_bridge")

    class _NoManagerCtx:
        profile_name = "default"

        def __getattr__(self, name: str):  # only reached for attributes the class lacks
            assert name != "_manager", "the runner reached into host internals"
            raise AttributeError(name)

    ctx = _NoManagerCtx()
    # No live agent anywhere: both resolves answer "nothing" instead of raising.
    assert bridge._resolve_live_parent_agent(ctx, "scope_sdk01_none") is None  # noqa: SLF001
    assert bridge._parent_enabled_toolsets(ctx, {}) is None  # noqa: SLF001

    # The context's own agent slot is the documented surface and it is what answers.
    agent = SimpleNamespace(enabled_toolsets=["file", "terminal", "vision"])
    exposed = _NoManagerCtx()
    setattr(exposed, "agent", agent)  # type: ignore[attr-defined]
    assert bridge._parent_enabled_toolsets(exposed, {}) == ["file", "terminal", "vision"]  # noqa: SLF001

    # An explicit override still wins over every probe, manager or not.
    assert bridge._parent_enabled_toolsets(  # noqa: SLF001
        exposed, {"parent_enabled_toolsets": ["file"]}
    ) == ["file"]


# ── SDK-02: no raw YAML import ──────────────────────────────────────────────


def test_migrated_runtime_files_never_import_yaml_directly():
    migrated = (
        PLUGIN_DIR / "_hooks" / "config.py",
        PLUGIN_DIR / "_board" / "telemetry_shared.py",
        PLUGIN_DIR / "dashboard" / "routes_read.py",
        PLUGIN_DIR / "_runner" / "host_adapter.py",
        PLUGIN_DIR / "_host" / "sdk_compat.py",
    )
    raw_import = re.compile(r"^\s*(?:import\s+yaml\b|from\s+yaml\s+import\b)", re.MULTILINE)
    for path in migrated:
        body = _code_lines(path)
        assert raw_import.search(body) is None, f"{path.name} still imports yaml directly"
    # …and the config reader goes through the seam by name.
    assert "_yaml_safe_load" in (PLUGIN_DIR / "_hooks" / "config.py").read_text(encoding="utf-8")


def test_config_overrides_parse_through_the_seam(tmp_path, monkeypatch):
    hooks_config = load("_hooks.config")
    home = tmp_path / "hh"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        "plugins:\n  hermes-swarm:\n    config:\n      max_spawn_depth: 7\n", encoding="utf-8"
    )
    monkeypatch.setenv("HERMES_HOME", str(home))
    hooks_config._YAML_PARSE_ERROR = None  # noqa: SLF001 - a previous case may have left one

    if hooks_config.dependency_status()["pyyaml"] == "missing":
        pytest.skip("this host has no YAML reader at all (no hermes_yaml, no PyYAML)")

    assert hooks_config._read_yaml_plugin_overrides() == {"max_spawn_depth": 7}  # noqa: SLF001
    status = hooks_config.dependency_status()
    assert status["pyyaml"] == "ok"
    assert hooks_config.yaml_parse_error() is None


# ── SDK-03: no raw state.db SQL in the migrated paths ───────────────────────


def test_migrated_readers_carry_no_state_db_sql():
    hand_built_uri = re.compile(r"file:\{[^}]+\}\?mode=ro")
    for name in ("_board/telemetry_shared.py", "dashboard/routes_read.py"):
        body = _code_lines(PLUGIN_DIR / name)
        assert hand_built_uri.search(body) is None, f"{name} builds a read-only state.db URI itself"
        assert "session_model_usage" not in body, f"{name} still queries the host usage table"
        assert re.search(r"\bFROM\s+sessions\b", body) is None, f"{name} still queries the host sessions table"
        assert "sqlite3.connect(" not in body, f"{name} still opens the host store itself"
    telemetry = _code_lines(PLUGIN_DIR / "_board" / "telemetry_shared.py")
    assert re.search(r"\bFROM\s+messages\b", telemetry) is None
    # routes_read keeps its *own* store's SQL (swarm_bus.db messages) — that is not the host's.
    routes = _code_lines(PLUGIN_DIR / "dashboard" / "routes_read.py")
    assert "_auth._open_state()" not in routes, "routes_read still opens state.db through auth"


# ── SDK-04 / SDK-05: persistence with a guarded fallback ────────────────────


def _fake_sdk_host(monkeypatch, *, record, rows, broken: bool = False):
    """Install a minimal host that ships ``open_persistence_reader`` and its repositories."""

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
    monkeypatch.setitem(sys.modules, "persistence_assembly", module)

    messages_mod = types.ModuleType("persistence.conversation.messages")
    messages_mod.TranscriptView = SimpleNamespace(ALL="all")
    messages_mod.TranscriptRead = lambda **kw: SimpleNamespace(**{"limit": None, "latest": False, **kw})
    messages_mod.TranscriptCursor = SimpleNamespace(for_lineage=lambda **kw: kw)
    messages_mod.MessageId = lambda value: value
    monkeypatch.setitem(sys.modules, "persistence.conversation.messages", messages_mod)
    return store


class _Record(SimpleNamespace):
    """A ``SessionRecord``-shaped row: only the fields the reader reads."""

    def __init__(self, session_id: str = "s1") -> None:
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


def _row(row_id: int, role: str, content: str, stamp: float) -> SimpleNamespace:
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


def test_reader_falls_back_to_a_bounded_read_only_handle(tmp_path, monkeypatch):
    """A host without ``open_persistence_reader`` (or with a store it cannot assemble) still reads."""
    sdk_compat = load("_host.sdk_compat")
    sdk_compat.reset_for_tests()
    db = _make_state_db(tmp_path / "state.db")
    before = _digest(db)

    monkeypatch.setitem(sys.modules, "persistence_assembly", None)
    reader = sdk_compat.state_reader(db)
    try:
        assert reader.mode == "legacy"
        assert reader.session_models(("s1", "s2")) == {"s1": "legacy-model"}
        row = reader.session_rows(("s1",))["s1"]
        assert row["tool_call_count"] == 3 and row["estimated_cost_usd"] == pytest.approx(0.25)
        usage = reader.usage_by_session_model(("s1",))["s1"][0]
        assert usage["input_tokens"] == 10 and usage["cache_write_tokens"] == 2
        assert usage["first_seen"] == 100.0 and usage["last_seen"] == 200.0
        stamps = reader.message_timestamps(("s1",), 0.0, 1e12)["s1"]
        assert stamps == [100.0, 150.0, 200.0]
        page = reader.transcript_page("s1", limit=2)
        # Newest non-tool page, chronological: ids 1 and 2 of the three stored rows.
        assert [r["id"] for r in page["rows"]] == [1, 2]
        assert page["total_count"] == 2  # tool rows excluded, like the route always did
        assert page["head"] == 3 and page["has_more_older"] is False  # nothing below id 1
        tools_page = reader.transcript_page("s1", limit=2, include_tools=True)
        assert [r["id"] for r in tools_page["rows"]] == [2, 3]
        assert tools_page["has_more_older"] is True  # row 1 sits below this page
        older = reader.transcript_page("s1", limit=2, before_id=2, include_tools=True)
        assert [r["id"] for r in older["rows"]] == [1]
    finally:
        reader.close()

    # SDK-05: reading never writes — same bytes, no journal, no new tables.
    assert _digest(db) == before
    assert not (tmp_path / "state.db-wal").exists()
    probe = sqlite3.connect(db)
    try:
        tables = {r[0] for r in probe.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        probe.close()
    assert tables == {"sessions", "messages", "session_model_usage"}


def test_reader_prefers_the_sdk_and_survives_a_broken_store(tmp_path, monkeypatch):
    sdk_compat = load("_host.sdk_compat")
    db = _make_state_db(tmp_path / "state.db")

    # 1. A host that ships the persistence API is read through it (no SQL, no URI).
    store = _fake_sdk_host(monkeypatch, record=_Record(), rows=[_row(1, "user", "hello", 10.0)])
    reader = sdk_compat.state_reader(db)
    try:
        assert reader.mode == "sdk"
        assert reader.session_models(("s1",)) == {"s1": "sdk-model"}
        page = reader.transcript_page("s1", limit=5)
        assert page["rows"][0]["content"] == "hello" and page["head"] == 1
        assert any(call.startswith("page:") for call in store.calls)
    finally:
        reader.close()

    # 2. The same API with a store that cannot be assembled degrades to the legacy read.
    sdk_compat.reset_for_tests()
    _fake_sdk_host(monkeypatch, record=_Record(), rows=[_row(1, "user", "hello", 10.0)], broken=True)
    broken = sdk_compat.state_reader(db)
    try:
        assert broken.mode == "legacy"
        assert broken.last_error  # the reason is kept, not swallowed
        assert broken.session_models(("s1",)) == {"s1": "legacy-model"}
    finally:
        broken.close()

    # 3. No path at all: a reader answers empty instead of raising.
    assert sdk_compat.state_reader(None).mode == "none"
    assert sdk_compat.state_reader(None).session_rows(("s1",)) == {}


# ── SDK-06: a doctor-shaped manifest v2 ─────────────────────────────────────


def test_manifest_v2_is_complete_and_doctor_shaped():
    manifest = _manifest()

    assert manifest["manifest_version"] == 2
    assert manifest["api_version"] == 1
    assert manifest["version"] == canonical_version()  # never bumped by the SDK wave
    assert manifest["license"] == "MIT"
    assert manifest["homepage"].startswith("https://")
    assert manifest["tags"] == ["orchestration", "multi-agent", "swarm", "verification", "workflows"]
    assert manifest["kind"] == "standalone"

    # Capabilities are declarable ids (a host drops unknown ones), never invented strings.
    assert manifest["capabilities"] == ["conversation.cards"]

    # config_keys are dotted paths at least two segments deep (a bare section hides typos).
    assert manifest["config_keys"] == [
        "delegation.backends",
        "delegation.backends.model_map.options",
        "delegation.max_concurrent_children",
    ]
    for key in manifest["config_keys"]:
        assert len(key.split(".")) >= 2 and all(key.split("."))

    # Advisory load order: if declared, ids only (no version range).
    if "requires_plugins" in manifest:
        assert [dep["id"] for dep in manifest["requires_plugins"]] == ["quota", "advanced-delegation"]
        assert all("version_range" not in dep for dep in manifest["requires_plugins"])

    # Tool parity with the code, not just a count.
    public_tools = set(load("_hooks.state").PUBLIC_HIVE_TOOL_NAMES)
    assert set(manifest["provides_tools"]) == public_tools
    assert {t for t in manifest["provides_tools"] if t.startswith("hive_")} == public_tools

    # Hook parity with what ``register()`` actually registers (a new hook must update the manifest).
    hooks = manifest["provides_hooks"]
    assert len(hooks) == len(set(hooks)) == len(DECLARED_HOOKS)
    assert set(hooks) == DECLARED_HOOKS

    # config_schema entries stay inside the host's documented types (doctor warns otherwise).
    known = {"str", "string", "int", "integer", "float", "number", "bool", "boolean", "list", "array", "dict", "object", "secret"}
    for key, spec in manifest["config_schema"].items():
        assert isinstance(spec, dict) and spec.get("label"), f"config_schema[{key}] has no label"
        declared = spec.get("type")
        assert declared is None or str(declared).lower() in known, f"config_schema[{key}] type {declared!r}"


def test_manifest_passes_the_hosts_own_parser_when_it_is_available():
    pytest.importorskip("yaml")
    try:
        from hermes_cli.plugins_manifest import SUPPORTED_MANIFEST_VERSION, parse_manifest_file
    except Exception:  # no hermes-agent checkout on this runner (CI installs only the test deps)
        pytest.skip("hermes_cli is not importable here; the static manifest checks above stand in")

    parsed = parse_manifest_file(MANIFEST_PATH, PLUGIN_DIR, "user", "")
    assert parsed is not None
    assert parsed.manifest_version == 2 and parsed.manifest_version <= SUPPORTED_MANIFEST_VERSION
    assert parsed.api_version == 1
    assert parsed.config_keys == ["delegation.backends"]
    assert [dep["id"] for dep in parsed.requires_plugins] == ["quota", "advanced-delegation"]
    assert parsed.capabilities == ["llm.side_question", "llm.session_fork", "gateway.platform_actions"]
    assert len(parsed.provides_tools) == 9 and len(parsed.provides_hooks) == len(DECLARED_HOOKS)


# ── SDK-07: pyproject ───────────────────────────────────────────────────────


def test_pyproject_declares_zero_dependencies_and_never_drifts():
    tomllib = pytest.importorskip("tomllib")
    document = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    project = document["project"]

    assert project["name"] == "hermes-swarm"
    assert project["version"] == canonical_version() == _manifest()["version"]
    assert project["requires-python"] == ">=3.11"
    assert project["dependencies"] == []
    # A build backend or optional groups would make tooling think there is something to install,
    # and `hermes plugins doctor` would then ask the user about dependencies this plugin never needs.
    assert "build-system" not in document
    assert "optional-dependencies" not in project
    assert not document.get("dependency-groups")


# ── SDK-08: the model cache expires on deadline_clock ───────────────────────


def test_model_cache_expires_on_deadline_clock(tmp_path, monkeypatch):
    telemetry = load("_board.telemetry_shared")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = _make_state_db(tmp_path / "state.db", model="clock-model", with_usage=False)
    key = (str(telemetry._state_store_path()), "s1")  # noqa: SLF001

    clock = {"now": 5_000.0}
    monkeypatch.setattr(telemetry, "_deadline_now", lambda: clock["now"])
    with telemetry._STATE_MODEL_LRU_LOCK:  # noqa: SLF001
        telemetry._STATE_MODEL_LRU.clear()  # noqa: SLF001
    try:
        assert telemetry._session_models_and_activity_from_state_db({"s1"}, set(), 0.0, 0.0)[0] == {  # noqa: SLF001
            "s1": "clock-model"
        }
        assert key in telemetry._STATE_MODEL_LRU  # noqa: SLF001

        # Inside the TTL a cached value is served as-is (the store is not asked again).
        clock["now"] += telemetry._STATE_MODEL_TTL_S / 2  # noqa: SLF001
        telemetry._STATE_MODEL_LRU[key] = (clock["now"] - 1.0, "cached-model")  # noqa: SLF001
        assert telemetry._session_models_and_activity_from_state_db({"s1"}, set(), 0.0, 0.0)[0] == {  # noqa: SLF001
            "s1": "cached-model"
        }

        # Past the TTL the entry is dropped and the store is asked again.
        clock["now"] += telemetry._STATE_MODEL_TTL_S + 1  # noqa: SLF001
        telemetry._STATE_MODEL_LRU[key] = (clock["now"] - telemetry._STATE_MODEL_TTL_S - 1, "stale-model")  # noqa: SLF001
        assert telemetry._session_models_and_activity_from_state_db({"s1"}, set(), 0.0, 0.0)[0] == {  # noqa: SLF001
            "s1": "clock-model"
        }
        assert telemetry._STATE_MODEL_LRU[key][1] == "clock-model"  # noqa: SLF001
    finally:
        with telemetry._STATE_MODEL_LRU_LOCK:  # noqa: SLF001
            telemetry._STATE_MODEL_LRU.clear()  # noqa: SLF001


# ── SDK-09: the rollup answers through the seam ─────────────────────────────


def test_room_telemetry_reads_the_host_store_through_the_seam(tmp_path, monkeypatch):
    telemetry = load("_board.telemetry_shared")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setitem(sys.modules, "persistence_assembly", None)
    _make_state_db(tmp_path / "state.db", model="rollup-model")

    result = telemetry.collect_room_telemetry(
        None,
        None,
        "root-swarm",
        ["scope-1"],
        roster_rows=[{"scope_id": "scope-1", "child_session": "s1", "tip_session_id": ""}],
    )

    entry = result["by_canonical"]["s1"]
    assert entry["models"] == ["rollup-model"]
    assert entry["pure"] == 10 and entry["cached"] == 4 and entry["out"] == 5
    assert entry["calls"] == 2 and entry["tool_calls"] == 3
    assert entry["cost"] == pytest.approx(0.25)
    assert entry["first"] == 100.0 and entry["last"] == 200.0
    assert entry["cache_hit_pct"] == pytest.approx(28.6)
    assert result["scope_costs"]["scope-1"] == pytest.approx(0.25)
    assert result["simple_by_session"]["s1"]["tokens"] == 10 + 4 + 2 + 5

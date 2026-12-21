"""Shift-left reality gates for Lane F8 (v0.35.2): storage/secrets, JS ESM scan, hooks & watchdog."""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import __init__ as plugin_init  # noqa: E402
import bus  # noqa: E402
import path_utils  # noqa: E402
from _guard import js_scan, secrets, storage_paths  # noqa: E402
from _hooks import db_queries  # noqa: E402
from _watchdog import retention as wd_retention  # noqa: E402
from _watchdog import service as wd_service  # noqa: E402


def _setup_state_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    hh = tmp_path / "hermes-home"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    state_root = path_utils.hermes_swarm_state_root(hh)
    state_root.mkdir(parents=True, exist_ok=True)
    return hh, state_root


def _cold_block(
    eff_tool: str,
    args: dict,
    *,
    is_write_tool: bool = False,
    is_shell: bool = False,
) -> str | None:
    return storage_paths._swarm_storage_access_block_reason(
        eff_tool,
        args,
        args if is_shell else {},
        is_write_tool=is_write_tool,
        is_shell=is_shell,
        is_exec_code=False,
        session_id="",
    )


def test_runtime_config_overrides_is_sensitive_store_path() -> None:
    p = "plugin-data/hermes-swarm/state/runtime_config_overrides.json"
    assert secrets.is_sensitive_store_path(p) is True
    assert secrets.SENSITIVE_FILE_RE.search(p) is not None
    assert secrets.is_sensitive_store_path("workspace/app_config.json") is False


def test_storage_guard_blocks_cold_overrides_and_foreign_state_missions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hh, state_root = _setup_state_env(tmp_path, monkeypatch)
    overrides = state_root / "runtime_config_overrides.json"
    overrides.write_text("{}", encoding="utf-8")
    foreign_ns = state_root / "missions" / "sw-other" / "brain" / "NORTH_STAR.md"
    foreign_ns.parent.mkdir(parents=True, exist_ok=True)
    foreign_ns.write_text("secret", encoding="utf-8")
    proj_file = tmp_path / "project" / "README.md"
    proj_file.parent.mkdir(parents=True, exist_ok=True)
    proj_file.write_text("ok", encoding="utf-8")

    with patch.object(storage_paths._rs, "_resolve_swarm_coords", return_value=None), patch.object(
        storage_paths._rs, "_is_user_armed", return_value=False
    ), patch.object(storage_paths._rs, "_explicit_db_override", return_value=""):
        assert _cold_block("write_file", {"path": str(overrides)}, is_write_tool=True) is not None
        assert _cold_block("read_file", {"path": str(overrides)}) is not None
        assert _cold_block("terminal", {"command": f'cat "{overrides}"'}, is_shell=True) is not None
        assert _cold_block("write_file", {"path": str(foreign_ns)}, is_write_tool=True) is not None
        assert _cold_block("read_file", {"path": str(foreign_ns)}) is not None
        # Cold project file remains allowed.
        assert _cold_block("read_file", {"path": str(proj_file)}) is None
        assert _cold_block("write_file", {"path": str(proj_file)}, is_write_tool=True) is None


def test_storage_guard_active_allows_own_state_lease_and_blocks_foreign_and_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hh, state_root = _setup_state_env(tmp_path, monkeypatch)
    bus_db = hh / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    bus_db.parent.mkdir(parents=True, exist_ok=True)
    conn = bus.connect(str(bus_db))
    bus.scope_open(conn, root_swarm_id="sw-1", owner_session="sess-owner", tier="B", vision_anchor="v", scope_id="sw-1")
    step_id = bus.step_create(conn, "sw-1", name="coder", role_profile="coder", work_packet={"objective": "x"})

    own_state_lease = state_root / "missions" / "sw-1" / "leases" / f"{step_id}_coder_abcd"
    own_state_lease.mkdir(parents=True, exist_ok=True)
    own_legacy_lease = hh / "plugin-data" / "hermes-swarm" / "missions" / "sw-1" / "leases" / f"{step_id}_legacy_abcd"
    own_legacy_lease.mkdir(parents=True, exist_ok=True)
    sibling_lease = state_root / "missions" / "sw-1" / "leases" / "999_other_wxyz"
    sibling_lease.mkdir(parents=True, exist_ok=True)
    foreign_ns = state_root / "missions" / "sw-2" / "brain" / "NORTH_STAR.md"
    foreign_ns.parent.mkdir(parents=True, exist_ok=True)
    foreign_ns.write_text("foreign", encoding="utf-8")
    overrides = state_root / "runtime_config_overrides.json"
    overrides.write_text("{}", encoding="utf-8")

    with patch.object(storage_paths._rs, "_resolve_swarm_coords", return_value=("sw-1", "sw-1")), patch.object(
        storage_paths._rs, "_is_user_armed", return_value=True
    ), patch.object(storage_paths._rs, "_explicit_db_override", return_value=""), patch.object(
        storage_paths._rs, "_open_unpooled", return_value=(conn, False)
    ), patch.object(storage_paths._rs, "_close_conn", return_value=None), patch.object(
        storage_paths._rs, "_roster_row", return_value={"child_session": "s-worker"}
    ), patch.object(storage_paths._rs, "_step_for_session", return_value={"step_id": step_id}):
        # _session_own_lease_dirs discovers BOTH canonical state/ and legacy leases.
        lease_dirs = storage_paths._session_own_lease_dirs(("sw-1", "sw-1"), [], (hh.resolve(),), session_id="s-worker")
        norm_dirs = {str(d).replace("\\", "/").lower() for d in lease_dirs}
        assert own_state_lease.resolve().as_posix().lower() in norm_dirs
        assert own_legacy_lease.resolve().as_posix().lower() in norm_dirs
        assert sibling_lease.resolve().as_posix().lower() not in norm_dirs

        # Own state/missions/<scope>/leases/<step_id>_* stays allowed.
        own_note = own_state_lease / "note.txt"
        assert (
            storage_paths._swarm_storage_access_block_reason(
                "write_file", {"path": str(own_note)}, {}, is_write_tool=True, is_shell=False, is_exec_code=False, session_id="s-worker"
            )
            is None
        )
        assert (
            storage_paths._swarm_storage_access_block_reason(
                "read_file", {"path": str(own_note)}, {}, is_write_tool=False, is_shell=False, is_exec_code=False, session_id="s-worker"
            )
            is None
        )
        # Sibling lease, foreign mission, traversal, and overrides are ALL blocked.
        for bad_tool, bad_args, bad_write, bad_shell in (
            ("write_file", {"path": str(sibling_lease / "x.txt")}, True, False),
            ("read_file", {"path": str(sibling_lease / "x.txt")}, False, False),
            ("write_file", {"path": str(foreign_ns)}, True, False),
            ("read_file", {"path": str(foreign_ns)}, False, False),
            ("read_file", {"path": f"{own_state_lease}/../../../sw-2/brain/NORTH_STAR.md"}, False, False),
            ("write_file", {"path": str(overrides)}, True, False),
            ("read_file", {"path": str(overrides)}, False, False),
            ("terminal", {"command": f'cat "{overrides}"'}, False, True),
        ):
            assert (
                storage_paths._swarm_storage_access_block_reason(
                    bad_tool,
                    bad_args,
                    bad_args if bad_shell else {},
                    is_write_tool=bad_write,
                    is_shell=bad_shell,
                    is_exec_code=False,
                    session_id="s-worker",
                )
                is not None
            ), f"Expected block for {bad_tool} {bad_args}"
    conn.close()


def _scan_js(src: str) -> tuple[bool, list[str]]:
    norm = js_scan._normalize_js_code_for_scan(src)
    low = norm.lower()
    hit = any(ind in low for ind in js_scan._JS_MUTATION_INDICATORS)
    targets = [m.group(1) or m.group(2) for m in js_scan._JS_WRITE_TARGET_RE.finditer(norm) if (m.group(1) or m.group(2))]
    return hit, targets


@pytest.mark.parametrize(
    ("code", "expected_targets"),
    [
        ("import { rm } from 'node:fs/promises'; await rm('target.txt');", ["target.txt"]),
        ("import { unlink } from 'fs/promises'; await unlink(dynPath);", []),
        ("import { rename } from 'node:fs/promises'; await rename('safe.txt', 'dest.txt');", []),
        ("import { copyFile } from 'node:fs/promises'; await copyFile('a.txt', 'b.txt');", []),
        ("import { writeFile } from 'node:fs/promises'; await writeFile(dynTarget, 'x');", []),
        ("import { appendFile } from 'node:fs/promises'; await appendFile('log.txt', 'x');", ["log.txt"]),
        ("import { mkdir } from 'node:fs/promises'; await mkdir('newdir');", ["newdir"]),
        ("import { chmod } from 'node:fs/promises'; await chmod('secret', 0o777);", ["secret"]),
        ("import { truncate } from 'node:fs/promises'; await truncate('file.txt', 0);", ["file.txt"]),
        ("import { rm as delFile } from 'node:fs/promises'; await delFile('victim.txt');", ["victim.txt"]),
        ("import * as fsp from 'node:fs/promises'; await fsp.unlink('gone.txt');", ["gone.txt"]),
    ],
)
def test_js_scan_catches_bare_esm_fs_promises_mutations(code: str, expected_targets: list[str]) -> None:
    hit, targets = _scan_js(code)
    assert hit is True, f"Missed JS mutation: {code}"
    assert targets == expected_targets, f"Unexpected targets for {code}: {targets}"


@pytest.mark.parametrize(
    "code",
    [
        "import { readFile } from 'node:fs/promises'; console.log(await readFile('a.txt', 'utf8'));",
        "import { stat } from 'fs/promises'; console.log(await stat('a.txt'));",
        "const obj = { rm(k) { return k; } }; obj.rm('cache');",
    ],
)
def test_js_scan_keeps_readonly_and_non_fs_clean(code: str) -> None:
    hit, targets = _scan_js(code)
    assert hit is False, f"False-positive JS mutation indicator: {code}"
    assert targets == [], f"False-positive JS write targets: {code} -> {targets}"


def test_gateway_platform_event_registered_once_with_manifest_parity() -> None:
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    declared = set(manifest["provides_hooks"])
    assert "gateway_platform_event" in declared
    assert len(declared) == 21

    recorded: list[str] = []

    class _MockCtx:
        def __init__(self) -> None:
            self.tools: list[str] = []
            self.commands: list[str] = []

        def register_tool(self, **kw) -> None:
            self.tools.append(kw["name"])

        def register_hook(self, name: str, fn) -> None:
            recorded.append(name)

        def register_command(self, name: str, *a, **kw) -> None:
            self.commands.append(name)

        def register_skill(self, *a, **kw) -> None:
            pass

    plugin_init.register(_MockCtx())
    assert recorded.count("gateway_platform_event") == 1
    assert declared.issubset(set(recorded))


def test_init_boot_active_roots_error_logs_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _setup_state_env(tmp_path, monkeypatch)

    class _MinCtx:
        def register_tool(self, **kw) -> None:
            pass

        def register_hook(self, name: str, fn) -> None:
            pass

        def register_command(self, name: str, *a, **kw) -> None:
            pass

        def register_skill(self, *a, **kw) -> None:
            pass

    with patch.object(plugin_init._rs, "_explicit_db_override", return_value=""), patch.object(
        plugin_init, "_cold_boot_has_bus_state", return_value=True
    ), patch.object(
        plugin_init._bus, "lineage_active_roots", side_effect=RuntimeError("db boom")
    ), caplog.at_level(logging.WARNING):
        plugin_init.register(_MinCtx())
    assert any("boot active-roots check failed" in r.message and "db boom" in r.message for r in caplog.records)


def test_db_queries_ensure_watchdog_started_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    bad_wd = SimpleNamespace(
        set_plugin_ctx=lambda _c: None,
        ensure_started=lambda _c: (_ for _ in ()).throw(RuntimeError("wd boom")),
    )
    with patch.object(db_queries, "_loop_driver", return_value=SimpleNamespace(_SHUTTING_DOWN=False)), patch.object(
        db_queries, "_watchdog", return_value=bad_wd
    ), caplog.at_level(logging.WARNING):
        db_queries._ensure_watchdog_started(object())
    assert any("watchdog ensure_started failed" in r.message and "wd boom" in r.message for r in caplog.records)


def test_watchdog_lease_logging_lock_guarded_and_rate_limited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    wd_service.reset_state_for_tests()
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "data"))
    mono = [100.0]
    monkeypatch.setattr(wd_service.time, "monotonic", lambda: mono[0])

    lock_probe_holds = {"count": 0}
    real_lock = threading.RLock()

    class _CountingLock:
        def __enter__(self):
            real_lock.acquire()
            lock_probe_holds["count"] += 1
            return self

        def __exit__(self, *exc):
            real_lock.release()
            return False

    monkeypatch.setattr(wd_service, "_LEASE_LOCK", _CountingLock())
    active_scopes = [{"scope_id": "sw-1", "steps_unfinished": 1, "live_members": 1}]

    with patch.object(wd_service, "_scan_gateway_lease_scopes", return_value=active_scopes), caplog.at_level(logging.DEBUG):
        wd_service.renew_gateway_activity_lease(db_paths=[], now=1000.0)
        mono[0] = 105.0
        wd_service.renew_gateway_activity_lease(db_paths=[], now=1005.0)
    with patch.object(wd_service, "_scan_gateway_lease_scopes", return_value=[]), caplog.at_level(logging.DEBUG):
        mono[0] = 110.0
        wd_service.renew_gateway_activity_lease(db_paths=[], now=1010.0)
    with patch.object(wd_service, "_scan_gateway_lease_scopes", return_value=active_scopes), caplog.at_level(logging.DEBUG):
        mono[0] = 120.0
        wd_service.renew_gateway_activity_lease(db_paths=[], now=1020.0)
        mono[0] = 100.0 + wd_service.GATEWAY_LEASE_ACTIVE_LOG_INTERVAL_S + 1.0
        wd_service.renew_gateway_activity_lease(db_paths=[], now=4700.0)

    info_hits = [r for r in caplog.records if r.levelno == logging.INFO and "gateway lease active (advisory)" in r.message]
    debug_hits = [r for r in caplog.records if r.levelno == logging.DEBUG and "gateway lease renewed (advisory)" in r.message]
    assert len(info_hits) == 2
    assert len(debug_hits) == 2
    assert lock_probe_holds["count"] == 5
    wd_service.reset_state_for_tests()


def test_watchdog_retention_days_error_logs_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db_file = tmp_path / "bus.db"
    conn = bus.connect(str(db_file))
    fake_bus = SimpleNamespace(
        _RETENTION_DAYS=7,
        set_retention_days=lambda _v: (_ for _ in ()).throw(ValueError("bad retention")),
    )
    with patch.object(wd_retention._state, "_bus", return_value=fake_bus), patch.object(
        wd_retention, "git_available", return_value=True
    ), patch.object(
        wd_retention, "_gc_project_roots", return_value=[]
    ), caplog.at_level(logging.WARNING):
        res = wd_retention.maybe_gc_merged_swarm_branches(conn, force=True)
    conn.close()
    assert res.get("skipped") in ("", None)
    assert any("retention_days lookup failed" in r.message and "bad retention" in r.message for r in caplog.records)

"""Wave ZS-W2 Lane W2-D tests: non-destructive facade __delattr__, bounded LRU caches, git env scrub & hook warning."""
from __future__ import annotations

import collections
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import board_state  # noqa: E402
import bus  # noqa: E402
from _bus import pool as _pool  # noqa: E402
from _bus import scope_ops as _scope_ops  # noqa: E402
import _policies  # noqa: E402
from _policies import config as _pol_cfg  # noqa: E402
from _board import room_auth as _room_auth  # noqa: E402


def test_facade_delattr_never_deletes_underlying_submodule_symbols():
    # _bus facade: deleting an attribute from facade MUST NOT remove it from _bus.scope_ops.
    assert hasattr(_scope_ops, "compute_scope_stop_summary")
    bus._temp_w2d_attr = "sentinel"
    delattr(bus, "_temp_w2d_attr")
    assert not hasattr(bus, "_temp_w2d_attr")
    saved_bus = bus.__dict__.get("compute_scope_stop_summary")
    try:
        delattr(bus, "compute_scope_stop_summary")
        assert hasattr(_scope_ops, "compute_scope_stop_summary")
    finally:
        if saved_bus is not None:
            bus.__dict__["compute_scope_stop_summary"] = saved_bus

    # _policies/facade.py: deleting from facade MUST NOT remove from owning submodule.
    import types as _types
    from _policies import facade as _pol_facade

    _sub = _types.ModuleType("_w2d_sub")
    _sub.SENTINEL = "alive"
    _fac = _types.ModuleType("_w2d_fac")
    _pol_facade.install_policies_facade(_fac, (_sub,))
    assert hasattr(_fac, "SENTINEL")
    delattr(_fac, "SENTINEL")
    assert _sub.SENTINEL == "alive"

    # board_state facade: deleting from facade MUST NOT remove from _board.room_auth.
    assert hasattr(_room_auth, "payload_for") or "API_VERSION" in board_state.__dict__
    board_state._temp_bs_attr = 123
    delattr(board_state, "_temp_bs_attr")
    assert not hasattr(board_state, "_temp_bs_attr")
    if "room_owner_ok" in _room_auth.__dict__:
        saved_bs = board_state.__dict__.get("room_owner_ok")
        try:
            if saved_bs is not None:
                delattr(board_state, "room_owner_ok")
            assert "room_owner_ok" in _room_auth.__dict__
        finally:
            if saved_bs is not None:
                board_state.__dict__["room_owner_ok"] = saved_bs


def test_pool_git_env_scrubbed_and_empty_cwd_returns_empty(monkeypatch):
    for key in _pool._GIT_SCRUB_KEYS:
        monkeypatch.setenv(key, f"/poison/{key}")
    env = _pool._scrubbed_git_env()
    for key in _pool._GIT_SCRUB_KEYS:
        assert key not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert _pool.compute_git_commit_sha("") == ""


def test_pool_and_tools_caches_use_bounded_lru_not_clear_stampede():
    # _pool._INITIALIZED / _GIT_SHA_CACHE / _GIT_COMMIT_CACHE are OrderedDicts with bounded LRU put.
    assert isinstance(_pool._INITIALIZED, collections.OrderedDict)
    assert isinstance(_pool._GIT_SHA_CACHE, collections.OrderedDict)
    assert isinstance(_pool._GIT_COMMIT_CACHE, collections.OrderedDict)

    tmp_lru: collections.OrderedDict[str, int] = collections.OrderedDict()
    for i in range(66):
        _pool._lru_put(tmp_lru, f"k{i}", i, cap=64)
    assert len(tmp_lru) == 64
    assert "k0" not in tmp_lru and "k1" not in tmp_lru
    assert "k65" in tmp_lru

    # _BusCaps evicts oldest entry instead of clearing all 512 entries.
    import importlib.util as _ilu

    _mod_name = "_repo_tools_w2d"
    _spec = _ilu.spec_from_file_location(_mod_name, ROOT / "tools.py")
    assert _spec and _spec.loader
    _repo_tools = _ilu.module_from_spec(_spec)
    sys.modules[_mod_name] = _repo_tools
    try:
        _spec.loader.exec_module(_repo_tools)
        caps = _repo_tools._BusCaps()
    finally:
        sys.modules.pop(_mod_name, None)
    def _make_fn(i: int):
        def _f(x: int = i) -> int:
            return x
        return _f
    fns = [_make_fn(i) for i in range(520)]
    for fn in fns:
        caps.params(fn)
    assert len(caps._cache) == caps._CAP
    assert id(fns[0]) not in caps._cache
    assert id(fns[-1]) in caps._cache


def test_init_logs_optional_hook_registration_failure_at_warning(caplog, monkeypatch, tmp_path):
    import __init__ as plugin_init

    registered_tools: list[str] = []

    class _FakeCtx:
        def register_tool(self, name="", **_kw):
            registered_tools.append(name)

        def register_hook(self, name, _fn):
            if name == "on_session_delete":
                raise RuntimeError("unsupported hook")

        def register_command(self, *_a, **_kw):
            pass

        def register_skill(self, *_a, **_kw):
            pass

        def get_config(self, _k=None, default=None):
            return default

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(plugin_init._rs, "_on_session_delete", lambda **_kw: None, raising=False)
    with caplog.at_level(logging.WARNING, logger="hermes_swarm"):
        plugin_init.register(_FakeCtx())
    assert any("on_session_delete hook registration skipped" in r.message and r.levelno >= logging.WARNING for r in caplog.records)

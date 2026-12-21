"""Cohesive subpackage backing the thin ``loop_driver.py`` facade."""

from __future__ import annotations

import contextlib
import contextvars
import copy
import ctypes
import dataclasses
import hashlib
import importlib
import inspect
import itertools
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import traceback
import types
import uuid
import weakref
from pathlib import Path
from typing import Any

from . import (
    state as _state_mod,
    runtime_kv as _runtime_kv_mod,
    stream_callbacks as _stream_callbacks_mod,
    hermes_bridge as _hermes_bridge_mod,
    work_packet as _work_packet_mod,
    worktrees_git as _worktrees_git_mod,
    worktrees_handback as _worktrees_handback_mod,
    worktrees as _worktrees_mod,
    cancel_steer as _cancel_steer_mod,
    child_turn as _child_turn_mod,
    proc_tree as _proc_tree_mod,
    spawn as _spawn_mod,
    wake_steer as _wake_steer_mod,
    wait_member as _wait_member_mod,
    outer_loop as _outer_loop_mod,
    verify_contracts as _verify_contracts_mod,
    host_adapter as _host_adapter_mod,
    topology_gate as _topology_gate_mod,
    parallel_verify as _parallel_verify_mod,
    sync_baton as _sync_baton_mod,
)

_SUBMODULES: tuple[types.ModuleType, ...] = (
    _state_mod,
    _runtime_kv_mod,
    _stream_callbacks_mod,
    _hermes_bridge_mod,
    _work_packet_mod,
    _worktrees_git_mod,
    _worktrees_handback_mod,
    _worktrees_mod,
    _cancel_steer_mod,
    _child_turn_mod,
    _proc_tree_mod,
    _spawn_mod,
    _wake_steer_mod,
    _wait_member_mod,
    _outer_loop_mod,
    _verify_contracts_mod,
    _host_adapter_mod,
    _topology_gate_mod,
    _parallel_verify_mod,
    _sync_baton_mod,
)

_state_mod.register_submodules(_SUBMODULES)

_STDLIB_EXPORTS: dict[str, Any] = {
    "Any": Any,
    "Path": Path,
    "contextlib": contextlib,
    "contextvars": contextvars,
    "copy": copy,
    "ctypes": ctypes,
    "dataclasses": dataclasses,
    "hashlib": hashlib,
    "importlib": importlib,
    "inspect": inspect,
    "itertools": itertools,
    "json": json,
    "logging": logging,
    "os": os,
    "re": re,
    "shutil": shutil,
    "stat": stat,
    "subprocess": subprocess,
    "sys": sys,
    "threading": threading,
    "time": time,
    "traceback": traceback,
    "uuid": uuid,
    "weakref": weakref,
    "annotations": annotations,
}

# Build canonical symbol export table from DAG-ordered submodules
_SKIP_EXPORT_NAMES = frozenset({
    "annotations", "types", "_PLUGIN_DIR", "_PLUGIN_PKG", "_load_plugin_sibling",
    "_find_loaded_by_path", "_bootstrap_path_utils", "_STATE_ATTR_MAP",
    "_FACADE_MODS", "_REGISTERED_SUBMODULES",
})
_KEEP_MODULE_EXPORTS = frozenset({
    "_bus", "_event_hub", "_path_utils", "_policies", "_schemas", "_playbooks",
})

EXPORTS: dict[str, Any] = dict(_STDLIB_EXPORTS)
for _mod in _SUBMODULES:
    for _k, _v in _mod.__dict__.items():
        if _k.startswith("__") and _k.endswith("__"):
            continue
        if _k in _SKIP_EXPORT_NAMES or _k in EXPORTS:
            continue
        if isinstance(_v, types.ModuleType) and _k not in _KEEP_MODULE_EXPORTS:
            continue
        EXPORTS[_k] = _v

globals().update(EXPORTS)
__all__ = sorted(EXPORTS.keys())

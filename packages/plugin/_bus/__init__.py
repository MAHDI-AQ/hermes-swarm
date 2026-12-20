"""Internal subpackage backing the thin ``bus.py`` facade."""
from __future__ import annotations

import types
from typing import Any

from ._ref import _LiveAttr, bus_ref
from . import (
    pool as _pool_mod,
    lineage as _lineage_mod,
    archive as _archive_mod,
    blobs as _blobs_mod,
    scopes as _scopes_mod,
    scope_ops as _scope_ops_mod,
    steps as _steps_mod,
    steps_dag as _steps_dag_mod,
    autonomic as _autonomic_mod,
    roster as _roster_mod,
    messaging as _messaging_mod,
    claims as _claims_mod,
    memory_artifacts as _memory_artifacts_mod,
    reviews as _reviews_mod,
    verification as _verification_mod,
    campaigns_audit as _campaigns_audit_mod,
    governance as _governance_mod,
    workstreams as _workstreams_mod,
    finops_forensics as _finops_forensics_mod,
)

SUBMODULES: tuple[types.ModuleType, ...] = (
    _pool_mod,
    _lineage_mod,
    _archive_mod,
    _blobs_mod,
    _scopes_mod,
    _scope_ops_mod,
    _steps_mod,
    _steps_dag_mod,
    _autonomic_mod,
    _roster_mod,
    _messaging_mod,
    _claims_mod,
    _memory_artifacts_mod,
    _reviews_mod,
    _verification_mod,
    _campaigns_audit_mod,
    _governance_mod,
    _workstreams_mod,
    _finops_forensics_mod,
)

LIVE_SCALARS: frozenset[str] = frozenset({
    "CHILDREN_MAX",
    "CLAIM_ENFORCEMENT",
    "DEPTH_LIMIT",
    "LIMITS_SOURCE",
    "MAX_ARTIFACT_BODY",
    "MAX_BODY",
    "MEMBER_CAP_CEILING",
    "MEMBER_CAP_FLOOR",
    "RETAIN_MESSAGES",
    "SWARM_MAX_MEMBERS",
    "TREE_CAP",
    "WORKERS_MAX",
    "_ACTIVE_CLOSING_TTL_S",
    "_BLOB_MAX_BYTES",
    "_GIT_SHA_TTL",
    "_LINEAGE_WRITER_CONN",
    "_LINEAGE_WRITER_PATH",
    "_LINEAGE_WRITER_SIG",
    "_RETENTION_DAYS",
    "_RETENTION_INTERVAL_S",
    "_TREE_CAP_CONFIGURED",
})

_SKIP_EXPORTS = frozenset({"annotations", "_b", "Path", "Any", "_import_parent_sibling", "PUBLIC_COMPAT_API"})

# ARCH-08: names that are part of the ``bus`` facade's public contract but have no
# in-tree caller. They stay exported for external consumers; tests/test_v25_arch08_dead_code.py
# pins their behaviour so they cannot drift from the schema silently.
PUBLIC_COMPAT_API: frozenset[str] = frozenset({
    "worktree_register",
    "worktree_mark_cleaned",
    "worktree_list",
    "claim_acquire",
    "claim_renew",
    "review_list",
})

_KEEP_MODULES = frozenset({"_path_utils", "_schema", "_policies", "_hub"})

SYMBOL_OWNERS: dict[str, types.ModuleType] = {}
_OWNED_BY_MOD: dict[types.ModuleType, list[str]] = {}
for _mod in SUBMODULES:
    _owned: list[str] = []
    for _k, _v in _mod.__dict__.items():
        if _k.startswith("__") and _k.endswith("__"):
            continue
        if _k in _SKIP_EXPORTS or _k in SYMBOL_OWNERS:
            continue
        if isinstance(_v, types.ModuleType) and _k not in _KEEP_MODULES:
            continue
        SYMBOL_OWNERS[_k] = _mod
        _owned.append(_k)
    _OWNED_BY_MOD[_mod] = _owned

# Re-export split sibling helpers onto their logical parent submodules
for _parent, _child in (
    (_scopes_mod, _scope_ops_mod),
    (_steps_mod, _steps_dag_mod),
    (_memory_artifacts_mod, _reviews_mod),
    (_campaigns_audit_mod, _governance_mod),
):
    for _n in _OWNED_BY_MOD.get(_child, ()):
        setattr(_parent, _n, getattr(_child, _n))

# Default namespace so direct `_bus.*` imports work even before `bus.py` binds itself
_DEFAULT_NS = types.SimpleNamespace()
for _sym, _owner in SYMBOL_OWNERS.items():
    setattr(_DEFAULT_NS, _sym, getattr(_owner, _sym))
bus_ref._bind(_DEFAULT_NS)

# Explicit package-level re-exports for atomic JSON-blob mutators
scope_patch_loop_spec = _scopes_mod.scope_patch_loop_spec
step_patch_packet = _steps_mod.step_patch_packet


def install_bus_facade(facade_mod: types.ModuleType) -> None:
    """Upgrade ``facade_mod`` in-place into a monkeypatch-propagating facade."""
    mirrors: dict[str, tuple[types.ModuleType, ...]] = {}
    for sym, owner in SYMBOL_OWNERS.items():
        ms = tuple(m for m in SUBMODULES if m is not owner and sym in m.__dict__)
        if ms:
            mirrors[sym] = ms

    cls_ns: dict[str, Any] = {
        "_FACADE_OWNERS": SYMBOL_OWNERS,
        "_FACADE_MIRRORS": mirrors,
        "_FACADE_SUBMODULES": SUBMODULES,
        "_LIVE_SCALARS": LIVE_SCALARS,
    }
    for sym in LIVE_SCALARS:
        owner = SYMBOL_OWNERS.get(sym)
        if owner is not None:
            cls_ns[sym] = _LiveAttr(owner, sym, mirrors.get(sym, ()))

    def __setattr__(self: Any, name: str, value: Any) -> None:
        desc = getattr(type(self), name, None)
        if isinstance(desc, _LiveAttr):
            desc.__set__(self, value)
            return
        types.ModuleType.__setattr__(self, name, value)
        owner = SYMBOL_OWNERS.get(name)
        if owner is not None:
            setattr(owner, name, value)
        for m in mirrors.get(name, ()):
            setattr(m, name, value)

    def __delattr__(self: Any, name: str) -> None:
        owner = SYMBOL_OWNERS.get(name)
        if owner is not None and hasattr(owner, name):
            delattr(owner, name)
        for m in mirrors.get(name, ()):
            if hasattr(m, name):
                delattr(m, name)
        if name in self.__dict__:
            types.ModuleType.__delattr__(self, name)

    def __dir__(self: Any) -> list[str]:
        return sorted(set(self.__dict__.keys()) | set(SYMBOL_OWNERS.keys()))

    cls_ns["__setattr__"] = __setattr__
    cls_ns["__delattr__"] = __delattr__
    cls_ns["__dir__"] = __dir__

    facade_cls = type("_BusFacadeModule", (types.ModuleType,), cls_ns)
    for sym, owner in SYMBOL_OWNERS.items():
        if sym not in LIVE_SCALARS:
            facade_mod.__dict__[sym] = getattr(owner, sym)
    facade_mod.__class__ = facade_cls
    bus_ref._bind(facade_mod)

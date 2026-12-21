"""Backward-compatibility re-export shim for ``_runner.verify_contracts``."""

from __future__ import annotations

if __package__:
    from .verify_contracts import (
        BrainStorageMode,
        ParallelVerifyPlan,
        PrecomputedVerifyBundle,
        SyncLaunchOptions,
        __all__,
    )
else:
    from verify_contracts import (  # type: ignore[no-redef]
        BrainStorageMode,
        ParallelVerifyPlan,
        PrecomputedVerifyBundle,
        SyncLaunchOptions,
        __all__,
    )

"""Frozen v0.30 interface contracts shared by Pods A, B, C and D.

Stage 0 freezes these shapes so the four Stage-1 pods code in parallel with
zero signature drift. Treat every field name and default as an interface: add
helper methods only when they do not change the dataclass layout.
"""

from __future__ import annotations

import dataclasses
from typing import Literal

__all__ = [
    "BrainStorageMode",
    "PrecomputedVerifyBundle",
    "ParallelVerifyPlan",
    "SyncLaunchOptions",
]

#: Brain persistence class. ``ram_ephemeral`` keeps COMPASS/CHECKLIST/notes in
#: memory only; ``disk_durable`` materializes them to disk brain files.
BrainStorageMode = Literal["ram_ephemeral", "disk_durable"]


@dataclasses.dataclass(frozen=True)
class SyncLaunchOptions:
    """Options for synchronous in-tool ``hive_scope(action='launch', wait=True)``.

    ``timeout_s == 0`` means no timeout (repo-wide ``0 = unlimited`` rule).
    """

    wait: bool = True
    timeout_s: float = 0.0
    break_on_human_escalation: bool = True


@dataclasses.dataclass(frozen=True)
class ParallelVerifyPlan:
    """Plan for overlapping ``@maker || @spec_test_author`` at ``t = 0``."""

    enabled: bool = False
    spec_sources: tuple[str, ...] = ()
    spec_tester_step_id: int | None = None


@dataclasses.dataclass(frozen=True)
class PrecomputedVerifyBundle:
    """Deterministic Python pre-execution results handed to ``@verifier``.

    All fields are produced in Python (zero LLM tokens) before the verifier is
    woken, so the verifier audits a ready bundle in ``<= 3`` tool calls.
    """

    diff_stat: str = ""
    unified_diff: str = ""
    builder_test_cmd: str = ""
    builder_test_rc: int = -1
    builder_test_output: str = ""
    obligation_script_path: str = ""
    obligation_rc: int | None = None
    obligation_output: str = ""
    tamper_warnings: tuple[str, ...] = dataclasses.field(default_factory=tuple)

    @property
    def builder_tests_green(self) -> bool:
        return self.builder_test_rc == 0

    @property
    def obligation_green(self) -> bool:
        return self.obligation_rc == 0

    @property
    def has_obligation(self) -> bool:
        return bool(self.obligation_script_path)

    def failures(self) -> tuple[str, ...]:
        """Return human-readable failure reasons for pre-executed checks."""
        out: list[str] = []
        if self.builder_test_cmd and self.builder_test_rc != 0:
            out.append(f"builder tests failed (rc={self.builder_test_rc}): {self.builder_test_cmd}")
        if self.has_obligation and self.obligation_rc != 0:
            out.append(f"obligation probe failed (rc={self.obligation_rc}): {self.obligation_script_path}")
        out.extend(f"tamper: {w}" for w in self.tamper_warnings)
        return tuple(out)


# ── Stage-1 cross-pod seams (names are frozen; implementations live in pods) ──
#
# Pod B [[packages/plugin/_runner/parallel_verify.py]] exports; Pod A and Pod C
# import lazily (fail-safe when the module is absent during parallel builds):
#   plan_parallel_verify(conn, scope, steps) -> ParallelVerifyPlan
#   maybe_dispatch_spec_tester(ctx, conn, scope, scope_id, builders, plan=None)
#       -> dict | None                   # spawns the @spec_test_author lane at t=0
#   precompute_verify_bundle(conn, scope, scope_id, target_step, *,
#                            builders=None, spec_step=None)
#       -> PrecomputedVerifyBundle       # runs evidence_cmd + obligation probe + diff
#   bundle_to_packet_fields(bundle) -> dict[str, Any]          # JSON-safe
#   bundle_from_packet_fields(fields) -> PrecomputedVerifyBundle
#   render_verify_bundle(bundle) -> str                        # judge prompt section
#
# Step packet key carrying the bundle from Pod A's verifier dispatch to Pod C's
# work_packet judge composer and Pod B's packets/judge.py: "precomputed_verify_bundle".
#
# Pod A's launch path (`_tools/scope.py` -> `_runner/sync_baton.py`) accepts:
#   wait (bool, default True), detach (bool, default False), timeout_s (float,
#   default 0.0 where 0 = unlimited).  sync_baton exports:
#   run_scope_until_settled_or_blocked(ctx, conn, scope_id, *, options=None)
#       -> dict  # keys: ok, status in {closed, awaiting_human, paused, timeout,
#                #        error}, scope_id; closed adds completion_receipt,
#                #        changed_files, check_summary, diff_stat; awaiting_human
#                #        adds needs_you and next.
#
# Pod C brain storage seam (`_brain/layout.py`):
#   brain_storage_mode(scope, steps=None, *, force_disk=False) -> BrainStorageMode
#   ("ram_ephemeral" by default for single-wave, needs_coordinator=False scopes;
#    promotes to "disk_durable" on compaction/retry/coordinator/multi-wave).

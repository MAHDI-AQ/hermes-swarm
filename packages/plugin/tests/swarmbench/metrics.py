"""The four programme metrics, measured from real counters, and their hard targets.

Definitions are copied verbatim from ``docs/v26/AUTONOMIC-SWARM-PLAN.md`` "Quantitative
exit targets" so a target change is a one-line diff in one place:

1. wasted guard / retry turn ratio = ``(gate_blocks + rejected_hive_submits) / child_turns``
   — must stay ``< 2%`` (``0.02``);
2. false-positive human interrupt rate — ``needs_you`` or escape-latch blocks on
   non-ambiguous goals, including while the human edits unrelated files — must be ``0``;
3. cold-start time-to-first-worker-action — scope open to first builder tool call —
   ``< 10 s`` for ``P3`` and ``< 20 s`` for ``P5`` / ``P7``;
4. cross-session and post-prune survival — verdicts, cost rollups, summaries and diffs
   remain browsable from a later session after host session rows are pruned — ``100%``.

A scenario fails the bench when any metric misses its target. Nothing here is a
heuristic score: every field is either a counter the plugin itself produced or a
monotonic clock reading taken around a real call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

WASTED_RETRY_TARGET = 0.02
COLD_START_TARGET_S = {"P3": 10.0}
COLD_START_DEFAULT_S = 20.0
SURVIVAL_TARGET = 1.0

#: Metrics that a scenario may legitimately mark as "not part of this row" (e.g. a
#: knowledge scenario never opens a git lane). Absent metrics are never silently 0.
OPTIONAL_METRICS = ("cold_start",)


@dataclass
class Metrics:
    """One scenario's observed programme metrics."""

    profile: str = "P5"
    child_turns: int = 0
    gate_blocks: int = 0
    rejected_submits: int = 0
    false_positive_interrupts: int = 0
    cold_start_s: float = 0.0
    cross_session_survival: float = 0.0
    skipped: tuple[str, ...] = ()
    extras: dict[str, Any] = field(default_factory=dict)

    # -- derived -----------------------------------------------------------
    @property
    def wasted_ratio(self) -> float:
        if self.child_turns <= 0:
            return 0.0
        return (self.gate_blocks + self.rejected_submits) / float(self.child_turns)

    @property
    def interrupt_rate(self) -> float:
        """Fraction of child turns that raised a human interrupt (0 turns => 0)."""
        if self.child_turns <= 0:
            return 0.0 if self.false_positive_interrupts == 0 else 1.0
        rate = self.false_positive_interrupts / float(self.child_turns)
        return min(1.0, rate)

    @property
    def cold_start_target_s(self) -> float:
        return COLD_START_TARGET_S.get(self.profile.upper(), COLD_START_DEFAULT_S)

    # -- evaluation --------------------------------------------------------
    def violations(self) -> dict[str, str]:
        """metric key -> human readable miss. Empty dict means the scenario passed."""
        bad: dict[str, str] = {}
        if "wasted_retry" not in self.skipped and self.wasted_ratio >= WASTED_RETRY_TARGET:
            bad["wasted_retry"] = (
                f"wasted guard/retry ratio {self.wasted_ratio:.4f} >= {WASTED_RETRY_TARGET:.2%} "
                f"(gate_blocks={self.gate_blocks}, rejected_submits={self.rejected_submits}, "
                f"child_turns={self.child_turns})"
            )
        if "human_interrupts" not in self.skipped and self.false_positive_interrupts != 0:
            bad["human_interrupts"] = (
                f"{self.false_positive_interrupts} false-positive human interrupt(s) on a "
                "non-ambiguous goal (target 0)"
            )
        if "cold_start" not in self.skipped and self.cold_start_s > self.cold_start_target_s:
            bad["cold_start"] = (
                f"cold start {self.cold_start_s:.2f}s exceeds {self.cold_start_target_s:.0f}s "
                f"for {self.profile or 'unknown profile'}"
            )
        if "survival" not in self.skipped and self.cross_session_survival < SURVIVAL_TARGET:
            bad["survival"] = (
                f"cross-session survival {self.cross_session_survival:.0%} < "
                f"{SURVIVAL_TARGET:.0%} after close/prune"
            )
        return bad

    def as_dict(self) -> dict[str, Any]:
        """Flat, JSON-safe view written into every record (stable key order)."""
        return {
            "profile": self.profile,
            "wasted_guard_retry_ratio": round(self.wasted_ratio, 6),
            "wasted_guard_retry_target": WASTED_RETRY_TARGET,
            "gate_blocks": self.gate_blocks,
            "rejected_hive_submits": self.rejected_submits,
            "child_turns": self.child_turns,
            "false_positive_human_interrupts": self.false_positive_interrupts,
            "false_positive_human_interrupt_rate": round(self.interrupt_rate, 6),
            "false_positive_human_interrupt_target": 0.0,
            "cold_start_s": round(self.cold_start_s, 4),
            "cold_start_target_s": self.cold_start_target_s,
            "cross_session_survival": round(self.cross_session_survival, 6),
            "cross_session_survival_target": SURVIVAL_TARGET,
            "skipped_metrics": list(self.skipped),
            **({"extras": self.extras} if self.extras else {}),
        }

    def summary_line(self) -> str:
        return (
            f"{self.profile}: wasted={self.wasted_ratio:.2%} "
            f"interrupts={self.false_positive_interrupts} "
            f"cold_start={self.cold_start_s:.2f}s/{self.cold_start_target_s:.0f}s "
            f"survival={self.cross_session_survival:.0%}"
        )

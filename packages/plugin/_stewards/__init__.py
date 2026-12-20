"""Wave 28.16 — the Steward Guild: six ``@warden``-governed RSI specialists.

Off-critical-path Recursive Self-Improvement roles:

* :mod:`kaizen` — swarm-wise tuning + PROTEA backward fault locator
* :mod:`cartographer` — project-wise map / landmines / domain briefs
* :mod:`coach` — agents-wise ``[Fail vs. Fix]`` memory lessons
* :mod:`calibrator` — verification-wise rubric falsifiers (never weakens verdict/Tier-3/ASI06)
* :mod:`alchemist` — workflow & tool candidate staging
* :mod:`warden` — constitutional gatekeeper (canonicalization, compaction, ASI06, budget share)

:mod:`dispatcher` wakes only the Steward whose delta trigger fired after
``scope_close``; a clean one-try run spends zero tokens. :mod:`canary_ledger`
keeps every approved edit in 3-run canary probation and atomically restores
``before_snapshot`` on regression or ``/swarm undo``.
"""

from __future__ import annotations

from . import (
    alchemist,
    calibrator,
    canary_ledger,
    cartographer,
    coach,
    dispatcher,
    fault_locator,
    kaizen,
    warden,
)

STEWARDS = ("kaizen", "cartographer", "coach", "calibrator", "alchemist", "warden")

resolve_steward_path = canary_ledger.resolve_steward_path
observe_run_outcome = canary_ledger.observe_run_outcome
rollback_on_undo = canary_ledger.rollback_on_undo
load_coach_lessons_for_packet = coach.load_coach_lessons_for_packet
load_kaizen_hints_for_launch = kaizen.load_kaizen_hints_for_launch
hydrate_steward_event = dispatcher.hydrate_steward_event

__all__ = [
    "STEWARDS",
    "alchemist",
    "calibrator",
    "canary_ledger",
    "cartographer",
    "coach",
    "dispatcher",
    "fault_locator",
    "hydrate_steward_event",
    "kaizen",
    "load_coach_lessons_for_packet",
    "load_kaizen_hints_for_launch",
    "observe_run_outcome",
    "resolve_steward_path",
    "rollback_on_undo",
    "warden",
]

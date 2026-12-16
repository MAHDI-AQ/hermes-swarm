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

__all__ = [
    "STEWARDS",
    "alchemist",
    "calibrator",
    "canary_ledger",
    "cartographer",
    "coach",
    "dispatcher",
    "fault_locator",
    "kaizen",
    "warden",
]

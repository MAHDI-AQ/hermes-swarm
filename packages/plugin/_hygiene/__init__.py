"""Wave 28.15 — Anti-Entropy, Anti-Literalism & Memory Hygiene core.

Public submodules:

* :mod:`._hygiene.canonicalizer` — project-vocabulary typo canonicalization
* :mod:`._hygiene.horizon_filter` — EPHEMERAL_TURN / SCOPE_LOCAL / DURABLE_CANDIDATE
* :mod:`._hygiene.budget_compactor` — keyed slots, soft-target compaction, host quarantine
* :mod:`._hygiene.ref_fsck` — dead-path fsck & 45-day decay
* :mod:`._hygiene.repo_janitor` — close-time repo litter sweep & restore
* :mod:`._hygiene.health_doctor` — ``/swarm hygiene`` grade A-F with backups
"""

from __future__ import annotations

__all__ = [
    "budget_compactor",
    "canonicalizer",
    "health_doctor",
    "horizon_filter",
    "ref_fsck",
    "repo_janitor",
]

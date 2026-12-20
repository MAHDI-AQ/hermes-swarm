"""SwarmBench: a deterministic ten-scenario end-to-end harness for v26.0 Wave 4.

The suite runs entirely offline. Each scenario drives real plugin code paths (scope
lifecycle, guard hooks, oracles, shadow git, archive, board API) and records the four
programme metrics from ``docs/v26/AUTONOMIC-SWARM-PLAN.md``.

Entry points:

* ``python -m packages.plugin.tests.swarmbench.runner`` is not supported as a package;
  run ``python -m pytest packages/plugin/tests/swarmbench -q`` instead.
* ``SWARMBENCH_RECORD_DIR`` selects where the JSON records are written (default: a
  per-run directory under the system temp dir).
* ``SWARMBENCH_ONLY=1,4`` runs a subset by scenario number.
"""

from __future__ import annotations

__all__ = ["scenarios"]

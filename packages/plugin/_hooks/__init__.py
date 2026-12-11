"""Internal hooks and runtime-state subpackage for hermes-swarm."""

from __future__ import annotations

from . import activity, config, db_conn, db_queries, facade, logs, session_maps, state, telemetry_store

RUNTIME_SUBMODULES = (
    state,
    config,
    db_conn,
    session_maps,
    activity,
    db_queries,
    telemetry_store,
)

# OPS-02: every plugin record carries swarm_scope/swarm_session/swarm_swarm. The filter
# only adds attributes — the host still owns handlers, rotation, and redaction.
try:
    logs.install_correlation_filter()
except Exception:
    pass

__all__ = [
    "RUNTIME_SUBMODULES",
    "activity",
    "config",
    "db_conn",
    "db_queries",
    "facade",
    "logs",
    "session_maps",
    "state",
    "telemetry_store",
]

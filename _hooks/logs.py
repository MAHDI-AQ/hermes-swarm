"""Structured log correlation for hermes-swarm (OPS-02).

Every record emitted through a plugin logger carries ``swarm_session``,
``swarm_scope``, and ``swarm_swarm`` (root swarm id) attributes plus a
``swarm_correlation`` dict. A host formatter can therefore render
``%(swarm_scope)s`` and two concurrent rooms can be separated in ``gateway.log``
instead of being guessed apart from free-text messages and timestamps.

Binding rules:

* :func:`bind_scope` stores a binding in a :class:`~contextvars.ContextVar`
  (per task/turn) and in a process-wide registry; :func:`unbind` removes it.
* :func:`set_session_context` records the current session and fills the scope
  from the plugin's session map (``activity._session_coords_get``) when known.
* Background threads (watchdog, runners) have no context var of their own, so the
  filter falls back to the process-wide binding **only when exactly one binding
  is active**. A log line is never attributed to a guessed scope.

The filter only adds attributes: it never adds a handler or a formatter, so the
host keeps owning log growth and secret redaction.
"""

from __future__ import annotations

import logging
import threading
import uuid
from contextvars import ContextVar
from typing import Any

LOGGER_NAMES = ("hermes_swarm", "hermes-swarm")
# Module loggers the plugin creates directly (state.py, _bus/pool.py, _watchdog/state.py,
# _runner/state.py). Python does not inherit logger filters, so each name is tagged.
CHILD_LOGGER_NAMES = (
    "hermes_swarm.bus",
    "hermes_swarm.watchdog",
    "hermes_swarm.loop_driver",
    "hermes_swarm.dashboard",
)
FIELDS = ("swarm_session", "swarm_scope", "swarm_swarm")

_CORR: ContextVar[dict[str, str] | None] = ContextVar("hermes_swarm_log_correlation", default=None)
_ACTIVE: dict[str, dict[str, str]] = {}
_LOCK = threading.Lock()
_FILTER = None
_INSTALLED: set[str] = set()


def _clean(**values: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in values.items():
        text = str(value or "").strip()
        if text:
            out[key] = text
    return out


def _enrich(corr: dict[str, str]) -> dict[str, str]:
    """Fill ``swarm_scope``/``swarm_swarm`` from the session map when available."""
    session = corr.get("swarm_session", "")
    if not session or (corr.get("swarm_scope") and corr.get("swarm_swarm")):
        return corr
    try:
        from .activity import _session_coords_get  # local import: avoids an import cycle

        coords = _session_coords_get(session)
    except Exception:
        return corr
    if not coords:
        return corr
    swarm_id, scope_id = coords
    out = dict(corr)
    if swarm_id and not out.get("swarm_swarm"):
        out["swarm_swarm"] = str(swarm_id)
    if scope_id and not out.get("swarm_scope"):
        out["swarm_scope"] = str(scope_id)
    return out


def bind_scope(*, session_id: str = "", scope_id: str = "", swarm_id: str = "") -> str:
    """Bind a correlation tuple for the current context; returns an unbind token."""
    corr = _enrich(_clean(swarm_session=session_id, swarm_scope=scope_id, swarm_swarm=swarm_id))
    token = uuid.uuid4().hex
    _CORR.set(corr)
    with _LOCK:
        _ACTIVE[token] = corr
    return token


def unbind(token: str) -> None:
    with _LOCK:
        _ACTIVE.pop(str(token), None)
    _CORR.set(None)


def set_session_context(session_id: str) -> None:
    """Record the current session (and its known scope) in this execution context only.

    Uses ``contextvars.ContextVar`` strictly (no global ``_ACTIVE["session"]`` slot) so
    concurrent swarm background threads never misattribute logs to the last caller.
    """
    corr = dict(_CORR.get() or {})
    session = str(session_id or "").strip()
    if session:
        corr["swarm_session"] = session
    else:
        corr.pop("swarm_session", None)
    corr = _enrich(corr)
    _CORR.set(corr or None)


def get_correlation() -> dict[str, str]:
    """The binding in force for this context (empty when the plugin is dormant)."""
    corr = dict(_CORR.get() or {})
    if corr:
        return corr
    with _LOCK:
        if len(_ACTIVE) == 1:
            return dict(next(iter(_ACTIVE.values())))
    return {}


def clear() -> None:
    """Drop every binding (plugin unload / new session)."""
    _CORR.set(None)
    with _LOCK:
        _ACTIVE.clear()


def correlation_fields(**overrides: Any) -> dict[str, str]:
    """Build ``extra={...}`` for a log call, merged over the active binding."""
    corr = get_correlation()
    corr.update(_clean(**overrides))
    return corr


def _filter_instance() -> logging.Filter:
    global _FILTER
    if _FILTER is None:
        _FILTER = CorrelationFilter()
    return _FILTER


class CorrelationFilter(logging.Filter):
    """Attach the active swarm correlation to every record (never drops a record)."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - logging API
        try:
            corr = dict(_CORR.get() or {})
            if not corr:
                with _LOCK:
                    if len(_ACTIVE) == 1:
                        corr = dict(next(iter(_ACTIVE.values())))
            for key in FIELDS:
                current = getattr(record, key, "")
                if not current:
                    setattr(record, key, corr.get(key, ""))
            if not getattr(record, "swarm_correlation", None):
                record.swarm_correlation = {
                    key: getattr(record, key, "") for key in FIELDS if getattr(record, key, "")
                }
        except Exception:
            pass
        return True


def _targets() -> list[Any]:
    """Loggers and root handlers that must carry the filter.

    Logger filters are not inherited, and handler filters run for every record that
    reaches the handler, so the host's existing handlers are tagged too. Nothing is
    added to the handler list itself: growth and redaction stay host-owned.
    """
    targets: list[Any] = [logging.getLogger(name) for name in LOGGER_NAMES]
    targets += [logging.getLogger(name) for name in CHILD_LOGGER_NAMES]
    try:
        targets += list(logging.getLogger().handlers)
    except Exception:
        pass
    return targets


def install_correlation_filter() -> int:
    """Install the filter on plugin loggers and current root handlers.

    Idempotent, never raises, returns how many targets were newly tagged.
    """
    tagged = 0
    for target in _targets():
        try:
            if not any(isinstance(f, CorrelationFilter) for f in target.filters):
                target.addFilter(_filter_instance())
                tagged += 1
        except Exception:
            continue
    if tagged:
        _INSTALLED.add("targets")
    return tagged


def uninstall_correlation_filter() -> None:
    for target in _targets():
        try:
            while any(isinstance(f, CorrelationFilter) for f in target.filters):
                target.removeFilter(_filter_instance())
        except Exception:
            continue
    _INSTALLED.clear()
    clear()

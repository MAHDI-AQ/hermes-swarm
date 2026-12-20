"""Process-wide realtime pubsub hub, Desktop event bridge, and live member stream ring.

Thin facade: every symbol lives in a cohesive ``_hub/*`` submodule
(``sidecar``, ``core``, ``telemetry``, ``live_stream``) and is re-exported here
live, so bare (``import event_hub``) and package-relative
(``plugin.event_hub``) imports keep the historical namespace — including
``EVENT_HUB``, ``LIVE_MEMBER_STREAM``, the coalescing constants, and the
cross-process ``live_state.json`` sidecar helpers. ``monkeypatch.setattr`` on
this module propagates to the owning submodule (and any mirror copies), so the
bridge worker, stream store, and sidecar keep observing patched callables.
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__:
    from ._hub import install_hub_facade as _install_hub_facade
else:
    _plugin_dir = str(Path(__file__).resolve().parent)
    if _plugin_dir not in sys.path:
        sys.path.insert(0, _plugin_dir)
    from _hub import install_hub_facade as _install_hub_facade

_install_hub_facade(sys.modules[__name__])

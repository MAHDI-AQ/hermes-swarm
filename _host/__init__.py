"""Host-integration seam: the official Hermes plugin SDK, resolved once with fallbacks.

Wave 28.1A. ``sdk_compat`` owns every public-API symbol the plugin reaches for
(``hermes_yaml``, ``plugins.plugin_storage``, ``sqlite_support``, ``hermes_time``,
``agent.file_safety``, ``persistence_assembly``) so no other module carries a private-host
import or a hand-built ``state.db`` URI.
"""

from __future__ import annotations

__all__ = ["sdk_compat"]

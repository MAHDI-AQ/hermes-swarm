"""Hermes Swarm v1.0.0 — 100% hermes_sdk multi-agent orchestration plugin."""

from __future__ import annotations

from collections.abc import Callable

from hermes_sdk import Plugin, SetupContext

from . import (
    swarm_commands,
    swarm_config,
    swarm_hooks,
    swarm_prefix,
    swarm_store,
    swarm_tools,
)

plugin = Plugin()
plugin.include(swarm_tools.tools_group)
plugin.include(swarm_hooks.hooks_group)
plugin.include(swarm_commands.commands_group)
plugin.system_prompt_section(
    "hermes_swarm_protocol",
    swarm_prefix.STATIC_SWARM_SYSTEM_SECTION,
    max_chars=2400,
)
plugin.skill(
    "swarm",
    "skills/swarm/SKILL.md",
    description="Native multi-agent swarm planning, dispatch, dual workspace isolation, and structured yields.",
)


@plugin.setup
def _setup(ctx: SetupContext) -> Callable[[], None]:
    """Initialize profile-scoped SQLite storage and bounded run retention."""
    data_dir = ctx.services.data_dir
    store = swarm_store.get_store(ctx.services)
    cfg = swarm_config.load_config(ctx.services)
    store.prune_old_runs(cfg.max_stored_runs)

    def _cleanup() -> None:
        swarm_store.release_store(data_dir)

    return _cleanup


__all__ = ["plugin"]

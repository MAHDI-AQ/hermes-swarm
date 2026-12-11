"""Live activity/telemetry snapshot collection and telemetry mirroring into the sidecar."""
from __future__ import annotations

import os
import sys
from typing import Any


def _collect_inproc_activity_and_telemetry(root_swarm_id: str = "") -> tuple[int, dict[str, Any], dict[str, Any]]:
    """Best-effort snapshot of in-process LIVE_ACTIVITY and LIVE_TELEMETRY for sidecar mirroring."""
    live_rev = 0
    activity: dict[str, Any] = {}
    tele_sessions: dict[str, Any] = {}
    tele_scopes: dict[str, Any] = {}
    seen_mods: set[int] = set()
    rid = str(root_swarm_id or "").strip()
    for mod in list(sys.modules.values()):
        if mod is None or id(mod) in seen_mods:
            continue
        if not (
            getattr(mod, "PLUGIN_NAME", None) in ("hermes-swarm", "swarm-bus")
            or getattr(mod, "VERSION", None) is not None
        ):
            continue
        seen_mods.add(id(mod))
        act_fn = getattr(mod, "get_live_activity_snapshot", None)
        if callable(act_fn):
            try:
                res = act_fn()
                if isinstance(res, tuple) and len(res) == 2:
                    live_rev = max(live_rev, int(res[0] or 0))
                    if isinstance(res[1], dict):
                        for k, v in res[1].items():
                            if isinstance(v, dict):
                                activity[str(k)] = dict(v)
            except Exception:
                pass
        tele_fn = getattr(mod, "get_live_telemetry", None)
        if callable(tele_fn):
            try:
                try:
                    t_res = tele_fn(root_swarm_id=rid) if rid else tele_fn()
                except TypeError:
                    t_res = tele_fn()
                if isinstance(t_res, dict):
                    sc = t_res.get("scopes") or t_res.get("by_scope")
                    ss = t_res.get("sessions") or t_res.get("by_session")
                    if isinstance(sc, dict):
                        for k, v in sc.items():
                            if isinstance(v, dict):
                                tele_scopes[str(k)] = dict(v)
                    if isinstance(ss, dict):
                        for k, v in ss.items():
                            if isinstance(v, dict):
                                tele_sessions[str(k)] = dict(v)
            except Exception:
                pass
    return live_rev, activity, {"scopes": tele_scopes, "sessions": tele_sessions}


def mirror_live_telemetry_sidecar(
    bus_dir: str | os.PathLike[str],
    telemetry: dict[str, Any] | None = None,
    *,
    activity: dict[str, Any] | None = None,
    root_swarm_id: str = "",
    force: bool = False,
) -> bool:
    """Mirror active turns + live activity + telemetry into ``live_state.json`` (throttled >= 500ms)."""
    if not bus_dir:
        return False
    from . import live_stream as _live_stream_mod
    return _live_stream_mod.LIVE_MEMBER_STREAM.mirror_sidecar(
        bus_dir=bus_dir,
        telemetry=telemetry,
        activity=activity,
        root_swarm_id=root_swarm_id,
        force=force,
    )

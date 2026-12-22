"""Worker step spawner (spawn_step) coordinating worktree, packet & runner launch."""

from __future__ import annotations

import contextlib
import importlib
import inspect
import json
import os
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .state import (
    SubagentLaunchRequest,
    SubagentLifecycleError,
    _ROOT_OWNERS,
    _ROOT_OWNERS_LOCK,
    _bus,
    _db_for_scope_or_conn,
    _db_write,
    _event_owner_for_scope,
    _json_loads,
    _partition_owner_for_conn,
    _path_utils,
    _policies,
    _publish_lifecycle_event,
    disallowed_parent_mcp_toolsets,
    get_role_profile,
    is_coordinator_role,
    logger,
    resolve_child_toolsets,
    resolve_effective_write_policy,
    signal_board_event,
)
from .stream_callbacks import _attach_child_stream_callbacks
from .hermes_bridge import (
    _build_child_kwargs,
    _get_active_subagent_parent,
    _is_real_ai_agent,
    _lazy_hermes_attr,
    _parent_enabled_toolsets,
    _promote_direct_hive_tools,
    _resolve_live_parent_agent,
    _resolve_model_tier_spec,
    _resolve_reasoning_effort,
    _subagent_lifecycle_attr,
    _suppress_post_tool_call_hook,
    _with_parent_disabled_toolsets,
    apply_provider_switch_to_runner,
    bind_scope_owner,
    provider_switch_requires_rebuild,
    remember_scope_owner,
)
from .work_packet import (
    _dep_step_ids,
    _deps_satisfied_compat,
    _lane_scratch_dir,
    _load_depends_on_expr,
    _prebind_member_claims,
    _release_prebound_claims,
    _reopen_closing_scope,
    _sanitized_repo_text,
    _step_fetch,
    _update_step_packet,
    compile_work_packet,
)
from .worktrees_git import _remove_single_worktree, provision_worker_worktree, worktree_base_sha
from .worktrees_handback import bind_judge_workspace
from .cancel_steer import _ensure_watchdog_started
from .child_turn import _lane_conversation_id, _submit_persistent_child_turn, bind_seat_child_session
from . import proc_tree as _proc_tree


# ── Wave 28.4: 3-Tier File Brain launch wiring ────────────────────────────────
# Lazy, fail-safe adapter over ``_brain`` (sibling Wave 28.4 package). Helpers are
# stateless; Workers and Judges get a Tier-3 lease exposed via SWARM_LEASE_DIR.
_HELPER_ROLE_NAMES = frozenset(
    {"briefer", "chore", "toolsmith", "secretary", "refinery", "steward", "stewards", "helper"}
)
_BRAIN_SUBMODULES = ("", "layout", "lease_desk", "fold_up", "ledger")
_BRAIN_MODS_CACHE: dict[str, tuple[tuple[str, ...], list[Any]]] = {}


def _leaf_push_only(scope: Any, step: Any, profile: Any, packet: Any = None) -> bool:
    """Wave 29.2: True when this leaf maker should get push-only tools/prompt context."""
    try:
        pkg = str(__package__ or "").rpartition("._runner")[0]
        sch = _path_utils.load_sibling_module(
            pkg, "schemas", Path(__file__).resolve().parent.parent / "schemas.py"
        )
        pkt = packet if isinstance(packet, dict) else _json_loads((step or {}).get("work_packet_json"), {}) if isinstance(step, dict) else {}
        return bool(
            sch.is_leaf_push_only(
                scope,
                pkt if isinstance(pkt, dict) else {},
                getattr(profile, "name", "") or "",
                can_manage=bool(getattr(profile, "can_manage", False)),
                can_judge=bool(getattr(profile, "can_judge", False)),
            )
        )
    except Exception:
        return False


def _brain_reset_cache() -> None:
    _BRAIN_MODS_CACHE.clear()


def _brain_pkg_roots() -> list[str]:
    roots: list[str] = []
    pkg = str(__package__ or "")
    if pkg:
        root = pkg.rsplit(".", 1)[0] if "." in pkg else pkg
        roots.append(root)
    # Keep this plugin's own package root first so a ``plugin._brain`` loaded by a
    # different harness cannot shadow the sibling brain mounted on our package.
    for name in list(sys.modules.keys()):
        if "._brain" in name:
            root = name.split("._brain", 1)[0]
            if root and root not in roots:
                roots.append(root)
    for cand in ("hermes_swarm", "plugin", "packages.plugin"):
        if cand not in roots:
            roots.append(cand)
    return roots


def _brain_modules() -> list[Any]:
    for root in _brain_pkg_roots():
        loaded_key = tuple(
            sorted(n for n in sys.modules if n == f"{root}._brain" or n.startswith(f"{root}._brain."))
        )
        cached = _BRAIN_MODS_CACHE.get(root)
        if cached is not None and cached[0] == loaded_key:
            if cached[1]:
                return list(cached[1])
            continue
        found: list[Any] = []
        seen: set[int] = set()
        for sub in _BRAIN_SUBMODULES:
            mname = f"{root}._brain" + (f".{sub}" if sub else "")
            mod = sys.modules.get(mname)
            if mod is None:
                try:
                    mod = importlib.import_module(mname)
                except Exception:
                    mod = None
            if mod is not None and id(mod) not in seen:
                seen.add(id(mod))
                found.append(mod)
        _BRAIN_MODS_CACHE[root] = (loaded_key, found)
        if found:
            return found
    return []


def _brain_fn(*names: str) -> Any:
    for mod in _brain_modules():
        for name in names:
            fn = getattr(mod, name, None)
            if callable(fn):
                return fn
    return None


def _brain_invoke(fn: Any, candidates: dict[str, Any], positional_variants: tuple[tuple[Any, ...], ...] = ()) -> Any:
    if not callable(fn):
        return None
    try:
        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
            try:
                return fn(**candidates)
            except Exception:
                pass
        kw: dict[str, Any] = {}
        for p in params:
            if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY) and p.name in candidates:
                kw[p.name] = candidates[p.name]
        missing = [
            p
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
            and p.default is inspect.Parameter.empty
            and p.name not in kw
        ]
        if not missing:
            try:
                return fn(**kw)
            except Exception:
                pass
        kw_only = {p.name for p in params if p.kind == inspect.Parameter.KEYWORD_ONLY}
        for pos in positional_variants:
            try:
                return fn(*pos, **{k: v for k, v in kw.items() if k in kw_only})
            except Exception:
                continue
        if kw:
            try:
                return fn(**kw)
            except Exception:
                pass
    except Exception:
        pass
    for pos in positional_variants:
        try:
            return fn(*pos)
        except Exception:
            continue
    try:
        return fn(**candidates)
    except Exception:
        return None


def _brain_path(result: Any, keys: tuple[str, ...]) -> str:
    if isinstance(result, dict):
        for key in keys:
            val = result.get(key)
            if val:
                return str(val)
    elif isinstance(result, (str, os.PathLike)):
        return str(result)
    return ""


def _brain_role_tier(profile: Any, requested_role: str = "") -> str:
    name = str(getattr(profile, "name", profile) or "").strip().lower()
    req = str(requested_role or "").strip().lower()
    if (
        name in _HELPER_ROLE_NAMES
        or req in _HELPER_ROLE_NAMES
        or name.startswith("steward")
        or req.startswith("steward")
    ):
        return "helper"
    if bool(getattr(profile, "can_manage", False)) or name in ("coordinator", "lead") or req in ("coordinator", "lead"):
        return "coordinator"
    if bool(getattr(profile, "can_judge", False)) or req in ("verifier", "critic", "security", "breaker", "auditor"):
        return "judge"
    return "worker"


def _brain_dead_ends_from_packet(packet: Any) -> list[str]:
    if not isinstance(packet, dict):
        return []
    raw = packet.get("brain_ruled_out_dead_ends") or packet.get("ruled_out_dead_ends") or packet.get("dead_ends")
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def _brain_prepare_launch(
    conn: Any,
    scope: Any,
    scope_id: str,
    step: Any,
    profile: Any,
    *,
    lane_key: str,
    workstream: str,
    project_root: str,
    attempt: int,
    allowed_paths: list[str] | None = None,
    packet: dict[str, Any] | None = None,
    fold_previous: bool = True,
    requested_role: str = "",
) -> dict[str, Any]:
    """Create project brain + Tier-3 lease (Workers/Judges only) and return paths/env/updates."""
    info: dict[str, Any] = {
        "available": False,
        "tier": _brain_role_tier(profile, requested_role),
        "project_dir": "",
        "mission_dir": "",
        "workstream_dir": "",
        "lease_dir": "",
        "dead_ends": _brain_dead_ends_from_packet(packet),
        "packet_updates": {},
        "env": {},
    }
    mods = _brain_modules()
    if not mods:
        return info
    info["available"] = True
    root = str(project_root or "").strip()
    scope_row = scope if isinstance(scope, dict) else {}
    vision_anchor = None
    raw_va = scope_row.get("vision_anchor_json")
    if isinstance(raw_va, str) and raw_va.strip():
        with contextlib.suppress(Exception):
            vision_anchor = json.loads(raw_va)
    if vision_anchor is None:
        vision_anchor = scope_row.get("vision_anchor")
    project_dir = ""
    if root:
        scope_lp = _json_loads(scope_row.get("loop_spec_json"), {})
        if not isinstance(scope_lp, dict):
            scope_lp = {}
        goal_txt = vision_anchor.get("goal") if isinstance(vision_anchor, dict) else vision_anchor
        droot = str(scope_lp.get("deliverable_root") or "").strip()
        if not droot:
            rdel_fn = _brain_fn("resolve_deliverable_root")
            if callable(rdel_fn):
                with contextlib.suppress(Exception):
                    droot = str(rdel_fn(root, goal=str(goal_txt or ""), allow_missing=True) or "")
        ensure_fn = _brain_fn("ensure_project_brain", "ensure_brain", "ensure_project")
        ensure_res = _brain_invoke(
            ensure_fn,
            {
                "project_root": root,
                "project_root_or_space": root,
                "root": root,
                "project": root,
                "deliverable_root": droot if droot and droot != root else None,
                "scope_id": scope_id,
                "scope": scope_row,
                "conn": conn,
                "primary_session": str(scope_row.get("owner_session") or ""),
                "vision_anchor": vision_anchor,
                "goal": goal_txt,
            },
            ((root,), (root, scope_id)),
        )
        project_dir = _brain_path(ensure_res, ("project_dir", "brain_dir", "project_brain_dir", "path", "root"))
        if not project_dir:
            _bdir_fn = _brain_fn("brain_dir")
            if callable(_bdir_fn):
                with contextlib.suppress(Exception):
                    project_dir = str(_bdir_fn(droot if droot and os.path.isdir(droot) else root, scope_id=scope_id))
        if not project_dir:
            _rsw_fn = _brain_fn("resolve_swarm_dir")
            if callable(_rsw_fn):
                with contextlib.suppress(Exception):
                    project_dir = os.path.join(str(_rsw_fn(root, scope_id=scope_id)), "brain")
        if not project_dir:
            if os.path.exists(os.path.join(root, ".swarm")):
                project_dir = os.path.join(root, ".swarm", "brain")
            else:
                _env_h = str(os.environ.get("HERMES_HOME") or "").strip()
                _home = Path(_env_h).expanduser() if _env_h else Path.home() / ".hermes"
                _seg = str(scope_id or "").strip()
                if _seg:
                    project_dir = str(_home / "plugin-data" / "hermes-swarm" / "state" / "scopes" / _seg / "brain")
                else:
                    project_dir = str(_home / "plugin-data" / "hermes-swarm" / "state" / "projects" / "default" / "brain")
        _in_repo_brain = False
        with contextlib.suppress(Exception):
            _in_repo_brain = os.path.normcase(os.path.abspath(project_dir)).startswith(
                os.path.normcase(os.path.abspath(os.path.join(root, ".swarm")))
            )
        if ensure_fn is not None and _in_repo_brain and root and os.path.isdir(os.path.join(root, ".git")):
            with contextlib.suppress(Exception):
                _git_info = os.path.join(root, ".git", "info")
                if os.path.isdir(_git_info):
                    _excl = os.path.join(_git_info, "exclude")
                    _txt = ""
                    if os.path.isfile(_excl):
                        with open(_excl, "r", encoding="utf-8", errors="replace") as _fh:
                            _txt = _fh.read()
                    if ".swarm/brain/" not in _txt.splitlines():
                        _prefix = "" if (not _txt or _txt.endswith("\n")) else "\n"
                        with open(_excl, "a", encoding="utf-8") as _fh:
                            _fh.write(_prefix + ".swarm/brain/\n")
    info["project_dir"] = project_dir
    mission_fn = _brain_fn("mission_root", "mission_dir", "mission_path")
    mission_res = _brain_invoke(mission_fn, {"bus_root": None, "scope_id": scope_id, "scope": scope_id}, ((scope_id,),))
    mission_dir = _brain_path(mission_res, ("mission_root", "mission_dir", "path", "dir"))
    info["mission_dir"] = mission_dir
    ws_dir = ""
    if workstream:
        ws_fn = _brain_fn("workstream_dir", "workstream_path", "ws_dir")
        ws_res = _brain_invoke(
            ws_fn,
            {
                "bus_root": None,
                "scope_id": scope_id,
                "scope": scope_id,
                "workstream": workstream,
                "ws": workstream,
                "ws_slug": workstream,
                "slug": workstream,
            },
            ((None, scope_id, workstream), (scope_id, workstream), (workstream,)),
        )
        ws_dir = _brain_path(ws_res, ("workstream_dir", "ws_dir", "path", "dir"))
    info["workstream_dir"] = ws_dir

    tier = info["tier"]
    if tier in ("worker", "judge"):
        step_id = int(step.get("step_id") or 0) if isinstance(step, dict) else 0
        packet_d = packet if isinstance(packet, dict) else {}
        role_name = str(profile.name or "worker")
        dead_ends = info["dead_ends"]
        # Attempt 2+: fold any lingering Attempt-1 lease first (replaced on retry).
        if attempt >= 2 and fold_previous:
            fold_fn = _brain_fn("fold_up_lease", "fold_lease", "fold_up")
            if fold_fn is not None:
                prev_res = _brain_invoke(
                    fold_fn,
                    {
                        "conn": conn,
                        "scope_id": scope_id,
                        "scope": scope_id,
                        "step_id": step_id,
                        "step": step_id,
                        "role": role_name,
                        "role_profile": role_name,
                        "role_name": str(step.get("lane_key") or lane_key or role_name),
                        "lane_key": lane_key,
                        "workstream": workstream,
                        "ws_slug": workstream,
                        "project_root": root,
                        "attempt": max(1, attempt - 1),
                        "previous_attempt": max(1, attempt - 1),
                        "reason": "replaced",
                        "outcome": "replaced",
                        "status": "replaced",
                        "delete": True,
                        "remove": True,
                    },
                    ((scope_id, step_id, role_name), (conn, scope_id, step_id, role_name)),
                )
                if isinstance(prev_res, dict):
                    raw_dead = prev_res.get("ruled_out_dead_ends") or prev_res.get("dead_ends") or prev_res.get("negative_knowledge")
                    if isinstance(raw_dead, (list, tuple)):
                        for item in raw_dead:
                            text = str(item).strip()
                            if text and text not in dead_ends:
                                dead_ends.append(text)
                    elif isinstance(raw_dead, str) and raw_dead.strip() and raw_dead.strip() not in dead_ends:
                        dead_ends.append(raw_dead.strip())
        info["dead_ends"] = dead_ends
        objective = str(packet_d.get("objective") or packet_d.get("brief") or (step.get("name") if isinstance(step, dict) else "") or "").strip()
        compass = {
            "seat": f"@{lane_key} ({role_name})",
            "workstream": workstream,
            "objective": objective,
            "allowed_paths": list(allowed_paths or []),
            "out_of_scope": str(packet_d.get("out_of_scope") or ""),
            "reporting_line": str(packet_d.get("reports_to") or ("@lead" if workstream else "@coordinator")),
            "ruled_out_dead_ends": list(dead_ends),
        }
        lease_fn = _brain_fn("create_lease", "ensure_lease", "open_lease", "provision_lease")
        lease_res = _brain_invoke(
            lease_fn,
            {
                "conn": conn,
                "bus_root": None,
                "scope_id": scope_id,
                "scope": scope_id,
                "scope_row": scope_row,
                "step_id": step_id,
                "step": step_id,
                "role": role_name,
                "role_profile": role_name,
                "role_name": lane_key or role_name,
                "lane_key": lane_key,
                "workstream": workstream,
                "ws_slug": workstream,
                "workstream_dir": ws_dir,
                "mission_dir": mission_dir,
                "mission_root": mission_dir,
                "project_root": root,
                "project_root_or_space": root,
                "project_dir": project_dir,
                "attempt": attempt,
                "objective": objective,
                "compass": compass,
                "allowed_paths": list(allowed_paths or []),
                "paths": list(allowed_paths or []),
                "outside_scope": [str(packet_d.get("out_of_scope"))] if str(packet_d.get("out_of_scope") or "").strip() else [],
                "reporting_line": str(packet_d.get("reports_to") or ("@lead" if workstream else "@coordinator")),
                "remote_target": str(packet_d.get("remote_target") or packet_d.get("ssh_target") or ""),
                "north_star_slice": str(packet_d.get("north_star") or ""),
                "ruled_out_dead_ends": list(dead_ends),
                "dead_ends": list(dead_ends),
                "notes": "",
                "role_tier": tier,
            },
            (
                (None, scope_id, step_id, role_name),
                (scope_id, step_id, role_name),
                (scope_id, step_id, role_name, lane_key),
                (root, scope_id, step_id, role_name),
                (conn, scope_id, step_id, role_name),
            ),
        )
        lease_dir = _brain_path(lease_res, ("lease_dir", "lease_path", "dir", "path"))
        if not lease_dir:
            ldir_fn = _brain_fn("lease_dir", "lease_path", "lease_folder")
            ldir_res = _brain_invoke(
                ldir_fn,
                {
                    "bus_root": None,
                    "scope_id": scope_id,
                    "scope": scope_id,
                    "step_id": step_id,
                    "step": step_id,
                    "role": role_name,
                    "role_profile": role_name,
                    "role_name": lane_key or role_name,
                    "workstream": workstream,
                },
                ((None, scope_id, step_id, role_name), (scope_id, step_id, role_name)),
            )
            lease_dir = _brain_path(ldir_res, ("lease_dir", "lease_path", "dir", "path"))
        info["lease_dir"] = lease_dir
        if lease_dir:
            info["env"]["SWARM_LEASE_DIR"] = lease_dir
            if isinstance(lease_res, dict) and not lease_res.get("compass_path"):
                compass_path = os.path.join(lease_dir, "COMPASS.md")
                if dead_ends and os.path.isfile(compass_path):
                    # COMPASS created by a brain that ignored dead ends: append the Attempt-N block.
                    with contextlib.suppress(Exception):
                        with open(compass_path, "r", encoding="utf-8", errors="replace") as fh:
                            existing = fh.read()
                        if "Ruled-Out Dead Ends" not in existing:
                            block = "\n\n## Ruled-Out Dead Ends (previous attempt — do not repeat)\n" + "\n".join(f"- {d}" for d in dead_ends) + "\n"
                            with open(compass_path, "a", encoding="utf-8") as fh:
                                fh.write(block)
    updates: dict[str, Any] = {}
    if info["project_dir"]:
        updates["brain_project_dir"] = info["project_dir"]
    if info["mission_dir"]:
        updates["brain_mission_dir"] = info["mission_dir"]
    if info["workstream_dir"]:
        updates["brain_workstream_dir"] = info["workstream_dir"]
    if info["lease_dir"]:
        updates["brain_lease_dir"] = info["lease_dir"]
        updates["lease_dir"] = info["lease_dir"]
    if info["tier"]:
        updates["brain_seat_tier"] = info["tier"]
    if requested_role:
        updates["brain_requested_role"] = str(requested_role).strip()
    if info["dead_ends"]:
        updates["brain_ruled_out_dead_ends"] = list(info["dead_ends"])
    info["packet_updates"] = updates
    return info


def _is_homeless_home(raw_path: str | os.PathLike[str] | None) -> bool:
    """True when *raw_path* is empty, ``$HOME``, ``$HERMES_HOME[/workspace]``, temp root, or ``/``."""
    raw = str(raw_path or "").strip()
    if not raw:
        return True
    try:
        p = Path(raw).expanduser()
        norm = os.path.normcase(os.path.realpath(str(p)))
        lex = os.path.normcase(os.path.abspath(str(p)))
    except Exception:
        return True
    if norm == os.path.normcase(Path(norm).anchor) or lex == os.path.normcase(Path(lex).anchor):
        return True
    if norm in ("/", "\\") or lex in ("/", "\\"):
        return True
    hh_env = str(os.environ.get("HERMES_HOME") or "").strip()
    hh = Path(hh_env).expanduser() if hh_env else (Path.home() / ".hermes")
    cands: list[Path] = [Path.home(), hh, hh / "workspace", Path("/")]
    for raw_t in (
        tempfile.gettempdir(),
        os.environ.get("TEMP"),
        os.environ.get("TMP"),
        os.environ.get("TMPDIR"),
        "/tmp",
        "/var/tmp",
    ):
        ts = str(raw_t or "").strip()
        if ts:
            cands.append(Path(ts))
    homeless: set[str] = set()
    for c in cands:
        with contextlib.suppress(Exception):
            homeless.add(os.path.normcase(os.path.realpath(str(c))))
            homeless.add(os.path.normcase(os.path.abspath(str(c))))
    return norm in homeless or lex in homeless


def _scope_is_ram_ephemeral(
    conn: Any,
    scope_id: str,
    scope: Any,
    step: Any,
    packet: Any,
    *,
    attempt: int = 1,
) -> bool:
    """True when the scope uses RAM-first brain storage (skip disk leases and COMPASS suffix)."""
    if attempt >= 2:
        return False
    pkt = packet if isinstance(packet, dict) else {}
    if bool(pkt.get("force_disk") or pkt.get("braindump_disk")):
        return False
    resolve_fn = _brain_fn("resolve_scope_storage_mode")
    if not callable(resolve_fn):
        return False
    try:
        mode = resolve_fn(scope_id, conn=conn, force_disk=False)
        return str(mode or "").strip().lower() == "ram_ephemeral"
    except Exception:
        return False


def _brain_packet_suffix(info: Any) -> str:
    if not isinstance(info, dict) or not info.get("available") or info.get("ram_ephemeral"):
        return ""
    lines = ["Brain & lease:"]
    if info.get("project_dir"):
        lines.append(f"- Project brain: {info['project_dir']}")
    if info.get("mission_dir"):
        lines.append(f"- Mission desk: {info['mission_dir']}")
    if info.get("workstream_dir"):
        lines.append(f"- Workstream desk: {info['workstream_dir']}")
    if info.get("lease_dir"):
        lines.append(
            f"- Lease dir ($SWARM_LEASE_DIR): {info['lease_dir']} "
            "(COMPASS.md, CHECKLIST.json, NOTES.md, raw_logs/)"
        )
    dead = info.get("dead_ends") or []
    if dead:
        lines.append("Ruled-Out Dead Ends (from previous attempt — do not repeat):")
        lines.extend(f"- {d}" for d in dead[:12])
    return "\n".join(lines) if len(lines) > 1 else ""


def _load_tools_common() -> Any:
    """Resolve ``_tools/common.py`` lazily (the multimodal block builder lives there)."""
    pkg = (__package__ or "").rpartition(".")[0]
    for name in (f"{pkg}._tools.common" if pkg else "", "hermes_swarm._tools.common", "_tools.common"):
        if not name:
            continue
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


def _image_launch_blocks(paths: Any, profile: Any, toolsets: Any) -> list[dict[str, Any]]:
    """TOOL-05: inline image blocks for a vision-capable lane (empty when unsupported)."""
    if not paths:
        return []
    if not any(str(t).strip().lower() == "vision" for t in (toolsets or ())):
        return []
    mod = _load_tools_common()
    fn = getattr(mod, "image_handoff_blocks", None) if mod is not None else None
    if not callable(fn):
        return []
    try:
        res = fn(paths, profile=profile)
    except Exception:
        return []
    return list(res.get("images") or []) if isinstance(res, dict) else []


def _spawn_runaway_limits(ctx: Any) -> dict[str, int]:
    """MOD-06: resolve the launch's token/turn ceilings (never raises)."""
    fn = getattr(_policies, "resolve_runaway_limits", None)
    if callable(fn):
        try:
            return dict(fn(ctx=ctx) or {})
        except Exception as exc:
            logger.debug("resolve_runaway_limits failed: %s", exc)
    return {}


def _mcp_toolset_name(name: Any) -> bool:
    fn = getattr(_policies, "is_mcp_toolset", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            return bool(fn(name))
    return str(name or "").strip().lower().startswith(("mcp-", "mcp__", "mcp."))


def _toolsets_report(
    toolsets: Any,
    parent_enabled: Any,
    profile: Any,
    explicit_toolsets: Any,
) -> dict[str, list[str]]:
    """TOOL-01/TOOL-08: what MCP reach came along and what was dropped, for the spawn report."""
    inherited = [str(t) for t in (toolsets or ()) if _mcp_toolset_name(t)]
    dropped: list[str] = []
    fn = getattr(_policies, "dropped_parent_toolsets", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            dropped = [str(t) for t in (fn(profile, parent_enabled, explicit_toolsets=explicit_toolsets) or ())]
    return {"inherited_mcp": inherited, "dropped_toolsets": dropped}


_PREWARM_LOCK = threading.Lock()
_PREWARM_CAP = 64
_PREWARM_THREADS: dict[str, threading.Thread] = {}
_PREWARM_CANCEL: dict[str, threading.Event] = {}


def _prune_prewarm_locked() -> None:
    """Drop completed background prewarm entries while holding ``_PREWARM_LOCK``."""
    dead = [sid for sid, th in _PREWARM_THREADS.items() if not th.is_alive()]
    for sid in dead:
        _PREWARM_THREADS.pop(sid, None)
        _PREWARM_CANCEL.pop(sid, None)
    # Also prune orphan cancel events with no live thread.
    for sid in [k for k in _PREWARM_CANCEL if k not in _PREWARM_THREADS]:
        _PREWARM_CANCEL.pop(sid, None)
    while len(_PREWARM_THREADS) > _PREWARM_CAP:
        oldest = next(iter(_PREWARM_THREADS))
        _PREWARM_THREADS.pop(oldest, None)
        _PREWARM_CANCEL.pop(oldest, None)


def cancel_prewarm_for_scope(scope_id: str) -> bool:
    """Signal any in-flight background worktree prewarm for *scope_id* to abort (LEAK-04)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return False
    with _PREWARM_LOCK:
        ev = _PREWARM_CANCEL.get(sid)
        if ev is not None:
            ev.set()
            return True
    return False


def _prewarm_enabled(ctx: Any) -> bool:
    raw = str(os.environ.get("HERMES_SWARM_WORKTREE_PREWARM") or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    return _driver_flag(ctx, "worktree_prewarm", True)


def _driver_flag(ctx: Any, key: str, default: bool) -> bool:
    if ctx is not None and hasattr(ctx, "get_config"):
        for k in (key, f"swarm_{key}"):
            with contextlib.suppress(Exception):
                val = ctx.get_config(k)
                if val is not None:
                    return bool(val)
    fn = getattr(_policies, "_runtime_cfg_flag", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            return bool(fn(ctx, key, default))
    return bool(default)


def prewarm_next_worktree(
    ctx: Any,
    conn: Any,
    scope_id: str,
    scope: dict[str, Any],
    *,
    project_root: str,
    bus_root: str,
    current_lane: str = "",
) -> str:
    """FRIC-08: provision ONE upcoming lane worktree in the background while this launch runs.

    Git worktree creation plus dependency hydration is the slowest part of a wave's first lane.
    Pre-warming the next pending worktree-isolated lane means its real spawn finds an existing
    directory and reuses it (``provision_worker_worktree`` is deterministic per lane), so a wave
    starts seconds sooner. One in-flight prewarm per scope; never raises, never blocks the caller.
    """
    if not project_root or not bus_root or not conn or not scope_id:
        return ""
    if not _prewarm_enabled(ctx):
        return ""
    lane = ""
    lane_paths: list[str] = []
    try:
        rows = conn.execute(
            "SELECT step_id, name, lane_key, work_packet_json, git_base_sha FROM steps "
            "WHERE scope_id = ? AND status = 'pending' ORDER BY step_id ASC LIMIT 12",
            (scope_id,),
        ).fetchall()
    except Exception:
        return ""
    for raw in rows:
        row = dict(raw)
        cand_lane = str(row.get("lane_key") or row.get("name") or "").strip()
        if not cand_lane or cand_lane.lower() == str(current_lane or "").strip().lower():
            continue
        pkt = _json_loads(row.get("work_packet_json"), {})
        if str(pkt.get("worktree_path") or "").strip():
            continue
        if str(pkt.get("isolation") or pkt.get("isolation_mode") or "").strip().lower() not in ("worktree", "auto", ""):
            continue
        if bool(pkt.get("read_only")):
            continue
        lane = cand_lane
        # PROJ-09: the lane's declared paths let an umbrella folder resolve to the nested
        # repository the lane actually writes, so prewarm provisions the same tree the spawn will
        # reuse instead of guessing (or refusing on the ambiguous umbrella).
        lane_paths = [str(p) for p in (pkt.get("allowed_paths") or pkt.get("review_paths") or []) if str(p).strip()]
        break
    if not lane:
        return ""
    with _PREWARM_LOCK:
        _prune_prewarm_locked()
        running = _PREWARM_THREADS.get(scope_id)
        if running is not None and running.is_alive():
            return ""
        cancel_ev = threading.Event()
        _PREWARM_CANCEL[scope_id] = cancel_ev
        thread_ref: list[threading.Thread] = []

        def _run() -> None:
            try:
                if cancel_ev.is_set():
                    return
                with contextlib.suppress(Exception):
                    # conn is deliberately not forwarded: this thread owns no connection and SQLite
                    # connections are thread-bound. Git refs are the durable record of the tree.
                    # SILENT-06: the next lane branches from the base *it* recorded when one exists.
                    pre_kw: dict[str, Any] = {
                        "lane_paths": lane_paths,
                        "step_id": int(row.get("step_id") or 0),
                    }
                    pre_base = worktree_base_sha(
                        project_root,
                        pkt.get("base_sha"),
                        row.get("git_base_sha"),
                    )
                    if pre_base:
                        pre_kw["base_sha"] = pre_base
                    if cancel_ev.is_set():
                        return
                    provision_worker_worktree(project_root, bus_root, scope_id, lane, **pre_kw)
            finally:
                with _PREWARM_LOCK:
                    cur = _PREWARM_THREADS.get(scope_id)
                    if thread_ref and cur is thread_ref[0]:
                        _PREWARM_THREADS.pop(scope_id, None)
                    if _PREWARM_CANCEL.get(scope_id) is cancel_ev:
                        _PREWARM_CANCEL.pop(scope_id, None)

        thread = threading.Thread(
            target=_run,
            name=f"swarm-prewarm-{scope_id}-{lane}"[:60],
            daemon=True,
        )
        thread_ref.append(thread)
        _PREWARM_THREADS[scope_id] = thread
        thread.start()
    return lane


def wait_for_prewarm(scope_id: str, timeout: float = 30.0) -> bool:
    """Join one scope's prewarm thread (tests/diagnostics); True when it finished in time."""
    with _PREWARM_LOCK:
        thread = _PREWARM_THREADS.get(scope_id)
    if thread is None:
        return True
    thread.join(timeout=max(0.01, float(timeout)))
    return not thread.is_alive()


def _stored_child_session_for_subagent(subagent_id: str, hints: tuple[str, ...] | list[str] = ()) -> str:
    """Best-effort lookup of the host's real child session id for a launched subagent."""
    sub_id = str(subagent_id or "").strip()
    if not sub_id:
        return ""
    try:
        from . import host_adapter as _host

        sp = _host.host_adapter().session_persistence
        open_persistence = sp.open_persistence()
        profile_scope = sp.profile_scope()
        stored_child_session = sp.symbol("agent.subagents.sessions", "stored_child_session")
        if not (callable(open_persistence) and callable(profile_scope) and callable(stored_child_session)):
            return ""

        clean_hints = [str(h) for h in (hints or ()) if str(h or "").strip()]
        store = open_persistence(profile_scope())
        try:
            resolved = stored_child_session(store, sub_id, clean_hints)
            return str(resolved or "").strip()
        finally:
            close_fn = getattr(store, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
    except Exception:
        return ""


def _bind_launched_child(
    conn: Any,
    *,
    scope_id: str,
    root_swarm_id: str,
    placeholder_session: str,
    child_session_id: str,
    subagent_id: str,
    role_profile: str,
    parent_session: str = "",
) -> str:
    """Bind a just-launched seat's real child session id to the placeholder roster row."""
    sid = str(child_session_id or "").strip()
    if not sid and subagent_id:
        sid = _stored_child_session_for_subagent(
            subagent_id, (parent_session, root_swarm_id, placeholder_session)
        )
    if not sid or not placeholder_session:
        return sid
    try:
        bind_seat_child_session(
            conn,
            scope_id,
            placeholder_session,
            sid,
            root_swarm_id=root_swarm_id,
            role_profile=role_profile,
            subagent_id=subagent_id,
        )
        if conn is not None:
            try:
                conn.execute(
                    "UPDATE steps SET child_session=? WHERE scope_id=? AND child_session=?",
                    (sid, scope_id, placeholder_session),
                )
                conn.commit()
            except Exception:
                pass
        return sid
    except Exception as exc:
        logger.debug("launched child session bind skipped (%s / %s): %s", scope_id, placeholder_session, exc)
        return ""


def spawn_step(ctx: Any, conn: Any, scope_id: str, step_id: int, **overrides: Any) -> dict:
    """Validate budget & dependencies, pre-bind claims, compile packet, and launch step."""
    scope = _bus.scope_get(conn, scope_id)
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found"}
    if scope.get("state") == "closed" or scope.get("closed_ts"):
        return {"ok": False, "error": f"scope {scope_id!r} is closed"}
    if scope.get("state") == "closing":
        _reopen_closing_scope(conn, scope_id)

    step = _step_fetch(conn, scope_id, step_id)
    if not step:
        return {"ok": False, "error": f"step {step_id} not found in scope {scope_id!r}"}

    packet_pre = _json_loads(step.get("work_packet_json"), {})
    orig_step_role = str(step.get("role_profile") or "").strip().lower()
    req_role_name = str(overrides.get("role_profile") or step.get("role_profile") or "coder")
    profile = get_role_profile(req_role_name)
    req_lane_key = str(
        overrides.get("lane_key")
        or step.get("lane_key")
        or packet_pre.get("lane_key")
        or step.get("name")
        or profile.name
    )

    prev_cs = str(step.get("child_session") or "").strip()
    prev_m = _bus.member_row(conn, scope_id, prev_cs) if prev_cs else None
    st_status = str(step.get("status") or "").strip().lower()

    if st_status in ("done", "skipped"):
        return {
            "ok": False,
            "error": f"Task @{req_lane_key} has already finished ({st_status}); pick a distinct name for follow-up work.",
        }
    if (
        st_status == "active"
        and (
            overrides.get("explicit_step_id")
            or (prev_cs and prev_m is not None and str(prev_m.get("state") or "") != "retired")
        )
    ):
        holder_lbl = (prev_m.get("role_name") or prev_cs) if prev_m else (prev_cs or "active teammate")
        return {
            "ok": False,
            "error": (
                f"@{req_lane_key} is already active (assigned to @{holder_lbl}); "
                "message them via hive_post or pick a distinct name."
            ),
        }
    if orig_step_role and is_coordinator_role(orig_step_role) != is_coordinator_role(profile.name):
        return {
            "ok": False,
            "error": (
                f"@{req_lane_key} already exists with role {orig_step_role!r}, incompatible with {profile.name!r}; "
                "choose a distinct name."
            ),
        }
    if st_status == "waiting" and overrides.get("explicit_step_id") and orig_step_role and orig_step_role != profile.name.lower():
        return {
            "ok": False,
            "error": (
                f"@{req_lane_key} is paused with role {orig_step_role!r}, incompatible with {profile.name!r}; "
                "choose a distinct name."
            ),
        }
    active_lane_conflict = conn.execute(
        "SELECT step_id, child_session FROM steps "
        "WHERE scope_id = ? AND step_id != ? AND LOWER(lane_key) = LOWER(?) AND status = 'active' "
        "LIMIT 1",
        (scope_id, int(step_id), req_lane_key),
    ).fetchone()
    if active_lane_conflict is not None:
        return {
            "ok": False,
            "error": f"@{req_lane_key} is already active in this team; message them via hive_post or choose a distinct name.",
        }
    if (
        overrides.get("explicit_step_id")
        and prev_cs
        and prev_m is not None
        and str(prev_m.get("state") or "") != "retired"
        and (
            str(prev_m.get("role_name") or "").strip().lower() not in ("", req_lane_key.lower())
            or str(prev_m.get("role_profile") or orig_step_role or "").strip().lower() not in ("", profile.name.lower())
        )
    ):
        return {
            "ok": False,
            "error": (
                f"@{req_lane_key} is already assigned to @{prev_m.get('role_name') or prev_cs}; "
                "choose a distinct name."
            ),
        }

    # Clear stale prior assignee before Find-or-Spawn/claim binding (fixes retired/pending/failed step respawn)
    if prev_cs:
        if prev_m is None or str(prev_m.get("state") or "") == "retired" or st_status in ("pending", "failed", "blocked"):
            clear_fn = getattr(_bus, "step_clear_assignee", None)
            if callable(clear_fn):
                clear_fn(conn, scope_id, int(step_id))
            else:
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET child_session = NULL, subagent_id = NULL WHERE scope_id = ? AND step_id = ?",
                        (scope_id, int(step_id)),
                    ),
                )
            step = _step_fetch(conn, scope_id, step_id) or step
            prev_cs = ""
            prev_m = None

    # Dependency check (list[int] or v10 dynamic DAG predicates via bus._deps_satisfied)
    deps = _load_depends_on_expr(step.get("depends_on_json"))
    dep_ids = _dep_step_ids(deps)
    if dep_ids:
        placeholders = ",".join("?" for _ in dep_ids)
        dep_rows = conn.execute(
            f"SELECT step_id, name, lane_key, status FROM steps WHERE scope_id = ? AND step_id IN ({placeholders})",
            (scope_id, *dep_ids),
        ).fetchall()
        by_id = {int(r["step_id"]): str(r["status"] or "").lower() for r in dep_rows}
        name_by_id = {
            int(r["step_id"]): str(r["lane_key"] or r["name"] or r["step_id"])
            for r in dep_rows
        }
        if not _deps_satisfied_compat(step, by_id):
            unmet = [d for d in dep_ids if by_id.get(d) not in ("done", "skipped")] or dep_ids
            waiting_on = [f"@{name_by_id[d]}" if d in name_by_id else str(d) for d in unmet]
            if overrides.get("queue_if_unmet"):
                pkt_q = _json_loads(step.get("work_packet_json"), {})
                q_updates: dict[str, Any] = {}
                if not pkt_q.get("auto_spawn_on_ready"):
                    q_updates["auto_spawn_on_ready"] = True
                raw_q_paths = overrides.get("allowed_paths") if overrides.get("allowed_paths") is not None else pkt_q.get("allowed_paths")
                if raw_q_paths and pkt_q.get("allowed_paths") != raw_q_paths:
                    q_updates["allowed_paths"] = raw_q_paths
                if overrides.get("model_tier") and pkt_q.get("model_tier") != overrides["model_tier"]:
                    q_updates["model_tier"] = overrides["model_tier"]
                if overrides.get("read_only") is not None and pkt_q.get("read_only") != bool(overrides["read_only"]):
                    q_updates["read_only"] = bool(overrides["read_only"])
                if overrides.get("workstream") and pkt_q.get("workstream") != overrides["workstream"]:
                    q_updates["workstream"] = overrides["workstream"]
                part_owner_q = _partition_owner_for_conn(conn, scope, scope_id)
                cur_db_q = _db_for_scope_or_conn(conn, scope_id=scope_id, root_swarm_id=str(scope.get("root_swarm_id") or scope_id))
                scratch_q = str(
                    pkt_q.get("scratch_dir")
                    or _lane_scratch_dir(scope_id, req_lane_key, root_owner_session=part_owner_q, db_path=cur_db_q)
                ).strip()
                if scratch_q and pkt_q.get("scratch_dir") != scratch_q:
                    q_updates["scratch_dir"] = scratch_q
                if q_updates:
                    _update_step_packet(conn, scope_id, int(step_id), q_updates)
                return {
                    "ok": True,
                    "queued": True,
                    "launched": False,
                    "mode": "queued",
                    "scope_id": scope_id,
                    "step_id": int(step_id),
                    "role_profile": profile.name,
                    "lane_key": req_lane_key,
                    "waiting_on": waiting_on,
                    "unmet_dependencies": unmet,
                }
            return {
                "ok": False,
                "error": f"waiting on prerequisites: {', '.join(waiting_on)}",
                "unmet_dependencies": unmet,
            }

    packet = _json_loads(step.get("work_packet_json"), {})
    lane_key = req_lane_key
    if str(step.get("role_profile") or "").strip().lower() != profile.name or str(step.get("lane_key") or "") != lane_key:
        _db_write(
            conn,
            lambda: conn.execute(
                "UPDATE steps SET role_profile = ?, lane_key = ? WHERE scope_id = ? AND step_id = ?",
                (profile.name, lane_key, scope_id, int(step_id)),
            ),
        )
        step = dict(step)
        step["role_profile"] = profile.name
        step["lane_key"] = lane_key
    caller_session = str(overrides.get("caller_session") or scope.get("owner_session") or "")
    read_only_raw = overrides["read_only"] if ("read_only" in overrides and overrides["read_only"] is not None) else packet.get("read_only")
    read_only: bool | None = bool(read_only_raw) if read_only_raw is not None else None
    workstream_src = overrides["workstream"] if ("workstream" in overrides and overrides["workstream"] is not None) else packet.get("workstream")
    workstream = str(workstream_src or "").strip()
    if workstream and callable(getattr(_bus, "pod_is_paused", None)):
        try:
            if _bus.pod_is_paused(conn, scope_id, workstream):
                return {
                    "ok": False,
                    "launched": False,
                    "paused": True,
                    "pod": workstream,
                    "scope_id": scope_id,
                    "step_id": int(step_id),
                    "error": f"Pod '{workstream}' is paused; resume it before launching new steps.",
                }
        except Exception:
            pass

    # Resolve write/read_only policy dynamically and provision per-lane scratch directory
    raw_allowed_src = overrides["allowed_paths"] if ("allowed_paths" in overrides and overrides["allowed_paths"] is not None) else packet.get("allowed_paths")
    raw_allowed = [str(x) for x in (raw_allowed_src or []) if str(x).strip()]
    part_owner_sp = _partition_owner_for_conn(conn, scope, scope_id)
    cur_db_sp = _db_for_scope_or_conn(conn, scope_id=scope_id, root_swarm_id=str(scope.get("root_swarm_id") or scope_id))
    scratch_dir = str(
        packet.get("scratch_dir")
        or _lane_scratch_dir(scope_id, lane_key, root_owner_session=part_owner_sp, db_path=cur_db_sp)
    ).strip()
    can_write_raw = overrides["can_write"] if ("can_write" in overrides and overrides["can_write"] is not None) else packet.get("can_write")
    can_write_opt: bool | None = bool(can_write_raw) if isinstance(can_write_raw, bool) else None
    eff = resolve_effective_write_policy(
        profile,
        allowed_paths=raw_allowed,
        read_only=read_only,
        can_write=can_write_opt,
    )
    pkt_updates: dict[str, Any] = {}
    if scratch_dir and packet.get("scratch_dir") != scratch_dir:
        pkt_updates["scratch_dir"] = scratch_dir
        packet["scratch_dir"] = scratch_dir
    if ctx is not None and scratch_dir:
        with contextlib.suppress(Exception):
            os.makedirs(scratch_dir, exist_ok=True)
    # OS-05b: remember the lane's scratch dir so a stop/retire/cancel sweep can also match a
    # process by where it works (a browser re-exec'd with a cleaned environment still shows
    # its lane's scratch path in cmdline/cwd), not only by the inherited lane marker.
    if scratch_dir:
        with contextlib.suppress(Exception):
            _proc_tree.register_lane_scratch(
                scope_id,
                str(step.get("child_session") or prev_cs or ""),
                scratch_dir,
            )
    if lane_key and packet.get("lane_key") != lane_key:
        pkt_updates["lane_key"] = lane_key
        packet["lane_key"] = lane_key
    if read_only is not None and packet.get("read_only") != read_only:
        pkt_updates["read_only"] = read_only
        packet["read_only"] = read_only
    if workstream and packet.get("workstream") != workstream:
        pkt_updates["workstream"] = workstream
        packet["workstream"] = workstream
    workspace_claims: list[str] = list(raw_allowed) if eff.can_write else []
    if not eff.can_write:
        if raw_allowed and not packet.get("review_paths"):
            pkt_updates["review_paths"] = raw_allowed
            pkt_updates["allowed_paths"] = []
            packet["review_paths"] = raw_allowed
            packet["allowed_paths"] = []
            if bool(getattr(profile, "can_judge", False)):
                # Surface explicit downgrade notice so callers know judge paths= are read-only review_paths.
                _judge_warn = (
                    f"role '{profile.name}' is read-only on project_root; paths moved to review_paths "
                    "(write temporary probes/reports strictly in scratch_dir)."
                )
                pkt_updates["judge_paths_warning"] = _judge_warn
                packet["judge_paths_warning"] = _judge_warn
                logger.info("spawn_step(%s): %s", lane_key, _judge_warn)
            else:
                _ro_notice = (
                    f"role '{profile.name}' is read-only for this step (read_only={read_only!r}); "
                    "paths moved to review_paths (pass read_only=False to unlock writes or use scratch_dir)."
                )
                pkt_updates["review_paths_notice"] = _ro_notice
                packet["review_paths_notice"] = _ro_notice
                logger.info("spawn_step(%s): %s", lane_key, _ro_notice)
        allowed_paths: list[str] = []
    else:
        effective_allowed = list(raw_allowed)
        if (effective_allowed or is_coordinator_role(profile.name)) and scratch_dir and scratch_dir not in effective_allowed:
            effective_allowed.append(scratch_dir)
        if effective_allowed and packet.get("allowed_paths") != effective_allowed:
            pkt_updates["allowed_paths"] = effective_allowed
            packet["allowed_paths"] = effective_allowed
        allowed_paths = effective_allowed
    # Provision worktree if isolation='worktree' requested without pre-provisioned worktree_path
    _scope_lp_sp = _json_loads(scope.get("loop_spec_json"), {})
    if not isinstance(_scope_lp_sp, dict):
        _scope_lp_sp = {}
    # EL-19 / VER-REDESIGN-05: DB scope.loop_spec is authoritative over caller/packet project_root.
    wt_proj_sp = str(
        _scope_lp_sp.get("project_root")
        or _scope_lp_sp.get("space_path")
        or _scope_lp_sp.get("cwd")
        or packet.get("project_root")
        or overrides.get("project_root")
        or ""
    ).strip()
    wt_path_sp = str(overrides.get("worktree_path") or packet.get("worktree_path") or "").strip()
    wt_branch_sp = str(overrides.get("branch_name") or packet.get("branch_name") or "").strip()
    wt_provisioned_here = bool(overrides.get("worktree_provisioned_here") or packet.get("worktree_provisioned_here"))
    if (
        not wt_path_sp
        and str(overrides.get("isolation") or packet.get("isolation") or "").strip().lower() == "worktree"
        and wt_proj_sp
    ):
        bus_root_sp = os.path.dirname(os.path.abspath(cur_db_sp)) if cur_db_sp else str(_path_utils.swarm_bus_root())
        # PROJ-09/PROJ-07: hand the lane's declared paths to the provisioner so an umbrella folder
        # resolves to the nested repository this lane writes, and the connection so the
        # ``human:external`` baseline is recorded as a workspace fact as well as a git ref.
        wt_lane_paths = [str(p) for p in (raw_allowed or allowed_paths or []) if str(p).strip()]
        # SILENT-06: a fork/resume lane branches from the base the scope actually recorded, not from
        # today's HEAD, so re-run work starts where the historical state was. The resolver falls back
        # to `git rev-parse HEAD` only when nothing 40-hex was recorded.
        wt_base_ref = worktree_base_sha(
            wt_proj_sp,
            packet.get("base_sha"),
            step.get("git_base_sha"),
            _json_loads(scope.get("loop_spec_json"), {}).get("git_base_sha")
            if isinstance(_json_loads(scope.get("loop_spec_json"), {}), dict) else "",
        )
        wt_res = provision_worker_worktree(
            wt_proj_sp, bus_root_sp, scope_id, lane_key,
            lane_paths=wt_lane_paths, conn=conn, step_id=int(step_id or 0),
            **({"base_sha": wt_base_ref} if wt_base_ref else {}),
        )
        if wt_res.get("ok") and wt_res.get("worktree_path"):
            wt_path_sp = str(wt_res["worktree_path"])
            wt_branch_sp = str(wt_res.get("branch_name") or "")
            wt_provisioned_here = not bool(wt_res.get("reused"))
            pkt_updates["worktree_path"] = wt_path_sp
            packet["worktree_path"] = wt_path_sp
            if wt_branch_sp:
                pkt_updates["branch_name"] = wt_branch_sp
                packet["branch_name"] = wt_branch_sp
            if wt_res.get("base_sha"):
                pkt_updates["base_sha"] = str(wt_res["base_sha"])
                packet["base_sha"] = str(wt_res["base_sha"])
            # PROJ-02/07/09/10: keep the provisioning provenance on the packet so the worker is
            # told about copied human edits, nested repository roots and hydrated dependency trees
            # instead of discovering them by accident.
            for prov_key in ("provisioning_repo", "nested_repos", "hydration", "pre_dirty", "unborn_head", "shadow_git", "worktreeinclude"):
                prov_val = wt_res.get(prov_key)
                if prov_val:
                    pkt_updates[prov_key] = prov_val
                    packet[prov_key] = prov_val
        # FRIC-08: pre-warm the next pending lane's worktree while this launch runs, so the next
        # hive_spawn in the wave finds it already provisioned.
        with contextlib.suppress(Exception):
            prewarm_next_worktree(
                ctx,
                conn,
                scope_id,
                scope,
                project_root=wt_proj_sp,
                bus_root=bus_root_sp,
                current_lane=lane_key,
            )

    # Wave 2.1 (VER-01): a read-only judge (verifier/critic/security/breaker/auditor) inspects the
    # submitted candidate tree, never the stale project_root. One shared binding
    # (``bind_judge_workspace``) resolves the tree under review, provisions/refreshes the detached
    # inspection worktree and hands back the packet/env updates this launcher already honours.
    # The updates below carry the worktree as ``cwd``/``env``/``worktree_path``, which is what the
    # cold launch reads, so no extra local is needed here.
    if profile.can_judge and not eff.can_write and wt_proj_sp and (not wt_path_sp or packet.get("judge_worktree")):
        bus_root_j = os.path.dirname(os.path.abspath(cur_db_sp)) if cur_db_sp else str(_path_utils.swarm_bus_root())
        judge_bind = bind_judge_workspace(
            conn,
            scope_id,
            lane_key=lane_key,
            profile=profile,
            step=step,
            packet=packet,
            project_root=wt_proj_sp,
            bus_root=bus_root_j,
        )
        if judge_bind.get("ok") and judge_bind.get("worktree_path"):
            judge_updates = dict(judge_bind.get("pkt_updates") or {})
            wt_path_sp = str(judge_bind["worktree_path"])
            if judge_updates:
                pkt_updates.update(judge_updates)
                packet.update(judge_updates)

    # Wave 28.4: ensure project brain + Tier-3 lease (Workers/Judges) and expose paths.
    # Wave 30.1C / 31.1B: when a scope is RAM-ephemeral, do NOT create disk lease dirs or
    # append a disk-COMPASS suffix that contradicts the RAM-first prompt instruction.
    brain_root = str(
        wt_proj_sp
        or packet.get("project_root")
        or _scope_lp_sp.get("project_root")
        or _scope_lp_sp.get("space_path")
        or packet.get("cwd")
        or ""
    ).strip()
    attempt_pre = max(1, int(step.get("attempt") or 1))
    ram_ephemeral = _scope_is_ram_ephemeral(conn, scope_id, scope, step, packet, attempt=attempt_pre)
    if ram_ephemeral:
        brain_info: dict[str, Any] = {
            "available": False,
            "ram_ephemeral": True,
            "tier": _brain_role_tier(profile, req_role_name),
            "project_dir": "",
            "mission_dir": "",
            "workstream_dir": "",
            "lease_dir": "",
            "dead_ends": _brain_dead_ends_from_packet(packet),
            "packet_updates": {},
            "env": {},
        }
    else:
        brain_info = _brain_prepare_launch(
            conn,
            scope,
            scope_id,
            step,
            profile,
            lane_key=lane_key,
            workstream=workstream,
            project_root=brain_root,
            attempt=attempt_pre,
            allowed_paths=allowed_paths,
            packet=packet,
            requested_role=req_role_name,
        )
    if brain_info.get("packet_updates"):
        pkt_updates.update(brain_info["packet_updates"])
        packet.update(brain_info["packet_updates"])

    # Wave 1.1 / 31.1B: both worktree-isolated AND non-worktree/Topic Space children work *in*
    # their effective workspace directory (never $HOME / homeless root) and receive it via
    # cwd, workspace_root, SWARM_WORKSPACE_ROOT, launch_spec["cwd"], and req.metadata["cwd"].
    _raw_eff_cwd = str(wt_path_sp or wt_proj_sp or "").strip()
    effective_cwd = _raw_eff_cwd if (_raw_eff_cwd and not _is_homeless_home(_raw_eff_cwd)) else ""
    child_env: dict[str, str] = {}
    if brain_info.get("env"):
        child_env.update({str(k): str(v) for k, v in brain_info["env"].items() if str(v or "").strip()})
    if effective_cwd:
        if str(packet.get("cwd") or "").strip() != effective_cwd:
            pkt_updates["cwd"] = effective_cwd
            packet["cwd"] = effective_cwd
        if str(packet.get("workspace_root") or "").strip() != effective_cwd:
            pkt_updates["workspace_root"] = effective_cwd
            packet["workspace_root"] = effective_cwd
        child_env["SWARM_WORKSPACE_ROOT"] = effective_cwd
    if scratch_dir:
        child_env["SWARM_LANE_SCRATCH"] = scratch_dir
    # Wave 3.4A (TOOL-06): the lane's leased dev-server ports travel into the child environment so
    # a dev server, a browser and a verifier all agree on one URL.
    port_lease_sp = packet.get("port_lease") if isinstance(packet.get("port_lease"), dict) else {}
    if port_lease_sp.get("port"):
        child_env["SWARM_PORT"] = str(int(port_lease_sp.get("port") or 0))
        child_env["SWARM_PORT_EXTRA"] = str(int(port_lease_sp.get("extra") or (int(port_lease_sp.get("port") or 0) + 1)))
        child_env["SWARM_DEV_URL"] = str(port_lease_sp.get("url") or f"http://127.0.0.1:{child_env['SWARM_PORT']}")
    if child_env and packet.get("env") != child_env:
        pkt_updates["env"] = dict(child_env)
        packet["env"] = dict(child_env)

    def _rollback_worktree() -> None:
        if not (wt_provisioned_here and wt_path_sp):
            return
        with contextlib.suppress(Exception):
            other_use = conn.execute(
                "SELECT 1 FROM roster WHERE scope_id = ? AND worktree_path = ? AND state != 'retired' LIMIT 1",
                (scope_id, wt_path_sp),
            ).fetchone()
            if other_use is not None:
                return
            _remove_single_worktree(wt_proj_sp, wt_path_sp, wt_branch_sp)
            # SILENT-02: the row must not outlive the checkout — mark it cleaned instead of leaving
            # an "active" worktree that is not on disk.
            mark_cleaned = getattr(_bus, "worktree_mark_cleaned", None)
            if callable(mark_cleaned):
                with contextlib.suppress(Exception):
                    mark_cleaned(
                        conn, scope_id, wt_path_sp,
                        step_id=int(step_id or 0), branch_name=wt_branch_sp, bus_root=bus_root_sp,
                    )
            _update_step_packet(conn, scope_id, int(step_id), {"worktree_path": "", "branch_name": ""})

    if pkt_updates:
        _update_step_packet(conn, scope_id, step_id, pkt_updates)
        step = _step_fetch(conn, scope_id, step_id) or step
    # VER-06: pin the base commit the lane branched from, so a judge's brief can name the exact
    # Base SHA from the step row (not only from the packet copy).
    base_for_step = str(packet.get("base_sha") or "").strip()
    if base_for_step and not str(step.get("git_base_sha") or "").strip():
        with contextlib.suppress(Exception):
            _db_write(
                conn,
                lambda _sha=base_for_step: conn.execute(
                    "UPDATE steps SET git_base_sha = ? WHERE scope_id = ? AND step_id = ?",
                    (_sha, scope_id, int(step_id)),
                ),
            )
            step = dict(step)
            step["git_base_sha"] = base_for_step

    # Find-or-Spawn check BEFORE budget_check so reusing an existing teammate works at member cap
    existing_member: dict[str, Any] | None = None
    if not step.get("child_session"):
        erow = conn.execute(
            "SELECT * FROM roster WHERE scope_id = ? AND LOWER(role_name) = LOWER(?) AND state != 'retired' "
            "ORDER BY started_ts DESC LIMIT 1",
            (scope_id, lane_key),
        ).fetchone()
        if erow is not None:
            existing_member = dict(erow)
    elif prev_m is not None and str(prev_m.get("state") or "") != "retired":
        existing_member = prev_m

    if existing_member is None:
        budget = _bus.budget_check(conn, scope.get("root_swarm_id") or scope_id, scope_id)
        if not budget.get("ok", True):
            _rollback_worktree()
            return {
                "ok": False,
                "error": budget.get("reason") or budget.get("error") or "member budget exhausted",
                "budget": budget,
            }

    # Pre-bind exclusive claims (transferring coordinator/owner pre-held claims atomically)
    pre_holder = str(
        step.get("child_session")
        or (existing_member.get("child_session") if existing_member else "")
        or f"step:{step_id}"
    )
    bound_claims: list[str] = []
    if eff.can_write and not is_coordinator_role(profile.name) and workspace_claims:
        bound_claims, claim_conflict_notes = _prebind_member_claims(
            conn,
            scope_id,
            pre_holder,
            workspace_claims,
            caller_session=caller_session,
            owner_session=str(scope.get("owner_session") or ""),
        )
        if claim_conflict_notes:
            _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
            _rollback_worktree()
            return {
                "ok": False,
                "error": f"claim conflict on {claim_conflict_notes[0]}",
                "conflicts": claim_conflict_notes,
            }

    tier_name = str(overrides.get("model_tier") or packet.get("model_tier") or profile.default_model_tier)
    tier_spec = _resolve_model_tier_spec(ctx, tier_name)
    model = tier_spec["model"]
    provider = tier_spec["provider"]
    if overrides.get("model"):
        model = str(overrides["model"])
    if overrides.get("provider"):
        provider = str(overrides["provider"])
    if profile.can_judge and not overrides.get("model"):
        cf_sel = getattr(_policies, "select_cross_family_judge_model", None)
        cf_inf = getattr(_policies, "infer_model_family", None)
        if callable(cf_sel) and callable(cf_inf):
            author_fam = ""
            tgt_sid = int(packet.get("verify_of_step") or packet.get("target_step_id") or 0)
            if tgt_sid > 0:
                t_st = _step_fetch(conn, scope_id, tgt_sid)
                author_fam = str((t_st or {}).get("author_model_family") or "").strip()
            if not author_fam:
                with contextlib.suppress(Exception):
                    r_af = conn.execute(
                        "SELECT author_model_family FROM steps WHERE scope_id = ? AND trim(COALESCE(author_model_family, '')) != '' ORDER BY step_id DESC LIMIT 1",
                        (scope_id,),
                    ).fetchone()
                    if r_af is not None:
                        author_fam = str(r_af["author_model_family"] or "")
            cands: list[str] = list(overrides.get("candidate_models") or ())
            for t_k in ("reasoning", "coding", "vision", "fast"):
                sp_c = _resolve_model_tier_spec(ctx, t_k)
                if sp_c.get("model"):
                    m_full = f"{sp_c['provider']}/{sp_c['model']}" if sp_c.get("provider") else str(sp_c["model"])
                    if m_full not in cands:
                        cands.append(m_full)
            if author_fam and cands:
                picked = cf_sel(author_fam, cands)
                if picked and cf_inf(picked) != author_fam:
                    if "/" in picked and ":" not in picked:
                        provider, model = picked.split("/", 1)
                    else:
                        model = picked
    with contextlib.suppress(Exception):
        cf_inf = getattr(_policies, "infer_model_family", None)
        if callable(cf_inf) and model:
            fam = cf_inf(model)
            cols_st = {r[1] for r in conn.execute("PRAGMA table_info(steps)").fetchall()}
            if "author_model_family" in cols_st:
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET author_model_family = ? WHERE scope_id = ? AND step_id = ?",
                        (fam, scope_id, int(step_id)),
                    ),
                )
    reasoning_effort = _resolve_reasoning_effort(ctx, profile, tier_spec, overrides=overrides, packet=packet)
    service_tier = str(overrides.get("service_tier") or packet.get("service_tier") or tier_spec.get("service_tier") or "").strip() or None

    parent_enabled = _parent_enabled_toolsets(
        ctx,
        overrides,
        root_swarm_id=str(scope.get("root_swarm_id") or scope_id),
    )
    explicit_ts = overrides["toolsets"] if ("toolsets" in overrides and overrides["toolsets"] is not None) else packet.get("toolsets")
    toolsets = resolve_child_toolsets(profile, parent_enabled, explicit_toolsets=explicit_ts)
    disallowed_mcp = disallowed_parent_mcp_toolsets(parent_enabled, profile, explicit_toolsets=explicit_ts)
    # TOOL-01/TOOL-08 report + MOD-06 ceilings for this launch.
    toolset_report = _toolsets_report(toolsets, parent_enabled, profile, explicit_ts)
    runaway_limits = _spawn_runaway_limits(ctx)
    # MOD-06: cap a per-response answer only on a free local/custom route (a priced model keeps
    # its host default) unless the caller passed an explicit max_tokens.
    try:
        explicit_tokens = max(0, int(overrides.get("max_tokens") or 0))
    except (TypeError, ValueError):
        explicit_tokens = 0
    token_cap_fn = getattr(_policies, "effective_max_tokens", None)
    token_cap = explicit_tokens or (
        int(token_cap_fn(provider, model, runaway_limits) or 0) if callable(token_cap_fn) else 0
    )

    work_packet = compile_work_packet(conn, scope_id, step)
    _brain_suffix = "" if ram_ephemeral else _brain_packet_suffix(brain_info)
    if _brain_suffix:
        work_packet = f"{work_packet.rstrip()}\n\n{_brain_suffix}"
    goal_text = str(packet.get("objective") or step.get("name") or f"Execute step {step_id}")
    # Wave 1.1: the launch goal is the assignment the child reads first — it must not teach an
    # absolute project_root spelling the lane is not allowed to write.
    goal_text = _sanitized_repo_text(goal_text, str(packet.get("project_root") or wt_proj_sp or ""))
    tag_prefix = f"[{scope_id}#{step_id}]"
    tagged_goal = goal_text if goal_text.startswith(tag_prefix) else f"{tag_prefix} {goal_text}"
    next_attempt = max(1, int(step.get("attempt") or 1))
    multimodal_images = _image_launch_blocks(packet.get("image_attachments"), profile, toolsets)

    launch_spec = {
        "goal": tagged_goal,
        "context": work_packet,
        "role": profile.hermes_role,
        "role_profile": profile.name,
        "model": model,
        "provider": provider,
        **({"reasoning_effort": reasoning_effort} if reasoning_effort else {}),
        "allowed_toolsets": list(toolsets),
        **({"disabled_toolsets": list(disallowed_mcp)} if disallowed_mcp else {}),
        "lane_key": lane_key,
        "scope_id": scope_id,
        "step_id": step_id,
        "attempt": next_attempt,
        "read_only": not eff.can_write,
        **({"workstream": workstream} if workstream else {}),
        # Wave 1.1 / 31.1B: the child's working directory defaults to its worktree or Topic Space
        # (never $HOME) and SWARM_WORKSPACE_ROOT is exported so relative paths agree everywhere.
        **({"cwd": effective_cwd} if effective_cwd else {}),
        **({"env": dict(child_env)} if child_env else {}),
        **({"images": multimodal_images} if multimodal_images else {}),
        **({"brain_lease_dir": brain_info["lease_dir"]} if brain_info.get("lease_dir") else {}),
        **({"brain_project_dir": brain_info["project_dir"]} if brain_info.get("project_dir") else {}),
    }

    if ctx is None:
        return {
            "ok": True,
            "launched": False,
            "mode": "spec_only",
            "scope_id": scope_id,
            "step_id": step_id,
            "role_profile": profile.name,
            "lane_key": lane_key,
            "allowed_toolsets": list(toolsets),
            "bound_claims": bound_claims,
            "launch_spec": launch_spec,
            **toolset_report,
            **({"brain_lease_dir": brain_info["lease_dir"]} if brain_info.get("lease_dir") else {}),
            **({"brain_project_dir": brain_info["project_dir"]} if brain_info.get("project_dir") else {}),
        }

    launch_errors: list[str] = []
    _ensure_watchdog_started(ctx)
    root_swarm_id = str(scope.get("root_swarm_id") or scope_id)

    # Find-or-Spawn reservation when step is unassigned
    def _reuse_existing_member(res_row: dict[str, Any]) -> dict[str, Any]:
        _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
        existing_cs = str(res_row["child_session"])
        prev_role = str(res_row.get("role_profile") or "").strip().lower()
        new_role = str(profile.name).strip().lower()
        update_cols: list[str] = []
        update_vals: list[Any] = []
        if new_role and prev_role != new_role:
            update_cols.append("role_profile = ?")
            update_vals.append(new_role)
        if eff.can_write and allowed_paths:
            prev_paths = _json_loads(res_row.get("allowed_paths_json"), [])
            merged_paths = list(dict.fromkeys([*(str(x) for x in prev_paths if x), *(str(x) for x in allowed_paths if x)]))
            if merged_paths != prev_paths:
                update_cols.append("allowed_paths_json = ?")
                update_vals.append(json.dumps(merged_paths))
        elif read_only is True:
            prev_paths = _json_loads(res_row.get("allowed_paths_json"), [])
            if prev_paths:
                update_cols.append("allowed_paths_json = ?")
                update_vals.append("[]")
        if list(toolsets):
            prev_ts = _json_loads(res_row.get("toolsets_json"), [])
            if list(toolsets) != prev_ts:
                update_cols.append("toolsets_json = ?")
                update_vals.append(json.dumps(list(toolsets)))
        # Wave 3.4A (MOD-09): a model/provider switch on a warm lane rebuilds the live child
        # (dropping the previous provider's signed thinking blocks) and records the new route so
        # the next wake builds with it.
        switch_info: dict[str, Any] = {}
        if provider_switch_requires_rebuild(res_row, model=str(model or ""), provider=str(provider or "")):
            switch_info = apply_provider_switch_to_runner(
                scope_id,
                existing_cs,
                model=str(model or ""),
                provider=str(provider or ""),
                from_provider=str(res_row.get("provider") or ""),
            )
            if str(model or "").strip() and str(res_row.get("model") or "").strip() != str(model).strip():
                update_cols.append("model = ?")
                update_vals.append(str(model).strip())
            if str(provider or "").strip() and str(res_row.get("provider") or "").strip() != str(provider).strip():
                update_cols.append("provider = ?")
                update_vals.append(str(provider).strip())
        if update_cols:
            _db_write(
                conn,
                lambda: conn.execute(
                    f"UPDATE roster SET {', '.join(update_cols)} WHERE scope_id = ? AND child_session = ?",
                    (*update_vals, scope_id, existing_cs),
                ),
            )
        # Wave 2.1 (VER-01): a woken judge must inspect the *current* candidate tree, not the tree
        # it happened to be bound to at spawn time and never the stale project_root.
        judge_wt = ""
        judge_cand = ""
        if profile.can_judge and not eff.can_write and wt_proj_sp and not eff.can_write:
            bus_root_w = os.path.dirname(os.path.abspath(cur_db_sp)) if cur_db_sp else str(_path_utils.swarm_bus_root())
            judge_bind = bind_judge_workspace(
                conn,
                scope_id,
                lane_key=lane_key,
                profile=profile,
                step=step,
                packet=packet,
                project_root=wt_proj_sp,
                bus_root=bus_root_w,
            )
            if judge_bind.get("ok") and judge_bind.get("worktree_path"):
                judge_wt = str(judge_bind["worktree_path"])
                judge_cand = str(judge_bind.get("candidate_sha") or "")
                with contextlib.suppress(Exception):
                    _update_step_packet(conn, scope_id, int(step_id), dict(judge_bind.get("pkt_updates") or {}))
                with contextlib.suppress(Exception):
                    _db_write(
                        conn,
                        lambda _wt=judge_wt, _sid=existing_cs: conn.execute(
                            "UPDATE roster SET worktree_path = ? WHERE scope_id = ? AND child_session = ?",
                            (_wt, scope_id, _sid),
                        ),
                    )
        scope_note = (
            f"Editable paths: {', '.join(str(p) for p in allowed_paths[:16])}"
            if (eff.can_write and allowed_paths)
            else ("Write permissions: read-only (do not modify files)" if not eff.can_write else "Editable paths: workspace defaults")
        )
        wt_note = (
            f"\nWorktree: write under {wt_path_sp}; the project root is read-only."
            if (eff.can_write and wt_path_sp)
            else (
                f"\nInspection worktree: {judge_wt}"
                + (f" (detached at {judge_cand[:12]})" if judge_cand else "")
                + "; read files and run checks there (pass cwd=... or `cd` first) — the project root is "
                "not your candidate tree."
                if judge_wt
                else ""
            )
        )
        cmd_hdr = str(packet.get("acceptance_cmd") or step.get("evidence_cmd") or "").strip()
        ws_note = f" | workstream: {workstream}" if workstream else ""
        switch_note = ""
        if switch_info and (switch_info.get("model_changed") or switch_info.get("provider_changed")):
            switch_note = (
                f"\nModel route: now {model or '(unchanged)'}"
                + (f" on {provider}" if provider else "")
                + (
                    f"; {int(switch_info.get('thinking_blocks_removed') or 0)} previous-provider thinking block(s) "
                    "were dropped from your history."
                    if switch_info.get("thinking_blocks_removed")
                    else "."
                )
            )
        port_note = ""
        if isinstance(packet.get("port_lease"), dict) and packet["port_lease"].get("port"):
            port_note = (
                f"\nDev-server ports: SWARM_PORT={int(packet['port_lease']['port'])} "
                f"(SWARM_PORT_EXTRA={int(packet['port_lease'].get('extra') or 0)})."
            )
        brain_note = ""
        if brain_info.get("lease_dir"):
            brain_note += f"\nLease dir: {brain_info['lease_dir']} (COMPASS.md, CHECKLIST.json, NOTES.md)"
        if brain_info.get("dead_ends"):
            brain_note += "\nRuled-Out Dead Ends (from earlier attempt — do not repeat):\n" + "\n".join(
                f"- {d}" for d in brain_info["dead_ends"][:8]
            )
        if child_env:
            with contextlib.suppress(Exception):
                _proc_tree.register_lane_env(
                    scope_id,
                    existing_cs,
                    env=dict(child_env),
                    conversation_id=_lane_conversation_id(None, existing_member, ctx),
                )
        wake_prompt = (
            f"Updated assignment (@{lane_key}, {profile.name}{ws_note}):\n"
            f"{goal_text}\n"
            f"{scope_note}"
            + wt_note
            + (f"\nScratch directory: {scratch_dir}" if scratch_dir else "")
            + (f"\nChecks: {cmd_hdr}" if cmd_hdr else "")
            + switch_note
            + port_note
            + brain_note
        )
        from . import wake_steer as _ws
        wres = _ws.wake_teammate(
            root_swarm_id,
            scope_id,
            existing_cs,
            wake_prompt,
            ctx=ctx,
            conn=conn,
            by_session=caller_session,
            reason="reassigned",
            step_id=step_id,
            bypass_breaker=True,
        )
        return {
            "ok": bool(wres.get("ok")),
            "launched": bool(wres.get("woke") or wres.get("steered") or wres.get("queued")),
            "reused": True,
            "mode": wres.get("mode", "wake_teammate"),
            "scope_id": scope_id,
            "step_id": step_id,
            "child_session": existing_cs,
            "role_profile": profile.name,
            "lane_key": lane_key,
            "wake": wres,
            **toolset_report,
            **({"provider_switch": switch_info} if switch_info else {}),
        }

    if existing_member is not None:
        return _reuse_existing_member(existing_member)

    placeholder_session = ""
    if not step.get("child_session"):
        ephemeral_flag = bool(overrides.get("ephemeral")) if "ephemeral" in overrides else bool(profile.ephemeral)
        placeholder_session = f"spawning:{scope_id}:{step_id}:{uuid.uuid4().hex[:8]}"
        reserved, res_row, res_reason = _bus.roster_try_reserve_spawn(
            conn,
            scope_id,
            lane_key,
            profile.name,
            placeholder_session,
            parent_session=caller_session,
            ephemeral=ephemeral_flag,
            allowed_paths=allowed_paths,
        )
        if res_reason == "exists" and res_row is not None:
            return _reuse_existing_member(res_row)
        if not reserved:
            _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
            _rollback_worktree()
            return {
                "ok": False,
                "launched": False,
                "error": res_reason or "spawn reservation failed",
                "scope_id": scope_id,
                "step_id": step_id,
                "role_profile": profile.name,
                "lane_key": lane_key,
                "launch_spec": launch_spec,
            }
        if wt_path_sp:
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET worktree_path = ? WHERE scope_id = ? AND child_session = ?",
                    (wt_path_sp, scope_id, placeholder_session),
                ),
            )

    def _cleanup_placeholder() -> None:
        if placeholder_session:
            with contextlib.suppress(Exception):
                def _del() -> None:
                    conn.execute(
                        "DELETE FROM roster WHERE scope_id = ? AND child_session = ? AND state = 'spawning'",
                        (scope_id, placeholder_session),
                    )
                    conn.execute(
                        "DELETE FROM cursors WHERE scope_id = ? AND child_session = ?",
                        (scope_id, placeholder_session),
                    )

                _db_write(conn, _del)

    # Path A: Plugin-native PersistentRunner when real Hermes AIAgent parent is live
    cur_parent = _get_active_subagent_parent() if callable(_get_active_subagent_parent) else None
    cur_depth = int(getattr(cur_parent, "_delegate_depth", 0) or 0) if cur_parent is not None else 0
    if cur_parent is not None and cur_depth == 0:
        remember_scope_owner(root_swarm_id)
    live_parent = _resolve_live_parent_agent(ctx, root_swarm_id)
    if _is_real_ai_agent(live_parent):
        build_fn = _lazy_hermes_attr("agent.subagents.results", "_build_child_preserving_parent_tools")
        run_fn = _lazy_hermes_attr("agent.subagents.results", "_run_child_lifecycle")
        if callable(build_fn) and callable(run_fn):
            promoted_child_sid = ""

            def _rollback_path_a() -> None:
                if not promoted_child_sid:
                    return

                def _rb() -> None:
                    conn.execute(
                        "UPDATE steps SET child_session = NULL, subagent_id = NULL, "
                        "status = CASE WHEN status = 'active' THEN 'pending' ELSE status END "
                        "WHERE scope_id = ? AND step_id = ? AND child_session = ?",
                        (scope_id, int(step_id), promoted_child_sid),
                    )
                    if bound_claims and pre_holder.startswith("step:"):
                        conn.execute(
                            "UPDATE claims SET holder_session = ? WHERE scope_id = ? AND holder_session = ?",
                            (pre_holder, scope_id, promoted_child_sid),
                        )
                    else:
                        conn.execute(
                            "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
                            (scope_id, promoted_child_sid),
                        )
                    if placeholder_session:
                        ex_ph = conn.execute(
                            "SELECT 1 FROM roster WHERE scope_id = ? AND child_session = ?",
                            (scope_id, placeholder_session),
                        ).fetchone()
                        if ex_ph is None:
                            conn.execute(
                                "UPDATE roster SET child_session = ?, tip_session_id = '', subagent_id = '', state = 'spawning' "
                                "WHERE scope_id = ? AND child_session = ?",
                                (placeholder_session, scope_id, promoted_child_sid),
                            )
                        else:
                            conn.execute(
                                "DELETE FROM roster WHERE scope_id = ? AND child_session = ?",
                                (scope_id, promoted_child_sid),
                            )
                    else:
                        conn.execute(
                            "DELETE FROM roster WHERE scope_id = ? AND child_session = ?",
                            (scope_id, promoted_child_sid),
                        )
                    conn.execute(
                        "DELETE FROM cursors WHERE scope_id = ? AND child_session = ?",
                        (scope_id, promoted_child_sid),
                    )

                try:
                    _db_write(conn, _rb)
                except Exception as rb_exc:
                    logger.warning("Path A rollback failed (%s / %s): %s", scope_id, promoted_child_sid, rb_exc)

            try:
                if lane_key and str(step.get("lane_key") or "") != lane_key:
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET lane_key = ? WHERE scope_id = ? AND step_id = ?",
                            (lane_key, scope_id, int(step_id)),
                        ),
                    )
                with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False), _with_parent_disabled_toolsets(live_parent, disallowed_mcp):
                    child = build_fn(
                        **_build_child_kwargs(
                            goal=tagged_goal,
                            context=work_packet,
                            toolsets=list(toolsets),
                            model=model,
                            parent_agent=live_parent,
                            override_provider=provider,
                            override_reasoning_effort=reasoning_effort,
                            override_service_tier=service_tier,
                            disabled_toolsets=disallowed_mcp or None,
                            role=profile.hermes_role,
                            max_tokens=int(token_cap or 0) or None,
                            max_step_turns=int(runaway_limits.get("max_step_turns") or 0) or None,
                        )
                    )
                    _promote_direct_hive_tools(
                        child,
                        role_profile=profile.name,
                        allowed_toolsets=list(toolsets),
                        push_only=_leaf_push_only(scope, step, profile, packet),
                    )
                    if multimodal_images:
                        # TOOL-05: a host that builds image content reads this hook; a host that
                        # does not still got the paths + vision_analyze hints in the packet.
                        with contextlib.suppress(Exception):
                            child.pending_images = list(multimodal_images)
                child_sid = str(getattr(child, "session_id", "") or "")
                subagent_id = str(getattr(child, "_subagent_id", "") or "")
                if child_sid:
                    _attach_child_stream_callbacks(child, root_swarm_id, scope_id, child_sid)
                    if child_env:
                        with contextlib.suppress(Exception):
                            _proc_tree.register_lane_env(
                                scope_id,
                                child_sid,
                                env=dict(child_env),
                                conversation_id=_lane_conversation_id(child, live_parent, ctx),
                            )
                resume_meta = getattr(child, "_delegate_resume", {}) or {}
                ep_json = json.dumps(list(resume_meta.get("endpoint") or ()))
                root_parent_sid = str(getattr(live_parent, "session_id", "") or "")
                if placeholder_session and child_sid:
                    _bus.roster_promote_spawn(
                        conn,
                        scope_id,
                        placeholder_session,
                        child_sid,
                        subagent_id=subagent_id,
                        goal=tagged_goal,
                        context=work_packet,
                        toolsets=list(toolsets),
                        model=model or "",
                        provider=provider or "",
                        endpoint=ep_json,
                        root_parent_session_id=root_parent_sid,
                        allowed_paths=allowed_paths,
                    )
                    promoted_child_sid = child_sid
                    try:
                        bind_seat_child_session(
                            conn,
                            scope_id,
                            child_sid,
                            child_sid,
                            root_swarm_id=root_swarm_id,
                            role_profile=profile.name,
                            subagent_id=subagent_id,
                        )
                    except Exception as exc:
                        logger.debug("persistent seat RAM bind skipped (%s / %s): %s", scope_id, child_sid, exc)
                    if lane_key or work_packet:
                        try:
                            _db_write(
                                conn,
                                lambda: conn.execute(
                                    "UPDATE roster SET role_name = ?, role_profile = ?, context = ? "
                                    "WHERE scope_id = ? AND child_session = ?",
                                    (lane_key, profile.name, work_packet, scope_id, child_sid),
                                ),
                            )
                        except Exception as exc:
                            logger.debug("roster lane_key sync failed (%s / %s): %s", scope_id, child_sid, exc)
                if bound_claims and pre_holder.startswith("step:") and child_sid:
                    try:
                        _bus.claim_transfer(conn, scope_id, pre_holder, child_sid)
                    except Exception as exc:
                        logger.debug("claim_transfer failed (%s / %s): %s", pre_holder, child_sid, exc)
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET child_session = COALESCE(NULLIF(?, ''), child_session), "
                        "subagent_id = ?, lane_key = ?, status = 'active', started_ts = COALESCE(started_ts, ?) "
                        "WHERE scope_id = ? AND step_id = ?",
                        (child_sid, subagent_id, lane_key, time.time(), scope_id, int(step_id)),
                    ),
                )
                _update_step_packet(conn, scope_id, step_id, {"lane_key": lane_key})
                ev_owner_sp = _event_owner_for_scope(conn, scope, scope_id)
                dispatch = _submit_persistent_child_turn(
                    root_swarm_id=root_swarm_id,
                    scope_id=scope_id,
                    canon_sid=child_sid or placeholder_session,
                    subagent_id=subagent_id,
                    wakeup_text=tagged_goal,
                    child=child,
                    parent_agent=live_parent,
                    ctx=ctx,
                    db_path=cur_db_sp,
                    root_owner_session=ev_owner_sp,
                )
                if dispatch.get("ok"):
                    _publish_lifecycle_event(
                        "lifecycle.spawn",
                        root_swarm_id,
                        scope_id,
                        child_sid or placeholder_session,
                        {"role_name": lane_key, "role_profile": profile.name, "step_id": step_id, "workstream": workstream},
                        root_owner_session=ev_owner_sp,
                    )
                    signal_board_event()
                    return {
                        "ok": True,
                        "launched": True,
                        "mode": "persistent_runner",
                        "scope_id": scope_id,
                        "step_id": step_id,
                        "child_session": child_sid or None,
                        "subagent_id": subagent_id,
                        "role_profile": profile.name,
                        "lane_key": lane_key,
                        "allowed_toolsets": list(toolsets),
                        "bound_claims": bound_claims,
                        **toolset_report,
                    }
                _rollback_path_a()
                launch_errors.append(f"persistent_runner: {dispatch.get('error') or 'failed'}")
            except Exception as exc:
                _rollback_path_a()
                logger.warning("PersistentRunner initial launch error (%s): %s", scope_id, exc)
                launch_errors.append(f"persistent_runner: {exc}")

    # Path B: ctx.subagent_lifecycle (test / legacy fallback)
    lifecycle = getattr(ctx, "subagent_lifecycle", None)
    launch_req_cls = _subagent_lifecycle_attr("SubagentLaunchRequest") or SubagentLaunchRequest
    lifecycle_err_cls = _subagent_lifecycle_attr("SubagentLifecycleError") or SubagentLifecycleError or RuntimeError
    if lifecycle is not None and launch_req_cls is not None:
        corr_id = f"hive:{scope_id}:{step_id}:a{next_attempt}:{int(time.time() * 1000)}"
        req = launch_req_cls(
            goal=tagged_goal,
            context=work_packet,
            role=profile.hermes_role,
            model=model,
            provider=provider,
            allowed_toolsets=toolsets,
            parent_session_id=None,
            correlation_id=corr_id,
            metadata={
                "scope_id": scope_id,
                "step_id": step_id,
                "role_profile": profile.name,
                "lane_key": lane_key,
                "attempt": next_attempt,
                # Wave 1.1 / 31.1B: forward effective_cwd (worktree or Topic Space, never $HOME).
                **({"cwd": effective_cwd, "workspace_root": effective_cwd} if effective_cwd else {}),
                **({"env": dict(child_env)} if child_env else {}),
                **({"images": multimodal_images} if multimodal_images else {}),
            },
        )

        def _do_launch() -> Any:
            with _suppress_post_tool_call_hook(False):
                return lifecycle.launch(req)

        try:
            if cur_parent is None or cur_depth > 0:
                with _ROOT_OWNERS_LOCK:
                    has_remembered = root_swarm_id in _ROOT_OWNERS
                with bind_scope_owner(root_swarm_id) as bound_root:
                    if bound_root is None and (cur_depth > 0 or has_remembered):
                        _cleanup_placeholder()
                        _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
                        from . import outer_loop as _ol
                        _ol._notify_parent(
                            ctx,
                            scope,
                            f"[System note: swarm scope={scope_id} step_ready={step_id}]\nTask @{lane_key} awaits parent launch.",
                        )
                        return {
                            "ok": False,
                            "launched": False,
                            "deferred_to_parent": True,
                            "error": "root parent agent unavailable/closed; notified owner via inject_message",
                            "scope_id": scope_id,
                            "step_id": step_id,
                            "role_profile": profile.name,
                            "lane_key": lane_key,
                            "launch_spec": launch_spec,
                        }
                    handle = _do_launch()
            else:
                handle = _do_launch()

            handle_dict = handle.to_dict() if hasattr(handle, "to_dict") else dict(handle)
            subagent_id = str(handle_dict.get("subagent_id") or "")
            launched_sid = _bind_launched_child(
                conn,
                scope_id=scope_id,
                root_swarm_id=root_swarm_id,
                placeholder_session=placeholder_session,
                child_session_id=str(handle_dict.get("session_id") or handle_dict.get("child_session_id") or ""),
                subagent_id=subagent_id,
                role_profile=profile.name,
                parent_session=str(getattr(live_parent, "session_id", "") or caller_session or ""),
            )
            effective_cs = launched_sid or placeholder_session
            if child_env:
                with contextlib.suppress(Exception):
                    session_candidate = str(launched_sid or handle_dict.get("session_id") or handle_dict.get("child_session_id") or placeholder_session or "")
                    if session_candidate:
                        _proc_tree.register_lane_env(scope_id, session_candidate, env=dict(child_env))
            if placeholder_session and subagent_id:
                with contextlib.suppress(Exception):
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET subagent_id = ?, goal = ?, context = ?, toolsets_json = ? "
                            "WHERE scope_id = ? AND child_session IN (?, ?)",
                            (subagent_id, tagged_goal, work_packet, json.dumps(list(toolsets)), scope_id, placeholder_session, effective_cs),
                        ),
                    )
            if launched_sid:
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET subagent_id = ?, lane_key = ?, "
                        "status = CASE WHEN status = 'pending' THEN 'active' ELSE status END, "
                        "started_ts = COALESCE(started_ts, ?), "
                        "child_session = COALESCE(NULLIF(child_session, ''), ?) "
                        "WHERE scope_id = ? AND step_id = ?",
                        (subagent_id, lane_key, time.time(), effective_cs or "", scope_id, int(step_id)),
                    ),
                )
            else:
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET subagent_id = ?, lane_key = ?, "
                        "child_session = COALESCE(NULLIF(child_session, ''), ?) "
                        "WHERE scope_id = ? AND step_id = ?",
                        (subagent_id, lane_key, effective_cs or "", scope_id, int(step_id)),
                    ),
                )
            _update_step_packet(conn, scope_id, step_id, {"_handle": handle_dict, "lane_key": lane_key})
            _publish_lifecycle_event(
                "lifecycle.spawn",
                root_swarm_id,
                scope_id,
                effective_cs or subagent_id,
                {"role_name": lane_key, "role_profile": profile.name, "step_id": step_id, "workstream": workstream},
            )
            signal_board_event()
            return {
                "ok": True,
                "launched": True,
                "mode": "subagent_lifecycle",
                "scope_id": scope_id,
                "step_id": step_id,
                "child_session": effective_cs or None,
                "subagent_id": subagent_id,
                "role_profile": profile.name,
                "lane_key": lane_key,
                "allowed_toolsets": list(toolsets),
                "bound_claims": bound_claims,
                **toolset_report,
            }
        except lifecycle_err_cls as exc:
            logger.debug("subagent_lifecycle.launch fallback (%s): %s", scope_id, exc)
            launch_errors.append(f"subagent_lifecycle: {exc}")
        except Exception as exc:
            logger.warning("subagent_lifecycle.launch error (%s): %s", scope_id, exc)
            launch_errors.append(f"subagent_lifecycle: {exc}")
    else:
        launch_errors.append("subagent_lifecycle unavailable")

    dispatch_fn = getattr(ctx, "dispatch_tool", None)
    if callable(dispatch_fn):
        try:
            raw = dispatch_fn(
                "delegate_task",
                {"tasks": [{"goal": tagged_goal, "context": work_packet}]},
            )
            parsed = _json_loads(raw, {})
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                launch_errors.append(f"delegate_task: {parsed.get('error') or 'failed'}")
            else:
                subagent_id = str(parsed.get("subagent_id") or "")
                raw_child_sid = str(parsed.get("child_session_id") or parsed.get("session_id") or "")
                if not subagent_id and isinstance(parsed.get("tasks"), list) and parsed["tasks"]:
                    subagent_id = str(parsed["tasks"][0].get("subagent_id") or "")
                    raw_child_sid = raw_child_sid or str(parsed["tasks"][0].get("session_id") or parsed["tasks"][0].get("child_session_id") or "")
                launched_sid = _bind_launched_child(
                    conn,
                    scope_id=scope_id,
                    root_swarm_id=root_swarm_id,
                    placeholder_session=placeholder_session,
                    child_session_id=raw_child_sid,
                    subagent_id=subagent_id,
                    role_profile=profile.name,
                    parent_session=str(getattr(live_parent, "session_id", "") or caller_session or ""),
                )
                effective_cs = launched_sid or placeholder_session
                if child_env and effective_cs:
                    with contextlib.suppress(Exception):
                        _proc_tree.register_lane_env(scope_id, effective_cs, env=dict(child_env))
                if placeholder_session and subagent_id:
                    with contextlib.suppress(Exception):
                        _db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE roster SET subagent_id = ?, goal = ?, context = ?, toolsets_json = ? "
                                "WHERE scope_id = ? AND child_session IN (?, ?)",
                                (subagent_id, tagged_goal, work_packet, json.dumps(list(toolsets)), scope_id, placeholder_session, effective_cs),
                            ),
                        )
                if subagent_id or effective_cs:
                    if launched_sid:
                        _db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE steps SET subagent_id = COALESCE(NULLIF(?, ''), subagent_id), "
                                "lane_key = ?, status = CASE WHEN status = 'pending' THEN 'active' ELSE status END, "
                                "started_ts = COALESCE(started_ts, ?), "
                                "child_session = COALESCE(NULLIF(child_session, ''), ?) "
                                "WHERE scope_id = ? AND step_id = ?",
                                (subagent_id, lane_key, time.time(), effective_cs or "", scope_id, int(step_id)),
                            ),
                        )
                    else:
                        _db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE steps SET subagent_id = COALESCE(NULLIF(?, ''), subagent_id), "
                                "lane_key = ?, child_session = COALESCE(NULLIF(child_session, ''), ?) "
                                "WHERE scope_id = ? AND step_id = ?",
                                (subagent_id, lane_key, effective_cs or "", scope_id, int(step_id)),
                            ),
                        )
                _publish_lifecycle_event(
                    "lifecycle.spawn",
                    root_swarm_id,
                    scope_id,
                    effective_cs or subagent_id,
                    {"role_name": lane_key, "role_profile": profile.name, "step_id": step_id, "workstream": workstream},
                )
                signal_board_event()
                return {
                    "ok": True,
                    "launched": True,
                    "mode": "delegate_task",
                    "scope_id": scope_id,
                    "step_id": step_id,
                    "child_session": effective_cs or None,
                    "subagent_id": subagent_id or None,
                    "role_profile": profile.name,
                    "lane_key": lane_key,
                    "allowed_toolsets": list(toolsets),
                    "bound_claims": bound_claims,
                    "delegate_result": parsed or raw,
                    **toolset_report,
                }
        except Exception as exc:
            launch_errors.append(f"delegate_task: {exc}")
    else:
        launch_errors.append("delegate_task unavailable")

    _cleanup_placeholder()
    _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
    _rollback_worktree()
    return {
        "ok": False,
        "launched": False,
        "error": "; ".join(launch_errors) or "no live launch path available",
        "scope_id": scope_id,
        "step_id": step_id,
        "role_profile": profile.name,
        "lane_key": lane_key,
        "launch_spec": launch_spec,
    }

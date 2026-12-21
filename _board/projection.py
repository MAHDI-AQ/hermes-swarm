"""Top-level Board API v3 projection orchestrators: state_payload, stream_payload, and payload_for."""

from __future__ import annotations

import importlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from .room_auth import (
    API_VERSION,
    BOARD_PAGE_LIMIT,
    _conn_db_identity,
    _file_stat_sig,
    _get_schema_info,
    _resolve_plugin_version,
    _resolve_ui_prefs,
    _short,
    _slice_hash,
    _state_db_path,
    _stored_session_relation,
    _table_columns,
    board_head_seq_for_root,
    no_room,
    normalize_viewer_aliases,
    now_iso,
    refused,
    resolve_room,
)
from .telemetry_shared import (
    _event_hub_rev,
    _live_activity_snapshot,
    _live_stream_snapshots,
    _live_telemetry_payloads,
    get_live_rev,
)
from .watermarks import (
    _fetch_room_watermarks,
    _get_slice_cache_entry,
)
from .steps_overview import (
    _build_budget_summary,
    _build_steps_slice,
    _compute_pause_summary,
    _extract_oracle_project_root,
)
from .workstreams import (
    _build_overview_tasks_and_threads,
    _build_registered_workstreams_slice,
    _build_workstreams_slice,
    _resolve_active_domain_pack,
)
from .members_liveness import (
    _build_members_slice,
    _runtime_liveness_snapshot,
)
from .artifacts_board import (
    _build_artifacts_slice,
    _build_claims_and_history_slice,
    _build_messages_slice,
    _build_unified_files_slice,
    _trim_artifacts_for_payload,
)
from .blackboard import _build_blackboard_slice
from .graph_timeline import (
    _build_governance_and_races_slice,
    _build_graph_timeline_slice,
)
from .escalations import (
    _apply_escalations_cadence_and_mascot,
    _build_team_preview,
    _build_viewer_and_badges,
)
from .base_slices import (
    _build_capacity_slice,
    _compute_slice_revs,
    _load_base_room_slices,
)


def _board_bus_module(filename: str) -> Any:
    """Import one ``_bus`` submodule from a ``_board`` module (package or bare layout)."""
    try:
        from importlib import import_module

        if __package__:
            parent = __package__.rsplit(".", 1)[0]
            return import_module(f"{parent}._bus.{filename}")
        return import_module(f"_bus.{filename}")
    except Exception:
        return None


# ── Wave 28.4: 3-Tier File Brain / Lease board slice ─────────────────────────
_BRAIN_MOD_CACHE: dict[str, Any] = {}


def _brain_reset_cache() -> None:
    _BRAIN_MOD_CACHE.clear()


def _brain_modules() -> list[Any]:
    """Resolve the sibling ``_brain`` package directly (no reflection shim)."""
    pkg = str(__package__ or "")
    parent = pkg.rsplit(".", 1)[0] if "." in pkg else pkg
    candidates: list[str] = []
    if parent:
        candidates.append(f"{parent}._brain")
    for name in list(sys.modules.keys()):
        if name.endswith("._brain") and name not in candidates:
            candidates.append(name)
    for cand in ("hermes_swarm._brain", "plugin._brain", "packages.plugin._brain", "_brain"):
        if cand not in candidates:
            candidates.append(cand)
    for mname in candidates:
        mod = sys.modules.get(mname)
        if mod is not None:
            _BRAIN_MOD_CACHE["mod"] = mod
            return [mod]
    cached = _BRAIN_MOD_CACHE.get("mod")
    if cached is not None:
        return [cached]
    for mname in candidates:
        try:
            mod = importlib.import_module(mname)
        except Exception:
            mod = None
        if mod is not None:
            _BRAIN_MOD_CACHE["mod"] = mod
            return [mod]
    return []


def _brain_path_of(result: Any, keys: tuple[str, ...]) -> str:
    if isinstance(result, dict):
        for key in keys:
            val = result.get(key)
            if val:
                return str(val)
    elif isinstance(result, (str, os.PathLike)):
        return str(result)
    return ""


def _brain_scope_root(row: Any, fallback: Any = None) -> str:
    for src in (row, fallback):
        if not isinstance(src, dict):
            continue
        ls = src.get("loop_spec_json")
        if isinstance(ls, str):
            try:
                ls = json.loads(ls or "{}")
            except Exception:
                ls = {}
        elif ls is None:
            ls = src.get("loop_spec")
        if isinstance(ls, dict):
            for key in ("project_root", "cwd", "space_path"):
                val = str(ls.get(key) or "").strip()
                if val:
                    return val
        for key in ("project_root", "cwd", "space_path"):
            val = str(src.get(key) or "").strip()
            if val:
                return val
    return ""


_UI_PLACEMENT_CHOICES: tuple[str, ...] = ("sidecar", "composer", "chat")
_UI_PLACEMENT_DEFAULT = "sidecar"


def _resolve_ui_placement_pref() -> str:
    """Resolve ``ui_placement`` from loaded plugin config or ``config.yaml`` (default ``'sidecar'``)."""
    try:
        from . import room_auth as _ra
        for mod in _ra._plugin_modules():
            fn = getattr(mod, "get_ui_prefs", None)
            if callable(fn):
                try:
                    res = fn()
                    if isinstance(res, dict):
                        val = str(res.get("ui_placement") or "").strip().lower()
                        if val in _UI_PLACEMENT_CHOICES:
                            return val
                except Exception:
                    pass
            ctx = getattr(mod, "_PLUGIN_CTX", None)
            get_cfg = getattr(ctx, "get_config", None) if ctx is not None else None
            if callable(get_cfg):
                try:
                    sub = get_cfg("ui_prefs", None)
                    if isinstance(sub, dict):
                        val = str(sub.get("ui_placement") or "").strip().lower()
                        if val in _UI_PLACEMENT_CHOICES:
                            return val
                except Exception:
                    pass
                try:
                    val = str(get_cfg("ui_placement", "") or "").strip().lower()
                    if val in _UI_PLACEMENT_CHOICES:
                        return val
                except Exception:
                    pass
        cfg_path = _ra._hermes_home() / "config.yaml"
        if cfg_path.exists():
            import yaml  # type: ignore

            loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                plugins_sec = loaded.get("plugins") if isinstance(loaded.get("plugins"), dict) else {}
                sw_sec = (
                    plugins_sec.get("hermes-swarm")
                    or plugins_sec.get("hermes_swarm")
                    or loaded.get("hermes-swarm")
                    or loaded.get("hermes_swarm")
                    or {}
                )
                if isinstance(sw_sec, dict):
                    raw_val = sw_sec.get("ui_placement")
                    if raw_val is None and isinstance(sw_sec.get("ui_prefs"), dict):
                        raw_val = sw_sec["ui_prefs"].get("ui_placement")
                    val = str(raw_val or "").strip().lower()
                    if val in _UI_PLACEMENT_CHOICES:
                        return val
    except Exception:
        pass
    return _UI_PLACEMENT_DEFAULT


def _ensure_ui_placement_pref(ui_prefs: Any) -> dict[str, Any]:
    """Return a copy of ``ui_prefs`` guaranteed to carry a valid ``ui_placement`` key."""
    out = dict(ui_prefs) if isinstance(ui_prefs, dict) else {}
    cur = str(out.get("ui_placement") or "").strip().lower()
    out["ui_placement"] = cur if cur in _UI_PLACEMENT_CHOICES else _resolve_ui_placement_pref()
    return out


def _sidecar_dir_stat_sig(bus_dir: Path | None) -> tuple[Any, ...]:
    """Stat signature covering legacy ``live_state.json`` and per-writer ``live_state.*.*.json`` shards."""
    if bus_dir is None:
        return ()
    entries: list[tuple[str, Any]] = []
    try:
        legacy = bus_dir / "live_state.json"
        if legacy.exists():
            entries.append(("live_state.json", _file_stat_sig(legacy)))
        shard_paths: list[Path] = []
        with os.scandir(bus_dir) as it:
            for entry in it:
                name = entry.name
                if name.startswith("live_state.") and name.endswith(".json") and name != "live_state.json":
                    shard_paths.append(Path(entry.path))
        shard_paths.sort(key=lambda p: p.name)
        for sp in shard_paths[:64]:
            entries.append((sp.name, _file_stat_sig(sp)))
    except OSError:
        return ()
    return tuple(entries)


def _resolve_interaction_mode(active_row: Any, root_scope: Any = None) -> str:
    """Resolve ``pyramid`` vs ``room`` matching ``dashboard/routes_write._interaction_mode``."""
    for src in (active_row, root_scope):
        if not isinstance(src, dict):
            continue
        ls = src.get("loop_spec")
        if not isinstance(ls, dict):
            raw = src.get("loop_spec_json")
            if isinstance(raw, str) and raw.strip():
                try:
                    parsed = json.loads(raw)
                    ls = parsed if isinstance(parsed, dict) else {}
                except Exception:
                    ls = {}
            else:
                ls = {}
        explicit = str(ls.get("interaction_mode") or "").strip().lower()
        if explicit in ("pyramid", "room"):
            return explicit
    env = (os.environ.get("HERMES_SWARM_INTERACTION_MODE") or "").strip().lower()
    if env in ("pyramid", "room"):
        return env
    project_root = _brain_scope_root(active_row, root_scope)
    pkg = str(__package__ or "")
    parent = pkg.rsplit(".", 1)[0] if "." in pkg else pkg
    for cand in ([f"{parent}._policies.config"] if parent else []) + ["hermes_swarm._policies.config", "_policies.config"]:
        try:
            pcfg = importlib.import_module(cand)
        except Exception:
            continue
        resolver = getattr(pcfg, "resolve_interaction_mode", None)
        if callable(resolver):
            try:
                mode = str(resolver(project_root or None) or "").strip().lower()
                if mode in ("pyramid", "room"):
                    return mode
            except Exception:
                pass
            break
    for cand in ([f"{parent}.runtime_state"] if parent else []) + ["hermes_swarm.runtime_state", "runtime_state"]:
        try:
            rs = importlib.import_module(cand)
        except Exception:
            continue
        fn = getattr(rs, "get_runtime_config", None)
        if callable(fn):
            try:
                cfg = fn() or {}
                mode = str((cfg.get("interaction_mode") if isinstance(cfg, dict) else "") or "").strip().lower()
                if mode in ("pyramid", "room"):
                    return mode
            except Exception:
                pass
            break
    return "pyramid"


def _extract_reversibility_slice(
    conn: Any,
    *,
    wm: dict[str, Any],
    sc_cache: dict[str, Any] | None,
    existing_tables: set[str],
    root_swarm_id: str,
    active_scope_id: str,
    target_scope_ids: list[str],
    target_marks: str,
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """Return ``(git_landed_sha, review_receipt, attention_zones)`` for the active scope."""
    # Cancel/closed check: never surface actionable Approve & land chips or stale Yellow boilerplate on cancelled/closed runs.
    active_ls = active_row.get("loop_spec") if isinstance(active_row.get("loop_spec"), dict) else {}
    root_ls = root_scope.get("loop_spec") if isinstance(root_scope.get("loop_spec"), dict) else {}
    scope_cb = str(active_row.get("closed_by") or "").strip().lower()
    root_cb = str(root_scope.get("closed_by") or "").strip().lower()
    is_cancelled_rev = (
        scope_cb in ("cancelled", "canceled", "user_cancel", "aborted", "user_stop")
        or root_cb in ("cancelled", "canceled", "user_cancel", "aborted", "user_stop")
        or str(active_row.get("state") or "").strip().lower() in ("cancelled", "canceled")
        or bool(active_ls.get("user_stopped") or root_ls.get("user_stopped"))
    )
    receipt_wm_key = (wm["scopes"], wm["artifacts"], tuple(target_scope_ids), is_cancelled_rev)
    receipt_slot = sc_cache.get("reversibility_receipt_slot") if sc_cache is not None else None
    if receipt_slot is not None and receipt_slot[0] == receipt_wm_key:
        receipt_landed, review_receipt, attention_zones = receipt_slot[1]
    else:
        receipt_landed = ""
        review_receipt = None
        attention_zones = None
        if not is_cancelled_rev and "artifacts" in existing_tables and target_scope_ids:
            try:
                row = conn.execute(
                    f"SELECT body, meta_json FROM artifacts "
                    f"WHERE scope_id IN ({target_marks}) "
                    f"AND (LOWER(name) IN ('completion-receipt.json', 'review-receipt.json') "
                    f"     OR LOWER(type) IN ('receipt', 'completion_receipt', 'review_receipt')) "
                    f"ORDER BY id DESC LIMIT 1",
                    target_scope_ids,
                ).fetchone()
            except Exception:
                row = None
            if row is not None:
                raw_meta = row["meta_json"] if hasattr(row, "keys") else row[1]
                raw_body = row["body"] if hasattr(row, "keys") else row[0]
                meta: dict[str, Any] = {}
                if isinstance(raw_meta, str) and raw_meta.strip():
                    with _suppress():
                        parsed_m = json.loads(raw_meta)
                        if isinstance(parsed_m, dict):
                            meta = parsed_m
                body_obj: dict[str, Any] | None = None
                if isinstance(raw_body, str) and raw_body.strip():
                    with _suppress():
                        parsed_b = json.loads(raw_body)
                        if isinstance(parsed_b, dict):
                            body_obj = parsed_b
                if isinstance(body_obj, dict):
                    git_blk = body_obj.get("git") if isinstance(body_obj.get("git"), dict) else {}
                    receipt_landed = str(
                        body_obj.get("git_landed_sha")
                        or body_obj.get("landed_sha")
                        or git_blk.get("landed_sha")
                        or git_blk.get("git_landed_sha")
                        or ""
                    ).strip()
                    az = body_obj.get("attention_zones")
                    if isinstance(az, dict) and any(k in az for k in ("red", "yellow", "green", "zones")):
                        attention_zones = az
                    elif any(k in body_obj for k in ("red", "yellow", "green", "zones")):
                        attention_zones = body_obj
                    raw_proofs = body_obj.get("proof_artifacts")
                    proof_arts = (
                        [dict(p) if isinstance(p, dict) else p for p in raw_proofs[:12]]
                        if isinstance(raw_proofs, list)
                        else []
                    )
                    cost_blk = body_obj.get("cost")
                    cost_tok = int(cost_blk.get("tokens") or 0) if isinstance(cost_blk, dict) else 0
                    tele_blk = body_obj.get("telemetry") if isinstance(body_obj.get("telemetry"), dict) else {}
                    total_tok_val = int(
                        body_obj.get("total_tokens")
                        or tele_blk.get("total_tokens")
                        or cost_tok
                        or 0
                    )
                    deliv_cnt = body_obj.get("deliverables_count")
                    if deliv_cnt is None and isinstance(body_obj.get("deliverables"), list):
                        deliv_cnt = len(body_obj["deliverables"])
                    proof_cnt = body_obj.get("proof_count")
                    if proof_cnt is None:
                        proof_cnt = len(proof_arts)
                    review_receipt = {
                        "scope_id": str(body_obj.get("scope_id") or active_scope_id or ""),
                        "verified": bool(body_obj.get("verified", meta.get("verified", False))),
                        "summary": str(body_obj.get("summary") or meta.get("summary") or "")[:400],
                        "run_cmd": str(body_obj.get("run_cmd") or meta.get("run_cmd") or "")[:240],
                        "deliverables_count": int(deliv_cnt or 0),
                        "proof_count": int(proof_cnt or 0),
                        "total_tokens": total_tok_val,
                        "proof_artifacts": proof_arts,
                        "cost": cost_blk if isinstance(cost_blk, (dict, int, float)) else None,
                        "git_landed_sha": receipt_landed,
                        "git": {
                            "base_sha": str(git_blk.get("base_sha") or meta.get("base_sha") or ""),
                            "landed_sha": str(git_blk.get("landed_sha") or receipt_landed or ""),
                            "integrate_branch": str(git_blk.get("integrate_branch") or ""),
                        } if git_blk or receipt_landed else {},
                        "attention_zones": attention_zones,
                        "parked_followups": list(body_obj.get("parked_followups") or []),
                        "generated_ts": body_obj.get("generated_ts"),
                    }
                if not receipt_landed:
                    receipt_landed = str(
                        meta.get("landed_sha") or meta.get("git_landed_sha") or ""
                    ).strip()
        if sc_cache is not None:
            sc_cache["reversibility_receipt_slot"] = (
                receipt_wm_key,
                (receipt_landed, review_receipt, attention_zones),
            )

    landed_sha = ""
    if "runtime_kv" in existing_tables:
        kv_scopes: list[str] = []
        for s_cand in (active_scope_id, root_swarm_id):
            sc_s = str(s_cand or "").strip()
            if sc_s and sc_s != "all" and sc_s not in kv_scopes:
                kv_scopes.append(sc_s)
        if kv_scopes:
            try:
                kv_marks = ",".join("?" * len(kv_scopes))
                kv_rows = conn.execute(
                    f"SELECT scope_id, key, value_json FROM runtime_kv "
                    f"WHERE scope_id IN ({kv_marks}) "
                    f"AND key IN ('landed_sha', 'git_landed_sha', 'integrate_head')",
                    kv_scopes,
                ).fetchall()
                kv_map: dict[tuple[str, str], str] = {}
                for kr in kv_rows:
                    sc_k = str(kr["scope_id"] if hasattr(kr, "keys") else kr[0])
                    k_k = str(kr["key"] if hasattr(kr, "keys") else kr[1])
                    raw_v = kr["value_json"] if hasattr(kr, "keys") else kr[2]
                    val_s = ""
                    if isinstance(raw_v, str) and raw_v.strip():
                        try:
                            dec = json.loads(raw_v)
                            val_s = str(dec or "").strip() if isinstance(dec, str) else ""
                        except Exception:
                            val_s = raw_v.strip().strip('"')
                    if val_s:
                        kv_map[(sc_k, k_k)] = val_s
                for sc_k in kv_scopes:
                    for k_k in ("landed_sha", "git_landed_sha", "integrate_head"):
                        if (sc_k, k_k) in kv_map:
                            landed_sha = kv_map[(sc_k, k_k)]
                            break
                    if landed_sha:
                        break
            except Exception:
                pass
    if not landed_sha:
        landed_sha = receipt_landed
    if not landed_sha:
        for src in (active_row, root_scope):
            ls = src.get("loop_spec") if isinstance(src, dict) else None
            if isinstance(ls, dict):
                cand = str(ls.get("git_landed_sha") or ls.get("landed_sha") or "").strip()
                if cand:
                    landed_sha = cand
                    break
    if landed_sha and isinstance(review_receipt, dict) and not review_receipt.get("git_landed_sha"):
        review_receipt = {**review_receipt, "git_landed_sha": landed_sha}
    return landed_sha, review_receipt, attention_zones


def _build_brain_slice(
    conn: Any,
    scope_id: str,
    active_row: Any,
    root_scope: Any,
    raw_steps: Any,
) -> dict[str, Any]:
    """Expose Tier-1 brain + Tier-2 workstream desks + Tier-3 lease paths for the Cockpit."""
    out: dict[str, Any] = {
        "available": False,
        "scope_id": str(scope_id or ""),
        "project_root": "",
        "project_dir": "",
        "project_brain_dir": "",
        "exists": False,
        "mission_root": "",
        "mission_dir": "",
        "workstreams_dir": "",
        "workstream_dirs": {},
        "leases": [],
        "lease_count": 0,
        "leases_on_disk": 0,
        "ledger": {"path": "", "total": 0, "passed": 0, "items": []},
        "handover_path": "",
        "domains_count": 0,
    }
    try:
        mods = _brain_modules()
        brain = mods[0] if mods else None
        out["available"] = brain is not None
        project_root = _brain_scope_root(active_row, root_scope)
        out["project_root"] = project_root
        brain_dir_str = ""
        if project_root:
            dir_fn = getattr(brain, "brain_dir", None) if brain is not None else None
            if callable(dir_fn):
                try:
                    brain_dir_str = _brain_path_of(dir_fn(project_root, scope_id=scope_id), ("project_dir", "brain_dir", "path"))
                except TypeError:
                    with _suppress():
                        brain_dir_str = _brain_path_of(dir_fn(project_root), ("project_dir", "brain_dir", "path"))
                except Exception:
                    brain_dir_str = ""
            if not brain_dir_str:
                brain_dir_str = os.path.join(project_root, ".swarm", "brain")
            out["project_dir"] = brain_dir_str
            out["project_brain_dir"] = brain_dir_str
            out["exists"] = os.path.isdir(brain_dir_str)
            ledger_path_str = os.path.join(brain_dir_str, "ledger.json")
            out["ledger"]["path"] = ledger_path_str
            handover = os.path.join(brain_dir_str, "HANDOVER.md")
            out["handover_path"] = handover if os.path.isfile(handover) else ""
            domains_dir = os.path.join(brain_dir_str, "domains")
            if os.path.isdir(domains_dir):
                with _suppress():
                    out["domains_count"] = sum(
                        1 for name in os.listdir(domains_dir) if os.path.isdir(os.path.join(domains_dir, name))
                    )
            read_fn = getattr(brain, "read_ledger", None) if brain is not None else None
            if callable(read_fn):
                entries_raw: Any = None
                with _suppress():
                    entries_raw = read_fn(project_root)
                entries: list[Any] = []
                if isinstance(entries_raw, dict):
                    for key in ("items", "entries", "ledger", "requirements"):
                        if isinstance(entries_raw.get(key), list):
                            entries = list(entries_raw[key])
                            break
                elif isinstance(entries_raw, (list, tuple)):
                    entries = list(entries_raw)
                passed = sum(1 for e in entries if isinstance(e, dict) and e.get("passes"))
                out["ledger"].update(
                    {
                        "total": len(entries),
                        "passed": passed,
                        "items": [
                            {
                                "id": str(e.get("id") or ""),
                                "domain": str(e.get("domain") or ""),
                                "passes": bool(e.get("passes")),
                            }
                            for e in entries[:50]
                            if isinstance(e, dict)
                        ],
                    }
                )
        concrete_scope_id = str(scope_id or "").strip()
        if concrete_scope_id and concrete_scope_id.lower() != "all":
            mission_fn = getattr(brain, "mission_root", None) if brain is not None else None
            mission = ""
            if callable(mission_fn):
                with _suppress():
                    mission = _brain_path_of(mission_fn(None, concrete_scope_id), ("mission_root", "mission_dir", "path", "dir"))
            if not mission:
                home = str(os.environ.get("HERMES_HOME") or "").strip()
                if not home and os.name == "nt":
                    local_app = str(os.environ.get("LOCALAPPDATA") or "").strip()
                    if local_app:
                        home = os.path.join(local_app, "hermes")
                try:
                    import path_utils as _pu  # noqa: PLC0415

                    _state_root = _pu.hermes_swarm_state_root(Path(home) if home else None)
                    _cand_new = _state_root / "missions" / concrete_scope_id
                    _cand_legacy = _state_root.parent / "missions" / concrete_scope_id
                    mission = str(_cand_legacy if (not _cand_new.exists() and _cand_legacy.exists()) else _cand_new)
                except Exception:
                    if home:
                        mission = os.path.join(home, "plugin-data", "hermes-swarm", "state", "missions", concrete_scope_id)
            out["mission_root"] = mission
            out["mission_dir"] = mission
            if mission:
                out["workstreams_dir"] = os.path.join(mission, "workstreams")

        # Workstream desks + lease dirs for the scope's raw steps.
        ws_fn = getattr(brain, "workstream_dir", None) if brain is not None else None
        lease_fn = getattr(brain, "lease_dir", None) if brain is not None else None
        steps_list = [s for s in (raw_steps or []) if isinstance(s, dict)]
        scope_steps = [s for s in steps_list if str(s.get("scope_id") or scope_id) == str(scope_id or "")]
        if not scope_steps:
            scope_steps = steps_list
        ws_dirs: dict[str, str] = {}
        leases: list[dict[str, Any]] = []
        seen_lease_dirs: set[str] = set()
        _non_active_lease_statuses = frozenset({"paused", "done", "skipped", "cancelled", "canceled", "failed", "blocked"})
        for st in scope_steps:
            pkt_raw = st.get("work_packet_json")
            pkt: dict[str, Any] = {}
            if isinstance(pkt_raw, str) and pkt_raw.strip():
                try:
                    parsed = json.loads(pkt_raw)
                    if isinstance(parsed, dict):
                        pkt = parsed
                except Exception:
                    pkt = {}
            elif isinstance(pkt_raw, dict):
                pkt = pkt_raw
            ws_name = str(pkt.get("workstream") or "").strip()
            if ws_name and ws_name not in ws_dirs:
                ws_dir = ""
                if callable(ws_fn):
                    with _suppress():
                        ws_dir = _brain_path_of(
                            ws_fn(None, str(scope_id or ""), ws_name),
                            ("workstream_dir", "ws_dir", "path", "dir"),
                        )
                if not ws_dir and out["workstreams_dir"]:
                    ws_dir = os.path.join(out["workstreams_dir"], ws_name)
                ws_dirs[ws_name] = ws_dir
            step_status = str(st.get("status") or "").strip().lower()
            step_id = int(st.get("step_id") or 0)
            role = str(st.get("role_profile") or pkt.get("brain_requested_role") or pkt.get("role_profile") or "worker").strip().lower()
            if str(pkt.get("brain_seat_tier") or "").strip().lower() in ("helper", "coordinator"):
                continue
            if role in ("coordinator", "lead", "briefer", "chore", "toolsmith", "secretary", "refinery", "helper") or role.startswith("steward"):
                continue
            lease_path = str(pkt.get("brain_lease_dir") or pkt.get("lease_dir") or "").strip()
            if not lease_path and callable(lease_fn) and step_id:
                with _suppress():
                    lease_path = _brain_path_of(
                        lease_fn(None, str(scope_id or ""), step_id, role),
                        ("lease_dir", "lease_path", "path", "dir"),
                    )
            if not lease_path or lease_path in seen_lease_dirs:
                continue
            exists = os.path.isdir(lease_path)
            if not exists or step_status in _non_active_lease_statuses:
                continue
            seen_lease_dirs.add(lease_path)
            leases.append(
                {
                    "step_id": step_id,
                    "lane_key": str(st.get("lane_key") or st.get("name") or ""),
                    "role_profile": role,
                    "workstream": ws_name,
                    "lease_dir": lease_path,
                    "exists": exists,
                }
            )
        out["workstream_dirs"] = ws_dirs
        out["leases"] = leases
        out["lease_count"] = len(leases)
        out["leases_on_disk"] = sum(1 for l in leases if l.get("exists"))
    except Exception:
        pass
    return out


def _suppress():
    import contextlib

    return contextlib.suppress(Exception)


def _scope_metrics_payload(conn: Any, scope_id: str) -> dict[str, Any]:
    """OBS-09 metrics for the active scope; ``{}`` when the bus helper is unavailable."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {}
    mod = _board_bus_module("scope_ops")
    fn = getattr(mod, "scope_metrics", None) if mod is not None else None
    if not callable(fn):
        return {}
    try:
        res = fn(conn, sid, derive=False)
        return dict(res) if isinstance(res, dict) else {}
    except Exception:
        return {}


def _config_warning_payload() -> dict[str, Any]:
    """SILENT-01: config-syntax + swallowed-warning banner data for the Cockpit and CLI."""
    out: dict[str, Any] = {"yaml": "", "parse_error": None, "internal_warnings": 0, "message": ""}
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        name = str(getattr(mod, "__name__", ""))
        if not name.endswith("_hooks.config"):
            continue
        fn = getattr(mod, "dependency_status", None)
        if not callable(fn):
            continue
        try:
            dep = fn() or {}
        except Exception:
            continue
        out["yaml"] = str(dep.get("pyyaml") or "")
        out["parse_error"] = dep.get("config_parse_error") or None
        out["internal_warnings"] = int(dep.get("internal_warnings") or 0)
        if out["yaml"] == "parse_error" and isinstance(out["parse_error"], dict):
            err = out["parse_error"]
            out["message"] = (
                f"config.yaml is not valid YAML (line {err.get('line')}, column {err.get('column')}): "
                f"{err.get('problem') or 'parse error'} — plugin overrides are ignored"
            )
        elif out["yaml"] == "missing":
            out["message"] = "PyYAML is not installed: config.yaml overrides are ignored (pip install pyyaml)"
        elif out["yaml"] == "read_error":
            out["message"] = "config.yaml could not be read: plugin overrides are ignored"
        elif out["internal_warnings"]:
            out["message"] = f"{out['internal_warnings']} internal warning(s) recorded; see /state diagnostics"
        break
    # Bus-layer swallowed errors (fork/lock/column migration) live in their own ring; no SQL.
    for mod in list(sys.modules.values()):
        if mod is None or not str(getattr(mod, "__name__", "")).endswith("_bus.lineage"):
            continue
        fn = getattr(mod, "internal_warnings", None)
        if callable(fn):
            try:
                bus_warn = fn() or {}
            except Exception:
                break
            out["internal_bus"] = int(bus_warn.get("count") or 0)
            out["internal_bus_keys"] = sorted((bus_warn.get("by_area") or {}).keys())
        break
    return out


def _compute_waiting_reason(
    conn: Any,
    *,
    members_active: int,
    run_status: str,
    waiting_steps: Any,
    need_decisions: Any,
    paused_pods: Any,
    capacity: Any,
    active_row: Any,
    closed: bool,
    cancelled: bool,
    budget_summary: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """OBS-05 structured "why is nothing moving?" for the status block.

    Returns ``None`` while members are active (nothing to explain), unless the scope is
    budget-frozen. Precedence: ``budget_frozen``, ``workspace_missing``, ``scope_suspended``,
    ``awaiting_human_decision``, ``pod_paused``, ``awaiting_verdict_on_step``,
    ``provider_paused``, ``rate_limit_cooldown_Xs``, ``capacity_queued``, ``no_active_members``.
    """
    if closed or cancelled:
        return None
    steps = list(waiting_steps) if isinstance(waiting_steps, (list, tuple, set)) else []
    decisions = list(need_decisions) if isinstance(need_decisions, (list, tuple, set)) else []
    open_decisions_n = int(need_decisions) if isinstance(need_decisions, int) else len(decisions)
    waiting_steps_n = int(waiting_steps) if isinstance(waiting_steps, int) else len(steps)
    pods = [str(p) for p in (paused_pods or []) if str(p or "").strip()]
    cap = capacity if isinstance(capacity, dict) else {}
    scope_row = active_row if isinstance(active_row, dict) else {}
    scope_ls = scope_row.get("loop_spec") if isinstance(scope_row.get("loop_spec"), dict) else {}
    detail: dict[str, Any] = {"waiting_steps": waiting_steps_n, "open_decisions": open_decisions_n}

    # 0. Budget freeze (fires even while members_active > 0 so UI never hides a freeze!).
    bs = budget_summary if isinstance(budget_summary, dict) else _build_budget_summary(scope_row)
    if bs.get("budget_frozen"):
        b_key = str(bs.get("binding_limit") or "")
        b_limits = bs.get("limits") if isinstance(bs.get("limits"), dict) else {}
        b_usage = bs.get("usage") if isinstance(bs.get("usage"), dict) else {}
        usage_key_map = {
            "max_tokens": "tokens",
            "max_uncached_tokens": "uncached_tokens",
            "max_cost_usd": "cost_usd",
            "max_wall_seconds": "wall_seconds",
            "max_files_changed": "files_changed",
        }
        detail.update(
            {
                "limit_key": b_key,
                "used": b_usage.get(usage_key_map.get(b_key, "tokens")),
                "cap": b_limits.get(b_key),
                "source": str(bs.get("source") or ""),
                "freeze_reason": str(bs.get("freeze_reason") or ""),
                "freeze_action": str(bs.get("freeze_action") or "pause_workers"),
                "primary_unlocked": bool(scope_row.get("primary_unlocked") or scope_ls.get("primary_unlocked") or str(bs.get("freeze_action") or "") != "pause_all"),
            }
        )
        return {"code": "budget_frozen", "label": "Paused at token/cost limit", "detail": detail}

    try:
        active = int(members_active or 0)
    except (TypeError, ValueError):
        active = 0
    if active > 0:
        return None

    # 1. a vanished project_root pauses the swarm (LIFE2-07 writes watchdog_state_json).
    raw_wd = scope_row.get("watchdog_state_json")
    if isinstance(raw_wd, str) and "workspace_missing" in raw_wd:
        detail["project_root"] = ""
        try:
            wd = json.loads(raw_wd)
            if isinstance(wd, dict):
                detail["project_root"] = str((wd.get("workspace_missing") or {}).get("project_root") or "")
        except Exception:
            pass
        return {"code": "workspace_missing", "label": "Project folder is missing", "detail": detail}
    if scope_row.get("state") in ("paused", "suspended") or scope_row.get("suspended") or scope_ls.get("suspended"):
        s_reason = str(scope_row.get("suspend_reason") or scope_ls.get("suspend_reason") or "").strip()
        if s_reason:
            detail["suspend_reason"] = s_reason
        s_by = str(scope_row.get("suspended_by") or scope_ls.get("suspended_by") or "").strip()
        if s_by:
            detail["suspended_by"] = s_by
        detail["primary_unlocked"] = bool(scope_row.get("primary_unlocked") or scope_ls.get("primary_unlocked"))
        return {"code": "scope_suspended", "label": "Swarm is paused", "detail": detail}
    # 2. a human decision is the only thing that can unblock the room.
    if decisions or open_decisions_n > 0:
        detail["step_ids"] = [int(d.get("step_id") or 0) for d in decisions[:5] if isinstance(d, dict)]
        return {"code": "awaiting_human_decision", "label": "Waiting for your decision", "detail": detail}
    # 3. an operator-paused pod explains pending steps in that pod.
    if pods and (steps or waiting_steps_n > 0):
        detail["paused_pods"] = pods[:10]
        return {"code": "pod_paused", "label": f"Pod paused: {', '.join(pods[:3])}", "detail": detail}
    # 4. steps parked on a missing verdict/evidence gate.
    if steps or waiting_steps_n > 0:
        detail["step_ids"] = [int(s.get("step_id") or 0) for s in steps[:5] if isinstance(s, dict)]
        detail["statuses"] = sorted({str(s.get("status") or "") for s in steps if isinstance(s, dict)})
        detail["stopped_steps"] = [
            {
                "step_id": int(s.get("step_id") or 0),
                "name": str(s.get("name") or ""),
                "status": str(s.get("status") or ""),
                "reason": str(s.get("stop_reason") or ""),
            }
            for s in steps[:8]
            if isinstance(s, dict) and str(s.get("status") or "").lower() in ("failed", "blocked", "skipped", "cancelled", "canceled")
        ]
        return {"code": "awaiting_verdict_on_step", "label": "Waiting for a verdict", "detail": detail}
    # 5. provider-level pauses and cooldowns (reported by the capacity governor / runtime).
    try:
        cooldown = float(cap.get("rate_limit_cooldown_s") or cap.get("cooldown_s") or 0.0)
    except (TypeError, ValueError):
        cooldown = 0.0
    if cap.get("provider_paused"):
        detail["provider"] = str(cap.get("provider") or "")
        return {"code": "provider_paused", "label": "Provider paused", "detail": detail}
    if cooldown > 0:
        detail["cooldown_s"] = int(round(cooldown))
        return {
            "code": f"rate_limit_cooldown_{int(round(cooldown))}s",
            "label": f"Rate limit cooldown ({int(round(cooldown))}s)",
            "detail": detail,
        }
    # 6. admitted but waiting on a slot.
    try:
        queued = int(cap.get("queued") or 0)
    except (TypeError, ValueError):
        queued = 0
    if queued > 0:
        detail["queued"] = queued
        return {"code": "capacity_queued", "label": f"Queued for a slot ({queued})", "detail": detail}
    # 7. honest fallback: nothing is wrong, nothing is running.
    detail["run_status"] = str(run_status or "")
    return {"code": "no_active_members", "label": "No active members", "detail": detail}


def state_payload(
    conn: Any,
    root_swarm_id: str,
    viewer: str = "",
    scope_id: str = "",
    feed_limit: int = BOARD_PAGE_LIMIT,
    board_before: int = 0,
    board_limit: int = 0,
    viewer_aliases: tuple[str, ...] | list[str] | set[str] | None = None,
) -> dict:
    """Everything the v7.0 board renders for ``root_swarm_id`` and ``active_scope``."""
    now = time.time()
    cur_pid = os.getpid()
    req_scope = (scope_id or "").strip()
    req_scope_key = req_scope or root_swarm_id
    eff_board_before = max(0, int(board_before or 0))
    eff_board_limit = max(1, min(int(board_limit or feed_limit or BOARD_PAGE_LIMIT), 500))

    db_key, db_ino = _conn_db_identity(conn)
    schema_info = _get_schema_info(conn, db_key, db_ino)
    existing_tables, cols_map = schema_info
    scope_cols = cols_map.get("scopes") or _table_columns(conn, "scopes")
    step_cols = cols_map.get("steps") or _table_columns(conn, "steps")
    roster_cols = cols_map.get("roster") or _table_columns(conn, "roster")
    msg_cols = cols_map.get("messages") or _table_columns(conn, "messages")
    art_cols = cols_map.get("artifacts") or _table_columns(conn, "artifacts")

    # Single-roundtrip read-only watermark query across all room tables
    wm = _fetch_room_watermarks(conn, root_swarm_id, None, now=now, schema_info=schema_info)
    if wm["scopes"][0].startswith("0|") or not wm["scopes"][0]:
        return no_room(viewer)

    all_wm_tuple = (
        wm["scopes"],
        wm["steps"],
        wm["roster"],
        wm["messages"],
        wm["claims"],
        wm["artifacts"],
        wm["facts_reviews"],
        wm["governance"],
        wm.get("workstreams", ("0",)),
    )
    sc_cache = _get_slice_cache_entry(db_key, db_ino, root_swarm_id, req_scope_key)

    live_rev, raw_live_activity = _live_activity_snapshot()
    hub_rev = _event_hub_rev(root_swarm_id)
    rt_liveness = _runtime_liveness_snapshot()
    ui_prefs = _ensure_ui_placement_pref(_resolve_ui_prefs())
    state_db_sig = _file_stat_sig(_state_db_path())
    bus_dir_path = Path(db_key).parent if (db_key and db_key != ":memory:") else None
    sidecar_sig = _sidecar_dir_stat_sig(bus_dir_path)
    viewer_key = (str(viewer or "").strip(), tuple(normalize_viewer_aliases(*(viewer_aliases or ()))))

    # Fast-path full payload cache hit (0 rebuild SQL queries when watermarks & live state unchanged!)
    if sc_cache is not None:
        cached_full = sc_cache.get("full_payload_slot")
        if cached_full is not None:
            c_wm, c_ctx_key, c_sids, c_has_active, c_payload = cached_full
            if c_wm == all_wm_tuple:
                c_streams = _live_stream_snapshots(c_sids)
                c_streams_sig = tuple(
                    (
                        k,
                        v.get("phase"),
                        v.get("active_tool_name"),
                        v.get("active_tool_kind"),
                        len(v.get("active_tools") or {}),
                        v.get("stream_gen"),
                        v.get("seq"),
                        v.get("iter_seq"),
                    )
                    for k, v in sorted(c_streams.items())
                )
                c_live_tele_sig = _slice_hash(_live_telemetry_payloads(root_swarm_id))
                c_rt_sig = (
                    str(rt_liveness.get("boot_epoch_id") or ""),
                    tuple(sorted(str(x) for x in (rt_liveness.get("active_sessions") or ()) if x)),
                    tuple(sorted(str(x) for x in (rt_liveness.get("subagent_registry_active") or ()) if x)),
                )
                c_proj_root = str(sc_cache.get("_proj_root") or "")
                c_mode_sig = (
                    (os.environ.get("HERMES_SWARM_INTERACTION_MODE") or "").strip().lower(),
                    _file_stat_sig(Path(c_proj_root) / ".swarm" / "project.yaml") if c_proj_root else None,
                    _resolve_interaction_mode({"project_root": c_proj_root} if c_proj_root else {}),
                )
                cur_ctx_key = (
                    viewer_key,
                    eff_board_before,
                    eff_board_limit,
                    live_rev,
                    hub_rev,
                    _slice_hash(raw_live_activity),
                    c_streams_sig,
                    c_live_tele_sig,
                    state_db_sig,
                    sidecar_sig,
                    c_rt_sig,
                    _slice_hash(ui_prefs),
                    c_mode_sig,
                )
                if cur_ctx_key == c_ctx_key and (not c_has_active or (now - float(sc_cache.get("_full_ts") or 0.0)) < 1.0):
                    return {**c_payload, "generated_at": now_iso()}


    base = _load_base_room_slices(
        conn,
        now=now,
        cur_pid=cur_pid,
        db_key=db_key,
        wm=wm,
        sc_cache=sc_cache,
        scope_cols=scope_cols,
        step_cols=step_cols,
        roster_cols=roster_cols,
        msg_cols=msg_cols,
        root_swarm_id=root_swarm_id,
        req_scope=req_scope,
        live_rev=live_rev,
        raw_live_activity=raw_live_activity,
    )
    if base is None:
        return no_room(viewer)

    all_scope_ids = base["all_scope_ids"]
    raw_scopes = base["raw_scopes"]
    scope_map = base["scope_map"]
    root_scope = base["root_scope"]
    all_steps_dicts = base["all_steps_dicts"]
    steps_by_scope = base["steps_by_scope"]
    step_by_id = base["step_by_id"]
    step_names_by_id = base["step_names_by_id"]
    all_roster_rows = base["all_roster_rows"]
    live_rev = base["live_rev"]
    root_owner = base["root_owner"]
    root_owner_aliases = base["root_owner_aliases"]
    children_by_parent = base["children_by_parent"]
    child_scope_by_parent_step = base["child_scope_by_parent_step"]
    subtree_cost = base["subtree_cost"]
    scopes_tree = base["scopes_tree"]
    tree_counts = base["tree_counts"]
    is_all_scopes = base["is_all_scopes"]
    active_row = base["active_row"]
    active_scope_id = base["active_scope_id"]
    target_scope_ids = base["target_scope_ids"]
    target_marks = base["target_marks"]
    root_cancelled = base["root_cancelled"]
    scope_cancelled = base["scope_cancelled"]
    active_scope = base["active_scope"]
    identity = base["identity"]
    has_distinct_coord = identity["has_distinct_coord"]
    root_label = identity["root_label"]
    role_label_by_session = identity["role_label_by_session"]
    role_profile_by_session = identity["role_profile_by_session"]
    tip_to_canonical = identity["tip_to_canonical"]
    resolve_identity = identity["resolve_identity"]
    resolve_label = identity["resolve_label"]
    roster_rows = base["roster_rows"]
    model_query_sessions = base["model_query_sessions"]
    any_roster_active = base["any_roster_active"]
    bin_start_ts = base["bin_start_ts"]
    bin_end_ts = base["bin_end_ts"]
    session_models = base["session_models"]
    state_msg_ts = base["state_msg_ts"]
    live_streams = base["live_streams"]
    session_tele = base["session_tele"]
    cache_efficiency = base["cache_efficiency"]
    live_tool_stats = base["live_tool_stats"]
    bseq_by_id = base["bseq_by_id"]
    board_head_seq = base["board_head_seq"]
    last_msg_by_sender = base["last_msg_by_sender"]
    cursor_max_by_session = base["cursor_max_by_session"]
    unread_by_session = base["unread_by_session"]

    mem_res = _build_members_slice(
        conn,
        now=now,
        cur_pid=cur_pid,
        wm=wm,
        sc_cache=sc_cache,
        existing_tables=existing_tables,
        is_all_scopes=is_all_scopes,
        active_scope_id=active_scope_id,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        scope_map=scope_map,
        root_scope=root_scope,
        roster_rows=roster_rows,
        all_steps_dicts=all_steps_dicts,
        steps_by_scope=steps_by_scope,
        tip_to_canonical=tip_to_canonical,
        resolve_identity=resolve_identity,
        session_models=session_models,
        live_streams=live_streams,
        raw_live_activity=raw_live_activity,
        session_tele=session_tele,
        last_msg_by_sender=last_msg_by_sender,
        cursor_max_by_session=cursor_max_by_session,
        unread_by_session=unread_by_session,
        rt_liveness=rt_liveness,
    )
    claims_wm_key = mem_res["claims_wm_key"]
    raw_active_claims = mem_res["raw_active_claims"]
    lookup_lock_holder = mem_res["lookup_lock_holder"]
    ann_counts_by_art = mem_res["ann_counts_by_art"]
    active_steps_raw = mem_res["active_steps_raw"]
    step_state_by_child = mem_res["step_state_by_child"]
    member_steps_map = mem_res["member_steps_map"]
    rt_boot_epoch = mem_res["rt_boot_epoch"]
    members = mem_res["members"]

    art_res = _build_artifacts_slice(
        conn,
        wm=wm,
        sc_cache=sc_cache,
        art_cols=art_cols,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        scope_map=scope_map,
        root_scope=root_scope,
        role_label_by_session=role_label_by_session,
        tip_to_canonical=tip_to_canonical,
        lookup_lock_holder=lookup_lock_holder,
        ann_counts_by_art=ann_counts_by_art,
    )
    artifacts = art_res["artifacts"]
    artifacts_by_message_id = art_res["artifacts_by_message_id"]
    evidence_steps = art_res["evidence_steps"]
    verdict_steps = art_res["verdict_steps"]
    check_items_raw = art_res["check_items_raw"]
    checks_by_producer = art_res["checks_by_producer"]
    deliverables_by_producer = art_res["deliverables_by_producer"]
    research_notes_by_producer = art_res["research_notes_by_producer"]
    total_research_notes = art_res["total_research_notes"]
    verdict_outcomes_by_producer = art_res["verdict_outcomes_by_producer"]
    verdicts_list = art_res["verdicts_list"]
    latest_verdict_by_step = art_res["latest_verdict_by_step"]
    files_prose_map = art_res["files_prose_map"]
    failed_verdicts_total = art_res["failed_verdicts_total"]
    deliverable_cnt_by_step = art_res["deliverable_cnt_by_step"]
    raw_ev_cnt_by_step = art_res["raw_ev_cnt_by_step"]
    total_raw_evidence = art_res["total_raw_evidence"]

    steps = _build_steps_slice(
        now=now,
        is_all_scopes=is_all_scopes,
        active_steps_raw=active_steps_raw,
        scope_map=scope_map,
        root_scope=root_scope,
        child_scope_by_parent_step=child_scope_by_parent_step,
        steps_by_scope=steps_by_scope,
        subtree_cost=subtree_cost,
        role_label_by_session=role_label_by_session,
        latest_verdict_by_step=latest_verdict_by_step,
    )

    msg_res = _build_messages_slice(
        conn,
        wm=wm,
        sc_cache=sc_cache,
        msg_cols=msg_cols,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        scope_map=scope_map,
        root_scope=root_scope,
        bseq_by_id=bseq_by_id,
        resolve_identity=resolve_identity,
        artifacts_by_message_id=artifacts_by_message_id,
        eff_board_before=eff_board_before,
        eff_board_limit=eff_board_limit,
    )
    total_messages = msg_res["total_messages"]
    scope_msg_max = msg_res["scope_msg_max"]
    scope_bseq_max = msg_res["scope_bseq_max"]
    board_has_older = msg_res["board_has_older"]
    board_oldest_id = msg_res["board_oldest_id"]
    messages = msg_res["messages"]
    timeline_messages = msg_res["timeline_messages"]
    esc_messages = msg_res["esc_messages"]
    ctx_msg_count = msg_res["ctx_msg_count"]
    extra_pins_cached = msg_res["extra_pins_cached"]

    claims, claim_history = _build_claims_and_history_slice(
        conn,
        now=now,
        sc_cache=sc_cache,
        claims_wm_key=claims_wm_key,
        existing_tables=existing_tables,
        cols_map=cols_map,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        scope_map=scope_map,
        root_scope=root_scope,
        raw_active_claims=raw_active_claims,
        resolve_label=resolve_label,
    )

    ov_res = _build_overview_tasks_and_threads(
        active_row=active_row,
        root_scope=root_scope,
        active_scope_id=active_scope_id,
        is_all_scopes=is_all_scopes,
        all_scope_ids=all_scope_ids,
        children_by_parent=children_by_parent,
        scope_map=scope_map,
        steps_by_scope=steps_by_scope,
        steps=steps,
        members=members,
        evidence_steps=evidence_steps,
    )
    va = ov_res["va"]
    root_va = ov_res["root_va"]
    goal = ov_res["goal"]
    overview_tasks = ov_res["overview_tasks"]
    overview_threads = ov_res["overview_threads"]

    esc_res = _apply_escalations_cadence_and_mascot(
        conn,
        now=now,
        wm=wm,
        sc_cache=sc_cache,
        existing_tables=existing_tables,
        msg_cols=msg_cols,
        active_row=active_row,
        root_scope=root_scope,
        root_label=root_label,
        root_owner_aliases=root_owner_aliases,
        has_distinct_coord=has_distinct_coord,
        role_profile_by_session=role_profile_by_session,
        scope_map=scope_map,
        scope_cancelled=scope_cancelled,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        tip_to_canonical=tip_to_canonical,
        resolve_identity=resolve_identity,
        members=members,
        steps=steps,
        member_steps_map=member_steps_map,
        step_state_by_child=step_state_by_child,
        esc_messages=esc_messages,
        timeline_messages=timeline_messages,
        ctx_msg_count=ctx_msg_count,
        state_msg_ts=state_msg_ts,
        bin_start_ts=bin_start_ts,
        bin_end_ts=bin_end_ts,
        goal=goal,
        overview_tasks=overview_tasks,
    )
    closed = esc_res["closed"]
    root_closed = esc_res["root_closed"]
    human_escalations = esc_res["human_escalations"]
    internal_escalations = esc_res["internal_escalations"]
    escalations_resolved = esc_res["escalations_resolved"]
    pending_approvals_all = esc_res["pending_approvals_all"]
    pending_approvals_early = esc_res["pending_approvals_early"]
    needs_you = esc_res["needs_you"]
    goal_title = esc_res["goal_title"]
    goal_subtitle = esc_res["goal_subtitle"]
    cancelled_cnt = esc_res["cancelled_cnt"]
    summary_progress = esc_res["summary_progress"]

    active_domain_pack = _resolve_active_domain_pack(active_row, root_scope, goal)
    workstreams, coord_member, member_by_session = _build_workstreams_slice(
        members=members,
        steps=steps,
        messages=messages,
        raw_scopes=raw_scopes,
        scope_map=scope_map,
        root_scope=root_scope,
        active_row=active_row,
        active_scope_id=active_scope_id,
        is_all_scopes=is_all_scopes,
        scope_cancelled=scope_cancelled,
        root_owner=root_owner,
        steps_by_scope=steps_by_scope,
        step_by_id=step_by_id,
        active_domain_pack=active_domain_pack,
        deliverable_cnt_by_step=deliverable_cnt_by_step,
        raw_ev_cnt_by_step=raw_ev_cnt_by_step,
    )
    team_preview = _build_team_preview(members)
    registered_workstreams = _build_registered_workstreams_slice(
        conn,
        active_scope_id,
        steps=steps,
        members=members,
    )
    project_root_val = _brain_scope_root(active_row, root_scope)
    scope_scratch_dirs: list[str] = []
    try:
        import path_utils as _pu_sc  # noqa: PLC0415

        _s_roots = [_pu_sc.hermes_swarm_state_root(), _pu_sc.swarm_bus_root()]
    except Exception:
        _s_roots = []
    _vis_env = str(os.environ.get("HERMES_SWARM_VISUAL_DIR") or "").strip()
    if _vis_env:
        _s_roots.append(Path(_vis_env))
    _sc_cands = [s for s in dict.fromkeys([active_scope_id, root_swarm_id]) if s and s != "all"]
    for _sr in _s_roots:
        for _sc_id in _sc_cands:
            for _sub in (_sr / "scratch" / _sc_id, _sr / _sc_id):
                try:
                    if _sub.is_dir():
                        _sp = str(_sub.resolve())
                        if _sp not in scope_scratch_dirs:
                            scope_scratch_dirs.append(_sp)
                except OSError:
                    continue
    deliverables, claims_summary, files_payload = _build_unified_files_slice(
        claims=claims,
        artifacts=artifacts,
        claim_history=claim_history,
        total_raw_evidence=total_raw_evidence,
        files_prose_map=files_prose_map,
        timeline_messages=timeline_messages,
        lookup_lock_holder=lookup_lock_holder,
        ann_counts_by_art=ann_counts_by_art,
        project_root=project_root_val,
        scratch_dirs=tuple(scope_scratch_dirs),
    )
    bb_res = _build_blackboard_slice(
        conn,
        wm=wm,
        sc_cache=sc_cache,
        existing_tables=existing_tables,
        roster_cols=roster_cols,
        viewer=viewer,
        viewer_aliases=viewer_aliases,
        root_owner=root_owner,
        root_label=root_label,
        active_scope_id=active_scope_id,
        active_row=active_row,
        va=va,
        root_va=root_va,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        all_roster_rows=all_roster_rows,
        tip_to_canonical=tip_to_canonical,
        resolve_label=resolve_label,
        timeline_messages=timeline_messages,
        extra_pins_cached=extra_pins_cached,
        check_items_raw=check_items_raw,
        steps=steps,
        human_escalations=human_escalations,
        internal_escalations=internal_escalations,
        escalations_resolved=escalations_resolved,
    )
    bb_facts = bb_res["bb_facts"]
    bb_reviews = bb_res["bb_reviews"]
    bb_contracts = bb_res["bb_contracts"]
    bb_checks = bb_res["bb_checks"]
    blackboard_payload = bb_res["blackboard_payload"]

    overview = {
        "goal": goal,
        "goal_title": goal_title,
        "goal_subtitle": goal_subtitle,
        "vision_anchor": va or root_va,
        "scope_cancelled": scope_cancelled,
        "summary_progress": summary_progress,
        "workstreams": workstreams,
        "workstream_records": registered_workstreams,
        "team_preview": team_preview,
        "claims_summary": claims_summary,
        "cache_hit_pct": cache_efficiency["cache_hit_pct"],
        "telemetry_summary": cache_efficiency,
        "tasks": overview_tasks,
        "threads": overview_threads,
        "needs_you": needs_you,
    }

    vb_res = _build_viewer_and_badges(
        conn,
        now=now,
        wm=wm,
        sc_cache=sc_cache,
        viewer=viewer,
        viewer_aliases=viewer_aliases,
        root_owner=root_owner,
        root_owner_aliases=root_owner_aliases,
        active_row=active_row,
        root_scope=root_scope,
        active_scope_id=active_scope_id,
        is_all_scopes=is_all_scopes,
        closed=closed,
        scope_cancelled=scope_cancelled,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        cursor_max_by_session=cursor_max_by_session,
        members=members,
        member_by_session=member_by_session,
        team_preview=team_preview,
        workstreams=workstreams,
        steps=steps,
        member_steps_map=member_steps_map,
        tip_to_canonical=tip_to_canonical,
        bb_reviews=bb_reviews,
        bb_contracts=bb_contracts,
        bb_facts=bb_facts,
        bb_checks=bb_checks,
        live_tool_stats=live_tool_stats,
        checks_by_producer=checks_by_producer,
        deliverables_by_producer=deliverables_by_producer,
        research_notes_by_producer=research_notes_by_producer,
        total_research_notes=total_research_notes,
        verdict_outcomes_by_producer=verdict_outcomes_by_producer,
        verdict_steps=verdict_steps,
        failed_verdicts_total=failed_verdicts_total,
        deliverables=deliverables,
        human_escalations=human_escalations,
        internal_escalations=internal_escalations,
        summary_progress=summary_progress,
        goal=goal,
        cache_efficiency=cache_efficiency,
    )
    eff_viewer = vb_res["eff_viewer"]
    is_primary = vb_res["is_primary"]
    viewer_role = vb_res["viewer_role"]
    viewer_unread = vb_res["viewer_unread"]
    viewer_last_read = vb_res["viewer_last_read"]
    members_active = vb_res["members_active"]
    members_pending = vb_res["members_pending"]
    run_status = vb_res["run_status"]
    overview["mission_phase"] = vb_res["mission_phase"]
    overview["swarm_badges"] = vb_res["swarm_badges"]
    waiting_steps = vb_res["waiting_steps"]
    need_decisions = vb_res["need_decisions"]
    metrics = vb_res["metrics"]

    graph_res = _build_graph_timeline_slice(
        now=now,
        closed=closed,
        root_closed=root_closed,
        scope_cancelled=scope_cancelled,
        root_cancelled=root_cancelled,
        root_owner=root_owner,
        root_label=root_label,
        root_scope=root_scope,
        active_row=active_row,
        coord_member=coord_member,
        workstreams=workstreams,
        members=members,
        steps=steps,
        overview_tasks=overview_tasks,
        summary_progress=summary_progress,
        cancelled_cnt=cancelled_cnt,
        needs_you=needs_you,
        last_msg_by_sender=last_msg_by_sender,
        session_tele=session_tele,
        tip_to_canonical=tip_to_canonical,
        step_names_by_id=step_names_by_id,
        timeline_messages=timeline_messages,
        resolve_label=resolve_label,
    )
    graph_payload = graph_res["graph_payload"]
    dep_edges = graph_res["dep_edges"]
    timeline_lanes = graph_res["timeline_lanes"]
    critical_path_steps = graph_res["critical_path_steps"]

    root_swarm_info = {
        "id": str(root_scope["root_swarm_id"]),
        "short": _short(str(root_scope["root_swarm_id"])),
        "owner": root_owner,
        "owner_short": _short(root_owner),
        "parent": root_owner,
        "parent_short": _short(root_owner),
    }

    campaign_summary, v19_meta, v20_meta = _build_governance_and_races_slice(
        conn,
        wm=wm,
        sc_cache=sc_cache,
        existing_tables=existing_tables,
        scope_cols=scope_cols,
        target_scope_ids=target_scope_ids,
        root_scope=root_scope,
        active_scope_id=active_scope_id,
        active_row=active_row,
        artifacts=artifacts,
        goal_text=str(overview.get("goal") or ""),
        db_key=db_key,
        db_ino=db_ino,
        pending_approvals_all=pending_approvals_all,
        steps=steps,
    )

    trimmed_artifacts = _trim_artifacts_for_payload(artifacts, max_evidence=30)
    plugin_ver = _resolve_plugin_version()
    orphaned_sessions = [m["session"] for m in members if m.get("orphaned")]
    stalled_sessions = [m["session"] for m in members if m.get("stalled")]
    eff_pending_approvals = [] if (closed or root_closed) else list(pending_approvals_early)

    watermark, eff_live_rev, slice_revs, rev = _compute_slice_revs(
        wm=wm,
        all_wm_tuple=all_wm_tuple,
        scope_msg_max=scope_msg_max,
        board_head_seq=board_head_seq,
        live_rev=live_rev,
        hub_rev=hub_rev,
        eff_board_before=eff_board_before,
        total_messages=total_messages,
        messages=messages,
        members=members,
        steps=steps,
        scopes_tree=scopes_tree,
        active_scope=active_scope,
        tree_counts=tree_counts,
        overview=overview,
        claims_summary=claims_summary,
        claim_history=claim_history,
        team_preview=team_preview,
        workstreams=workstreams,
        needs_you=needs_you,
        human_escalations=human_escalations,
        internal_escalations=internal_escalations,
        ui_prefs=ui_prefs,
        graph_payload=graph_payload,
        dep_edges=dep_edges,
        timeline_lanes=timeline_lanes,
        critical_path_steps=critical_path_steps,
        files_payload=files_payload,
        blackboard_payload=blackboard_payload,
        raw_live_activity=raw_live_activity,
        cache_efficiency=cache_efficiency,
        trimmed_artifacts=trimmed_artifacts,
        verdicts_list=verdicts_list,
        campaign_summary=campaign_summary,
        v19_meta=v19_meta,
        v20_meta=v20_meta,
        eff_pending_approvals=eff_pending_approvals,
    )

    # V25.8: logical capacity is process state, not a SQLite slice — the rev
    # hash keeps the panel in sync when only admission state changed.
    capacity_payload = _build_capacity_slice(root_swarm_id)
    slice_revs["capacity"] = _slice_hash(capacity_payload)

    # Canonical budget_summary for every regular and campaign scope (Iter 7 spec §3).
    created_ts_bs = float(active_row.get("created_ts") or 0.0)
    end_ts_bs = float(active_row.get("closed_ts") or now) if (closed or root_closed or scope_cancelled) else now
    wall_s_bs = max(0.0, end_ts_bs - created_ts_bs) if created_ts_bs > 0.0 else None
    budget_summary = _build_budget_summary(
        active_row,
        cost_usd=active_scope.get("cost_usd"),
        token_summary=cache_efficiency,
        wall_seconds=wall_s_bs,
    )
    oracle_project_root = _extract_oracle_project_root(active_row) or _extract_oracle_project_root(root_scope)
    root_mismatch = bool(
        project_root_val
        and oracle_project_root
        and os.path.normcase(os.path.normpath(project_root_val)) != os.path.normcase(os.path.normpath(oracle_project_root))
    )
    active_scope["budget_summary"] = budget_summary
    active_scope["project_root"] = project_root_val
    active_scope["oracle_project_root"] = oracle_project_root
    active_scope["root_mismatch"] = root_mismatch

    # OBS-05 / OBS-09 / SILENT-01: "why is nothing moving?", per-scope self-metrics and the config
    # warning banner are all backend facts, so every client (Desktop, /swarm status, CLI) reads one
    # answer instead of re-deriving it.
    waiting_step_rows = [s for s in steps if str(s.get("status") or "").lower() == "waiting"]
    waiting_reason = _compute_waiting_reason(
        conn,
        members_active=members_active,
        run_status=run_status,
        waiting_steps=waiting_step_rows,
        need_decisions=human_escalations,
        paused_pods=v20_meta.get("paused_pods") or [],
        capacity=capacity_payload,
        active_row=active_row,
        closed=bool(closed or root_closed),
        cancelled=bool(scope_cancelled or root_cancelled),
        budget_summary=budget_summary,
    )
    concrete_scope_id = (
        str(root_swarm_id or "").strip()
        if (not active_scope_id or str(active_scope_id).strip().lower() == "all")
        else str(active_scope_id).strip()
    )
    mission_last_progress = (
        (overview.get("mission_phase") or {}).get("last_progress_ts")
        if isinstance(overview.get("mission_phase"), dict)
        else None
    )
    pause_summary = _compute_pause_summary(
        conn,
        concrete_scope_id,
        active_row=active_row,
        root_scope=root_scope,
        steps=steps,
        budget_summary=budget_summary,
        waiting_reason=waiting_reason,
        closed=bool(closed or root_closed),
        cancelled=bool(scope_cancelled or root_cancelled),
        last_progress_ts=mission_last_progress,
        now=now,
        sc_cache=sc_cache,
        cache_key=(wm["scopes"], wm["steps"]),
    )
    active_scope["pause_summary"] = pause_summary
    active_scope["stop_reasons"] = list(pause_summary.get("stopped_steps") or [])
    if pause_summary.get("paused") and isinstance(waiting_reason, dict) and not (waiting_reason.get("detail") or {}).get("stopped_steps") and pause_summary.get("stopped_steps"):
        waiting_reason.setdefault("detail", {})["stopped_steps"] = list(pause_summary["stopped_steps"])
    scope_metrics_payload = _scope_metrics_payload(conn, concrete_scope_id)
    config_warnings = _config_warning_payload()
    brain_payload = _build_brain_slice(
        conn,
        concrete_scope_id,
        active_row,
        root_scope,
        all_steps_dicts or steps,
    )
    git_landed_sha, review_receipt, attention_zones = _extract_reversibility_slice(
        conn,
        wm=wm,
        sc_cache=sc_cache,
        existing_tables=existing_tables,
        root_swarm_id=root_swarm_id,
        active_scope_id=active_scope_id,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        active_row=active_row,
        root_scope=root_scope,
    )
    interaction_mode = _resolve_interaction_mode(active_row, root_scope)
    if git_landed_sha:
        active_scope["git_landed_sha"] = git_landed_sha
    if review_receipt is not None:
        active_scope["review_receipt"] = review_receipt
        active_scope["completion_receipt"] = review_receipt
    if attention_zones is not None:
        active_scope["attention_zones"] = attention_zones
    active_scope["interaction_mode"] = interaction_mode
    outbox_pending_count = len(pending_approvals_all)

    # Hash structural pause_summary fields (never ticking age_s/idle_seconds).
    slice_revs["waiting_reason"] = _slice_hash(
        (
            waiting_reason,
            bool(pause_summary.get("paused")),
            pause_summary.get("kind"),
            pause_summary.get("reason_code"),
            pause_summary.get("reason"),
            pause_summary.get("actor"),
            pause_summary.get("since_ts"),
            bool(pause_summary.get("primary_unlocked")),
            bool(pause_summary.get("user_owned")),
            pause_summary.get("stopped_steps"),
        )
    )
    # Key budget slice strictly on structural limit/status/oracle fields so pure telemetry
    # ticks (wall_seconds / token counters) dirty ONLY slice_revs["telemetry"].
    slice_revs["budget"] = _slice_hash(
        (
            bool(budget_summary.get("unlimited")),
            budget_summary.get("status"),
            bool(budget_summary.get("budget_frozen")),
            budget_summary.get("binding_limit"),
            bool(budget_summary.get("reserve_locked")),
            budget_summary.get("freeze_reason"),
            budget_summary.get("freeze_action"),
            budget_summary.get("limits"),
            oracle_project_root,
        )
    )
    slice_revs["scope_metrics"] = _slice_hash(scope_metrics_payload)
    slice_revs["brain"] = _slice_hash(brain_payload)
    slice_revs["workstreams"] = _slice_hash(registered_workstreams)
    slice_revs["reversibility"] = _slice_hash((git_landed_sha, review_receipt, attention_zones))
    slice_revs["outbox"] = _slice_hash(outbox_pending_count)
    slice_revs["interaction_mode"] = _slice_hash(interaction_mode)
    rev = _slice_hash((rev, tuple(sorted(slice_revs.items()))))

    payload_out = {
        "ok": True,
        "v": API_VERSION,
        "plugin_version": plugin_ver,
        "generated_at": now_iso(),
        "rev": rev,
        "live_rev": eff_live_rev,
        "slice_revs": slice_revs,
        "interaction_mode": interaction_mode,
        "git_landed_sha": git_landed_sha,
        "review_receipt": review_receipt,
        "completion_receipt": review_receipt,
        "outbox_pending_count": outbox_pending_count,
        "attention_zones": attention_zones,
        "capacity": capacity_payload,
        "brain": brain_payload,
        "workstream_records": registered_workstreams,
        "ui_prefs": ui_prefs,
        "campaign": campaign_summary,
        "domain_pack": v19_meta["domain_pack"],
        "audit_chain_status": v19_meta["audit_chain_status"],
        "pending_approvals": eff_pending_approvals,
        "merge_queue": v19_meta["merge_queue"],
        "race_groups": v19_meta["race_groups"],
        "paused_pods": v20_meta["paused_pods"],
        "playbook_stats": v20_meta["playbook_stats"],
        "root_swarm": root_swarm_info,
        "swarm": root_swarm_info,
        "active_scope": active_scope,
        "scopes_tree": scopes_tree,
        "overview": overview,
        "viewer": {
            "session": eff_viewer,
            "child": _short(eff_viewer),
            "role": viewer_role,
            "is_primary": is_primary,
            "is_coordinator": (not is_primary) and role_profile_by_session.get(eff_viewer, "").lower() in ("coordinator", "lead"),
            "unread": viewer_unread,
            "last_read": viewer_last_read,
        },
        "status": {
            "members_active": members_active,
            "members_total": len(members),
            "members_pending": members_pending,
            "brain": {
                "available": bool(brain_payload.get("available")),
                "project_dir": str(brain_payload.get("project_dir") or ""),
                "mission_dir": str(brain_payload.get("mission_dir") or ""),
                "lease_count": int(brain_payload.get("lease_count") or 0),
                "leases_on_disk": int(brain_payload.get("leases_on_disk") or 0),
                "ledger_passed": int((brain_payload.get("ledger") or {}).get("passed") or 0),
                "ledger_total": int((brain_payload.get("ledger") or {}).get("total") or 0),
            },
            "head_seq": scope_bseq_max,
            "raw_head_seq": scope_msg_max,
            "board_head_seq": board_head_seq,
            "message_count": total_messages,
            "run_status": run_status,
            # Canonical Iter 7 budget & suspension truth (visible on ALL regular + campaign scopes).
            "budget_summary": budget_summary,
            "budget_frozen": bool(budget_summary.get("budget_frozen")),
            "freeze_reason": str(budget_summary.get("freeze_reason") or ""),
            "suspended": bool(active_scope.get("suspended")),
            "suspend_reason": str(active_scope.get("suspend_reason") or ""),
            "suspended_by": str(active_scope.get("suspended_by") or ""),
            "suspended_ts": active_scope.get("suspended_ts"),
            "primary_unlocked": bool(active_scope.get("primary_unlocked")),
            "pause_summary": pause_summary,
            "pause_reason": str(pause_summary.get("reason") or ""),
            "stop_reasons": list(pause_summary.get("stopped_steps") or []),
            "last_progress_ts": pause_summary.get("last_progress_ts"),
            "idle_seconds": int(pause_summary.get("idle_seconds") or 0),
            # OBS-05: structured "why is nothing moving?" (null while members are active).
            "waiting_reason": waiting_reason,
            # OBS-09: per-scope self metrics (recorded counters merged with derived truth).
            "scope_metrics": scope_metrics_payload,
            # SILENT-01: config-syntax / internal-warning banner data for Cockpit + CLI.
            "config_warnings": config_warnings,
            "closed": closed,
            "scope_cancelled": scope_cancelled,
            "closed_at": active_row.get("closed_ts"),
            "closed_by": active_row.get("closed_by"),
            "stalled": stalled_sessions,
            "orphaned": orphaned_sessions,
            "threads": {"total": len(overview_threads), "items": overview_threads},
        },
        "runtime_liveness": {
            "boot_epoch_id": rt_boot_epoch,
            "orphaned_count": len(orphaned_sessions),
            "orphaned_sessions": orphaned_sessions,
            "stalled_count": len(stalled_sessions),
            "stalled_sessions": stalled_sessions,
        },
        "counts": {
            "messages": total_messages,
            "members": len(members),
            "active": members_active,
            "pending": members_pending,
            "steps": len(steps),
            "claims": len(claims),
            "claim_history": len(claim_history),
            "verdicts": len(verdicts_list),
            "artifacts": len(trimmed_artifacts),
            "artifacts_total": len(artifacts),
            "threads": len(overview_threads),
            "workstream_records": len(registered_workstreams),
        },
        "tree_counts": tree_counts,
        "members": members,
        "steps": steps,
        "messages": messages,
        "board_has_older": board_has_older,
        "board_oldest_id": board_oldest_id,
        "board_total": total_messages,
        "claims": claims,
        "claim_history": claim_history,
        "verdicts": verdicts_list,
        "artifacts": trimmed_artifacts,
        "files": files_payload,
        "blackboard": blackboard_payload,
        "awaiting": {
            "steps": waiting_steps,
            "escalations": need_decisions,
            "human_escalations": human_escalations,
            "internal_escalations": internal_escalations,
            "escalations_resolved": escalations_resolved,
            "pending_approvals": eff_pending_approvals,
            "needs_you": needs_you,
            "watchdog_muted": bool(active_row.get("watchdog_muted")),
            "total": 0 if (closed or root_closed) else (len(human_escalations) + len(eff_pending_approvals)),
        },
        "graph": graph_payload,
        "metrics": metrics,
        "head_seq": scope_bseq_max,
        "board_head_seq": board_head_seq,
        "raw_head_seq": scope_msg_max,
        "watermark": watermark,
    }

    if sc_cache is not None:
        streams_sig_store = tuple(
            (
                k,
                v.get("phase"),
                v.get("active_tool_name"),
                v.get("active_tool_kind"),
                len(v.get("active_tools") or {}),
                v.get("stream_gen"),
                v.get("seq"),
                v.get("iter_seq"),
            )
            for k, v in sorted(live_streams.items())
        )
        rt_sig_store = (
            str(rt_liveness.get("boot_epoch_id") or ""),
            tuple(sorted(str(x) for x in (rt_liveness.get("active_sessions") or ()) if x)),
            tuple(sorted(str(x) for x in (rt_liveness.get("subagent_registry_active") or ()) if x)),
        )
        proj_root_store = _brain_scope_root(active_row, root_scope)
        mode_sig_store = (
            (os.environ.get("HERMES_SWARM_INTERACTION_MODE") or "").strip().lower(),
            _file_stat_sig(Path(proj_root_store) / ".swarm" / "project.yaml") if proj_root_store else None,
            _resolve_interaction_mode({"project_root": proj_root_store} if proj_root_store else {}),
        )
        ctx_key_store = (
            viewer_key,
            eff_board_before,
            eff_board_limit,
            live_rev,
            hub_rev,
            _slice_hash(raw_live_activity),
            streams_sig_store,
            _slice_hash(_live_telemetry_payloads(root_swarm_id)),
            state_db_sig,
            sidecar_sig,
            rt_sig_store,
            _slice_hash(ui_prefs),
            mode_sig_store,
        )
        sc_cache["_proj_root"] = proj_root_store
        sc_cache["_full_ts"] = now
        sc_cache["full_payload_slot"] = (
            all_wm_tuple,
            ctx_key_store,
            set(model_query_sessions),
            bool(any_roster_active or claims),
            payload_out,
        )

    return payload_out


def stream_payload(conn: Any, room: str, head: int | str) -> dict:
    """Counts for one SSE/WS frame — strictly read-only across the root swarm tree."""
    now = time.time()
    live_rev = get_live_rev()
    scope_rows = conn.execute(
        "SELECT scope_id FROM scopes WHERE root_swarm_id=?",
        (room,),
    ).fetchall()
    scope_ids = [str(r[0]) for r in scope_rows]
    if not scope_ids:
        counts = {"messages": 0, "members": 0, "active": 0, "claims": 0, "steps": 0, "artifacts": 0}
        return {
            "ok": True,
            "v": API_VERSION,
            "generated_at": now_iso(),
            "swarm": {"id": room, "short": _short(room)},
            "head": head,
            "head_seq": 0,
            "live_rev": live_rev,
            "rev": f"0:{live_rev}:{head}",
            "active": 0,
            "members": 0,
            "counts": counts,
        }
    marks = ",".join("?" * len(scope_ids))
    msg_cnt = int(conn.execute(f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    total_members = int(conn.execute(f"SELECT COUNT(*) FROM roster WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    active_members = int(
        conn.execute(f"SELECT COUNT(*) FROM roster WHERE scope_id IN ({marks}) AND state IN ('active','spawning')", scope_ids).fetchone()[0]
    )
    claims_cnt = int(
        conn.execute(f"SELECT COUNT(*) FROM claims WHERE scope_id IN ({marks}) AND expires_ts>?", (*scope_ids, now)).fetchone()[0]
    )
    steps_cnt = int(conn.execute(f"SELECT COUNT(*) FROM steps WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    artifacts_cnt = int(conn.execute(f"SELECT COUNT(*) FROM artifacts WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    bseq_head = board_head_seq_for_root(conn, room)
    counts = {
        "messages": msg_cnt,
        "members": total_members,
        "active": active_members,
        "claims": claims_cnt,
        "steps": steps_cnt,
        "artifacts": artifacts_cnt,
    }
    return {
        "ok": True,
        "v": API_VERSION,
        "plugin_version": _resolve_plugin_version(),
        "generated_at": now_iso(),
        "swarm": {"id": room, "short": _short(room)},
        "head": head,
        "head_seq": bseq_head,
        "live_rev": live_rev,
        "rev": f"{bseq_head}:{live_rev}:{head}",
        "active": active_members,
        "members": total_members,
        "counts": counts,
    }


def payload_for(
    conn: Any,
    swarm_ref: str = "",
    viewer: str = "",
    scope_id: str = "",
    owner: bool = False,
    board_before: int = 0,
    board_limit: int = BOARD_PAGE_LIMIT,
    stored_session: str = "",
    viewer_aliases: tuple[str, ...] | list[str] | set[str] | None = None,
) -> tuple[dict, bool]:
    """``(payload, refused)`` for one read — strictly scoped to ``viewer``."""
    del owner  # ownership/membership is enforced directly by resolve_room
    base_aliases = normalize_viewer_aliases(viewer, *(viewer_aliases or ()))
    if not base_aliases:
        return no_room(""), False
    who = base_aliases[0]
    verified_stored: list[str] = []
    for st_cand in normalize_viewer_aliases(stored_session):
        if st_cand in base_aliases:
            continue
        verified, conflict = _stored_session_relation(conn, who, st_cand)
        if conflict and not verified:
            return refused("stored_session belongs to another session"), True
        if verified:
            verified_stored.append(st_cand)
    aliases = normalize_viewer_aliases(*base_aliases, *verified_stored)
    room = resolve_room(conn, swarm_ref=swarm_ref, viewer=who, viewer_aliases=aliases)
    if not room:
        return no_room(who), False
    return state_payload(
        conn,
        room,
        viewer=who,
        scope_id=(scope_id or "").strip(),
        board_before=int(board_before or 0),
        board_limit=int(board_limit or BOARD_PAGE_LIMIT),
        viewer_aliases=aliases,
    ), False

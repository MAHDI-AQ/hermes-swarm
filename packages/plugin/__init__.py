"""hermes-swarm: slim re-export facade, tool/hook/command registration, and runtime wiring.

Modularized into:
  - ``runtime_state``: shared RAM state, dynamic ``VERSION`` / config parity / uncapping, DB/session helpers, telemetry, live activity.
  - ``intent_guard``: path normalization, shell/AST mutation inspection, storage isolation, write/tmp/reparse guards.
  - ``commands``: ``/swarm``, ``/swarm-status``, ``/swarm-goal``, ``/swarm-pause``, ``/swarm-resume``, ``/swarm-replay`` handlers.
  - ``hooks``: lifecycle & gate hooks (``subagent_start``, ``subagent_stop``, ``pre_tool_call``, ``post_tool_call``, ``pre_verify``, ``pre_llm_call``, API/telemetry observers, prompt section, ``DelegationProvider``).

Re-exports all public and test-internal attributes/locks/dicts identically so
``_kit.load("__init__")`` consumers see the exact live objects.
"""

from __future__ import annotations

import atexit
import inspect
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import bus as _bus
from . import commands as _commands
from . import event_hub as _event_hub
from . import hooks as _hooks
from . import intent_guard as _intent_guard
from . import policies as _policies
from . import runtime_state as _runtime_state
from . import schemas as _schemas
from . import tools as _tools

# Re-export everything from runtime_state, intent_guard, commands, and hooks
# so all live locks, dicts, constants, and helpers remain directly accessible
# on the ``__init__`` module object.
from .commands import *  # noqa: F401, F403
from .hooks import *  # noqa: F401, F403
from .intent_guard import *  # noqa: F401, F403
from .runtime_state import *  # noqa: F401, F403

# Explicit re-bindings for private names (not exported by `import *`)
from .commands import (
    _SWARM_LAUNCH_TEXT,
    _SWARM_USAGE,
    _launch_swarm,
    _make_swarm_campaign_ctl_handler,
    _make_swarm_goal_handler,
    _make_swarm_handler,
    _make_swarm_launch_handler,
    _make_swarm_replay_handler,
    _render_digest,
)
from .hooks import (
    _ACTIVE_HOOK_TLS,
    _ARTIFACT_ACTIONS,
    _BLOCK_SPIKE_LOCK,
    _BLOCK_SPIKE_TS,
    _BUILTIN_NON_ROLE_TOOLS,
    _CLEAR_ROLE_ALIASES,
    _CRASH_DEPART_STATUSES,
    _HIVE_NAME_HINT_RE,
    _MEMORY_ACTIONS,
    _NON_EVIDENCE_SHELL_VERBS,
    _OPT_IN_DIAGNOSTIC_QUESTION_RE,
    _OPT_IN_LAUNCH_RE,
    _OPT_IN_NEGATION_RE,
    _OPT_IN_QUESTION_RE,
    _ORACLE_ASSERT_RE,
    _ORACLE_BUILDER_ROLES,
    _ORACLE_SKIP_RE,
    _REVIEW_ACTIONS,
    _ROOT_PROMPT_PREFIX,
    _SCOPE_ACTIONS,
    _SPAWN_ARG_KEYS,
    _TASK_ACTIONS,
    _TIER3_CURL_MUT_RE,
    _TIER3_LOCALHOST_RE,
    _TIER3_PATTERNS,
    _TIER3_RESET_HARD_RE,
    _WAKE_ACTIONS,
    _args_hash,
    _args_sha256,
    _bind_scope_owner_ctx,
    _block_pre_tool_call,
    _buffer_pending_evidence,
    _check_budget_and_record_span,
    _check_tier3_gate,
    _claim_concrete_allowed_paths,
    _classify_opt_out_message,
    _classify_tool_activity,
    _clear_failure_streak_for_session,
    _compute_git_tree_sha,
    _consec_err_clear_session,
    _consec_err_get,
    _consec_err_update,
    _cwd_for_changed_paths,
    _extract_error_text,
    _extract_lockout_path,
    _extract_message_text,
    _extract_terminal_exit_code,
    _failure_streak_get,
    _failure_streak_update,
    _find_role_as_tool_name,
    _flush_pending_evidence,
    _has_approved_oracle_amendment,
    _has_current_turn_delta,
    _has_final_notice_delivered,
    _has_open_need_decision,
    _has_valid_current_evidence,
    _infer_hive_tool_from_args,
    _infer_role_profile,
    _invalidate_git_sha_cache,
    _is_empty_tool_call_payload,
    _is_explicit_swarm_opt_in_message,
    _is_non_evidence_shell_cmd,
    _is_opt_in_text_segment,
    _is_slash_or_skill_opt_in_message,
    _is_slash_or_skill_segment,
    _is_stale_write_lockout_result,
    _is_swarm_or_opted_in,
    _iter_wrapped_tool_calls,
    _load_hermes_title_helpers,
    _make_budget_and_span_middleware,
    _mark_final_notice_delivered,
    _mark_steer_seen_ram,
    _match_swarm_role_name,
    _match_tier3_label,
    _maybe_repair_tool_call_envelope,
    _maybe_title_composer_paste_session,
    _norm_cmd_str,
    _normalize_error_signature,
    _on_agent_loop_stopped,
    _on_api_request_error,
    _on_interim_message,
    _on_post_api_request,
    _on_post_approval_response,
    _on_post_compaction,
    _on_post_llm_call,
    _on_post_tool_call,
    _on_pre_api_request,
    _on_pre_approval_request,
    _on_pre_llm_call,
    _on_pre_tool_call,
    _on_pre_verify,
    _on_session_end,
    _on_session_reset,
    _on_subagent_start,
    _on_subagent_stop,
    _on_transform_terminal_output,
    _oracle_protected_paths,
    _oracle_tamper_reason,
    _parse_json_mapping,
    _parse_swarm_notice,
    _parse_swarm_notice_details,
    _rearm_put,
    _rearm_take,
    _record_audit_event,
    _refresh_tip_session_id,
    _register_delegation_provider,
    _repair_role_as_spawn_calls,
    _result_is_error,
    _spawn_shaped_args,
    _stale_notice_block_reason,
    _step_has_open_escalation,
    _suppress_post_tool_call_ctx,
    _system_prompt_section,
    _terminal_capture,
    _terminal_take,
    _unwrap_tool_call,
)
from .intent_guard import (
    _DISALLOWED_SCRATCH_SHELL_RE,
    _FIND_MUTATING_FLAGS,
    _GIT_READONLY_SUBCMDS,
    _JS_MUTATION_INDICATORS,
    _JS_WRITE_TARGET_RE,
    _MEASUREMENT_VERBS,
    _MUTATING_SHELL_PATTERNS,
    _NODE_INLINE_RE,
    _OS_WRITE_FLAG_NAMES,
    _PRIMARY_QA_SHELL_RE,
    _PROJECT_ROOT_RE,
    _PROTECTED_HH_SUBDIRS,
    _PYTHON_INLINE_RE,
    _PY_ARCHIVE_OPENERS,
    _PY_CTYPES_MUT_SYMS,
    _PY_DYNAMIC_MUT_ATTRS,
    _PY_NET_MUT_METHODS,
    _PY_OPEN_WRITE_CHARS,
    _PY_OS_SHELL_MUT,
    _PY_OS_SINGLE_MUT,
    _PY_OS_TWO_MUT,
    _PY_PATHLIB_CTORS,
    _PY_PATHLIB_MUT_METHODS,
    _PY_PATHLIB_TWO_ARG_MUT,
    _PY_SHUTIL_FIRST_MUT,
    _PY_SHUTIL_TWO_DST,
    _PY_SOCKET_MUT_METHODS,
    _PY_SQL_EXEC_METHODS,
    _PY_SUBPROCESS_CALLS,
    _PY_WRITE_OPEN_RE,
    _SCRATCH_PKG_INSTALL_RE,
    _SCRATCH_READONLY_RUNNER_VERBS,
    _SCRATCH_SAFE_VERBS,
    _SED_WRITE_SCRIPT_RE,
    _SHELL_TOOLS,
    _SWARM_STORE_FILES_RE,
    _analyze_shell,
    _caller_own_scratch_dirs,
    _cmd_mentions_own_scratch,
    _cwd_for_args,
    _decode_ps_encoded_commands,
    _detect_swarm_discovery_target,
    _entry_is_scratch_confined,
    _execute_code_target_paths,
    _expand_home_and_env,
    _expand_shell_inline_vars,
    _expand_shell_target,
    _extract_project_root_from_obj,
    _extract_shell_cd,
    _extract_shell_raw_candidates,
    _extract_shell_vars,
    _from_msys_drive_path,
    _guarded_storage_roots,
    _has_unsafe_target_path,
    _hermes_tools_roots,
    _inspect_execute_code,
    _inspect_execute_code_detail,
    _installed_hermes_protected_roots,
    _is_active_vault_read,
    _is_bus_db_write_targets,
    _is_bus_tamper,
    _is_coordinator_sleep_poll,
    _is_global_memory_file_targets,
    _is_installed_plugin_shell_tamper,
    _is_installed_plugin_targets,
    _is_installed_swarm_skill_shell_tamper,
    _is_installed_swarm_skill_targets,
    _is_measurement_shell,
    _is_memory_tool_swarm_pollution,
    _is_mutating_execute_code,
    _is_mutating_terminal,
    _is_mutating_terminal_text,
    _is_obfuscated_store_probe,
    _is_primary_disallowed_action,
    _is_primary_disallowed_shell,
    _is_pure_doc_path,
    _is_safe_tmp_target,
    _is_same_or_subpath,
    _is_shell_path_group_tamper,
    _is_skill_manage_protected,
    _is_spoof_command,
    _is_swarm_skill_shell_tamper,
    _is_swarm_skill_write_targets,
    _is_target_in_dirs,
    _matches_allowed_target,
    _matches_pattern,
    _mut_target_paths,
    _norm_posix,
    _normalize_uri_or_path_str,
    _project_root_for_step,
    _realpath_variants,
    _scrub_shell_for_redirects,
    _session_or_process_cwd,
    _session_own_worktree_dirs,
    _session_scratch_dirs_for_coords,
    _shell_candidate_texts,
    _shell_has_compound_mutation,
    _strip_win32_verbatim_prefix,
    _swarm_storage_access_block_reason,
    _terminal_command,
    _terminal_target_paths,
    _to_msys_drive_path,
    _vault_dirs_for_coords,
    _write_targets,
)
from .runtime_state import (
    _ACTIVATION_MODE,
    _ACTIVATION_MODES,
    _ACTIVE_TURN_EPOCH,
    _ACTIVE_TURN_START_TS,
    _API_START_TS,
    _ATEXIT_REGISTERED,
    _AUTHORITY_ORDER,
    _BOOT_LOCK,
    _BOOT_RECONCILED_DBS,
    _BOOT_TS,
    _BROWSER_URLS_LOCK,
    _CLAIMS_ENFORCE_MODES,
    _CLAIMS_ENFORCE_OVERRIDE,
    _COLD_FAST_LOCK,
    _CONFIG_LAST_REFRESH_TS,
    _CONFIG_LOCK,
    _CONFIG_YAML_MTIME,
    _CONSEC_ERR,
    _COORD_SETTLE_NUDGED,
    _CTRL_RE,
    _ClosingRelayNoiseFilter,
    _DEFAULT_BUS_DB_PATH,
    _DEFAULT_DB_PATH,
    _DEFAULT_OPEN,
    _DEFAULT_TOOLS_DB_PATH,
    _DEFAULT_TOPOLOGIES,
    _DISCOVERY_TOOL_NAMES,
    _DYN_REMINDER_SENT,
    _DYNAMIC_POST_CLOSE_REMINDER,
    _DYNAMIC_SWARM_REMINDER,
    _FAILURE_STREAK,
    _FINAL_NOTICES_DELIVERED,
    _GENERIC_ROLES,
    _GIT_CACHE_LOCK,
    _GIT_SHA_CACHE,
    _GIT_SHA_TTL_SECONDS,
    _HIVE_TOOL_NAMES,
    _ISOLATION_MODES,
    _KNOWN_COLD_SESSIONS,
    _LAST_TOUCH_TS,
    _LIVE_LLM_SESSIONS,
    _LIVE_REV,
    _MASCOT_MOTIONS,
    _MEMBERS_DENSITIES,
    _MODEL_TIERS,
    _NON_SWARM_LOCK,
    _NON_SWARM_SEEN,
    _NUDGED_TURNS,
    _NUDGED_TURNS_LOCK,
    _OPT_IN_LOCK,
    _OPT_OUT_SESSIONS,
    _PENDING_EV_LOCK,
    _PENDING_EVIDENCE,
    _PLUGIN_CTX,
    _PLUGIN_PKG_ROOT,
    _POLICY_CHOICES,
    _POLICY_DEFAULTS,
    _PROTECTED_SWARM_SKILLS,
    _QA_GATE_MODES,
    _QA_ROLE_PROFILES,
    _REARM,
    _REARM_LOCK,
    _RECENT_SWARM_CAP,
    _RECENT_SWARM_LOCK,
    _RECENT_SWARM_SESSIONS,
    _RECENT_SWARM_TTL_SECONDS,
    _RELAY_NOISE_FILTER,
    _REPLAY_COOLDOWN,
    _REPLAY_COOLDOWN_SECONDS,
    _REPLAY_LOCK,
    _ROLE_HINT_LOCK,
    _ROLE_HINT_QUEUE,
    _RUNTIME_CONFIG,
    _RUNTIME_CONFIG_DEFAULTS,
    _SCOPE_BROWSER_URLS,
    _SEEN_STEER_CAP,
    _SEEN_STEER_LOCK,
    _SEEN_STEERS,
    _SESSION_COORDS,
    _SESSION_COORDS_LOCK,
    _SESSION_KEY_TO_IDS,
    _SESSION_ROLE_PROFILES,
    _SETTLED_TIMERS,
    _SETTLE_GRACE_SECONDS,
    _SETTLE_LOCK,
    _SETTLE_SEQ,
    _SLASH_OPT_IN_SESSIONS,
    _SPAN_TIMING_LOCK,
    _STICKY_PROMPT_MODE,
    _STREAK_CAP,
    _STREAK_LOCK,
    _SUSPENDED_SCOPES,
    _SWARM_ARMED_HINT,
    _SWARM_DISCOVERY_BLOCK_MSG,
    _SWARM_DISCOVERY_HINT,
    _SWARM_DISCOVERY_SESSIONS,
    _SWARM_OPT_IN_SESSIONS,
    _SWARM_REF_RE,
    _TELEMETRY_CAP,
    _TERMINAL_CAP,
    _TERMINAL_LOCK,
    _TERMINAL_OUTPUTS,
    _TERMINAL_TTL_SECONDS,
    _TIER3_OVERNIGHT_POLICIES,
    _TIP_ALIAS_LOCK,
    _TIP_ALIAS_MAP,
    _TITLED_PASTE_LOCK,
    _TITLED_PASTE_SESSIONS,
    _TOOL_CALL_COUNTED,
    _TOOL_CALL_ERR_COUNTED,
    _TOOL_CALL_INNER,
    _TOOL_CALL_LOCK,
    _TOOL_START_TS,
    _TOUCH_LOCK,
    _TURN_MUT_LOCK,
    _TURN_MUTATING_CWD,
    _TURN_MUTATING_TERMINAL,
    _TURN_STATUS_ONLY_SESSIONS,
    _WRITE_ARG_KEYS,
    _ANSI_RE,
    _apply_config,
    _args_dict,
    _bound_opt_in_set,
    _bump_live_rev,
    _bus_mod,
    _cancel_all_settle_timers,
    _cancel_settle_timer,
    _clear_if_settled_stream,
    _clear_live_activity,
    _clear_member_stream_immediate,
    _clear_non_swarm_seen,
    _clear_opt_in,
    _clear_rearm,
    _clear_seen_steers,
    _clear_swarm_discovery,
    _close_conn,
    _coerce_bool,
    _coerce_float_clamped,
    _coerce_int_clamped,
    _coerce_text,
    _collect_live_active_sessions,
    _compute_api_request_cost_usd,
    _db_file_sig,
    _db_missing_for_default_open,
    _db_path,
    _effective_turn_epoch,
    _empty_telemetry_bucket,
    _ensure_watchdog_started,
    _explicit_db_override,
    _flat,
    _get_activation_mode,
    _get_session_role_profile,
    _has_non_cancelled_closed_root_scope_ro,
    _has_open_or_recent_swarm_ro,
    _has_open_scopes_ro,
    _has_recent_swarm_session,
    _hermes_home_dir,
    _install_relay_noise_filter,
    _is_closing_relay_error,
    _is_default_open,
    _is_discovery_locked,
    _is_explicit_swarm_scope,
    _is_known_cold_session,
    _is_opted_in_ram,
    _is_opted_out_ram,
    _is_session_authorized_for_scope,
    _is_slash_or_skill_opted_in,
    _is_turn_status_only,
    _is_user_armed,
    _latest_owned_closed_root_scope_locked,
    _log_hook_warning,
    _loop_driver,
    _mark_known_cold_session,
    _mark_non_swarm_seen,
    _mark_recent_swarm_session,
    _mark_tool_call_counted,
    _mark_tool_error_counted,
    _mark_turn_status_only,
    _maybe_refresh_config,
    _nudged_turn_check_and_mark,
    _nudged_turn_clear,
    _open,
    _open_unpooled,
    _open_unpooled_path,
    _pkg_attr,
    _pkg_mod,
    _publish_telemetry_delta,
    _read_plugin_yaml_version,
    _read_session_env,
    _read_yaml_plugin_overrides,
    _reconcile_on_boot,
    _record_live_llm_session,
    _record_scope_browser_urls,
    _record_session_key_binding,
    _record_session_role_profile,
    _remember_tool_call_inner,
    _remove_relay_noise_filter,
    _resolve_hook_db_path,
    _resolve_scope_for_session,
    _resolve_swarm_coords,
    _resolve_telemetry_coords,
    _resolve_telemetry_target,
    _role_hint_put,
    _role_hint_take,
    _roster_allowed_paths,
    _roster_row,
    _run_write,
    _scope_get,
    _session_coords_get,
    _session_coords_set,
    _session_env_key,
    _session_env_session,
    _session_has_open_explicit_scope,
    _sessions_for_key_or_id,
    _set_live_activity,
    _settle_member_stream,
    _short_id,
    _shutdown_runtime,
    _state_db_session_cost,
    _step_acceptance_cmd,
    _step_allowed_paths,
    _step_for_session,
    _step_or_roster_read_only,
    _step_scratch_dir,
    _step_work_packet,
    _take_tool_call_inner,
    _telemetry_bump_tool_call,
    _telemetry_bump_tool_error,
    _telemetry_entry,
    _tip_alias_clear,
    _tip_alias_get,
    _tip_alias_set,
    _tools_mod,
    _touch_roster_debounced,
    _turn_epoch_pin,
    _turn_epoch_pinned,
    _turn_mut_clear,
    _turn_mut_cwd,
    _turn_mut_has,
    _turn_mut_mark,
    _watchdog,
    logger,
)


def _parse_skill_frontmatter(skill_path: Path) -> tuple[str, dict[str, Any]]:
    """Parse YAML frontmatter from SKILL.md without PyYAML; returns (description, frontmatter_dict)."""
    import re as _re

    try:
        raw = skill_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return "", {}
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return "", {}
    fm: dict[str, Any] = {}
    end_idx: int | None = None
    cur_key = ""
    fold_mode = ""
    buf: list[str] = []

    def _flush_block() -> None:
        nonlocal cur_key, fold_mode, buf
        if cur_key and buf:
            joiner = "\n" if fold_mode.startswith("|") else " "
            fm[cur_key] = joiner.join(part.strip() for part in buf if part.strip()).strip()
        cur_key = ""
        fold_mode = ""
        buf = []

    for idx in range(1, len(lines)):
        line = lines[idx]
        if line.strip() == "---":
            end_idx = idx
            break
        if cur_key:
            if line[:1] in (" ", "\t") or not line.strip():
                buf.append(line)
                continue
            _flush_block()
        m = _re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not m:
            continue
        k = m.group(1).strip()
        v = m.group(2).strip()
        if v in (">", ">-", "|", "|-"):
            cur_key = k
            fold_mode = v
            buf = []
        else:
            if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
                v = v[1:-1]
            fm[k] = v
    if end_idx is None:
        return "", {}
    _flush_block()
    return str(fm.get("description") or "").strip(), fm


def _register_optional_middleware(ctx: Any) -> None:
    """No-op compatibility stub: budget/span checks are folded into pre_api_request, pre_tool_call, and post_tool_call (CS-2)."""
    return None


def register(ctx: Any) -> None:
    """Register the 9 hive_* tools, 18 safe lifecycle/gate hooks, prompt section, provider, slash commands, skills, and teardown."""
    global _PLUGIN_CTX, _ATEXIT_REGISTERED
    _PLUGIN_CTX = ctx
    _runtime_state._PLUGIN_CTX = ctx
    _install_relay_noise_filter()
    ld = _loop_driver()
    reset_fn = getattr(ld, "reset_runtime_for_start", None) if ld is not None else None
    if callable(reset_fn):
        try:
            reset_fn()
        except Exception as exc:
            logger.debug("hermes-swarm reset_runtime_for_start skipped: %s", exc)
    _cancel_all_settle_timers()
    with _BOOT_LOCK:
        _BOOT_RECONCILED_DBS.clear()
    with _REPLAY_LOCK:
        _REPLAY_COOLDOWN.clear()
    with _NON_SWARM_LOCK:
        _NON_SWARM_SEEN.clear()
    with _BROWSER_URLS_LOCK:
        _SCOPE_BROWSER_URLS.clear()
    with _COLD_FAST_LOCK:
        _KNOWN_COLD_SESSIONS.clear()
    if hasattr(_tools, "set_ctx"):
        _tools.set_ctx(ctx)
    _apply_config(ctx)
    reconciled_n = _reconcile_on_boot()
    try:
        wd = _watchdog()
        if wd is not None:
            set_ctx_fn = getattr(wd, "set_plugin_ctx", None)
            if callable(set_ctx_fn):
                set_ctx_fn(ctx)
            has_open = False
            override = _explicit_db_override()
            if override:
                has_open = _has_open_scopes_ro(override)
            else:
                active_fn = getattr(_bus, "lineage_active_roots", None)
                if callable(active_fn):
                    try:
                        has_open = bool(active_fn(state="open", base_db_path=_db_path()))
                    except Exception:
                        has_open = False
            if has_open:
                ensure_fn = getattr(wd, "ensure_started", None)
                if callable(ensure_fn):
                    ensure_fn(ctx)
                if reconciled_n > 0:
                    nudge_fn = getattr(wd, "nudge_wakeup", None)
                    if callable(nudge_fn):
                        nudge_fn()
    except Exception as exc:
        logger.debug("hermes-swarm watchdog boot wiring skipped: %s", exc)

    if hasattr(ctx, "on_unload") and callable(ctx.on_unload):
        try:
            ctx.on_unload(_shutdown_runtime)
        except Exception as exc:
            logger.debug("hermes-swarm on_unload registration skipped: %s", exc)
    if not _runtime_state._ATEXIT_REGISTERED:
        atexit.register(_shutdown_runtime)
        _runtime_state._ATEXIT_REGISTERED = True
        _ATEXIT_REGISTERED = True

    toolset_schemas_map = getattr(_schemas, "TOOLSET_SCHEMAS", None)
    if isinstance(toolset_schemas_map, Mapping) and toolset_schemas_map:
        toolset_groups = tuple(
            (ts, toolset_schemas_map.get(ts) or ()) for ts in (TOOLSET_LEAF, TOOLSET_COLLAB, TOOLSET_MANAGE)
        )
    else:
        toolset_groups = (
            (TOOLSET_LEAF, getattr(_schemas, "LEAF_SCHEMAS", ())),
            (TOOLSET_COLLAB, getattr(_schemas, "COLLAB_SCHEMAS", ())),
            (TOOLSET_MANAGE, getattr(_schemas, "MANAGE_SCHEMAS", ())),
        )
    seen_tools: set[str] = set()
    for toolset_name, schema_group in toolset_groups:
        for schema in schema_group:
            name = str(schema.get("name") or "")
            if name not in PUBLIC_HIVE_TOOL_NAMES or name in seen_tools:
                continue
            handler = getattr(_tools, name, None)
            if handler is None:
                logger.warning("hermes-swarm tool handler missing for %s; skipping registration", name)
                continue
            seen_tools.add(name)
            ctx.register_tool(
                name=name,
                toolset=toolset_name,
                schema=schema,
                handler=handler,
            )

    if hasattr(ctx, "register_system_prompt_section"):
        ctx.register_system_prompt_section(
            "hermes-swarm",
            _system_prompt_section,
            position="after_memory",
            max_chars=1200,
        )

    _register_delegation_provider(ctx)

    for hook_name, fn in (
        ("subagent_start", _on_subagent_start),
        ("subagent_stop", _on_subagent_stop),
        ("pre_tool_call", _on_pre_tool_call),
        ("transform_terminal_output", _on_transform_terminal_output),
        ("post_tool_call", _on_post_tool_call),
        ("pre_verify", _on_pre_verify),
        ("pre_llm_call", _on_pre_llm_call),
        ("post_llm_call", _on_post_llm_call),
        ("pre_api_request", _on_pre_api_request),
        ("post_api_request", _on_post_api_request),
        ("api_request_error", _on_api_request_error),
        ("post_compaction", _on_post_compaction),
        ("on_session_end", _on_session_end),
        ("agent_loop_stopped", _on_agent_loop_stopped),
        ("on_interim_message", _on_interim_message),
        ("on_session_reset", _on_session_reset),
        ("pre_approval_request", _on_pre_approval_request),
        ("post_approval_response", _on_post_approval_response),
    ):
        ctx.register_hook(hook_name, fn)

    ctx.register_command(
        "swarm",
        _make_swarm_launch_handler(ctx),
        description="Start a swarm for a goal in this session (/swarm <goal>); '/swarm off' disarms; '/swarm suspend|resume' toggles Primary gating.",
        argument_mode="text",
    )
    ctx.register_command(
        "swarm-status",
        _make_swarm_handler(ctx),
        description=(
            "Swarm utility command. No arg or status = this session's active swarm; "
            "stop = close active swarm; <swarm-id> = inspect another swarm."
        ),
        argument_mode="text",
    )
    ctx.register_command(
        "swarm-goal",
        _make_swarm_goal_handler(ctx),
        description="Start a Loops-Within-Loops multi-epoch swarm campaign for a goal.",
        argument_mode="text",
    )
    ctx.register_command(
        "swarm-pause",
        _make_swarm_campaign_ctl_handler(ctx, "campaign_pause", "paused"),
        description="Pause the active swarm campaign cleanly after the current step.",
        argument_mode="none",
    )
    ctx.register_command(
        "swarm-resume",
        _make_swarm_campaign_ctl_handler(ctx, "campaign_resume", "resumed"),
        description="Resume a paused swarm campaign.",
        argument_mode="none",
    )
    ctx.register_command(
        "swarm-replay",
        _make_swarm_replay_handler(ctx),
        description="Time-travel replay of swarm state at a given sequence number (<seq> or <scope_id>:<seq>).",
        argument_mode="text",
    )

    skills_dir = Path(__file__).parent / "skills"
    try:
        reg_skill_params = inspect.signature(ctx.register_skill).parameters
    except Exception:
        reg_skill_params = {}
    supports_skill_meta = (
        ("description" in reg_skill_params and "frontmatter" in reg_skill_params)
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in reg_skill_params.values())
    )
    for skill_name in ("swarm", "swarm-cooperation"):
        skill_path = skills_dir / skill_name / "SKILL.md"
        if supports_skill_meta:
            s_desc, s_fm = _parse_skill_frontmatter(skill_path)
            ctx.register_skill(
                skill_name,
                skill_path,
                description=s_desc,
                frontmatter=s_fm or None,
            )
        else:
            ctx.register_skill(skill_name, skill_path)


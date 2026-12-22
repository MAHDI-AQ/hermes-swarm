"""Wave 29.5 — live runtime wiring for the deferred v0.28 engine cores.

Every function here is a live hook call-site, not a library re-export: the opt-in gate calls
the Wave 28.14 ``preflight_spend_shield`` on every ``hive_scope(action='launch')`` and derives
a proportional spawn/token envelope; ``bus.scope_open`` applies that envelope to the scope's
budget limits; ``bus.scope_close``/``scope_cancel`` run the close-time hooks (Wave 28.15
``repo_janitor`` sweep, Wave 28.13 ``.swarm/wiki`` update, Wave 28.12 TDD tamper check, SSH
devbox remote-claim report) and an off-critical-path post-close ``@steward`` dispatch
(Wave 28.16) through ``ctx.register_idle_task`` when the host offers it.

All hooks are fail-safe: a missing module, a host without the optional seam, or any raised
exception degrades to a no-op and never blocks launch or close.
"""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import logging
import os
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import telemetry_budget as _tb
from .facade import import_plugin_module as _import_plugin_module

logger = logging.getLogger("hermes_swarm.live_wiring")

_rs = _import_plugin_module(__package__, "runtime_state")

# ── Wave 29.5 / Iteration 7: opt-in launch envelopes (0 = unlimited) ─────────
LAUNCH_TOKENS_PER_SEAT = 0
LAUNCH_MIN_TOKEN_ENVELOPE = 0
LAUNCH_SEAT_CEILING = 0
LAUNCH_CALLS_PER_SHARD = 2
_PENDING_LAUNCH_ENVELOPES_CAP = 512
_PENDING_LAUNCH_ENVELOPES: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_PENDING_LOCK = threading.Lock()
_STEWARD_IDLE_TASK_NAME = "hermes-swarm-stewards"
_STEWARD_IDLE_QUEUE_CAP = 128
_STEWARD_IDLE_LOCK = threading.Lock()
_STEWARD_IDLE_QUEUE: deque[Any] = deque(maxlen=_STEWARD_IDLE_QUEUE_CAP)
_STEWARD_IDLE_REGISTERED = False


def _mod(dotted: str) -> Any:
    try:
        return _import_plugin_module(__package__, dotted)
    except Exception:
        return None


def _runtime_cfg() -> dict[str, Any]:
    fn = getattr(_rs, "get_runtime_config", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            cfg = fn()
            if isinstance(cfg, Mapping):
                return dict(cfg)
    return {}


def _ctx_config(ctx: Any, key: str, default: Any = None) -> Any:
    fn = getattr(ctx, "get_config", None) if ctx is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return fn(key, default)
    return default


def _int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return int(default)
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return int(default)


# ── Observed host route (model/provider) cache for pricing projections ───────
_OBSERVED_ROUTE: dict[str, str] = {}
_OBSERVED_LOCK = threading.Lock()


def note_observed_route(
    *,
    model: Any = "",
    provider: Any = "",
    base_url: Any = "",
    api_mode: Any = "",
    response_model: Any = "",
) -> dict[str, str]:
    """Remember the host's active model/provider seen on API hooks (no config-key peeking)."""
    rec = {
        "model": str(response_model or model or "").strip(),
        "provider": str(provider or "").strip(),
        "base_url": str(base_url or "").strip(),
        "api_mode": str(api_mode or "").strip(),
    }
    if rec["model"]:
        with _OBSERVED_LOCK:
            _OBSERVED_ROUTE.update({k: v for k, v in rec.items() if k == "model" or v or k not in _OBSERVED_ROUTE})
    return rec


def observed_route() -> dict[str, str]:
    with _OBSERVED_LOCK:
        return dict(_OBSERVED_ROUTE)


def reset_observed_route_for_tests() -> None:
    with _OBSERVED_LOCK:
        _OBSERVED_ROUTE.clear()


def _resolve_launch_route(
    payload: Mapping[str, Any], rc: Mapping[str, Any], ctx: Any
) -> tuple[str, str, str, str]:
    """(model, provider, base_url, api_mode) for the launch projection.

    Order: explicit launch payload > plugin runtime config > observed API-route cache (the
    user's actual configured route) > ``HERMES_SWARM_MODEL`` env. Never a hardcoded model id.
    """
    obs = observed_route()

    def _first(*vals: Any) -> str:
        for v in vals:
            s = str(v or "").strip()
            if s:
                return s
        return ""

    model = _first(
        payload.get("model"),
        rc.get("model"),
        rc.get("default_model"),
        _ctx_config(ctx, "model", ""),
        rc.get("swarm_model"),
        obs.get("model"),
        os.environ.get("HERMES_SWARM_MODEL"),
    )
    provider = _first(payload.get("provider"), rc.get("provider"), obs.get("provider"))
    base_url = _first(payload.get("base_url"), rc.get("base_url"), obs.get("base_url"))
    api_mode = _first(payload.get("api_mode"), rc.get("api_mode"), obs.get("api_mode"))
    return model, provider, base_url, api_mode


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


# ── Launch: pre-flight spend shield + proportional spawn/token envelopes ────


def estimate_launch_envelope(
    payload: Mapping[str, Any] | None = None, *, ctx: Any = None, runtime_cfg: Any = None
) -> dict[str, Any]:
    """Proportional launch envelope: seats (spawn cap) + token ceiling + spend projection.

    Seat count comes from the same deterministic blast-radius estimator the launcher uses
    (``_bus.profiles.estimate_profile`` / an explicit preset), so a one-file goal gets a
    single-seat envelope and a multi-surface goal gets a wider one. ``shards`` is an explicit
    decomposition hint only (never inferred from task keywords). ``token_envelope`` is
    ``seats * shards * LAUNCH_TOKENS_PER_SEAT`` floored at ``LAUNCH_MIN_TOKEN_ENVELOPE``.
    """
    p = payload if isinstance(payload, Mapping) else {}
    rc = runtime_cfg if isinstance(runtime_cfg, Mapping) else _runtime_cfg()
    goal = str(p.get("goal") or p.get("brief") or p.get("objective") or "").strip()
    constraints = str(p.get("constraints") or "").strip()
    acceptance = str(p.get("acceptance") or "").strip()
    paths = _as_list(p.get("paths") if p.get("paths") is not None else p.get("allowed_paths"))
    requested = str(p.get("profile") or p.get("profile_preset") or "").strip()
    seats = 0
    profile_name = requested
    profiles = _mod("_bus.profiles")
    if profiles is not None:
        with contextlib.suppress(Exception):
            if requested and not profiles.is_auto_profile(requested):
                name = profiles.normalise_profile(requested) or profiles.DEFAULT_PROFILE
                preset = profiles.PROFILES.get(name)
                seats = _int(getattr(preset, "seats", 0), 0)
                profile_name = name
            else:
                est = profiles.estimate_profile(
                    goal,
                    constraints=constraints,
                    acceptance=acceptance,
                    paths=paths,
                    project_root=str(p.get("project_root") or ""),
                )
                seats = _int(est.get("seats"), 0)
                profile_name = str(est.get("profile") or "")
    eff_seat_ceiling = max(0, _int(rc.get("launch_seat_ceiling"), _int(_ctx_config(ctx, "launch_seat_ceiling", LAUNCH_SEAT_CEILING), LAUNCH_SEAT_CEILING)))
    eff_tokens_per_seat = max(0, _int(rc.get("launch_tokens_per_seat"), _int(_ctx_config(ctx, "launch_tokens_per_seat", LAUNCH_TOKENS_PER_SEAT), LAUNCH_TOKENS_PER_SEAT)))
    eff_min_envelope = max(0, _int(rc.get("launch_min_token_envelope"), _int(_ctx_config(ctx, "launch_min_token_envelope", LAUNCH_MIN_TOKEN_ENVELOPE), LAUNCH_MIN_TOKEN_ENVELOPE)))
    seats = max(1, min(eff_seat_ceiling, seats or 1)) if eff_seat_ceiling > 0 else max(1, seats or 1)
    raw_shards = p.get("shards") if p.get("shards") is not None else p.get("workstreams")
    if isinstance(raw_shards, (list, tuple, set)):
        shards = _int(len(raw_shards), 1)
    else:
        shards = _int(raw_shards, 1) or 1
    shards = max(1, min(eff_seat_ceiling, shards)) if eff_seat_ceiling > 0 else max(1, shards)
    calls = LAUNCH_CALLS_PER_SHARD
    input_tokens = max(400, min(4000, (len(goal) + len(constraints) + len(acceptance)) // 4 + 400))
    output_tokens = max(300, min(2000, len(goal) // 8 + 300))
    model, provider, base_url, api_mode = _resolve_launch_route(p, rc, ctx)
    raw_spawn_env = max(1, seats * shards)
    # 0 = unlimited: never derive a synthetic spawn cap when launch_seat_ceiling == 0.
    spawn_envelope = min(eff_seat_ceiling, raw_spawn_env) if eff_seat_ceiling > 0 else 0
    # Iteration 7 (0 = unlimited): only derive a token ceiling when launch_tokens_per_seat > 0.
    if eff_tokens_per_seat > 0:
        token_basis = spawn_envelope if spawn_envelope > 0 else raw_spawn_env
        token_envelope = max(eff_min_envelope, token_basis * eff_tokens_per_seat)
    else:
        token_envelope = 0
    session = str(p.get("owner_session") or p.get("session_id") or "").strip()
    fingerprint = hashlib.sha1(f"{session}|{goal}|{profile_name}".encode("utf-8", "replace")).hexdigest()[:16]
    projection = _tb.estimate_preflight_spend(
        shards=shards,
        calls_per_shard=calls,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        model=model,
        provider=provider,
        base_url=base_url,
        api_mode=api_mode,
        runtime_cfg=rc,
        ctx=ctx,
    )
    return {
        "ok": True,
        "shards": shards,
        "calls_per_shard": calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "model": model,
        "provider": provider,
        "profile": profile_name,
        "seats": seats,
        "spawn_envelope": int(spawn_envelope),
        "token_envelope": int(token_envelope),
        "estimated_usd": projection.get("estimated_usd"),
        "confirm_above_usd": projection.get("confirm_above_usd"),
        "workflow_id": f"launch:{fingerprint}",
        "projection": projection,
    }


def _with_session(payload: Mapping[str, Any] | None, session_id: str) -> dict[str, Any]:
    p = dict(payload or {})
    p.setdefault("owner_session", str(session_id or ""))
    return p


def launch_spend_shield(session_id: str, payload: Mapping[str, Any] | None = None, *, ctx: Any = None) -> dict[str, Any]:
    """Run Wave 28.14 ``preflight_spend_shield`` for a live launch + apply the envelope.

    Above ``confirm_above_usd`` the shield prompts once via ``ctx.ask_choice`` (or returns
    ``pending_confirmation``). A refusal blocks the launch with a typed message; an allow
    sets the proportional ``max_members`` spawn envelope on the launch args (when the caller
    did not set one) and arms the token envelope for the scope-open hook.
    """
    rc = _runtime_cfg()
    p = _with_session(payload, session_id)
    ctx_eff = ctx if ctx is not None else getattr(_rs, "get_plugin_ctx", lambda: None)()
    env = estimate_launch_envelope(p, ctx=ctx_eff, runtime_cfg=rc)
    try:
        shield = _tb.preflight_spend_shield(
            shards=env["shards"],
            calls_per_shard=env["calls_per_shard"],
            input_tokens=env["input_tokens"],
            output_tokens=env["output_tokens"],
            model=env["model"],
            runtime_cfg=rc,
            ctx=ctx_eff,
            workflow_id=env["workflow_id"],
            prompt_once_key=env["workflow_id"],
        )
    except Exception as exc:  # pragma: no cover - shield must never block launch on a bug
        return {"ok": True, "allowed": True, "reason": f"shield_error:{type(exc).__name__}", "envelope": env, "shield": {}}
    if not isinstance(shield, Mapping):
        shield = {}
    if not shield.get("allowed", True):
        reason = str(shield.get("reason") or "confirmation_required")
        est = shield.get("estimated_usd")
        threshold = shield.get("confirm_above_usd")
        question = str(shield.get("question") or "").strip()
        est_txt = f"${float(est):.2f}" if isinstance(est, (int, float)) else "the projected spend"
        threshold_txt = f"${float(threshold):.2f}" if isinstance(threshold, (int, float)) else "confirm_above_usd"
        if reason == "user_cancelled":
            message = (
                f"[hermes-swarm] Launch cancelled at the pre-flight spend shield: estimated {est_txt} "
                f"exceeds confirm_above_usd {threshold_txt}."
            )
        elif reason == "confirmation_required":
            message = (
                f"[hermes-swarm] Launch paused at the pre-flight spend shield: estimated {est_txt} exceeds "
                f"confirm_above_usd {threshold_txt}. Confirm the spend in the cockpit card, or set "
                "confirm_above_usd=0 (0 = off) to disable the shield."
            )
        else:
            message = (
                f"[hermes-swarm] Launch paused at the pre-flight spend shield ({reason}): estimated {est_txt} "
                f"vs confirm_above_usd {threshold_txt}. {question}"
            ).strip()
        return {
            "ok": False,
            "allowed": False,
            "reason": reason,
            "message": message,
            "question": question,
            "estimated_usd": est,
            "confirm_above_usd": threshold,
            "envelope": env,
            "shield": dict(shield),
        }
    # Allowed: apply the proportional spawn envelope only when a positive seat ceiling is
    # configured (0 = unlimited must never mutate caller max_members).
    eff_spawn_cap = int(env.get("spawn_envelope") or 0)
    if isinstance(payload, dict) and not payload.get("max_members") and eff_spawn_cap > 0:
        payload["max_members"] = eff_spawn_cap
    env_out = dict(env)
    env_out.update(
        {
            "route": str(shield.get("route") or "default"),
            "action": str(shield.get("action") or "allow"),
            "confirmed": bool(shield.get("confirmed")),
            "estimated_usd": shield.get("estimated_usd", env.get("estimated_usd")),
        }
    )
    key = str(session_id or p.get("owner_session") or "").strip()
    if key:
        with _PENDING_LOCK:
            _PENDING_LAUNCH_ENVELOPES[key] = dict(env_out)
            _PENDING_LAUNCH_ENVELOPES.move_to_end(key)
            while len(_PENDING_LAUNCH_ENVELOPES) > _PENDING_LAUNCH_ENVELOPES_CAP:
                _PENDING_LAUNCH_ENVELOPES.popitem(last=False)
    return {
        "ok": True,
        "allowed": True,
        "reason": str(shield.get("reason") or "allowed"),
        "route": env_out["route"],
        "action": env_out["action"],
        "estimated_usd": env_out["estimated_usd"],
        "envelope": env_out,
        "shield": dict(shield),
    }


def pending_launch_envelope(owner_session: Any) -> dict[str, Any] | None:
    key = str(owner_session or "").strip()
    if not key:
        return None
    with _PENDING_LOCK:
        env = _PENDING_LAUNCH_ENVELOPES.get(key)
        return dict(env) if isinstance(env, dict) else None


def consume_launch_envelope(owner_session: Any) -> dict[str, Any] | None:
    key = str(owner_session or "").strip()
    if not key:
        return None
    with _PENDING_LOCK:
        env = _PENDING_LAUNCH_ENVELOPES.pop(key, None)
    return dict(env) if isinstance(env, dict) else None


def reset_launch_envelopes_for_tests() -> None:
    with _PENDING_LOCK:
        _PENDING_LAUNCH_ENVELOPES.clear()


def apply_launch_envelope_to_scope(conn: Any, scope: Any) -> dict[str, Any]:
    """Consume the pending launch envelope and persist its token ceiling on the scope row.

    Called from the ``bus.scope_open`` live hook. Existing scope limits always win; the
    envelope fills ``budget_json.limits.max_tokens`` / ``max_uncached_tokens`` only when
    neither is set, so the Wave 28.2A reserve bands and budget guards enforce it.
    """
    if conn is None or not isinstance(scope, Mapping):
        return {"applied": False, "reason": "no_scope"}
    sid = str(scope.get("scope_id") or "").strip()
    owner = str(scope.get("owner_session") or "").strip()
    env = consume_launch_envelope(owner)
    if not sid or not isinstance(env, dict):
        return {"applied": False, "reason": "no_pending_envelope"}
    token_envelope = _int(env.get("token_envelope"), 0)
    try:
        row = conn.execute("SELECT budget_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
        raw = None
        if row is not None:
            raw = row["budget_json"] if hasattr(row, "keys") else row[0]
        try:
            bud = json.loads(raw) if isinstance(raw, str) and raw.strip() else (dict(raw) if isinstance(raw, Mapping) else {})
        except Exception:
            bud = {}
        if not isinstance(bud, dict):
            bud = {}
        limits = dict(bud.get("limits") or {}) if isinstance(bud.get("limits"), Mapping) else {}
        applied = False
        # Iteration 7 (0 = unlimited): never stamp synthetic token ceilings when token_envelope == 0.
        if token_envelope > 0 and not limits.get("max_tokens") and not limits.get("max_uncached_tokens"):
            limits["max_tokens"] = int(token_envelope)
            limits["max_uncached_tokens"] = int(token_envelope)
            applied = True
        bud["limits"] = limits
        bud["launch_envelope"] = {
            "scope_id": sid,
            "profile": env.get("profile"),
            "spawn_envelope": env.get("spawn_envelope"),
            "token_envelope": int(token_envelope),
            "enforced": bool(applied),
            "estimated_usd": env.get("estimated_usd"),
            "route": env.get("route"),
            "action": env.get("action"),
            "workflow_id": env.get("workflow_id"),
            "applied_at": time.time(),
        }
        bus_mod = _rs._bus_mod() if callable(getattr(_rs, "_bus_mod", None)) else None
        set_budget = getattr(bus_mod, "scope_set_budget_json", None) if bus_mod is not None else None
        if not callable(set_budget):
            logger.warning("apply_launch_envelope_to_scope skipped (%s): bus.scope_set_budget_json unavailable", sid)
            return {"applied": False, "scope_id": sid, "reason": "bus_helper_unavailable"}
        try:
            updated = bool(set_budget(conn, sid, bud))
        except Exception as exc:
            # AC-03: never claim applied=True when the bus write failed!
            logger.warning("apply_launch_envelope_to_scope write failed (%s): %s", sid, exc)
            return {"applied": False, "scope_id": sid, "reason": f"commit_failed:{type(exc).__name__}"}
        if not updated:
            return {"applied": False, "scope_id": sid, "reason": "scope_not_updated"}
        return {"applied": applied, "scope_id": sid, "token_envelope": int(token_envelope), "spawn_envelope": env.get("spawn_envelope")}
    except Exception as exc:
        return {"applied": False, "reason": f"error:{type(exc).__name__}"}


# ── Close-time live hooks ────────────────────────────────────────────────────


def _scope_row(conn: Any, scope_id: str) -> dict[str, Any]:
    with contextlib.suppress(Exception):
        fn = getattr(_rs, "_scope_get", None)
        row = fn(conn, scope_id) if callable(fn) else None
        if isinstance(row, Mapping):
            return dict(row)
    with contextlib.suppress(Exception):
        row = conn.execute("SELECT * FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
        if row is not None:
            return dict(row)
    return {}


def _scope_project_root(scope: Mapping[str, Any]) -> str:
    if not isinstance(scope, Mapping):
        return ""
    raw = scope.get("loop_spec_json")
    try:
        spec = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw if isinstance(raw, Mapping) else {})
    except Exception:
        spec = {}
    if isinstance(spec, Mapping):
        for key in ("project_root", "cwd", "root", "project_dir", "workspace"):
            val = str(spec.get(key) or "").strip()
            if val:
                return val
    mraw = scope.get("oracle_manifest_json")
    try:
        manifest = json.loads(mraw) if isinstance(mraw, str) and mraw.strip() else (mraw if isinstance(mraw, Mapping) else {})
    except Exception:
        manifest = {}
    tc = manifest.get("toolchain") if isinstance(manifest, Mapping) else None
    if isinstance(tc, Mapping):
        val = str(tc.get("project_root") or "").strip()
        if val:
            return val
    return ""


def _conn_db_file(conn: Any) -> str:
    """SQLite file path behind *conn* (empty when unavailable/in-memory)."""
    if conn is None:
        return ""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except Exception:
        return ""
    for row in rows or []:
        try:
            val = str(row[2] or "").strip()
        except Exception:
            val = ""
        if val:
            return val
    return ""


def _fresh_bus_conn(conn: Any) -> tuple[Any, str]:
    """Open a fresh bus connection on the same SQLite file (for deferred/threaded hooks)."""
    return _open_bus_conn(_conn_db_file(conn))


def _open_bus_conn(db_file: str) -> tuple[Any, str]:
    if not db_file:
        return None, ""
    bus_mod = getattr(_rs, "_bus_mod", lambda: None)()
    connect = getattr(bus_mod, "connect", None) if bus_mod is not None else None
    if not callable(connect):
        return None, db_file
    try:
        return connect(db_file), db_file
    except Exception:
        return None, db_file


def _close_fresh_conn(fresh: Any, db_file: str) -> None:
    bus_mod = getattr(_rs, "_bus_mod", lambda: None)()
    close_pooled = getattr(bus_mod, "close_pooled", None) if bus_mod is not None else None
    try:
        if callable(close_pooled) and db_file:
            close_pooled(db_file)
            return
    except Exception:
        pass
    try:
        fresh.close()
    except Exception:
        pass


def _truthy_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val or "").strip().lower() in ("1", "true", "yes", "on", "enable", "enabled")


def _auto_janitor_on_close_enabled(*, config: Mapping[str, Any] | None = None) -> bool:
    """Close-time automatic repo janitor sweep is opt-in (default False)."""
    if isinstance(config, Mapping):
        if "auto_janitor_on_close" in config and config["auto_janitor_on_close"] is not None:
            return _truthy_flag(config["auto_janitor_on_close"])
        hygiene_cfg = config.get("hygiene")
        if isinstance(hygiene_cfg, Mapping) and hygiene_cfg.get("auto_janitor_on_close") is not None:
            return _truthy_flag(hygiene_cfg.get("auto_janitor_on_close"))
    ctx = getattr(_rs, "get_plugin_ctx", lambda: None)()
    ctx_val = _ctx_config(ctx, "auto_janitor_on_close", None)
    if ctx_val is not None:
        return _truthy_flag(ctx_val)
    env_val = os.environ.get("HERMES_SWARM_AUTO_JANITOR_ON_CLOSE")
    if env_val is not None and str(env_val).strip() != "":
        return _truthy_flag(env_val)
    cfg = _runtime_cfg()
    if isinstance(cfg, Mapping):
        if "auto_janitor_on_close" in cfg and cfg["auto_janitor_on_close"] is not None:
            return _truthy_flag(cfg["auto_janitor_on_close"])
        hygiene_cfg = cfg.get("hygiene")
        if isinstance(hygiene_cfg, Mapping) and hygiene_cfg.get("auto_janitor_on_close") is not None:
            return _truthy_flag(hygiene_cfg.get("auto_janitor_on_close"))
    return False


def repo_janitor_close_sweep(
    conn: Any,
    scope_id: str,
    project_root: str,
    *,
    owner: str = "",
    enabled: bool | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Wave 28.15 close-time repo litter sweep (opt-in via ``auto_janitor_on_close``)."""
    opt_in = _auto_janitor_on_close_enabled(config=config) if enabled is None else bool(enabled)
    if not opt_in:
        return {"ok": True, "skipped": "auto_janitor_disabled", "swept_count": 0, "moved": []}
    if not project_root or not os.path.isdir(project_root):
        return {"ok": False, "skipped": "no_project_root", "swept_count": 0, "moved": []}
    janitor = _mod("_hygiene.repo_janitor")
    if janitor is None:
        return {"ok": False, "skipped": "module_unavailable", "swept_count": 0, "moved": []}
    try:
        report = janitor.sweep_scratch(project_root, owner=owner or "primary", scope_id=scope_id)
        return dict(report or {})
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "swept_count": 0, "moved": []}


def wiki_close_update(
    scope_id: str,
    project_root: str,
    *,
    verified: bool = False,
    cancelled: bool = False,
    summary: str = "",
    closed_by: str = "",
) -> dict[str, Any]:
    """Wave 28.13 close update: ensure the locked ``.swarm/wiki`` pages and append an INDEX line."""
    if not project_root or not os.path.isdir(project_root):
        return {"ok": False, "skipped": "no_project_root"}
    wiki = _mod("_spaces.wiki")
    if wiki is None:
        return {"ok": False, "skipped": "module_unavailable"}
    try:
        # Project-durable wiki state (no scope_id) so /swarm onboard reads across scopes.
        swarm_dir = wiki.resolve_swarm_dir(project_root=project_root)
        ensured = wiki.ensure_wiki(swarm_dir)
        stamp = time.strftime("%Y-%m-%d %H:%M", time.gmtime())
        outcome = "verified close" if verified else ("cancelled" if cancelled else "closed")
        who = f" by {closed_by}" if closed_by else ""
        tail = f": {summary.strip()[:200]}" if str(summary or "").strip() else ""
        line = f"- `{stamp}Z` — scope `{scope_id}` {outcome}{who}{tail}\n"
        written = wiki.write_wiki_page(
            swarm_dir,
            "INDEX",
            line,
            append=True,
            trust_origin="verified_local_tool",
            source="scope_close",
        )
        return {
            "ok": bool(ensured.get("ok")) and bool(written.get("ok")),
            "swarm_dir": str(swarm_dir),
            "wiki_dir": ensured.get("dir"),
            "page": written.get("page"),
            "path": written.get("path"),
            "created": ensured.get("created"),
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def ssh_devbox_close_report(conn: Any, scope_id: str, project_root: str) -> dict[str, Any]:
    """Close-time remote SSH devbox config status report."""
    ssh = _mod("_devops.ssh_devbox")
    if ssh is None:
        return {"ok": False, "skipped": "module_unavailable"}
    out: dict[str, Any] = {"ok": True, "configured": False}
    try:
        cfg = ssh.load_remote_ssh_config(project_root or "")
        out["configured"] = bool(cfg.get("configured") and cfg.get("host"))
        if out["configured"]:
            out["host"] = str(cfg.get("host") or "")
    except Exception as exc:
        out["ok"] = False
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def register_ssh_devbox_env(ctx: Any, *, project_root: str = "") -> dict[str, Any]:
    """Register ``SWARM_SSH_OPTS`` through the public ``ssh_devbox.install_session_env`` seam.

    When *project_root* is omitted, the resolver queries the active workspace CWD dynamically
    on every call (``ctx.session_cwd()`` / ``resolve_agent_cwd(ctx)`` / ``HERMES_SESSION_CWD`` /
    ``os.getcwd()``) so workspace switches pick up the new project's ``remote_ssh`` config.
    """
    ssh = _mod("_devops.ssh_devbox")
    if ssh is None:
        return {"registered": False, "reason": "module_unavailable"}

    pinned_root = str(project_root or "").strip()

    def _current_root() -> str:
        if pinned_root:
            return pinned_root
        sess_cwd = getattr(ctx, "session_cwd", None) if ctx is not None else None
        if callable(sess_cwd):
            with contextlib.suppress(Exception):
                val = str(sess_cwd() or "").strip()
                if val:
                    return val
        cwd_fn = getattr(_rs, "resolve_agent_cwd", None)
        if callable(cwd_fn):
            with contextlib.suppress(Exception):
                val = str(cwd_fn(ctx) or "").strip()
                if val:
                    return val
        env_cwd = str(os.environ.get("HERMES_SESSION_CWD") or "").strip()
        if env_cwd:
            return env_cwd
        with contextlib.suppress(Exception):
            return os.getcwd()
        return ""

    def _resolve(session_id: str = "") -> dict[str, str]:
        try:
            cfg = ssh.load_remote_ssh_config(_current_root())
            if not (cfg.get("configured") and cfg.get("host")):
                return {}
            return dict(ssh.remote_session_env(cfg))
        except Exception:
            return {}

    try:
        res = ssh.install_session_env(ctx, _resolve)
        out = dict(res or {})
        out["resolver"] = _resolve
        return out
    except Exception as exc:
        return {"registered": False, "reason": f"{type(exc).__name__}: {exc}"}


def _steward_event(
    conn: Any,
    scope: Mapping[str, Any],
    scope_id: str,
    project_root: str,
    *,
    verified: bool = False,
    cancelled: bool = False,
    steps: list[dict[str, Any]] | None = None,
    closed_runs: int = 0,
) -> dict[str, Any]:
    disp = _mod("_stewards.dispatcher")
    if disp is not None and callable(getattr(disp, "hydrate_steward_event", None)):
        with contextlib.suppress(Exception):
            return dict(
                disp.hydrate_steward_event(
                    conn,
                    scope,
                    scope_id,
                    project_root,
                    verified=verified,
                    cancelled=cancelled,
                    steps=steps,
                    closed_runs=closed_runs,
                )
            )
    rows: list[dict[str, Any]] = []
    for step in steps or []:
        if isinstance(step, Mapping):
            rows.append(
                {
                    "name": str(step.get("name") or step.get("lane_key") or ""),
                    "role": str(step.get("role_profile") or ""),
                    "status": str(step.get("status") or "").strip().lower(),
                    "attempt": _int(step.get("attempt"), 1),
                }
            )
    retries = sum(max(0, _int(r.get("attempt"), 1) - 1) for r in rows)
    failed = sum(1 for r in rows if r.get("status") in ("failed", "error", "blocked", "stalled", "regressed"))
    ev: dict[str, Any] = {
        "scope_id": scope_id,
        "project_root": project_root,
        "steps": rows,
        "retries": retries,
        "failed_steps": failed,
        "verified": bool(verified),
        "cancelled": bool(cancelled),
    }
    if closed_runs:
        ev["closed_runs"] = int(closed_runs)
    with contextlib.suppress(Exception):
        raw = scope.get("metrics_json")
        metrics = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
        if isinstance(metrics, Mapping):
            wasted = _int(metrics.get("wasted_turns"), 0)
            if wasted:
                ev["wasted_turns"] = wasted
    return ev


def steward_post_close_dispatch(
    conn: Any,
    scope: Mapping[str, Any],
    scope_id: str,
    project_root: str,
    *,
    ctx: Any = None,
    verified: bool = False,
    cancelled: bool = False,
) -> dict[str, Any]:
    """Wave 28.16 post-close @steward dispatch, always off the critical path.

    With ``ctx.register_idle_task`` the dispatch is registered as an idle task (``defer=True``);
    without it the dispatch runs on a daemon thread so scope close never waits on Stewards.
    """
    disp = _mod("_stewards.dispatcher")
    if disp is None or not project_root:
        return {"ok": False, "skipped": "unavailable_or_no_project_root", "scheduled": "", "critical_path_wait_ms": 0}
    steps: list[dict[str, Any]] = []
    closed_runs = 0
    with contextlib.suppress(Exception):
        steps = [dict(r) for r in conn.execute("SELECT * FROM steps WHERE scope_id=?", (scope_id,)).fetchall()]
    with contextlib.suppress(Exception):
        owner = str(scope.get("owner_session") or "")
        row = conn.execute(
            "SELECT COUNT(*) FROM scopes WHERE state='closed' AND closed_ts IS NOT NULL AND owner_session=?",
            (owner,),
        ).fetchone()
        closed_runs = _int(row[0] if row is not None else 0, 0)
    event = _steward_event(
        conn,
        scope,
        scope_id,
        project_root,
        verified=verified,
        cancelled=cancelled,
        steps=steps,
        closed_runs=closed_runs,
    )
    ctx_eff = ctx if ctx is not None else getattr(_rs, "get_plugin_ctx", lambda: None)()
    cfg = dict(_runtime_cfg() or {})
    warden_pre = _mod("_stewards.warden")
    default_rsi = str(getattr(warden_pre, "DEFAULT_RSI_MODE", "shadow") or "shadow")
    if "rsi_mode" not in cfg or cfg.get("rsi_mode") is None or str(cfg.get("rsi_mode")).strip() == "":
        cfg["rsi_mode"] = default_rsi
    ctx_rsi = _ctx_config(ctx_eff, "rsi_mode", None)
    if ctx_rsi is not None and str(ctx_rsi).strip() != "":
        cfg["rsi_mode"] = ctx_rsi
    db_file = _conn_db_file(conn)

    def _run_dispatch_fresh(_run: Any = None, *, use_conn: Any = None) -> Any:
        """Run canary observation + post-close dispatch on an open/fresh bus connection."""
        fresh = None
        path = ""
        if use_conn is not None:
            active_conn = use_conn
        else:
            fresh, path = _open_bus_conn(db_file)
            active_conn = fresh if fresh is not None else conn
        try:
            with contextlib.suppress(Exception):
                warden_mod = _mod("_stewards.warden")
                ledger_mod = _mod("_stewards.canary_ledger")
                resolved_mode = warden_mod.resolve_rsi_mode(config=cfg) if warden_mod is not None else "off"
                if (
                    warden_mod is not None
                    and ledger_mod is not None
                    and resolved_mode in ("canary_auto", "propose_only", "shadow")
                ):
                    ledger_mod.observe_run_outcome(
                        active_conn,
                        project_root=project_root,
                        scope_id=scope_id,
                        metrics=event.get("baseline_metrics") if isinstance(event.get("baseline_metrics"), Mapping) else {},
                    )
            return disp.dispatch(
                ctx_eff, event, project_root=project_root, conn=active_conn, config=cfg, defer=False
            )
        finally:
            if fresh is not None:
                _close_fresh_conn(fresh, path)

    # Lightweight deterministic shadow/post-close pass runs inline when not cancelled so
    # `rsi_mutations` rows persist immediately at scope close (never lost to a volatile
    # 1h RAM-only idle queue on gateway restart), while STILL registering the shared
    # 1h idle task when the host exposes `register_idle_task` (preserving LCK-06 / HSW-09).
    warden_eff = _mod("_stewards.warden")
    eff_mode = warden_eff.resolve_rsi_mode(config=cfg) if warden_eff is not None else "shadow"
    inline_rep: dict[str, Any] = {}
    inline_ran = False
    inline_wait_ms = 0.0
    if not cancelled and eff_mode in ("propose_only", "canary_auto", "shadow"):
        t0 = time.monotonic()
        try:
            rep = _run_dispatch_fresh(use_conn=conn if conn is not None else None)
            inline_wait_ms = round((time.monotonic() - t0) * 1000.0, 2)
            inline_rep = dict(rep) if isinstance(rep, Mapping) else {}
            inline_ran = True
        except Exception as exc:
            inline_wait_ms = round((time.monotonic() - t0) * 1000.0, 2)
            logger.warning("steward inline shadow dispatch failed (%s): %s", scope_id, exc)

    reg_idle = getattr(ctx_eff, "register_idle_task", None) if ctx_eff is not None else None
    if callable(reg_idle):
        try:
            global _STEWARD_IDLE_REGISTERED
            try:
                sig = inspect.signature(reg_idle)
                needs_interval = "interval_hours" in sig.parameters
            except (TypeError, ValueError):
                needs_interval = False
            # LCK-06 / HSW-09: register ONE shared idle task at interval_hours=1.0 (Hermes floor),
            # draining a bounded FIFO queue instead of leaking per-scope tasks at 0.25h.
            with _STEWARD_IDLE_LOCK:
                if not inline_ran:
                    _STEWARD_IDLE_QUEUE.append(_run_dispatch_fresh)
                should_reg = not _STEWARD_IDLE_REGISTERED
                if should_reg:
                    _STEWARD_IDLE_REGISTERED = True

            def _drain_steward_queue(_run: Any = None) -> list[Any]:
                items: list[Any] = []
                with _STEWARD_IDLE_LOCK:
                    while _STEWARD_IDLE_QUEUE:
                        items.append(_STEWARD_IDLE_QUEUE.popleft())
                out_q: list[Any] = []
                for fn in items:
                    with contextlib.suppress(Exception):
                        out_q.append(fn(_run))
                return out_q

            if should_reg:
                if needs_interval:
                    reg_idle(_STEWARD_IDLE_TASK_NAME, _drain_steward_queue, interval_hours=1.0)
                else:
                    disp_reg_idle = getattr(disp, "_register_idle", None)
                    if callable(disp_reg_idle):
                        if not disp_reg_idle(ctx_eff, _drain_steward_queue):
                            raise RuntimeError("dispatcher._register_idle returned False")
                    else:
                        reg_idle(_STEWARD_IDLE_TASK_NAME, _drain_steward_queue)
            return {
                "ok": bool(inline_rep.get("ok", True)) if inline_ran else True,
                "scope_id": scope_id,
                "scheduled": "idle_task",
                "idle_task_name": _STEWARD_IDLE_TASK_NAME,
                "mode": eff_mode,
                "triggers": inline_rep.get("triggers") if inline_ran and "triggers" in inline_rep else disp.evaluate_triggers(event),
                "woke": list(inline_rep.get("woke") or []) if inline_ran else [],
                "proposals": list(inline_rep.get("proposals") or []) if inline_ran else [],
                "applied": list(inline_rep.get("applied") or []) if inline_ran else [],
                "rejected": list(inline_rep.get("rejected") or []) if inline_ran else [],
                "mutations": list(inline_rep.get("mutations") or []) if inline_ran else [],
                "tokens": _int(inline_rep.get("tokens"), 0) if inline_ran else 0,
                "llm_calls": _int(inline_rep.get("llm_calls"), 0) if inline_ran else 0,
                "inline_duration_ms": inline_wait_ms,
                "critical_path_wait_ms": inline_wait_ms if inline_ran else 0,
            }
        except Exception:
            with _STEWARD_IDLE_LOCK:
                _STEWARD_IDLE_REGISTERED = False
            # Hermes v1.0.8 signature/policy mismatch: fall back cleanly to inline/thread
            # instead of dropping post-close @steward dispatch and canary observation.
            pass
    if inline_ran:
        return {
            "ok": bool(inline_rep.get("ok", True)),
            "scope_id": scope_id,
            "scheduled": "inline",
            "mode": eff_mode,
            "triggers": inline_rep.get("triggers") if "triggers" in inline_rep else disp.evaluate_triggers(event),
            "woke": list(inline_rep.get("woke") or []),
            "proposals": list(inline_rep.get("proposals") or []),
            "applied": list(inline_rep.get("applied") or []),
            "rejected": list(inline_rep.get("rejected") or []),
            "mutations": list(inline_rep.get("mutations") or []),
            "tokens": _int(inline_rep.get("tokens"), 0),
            "llm_calls": _int(inline_rep.get("llm_calls"), 0),
            "inline_duration_ms": inline_wait_ms,
            "critical_path_wait_ms": inline_wait_ms,
            "report": inline_rep,
        }
    box: dict[str, Any] = {}

    def _run() -> None:
        try:
            box["report"] = _run_dispatch_fresh()
        except Exception as exc:  # pragma: no cover - background thread fail-safe
            box["error"] = f"{type(exc).__name__}: {exc}"

    try:
        thread = threading.Thread(target=_run, name=f"steward-close-{scope_id}"[:48], daemon=True)
        thread.start()
        return {
            "ok": True,
            "scheduled": "thread",
            "thread": thread,
            "event": {"steps": len(event.get("steps") or []), "closed_runs": closed_runs},
            "critical_path_wait_ms": 0,
        }
    except Exception as exc:
        return {"ok": False, "scheduled": "", "error": f"{type(exc).__name__}: {exc}", "critical_path_wait_ms": 0}


def _collect_close_proof_inputs(conn: Any, scope_id: str) -> tuple[int, int, list[dict[str, Any]]]:
    """Read-only summary of deliverable/proof/evidence artifacts for the close proof capsule."""
    deliv_cnt = 0
    checks_cnt = 0
    proofs: list[dict[str, Any]] = []
    if conn is None or not scope_id:
        return deliv_cnt, checks_cnt, proofs
    _proof_types = frozenset({"screenshot", "image", "visual_diff", "proof_log", "proof_report"})
    _internal_names = frozenset({"submit", "completion-receipt.json", "verdict", "artifact.md"})
    with contextlib.suppress(Exception):
        rows = conn.execute(
            "SELECT id, type, name, meta_json FROM artifacts WHERE scope_id=? ORDER BY id DESC LIMIT 200",
            (scope_id,),
        ).fetchall()
        for r in rows:
            atype = str((r["type"] if isinstance(r, Mapping) else r[1]) or "").strip().lower()
            aname = str((r["name"] if isinstance(r, Mapping) else r[2]) or "").strip()
            aid = r["id"] if isinstance(r, Mapping) else r[0]
            raw_meta = (r["meta_json"] if isinstance(r, Mapping) else r[3]) or "{}"
            mime = ""
            with contextlib.suppress(Exception):
                meta = json.loads(raw_meta) if isinstance(raw_meta, str) else (raw_meta if isinstance(raw_meta, Mapping) else {})
                mime = str(meta.get("mime_type") or "").strip().lower()
            if atype == "evidence":
                checks_cnt += 1
            elif atype in _proof_types or mime.startswith("image/"):
                proofs.append({"id": aid, "type": atype, "name": aname, "mime_type": mime})
            elif atype == "file" and aname.lower() not in _internal_names:
                deliv_cnt += 1
    return deliv_cnt, checks_cnt, proofs


def run_close_time_hooks(conn: Any, scope_id: str, *, result: Any = None, cancelled: bool = False) -> dict[str, Any]:
    """Run every deferred v0.28 close-time hook for one closing scope (fail-safe per hook)."""
    out: dict[str, Any] = {
        "scope_id": scope_id,
        "cancelled": bool(cancelled),
        "repo_janitor": {},
        "wiki": {},
        "ssh_devbox": {},
        "stewards": {},
        "proof_capsule": {},
        "roi": {},
    }
    try:
        scope = _scope_row(conn, scope_id)
        if not scope:
            out["skipped"] = "scope_not_found"
            return out
        project_root = _scope_project_root(scope)
        owner = str(scope.get("owner_session") or "")
        res_d = result if isinstance(result, Mapping) else {}
        verified = bool(res_d.get("verified"))
        summary = str(res_d.get("summary") or "")
        closed_by = str(res_d.get("closed_by") or "")
        steps_for_root: list[dict[str, Any]] = []
        with contextlib.suppress(Exception):
            if conn is not None:
                steps_for_root = [
                    dict(r) for r in conn.execute("SELECT * FROM steps WHERE scope_id=?", (scope_id,)).fetchall()
                ]
        vision_anchor = str(scope.get("vision_anchor") or "").strip()
        if not vision_anchor:
            raw_va = scope.get("vision_anchor_json")
            if isinstance(raw_va, Mapping):
                vision_anchor = str(raw_va.get("goal") or raw_va.get("vision") or raw_va.get("text") or "").strip()
            elif isinstance(raw_va, str) and raw_va.strip():
                with contextlib.suppress(Exception):
                    parsed_va = json.loads(raw_va)
                    if isinstance(parsed_va, str):
                        vision_anchor = parsed_va.strip()
                    elif isinstance(parsed_va, Mapping):
                        vision_anchor = str(
                            parsed_va.get("goal") or parsed_va.get("vision") or parsed_va.get("text") or ""
                        ).strip()
                if not vision_anchor and not raw_va.lstrip().startswith(("{", "[")):
                    vision_anchor = raw_va.strip().strip('"')
        if not vision_anchor:
            with contextlib.suppress(Exception):
                raw_lp = scope.get("loop_spec_json")
                lp = json.loads(raw_lp) if isinstance(raw_lp, str) and raw_lp.strip() else {}
                if isinstance(lp, Mapping):
                    vision_anchor = str(lp.get("goal") or "").strip()
        layout = _mod("_brain.layout")
        deliverable_root = project_root
        if layout is not None and callable(getattr(layout, "resolve_deliverable_root", None)) and project_root:
            with contextlib.suppress(Exception):
                deliverable_root = str(
                    layout.resolve_deliverable_root(project_root, goal=vision_anchor, steps=steps_for_root) or project_root
                )
        out["project_root"] = project_root
        out["deliverable_root"] = deliverable_root
        out["repo_janitor"] = repo_janitor_close_sweep(conn, scope_id, project_root, owner=owner)
        out["wiki"] = wiki_close_update(
            scope_id,
            deliverable_root,
            verified=verified,
            cancelled=cancelled,
            summary=summary,
            closed_by=closed_by,
        )
        out["ssh_devbox"] = ssh_devbox_close_report(conn, scope_id, deliverable_root)
        out["stewards"] = steward_post_close_dispatch(
            conn, scope, scope_id, deliverable_root, verified=verified, cancelled=cancelled
        )
        # Seed NORTH_STAR.md (if still placeholder), build proof_capsule, and append ledger.json (zero LLM).
        ns_seeded = False
        ledger_updated = False
        capsule: dict[str, Any] = {}
        try:
            deliv_cnt, checks_cnt, proofs = _collect_close_proof_inputs(conn, scope_id)
            if layout is not None and callable(getattr(layout, "build_proof_capsule", None)):
                capsule = layout.build_proof_capsule(
                    scope_id,
                    deliverable_root=deliverable_root,
                    verified=verified,
                    cancelled=cancelled,
                    summary=summary,
                    deliverables_count=deliv_cnt,
                    proof_artifacts=proofs,
                    checks_count=checks_cnt,
                )
                out["proof_capsule"] = capsule
            if deliverable_root and os.path.isdir(deliverable_root) and layout is not None:
                if callable(getattr(layout, "resolve_swarm_dir", None)):
                    proj_swarm_dir = Path(layout.resolve_swarm_dir(deliverable_root))
                    scope_swarm_dir = Path(layout.resolve_swarm_dir(deliverable_root, scope_id=scope_id))
                else:
                    proj_swarm_dir = None
                    scope_swarm_dir = None
                if proj_swarm_dir is not None:
                    domain_name = Path(deliverable_root).name if deliverable_root != project_root else ""
                    if callable(getattr(layout, "seed_north_star_if_placeholder", None)) and vision_anchor:
                        ns_seeded = bool(
                            layout.seed_north_star_if_placeholder(
                                proj_swarm_dir,
                                primary_session=owner,
                                domain=domain_name,
                                vision_anchor=vision_anchor,
                            )
                        )
                        if scope_swarm_dir is not None and scope_swarm_dir != proj_swarm_dir:
                            layout.seed_north_star_if_placeholder(
                                scope_swarm_dir,
                                primary_session=owner,
                                domain=domain_name,
                                vision_anchor=vision_anchor,
                            )
                    if callable(getattr(layout, "append_ledger_outcome", None)) and not cancelled:
                        lres = layout.append_ledger_outcome(
                            proj_swarm_dir,
                            {
                                "scope_id": scope_id,
                                "deliverable_root": deliverable_root,
                                "verified": bool(verified),
                                "summary": summary[:300],
                                "closed_by": closed_by,
                                "deliverables_count": deliv_cnt,
                                "proof_count": len(proofs),
                                "checks_count": checks_cnt,
                                "proof_refs": capsule.get("proof_refs") or [],
                                "ts": capsule.get("ts") or time.time(),
                            },
                        )
                        ledger_updated = bool(lres.get("ok"))
        except Exception as exc:
            out["brain_error"] = f"{type(exc).__name__}: {exc}"
        warden_roi = _mod("_stewards.warden")
        cfg_roi = dict(_runtime_cfg() or {})
        out["roi"] = {
            "north_star_seeded": ns_seeded,
            "ledger_updated": ledger_updated,
            "proof_capsule_present": bool(capsule),
            "steward_triggers_count": len((out.get("stewards") or {}).get("triggers") or []),
            "rsi_mode": (
                warden_roi.resolve_rsi_tier(config=cfg_roi)
                if warden_roi is not None and callable(getattr(warden_roi, "resolve_rsi_tier", None))
                else str(cfg_roi.get("rsi_mode") or "shadow")
            ),
        }
        # Persist the close-hook report under the resolved swarm state dir (external
        # `$HERMES_HOME/plugin-data/hermes-swarm/state/scopes/<scope_id>/close_hooks/` for clean
        # repos; `<deliverable_root>/.swarm/close_hooks/` only when `.swarm/` already exists).
        try:
            if not cancelled and deliverable_root and os.path.isdir(deliverable_root):
                if layout is not None and callable(getattr(layout, "resolve_swarm_dir", None)):
                    swarm_dir = Path(layout.resolve_swarm_dir(deliverable_root, scope_id=scope_id))
                elif (Path(deliverable_root) / ".swarm").exists():
                    swarm_dir = Path(deliverable_root) / ".swarm"
                else:
                    pu = _mod("path_utils")
                    if pu is not None and callable(getattr(pu, "hermes_swarm_state_root", None)):
                        swarm_dir = Path(pu.hermes_swarm_state_root()) / "scopes" / str(scope_id)
                    else:
                        env_home = str(os.environ.get("HERMES_HOME") or "").strip()
                        home = Path(env_home).expanduser() if env_home else Path.home() / ".hermes"
                        swarm_dir = home / "plugin-data" / "hermes-swarm" / "state" / "scopes" / str(scope_id)
                report_dir = swarm_dir / "close_hooks"
                report_dir.mkdir(parents=True, exist_ok=True)
                report_path = report_dir / f"{scope_id}.json"
                safe = {k: v for k, v in out.items() if k not in ("thread", "repo_janitor")}
                safe["repo_janitor"] = {
                    k: v
                    for k, v in (out.get("repo_janitor") or {}).items()
                    if k in ("ok", "swept_count", "archived_dir", "manifest_path", "skipped", "non_git_skipped")
                }
                report_path.write_text(json.dumps(safe, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
                out["report_path"] = str(report_path)
        except Exception as exc:
            out["report_path_error"] = f"{type(exc).__name__}: {exc}"
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


__all__ = [
    "LAUNCH_CALLS_PER_SHARD",
    "LAUNCH_SEAT_CEILING",
    "LAUNCH_TOKENS_PER_SEAT",
    "apply_launch_envelope_to_scope",
    "consume_launch_envelope",
    "estimate_launch_envelope",
    "launch_spend_shield",
    "note_observed_route",
    "observed_route",
    "pending_launch_envelope",
    "register_ssh_devbox_env",
    "repo_janitor_close_sweep",
    "reset_launch_envelopes_for_tests",
    "reset_observed_route_for_tests",
    "run_close_time_hooks",
    "ssh_devbox_close_report",
    "steward_post_close_dispatch",
    "wiki_close_update",
]

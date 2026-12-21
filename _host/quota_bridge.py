"""Zero-latency quota headroom bridge, route fallback and ``paused_quota_timer`` state.

Wave 28.2A. Reads the companion ``quota`` plugin's precomputed
``$HERMES_HOME/quota_cache.json`` (sub-millisecond, zero network I/O) and falls back to
Hermes' public ``agent.account_usage.fetch_account_usage(provider, read_only=True)``
only when the cache is absent or stale — never refreshing or rotating OAuth tokens.

When a provider is at/above ``90%`` used, :func:`route_fallback_decision` steps down to a
healthier ``advanced-delegation`` route; when every eligible route is exhausted and a
``reset_at`` is known it returns the ``paused_quota_timer`` decision with a persisted
watchdog wake at ``reset_at + 60s`` (:func:`park_quota_timer` writes the record and
:func:`wake_due_quota_pauses` fires it from the watchdog sweep).

Public surface
--------------
Headroom   ``read_provider_headroom``, ``quota_cache_path``, ``load_quota_cache``
Routes     ``eligible_routes``, ``choose_healthier_route``, ``route_fallback_decision``
Rotation   ``rotate_credential_pool``
Downshift  ``record_route_downshift``, ``route_override_for``, ``clear_route_downshift``
Parking    ``build_quota_pause_record``, ``park_quota_timer``, ``quota_pause_state``,
           ``clear_quota_pause``, ``wake_due_quota_pauses``
"""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("hermes_swarm.quota_bridge")

QUOTA_CACHE_NAME = "quota_cache.json"
QUOTA_EXHAUSTED_PERCENT = 90.0
QUOTA_CACHE_TTL_S = 1800.0
QUOTA_WAKE_SLACK_S = 60.0
PAUSED_QUOTA_TIMER = "paused_quota_timer"
QUOTA_PAUSE_KEY = "paused_quota_timer"
QUOTA_WAKE_RULE = "paused_quota_timer_wake"
QUOTA_ROUTE_OVERRIDE_TTL_S = 900.0
QUOTA_HIGH_FANOUT_MIN = 4

_ROOT_PKG = (__package__ or "").rpartition(".")[0]

_PROVIDER_ALIASES: dict[str, str] = {
    "claude": "anthropic",
    "claude-code": "anthropic",
    "anthropic": "anthropic",
    "codex": "openai-codex",
    "openai-codex": "openai-codex",
    "google": "gemini",
    "gemini": "gemini",
    "vertex": "gemini",
    "xai": "grok",
    "grok": "grok",
    "nous-portal": "nous",
    "nous": "nous",
    "openrouter": "openrouter",
}

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}

_OVERRIDE_LOCK = threading.Lock()
_ROUTE_OVERRIDES: dict[tuple[str, str], dict[str, Any]] = {}


# ── small coercion helpers ───────────────────────────────────────────────────
def _coerce_ts(value: Any) -> float | None:
    """Parse an ISO-8601 string, ``datetime`` or epoch number into UTC epoch seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return float(dt.astimezone(timezone.utc).timestamp())
    if isinstance(value, (int, float)):
        ts = float(value)
        return ts if ts > 0 else None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        pass
    try:
        text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.astimezone(timezone.utc).timestamp())
    except (TypeError, ValueError):
        return None


def _coerce_percent(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN
        return None
    return max(0.0, min(100.0, num))


def _parse_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _resolve_bus(bus_mod: Any = None) -> Any:
    if bus_mod is not None:
        return bus_mod
    names = [f"{_ROOT_PKG}.bus"] if _ROOT_PKG else []
    names += ["hermes_swarm.bus", "swarm_bus_test_pkg.bus", "bus"]
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
        with contextlib.suppress(Exception):
            return importlib.import_module(name)
    return None


def _resolve_loop_driver(loop_driver: Any = None) -> Any:
    if loop_driver is not None:
        return loop_driver
    names = [f"{_ROOT_PKG}.loop_driver"] if _ROOT_PKG else []
    names += ["hermes_swarm.loop_driver", "loop_driver"]
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
        with contextlib.suppress(Exception):
            return importlib.import_module(name)
    return None


# ── quota_cache.json reader (sub-millisecond, zero network) ──────────────────
def _sdk_compat_mod() -> Any:
    for name in (f"{_ROOT_PKG}._host.sdk_compat" if _ROOT_PKG else "", "_host.sdk_compat", "hermes_swarm_sdk_compat"):
        if not name:
            continue
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    for name in (f"{_ROOT_PKG}._host.sdk_compat" if _ROOT_PKG else "", "_host.sdk_compat"):
        if not name:
            continue
        with contextlib.suppress(Exception):
            return importlib.import_module(name)
    return None


def quota_cache_path() -> Path | None:
    """``$HERMES_HOME/quota_cache.json`` via ``sdk_compat.hermes_home()``."""
    raw = str(os.environ.get("HERMES_HOME") or "").strip()
    if raw:
        return Path(raw) / QUOTA_CACHE_NAME
    sdk = _sdk_compat_mod()
    home_fn = getattr(sdk, "hermes_home", None) if sdk is not None else None
    if callable(home_fn):
        with contextlib.suppress(Exception):
            home = home_fn()
            if home is not None:
                return Path(home) / QUOTA_CACHE_NAME
    return None


def reset_for_tests() -> None:
    """Drop the parsed-cache and route-override memory (tests only)."""
    with _CACHE_LOCK:
        _CACHE.clear()
    with _OVERRIDE_LOCK:
        _ROUTE_OVERRIDES.clear()


def load_quota_cache(path: str | Path | None = None) -> dict[str, Any]:
    """Parse ``quota_cache.json`` once per ``(mtime_ns, size)``; never raises."""
    p = Path(path) if path is not None else quota_cache_path()
    empty: dict[str, Any] = {"fetched_at": None, "providers": {}}
    if p is None:
        return empty
    try:
        stat = p.stat()
    except OSError:
        return empty
    sig = (int(stat.st_mtime_ns), int(stat.st_size))
    key = str(p)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return empty
    if not isinstance(data, dict):
        return empty
    with _CACHE_LOCK:
        if len(_CACHE) > 16:
            _CACHE.clear()
        _CACHE[key] = (sig, data)
    return data


def _has_quota_plugin(ctx: Any) -> bool:
    fn = getattr(ctx, "has_plugin", None) if ctx is not None else None
    if not callable(fn):
        return False
    with contextlib.suppress(Exception):
        return bool(fn("quota"))
    return False


def _provider_keys(provider: str) -> list[str]:
    raw = str(provider or "").strip().lower()
    out: list[str] = []
    if raw:
        out.append(raw)
    alias = _PROVIDER_ALIASES.get(raw, "")
    if alias and alias not in out:
        out.append(alias)
    short = raw.split("/", 1)[0].strip()
    if short and short not in out:
        out.append(short)
        alias_s = _PROVIDER_ALIASES.get(short, "")
        if alias_s and alias_s not in out:
            out.append(alias_s)
    return out


def _lookup_provider_record(cache: Mapping[str, Any], provider: str) -> tuple[str, dict[str, Any] | None]:
    raw_providers = cache.get("providers")
    providers: Mapping[str, Any] = raw_providers if isinstance(raw_providers, Mapping) else {}
    lowered = {str(k).lower(): (str(k), v) for k, v in providers.items() if isinstance(v, Mapping)}
    for key in _provider_keys(provider):
        if key in lowered:
            return lowered[key]
    return "", None


def _expand_accounts(record: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Every account record for a provider (Codex may carry ``accounts[]``)."""
    if not isinstance(record, Mapping):
        return []
    accounts = record.get("accounts")
    if isinstance(accounts, list) and accounts:
        out = [dict(a) for a in accounts if isinstance(a, Mapping)]
        if out:
            return out
    return [dict(record)]


def _account_label_of(account: Mapping[str, Any]) -> str:
    for key in ("account_label", "label"):
        val = str(account.get(key) or "").strip()
        if val:
            return val
    return ""


def _account_matches(account: Mapping[str, Any], account_label: str) -> bool:
    want = str(account_label or "").strip().lower()
    if not want:
        return True
    labels = {str(account.get(k) or "").strip().lower() for k in ("label", "account_label", "id", "name")}
    labels.discard("")
    if want in labels:
        return True
    return any(want in lbl for lbl in labels)


def _norm_windows(account: Mapping[str, Any], account_label: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    raw_windows = account.get("windows")
    if not isinstance(raw_windows, list):
        return out
    for w in raw_windows:
        if not isinstance(w, Mapping):
            continue
        out.append(
            {
                "label": str(w.get("label") or ""),
                "used_percent": _coerce_percent(w.get("used_percent")),
                "reset_at": _coerce_ts(w.get("reset_at")),
                "scope": str(w.get("scope") or "account").strip().lower() or "account",
                "detail": str(w.get("detail") or "")[:160],
                "account_label": account_label,
            }
        )
    return out


def _headroom_from_windows(
    provider: str,
    account_label: str,
    windows: list[dict[str, Any]],
    *,
    source: str,
    now_ts: float,
    age_s: float | None = None,
    stale: bool = False,
    limiting_account: str = "",
    accounts: list[str] | None = None,
    special_reset: Mapping[str, Any] | None = None,
    identity: str = "",
) -> dict[str, Any]:
    usable = [w for w in windows if w.get("used_percent") is not None]
    account_scoped = [w for w in usable if str(w.get("scope") or "account") == "account"]
    pool = account_scoped or usable
    worst = max(pool, key=lambda w: float(w["used_percent"])) if pool else None
    used = float(worst["used_percent"]) if worst is not None else None
    reset_at = _coerce_ts(worst.get("reset_at")) if worst is not None else None
    limiter = str(limiting_account or "")
    if not limiter and worst is not None:
        limiter = str(worst.get("account_label") or "")
    exhausted = bool(used is not None and used >= QUOTA_EXHAUSTED_PERCENT)
    return {
        "ok": True,
        "provider": str(provider or ""),
        "account_label": str(account_label or ""),
        "source": str(source or "none"),
        "available": bool(usable),
        "used_percent": used,
        "remaining_percent": (max(0.0, 100.0 - used) if used is not None else None),
        "reset_at": reset_at,
        "reset_at_iso": (str(worst.get("reset_at_iso") or "") if worst is not None else ""),
        "exhausted": exhausted,
        "threshold": QUOTA_EXHAUSTED_PERCENT,
        "windows": windows,
        "limiting_account": limiter,
        "accounts": list(accounts or []),
        "special_reset": dict(special_reset) if isinstance(special_reset, Mapping) else None,
        "identity": str(identity or ""),
        "stale": bool(stale),
        "age_s": age_s,
        "ts": float(now_ts),
    }


def _empty_headroom(provider: str, account_label: str, now_ts: float, source: str = "none") -> dict[str, Any]:
    return _headroom_from_windows(provider, account_label, [], source=source, now_ts=now_ts)


def _special_reset_for(cache: Mapping[str, Any], provider: str) -> dict[str, Any] | None:
    keys = set(_provider_keys(provider))
    if not keys & {"openai-codex", "codex"}:
        return None
    special = cache.get("codex_special_reset")
    return dict(special) if isinstance(special, Mapping) else None


def read_from_cache(
    provider: str,
    account_label: str = "",
    *,
    ctx: Any = None,
    now: float | None = None,
    cache_path: str | Path | None = None,
    ttl_s: float = QUOTA_CACHE_TTL_S,
) -> dict[str, Any] | None:
    """Read provider headroom from ``quota_cache.json``; ``None`` when absent/stale."""
    now_ts = float(now) if now is not None else time.time()
    cache = load_quota_cache(cache_path)
    slug, record = _lookup_provider_record(cache, provider)
    if record is None:
        return None
    fetched_ts = _coerce_ts(cache.get("fetched_at"))
    age_s = (now_ts - fetched_ts) if fetched_ts is not None else None
    stale = bool(age_s is not None and age_s > float(ttl_s))
    if stale and not _has_quota_plugin(ctx):
        return None
    accounts = _expand_accounts(record)
    if account_label:
        matched = [a for a in accounts if _account_matches(a, account_label)]
        if not matched:
            return _empty_headroom(provider, account_label, now_ts, source="cache")
        accounts = matched
    windows: list[dict[str, Any]] = []
    account_labels: list[str] = []
    for acct in accounts:
        lbl = _account_label_of(acct)
        if lbl:
            account_labels.append(lbl)
        windows.extend(_norm_windows(acct, lbl))
    for w in windows:
        w["reset_at_iso"] = ""
    special = _special_reset_for(cache, slug or provider)
    info = _headroom_from_windows(
        slug or provider,
        account_label,
        windows,
        source="cache",
        now_ts=now_ts,
        age_s=age_s,
        stale=stale,
        accounts=account_labels,
        special_reset=special,
        identity=str(record.get("identity") or record.get("account_label") or ""),
    )
    info["cache_provider"] = slug
    if not info["available"] and record.get("unavailable_reason"):
        info["unavailable_reason"] = str(record.get("unavailable_reason") or "")
    return info


def _lazy_host_attr(module_path: str, attr: str) -> Any:
    mod = sys.modules.get(module_path)
    if mod is None:
        with contextlib.suppress(Exception):
            mod = importlib.import_module(module_path)
    return getattr(mod, attr, None) if mod is not None else None


def read_from_host(provider: str, account_label: str = "", *, snapshot_fn: Any = None, now: float | None = None) -> dict[str, Any] | None:
    """Fallback through ``agent.account_usage.fetch_account_usage(provider, read_only=True)``."""
    now_ts = float(now) if now is not None else time.time()
    fn = snapshot_fn
    if fn is None:
        fn = _lazy_host_attr("agent.account_usage", "fetch_account_usage")
    if not callable(fn):
        return None
    try:
        snap = fn(provider, read_only=True) if snapshot_fn is None else fn(provider)
    except TypeError:
        try:
            snap = fn(provider)
        except Exception:
            return None
    except Exception:
        return None
    if snap is None:
        return None
    raw_windows = getattr(snap, "windows", ()) or ()
    windows: list[dict[str, Any]] = []
    for w in raw_windows:
        windows.append(
            {
                "label": str(getattr(w, "label", "") or ""),
                "used_percent": _coerce_percent(getattr(w, "used_percent", None)),
                "reset_at": _coerce_ts(getattr(w, "reset_at", None)),
                "reset_at_iso": "",
                "scope": str(getattr(w, "scope", "account") or "account").strip().lower(),
                "detail": str(getattr(w, "detail", "") or "")[:160],
                "account_label": str(account_label or ""),
            }
        )
    unavailable = str(getattr(snap, "unavailable_reason", "") or "")
    info = _headroom_from_windows(
        str(getattr(snap, "provider", "") or provider),
        account_label,
        windows,
        source="host",
        now_ts=now_ts,
        age_s=0.0,
        stale=False,
        identity=str(getattr(snap, "identity", "") or ""),
    )
    if unavailable and not info["available"]:
        info["unavailable_reason"] = unavailable
    return info


def read_provider_headroom(
    provider: str,
    account_label: str = "",
    *,
    ctx: Any = None,
    now: float | None = None,
    allow_host: bool = True,
    cache_path: str | Path | None = None,
    snapshot_fn: Any = None,
    cache_ttl_s: float = QUOTA_CACHE_TTL_S,
) -> dict[str, Any]:
    """Zero-latency headroom for *provider* (cache first, host fallback, fail-open).

    The cache path is a stat + dict lookup + in-memory parse (< 1 ms, no network); the
    host ``fetch_account_usage(..., read_only=True)`` path runs only when the cache is
    absent, stale (without ``ctx.has_plugin("quota")``) or unusable.
    """
    started = time.perf_counter()
    now_ts = float(now) if now is not None else time.time()
    try:
        info = read_from_cache(
            provider, account_label, ctx=ctx, now=now_ts, cache_path=cache_path, ttl_s=cache_ttl_s
        )
        if (info is None or not info.get("available")) and allow_host and snapshot_fn is None:
            host_info = read_from_host(provider, account_label, now=now_ts)
            if host_info is not None and (info is None or host_info.get("available")):
                info = host_info
        if info is None and allow_host and snapshot_fn is not None:
            info = read_from_host(provider, account_label, snapshot_fn=snapshot_fn, now=now_ts)
        if info is None:
            info = _empty_headroom(provider, account_label, now_ts, source="none")
        info["latency_ms"] = round((time.perf_counter() - started) * 1000.0, 4)
        return info
    except Exception as exc:  # a quota read must never break a spawn or a turn
        out = _empty_headroom(provider, account_label, now_ts, source="none")
        out["error"] = f"{type(exc).__name__}: {exc}"[:160]
        out["latency_ms"] = round((time.perf_counter() - started) * 1000.0, 4)
        return out


def headroom_ok(info: Mapping[str, Any] | None, threshold: float = QUOTA_EXHAUSTED_PERCENT) -> bool:
    """True unless the snapshot proves the provider is at/above *threshold* used."""
    used = info.get("used_percent") if isinstance(info, Mapping) else None
    if used is None:
        return True
    return float(used) < float(threshold)


# ── advanced-delegation route discovery (read-only, secret-free) ──────────────
def _cfg_get(ctx: Any, key: str, default: Any = None) -> Any:
    fn = getattr(ctx, "get_config", None) if ctx is not None else None
    if not callable(fn):
        return default
    with contextlib.suppress(Exception):
        val = fn(key, default)
        if val is not None:
            return val
    return default


def _normalize_route(name: str, spec: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    label = str(name or "").strip()
    if isinstance(spec, str) and spec.strip():
        raw = spec.strip()
        if "/" in raw and "://" not in raw:
            prov, model = raw.split("/", 1)
        else:
            prov, model = "", raw
        out.append({"route": label, "name": label, "provider": prov.strip(), "model": model.strip(),
                    "reasoning_effort": "", "service_tier": "", "fallback_providers": [], "source": "route"})
        return out
    if not isinstance(spec, Mapping):
        return out
    provider = str(spec.get("provider") or spec.get("provider_id") or spec.get("backend") or "").strip()
    model = str(spec.get("model") or spec.get("model_id") or "").strip()
    effort = str(spec.get("reasoning_effort") or spec.get("effort") or "").strip().lower()
    tier = str(spec.get("service_tier") or "").strip()
    if provider or model:
        route = {
            "route": label,
            "name": label,
            "provider": provider,
            "model": model,
            "reasoning_effort": effort,
            "service_tier": tier,
            "fallback_providers": [],
            "source": "route",
        }
        fallbacks = spec.get("fallback_providers")
        if isinstance(fallbacks, (list, tuple)):
            fbs: list[str] = []
            for idx, fb in enumerate(fallbacks):
                if isinstance(fb, str) and fb.strip():
                    fbs.append(fb.strip())
                    out.append({"route": f"{label}:fallback{idx + 1}", "name": f"{label}:fallback{idx + 1}",
                                "provider": fb.strip(), "model": model, "reasoning_effort": effort,
                                "service_tier": tier, "fallback_providers": [], "source": "fallback"})
                elif isinstance(fb, Mapping):
                    fprov = str(fb.get("provider") or fb.get("provider_id") or "").strip()
                    fmod = str(fb.get("model") or model).strip()
                    if fprov:
                        fbs.append(fprov)
                        out.append({"route": f"{label}:fallback{idx + 1}", "name": f"{label}:fallback{idx + 1}",
                                    "provider": fprov, "model": fmod, "reasoning_effort": effort,
                                    "service_tier": tier, "fallback_providers": [], "source": "fallback"})
            route["fallback_providers"] = fbs
        out.insert(0, route)
    return out


def _routes_from_any(raw: Any) -> list[dict[str, Any]]:
    """Normalize route declarations from config dicts/lists into flat route records."""
    out: list[dict[str, Any]] = []
    if isinstance(raw, Mapping):
        # Wrap shapes: {"backends": ...}, {"model_map": {"options": ...}}, {"options": ...}
        for key in ("options", "model_map", "routes", "models"):
            inner = raw.get(key)
            if isinstance(inner, Mapping):
                if key == "model_map" and isinstance(inner.get("options"), Mapping):
                    return _routes_from_any(inner.get("options"))
                return _routes_from_any(inner)
            if isinstance(inner, list):
                return _routes_from_any(inner)
        if isinstance(raw.get("backends"), Mapping):
            for bname, bval in raw["backends"].items():
                if isinstance(bval, Mapping) and isinstance(bval.get("model_map"), Mapping):
                    out.extend(_routes_from_any(bval["model_map"]))
                else:
                    out.extend(_routes_from_any({bname: bval}))
            if out:
                return out
        for name, spec in raw.items():
            out.extend(_normalize_route(str(name), spec))
        return out
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, Mapping):
                label = str(item.get("route") or item.get("name") or item.get("id") or item.get("backend") or "").strip()
                out.extend(_normalize_route(label, item))
            else:
                out.extend(_normalize_route("", item))
    return out


def _dedupe_routes(routes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str]] = set()
    out: list[dict[str, Any]] = []
    for r in routes:
        if not isinstance(r, Mapping):
            continue
        key = (str(r.get("route") or ""), str(r.get("provider") or "").lower(), str(r.get("model") or ""))
        if not key[1] and not key[2]:
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(r))
    return out


def _host_delegation_routes(ctx: Any) -> list[dict[str, Any]]:
    # Host config (dotted ctx.get_config first, then public config loader).
    for key in ("delegation.backends.model_map.options", "delegation"):
        raw = _cfg_get(ctx, key, None)
        if raw is not None:
            got = _routes_from_any(raw)
            if got:
                return got
    for mod_name in ("hermes_cli.config",):
        cfg_mod = sys.modules.get(mod_name)
        if cfg_mod is None:
            with contextlib.suppress(Exception):
                cfg_mod = importlib.import_module(mod_name)
        if cfg_mod is None:
            continue
        for fn_name in ("load_config_readonly", "load_config"):
            fn = getattr(cfg_mod, fn_name, None)
            if not callable(fn):
                continue
            with contextlib.suppress(Exception):
                cfg = fn() or {}
                deg = cfg.get("delegation") if isinstance(cfg, Mapping) else None
                if isinstance(deg, Mapping):
                    got = _routes_from_any(deg.get("backends") or deg)
                    if got:
                        return got
    return []


def eligible_routes(ctx: Any = None, *, routes: Any = None) -> list[dict[str, Any]]:
    """Secret-free route candidates from advanced-delegation config or explicit *routes*."""
    if routes is not None:
        return _dedupe_routes(_routes_from_any(routes))
    found: list[dict[str, Any]] = []
    backends = getattr(ctx, "delegation_backends", None) if ctx is not None else None
    if backends is not None:
        for attr in ("list_backends", "list_routes", "routes"):
            fn = getattr(backends, attr, None)
            if callable(fn):
                with contextlib.suppress(Exception):
                    got = _routes_from_any(fn() or [])
                    if got:
                        found.extend(got)
                        break
    if not found:
        found.extend(_host_delegation_routes(ctx))
    if not found:
        tiers = _cfg_get(ctx, "swarm_model_tiers", None)
        if isinstance(tiers, Mapping):
            for name, spec in tiers.items():
                for r in _normalize_route(f"tier:{name}", spec):
                    r["source"] = "tier"
                    found.append(r)
        for tier in ("fast", "deep", "local"):
            direct = _cfg_get(ctx, f"model_tier_{tier}", None)
            if direct is not None:
                for r in _normalize_route(f"tier:{tier}", direct):
                    r["source"] = "tier"
                    found.append(r)
    return _dedupe_routes(found)


def route_candidates(
    ctx: Any = None, *, provider: str = "", model: str = "", routes: Any = None
) -> list[dict[str, Any]]:
    """Eligible routes excluding the exhausted current provider."""
    cur_prov = str(provider or "").strip().lower()
    cur_model = str(model or "").strip()
    out: list[dict[str, Any]] = []
    for r in eligible_routes(ctx, routes=routes):
        rprov = str(r.get("provider") or "").strip().lower()
        if cur_prov and rprov and rprov == cur_prov:
            continue
        if not cur_prov and cur_model and str(r.get("model") or "") == cur_model:
            continue
        out.append(r)
    return out


def choose_healthier_route(
    provider: str,
    account_label: str = "",
    *,
    ctx: Any = None,
    current_model: str = "",
    routes: Any = None,
    now: float | None = None,
    threshold: float = QUOTA_EXHAUSTED_PERCENT,
    cache_path: str | Path | None = None,
    allow_host: bool = False,
) -> dict[str, Any]:
    """Pick the healthiest candidate route (lowest known ``used_percent`` below threshold)."""
    now_ts = float(now) if now is not None else time.time()
    cands = route_candidates(ctx, provider=provider, model=current_model, routes=routes)
    considered: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    best_key: tuple[int, float] | None = None
    for cand in cands:
        cprov = str(cand.get("provider") or "").strip()
        if not cprov:
            continue
        chd = read_provider_headroom(
            cprov,
            str(cand.get("account_label") or ""),
            ctx=ctx,
            now=now_ts,
            allow_host=allow_host,
            cache_path=cache_path,
        )
        used = chd.get("used_percent")
        known = bool(chd.get("available") and used is not None)
        exhausted = bool(known and float(used) >= float(threshold))
        item = {
            "route": cand,
            "route_name": str(cand.get("route") or cand.get("name") or ""),
            "provider": cprov,
            "model": str(cand.get("model") or ""),
            "used_percent": used,
            "available": bool(chd.get("available")),
            "exhausted": exhausted,
            "reset_at": _coerce_ts(chd.get("reset_at")),
            "headroom": chd,
        }
        considered.append(item)
        if exhausted:
            continue
        key = (0 if known else 1, float(used) if known else 50.0)
        if best_key is None or key < best_key:
            best_key = key
            best = item
    if best is not None:
        raw_route = best.get("route")
        best_route: dict[str, Any] | None = dict(raw_route) if isinstance(raw_route, Mapping) else None
        best_provider = str(best.get("provider") or "")
        best_model = str(best.get("model") or "")
        best_headroom = best.get("headroom")
    else:
        best_route = None
        best_provider = ""
        best_model = ""
        best_headroom = None
    return {
        "ok": True,
        "found": best is not None,
        "route": best_route,
        "provider": best_provider,
        "model": best_model,
        "headroom": best_headroom,
        "considered": considered,
    }


def _candidate_reset_at(considered: Any, now_ts: float) -> float | None:
    resets: list[float] = []
    if isinstance(considered, (list, tuple)):
        for item in considered:
            if isinstance(item, Mapping):
                ts = _coerce_ts(item.get("reset_at"))
                if ts:
                    resets.append(ts)
    future = [ts for ts in resets if ts > now_ts]
    if future:
        return min(future)
    return max(resets) if resets else None


def route_fallback_decision(
    provider: str,
    account_label: str = "",
    *,
    ctx: Any = None,
    current_model: str = "",
    routes: Any = None,
    now: float | None = None,
    threshold: float = QUOTA_EXHAUSTED_PERCENT,
    cache_path: str | Path | None = None,
    snapshot_fn: Any = None,
    allow_host: bool = False,
    high_fanout: bool = False,
) -> dict[str, Any]:
    """Decide what to do for *provider*: keep, downshift to a healthier route, or park.

    ``action`` is one of ``keep``, ``downshift``, ``park`` (all eligible routes exhausted
    with a known ``reset_at`` → ``paused_quota_timer`` wake at ``reset_at + 60s``) or
    ``exhausted`` (exhausted but no reset time known).
    """
    prov = str(provider or "").strip()
    now_ts = float(now) if now is not None else time.time()
    headroom = read_provider_headroom(
        prov,
        account_label,
        ctx=ctx,
        now=now_ts,
        allow_host=allow_host,
        cache_path=cache_path,
        snapshot_fn=snapshot_fn,
    )
    used = headroom.get("used_percent")
    base = {
        "ok": True,
        "provider": prov,
        "account_label": str(account_label or ""),
        "current_model": str(current_model or ""),
        "used_percent": used,
        "threshold": float(threshold),
        "high_fanout": bool(high_fanout),
        "headroom": headroom,
    }
    if used is None or float(used) < float(threshold):
        return {**base, "action": "keep", "reason": "headroom_ok"}
    pick = choose_healthier_route(
        prov,
        account_label,
        ctx=ctx,
        current_model=current_model,
        routes=routes,
        now=now_ts,
        threshold=threshold,
        cache_path=cache_path,
        allow_host=allow_host,
    )
    if pick.get("found"):
        rt = dict(pick.get("route") or {})
        return {
            **base,
            "action": "downshift",
            "reason": "quota_90",
            "route": str(rt.get("route") or rt.get("name") or ""),
            "new_provider": str(rt.get("provider") or ""),
            "new_model": str(rt.get("model") or ""),
            "reasoning_effort": str(rt.get("reasoning_effort") or ""),
            "service_tier": str(rt.get("service_tier") or ""),
            "route_spec": rt,
            "new_headroom": pick.get("headroom"),
            "considered": pick.get("considered") or [],
        }
    considered = pick.get("considered") or []
    reset_at = _coerce_ts(headroom.get("reset_at")) or _candidate_reset_at(considered, now_ts)
    if reset_at is not None:
        wake_at = wake_at_for_reset(reset_at)
        return {
            **base,
            "action": "park",
            "reason": "all_routes_exhausted",
            "park": PAUSED_QUOTA_TIMER,
            "reset_at": reset_at,
            "wake_at": wake_at,
            "considered": considered,
        }
    return {
        **base,
        "action": "exhausted",
        "reason": "all_routes_exhausted_no_reset",
        "park": "",
        "reset_at": None,
        "wake_at": None,
        "considered": considered,
    }


# ── credential pool rotation ─────────────────────────────────────────────────
def rotate_credential_pool(
    provider: str,
    *,
    model: str = "",
    status_code: int = 429,
    failure_reason: str = "quota_exhausted",
    pool_loader: Any = None,
) -> dict[str, Any]:
    """Ask ``agent.credential_pool`` to rotate to a healthier credential for *provider*."""
    prov = str(provider or "").strip()
    if not prov:
        return {"ok": False, "rotated": False, "reason": "provider_required"}
    try:
        loader = pool_loader or _lazy_host_attr("agent.credential_pool", "load_pool")
        if not callable(loader):
            return {"ok": False, "rotated": False, "provider": prov, "reason": "credential_pool_unavailable"}
        pool = loader(prov)
        if pool is None or not callable(getattr(pool, "mark_exhausted_and_rotate", None)):
            return {"ok": False, "rotated": False, "provider": prov, "reason": "credential_pool_unavailable"}
        has_creds = getattr(pool, "has_credentials", None)
        if callable(has_creds) and not has_creds():
            return {"ok": False, "rotated": False, "provider": prov, "reason": "no_credentials"}
        current_fn = getattr(pool, "current", None)
        before = ""
        if callable(current_fn):
            with contextlib.suppress(Exception):
                cur = current_fn()
                before = str(getattr(cur, "id", "") or getattr(cur, "credential_id", "") or "")
        rotated = pool.mark_exhausted_and_rotate(
            status_code=int(status_code or 429),
            failure_reason=str(failure_reason or "quota_exhausted"),
            model=str(model or "") or None,
        )
        after = rotated
        if after is None and callable(current_fn):
            with contextlib.suppress(Exception):
                after = current_fn()
        after_id = str(getattr(after, "id", "") or getattr(after, "credential_id", "") or "")
        if after is not None and after_id != before:
            return {"ok": True, "rotated": True, "provider": prov, "credential_id": after_id}
        return {"ok": True, "rotated": False, "provider": prov, "reason": "no_alternate_credential"}
    except Exception as exc:
        return {"ok": False, "rotated": False, "provider": prov, "reason": f"rotation_failed:{type(exc).__name__}"}


# ── runtime route-downshift registry (RAM, TTL) ──────────────────────────────
def record_route_downshift(
    provider: str, route: Mapping[str, Any], *, scope_id: str = "", ts: float | None = None,
    ttl_s: float = QUOTA_ROUTE_OVERRIDE_TTL_S,
) -> dict[str, Any]:
    """Remember a chosen fallback route so the next child build steps down without re-probing."""
    prov = str(provider or "").strip().lower()
    if not prov or not isinstance(route, Mapping):
        return {}
    now_ts = float(ts) if ts is not None else time.time()
    rec = {
        "provider": prov,
        "route": str(route.get("route") or route.get("name") or ""),
        "new_provider": str(route.get("provider") or ""),
        "new_model": str(route.get("model") or ""),
        "reasoning_effort": str(route.get("reasoning_effort") or ""),
        "service_tier": str(route.get("service_tier") or ""),
        "scope_id": str(scope_id or ""),
        "ts": now_ts,
        "expires_ts": now_ts + float(ttl_s),
    }
    with _OVERRIDE_LOCK:
        if len(_ROUTE_OVERRIDES) > 128:
            _ROUTE_OVERRIDES.clear()
        _ROUTE_OVERRIDES[(prov, str(scope_id or ""))] = rec
    return dict(rec)


def route_override_for(provider: str, *, scope_id: str = "", now: float | None = None) -> dict[str, Any] | None:
    """Active downshift route for *provider* (scope-specific first, then provider-wide)."""
    prov = str(provider or "").strip().lower()
    if not prov:
        return None
    now_ts = float(now) if now is not None else time.time()
    keys = [(prov, str(scope_id or "")), (prov, "")]
    with _OVERRIDE_LOCK:
        for key in keys:
            rec = _ROUTE_OVERRIDES.get(key)
            if rec is None:
                continue
            if now_ts >= float(rec.get("expires_ts") or 0.0):
                _ROUTE_OVERRIDES.pop(key, None)
                continue
            return dict(rec)
    return None


def clear_route_downshift(provider: str = "", *, scope_id: str | None = None) -> int:
    """Drop recorded downshift overrides (all, per provider, or per provider+scope)."""
    prov = str(provider or "").strip().lower()
    with _OVERRIDE_LOCK:
        if not prov:
            n = len(_ROUTE_OVERRIDES)
            _ROUTE_OVERRIDES.clear()
            return n
        keys = [
            k for k in _ROUTE_OVERRIDES
            if k[0] == prov and (scope_id is None or k[1] == str(scope_id or ""))
        ]
        for k in keys:
            _ROUTE_OVERRIDES.pop(k, None)
        return len(keys)


# ── paused_quota_timer record + persisted watchdog wake ──────────────────────
def wake_at_for_reset(reset_at: Any, *, slack_s: float = QUOTA_WAKE_SLACK_S) -> float | None:
    """The persisted wake instant: ``reset_at + 60s`` (or ``None`` without a reset time)."""
    ts = _coerce_ts(reset_at)
    if ts is None:
        return None
    return float(ts) + max(0.0, float(slack_s))


def build_quota_pause_record(
    *,
    provider: str = "",
    account_label: str = "",
    used_percent: Any = None,
    reset_at: Any = None,
    wake_at: Any = None,
    reason: str = "quota_exhausted",
    lanes: Any = (),
    scope_id: str = "",
    root_swarm_id: str = "",
    owner_session: str = "",
    unattended: bool = False,
    route: str = "",
    now: float | None = None,
) -> dict[str, Any]:
    """Build the immutable ``paused_quota_timer`` record stored on the scope."""
    reset_ts = _coerce_ts(reset_at)
    wake_ts = _coerce_ts(wake_at) if wake_at is not None else wake_at_for_reset(reset_ts)
    now_ts = float(now) if now is not None else time.time()
    return {
        "park": PAUSED_QUOTA_TIMER,
        "kind": PAUSED_QUOTA_TIMER,
        "provider": str(provider or ""),
        "account_label": str(account_label or ""),
        "used_percent": _coerce_percent(used_percent),
        "reset_at": reset_ts,
        "wake_at": wake_ts,
        "reason": str(reason or "")[:240],
        "lanes": [str(x) for x in (lanes or ()) if str(x or "").strip()],
        "scope_id": str(scope_id or ""),
        "root_swarm_id": str(root_swarm_id or ""),
        "owner_session": str(owner_session or ""),
        "unattended": bool(unattended),
        "route": str(route or ""),
        "ts": now_ts,
        "resume": "auto_quota_wake",
    }


def quota_pause_state(conn: Any, scope_id: str, *, bus_mod: Any = None) -> dict[str, Any]:
    """The scope's ``paused_quota_timer`` record, or ``{}`` when not parked."""
    if conn is None or not str(scope_id or "").strip():
        return {}
    bus = _resolve_bus(bus_mod)
    getter = getattr(bus, "scope_watchdog_state_get", None) if bus is not None else None
    if not callable(getter):
        return {}
    try:
        state = getter(conn, str(scope_id).strip()) or {}
    except Exception:
        return {}
    rec = state.get(QUOTA_PAUSE_KEY) if isinstance(state, Mapping) else None
    return dict(rec) if isinstance(rec, Mapping) else {}


def scope_lanes(conn: Any, scope_id: str, *, provider: str = "") -> list[str]:
    lanes: list[str] = []
    try:
        rows = conn.execute(
            "SELECT child_session, provider FROM roster WHERE scope_id=? AND state!='retired' ORDER BY started_ts ASC",
            (str(scope_id),),
        ).fetchall()
    except Exception:
        return lanes
    want_prov = str(provider or "").strip().lower()
    for r in rows:
        d = dict(r) if hasattr(r, "keys") else {"child_session": r[0], "provider": r[1] if len(r) > 1 else ""}
        cs = str(d.get("child_session") or "").strip()
        if not cs:
            continue
        row_prov = str(d.get("provider") or "").strip().lower()
        if want_prov and row_prov and row_prov != want_prov:
            continue
        lanes.append(cs)
    return lanes


def _write_watchdog_state(conn: Any, bus: Any, scope_id: str, state: dict[str, Any]) -> bool:
    setter = getattr(bus, "scope_watchdog_state_set", None) if bus is not None else None
    if callable(setter):
        try:
            setter(conn, scope_id, state)
            return True
        except Exception as exc:
            logger.warning("scope_watchdog_state_set failed (%s): %s", scope_id, exc)
    try:
        conn.execute(
            "UPDATE scopes SET watchdog_state_json=? WHERE scope_id=?",
            (json.dumps(state, ensure_ascii=False), scope_id),
        )
        conn.commit()
        return True
    except Exception as exc:
        logger.warning("watchdog_state_json fallback commit failed (%s): %s", scope_id, exc)
        return False


def _set_watchdog_muted(conn: Any, bus: Any, scope_id: str, muted: bool) -> bool:
    fn = getattr(bus, "scope_set_watchdog_muted", None) if bus is not None else None
    if callable(fn):
        try:
            fn(conn, scope_id, bool(muted))
            return True
        except Exception as exc:
            logger.warning("scope_set_watchdog_muted failed (%s): %s", scope_id, exc)
    try:
        conn.execute("UPDATE scopes SET watchdog_muted=? WHERE scope_id=?", (1 if muted else 0, scope_id))
        conn.commit()
        return True
    except Exception as exc:
        logger.warning("watchdog_muted fallback commit failed (%s): %s", scope_id, exc)
        return False


def park_quota_timer(
    conn: Any,
    scope_id: str,
    *,
    root_swarm_id: str = "",
    owner_session: str = "",
    lanes: Any = (),
    provider: str = "",
    account_label: str = "",
    used_percent: Any = None,
    reset_at: Any = None,
    wake_at: Any = None,
    reason: str = "quota_exhausted",
    unattended: bool = False,
    route: str = "",
    now: float | None = None,
    bus_mod: Any = None,
    recorded: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist ``paused_quota_timer`` + watchdog wake at ``reset_at + 60s`` and park lanes.

    Lanes are parked ``waiting`` with ``pending_wake=1`` (no attempt is burned), the scope
    watchdog is muted so stall rules do not fire, and the persisted record carries the
    exact ``wake_at`` the watchdog sweep fires later.
    """
    sid = str(scope_id or "").strip()
    if conn is None or not sid:
        return {"ok": False, "error": "scope_id and conn required"}
    bus = _resolve_bus(bus_mod)
    if bus is None:
        return {"ok": False, "error": "bus unavailable"}
    rec_in = dict(recorded or {})
    eff_provider = str(provider or rec_in.get("provider") or "")
    eff_reset = reset_at if reset_at is not None else rec_in.get("reset_at")
    eff_wake = wake_at if wake_at is not None else rec_in.get("wake_at")
    lane_list = [str(x) for x in (lanes or ()) if str(x or "").strip()]
    if not lane_list:
        lane_list = scope_lanes(conn, sid, provider=eff_provider)
    record = build_quota_pause_record(
        provider=eff_provider,
        account_label=str(account_label or rec_in.get("account_label") or ""),
        used_percent=used_percent if used_percent is not None else rec_in.get("used_percent"),
        reset_at=eff_reset,
        wake_at=eff_wake,
        reason=str(reason or rec_in.get("reason") or "quota_exhausted"),
        lanes=lane_list,
        scope_id=sid,
        root_swarm_id=str(root_swarm_id or rec_in.get("root_swarm_id") or ""),
        owner_session=str(owner_session or rec_in.get("owner_session") or ""),
        unattended=bool(unattended or rec_in.get("unattended")),
        route=str(route or rec_in.get("route") or ""),
        now=now,
    )
    if record.get("wake_at") is None:
        return {"ok": False, "error": "reset_at required for paused_quota_timer", "record": record}
    getter = getattr(bus, "scope_watchdog_state_get", None)
    state: dict[str, Any] = {}
    if callable(getter):
        with contextlib.suppress(Exception):
            state = dict(getter(conn, sid) or {})
    if not state.get("owner_session") and record.get("owner_session"):
        state.setdefault("owner_session", record["owner_session"])
    state[QUOTA_PAUSE_KEY] = record
    if not _write_watchdog_state(conn, bus, sid, state):
        return {"ok": False, "error": "watchdog state write failed", "record": record}
    park_fn = getattr(bus, "roster_park", None)
    parked: list[str] = []
    for lane in lane_list:
        if callable(park_fn):
            with contextlib.suppress(Exception):
                park_fn(
                    conn,
                    sid,
                    lane,
                    release_claims=True,
                    next_state="waiting",
                    summary=f"{PAUSED_QUOTA_TIMER}: {record['reason']}"[:300],
                )
        with contextlib.suppress(Exception):
            conn.execute(
                "UPDATE roster SET pending_wake=1, stopped_ts=NULL "
                "WHERE scope_id=? AND child_session=? AND state!='retired'",
                (sid, lane),
            )
        parked.append(lane)
    if parked:
        with contextlib.suppress(Exception):
            conn.commit()
    _set_watchdog_muted(conn, bus, sid, True)
    return {
        "ok": True,
        "park": PAUSED_QUOTA_TIMER,
        "scope_id": sid,
        "record": record,
        "reset_at": record["reset_at"],
        "wake_at": record["wake_at"],
        "wake_in_s": max(0.0, float(record["wake_at"]) - (float(now) if now is not None else time.time())),
        "lanes": parked,
    }


def clear_quota_pause(
    conn: Any, scope_id: str, *, bus_mod: Any = None, unmute: bool = True
) -> dict[str, Any]:
    """Remove a ``paused_quota_timer`` record (and unmute the scope)."""
    sid = str(scope_id or "").strip()
    if conn is None or not sid:
        return {"ok": False, "error": "scope_id and conn required"}
    bus = _resolve_bus(bus_mod)
    prev = quota_pause_state(conn, sid, bus_mod=bus)
    if not prev:
        return {"ok": True, "cleared": False, "record": {}}
    getter = getattr(bus, "scope_watchdog_state_get", None) if bus is not None else None
    state: dict[str, Any] = {}
    if callable(getter):
        with contextlib.suppress(Exception):
            state = dict(getter(conn, sid) or {})
    state.pop(QUOTA_PAUSE_KEY, None)
    _write_watchdog_state(conn, bus, sid, state)
    if unmute:
        _set_watchdog_muted(conn, bus, sid, False)
    return {"ok": True, "cleared": True, "record": prev}


def wake_due_quota_pauses(
    conn: Any,
    *,
    ctx: Any = None,
    now: float | None = None,
    wake_fn: Any = None,
    bus_mod: Any = None,
    loop_driver: Any = None,
) -> list[dict[str, Any]]:
    """Fire every persisted ``paused_quota_timer`` whose ``wake_at`` has arrived.

    Called by the watchdog sweep on each tick. If the cache still proves the provider is
    exhausted with a later ``reset_at``, the alarm is rescheduled instead of waking a
    lane that would immediately 429 again. Never raises.
    """
    if conn is None:
        return []
    bus = _resolve_bus(bus_mod)
    now_ts = float(now) if now is not None else time.time()
    actions: list[dict[str, Any]] = []
    try:
        rows = conn.execute(
            "SELECT scope_id, root_swarm_id, owner_session, watchdog_state_json FROM scopes "
            "WHERE state='open' AND closed_ts IS NULL"
        ).fetchall()
    except Exception:
        return actions
    for row in rows:
        try:
            d = dict(row) if hasattr(row, "keys") else {
                "scope_id": row[0], "root_swarm_id": row[1], "owner_session": row[2], "watchdog_state_json": row[3]
            }
            scope_id = str(d.get("scope_id") or "").strip()
            if not scope_id:
                continue
            state = _parse_json_obj(d.get("watchdog_state_json"))
            rec = state.get(QUOTA_PAUSE_KEY)
            if not isinstance(rec, dict):
                continue
            wake_at = _coerce_ts(rec.get("wake_at"))
            if wake_at is None:
                wake_at = wake_at_for_reset(rec.get("reset_at"))
            if wake_at is None or now_ts < wake_at:
                continue
            provider = str(rec.get("provider") or "")
            if provider:
                hd = read_provider_headroom(
                    provider, str(rec.get("account_label") or ""), ctx=ctx, now=now_ts, allow_host=False
                )
                used = hd.get("used_percent")
                hd_reset = _coerce_ts(hd.get("reset_at"))
                if (
                    hd.get("available")
                    and used is not None
                    and float(used) >= QUOTA_EXHAUSTED_PERCENT
                    and hd_reset is not None
                    and hd_reset > now_ts
                ):
                    new_wake = wake_at_for_reset(hd_reset)
                    rec["wake_at"] = new_wake
                    rec["reset_at"] = hd_reset
                    rec["used_percent"] = used
                    state[QUOTA_PAUSE_KEY] = rec
                    _write_watchdog_state(conn, bus, scope_id, state)
                    actions.append(
                        {
                            "rule": QUOTA_WAKE_RULE,
                            "status": "rescheduled",
                            "scope_id": scope_id,
                            "provider": provider,
                            "wake_at": new_wake,
                            "reset_at": hd_reset,
                            "ts": now_ts,
                        }
                    )
                    continue
            state.pop(QUOTA_PAUSE_KEY, None)
            _write_watchdog_state(conn, bus, scope_id, state)
            _set_watchdog_muted(conn, bus, scope_id, False)
            lanes = [str(x) for x in (rec.get("lanes") or []) if str(x or "").strip()]
            if not lanes:
                lanes = scope_lanes(conn, scope_id, provider=provider)
            root_id = str(rec.get("root_swarm_id") or d.get("root_swarm_id") or scope_id)
            owner = str(rec.get("owner_session") or d.get("owner_session") or "")
            msg = (
                f"Quota window reset for {provider or 'the provider'}; resume your task from "
                "where you stopped (the paused_quota_timer alarm fired)."
            )
            woken: list[str] = []
            if callable(wake_fn):
                for lane in lanes:
                    try:
                        res = wake_fn(root_id, scope_id, lane, msg, ctx=ctx, conn=conn, reason="quota_resume")
                        if isinstance(res, Mapping) and res.get("ok") is False:
                            continue
                        woken.append(lane)
                    except Exception:
                        continue
            else:
                ld = _resolve_loop_driver(loop_driver)
                wake_team = getattr(ld, "wake_teammate", None) if ld is not None else None
                if callable(wake_team):
                    for lane in lanes:
                        try:
                            res = wake_team(
                                root_id,
                                scope_id,
                                lane,
                                msg,
                                ctx=ctx,
                                conn=conn,
                                by_session="system",
                                reason="quota_resume",
                                bypass_breaker=True,
                            )
                            if isinstance(res, Mapping) and res.get("ok") is False:
                                continue
                            woken.append(lane)
                        except Exception:
                            continue
                if not woken:
                    notify = getattr(ld, "notify_owner_or_wake", None) if ld is not None else None
                    if callable(notify) and owner:
                        with contextlib.suppress(Exception):
                            res = notify(conn, root_id, scope_id, owner, msg, ctx=ctx, audience="coordinator")
                            if not (isinstance(res, Mapping) and res.get("ok") is False):
                                woken.append(owner)
            actions.append(
                {
                    "rule": QUOTA_WAKE_RULE,
                    "status": "woken",
                    "scope_id": scope_id,
                    "root_swarm_id": root_id,
                    "provider": provider,
                    "lane_count": len(lanes),
                    "woken": woken,
                    "wake_at": wake_at,
                    "ts": now_ts,
                }
            )
        except Exception:
            continue
    return actions


def next_quota_wake_at(conn: Any) -> float | None:
    """Earliest persisted ``wake_at`` among open scopes (``None`` when no alarm is armed)."""
    if conn is None:
        return None
    try:
        rows = conn.execute(
            "SELECT watchdog_state_json FROM scopes WHERE state='open' AND closed_ts IS NULL"
        ).fetchall()
    except Exception:
        return None
    out: list[float] = []
    for r in rows:
        raw = r[0] if not hasattr(r, "keys") else r["watchdog_state_json"]
        state = _parse_json_obj(raw)
        rec = state.get(QUOTA_PAUSE_KEY)
        if not isinstance(rec, dict):
            continue
        ts = _coerce_ts(rec.get("wake_at")) or wake_at_for_reset(rec.get("reset_at"))
        if ts is not None:
            out.append(ts)
    return min(out) if out else None

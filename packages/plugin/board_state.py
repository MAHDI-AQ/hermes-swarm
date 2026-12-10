"""The board's payload, in one place, with no transport attached.

This module is the whole read side of the desktop half: given an open v7.0 bus
connection and a room, it answers the document the panel renders. It owns no
socket, mints no token, starts no thread and writes nothing — every query is
strictly read-only against the 7-table ``SCHEMA_V7`` store, so a board left open
on a screen can never advance a cursor or mutate state.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
import hashlib
import importlib
import importlib.util
import inspect
import json
import os
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# The store is loaded by path by the dashboard API and as a package module by
# the plugin; resolve siblings by canonical file path first so both entrypoints
# share the exact same bus, policies, and event_hub instances.
BUS_MODULE_KEY = "hermes_swarm_bus_for_api"
POLICIES_MODULE_KEY = "hermes_swarm_policies_for_api"
EVENT_HUB_MODULE_KEY = "hermes_swarm_event_hub_for_api"

API_VERSION = 3
FEED_LIMIT = 600
BOARD_PAGE_LIMIT = 100
STALL_AFTER_SECONDS = 120
STALL_LONG_TOOL_SECONDS = 300
_LONG_RUNNING_TOOLS = frozenset({"terminal", "browser_exec", "execute_code"})

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)

_MODULE_DIR = Path(__file__).resolve().parent
_SIBLING_TARGETS = {
    "bus.py": (_MODULE_DIR / "bus.py").resolve(),
    "policies.py": (_MODULE_DIR / "policies.py").resolve(),
    "event_hub.py": (_MODULE_DIR / "event_hub.py").resolve(),
}
_SIBLING_CACHE: dict[str, Any] = {}
_PLUGIN_MOD_CACHE_KEY: tuple[int, str, float] = (-1, "", 0.0)
_PLUGIN_MOD_CACHE_KEYS: list[str] = []


def _path_utils_module() -> Any:
    """Resolve sibling ``path_utils.py`` if present, else ``None``."""
    cached = _SIBLING_CACHE.get("path_utils.py")
    if cached is not None:
        return cached
    pkg = __package__ or ""
    if pkg:
        mod = sys.modules.get(f"{pkg}.path_utils")
        if mod is not None:
            _SIBLING_CACHE["path_utils.py"] = mod
            return mod
    for key in ("path_utils", "packages.plugin.path_utils", "hermes_swarm_path_utils"):
        mod = sys.modules.get(key)
        if mod is not None:
            _SIBLING_CACHE["path_utils.py"] = mod
            return mod
    fp = (_MODULE_DIR / "path_utils.py").resolve()
    if not fp.is_file():
        return None
    if pkg:
        try:
            mod = importlib.import_module(".path_utils", package=pkg)
            _SIBLING_CACHE["path_utils.py"] = mod
            return mod
        except Exception:
            pass
    try:
        spec = importlib.util.spec_from_file_location("hermes_swarm_path_utils", fp)
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            sys.modules["hermes_swarm_path_utils"] = mod
            spec.loader.exec_module(mod)
            _SIBLING_CACHE["path_utils.py"] = mod
            return mod
    except Exception:
        return None
    return None


def _load_sibling_module(filename: str, fallback_key: str) -> Any:
    """Return the single process-wide instance of a sibling module next to this file (O(1) hot path)."""
    pu = _path_utils_module()
    pu_fn = getattr(pu, "load_sibling_module", None) if pu is not None else None
    if callable(pu_fn):
        try:
            return pu_fn(filename, fallback_key, package=__package__, module_dir=_MODULE_DIR)
        except TypeError:
            try:
                return pu_fn(filename, fallback_key)
            except Exception:
                pass
        except Exception:
            pass

    cached = sys.modules.get(fallback_key)
    if cached is not None:
        return cached
    local_cached = _SIBLING_CACHE.get(filename)
    if local_cached is not None:
        sys.modules[fallback_key] = local_cached
        return local_cached

    target = _SIBLING_TARGETS.get(filename) or (_MODULE_DIR / filename).resolve()
    stem = Path(filename).stem
    for mod in list(sys.modules.values()):
        if mod is None or getattr(mod, "__name__", None) == fallback_key:
            continue
        mfile = getattr(mod, "__file__", None)
        if not mfile or os.path.basename(str(mfile)) != filename:
            continue
        try:
            if Path(mfile).resolve() == target:
                _SIBLING_CACHE[filename] = mod
                sys.modules[fallback_key] = mod
                return mod
        except Exception:
            continue
    if __package__:
        try:
            mod = importlib.import_module(f".{stem}", package=__package__)
            _SIBLING_CACHE[filename] = mod
            sys.modules[fallback_key] = mod
            return mod
        except Exception:
            pass
    spec = importlib.util.spec_from_file_location(fallback_key, target)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {target}")
    module = importlib.util.module_from_spec(spec)
    _SIBLING_CACHE[filename] = module
    sys.modules[fallback_key] = module
    spec.loader.exec_module(module)
    return module


def load_bus():
    """``bus.py`` beside this file, loaded once per process."""
    return _load_sibling_module("bus.py", BUS_MODULE_KEY)


def _policies_module():
    try:
        return _load_sibling_module("policies.py", POLICIES_MODULE_KEY)
    except Exception:
        return None


def _event_hub_module():
    try:
        return _load_sibling_module("event_hub.py", EVENT_HUB_MODULE_KEY)
    except Exception:
        return None


try:  # loaded as part of the plugin package
    from . import bus as _bus
except ImportError:  # loaded by path, by the dashboard API
    _bus = None  # lazy-loaded via load_bus() only when a caller needs bus helpers


def _short(session: str, n: int = 8) -> str:
    return session[-n:] if len(session) > n else session


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _json_load(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _hermes_home() -> Path:
    pu = _path_utils_module()
    pu_fn = getattr(pu, "hermes_home", None) if pu is not None else None
    if callable(pu_fn):
        try:
            return Path(pu_fn())
        except Exception:
            pass
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        return Path(env)
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            candidate = Path(local_app) / "hermes"
            if candidate.exists():
                return candidate
    return Path.home() / ".hermes"


def _state_db_path() -> Path:
    return _hermes_home() / "state.db"


_VERSION_LINE_RE = re.compile(r"^version:\s*[\"']?([^\"'\r\n#]+)", re.MULTILINE)


def _resolve_plugin_version() -> str:
    """Resolve canonical plugin version from loaded plugin, ``plugin.yaml``, or fallback."""
    for mod in _plugin_modules():
        ver = getattr(mod, "VERSION", None)
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    yaml_path = _MODULE_DIR / "plugin.yaml"
    if yaml_path.is_file():
        try:
            m = _VERSION_LINE_RE.search(yaml_path.read_text(encoding="utf-8", errors="replace"))
            if m and m.group(1).strip():
                return m.group(1).strip()
        except Exception:
            pass
    return "22.0.0"


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return int(code.value) == STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            pass
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _runtime_liveness_snapshot() -> dict[str, Any]:
    """Return live runner/session snapshot from ``loop_driver.py`` if loaded in this process."""
    for key in ("loop_driver", "packages.plugin.loop_driver", "hermes_swarm_loop_driver", "hermes_swarm_loop_driver_for_api"):
        mod = sys.modules.get(key)
        if mod is not None:
            fn = getattr(mod, "get_runtime_liveness_snapshot", None)
            if callable(fn):
                try:
                    snap = fn()
                    if isinstance(snap, dict):
                        return snap
                except Exception:
                    pass
    return {}


def _stall_threshold_for_member(
    mem_live_act: dict[str, Any] | None,
    mem_live_stream: dict[str, Any] | None,
) -> float:
    """Sync stall threshold with ``watchdog.py`` long-tool/thinking heartbeats."""
    default_s = float(STALL_AFTER_SECONDS)
    long_s = float(STALL_LONG_TOOL_SECONDS)
    long_tools = _LONG_RUNNING_TOOLS
    for key in ("watchdog", "packages.plugin.watchdog", "hermes_swarm_watchdog"):
        wd = sys.modules.get(key)
        if wd is not None:
            try:
                default_s = float(getattr(wd, "HEARTBEAT_DEFAULT_S", default_s) or default_s)
                long_s = float(getattr(wd, "HEARTBEAT_LONG_TOOL_S", long_s) or long_s)
                lt = getattr(wd, "_LONG_RUNNING_TOOLS", None)
                if isinstance(lt, (set, frozenset, tuple, list)) and lt:
                    long_tools = frozenset(str(x).lower() for x in lt)
                break
            except Exception:
                pass
    tool_act = str((mem_live_act or {}).get("tool") or "").strip().lower()
    tool_stream = str((mem_live_stream or {}).get("active_tool_name") or "").strip().lower()
    stream_phase = str((mem_live_stream or {}).get("phase") or "").strip().lower()
    stream_unsettled = bool(mem_live_stream is not None and stream_phase not in ("", "settled", "idle"))
    if tool_act in long_tools or tool_stream in long_tools:
        return long_s
    if stream_unsettled and stream_phase in ("tool_running", "thinking"):
        return long_s
    if mem_live_act and str(mem_live_act.get("kind") or "").lower() in ("thinking", "running", "terminal", "browser_exec", "execute_code"):
        return long_s
    return default_s


def _plugin_modules() -> list[Any]:
    global _PLUGIN_MOD_CACHE_KEY, _PLUGIN_MOD_CACHE_KEYS
    now_m = time.monotonic()
    mod_cnt = len(sys.modules)
    pkg = str(__package__ or "")
    if (
        _PLUGIN_MOD_CACHE_KEY[0] == mod_cnt
        and _PLUGIN_MOD_CACHE_KEY[1] == pkg
        and (now_m - _PLUGIN_MOD_CACHE_KEY[2]) < 1.0
    ):
        cached = [m for k in _PLUGIN_MOD_CACHE_KEYS if (m := sys.modules.get(k)) is not None]
        if len(cached) == len(_PLUGIN_MOD_CACHE_KEYS):
            return cached

    out: list[Any] = []
    keys_found: list[str] = []
    seen: set[int] = set()
    items: list[tuple[str, Any]] = []
    if pkg:
        items.append((pkg, sys.modules.get(pkg)))
    items.extend(list(sys.modules.items()))
    for k, mod in items:
        if mod is None or id(mod) in seen:
            continue
        if (
            getattr(mod, "PLUGIN_NAME", None) in ("hermes-swarm", "swarm-bus")
            or getattr(mod, "VERSION", None) is not None
        ) and (
            callable(getattr(mod, "get_live_telemetry", None))
            or callable(getattr(mod, "get_live_activity_snapshot", None))
            or callable(getattr(mod, "get_live_rev", None))
        ):
            seen.add(id(mod))
            out.append(mod)
            keys_found.append(str(k))
    _PLUGIN_MOD_CACHE_KEY = (mod_cnt, pkg, now_m)
    _PLUGIN_MOD_CACHE_KEYS = keys_found
    return out


_DEFAULT_UI_PREFS: dict[str, Any] = {
    "mascot_motion": "smooth",
    "default_members_density": "auto",
    "collapse_completed_threshold": 12,
    "default_topology": "auto",
    "qa_gate_mode": "strict",
    "notify_on_complete": True,
}
_UI_PREFS_CACHE_LOCK = threading.RLock()
_UI_PREFS_CACHE_KEY: tuple[str, float] = ("", -1.0)
_UI_PREFS_CACHE_VAL: dict[str, Any] = {}


def _sanitize_ui_prefs(raw: Any) -> dict[str, Any]:
    out = dict(_DEFAULT_UI_PREFS)
    if not isinstance(raw, dict):
        return out
    motion = str(raw.get("mascot_motion") or "").strip().lower()
    if motion in ("smooth", "minimal", "off"):
        out["mascot_motion"] = motion
    density = str(raw.get("default_members_density") or "").strip().lower()
    if density in ("auto", "cards", "matrix"):
        out["default_members_density"] = density
    topo = str(raw.get("default_topology") or "").strip().lower()
    if topo in ("auto", "hub_spoke", "workstream_pods", "pipeline", "adversarial", "research_council"):
        out["default_topology"] = topo
    qa_mode = str(raw.get("qa_gate_mode") or "").strip().lower()
    if qa_mode in ("strict", "adaptive", "advisory"):
        out["qa_gate_mode"] = qa_mode
    raw_thresh = raw.get("collapse_completed_threshold")
    if raw_thresh is not None and raw_thresh != "":
        try:
            t_val = int(raw_thresh)
            out["collapse_completed_threshold"] = max(0, min(128, t_val))
        except (TypeError, ValueError):
            pass
    if "notify_on_complete" in raw and raw.get("notify_on_complete") is not None:
        noc = raw.get("notify_on_complete")
        if isinstance(noc, str):
            out["notify_on_complete"] = noc.strip().lower() not in ("0", "false", "no", "off")
        else:
            out["notify_on_complete"] = bool(noc)
    return out


def _resolve_ui_prefs() -> dict[str, Any]:
    """Read ``ui_prefs`` from loaded plugin context/config or ``config.yaml`` with safe defaults."""
    merged: dict[str, Any] = {}
    _pref_keys = (
        "mascot_motion",
        "default_members_density",
        "collapse_completed_threshold",
        "default_topology",
        "qa_gate_mode",
        "notify_on_complete",
    )
    for mod in _plugin_modules():
        fn = getattr(mod, "get_ui_prefs", None)
        if callable(fn):
            try:
                res = fn()
                if isinstance(res, dict):
                    merged.update(res)
            except Exception:
                pass
        ctx = getattr(mod, "_PLUGIN_CTX", None)
        get_cfg = getattr(ctx, "get_config", None) if ctx is not None else None
        if callable(get_cfg):
            try:
                sub = get_cfg("ui_prefs", None)
                if isinstance(sub, dict):
                    merged.update(sub)
            except Exception:
                pass
            for k in _pref_keys:
                try:
                    v = get_cfg(k, None)
                    if v is not None:
                        merged[k] = v
                except Exception:
                    pass
    if not merged:
        cfg_path = _hermes_home() / "config.yaml"
        if cfg_path.exists():
            try:
                mtime = float(cfg_path.stat().st_mtime)
                sp = str(cfg_path)
                with _UI_PREFS_CACHE_LOCK:
                    if _UI_PREFS_CACHE_KEY == (sp, mtime):
                        merged.update(_UI_PREFS_CACHE_VAL)
                    else:
                        parsed_cfg: dict[str, Any] = {}
                        try:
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
                                    if isinstance(sw_sec.get("ui_prefs"), dict):
                                        parsed_cfg.update(sw_sec["ui_prefs"])
                                    for k in _pref_keys:
                                        if k in sw_sec and sw_sec[k] is not None:
                                            parsed_cfg[k] = sw_sec[k]
                        except Exception:
                            parsed_cfg = {}
                        globals()["_UI_PREFS_CACHE_KEY"] = (sp, mtime)
                        globals()["_UI_PREFS_CACHE_VAL"] = parsed_cfg
                        merged.update(parsed_cfg)
            except Exception:
                pass
    return _sanitize_ui_prefs(merged)


def get_live_rev() -> int:
    """Return the monotonic live activity/telemetry/event-hub revision if loaded."""
    best = 0
    for mod in _plugin_modules():
        fn = getattr(mod, "get_live_rev", None)
        if callable(fn):
            try:
                best = max(best, int(fn() or 0))
            except Exception:
                pass
    eh = _event_hub_module()
    hub = getattr(eh, "EVENT_HUB", None) if eh is not None else None
    if hub is not None and callable(getattr(hub, "get_rev", None)):
        try:
            best = max(best, int(hub.get_rev("") or 0))
        except Exception:
            pass
    return best


def _event_hub_rev(root_swarm_id: str = "") -> int:
    eh = _event_hub_module()
    hub = getattr(eh, "EVENT_HUB", None) if eh is not None else None
    if hub is not None and callable(getattr(hub, "get_rev", None)):
        try:
            return int(hub.get_rev(root_swarm_id) or 0)
        except Exception:
            pass
    return 0


def _live_stream_snapshots(sids: Any) -> dict[str, dict[str, Any]]:
    eh = _event_hub_module()
    if eh is None:
        return {}
    store = getattr(eh, "LIVE_MEMBER_STREAM", None)
    fn = getattr(store, "snapshots_for_sessions", None) if store is not None else None
    if not callable(fn):
        return {}
    try:
        snaps = fn(sids)
        return dict(snaps) if isinstance(snaps, dict) else {}
    except Exception:
        return {}


def _live_activity_snapshot() -> tuple[int, dict[str, dict[str, Any]]]:
    """Return ``(live_rev, {session_id: activity_dict})`` from loaded plugin hooks."""
    rev = get_live_rev()
    merged: dict[str, dict[str, Any]] = {}
    for mod in _plugin_modules():
        fn = getattr(mod, "get_live_activity_snapshot", None)
        if callable(fn):
            try:
                res = fn()
                if isinstance(res, tuple) and len(res) == 2:
                    r_rev, r_map = res
                    rev = max(rev, int(r_rev or 0))
                    if isinstance(r_map, dict):
                        for k, v in r_map.items():
                            if isinstance(v, dict):
                                merged[str(k)] = dict(v)
            except Exception:
                pass
    return rev, merged


def _live_telemetry_payloads(root_swarm_id: str = "") -> list[dict[str, Any]]:
    """Read live telemetry payloads from loaded plugin modules, forwarding ``root_swarm_id`` when supported."""
    payloads: list[dict[str, Any]] = []
    rid = str(root_swarm_id or "").strip()
    for mod in _plugin_modules():
        live_fn = getattr(mod, "get_live_telemetry", None)
        if not callable(live_fn):
            continue
        try:
            params = inspect.signature(live_fn).parameters
            accepts_rid = "root_swarm_id" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            live = live_fn(root_swarm_id=rid) if (rid and accepts_rid) else live_fn()
            if isinstance(live, dict):
                payloads.append(live)
        except Exception:
            pass
    return payloads


def _collect_session_telemetry(
    sessions: set[str],
    tip_to_canonical: dict[str, str] | None = None,
    root_swarm_id: str = "",
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, int]]]:
    """Merge ``state.db`` usage with ``LIVE_TELEMETRY`` and return ``(tele_by_session, token_parts_by_session)``."""
    tip_map = tip_to_canonical or {}
    out: dict[str, dict[str, Any]] = {}
    tok_parts: dict[str, dict[str, int]] = {}

    def _bucket(canon: str) -> dict[str, Any]:
        return out.setdefault(canon, {"calls": 0, "tool_calls": 0, "tokens": 0, "cost_usd": 0.0})

    def _tok_bucket(canon: str) -> dict[str, int]:
        return tok_parts.setdefault(canon, {"pure": 0, "cached": 0, "cache_write": 0, "output": 0})

    state_path = _state_db_path()
    s_list = sorted(s for s in sessions if s)
    if s_list and state_path.exists():
        try:
            sconn = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
            sconn.execute("PRAGMA busy_timeout=5000")
            try:
                marks = ",".join("?" * len(s_list))
                try:
                    for sid, calls, inp, cr, cw, out_t, cost_v in sconn.execute(
                        f"SELECT session_id, COALESCE(SUM(api_call_count),0), "
                        f"COALESCE(SUM(input_tokens),0), COALESCE(SUM(cache_read_tokens),0), "
                        f"COALESCE(SUM(cache_write_tokens),0), COALESCE(SUM(output_tokens),0), "
                        f"COALESCE(SUM(estimated_cost_usd),0.0) "
                        f"FROM session_model_usage WHERE session_id IN ({marks}) GROUP BY session_id",
                        s_list,
                    ):
                        canon = tip_map.get(str(sid), str(sid))
                        b = _bucket(canon)
                        tp = _tok_bucket(canon)
                        inp_i = int(inp or 0)
                        cr_i = int(cr or 0)
                        cw_i = int(cw or 0)
                        out_i = int(out_t or 0)
                        b["calls"] += int(calls or 0)
                        b["tokens"] += inp_i + cr_i + cw_i + out_i
                        b["cost_usd"] = round(b["cost_usd"] + float(cost_v or 0.0), 4)
                        tp["pure"] += inp_i
                        tp["cached"] += cr_i
                        tp["cache_write"] += cw_i
                        tp["output"] += out_i
                except Exception:
                    pass
                sess_cols_st = _table_columns(sconn, "sessions")
                if "tool_call_count" in sess_cols_st:
                    try:
                        extra_tok_cols = [
                            c for c in ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")
                            if c in sess_cols_st
                        ]
                        extra_sql = (", " + ", ".join(f"COALESCE({c}, 0)" for c in extra_tok_cols)) if extra_tok_cols else ""
                        for row in sconn.execute(
                            f"SELECT id, COALESCE(tool_call_count, 0){extra_sql} FROM sessions WHERE id IN ({marks})",
                            s_list,
                        ):
                            canon = tip_map.get(str(row[0]), str(row[0]))
                            b = _bucket(canon)
                            b["tool_calls"] += int(row[1] or 0)
                            if extra_tok_cols:
                                tp = _tok_bucket(canon)
                                for idx_c, col_n in enumerate(extra_tok_cols, start=2):
                                    dst_k = {"input_tokens": "pure", "cache_read_tokens": "cached", "cache_write_tokens": "cache_write", "output_tokens": "output"}[col_n]
                                    tp[dst_k] = max(tp[dst_k], int(row[idx_c] or 0))
                    except Exception:
                        pass
            finally:
                sconn.close()
        except Exception:
            pass

    for live in _live_telemetry_payloads(root_swarm_id):
        sess_live = live.get("sessions") or live.get("by_session")
        if not isinstance(sess_live, dict):
            continue
        for sid, entry in sess_live.items():
            if not isinstance(entry, dict):
                continue
            canon = tip_map.get(str(sid), str(sid))
            if canon not in sessions and str(sid) not in sessions:
                continue
            b = _bucket(canon)
            tp = _tok_bucket(canon)
            live_calls = int(entry.get("calls") or entry.get("api_call_count") or 0)
            live_tools = int(entry.get("tool_calls") or 0)
            l_inp = int(entry.get("input_tokens") or entry.get("pure") or 0)
            l_cr = int(entry.get("cache_read_tokens") or entry.get("cached") or 0)
            l_cw = int(entry.get("cache_write_tokens") or entry.get("cacheWrite") or 0)
            l_out = int(entry.get("output_tokens") or entry.get("out") or 0)
            live_tok = int(entry.get("tokens") or entry.get("proc") or (l_inp + l_cr + l_cw + l_out))
            live_cost = float(entry.get("cost_usd") or entry.get("estimated_cost_usd") or entry.get("cost") or 0.0)
            b["calls"] = max(b["calls"], live_calls)
            b["tool_calls"] = max(b["tool_calls"], live_tools)
            b["tokens"] = max(b["tokens"], live_tok)
            b["cost_usd"] = round(max(b["cost_usd"], live_cost), 4)
            tp["pure"] = max(tp["pure"], l_inp)
            tp["cached"] = max(tp["cached"], l_cr)
            tp["cache_write"] = max(tp["cache_write"], l_cw)
            tp["output"] = max(tp["output"], l_out)
    return out, tok_parts


def _session_telemetry_map(
    sessions: set[str],
    tip_to_canonical: dict[str, str] | None = None,
    root_swarm_id: str = "",
) -> dict[str, dict[str, Any]]:
    """Merge ``state.db`` usage with in-memory ``LIVE_TELEMETRY`` per canonical session."""
    out, _ = _collect_session_telemetry(sessions, tip_to_canonical, root_swarm_id=root_swarm_id)
    return out


def _build_cache_efficiency_summary(
    tokens_or_sessions: dict[str, dict[str, int]] | set[str],
    tip_to_canonical: dict[str, str] | None = None,
    root_swarm_id: str = "",
    session_tele: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute aggregate token counts and real ``cache_hit_pct`` from ``state.db`` + live usage."""
    if isinstance(tokens_or_sessions, set):
        tele_map, tok_parts = _collect_session_telemetry(
            tokens_or_sessions, tip_to_canonical, root_swarm_id=root_swarm_id
        )
    else:
        tok_parts = tokens_or_sessions or {}
        tele_map = session_tele or {}
    pure_total = sum(int((v or {}).get("pure") or 0) for v in tok_parts.values())
    cached_total = sum(int((v or {}).get("cached") or 0) for v in tok_parts.values())
    cwrite_total = sum(int((v or {}).get("cache_write") or 0) for v in tok_parts.values())
    output_total = sum(int((v or {}).get("output") or 0) for v in tok_parts.values())
    denom = pure_total + cached_total
    cache_hit_pct = round((cached_total / denom) * 100.0, 1) if (denom > 0 and cached_total > 0) else 0.0
    calls_total = sum(int((v or {}).get("calls") or 0) for v in tele_map.values())
    tool_calls_total = sum(int((v or {}).get("tool_calls") or 0) for v in tele_map.values())
    cost_total = round(sum(float((v or {}).get("cost_usd") or 0.0) for v in tele_map.values()), 4)
    return {
        "input_tokens": pure_total,
        "cache_read_tokens": cached_total,
        "cache_write_tokens": cwrite_total,
        "output_tokens": output_total,
        "cache_hit_pct": cache_hit_pct,
        "calls": calls_total,
        "tool_calls": tool_calls_total,
        "cost_usd": cost_total,
    }


def _build_overview_claims_summary(
    claims: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    total_raw_evidence: int,
    *,
    max_deliverables: int = 12,
) -> dict[str, Any]:
    """Build compact ``overview.claims_summary`` with crisp counts + up to 12 short previews."""
    compact: list[dict[str, Any]] = []
    for d in deliverables[:max_deliverables]:
        raw_txt = str(d.get("body") or "")
        if not raw_txt and isinstance(d.get("meta"), dict):
            raw_txt = str((d["meta"]).get("summary") or "")
        compact.append(
            {
                "id": d["id"],
                "artifact_id": d["artifact_id"],
                "scope_id": d["scope_id"],
                "scope_label": d.get("scope_label") or "",
                "step_id": int(d.get("step_id") or 0),
                "name": d.get("name") or "",
                "type": d.get("type") or "",
                "kind": d.get("kind") or "file",
                "category": d.get("category") or "diff",
                "friendly_kind": d.get("friendly_kind") or "",
                "producer_label": d.get("producer_label") or "",
                "sha256": d.get("sha256") or "",
                "bytes": int(d.get("bytes") or 0),
                "path": d.get("path") or "",
                "uri": d.get("uri") or "",
                "summary": _clean_preview(raw_txt, 160),
                "created_ts": d.get("created_ts"),
            }
        )
    return {
        "active": claims,
        "active_count": len(claims),
        "deliverables": compact,
        "deliverables_count": len(deliverables),
        "deliverables_truncated": len(deliverables) > max_deliverables,
        "raw_evidence_count": int(total_raw_evidence),
    }


def _build_campaign_summary(
    conn: Any,
    *,
    existing_tables: set[str],
    scope_cols: set[str],
    target_scope_ids: list[str],
    root_swarm_id: str,
    active_scope_id: str,
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
    artifacts: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Return lightweight v18 ``campaign`` summary for active/root scope, or ``None``."""
    if "campaigns" not in existing_tables:
        return None
    try:
        camp_cols = _table_columns(conn, "campaigns")
        if not camp_cols:
            return None
        scope_cands = list(dict.fromkeys(s for s in (active_scope_id, root_swarm_id, *target_scope_ids) if s))
        if not scope_cands:
            return None
        marks = ",".join("?" * len(scope_cands))
        where_parts = [f"scope_id IN ({marks})"] if "scope_id" in camp_cols else []
        params: list[Any] = list(scope_cands) if "scope_id" in camp_cols else []
        if "root_swarm_id" in camp_cols and root_swarm_id:
            where_parts.append("root_swarm_id=?")
            params.append(root_swarm_id)
        if not where_parts:
            return None
        order_col = "updated_ts" if "updated_ts" in camp_cols else ("created_ts" if "created_ts" in camp_cols else "rowid")
        crow = conn.execute(
            f"SELECT * FROM campaigns WHERE ({' OR '.join(where_parts)}) ORDER BY {order_col} DESC LIMIT 1",
            tuple(params),
        ).fetchone()
    except Exception:
        return None
    if crow is None:
        return None

    cd = dict(crow)
    cid = str(cd.get("campaign_id") or cd.get("id") or "")
    if not cid:
        return None

    epochs_out: list[dict[str, Any]] = []
    if "epochs" in existing_tables:
        try:
            ep_cols = _table_columns(conn, "epochs")
            ep_order = "epoch_num ASC" if "epoch_num" in ep_cols else "id ASC"
            for er in conn.execute(
                f"SELECT * FROM epochs WHERE campaign_id=? ORDER BY {ep_order} LIMIT 24",
                (cid,),
            ).fetchall():
                ed = dict(er)
                epochs_out.append(
                    {
                        "epoch_num": int(ed.get("epoch_num") or len(epochs_out) + 1),
                        "state": str(ed.get("state") or "pending"),
                        "outcome": str(ed.get("outcome") or ""),
                        "summary": _clean_preview(str(ed.get("summary") or ed.get("capsule_summary") or ""), 140),
                        "cost_usd": round(float(ed.get("cost_usd") or 0.0), 4),
                        "verified": bool(
                            ed.get("verified")
                            or str(ed.get("outcome") or "").strip().lower() in ("pass", "passed", "verified")
                            or str(ed.get("state") or "").strip().lower() == "verified"
                        ),
                        "started_ts": ed.get("started_ts"),
                        "ended_ts": ed.get("ended_ts"),
                    }
                )
        except Exception:
            epochs_out = []

    backlog_counts = {"pending": 0, "active": 0, "done": 0, "failed": 0, "rejected": 0, "total": 0}
    if "backlog_items" in existing_tables:
        try:
            for st_val, cnt_val in conn.execute(
                "SELECT COALESCE(status, 'pending'), COUNT(*) FROM backlog_items WHERE campaign_id=? GROUP BY status",
                (cid,),
            ).fetchall():
                st_k = str(st_val or "pending").strip().lower()
                cnt_i = int(cnt_val or 0)
                backlog_counts["total"] += cnt_i
                if st_k in backlog_counts:
                    backlog_counts[st_k] += cnt_i
                else:
                    backlog_counts[st_k] = cnt_i
        except Exception:
            pass

    raw_budget = _json_load(cd.get("budget_json"), {}) if cd.get("budget_json") else {}
    if (not raw_budget) and "budget_json" in scope_cols:
        try:
            brow = conn.execute(
                "SELECT budget_json FROM scopes WHERE scope_id=? LIMIT 1",
                (str(cd.get("scope_id") or active_scope_id),),
            ).fetchone()
            if brow is not None and brow[0]:
                raw_budget = _json_load(brow[0], {})
        except Exception:
            raw_budget = {}
    b_dict = raw_budget if isinstance(raw_budget, dict) else {}
    max_cost = float(cd.get("max_cost_usd") or b_dict.get("max_cost_usd") or 0.0)
    spent_cost = float(
        cd.get("total_cost_usd")
        if cd.get("total_cost_usd") is not None
        else (b_dict.get("cost_usd") or sum(float(e.get("cost_usd") or 0.0) for e in epochs_out))
    )
    pct_used = round((spent_cost / max_cost) * 100.0, 1) if max_cost > 0.0 else 0.0
    budget_status = {
        "status": str(b_dict.get("status") or ("freeze_100" if (max_cost > 0 and spent_cost >= max_cost) else ("warn_80" if pct_used >= 80.0 else "ok"))),
        "cost_usd": round(spent_cost, 4),
        "max_cost_usd": round(max_cost, 4),
        "pct_used": pct_used,
    }

    digest_preview = _clean_preview(str(cd.get("morning_digest") or ""), 280)
    if not digest_preview:
        for a in artifacts:
            if str(a.get("name") or "").strip().lower() == "morning_digest.md":
                digest_preview = _clean_preview(str(a.get("body") or ""), 280)
                break
    if not digest_preview:
        try:
            drow = conn.execute(
                f"SELECT body FROM artifacts WHERE scope_id IN ({marks}) AND lower(name)='morning_digest.md' ORDER BY id DESC LIMIT 1",
                tuple(scope_cands),
            ).fetchone()
            if drow is not None and drow[0]:
                digest_preview = _clean_preview(str(drow[0]), 280)
        except Exception:
            pass

    return {
        "campaign_id": cid,
        "scope_id": str(cd.get("scope_id") or active_scope_id),
        "mode": str(cd.get("mode") or "bounded"),
        "state": str(cd.get("state") or "active"),
        "goal": _clean_preview(str(cd.get("goal") or ""), 200),
        "current_epoch": int(cd.get("current_epoch") or (epochs_out[-1]["epoch_num"] if epochs_out else 1)),
        "max_epochs": int(cd.get("max_epochs") or 10),
        "epochs": epochs_out,
        "backlog_counts": backlog_counts,
        "budget_status": budget_status,
        "morning_digest_preview": digest_preview,
    }


def _load_sibling_mod(name: str) -> Any:
    stem = Path(name).stem
    try:
        return _load_sibling_module(f"{stem}.py", f"hermes_swarm_{stem}_for_api")
    except Exception:
        return None


def _build_v19_metadata(
    conn: Any,
    *,
    existing_tables: set[str],
    target_scope_ids: list[str],
    root_swarm_id: str,
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
    goal_text: str,
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return lightweight v19 metadata (domain_pack, audit_chain_status, pending_approvals, merge_queue, race_groups)."""
    # 1. DomainPack
    raw_pack_id = str(active_row.get("domain_pack") or root_scope.get("domain_pack") or "").strip()
    dp_mod = _load_sibling_mod("domain_packs")
    pack_obj: dict[str, Any] = {}
    if dp_mod is not None:
        try:
            if raw_pack_id and hasattr(dp_mod, "get_domain_pack"):
                pack_obj = dp_mod.get_domain_pack(raw_pack_id) or {}
            if not pack_obj and hasattr(dp_mod, "auto_detect_domain_pack"):
                pack_obj = dp_mod.auto_detect_domain_pack(goal_text, domain_hint=raw_pack_id or None) or {}
        except Exception:
            pack_obj = {}
    if isinstance(pack_obj, dict) and pack_obj:
        raw_vocab = pack_obj.get("ui_vocabulary")
        vocab = (
            {str(k)[:48]: str(v)[:80] for k, v in list(raw_vocab.items())[:24]}
            if isinstance(raw_vocab, dict)
            else {}
        )
        domain_pack = {
            "id": str(pack_obj.get("id") or raw_pack_id or "software"),
            "label": str(pack_obj.get("label") or raw_pack_id or "Software Engineering"),
            "ui_vocabulary": vocab,
        }
    else:
        pid = raw_pack_id or "software"
        domain_pack = {
            "id": pid,
            "label": "Software Engineering" if pid == "software" else pid.replace(".", " ").title(),
            "ui_vocabulary": {},
        }

    # 2. Audit chain status
    audit_chain_status: dict[str, Any] = {"verified": True, "entries": 0, "anomalies": []}
    if "audit_chain" in existing_tables:
        try:
            bus_mod = _load_sibling_mod("bus")
            verify_fn = getattr(bus_mod, "audit_verify", None) if bus_mod is not None else None
            if callable(verify_fn):
                vres = verify_fn(conn, scope_id=None)
                if isinstance(vres, dict):
                    audit_chain_status = {
                        "verified": bool(vres.get("verified", True)),
                        "entries": int(vres.get("entries") or 0),
                        "anomalies": [str(a)[:180] for a in (vres.get("anomalies") or [])[:10]],
                    }
            else:
                arow = conn.execute("SELECT COUNT(*) FROM audit_chain").fetchone()
                audit_chain_status["entries"] = int(arow[0]) if arow else 0
        except Exception:
            audit_chain_status = {"verified": False, "entries": 0, "anomalies": ["audit_verify_error"]}

    # 3. Pending approvals (Morning Approval Queue)
    scope_cands = list(dict.fromkeys(s for s in (*target_scope_ids, root_swarm_id) if s))
    marks = ",".join("?" * len(scope_cands)) if scope_cands else "?"
    pending_approvals: list[dict[str, Any]] = []
    if "pending_external_actions" in existing_tables and scope_cands:
        try:
            for pr in conn.execute(
                f"SELECT id, scope_id, epoch_num, actor_session, tool_name, args_sha256, tier, reason, status, created_ts "
                f"FROM pending_external_actions WHERE scope_id IN ({marks}) AND status='pending' "
                f"ORDER BY created_ts DESC, id DESC LIMIT 25",
                tuple(scope_cands),
            ).fetchall():
                pending_approvals.append(
                    {
                        "id": int(pr[0]),
                        "scope_id": str(pr[1] or ""),
                        "epoch_num": int(pr[2] or 0),
                        "actor_session": str(pr[3] or ""),
                        "tool_name": str(pr[4] or ""),
                        "args_sha256": str(pr[5] or ""),
                        "tier": int(pr[6] or 3),
                        "reason": _clean_preview(str(pr[7] or ""), 180),
                        "status": str(pr[8] or "pending"),
                        "created_ts": pr[9],
                    }
                )
        except Exception:
            pending_approvals = []

    # 4. Merge queue summary
    merge_queue: list[dict[str, Any]] = []
    if "merge_queue" in existing_tables and scope_cands:
        try:
            for mr in conn.execute(
                f"SELECT id, scope_id, step_id, lane_name, branch_name, base_sha, state, "
                f"conflict_files_json, resolution_summary, created_ts, updated_ts "
                f"FROM merge_queue WHERE scope_id IN ({marks}) ORDER BY id DESC LIMIT 25",
                tuple(scope_cands),
            ).fetchall():
                cfiles_raw = _json_load(mr[7], [])
                cfiles = [str(f)[:140] for f in cfiles_raw[:10]] if isinstance(cfiles_raw, list) else []
                merge_queue.append(
                    {
                        "id": int(mr[0]),
                        "scope_id": str(mr[1] or ""),
                        "step_id": int(mr[2] or 0),
                        "lane_name": str(mr[3] or ""),
                        "branch_name": str(mr[4] or ""),
                        "base_sha": str(mr[5] or ""),
                        "state": str(mr[6] or "queued"),
                        "conflict_files": cfiles,
                        "resolution_summary": _clean_preview(str(mr[8] or ""), 160),
                        "created_ts": mr[9],
                        "updated_ts": mr[10],
                    }
                )
        except Exception:
            merge_queue = []

    # 5. Race groups summary (derived from steps)
    rg_map: dict[str, dict[str, Any]] = {}
    for st in steps:
        rg = str(st.get("race_group") or "").strip()
        if not rg:
            continue
        grp = rg_map.get(rg)
        if grp is None:
            if len(rg_map) >= 20:
                continue
            grp = {
                "race_group": rg,
                "scope_id": str(st.get("scope_id") or ""),
                "candidates": [],
                "winner_step_id": None,
                "state": "pending",
            }
            rg_map[rg] = grp
        cand_state = str(st.get("state") or st.get("status") or "pending")
        sid_val = int(st.get("step_id") or 0)
        grp["candidates"].append(
            {
                "step_id": sid_val,
                "title": _clean_preview(str(st.get("title") or ""), 80),
                "state": cand_state,
                "child_session": str(st.get("child_session") or ""),
            }
        )
        if cand_state == "done" and grp["winner_step_id"] is None:
            grp["winner_step_id"] = sid_val
            grp["state"] = "decided"
        elif grp["state"] != "decided" and cand_state in ("running", "queued", "active", "review"):
            grp["state"] = "running"

    return {
        "domain_pack": domain_pack,
        "audit_chain_status": audit_chain_status,
        "pending_approvals": pending_approvals,
        "merge_queue": merge_queue,
        "race_groups": list(rg_map.values()),
    }


def _build_v20_metadata(
    conn: Any,
    *,
    active_scope_id: str,
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
) -> dict[str, Any]:
    """Return lightweight v20 metadata (paused_pods[], playbook_stats) keeping overview < 70 KB."""
    bus_mod = _load_sibling_mod("bus")
    paused_pods: list[str] = []
    list_paused_fn = getattr(bus_mod, "pod_list_paused", None) if bus_mod is not None else None
    if callable(list_paused_fn):
        try:
            raw_p = list_paused_fn(conn, active_scope_id)
            if isinstance(raw_p, (list, tuple)):
                paused_pods = [str(p).strip()[:120] for p in raw_p if str(p).strip()][:50]
        except Exception:
            paused_pods = []
    else:
        raw_json = active_row.get("paused_pods_json") or root_scope.get("paused_pods_json") or "[]"
        parsed = _json_load(raw_json, [])
        if isinstance(parsed, list):
            paused_pods = [str(p).strip()[:120] for p in parsed if str(p).strip()][:50]

    opt_in = False
    for plug_mod in _plugin_modules():
        try:
            cfg_fn = getattr(plug_mod, "get_runtime_config", None)
            if callable(cfg_fn):
                cfg = cfg_fn()
                if isinstance(cfg, dict) and "playbooks_opt_in" in cfg:
                    opt_in = bool(cfg.get("playbooks_opt_in", False))
                    break
            ctx = getattr(plug_mod, "_PLUGIN_CTX", None)
            if ctx is not None and hasattr(ctx, "get_config"):
                opt_in = bool(ctx.get_config("playbooks_opt_in", False))
                break
        except Exception:
            continue

    playbook_stats: dict[str, Any] = {
        "opt_in": opt_in,
        "active_rules": 0,
        "quarantined_rules": 0,
    }
    pb_mod = _load_sibling_mod("playbooks")
    if pb_mod is not None and hasattr(pb_mod, "playbook_stats"):
        try:
            pb_path = _hermes_home() / "plugin-data" / "swarm-bus" / "playbooks.db"
            if pb_path.is_file():
                st = pb_mod.playbook_stats(pb_path)
                if isinstance(st, dict):
                    playbook_stats["active_rules"] = int(st.get("active_rules") or 0)
                    playbook_stats["quarantined_rules"] = int(st.get("quarantined_rules") or 0)
        except Exception:
            pass

    return {
        "paused_pods": paused_pods,
        "playbook_stats": playbook_stats,
    }


def _trim_artifacts_for_payload(
    artifacts: list[dict[str, Any]],
    *,
    max_evidence: int = 30,
) -> list[dict[str, Any]]:
    """Cap raw ``evidence`` rows cleanly at ``max_evidence`` while keeping 100% of deliverables/images/verdicts."""
    out: list[dict[str, Any]] = []
    ev_kept = 0
    for art in artifacts:
        if str(art.get("type") or "").strip().lower() == "evidence":
            if ev_kept >= max_evidence:
                continue
            ev_kept += 1
        out.append(art)
    return out


_CANONICAL_ACTIVITY_KINDS = frozenset({
    "thinking",
    "writing",
    "reading",
    "searching",
    "running",
    "waiting_tool",
    "coordinating",
    "reviewing",
    "standby",
    "done",
    "blocked",
})

_RAW_ACTIVITY_KIND_MAP: dict[str, str] = {
    "thinking": "thinking",
    "think": "thinking",
    "reasoning": "thinking",
    "analyzing": "thinking",
    "planning": "thinking",
    "writing": "writing",
    "write": "writing",
    "edit": "writing",
    "editing": "writing",
    "patch": "writing",
    "patching": "writing",
    "streaming": "writing",
    "reading": "reading",
    "read": "reading",
    "view": "reading",
    "viewing": "reading",
    "inspect": "reading",
    "searching": "searching",
    "search": "searching",
    "grep": "searching",
    "glob": "searching",
    "find": "searching",
    "web_search": "searching",
    "running": "running",
    "run": "running",
    "shell": "running",
    "exec": "running",
    "execute": "running",
    "terminal": "running",
    "bash": "running",
    "command": "running",
    "browser": "running",
    "waiting_tool": "waiting_tool",
    "awaiting_tool": "waiting_tool",
    "waiting": "waiting_tool",
    "coordinating": "coordinating",
    "coordinate": "coordinating",
    "coord": "coordinating",
    "swarm": "coordinating",
    "delegate": "coordinating",
    "delegating": "coordinating",
    "reviewing": "reviewing",
    "review": "reviewing",
    "audit": "reviewing",
    "auditing": "reviewing",
    "verify": "reviewing",
    "verifying": "reviewing",
    "verdict": "reviewing",
    "standby": "standby",
    "idle": "standby",
    "sleeping": "standby",
    "parked": "standby",
    "done": "done",
    "completed": "done",
    "finished": "done",
    "retired": "done",
    "cancelled": "done",
    "canceled": "done",
    "blocked": "blocked",
    "block": "blocked",
    "error": "blocked",
    "failed": "blocked",
    "stalled": "blocked",
    "escalation": "blocked",
}

_TOOL_PREFIX_KIND_TABLE: tuple[tuple[tuple[str, ...], str], ...] = (
    (("swarm_wait",), "waiting_tool"),
    (("swarm_review", "review_", "verdict"), "reviewing"),
    (("swarm_", "delegate", "send_message", "hive_"), "coordinating"),
    (("write", "edit", "patch", "apply_patch", "replace_file", "create_file"), "writing"),
    (("read", "view_file", "list_dir"), "reading"),
    (("search", "grep", "find_", "glob", "web_extract", "web_search", "ripgrep"), "searching"),
    (("terminal", "run_command", "execute", "bash", "shell", "browser_"), "running"),
)


def _canonicalize_activity_kind(raw_kind: str = "", tool_name: str = "") -> str:
    """Normalize hook/stream/legacy activity strings and tool names to the 11-state mascot contract."""
    rk = str(raw_kind or "").strip().lower().replace("-", "_")
    if rk in _RAW_ACTIVITY_KIND_MAP:
        return _RAW_ACTIVITY_KIND_MAP[rk]
    tn = str(tool_name or "").strip().lower()
    if tn:
        for tokens, target_kind in _TOOL_PREFIX_KIND_TABLE:
            if any(tok in tn for tok in tokens):
                return target_kind
        if rk in ("working", "tool", "tool_running"):
            return "running"
    return rk if rk in _CANONICAL_ACTIVITY_KINDS else ""


def _live_tool_stats_map(
    sessions: set[str],
    tip_to_canonical: dict[str, str] | None,
    root_swarm_id: str,
    raw_live_activity: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Collect optional ``tool_errors`` and ``tools_by_kind`` counters per canonical session."""
    tip_map = tip_to_canonical or {}
    out: dict[str, dict[str, Any]] = {}

    def _entry(canon: str) -> dict[str, Any]:
        return out.setdefault(canon, {"tool_errors": 0, "tools_by_kind": {}})

    for live in _live_telemetry_payloads(root_swarm_id):
        sess_live = live.get("sessions") or live.get("by_session")
        if not isinstance(sess_live, dict):
            continue
        for sid, entry in sess_live.items():
            if not isinstance(entry, dict):
                continue
            canon = tip_map.get(str(sid), str(sid))
            if canon not in sessions and str(sid) not in sessions:
                continue
            dst = _entry(canon)
            dst["tool_errors"] = max(dst["tool_errors"], int(entry.get("tool_errors") or 0))
            tbk = entry.get("tools_by_kind")
            if isinstance(tbk, dict):
                for k, v in tbk.items():
                    ck = _canonicalize_activity_kind(str(k or "")) or str(k or "").strip().lower()
                    if ck:
                        dst["tools_by_kind"][ck] = max(int(dst["tools_by_kind"].get(ck) or 0), int(v or 0))

    for sid, act in raw_live_activity.items():
        if not isinstance(act, dict):
            continue
        canon = tip_map.get(str(sid), str(sid))
        if canon not in sessions and str(sid) not in sessions:
            continue
        dst = _entry(canon)
        dst["tool_errors"] = max(dst["tool_errors"], int(act.get("tool_errors") or 0))
        tbk = act.get("tools_by_kind")
        if isinstance(tbk, dict):
            for k, v in tbk.items():
                ck = _canonicalize_activity_kind(str(k or "")) or str(k or "").strip().lower()
                if ck:
                    dst["tools_by_kind"][ck] = max(int(dst["tools_by_kind"].get(ck) or 0), int(v or 0))
    return out


def _resolve_active_member_activity(
    mem: dict[str, Any],
    now: float,
) -> tuple[str, str, str, float | None]:
    """Resolve ``(activity_kind, activity_detail, tool_name, thinking_since_ts)`` for an active member."""
    ls = mem.get("live_stream") if isinstance(mem.get("live_stream"), dict) else None
    la = mem.get("live_activity") if isinstance(mem.get("live_activity"), dict) else None
    ls_phase = str((ls or {}).get("phase") or "")
    ls_active = bool(ls is not None and ls_phase != "settled")

    if ls is not None and (ls_phase == "tool_running" or int(ls.get("active_tool_count") or 0) > 0):
        t_name = str(ls.get("active_tool_name") or (la or {}).get("tool") or "")
        a_kind = _canonicalize_activity_kind(
            str(ls.get("active_tool_kind") or ls.get("activity_kind") or (la or {}).get("activity_kind") or (la or {}).get("kind") or ""),
            t_name,
        ) or "running"
        a_detail = str(ls.get("activity_detail") or ls.get("active_tool_label") or (la or {}).get("activity_detail") or (la or {}).get("detail") or (la or {}).get("label") or t_name or "Running tool")
        return a_kind, a_detail, t_name, None

    if ls_active and ls_phase == "streaming" and (ls.get("active_tool_name") or ls.get("active_tool_kind")):
        la_ts = float((la or {}).get("updated_ts") or (la or {}).get("since_ts") or 0.0)
        ls_ts = float(ls.get("updated_ts") or 0.0)
        if not la or ls_ts >= la_ts - 1.0:
            t_name = str(ls.get("active_tool_name") or "")
            a_kind = _canonicalize_activity_kind(str(ls.get("active_tool_kind") or ls.get("activity_kind") or ""), t_name) or "writing"
            a_detail = str(ls.get("activity_detail") or t_name or "Generating tool call")
            return a_kind, a_detail, t_name, None

    if la is not None:
        la_ts = float(la.get("updated_ts") or la.get("since_ts") or 0.0)
        ls_ts = float(ls.get("updated_ts") or 0.0) if ls_active else 0.0
        if not ls_active or la_ts >= ls_ts - 0.5:
            t_name = str(la.get("tool") or (ls.get("active_tool_name") if ls_active else "") or "")
            a_kind = _canonicalize_activity_kind(str(la.get("activity_kind") or la.get("kind") or ""), t_name)
            if not a_kind and ls_active:
                a_kind = _canonicalize_activity_kind(ls_phase, t_name) or ("thinking" if ls_phase in ("thinking", "awaiting_tool") else "writing")
            if a_kind:
                a_detail = str(la.get("activity_detail") or la.get("detail") or la.get("label") or t_name or "")
                t_since = (
                    float((ls or {}).get("thinking_started_ts") or la.get("since_ts") or mem.get("since_ts") or now)
                    if a_kind == "thinking"
                    else None
                )
                return a_kind, a_detail, t_name, t_since

    if ls_active and ls is not None:
        if ls_phase == "thinking":
            t_since = float(ls.get("thinking_started_ts") or ls.get("turn_started_ts") or mem.get("since_ts") or now)
            return "thinking", "Reasoning through next step", "", t_since
        if ls_phase == "streaming":
            t_name = str(ls.get("active_tool_name") or "")
            a_kind = _canonicalize_activity_kind(str(ls.get("activity_kind") or ""), t_name) or "writing"
            a_detail = str(ls.get("activity_detail") or "Writing response")
            return a_kind, a_detail, t_name, None
        if ls_phase == "awaiting_tool":
            t_since = float(ls.get("updated_ts") or mem.get("since_ts") or now)
            return "thinking", "Processing tool output", "", t_since

    role_av = str(mem.get("avatar_role") or "")
    role_prof = str(mem.get("role_profile") or "")
    obj = str(mem.get("objective") or "")
    if role_av in ("coordinator", "lead") or _is_coordinator_role(role_prof):
        return "coordinating", obj or "Coordinating swarm", "", None
    if role_av in ("verifier", "auditor", "critic", "breaker"):
        return "reviewing", obj or "Reviewing deliverables", "", None
    t_since = float(mem.get("since_ts") or mem.get("started_ts") or now)
    return "thinking", obj or "Working on assigned task", "", t_since


def _compute_mission_phase(
    *,
    now: float,
    run_status: str,
    scope_cancelled: bool,
    steps: list[dict[str, Any]],
    steps_done: int,
    steps_total: int,
    bb_checks: dict[str, Any],
    bb_reviews: list[dict[str, Any]],
    members: list[dict[str, Any]],
    summary_progress: dict[str, Any],
    active_row: dict[str, Any],
    goal: str,
    verif_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute SQLite-derived mission phase HUD telemetry with zero invented metrics."""
    chk_sum = bb_checks.get("summary") or {}
    checks_passed = int(chk_sum.get("passed") or 0)
    checks_failed = int(chk_sum.get("failed") or 0)
    vs = verif_summary if isinstance(verif_summary, dict) else {}
    has_writer_steps = bool(vs.get("has_writer_steps"))
    has_judge_pass = bool(vs.get("has_judge_pass"))
    has_converged_review = bool(vs.get("has_converged_review"))
    judge_pass_steps = list(vs.get("judge_pass_steps") or ())
    converged_review_ids = list(vs.get("converged_review_ids") or ())
    closed_by_val = str(active_row.get("closed_by") or "").strip().lower()
    is_forced_close = closed_by_val == "forced"
    independently_verified = bool((has_judge_pass or has_converged_review) and not is_forced_close)
    reviews_passed = len(judge_pass_steps) + len(converged_review_ids)
    open_reviews = sum(1 for r in bb_reviews if str(r.get("state") or "").lower() == "open")
    awaiting_qa = max(int(summary_progress.get("review") or 0), open_reviews)
    active_workers = sum(
        1 for m in members
        if m.get("state") == "active"
        and m.get("group") != "retired"
        and str(m.get("avatar_role") or "") not in ("coordinator", "lead", "primary")
        and not _is_coordinator_role(str(m.get("role_profile") or ""))
    )

    non_sup_steps = [s for s in steps if not s.get("superseded")]
    has_non_verifier_active = any(
        str(s.get("status") or "").lower() == "active"
        and not bool(s.get("requires_verdict"))
        and _normalize_avatar_role(str(s.get("role_profile") or ""), str(s.get("name") or ""))
        not in ("verifier", "auditor", "critic", "breaker", "coordinator", "lead")
        for s in non_sup_steps
    )
    has_reopened_signal = any(
        int(s.get("attempt") or 1) > 1
        and str(s.get("status") or "").lower() in ("active", "pending", "waiting", "failed", "blocked")
        for s in non_sup_steps
    ) or any(
        int(r.get("round") or 1) > 1 and str(r.get("state") or "").lower() == "open"
        for r in bb_reviews
    ) or (
        run_status == "running" and checks_failed > 0 and has_non_verifier_active and steps_done > 0
    )

    is_cancelled = bool(scope_cancelled or run_status == "cancelled")
    has_active_step = any(str(s.get("status") or "").lower() == "active" for s in non_sup_steps)
    if is_cancelled:
        current = "cancelled"
        completed: list[str] = []
        if members or steps:
            completed.append("launch")
        if steps:
            completed.append("plan")
        if steps_done > 0:
            completed.append("build")
    elif run_status in ("closed", "done"):
        current = "shipped"
        if independently_verified:
            completed = ["launch", "plan", "build", "verify", "shipped"]
        else:
            completed = ["launch", "plan"]
            if steps_done > 0 or has_writer_steps:
                completed.append("build")
            completed.append("shipped")
    elif has_reopened_signal:
        current = "reopened"
        completed = ["launch", "plan", "build"]
    elif (
        awaiting_qa > 0
        or (
            (checks_passed + checks_failed > 0 or bb_reviews)
            and steps_total > 0
            and steps_done >= max(1, steps_total - 1)
        )
    ):
        current = "verify"
        completed = ["launch", "plan", "build"]
    elif steps_done > 0 or has_active_step or active_workers > 0:
        current = "build"
        completed = ["launch", "plan"]
    elif len(steps) > 0 or bool(goal) or len(members) > 0:
        current = "plan"
        completed = ["launch"]
    else:
        current = "launch"
        completed = []

    step_end_times = [
        float(s["ended_ts"])
        for s in non_sup_steps
        if str(s.get("status") or "").lower() == "done" and s.get("ended_ts")
    ]
    if step_end_times:
        last_progress_ts: float | None = max(step_end_times)
    else:
        seen_vals = [float(m["last_seen_ts"]) for m in members if m.get("last_seen_ts")]
        last_progress_ts = max(seen_vals) if seen_vals else None

    start_candidates = [float(s["started_ts"]) for s in non_sup_steps if s.get("started_ts")]
    start_ref = min(start_candidates) if start_candidates else float(active_row.get("created_ts") or 0.0)
    if steps_done > 0 and start_ref > 0.0:
        end_ref = (
            float(active_row.get("closed_ts") or last_progress_ts or now)
            if run_status in ("closed", "done", "cancelled")
            else now
        )
        elapsed_mins = max(0.25, (end_ref - start_ref) / 60.0)
        velocity_ppm = round(steps_done / elapsed_mins, 2)
    else:
        velocity_ppm = 0.0

    labels = {
        "launch": "Launch",
        "plan": "Plan",
        "build": "Build",
        "verify": "Verify",
        "reopened": "Reopened",
        "shipped": "Shipped",
        "cancelled": "Cancelled",
    }
    return {
        "current": current,
        "phase": current,
        "label": labels.get(current, current.title()),
        "completed": completed,
        "steps_done": int(steps_done),
        "steps_total": int(steps_total),
        "checks_passed": checks_passed,
        "checks_failed": checks_failed,
        "checks_total": checks_passed + checks_failed,
        "reviews_passed": reviews_passed,
        "active_workers": active_workers,
        "awaiting_qa": awaiting_qa,
        "velocity_ppm": velocity_ppm,
        "last_progress_ts": last_progress_ts,
        "verified": independently_verified,
        "cancelled": is_cancelled,
    }


def _compute_member_badges(
    mem: dict[str, Any],
    *,
    non_sup_steps: list[dict[str, Any]],
    tool_stats: dict[str, Any],
    checks_stats: dict[str, int],
    deliverables_cnt: int,
    research_notes_cnt: int = 0,
    verdict_passed_cnt: int,
    verdict_failed_cnt: int,
    review_crs_cnt: int,
    contract_cnt: int,
    team_steps_total: int,
    run_done_or_shipped: bool,
    step_verified_by_judge: bool = False,
    independently_verified: bool = False,
    is_forced_close: bool = False,
) -> list[dict[str, str]]:
    """Compute strictly SQLite/telemetry-proven member badges (zero invented numbers)."""
    badges: list[dict[str, str]] = []
    tasks_done = int(mem.get("tasks_done") or 0)
    tasks_total = int(mem.get("tasks_total") or 0)
    tele = mem.get("telemetry") or {}
    tool_calls = int(tele.get("tool_calls") or 0)
    tool_errors = int(tool_stats.get("tool_errors") or 0)
    tbk = tool_stats.get("tools_by_kind") or {}
    read_search_cnt = int(tbk.get("reading") or 0) + int(tbk.get("searching") or 0)
    chk_passed = int(checks_stats.get("passed") or 0)
    chk_failed = int(checks_stats.get("failed") or 0)
    av_role = str(mem.get("avatar_role") or "")
    prof = str(mem.get("role_profile") or "")

    has_retry_or_fail = any(
        int(st.get("attempt") or 1) > 1 or str(st.get("status") or "").lower() in ("failed", "blocked")
        for st in non_sup_steps
    )
    if tasks_total >= 1 and tasks_done >= tasks_total and not has_retry_or_fail:
        badges.append({
            "id": "clean_sweep",
            "label": "Clean Sweep",
            "tone": "emerald",
            "proof": f"{tasks_done}/{tasks_total} steps 1st pass",
        })

    if tool_calls >= 1 and tool_errors == 0 and mem.get("state") != "error" and not has_retry_or_fail and chk_failed == 0:
        badges.append({
            "id": "zero_error",
            "label": "Zero Error",
            "tone": "cyan",
            "proof": f"{tool_calls} tools, 0 errors",
        })

    is_qa = av_role in ("verifier", "auditor", "critic", "breaker")
    caught_cnt = (chk_failed if is_qa else 0) + verdict_failed_cnt + review_crs_cnt
    if caught_cnt >= 1:
        badges.append({
            "id": "bug_hunter",
            "label": "Bug Hunter",
            "tone": "amber",
            "proof": f"{caught_cnt} issue(s) flagged",
        })

    durs = [
        max(0.0, float(st["ended_ts"]) - float(st["started_ts"]))
        for st in non_sup_steps
        if str(st.get("status") or "").lower() == "done"
        and st.get("started_ts")
        and st.get("ended_ts")
        and float(st["ended_ts"]) >= float(st["started_ts"])
    ]
    if tasks_done >= 1 and durs:
        avg_s = sum(durs) / len(durs)
        if avg_s <= 180.0:
            badges.append({
                "id": "fast_responder",
                "label": "Fast Responder",
                "tone": "cyan",
                "proof": f"Avg {int(round(avg_s))}s/step",
            })

    if (av_role in ("coordinator", "lead", "architect", "strategist", "planner") or _is_coordinator_role(prof)) and (
        team_steps_total >= 2 or contract_cnt >= 1
    ):
        badges.append({
            "id": "architect",
            "label": "Architect",
            "tone": "violet",
            "proof": f"{team_steps_total} steps planned" if team_steps_total >= 2 else f"{contract_cnt} contract(s)",
        })

    is_research_role = av_role in ("researcher", "briefer", "librarian", "analyst", "synthesizer")
    if read_search_cnt >= 10 or research_notes_cnt >= 2 or (
        is_research_role and (tasks_done >= 1 or research_notes_cnt >= 1 or read_search_cnt >= 3)
    ):
        proof_dr = (
            f"{read_search_cnt} reads/searches"
            if read_search_cnt >= 10
            else (
                f"{research_notes_cnt} research note(s)"
                if research_notes_cnt >= 2
                else (f"{read_search_cnt} reads/searches" if read_search_cnt >= 3 else "Research role deliverables")
            )
        )
        badges.append({
            "id": "deep_researcher",
            "label": "Deep Researcher",
            "tone": "violet",
            "proof": proof_dr,
        })

    if not is_forced_close and (
        (is_qa and verdict_passed_cnt >= 1 and tasks_done >= 1)
        or (
            tasks_done >= 1
            and (step_verified_by_judge or (run_done_or_shipped and independently_verified))
        )
    ):
        proof_vs = (
            f"{verdict_passed_cnt} verdict PASS(es)"
            if (is_qa and verdict_passed_cnt >= 1)
            else "Verified by independent QA"
        )
        badges.append({
            "id": "verified_ship",
            "label": "Verified Ship",
            "tone": "emerald",
            "proof": proof_vs,
        })
    return badges


def _compute_swarm_badges(
    *,
    run_status: str,
    scope_cancelled: bool,
    steps_done: int,
    steps_total: int,
    non_sup_steps: list[dict[str, Any]],
    members: list[dict[str, Any]],
    live_tool_stats: dict[str, dict[str, Any]],
    bb_checks: dict[str, Any],
    bb_reviews: list[dict[str, Any]],
    bb_contracts: list[dict[str, Any]],
    bb_facts: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    workstreams: list[dict[str, Any]],
    failed_verdicts_total: int,
    reviews_passed: int,
    total_research_notes: int = 0,
    independently_verified: bool = False,
    judge_pass_steps: list[str] | tuple[str, ...] = (),
    converged_review_ids: list[int] | tuple[int, ...] = (),
) -> list[dict[str, str]]:
    """Compute strictly SQLite/telemetry-proven swarm-level badges."""
    badges: list[dict[str, str]] = []
    chk_sum = bb_checks.get("summary") or {}
    chk_passed = int(chk_sum.get("passed") or 0)
    chk_failed = int(chk_sum.get("failed") or 0)

    any_retry_or_fail = any(
        int(s.get("attempt") or 1) > 1 or str(s.get("status") or "").lower() in ("failed", "blocked")
        for s in non_sup_steps
    )
    if steps_total >= 2 and steps_done >= steps_total and not scope_cancelled and not any_retry_or_fail:
        badges.append({
            "id": "clean_sweep",
            "label": "Clean Sweep",
            "tone": "emerald",
            "proof": f"{steps_done}/{steps_total} steps 1st pass",
        })

    tot_tools = sum(int((m.get("telemetry") or {}).get("tool_calls") or 0) for m in members)
    tot_errors = sum(int((v or {}).get("tool_errors") or 0) for v in live_tool_stats.values())
    if tot_tools >= 3 and tot_errors == 0 and chk_failed == 0 and not any(m.get("state") == "error" for m in members):
        badges.append({
            "id": "zero_error",
            "label": "Zero Error",
            "tone": "cyan",
            "proof": f"{tot_tools} tools, 0 errors",
        })

    total_crs = sum(len(r.get("change_requests") or ()) for r in bb_reviews if not r.get("sealed"))
    defect_signals = chk_failed + failed_verdicts_total + total_crs
    if defect_signals >= 1:
        badges.append({
            "id": "bug_hunter",
            "label": "Bug Hunter",
            "tone": "amber",
            "proof": f"{defect_signals} defect(s) caught in QA",
        })

    step_durs = [
        max(0.0, float(s["ended_ts"]) - float(s["started_ts"]))
        for s in non_sup_steps
        if str(s.get("status") or "").lower() == "done"
        and s.get("started_ts")
        and s.get("ended_ts")
        and float(s["ended_ts"]) >= float(s["started_ts"])
    ]
    if len(step_durs) >= 2:
        avg_s = sum(step_durs) / len(step_durs)
        if avg_s <= 180.0:
            badges.append({
                "id": "fast_responder",
                "label": "Fast Responder",
                "tone": "cyan",
                "proof": f"Avg {int(round(avg_s))}s/step",
            })

    if len(workstreams) >= 2 or len(bb_contracts) >= 1:
        badges.append({
            "id": "architect",
            "label": "Architect",
            "tone": "violet",
            "proof": f"{len(workstreams)} workstreams" if len(workstreams) >= 2 else f"{len(bb_contracts)} contract(s)",
        })

    tot_rs = sum(
        int(((v or {}).get("tools_by_kind") or {}).get("reading") or 0)
        + int(((v or {}).get("tools_by_kind") or {}).get("searching") or 0)
        for v in live_tool_stats.values()
    )
    has_active_researcher = any(
        str(m.get("avatar_role") or "") in ("researcher", "briefer", "librarian", "analyst", "synthesizer")
        and int(m.get("tasks_done") or 0) >= 1
        for m in members
    )
    if tot_rs >= 10 or total_research_notes >= 2 or len(bb_facts) >= 2 or has_active_researcher:
        proof_txt = (
            f"{tot_rs} reads/searches"
            if tot_rs >= 10
            else (
                f"{total_research_notes} research note(s)"
                if total_research_notes >= 2
                else (f"{len(bb_facts)} facts recorded" if len(bb_facts) >= 2 else "Research role verified")
            )
        )
        badges.append({
            "id": "deep_researcher",
            "label": "Deep Researcher",
            "tone": "violet",
            "proof": proof_txt,
        })

    if run_status in ("done", "closed") and not scope_cancelled and independently_verified:
        jp_cnt = len(judge_pass_steps)
        cr_cnt = len(converged_review_ids)
        badges.append({
            "id": "verified_ship",
            "label": "Verified Ship",
            "tone": "emerald",
            "proof": f"{jp_cnt} judge pass(es)" if jp_cnt >= 1 else f"{cr_cnt} converged review(s)",
        })
    return badges


def _board_seq_map_for_root(conn: Any, all_scope_ids: list[str], msg_cols: set[str]) -> tuple[dict[int, int], int]:
    """Return ``(id -> per_root_board_seq, max_board_seq)`` ordered ``id ASC`` across ``all_scope_ids``."""
    if not all_scope_ids:
        return {}, 0
    marks = ",".join("?" * len(all_scope_ids))
    bcol = "COALESCE(board_seq, 0)" if "board_seq" in msg_cols else "0"
    bseq_by_id: dict[int, int] = {}
    cur_seq = 0
    for row in conn.execute(
        f"SELECT id, {bcol} FROM messages WHERE scope_id IN ({marks}) ORDER BY id ASC",
        all_scope_ids,
    ):
        mid = int(row[0])
        raw_b = int(row[1] or 0)
        cur_seq = raw_b if raw_b > cur_seq else (cur_seq + 1)
        bseq_by_id[mid] = cur_seq
    return bseq_by_id, cur_seq


def _slice_hash(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]


def _gate_label(requires_verdict: Any, evidence_cmd: Any) -> str:
    has_v = bool(requires_verdict)
    has_c = bool(str(evidence_cmd or "").strip())
    if has_v and has_c:
        return "Review + checks"
    if has_v:
        return "Review"
    if has_c:
        return "Checks"
    return ""


def _table_columns(conn: Any, table: str) -> set[str]:
    """Return column names for ``table`` safely on read-only connections."""
    try:
        return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except Exception:
        return set()


_OWNER_SESSION_ALIASES = frozenset({"primary", "owner", "user", "human"})
_GENERIC_VIEWER_ALIASES = _OWNER_SESSION_ALIASES | frozenset({"all"})


def normalize_viewer_aliases(*candidates: str) -> list[str]:
    """Sanitize viewer / stored_session candidates, dropping empty, malformed, and generic aliases."""
    out: list[str] = []
    seen: set[str] = set()
    for cand in candidates:
        s = str(cand or "").strip()
        if not s or len(s) > 256 or any(ord(ch) < 32 for ch in s):
            continue
        if s.lower() in _GENERIC_VIEWER_ALIASES:
            continue
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _route_key_session(loop_spec_or_json: Any) -> str:
    """Extract canonical session id from ``loop_spec.owner_route_key`` when present."""
    ls = loop_spec_or_json if isinstance(loop_spec_or_json, dict) else _json_load(loop_spec_or_json, {})
    if not isinstance(ls, dict):
        return ""
    rk = str(ls.get("owner_route_key") or "").strip()
    if ":" not in rk:
        return ""
    tail = rk.rsplit(":", 1)[-1].strip()
    if not tail or tail.lower() in _GENERIC_VIEWER_ALIASES:
        return ""
    return tail


def _route_key_matches_viewer(loop_spec_or_json: Any, viewer: str) -> bool:
    """Return True if ``loop_spec.owner_route_key`` matches ``viewer`` by exact key or parsed session tail."""
    who = (viewer or "").strip()
    if not who or who.lower() in _GENERIC_VIEWER_ALIASES:
        return False
    ls = loop_spec_or_json if isinstance(loop_spec_or_json, dict) else _json_load(loop_spec_or_json, {})
    if not isinstance(ls, dict):
        return False
    rk = str(ls.get("owner_route_key") or "").strip()
    if not rk:
        return False
    if rk == who:
        return True
    tail = _route_key_session(ls)
    return bool(tail and tail == who)


def _scope_state_rank(state: Any) -> int:
    s = str(state or "").strip().lower()
    if s == "open":
        return 2
    if s != "closed":
        return 1
    return 0


def _viewer_belongs_to_root(
    conn: Any,
    root_swarm_id: str,
    viewer: str,
    viewer_aliases: tuple[str, ...] | list[str] | set[str] | None = None,
) -> bool:
    aliases = normalize_viewer_aliases(viewer, *(viewer_aliases or ()))
    if not root_swarm_id or not aliases:
        return False
    a_marks = ",".join("?" * len(aliases))
    row = conn.execute(
        f"SELECT 1 FROM scopes WHERE root_swarm_id=? AND owner_session IN ({a_marks}) LIMIT 1",
        (root_swarm_id, *aliases),
    ).fetchone()
    if row is not None:
        return True
    roster_cols = _table_columns(conn, "roster")
    conds = [f"r.child_session IN ({a_marks})"]
    params: list[Any] = [root_swarm_id, *aliases]
    if "tip_session_id" in roster_cols:
        conds.append(f"(r.tip_session_id!='' AND r.tip_session_id IN ({a_marks}))")
        params.extend(aliases)
    if "root_parent_session_id" in roster_cols:
        conds.append(f"(r.root_parent_session_id!='' AND r.root_parent_session_id IN ({a_marks}))")
        params.extend(aliases)
    row = conn.execute(
        f"SELECT 1 FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
        f"WHERE s.root_swarm_id=? AND ({' OR '.join(conds)}) LIMIT 1",
        tuple(params),
    ).fetchone()
    if row is not None:
        return True
    if "loop_spec_json" in _table_columns(conn, "scopes"):
        for sc_row in conn.execute(
            "SELECT loop_spec_json FROM scopes "
            "WHERE root_swarm_id=? AND loop_spec_json IS NOT NULL AND loop_spec_json != ''",
            (root_swarm_id,),
        ).fetchall():
            if any(_route_key_matches_viewer(sc_row[0], a) for a in aliases):
                return True
    return False


def _resolve_root_ref(conn: Any, swarm_ref: str) -> str | None:
    if not swarm_ref:
        return None
    row = conn.execute(
        "SELECT root_swarm_id FROM scopes "
        "WHERE root_swarm_id=? OR scope_id=? "
        "ORDER BY depth ASC, created_ts DESC LIMIT 1",
        (swarm_ref, swarm_ref),
    ).fetchone()
    if row is not None:
        return str(row[0])
    if len(swarm_ref) >= 4:
        rows = conn.execute(
            "SELECT DISTINCT root_swarm_id FROM scopes "
            "WHERE root_swarm_id LIKE ? ORDER BY created_ts DESC LIMIT 2",
            (f"%{swarm_ref}",),
        ).fetchall()
        if len(rows) == 1:
            return str(rows[0][0])
    return None


def resolve_room(
    conn: Any,
    swarm_ref: str = "",
    viewer: str = "",
    viewer_aliases: tuple[str, ...] | list[str] | set[str] | None = None,
) -> str | None:
    """Strictly resolve the root swarm for ``viewer`` (and optional ``swarm_ref``).

    NEVER falls back to the newest room when ``viewer`` is empty, generic, or unknown.
    Returns ``None`` unless ``viewer`` matches a valid scope's ``owner_session``,
    exact ``loop_spec.owner_route_key`` session, or roster ``child_session`` /
    ``tip_session_id`` / ``root_parent_session_id``. When ``swarm_ref`` is provided,
    ``viewer`` MUST belong to that ``root_swarm_id``.
    """
    ref = (swarm_ref or "").strip()
    aliases = normalize_viewer_aliases(viewer, *(viewer_aliases or ()))
    if not aliases:
        return None

    if ref:
        root_id = _resolve_root_ref(conn, ref)
        if not root_id:
            return None
        return root_id if _viewer_belongs_to_root(conn, root_id, aliases[0], aliases) else None

    scope_cols = _table_columns(conn, "scopes")
    roster_cols = _table_columns(conn, "roster")
    ls_rows = (
        conn.execute(
            "SELECT root_swarm_id, state, created_ts, loop_spec_json FROM scopes "
            "WHERE depth=0 AND loop_spec_json IS NOT NULL AND loop_spec_json != '' "
            "ORDER BY (state='open') DESC, (state!='closed') DESC, created_ts DESC LIMIT 250"
        ).fetchall()
        if "loop_spec_json" in scope_cols
        else []
    )

    for who in aliases:
        owner_candidates: list[tuple[int, float, str]] = []
        row = conn.execute(
            "SELECT root_swarm_id, state, created_ts FROM scopes WHERE owner_session=? AND depth=0 "
            "ORDER BY (state='open') DESC, (state!='closed') DESC, created_ts DESC LIMIT 1",
            (who,),
        ).fetchone()
        if row is not None:
            owner_candidates.append((_scope_state_rank(row[1]), float(row[2] or 0.0), str(row[0])))

        if "root_parent_session_id" in roster_cols:
            rp_row = conn.execute(
                "SELECT s.root_swarm_id, COALESCE(rs.state, s.state), COALESCE(rs.created_ts, s.created_ts) "
                "FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                "LEFT JOIN scopes rs ON rs.scope_id=s.root_swarm_id "
                "WHERE r.root_parent_session_id!='' AND r.root_parent_session_id=? "
                "ORDER BY (COALESCE(rs.state, s.state)='open') DESC, "
                "(COALESCE(rs.state, s.state)!='closed') DESC, "
                "COALESCE(rs.created_ts, s.created_ts) DESC, r.started_ts DESC LIMIT 1",
                (who,),
            ).fetchone()
            if rp_row is not None:
                owner_candidates.append((_scope_state_rank(rp_row[1]), float(rp_row[2] or 0.0), str(rp_row[0])))

        for ls_row in ls_rows:
            if _route_key_matches_viewer(ls_row[3], who):
                owner_candidates.append((_scope_state_rank(ls_row[1]), float(ls_row[2] or 0.0), str(ls_row[0])))
                break

        if owner_candidates:
            return max(owner_candidates, key=lambda item: (item[0], item[1]))[2]

        # Roster member (prefer open scope, non-retired, newest)
        member_conds = ["r.child_session=?"]
        member_params: list[Any] = [who]
        if "tip_session_id" in roster_cols:
            member_conds.append("(r.tip_session_id!='' AND r.tip_session_id=?)")
            member_params.append(who)
        row = conn.execute(
            f"SELECT s.root_swarm_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
            f"WHERE ({' OR '.join(member_conds)}) "
            f"ORDER BY (s.state='open') DESC, (s.state!='closed') DESC, (r.state!='retired') DESC, r.started_ts DESC LIMIT 1",
            tuple(member_params),
        ).fetchone()
        if row is not None:
            return str(row[0])

        # Sub-scope owner
        row = conn.execute(
            "SELECT root_swarm_id FROM scopes WHERE owner_session=? "
            "ORDER BY (state='open') DESC, (state!='closed') DESC, created_ts DESC LIMIT 1",
            (who,),
        ).fetchone()
        if row is not None:
            return str(row[0])
    return None


def head_seq_for_root(conn: Any, root_swarm_id: str) -> str:
    """Composite mutation watermark across scopes, steps, messages, artifacts, claims, roster, facts, annotations, reviews."""
    existing_tables = {
        str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    scope_cols_h = _table_columns(conn, "scopes")
    wd_col = "COALESCE(watchdog_muted,0)" if "watchdog_muted" in scope_cols_h else "0"
    pp_col = "COALESCE(paused_pods_json,'[]')" if "paused_pods_json" in scope_cols_h else "'[]'"
    scope_rows = conn.execute(
        f"SELECT scope_id, state, COALESCE(closed_ts,0), COALESCE(plan_json,''), "
        f"COALESCE(summary,''), COALESCE(vision_anchor_json,''), {wd_col}, {pp_col} "
        f"FROM scopes WHERE root_swarm_id=? ORDER BY scope_id ASC",
        (root_swarm_id,),
    ).fetchall()
    if not scope_rows:
        return "0:empty"

    scope_ids = [str(r[0]) for r in scope_rows]
    marks = ",".join("?" * len(scope_ids))
    h = hashlib.sha256()

    for r in scope_rows:
        h.update(f"sc:{r[0]}:{r[1]}:{r[2]}:{len(str(r[3]))}:{len(str(r[4]))}:{len(str(r[5]))}:{r[6]}:{r[7]}|".encode("utf-8"))

    msg_cols = _table_columns(conn, "messages")
    if "resolved_ts" in msg_cols:
        pin_expr = ", COALESCE(SUM(CASE WHEN COALESCE(pinned,0)!=0 THEN 1 ELSE 0 END),0)" if "pinned" in msg_cols else ", 0"
        msg_row = conn.execute(
            f"SELECT COUNT(*), COALESCE(MAX(id),0), "
            f"COALESCE(SUM(CASE WHEN resolved_ts IS NOT NULL THEN 1 ELSE 0 END),0), "
            f"COALESCE(MAX(resolved_ts),0){pin_expr} FROM messages WHERE scope_id IN ({marks})",
            scope_ids,
        ).fetchone()
        msg_cnt = int(msg_row[0]) if msg_row else 0
        msg_max = int(msg_row[1]) if msg_row else 0
        msg_res_cnt = int(msg_row[2]) if msg_row else 0
        msg_res_max = msg_row[3] if msg_row else 0
        msg_pin_cnt = int(msg_row[4]) if msg_row and len(msg_row) > 4 else 0
        h.update(f"msg:{msg_cnt}:{msg_max}:{msg_res_cnt}:{msg_res_max}:{msg_pin_cnt}|".encode("utf-8"))
    else:
        msg_row = conn.execute(
            f"SELECT COUNT(*), COALESCE(MAX(id),0) FROM messages WHERE scope_id IN ({marks})",
            scope_ids,
        ).fetchone()
        msg_cnt = int(msg_row[0]) if msg_row else 0
        msg_max = int(msg_row[1]) if msg_row else 0
        h.update(f"msg:{msg_cnt}:{msg_max}|".encode("utf-8"))

    for r in conn.execute(
        f"SELECT step_id, status, attempt, max_attempts, COALESCE(child_session,''), "
        f"COALESCE(started_ts,0), COALESCE(ended_ts,0), COALESCE(escalation_json,'') "
        f"FROM steps WHERE scope_id IN ({marks}) ORDER BY step_id ASC",
        scope_ids,
    ):
        h.update(f"st:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}:{r[5]}:{r[6]}:{len(str(r[7]))}|".encode("utf-8"))

    roster_cols = _table_columns(conn, "roster")
    wake_expr = "COALESCE(wake_count,0)" if "wake_count" in roster_cols else "0"
    tip_expr = "COALESCE(tip_session_id,'')" if "tip_session_id" in roster_cols else "''"
    turn_end_expr = "COALESCE(last_turn_end_ts,0)" if "last_turn_end_ts" in roster_cols else "0"
    for r in conn.execute(
        f"SELECT scope_id, child_session, state, COALESCE(last_seen_ts,0), COALESCE(stopped_ts,0), "
        f"{wake_expr}, {tip_expr}, {turn_end_expr} "
        f"FROM roster WHERE scope_id IN ({marks}) ORDER BY scope_id ASC, child_session ASC",
        scope_ids,
    ):
        h.update(f"ro:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}:{r[5]}:{r[6]}:{r[7]}|".encode("utf-8"))

    for r in conn.execute(
        f"SELECT scope_id, item, holder_session, lease_gen, expires_ts, COALESCE(heartbeat_ts,0), ts "
        f"FROM claims WHERE scope_id IN ({marks}) ORDER BY scope_id ASC, item ASC",
        scope_ids,
    ):
        h.update(f"cl:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}:{r[5]}:{r[6]}|".encode("utf-8"))

    art_cols_h = _table_columns(conn, "artifacts")
    ver_expr = ", COALESCE(MAX(version),1)" if "version" in art_cols_h else ", 1"
    art_row = conn.execute(
        f"SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(MAX(created_ts),0){ver_expr} "
        f"FROM artifacts WHERE scope_id IN ({marks})",
        scope_ids,
    ).fetchone()
    if art_row:
        ver_val = art_row[3] if len(art_row) > 3 else 1
        h.update(f"ar:{art_row[0]}:{art_row[1]}:{art_row[2]}:{ver_val}|".encode("utf-8"))

    if "facts" in existing_tables:
        fr = conn.execute(
            f"SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(SUM(CASE WHEN status='active' THEN 1 ELSE 0 END),0), "
            f"COALESCE(MAX(created_ts),0) FROM facts WHERE scope_id IN ({marks})",
            scope_ids,
        ).fetchone()
        if fr:
            h.update(f"fc:{fr[0]}:{fr[1]}:{fr[2]}:{fr[3]}|".encode("utf-8"))
    if "artifact_annotations" in existing_tables:
        anr = conn.execute(
            f"SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(SUM(CASE WHEN COALESCE(resolved,0)!=0 THEN 1 ELSE 0 END),0) "
            f"FROM artifact_annotations WHERE scope_id IN ({marks})",
            scope_ids,
        ).fetchone()
        if anr:
            h.update(f"an:{anr[0]}:{anr[1]}:{anr[2]}|".encode("utf-8"))
    if "reviews" in existing_tables:
        rvr = conn.execute(
            f"SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(MAX(updated_ts),0), COALESCE(SUM(round),0) "
            f"FROM reviews WHERE scope_id IN ({marks})",
            scope_ids,
        ).fetchone()
        if rvr:
            h.update(f"rv:{rvr[0]}:{rvr[1]}:{rvr[2]}:{rvr[3]}|".encode("utf-8"))
    if "pending_external_actions" in existing_tables:
        par = conn.execute(
            f"SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(MAX(resolved_ts),0) "
            f"FROM pending_external_actions WHERE scope_id IN ({marks})",
            scope_ids,
        ).fetchone()
        if par:
            h.update(f"pa:{par[0]}:{par[1]}:{par[2]}|".encode("utf-8"))
    if "merge_queue" in existing_tables:
        mqr = conn.execute(
            f"SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(MAX(updated_ts),0) "
            f"FROM merge_queue WHERE scope_id IN ({marks})",
            scope_ids,
        ).fetchone()
        if mqr:
            h.update(f"mq:{mqr[0]}:{mqr[1]}:{mqr[2]}|".encode("utf-8"))
    if "audit_chain" in existing_tables:
        acr = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq),0) FROM audit_chain").fetchone()
        if acr:
            h.update(f"ac:{acr[0]}:{acr[1]}|".encode("utf-8"))

    return f"{msg_max}:{h.hexdigest()[:12]}"


_RAW_ID_RE = re.compile(r"^(?:[0-9a-f]{6,16}|\d+_[0-9a-f]{6})$", re.IGNORECASE)
_MENTION_RE = re.compile(r"@([a-zA-Z0-9][a-zA-Z0-9_.-]{1,48})")
_AVATAR_ROLES = frozenset({
    "primary",
    "coordinator",
    "lead",
    "architect",
    "strategist",
    "planner",
    "coder",
    "designer",
    "documenter",
    "verifier",
    "auditor",
    "breaker",
    "debugger",
    "security",
    "perf",
    "devops",
    "researcher",
    "librarian",
    "briefer",
    "analyst",
    "secretary",
    "chore",
    "editor",
    "critic",
    "synthesizer",
    "refinery",
})


_COORDINATOR_ROLE_ALIASES = frozenset({"coordinator", "lead", "supervisor", "orchestrator", "parent", "sub-coordinator"})


def _is_coordinator_role(profile: str) -> bool:
    key = str(profile or "").strip().lower()
    if not key:
        return False
    pmod = _policies_module()
    fn = getattr(pmod, "is_coordinator_role", None) if pmod is not None else None
    if callable(fn):
        try:
            return bool(fn(key))
        except Exception:
            pass
    return key in _COORDINATOR_ROLE_ALIASES


_AVATAR_ALIAS_MAP: dict[str, str] = {
    "owner": "primary",
    "authority": "primary",
    "orchestrator": "coordinator",
    "parent": "coordinator",
    "supervisor": "lead",
    "sub-coordinator": "lead",
    "sub_coordinator": "lead",
    "fuzzer": "breaker",
    "red-team": "breaker",
    "redteam": "breaker",
    "adversarial": "breaker",
    "bugfix": "debugger",
    "debug": "debugger",
    "triager": "debugger",
    "sec": "security",
    "appsec": "security",
    "pentest": "security",
    "performance": "perf",
    "benchmark": "perf",
    "profiler": "perf",
    "infra": "devops",
    "sre": "devops",
    "release_manager": "devops",
    "release-manager": "devops",
    "deploy": "devops",
    "scout": "researcher",
    "explorer": "researcher",
    "reader": "researcher",
    "inspector": "researcher",
    "forensics": "researcher",
    "curator": "librarian",
    "analytics": "analyst",
    "data": "analyst",
    "metrics": "analyst",
    "roadmap": "planner",
    "pm": "planner",
    "scribe": "secretary",
    "minutes": "secretary",
    "janitor": "chore",
    "hygiene": "chore",
    "cleanup": "chore",
    "steward": "chore",
    "ui": "designer",
    "ux": "designer",
    "visual": "designer",
    "visual-designer": "designer",
    "docs": "documenter",
    "writer": "documenter",
    "technical-writer": "documenter",
    "copywriter": "editor",
    "copy-writer": "editor",
    "proofreader": "editor",
    "ux_critic": "critic",
    "ux-critic": "critic",
    "a11y_auditor": "critic",
    "a11y-auditor": "critic",
    "a11y": "critic",
    "fact_checker": "auditor",
    "fact-checker": "auditor",
    "synth": "synthesizer",
    "judge": "verifier",
    "reviewer": "verifier",
    "tester": "verifier",
    "qa": "verifier",
    "integrator": "refinery",
    "merger": "refinery",
}

_FRIENDLY_KIND_MAP: dict[str, str] = {
    "image": "Image",
    "screenshot": "Image",
    "visual_diff": "Visual diff",
    "diff": "Changes",
    "patch": "Changes",
    "delta": "Changes",
    "verdict": "Review",
    "scope_digest": "Summary",
    "context_pack": "Notes",
    "report": "Report",
    "note": "Notes",
    "log": "Log",
    "evidence": "Check",
    "url": "Link",
    "link": "Link",
    "data": "Data",
    "file": "File",
}

_FRIENDLY_ROLE_MAP: dict[str, str] = {
    "primary": "Primary",
    "coordinator": "Coordinator",
    "lead": "Team Lead",
    "architect": "Architect",
    "strategist": "Strategist",
    "planner": "Planner",
    "coder": "Developer",
    "designer": "Designer",
    "documenter": "Writer",
    "verifier": "Reviewer",
    "auditor": "Auditor",
    "breaker": "Stress Tester",
    "debugger": "Debugger",
    "security": "Security",
    "perf": "Performance",
    "devops": "DevOps",
    "researcher": "Researcher",
    "librarian": "Knowledge",
    "briefer": "Briefing",
    "analyst": "Analyst",
    "secretary": "Notes",
    "chore": "Cleanup",
    "editor": "Editor",
    "critic": "Critic",
    "synthesizer": "Synthesizer",
    "refinery": "Integrator",
}


def _friendly_kind_label(raw_kind: str = "", raw_type: str = "") -> str:
    for cand in (raw_type, raw_kind):
        k = str(cand or "").strip().lower()
        if k in _FRIENDLY_KIND_MAP:
            return _FRIENDLY_KIND_MAP[k]
    raw = str(raw_type or raw_kind or "file").strip()
    return raw.replace("_", " ").replace("-", " ").title() or "File"


def _friendly_role_label(profile: str = "", avatar_role: str = "") -> str:
    for cand in (profile, avatar_role):
        k = str(cand or "").strip().lower()
        if k in _FRIENDLY_ROLE_MAP:
            return _FRIENDLY_ROLE_MAP[k]
    raw = str(profile or avatar_role or "teammate").strip()
    return raw.replace("_", " ").replace("-", " ").title() or "Teammate"


_WATCHDOG_ESC_RE = re.compile(r"\[watchdog\s*pause\]", re.IGNORECASE)
_ESC_TAG_RE = re.compile(
    r"(?:<!--\s*swarm[^>]*-->|\[(?:Watchdog\s*Pause|NEEDS_INFO|Escalation\s*#\d+|swarm-notice[^\]]*)\]|\(id=\d+\))",
    re.IGNORECASE,
)


def _is_watchdog_escalation(body: str) -> bool:
    return bool(_WATCHDOG_ESC_RE.search(str(body or "")))


def _clean_escalation_summary(body: str, *, is_watchdog: bool = False, limit: int = 140) -> str:
    cleaned = _ESC_TAG_RE.sub(" ", str(body or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" :-—–")
    if is_watchdog and (
        not cleaned
        or cleaned.lower().startswith("the team stopped making progress")
        or cleaned.lower().startswith("automated nudges stalled")
    ):
        return "Team stalled without progress — approve to continue or send guidance."
    return _clean_preview(cleaned, limit)


_HASH_SUFFIX_RE = re.compile(r"#[0-9a-fA-F]{6,16}$")
_INTERNAL_SCRATCH_CLAIM_RE = re.compile(
    r"(?:^|.*[/\\])(?:swarm-bus|plugin-data)[/\\].*?[/\\]scratch[/\\]sw-[^/\\]+(?:[/\\].*)?$",
    re.IGNORECASE,
)
_BARE_SW_SCRATCH_RE = re.compile(r"^scratch[/\\]sw-[^/\\]+(?:[/\\].*)?$", re.IGNORECASE)
_SCOPE_PREFIX_RE = re.compile(r"(?:^|(?<=/))sw-[A-Za-z0-9_-]+/", re.IGNORECASE)


def _is_internal_scratch_claim(item: str) -> bool:
    norm = str(item or "").strip().replace("\\", "/")
    if not norm:
        return False
    return bool(_INTERNAL_SCRATCH_CLAIM_RE.match(norm) or _BARE_SW_SCRATCH_RE.match(norm))


def _clean_claim_display_path(item: str) -> str:
    norm = str(item or "").strip().replace("\\", "/").lstrip("./")
    if not norm:
        return ""
    norm = re.sub(r"(?:^|.*?)scratch/sw-[^/]+/", "scratch/", norm, flags=re.IGNORECASE)
    cleaned = _SCOPE_PREFIX_RE.sub("", norm).lstrip("/")
    return cleaned or norm


def _truncate_word_boundary(text: str, limit: int) -> str:
    if limit <= 0 or not text:
        return ""
    if len(text) <= limit:
        return text
    head = text[: max(1, limit - 1)]
    m_ws = re.search(r"^(.*)\s+\S*$", head, re.DOTALL)
    if m_ws and len(m_ws.group(1).strip()) >= limit // 2:
        return m_ws.group(1).rstrip() + "…"
    return head.rstrip() + "…"


def _classify_artifact_presentation(
    *,
    raw_type: str,
    att_kind: str,
    name: str,
    path: str,
    mime: str,
    body_prefix: str,
) -> tuple[str, str, str, bool]:
    """Return ``(effective_kind, category, friendly_kind, is_prose_note)`` for an artifact."""
    rt = str(raw_type or "").strip().lower()
    ak = str(att_kind or "file").strip().lower()
    nm = str(name or "").strip().lower()
    ext = os.path.splitext(str(path or nm).strip().lower())[1] if (path or nm) else ""
    looks_diff = (
        ext in _DIFF_EXTS
        or rt in ("diff", "patch")
        or "diff" in str(mime or "").lower()
        or "patch" in str(mime or "").lower()
        or str(body_prefix or "").lstrip().startswith(("diff --git ", "--- ", "@@ "))
    )
    if rt == "context_pack" or nm.startswith("brief:"):
        return ak, "note", "Notes", True
    if rt == "evidence" or ak == "verdict":
        return ak, "check", _friendly_kind_label(ak, rt), False
    if ak == "image":
        return ak, "image", _friendly_kind_label(ak, rt), False
    if (not looks_diff) and (
        rt in ("note", "summary", "scope_digest", "report")
        or (rt == "delta" and (nm in ("submit", "summary", "note", "handoff") or not str(path or "").strip()))
    ):
        eff_kind = "note" if rt in ("delta", "note", "summary") else ak
        friendly = (
            "Report"
            if nm == "submit"
            else ("Summary" if rt == "scope_digest" else ("Note" if rt in ("delta", "note", "summary") else _friendly_kind_label(eff_kind, rt)))
        )
        return eff_kind, "note", friendly, True
    return ak, "diff", _friendly_kind_label(ak, rt), False


def _clean_artifact_name(name: str, path: str = "", art_id: int = 0) -> str:
    raw = str(name or "").strip() or (os.path.basename(path) if path else "") or (f"artifact-{art_id}" if art_id else "file")
    return _HASH_SUFFIX_RE.sub("", raw).strip() or raw


def _normalized_artifact_stem(name: str, path: str = "") -> str:
    base = _clean_artifact_name(name, path)
    base_clean = os.path.basename(base.replace("\\", "/")).strip().lower()
    stem, _ext = os.path.splitext(base_clean)
    return stem or base_clean


def _normalize_avatar_role(profile: str, role_name: str = "") -> str:
    p_raw = str(profile or "").strip().lower()
    if p_raw in _AVATAR_ROLES:
        return p_raw
    if p_raw in _AVATAR_ALIAS_MAP:
        return _AVATAR_ALIAS_MAP[p_raw]
    pmod = _policies_module()
    fn = getattr(pmod, "normalize_avatar_role", None) if pmod is not None else None
    if callable(fn):
        try:
            mapped = str(fn(role_name=role_name, role_profile=profile))
            if mapped in _AVATAR_ROLES and (mapped != "coder" or not p_raw):
                return mapped
        except Exception:
            pass
    rn = str(role_name or "").strip().lower()
    if rn in _AVATAR_ROLES:
        return rn
    if rn in _AVATAR_ALIAS_MAP:
        return _AVATAR_ALIAS_MAP[rn]
    if "debug" in rn or "bugfix" in rn:
        return "debugger"
    if "secur" in rn or "pentest" in rn or "appsec" in rn:
        return "security"
    if "perf" in rn or "bench" in rn or "profil" in rn:
        return "perf"
    if "devops" in rn or "infra" in rn or "release" in rn or re.search(r"\bsre\b", rn):
        return "devops"
    if "synth" in rn:
        return "synthesizer"
    if "critic" in rn or "a11y" in rn:
        return "critic"
    if "editor" in rn or "copywrit" in rn or "proofread" in rn:
        return "editor"
    if "coord" in rn or "orchestr" in rn:
        return "coordinator"
    if "lead" in rn or "supervis" in rn:
        return "lead"
    if "arch" in rn:
        return "architect"
    if "strat" in rn:
        return "strategist"
    if "plan" in rn or "roadmap" in rn or re.search(r"\bpm\b", rn):
        return "planner"
    if "analy" in rn or "metric" in rn or re.search(r"\bdata\b", rn):
        return "analyst"
    if "secretar" in rn or "scribe" in rn or "minute" in rn:
        return "secretary"
    if "chore" in rn or "janit" in rn or "hygien" in rn or "clean" in rn or "steward" in rn:
        return "chore"
    if "librar" in rn or "knowledge" in rn or "curat" in rn:
        return "librarian"
    if "research" in rn or "scout" in rn or "explor" in rn:
        return "researcher"
    if "brief" in rn:
        return "briefer"
    if "design" in rn or "visual" in rn or "ui" in rn or "ux" in rn or "css" in rn:
        return "designer"
    if "break" in rn or "fuzz" in rn or "red-team" in rn or "redteam" in rn or "adversar" in rn:
        return "breaker"
    if "audit" in rn or "fact_check" in rn or "fact-check" in rn:
        return "auditor"
    if "verif" in rn or "review" in rn or "test" in rn or "qa" in rn:
        return "verifier"
    if "doc" in rn or "readme" in rn or "writ" in rn:
        return "documenter"
    if "refin" in rn or "merg" in rn or "integrat" in rn:
        return "refinery"
    return "coder"


def _clean_preview(text: str, limit: int = 120) -> str:
    if not text:
        return ""
    s = _FENCED_CODE_RE.sub(" ", str(text))
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    joined = re.sub(r"\s+", " ", " ".join(lines)).strip()
    if len(joined) <= limit:
        return joined
    cut = joined[: max(1, limit - 1)].rsplit(" ", 1)[0]
    if len(cut) < limit // 2:
        cut = joined[: max(1, limit - 1)]
    return cut.rstrip(" ,;:") + "…"


def _split_goal_headline(goal: str) -> tuple[str, str]:
    cleaned = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not cleaned:
        return "", ""
    # Split first sentence cleanly
    m = re.match(r"^(.{12,140}?[.!?])(?:\s+|$)(.*)$", cleaned)
    if m:
        head = m.group(1).strip()
        tail = m.group(2).strip()
    else:
        head = cleaned
        tail = ""
    if len(head) > 96:
        short = head[:95].rsplit(" ", 1)[0]
        if len(short) < 40:
            short = head[:95]
        rest = head[len(short):].strip()
        head = short.rstrip(" ,;:") + "…"
        tail = f"{rest} {tail}".strip() if tail else rest
    if len(tail) > 240:
        tail = _clean_preview(tail, 240)
    return head, tail


_PROJECT_PREFIX_RE = re.compile(
    r"^(?:\[?WORK\s+PACKET\]?:?\s*)?(?:(?:Project\s+root|Repo(?:\s+root)?|Workspace|ENV|Working\s+dir(?:ectory)?)\s*:\s*\S+(?:\s*\([^)]*\))?[\s.—–:;-]*)+",
    re.IGNORECASE,
)
_LANE_PREFIX_RE = re.compile(r"(LANE\s+@[a-zA-Z0-9_.-]+\s*[—–:-]\s*.+)", re.IGNORECASE)


def _strip_project_boilerplate(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    cleaned = _PROJECT_PREFIX_RE.sub("", txt).strip()
    lane_m = _LANE_PREFIX_RE.search(cleaned or txt)
    if lane_m:
        return lane_m.group(1).strip()
    return cleaned or txt


def _clean_objective(raw: str, fallback: str = "") -> str:
    txt = _strip_project_boilerplate(str(raw or ""))
    if not txt:
        return fallback
    first_line = txt.splitlines()[0].strip()
    first_line = re.sub(r"^\[?WORK PACKET\]?:?\s*", "", first_line, flags=re.IGNORECASE)
    return _clean_preview(first_line, 90) or fallback


_DELIVERABLE_ARTIFACT_TYPES = frozenset({
    "verdict", "delta", "scope_digest", "context_pack",
    "image", "screenshot", "visual_diff", "file", "diff", "log", "report", "url", "data", "note",
})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_DIFF_EXTS = frozenset({".diff", ".patch"})


def _infer_attachment_kind(
    mime: str = "",
    raw_kind: str = "",
    name: str = "",
    uri: str = "",
    path: str = "",
) -> str:
    k = str(raw_kind or "").strip().lower()
    if k in ("image", "screenshot", "visual_diff", "media"):
        return "image"
    if k in ("diff", "patch"):
        return "diff"
    if k in ("url", "link"):
        return "url"
    if k in ("verdict", "evidence", "scope_digest", "context_pack"):
        return k
    m = str(mime or "").strip().lower()
    if m.startswith("image/") and "svg" not in m:
        return "image"
    if "diff" in m or "patch" in m:
        return "diff"
    for cand in (name, path, uri):
        c = str(cand or "").strip().lower().split("?", 1)[0].split("#", 1)[0]
        ext = os.path.splitext(c)[1] if c else ""
        if ext in _IMAGE_EXTS and m != "text/plain":
            return "image"
        if ext in _DIFF_EXTS:
            return "diff"
    if k in ("log", "report", "data", "note", "file", "delta"):
        return k
    if str(uri or "").startswith(("http://", "https://")):
        return "url"
    return "file"


def _slim_attachment_descriptor(raw_att: Any, *, fallback_id: int = 0) -> dict[str, Any] | None:
    if isinstance(raw_att, str):
        s = raw_att.strip()
        if not s:
            return None
        nm = os.path.basename(s) or s
        return {
            "artifact_id": int(fallback_id or 0),
            "kind": _infer_attachment_kind(name=nm, path=s),
            "name": nm[:128],
            "mime": "",
            "sha256": "",
            "bytes": 0,
            "path": s[:300],
            "uri": "",
            "caption": "",
        }
    if not isinstance(raw_att, dict):
        return None
    art_id = int(raw_att.get("artifact_id") or raw_att.get("id") or fallback_id or 0)
    mime = str(raw_att.get("mime") or raw_att.get("mime_type") or "")[:96].strip()
    sha = str(raw_att.get("sha256") or "")[:64].strip()
    path = str(raw_att.get("path") or raw_att.get("file_path") or "")[:300].strip()
    uri = str(raw_att.get("uri") or raw_att.get("url") or "")[:300].strip()
    name = str(raw_att.get("name") or raw_att.get("filename") or (os.path.basename(path) if path else "") or "")[:128].strip()
    raw_kind = str(raw_att.get("kind") or raw_att.get("type") or "")
    kind = _infer_attachment_kind(mime=mime, raw_kind=raw_kind, name=name, uri=uri, path=path)
    byte_sz = int(raw_att.get("bytes") or raw_att.get("byte_size") or raw_att.get("size") or 0)
    caption = _clean_preview(str(raw_att.get("caption") or raw_att.get("alt") or ""), 160)
    if not (art_id or sha or uri or path or name):
        return None
    return {
        "artifact_id": art_id,
        "kind": kind,
        "name": name or (f"artifact-{art_id}" if art_id else sha[:12]),
        "mime": mime,
        "sha256": sha,
        "bytes": byte_sz,
        "path": path,
        "uri": uri,
        "caption": caption,
    }


def _extract_dep_edges(raw_deps: Any) -> tuple[list[int], list[tuple[int, str]]]:
    """Parse list or dynamic dict ``depends_on_json`` into flat ids and ``(dep_step_id, edge_kind)``."""
    flat: list[int] = []
    edges: list[tuple[int, str]] = []
    seen_flat: set[int] = set()
    seen_edges: set[tuple[int, str]] = set()

    def _add(val: Any, kind: str) -> None:
        try:
            sid = int(val)
        except (TypeError, ValueError):
            return
        if sid <= 0:
            return
        if sid not in seen_flat:
            seen_flat.add(sid)
            flat.append(sid)
        ek = (sid, kind)
        if ek not in seen_edges:
            seen_edges.add(ek)
            edges.append(ek)

    if isinstance(raw_deps, list):
        for item in raw_deps:
            _add(item, "all")
    elif isinstance(raw_deps, dict):
        for key in ("all", "any", "on_fail"):
            vals = raw_deps.get(key)
            if isinstance(vals, list):
                for item in vals:
                    _add(item, key)
        quorum = raw_deps.get("quorum")
        if isinstance(quorum, dict) and isinstance(quorum.get("of"), list):
            for item in quorum["of"]:
                _add(item, "quorum")
    return flat, edges


_STATE_MODEL_LRU_MAX = 512
_STATE_MODEL_LRU_LOCK = threading.RLock()
_STATE_MODEL_LRU: OrderedDict[tuple[str, str], str] = OrderedDict()


def _session_models_and_activity_from_state_db(
    model_sessions: set[str],
    activity_sessions: set[str],
    bin_start_ts: float,
    bin_end_ts: float,
) -> tuple[dict[str, str], dict[str, list[float]]]:
    models_out: dict[str, str] = {}
    ts_out: dict[str, list[float]] = {}
    all_s = model_sessions | activity_sessions
    if not all_s:
        return models_out, ts_out
    state_path = _state_db_path()
    if not state_path.exists():
        return models_out, ts_out
    sp_key = str(state_path)
    missing_model_sessions: list[str] = []
    if model_sessions:
        with _STATE_MODEL_LRU_LOCK:
            for sid in sorted(s for s in model_sessions if s):
                cached = _STATE_MODEL_LRU.get((sp_key, sid))
                if cached:
                    _STATE_MODEL_LRU.move_to_end((sp_key, sid))
                    models_out[sid] = cached
                else:
                    missing_model_sessions.append(sid)
    need_activity = bool(activity_sessions and bin_end_ts > bin_start_ts)
    if not missing_model_sessions and not need_activity:
        return models_out, ts_out
    try:
        sconn = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
        sconn.execute("PRAGMA busy_timeout=5000")
        try:
            if missing_model_sessions:
                marks = ",".join("?" * len(missing_model_sessions))
                fetched_models: list[tuple[str, str]] = []
                for sid, model in sconn.execute(
                    f"SELECT id, model FROM sessions WHERE id IN ({marks})",
                    missing_model_sessions,
                ):
                    if model:
                        m_str = str(model)
                        s_str = str(sid)
                        models_out[s_str] = m_str
                        fetched_models.append((s_str, m_str))
                if fetched_models:
                    with _STATE_MODEL_LRU_LOCK:
                        for s_str, m_str in fetched_models:
                            k = (sp_key, s_str)
                            _STATE_MODEL_LRU[k] = m_str
                            _STATE_MODEL_LRU.move_to_end(k)
                            while len(_STATE_MODEL_LRU) > _STATE_MODEL_LRU_MAX:
                                _STATE_MODEL_LRU.popitem(last=False)
            if need_activity:
                a_list = sorted(s for s in activity_sessions if s)
                if a_list:
                    marks = ",".join("?" * len(a_list))
                    for sid, ts_val in sconn.execute(
                        f"SELECT session_id, timestamp FROM messages "
                        f"WHERE session_id IN ({marks}) AND timestamp>=? AND timestamp<=?",
                        (*a_list, float(bin_start_ts), float(bin_end_ts)),
                    ):
                        if ts_val is not None:
                            ts_out.setdefault(str(sid), []).append(float(ts_val))
        except sqlite3.OperationalError:
            pass
        finally:
            sconn.close()
    except Exception:
        pass
    return models_out, ts_out


_ROLE_TO_WORKSTREAM: dict[str, str] = {
    "verifier": "verification",
    "auditor": "verification",
    "breaker": "verification",
    "security": "verification",
    "critic": "verification",
    "documenter": "docs",
    "librarian": "docs",
    "secretary": "docs",
    "editor": "docs",
    "designer": "ui",
    "briefer": "research",
    "architect": "research",
    "strategist": "research",
    "researcher": "research",
    "planner": "research",
    "analyst": "research",
    "synthesizer": "research",
    "refinery": "integration",
    "chore": "integration",
    "devops": "integration",
    "perf": "integration",
}

_DEFAULT_WORKSTREAM_TITLES: dict[str, str] = {
    "research": "Research & Planning",
    "core": "Core & Logic",
    "ui": "UI & Design",
    "docs": "Docs & Knowledge",
    "verification": "Verification & QA",
    "integration": "Integration & Ops",
    "general": "General",
}

_WORKSTREAM_TAG_ALIASES: dict[str, str] = {
    "research": "research",
    "planning": "research",
    "spec": "research",
    "specs": "research",
    "discovery": "research",
    "architecture": "research",
    "analysis": "research",
    "core": "core",
    "logic": "core",
    "engine": "core",
    "storage": "core",
    "backend": "core",
    "ui": "ui",
    "design": "ui",
    "ux": "ui",
    "frontend": "ui",
    "visual": "ui",
    "visuals": "ui",
    "docs": "docs",
    "documentation": "docs",
    "knowledge": "docs",
    "writing": "docs",
    "verification": "verification",
    "qa": "verification",
    "test": "verification",
    "tests": "verification",
    "audit": "verification",
    "review": "verification",
    "integration": "integration",
    "ops": "integration",
    "devops": "integration",
    "chore": "integration",
    "cli": "integration",
    "api": "integration",
    "general": "general",
}

_NAME_TOKEN_WORKSTREAM: dict[str, str] = {
    "sim": "core",
    "physics": "core",
    "engine": "core",
    "core": "core",
    "logic": "core",
    "storage": "core",
    "store": "core",
    "db": "core",
    "sqlite": "core",
    "schema": "core",
    "backend": "core",
    "render": "ui",
    "renderer": "ui",
    "canvas": "ui",
    "ui": "ui",
    "ux": "ui",
    "frontend": "ui",
    "visual": "ui",
    "visuals": "ui",
    "layout": "ui",
    "theme": "ui",
    "wiring": "integration",
    "glue": "integration",
    "audio": "integration",
    "cli": "integration",
    "api": "integration",
    "hook": "integration",
    "hooks": "integration",
    "bridge": "integration",
    "ops": "integration",
    "deploy": "integration",
    "ci": "integration",
    "doc": "docs",
    "docs": "docs",
    "readme": "docs",
    "guide": "docs",
    "qa": "verification",
    "test": "verification",
    "tests": "verification",
    "verify": "verification",
    "audit": "verification",
    "review": "verification",
    "spec": "research",
    "plan": "research",
    "research": "research",
}


def _resolve_active_domain_pack(
    active_row: dict[str, Any] | None,
    root_scope: dict[str, Any] | None,
    goal_text: str,
) -> dict[str, Any]:
    ar = active_row or {}
    rs = root_scope or {}
    raw_pack_id = str(ar.get("domain_pack") or rs.get("domain_pack") or "").strip()
    dp_mod = _load_sibling_mod("domain_packs")
    if dp_mod is None:
        return {}
    try:
        if raw_pack_id and hasattr(dp_mod, "get_domain_pack"):
            pack = dp_mod.get_domain_pack(raw_pack_id)
            if isinstance(pack, dict) and pack:
                return pack
        if hasattr(dp_mod, "auto_detect_domain_pack"):
            pack = dp_mod.auto_detect_domain_pack(goal_text, domain_hint=raw_pack_id or None)
            if isinstance(pack, dict) and pack:
                return pack
    except Exception:
        pass
    return {}


def _domain_workstream_title(bucket_id: str, domain_pack: dict[str, Any] | None = None) -> str:
    """Resolve workstream bucket title using active ``domain_packs.py`` vocabulary when non-software."""
    if isinstance(domain_pack, dict) and str(domain_pack.get("id") or "software") != "software":
        vocab = domain_pack.get("ui_vocabulary")
        if isinstance(vocab, dict):
            if bucket_id == "verification" and vocab.get("checks"):
                return str(vocab["checks"])[:48]
            if bucket_id == "docs" and vocab.get("deliverables"):
                return str(vocab["deliverables"])[:48]
            if bucket_id == "core" and vocab.get("files"):
                return str(vocab["files"])[:48]
    return _DEFAULT_WORKSTREAM_TITLES.get(bucket_id, bucket_id.replace("-", " ").title())


def _normalize_explicit_workstream(tag: str, domain_pack: dict[str, Any] | None = None) -> tuple[str, str]:
    raw = str(tag or "").strip()
    if not raw:
        return "", ""
    low = raw.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", low).strip("-") or "custom"
    canonical = _WORKSTREAM_TAG_ALIASES.get(low) or _WORKSTREAM_TAG_ALIASES.get(slug)
    if canonical:
        return canonical, _domain_workstream_title(canonical, domain_pack)
    return slug, raw


def _classify_workstream(step: dict[str, Any], domain_pack: dict[str, Any] | None = None) -> tuple[str, str]:
    """Classify a step into a workstream strictly via explicit tag, role profile, or DomainPack vocabulary."""
    wp = step.get("work_packet") if isinstance(step.get("work_packet"), dict) else {}
    for raw_tag in (
        step.get("workstream"),
        step.get("domain"),
        step.get("group"),
        wp.get("workstream"),
        wp.get("domain"),
        wp.get("group"),
    ):
        if raw_tag:
            bid, btitle = _normalize_explicit_workstream(str(raw_tag), domain_pack=domain_pack)
            if bid:
                return bid, btitle

    prof = str(step.get("role_profile") or "").strip().lower()
    if prof in _ROLE_TO_WORKSTREAM:
        bid = _ROLE_TO_WORKSTREAM[prof]
        return bid, _domain_workstream_title(bid, domain_pack)

    name_tokens = [tok for tok in re.split(r"[^a-z0-9]+", str(step.get("name") or "").lower()) if tok]
    for tok in name_tokens:
        if tok in _NAME_TOKEN_WORKSTREAM:
            bid = _NAME_TOKEN_WORKSTREAM[tok]
            return bid, _domain_workstream_title(bid, domain_pack)

    if isinstance(domain_pack, dict):
        recommended = {str(r).strip().lower() for r in (domain_pack.get("recommended_roles") or ())}
        if prof and prof in recommended:
            return "core", _domain_workstream_title("core", domain_pack)

    if prof in ("coder", "debugger"):
        return "core", _domain_workstream_title("core", domain_pack)
    return "general", _domain_workstream_title("general", domain_pack)


def _step_is_superseded(step: dict[str, Any]) -> bool:
    if step.get("superseded"):
        return True
    wp = step.get("work_packet")
    if not isinstance(wp, dict):
        raw_wp = step.get("work_packet_json")
        wp = _json_load(raw_wp, {}) if raw_wp else {}
    return bool(isinstance(wp, dict) and wp.get("superseded_by"))


_SCOPE_CANCEL_SUMMARY_RE = re.compile(
    r"\b(?:cancel(?:led|ed)?|halted|aborted|user halted|stopped by user|killed)\b",
    re.IGNORECASE,
)
_EVIDENCE_SLUG_RE = re.compile(r"^(?:evidence|check|verdict|auto)[-_:/][0-9a-f]{4,}$", re.IGNORECASE)
_SHELL_CD_PREFIX_RE = re.compile(
    r"^(?:(?:cd|set-location|pushd)\s+(?:\"[^\"]+\"|'[^']+'|[^&;\n]+?)\s*(?:&&|;)\s*)+",
    re.IGNORECASE,
)


def _is_scope_cancelled(scope_row: dict[str, Any] | None) -> bool:
    """Return True when a scope was explicitly cancelled/halted rather than completed."""
    if not isinstance(scope_row, dict):
        return False
    cb = str(scope_row.get("closed_by") or "").strip().lower()
    if cb in ("cancelled", "canceled", "user_cancel", "aborted"):
        return True
    is_closed = str(scope_row.get("state") or "").strip().lower() == "closed" or scope_row.get("closed_ts") is not None
    if is_closed and _SCOPE_CANCEL_SUMMARY_RE.search(str(scope_row.get("summary") or "")):
        return True
    return False


_ORCH_ROLE_PROFILES = frozenset({"coordinator", "lead"})


def _is_orch_skipped_step(step_row: dict[str, Any], scope_cancelled: bool) -> bool:
    """True for retired coordinator/lead orchestration steps inside non-cancelled scopes."""
    if scope_cancelled:
        return False
    rp = str(step_row.get("role_profile") or "").strip().lower()
    st = str(step_row.get("status") or step_row.get("raw_status") or "").strip().lower()
    return rp in _ORCH_ROLE_PROFILES and st in ("skipped", "cancelled", "canceled")


def _step_counts_honest(
    step_rows: list[dict[str, Any]],
    *,
    scope_cancelled: bool = False,
) -> tuple[int, int, int]:
    """Return ``(done_count, cancelled_count, total_count)`` counting only true ``done`` steps."""
    done_n = sum(1 for x in step_rows if str(x.get("status") or "").lower() == "done")
    cancelled_n = sum(
        1
        for x in step_rows
        if str(x.get("status") or "").lower() in ("skipped", "cancelled", "canceled")
        and not _step_is_superseded(x)
        and not _is_orch_skipped_step(x, scope_cancelled)
    )
    live_n = sum(
        1
        for x in step_rows
        if not _step_is_superseded(x) and not _is_orch_skipped_step(x, scope_cancelled)
    )
    return done_n, cancelled_n, (live_n if live_n > 0 else len(step_rows))


def _extract_check_command(meta_dict: dict[str, Any], body_prefix: str) -> str:
    """Extract clean shell command from check metadata or ``$ <cmd>`` body header."""
    cmd = str(meta_dict.get("cmd") or meta_dict.get("command") or "").strip()
    if cmd:
        return re.sub(r"\s+", " ", cmd)[:400]
    for ln in str(body_prefix or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith("$ "):
            return re.sub(r"\s+", " ", s[2:].strip())[:400]
        break
    return ""


def _humanize_check_name(art_name: str, cmd: str, stype: str) -> str:
    """Replace raw ``evidence:<hex>`` machine slugs with a clean human-readable command label."""
    raw = str(art_name or "").strip()
    is_slug = not raw or raw.lower().startswith("evidence:") or bool(_EVIDENCE_SLUG_RE.match(raw))
    if not is_slug:
        return raw
    c = str(cmd or "").strip()
    if c:
        stripped = _SHELL_CD_PREFIX_RE.sub("", c).strip() or c
        return _clean_preview(stripped, 88)
    return "Verdict" if stype == "verdict" else "Verification check"


def _step_is_frozen(step: dict[str, Any]) -> bool:
    if _step_is_superseded(step):
        return False
    esc = step.get("escalation")
    if esc is None and step.get("escalation_json"):
        esc = _json_load(step.get("escalation_json"), None)
    if isinstance(esc, dict) and esc.get("frozen") and str(step.get("status") or "").lower() not in ("done", "skipped"):
        return True
    sub = step.get("sub_progress")
    if isinstance(sub, dict) and sub.get("frozen"):
        return True
    return False


def _summarize_ws_state(
    ws_steps: list[dict[str, Any]],
    ws_members: list[dict[str, Any]] | None = None,
) -> tuple[str, bool, int]:
    """Compute honest live-first ``(state, has_issues, issue_count)`` for one workstream."""
    live_mems = [
        m for m in (ws_members or ())
        if isinstance(m, dict) and str(m.get("group") or "") not in ("retired", "settled")
    ]
    has_active_member = any(str(m.get("state") or "").lower() in ("active", "spawning") for m in live_mems)
    has_waiting_member = any(str(m.get("state") or "").lower() in ("waiting", "idle", "sleeping") for m in live_mems)

    live_steps = [s for s in (ws_steps or ()) if not _step_is_superseded(s)]
    issue_step_assignees: set[str] = set()
    issue_step_cnt = 0
    truly_blocked = False
    for s in live_steps:
        raw_st = str(s.get("status") or "pending").lower()
        is_froz = _step_is_frozen(s)
        if raw_st in ("failed", "blocked") or is_froz:
            issue_step_cnt += 1
            asg = str(s.get("assignee") or s.get("child_session") or "")
            if asg:
                issue_step_assignees.add(asg)
            att = int(s.get("attempt") or 1)
            max_att = int(s.get("max_attempts") or 2)
            if raw_st == "blocked" or is_froz or att >= max_att:
                truly_blocked = True

    extra_err_mems = sum(
        1
        for m in live_mems
        if (str(m.get("state") or "").lower() == "error" or str(m.get("display_state") or "") == "waiting_escalation")
        and str(m.get("session") or "") not in issue_step_assignees
    )
    issue_count = issue_step_cnt + extra_err_mems
    has_issues = issue_count > 0

    if not ws_steps and not live_mems:
        return "queued", False, 0

    mapped = [_step_to_overview_state(s) for s in live_steps]
    any_step_raw_active = any(str(s.get("status") or "").lower() == "active" for s in live_steps)

    # Honest live-first precedence: active > review > blocked > waiting > cancelled > done > queued
    if has_active_member or "active" in mapped or (ws_members is not None and any_step_raw_active):
        return "active", has_issues, issue_count
    if "review" in mapped:
        return "review", has_issues, issue_count
    if truly_blocked or "blocked" in mapped or extra_err_mems > 0:
        return "blocked", has_issues, issue_count
    if "waiting" in mapped or has_waiting_member:
        return "waiting", has_issues, issue_count
    if live_steps and any(st == "cancelled" for st in mapped) and all(st in ("done", "cancelled") for st in mapped):
        return "cancelled", has_issues, issue_count
    if not live_steps or all(st == "done" for st in mapped):
        return "done", has_issues, issue_count
    return "queued", has_issues, issue_count


def _aggregate_ws_state(
    ws_steps: list[dict[str, Any]],
    ws_members: list[dict[str, Any]] | None = None,
) -> str:
    return _summarize_ws_state(ws_steps, ws_members)[0]


def _scope_cost_map(
    conn: Any,
    scope_rows: list[dict[str, Any]],
    root_swarm_id: str = "",
) -> dict[str, float]:
    """Best-effort read-only cost lookup per scope_id from live telemetry and state.db."""
    costs: dict[str, float] = {s["scope_id"]: 0.0 for s in scope_rows}
    if not scope_rows:
        return costs

    rid = str(root_swarm_id or "").strip() or next(
        (str(s.get("root_swarm_id") or s.get("scope_id") or "") for s in scope_rows if s.get("root_swarm_id") or s.get("scope_id")),
        "",
    )
    for live in _live_telemetry_payloads(rid):
        scopes_live = live.get("scopes") if isinstance(live.get("scopes"), dict) else live
        for sid in list(costs):
            entry = scopes_live.get(sid)
            if isinstance(entry, dict):
                val = float(entry.get("cost_usd") or entry.get("estimated_cost_usd") or entry.get("cost") or 0.0)
                costs[sid] = max(costs[sid], val)

    state_path = _state_db_path()
    if not state_path.exists():
        return costs

    scope_ids = [s["scope_id"] for s in scope_rows]
    marks = ",".join("?" * len(scope_ids))
    sessions_by_scope: dict[str, set[str]] = {sid: set() for sid in scope_ids}
    all_sessions: set[str] = set()
    for r in conn.execute(
        f"SELECT scope_id, child_session FROM roster WHERE scope_id IN ({marks})",
        scope_ids,
    ):
        sid = str(r[0])
        cs = str(r[1] or "")
        if cs:
            sessions_by_scope.setdefault(sid, set()).add(cs)
            all_sessions.add(cs)

    if not all_sessions:
        return costs

    try:
        sconn = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
        sconn.execute("PRAGMA busy_timeout=5000")
        try:
            s_list = sorted(all_sessions)
            s_marks = ",".join("?" * len(s_list))
            session_costs: dict[str, float] = {}
            for sess_id, cost_val in sconn.execute(
                f"SELECT session_id, COALESCE(SUM(estimated_cost_usd),0.0) "
                f"FROM session_model_usage WHERE session_id IN ({s_marks}) GROUP BY session_id",
                s_list,
            ):
                session_costs[str(sess_id)] = float(cost_val or 0.0)
            for sid, sess_set in sessions_by_scope.items():
                db_cost = sum(session_costs.get(cs, 0.0) for cs in sess_set)
                # Prefer max of DB and live to avoid double counting while catching active sessions
                costs[sid] = round(max(costs.get(sid, 0.0), db_cost), 4)
        finally:
            sconn.close()
    except Exception:
        pass
    return costs


def _step_to_overview_state(step: dict[str, Any], has_evidence: bool = False) -> str:
    if _step_is_superseded(step):
        return "done"
    raw = str(step.get("status") or "pending").lower()
    if raw == "done":
        return "done"
    if raw in ("skipped", "cancelled", "canceled"):
        return "cancelled"
    if raw == "blocked" or _step_is_frozen(step):
        return "blocked"
    if raw == "failed":
        att = int(step.get("attempt") or 1)
        max_att = int(step.get("max_attempts") or 2)
        if att >= max_att:
            return "blocked"
        esc = step.get("escalation")
        if esc is None and step.get("escalation_json"):
            esc = _json_load(step.get("escalation_json"), None)
        if isinstance(esc, dict) and str(esc.get("state") or "").lower() == "open" and str(esc.get("audience") or "").lower() == "human":
            return "blocked"
        return "waiting"
    if raw == "waiting":
        esc = step.get("escalation")
        if esc is None and step.get("escalation_json"):
            esc = _json_load(step.get("escalation_json"), None)
        has_open_esc = isinstance(esc, dict) and str(esc.get("state") or "").lower() == "open"
        if step.get("requires_verdict") and not has_open_esc:
            return "review"
        return "waiting"
    if raw == "active":
        profile = str(step.get("role_profile") or "").lower()
        if profile == "verifier" or (step.get("requires_verdict") and has_evidence):
            return "review"
        return "active"
    return "queued"


def _scrub_sealed_reviewer_text(text: str, handles: set[str], session_ids: set[str]) -> str:
    """Scrub @handle, bare reviewer_name, and session/tip IDs belonging to a blinded reviewer."""
    s = str(text or "")
    if not s:
        return s
    for raw_h in sorted((h.strip().lstrip("@") for h in handles if h and h.strip().lstrip("@")), key=len, reverse=True):
        s = re.sub(rf"@{re.escape(raw_h)}(?![A-Za-z0-9_.-])", "[blinded]", s, flags=re.IGNORECASE)
        if len(raw_h) >= 3:
            s = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(raw_h)}(?![A-Za-z0-9_.-])", "[blinded]", s, flags=re.IGNORECASE)
    for raw_sid in sorted((sid.strip() for sid in session_ids if sid and len(sid.strip()) >= 3), key=len, reverse=True):
        s = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(raw_sid)}(?![A-Za-z0-9_.-])", "[blinded]", s)
    return s


def _redact_sealed_review_data(
    raw_votes: list[Any],
    raw_crs: list[Any],
    *,
    is_sealed: bool,
    viewer_aliases: set[str],
    review_author_session: str = "",
    session_aliases_map: dict[str, set[str]] | None = None,
    session_handles_map: dict[str, set[str]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Enforce sealed-bid blinding on review votes and change requests while open."""
    if not is_sealed:
        return (
            [dict(v) for v in raw_votes if isinstance(v, dict)],
            [dict(c) for c in raw_crs if isinstance(c, dict)],
        )
    s_map = session_aliases_map or {}
    h_map = session_handles_map or {}
    visible_votes = [
        dict(v)
        for v in raw_votes
        if isinstance(v, dict)
        and (
            str(v.get("reviewer_session") or "") in viewer_aliases
            or bool(s_map.get(str(v.get("reviewer_session") or "").strip(), set()) & viewer_aliases)
        )
    ]
    visible_crs: list[dict[str, Any]] = []
    for c in raw_crs:
        if not isinstance(c, dict):
            continue
        cc = dict(c)
        cr_sess = str(cc.get("reviewer_session") or "").strip()
        cr_aliases = set(s_map.get(cr_sess, set()))
        if cr_sess:
            cr_aliases.add(cr_sess)
        if cr_sess and (cr_sess in viewer_aliases or bool(cr_aliases & viewer_aliases)):
            visible_crs.append(cc)
            continue
        raw_name = str(cc.get("reviewer_name") or "").strip()
        handles: set[str] = {raw_name} if raw_name else set()
        handles.update(h_map.get(cr_sess, set()))
        sessions: set[str] = set(cr_aliases)
        for nk in ("reviewer_label", "reviewer", "author_name", "author_label", "by"):
            if cc.get(nk):
                handles.add(str(cc[nk]))
        if cc.get("author_session"):
            sessions.add(str(cc["author_session"]))
        cc["reviewer_session"] = ""
        cc["reviewer_name"] = "blinded"
        if "author_session" in cc:
            cc["author_session"] = ""
        for nk in ("reviewer_label", "reviewer", "author_name", "author_label", "by"):
            if nk in cc:
                cc[nk] = "blinded"
        if "resolved_by" in cc:
            rb = str(cc.get("resolved_by") or "").strip()
            cc["resolved_by"] = rb if (rb and rb == review_author_session and rb not in sessions) else ""
        for tf in ("summary", "resolution"):
            if tf in cc and isinstance(cc[tf], str):
                cc[tf] = _scrub_sealed_reviewer_text(cc[tf], handles, sessions)
        if isinstance(cc.get("anchor"), dict):
            cc["anchor"] = {
                ak: (_scrub_sealed_reviewer_text(av, handles, sessions) if isinstance(av, str) else av)
                for ak, av in cc["anchor"].items()
            }
        raw_findings = cc.get("findings")
        if isinstance(raw_findings, list):
            clean_findings: list[Any] = []
            for f in raw_findings:
                if isinstance(f, str):
                    clean_findings.append(_scrub_sealed_reviewer_text(f, handles, sessions))
                elif isinstance(f, dict):
                    fd = dict(f)
                    fd_sess = str(fd.get("reviewer_session") or "").strip()
                    if "reviewer_session" in fd and (not fd_sess or fd_sess not in viewer_aliases):
                        fd["reviewer_session"] = ""
                        if "reviewer_name" in fd:
                            fd["reviewer_name"] = "blinded"
                    for nk in ("author", "author_name", "reviewer_label", "reviewer"):
                        if nk in fd:
                            fd[nk] = "blinded"
                    for tf in ("summary", "text", "note", "body", "message", "target", "resolution"):
                        if tf in fd and isinstance(fd[tf], str):
                            fd[tf] = _scrub_sealed_reviewer_text(fd[tf], handles, sessions)
                    clean_findings.append(fd)
                else:
                    clean_findings.append(f)
            cc["findings"] = clean_findings
        visible_crs.append(cc)
    return visible_votes, visible_crs


def _normalize_thread_state(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if s in ("done", "closed", "completed"):
        return "done"
    if s in ("skipped", "cancelled", "canceled"):
        return "cancelled"
    if s in ("blocked", "failed", "frozen", "error"):
        return "blocked"
    if s in ("waiting", "paused", "idle", "sleeping", "waiting_escalation"):
        return "waiting"
    if s in ("review", "verifying"):
        return "review"
    if s in ("active", "running", "in_progress"):
        return "active"
    return "queued"


def _scope_label(row: dict[str, Any], step_names_by_id: dict[int, str]) -> str:
    pstep = row.get("parent_step_id")
    if pstep and int(pstep) in step_names_by_id:
        return step_names_by_id[int(pstep)]
    scope_id = str(row.get("scope_id") or "").strip()
    path = str(row.get("scope_path") or "").strip("/")
    if path:
        last_seg = path.split("/")[-1]
        if (
            last_seg
            and last_seg != scope_id
            and not _RAW_ID_RE.match(last_seg)
            and not re.match(r"^sw-[a-z0-9:_-]+$", last_seg, re.IGNORECASE)
        ):
            return last_seg
    if int(row.get("depth") or 0) == 0:
        return "Primary"
    va = row.get("vision_anchor") if isinstance(row.get("vision_anchor"), dict) else _json_load(row.get("vision_anchor_json"), {})
    pl = row.get("plan") if isinstance(row.get("plan"), dict) else _json_load(row.get("plan_json"), {})
    va = va if isinstance(va, dict) else {}
    pl = pl if isinstance(pl, dict) else {}
    goal_raw = str(va.get("goal") or va.get("objective") or pl.get("goal") or pl.get("objective") or row.get("summary") or "").strip()
    if goal_raw:
        head, _ = _split_goal_headline(goal_raw)
        if head:
            return _clean_preview(head, 48)
    return "Sub-swarm"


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
    scope_cols = _table_columns(conn, "scopes")
    wd_muted_col = "watchdog_muted" if "watchdog_muted" in scope_cols else "0 AS watchdog_muted"
    dom_prof_col = "domain_profile" if "domain_profile" in scope_cols else "'auto' AS domain_profile"
    scope_sql_rows = conn.execute(
        f"SELECT scope_id, root_swarm_id, parent_scope_id, parent_step_id, scope_path, "
        f"depth, owner_session, tier, vision_anchor_json, plan_json, loop_spec_json, "
        f"max_members, state, created_ts, closed_ts, closed_by, summary, {wd_muted_col}, {dom_prof_col} "
        f"FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC, scope_id ASC",
        (root_swarm_id,),
    ).fetchall()
    if not scope_sql_rows:
        return no_room(viewer)

    all_scope_ids = [str(r["scope_id"]) for r in scope_sql_rows]
    marks = ",".join("?" * len(all_scope_ids))

    # Fetch all steps across the root tree once for sub-progress + tree labels + supersession resolution
    step_cols = _table_columns(conn, "steps")
    rg_col = "race_group" if "race_group" in step_cols else "'' AS race_group"
    all_steps_rows = conn.execute(
        f"SELECT step_id, scope_id, name, role_profile, kind, status, attempt, max_attempts, "
        f"depends_on_json, work_packet_json, requires_verdict, evidence_cmd, git_base_sha, "
        f"child_session, subagent_id, lane_key, started_ts, ended_ts, escalation_json, {rg_col} "
        f"FROM steps WHERE scope_id IN ({marks}) ORDER BY step_id ASC",
        all_scope_ids,
    ).fetchall()

    steps_by_scope: dict[str, list[dict[str, Any]]] = {sid: [] for sid in all_scope_ids}
    step_by_id: dict[int, dict[str, Any]] = {}
    step_names_by_id: dict[int, str] = {}
    all_steps_dicts: list[dict[str, Any]] = []
    for sr in all_steps_rows:
        d = dict(sr)
        wp = _json_load(d.get("work_packet_json"), {})
        d["work_packet"] = wp if isinstance(wp, dict) else {}
        all_steps_dicts.append(d)
        steps_by_scope.setdefault(str(d["scope_id"]), []).append(d)
        sid_int = int(d["step_id"])
        step_by_id[sid_int] = d
        step_names_by_id[sid_int] = str(d.get("name") or f"step-{sid_int}")

    # Resolve explicit + pre-v11 historical lane supersession & won race-group losers
    non_failed_by_scope: dict[str, list[dict[str, Any]]] = {}
    won_race_by_scope: dict[tuple[str, str], int] = {}
    for d in all_steps_dicts:
        st_l = str(d.get("status") or "").lower()
        if st_l in ("pending", "active", "waiting", "done"):
            non_failed_by_scope.setdefault(str(d["scope_id"]), []).append(d)
        rg_k = str(d.get("race_group") or "").strip().lower()
        if rg_k and st_l == "done":
            won_race_by_scope.setdefault((str(d["scope_id"]), rg_k), int(d["step_id"]))
    for d in all_steps_dicts:
        sup_id = int(d["work_packet"].get("superseded_by") or 0)
        d_st_l = str(d.get("status") or "").lower()
        if not sup_id and d_st_l == "skipped":
            rg_k = str(d.get("race_group") or "").strip().lower()
            if rg_k:
                win_id = won_race_by_scope.get((str(d["scope_id"]), rg_k), 0)
                if win_id and win_id != int(d["step_id"]):
                    sup_id = win_id
        if not sup_id and d_st_l in ("failed", "blocked"):
            sid_int = int(d["step_id"])
            sc_id = str(d["scope_id"])
            d_lk = str(d.get("lane_key") or "").strip().lower()
            d_cs = str(d.get("child_session") or "").strip()
            d_nm = str(d.get("name") or "").strip().lower()
            d_rp = str(d.get("role_profile") or "").strip().lower()
            for cand in non_failed_by_scope.get(sc_id, ()):
                c_id = int(cand["step_id"])
                if c_id <= sid_int:
                    continue
                c_lk = str(cand.get("lane_key") or "").strip().lower()
                c_cs = str(cand.get("child_session") or "").strip()
                c_nm = str(cand.get("name") or "").strip().lower()
                c_rp = str(cand.get("role_profile") or "").strip().lower()
                if (d_lk and c_lk == d_lk) or (d_cs and c_cs == d_cs and d_nm == c_nm) or (d_nm and c_nm == d_nm and d_rp == c_rp):
                    sup_id = c_id
                    break
        d["superseded"] = sup_id > 0
        d["superseded_by"] = sup_id if sup_id > 0 else None

    raw_scopes: list[dict[str, Any]] = []
    scope_map: dict[str, dict[str, Any]] = {}
    root_scope: dict[str, Any] | None = None
    for r in scope_sql_rows:
        d = dict(r)
        d["vision_anchor"] = _json_load(d.get("vision_anchor_json"), {})
        d["plan"] = _json_load(d.get("plan_json"), {})
        d["loop_spec"] = _json_load(d.get("loop_spec_json"), {})
        d["label"] = _scope_label(d, step_names_by_id)
        raw_scopes.append(d)
        scope_map[str(d["scope_id"])] = d
        if root_scope is None or int(d.get("depth") or 0) == 0 or str(d["scope_id"]) == root_swarm_id:
            if int(d.get("depth") or 0) == 0 or root_scope is None:
                root_scope = d
    assert root_scope is not None

    scope_costs = _scope_cost_map(conn, raw_scopes, root_swarm_id=root_swarm_id)

    # Recursive cost helper per scope subtree
    children_by_parent: dict[str, list[str]] = {}
    child_scope_by_parent_step: dict[int, dict[str, Any]] = {}
    for sc in raw_scopes:
        psid = sc.get("parent_scope_id")
        if psid:
            children_by_parent.setdefault(str(psid), []).append(str(sc["scope_id"]))
        pstep = sc.get("parent_step_id")
        if pstep is not None:
            child_scope_by_parent_step[int(pstep)] = sc

    def _subtree_cost(sid: str) -> float:
        total = float(scope_costs.get(sid, 0.0))
        for cid in children_by_parent.get(sid, []):
            total += _subtree_cost(cid)
        return round(total, 4)

    # Fetch per-scope counts across the whole root tree for scopes_tree & tree_counts
    roster_counts_by_scope: dict[str, tuple[int, int]] = {}
    for rc_row in conn.execute(
        f"SELECT scope_id, COUNT(*), COALESCE(SUM(CASE WHEN state IN ('active','spawning') THEN 1 ELSE 0 END), 0) "
        f"FROM roster WHERE scope_id IN ({marks}) GROUP BY scope_id",
        all_scope_ids,
    ):
        roster_counts_by_scope[str(rc_row[0])] = (int(rc_row[1] or 0), int(rc_row[2] or 0))

    msg_counts_by_scope: dict[str, int] = {}
    for mc_row in conn.execute(
        f"SELECT scope_id, COUNT(*) FROM messages WHERE scope_id IN ({marks}) GROUP BY scope_id",
        all_scope_ids,
    ):
        msg_counts_by_scope[str(mc_row[0])] = int(mc_row[1] or 0)

    claim_counts_by_scope: dict[str, int] = {}
    for cc_row in conn.execute(
        f"SELECT scope_id, COUNT(*) FROM claims WHERE scope_id IN ({marks}) AND expires_ts>? GROUP BY scope_id",
        (*all_scope_ids, now),
    ):
        claim_counts_by_scope[str(cc_row[0])] = int(cc_row[1] or 0)

    artifact_counts_by_scope: dict[str, int] = {}
    for ac_row in conn.execute(
        f"SELECT scope_id, COUNT(*) FROM artifacts WHERE scope_id IN ({marks}) GROUP BY scope_id",
        all_scope_ids,
    ):
        artifact_counts_by_scope[str(ac_row[0])] = int(ac_row[1] or 0)

    scopes_tree: list[dict[str, Any]] = []
    for sc in raw_scopes:
        sid = str(sc["scope_id"])
        sc_steps = steps_by_scope.get(sid, [])
        pstep = sc.get("parent_step_id")
        parent_step = step_by_id.get(int(pstep)) if pstep is not None else None
        m_cnt, a_cnt = roster_counts_by_scope.get(sid, (0, 0))
        scopes_tree.append(
            {
                "scope_id": sid,
                "root_swarm_id": str(sc["root_swarm_id"]),
                "parent_scope_id": sc.get("parent_scope_id"),
                "parent_step_id": sc.get("parent_step_id"),
                "scope_path": sc.get("scope_path") or "",
                "label": sc["label"],
                "depth": int(sc.get("depth") or 0),
                "owner_session": sc.get("owner_session") or "",
                "tier": sc.get("tier") or "B",
                "state": sc.get("state") or "open",
                "max_members": int(sc.get("max_members") or 0),
                "created_ts": sc.get("created_ts"),
                "closed_ts": sc.get("closed_ts"),
                "closed_by": sc.get("closed_by"),
                "summary": sc.get("summary") or "",
                "watchdog_muted": bool(sc.get("watchdog_muted")),
                "domain_profile": str(sc.get("domain_profile") or "auto"),
                "attempt": int(parent_step["attempt"]) if parent_step else 1,
                "max_attempts": int(parent_step["max_attempts"]) if parent_step else int((sc["loop_spec"] or {}).get("max_attempts") or 1),
                "cost_usd": _subtree_cost(sid),
                "children": children_by_parent.get(sid, []),
                "member_count": m_cnt,
                "active_count": a_cnt,
                "step_count": len(sc_steps),
                "message_count": msg_counts_by_scope.get(sid, 0),
                "claim_count": claim_counts_by_scope.get(sid, 0),
                "artifact_count": artifact_counts_by_scope.get(sid, 0),
                "step_counts": {
                    "total": _step_counts_honest(sc_steps, scope_cancelled=_is_scope_cancelled(sc))[2],
                    "done": _step_counts_honest(sc_steps, scope_cancelled=_is_scope_cancelled(sc))[0],
                    "cancelled": _step_counts_honest(sc_steps, scope_cancelled=_is_scope_cancelled(sc))[1],
                    "active": sum(1 for x in sc_steps if x["status"] == "active"),
                    "waiting": sum(1 for x in sc_steps if x["status"] == "waiting"),
                    "failed": sum(1 for x in sc_steps if x["status"] in ("failed", "blocked") and not x.get("superseded")),
                },
                "scope_cancelled": _is_scope_cancelled(sc),
            }
        )

    tree_counts = {
        "scopes": len(scopes_tree),
        "members": sum(s["member_count"] for s in scopes_tree),
        "active": sum(s["active_count"] for s in scopes_tree),
        "pending": sum(1 for x in all_steps_rows if x["status"] == "pending"),
        "steps": len(all_steps_rows),
        "messages": sum(s["message_count"] for s in scopes_tree),
        "claims": sum(s["claim_count"] for s in scopes_tree),
        "artifacts": sum(s["artifact_count"] for s in scopes_tree),
    }

    req_scope = (scope_id or "").strip()
    is_all_scopes = req_scope.lower() == "all"
    active_row = scope_map.get(req_scope) if (not is_all_scopes and req_scope and req_scope in scope_map) else root_scope
    active_scope_id = "all" if is_all_scopes else str(active_row["scope_id"])
    target_scope_ids = list(all_scope_ids) if is_all_scopes else [active_scope_id]
    target_marks = ",".join("?" * len(target_scope_ids))

    # Build breadcrumbs from root down to active_row
    breadcrumbs: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = active_row
    seen_crumbs: set[str] = set()
    while cur is not None and str(cur["scope_id"]) not in seen_crumbs:
        seen_crumbs.add(str(cur["scope_id"]))
        pstep = cur.get("parent_step_id")
        parent_step = step_by_id.get(int(pstep)) if pstep is not None else None
        breadcrumbs.append(
            {
                "scope_id": str(cur["scope_id"]),
                "label": cur["label"],
                "depth": int(cur.get("depth") or 0),
                "tier": cur.get("tier") or "B",
                "state": cur.get("state") or "open",
                "attempt": int(parent_step["attempt"]) if parent_step else 1,
                "max_attempts": int(parent_step["max_attempts"]) if parent_step else int((cur["loop_spec"] or {}).get("max_attempts") or 1),
            }
        )
        psid = cur.get("parent_scope_id")
        cur = scope_map.get(str(psid)) if psid else None
    breadcrumbs.reverse()

    root_cancelled = _is_scope_cancelled(root_scope)
    scope_cancelled = _is_scope_cancelled(active_row) or (is_all_scopes and root_cancelled)

    active_scope = {
        "scope_id": active_scope_id,
        "root_swarm_id": str(active_row["root_swarm_id"]),
        "parent_scope_id": None if is_all_scopes else active_row.get("parent_scope_id"),
        "parent_step_id": None if is_all_scopes else active_row.get("parent_step_id"),
        "scope_path": "/" if is_all_scopes else (active_row.get("scope_path") or ""),
        "label": "All Scopes" if is_all_scopes else active_row["label"],
        "depth": 0 if is_all_scopes else int(active_row.get("depth") or 0),
        "owner_session": active_row.get("owner_session") or "",
        "tier": active_row.get("tier") or "B",
        "state": active_row.get("state") or "open",
        "scope_cancelled": scope_cancelled,
        "vision_anchor": active_row["vision_anchor"],
        "plan": active_row["plan"],
        "loop_spec": active_row["loop_spec"],
        "max_members": int(active_row.get("max_members") or 0),
        "created_ts": active_row.get("created_ts"),
        "closed_ts": active_row.get("closed_ts"),
        "closed_by": active_row.get("closed_by"),
        "summary": active_row.get("summary") or "",
        "watchdog_muted": bool(active_row.get("watchdog_muted")),
        "domain_profile": str(active_row.get("domain_profile") or "auto"),
        "cost_usd": _subtree_cost(str(root_scope["scope_id"]) if is_all_scopes else active_scope_id),
        "breadcrumbs": breadcrumbs,
    }

    # Build universal human name resolution across scopes, roster, and steps
    has_distinct_coord = any(int(sc.get("depth") or 0) > 0 for sc in raw_scopes) or any(
        str(rr["role_profile"] or "").strip().lower() in ("coordinator",)
        for rr in conn.execute(
            f"SELECT role_profile FROM roster WHERE scope_id IN ({marks})",
            all_scope_ids,
        )
    )
    raw_root_owner = str(root_scope.get("owner_session") or "").strip()
    root_label = "primary"

    role_label_by_session: dict[str, str] = {}
    role_profile_by_session: dict[str, str] = {}
    tip_to_canonical: dict[str, str] = {}
    roster_cols = _table_columns(conn, "roster")
    tip_col = "tip_session_id" if "tip_session_id" in roster_cols else "'' AS tip_session_id"
    wake_col = "wake_count" if "wake_count" in roster_cols else "0 AS wake_count"
    turn_end_col = "last_turn_end_ts" if "last_turn_end_ts" in roster_cols else "NULL AS last_turn_end_ts"
    root_par_col = "root_parent_session_id" if "root_parent_session_id" in roster_cols else "'' AS root_parent_session_id"
    owner_pid_col = "owner_pid" if "owner_pid" in roster_cols else "0 AS owner_pid"
    boot_epoch_col = "boot_epoch_id" if "boot_epoch_id" in roster_cols else "'' AS boot_epoch_id"
    orphaned_col = "orphaned" if "orphaned" in roster_cols else "0 AS orphaned"
    all_roster_rows = conn.execute(
        f"SELECT scope_id, child_session, subagent_id, role_name, role_profile, parent_session, "
        f"model, provider, worktree_path, ephemeral, state, channels, started_ts, last_seen_ts, stopped_ts, "
        f"{tip_col}, {wake_col}, {turn_end_col}, {root_par_col}, {owner_pid_col}, {boot_epoch_col}, {orphaned_col} "
        f"FROM roster WHERE scope_id IN ({marks}) ORDER BY started_ts ASC",
        all_scope_ids,
    ).fetchall()

    root_owner = raw_root_owner
    if not root_owner or root_owner.lower() in _OWNER_SESSION_ALIASES:
        healed_owner = ""
        for rr in all_roster_rows:
            rps = str(rr["root_parent_session_id"] or "").strip()
            if rps and rps.lower() not in _OWNER_SESSION_ALIASES:
                healed_owner = rps
                break
        if not healed_owner:
            healed_owner = _route_key_session(root_scope.get("loop_spec"))
        if healed_owner:
            root_owner = healed_owner
    root_owner_aliases = {x for x in (raw_root_owner, root_owner) if x}

    for st_row in all_steps_rows:
        cs = str(st_row["child_session"] or "").strip()
        nm = str(st_row["name"] or "").strip()
        prof = str(st_row["role_profile"] or "").strip()
        if cs and nm:
            role_label_by_session[cs] = nm
        if cs and prof:
            role_profile_by_session[cs] = prof

    for rr in all_roster_rows:
        cs = str(rr["child_session"] or "").strip()
        tip = str(rr["tip_session_id"] or "").strip()
        rn = str(rr["role_name"] or "").strip()
        prof = str(rr["role_profile"] or "").strip()
        if cs and rn:
            role_label_by_session[cs] = rn
        elif cs and cs not in role_label_by_session:
            role_label_by_session[cs] = _short(cs)
        if cs and prof:
            role_profile_by_session[cs] = prof
        if tip and cs and tip != cs:
            tip_to_canonical[tip] = cs
            if cs in role_label_by_session:
                role_label_by_session[tip] = role_label_by_session[cs]
            if cs in role_profile_by_session:
                role_profile_by_session[tip] = role_profile_by_session[cs]

    coord_child_session = ""
    for rr in all_roster_rows:
        if str(rr["role_profile"] or "").strip().lower() == "coordinator":
            coord_child_session = str(rr["child_session"] or "").strip()
            break

    for sc in raw_scopes:
        ow = str(sc.get("owner_session") or "").strip()
        if int(sc.get("depth") or 0) == 0:
            for alias in root_owner_aliases:
                role_label_by_session[alias] = root_label
                role_profile_by_session.setdefault(alias, "primary")
            continue
        if not ow:
            continue
        if ow not in role_label_by_session or _RAW_ID_RE.match(role_label_by_session[ow]):
            role_label_by_session[ow] = sc["label"] if sc["label"] and not _RAW_ID_RE.match(sc["label"]) else "coordinator"
        role_profile_by_session.setdefault(ow, "coordinator")

    suffix_to_session: dict[str, str] = {}
    for sid in role_label_by_session:
        if len(sid) >= 6:
            suffix_to_session[sid[-8:]] = sid
            suffix_to_session[sid[-6:]] = sid
            if "_" in sid:
                tail = sid.split("_")[-1]
                if len(tail) >= 6:
                    suffix_to_session[tail] = sid

    def _resolve_identity(session_id: str, fallback_name: str = "") -> tuple[str, str]:
        sid = str(session_id or "").strip()
        if sid in tip_to_canonical:
            sid = tip_to_canonical[sid]
        fb = str(fallback_name or "").strip()
        # Normalize 'lead' / 'coordinator' / root owner alias posted by root owner
        if sid in root_owner_aliases and root_owner:
            return root_owner, root_label
        if sid == "coordinator" and fb.lower() == "lead" and has_distinct_coord and root_owner:
            return root_owner, root_label
        if sid in role_label_by_session:
            return sid, role_label_by_session[sid]
        if sid and len(sid) >= 6:
            for key in (sid[-8:], sid[-6:], sid.split("_")[-1]):
                if key in suffix_to_session:
                    msid = suffix_to_session[key]
                    return msid, role_label_by_session[msid]
        if fb:
            if fb in role_label_by_session:
                return fb, role_label_by_session[fb]
            for key in (fb[-8:], fb[-6:], fb.split("_")[-1]):
                if len(key) >= 6 and key in suffix_to_session:
                    msid = suffix_to_session[key]
                    return msid, role_label_by_session[msid]
            if fb.lower() == "lead" and has_distinct_coord:
                return root_owner or sid or "primary", root_label
            if fb.lower() in ("primary", "owner"):
                return root_owner or sid or "primary", root_label
            if fb.lower() == "coordinator" and coord_child_session:
                return coord_child_session, role_label_by_session.get(coord_child_session, "coordinator")
            if not _RAW_ID_RE.match(fb):
                return sid or fb, fb
        if sid:
            return sid, _short(sid)
        return "", fb

    def _resolve_label(session_id: str, fallback_name: str = "") -> str:
        _, lbl = _resolve_identity(session_id, fallback_name)
        return lbl

    target_scope_set = set(target_scope_ids)
    roster_rows = [rr for rr in all_roster_rows if str(rr["scope_id"]) in target_scope_set]
    model_query_sessions = {str(rr["child_session"]) for rr in roster_rows if rr["child_session"]} | {
        str(rr["tip_session_id"]) for rr in roster_rows if rr["tip_session_id"]
    }
    any_scope_closed = bool(
        active_row.get("state") == "closed"
        or active_row.get("closed_ts") is not None
        or root_scope.get("state") == "closed"
        or root_scope.get("closed_ts") is not None
    )
    any_roster_active = any(str(rr["state"] or "").lower() in ("active", "spawning") for rr in roster_rows)
    if any_scope_closed:
        bin_end_ts = float(active_row.get("closed_ts") or root_scope.get("closed_ts") or now)
    elif any_roster_active:
        bin_end_ts = now
    else:
        bin_end_ts = max(
            (float(rr["last_seen_ts"] or rr["started_ts"] or 0.0) for rr in roster_rows),
            default=now,
        ) or now
    bin_start_ts = bin_end_ts - 180.0
    session_models, state_msg_ts = _session_models_and_activity_from_state_db(
        model_query_sessions, model_query_sessions, bin_start_ts, bin_end_ts
    )
    msg_cols = _table_columns(conn, "messages")
    bseq_by_id, board_head_seq = _board_seq_map_for_root(conn, all_scope_ids, msg_cols)
    live_rev, raw_live_activity = _live_activity_snapshot()
    live_streams = _live_stream_snapshots(model_query_sessions)
    tele_query_sessions = model_query_sessions | ({root_owner} if root_owner else set())
    session_tele, session_tok_parts = _collect_session_telemetry(
        tele_query_sessions,
        tip_to_canonical,
        root_swarm_id=root_swarm_id,
    )
    cache_efficiency = _build_cache_efficiency_summary(
        session_tok_parts,
        session_tele=session_tele,
    )
    live_tool_stats = _live_tool_stats_map(
        tele_query_sessions,
        tip_to_canonical,
        root_swarm_id,
        raw_live_activity,
    )

    # Pre-fetch latest message per sender across target_scope_ids for member previews & last_seq
    last_msg_by_sender: dict[str, tuple[int, str]] = {}
    for lm_row in conn.execute(
        f"SELECT id, sender_session, sender_name, body FROM messages WHERE scope_id IN ({target_marks}) ORDER BY id DESC",
        target_scope_ids,
    ):
        canon_sid, _ = _resolve_identity(str(lm_row["sender_session"] or ""), str(lm_row["sender_name"] or ""))
        if canon_sid and canon_sid not in last_msg_by_sender:
            lm_bseq = bseq_by_id.get(int(lm_row["id"]), int(lm_row["id"]))
            last_msg_by_sender[canon_sid] = (lm_bseq, _clean_preview(str(lm_row["body"] or ""), 140))

    existing_tables = {
        str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }

    # Active claims per holder across target_scope_ids (for members[].active_claims + files[].lock_holder)
    claims_by_holder: dict[str, list[str]] = {}
    lock_holder_by_path: dict[str, str] = {}
    lock_holder_by_base: dict[str, str | None] = {}
    raw_active_claims = conn.execute(
        f"SELECT scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts "
        f"FROM claims WHERE scope_id IN ({target_marks}) AND expires_ts>? ORDER BY ts ASC",
        (*target_scope_ids, now),
    ).fetchall()
    for cl_r in raw_active_claims:
        chs, holder_lbl = _resolve_identity(str(cl_r["holder_session"] or ""))
        item_str = str(cl_r["item"])
        if chs:
            claims_by_holder.setdefault(chs, []).append(item_str)
        norm_item = item_str.replace("\\", "/").strip().lower().lstrip("./")
        if norm_item and holder_lbl:
            lock_holder_by_path[norm_item] = holder_lbl
            base_item = os.path.basename(norm_item)
            if base_item:
                if base_item not in lock_holder_by_base:
                    lock_holder_by_base[base_item] = holder_lbl
                elif lock_holder_by_base[base_item] != holder_lbl:
                    lock_holder_by_base[base_item] = None

    def _lookup_lock_holder(path_str: str = "", uri_str: str = "", name_str: str = "") -> str:
        for cand in (path_str, uri_str, name_str):
            raw_c = str(cand or "").replace("\\", "/").strip().lower()
            if not raw_c or raw_c.startswith(("http://", "https://", "swarm://")):
                continue
            norm_c = raw_c.lstrip("./")
            if norm_c in lock_holder_by_path:
                return lock_holder_by_path[norm_c]
            for lp, hl in lock_holder_by_path.items():
                if lp.endswith("/" + norm_c) or norm_c.endswith("/" + lp):
                    return hl
            base_c = os.path.basename(norm_c)
            if base_c and lock_holder_by_base.get(base_c):
                return str(lock_holder_by_base[base_c])
        return ""

    ann_counts_by_art: dict[int, int] = {}
    if "artifact_annotations" in existing_tables:
        for ar_cnt in conn.execute(
            f"SELECT artifact_id, COUNT(*) FROM artifact_annotations WHERE scope_id IN ({target_marks}) GROUP BY artifact_id",
            target_scope_ids,
        ):
            ann_counts_by_art[int(ar_cnt[0] or 0)] = int(ar_cnt[1] or 0)

    cursor_max_by_session: dict[str, int] = {}
    for crow in conn.execute(
        f"SELECT child_session, COALESCE(MAX(last_read), 0) FROM cursors "
        f"WHERE scope_id IN ({target_marks}) GROUP BY child_session",
        target_scope_ids,
    ):
        cursor_max_by_session[str(crow[0])] = int(crow[1] or 0)

    active_steps_raw = (
        list(all_steps_dicts)
        if is_all_scopes
        else steps_by_scope.get(active_scope_id, [])
    )
    step_goal_by_child: dict[str, str] = {}
    step_state_by_child: dict[str, str] = {}
    step_ended_by_child: dict[str, float | None] = {}
    member_steps_map: dict[str, list[dict[str, Any]]] = {}
    for st in active_steps_raw:
        raw_cs = str(st.get("child_session") or "")
        cs = tip_to_canonical.get(raw_cs, raw_cs)
        if cs:
            member_steps_map.setdefault(cs, []).append(st)

    def _member_step_rank(s: dict[str, Any]) -> tuple[int, int]:
        st_raw = str(s.get("status") or "").lower()
        if st_raw == "active":
            tier = 0
        elif st_raw == "waiting":
            tier = 1
        elif _step_is_superseded(s) or st_raw == "skipped":
            tier = 4
        elif st_raw == "pending":
            tier = 3
        else:
            # Compare done vs non-superseded failed/blocked strictly by newest step_id
            tier = 2
        return (tier, -int(s.get("step_id") or 0))

    for cs, m_steps in member_steps_map.items():
        # Prioritize active > waiting > newest non-superseded done/failed > pending > skipped/superseded
        ranked = sorted(m_steps, key=_member_step_rank)
        top_st = ranked[0]
        wp = _json_load(top_st.get("work_packet_json"), {})
        if isinstance(wp, dict):
            step_goal_by_child[cs] = str(wp.get("objective") or wp.get("brief") or "")
        step_state_by_child[cs] = str(top_st.get("status") or "")
        step_ended_by_child[cs] = top_st.get("ended_ts")

    # Collapse per-member unread message counts into ONE query over target_scope_ids
    unread_by_session: dict[str, int] = {}
    roster_sids = [str(rr["child_session"]) for rr in roster_rows if rr["child_session"]]
    if roster_sids and target_scope_ids:
        roster_sid_set = set(roster_sids)
        min_last_read = min((cursor_max_by_session.get(s, 0) for s in roster_sids), default=0)
        broadcast_ids: list[int] = []
        broadcast_by_sender: dict[str, list[int]] = {}
        direct_by_target: dict[str, list[int]] = {}
        for m_id, m_sender, m_to in conn.execute(
            f"SELECT id, sender_session, COALESCE(to_session, '') FROM messages "
            f"WHERE scope_id IN ({target_marks}) AND id>? AND sender_session IS NOT NULL "
            f"ORDER BY id ASC",
            (*target_scope_ids, min_last_read),
        ):
            mid_i = int(m_id)
            ss = str(m_sender)
            ts = str(m_to or "")
            if not ts:
                broadcast_ids.append(mid_i)
                if ss in roster_sid_set:
                    broadcast_by_sender.setdefault(ss, []).append(mid_i)
            elif ts in roster_sid_set and ss != ts:
                direct_by_target.setdefault(ts, []).append(mid_i)
        n_bcast = len(broadcast_ids)
        for s in roster_sids:
            lr = cursor_max_by_session.get(s, 0)
            b_total = n_bcast - bisect_right(broadcast_ids, lr)
            own_lst = broadcast_by_sender.get(s)
            b_own = (len(own_lst) - bisect_right(own_lst, lr)) if own_lst else 0
            dir_lst = direct_by_target.get(s)
            d_cnt = (len(dir_lst) - bisect_right(dir_lst, lr)) if dir_lst else 0
            unread_by_session[s] = max(0, b_total - b_own) + d_cnt

    rt_liveness = _runtime_liveness_snapshot()
    rt_active_sessions = {str(x) for x in (rt_liveness.get("active_sessions") or ()) if x}
    rt_sub_reg = {str(x) for x in (rt_liveness.get("subagent_registry_active") or ()) if x}
    rt_active_runners = rt_liveness.get("active_runners") or ()
    rt_boot_epoch = str(rt_liveness.get("boot_epoch_id") or "")
    cur_pid = os.getpid()

    members: list[dict[str, Any]] = []
    for r in roster_rows:
        d = dict(r)
        row_scope_id = str(d["scope_id"])
        row_scope = scope_map.get(row_scope_id) or root_scope
        row_scope_closed = bool(row_scope.get("state") == "closed" or row_scope.get("closed_ts") is not None)
        sid = str(d["child_session"])
        tip_sid = str(d.get("tip_session_id") or "")
        role_name = str(d.get("role_name") or _short(sid))
        profile = str(d.get("role_profile") or "")
        raw_state = str(d.get("state") or "active").lower()
        if raw_state == "retired" or (row_scope_closed and raw_state in ("idle", "sleeping", "waiting", "spawning")):
            eff_state = "retired"
            coarse_status = "departed"
            m_group = "retired"
            disp_state = "retired"
        elif raw_state == "dormant":
            eff_state = "dormant"
            coarse_status = "done"
            m_group = "settled"
            disp_state = "done"
        elif raw_state in ("active", "spawning"):
            eff_state = "active"
            coarse_status = "active"
            m_group = "team"
            disp_state = "working"
        elif raw_state == "error":
            eff_state = "error"
            coarse_status = "error"
            m_group = "team"
            disp_state = "error"
        else:
            # Persistent parked teammate ('waiting', legacy 'idle'/'sleeping')
            eff_state = "waiting"
            coarse_status = "waiting"
            m_group = "team"
            disp_state = "waiting"

        last_seen_ts = d.get("last_seen_ts")
        mem_live_stream: dict[str, Any] | None = None
        if eff_state not in ("retired", "dormant"):
            raw_ls = live_streams.get(sid) or (live_streams.get(tip_sid) if tip_sid else None)
            if isinstance(raw_ls, dict):
                active_tools = raw_ls.get("active_tools") if isinstance(raw_ls.get("active_tools"), dict) else {}
                first_tool = next(iter(active_tools.values()), None)
                active_tool_label = ""
                first_tool_name = ""
                first_tool_kind = ""
                if isinstance(first_tool, dict):
                    active_tool_label = str(first_tool.get("label") or first_tool.get("tool_name") or "")
                    first_tool_name = str(first_tool.get("tool_name") or "")
                    first_tool_kind = str(first_tool.get("activity_kind") or "")
                mem_live_stream = {
                    "session_id": str(raw_ls.get("session_id") or sid),
                    "phase": str(raw_ls.get("phase") or "idle"),
                    "active_tool_count": len(active_tools),
                    "active_tool_label": active_tool_label,
                    "active_tool_name": str(raw_ls.get("active_tool_name") or first_tool_name or ""),
                    "active_tool_kind": str(raw_ls.get("active_tool_kind") or first_tool_kind or ""),
                    "activity_kind": str(raw_ls.get("activity_kind") or ""),
                    "activity_detail": str(raw_ls.get("activity_detail") or ""),
                    "stream_gen": int(raw_ls.get("stream_gen") or 0),
                    "settled_ts": float(raw_ls.get("settled_ts") or 0.0),
                    "thinking_started_ts": float(raw_ls.get("thinking_started_ts") or 0.0),
                    "turn_started_ts": float(raw_ls.get("turn_started_ts") or 0.0),
                    "updated_ts": float(raw_ls.get("updated_ts") or 0.0),
                }
        mem_live_act: dict[str, Any] | None = None
        if eff_state in ("active", "spawning"):
            act_raw = raw_live_activity.get(sid) or (raw_live_activity.get(tip_sid) if tip_sid else None)
            if isinstance(act_raw, dict):
                act_updated_ts = float(act_raw.get("updated_ts") or act_raw.get("since_ts") or now)
                stream_unsettled = bool(mem_live_stream is not None and mem_live_stream.get("phase") != "settled")
                if (now - act_updated_ts) <= 300.0 or stream_unsettled:
                    mem_live_act = {
                        "kind": str(act_raw.get("kind") or "working"),
                        "activity_kind": str(act_raw.get("activity_kind") or ""),
                        "label": str(act_raw.get("label") or "Working"),
                        "detail": str(act_raw.get("detail") or ""),
                        "activity_detail": str(act_raw.get("activity_detail") or act_raw.get("detail") or ""),
                        "tool": str(act_raw.get("tool") or ""),
                        "since_ts": float(act_raw.get("since_ts") or act_updated_ts),
                        "updated_ts": act_updated_ts,
                    }

        live_ts_candidates = [
            float(last_seen_ts) if last_seen_ts else 0.0,
            float(mem_live_act["updated_ts"]) if mem_live_act else 0.0,
            float(mem_live_stream["updated_ts"]) if (mem_live_stream and mem_live_stream.get("phase") != "settled") else 0.0,
        ]
        eff_last_seen_ts = max(live_ts_candidates)
        quiet_s = max(0, int(now - eff_last_seen_ts)) if eff_last_seen_ts > 0.0 else None
        eff_stall_threshold = _stall_threshold_for_member(mem_live_act, mem_live_stream)
        stalled = bool(eff_state == "active" and quiet_s is not None and quiet_s >= eff_stall_threshold)

        row_owner_pid = int(d.get("owner_pid") or 0)
        row_boot_epoch = str(d.get("boot_epoch_id") or "").strip()
        row_sub_id = str(d.get("subagent_id") or "").strip()
        cands_rt = {x for x in (sid, tip_sid, row_sub_id) if x}
        is_rt_live = bool(
            (cands_rt & rt_active_sessions)
            or (cands_rt & rt_sub_reg)
            or any((row_scope_id, c) in rt_active_runners or c in rt_active_runners for c in cands_rt)
            or mem_live_act is not None
            or (mem_live_stream is not None and mem_live_stream.get("phase") != "settled")
        )
        db_orphaned = bool(int(d.get("orphaned") or 0))
        orphan_reason = ""
        is_orphaned = False
        if not row_scope_closed and eff_state not in ("retired", "dormant"):
            if db_orphaned:
                is_orphaned = True
                orphan_reason = "boot_reconcile"
            elif eff_state in ("active", "spawning") and not is_rt_live:
                if row_owner_pid > 0 and row_owner_pid != cur_pid and not _pid_is_alive(row_owner_pid):
                    is_orphaned = True
                    orphan_reason = "dead_owner_pid"
                elif rt_boot_epoch and row_boot_epoch and row_boot_epoch != rt_boot_epoch:
                    is_orphaned = True
                    orphan_reason = "stale_boot_epoch"
        runtime_liveness = {
            "live": bool(is_rt_live),
            "orphaned": is_orphaned,
            "orphan_reason": orphan_reason,
            "owner_pid": row_owner_pid,
            "boot_epoch_id": row_boot_epoch,
            "quiet_s": quiet_s,
            "stalled": stalled,
        }
        last_read = cursor_max_by_session.get(sid, 0)
        unread_cnt = int(unread_by_session.get(sid, 0))
        m_steps = member_steps_map.get(sid, [])
        tasks_done, _, tasks_total = _step_counts_honest(m_steps)
        wake_count = int(d.get("wake_count") or 0)
        turns_count = max(wake_count + (1 if d.get("started_ts") else 0), tasks_done)
        task_history = [
            {
                "step_id": int(x["step_id"]),
                "name": str(x.get("name") or ""),
                "status": str(x.get("status") or "pending"),
                "attempt": int(x.get("attempt") or 1),
            }
            for x in sorted(m_steps, key=lambda s: int(s.get("step_id") or 0), reverse=True)[:8]
        ]
        active_task: dict[str, Any] | None = None
        for x in sorted(m_steps, key=_member_step_rank):
            if _step_is_superseded(x):
                continue
            st_x = str(x.get("status") or "").lower()
            if st_x == "done":
                break
            if st_x in ("active", "waiting", "failed", "blocked"):
                x_wp = _json_load(x.get("work_packet_json"), {})
                x_obj = str(x_wp.get("objective") or x_wp.get("brief") or "") if isinstance(x_wp, dict) else ""
                active_task = {
                    "step_id": int(x["step_id"]),
                    "name": str(x.get("name") or ""),
                    "status": str(x.get("status") or "pending"),
                    "attempt": int(x.get("attempt") or 1),
                    "objective": _clean_objective(x_obj, fallback=str(x.get("name") or profile or role_name)),
                }
                break

        raw_goal = step_goal_by_child.get(sid, "")
        lm_seq, lm_preview = last_msg_by_sender.get(sid, (None, ""))
        mem_since_ts: float | None = None
        if eff_state in ("active", "spawning"):
            mem_since_ts = (
                (mem_live_act or {}).get("since_ts")
                or ((mem_live_stream or {}).get("thinking_started_ts") or None)
                or ((mem_live_stream or {}).get("turn_started_ts") or None)
                or last_seen_ts
                or d.get("started_ts")
            )
        elif eff_state in ("retired", "dormant"):
            mem_since_ts = d.get("stopped_ts") or d.get("last_turn_end_ts") or last_seen_ts or d.get("started_ts")
        else:
            mem_since_ts = d.get("last_turn_end_ts") or last_seen_ts or d.get("started_ts")
        mem_tele = session_tele.get(sid) or {"calls": 0, "tool_calls": 0, "tokens": 0, "cost_usd": 0.0}
        raw_top_step = str(step_state_by_child.get(sid) or "").strip().lower()
        if raw_top_step in ("skipped", "cancelled", "canceled"):
            member_final_step_state = "cancelled"
        elif raw_top_step:
            member_final_step_state = raw_top_step
        elif row_scope_closed and _is_scope_cancelled(row_scope):
            member_final_step_state = "cancelled"
        else:
            member_final_step_state = eff_state
        av_role = _normalize_avatar_role(profile, role_name)
        row_depth = int(row_scope.get("depth") or 0)
        is_lead_member = bool(
            av_role in ("coordinator", "lead")
            or _is_coordinator_role(profile)
            or (row_depth > 0 and sid == str(row_scope.get("owner_session") or ""))
        )
        members.append(
            {
                "scope_id": row_scope_id,
                "parent_scope_id": str(row_scope.get("parent_scope_id") or ""),
                "scope_label": row_scope["label"],
                "scope_depth": row_depth,
                "workstream_id": "",
                "is_lead": is_lead_member,
                "pod_label": "",
                "session": sid,
                "child": _short(sid),
                "tip_session_id": tip_sid,
                "subagent_id": d.get("subagent_id") or "",
                "role": role_name,
                "name": role_name,
                "kind": profile,
                "role_profile": profile,
                "avatar_role": av_role,
                "friendly_role": _friendly_role_label(profile, av_role),
                "group": m_group,
                "status": coarse_status,
                "status_raw": raw_state,
                "state": eff_state,
                "display_state": disp_state,
                "final_step_state": member_final_step_state,
                "waiting_on": "",
                "waiting_on_workers": [],
                "activity_kind": "",
                "activity_detail": "",
                "tool_name": "",
                "thinking_since_ts": None,
                "live_activity": mem_live_act,
                "live_stream": mem_live_stream,
                "since_ts": mem_since_ts,
                "telemetry": dict(mem_tele),
                "badges": [],
                "parent_session": d.get("parent_session") or "",
                "model": str(d.get("model") or (session_models.get(tip_sid) if tip_sid else "") or session_models.get(sid) or ""),
                "provider": d.get("provider") or "",
                "worktree_path": d.get("worktree_path") or "",
                "ephemeral": bool(d.get("ephemeral")),
                "wake_count": wake_count,
                "turns_count": turns_count,
                "tasks_done": tasks_done,
                "tasks_total": tasks_total,
                "active_task": active_task,
                "task_history": task_history,
                "goal": _clean_preview(raw_goal, 400),
                "objective": _clean_objective(raw_goal, fallback=profile or role_name),
                "last_seq": lm_seq,
                "last_message_preview": lm_preview,
                "active_claims": claims_by_holder.get(sid, []),
                "unread": unread_cnt,
                "last_read": last_read,
                "last_seen_s": quiet_s,
                "last_seen_ts": last_seen_ts,
                "last_turn_end_ts": d.get("last_turn_end_ts"),
                "started_ts": d.get("started_ts"),
                "stopped_ts": d.get("stopped_ts"),
                "quiet_s": quiet_s,
                "stalled": stalled,
                "orphaned": is_orphaned,
                "orphan_reason": orphan_reason,
                "runtime_liveness": runtime_liveness,
                "channels": d.get("channels") or "main",
            }
        )
    if is_all_scopes:
        members.sort(
            key=lambda m: (
                0 if m["state"] == "active" else (1 if m["state"] == "error" else (2 if m["state"] == "waiting" else 3)),
                int(m.get("scope_depth") or 0),
                float(m.get("started_ts") or 0),
            )
        )

    # Artifacts for target_scope_ids (deduplicated by (sha256, normalized_stem); lift silent >20 evidence metadata drop)
    art_cols = _table_columns(conn, "artifacts")
    art_mime_col = "mime_type" if "mime_type" in art_cols else "'' AS mime_type"
    art_byte_col = "byte_size" if "byte_size" in art_cols else "0 AS byte_size"
    art_sha_col = "sha256" if "sha256" in art_cols else "'' AS sha256"
    art_uri_col = "uri" if "uri" in art_cols else "'' AS uri"
    art_mid_col = "message_id" if "message_id" in art_cols else "0 AS message_id"
    art_ver_col = "version" if "version" in art_cols else "1 AS version"
    artifact_rows = conn.execute(
        f"SELECT id, scope_id, step_id, attempt, name, type, "
        f"SUBSTR(COALESCE(body,''), 1, 8193) AS body_prefix, "
        f"LENGTH(COALESCE(body,'')) AS body_len, meta_json, "
        f"git_tree_sha, producer_session, created_ts, "
        f"{art_mime_col}, {art_byte_col}, {art_sha_col}, {art_uri_col}, {art_mid_col}, {art_ver_col} "
        f"FROM artifacts WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 400",
        target_scope_ids,
    ).fetchall()
    artifacts: list[dict[str, Any]] = []
    artifacts_by_message_id: dict[int, list[dict[str, Any]]] = {}
    evidence_steps: set[int] = set()
    verdict_steps: set[int] = set()
    check_items_raw: list[dict[str, Any]] = []
    checks_by_producer: dict[str, dict[str, int]] = {}
    deliverables_by_producer: dict[str, int] = {}
    research_notes_by_producer: dict[str, int] = {}
    total_research_notes = 0
    verdict_outcomes_by_producer: dict[str, dict[str, int]] = {}
    verdicts_list: list[dict[str, Any]] = []
    latest_verdict_by_step: dict[int, dict[str, Any]] = {}
    files_prose_map: dict[int, tuple[str, bool]] = {}
    failed_verdicts_total = 0
    seen_check_keys: set[tuple[str, str, str]] = set()
    dedup_art_idx: dict[tuple[Any, ...], tuple[int, tuple[int, int, int, int, int]]] = {}
    ev_included = 0
    for ar in artifact_rows:
        ad = dict(ar)
        art_id = int(ad["id"])
        stype = str(ad.get("type") or "")
        st_id = int(ad.get("step_id") or 0)
        if stype in ("evidence", "delta") and st_id:
            evidence_steps.add(st_id)
        if stype == "verdict" and st_id:
            verdict_steps.add(st_id)
        raw_meta = ad.get("meta_json")
        parsed_meta = _json_load(raw_meta, {})
        meta_dict = parsed_meta if isinstance(parsed_meta, dict) else {}
        mime_val = str(ad.get("mime_type") or meta_dict.get("mime") or meta_dict.get("mime_type") or "").strip()[:96]
        byte_sz = int(ad.get("byte_size") or meta_dict.get("bytes") or meta_dict.get("byte_size") or ad.get("body_len") or 0)
        sha_val = str(ad.get("sha256") or meta_dict.get("sha256") or "").strip()[:64]
        uri_val = str(ad.get("uri") or meta_dict.get("uri") or meta_dict.get("url") or "").strip()[:300]
        path_val = str(meta_dict.get("path") or meta_dict.get("file_path") or "").strip()[:300]
        caption_val = _clean_preview(str(meta_dict.get("caption") or meta_dict.get("alt") or ""), 160)
        msg_id_val = int(ad.get("message_id") or meta_dict.get("message_id") or 0)
        ver_val = int(ad.get("version") or meta_dict.get("version") or 1)
        raw_art_name = str(ad.get("name") or "")
        art_name = _clean_artifact_name(raw_art_name, path_val, art_id)
        norm_stem = _normalized_artifact_stem(art_name, path_val)
        att_kind = _infer_attachment_kind(mime=mime_val, raw_kind=stype, name=art_name, uri=uri_val, path=path_val)
        body_prefix = str(ad.get("body_prefix") or "")
        body_len = int(ad.get("body_len") or len(body_prefix))
        eff_att_kind, art_category, art_friendly_kind, is_prose_note = _classify_artifact_presentation(
            raw_type=stype,
            att_kind=att_kind,
            name=art_name,
            path=path_val,
            mime=mime_val,
            body_prefix=body_prefix,
        )
        prod_sess = str(ad.get("producer_session") or "")
        prod_label = role_label_by_session.get(prod_sess, _short(prod_sess))
        desc = _slim_attachment_descriptor(
            {
                "artifact_id": art_id,
                "kind": eff_att_kind,
                "name": art_name,
                "mime": mime_val,
                "sha256": sha_val,
                "bytes": byte_sz,
                "path": path_val,
                "uri": uri_val,
                "caption": caption_val,
            },
            fallback_id=art_id,
        )

        ad_scope_id = str(ad["scope_id"])
        ad_scope = scope_map.get(ad_scope_id) or root_scope
        is_compact_ev = bool(stype == "evidence" and ev_included >= 20)
        if stype == "evidence":
            ev_included += 1
        body_limit = 0 if is_compact_ev else (200 if stype == "evidence" else 400)
        meta_str_limit = 120 if stype == "evidence" else 240
        body_display = _truncate_word_boundary(body_prefix, body_limit) if body_limit > 0 else ""
        if is_prose_note and not is_compact_ev:
            files_prose_body = _truncate_word_boundary(body_prefix, 8192)
            files_prose_map[art_id] = (files_prose_body, body_len > 8192)
        if isinstance(parsed_meta, dict):
            meta_val: Any = {}
            for k, v in parsed_meta.items():
                if len(meta_val) >= 8 and k not in ("cmd", "command", "exit_code", "returncode", "verdict", "git_tree_sha", "summary"):
                    meta_val["truncated"] = True
                    continue
                if isinstance(v, str) and len(v) > meta_str_limit:
                    meta_val[k] = v[:meta_str_limit] + "…"
                    meta_val["truncated"] = True
                elif isinstance(v, (dict, list)) and len(json.dumps(v, default=str)) > meta_str_limit:
                    meta_val["truncated"] = True
                else:
                    meta_val[k] = v
        else:
            meta_val = parsed_meta if not isinstance(parsed_meta, str) or len(parsed_meta) <= meta_str_limit else parsed_meta[:meta_str_limit]

        lock_h = _lookup_lock_holder(path_val, uri_val, art_name)
        ann_cnt = int(ann_counts_by_art.get(art_id, 0))
        entry = {
            "id": art_id,
            "artifact_id": art_id,
            "scope_id": ad_scope_id,
            "scope_label": ad_scope["label"],
            "step_id": st_id,
            "attempt": int(ad.get("attempt") or 1),
            "version": ver_val,
            "name": art_name,
            "type": stype,
            "kind": eff_att_kind,
            "category": art_category,
            "friendly_kind": art_friendly_kind,
            "mime": mime_val,
            "bytes": byte_sz,
            "byte_size": byte_sz,
            "sha256": sha_val,
            "uri": uri_val,
            "path": path_val,
            "caption": caption_val,
            "message_id": msg_id_val,
            "body": body_display,
            "body_len": body_len,
            "truncated": (body_len > body_limit) if body_limit > 0 else (body_len > 0),
            "meta": meta_val,
            "git_tree_sha": str(ad.get("git_tree_sha") or ""),
            "producer_session": prod_sess,
            "producer_label": prod_label,
            "lock_holder": lock_h,
            "annotations_count": ann_cnt,
            "created_ts": ad.get("created_ts"),
        }

        dedup_desc = desc
        chk_cmd_pre = _extract_check_command(meta_dict, body_prefix) if stype in ("evidence", "verdict") else ""
        if sha_val and norm_stem:
            dkey: tuple[Any, ...] = ("sha", sha_val.lower(), norm_stem)
        elif stype == "evidence":
            norm_ev_key = re.sub(r"\s+", " ", (chk_cmd_pre or body_prefix.strip())).lower()[:300]
            dkey = ("ev", ad_scope_id, raw_art_name.strip().lower(), norm_ev_key)
        else:
            norm_body_key = re.sub(r"\s+", " ", body_prefix.strip())[:300]
            dkey = ("inline", ad_scope_id, stype, raw_art_name.strip().lower(), norm_body_key)
        rank_score = (
            1 if stype != "evidence" else 0,
            1 if "." in os.path.basename(art_name) else 0,
            1 if not _HASH_SUFFIX_RE.search(raw_art_name) else 0,
            ver_val,
            art_id,
        )
        if dkey in dedup_art_idx:
            prev_idx, prev_rank = dedup_art_idx[dkey]
            prev_entry = artifacts[prev_idx]
            if rank_score > prev_rank:
                for keep_fld in ("path", "uri", "caption", "lock_holder"):
                    if not entry.get(keep_fld) and prev_entry.get(keep_fld):
                        entry[keep_fld] = prev_entry[keep_fld]
                entry["annotations_count"] = max(ann_cnt, int(prev_entry.get("annotations_count") or 0))
                artifacts[prev_idx] = entry
                dedup_art_idx[dkey] = (prev_idx, rank_score)
                dedup_desc = entry.get("attachment")
            else:
                for keep_fld in ("path", "uri", "caption", "lock_holder"):
                    if not prev_entry.get(keep_fld) and entry.get(keep_fld):
                        prev_entry[keep_fld] = entry[keep_fld]
                prev_entry["annotations_count"] = max(ann_cnt, int(prev_entry.get("annotations_count") or 0))
                dedup_desc = prev_entry.get("attachment")
            if msg_id_val > 0 and dedup_desc is not None and stype != "evidence":
                artifacts_by_message_id.setdefault(msg_id_val, []).append(dedup_desc)
            continue
        dedup_art_idx[dkey] = (len(artifacts), rank_score)

        if stype in ("evidence", "verdict"):
            exit_c = meta_dict.get("exit_code") if meta_dict.get("exit_code") is not None else meta_dict.get("returncode")
            vrd_s = str(meta_dict.get("verdict") or "").strip().upper()
            if stype == "evidence":
                chk_status = "passed" if str(exit_c) == "0" else ("failed" if exit_c is not None else "unknown")
            else:
                chk_status = "passed" if (vrd_s == "PASS" or body_prefix.lstrip().upper().startswith("PASS")) else "failed"
            chk_cmd = chk_cmd_pre
            chk_cmd_display = (_SHELL_CD_PREFIX_RE.sub("", chk_cmd).strip() or chk_cmd)[:140]
            chk_label = _humanize_check_name(art_name, chk_cmd, stype)
            chk_dedup_key = (
                ad_scope_id,
                stype,
                re.sub(r"\s+", " ", (chk_cmd or chk_label).strip().lower()),
            )
            if chk_dedup_key not in seen_check_keys:
                seen_check_keys.add(chk_dedup_key)
                canon_prod_c = tip_to_canonical.get(prod_sess, prod_sess)
                if canon_prod_c:
                    cbp = checks_by_producer.setdefault(canon_prod_c, {"passed": 0, "failed": 0})
                    if chk_status == "passed":
                        cbp["passed"] += 1
                    elif chk_status == "failed":
                        cbp["failed"] += 1
                    if stype == "verdict":
                        vop = verdict_outcomes_by_producer.setdefault(canon_prod_c, {"passed": 0, "failed": 0})
                        if chk_status == "passed":
                            vop["passed"] += 1
                        elif chk_status == "failed":
                            vop["failed"] += 1
                if stype == "verdict" and chk_status == "failed":
                    failed_verdicts_total += 1
                if stype == "verdict":
                    vd_cand = meta_dict.get("verdict_data")
                    vd_raw: dict[str, Any] = vd_cand if isinstance(vd_cand, dict) else {}
                    checks_raw = meta_dict.get("checks") if isinstance(meta_dict.get("checks"), list) else vd_raw.get("checks")
                    ev_refs_raw = meta_dict.get("evidence_refs")
                    passed_c_raw = vd_raw.get("passed_checks")
                    failed_c_raw = vd_raw.get("failed_checks")
                    blockers_raw = vd_raw.get("blockers")
                    verdict_entry = {
                        "id": art_id,
                        "artifact_id": art_id,
                        "scope_id": ad_scope_id,
                        "step_id": st_id,
                        "attempt": int(ad.get("attempt") or 1),
                        "verdict": vrd_s or ("PASS" if chk_status == "passed" else "FAIL"),
                        "status": chk_status,
                        "producer_session": prod_sess,
                        "producer_label": prod_label,
                        "evidence_refs": list(ev_refs_raw)[:12] if isinstance(ev_refs_raw, list) else [],
                        "verdict_data": vd_raw,
                        "passed_checks": list(passed_c_raw)[:16] if isinstance(passed_c_raw, list) else [],
                        "failed_checks": list(failed_c_raw)[:16] if isinstance(failed_c_raw, list) else [],
                        "falsifier": _clean_preview(str(vd_raw.get("falsifier") or meta_dict.get("falsifier") or ""), 240),
                        "blockers": list(blockers_raw)[:12] if isinstance(blockers_raw, list) else [],
                        "checks": list(checks_raw)[:16] if isinstance(checks_raw, list) else [],
                        "summary": _clean_preview(body_prefix, 240),
                        "created_ts": ad.get("created_ts"),
                    }
                    verdicts_list.append(verdict_entry)
                    if st_id > 0 and st_id not in latest_verdict_by_step:
                        latest_verdict_by_step[st_id] = verdict_entry
                check_items_raw.append(
                    {
                        "id": art_id,
                        "step_id": st_id,
                        "scope_id": ad_scope_id,
                        "name": chk_label,
                        "kind": stype,
                        "status": chk_status,
                        "cmd": chk_cmd_display,
                        "exit_code": exit_c,
                        "producer_label": prod_label,
                        "created_ts": ad.get("created_ts"),
                    }
                )

        if msg_id_val > 0 and dedup_desc is not None and stype != "evidence":
            artifacts_by_message_id.setdefault(msg_id_val, []).append(dedup_desc)
        if stype in _DELIVERABLE_ARTIFACT_TYPES and stype != "evidence":
            canon_prod_d = tip_to_canonical.get(prod_sess, prod_sess)
            if canon_prod_d:
                deliverables_by_producer[canon_prod_d] = deliverables_by_producer.get(canon_prod_d, 0) + 1
        if stype.strip().lower() in ("note", "research", "plan", "context_pack"):
            total_research_notes += 1
            canon_prod_rn = tip_to_canonical.get(prod_sess, prod_sess)
            if canon_prod_rn:
                research_notes_by_producer[canon_prod_rn] = research_notes_by_producer.get(canon_prod_rn, 0) + 1
        artifacts.append(entry)

    # Steps for target_scope_ids (with child_scope_id & sub_progress)
    steps: list[dict[str, Any]] = []
    for st in active_steps_raw:
        sid_int = int(st["step_id"])
        st_scope_id = str(st["scope_id"])
        st_scope = scope_map.get(st_scope_id) or root_scope
        wp = _json_load(st.get("work_packet_json"), {})
        if not isinstance(wp, dict):
            wp = {}
        raw_deps = _json_load(st.get("depends_on_json"), [])
        deps, dep_edge_refs = _extract_dep_edges(raw_deps)
        deps_spec = raw_deps if isinstance(raw_deps, dict) else None
        esc = _json_load(st.get("escalation_json"), None)
        started = st.get("started_ts")
        ended = st.get("ended_ts")
        age_s = max(0, int((ended or now) - float(started))) if started else None

        child_sc = child_scope_by_parent_step.get(sid_int)
        child_scope_id: str | None = str(child_sc["scope_id"]) if child_sc else None
        sub_progress: dict[str, Any] | None = None
        sub_steps: list[dict[str, Any]] = []
        if child_sc is not None:
            cs_id = str(child_sc["scope_id"])
            cs_steps = steps_by_scope.get(cs_id, [])
            cs_done, cs_cancelled, cs_total = _step_counts_honest(cs_steps, scope_cancelled=_is_scope_cancelled(child_sc))
            cs_attempt = int(st.get("attempt") or 1)
            cs_max = int(st.get("max_attempts") or 2)
            parent_closed = bool(st_scope.get("state") == "closed" or st_scope.get("closed_ts") is not None)
            child_closed = bool(child_sc.get("state") == "closed" or child_sc.get("closed_ts") is not None)
            step_terminal = str(st.get("status") or "") in ("done", "skipped") or bool(st.get("superseded"))
            cs_frozen = False if (parent_closed or child_closed or step_terminal) else bool(
                (st["status"] in ("waiting", "failed", "blocked") and cs_attempt >= cs_max)
                or any(
                    x["status"] in ("waiting", "failed", "blocked") and not x.get("superseded") and int(x.get("attempt") or 1) >= int(x.get("max_attempts") or 2)
                    for x in cs_steps
                )
                or (isinstance(esc, dict) and esc.get("frozen"))
            )
            sub_progress = {
                "done": cs_done,
                "cancelled": cs_cancelled,
                "total": cs_total,
                "attempt": cs_attempt,
                "max_attempts": cs_max,
                "frozen": cs_frozen,
                "scope_cancelled": _is_scope_cancelled(child_sc),
                "cost_usd": _subtree_cost(cs_id),
            }
            for x in cs_steps:
                x_wp = x.get("work_packet") if isinstance(x.get("work_packet"), dict) else _json_load(x.get("work_packet_json"), {})
                sub_steps.append(
                    {
                        "id": int(x["step_id"]),
                        "name": str(x.get("name") or ""),
                        "role_profile": str(x.get("role_profile") or ""),
                        "status": str(x.get("status") or "pending"),
                        "superseded": bool(x.get("superseded")),
                        "superseded_by": x.get("superseded_by"),
                        "attempt": int(x.get("attempt") or 1),
                        "max_attempts": int(x.get("max_attempts") or 2),
                        "goal": str(x_wp.get("objective") or x_wp.get("brief") or "") if isinstance(x_wp, dict) else "",
                    }
                )

        steps.append(
            {
                "id": sid_int,
                "step_id": sid_int,
                "scope_id": st_scope_id,
                "scope_label": st_scope["label"],
                "scope_depth": int(st_scope.get("depth") or 0),
                "name": str(st.get("name") or ""),
                "role": str(st.get("name") or ""),
                "role_profile": str(st.get("role_profile") or ""),
                "friendly_role": _friendly_role_label(str(st.get("role_profile") or "")),
                "kind": str(st.get("kind") or "lane"),
                "status": str(st.get("status") or "pending"),
                "state": str(st.get("status") or "pending"),
                "superseded": bool(st.get("superseded")),
                "superseded_by": st.get("superseded_by"),
                "attempt": int(st.get("attempt") or 1),
                "max_attempts": int(st.get("max_attempts") or 2),
                "depends_on": deps,
                "depends_on_spec": deps_spec,
                "_dep_edge_refs": dep_edge_refs,
                "race_group": str(st.get("race_group") or ""),
                "workstream": str(st.get("workstream") or wp.get("workstream") or wp.get("domain") or st.get("group") or wp.get("group") or ""),
                "goal": _clean_preview(str(wp.get("objective") or wp.get("brief") or ""), 400),
                "requires_verdict": bool(st.get("requires_verdict")),
                "evidence_cmd": str(st.get("evidence_cmd") or ""),
                "gate": _gate_label(st.get("requires_verdict"), st.get("evidence_cmd")),
                "assignee": str(st.get("child_session") or ""),
                "assignee_label": role_label_by_session.get(str(st.get("child_session") or ""), ""),
                "subagent_id": str(st.get("subagent_id") or ""),
                "lane_key": str(st.get("lane_key") or ""),
                "started_ts": started,
                "ended_ts": ended,
                "age_s": age_s,
                "escalation": esc,
                "latest_verdict": latest_verdict_by_step.get(sid_int),
                "child_scope_id": child_scope_id,
                "sub_progress": sub_progress,
                "sub_steps": sub_steps,
            }
        )

    if is_all_scopes:
        steps.sort(
            key=lambda s: (
                0 if s["status"] == "active" else (
                    1 if (s["status"] == "waiting" or (s["status"] in ("failed", "blocked") and not s.get("superseded"))) else (
                        2 if s["status"] == "pending" else 3
                    )
                ),
                int(s.get("scope_depth") or 0),
                int(s["step_id"]),
            )
        )

    # Messages for target_scope_ids (lazy latest-100 window + full SQLite history pagination)
    total_messages = int(
        conn.execute(f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({target_marks})", target_scope_ids).fetchone()[0]
    )
    scope_msg_max = int(
        conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM messages WHERE scope_id IN ({target_marks})", target_scope_ids).fetchone()[0]
    )
    msg_cols = _table_columns(conn, "messages")
    aud_col = "audience" if "audience" in msg_cols else "'' AS audience"
    res_ts_col = "resolved_ts" if "resolved_ts" in msg_cols else "NULL AS resolved_ts"
    res_by_col = "resolved_by" if "resolved_by" in msg_cols else "'' AS resolved_by"
    att_col = "attachments_json" if "attachments_json" in msg_cols else "'[]' AS attachments_json"
    reply_col = "reply_to" if "reply_to" in msg_cols else "0 AS reply_to"
    thread_col = "thread_id" if "thread_id" in msg_cols else "'' AS thread_id"
    urg_col = "urgency" if "urgency" in msg_cols else "'normal' AS urgency"
    pin_col = "pinned" if "pinned" in msg_cols else "0 AS pinned"
    msg_select_cols = (
        f"id, scope_id, sender_session, sender_name, kind, body, to_session, channel, "
        f"verdict_of_step, verdict_of_attempt, steer_delivered_ts, ts, "
        f"{aud_col}, {res_ts_col}, {res_by_col}, {att_col}, {reply_col}, {thread_col}, {urg_col}, {pin_col}"
    )
    eff_board_before = max(0, int(board_before or 0))
    eff_board_limit = max(1, min(int(board_limit or feed_limit or BOARD_PAGE_LIMIT), 500))
    if eff_board_before > 0:
        raw_msg_page = conn.execute(
            f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) AND id<? ORDER BY id DESC LIMIT ?",
            (*target_scope_ids, eff_board_before, eff_board_limit + 1),
        ).fetchall()
    else:
        raw_msg_page = conn.execute(
            f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT ?",
            (*target_scope_ids, eff_board_limit + 1),
        ).fetchall()
    board_has_older = len(raw_msg_page) > eff_board_limit
    msg_rows = list(raw_msg_page[:eff_board_limit])

    def _hydrate_msg_rows(rows_desc: list[Any]) -> tuple[list[dict[str, Any]], int]:
        out_msgs: list[dict[str, Any]] = []
        max_bseq = 0
        for mr in reversed(rows_desc):
            md = dict(mr)
            raw_mid = int(md["id"])
            bseq = bseq_by_id.get(raw_mid, raw_mid)
            if bseq > max_bseq:
                max_bseq = bseq
            m_scope_id = str(md["scope_id"])
            m_scope = scope_map.get(m_scope_id) or root_scope
            ss = str(md.get("sender_session") or "")
            sn = str(md.get("sender_name") or "")
            canon_sender_id, sender_label = _resolve_identity(ss, sn)
            to_s = md.get("to_session")
            canon_to_id, to_label = _resolve_identity(str(to_s)) if to_s else ("", None)
            parsed_atts_raw = _json_load(md.get("attachments_json"), [])
            msg_atts: list[dict[str, Any]] = []
            att_idx_by_key: dict[tuple[Any, ...], int] = {}

            def _append_or_merge_att(desc: dict[str, Any]) -> None:
                keys: list[tuple[Any, ...]] = []
                if int(desc.get("artifact_id") or 0) > 0:
                    keys.append(("id", int(desc["artifact_id"])))
                if desc.get("sha256"):
                    keys.append(("sha", str(desc["sha256"]).lower()))
                keys.append(("ref", str(desc.get("uri") or ""), str(desc.get("path") or ""), str(desc.get("name") or "")))
                for k in keys:
                    if k in att_idx_by_key:
                        existing = msg_atts[att_idx_by_key[k]]
                        for fld in ("artifact_id", "mime", "sha256", "bytes", "path", "uri", "caption", "name"):
                            if not existing.get(fld) and desc.get(fld):
                                existing[fld] = desc[fld]
                        for mk in keys:
                            att_idx_by_key.setdefault(mk, att_idx_by_key[k])
                        return
                idx = len(msg_atts)
                msg_atts.append(desc)
                for k in keys:
                    att_idx_by_key[k] = idx

            if isinstance(parsed_atts_raw, list):
                for ra in parsed_atts_raw:
                    desc = _slim_attachment_descriptor(ra)
                    if desc is not None:
                        _append_or_merge_att(desc)
            for adesc in artifacts_by_message_id.get(raw_mid, ()):
                _append_or_merge_att(dict(adesc))
            out_msgs.append(
                {
                    "seq": bseq,
                    "db_id": raw_mid,
                    "scope_id": m_scope_id,
                    "scope_label": m_scope["label"],
                    "scope_depth": int(m_scope.get("depth") or 0),
                    "sender": sender_label,
                    "sender_session": ss,
                    "sender_canonical": canon_sender_id,
                    "sender_name": sender_label,
                    "sender_role": sender_label,
                    "sender_label": sender_label,
                    "kind": str(md.get("kind") or "info"),
                    "body": str(md.get("body") or ""),
                    "to": to_s,
                    "to_session": to_s,
                    "to_canonical": canon_to_id or None,
                    "to_label": to_label,
                    "channel": str(md.get("channel") or "main"),
                    "verdict_of_step": int(md.get("verdict_of_step") or 0),
                    "verdict_of_attempt": int(md.get("verdict_of_attempt") or 0),
                    "steer_delivered_ts": md.get("steer_delivered_ts"),
                    "ts": md.get("ts"),
                    "audience": str(md.get("audience") or "").strip().lower(),
                    "resolved_ts": md.get("resolved_ts"),
                    "resolved_by": str(md.get("resolved_by") or ""),
                    "attachments": msg_atts,
                    "reply_to": int(md.get("reply_to") or 0),
                    "thread_id": str(md.get("thread_id") or ""),
                    "urgency": str(md.get("urgency") or "normal").strip().lower() or "normal",
                    "pinned": bool(md.get("pinned")),
                }
            )
        return out_msgs, max_bseq

    messages, page_bseq_max = _hydrate_msg_rows(msg_rows)
    board_oldest_id = int(messages[0]["db_id"]) if messages else 0
    scope_bseq_max = max(
        int(bseq_by_id.get(scope_msg_max, scope_msg_max) if scope_msg_max > 0 else 0),
        page_bseq_max,
    )
    if eff_board_before == 0 and not board_has_older:
        ctx_msg_rows = msg_rows
        timeline_messages = messages
    else:
        ctx_msg_rows = conn.execute(
            f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT ?",
            (*target_scope_ids, FEED_LIMIT),
        ).fetchall()
        timeline_messages, ctx_bseq_max = _hydrate_msg_rows(ctx_msg_rows)
        scope_bseq_max = max(scope_bseq_max, ctx_bseq_max)
    esc_messages = list(timeline_messages)
    seen_ctx_ids = {int(m["db_id"]) for m in timeline_messages}
    unresolved_cond = "AND resolved_ts IS NULL " if "resolved_ts" in msg_cols else ""
    extra_esc_rows = conn.execute(
        f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) "
        f"AND kind='need_decision' {unresolved_cond}ORDER BY id ASC",
        target_scope_ids,
    ).fetchall()
    missing_esc_rows = [r for r in extra_esc_rows if int(r["id"]) not in seen_ctx_ids]
    if missing_esc_rows:
        # _hydrate_msg_rows expects rows ordered DESC and reverses them
        extra_esc_msgs, _ = _hydrate_msg_rows(list(reversed(missing_esc_rows)))
        esc_messages = sorted([*extra_esc_msgs, *timeline_messages], key=lambda m: int(m["db_id"]))

    # Claims + claim history for target_scope_ids
    claims: list[dict[str, Any]] = []
    for cr in raw_active_claims:
        cd = dict(cr)
        c_scope_id = str(cd["scope_id"])
        c_scope = scope_map.get(c_scope_id) or root_scope
        hs = str(cd.get("holder_session") or "")
        claims.append(
            {
                "scope_id": c_scope_id,
                "scope_label": c_scope["label"],
                "item": str(cd["item"]),
                "display_item": _clean_claim_display_path(str(cd["item"])),
                "holder": hs,
                "holder_session": hs,
                "holder_label": _resolve_label(hs),
                "lease_gen": int(cd.get("lease_gen") or 1),
                "expires_ts": cd.get("expires_ts"),
                "expires_in": max(0, int(float(cd.get("expires_ts") or now) - now)),
                "heartbeat_ts": cd.get("heartbeat_ts"),
                "ts": cd.get("ts"),
            }
        )

    claim_history: list[dict[str, Any]] = []
    ch_table = "claim_history" if "claim_history" in existing_tables else ("claim_events" if "claim_events" in existing_tables else "")
    if ch_table and target_scope_ids:
        try:
            ch_cols = _table_columns(conn, ch_table)
            actor_sel = "actor_session" if "actor_session" in ch_cols else "'' AS actor_session"
            exp_sel = "expires_ts" if "expires_ts" in ch_cols else "NULL AS expires_ts"
            act_col = "action" if "action" in ch_cols else ("event_type" if "event_type" in ch_cols else "'' AS action")
            for chr_row in conn.execute(
                f"SELECT id, scope_id, item, holder_session, lease_gen, {act_col}, {actor_sel}, ts, {exp_sel} "
                f"FROM {ch_table} WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 100",
                target_scope_ids,
            ).fetchall():
                hs_ch = str(chr_row[3] or "")
                ac_ch = str(chr_row[6] or "")
                ch_sc = scope_map.get(str(chr_row[1] or "")) or root_scope
                claim_history.append(
                    {
                        "id": int(chr_row[0]),
                        "scope_id": str(chr_row[1] or ""),
                        "scope_label": ch_sc["label"],
                        "item": str(chr_row[2] or ""),
                        "display_item": _clean_claim_display_path(str(chr_row[2] or "")),
                        "holder_session": hs_ch,
                        "holder_label": _resolve_label(hs_ch) if hs_ch else "",
                        "lease_gen": int(chr_row[4] or 1),
                        "action": str(chr_row[5] or ""),
                        "actor_session": ac_ch,
                        "actor_label": _resolve_label(ac_ch) if ac_ch else "",
                        "ts": chr_row[7],
                        "expires_ts": chr_row[8],
                    }
                )
        except Exception:
            claim_history = []

    # Deterministic overview (zero LLM calls)
    va = active_row["vision_anchor"] if isinstance(active_row["vision_anchor"], dict) else {}
    root_va = root_scope["vision_anchor"] if isinstance(root_scope["vision_anchor"], dict) else {}
    plan = active_row["plan"] if isinstance(active_row["plan"], dict) else {}
    root_plan = root_scope["plan"] if isinstance(root_scope["plan"], dict) else {}
    goal = str(
        va.get("goal")
        or va.get("objective")
        or plan.get("goal")
        or plan.get("objective")
        or root_va.get("goal")
        or root_va.get("objective")
        or root_plan.get("goal")
        or root_plan.get("objective")
        or active_row.get("summary")
        or ""
    )

    overview_tasks: list[dict[str, Any]] = []
    for st in steps:
        ov_state = _step_to_overview_state(st, has_evidence=(st["id"] in evidence_steps))
        overview_tasks.append(
            {
                "id": st["id"],
                "scope_id": st["scope_id"],
                "scope_label": st["scope_label"],
                "title": st["name"] or st["goal"] or st.get("friendly_role") or f"Task #{st['id']}",
                "goal": _clean_preview(st["goal"], 240),
                "state": ov_state,
                "raw_status": str(st.get("status") or "pending").lower(),
                "superseded": bool(st.get("superseded")),
                "role_profile": st["role_profile"],
                "friendly_role": st.get("friendly_role") or _friendly_role_label(st.get("role_profile")),
                "workstream": str(st.get("workstream") or ""),
                "attempt": st["attempt"],
                "max_attempts": st["max_attempts"],
                "child_scope_id": st["child_scope_id"],
                "sub_progress": st["sub_progress"],
            }
        )

    # Planned tasks in plan_json not yet materialized as steps
    existing_step_names = {str(st["name"]).lower() for st in steps if st.get("name")}
    raw_plan_tasks = plan.get("tasks") or plan.get("steps") or []
    if isinstance(raw_plan_tasks, list):
        for idx, pt in enumerate(raw_plan_tasks):
            if isinstance(pt, dict):
                title = str(pt.get("name") or pt.get("title") or pt.get("role") or f"task-{idx + 1}")
                if title.lower() in existing_step_names:
                    continue
                overview_tasks.append(
                    {
                        "id": pt.get("id") or f"plan-{idx + 1}",
                        "title": title,
                        "goal": str(pt.get("goal") or pt.get("objective") or ""),
                        "state": _normalize_thread_state(str(pt.get("state") or pt.get("status") or "queued")),
                        "role_profile": str(pt.get("role_profile") or ""),
                        "attempt": 1,
                        "max_attempts": int(pt.get("max_attempts") or 2),
                        "child_scope_id": None,
                        "sub_progress": None,
                    }
                )

    overview_threads: list[dict[str, Any]] = []
    raw_threads = plan.get("threads")
    if isinstance(raw_threads, list) and raw_threads:
        for idx, th in enumerate(raw_threads):
            if isinstance(th, dict):
                overview_threads.append(
                    {
                        "id": str(th.get("thread_id") or th.get("id") or f"thread-{idx + 1}"),
                        "title": str(th.get("title") or th.get("name") or th.get("id") or ""),
                        "state": _normalize_thread_state(str(th.get("state") or "queued")),
                        "owner": str(th.get("owner") or ""),
                        "scope_id": str(th.get("scope_id") or active_scope_id),
                    }
                )
    else:
        # Derive threads deterministically from child scopes + steps
        thread_scopes = (
            [cs_id for cs_id in all_scope_ids if cs_id != str(root_scope["scope_id"])]
            if is_all_scopes
            else children_by_parent.get(active_scope_id, [])
        )
        for cs_id in thread_scopes:
            cs = scope_map.get(cs_id)
            if not cs:
                continue
            cs_steps = steps_by_scope.get(cs_id, [])
            cs_mems = [m for m in members if m.get("scope_id") == cs_id]
            cs_is_canc = _is_scope_cancelled(cs)
            cs_done_t, cs_canc_t, cs_tot_t = _step_counts_honest(cs_steps, scope_cancelled=cs_is_canc)
            if cs["state"] == "closed":
                t_state = "cancelled" if (cs_is_canc or (cs_canc_t > 0 and cs_done_t < cs_tot_t)) else "done"
            else:
                t_state = _aggregate_ws_state(cs_steps, cs_mems)
            overview_threads.append(
                {
                    "id": cs_id,
                    "title": cs["label"],
                    "state": t_state,
                    "owner": str(cs.get("owner_session") or ""),
                    "scope_id": cs_id,
                    "done": cs_done_t,
                    "cancelled": cs_canc_t,
                    "total": cs_tot_t,
                }
            )
        if not overview_threads or is_all_scopes:
            for st in steps:
                if is_all_scopes and st["child_scope_id"]:
                    continue
                overview_threads.append(
                    {
                        "id": f"step-{st['id']}",
                        "title": st["name"] or st["goal"] or st.get("friendly_role") or f"Task #{st['id']}",
                        "state": _step_to_overview_state(st, has_evidence=(st["id"] in evidence_steps)),
                        "owner": st["assignee_label"] or st["assignee"],
                        "scope_id": st["scope_id"],
                        "scope_label": st["scope_label"],
                    }
                )

    # Strict 3-tier escalation & human-only needs_you (closed scopes never alert human)
    closed = bool(active_row.get("state") == "closed" or active_row.get("closed_ts") is not None)
    root_closed = bool(root_scope.get("state") == "closed" or root_scope.get("closed_ts") is not None)
    coord_sessions = {
        sid for sid, prof in role_profile_by_session.items()
        if prof.lower() in ("coordinator", "lead")
    }

    def _classify_escalation_audience(msg: dict[str, Any]) -> str:
        raw_aud = str(msg.get("audience") or "").strip().lower()
        if raw_aud in ("human", "primary", "coordinator", "lead"):
            return raw_aud
        ss_c = str(msg.get("sender_canonical") or msg.get("sender_session") or "")
        to_r = str(msg.get("to_session") or "").strip()
        to_c = str(msg.get("to_canonical") or "").strip()
        if ss_c in root_owner_aliases and (not to_r or to_r.lower() == "human"):
            return "human"
        if (to_r in root_owner_aliases or to_c in root_owner_aliases) and ss_c not in root_owner_aliases:
            if has_distinct_coord and ss_c in coord_sessions:
                return "primary"
            return "coordinator"
        return "coordinator"

    human_escalations: list[dict[str, Any]] = []
    internal_escalations: list[dict[str, Any]] = []
    escalations_resolved: list[dict[str, Any]] = []
    member_waiting_on: dict[str, str] = {}
    retired_sessions = {m["session"] for m in members if m.get("group") in ("retired", "settled")}
    step_by_id_esc = {int(st["id"]): st for st in steps}

    def _has_later_resolution_reply(msg: dict[str, Any], sender_k: str) -> bool:
        m_seq = int(msg.get("seq") or 0)
        m_scope = str(msg.get("scope_id") or "")
        m_to_c = str(msg.get("to_canonical") or "")
        m_to_raw = str(msg.get("to_session") or "")
        sender_lbl = str(msg.get("sender_label") or "").strip().lower()
        sender_raw = str(msg.get("sender_session") or "").strip()
        for r in esc_messages:
            if int(r.get("seq") or 0) <= m_seq:
                continue
            r_kind = str(r.get("kind") or "info").lower()
            if r_kind not in ("steer", "info", "verdict"):
                continue
            r_sender_c = str(r.get("sender_canonical") or r.get("sender_session") or "")
            if sender_k and r_sender_c == sender_k:
                continue
            r_is_resolver = (
                (m_to_c and r_sender_c == m_to_c)
                or (m_to_raw and str(r.get("sender_session") or "") == m_to_raw)
                or (r_sender_c in coord_sessions)
                or (root_owner_aliases and r_sender_c in root_owner_aliases)
                or (str(r.get("sender_label") or "").strip().lower() in ("coordinator", "lead"))
            )
            if not r_is_resolver:
                continue
            r_to_c = str(r.get("to_canonical") or "")
            r_to_raw = str(r.get("to_session") or "")
            targets_sender = (
                (sender_k and r_to_c == sender_k)
                or (sender_raw and r_to_raw == sender_raw)
                or (sender_lbl and f"@{sender_lbl}" in str(r.get("body") or "").lower())
            )
            if targets_sender:
                return True
            if str(r.get("scope_id") or "") == m_scope and r_kind == "steer" and not r_to_raw:
                return True
        return False

    for m in esc_messages:
        if m["kind"] != "need_decision":
            continue
        aud = _classify_escalation_audience(m)
        m_sc = scope_map.get(m["scope_id"]) or root_scope
        sc_closed = bool(root_closed or closed or m_sc.get("state") == "closed" or m_sc.get("closed_ts") is not None)
        sender_k = str(m.get("sender_canonical") or m.get("sender_session") or "")
        stale_internal = False
        if aud != "human" and not (sc_closed or m.get("resolved_ts") is not None):
            if sender_k and sender_k in retired_sessions:
                stale_internal = True
            elif int(m.get("verdict_of_step") or 0) in step_by_id_esc and str(step_by_id_esc[int(m["verdict_of_step"])].get("status") or "").lower() in ("done", "skipped"):
                stale_internal = True
            elif sender_k:
                m_steps_scope = [
                    s for s in member_steps_map.get(sender_k, [])
                    if str(s.get("scope_id") or "") == str(m["scope_id"])
                ]
                if m_steps_scope and all(str(s.get("status") or "").lower() in ("done", "skipped") for s in m_steps_scope):
                    stale_internal = True
                elif step_state_by_child.get(sender_k) in ("done", "skipped"):
                    stale_internal = True
            if not stale_internal and _has_later_resolution_reply(m, sender_k):
                stale_internal = True
        is_resolved = sc_closed or (m.get("resolved_ts") is not None) or stale_internal
        raw_w_label = str(m["to_label"] or ("human" if aud == "human" else aud)).strip().lstrip("@")
        w_label = raw_w_label or ("human" if aud == "human" else aud)
        is_wd = _is_watchdog_escalation(m["body"])
        summary_txt = _clean_escalation_summary(m["body"], is_watchdog=is_wd, limit=140)
        escalations_resolved.append(
            {
                "seq": m["seq"],
                "db_id": m.get("db_id"),
                "scope_id": m["scope_id"],
                "sender_label": m["sender_label"],
                "to_label": (m["to_label"] or root_label).lstrip("@"),
                "summary": summary_txt,
                "audience": aud,
                "is_watchdog": is_wd,
                "resolved": is_resolved,
                "resolved_by": str(m.get("resolved_by") or ""),
                "resolved_ts": m.get("resolved_ts"),
                "ts": m.get("ts"),
                "waiting_on": aud,
                "waiting_on_label": w_label,
            }
        )
        if not is_resolved:
            if aud == "human":
                human_escalations.append(
                    {
                        "seq": m["seq"],
                        "db_id": m.get("db_id"),
                        "scope_id": m["scope_id"],
                        "sender_label": m["sender_label"],
                        "to_label": "human",
                        "summary": summary_txt,
                        "audience": "human",
                        "is_watchdog": is_wd,
                        "ts": m.get("ts"),
                    }
                )
            else:
                internal_escalations.append(
                    {
                        "seq": m["seq"],
                        "db_id": m.get("db_id"),
                        "scope_id": m["scope_id"],
                        "sender_label": m["sender_label"],
                        "waiting_on": aud,
                        "waiting_on_label": w_label,
                        "summary": summary_txt,
                        "audience": aud,
                        "is_watchdog": is_wd,
                        "ts": m.get("ts"),
                    }
                )
                if sender_k:
                    member_waiting_on[sender_k] = aud

    open_step_esc_msg_ids = [
        int(st["escalation"]["msg_id"])
        for st in steps
        if isinstance(st.get("escalation"), dict)
        and str(st["escalation"].get("state") or "").lower() == "open"
        and int(st["escalation"].get("msg_id") or 0) > 0
    ]
    resolved_esc_msg_ids = {int(m["db_id"]) for m in esc_messages if m.get("resolved_ts") is not None}
    unresolved_lookup_ids = [mid for mid in open_step_esc_msg_ids if mid not in resolved_esc_msg_ids]
    if unresolved_lookup_ids and "resolved_ts" in msg_cols:
        id_marks = ",".join("?" * len(unresolved_lookup_ids))
        for r_mid in conn.execute(
            f"SELECT id FROM messages WHERE id IN ({id_marks}) AND resolved_ts IS NOT NULL",
            unresolved_lookup_ids,
        ).fetchall():
            resolved_esc_msg_ids.add(int(r_mid[0]))

    for st in steps:
        esc = st.get("escalation")
        if not isinstance(esc, dict) or str(esc.get("state") or "").lower() != "open":
            continue
        if int(esc.get("msg_id") or 0) in resolved_esc_msg_ids:
            continue
        if str(st.get("status") or "").lower() in ("done", "skipped"):
            continue
        st_sc = scope_map.get(st["scope_id"]) or root_scope
        if root_closed or closed or st_sc.get("state") == "closed" or st_sc.get("closed_ts") is not None:
            continue
        assignee_k = tip_to_canonical.get(str(st.get("assignee") or ""), str(st.get("assignee") or ""))
        if assignee_k and assignee_k not in retired_sessions and assignee_k not in member_waiting_on:
            member_waiting_on[assignee_k] = str(
                esc.get("audience") or ("primary" if assignee_k in coord_sessions else "coordinator")
            ).lower()

    # Compute rolling 12 x 15s activity cadence bins + triage_tier after waiting_on is resolved
    member_ev_ts: dict[str, list[float]] = {}
    for raw_sid, ts_list in state_msg_ts.items():
        canon_sid = tip_to_canonical.get(raw_sid, raw_sid)
        member_ev_ts.setdefault(canon_sid, []).extend(ts_list)
    if target_scope_ids and bin_end_ts > bin_start_ts:
        need_sql_ts = bool(len(ctx_msg_rows) >= FEED_LIMIT and timeline_messages and float(timeline_messages[0].get("ts") or 0.0) > bin_start_ts)
        if need_sql_ts:
            for b_r in conn.execute(
                f"SELECT sender_session, sender_name, ts FROM messages WHERE scope_id IN ({target_marks}) AND ts>=? AND ts<=?",
                (*target_scope_ids, bin_start_ts, bin_end_ts),
            ):
                cs_b, _ = _resolve_identity(str(b_r[0] or ""), str(b_r[1] or ""))
                if cs_b and b_r[2] is not None:
                    member_ev_ts.setdefault(cs_b, []).append(float(b_r[2]))
        else:
            for m in timeline_messages:
                mts = m.get("ts")
                if mts is not None and bin_start_ts <= float(mts) <= bin_end_ts:
                    cs_b = str(m.get("sender_canonical") or m.get("sender_session") or "")
                    if cs_b:
                        member_ev_ts.setdefault(cs_b, []).append(float(mts))

    for mem in members:
        if mem["group"] not in ("retired", "settled") and mem["session"] in member_waiting_on:
            mem["waiting_on"] = member_waiting_on[mem["session"]]
            if mem["state"] == "waiting":
                mem["display_state"] = "waiting_escalation"
        if mem["state"] == "dormant":
            triage_tier = "settled"
        elif mem["group"] == "retired":
            triage_tier = "standby"
        elif (
            mem["stalled"]
            or mem["state"] == "error"
            or mem.get("display_state") == "waiting_escalation"
            or bool(mem.get("waiting_on"))
            or (mem["state"] != "active" and int(mem.get("unread") or 0) > 0)
            or (
                mem["state"] != "active"
                and str((mem.get("active_task") or {}).get("status") or "").lower() in ("failed", "blocked")
            )
        ):
            triage_tier = "attention"
        elif mem["state"] == "active":
            triage_tier = "active"
        else:
            triage_tier = "standby"
        mem["triage_tier"] = triage_tier

        bins = [0] * 12
        for ev_t in member_ev_ts.get(mem["session"], ()):
            if bin_start_ts <= ev_t <= bin_end_ts:
                idx = min(11, max(0, int((ev_t - bin_start_ts) / 15.0)))
                bins[idx] += 1
        mem["activity_bins"] = bins

    # needs_you: strictly explicit unresolved human escalations & pending Tier-3 approvals (never prose '?' guessing)
    pending_approvals_early: list[dict[str, Any]] = []
    if not (closed or root_closed) and "pending_external_actions" in existing_tables:
        appr_cands = list(dict.fromkeys(s for s in (*target_scope_ids, str(root_scope["root_swarm_id"])) if s))
        if appr_cands:
            appr_marks = ",".join("?" * len(appr_cands))
            try:
                for pr in conn.execute(
                    f"SELECT id, scope_id, epoch_num, actor_session, tool_name, args_sha256, tier, reason, status, created_ts "
                    f"FROM pending_external_actions WHERE scope_id IN ({appr_marks}) AND status='pending' "
                    f"ORDER BY created_ts DESC, id DESC LIMIT 25",
                    tuple(appr_cands),
                ).fetchall():
                    pending_approvals_early.append(
                        {
                            "id": int(pr[0]),
                            "scope_id": str(pr[1] or ""),
                            "epoch_num": int(pr[2] or 0),
                            "actor_session": str(pr[3] or ""),
                            "tool_name": str(pr[4] or ""),
                            "args_sha256": str(pr[5] or ""),
                            "tier": int(pr[6] or 3),
                            "reason": _clean_preview(str(pr[7] or ""), 180),
                            "status": str(pr[8] or "pending"),
                            "created_ts": pr[9],
                        }
                    )
            except Exception:
                pending_approvals_early = []

    if closed or root_closed:
        needs_you = False
    else:
        needs_you = bool(human_escalations) or bool(pending_approvals_early)

    goal_title, goal_subtitle = _split_goal_headline(goal)
    done_only_cnt = sum(
        1 for t in overview_tasks
        if (t.get("raw_status") == "done" or (not t.get("raw_status") and t["state"] == "done"))
    )
    cancelled_cnt = sum(
        1 for t in overview_tasks
        if (t.get("raw_status") in ("skipped", "cancelled", "canceled") or t["state"] == "cancelled")
        and not t.get("superseded")
        and not _is_orch_skipped_step(t, scope_cancelled)
    )
    skipped_cnt = sum(1 for t in overview_tasks if t.get("raw_status") == "skipped" or t.get("superseded"))
    failed_cnt = sum(1 for t in overview_tasks if t.get("raw_status") in ("failed", "blocked") and not t.get("superseded"))
    active_total_cnt = max(0, len(overview_tasks) - skipped_cnt)
    summary_progress = {
        "done": done_only_cnt,
        "done_only": done_only_cnt,
        "cancelled": cancelled_cnt,
        "skipped": skipped_cnt,
        "failed": failed_cnt,
        "active_total": active_total_cnt,
        "total": len(overview_tasks),
        "scope_cancelled": scope_cancelled,
        "active": sum(1 for t in overview_tasks if t["state"] == "active"),
        "review": sum(1 for t in overview_tasks if t["state"] == "review"),
        "waiting": sum(1 for t in overview_tasks if t["state"] == "waiting"),
        "blocked": sum(1 for t in overview_tasks if t["state"] == "blocked"),
        "queued": sum(1 for t in overview_tasks if t["state"] == "queued"),
    }

    # Resolve canonical 11-state mascot activity & anti-'Silent Coordinator' supervision
    active_step_sessions = {
        tip_to_canonical.get(str(st.get("assignee") or ""), str(st.get("assignee") or ""))
        for st in steps
        if not st.get("superseded") and str(st.get("status") or "").lower() == "active" and st.get("assignee")
    }
    monitored_worker_refs: list[dict[str, str]] = []
    for wm in members:
        wm_prof = str(wm.get("role_profile") or "")
        wm_av = str(wm.get("avatar_role") or "")
        if wm.get("group") in ("retired", "settled") or wm.get("state") in ("retired", "dormant") or wm_av in ("coordinator", "lead", "primary") or _is_coordinator_role(wm_prof):
            continue
        if wm.get("state") == "active" or wm["session"] in active_step_sessions:
            monitored_worker_refs.append({
                "session": wm["session"],
                "name": wm["name"],
                "role_profile": wm_prof,
                "avatar_role": wm_av,
            })

    for mem in members:
        m_state = mem["state"]
        m_prof = str(mem.get("role_profile") or "")
        m_av = str(mem.get("avatar_role") or "")
        m_is_coord = m_av in ("coordinator", "lead") or _is_coordinator_role(m_prof)
        if m_state == "dormant":
            mem["activity_kind"] = "done"
            mem["activity_detail"] = "Cancelled" if mem.get("final_step_state") == "cancelled" else "Completed"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
            mem["waiting_on_workers"] = []
        elif mem["group"] == "retired" or m_state == "retired":
            if mem.get("final_step_state") in ("failed", "blocked") or mem.get("status_raw") == "error":
                mem["activity_kind"] = "blocked"
                mem["activity_detail"] = "Stopped with error"
            else:
                mem["activity_kind"] = "done"
                mem["activity_detail"] = "Cancelled" if mem.get("final_step_state") == "cancelled" else "Completed"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
            mem["waiting_on_workers"] = []
        elif m_state == "error" or mem.get("stalled"):
            mem["activity_kind"] = "blocked"
            mem["activity_detail"] = "Stalled (no live progress)" if mem.get("stalled") else "Error state — needs attention"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
            mem["waiting_on_workers"] = []
        elif mem.get("waiting_on"):
            mem["activity_kind"] = "blocked"
            mem["activity_detail"] = f"Waiting on {str(mem['waiting_on']).lstrip('@')}"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
            mem["waiting_on_workers"] = []
        elif m_state == "waiting":
            if m_is_coord and not closed and monitored_worker_refs:
                names_str = ", ".join(f"@{w['name']}" for w in monitored_worker_refs[:4])
                if len(monitored_worker_refs) > 4:
                    names_str += f" +{len(monitored_worker_refs) - 4}"
                mem["waiting_on_workers"] = list(monitored_worker_refs)
                mem["activity_kind"] = "waiting_tool"
                mem["activity_detail"] = f"Monitoring {len(monitored_worker_refs)} active ({names_str})"
            else:
                mem["waiting_on_workers"] = []
                mem["activity_kind"] = "standby"
                mem["activity_detail"] = "Standing by for next turn"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
        else:
            a_kind, a_detail, t_name, t_since = _resolve_active_member_activity(mem, now)
            mem["activity_kind"] = a_kind if a_kind in _CANONICAL_ACTIVITY_KINDS else "thinking"
            mem["activity_detail"] = a_detail
            mem["tool_name"] = t_name
            mem["thinking_since_ts"] = t_since
            mem["waiting_on_workers"] = []

    active_domain_pack = _resolve_active_domain_pack(active_row, root_scope, goal)

    # Build grouped workstreams (2-6 clusters)
    # Count artifacts per step_id across target_scope_ids (unbounded count for raw evidence)
    deliverable_cnt_by_step: dict[int, int] = {}
    raw_ev_cnt_by_step: dict[int, int] = {}
    total_raw_evidence = 0
    for ar_cnt_row in conn.execute(
        f"SELECT step_id, type, COUNT(*) FROM artifacts WHERE scope_id IN ({target_marks}) GROUP BY step_id, type",
        target_scope_ids,
    ):
        st_id_k = int(ar_cnt_row[0] or 0)
        a_type_k = str(ar_cnt_row[1] or "")
        cnt_k = int(ar_cnt_row[2] or 0)
        if a_type_k == "evidence":
            total_raw_evidence += cnt_k
            raw_ev_cnt_by_step[st_id_k] = raw_ev_cnt_by_step.get(st_id_k, 0) + cnt_k
        elif a_type_k in _DELIVERABLE_ARTIFACT_TYPES:
            deliverable_cnt_by_step[st_id_k] = deliverable_cnt_by_step.get(st_id_k, 0) + cnt_k

    coord_member = next(
        (m for m in members if m["avatar_role"] == "coordinator" and m["group"] != "retired"),
        None,
    ) or next((m for m in members if m["avatar_role"] == "coordinator"), None)
    center_assignee = coord_member["session"] if coord_member else ""
    member_by_session = {m["session"]: m for m in members}
    member_by_lower_name_ws = {m["name"].lower(): m["session"] for m in members if m.get("name")}

    def _enrich_workstream(ws_steps: list[dict[str, Any]], raw_member_sids: list[str]) -> tuple[list[str], list[dict[str, Any]], dict[str, Any], dict[str, Any] | None]:
        resolved_sids = list(raw_member_sids)
        for st_x in ws_steps:
            if not (st_x.get("assignee") or st_x.get("child_session")):
                nm_k = str(st_x.get("name") or "").strip().lower()
                if nm_k and nm_k in member_by_lower_name_ws:
                    resolved_sids.append(member_by_lower_name_ws[nm_k])
        dedup_sids = list(dict.fromkeys(s for s in resolved_sids if s))
        ws_members: list[dict[str, Any]] = []
        tot_calls = 0
        tot_tools = 0
        tot_tok = 0
        tot_cost = 0.0
        best_act: dict[str, Any] | None = None
        for ms in dedup_sids:
            mm = member_by_session.get(ms)
            if not mm:
                continue
            w_lbl = str(mm.get("waiting_on") or "").lstrip("@")
            m_act = mm.get("live_activity")
            ws_members.append(
                {
                    "session": ms,
                    "name": mm["name"],
                    "avatar_role": mm["avatar_role"],
                    "state": mm["state"],
                    "display_state": mm["display_state"],
                    "triage_tier": mm.get("triage_tier") or "standby",
                    "waiting_on_label": w_lbl,
                    "waiting_on_workers": list(mm.get("waiting_on_workers") or ()),
                    "activity_kind": mm.get("activity_kind") or "standby",
                    "activity_detail": mm.get("activity_detail") or "",
                    "tool_name": mm.get("tool_name") or "",
                    "thinking_since_ts": mm.get("thinking_since_ts"),
                    "badges": list(mm.get("badges") or ()),
                    "live_activity": m_act,
                }
            )
            mt = mm.get("telemetry") or {}
            tot_calls += int(mt.get("calls") or 0)
            tot_tools += int(mt.get("tool_calls") or 0)
            tot_tok += int(mt.get("tokens") or 0)
            tot_cost += float(mt.get("cost_usd") or 0.0)
            if m_act is not None:
                if best_act is None or (best_act.get("kind") == "thinking" and m_act.get("kind") != "thinking"):
                    best_act = m_act
        ws_tele = {
            "calls": tot_calls,
            "tool_calls": tot_tools,
            "tokens": tot_tok,
            "cost_usd": round(tot_cost, 4),
        }
        return dedup_sids, ws_members, ws_tele, best_act

    scope_worker_sids: dict[str, list[str]] = {}
    for m in members:
        if not _is_coordinator_role(str(m.get("role_profile") or "")) and m["session"] not in (center_assignee, root_owner):
            scope_worker_sids.setdefault(str(m["scope_id"]), []).append(m["session"])

    child_scopes = [sc for sc in raw_scopes if int(sc.get("depth") or 0) >= 1]
    workstreams: list[dict[str, Any]] = []
    if len(child_scopes) >= 2 and (is_all_scopes or active_scope_id == str(root_scope["scope_id"])):
        for cs in child_scopes:
            cs_id = str(cs["scope_id"])
            cs_steps = [s for s in steps if s["scope_id"] == cs_id] or [
                {
                    "id": int(x["step_id"]),
                    "name": str(x.get("name") or ""),
                    "role_profile": str(x.get("role_profile") or ""),
                    "status": str(x.get("status") or "pending"),
                    "superseded": bool(x.get("superseded")),
                    "work_packet": x.get("work_packet"),
                    "work_packet_json": x.get("work_packet_json"),
                    "escalation_json": x.get("escalation_json"),
                    "attempt": int(x.get("attempt") or 1),
                    "max_attempts": int(x.get("max_attempts") or 2),
                    "assignee": str(x.get("child_session") or ""),
                    "goal": "",
                }
                for x in steps_by_scope.get(cs_id, [])
            ]
            cs_is_cancelled = _is_scope_cancelled(cs)
            done_n, cancelled_n, tot_n = _step_counts_honest(cs_steps, scope_cancelled=cs_is_cancelled)
            s_ids = [int(x["id"]) for x in cs_steps]
            m_sids, ws_members, ws_tele, ws_act = _enrich_workstream(
                cs_steps,
                list(
                    dict.fromkeys(
                        [
                            *[str(x.get("assignee") or "") for x in cs_steps if x.get("assignee")],
                            *scope_worker_sids.get(cs_id, ()),
                        ]
                    )
                ),
            )
            ws_raw_members = [member_by_session[s] for s in m_sids if s in member_by_session]
            if cs.get("state") == "closed":
                ws_state = "cancelled" if (cs_is_cancelled or (cancelled_n > 0 and done_n < tot_n)) else "done"
                ws_has_issues, ws_issue_cnt = False, 0
            else:
                ws_state, ws_has_issues, ws_issue_cnt = _summarize_ws_state(cs_steps, ws_raw_members)
            workstreams.append(
                {
                    "id": cs_id,
                    "title": cs["label"],
                    "description": _clean_preview(cs.get("summary") or ", ".join(x["name"] for x in cs_steps[:4]), 120),
                    "state": ws_state,
                    "has_issues": ws_has_issues,
                    "issue_count": ws_issue_cnt,
                    "done": done_n,
                    "cancelled": cancelled_n,
                    "total": tot_n,
                    "scope_cancelled": cs_is_cancelled,
                    "progress": round(done_n / tot_n, 3) if tot_n else 0.0,
                    "scope_id": cs_id,
                    "is_child_scope": True,
                    "member_sessions": m_sids,
                    "members": ws_members,
                    "telemetry": ws_tele,
                    "active_activity": ws_act,
                    "step_ids": s_ids,
                    "deliverables_count": sum(deliverable_cnt_by_step.get(i, 0) for i in s_ids),
                    "raw_evidence_count": sum(raw_ev_cnt_by_step.get(i, 0) for i in s_ids),
                }
            )
    elif len(child_scopes) == 1 and not is_all_scopes and len(steps) == 1 and steps[0].get("child_scope_id"):
        st0 = steps[0]
        cs_id = str(st0["child_scope_id"])
        cs = scope_map.get(cs_id) or root_scope
        sub = st0.get("sub_progress") or {}
        done_n = int(sub.get("done") or 0)
        cancelled_n = int(sub.get("cancelled") or 0)
        tot_n = int(sub.get("total") or 0)
        cs_steps = steps_by_scope.get(cs_id, [])
        s_ids = [int(x["step_id"]) for x in cs_steps]
        m_sids, ws_members, ws_tele, ws_act = _enrich_workstream(
            cs_steps,
            list(
                dict.fromkeys(
                    [
                        *[str(x.get("child_session") or "") for x in cs_steps if x.get("child_session")],
                        *scope_worker_sids.get(cs_id, ()),
                    ]
                )
            ),
        )
        ws_raw_members = [member_by_session[s] for s in m_sids if s in member_by_session]
        cs_is_cancelled = _is_scope_cancelled(cs) or str(st0.get("status") or "").lower() in ("skipped", "cancelled", "canceled")
        if str(st0.get("status") or "").lower() == "done" or st0.get("superseded"):
            ws_state, ws_has_issues, ws_issue_cnt = ("cancelled" if (cs_is_cancelled or (cancelled_n > 0 and done_n < tot_n)) else "done"), False, 0
        elif cs_is_cancelled:
            ws_state, ws_has_issues, ws_issue_cnt = "cancelled", False, 0
        else:
            ws_state, ws_has_issues, ws_issue_cnt = _summarize_ws_state(cs_steps or steps, ws_raw_members)
        workstreams.append(
            {
                "id": cs_id,
                "title": cs["label"],
                "description": _clean_preview(st0.get("goal") or cs.get("summary") or "", 120),
                "state": ws_state,
                "has_issues": ws_has_issues,
                "issue_count": ws_issue_cnt,
                "done": done_n,
                "cancelled": cancelled_n,
                "total": tot_n,
                "scope_cancelled": cs_is_cancelled,
                "progress": round(done_n / tot_n, 3) if tot_n else 0.0,
                "scope_id": cs_id,
                "is_child_scope": True,
                "member_sessions": m_sids,
                "members": ws_members,
                "telemetry": ws_tele,
                "active_activity": ws_act,
                "step_ids": s_ids,
                "deliverables_count": sum(deliverable_cnt_by_step.get(i, 0) for i in s_ids),
                "raw_evidence_count": sum(raw_ev_cnt_by_step.get(i, 0) for i in s_ids),
            }
        )
    else:
        # Flat swarm or single-coordinator wrapper: group worker steps into semantic domain buckets
        bucket_steps = [
            s for s in steps
            if not (len(child_scopes) == 1 and s.get("child_scope_id"))
            and not _is_coordinator_role(str(s.get("role_profile") or ""))
            and not (center_assignee and s.get("assignee") == center_assignee)
        ]
        if not bucket_steps and not center_assignee:
            bucket_steps = [s for s in steps if not _is_coordinator_role(str(s.get("role_profile") or ""))]
        buckets: dict[str, dict[str, Any]] = {}
        bucket_order = ["research", "core", "ui", "integration", "docs", "verification", "general"]
        for s in bucket_steps:
            bid, btitle = _classify_workstream(s, domain_pack=active_domain_pack)
            b = buckets.setdefault(bid, {"id": bid, "title": btitle, "steps": []})
            b["steps"].append(s)

        ordered_ids = [b for b in bucket_order if b in buckets] + sorted(
            b for b in buckets if b not in bucket_order
        )
        if len(ordered_ids) > 8:
            keep = ordered_ids[:7]
            overflow = ordered_ids[7:]
            gen_bucket = buckets.setdefault("general", {"id": "general", "title": "General", "steps": []})
            for ob in overflow:
                if ob != "general":
                    gen_bucket["steps"].extend(buckets[ob]["steps"])
                    del buckets[ob]
            ordered_ids = [b for b in keep if b in buckets] + (["general"] if "general" in buckets else [])

        for bid in ordered_ids:
            b = buckets[bid]
            b_steps = b["steps"]
            done_n, cancelled_n, tot_n = _step_counts_honest(b_steps)
            s_ids = [int(x["id"]) for x in b_steps]
            m_sids, ws_members, ws_tele, ws_act = _enrich_workstream(
                b_steps,
                list(dict.fromkeys(str(x.get("assignee") or "") for x in b_steps if x.get("assignee"))),
            )
            ws_raw_members = [member_by_session[s] for s in m_sids if s in member_by_session]
            ws_state, ws_has_issues, ws_issue_cnt = _summarize_ws_state(b_steps, ws_raw_members)
            names_preview = ", ".join(x["name"] for x in b_steps[:4] if x.get("name"))
            ws_scope_id = b_steps[0]["scope_id"] if b_steps else active_scope_id
            ws_sc_row = scope_map.get(ws_scope_id) or active_row
            workstreams.append(
                {
                    "id": bid,
                    "title": b["title"],
                    "description": _clean_preview(names_preview, 120),
                    "state": ws_state,
                    "has_issues": ws_has_issues,
                    "issue_count": ws_issue_cnt,
                    "done": done_n,
                    "cancelled": cancelled_n,
                    "total": tot_n,
                    "scope_cancelled": _is_scope_cancelled(ws_sc_row) or scope_cancelled,
                    "progress": round(done_n / tot_n, 3) if tot_n else 0.0,
                    "scope_id": ws_scope_id,
                    "is_child_scope": False,
                    "member_sessions": m_sids,
                    "members": ws_members,
                    "telemetry": ws_tele,
                    "active_activity": ws_act,
                    "step_ids": s_ids,
                    "deliverables_count": sum(deliverable_cnt_by_step.get(i, 0) for i in s_ids),
                    "raw_evidence_count": sum(raw_ev_cnt_by_step.get(i, 0) for i in s_ids),
                }
            )

    # Fallback clustering for active/parked teammates whose steps have not been materialized yet
    covered_ws_sessions: set[str] = set()
    for w in workstreams:
        covered_ws_sessions.update(str(ms) for ms in (w.get("member_sessions") or ()) if ms)
    unassigned_members = [
        m for m in members
        if m["session"] not in covered_ws_sessions
        and m["session"] != center_assignee
        and m["session"] != root_owner
        and not (m["avatar_role"] == "coordinator" and m["group"] in ("retired", "settled"))
        and not (len(child_scopes) >= 2 and _is_coordinator_role(str(m.get("role_profile") or "")))
    ]
    if unassigned_members:
        ws_by_id = {str(w["id"]): w for w in workstreams if not w.get("is_child_scope")}
        fb_order = ["research", "core", "ui", "integration", "docs", "verification", "general"]
        fb_buckets: dict[str, dict[str, Any]] = {}
        for m in unassigned_members:
            bid, btitle = _classify_workstream(
                {
                    "name": m.get("name") or "",
                    "role_profile": m.get("role_profile") or "",
                    "goal": m.get("goal") or m.get("objective") or "",
                    "workstream": "",
                },
                domain_pack=active_domain_pack,
            )
            existing_w = ws_by_id.get(bid)
            if existing_w is not None:
                m_sids, ws_mems, ws_tele, ws_act = _enrich_workstream(
                    [],
                    [*list(existing_w.get("member_sessions") or ()), m["session"]],
                )
                existing_w["member_sessions"] = m_sids
                existing_w["members"] = ws_mems
                existing_w["telemetry"] = ws_tele
                if ws_act is not None:
                    existing_w["active_activity"] = ws_act
                ex_raw_mems = [member_by_session[s] for s in m_sids if s in member_by_session]
                ex_steps = [step_by_id[int(sid_i)] for sid_i in (existing_w.get("step_ids") or ()) if int(sid_i) in step_by_id]
                ex_st, ex_hi, ex_ic = _summarize_ws_state(ex_steps, ex_raw_mems)
                existing_w["state"] = ex_st
                existing_w["has_issues"] = ex_hi
                existing_w["issue_count"] = ex_ic
                continue
            b = fb_buckets.setdefault(bid, {"id": bid, "title": btitle, "members": []})
            b["members"].append(m)

        fb_ids = [b for b in fb_order if b in fb_buckets] + sorted(
            b for b in fb_buckets if b not in fb_order
        )
        for bid in fb_ids:
            b = fb_buckets[bid]
            bmems = b["members"]
            m_sids, ws_mems, ws_tele, ws_act = _enrich_workstream(
                [],
                [m["session"] for m in bmems],
            )
            fb_issues = sum(
                1 for m in bmems
                if m["group"] not in ("retired", "settled") and (m["state"] == "error" or m.get("display_state") == "waiting_escalation")
            )
            if any(m["state"] == "active" for m in bmems):
                fb_state = "active"
            elif fb_issues > 0:
                fb_state = "blocked"
            elif any(m["state"] == "waiting" for m in bmems):
                fb_state = "waiting"
            elif bmems and all(m["group"] in ("retired", "settled") for m in bmems):
                fb_state = "cancelled" if scope_cancelled else "done"
            else:
                fb_state = "queued"
            tot_m = len(bmems)
            done_m = 0 if scope_cancelled else sum(1 for m in bmems if m["group"] in ("retired", "settled"))
            cancelled_m = sum(1 for m in bmems if m["group"] in ("retired", "settled")) if scope_cancelled else 0
            workstreams.append(
                {
                    "id": bid,
                    "title": b["title"],
                    "description": _clean_preview(", ".join(m["name"] for m in bmems[:4] if m.get("name")), 120),
                    "state": fb_state,
                    "has_issues": fb_issues > 0,
                    "issue_count": fb_issues,
                    "done": done_m,
                    "cancelled": cancelled_m,
                    "total": tot_m,
                    "scope_cancelled": scope_cancelled,
                    "progress": round(done_m / tot_m, 3) if tot_m else 0.0,
                    "scope_id": bmems[0].get("scope_id") or active_scope_id,
                    "is_child_scope": False,
                    "member_sessions": m_sids,
                    "members": ws_mems,
                    "telemetry": ws_tele,
                    "active_activity": ws_act,
                    "step_ids": [],
                    "deliverables_count": 0,
                    "raw_evidence_count": 0,
                }
            )

    ws_ids_by_member: dict[str, list[str]] = {}
    ws_id_by_step: dict[int, str] = {}
    child_scope_ws_ids: dict[str, list[str]] = {}
    for w in workstreams:
        wid = str(w["id"])
        for ms in (w.get("member_sessions") or ()):
            if ms:
                ws_ids_by_member.setdefault(str(ms), []).append(wid)
        for sid_w in (w.get("step_ids") or ()):
            ws_id_by_step.setdefault(int(sid_w), wid)
        if w.get("is_child_scope") and w.get("scope_id"):
            child_scope_ws_ids.setdefault(str(w["scope_id"]), []).append(wid)

    ws_title_by_id = {str(w["id"]): str(w.get("title") or "") for w in workstreams}
    for m in members:
        m_ws = list(dict.fromkeys(ws_ids_by_member.get(m["session"], ())))
        if (
            not m_ws
            and m["scope_id"] in child_scope_ws_ids
            and not _is_coordinator_role(str(m.get("role_profile") or ""))
            and m["session"] not in (center_assignee, root_owner)
        ):
            m_ws = list(child_scope_ws_ids[m["scope_id"]])
        m["workstream_ids"] = m_ws
        m["workstream_id"] = m_ws[0] if m_ws else ""
        if m["workstream_id"] and ws_title_by_id.get(m["workstream_id"]):
            pod_lbl = ws_title_by_id[m["workstream_id"]]
        elif int(m.get("scope_depth") or 0) > 0 and m.get("scope_label"):
            pod_lbl = str(m["scope_label"])
        elif m.get("is_lead") or m.get("avatar_role") in ("primary", "coordinator", "lead"):
            pod_lbl = "Command"
        else:
            pod_lbl = "General"
        m["pod_label"] = pod_lbl[:64]

    for msg in messages:
        msg_ws: list[str] = []
        m_sc = str(msg.get("scope_id") or "")
        if m_sc in child_scope_ws_ids:
            msg_ws.extend(child_scope_ws_ids[m_sc])
        sender_c = str(msg.get("sender_canonical") or msg.get("sender_session") or "")
        if sender_c in ws_ids_by_member:
            msg_ws.extend(ws_ids_by_member[sender_c])
        to_c = str(msg.get("to_canonical") or msg.get("to_session") or "")
        if to_c in ws_ids_by_member:
            msg_ws.extend(ws_ids_by_member[to_c])
        v_step = int(msg.get("verdict_of_step") or 0)
        if v_step in ws_id_by_step:
            msg_ws.append(ws_id_by_step[v_step])
        for mention in _MENTION_RE.findall(str(msg.get("body") or "")):
            msess = member_by_lower_name_ws.get(mention.lower())
            if msess and msess in ws_ids_by_member:
                msg_ws.extend(ws_ids_by_member[msess])
        dedup_ws = list(dict.fromkeys(w_id for w_id in msg_ws if w_id))
        msg["workstream_ids"] = dedup_ws
        msg["workstream_id"] = dedup_ws[0] if dedup_ws else ""

    # Team preview (coordinator + leads + up to 3 active/recent members)
    team_preview: list[dict[str, Any]] = []
    seen_preview: set[str] = set()
    prioritized_members = sorted(
        members,
        key=lambda m: (
            0 if m["avatar_role"] in ("primary", "coordinator", "lead") else 1,
            0 if m["state"] == "active" else 1,
            -(m["last_seq"] or 0),
        ),
    )
    for m in prioritized_members[:5]:
        if m["session"] in seen_preview:
            continue
        seen_preview.add(m["session"])
        team_preview.append(
            {
                "session": m["session"],
                "name": m["name"],
                "role_profile": m["role_profile"],
                "friendly_role": m.get("friendly_role") or _friendly_role_label(m["role_profile"], m["avatar_role"]),
                "avatar_role": m["avatar_role"],
                "state": m["state"],
                "display_state": m["display_state"],
                "triage_tier": m.get("triage_tier") or "standby",
                "activity_kind": m.get("activity_kind") or "standby",
                "activity_detail": m.get("activity_detail") or "",
                "tool_name": m.get("tool_name") or "",
                "thinking_since_ts": m.get("thinking_since_ts"),
                "waiting_on_workers": list(m.get("waiting_on_workers") or ()),
                "badges": list(m.get("badges") or ()),
                "live_activity": m["live_activity"],
                "telemetry": m["telemetry"],
                "last_message_preview": m["last_message_preview"] or m["objective"],
                "last_seq": m["last_seq"],
            }
        )

    deliverables = [
        a for a in artifacts if a.get("type") in _DELIVERABLE_ARTIFACT_TYPES
    ]
    claims_summary = _build_overview_claims_summary(claims, deliverables, total_raw_evidence)
    claims_summary["history"] = claim_history[:25]
    claims_summary["history_count"] = len(claim_history)

    # Unified deduplicated ADE Files & Locks slice (per v12.0.0 contract; omit internal scratch claims & scope prefixes)
    file_locks = []
    for cl in claims:
        if _is_internal_scratch_claim(cl["item"]):
            continue
        disp_lock = cl.get("display_item") or _clean_claim_display_path(cl["item"])
        file_locks.append(
            {
                "item": disp_lock,
                "path": disp_lock,
                "display_path": disp_lock,
                "scope_id": cl["scope_id"],
                "scope_label": cl["scope_label"],
                "holder": cl["holder"],
                "holder_session": cl["holder_session"],
                "holder_label": cl["holder_label"],
                "expires_in": cl["expires_in"],
                "heartbeat_ts": cl.get("heartbeat_ts"),
                "ts": cl.get("ts"),
            }
        )
    file_items: list[dict[str, Any]] = []
    seen_file_sha_stem: set[tuple[str, str]] = set()
    seen_file_ref: set[tuple[str, str, str]] = set()
    for a in artifacts:
        a_type_l = str(a.get("type") or "").strip().lower()
        name_k = str(a.get("name") or "")
        # Exclude internal context_pack (brief:*) and raw auto-captured shell evidence from Files tab
        if a_type_l in ("context_pack", "evidence") or name_k.strip().lower().startswith("brief:"):
            continue
        sha_k = str(a.get("sha256") or "").strip().lower()
        path_k = str(a.get("path") or "")
        uri_k = str(a.get("uri") or "")
        stem_k = _normalized_artifact_stem(name_k, path_k)
        if sha_k and stem_k:
            seen_file_sha_stem.add((sha_k, stem_k))
        seen_file_ref.add((path_k.lower(), uri_k.lower(), name_k.lower()))
        fi_body = str(a.get("body") or "")
        fi_trunc = bool(a.get("truncated"))
        if int(a["id"]) in files_prose_map:
            fi_body, fi_trunc = files_prose_map[int(a["id"])]
        file_items.append(
            {
                "id": a["id"],
                "name": name_k,
                "friendly_kind": a.get("friendly_kind") or _friendly_kind_label(str(a.get("kind") or ""), str(a.get("type") or "")),
                "kind": str(a.get("kind") or "file"),
                "category": str(a.get("category") or "diff"),
                "type": str(a.get("type") or "file"),
                "mime": str(a.get("mime") or ""),
                "sha256": str(a.get("sha256") or ""),
                "bytes": int(a.get("bytes") or 0),
                "path": path_k,
                "uri": uri_k,
                "step_id": int(a.get("step_id") or 0),
                "producer_label": str(a.get("producer_label") or ""),
                "lock_holder": str(a.get("lock_holder") or ""),
                "annotations_count": int(a.get("annotations_count") or 0),
                "created_ts": a.get("created_ts"),
                "scope_id": str(a.get("scope_id") or ""),
                "scope_label": str(a.get("scope_label") or ""),
                "version": int(a.get("version") or 1),
                "body": fi_body,
                "body_len": int(a.get("body_len") or 0),
                "truncated": fi_trunc,
                "meta": a.get("meta"),
            }
        )
    for m_att in reversed(timeline_messages):
        for att_idx, att in enumerate(m_att.get("attachments") or ()):
            if not isinstance(att, dict):
                continue
            sha_k = str(att.get("sha256") or "").strip().lower()
            path_k = str(att.get("path") or "").strip()
            uri_k = str(att.get("uri") or "").strip()
            name_k = _clean_artifact_name(str(att.get("name") or ""), path_k)
            a_kind = _infer_attachment_kind(
                mime=str(att.get("mime") or ""),
                raw_kind=str(att.get("kind") or ""),
                name=name_k,
                uri=uri_k,
                path=path_k,
            )
            if a_kind in ("context_pack", "evidence") or name_k.strip().lower().startswith("brief:"):
                continue
            stem_k = _normalized_artifact_stem(name_k, path_k)
            if sha_k and stem_k and (sha_k, stem_k) in seen_file_sha_stem:
                continue
            ref_k = (path_k.lower(), uri_k.lower(), name_k.lower())
            if ref_k in seen_file_ref:
                continue
            if sha_k and stem_k:
                seen_file_sha_stem.add((sha_k, stem_k))
            seen_file_ref.add(ref_k)
            art_ref_id = int(att.get("artifact_id") or 0)
            att_cat = "image" if a_kind == "image" else ("check" if a_kind == "verdict" else ("note" if a_kind in ("note", "report", "scope_digest") else "diff"))
            file_items.append(
                {
                    "id": art_ref_id if art_ref_id > 0 else f"msg-{m_att['db_id']}-{att_idx}",
                    "name": name_k,
                    "friendly_kind": _friendly_kind_label(a_kind, ""),
                    "kind": a_kind,
                    "category": att_cat,
                    "type": a_kind,
                    "mime": str(att.get("mime") or ""),
                    "sha256": str(att.get("sha256") or ""),
                    "bytes": int(att.get("bytes") or 0),
                    "path": path_k,
                    "uri": uri_k,
                    "step_id": int(m_att.get("verdict_of_step") or 0),
                    "producer_label": str(m_att.get("sender_label") or ""),
                    "lock_holder": _lookup_lock_holder(path_k, uri_k, name_k),
                    "annotations_count": int(ann_counts_by_art.get(art_ref_id, 0)),
                    "created_ts": m_att.get("ts"),
                    "scope_id": str(m_att.get("scope_id") or ""),
                    "scope_label": str(m_att.get("scope_label") or ""),
                    "version": 1,
                    "body": "",
                    "body_len": int(att.get("bytes") or 0),
                    "truncated": False,
                    "meta": {},
                }
            )
    files_counts = {
        "all": len(file_items),
        "images": sum(1 for fi in file_items if fi["kind"] == "image"),
        "notes": sum(1 for fi in file_items if fi.get("category") == "note"),
        "diffs": sum(
            1 for fi in file_items
            if fi["type"] != "evidence"
            and fi.get("category") != "note"
            and fi["kind"] in ("diff", "delta", "file", "log", "scope_digest", "context_pack")
        ),
        "checks": sum(1 for fi in file_items if fi["type"] == "evidence" or fi["kind"] in ("verdict", "evidence")),
    }
    files_payload = {
        "items": file_items,
        "locks": file_locks,
        "counts": files_counts,
    }

    # Blackboard slice: open/resolved decisions, contracts, shared facts, blinded/converged reviews, checks
    bb_facts: list[dict[str, Any]] = []
    if "facts" in existing_tables:
        for fr in conn.execute(
            f"SELECT id, scope_id, project_key, namespace, key, value_json, kind, confidence, status, "
            f"author_session, author_name, evidence_ref, supersedes_id, created_ts "
            f"FROM facts WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 100",
            target_scope_ids,
        ).fetchall():
            fd = dict(fr)
            au_sess = str(fd.get("author_session") or "")
            au_name = str(fd.get("author_name") or "")
            au_label = _resolve_label(au_sess, au_name) if (au_sess or au_name) else "system"
            bb_facts.append(
                {
                    "id": int(fd["id"]),
                    "scope_id": str(fd["scope_id"]),
                    "project_key": str(fd.get("project_key") or ""),
                    "namespace": str(fd.get("namespace") or "workspace"),
                    "key": str(fd.get("key") or ""),
                    "value": _json_load(fd.get("value_json"), {}),
                    "kind": str(fd.get("kind") or "env"),
                    "confidence": float(fd.get("confidence") if fd.get("confidence") is not None else 0.8),
                    "status": str(fd.get("status") or "active"),
                    "author_session": au_sess,
                    "author_label": au_label,
                    "evidence_ref": str(fd.get("evidence_ref") or ""),
                    "supersedes_id": int(fd.get("supersedes_id") or 0),
                    "created_ts": fd.get("created_ts"),
                }
            )

    bb_reviews: list[dict[str, Any]] = []
    if "reviews" in existing_tables:
        eff_viewer_rev = (viewer or "").strip() or root_owner
        rev_candidates = normalize_viewer_aliases(eff_viewer_rev, *(viewer_aliases or ()))
        viewer_rev_aliases: set[str] = set(rev_candidates)
        roster_aliases_map: dict[str, set[str]] = {}
        roster_handles_map: dict[str, set[str]] = {}
        for rr_m in all_roster_rows:
            cs_r = str(rr_m["child_session"] or "").strip()
            tip_r = str(rr_m["tip_session_id"] or "").strip()
            sub_r = str(rr_m["subagent_id"] or "").strip() if "subagent_id" in roster_cols else ""
            rn_r = str(rr_m["role_name"] or "").strip()
            alias_grp = {x for x in (cs_r, tip_r, sub_r) if x}
            for x in alias_grp:
                roster_aliases_map.setdefault(x, set()).update(alias_grp)
                if rn_r:
                    roster_handles_map.setdefault(x, set()).add(rn_r)
            if any(cand in alias_grp for cand in rev_candidates):
                viewer_rev_aliases.update(alias_grp)
        for cand_v in list(viewer_rev_aliases):
            canon_v = tip_to_canonical.get(cand_v, "")
            if canon_v:
                viewer_rev_aliases.add(canon_v)
                viewer_rev_aliases.update(roster_aliases_map.get(canon_v, set()))
        for rr_v in conn.execute(
            f"SELECT id, scope_id, artifact_ref, author_session, author_name, rubric_json, reviewers_json, "
            f"quorum_json, blind, round, max_rounds, state, votes_json, crs_json, created_ts, updated_ts "
            f"FROM reviews WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 50",
            target_scope_ids,
        ).fetchall():
            rd = dict(rr_v)
            au_sess = str(rd.get("author_session") or "")
            au_name = str(rd.get("author_name") or "")
            raw_votes = _json_load(rd.get("votes_json"), [])
            if not isinstance(raw_votes, list):
                raw_votes = []
            raw_crs = _json_load(rd.get("crs_json"), [])
            if not isinstance(raw_crs, list):
                raw_crs = []
            cur_round = int(rd.get("round") or 1)
            cur_round_votes = [v for v in raw_votes if isinstance(v, dict) and int(v.get("round") or 1) == cur_round]
            is_blind = bool(int(rd.get("blind") if rd.get("blind") is not None else 1))
            r_state = str(rd.get("state") or "open").lower()
            is_sealed = is_blind and r_state == "open"
            vis_votes, vis_crs = _redact_sealed_review_data(
                raw_votes,
                raw_crs,
                is_sealed=is_sealed,
                viewer_aliases=viewer_rev_aliases,
                review_author_session=au_sess,
                session_aliases_map=roster_aliases_map,
                session_handles_map=roster_handles_map,
            )
            bb_reviews.append(
                {
                    "id": int(rd["id"]),
                    "scope_id": str(rd["scope_id"]),
                    "artifact_ref": str(rd.get("artifact_ref") or ""),
                    "author_session": au_sess,
                    "author_label": _resolve_label(au_sess, au_name) if (au_sess or au_name) else "system",
                    "rubric": _json_load(rd.get("rubric_json"), []),
                    "reviewers": _json_load(rd.get("reviewers_json"), []),
                    "quorum": _json_load(rd.get("quorum_json"), {}),
                    "blind": is_blind,
                    "sealed": is_sealed,
                    "round": cur_round,
                    "max_rounds": int(rd.get("max_rounds") or 2),
                    "state": r_state,
                    "votes_count": len(cur_round_votes),
                    "votes": vis_votes,
                    "change_requests": vis_crs,
                    "created_ts": rd.get("created_ts"),
                    "updated_ts": rd.get("updated_ts"),
                }
            )

    bb_contracts: list[dict[str, Any]] = []
    for va_src_lbl, va_src in (("scope", va), ("root", root_va)):
        if not isinstance(va_src, dict):
            continue
        for c_fld, c_title in (
            ("constraints", "Constraints"),
            ("contracts", "Contracts"),
            ("acceptance", "Acceptance Criteria"),
            ("deliverables", "Deliverables"),
            ("non_goals", "Non-Goals"),
        ):
            val = va_src.get(c_fld)
            if val:
                txt = json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)
                key_dupe = f"{c_fld}:{txt}"
                if not any(c.get("_k") == key_dupe for c in bb_contracts):
                    bb_contracts.append(
                        {
                            "id": f"va-{va_src_lbl}-{c_fld}",
                            "title": c_title,
                            "body": txt,
                            "kind": "vision_anchor",
                            "source": va_src_lbl,
                            "author_label": root_label,
                            "seq": 0,
                            "scope_id": active_scope_id,
                            "ts": active_row.get("created_ts"),
                            "_k": key_dupe,
                        }
                    )
    for c_item in bb_contracts:
        c_item.pop("_k", None)

    pinned_src = list(timeline_messages)
    if total_messages > FEED_LIMIT and "pinned" in msg_cols:
        seen_pin_ids = {int(m["db_id"]) for m in pinned_src}
        extra_pin_rows = conn.execute(
            f"SELECT {msg_select_cols} FROM messages WHERE scope_id IN ({target_marks}) AND COALESCE(pinned,0)!=0 ORDER BY id DESC LIMIT 50",
            target_scope_ids,
        ).fetchall()
        missing_pin_rows = [r for r in extra_pin_rows if int(r["id"]) not in seen_pin_ids]
        if missing_pin_rows:
            extra_pins, _ = _hydrate_msg_rows(missing_pin_rows)
            pinned_src.extend(extra_pins)
    for pm in pinned_src:
        if pm.get("pinned"):
            bb_contracts.append(
                {
                    "id": f"pin-{pm['seq']}",
                    "title": f"Pinned by @{pm['sender_label']}",
                    "body": _clean_preview(pm["body"], 240),
                    "kind": "pinned_message",
                    "source": "board",
                    "author_label": pm["sender_label"],
                    "seq": pm["seq"],
                    "scope_id": pm["scope_id"],
                    "ts": pm.get("ts"),
                }
            )
    for ft in bb_facts:
        if ft["status"] == "active" and (ft["namespace"] == "contracts" or ft["kind"] == "contract"):
            val = ft["value"]
            val_txt = json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)
            bb_contracts.append(
                {
                    "id": f"fact-{ft['id']}",
                    "title": ft["key"],
                    "body": val_txt,
                    "kind": "fact_contract",
                    "source": "memory",
                    "author_label": ft["author_label"],
                    "seq": 0,
                    "scope_id": ft["scope_id"],
                    "ts": ft.get("created_ts"),
                }
            )

    steps_with_checks = {int(c["step_id"]) for c in check_items_raw if int(c.get("step_id") or 0) > 0}
    bb_check_items = list(check_items_raw[:50])
    for st_chk in steps:
        if st_chk.get("superseded"):
            continue
        if (st_chk.get("requires_verdict") or st_chk.get("evidence_cmd")) and int(st_chk["id"]) not in steps_with_checks:
            raw_s = str(st_chk.get("status") or "pending").lower()
            c_st = "passed" if raw_s == "done" else ("failed" if raw_s in ("failed", "blocked") else "pending")
            bb_check_items.append(
                {
                    "id": f"step-{st_chk['id']}",
                    "step_id": int(st_chk["id"]),
                    "scope_id": st_chk["scope_id"],
                    "name": st_chk["name"] or st_chk.get("friendly_role") or f"Task #{st_chk['id']}",
                    "kind": "gate",
                    "status": c_st,
                    "cmd": str(st_chk.get("evidence_cmd") or "")[:140],
                    "exit_code": None,
                    "producer_label": st_chk.get("assignee_label") or "",
                    "created_ts": st_chk.get("ended_ts") or st_chk.get("started_ts"),
                }
            )
    bb_checks = {
        "summary": {
            "total": len(bb_check_items),
            "passed": sum(1 for c in bb_check_items if c.get("status") == "passed"),
            "failed": sum(1 for c in bb_check_items if c.get("status") == "failed"),
            "pending": sum(1 for c in bb_check_items if c.get("status") in ("pending", "unknown")),
        },
        "items": bb_check_items[:50],
    }
    blackboard_payload = {
        "open_decisions": sorted([*human_escalations, *internal_escalations], key=lambda d: int(d.get("seq") or 0)),
        "resolved_decisions": sorted([r for r in escalations_resolved if r.get("resolved")], key=lambda d: int(d.get("seq") or 0)),
        "contracts": bb_contracts,
        "facts": bb_facts,
        "reviews": bb_reviews,
        "checks": bb_checks,
    }

    overview = {
        "goal": goal,
        "goal_title": goal_title,
        "goal_subtitle": goal_subtitle,
        "vision_anchor": va or root_va,
        "scope_cancelled": scope_cancelled,
        "summary_progress": summary_progress,
        "workstreams": workstreams,
        "team_preview": team_preview,
        "claims_summary": claims_summary,
        "cache_hit_pct": cache_efficiency["cache_hit_pct"],
        "telemetry_summary": cache_efficiency,
        "tasks": overview_tasks,
        "threads": overview_threads,
        "needs_you": needs_you,
    }

    # Viewer identity & unread
    eff_viewer = (viewer or "").strip() or root_owner
    eff_viewer_aliases = set(normalize_viewer_aliases(eff_viewer, *(viewer_aliases or ())))
    is_primary = bool(eff_viewer_aliases & root_owner_aliases) or (bool(eff_viewer) and eff_viewer in root_owner_aliases)
    viewer_role = "primary" if is_primary else "child"
    for m in members:
        if m["session"] == eff_viewer or m["session"] in eff_viewer_aliases:
            viewer_role = m["role"]
            break
    if viewer_role == "child" and (eff_viewer == active_row.get("owner_session") or active_row.get("owner_session") in eff_viewer_aliases):
        viewer_role = "coordinator" if int(active_row.get("depth") or 0) > 0 else "primary"
    viewer_self_ids = sorted(x for x in ((eff_viewer_aliases | {eff_viewer} | root_owner_aliases) if is_primary else (eff_viewer_aliases | {eff_viewer})) if x) or [""]
    viewer_last_read = max((cursor_max_by_session.get(k, 0) for k in viewer_self_ids), default=0)
    self_marks = ",".join("?" * len(viewer_self_ids))
    viewer_unread = int(
        conn.execute(
            f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({target_marks}) AND id>? "
            f"AND sender_session NOT IN ({self_marks}) "
            f"AND (to_session IS NULL OR to_session='' OR to_session IN ({self_marks}))",
            (*target_scope_ids, viewer_last_read, *viewer_self_ids, *viewer_self_ids),
        ).fetchone()[0]
    )

    members_active = sum(1 for m in members if m["state"] == "active")
    members_pending = sum(1 for s in steps if s["status"] == "pending")
    steps_done_cnt, steps_cancelled_cnt, steps_live_total = _step_counts_honest(steps, scope_cancelled=scope_cancelled)
    if closed:
        run_status = "cancelled" if scope_cancelled else "closed"
    elif not members and not steps:
        run_status = "empty"
    elif members_active > 0 or any(s["status"] == "active" for s in steps):
        run_status = "running"
    elif (
        steps
        and (scope_cancelled or (steps_cancelled_cnt > 0 and steps_done_cnt == 0))
        and (steps_done_cnt + steps_cancelled_cnt) >= steps_live_total
    ):
        run_status = "cancelled"
    elif steps and steps_done_cnt >= steps_live_total and steps_live_total > 0:
        run_status = "done"
    else:
        run_status = "idle"

    # Compute verified badges & mission phase HUD strictly from SQLite/telemetry
    review_crs_by_author: dict[str, int] = {}
    for rv in bb_reviews:
        if rv.get("sealed"):
            continue
        for cr_item in (rv.get("change_requests") or ()):
            if isinstance(cr_item, dict):
                r_sess = str(cr_item.get("reviewer_session") or cr_item.get("author_session") or "")
                canon_r = tip_to_canonical.get(r_sess, r_sess)
                if canon_r:
                    review_crs_by_author[canon_r] = review_crs_by_author.get(canon_r, 0) + 1
    contracts_by_author: dict[str, int] = {}
    for c_item in bb_contracts:
        a_lbl_c = str(c_item.get("author_label") or "").strip().lower()
        for mem in members:
            if mem["name"].lower() == a_lbl_c:
                contracts_by_author[mem["session"]] = contracts_by_author.get(mem["session"], 0) + 1
    verif_summary: dict[str, Any] = {
        "has_writer_steps": False,
        "has_judge_pass": False,
        "has_converged_review": False,
        "writer_steps": [],
        "judge_pass_steps": [],
        "converged_review_ids": [],
    }
    try:
        bus_mod = _bus or load_bus()
        sv_fn = getattr(bus_mod, "scope_verification_summary", None) if bus_mod is not None else None
        if callable(sv_fn):
            sv_scope = str(root_scope["scope_id"] if is_all_scopes else active_scope_id)
            sv_res = sv_fn(conn, sv_scope)
            if isinstance(sv_res, dict):
                verif_summary = sv_res
    except Exception:
        pass
    judge_pass_steps = list(verif_summary.get("judge_pass_steps") or ())
    converged_review_ids = list(verif_summary.get("converged_review_ids") or ())
    judge_pass_set = {str(x) for x in judge_pass_steps}
    closed_by_val = str(active_row.get("closed_by") or root_scope.get("closed_by") or "").strip().lower()
    is_forced_close = closed_by_val == "forced"
    independently_verified = bool(
        (verif_summary.get("has_judge_pass") or verif_summary.get("has_converged_review"))
        and not is_forced_close
    )

    non_sup_steps_all = [s for s in steps if not s.get("superseded")]
    run_done_or_shipped = bool(run_status in ("done", "closed") and not scope_cancelled)
    for mem in members:
        m_sid = mem["session"]
        mem_non_sup = [s for s in member_steps_map.get(m_sid, []) if not _step_is_superseded(s)]
        vo = verdict_outcomes_by_producer.get(m_sid, {})
        mem_step_verified = False
        for s in mem_non_sup:
            s_nm = str(s.get("name") or s.get("lane_key") or f"step-{int(s.get('step_id') or 0)}")
            if s_nm in judge_pass_set or f"{s_nm}:verdict" in judge_pass_set:
                mem_step_verified = True
                break
        mem["badges"] = _compute_member_badges(
            mem,
            non_sup_steps=mem_non_sup,
            tool_stats=live_tool_stats.get(m_sid) or {},
            checks_stats=checks_by_producer.get(m_sid) or {},
            deliverables_cnt=deliverables_by_producer.get(m_sid, 0),
            research_notes_cnt=research_notes_by_producer.get(m_sid, 0),
            verdict_passed_cnt=int(vo.get("passed") or 0),
            verdict_failed_cnt=int(vo.get("failed") or 0),
            review_crs_cnt=review_crs_by_author.get(m_sid, 0),
            contract_cnt=contracts_by_author.get(m_sid, 0),
            team_steps_total=steps_live_total,
            run_done_or_shipped=run_done_or_shipped,
            step_verified_by_judge=mem_step_verified,
            independently_verified=independently_verified,
            is_forced_close=is_forced_close,
        )
    for tp in team_preview:
        mm_tp = member_by_session.get(str(tp.get("session") or ""))
        if mm_tp is not None:
            tp["badges"] = list(mm_tp.get("badges") or ())
    for ws in workstreams:
        for wm in (ws.get("members") or ()):
            mm_ws = member_by_session.get(str(wm.get("session") or ""))
            if mm_ws is not None:
                wm["badges"] = list(mm_ws.get("badges") or ())

    mission_phase = _compute_mission_phase(
        now=now,
        run_status=run_status,
        scope_cancelled=scope_cancelled,
        steps=steps,
        steps_done=steps_done_cnt,
        steps_total=steps_live_total,
        bb_checks=bb_checks,
        bb_reviews=bb_reviews,
        members=members,
        summary_progress=summary_progress,
        active_row=active_row,
        goal=goal,
        verif_summary=verif_summary,
    )
    overview["mission_phase"] = mission_phase
    overview["swarm_badges"] = _compute_swarm_badges(
        run_status=run_status,
        scope_cancelled=scope_cancelled,
        steps_done=steps_done_cnt,
        steps_total=steps_live_total,
        non_sup_steps=non_sup_steps_all,
        members=members,
        live_tool_stats=live_tool_stats,
        bb_checks=bb_checks,
        bb_reviews=bb_reviews,
        bb_contracts=bb_contracts,
        bb_facts=bb_facts,
        deliverables=deliverables,
        workstreams=workstreams,
        failed_verdicts_total=failed_verdicts_total,
        reviews_passed=int(mission_phase.get("reviews_passed") or 0),
        total_research_notes=total_research_notes,
        independently_verified=independently_verified,
        judge_pass_steps=judge_pass_steps,
        converged_review_ids=converged_review_ids,
    )

    waiting_steps = sum(1 for s in steps if s["status"] == "waiting")
    need_decisions = len(human_escalations) + len(internal_escalations)
    verdict_req_done = [s for s in steps if s["status"] == "done" and s["requires_verdict"]]
    unverified_cnt = sum(1 for s in verdict_req_done if s["id"] not in verdict_steps)
    repeated_cnt = sum(1 for s in steps if s["attempt"] > 1)

    metrics = {
        "steps": {
            "total": len(steps),
            "done": steps_done_cnt,
            "cancelled": steps_cancelled_cnt,
            "active": sum(1 for s in steps if s["status"] == "active"),
            "waiting": waiting_steps,
            "failed": sum(1 for s in steps if s["status"] in ("failed", "blocked") and not s.get("superseded")),
        },
        "unverified_completion_rate": (
            round(unverified_cnt / len(verdict_req_done), 3) if verdict_req_done else None
        ),
        "redundant_work_rate": round(repeated_cnt / len(steps), 3) if steps else None,
        "cache_hit_pct": cache_efficiency["cache_hit_pct"],
    }

    # Graph payload (Hive clusters + Mentions arcs + Timeline scrubber)
    if coord_member:
        center_id = coord_member["session"]
        center_session = coord_member["session"]
        center_label = coord_member["name"]
        center_avatar = "coordinator"
        center_state = "cancelled" if (closed and scope_cancelled) else coord_member["state"]
    else:
        center_id = root_owner or "primary"
        center_session = root_owner
        center_label = root_label
        center_avatar = "primary"
        center_state = "cancelled" if (closed and scope_cancelled) else ("done" if closed else "active")

    graph_clusters = [
        {
            "id": w["id"],
            "title": w["title"],
            "state": w["state"],
            "done": w["done"],
            "cancelled": int(w.get("cancelled") or 0),
            "total": w["total"],
            "scope_cancelled": bool(w.get("scope_cancelled")),
            "scope_id": w["scope_id"],
            "member_ids": [ms for ms in w["member_sessions"] if ms != center_id],
            "step_ids": list(w["step_ids"]),
        }
        for w in workstreams
        if w.get("is_child_scope") or any(ms != center_id for ms in w["member_sessions"])
    ]

    cluster_for_member: dict[str, str] = {}
    for w in workstreams:
        for ms in w["member_sessions"]:
            cluster_for_member.setdefault(ms, w["id"])
    default_cluster_id = graph_clusters[0]["id"] if graph_clusters else "general"

    graph_nodes: list[dict[str, Any]] = []
    known_node_ids: set[str] = {center_id}
    if root_owner and root_owner != center_id:
        known_node_ids.add(root_owner)
        graph_nodes.append(
            {
                "id": root_owner,
                "session": root_owner,
                "label": root_label,
                "role_profile": "primary",
                "avatar_role": "primary",
                "cluster_id": "__authority__",
                "state": "retired" if root_closed else "active",
                "display_state": "retired" if root_closed else "working",
                "final_step_state": ("cancelled" if (root_closed and root_cancelled) else ("done" if root_closed else "active")),
                "activity_kind": ("done" if root_closed else ("blocked" if needs_you else "coordinating")),
                "activity_detail": ("Cancelled" if (root_closed and root_cancelled) else ("Completed" if root_closed else ("Needs human decision" if needs_you else "Directing swarm"))),
                "tool_name": "",
                "thinking_since_ts": None,
                "waiting_on_workers": [],
                "live_activity": None,
                "live_stream": None,
                "badges": [],
                "retired": root_closed,
                "retired_ts": root_scope.get("closed_ts"),
                "wake_count": 0,
                "waiting_on": "",
                "is_authority": True,
                "started_ts": root_scope.get("created_ts"),
                "ended_ts": root_scope.get("closed_ts") if root_closed else None,
                "last_seq": last_msg_by_sender.get(root_owner, (None, ""))[0],
                "telemetry": dict(session_tele.get(root_owner) or {"calls": 0, "tool_calls": 0, "tokens": 0, "cost_usd": 0.0}),
            }
        )
    elif root_owner:
        known_node_ids.add(root_owner)

    member_by_lower_name = {m["name"].lower(): m["session"] for m in members if m.get("name")}
    for m in members:
        if m["session"] == center_id:
            continue
        known_node_ids.add(m["session"])
        is_ret = m["group"] == "retired"
        is_settled = m["group"] in ("retired", "settled")
        ret_ts = m["stopped_ts"] if is_settled else None
        top_mem_step_id = int(
            (m.get("active_task") or {}).get("step_id")
            or ((m.get("task_history") or [{}])[0].get("step_id") or 0)
        )
        graph_nodes.append(
            {
                "id": m["session"],
                "session": m["session"],
                "label": m["name"],
                "role_profile": m["role_profile"],
                "avatar_role": m["avatar_role"],
                "cluster_id": cluster_for_member.get(m["session"], default_cluster_id),
                "state": m["state"],
                "display_state": m["display_state"],
                "triage_tier": m.get("triage_tier") or "standby",
                "dormant": m["state"] == "dormant",
                "final_step_state": m.get("final_step_state") or m["state"],
                "activity_kind": m.get("activity_kind") or "standby",
                "activity_detail": m.get("activity_detail") or "",
                "tool_name": m.get("tool_name") or "",
                "thinking_since_ts": m.get("thinking_since_ts"),
                "waiting_on_workers": list(m.get("waiting_on_workers") or ()),
                "live_activity": m.get("live_activity"),
                "live_stream": m.get("live_stream"),
                "badges": list(m.get("badges") or ()),
                "retired": is_ret,
                "retired_ts": ret_ts,
                "wake_count": m["wake_count"],
                "waiting_on": m["waiting_on"],
                "is_authority": False,
                "started_ts": m["started_ts"],
                "ended_ts": ret_ts,
                "last_seq": m["last_seq"],
                "step_id": top_mem_step_id,
                "telemetry": dict(m["telemetry"]),
            }
        )

    step_assignee_by_id = {
        s["id"]: tip_to_canonical.get(str(s["assignee"]), str(s["assignee"]))
        for s in steps
        if s.get("assignee")
    }
    step_map_by_id = {int(s["id"]): s for s in steps}
    dep_edges: list[dict[str, Any]] = []
    seen_dep_edges: set[tuple[str, str, int, int, str]] = set()
    for s in steps:
        to_sid_int = int(s["id"])
        to_sess = step_assignee_by_id.get(to_sid_int, "")
        for dep_sid_int, dep_kind in s.pop("_dep_edge_refs", ()):
            from_sess = step_assignee_by_id.get(dep_sid_int, "")
            dep_step = step_map_by_id.get(dep_sid_int)
            dep_status = str((dep_step or {}).get("status") or "").lower()
            dep_state = (
                "satisfied" if dep_status in ("done", "skipped") else (
                    "blocked" if dep_status in ("failed", "blocked") else "pending"
                )
            )
            dk = (from_sess, to_sess, dep_sid_int, to_sid_int, dep_kind)
            if dk in seen_dep_edges:
                continue
            seen_dep_edges.add(dk)
            dep_edges.append(
                {
                    "from_id": from_sess,
                    "to_id": to_sess,
                    "from_step_id": dep_sid_int,
                    "to_step_id": to_sid_int,
                    "from_label": step_names_by_id.get(dep_sid_int, f"step-{dep_sid_int}"),
                    "to_label": str(s.get("name") or f"step-{to_sid_int}"),
                    "kind": dep_kind,
                    "state": dep_state,
                }
            )
    timeline_events: list[dict[str, Any]] = []
    edge_agg: dict[tuple[str, str, str], dict[str, Any]] = {}
    for m in timeline_messages:
        from_id = m.get("sender_canonical") or m.get("sender_session") or center_id
        if from_id == "primary" and root_owner:
            from_id = root_owner
        from_label = m["sender_label"]
        raw_kind = str(m.get("kind") or "info")
        if raw_kind == "verdict":
            ev_kind = "verdict_pass" if str(m.get("body") or "").lstrip().upper().startswith("PASS") else "verdict_fail"
        else:
            ev_kind = raw_kind

        step_target = int(m.get("verdict_of_step") or 0)
        to_ids: list[str] = []
        if step_target > 0 and step_target in step_assignee_by_id:
            to_ids.append(step_assignee_by_id[step_target])
        else:
            if m.get("to_canonical"):
                to_ids.append(str(m["to_canonical"]))
            if raw_kind == "need_decision" and not to_ids:
                to_ids.append(root_owner if (from_id == center_id and root_owner) else center_id)
            else:
                for mention in _MENTION_RE.findall(str(m.get("body") or "")):
                    ml = mention.lower()
                    if ml in member_by_lower_name:
                        to_ids.append(member_by_lower_name[ml])
                    elif ml in ("primary", "owner") and root_owner:
                        to_ids.append(root_owner)
                    elif ml == "coordinator":
                        to_ids.append(center_id)
        to_ids = list(dict.fromkeys(tid for tid in to_ids if tid))
        if not to_ids:
            to_ids = [center_id]
        to_labels = [_resolve_label(tid) for tid in to_ids]
        to_id = to_ids[0]
        to_label = to_labels[0]

        timeline_events.append(
            {
                "seq": m["seq"],
                "ts": m["ts"],
                "from_id": from_id,
                "from_label": from_label,
                "to_id": to_id,
                "to_label": to_label,
                "to_ids": to_ids,
                "to_labels": to_labels,
                "kind": ev_kind,
                "audience": m.get("audience") or "",
                "step_id": step_target,
                "attachment_count": len(m.get("attachments") or ()),
                "summary": _clean_preview(m["body"], 120),
            }
        )
        for tid in to_ids:
            ek = (from_id, tid, ev_kind)
            if ek not in edge_agg:
                edge_agg[ek] = {"from_id": from_id, "to_id": tid, "kind": ev_kind, "count": 0, "last_seq": m["seq"]}
            edge_agg[ek]["count"] += 1
            edge_agg[ek]["last_seq"] = max(edge_agg[ek]["last_seq"], m["seq"])

    ev_timestamps = [float(ev["ts"]) for ev in timeline_events if ev.get("ts")]
    base_start_ts = min(ev_timestamps) if ev_timestamps else float(root_scope.get("created_ts") or 0.0)
    base_end_ts = max(ev_timestamps) if ev_timestamps else float(root_scope.get("closed_ts") or base_start_ts)
    if closed or root_closed:
        tl_end_ts = float(active_row.get("closed_ts") or root_scope.get("closed_ts") or base_end_ts or now)
    elif any(m["state"] == "active" for m in members) or any(s["status"] == "active" for s in steps):
        tl_end_ts = max(base_end_ts, now)
    else:
        max_m_end = max(
            (float(m.get("last_turn_end_ts") or m.get("stopped_ts") or m.get("last_seen_ts") or 0.0) for m in members),
            default=0.0,
        )
        tl_end_ts = max(base_end_ts, max_m_end)

    ev_by_step_last: dict[int, int] = {}
    ev_by_sender_ts: dict[str, list[tuple[float, int]]] = {}
    for ev in timeline_events:
        ev_seq = int(ev.get("seq") or 0)
        ev_st = int(ev.get("step_id") or 0)
        if ev_st > 0:
            ev_by_step_last[ev_st] = max(ev_by_step_last.get(ev_st, 0), ev_seq)
        ev_from = str(ev.get("from_id") or "")
        if ev_from and ev.get("ts") is not None:
            ev_by_sender_ts.setdefault(ev_from, []).append((float(ev["ts"]), ev_seq))

    steps_by_member_tl: dict[str, list[dict[str, Any]]] = {}
    for st in steps:
        if st.get("superseded"):
            continue
        asg_c = step_assignee_by_id.get(int(st["id"]), "")
        if asg_c:
            steps_by_member_tl.setdefault(asg_c, []).append(st)

    timeline_lanes: list[dict[str, Any]] = []
    span_timestamps: list[float] = []
    for m in members:
        m_sess = m["session"]
        m_steps_tl = sorted(
            [s for s in steps_by_member_tl.get(m_sess, ()) if s.get("started_ts") is not None],
            key=lambda s: (float(s["started_ts"]), int(s["id"])),
        )
        spans: list[dict[str, Any]] = []
        prev_end: float | None = None
        for s in m_steps_tl:
            s_start = float(s["started_ts"])
            raw_end = s.get("ended_ts")
            s_end = float(raw_end) if raw_end is not None else float(m.get("stopped_ts") if m["group"] == "retired" else tl_end_ts)
            if s_end < s_start:
                s_end = s_start
            if prev_end is not None and s_start - prev_end > 1.0:
                spans.append(
                    {
                        "kind": "waiting",
                        "start_ts": prev_end,
                        "end_ts": s_start,
                        "step_id": int(s["id"]),
                        "label": "Standby",
                        "handoff_seq": None,
                    }
                )
            st_raw = str(s.get("status") or "pending").lower()
            sp_kind = "blocked" if (st_raw in ("failed", "blocked") or _step_is_frozen(s)) else ("waiting" if st_raw == "waiting" else "active")
            h_seq: int | None = ev_by_step_last.get(int(s["id"]))
            if not h_seq:
                for ev_t, ev_q in ev_by_sender_ts.get(m_sess, ()):
                    if s_start - 2.0 <= ev_t <= s_end + 5.0:
                        h_seq = ev_q
            if not h_seq and s.get("ended_ts") is not None:
                h_seq = m.get("last_seq")
            spans.append(
                {
                    "kind": sp_kind,
                    "start_ts": s_start,
                    "end_ts": s_end,
                    "step_id": int(s["id"]),
                    "label": str(s.get("name") or s.get("goal") or s.get("friendly_role") or f"Task #{s['id']}")[:48],
                    "handoff_seq": h_seq,
                }
            )
            span_timestamps.extend((s_start, s_end))
            prev_end = max(prev_end or s_start, s_end)

        if not spans and m.get("started_ts") is not None:
            m_start = float(m["started_ts"])
            m_end = float(
                m.get("stopped_ts")
                or (m.get("last_turn_end_ts") if m["group"] != "team" or m["state"] == "waiting" else tl_end_ts)
                or tl_end_ts
                or m_start
            )
            if m_end < m_start:
                m_end = m_start
            m_kind = "blocked" if m["state"] == "error" else ("waiting" if m["state"] == "waiting" else "active")
            spans.append(
                {
                    "kind": m_kind,
                    "start_ts": m_start,
                    "end_ts": m_end,
                    "step_id": int((m.get("active_task") or {}).get("step_id") or 0),
                    "label": m.get("objective") or m["name"],
                    "handoff_seq": m.get("last_seq"),
                }
            )
            span_timestamps.extend((m_start, m_end))
        elif spans and m["state"] == "waiting" and m["group"] != "retired" and prev_end is not None and not (closed or root_closed):
            w_end = max(prev_end, tl_end_ts)
            if w_end - prev_end > 1.0:
                spans.append(
                    {
                        "kind": "waiting",
                        "start_ts": prev_end,
                        "end_ts": w_end,
                        "step_id": int((m.get("active_task") or {}).get("step_id") or 0),
                        "label": f"Waiting ({m['waiting_on']})" if m.get("waiting_on") else "Standby",
                        "handoff_seq": m.get("last_seq"),
                    }
                )
                span_timestamps.append(w_end)

        active_s = round(sum(max(0.0, float(sp["end_ts"]) - float(sp["start_ts"])) for sp in spans if sp["kind"] == "active"), 1)
        wait_s = round(sum(max(0.0, float(sp["end_ts"]) - float(sp["start_ts"])) for sp in spans if sp["kind"] in ("waiting", "blocked")), 1)
        timeline_lanes.append(
            {
                "session": m_sess,
                "label": m["name"],
                "avatar_role": m["avatar_role"],
                "role_profile": m["role_profile"],
                "state": m["state"],
                "display_state": m["display_state"],
                "spans": spans,
                "active_s": active_s,
                "wait_s": wait_s,
            }
        )

    # Critical path across non-superseded DAG steps (longest weighted duration path)
    dag_steps = [s for s in steps if not s.get("superseded")]
    dag_ids = {int(s["id"]) for s in dag_steps}
    step_weight: dict[int, float] = {}
    dag_preds: dict[int, list[int]] = {}
    dag_succs: dict[int, list[int]] = {sid_d: [] for sid_d in dag_ids}
    in_deg: dict[int, int] = {sid_d: 0 for sid_d in dag_ids}
    for s in dag_steps:
        sid_d = int(s["id"])
        if s.get("started_ts") is not None:
            e_t = float(s.get("ended_ts") or tl_end_ts or s["started_ts"])
            step_weight[sid_d] = max(1.0, e_t - float(s["started_ts"]))
        else:
            step_weight[sid_d] = 1.0
        valid_p = [int(p_id) for p_id in (s.get("depends_on") or ()) if int(p_id) in dag_ids and int(p_id) != sid_d]
        dag_preds[sid_d] = list(dict.fromkeys(valid_p))
        for p_id in dag_preds[sid_d]:
            dag_succs[p_id].append(sid_d)
            in_deg[sid_d] += 1

    q_cp = [sid_d for sid_d, deg in in_deg.items() if deg == 0]
    topo: list[int] = []
    while q_cp:
        cur_id = q_cp.pop(0)
        topo.append(cur_id)
        for nxt_id in dag_succs.get(cur_id, ()):
            in_deg[nxt_id] -= 1
            if in_deg[nxt_id] == 0:
                q_cp.append(nxt_id)
    if len(topo) < len(dag_ids):
        for sid_d in sorted(dag_ids):
            if sid_d not in topo:
                topo.append(sid_d)

    cp_dist: dict[int, float] = {}
    cp_prev: dict[int, int | None] = {}
    for sid_d in topo:
        best_p: int | None = None
        best_d = 0.0
        for p_id in dag_preds.get(sid_d, ()):
            if cp_dist.get(p_id, 0.0) > best_d:
                best_d = cp_dist[p_id]
                best_p = p_id
        cp_dist[sid_d] = best_d + step_weight[sid_d]
        cp_prev[sid_d] = best_p

    critical_path_steps: list[int] = []
    if cp_dist:
        tail_id = max(cp_dist, key=lambda k: (cp_dist[k], -k))
        seen_cp: set[int] = set()
        cur_cp: int | None = tail_id
        while cur_cp is not None and cur_cp not in seen_cp:
            seen_cp.add(cur_cp)
            critical_path_steps.append(cur_cp)
            cur_cp = cp_prev.get(cur_cp)
        critical_path_steps.reverse()

    all_tl_ts = [*ev_timestamps, *span_timestamps]
    start_ts = min(all_tl_ts) if all_tl_ts else base_start_ts
    end_ts = max(all_tl_ts) if all_tl_ts else base_end_ts
    worker_tasks = [
        t for t in overview_tasks
        if not t.get("superseded") and not (coord_member and str(t.get("role_profile") or "").lower() == "coordinator")
    ]
    center_done = sum(1 for t in worker_tasks if t["state"] == "done") if worker_tasks else summary_progress["done"]
    center_cancelled = sum(1 for t in worker_tasks if t["state"] == "cancelled") if worker_tasks else cancelled_cnt
    center_total = len(worker_tasks) if worker_tasks else summary_progress["total"]
    center_tele = (
        dict(coord_member["telemetry"])
        if coord_member
        else dict(session_tele.get(root_owner) or {"calls": 0, "tool_calls": 0, "tokens": 0, "cost_usd": 0.0})
    )
    graph_payload = {
        "scope_cancelled": scope_cancelled,
        "summary": {
            "done": center_done,
            "cancelled": center_cancelled,
            "total": center_total,
            "scope_cancelled": scope_cancelled,
        },
        "center": {
            "id": center_id,
            "session": center_session,
            "label": center_label,
            "avatar_role": center_avatar,
            "done": center_done,
            "cancelled": center_cancelled,
            "total": center_total,
            "scope_cancelled": scope_cancelled,
            "state": center_state,
            "telemetry": center_tele,
        },
        "clusters": graph_clusters,
        "nodes": graph_nodes,
        "edges": list(edge_agg.values()),
        "dep_edges": dep_edges,
        "timeline": {
            "total_posts": len(timeline_events),
            "start_ts": start_ts,
            "end_ts": end_ts,
            "span_seconds": max(0, int(float(end_ts or 0) - float(start_ts or 0))),
            "events": timeline_events,
            "lanes": timeline_lanes,
            "critical_path_steps": critical_path_steps,
        },
    }

    root_swarm_info = {
        "id": str(root_scope["root_swarm_id"]),
        "short": _short(str(root_scope["root_swarm_id"])),
        "owner": root_owner,
        "owner_short": _short(root_owner),
        "parent": root_owner,
        "parent_short": _short(root_owner),
    }

    watermark = head_seq_for_root(conn, str(root_scope["root_swarm_id"]))
    hub_rev = _event_hub_rev(str(root_scope["root_swarm_id"]))
    eff_live_rev = max(live_rev, hub_rev)
    clusters_digest = [
        (
            c.get("id"),
            c.get("title"),
            c.get("state"),
            c.get("done"),
            c.get("cancelled"),
            c.get("total"),
            tuple(c.get("member_ids") or ()),
            tuple(c.get("step_ids") or ()),
        )
        for c in graph_payload["clusters"]
    ]
    nodes_digest = [
        (
            n.get("id"),
            n.get("label"),
            n.get("avatar_role"),
            n.get("cluster_id"),
            n.get("state"),
            n.get("display_state"),
            n.get("triage_tier"),
            bool(n.get("dormant")),
            n.get("activity_kind"),
            n.get("activity_detail"),
            n.get("tool_name"),
            tuple((w.get("session") if isinstance(w, dict) else w) for w in (n.get("waiting_on_workers") or ())),
            tuple(b.get("id") for b in (n.get("badges") or ())),
            bool(n.get("retired")),
            n.get("waiting_on") or "",
            int(n.get("wake_count") or 0),
            n.get("last_seq"),
        )
        for n in graph_payload["nodes"]
    ]
    edges_digest = sorted(
        (
            e.get("from_id"),
            e.get("to_id"),
            e.get("kind"),
            int(e.get("count") or 0),
            int(e.get("last_seq") or 0),
        )
        for e in graph_payload["edges"]
    )
    dep_edges_digest = [
        (
            d.get("from_id"),
            d.get("to_id"),
            int(d.get("from_step_id") or 0),
            int(d.get("to_step_id") or 0),
            d.get("kind"),
            d.get("state"),
        )
        for d in dep_edges
    ]
    tl_events = graph_payload["timeline"]["events"]
    last_ev_seq = int(tl_events[-1]["seq"]) if tl_events else 0
    overview_claims_stable = [
        {k: v for k, v in c.items() if k != "expires_in"}
        for c in (claims_summary.get("active") or [])
    ]
    overview_for_hash = {
        **overview,
        "claims_summary": {
            **claims_summary,
            "active": overview_claims_stable,
        },
    }
    campaign_summary = _build_campaign_summary(
        conn,
        existing_tables=existing_tables,
        scope_cols=scope_cols,
        target_scope_ids=target_scope_ids,
        root_swarm_id=str(root_scope["root_swarm_id"]),
        active_scope_id=active_scope_id,
        active_row=active_row,
        root_scope=root_scope,
        artifacts=artifacts,
    )
    v19_meta = _build_v19_metadata(
        conn,
        existing_tables=existing_tables,
        target_scope_ids=target_scope_ids,
        root_swarm_id=str(root_scope["root_swarm_id"]),
        active_row=active_row,
        root_scope=root_scope,
        goal_text=str(overview.get("goal") or ""),
        steps=steps,
    )
    v20_meta = _build_v20_metadata(
        conn,
        active_scope_id=active_scope_id,
        active_row=active_row,
        root_scope=root_scope,
    )
    slice_revs = {
        "overview": _slice_hash((overview_for_hash, campaign_summary, v19_meta, v20_meta, needs_you, human_escalations, internal_escalations)),
        "board": f"{board_head_seq}:{len(messages)}:{total_messages}:{eff_board_before}",
        "members": _slice_hash([
            (
                m["session"],
                m["state"],
                m["display_state"],
                m.get("final_step_state"),
                m.get("activity_kind"),
                m.get("activity_detail"),
                m.get("tool_name"),
                m.get("thinking_since_ts"),
                m.get("waiting_on_workers"),
                m.get("badges"),
                m["triage_tier"],
                m.get("parent_scope_id"),
                m.get("workstream_id"),
                bool(m.get("is_lead")),
                m.get("pod_label"),
                m["wake_count"],
                m["last_seq"],
                m["tasks_done"],
                m["live_activity"],
                bool(m.get("live_stream")),
                (m.get("live_stream") or {}).get("phase"),
                (m.get("live_stream") or {}).get("active_tool_name"),
                (m.get("live_stream") or {}).get("active_tool_kind"),
                int((m.get("live_stream") or {}).get("active_tool_count") or 0),
                m["telemetry"],
            )
            for m in members
        ]),
        "graph": _slice_hash(
            (
                graph_payload["center"],
                clusters_digest,
                nodes_digest,
                edges_digest,
                dep_edges_digest,
                len(tl_events),
                last_ev_seq,
                timeline_lanes,
                critical_path_steps,
            )
        ),
        "files": _slice_hash(files_payload),
        "blackboard": _slice_hash(blackboard_payload),
        "activity": f"{eff_live_rev}:{_slice_hash(raw_live_activity)}",
    }
    rev = f"{board_head_seq}:{eff_live_rev}:{watermark}"

    trimmed_artifacts = _trim_artifacts_for_payload(artifacts, max_evidence=30)
    ui_prefs = _resolve_ui_prefs()
    plugin_ver = _resolve_plugin_version()
    orphaned_sessions = [m["session"] for m in members if m.get("orphaned")]
    stalled_sessions = [m["session"] for m in members if m.get("stalled")]
    eff_pending_approvals = pending_approvals_early if not (closed or root_closed) else list(v19_meta.get("pending_approvals") or [])

    return {
        "ok": True,
        "v": API_VERSION,
        "plugin_version": plugin_ver,
        "generated_at": now_iso(),
        "rev": rev,
        "live_rev": eff_live_rev,
        "slice_revs": slice_revs,
        "ui_prefs": ui_prefs,
        "campaign": campaign_summary,
        "domain_pack": v19_meta["domain_pack"],
        "audit_chain_status": v19_meta["audit_chain_status"],
        "pending_approvals": v19_meta["pending_approvals"],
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
            "head_seq": scope_bseq_max,
            "raw_head_seq": scope_msg_max,
            "board_head_seq": board_head_seq,
            "message_count": total_messages,
            "run_status": run_status,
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


def board_head_seq_for_root(conn: Any, room: str) -> int:
    """Fast read-only per-root sequential ``board_seq`` head (falls back to count for unmigrated DBs)."""
    if not room:
        return 0
    scope_rows = conn.execute("SELECT scope_id FROM scopes WHERE root_swarm_id=?", (room,)).fetchall()
    scope_ids = [str(r[0]) for r in scope_rows]
    if not scope_ids:
        return 0
    marks = ",".join("?" * len(scope_ids))
    msg_cols = _table_columns(conn, "messages")
    if "board_seq" in msg_cols:
        row = conn.execute(
            f"SELECT COALESCE(MAX(board_seq), 0), COUNT(*) FROM messages WHERE scope_id IN ({marks})",
            scope_ids,
        ).fetchone()
        bmax = int(row[0] or 0) if row else 0
        cnt = int(row[1] or 0) if row else 0
        return bmax if bmax > 0 else cnt
    row = conn.execute(f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({marks})", scope_ids).fetchone()
    return int(row[0] or 0) if row else 0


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


def refused(reason: str) -> dict:
    """A read the caller may not make: a refusal the UI can render, not an error dump."""
    return {
        "ok": False,
        "refused": True,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "error": reason,
        "swarms": [],
    }


def no_room(viewer: str = "") -> dict:
    """This session has no room — an answer, not a transport error."""
    return {
        "ok": False,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "error": (
            "no swarm room in this session yet" if viewer else "viewer session is required"
        ),
        "swarms": [],
    }


def _stored_session_relation(conn: Any, viewer: str, stored_session: str) -> tuple[bool, bool]:
    """Return ``(verified_same_lineage, foreign_conflict)`` for ``(viewer, stored_session)``."""
    who_list = normalize_viewer_aliases(viewer)
    stored_list = normalize_viewer_aliases(stored_session)
    if not who_list or not stored_list:
        return False, False
    who = who_list[0]
    stored = stored_list[0]
    if stored == who:
        return True, False

    try:
        db_rows = conn.execute("PRAGMA database_list").fetchall()
        db_file = next((str(r[2] or "").strip() for r in db_rows if str(r[1] or "") == "main"), "")
    except Exception:
        db_file = ""
    if db_file and db_file != ":memory:":
        try:
            bus_mod = _bus or load_bus()
            lin_fn = getattr(bus_mod, "lineage_resolve", None)
            if callable(lin_fn):
                ra = lin_fn(who, base_db_path=db_file)
                rb = lin_fn(stored, base_db_path=db_file)
                if isinstance(ra, dict) and isinstance(rb, dict):
                    oa = str(ra.get("root_owner_session") or "").strip()
                    ob = str(rb.get("root_owner_session") or "").strip()
                    return ((True, False) if (oa and oa == ob) else (False, True))
                if isinstance(rb, dict):
                    return False, True
        except Exception:
            pass

    stored_room = resolve_room(conn, "", stored)
    if not stored_room:
        return False, False
    if _viewer_belongs_to_root(conn, stored_room, who):
        return True, False
    return False, True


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

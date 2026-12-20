"""Room authentication, sibling module loaders, schema inspection, and UI prefs."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import importlib
import importlib.util
import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# The config choices/defaults and the one plugin.yaml version parser live in
# ``_policies/config.py``.  Import them directly in package mode; the sibling
# fallback keeps flat/path loading working (``_policy_config_value`` also
# resolves through the policies facade when this import is unavailable).
try:
    from .._policies import config as _policy_config
except ImportError:  # flat ``_board`` package on sys.path, or loaded by file path
    try:
        from _policies import config as _policy_config  # type: ignore[no-redef]
    except ImportError:  # pragma: no cover
        _policy_config = None  # type: ignore[assignment]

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

_MODULE_DIR = Path(__file__).resolve().parent.parent
_SIBLING_TARGETS = {
    "bus.py": (_MODULE_DIR / "bus.py").resolve(),
    "policies.py": (_MODULE_DIR / "policies.py").resolve(),
    "event_hub.py": (_MODULE_DIR / "event_hub.py").resolve(),
}
_SIBLING_CACHE: dict[str, Any] = {}
_PLUGIN_MOD_CACHE_KEY: tuple[int, str, float] = (-1, "", 0.0)
_PLUGIN_MOD_CACHE_KEYS: list[str] = []


def _parent_package() -> str:
    """Return the enclosing plugin package name (empty string for bare imports)."""
    pkg = __package__ or ""
    if pkg == "_board":
        return ""
    if pkg.endswith("._board"):
        return pkg[:-7]
    return pkg


def _path_utils_module() -> Any:
    """Resolve sibling ``path_utils.py`` if present, else ``None``."""
    cached = _SIBLING_CACHE.get("path_utils.py")
    if cached is not None:
        return cached
    pkg = _parent_package()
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
            return pu_fn(filename, fallback_key, package=_parent_package(), module_dir=_MODULE_DIR)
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
    parent_pkg = _parent_package()
    if parent_pkg:
        try:
            mod = importlib.import_module(f".{stem}", package=parent_pkg)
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


def _policy_config_value(name: str, default: Any = None) -> Any:
    """Read a ``_policies/config.py`` symbol through the one policy owner.

    Room auth is loaded both as a package submodule and by file path, so the
    direct import below can be unavailable; the sibling policies facade then
    resolves the same module.  There is deliberately no local copy of the
    config choices/defaults here.
    """
    if _policy_config is not None:
        value = getattr(_policy_config, name, None)
        if value is not None:
            return value
    mod = _policies_module()
    if mod is not None:
        return getattr(mod, name, default)
    return default


def _event_hub_module():
    try:
        return _load_sibling_module("event_hub.py", EVENT_HUB_MODULE_KEY)
    except Exception:
        return None


try:  # loaded as part of the plugin package
    from .. import bus as _bus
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


_VERSION_LINE_RE = _policy_config_value("MANIFEST_VERSION_RE")


def _resolve_plugin_version() -> str:
    """Resolve canonical plugin version from loaded plugin, ``plugin.yaml``, or fallback."""
    for mod in _plugin_modules():
        ver = getattr(mod, "VERSION", None)
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    yaml_path = _MODULE_DIR / "plugin.yaml"
    if yaml_path.is_file():
        reader = _policy_config_value("read_manifest_version")
        if callable(reader):
            try:
                parsed = reader(yaml_path, "")
                if isinstance(parsed, str) and parsed.strip():
                    return parsed.strip()
            except Exception:
                pass
    return str(_policy_config_value("MANIFEST_VERSION_FALLBACK", "0.0.0-unknown"))



def _load_sibling_mod(name: str) -> Any:
    stem = Path(name).stem
    try:
        return _load_sibling_module(f"{stem}.py", f"hermes_swarm_{stem}_for_api")
    except Exception:
        return None



def _plugin_modules() -> list[Any]:
    global _PLUGIN_MOD_CACHE_KEY, _PLUGIN_MOD_CACHE_KEYS
    now_m = time.monotonic()
    mod_cnt = len(sys.modules)
    pkg = _parent_package()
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


# Only reachable if the policy package itself cannot be imported; normal loads
# read every key/choice/default from ``_policies/config.py``.
_UI_PREFS_BOOT_FALLBACK: dict[str, Any] = {
    "mascot_motion": "smooth",
    "default_members_density": "auto",
    "collapse_completed_threshold": 12,
    "default_topology": "auto",
    "qa_gate_mode": "strict",
    "notify_on_complete": True,
}


def _ui_pref_defaults() -> dict[str, Any]:
    """Defaults for the ``ui_prefs`` slice, owned by ``_policies/config.py``."""
    defaults = _policy_config_value("CONFIG_DEFAULTS", {}) or {}
    keys = _policy_config_value("UI_PREF_KEYS", ()) or ()
    derived = {key: defaults[key] for key in keys if key in defaults}
    return derived or dict(_UI_PREFS_BOOT_FALLBACK)


_DEFAULT_UI_PREFS: dict[str, Any] = _ui_pref_defaults()
_UI_PREFS_CACHE_LOCK = threading.RLock()
_UI_PREFS_CACHE_KEY: tuple[str, float] = ("", -1.0)
_UI_PREFS_CACHE_VAL: dict[str, Any] = {}


def _sanitize_ui_prefs(raw: Any) -> dict[str, Any]:
    """Project raw prefs onto the canonical schema without inventing enum copies.

    Every accepted value and every default comes from ``_policies/config.py``
    (``CONFIG_CHOICES`` / ``CONFIG_DEFAULTS``), so a newly added choice is
    accepted here automatically instead of silently reset to the default.
    """
    out = _ui_pref_defaults()
    if not isinstance(raw, dict):
        return out
    choices = _policy_config_value("CONFIG_CHOICES", {}) or {}
    for key in _policy_config_value("UI_PREF_ENUM_KEYS", ()) or ():
        value = str(raw.get(key) or "").strip().lower()
        allowed = choices.get(key) or ()
        if value and value in allowed:
            out[key] = value
    raw_thresh = raw.get("collapse_completed_threshold")
    if raw_thresh is not None and raw_thresh != "":
        try:
            t_val = int(raw_thresh)
            cap = int(_policy_config_value("COLLAPSE_THRESHOLD_CAP", 128) or 128)
            out["collapse_completed_threshold"] = max(0, min(cap, t_val))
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
    _pref_keys = tuple(_policy_config_value("UI_PREF_KEYS", ()) or ())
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



_SCHEMA_INFO_CACHE_LOCK = threading.RLock()
_SCHEMA_INFO_CACHE_MAX = 64
_SCHEMA_INFO_CACHE: OrderedDict[tuple[str, int, int], tuple[set[str], dict[str, set[str]]]] = OrderedDict()



def _conn_db_identity(conn: Any) -> tuple[str, int]:
    """Return ``(canonical_db_key, file_inode)`` for a SQLite connection."""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        raw = next((str(r[2] or "").strip() for r in rows if str(r[1] or "") == "main"), "")
    except Exception:
        raw = ""
    if not raw or raw == ":memory:":
        return ":memory:", 0
    try:
        p = str(Path(raw).resolve())
    except Exception:
        p = raw
    try:
        ino = int(os.stat(raw).st_ino)
    except OSError:
        ino = 0
    return p, ino


def _get_schema_info(conn: Any, db_key: str, db_ino: int) -> tuple[set[str], dict[str, set[str]]]:
    """Cached ``(existing_tables, {table: cols})`` keyed by ``(db_key, inode, PRAGMA schema_version)``."""
    try:
        sv_row = conn.execute("PRAGMA schema_version").fetchone()
        schema_ver = int(sv_row[0]) if sv_row else 0
    except Exception:
        schema_ver = -1
    cache_key = (db_key if db_key != ":memory:" else f":memory:{id(conn)}", db_ino, schema_ver)
    if schema_ver >= 0:
        with _SCHEMA_INFO_CACHE_LOCK:
            hit = _SCHEMA_INFO_CACHE.get(cache_key)
            if hit is not None:
                _SCHEMA_INFO_CACHE.move_to_end(cache_key)
                return hit

    try:
        tables = {
            str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    except Exception:
        tables = set()
    cols_map: dict[str, set[str]] = {}
    for tbl in (
        "scopes",
        "steps",
        "roster",
        "messages",
        "cursors",
        "claims",
        "claim_history",
        "claim_events",
        "artifacts",
        "artifact_annotations",
        "facts",
        "reviews",
        "audit_chain",
        "pending_external_actions",
        "merge_queue",
        "campaigns",
        "epochs",
        "backlog_items",
    ):
        if tbl in tables:
            cols_map[tbl] = _table_columns(conn, tbl)
    result = (tables, cols_map)
    if schema_ver >= 0:
        with _SCHEMA_INFO_CACHE_LOCK:
            _SCHEMA_INFO_CACHE[cache_key] = result
            _SCHEMA_INFO_CACHE.move_to_end(cache_key)
            while len(_SCHEMA_INFO_CACHE) > _SCHEMA_INFO_CACHE_MAX:
                _SCHEMA_INFO_CACHE.popitem(last=False)
    return result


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
            "WHERE root_swarm_id=? AND loop_spec_json IS NOT NULL AND loop_spec_json != '' "
            "ORDER BY created_ts DESC LIMIT 100",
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
        esc_ref = swarm_ref.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = conn.execute(
            "SELECT DISTINCT root_swarm_id FROM scopes "
            "WHERE root_swarm_id LIKE ? ESCAPE '\\' ORDER BY created_ts DESC LIMIT 2",
            (f"{esc_ref}%",),
        ).fetchall()
        if len(rows) == 1:
            return str(rows[0][0])
        rows = conn.execute(
            "SELECT DISTINCT root_swarm_id FROM scopes "
            "WHERE root_swarm_id LIKE ? ESCAPE '\\' ORDER BY created_ts DESC LIMIT 2",
            (f"%{esc_ref}",),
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


def _file_stat_sig(path: Path | None) -> tuple[int, int]:
    if path is None:
        return (0, 0)
    try:
        st = path.stat()
        return (int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
    except OSError:
        return (0, 0)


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

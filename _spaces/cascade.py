"""Standard ``.swarm`` tree, Global library and the 3-layer config cascade.

Layer order (lowest -> highest precedence):

1. Global ``$HERMES_HOME/swarm/`` (``config.yaml``, ``taste.md``, roles/workflows/...)
2. Project ``<project>/.swarm/`` (``project.yaml`` + gitignored ``local.yaml``) or an
   Attached Space / Topic Space ``<space>/.swarm/``; Ghost Mode stores the same tree
   under ``plugin_data_dir("hermes-swarm") / "project-dna" / "<realpath_sha12>"``.
3. Per-run override mapping.

Every YAML/Markdown read is keyed on ``(mtime_ns, size)`` through :mod:`._spaces.watcher`,
so edits hot-reload on the next resolve with no restart.
"""

from __future__ import annotations

import copy
import os
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from . import watcher as _watcher
    from ._common import (
        PLUGIN_ID,
        norm_compare,
        plugin_module,
        realpath_str,
        sha12,
        write_text_safe,
        yaml_dump_text,
        yaml_load_text,
    )
except ImportError:  # pragma: no cover - flat fallback
    import watcher as _watcher  # type: ignore
    from _common import (  # type: ignore
        PLUGIN_ID,
        norm_compare,
        plugin_module,
        realpath_str,
        sha12,
        write_text_safe,
        yaml_dump_text,
        yaml_load_text,
    )

DEFAULT_GLOBAL_CONFIG: dict[str, Any] = {
    "interaction_mode": "pyramid",
    "orchestration_mode": "auto",
    "verification_posture": "standard",
    "project_storage": "project_dir",
}

DEFAULT_PROJECT_CONFIG: dict[str, Any] = {
    "interaction_mode": "pyramid",
    "orchestration_mode": "auto",
    "verification_posture": "standard",
    "routes": {},
    "remote_ssh": {},
}

SWARM_SUBDIRS: tuple[str, ...] = (
    "brain",
    "roles",
    "workflows",
    "rubrics",
    "templates",
    "wiki",
    "tools",
    "outbox",
)

GLOBAL_SUBDIRS: tuple[str, ...] = (
    "roles",
    "workflows",
    "rubrics",
    "templates",
    "packs",
)

_PINNED_TEMPLATE = """# PINNED — project constitution

_Constitutional project rules, taste and hard constraints (soft target 50 lines; 0 = unlimited)._
"""
_TASTE_TEMPLATE = """# Taste — global user defaults

_Global style and quality defaults inherited by every project and space._
"""
_GLOBAL_CONFIG_TEMPLATE = """# Global hermes-swarm defaults (shared by every project and Topic Space)
interaction_mode: pyramid
orchestration_mode: auto
verification_posture: standard
project_storage: project_dir
"""

_GITIGNORE_LINES = ("local.yaml", "outbox/")
_EXCLUDE_MARKER = "# hermes-swarm: personal overrides & staged outbox are never staged"


def hermes_home_dir() -> Path:
    """Resolve ``$HERMES_HOME`` (or the platform default) without creating anything."""
    env = str(os.environ.get("HERMES_HOME") or "").strip()
    if env:
        return Path(env).expanduser()
    try:
        pu = plugin_module("path_utils")
        fn = getattr(pu, "hermes_home", None)
        if callable(fn):
            return Path(fn())
    except Exception:
        pass
    return Path.home() / ".hermes"


def default_data_dir(*, create: bool = True) -> Path:
    """``plugin_data_dir("hermes-swarm")`` with an explicit-``HERMES_HOME`` fast path."""
    override = str(os.environ.get("HERMES_SWARM_DATA_DIR") or "").strip()
    if override:
        path = Path(override).expanduser()
    else:
        env_home = str(os.environ.get("HERMES_HOME") or "").strip()
        if env_home:
            path = Path(env_home).expanduser() / "plugin-data" / PLUGIN_ID
        else:
            path = None
            try:
                sdk = plugin_module("_host.sdk_compat")
                fn = getattr(sdk, "plugin_data_dir", None)
                if callable(fn):
                    got = fn(PLUGIN_ID, create=create)
                    if got is not None:
                        path = Path(got)
            except Exception:
                path = None
            if path is None:
                path = hermes_home_dir() / "plugin-data" / PLUGIN_ID
    if create:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return path


def global_swarm_dir(home: str | os.PathLike[str] | None = None) -> Path:
    base = Path(home).expanduser() if home is not None else hermes_home_dir()
    return base / "swarm"


def project_dna_key(project_root: str | os.PathLike[str]) -> str:
    """``<realpath_sha12>`` key for Ghost Mode (``hidden_in_bus``) storage."""
    return sha12(realpath_str(project_root))


def project_dna_dir(
    project_root: str | os.PathLike[str],
    *,
    data_dir: str | os.PathLike[str] | None = None,
) -> Path:
    base = Path(data_dir).expanduser() if data_dir is not None else default_data_dir(create=False)
    return base / "project-dna" / project_dna_key(project_root)


def _read_global_config(home: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    gdir = global_swarm_dir(home)
    data = _watcher.SIGNATURE_CACHE.yaml(gdir / "config.yaml", {})
    return dict(data) if isinstance(data, Mapping) else {}


def project_storage_mode(
    project_root: str | os.PathLike[str] | None = None,
    *,
    run_override: Mapping[str, Any] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> str:
    """Return ``"hidden_in_bus"`` or ``"project_dir"`` (env -> run -> project -> global)."""
    raw_env = str(os.environ.get("HERMES_SWARM_PROJECT_STORAGE") or "").strip().lower()
    candidates: list[Any] = [raw_env]
    if isinstance(run_override, Mapping):
        candidates.append(run_override.get("project_storage"))
        nested_cfg = run_override.get("config")
        if isinstance(nested_cfg, Mapping):
            candidates.append(nested_cfg.get("project_storage"))
    if project_root:
        mode_file = resolve_swarm_dir(project_root, project_storage="project_dir", home=home, in_repo_state=True)
        # Only consult an already-present project tree; never create one to read it.
        py = _watcher.SIGNATURE_CACHE.yaml(Path(mode_file) / "project.yaml", {})
        if isinstance(py, Mapping):
            candidates.append(py.get("project_storage"))
    candidates.append(_read_global_config(home).get("project_storage"))
    for value in candidates:
        text = str(value or "").strip().lower()
        if text:
            return "hidden_in_bus" if text == "hidden_in_bus" else "project_dir"
    return "project_dir"


def _layout_resolve_swarm_dir(
    project_root: str | os.PathLike[str],
    *,
    scope_id: Any = None,
    in_repo_state: bool | None = None,
    hermes_home: str | os.PathLike[str] | None = None,
) -> Path | None:
    try:
        layout = plugin_module("_brain.layout")
        fn = getattr(layout, "resolve_swarm_dir", None)
        if callable(fn):
            try:
                return Path(
                    fn(
                        project_root,
                        scope_id=scope_id,
                        in_repo_state=in_repo_state,
                        hermes_home=hermes_home,
                    )
                )
            except TypeError:
                return Path(fn(project_root, scope_id=scope_id, in_repo_state=in_repo_state))
    except Exception:
        pass
    return None


def resolve_swarm_dir(
    project_root: str | os.PathLike[str],
    *,
    project_storage: str | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | int | None = None,
    scope_id: Any = None,
    in_repo_state: bool | None = None,
) -> Path:
    """The swarm state directory for *project_root* (external state dir by default for clean repos).

    Only uses ``<project_root>/.swarm`` when *in_repo_state* is ``True`` or when
    ``<project_root>/.swarm`` already exists (with *in_repo_state* unset). Never bypasses
    ``_brain.layout.resolve_swarm_dir`` on a clean repo merely because ``project_storage``
    defaults to ``"project_dir"``.
    """
    mode = str(project_storage or "").strip().lower()
    if mode == "hidden_in_bus":
        return project_dna_dir(project_root, data_dir=data_dir)
    if in_repo_state is True:
        return Path(project_root).expanduser() / ".swarm"
    eff_home = home if isinstance(home, (str, os.PathLike)) else None
    routed = _layout_resolve_swarm_dir(
        project_root,
        scope_id=scope_id,
        in_repo_state=in_repo_state,
        hermes_home=eff_home,
    )
    if routed is not None:
        return routed
    return Path(project_root).expanduser() / ".swarm"


def _ensure_git_exclude(project_root: Path) -> None:
    """Append ``.swarm/local.yaml`` and ``.swarm/outbox/`` to ``.git/info/exclude``."""
    git_dir = project_root / ".git"
    if not git_dir.exists():
        return
    info_dir = git_dir / "info"
    exclude = info_dir / "exclude"
    try:
        info_dir.mkdir(parents=True, exist_ok=True)
        existing = exclude.read_text(encoding="utf-8", errors="replace") if exclude.is_file() else ""
    except OSError:
        return
    wanted = (".swarm/local.yaml", ".swarm/outbox/")
    missing = [pat for pat in wanted if pat not in existing.splitlines()]
    if not missing:
        return
    addition = []
    if _EXCLUDE_MARKER not in existing:
        addition.append(_EXCLUDE_MARKER)
    addition.extend(missing)
    body = existing + ("" if (not existing or existing.endswith("\n")) else "\n") + "\n".join(addition) + "\n"
    write_text_safe(exclude, body)


def ensure_swarm_subdir(
    swarm_dir: str | os.PathLike[str],
    subdir: str,
) -> Path:
    """Lazily create one specific ``.swarm/<subdir>`` only when writing an actual file."""
    target = Path(swarm_dir).expanduser() / str(subdir or "").strip().strip("/\\")
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return target


def ensure_swarm_tree(
    project_root: str | os.PathLike[str] | None = None,
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    project_storage: str | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    create_excludes: bool = True,
    minimal: bool = False,
    subdirs: tuple[str, ...] | list[str] | None = None,
) -> Path:
    """Create the standard human-readable ``.swarm`` tree; returns its path.

    In Ghost Mode (``hidden_in_bus``) nothing is written into *project_root*.
    When ``minimal=True`` only *target* (plus any explicit *subdirs*) is created without
    eagerly stamping out all 8 empty ``SWARM_SUBDIRS`` or starter YAML/Markdown files.
    """
    root = Path(project_root).expanduser().resolve() if project_root else None
    hidden = str(project_storage or "").strip().lower() == "hidden_in_bus"
    if swarm_dir is not None:
        target = Path(swarm_dir).expanduser()
        if not project_storage and root is not None:
            try:
                hidden = norm_compare(target).startswith(norm_compare(project_dna_dir(root, data_dir=data_dir)))
            except Exception:
                hidden = False
    elif root is not None:
        mode = project_storage or project_storage_mode(root, home=home)
        hidden = mode == "hidden_in_bus"
        target = resolve_swarm_dir(
            root,
            project_storage=mode,
            data_dir=data_dir,
            home=home,
            in_repo_state=(None if hidden else (True if (root / ".swarm").is_dir() else None)),
        )
    else:
        raise ValueError("ensure_swarm_tree requires project_root or swarm_dir")
    want_subdirs = tuple(subdirs) if subdirs is not None else (() if minimal else SWARM_SUBDIRS)
    try:
        target.mkdir(parents=True, exist_ok=True)
        for sub in want_subdirs:
            clean_sub = str(sub or "").strip().strip("/\\")
            if clean_sub:
                (target / clean_sub).mkdir(parents=True, exist_ok=True)
    except OSError:
        return target

    if not minimal:
        project_yaml = target / "project.yaml"
        if not project_yaml.exists():
            write_text_safe(project_yaml, yaml_dump_text(dict(DEFAULT_PROJECT_CONFIG)))
        local_yaml = target / "local.yaml"
        if not local_yaml.exists():
            write_text_safe(local_yaml, "{}\n")
        pinned = target / "PINNED.md"
        if not pinned.exists():
            write_text_safe(pinned, _PINNED_TEMPLATE)
        gitignore = target / ".gitignore"
        if not gitignore.exists():
            write_text_safe(gitignore, "\n".join(_GITIGNORE_LINES) + "\n")
    if not hidden and create_excludes and root is not None:
        _ensure_git_exclude(root)
    return target


def ensure_global_library(
    home: str | os.PathLike[str] | None = None,
) -> Path:
    """Mirror global user defaults under ``$HERMES_HOME/swarm/`` (idempotent)."""
    gdir = global_swarm_dir(home)
    try:
        gdir.mkdir(parents=True, exist_ok=True)
        for sub in GLOBAL_SUBDIRS:
            (gdir / sub).mkdir(parents=True, exist_ok=True)
    except OSError:
        return gdir
    cfg = gdir / "config.yaml"
    if not cfg.exists():
        write_text_safe(cfg, _GLOBAL_CONFIG_TEMPLATE)
    taste = gdir / "taste.md"
    if not taste.exists():
        write_text_safe(taste, _TASTE_TEMPLATE)
    return gdir


def deep_merge(base: Any, override: Any) -> Any:
    """Recursive mapping merge; non-mapping values in *override* replace *base*."""
    if not isinstance(base, Mapping) or not isinstance(override, Mapping):
        return copy.deepcopy(override)
    out: dict[str, Any] = {k: copy.deepcopy(v) for k, v in base.items()}
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _dir_texts(directory: Path, suffixes: tuple[str, ...]) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return out
    for entry in entries:
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if suffixes and entry.suffix.lower() not in suffixes:
            continue
        try:
            out[entry.stem.lower()] = entry.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return out


def _dir_yaml(directory: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return out
    for entry in entries:
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if entry.suffix.lower() not in (".yaml", ".yml"):
            continue
        text = _watcher.SIGNATURE_CACHE.text(entry)
        parsed = yaml_load_text(text, None)
        out[entry.stem.lower()] = parsed if parsed is not None else text
    return out


def _merge_doc_maps(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    merged.update(override)
    return merged


def _dir_state(directory: Path, suffixes: tuple[str, ...]) -> list[list[Any]]:
    state: list[list[Any]] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return state
    for entry in entries:
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if suffixes and entry.suffix.lower() not in suffixes:
            continue
        sig = _watcher.file_signature(entry)
        state.append([entry.name.lower(), list(sig) if sig else None])
    return state


_CACHE_LOCK = threading.RLock()
_CASCADE_CACHE: dict[str, dict[str, Any]] = {}


def invalidate_cascade_cache() -> None:
    with _CACHE_LOCK:
        _CASCADE_CACHE.clear()
    _watcher.clear_watcher_cache()


def cascade_cache_info() -> dict[str, Any]:
    with _CACHE_LOCK:
        return {
            "entries": len(_CASCADE_CACHE),
            "keys": sorted(_CASCADE_CACHE.keys()),
            "watcher_reloads": int(_watcher.SIGNATURE_CACHE.reloads),
        }


def _tree_state(global_dir: Path, swarm_dir: Path) -> tuple[list[Any], dict[str, Any]]:
    files = {
        "global.config": _watcher.file_signature(global_dir / "config.yaml"),
        "global.taste": _watcher.file_signature(global_dir / "taste.md"),
        "project.yaml": _watcher.file_signature(swarm_dir / "project.yaml"),
        "local.yaml": _watcher.file_signature(swarm_dir / "local.yaml"),
        "PINNED.md": _watcher.file_signature(swarm_dir / "PINNED.md"),
    }
    dirs = {
        "global.roles": _dir_state(global_dir / "roles", (".md", ".yaml", ".yml")),
        "global.workflows": _dir_state(global_dir / "workflows", (".yaml", ".yml")),
        "global.rubrics": _dir_state(global_dir / "rubrics", (".md",)),
        "global.templates": _dir_state(global_dir / "templates", (".md",)),
        "roles": _dir_state(swarm_dir / "roles", (".md", ".yaml", ".yml")),
        "workflows": _dir_state(swarm_dir / "workflows", (".yaml", ".yml")),
        "rubrics": _dir_state(swarm_dir / "rubrics", (".md",)),
        "templates": _dir_state(swarm_dir / "templates", (".md",)),
    }
    return [files, dirs], {"files": files, "dirs": dirs}


def _build_base(
    *,
    project_root: Path | None,
    swarm_dir: Path,
    global_dir: Path,
    hidden: bool,
) -> dict[str, Any]:
    global_cfg = _watcher.SIGNATURE_CACHE.yaml(global_dir / "config.yaml", {})
    if not isinstance(global_cfg, Mapping):
        global_cfg = {}
    project_cfg = _watcher.SIGNATURE_CACHE.yaml(swarm_dir / "project.yaml", {})
    if not isinstance(project_cfg, Mapping):
        project_cfg = {}
    local_cfg = _watcher.SIGNATURE_CACHE.yaml(swarm_dir / "local.yaml", {})
    if not isinstance(local_cfg, Mapping):
        local_cfg = {}

    config = copy.deepcopy(DEFAULT_PROJECT_CONFIG)
    config = deep_merge(config, dict(global_cfg))
    config = deep_merge(config, dict(project_cfg))
    config = deep_merge(config, dict(local_cfg))

    pinned_md = _watcher.SIGNATURE_CACHE.text(swarm_dir / "PINNED.md")
    taste_md = _watcher.SIGNATURE_CACHE.text(global_dir / "taste.md")

    roles = _merge_doc_maps(
        _dir_texts(global_dir / "roles", (".md",)),
        _dir_texts(swarm_dir / "roles", (".md",)),
    )
    rubrics = _merge_doc_maps(
        _dir_texts(global_dir / "rubrics", (".md",)),
        _dir_texts(swarm_dir / "rubrics", (".md",)),
    )
    templates = _merge_doc_maps(
        _dir_texts(global_dir / "templates", (".md",)),
        _dir_texts(swarm_dir / "templates", (".md",)),
    )
    workflows = _merge_doc_maps(
        _dir_yaml(global_dir / "workflows"),
        _dir_yaml(swarm_dir / "workflows"),
    )

    return {
        "ok": True,
        "config": config,
        "layers": {
            "global": dict(global_cfg),
            "project": dict(project_cfg),
            "local": dict(local_cfg),
            "run": {},
        },
        "pinned_md": pinned_md,
        "taste_md": taste_md,
        "documents": {
            "pinned": pinned_md,
            "taste": taste_md,
            "roles": roles,
            "workflows": workflows,
            "rubrics": rubrics,
            "templates": templates,
        },
        "roles": roles,
        "workflows": workflows,
        "rubrics": rubrics,
        "templates": templates,
        "project_root": str(project_root) if project_root is not None else "",
        "space_path": str(project_root) if project_root is not None else "",
        "swarm_dir": str(swarm_dir),
        "global_dir": str(global_dir),
        "hidden": bool(hidden),
        "sources": ["global", "project", "local"],
    }


def resolve_cascade(
    project_root: str | os.PathLike[str] | None = None,
    *,
    space_path: str | os.PathLike[str] | None = None,
    swarm_dir: str | os.PathLike[str] | None = None,
    run_override: Mapping[str, Any] | None = None,
    project_storage: str | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Resolve ``Global -> Project/Attached Space -> Per-run override`` with hot reload."""
    root: Path | None
    if project_root is not None:
        root = Path(project_root).expanduser().resolve()
    elif space_path is not None:
        root = Path(space_path).expanduser().resolve()
    else:
        root = None

    hidden = False
    if swarm_dir is not None:
        sdir = Path(swarm_dir).expanduser().resolve()
    else:
        if root is None:
            raise ValueError("resolve_cascade requires project_root, space_path or swarm_dir")
        mode = project_storage or project_storage_mode(root, run_override=run_override, home=home)
        hidden = mode == "hidden_in_bus"
        sdir = resolve_swarm_dir(root, project_storage=mode, data_dir=data_dir, home=home).resolve()
        if not hidden:
            # A caller may pass an external DNA dir as swarm_dir; detect for accuracy.
            try:
                dna_root = project_dna_dir(root, data_dir=data_dir).resolve()
                hidden = norm_compare(sdir).startswith(norm_compare(dna_root))
            except Exception:
                pass

    gdir = global_swarm_dir(home).resolve()
    cache_key = f"{norm_compare(root) if root is not None else ''}|{norm_compare(sdir)}|{norm_compare(gdir)}"
    state, _ = _tree_state(gdir, sdir)
    with _CACHE_LOCK:
        cached = _CASCADE_CACHE.get(cache_key)
    if cached is not None and cached.get("state") == state:
        base = copy.deepcopy(cached["base"])
    else:
        base = _build_base(project_root=root, swarm_dir=sdir, global_dir=gdir, hidden=hidden)
        with _CACHE_LOCK:
            _CASCADE_CACHE[cache_key] = {"state": state, "base": copy.deepcopy(base)}
        base["hidden"] = bool(hidden)

    if isinstance(run_override, Mapping) and run_override:
        merged = deep_merge(base["config"], dict(run_override))
        base["config"] = merged
        base["layers"]["run"] = copy.deepcopy(dict(run_override))
        run_pinned = run_override.get("pinned_md")
        if isinstance(run_pinned, str):
            base["pinned_md"] = run_pinned
            base["documents"]["pinned"] = run_pinned
        run_taste = run_override.get("taste_md")
        if isinstance(run_taste, str):
            base["taste_md"] = run_taste
            base["documents"]["taste"] = run_taste
        if "run" not in base["sources"]:
            base["sources"] = [*base["sources"], "run"]
        base["layers"]["run"] = copy.deepcopy(dict(run_override))
    base["hidden"] = bool(hidden)
    base["signature"] = state
    return base


def get_cascade(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Alias for :func:`resolve_cascade`."""
    return resolve_cascade(*args, **kwargs)


__all__ = [
    "DEFAULT_GLOBAL_CONFIG",
    "DEFAULT_PROJECT_CONFIG",
    "GLOBAL_SUBDIRS",
    "SWARM_SUBDIRS",
    "cascade_cache_info",
    "deep_merge",
    "default_data_dir",
    "ensure_global_library",
    "ensure_swarm_subdir",
    "ensure_swarm_tree",
    "get_cascade",
    "global_swarm_dir",
    "hermes_home_dir",
    "invalidate_cascade_cache",
    "project_dna_dir",
    "project_dna_key",
    "project_storage_mode",
    "resolve_cascade",
    "resolve_swarm_dir",
]

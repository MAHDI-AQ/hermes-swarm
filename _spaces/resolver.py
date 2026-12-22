"""Homeless/default-directory isolation and Virtual Topic Spaces (Wave 28.3).

A Hermes chat with no real project folder (``resolve_agent_cwd`` unset or equal to
``$HERMES_HOME``, ``$HERMES_HOME/workspace``, ``$HOME``, an OS temp root or ``/``) is
classified as ``"homeless_default"``. It never shares ``.swarm`` state or workspace
locks with another chat: each conversation gets its own isolated Topic Space under
``$HERMES_HOME/swarm-spaces/<YYYYMMDD>-<slug>-<id6>`` (outside ``plugin-data/``) with
``deliverables/`` and ``sources/`` (``.swarm/`` is created lazily only on demand or via
``/swarm init``).

Bindings ``conversation_id -> space_path`` live in ``session_lineage.db`` (retaining full
read-only compatibility for legacy ``plugin-data/hermes-swarm/spaces/...`` paths); Named
Spaces are permanent folders ``$HERMES_HOME/swarm-spaces/<name>/`` promoted by
``/swarm space save`` and selected with ``/swarm space attach``.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from . import cascade as _cascade
    from ._common import (
        plugin_module,
        realpath_str,
        write_text_safe,
        yaml_load_text,
    )
except ImportError:  # pragma: no cover - flat fallback
    import cascade as _cascade  # type: ignore
    from _common import (  # type: ignore
        plugin_module,
        realpath_str,
        write_text_safe,
        yaml_load_text,
    )

HOMELESS_CLASS = "homeless_default"
PROJECT_CLASS = "project"

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_TOPIC_DIR_RE = re.compile(r"^\d{8}-[a-z0-9-]+-[0-9a-f]{6}$")
_INSTRUCTION_NAMES = ("AGENTS.md", "CLAUDE.md", ".claude", ".cursorrules")


# ── plugin module / lineage bridges ──────────────────────────────────────────
def _bus_mod() -> Any:
    try:
        return plugin_module("bus")
    except Exception:
        return None


def _lineage_call(name: str, *args: Any, **kwargs: Any) -> Any:
    bus = _bus_mod()
    fn = getattr(bus, name, None) if bus is not None else None
    if not callable(fn):
        try:
            lin = plugin_module("_bus.lineage")
            fn = getattr(lin, name, None)
        except Exception:
            fn = None
    if not callable(fn):
        return None
    try:
        return fn(*args, **kwargs)
    except Exception:
        return None


def _binding_get(conversation_id: str, base_db_path: Any = None) -> dict[str, Any] | None:
    if not conversation_id:
        return None
    got = _lineage_call("space_binding_get", conversation_id, base_db_path=base_db_path)
    return dict(got) if isinstance(got, dict) else None


def _binding_set(
    conversation_id: str,
    space_path: str,
    *,
    space_name: str = "",
    kind: str = "topic",
    pinned: bool = False,
    base_db_path: Any = None,
) -> dict[str, Any] | None:
    if not conversation_id or not space_path:
        return None
    got = _lineage_call(
        "space_binding_set",
        conversation_id,
        space_path,
        space_name=space_name,
        kind=kind,
        pinned=bool(pinned),
        base_db_path=base_db_path,
    )
    return dict(got) if isinstance(got, dict) else None


def _binding_delete(conversation_id: str, base_db_path: Any = None) -> bool:
    if not conversation_id:
        return False
    got = _lineage_call("space_binding_delete", conversation_id, base_db_path=base_db_path)
    return bool(got)


def _binding_list(base_db_path: Any = None) -> list[dict[str, Any]]:
    got = _lineage_call("space_binding_list", base_db_path=base_db_path)
    return [dict(x) for x in got] if isinstance(got, list) else []


# ── cwd classification ────────────────────────────────────────────────────────
def _hermes_home_path(home: str | os.PathLike[str] | None = None) -> Path:
    if home is not None:
        return Path(home).expanduser()
    return _cascade.hermes_home_dir()


def _homeless_paths(home: str | os.PathLike[str] | None = None) -> set[str]:
    hh = _hermes_home_path(home)
    cands: list[Path] = [
        hh,
        hh / "workspace",
        Path.home(),
        Path("/"),
    ]
    for raw in (
        tempfile.gettempdir(),
        os.environ.get("TEMP"),
        os.environ.get("TMP"),
        os.environ.get("TMPDIR"),
        "/tmp",
        "/var/tmp",
    ):
        text = str(raw or "").strip()
        if text:
            cands.append(Path(text))
    try:
        pu = plugin_module("path_utils")
        fn = getattr(pu, "safe_temp_roots", None)
        if callable(fn):
            cands.extend(Path(p) for p in (fn() or ()))
    except Exception:
        pass
    out: set[str] = set()
    for p in cands:
        try:
            out.add(os.path.normcase(realpath_str(p)))
        except Exception:
            continue
    return out


def _is_root_path(path: Path) -> bool:
    try:
        norm = realpath_str(path)
        return norm == Path(norm).anchor or norm in ("/", "\\")
    except Exception:
        return False


def is_homeless_default(
    cwd: str | os.PathLike[str] | None,
    *,
    home: str | os.PathLike[str] | None = None,
) -> bool:
    """True when *cwd* is unset, home, ``$HERMES_HOME[/workspace]``, temp or root."""
    raw = str(cwd or "").strip()
    if not raw:
        return True
    try:
        p = Path(raw).expanduser()
        norm = os.path.normcase(realpath_str(p))
    except Exception:
        return True
    if norm in _homeless_paths(home):
        return True
    if _is_root_path(Path(raw)):
        return True
    # A non-existent path that is lexically identical after normpath still counts.
    try:
        lex = os.path.normcase(os.path.abspath(raw))
        if lex in _homeless_paths(home):
            return True
        if lex == Path(lex).anchor:
            return True
    except Exception:
        pass
    return False


def classify_cwd(
    cwd: str | os.PathLike[str] | None,
    *,
    home: str | os.PathLike[str] | None = None,
) -> str:
    """Return ``"homeless_default"`` or ``"project"``."""
    return HOMELESS_CLASS if is_homeless_default(cwd, home=home) else PROJECT_CLASS


# ── conversation key / agent cwd ──────────────────────────────────────────────
def conversation_key(session_id: str = "", conversation_id: str = "") -> str:
    """Stable conversation key: explicit id -> explicit session room/id -> host env."""
    conv = str(conversation_id or "").strip()
    if conv:
        return conv
    sid = str(session_id or "").strip()
    if sid:
        try:
            rs = plugin_module("runtime_state")
            fn = getattr(rs, "_room_key_for_session", None)
            if callable(fn):
                room = str(fn(sid) or "").strip()
                if room:
                    return room
        except Exception:
            pass
        return sid
    for env_name in ("HERMES_CONVERSATION_ID", "HERMES_SESSION_CONVERSATION_ID"):
        val = str(os.environ.get(env_name) or "").strip()
        if val:
            return val
    return ""


def current_agent_cwd(ctx: Any = None) -> str:
    """Best-effort ``resolve_agent_cwd`` through the tools common module."""
    try:
        common = plugin_module("_tools.common")
        fn = getattr(common, "resolve_agent_cwd", None)
        if callable(fn):
            return str(fn(ctx) or "").strip()
    except Exception:
        pass
    if ctx is not None:
        getter = getattr(ctx, "session_cwd", None)
        if callable(getter):
            with contextlib.suppress(Exception):
                val = str(getter() or "").strip()
                if val:
                    return val
    for name in ("SWARM_WORKSPACE_ROOT", "HERMES_SESSION_CWD"):
        val = str(os.environ.get(name) or "").strip()
        if val:
            return val
    try:
        return os.getcwd()
    except OSError:
        return str(Path.home())


# ── space paths / provisioning ────────────────────────────────────────────────
def legacy_spaces_root(
    *,
    data_dir: str | os.PathLike[str] | None = None,
    create: bool = False,
) -> Path:
    """Legacy pre-v31 spaces root under ``plugin-data/hermes-swarm/spaces`` (read-only compat)."""
    base = Path(data_dir).expanduser() if data_dir is not None else _cascade.default_data_dir(create=create)
    root = base / "spaces"
    if create:
        with contextlib.suppress(OSError):
            root.mkdir(parents=True, exist_ok=True)
    return root


def spaces_root(
    *,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    create: bool = True,
) -> Path:
    """Root directory for Topic Spaces & Named Spaces (``$HERMES_HOME/swarm-spaces`` by default)."""
    if data_dir is not None:
        root = Path(data_dir).expanduser() / "spaces"
    else:
        root = _hermes_home_path(home) / "swarm-spaces"
    if create:
        with contextlib.suppress(OSError):
            root.mkdir(parents=True, exist_ok=True)
    return root


def _candidate_spaces_roots(
    *,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> list[Path]:
    primary = spaces_root(data_dir=data_dir, home=home, create=False)
    roots = [primary]
    if data_dir is None:
        legacy = legacy_spaces_root(create=False)
        try:
            if os.path.normcase(realpath_str(legacy)) != os.path.normcase(realpath_str(primary)):
                roots.append(legacy)
        except Exception:
            if legacy != primary:
                roots.append(legacy)
    return roots


def topic_slug(text: str, *, fallback: str = "topic", max_len: int = 32) -> str:
    raw = str(text or "").strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    slug = slug[:max_len].strip("-")
    return slug or fallback


def provision_space_dir(space_path: str | os.PathLike[str]) -> Path:
    """Create ONLY the space root and ``sources/`` (``deliverables/`` is created lazily on real output)."""
    path = Path(space_path)
    with contextlib.suppress(OSError):
        path.mkdir(parents=True, exist_ok=True)
        (path / "sources").mkdir(parents=True, exist_ok=True)
    return path


def space_deliverables(space_path: str | os.PathLike[str], *, limit: int = 50) -> list[str]:
    """Return sorted POSIX-relative paths of real files under ``deliverables/`` (empty if none)."""
    root = Path(space_path)
    deliv = root / "deliverables"
    if not deliv.is_dir():
        return []
    out: list[str] = []
    with contextlib.suppress(OSError):
        for p in sorted(deliv.rglob("*")):
            if p.is_file():
                out.append(p.relative_to(root).as_posix())
                if len(out) >= limit:
                    break
    return out


def _validate_space_name(name: str) -> str:
    clean = str(name or "").strip()
    if not clean or clean in (".", "..") or not _NAME_RE.match(clean):
        raise ValueError("space name must be 1-64 chars: letters, digits, '.', '_' or '-'")
    if "/" in clean or "\\" in clean:
        raise ValueError("space name must not contain path separators")
    return clean


def named_space_path(
    name: str,
    *,
    data_dir: str | os.PathLike[str] | None = None,
    create: bool = False,
) -> Path:
    clean = _validate_space_name(name)
    root = spaces_root(data_dir=data_dir, create=create)
    target = (root / clean).resolve()
    try:
        if not target.is_relative_to(root.resolve()):
            raise ValueError("space path escapes spaces root")
    except AttributeError:
        if not str(target).startswith(str(root.resolve())):
            raise ValueError("space path escapes spaces root")
    return target


def _is_topic_space_dir(path: Path, root: Path) -> bool:
    try:
        if path.resolve().parent != root.resolve():
            return False
    except OSError:
        return False
    return bool(_TOPIC_DIR_RE.match(path.name))


def _space_record(
    path: Path,
    *,
    kind: str,
    space_name: str = "",
    pinned: bool = False,
    conversation_id: str = "",
    created: bool = False,
    hidden: bool = False,
    topic: str = "",
    binding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    swarm_dir = path / ".swarm"
    return {
        "ok": True,
        "kind": kind,
        "space_kind": kind,
        "space_path": str(path),
        "path": str(path),
        "workspace_root": str(path),
        "project_root": str(path),
        "spaces_path": str(path),
        "swarm_dir": str(swarm_dir),
        "space_name": space_name,
        "pinned": bool(pinned),
        "homeless": kind != "project",
        "hidden": bool(hidden),
        "created": bool(created),
        "topic": topic,
        "conversation_id": conversation_id,
        "binding": binding,
    }


def create_topic_space(
    topic: str = "",
    *,
    conversation_id: str = "",
    session_id: str = "",
    data_dir: str | os.PathLike[str] | None = None,
    base_db_path: Any = None,
) -> dict[str, Any]:
    """Provision a new isolated Topic Space and bind it to the conversation."""
    conv = conversation_key(session_id=session_id, conversation_id=conversation_id)
    root = spaces_root(data_dir=data_dir, create=True)
    slug = topic_slug(topic or "topic")
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    path: Path | None = None
    for _ in range(8):
        cand = root / f"{day}-{slug}-{uuid.uuid4().hex[:6]}"
        if not cand.exists():
            path = cand
            break
    if path is None:
        path = root / f"{day}-{slug}-{uuid.uuid4().hex[:8]}"
    provision_space_dir(path)
    binding = None
    if conv:
        binding = _binding_set(
            conv,
            str(path),
            space_name="",
            kind="topic",
            pinned=False,
            base_db_path=base_db_path,
        )
    return _space_record(
        path,
        kind="topic",
        space_name="",
        pinned=False,
        conversation_id=conv,
        created=True,
        topic=str(topic or ""),
        binding=binding,
    )


def _project_record(
    project_root: Path,
    *,
    conversation_id: str = "",
    project_storage: str | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    run_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    mode = project_storage or _cascade.project_storage_mode(
        project_root, run_override=run_override, home=home
    )
    hidden = mode == "hidden_in_bus"
    sdir = _cascade.resolve_swarm_dir(
        project_root, project_storage=mode, data_dir=data_dir, home=home
    )
    return {
        "ok": True,
        "kind": PROJECT_CLASS,
        "space_kind": PROJECT_CLASS,
        "space_path": str(project_root),
        "path": str(project_root),
        "workspace_root": str(project_root),
        "project_root": str(project_root),
        "spaces_path": str(project_root),
        "swarm_dir": str(sdir),
        "space_name": project_root.name,
        "pinned": True,
        "homeless": False,
        "hidden": bool(hidden),
        "project_storage": mode,
        "created": False,
        "topic": "",
        "conversation_id": conversation_id,
        "binding": None,
    }


def resolve_space(
    cwd: str | os.PathLike[str] | None = None,
    *,
    conversation_id: str = "",
    session_id: str = "",
    topic: str = "",
    create: bool = True,
    ctx: Any = None,
    home: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    project_storage: str | None = None,
    run_override: dict[str, Any] | None = None,
    base_db_path: Any = None,
) -> dict[str, Any]:
    """Resolve (or auto-provision) the workspace/space for this conversation."""
    conv = conversation_key(session_id=session_id, conversation_id=conversation_id)
    raw_cwd = str(cwd).strip() if cwd is not None else ""
    if not raw_cwd:
        raw_cwd = current_agent_cwd(ctx)
    if classify_cwd(raw_cwd, home=home) != HOMELESS_CLASS:
        root = Path(raw_cwd).expanduser().resolve()
        rec = _project_record(
            root,
            conversation_id=conv,
            project_storage=project_storage,
            data_dir=data_dir,
            home=home,
            run_override=run_override,
        )
        # Annotate explicit non-existent greenfield subfolders without creating
        # them prematurely or climbing into a parent git repo.
        try:
            exists = root.exists()
        except OSError:
            exists = False
        if not exists:
            rec["greenfield"] = True
            try:
                rec["parent_exists"] = root.parent.is_dir()
            except OSError:
                rec["parent_exists"] = False
        else:
            rec["greenfield"] = False
        return rec

    binding = _binding_get(conv, base_db_path=base_db_path) if conv else None
    if binding and binding.get("space_path"):
        path = Path(str(binding["space_path"]))
        if path.is_dir():
            kind = str(binding.get("kind") or "topic").strip().lower() or "topic"
            if kind == "project":
                kind = "named"
            if create:
                provision_space_dir(path)
            return _space_record(
                path,
                kind=kind,
                space_name=str(binding.get("space_name") or ""),
                pinned=bool(binding.get("pinned")),
                conversation_id=conv,
                created=False,
                topic="",
                binding=binding,
            )
        # Stale binding (folder removed): drop it and provision a fresh space.
        if conv:
            _binding_delete(conv, base_db_path=base_db_path)

    if not create:
        return {
            "ok": False,
            "error": "no space bound to this conversation",
            "kind": HOMELESS_CLASS,
            "space_kind": HOMELESS_CLASS,
            "homeless": True,
            "conversation_id": conv,
            "space_path": "",
        }
    return create_topic_space(
        topic,
        conversation_id=conv,
        data_dir=data_dir,
        base_db_path=base_db_path,
    )


def resolve_workspace(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Alias for :func:`resolve_space`."""
    return resolve_space(*args, **kwargs)


# ── space management: save / attach / detach / list ──────────────────────────
def _remove_space_tree(path: Path, *, data_dir: str | os.PathLike[str] | None = None) -> bool:
    """Delete a directory only when it is a confined child of a spaces root (current or legacy)."""
    try:
        resolved = path.resolve()
    except Exception:
        return False
    confined = False
    for root in _candidate_spaces_roots(data_dir=data_dir):
        try:
            root_resolved = root.resolve()
            if resolved.is_relative_to(root_resolved) and resolved != root_resolved:
                confined = True
                break
        except Exception:
            continue
    if not confined:
        return False
    # Never delete a Named Space folder through the ephemeral purge path.
    if not _TOPIC_DIR_RE.match(path.name):
        return False
    try:
        shutil.rmtree(resolved)
        return True
    except OSError:
        return False


def save_space(
    conversation_id: str,
    name: str,
    *,
    session_id: str = "",
    topic: str = "",
    cwd: str | os.PathLike[str] | None = None,
    ctx: Any = None,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    project_storage: str | None = None,
    overwrite: bool = False,
    base_db_path: Any = None,
) -> dict[str, Any]:
    """Promote the current Topic Space into a permanent Named Space ``spaces/<name>/``."""
    conv = conversation_key(session_id=session_id, conversation_id=conversation_id)
    try:
        clean = _validate_space_name(name)
        target = named_space_path(clean, data_dir=data_dir, create=True)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if target.exists() and not overwrite:
        return {"ok": False, "error": f"named space {clean!r} already exists", "space_name": clean}
    current: dict[str, Any] | None = None
    if cwd is None and conv:
        # `/swarm space save` promotes what this conversation is actually bound to (a Topic
        # Space or Attached Named Space), even if the process cwd happens to be elsewhere.
        existing_binding = _binding_get(conv, base_db_path=base_db_path)
        if existing_binding and existing_binding.get("space_path"):
            bound_path = Path(str(existing_binding["space_path"]))
            if bound_path.is_dir():
                bound_kind = str(existing_binding.get("kind") or "topic").strip().lower() or "topic"
                current = _space_record(
                    bound_path,
                    kind="named" if bound_kind == "project" else bound_kind,
                    space_name=str(existing_binding.get("space_name") or ""),
                    pinned=bool(existing_binding.get("pinned")),
                    conversation_id=conv,
                    binding=existing_binding,
                )
    if current is None:
        current = resolve_space(
            cwd=cwd,
            conversation_id=conv,
            session_id=session_id,
            topic=topic,
            create=True,
            ctx=ctx,
            home=home,
            data_dir=data_dir,
            project_storage=project_storage,
            base_db_path=base_db_path,
        )
    src_path = Path(str(current.get("space_path") or ""))
    kind = str(current.get("kind") or "")
    if not src_path or not src_path.exists():
        return {"ok": False, "error": "current space is unavailable"}
    root = spaces_root(data_dir=data_dir, create=True)
    cand_roots = _candidate_spaces_roots(data_dir=data_dir)
    try:
        if target.exists() and overwrite:
            shutil.rmtree(target)
        if any(_is_topic_space_dir(src_path, r) for r in cand_roots):
            # Promote in place: the Topic Space folder becomes the Named Space folder.
            with contextlib.suppress(OSError):
                src_path.rename(target)
            if not target.exists():
                shutil.copytree(src_path, target)
                shutil.rmtree(src_path, ignore_errors=True)
        else:
            target.mkdir(parents=True, exist_ok=True)
            (target / "sources").mkdir(parents=True, exist_ok=True)
            src_deliv = src_path / "deliverables"
            if src_deliv.is_dir() and any(p.is_file() for p in src_deliv.rglob("*")):
                dst_deliv = target / "deliverables"
                if dst_deliv.exists():
                    shutil.rmtree(dst_deliv)
                shutil.copytree(src_deliv, dst_deliv)
            src_swarm = Path(str(current.get("swarm_dir") or (src_path / ".swarm")))
            dst_swarm = target / ".swarm"
            if src_swarm.is_dir():
                if dst_swarm.exists():
                    shutil.rmtree(dst_swarm)
                shutil.copytree(src_swarm, dst_swarm)
            provision_space_dir(target)
    except OSError as exc:
        return {"ok": False, "error": f"could not promote space: {exc}"}

    provision_space_dir(target)
    new_binding = None
    if conv and kind != PROJECT_CLASS:
        new_binding = _binding_set(
            conv,
            str(target),
            space_name=clean,
            kind="named",
            pinned=True,
            base_db_path=base_db_path,
        )
    elif conv and kind == PROJECT_CLASS:
        # Saving a project's config as a reusable Named Space must not hijack the chat.
        new_binding = current.get("binding")
    return {
        "ok": True,
        "saved": True,
        "promoted": kind != PROJECT_CLASS,
        "kind": "named",
        "space_kind": "named",
        "space_name": clean,
        "space_path": str(target),
        "path": str(target),
        "workspace_root": str(target),
        "project_root": str(target),
        "swarm_dir": str(target / ".swarm"),
        "pinned": True,
        "conversation_id": conv,
        "binding": new_binding,
        "source_kind": kind,
    }


def attach_space(
    conversation_id: str,
    name: str,
    *,
    session_id: str = "",
    data_dir: str | os.PathLike[str] | None = None,
    base_db_path: Any = None,
) -> dict[str, Any]:
    """Attach this conversation to an existing Named Space."""
    conv = conversation_key(session_id=session_id, conversation_id=conversation_id)
    try:
        clean = _validate_space_name(name)
        target = named_space_path(clean, data_dir=data_dir, create=False)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not target.is_dir() and data_dir is None:
        # Read-only backward compatibility for pre-v31 Named Spaces under plugin-data/.../spaces/.
        leg_root = legacy_spaces_root(create=False)
        leg_target = (leg_root / clean).resolve()
        try:
            if leg_target.is_relative_to(leg_root.resolve()) and leg_target.is_dir():
                target = leg_target
        except Exception:
            pass
    if not target.is_dir():
        return {"ok": False, "error": f"named space {clean!r} does not exist", "space_name": clean}
    if not conv:
        return {"ok": False, "error": "no conversation id to attach"}
    previous = _binding_get(conv, base_db_path=base_db_path)
    provision_space_dir(target)
    binding = _binding_set(
        conv,
        str(target),
        space_name=clean,
        kind="named",
        pinned=True,
        base_db_path=base_db_path,
    )
    purged_old = False
    if previous and previous.get("space_path"):
        old_path = Path(str(previous["space_path"]))
        if (
            str(previous.get("kind") or "") == "topic"
            and not bool(previous.get("pinned"))
            and old_path.resolve() != target.resolve()
        ):
            purged_old = _remove_space_tree(old_path, data_dir=data_dir)
    return {
        "ok": True,
        "attached": True,
        "kind": "named",
        "space_kind": "named",
        "space_name": clean,
        "space_path": str(target),
        "path": str(target),
        "workspace_root": str(target),
        "project_root": str(target),
        "swarm_dir": str(target / ".swarm"),
        "pinned": True,
        "conversation_id": conv,
        "binding": binding,
        "purged_previous_topic": purged_old,
    }


def detach_space(
    conversation_id: str,
    *,
    session_id: str = "",
    data_dir: str | os.PathLike[str] | None = None,
    base_db_path: Any = None,
) -> dict[str, Any]:
    """Detach this conversation from its current space binding."""
    conv = conversation_key(session_id=session_id, conversation_id=conversation_id)
    previous = _binding_get(conv, base_db_path=base_db_path) if conv else None
    removed = _binding_delete(conv, base_db_path=base_db_path) if conv else False
    purged = False
    if previous and previous.get("space_path"):
        old_path = Path(str(previous["space_path"]))
        if str(previous.get("kind") or "") == "topic" and not bool(previous.get("pinned")):
            purged = _remove_space_tree(old_path, data_dir=data_dir)
    return {
        "ok": True,
        "detached": bool(removed or previous),
        "previous": previous or {},
        "purged_topic": purged,
        "conversation_id": conv,
    }


def list_spaces(
    conversation_id: str = "",
    *,
    session_id: str = "",
    data_dir: str | os.PathLike[str] | None = None,
    base_db_path: Any = None,
) -> dict[str, Any]:
    """List bindings, Named Spaces on disk and the conversation's current space."""
    conv = conversation_key(session_id=session_id, conversation_id=conversation_id) if (session_id or conversation_id) else str(conversation_id or "")
    root = spaces_root(data_dir=data_dir, create=False)
    bindings = _binding_list(base_db_path=base_db_path)
    current = None
    if conv:
        current = next((b for b in bindings if str(b.get("conversation_id") or "") == conv), None)
    named: list[dict[str, Any]] = []
    topics: list[dict[str, Any]] = []
    seen_entry_paths: set[str] = set()
    seen_named: set[str] = set()
    for scan_root in _candidate_spaces_roots(data_dir=data_dir):
        if not scan_root.is_dir():
            continue
        try:
            entries = sorted(scan_root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            entries = []
        for entry in entries:
            if not entry.is_dir():
                continue
            try:
                norm_e = os.path.normcase(realpath_str(entry))
            except Exception:
                norm_e = str(entry)
            if norm_e in seen_entry_paths:
                continue
            seen_entry_paths.add(norm_e)
            if _TOPIC_DIR_RE.match(entry.name):
                topics.append({
                    "name": entry.name,
                    "space_name": entry.name,
                    "space_path": str(entry),
                    "path": str(entry),
                    "kind": "topic",
                    "pinned": False,
                    "ephemeral": True,
                })
            else:
                name_key = entry.name.lower()
                if name_key in seen_named:
                    continue
                seen_named.add(name_key)
                named.append({
                    "name": entry.name,
                    "space_name": entry.name,
                    "space_path": str(entry),
                    "path": str(entry),
                    "kind": "named",
                    "pinned": True,
                    "ephemeral": False,
                })
    all_spaces = [{**n, "origin": "named"} for n in named] + [{**t, "origin": "topic"} for t in topics]
    return {
        "ok": True,
        "conversation_id": conv,
        "spaces_root": str(root),
        "current": current or {},
        "bindings": bindings,
        "named": named,
        "topics": topics,
        "spaces": all_spaces,
    }


# ── ephemeral purge (on_session_delete) ──────────────────────────────────────
def purge_ephemeral_spaces_for_conversation(
    conversation_id: str = "",
    session_id: str = "",
    *,
    data_dir: str | os.PathLike[str] | None = None,
    base_db_path: Any = None,
    keep_pinned: bool = True,
) -> dict[str, Any]:
    """Delete unpinned ephemeral Topic Spaces bound to a deleted chat; keep Named Spaces."""
    keys: list[str] = []
    primary = conversation_key(session_id=session_id, conversation_id=conversation_id)
    for raw in (primary, str(conversation_id or "").strip(), str(session_id or "").strip()):
        if raw and raw not in keys:
            keys.append(raw)
    purged: list[str] = []
    kept: list[str] = []
    seen_paths: set[str] = set()
    for key in keys:
        binding = _binding_get(key, base_db_path=base_db_path)
        if not binding:
            continue
        kind = str(binding.get("kind") or "topic").strip().lower() or "topic"
        pinned = bool(binding.get("pinned"))
        path_text = str(binding.get("space_path") or "").strip()
        if not path_text or path_text in seen_paths:
            continue
        seen_paths.add(path_text)
        path = Path(path_text)
        ephemeral = kind == "topic" and not (pinned and keep_pinned)
        if ephemeral:
            removed = _remove_space_tree(path, data_dir=data_dir)
            _binding_delete(key, base_db_path=base_db_path)
            if removed:
                purged.append(path_text)
            elif path.exists():
                kept.append(path_text)
        else:
            kept.append(path_text)
    return {"ok": True, "purged": purged, "count": len(purged), "kept": kept}


# ── project/space init with instruction detection ────────────────────────────
def detect_instruction_files(project_root: str | os.PathLike[str] | None) -> list[str]:
    """Detect existing ``AGENTS.md`` / ``CLAUDE.md`` / ``.claude`` / ``.cursorrules``."""
    if not project_root:
        return []
    root = Path(project_root)
    found: list[str] = []
    for name in _INSTRUCTION_NAMES:
        try:
            if (root / name).exists():
                found.append(name)
        except OSError:
            continue
    return found


def link_instruction_files(
    swarm_dir: str | os.PathLike[str],
    project_root: str | os.PathLike[str],
    detected: list[str] | None = None,
) -> str:
    """Write ``.swarm/wiki/INSTRUCTIONS.md`` linking detected project instruction files."""
    names = detected if detected is not None else detect_instruction_files(project_root)
    if not names:
        return ""
    target = Path(swarm_dir) / "wiki" / "INSTRUCTIONS.md"
    lines = [
        "# Linked project instructions",
        "",
        "Detected instruction sources linked into this swarm workspace:",
        "",
    ]
    for name in names:
        lines.append(f"- `{name}`")
    return str(target) if write_text_safe(target, "\n".join(lines) + "\n") else ""


def init_space(
    cwd: str | os.PathLike[str] | None = None,
    *,
    session_id: str = "",
    conversation_id: str = "",
    topic: str = "",
    ctx: Any = None,
    link: bool = False,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    project_storage: str | None = None,
    run_override: dict[str, Any] | None = None,
    base_db_path: Any = None,
) -> dict[str, Any]:
    """``/swarm init``: create the standard tree, global library and detect instructions."""
    record = resolve_space(
        cwd=cwd,
        conversation_id=conversation_id,
        session_id=session_id,
        topic=topic,
        create=True,
        ctx=ctx,
        home=home,
        data_dir=data_dir,
        project_storage=project_storage,
        run_override=run_override,
        base_db_path=base_db_path,
    )
    if not record.get("ok"):
        return record
    space_path = Path(str(record.get("space_path") or ""))
    kind = str(record.get("kind") or PROJECT_CLASS)
    if kind == PROJECT_CLASS:
        mode = str(record.get("project_storage") or project_storage or "project_dir")
        swarm_dir = _cascade.ensure_swarm_tree(
            project_root=space_path,
            project_storage=mode,
            data_dir=data_dir,
            home=home,
        )
    else:
        provision_space_dir(space_path)
        swarm_dir = _cascade.ensure_swarm_tree(
            project_root=space_path,
            swarm_dir=space_path / ".swarm",
            minimal=False,
        )
    _cascade.ensure_global_library(home=home)
    detected = detect_instruction_files(space_path) if kind == PROJECT_CLASS else []
    linked_file = link_instruction_files(swarm_dir, space_path, detected) if link and detected else ""
    return {
        "ok": True,
        "space": record,
        "kind": kind,
        "space_path": str(space_path),
        "project_root": str(record.get("project_root") or space_path),
        "deliverables": space_deliverables(space_path),
        "swarm_dir": str(swarm_dir),
        "hidden": bool(record.get("hidden")),
        "detected_instructions": detected,
        "linked": bool(link and detected),
        "linked_file": linked_file,
    }


__all__ = [
    "HOMELESS_CLASS",
    "PROJECT_CLASS",
    "attach_space",
    "classify_cwd",
    "conversation_key",
    "create_topic_space",
    "current_agent_cwd",
    "detach_space",
    "detect_instruction_files",
    "init_space",
    "is_homeless_default",
    "legacy_spaces_root",
    "link_instruction_files",
    "list_spaces",
    "named_space_path",
    "provision_space_dir",
    "purge_ephemeral_spaces_for_conversation",
    "resolve_space",
    "resolve_workspace",
    "save_space",
    "space_deliverables",
    "spaces_root",
    "topic_slug",
]

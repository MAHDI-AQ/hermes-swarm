"""Portable ``*.swarm.yaml`` bundle export/import (Wave 28.3).

A pack carries the portable, non-personal parts of a ``.swarm`` control tree:
``project.yaml``, ``PINNED.md`` and the ``roles/ workflows/ rubrics/ templates/ wiki/``
folders. Personal ``local.yaml`` overrides, the staged ``outbox/``, quarantined
``tools/`` and the internal ``brain/`` never leave the machine; obvious secret files are
skipped and home-directory prefixes are redacted from exported text.
"""

from __future__ import annotations

import contextlib
import os
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

try:
    from . import cascade as _cascade
    from ._common import (
        plugin_module,
        read_text_safe,
        write_text_safe,
        yaml_dump_text,
        yaml_load_text,
    )
except ImportError:  # pragma: no cover - flat fallback
    import cascade as _cascade  # type: ignore
    from _common import (  # type: ignore
        plugin_module,
        read_text_safe,
        write_text_safe,
        yaml_dump_text,
        yaml_load_text,
    )

PACK_KIND = "swarmpack"
PACK_SCHEMA_VERSION = 1
EXPORT_EXACT = ("project.yaml", "PINNED.md")
EXPORT_DIRS = ("roles", "workflows", "rubrics", "templates", "wiki")
_IMPORT_EXACT = frozenset(EXPORT_EXACT)
_IMPORT_DIRS = frozenset(EXPORT_DIRS)
_SENSITIVE_NAME_BITS = (
    "secret",
    "credential",
    "password",
    "passwd",
    "private_key",
    "id_rsa",
    "id_ed25519",
    ".env",
    "apikey",
    "api_key",
    "access_token",
    "refresh_token",
)
_MAX_PACK_BYTES = 20 * 1024 * 1024


def _home_prefixes(home: str | os.PathLike[str] | None = None) -> list[str]:
    cands: list[str] = []
    try:
        cands.append(str(Path.home()))
    except Exception:
        pass
    try:
        cands.append(str(_cascade.hermes_home_dir()))
    except Exception:
        pass
    if home is not None:
        cands.append(str(Path(home).expanduser()))
    out: list[str] = []
    for raw in cands:
        text = str(raw or "").strip()
        if len(text) > 3 and text not in out:
            out.append(text)
    # Longest first so the deepest prefix is replaced once.
    out.sort(key=len, reverse=True)
    return out


def _redact_text(text: str, prefixes: list[str]) -> str:
    out = str(text or "")
    for pref in prefixes:
        for variant in {pref, pref.replace("\\", "/"), pref.replace("/", "\\")}:
            if variant and variant in out:
                out = out.replace(variant, "~")
    return out


def _sensitive_relpath(rel: str) -> bool:
    low = rel.lower()
    name = PurePosixPath(low).name
    if name in ("local.yaml", "local.yml"):
        return True
    if any(bit in name for bit in _SENSITIVE_NAME_BITS):
        return True
    return False


def _resolve_swarm_dir(
    *,
    project_root: str | os.PathLike[str] | None,
    space_path: str | os.PathLike[str] | None,
    swarm_dir: str | os.PathLike[str] | None,
    data_dir: str | os.PathLike[str] | None,
    home: str | os.PathLike[str] | None,
    project_storage: str | None,
) -> Path | None:
    if swarm_dir is not None:
        return Path(swarm_dir).expanduser().resolve()
    root = project_root if project_root is not None else space_path
    if root is None:
        return None
    base = Path(root).expanduser().resolve()
    if space_path is not None and project_root is None:
        return base / ".swarm"
    mode = project_storage or _cascade.project_storage_mode(base, home=home)
    return _cascade.resolve_swarm_dir(base, project_storage=mode, data_dir=data_dir, home=home).resolve()


def _resolve_target_workspace(
    *,
    project_root: str | os.PathLike[str] | None,
    space_path: str | os.PathLike[str] | None,
    swarm_dir: str | os.PathLike[str] | None,
    data_dir: str | os.PathLike[str] | None,
    home: str | os.PathLike[str] | None,
    project_storage: str | None,
) -> Path | None:
    root = project_root if project_root is not None else space_path
    if root is None and swarm_dir is not None:
        return Path(swarm_dir).expanduser().resolve().parent
    return Path(root).expanduser().resolve() if root is not None else None


def _collect_files(swarm_dir: Path, prefixes: list[str]) -> tuple[dict[str, str], list[str]]:
    files: dict[str, str] = {}
    skipped: list[str] = []
    if not swarm_dir.is_dir():
        return files, skipped
    for exact in EXPORT_EXACT:
        path = swarm_dir / exact
        if path.is_file():
            rel = exact
            if _sensitive_relpath(rel):
                skipped.append(rel)
                continue
            files[rel] = _redact_text(read_text_safe(path), prefixes)
    for folder in EXPORT_DIRS:
        base = swarm_dir / folder
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.rglob("*"), key=lambda p: str(p).lower())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_file():
                continue
            rel_path = entry.relative_to(swarm_dir)
            if any(part.startswith(".") for part in rel_path.parts):
                continue
            rel = rel_path.as_posix()
            if _sensitive_relpath(rel):
                skipped.append(rel)
                continue
            try:
                if entry.stat().st_size > 2 * 1024 * 1024:
                    skipped.append(rel)
                    continue
            except OSError:
                continue
            files[rel] = _redact_text(read_text_safe(entry), prefixes)
    return files, skipped


def export_pack(
    out_path: str | os.PathLike[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    space_path: str | os.PathLike[str] | None = None,
    swarm_dir: str | os.PathLike[str] | None = None,
    name: str = "",
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    project_storage: str | None = None,
) -> dict[str, Any]:
    """Export a ``.swarm`` tree to ``<out_path>.swarm.yaml`` (portable files only)."""
    if not str(out_path or "").strip():
        return {"ok": False, "error": "export path is required (e.g. /swarm pack export my.swarm.yaml)"}
    sdir = _resolve_swarm_dir(
        project_root=project_root,
        space_path=space_path,
        swarm_dir=swarm_dir,
        data_dir=data_dir,
        home=home,
        project_storage=project_storage,
    )
    if sdir is None:
        return {"ok": False, "error": "no .swarm directory to export"}
    if not sdir.is_dir():
        return {"ok": False, "error": f"no .swarm directory at {sdir}"}
    target_root = _resolve_target_workspace(
        project_root=project_root,
        space_path=space_path,
        swarm_dir=sdir,
        data_dir=data_dir,
        home=home,
        project_storage=project_storage,
    )
    prefixes = _home_prefixes(home)
    files, skipped = _collect_files(sdir, prefixes)
    pack_name = str(name or "").strip() or (
        (target_root.name if target_root is not None else sdir.parent.name) or "swarm-space"
    )
    pack = {
        "kind": PACK_KIND,
        "schema_version": PACK_SCHEMA_VERSION,
        "name": pack_name,
        "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": files,
    }
    out = Path(str(out_path)).expanduser()
    if not out.is_absolute():
        out = Path.cwd() / out
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(yaml_dump_text(pack), encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": f"could not write pack: {exc}"}
    return {
        "ok": True,
        "path": str(out),
        "name": pack_name,
        "files": sorted(files.keys()),
        "count": len(files),
        "skipped": skipped,
        "swarm_dir": str(sdir),
        "bytes": out.stat().st_size if out.exists() else 0,
    }


def _safe_import_rel(rel: Any) -> str | None:
    raw = str(rel or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or raw.startswith("~"):
        return None
    if ":" in raw.split("/", 1)[0]:
        return None
    pure = PurePosixPath(raw)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        return None
    rel_norm = pure.as_posix()
    parts = pure.parts
    if len(parts) == 1:
        return rel_norm if rel_norm in _IMPORT_EXACT else None
    if parts[0] not in _IMPORT_DIRS:
        return None
    if _sensitive_relpath(rel_norm):
        return None
    return rel_norm


def import_pack(
    src_path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
    space_path: str | os.PathLike[str] | None = None,
    swarm_dir: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    project_storage: str | None = None,
) -> dict[str, Any]:
    """Validate and import a ``.swarm.yaml`` pack into the workspace's ``.swarm`` tree."""
    src = Path(str(src_path or "")).expanduser()
    if not src.is_file():
        return {"ok": False, "error": f"no pack file at {src}"}
    try:
        if src.stat().st_size > _MAX_PACK_BYTES:
            return {"ok": False, "error": "pack is larger than 20MB; refusing to import"}
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"ok": False, "error": f"cannot read pack: {exc}"}
    doc = yaml_load_text(text, None)
    if not isinstance(doc, dict):
        return {"ok": False, "error": "pack is not a YAML mapping"}
    if str(doc.get("kind") or "").strip().lower() != PACK_KIND:
        return {"ok": False, "error": "not a hermes-swarm pack (kind: swarmpack required)"}
    try:
        version = int(doc.get("schema_version") or 0)
    except (TypeError, ValueError):
        version = 0
    if version <= 0 or version > PACK_SCHEMA_VERSION:
        return {"ok": False, "error": f"unsupported pack schema_version {doc.get('schema_version')!r}"}
    files = doc.get("files")
    if not isinstance(files, dict):
        return {"ok": False, "error": "pack has no files mapping"}

    sdir = _resolve_swarm_dir(
        project_root=project_root,
        space_path=space_path,
        swarm_dir=swarm_dir,
        data_dir=data_dir,
        home=home,
        project_storage=project_storage,
    )
    if sdir is None:
        return {"ok": False, "error": "no workspace to import into"}
    target_root = _resolve_target_workspace(
        project_root=project_root,
        space_path=space_path,
        swarm_dir=sdir,
        data_dir=data_dir,
        home=home,
        project_storage=project_storage,
    )
    if target_root is not None:
        mode = project_storage or _cascade.project_storage_mode(target_root, home=home)
        _cascade.ensure_swarm_tree(
            project_root=target_root,
            project_storage=mode,
            data_dir=data_dir,
            home=home,
        )
    else:
        with contextlib.suppress(OSError):
            sdir.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    skipped: list[str] = []
    for rel_raw, content in sorted(files.items(), key=lambda kv: str(kv[0]).lower()):
        rel = _safe_import_rel(rel_raw)
        if rel is None:
            skipped.append(str(rel_raw))
            continue
        body = content if isinstance(content, str) else ("" if content is None else str(content))
        dest = sdir / PurePosixPath(rel)
        try:
            if not dest.resolve().is_relative_to(sdir.resolve()):
                skipped.append(str(rel_raw))
                continue
        except Exception:
            skipped.append(str(rel_raw))
            continue
        if write_text_safe(dest, body):
            written.append(rel)
        else:
            skipped.append(str(rel_raw))
    return {
        "ok": True,
        "path": str(src),
        "name": str(doc.get("name") or "").strip(),
        "swarm_dir": str(sdir),
        "files": written,
        "count": len(written),
        "skipped": skipped,
    }


__all__ = ["PACK_KIND", "PACK_SCHEMA_VERSION", "export_pack", "import_pack"]

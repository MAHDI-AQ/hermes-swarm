#!/usr/bin/env python3
"""Install, verify, or remove the Hermes Swarm plugin halves.

    python scripts/install.py            # copy plugin, desktop, and all skills into $HERMES_HOME & enable
    python scripts/install.py --dry-run  # show the plan, touch nothing
    python scripts/install.py --verify   # verify SHA-256 parity, manifests, config, versions, namespaces, imports
    python scripts/install.py --uninstall

Exit codes:
    0 — success
    1 — verification or fatal error
    3 — PARTIAL_LOCKED: one or more target files were locked on Windows (existing sibling files left intact)

The config edit is line-based on purpose: config.yaml carries comments and a
round-trip through a YAML dumper would destroy them. Every write is backed up
to config.yaml.bak-hermes-swarm and validated with yaml.safe_load afterwards —
if the result does not parse, the backup is restored and the script exits 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = ROOT / "packages" / "plugin"
DESKTOP_SRC = ROOT / "packages" / "desktop"
SKILLS_SRC = PLUGIN_SRC / "skills"
ID = "hermes-swarm"
MANIFEST_FILENAME = ".install-manifest.json"
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PARTIAL_LOCKED = 3

IGNORE = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".pytest_cache",
    "tests",
    "src",
    "build.mjs",
    ".plugin-under-test.mjs",
    ".sdk-stub.mjs",
    ".DS_Store",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "node_modules",
    ".venv-test",
    ".venv",
    ".hermes-tmp.*",
    MANIFEST_FILENAME,
)
PRUNE_ON_INSTALL = frozenset({".pytest_cache", "tests", ".plugin-under-test.mjs", ".sdk-stub.mjs", ".DS_Store"})
BRIDGE_DIRS = ("hermes-swarm-bridge", "antigravity-hermes-bridge")


def hermes_home(override: str = "") -> Path:
    """Resolve HERMES_HOME identically to ``packages/plugin/path_utils.py:hermes_home``."""
    if override and override.strip():
        return Path(override.strip()).expanduser()
    env = str(os.environ.get("HERMES_HOME") or "").strip()
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        local_app = str(os.environ.get("LOCALAPPDATA") or "").strip()
        if local_app:
            cand = Path(local_app) / "hermes"
            if cand.exists():
                return cand
            dot_cand = Path.home() / ".hermes"
            if dot_cand.exists():
                return dot_cand
            return cand
    return Path.home() / ".hermes"


def discover_skill_dirs(skills_src: Path | None = None) -> list[Path]:
    base = skills_src if skills_src is not None else SKILLS_SRC
    if not base.is_dir():
        return []
    return sorted([p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")], key=lambda p: p.name)


# ---------------------------------------------------------------- config edits

_EOL = "\x0d\n"


def _blocks(lines: list[str]) -> tuple[int, int] | None:
    """(start, end) of the top-level ``plugins:`` block, or None if absent."""
    start = next(
        (i for i, l in enumerate(lines) if re.match(r"^plugins:\s*(?:\{\s*\})?\s*(?:#.*)?$", l.rstrip(_EOL))),
        -1,
    )
    if start < 0:
        return None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        stripped = lines[i].rstrip(_EOL)
        if stripped and not stripped.startswith((" ", "\t", "#")):
            end = i
            break
    while end > start + 1:
        prev = lines[end - 1]
        if not prev.strip():
            end -= 1
        elif prev.lstrip(_EOL).startswith("#") and not prev.startswith((" ", "\t")):
            end -= 1
        else:
            break
    return start, end


def _ensure_plugins_structure(text: str) -> str:
    """Idempotently ensure ``plugins:``, ``  enabled:``, and ``  disabled:`` exist."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    bounds = _blocks(lines)
    if bounds is None:
        if lines and lines[-1].strip():
            lines.append("\n")
        lines.extend(["plugins:\n", "  enabled:\n", "  disabled:\n"])
        return "".join(lines)

    start, end = bounds
    # Normalize inline empty mapping `plugins: {}` while preserving inline comments
    m_empty = re.match(r"^plugins:\s*\{\s*\}(\s*(?:#.*)?)$", lines[start].rstrip(_EOL))
    if m_empty:
        lines[start] = f"plugins:{m_empty.group(1)}\n"

    has_enabled = False
    has_disabled = False
    new_lines: list[str] = []
    for idx, line in enumerate(lines):
        if start < idx < end:
            m_en = re.match(r"^  enabled:\s*\[\s*(.*?)\s*\]\s*(?:#.*)?$", line.rstrip(_EOL))
            m_dis = re.match(r"^  disabled:\s*\[\s*(.*?)\s*\]\s*(?:#.*)?$", line.rstrip(_EOL))
            if m_en:
                has_enabled = True
                new_lines.append("  enabled:\n")
                inner = m_en.group(1).strip()
                if inner:
                    for item in inner.split(","):
                        val = item.strip().strip("'\"")
                        if val:
                            new_lines.append(f"    - {val}\n")
                continue
            if m_dis:
                has_disabled = True
                new_lines.append("  disabled:\n")
                inner = m_dis.group(1).strip()
                if inner:
                    for item in inner.split(","):
                        val = item.strip().strip("'\"")
                        if val:
                            new_lines.append(f"    - {val}\n")
                continue
            if re.match(r"^  enabled:\s*(?:#.*)?$", line.rstrip(_EOL)):
                has_enabled = True
            elif re.match(r"^  disabled:\s*(?:#.*)?$", line.rstrip(_EOL)):
                has_disabled = True
        new_lines.append(line)

    lines = new_lines
    bounds = _blocks(lines)
    assert bounds is not None
    start, end = bounds
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    additions: list[str] = []
    if not has_enabled:
        additions.append("  enabled:\n")
    if not has_disabled:
        additions.append("  disabled:\n")
    if additions:
        lines[insert_at:insert_at] = additions
    return "".join(lines)


def _list_bounds(lines: list[str], key: str) -> tuple[int, int] | None:
    bounds = _blocks(lines)
    if bounds is None:
        return None
    start, end = bounds
    for i in range(start, end):
        if re.match(rf"^  {re.escape(key)}:\s*(?:#.*)?$", lines[i].rstrip(_EOL)):
            j = i + 1
            while j < end and lines[j].startswith("    - "):
                j += 1
            return i, j
    return None


def _line_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _split_yaml_comment(raw: str) -> tuple[str, str]:
    """Split trailing ``# comment`` outside quotes, returning ``(value, comment_with_ws)``."""
    in_s = False
    in_d = False
    for idx, ch in enumerate(raw):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif ch == "#" and not in_s and not in_d and (idx == 0 or raw[idx - 1].isspace()):
            val = raw[:idx].rstrip()
            return val, raw[len(val):]
    return raw.rstrip(), ""


def _subblock_end(lines: list[str], key_idx: int, parent_end: int, key_indent: int) -> int:
    """Return exclusive end index of the mapping block starting at ``key_idx``."""
    end = parent_end
    for k in range(key_idx + 1, parent_end):
        stripped = lines[k].strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _line_indent(lines[k]) <= key_indent:
            end = k
            break
    while end > key_idx + 1 and not lines[end - 1].strip():
        end -= 1
    return end


def _ensure_allow_gateway_injection(text: str) -> str:
    """Idempotently ensure ``plugins.entries.hermes-swarm.allow_gateway_injection: true``."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    bounds = _blocks(lines)
    if bounds is None:
        return text
    start, end = bounds

    # Locate `  entries:` inside top-level `plugins:` block
    ent_i = -1
    ent_indent = "  "
    for i in range(start + 1, end):
        m = re.match(r"^( +)entries:(.*)$", lines[i].rstrip(_EOL))
        if m and len(m.group(1)) == 2:
            ent_i = i
            ent_indent = m.group(1)
            break

    if ent_i < 0:
        lines[end:end] = [
            f"{ent_indent}entries:\n",
            f"{ent_indent}  {ID}:\n",
            f"{ent_indent}    allow_gateway_injection: true\n",
        ]
        return "".join(lines)

    ent_rest = lines[ent_i].rstrip(_EOL).split(":", 1)[1]
    ent_val, ent_comment = _split_yaml_comment(ent_rest)
    if ent_val.strip() == "{}":
        lines[ent_i] = f"{ent_indent}entries:{ent_comment}\n"
        lines[ent_i + 1 : ent_i + 1] = [
            f"{ent_indent}  {ID}:\n",
            f"{ent_indent}    allow_gateway_injection: true\n",
        ]
        return "".join(lines)
    if ent_val.strip().startswith("{") and ent_val.strip().endswith("}"):
        parsed_ent = yaml.safe_load(ent_val.strip())
        if isinstance(parsed_ent, dict):
            our_obj = parsed_ent.get(ID)
            if not isinstance(our_obj, dict):
                our_obj = {}
            our_obj["allow_gateway_injection"] = True
            parsed_ent[ID] = our_obj
            dumped = yaml.safe_dump(parsed_ent, sort_keys=False).splitlines(keepends=True)
            block = [f"{ent_indent}entries:{ent_comment}\n"] + [f"{ent_indent}  {dl}" for dl in dumped]
            lines[ent_i : ent_i + 1] = block
            return "".join(lines)

    ent_end = _subblock_end(lines, ent_i, end, len(ent_indent))

    # Locate `<child_indent>hermes-swarm:` under `entries:`
    hs_i = -1
    hs_indent = ent_indent + "  "
    detected_child_indent: str | None = None
    for i in range(ent_i + 1, ent_end):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#"):
            continue
        ind_len = _line_indent(lines[i])
        if ind_len > len(ent_indent):
            if detected_child_indent is None:
                detected_child_indent = " " * ind_len
            if ind_len == len(detected_child_indent):
                m_hs = re.match(rf"^( +){re.escape(ID)}:(.*)$", lines[i].rstrip(_EOL))
                if m_hs:
                    hs_i = i
                    hs_indent = m_hs.group(1)
                    break

    if hs_i < 0:
        child_indent = detected_child_indent or (ent_indent + "  ")
        lines[ent_end:ent_end] = [
            f"{child_indent}{ID}:\n",
            f"{child_indent}  allow_gateway_injection: true\n",
        ]
        return "".join(lines)

    hs_rest = lines[hs_i].rstrip(_EOL).split(":", 1)[1]
    hs_val, hs_comment = _split_yaml_comment(hs_rest)
    if hs_val.strip() == "{}":
        lines[hs_i] = f"{hs_indent}{ID}:{hs_comment}\n"
        lines[hs_i + 1 : hs_i + 1] = [f"{hs_indent}  allow_gateway_injection: true\n"]
        return "".join(lines)
    if hs_val.strip().startswith("{") and hs_val.strip().endswith("}"):
        parsed_hs = yaml.safe_load(hs_val.strip())
        if isinstance(parsed_hs, dict):
            if parsed_hs.get("allow_gateway_injection") is True:
                return "".join(lines)
            parsed_hs["allow_gateway_injection"] = True
            dumped = yaml.safe_dump(parsed_hs, sort_keys=False).splitlines(keepends=True)
            block = [f"{hs_indent}{ID}:{hs_comment}\n"] + [f"{hs_indent}  {dl}" for dl in dumped]
            lines[hs_i : hs_i + 1] = block
            return "".join(lines)

    hs_end = _subblock_end(lines, hs_i, ent_end, len(hs_indent))

    # Locate `allow_gateway_injection:` under `hermes-swarm:`
    detected_sub_indent: str | None = None
    for i in range(hs_i + 1, hs_end):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#"):
            continue
        ind_len = _line_indent(lines[i])
        if ind_len > len(hs_indent):
            if detected_sub_indent is None:
                detected_sub_indent = " " * ind_len
            if ind_len == len(detected_sub_indent):
                m_agi = re.match(r"^( +)allow_gateway_injection:(.*)$", lines[i].rstrip(_EOL))
                if m_agi:
                    agi_val, agi_comment = _split_yaml_comment(m_agi.group(2))
                    if agi_val.strip().lower() == "true":
                        return "".join(lines)
                    lines[i] = f"{m_agi.group(1)}allow_gateway_injection: true{agi_comment}\n"
                    return "".join(lines)

    sub_indent = detected_sub_indent or (hs_indent + "  ")
    lines[hs_end:hs_end] = [f"{sub_indent}allow_gateway_injection: true\n"]
    return "".join(lines)


def enable_plugin(text: str) -> str:
    text = _ensure_plugins_structure(text)
    lines = text.splitlines(keepends=True)
    en = _list_bounds(lines, "enabled")
    if en is not None:
        en_i, en_j = en
        entry = f"    - {ID}\n"
        if not any(l.strip() == f"- {ID}" for l in lines[en_i + 1 : en_j]):
            lines.insert(en_j, entry)
    dis = _list_bounds(lines, "disabled")
    if dis is not None:
        dis_i, dis_j = dis
        lines = [l for k, l in enumerate(lines) if not (dis_i < k < dis_j and l.strip() == f"- {ID}")]
    return _ensure_allow_gateway_injection("".join(lines))


def disable_plugin(text: str) -> str:
    lines = text.splitlines(keepends=True)
    if _blocks(lines) is None:
        return text
    b = _list_bounds(lines, "enabled")
    if b is not None:
        i, j = b
        lines = [l for k, l in enumerate(lines) if not (i < k < j and l.strip() == f"- {ID}")]
    b = _list_bounds(lines, "disabled")
    if b is not None:
        entry = f"    - {ID}\n"
        if not any(l.strip() == f"- {ID}" for l in lines[b[0] + 1 : b[1]]):
            lines.insert(b[1], entry)
    return "".join(lines)


def patch_config(home: Path, enable: bool, dry: bool) -> None:
    cfg = home / "config.yaml"
    if not cfg.exists():
        if not enable:
            print(f"config: {cfg} not present (nothing to disable)")
            return
        original = ""
    else:
        original = cfg.read_text(encoding="utf-8")
    updated = enable_plugin(original) if enable else disable_plugin(original)
    if updated == original:
        print("config: already in the requested state")
        return
    try:
        parsed = yaml.safe_load(updated)
        if not isinstance(parsed, dict):
            raise ValueError("top-level YAML must be a mapping")
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"refusing to write: edited YAML does not parse ({exc})")
    if dry:
        print(f"config: would {'enable' if enable else 'disable'} {ID} in {cfg}")
        return
    cfg.parent.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    had_original = cfg.exists()
    if had_original:
        backup = cfg.with_suffix(".yaml.bak-hermes-swarm")
        backup.write_text(original, encoding="utf-8")
    try:
        cfg.write_text(updated, encoding="utf-8")
        reparsed = yaml.safe_load(cfg.read_text(encoding="utf-8"))
        if not isinstance(reparsed, dict):
            raise ValueError("written YAML did not re-parse as a mapping")
    except Exception as exc:  # noqa: BLE001
        if had_original and backup is not None and backup.exists():
            cfg.write_text(backup.read_text(encoding="utf-8"), encoding="utf-8")
        raise SystemExit(f"config write validation failed ({exc}); restored backup")
    if had_original and backup is not None:
        print(f"config: {ID} {'enabled' if enable else 'disabled'} (backup {backup.name})")
    else:
        print(f"config: created {cfg} with {ID} enabled")


# ---------------------------------------------------------------- filesystem helpers

def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _collect_tree_files(root: Path, *, ignore=None, exclude_manifest: bool = True) -> dict[str, Path]:
    """Recursively collect ``{posix_relpath: full_path}`` under *root* applying *ignore*."""
    out: dict[str, Path] = {}
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dp = Path(dirpath)
        ignored = set(ignore(dirpath, list(dirnames) + list(filenames))) if ignore is not None else set()
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for fname in sorted(filenames):
            if fname in ignored:
                continue
            fpath = dp / fname
            rel = fpath.relative_to(root).as_posix()
            if exclude_manifest and rel == MANIFEST_FILENAME:
                continue
            out[rel] = fpath
    return out


def _rmtree_safe(path: Path) -> list[str]:
    """Windows/POSIX-safe recursive remove clearing read-only bits.

    Returns a list of locked paths that could not be removed (empty on full success).
    Never raises an unhandled ``PermissionError`` on locked handles.
    """
    if not path.exists() and not path.is_symlink():
        return []
    if path.is_symlink() or path.is_file():
        try:
            path.unlink()
            return []
        except OSError:
            try:
                os.chmod(path, stat.S_IRWXU)
                path.unlink()
                return []
            except OSError:
                return [str(path)]

    # Never recurse into a Windows NTFS directory junction
    try:
        st = os.lstat(path)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if bool(getattr(st, "st_file_attributes", 0) & reparse_flag):
            try:
                os.rmdir(path)
                return []
            except OSError:
                return [str(path)]
    except OSError:
        pass

    locked_files: list[str] = []
    locked_dirs: list[str] = []
    root_abs = os.path.abspath(str(path))

    def _recover(func, p: str, _exc: BaseException | None = None) -> None:
        try:
            os.chmod(p, stat.S_IRWXU)
        except OSError:
            pass
        parent = os.path.dirname(p)
        if parent and os.path.abspath(parent).startswith(root_abs):
            try:
                os.chmod(parent, stat.S_IRWXU)
            except OSError:
                pass
        try:
            func(p)
        except FileNotFoundError:
            return
        except OSError:
            if os.path.isdir(p) and not os.path.islink(p):
                if p not in locked_dirs:
                    locked_dirs.append(p)
            else:
                if p not in locked_files:
                    locked_files.append(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=lambda f, p, e: _recover(f, p, e))
    else:
        shutil.rmtree(path, onerror=lambda f, p, _ei: _recover(f, p))

    if locked_files:
        return locked_files
    if locked_dirs:
        return locked_dirs
    if path.exists():
        return [str(path)]
    return []


def _prune_empty_dirs(root: Path) -> None:
    """Best-effort bottom-up removal of empty subdirectories inside *root*."""
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        dp = Path(dirpath)
        if dp == root:
            continue
        try:
            if not any(dp.iterdir()):
                dp.rmdir()
        except OSError:
            pass


def _extract_frontmatter_version(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\x0d?\n(.*?)\x0d?\n---", text, re.DOTALL)
    if m:
        vm = re.search(r"^version:\s*(.+?)\s*$", m.group(1), re.MULTILINE)
        if vm:
            return vm.group(1).strip().strip("\"'")
    vm = re.search(r"^version:\s*(.+?)\s*$", text, re.MULTILINE)
    return vm.group(1).strip().strip("\"'") if vm else ""


def _detect_tree_version(tree: Path, fallback: str = "") -> str:
    pyaml = tree / "plugin.yaml"
    if pyaml.is_file():
        try:
            data = yaml.safe_load(pyaml.read_text(encoding="utf-8")) or {}
            ver = str(data.get("version") or "").strip()
            if ver:
                return ver
        except Exception:  # noqa: BLE001
            pass
    pkg = tree / ".hermes-package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            ver = str(data.get("version") or "").strip()
            if ver:
                return ver
        except Exception:  # noqa: BLE001
            pass
    skill_md = tree / "SKILL.md"
    if skill_md.is_file():
        try:
            ver = _extract_frontmatter_version(skill_md)
            if ver:
                return ver
        except Exception:  # noqa: BLE001
            pass
    if fallback:
        return fallback
    repo_pyaml = PLUGIN_SRC / "plugin.yaml"
    if repo_pyaml.is_file():
        try:
            data = yaml.safe_load(repo_pyaml.read_text(encoding="utf-8")) or {}
            return str(data.get("version") or "").strip()
        except Exception:  # noqa: BLE001
            pass
    return "unknown"


def _build_manifest(
    *,
    version: str,
    source_dir: Path,
    file_hashes: dict[str, str],
    partial_locked: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "version": version or "unknown",
        "installed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_dir": str(source_dir.resolve()),
        "files": dict(sorted(file_hashes.items())),
    }
    if partial_locked:
        payload["partial_locked"] = list(partial_locked)
    return payload


def _write_manifest_atomic(dst: Path, payload: dict[str, Any], pid: int) -> None:
    manifest_path = dst / MANIFEST_FILENAME
    tmp_path = dst / f"{MANIFEST_FILENAME}.new-{pid}"
    content = json.dumps(payload, indent=2, sort_keys=False) + "\n"
    try:
        tmp_path.write_text(content, encoding="utf-8")
        try:
            os.replace(tmp_path, manifest_path)
        except PermissionError:
            if manifest_path.exists():
                os.chmod(manifest_path, stat.S_IRWXU)
            os.replace(tmp_path, manifest_path)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------- atomic stage-and-swap copy

def copy_tree(src: Path, dst: Path, dry: bool, *, version: str = "") -> list[str]:
    """Atomically stage-and-swap ``src`` into ``dst`` with Windows lock-safe fallback.

    Step 1 (Stage):
      Copy the clean tree into sibling ``dst.parent / f".{dst.name}.staging-{pid}"``
      using ``IGNORE`` (recursively preserving subpackages like ``_bus/``, ``_hooks/``,
      ``dashboard/``, etc.) and compute ``.install-manifest.json`` SHA-256 hashes.
    Step 2 (Swap):
      Attempt atomic directory swap: rename ``dst -> dst.old-{pid}``, rename
      ``staging -> dst``, then best-effort ``_rmtree_safe(dst.old-{pid})``.
      If renaming ``dst`` fails (open Windows handle), NEVER pre-delete existing
      files: copy each staged file to ``<rel>.new-{pid}`` and ``os.replace()`` into
      place, recording any locked files. Prune obsolete files ONLY when zero files
      were locked.
    Step 3 (Manifest Receipt):
      Ensure ``.install-manifest.json`` is written inside ``dst`` with SHA-256 hashes.

    Returns a list of relative paths that remained locked (empty on complete install).
    """
    if not src.is_dir():
        raise SystemExit(f"missing source tree {src}")
    if dry:
        print(f"files: would copy {src} -> {dst}")
        return []

    pid = os.getpid()
    dst.parent.mkdir(parents=True, exist_ok=True)
    staging = dst.parent / f".{dst.name}.staging-{pid}"
    backup_old = dst.parent / f"{dst.name}.old-{pid}"

    # Clean up any leftover temp dirs from a previously aborted same-PID run
    if staging.exists():
        _rmtree_safe(staging)
    if backup_old.exists():
        _rmtree_safe(backup_old)

    # Step 1: Stage complete clean tree + manifest
    try:
        shutil.copytree(src, staging, ignore=IGNORE)
        staged_files = _collect_tree_files(staging, exclude_manifest=True)
        staged_hashes = {rel: _sha256_file(fpath) for rel, fpath in staged_files.items()}
        manifest_ver = _detect_tree_version(staging, fallback=version)
        manifest_payload = _build_manifest(
            version=manifest_ver,
            source_dir=src,
            file_hashes=staged_hashes,
        )
        (staging / MANIFEST_FILENAME).write_text(
            json.dumps(manifest_payload, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )
    except Exception:
        _rmtree_safe(staging)
        raise

    # Step 2a: Attempt atomic directory swap (zero mixed-version window)
    swapped = False
    if not dst.exists():
        try:
            os.rename(staging, dst)
            swapped = True
        except OSError:
            swapped = False
    else:
        moved_old = False
        try:
            os.rename(dst, backup_old)
            moved_old = True
            os.rename(staging, dst)
            swapped = True
        except OSError:
            swapped = False
            if moved_old and not dst.exists() and backup_old.exists():
                try:
                    os.rename(backup_old, dst)
                except OSError:
                    pass

    if swapped:
        old_locked = _rmtree_safe(backup_old) if backup_old.exists() else []
        note = f" (deferred cleanup: {backup_old.name})" if old_locked else ""
        print(f"files: {dst} ({len(staged_hashes)} files staged+swapped){note}")
        return []

    # Step 2b: Windows open-handle fallback — NEVER delete existing files before replacing!
    locked_files: list[str] = []
    dst.mkdir(parents=True, exist_ok=True)
    for rel, staged_path in staged_files.items():
        target_path = dst / Path(*rel.split("/"))
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f"{target_path.name}.new-{pid}")
        try:
            shutil.copy2(staged_path, tmp_path)
            try:
                os.replace(tmp_path, target_path)
            except PermissionError:
                try:
                    if target_path.exists():
                        os.chmod(target_path, stat.S_IRWXU)
                    os.replace(tmp_path, target_path)
                except OSError:
                    locked_files.append(rel)
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
            except OSError:
                locked_files.append(rel)
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        except OSError:
            locked_files.append(rel)
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    # Prune obsolete files ONLY when zero files were locked
    if not locked_files:
        existing_files = _collect_tree_files(
            dst,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            exclude_manifest=True,
        )
        obsolete_rels = sorted(set(existing_files.keys()) - set(staged_files.keys()))
        for obs_rel in obsolete_rels:
            obs_path = existing_files[obs_rel]
            try:
                obs_path.unlink()
            except PermissionError:
                try:
                    os.chmod(obs_path, stat.S_IRWXU)
                    obs_path.unlink()
                except OSError:
                    locked_files.append(obs_rel)
            except OSError:
                locked_files.append(obs_rel)
        for stale_name in PRUNE_ON_INSTALL:
            stale_path = dst / stale_name
            if stale_path.exists():
                _rmtree_safe(stale_path)
        for pycache_dir in list(dst.rglob("__pycache__")):
            if pycache_dir.is_dir():
                _rmtree_safe(pycache_dir)
        _prune_empty_dirs(dst)

    # Step 3: Write manifest receipt into dst
    final_manifest = _build_manifest(
        version=manifest_ver,
        source_dir=src,
        file_hashes=staged_hashes,
        partial_locked=locked_files or None,
    )
    _write_manifest_atomic(dst, final_manifest, pid)

    # Clean up staging directory
    _rmtree_safe(staging)

    if locked_files:
        print(f"files: {dst} PARTIAL_LOCKED (locked: {', '.join(locked_files)})")
    else:
        print(f"files: {dst} ({len(staged_hashes)} files replaced in-place)")
    return locked_files


# ---------------------------------------------------------------- verification

def _verify_target_tree(target_dst: Path, target_src: Path, label: str, issues: list[str]) -> int:
    """Verify manifest receipt + SHA-256 hashes (+ repo source parity when available).

    Returns count of verified files for this target.
    """
    verified_count = 0
    if not target_dst.is_dir():
        issues.append(f"missing installed directory ({label}): {target_dst}")
        return 0

    manifest_path = target_dst / MANIFEST_FILENAME
    manifest_files: dict[str, str] | None = None
    if not manifest_path.is_file():
        issues.append(f"missing install manifest ({label}): {manifest_path}")
    else:
        try:
            mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            issues.append(f"corrupt install manifest ({label}): {manifest_path} ({exc})")
            mdata = None
        if isinstance(mdata, dict):
            partial = mdata.get("partial_locked")
            if partial:
                issues.append(f"incomplete install ({label}): locked files during install: {', '.join(map(str, partial))}")
            files_map = mdata.get("files")
            if not isinstance(files_map, dict) or not files_map:
                issues.append(f"empty or invalid 'files' map in manifest ({label}): {manifest_path}")
            else:
                manifest_files = {str(k): str(v) for k, v in files_map.items()}
                for rel, expected_sha in sorted(manifest_files.items()):
                    fpath = target_dst / Path(*rel.split("/"))
                    if not fpath.is_file():
                        issues.append(f"manifest missing file ({label}): {rel}")
                        continue
                    actual_sha = _sha256_file(fpath)
                    if actual_sha != expected_sha:
                        issues.append(
                            f"SHA-256 mismatch vs manifest ({label}): {rel} "
                            f"(expected {expected_sha[:12]}..., got {actual_sha[:12]}...)"
                        )
                    else:
                        verified_count += 1
        elif mdata is not None:
            issues.append(f"invalid install manifest root type ({label}): {manifest_path}")

    # When run from the repo, ALSO compare directly against repo source files
    if target_src.is_dir():
        src_files = _collect_tree_files(target_src, ignore=IGNORE, exclude_manifest=True)
        for rel, src_file in sorted(src_files.items()):
            inst_file = target_dst / Path(*rel.split("/"))
            if not inst_file.is_file():
                issues.append(f"missing installed file vs repo ({label}): {rel}")
                continue
            src_sha = _sha256_file(src_file)
            inst_sha = _sha256_file(inst_file)
            if inst_sha != src_sha:
                issues.append(
                    f"SHA-256 mismatch vs repo ({label}): {rel} "
                    f"(repo {src_sha[:12]}..., installed {inst_sha[:12]}...)"
                )
        dst_files = _collect_tree_files(target_dst, ignore=IGNORE, exclude_manifest=True)
        extra_files = sorted(set(dst_files.keys()) - set(src_files.keys()))
        for extra_rel in extra_files:
            issues.append(f"unexpected stale file in install ({label}): {extra_rel}")

    return verified_count


def verify_install(home: Path) -> int:
    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID
    skills = discover_skill_dirs()
    issues: list[str] = []

    for req in (
        plugin_dst / "plugin.yaml",
        plugin_dst / "__init__.py",
        plugin_dst / "board_state.py",
        plugin_dst / "dashboard" / "plugin_api.py",
        desktop_dst / "plugin.js",
        desktop_dst / ".hermes-package.json",
    ):
        if not req.is_file():
            issues.append(f"missing file: {req}")

    for sdir in skills:
        sfile = home / "skills" / sdir.name / "SKILL.md"
        if not sfile.is_file():
            issues.append(f"missing skill: {sfile}")

    # SHA-256 manifest + repo parity verification across plugin, desktop, and all skills
    total_verified = 0
    total_verified += _verify_target_tree(plugin_dst, PLUGIN_SRC, "plugin", issues)
    total_verified += _verify_target_tree(desktop_dst, DESKTOP_SRC, "desktop", issues)
    for sdir in skills:
        total_verified += _verify_target_tree(home / "skills" / sdir.name, sdir, f"skill:{sdir.name}", issues)

    # Version lockstep: plugin.yaml <-> .hermes-package.json <-> skills/*/SKILL.md
    py_yaml_ver = ""
    if (plugin_dst / "plugin.yaml").is_file():
        pdata = yaml.safe_load((plugin_dst / "plugin.yaml").read_text(encoding="utf-8")) or {}
        py_yaml_ver = str(pdata.get("version") or "").strip()
    pkg_ver = ""
    if (desktop_dst / ".hermes-package.json").is_file():
        pkg_data = json.loads((desktop_dst / ".hermes-package.json").read_text(encoding="utf-8"))
        pkg_ver = str(pkg_data.get("version") or "").strip()
    if py_yaml_ver and pkg_ver and py_yaml_ver != pkg_ver:
        issues.append(f"version mismatch: plugin.yaml={py_yaml_ver} vs .hermes-package.json={pkg_ver}")
    for sdir in skills:
        sfile = home / "skills" / sdir.name / "SKILL.md"
        if sfile.is_file():
            sver = _extract_frontmatter_version(sfile)
            if not sver:
                issues.append(f"missing version in skill {sdir.name}/SKILL.md")
            elif py_yaml_ver and sver != py_yaml_ver:
                issues.append(f"version mismatch: plugin.yaml={py_yaml_ver} vs skills/{sdir.name}/SKILL.md={sver}")

    # Config verification: enabled + allow_gateway_injection: true
    cfg = home / "config.yaml"
    if not cfg.is_file():
        issues.append(f"missing config.yaml: {cfg}")
    else:
        cdata = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
        plugins_cfg = cdata.get("plugins") if isinstance(cdata, dict) else None
        enabled = (plugins_cfg.get("enabled") or []) if isinstance(plugins_cfg, dict) else []
        if ID not in enabled:
            issues.append(f"{ID} is not enabled in {cfg}")
        entries_cfg = (plugins_cfg.get("entries") or {}) if isinstance(plugins_cfg, dict) else {}
        our_entry = entries_cfg.get(ID) if isinstance(entries_cfg, dict) else None
        agi = our_entry.get("allow_gateway_injection") if isinstance(our_entry, dict) else None
        if agi is not True:
            issues.append(f"plugins.entries.{ID}.allow_gateway_injection is not true in {cfg}")

    # Namespace disjointness check via scripts/check_tool_namespaces.py --ours <installed plugin.yaml>
    check_script = Path(__file__).resolve().parent / "check_tool_namespaces.py"
    installed_manifest = plugin_dst / "plugin.yaml"
    if check_script.is_file() and installed_manifest.is_file():
        ns_cmd = [sys.executable, str(check_script), "--ours", str(installed_manifest)]
        for bname in BRIDGE_DIRS:
            bcand = home / "plugins" / bname / "plugin.yaml"
            if bcand.is_file():
                ns_cmd.extend(["--theirs", str(bcand)])
                break
        proc_ns = subprocess.run(
            ns_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc_ns.returncode == 1:
            issues.append(f"tool namespace collision: {(proc_ns.stderr or proc_ns.stdout).strip()}")
        elif proc_ns.returncode == 2:
            err_txt = (proc_ns.stderr or proc_ns.stdout).strip()
            if str(installed_manifest) in err_txt:
                issues.append(f"namespace check failed: {err_txt}")
            else:
                pdata_ns = yaml.safe_load(installed_manifest.read_text(encoding="utf-8")) or {}
                bad_tools = [
                    str(t) for t in (pdata_ns.get("provides_tools") or []) if not str(t).startswith("hive_")
                ]
                if bad_tools:
                    issues.append(f"unexpected non-hive_* tools in {installed_manifest}: {bad_tools}")
        elif proc_ns.returncode != 0:
            issues.append(
                f"namespace check failed (rc={proc_ns.returncode}): {(proc_ns.stderr or proc_ns.stdout).strip()}"
            )

    # Import probe (without writing __pycache__ bytecode into the installed tree)
    if (plugin_dst / "board_state.py").is_file():
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; sys.path.insert(0, sys.argv[1]); "
                    "import board_state; assert hasattr(board_state, 'API_VERSION')"
                ),
                str(plugin_dst),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )
        if proc.returncode != 0:
            issues.append(f"import probe failed: {(proc.stderr or proc.stdout).strip()}")

    if issues:
        print("verify: FAILED")
        for item in issues:
            print(f"  - {item}")
        return EXIT_ERROR
    print(
        f"verify: OK (home={home}, version={py_yaml_ver or 'unknown'}, "
        f"files={total_verified}, skills={[s.name for s in skills]})"
    )
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Install, verify, or uninstall Hermes Swarm.")
    ap.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove installed plugin, desktop half, skills, and disable in config.yaml",
    )
    ap.add_argument("--dry-run", action="store_true", help="Print actions without modifying files")
    ap.add_argument(
        "--verify",
        action="store_true",
        help="Verify installed SHA-256 parity, manifests, config enablement, versions, namespaces, and imports",
    )
    ap.add_argument("--hermes-home", default="", help="Override target $HERMES_HOME directory")
    args = ap.parse_args(argv)

    home = hermes_home(args.hermes_home)
    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID
    skill_dirs = discover_skill_dirs()

    if args.uninstall:
        targets = [plugin_dst, desktop_dst, *(home / "skills" / s.name for s in skill_dirs)]
        locked_uninstall: list[str] = []
        for d in targets:
            if d.exists() and not args.dry_run:
                locked = _rmtree_safe(d)
                if locked:
                    locked_uninstall.extend(locked)
                    print(f"files: partially removed {d} (locked: {', '.join(locked)})")
                else:
                    print(f"files: removed {d}")
            elif d.exists() and args.dry_run:
                print(f"files: would remove {d}")
            else:
                print(f"files: {d} not present")
        patch_config(home, enable=False, dry=args.dry_run)
        if locked_uninstall:
            print(
                "\nERROR: uninstall incomplete (exit 3) — locked file(s) could not be removed:",
                file=sys.stderr,
            )
            for item in locked_uninstall:
                print(f"  - {item}", file=sys.stderr)
            print("Close Hermes Desktop / gateway and re-run scripts/uninstall.py.", file=sys.stderr)
            return EXIT_PARTIAL_LOCKED
        print("\nOpen a new chat (tools/hooks) and reload the app (desktop half) for the removal to take effect.")
        return EXIT_OK

    if args.verify and not args.dry_run and plugin_dst.exists():
        return verify_install(home)

    canonical_ver = _detect_tree_version(PLUGIN_SRC)
    all_locked: list[str] = []
    for label, src, dst in [
        ("plugin", PLUGIN_SRC, plugin_dst),
        ("desktop", DESKTOP_SRC, desktop_dst),
        *((f"skill:{sdir.name}", sdir, home / "skills" / sdir.name) for sdir in skill_dirs),
    ]:
        locked = copy_tree(src, dst, args.dry_run, version=canonical_ver)
        for rel in locked:
            all_locked.append(f"{label}:{rel}")

    patch_config(home, enable=True, dry=args.dry_run)

    if all_locked and not args.dry_run:
        print(
            "\nERROR: partial install (exit 3 / PARTIAL_LOCKED) — locked file(s) could not be replaced:",
            file=sys.stderr,
        )
        for item in all_locked:
            print(f"  - {item}", file=sys.stderr)
        print(
            "Existing sibling files were left intact. Close Hermes Desktop / gateway and re-run scripts/install.py.",
            file=sys.stderr,
        )
        return EXIT_PARTIAL_LOCKED

    if args.verify:
        if args.dry_run:
            print("verify: skipped under --dry-run")
        else:
            rc = verify_install(home)
            if rc != EXIT_OK:
                return rc

    if args.dry_run:
        print("\nDry run — nothing was written. On a real run, next:")
    else:
        print("\nInstalled. Two things left:")
    print("  1. Open a NEW chat — plugin tools and hooks load at session start.")
    print("  2. Type /swarm <goal> — for example:")
    print("       /swarm add a settings page with tests")
    print("       /swarm turn my meeting notes into a one-page brief")
    print("     Then /swarm status shows progress, /swarm pause gives you your tools back,")
    print("     /swarm resume carries on, and /swarm stop ends it.")
    print("  You can close the chat while it works; the Swarm panel flags anything that needs you.")
    print("  Reload the Hermes Desktop app to mount the Swarm cockpit above the composer.")
    print("  Five-minute walkthrough: docs/QUICKSTART.md")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())

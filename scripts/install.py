#!/usr/bin/env python3
"""Install, verify, or remove the Hermes Swarm plugin halves.

    python scripts/install.py            # copy plugin, desktop, and all skills into $HERMES_HOME & enable
    python scripts/install.py --dry-run  # show the plan, touch nothing
    python scripts/install.py --verify   # verify installed files, config enablement, and imports
    python scripts/install.py --uninstall

The config edit is line-based on purpose: config.yaml carries comments and a
round-trip through a YAML dumper would destroy them. Every write is backed up
to config.yaml.bak-hermes-swarm and validated with yaml.safe_load afterwards —
if the result does not parse, the backup is restored and the script exits 1.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = ROOT / "packages" / "plugin"
DESKTOP_SRC = ROOT / "packages" / "desktop"
SKILLS_SRC = PLUGIN_SRC / "skills"
ID = "hermes-swarm"
IGNORE = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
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
)
PRUNE_ON_INSTALL = frozenset({".pytest_cache", "tests", ".plugin-under-test.mjs", ".sdk-stub.mjs", ".DS_Store"})


def hermes_home(override: str = "") -> Path:
    if override and override.strip():
        return Path(override.strip()).expanduser()
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            candidate = Path(local_app) / "hermes"
            if candidate.exists():
                return candidate
    return Path.home() / ".hermes"


def discover_skill_dirs() -> list[Path]:
    if not SKILLS_SRC.is_dir():
        return []
    return sorted([p for p in SKILLS_SRC.iterdir() if p.is_dir() and not p.name.startswith(".")], key=lambda p: p.name)


# ---------------------------------------------------------------- config edits

def _blocks(lines: list[str]) -> tuple[int, int] | None:
    """(start, end) of the top-level ``plugins:`` block, or None if absent."""
    start = next((i for i, l in enumerate(lines) if re.match(r"^plugins:\s*(?:#.*)?$", l.rstrip("\r\n"))), -1)
    if start < 0:
        return None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].rstrip() and not lines[i].startswith(" "):
            end = i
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
    has_enabled = False
    has_disabled = False
    new_lines: list[str] = []
    for idx, line in enumerate(lines):
        if start < idx < end:
            m_en = re.match(r"^  enabled:\s*\[\s*(.*?)\s*\]\s*(?:#.*)?$", line.rstrip("\r\n"))
            m_dis = re.match(r"^  disabled:\s*\[\s*(.*?)\s*\]\s*(?:#.*)?$", line.rstrip("\r\n"))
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
            if re.match(r"^  enabled:\s*(?:#.*)?$", line.rstrip("\r\n")):
                has_enabled = True
            elif re.match(r"^  disabled:\s*(?:#.*)?$", line.rstrip("\r\n")):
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
        if re.match(rf"^  {re.escape(key)}:\s*(?:#.*)?$", lines[i].rstrip("\r\n")):
            j = i + 1
            while j < end and lines[j].startswith("    - "):
                j += 1
            return i, j
    return None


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
    return "".join(lines)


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
    if cfg.exists():
        backup = cfg.with_suffix(".yaml.bak-hermes-swarm")
        backup.write_text(original, encoding="utf-8")
        cfg.write_text(updated, encoding="utf-8")
        print(f"config: {ID} {'enabled' if enable else 'disabled'} (backup {backup.name})")
    else:
        cfg.write_text(updated, encoding="utf-8")
        print(f"config: created {cfg} with {ID} enabled")


# ---------------------------------------------------------------- file copies

def copy_tree(src: Path, dst: Path, dry: bool) -> None:
    """Mirror ``src`` into ``dst`` without requiring the directory itself to die.

    The host keeps the installed plugin directory open while the app runs, so
    ``rmtree(dst)`` fails on Windows with "the process cannot access the file".
    That used to leave an empty plugin behind — an install that deletes and then
    cannot copy is worse than no install. So: remove what can be removed, say
    what could not be, and copy over the top.
    """
    if not src.is_dir():
        raise SystemExit(f"missing source tree {src}")
    if dry:
        print(f"files: would copy {src} -> {dst}")
        return
    dst.mkdir(parents=True, exist_ok=True)
    kept: list[str] = []
    for child in list(dst.iterdir()):
        try:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        except OSError:
            kept.append(child.name)
    for stale_name in PRUNE_ON_INSTALL:
        stale_path = dst / stale_name
        if stale_path.exists():
            try:
                if stale_path.is_dir():
                    shutil.rmtree(stale_path, ignore_errors=True)
                else:
                    stale_path.unlink(missing_ok=True)
            except OSError:
                pass
    shutil.copytree(src, dst, ignore=IGNORE, dirs_exist_ok=True)
    print(f"files: {dst}" + (f" (left in place: {', '.join(kept)})" if kept else ""))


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

    cfg = home / "config.yaml"
    if not cfg.is_file():
        issues.append(f"missing config.yaml: {cfg}")
    else:
        cdata = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
        enabled = ((cdata.get("plugins") or {}).get("enabled") or []) if isinstance(cdata, dict) else []
        if ID not in enabled:
            issues.append(f"{ID} is not enabled in {cfg}")

    if (plugin_dst / "board_state.py").is_file():
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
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
        return 1
    print(f"verify: OK (home={home}, version={py_yaml_ver or 'unknown'}, skills={[s.name for s in skills]})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Install, verify, or uninstall Hermes Swarm.")
    ap.add_argument("--uninstall", action="store_true", help="Remove installed plugin, desktop half, skills, and disable in config.yaml")
    ap.add_argument("--dry-run", action="store_true", help="Print actions without modifying files")
    ap.add_argument("--verify", action="store_true", help="Verify installed files, config enablement, version parity, and imports")
    ap.add_argument("--hermes-home", default="", help="Override target $HERMES_HOME directory")
    args = ap.parse_args(argv)

    home = hermes_home(args.hermes_home)
    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID
    skill_dirs = discover_skill_dirs()

    if args.uninstall:
        targets = [plugin_dst, desktop_dst, *(home / "skills" / s.name for s in skill_dirs)]
        for d in targets:
            if d.exists() and not args.dry_run:
                shutil.rmtree(d)
                print(f"files: removed {d}")
            elif d.exists() and args.dry_run:
                print(f"files: would remove {d}")
            else:
                print(f"files: {d} not present")
        patch_config(home, enable=False, dry=args.dry_run)
        print("\nOpen a new chat (tools/hooks) and reload the app (desktop half) for the removal to take effect.")
        return 0

    if args.verify and not args.dry_run and plugin_dst.exists():
        return verify_install(home)

    copy_tree(PLUGIN_SRC, plugin_dst, args.dry_run)
    copy_tree(DESKTOP_SRC, desktop_dst, args.dry_run)
    for sdir in skill_dirs:
        copy_tree(sdir, home / "skills" / sdir.name, args.dry_run)
    patch_config(home, enable=True, dry=args.dry_run)

    if args.verify:
        if args.dry_run:
            print("verify: skipped under --dry-run")
        else:
            rc = verify_install(home)
            if rc != 0:
                return rc

    print("\nNext: open a NEW chat — plugin tools and hooks load at session start.")
    print("      Reload the Hermes Desktop app to mount the in-session Swarm cockpit above the composer.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Install or remove the Hermes Swarm plugin halves.

    python scripts/install.py            # copy both halves into ~/.hermes, enable in config.yaml
    python scripts/install.py --dry-run  # show the plan, touch nothing
    python scripts/install.py --uninstall

The config edit is line-based on purpose: config.yaml carries comments and a
round-trip through a YAML dumper would destroy them. Every write is backed up
to config.yaml.bak-hermes-swarm and validated with yaml.safe_load afterwards —
if the result does not parse, the backup is restored and the script exits 1.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = ROOT / "packages" / "plugin"
BOARD_SRC = ROOT / "packages" / "board"
DESKTOP_SRC = ROOT / "packages" / "desktop"
ID = "hermes-swarm"
IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.db", "*.db-wal", "*.db-shm", "node_modules", ".venv-test"
)


def hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


# ---------------------------------------------------------------- config edits

def _blocks(lines: list[str]) -> tuple[int, int]:
    """(start, end) of the top-level ``plugins:`` block."""
    start = next((i for i, l in enumerate(lines) if l.rstrip() == "plugins:"), -1)
    if start < 0:
        raise SystemExit("config.yaml has no top-level 'plugins:' block")
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].rstrip() and not lines[i].startswith(" "):
            end = i
            break
    return start, end


def _list_bounds(lines: list[str], key: str) -> tuple[int, int] | None:
    start, end = _blocks(lines)
    for i in range(start, end):
        if lines[i].rstrip() == f"  {key}:":
            j = i + 1
            while j < end and lines[j].startswith("    - "):
                j += 1
            return i, j
    return None


def _entries_bounds(lines: list[str]) -> tuple[int, int] | None:
    start, end = _blocks(lines)
    for i in range(start, end):
        if lines[i].rstrip() == "  entries:":
            j = i + 1
            while j < end and (not lines[j].strip() or lines[j].startswith("    ")):
                j += 1
            return i, j
    return None


def enable_plugin(text: str) -> str:
    lines = text.splitlines(keepends=True)
    en = _list_bounds(lines, "enabled")
    dis = _list_bounds(lines, "disabled")
    if en is None or dis is None:
        raise SystemExit("plugins.enabled and plugins.disabled must both exist")
    en_i, en_j = en
    entry = f"    - {ID}\n"
    if entry not in lines[en_i + 1:en_j]:
        lines.insert(en_j, entry)
    # remove from disabled, if present
    dis = _list_bounds(lines, "disabled")
    if dis is not None:
        dis_i, dis_j = dis
        lines = [l for k, l in enumerate(lines) if not (dis_i < k < dis_j and l.strip() == f"- {ID}")]
    # entries.<id>.board_server: true — the desktop half has no board without it.
    # This must run whether or not the plugin was already enabled.
    ent = _entries_bounds(lines)
    if ent is not None:
        e_i, e_j = ent
        if not any(l.startswith(f"    {ID}:") for l in lines[e_i + 1:e_j]):
            lines.insert(e_j, f"    {ID}:\n      board_server: true\n")
        else:
            for k in range(e_i + 1, e_j):
                if lines[k].startswith(f"    {ID}:"):
                    m = k + 1
                    while m < e_j and lines[m].startswith("      ") and not lines[m].strip().startswith("board_server:"):
                        m += 1
                    if m < e_j and lines[m].strip().startswith("board_server:"):
                        if lines[m].strip() != "board_server: true":
                            lines[m] = "      board_server: true\n"
                    else:
                        lines.insert(m, "      board_server: true\n")
                    break
    return "".join(lines)


def disable_plugin(text: str) -> str:
    lines = text.splitlines(keepends=True)
    b = _list_bounds(lines, "enabled")
    if b is None:
        return text
    i, j = b
    lines = [l for k, l in enumerate(lines) if not (i < k < j and l.strip() == f"- {ID}")]
    b = _list_bounds(lines, "disabled")
    if b is not None and b[0] < b[1]:
        entry = f"    - {ID}\n"
        if entry not in lines[b[0] + 1:b[1]]:
            lines.insert(b[1], entry)
    return "".join(lines)


def patch_config(home: Path, enable: bool, dry: bool) -> None:
    cfg = home / "config.yaml"
    if not cfg.exists():
        raise SystemExit(f"no config at {cfg}")
    original = cfg.read_text(encoding="utf-8")
    updated = enable_plugin(original) if enable else disable_plugin(original)
    if updated == original:
        print("config: already in the requested state")
        return
    try:
        yaml.safe_load(updated)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"refusing to write: edited YAML does not parse ({exc})")
    if dry:
        print(f"config: would {'enable' if enable else 'disable'} {ID}")
        return
    backup = cfg.with_suffix(".yaml.bak-hermes-swarm")
    backup.write_text(original, encoding="utf-8")
    cfg.write_text(updated, encoding="utf-8")
    print(f"config: {ID} {'enabled' if enable else 'disabled'} (backup {backup.name})")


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
    shutil.copytree(src, dst, ignore=IGNORE, dirs_exist_ok=True)
    print(f"files: {dst}" + (f" (left in place: {', '.join(kept)})" if kept else ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    home = hermes_home()
    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID

    if args.uninstall:
        for d in (plugin_dst, desktop_dst):
            if d.exists() and not args.dry_run:
                shutil.rmtree(d)
                print(f"files: removed {d}")
            elif not d.exists():
                print(f"files: {d} not present")
        patch_config(home, enable=False, dry=args.dry_run)
        print("\nOpen a new chat (tools/hooks) and reload the app (desktop half) for the removal to take effect.")
        return 0

    copy_tree(PLUGIN_SRC, plugin_dst, args.dry_run)
    # the canvas lives beside the plugin in the repo and inside it once installed:
    # board_server.board_html_candidates() looks for <plugin>/board/index.html first
    copy_tree(BOARD_SRC, plugin_dst / "board", args.dry_run)
    copy_tree(DESKTOP_SRC, desktop_dst, args.dry_run)
    patch_config(home, enable=True, dry=args.dry_run)
    print("\nNext: open a NEW chat — plugin tools and hooks load at session start.")
    print("      Reload the desktop app for the /swarm page, the right pane and the status chip.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

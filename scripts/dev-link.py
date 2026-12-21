#!/usr/bin/env python3
"""Contributor dev-link helper for hermes-swarm (symlink / Windows junction).

End users should use native Hermes CLI commands instead:
    hermes plugins install MAHDI-AQ/hermes-swarm --enable
    hermes plugins update hermes-swarm
    hermes plugins remove hermes-swarm

Contributors run:
    python scripts/dev-link.py --link [--hermes-home DIR]
    python scripts/dev-link.py --verify [--hermes-home DIR]
    python scripts/dev-link.py --unlink [--hermes-home DIR]
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "hermes-swarm"
REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_SKILLS = ("swarm", "swarm-cooperation")


def _load_path_utils():
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    try:
        import path_utils as _pu  # type: ignore[import-not-found]
        return _pu
    except Exception:
        return None


def _default_home() -> Path:
    pu = _load_path_utils()
    if pu is not None and callable(getattr(pu, "resolve_hermes_home", None)):
        return pu.resolve_hermes_home()
    env = (os.environ.get("HERMES_HOME") or "").strip()
    if env:
        return Path(env)
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "hermes"
    return Path.home() / ".hermes"


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    if os.name == "nt":
        is_junc = getattr(os.path, "isjunction", None)
        if callable(is_junc) and is_junc(path):
            return True
    return False


def _remove_path_safely(path: Path) -> None:
    """Remove a symlink/junction without deleting target contents, or a legacy directory copy."""
    if not path.exists() and not _is_link_or_junction(path):
        return
    if _is_link_or_junction(path):
        try:
            path.unlink()
        except OSError:
            os.rmdir(path)
    elif path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def _create_link(link_path: Path, target: Path) -> None:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    pu = _load_path_utils()
    if pu is not None and callable(getattr(pu, "mklink_junction", None)):
        if not pu.mklink_junction(link_path, target):
            raise OSError(f"mklink_junction failed for {link_path} -> {target}")
        return
    if os.name == "nt":
        kw: dict[str, object] = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace", "check": False}
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if cf:
            kw["creationflags"] = cf
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target)],
            **kw,  # type: ignore[arg-type]
        )
        if res.returncode != 0:
            raise OSError(f"mklink /J failed: {(res.stderr or res.stdout).strip()}")
    else:
        os.symlink(target, link_path, target_is_directory=True)


def _read_yaml_version(path: Path) -> str:
    m = re.search(r'^version:\s*["\']?([^"\'\r\n#]+)["\']?', path.read_text(encoding="utf-8"), re.M)
    return m.group(1).strip() if m else ""


def _link(home: Path, *, skip_enable: bool = False) -> int:
    plugin_link = home / "plugins" / PLUGIN_NAME
    if plugin_link.exists() or _is_link_or_junction(plugin_link):
        _remove_path_safely(plugin_link)
    # Remove stale legacy manual desktop copy & copied skills (never touch plugin-data/).
    legacy_desktop = home / "desktop-plugins" / PLUGIN_NAME
    if legacy_desktop.exists() or _is_link_or_junction(legacy_desktop):
        _remove_path_safely(legacy_desktop)
    for skill in LEGACY_SKILLS:
        sp = home / "skills" / skill
        if sp.is_dir() and not _is_link_or_junction(sp) and (sp / "SKILL.md").is_file():
            # Only clean if it looks like our legacy bundled skill (has swarm frontmatter name).
            txt = (sp / "SKILL.md").read_text(encoding="utf-8", errors="ignore")
            if re.search(rf"^name:\s*{re.escape(skill)}\s*$", txt, re.M):
                shutil.rmtree(sp)

    _create_link(plugin_link, REPO_ROOT)
    print(f"dev-link: linked {plugin_link} -> {REPO_ROOT}")
    hermes = shutil.which("hermes")
    if hermes and not skip_enable and (home / "config.yaml").is_file():
        env = {**os.environ, "HERMES_HOME": str(home)}
        nt_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if (os.name == "nt" and getattr(subprocess, "CREATE_NO_WINDOW", 0)) else {}
        try:
            res = subprocess.run([hermes, "plugins", "enable", PLUGIN_NAME], env=env, timeout=30, check=False, **nt_kw)
            if res.returncode != 0:
                print(f"dev-link: warn: `hermes plugins enable {PLUGIN_NAME}` exited {res.returncode}", file=sys.stderr)
        except subprocess.TimeoutExpired:
            print(f"dev-link: warn: `hermes plugins enable {PLUGIN_NAME}` timed out after 30s", file=sys.stderr)
    return 0


def _unlink(home: Path) -> int:
    plugin_link = home / "plugins" / PLUGIN_NAME
    if _is_link_or_junction(plugin_link):
        _remove_path_safely(plugin_link)
        print(f"dev-link: unlinked {plugin_link}")
    elif plugin_link.exists():
        print(f"dev-link: refused to remove non-link directory {plugin_link}", file=sys.stderr)
        return 1
    else:
        print(f"dev-link: {plugin_link} not present")
    return 0


def _verify(home: Path) -> int:
    plugin_link = home / "plugins" / PLUGIN_NAME
    problems: list[str] = []
    if not _is_link_or_junction(plugin_link):
        problems.append(f"{plugin_link} is not a symlink/junction")
    elif plugin_link.resolve() != REPO_ROOT.resolve():
        problems.append(f"{plugin_link} resolves to {plugin_link.resolve()}, expected {REPO_ROOT.resolve()}")
    for rel in ("plugin.yaml", "desktop/plugin.js", "dashboard/plugin_api.py"):
        if not (plugin_link / rel).is_file():
            problems.append(f"missing {rel} under {plugin_link}")
    if (plugin_link / "plugin.yaml").is_file() and (plugin_link / "desktop/plugin.js").is_file():
        ver = _read_yaml_version(plugin_link / "plugin.yaml")
        bundle = (plugin_link / "desktop/plugin.js").read_text(encoding="utf-8", errors="ignore")
        if not re.search(rf"PLUGIN_VERSION_FALLBACK\s*=\s*['\"]{re.escape(ver)}['\"]", bundle):
            problems.append(f"desktop/plugin.js version does not match plugin.yaml ({ver})")
    plugins_dir = home / "plugins"
    if plugins_dir.is_dir():
        for sib in plugins_dir.iterdir():
            if sib.name.startswith(f"{PLUGIN_NAME}.old-") or sib.name.startswith(f".{PLUGIN_NAME}.staging-"):
                problems.append(f"stale duplicate sibling manifest dir: {sib.name}")
    if problems:
        print("dev-link --verify: FAILED", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print(f"dev-link --verify: OK ({plugin_link} -> {REPO_ROOT})")
    return 0


def main(argv: list[str] | None = None) -> int:
    pu = _load_path_utils()
    if pu is not None and callable(getattr(pu, "reconfigure_stdio_utf8", None)):
        pu.reconfigure_stdio_utf8()
    else:
        for stream in (sys.stdout, sys.stderr):
            rec = getattr(stream, "reconfigure", None)
            if callable(rec):
                rec(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--link", action="store_true", help="Create symlink/junction and clean legacy copies")
    action.add_argument("--unlink", action="store_true", help="Remove symlink/junction (preserves repo & plugin-data)")
    action.add_argument("--verify", action="store_true", help="Verify link target, required files, and version parity")
    parser.add_argument("--hermes-home", type=Path, default=None, help="Target HERMES_HOME (default: env or platform default)")
    parser.add_argument("--no-enable", action="store_true", help="Skip running `hermes plugins enable` after linking")
    args = parser.parse_args(argv)
    home = (args.hermes_home or _default_home()).resolve()
    if args.link:
        return _link(home, skip_enable=args.no_enable)
    if args.unlink:
        return _unlink(home)
    return _verify(home)


if __name__ == "__main__":
    raise SystemExit(main())

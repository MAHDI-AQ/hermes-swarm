#!/usr/bin/env python3
"""Remove the Hermes Swarm plugin halves safely.

    python scripts/uninstall.py             # preflight, remove, then disable in config.yaml
    python scripts/uninstall.py --dry-run   # print the plan, touch nothing
    python scripts/uninstall.py --force     # continue even while a pid is live / a file is held

Exit codes
    0  OK                 everything removed and the plugin disabled in config.yaml
    1  ERROR              unexpected failure; the message names what is still present
    2  DEPENDENCY_MISSING PyYAML cannot be imported; nothing was changed
    3  IN_USE             a held file blocked the removal; nothing was removed (retryable).
                         With ``--force`` the trees are removed but the still-held file stays in
                         the quarantine, so the run still exits 3 until a re-run can delete it.
    4  LIVE_PROCESS       a live gateway/desktop pid owns this HERMES_HOME; nothing was changed

Why the order matters (OPS-07)
------------------------------
The old flow removed files and then disabled the plugin whatever the outcome, so a
single held file left a half-removed tree that was already disabled in config.yaml.

This script instead:

1. refuses up front while a live pid serves this home, or while a file in a target
   tree is held (exit 4 / exit 3, zero mutations);
2. reaps a crashed install's ``hermes-swarm.old-<pid>`` / ``.hermes-swarm.staging-<pid>``
   siblings (INS-08) so no stale duplicate manifest survives the removal;
3. detaches every target directory atomically with a same-volume rename into
   ``$HERMES_HOME/.hermes-swarm-quarantine/<stamp>/`` — either all targets leave
   their live path or none do;
4. deletes the quarantine, and only then
5. disables ``hermes-swarm`` in ``config.yaml``.

A journal at ``$HERMES_HOME/.hermes-swarm-uninstall.json`` records the phase, so a
crash between detach and disable converges on the next run, and quarantine residue
left by a late-released handle is deleted by a second run. Re-running is always safe:
the script is idempotent and a plain re-run finishes an interrupted removal.

Stale duplicate trees (INS-08)
------------------------------
A crashed install can leave ``plugins/hermes-swarm.old-<pid>`` next to the target —
a second ``hermes-swarm`` manifest plugin discovery may resolve as the winner. After
the live-pid / held-file preflights (so a refusal still changes nothing) the removal
reaps those siblings through ``scripts/install.py``'s sweep: dead-pid trees are
quarantined and deleted with a typed ``[STALE_SWAP_TREE_REAPED]`` warning, a live
pid's tree is reported and left untouched, and the sweep never rewrites the targets
being removed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import _prereq  # noqa: E402

ID = "hermes-swarm"
JOURNAL_NAME = ".hermes-swarm-uninstall.json"
QUARANTINE_NAME = ".hermes-swarm-quarantine"
DEFAULT_SKILLS = ("swarm", "swarm-cooperation")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_DEPENDENCY = _prereq.EXIT_DEPENDENCY
EXIT_IN_USE = 3
EXIT_LIVE = 4

# Lazily imported so a host without PyYAML gets a typed error instead of a traceback.
# Tests inject a stub here (``uninstall.install = install_module``).
install = None


# --------------------------------------------------------------------- loading


def _load_install():
    global install
    if install is not None:
        return install
    import importlib

    install = importlib.import_module("install")
    return install


def _resolve_home(override: str = "") -> Path:
    """Resolve ``$HERMES_HOME`` exactly like ``path_utils.hermes_home()``.

    Mirrored locally (not imported) so preflight works before PyYAML is available.
    """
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


def _skill_names(home: Path | None = None) -> list[str]:
    """Bundled skill directory names: this checkout's, plus stale ones this plugin installed.

    A previous release may have shipped a skill directory this checkout no longer has,
    so any ``$HERMES_HOME/skills/swarm*`` directory whose SKILL.md declares a ``swarm*``
    name and uses the ``hive_*`` tools is treated as ours and removed too.
    """
    names: set[str] = set()
    src = HERE.parent / "packages" / "plugin" / "skills"
    try:
        if src.is_dir():
            names |= {
                p.name for p in src.iterdir() if p.is_dir() and not p.name.startswith(".")
            }
    except OSError:
        pass
    base = home / "skills" if home is not None else None
    if base is not None and base.is_dir():
        try:
            for child in base.iterdir():
                if not child.is_dir() or not child.name.startswith("swarm"):
                    continue
                md = child / "SKILL.md"
                if not md.is_file():
                    continue
                head = md.read_text(encoding="utf-8", errors="replace")[:4000]
                if re.search(r"^name:\s*swarm[\w-]*", head, re.MULTILINE) and "hive_" in head:
                    names.add(child.name)
        except OSError:
            pass
    return sorted(names) or list(DEFAULT_SKILLS)


def plan_targets(home: Path) -> list[Path]:
    return [
        home / "plugins" / ID,
        home / "desktop-plugins" / ID,
        *(home / "skills" / name for name in _skill_names(home)),
    ]


def _norm(value: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(os.path.expanduser(str(value))))
    except Exception:
        return str(value)


# ------------------------------------------------------------- live-process check


def _pid_alive(pid: int) -> bool | None:
    """True/False when knowable, None when the probe itself is inconclusive."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)
            k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                # 5 = access denied: the process exists but belongs to another user.
                return True if ctypes.get_last_error() == 5 else False
            try:
                code = wintypes.DWORD(0)
                if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return None
                return int(code.value) == STILL_ACTIVE
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return None
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


def _windows_image_name(pid: int) -> str:
    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        )
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            return os.path.basename(buf.value)
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return ""


def _read_pid_entry(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")[:4096].strip()
    except OSError:
        return {}
    data: dict = {}
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = dict(parsed)
        except Exception:
            data = {}
    if not data:
        head = (raw.split() or [""])[0]
        if head.isdigit():
            data = {"pid": int(head)}
    if not data:
        return {}
    data.setdefault("kind", path.stem)
    data["_pidfile"] = str(path)
    return data


def live_processes(home: Path) -> list[dict]:
    """Live pid files (``gateway.pid`` and friends) that own *home*.

    Hermes writes ``gateway.pid`` as JSON: ``{pid, kind, argv, hermes_home}``.
    A bare integer pid file is also understood. A pid is only reported when it is
    actually running, its image still looks like Hermes/Python (no pid reuse), and
    the recorded ``hermes_home`` (when present) is this home.
    """
    out: list[dict] = []
    try:
        pidfiles = sorted(set(home.glob("*.pid")) | set(home.glob("*/*.pid")))
    except OSError:
        pidfiles = []
    for path in pidfiles[:20]:
        entry = _read_pid_entry(path)
        try:
            pid = int(entry.get("pid") or 0)
        except Exception:
            continue
        if pid <= 0:
            continue
        owner = str(entry.get("hermes_home") or "").strip()
        if owner and _norm(owner) != _norm(str(home)):
            continue
        kind = str(entry.get("kind") or "").lower()
        argv = entry.get("argv")
        argv_text = " ".join(str(a) for a in argv) if isinstance(argv, list) else str(argv or "")
        looks_ours = (
            kind.startswith("hermes")
            or "gateway" in kind
            or "desktop" in kind
            or "hermes" in argv_text.lower()
        )
        if not looks_ours:
            continue
        alive = _pid_alive(pid)
        if alive is False:
            continue
        if os.name == "nt":
            image = _windows_image_name(pid).lower()
            if image and not any(tok in image for tok in ("python", "hermes")):
                continue  # pid was reused by an unrelated process
        out.append(
            {
                "pid": pid,
                "kind": str(entry.get("kind") or path.stem),
                "pidfile": str(path),
                "alive": alive is not False,
            }
        )
    return out


# --------------------------------------------------------------- held-file probe


def _probe_rename(path: Path) -> bool:
    """True when *path* can be renamed and restored (i.e. nothing holds it)."""
    probe = path.with_name(f".{path.name}.probe-{uuid.uuid4().hex[:8]}")
    moved = False
    try:
        os.rename(path, probe)
        moved = True
        os.rename(probe, path)
        return True
    except OSError:
        return False
    finally:
        if moved:
            try:
                if probe.exists() and not path.exists():
                    os.rename(probe, path)
            except OSError:
                pass


def _blocking_files(target: Path) -> list[str]:
    """Paths inside *target* that block an atomic detach (empty when it is free)."""
    if _probe_rename(target):
        return []
    hits: list[str] = []
    try:
        entries = sorted(target.rglob("*"))
    except OSError:
        return [str(target)]
    for path in entries:
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        if not _probe_rename(path):
            hits.append(str(path))
    return hits or [str(target)]


# ------------------------------------------------------------------- journal I/O


def _journal_path(home: Path) -> Path:
    return home / JOURNAL_NAME


def _read_journal(home: Path) -> dict:
    try:
        data = json.loads(_journal_path(home).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_journal(home: Path, **data) -> None:
    payload = {"schema": 1, "plugin": ID, "updated_at": _utc(), **data}
    path = _journal_path(home)
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _clear_journal(home: Path) -> None:
    try:
        _journal_path(home).unlink()
    except OSError:
        pass


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ------------------------------------------------------------------- FS helpers


def _rmtree(module, path: Path) -> list[str]:
    """Remove *path* via the installer's lock-tolerant helper when available."""
    fn = getattr(module, "_rmtree_safe", None)
    if callable(fn):
        try:
            return list(fn(path))
        except Exception:
            pass
    locked: list[str] = []

    def _retry(func, target) -> None:  # noqa: ANN001
        try:
            os.chmod(target, 0o700)
        except OSError:
            pass
        try:
            func(target)
        except OSError:
            locked.append(str(target))

    def _onerror(func, target, exc_info):  # noqa: ANN001
        _retry(func, target)

    if path.is_symlink() or path.is_file():
        try:
            path.unlink()
        except OSError:
            locked.append(str(path))
        return locked
    if not path.exists():
        return []
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_retry)
    else:
        shutil.rmtree(path, onerror=_onerror)
    return locked


def _prune_empty_dirs(home: Path) -> None:
    for rel in ("plugins", "desktop-plugins"):
        try:
            (home / rel).rmdir()
        except OSError:
            pass


# -------------------------------------------------------------------- reporting


def _print_live_block(live: list[dict]) -> None:
    print(f"ERROR: uninstall refused (exit {EXIT_LIVE} / LIVE_PROCESS).", file=sys.stderr)
    for item in live:
        print(f"  - live {item['kind']} pid={item['pid']} (from {item['pidfile']})", file=sys.stderr)
    print(
        "  - Quit Hermes Desktop and stop the gateway for this HERMES_HOME, then re-run.\n"
        "  - Nothing was removed and config.yaml was not changed.\n"
        "  - Use --force only if you accept removing files under a running process.",
        file=sys.stderr,
    )


def _print_in_use_block(blockers: dict[str, list[str]]) -> None:
    print(f"ERROR: uninstall blocked by locked files (exit {EXIT_IN_USE} / IN_USE).", file=sys.stderr)
    for target, hits in blockers.items():
        shown = ", ".join(hits[:5]) + (", ..." if len(hits) > 5 else "")
        print(f"  - {target}: locked: {shown}", file=sys.stderr)
    print(
        "  - Close the process holding those files (Hermes Desktop, the gateway, an editor,\n"
        "    or an antivirus scan) and re-run scripts/uninstall.py.\n"
        "  - Nothing was removed and config.yaml was not changed; the same command finishes the job.",
        file=sys.stderr,
    )


def _reap_stale_swap_trees(inst, home: Path) -> list:
    """INS-08: reap crashed-install swap siblings before anything is removed.

    Dead-pid trees are quarantined and deleted by ``scripts/install.py``'s sweep (it
    prints the typed ``[STALE_SWAP_TREE_REAPED]`` / ``[STALE_SWAP_TREE_LIVE]`` lines).
    A tree a running process owns is never touched; the surviving leftovers are
    returned so the run can say so instead of reporting a silent green removal.
    """
    try:
        inst.reap_swap_leftovers(home)
        return [leftover for leftover in inst.find_swap_leftovers(home) if leftover.live]
    except Exception as exc:  # noqa: BLE001 - a sweep must never break the removal
        print(
            f"warn: [STALE_SWAP_TREE_FAILED] could not sweep stale swap trees "
            f"({type(exc).__name__}: {exc})",
            file=sys.stderr,
        )
        return []


def _dry_run(home: Path, targets: list[Path]) -> int:
    print(f"uninstall plan for {home}")
    live = live_processes(home)
    for item in live:
        print(f"preflight: live {item['kind']} pid={item['pid']} — a real run would refuse (exit {EXIT_LIVE})")
    try:
        # A dry run must stay readable without PyYAML; the sweep only prints here.
        _load_install().reap_swap_leftovers(home, dry=True)
    except Exception:  # noqa: BLE001 - nothing in the plan may depend on install.py loading
        pass
    for target in targets:
        if target.exists():
            print(f"files: would remove {target}")
        else:
            print(f"files: {target} not present")
    print("config: would disable hermes-swarm in config.yaml")
    print("db: plugin-data is never touched")
    print("\nDry run — nothing was changed.")
    return EXIT_OK


# ------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Remove the Hermes Swarm plugin halves safely.")
    parser.add_argument("--hermes-home", default="", help="Override target $HERMES_HOME directory")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without modifying files")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Remove files even while a pid is live or a file is held (may leave a partial tree)",
    )
    args = parser.parse_args(argv)

    home = _resolve_home(args.hermes_home)
    targets = plan_targets(home)

    if args.dry_run:
        return _dry_run(home, targets)

    missing = _prereq.missing_requirements()
    if missing:
        print(_prereq.format_missing(missing), file=sys.stderr)
        return EXIT_DEPENDENCY
    try:
        inst = _load_install()
    except (ImportError, ModuleNotFoundError) as exc:  # never a traceback for a dependency
        if getattr(exc, "name", "") == "yaml":
            print(_prereq.format_missing([{
                "module": "yaml",
                "name": "PyYAML",
                "install": "python -m pip install pyyaml",
                "reason": f"{type(exc).__name__}: {exc}",
            }]), file=sys.stderr)
            return EXIT_DEPENDENCY
        print(f"ERROR: scripts/install.py failed to import ({type(exc).__name__}: {exc})", file=sys.stderr)
        print(f"  - Nothing was changed (exit {EXIT_ERROR} / ERROR).", file=sys.stderr)
        return EXIT_ERROR
    except Exception as exc:
        print(f"ERROR: scripts/install.py failed to load ({type(exc).__name__}: {exc})", file=sys.stderr)
        print(f"  - Nothing was changed (exit {EXIT_ERROR} / ERROR).", file=sys.stderr)
        return EXIT_ERROR

    journal = _read_journal(home)
    if journal:
        print(f"resume: previous run reached phase={journal.get('phase')} at {journal.get('updated_at')}")

    live = live_processes(home)
    if live and not args.force:
        _print_live_block(live)
        return EXIT_LIVE

    blockers: dict[str, list[str]] = {}
    if not args.force:
        for target in targets:
            if not target.exists():
                continue
            hits = _blocking_files(target)
            if hits:
                blockers[str(target)] = hits
        if blockers:
            _print_in_use_block(blockers)
            return EXIT_IN_USE

    # INS-08: a crashed install's swapped-out duplicate would otherwise survive this
    # removal and keep winning plugin discovery. Runs only after the preflights above,
    # so a refusal still changes nothing.
    stale_owned = _reap_stale_swap_trees(inst, home)

    started_at = _utc()
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    trash = home / QUARANTINE_NAME / stamp
    partial: list[str] = []
    residue: list[str] = []

    for target in targets:
        if not target.exists():
            print(f"files: {target} not present")

    if args.force:
        # Explicit opt-in: remove in place, accept a partial tree, but still keep config
        # enabled while any target path survives.
        for target in targets:
            if not target.exists():
                continue
            locked = _rmtree(inst, target)
            if locked:
                partial.extend(locked)
                print(f"files: partially removed {target} (locked: {', '.join(locked[:5])})")
            else:
                print(f"files: removed {target}")
    else:
        moved: list[tuple[Path, Path]] = []
        existing = [t for t in targets if t.exists()]
        if not existing:
            print("files: nothing installed to remove")
        try:
            if existing:
                trash.mkdir(parents=True, exist_ok=True)
            for target in targets:
                if not target.exists():
                    continue
                dest = trash / f"{target.parent.name}__{target.name}"
                os.rename(target, dest)
                moved.append((target, dest))
                print(f"files: detached {target}")
        except OSError as exc:
            for src, dest in reversed(moved):
                try:
                    os.rename(dest, src)
                except OSError:
                    pass
            try:
                trash.rmdir()
            except OSError:
                pass
            print(
                f"ERROR: uninstall blocked mid-flight ({type(exc).__name__}: {exc}); "
                f"all detaches were rolled back (exit {EXIT_IN_USE} / IN_USE).",
                file=sys.stderr,
            )
            print("  - Close the process holding the install and re-run.", file=sys.stderr)
            return EXIT_IN_USE
        if moved:
            _write_journal(
                home,
                phase="detached",
                started_at=started_at,
                trash=str(trash),
                targets=[str(src) for src, _ in moved],
            )
        residue = _rmtree(inst, trash) if trash.exists() else []
        if residue:
            print(f"cleanup: residue kept in {trash} (locked: {', '.join(residue[:5])})")

    if partial:
        _write_journal(home, phase="partial", started_at=started_at, locked=partial)
        print(f"ERROR: uninstall incomplete (exit {EXIT_IN_USE} / IN_USE).", file=sys.stderr)
        for item in partial[:20]:
            print(f"  - locked: {item}", file=sys.stderr)
        print(
            "  - config: hermes-swarm stays ENABLED because installed files are still present.\n"
            "  - Close Hermes Desktop / the gateway and re-run scripts/uninstall.py.",
            file=sys.stderr,
        )
        return EXIT_IN_USE

    if residue:
        _write_journal(home, phase="residue", started_at=started_at, trash=str(trash), locked=residue)

    # Every live path is clear: only now is it safe to disable the plugin.
    try:
        inst.patch_config(home, enable=False, dry=False)
    except SystemExit as exc:
        _write_journal(home, phase="config_pending", started_at=started_at, trash=str(trash) if trash.exists() else "")
        print(f"config: NOT disabled ({exc})", file=sys.stderr)
        print(
            f"  - Files are removed and config.yaml is unchanged; fix config.yaml and re-run "
            f"(exit {EXIT_ERROR} / ERROR).",
            file=sys.stderr,
        )
        return EXIT_ERROR
    except Exception as exc:
        _write_journal(home, phase="config_pending", started_at=started_at)
        print(f"config: NOT disabled ({type(exc).__name__}: {exc})", file=sys.stderr)
        print("  - Files are removed; fix config.yaml and re-run.", file=sys.stderr)
        return EXIT_ERROR

    _prune_empty_dirs(home)
    quarantine = home / QUARANTINE_NAME
    leftover = _rmtree(inst, quarantine) if quarantine.is_dir() else []
    if leftover or residue:
        # The live paths are clear and the plugin is disabled; only the quarantine remains.
        _write_journal(
            home,
            phase="residue",
            started_at=started_at,
            trash=str(quarantine),
            locked=leftover or residue,
        )
        print(
            f"uninstall: live paths are clear and the plugin is disabled, but quarantine cleanup "
            f"is incomplete (exit {EXIT_IN_USE} / IN_USE).\n"
            f"  Held: {', '.join((leftover or residue)[:5])}\n"
            f"  Close the process holding those files and re-run scripts/uninstall.py.",
            file=sys.stderr,
        )
        return EXIT_IN_USE
    _clear_journal(home)
    if stale_owned:
        print(
            "note: a running process still owns a stale duplicate tree "
            f"({', '.join(leftover.rel(home) for leftover in stale_owned)}); it was left "
            f"untouched. Close that process, then re-run scripts/install.py to reap it.",
            file=sys.stderr,
        )
    print("\nOpen a new chat (tools/hooks) and reload the app (desktop half) for the removal to take effect.")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())

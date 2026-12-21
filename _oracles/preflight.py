"""200 ms toolchain preflight: what can actually run in this repo, right now.

Probing is stat/``which``/``find_spec`` only — never a subprocess and never a
test-collection run — so the sweep fits inside the 200 ms budget the plan sets.
Two things keep it cheap: a toolchain is probed only when the project's own
marker files imply it (``Cargo.toml`` before ``cargo``, ``tsconfig.json`` before
``tsc``), and browsers are looked up at their fixed install locations before any
PATH walk (a Windows PATH with dozens of entries costs ~6 ms per miss).

A hard monotonic deadline is checked before every probe: once the cap is spent
the remaining probes are named in ``skipped_probes`` and ``capped`` is true, so a
caller can tell a partial sweep from a complete one instead of reading a missing
runner as an unavailable one.

The result is pure data (no DB, no logging); ``_bus.verification`` persists it in
``scopes.oracle_manifest_json`` and renders the commands into work packets.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable

#: Default hard cap for one sweep (2000 ms; ``0`` = uncapped). Callers/config may override.
CAP_S = 2.0


def _configured_cap_s() -> float:
    """Resolve ``preflight_cap_ms`` from env or runtime config (``0`` = no cap)."""
    raw_env = os.environ.get("HERMES_SWARM_PREFLIGHT_CAP_MS")
    if raw_env is not None and str(raw_env).strip() != "":
        try:
            ms = float(raw_env)
            return max(0.0, ms / 1000.0)
        except Exception:
            pass
    try:
        from .._hooks import config as _cfg  # type: ignore
    except Exception:
        try:
            from _hooks import config as _cfg  # type: ignore
        except Exception:
            _cfg = None  # type: ignore[assignment]
    if _cfg is not None:
        snap_fn = getattr(_cfg, "get_runtime_config_snapshot", None)
        if callable(snap_fn):
            try:
                vals = (snap_fn() or {}).get("values") or {}
                if "preflight_cap_ms" in vals and vals["preflight_cap_ms"] is not None:
                    return max(0.0, float(vals["preflight_cap_ms"]) / 1000.0)
            except Exception:
                pass
    return CAP_S

#: Manifest older than this is re-probed on next touch.
TTL_S = 900.0

SCHEMA = 1

#: Binaries probed unconditionally: cheap and useful in every repo.
_ALWAYS_BINARIES: tuple[str, ...] = ("git", "node")

#: Browser executables looked up on PATH, in preference order (after the fixed
#: install locations, which are far cheaper than a PATH walk).
BROWSER_NAMES: tuple[str, ...] = (
    "chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "chrome", "msedge",
)

#: Fixed install locations for browsers that never land on PATH.
_BROWSER_PATHS: tuple[str, ...] = (
    r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
    r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe",
    r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
)

_PYTEST_CONFIG_FILES: tuple[str, ...] = ("pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", "conftest.py")
_PYTHON_MARKER_FILES: tuple[str, ...] = ("setup.py", "setup.cfg", "requirements.txt", "Pipfile")

_TEST_RUNNER_ORDER: tuple[str, ...] = ("npm_test", "node_test", "vitest", "jest", "cargo", "go", "pytest")
_OTHER_RUNNER_ORDER: tuple[str, ...] = ("tsc", "playwright", "ruff")


def _which(name: str) -> str:
    try:
        return str(shutil.which(name) or "")
    except Exception:
        return ""


def _module_available(name: str) -> bool:
    """True when the *running* interpreter can import ``name`` (no import cost)."""
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _norm_root(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        return str(Path(text).expanduser().resolve())
    except Exception:
        return text


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _bin_dir(root: Path, name: str) -> str:
    """Path to a locally installed npm binary (``node_modules/.bin/<name>``)."""
    for cand in (root / "node_modules" / ".bin" / name, root / "node_modules" / ".bin" / f"{name}.cmd"):
        try:
            if cand.is_file():
                return str(cand)
        except Exception:
            continue
    return ""


def _venv_pytest(root: Path) -> tuple[str, str]:
    """Return ``(abs_path, rel_command)`` for a project-local venv pytest binary."""
    for rel_parts, rel_cmd in (
        ((".venv", "Scripts", "pytest.exe"), ".venv/Scripts/pytest.exe -q"),
        ((".venv", "bin", "pytest"), ".venv/bin/pytest -q"),
    ):
        cand = root.joinpath(*rel_parts)
        try:
            if cand.is_file():
                return str(cand), rel_cmd
        except Exception:
            continue
    return "", ""


def _has_node_test_files(root: Path, due: Callable[[], bool] | None = None) -> bool:
    """Cheap 1-level scan of ``root``, ``test/``, and ``tests/`` for Node built-in test files."""
    suffixes = (".test.js", ".test.mjs", ".test.cjs", ".test.ts")
    for folder in (root, root / "test", root / "tests"):
        if due is not None and not due():
            return False
        try:
            if not folder.is_dir():
                continue
            with os.scandir(folder) as it:
                for entry in it:
                    if due is not None and not due():
                        return False
                    low = entry.name.lower()
                    if (
                        (low.endswith(suffixes) or (low.startswith("test_") and low.endswith((".js", ".mjs", ".cjs"))))
                        and entry.is_file(follow_symlinks=False)
                    ):
                        return True
        except Exception:
            continue
    return False


def _has_any_py_files(root: Path, due: Callable[[], bool] | None = None) -> bool:
    """Cheap 1-level scan of ``root``, ``src/``, and ``tests/`` for any ``*.py`` file."""
    for folder in (root, root / "src", root / "tests"):
        if due is not None and not due():
            return False
        try:
            if not folder.is_dir():
                continue
            with os.scandir(folder) as it:
                for entry in it:
                    if due is not None and not due():
                        return False
                    if entry.name.endswith(".py") and entry.is_file(follow_symlinks=False):
                        return True
        except Exception:
            continue
    return False


def _expand(path: str) -> str:
    return os.path.expandvars(os.path.expanduser(path))


def _ms_playwright_binaries() -> list[Path]:
    """Discover Chromium executables inside Playwright cache dirs (bounded glob)."""
    roots: list[Path] = []
    local = os.environ.get("LOCALAPPDATA") or ""
    if local:
        roots.append(Path(local) / "ms-playwright")
    roots.append(Path.home() / ".cache" / "ms-playwright")
    found: list[Path] = []
    patterns = (
        "chromium-*/chrome-win/chrome.exe",
        "chromium-*/chrome-win64/chrome.exe",
        "chromium_headless_shell-*/chrome-win/headless_shell.exe",
        "chromium-*/chrome-linux/chrome",
        "chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium",
    )
    for base in roots:
        try:
            if not base.is_dir():
                continue
            for pat in patterns:
                for cand in sorted(base.glob(pat), reverse=True)[:3]:
                    if cand.is_file():
                        found.append(cand)
                        if len(found) >= 4:
                            return found
        except Exception:
            continue
    return found


def _find_npx_playwright() -> str:
    """Best-effort discovery of cached npx / global npm Playwright CLI."""
    bases: list[Path] = []
    local = os.environ.get("LOCALAPPDATA") or ""
    if local:
        bases.append(Path(local) / "npm-cache" / "_npx")
    bases.append(Path.home() / ".npm" / "_npx")
    for base in bases:
        try:
            if not base.is_dir():
                continue
            with os.scandir(base) as it:
                for idx, entry in enumerate(it):
                    if idx >= 32 or not entry.is_dir(follow_symlinks=False):
                        continue
                    for cand in (
                        Path(entry.path) / "node_modules" / "playwright" / "cli.js",
                        Path(entry.path) / "node_modules" / ".bin" / "playwright.cmd",
                        Path(entry.path) / "node_modules" / ".bin" / "playwright",
                    ):
                        if cand.is_file():
                            return str(cand)
        except Exception:
            continue
    return ""


def _find_browser(skipped: list[str], due: Callable[[], bool], which: Callable[[str], str]) -> dict[str, str]:
    for raw in _BROWSER_PATHS:
        if not due():
            skipped.append("browser:install_paths")
            return {}
        try:
            cand = Path(_expand(raw))
            if cand.is_file():
                return {"name": cand.stem.lower(), "path": str(cand), "source": "install"}
        except Exception:
            continue
    if due():
        for cand in _ms_playwright_binaries():
            return {"name": "chromium", "path": str(cand), "source": "ms-playwright"}
    for name in BROWSER_NAMES:
        if not due():
            skipped.append(f"browser:{name}")
            continue
        found = which(name)
        if found:
            return {"name": name, "path": found, "source": "PATH"}
    return {}


def run_preflight(
    project_root: str = "",
    *,
    cap_s: float | None = None,
    extra_binaries: Iterable[str] = (),
) -> dict[str, Any]:
    """Probe ``project_root`` for runners/binaries under a configurable ``cap_s`` deadline.

    ``cap_s == 0`` disables the deadline cap. Never falls back to ``os.getcwd()`` when
    ``project_root`` is empty. Returns a JSON-serialisable manifest. Never raises.
    """
    started = time.monotonic()
    try:
        cap = _configured_cap_s() if cap_s is None else max(0.0, float(cap_s))
    except Exception:
        cap = CAP_S
    uncapped = cap <= 0.0
    deadline = float("inf") if uncapped else (started + cap)
    root_text = _norm_root(project_root)
    if not root_text:
        return {
            "schema": SCHEMA,
            "checked_ts": round(time.time(), 3),
            "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
            "cap_ms": 0 if uncapped else int(round(cap * 1000)),
            "capped": False,
            "skipped_probes": [],
            "project_root": "",
            "has_git": False,
            "has_python_project": False,
            "has_test_suite": False,
            "node": False,
            "python": "",
            "runners": {},
            "binaries": {},
            "browser": {},
            "commands": [],
            "command_details": [],
            "notes": ["no_project_root"],
            "reason": "no_project_root",
        }
    root = Path(root_text)
    skipped: list[str] = []
    notes: list[str] = []
    binaries: dict[str, str] = {}
    runners: dict[str, dict[str, Any]] = {}

    cache: dict[str, str] = {}

    def due() -> bool:
        return True if uncapped else (time.monotonic() <= deadline)

    def which(name: str) -> str:
        if name not in cache:
            cache[name] = _which(name)
        return cache[name]

    def stat_name(name: str) -> bool:
        if not due():
            skipped.append(f"stat:{name}")
            return False
        try:
            return (root / name).exists()
        except Exception:
            return False

    # -- python -----------------------------------------------------------
    py_exe = str(sys.executable or "")
    if py_exe and Path(py_exe).exists():
        binaries["python"] = py_exe
    else:
        fallback = which("python3") or which("python")
        if fallback:
            binaries["python"] = fallback

    # -- always-needed binaries -------------------------------------------
    for name in (*_ALWAYS_BINARIES, *extra_binaries):
        if not due():
            skipped.append(f"which:{name}")
            continue
        found = which(name)
        if found:
            binaries[name] = found
    if due():
        found = which("npm")
        if found:
            binaries["npm"] = found
    else:
        skipped.append("which:npm")

    # -- project markers (one stat each, in priority order) ---------------
    py_cfg: list[str] = [name for name in _PYTEST_CONFIG_FILES if stat_name(name)]
    has_py_marker = bool(py_cfg) or any(
        stat_name(name) for name in _PYTHON_MARKER_FILES if name not in _PYTEST_CONFIG_FILES
    )
    if has_py_marker:
        has_python_project = True
    elif due():
        has_python_project = _has_any_py_files(root, due)
    else:
        skipped.append("scan:py_files")
        has_python_project = False
    has_pkg = stat_name("package.json")
    has_tsconfig = stat_name("tsconfig.json")
    has_cargo = stat_name("Cargo.toml")
    has_go = stat_name("go.mod")
    pw_cfg = [name for name in ("playwright.config.ts", "playwright.config.js", "playwright.config.mjs", "playwright.config.cjs") if stat_name(name)]

    # -- python test runner (gated strictly on real Python project presence) --
    if has_python_project:
        venv_pytest_bin, venv_pytest_cmd = _venv_pytest(root) if due() else ("", "")
        if venv_pytest_bin:
            binaries["pytest"] = venv_pytest_bin
            runners["pytest"] = {
                "available": True,
                "command": venv_pytest_cmd,
                "source": f"venv:{venv_pytest_bin}",
                "configured": bool(py_cfg),
            }
        else:
            pytest_mod = _module_available("pytest") if due() else False
            pytest_bin = "" if pytest_mod else (which("pytest") if due() else "")
            if pytest_bin:
                binaries["pytest"] = pytest_bin
            if pytest_mod or pytest_bin:
                py_cmd_exe = f'"{sys.executable}"' if (" " in str(sys.executable or "")) else (sys.executable or "python")
                runners["pytest"] = {
                    "available": True,
                    "command": f"{py_cmd_exe} -m pytest -q" if pytest_mod else "pytest -q",
                    "source": "module:pytest" if pytest_mod else "binary:pytest",
                    "configured": bool(py_cfg),
                }
            elif py_cfg:
                py_cmd_exe = f'"{sys.executable}"' if (" " in str(sys.executable or "")) else (sys.executable or "python")
                runners["pytest"] = {
                    "available": False,
                    "command": f"{py_cmd_exe} -m pytest -q",
                    "source": f"config:{py_cfg[0]}",
                    "configured": True,
                    "detail": "pytest config found but the pytest module/binary is not importable here",
                }

    # -- node ecosystem ---------------------------------------------------
    pkg: dict[str, Any] = {}
    if has_pkg and due():
        pkg = _read_json(root / "package.json")
    elif has_pkg:
        skipped.append("read:package.json")
    scripts_raw = pkg.get("scripts")
    dev_raw = pkg.get("devDependencies")
    deps_raw = pkg.get("dependencies")
    scripts: dict[str, Any] = scripts_raw if isinstance(scripts_raw, dict) else {}
    dev: dict[str, Any] = dev_raw if isinstance(dev_raw, dict) else {}
    deps: dict[str, Any] = deps_raw if isinstance(deps_raw, dict) else {}
    all_deps: dict[str, Any] = {**deps, **dev}
    node_ok = bool(binaries.get("node") or binaries.get("npm"))

    test_script = str(scripts.get("test") or "").strip()
    if test_script and "no test specified" not in test_script.lower() and node_ok:
        runners["npm_test"] = {
            "available": True,
            "command": "npm test --silent",
            "source": "package.json:scripts.test",
            "configured": True,
        }
    if node_ok and due():
        if "node --test" in test_script.lower():
            runners["node_test"] = {
                "available": True,
                "command": "node --test",
                "source": "package.json:scripts.test",
                "configured": True,
            }
        elif _has_node_test_files(root, due):
            runners["node_test"] = {
                "available": True,
                "command": "node --test",
                "source": "files:node_test",
                "configured": True,
            }

    for name, cmd in (("vitest", "npx vitest run"), ("jest", "npx jest --ci")):
        local_bin = _bin_dir(root, name) if due() else ""
        if (local_bin or name in all_deps) and node_ok:
            runners[name] = {
                "available": True,
                "command": cmd,
                "source": f"binary:{local_bin}" if local_bin else f"package.json:{name}",
                "configured": True,
            }

    if has_tsconfig and node_ok:
        local_tsc = _bin_dir(root, "tsc") if due() else ""
        tsc_bin = local_tsc or (which("tsc") if due() else "")
        if tsc_bin:
            binaries.setdefault("tsc", tsc_bin)
            runners["tsc"] = {
                "available": True,
                "command": "npx tsc --noEmit",
                "source": f"binary:{tsc_bin}",
                "configured": True,
            }

    if pw_cfg or "playwright" in all_deps or "playwright-core" in all_deps or "@playwright/test" in all_deps:
        local_pw = _bin_dir(root, "playwright") if due() else ""
        pw_bin = local_pw or (which("playwright") if due() else "") or (_find_npx_playwright() if due() else "")
        py_pw = (not pw_bin and due() and _module_available("playwright"))
        if pw_bin and node_ok:
            binaries.setdefault("playwright", pw_bin)
            runners["playwright"] = {
                "available": True,
                "command": "npx playwright test",
                "source": f"binary:{pw_bin}",
                "configured": True,
            }
        elif py_pw:
            py_cmd_exe = f'"{sys.executable}"' if (" " in str(sys.executable or "")) else (sys.executable or "python")
            runners["playwright"] = {
                "available": True,
                "command": f"{py_cmd_exe} -m pytest -q",
                "source": "module:playwright",
                "configured": True,
            }
        else:
            runners["playwright"] = {
                "available": False,
                "command": "npx playwright test",
                "source": f"config:{pw_cfg[0]}" if pw_cfg else "package.json:playwright",
                "configured": True,
                "detail": "playwright config/dependency found but neither local/global/npx playwright nor Python playwright was found",
            }

    # -- rust / go --------------------------------------------------------
    if has_cargo and due():
        cargo_bin = which("cargo")
        if cargo_bin:
            binaries["cargo"] = cargo_bin
            runners["cargo"] = {
                "available": True,
                "command": "cargo test --quiet",
                "source": "Cargo.toml",
                "configured": True,
            }
    if has_go and due():
        go_bin = which("go")
        if go_bin:
            binaries["go"] = go_bin
            runners["go"] = {
                "available": True,
                "command": "go test ./...",
                "source": "go.mod",
                "configured": True,
            }

    # -- ruff (Python projects only) --------------------------------------
    if has_python_project:
        ruff_bin = which("ruff") if due() else ""
        if not ruff_bin and due() and _module_available("ruff"):
            ruff_bin = str(binaries.get("python") or "ruff")
        if ruff_bin:
            binaries["ruff"] = ruff_bin
            runners["ruff"] = {
                "available": True,
                "command": "ruff check .",
                "source": "binary:ruff",
                "configured": bool(py_cfg),
            }

    browser = _find_browser(skipped, due, which)

    # -- ordered command list (configured project stack first) ------------
    details: list[dict[str, str]] = []
    for group in (_TEST_RUNNER_ORDER, _OTHER_RUNNER_ORDER):
        configured_first = [n for n in group if (runners.get(n) or {}).get("configured")]
        unconfigured_rest = [n for n in group if n not in configured_first]
        for name in (*configured_first, *unconfigured_rest):
            entry = runners.get(name) or {}
            if entry.get("available") and entry.get("command"):
                details.append({"name": name, "command": str(entry["command"]), "source": str(entry.get("source") or "")})
    test_names = set(_TEST_RUNNER_ORDER)
    has_suite = any(runners.get(n, {}).get("available") for n in test_names)
    if not due():
        notes.append("preflight cap reached; some probes were skipped")
    if not details:
        notes.append("no repo runner detected under the cap")

    elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
    return {
        "schema": SCHEMA,
        "checked_ts": round(time.time(), 3),
        "elapsed_ms": elapsed_ms,
        "cap_ms": 0 if uncapped else int(round(cap * 1000)),
        "capped": bool(skipped),
        "skipped_probes": skipped,
        "project_root": root_text or str(root),
        "has_git": (root / ".git").exists(),
        "has_python_project": bool(has_python_project),
        "has_test_suite": bool(has_suite),
        "node": bool(node_ok),
        "python": binaries.get("python", ""),
        "runners": runners,
        "binaries": binaries,
        "browser": browser,
        "commands": [d["command"] for d in details],
        "command_details": details,
        "notes": notes,
    }


#: Friendly alias for callers/tests referencing ``preflight.probe_toolchain()``.
probe_toolchain = run_preflight


def commands(manifest: Any) -> list[str]:
    """Exact runnable commands from a manifest (or a manifest's ``toolchain`` entry)."""
    entry = manifest
    if isinstance(entry, dict) and isinstance(entry.get("toolchain"), dict):
        entry = entry["toolchain"]
    if not isinstance(entry, dict):
        return []
    raw = entry.get("commands")
    out: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            cmd = item.get("command") if isinstance(item, dict) else item
            text = str(cmd or "").strip()
            if text and text not in out:
                out.append(text)
    return out


def render_lines(manifest: Any, *, limit: int = 8, heading: str = "Available checks (preflight)") -> list[str]:
    """Prompt lines listing the exact commands a worker/verifier may run."""
    all_cmds = commands(manifest)
    cap = max(0, int(limit))
    cmds = all_cmds[:cap]
    if not cmds:
        return []
    lines = [f"{heading}:"] + [f"- {c}" for c in cmds]
    if len(all_cmds) > len(cmds):
        lines.append(f"- ... (+{len(all_cmds) - len(cmds)} more)")
    return lines


def manifest_fresh(entry: Any, project_root: str = "", *, ttl_s: float = TTL_S, now: float | None = None) -> bool:
    """True when ``entry`` was probed for the same non-empty root and is younger than ``ttl_s``."""
    if not isinstance(entry, dict) or not entry.get("schema"):
        return False
    want = _norm_root(project_root)
    if not want:
        return False
    try:
        age = float(now if now is not None else time.time()) - float(entry.get("checked_ts") or 0.0)
    except Exception:
        return False
    eff_ttl = max(1.0, float(ttl_s))
    if entry.get("capped") and eff_ttl >= 60.0:
        eff_ttl = min(eff_ttl, 30.0)
    # ``checked_ts`` is rounded to milliseconds and can sit a fraction of a
    # millisecond in the future; only a real clock jump invalidates freshness.
    if age < -5.0 or age > eff_ttl:
        return False
    got = _norm_root(entry.get("project_root") or "")
    if not got:
        return False
    try:
        return os.path.normcase(got) == os.path.normcase(want)
    except Exception:
        return got == want

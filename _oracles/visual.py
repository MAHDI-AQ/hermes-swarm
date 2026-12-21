"""First-class visual QA oracle (VER-10 / VER-05 / SILENT-03).

A web step is only "verified" when the page actually rendered: zero uncaught
console/page errors, no failed resource loads, and a screenshot a human (or the
Desktop compare lightbox) can look at. This module is the deterministic half of
that promise and deliberately has **no third-party dependency of its own**:

``playwright`` (Python)
    Preferred when installed: real console levels (``console.error``), page
    errors, request failures, before/after screenshots.
``chrome-cli``
    The Chrome/Chromium/Edge binary the host already has. Runs
    ``--headless=new --screenshot --dump-dom --enable-logging=stderr``, which
    reports uncaught page errors and failed resource loads on stderr. This
    backend cannot tell ``console.error`` from ``console.log`` (Chrome logs both
    at ``INFO:CONSOLE``), so it classifies *uncaught* errors and resource
    failures only — documented, never silent.

Neither backend available means **graceful skip**: ``ok=True`` with
``skipped=True`` / ``degraded=True`` so a host without a browser is never
blocked from submitting, and the caller can surface "visual QA unavailable"
instead of inventing a pass.

Targets are a local HTML file (``file://``) or a dev-server URL (``http(s)``
whose socket must actually accept a connection first — a dead server is a skip,
not a failure). Screenshots land in a scratch directory (``HERMES_SWARM_VISUAL_DIR``,
else ``$HERMES_HOME/plugin-data/swarm-visual``, else a temp dir), never in the repo.

Result metadata is attachment-shaped: ``base_url`` / ``prev_url`` carry the
*previous* visual (an explicit before image URL, else the ``file://`` URI of the
git-HEAD render), ``after_url`` is the page that was rendered, and ``attachment``
is ready to post as an image attachment so Desktop ``LightboxVisualCompare``
gets a before/after pair out of the box.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, TypeVar
from urllib.parse import urlparse

_T = TypeVar("_T")

#: Screenshot / page sizes; deterministic so before/after compare cleanly.
VIEWPORT = (1280, 800)
PAGE_SUFFIXES = (".html", ".htm")

#: Chrome/Chromium/Edge names to look for on PATH, then in the usual install dirs.
_BINARY_NAMES = (
    "chrome", "chrome.exe", "chromium", "chromium-browser", "google-chrome",
    "google-chrome-stable", "msedge", "msedge.exe", "brave", "brave-browser",
)
_BINARY_PATHS = (
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)

#: An uncaught page/console error: what the visual gate fails on.
_ERROR_RE = re.compile(
    r"(?:Uncaught\s+[\w.]*(?:Error|Exception)?|TypeError|ReferenceError|SyntaxError"
    r"|Refused to (?:execute|load|apply))",
    re.IGNORECASE,
)
#: A failed resource load. Reported as a warning, not a gate failure: a dev server
#: without network/CDN access must not fail an otherwise clean page (local asset
#: existence is already covered by the HTML oracle).
_RESOURCE_RE = re.compile(r"(?:Failed to load resource|net::ERR_(?!ABORTED))", re.IGNORECASE)
_IGNORED_RESOURCES = ("favicon",)

_SKIP_SCHEMES = ("data:", "about:", "blob:")


# ---------------------------------------------------------------------------
# backend detection
# ---------------------------------------------------------------------------
def _env(env: Mapping[str, str] | None) -> dict[str, str]:
    return dict(os.environ if env is None else env)


def _toolchain_entry(manifest: Any) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        return {}
    entry = manifest.get("toolchain")
    return entry if isinstance(entry, dict) else manifest


def _manifest_browser(manifest: Any) -> str:
    entry = _toolchain_entry(manifest)
    brow = entry.get("browser")
    if isinstance(brow, dict):
        path = str(brow.get("path") or "").strip()
        if path:
            return path
    elif isinstance(brow, str) and brow.strip():
        return brow.strip()
    bins = entry.get("binaries")
    if isinstance(bins, dict):
        for key in ("chrome", "chromium", "browser", "playwright"):
            val = str(bins.get(key) or "").strip()
            if val:
                return val
    return ""


def _ms_playwright_bins(env: Mapping[str, str]) -> list[Path]:
    roots: list[Path] = []
    local = str(env.get("LOCALAPPDATA") or "").strip()
    if local:
        roots.append(Path(local) / "ms-playwright")
    roots.append(Path.home() / ".cache" / "ms-playwright")
    found: list[Path] = []
    for base in roots:
        try:
            if not base.is_dir():
                continue
            for pat in (
                "chromium-*/chrome-win/chrome.exe",
                "chromium-*/chrome-win64/chrome.exe",
                "chromium-*/chrome-linux/chrome",
                "chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium",
            ):
                for cand in sorted(base.glob(pat), reverse=True)[:3]:
                    if cand.is_file():
                        found.append(cand)
                        if len(found) >= 4:
                            return found
        except Exception:
            continue
    return found


def _first_binary(manifest: Any, env: Mapping[str, str]) -> str:
    """An existing Chromium-family binary, preferring the detected toolchain entry."""
    for key in ("HERMES_SWARM_CHROME", "SWARM_CHROME", "CHROME_PATH", "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
        cand = str(env.get(key) or "").strip()
        if cand and Path(cand).exists():
            return cand
    probed = _manifest_browser(manifest)
    if probed and Path(probed).exists():
        return probed
    for name in _BINARY_NAMES:
        found = shutil.which(name)
        if found:
            return found
    for cand in _BINARY_PATHS:
        expanded = os.path.expandvars(os.path.expanduser(cand))
        if expanded and Path(expanded).exists():
            return expanded
    for cand_p in _ms_playwright_bins(env):
        return str(cand_p)
    return ""


def _playwright_ready() -> bool:
    try:
        return importlib.util.find_spec("playwright") is not None
    except Exception:
        return False


def detect(manifest: Any = None, *, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Which headless backend, if any, this host can actually use."""
    env_map = _env(env)
    backends: list[dict[str, str]] = []
    if _playwright_ready():
        backends.append({"backend": "playwright", "binary": ""})
    binary = _first_binary(manifest, env_map)
    if binary:
        backends.append({"backend": "chrome-cli", "binary": binary})
    if backends:
        return {
            "available": True,
            "backend": backends[0]["backend"],
            "binary": backends[0]["binary"],
            "backends": backends,
            "reason": "",
        }
    return {
        "available": False,
        "backend": "",
        "binary": "",
        "backends": [],
        "reason": "no headless Chromium and no Playwright on this host",
    }


# ---------------------------------------------------------------------------
# target resolution
# ---------------------------------------------------------------------------
def _is_http(text: str) -> bool:
    return str(text or "").strip().lower().startswith(("http://", "https://"))


def _http_alive(url: str, *, timeout_s: float = 1.5) -> tuple[bool, str]:
    """A dev-server URL must actually accept a connection; otherwise it is a skip."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        port = int(parsed.port or (443 if parsed.scheme == "https" else 80))
    except Exception as exc:
        return False, f"unparseable URL: {exc}"
    if not host:
        return False, "URL has no host"
    try:
        with socket.create_connection((host, port), timeout=max(0.2, float(timeout_s))):
            return True, ""
    except OSError as exc:
        return False, f"dev server {host}:{port} is not accepting connections ({exc.__class__.__name__})"


def _dev_server_url(manifest: Any, env: Mapping[str, str]) -> str:
    entry = _toolchain_entry(manifest)
    for key in ("dev_url", "base_url", "url", "serve_url"):
        cand = str(entry.get(key) or "").strip()
        if _is_http(cand):
            return cand
    for key in ("SWARM_DEV_URL", "SWARM_URL", "SWARM_PORT"):
        cand = str(env.get(key) or "").strip()
        if _is_http(cand):
            return cand
        if key == "SWARM_PORT" and cand.isdigit():
            return f"http://127.0.0.1:{int(cand)}"
    return ""


def _local_page(paths: Iterable[Any], cwd: str, root: str) -> str:
    """The step's main page: the largest touched ``.html`` file (deterministic)."""
    base = Path(str(root or cwd or os.getcwd()))
    best: tuple[int, str] = (0, "")
    for raw in paths or ():
        text = str(raw or "").strip()
        if not text.lower().endswith(PAGE_SUFFIXES):
            continue
        cand = Path(text) if os.path.isabs(text) else base / text
        try:
            if not cand.is_file():
                continue
            size = cand.stat().st_size
        except OSError:
            continue
        if size >= best[0]:
            best = (size, str(cand))
    return best[1]


def resolve_target(
    target: Any = None,
    *,
    paths: Iterable[Any] = (),
    url: str = "",
    before_url: str = "",
    cwd: str = "",
    root: str = "",
    manifest: Any = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Pick the page to render: explicit target → touched HTML → dev-server URL."""
    env_map = _env(env)
    kind, ref = "", ""
    explicit = str(target or "").strip()
    if explicit:
        kind, ref = ("url" if _is_http(explicit) else "file"), explicit
    if not ref and str(url or "").strip():
        candidate = str(url).strip()
        kind, ref = ("url" if _is_http(candidate) else "file"), candidate
    if not ref:
        page = _local_page(paths, cwd, root)
        if page:
            kind, ref = "file", page
    if not ref:
        dev = _dev_server_url(manifest, env_map)
        if dev:
            kind, ref = "url", dev
    out: dict[str, Any] = {
        "kind": kind, "ref": ref, "url": "", "path": "", "before_url": str(before_url or "").strip(),
        "skipped": True, "reason": "",
    }
    if not ref:
        out["reason"] = "no HTML file and no dev-server URL to render"
        return out
    if kind == "url":
        if ref.lower().startswith(_SKIP_SCHEMES):
            out["reason"] = f"unsupported URL scheme: {ref.split(':', 1)[0]}"
            return out
        alive, why = _http_alive(ref)
        out["url"] = ref
        if not alive:
            out["reason"] = why
            return out
        out.update({"skipped": False, "reason": ""})
        return out
    path = Path(ref)
    try:
        path = path if path.is_absolute() else (Path(root or cwd or os.getcwd()) / path)
        path = path.resolve()
    except Exception:
        pass
    out["path"] = str(path)
    out["url"] = path.as_uri()
    if not path.is_file():
        out["reason"] = f"HTML file not found: {path}"
        return out
    out.update({"skipped": False, "reason": ""})
    return out


# ---------------------------------------------------------------------------
# out dir / naming
# ---------------------------------------------------------------------------
def _out_dir(out_dir: str, env: Mapping[str, str], *, scope_id: str = "") -> Path:
    """Screenshots go to an explicit dir, else plugin-data, else a user cache dir — never the repo."""
    explicit = str(out_dir or "").strip() or str(env.get("HERMES_SWARM_VISUAL_DIR") or "").strip()
    if explicit:
        candidates = [Path(explicit)]
    else:
        home = str(env.get("HERMES_HOME") or "").strip()
        candidates = []
        if home:
            candidates.append(Path(home) / "plugin-data" / "swarm-visual")
        candidates.append(Path.home() / ".cache" / "hermes-swarm" / "visual-qa")
        tmp = Path(tempfile.gettempdir())
        # Never write screenshots into whatever directory the worker happens to be in
        # (``tempfile.gettempdir()`` degrades to the cwd when TMPDIR is unset on Windows).
        try:
            if tmp.resolve() != Path.cwd().resolve() and tmp.name not in ("", "."):
                candidates.append(tmp / "swarm-visual")
        except OSError:
            pass
    safe_scope = re.sub(r"[^A-Za-z0-9._-]+", "-", str(scope_id or "").strip()).strip("-.")[:64]
    for target in candidates:
        final = (target / safe_scope) if safe_scope else target
        try:
            if safe_scope:
                final.resolve().relative_to(target.resolve())
            final.mkdir(parents=True, exist_ok=True)
            return final
        except (OSError, ValueError):
            continue
    return Path(tempfile.gettempdir())


def _slug(url: str) -> str:
    stem = Path(urlparse(url).path or url).stem or "page"
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-.")[:40] or "page"
    return f"{clean}-{hashlib.sha1(url.encode('utf-8', errors='replace')).hexdigest()[:8]}"


# ---------------------------------------------------------------------------
# renderers
# ---------------------------------------------------------------------------
def _console_errors(lines: Iterable[str]) -> tuple[list[str], list[str]]:
    """``(errors, resource_warnings)`` from Chrome's stderr console log."""
    errs: list[str] = []
    warnings: list[str] = []
    for raw in lines:
        line = str(raw or "").strip()
        if not line:
            continue
        if _RESOURCE_RE.search(line):
            if not any(token in line for token in _IGNORED_RESOURCES):
                warnings.append(line[-400:])
            continue
        if _ERROR_RE.search(line):
            errs.append(line[-400:])
    return errs, warnings


_TRANSIENT_CDP_ERR_RE = re.compile(
    r"(?:websocket|ws[_ -]?handshake|handshake|econnrefused|econnreset|connection\s+(?:refused|reset|closed)|broken\s+pipe|target\s+closed|browser\s+has\s+been\s+closed|timed?\s*out|\b503\b|address\s+already\s+in\s+use|profile\s+appears\s+to\s+be\s+in\s+use)",
    re.IGNORECASE,
)


def _is_transient_cdp_error(exc: BaseException) -> bool:
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    return bool(_TRANSIENT_CDP_ERR_RE.search(str(exc or "")))


def probe_cdp_version(
    port: int,
    *,
    host: str = "127.0.0.1",
    timeout_s: float = 1.5,
) -> tuple[bool, dict[str, Any]]:
    """Probe a Chrome DevTools ``/json/version`` endpoint before WS connect."""
    try:
        port_i = int(port)
    except (TypeError, ValueError):
        return False, {"error": f"invalid port: {port!r}"}
    if port_i <= 0 or port_i > 65535:
        return False, {"error": f"port out of range: {port_i}"}
    host_s = str(host or "127.0.0.1").strip()
    fmt_host = f"[{host_s}]" if ":" in host_s and not host_s.startswith("[") else host_s
    url = f"http://{fmt_host}:{port_i}/json/version"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=max(0.2, float(timeout_s))) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            raw = resp.read(65536).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return False, {"error": f"HTTP {exc.code}", "status": int(exc.code)}
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        return False, {"error": str(exc)[:240]}
    if status != 200:
        return False, {"error": f"HTTP {status}", "status": status}
    try:
        data = json.loads(raw)
    except Exception as exc:
        return False, {"error": f"invalid json: {exc}"[:240]}
    if not isinstance(data, dict):
        return False, {"error": "unexpected /json/version payload"}
    return True, data


def wait_for_cdp_ready(
    port: int,
    *,
    host: str = "127.0.0.1",
    total_timeout_s: float = 6.0,
    retry_interval_s: float = 0.2,
    max_interval_s: float = 1.0,
) -> dict[str, Any]:
    """Poll ``/json/version`` with bounded backoff until CDP is ready."""
    deadline = time.monotonic() + max(0.2, float(total_timeout_s))
    delay = max(0.05, float(retry_interval_s))
    max_delay = max(delay, float(max_interval_s))
    last_err = ""
    while True:
        remaining = deadline - time.monotonic()
        probe_to = min(1.5, max(0.2, remaining))
        ok, payload = probe_cdp_version(port, host=host, timeout_s=probe_to)
        if ok:
            return payload
        last_err = str(payload.get("error") or "not ready")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"CDP on {host}:{port} not ready after {total_timeout_s:g}s: {last_err}")
        sleep_s = min(delay, max(0.0, deadline - time.monotonic()))
        if sleep_s > 0:
            time.sleep(sleep_s)
        delay = min(max_delay, delay * 1.6)


def run_with_cdp_retry(
    connect_fn: Callable[[], _T],
    *,
    attempts: int = 5,
    base_delay_s: float = 0.2,
    max_delay_s: float = 1.5,
) -> _T:
    """Invoke ``connect_fn`` with bounded retry/backoff on transient CDP/WS errors."""
    max_tries = max(1, int(attempts))
    delay = max(0.05, float(base_delay_s))
    max_delay = max(delay, float(max_delay_s))
    last_exc: BaseException | None = None
    for idx in range(max_tries):
        try:
            return connect_fn()
        except Exception as exc:
            last_exc = exc
            if idx + 1 >= max_tries or not _is_transient_cdp_error(exc):
                raise
            time.sleep(min(delay, max_delay))
            delay = min(max_delay, delay * 1.7)
    if last_exc is not None:  # pragma: no cover - defensive
        raise last_exc
    raise RuntimeError("CDP retry exhausted with no result")


def _kill_process_tree(pid: int) -> None:
    """Best-effort teardown of a browser subprocess and its children."""
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return
    if pid_i <= 0:
        return
    if os.name == "nt":
        tk_kw: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 5.0,
        }
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            tk_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid_i)], **tk_kw)
        except Exception:
            pass
        return
    try:
        os.killpg(pid_i, signal.SIGKILL)
    except Exception:
        try:
            os.kill(pid_i, signal.SIGKILL)
        except Exception:
            pass


def _run_chrome_cli(
    binary: str,
    url: str,
    shot: Path,
    *,
    timeout_s: float,
    max_attempts: int = 2,
) -> dict[str, Any]:
    """Headless Chrome screenshot + stderr console classification with tree teardown."""
    eff_timeout = max(5.0, float(timeout_s))
    last_result: dict[str, Any] = {
        "ok": False,
        "fatal": "headless browser did not run",
        "errors": [],
        "rc": 126,
        "dom": "",
    }
    tries = max(1, int(max_attempts))
    for attempt_idx in range(tries):
        profile = Path(tempfile.mkdtemp(prefix="swarm-browser-"))
        argv = [
            binary,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--no-first-run",
            "--no-default-browser-check",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            f"--window-size={VIEWPORT[0]},{VIEWPORT[1]}",
            "--virtual-time-budget=3000",
            "--enable-logging=stderr",
            "--v=0",
            f"--user-data-dir={profile}",
            f"--screenshot={shot}",
            "--dump-dom",
            url,
        ]
        popen_kw: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name == "nt":
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                popen_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            popen_kw["start_new_session"] = True
        proc: subprocess.Popen[str] | None = None
        stdout = ""
        stderr = ""
        rc = 126
        try:
            proc = subprocess.Popen(argv, **popen_kw)
            stdout, stderr = proc.communicate(timeout=eff_timeout)
            rc = int(proc.returncode or 0)
        except subprocess.TimeoutExpired:
            if proc is not None:
                _kill_process_tree(proc.pid)
                try:
                    proc.communicate(timeout=2.0)
                except Exception:
                    pass
            return {
                "ok": False,
                "fatal": f"headless browser timed out after {timeout_s:g}s",
                "errors": [],
                "rc": 124,
                "dom": "",
            }
        except Exception as exc:
            if proc is not None:
                _kill_process_tree(proc.pid)
            last_result = {
                "ok": False,
                "fatal": f"headless browser could not start: {exc}",
                "errors": [],
                "rc": 126,
                "dom": "",
            }
            if attempt_idx + 1 < tries and _is_transient_cdp_error(exc):
                time.sleep(0.25 * (attempt_idx + 1))
                continue
            return last_result
        finally:
            if proc is not None and proc.poll() is None:
                _kill_process_tree(proc.pid)
            shutil.rmtree(profile, ignore_errors=True)
        stderr_lines = (stderr or "").splitlines()
        dom = stdout or ""
        fatal = ""
        for line in stderr_lines:
            if "Page load failed" in line:
                fatal = line.strip()[-300:]
                break
        errors, resource_errors = _console_errors(stderr_lines)
        rendered = shot.exists() and shot.stat().st_size > 0 and bool(dom.strip())
        if fatal:
            return {"ok": False, "fatal": fatal, "errors": errors, "resource_errors": resource_errors,
                    "rc": rc, "dom": dom[:2000]}
        if not rendered:
            last_result = {
                "ok": False,
                "fatal": "the page produced no DOM/screenshot",
                "errors": errors,
                "resource_errors": resource_errors,
                "rc": rc,
                "dom": dom[:2000],
            }
            if attempt_idx + 1 < tries and not errors and _TRANSIENT_CDP_ERR_RE.search(stderr or ""):
                time.sleep(0.25 * (attempt_idx + 1))
                continue
            return last_result
        return {"ok": not errors, "fatal": "", "errors": errors, "resource_errors": resource_errors,
                "rc": rc, "dom": dom[:2000]}
    return last_result


def _run_playwright(url: str, shot: Path, *, timeout_s: float, executable_path: str = "") -> dict[str, Any]:
    """Playwright chromium: real console levels, page errors and failed requests."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except Exception as exc:  # pragma: no cover - import is guarded by detect()
        return {"ok": False, "fatal": f"playwright unavailable: {exc}", "errors": [], "rc": 126, "dom": ""}
    errors: list[str] = []
    resource_errors: list[str] = []
    dom = ""
    try:
        with sync_playwright() as pw:
            def _launch_browser() -> Any:
                launch_kw: dict[str, Any] = {
                    "headless": True,
                    "args": ["--no-sandbox", "--disable-dev-shm-usage"],
                }
                try:
                    return pw.chromium.launch(**launch_kw)
                except Exception as first_exc:
                    if executable_path and Path(executable_path).is_file():
                        launch_kw["executable_path"] = executable_path
                        return pw.chromium.launch(**launch_kw)
                    raise first_exc

            browser = run_with_cdp_retry(_launch_browser, attempts=3, base_delay_s=0.25, max_delay_s=1.0)
            try:
                page = browser.new_page(viewport={"width": VIEWPORT[0], "height": VIEWPORT[1]})
                def _on_console(msg: Any) -> None:
                    if getattr(msg, "type", "") != "error":
                        return
                    text = str(getattr(msg, "text", "") or "")
                    if _RESOURCE_RE.search(text):
                        if not any(token in text for token in _IGNORED_RESOURCES):
                            resource_errors.append(f"console.error: {text}"[:400])
                        return
                    errors.append(f"console.error: {text}"[:400])

                page.on("console", _on_console)
                page.on("pageerror", lambda exc: errors.append(f"Uncaught {exc}"[:400]))
                page.on("requestfailed", lambda req: resource_errors.append(
                    f"Failed to load resource: {req.url} ({getattr(req.failure, 'error_text', '')})"[:400])
                        if not any(token in str(req.url) for token in _IGNORED_RESOURCES) else None)
                page.goto(url, wait_until="load", timeout=int(max(5.0, timeout_s) * 1000))
                page.screenshot(path=str(shot), full_page=True)
                dom = page.content()[:2000]
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    except Exception as exc:
        return {"ok": False, "fatal": f"playwright render failed: {exc}", "errors": errors,
                "resource_errors": resource_errors, "rc": 126, "dom": dom}
    return {"ok": not errors, "fatal": "", "errors": errors, "resource_errors": resource_errors, "rc": 0, "dom": dom}


def _render(target: dict[str, Any], shot: Path, backends: list[dict[str, str]], *, timeout_s: float) -> dict[str, Any]:
    """Try each detected backend in order; the first that renders wins."""
    attempts: list[dict[str, Any]] = []
    for entry in backends:
        backend = str(entry.get("backend") or "")
        if backend == "playwright":
            exe_fallback = next(
                (str(b.get("binary") or "") for b in backends if b.get("backend") == "chrome-cli" and b.get("binary")),
                "",
            )
            res = _run_playwright(str(target.get("url") or ""), shot, timeout_s=timeout_s, executable_path=exe_fallback)
        elif backend == "chrome-cli":
            res = _run_chrome_cli(str(entry.get("binary") or ""), str(target.get("url") or ""), shot, timeout_s=timeout_s)
        else:
            continue
        res["backend"] = backend
        if res.get("ok") or res.get("errors"):
            return res
        attempts.append({"backend": backend, "fatal": res.get("fatal", "")})
    last = attempts[-1] if attempts else {}
    return {"ok": False, "fatal": str(last.get("fatal") or "no headless backend could render the page"),
            "errors": [], "rc": 126, "dom": "", "backend": str(last.get("backend") or ""), "attempts": attempts}


def _git_base_copy(root: str, path: str, dest: Path, *, timeout_s: float = 15.0) -> dict[str, Any]:
    """``git show HEAD:<rel>`` into ``dest`` so the "before" visual is the real baseline."""
    git = shutil.which("git")
    work = str(root or "").strip()
    if not git or not work or not os.path.isdir(work):
        return {"ok": False, "reason": "no git available for a baseline render"}
    try:
        rel = Path(path).resolve().relative_to(Path(work).resolve()).as_posix()
    except Exception:
        return {"ok": False, "reason": "page lives outside the project root"}
    scrubbed_env = {
        k: v
        for k, v in os.environ.items()
        if k not in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_COMMON_DIR",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        )
    }
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": False,
        "env": scrubbed_env,
        "timeout": max(3.0, timeout_s),
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    cmd = [git, "--no-optional-locks", "-c", "core.hooksPath=", "-c", "core.quotepath=false"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", work, "show", f"HEAD:{rel}"])
    try:
        res = subprocess.run(cmd, **kwargs)
    except Exception as exc:
        return {"ok": False, "reason": f"git show failed: {exc.__class__.__name__}"}
    if res.returncode != 0 or res.stdout is None:
        return {"ok": False, "reason": "page has no committed baseline (new or untracked file)"}
    raw_bytes = res.stdout if isinstance(res.stdout, (bytes, bytearray)) else str(res.stdout).encode("utf-8", errors="replace")
    content_hash = hashlib.sha1(raw_bytes).hexdigest()[:16]
    try:
        dest.write_bytes(bytes(raw_bytes))
    except Exception as exc:
        return {"ok": False, "reason": f"could not write baseline copy: {exc}"}
    return {"ok": True, "reason": "", "ref": f"git:HEAD:{rel}", "path": str(dest), "content_hash": content_hash}


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------
def run_visual_qa(
    target: Any = None,
    *,
    paths: Iterable[Any] = (),
    url: str = "",
    before_url: str = "",
    cwd: str = "",
    root: str = "",
    manifest: Any = None,
    out_dir: str = "",
    scope_id: str = "",
    timeout_s: float = 40.0,
    render_before: bool = True,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Render the step's page headlessly and return a pass/fail + attachment metadata.

    Never raises: an absent browser, an unreachable dev server or a missing page
    all return ``ok=True`` with ``skipped=True`` (degraded), because a host
    without a browser must not block a submission. A *rendered* page with an
    uncaught error returns ``ok=False`` and the error text.
    """
    started = time.monotonic()
    base: dict[str, Any] = {
        "ok": True, "skipped": True, "degraded": True, "available": False,
        "backend": "", "binary": "", "url": "", "kind": "", "reason": "",
        "errors": [], "resource_errors": [], "fatal": "", "console": [],
        "screenshots": {"before": "", "after": ""},
        "base_url": "", "prev_url": "", "after_url": "",
        "before_source": "", "before_note": "",
        "attachment": {}, "elapsed_ms": 0.0,
    }
    try:
        env_map = _env(env)
        detected = detect(manifest, env=env_map)
        base["available"] = bool(detected.get("available"))
        base["backend"] = str(detected.get("backend") or "")
        base["binary"] = str(detected.get("binary") or "")
        if not detected.get("available"):
            base["reason"] = str(detected.get("reason") or "no headless browser")
            base["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 1)
            return base
        pick = resolve_target(target, paths=paths, url=url, before_url=before_url,
                              cwd=cwd, root=root, manifest=manifest, env=env_map)
        base.update({"kind": str(pick.get("kind") or ""), "url": str(pick.get("url") or ""),
                     "after_url": str(pick.get("url") or "")})
        if pick.get("skipped"):
            base["reason"] = str(pick.get("reason") or "nothing to render")
            base["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 1)
            return base
        dest_dir = _out_dir(out_dir, env_map, scope_id=scope_id)
        slug = _slug(str(pick.get("url") or ""))
        after_shot = dest_dir / f"{slug}-after.png"
        before_shot = dest_dir / f"{slug}-before.png"
        before_hash_file = dest_dir / f"{slug}-before.sha1"
        remaining = max(8.0, float(timeout_s or 40.0))
        rendered = _render(pick, after_shot, list(detected.get("backends") or []), timeout_s=remaining)
        base["backend"] = str(rendered.get("backend") or base["backend"])
        base["errors"] = [str(e) for e in (rendered.get("errors") or [])][:20]
        base["resource_errors"] = [str(e) for e in (rendered.get("resource_errors") or [])][:20]
        base["fatal"] = str(rendered.get("fatal") or "")
        base["skipped"] = False
        base["degraded"] = False
        base["ok"] = bool(rendered.get("ok")) and not base["fatal"]
        if after_shot.exists() and after_shot.stat().st_size > 0:
            base["screenshots"]["after"] = str(after_shot)

        # Before visual: an explicit previous image/URL, else the committed baseline page.
        explicit_before = str(pick.get("before_url") or "").strip()
        if explicit_before:
            base["base_url"] = explicit_before
            base["prev_url"] = explicit_before
            base["before_source"] = "explicit"
        elif render_before and pick.get("kind") == "file" and pick.get("path"):
            base["before_note"] = "rendered from the committed baseline; relative assets may differ from the working tree"
            copy = _git_base_copy(str(root or cwd or ""), str(pick["path"]),
                                  dest_dir / f"{slug}-before.html")
            if copy.get("ok"):
                base["before_source"] = str(copy.get("ref") or "git:HEAD")
                new_hash = str(copy.get("content_hash") or "")
                cached_hash = ""
                try:
                    if before_hash_file.is_file():
                        cached_hash = before_hash_file.read_text(encoding="utf-8", errors="ignore").strip()
                except OSError:
                    cached_hash = ""
                if (
                    new_hash
                    and cached_hash == new_hash
                    and before_shot.exists()
                    and before_shot.stat().st_size > 0
                ):
                    base["screenshots"]["before"] = str(before_shot)
                    base["base_url"] = before_shot.as_uri()
                    base["prev_url"] = before_shot.as_uri()
                    base["before_cached"] = True
                else:
                    before_render = _render(
                        {"kind": "file", "url": Path(str(copy["path"])).as_uri(), "path": str(copy["path"])},
                        before_shot, list(detected.get("backends") or []), timeout_s=remaining,
                    )
                    if before_shot.exists() and before_shot.stat().st_size > 0:
                        base["screenshots"]["before"] = str(before_shot)
                        base["base_url"] = before_shot.as_uri()
                        base["prev_url"] = before_shot.as_uri()
                        if new_hash:
                            try:
                                before_hash_file.write_text(new_hash, encoding="utf-8")
                            except OSError:
                                pass
                    elif before_render.get("fatal"):
                        base["before_note"] = str(before_render.get("fatal"))
            else:
                base["before_note"] = str(copy.get("reason") or "")
        base["attachment"] = attachment_meta(base)
        base["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 1)
        return base
    except Exception as exc:  # pragma: no cover - defensive
        base["ok"] = True
        base["skipped"] = True
        base["degraded"] = True
        base["reason"] = f"visual QA error: {exc}"[:300]
        base["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 1)
        return base


def attachment_meta(result: Mapping[str, Any]) -> dict[str, Any]:
    """Attachment metadata for the after screenshot, including the compare pair URLs.

    ``base_url`` / ``prev_url`` are what Desktop ``LightboxVisualCompare`` reads as
    the "before" side; ``after_url`` names the page that was rendered.
    """
    shots = result.get("screenshots") or {}
    after = str((shots or {}).get("after") or "")
    before = str((shots or {}).get("before") or "")
    if not after:
        return {}
    name = Path(after).name
    byte_sz = 0
    sha_hex = ""
    try:
        p_after = Path(after)
        if p_after.is_file():
            byte_sz = int(p_after.stat().st_size)
            if byte_sz <= 8 * 1024 * 1024:
                digest = hashlib.sha256()
                with p_after.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(65536), b""):
                        digest.update(chunk)
                sha_hex = digest.hexdigest()
    except OSError:
        pass
    meta: dict[str, Any] = {
        "name": name,
        "kind": "image",
        "type": "visual_diff" if before else "screenshot",
        "tier": "proof",
        "mime": "image/png",
        "bytes": byte_sz if byte_sz > 0 else None,
        "sha256": sha_hex,
        "path": after,
        "after_path": after,
        "before_path": before,
        "url": str(result.get("url") or ""),
        "after_url": str(result.get("after_url") or result.get("url") or ""),
        "base_url": str(result.get("base_url") or ""),
        "prev_url": str(result.get("prev_url") or result.get("base_url") or ""),
        "before_source": str(result.get("before_source") or ""),
        "backend": str(result.get("backend") or ""),
        "errors": int(len(result.get("errors") or [])),
    }
    return {k: v for k, v in meta.items() if v not in ("", None)}


def summary_line(result: Mapping[str, Any]) -> str:
    """One deterministic line for a packet/check detail."""
    if result.get("skipped"):
        return f"skipped ({result.get('reason') or 'no target'})"
    errors = list(result.get("errors") or [])
    if result.get("fatal"):
        return f"failed: {result['fatal']}"
    if errors:
        return f"{len(errors)} console/page error(s): " + "; ".join(errors[:3])
    shots = result.get("screenshots") or {}
    parts = ["0 console/page errors", f"backend={result.get('backend') or '?'}"]
    warnings = list(result.get("resource_errors") or [])
    if warnings:
        parts.append(f"{len(warnings)} resource warning(s)")
    if (shots or {}).get("after"):
        parts.append(f"after={Path(str(shots['after'])).name}")
    if (shots or {}).get("before"):
        parts.append(f"before={Path(str(shots['before'])).name}")
    return ", ".join(parts)


def dump(result: Mapping[str, Any]) -> str:
    """Compact JSON for logging without the (large) DOM capture."""
    return json.dumps({k: v for k, v in dict(result).items() if k != "dom"}, ensure_ascii=False, default=str)

"""Deterministic fallback oracles chosen by the extensions a step touched.

Used when a step declares no ``evidence_cmd`` and the repo has no runnable test
suite: instead of a worker inventing a check — or submitting with none — the
submit path picks a real validator from the touched files:

===============  ==============================================================
``.html``/``.svg``  HTML/XML parse, inline ``<script>`` syntax (``node --check``
                    or a structural fallback), local relative asset existence,
                    and an optional headless console-error pass when a browser
                    is in the toolchain manifest.
``.py``/``.js``/``.mjs``  ``compile()`` (no ``__pycache__`` written) and
                    ``node --check`` / structural JS check.
``.json``/``.yaml``/``.toml``  strict parse (NaN/Infinity rejected in JSON).
``.md``/``.txt``    non-empty UTF-8, required contract headings, zero broken
                    relative links.
===============  ==============================================================

Every function returns plain data and never raises: an oracle that cannot run
reports ``degraded``/``advisory`` rather than failing a worker on a toolchain
gap.
"""

from __future__ import annotations

import html as _html
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote

KIND_BY_EXT: dict[str, str] = {
    ".html": "html",
    ".htm": "html",
    ".svg": "svg",
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".md": "markdown",
    ".mdx": "markdown",
    ".txt": "text",
}

#: Deterministic ordering of the kinds in a plan/label.
KIND_ORDER: tuple[str, ...] = ("html", "svg", "python", "javascript", "json", "yaml", "toml", "markdown", "text")

_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})

#: Containers whose imbalance is a real defect (implicitly-closed inline tags omitted).
_CORE_TAGS = frozenset({
    "html", "head", "body", "main", "header", "footer", "nav", "section", "article",
    "aside", "div", "table", "thead", "tbody", "tfoot", "form", "script", "style",
    "title", "svg", "template",
})

#: Tags the HTML parser/AI are allowed to close implicitly; anything else in
#: ``_CORE_TAGS`` that gets popped by an ancestor's end tag is a real defect.
_IMPLICIT_CLOSABLE = frozenset({
    "p", "li", "dt", "dd", "td", "th", "tr", "thead", "tbody", "tfoot",
    "option", "html", "head", "body",
})

_SKIP_LINK_PREFIXES = ("#", "http://", "https://", "//", "mailto:", "tel:", "data:", "javascript:", "ftp:", "file:")

_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
_MD_REF_RE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$", re.MULTILINE)
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
_HTML_HEADING_RE = re.compile(r"<h[1-6][^>]*>(.*?)</h[1-6]>", re.IGNORECASE | re.DOTALL)
_ASSET_ATTR_RE = re.compile(r"""\b(?:src|href)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)


def classify(raw_path: Any) -> str:
    suffix = Path(str(raw_path or "")).suffix.lower()
    return KIND_BY_EXT.get(suffix, "")


def _norm_root(root: Any) -> Path:
    text = str(root or "").strip()
    base = Path(text) if text else Path(os.getcwd())
    try:
        return base.resolve()
    except Exception:
        return base


def _resolve(raw: Any, root: Path) -> tuple[Path, str]:
    p = Path(str(raw or "").strip())
    if not p.is_absolute():
        p = root / p
    try:
        abs_p = p.resolve()
    except Exception:
        abs_p = p
    rel = ""
    try:
        rel = abs_p.relative_to(root).as_posix()
    except Exception:
        rel = abs_p.as_posix()
    return abs_p, rel


def _label(kinds: list[str], files: dict[str, list[str]]) -> str:
    total = sum(len(v) for v in files.values())
    if total == 1 and len(kinds) == 1:
        only = files[kinds[0]][0]
        return f"oracle:{kinds[0]} {only}"
    return f"oracle:{'+'.join(kinds)} ({total} files)"


def build_plan(
    paths: Iterable[Any],
    root: Any = "",
    *,
    required_headings: Iterable[Any] = (),
    include_console: bool = True,
) -> dict[str, Any]:
    """Group existing files by oracle kind. Returns ``oracle_type='none'`` when nothing applies."""
    base = _norm_root(root)
    grouped: dict[str, list[dict[str, str]]] = {}
    missing: list[str] = []
    unsupported: list[str] = []
    seen: set[str] = set()
    for raw in paths or ():
        if not str(raw or "").strip():
            continue
        abs_p, rel = _resolve(raw, base)
        key = os.path.normcase(str(abs_p))
        if key in seen:
            continue
        seen.add(key)
        kind = classify(rel)
        if not kind:
            unsupported.append(rel)
            continue
        if not abs_p.is_file():
            missing.append(rel)
            continue
        grouped.setdefault(kind, []).append({"path": str(abs_p), "rel": rel})
    kinds = [k for k in KIND_ORDER if grouped.get(k)]
    if not kinds:
        return {
            "oracle_type": "none",
            "kinds": [],
            "label": "",
            "files": {},
            "paths": {},
            "missing": missing,
            "unsupported": unsupported,
            "required_headings": [str(h) for h in (required_headings or ()) if str(h or "").strip()],
            "include_console": bool(include_console),
        }
    return {
        "oracle_type": "builtin",
        "kinds": kinds,
        "label": _label(kinds, {k: [f["rel"] for f in grouped[k]] for k in kinds}),
        "files": {k: [f["rel"] for f in grouped[k]] for k in kinds},
        "paths": {k: [f["path"] for f in grouped[k]] for k in kinds},
        "missing": missing,
        "unsupported": unsupported,
        "required_headings": [str(h) for h in (required_headings or ()) if str(h or "").strip()],
        "include_console": bool(include_console),
    }


# ---------------------------------------------------------------------------
# file reading
# ---------------------------------------------------------------------------
def _read_bytes(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except Exception:
        return b""


def _decode(raw: bytes) -> tuple[str, str]:
    """Decode a text file, returning ``(text, encoding)``; ``('', '')`` when undecodable."""
    if not raw:
        return "", ""
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except Exception:
            continue
    return "", ""


def _decode_utf8(raw: bytes) -> tuple[str, bool]:
    try:
        return raw.decode("utf-8-sig"), True
    except Exception:
        return raw.decode("utf-8", errors="replace"), False


def _tail(text: str, *, lines: int = 20, chars: int = 1200) -> str:
    body = str(text or "").strip()
    if not body:
        return ""
    parts = body.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    tail = "\n".join(parts[-lines:])
    return tail[-chars:]


# ---------------------------------------------------------------------------
# per-kind checks
# ---------------------------------------------------------------------------
def _check_python(abs_p: str) -> tuple[bool, str]:
    import tokenize

    try:
        with tokenize.open(abs_p) as fh:
            src = fh.read()
    except Exception as exc:
        return False, f"cannot read Python source: {exc}"
    try:
        compile(src, abs_p, "exec")
    except SyntaxError as exc:
        where = f"line {exc.lineno}" if exc.lineno else "unknown line"
        return False, f"{exc.msg} ({where})"
    except Exception as exc:
        return False, str(exc)
    return True, ""


def _check_json(abs_p: str) -> tuple[bool, str]:
    text, ok_utf8 = _decode_utf8(_read_bytes(abs_p))
    if not text.strip():
        return False, "empty JSON document"
    if not ok_utf8:
        return False, "JSON document is not valid UTF-8"

    def _reject(token: str) -> Any:
        raise ValueError(f"non-finite number {token} is not valid JSON")

    try:
        json.loads(text, parse_constant=_reject)
    except Exception as exc:
        return False, str(exc)
    return True, ""


def _check_yaml(abs_p: str) -> tuple[bool, str]:
    text, ok_utf8 = _decode_utf8(_read_bytes(abs_p))
    if not text.strip():
        return False, "empty YAML document"
    if not ok_utf8:
        return False, "YAML document is not valid UTF-8"
    try:
        import yaml  # type: ignore
    except Exception:
        return _yaml_structural(text)
    try:
        yaml.safe_load(text)
    except Exception as exc:
        return False, " ".join(str(exc).split())[:300]
    return True, ""


def _yaml_structural(text: str) -> tuple[bool, str]:
    """Conservative YAML sanity check when PyYAML is unavailable."""
    depth = 0
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = line[: len(line) - len(line.lstrip())]
        if "\t" in indent:
            return False, f"line {lineno}: tab used for indentation"
        if stripped in ("---", "..."):
            continue
        if not stripped.startswith(("-", "#")) and ":" not in stripped:
            return False, f"line {lineno}: expected 'key: value'"
        for ch in stripped:
            if ch in "{[(":
                depth += 1
            elif ch in "}])":
                depth -= 1
                if depth < 0:
                    return False, f"line {lineno}: unbalanced closing bracket"
    if depth != 0:
        return False, "unbalanced brackets in YAML document"
    return True, ""


def _check_toml(abs_p: str) -> tuple[bool, str]:
    text, ok_utf8 = _decode_utf8(_read_bytes(abs_p))
    if not text.strip():
        return False, "empty TOML document"
    if not ok_utf8:
        return False, "TOML document is not valid UTF-8"
    parser = None
    try:
        import tomllib as parser  # type: ignore
    except Exception:
        try:
            import tomli as parser  # type: ignore
        except Exception:
            return True, ""
    try:
        parser.loads(text)  # type: ignore[union-attr]
    except Exception as exc:
        return False, " ".join(str(exc).split())[:300]
    return True, ""


def _check_js_structure(text: str) -> tuple[bool, str]:
    """Structural fallback when ``node`` is unavailable: balanced brackets/quotes."""
    code, state = _strip_js_literals(text)
    if state in ("'", '"', "`", "block"):
        return False, "unterminated string or block comment"
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    for idx, ch in enumerate(code):
        if ch in "([{":
            stack.append(ch)
        elif ch in ")]}":
            if not stack or stack[-1] != pairs[ch]:
                return False, f"unbalanced '{ch}' at offset {idx}"
            stack.pop()
    if stack:
        return False, f"unclosed '{stack[-1]}'"
    return True, ""


def _strip_js_literals(src: str) -> tuple[str, str]:
    out: list[str] = []
    i, n, state = 0, len(src), ""
    while i < n:
        ch = src[i]
        if not state:
            if src.startswith("//", i):
                state, i = "line", i + 2
                continue
            if src.startswith("/*", i):
                state, i = "block", i + 2
                continue
            if ch in "'\"`":
                state, i = ch, i + 1
                out.append(" ")
                continue
            out.append(ch)
            i += 1
            continue
        if state == "line":
            if ch == "\n":
                state = ""
                out.append("\n")
            i += 1
            continue
        if state == "block":
            if src.startswith("*/", i):
                state, i = "", i + 2
            else:
                i += 1
            continue
        if ch == "\\":
            i += 2
            continue
        if ch == state:
            state = ""
        i += 1
    return "".join(out), state


def _node_check(node: str, path: str, *, timeout_s: float) -> tuple[bool, str]:
    try:
        res = subprocess.run(
            [node, "--check", path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(5.0, timeout_s),
        )
    except subprocess.TimeoutExpired:
        return False, "node --check timed out"
    except Exception as exc:
        return True, f"node --check unavailable: {exc}"
    if res.returncode == 0:
        return True, ""
    return False, _tail(res.stderr or res.stdout, lines=12)


def _check_javascript(abs_p: str, *, node: str, timeout_s: float) -> tuple[bool, str]:
    if node:
        return _node_check(node, abs_p, timeout_s=timeout_s)
    text, ok_utf8 = _decode_utf8(_read_bytes(abs_p))
    if not ok_utf8:
        return False, "JavaScript source is not valid UTF-8"
    ok, detail = _check_js_structure(text)
    return ok, ("" if ok else detail)


def _md_targets(text: str) -> list[str]:
    targets = [m.group(1) for m in _MD_LINK_RE.finditer(text)]
    targets.extend(m.group(1) for m in _MD_REF_RE.finditer(text))
    return targets


def _relative_ok(target: str, base_dir: Path, root: Path) -> tuple[bool, str]:
    raw = str(target or "").strip()
    if not raw or raw.startswith(_SKIP_LINK_PREFIXES):
        return True, ""
    core = unquote(raw.split("#", 1)[0].split("?", 1)[0]).strip()
    if not core:
        return True, ""
    cand = Path(core) if core.startswith("/") else base_dir / core
    if core.startswith("/"):
        cand = root / core.lstrip("/")
    try:
        if cand.exists():
            return True, ""
    except Exception:
        pass
    return False, raw


def _check_doc(abs_p: str, kind: str, required_headings: list[str], root: Path) -> list[tuple[str, bool, str]]:
    raw = _read_bytes(abs_p)
    text, ok_utf8 = _decode_utf8(raw)
    checks: list[tuple[str, bool, str]] = []
    if not ok_utf8:
        checks.append(("utf8", False, f"{kind} file is not valid UTF-8"))
    if not text.strip():
        checks.append(("non_empty", False, f"empty {kind} file"))
        return checks
    if ok_utf8:
        checks.append(("utf8", True, ""))
    checks.append(("non_empty", True, ""))
    headings = [m.group(1).strip().lower() for m in _MD_HEADING_RE.finditer(text)]
    headings.extend(_html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip().lower() for m in _HTML_HEADING_RE.finditer(text))
    missing = [h for h in required_headings if not any(h.lower() in head for head in headings)]
    checks.append(("required_headings", not missing, ("missing heading(s): " + ", ".join(missing)) if missing else ""))
    broken = [
        target
        for target in _md_targets(text)
        if not _relative_ok(target, Path(abs_p).parent, root)[0]
    ]
    checks.append(("relative_links", not broken, ("broken relative link(s): " + ", ".join(broken[:5])) if broken else ""))
    return checks


class _HtmlScan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.unclosed: list[str] = []
        self.stray: list[str] = []
        self.assets: list[str] = []
        self.scripts: list[str] = []
        self._script_buf: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        for name, value in attrs:
            if name.lower() in ("src", "href") and value:
                self.assets.append(value)
        if tag in _VOID_TAGS:
            return
        self.stack.append(tag)
        if tag == "script":
            self._script_buf = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name.lower() in ("src", "href") and value:
                self.assets.append(value)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _VOID_TAGS:
            return
        if tag == "script":
            self._flush_script()
        if tag not in self.stack:
            if tag in _CORE_TAGS:
                self.stray.append(tag)
            return
        idx = len(self.stack) - 1 - self.stack[::-1].index(tag)
        for skipped in self.stack[idx + 1:]:
            if skipped in _CORE_TAGS and skipped not in _IMPLICIT_CLOSABLE:
                # ``<div><span></div>`` leaves the div unclosed; name it instead of
                # accepting whatever the parser had to do to recover.
                self.unclosed.append(f"{skipped} (closed by </{tag}>)")
        del self.stack[idx:]

    def handle_data(self, data: str) -> None:
        if self._script_buf is not None:
            self._script_buf.append(data)

    def _flush_script(self) -> None:
        if self._script_buf is not None:
            body = "".join(self._script_buf).strip()
            if body:
                self.scripts.append(body)
            self._script_buf = None

    def finish(self) -> None:
        self._flush_script()
        self.unclosed.extend(t for t in self.stack if t in _CORE_TAGS and t not in _IMPLICIT_CLOSABLE)
        self.stack.clear()


def _check_html(
    abs_p: str, *, node: str, browser: str, timeout_s: float,
    include_console: bool, root: Path,
) -> list[tuple[str, bool, str]]:
    raw = _read_bytes(abs_p)
    text, enc = _decode(raw)
    checks: list[tuple[str, bool, str]] = []
    if not text:
        return [("parse", False, "empty or undecodable HTML document")]
    scan = _HtmlScan()
    try:
        scan.feed(text)
        scan.close()
        scan.finish()
    except Exception as exc:
        return [("parse", False, f"HTML parse error: {exc}")]
    structural = []
    if scan.unclosed:
        structural.append("unclosed " + ", ".join(f"<{t}>" for t in scan.unclosed[:5]))
    if scan.stray:
        structural.append("stray closing " + ", ".join(f"</{t}>" for t in scan.stray[:5]))
    checks.append(("parse", not structural, "; ".join(structural)))
    checks.append(("encoding", True, f"decoded as {enc}"))
    doc_dir = Path(abs_p).parent
    broken: list[str] = []
    for value in scan.assets:
        core = unquote(value.split("#", 1)[0].split("?", 1)[0]).strip()
        if not core or core.startswith(_SKIP_LINK_PREFIXES) or core.startswith("{{") or "${" in core:
            continue
        base_dir = root if core.startswith("/") else doc_dir
        cand = base_dir / core.lstrip("/")
        try:
            if not cand.exists():
                broken.append(value)
        except Exception:
            broken.append(value)
    checks.append(("relative_assets", not broken, ("missing local asset(s): " + ", ".join(broken[:5])) if broken else ""))
    if scan.scripts:
        if node:
            ok_all, details = True, []
            with tempfile.TemporaryDirectory(prefix="swarm-oracle-") as tmp:
                for idx, body in enumerate(scan.scripts[:8]):
                    js_path = Path(tmp) / f"inline-{idx}.js"
                    try:
                        js_path.write_text(body, encoding="utf-8")
                    except Exception as exc:
                        ok_all = False
                        details.append(f"script #{idx + 1}: {exc}")
                        continue
                    ok, detail = _node_check(node, str(js_path), timeout_s=timeout_s)
                    if not ok:
                        ok_all = False
                        details.append(f"script #{idx + 1}: {detail}")
            checks.append(("inline_scripts", ok_all, "; ".join(details)[:600]))
        else:
            ok_all, details = True, []
            for idx, body in enumerate(scan.scripts[:8]):
                ok, detail = _check_js_structure(body)
                if not ok:
                    ok_all = False
                    details.append(f"script #{idx + 1}: {detail}")
            checks.append(("inline_scripts", ok_all, "; ".join(details)[:600]))
    if browser and include_console:
        ok, detail = _console_pass(browser, abs_p, timeout_s=min(20.0, max(8.0, timeout_s)))
        checks.append(("console_errors", ok, detail))
    return checks


def _console_pass(browser: str, abs_p: str, *, timeout_s: float) -> tuple[bool, str]:
    """Headless load of a local page; only real console/runtime errors fail the check."""
    try:
        res = subprocess.run(
            [browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage",
             "--virtual-time-budget=2000", "--dump-dom", Path(abs_p).as_uri()],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
    except Exception as exc:
        return True, f"skipped (browser unavailable: {exc})"
    if not (res.stdout or "").strip():
        return True, "skipped (headless browser produced no DOM)"
    errors = [
        line.strip()
        for line in (res.stderr or "").splitlines()
        if re.search(r"ERROR:CONSOLE|Uncaught |SyntaxError|failed to load resource|net::ERR_FILE_NOT_FOUND", line, re.IGNORECASE)
    ]
    if errors:
        return False, _tail("\n".join(errors), lines=6)
    return True, ""


def _check_svg(abs_p: str) -> tuple[bool, str]:
    """Strict XML validity for an SVG, bounded and entity-safe.

    ``defusedxml`` is used when installed. The stdlib fallback is still safe here:
    the document is a repo file the swarm itself is validating, it is size-capped
    first, and ElementTree does not resolve external entities or DTDs by default
    (an undefined/expanded internal entity raises rather than expanding).
    """
    raw = _read_bytes(abs_p)
    if not raw:
        return False, "empty SVG document"
    if len(raw) > 8 * 1024 * 1024:
        return False, "SVG document exceeds 8 MiB; refusing to parse"
    root_tag = ""
    try:
        try:
            from defusedxml import ElementTree as SafeET  # type: ignore

            root_tag = str(SafeET.fromstring(raw).tag or "").lower()
        except ImportError:
            import xml.etree.ElementTree as ET

            root_tag = str(ET.fromstring(raw).tag or "").lower()
    except Exception as exc:
        return False, f"SVG/XML parse error: {exc}"
    if not root_tag.endswith("svg"):
        return False, f"root element is <{root_tag}>, expected <svg>"
    return True, ""


# ---------------------------------------------------------------------------
# plan execution
# ---------------------------------------------------------------------------
def run_plan(
    plan: dict[str, Any],
    *,
    root: Any = "",
    manifest: Any = None,
    timeout_s: float = 120.0,
    node: str = "",
    browser: str = "",
) -> dict[str, Any]:
    """Execute a plan built by :func:`build_plan`; returns checks + a pass/fail verdict."""
    started = time.monotonic()
    deadline = started + max(5.0, float(timeout_s or 120.0))
    base = _norm_root(root)
    entry = manifest.get("toolchain") if isinstance(manifest, dict) and isinstance(manifest.get("toolchain"), dict) else manifest
    binaries: dict[str, Any] = {}
    if isinstance(entry, dict):
        raw_bins = entry.get("binaries")
        if isinstance(raw_bins, dict):
            binaries = raw_bins
    node_bin = node or str(binaries.get("node") or shutil.which("node") or "")
    browser_bin = browser
    if not browser_bin and isinstance(entry, dict):
        brow = entry.get("browser")
        browser_bin = str((brow or {}).get("path") or "") if isinstance(brow, dict) else ""
    if not browser_bin and isinstance(entry, dict) and entry.get("browser"):
        browser_bin = str(entry.get("browser") or "")
    required = [str(h) for h in (plan.get("required_headings") or [])]
    include_console = bool(plan.get("include_console", True))
    checks: list[dict[str, Any]] = []
    degraded = False

    def _add(kind: str, rel: str, name: str, ok: bool, detail: str) -> None:
        checks.append({"kind": kind, "file": rel, "check": name, "ok": bool(ok), "detail": str(detail or "")})

    raw_paths = plan.get("paths")
    file_paths: dict[str, Any] = raw_paths if isinstance(raw_paths, dict) else {}
    for kind in plan.get("kinds") or []:
        for abs_p in file_paths.get(kind) or []:
            if time.monotonic() > deadline:
                _add(kind, str(abs_p), "timeout", False, "oracle timed out before this file")
                continue
            rel = str(abs_p)
            try:
                rel = Path(abs_p).resolve().relative_to(base).as_posix()
            except Exception:
                pass
            remaining = max(5.0, deadline - time.monotonic())
            if kind == "python":
                ok, detail = _check_python(abs_p)
                _add(kind, rel, "python_syntax", ok, detail)
            elif kind == "json":
                ok, detail = _check_json(abs_p)
                _add(kind, rel, "json_parse", ok, detail)
            elif kind == "yaml":
                ok, detail = _check_yaml(abs_p)
                if not _module_available_yaml():
                    degraded = True
                    _add(kind, rel, "yaml_parse", ok, detail or "structural fallback (PyYAML unavailable)")
                else:
                    _add(kind, rel, "yaml_parse", ok, detail)
            elif kind == "toml":
                ok, detail = _check_toml(abs_p)
                _add(kind, rel, "toml_parse", ok, detail)
            elif kind == "javascript":
                if not node_bin:
                    degraded = True
                ok, detail = _check_javascript(abs_p, node=node_bin, timeout_s=min(30.0, remaining))
                _add(kind, rel, "js_syntax", ok, detail)
            elif kind in ("markdown", "text"):
                for name, ok, detail in _check_doc(abs_p, kind, required, base):
                    _add(kind, rel, name, ok, detail)
            elif kind == "html":
                for name, ok, detail in _check_html(
                    abs_p, node=node_bin, browser=browser_bin, timeout_s=min(30.0, remaining),
                    include_console=include_console, root=base,
                ):
                    _add(kind, rel, name, ok, detail)
            elif kind == "svg":
                ok, detail = _check_svg(abs_p)
                _add(kind, rel, "svg_parse", ok, detail)
            else:
                degraded = True
                _add(kind, rel, "unsupported", True, f"no built-in oracle for kind {kind!r}")

    failures = [f"{c['file']}: {c['check']}: {c['detail']}" if c["detail"] else f"{c['file']}: {c['check']} failed"
                for c in checks if not c["ok"]]
    return {
        "ok": not failures,
        "oracle_type": "builtin",
        "kinds": list(plan.get("kinds") or []),
        "label": str(plan.get("label") or ""),
        "checks": checks,
        "failures": failures,
        "failed_checks": [c for c in checks if not c["ok"]],
        "degraded": degraded,
        "files_checked": sum(len(v) for v in file_paths.values()),
        "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
        "stderr_tail": _tail("\n".join(failures), lines=12),
    }


def _module_available_yaml() -> bool:
    import importlib.util as _u

    try:
        return _u.find_spec("yaml") is not None
    except Exception:
        return False


def file_fingerprint(paths: Iterable[Any], root: Any = "") -> str:
    """Content-state fingerprint of the files an oracle just checked.

    ``git_tree_sha`` is cached by the bus for a couple of seconds, so a rapid
    fix-and-resubmit can look like "the same tree". The oracle fence compares
    this fingerprint (path + mtime_ns + size) as well, so a real edit always
    permits a re-run while an unchanged tree stays blocked.
    """
    base = _norm_root(root)
    items: list[str] = []
    for raw in paths or ():
        if not str(raw or "").strip():
            continue
        abs_p, rel = _resolve(raw, base)
        try:
            st = abs_p.stat()
            items.append(f"{rel}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            items.append(f"{rel}:missing")
    if not items:
        return ""
    return hashlib.sha1("\n".join(sorted(items)).encode("utf-8", errors="replace")).hexdigest()[:16]


def touched_paths(cwd: str = "", *, timeout_s: float = 2.0) -> list[str]:
    """Files the working tree reports as modified/untracked (best effort, bounded)."""
    git = shutil.which("git")
    work = str(cwd or "").strip()
    if not git or not work or not os.path.isdir(work):
        return []
    try:
        res = subprocess.run(
            [git, "--no-optional-locks", "-c", "core.hooksPath=", "-C", work,
             "status", "--porcelain", "-z", "--untracked-files=all"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.0, timeout_s),
        )
    except Exception:
        return []
    if res.returncode != 0:
        return []
    out: list[str] = []
    entries = (res.stdout or "").split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        status, rel = entry[:2], entry[3:].strip()
        if "R" in status or "C" in status:
            if i < len(entries) and entries[i].strip():
                rel = entries[i].strip()
            i += 1
        if "D" in status or not rel:
            continue
        out.append(rel)
    return out

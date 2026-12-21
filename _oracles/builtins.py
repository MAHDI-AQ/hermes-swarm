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
import sys
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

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
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".docx": "docx",
    ".pptx": "pptx",
    ".csv": "csv",
}

#: Deterministic ordering of the kinds in a plan/label.
KIND_ORDER: tuple[str, ...] = (
    "html", "svg", "python", "javascript", "json", "yaml", "toml", "markdown", "text",
    "xlsx", "docx", "pptx", "csv",
)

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
    domain_pack: str = "",
    pack_checks: Iterable[Any] = (),
    visual: dict[str, Any] | None = None,
    posture: str = "",
    task: str = "",
    spans: Iterable[Any] = (),
    doc_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Group existing files by oracle kind. Returns ``oracle_type='none'`` when nothing applies.

    ``domain_pack``/``pack_checks``/``visual`` are carried through for callers that
    already know the step's DomainPack (the submit path resolves it from the scope's
    ``oracle_manifest_json`` inside :func:`run_plan`, which is the authoritative read).

    ``posture``/``task``/``spans``/``doc_spec`` extend the plan for the Wave 28.11
    adaptive verification postures and executable document auditor.
    """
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
    rels = [f["rel"] for k in kinds for f in grouped[k]]
    posture_info = _plan_posture(task, rels, override=posture, project_root=str(base))
    extras = {
        "posture": posture_info.get("id", ""),
        "posture_source": posture_info.get("source", ""),
        "posture_requested": str(posture or ""),
        "posture_plan": posture_info,
        "task": str(task or ""),
        "spans": list(spans or ()),
        "doc_spec": dict(doc_spec) if isinstance(doc_spec, dict) else {},
    }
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
            "domain_pack": str(domain_pack or "").strip(),
            "pack_checks": [dict(c) if isinstance(c, dict) else {"id": str(c)} for c in (pack_checks or ())],
            "visual": dict(visual) if isinstance(visual, dict) else {},
            **extras,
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
        "domain_pack": str(domain_pack or "").strip(),
        "pack_checks": [dict(c) if isinstance(c, dict) else {"id": str(c)} for c in (pack_checks or ())],
        "visual": dict(visual) if isinstance(visual, dict) else {},
        **extras,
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
        _nc_kw: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": max(5.0, timeout_s),
        }
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            _nc_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        res = subprocess.run([node, "--check", path], **_nc_kw)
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
        max_inline = 32
        skipped_scripts = max(0, len(scan.scripts) - max_inline)
        if node:
            ok_all, details = True, []
            with tempfile.TemporaryDirectory(prefix="swarm-oracle-") as tmp:
                for idx, body in enumerate(scan.scripts[:max_inline]):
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
            if skipped_scripts:
                details.append(f"{skipped_scripts} extra inline script(s) skipped")
            checks.append(("inline_scripts", ok_all, "; ".join(details)[:600]))
        else:
            ok_all, details = True, []
            for idx, body in enumerate(scan.scripts[:max_inline]):
                ok, detail = _check_js_structure(body)
                if not ok:
                    ok_all = False
                    details.append(f"script #{idx + 1}: {detail}")
            if skipped_scripts:
                details.append(f"{skipped_scripts} extra inline script(s) skipped")
            checks.append(("inline_scripts", ok_all, "; ".join(details)[:600]))
    if browser and include_console:
        ok, detail = _console_pass(browser, abs_p, timeout_s=max(8.0, timeout_s))
        checks.append(("console_errors", ok, detail))
    return checks


def _console_pass(browser: str, abs_p: str, *, timeout_s: float) -> tuple[bool, str]:
    """Headless load of a local page; only real console/runtime errors fail the check."""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout_s,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        res = subprocess.run(
            [browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage",
             "--virtual-time-budget=2000", "--dump-dom", Path(abs_p).as_uri()],
            **kwargs,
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
# DomainPack knowledge oracles (PROJ-06)
# ---------------------------------------------------------------------------
#: Kinds whose documents a pack's knowledge oracle reads.
DOC_KINDS: tuple[str, ...] = ("markdown", "text")

#: Shipped default for ``require_visual_qa`` (mirrors ``_policies.CONFIG_DEFAULTS``).
CONFIG_VISUAL_QA_DEFAULT = True

MAX_DOC_BYTES = 2 * 1024 * 1024
MAX_DOC_FILES = 40

#: Reference-list section titles, lower-cased (English + Arabic).
_REF_HEADINGS = (
    "references", "bibliography", "sources", "works cited", "authorities",
    "citations", "المراجع", "المصادر",
)

_MD_FENCE_RE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
_CITE_NUM_RE = re.compile(r"\[(\d{1,3}(?:\s*[,–—\-]\s*\d{1,3})*)\]")
_FOOTNOTE_REF_RE = re.compile(r"\[\^[^\]\s]+\]")
_AUTHOR_YEAR_RE = re.compile(
    r"\((?:[A-Z][A-Za-z'’\-]+(?:\s+(?:et\s+al\.?|and|&)\s*(?:[A-Z][A-Za-z'’\-]+)?)?"
    r"(?:\s*(?:,|&|and)\s*[A-Z][A-Za-z'’\-]+)*),?\s+(?:19|20)\d{2}[a-z]?"
    r"(?:\s*[,;]\s*(?:19|20)\d{2}[a-z]?)*\)"
)
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b")
_ARXIV_RE = re.compile(r"\barXiv:\s?\d{4}\.\d{4,5}(?:v\d+)?\b", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"'`]+", re.IGNORECASE)
_ISBN_RE = re.compile(r"\bISBN(?:-1[03])?:?\s*[\dXx][\dXx\- ]{8,20}", re.IGNORECASE)
_LOCAL_PATH_RE = re.compile(r"(?<![\w/:.\\])(?:\.{1,2}/)?[\w.\-]+/[\w.\-]+\.(?:md|markdown|txt|pdf|html?|csv|json|ya?ml|toml|docx?|ipynb|bib|tex)\b")
_REF_ENTRY_RE = re.compile(r"^\s*(?:[-*+]\s+|\[\d{1,3}\]\s*|\d{1,3}[.)]\s+)")
_TOTAL_LABELS = frozenset({
    "total", "totals", "sum", "subtotal", "grand total", "overall", "all",
    "合计", "总计", "المجموع", "الإجمالي", "الاجمالي",
})
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")


def _sibling_module(name: str, fallback: str) -> Any:
    """Import a sibling plugin module lazily, tolerating the bare-file test harness.

    Tries this subpackage first (``_oracles.visual``) and then the plugin package
    (``domain_packs``, ``_policies.config``); the importer caches the result, so the
    second call is a ``sys.modules`` hit.
    """
    from importlib import import_module

    packages: list[str] = []
    if __package__:
        packages.append(__package__)
        if "." in __package__:
            packages.append(__package__.rsplit(".", 1)[0])
    for package in packages:
        try:
            return import_module(f".{name}", package=package)
        except Exception:
            continue
    return sys.modules.get(fallback)


def domain_pack_module() -> Any:
    """``domain_packs`` (the DomainPack manifests + ``oracle_specs``), or ``None``."""
    return _sibling_module("domain_packs", "swarm_domain_packs")


def _manifest_holders(manifest: Any) -> list[dict[str, Any]]:
    doc = manifest if isinstance(manifest, dict) else {}
    holders = [doc]
    nested = doc.get("oracle_manifest")
    if isinstance(nested, dict):
        holders.append(nested)
    return holders


def manifest_domain_pack(manifest: Any) -> str:
    """The DomainPack id persisted on the scope's ``oracle_manifest_json``."""
    for holder in _manifest_holders(manifest):
        for key in ("domain_pack", "domain", "pack_id"):
            value = holder.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def resolve_pack_specs(manifest: Any = None, plan: Any = None) -> tuple[str, list[dict[str, Any]]]:
    """``(pack_id, executable specs)`` for this run.

    Order: an explicit ``oracle_specs``/``pack_checks`` override in the scope manifest
    (or the plan) → the pack named by the scope manifest → nothing. Specs are always
    normalized by ``domain_packs.oracle_specs``, so an unknown id cannot run.
    """
    plan_doc = plan if isinstance(plan, dict) else {}
    override: Any = None
    for holder in _manifest_holders(manifest):
        for key in ("oracle_specs", "pack_checks", "oracle_checks"):
            if isinstance(holder.get(key), (list, tuple)) and len(holder[key]):
                override = holder[key]
                break
        if override is not None:
            break
    if override is None:
        plan_specs = plan_doc.get("pack_checks")
        if isinstance(plan_specs, (list, tuple)) and len(plan_specs):
            override = plan_specs
    pack_id = str(plan_doc.get("domain_pack") or "").strip() or manifest_domain_pack(manifest)
    dp = domain_pack_module()
    if dp is None:
        return pack_id, []
    if override is not None:
        try:
            return pack_id, list(dp.oracle_specs(override=override) or [])
        except Exception:
            return pack_id, []
    if not pack_id or not callable(getattr(dp, "get_domain_pack", None)):
        return pack_id, []
    try:
        pack = dp.get_domain_pack(pack_id) or {}
        return str((pack or {}).get("id") or pack_id), list(dp.oracle_specs(pack) or [])
    except Exception:
        return pack_id, []


def _doc_candidates_with_meta(file_paths: dict[str, Any], base: Path) -> tuple[list[dict[str, Any]], int]:
    """Readable document deliverables in the plan plus count of skipped oversized/capped docs."""
    docs: list[dict[str, Any]] = []
    skipped = 0
    for kind in DOC_KINDS:
        for abs_p in file_paths.get(kind) or []:
            if len(docs) >= MAX_DOC_FILES:
                skipped += 1
                continue
            path = Path(str(abs_p))
            try:
                if not path.is_file():
                    continue
                if path.stat().st_size > MAX_DOC_BYTES:
                    skipped += 1
                    continue
            except OSError:
                continue
            text = _decode_utf8(_read_bytes(str(path)))[0]
            if not text.strip():
                continue
            try:
                rel = path.resolve().relative_to(base).as_posix()
            except Exception:
                rel = path.as_posix()
            docs.append({"path": str(path), "rel": rel, "text": text, "kind": kind})
    return docs, skipped


def _doc_candidates(file_paths: dict[str, Any], base: Path) -> list[dict[str, Any]]:
    """Readable document deliverables in the plan (bounded)."""
    docs, _ = _doc_candidates_with_meta(file_paths, base)
    return docs


def _strip_fences(text: str) -> str:
    """Drop fenced code blocks so sample code never counts as a citation/table."""
    return _MD_FENCE_RE.sub("", text or "")


def _split_reference_section(text: str) -> tuple[str, str]:
    """``(body, reference-section text)`` split at the first reference heading."""
    lines = str(text or "").splitlines()
    for idx, line in enumerate(lines):
        match = _MD_HEADING_RE.match(line)
        if not match:
            continue
        title = " ".join(match.group(1).strip().lower().split())
        if not any(title == head or title.startswith(head + " ") or head in title for head in _REF_HEADINGS):
            continue
        level = len(line) - len(line.lstrip("#"))
        body: list[str] = []
        for nxt in lines[idx + 1:]:
            inner = _MD_HEADING_RE.match(nxt)
            if inner and len(nxt) - len(nxt.lstrip("#")) <= level:
                break
            body.append(nxt)
        return "\n".join(lines[:idx]), "\n".join(body)
    return str(text or ""), ""


def citation_stats(text: str) -> dict[str, int]:
    """Deterministic citation-marker counts for one document (body only, no reference list)."""
    body, _refs = _split_reference_section(_strip_fences(text))
    links = [m.group(1) for m in _MD_LINK_RE.finditer(body) if str(m.group(1) or "").lower().startswith(("http://", "https://"))]
    numeric: set[int] = set()
    for match in _CITE_NUM_RE.finditer(body):
        numeric.update(int(n) for n in re.findall(r"\d+", match.group(1)))
    footnotes = {m.group(0) for m in _FOOTNOTE_REF_RE.finditer(body)}
    author_year = {m.group(0) for m in _AUTHOR_YEAR_RE.finditer(body)}
    dois = {m.group(0).rstrip(".,;)") for m in _DOI_RE.finditer(body)}
    arxiv = {m.group(0) for m in _ARXIV_RE.finditer(body)}
    total = len(set(links)) + len(numeric) + len(footnotes) + len(author_year) + len(dois) + len(arxiv)
    return {
        "links": len(set(links)), "numeric": len(numeric), "footnotes": len(footnotes),
        "author_year": len(author_year), "doi": len(dois), "arxiv": len(arxiv), "total": total,
    }


def _reference_entries(section: str) -> list[str]:
    entries: list[str] = []
    for line in str(section or "").splitlines():
        if not line.strip():
            continue
        if line[:1].isspace() and entries:
            entries[-1] = f"{entries[-1]} {line.strip()}"
            continue
        if _REF_ENTRY_RE.match(line) or not entries:
            entries.append(line.strip())
        else:
            entries[-1] = f"{entries[-1]} {line.strip()}"
    return [e for e in entries if e.strip()]


def _reference_targets(entry: str) -> list[tuple[str, str]]:
    """Resolvable targets inside one reference entry: url / doi / arxiv / isbn / path."""
    targets: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(kind: str, value: str) -> None:
        text = str(value or "").strip().rstrip(".,;)]")
        if text and text not in seen:
            seen.add(text)
            targets.append((kind, text))

    for match in _MD_LINK_RE.finditer(entry):
        target = str(match.group(1) or "")
        add("url" if target.lower().startswith(("http://", "https://")) else "path", target)
    for match in _URL_RE.finditer(entry):
        add("url", match.group(0))
    for match in _DOI_RE.finditer(entry):
        add("doi", match.group(0))
    for match in _ARXIV_RE.finditer(entry):
        add("arxiv", match.group(0))
    if _ISBN_RE.search(entry):
        add("isbn", _ISBN_RE.search(entry).group(0))
    for match in _LOCAL_PATH_RE.finditer(entry):
        add("path", match.group(0))
    return targets


def _target_state(kind: str, value: str, doc_dir: Path, root: Path) -> tuple[bool, str]:
    """``(resolvable, note)`` — syntax for remote ids, existence for local paths.

    Remote identifiers are never fetched (no third-party service, no network in a
    verification path); a syntactically valid DOI/arXiv id/URL counts as resolvable.
    """
    if kind == "url":
        parsed = urlparse(value)
        host = str(parsed.hostname or "")
        ok = parsed.scheme in ("http", "https") and bool(host) and ("." in host or host in ("localhost", "127.0.0.1"))
        return ok, "" if ok else f"invalid URL {value!r}"
    if kind == "doi":
        return True, ""
    if kind == "arxiv":
        return True, ""
    if kind == "isbn":
        digits = re.sub(r"[^0-9Xx]", "", value)
        ok = len(digits) in (10, 13)
        return ok, "" if ok else f"invalid ISBN {value!r}"
    candidate = value.lstrip("/")
    for base in (doc_dir, root):
        try:
            if (base / candidate).exists():
                return True, ""
        except OSError:
            continue
    return False, value


def _cells(line: str) -> list[str]:
    text = str(line or "").strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", text)]


def markdown_tables(text: str) -> list[dict[str, Any]]:
    """Every GFM pipe table in a document: header, rows and the 1-based line."""
    lines = _strip_fences(text).splitlines()
    tables: list[dict[str, Any]] = []
    idx = 0
    while idx + 1 < len(lines):
        if "|" in lines[idx] and _TABLE_SEP_RE.match(lines[idx + 1]):
            header = _cells(lines[idx])
            rows: list[list[str]] = []
            cursor = idx + 2
            while cursor < len(lines) and "|" in lines[cursor] and lines[cursor].strip():
                rows.append(_cells(lines[cursor]))
                cursor += 1
            tables.append({"header": header, "rows": rows, "line": idx + 1})
            idx = cursor
            continue
        idx += 1
    return tables


def _number(cell: str) -> float | None:
    text = str(cell or "").strip().replace(",", "").replace(" ", "")
    text = text.replace("\u00a0", "")
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    for token in ("$", "€", "£", "¥", "%", "x", "X"):
        text = text.replace(token, "")
    if not text or text in ("-", "—", "–", "n/a", "N/A", "—"):
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return -value if negative else value


def _is_total_row(cells: list[str]) -> bool:
    if not cells:
        return False
    label = " ".join(cells[0].replace("*", "").replace("_", "").replace(":", "").split()).lower()
    return label in _TOTAL_LABELS or label.startswith("total ") or label.startswith("sum ")


def _table_problems(table: dict[str, Any]) -> list[str]:
    header = list(table.get("header") or [])
    rows = list(table.get("rows") or [])
    problems: list[str] = []
    width = len(header)
    bad = [str(cursor + 1) for cursor, row in enumerate(rows) if len(row) != width]
    if bad:
        problems.append(f"line {table.get('line')}: {len(bad)} row(s) do not have {width} columns (rows {', '.join(bad[:3])})")
    numeric_total: list[str] = []
    for col, title in enumerate(header):
        values: list[float] = []
        total: float | None = None
        has_total_row = False
        for row in rows:
            if col >= len(row):
                continue
            value = _number(row[col])
            if _is_total_row(row):
                has_total_row = True
                if value is not None:
                    total = value
                continue
            if value is not None:
                values.append(value)
        if not has_total_row or total is None or len(values) < 1:
            continue
        expected = sum(values)
        tolerance = max(0.01, abs(total) * 0.005)
        if abs(expected - total) > tolerance:
            numeric_total.append(
                f"column '{title}' totals {total:g} but its rows sum to {expected:g}"
            )
    if numeric_total:
        problems.append(f"line {table.get('line')}: " + "; ".join(numeric_total[:3]))
    return problems


def _document_headings(text: str) -> list[str]:
    headings = [m.group(1).strip() for m in _MD_HEADING_RE.finditer(text)]
    headings.extend(
        _html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
        for m in _HTML_HEADING_RE.finditer(text)
    )
    return [h for h in headings if h]


def _pack_check(name: str, ok: bool, detail: str, *, file: str = "", **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"kind": "pack", "file": file, "check": name, "ok": bool(ok), "detail": str(detail or "")}
    for key, value in extra.items():
        if value not in (None, "", [], {}):
            entry[key] = value
    return entry


def _run_citations(spec: dict[str, Any], docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    minimum = max(1, int(spec.get("min_citations") or 1))
    if not docs:
        return [_pack_check("citation_count", True, "no document deliverable in this step (advisory)")]
    stats = [(doc["rel"], citation_stats(doc["text"])) for doc in docs]
    best = max((s["total"] for _rel, s in stats), default=0)
    summary = ", ".join(f"{rel}={s['total']}" for rel, s in stats[:6])
    ok = best >= minimum
    detail = f"{summary} (minimum {minimum} citation marker(s) required)"
    return [_pack_check("citation_count", ok, detail, minimum=minimum, found=best)]


def _run_references(spec: dict[str, Any], docs: list[dict[str, Any]], base: Path) -> list[dict[str, Any]]:
    """Reference-list format + resolution: every entry names a URL/DOI/arXiv id/ISBN/path."""
    require_section = bool(spec.get("require_section", True))
    check_resolution = bool(spec.get("check_resolution", True))
    if not docs:
        return [_pack_check("reference_format", True, "no document deliverable in this step (advisory)")]
    passes: list[str] = []
    failures: list[str] = []
    sectionless: list[str] = []
    resolution_failures: list[str] = []
    marker_failures: list[str] = []
    for doc in docs:
        body, section = _split_reference_section(doc["text"])
        entries = _reference_entries(section)
        if not section.strip():
            sectionless.append(doc["rel"])
            if require_section:
                continue
            passes.append(f"{doc['rel']}: no reference list (not required by this pack)")
            continue
        if not entries:
            failures.append(f"{doc['rel']}: reference section has no entries")
            continue
        unresolvable = [entry[:80] for entry in entries if not _reference_targets(entry)]
        if unresolvable:
            failures.append(
                f"{doc['rel']}: {len(unresolvable)} reference entr(y/ies) name no URL, DOI, arXiv id, "
                "ISBN or local path: " + "; ".join(unresolvable[:2])
            )
            continue
        passes.append(f"{doc['rel']}: {len(entries)} reference entr(y/ies) carry a resolvable target")
        if not check_resolution:
            continue
        for entry in entries:
            for kind, value in _reference_targets(entry):
                if kind != "path":
                    continue
                good, note = _target_state(kind, value, Path(doc["path"]).parent, base)
                if not good:
                    resolution_failures.append(f"{doc['rel']}: missing local reference {note}")
        markers: set[int] = set()
        for match in _CITE_NUM_RE.finditer(_strip_fences(body)):
            markers.update(int(n) for n in re.findall(r"\d+", match.group(1)))
        labels: set[int] = set()
        for entry in entries:
            head = _REF_ENTRY_RE.match(entry)
            if head:
                digits = re.findall(r"\d+", head.group(0))
                if digits:
                    labels.add(int(digits[0]))
        missing = sorted(n for n in markers if labels and n not in labels)
        if markers and labels and missing:
            marker_failures.append(f"{doc['rel']}: citation marker(s) {missing[:5]} have no reference entry")
    ok_format = bool(passes) and not failures and not (require_section and sectionless)
    if ok_format:
        detail = passes[0]
    elif failures:
        detail = failures[0]
    elif sectionless:
        detail = "no References/Bibliography/Sources section in: " + ", ".join(sectionless[:3])
    else:
        detail = "no reference entries found"
    checks = [_pack_check("reference_format", ok_format, detail)]
    if check_resolution:
        problems = resolution_failures + marker_failures
        ok_res = ok_format and not problems
        checks.append(_pack_check(
            "reference_resolution", ok_res,
            "; ".join(problems[:3]) if problems else "local references exist and every numbered marker has an entry",
        ))
    return checks


def _run_tables(spec: dict[str, Any], docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Markdown table shape + numeric total consistency (a wrong totals row is a real defect)."""
    if not docs:
        return [_pack_check("table_shape", True, "no document deliverable in this step (advisory)")]
    minimum = max(0, int(spec.get("min_tables") or 0))
    tables = [(doc["rel"], table) for doc in docs for table in markdown_tables(doc["text"])]
    shape_problems: list[str] = []
    numeric_problems: list[str] = []
    for rel, table in tables:
        for problem in _table_problems(table):
            target = numeric_problems if "totals" in problem else shape_problems
            target.append(f"{rel}: {problem}")
    if shape_problems:
        shape_detail = "; ".join(shape_problems[:3])
    elif len(tables) < minimum:
        shape_detail = f"{len(tables)} markdown table(s) found, at least {minimum} required"
    else:
        shape_detail = f"{len(tables)} markdown table(s) with consistent column counts"
    checks = [_pack_check("table_shape", not shape_problems and len(tables) >= minimum, shape_detail)]
    if bool(spec.get("check_totals", True)):
        checks.append(_pack_check(
            "table_numeric_consistency", not numeric_problems,
            "; ".join(numeric_problems[:3]) if numeric_problems else "numeric total rows match their column sums",
        ))
    return checks


def _run_sections(spec: dict[str, Any], docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Required contract sections: at least one deliverable document carries every heading."""
    required = [str(h).strip() for h in (spec.get("headings") or []) if str(h or "").strip()]
    if not required:
        return []
    if not docs:
        return [_pack_check("required_sections", True, "no document deliverable in this step (advisory)")]
    best_rel, best_missing = "", list(required)
    for doc in docs:
        headings = _document_headings(doc["text"])
        missing = [head for head in required if not any(head.lower() in heading.lower() for heading in headings)]
        if len(missing) < len(best_missing):
            best_rel, best_missing = doc["rel"], missing
        if not missing:
            return [_pack_check(
                "required_sections", True,
                f"{doc['rel']} has all {len(required)} required section(s): " + ", ".join(required),
                sections=required,
            )]
    return [_pack_check(
        "required_sections", False,
        f"{best_rel or 'document'}: missing required section(s): " + ", ".join(best_missing),
        sections=required,
    )]


def run_pack_checks(
    specs: Iterable[dict[str, Any]], docs: list[dict[str, Any]], base: Path,
) -> list[dict[str, Any]]:
    """Execute every declared knowledge oracle; an executor bug is advisory, never a failure."""
    checks: list[dict[str, Any]] = []
    for spec in specs or ():
        sid = str((spec or {}).get("id") or "").strip().lower()
        try:
            if sid == "citations":
                checks.extend(_run_citations(spec, docs))
            elif sid == "references":
                checks.extend(_run_references(spec, docs, base))
            elif sid == "tables":
                checks.extend(_run_tables(spec, docs))
            elif sid == "sections":
                checks.extend(_run_sections(spec, docs))
        except Exception as exc:  # a crashed oracle must not fail a worker
            checks.append(_pack_check(f"{sid}_advisory", True, f"advisory: oracle error: {exc}"[:300], degraded=True))
    return checks


# ---------------------------------------------------------------------------
# visual QA (VER-10 / VER-05 / SILENT-03)
# ---------------------------------------------------------------------------
def _as_bool(raw: Any, default: bool = True) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return bool(default)
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n"):
        return False
    return bool(default)


def _visual_module() -> Any:
    return _sibling_module("visual", "swarm_oracles_visual")


def _postures_module() -> Any:
    return _sibling_module("postures", "swarm_oracles_postures")


def _rubric_gen_module() -> Any:
    return _sibling_module("rubric_gen", "swarm_oracles_rubric_gen")


def _anti_slop_module() -> Any:
    return _sibling_module("anti_slop", "swarm_oracles_anti_slop")


def _forensics_module() -> Any:
    return _sibling_module("forensics", "swarm_oracles_forensics")


def _prose_math_module() -> Any:
    return _sibling_module("prose_math", "swarm_oracles_prose_math")


def _doc_auditor_module() -> Any:
    return _sibling_module("doc_file_auditor", "swarm_oracles_doc_file_auditor")


def _manifest_value(manifest: Any, keys: Iterable[str], default: Any = None) -> Any:
    for holder in _manifest_holders(manifest):
        for key in keys:
            if holder.get(key) is not None:
                return holder[key]
    return default


def _plan_posture(
    task: Any = "",
    files: Iterable[Any] = (),
    *,
    override: Any = "",
    manifest: Any = None,
    project_root: Any = "",
    max_polish_rounds: Any = None,
) -> dict[str, Any]:
    """Resolve the Wave 28.11 posture, degrading to a minimal descriptor when absent."""
    mod = _postures_module()
    if mod is not None and callable(getattr(mod, "select_posture", None)):
        try:
            return mod.select_posture(
                task, files, override=override, manifest=manifest,
                project_root=project_root, max_polish_rounds=max_polish_rounds,
            )
        except Exception:
            pass
    requested = str(override or "").strip().lower()
    canonical = requested if requested in ("flow_off", "fact_source_check", "dynamic_rubric", "executable_oracle") else "dynamic_rubric"
    return {
        "id": canonical,
        "requested": str(override or canonical),
        "source": "override" if override else "fallback",
        "canonical": True,
        "label": canonical.replace("_", " ").title(),
        "summary": "",
        "requires_oracle": canonical == "executable_oracle",
        "requires_sources": canonical == "fact_source_check",
        "uses_rubric": canonical != "flow_off",
        "skips_verification": canonical == "flow_off",
        "max_polish_rounds": 2,
        "unlimited_polish": False,
    }


def visual_qa_gate(manifest: Any = None, override: Any = None) -> bool:
    """Resolve ``require_visual_qa``: explicit override → scope manifest → live config."""
    if override is not None:
        return _as_bool(override, True)
    for holder in _manifest_holders(manifest):
        for key in ("require_visual_qa", "visual_qa"):
            if holder.get(key) is not None:
                return _as_bool(holder[key], True)
    ctx = _sibling_module("_policies.config", "")
    reader = getattr(ctx, "require_visual_qa", None) if ctx is not None else None
    if callable(reader):
        try:
            return bool(reader())
        except Exception:
            pass
    return bool(CONFIG_VISUAL_QA_DEFAULT)


def _visual_target(file_paths: dict[str, Any], options: dict[str, Any]) -> str:
    explicit = str(options.get("target") or options.get("page") or "").strip()
    if explicit:
        return explicit
    pages = [str(p) for p in (file_paths.get("html") or []) if str(p or "").strip()]
    if not pages:
        return ""
    def _size(path: str) -> int:
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    return max(pages, key=_size)


def run_visual_check(
    plan: dict[str, Any],
    manifest: Any,
    file_paths: dict[str, Any],
    base: Path,
    *,
    timeout_s: float = 30.0,
    require: Any = None,
    options: Any = None,
) -> dict[str, Any]:
    """Render the step's page once when visual QA applies and is configured on.

    Returns ``{"checks": [...], "meta": {...}, "degraded": bool}``; a missing browser
    or a dead dev server is a graceful skip (``ok=True``), never a blocked submit.
    """
    opts = dict(options) if isinstance(options, dict) else {}
    if isinstance(plan.get("visual"), dict):
        opts = {**plan["visual"], **opts}
    target = _visual_target(file_paths, opts)
    url = str(opts.get("url") or "").strip()
    meta: dict[str, Any] = {"required": False, "skipped": True, "ok": True, "reason": "", "target": target}
    if not target and not url:
        meta["reason"] = "no web/HTML page in this step"
        return {"checks": [], "meta": meta, "degraded": False}
    gate = visual_qa_gate(manifest, require)
    meta["required"] = bool(gate)
    if not gate:
        meta["reason"] = "require_visual_qa=false"
        return {"checks": [], "meta": meta, "degraded": False}
    vis = _visual_module()
    if vis is None:
        meta.update({"reason": "_oracles.visual unavailable", "degraded": True})
        return {"checks": [], "meta": meta, "degraded": True}
    try:
        result = vis.run_visual_qa(
            target or None,
            paths=[str(p) for p in (file_paths.get("html") or [])],
            url=url,
            before_url=str(opts.get("before_url") or opts.get("prev_url") or ""),
            root=str(base),
            cwd=str(base),
            manifest=manifest,
            out_dir=str(opts.get("out_dir") or ""),
            scope_id=str(opts.get("scope_id") or ""),
            timeout_s=max(8.0, float(timeout_s)),
        )
    except Exception as exc:
        meta.update({"reason": f"visual oracle error: {exc}"[:300], "degraded": True})
        return {"checks": [], "meta": meta, "degraded": True}
    shots = result.get("screenshots") or {}
    all_errs = list(result.get("errors") or [])
    all_res_errs = list(result.get("resource_errors") or [])
    meta = {
        "required": True,
        "ok": bool(result.get("ok")),
        "skipped": bool(result.get("skipped")),
        "degraded": bool(result.get("degraded")),
        "backend": str(result.get("backend") or ""),
        "url": str(result.get("url") or ""),
        "reason": str(result.get("reason") or result.get("fatal") or ""),
        "errors": all_errs[:5],
        "total_errors": len(all_errs),
        "resource_errors": all_res_errs[:5],
        "total_resource_errors": len(all_res_errs),
        "screenshots": {k: v for k, v in (shots or {}).items() if v},
        "base_url": str(result.get("base_url") or ""),
        "prev_url": str(result.get("prev_url") or ""),
        "after_url": str(result.get("after_url") or ""),
        "attachment": result.get("attachment") or {},
    }
    rel = ""
    page = str(result.get("url") or "")
    if page.startswith("file:"):
        local = unquote(urlparse(page).path)
        if re.match(r"^/[A-Za-z]:", local):
            local = local[1:]
        try:
            rel = Path(local).resolve().relative_to(base).as_posix()
        except Exception:
            rel = Path(local).name
    check = _pack_check(
        "visual_qa", bool(result.get("ok")),
        str(vis.summary_line(result))[:600],
        file=rel or target,
        backend=meta["backend"] or None,
        base_url=meta["base_url"] or None,
        prev_url=meta["prev_url"] or None,
        screenshots=meta["screenshots"] or None,
        skipped=True if meta["skipped"] else None,
    )
    check["kind"] = "html"
    return {"checks": [check], "meta": meta, "degraded": bool(meta.get("degraded") or meta.get("skipped"))}


def run_plan(
    plan: dict[str, Any],
    *,
    root: Any = "",
    manifest: Any = None,
    timeout_s: float = 120.0,
    node: str = "",
    browser: str = "",
    domain_pack: str = "",
    require_visual_qa: Any = None,
    visual_options: dict[str, Any] | None = None,
    posture: str = "",
    task: str = "",
    spans: Iterable[Any] = (),
    doc_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a plan built by :func:`build_plan`; returns checks + a pass/fail verdict.

    Beyond the per-extension checks, this is where the *declared* oracles run:

    * the step's DomainPack knowledge oracles (citation count, reference
      format/resolution, markdown table & numeric consistency, required contract
      sections) resolved from the scope manifest's ``domain_pack`` (PROJ-06);
    * the visual QA pass for a web/HTML step when ``require_visual_qa`` is on
      (VER-10 / VER-05), with a graceful skip when the host has no browser;
    * the Wave 28.11 adaptive posture (``flow_off`` skips everything, rubric
      postures attach a Turn-0 rubric, ``fact_source_check`` runs forensics);
    * the pure-stdlib document auditor for ``.xlsx``/``.docx``/``.pptx``/``.csv``
      plus prose arithmetic checks for markdown/text deliverables.
    """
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
        if isinstance(brow, dict):
            browser_bin = str(brow.get("path") or "")
        elif isinstance(brow, str):
            browser_bin = brow.strip()
    required = [str(h) for h in (plan.get("required_headings") or [])]
    include_console = bool(plan.get("include_console", True))
    checks: list[dict[str, Any]] = []
    degraded = False

    raw_paths = plan.get("paths")
    file_paths: dict[str, Any] = raw_paths if isinstance(raw_paths, dict) else {}
    task_text = str(task or plan.get("task") or "").strip()
    files_for_posture: list[str] = []
    for kind_key, group in (plan.get("files") or {}).items() if isinstance(plan.get("files"), dict) else ():
        files_for_posture.extend(str(p) for p in (group or ()))
    if not files_for_posture:
        files_for_posture = [str(p) for group in file_paths.values() for p in (group or ())]

    override = str(posture or plan.get("posture_requested") or "").strip()
    if not override and plan.get("posture_source") is None and isinstance(plan.get("posture"), str):
        override = str(plan.get("posture") or "").strip()
    posture_info = _plan_posture(
        task_text, files_for_posture, override=override, manifest=manifest, project_root=str(base),
    )
    if posture_info.get("skips_verification"):
        return {
            "ok": True,
            "skipped": True,
            "verification_skipped": True,
            "oracle_type": "builtin",
            "kinds": list(plan.get("kinds") or []),
            "label": str(plan.get("label") or ""),
            "checks": [],
            "failures": [],
            "failed_checks": [],
            "degraded": False,
            "files_checked": sum(len(v) for v in file_paths.values()),
            "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
            "stderr_tail": "",
            "domain_pack": str(domain_pack or plan.get("domain_pack") or ""),
            "pack_checks": [],
            "visual": {},
            "posture": posture_info,
            "rubric": None,
            "doc_audits": {},
            "forensics": [],
        }

    plan_doc_spec = plan.get("doc_spec") if isinstance(plan.get("doc_spec"), dict) else {}
    if doc_spec is None:
        doc_spec = plan_doc_spec or _manifest_value(manifest, ("doc_spec", "document_spec"), {})
    spec_doc: dict[str, Any] = dict(doc_spec) if isinstance(doc_spec, dict) else {}
    raw_spec_files = spec_doc.pop("files", None)
    span_list = [s for s in (spans or ()) if s is not None]
    if not span_list:
        plan_spans = plan.get("spans")
        span_list = list(plan_spans) if isinstance(plan_spans, (list, tuple)) and plan_spans else []
    if not span_list:
        manifest_spans = _manifest_value(manifest, ("tool_spans", "spans"), ())
        span_list = list(manifest_spans) if isinstance(manifest_spans, (list, tuple)) else []
    anti_slop_enforced = bool(
        plan.get("anti_slop")
        or _manifest_value(manifest, ("anti_slop", "enforce_anti_slop"), False)
        or (posture_info.get("id") == "dynamic_rubric" and posture_info.get("source") != "auto")
    )
    _ANALYTICAL_PACK_PREFIXES = ("science.", "quant.", "finance.", "legal.", "strategy.", "research.")
    _effective_pack_hint = str(
        domain_pack or plan.get("domain_pack") or manifest_domain_pack(manifest) or ""
    ).strip().lower()
    prose_math_hard_fail = bool(
        plan.get("prose_math")
        or _manifest_value(manifest, ("prose_math", "enforce_prose_math"), False)
        or any(_effective_pack_hint.startswith(pfx) for pfx in _ANALYTICAL_PACK_PREFIXES)
        or (
            posture_info.get("id") in ("dynamic_rubric", "fact_source_check")
            and posture_info.get("source") != "auto"
        )
    )
    # Single-pass Visual QA: when visual.py will render the HTML target, skip the
    # redundant _console_pass() inside _check_html() so Chrome launches only once.
    _vis_opts = dict(visual_options) if isinstance(visual_options, dict) else {}
    if isinstance(plan.get("visual"), dict):
        _vis_opts = {**plan["visual"], **_vis_opts}
    _vis_target_raw = _visual_target(file_paths, _vis_opts)
    _vis_url = str(_vis_opts.get("url") or "").strip()
    _vis_will_run = bool(
        (_vis_target_raw or _vis_url)
        and visual_qa_gate(manifest, require_visual_qa)
        and _visual_module() is not None
    )
    _vis_target_resolved: Path | None = None
    if _vis_will_run and _vis_target_raw:
        try:
            _vis_target_resolved = Path(_vis_target_raw).resolve()
        except Exception:
            _vis_target_resolved = None
    doc_audits: dict[str, Any] = {}
    doc_texts: list[dict[str, str]] = []

    def _add(kind: str, rel: str, name: str, ok: bool, detail: str) -> None:
        checks.append({"kind": kind, "file": rel, "check": name, "ok": bool(ok), "detail": str(detail or "")})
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
                doc_text = _decode_utf8(_read_bytes(abs_p))[0]
                if doc_text.strip():
                    doc_texts.append({"rel": rel, "kind": kind, "text": doc_text})
                    pm_mod = _prose_math_module()
                    if pm_mod is not None and callable(getattr(pm_mod, "check_prose", None)):
                        try:
                            pm_res = pm_mod.check_prose(doc_text)
                            pm_ok = bool(pm_res.get("ok"))
                            pm_summary = str(pm_res.get("summary") or "")
                            if not pm_ok and not prose_math_hard_fail:
                                _add(kind, rel, "prose_math", True, f"advisory: {pm_summary}")
                            else:
                                _add(kind, rel, "prose_math", pm_ok, pm_summary)
                        except Exception as exc:
                            degraded = True
                            _add(kind, rel, "prose_math", True, f"prose math check unavailable: {exc}"[:300])
                    as_mod = _anti_slop_module()
                    if as_mod is not None and callable(getattr(as_mod, "scan", None)):
                        try:
                            as_res = as_mod.scan(doc_text, project_root=str(base))
                            findings = as_res.get("findings") or []
                            detail = (
                                "anti-slop: " + "; ".join(
                                    f"{f.get('rule')}:{f.get('match')!r}" for f in findings[:4]
                                )
                                if findings else "zero generic filler matches"
                            )
                            as_ok = bool(as_res.get("ok"))
                            if anti_slop_enforced:
                                _add(kind, rel, "anti_slop", as_ok, detail)
                            elif not as_ok:
                                _add(kind, rel, "anti_slop", True, f"advisory: {detail}")
                            else:
                                _add(kind, rel, "anti_slop", True, detail)
                        except Exception as exc:
                            degraded = True
                            _add(kind, rel, "anti_slop", True, f"anti-slop unavailable: {exc}"[:300])
            elif kind == "html":
                file_include_console = include_console
                if _vis_will_run:
                    if _vis_target_resolved is None:
                        file_include_console = False
                    else:
                        try:
                            if Path(abs_p).resolve() == _vis_target_resolved:
                                file_include_console = False
                        except Exception:
                            file_include_console = False
                for name, ok, detail in _check_html(
                    abs_p, node=node_bin, browser=browser_bin, timeout_s=min(30.0, remaining),
                    include_console=file_include_console, root=base,
                ):
                    _add(kind, rel, name, ok, detail)
            elif kind == "svg":
                ok, detail = _check_svg(abs_p)
                _add(kind, rel, "svg_parse", ok, detail)
            elif kind in ("xlsx", "docx", "pptx", "csv"):
                auditor = _doc_auditor_module()
                if auditor is None or not callable(getattr(auditor, "audit_file", None)):
                    degraded = True
                    _add(kind, rel, "doc_auditor", True, "doc_file_auditor unavailable")
                else:
                    file_spec = dict(spec_doc)
                    if isinstance(raw_spec_files, dict) and isinstance(raw_spec_files.get(rel), dict):
                        file_spec = {**file_spec, **raw_spec_files[rel]}
                    audit = auditor.audit_file(abs_p, kind=kind, spec=file_spec, root=str(base))
                    for entry in audit.get("checks") or []:
                        _add(kind, rel, str(entry.get("check") or "doc_audit"), bool(entry.get("ok")), str(entry.get("detail") or ""))
                    doc_audits[rel] = {
                        "ok": bool(audit.get("ok")),
                        "kind": kind,
                        "meta": audit.get("meta") or {},
                        "failures": list(audit.get("failures") or []),
                    }
            else:
                degraded = True
                _add(kind, rel, "unsupported", True, f"no built-in oracle for kind {kind!r}")

    # --- Wave 28.11: fabrication forensics + co-evolving rubric ----------------
    forensics_meta: list[dict[str, Any]] = []
    if posture_info.get("id") == "fact_source_check" and doc_texts:
        fm = _forensics_module()
        if fm is not None and callable(getattr(fm, "verify_claims", None)):
            if not span_list:
                for doc in doc_texts:
                    _add(doc["kind"], doc["rel"], "forensics", True, "no tool spans provided; claim verification skipped")
            else:
                for doc in doc_texts:
                    try:
                        fres = fm.verify_claims(doc["text"], span_list)
                        summary = fm.badge_summary(fres) if callable(getattr(fm, "badge_summary", None)) else (
                            f"{fres.get('checked', 0)} claims, {fres.get('unsupported', 0)} unsupported"
                        )
                        _add(doc["kind"], doc["rel"], "forensics", bool(fres.get("ok")), summary)
                        forensics_meta.append({
                            "file": doc["rel"],
                            "ok": bool(fres.get("ok")),
                            "checked": int(fres.get("checked") or 0),
                            "unsupported": int(fres.get("unsupported") or 0),
                            "cards": list(fres.get("cards") or [])[:40],
                        })
                    except Exception as exc:
                        degraded = True
                        _add(doc["kind"], doc["rel"], "forensics", True, f"forensics unavailable: {exc}"[:300])

    rubric_doc: dict[str, Any] | None = None
    existing_rubric = plan.get("rubric")
    if not (isinstance(existing_rubric, dict) and existing_rubric.get("criteria")):
        existing_rubric = _manifest_value(manifest, ("rubric", "turn0_rubric"), None)
    if isinstance(existing_rubric, dict) and existing_rubric.get("criteria"):
        rubric_doc = existing_rubric
        criteria = rubric_doc.get("criteria") or []
        _add(
            "rubric", "", "rubric_criteria", bool(rubric_doc.get("ok", True) and len(criteria) > 0),
            f"{len(criteria)} Turn-0 rubric criteria reused",
        )
    elif posture_info.get("uses_rubric"):
        rg = _rubric_gen_module()
        if rg is not None and callable(getattr(rg, "generate_rubric", None)):
            try:
                deliverable = ", ".join(doc["rel"] for doc in doc_texts[:4]) or ", ".join(files_for_posture[:4])
                rubric_doc = rg.generate_rubric(
                    task_text,
                    posture_info.get("id") or "dynamic_rubric",
                    deliverable=deliverable,
                    max_polish_rounds=posture_info.get("max_polish_rounds"),
                    project_root=str(base),
                )
                criteria = rubric_doc.get("criteria") if isinstance(rubric_doc, dict) else []
                _add(
                    "rubric", "", "rubric_criteria", bool(rubric_doc and rubric_doc.get("ok") and len(criteria or []) == 4),
                    f"{len(criteria or [])} falsifier-backed criteria at Turn 0",
                )
            except Exception as exc:
                degraded = True
                _add("rubric", "", "rubric_criteria", True, f"rubric generation unavailable: {exc}"[:300])

    # --- DomainPack knowledge oracles (PROJ-06) --------------------------------
    plan_doc = dict(plan) if isinstance(plan, dict) else {}
    if str(domain_pack or "").strip():
        plan_doc["domain_pack"] = str(domain_pack).strip()
    pack_id, pack_specs = resolve_pack_specs(manifest, plan_doc)
    pack_checks: list[dict[str, Any]] = []
    if pack_specs:
        docs, skipped_docs = _doc_candidates_with_meta(file_paths, base)
        pack_checks = run_pack_checks(pack_specs, docs, base)
        for entry in pack_checks:
            checks.append(entry)
            if entry.get("degraded"):
                degraded = True
        if skipped_docs:
            checks.append(_pack_check(
                "skipped_docs", True,
                f"{skipped_docs} document(s) skipped due to MAX_DOC_FILES={MAX_DOC_FILES}/MAX_DOC_BYTES={MAX_DOC_BYTES}",
            ))

    # --- Visual QA for a web/HTML step (VER-10 / VER-05 / SILENT-03) -----------
    visual = run_visual_check(
        plan, manifest, file_paths, base,
        timeout_s=max(8.0, deadline - time.monotonic()),
        require=require_visual_qa,
        options=visual_options,
    )
    for entry in visual.get("checks") or []:
        checks.append(entry)
    if visual.get("degraded"):
        degraded = True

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
        "domain_pack": pack_id,
        "pack_checks": [str(s.get("id") or "") for s in pack_specs],
        "visual": visual.get("meta") or {},
        "posture": posture_info,
        "rubric": rubric_doc,
        "doc_audits": doc_audits,
        "forensics": forensics_meta,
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
        _gs_env = {
            str(k): str(v)
            for k, v in os.environ.items()
            if k not in (
                "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX", "GIT_SUPER_PREFIX",
            )
        }
        _gs_env.setdefault("GIT_TERMINAL_PROMPT", "0")
        _gs_env.setdefault("GIT_OPTIONAL_LOCKS", "0")
        _gs_cmd = [git, "--no-optional-locks", "-c", "core.hooksPath=", "-c", "core.quotepath=false"]
        _gs_kw: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": max(1.0, timeout_s),
            "env": _gs_env,
        }
        if os.name == "nt":
            _gs_cmd.extend(["-c", "core.longpaths=true"])
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                _gs_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        _gs_cmd.extend(["-C", work, "status", "--porcelain", "-z", "--untracked-files=all"])
        res = subprocess.run(_gs_cmd, **_gs_kw)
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

"""Shared helpers for the ``_spaces`` package (plugin-module access, YAML, hashing)."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

PLUGIN_ID = "hermes-swarm"
_PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def plugin_module(name: str) -> Any:
    """Import a sibling plugin module/package in package or flat/bare mode."""
    pkg = (__package__ or "").rpartition(".")[0]
    if pkg:
        try:
            return importlib.import_module(f"{pkg}.{name}")
        except ImportError:
            pass
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    root_s = str(_PLUGIN_ROOT)
    if root_s not in sys.path:
        sys.path.insert(0, root_s)
    return importlib.import_module(name)


def now_ts() -> float:
    return time.time()


def sha12(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8", errors="replace")).hexdigest()[:12]


def _strip_yaml_comment(raw: str) -> str:
    """Remove a trailing ``#`` comment outside quotes (best-effort for the fallback parser)."""
    out: list[str] = []
    quote = ""
    escaped = False
    for idx, ch in enumerate(raw):
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\" and quote == '"':
            out.append(ch)
            escaped = True
            continue
        if quote:
            out.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            continue
        if ch == "#" and (idx == 0 or raw[idx - 1] in (" ", "\t")):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _yaml_scalar(token: str) -> Any:
    text = token.strip()
    if not text:
        return None
    if text in ("{}", "[]"):
        return {} if text == "{}" else []
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        inner = text[1:-1]
        if text[0] == '"':
            try:
                return json.loads(text)
            except Exception:
                return inner.replace('\\"', '"').replace("\\n", "\n")
        return inner.replace("''", "'")
    low = text.lower()
    if low in ("null", "~", "none"):
        return None
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if text.startswith(("[", "{")):
        try:
            return json.loads(text)
        except Exception:
            pass
    try:
        if re.fullmatch(r"[-+]?\d+", text):
            return int(text)
        if re.fullmatch(r"[-+]?(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?", text):
            return float(text)
    except Exception:
        pass
    return text


def _yaml_key(line: str) -> tuple[str, str] | None:
    """Split ``key: rest`` on the first mapping colon (quoted keys supported)."""
    text = line.strip()
    if not text or text.startswith("- "):
        return None
    quote = ""
    for idx, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in ("'", '"'):
            quote = ch
            continue
        if ch == ":" and (idx + 1 == len(text) or text[idx + 1] in (" ", "\t")):
            key_raw = text[:idx].strip()
            key = _yaml_scalar(key_raw) if key_raw[:1] in ("'", '"') else key_raw
            return str(key), text[idx + 1 :].strip()
    return None


def _mini_yaml_load(text: str) -> Any:
    """Small YAML subset parser: nested mappings/lists/scalars and ``|`` block literals."""
    raw_lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # Keep original line text for block scalars, but precompute non-comment lines with indent.
    items: list[tuple[int, str, str]] = []  # (indent, stripped-no-comment, raw-line)
    for raw in raw_lines:
        if not raw.strip():
            items.append((10**9, "", raw))
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if raw.lstrip().startswith("#"):
            # Keep the raw line: inside a ``|`` block scalar this is literal content.
            items.append((indent, "", raw))
            continue
        stripped = _strip_yaml_comment(raw.strip())
        if not stripped:
            items.append((indent, "", raw))
            continue
        items.append((indent, stripped, raw))

    def _skip_trivia(pos: int) -> int:
        while pos < len(items) and (items[pos][0] == 10**9 or not items[pos][1]):
            pos += 1
        return pos

    def parse_block(pos: int, indent: int) -> tuple[Any, int]:
        pos = _skip_trivia(pos)
        if pos >= len(items) or items[pos][0] < indent:
            return None, pos
        is_list = items[pos][1].startswith("- ")
        if is_list:
            out_list: list[Any] = []
            while pos < len(items):
                if items[pos][0] == 10**9 or not items[pos][1]:
                    pos += 1
                    continue
                ind, text_line, _raw = items[pos]
                if ind != indent or not text_line.startswith("- "):
                    break
                rest = text_line[2:].strip()
                pos += 1
                if not rest:
                    child, pos = parse_block(pos, indent + 2)
                    out_list.append(child)
                    continue
                kv = _yaml_key(rest)
                if kv is not None:
                    k, v = kv
                    obj: dict[str, Any] = {}
                    if v in ("|", "|-", "|+", ">", ">-"):
                        block, pos = read_block(pos, indent + 2)
                        obj[k] = block
                    elif v:
                        obj[k] = _yaml_scalar(v)
                    else:
                        child, pos = parse_block(pos, indent + 2)
                        obj[k] = child
                    # Merge following sibling keys at deeper indent into this list-map item.
                    while pos < len(items) and items[pos][0] > indent and not items[pos][1].startswith("- "):
                        if items[pos][0] == 10**9 or not items[pos][1]:
                            pos += 1
                            continue
                        kv2 = _yaml_key(items[pos][1])
                        if kv2 is None:
                            pos += 1
                            continue
                        k2, v2 = kv2
                        child_indent = items[pos][0]
                        pos += 1
                        if v2 in ("|", "|-", "|+", ">", ">-"):
                            block, pos = read_block(pos, child_indent + 2)
                            obj[k2] = block
                        elif v2:
                            obj[k2] = _yaml_scalar(v2)
                        else:
                            child, pos = parse_block(pos, child_indent + 2)
                            obj[k2] = child
                    out_list.append(obj)
                else:
                    out_list.append(_yaml_scalar(rest))
            return out_list, pos
        out_map: dict[str, Any] = {}
        while pos < len(items):
            if items[pos][0] == 10**9 or not items[pos][1]:
                pos += 1
                continue
            ind, text_line, _raw = items[pos]
            if ind < indent:
                break
            if ind > indent:
                # Unexpected deeper line; consume defensively.
                pos += 1
                continue
            if text_line.startswith("- "):
                break
            kv = _yaml_key(text_line)
            if kv is None:
                pos += 1
                continue
            key, val = kv
            pos += 1
            if val in ("|", "|-", "|+", ">", ">-"):
                block, pos = read_block(pos, indent)
                out_map[key] = block
            elif val == "":
                nxt = _skip_trivia(pos)
                if nxt < len(items) and items[nxt][0] > indent:
                    child, pos = parse_block(pos, items[nxt][0])
                else:
                    child = None
                out_map[key] = child if child is not None else {}
            else:
                out_map[key] = _yaml_scalar(val)
        return out_map, pos

    def read_block(pos: int, min_indent: int) -> tuple[str, int]:
        # Collect raw lines until a non-blank line with indent < min_indent (or a non-block comment).
        collected: list[tuple[int, str]] = []
        block_indent: int | None = None
        while pos < len(items):
            ind, stripped, raw = items[pos]
            if ind == 10**9:
                collected.append((10**9, ""))
                pos += 1
                continue
            if stripped == "" and raw.strip().startswith("#") and block_indent is None and ind >= min_indent:
                block_indent = ind
            if block_indent is None:
                if ind < min_indent:
                    break
                block_indent = ind
            elif ind < block_indent:
                break
            collected.append((ind, raw))
            pos += 1
        # Drop trailing blanks.
        while collected and collected[-1][0] == 10**9:
            collected.pop()
        base = block_indent if block_indent is not None else min_indent
        lines_out: list[str] = []
        for ind, raw in collected:
            if ind == 10**9:
                lines_out.append("")
            else:
                lines_out.append(raw[base:] if len(raw) >= base else raw.lstrip())
        # A comment-only raw line has indent measured from its raw text; recompute lines that
        # were stored with stripped="" but real indent (raw lines are intact).
        return "\n".join(lines_out) + ("\n" if collected else ""), pos

    parsed, _ = parse_block(0, 0)
    return parsed if parsed is not None else {}


def _mini_yaml_dump(data: Any, indent: int = 0) -> str:
    pad = " " * indent

    def scalar_text(value: Any) -> str:
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        text = str(value)
        if text == "":
            return "''"
        needs_quote = (
            text.strip() != text
            or text[0] in "-?:,[]{}#&*!|>'\"%@`"
            or ": " in text
            or " #" in text
            or "\n" in text
            or text.lower() in ("true", "false", "null", "~", "yes", "no", "on", "off")
        )
        if needs_quote:
            return json.dumps(text, ensure_ascii=False)
        return text

    lines: list[str] = []
    if isinstance(data, dict):
        if not data:
            return "{}" if indent == 0 else "{}"
        for key, value in data.items():
            k = scalar_text(key)
            if isinstance(value, dict):
                if value:
                    lines.append(f"{pad}{k}:")
                    lines.append(_mini_yaml_dump(value, indent + 2))
                else:
                    lines.append(f"{pad}{k}: {{}}")
            elif isinstance(value, list):
                if not value:
                    lines.append(f"{pad}{k}: []")
                else:
                    lines.append(f"{pad}{k}:")
                    for item in value:
                        if isinstance(item, (dict, list)) and item:
                            lines.append(f"{pad}  -")
                            lines.append(_mini_yaml_dump(item, indent + 4))
                        else:
                            lines.append(f"{pad}  - {scalar_text(item)}")
            elif isinstance(value, str) and "\n" in value:
                lines.append(f"{pad}{k}: |-")
                for sub in value.split("\n"):
                    # Drop one trailing empty split line artifact only if value ended with newline?
                    lines.append(f"{pad}  {sub}" if sub else "")
                if value.endswith("\n") and lines and lines[-1] == "":
                    lines.pop()
            else:
                lines.append(f"{pad}{k}: {scalar_text(value)}")
        return "\n".join(lines)
    if isinstance(data, list):
        if not data:
            return "[]"
        for item in data:
            if isinstance(item, dict) and item:
                body = _mini_yaml_dump(item, indent + 2).split("\n")
                lines.append(f"{pad}- {body[0].strip()}")
                lines.extend(body[1:])
            else:
                lines.append(f"{pad}- {scalar_text(item)}")
        return "\n".join(lines)
    return str(data)


def _fallback_yaml_load(raw: str) -> Any:
    try:
        return _mini_yaml_load(raw)
    except Exception:
        try:
            return json.loads(raw)
        except Exception:
            return None


def yaml_load_text(text: str, default: Any = None) -> Any:
    """Parse YAML (host ``hermes_yaml`` -> PyYAML -> built-in subset parser)."""
    raw = str(text or "")
    if not raw.strip():
        return default
    try:
        sdk = plugin_module("_host.sdk_compat")
        if callable(getattr(sdk, "yaml_safe_load", None)) and sdk.yaml_available():
            data = sdk.yaml_safe_load(raw)
            return default if data is None else data
    except Exception:
        pass
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(raw)
        return default if data is None else data
    except Exception:
        pass
    try:
        data = json.loads(raw)
        return default if data is None else data
    except Exception:
        pass
    data = _fallback_yaml_load(raw)
    return default if data is None else data


def yaml_dump_text(data: Any) -> str:
    """Render YAML (host writer -> PyYAML -> built-in subset writer)."""
    try:
        sdk = plugin_module("_host.sdk_compat")
        if callable(getattr(sdk, "yaml_safe_dump", None)) and sdk.yaml_available():
            try:
                out = sdk.yaml_safe_dump(data, sort_keys=False)
            except TypeError:
                out = sdk.yaml_safe_dump(data)
            if out:
                return out
    except Exception:
        pass
    try:
        import yaml  # type: ignore

        out = yaml.safe_dump(data, default_flow_style=False, sort_keys=False)
        if out:
            return str(out)
    except Exception:
        pass
    try:
        out = _mini_yaml_dump(data, 0)
        if isinstance(out, str) and out:
            return out + "\n"
    except Exception:
        pass
    import json

    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def realpath_str(path: str | os.PathLike[str]) -> str:
    try:
        return os.path.realpath(os.fspath(path))
    except OSError:
        return os.path.abspath(os.fspath(path))


def norm_compare(path: str | os.PathLike[str]) -> str:
    """Case-folded realpath comparison key (Windows volumes are case-insensitive)."""
    return os.path.normcase(realpath_str(path))


def read_text_safe(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def write_text_safe(path: Path, text: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(text), encoding="utf-8")
        return True
    except OSError:
        return False

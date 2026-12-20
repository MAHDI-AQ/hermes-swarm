#!/usr/bin/env python3
"""Install, verify, or remove the Hermes Swarm plugin halves.

    python scripts/install.py            # copy plugin (with bundled skills) and desktop into $HERMES_HOME & enable
    python scripts/install.py --dry-run  # show the plan, touch nothing
    python scripts/install.py --verify   # verify SHA-256 parity, manifests, config, versions, namespaces, imports
    python scripts/install.py --uninstall
    python scripts/install.py --lifecycle [--hermes-home DIR] [--require-hermes-cli]
        # clean-profile lifecycle parity with ``hermes plugins``: cold install -> --verify ->
        # enable -> config -> idle-tasks -> update (re-install) -> remove, asserting that
        # plugin_data_dir("hermes-swarm") survives the removal intact.

Exit codes:
    0 — success
    1 — verification or fatal error
    2 — DEPENDENCY_MISSING: PyYAML cannot be imported (nothing was changed)
    3 — PARTIAL_LOCKED: one or more target files were locked on Windows (existing sibling files left intact)

Leftovers from a crashed run (INS-08)
------------------------------------
A run killed inside its swap window leaves ``hermes-swarm.old-<pid>`` (or
``.hermes-swarm.staging-<pid>``) next to the target. That is a *second* manifest with
key ``hermes-swarm``, and plugin discovery can resolve the stale copy as the winner —
a silent downgrade to the previous release. Install, ``--verify`` and ``--uninstall``
therefore sweep those siblings at startup: a tree whose owner pid is gone is
quarantined into ``$HERMES_HOME/.hermes-swarm-quarantine`` and deleted (a typed
``warn: [STALE_SWAP_TREE_REAPED]`` line names it), while a tree owned by a *running*
process is never touched (``warn: [STALE_SWAP_TREE_LIVE]``). ``--verify`` fails — with
both manifest paths and versions named — whenever more than one ``hermes-swarm``
manifest resolves under ``<home>/plugins``; a run that repairs the tree still exits 1
and asks for a confirming re-run. A real install that cannot reach a single manifest
exits 3 rather than reporting success next to a stale copy.

Fatal errors are printed as a typed, actionable envelope on stderr — never a raw
traceback::

    install: FAILED [HOME_NOT_WRITABLE]
      what: cannot create the Hermes home …
      path: …
      cause: PermissionError: [Errno 13] … (EACCES)
      fix: grant write access (chmod u+w) …

The same guarantee holds for the gates this script shells out to: a child that
dies on a missing module is reported as ``DEPENDENCY_MISSING`` rather than having
its traceback echoed.

The config edit is line-based on purpose: config.yaml carries comments and a
round-trip through a YAML dumper would destroy them. The file is read as UTF-8
with an optional BOM (``utf-8-sig``) and written back with the same BOM, so a
BOM before the first ``plugins:`` key can never append a duplicate block. Every
write is backed up to config.yaml.bak-hermes-swarm and validated with
yaml.safe_load afterwards — if the result does not parse (or would contain a
duplicate top-level key), the backup is restored and the script exits 1.

Rewriting ``plugins.enabled`` / ``plugins.disabled`` is lossless too (INS-03): a
trailing ``# comment`` on the edited key moves with it, and an empty list stays
``[]`` — it is never collapsed to a bare key that ``yaml.safe_load`` reads as
``None``.
"""

from __future__ import annotations

import argparse
import codecs
import errno
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

try:
    import yaml  # type: ignore[import-not-found]
except ModuleNotFoundError:  # main() prints the typed dependency envelope
    yaml = None  # type: ignore[assignment]

# When PyYAML is absent this is empty, so `except _YAML_ERROR` below catches
# nothing instead of itself raising AttributeError on `yaml.YAMLError`.
_YAML_ERROR: tuple[type[BaseException], ...] = (yaml.YAMLError,) if yaml is not None else ()

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _prereq  # noqa: E402  (sibling recovery-script preflight)
PLUGIN_SRC = ROOT / "packages" / "plugin"
DESKTOP_SRC = ROOT / "packages" / "desktop"
SKILLS_SRC = PLUGIN_SRC / "skills"
ID = "hermes-swarm"
MANIFEST_FILENAME = ".install-manifest.json"
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PARTIAL_LOCKED = 3

UTF8_BOM = codecs.BOM_UTF8


class InstallFailure(SystemExit):
    """A typed, actionable install failure.

    Subclasses ``SystemExit`` so existing callers that expect ``SystemExit`` keep
    working, while ``main()`` catches it and prints a stable envelope instead of
    a raw traceback::

        install: FAILED [ERROR_CODE]
          what: <human sentence>
          path: <path involved>
          cause: <underlying error, if any>
          fix: <what the user can do>

    ``error_code`` is the typed identifier (``HOME_NOT_WRITABLE``,
    ``CONFIG_READ_ONLY``, …); ``rc`` is the process exit status.
    """

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        path: str | Path | None = None,
        cause: str = "",
        fix: str = "",
        rc: int = EXIT_ERROR,
    ) -> None:
        super().__init__(rc)
        self.error_code = error_code
        self.message = message
        self.path = str(path) if path is not None else ""
        self.cause = cause
        self.fix = fix
        self.rc = rc

    def __str__(self) -> str:  # pragma: no cover - defensive
        return f"[{self.error_code}] {self.message}"


def _oserror_detail(exc: BaseException) -> str:
    """One-line cause text: ``PermissionError: [Errno 13] … (EACCES)``."""
    symbol = ""
    if isinstance(exc, OSError) and exc.errno:
        symbol = f" ({errno.errorcode.get(exc.errno, exc.errno)})"
    return f"{type(exc).__name__}: {exc}{symbol}"


def _report_failure(exc: InstallFailure) -> int:
    """Print the stable failure envelope to stderr and return its exit code."""
    print(f"install: FAILED [{exc.error_code}]", file=sys.stderr)
    print(f"  what: {exc.message}", file=sys.stderr)
    if exc.path:
        print(f"  path: {exc.path}", file=sys.stderr)
    if exc.cause:
        print(f"  cause: {exc.cause}", file=sys.stderr)
    if exc.fix:
        print(f"  fix: {exc.fix}", file=sys.stderr)
    return exc.rc


def _failure_from_oserror(exc: OSError, home: Path) -> InstallFailure:
    """Convert a stray filesystem error into a typed failure with a remedy."""
    path = exc.filename or home
    if isinstance(exc, PermissionError):
        return InstallFailure(
            "HOME_NOT_WRITABLE",
            f"permission denied while installing into {home}",
            path=path,
            cause=_oserror_detail(exc),
            fix=(
                "make the Hermes home writable (chmod u+w / clear the read-only flag), "
                "remount it read-write, or pass a writable --hermes-home / set $HERMES_HOME"
            ),
        )
    return InstallFailure(
        "FILESYSTEM_ERROR",
        f"filesystem error while installing into {home}",
        path=path,
        cause=_oserror_detail(exc),
        fix="check free space, permissions and open handles, then re-run scripts/install.py",
    )


def _permission_detail(path: Path) -> str:
    try:
        return f"mode {stat.S_IMODE(path.stat().st_mode):04o}"
    except OSError:
        return "mode unavailable"


def preflight_home(home: Path) -> None:
    """Fail fast with a typed error when *home* cannot possibly be installed into.

    Runs before any copy so a read-only or non-directory home never leaves a
    half-written install behind. Non-destructive: only ``stat``/``access`` calls.
    """
    anchor = home
    while not anchor.exists():
        parent = anchor.parent
        if parent == anchor:
            break
        anchor = parent

    if anchor.exists() and not anchor.is_dir():
        raise InstallFailure(
            "HOME_NOT_A_DIRECTORY",
            f"cannot create the Hermes home {home}",
            path=anchor,
            cause="a file exists where a directory is required",
            fix="remove or rename that file, or pass another --hermes-home / $HERMES_HOME",
        )
    if anchor.exists() and not os.access(str(anchor), os.W_OK):
        raise InstallFailure(
            "HOME_NOT_WRITABLE",
            f"cannot create the Hermes home {home}: {anchor} is not writable",
            path=anchor,
            cause=f"write access denied ({_permission_detail(anchor)})",
            fix=(
                "grant write access (chmod u+w), remount the filesystem read-write, "
                "or pass a writable --hermes-home / set $HERMES_HOME"
            ),
        )

    cfg = home / "config.yaml"
    if cfg.exists() and not os.access(str(cfg), os.W_OK):
        raise InstallFailure(
            "CONFIG_READ_ONLY",
            f"cannot update {cfg}: the file is read-only",
            path=cfg,
            cause=f"write access denied ({_permission_detail(cfg)})",
            fix="clear the read-only flag (chmod u+w config.yaml) or choose another --hermes-home",
        )
    if cfg.exists():
        # Fail before any copy when the edit could only make corruption worse.
        text, _had_bom, _raw = _read_config(cfg)
        _assert_no_duplicate_top_level_keys(text, cfg)

_COMMON_IGNORE_PATTERNS = (
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".pytest_cache",
    "tests",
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
PLUGIN_IGNORE = shutil.ignore_patterns(*_COMMON_IGNORE_PATTERNS)
DESKTOP_IGNORE = shutil.ignore_patterns(*_COMMON_IGNORE_PATTERNS, "src")
# Backwards-compatible default ignore (no longer strips ``src`` from non-desktop trees).
IGNORE = PLUGIN_IGNORE


def _ignore_for_source(src: Path):
    """Scope the ``src`` ignore strictly to the desktop bundle tree, never ``PLUGIN_SRC``."""
    try:
        if src.resolve() == DESKTOP_SRC.resolve():
            return DESKTOP_IGNORE
    except OSError:
        pass
    if src.name == "desktop" and (src / "plugin.js").is_file() and (src / "build.mjs").is_file():
        return DESKTOP_IGNORE
    return PLUGIN_IGNORE
PRUNE_ON_INSTALL = frozenset({".pytest_cache", "tests", ".plugin-under-test.mjs", ".sdk-stub.mjs", ".DS_Store"})
BRIDGE_DIRS = ("hermes-swarm-bridge", "antigravity-hermes-bridge")
QUARANTINE_DIRNAME = ".hermes-swarm-quarantine"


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


def _parse_flow_items(inner: str) -> list[str]:
    """Items of a YAML flow sequence body (the text between ``[`` and ``]``).

    Quotes are respected so ``["a,b", c]`` stays two items, and each item is
    unquoted the way the block-list writer re-emits it.
    """
    chunks: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    for ch in inner:
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        if ch == "," and not in_single and not in_double:
            chunks.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    chunks.append("".join(buf))
    items: list[str] = []
    for chunk in chunks:
        value = chunk.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if value:
            items.append(value)
    return items


def _list_line_parts(line: str, key: str) -> tuple[str, str] | None:
    """``(value, trailing_comment)`` for a ``  <key>:`` line inside ``plugins:``.

    ``value`` is everything between the colon and an unquoted ``#``; the comment
    keeps its original leading whitespace so it can be re-emitted verbatim. That
    is what stops a rewrite from silently deleting a hand-written comment.
    """
    match = re.match(rf"^  {re.escape(key)}:(.*)$", line.rstrip(_EOL))
    if not match:
        return None
    return _split_yaml_comment(match.group(1))


def _block_item(line: str) -> str:
    """Value of a ``    - value`` block-list line, or ``""`` for anything else.

    A trailing ``# comment`` on the item is split off, so ``- hermes-swarm  # x``
    still compares equal to ``hermes-swarm``.
    """
    stripped = line.strip()
    if not stripped.startswith("- "):
        return ""
    value, _comment = _split_yaml_comment(stripped[2:])
    return value.strip().strip("'\"")


def _ensure_plugins_structure(text: str) -> str:
    """Idempotently ensure ``plugins:``, ``  enabled:``, and ``  disabled:`` exist.

    Lossless by contract:

    * a non-empty flow list (``enabled: [a, b]``) is expanded to a block list and
      its trailing ``# comment`` moves onto the key line instead of disappearing;
    * an empty list stays ``enabled: []`` — it is never rewritten to a bare
      ``enabled:``, which ``yaml.safe_load`` reads back as ``None``;
    * a list that is already in block form is left byte-for-byte alone.
    """
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    bounds = _blocks(lines)
    if bounds is None:
        if lines and lines[-1].strip():
            lines.append("\n")
        lines.extend(["plugins:\n", "  enabled: []\n", "  disabled: []\n"])
        return "".join(lines)

    start, end = bounds
    # Normalize inline empty mapping `plugins: {}` while preserving inline comments
    m_empty = re.match(r"^plugins:\s*\{\s*\}(\s*(?:#.*)?)$", lines[start].rstrip(_EOL))
    if m_empty:
        lines[start] = f"plugins:{m_empty.group(1)}\n"

    present: dict[str, bool] = {"enabled": False, "disabled": False}
    expanded_lines: list[str] = []
    for idx, line in enumerate(lines):
        replacement: list[str] | None = None
        if start < idx < end:
            for key in ("enabled", "disabled"):
                parts = _list_line_parts(line, key)
                if parts is None:
                    continue
                present[key] = True
                value, comment = parts
                stripped = value.strip()
                if stripped.startswith("[") and stripped.endswith("]"):
                    items = _parse_flow_items(stripped[1:-1])
                    if items:
                        replacement = [f"  {key}:{comment}\n", *(f"    - {item}\n" for item in items)]
                break
        expanded_lines.extend(replacement if replacement is not None else [line])

    lines = expanded_lines
    bounds = _blocks(lines)
    assert bounds is not None
    start, end = bounds
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    additions = [f"  {key}: []\n" for key in ("enabled", "disabled") if not present[key]]
    if additions:
        lines[insert_at:insert_at] = additions
    return "".join(lines)


def _list_bounds(lines: list[str], key: str) -> tuple[int, int, list[str] | None] | None:
    """``(key_idx, end_idx, flow_items)`` for ``  <key>:`` inside ``plugins:``.

    ``end_idx`` is exclusive. ``flow_items`` is ``None`` for a block list (the
    items live on the following ``    - x`` lines) and the parsed item list for
    an inline flow list (``<key>: []`` included, as ``[]``).
    """
    bounds = _blocks(lines)
    if bounds is None:
        return None
    start, end = bounds
    for i in range(start, end):
        parts = _list_line_parts(lines[i], key)
        if parts is None:
            continue
        value = parts[0].strip()
        if value.startswith("[") and value.endswith("]"):
            return i, i + 1, _parse_flow_items(value[1:-1])
        if value in ("", "~", "null", "Null", "NULL"):
            j = i + 1
            while j < end and lines[j].startswith("    - "):
                j += 1
            return i, j, None
        return None  # some other shape (scalar/mapping): never rewrite it
    return None


def _list_items(lines: list[str], key: str) -> list[str]:
    found = _list_bounds(lines, key)
    if found is None:
        return []
    i, j, flow = found
    if flow is not None:
        return list(flow)
    return [item for item in (_block_item(line) for line in lines[i + 1 : j]) if item]


def _list_insert(lines: list[str], key: str, item: str) -> list[str]:
    """Append *item* to ``<key>`` exactly once.

    A flow list or an empty block list is written back in block form, which keeps
    the key a list (never a null) and keeps its inline comment on the key line.
    """
    found = _list_bounds(lines, key)
    if found is None:
        return lines
    i, j, flow = found
    current = _list_items(lines, key)
    if item in current:
        return lines
    comment = (_list_line_parts(lines[i], key) or ("", ""))[1]
    if flow is not None or not current:
        lines[i:j] = [f"  {key}:{comment}\n"] + [f"    - {value}\n" for value in [*current, item]]
        return lines
    lines.insert(j, f"    - {item}\n")
    return lines


def _list_remove(lines: list[str], key: str, item: str) -> list[str]:
    """Remove *item* from ``<key>``; an emptied list becomes ``[]``, never null."""
    found = _list_bounds(lines, key)
    if found is None:
        return lines
    i, j, flow = found
    current = _list_items(lines, key)
    kept = [value for value in current if value != item]
    if len(kept) == len(current):
        return lines
    comment = (_list_line_parts(lines[i], key) or ("", ""))[1]
    if flow is not None:
        inner = ", ".join(kept)
        lines[i] = f"  {key}: [{inner}]{comment}\n"
        return lines
    if kept:
        lines[i + 1 : j] = [line for line in lines[i + 1 : j] if _block_item(line) != item]
        return lines
    lines[i:j] = [f"  {key}: []{comment}\n"]
    return lines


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


def _strip_bom(text: str) -> str:
    """Drop one leading U+FEFF so block matching sees ``plugins:`` on line 1."""
    return text[1:] if text.startswith("\ufeff") else text


def _apply_dominant_eol(updated: str, original: str) -> str:
    """Keep the file's line endings: inserted lines must not mix LF into CRLF text."""
    crlf = original.count("\r\n")
    lf_only = original.count("\n") - crlf
    if crlf > lf_only:
        return re.sub(r"(?<!\r)\n", "\r\n", updated)
    return updated


def _duplicate_top_level_keys(text: str) -> list[str]:
    """Top-level mapping keys that appear more than once (YAML last-wins trap)."""
    try:
        node = yaml.compose(text)
    except yaml.YAMLError:
        return []
    if not isinstance(node, yaml.MappingNode):
        return []
    counts: dict[str, int] = {}
    for key_node, _value_node in node.value:
        if isinstance(key_node, yaml.ScalarNode):
            key = str(key_node.value)
            counts[key] = counts.get(key, 0) + 1
    return sorted(key for key, count in counts.items() if count > 1)


def _assert_no_duplicate_top_level_keys(text: str, cfg: Path) -> None:
    """Refuse to write a config with duplicate top-level mappings (silent data loss)."""
    duplicates = _duplicate_top_level_keys(text)
    if duplicates:
        raise InstallFailure(
            "DUPLICATE_YAML_KEY",
            f"refusing to write {cfg}: duplicate top-level key(s): {', '.join(duplicates)}",
            path=cfg,
            cause=(
                "YAML loaders keep only the last duplicate mapping, silently dropping "
                "the earlier one (e.g. a second `plugins:` block)"
            ),
            fix=(
                "merge the duplicate block(s) into one and re-run; if this came from a "
                "previous BOM install, restore config.yaml.bak-hermes-swarm first"
            ),
        )


def _read_config(cfg: Path) -> tuple[str, bool, bytes]:
    """Return ``(text_without_bom, had_bom, raw_bytes)`` for an existing config."""
    try:
        raw = cfg.read_bytes()
    except OSError as exc:
        raise InstallFailure(
            "CONFIG_UNREADABLE",
            f"cannot read {cfg}",
            path=cfg,
            cause=_oserror_detail(exc),
            fix="check file permissions on config.yaml, or choose another --hermes-home",
        ) from None
    had_bom = raw.startswith(UTF8_BOM)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InstallFailure(
            "CONFIG_NOT_UTF8",
            f"{cfg} is not valid UTF-8 (invalid byte at offset {exc.start})",
            path=cfg,
            cause=_oserror_detail(exc),
            fix="re-save config.yaml as UTF-8, then re-run scripts/install.py",
        ) from None
    return text, had_bom, raw


def enable_plugin(text: str) -> str:
    text = _strip_bom(text)
    text = _ensure_plugins_structure(text)
    lines = text.splitlines(keepends=True)
    lines = _list_insert(lines, "enabled", ID)
    lines = _list_remove(lines, "disabled", ID)
    return _ensure_allow_gateway_injection("".join(lines))


def disable_plugin(text: str) -> str:
    text = _strip_bom(text)
    lines = text.splitlines(keepends=True)
    if _blocks(lines) is None:
        return text
    lines = _list_remove(lines, "enabled", ID)
    lines = _list_insert(lines, "disabled", ID)
    return "".join(lines)


def patch_config(home: Path, enable: bool, dry: bool) -> None:
    """Enable/disable ``hermes-swarm`` in ``config.yaml`` without losing other plugins.

    The file is read as UTF-8 with an optional BOM (``utf-8-sig``) and written
    back with the same BOM, so a BOM before the first ``plugins:`` key can never
    masquerade as a missing block and append a duplicate one. Duplicate
    top-level keys are refused before writing, because a YAML loader would
    silently keep only the last one.
    """
    cfg = home / "config.yaml"
    if not cfg.exists():
        if not enable:
            print(f"config: {cfg} not present (nothing to disable)")
            return
        original = ""
        had_bom = False
        original_bytes = b""
    else:
        original, had_bom, original_bytes = _read_config(cfg)
    updated = enable_plugin(original) if enable else disable_plugin(original)
    if updated == original:
        print("config: already in the requested state")
        return
    updated = _apply_dominant_eol(updated, original)
    _assert_no_duplicate_top_level_keys(updated, cfg)
    try:
        parsed = yaml.safe_load(updated)
        if not isinstance(parsed, dict):
            raise ValueError("top-level YAML must be a mapping")
    except Exception as exc:  # noqa: BLE001
        raise InstallFailure(
            "CONFIG_INVALID_YAML",
            f"refusing to write {cfg}: the edited YAML does not parse",
            path=cfg,
            cause=_oserror_detail(exc) if isinstance(exc, OSError) else f"{type(exc).__name__}: {exc}",
            fix="fix the YAML by hand (or restore config.yaml.bak-hermes-swarm), then re-run",
        ) from None
    if dry:
        print(f"config: would {'enable' if enable else 'disable'} {ID} in {cfg}")
        return

    try:
        cfg.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InstallFailure(
            "HOME_NOT_WRITABLE",
            f"cannot create {cfg.parent}",
            path=cfg.parent,
            cause=_oserror_detail(exc),
            fix="grant write access to the Hermes home (chmod u+w) or choose another --hermes-home",
        ) from None

    backup: Path | None = None
    had_original = cfg.exists()
    if had_original:
        backup = cfg.with_suffix(".yaml.bak-hermes-swarm")
        try:
            backup.write_bytes(original_bytes)
        except OSError as exc:
            raise InstallFailure(
                "CONFIG_BACKUP_FAILED",
                f"cannot write the config backup {backup}",
                path=backup,
                cause=_oserror_detail(exc),
                fix="clear the read-only flag on the backup path or remove the old backup, then re-run",
            ) from None

    payload = (UTF8_BOM if had_bom else b"") + updated.encode("utf-8")
    try:
        cfg.write_bytes(payload)
        written_text = cfg.read_bytes().decode("utf-8-sig")
        reparsed = yaml.safe_load(written_text)
        if not isinstance(reparsed, dict):
            raise ValueError("written YAML did not re-parse as a mapping")
    except Exception as exc:  # noqa: BLE001
        restored = False
        if had_original and backup is not None and backup.exists():
            try:
                cfg.write_bytes(backup.read_bytes())
                restored = True
            except OSError:
                restored = False
        else:
            try:
                cfg.unlink(missing_ok=True)
                restored = True
            except OSError:
                restored = False
        remedy = "restored the backup" if restored else "could not restore the backup — restore it by hand"
        raise InstallFailure(
            "CONFIG_WRITE_VALIDATION_FAILED",
            f"config write validation failed ({remedy})",
            path=cfg,
            cause=_oserror_detail(exc) if isinstance(exc, OSError) else f"{type(exc).__name__}: {exc}",
            fix="inspect config.yaml and config.yaml.bak-hermes-swarm, fix permissions/YAML, then re-run",
        ) from None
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


# ---------------------------------------------------------------- stale swap leftovers (INS-08)

# A crashed run can leave ``<ID>.old-<pid>`` / ``.<ID>.staging-<pid>`` next to a swap
# target, or ``<file>.new-<pid>`` inside one. Two manifests with key ``hermes-swarm``
# then coexist under ``<home>/plugins`` and plugin discovery resolves the stale copy
# as the winner — a silent downgrade that a green ``--verify`` used to hide.
_LEFTOVER_RE = re.compile(r"^(?P<dot>\.)?(?P<base>.+?)\.(?P<kind>old|staging|new)-(?P<pid>\d+)$")


class SwapLeftover(NamedTuple):
    """A file or directory a crashed (or concurrent) installer left beside its target."""

    path: Path
    kind: str
    pid: int
    live: bool

    def rel(self, home: Path) -> str:
        try:
            return self.path.relative_to(home).as_posix()
        except ValueError:
            return str(self.path)


def _pid_alive(pid: int) -> bool | None:
    """True/False when knowable, ``None`` when the probe itself is inconclusive.

    Mirrors ``scripts/uninstall.py:_pid_alive`` so both halves agree on what "live"
    means. Callers treat ``None`` as alive: a tree is never deleted on an
    inconclusive probe.
    """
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
        except Exception:  # noqa: BLE001 - a probe that cannot run is inconclusive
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
    """Basename of the process image, or ``""`` when it cannot be read."""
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
    except Exception:  # noqa: BLE001 - an unreadable image name is just "unknown"
        return ""


def _owner_alive(pid: int) -> bool:
    """True when *pid* is a running process that could still own a swap tree.

    A live pid whose image is not Python/Hermes is a *reused* pid number, so the tree
    is stale: otherwise a recycled pid would hide a duplicate manifest forever. An
    inconclusive probe counts as alive — a tree is never deleted on a guess.
    """
    alive = _pid_alive(pid)
    if alive is None:
        return True
    if alive is False:
        return False
    if os.name == "nt":
        image = _windows_image_name(pid).lower()
        if image and not any(token in image for token in ("python", "hermes")):
            return False  # the pid number now belongs to an unrelated process
    return True


def _swap_target_names() -> set[str]:
    """Base names whose ``.old-<pid>`` / ``.staging-<pid>`` siblings belong to us."""
    return {ID, *(d.name for d in discover_skill_dirs())}


def _installed_targets(home: Path) -> list[Path]:
    return [
        home / "plugins" / ID,
        home / "desktop-plugins" / ID,
    ]


def _is_legacy_bundled_skill_copy(skill_dir: Path, expected_name: str) -> bool:
    """True when ``$HERMES_HOME/skills/<expected_name>`` is a legacy copy written by this plugin.

    Bundled skills live inside ``plugins/hermes-swarm/skills/`` and are registered natively via
    ``ctx.register_skill(...)`` as ``hermes-swarm:<name>``. A bare copy in ``$HERMES_HOME/skills/swarm``
    creates a filesystem skill ``/swarm`` that collides with the ``/swarm`` plugin slash command and
    reclassifies it under SKILLS instead of COMMANDS in Hermes Desktop. Only remove directories we
    clearly own (our ``.install-manifest.json`` or a ``SKILL.md`` naming ``<expected_name>`` with
    ``hive_`` references) so an unrelated user skill is never touched.
    """
    if not skill_dir.is_dir():
        return False
    if (skill_dir / MANIFEST_FILENAME).is_file():
        return True
    md = skill_dir / "SKILL.md"
    if not md.is_file():
        return False
    try:
        head = md.read_text(encoding="utf-8", errors="replace")[:4000]
    except OSError:
        return False
    return bool(re.search(rf"^name:\s*{re.escape(expected_name)}\s*$", head, re.MULTILINE) and "hive_" in head)


def reap_legacy_skill_copies(home: Path, *, dry: bool = False) -> tuple[list[Path], list[str]]:
    """Remove legacy duplicate copies of bundled skills from ``$HERMES_HOME/skills/``."""
    removed: list[Path] = []
    locked: list[str] = []
    for sdir in discover_skill_dirs():
        legacy = home / "skills" / sdir.name
        if not _is_legacy_bundled_skill_copy(legacy, sdir.name):
            continue
        rel = f"skills/{sdir.name}"
        if dry:
            print(
                f"files: would remove legacy duplicate {rel} "
                f"(served natively as {ID}:{sdir.name} from plugins/{ID}/skills/{sdir.name})"
            )
            continue
        residue = _quarantine_and_remove(home, legacy)
        if residue:
            locked.extend(f"legacy-skill:{sdir.name}:{r}" for r in residue)
            print(
                f"warn: [LEGACY_SKILL_LOCKED] could not remove duplicate {rel}: {', '.join(residue)}",
                file=sys.stderr,
            )
        else:
            removed.append(legacy)
            print(
                f"files: removed legacy duplicate {rel} "
                f"(served natively as {ID}:{sdir.name} from plugins/{ID}/skills/{sdir.name})"
            )
    return removed, locked


def find_swap_leftovers(home: Path) -> list[SwapLeftover]:
    """Every crashed-run artifact beside (or inside) a target, annotated with liveness."""
    names = _swap_target_names()
    found: list[SwapLeftover] = []
    for root in (home / "plugins", home / "desktop-plugins", home / "skills"):
        if not root.is_dir():
            continue
        try:
            entries = sorted(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            match = _LEFTOVER_RE.match(entry.name)
            if not match or match.group("base") not in names:
                continue
            pid = int(match.group("pid"))
            found.append(SwapLeftover(entry, match.group("kind"), pid, _owner_alive(pid)))
    # A crashed in-place install leaves ``<name>.new-<pid>`` temp files inside a tree.
    for target in _installed_targets(home):
        if not target.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(target):
            for fname in sorted(filenames):
                match = _LEFTOVER_RE.match(fname)
                if not match or match.group("kind") != "new":
                    continue
                pid = int(match.group("pid"))
                found.append(SwapLeftover(Path(dirpath) / fname, "new", pid, _owner_alive(pid)))
    return found


def _quarantine_and_remove(home: Path, path: Path) -> list[str]:
    """Detach *path* into the home quarantine, then delete it there.

    Detaching first means a half-deleted tree never sits at a path plugin discovery
    scans; anything still held stays under the quarantine and is named, never at the
    live path.
    """
    qroot = home / QUARANTINE_DIRNAME
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    qdst = qroot / f"sweep-{stamp}-{os.getpid()}-{path.name}"
    victim = path
    try:
        qroot.mkdir(parents=True, exist_ok=True)
        os.replace(path, qdst)
        victim = qdst
    except OSError:
        victim = path  # rename refused (open handle / cross-device): remove in place
    locked = _rmtree_safe(victim)
    if victim != path and not locked:
        try:
            qroot.rmdir()  # only succeeds when the quarantine is empty again
        except OSError:
            pass
    return locked


def reap_swap_leftovers(home: Path, *, dry: bool = False) -> tuple[list[SwapLeftover], list[str]]:
    """Reap crashed-run swap debris; never touch a tree a live pid owns.

    Returns ``(reaped, locked)`` — the leftovers that were removed and any path that
    could not be deleted (named in the warning). A live owner's tree is reported with
    a typed warning and left byte-for-byte alone: another installer may be inside its
    own rename window and reaps it itself.
    """
    reaped: list[SwapLeftover] = []
    locked: list[str] = []
    for leftover in find_swap_leftovers(home):
        rel = leftover.rel(home)
        if leftover.live:
            print(
                f"warn: [STALE_SWAP_TREE_LIVE] leaving {rel} in place: owner pid {leftover.pid} is running",
                file=sys.stderr,
            )
            continue
        if dry:
            print(f"files: would reap stale {leftover.kind} leftover {rel} (owner pid {leftover.pid} is gone)")
            continue
        residue = _quarantine_and_remove(home, leftover.path)
        if residue:
            locked.extend(residue)
            print(
                f"warn: [STALE_SWAP_TREE_LOCKED] could not fully remove {rel}: {', '.join(residue)}",
                file=sys.stderr,
            )
        else:
            reaped.append(leftover)
            print(
                f"warn: [STALE_SWAP_TREE_REAPED] removed {rel} (owner pid {leftover.pid} is not running)",
                file=sys.stderr,
            )
    for root in (home / "plugins", home / "desktop-plugins", home / "skills"):
        if not dry and root.is_dir():
            _prune_empty_dirs(root)
    return reaped, locked


def plugin_manifests_for_key(home: Path, key: str = ID) -> list[tuple[Path, str]]:
    """``(directory, version)`` for every ``<home>/plugins/*/plugin.yaml`` naming *key*.

    Mirrors what plugin discovery collects: any directory whose manifest name is
    ``hermes-swarm`` — including a stale ``hermes-swarm.old-<pid>`` sibling.
    """
    root = home / "plugins"
    out: list[tuple[Path, str]] = []
    if not root.is_dir() or yaml is None:
        return out
    for manifest in sorted(root.glob("*/plugin.yaml")):
        try:
            data = yaml.safe_load(manifest.read_text(encoding="utf-8-sig")) or {}
        except Exception:  # noqa: BLE001 - a corrupt manifest is reported by other checks
            continue
        if not isinstance(data, dict):
            continue
        name = str(data.get("name") or data.get("id") or "").strip()
        if name == key:
            out.append((manifest.parent, str(data.get("version") or "").strip()))
    return out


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
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise InstallFailure(
            "MANIFEST_WRITE_FAILED",
            f"cannot write the install receipt {manifest_path}",
            path=manifest_path,
            cause=_oserror_detail(exc),
            fix=(
                "clear the read-only flag on the receipt, close Hermes Desktop / gateway "
                "if it holds the file, then re-run scripts/install.py"
            ),
        ) from None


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
        raise InstallFailure(
            "SOURCE_TREE_MISSING",
            f"missing source tree {src}",
            path=src,
            fix="run scripts/install.py from a complete hermes-swarm checkout",
        )
    if dry:
        print(f"files: would copy {src} -> {dst}")
        return []

    pid = os.getpid()
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InstallFailure(
            "HOME_NOT_WRITABLE",
            f"cannot create {dst.parent}",
            path=dst.parent,
            cause=_oserror_detail(exc),
            fix=(
                "grant write access to the Hermes home (chmod u+w), remount it read-write, "
                "or pass a writable --hermes-home / set $HERMES_HOME"
            ),
        ) from None
    staging = dst.parent / f".{dst.name}.staging-{pid}"
    backup_old = dst.parent / f"{dst.name}.old-{pid}"

    # Clean up any leftover temp dirs from a previously aborted same-PID run
    if staging.exists():
        _rmtree_safe(staging)
    if backup_old.exists():
        _rmtree_safe(backup_old)

    # Step 1: Stage complete clean tree + manifest
    try:
        shutil.copytree(src, staging, ignore=_ignore_for_source(src))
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
    except InstallFailure:
        _rmtree_safe(staging)
        raise
    except OSError as exc:
        _rmtree_safe(staging)
        raise InstallFailure(
            "HOME_NOT_WRITABLE" if isinstance(exc, PermissionError) else "INSTALL_COPY_FAILED",
            f"could not copy {src} into {dst}",
            path=getattr(exc, "filename", None) or dst,
            cause=_oserror_detail(exc),
            fix=(
                "check write permissions, free space and open handles under the Hermes home, "
                "then re-run scripts/install.py"
            ),
        ) from None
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
    ignore_fn = _ignore_for_source(target_src)
    if target_src.is_dir():
        src_files = _collect_tree_files(target_src, ignore=ignore_fn, exclude_manifest=True)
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
        dst_files = _collect_tree_files(target_dst, ignore=ignore_fn, exclude_manifest=True)
        extra_files = sorted(set(dst_files.keys()) - set(src_files.keys()))
        for extra_rel in extra_files:
            issues.append(f"unexpected stale file in install ({label}): {extra_rel}")

    return verified_count


def _flatten_locale(node: Any, prefix: str = "", out: dict[str, Any] | None = None) -> dict[str, Any]:
    flat: dict[str, Any] = {} if out is None else out
    if isinstance(node, Mapping):
        for key, value in node.items():
            _flatten_locale(value, f"{prefix}.{key}" if prefix else str(key), flat)
    else:
        flat[prefix] = node
    return flat


def _verify_locale_packs(plugin_dst: Path, manifest: dict[str, Any], issues: list[str]) -> int:
    """Parity check for ``provides_locales``: every declared id ships a text-only YAML
    catalog under ``locales/`` and every catalog carries the same key set as ``en``."""
    raw = (manifest or {}).get("provides_locales")
    if not raw:
        return 0
    entries = raw if isinstance(raw, list) else [raw]
    locales_dir = plugin_dst / "locales"
    verified = 0
    catalogs: dict[str, set[str]] = {}
    for item in entries:
        if isinstance(item, Mapping):
            lid = str(item.get("id") or "").strip().lower()
            rtl_declared = item.get("rtl")
        else:
            lid = str(item or "").strip().lower()
            rtl_declared = None
        if not lid:
            continue
        path = locales_dir / f"{lid}.yaml"
        if not path.is_file():
            issues.append(f"locale parity: provides_locales declares {lid!r} but {path} is missing")
            continue
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            issues.append(f"locale parity: {path.name} failed to parse ({exc})")
            continue
        if doc is None:
            doc = {}
        if not isinstance(doc, dict):
            issues.append(f"locale parity: {path.name} must be a mapping, got {type(doc).__name__}")
            continue
        flat = _flatten_locale(doc)
        bad = sorted(k for k, v in flat.items() if not isinstance(v, str))
        if bad:
            issues.append(f"locale parity: {path.name} has non-text value(s): {', '.join(bad[:5])}")
            continue
        if lid == "ar" and rtl_declared is not True:
            issues.append("locale parity: ar must declare rtl: true in plugin.yaml provides_locales")
            continue
        catalogs[lid] = set(flat)
        verified += 1
    if "en" in catalogs:
        for lid, keys in catalogs.items():
            if lid == "en":
                continue
            missing = sorted(catalogs["en"] - keys)
            extra = sorted(keys - catalogs["en"])
            if missing:
                issues.append(f"locale parity: {lid}.yaml missing keys present in en.yaml: {', '.join(missing[:5])}")
            if extra:
                issues.append(f"locale parity: {lid}.yaml has keys not in en.yaml: {', '.join(extra[:5])}")
    # Wave 29.5: plugin-owned Cockpit catalogs live in ``i18n/<lid>.yaml`` (registered through
    # the public ``ctx.register_locale`` seam) so the host validation of ``locales/`` against the
    # host English core catalog never warns on plugin-owned ``swarm.*`` keys. Same parity rule.
    i18n_dir = plugin_dst / "i18n"
    if i18n_dir.is_dir():
        i18n_catalogs: dict[str, set[str]] = {}
        for item in entries:
            lid = str((item.get("id") if isinstance(item, Mapping) else item) or "").strip().lower()
            if not lid:
                continue
            path = i18n_dir / f"{lid}.yaml"
            if not path.is_file():
                issues.append(f"locale parity: i18n/{lid}.yaml is missing")
                continue
            try:
                doc = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            except Exception as exc:  # noqa: BLE001
                issues.append(f"locale parity: i18n/{path.name} failed to parse ({exc})")
                continue
            if doc is None:
                doc = {}
            if not isinstance(doc, dict):
                issues.append(f"locale parity: i18n/{path.name} must be a mapping, got {type(doc).__name__}")
                continue
            flat = _flatten_locale(doc)
            bad = sorted(k for k, v in flat.items() if not isinstance(v, str))
            if bad:
                issues.append(f"locale parity: i18n/{path.name} has non-text value(s): {', '.join(bad[:5])}")
                continue
            i18n_catalogs[lid] = set(flat)
        if "en" in i18n_catalogs:
            for lid, keys in i18n_catalogs.items():
                if lid == "en":
                    continue
                missing = sorted(i18n_catalogs["en"] - keys)
                extra = sorted(keys - i18n_catalogs["en"])
                if missing:
                    issues.append(f"locale parity: i18n/{lid}.yaml missing keys present in i18n/en.yaml: {', '.join(missing[:5])}")
                if extra:
                    issues.append(f"locale parity: i18n/{lid}.yaml has keys not in i18n/en.yaml: {', '.join(extra[:5])}")
    return verified


def verify_install(home: Path) -> int:
    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID
    skills = discover_skill_dirs()
    issues: list[str] = []

    # INS-08: a crashed run's ``hermes-swarm.old-<pid>`` sibling is a second
    # ``hermes-swarm`` manifest, and plugin discovery can resolve it as the winner —
    # a silent downgrade to the previous release. Snapshot it BEFORE reaping so the
    # run that repairs the tree can never say OK, and never touch a live pid's tree.
    duplicates = plugin_manifests_for_key(home)
    for leftover in find_swap_leftovers(home):
        if leftover.live:
            issues.append(
                f"live process pid {leftover.pid} still owns a stale tree ({leftover.rel(home)}); "
                f"close it and re-run scripts/install.py"
            )
    if len(duplicates) > 1:
        listing = ", ".join(f"{d / 'plugin.yaml'} (version {v or 'unknown'})" for d, v in duplicates)
        issues.append(
            f"duplicate plugin key '{ID}' under {home / 'plugins'}: {listing} — plugin discovery "
            f"can load the stale copy instead of the installed one; re-run scripts/install.py to reap it"
        )
    reaped, reap_locked = reap_swap_leftovers(home)
    for locked_path in reap_locked:
        issues.append(f"stale leftover could not be removed (locked): {locked_path}")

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
    repo_desktop_js = DESKTOP_SRC / "plugin.js"
    if DESKTOP_SRC.is_dir() and not repo_desktop_js.is_file():
        issues.append(f"missing desktop bundle: {repo_desktop_js}")

    for sdir in skills:
        sfile = plugin_dst / "skills" / sdir.name / "SKILL.md"
        if not sfile.is_file():
            issues.append(f"missing bundled skill: {sfile}")
        legacy = home / "skills" / sdir.name
        if _is_legacy_bundled_skill_copy(legacy, sdir.name):
            issues.append(
                f"duplicate legacy skill copy at {legacy} shadows /{sdir.name} command; "
                f"re-run scripts/install.py to remove it"
            )

    # SHA-256 manifest + repo parity verification across plugin (incl. bundled skills) and desktop
    total_verified = 0
    total_verified += _verify_target_tree(plugin_dst, PLUGIN_SRC, "plugin", issues)
    total_verified += _verify_target_tree(desktop_dst, DESKTOP_SRC, "desktop", issues)

    # Version lockstep: plugin.yaml <-> .hermes-package.json <-> skills/*/SKILL.md
    py_yaml_ver = ""
    if (plugin_dst / "plugin.yaml").is_file():
        pdata = yaml.safe_load((plugin_dst / "plugin.yaml").read_text(encoding="utf-8")) or {}
        py_yaml_ver = str(pdata.get("version") or "").strip()
        total_verified += _verify_locale_packs(plugin_dst, pdata, issues)
    pkg_ver = ""
    if (desktop_dst / ".hermes-package.json").is_file():
        try:
            pkg_data = json.loads((desktop_dst / ".hermes-package.json").read_text(encoding="utf-8"))
            pkg_ver = str(pkg_data.get("version") or "").strip()
        except Exception as exc:  # noqa: BLE001
            issues.append(f"corrupt desktop manifest: {desktop_dst / '.hermes-package.json'} ({exc})")
    if py_yaml_ver and pkg_ver and py_yaml_ver != pkg_ver:
        issues.append(f"version mismatch: plugin.yaml={py_yaml_ver} vs .hermes-package.json={pkg_ver}")
    desktop_js = desktop_dst / "plugin.js"
    if desktop_js.is_file():
        try:
            js_head = desktop_js.read_text(encoding="utf-8", errors="replace")
            m_js = re.search(r"PLUGIN_VERSION_FALLBACK\s*=\s*['\"]([^'\"]+)['\"]", js_head)
            js_ver = m_js.group(1).strip() if m_js else ""
        except Exception as exc:  # noqa: BLE001
            js_ver = ""
            issues.append(f"unreadable desktop bundle: {desktop_js} ({exc})")
        if not js_ver:
            issues.append(f"missing embedded version in desktop bundle: {desktop_js}")
        elif py_yaml_ver and js_ver != py_yaml_ver:
            issues.append(f"version mismatch: plugin.yaml={py_yaml_ver} vs desktop/plugin.js={js_ver}")
    for sdir in skills:
        sfile = plugin_dst / "skills" / sdir.name / "SKILL.md"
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
        cdata = yaml.safe_load(cfg.read_text(encoding="utf-8-sig")) or {}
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
        ns_text = f"{proc_ns.stderr or ''}\n{proc_ns.stdout or ''}".strip()
        if proc_ns.returncode != 0 and _prereq.is_dependency_traceback(ns_text):
            # A gate that died on a missing module is not a namespace verdict: report
            # the dependency envelope (exit 2) instead of echoing its traceback.
            raise InstallFailure(
                "DEPENDENCY_MISSING",
                "the tool-namespace gate could not run: a required module is missing",
                path=check_script,
                cause=ns_text.splitlines()[-1] if ns_text else f"exit {proc_ns.returncode}",
                fix=(
                    "install the missing dependency (python -m pip install pyyaml for PyYAML), "
                    "then re-run scripts/install.py --verify"
                ),
                rc=_prereq.EXIT_DEPENDENCY,
            )
        if proc_ns.returncode == 1:
            issues.append(f"tool namespace collision: {ns_text}")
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
            issues.append(f"namespace check failed (rc={proc_ns.returncode}): {ns_text}")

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
        if reaped:
            print(
                f"verify: reaped {len(reaped)} stale leftover(s); "
                f"re-run scripts/install.py --verify to confirm"
            )
        return EXIT_ERROR
    print(
        f"verify: OK (home={home}, version={py_yaml_ver or 'unknown'}, "
        f"files={total_verified}, skills={[s.name for s in skills]})"
    )
    return EXIT_OK


def _delegate_uninstall(home: Path, *, dry_run: bool = False) -> int:
    """Delegate ``--uninstall`` to ``scripts/uninstall.py`` for OPS-07 live-PID / held-file safety."""
    uninstall_path = Path(__file__).resolve().parent / "uninstall.py"
    if not uninstall_path.is_file():
        raise InstallFailure(
            "UNINSTALL_SCRIPT_MISSING",
            f"scripts/uninstall.py not found next to {Path(__file__).name}",
            path=uninstall_path,
            fix="restore scripts/uninstall.py from the repository and re-run",
        )
    spec = importlib.util.spec_from_file_location("_hermes_swarm_uninstall_delegate", uninstall_path)
    if spec is None or spec.loader is None:
        raise InstallFailure(
            "UNINSTALL_LOAD_FAILED",
            f"could not load {uninstall_path}",
            path=uninstall_path,
            fix="check file permissions on scripts/uninstall.py and re-run",
        )
    uninst = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(uninst)
    self_mod = sys.modules.get(__name__)
    if self_mod is not None:
        uninst.install = self_mod
    argv = ["--hermes-home", str(home)]
    if dry_run:
        argv.append("--dry-run")
    rc = int(uninst.main(argv))
    if rc == EXIT_OK and not dry_run:
        print("db: plugin-data is never touched")
    return rc


def _run(args: argparse.Namespace, home: Path) -> int:
    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID
    skill_dirs = discover_skill_dirs()

    if args.uninstall:
        return _delegate_uninstall(home, dry_run=bool(args.dry_run))

    verify_only = args.verify and plugin_dst.exists()
    if not args.dry_run and not verify_only:
        preflight_home(home)

    if args.verify and not args.dry_run and plugin_dst.exists():
        return verify_install(home)

    canonical_ver = _detect_tree_version(PLUGIN_SRC)
    # INS-08: reap a crashed run's duplicate trees BEFORE staging, so staging can
    # never sit next to a second hermes-swarm manifest discovery could win with.
    _, stale_locked = reap_swap_leftovers(home, dry=args.dry_run)
    # Bundled skills live inside plugins/hermes-swarm/skills/ and are registered by the plugin
    # via ctx.register_skill(...) as namespaced read-only skills (hermes-swarm:swarm,
    # hermes-swarm:swarm-cooperation). Never copy bare skill dirs into $HERMES_HOME/skills/,
    # where a bare `swarm` filesystem skill collides with the `/swarm` plugin slash command.
    all_locked: list[str] = []
    for label, src, dst in [
        ("plugin", PLUGIN_SRC, plugin_dst),
        ("desktop", DESKTOP_SRC, desktop_dst),
    ]:
        locked = copy_tree(src, dst, args.dry_run, version=canonical_ver)
        for rel in locked:
            all_locked.append(f"{label}:{rel}")
    _, legacy_skill_locked = reap_legacy_skill_copies(home, dry=args.dry_run)
    all_locked.extend(legacy_skill_locked)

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

    # INS-08: after a real install exactly one `hermes-swarm` manifest may resolve.
    # A live process's tree is never deleted, so say so loudly instead of reporting
    # a green install next to a stale copy discovery could pick.
    if not args.dry_run:
        remaining = plugin_manifests_for_key(home)
        if len(remaining) > 1:
            print(
                "\nERROR: install incomplete (exit 3 / STALE_SWAP_TREE) — more than one "
                f"'{ID}' manifest resolves under {home / 'plugins'}:",
                file=sys.stderr,
            )
            for dup_dir, dup_ver in remaining:
                print(f"  - {dup_dir / 'plugin.yaml'} (version {dup_ver or 'unknown'})", file=sys.stderr)
            for leftover in find_swap_leftovers(home):
                if leftover.live:
                    print(
                        f"  - live process pid {leftover.pid} owns {leftover.rel(home)}; "
                        f"close it, then re-run scripts/install.py",
                        file=sys.stderr,
                    )
            for locked_path in stale_locked:
                print(f"  - locked residue: {locked_path}", file=sys.stderr)
            print(
                "Plugin discovery can load the stale copy instead of this install. "
                "Close Hermes Desktop / gateway and re-run scripts/install.py.",
                file=sys.stderr,
            )
            return EXIT_PARTIAL_LOCKED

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


def _hermes_cli_prefix() -> list[str] | None:
    """The host CLI command prefix for lifecycle steps, or ``None`` when absent.

    ``HERMES_SWARM_HERMES_CLI`` overrides discovery (a path to an executable, or a ``.py`` file
    run with this interpreter — used by the hermetic lifecycle test). Otherwise ``hermes`` on
    PATH, which is what a real profile has.
    """
    override = str(os.environ.get("HERMES_SWARM_HERMES_CLI") or "").strip()
    if override:
        path = Path(override)
        return [sys.executable, str(path)] if path.suffix.lower() == ".py" else [str(path)]
    found = shutil.which("hermes")
    return [found] if found else None


def _lifecycle_step(cmd: list[str], home: Path, dry: bool, label: str) -> int:
    print(f"lifecycle: {label}")
    print(f"  $ {' '.join(str(part) for part in cmd)}")
    if dry:
        return EXIT_OK
    env = dict(os.environ)
    env["HERMES_HOME"] = str(home)
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    for line in (proc.stdout or "").splitlines():
        print(f"  {line}")
    if proc.returncode != EXIT_OK:
        for line in (proc.stderr or "").splitlines():
            print(f"  {line}", file=sys.stderr)
        print(f"lifecycle: FAILED at {label} (exit {proc.returncode})", file=sys.stderr)
    return proc.returncode


def run_lifecycle(home: Path, *, require_cli: bool = False, dry: bool = False) -> int:
    """Clean-profile lifecycle parity with the host plugin manager.

    cold install -> ``--verify`` -> ``hermes plugins enable`` -> ``hermes plugins config`` ->
    ``hermes plugins idle-tasks`` -> update (re-install in place) -> ``hermes plugins remove``
    -> ``--uninstall`` for any remaining desktop/skill halves, asserting that
    ``plugin_data_dir("hermes-swarm")`` (``<home>/plugin-data/hermes-swarm``) survives intact.
    Refuses a non-clean profile (one that already has ``plugins/hermes-swarm``).
    """
    plugin_dst = home / "plugins" / ID
    desktop_dst = home / "desktop-plugins" / ID
    if not dry and plugin_dst.exists():
        print(
            f"lifecycle: FAILED — {plugin_dst} already exists; --lifecycle needs a clean profile "
            "(a fresh --hermes-home with no installed hermes-swarm).",
            file=sys.stderr,
        )
        return EXIT_ERROR

    install_cmd = [sys.executable, str(Path(__file__).resolve()), "--hermes-home", str(home)]
    rc = _lifecycle_step(install_cmd, home, dry, "cold install")
    if rc != EXIT_OK:
        return rc
    rc = _lifecycle_step([*install_cmd, "--verify"], home, dry, "verify after cold install")
    if rc != EXIT_OK:
        return rc

    data_dir = home / "plugin-data" / ID
    canary = data_dir / "lifecycle-canary.txt"
    token = f"hermes-swarm-lifecycle:{os.getpid()}:{datetime.now(timezone.utc).isoformat()}"
    if not dry:
        data_dir.mkdir(parents=True, exist_ok=True)
        canary.write_text(token, encoding="utf-8")

    cli = _hermes_cli_prefix()
    if cli is None:
        if require_cli:
            print(
                "lifecycle: FAILED — --require-hermes-cli was set but no `hermes` CLI is on PATH.",
                file=sys.stderr,
            )
            return EXIT_ERROR
        print("lifecycle: hermes CLI not found — host steps (enable/config/idle-tasks/remove) skipped")
    else:
        for label, extra in (
            ("enable", ["plugins", "enable", ID, "--no-allow-tool-override"]),
            ("config", ["plugins", "config", ID]),
            ("idle-tasks", ["plugins", "idle-tasks", ID]),
        ):
            rc = _lifecycle_step([*cli, *extra], home, dry, f"hermes {label}")
            if rc != EXIT_OK:
                return rc

    # update: in-place re-install of this checkout (the host CLI's `plugins update` only applies
    # to git/catalog provenance, which a local checkout install does not have).
    rc = _lifecycle_step(install_cmd, home, dry, "update (re-install this checkout)")
    if rc != EXIT_OK:
        return rc
    rc = _lifecycle_step([*install_cmd, "--verify"], home, dry, "verify after update")
    if rc != EXIT_OK:
        return rc

    if cli is not None:
        rc = _lifecycle_step([*cli, "plugins", "remove", ID], home, dry, "hermes plugins remove")
        if rc != EXIT_OK:
            return rc
        if not dry and plugin_dst.exists():
            print(f"lifecycle: FAILED — `hermes plugins remove` left {plugin_dst} in place", file=sys.stderr)
            return EXIT_ERROR
    # Remove any remaining halves (desktop-plugins, bundled skills) and disable config through the
    # repo uninstaller; plugin-data must still survive.
    rc = _lifecycle_step([*install_cmd, "--uninstall"], home, dry, "uninstall remaining halves")
    if rc != EXIT_OK:
        return rc

    if not dry:
        leftovers = [p for p in (plugin_dst, desktop_dst) if p.exists()]
        if leftovers:
            print(
                f"lifecycle: FAILED — post-remove leftovers: {', '.join(str(p) for p in leftovers)}",
                file=sys.stderr,
            )
            return EXIT_ERROR
        if not canary.is_file() or canary.read_text(encoding="utf-8") != token:
            print(
                'lifecycle: FAILED — plugin_data_dir("hermes-swarm") did not survive removal '
                f"({canary} missing or changed)",
                file=sys.stderr,
            )
            return EXIT_ERROR
    print(
        "lifecycle: OK — cold install, verify, enable, config, idle-tasks, update, remove; "
        f"plugin-data preserved at {data_dir}"
    )
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    global yaml
    # Fail with the typed envelope before argparse, before any filesystem touch and
    # before any yaml use: a host without PyYAML must never see a raw traceback.
    if yaml is None:
        try:
            import yaml as _yaml  # noqa: PLC0415 - retry after a racing install
            yaml = _yaml  # type: ignore[assignment]
        except Exception:  # noqa: BLE001 - _prereq.require() below reports the gap
            pass
    if _prereq.require():
        return _prereq.EXIT_DEPENDENCY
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
    ap.add_argument(
        "--lifecycle",
        action="store_true",
        help=(
            "Run the clean-profile lifecycle (cold install -> verify -> enable -> config -> idle-tasks "
            "-> update -> remove) and assert plugin-data survives removal"
        ),
    )
    ap.add_argument(
        "--require-hermes-cli",
        action="store_true",
        help="With --lifecycle: fail when the host `hermes` CLI is not available for the host steps",
    )
    args = ap.parse_args(argv)

    home = hermes_home(args.hermes_home)
    try:
        if args.lifecycle:
            return run_lifecycle(home, require_cli=args.require_hermes_cli, dry=args.dry_run)
        return _run(args, home)
    except InstallFailure as exc:
        return _report_failure(exc)
    except UnicodeDecodeError as exc:
        return _report_failure(
            InstallFailure(
                "CONFIG_NOT_UTF8",
                f"a config or manifest file under {home} is not valid UTF-8",
                path=home,
                cause=_oserror_detail(exc),
                fix="re-save the file as UTF-8, then re-run scripts/install.py",
            )
        )
    except _YAML_ERROR as exc:
        return _report_failure(
            InstallFailure(
                "CONFIG_INVALID_YAML",
                f"could not parse YAML under {home}",
                path=home / "config.yaml",
                cause=f"{type(exc).__name__}: {exc}".replace("\n", " "),
                fix="fix config.yaml (or restore config.yaml.bak-hermes-swarm), then re-run",
            )
        )
    except OSError as exc:
        return _report_failure(_failure_from_oserror(exc, home))


if __name__ == "__main__":
    sys.exit(main())

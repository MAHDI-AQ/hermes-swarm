"""Deterministic redaction of host-local absolute paths in bench evidence.

A SwarmBench record is committed to git and archived forever, so it must describe the *swarm*
without describing the *machine* that ran it. Absolute paths are the leak: pytest's temp tree
(``C:\\Users\\<name>\\AppData\\Local\\Temp\\pytest-of-<name>\\…``) shows up in worktree, oracle and
board evidence, and a committed receipt that names a contributor's home directory is both a
privacy defect and an unreproducible artefact.

The redaction is a pure function of its input plus the three stable labels below: each *root* is
replaced by its label and the *tail* is kept verbatim, so a reader still sees the relative
structure, the file names, the worktree ids and the whole command::

    C:\\Users\\alice\\AppData\\Local\\Temp\\pytest-of-alice\\pytest-9\\bench\\scenario-11\\wt\\7e3f\\app.js
    -> <tmp>\\pytest-of-<user>\\pytest-9\\bench\\scenario-11\\wt\\7e3f\\app.js

Nothing is truncated, sorted or re-encoded, and nothing depends on the clock, on randomness, on a
run counter or on the directory the sanitizer itself runs in, so the same evidence always
serialises to the same bytes and a diff between two runs only ever shows what actually changed.

The rules are **shape-based**, not environment-based, on purpose:

* ``C:\\Users\\<name>`` (any drive letter, any separator mix, one or many backslashes as JSON
  escaping requires, any case) is a home root — and the whole ``AppData\\Local|Roaming\\Temp``
  subtree after it is a temp root, so the label stays meaningful;
* ``/home/<name>``, ``/Users/<name>``, ``/root/<name>`` are home roots; ``/tmp``, ``/var/tmp`` are
  temp roots;
* ``pytest-of-<name>`` keeps its shape but loses the name;
* the bare username is scrubbed (``<user>``) wherever it survives outside a path — exact case, so
  a project name such as ``MAHDI-AQ`` is never mistaken for a person.

Shape matching (rather than "whatever ``tempfile.gettempdir()`` says here") is what makes a record
reproducible: a receipt produced on another host, or by a run whose ``TMPDIR`` happened to point
into the checkout, still sanitises to the same labels. A host whose temp lives outside every known
shape (``D:\\scratch``) keeps that drive-relative prefix — it names no person — while its username
is still removed by the last rule.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

HOME_LABEL = "<home>"
TMP_LABEL = "<tmp>"
USER_LABEL = "<user>"
#: Bumped only when the labels or the rules change, so an archived record says which rules ran.
REDACTION_VERSION = 1

#: Structural names: scrubbing these would erase meaning instead of privacy.
_GENERIC_NAMES = frozenset(
    {
        "user",
        "users",
        "userprofile",
        "home",
        "root",
        "tmp",
        "temp",
        "test",
        "tests",
        "runner",
        "system",
        "public",
        "default",
        "administrator",
        "ci",
        "build",
    }
)

_SEP = r"[\\/]+"
#: Paths also appear after JSON-escaped newlines/tabs (literal ``\n`` / ``\t``) inside embedded
#: command output, where the preceding character is a word character (``n``/``t``).
_POSIX_PATH_START = r"(?:(?<![\w.:/])|(?<=\\[nrt]))"
#: ``C:\Users\<name>`` and, when the temp tree follows, the whole temp root (label decides which).
_WIN_USER_PATH = re.compile(
    r"[A-Za-z]:" + _SEP + r"(?:Users|Documents and Settings)" + _SEP + r"(?P<name>[^\\/\s\"'<>]+)"
    r"(?P<temp>(?:" + _SEP + r"AppData" + _SEP + r"(?:Local|Roaming)" + _SEP + r"[Tt]emp)?)",
    re.IGNORECASE,
)
#: ``/root`` is itself the home root — there is no name segment to consume.
_POSIX_HOME_ROOT = re.compile(_POSIX_PATH_START + r"(?:/[A-Za-z])?/root(?=[\\/])", re.IGNORECASE)
#: The same shape without a drive letter (``/Users/<name>/…``, or MSYS ``/c/Users/<name>/…``).
_POSIX_USER_PATH = re.compile(
    _POSIX_PATH_START + r"(?:/[A-Za-z])?/(?:home|Users)/(?P<name>[^\\/\s\"'<>]+)"
    r"(?P<temp>(?:" + _SEP + r"AppData" + _SEP + r"(?:Local|Roaming)" + _SEP + r"[Tt]emp)?)",
    re.IGNORECASE,
)
_POSIX_TMP = re.compile(r"(?:(?<![\w.])|(?<=\\[nrt]))/(?:var/)?tmp(?=[\\/])", re.IGNORECASE)
_PYTEST_OF = re.compile(r"pytest-of-[A-Za-z0-9_.\-]+", re.IGNORECASE)


def _label_for(match: re.Match[str]) -> str:
    return TMP_LABEL if (match.groupdict().get("temp") or "") else HOME_LABEL


def usernames(text: str = "") -> list[str]:
    """Names to scrub: the host's own plus any user directory named in *text*."""
    names: list[str] = []
    for candidate in (
        (os.environ.get("USERNAME") or "").strip(),
        (os.environ.get("USER") or "").strip(),
        Path.home().name if Path.home().name else "",
    ):
        if candidate:
            names.append(candidate)
    for match in _WIN_USER_PATH.finditer(text) if text else ():
        names.append(match.group("name"))
    for match in _POSIX_USER_PATH.finditer(text) if text else ():
        names.append(match.group("name"))
    seen: list[str] = []
    for name in names:
        if len(name) < 3 or name.lower() in _GENERIC_NAMES or name in seen:
            continue
        seen.append(name)
    return seen


def redact_text(text: str) -> str:
    """Rewrite every host-local absolute path in *text* to a stable label."""
    if not isinstance(text, str) or not text:
        return text
    names = usernames(text)
    out = _WIN_USER_PATH.sub(_label_for, text)
    out = _POSIX_HOME_ROOT.sub(HOME_LABEL, out)
    out = _POSIX_USER_PATH.sub(_label_for, out)
    out = _POSIX_TMP.sub(TMP_LABEL, out)
    out = _PYTEST_OF.sub(f"pytest-of-{USER_LABEL}", out)
    for name in names:
        out = re.sub(rf"\b{re.escape(name)}\b", USER_LABEL, out)
    return out


def redact_payload(value: Any) -> Any:
    """Recursively redact every string in a record/receipt payload (keys are left alone)."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {key: redact_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_payload(item) for item in value]
    return value


def descriptor() -> dict[str, Any]:
    """What the record says about its own sanitisation: stable, machine-free, assertable."""
    return {"version": REDACTION_VERSION, "home": HOME_LABEL, "temp": TMP_LABEL, "user": USER_LABEL}

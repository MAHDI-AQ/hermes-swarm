"""Live ``(mtime_ns, size)`` hot-reload watcher for ``.swarm`` YAML/Markdown files.

The cascade never trusts a permanent cache: every read checks the file's
``(st_mtime_ns, st_size)`` signature. A cached parse/text is reused only while the
signature is identical, so editing ``project.yaml``, ``local.yaml``, ``PINNED.md`` or a
role/workflow file is visible on the very next resolve with no restart and no polling
thread.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

try:
    from ._common import read_text_safe, yaml_load_text
except ImportError:  # pragma: no cover - flat fallback
    from _common import read_text_safe, yaml_load_text  # type: ignore

Signature = tuple[int, int]


def file_signature(path: str | os.PathLike[str]) -> Signature | None:
    """``(mtime_ns, size)`` for a regular file, or ``None`` when absent/unreadable."""
    try:
        st = os.stat(os.fspath(path))
    except OSError:
        return None
    if not os.path.isfile(os.fspath(path)):
        return None
    return (int(st.st_mtime_ns), int(st.st_size))


class SignatureCache:
    """Thread-safe signature-keyed text/YAML cache."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, Any]] = {}
        self.reloads = 0

    @staticmethod
    def _key(path: str | os.PathLike[str]) -> str:
        try:
            return os.path.normcase(os.path.abspath(os.fspath(path)))
        except OSError:
            return str(path)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def snapshot(self, paths: list[str | os.PathLike[str]] | tuple[str | os.PathLike[str], ...] = ()) -> dict[str, Signature | None]:
        out: dict[str, Signature | None] = {}
        for p in paths:
            out[self._key(p)] = file_signature(p)
        return out

    def _load(self, path: str | os.PathLike[str]) -> tuple[Signature | None, str]:
        sig = file_signature(path)
        if sig is None:
            return None, ""
        key = self._key(path)
        with self._lock:
            hit = self._entries.get(key)
        if hit is not None and hit.get("sig") == sig:
            return sig, str(hit.get("text") or "")
        text = read_text_safe(Path(os.fspath(path)))
        with self._lock:
            self._entries[key] = {"sig": sig, "text": text}
            self.reloads = int(self.reloads) + 1
        return sig, text

    def text(self, path: str | os.PathLike[str]) -> str:
        return self._load(path)[1]

    def signature(self, path: str | os.PathLike[str]) -> Signature | None:
        return file_signature(path)

    def yaml(self, path: str | os.PathLike[str], default: Any = None) -> Any:
        sig, text = self._load(path)
        if sig is None or not text.strip():
            return default
        return yaml_load_text(text, default)

    def changed_since(self, path: str | os.PathLike[str], previous: Signature | None) -> bool:
        return file_signature(path) != previous


#: Process-wide cache used by ``cascade`` (tests may call ``clear``).
SIGNATURE_CACHE = SignatureCache()


def clear_watcher_cache() -> None:
    SIGNATURE_CACHE.clear()


def watch_file(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Small helper used by commands/tests: current existence + signature for one file."""
    sig = file_signature(path)
    return {
        "path": str(path),
        "exists": sig is not None,
        "signature": list(sig) if sig else None,
    }

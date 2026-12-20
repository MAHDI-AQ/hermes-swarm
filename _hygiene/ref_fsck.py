"""Wave 28.15 — Dead-Path ``fsck`` and 45-Day Decay.

* Detects memory rules / markdown lines referencing paths that no longer exist
  and quarantines them (never silently deletes).
* Expires stale entries older than ``DEFAULT_DECAY_DAYS = 45`` days.
"""

from __future__ import annotations

import glob
import json
import os
import re
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterable

try:
    from . import _common
except ImportError:  # pragma: no cover - flat fallback
    import _common  # type: ignore

DEFAULT_DECAY_DAYS = 45
TIMESTAMP_FIELDS: tuple[str, ...] = ("updated_at", "created_at", "last_seen", "ts", "timestamp")

_URL_RE = re.compile(r"^(?:[a-z][a-z0-9+.-]*://|mailto:|data:)", re.IGNORECASE)
_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_PATH_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(?:\.{0,2}/)?(?:[A-Za-z0-9_.*?-]+/)*[A-Za-z0-9_.*?-]+\.[A-Za-z][A-Za-z0-9]{0,7}(?![A-Za-z0-9_/-])"
)
_BARE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_./-])(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.*-]+")
_LINE_SUFFIX_RE = re.compile(r":\d+(?::\d+)?$")


def _clean_ref(raw: Any) -> str:
    ref = str(raw or "").strip().strip("<>").strip()
    if len(ref) >= 2 and ref[0] == ref[-1] and ref[0] in "\"'`":
        ref = ref[1:-1].strip()
    if ref.lower().startswith("file://"):
        ref = ref[7:]
    # Drop markdown anchors and :line:col suffixes.
    ref = ref.split("#", 1)[0]
    ref = _LINE_SUFFIX_RE.sub("", ref)
    return ref.strip()


def _looks_like_ref(ref: str) -> bool:
    if not ref or len(ref) < 3:
        return False
    low = ref.lower()
    if _URL_RE.match(ref):
        return False
    if any(tok in ref for tok in ("$", "%", "{", "}", "<", ">", "|", "\n")):
        return False
    if ref.startswith("http://") or ref.startswith("https://"):
        return False
    if low in {"e.g.", "i.e.", "etc.", "vs.", "v1.0"}:
        return False
    return True


def extract_path_refs(text: str) -> list[str]:
    """Extract likely file-path references from markdown/prose (deduped, ordered)."""
    source = str(text or "")
    found: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        ref = _clean_ref(raw)
        if not _looks_like_ref(ref) or _URL_RE.match(ref):
            return
        # Bare file-like mention is accepted; plain words without separators are not.
        if "/" not in ref and "." not in ref:
            return
        if ref not in seen:
            seen.add(ref)
            found.append(ref)

    for match in _CODE_SPAN_RE.finditer(source):
        span = match.group(1).strip()
        # Code span can hold a path or a command; only take path-looking spans.
        if " " not in span:
            _add(span)
        else:
            for tok in span.split():
                _add(tok)
    for match in _MD_LINK_RE.finditer(source):
        target = match.group(1).strip()
        if " " in target:
            target = target.split()[0]
        _add(target)
    for regex in (_PATH_TOKEN_RE, _BARE_PATH_RE):
        for match in regex.finditer(source):
            _add(match.group(0))
    return found


def check_reference(
    ref: Any,
    project_root: str | os.PathLike[str],
) -> dict[str, Any]:
    """Check one reference against *project_root* (or absolute path)."""
    raw = _clean_ref(ref)
    result: dict[str, Any] = {"ref": str(ref or ""), "clean_ref": raw}
    if not raw:
        return {**result, "status": "skipped", "reason": "empty"}
    raw_orig = str(ref or "").strip().strip("<>").strip()
    if len(raw_orig) >= 2 and raw_orig[0] == raw_orig[-1] and raw_orig[0] in "\"'`":
        raw_orig = raw_orig[1:-1].strip()
    if raw_orig and "#" in raw_orig:
        root_chk = Path(project_root).expanduser()
        lit_cand = Path(raw_orig).expanduser()
        if not lit_cand.is_absolute():
            lit_cand = (root_chk if root_chk.is_absolute() else (Path.cwd() / root_chk).resolve()) / raw_orig
        try:
            if lit_cand.exists():
                return {"ref": str(ref or ""), "clean_ref": raw_orig, "status": "alive", "resolved": str(lit_cand.resolve()), "reason": ""}
        except OSError:
            pass
    if _URL_RE.match(raw):
        return {**result, "status": "skipped", "reason": "url"}
    if any(tok in raw for tok in ("$", "{", "}", "<", ">", "...")):
        return {**result, "status": "skipped", "reason": "unresolved-variable-or-placeholder"}
    if "%" in raw:
        root_chk_p = Path(project_root).expanduser()
        pct_cand = Path(raw).expanduser()
        if not pct_cand.is_absolute():
            pct_cand = (root_chk_p if root_chk_p.is_absolute() else (Path.cwd() / root_chk_p).resolve()) / raw
        try:
            if pct_cand.exists():
                return {**result, "status": "alive", "resolved": str(pct_cand.resolve()), "reason": ""}
        except OSError:
            pass
        return {**result, "status": "skipped", "reason": "unresolved-variable-or-placeholder"}
    if raw.startswith("~"):
        candidate = Path(raw).expanduser()
        return {
            **result,
            "status": "alive" if candidate.exists() else "dead",
            "resolved": str(candidate),
            "reason": "",
        }
    root = Path(project_root).expanduser()
    if root.is_absolute():
        root_path = root
    else:
        root_path = (Path.cwd() / root).resolve()
    if any(ch in raw for ch in "*?["):
        pattern = str(root_path / raw) if not os.path.isabs(raw) else raw
        try:
            matches = glob.glob(pattern, recursive=True)
        except Exception:
            matches = []
        return {
            **result,
            "status": "alive" if matches else "dead",
            "resolved": pattern,
            "reason": "" if matches else "glob-no-match",
        }
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = root_path / raw
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate
    status = "alive" if resolved.exists() else "dead"
    return {**result, "status": status, "resolved": str(resolved), "reason": "" if status == "alive" else "missing"}


def fsck_references(
    refs: Iterable[Any],
    *,
    project_root: str | os.PathLike[str],
) -> dict[str, Any]:
    """Bulk reference check; returns alive/dead/skipped lists."""
    alive: list[dict[str, Any]] = []
    dead: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ref in refs or []:
        row = check_reference(ref, project_root)
        key = row.get("clean_ref") or row.get("ref") or ""
        if key in seen:
            continue
        seen.add(key)
        if row["status"] == "alive":
            alive.append(row)
        elif row["status"] == "dead":
            dead.append(row)
        else:
            skipped.append(row)
    return {
        "ok": True,
        "alive": alive,
        "dead": dead,
        "skipped": skipped,
        "checked": len(alive) + len(dead),
        "dead_count": len(dead),
    }


def quarantine_rules(
    entries: Iterable[Any],
    *,
    quarantine_dir: str | os.PathLike[str],
    reason: str = "dead_path",
    now: Any = None,
) -> dict[str, Any]:
    """Write quarantined entries to a timestamped JSONL file."""
    rows = list(entries or [])
    if not rows:
        return {"ok": True, "path": "", "count": 0}
    stamp = _common.utc_stamp(now)
    directory = Path(quarantine_dir)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"quarantine-{stamp}.jsonl"
    lines: list[str] = []
    for entry in rows:
        if isinstance(entry, dict):
            payload = dict(entry)
        else:
            payload = {"rule": str(entry)}
        payload.setdefault("quarantined_at", _common.utc_iso(now))
        payload.setdefault("reason", reason)
        lines.append(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    body = "\n".join(lines) + "\n"
    ok = False
    counter = 1
    while counter <= 1000:
        try:
            with open(target, "x", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            ok = True
            break
        except FileExistsError:
            target = directory / f"quarantine-{stamp}-{counter}.jsonl"
            counter += 1
        except OSError:
            break
    return {"ok": ok, "path": str(target), "count": len(lines)}


def _entry_text(entry: Any) -> str:
    if isinstance(entry, dict):
        for key in ("rule", "text", "directive", "line", "content"):
            if entry.get(key):
                return str(entry[key])
        return json.dumps(entry, ensure_ascii=False, sort_keys=True)
    return str(entry)


def _entry_refs(entry: Any) -> list[str]:
    if isinstance(entry, dict):
        explicit: list[str] = []
        for key in ("refs", "paths"):
            val = entry.get(key)
            if isinstance(val, (list, tuple)):
                explicit.extend(str(x) for x in val if str(x).strip())
            elif isinstance(val, str) and val.strip():
                explicit.append(val)
        for key in ("path", "file", "target"):
            val = entry.get(key)
            if isinstance(val, str) and val.strip():
                explicit.append(val)
        if explicit:
            return explicit
        return extract_path_refs(_entry_text(entry))
    return extract_path_refs(str(entry or ""))


def _resolve_swarm_dir(project_root: str | os.PathLike[str]) -> Path:
    """Resolve swarm state dir via ``_brain.layout.resolve_swarm_dir`` (external on clean repos)."""
    p = Path(project_root)
    try:
        from .._brain import layout as _layout  # type: ignore
    except Exception:
        try:
            from _brain import layout as _layout  # type: ignore
        except Exception:
            _layout = None  # type: ignore[assignment]
    if _layout is not None and callable(getattr(_layout, "resolve_swarm_dir", None)):
        try:
            return Path(_layout.resolve_swarm_dir(p))
        except Exception:
            pass
    return p / ".swarm"


def quarantine_dead_rules(
    rules: Iterable[Any],
    *,
    project_root: str | os.PathLike[str],
    quarantine_dir: str | os.PathLike[str] | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """Split rules into kept vs dead (missing refs) and quarantine dead ones."""
    kept: list[Any] = []
    dead: list[dict[str, Any]] = []
    for entry in rules or []:
        refs = _entry_refs(entry)
        if not refs:
            kept.append(entry)
            continue
        report = fsck_references(refs, project_root=project_root)
        if report["dead"]:
            row = dict(entry) if isinstance(entry, dict) else {"rule": _entry_text(entry)}
            row["dead_refs"] = [r["clean_ref"] for r in report["dead"]]
            row["reason"] = "dead_path"
            dead.append(row)
        else:
            kept.append(entry)
    qdir = (
        Path(quarantine_dir)
        if quarantine_dir is not None
        else _resolve_swarm_dir(project_root) / "quarantine"
    )
    quarantined = quarantine_rules(dead, quarantine_dir=qdir, now=now) if dead else {
        "ok": True,
        "path": "",
        "count": 0,
    }
    return {
        "ok": True,
        "kept": kept,
        "dead": dead,
        "quarantined": quarantined,
        "quarantined_path": quarantined.get("path", ""),
        "dead_count": len(dead),
        "kept_count": len(kept),
    }


def fsck_markdown_file(
    path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
    quarantine_dir: str | os.PathLike[str] | None = None,
    apply: bool = False,
    now: Any = None,
) -> dict[str, Any]:
    """Check (and optionally quarantine/remove) dead-ref lines in a markdown file."""
    target = Path(path)
    root = project_root if project_root is not None else target.parent
    original = _common.read_text(target, "")
    if not original:
        return {
            "ok": True,
            "path": str(target),
            "total_lines": 0,
            "dead_lines": [],
            "alive_count": 0,
            "changed": False,
            "quarantined_path": "",
        }
    dead_rows: list[dict[str, Any]] = []
    kept_lines: list[str] = []
    alive_count = 0
    for idx, line in enumerate(original.splitlines()):
        refs = extract_path_refs(line)
        if not refs:
            kept_lines.append(line)
            continue
        report = fsck_references(refs, project_root=root)
        if report["dead"]:
            dead_rows.append(
                {
                    "line_index": idx,
                    "line": line,
                    "refs": [r["clean_ref"] for r in report["dead"]],
                    "dead_refs": [r["clean_ref"] for r in report["dead"]],
                    "reason": "dead_path",
                }
            )
        else:
            alive_count += 1
            kept_lines.append(line)
    quarantined_path = ""
    changed = False
    if dead_rows and apply:
        qdir = (
            Path(quarantine_dir)
            if quarantine_dir is not None
            else _resolve_swarm_dir(root) / "quarantine"
        )
        report = quarantine_rules(dead_rows, quarantine_dir=qdir, now=now)
        quarantined_path = report.get("path", "")
        new_text = "\n".join(kept_lines) + ("\n" if original.endswith("\n") and kept_lines else "")
        if new_text != original:
            changed = bool(_common.atomic_write_text(target, new_text))
    return {
        "ok": True,
        "path": str(target),
        "total_lines": len(original.splitlines()),
        "dead_lines": dead_rows,
        "dead_count": len(dead_rows),
        "alive_count": alive_count,
        "changed": changed,
        "quarantined_path": quarantined_path,
    }


# ── 45-day decay ────────────────────────────────────────────────────────────
def item_timestamp(item: Any, fields: Iterable[str] = TIMESTAMP_FIELDS) -> str | None:
    """Extract the first parseable timestamp field from a record."""
    if not isinstance(item, dict):
        return None
    for field in fields:
        if field in item and item[field] not in (None, ""):
            if _common.parse_timestamp(item[field]) is not None:
                return field
    return None


def is_expired(
    timestamp: Any,
    *,
    days: int = DEFAULT_DECAY_DAYS,
    now: Any = None,
) -> bool:
    """True when *timestamp* is at least *days* old (45 by default)."""
    parsed = _common.parse_timestamp(timestamp)
    if parsed is None:
        return False
    try:
        horizon = max(0, int(days))
    except (TypeError, ValueError):
        horizon = DEFAULT_DECAY_DAYS
    current = _common.utc_now(now)
    return (current - parsed) >= timedelta(days=horizon)


def decay_status(
    item: Any,
    *,
    days: int = DEFAULT_DECAY_DAYS,
    now: Any = None,
    fields: Iterable[str] = TIMESTAMP_FIELDS,
) -> dict[str, Any]:
    field = item_timestamp(item, fields) if isinstance(item, dict) else None
    if isinstance(item, dict) and field:
        ts = _common.parse_timestamp(item.get(field))
        current = _common.utc_now(now)
        age_days = (current - ts).total_seconds() / 86400.0 if ts else None
        return {
            "has_timestamp": True,
            "field": field,
            "age_days": age_days,
            "expired": is_expired(item.get(field), days=days, now=now),
        }
    return {"has_timestamp": False, "field": None, "age_days": None, "expired": False}


def apply_decay(
    items: Iterable[Any],
    *,
    days: int = DEFAULT_DECAY_DAYS,
    now: Any = None,
    fields: Iterable[str] = TIMESTAMP_FIELDS,
) -> dict[str, Any]:
    """Partition records into kept and expired (older than *days*)."""
    kept: list[Any] = []
    expired: list[Any] = []
    expired_details: list[dict[str, Any]] = []
    for item in items or []:
        status = decay_status(item, days=days, now=now, fields=fields)
        if status["expired"]:
            expired.append(item)
            row = dict(item) if isinstance(item, dict) else {"item": item}
            row["age_days"] = status["age_days"]
            row["expired_reason"] = f"decay>{days}d"
            expired_details.append(row)
        else:
            kept.append(item)
    return {
        "ok": True,
        "kept": kept,
        "expired": expired,
        "expired_details": expired_details,
        "decay_days": max(0, int(days)),
        "expired_count": len(expired),
        "kept_count": len(kept),
    }


fsck_paths = fsck_references
decay_filter = apply_decay


__all__ = [
    "DEFAULT_DECAY_DAYS",
    "decay_filter",
    "fsck_paths",
    "TIMESTAMP_FIELDS",
    "apply_decay",
    "check_reference",
    "decay_status",
    "extract_path_refs",
    "fsck_markdown_file",
    "fsck_references",
    "is_expired",
    "item_timestamp",
    "quarantine_dead_rules",
    "quarantine_rules",
]

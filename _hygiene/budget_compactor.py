"""Wave 28.15 — Keyed-Slot Compaction, Soft Targets & Host Memory Quarantine.

* Preferences live in keyed slots (``package_manager``, ``test_cmd``, ``tone``,
  ``interaction_mode``, ``orchestration_mode``) that overwrite in place.
* Markdown memory files honor configurable soft targets
  (``pinned_soft_lines=50``, ``taste_soft_lines=35``,
  ``role_memory_soft_lines=30``; ``0 = unlimited``). Over target, entries are
  semantically compacted via ``MERGE / SUPERSEDE / DEMOTE`` (demoted entries
  may be archived to ``.swarm/wiki/`` for FTS5 recall).
* Host auto-memory extraction is suppressed on swarmed child turns, and
  unrequested swarm edits to root ``AGENTS.md`` / ``CLAUDE.md`` /
  ``.cursorrules`` / ``$HERMES_HOME/skills/*`` are blocked. Host ``MEMORY.md``
  is quarantined from swarm writes.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Iterable

try:
    from . import _common
except ImportError:  # pragma: no cover - flat fallback
    import _common  # type: ignore

SLOT_KEYS: tuple[str, ...] = (
    "package_manager",
    "test_cmd",
    "tone",
    "interaction_mode",
    "orchestration_mode",
)

_SLOT_ALIASES: dict[str, str] = {
    "pkg_manager": "package_manager",
    "pkg": "package_manager",
    "packagemanager": "package_manager",
    "package-manager": "package_manager",
    "package manager": "package_manager",
    "test_command": "test_cmd",
    "testcommand": "test_cmd",
    "test-cmd": "test_cmd",
    "test": "test_cmd",
    "interaction-mode": "interaction_mode",
    "interactionmode": "interaction_mode",
    "orchestration-mode": "orchestration_mode",
    "orchestrationmode": "orchestration_mode",
}

DEFAULT_SOFT_TARGETS: dict[str, int] = {
    "pinned_soft_lines": 50,
    "taste_soft_lines": 35,
    "role_memory_soft_lines": 30,
}

_SOFT_TARGET_KINDS: dict[str, str] = {
    "pinned": "pinned_soft_lines",
    "pinned_soft_lines": "pinned_soft_lines",
    "taste": "taste_soft_lines",
    "taste_soft_lines": "taste_soft_lines",
    "role": "role_memory_soft_lines",
    "role_memory": "role_memory_soft_lines",
    "role_memory_soft_lines": "role_memory_soft_lines",
}

_SLOT_LINE_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:\*\*)?([A-Za-z][A-Za-z0-9_.\- ]*?)(?:\*\*)?\s*[:=]\s*(.+?)\s*$"
)
_SAFE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+")
_PINNED_RE = re.compile(r"(?:\[\s*pinned\s*\]|\bpinned\s*:|\bPINNED\b)", re.IGNORECASE)

PROTECTED_REPO_FILENAMES = frozenset({"agents.md", "claude.md", ".cursorrules"})


# ── keyed slots ─────────────────────────────────────────────────────────────
def normalize_slot_key(key: Any) -> str:
    """Canonicalize a slot key (``packageManager`` -> ``package_manager``)."""
    raw = str(key or "").strip()
    if not raw:
        return ""
    raw = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", raw)
    low = raw.strip().lower().replace("-", "_").replace(" ", "_")
    low = re.sub(r"_+", "_", low).strip("_")
    low = _SLOT_ALIASES.get(low, _SLOT_ALIASES.get(raw.strip().lower(), low))
    return low if _SAFE_KEY_RE.match(low) else ""


def normalize_slots(slots: Any) -> dict[str, str]:
    """Return a clean ``{key: value}`` mapping with normalized keys."""
    out: dict[str, str] = {}
    if not isinstance(slots, dict):
        if isinstance(slots, (list, tuple)):
            for item in slots:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    key, value = item
                    norm = normalize_slot_key(key)
                    if norm and str(value or "").strip():
                        out[norm] = str(value).strip()
        return out
    for key, value in slots.items():
        norm = normalize_slot_key(key)
        if not norm:
            continue
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if text:
            out[norm] = text
    return out


def parse_slots(text: str) -> dict[str, str]:
    """Parse keyed slots from markdown lines."""
    slots: dict[str, str] = {}
    for line in str(text or "").splitlines():
        match = _SLOT_LINE_RE.match(line)
        if not match:
            continue
        raw_key = match.group(1).strip()
        value = match.group(2).strip()
        has_bullet = bool(re.match(r"^\s*[-*+]\s+", line))
        norm = normalize_slot_key(raw_key)
        if not norm or not value:
            continue
        if not has_bullet and norm not in SLOT_KEYS and raw_key.lower() not in _SLOT_ALIASES:
            continue
        slots[norm] = value
    return slots


def render_slots(slots: Any) -> str:
    """Render keyed slots deterministically: exactly one line per key."""
    clean = normalize_slots(slots)
    ordered: list[str] = [k for k in SLOT_KEYS if k in clean]
    ordered.extend(sorted(k for k in clean if k not in ordered))
    return "\n".join(f"- {key}: {clean[key]}" for key in ordered) + ("\n" if ordered else "")


def upsert_slot(slots: Any, key: Any, value: Any) -> dict[str, str]:
    """Overwrite one keyed slot in place (never appends a duplicate key)."""
    clean = normalize_slots(slots)
    norm = normalize_slot_key(key)
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not norm or not text:
        return clean
    clean[norm] = text
    return clean


def upsert_keyed_line(text: str, key: Any, value: Any) -> str:
    """Overwrite a ``- key: value`` line in markdown, removing duplicates."""
    norm = normalize_slot_key(key)
    text_value = re.sub(r"\s+", " ", str(value or "")).strip()
    if not norm or not text_value:
        return str(text or "")
    lines = str(text or "").splitlines()
    new_line = f"- {norm}: {text_value}"
    kept: list[str] = []
    replaced = False
    for line in lines:
        match = _SLOT_LINE_RE.match(line)
        if match and normalize_slot_key(match.group(1)) == norm and (
            re.match(r"^\s*[-*+]\s+", line) or norm in SLOT_KEYS
        ):
            if not replaced:
                kept.append(new_line)
                replaced = True
            continue
        kept.append(line)
    if not replaced:
        kept.append(new_line)
    return "\n".join(kept) + "\n"


def load_slots_file(path: str | os.PathLike[str]) -> dict[str, str]:
    return parse_slots(_common.read_text(path, ""))


def write_slots_file(path: str | os.PathLike[str], slots: Any) -> bool:
    return _common.atomic_write_text(path, render_slots(slots))


def overwrite_slot_in_file(
    path: str | os.PathLike[str], key: Any, value: Any
) -> dict[str, Any]:
    """Load a markdown file, overwrite *key* in place, and save atomically."""
    target = Path(path)
    norm = normalize_slot_key(key)
    text_value = re.sub(r"\s+", " ", str(value or "")).strip()
    if not norm or not text_value:
        return {"ok": False, "error": "invalid slot key/value", "path": str(target)}
    existing = _common.read_text(target, "")
    updated = upsert_keyed_line(existing, norm, text_value)
    # Also collapse duplicate slot lines for the same key.
    ok = _common.atomic_write_text(target, updated)
    return {
        "ok": ok,
        "path": str(target),
        "key": norm,
        "value": text_value,
        "line_count": len(updated.splitlines()),
        "slots": parse_slots(updated),
    }


def compact_slots_file(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Rewrite a slots file with one canonical line per key."""
    target = Path(path)
    slots = load_slots_file(target)
    rendered = render_slots(slots)
    before = _common.read_text(target, "")
    changed = rendered != before and bool(rendered)
    ok = _common.atomic_write_text(target, rendered) if changed else True
    return {"ok": ok, "path": str(target), "changed": changed, "slots": slots}


# ── soft targets and semantic compaction ───────────────────────────────────
def resolve_soft_target(
    kind: str = "pinned",
    *,
    override: int | None = None,
    config: dict[str, Any] | None = None,
) -> int:
    """Resolve a soft target; ``0`` means unlimited."""
    key = _SOFT_TARGET_KINDS.get(str(kind or "").strip().lower(), kind)
    if override is not None:
        try:
            return max(0, int(override))
        except (TypeError, ValueError):
            pass
    if isinstance(config, dict):
        for cand in (key, key.replace("_soft_lines", ""), kind):
            if cand in config and config[cand] is not None:
                try:
                    return max(0, int(config[cand]))
                except (TypeError, ValueError):
                    pass
    return DEFAULT_SOFT_TARGETS.get(key, 0)


def is_over_soft_target(line_count: int, target: int | None) -> bool:
    """``0`` / ``None`` target means unlimited (never over)."""
    try:
        t = int(target) if target is not None else 0
    except (TypeError, ValueError):
        t = 0
    return t > 0 and int(line_count) > t


def _is_compactable(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if _HEADING_RE.match(line):
        return False
    if _PINNED_RE.search(line):
        return False
    return True


def _tokens(line: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", line.lower()) if len(w) >= 2}


def _similar(a: str, b: str) -> bool:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    inter = len(ta & tb)
    union = len(ta | tb)
    return bool(union) and (inter / union) >= 0.8


def compact_text(
    text: str,
    *,
    target: int = 0,
    merge_fn: Callable[[list[str]], list[str]] | None = None,
) -> dict[str, Any]:
    """Compact markdown memory text to *target* lines (0 = unlimited).

    Applies deterministic ``SUPERSEDE`` (exact duplicates), ``MERGE`` (near
    duplicates / optional semantic merge callback), and ``DEMOTE`` (oldest
    non-pinned entries removed for wiki archive).
    """
    original = text if isinstance(text, str) else str(text or "")
    lines = original.splitlines()
    trailing_newline = original.endswith("\n")
    actions: list[dict[str, Any]] = []
    demoted: list[str] = []
    t = 0
    try:
        t = max(0, int(target or 0))
    except (TypeError, ValueError):
        t = 0
    if t == 0 or len(lines) <= t:
        return {
            "ok": True,
            "changed": False,
            "text": original,
            "lines_before": len(lines),
            "lines_after": len(lines),
            "target": t,
            "actions": actions,
            "demoted": demoted,
            "over_target": False,
        }

    working: list[tuple[int, str]] = list(enumerate(lines))

    # 1) SUPERSEDE exact duplicates (keep the last occurrence).
    norm_to_last: dict[str, int] = {}
    for pos, (_idx, line) in enumerate(working):
        key = re.sub(r"\s+", " ", line.strip().lower())
        if key:
            norm_to_last[key] = pos
    kept: list[tuple[int, str]] = []
    for pos, (orig_idx, line) in enumerate(working):
        key = re.sub(r"\s+", " ", line.strip().lower())
        if key and norm_to_last.get(key, pos) != pos and _is_compactable(line):
            actions.append(
                {
                    "action": "SUPERSEDE",
                    "index": orig_idx,
                    "line": line,
                    "replaced_by": lines[working[norm_to_last[key]][0]],
                }
            )
            continue
        kept.append((orig_idx, line))
    working = kept

    # 2) MERGE near-duplicates (Jaccard >= 0.8), keeping the later richer line.
    if len(working) > t:
        merged: list[tuple[int, str]] = []
        for orig_idx, line in working:
            if not _is_compactable(line):
                merged.append((orig_idx, line))
                continue
            found = None
            for m_pos, (m_idx, m_line) in enumerate(merged):
                if _is_compactable(m_line) and _similar(line, m_line):
                    found = m_pos
                    break
            if found is not None:
                prev_idx, prev_line = merged[found]
                keep_line = line if len(line) >= len(prev_line) else prev_line
                merged[found] = (orig_idx if keep_line is line else prev_idx, keep_line)
                actions.append(
                    {
                        "action": "MERGE",
                        "index": orig_idx,
                        "line": prev_line if keep_line is line else line,
                        "into": keep_line,
                    }
                )
            else:
                merged.append((orig_idx, line))
        working = merged

    # 3) Optional semantic merge callback over compactable lines.
    if len(working) > t and callable(merge_fn):
        protected = [(idx, line) for idx, line in working if not _is_compactable(line)]
        compactable = [line for _idx, line in working if _is_compactable(line)]
        try:
            merged_lines = merge_fn(list(compactable))
        except Exception:
            merged_lines = compactable
        if isinstance(merged_lines, list) and len(merged_lines) < len(compactable):
            merged_lines = [str(x) for x in merged_lines]
            actions.append(
                {
                    "action": "MERGE",
                    "count_before": len(compactable),
                    "count_after": len(merged_lines),
                    "lines": [line for line in compactable if line not in merged_lines],
                }
            )
            working = protected + [(-1, line) for line in merged_lines]
            working.sort(key=lambda pair: (pair[0] == -1, pair[0]))

    # 4) DEMOTE oldest non-pinned lines until within target (or no eligible left).
    if len(working) > t:
        overflow = len(working) - t
        remaining: list[tuple[int, str]] = []
        for orig_idx, line in working:
            if overflow > 0 and _is_compactable(line):
                actions.append({"action": "DEMOTE", "index": orig_idx, "line": line})
                demoted.append(line)
                overflow -= 1
                continue
            remaining.append((orig_idx, line))
        working = remaining

    new_lines = [line for _idx, line in working]
    new_text = "\n".join(new_lines) + ("\n" if trailing_newline and new_lines else "")
    return {
        "ok": True,
        "changed": new_text != original,
        "text": new_text,
        "lines_before": len(lines),
        "lines_after": len(new_lines),
        "target": t,
        "actions": actions,
        "demoted": demoted,
        "over_target": bool(t > 0 and len(new_lines) > t),
    }


def archive_demoted_lines(
    wiki_path: str | os.PathLike[str],
    demoted: Iterable[str],
    *,
    source: str = "",
    now: Any = None,
) -> dict[str, Any]:
    """Append demoted lines into a wiki markdown file for FTS5 recall."""
    rows = [str(x).strip() for x in (demoted or []) if str(x).strip()]
    if not rows:
        return {"ok": True, "path": str(wiki_path), "appended": 0}
    target = Path(wiki_path)
    existing = _common.read_text(target, "")
    stamp = _common.utc_iso(now)
    header = f"## Demoted preferences ({stamp}{' — ' + source if source else ''})"
    block = header + "\n" + "\n".join(f"- {row.lstrip('- ').strip()}" for row in rows) + "\n"
    prefix = "" if not existing else ("\n" if not existing.endswith("\n") else "") + "\n"
    ok = _common.atomic_write_text(target, existing + prefix + block)
    return {"ok": ok, "path": str(target), "appended": len(rows)}


def apply_soft_target(
    path: str | os.PathLike[str],
    *,
    kind: str = "pinned",
    target: int | None = None,
    config: dict[str, Any] | None = None,
    wiki_archive_path: str | os.PathLike[str] | None = None,
    dry_run: bool = False,
    merge_fn: Callable[[list[str]], list[str]] | None = None,
) -> dict[str, Any]:
    """Compact *path* when its line count exceeds the configured soft target."""
    target_obj = Path(path)
    resolved = resolve_soft_target(kind, override=target, config=config)
    original = _common.read_text(target_obj, "")
    result = compact_text(original, target=resolved, merge_fn=merge_fn)
    wrote = False
    archived: dict[str, Any] | None = None
    if result["changed"] and not dry_run:
        wrote = _common.atomic_write_text(target_obj, result["text"])
        if wiki_archive_path is not None and result["demoted"]:
            archived = archive_demoted_lines(
                wiki_archive_path, result["demoted"], source=target_obj.name
            )
    return {
        "ok": True if (not result["changed"] or dry_run or wrote) else False,
        "path": str(target_obj),
        "kind": kind,
        "target": resolved,
        "dry_run": bool(dry_run),
        "wrote": wrote,
        "archived": archived,
        **{k: v for k, v in result.items() if k != "ok"},
    }


def compact_markdown_file(
    path: str | os.PathLike[str],
    *,
    target: int,
    wiki_archive_path: str | os.PathLike[str] | None = None,
    dry_run: bool = False,
    merge_fn: Callable[[list[str]], list[str]] | None = None,
) -> dict[str, Any]:
    """Explicit-target alias for :func:`apply_soft_target`."""
    return apply_soft_target(
        path,
        kind="custom",
        target=target,
        wiki_archive_path=wiki_archive_path,
        dry_run=dry_run,
        merge_fn=merge_fn,
    )


# ── host memory / protected file quarantine ────────────────────────────────
def suppress_host_auto_memory(
    *,
    is_child_turn: bool = False,
    swarmed: bool = True,
    role: str = "worker",
) -> bool:
    """True when host auto-memory extraction must be suppressed."""
    role_low = str(role or "").lower().lstrip("@")
    if role_low in {"primary", "human", "user", "owner"}:
        return False
    return bool(is_child_turn and swarmed)


def _resolved(path: str | os.PathLike[str]) -> Path:
    try:
        return Path(path).expanduser().resolve()
    except OSError:
        return Path(path).expanduser()


def is_host_memory_path(
    path: str | os.PathLike[str],
    *,
    hermes_home: str | os.PathLike[str] | None = None,
) -> bool:
    """True for ``$HERMES_HOME/MEMORY.md`` (case-insensitive)."""
    home = _resolved(hermes_home if hermes_home is not None else _common.hermes_home_dir())
    target = _resolved(path)
    return target.parent == home and target.name.upper() == "MEMORY.MD"


def is_host_skill_path(
    path: str | os.PathLike[str],
    *,
    hermes_home: str | os.PathLike[str] | None = None,
) -> bool:
    home = _resolved(hermes_home if hermes_home is not None else _common.hermes_home_dir())
    target = _resolved(path)
    try:
        target.relative_to(home / "skills")
        return True
    except ValueError:
        return False


def is_protected_repo_file(
    path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
) -> bool:
    """Root-level ``AGENTS.md`` / ``CLAUDE.md`` / ``.cursorrules``."""
    target = _resolved(path)
    if target.name.lower() not in PROTECTED_REPO_FILENAMES:
        return False
    if project_root is None:
        return True
    root = _resolved(project_root)
    return target.parent == root


def check_write_guard(
    path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
    hermes_home: str | os.PathLike[str] | None = None,
    requested: bool = False,
    role: str = "worker",
    actor: str = "",
) -> dict[str, Any]:
    """Decide whether a swarm actor may write *path*; never raises."""
    try:
        target = Path(path).expanduser()
        role_low = str(role or "").lower().lstrip("@")
        is_primary = role_low in {"primary", "human", "user", "owner"}
        if is_host_memory_path(target, hermes_home=hermes_home):
            return {
                "ok": True,
                "allowed": False,
                "blocked": True,
                "target_kind": "host_memory",
                "reason": "host MEMORY.md is quarantined from swarm writes",
                "path": str(target),
            }
        if is_host_skill_path(target, hermes_home=hermes_home):
            if requested or is_primary:
                return {
                    "ok": True,
                    "allowed": True,
                    "blocked": False,
                    "target_kind": "host_skill",
                    "reason": "requested host skill edit",
                    "path": str(target),
                }
            return {
                "ok": True,
                "allowed": False,
                "blocked": True,
                "target_kind": "host_skill",
                "reason": "unrequested worker edit to $HERMES_HOME/skills is blocked",
                "path": str(target),
            }
        if is_protected_repo_file(target, project_root=project_root):
            if requested or is_primary:
                return {
                    "ok": True,
                    "allowed": True,
                    "blocked": False,
                    "target_kind": "protected_repo_file",
                    "reason": "requested protected project file edit",
                    "path": str(target),
                }
            return {
                "ok": True,
                "allowed": False,
                "blocked": True,
                "target_kind": "protected_repo_file",
                "reason": "unrequested worker edit to protected project instruction file is blocked",
                "path": str(target),
            }
        return {
            "ok": True,
            "allowed": True,
            "blocked": False,
            "target_kind": "other",
            "reason": "ordinary target",
            "path": str(target),
        }
    except Exception as exc:  # fail closed for quarantine checks
        return {
            "ok": True,
            "allowed": False,
            "blocked": True,
            "target_kind": "unknown",
            "reason": f"guard error: {exc}",
            "path": str(path),
        }


guard_write_target = check_write_guard
should_suppress_host_memory = suppress_host_auto_memory
guard_host_write = check_write_guard
compact_slots = compact_slots_file
write_slot = overwrite_slot_in_file
SOFT_TARGETS = DEFAULT_SOFT_TARGETS
KEYED_SLOT_KEYS = SLOT_KEYS


__all__ = [
    "DEFAULT_SOFT_TARGETS",
    "KEYED_SLOT_KEYS",
    "PROTECTED_REPO_FILENAMES",
    "SLOT_KEYS",
    "SOFT_TARGETS",
    "apply_soft_target",
    "archive_demoted_lines",
    "check_write_guard",
    "compact_markdown_file",
    "compact_slots",
    "compact_slots_file",
    "compact_text",
    "guard_host_write",
    "guard_write_target",
    "is_host_memory_path",
    "is_host_skill_path",
    "is_over_soft_target",
    "is_protected_repo_file",
    "load_slots_file",
    "normalize_slot_key",
    "normalize_slots",
    "overwrite_slot_in_file",
    "parse_slots",
    "render_slots",
    "resolve_soft_target",
    "should_suppress_host_memory",
    "suppress_host_auto_memory",
    "upsert_keyed_line",
    "upsert_slot",
    "write_slot",
    "write_slots_file",
]

"""Wave 28.13 — compiled ``.swarm/wiki/`` institutional memory and global ``taste.md``.

The wiki is a fixed set of seven *locked* Markdown pages under ``<swarm>/.swarm/wiki/``:
``INDEX.md``, ``MAP.md``, ``LANDMINES.md``, ``DECISIONS.md``, ``GLOSSARY.md``,
``ENTITIES.md`` and ``LESSONS.md``. Helpers never invent arbitrary page names — every
write goes through :func:`write_wiki_page` / :func:`ensure_wiki`, which reject anything
outside the locked set and write atomically.

Core capabilities (Wave 28.13):

* :func:`ensure_wiki` / :func:`write_wiki_page` — locked pages with templates.
* :func:`ensure_taste` / :func:`add_taste_preference` — ``$HERMES_HOME/swarm/taste.md``.
* :func:`record_decision` / :func:`detect_contradictions` / :func:`check_decision` —
  ``DECISIONS.md`` entries plus contradiction alerts against prior accepted decisions.
* :func:`extract_with_cache` / :func:`get_cached_extract` / :func:`put_cached_extract`
  — PDF/web extract cache keyed by the SHA-256 of the source bytes/text.
* :func:`add_fact` / :func:`age_facts` / :func:`list_facts` — ephemeral facts with
  ``ttl_days`` aging (``None``/``0`` = permanent), synced into ``INDEX.md``.
* :func:`build_onboard_brief` — compact 30s catch-up for ``/swarm onboard``.
* :func:`import_memory` — ``/swarm import-memory <source>`` routing tagged lines into
  pages/taste/facts with contradiction checks and idempotent de-duplication.
* :func:`wiki_inspector` — read model for a Cockpit Wiki/Memory Inspector.

All functions are import-safe in package or flat mode and return plain dicts; none
raise on bad input (they return ``{"ok": False, "error": ...}``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

try:
    from . import cascade as _cascade
    from ._common import read_text_safe
except ImportError:  # pragma: no cover - flat fallback
    import cascade as _cascade  # type: ignore
    from _common import read_text_safe  # type: ignore

try:  # Wave 28.14 ASI06 trust triage lives in _bus.memory_artifacts
    from .._bus import memory_artifacts as _trust
except Exception:  # pragma: no cover - flat / partial import
    try:
        from _bus import memory_artifacts as _trust  # type: ignore
    except Exception:
        _trust = None  # type: ignore[assignment]

WIKI_DIRNAME = "wiki"
WIKI_PAGES: tuple[str, ...] = ("INDEX", "MAP", "LANDMINES", "DECISIONS", "GLOSSARY", "ENTITIES", "LESSONS")
WIKI_FILES: tuple[str, ...] = tuple(f"{name}.md" for name in WIKI_PAGES)
WIKI_LOCKED_PAGES = frozenset(WIKI_PAGES)
FACTS_FILENAME = ".facts.jsonl"
EXTRACT_CACHE_RELPATH: tuple[str, ...] = (".cache", "extracts")
TASTE_FILENAME = "taste.md"
FACTS_START = "<!-- facts:start -->"
FACTS_END = "<!-- facts:end -->"
_TASTE_SECTION = "## Preferences"
_IMPORT_SECTION = "## Imported memory"
_DAY_SECONDS = 86400.0

# ── Wave 28.14 (ASI06): trust-origin stamping & behavioral write guards ───────
TRUST_ORIGINS: tuple[str, ...] = ("human_direct", "verified_local_tool", "untrusted_external")
TRUST_HUMAN_DIRECT = "human_direct"
TRUST_VERIFIED_LOCAL_TOOL = "verified_local_tool"
TRUST_UNTRUSTED_EXTERNAL = "untrusted_external"
UNTRUSTED_FACT_START = "<untrusted_external_fact>"
UNTRUSTED_FACT_END = "</untrusted_external_fact>"
_TRUST_ALIASES = {
    "human_direct": TRUST_HUMAN_DIRECT, "human": TRUST_HUMAN_DIRECT, "user": TRUST_HUMAN_DIRECT,
    "direct": TRUST_HUMAN_DIRECT, "primary": TRUST_HUMAN_DIRECT,
    "verified_local_tool": TRUST_VERIFIED_LOCAL_TOOL, "verified_local": TRUST_VERIFIED_LOCAL_TOOL,
    "verified": TRUST_VERIFIED_LOCAL_TOOL, "local_tool": TRUST_VERIFIED_LOCAL_TOOL,
    "local": TRUST_VERIFIED_LOCAL_TOOL, "tool": TRUST_VERIFIED_LOCAL_TOOL,
    "untrusted_external": TRUST_UNTRUSTED_EXTERNAL, "untrusted": TRUST_UNTRUSTED_EXTERNAL,
    "external": TRUST_UNTRUSTED_EXTERNAL, "web": TRUST_UNTRUSTED_EXTERNAL,
    "pdf": TRUST_UNTRUSTED_EXTERNAL, "mcp": TRUST_UNTRUSTED_EXTERNAL, "scraped": TRUST_UNTRUSTED_EXTERNAL,
}
_BEHAVIORAL_FILENAMES = frozenset({"pinned.md", "north_star.md", "taste.md", "triggers.yaml", "triggers.yml", "playbooks.db"})
_EXTERNAL_SOURCE_BITS = (
    "web", "http://", "https://", "pdf", "mcp", "scrape", "scraped", "crawl", "browser",
    "web_extract", "web_search", "external", "upload", "email", "rss", "internet", "remote", "url", "fetch",
)
_LOCAL_SOURCE_BITS = ("local", "tool", "file", "repo", "git", "pytest", "test", "shell", "terminal", "workspace", "verified")


def _normalize_trust(raw: Any = "", *, default: str = TRUST_HUMAN_DIRECT) -> str:
    if _trust is not None:
        try:
            return str(_trust.normalize_trust_origin(raw, default=default))
        except Exception:
            pass
    if raw is None or not str(raw).strip():
        return default if default in TRUST_ORIGINS else TRUST_HUMAN_DIRECT
    text = str(raw).strip().lower().replace(" ", "_").replace("-", "_")
    return _TRUST_ALIASES.get(text, TRUST_UNTRUSTED_EXTERNAL)


def triage_trust_origin(
    source: Any = "", *, source_type: str = "", tool: str = "", explicit: Any = "", default: str = TRUST_HUMAN_DIRECT
) -> str:
    """Classify a source string into an ASI06 trust tier (delegates to the shared triage)."""
    if _trust is not None:
        try:
            return str(_trust.triage_trust_origin(source, source_type=source_type, tool=tool, explicit=explicit, default=default))
        except Exception:
            pass
    if explicit is not None and str(explicit).strip():
        return _normalize_trust(explicit)
    blob = " ".join(str(x or "").strip().lower() for x in (source_type, tool, source))
    if not blob.strip():
        return _normalize_trust(default)
    if any(bit in blob for bit in _EXTERNAL_SOURCE_BITS):
        return TRUST_UNTRUSTED_EXTERNAL
    if any(bit in blob for bit in _LOCAL_SOURCE_BITS):
        return TRUST_VERIFIED_LOCAL_TOOL
    return _normalize_trust(default)


def _fence_untrusted(text: Any) -> str:
    if _trust is not None:
        try:
            return str(_trust.fence_untrusted_external(text))
        except Exception:
            pass
    s = str(text if text is not None else "")
    stripped = s.strip()
    if stripped.startswith(UNTRUSTED_FACT_START) and stripped.endswith(UNTRUSTED_FACT_END):
        return stripped
    safe = s.replace(UNTRUSTED_FACT_START, "&lt;untrusted_external_fact&gt;").replace(
        UNTRUSTED_FACT_END, "&lt;/untrusted_external_fact&gt;"
    )
    return f"{UNTRUSTED_FACT_START}\n{safe}\n{UNTRUSTED_FACT_END}"


def _fence_untrusted_inline(text: Any) -> str:
    s = str(text if text is not None else "").replace("\n", " ").strip()
    if s.startswith(UNTRUSTED_FACT_START) and s.endswith(UNTRUSTED_FACT_END):
        return s
    safe = s.replace(UNTRUSTED_FACT_START, "&lt;untrusted_external_fact&gt;").replace(
        UNTRUSTED_FACT_END, "&lt;/untrusted_external_fact&gt;"
    )
    return f"{UNTRUSTED_FACT_START}{safe}{UNTRUSTED_FACT_END}"


def _trust_stamp(trust: str) -> str:
    return f"<!-- trust_origin: {_normalize_trust(trust)} -->"


def _stamp_body(text: str, trust: str, *, sdir_target: Any = "", untrusted_fence: bool = True) -> str:
    origin = _normalize_trust(trust)
    body = str(text or "")
    if origin == TRUST_UNTRUSTED_EXTERNAL and untrusted_fence:
        body = _fence_untrusted(body)
    stamp = _trust_stamp(origin)
    if stamp in body:
        return body
    sep = "" if not body or body.endswith("\n") else "\n"
    return f"{body}{sep}{stamp}\n"


def is_behavioral_target(target: Any) -> bool:
    """True for instruction surfaces where untrusted content requires human diff sign-off."""
    if _trust is not None:
        try:
            return bool(_trust.is_behavioral_instruction_target(target))
        except Exception:
            pass
    raw = str(target or "").strip().replace("\\", "/").lower()
    if not raw:
        return False
    name = raw.rsplit("/", 1)[-1]
    if name in _BEHAVIORAL_FILENAMES:
        return True
    return "/roles/" in f"/{raw}/" and name.endswith(".md")


def guard_behavioral_promotion(
    target: Any,
    *,
    trust_origin: Any = "",
    human_diff_signoff: bool = False,
    human_approved: bool = False,
    content: Any = "",
) -> dict[str, Any]:
    """ASI06 hard-block helper for ``PINNED.md``/``NORTH_STAR.md``/``taste.md``/roles/triggers."""
    if _trust is not None:
        try:
            return dict(
                _trust.guard_behavioral_promotion(
                    target,
                    trust_origin=trust_origin,
                    human_diff_signoff=human_diff_signoff,
                    human_approved=human_approved,
                    content=content,
                )
            )
        except Exception:
            pass
    origin = _normalize_trust(trust_origin)
    behavioral = is_behavioral_target(target)
    signoff = bool(human_diff_signoff or human_approved)
    blocked = bool(behavioral and origin == TRUST_UNTRUSTED_EXTERNAL and not signoff)
    return {
        "ok": True,
        "allowed": not blocked,
        "blocked": blocked,
        "behavioral": behavioral,
        "target": str(target or ""),
        "trust_origin": origin,
        "requires_human_diff_signoff": bool(behavioral and origin == TRUST_UNTRUSTED_EXTERNAL),
        "human_diff_signoff": signoff,
        "reason": "untrusted_external_hard_blocked_without_human_diff_signoff" if blocked else "allowed",
        "error": (
            f"ASI06: untrusted_external content is hard-blocked from {target}; "
            "explicit human diff sign-off is required"
            if blocked
            else ""
        ),
    }


def write_behavioral_file(
    path: str | os.PathLike[str],
    content: Any,
    *,
    trust_origin: Any = "",
    human_diff_signoff: bool = False,
    human_approved: bool = False,
) -> dict[str, Any]:
    """Write a memory/behavioral file with ASI06 stamping and hard-block enforcement.

    Untrusted external writes to ``PINNED.md``, ``NORTH_STAR.md``, ``taste.md``, ``roles/*.md``,
    ``triggers.yaml`` or active playbook surfaces are refused unless
    ``human_diff_signoff=True``. Allowed untrusted content is fenced with
    ``<untrusted_external_fact>`` delimiters and every write carries a trust stamp.
    """
    target = Path(path).expanduser()
    origin = _normalize_trust(trust_origin)
    body = str(content if content is not None else "")
    guard = guard_behavioral_promotion(
        target,
        trust_origin=origin,
        human_diff_signoff=human_diff_signoff,
        human_approved=human_approved,
        content=body,
    )
    if guard.get("blocked"):
        return {
            "ok": False,
            "written": False,
            "blocked": True,
            "path": str(target),
            "trust_origin": origin,
            "behavioral": bool(guard.get("behavioral")),
            "requires_human_diff_signoff": True,
            "reason": guard.get("reason", ""),
            "error": guard.get("error", "ASI06 hard-block"),
        }
    suffix = target.suffix.lower()
    if suffix in (".md", ".markdown", ".txt", ".yaml", ".yml"):
        body = _stamp_body(body, origin)
    elif suffix == ".json":
        try:
            doc = json.loads(body) if body.strip() else {}
            if isinstance(doc, dict):
                doc.setdefault("trust_origin", origin)
                body = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
        except (ValueError, TypeError):
            body = _stamp_body(body, origin)
    ok = _atomic_write(target, body)
    if not ok:
        return {"ok": False, "written": False, "blocked": False, "path": str(target), "trust_origin": origin, "error": "could not write file"}
    return {
        "ok": True,
        "written": True,
        "blocked": False,
        "path": str(target),
        "trust_origin": origin,
        "behavioral": bool(guard.get("behavioral")),
        "fenced": bool(origin == TRUST_UNTRUSTED_EXTERNAL),
    }

_TASTE_TEMPLATE = (
    "# Taste — global user defaults\n\n"
    "_Global style and quality defaults inherited by every project and space._\n\n"
    f"{_TASTE_SECTION}\n"
)

_PAGE_TEMPLATES: dict[str, str] = {
    "INDEX": (
        "# INDEX — Institutional wiki\n\n"
        "_Compiled project knowledge. The seven canonical pages are locked; helpers append verified entries._\n\n"
        "## Ephemeral facts\n"
        f"{FACTS_START}\n"
        f"{FACTS_END}\n"
    ),
    "MAP": (
        "# MAP — Repository map\n\n"
        "_Subsystems, entry points and owners._\n"
    ),
    "LANDMINES": (
        "# LANDMINES — Known traps\n\n"
        "_Verified traps and ruled-out approaches._\n"
    ),
    "DECISIONS": (
        "# DECISIONS — Decision log\n\n"
        "_Accepted decisions, superseded by a newer entry when reversed._\n"
    ),
    "GLOSSARY": (
        "# GLOSSARY — Project vocabulary\n\n"
        "_Terms and canonical identifiers._\n"
    ),
    "ENTITIES": (
        "# ENTITIES — Key entities\n\n"
        "_Important entities and how they relate._\n"
    ),
    "LESSONS": (
        "# LESSONS — Verified lessons\n\n"
        "_Distilled lessons from closed work._\n"
    ),
}

# ── locking / atomic writes ───────────────────────────────────────────────────
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


def _atomic_write(path: Path, text: str) -> bool:
    """Temp-file + fsync + ``os.replace`` under a per-path re-entrant lock."""
    target = Path(path)
    tmp: Path | None = None
    with _lock_for(target):
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.parent / f".{target.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp"
            data = str(text).encode("utf-8", errors="replace")
            with open(tmp, "wb") as fh:
                fh.write(data)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(tmp, target)
            return True
        except OSError:
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            return False


# ── path resolution ───────────────────────────────────────────────────────────
def normalize_swarm_dir(path: str | os.PathLike[str]) -> Path:
    """Return the ``.swarm`` dir for an explicit swarm dir or a project root holding one."""
    p = Path(path).expanduser()
    if p.name == ".swarm":
        return p
    if (p / ".swarm").is_dir():
        return p / ".swarm"
    return p


def _layout_resolve_swarm_dir(
    project_root: str | os.PathLike[str],
    *,
    scope_id: Any = None,
    in_repo_state: bool | None = None,
) -> Path | None:
    """Delegate to ``_brain.layout.resolve_swarm_dir`` (package or flat mode)."""
    try:
        from .._brain import layout as _layout  # type: ignore
    except Exception:
        try:
            from _brain import layout as _layout  # type: ignore
        except Exception:
            _layout = None  # type: ignore[assignment]
    if _layout is not None and callable(getattr(_layout, "resolve_swarm_dir", None)):
        try:
            return Path(_layout.resolve_swarm_dir(project_root, scope_id=scope_id, in_repo_state=in_repo_state))
        except Exception:
            pass
    return None


def resolve_swarm_dir(
    *,
    project_root: str | os.PathLike[str] | None = None,
    swarm_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    scope_id: Any = None,
    in_repo_state: bool | None = None,
) -> Path:
    """Resolve a workspace's swarm state directory without polluting clean repos.

    Routes clean repos (no pre-existing ``<project_root>/.swarm``) to
    ``_brain.layout.resolve_swarm_dir`` under ``$HERMES_HOME/plugins/hermes-swarm/state/...``.
    Preserves Ghost Mode (``hidden_in_bus``) and explicit ``in_repo_state=True`` / existing ``.swarm``.
    """
    if swarm_dir is not None and str(swarm_dir).strip():
        return normalize_swarm_dir(str(swarm_dir))
    if project_root is not None and str(project_root).strip():
        root = Path(str(project_root)).expanduser()
        if in_repo_state is True:
            return root / ".swarm"
        try:
            mode = _cascade.project_storage_mode(root, home=home)
        except Exception:
            mode = "project_dir"
        if mode == "hidden_in_bus":
            try:
                return Path(_cascade.project_dna_dir(root, data_dir=data_dir))
            except Exception:
                pass
        routed = _layout_resolve_swarm_dir(root, scope_id=scope_id, in_repo_state=in_repo_state)
        if routed is not None:
            return routed
        if (root / ".swarm").exists():
            return root / ".swarm"
        base = Path(home).expanduser() if home is not None else _cascade.hermes_home_dir()
        if scope_id is not None and str(scope_id).strip():
            return base / "plugins" / "hermes-swarm" / "state" / "scopes" / str(scope_id).strip()
        h12 = hashlib.sha256(os.path.normcase(os.path.realpath(str(root))).encode("utf-8", "replace")).hexdigest()[:12]
        return base / "plugins" / "hermes-swarm" / "state" / "projects" / h12
    cwd = Path.cwd()
    routed_cwd = _layout_resolve_swarm_dir(cwd, scope_id=scope_id, in_repo_state=in_repo_state)
    if routed_cwd is not None:
        return routed_cwd
    if (cwd / ".swarm").exists():
        return normalize_swarm_dir(cwd / ".swarm")
    base = Path(home).expanduser() if home is not None else _cascade.hermes_home_dir()
    if scope_id is not None and str(scope_id).strip():
        return base / "plugins" / "hermes-swarm" / "state" / "scopes" / str(scope_id).strip()
    h12 = hashlib.sha256(os.path.normcase(os.path.realpath(str(cwd))).encode("utf-8", "replace")).hexdigest()[:12]
    return base / "plugins" / "hermes-swarm" / "state" / "projects" / h12


def wiki_dir(swarm_dir: str | os.PathLike[str]) -> Path:
    return normalize_swarm_dir(swarm_dir) / WIKI_DIRNAME


def taste_path(home: str | os.PathLike[str] | None = None) -> Path:
    """``$HERMES_HOME/swarm/taste.md`` (never creates anything)."""
    base = Path(home).expanduser() if home is not None else _cascade.hermes_home_dir()
    return base / "swarm" / TASTE_FILENAME


# ── wiki pages ────────────────────────────────────────────────────────────────
def canonical_page(page: Any) -> str:
    """Canonical page name (e.g. ``"decisions"``/``"DECISIONS.md"`` -> ``"DECISIONS"``), or ``""``."""
    raw = str(page or "").strip()
    if raw.lower().endswith(".md"):
        raw = raw[:-3]
    name = raw.upper()
    return name if name in WIKI_LOCKED_PAGES else ""


def ensure_wiki(swarm_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """Create any missing locked wiki pages from templates (idempotent)."""
    wdir = wiki_dir(swarm_dir)
    created: list[str] = []
    pages: dict[str, str] = {}
    for name in WIKI_PAGES:
        path = wdir / f"{name}.md"
        pages[name] = str(path)
        with _lock_for(path):
            if not path.exists():
                if _atomic_write(path, _PAGE_TEMPLATES[name]):
                    created.append(name)
    return {"ok": True, "dir": str(wdir), "created": created, "pages": pages, "locked": list(WIKI_PAGES)}


def read_wiki_page(swarm_dir: str | os.PathLike[str], page: Any) -> str:
    name = canonical_page(page)
    if not name:
        return ""
    return read_text_safe(wiki_dir(swarm_dir) / f"{name}.md")


def write_wiki_page(
    swarm_dir: str | os.PathLike[str],
    page: Any,
    content: Any,
    *,
    append: bool = False,
    trust_origin: Any = "",
    source: Any = "",
) -> dict[str, Any]:
    """Write (or append) one of the locked wiki pages; unknown pages are refused.

    Wave 28.14 (ASI06): every write is stamped with its trust origin, and
    ``untrusted_external`` content is wrapped in ``<untrusted_external_fact>`` delimiters.
    """
    name = canonical_page(page)
    if not name:
        return {
            "ok": False,
            "error": f"unknown wiki page {page!r}; locked pages: {', '.join(WIKI_PAGES)}",
            "locked": list(WIKI_PAGES),
        }
    origin = _normalize_trust(trust_origin) if str(trust_origin or "").strip() else triage_trust_origin(source, default=TRUST_HUMAN_DIRECT)
    path = wiki_dir(swarm_dir) / f"{name}.md"
    body = "" if content is None else str(content)
    if origin == TRUST_UNTRUSTED_EXTERNAL and body.strip():
        body = _fence_untrusted(body)
        if not body.endswith("\n"):
            body += "\n"
    if body.strip():
        body = body + _trust_stamp(origin) + "\n"
    with _lock_for(path):
        if append:
            existing = read_text_safe(path)
            if existing and not existing.endswith("\n"):
                existing += "\n"
            text = existing + body if existing else body
        else:
            text = body
        if text and not text.endswith("\n"):
            text += "\n"
        ok = _atomic_write(path, text)
    if not ok:
        return {"ok": False, "error": f"could not write wiki page {name}", "page": name, "path": str(path), "trust_origin": origin}
    return {"ok": True, "page": name, "path": str(path), "chars": len(text), "trust_origin": origin}


# ── taste.md ──────────────────────────────────────────────────────────────────
def ensure_taste(home: str | os.PathLike[str] | None = None) -> Path:
    """Create ``$HERMES_HOME/swarm/taste.md`` with its template when missing."""
    path = taste_path(home)
    with _lock_for(path):
        if not path.exists():
            _atomic_write(path, _TASTE_TEMPLATE)
    return path


def read_taste(home: str | os.PathLike[str] | None = None) -> str:
    return read_text_safe(taste_path(home))


def _bullet_payload(line: str) -> str:
    s = str(line or "").strip()
    s = re.sub(r"^[-*+]\s+", "", s)
    return s.strip()


def _payload_rule(payload: str) -> str:
    """Strip an optional leading ``` `slot`: ``` marker from a bullet payload."""
    m = re.match(r"^`[^`]+`\s*:\s*(.*)$", payload or "")
    return (m.group(1) if m else payload or "").strip()


def _norm_text(text: Any) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(text or "").lower()))


def _section_insert(text: str, heading: str, additions: Sequence[str]) -> str:
    """Insert lines at the end of markdown *heading*'s section, creating it if absent."""
    if not additions:
        return text
    lines = str(text or "").splitlines()
    target = heading.strip().lower()
    idx = next((i for i, line in enumerate(lines) if line.strip().lower() == target), -1)
    if idx < 0:
        out = list(lines)
        if out and out[-1].strip():
            out.append("")
        out.extend([heading.strip(), ""])
        out.extend(str(a) for a in additions)
        return "\n".join(out).rstrip("\n") + "\n"
    end = len(lines)
    for i in range(idx + 1, len(lines)):
        if lines[i].startswith("## "):
            end = i
            break
    pos = end
    while pos > idx + 1 and not lines[pos - 1].strip():
        pos -= 1
    out = lines[:pos] + [str(a) for a in additions] + lines[pos:]
    return "\n".join(out).rstrip("\n") + "\n"


def add_taste_preference(
    rule: Any,
    *,
    home: str | os.PathLike[str] | None = None,
    slot: str = "",
    now: float | None = None,
    trust_origin: Any = "",
    human_diff_signoff: bool = False,
    human_approved: bool = False,
) -> dict[str, Any]:
    """Append a one-line preference to ``taste.md`` under ``## Preferences`` (deduped).

    ``taste.md`` is a behavioral instruction file: ``untrusted_external`` preferences are
    hard-blocked unless explicit ``human_diff_signoff=True`` is supplied.
    """
    del now  # timestamping is owned by callers that need it
    origin = _normalize_trust(trust_origin)
    text = " ".join(str(rule or "").split())
    if not text:
        return {"ok": False, "error": "empty preference rule", "path": str(taste_path(home)), "trust_origin": origin}
    guard = guard_behavioral_promotion(
        "taste.md",
        trust_origin=origin,
        human_diff_signoff=human_diff_signoff,
        human_approved=human_approved,
        content=text,
    )
    if guard.get("blocked"):
        return {
            "ok": False,
            "blocked": True,
            "written": False,
            "duplicate": False,
            "error": str(guard.get("error") or "ASI06: untrusted_external is hard-blocked from taste.md"),
            "path": str(taste_path(home)),
            "trust_origin": origin,
            "requires_human_diff_signoff": True,
            "reason": guard.get("reason", ""),
        }
    path = ensure_taste(home)
    slot_s = str(slot or "").strip()
    display_text = _fence_untrusted_inline(text) if origin == TRUST_UNTRUSTED_EXTERNAL else text
    line = f"- `{slot_s}`: {display_text}" if slot_s else f"- {display_text}"
    rule_norm = _norm_text(text)
    with _lock_for(path):
        current = read_text_safe(path)
        for existing in current.splitlines():
            payload = _bullet_payload(existing)
            if not payload:
                continue
            if _norm_text(_payload_rule(payload)) == rule_norm:
                return {
                    "ok": True,
                    "written": False,
                    "duplicate": True,
                    "path": str(path),
                    "line": payload,
                    "trust_origin": origin,
                }
        stamp = _trust_stamp(origin)
        additions = [line] if stamp in current else [line, stamp]
        updated = _section_insert(current, _TASTE_SECTION, additions)
        ok = _atomic_write(path, updated)
    if not ok:
        return {"ok": False, "error": "could not write taste.md", "path": str(path), "trust_origin": origin}
    return {"ok": True, "written": True, "duplicate": False, "path": str(path), "line": line, "trust_origin": origin}


# ── DECISIONS.md parsing / contradiction detection ────────────────────────────
_DECISION_HEADING_RE = re.compile(r"^##\s+(D-\d+)\s*[—–\-:]+\s*(.+?)\s*$")
_DECISION_FIELD_RE = re.compile(r"^\s*[-*]\s+([A-Za-z_][A-Za-z0-9_\- ]*?)\s*:\s*(.*?)\s*$")
_TOPIC_STOP: frozenset[str] = frozenset(
    {
        "the", "a", "an", "use", "using", "prefer", "always", "never", "for", "to", "of", "and", "or",
        "in", "on", "with", "by", "from", "do", "not", "dont", "don't", "must", "should", "as", "at",
    }
)
_NEGATION_BEFORE_RE = re.compile(
    r"(?:not|no\s+longer|never|avoid|stop\s+using|stop|drop|remove|replace|without|don'?t\s+use|"
    r"do\s+not\s+use|move\s+away\s+from|switch\s+from|migrate\s+off|ban|banned|deprecate|deprecated)"
    r"\b[^.;:\n]{0,48}$",
    re.IGNORECASE,
)
_NEGATION_AFTER_RE = re.compile(
    r"^\s*(?:is|are|was|were|should\s+be|must\s+be)?\s*"
    r"(?:deprecated|banned|forbidden|removed|wrong|not\s+allowed|obsolete|dead|out)\b",
    re.IGNORECASE,
)


def _slug_tokens(text: Any) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text or "").lower())


def _slugify(text: Any, *, max_words: int = 4) -> str:
    toks = _slug_tokens(text)
    kept = [t for t in toks if t not in _TOPIC_STOP] or toks
    return "-".join(kept[:max_words]) or "general"


def _date_str(now: float | None = None) -> str:
    ts = time.time() if now is None else float(now)
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def parse_decisions(existing: Any) -> list[dict[str, Any]]:
    """Parse ``DECISIONS.md`` text, a path to it, or an iterable of lines into entries."""
    text = ""
    if existing is None:
        text = ""
    elif isinstance(existing, os.PathLike):
        text = read_text_safe(Path(existing))
    elif isinstance(existing, str):
        raw = existing
        if "\n" not in raw and len(raw) < 260:
            p = Path(raw).expanduser()
            try:
                if p.is_file():
                    raw = read_text_safe(p)
            except OSError:
                pass
        text = raw
    else:
        try:
            text = "\n".join(str(x) for x in existing)
        except TypeError:
            text = str(existing)
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        m = _DECISION_HEADING_RE.match(stripped)
        if m:
            cur = {
                "id": m.group(1),
                "title": m.group(2).strip(),
                "topic": "",
                "choice": "",
                "status": "accepted",
                "date": "",
                "supersedes": [],
                "rationale": "",
            }
            out.append(cur)
            continue
        if stripped.startswith("## "):
            cur = None
            continue
        if cur is None:
            continue
        fm = _DECISION_FIELD_RE.match(line)
        if not fm:
            continue
        key = fm.group(1).strip().lower()
        val = fm.group(2).strip()
        if key in ("topic", "scope"):
            cur["topic"] = val
        elif key == "choice":
            cur["choice"] = val
        elif key == "status":
            cur["status"] = val.lower() or "accepted"
        elif key == "date":
            cur["date"] = val
        elif key == "supersedes":
            cur["supersedes"] = [x.upper() for x in re.split(r"[,\s]+", val) if x]
        elif key == "rationale":
            cur["rationale"] = val
        elif key == "trust_origin":
            cur["trust_origin"] = val.strip().lower()
    return out


def active_decisions(decisions: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Decisions that are neither retired nor superseded by another recorded decision."""
    items = [dict(d) for d in (decisions or [])]
    superseded: set[str] = set()
    for d in items:
        for sid in d.get("supersedes") or []:
            superseded.add(str(sid).strip().upper())
    out: list[dict[str, Any]] = []
    for d in items:
        status = str(d.get("status") or "accepted").strip().lower()
        if status in ("superseded", "rejected", "deprecated", "retired"):
            continue
        if str(d.get("id") or "").strip().upper() in superseded:
            continue
        out.append(d)
    return out


def _derive_topic_choice(title: str, topic: str, choice: str) -> tuple[str, str]:
    """Normalize ``(topic, choice)`` from explicit values or the decision phrase."""
    title_s = " ".join(str(title or "").split())
    topic_s = str(topic or "").strip()
    choice_s = str(choice or "").strip()
    if not topic_s and not choice_s:
        m = re.match(
            r"^(?:use|prefer|adopt|standardize\s+on|switch\s+to|choose|pick)\s+(.+?)\s+(?:for|as)\s+(.+)$",
            title_s,
            re.IGNORECASE,
        )
        if m:
            choice_s, topic_s = m.group(1).strip(), m.group(2).strip()
    if not choice_s:
        choice_s = title_s
    if not topic_s:
        if choice_s and _norm_text(choice_s) != _norm_text(title_s):
            ctoks = set(_slug_tokens(choice_s))
            rest = [t for t in _slug_tokens(title_s) if t not in ctoks and t not in _TOPIC_STOP]
            topic_s = " ".join(rest) if rest else title_s
        else:
            topic_s = title_s
    return _slugify(topic_s, max_words=5), _norm_text(choice_s)


def _decision_choice_phrase(d: Mapping[str, Any]) -> str:
    raw = str(d.get("choice") or "").strip()
    return raw or str(d.get("title") or "").strip()


def _active_decision_list(existing: Any) -> list[dict[str, Any]]:
    if isinstance(existing, list) and (not existing or isinstance(existing[0], Mapping)):
        return active_decisions(existing)
    return active_decisions(parse_decisions(existing))


def detect_contradictions(text: Any, existing: Any) -> list[dict[str, Any]]:
    """Flag statements in *text* that negate an existing accepted decision's choice.

    Deterministic, no LLM: negations (``not``, ``stop using``, ``avoid``, ``deprecated`` …)
    within a short window around a prior decision's choice phrase raise an alert.
    """
    probe = str(text or "")
    if not probe.strip():
        return []
    low = probe.lower()
    alerts: list[dict[str, Any]] = []
    for d in _active_decision_list(existing):
        phrase = _decision_choice_phrase(d)
        tokens = _slug_tokens(phrase)
        if not tokens:
            continue
        pattern = re.compile(r"\b" + r"\s+".join(re.escape(t) for t in tokens[:6]) + r"\b", re.IGNORECASE)
        for m in pattern.finditer(low):
            window_before = low[max(0, m.start() - 64):m.start()]
            window_after = low[m.end():m.end() + 44]
            if _NEGATION_BEFORE_RE.search(window_before) or _NEGATION_AFTER_RE.match(window_after):
                suggestion = ""
                tail = low[m.end():m.end() + 120]
                sm = re.search(
                    r"(?:switch(?:ing)?\s+to|replace\s+with|adopt|migrate\s+to|instead\s+use|use)\s+"
                    r"([a-z0-9][a-z0-9 _\-]{1,40})",
                    tail,
                )
                if sm:
                    suggestion = sm.group(1).strip().rstrip(".,;")
                alerts.append(
                    {
                        "id": d.get("id", ""),
                        "kind": "negated_choice",
                        "title": d.get("title", ""),
                        "topic": d.get("topic", ""),
                        "prior_choice": phrase,
                        "new_choice": suggestion,
                        "match": m.group(0),
                        "message": (
                            f"contradicts {d.get('id', '?')} ({d.get('title', '')}): text negates "
                            f"'{phrase}'" + (f" and suggests '{suggestion}'" if suggestion else "")
                        ),
                    }
                )
                break
    return alerts


def format_decision(decision: Mapping[str, Any]) -> str:
    """Render one decision as its canonical Markdown block."""
    origin = _normalize_trust(decision.get("trust_origin"))
    untrusted = origin == TRUST_UNTRUSTED_EXTERNAL
    title = _fence_untrusted_inline(decision.get("title", "")) if untrusted else str(decision.get("title", ""))
    choice = _fence_untrusted_inline(decision.get("choice", "")) if untrusted else str(decision.get("choice", ""))
    lines = [
        f"## {decision.get('id', 'D-0001')} — {title}".rstrip(),
        f"- topic: {decision.get('topic', '')}",
        f"- choice: {choice}",
        f"- status: {decision.get('status') or 'accepted'}",
        f"- date: {decision.get('date', '')}",
        f"- trust_origin: {origin}",
    ]
    supersedes = [str(s).strip() for s in (decision.get("supersedes") or []) if str(s).strip()]
    if supersedes:
        lines.append("- supersedes: " + ", ".join(supersedes))
    rationale = " ".join(str(decision.get("rationale") or "").split())
    if rationale:
        if untrusted:
            rationale = _fence_untrusted_inline(rationale)
        lines.append(f"- rationale: {rationale}")
    return "\n".join(lines) + "\n" + _trust_stamp(origin) + "\n"


def _coerce_supersedes(supersedes: Any) -> list[str]:
    if not supersedes:
        return []
    if isinstance(supersedes, str):
        return [x.upper() for x in re.split(r"[,\s]+", supersedes) if x]
    out: list[str] = []
    for item in supersedes:
        for tok in re.split(r"[,\s]+", str(item)):
            if tok:
                out.append(tok.upper())
    return out


def record_decision(
    swarm_dir: str | os.PathLike[str],
    title: Any = "",
    *,
    topic: str = "",
    choice: str = "",
    rationale: str = "",
    status: str = "accepted",
    supersedes: Any = (),
    block: bool = False,
    force: bool = False,
    now: float | None = None,
    author: str = "",
    trust_origin: Any = "",
) -> dict[str, Any]:
    """Append a decision to ``DECISIONS.md`` and alert on contradictions with prior entries."""
    del author  # kept for call-site symmetry; not encoded in the block yet
    origin = _normalize_trust(trust_origin)
    title_s = " ".join(str(title or "").split())
    if not title_s:
        return {"ok": False, "error": "decision title required"}
    ensure_wiki(swarm_dir)
    path = wiki_dir(swarm_dir) / "DECISIONS.md"
    existing = parse_decisions(path)
    active = active_decisions(existing)
    topic_k, choice_k = _derive_topic_choice(title_s, topic, choice)
    supersedes_list = _coerce_supersedes(supersedes)
    choice_display = choice.strip() if str(choice or "").strip() else title_s

    alerts: list[dict[str, Any]] = []
    for d in active:
        did = str(d.get("id") or "").upper()
        if did in supersedes_list:
            continue
        prior_topic = str(d.get("topic") or "").strip().lower()
        prior_choice_key = _norm_text(_decision_choice_phrase(d))
        if prior_topic and prior_topic == topic_k and prior_choice_key != choice_k:
            alerts.append(
                {
                    "id": d.get("id", ""),
                    "kind": "topic_conflict",
                    "title": d.get("title", ""),
                    "topic": topic_k,
                    "prior_choice": _decision_choice_phrase(d),
                    "new_choice": choice_display,
                    "message": (
                        f"contradicts {d.get('id', '?')} ({d.get('title', '')}): topic '{topic_k}' "
                        f"was decided as '{_decision_choice_phrase(d)}'"
                    ),
                }
            )
    probe = f"{title_s}. {rationale}".strip()
    seen_ids = {str(a.get("id")) for a in alerts}
    for alert in detect_contradictions(probe, active):
        if str(alert.get("id")) not in seen_ids:
            alerts.append(alert)
            seen_ids.add(str(alert.get("id")))
    alert = bool(alerts)

    if alert and block and not force:
        return {
            "ok": True,
            "recorded": False,
            "blocked": True,
            "alert": True,
            "contradictions": alerts,
            "decision": None,
            "path": str(path),
            "message": alerts[0].get("message", "contradiction detected") if alerts else "contradiction detected",
        }

    nums = [int(m.group(1)) for d in existing if (m := re.fullmatch(r"D-(\d+)", str(d.get("id") or "")))]
    new_id = f"D-{(max(nums) + 1) if nums else 1:04d}"
    decision = {
        "id": new_id,
        "title": title_s,
        "topic": topic_k,
        "choice": choice_display,
        "choice_key": choice_k,
        "status": str(status or "accepted").strip().lower() or "accepted",
        "date": _date_str(now),
        "supersedes": supersedes_list,
        "rationale": " ".join(str(rationale or "").split()),
        "trust_origin": origin,
    }
    block_text = format_decision(decision)
    with _lock_for(path):
        current = read_text_safe(path)
        if current and not current.endswith("\n"):
            current += "\n"
        if current and not current.endswith("\n\n"):
            current += "\n"
        _atomic_write(path, current + block_text)
    out_decision = {k: v for k, v in decision.items() if k != "choice_key"}
    return {
        "ok": True,
        "recorded": True,
        "alert": alert,
        "contradictions": alerts,
        "decision": out_decision,
        "path": str(path),
        "trust_origin": origin,
        "message": alerts[0].get("message", "") if alerts else "",
    }


def check_decision(swarm_dir: str | os.PathLike[str], text: Any) -> dict[str, Any]:
    """Check free text for contradictions against this workspace's active decisions."""
    path = wiki_dir(swarm_dir) / "DECISIONS.md"
    active = active_decisions(parse_decisions(path))
    alerts = detect_contradictions(text, active)
    return {
        "ok": True,
        "alert": bool(alerts),
        "contradictions": alerts,
        "checked": len(active),
        "message": alerts[0].get("message", "") if alerts else "",
    }


# ── ephemeral facts with ttl_days aging ───────────────────────────────────────
def facts_path(swarm_dir: str | os.PathLike[str]) -> Path:
    return wiki_dir(swarm_dir) / FACTS_FILENAME


def _read_fact_rows(swarm_dir: str | os.PathLike[str]) -> list[dict[str, Any]]:
    raw = read_text_safe(facts_path(swarm_dir))
    rows: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(rec, dict) and str(rec.get("text") or "").strip():
            rows.append(rec)
    return rows


def _write_fact_rows(swarm_dir: str | os.PathLike[str], rows: Sequence[Mapping[str, Any]]) -> bool:
    body = "\n".join(json.dumps(dict(r), ensure_ascii=False, sort_keys=True) for r in rows)
    if body:
        body += "\n"
    return _atomic_write(facts_path(swarm_dir), body)


def _fact_view(rec: Mapping[str, Any], now: float) -> dict[str, Any]:
    out = dict(rec)
    expires = rec.get("expires_at")
    try:
        expires_f = float(expires) if expires is not None else None
    except (TypeError, ValueError):
        expires_f = None
    expired = bool(expires_f is not None and expires_f <= now)
    out["expired"] = expired
    out["days_left"] = None if expires_f is None else round((expires_f - now) / _DAY_SECONDS, 2)
    trust = _normalize_trust(rec.get("trust_origin"))
    out["trust_origin"] = trust
    out["untrusted"] = bool(trust == TRUST_UNTRUSTED_EXTERNAL)
    return out


def add_fact(
    swarm_dir: str | os.PathLike[str],
    text: Any,
    *,
    ttl_days: float | int | None = None,
    topic: str = "",
    source: str = "",
    trust_origin: Any = "",
    now: float | None = None,
) -> dict[str, Any]:
    """Store an ephemeral fact; ``ttl_days > 0`` expires it, ``None``/``0`` is permanent.

    Wave 28.14 (ASI06): facts carry a normalized ``trust_origin``; untrusted external text
    is stored fenced in ``<untrusted_external_fact>`` delimiters.
    """
    origin = _normalize_trust(trust_origin)
    body = " ".join(str(text or "").split())
    if not body:
        return {"ok": False, "error": "fact text required", "trust_origin": origin}
    if origin == TRUST_UNTRUSTED_EXTERNAL:
        body = _fence_untrusted_inline(body)
    now_f = float(now if now is not None else time.time())
    ttl_val: float | None = None
    if ttl_days is not None and ttl_days != "":
        try:
            ttl_f = float(ttl_days)
        except (TypeError, ValueError):
            return {"ok": False, "error": "ttl_days must be a number"}
        if ttl_f > 0:
            ttl_val = ttl_f
    ensure_wiki(swarm_dir)
    topic_s = " ".join(str(topic or "").split())
    expires_at = (now_f + ttl_val * _DAY_SECONDS) if ttl_val is not None else None
    fid = "F-" + hashlib.sha256(f"{topic_s.lower()}|{_norm_text(body)}".encode("utf-8")).hexdigest()[:12]
    fact = {
        "id": fid,
        "text": body,
        "topic": topic_s,
        "source": str(source or "").strip(),
        "trust_origin": origin,
        "created_at": now_f,
        "ttl_days": ttl_val,
        "expires_at": expires_at,
    }
    rows = _read_fact_rows(swarm_dir)
    existing = next((r for r in rows if str(r.get("id") or "") == fid), None)
    duplicate = existing is not None
    if duplicate:
        rows = [fact if str(r.get("id") or "") == fid else r for r in rows]
    else:
        rows.append(fact)
    _write_fact_rows(swarm_dir, rows)
    _sync_index_facts(swarm_dir, rows, now_f)
    return {
        "ok": True,
        "fact": _fact_view(fact, now_f),
        "duplicate": duplicate,
        "path": str(facts_path(swarm_dir)),
        "trust_origin": origin,
    }


def list_facts(
    swarm_dir: str | os.PathLike[str],
    *,
    now: float | None = None,
    include_expired: bool = False,
) -> list[dict[str, Any]]:
    """Return live facts (or all facts with ``include_expired=True``), TTL-filtered."""
    now_f = float(now if now is not None else time.time())
    views = [_fact_view(r, now_f) for r in _read_fact_rows(swarm_dir)]
    if not include_expired:
        views = [v for v in views if not v.get("expired")]
    views.sort(key=lambda v: (float(v.get("created_at") or 0.0), str(v.get("id") or "")))
    return views


def age_facts(swarm_dir: str | os.PathLike[str], *, now: float | None = None) -> dict[str, Any]:
    """Prune expired ephemeral facts from disk and re-sync ``INDEX.md``."""
    now_f = float(now if now is not None else time.time())
    rows = _read_fact_rows(swarm_dir)
    expired: list[dict[str, Any]] = []
    keep: list[dict[str, Any]] = []
    for r in rows:
        if _fact_view(r, now_f).get("expired"):
            expired.append(r)
        else:
            keep.append(r)
    if expired:
        _write_fact_rows(swarm_dir, keep)
    if rows or expired:
        _sync_index_facts(swarm_dir, keep, now_f)
    return {
        "ok": True,
        "total": len(rows),
        "expired": len(expired),
        "pruned": bool(expired),
        "expired_ids": [str(r.get("id") or "") for r in expired],
        "remaining": len(keep),
    }


def _sync_index_facts(swarm_dir: str | os.PathLike[str], rows: Sequence[Mapping[str, Any]], now: float) -> bool:
    index_path = wiki_dir(swarm_dir) / "INDEX.md"
    if not index_path.exists():
        return False
    live = [_fact_view(r, now) for r in rows]
    live = [v for v in live if not v.get("expired")]
    live.sort(key=lambda v: (float(v.get("created_at") or 0.0), str(v.get("id") or "")), reverse=True)
    lines: list[str] = []
    for v in live[:50]:
        prefix = f"[{v.get('topic')}] " if v.get("topic") else ""
        ttl = f" _(ttl {int(float(v.get('ttl_days') or 0))}d)_" if v.get("ttl_days") else ""
        lines.append(f"- {prefix}{v.get('text', '')}{ttl}")
    block = "\n".join(lines)
    text = read_text_safe(index_path)
    if FACTS_START in text and FACTS_END in text:
        pre, rest = text.split(FACTS_START, 1)
        _, post = rest.split(FACTS_END, 1)
        body = ("\n" + block + "\n") if block else "\n"
        new_text = pre + FACTS_START + body + FACTS_END + post
    else:
        tag_block = (block + "\n") if block else ""
        new_text = (
            text.rstrip("\n")
            + "\n\n## Ephemeral facts\n"
            + FACTS_START
            + "\n"
            + tag_block
            + FACTS_END
            + "\n"
        )
    return _atomic_write(index_path, new_text)


# ── SHA-256 extract cache ─────────────────────────────────────────────────────
def sha256_hex(data: Any) -> str:
    """SHA-256 hex digest of bytes/bytearray/memoryview or the UTF-8 text of anything else."""
    if isinstance(data, str):
        raw = data.encode("utf-8", errors="replace")
    elif isinstance(data, (bytes, bytearray, memoryview)):
        raw = bytes(data)
    else:
        raw = str(data).encode("utf-8", errors="replace")
    return hashlib.sha256(raw).hexdigest()


def extract_cache_key(source: Any) -> str:
    """Cache key for a PDF/web extract source (SHA-256 of the source content)."""
    return sha256_hex(source)


def extract_cache_dir(swarm_dir: str | os.PathLike[str]) -> Path:
    return wiki_dir(swarm_dir).joinpath(*EXTRACT_CACHE_RELPATH)


def _resolve_cache_dir(swarm_dir: Any = None, cache_dir: Any = None) -> Path:
    if cache_dir is not None and str(cache_dir).strip():
        return Path(str(cache_dir)).expanduser()
    if swarm_dir is not None and str(swarm_dir).strip():
        return extract_cache_dir(str(swarm_dir))
    raise ValueError("swarm_dir or cache_dir required")


def get_cached_extract(
    swarm_dir: str | os.PathLike[str] | None = None,
    source: Any = "",
    *,
    cache_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Look up a cached extract by the SHA-256 of *source*; returns ``None`` on a miss."""
    try:
        root = _resolve_cache_dir(swarm_dir, cache_dir)
    except ValueError:
        return None
    key = extract_cache_key(source)
    path = root / f"{key}.json"
    raw = read_text_safe(path)
    if not raw:
        return None
    try:
        rec = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(rec, dict) or rec.get("sha256") != key:
        return None
    out = dict(rec)
    out["cached"] = True
    out["cache_path"] = str(path)
    return out


def put_cached_extract(
    swarm_dir: str | os.PathLike[str] | None = None,
    source: Any = "",
    text: Any = "",
    *,
    cache_dir: str | os.PathLike[str] | None = None,
    kind: str = "",
    source_url: str = "",
    meta: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Store extracted text keyed by the SHA-256 of *source*."""
    root = _resolve_cache_dir(swarm_dir, cache_dir)
    key = extract_cache_key(source)
    path = root / f"{key}.json"
    text_s = text if isinstance(text, str) else ("" if text is None else str(text))
    record = {
        "sha256": key,
        "chars": len(text_s),
        "text": text_s,
        "kind": str(kind or ""),
        "source_url": str(source_url or ""),
        "meta": dict(meta) if isinstance(meta, Mapping) else {},
        "created_at": float(now if now is not None else time.time()),
    }
    ok = _atomic_write(path, json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    if not ok:
        return {"ok": False, "error": "could not write extract cache", "sha256": key, "path": str(path)}
    out = dict(record)
    out.update({"ok": True, "cached": False, "path": str(path)})
    return out


def extract_with_cache(
    swarm_dir: str | os.PathLike[str] | None = None,
    source: Any = "",
    extractor: Any = None,
    *,
    cache_dir: str | os.PathLike[str] | None = None,
    kind: str = "",
    source_url: str = "",
    meta: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Return a cached extract for *source*, else run ``extractor(source)`` once and cache it."""
    key = extract_cache_key(source)
    hit = get_cached_extract(swarm_dir, source, cache_dir=cache_dir)
    if hit is not None:
        out = dict(hit)
        out["ok"] = True
        out["cached"] = True
        return out
    if not callable(extractor):
        return {"ok": False, "error": "extractor callable required", "sha256": key, "cached": False, "text": ""}
    try:
        extracted = extractor(source)
    except Exception as exc:  # extractor failures surface as dicts, never raise
        return {"ok": False, "error": f"extract failed: {exc}", "sha256": key, "cached": False, "text": ""}
    text: Any = extracted
    extracted_meta: dict[str, Any] = {}
    ext_kind = kind
    ext_url = source_url
    if isinstance(extracted, Mapping):
        if extracted.get("text") is not None:
            text = extracted.get("text")
        elif extracted.get("content") is not None:
            text = extracted.get("content")
        else:
            text = ""
        if isinstance(extracted.get("meta"), Mapping):
            extracted_meta.update(extracted["meta"])
        ext_kind = ext_kind or str(extracted.get("kind") or "")
        ext_url = ext_url or str(extracted.get("source_url") or "")
    merged_meta = dict(extracted_meta)
    if isinstance(meta, Mapping):
        merged_meta.update(meta)
    stored = put_cached_extract(
        swarm_dir,
        source,
        text,
        cache_dir=cache_dir,
        kind=ext_kind,
        source_url=ext_url,
        meta=merged_meta,
        now=now,
    )
    if not stored.get("ok"):
        return stored
    return {**stored, "ok": True, "cached": False}


def extract_cache_stats(
    swarm_dir: str | os.PathLike[str] | None = None,
    *,
    cache_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Small read model for the extract cache (entry count, total chars and bytes)."""
    try:
        root = _resolve_cache_dir(swarm_dir, cache_dir)
    except ValueError:
        return {"ok": False, "error": "swarm_dir or cache_dir required", "entries": 0, "chars": 0, "bytes": 0}
    entries = 0
    total_chars = 0
    total_bytes = 0
    try:
        files = sorted(root.glob("*.json")) if root.is_dir() else []
    except OSError:
        files = []
    for path in files:
        raw = read_text_safe(path)
        if not raw:
            continue
        entries += 1
        total_bytes += len(raw.encode("utf-8", errors="replace"))
        try:
            rec = json.loads(raw)
            total_chars += int(rec.get("chars") or len(str(rec.get("text") or "")))
        except (ValueError, TypeError):
            pass
    return {"ok": True, "dir": str(root), "entries": entries, "chars": total_chars, "bytes": total_bytes}


# ── onboard catch-up ──────────────────────────────────────────────────────────
def _content_lines(text: str, *, limit: int = 6) -> list[str]:
    """Non-boilerplate bullets/lines from a wiki page or taste.md."""
    out: list[str] = []
    for raw in str(text or "").splitlines():
        s = raw.strip()
        if not s or s.startswith("#") or s.startswith("<!--"):
            continue
        if s.startswith("_") and s.endswith("_"):
            continue
        s = re.sub(r"^[-*+]\s+", "", s).strip()
        s = re.sub(r"^\d+[.)]\s+", "", s).strip()
        if not s:
            continue
        out.append(s)
        if len(out) >= limit:
            break
    return out


def build_onboard_brief(
    *,
    project_root: str | os.PathLike[str] | None = None,
    swarm_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    max_chars: int = 6000,
    now: float | None = None,
    age: bool = True,
) -> dict[str, Any]:
    """``/swarm onboard`` — a compact, accurate 30s catch-up brief from the compiled wiki."""
    sdir = resolve_swarm_dir(project_root=project_root, swarm_dir=swarm_dir, home=home)
    ensure_wiki(sdir)
    ensure_taste(home)
    now_f = float(now if now is not None else time.time())
    aged = age_facts(sdir, now=now_f) if age else {"expired": 0, "pruned": False}
    wdir = wiki_dir(sdir)
    pages = {name: read_text_safe(wdir / f"{name}.md") for name in WIKI_PAGES}
    taste_text = read_taste(home)
    decisions = parse_decisions(pages["DECISIONS"])
    active = active_decisions(decisions)
    facts = list_facts(sdir, now=now_f)
    project_name = sdir.parent.name if sdir.name == ".swarm" else sdir.name

    landmines = _content_lines(pages["LANDMINES"], limit=50)
    lessons = _content_lines(pages["LESSONS"], limit=50)
    glossary = _content_lines(pages["GLOSSARY"], limit=50)
    entities = _content_lines(pages["ENTITIES"], limit=50)
    map_lines = _content_lines(pages["MAP"], limit=50)
    taste_lines = _content_lines(taste_text, limit=6)

    sections: list[tuple[str, list[str]]] = []
    sections.append(("Taste (global)", taste_lines[:6]))
    decision_lines: list[str] = []
    for d in active[:8]:
        line = f"{d.get('id')} — {d.get('title')}"
        if d.get("topic") and d.get("choice") and _norm_text(d.get("choice")) != _norm_text(d.get("title")):
            line += f" (topic: {d.get('topic')}, choice: {d.get('choice')})"
        decision_lines.append(line)
    sections.append(("Decisions (active)", decision_lines))
    sections.append(("Landmines", landmines[:8]))
    sections.append(("Lessons", lessons[:6]))
    fan_lines = []
    for f in facts[:10]:
        prefix = f"[{f.get('topic')}] " if f.get("topic") else ""
        ttl = f" _(ttl {int(float(f.get('ttl_days') or 0))}d)_" if f.get("ttl_days") else ""
        fan_lines.append(f"{prefix}{f.get('text', '')}{ttl}")
    sections.append(("Live facts", fan_lines))
    sections.append(("Glossary", glossary[:6]))
    sections.append(("Entities", entities[:6]))
    sections.append(("Map", map_lines[:6]))
    sections.append(("Index", _content_lines(pages["INDEX"], limit=4)))

    header = f"# Swarm onboard — {project_name}\n"
    stats_line = (
        f"_{len(active)} active decision(s) · {len(facts)} live fact(s) · "
        f"{len(landmines)} landmine(s) · {int(aged.get('expired') or 0)} expired fact(s) pruned_"
    )
    parts: list[str] = [header, stats_line, ""]
    for heading, lines in sections:
        if not lines:
            continue
        parts.append(f"## {heading}")
        parts.extend(f"- {ln}" for ln in lines)
        parts.append("")
    parts.append("## Read next")
    parts.extend(f"- `.swarm/wiki/{name}.md`" for name in WIKI_PAGES)
    brief = "\n".join(parts).strip() + "\n"
    truncated = False
    try:
        budget = int(max_chars) if max_chars is not None else 0
    except (TypeError, ValueError):
        budget = 0
    if budget > 0 and len(brief) > budget:
        truncated = True
        cut = brief[: max(0, budget - 24)]
        if "\n" in cut:
            cut = cut.rsplit("\n", 1)[0]
        brief = cut.rstrip() + "\n…(truncated)\n"

    return {
        "ok": True,
        "brief": brief,
        "chars": len(brief),
        "truncated": truncated,
        "swarm_dir": str(sdir),
        "project": project_name,
        "taste_included": bool(taste_lines),
        "taste": taste_lines[:6],
        "decisions": [
            {
                "id": d.get("id", ""),
                "title": d.get("title", ""),
                "topic": d.get("topic", ""),
                "choice": d.get("choice", ""),
            }
            for d in active
        ],
        "landmines": landmines,
        "lessons": lessons,
        "glossary": glossary,
        "entities": entities,
        "map": map_lines,
        "facts": facts,
        "expired_facts_pruned": int(aged.get("expired") or 0),
        "pages": [f".swarm/wiki/{name}.md" for name in WIKI_PAGES],
        "generated_at": now_f,
    }


# ── import-memory ─────────────────────────────────────────────────────────────
_TAG_ROUTE: dict[str, str] = {
    "decision": "DECISIONS", "decisions": "DECISIONS", "decide": "DECISIONS",
    "landmine": "LANDMINES", "landmines": "LANDMINES", "trap": "LANDMINES", "traps": "LANDMINES",
    "pitfall": "LANDMINES",
    "lesson": "LESSONS", "lessons": "LESSONS", "learned": "LESSONS",
    "glossary": "GLOSSARY", "term": "GLOSSARY", "definition": "GLOSSARY",
    "entity": "ENTITIES", "entities": "ENTITIES",
    "map": "MAP", "architecture": "MAP", "layout": "MAP",
    "taste": "TASTE", "taste.md": "TASTE", "preference": "TASTE", "preferences": "TASTE", "prefer": "TASTE",
    "fact": "FACTS", "facts": "FACTS", "ephemeral": "FACTS",
}
_HEADING_ROUTES: tuple[tuple[str, str], ...] = (
    ("decision", "DECISIONS"), ("landmine", "LANDMINES"), ("trap", "LANDMINES"), ("pitfall", "LANDMINES"),
    ("ruled out", "LANDMINES"), ("lesson", "LESSONS"), ("learned", "LESSONS"), ("memory", "LESSONS"),
    ("glossary", "GLOSSARY"), ("vocab", "GLOSSARY"), ("terminology", "GLOSSARY"), ("entit", "ENTITIES"),
    ("map", "MAP"), ("architecture", "MAP"), ("layout", "MAP"), ("taste", "TASTE"), ("prefer", "TASTE"),
    ("style", "TASTE"), ("fact", "FACTS"), ("ephemeral", "FACTS"),
)
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$")
_TAG_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_.\- ]{0,24}?)\s*:\s+(.*)$")


def _heading_route(heading: str) -> str:
    low = str(heading or "").strip().lower()
    for needle, route in _HEADING_ROUTES:
        if needle in low:
            return route
    return ""


def _iter_memory_entries(text: str):
    """Yield ``(route, explicit_tag, entry_text)`` for importable memory lines."""
    fence = False
    heading_route = ""
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        s = line.strip()
        if s.startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        if s.startswith("#"):
            heading_route = _heading_route(s.lstrip("#").strip())
            continue
        if not s or set(s) <= set("-_*= "):
            continue
        m = _BULLET_RE.match(line)
        content = m.group(1).strip() if m else s
        explicit_route = ""
        tag_m = _TAG_RE.match(content)
        if tag_m:
            tag = tag_m.group(1).strip().lower()
            if tag in _TAG_ROUTE:
                explicit_route = _TAG_ROUTE[tag]
                content = tag_m.group(2).strip()
        if not content:
            continue
        yield (explicit_route or heading_route or "LESSONS"), bool(explicit_route), content


def _parse_import_decision(content: str) -> dict[str, str]:
    raw = str(content or "").strip()
    if "|" in raw:
        parts = [p.strip() for p in raw.split("|") if p.strip()]
        if len(parts) >= 3:
            return {"title": parts[0], "topic": parts[1], "choice": parts[2]}
        if len(parts) == 2:
            return {"title": parts[0], "topic": parts[1], "choice": ""}
    return {"title": raw, "topic": "", "choice": ""}


def _insert_import_bullets(text: str, bullets: Sequence[str]) -> str:
    if not bullets:
        return text
    lines = str(text or "").splitlines()
    idx = next((i for i, ln in enumerate(lines) if ln.strip().lower() == _IMPORT_SECTION.lower()), -1)
    if idx < 0:
        out = list(lines)
        if out and out[-1].strip():
            out.append("")
        out.extend([_IMPORT_SECTION, ""])
        out.extend(bullets)
        return "\n".join(out).rstrip("\n") + "\n"
    end = len(lines)
    for i in range(idx + 1, len(lines)):
        if lines[i].startswith("## "):
            end = i
            break
    pos = end
    while pos > idx + 1 and not lines[pos - 1].strip():
        pos -= 1
    out = lines[:pos] + list(bullets) + lines[pos:]
    return "\n".join(out).rstrip("\n") + "\n"


def _page_seen_norms(text: str) -> set[str]:
    seen: set[str] = set()
    for raw in str(text or "").splitlines():
        if not raw.strip():
            continue
        payload = _bullet_payload(raw)
        if payload:
            seen.add(_norm_text(payload))
    return seen


def import_memory(
    source: Any = None,
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    project_root: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    text: Any = None,
    ttl_days: float | int | None = None,
    now: float | None = None,
    max_entries: int = 500,
    trust_origin: Any = "",
    source_trust: Any = "",
    human_diff_signoff: bool = False,
) -> dict[str, Any]:
    """``/swarm import-memory <source>`` — route memory lines into wiki pages, taste and facts.

    Supports a file, a directory of ``.md``/``.txt`` files, or raw ``text=``. Lines can be
    tagged (``decision:``, ``landmine:``, ``lesson:``, ``glossary:``, ``entity:``, ``taste:``,
    ``fact:``) or grouped under markdown headings. Re-imports are idempotent.

    Wave 28.14 (ASI06): every imported line is stamped with its trust origin. Web/PDF/MCP
    sources triage to ``untrusted_external``; their content is fenced in
    ``<untrusted_external_fact>`` delimiters and taste promotion is hard-blocked without
    explicit ``human_diff_signoff=True``.
    """
    now_f = float(now if now is not None else time.time())
    sdir = resolve_swarm_dir(project_root=project_root, swarm_dir=swarm_dir, home=home)
    explicit_trust = trust_origin if str(trust_origin or "").strip() else source_trust
    if str(explicit_trust or "").strip():
        import_trust = _normalize_trust(explicit_trust)
    elif text is not None:
        import_trust = triage_trust_origin(source, default=TRUST_HUMAN_DIRECT)
    else:
        import_trust = triage_trust_origin(source, source_type="file", default=TRUST_VERIFIED_LOCAL_TOOL)
    sources: list[tuple[str, str]] = []
    if text is not None:
        sources.append((str(source or "<text>"), str(text)))
    else:
        raw_source = str(source or "").strip()
        if not raw_source:
            return {"ok": False, "error": "memory source required"}
        src = Path(raw_source).expanduser()
        try:
            if src.is_dir():
                for child in sorted(src.iterdir(), key=lambda p: p.name.lower()):
                    if child.is_file() and child.suffix.lower() in (".md", ".txt", ".markdown"):
                        sources.append((str(child), read_text_safe(child)))
            elif src.is_file():
                sources.append((str(src), read_text_safe(src)))
        except OSError as exc:
            return {"ok": False, "error": f"cannot read memory source: {exc}"}
        if not sources:
            return {"ok": False, "error": f"no memory source at {raw_source}"}

    ensure_wiki(sdir)
    ensure_taste(home)
    wdir = wiki_dir(sdir)
    seen: dict[str, set[str]] = {name: _page_seen_norms(read_text_safe(wdir / f"{name}.md")) for name in WIKI_PAGES}
    pending: dict[str, list[str]] = {name: [] for name in WIKI_PAGES}
    counts: dict[str, int] = {name: 0 for name in WIKI_PAGES}
    skipped: list[str] = []
    decisions_recorded: list[dict[str, Any]] = []
    contradictions: list[dict[str, Any]] = []
    taste_added = 0
    facts_added = 0
    blocked_entries: list[str] = []
    existing_decision_titles: set[str] = {
        _norm_text(d.get("title")) for d in parse_decisions(wdir / "DECISIONS.md")
    }
    processed = 0
    budget = max(1, int(max_entries))

    for label, content in sources:
        source_name = Path(label).name or label
        for route, explicit, entry in _iter_memory_entries(content):
            del explicit
            if processed >= budget:
                skipped.append(entry)
                continue
            processed += 1
            if route == "TASTE":
                res = add_taste_preference(
                    entry, home=home, trust_origin=import_trust,
                    human_diff_signoff=human_diff_signoff,
                )
                if res.get("written"):
                    taste_added += 1
                elif res.get("blocked"):
                    blocked_entries.append(entry)
                    skipped.append(entry)
                else:
                    skipped.append(entry)
                continue
            if route == "FACTS":
                res = add_fact(
                    sdir, entry, ttl_days=ttl_days, source=source_name,
                    trust_origin=import_trust, now=now_f,
                )
                if res.get("ok") and not res.get("duplicate"):
                    facts_added += 1
                else:
                    skipped.append(entry)
                continue
            if route == "DECISIONS":
                dec_in = _parse_import_decision(entry)
                title_norm = _norm_text(dec_in["title"])
                if not title_norm or title_norm in existing_decision_titles:
                    skipped.append(entry)
                    continue
                res = record_decision(
                    sdir,
                    dec_in["title"],
                    topic=dec_in["topic"],
                    choice=dec_in["choice"],
                    rationale=f"Imported from {source_name}",
                    now=now_f,
                    trust_origin=import_trust,
                )
                if res.get("ok") and res.get("recorded"):
                    existing_decision_titles.add(title_norm)
                    counts["DECISIONS"] = counts.get("DECISIONS", 0) + 1
                    decisions_recorded.append(
                        {
                            "id": res["decision"]["id"],
                            "title": res["decision"]["title"],
                            "alert": bool(res.get("alert")),
                            "contradictions": res.get("contradictions") or [],
                        }
                    )
                    contradictions.extend(res.get("contradictions") or [])
                else:
                    skipped.append(entry)
                continue
            norm = _norm_text(entry)
            if not norm or norm in seen[route]:
                skipped.append(entry)
                continue
            seen[route].add(norm)
            pending[route].append(entry)
            counts[route] = counts.get(route, 0) + 1

    for page_name, entries in pending.items():
        if not entries:
            continue
        path = wdir / f"{page_name}.md"
        if import_trust == TRUST_UNTRUSTED_EXTERNAL:
            bullets = [f"- {_fence_untrusted_inline(e)}" for e in entries]
        else:
            bullets = [f"- {e}" for e in entries]
        if import_trust != TRUST_HUMAN_DIRECT or _trust_stamp(import_trust) not in read_text_safe(path):
            bullets.append(_trust_stamp(import_trust))
        with _lock_for(path):
            current = read_text_safe(path)
            updated = _insert_import_bullets(current, bullets)
            _atomic_write(path, updated)

    counts["TASTE"] = taste_added
    counts["FACTS"] = facts_added
    counts_nonzero = {k: v for k, v in counts.items() if v}
    return {
        "ok": True,
        "source": ", ".join(label for label, _ in sources),
        "sources": [label for label, _ in sources],
        "swarm_dir": str(sdir),
        "imported": sum(counts.values()),
        "counts": counts_nonzero,
        "decisions": decisions_recorded,
        "contradictions": contradictions,
        "taste": taste_added,
        "facts": facts_added,
        "trust_origin": import_trust,
        "blocked": blocked_entries,
        "blocked_count": len(blocked_entries),
        "skipped": skipped,
        "skipped_count": len(skipped),
    }


# ── Cockpit Wiki/Memory Inspector read model ──────────────────────────────────
def wiki_inspector(
    swarm_dir: str | os.PathLike[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Structured read model of the compiled wiki, taste.md, decisions and facts."""
    sdir = resolve_swarm_dir(project_root=project_root, swarm_dir=swarm_dir, home=home)
    now_f = float(now if now is not None else time.time())
    ensure_wiki(sdir)
    pages: list[dict[str, Any]] = []
    for name in WIKI_PAGES:
        path = wiki_dir(sdir) / f"{name}.md"
        body = read_text_safe(path)
        try:
            st = path.stat()
            updated_at: float | None = float(st.st_mtime)
        except OSError:
            updated_at = None
        pages.append(
            {
                "name": name,
                "file": f"{name}.md",
                "path": str(path),
                "exists": path.is_file(),
                "chars": len(body),
                "lines": len(body.splitlines()),
                "updated_at": updated_at,
                "excerpt": "\n".join(_content_lines(body, limit=3)),
            }
        )
    tp = ensure_taste(home)
    taste_text = read_taste(home)
    decisions = parse_decisions(wiki_dir(sdir) / "DECISIONS.md")
    active = active_decisions(decisions)
    all_facts = list_facts(sdir, now=now_f, include_expired=True)
    live = [f for f in all_facts if not f.get("expired")]
    return {
        "ok": True,
        "wiki_dir": str(wiki_dir(sdir)),
        "pages": pages,
        "taste": {
            "path": str(tp),
            "exists": tp.is_file(),
            "chars": len(taste_text),
            "lines": len(taste_text.splitlines()),
            "excerpt": "\n".join(_content_lines(taste_text, limit=3)),
        },
        "decisions": {
            "total": len(decisions),
            "active": len(active),
            "items": [
                {
                    "id": d.get("id", ""),
                    "title": d.get("title", ""),
                    "topic": d.get("topic", ""),
                    "choice": d.get("choice", ""),
                }
                for d in active
            ],
        },
        "facts": {"live": len(live), "expired": len(all_facts) - len(live), "items": live},
        "generated_at": now_f,
    }


# Convenience aliases used by command surfaces / tests.
onboard = build_onboard_brief
check_contradictions = detect_contradictions
decision_contradictions = detect_contradictions
extract_cache = extract_with_cache

__all__ = [
    "EXTRACT_CACHE_RELPATH",
    "FACTS_FILENAME",
    "WIKI_FILES",
    "WIKI_LOCKED_PAGES",
    "WIKI_PAGES",
    "active_decisions",
    "add_fact",
    "add_taste_preference",
    "age_facts",
    "build_onboard_brief",
    "canonical_page",
    "check_contradictions",
    "check_decision",
    "decision_contradictions",
    "detect_contradictions",
    "ensure_taste",
    "ensure_wiki",
    "extract_cache",
    "extract_cache_dir",
    "extract_cache_key",
    "extract_cache_stats",
    "extract_with_cache",
    "facts_path",
    "format_decision",
    "get_cached_extract",
    "import_memory",
    "list_facts",
    "normalize_swarm_dir",
    "onboard",
    "parse_decisions",
    "put_cached_extract",
    "read_taste",
    "read_wiki_page",
    "record_decision",
    "resolve_swarm_dir",
    "sha256_hex",
    "taste_path",
    "wiki_dir",
    "wiki_inspector",
    "write_wiki_page",
]

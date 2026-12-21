"""Avatar, role, artifact, claim, escalation, and human identity label helpers."""

from __future__ import annotations

import hashlib
import mimetypes
import os
import re
from typing import Any

from .room_auth import (
    _FENCED_CODE_RE,
    _json_load,
    _policies_module,
    _short,
)

_RAW_ID_RE = re.compile(r"^(?:[0-9a-f]{6,16}|\d+_[0-9a-f]{6})$", re.IGNORECASE)
_MENTION_RE = re.compile(r"@([a-zA-Z0-9][a-zA-Z0-9_.-]{1,48})")
_AVATAR_ROLES = frozenset({
    "primary",
    "coordinator",
    "lead",
    "architect",
    "strategist",
    "planner",
    "coder",
    "designer",
    "documenter",
    "verifier",
    "auditor",
    "breaker",
    "debugger",
    "security",
    "perf",
    "devops",
    "researcher",
    "librarian",
    "briefer",
    "analyst",
    "secretary",
    "chore",
    "editor",
    "critic",
    "synthesizer",
    "refinery",
})


_COORDINATOR_ROLE_ALIASES = frozenset({"coordinator", "lead", "supervisor", "orchestrator", "parent", "sub-coordinator"})


def _is_coordinator_role(profile: str) -> bool:
    key = str(profile or "").strip().lower()
    if not key:
        return False
    pmod = _policies_module()
    fn = getattr(pmod, "is_coordinator_role", None) if pmod is not None else None
    if callable(fn):
        try:
            return bool(fn(key))
        except Exception:
            pass
    return key in _COORDINATOR_ROLE_ALIASES


_AVATAR_ALIAS_MAP: dict[str, str] = {
    "owner": "primary",
    "authority": "primary",
    "orchestrator": "coordinator",
    "parent": "coordinator",
    "supervisor": "lead",
    "sub-coordinator": "lead",
    "sub_coordinator": "lead",
    "fuzzer": "breaker",
    "red-team": "breaker",
    "redteam": "breaker",
    "adversarial": "breaker",
    "bugfix": "debugger",
    "debug": "debugger",
    "triager": "debugger",
    "sec": "security",
    "appsec": "security",
    "pentest": "security",
    "performance": "perf",
    "benchmark": "perf",
    "profiler": "perf",
    "infra": "devops",
    "sre": "devops",
    "release_manager": "devops",
    "release-manager": "devops",
    "deploy": "devops",
    "scout": "researcher",
    "explorer": "researcher",
    "reader": "researcher",
    "inspector": "researcher",
    "forensics": "researcher",
    "curator": "librarian",
    "analytics": "analyst",
    "data": "analyst",
    "metrics": "analyst",
    "roadmap": "planner",
    "pm": "planner",
    "scribe": "secretary",
    "minutes": "secretary",
    "janitor": "chore",
    "hygiene": "chore",
    "cleanup": "chore",
    "steward": "chore",
    "ui": "designer",
    "ux": "designer",
    "visual": "designer",
    "visual-designer": "designer",
    "docs": "documenter",
    "writer": "documenter",
    "technical-writer": "documenter",
    "copywriter": "editor",
    "copy-writer": "editor",
    "proofreader": "editor",
    "ux_critic": "critic",
    "ux-critic": "critic",
    "a11y_auditor": "critic",
    "a11y-auditor": "critic",
    "a11y": "critic",
    "fact_checker": "auditor",
    "fact-checker": "auditor",
    "synth": "synthesizer",
    "judge": "verifier",
    "reviewer": "verifier",
    "tester": "verifier",
    "qa": "verifier",
    "integrator": "refinery",
    "merger": "refinery",
}

_FRIENDLY_KIND_MAP: dict[str, str] = {
    "image": "Image",
    "screenshot": "Image",
    "visual_diff": "Visual diff",
    "diff": "Changes",
    "patch": "Changes",
    "delta": "Changes",
    "verdict": "Review",
    "scope_digest": "Summary",
    "context_pack": "Notes",
    "report": "Report",
    "note": "Notes",
    "log": "Log",
    "proof_log": "Proof log",
    "proof_report": "Proof report",
    "evidence": "Check",
    "url": "Link",
    "link": "Link",
    "data": "Data",
    "file": "File",
}

_FRIENDLY_ROLE_MAP: dict[str, str] = {
    "primary": "Primary",
    "coordinator": "Coordinator",
    "lead": "Team Lead",
    "architect": "Architect",
    "strategist": "Strategist",
    "planner": "Planner",
    "coder": "Developer",
    "designer": "Designer",
    "documenter": "Writer",
    "verifier": "Reviewer",
    "auditor": "Auditor",
    "breaker": "Stress Tester",
    "debugger": "Debugger",
    "security": "Security",
    "perf": "Performance",
    "devops": "DevOps",
    "researcher": "Researcher",
    "librarian": "Knowledge",
    "briefer": "Briefing",
    "analyst": "Analyst",
    "secretary": "Notes",
    "chore": "Cleanup",
    "editor": "Editor",
    "critic": "Critic",
    "synthesizer": "Synthesizer",
    "refinery": "Integrator",
}


def _friendly_kind_label(raw_kind: str = "", raw_type: str = "") -> str:
    for cand in (raw_type, raw_kind):
        k = str(cand or "").strip().lower()
        if k in _FRIENDLY_KIND_MAP:
            return _FRIENDLY_KIND_MAP[k]
    raw = str(raw_type or raw_kind or "file").strip()
    return raw.replace("_", " ").replace("-", " ").title() or "File"


def _friendly_role_label(profile: str = "", avatar_role: str = "") -> str:
    for cand in (profile, avatar_role):
        k = str(cand or "").strip().lower()
        if k in _FRIENDLY_ROLE_MAP:
            return _FRIENDLY_ROLE_MAP[k]
    raw = str(profile or avatar_role or "teammate").strip()
    return raw.replace("_", " ").replace("-", " ").title() or "Teammate"


_PHASE_BADGE_MAP: dict[str, str] = {
    "running": "● running",
    "active": "● running",
    "planning": "◐ planning",
    "spawning": "◐ starting up",
    "paused": "❚❚ paused",
    "waiting": "◌ waiting",
    "blocked": "■ blocked",
    "finished": "✓ finished",
    "closed": "✓ finished",
    "cancelled": "× cancelled",
    "failed": "× failed",
}


def _phase_badge(phase: str = "") -> str:
    """One friendly status badge for a phase word (``running`` → ``● running``)."""
    key = str(phase or "").strip().lower()
    if not key:
        return _PHASE_BADGE_MAP["running"]
    return _PHASE_BADGE_MAP.get(key, key.replace("_", " "))


def _round_phrase(round_num: int = 0, total: int = 0) -> str:
    """``Round 2 of 5`` — user-facing copy for what the engine calls an epoch.

    ``total <= 0`` means the campaign is open-ended (no round cap), so the phrase
    never prints a fake ceiling.
    """
    try:
        num = max(1, int(round_num or 1))
    except (TypeError, ValueError):
        num = 1
    try:
        cap = max(0, int(total or 0))
    except (TypeError, ValueError):
        cap = 0
    if cap <= 0:
        return f"Round {num} · open-ended"
    return f"Round {num} of {cap}"


def _round_line(campaign: Any) -> str:
    """Friendly round line for a board campaign dict, or ``""`` when there is none."""
    if not isinstance(campaign, dict) or not campaign:
        return ""
    cur = campaign.get("current_epoch") or campaign.get("round") or 1
    total = campaign.get("max_epochs")
    state = str(campaign.get("state") or "").strip().lower()
    bits = [_round_phrase(int(cur or 1), int(total or 0))]
    if state:
        bits.append(_phase_badge(state).lstrip("●✓❚❚■◌◐× "))
    return " · ".join(b for b in bits if b)


def _ref_badge(ref: Any) -> str:
    """``#12`` for a message/board reference, tolerating a leading ``#``/``id:``."""
    raw = str(ref if ref is not None else "").strip()
    if not raw:
        return ""
    if raw.startswith("#"):
        return raw if raw[1:].isdigit() else ""
    raw = raw.rsplit(":", 1)[-1] if ":" in raw else raw
    return f"#{raw}" if raw.isdigit() else ""


_MESSAGE_BADGE_MAP: dict[str, str] = {
    "need_decision": "Ask",
    "steer": "Steer",
    "verdict": "Review",
    "info": "Note",
}


def _message_badge(kind: str = "") -> str:
    """Friendly kind label for a board message (``need_decision`` → ``Ask``)."""
    key = str(kind or "").strip().lower()
    return _MESSAGE_BADGE_MAP.get(key, key.replace("_", " ").title() or "Note")


def _duration_text(seconds: Any) -> str:
    """``3m 21s`` / ``48s`` / ``2h 05m`` — compact human duration, never raw floats."""
    try:
        total = int(max(0.0, float(seconds or 0.0)))
    except (TypeError, ValueError):
        total = 0
    if total < 60:
        return f"{total}s"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {sec:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


_WATCHDOG_ESC_RE = re.compile(r"\[watchdog\s*pause\]", re.IGNORECASE)
_ESC_TAG_RE = re.compile(
    r"(?:<!--\s*swarm[^>]*-->|\[(?:Watchdog\s*Pause|NEEDS_INFO|Escalation\s*#\d+|swarm-notice[^\]]*)\]|\(id=\d+\))",
    re.IGNORECASE,
)


def _is_watchdog_escalation(body: str) -> bool:
    return bool(_WATCHDOG_ESC_RE.search(str(body or "")))


def _clean_escalation_summary(body: str, *, is_watchdog: bool = False, limit: int = 140) -> str:
    cleaned = _ESC_TAG_RE.sub(" ", str(body or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" :-—–")
    if is_watchdog and (
        not cleaned
        or cleaned.lower().startswith("the team stopped making progress")
        or cleaned.lower().startswith("automated nudges stalled")
    ):
        return "Team stalled without progress — approve to continue or send guidance."
    return _clean_preview(cleaned, limit)


_HASH_SUFFIX_RE = re.compile(r"#[0-9a-fA-F]{6,16}$")
_INTERNAL_SCRATCH_CLAIM_RE = re.compile(
    r"(?:^|.*[/\\])(?:swarm-bus|plugin-data)[/\\].*?[/\\]scratch[/\\]sw-[^/\\]+(?:[/\\].*)?$",
    re.IGNORECASE,
)
_BARE_SW_SCRATCH_RE = re.compile(r"^scratch[/\\]sw-[^/\\]+(?:[/\\].*)?$", re.IGNORECASE)
_SCOPE_PREFIX_RE = re.compile(r"(?:^|(?<=/))sw-[A-Za-z0-9_-]+/", re.IGNORECASE)


def _is_internal_scratch_claim(item: str) -> bool:
    norm = str(item or "").strip().replace("\\", "/")
    if not norm:
        return False
    return bool(_INTERNAL_SCRATCH_CLAIM_RE.match(norm) or _BARE_SW_SCRATCH_RE.match(norm))


def _clean_claim_display_path(item: str) -> str:
    norm = str(item or "").strip().replace("\\", "/").lstrip("./")
    if not norm:
        return ""
    norm = re.sub(r"(?:^|.*?)scratch/sw-[^/]+/", "scratch/", norm, flags=re.IGNORECASE)
    cleaned = _SCOPE_PREFIX_RE.sub("", norm).lstrip("/")
    return cleaned or norm


def _truncate_word_boundary(text: str, limit: int) -> str:
    if limit <= 0 or not text:
        return ""
    if len(text) <= limit:
        return text
    head = text[: max(1, limit - 1)]
    m_ws = re.search(r"^(.*)\s+\S*$", head, re.DOTALL)
    if m_ws and len(m_ws.group(1).strip()) >= limit // 2:
        return m_ws.group(1).rstrip() + "…"
    return head.rstrip() + "…"


def _classify_artifact_presentation(
    *,
    raw_type: str,
    att_kind: str,
    name: str,
    path: str,
    mime: str,
    body_prefix: str,
) -> tuple[str, str, str, bool]:
    """Return ``(effective_kind, category, friendly_kind, is_prose_note)`` for an artifact."""
    rt = str(raw_type or "").strip().lower()
    ak = str(att_kind or "file").strip().lower()
    nm = str(name or "").strip().lower()
    ext = os.path.splitext(str(path or nm).strip().lower())[1] if (path or nm) else ""
    looks_diff = (
        ext in _DIFF_EXTS
        or rt in ("diff", "patch")
        or "diff" in str(mime or "").lower()
        or "patch" in str(mime or "").lower()
        or str(body_prefix or "").lstrip().startswith(("diff --git ", "--- ", "@@ "))
    )
    if rt == "context_pack" or nm.startswith("brief:"):
        return ak, "note", "Notes", True
    if rt == "evidence" or ak == "verdict":
        return ak, "check", _friendly_kind_label(ak, rt), False
    if ak == "image":
        return ak, "image", _friendly_kind_label(ak, rt), False
    if (not looks_diff) and (
        rt in ("note", "summary", "scope_digest", "report")
        or (rt == "delta" and (nm in ("submit", "summary", "note", "handoff") or not str(path or "").strip()))
    ):
        eff_kind = "note" if rt in ("delta", "note", "summary") else ak
        friendly = (
            "Report"
            if nm == "submit"
            else ("Summary" if rt == "scope_digest" else ("Note" if rt in ("delta", "note", "summary") else _friendly_kind_label(eff_kind, rt)))
        )
        return eff_kind, "note", friendly, True
    return ak, "diff", _friendly_kind_label(ak, rt), False


def _clean_artifact_name(name: str, path: str = "", art_id: int = 0) -> str:
    raw = str(name or "").strip() or (os.path.basename(path) if path else "") or (f"artifact-{art_id}" if art_id else "file")
    return _HASH_SUFFIX_RE.sub("", raw).strip() or raw


def _normalized_artifact_stem(name: str, path: str = "") -> str:
    base = _clean_artifact_name(name, path)
    base_clean = os.path.basename(base.replace("\\", "/")).strip().lower()
    stem, _ext = os.path.splitext(base_clean)
    return stem or base_clean


def _normalize_avatar_role(profile: str, role_name: str = "") -> str:
    p_raw = str(profile or "").strip().lower()
    if p_raw in _AVATAR_ROLES:
        return p_raw
    if p_raw in _AVATAR_ALIAS_MAP:
        return _AVATAR_ALIAS_MAP[p_raw]
    pmod = _policies_module()
    fn = getattr(pmod, "normalize_avatar_role", None) if pmod is not None else None
    if callable(fn):
        try:
            mapped = str(fn(role_name=role_name, role_profile=profile))
            if mapped in _AVATAR_ROLES and (mapped != "coder" or not p_raw):
                return mapped
        except Exception:
            pass
    rn = str(role_name or "").strip().lower()
    if rn in _AVATAR_ROLES:
        return rn
    if rn in _AVATAR_ALIAS_MAP:
        return _AVATAR_ALIAS_MAP[rn]
    if "debug" in rn or "bugfix" in rn:
        return "debugger"
    if "secur" in rn or "pentest" in rn or "appsec" in rn:
        return "security"
    if "perf" in rn or "bench" in rn or "profil" in rn:
        return "perf"
    if "devops" in rn or "infra" in rn or "release" in rn or re.search(r"\bsre\b", rn):
        return "devops"
    if "synth" in rn:
        return "synthesizer"
    if "critic" in rn or "a11y" in rn:
        return "critic"
    if "editor" in rn or "copywrit" in rn or "proofread" in rn:
        return "editor"
    if "coord" in rn or "orchestr" in rn:
        return "coordinator"
    if "lead" in rn or "supervis" in rn:
        return "lead"
    if "arch" in rn:
        return "architect"
    if "strat" in rn:
        return "strategist"
    if "plan" in rn or "roadmap" in rn or re.search(r"\bpm\b", rn):
        return "planner"
    if "analy" in rn or "metric" in rn or re.search(r"\bdata\b", rn):
        return "analyst"
    if "secretar" in rn or "scribe" in rn or "minute" in rn:
        return "secretary"
    if "chore" in rn or "janit" in rn or "hygien" in rn or "clean" in rn or "steward" in rn:
        return "chore"
    if "librar" in rn or "knowledge" in rn or "curat" in rn:
        return "librarian"
    if "research" in rn or "scout" in rn or "explor" in rn:
        return "researcher"
    if "brief" in rn:
        return "briefer"
    if "design" in rn or "visual" in rn or "ui" in rn or "ux" in rn or "css" in rn:
        return "designer"
    if "break" in rn or "fuzz" in rn or "red-team" in rn or "redteam" in rn or "adversar" in rn:
        return "breaker"
    if "audit" in rn or "fact_check" in rn or "fact-check" in rn:
        return "auditor"
    if "verif" in rn or "review" in rn or "test" in rn or "qa" in rn:
        return "verifier"
    if "doc" in rn or "readme" in rn or "writ" in rn:
        return "documenter"
    if "refin" in rn or "merg" in rn or "integrat" in rn:
        return "refinery"
    return "coder"


def _clean_preview(text: str, limit: int = 120) -> str:
    if not text:
        return ""
    s = _FENCED_CODE_RE.sub(" ", str(text))
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    joined = re.sub(r"\s+", " ", " ".join(lines)).strip()
    if len(joined) <= limit:
        return joined
    cut = joined[: max(1, limit - 1)].rsplit(" ", 1)[0]
    if len(cut) < limit // 2:
        cut = joined[: max(1, limit - 1)]
    return cut.rstrip(" ,;:") + "…"


def _split_goal_headline(goal: str) -> tuple[str, str]:
    cleaned = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not cleaned:
        return "", ""
    # Split first sentence cleanly
    m = re.match(r"^(.{12,140}?[.!?])(?:\s+|$)(.*)$", cleaned)
    if m:
        head = m.group(1).strip()
        tail = m.group(2).strip()
    else:
        head = cleaned
        tail = ""
    if len(head) > 96:
        short = head[:95].rsplit(" ", 1)[0]
        if len(short) < 40:
            short = head[:95]
        rest = head[len(short):].strip()
        head = short.rstrip(" ,;:") + "…"
        tail = f"{rest} {tail}".strip() if tail else rest
    if len(tail) > 240:
        tail = _clean_preview(tail, 240)
    return head, tail


_PROJECT_PREFIX_RE = re.compile(
    r"^(?:\[?WORK\s+PACKET\]?:?\s*)?(?:(?:Project\s+root|Repo(?:\s+root)?|Workspace|ENV|Working\s+dir(?:ectory)?)\s*:\s*\S+(?:\s*\([^)]*\))?[\s.—–:;-]*)+",
    re.IGNORECASE,
)
_LANE_PREFIX_RE = re.compile(r"(LANE\s+@[a-zA-Z0-9_.-]+\s*[—–:-]\s*.+)", re.IGNORECASE)


def _strip_project_boilerplate(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    cleaned = _PROJECT_PREFIX_RE.sub("", txt).strip()
    lane_m = _LANE_PREFIX_RE.search(cleaned or txt)
    if lane_m:
        return lane_m.group(1).strip()
    return cleaned or txt


def _clean_objective(raw: str, fallback: str = "") -> str:
    txt = _strip_project_boilerplate(str(raw or ""))
    if not txt:
        return fallback
    first_line = txt.splitlines()[0].strip()
    first_line = re.sub(r"^\[?WORK PACKET\]?:?\s*", "", first_line, flags=re.IGNORECASE)
    return _clean_preview(first_line, 90) or fallback


_PROOF_ARTIFACT_TYPES = frozenset({
    "image", "screenshot", "visual_diff", "proof_log", "proof_report",
})
_REAL_DELIVERABLE_ARTIFACT_TYPES = frozenset({
    "file", "diff", "url", "data",
})
_INTERNAL_ARTIFACT_TYPES = frozenset({
    "evidence", "context_pack", "scope_digest", "verdict", "delta", "note",
})
_DELIVERABLE_ARTIFACT_TYPES = _REAL_DELIVERABLE_ARTIFACT_TYPES | _PROOF_ARTIFACT_TYPES | frozenset({"report"})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_PROOF_IMAGE_EXTS = _IMAGE_EXTS | frozenset({".svg"})
_PROOF_LOG_EXTS = frozenset({".txt", ".log", ".json", ".md", ".csv"})
_DIFF_EXTS = frozenset({".diff", ".patch"})
_INTERNAL_ARTIFACT_NAME_RE = re.compile(
    r"^(?:brief:|evidence:|chore_sweep:|structured-output-\d+|submit$|completion[-_]receipt\.json$|receipt\.json$)",
    re.IGNORECASE,
)
_PROOF_NAME_TOKEN_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:proof|verify|verification|verified|check|checks|test|tests|qa\d*|probe|audit|smoke|bench|benchmark|console|screenshot|render|capture|visual[-_]?diff)(?:[^a-z0-9]|$)",
    re.IGNORECASE,
)
_SENSITIVE_INDEX_BASENAMES = frozenset({
    ".env", "auth.json", "credentials.json", "secrets.json", "id_rsa", "id_ed25519", "id_dsa", "id_ecdsa",
})
_SENSITIVE_INDEX_EXTS = frozenset({
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3",
})
_IGNORED_INDEX_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"})
_EXTRA_MIME_TYPES: dict[str, str] = {
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".mjs": "text/javascript",
    ".cjs": "text/javascript",
    ".js": "text/javascript",
    ".ts": "text/typescript",
    ".tsx": "text/tsx",
    ".jsx": "text/jsx",
    ".md": "text/markdown",
    ".toml": "application/toml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".json": "application/json",
    ".log": "text/plain",
}
_STUB_ARTIFACT_MAX_BYTES = 120


def _is_sensitive_index_path(raw_path: str) -> bool:
    """Return True for secret, DB, VCS, or dependency paths that must never be auto-indexed."""
    norm = str(raw_path or "").strip().replace("\\", "/")
    if not norm:
        return True
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts or ".." in parts:
        return True
    if any(p.lower() in _IGNORED_INDEX_DIRS for p in parts[:-1]):
        return True
    base = parts[-1].lower()
    if base in _SENSITIVE_INDEX_BASENAMES or base.startswith(".env.") or base.startswith("credentials.") or base.startswith("secrets."):
        return True
    _, ext = os.path.splitext(base)
    if ext in _SENSITIVE_INDEX_EXTS:
        return True
    return False


def _guess_mime_type(path_or_name: str, fallback: str = "") -> str:
    """Best-effort MIME type lookup for a filename/path with no external deps."""
    fb = str(fallback or "").strip()
    if fb:
        return fb[:96]
    raw = str(path_or_name or "").strip().split("?", 1)[0].split("#", 1)[0]
    if not raw:
        return ""
    _, ext = os.path.splitext(raw.lower())
    if ext in _EXTRA_MIME_TYPES:
        return _EXTRA_MIME_TYPES[ext]
    guessed, _enc = mimetypes.guess_type(raw)
    return str(guessed or "")[:96]


def guess_mime_and_sha256(path: str, *, max_bytes: int = 8 * 1024 * 1024) -> tuple[str, int, str]:
    """Return ``(mime_type, byte_size, sha256_hex)`` using bounded chunked reads.

    Files larger than ``max_bytes`` still report their MIME type and byte size,
    with an empty ``sha256_hex`` to avoid blocking the Board API on giant blobs.
    """
    mime = _guess_mime_type(path)
    try:
        st = os.stat(path)
    except OSError:
        return mime, 0, ""
    byte_size = int(st.st_size)
    if byte_size > max_bytes:
        return mime, byte_size, ""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
    except OSError:
        return mime, byte_size, ""
    return mime, byte_size, digest.hexdigest()


def _is_proof_artifact(
    *,
    raw_type: str,
    kind: str,
    name: str,
    path: str,
    mime: str,
    meta: Any,
) -> bool:
    """Domain-agnostic check for verification proof artifacts (visuals, diffs, proof logs/reports)."""
    if raw_type in _PROOF_ARTIFACT_TYPES or kind in _PROOF_ARTIFACT_TYPES:
        return True
    m_l = str(mime or "").strip().lower()
    if m_l.startswith("image/"):
        return True
    for cand in (path, name):
        c = str(cand or "").strip().lower().split("?", 1)[0].split("#", 1)[0]
        ext = os.path.splitext(c)[1] if c else ""
        if ext in _PROOF_IMAGE_EXTS:
            return True
    meta_d = meta if isinstance(meta, dict) else {}
    if str(meta_d.get("tier") or "").strip().lower() == "proof" or meta_d.get("is_proof") is True:
        return True
    if raw_type in ("log", "proof_log", "proof_report") or kind == "log":
        base = os.path.basename(str(path or name or "").replace("\\", "/"))
        if _PROOF_NAME_TOKEN_RE.search(base) or _PROOF_NAME_TOKEN_RE.search(str(name or "")):
            return True
        if any(meta_d.get(k) not in (None, "", []) for k in ("run_cmd", "cmd", "command", "exit_code", "returncode")):
            return True
    return False


def classify_artifact_tier(
    art_or_type: Any,
    *,
    name: str = "",
    path: str = "",
    mime: str = "",
    kind: str = "",
    body_len: int = 0,
    meta: Any = None,
) -> str:
    """Classify an artifact strictly into ``'deliverable' | 'proof' | 'internal'``."""
    if isinstance(art_or_type, dict):
        rt = str(art_or_type.get("type") or "").strip().lower()
        k = str(kind or art_or_type.get("kind") or "").strip().lower()
        nm = str(name or art_or_type.get("name") or "").strip()
        pt = str(path or art_or_type.get("path") or "").strip()
        mm = str(mime or art_or_type.get("mime") or art_or_type.get("mime_type") or "").strip()
        blen = int(body_len or art_or_type.get("body_len") or art_or_type.get("bytes") or art_or_type.get("byte_size") or 0)
        mt = meta if meta is not None else art_or_type.get("meta")
    else:
        rt = str(art_or_type or "").strip().lower()
        k = str(kind or "").strip().lower()
        nm = str(name or "").strip()
        pt = str(path or "").strip()
        mm = str(mime or "").strip()
        blen = int(body_len or 0)
        mt = meta

    nm_l = nm.lower()
    base_l = os.path.basename(pt.replace("\\", "/")).lower() if pt else os.path.basename(nm_l.replace("\\", "/"))
    # 1. Hard internal plumbing names / types never leak into Deliverables or Proof.
    if _INTERNAL_ARTIFACT_NAME_RE.match(nm_l) or _INTERNAL_ARTIFACT_NAME_RE.match(base_l):
        return "internal"
    if rt in ("evidence", "context_pack", "scope_digest", "verdict", "delta"):
        return "internal"
    # Tiny stub markdown placeholders (e.g. 73B `artifact.md`) are internal noise.
    if rt in ("report", "note") and base_l == "artifact.md" and 0 <= blen < _STUB_ARTIFACT_MAX_BYTES:
        return "internal"
    # 2. Proof artifacts (images/SVGs/screenshots/visual_diff/verified logs/reports).
    if _is_proof_artifact(raw_type=rt, kind=k, name=nm, path=pt, mime=mm or _guess_mime_type(pt or nm), meta=mt):
        return "proof"
    # 3. Remaining internal-only types (notes, unverified plain logs).
    if rt in ("note", "log"):
        return "internal"
    # 4. Real deliverables.
    if rt in _REAL_DELIVERABLE_ARTIFACT_TYPES or rt == "report" or k in ("file", "diff", "url", "data", "report"):
        return "deliverable"
    return "internal"


def _infer_attachment_kind(
    mime: str = "",
    raw_kind: str = "",
    name: str = "",
    uri: str = "",
    path: str = "",
) -> str:
    k = str(raw_kind or "").strip().lower()
    if k in ("image", "screenshot", "visual_diff", "media"):
        return "image"
    if k in ("diff", "patch"):
        return "diff"
    if k in ("url", "link"):
        return "url"
    if k in ("verdict", "evidence", "scope_digest", "context_pack"):
        return k
    m = str(mime or "").strip().lower()
    if m.startswith("image/") and "svg" not in m:
        return "image"
    if "diff" in m or "patch" in m:
        return "diff"
    for cand in (name, path, uri):
        c = str(cand or "").strip().lower().split("?", 1)[0].split("#", 1)[0]
        ext = os.path.splitext(c)[1] if c else ""
        if ext in _IMAGE_EXTS and m != "text/plain":
            return "image"
        if ext in _DIFF_EXTS:
            return "diff"
    if k in ("log", "report", "data", "note", "file", "delta"):
        return k
    if str(uri or "").startswith(("http://", "https://")):
        return "url"
    return "file"


def _slim_attachment_descriptor(raw_att: Any, *, fallback_id: int = 0) -> dict[str, Any] | None:
    if isinstance(raw_att, str):
        s = raw_att.strip()
        if not s:
            return None
        nm = os.path.basename(s) or s
        return {
            "artifact_id": int(fallback_id or 0),
            "kind": _infer_attachment_kind(name=nm, path=s),
            "name": nm[:128],
            "mime": "",
            "sha256": "",
            "bytes": 0,
            "path": s[:300],
            "uri": "",
            "caption": "",
        }
    if not isinstance(raw_att, dict):
        return None
    art_id = int(raw_att.get("artifact_id") or raw_att.get("id") or fallback_id or 0)
    mime = str(raw_att.get("mime") or raw_att.get("mime_type") or "")[:96].strip()
    sha = str(raw_att.get("sha256") or "")[:64].strip()
    path = str(raw_att.get("path") or raw_att.get("file_path") or "")[:300].strip()
    uri = str(raw_att.get("uri") or raw_att.get("url") or "")[:300].strip()
    name = str(raw_att.get("name") or raw_att.get("filename") or (os.path.basename(path) if path else "") or "")[:128].strip()
    raw_kind = str(raw_att.get("kind") or raw_att.get("type") or "")
    kind = _infer_attachment_kind(mime=mime, raw_kind=raw_kind, name=name, uri=uri, path=path)
    byte_sz = int(raw_att.get("bytes") or raw_att.get("byte_size") or raw_att.get("size") or 0)
    caption = _clean_preview(str(raw_att.get("caption") or raw_att.get("alt") or ""), 160)
    if not (art_id or sha or uri or path or name):
        return None
    return {
        "artifact_id": art_id,
        "kind": kind,
        "name": name or (f"artifact-{art_id}" if art_id else sha[:12]),
        "mime": mime,
        "sha256": sha,
        "bytes": byte_sz,
        "path": path,
        "uri": uri,
        "caption": caption,
    }


def _normalize_thread_state(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if s in ("done", "closed", "completed"):
        return "done"
    if s in ("skipped", "cancelled", "canceled"):
        return "cancelled"
    if s in ("blocked", "failed", "frozen", "error"):
        return "blocked"
    if s in ("waiting", "paused", "idle", "sleeping", "waiting_escalation"):
        return "waiting"
    if s in ("review", "verifying"):
        return "review"
    if s in ("active", "running", "in_progress"):
        return "active"
    return "queued"


def _scope_label(row: dict[str, Any], step_names_by_id: dict[int, str]) -> str:
    pstep = row.get("parent_step_id")
    if pstep and int(pstep) in step_names_by_id:
        return step_names_by_id[int(pstep)]
    scope_id = str(row.get("scope_id") or "").strip()
    path = str(row.get("scope_path") or "").strip("/")
    if path:
        last_seg = path.split("/")[-1]
        if (
            last_seg
            and last_seg != scope_id
            and not _RAW_ID_RE.match(last_seg)
            and not re.match(r"^sw-[a-z0-9:_-]+$", last_seg, re.IGNORECASE)
        ):
            return last_seg
    if int(row.get("depth") or 0) == 0:
        return "Primary"
    va = row.get("vision_anchor") if isinstance(row.get("vision_anchor"), dict) else _json_load(row.get("vision_anchor_json"), {})
    pl = row.get("plan") if isinstance(row.get("plan"), dict) else _json_load(row.get("plan_json"), {})
    va = va if isinstance(va, dict) else {}
    pl = pl if isinstance(pl, dict) else {}
    goal_raw = str(va.get("goal") or va.get("objective") or pl.get("goal") or pl.get("objective") or row.get("summary") or "").strip()
    if goal_raw:
        head, _ = _split_goal_headline(goal_raw)
        if head:
            return _clean_preview(head, 48)
    return "Sub-swarm"


def _build_identity_resolver(
    raw_scopes: list[dict[str, Any]],
    all_roster_rows: list[dict[str, Any]],
    all_steps_rows: list[dict[str, Any]],
    root_owner: str,
    root_owner_aliases: set[str],
) -> dict[str, Any]:
    """Build universal human name resolution across scopes, roster, and steps (zero extra SQL)."""
    # Build universal human name resolution across scopes, roster, and steps (zero extra SQL!)
    has_distinct_coord = any(int(sc.get("depth") or 0) > 0 for sc in raw_scopes) or any(
        str(rr["role_profile"] or "").strip().lower() in ("coordinator",)
        for rr in all_roster_rows
    )
    root_label = "primary"

    role_label_by_session: dict[str, str] = {}
    role_profile_by_session: dict[str, str] = {}
    tip_to_canonical: dict[str, str] = {}

    for st_row in all_steps_rows:
        cs = str(st_row["child_session"] or "").strip()
        nm = str(st_row["name"] or "").strip()
        prof = str(st_row["role_profile"] or "").strip()
        if cs and nm:
            role_label_by_session[cs] = nm
        if cs and prof:
            role_profile_by_session[cs] = prof

    for rr in all_roster_rows:
        cs = str(rr["child_session"] or "").strip()
        tip = str(rr["tip_session_id"] or "").strip()
        rn = str(rr["role_name"] or "").strip()
        prof = str(rr["role_profile"] or "").strip()
        if cs and rn:
            role_label_by_session[cs] = rn
        elif cs and cs not in role_label_by_session:
            role_label_by_session[cs] = _short(cs)
        if cs and prof:
            role_profile_by_session[cs] = prof
        if tip and cs and tip != cs:
            tip_to_canonical[tip] = cs
            if cs in role_label_by_session:
                role_label_by_session[tip] = role_label_by_session[cs]
            if cs in role_profile_by_session:
                role_profile_by_session[tip] = role_profile_by_session[cs]

    coord_child_session = ""
    for rr in all_roster_rows:
        if str(rr["role_profile"] or "").strip().lower() == "coordinator":
            coord_child_session = str(rr["child_session"] or "").strip()
            break

    for sc in raw_scopes:
        ow = str(sc.get("owner_session") or "").strip()
        if int(sc.get("depth") or 0) == 0:
            for alias in root_owner_aliases:
                role_label_by_session[alias] = root_label
                role_profile_by_session.setdefault(alias, "primary")
            continue
        if not ow:
            continue
        if ow not in role_label_by_session or _RAW_ID_RE.match(role_label_by_session[ow]):
            role_label_by_session[ow] = sc["label"] if sc["label"] and not _RAW_ID_RE.match(sc["label"]) else "coordinator"
        role_profile_by_session.setdefault(ow, "coordinator")

    suffix_to_session: dict[str, str] = {}
    for sid in role_label_by_session:
        if len(sid) >= 6:
            suffix_to_session[sid[-8:]] = sid
            suffix_to_session[sid[-6:]] = sid
            if "_" in sid:
                tail = sid.split("_")[-1]
                if len(tail) >= 6:
                    suffix_to_session[tail] = sid

    def _resolve_identity(session_id: str, fallback_name: str = "") -> tuple[str, str]:
        sid = str(session_id or "").strip()
        if sid in tip_to_canonical:
            sid = tip_to_canonical[sid]
        fb = str(fallback_name or "").strip()
        # Normalize 'lead' / 'coordinator' / root owner alias posted by root owner
        if sid in root_owner_aliases and root_owner:
            return root_owner, root_label
        if sid == "coordinator" and fb.lower() == "lead" and has_distinct_coord and root_owner:
            return root_owner, root_label
        if sid in role_label_by_session:
            return sid, role_label_by_session[sid]
        if sid and len(sid) >= 6:
            for key in (sid[-8:], sid[-6:], sid.split("_")[-1]):
                if key in suffix_to_session:
                    msid = suffix_to_session[key]
                    return msid, role_label_by_session[msid]
        if fb:
            if fb in role_label_by_session:
                return fb, role_label_by_session[fb]
            for key in (fb[-8:], fb[-6:], fb.split("_")[-1]):
                if len(key) >= 6 and key in suffix_to_session:
                    msid = suffix_to_session[key]
                    return msid, role_label_by_session[msid]
            if fb.lower() == "lead" and has_distinct_coord:
                return root_owner or sid or "primary", root_label
            if fb.lower() in ("primary", "owner"):
                return root_owner or sid or "primary", root_label
            if fb.lower() == "coordinator" and coord_child_session:
                return coord_child_session, role_label_by_session.get(coord_child_session, "coordinator")
            if not _RAW_ID_RE.match(fb):
                return sid or fb, fb
        if sid:
            return sid, _short(sid)
        return "", fb

    def _resolve_label(session_id: str, fallback_name: str = "") -> str:
        _, lbl = _resolve_identity(session_id, fallback_name)
        return lbl
    return {
        "has_distinct_coord": has_distinct_coord,
        "root_label": root_label,
        "role_label_by_session": role_label_by_session,
        "role_profile_by_session": role_profile_by_session,
        "tip_to_canonical": tip_to_canonical,
        "coord_child_session": coord_child_session,
        "resolve_identity": _resolve_identity,
        "resolve_label": _resolve_label,
    }

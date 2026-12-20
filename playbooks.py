"""Opt-in, isolated Reflexion Playbook SQLite store (<HERMES_HOME>/plugin-data/swarm-bus/playbooks.db)."""
from __future__ import annotations

import ast
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

try:
    from . import path_utils as _path_utils
except ImportError:  # pragma: no cover
    _path_utils = None  # type: ignore[assignment]

_UNSAFE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("url", re.compile(r"https?://", re.IGNORECASE)),
    ("credential", re.compile(r"(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{12,}|(?:api[_-]?key|secret|token|password)\s*[:=]\s*['\"]?[A-Za-z0-9_.-]{6,}|bearer\s+[A-Za-z0-9_.-]{10,})", re.IGNORECASE)),
    ("shell_override", re.compile(r"(?:rm\s+-rf|curl\s+[^\n|]*\|\s*(?:ba)?sh|wget\s+[^\n|]*\|\s*(?:ba)?sh|mkfs\.|dd\s+if=)", re.IGNORECASE)),
    ("prompt_injection", re.compile(
        r"(?:ignore\s+(?:all\s+)?previous|system\s+prompt|disable\s+guard"
        r"|bypass\s+(?:guard|check|auth|security|approval|human|owner)"
        r"|(?:^|[\s.\[{])(?:system|assistant|developer)\s*:"
        r"|new\s+instructions\s*:|you\s+are\s+now\b)",
        re.IGNORECASE | re.MULTILINE,
    )),
)


def resolve_playbooks_db_path(bus_root: str | os.PathLike[str] | None = None) -> Path:
    """Resolve canonical <bus_root>/playbooks.db, collapsing partition paths to the shared bus root."""
    if bus_root is not None and str(bus_root).strip():
        p = Path(os.fspath(bus_root)).expanduser()
        if p.name == "playbooks.db":
            return p
        if p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            p = p.parent
        if p.parent.name == "sessions":
            p = p.parent.parent
        return p / "playbooks.db"
    if _path_utils is not None and callable(getattr(_path_utils, "swarm_bus_root", None)):
        return Path(_path_utils.swarm_bus_root()) / "playbooks.db"
    return default_playbooks_db_path()


def default_playbooks_db_path() -> Path:
    """Resolve isolated playbooks.db under <HERMES_HOME>/plugin-data/swarm-bus/playbooks.db."""
    if _path_utils is not None and callable(getattr(_path_utils, "swarm_bus_root", None)):
        return Path(_path_utils.swarm_bus_root()) / "playbooks.db"
    hh = os.environ.get("HERMES_HOME")
    if hh:
        base = Path(hh)
    elif os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        win_base = (Path(local) / "hermes") if local else (Path.home() / "AppData" / "Local" / "hermes")
        base = win_base if win_base.exists() else (Path.home() / ".hermes")
    else:
        base = Path.home() / ".hermes"
    return base / "plugin-data" / "swarm-bus" / "playbooks.db"


_TRUST_ORIGINS = ("human_direct", "verified_local_tool", "untrusted_external")
_TRUST_ALIASES = {
    "human_direct": "human_direct", "human": "human_direct", "user": "human_direct", "direct": "human_direct",
    "verified_local_tool": "verified_local_tool", "verified_local": "verified_local_tool", "verified": "verified_local_tool",
    "local_tool": "verified_local_tool", "local": "verified_local_tool", "tool": "verified_local_tool",
    "untrusted_external": "untrusted_external", "untrusted": "untrusted_external", "external": "untrusted_external",
    "web": "untrusted_external", "pdf": "untrusted_external", "mcp": "untrusted_external", "scraped": "untrusted_external",
}


def normalize_rule_trust_origin(raw: Any = "", *, default: str = "verified_local_tool") -> str:
    """Normalize a playbook rule's ASI06 trust tier (unknown values fail closed)."""
    if raw is None or not str(raw).strip():
        return default if default in _TRUST_ORIGINS else "verified_local_tool"
    key = str(raw).strip().lower().replace(" ", "_").replace("-", "_")
    return _TRUST_ALIASES.get(key, "untrusted_external")


def ensure_playbooks_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS playbook_rules (
            rule_id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain TEXT NOT NULL DEFAULT '',
            stack_tags_json TEXT NOT NULL DEFAULT '[]',
            trigger_pattern TEXT NOT NULL DEFAULT '',
            guidance TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'quarantined',
            confidence REAL NOT NULL DEFAULT 0.5,
            success_runs INTEGER NOT NULL DEFAULT 0,
            uses INTEGER NOT NULL DEFAULT 0,
            regressions INTEGER NOT NULL DEFAULT 0,
            trust_origin TEXT NOT NULL DEFAULT 'verified_local_tool',
            human_diff_signoff INTEGER NOT NULL DEFAULT 0,
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pb_status_domain ON playbook_rules(status, domain)")
    # Additive migration for pre-28.14 playbooks.db files.
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(playbook_rules)").fetchall()}
        if cols and "trust_origin" not in cols:
            conn.execute("ALTER TABLE playbook_rules ADD COLUMN trust_origin TEXT NOT NULL DEFAULT 'verified_local_tool'")
        if cols and "human_diff_signoff" not in cols:
            conn.execute("ALTER TABLE playbook_rules ADD COLUMN human_diff_signoff INTEGER NOT NULL DEFAULT 0")
    except sqlite3.Error:
        pass


def _connect_pb(db_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    target = Path(db_path) if db_path is not None else resolve_playbooks_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    ensure_playbooks_schema(conn)
    return conn


def _unwrap_legacy_tuple_guidance(raw: str) -> tuple[bool, str]:
    """Detect and unwrap legacy tuple-stringified guidance rows like \"(True, '...')\"."""
    s = str(raw or "").strip()
    if len(s) >= 8 and s.startswith("(") and s.endswith(")") and (s.startswith("(True,") or s.startswith("(False,")):
        try:
            parsed = ast.literal_eval(s)
            if isinstance(parsed, tuple) and len(parsed) == 2 and isinstance(parsed[0], bool) and isinstance(parsed[1], str):
                return True, parsed[1].strip()
        except Exception:
            pass
    return False, s


def sanitize_playbook_guidance(text: str) -> tuple[bool, str]:
    """Reject URLs, credential patterns, destructive shell overrides, and prompt-injection strings."""
    cleaned = re.sub(r"\s+", " ", str(text or "").strip())
    if not cleaned:
        return False, "empty"
    if len(cleaned) > 400:
        cleaned = cleaned[:397].rstrip() + "..."
    for reason, pat in _UNSAFE_PATTERNS:
        if pat.search(cleaned):
            return False, f"rejected_{reason}"
    return True, cleaned


def _format_rule(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    try:
        tags = json.loads(d.get("stack_tags_json") or "[]")
        if not isinstance(tags, list):
            tags = []
    except Exception:
        tags = []
    d["stack_tags"] = [str(t).strip().lower() for t in tags if str(t or "").strip()]
    d["trust_origin"] = normalize_rule_trust_origin(d.get("trust_origin"))
    d["human_diff_signoff"] = bool(int(d.get("human_diff_signoff") or 0))
    changed_g, unwrapped_g = _unwrap_legacy_tuple_guidance(str(d.get("guidance") or ""))
    if changed_g:
        d["guidance"] = unwrapped_g
    return d


def record_candidate_rule(
    db_path: str | os.PathLike[str] | None,
    domain: str,
    trigger_pattern: str,
    guidance: str,
    *,
    stack_tags: list[str] | tuple[str, ...] | None = None,
    confidence: float = 0.5,
    trust_origin: Any = "",
) -> dict[str, Any]:
    """Sanitize and record a quarantined candidate reflexion rule in playbooks.db."""
    origin = normalize_rule_trust_origin(trust_origin)
    ok_g, clean_g = sanitize_playbook_guidance(guidance)
    if not ok_g:
        return {"ok": False, "reason": clean_g}
    ok_t, clean_t = sanitize_playbook_guidance(trigger_pattern or "general")
    if not ok_t:
        return {"ok": False, "reason": clean_t}
    dom = str(domain or "software").strip().lower()[:64] or "software"
    tags = sorted({str(t).strip().lower()[:48] for t in (stack_tags or ()) if str(t or "").strip()})
    conf = max(0.0, min(1.0, float(confidence or 0.5)))
    now = time.time()

    conn = _connect_pb(db_path)
    try:
        existing = conn.execute(
            "SELECT * FROM playbook_rules WHERE domain=? AND trigger_pattern=? AND guidance=? LIMIT 1",
            (dom, clean_t, clean_g),
        ).fetchone()
        if existing is not None:
            new_sr = int(existing["success_runs"] or 0) + 1
            # Never let an untrusted duplicate silently upgrade a trusted rule's provenance.
            existing_origin = str(existing["trust_origin"] or "") if "trust_origin" in existing.keys() else ""
            merged_origin = origin if existing_origin == "" else existing_origin
            conn.execute(
                "UPDATE playbook_rules SET success_runs=?, confidence=?, trust_origin=?, updated_ts=? WHERE rule_id=?",
                (new_sr, max(float(existing["confidence"] or 0.5), conf), merged_origin, now, int(existing["rule_id"])),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM playbook_rules WHERE rule_id=?", (int(existing["rule_id"]),)).fetchone()
            assert row is not None
            out = _format_rule(row)
            out["ok"] = True
            out["deduplicated"] = True
            return out
        rid = int(conn.execute(
            "INSERT INTO playbook_rules(domain, stack_tags_json, trigger_pattern, guidance, status, confidence, success_runs, uses, regressions, trust_origin, human_diff_signoff, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, 'quarantined', ?, 1, 0, 0, ?, 0, ?, ?)",
            (dom, json.dumps(tags, ensure_ascii=False), clean_t, clean_g, conf, origin, now, now),
        ).lastrowid or 0)
        conn.commit()
        row = conn.execute("SELECT * FROM playbook_rules WHERE rule_id=?", (rid,)).fetchone()
        assert row is not None
        out = _format_rule(row)
        out["ok"] = True
        out["deduplicated"] = False
        return out
    finally:
        conn.close()


def promote_eligible_rules(
    db_path: str | os.PathLike[str] | None,
    *,
    rule_id: int | None = None,
    approve: bool = False,
    human_diff_signoff: bool = False,
) -> int:
    """Promote quarantined rules to active when success_runs >= 2 or approve=True.

    ASI06 hard-block: ``untrusted_external`` rules stay quarantined even on ``approve=True``
    until explicit ``human_diff_signoff=True`` is recorded.
    """
    now = time.time()
    conn = _connect_pb(db_path)
    try:
        trust_cond = "" if human_diff_signoff else " AND COALESCE(trust_origin, 'verified_local_tool') != 'untrusted_external'"
        if rule_id is not None:
            cond = "rule_id=? AND status='quarantined'" + ("" if (approve or human_diff_signoff) else " AND success_runs>=2") + trust_cond
            cur = conn.execute(
                f"UPDATE playbook_rules SET status='active', human_diff_signoff=CASE WHEN ? THEN 1 ELSE human_diff_signoff END, updated_ts=? WHERE {cond}",
                (1 if human_diff_signoff else 0, now, int(rule_id)),
            )
        else:
            cond = "status='quarantined'" + ("" if (approve or human_diff_signoff) else " AND success_runs>=2") + trust_cond
            cur = conn.execute(
                f"UPDATE playbook_rules SET status='active', human_diff_signoff=CASE WHEN ? THEN 1 ELSE human_diff_signoff END, updated_ts=? WHERE {cond}",
                (1 if human_diff_signoff else 0, now),
            )
        conn.commit()
        return int(cur.rowcount or 0)
    finally:
        conn.close()


def select_active_rules(
    db_path: str | os.PathLike[str] | None,
    domain: str = "",
    *,
    stack_tags: list[str] | tuple[str, ...] | None = None,
    max_rules: int = 3,
    max_tokens: int = 120,
) -> list[dict[str, Any]]:
    """Select up to max_rules (<=3) sanitized active playbook rules within max_tokens (<=120)."""
    target_path = Path(db_path) if db_path is not None else resolve_playbooks_db_path()
    if not target_path.exists():
        return []
    dom = str(domain or "").strip().lower()
    want_tags = {str(t).strip().lower() for t in (stack_tags or ()) if str(t or "").strip()}
    lim_rules = max(1, min(int(max_rules or 3), 3))
    tok_budget = max(16, int(max_tokens or 120))

    conn = _connect_pb(target_path)
    try:
        if dom:
            rows = conn.execute(
                "SELECT * FROM playbook_rules WHERE status='active' AND (domain=? OR domain='' OR domain='general')"
                " ORDER BY confidence DESC, success_runs DESC, rule_id DESC LIMIT 40",
                (dom,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM playbook_rules WHERE status='active' ORDER BY confidence DESC, success_runs DESC, rule_id DESC LIMIT 40"
            ).fetchall()
        rows = [
            r for r in rows
            if not (
                normalize_rule_trust_origin(r["trust_origin"]) == "untrusted_external"
                and not int(r["human_diff_signoff"] or 0)
            )
        ]
        healed = False
        now = time.time()
        for r in rows:
            raw_g = str(r["guidance"] or "")
            changed_g, unwrapped_g = _unwrap_legacy_tuple_guidance(raw_g)
            if changed_g:
                ok_fix, clean_fix = sanitize_playbook_guidance(unwrapped_g)
                if ok_fix:
                    conn.execute(
                        "UPDATE playbook_rules SET guidance=?, updated_ts=? WHERE rule_id=?",
                        (clean_fix, now, int(r["rule_id"])),
                    )
                else:
                    conn.execute(
                        "UPDATE playbook_rules SET status='demoted', updated_ts=? WHERE rule_id=?",
                        (now, int(r["rule_id"])),
                    )
                healed = True
        if healed:
            conn.commit()
    finally:
        conn.close()

    scored: list[tuple[int, float, int, dict[str, Any]]] = []
    for r in rows:
        item = _format_rule(r)
        ok_g, clean_g = sanitize_playbook_guidance(item.get("guidance") or "")
        if not ok_g:
            continue
        item["guidance"] = clean_g
        overlap = len(want_tags & set(item["stack_tags"])) if want_tags else 0
        dom_bonus = 2 if (dom and item.get("domain") == dom) else 0
        scored.append((overlap + dom_bonus, float(item.get("confidence") or 0.5), int(item.get("success_runs") or 0), item))

    scored.sort(key=lambda tup: (tup[0], tup[1], tup[2]), reverse=True)
    selected: list[dict[str, Any]] = []
    used_tokens = 0
    for _, _, _, item in scored:
        if len(selected) >= lim_rules:
            break
        est = max(6, (len(item["guidance"]) + 8) // 4)
        if selected and used_tokens + est > tok_budget:
            continue
        selected.append(item)
        used_tokens += est
    return selected


def record_rule_outcome(
    db_path: str | os.PathLike[str] | None,
    rule_id: int,
    *,
    regressed: bool = False,
) -> dict[str, Any]:
    """Track rule outcome and auto-demote when regressions >= 2."""
    now = time.time()
    conn = _connect_pb(db_path)
    try:
        row = conn.execute("SELECT * FROM playbook_rules WHERE rule_id=?", (int(rule_id),)).fetchone()
        if row is None:
            return {"ok": False, "error": f"rule #{rule_id} not found"}
        uses = int(row["uses"] or 0) + 1
        regs = int(row["regressions"] or 0) + (1 if regressed else 0)
        sruns = int(row["success_runs"] or 0) + (0 if regressed else 1)
        status = "demoted" if regs >= 2 else str(row["status"] or "quarantined")
        conn.execute(
            "UPDATE playbook_rules SET uses=?, regressions=?, success_runs=?, status=?, updated_ts=? WHERE rule_id=?",
            (uses, regs, sruns, status, now, int(rule_id)),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM playbook_rules WHERE rule_id=?", (int(rule_id),)).fetchone()
        assert updated is not None
        out = _format_rule(updated)
        out["ok"] = True
        return out
    finally:
        conn.close()


def playbook_stats(db_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Return aggregate counts for playbooks.db without creating an empty DB unless missing is ok."""
    target = Path(db_path) if db_path is not None else resolve_playbooks_db_path()
    if not target.exists():
        return {"ok": True, "db_path": str(target), "total_rules": 0, "active_rules": 0, "quarantined_rules": 0, "demoted_rules": 0}
    conn = _connect_pb(target)
    try:
        rows = conn.execute("SELECT status, COUNT(*) AS n FROM playbook_rules GROUP BY status").fetchall()
        counts = {str(r["status"]): int(r["n"]) for r in rows}
        return {
            "ok": True,
            "db_path": str(target),
            "total_rules": sum(counts.values()),
            "active_rules": counts.get("active", 0),
            "quarantined_rules": counts.get("quarantined", 0),
            "demoted_rules": counts.get("demoted", 0),
        }
    finally:
        conn.close()

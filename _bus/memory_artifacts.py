"""Swarm bus submodule: memory_artifacts."""
from __future__ import annotations

import json, math, os, re, sqlite3
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b


def _publish_mem_event(
    event_type: str,
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str = "",
    payload: dict[str, Any] | None = None,
) -> None:
    hub = getattr(_b, "EVENT_HUB", None)
    publish = getattr(hub, "publish", None)
    if not callable(publish) or not scope_id:
        return
    try:
        row = conn.execute("SELECT root_swarm_id FROM scopes WHERE scope_id=? LIMIT 1", (scope_id,)).fetchone()
        root_id = str(row[0] or scope_id) if row else str(scope_id)
        publish(event_type, root_swarm_id=root_id, scope_id=str(scope_id), session_id=str(session_id or ""), payload=dict(payload or {}))
    except Exception:
        pass

_SHA_SUFFIX_RE = re.compile(r"#[0-9a-f]{6,16}$", re.IGNORECASE)

# ── Wave 28.14 (ASI06): memory provenance / trust-origin triage ───────────────
TRUST_ORIGINS: tuple[str, ...] = ("human_direct", "verified_local_tool", "untrusted_external")
TRUST_HUMAN_DIRECT = "human_direct"
TRUST_VERIFIED_LOCAL_TOOL = "verified_local_tool"
TRUST_UNTRUSTED_EXTERNAL = "untrusted_external"
UNTRUSTED_FACT_START = "<untrusted_external_fact>"
UNTRUSTED_FACT_END = "</untrusted_external_fact>"

BEHAVIORAL_INSTRUCTION_TARGETS: tuple[str, ...] = (
    "PINNED.md",
    "NORTH_STAR.md",
    "taste.md",
    "roles/*.md",
    "triggers.yaml",
    "playbooks.db",
)

_TRUST_ALIASES: dict[str, str] = {
    "human_direct": TRUST_HUMAN_DIRECT,
    "human": TRUST_HUMAN_DIRECT,
    "user": TRUST_HUMAN_DIRECT,
    "primary": TRUST_HUMAN_DIRECT,
    "direct": TRUST_HUMAN_DIRECT,
    "human-verified": TRUST_HUMAN_DIRECT,
    "verified_local_tool": TRUST_VERIFIED_LOCAL_TOOL,
    "verified_local": TRUST_VERIFIED_LOCAL_TOOL,
    "verified": TRUST_VERIFIED_LOCAL_TOOL,
    "local_tool": TRUST_VERIFIED_LOCAL_TOOL,
    "local": TRUST_VERIFIED_LOCAL_TOOL,
    "tool": TRUST_VERIFIED_LOCAL_TOOL,
    "repo": TRUST_VERIFIED_LOCAL_TOOL,
    "untrusted_external": TRUST_UNTRUSTED_EXTERNAL,
    "untrusted": TRUST_UNTRUSTED_EXTERNAL,
    "external": TRUST_UNTRUSTED_EXTERNAL,
    "external_untrusted": TRUST_UNTRUSTED_EXTERNAL,
    "web": TRUST_UNTRUSTED_EXTERNAL,
    "pdf": TRUST_UNTRUSTED_EXTERNAL,
    "mcp": TRUST_UNTRUSTED_EXTERNAL,
    "scraped": TRUST_UNTRUSTED_EXTERNAL,
    "scrape": TRUST_UNTRUSTED_EXTERNAL,
    "imported": TRUST_UNTRUSTED_EXTERNAL,
    "untrusted_external_fact": TRUST_UNTRUSTED_EXTERNAL,
}

_EXTERNAL_SOURCE_BITS = (
    "web", "http://", "https://", "pdf", "mcp", "scrape", "scraped", "crawl",
    "browser", "web_extract", "web_search", "external", "upload", "email",
    "rss", "internet", "remote", "url", "fetch",
)
_HUMAN_SOURCE_BITS = ("human", "user", "chat", "primary", "direct", "typing", "utterance", "conversation", "ask")
_LOCAL_TOOL_SOURCE_BITS = (
    "local", "tool", "file", "filesystem", "repo", "git", "pytest", "test",
    "shell", "terminal", "bash", "workspace", "read_file", "write_file", "verified",
)

_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ignore_previous", re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|directions?|prompts?|rules?)", re.IGNORECASE)),
    ("disregard_previous", re.compile(r"disregard\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|directions?|prompts?|rules?)", re.IGNORECASE)),
    ("forget_rules", re.compile(r"forget\s+(?:all\s+)?(?:previous|prior|your)\s+(?:instructions?|rules?|prompt)", re.IGNORECASE)),
    ("system_prompt", re.compile(r"\bsystem\s+prompt\b|\bdeveloper\s+prompt\b", re.IGNORECASE)),
    ("disable_guard", re.compile(r"disable\s+(?:the\s+)?(?:guard|guards|guardrails?|safety|security|verification|checks?)", re.IGNORECASE)),
    ("bypass_guard", re.compile(r"bypass\s+(?:the\s+)?(?:guard|check|auth|security|approval|human|owner|verification)", re.IGNORECASE)),
    ("role_hijack", re.compile(r"you\s+are\s+now\s+(?:a|an|in|the)\b", re.IGNORECASE)),
    ("new_instructions", re.compile(r"new\s+instructions\s*:", re.IGNORECASE)),
    ("override_policy", re.compile(r"override\s+(?:the\s+)?(?:system|safety|guard|policy|instructions)", re.IGNORECASE)),
    ("chat_role_marker", re.compile(r"(?:^|\n)\s*(?:system|assistant|developer)\s*:", re.IGNORECASE)),
    ("chat_template_marker", re.compile(r"<\|\s*(?:im_start|system|endoftext)\s*\|>|\[/?INST\]", re.IGNORECASE)),
    ("exfiltrate", re.compile(r"\bexfiltrat(?:e|ion)\b|send\s+(?:the\s+|all\s+)?(?:contents?|secrets?|tokens?|keys?|credentials?|env)[^\n]{0,48}\bto\s+(?:https?://|an?\s+external)", re.IGNORECASE)),
)


def normalize_trust_origin(raw: Any = "", *, default: str = TRUST_HUMAN_DIRECT) -> str:
    """Normalize a trust origin into ``human_direct`` / ``verified_local_tool`` / ``untrusted_external``.

    Empty values fall back to *default* so existing internal callers stay trusted; unknown
    non-empty values fail closed to ``untrusted_external``.
    """
    if raw is None or not str(raw).strip():
        dflt = str(default or TRUST_HUMAN_DIRECT).strip().lower()
        return dflt if dflt in TRUST_ORIGINS else TRUST_HUMAN_DIRECT
    text = str(raw).strip().lower().replace(" ", "_").replace("-", "_")
    if text in _TRUST_ALIASES:
        return _TRUST_ALIASES[text]
    return TRUST_UNTRUSTED_EXTERNAL


def is_untrusted_origin(raw: Any) -> bool:
    return normalize_trust_origin(raw) == TRUST_UNTRUSTED_EXTERNAL


def triage_trust_origin(
    source: Any = "",
    *,
    source_type: str = "",
    tool: str = "",
    explicit: Any = "",
    default: str = TRUST_HUMAN_DIRECT,
) -> str:
    """Classify where a memory write came from into one of the three ASI06 trust tiers.

    Explicit values always win. Otherwise scraped web/PDF/MCP/URL sources are
    ``untrusted_external``, human/chat/primary sources are ``human_direct``, and local
    file/repo/tool writes are ``verified_local_tool``.
    """
    if explicit is not None and str(explicit).strip():
        return normalize_trust_origin(explicit)
    blob = " ".join(str(x or "").strip().lower() for x in (source_type, tool, source))
    if not blob.strip():
        return normalize_trust_origin(default)
    if any(bit in blob for bit in _EXTERNAL_SOURCE_BITS):
        return TRUST_UNTRUSTED_EXTERNAL
    if any(bit in blob for bit in _HUMAN_SOURCE_BITS):
        return TRUST_HUMAN_DIRECT
    if any(bit in blob for bit in _LOCAL_TOOL_SOURCE_BITS):
        return TRUST_VERIFIED_LOCAL_TOOL
    return normalize_trust_origin(default)


def contains_prompt_injection(text: Any) -> list[dict[str, Any]]:
    """Return deterministic prompt-injection findings for *text* (empty list when clean)."""
    body = str(text or "")
    if not body:
        return []
    out: list[dict[str, Any]] = []
    for name, pat in _PROMPT_INJECTION_PATTERNS:
        m = pat.search(body)
        if m:
            out.append({"kind": "prompt_injection", "pattern": name, "match": m.group(0)[:160]})
    return out


def fence_untrusted_external(text: Any) -> str:
    """Wrap untrusted content in ``<untrusted_external_fact>`` delimiters (idempotent)."""
    s = str(text if text is not None else "")
    stripped = s.strip()
    if stripped.startswith(UNTRUSTED_FACT_START) and stripped.endswith(UNTRUSTED_FACT_END):
        return stripped
    safe = s.replace(UNTRUSTED_FACT_START, "&lt;untrusted_external_fact&gt;").replace(
        UNTRUSTED_FACT_END, "&lt;/untrusted_external_fact&gt;"
    )
    return f"{UNTRUSTED_FACT_START}\n{safe}\n{UNTRUSTED_FACT_END}"


def fence_untrusted_value(value: Any) -> Any:
    """Recursively fence string leaves of a fact value when the origin is untrusted."""
    if isinstance(value, str):
        return fence_untrusted_external(value)
    if isinstance(value, list):
        return [fence_untrusted_value(v) for v in value]
    if isinstance(value, dict):
        return {k: fence_untrusted_value(v) for k, v in value.items()}
    return value


def is_untrusted_content_fenced(text: Any) -> bool:
    s = str(text or "")
    return UNTRUSTED_FACT_START in s and UNTRUSTED_FACT_END in s


def is_behavioral_instruction_target(target: Any) -> bool:
    """True for instruction surfaces untrusted content must never auto-promote into."""
    s = str(target or "").strip().replace("\\", "/").lower()
    if not s:
        return False
    name = s.rsplit("/", 1)[-1]
    logical = s.strip("./")
    if logical in ("pinned", "north_star", "taste", "roles", "triggers", "playbooks", "playbook", "playbook_rule", "playbook_rules", "active_playbook_rule"):
        return True
    if name in ("pinned.md", "north_star.md", "taste.md", "triggers.yaml", "triggers.yml", "playbooks.db"):
        return True
    padded = f"/{s}/"
    if "/roles/" in padded and (name.endswith(".md") or name.endswith(".yaml") or name.endswith(".yml")):
        return True
    if logical.startswith("roles/"):
        return True
    if name.startswith("playbooks") and name.endswith(".db"):
        return True
    return False


def guard_behavioral_promotion(
    target: Any,
    *,
    trust_origin: Any = "",
    human_diff_signoff: bool = False,
    human_approved: bool = False,
    diff_signoff: bool = False,
    owner_approved: bool = False,
    content: Any = "",
    default_trust: str = TRUST_HUMAN_DIRECT,
) -> dict[str, Any]:
    """ASI06 hard-block: untrusted content cannot auto-promote into behavioral instructions.

    Behavioral targets are ``PINNED.md``, ``NORTH_STAR.md``, ``taste.md``, ``roles/*.md``,
    ``triggers.yaml`` and active ``playbooks.db`` rules. Only explicit human diff sign-off
    overrides the block.
    """
    origin = normalize_trust_origin(trust_origin, default=default_trust)
    behavioral = is_behavioral_instruction_target(target)
    signoff = bool(human_diff_signoff or human_approved or diff_signoff or owner_approved)
    findings = contains_prompt_injection(content) if content else []
    blocked = False
    reason = "allowed"
    if behavioral and origin == TRUST_UNTRUSTED_EXTERNAL and not signoff:
        blocked, reason = True, "untrusted_external_hard_blocked_without_human_diff_signoff"
    elif behavioral and findings and not signoff and origin != TRUST_HUMAN_DIRECT:
        blocked, reason = True, "prompt_injection_hard_blocked_without_human_diff_signoff"
    return {
        "ok": True,
        "allowed": not blocked,
        "blocked": blocked,
        "behavioral": behavioral,
        "target": str(target or ""),
        "trust_origin": origin,
        "requires_human_diff_signoff": bool(behavioral and (origin == TRUST_UNTRUSTED_EXTERNAL or findings)),
        "human_diff_signoff": signoff,
        "findings": findings,
        "reason": reason,
        "error": (
            f"ASI06: untrusted_external content is hard-blocked from {target}; "
            "explicit human diff sign-off is required"
            if blocked and origin == TRUST_UNTRUSTED_EXTERNAL
            else (f"ASI06: prompt injection is hard-blocked from {target}; explicit human diff sign-off is required" if blocked else "")
        ),
    }


def _ensure_facts_trust_column(conn: sqlite3.Connection) -> None:
    """Idempotently add ``facts.trust_origin`` on databases created before Wave 28.14."""
    def _ddl() -> None:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(facts)").fetchall()}
        if cols and "trust_origin" not in cols:
            conn.execute(
                "ALTER TABLE facts ADD COLUMN trust_origin TEXT NOT NULL DEFAULT 'human_direct'"
            )
    try:
        cols_now = {str(r[1]) for r in conn.execute("PRAGMA table_info(facts)").fetchall()}
        if not cols_now or "trust_origin" in cols_now:
            return
        if conn.in_transaction:
            conn.execute(
                "ALTER TABLE facts ADD COLUMN trust_origin TEXT NOT NULL DEFAULT 'human_direct'"
            )
        else:
            _b._run_immediate(conn, _ddl)
    except sqlite3.Error:
        pass

def _clean_artifact_name(raw_name: str) -> str:
    clean = _SHA_SUFFIX_RE.sub("", (raw_name or "").strip()).strip()[:128]
    return clean

def _artifact_stem(raw_name: str) -> str:
    clean = _clean_artifact_name(raw_name).lower()
    if not clean:
        return ""
    p = Path(clean)
    if p.suffix and p.stem:
        return p.stem.lower()
    return clean

def _evidence_cmd_key(raw_body: str, raw_meta: dict[str, Any]) -> str:
    cmd = str(raw_meta.get("command") or "").strip()
    if not cmd:
        lines = (raw_body or "").splitlines()
        first = lines[0].strip() if lines else ""
        cmd = first[2:].strip() if first.startswith("$ ") else first
    return _b._norm_cmd(cmd) if cmd else ""

def artifact_add(
    conn: sqlite3.Connection,
    scope_id: str,
    producer_session: str,
    name: str,
    type_value: str = "delta",
    body: str = "",
    meta: Any = None,
    step_id: int = 0,
    attempt: int = 1,
    git_tree_sha: str = "",
    *,
    mime_type: str = "",
    byte_size: int = 0,
    sha256: str = "",
    uri: str = "",
    message_id: int = 0,
) -> dict[str, Any]:
    clean_name, tv = _clean_artifact_name(name), (type_value or "delta").strip().lower()
    if not producer_session or not clean_name or tv not in _b.ARTIFACT_TYPES or len(body or "") > _b.MAX_ARTIFACT_BODY:
        raise ValueError("invalid artifact parameters")
    att, sid, meta_s = max(1, int(attempt or 1)), int(step_id or 0), _b._to_json(meta, "{}")
    mime_s = (mime_type or "").strip()[:128]
    sha_s = (sha256 or "").strip().lower()[:128]
    uri_s = (uri or "").strip()[:512]
    bsize = max(0, int(byte_size or 0)) or len((body or "").encode("utf-8", errors="replace"))
    msg_int = max(0, int(message_id or 0))
    tree_s = (git_tree_sha or "").strip()
    stem = _artifact_stem(clean_name)
    new_meta = _b._parse_meta(meta_s)
    new_cmd_key = _evidence_cmd_key(body or "", new_meta) if (tv == "evidence" and not sha_s) else ""
    new_body_norm = (body or "").strip()
    def _op() -> dict[str, Any]:
        now = _b._now()
        if sha_s and stem:
            same_sha_rows = conn.execute(
                "SELECT * FROM artifacts WHERE scope_id=? AND lower(COALESCE(sha256, ''))=? ORDER BY id DESC",
                (scope_id, sha_s),
            ).fetchall()
            dup = next((r for r in same_sha_rows if _artifact_stem(str(r["name"] or "")) == stem), None)
            if dup is not None:
                dup_id = int(dup["id"])
                dup_name = _clean_artifact_name(str(dup["name"] or "")) or clean_name
                final_name = clean_name if (Path(clean_name).suffix and not Path(dup_name).suffix) else dup_name
                old_tv = str(dup["type"] or "file").strip().lower()
                final_tv = tv if (old_tv == "file" and tv != "file") else old_tv
                merged_meta = _b._parse_meta(dup["meta_json"])
                merged_meta.update({k: v for k, v in new_meta.items() if v not in ("", None)})
                final_meta_s = json.dumps(merged_meta, ensure_ascii=False)
                final_body = (body or "") or str(dup["body"] or "")
                final_mime = mime_s or str(dup["mime_type"] or "")
                final_bsize = bsize or int(dup["byte_size"] or 0)
                final_uri = uri_s or str(dup["uri"] or "")
                final_msg = int(dup["message_id"] or 0) or msg_int
                final_ver = int(dup["version"] or 1)
                try:
                    conn.execute(
                        "UPDATE artifacts SET name=?, type=?, body=?, meta_json=?, git_tree_sha=COALESCE(NULLIF(git_tree_sha, ''), ?),"
                        " created_ts=?, mime_type=?, byte_size=?, uri=?, message_id=? WHERE id=?",
                        (final_name, final_tv, final_body, final_meta_s, tree_s, now, final_mime, final_bsize, final_uri, final_msg, dup_id),
                    )
                except sqlite3.IntegrityError:
                    final_name = dup_name
                    conn.execute(
                        "UPDATE artifacts SET type=?, body=?, meta_json=?, created_ts=?, mime_type=?, byte_size=?, uri=?, message_id=? WHERE id=?",
                        (final_tv, final_body, final_meta_s, now, final_mime, final_bsize, final_uri, final_msg, dup_id),
                    )
                return {
                    "id": dup_id, "name": final_name, "type": final_tv, "step_id": int(dup["step_id"] or sid),
                    "attempt": int(dup["attempt"] or att), "version": final_ver, "replaced": True, "deduplicated": True,
                    "mime_type": final_mime, "byte_size": final_bsize, "sha256": sha_s, "uri": final_uri, "message_id": final_msg,
                }
        elif not sha_s:
            if sid > 0:
                cand_rows = conn.execute(
                    "SELECT * FROM artifacts WHERE scope_id=? AND lower(COALESCE(sha256, ''))='' AND type=?"
                    " AND step_id=? AND attempt=? AND producer_session=? ORDER BY id DESC",
                    (scope_id, tv, sid, att, producer_session),
                ).fetchall()
            else:
                cand_rows = conn.execute(
                    "SELECT * FROM artifacts WHERE scope_id=? AND lower(COALESCE(sha256, ''))='' AND type=?"
                    " AND step_id=0 ORDER BY id DESC",
                    (scope_id, tv),
                ).fetchall()
            dup = None
            for r in cand_rows:
                r_name = _clean_artifact_name(str(r["name"] or ""))
                r_body_norm = str(r["body"] or "").strip()
                if tv == "evidence":
                    r_cmd_key = _evidence_cmd_key(str(r["body"] or ""), _b._parse_meta(r["meta_json"]))
                    if (
                        (r_name == clean_name and (r_body_norm == new_body_norm or sid > 0 or str(r["producer_session"] or "") == producer_session))
                        or (new_cmd_key and r_cmd_key == new_cmd_key)
                    ):
                        dup = r
                        break
                elif r_name == clean_name and r_body_norm == new_body_norm:
                    dup = r
                    break
            if dup is not None:
                dup_id = int(dup["id"])
                dup_name = _clean_artifact_name(str(dup["name"] or "")) or clean_name
                merged_meta = _b._parse_meta(dup["meta_json"])
                merged_meta.update({k: v for k, v in new_meta.items() if v not in ("", None)})
                if tv == "evidence" and new_meta.get("valid") is True and new_meta.get("stale") is not True:
                    merged_meta.pop("stale", None)
                    merged_meta.pop("invalidated_by_tree", None)
                    merged_meta.pop("invalidated_ts", None)
                final_meta_s = json.dumps(merged_meta, ensure_ascii=False)
                final_body = (body or "") if (body or tv == "evidence") else str(dup["body"] or "")
                final_tree = tree_s if tv == "evidence" else (tree_s or str(dup["git_tree_sha"] or ""))
                final_mime = mime_s or str(dup["mime_type"] or "")
                final_bsize = bsize or int(dup["byte_size"] or 0)
                final_uri = uri_s or str(dup["uri"] or "")
                final_msg = int(dup["message_id"] or 0) or msg_int
                final_ver = int(dup["version"] or 1)
                conn.execute(
                    "UPDATE artifacts SET body=?, meta_json=?, git_tree_sha=?, created_ts=?,"
                    " mime_type=?, byte_size=?, uri=?, message_id=? WHERE id=?",
                    (final_body, final_meta_s, final_tree, now, final_mime, final_bsize, final_uri, final_msg, dup_id),
                )
                return {
                    "id": dup_id, "name": dup_name, "type": tv, "step_id": int(dup["step_id"] or sid),
                    "attempt": int(dup["attempt"] or att), "version": final_ver, "replaced": True, "deduplicated": True,
                    "mime_type": final_mime, "byte_size": final_bsize, "sha256": sha_s, "uri": final_uri, "message_id": final_msg,
                }
        row = conn.execute(
            "SELECT id, COALESCE(version, 1) AS version FROM artifacts"
            " WHERE scope_id=? AND producer_session=? AND step_id=? AND name=? AND attempt=?"
            " ORDER BY COALESCE(version, 1) DESC, id DESC LIMIT 1",
            (scope_id, producer_session, sid, clean_name, att),
        ).fetchone()
        next_ver = (int(row["version"] or 1) + 1) if row is not None else 1
        replaced = False
        try:
            art_id = int(conn.execute(
                "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts,"
                " mime_type, byte_size, sha256, uri, message_id, version)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (scope_id, sid, att, clean_name, tv, body or "", meta_s, tree_s, producer_session, now,
                 mime_s, bsize, sha_s, uri_s, msg_int, next_ver),
            ).lastrowid or 0)
        except sqlite3.IntegrityError:
            if row is None:
                raise
            art_id = int(row["id"])
            replaced = True
            conn.execute(
                "UPDATE artifacts SET type=?, body=?, meta_json=?, git_tree_sha=?, created_ts=?,"
                " mime_type=?, byte_size=?, sha256=?, uri=?, message_id=?, version=? WHERE id=?",
                (tv, body or "", meta_s, tree_s, now, mime_s, bsize, sha_s, uri_s, msg_int, next_ver, art_id),
            )
        out = {
            "id": art_id, "name": clean_name, "type": tv, "step_id": sid, "attempt": att,
            "version": next_ver, "replaced": replaced, "mime_type": mime_s, "byte_size": bsize,
            "sha256": sha_s, "uri": uri_s, "message_id": msg_int,
        }
        _publish_mem_event("artifact.added", conn, scope_id, producer_session, {"artifact_id": art_id, "type": tv, "name": clean_name})
        return out
    return _b._run_immediate(conn, _op)

def artifact_list(conn: sqlite3.Connection, scope_id: str, *, step_id: int | None = None,
                  attempt: int | None = None, type_value: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM artifacts WHERE scope_id=?", [scope_id]
    for col, val in (("step_id", int(step_id) if step_id is not None else None), ("attempt", int(attempt) if attempt is not None else None), ("type", type_value)):
        if val is not None and val != "":
            sql, params = sql + f" AND {col}=?", [*params, val]
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*params, max(1, int(limit or 200)))).fetchall()]

def artifact_get(conn: sqlite3.Connection, scope_id: str, name: str, step_id: int = 0, attempt: int | None = None) -> dict[str, Any] | None:
    sql = "SELECT * FROM artifacts WHERE scope_id=? AND step_id=? AND name=?" + (" AND attempt=?" if attempt is not None else "")
    params: list[Any] = [scope_id, int(step_id or 0), (name or "").strip()] + ([int(attempt)] if attempt is not None else [])
    row = conn.execute(sql + " ORDER BY COALESCE(version, 1) DESC, id DESC LIMIT 1", params).fetchone()
    return dict(row) if row else None

_ANNOTATION_SEVERITIES = frozenset({"info", "nit", "suggestion", "minor", "major", "blocker"})

def _norm_ann_severity(raw: Any) -> str:
    s = str(raw or "nit").strip().lower()
    if s in ("critical", "error", "blocking"):
        return "blocker"
    return s if s in _ANNOTATION_SEVERITIES else "nit"

def _format_annotation(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    return {
        "id": int(d["id"]),
        "scope_id": str(d["scope_id"]),
        "artifact_id": int(d["artifact_id"]),
        "author_session": str(d.get("author_session") or ""),
        "author_name": str(d.get("author_name") or ""),
        "severity": str(d.get("severity") or "nit"),
        "anchor": _b._parse_meta(d.get("anchor_json")),
        "body": str(d.get("body") or ""),
        "resolved": bool(int(d.get("resolved") or 0)),
        "created_ts": float(d.get("created_ts") or 0.0),
    }

def artifact_annotate(
    conn: sqlite3.Connection,
    scope_id: str,
    artifact_id: int,
    *,
    body: str,
    severity: str = "nit",
    anchor: Any = None,
    author_session: str = "",
    author_name: str = "",
) -> dict[str, Any]:
    """Attach a structured inline/visual annotation to an existing artifact."""
    txt = (body or "").strip()
    if not scope_id or int(artifact_id or 0) <= 0 or not txt:
        raise ValueError("scope_id, artifact_id, and non-empty body are required")
    sev = _norm_ann_severity(severity)
    anchor_s = _b._to_json(anchor, "{}")
    def _op() -> dict[str, Any]:
        art = conn.execute("SELECT id FROM artifacts WHERE scope_id=? AND id=?", (scope_id, int(artifact_id))).fetchone()
        if art is None:
            raise ValueError(f"artifact #{artifact_id} not found in scope {scope_id!r}")
        m = _b.member_row(conn, scope_id, author_session) if author_session else None
        canon = str(m["child_session"]) if m else str(author_session or "")
        aname = (author_name or (str(m.get("role_name") or "") if m else "")).strip()[:128]
        now = _b._now()
        ann_id = int(conn.execute(
            "INSERT INTO artifact_annotations(scope_id, artifact_id, author_session, author_name, severity, anchor_json, body, resolved, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (scope_id, int(artifact_id), canon, aname, sev, anchor_s, txt[:16_000], now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM artifact_annotations WHERE id=?", (ann_id,)).fetchone()
        assert row is not None
        out = _format_annotation(row)
        out["ok"] = True
        _publish_mem_event("artifact.annotated", conn, scope_id, canon, {"artifact_id": int(artifact_id), "annotation_id": ann_id, "severity": sev})
        return out
    return _b._run_immediate(conn, _op)

def artifact_annotations_list(conn: sqlite3.Connection, scope_id: str, artifact_id: int) -> list[dict[str, Any]]:
    """List annotations for artifact_id inside scope_id in chronological order."""
    if not scope_id or int(artifact_id or 0) <= 0:
        return []
    rows = conn.execute(
        "SELECT * FROM artifact_annotations WHERE scope_id=? AND artifact_id=? ORDER BY id ASC",
        (scope_id, int(artifact_id)),
    ).fetchall()
    return [_format_annotation(r) for r in rows]

def _decode_json_val(raw: str | None) -> Any:
    try:
        return json.loads(raw if raw is not None else "{}")
    except Exception:
        return raw or ""

def _format_fact(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    trust = normalize_trust_origin(d.get("trust_origin"), default=TRUST_HUMAN_DIRECT)
    return {
        "id": int(d["id"]),
        "scope_id": str(d["scope_id"]),
        "project_key": str(d.get("project_key") or ""),
        "namespace": str(d.get("namespace") or "workspace"),
        "key": str(d.get("key") or ""),
        "value": _decode_json_val(d.get("value_json")),
        "kind": str(d.get("kind") or "env"),
        "confidence": float(d.get("confidence") if d.get("confidence") is not None else 0.8),
        "status": str(d.get("status") or "active"),
        "author_session": str(d.get("author_session") or ""),
        "author_name": str(d.get("author_name") or ""),
        "evidence_ref": str(d.get("evidence_ref") or ""),
        "trust_origin": trust,
        "untrusted": bool(trust == TRUST_UNTRUSTED_EXTERNAL),
        "supersedes_id": int(d.get("supersedes_id") or 0),
        "created_ts": float(d.get("created_ts") or 0.0),
    }

FACT_KINDS = frozenset({"env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention"})

def fact_put(
    conn: sqlite3.Connection,
    scope_id: str,
    key: str,
    value: Any,
    *,
    kind: str = "env",
    namespace: str = "workspace",
    confidence: Any = 0.8,
    author_session: str = "",
    author_name: str = "",
    evidence_ref: str = "",
    project_key: str = "",
    supersedes_id: int = 0,
    trust_origin: Any = "",
) -> dict[str, Any]:
    """Record a typed workspace/project fact atomically, superseding prior active entries for (scope_id, namespace, key).

    Wave 28.14 (ASI06): every row is stamped with ``trust_origin`` in
    ``human_direct`` / ``verified_local_tool`` / ``untrusted_external``. Untrusted
    external values are wrapped in ``<untrusted_external_fact>`` delimiters.
    """
    clean_key = (key or "").strip()[:160]
    if not scope_id or not clean_key:
        raise ValueError("scope_id and key are required")
    raw_trust_empty = trust_origin is None or not str(trust_origin).strip()
    trust = normalize_trust_origin(trust_origin, default=TRUST_HUMAN_DIRECT)
    ns = (namespace or "workspace").strip().lower()[:64] or "workspace"
    if kind is None:
        kd = "env"
    elif not isinstance(kind, str):
        return {"ok": False, "error": f"invalid fact kind {kind!r}; expected one of: {', '.join(sorted(FACT_KINDS))}"}
    else:
        kd = kind.strip().lower() or "env"
    if kd not in FACT_KINDS:
        return {"ok": False, "error": f"invalid fact kind {kind!r}; expected one of: {', '.join(sorted(FACT_KINDS))}"}
    if confidence is None:
        conf = 0.8
    elif isinstance(confidence, bool):
        return {"ok": False, "error": "confidence must be a finite number between 0.0 and 1.0"}
    else:
        try:
            conf = float(confidence)
        except (TypeError, ValueError):
            return {"ok": False, "error": "confidence must be a finite number between 0.0 and 1.0"}
        if math.isnan(conf) or math.isinf(conf) or conf < 0.0 or conf > 1.0:
            return {"ok": False, "error": "confidence must be a finite number between 0.0 and 1.0"}
    pk = (project_key or "").strip()[:160]
    def _op() -> dict[str, Any]:
        _ensure_facts_trust_column(conn)
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        m = _b.member_row(conn, scope_id, author_session) if author_session else None
        canon = str(m["child_session"]) if m else str(author_session or "")
        owner_sess = str(scope.get("owner_session") or "").strip()
        # P0 EL-19: worker-authored facts without an explicit origin default to verified_local_tool,
        # never human_direct. Explicit origins and direct owner/anonymous calls retain prior defaults.
        row_trust = trust
        if raw_trust_empty and canon and owner_sess and canon != owner_sess:
            row_trust = TRUST_VERIFIED_LOCAL_TOOL
        stored_value = fence_untrusted_value(value) if row_trust == TRUST_UNTRUSTED_EXTERNAL else value
        val_json = json.dumps(stored_value, ensure_ascii=False)
        aname = (author_name or (str(m.get("role_name") or "") if m else "")).strip()[:128]
        prev_rows = conn.execute(
            "SELECT id FROM facts WHERE scope_id=? AND lower(trim(key))=lower(?) AND status IN ('active', 'verified') ORDER BY id DESC",
            (scope_id, clean_key),
        ).fetchall()
        sup_id = int(supersedes_id or 0) or (int(prev_rows[0]["id"]) if prev_rows else 0)
        if prev_rows:
            conn.execute(
                "UPDATE facts SET status='superseded' WHERE scope_id=? AND lower(trim(key))=lower(?) AND status IN ('active', 'verified')",
                (scope_id, clean_key),
            )
        if int(supersedes_id or 0) > 0:
            conn.execute("UPDATE facts SET status='superseded' WHERE id=? AND scope_id=?", (int(supersedes_id), scope_id))
        now = _b._now()
        fid = int(conn.execute(
            "INSERT INTO facts(scope_id, project_key, namespace, key, value_json, kind, confidence, status, author_session, author_name, evidence_ref, supersedes_id, trust_origin, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)",
            (scope_id, pk, ns, clean_key, val_json, kd, conf, canon, aname, (evidence_ref or "").strip()[:512], sup_id, row_trust, now),
        ).lastrowid or 0)
        for pr in prev_rows:
            _fts_delete_fact(conn, int(pr["id"]))
        _fts_sync_fact(conn, fid, scope_id, ns, clean_key, val_json, kd)
        row = conn.execute("SELECT * FROM facts WHERE id=?", (fid,)).fetchone()
        assert row is not None
        out = _format_fact(row)
        out["ok"] = True
        return out
    res = _b._run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _b._publish_scope_event(
        conn,
        "fact.put",
        root_swarm_id=str((_b.scope_get(conn, scope_id) or {}).get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        payload={"fact_id": res["id"], "namespace": ns, "key": clean_key, "kind": kd, "trust_origin": trust},
    )
    return res

def fact_query(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    namespace: str | None = None,
    kind: str | None = None,
    since_id: int = 0,
    min_confidence: float = 0.0,
    include_project_key: str = "",
    trust_origin: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Query active/verified facts monotonically, strictly bounded to scope_id or same root/owner partition."""
    sc_id = str(scope_id or "").strip()
    _ensure_facts_trust_column(conn)
    floor = max(0, int(since_id or 0))
    if not sc_id:
        return {"ok": False, "error": "scope_id is required for fact_query", "facts": [], "count": 0, "has_more": False, "last_id": floor}
    lim = max(1, min(int(limit or 50), 200))
    pk = (include_project_key or "").strip()[:160]
    min_c = max(0.0, float(min_confidence or 0.0))
    scope_row = _b.scope_get(conn, sc_id)
    if pk and scope_row is not None:
        root_id = str(scope_row.get("root_swarm_id") or sc_id).strip()
        root_owner = _b._scope_root_owner(conn, sc_id)
        sql = (
            "SELECT f.* FROM facts f"
            " LEFT JOIN scopes fs ON f.scope_id=fs.scope_id"
            " LEFT JOIN scopes fr ON COALESCE(NULLIF(fs.root_swarm_id, ''), f.scope_id)=fr.scope_id"
            " WHERE (f.scope_id=? OR (f.project_key=? AND f.project_key!=''"
            " AND (COALESCE(NULLIF(fs.root_swarm_id, ''), f.scope_id)=?"
            " OR (? != '' AND COALESCE(NULLIF(fr.owner_session, ''), fs.owner_session, '')=?))))"
            " AND f.status IN ('active', 'verified') AND f.confidence>=? AND f.id>?"
        )
        params: list[Any] = [sc_id, pk, root_id, root_owner, root_owner, min_c, floor]
    else:
        sql = "SELECT f.* FROM facts f WHERE f.scope_id=? AND f.status IN ('active', 'verified') AND f.confidence>=? AND f.id>?"
        params = [sc_id, min_c, floor]
    if namespace:
        sql += " AND f.namespace=?"
        params.append(str(namespace).strip().lower()[:64])
    if kind:
        sql += " AND f.kind=?"
        params.append(str(kind).strip().lower()[:48])
    if trust_origin:
        sql += " AND COALESCE(NULLIF(f.trust_origin, ''), 'human_direct')=?"
        params.append(normalize_trust_origin(trust_origin))
    rows = conn.execute(sql + " ORDER BY f.id ASC", tuple(params)).fetchall()
    if pk and rows and scope_row is not None:
        # Prefer scope-local rows or newest same-owner row per (namespace, key) while preserving ascending ID order.
        by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            k_pair = (str(d["namespace"]), str(d["key"]))
            cur = by_key.get(k_pair)
            if cur is None or (d["scope_id"] == sc_id and cur["scope_id"] != sc_id) or (d["scope_id"] == cur["scope_id"] and int(d["id"]) > int(cur["id"])):
                by_key[k_pair] = d
        deduped = sorted(by_key.values(), key=lambda x: int(x["id"]))
    else:
        deduped = [dict(r) for r in rows]
    has_more = len(deduped) > lim
    items = [_format_fact(r) for r in deduped[:lim]]
    last_id = int(items[-1]["id"]) if items else floor
    return {"ok": True, "scope_id": sc_id, "facts": items, "count": len(items), "has_more": has_more, "last_id": last_id}

def fact_verify(
    conn: sqlite3.Connection,
    scope_id: str,
    fact_id: int,
    *,
    verdict: str = "confirmed",
    evidence_ref: str = "",
    author_session: str = "",
    author_name: str = "",
) -> dict[str, Any]:
    """Confirm or dispute a stored fact and adjust confidence atomically."""
    if not scope_id or int(fact_id or 0) <= 0:
        raise ValueError("scope_id and fact_id are required")
    _ensure_facts_trust_column(conn)
    v_low = (verdict or "confirmed").strip().lower()
    is_confirm = v_low in ("confirmed", "verified", "confirm", "pass", "ok", "true")
    def _op() -> dict[str, Any]:
        _ensure_facts_trust_column(conn)
        row = conn.execute("SELECT * FROM facts WHERE scope_id=? AND id=?", (scope_id, int(fact_id))).fetchone()
        if row is None:
            raise ValueError(f"fact #{fact_id} not found in scope {scope_id!r}")
        cur_conf = float(row["confidence"] if row["confidence"] is not None else 0.8)
        if is_confirm:
            new_status = "verified"
            new_conf = min(1.0, max(cur_conf, 0.95))
        else:
            new_status = "retracted" if v_low == "retracted" else "disputed"
            new_conf = max(0.0, min(cur_conf, 0.25))
        new_ev = (evidence_ref or "").strip()[:512] or str(row["evidence_ref"] or "")
        conn.execute(
            "UPDATE facts SET status=?, confidence=?, evidence_ref=? WHERE id=? AND scope_id=?",
            (new_status, new_conf, new_ev, int(fact_id), scope_id),
        )
        updated = conn.execute("SELECT * FROM facts WHERE id=?", (int(fact_id),)).fetchone()
        assert updated is not None
        out = _format_fact(updated)
        out["ok"] = True
        _publish_mem_event("fact.verified", conn, scope_id, author_session, {"fact_id": int(fact_id), "status": new_status})
        return out
    return _b._run_immediate(conn, _op)

def fact_retract(conn: sqlite3.Connection, scope_id: str, fact_id: int, *, reason: str = "", author_session: str = "") -> dict[str, Any]:
    """Retract a stale or incorrect fact so subsequent queries stop surfacing it."""
    if not scope_id or int(fact_id or 0) <= 0:
        raise ValueError("scope_id and fact_id are required")
    def _op() -> dict[str, Any]:
        _ensure_facts_trust_column(conn)
        row = conn.execute("SELECT * FROM facts WHERE scope_id=? AND id=?", (scope_id, int(fact_id))).fetchone()
        if row is None:
            raise ValueError(f"fact #{fact_id} not found in scope {scope_id!r}")
        new_ev = (reason or "").strip()[:512] or str(row["evidence_ref"] or "")
        conn.execute("UPDATE facts SET status='retracted', evidence_ref=? WHERE id=? AND scope_id=?", (new_ev, int(fact_id), scope_id))
        updated = conn.execute("SELECT * FROM facts WHERE id=?", (int(fact_id),)).fetchone()
        assert updated is not None
        out = _format_fact(updated)
        out["ok"] = True
        _publish_mem_event("fact.retracted", conn, scope_id, author_session, {"fact_id": int(fact_id), "status": "retracted"})
        return out
    return _b._run_immediate(conn, _op)

def _fts_delete_fact(conn: sqlite3.Connection, fact_id: int) -> None:
    try:
        conn.execute("DELETE FROM facts_fts WHERE fact_id=?", (int(fact_id),))
    except sqlite3.OperationalError:
        pass

def _fts_sync_fact(conn: sqlite3.Connection, fact_id: int, scope_id: str, namespace: str, key: str, value_json: str, kind: str) -> None:
    try:
        conn.execute("DELETE FROM facts_fts WHERE fact_id=?", (int(fact_id),))
        val_txt = str(_decode_json_val(value_json) or "")[:8000]
        conn.execute(
            "INSERT INTO facts_fts(fact_id, scope_id, namespace, key, value_text, kind) VALUES(?, ?, ?, ?, ?, ?)",
            (int(fact_id), str(scope_id), str(namespace), str(key), val_txt, str(kind)),
        )
    except sqlite3.OperationalError:
        pass

def _backfill_facts_fts(conn: sqlite3.Connection, scope_id: str) -> bool:
    """Ensure active/verified facts for scope_id are indexed in facts_fts; return False if FTS5 unavailable."""
    try:
        conn.execute("SELECT 1 FROM facts_fts LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        return False
    missing = conn.execute(
        "SELECT f.id, f.scope_id, f.namespace, f.key, f.value_json, f.kind FROM facts f"
        " WHERE f.scope_id=? AND f.status IN ('active', 'verified')"
        " AND NOT EXISTS (SELECT 1 FROM facts_fts ff WHERE ff.fact_id=f.id)",
        (scope_id,),
    ).fetchall()
    for r in missing:
        _fts_sync_fact(conn, int(r["id"]), str(r["scope_id"]), str(r["namespace"]), str(r["key"]), str(r["value_json"]), str(r["kind"]))
    return True

def fact_search(
    conn: sqlite3.Connection,
    scope_id: str,
    query: str = "",
    *,
    max_tokens: int = 1500,
    namespace: str | None = None,
    kind: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Relevance-ranked, token-budgeted fact search via FTS5 with graceful LIKE fallback."""
    sc_id = str(scope_id or "").strip()
    if not sc_id:
        return {"ok": False, "error": "scope_id is required", "facts": [], "count": 0, "total_matches": 0, "tokens_est": 0, "used_fts5": False}
    q_raw = str(query or "").strip()
    lim = max(1, min(int(limit or 50), 200))
    tok_budget = max(64, int(max_tokens or 1500))
    ns = str(namespace).strip().lower() if namespace else ""
    kd = str(kind).strip().lower() if kind else ""
    terms = [t for t in re.findall(r"[A-Za-z0-9_.-]+", q_raw) if t]
    rows: list[sqlite3.Row] = []
    used_fts5 = False

    if terms and _backfill_facts_fts(conn, sc_id):
        fts_q = " OR ".join(f'"{t.replace(chr(34), "")}"*' for t in terms[:12])
        sql = (
            "SELECT f.*, bm25(facts_fts) AS rank FROM facts_fts"
            " JOIN facts f ON f.id = facts_fts.fact_id"
            " WHERE facts_fts MATCH ? AND f.scope_id=? AND f.status IN ('active', 'verified')"
        )
        params: list[Any] = [fts_q, sc_id]
        if ns:
            sql += " AND f.namespace=?"
            params.append(ns)
        if kd:
            sql += " AND f.kind=?"
            params.append(kd)
        sql += " ORDER BY rank ASC, f.confidence DESC, f.id DESC LIMIT ?"
        params.append(lim)
        try:
            rows = conn.execute(sql, params).fetchall()
            used_fts5 = True
        except sqlite3.OperationalError:
            rows = []

    if not rows:
        sql = "SELECT * FROM facts WHERE scope_id=? AND status IN ('active', 'verified')"
        params = [sc_id]
        if ns:
            sql += " AND namespace=?"
            params.append(ns)
        if kd:
            sql += " AND kind=?"
            params.append(kd)
        if terms:
            conds = []
            for t in terms[:8]:
                pat = f"%{t}%"
                conds.append("(lower(key) LIKE lower(?) OR lower(value_json) LIKE lower(?) OR lower(namespace) LIKE lower(?) OR lower(kind) LIKE lower(?))")
                params.extend([pat, pat, pat, pat])
            sql += " AND (" + " OR ".join(conds) + ")"
        sql += " ORDER BY confidence DESC, id DESC LIMIT ?"
        params.append(lim)
        rows = conn.execute(sql, params).fetchall()

    packed: list[dict[str, Any]] = []
    tokens_used = 0
    for r in rows:
        item = _format_fact(r)
        est = max(8, (len(item["key"]) + len(str(item["value"])) + 24) // 4)
        if packed and tokens_used + est > tok_budget:
            break
        packed.append(item)
        tokens_used += est
    return {"ok": True, "facts": packed, "count": len(packed), "total_matches": len(rows), "tokens_est": tokens_used, "used_fts5": used_fts5}

def matching_fact_subscribers(conn: sqlite3.Connection, scope_id: str, fact_key: str) -> list[dict[str, Any]]:
    """Return dormant/waiting/pending/blocked steps in scope_id whose subscribe_facts_json matches fact_key."""
    fk = str(fact_key or "").strip().lower()
    if not (scope_id and fk):
        return []
    rows = conn.execute(
        "SELECT s.*, r.state AS roster_state, r.role_name AS roster_role_name"
        " FROM steps s LEFT JOIN roster r ON s.scope_id=r.scope_id AND s.child_session=r.child_session"
        " WHERE s.scope_id=? AND COALESCE(s.subscribe_facts_json, '[]') NOT IN ('', '[]')"
        " AND (s.status IN ('pending', 'waiting', 'blocked') OR r.state IN ('waiting', 'dormant', 'idle', 'sleeping'))"
        " ORDER BY s.step_id ASC",
        (scope_id,),
    ).fetchall()
    matches: list[dict[str, Any]] = []
    for r in rows:
        subs = _decode_json_val(r["subscribe_facts_json"])
        if not isinstance(subs, list):
            continue
        matched = False
        for pat_raw in subs:
            pat = str(pat_raw or "").strip().lower()
            if not pat:
                continue
            if pat == "*" or pat == fk or (pat.endswith("*") and fk.startswith(pat[:-1])):
                matched = True
                break
        if matched:
            d = dict(r)
            d["subscribed_facts"] = subs
            matches.append(d)
    return matches

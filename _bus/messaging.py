"""Swarm bus submodule: messaging."""
from __future__ import annotations

import json, logging, os, re, sqlite3, time
from typing import Any

from ._ref import bus_ref as _b
from .pool import DEFAULT_CHANNEL, PREVIEW_BODY_CHARS

_log = logging.getLogger("hermes_swarm.bus.messaging")

def _roster_names(conn: sqlite3.Connection, scope_id: str) -> dict[str, str]:
    names = {str(r["role_name"] or "").strip().lower(): str(r["child_session"])
             for r in conn.execute("SELECT role_name, child_session FROM roster WHERE scope_id=? AND state!='retired'", (scope_id,))
             if (r["role_name"] or "").strip()}
    scope = _b.scope_get(conn, scope_id)
    if scope:
        if scope.get("owner_session"):
            if int(scope.get("depth") or 0) > 0:
                names.setdefault("coordinator", str(scope["owner_session"]))
                names.setdefault("lead", str(scope["owner_session"]))
            else:
                names.setdefault("primary", str(scope["owner_session"]))
                names.setdefault("owner", str(scope["owner_session"]))
        root = _b.scope_get(conn, str(scope["root_swarm_id"]))
        if root and root.get("owner_session"):
            names.setdefault("primary", str(root["owner_session"]))
            names.setdefault("owner", str(root["owner_session"]))
    return names

def _parse_mentions(text: str, names: dict[str, str]) -> tuple[list[str], bool, str]:
    """Extract (sessions, broadcast, channel) from @name, @group, @all, @#channel."""
    found, broadcast, channel, body = [], False, "", text or ""
    for i, ch in enumerate(body):
        if ch != "@" or (i and (body[i - 1].isalnum() or body[i - 1] in "_-")):
            continue
        rest = body[i + 1 :]
        token = "#" if rest.startswith("#") else ""
        for nxt in (rest[1:] if token else rest):
            if not (nxt.isalnum() or nxt in "_-"):
                break
            token += nxt
        token = token.lower()
        if token.startswith("#") and token[1:] and not channel:
            channel = token[1:]
        elif token == "all":
            broadcast = True
        elif token in names:
            found.append(names[token])
        elif token:
            found.extend(sid for n, sid in names.items() if n.startswith(token + "-") and n[len(token) + 1 :].isdigit())
    return list(dict.fromkeys(found)), broadcast, channel

parse_mentions = _parse_mentions

# ── Wave 28.7 Board 2.0: mention grammar, intents, channels, huddles, reactions ──
MESSAGE_INTENTS: tuple[str, ...] = (
    "info", "need_decision", "verdict", "steer", "ping", "handoff",
    "contract", "discovery_alert", "proposal", "blocker",
)
ALL_MESSAGE_KINDS: tuple[str, ...] = tuple(dict.fromkeys((*MESSAGE_INTENTS, "status")))
REACTION_KINDS: tuple[str, ...] = ("ack", "eyes", "approved", "veto", "hold")
BOARD_CHANNELS: tuple[str, ...] = ("general", "announcements", "contracts", "chore")
HUDDLE_MAX_TURNS_DEFAULT = 4
GROUP_HANDLES: tuple[str, ...] = ("all", "here", "judges", "human")
JUDGE_PROFILES: frozenset[str] = frozenset(
    {"judge", "judges", "blinded_judge", "verifier", "reviewer", "critic", "auditor", "arbiter"}
)
DELIVERY_BADGES: dict[str, str] = {"posted": "Posted", "delivered": "Delivered", "acted": "Acted"}
#: Reactions that prove a peer saw the message (Delivered) vs. acted on it (Acted).
REACTION_SEEN_KINDS: frozenset[str] = frozenset({"ack", "eyes"})
REACTION_ACTED_KINDS: frozenset[str] = frozenset({"approved", "veto", "hold"})
_BOARD_CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9_:-]{0,47}$")
_CODE_FENCE_RE = re.compile(r"```.*?```", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_MENTION_TOKEN_RE = re.compile(r"(?<![\w.+\-/])@(#?[A-Za-z][A-Za-z0-9_-]*(?::[A-Za-z0-9_-]+)?)")
_CC_SEGMENT_RE = re.compile(r"(?<![A-Za-z0-9_])cc\s*[:=]\s*([^\n;]+)", re.IGNORECASE)


def normalise_board_channel(raw: Any) -> str:
    """Canonical channel name supporting ``#ws:<slug>`` (pool.normalise_channel rejects ':')."""
    txt = str(raw or "").strip().lower().lstrip("#").strip()
    if not txt:
        return _b.DEFAULT_CHANNEL
    if txt.startswith("ws/") or txt.startswith("ws:"):
        slug = re.sub(r"[^a-z0-9_-]+", "-", txt[3:]).strip("-")
        return f"ws:{slug[:44]}" if slug else _b.DEFAULT_CHANNEL
    if _BOARD_CHANNEL_RE.match(txt):
        return txt
    return _b.DEFAULT_CHANNEL


def strip_code_blocks(text: Any) -> str:
    """Remove fenced code blocks and inline code spans so @tokens inside code are inert."""
    out = _CODE_FENCE_RE.sub(" ", str(text or ""))
    return _INLINE_CODE_RE.sub(" ", out)


def _tokens_from_text(text: str) -> list[str]:
    out: list[str] = []
    for m in _MENTION_TOKEN_RE.finditer(text or ""):
        tok = m.group(1).lower().strip(".:")
        if tok and tok not in ("#",):
            if tok not in out:
                out.append(tok)
    return out


def extract_mention_tokens(text: Any) -> list[str]:
    """Return deduped inline ``@token`` strings, ignoring emails and code fences."""
    return _tokens_from_text(strip_code_blocks(text))


def extract_cc_tokens(text: Any) -> tuple[list[str], str]:
    """Return (cc_tokens, body_without_cc_segments) for inline ``cc: @a @b`` clauses."""
    clean = strip_code_blocks(text)
    tokens: list[str] = []
    stripped = clean
    for m in _CC_SEGMENT_RE.finditer(clean):
        for tok in _tokens_from_text(m.group(1)):
            if tok not in tokens:
                tokens.append(tok)
        stripped = stripped.replace(m.group(0), " ")
    return tokens, stripped


def _as_token_list(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, (list, tuple, set)):
        items = [str(x or "") for x in raw]
    else:
        items = re.split(r"[,\s]+", str(raw))
    out: list[str] = []
    for item in items:
        tok = item.strip().lstrip("@").strip().lower().rstrip(".:")
        if tok and tok not in out:
            out.append(tok)
    return out


def _clean_token(raw: Any) -> str:
    return str(raw or "").strip().lstrip("@").strip().lower().rstrip(".:")


def _role_alias_map() -> dict[str, str]:
    pol = getattr(_b, "_policies", None)
    aliases = getattr(pol, "ROLE_ALIASES", None) if pol is not None else None
    return aliases if isinstance(aliases, dict) else {}


def _profile_name(raw: str) -> str:
    try:
        fn = getattr(_b, "resolve_role_profile", None)
        if callable(fn):
            res = fn(str(raw or "").strip().lower())
            return str(getattr(res, "name", res) or "").strip().lower()
    except Exception:
        pass
    return _role_alias_map().get(str(raw or "").strip().lower(), str(raw or "").strip().lower())


def _live_roster_rows(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT * FROM roster WHERE scope_id=? AND state!='retired' ORDER BY started_ts ASC, rowid ASC",
            (scope_id,),
        ).fetchall()
    except Exception:
        return []
    return [dict(r) for r in rows]


def _row_channels(row: dict[str, Any]) -> list[str]:
    raw = str(row.get("channels") or "").strip()
    if not raw or raw == "*":
        return ["*"]
    return [c.strip().lower() for c in re.split(r"[,\s]+", raw) if c.strip()]


def _row_ws_slugs(row: dict[str, Any]) -> set[str]:
    slugs: set[str] = set()
    for tok in _row_channels(row):
        if tok.startswith("ws:"):
            slugs.add(tok[3:])
    try:
        paths = json.loads(str(row.get("allowed_paths_json") or "[]"))
    except Exception:
        paths = []
    if isinstance(paths, list):
        for p in paths:
            seg = str(p or "").replace("\\", "/").split("/")
            if seg and seg[0] and seg[0] not in ("*", ".", "**"):
                slug = re.sub(r"[^a-z0-9_-]+", "-", seg[0].lower()).strip("-")
                if slug:
                    slugs.add(slug)
    return slugs


def _match_role_rows(rows: list[dict[str, Any]], target: str) -> list[dict[str, Any]]:
    raw = str(target or "").strip().lower().lstrip("@")
    if not raw:
        return []
    canon = _role_alias_map().get(raw, raw)
    prof = _profile_name(raw)
    targets = {x for x in (raw, canon, prof, _role_alias_map().get(prof, prof)) if x}
    hits: list[dict[str, Any]] = []
    for r in rows:
        rn = str(r.get("role_name") or "").strip().lower().lstrip("@")
        rp = str(r.get("role_profile") or "").strip().lower()
        if not (rn or rp):
            continue
        rp_canon = _role_alias_map().get(rp, rp)
        rp_prof = _profile_name(rp) if rp else ""
        rn_tokens = {t for t in re.split(r"[-_\s]+", rn) if t}
        cand = {rn, rp, rp_canon, rp_prof, _role_alias_map().get(rn, rn)} | rn_tokens
        if targets & cand:
            hits.append(r)
    return hits


def _match_pod_rows(rows: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
    raw = str(label or "").strip().lower()
    if not raw:
        return []
    hits: list[dict[str, Any]] = []
    for r in rows:
        rn = str(r.get("role_name") or "").strip().lower().lstrip("@")
        rp = str(r.get("role_profile") or "").strip().lower()
        tokens = {t for t in re.split(r"[-_\s]+", rn) if t}
        ctx = f"{r.get('context') or ''} {r.get('goal') or ''}".lower()
        if raw in (rn, rp) or raw in tokens or f"pod:{raw}" in ctx or f"pod={raw}" in ctx:
            hits.append(r)
    return hits


def _match_ws_rows(rows: list[dict[str, Any]], slug: str) -> list[dict[str, Any]]:
    raw = re.sub(r"[^a-z0-9_-]+", "-", str(slug or "").strip().lower()).strip("-")
    if not raw:
        return []
    hits: list[dict[str, Any]] = []
    for r in rows:
        rn = str(r.get("role_name") or "").strip().lower().lstrip("@")
        rp = str(r.get("role_profile") or "").strip().lower()
        tokens = {t for t in re.split(r"[-_\s]+", rn) if t}
        if raw in _row_ws_slugs(r) or raw in (rn, rp) or raw in tokens:
            hits.append(r)
    return hits


def _match_judge_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for r in rows:
        rn = str(r.get("role_name") or "").strip().lower().lstrip("@")
        rp = str(r.get("role_profile") or "").strip().lower()
        tokens = {t for t in re.split(r"[-_\s]+", rn) if t}
        if rp in JUDGE_PROFILES or tokens & JUDGE_PROFILES or "judge" in rn:
            hits.append(r)
    return hits


def _canonical_action_tokens_for_people(rows: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for r in rows:
        sid = str(r.get("child_session") or "")
        if sid and sid not in out:
            out.append(sid)
    return out


def resolve_message_mentions(
    conn: sqlite3.Connection,
    scope_id: str,
    text: str = "",
    *,
    sender_session: str = "",
    explicit_to: Any = "",
    mentions: Any = None,
    cc: Any = None,
    names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse explicit to/mentions[] and inline @tokens into Action vs FYI-cc mentions."""
    canon_sender = _canon_session(conn, scope_id, sender_session) if sender_session else ""
    self_ids = {x for x in (canon_sender, str(sender_session or "")) if x}
    if names is None:
        names = (
            clamped_roster_names(conn, scope_id, canon_sender)
            if (canon_sender and conn is not None)
            else (_roster_names(conn, scope_id) if conn is not None else {})
        )
    names = {str(k).strip().lower(): str(v) for k, v in (names or {}).items() if v}
    rows = _live_roster_rows(conn, scope_id) if conn is not None else []
    root_owner = ""
    if conn is not None:
        scope = _b.scope_get(conn, scope_id) or {}
        root = _b.scope_get(conn, str(scope.get("root_swarm_id") or scope_id)) or scope
        root_owner = str(root.get("owner_session") or "").strip()

    cc_inline_tokens, body_without_cc = extract_cc_tokens(text or "")
    inline_tokens = _tokens_from_text(body_without_cc)
    explicit_to_tokens = _as_token_list(explicit_to)
    explicit_mentions = _as_token_list(mentions)
    action_tokens_raw = [*explicit_to_tokens, *explicit_mentions, *inline_tokens]

    out: dict[str, Any] = {
        "action_sessions": [], "action_tokens": [], "broadcast": False, "here": False,
        "judges": False, "channel": "", "group_hits": {}, "cc_sessions": [], "cc_tokens": [],
        "cc_broadcast": False, "human": False, "unresolved": [], "tokens": [],
    }

    def _add(seq: list[str], value: str) -> None:
        if value and value not in self_ids and value not in seq:
            seq.append(value)

    def _resolve_one(tok: str, *, is_cc: bool = False) -> None:
        t = _clean_token(tok)
        if not t:
            return
        seq = out["cc_sessions"] if is_cc else out["action_sessions"]
        if t.startswith("#"):
            if not is_cc:
                chan = normalise_board_channel(t[1:])
                if chan and not out["channel"]:
                    out["channel"] = chan
            return
        if not is_cc:
            out["action_tokens"].append(t)
            out["tokens"].append(t)
        elif t not in out["cc_tokens"]:
            out["cc_tokens"].append(t)
        if t in ("all", "*", "broadcast"):
            if is_cc:
                out["cc_broadcast"] = True
            else:
                out["broadcast"] = True
            out["group_hits"].setdefault("all", []).append(t)
            return
        if t == "here":
            hits = [r for r in rows if str(r.get("state") or "") in ("active", "spawning")]
            for r in hits:
                _add(seq, str(r.get("child_session") or ""))
            if not is_cc:
                out["here"] = True
            out["group_hits"].setdefault("here", []).extend(str(r.get("child_session") or "") for r in hits)
            return
        if t == "judges":
            hits = _match_judge_rows(rows)
            for r in hits:
                _add(seq, str(r.get("child_session") or ""))
            if not is_cc:
                out["judges"] = True
            out["group_hits"].setdefault("judges", []).extend(str(r.get("child_session") or "") for r in hits)
            return
        if t.startswith("pod:"):
            label = t[4:]
            hits = _match_pod_rows(rows, label)
            for r in hits:
                _add(seq, str(r.get("child_session") or ""))
            out["group_hits"].setdefault("pods", {})[label] = [str(r.get("child_session") or "") for r in hits]
            return
        if t.startswith("ws:"):
            slug = t[3:]
            if not is_cc:
                out["channel"] = out["channel"] or f"ws:{slug}"
            hits = _match_ws_rows(rows, slug)
            for r in hits:
                _add(seq, str(r.get("child_session") or ""))
            out["group_hits"].setdefault("workstreams", {})[slug] = [str(r.get("child_session") or "") for r in hits]
            return
        if t.startswith("role:"):
            role = t[5:]
            hits = _match_role_rows(rows, role)
            for r in hits:
                _add(seq, str(r.get("child_session") or ""))
            out["group_hits"].setdefault("roles", {})[role] = [str(r.get("child_session") or "") for r in hits]
            return
        if t in ("human", "owner", "primary") or t in AUTHORITY_ALIASES:
            if t == "human":
                if is_cc:
                    pass
                else:
                    out["human"] = True
                if names.get(t):
                    _add(seq, str(names[t]))
                    return
                if t == "human" and root_owner:
                    # @human is a human-audience flag, not a self-wake when the sender is the Primary.
                    if canon_sender != root_owner:
                        _add(seq, root_owner)
                    return
            if t in names:
                _add(seq, str(names[t]))
                return
            try:
                clamp_res = clamp_target(conn, scope_id, canon_sender or sender_session, t)
            except Exception:
                clamp_res = {}
            if int(clamp_res.get("level") or 0) > 0 and clamp_res.get("audience") == "human":
                if not is_cc:
                    out["human"] = True
            if clamp_res.get("session"):
                _add(seq, str(clamp_res["session"]))
                return
            if not out["group_hits"].get("authority"):
                out["group_hits"]["authority"] = [t]
            return
        if t in names:
            _add(seq, str(names[t]))
            return
        direct = [str(r.get("child_session") or "") for r in rows
                  if t in (str(r.get("child_session") or "").lower(), str(r.get("tip_session_id") or "").lower())]
        if direct:
            for sid in direct:
                _add(seq, sid)
            return
        hits = _match_role_rows(rows, t)
        if hits:
            for r in hits:
                _add(seq, str(r.get("child_session") or ""))
            return
        suffixed = [sid for n, sid in names.items() if n.startswith(t + "-") and n[len(t) + 1:].isdigit()]
        if suffixed:
            for sid in suffixed:
                _add(seq, sid)
            return
        if not is_cc and t not in out["unresolved"]:
            out["unresolved"].append(t)

    for tok in action_tokens_raw:
        _resolve_one(tok, is_cc=False)
    cc_all = _as_token_list(cc) + cc_inline_tokens
    for tok in cc_all:
        _resolve_one(tok, is_cc=True)
    out["cc_sessions"] = [s for s in out["cc_sessions"] if s not in out["action_sessions"]]
    out["mentions"] = list(out["action_sessions"])
    out["cc"] = list(out["cc_sessions"])
    return out


parse_mentions_v2 = resolve_message_mentions
parse_board_mentions = resolve_message_mentions


def _parse_json_list(raw: Any) -> list[str]:
    try:
        val = json.loads(raw or "[]")
    except Exception:
        return []
    return [str(x) for x in val] if isinstance(val, list) else []


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    try:
        val = json.loads(raw or "{}")
    except Exception:
        return {}
    return val if isinstance(val, dict) else {}


def _cc_link_sql() -> str:
    return (
        "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(m.cc_mentions_json) "
        "THEN m.cc_mentions_json ELSE '[]' END) je WHERE je.value=?)"
    )


def channel_subscriptions(conn: sqlite3.Connection, scope_id: str, session_id: str) -> list[str]:
    """Explicit channels plus automatic workstream-scoped ``ws:<slug>`` subscriptions.

    The legacy roster default ``*`` means "no explicit subscriptions yet", not an implicit
    wildcard: Board 2.0 derives concrete subscriptions from the member's allowed paths so a
    workstream-scoped teammate is not subscribed to every unrelated channel.
    """
    m = _b.member_row(conn, scope_id, session_id) if session_id else None
    if not m:
        return [str(_b.DEFAULT_CHANNEL), "general"]
    subs = [tok for tok in _row_channels(m) if tok != "*"]
    for slug in _row_ws_slugs(m):
        tok = f"ws:{slug}"
        if tok not in subs and slug:
            subs.append(tok)
    if not subs:
        subs = [str(_b.DEFAULT_CHANNEL)]
    return sorted(dict.fromkeys(subs))


def is_subscribed_to_channel(conn: sqlite3.Connection, scope_id: str, session_id: str, channel: str) -> bool:
    chan = normalise_board_channel(channel)
    subs = channel_subscriptions(conn, scope_id, session_id)
    return subs == ["*"] or chan in subs


def subscribe_channel(conn: sqlite3.Connection, scope_id: str, session_id: str, channel: str) -> list[str]:
    """Idempotently add a channel token to ``roster.channels`` (preserves ``*`` = all)."""
    chan = normalise_board_channel(channel)
    if chan == _b.DEFAULT_CHANNEL and str(channel or "").strip().lower() not in ("main", "#main"):
        return channel_subscriptions(conn, scope_id, session_id)
    m = _b.member_row(conn, scope_id, session_id)
    if not m:
        return []
    tokens = [tok for tok in _row_channels(m) if tok != "*"]
    if chan in tokens:
        return channel_subscriptions(conn, scope_id, session_id)
    tokens.append(chan)
    stored = ",".join(dict.fromkeys(tokens))
    _b._run_immediate(conn, lambda: int(conn.execute(
        "UPDATE roster SET channels=? WHERE scope_id=? AND child_session=?",
        (stored, scope_id, str(m["child_session"])),
    ).rowcount or 0))
    return channel_subscriptions(conn, scope_id, session_id)


def _subscribe_tx(conn: sqlite3.Connection, scope_id: str, session_id: str, channel: str) -> None:
    """In-transaction auto-subscription for workstream channels (never turns ``*`` into a list)."""
    if not (session_id and str(channel).startswith("ws:")):
        return
    m = _b.member_row(conn, scope_id, session_id)
    if not m:
        return
    tokens = [tok for tok in _row_channels(m) if tok != "*"]
    if channel in tokens:
        return
    tokens.append(channel)
    conn.execute(
        "UPDATE roster SET channels=? WHERE scope_id=? AND child_session=?",
        (",".join(dict.fromkeys(tokens)), scope_id, str(m["child_session"])),
    )


def _huddle_meta(conn: sqlite3.Connection, scope_id: str, thread_id: str) -> dict[str, Any]:
    try:
        row = conn.execute(
            "SELECT value_json FROM runtime_kv WHERE scope_id=? AND key=?",
            (scope_id, f"huddle:{thread_id}"),
        ).fetchone()
    except Exception:
        return {}
    if row is None:
        return {}
    return _parse_json_dict(row["value_json"] if not isinstance(row, tuple) else row[0])


def _set_huddle_meta(conn: sqlite3.Connection, scope_id: str, thread_id: str, max_turns: int) -> None:
    payload = json.dumps({"max_turns": int(max_turns), "updated_ts": _b._now()}, ensure_ascii=False)
    try:
        conn.execute(
            "INSERT INTO runtime_kv(scope_id, key, value_json, updated_ts) VALUES(?, ?, ?, ?)"
            " ON CONFLICT(scope_id, key) DO UPDATE SET value_json=excluded.value_json, updated_ts=excluded.updated_ts",
            (scope_id, f"huddle:{thread_id}", payload, _b._now()),
        )
    except Exception as exc:
        _log.warning("_set_huddle_meta failed (%s/%s): %s", scope_id, thread_id, exc)
        raise


def huddle_turn_count(conn: sqlite3.Connection, scope_id: str, thread_id: str) -> int:
    if not (scope_id and thread_id):
        return 0
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM messages WHERE scope_id=? AND thread_id=?",
        (scope_id, str(thread_id).strip()[:128]),
    ).fetchone()
    return int(row["n"]) if row is not None else 0


def _huddle_max_turns_lookup(conn: sqlite3.Connection, scope_id: str, thread_id: str) -> int:
    meta = _huddle_meta(conn, scope_id, str(thread_id or "").strip()[:128])
    if "max_turns" in meta:
        try:
            return max(0, int(meta["max_turns"]))
        except Exception:
            pass
    return int(HUDDLE_MAX_TURNS_DEFAULT)


huddle_max_turns = _huddle_max_turns_lookup


def huddle_status(conn: sqlite3.Connection, scope_id: str, thread_id: str) -> dict[str, Any]:
    tid = str(thread_id or "").strip()[:128]
    turns = huddle_turn_count(conn, scope_id, tid)
    cap = huddle_max_turns(conn, scope_id, tid)
    rows = conn.execute(
        "SELECT DISTINCT sender_session FROM messages WHERE scope_id=? AND thread_id=?",
        (scope_id, tid),
    ).fetchall()
    participants = [str(r["sender_session"] or "") for r in rows if str(r["sender_session"] or "")]
    return {
        "scope_id": scope_id, "thread_id": tid, "thread_kind": "huddle" if tid else "",
        "turns": turns, "max_turns": cap,
        "remaining": (None if cap <= 0 else max(0, cap - turns)),
        "unlimited": cap <= 0, "full": bool(cap > 0 and turns >= cap),
        "participants": participants,
    }


def _merge_actor_json(raw: Any, actor: str, ts: float | None = None) -> str:
    data = _parse_json_dict(raw)
    if actor:
        data[str(actor)] = float(ts if ts is not None else _b._now())
    return json.dumps(data, ensure_ascii=False)


def _message_row(conn: sqlite3.Connection, scope_id: str, msg_ref: int) -> Any:
    """Resolve a message row by internal id or per-root ``board_seq`` (Board API accepts both)."""
    ref = int(msg_ref or 0)
    if not (scope_id and ref > 0):
        return None
    try:
        row = conn.execute(
            "SELECT * FROM messages WHERE scope_id=? AND id=? LIMIT 1", (scope_id, ref)
        ).fetchone()
        if row is not None:
            return row
    except Exception:
        return None
    try:
        return conn.execute(
            "SELECT * FROM messages WHERE scope_id=? AND board_seq=? ORDER BY id DESC LIMIT 1",
            (scope_id, ref),
        ).fetchone()
    except Exception:
        return None


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    try:
        return row[key]
    except Exception:
        return default


def _delivery_state_from_parts(
    *,
    acted: bool = False,
    read: bool = False,
    reacted: Any = (),
    resolved: bool = False,
    steer_delivered: bool = False,
) -> str:
    """Posted -> Delivered (seen/ack) -> Acted (decision/reaction/settled)."""
    reacts = {str(r or "").strip().lower() for r in (reacted or ()) if str(r or "").strip()}
    if acted or resolved or bool(reacts & REACTION_ACTED_KINDS):
        return "acted"
    if read or steer_delivered or reacts:
        return "delivered"
    return "posted"


def _delivery_state_from_row(row: Any, reactions: Any = ()) -> str:
    acted = bool(_parse_json_dict(_row_get(row, "acted_by_json", "{}") or "{}"))
    read_by = bool(_parse_json_dict(_row_get(row, "read_by_json", "{}") or "{}"))
    return _delivery_state_from_parts(
        acted=acted,
        read=read_by,
        reacted=reactions,
        resolved=bool(_row_get(row, "resolved_ts")),
        steer_delivered=bool(_row_get(row, "steer_delivered_ts")),
    )


def delivery_badge(state: str) -> str:
    return DELIVERY_BADGES.get(str(state or "posted").lower(), "Posted")


def _reaction_rows(conn: sqlite3.Connection, scope_id: str, msg_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT message_id, reaction, actor_session, actor_name, ts FROM message_reactions"
        " WHERE scope_id=? AND message_id=? ORDER BY id ASC",
        (scope_id, int(msg_id or 0)),
    ).fetchall()
    return [dict(r) for r in rows]


def mark_message_read(conn: sqlite3.Connection, scope_id: str, msg_id: int, session_id: str) -> bool:
    sid = _canon_session(conn, scope_id, session_id)
    row = _message_row(conn, scope_id, msg_id)
    if not (sid and row is not None):
        return False
    mid = int(row["id"])
    def _op() -> bool:
        cur = conn.execute("SELECT read_by_json FROM messages WHERE scope_id=? AND id=?", (scope_id, mid)).fetchone()
        if cur is None:
            return False
        conn.execute(
            "UPDATE messages SET read_by_json=? WHERE scope_id=? AND id=?",
            (_merge_actor_json(cur["read_by_json"], sid), scope_id, mid),
        )
        return True
    return bool(_b._run_immediate(conn, _op))


def mark_message_acted(conn: sqlite3.Connection, scope_id: str, msg_id: int, session_id: str) -> bool:
    sid = _canon_session(conn, scope_id, session_id)
    row = _message_row(conn, scope_id, msg_id)
    if not (sid and row is not None):
        return False
    mid = int(row["id"])
    def _op() -> bool:
        cur = conn.execute("SELECT acted_by_json FROM messages WHERE scope_id=? AND id=?", (scope_id, mid)).fetchone()
        if cur is None:
            return False
        conn.execute(
            "UPDATE messages SET acted_by_json=? WHERE scope_id=? AND id=?",
            (_merge_actor_json(cur["acted_by_json"], sid), scope_id, mid),
        )
        return True
    return bool(_b._run_immediate(conn, _op))


def message_delivery_state(conn: sqlite3.Connection, scope_id: str, msg_id: int) -> dict[str, Any]:
    row = _message_row(conn, scope_id, msg_id)
    if row is None:
        return {"state": "posted", "badge": "Posted", "message_id": 0, "read_by": [], "acted_by": [],
                "reactions": [], "reaction_counts": {k: 0 for k in REACTION_KINDS},
                "steer_delivered": False, "resolved": False}
    mid = int(row["id"])
    reacts = _reaction_rows(conn, scope_id, mid)
    kinds = [r["reaction"] for r in reacts]
    state = _delivery_state_from_row(row, kinds)
    counts = {k: 0 for k in REACTION_KINDS}
    for r in reacts:
        key = str(r.get("reaction") or "")
        if key in counts:
            counts[key] += 1
    return {
        "state": state, "badge": delivery_badge(state), "message_id": mid,
        "read_by": sorted(_parse_json_dict(row["read_by_json"])),
        "acted_by": sorted(_parse_json_dict(row["acted_by_json"])),
        "reactions": reacts, "reaction_counts": counts,
        "steer_delivered": bool(row["steer_delivered_ts"]),
        "resolved": bool(row["resolved_ts"]),
    }


def react_to_message(
    conn: sqlite3.Connection,
    scope_id: str,
    msg_id: int,
    reaction: str,
    actor_session: str,
    *,
    actor_name: str = "",
) -> dict[str, Any]:
    """Record/replace one zero-token reaction (ack/eyes/approved/veto/hold) on a message."""
    react = str(reaction or "").strip().lower()
    if react not in REACTION_KINDS:
        raise ValueError(f"reaction must be one of {', '.join(REACTION_KINDS)}")
    sid = _canon_session(conn, scope_id, actor_session)
    pre_row = _message_row(conn, scope_id, msg_id)
    if pre_row is None:
        raise ValueError(f"no message #{int(msg_id or 0)} in scope {scope_id!r}")
    mid = int(pre_row["id"])
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM messages WHERE scope_id=? AND id=?", (scope_id, mid)).fetchone()
        if row is None:
            raise ValueError(f"no message #{int(msg_id or 0)} in scope {scope_id!r}")
        now = _b._now()
        m = _b.member_row(conn, scope_id, sid) if sid else None
        name = actor_name or (str(m.get("role_name") or "") if m else "") or sid[-8:]
        conn.execute(
            "INSERT INTO message_reactions(scope_id, message_id, reaction, actor_session, actor_name, ts)"
            " VALUES(?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(scope_id, message_id, actor_session) DO UPDATE SET"
            " reaction=excluded.reaction, actor_name=excluded.actor_name, ts=excluded.ts",
            (scope_id, mid, react, sid, name[:128], now),
        )
        counts = {k: 0 for k in REACTION_KINDS}
        for r in conn.execute(
            "SELECT reaction, COUNT(*) AS n FROM message_reactions WHERE scope_id=? AND message_id=? GROUP BY reaction",
            (scope_id, mid),
        ).fetchall():
            key = str(r["reaction"] or "")
            if key in counts:
                counts[key] = int(r["n"] or 0)
        out = {"ok": True, "scope_id": scope_id, "message_id": mid, "reaction": react,
               "actor_session": sid, "actor_name": name, "reactions": counts, "ts": now}
        if str(row["kind"] or "") == "contract":
            out["contract"] = contract_status(conn, scope_id, mid)
        return out
    res = _b._run_immediate(conn, _op)
    _b._publish_scope_event(
        conn, "board.reaction", scope_id=scope_id, session_id=sid,
        payload={"scope_id": scope_id, "message_id": mid, "reaction": react, "actor": sid,
                 "reactions": res.get("reactions") if isinstance(res, dict) else {}},
    )
    return res


def message_reactions(conn: sqlite3.Connection, scope_id: str, msg_id: int) -> list[dict[str, Any]]:
    row = _message_row(conn, scope_id, msg_id)
    if row is None:
        return []
    return _reaction_rows(conn, scope_id, int(row["id"]))


def reaction_counts(conn: sqlite3.Connection, scope_id: str, msg_id: int) -> dict[str, int]:
    counts = {k: 0 for k in REACTION_KINDS}
    for r in message_reactions(conn, scope_id, msg_id):
        key = str(r.get("reaction") or "")
        if key in counts:
            counts[key] += 1
    return counts


def contract_status(conn: sqlite3.Connection, scope_id: str, msg_id: int, *, required: int = 1) -> dict[str, Any]:
    row = _message_row(conn, scope_id, msg_id)
    required_n = max(1, int(required or 1))
    if row is None:
        return {"ok": False, "message_id": int(msg_id or 0), "kind": "contract", "required": required_n,
                "approved": [], "approved_count": 0, "vetoed": [], "satisfied": False}
    mid = int(row["id"])
    sender = str(row["sender_session"] or "")
    approved: list[str] = []
    vetoed: list[str] = []
    for r in _reaction_rows(conn, scope_id, mid):
        actor = str(r["actor_session"] or "")
        react = str(r["reaction"] or "")
        if not actor or actor == sender:
            continue
        if react == "approved" and actor not in approved:
            approved.append(actor)
        elif react == "veto" and actor not in vetoed:
            vetoed.append(actor)
    return {
        "ok": True, "message_id": mid, "kind": "contract",
        "is_contract": str(row["kind"] or "") == "contract",
        "required": required_n, "approved": approved, "approved_count": len(approved),
        "vetoed": vetoed, "satisfied": len(approved) >= required_n and not vetoed,
    }


def _enrich_message_extras(conn: sqlite3.Connection, scope_id: str, d: dict[str, Any], reader: str = "") -> None:
    """Attach Board 2.0 mention/cc, reaction, contract/handoff/huddle and delivery fields to a message dict."""
    mid = int(d.get("id") or 0)
    mentions = _parse_json_list(d.get("mentions_json"))
    cc_mentions = _parse_json_list(d.get("cc_mentions_json"))
    read_by = _parse_json_dict(d.get("read_by_json"))
    acted_by = _parse_json_dict(d.get("acted_by_json"))
    d["mentions"] = mentions
    d["cc_mentions"] = cc_mentions
    d["read_by"] = read_by
    d["acted_by"] = acted_by
    d["thread_kind"] = str(d.get("thread_kind") or "")
    d["channel"] = str(d.get("channel") or _b.DEFAULT_CHANNEL)
    try:
        reacts = _reaction_rows(conn, scope_id, mid) if mid > 0 else []
    except Exception:
        reacts = []
    counts = {k: 0 for k in REACTION_KINDS}
    for r in reacts:
        key = str(r.get("reaction") or "")
        if key in counts:
            counts[key] += 1
    d["reactions"] = reacts
    d["reaction_counts"] = counts
    state = _delivery_state_from_parts(
        acted=bool(acted_by),
        read=bool(read_by),
        reacted=[r.get("reaction") for r in reacts],
        resolved=bool(d.get("resolved_ts")),
        steer_delivered=bool(d.get("steer_delivered_ts")),
    )
    d["delivery_state"] = state
    d["delivery_badge"] = delivery_badge(state)
    d["delivery"] = {"state": state, "badge": delivery_badge(state)}
    kind = str(d.get("kind") or "").strip().lower()
    if kind == "handoff":
        files: list[str] = []
        artifact_ids: list[int] = []
        try:
            atts = json.loads(d.get("attachments_json") or "[]")
        except Exception:
            atts = []
        for att in atts if isinstance(atts, list) else []:
            if not isinstance(att, dict):
                continue
            path = str(att.get("source_path") or att.get("path") or att.get("uri") or att.get("name") or "").strip()
            if path and path not in files:
                files.append(path)
            try:
                aid = int(att.get("artifact_id") or 0)
            except Exception:
                aid = 0
            if aid > 0 and aid not in artifact_ids:
                artifact_ids.append(aid)
        d["handoff"] = {"to": str(d.get("to_session") or ""), "files": files, "artifact_ids": artifact_ids}
    if kind == "contract":
        try:
            d["contract"] = contract_status(conn, scope_id, mid)
        except Exception:
            d["contract"] = {"approved": [], "vetoed": [], "required": 1, "satisfied": False}
    tid = str(d.get("thread_id") or "")
    if tid and d.get("thread_kind") == "huddle":
        try:
            hs = huddle_status(conn, scope_id, tid)
            d["huddle_status"] = {"turns": hs["turns"], "max_turns": hs["max_turns"],
                                  "remaining": hs["remaining"], "unlimited": hs["unlimited"], "full": hs["full"]}
            d["huddle_max_turns"] = hs["max_turns"]
        except Exception:
            pass


def scope_log(conn: sqlite3.Connection, scope_id: str, *, style: str = "concise", limit: int = 100) -> list[str]:
    """Render the board log as concise one-liners or the technical audit log."""
    lim = max(1, min(int(limit or 100), 1000))
    rows = conn.execute(
        "SELECT * FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT ?", (scope_id, lim)
    ).fetchall()
    rows = list(reversed(rows))
    lines: list[str] = []
    for r in rows:
        d = dict(r)
        seq = int(d.get("board_seq") or 0) or int(d.get("id") or 0)
        sender = str(d.get("sender_name") or d.get("sender_session") or "system").lstrip("@")
        kind = str(d.get("kind") or "info")
        body = " ".join(str(d.get("body") or "").split())
        counts = reaction_counts(conn, scope_id, int(d.get("id") or 0))
        reacts = ",".join(f"{k}={v}" for k, v in counts.items() if v)
        delivery = message_delivery_state(conn, scope_id, int(d.get("id") or 0))
        if str(style or "").lower() == "technical":
            atts = _parse_json_list(d.get("attachments_json"))
            lines.append(
                f"#{seq} id={int(d.get('id') or 0)} kind={kind} channel=#{d.get('channel') or _b.DEFAULT_CHANNEL} "
                f"from={d.get('sender_session') or ''} name=@{sender} to={d.get('to_session') or '-'} "
                f"thread={d.get('thread_id') or '-'} thread_kind={d.get('thread_kind') or '-'} "
                f"mentions={_parse_json_list(d.get('mentions_json'))} cc={_parse_json_list(d.get('cc_mentions_json'))} "
                f"reactions={{{reacts}}} delivery={delivery['badge']} attachments={len(atts)} ts={float(d.get('ts') or 0):.3f} "
                f"body={body[:160]}"
            )
        else:
            short = body[:72] + ("…" if len(body) > 72 else "")
            extra = f" · {reacts}" if reacts else ""
            if d.get("thread_kind"):
                extra += f" · {d.get('thread_kind')}"
            if delivery["state"] != "posted":
                extra += f" · {delivery['badge']}"
            lines.append(f"#{seq} @{sender} [{kind}] {short}{extra}".rstrip())
    return lines


render_scope_log = scope_log


def board_channel_catalog(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    """Known board channels plus observed scoped/workstream channels with message counts."""
    counts: dict[str, int] = {ch: 0 for ch in BOARD_CHANNELS}
    rows = conn.execute(
        "SELECT COALESCE(NULLIF(channel,''), ?) AS ch, COUNT(*) AS n FROM messages WHERE scope_id=? GROUP BY ch",
        (str(_b.DEFAULT_CHANNEL), scope_id),
    ).fetchall()
    for r in rows:
        ch = str(r["ch"] or _b.DEFAULT_CHANNEL)
        counts[ch] = int(r["n"] or 0)
    pref = {"main": 0, "general": 0, "announcements": 1, "contracts": 2, "chore": 3}
    return [
        {"channel": ch, "count": int(n), "board_channel": ch in BOARD_CHANNELS}
        for ch, n in sorted(counts.items(), key=lambda kv: (pref.get(kv[0], 4), kv[0]))
    ]


def wrap_synthesis(conn: sqlite3.Connection, scope_id: str, *, limit: int = 6) -> dict[str, Any]:
    """Read-only 30s wrap-up synthesis behind ``/swarm wrap`` (counts, open work, recent board lines)."""
    scope = _b.scope_get(conn, scope_id) if scope_id else None
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found"}
    lim = max(1, min(int(limit or 6), 50))
    kind_rows = conn.execute(
        "SELECT kind, COUNT(*) AS n FROM messages WHERE scope_id=? GROUP BY kind", (scope_id,)
    ).fetchall()
    kinds = {str(r["kind"] or "info"): int(r["n"] or 0) for r in kind_rows}
    step_rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM steps WHERE scope_id=? GROUP BY status", (scope_id,)
    ).fetchall()
    steps = {str(r["status"] or ""): int(r["n"] or 0) for r in step_rows}
    open_steps = [
        dict(r) for r in conn.execute(
            "SELECT step_id, name, status, child_session FROM steps WHERE scope_id=? "
            "AND status IN ('pending','active','waiting','blocked') ORDER BY step_id ASC LIMIT ?",
            (scope_id, lim),
        ).fetchall()
    ]
    members = [
        dict(r) for r in conn.execute(
            "SELECT role_name, role_profile, child_session, state FROM roster "
            "WHERE scope_id=? AND state!='retired' ORDER BY started_ts ASC",
            (scope_id,),
        ).fetchall()
    ]
    recent_rows = conn.execute(
        "SELECT * FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT ?", (scope_id, lim)
    ).fetchall()
    recent: list[dict[str, Any]] = []
    for r in reversed(recent_rows):
        d = dict(r)
        _enrich_message_extras(conn, scope_id, d)
        recent.append({
            "seq": int(d.get("board_seq") or 0) or int(d.get("id") or 0),
            "id": int(d.get("id") or 0),
            "sender": d.get("sender_name") or d.get("sender_session") or "system",
            "kind": d.get("kind") or "info",
            "channel": d.get("channel") or _b.DEFAULT_CHANNEL,
            "body": " ".join(str(d.get("body") or "").split())[:240],
            "delivery_state": d.get("delivery_state"),
            "reaction_counts": d.get("reaction_counts"),
        })
    total_msgs = sum(kinds.values())
    parts = [f"Wrap-up {scope_id}: {total_msgs} message(s)"]
    if kinds:
        parts.append("kinds=" + ",".join(f"{k}:{v}" for k, v in sorted(kinds.items())))
    if steps:
        parts.append("steps=" + ",".join(f"{k}:{v}" for k, v in sorted(steps.items())))
    if members:
        parts.append("members=" + ", ".join(
            f"@{m.get('role_name') or m.get('child_session')}" for m in members[:8]
        ))
    if open_steps:
        parts.append("open=" + "; ".join(f"#{s['step_id']} {s['name']} [{s['status']}]" for s in open_steps))
    return {
        "ok": True, "scope_id": scope_id, "summary": " | ".join(parts),
        "kind_counts": kinds, "step_counts": steps, "open_steps": open_steps,
        "members": members, "recent": recent, "message_count": total_msgs, "wrap_seconds": 30,
    }


def post_wrap_summary(conn: sqlite3.Connection, scope_id: str, by_session: str = "", *, pin: bool = True) -> dict[str, Any]:
    """Synthesize and optionally pin the wrap-up summary on the scope board."""
    syn = wrap_synthesis(conn, scope_id)
    if not syn.get("ok"):
        return syn
    sender = by_session or str((_b.scope_get(conn, scope_id) or {}).get("owner_session") or "owner")
    try:
        ref = post_msg(
            conn, scope_id, sender, _resolve_sender_name(conn, scope_id, sender),
            "status", str(syn["summary"])[:_b.MAX_BODY], pin=pin, parse_mentions=False,
        )
    except Exception as exc:
        return {**syn, "posted": False, "post_error": str(exc)}
    return {**syn, "posted": True, "message_id": int(ref), "board_seq": ref.board_seq}

# ── Authority-aware escalation routing ──────────────────────────────────────
#: Pyramid rungs, indexed by the *rank of the audience*: 0 self/peer, 1 worker→lead,
#: 2 lead→coordinator, 3 coordinator→Primary, 4 Primary→human. Because a rung's level
#: is the audience rank, `hive_escalate(up)` is exactly ``level + 1`` — never a skip.
AUTHORITY_RANKS: dict[str, int] = {"worker": 0, "lead": 1, "coordinator": 2, "primary": 3, "human": 4}
AUDIENCE_BY_LEVEL: dict[int, str] = {0: "", 1: "lead", 2: "coordinator", 3: "primary", 4: "human"}
#: Aliases that mean "the next authority", never the human and — while an internal lead or
#: coordinator is alive — never the root Primary either.
AUTHORITY_ALIASES = frozenset({"owner", "primary", "human", "lead", "coordinator"})
HUMAN_LEVEL = 4


class EscalationAuthorityError(PermissionError):
    """Typed authority mismatch: the caller may not resolve the escalation it targeted.

    A bare ``PermissionError`` surfaced at the tool layer as ``internal error: …`` and told
    nobody who *could* answer. This subclass carries the required rung so ``hive_post`` and
    ``hive_escalate`` can return ``insufficient_authority`` JSON instead.
    """

    code = "insufficient_authority"

    def __init__(
        self,
        message: str,
        *,
        scope_id: str = "",
        message_id: int = 0,
        step_id: int = 0,
        required_audience: str = "",
        required_level: int = 0,
        required_session: str = "",
    ) -> None:
        super().__init__(str(message))
        self.scope_id = str(scope_id or "")
        self.message_id = int(message_id or 0)
        self.step_id = int(step_id or 0)
        self.required_audience = str(required_audience or "")
        self.required_level = int(required_level or 0)
        self.required_session = str(required_session or "")

    def payload(self) -> dict[str, Any]:
        """JSON body for the tool layer: what was refused and which rung may resolve it."""
        out: dict[str, Any] = {
            "ok": False,
            "error": str(self),
            "error_code": self.code,
            "code": self.code,
            "retryable": False,
            "required_audience": self.required_audience,
            "required_level": int(self.required_level),
        }
        if self.scope_id:
            out["scope_id"] = self.scope_id
        if self.message_id:
            out["message_id"] = int(self.message_id)
        if self.step_id:
            out["step_id"] = int(self.step_id)
        if self.required_session:
            out["required_session"] = self.required_session
        who = self.required_audience or "the holding authority"
        out["hint"] = (
            f"Only {who} can resolve this ask. Escalate it one rung with "
            f"hive_escalate(action='up') or let {who} answer it."
        )
        return out


def _required_rung(
    conn: sqlite3.Connection,
    scope_id: str,
    holder: str,
    audience: str,
) -> tuple[str, int]:
    """Best-effort (audience, level) of the authority that actually holds an escalation."""
    aud = str(audience or "").strip().lower()
    if aud in AUTHORITY_RANKS:
        return aud, int(AUTHORITY_RANKS[aud])
    rank = AUTHORITY_RANKS.get(sender_authority(conn, scope_id, holder), 0) if holder else 0
    if rank <= 0:
        return "primary", 3
    return AUDIENCE_BY_LEVEL.get(rank, "coordinator") or "coordinator", rank


def _canon_session(conn: sqlite3.Connection, scope_id: str, session_id: str) -> str:
    """Canonical (roster child_session) form of a live session, else the raw value."""
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    row = _b.member_row(conn, scope_id, sid)
    return str(row["child_session"]) if row and row.get("child_session") else sid


def _role_profile_for_scope(conn: sqlite3.Connection, scope: dict[str, Any], session_id: str) -> str:
    """Role profile of a session as seen from ``scope``, walking ancestors for scope owners."""
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    cur: dict[str, Any] | None = scope
    seen: set[str] = set()
    while cur:
        cur_id = str(cur.get("scope_id") or "")
        if not cur_id or cur_id in seen:
            break
        seen.add(cur_id)
        row = conn.execute(
            "SELECT role_profile FROM roster WHERE scope_id=? AND child_session=? LIMIT 1",
            (cur_id, sid),
        ).fetchone()
        if row is not None and str(row["role_profile"] or "").strip():
            return str(row["role_profile"]).strip().lower()
        parent_id = str(cur.get("parent_scope_id") or "")
        cur = _b.scope_get(conn, parent_id) if parent_id else None
    return ""


def sender_authority(conn: sqlite3.Connection, scope_id: str, session_id: str) -> str:
    """Classify a sender as ``worker`` | ``lead`` | ``coordinator`` | ``primary`` in ``scope_id``."""
    sid = _canon_session(conn, scope_id, session_id)
    if not sid:
        return "worker"
    scope = _b.scope_get(conn, scope_id) or {}
    root_id = str(scope.get("root_swarm_id") or scope_id)
    root = _b.scope_get(conn, root_id) or scope
    if sid == str(root.get("owner_session") or "").strip():
        return "primary"
    owner = str(scope.get("owner_session") or "").strip()
    if owner and sid == owner:
        return "lead" if _role_profile_for_scope(conn, scope, sid) == "lead" else "coordinator"
    prof = _role_profile_for_scope(conn, scope, sid)
    if prof in ("lead", "coordinator"):
        return prof
    # A parent/ancestor owner acting in a child scope keeps its managing rank.
    cur, seen = scope, set()
    while cur:
        parent_id = str(cur.get("parent_scope_id") or "")
        if not parent_id or parent_id in seen:
            break
        seen.add(parent_id)
        parent = _b.scope_get(conn, parent_id) or {}
        if sid == str(parent.get("owner_session") or "").strip():
            return "lead" if _role_profile_for_scope(conn, parent, sid) == "lead" else "coordinator"
        cur = parent
    return "worker"


def authority_chain(
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str,
    *,
    full: bool = False,
) -> list[dict[str, Any]]:
    """Ordered authority rungs above ``session_id`` (nearest first), one entry per level.

    Each rung is ``{level, audience, session, scope_id}``. ``full=True`` drops the
    sender-rank filter so ``hive_escalate(up)`` can climb the escalation's own ladder
    (the caller of ``up`` is not necessarily the original asker).

    The root Primary rung (level 3, still internal) is deferred until the whole chain has
    been scanned: a worker/lead may reach it only when no live lead/coordinator rung sits
    above them. In a leaderless flat scope the Primary *is* the next authority, and parking
    on an empty coordinator rung would strand the ask with nobody to wake.
    """
    scope = _b.scope_get(conn, scope_id)
    if scope is None:
        return []
    sender = _canon_session(conn, scope_id, session_id)
    rank = -1 if full else AUTHORITY_RANKS.get(sender_authority(conn, scope_id, sender), 0)
    rungs: list[dict[str, Any]] = []
    seen: set[str] = {sender} if sender else set()
    primary_targets: list[tuple[str, str]] = []

    def _add(level: int, audience: str, sess: str, sid: str) -> None:
        if level <= rank:
            return
        real = str(sess or "").strip()
        if real:
            if real in seen:
                return
        elif any(r["level"] == level and r["audience"] == audience and not r["session"] for r in rungs):
            return
        rungs.append({"level": int(level), "audience": audience, "session": real, "scope_id": str(sid or scope_id)})
        if real:
            seen.add(real)

    def _defer_primary(sess: str, sid: str) -> None:
        """Collect the root-Primary rung; whether it is reachable is decided after the scan."""
        real = str(sess or "").strip()
        if real and real in seen:
            return
        entry = (real, str(sid or scope_id))
        if entry not in primary_targets:
            primary_targets.append(entry)

    cur: dict[str, Any] | None = scope
    seen_scopes: set[str] = set()
    while cur is not None:
        cur_id = str(cur.get("scope_id") or "")
        if not cur_id or cur_id in seen_scopes:
            break
        seen_scopes.add(cur_id)
        owner = str(cur.get("owner_session") or "").strip()
        if owner:
            if int(cur.get("depth") or 0) == 0:
                _defer_primary(owner, cur_id)
            elif _role_profile_for_scope(conn, cur, owner) == "lead":
                _add(1, "lead", owner, cur_id)
            else:
                _add(2, "coordinator", owner, cur_id)
        for row in conn.execute(
            "SELECT child_session, role_profile FROM roster WHERE scope_id=? AND state!='retired' "
            "ORDER BY (state IN ('active','waiting','idle','sleeping','spawning')) DESC, started_ts DESC, rowid DESC",
            (cur_id,),
        ).fetchall():
            prof = str(row["role_profile"] or "").strip().lower()
            child = str(row["child_session"] or "").strip()
            if prof == "lead":
                _add(1, "lead", child, cur_id)
            elif prof == "coordinator":
                _add(2, "coordinator", child, cur_id)
        parent_id = str(cur.get("parent_scope_id") or "")
        cur = _b.scope_get(conn, parent_id) if parent_id else None
    root = _b.scope_get(conn, str(scope.get("root_swarm_id") or scope_id)) or scope
    _defer_primary(str(root.get("owner_session") or ""), str(root.get("scope_id") or scope_id))
    # A live lead/coordinator rung always outranks the Primary; without one the Primary is
    # the next authority (level 3, internal — only a Primary mints the level-4 human rung).
    has_internal = any(int(r["level"]) <= 2 and r["session"] for r in rungs)
    if full or rank >= 2 or not has_internal:
        for sess, sid in primary_targets:
            if any(int(r["level"]) == 3 and r["audience"] == "primary" for r in rungs):
                break
            rungs.append({"level": 3, "audience": "primary", "session": sess, "scope_id": sid})
            if sess:
                break
    if full or rank >= 3:
        rungs.append({
            "level": HUMAN_LEVEL, "audience": "human", "session": "",
            "scope_id": str(root.get("scope_id") or scope_id),
        })
    elif not any(r["session"] for r in rungs):
        # No reachable authority at all (no lead/coordinator and no Primary owner): park at the
        # coordinator rung with no target. Never the main chat, and never the human rung.
        rungs.append({"level": 2, "audience": "coordinator", "session": "", "scope_id": scope_id})
    rungs.sort(key=lambda r: int(r["level"]))
    return rungs


def escalation_ladder(conn: sqlite3.Connection, scope_id: str, session_id: str) -> list[dict[str, Any]]:
    """Full ladder (lead → coordinator → Primary → human) used by ``hive_escalate(up)``."""
    return authority_chain(conn, scope_id, session_id, full=True)


def next_authority(conn: sqlite3.Connection, scope_id: str, session_id: str, want: str = "") -> dict[str, Any]:
    """Resolve ``@owner``/``@primary``/``@human`` to the lowest unresolved authority above the sender.

    The human is not a member: only a Primary sender resolves to the level-4 human rung, and
    that rung carries no session. Workers/leads reach the root Primary session only when no
    internal lead/coordinator exists above them (a leaderless flat scope) — still level 3.
    """
    want_s = str(want or "").strip().lstrip("@").strip().lower()
    sender = _canon_session(conn, scope_id, session_id)
    rank = AUTHORITY_RANKS.get(sender_authority(conn, scope_id, sender), 0)
    if rank >= 3 and want_s in ("", "auto", "owner", "primary"):
        return {"level": 0, "audience": "", "session": sender, "scope_id": scope_id,
                "self": True, "clamped": False, "requested": want_s}
    rungs = authority_chain(conn, scope_id, sender)
    if not rungs:
        return {"level": 0, "audience": "", "session": sender, "scope_id": scope_id,
                "self": True, "clamped": False, "requested": want_s}
    pick: dict[str, Any] | None = None
    if want_s in ("lead", "coordinator"):
        pick = next((r for r in rungs if r["audience"] == want_s and r["session"]), None)
    elif want_s == "primary":
        pick = next((r for r in rungs if r["audience"] == "primary"), None)
    pick = pick or rungs[0]
    nominal = {"owner": 3, "primary": 3, "human": HUMAN_LEVEL, "coordinator": 2, "lead": 1}.get(want_s)
    clamped = bool(nominal) and (
        int(pick["level"]) < int(nominal)
        or (not pick["session"] and want_s in ("owner", "primary", "human"))
    )
    return {
        "level": int(pick["level"]),
        "audience": str(pick["audience"]),
        "session": str(pick["session"] or ""),
        "scope_id": str(pick["scope_id"]),
        "self": False,
        "clamped": clamped,
        "requested": want_s,
    }


def clamp_target(
    conn: sqlite3.Connection,
    scope_id: str,
    sender_session: str,
    target_session: str | None,
    *,
    requested: str = "",
) -> dict[str, Any]:
    """Clamp one resolved addressee to the sender's next authority.

    Applies to authority aliases (``owner``/``primary``/``human``) and to an explicit
    root-Primary session from a worker/lead, so a clamped label can never coexist with an
    unauthorized wake of the main chat. A leaderless scope legitimately clamps to the Primary.
    """
    raw = str(target_session or "").strip()
    out: dict[str, Any] = {"session": raw, "audience": "", "level": 0, "clamped": False,
                           "authority": False, "requested": requested or raw}
    if not raw:
        return out
    low = raw.lstrip("@").strip().lower()
    if low in AUTHORITY_ALIASES:
        res = next_authority(conn, scope_id, sender_session, low)
        out.update({
            "session": "" if res.get("self") else str(res.get("session") or ""),
            "audience": str(res.get("audience") or ""),
            "level": int(res.get("level") or 0),
            "clamped": bool(res.get("clamped")) or bool(res.get("self")),
            "authority": True,
        })
        return out
    scope = _b.scope_get(conn, scope_id) or {}
    root = _b.scope_get(conn, str(scope.get("root_swarm_id") or scope_id)) or scope
    root_owner = str(root.get("owner_session") or "").strip()
    if root_owner and _canon_session(conn, scope_id, raw) == root_owner:
        rank = AUTHORITY_RANKS.get(sender_authority(conn, scope_id, sender_session), 0)
        if rank < 3:
            res = next_authority(conn, scope_id, sender_session, "auto")
            out.update({
                "session": str(res.get("session") or ""),
                "audience": str(res.get("audience") or ""),
                "level": int(res.get("level") or 0),
                "clamped": True,
            })
            return out
        out.update({"audience": "primary", "level": 3})
    return out


def clamped_roster_names(
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str,
    names: dict[str, str] | None = None,
) -> dict[str, str]:
    """Roster alias map whose authority aliases point at the sender's next authority.

    ``@owner``/``@primary``/``@human`` therefore resolve to the lead, else the coordinator,
    else the root Primary (leaderless scope), for a worker; to the coordinator, else the
    Primary, for a lead; to the Primary for a coordinator; and are dropped for the Primary
    (a self-mention is not a wake). ``@all``/``@#channel`` and role-name mentions are untouched.
    """
    base = dict(names) if names else dict(_roster_names(conn, scope_id))
    for alias in ("owner", "primary", "human"):
        base.pop(alias, None)
    try:
        res = next_authority(conn, scope_id, session_id, "auto")
    except Exception:
        return base
    target = str(res.get("session") or "")
    if res.get("self") or not target:
        return base
    for alias in ("owner", "primary", "human"):
        base[alias] = target
    return base


def escalation_level(esc: Any) -> int:
    """Read the escalation rung from an escalation record (explicit ``level``, else audience)."""
    data = esc if isinstance(esc, dict) else {}
    try:
        level = int(data.get("level") or 0)
    except Exception:
        level = 0
    if level > 0:
        return min(level, HUMAN_LEVEL)
    aud = str(data.get("audience") or "").strip().lower()
    return {"human": HUMAN_LEVEL, "primary": 3, "coordinator": 2, "lead": 1}.get(aud, 0)



def _resolve_sender_name(
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str,
    *,
    scope: dict[str, Any] | None = None,
    member: dict[str, Any] | None = None,
) -> str:
    """Resolve human-readable sender label from roster or scope owner before [-8:] fallback."""
    sid = (session_id or "").strip()
    if not sid:
        return "system"
    m = member if member is not None else _b.member_row(conn, scope_id, sid)
    if m and (m.get("role_name") or "").strip():
        return str(m["role_name"]).strip()
    sc = scope if scope is not None else _b.scope_get(conn, scope_id)
    if sc:
        if sid == str(sc.get("owner_session") or ""):
            return "coordinator" if int(sc.get("depth") or 0) > 0 else "primary"
        root_id = str(sc.get("root_swarm_id") or "")
        if root_id and root_id != scope_id:
            root = _b.scope_get(conn, root_id)
            if root and sid == str(root.get("owner_session") or ""):
                return "primary"
        if sc.get("parent_scope_id"):
            parent = _b.scope_get(conn, str(sc["parent_scope_id"]))
            if parent and sid == str(parent.get("owner_session") or ""):
                return "coordinator" if int(parent.get("depth") or 0) > 0 else "primary"
        if root_id:
            tm = _b.roster_find_in_tree(conn, root_id, sid)
            if tm and (tm.get("role_name") or "").strip():
                return str(tm["role_name"]).strip()
    return sid[-8:]

class MsgRef(int):
    """int subclass holding internal message id while exposing per-root board_seq and dict access."""
    board_seq: int

    def __new__(cls, msg_id: int, board_seq: int = 0) -> "MsgRef":
        obj = super().__new__(cls, int(msg_id))
        obj.board_seq = int(board_seq or msg_id)
        return obj

    @property
    def id(self) -> int:
        return int(self)

    def __getitem__(self, key: str) -> int:
        if key == "id":
            return int(self)
        if key == "board_seq":
            return self.board_seq
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key == "id":
            return int(self)
        if key == "board_seq":
            return self.board_seq
        return default

    def __contains__(self, key: object) -> bool:
        return key in ("id", "board_seq")

def board_seq_for_msg(conn: sqlite3.Connection, msg_id: int) -> int:
    """Return per-root board_seq for an internal message id."""
    if int(msg_id or 0) <= 0:
        return 0
    row = conn.execute("SELECT board_seq FROM messages WHERE id=?", (int(msg_id),)).fetchone()
    return int(row["board_seq"] or msg_id) if row else 0

def board_head_seq(conn: sqlite3.Connection, scope_id: str) -> int:
    """Return highest per-root board_seq (1..N) across a swarm tree."""
    sc = _b.scope_get(conn, scope_id)
    root_id = str(sc.get("root_swarm_id") or scope_id) if sc else scope_id
    row = conn.execute(
        "SELECT COALESCE(MAX(CASE WHEN m.board_seq>0 THEN m.board_seq ELSE m.id END), 0) AS n"
        " FROM messages m LEFT JOIN scopes s ON m.scope_id=s.scope_id"
        " WHERE COALESCE(NULLIF(s.root_swarm_id, ''), m.scope_id)=?",
        (root_id,),
    ).fetchone()
    return int(row["n"]) if row else 0

def _normalize_attachments(raw: Any) -> list[dict[str, Any]]:
    if not raw or not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        desc: dict[str, Any] = {}
        for k in ("artifact_id", "sha256", "kind", "name", "mime", "bytes", "path", "uri", "source_path", "caption"):
            if k in item and item[k] not in (None, ""):
                desc[k] = int(item[k]) if k in ("artifact_id", "bytes") else str(item[k])
        if desc:
            out.append(desc)
    return out

def _next_board_seq(conn: sqlite3.Connection, root_id: str) -> int:
    """O(1) monotonic board_seq allocator backed by scope_counters (seeds once from legacy messages if absent)."""
    now = _b._now()
    if _b._SQLITE_HAS_RETURNING:
        row = conn.execute(
            "UPDATE scope_counters SET next_board_seq = next_board_seq + 1, updated_ts = ?"
            " WHERE root_swarm_id = ? RETURNING next_board_seq",
            (now, root_id),
        ).fetchone()
        if row is not None:
            return int(row[0])
    else:
        cur = conn.execute(
            "UPDATE scope_counters SET next_board_seq = next_board_seq + 1, updated_ts = ? WHERE root_swarm_id = ?",
            (now, root_id),
        )
        if int(cur.rowcount or 0) == 1:
            row = conn.execute("SELECT next_board_seq FROM scope_counters WHERE root_swarm_id = ?", (root_id,)).fetchone()
            if row is not None:
                return int(row[0])
    # First-time seed from legacy messages for this root_swarm_id
    legacy_row = conn.execute(
        "SELECT COALESCE(MAX(m.board_seq), 0) AS n FROM messages m LEFT JOIN scopes s ON m.scope_id=s.scope_id"
        " WHERE COALESCE(NULLIF(s.root_swarm_id, ''), m.scope_id)=?",
        (root_id,),
    ).fetchone()
    seed_val = int(legacy_row["n"] if legacy_row else 0) + 1
    conn.execute(
        "INSERT INTO scope_counters(root_swarm_id, next_board_seq, claims_version, updated_ts) VALUES(?, ?, 0, ?)"
        " ON CONFLICT(root_swarm_id) DO UPDATE SET next_board_seq = MAX(scope_counters.next_board_seq, excluded.next_board_seq - 1) + 1, updated_ts = excluded.updated_ts",
        (root_id, seed_val, now),
    )
    row = conn.execute("SELECT next_board_seq FROM scope_counters WHERE root_swarm_id = ?", (root_id,)).fetchone()
    return int(row[0]) if row is not None else seed_val


def post_msg(conn: sqlite3.Connection, scope_id: str, sender_session: str, sender_name: str, kind: str, body: str,
             *, to_session: str | None = None, channel: str = DEFAULT_CHANNEL, verdict_of_step: int = 0,
             verdict_of_attempt: int = 0, audience: str = "", parse_mentions: bool = True,
             attachments: list[dict[str, Any]] | None = None, reply_to: int = 0, thread_id: str = "",
             urgency: str = "normal", pin: bool = False, wake_target: bool = True,
             clamp_targets: bool = True, mentions: Any = None, cc: Any = None,
             thread_kind: str = "", huddle_max_turns: int | None = None) -> MsgRef:
    if kind not in ALL_MESSAGE_KINDS:
        raise ValueError(f"kind must be one of {', '.join(ALL_MESSAGE_KINDS)}")
    att_list = _normalize_attachments(attachments)
    raw_body = (body or "").strip()
    if not raw_body and not att_list:
        raise ValueError("body is required when no attachments are provided")
    if not raw_body and att_list:
        names = ", ".join(str(a.get("name") or a.get("kind") or "attachment") for a in att_list[:4])
        raw_body = f"Attached {len(att_list)} item(s): {names}"
    aud = (audience or "").strip().lower()
    if aud not in _b.AUDIENCES:
        raise ValueError(f"invalid audience {audience!r}")
    urg = (urgency or "normal").strip().lower()
    if urg not in _b.URGENCIES:
        raise ValueError(f"invalid urgency {urgency!r}")
    reply_id = max(0, int(reply_to or 0))
    req_thread = (thread_id or "").strip()[:128]
    pinned_int = 1 if pin else 0
    wake_exempt_int = 0 if wake_target else 1
    # B-04: Hoist >MAX_BODY CAS spill OUTSIDE BEGIN IMMEDIATE and resolve root_owner so blobs land in owner partition.
    pre_stored_body = raw_body
    pre_spill_desc: dict[str, Any] | None = None
    if len(raw_body) > _b.MAX_BODY:
        pre_scope = _b.scope_get(conn, scope_id)
        if pre_scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        pre_root_id = str(pre_scope.get("root_swarm_id") or scope_id)
        pre_root_owner = _b._scope_root_owner(conn, scope_id)
        pre_spill_desc = _b.blob_store_bytes(
            raw_body.encode("utf-8", errors="replace"),
            pre_root_id,
            ext=".md",
            kind="report",
            name="message_full.md",
            mime="text/markdown",
            caption=f"Full message body ({len(raw_body)} chars)",
            db_path=_b._conn_db_path(conn),
            owner_session=pre_root_owner,
        )
        keep_n = max(64, _b.MAX_BODY - 180)
        pre_stored_body = raw_body[:keep_n].rstrip() + f"\n\n[Body truncated at {keep_n} chars; full {len(raw_body)} chars stored in CAS {pre_spill_desc['sha256'][:12]}]"

    def _op() -> tuple[Any, ...]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        root_id = str(scope.get("root_swarm_id") or scope_id)
        stored_body = pre_stored_body
        local_atts = [dict(a) for a in att_list]
        if pre_spill_desc is not None:
            local_atts.append(dict(pre_spill_desc))
        chan = normalise_board_channel(channel)
        sm = _b.member_row(conn, scope_id, sender_session) if sender_session else None
        sender_ids = {x for x in (sender_session, str(sm["child_session"]) if sm else "") if x}
        eff_aud = aud
        names_map = clamped_roster_names(conn, scope_id, sender_session) if clamp_targets else _roster_names(conn, scope_id)
        mention_res = resolve_message_mentions(
            conn, scope_id,
            stored_body if parse_mentions else "",
            sender_session=sender_session,
            explicit_to="",
            mentions=mentions, cc=cc, names=names_map,
        )
        named = [x for x in mention_res["action_sessions"] if x not in sender_ids]
        named_chan = str(mention_res.get("channel") or "")
        if named_chan and chan == _b.DEFAULT_CHANNEL:
            chan = normalise_board_channel(named_chan)
        target = to_session or (named[0] if named else None)
        if target and clamp_targets:
            # Authority clamp: a rewritten addressee must not still wake the root Primary (or the human).
            clamp_res = clamp_target(conn, scope_id, sender_session, target)
            if clamp_res.get("authority") or clamp_res.get("clamped"):
                target = str(clamp_res.get("session") or "").strip() or None
                if int(clamp_res.get("level") or 0) > 0 and clamp_res.get("audience"):
                    eff_aud = str(clamp_res["audience"])
        if target:
            tm = _b.member_row(conn, scope_id, target)
            if tm is not None:
                if tm.get("state") == _b.STATE_RETIRED:
                    raise ValueError(f"addressee {target!r} is retired in scope {scope_id!r}")
                target = str(tm["child_session"])
            else:
                root = _b.scope_get(conn, str(scope["root_swarm_id"]))
                parent = _b.scope_get(conn, str(scope["parent_scope_id"])) if scope.get("parent_scope_id") else None
                owners = {x for x in (scope.get("owner_session"), root.get("owner_session") if root else None, parent.get("owner_session") if parent else None) if x}
                if target not in owners:
                    raise ValueError(f"addressee {target!r} is not a live member of scope {scope_id!r}")
        stored_mentions = list(dict.fromkeys([*named, *([str(target)] if target and target not in sender_ids else [])]))
        stored_cc = [s for s in mention_res["cc_sessions"] if s not in sender_ids and s not in stored_mentions]
        eff_thread = req_thread
        parent_thread_kind = ""
        if reply_id > 0 and not eff_thread:
            prow = conn.execute(
                "SELECT id, board_seq, thread_id, thread_kind FROM messages WHERE scope_id=? AND (id=? OR board_seq=?) ORDER BY (id=?) DESC LIMIT 1",
                (scope_id, reply_id, reply_id, reply_id),
            ).fetchone()
            if prow is not None:
                eff_thread = str(prow["thread_id"] or "").strip()[:128] or f"thread-{int(prow['board_seq'] or prow['id'])}"
                parent_thread_kind = str(prow["thread_kind"] or "")
            else:
                eff_thread = f"thread-{reply_id}"
        elif reply_id > 0:
            prow = conn.execute(
                "SELECT thread_kind FROM messages WHERE scope_id=? AND (id=? OR board_seq=?) ORDER BY (id=?) DESC LIMIT 1",
                (scope_id, reply_id, reply_id, reply_id),
            ).fetchone()
            if prow is not None:
                parent_thread_kind = str(prow["thread_kind"] or "")
        eff_kind = (thread_kind or "").strip().lower()[:32] or parent_thread_kind
        if not eff_kind and eff_thread:
            trow = conn.execute(
                "SELECT thread_kind FROM messages WHERE scope_id=? AND thread_id=? AND COALESCE(thread_kind,'')!='' LIMIT 1",
                (scope_id, eff_thread),
            ).fetchone()
            if trow is not None:
                eff_kind = str(trow["thread_kind"] or "")
        now = _b._now()
        bseq = _next_board_seq(conn, root_id)
        if eff_kind == "huddle":
            if not eff_thread:
                eff_thread = f"huddle-{bseq}"
            existing_h = conn.execute(
                "SELECT sender_session FROM messages WHERE scope_id=? AND thread_id=? ORDER BY id ASC",
                (scope_id, eff_thread),
            ).fetchall()
            participants = {str(r["sender_session"] or "") for r in existing_h if str(r["sender_session"] or "")}
            if sender_session:
                participants.add(str(sender_session))
            if len(participants) > 2:
                raise ValueError("huddle supports at most 2 agents")
            if existing_h:
                hmax = _huddle_max_turns_lookup(conn, scope_id, eff_thread)
            else:
                hmax = HUDDLE_MAX_TURNS_DEFAULT if huddle_max_turns is None else max(0, int(huddle_max_turns))
                _set_huddle_meta(conn, scope_id, eff_thread, hmax)
            if hmax > 0 and len(existing_h) >= hmax:
                raise ValueError(f"huddle turn cap reached ({len(existing_h)}/{hmax})")
        msg_id = int(conn.execute(
            "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, to_session, channel, verdict_of_step, verdict_of_attempt, ts, audience, board_seq, attachments_json, reply_to, thread_id, urgency, pinned, wake_exempt, thread_kind, mentions_json, cc_mentions_json, read_by_json, acted_by_json)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, sender_session or "", (sender_name or "")[:128], kind, stored_body, target, chan,
             int(verdict_of_step or 0), int(verdict_of_attempt or 0), now, eff_aud, bseq,
             json.dumps(local_atts, ensure_ascii=False), reply_id, eff_thread, urg, pinned_int, wake_exempt_int,
             eff_kind, json.dumps(stored_mentions, ensure_ascii=False), json.dumps(stored_cc, ensure_ascii=False),
             "{}", "{}"),
        ).lastrowid or 0)
        if str(chan).startswith("ws:"):
            for sub_sess in [sender_session, target, *stored_mentions, *stored_cc]:
                if sub_sess:
                    _subscribe_tx(conn, scope_id, str(sub_sess), str(chan))
        art_producer = sender_session or str(scope.get("owner_session") or "") or "system"
        atts_changed = False
        for idx, desc in enumerate(local_atts):
            if "artifact_id" not in desc and any(desc.get(k) for k in ("sha256", "path", "uri", "name")):
                akind = str(desc.get("kind") or "file").strip().lower()
                if akind not in _b.ARTIFACT_TYPES:
                    akind = "file"
                aname = str(desc.get("name") or f"attachment-{msg_id}-{idx}")[:128]
                art = _b.artifact_add(
                    conn,
                    scope_id,
                    art_producer,
                    aname,
                    type_value=akind,
                    body=str(desc.get("caption") or "")[:_b.MAX_ARTIFACT_BODY],
                    meta={"source": "message", "message_id": msg_id, "path": str(desc.get("path") or ""), "caption": str(desc.get("caption") or "")},
                    step_id=0,
                    attempt=1,
                    mime_type=str(desc.get("mime") or ""),
                    byte_size=int(desc.get("bytes") or 0),
                    sha256=str(desc.get("sha256") or ""),
                    uri=str(desc.get("uri") or ""),
                    message_id=msg_id,
                )
                desc["artifact_id"] = int(art["id"])
                if art.get("name"):
                    desc["name"] = str(art["name"])
                atts_changed = True
        if atts_changed:
            conn.execute("UPDATE messages SET attachments_json=? WHERE id=?", (json.dumps(local_atts, ensure_ascii=False), msg_id))
        if str(scope.get("state") or "open") != "open":
            conn.execute(
                "DELETE FROM messages WHERE scope_id=? AND NOT (kind='need_decision' AND resolved_ts IS NULL)"
                " AND id NOT IN (SELECT id FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT ?)",
                (scope_id, scope_id, _b.RETAIN_MESSAGES),
            )
        if sender_session:
            conn.execute("UPDATE roster SET last_seen_ts=? WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?))",
                         (now, scope_id, sender_session, sender_session))
        return MsgRef(msg_id, bseq), root_id, target, local_atts, eff_aud, stored_mentions, stored_cc, eff_thread, eff_kind, chan
    ref, root_id, target, final_atts, final_aud, event_mentions, event_cc, event_thread, event_tkind, event_chan = _b._run_immediate(conn, _op)
    _b._publish_scope_event(
        conn,
        "board.post",
        root_swarm_id=root_id,
        scope_id=scope_id,
        session_id=sender_session or "",
        payload={
            "scope_id": scope_id,
            "message_id": int(ref),
            "board_seq": ref.board_seq,
            "kind": kind,
            "channel": event_chan,
            "mentions": event_mentions,
            "cc": event_cc,
            "thread_id": event_thread,
            "thread_kind": event_tkind,
            "sender_name": (sender_name or "")[:128],
            "to_session": target,
            "audience": final_aud,
            "urgency": urg,
            "pinned": bool(pinned_int),
            "wake_exempt": bool(wake_exempt_int),
            "reply_to": reply_id,
            "attachments": final_atts,
        },
    )
    return ref

def mark_steer_delivered(conn: sqlite3.Connection, scope_id: str, msg_ids: list[int]) -> int:
    if not msg_ids:
        return 0
    n = int(_b._run_immediate(conn, lambda: int(conn.execute(
        f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND kind='steer' AND id IN ({','.join('?' * len(msg_ids))})",
        (_b._now(), scope_id, *[int(x) for x in msg_ids]),
    ).rowcount or 0)))
    if n:
        # OBS-09: every steer that actually reached a lane is the "human steering worked" metric.
        metric = getattr(_b, "record_scope_metric", None)
        if callable(metric):
            try:
                metric(conn, scope_id, "steers_delivered", inc=float(n))
            except Exception:
                pass
    return n

def is_ticket_resolved(
    conn: sqlite3.Connection | None,
    scope_id: str,
    ticket: int = 0,
    step_id: int = 0,
) -> bool:
    """True if an escalation ticket (need_decision message) or linked step escalation is resolved."""
    if conn is None or not scope_id:
        return False
    tid = int(ticket or 0)
    sid = int(step_id or 0)
    if tid <= 0 and sid <= 0:
        return False
    if tid > 0:
        try:
            mrow = conn.execute(
                "SELECT resolved_ts FROM messages WHERE scope_id=? AND kind='need_decision'"
                " AND (id=? OR board_seq=?) ORDER BY id DESC LIMIT 1",
                (scope_id, tid, tid),
            ).fetchone()
        except Exception:
            try:
                mrow = conn.execute(
                    "SELECT resolved_ts FROM messages WHERE scope_id=? AND kind='need_decision'"
                    " AND id=? LIMIT 1",
                    (scope_id, tid),
                ).fetchone()
            except Exception:
                mrow = None
        if mrow is not None and mrow["resolved_ts"] is not None:
            return True
    if sid > 0:
        try:
            srow = conn.execute(
                "SELECT escalation_json FROM steps WHERE scope_id=? AND step_id=? LIMIT 1",
                (scope_id, sid),
            ).fetchone()
        except Exception:
            srow = None
        if srow is not None:
            esc = _b._parse_meta(srow["escalation_json"])
            if isinstance(esc, dict) and esc:
                state_s = str(esc.get("state") or "").strip().lower()
                if state_s and state_s != "open":
                    return True
    return False


def unread_mentions_for(conn: sqlite3.Connection, scope_id: str, session_id: str, *, after_seq: int = 0, include_broadcast: bool = False) -> list[dict[str, Any]]:
    """Return unread direct/@mention messages for session_id (excludes @all unless include_broadcast=True)."""
    if not (scope_id and session_id):
        return []
    m = _b.member_row(conn, scope_id, session_id)
    canon = str(m["child_session"]) if m else session_id
    tip = str(m.get("tip_session_id") or "") if m else ""
    ids = tuple(dict.fromkeys(x for x in (canon, session_id, tip) if x))
    ph = ",".join("?" * len(ids))
    cur_row = conn.execute(f"SELECT COALESCE(MAX(last_read), 0) AS n FROM cursors WHERE scope_id=? AND child_session IN ({ph})", (scope_id, *ids)).fetchone()
    floor = max(int(after_seq or 0), int(cur_row["n"]) if cur_row else 0, int(m.get("last_wake_seq") or 0) if m else 0)
    rows = conn.execute(f"SELECT * FROM messages WHERE scope_id=? AND id>? AND COALESCE(wake_exempt, 0)=0 AND sender_session NOT IN ({ph}) ORDER BY id ASC",
                        (scope_id, floor, *ids)).fetchall()
    names = _roster_names(conn, scope_id)
    id_set = set(ids)
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        # v0.36.1 (Bug #5B): already-resolved need_decision tickets must not generate stale wakes.
        if str(d.get("kind") or "").strip().lower() == "need_decision" and d.get("resolved_ts") is not None:
            continue
        to_s = str(d.get("to_session") or "")
        mentions = set(_parse_json_list(d.get("mentions_json")))
        cc_mentions = set(_parse_json_list(d.get("cc_mentions_json")))
        hit = to_s in id_set if to_s else False
        if not hit and ((mentions | cc_mentions) & id_set):
            hit = True
        if not hit and not to_s:
            targets, bcast, _ = parse_mentions(str(d.get("body") or ""), names)
            hit = any(x in id_set for x in targets) or (include_broadcast and bcast)
        if hit:
            d["board_seq"] = int(d.get("board_seq") or 0) or int(d.get("id") or 0)
            out.append(d)
    return out

_UNREAD_FILTER = (
    "m.scope_id=? AND m.sender_session!=? AND (m.to_session IS NULL OR m.to_session='' OR m.to_session=?) "
    "AND ((m.kind='steer' AND m.steer_delivered_ts IS NULL) OR (m.kind!='steer' AND m.id > COALESCE(("
    "SELECT MAX(c.last_read) FROM cursors c WHERE c.scope_id=m.scope_id AND c.child_session=? AND (c.channel='*' OR c.channel=m.channel)), 0)))"
)

def head_seq(conn: sqlite3.Connection, scope_id: str) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) AS n FROM messages WHERE scope_id=?", (scope_id,)).fetchone()
    return int(row["n"]) if row else 0

def inbox_bounded(
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str,
    *,
    since_seq: int | None = None,
    before_seq: int | None = None,
    channel: str = DEFAULT_CHANNEL,
    limit: int = 40,
    advance: bool = True,
    preview_chars: int = PREVIEW_BODY_CHARS,
    max_chars: int = 0,
    compact: bool = False,
    thread_id: str | None = None,
    pinned_only: bool = False,
    min_urgency: str | None = None,
    kinds: list[str] | tuple[str, ...] | None = None,
    from_member: str | None = None,
) -> dict[str, Any]:
    """Bounded inbox read: defaults limit=40 (max 200), cursor/kinds/from_member/before_seq/max_chars/compact."""
    lim = max(1, min(int(limit or 40), 200))
    raw_ch = (channel or "").strip()
    chan = "" if raw_ch in ("", _b.CURSOR_ALL) else normalise_board_channel(raw_ch)
    m = _b.member_row(conn, scope_id, session_id) if session_id else None
    canon = str(m["child_session"]) if m else session_id
    # Board 2.0 visibility: direct addressee, any action @mention, or cc (inbox-linked, never a wake by itself).
    ids = tuple(dict.fromkeys(x for x in (
        canon, session_id, str(m.get("tip_session_id") or "") if m else "",
    ) if x))
    id_ph = ",".join("?" * len(ids))
    mention_match = (
        f"EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(m.mentions_json) THEN m.mentions_json ELSE '[]' END) je WHERE je.value IN ({id_ph}))"
        f" OR EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(m.cc_mentions_json) THEN m.cc_mentions_json ELSE '[]' END) je WHERE je.value IN ({id_ph}))"
    )
    vis_sql = (
        f"((m.to_session IS NULL OR m.to_session='' OR m.to_session IN ({id_ph}) OR {mention_match})"
        f" AND m.sender_session NOT IN ({id_ph}))"
    )
    vis_params: list[Any] = [*ids, *ids, *ids, *ids]
    extra_clauses, extra_params = "", []
    if thread_id:
        extra_clauses += " AND m.thread_id=?"
        extra_params.append(str(thread_id).strip()[:128])
    if pinned_only:
        extra_clauses += " AND COALESCE(m.pinned, 0)=1"
    if min_urgency:
        min_rank = _b._URGENCY_RANK.get(str(min_urgency).strip().lower(), 1)
        allowed_u = [u for u, r in _b._URGENCY_RANK.items() if r >= min_rank]
        extra_clauses += f" AND COALESCE(NULLIF(lower(m.urgency), ''), 'normal') IN ({','.join('?' * len(allowed_u))})"
        extra_params.extend(allowed_u)
    if kinds:
        clean_kinds = [str(k or "").strip().lower() for k in kinds if str(k or "").strip()]
        if clean_kinds:
            extra_clauses += f" AND lower(m.kind) IN ({','.join('?' * len(clean_kinds))})"
            extra_params.extend(clean_kinds)
    if from_member:
        fm_raw = str(from_member).strip()
        fm_clean = fm_raw.lstrip("@").strip()
        fm_m = _b.member_row(conn, scope_id, fm_raw) or _b.resolve_member(conn, scope_id, fm_clean)
        fm_ids = tuple(dict.fromkeys(x for x in (
            fm_raw, fm_clean,
            str(fm_m.get("child_session") or "") if fm_m else "",
            str(fm_m.get("tip_session_id") or "") if fm_m else "",
            str(fm_m.get("role_name") or "") if fm_m else "",
        ) if x))
        if fm_ids:
            ph_fm = ",".join("?" * len(fm_ids))
            extra_clauses += f" AND (m.sender_session IN ({ph_fm}) OR lower(m.sender_name)=lower(?))"
            extra_params.extend([*fm_ids, fm_clean])
    if before_seq is not None and int(before_seq) > 0:
        extra_clauses += " AND COALESCE(NULLIF(m.board_seq, 0), m.id) < ?"
        extra_params.append(int(before_seq))
    if since_seq is not None:
        seq_floor = max(0, int(since_seq))
        sql = (
            f"SELECT * FROM messages m WHERE m.scope_id=? AND {vis_sql}"
            " AND COALESCE(NULLIF(m.board_seq, 0), m.id) > ?"
            + (" AND m.channel=?" if chan else "")
            + extra_clauses
        )
        params: list[Any] = [scope_id, *vis_params, seq_floor] + ([chan] if chan else []) + extra_params
        order_by = " ORDER BY COALESCE(NULLIF(m.board_seq, 0), m.id) ASC, m.id ASC LIMIT ?"
    else:
        sql = (
            f"SELECT * FROM messages m WHERE m.scope_id=? AND {vis_sql}"
            " AND ((m.kind='steer' AND m.steer_delivered_ts IS NULL) OR (m.kind!='steer' AND m.id > COALESCE(("
            "SELECT MAX(c.last_read) FROM cursors c WHERE c.scope_id=m.scope_id AND c.child_session=? "
            "AND (c.channel='*' OR c.channel=m.channel)), 0)))"
            + (" AND m.channel=?" if chan else "")
            + extra_clauses
        )
        params = [scope_id, *vis_params, canon] + ([chan] if chan else []) + extra_params
        order_by = " ORDER BY m.id ASC LIMIT ?"
    rows = conn.execute(sql + order_by, (*params, lim + 1)).fetchall()
    has_more, msgs, steer_ids, max_non_steer = len(rows) > lim, [], [], 0
    max_by_ch: dict[str, int] = {}
    truncated_ids: list[int] = []
    budget_chars = max(0, int(max_chars or 0))
    used_chars = 0
    for r in rows[:lim]:
        d = dict(r)
        msg_id_int = int(d.get("id") or 0)
        bseq = int(d.get("board_seq") or 0) or msg_id_int
        d["board_seq"] = bseq
        raw_body = str(d.get("body") or "")
        compact_ws = " ".join(raw_body.split())
        d["truncated"] = len(compact_ws) > preview_chars
        d["preview"] = (compact_ws[: max(1, preview_chars - 3)].rstrip() + "...") if d["truncated"] else compact_ws
        try:
            atts = json.loads(d.get("attachments_json") or "[]")
            d["attachments"] = atts if isinstance(atts, list) else []
        except Exception:
            d["attachments"] = []
        art_ptr = 0
        cas_ptr = ""
        for att in d["attachments"]:
            if isinstance(att, dict):
                if not art_ptr and att.get("artifact_id"):
                    try:
                        art_ptr = int(att["artifact_id"])
                    except Exception:
                        pass
                if not cas_ptr and (att.get("cas_sha256") or att.get("sha256")):
                    cas_ptr = str(att.get("cas_sha256") or att.get("sha256") or "")
        d["pointer"] = {"seq": bseq, "id": msg_id_int, "artifact_id": art_ptr, "cas": cas_ptr}
        d["reply_to"] = int(d.get("reply_to") or 0)
        d["thread_id"] = str(d.get("thread_id") or "")
        d["urgency"] = str(d.get("urgency") or "normal")
        d["pinned"] = bool(int(d.get("pinned") or 0))
        if compact:
            d["body"] = ""
            d["body_omitted"] = True
            d["truncated"] = True
            truncated_ids.append(msg_id_int)
        elif budget_chars > 0:
            rem = budget_chars - used_chars
            if rem <= 0:
                d["body"] = ""
                d["body_omitted"] = True
                d["truncated"] = True
                truncated_ids.append(msg_id_int)
            elif len(raw_body) > rem:
                d["body"] = raw_body[: max(0, rem - 3)].rstrip() + ("..." if rem > 3 else "")
                d["body_omitted"] = True
                d["truncated"] = True
                truncated_ids.append(msg_id_int)
                used_chars = budget_chars
            else:
                d["body_omitted"] = False
                used_chars += len(raw_body)
        else:
            d["body_omitted"] = False
        _enrich_message_extras(conn, scope_id, d)
        msgs.append(d)
        if d["kind"] == "steer":
            steer_ids.append(msg_id_int)
        else:
            max_non_steer = max(max_non_steer, msg_id_int)
            m_ch = str(d.get("channel") or DEFAULT_CHANNEL).strip() or DEFAULT_CHANNEL
            if msg_id_int > max_by_ch.get(m_ch, 0):
                max_by_ch[m_ch] = msg_id_int
    if advance and msgs:
        read_ids = [int(m.get("id") or 0) for m in msgs if int(m.get("id") or 0) > 0]
        def _ack() -> None:
            if max_non_steer:
                _upsert_cur = (
                    "INSERT INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, ?, ?)"
                    " ON CONFLICT(scope_id, child_session, channel) DO UPDATE SET last_read=MAX(cursors.last_read, excluded.last_read)"
                )
                if chan:
                    conn.execute(_upsert_cur, (scope_id, canon, chan, max_non_steer))
                    # Keep '*' in lockstep when no unread message exists on another channel <= max_non_steer
                    # (eliminates stuck channel='*' cursors causing 13x duplicate unread wakes).
                    other_unread = conn.execute(
                        f"SELECT 1 FROM messages m WHERE m.scope_id=? AND COALESCE(m.channel, ?)!=?"
                        f" AND m.kind!='steer' AND {vis_sql} AND m.id<=?"
                        f" AND m.id > COALESCE((SELECT MAX(c.last_read) FROM cursors c WHERE c.scope_id=m.scope_id"
                        f"   AND c.child_session=? AND (c.channel='*' OR c.channel=m.channel)), 0)"
                        f" LIMIT 1",
                        (scope_id, DEFAULT_CHANNEL, chan, *vis_params, max_non_steer, canon),
                    ).fetchone()
                    if other_unread is None:
                        conn.execute(_upsert_cur, (scope_id, canon, _b.CURSOR_ALL, max_non_steer))
                else:
                    conn.execute(_upsert_cur, (scope_id, canon, _b.CURSOR_ALL, max_non_steer))
                    # Mirror '*' advance onto concrete channels returned (and DEFAULT_CHANNEL) so
                    # channel-joined readers (e.g. watchdog S4) never treat already-read mail as unread.
                    for ch_k, ch_seq in max_by_ch.items():
                        conn.execute(_upsert_cur, (scope_id, canon, ch_k, ch_seq))
                    if DEFAULT_CHANNEL not in max_by_ch:
                        conn.execute(_upsert_cur, (scope_id, canon, DEFAULT_CHANNEL, max_non_steer))
            if steer_ids:
                conn.execute(f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND id IN ({','.join('?' * len(steer_ids))})",
                             (_b._now(), scope_id, *steer_ids))
            # Board 2.0: a message actually rendered in a read receipt is Delivered for its sender.
            if canon:
                for rid in read_ids:
                    rrow = conn.execute(
                        "SELECT read_by_json FROM messages WHERE scope_id=? AND id=?", (scope_id, rid)
                    ).fetchone()
                    if rrow is not None:
                        conn.execute(
                            "UPDATE messages SET read_by_json=? WHERE scope_id=? AND id=?",
                            (_merge_actor_json(rrow["read_by_json"], canon), scope_id, rid),
                        )
        _b._run_immediate(conn, _ack)
    b_head = board_head_seq(conn, scope_id)
    next_since = int(msgs[-1]["board_seq"]) if msgs else (max(0, int(since_seq)) if since_seq is not None else b_head)
    return {
        "messages": msgs,
        "count": len(msgs),
        "has_more": has_more,
        "channel": chan or _b.CURSOR_ALL,
        "head_seq": head_seq(conn, scope_id),
        "board_head_seq": b_head,
        "next_since_seq": next_since,
        "truncated_ids": truncated_ids,
    }

def _resolve_non_human_escalations_tx(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    step_id: int = 0,
    target_sessions: tuple[str, ...] = (),
    msg_id: int = 0,
    by_session: str = "resolved",
    now: float = 0.0,
    unwait: bool = True,
    only_seen_or_escalations: bool = False,
    seen_floor: int = 0,
) -> int:
    """Atomically resolve open non-human need_decision rows AND matching step escalations inside an active transaction."""
    ts = now or _b._now()
    res_by = (by_session or "resolved")[:120]
    ids = tuple(dict.fromkeys(str(x).strip() for x in (target_sessions or ()) if str(x or "").strip()))
    resolved = 0
    step_rows = conn.execute("SELECT step_id, status, child_session, escalation_json FROM steps WHERE scope_id=? AND escalation_json IS NOT NULL", (scope_id,)).fetchall()
    linked_mids: list[int] = []
    for st in step_rows:
        esc = _b._parse_meta(st["escalation_json"])
        if esc.get("state") == "open" and str(esc.get("audience") or "").lower() != "human":
            smid = int(esc.get("msg_id") or 0)
            if smid > 0:
                linked_mids.append(smid)
    if int(msg_id or 0) > 0:
        resolved += int(conn.execute(
            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
            " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'",
            (ts, res_by, scope_id, int(msg_id)),
        ).rowcount or 0)
    elif ids:
        ph = ",".join("?" * len(ids))
        sql = (
            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
            f" WHERE scope_id=? AND kind='need_decision' AND sender_session IN ({ph}) AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'"
        )
        args: list[Any] = [ts, res_by, scope_id, *ids]
        if only_seen_or_escalations:
            preds = [
                "lower(COALESCE(audience, '')) IN ('coordinator', 'lead', 'primary')",
                "body LIKE '[Escalation%'",
                "body LIKE '[Wake Breaker]%'",
            ]
            if linked_mids:
                preds.append(f"id IN ({','.join('?' * len(linked_mids))})")
                args.extend(linked_mids)
            if int(seen_floor or 0) > 0:
                preds.append("id <= ?")
                args.append(int(seen_floor))
            sql += " AND (" + " OR ".join(preds) + ")"
        resolved += int(conn.execute(sql, tuple(args)).rowcount or 0)
    for st in step_rows:
        esc = _b._parse_meta(st["escalation_json"])
        if esc.get("state") != "open" or str(esc.get("audience") or "").lower() == "human":
            continue
        match = (
            (int(step_id or 0) > 0 and int(st["step_id"]) == int(step_id))
            or (int(msg_id or 0) > 0 and int(esc.get("msg_id") or 0) == int(msg_id))
            or (ids and ((st["child_session"] or "") in ids or (esc.get("asked_by") or "") in ids))
        )
        if not match:
            continue
        esc.update({"state": "resolved", "resolved_by": res_by, "resolved_ts": ts, "updated_ts": ts})
        new_esc = json.dumps(esc, ensure_ascii=False)
        if unwait and st["status"] in ("waiting", "blocked"):
            conn.execute("UPDATE steps SET escalation_json=?, status='active', ended_ts=NULL WHERE scope_id=? AND step_id=?", (new_esc, scope_id, int(st["step_id"])))
        else:
            conn.execute("UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?", (new_esc, scope_id, int(st["step_id"])))
        step_mid = int(esc.get("msg_id") or 0)
        if step_mid > 0 and step_mid != int(msg_id or 0):
            conn.execute(
                "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
                " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'",
                (ts, res_by, scope_id, step_mid),
            )
        resolved += 1
    return resolved

def escalation_target(conn: sqlite3.Connection, scope_id: str, session_id: str) -> str:
    """Return the next authority above ``session_id`` (``OWNER`` sentinel when only the human is left).

    Delegates to :func:`next_authority` so the ladder (worker→lead→coordinator→Primary→human)
    is defined once. A Primary resolves to ``OWNER`` (the human rung), never to itself.
    """
    try:
        res = next_authority(conn, scope_id, session_id, "auto")
    except Exception:
        return _b.OWNER
    if res.get("audience") == "human" or res.get("self"):
        return _b.OWNER
    return str(res.get("session") or "") or _b.OWNER

def _resolve_owner_escalation_target(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    scope_id: str,
    clean_to: str,
    low_to: str,
    req_aud: str,
    exclude_sessions: set[str],
) -> tuple[str, int, str] | None:
    """Resolve a root-owner-addressed teammate escalation target as ``(session, level, audience)``.

    Returns ``None`` when the ask does not target a teammate (for example ``human``, ``all``,
    ``primary``, ``owner``, or unaddressed). Never returns any session in ``exclude_sessions``
    so the caller can never self-escalate.
    """
    if low_to in ("human", "all", "*", "broadcast", "primary", "owner"):
        return None
    if not clean_to and req_aud not in ("coordinator", "lead"):
        return None

    target_sid = ""
    if clean_to:
        hit = _b.resolve_member(conn, scope_id, clean_to)
        if hit is not None and str(hit.get("state") or "") != _b.STATE_RETIRED:
            cand = str(hit.get("child_session") or "").strip()
            if cand and cand not in exclude_sessions:
                target_sid = cand

    want_role = (
        low_to
        if low_to in ("coordinator", "lead")
        else (req_aud if not clean_to and req_aud in ("coordinator", "lead") else "")
    )
    if not target_sid:
        rows = conn.execute(
            "SELECT * FROM roster WHERE scope_id=? AND state!='retired' "
            "ORDER BY (state IN ('active','waiting','idle','sleeping','spawning')) DESC, started_ts DESC, rowid DESC",
            (scope_id,),
        ).fetchall()
        live_rows = [dict(r) for r in rows]
        if want_role:
            for r in live_rows:
                cand = str(r.get("child_session") or "").strip()
                if not cand or cand in exclude_sessions:
                    continue
                prof = _profile_name(str(r.get("role_profile") or ""))
                rname = str(r.get("role_name") or "").strip().lstrip("@").lower()
                if prof == want_role or rname == want_role:
                    target_sid = cand
                    break
        elif clean_to:
            for r in _match_role_rows(live_rows, clean_to):
                cand = str(r.get("child_session") or "").strip()
                if cand and cand not in exclude_sessions:
                    target_sid = cand
                    break

    if not target_sid and want_role and int(scope.get("depth") or 0) > 0:
        sc_owner = str(scope.get("owner_session") or "").strip()
        if sc_owner and sc_owner not in exclude_sessions:
            owner_prof = _role_profile_for_scope(conn, scope, sc_owner)
            if (want_role == "lead" and owner_prof == "lead") or (
                want_role == "coordinator" and owner_prof != "lead"
            ):
                target_sid = sc_owner

    if not target_sid:
        if want_role == "coordinator":
            return "", 2, "coordinator"
        if want_role == "lead":
            return "", 1, "lead"
        return None

    hrank = AUTHORITY_RANKS.get(sender_authority(conn, scope_id, target_sid), 0)
    if want_role == "coordinator" or hrank == 2:
        return target_sid, 2, "coordinator"
    if want_role == "lead" or hrank == 1:
        return target_sid, 1, "lead"
    level = hrank if 0 < hrank < 3 else 0
    return target_sid, level, AUDIENCE_BY_LEVEL.get(level, "")


def escalation_open(conn: sqlite3.Connection, scope_id: str, *, step_id: int = 0,
                    asked_by: str = "", question: str, tried: str = "", to: str = "",
                    audience: str = "", to_session: str | None = None) -> dict[str, Any]:
    question = (question or "").strip()
    if not question:
        raise ValueError("question is required")
    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        root = _b.scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner = str(root.get("owner_session") or "")
        am = _b.member_row(conn, scope_id, asked_by) if asked_by else None
        canon_asked = str(am["child_session"]) if am else asked_by
        req_to = (to_session or to or "").strip()
        req_aud = (audience or "").strip().lower()
        is_root_caller = (not canon_asked) or (canon_asked == root_owner)
        # ── Authority routing: level == rank of the audience; only the Primary mints human ──
        clean_to = req_to.lstrip("@").strip()
        low_to = clean_to.lower()
        named_member = None
        if clean_to and low_to not in AUTHORITY_ALIASES:
            named_member = _b.resolve_member(conn, scope_id, clean_to)
            if named_member is not None and str(named_member.get("state") or "") == _b.STATE_RETIRED:
                named_member = None
        if is_root_caller:
            exclude_self = {s for s in (canon_asked, root_owner) if s}
            owner_target = _resolve_owner_escalation_target(
                conn, scope, scope_id, clean_to, low_to, req_aud, exclude_self,
            )
            if owner_target is not None:
                holder, level, aud = owner_target
            elif req_aud == "primary" or low_to in ("primary", "owner"):
                # Explicit primary/internal ask (legacy hive_escalate or autonomic self-question).
                level, aud, holder = 3, "primary", ""
            else:
                # Root owner addressing human, broadcast, or leaving unaddressed -> human rung (level 4).
                level, aud, holder = HUMAN_LEVEL, "human", _b.OWNER
        elif (
            named_member is not None
            and named_member.get("child_session")
            and not (
                {s for s in (canon_asked, str(asked_by or "").strip()) if s}
                & {
                    s
                    for s in (
                        str(named_member.get("child_session") or "").strip(),
                        str(named_member.get("tip_session_id") or "").strip(),
                    )
                    if s
                }
            )
        ):
            holder = str(named_member["child_session"])
            hrank = AUTHORITY_RANKS.get(sender_authority(conn, scope_id, holder), 0)
            level = hrank if hrank > 0 else 0
            aud = AUDIENCE_BY_LEVEL.get(level, "")
        else:
            want = low_to if low_to in AUTHORITY_ALIASES else (req_aud if req_aud in AUTHORITY_ALIASES else "auto")
            rung = next_authority(conn, scope_id, canon_asked, want)
            level = int(rung.get("level") or 0)
            aud = str(rung.get("audience") or "") if not rung.get("self") else ""
            holder = "" if rung.get("self") else str(rung.get("session") or "")
            if level >= HUMAN_LEVEL:
                # Defensive: a non-Primary sender can never mint a level-4 human escalation.
                level, aud, holder = 2, "coordinator", ""
        now, sid = _b._now(), int(step_id or 0)
        if sid <= 0 and canon_asked:
            found = _b.step_for_session(conn, scope_id, canon_asked)
            sid = int(found["step_id"]) if found else 0
        # Level 3+ is held by the root Primary ("owner" sentinel → root-owner-only resolution);
        # a subordinate's level-3 ask is delivered to the root owner's session, while level 4 (human)
        # and self-addressed level 3 have no delivery session. Owner -> teammate asks (level < 3)
        # keep deliver_to = holder so the addressed teammate receives and wakes on it.
        deliver_to = (
            None
            if (level >= HUMAN_LEVEL or not holder or holder in (_b.OWNER, canon_asked) or (is_root_caller and level >= 3))
            else holder
        )
        holder = _b.OWNER if level >= 3 else holder
        msg_ref = post_msg(
            conn,
            scope_id,
            canon_asked,
            _resolve_sender_name(conn, scope_id, canon_asked, scope=scope, member=am),
            "need_decision",
            question[:_b.MAX_BODY],
            to_session=deliver_to,
            audience=aud,
            parse_mentions=(deliver_to is not None),
            clamp_targets=False,
        )
        msg_id = int(msg_ref)
        esc = {"state": "open", "holder": holder, "audience": aud, "level": int(level),
               "asked_by": canon_asked, "question": question[:4000],
               "tried": (tried or "")[:4000], "msg_id": msg_id, "board_seq": msg_ref.board_seq, "created_ts": now, "updated_ts": now}
        if sid > 0:
            conn.execute("UPDATE steps SET escalation_json=?, status=CASE WHEN status='active' THEN 'waiting' ELSE status END WHERE scope_id=? AND step_id=?",
                         (json.dumps(esc, ensure_ascii=False), scope_id, sid))
        return {"ok": True, "scope_id": scope_id, "step_id": sid, "holder": holder, "audience": aud,
                "level": int(level), "state": "open", "message_id": msg_id, "board_seq": msg_ref.board_seq}
    return _b._run_immediate(conn, _op)

def escalation_resolve(conn: sqlite3.Connection, scope_id: str, step_id: int, by_session: str, answer: str) -> dict[str, Any]:
    """Resolve step escalation; if holder is 'owner', ONLY root_scope.owner_session may resolve."""
    ans = (answer or "").strip()
    if not ans:
        raise ValueError("answer is required")
    def _op() -> dict[str, Any]:
        scope, step = _b.scope_get(conn, scope_id), _b.step_get(conn, scope_id, step_id)
        if scope is None or step is None:
            raise ValueError(f"missing scope or step {step_id}")
        esc = _b._parse_meta(step.get("escalation_json"))
        if esc.get("state") != "open":
            raise ValueError(f"no open escalation on step {step_id}")
        root = _b.scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner, holder = str(root.get("owner_session") or ""), str(esc.get("holder") or "")
        aud = str(esc.get("audience") or "").strip().lower()
        level = escalation_level(esc)
        if holder == _b.OWNER:
            if not by_session or by_session != root_owner:
                req_aud, req_level = ("human", HUMAN_LEVEL) if (aud == "human" or level >= HUMAN_LEVEL) else ("primary", 3)
                raise EscalationAuthorityError(
                    f"escalation on step {step_id} is held by the {req_aud}: only root_scope.owner_session may resolve it",
                    scope_id=scope_id, step_id=int(step_id),
                    required_audience=req_aud, required_level=req_level,
                )
        elif not by_session or by_session not in {x for x in (holder, str(scope.get("owner_session") or ""), root_owner) if x}:
            req_aud, req_level = _required_rung(conn, scope_id, holder, aud)
            raise EscalationAuthorityError(
                f"escalation on step {step_id} is held by {holder!r} ({req_aud} authority); "
                f"{by_session!r} may not resolve it",
                scope_id=scope_id, step_id=int(step_id),
                required_audience=req_aud, required_level=req_level,
                required_session=holder if holder != root_owner else "",
            )
        now = _b._now()
        esc.update({"state": "resolved", "answer": ans[:8000], "resolved_by": by_session, "resolved_ts": now, "updated_ts": now})
        conn.execute("UPDATE steps SET escalation_json=?, status=CASE WHEN status IN ('waiting', 'blocked') THEN 'active' ELSE status END, ended_ts=CASE WHEN status IN ('waiting', 'blocked') THEN NULL ELSE ended_ts END WHERE scope_id=? AND step_id=?",
                     (json.dumps(esc, ensure_ascii=False), scope_id, int(step_id)))
        mid = int(esc.get("msg_id") or 0)
        if mid > 0:
            conn.execute("UPDATE messages SET resolved_ts=?, resolved_by=? WHERE scope_id=? AND id=? AND resolved_ts IS NULL", (now, by_session, scope_id, mid))
        else:
            asked = str(esc.get("asked_by") or step.get("child_session") or "")
            if asked:
                conn.execute("UPDATE messages SET resolved_ts=?, resolved_by=? WHERE scope_id=? AND kind='need_decision' AND sender_session=? AND resolved_ts IS NULL",
                             (now, by_session, scope_id, asked))
        try:
            post_msg(conn, scope_id, by_session, _resolve_sender_name(conn, scope_id, by_session, scope=scope), "info", f"escalation resolved (step #{step_id}): {ans}"[:_b.MAX_BODY],
                     to_session=str(esc.get("asked_by") or step.get("child_session") or "") or None)
        except Exception:
            pass
        return {"ok": True, "scope_id": scope_id, "step_id": int(step_id), "state": "resolved", "answer": ans[:8000], "resolved_by": by_session}
    out = _b._run_immediate(conn, _op)
    _b._publish_scope_event(conn, "escalation.resolved", scope_id=scope_id, session_id=by_session or "", payload={"step_id": int(step_id), "resolved_by": by_session})
    return out

def escalation_resolve_msg(conn: sqlite3.Connection, scope_id: str, msg_id: int, by_session: str, answer: str = "") -> dict[str, Any]:
    """Resolve a specific need_decision message (enforcing root owner on audience='human')."""
    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        row = conn.execute("SELECT * FROM messages WHERE scope_id=? AND id=? AND kind='need_decision'", (scope_id, int(msg_id))).fetchone()
        if row is None:
            raise ValueError(f"no need_decision message #{msg_id} in scope {scope_id!r}")
        root = _b.scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner, aud = str(root.get("owner_session") or ""), str(row["audience"] or "").lower()
        holder = str(row["to_session"] or "")
        if aud == "human":
            if not by_session or by_session != root_owner:
                raise EscalationAuthorityError(
                    f"human-audience escalation #{int(msg_id)} may only be resolved by root_scope.owner_session",
                    scope_id=scope_id, message_id=int(msg_id),
                    required_audience="human", required_level=HUMAN_LEVEL,
                )
        elif not by_session or by_session not in {x for x in (holder, str(scope.get("owner_session") or ""), root_owner) if x}:
            req_aud, req_level = _required_rung(conn, scope_id, holder, aud)
            raise EscalationAuthorityError(
                f"escalation #{int(msg_id)} cannot be resolved by {by_session!r}: "
                f"it is held by {holder or req_aud} ({req_aud} authority)",
                scope_id=scope_id, message_id=int(msg_id),
                required_audience=req_aud, required_level=req_level,
                required_session=holder if holder != root_owner else "",
            )
        now = _b._now()
        conn.execute("UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END WHERE scope_id=? AND id=?",
                     (now, by_session, scope_id, int(msg_id)))
        if aud != "human":
            _resolve_non_human_escalations_tx(conn, scope_id, msg_id=int(msg_id), target_sessions=(str(row["sender_session"] or ""),), by_session=by_session, now=now, unwait=True)
        ans = (answer or "").strip()
        if ans and str(row["sender_session"] or ""):
            try:
                post_msg(conn, scope_id, by_session, _resolve_sender_name(conn, scope_id, by_session, scope=scope), "info", f"reply (#{msg_id}): {ans}"[:_b.MAX_BODY], to_session=str(row["sender_session"]))
            except Exception:
                pass
        return {"ok": True, "scope_id": scope_id, "message_id": int(msg_id), "resolved_by": by_session, "resolved_ts": now}
    out = _b._run_immediate(conn, _op)
    _b._publish_scope_event(conn, "escalation.resolved", scope_id=scope_id, session_id=by_session or "", payload={"message_id": int(msg_id), "resolved_by": by_session})
    return out

def scope_has_open_human_escalation(conn: sqlite3.Connection, scope_id: str) -> bool:
    """Return True if scope_id has any unresolved human-audience escalation message or step escalation."""
    if not scope_id:
        return False
    row = conn.execute(
        "SELECT 1 FROM messages WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL AND lower(COALESCE(audience, ''))='human' LIMIT 1",
        (scope_id,),
    ).fetchone()
    if row is not None:
        return True
    for st in conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND escalation_json IS NOT NULL", (scope_id,)).fetchall():
        esc = _b._parse_meta(st["escalation_json"])
        if esc.get("state") == "open" and str(esc.get("audience") or "").lower() == "human":
            return True
    return False

def resolve_watchdog_pause(conn: sqlite3.Connection, scope_id: str, resolver_session: str) -> int:
    """Resolve open [Watchdog Pause] human escalations on scope_id when owner/primary resumes control."""
    if not scope_id:
        return 0
    res_by = (resolver_session or "owner")[:120]
    def _op() -> int:
        now = _b._now()
        return int(conn.execute(
            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
            " WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL"
            " AND lower(COALESCE(audience, ''))='human' AND body LIKE '[Watchdog Pause]%'",
            (now, res_by, scope_id),
        ).rowcount or 0)
    cnt = int(_b._run_immediate(conn, _op))
    if cnt > 0:
        _b._publish_scope_event(conn, "escalation.resolved", scope_id=scope_id, session_id=res_by, payload={"watchdog_resolved": cnt})
    return cnt

def escalation_resolve_for_session(conn: sqlite3.Connection, scope_id: str, target_session: str, by_session: str) -> int:
    """Resolve open step/audience escalations (or already-read reports) raised by target_session without wiping unread hive_post reports."""
    if not (scope_id and target_session):
        return 0
    def _op() -> int:
        m = _b.member_row(conn, scope_id, target_session)
        canon = str(m["child_session"]) if m else target_session
        tip = str(m.get("tip_session_id") or "") if m else ""
        sess_ids = tuple(dict.fromkeys(x for x in (canon, target_session, tip) if x))
        by_m = _b.member_row(conn, scope_id, by_session) if by_session else None
        by_ids = tuple(dict.fromkeys(x for x in (by_session, str(by_m["child_session"]) if by_m else "", str(by_m.get("tip_session_id") or "") if by_m else "") if x))
        seen_floor = 0
        if by_ids:
            ph = ",".join("?" * len(by_ids))
            cur_row = conn.execute(f"SELECT COALESCE(MAX(last_read), 0) AS n FROM cursors WHERE scope_id=? AND child_session IN ({ph})", (scope_id, *by_ids)).fetchone()
            seen_floor = max(int(cur_row["n"]) if cur_row else 0, int(by_m.get("last_wake_seq") or 0) if by_m else 0)
        return _resolve_non_human_escalations_tx(
            conn, scope_id, target_sessions=sess_ids, by_session=by_session or "coordinator",
            now=_b._now(), unwait=True, only_seen_or_escalations=True, seen_floor=seen_floor,
        )
    return int(_b._run_immediate(conn, _op))

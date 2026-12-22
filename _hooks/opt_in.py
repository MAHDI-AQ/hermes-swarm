"""Opt-in/opt-out message classifiers, composer paste auto-titling, and tool-envelope unwrapping."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .facade import import_plugin_module as _import_plugin_module

_policies = _import_plugin_module(__package__, "policies")
_rs = _import_plugin_module(__package__, "runtime_state")
# Explicit-only arming: a real `/swarm` slash command at the start of the user body, or the exact
# host-injected skill marker. Prose mentions ("use a swarm", "start a swarm") and the old generic
# launch prefixes must never arm Vision-Only Primary.
_SWARM_SKILL_MARKER_RE = re.compile(
    r"""\bThe user has invoked the ['"]swarm['"] skill\b""",
    re.IGNORECASE,
)
_SLASH_SWARM_AT_START_RE = re.compile(r"^/swarm(?:\s|$)", re.IGNORECASE)
_SWARM_STATUS_CMD_RE = re.compile(
    r"^/swarm(?:-status|\s+(?:status|stop|cancel|kill|end|quit|close|pause|off|disarm|suspend|resume|undo|history|reply|packs?|hygiene|evolution|eval|open-ui)\b|\s+help(?:\s+\S+)?\s*$)",
    re.IGNORECASE,
)
_SWARM_STOP_CMD_RE = re.compile(
    r"^/swarm(?:-status\s+(?:stop|cancel|kill|off|disarm)|\s+(?:stop|cancel|kill|off|disarm))\b",
    re.IGNORECASE,
)
_SYNTHETIC_USER_FRAME_RE = re.compile(
    r"^\s*(?:"
    r"\[ASYNC DELEGATION\b"
    r"|\[CONTEXT COMPACTION\b"
    r"|\[INTERNAL NOTIFICATION\b"
    r"|\[PRIOR CONTEXT\b"
    r"|\[BACKGROUND PROCESS\b"
    r"|\[CRON\b"
    r"|\[WEBHOOK\b"
    r"|\[SUBAGENT\b"
    r"|\[SYSTEM\s+NOTE\b"
    r")",
    re.IGNORECASE,
)
_OPT_IN_NEGATION_RE = re.compile(
    r"(?:"
    r"\b(?:don't|do\s+not|didn't|did\s+not|never|not|without|no|stop|cancel|disable|avoid|skip)\s+(?:\w+\s+){0,3}swarm\b"
    r"|\b(?:single[- ]agent|one\s+agent|solo\s+mode)\b"
    r"|\bdo\s+it\s+directly\s+without\b"
    r"|\bwithout\s+(?:spawning|subagents?|a\s+team|multi[- ]agent)\b"
    r"|\bno\s+(?:subagents?|swarming|teammates)\b"
    r")",
    re.IGNORECASE,
)
_OPT_IN_DIAGNOSTIC_QUESTION_RE = re.compile(
    r"(?:"
    r"\bwhy\s+(?:did|was|is|would|are|has|have)\s+(?:a\s+|the\s+|an\s+|this\s+|that\s+)?(?:hermes[- ]?)?swarm\b"
    r"|\bwhat\s+happened\s+to\s+(?:a\s+|the\s+|this\s+)?(?:hermes[- ]?)?swarm\b"
    r"|\b(?:unexpected|unexpectedly|unprompted|accidentally|hijack(?:ed|ing)?)\b[^?\n]{0,80}\bswarm\b"
    r"|\bswarm\b[^?\n]{0,60}\b(?:unexpected|unexpectedly|unprompted|accidentally|hijack(?:ed|ing)?)\b"
    r"|\b(?:bug|issue|error|problem|broken|glitch|crash(?:ing|ed)?|fail(?:ing|ed)?|not\s+working|misbehav(?:ing|ed)?)\b[^?\n]{0,60}\b(?:with|in|on|using|when\s+using|from)\s+(?:(?:a|the|an|this|that|our|my)\s+){0,2}(?:hermes[- ]?)?swarm\b"
    r"|\bwhen\s+using\s+(?:(?:a|the|an|this|that|our|my)\s+){0,2}(?:hermes[- ]?)?swarm\b"
    r")",
    re.IGNORECASE,
)
_OPT_IN_QUESTION_RE = _OPT_IN_DIAGNOSTIC_QUESTION_RE
_ATTACHED_CONTEXT_SPLIT_RE = re.compile(r"(?:^|\r?\n)--- Attached Context ---(?:\r?\n|$)")
_CONTEXT_WARNINGS_SPLIT_RE = re.compile(r"(?:^|\r?\n)--- Context Warnings ---(?:\r?\n|$)")
_ATTACHED_HEADER_SPLIT_RE = re.compile(
    r"(?=(?:^|\r?\n)(?:📄\s+@file:|📁\s+@folder:|🌐\s+@url:|📌\s+@|🧾\s+git\s+)\S+[^\r\n]*\([^\r\n)]+\)\s*(?:\r?\n|$))"
)
_COMPOSER_PASTE_HEADER_RE = re.compile(r"^📄\s+@file:(?P<path>.+?)\s+\([\d,]+\s+tokens?\)\s*$")
_FENCE_OPEN_RE = re.compile(r"^(`{3,})[^\r\n]*\r?\n(.*)$", re.DOTALL)
_SWARM_DISPATCH_MARKER_RE = re.compile(r"\[System\s+note:\s*/swarm\s+armed\b", re.IGNORECASE)


def _extract_message_text(value: Any, limit: int = 262144) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, (list, tuple)):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str) and item:
                parts.append(item)
            elif isinstance(item, Mapping):
                txt = item.get("text")
                if isinstance(txt, str) and txt:
                    parts.append(txt)
        if parts:
            return "\n".join(parts)[:limit]
    return _rs._coerce_text(value, limit)


def _is_composer_paste_ref(raw_path: str) -> bool:
    clean = str(raw_path or "").strip().strip("\"'`")
    if not clean:
        return False
    segs = [seg for seg in re.split(r"[\\/]+", clean) if seg]
    if len(segs) < 2 or ".." in segs:
        return False
    return (
        segs[-2].lower() in ("composer-pastes", "attachments")
        and segs[-1].lower().startswith("pasted_content_")
        and segs[-1].lower().endswith(".txt")
    )


def _split_user_body_and_composer_pastes(raw: str) -> tuple[str, list[str]]:
    parts = _ATTACHED_CONTEXT_SPLIT_RE.split(raw, maxsplit=1)
    user_body = _CONTEXT_WARNINGS_SPLIT_RE.split(parts[0], maxsplit=1)[0]
    if len(parts) < 2 or not parts[1]:
        return user_body, []
    pastes: list[str] = []
    for chunk in _ATTACHED_HEADER_SPLIT_RE.split(parts[1]):
        trimmed = chunk.lstrip("\r\n")
        if not trimmed or "\n" not in trimmed:
            continue
        header, rest = trimmed.split("\n", 1)
        m_hdr = _COMPOSER_PASTE_HEADER_RE.match(header.rstrip("\r"))
        if not m_hdr or not _is_composer_paste_ref(m_hdr.group("path")):
            continue
        body_raw = rest.rstrip()
        m_open = _FENCE_OPEN_RE.match(body_raw)
        if not m_open:
            continue
        fence = m_open.group(1)
        inner = m_open.group(2)
        if inner == fence:
            inner = ""
        elif inner.endswith(f"\n{fence}"):
            inner = inner[: -(len(fence) + 1)].rstrip("\r")
        pastes.append(inner)
    return user_body, pastes


def _is_synthetic_user_frame(text: Any) -> bool:
    """True for Hermes-injected role='user' frames (delegation results, compaction, internal notices).

    These are NEVER typed by the human user and must never arm or disarm Vision-Only Primary.
    """
    raw = _extract_message_text(text, 256)
    return bool(raw and _SYNTHETIC_USER_FRAME_RE.match(raw))


def _is_slash_or_skill_segment(segment: str) -> bool:
    """Explicit-only arming: `/swarm ...` at the segment start, or the exact host skill marker."""
    s = str(segment or "").strip()
    if not s or _SWARM_STATUS_CMD_RE.match(s):
        return False
    return bool(_SLASH_SWARM_AT_START_RE.match(s) or _SWARM_SKILL_MARKER_RE.search(s))


def _is_opt_in_text_segment(segment: str) -> bool:
    """Explicit-only: only an actual `/swarm` command or the host skill marker arms the session."""
    return _is_slash_or_skill_segment(segment)


def _is_slash_or_skill_opt_in_message(text: Any) -> bool:
    if _is_synthetic_user_frame(text):
        return False
    raw = _extract_message_text(text, 262144).strip()
    if not raw:
        return False
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    body_clean = user_body.strip()
    if _SWARM_STOP_CMD_RE.match(body_clean) or _SWARM_STATUS_CMD_RE.match(body_clean):
        return False
    if _is_slash_or_skill_segment(body_clean):
        return True
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return False
    return any(
        not _SWARM_STOP_CMD_RE.match(str(p or "").strip())
        and not _SWARM_STATUS_CMD_RE.match(str(p or "").strip())
        and _is_slash_or_skill_segment(p)
        for p in paste_texts
    )


def _classify_opt_out_message(text: Any) -> tuple[bool, bool]:
    if _is_synthetic_user_frame(text):
        return False, False
    raw = _extract_message_text(text, 262144).strip()
    if not raw:
        return False, False
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    body_clean = user_body.strip()
    if _SWARM_STOP_CMD_RE.match(body_clean):
        return True, True
    if _SWARM_STATUS_CMD_RE.match(body_clean):
        return False, True
    if _is_slash_or_skill_segment(body_clean):
        return False, False
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return True, False
    for p in paste_texts:
        p_clean = str(p or "").strip()
        if _SWARM_STOP_CMD_RE.match(p_clean):
            return True, True
        if _is_slash_or_skill_segment(p_clean):
            continue
        if _OPT_IN_NEGATION_RE.search(p_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(p_clean):
            return True, False
    return False, False


def _is_explicit_swarm_opt_in_message(text: Any) -> bool:
    if _is_synthetic_user_frame(text):
        return False
    raw = _extract_message_text(text, 262144).strip()
    if not raw:
        return False
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    body_clean = user_body.strip()
    if _SWARM_STOP_CMD_RE.match(body_clean) or _SWARM_STATUS_CMD_RE.match(body_clean):
        return False
    if _is_slash_or_skill_segment(body_clean):
        return True
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return False
    return any(
        not _SWARM_STOP_CMD_RE.match(str(p or "").strip())
        and not _SWARM_STATUS_CMD_RE.match(str(p or "").strip())
        and _is_opt_in_text_segment(p)
        for p in paste_texts
    )


def _is_composer_paste_swarm_opt_in(text: Any) -> bool:
    """True when ``/swarm`` arms only via an attached composer paste without a slash-command rewrite."""
    if _is_synthetic_user_frame(text):
        return False
    raw = _extract_message_text(text, 262144).strip()
    if not raw or _SWARM_DISPATCH_MARKER_RE.search(raw):
        return False
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    if not paste_texts:
        return False
    body_clean = user_body.strip()
    if _SWARM_STOP_CMD_RE.match(body_clean) or _SWARM_STATUS_CMD_RE.match(body_clean):
        return False
    if _is_slash_or_skill_segment(body_clean):
        return False
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return False
    return any(
        not _SWARM_STOP_CMD_RE.match(str(p or "").strip())
        and not _SWARM_STATUS_CMD_RE.match(str(p or "").strip())
        and _is_slash_or_skill_segment(p)
        for p in paste_texts
    )


def _inline_body_has_titleable_prose(user_body: str) -> bool:
    stripped = re.sub(r"@(?:file|folder):\S+", "", str(user_body or "")).strip()
    return bool(stripped)


def _composer_paste_title_prompt(value: Any) -> str:
    raw = _extract_message_text(value, 262144).strip()
    raw_low = raw.lower()
    if not raw or ("composer-pastes" not in raw_low and "pasted_content_" not in raw_low):
        return ""
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    if not paste_texts or _inline_body_has_titleable_prose(user_body):
        return ""
    first_paste = str(paste_texts[0] or "").strip()
    if not first_paste:
        return ""
    return re.sub(r"^/swarm\s+", "", first_paste, count=1, flags=re.IGNORECASE).strip()


def _load_hermes_title_helpers() -> tuple[Any, Any, Any, Any]:
    from hermes_constants import get_hermes_home
    from persistence_assembly import open_persistence, profile_scope, store_exists
    import agent.title_generator as title_gen

    return get_hermes_home, open_persistence, (profile_scope, store_exists), title_gen


_DEFAULT_LOAD_HERMES_TITLE_HELPERS = _load_hermes_title_helpers


_SWARM_ARMED_DISPATCH_RE = re.compile(
    r"^\s*\[System note:\s*/swarm armed[^\]]*\]\s*\n+Goal:\s*\n+(.*?)"
    r"(?=\n+\s*<workspace_facts>|\n+\s*Pinned run preferences:|\n+\s*You are Primary\.|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_SWARM_GOAL_FIRST_DISPATCH_RE = re.compile(
    r"^\s*(.*?)\n+\s*(?:<workspace_facts>[\s\S]*?</workspace_facts>\s*\n+)?"
    r"\[System note:\s*/swarm armed[^\]]*\]",
    re.IGNORECASE | re.DOTALL,
)
_SUBAGENT_YOU_ARE_PREFIX_RE = re.compile(
    r"^You\s+are\s+@?[A-Za-z0-9_.-]+(?:\s*\([^)]*\))?(?:\s*(?:,|—|:|-|for|on)\s*|\s+)",
    re.IGNORECASE,
)
_SUBAGENT_JUNK_TITLE_RE = re.compile(
    r"^\s*(?:Subagent:\s*)?(?:CONTEXT\s*:|\[Stratum\s+0\b|\[sw-[A-Za-z0-9_-]+(?:#\d+)?\])",
    re.IGNORECASE,
)
_SWARM_TAG_PREFIX_RE = re.compile(r"^\s*\[sw-[A-Za-z0-9_-]+(?:#\d+)?\]\s*", re.IGNORECASE)
_CONTEXT_STRATUM_PREFIX_RE = re.compile(
    r"^\s*CONTEXT\s*:\s*(?:\[Stratum\s+\d+[^\]]*\]\s*|#\d+\s*)?",
    re.IGNORECASE,
)
_OBJECTIVE_LINE_RE = re.compile(r"^\s*(?:Objective|Task|Goal)\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


def _extract_swarm_goal_for_title(value: Any) -> str:
    """Extract the clean user goal from a `/swarm` Primary dispatch or composer-paste opener."""
    raw = _extract_message_text(value, 262144).strip()
    if not raw:
        return ""
    m = _SWARM_ARMED_DISPATCH_RE.match(raw)
    if m:
        extracted = str(m.group(1) or "").strip()
        if extracted:
            return re.sub(r"^/swarm\s+", "", extracted, count=1, flags=re.IGNORECASE).strip()
    m_first = _SWARM_GOAL_FIRST_DISPATCH_RE.match(raw)
    if m_first:
        extracted = str(m_first.group(1) or "").strip()
        if extracted and not extracted.lstrip().startswith("[System note:"):
            return re.sub(r"^/swarm\s+", "", extracted, count=1, flags=re.IGNORECASE).strip()
    return _composer_paste_title_prompt(value)


def _read_session_title_and_source(persistence: Any, session_id: str) -> tuple[str, str]:
    """Read `(title, source)` from either Hermes `persistence` or legacy `SessionDB` mocks."""
    title = ""
    source = ""
    sessions = getattr(persistence, "sessions", None)
    try:
        getter = getattr(sessions, "get_title", None) if sessions is not None else None
        if callable(getter):
            title = str(getter(session_id) or "").strip()
        else:
            legacy_get = getattr(persistence, "get_session_title", None)
            if callable(legacy_get):
                title = str(legacy_get(session_id) or "").strip()
    except Exception:
        title = ""
    try:
        src_getter = getattr(sessions, "get_title_source", None) if sessions is not None else None
        if callable(src_getter):
            raw_src = src_getter(session_id)
            source = str(getattr(raw_src, "value", raw_src) or "").strip().lower()
        else:
            legacy_src = getattr(persistence, "get_session_title_source", None)
            if callable(legacy_src):
                raw_src = legacy_src(session_id)
                source = str(getattr(raw_src, "value", raw_src) or "").strip().lower()
    except Exception:
        source = ""
    return title, source


def _truncate_title(text: str, max_chars: int = 64) -> str:
    clean = " ".join(str(text or "").split()).strip()
    if len(clean) <= max_chars:
        return clean
    cut = clean[: max_chars - 1].rstrip()
    if " " in cut and len(cut) > max_chars // 2:
        cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return f"{cut}…"


def _format_clean_subagent_title(
    role_name: str = "",
    goal: str = "",
    *,
    objective: str = "",
    title_gen: Any = None,
    max_chars: int = 64,
) -> str:
    """Format a swarm child title as ``Subagent: @role — <short obj>`` matching Hermes style."""
    clean_role = str(role_name or "").strip().lstrip("@").strip()
    clean_role = re.sub(r"\s+", "-", clean_role)[:24]
    role_label = f"@{clean_role}" if clean_role else ""

    source_text = str(objective or "").strip() or str(goal or "").strip()
    clean_obj = ""
    if source_text:
        # Strip swarm tags and Stratum-0 CONTEXT boilerplate without touching child prompts (EL-08).
        body = _SWARM_TAG_PREFIX_RE.sub("", source_text).strip()
        m_obj = _OBJECTIVE_LINE_RE.search(body)
        if m_obj and not _SUBAGENT_JUNK_TITLE_RE.match(str(m_obj.group(1) or "")):
            clean_obj = str(m_obj.group(1) or "").strip()
        if not clean_obj:
            for line in body.splitlines():
                ln = _SWARM_TAG_PREFIX_RE.sub("", line).strip()
                ln = _CONTEXT_STRATUM_PREFIX_RE.sub("", ln).strip()
                if not ln or ln.startswith(("#", "---", "```", "[Stratum", "<workspace_facts>")):
                    continue
                if re.match(r"^(?:ROLE|SEAT|STEP|SCOPE|WORKSPACE|SCRATCH|DELIVERABLE_ROOT)\s*:", ln, re.IGNORECASE):
                    continue
                if re.match(r"^#\d+$", ln):
                    continue
                if _SUBAGENT_JUNK_TITLE_RE.match(ln):
                    continue
                clean_obj = ln
                break
        if clean_obj:
            clean_obj = _SWARM_TAG_PREFIX_RE.sub("", clean_obj).strip()
            clean_obj = re.sub(r"^\[[^\]]+\]\s*", "", clean_obj).strip()
            stripped_role = _SUBAGENT_YOU_ARE_PREFIX_RE.sub("", clean_obj, count=1).strip()
            if len(stripped_role) >= 6:
                clean_obj = stripped_role
            derive_fn = getattr(title_gen, "derive_title", None) if title_gen is not None else None
            if callable(derive_fn):
                try:
                    derived = derive_fn(clean_obj)
                    if derived and not _SUBAGENT_JUNK_TITLE_RE.match(str(derived)):
                        clean_obj = str(derived).strip()
                except Exception:
                    pass
            clean_obj = " ".join(clean_obj.split()).strip(" .;,:-—")

    if role_label and clean_obj:
        prefix = f"Subagent: {role_label} — "
        budget = max(12, max_chars - len(prefix))
        return f"{prefix}{_truncate_title(clean_obj, budget)}"
    if role_label:
        return _truncate_title(f"Subagent: {role_label}", max_chars)
    if clean_obj:
        prefix = "Subagent: "
        return f"{prefix}{_truncate_title(clean_obj, max(12, max_chars - len(prefix)))}"
    return ""


_TITLE_EXECUTOR_LOCK = threading.Lock()
_TITLE_EXECUTOR: Any = None


def _submit_title_task(fn: Any, *, name: str = "swarm-title") -> None:
    """Run native session titling on a single bounded background executor (S4B-06)."""
    global _TITLE_EXECUTOR
    try:
        from concurrent.futures import ThreadPoolExecutor

        with _TITLE_EXECUTOR_LOCK:
            if _TITLE_EXECUTOR is None:
                _TITLE_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="hsw-title")
            ex = _TITLE_EXECUTOR
        ex.submit(fn)
    except Exception:
        threading.Thread(target=fn, name=name, daemon=True).start()


def _maybe_title_swarm_session(session_id: str, clean_goal: str, *, raw_user_msg: Any = None) -> None:
    """Title a `/swarm` Primary chat using Hermes's native instant + async upgrade pipeline."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    clean_prompt = str(clean_goal or "").strip()
    if not clean_prompt and raw_user_msg is not None:
        clean_prompt = _extract_swarm_goal_for_title(raw_user_msg)
    clean_prompt = re.sub(r"^/swarm\s+", "", clean_prompt, count=1, flags=re.IGNORECASE).strip()
    if not clean_prompt:
        return
    with _rs._TITLED_PASTE_LOCK:
        if sid in _rs._TITLED_PASTE_SESSIONS:
            return
        _rs._TITLED_PASTE_SESSIONS[sid] = time.monotonic()
        _rs._TITLED_PASTE_SESSIONS.move_to_end(sid)
        while len(_rs._TITLED_PASTE_SESSIONS) > _rs._TELEMETRY_CAP:
            _rs._TITLED_PASTE_SESSIONS.popitem(last=False)

    loader = _load_hermes_title_helpers
    is_patched = loader is not _DEFAULT_LOAD_HERMES_TITLE_HELPERS

    def _run_title() -> None:
        try:
            get_hermes_home, open_persistence, (profile_scope, store_exists), title_gen = loader()
        except Exception:
            return
        try:
            auto_enabled = getattr(title_gen, "_auto_title_enabled", None)
            if callable(auto_enabled) and not auto_enabled():
                return
            scope = profile_scope(home=get_hermes_home())
            if not store_exists(scope):
                return
        except Exception:
            return
        p = None
        hold = None
        try:
            p = open_persistence(scope)
            has_upgraded = getattr(title_gen, "_has_upgraded_title", None)
            if callable(has_upgraded) and has_upgraded(p, sid, persistence=p):
                return
            cur_title, cur_source = _read_session_title_and_source(p, sid)
            if cur_source == "user":
                return
            if cur_title and not cur_title.lstrip().lower().startswith("[system note:"):
                return
            if cur_title.lstrip().lower().startswith("[system note:"):
                derive_fn = getattr(title_gen, "derive_title", None)
                derived = (derive_fn(clean_prompt) if callable(derive_fn) else None) or _truncate_title(clean_prompt, 48)
                persist_fn = getattr(title_gen, "_persist_session_title", None)
                if callable(persist_fn) and derived:
                    # Replace stale `[System note:` at `llm` authority (never `user`, so manual renames stay distinct).
                    persist_fn(p, sid, derived, source="llm", persistence=p)
                    return
                if derived:
                    title_gen.apply_instant_title(p, sid, clean_prompt, persistence=p)
            else:
                title_gen.apply_instant_title(p, sid, clean_prompt, persistence=p)
            model_upgrade = getattr(title_gen, "_model_title_upgrade_enabled", None)
            if callable(model_upgrade) and not model_upgrade():
                return
            hold = open_persistence(scope)
            upgrade_target = getattr(title_gen, "_upgrade_holding_store", None)
            if not callable(upgrade_target):
                hold.close()
                hold = None
                return
            if is_patched:
                try:
                    from agent.memory_provider import spawn_context_thread

                    th = spawn_context_thread(
                        upgrade_target,
                        name="swarm-auto-title",
                        args=(hold, hold, sid, clean_prompt),
                        kwargs={"persistence": hold},
                    )
                except Exception:
                    th = threading.Thread(
                        target=upgrade_target,
                        name="swarm-auto-title",
                        args=(hold, hold, sid, clean_prompt),
                        kwargs={"persistence": hold},
                        daemon=True,
                    )
                th.start()
                hold = None
            else:
                local_hold = hold
                hold = None
                try:
                    upgrade_target(local_hold, local_hold, sid, clean_prompt, persistence=local_hold)
                finally:
                    with contextlib.suppress(Exception):
                        local_hold.close()
        except Exception as exc:
            _rs.logger.debug("swarm native titling skipped: %s", exc)
        finally:
            if hold is not None:
                try:
                    hold.close()
                except Exception:
                    pass
            if p is not None:
                try:
                    p.close()
                except Exception:
                    pass

    if is_patched:
        _run_title()
    else:
        _submit_title_task(_run_title, name="swarm-primary-title")


def _maybe_title_subagent_session(
    session_id: str,
    *,
    role_name: str = "",
    goal: str = "",
    objective: str = "",
) -> None:
    """Replace empty / ``Subagent: CONTEXT: #N`` titles with ``Subagent: @role — <short obj>``."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    if not (str(role_name or "").strip() or str(objective or "").strip() or str(goal or "").strip()):
        return
    dedupe_key = f"sub:{sid}"
    with _rs._TITLED_PASTE_LOCK:
        if dedupe_key in _rs._TITLED_PASTE_SESSIONS:
            return
        _rs._TITLED_PASTE_SESSIONS[dedupe_key] = time.monotonic()
        _rs._TITLED_PASTE_SESSIONS.move_to_end(dedupe_key)
        while len(_rs._TITLED_PASTE_SESSIONS) > _rs._TELEMETRY_CAP:
            _rs._TITLED_PASTE_SESSIONS.popitem(last=False)

    loader = _load_hermes_title_helpers
    is_patched = loader is not _DEFAULT_LOAD_HERMES_TITLE_HELPERS

    def _run_sub_title() -> None:
        try:
            get_hermes_home, open_persistence, (profile_scope, store_exists), title_gen = loader()
        except Exception:
            return
        try:
            scope = profile_scope(home=get_hermes_home())
            if not store_exists(scope):
                return
        except Exception:
            return
        p = None
        try:
            p = open_persistence(scope)
            cur_title, cur_source = _read_session_title_and_source(p, sid)
            if cur_source == "user":
                return
            if cur_title and not _SUBAGENT_JUNK_TITLE_RE.match(cur_title):
                return
            candidate = _format_clean_subagent_title(
                role_name=role_name,
                goal=goal,
                objective=objective,
                title_gen=title_gen,
            )
            if not candidate:
                return
            persist_fn = getattr(title_gen, "_persist_session_title", None)
            if callable(persist_fn):
                # Write at `llm` provenance so DERIVED < LLM < USER: upgrades existing
                # `Subagent: CONTEXT: #N`, prevents Hermes's turn-1 apply_subagent_title
                # from clobbering it, and never overwrites a user rename.
                persist_fn(p, sid, candidate, source="llm", persistence=p)
                return
            sessions = getattr(p, "sessions", None)
            auto_fn = getattr(sessions, "set_auto_title", None) if sessions is not None else getattr(p, "set_auto_title", None)
            if callable(auto_fn):
                auto_fn(sid, candidate, source="llm")
                return
        except Exception as exc:
            _rs.logger.debug("subagent native titling skipped for %s: %s", sid, exc)
        finally:
            if p is not None:
                try:
                    p.close()
                except Exception:
                    pass

    if is_patched:
        _run_sub_title()
    else:
        _submit_title_task(_run_sub_title, name="swarm-subagent-title")


def _maybe_title_composer_paste_session(session_id: str, user_msg: Any) -> None:
    """Fallback titler for composer-paste or legacy `[System note: /swarm armed]` openers.

    Clean goal-first `/swarm` dispatches are titled natively by Hermes `turn_context.py`
    so `agent._on_session_title` pushes live `session.info` tab updates to Desktop.
    """
    raw = _extract_message_text(user_msg, 262144).strip()
    if not raw:
        return
    if raw.lstrip().startswith("[System note:"):
        clean_prompt = _extract_swarm_goal_for_title(raw)
        if clean_prompt:
            _maybe_title_swarm_session(session_id, clean_prompt)
        return
    paste_prompt = _composer_paste_title_prompt(user_msg)
    if paste_prompt:
        _maybe_title_swarm_session(session_id, paste_prompt)


def _parse_json_mapping(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, Mapping):
                return dict(parsed)
        except Exception:
            pass
    return None


def _is_valid_repaired_call_item(item: Any) -> bool:
    """Strict structural check for a single call object produced by JSON-delimiter recovery."""
    if not isinstance(item, Mapping):
        return False
    fn_obj = item.get("function")
    raw_name: Any = (
        item.get("name")
        if "name" in item
        else (
            item.get("tool")
            if "tool" in item
            else (
                item.get("tool_name")
                if "tool_name" in item
                else (fn_obj.get("name") if isinstance(fn_obj, Mapping) else fn_obj)
            )
        )
    )
    if not isinstance(raw_name, str) or not raw_name.strip() or raw_name.strip().lower() == "tool_call":
        return False
    has_explicit_args = False
    raw_arg: Any = None
    if "arguments" in item:
        has_explicit_args = True
        raw_arg = item.get("arguments")
    elif "args" in item:
        has_explicit_args = True
        raw_arg = item.get("args")
    elif "params" in item:
        has_explicit_args = True
        raw_arg = item.get("params")
    elif isinstance(fn_obj, Mapping) and "arguments" in fn_obj:
        has_explicit_args = True
        raw_arg = fn_obj.get("arguments")
    if has_explicit_args:
        return isinstance(raw_arg, Mapping) or (
            isinstance(raw_arg, str) and _parse_json_mapping(raw_arg) is not None
        )
    return any(k not in ("name", "tool", "tool_name", "function") for k in item.keys())


def _is_valid_repaired_calls_payload(parsed: Any) -> bool:
    if isinstance(parsed, list):
        return bool(parsed) and all(_is_valid_repaired_call_item(item) for item in parsed)
    if isinstance(parsed, Mapping):
        return _is_valid_repaired_call_item(parsed)
    return False


def _parse_or_repair_json_calls(raw: str) -> tuple[Any, bool, str]:
    """Parse a stringified ``tool_call.calls`` payload, conservatively recovering 1..2 dropped outer delimiters.

    Returns ``(parsed_or_None, was_repaired, error_summary)``. Never mutates string contents or
    guesses truncated fields: recovery runs only when ``raw`` starts with ``[`` or ``{``, ends
    outside any string literal with 1..2 unclosed outer ``[``/``{`` delimiters, parses cleanly
    after appending the matching LIFO closers, and every resulting call item has a non-empty
    string tool name plus mapping arguments (or flat kwargs).
    """
    s = str(raw or "").strip()
    if not s:
        return None, False, ""
    try:
        return json.loads(s), False, ""
    except json.JSONDecodeError as exc:
        err_msg = str(exc).strip()[:160]
    except Exception as exc:
        return None, False, str(exc).strip()[:160]

    if s[0] not in ("[", "{"):
        return None, False, err_msg

    stack: list[str] = []
    in_string = False
    escape = False
    for ch in s:
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "[":
            stack.append("]")
        elif ch == "{":
            stack.append("}")
        elif ch in ("]", "}"):
            if not stack or stack[-1] != ch:
                return None, False, err_msg
            stack.pop()

    if in_string or not (1 <= len(stack) <= 2):
        return None, False, err_msg

    candidate = s + "".join(reversed(stack))
    try:
        repaired = json.loads(candidate)
    except Exception:
        return None, False, err_msg
    if _is_valid_repaired_calls_payload(repaired):
        return repaired, True, ""
    return None, False, err_msg


def _iter_wrapped_tool_calls(tool_name: str, args: Any) -> list[tuple[str, dict[str, Any]]]:
    payload = _rs._args_dict(args)
    if tool_name != "tool_call":
        return [(tool_name, payload)]
    calls = payload.get("calls")
    if isinstance(calls, str):
        calls, _, _ = _parse_or_repair_json_calls(calls)
    if isinstance(calls, Mapping):
        calls = [calls]
    out: list[tuple[str, dict[str, Any]]] = []
    if isinstance(calls, (list, tuple)):
        for item in calls:
            if not isinstance(item, Mapping):
                continue
            fn_obj = item.get("function")
            inner_name = str(
                item.get("name")
                or item.get("tool")
                or item.get("tool_name")
                or (fn_obj.get("name") if isinstance(fn_obj, Mapping) else fn_obj)
                or ""
            ).strip()
            raw_inner = (
                item.get("arguments")
                if "arguments" in item
                else (
                    item.get("args")
                    if "args" in item
                    else (
                        item.get("params")
                        if "params" in item
                        else (fn_obj.get("arguments") if isinstance(fn_obj, Mapping) else None)
                    )
                )
            )
            if raw_inner is None:
                inner_args = {
                    k: v
                    for k, v in item.items()
                    if k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params")
                }
            else:
                inner_args = _parse_json_mapping(raw_inner)
                if inner_args is None:
                    inner_args = _rs._args_dict(raw_inner)
            if inner_name:
                out.append((inner_name, dict(inner_args)))
    elif payload:
        fn_obj = payload.get("function")
        flat_name = str(
            payload.get("name")
            or payload.get("tool")
            or payload.get("tool_name")
            or (fn_obj.get("name") if isinstance(fn_obj, Mapping) else fn_obj)
            or ""
        ).strip()
        if flat_name:
            raw_inner = (
                payload.get("arguments")
                if "arguments" in payload
                else (
                    payload.get("args")
                    if "args" in payload
                    else (
                        payload.get("params")
                        if "params" in payload
                        else (fn_obj.get("arguments") if isinstance(fn_obj, Mapping) else None)
                    )
                )
            )
            if raw_inner is None:
                inner_args = {
                    k: v
                    for k, v in payload.items()
                    if k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params", "calls")
                }
            else:
                inner_args = _parse_json_mapping(raw_inner)
                if inner_args is None:
                    inner_args = _rs._args_dict(raw_inner)
            out.append((flat_name, dict(inner_args)))
    return out or [("tool_call", payload)]


def _unwrap_tool_call(tool_name: str, args: Any) -> tuple[str, dict[str, Any]]:
    payload = _rs._args_dict(args)
    if tool_name == "tool_call":
        items = _iter_wrapped_tool_calls(tool_name, payload)
        if items and items[0][0] != "tool_call":
            return items[0]
    return tool_name, payload


logger = _rs.logger
_BUILTIN_NON_ROLE_TOOLS = frozenset(
    {
        "read_file", "write_file", "patch", "edit_file", "multi_edit", "apply_patch", "create_file",
        "notebook_edit", "str_replace", "move_file", "copy_file", "delete_file", "search_files",
        "grep", "find_files", "list_dir", "list_directory", "glob", "glob_files", "dir", "tree",
        "read_many_files", "terminal", "bash", "execute_code", "process_manage", "web_search",
        "web_extract", "web_fetch", "browser_exec", "vision_analyze", "vision_locate",
        "vision_locate_many", "memory", "skill_view", "skill_manage", "skills_list",
        "delegate_task", "todo_list", "session_search", "run_job", "tool_call", "tool_search",
        "tool_describe", "browser_vault", "computer_use",
    }
)
_CLEAR_ROLE_ALIASES = frozenset(
    {
        "coordinator", "lead", "coder", "verifier", "critic", "auditor", "breaker", "researcher",
        "strategist", "architect", "designer", "documenter", "reviewer", "planner", "secretary",
        "briefer", "librarian", "debugger", "security", "perf", "devops", "editor", "synthesizer",
        "refinery", "chore", "analyst", "refactor", "frontend", "backend", "fullstack", "mobile",
        "systems", "scout", "sub-coder",
    }
)
_SPAWN_ARG_KEYS = frozenset(
    {"brief", "goal", "task", "objective", "prompt", "instructions", "role", "role_profile", "allowed_paths", "files", "scope_id"}
)


def _match_swarm_role_name(raw_name: str, *, active_swarm: bool = False) -> tuple[str, str]:
    cand = str(raw_name or "").strip().lstrip("@").lower()
    if not cand or cand in _BUILTIN_NON_ROLE_TOOLS or cand.startswith(("hive_", "mcp__", "browser_", "game_", "swarm_")):
        return "", ""
    profiles = _policies.ROLE_PROFILES
    if cand in profiles or cand in _CLEAR_ROLE_ALIASES:
        return raw_name, _policies.resolve_role_profile(cand).name
    if active_swarm:
        prof = _policies.resolve_role_profile(cand)
        if prof.name in profiles and (cand == prof.name or cand in _policies.ROLE_ALIASES):
            return raw_name, prof.name
    return "", ""


def _find_role_as_tool_name(tool_name: str, args: Any, *, active_swarm: bool = False) -> tuple[str, str]:
    if tool_name == "tool_call":
        for wn, wa in _iter_wrapped_tool_calls(tool_name, args):
            raw, canon = _match_swarm_role_name(wn, active_swarm=active_swarm)
            if raw:
                return raw, canon
    elif tool_name and tool_name not in _BUILTIN_NON_ROLE_TOOLS and not tool_name.startswith("hive_"):
        raw, canon = _match_swarm_role_name(tool_name, active_swarm=active_swarm)
        if raw:
            return raw, canon
    return "", ""


def _rearm_put(session: str, text: str) -> None:
    if not session or not text:
        return
    now = time.monotonic()
    with _rs._REARM_LOCK:
        if len(_rs._REARM) >= _rs.REARM_CAP:
            oldest = sorted(_rs._REARM.items(), key=lambda kv: kv[1][0])[: _rs.REARM_CAP // 4]
            for key, _ in oldest:
                _rs._REARM.pop(key, None)
        _rs._REARM[session] = (now, text[: _rs.REARM_MAX_CHARS])


def _rearm_take(session: str) -> str | None:
    if not session:
        return None
    with _rs._REARM_LOCK:
        item = _rs._REARM.pop(session, None)
    if not item:
        return None
    stamped, text = item
    if (time.monotonic() - stamped) > _rs.REARM_TTL_SECONDS:
        return None
    return text

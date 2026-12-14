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
_SKILL_SWARM_INVOKED_RE = re.compile(
    r"""(?:\bThe user has invoked the ["']swarm["'] skill\b|^/swarm(?:\s|$))""",
    re.IGNORECASE,
)
_SWARM_STATUS_CMD_RE = re.compile(
    r"^/swarm(?:-status|\s+(?:status|stop|off|disarm|suspend|resume|help)\b)",
    re.IGNORECASE,
)
_SWARM_STOP_CMD_RE = re.compile(
    r"^/swarm(?:-status\s+(?:stop|off|disarm)|\s+(?:stop|off|disarm))\b",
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
_MARKDOWN_FENCE_OR_CODE_RE = re.compile(r"```[\s\S]*?```|`[^`\n]+`")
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
_OPT_IN_LAUNCH_RE = re.compile(
    r"(?:"
    r"\b(?:use|start|launch|run|create|spin\s+up|open|invoke|activate|trigger|deploy)\s+"
    r"(?:(?:a|the|an|this|that|our|my|new)\s+){0,2}(?:hermes[- ]?)?swarm(?!-[\w])"
    r"|\b(?:run|build|implement|fix|refactor|ship|do|solve|handle|execute|audit|review|write|make|work\s+on)\b[^.\n?!]{0,60}"
    r"\b(?:with|via|using|as)\s+(?:(?:a|the|an|this|that|our|my|new)\s+){0,2}(?:hermes[- ]?)?swarm(?!-[\w])"
    r"|\bswarm\s+(?:this|it|them|the\s+(?:task|project|repo|app|codebase)|our\s+agents|a\s+team)\b"
    # COLD-05: a bare `swarm mode` is Docker/Kubernetes product vocabulary, never a request.
    # Only the Hermes-qualified form ("hermes swarm mode" / "hermes-swarm mode") may arm.
    r"|\bhermes[- ]?swarm\s+(?:edition|mode)\b"
    # `swarm edition` stays a Hermes-only product label (v22 A3); no Docker/K8s product says it.
    r"|\bswarm\s+edition\b"
    # FRIC-05: natural launch phrasings. "spawn/assemble/get/have a swarm", "put a swarm on it".
    # `(?!-[\w])` keeps hyphenated package identifiers (`swarm-js`, `swarm-cli`, `swarm-*`) out:
    # "npm i swarm-js" is a dependency, not a request. A closed negative list keeps the idioms
    # ("a swarm of bees", "a swarm of errors") from arming a launch.
    r"|\b(?:spawn|assemble|convene|stand\s+up|put(?:\s+together)?|bring\s+up|get|have|form|raise)\s+"
    r"(?:(?:me|us|myself)\s+)?(?:(?:a|the|an|this|that|our|my|new|whole)\s+){0,2}(?:hermes[- ]?)?swarm(?!-[\w])"
    r"(?!\s+of\s+(?:bees?|birds?|errors?|bugs?|issues?|alerts?|notifications?|warnings?|"
    r"messages?|emails?|tweets?|prompts?|requests?|tests?|failures?|problems?)\b)"
    # FRIC-05: "a swarm of <roles>" / "a swarm of 5 agents" — the role noun is what makes it a
    # crew request rather than scenery, so the list is closed on purpose.
    r"|\b(?:(?:a|the|an|this|that|our|my|new|whole)\s+)?swarm\s+of\s+"
    r"(?:\d+\s+|a\s+few\s+|several\s+)?(?:agents?|sub-?agents?|teammates?|coders?|developers?|"
    r"engineers?|workers?|helpers?|specialists?|researchers?|reviewers?|verifiers?|testers?|analysts?)\b"
    # FRIC-05: "put a team of agents on it" — the same intent expressed without the word swarm.
    r"|\b(?:put|set|task|have|get|assemble|spin\s+up|stand\s+up|organi[sz]e|form|create|build|manage)\s+"
    r"(?:(?:me|us)\s+)?(?:(?:a|the|an|this|that|our|my|new)\s+)?team\s+of\s+"
    r"(?:\d+\s+|several\s+|a\s+few\s+|three\s+|four\s+|five\s+)?(?:\w+\s+){0,2}?"
    r"(?:agents?|sub-?agents?|teammates?|coders?|developers?|engineers?)\b"
    r")",
    re.IGNORECASE,
)
# COLD-05: Docker Swarm / Kubernetes "swarm mode" talk must never arm Vision-Only Primary.
# A product-scoped `swarm` mention is blanked out before _OPT_IN_LAUNCH_RE runs, so a message
# that both names Docker and asks for a real swarm ("Use a swarm to update docker-compose.yml")
# still arms, while "How do I enable Docker Swarm mode?" cannot.
_PRODUCT_SWARM_TERM_RE = re.compile(
    r"\b(?:docker(?:\s*[- ]?\s*compose)?|k8s|kubernetes)\b",
    re.IGNORECASE,
)
# A `swarm` word that is not already part of the Hermes product name (hermes-swarm).
_BARE_SWARM_RE = re.compile(r"(?<!hermes-)(?<!hermes )\bswarm\b", re.IGNORECASE)
_PRODUCT_SWARM_PHRASE_RE = re.compile(
    r"(?:"
    r"\b(?:docker(?:\s*[- ]?\s*compose)?|k8s|kubernetes)\b\s*(?:'s\s+)?(?<!hermes-)(?<!hermes )\bswarm\b"
    r"|(?<!hermes-)(?<!hermes )\bswarm\b\s+(?:mode|clusters?|services?|nodes?|managers?|workers?|stacks?|overlay|tasks?)\b"
    r"[^\n]{0,40}?\b(?:docker(?:\s*[- ]?\s*compose)?|k8s|kubernetes)\b"
    r")",
    re.IGNORECASE,
)
_ATTACHED_CONTEXT_SPLIT_RE = re.compile(r"(?:^|\r?\n)--- Attached Context ---(?:\r?\n|$)")
_CONTEXT_WARNINGS_SPLIT_RE = re.compile(r"(?:^|\r?\n)--- Context Warnings ---(?:\r?\n|$)")
_ATTACHED_HEADER_SPLIT_RE = re.compile(
    r"(?=(?:^|\r?\n)(?:📄\s+@file:|📁\s+@folder:|🌐\s+@url:|📌\s+@|🧾\s+git\s+)\S+[^\r\n]*\([^\r\n)]+\)\s*(?:\r?\n|$))"
)
_COMPOSER_PASTE_HEADER_RE = re.compile(r"^📄\s+@file:(?P<path>.+?)\s+\([\d,]+\s+tokens?\)\s*$")
_FENCE_OPEN_RE = re.compile(r"^(`{3,})[^\r\n]*\r?\n(.*)$", re.DOTALL)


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
    s = str(segment or "").strip()
    if not s or _SWARM_STATUS_CMD_RE.match(s):
        return False
    if s.startswith(("Start a persistent-teammate swarm for ", "[swarm] Start an autonomous")):
        return True
    return bool(_SKILL_SWARM_INVOKED_RE.search(s))


def _strip_product_swarm_phrases(text: str) -> str:
    """Blank Docker/Kubernetes `swarm` mentions so product talk can never look like a launch."""
    if not _PRODUCT_SWARM_PHRASE_RE.search(text):
        return text
    return _PRODUCT_SWARM_PHRASE_RE.sub(" ", text)


def _is_product_swarm_mode_talk(text: str) -> bool:
    """True when every bare `swarm` mention belongs to a Docker/Kubernetes product phrase (COLD-05)."""
    if not _BARE_SWARM_RE.search(text) or not _PRODUCT_SWARM_TERM_RE.search(text):
        return False
    return not _BARE_SWARM_RE.search(_strip_product_swarm_phrases(text))


def _is_opt_in_text_segment(segment: str) -> bool:
    s = str(segment or "").strip()
    if not s or _SWARM_STATUS_CMD_RE.match(s):
        return False
    if _is_slash_or_skill_segment(s):
        return True
    if _OPT_IN_NEGATION_RE.search(s) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(s):
        return False
    # Strip markdown code blocks/inline code so quoting `use a swarm` in prose never arms swarm.
    prose = _MARKDOWN_FENCE_OR_CODE_RE.sub(" ", s)
    # COLD-05: "docker swarm", "docker-compose … swarm mode", "k8s/kubernetes swarm" are
    # third-party product talk, not a request to launch the Hermes swarm.
    if _is_product_swarm_mode_talk(prose):
        return False
    return bool(_OPT_IN_LAUNCH_RE.search(_strip_product_swarm_phrases(prose)))


def _is_slash_or_skill_opt_in_message(text: Any) -> bool:
    if _is_synthetic_user_frame(text):
        return False
    raw = _extract_message_text(text, 262144).strip()
    if not raw:
        return False
    user_body, paste_texts = _split_user_body_and_composer_pastes(raw)
    body_clean = user_body.strip()
    if _SWARM_STATUS_CMD_RE.match(body_clean):
        return False
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return False
    if _is_slash_or_skill_segment(body_clean):
        return True
    return any(
        _is_slash_or_skill_segment(p)
        and not (_OPT_IN_NEGATION_RE.search(p) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(p))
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
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return True, False
    for p in paste_texts:
        p_clean = str(p or "").strip()
        if _SWARM_STOP_CMD_RE.match(p_clean):
            return True, True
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
    if _SWARM_STATUS_CMD_RE.match(body_clean):
        return False
    if _OPT_IN_NEGATION_RE.search(body_clean) or _OPT_IN_DIAGNOSTIC_QUESTION_RE.search(body_clean):
        return False
    if _is_opt_in_text_segment(body_clean):
        return True
    return any(_is_opt_in_text_segment(p) for p in paste_texts)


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


def _maybe_title_composer_paste_session(session_id: str, user_msg: Any) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _rs._TITLED_PASTE_LOCK:
        if sid in _rs._TITLED_PASTE_SESSIONS:
            return
    clean_prompt = _composer_paste_title_prompt(user_msg)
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
                try:
                    upgrade_target(hold, hold, sid, clean_prompt, persistence=hold)
                finally:
                    hold.close()
                    hold = None
        except Exception as exc:
            _rs.logger.debug("composer-pastes native titling skipped: %s", exc)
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
        threading.Thread(target=_run_title, name="swarm-paste-title", daemon=True).start()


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


def _iter_wrapped_tool_calls(tool_name: str, args: Any) -> list[tuple[str, dict[str, Any]]]:
    payload = _rs._args_dict(args)
    if tool_name != "tool_call":
        return [(tool_name, payload)]
    calls = payload.get("calls")
    if isinstance(calls, str):
        try:
            calls = json.loads(calls)
        except Exception:
            calls = None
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

"""Native ``ctx.llm`` micro-calls and optional ``agent.acp_client`` seat driver (Wave 28.2B).

Two host capabilities the swarm reuses instead of reimplementing:

* **Auxiliary micro-calls** — the plugin registers its one-shot, non-conversational tasks
  (steward, canonicalizer, utterance classifier) with ``ctx.register_auxiliary_task`` so the
  user can route each through Hermes's own auxiliary settings, and calls
  ``ctx.llm.complete(..., task=<key>)``.  No direct provider calls, no secret access.
* **Optional ACP driver** — a seat may opt into ``driver: "acp"``.  When the host ships
  ``agent.acp_client`` we wrap it as a per-seat driver confined to the lane's provisioned
  worktree cwd, clamped to ``depth=1`` (non-recursive), and checked after the turn by an
  acceptance command / verifier callback before the result is accepted.

Both paths are fail-safe: a missing host capability or a failing call returns a typed
``{"ok": False, "error_code": …}`` dict, never an exception into the runner.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import logging
import os
import shlex
import subprocess
import threading
import time
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

try:
    from . import delegation_compat as _delegation_compat
except Exception:  # pragma: no cover - flat/bare load
    _delegation_compat = None

try:
    from .._runner import host_adapter as _host_adapter  # type: ignore[no-redef]
except Exception:  # pragma: no cover
    _host_adapter = None

__all__ = [
    "ACP_DRIVER",
    "ACP_MAX_DEPTH",
    "AUXILIARY_TASKS",
    "TASK_ALIASES",
    "acp_available",
    "canonicalize",
    "classify_utterance",
    "complete_micro",
    "confine_cwd",
    "ensure_auxiliary_tasks",
    "make_acp_client",
    "post_turn_verifier_check",
    "register_auxiliary_tasks",
    "register_ctx_services",
    "reset_for_tests",
    "resolve_acp_config",
    "resolve_task_key",
    "run_acp_seat",
    "run_with_client",
    "steward_check",
]

_LOGGER = logging.getLogger("hermes_swarm.acp_worker")

ACP_DRIVER = "acp"
ACP_MAX_DEPTH = 1

#: Registered auxiliary task keys (plugin-namespaced; ``ctx.llm.complete(task=...)`` only
#: accepts keys this plugin registered, or built-ins with the host trust flag).
AUXILIARY_TASKS: dict[str, dict[str, Any]] = {
    "hermes_swarm_steward": {
        "display_name": "Hermes Swarm Steward",
        "description": "One-shot steward / hygiene check for a swarm: inspect a brief and return a compact verdict.",
        "defaults": {"provider": "auto", "model": "", "timeout": 60},
    },
    "hermes_swarm_canonicalizer": {
        "display_name": "Hermes Swarm Canonicalizer",
        "description": "One-shot normalization of a contract, brief, or artifact text into canonical shape.",
        "defaults": {"provider": "auto", "model": "", "timeout": 60},
    },
    "hermes_swarm_utterance_classifier": {
        "display_name": "Hermes Swarm Utterance Classifier",
        "description": "One-shot classification of a user utterance into an intent bucket.",
        "defaults": {"provider": "auto", "model": "", "timeout": 30},
    },
}

TASK_ALIASES: dict[str, str] = {
    "steward": "hermes_swarm_steward",
    "stewards": "hermes_swarm_steward",
    "canonicalizer": "hermes_swarm_canonicalizer",
    "canonicaliser": "hermes_swarm_canonicalizer",
    "canonicalize": "hermes_swarm_canonicalizer",
    "utterance_classifier": "hermes_swarm_utterance_classifier",
    "classifier": "hermes_swarm_utterance_classifier",
    "utterance": "hermes_swarm_utterance_classifier",
}

_REGISTERED: dict[int, set[str]] = {}
_REGISTER_LOCK = threading.Lock()


def reset_for_tests() -> None:
    with _REGISTER_LOCK:
        _REGISTERED.clear()


def _host_adapter_obj() -> Any:
    if _host_adapter is None:
        return None
    try:
        return _host_adapter.host_adapter()
    except Exception:
        return None


# ── auxiliary tasks + ctx.llm micro-calls ────────────────────────────────────
def resolve_task_key(task: str) -> str:
    raw = str(task or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if raw in AUXILIARY_TASKS:
        return raw
    if low in TASK_ALIASES:
        return TASK_ALIASES[low]
    return ""


def _supported_kwargs(fn: Any, candidates: Mapping[str, Any]) -> dict[str, Any]:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return dict(candidates)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(candidates)
    return {k: v for k, v in candidates.items() if k in params}


def register_auxiliary_tasks(ctx: Any) -> dict[str, Any]:
    """Register this plugin's one-shot auxiliary tasks with the host (idempotent)."""
    out: dict[str, Any] = {"ok": True, "registered": [], "skipped": [], "errors": []}
    reg = getattr(ctx, "register_auxiliary_task", None) if ctx is not None else None
    if not callable(reg):
        out["ok"] = False
        out["reason"] = "host has no register_auxiliary_task"
        return out
    with _REGISTER_LOCK:
        already = _REGISTERED.setdefault(id(ctx), set())
        for key, spec in AUXILIARY_TASKS.items():
            if key in already:
                out["skipped"].append(key)
                continue
            kw = _supported_kwargs(
                reg,
                {
                    "display_name": spec["display_name"],
                    "description": spec["description"],
                    "defaults": dict(spec.get("defaults") or {}),
                },
            )
            try:
                reg(key, **kw)
            except Exception as exc:
                out["errors"].append({"key": key, "error": str(exc)})
                continue
            already.add(key)
            out["registered"].append(key)
        if out["errors"] and not out["registered"]:
            out["ok"] = False
    return out


def ensure_auxiliary_tasks(ctx: Any) -> dict[str, Any]:
    return register_auxiliary_tasks(ctx)


def register_ctx_services(ctx: Any) -> dict[str, Any]:
    """One call for plugin registration: auxiliary tasks only (no DelegationProvider)."""
    return {"auxiliary_tasks": register_auxiliary_tasks(ctx)}


def _usage_dict(usage: Any) -> dict[str, Any]:
    if usage is None:
        return {}
    if isinstance(usage, Mapping):
        return dict(usage)
    if is_dataclass(usage):
        with contextlib.suppress(Exception):
            return asdict(usage)
    out: dict[str, Any] = {}
    for key in (
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "cost_usd",
    ):
        val = getattr(usage, key, None)
        if val is not None:
            out[key] = val
    return out


def _result_text_and_meta(result: Any) -> tuple[str, dict[str, Any]]:
    if result is None:
        return "", {}
    if isinstance(result, str):
        return result, {}
    if isinstance(result, Mapping):
        text = str(result.get("text") or result.get("content") or "")
        meta = {k: result.get(k) for k in ("provider", "model", "agent_id", "usage", "audit") if result.get(k) is not None}
        return text, meta
    text = str(getattr(result, "text", "") or getattr(result, "content", "") or "")
    meta: dict[str, Any] = {}
    for key in ("provider", "model", "agent_id", "audit"):
        val = getattr(result, key, None)
        if val is not None:
            meta[key] = val
    usage = getattr(result, "usage", None)
    if usage is not None:
        meta["usage"] = _usage_dict(usage)
    return text, meta


def complete_micro(
    ctx: Any,
    prompt: str = "",
    *,
    task: str = "canonicalizer",
    system: str = "",
    messages: list[dict[str, Any]] | None = None,
    max_tokens: int | None = None,
    timeout: float | None = None,
    temperature: float | None = None,
    purpose: str | None = None,
) -> dict[str, Any]:
    """Route one non-conversational micro-call through ``ctx.llm.complete(task=...)``."""
    key = resolve_task_key(task)
    if not key:
        return {
            "ok": False,
            "task": str(task or ""),
            "error": f"unknown auxiliary task {task!r}",
            "error_code": "unknown_task",
        }
    ensure_auxiliary_tasks(ctx)
    llm = getattr(ctx, "llm", None) if ctx is not None else None
    complete = getattr(llm, "complete", None) if llm is not None else None
    if not callable(complete):
        return {
            "ok": False,
            "task": key,
            "error": "ctx.llm.complete is unavailable on this host",
            "error_code": "llm_unavailable",
        }
    if messages is None:
        user_text = str(prompt or "").strip()
        if not user_text:
            return {"ok": False, "task": key, "error": "prompt is empty", "error_code": "empty_prompt"}
        msgs: list[dict[str, Any]] = []
        if str(system or "").strip():
            msgs.append({"role": "system", "content": str(system)})
        msgs.append({"role": "user", "content": str(prompt)})
    else:
        msgs = [dict(m) for m in messages if isinstance(m, Mapping)]
        if not msgs:
            return {"ok": False, "task": key, "error": "messages are empty", "error_code": "empty_prompt"}
    kw: dict[str, Any] = {"task": key}
    if max_tokens is not None:
        kw["max_tokens"] = int(max_tokens)
    if timeout is not None:
        kw["timeout"] = float(timeout)
    if temperature is not None:
        kw["temperature"] = float(temperature)
    if purpose:
        kw["purpose"] = str(purpose)
    try:
        result = complete(msgs, **kw)
    except Exception as exc:
        code = (
            "trust_denied"
            if isinstance(exc, PermissionError) or "TrustError" in type(exc).__name__
            else "llm_error"
        )
        return {"ok": False, "task": key, "error": str(exc), "error_code": code}
    text, meta = _result_text_and_meta(result)
    out: dict[str, Any] = {
        "ok": True,
        "task": key,
        "text": text,
        "source": "ctx.llm.complete",
    }
    out.update(meta)
    return out


def canonicalize(ctx: Any, text: str, **kwargs: Any) -> dict[str, Any]:
    return complete_micro(ctx, text, task="canonicalizer", **kwargs)


def classify_utterance(ctx: Any, text: str, **kwargs: Any) -> dict[str, Any]:
    return complete_micro(ctx, text, task="utterance_classifier", **kwargs)


def steward_check(ctx: Any, text: str, **kwargs: Any) -> dict[str, Any]:
    return complete_micro(ctx, text, task="steward", **kwargs)


# ── optional ACP driver ──────────────────────────────────────────────────────
def _acp_client_class() -> Any:
    adapter = _host_adapter_obj()
    seam = getattr(adapter, "acp_client", None) if adapter is not None else None
    getter = getattr(seam, "client_class", None) if seam is not None else None
    if callable(getter):
        with contextlib.suppress(Exception):
            cls = getter()
            if callable(cls):
                return cls
    try:
        import importlib

        mod = importlib.import_module("agent.acp_client")
        cls = getattr(mod, "ACPClient", None)
        if callable(cls):
            return cls
    except Exception:
        pass
    return None


def acp_available() -> bool:
    return callable(_acp_client_class())


def _delegation_section(config: Any) -> dict[str, Any]:
    if not isinstance(config, Mapping):
        return {}
    section = config.get("delegation")
    if isinstance(section, Mapping):
        return dict(section)
    if any(k in config for k in ("command", "args", "acp_command", "acp_args", "provider", "model")):
        return dict(config)
    return {}


def resolve_acp_config(ctx: Any = None, *, config: Any = None) -> dict[str, Any]:
    """Resolve the ACP command/args for a seat from delegation config (no secrets exposed)."""
    cfg = config if isinstance(config, Mapping) else None
    if cfg is None and _delegation_compat is not None:
        with contextlib.suppress(Exception):
            cfg = _delegation_compat.load_host_config()
    section = _delegation_section(cfg or {})
    command = str(section.get("command") or section.get("acp_command") or "").strip()
    raw_args = section.get("args") if section.get("args") is not None else section.get("acp_args")
    if isinstance(raw_args, str):
        args = shlex.split(raw_args)
    elif isinstance(raw_args, (list, tuple)):
        args = [str(x) for x in raw_args if str(x)]
    else:
        args = []
    if not command:
        provider = str(section.get("provider") or "").strip()
        if provider:
            resolver = None
            try:
                # Public plugin API (hermes_cli/data/plugin_api.json):
                # hermes_cli.auth:resolve_external_process_provider_credentials.
                from hermes_cli.auth import (  # type: ignore[import-not-found]
                    resolve_external_process_provider_credentials as resolver,
                )
            except Exception:
                resolver = None
            with contextlib.suppress(Exception):
                if callable(resolver):
                    creds = resolver(provider)
                    if isinstance(creds, Mapping):
                        command = str(creds.get("command") or "").strip()
                        raw_cred_args = creds.get("args")
                        if isinstance(raw_cred_args, (list, tuple)):
                            args = [str(x) for x in raw_cred_args if str(x)]
                        elif isinstance(raw_cred_args, str):
                            args = shlex.split(raw_cred_args)
                        model = str(creds.get("model") or "").strip()
                        if model:
                            section.setdefault("model", model)
    timeout_raw = section.get("timeout") or section.get("acp_timeout")
    try:
        timeout = float(timeout_raw) if timeout_raw not in (None, "") else 120.0
    except (TypeError, ValueError):
        timeout = 120.0
    return {
        "command": command,
        "args": args,
        "model": str(section.get("model") or "").strip(),
        "timeout": timeout,
    }


def confine_cwd(worktree_path: str | Path | None) -> str:
    """Return the resolved lane worktree cwd or raise (never falls back to project root)."""
    raw = str(worktree_path or "").strip()
    if not raw:
        raise ValueError("acp driver requires the lane worktree_path (no project-root fallback)")
    p = Path(raw).expanduser()
    try:
        resolved = p.resolve()
    except Exception as exc:
        raise ValueError(f"acp lane worktree cwd is not resolvable: {raw!r} ({exc})") from exc
    if not resolved.is_dir():
        raise ValueError(f"acp lane worktree cwd does not exist: {resolved}")
    return str(resolved)


def make_acp_client(
    cwd: str | Path,
    *,
    command: str = "",
    args: list[str] | tuple[str, ...] | None = None,
    client_class: Any = None,
    timeout: float | None = None,
) -> Any:
    """Construct the host's ACP client confined to *cwd* (which must be the lane worktree)."""
    confined = confine_cwd(cwd)
    cls = client_class if callable(client_class) else _acp_client_class()
    if not callable(cls):
        raise RuntimeError("agent.acp_client is unavailable on this host")
    arg_list = [str(a) for a in (args or []) if str(a)]
    candidates: dict[str, Any] = {
        "acp_command": str(command or "") or None,
        "acp_args": arg_list,
        "acp_cwd": confined,
    }
    if timeout is not None:
        candidates["timeout"] = timeout
    kwargs = _supported_kwargs(cls, candidates)
    try:
        return cls(**kwargs)
    except TypeError:
        # Some test doubles expose ``command``/``args`` rather than the ACP-prefixed names.
        alt: dict[str, Any] = {}
        if command:
            alt["command"] = str(command)
        if arg_list:
            alt["args"] = arg_list
        alt["acp_cwd"] = confined
        if timeout is not None:
            alt["timeout"] = timeout
        return cls(**_supported_kwargs(cls, alt))


def _extract_completion(resp: Any) -> tuple[str, str, Any, str]:
    if resp is None:
        return "", "", None, ""
    if isinstance(resp, Mapping):
        choices = resp.get("choices") or []
        msg = (choices[0] or {}).get("message") if choices and isinstance(choices[0], Mapping) else {}
        if not isinstance(msg, Mapping):
            msg = {}
        return (
            str(msg.get("content") or ""),
            str(msg.get("reasoning_content") or msg.get("reasoning") or ""),
            msg.get("tool_calls"),
            str(resp.get("model") or ""),
        )
    choices = getattr(resp, "choices", None) or []
    msg = getattr(choices[0], "message", None) if choices else None
    return (
        str(getattr(msg, "content", "") or ""),
        str(getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or ""),
        getattr(msg, "tool_calls", None),
        str(getattr(resp, "model", "") or ""),
    )


def run_with_client(
    client: Any,
    prompt: str,
    *,
    model: str | None = None,
    system: str = "",
    timeout: float | None = None,
    depth: int = 1,
) -> dict[str, Any]:
    """Run one ACP client turn, clamped to depth=1 (non-recursive)."""
    try:
        requested_depth = int(depth or 1)
    except (TypeError, ValueError):
        requested_depth = 1
    depth_clamped = requested_depth != ACP_MAX_DEPTH
    effective_depth = ACP_MAX_DEPTH
    messages: list[dict[str, Any]] = []
    if str(system or "").strip():
        messages.append({"role": "system", "content": str(system)})
    messages.append({"role": "user", "content": str(prompt or "")})
    chat = getattr(client, "chat", None)
    completions = getattr(chat, "completions", None) if chat is not None else None
    create = getattr(completions, "create", None) if completions is not None else None
    if not callable(create):
        raise RuntimeError("ACP client does not expose chat.completions.create")
    kwargs: dict[str, Any] = {"messages": messages}
    if model:
        kwargs["model"] = model
    if timeout is not None:
        kwargs["timeout"] = float(timeout)
    resp = create(**kwargs)
    text, reasoning, tool_calls, resp_model = _extract_completion(resp)
    return {
        "ok": True,
        "text": text,
        "reasoning": reasoning,
        "tool_calls": tool_calls,
        "model": resp_model or (model or ""),
        "depth": effective_depth,
        "max_depth": ACP_MAX_DEPTH,
        "depth_clamped": depth_clamped,
    }


def post_turn_verifier_check(
    *,
    cwd: str | Path,
    acceptance_cmd: str = "",
    verifier: Callable[..., Any] | None = None,
    result_text: str = "",
    prompt: str = "",
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Check an ACP seat turn after the fact (acceptance command and/or verifier callback)."""
    try:
        confined = confine_cwd(cwd)
    except Exception as exc:
        return {
            "ok": False,
            "checked": True,
            "kind": "cwd",
            "error": str(exc),
        }
    context = {
        "cwd": confined,
        "acceptance_cmd": str(acceptance_cmd or ""),
        "result_text": str(result_text or ""),
        "prompt": str(prompt or ""),
    }
    if callable(verifier):
        try:
            raw = verifier(context)
        except TypeError:
            try:
                raw = verifier(**context)
            except Exception as exc:
                return {"ok": False, "checked": True, "kind": "verifier", "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "checked": True, "kind": "verifier", "error": str(exc)}
        if isinstance(raw, Mapping):
            out = dict(raw)
            out.setdefault("checked", True)
            out.setdefault("kind", "verifier")
            out["ok"] = bool(out.get("ok"))
            return out
        if isinstance(raw, bool):
            return {"ok": raw, "checked": True, "kind": "verifier"}
        return {"ok": bool(raw), "checked": True, "kind": "verifier", "detail": str(raw or "")}
    cmd = str(acceptance_cmd or "").strip()
    if not cmd:
        # No acceptance command configured: still record the worktree confinement check and
        # flag that the independent @verifier review is the remaining gate.
        return {
            "ok": True,
            "checked": True,
            "kind": "worktree_confinement",
            "cwd": confined,
            "deferred_to_verifier": True,
        }
    try:
        run_kwargs: dict[str, Any] = {
            "shell": True,
            "cwd": confined,
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": max(1.0, float(timeout or 120.0)),
            "check": False,
        }
        if os.name == "nt":
            run_kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)
        proc = subprocess.run(cmd, **run_kwargs)
        output = ((proc.stdout or "") + (proc.stderr or ""))[-4000:]
        return {
            "ok": int(proc.returncode) == 0,
            "checked": True,
            "kind": "command",
            "command": cmd,
            "returncode": int(proc.returncode),
            "output": output,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "checked": True,
            "kind": "command",
            "command": cmd,
            "error": f"verifier command timed out after {timeout}s",
        }
    except Exception as exc:
        return {
            "ok": False,
            "checked": True,
            "kind": "command",
            "command": cmd,
            "error": str(exc),
        }


def run_acp_seat(
    ctx: Any = None,
    *,
    scope_id: str = "",
    child_session: str = "",
    member: Any = None,
    scope: Any = None,
    step: Any = None,
    packet: Any = None,
    prompt: str = "",
    context: str = "",
    cwd: str | Path | None = None,
    depth: int = 1,
    conn: Any = None,
    acceptance_cmd: str | None = None,
    client_factory: Callable[..., Any] | None = None,
    config: Any = None,
    timeout: float | None = None,
    verifier: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Execute one seat turn through the optional ``agent.acp_client`` driver."""
    mem = dict(member) if isinstance(member, Mapping) else {}
    pkt = dict(packet) if isinstance(packet, Mapping) else {}
    stp = dict(step) if isinstance(step, Mapping) else {}
    raw_cwd = cwd or mem.get("worktree_path") or pkt.get("worktree_path") or stp.get("worktree_path") or ""
    try:
        confined = confine_cwd(raw_cwd)
    except Exception as exc:
        return {
            "ok": False,
            "driver": ACP_DRIVER,
            "cwd": str(raw_cwd or ""),
            "depth": ACP_MAX_DEPTH,
            "error": str(exc),
            "error_code": "acp_cwd_required",
        }
    cfg = resolve_acp_config(ctx, config=config)
    route_model = str(pkt.get("route_model") or "").strip()
    model = str(route_model or cfg.get("model") or "").strip() or None
    effective_timeout = float(timeout if timeout is not None else cfg.get("timeout") or 120.0)
    user_prompt = str(prompt or "").strip() or str(mem.get("goal") or pkt.get("objective") or "Continue your assigned work.").strip()
    ctx_text = str(context or "").strip()
    full_prompt = user_prompt + (f"\n\nContext:\n{ctx_text}" if ctx_text else "")
    try:
        if callable(client_factory):
            client = client_factory(
                cwd=confined,
                command=str(cfg.get("command") or ""),
                args=list(cfg.get("args") or []),
                timeout=effective_timeout,
            )
        else:
            client = make_acp_client(
                confined,
                command=str(cfg.get("command") or ""),
                args=list(cfg.get("args") or []),
                timeout=effective_timeout,
            )
    except Exception as exc:
        return {
            "ok": False,
            "driver": ACP_DRIVER,
            "cwd": confined,
            "depth": ACP_MAX_DEPTH,
            "error": str(exc),
            "error_code": "acp_unavailable",
        }
    try:
        turn = run_with_client(
            client,
            full_prompt,
            model=model,
            timeout=effective_timeout,
            depth=depth,
        )
    except Exception as exc:
        return {
            "ok": False,
            "driver": ACP_DRIVER,
            "cwd": confined,
            "depth": ACP_MAX_DEPTH,
            "error": str(exc),
            "error_code": "acp_error",
        }
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                close()
    cmd = (
        str(acceptance_cmd)
        if acceptance_cmd is not None
        else str(pkt.get("acceptance_cmd") or stp.get("evidence_cmd") or "").strip()
    )
    check = post_turn_verifier_check(
        cwd=confined,
        acceptance_cmd=cmd,
        verifier=verifier,
        result_text=str(turn.get("text") or ""),
        prompt=full_prompt,
        timeout=effective_timeout,
    )
    ok = bool(turn.get("ok")) and bool(check.get("ok"))
    out: dict[str, Any] = {
        "ok": ok,
        "driver": ACP_DRIVER,
        "depth": ACP_MAX_DEPTH,
        "depth_clamped": bool(turn.get("depth_clamped")),
        "cwd": confined,
        "text": str(turn.get("text") or ""),
        "model": turn.get("model") or model or "",
        "verification": check,
        "scope_id": str(scope_id or ""),
        "child_session": str(child_session or ""),
        "ts": time.time(),
    }
    if not ok:
        out["error_code"] = "verifier_failed" if not check.get("ok") else "acp_turn_failed"
        out["error"] = str(check.get("error") or "post-turn verifier check failed")
    return out

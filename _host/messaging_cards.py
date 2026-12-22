"""Pattern-scoped gateway messaging cards (Slack, Telegram, Discord, Teams, Matrix).

Wave 28.21A. A single in-place progress card per swarm step with inline
``swarm:approve`` / ``swarm:option`` / ``swarm:undo`` buttons:

* every callback / platform event is **pattern-scoped** (``^swarm:``): anything else — a
  core approval button, another plugin's action — is reported ``handled: False`` and never
  acknowledged or swallowed;
* privileged actions (approve / undo) authorize the caller against the host-attested
  ``HERMES_SESSION_ACTOR_ID`` (or an explicit ``allowed_actors`` set); an unauthenticated
  actor is refused loudly;
* platform hooks are zero-monkeypatch: they only use the public ``ctx.register_slack_action_handler``,
  ``ctx.register_platform_handler`` and the ``gateway_platform_event`` lifecycle hook, each
  guarded so an older host degrades instead of failing to load.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import weakref
from collections import OrderedDict
from typing import Any, Callable, Mapping

__all__ = [
    "ACTION_PREFIX",
    "TELEGRAM_PATTERN",
    "PLATFORMS",
    "CARD_ACTIONS",
    "PRIVILEGED_ACTIONS",
    "is_scoped_action",
    "authorize_action",
    "build_progress_card",
    "handle_callback",
    "handle_slack_action",
    "handle_platform_event",
    "register_slack_handlers",
    "register_platform_handlers",
    "register_gateway_event_hook",
    "register_messaging_surfaces",
    "reset_cards",
]

ACTION_PREFIX = "swarm:"
#: Callback-data scope owned by this plugin. Everything else belongs to the host/other plugins.
TELEGRAM_PATTERN = r"^swarm:"
DEFAULT_PATTERN = r"^swarm:"
PLATFORMS: tuple[str, ...] = ("slack", "telegram", "discord", "teams", "matrix")
CARD_ACTIONS: tuple[str, ...] = ("approve", "option", "undo")
PRIVILEGED_ACTIONS: frozenset[str] = frozenset({"approve", "undo"})
_ACTION_LABELS = {
    "en": {"approve": "Approve", "option": "Choose option", "undo": "Undo"},
    "ar": {"approve": "موافقة", "option": "اختر خياراً", "undo": "تراجع"},
}

_CARDS_LOCK = threading.Lock()
_CARDS: dict[str, dict[str, Any]] = {}


def reset_cards() -> None:
    """Test hook: drop every tracked in-place card."""
    with _CARDS_LOCK:
        _CARDS.clear()


def _pattern_re(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern or DEFAULT_PATTERN)


def is_scoped_action(action_id: Any, pattern: str = DEFAULT_PATTERN) -> bool:
    """True when ``action_id`` belongs to this plugin's ``^swarm:`` namespace."""
    if not isinstance(action_id, str) or not action_id.strip():
        return False
    try:
        return _pattern_re(pattern).match(action_id.strip()) is not None
    except re.error:
        return action_id.strip().startswith(ACTION_PREFIX)


def _actor_from_env() -> str:
    return str(os.environ.get("HERMES_SESSION_ACTOR_ID") or "").strip()


def _actor_id_from(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Mapping):
        for key in ("actor_id", "user_id", "id"):
            if value.get(key) is not None:
                return str(value.get(key)).strip()
        user = value.get("user")
        if isinstance(user, Mapping):
            if user.get("id") is not None:
                return str(user["id"]).strip()
        elif isinstance(user, str):
            return user.strip()
    return ""


def authorize_action(
    action: str,
    *,
    actor_id: str = "",
    allowed_actors: Any = None,
) -> dict[str, Any]:
    """Authorize a card action; privileged actions require a non-empty, allowed actor id."""
    act = str(action or "").strip().lower()
    actor = str(actor_id or "").strip() or _actor_from_env()
    if act not in CARD_ACTIONS:
        return {"ok": False, "error": f"unknown swarm card action: {act or '<empty>'}"}
    if act not in PRIVILEGED_ACTIONS:
        return {"ok": True, "actor_id": actor, "privileged": False}
    if not actor:
        return {
            "ok": False,
            "error": "privileged action requires HERMES_SESSION_ACTOR_ID",
            "error_code": "actor_required",
            "privileged": True,
        }
    if allowed_actors:
        allowed = {str(a).strip() for a in allowed_actors if str(a).strip()}
        if allowed and actor not in allowed:
            return {
                "ok": False,
                "error": "actor is not authorized for this swarm card",
                "error_code": "actor_forbidden",
                "privileged": True,
            }
    return {"ok": True, "actor_id": actor, "privileged": True}


def build_progress_card(
    title: str,
    *,
    body: str = "",
    state: str = "running",
    actions: tuple[str, ...] = CARD_ACTIONS,
    locale: str = "en",
    pattern: str = DEFAULT_PATTERN,
) -> dict[str, Any]:
    """One in-place card payload with inline buttons (same message id edited on update)."""
    loc = "ar" if str(locale or "").lower().startswith("ar") else "en"
    labels = _ACTION_LABELS[loc]
    buttons = [
        {
            "id": f"{ACTION_PREFIX}{act}",
            "action": act,
            "label": labels.get(act, act),
            "privileged": act in PRIVILEGED_ACTIONS,
        }
        for act in actions
        if act in CARD_ACTIONS
    ]
    return {
        "version": 1,
        "title": str(title or "Swarm progress")[:200],
        "body": str(body or "")[:4000],
        "state": str(state or "running")[:32],
        "in_place": True,
        "locale": loc,
        "pattern": pattern,
        "buttons": buttons,
    }


def _card_key(platform: str, scope_id: str, step_id: Any, message_id: Any) -> str:
    return f"{platform}:{scope_id}:{step_id}:{message_id}"


def update_progress_card(
    platform: str,
    *,
    scope_id: str = "",
    step_id: Any = 0,
    message_id: Any = "",
    title: str = "",
    body: str = "",
    state: str = "running",
    actions: tuple[str, ...] = CARD_ACTIONS,
    locale: str = "en",
) -> dict[str, Any]:
    """Create or live-edit the single progress card for ``(platform, scope, step)``."""
    key = _card_key(platform, scope_id, step_id, message_id)
    card = build_progress_card(title or "Swarm", body=body, state=state, actions=actions, locale=locale)
    card.update({"key": key, "platform": platform, "scope_id": scope_id, "step_id": step_id, "ts": time.time()})
    with _CARDS_LOCK:
        _CARDS[key] = card
    return dict(card)


def _bus_module():
    try:
        from .. import bus as _bus  # type: ignore[no-redef]
        return _bus
    except Exception:
        try:
            import bus as _bus  # type: ignore[no-redef]
            return _bus
        except Exception:
            return None


def _resolve_escalation(
    *,
    conn: Any,
    scope_id: str,
    step_id: Any,
    msg_id: Any,
    actor_id: str,
    action: str,
    answer: str,
) -> dict[str, Any]:
    """Resolve the matching escalation through the bus; never raise."""
    bus_mod = _bus_module()
    if bus_mod is None:
        return {"resolved": False, "reason": "bus_unavailable"}
    try:
        if msg_id:
            fn = getattr(bus_mod, "escalation_resolve_msg", None)
            if callable(fn):
                out = fn(conn, scope_id, int(msg_id), actor_id, answer)
                return {"resolved": True, "result": out if isinstance(out, dict) else {"ok": True}}
        if step_id:
            fn = getattr(bus_mod, "escalation_resolve", None)
            if callable(fn):
                out = fn(conn, scope_id, int(step_id), actor_id, answer)
                return {"resolved": True, "result": out if isinstance(out, dict) else {"ok": True}}
    except Exception as exc:
        return {"resolved": False, "reason": f"{type(exc).__name__}: {exc}"}
    return {"resolved": False, "reason": "no_escalation_target"}


def _payload_value(payload: Any, *keys: str, default: Any = "") -> Any:
    if not isinstance(payload, Mapping):
        return default
    for key in keys:
        if payload.get(key) not in (None, ""):
            return payload[key]
    nested = payload.get("value")
    if isinstance(nested, Mapping):
        for key in keys:
            if nested.get(key) not in (None, ""):
                return nested[key]
        raw = nested.get("value")
        if raw not in (None, "") and keys and keys[0] == "option":
            return raw
    return default


def handle_callback(
    platform: str,
    action_id: str,
    *,
    actor_id: str = "",
    payload: Any = None,
    conn: Any = None,
    scope_id: str = "",
    step_id: Any = 0,
    msg_id: Any = 0,
    answer: str = "",
    allowed_actors: Any = None,
    pattern: str = DEFAULT_PATTERN,
) -> dict[str, Any]:
    """Route one gateway button callback; foreign/core buttons are left untouched."""
    plat = str(platform or "").strip().lower()
    if plat not in PLATFORMS:
        return {"ok": True, "handled": False, "reason": "unsupported_platform"}
    if not is_scoped_action(action_id, pattern):
        # Never acknowledge or swallow a core button (or another plugin's action).
        return {"ok": True, "handled": False, "reason": "out_of_scope"}
    act = str(action_id).strip()[len(ACTION_PREFIX):].strip().lower()
    if act not in CARD_ACTIONS:
        return {"ok": False, "handled": True, "reason": "unknown_action", "error": f"unknown swarm action {act!r}"}
    payload_actor = _actor_id_from(payload)
    auth = authorize_action(act, actor_id=actor_id or payload_actor, allowed_actors=allowed_actors)
    if not auth.get("ok"):
        return {
            "ok": False,
            "handled": True,
            "reason": "unauthorized",
            "error": auth.get("error"),
            "error_code": auth.get("error_code"),
            "platform": plat,
            "action": act,
        }
    actor = str(auth.get("actor_id") or "")

    if act == "option":
        chosen = str(
            _payload_value(payload, "option", "value", "choice", default="")
            or answer
        ).strip()
        answer = chosen or answer
    elif act == "approve":
        answer = answer or "approved"
    elif act == "undo":
        answer = answer or "undo"

    resolved: dict[str, Any] = {"resolved": False, "reason": "not_requested"}
    scope = str(scope_id or _payload_value(payload, "scope_id", "scope", default="")).strip()
    step = step_id or _payload_value(payload, "step_id", "step", default=0)
    mid = msg_id or _payload_value(payload, "msg_id", "message_id", default=0)
    if conn is not None and scope and act in ("approve", "option"):
        resolved = _resolve_escalation(
            conn=conn,
            scope_id=scope,
            step_id=step,
            msg_id=mid,
            actor_id=actor,
            action=act,
            answer=answer,
        )
    card = update_progress_card(
        plat,
        scope_id=scope,
        step_id=step,
        message_id=mid,
        title="Swarm escalation",
        body=str(answer or act),
        state={"approve": "approved", "undo": "undone", "option": "chosen"}.get(act, act),
        actions=(("option", "undo") if act == "approve" else CARD_ACTIONS),
    )
    return {
        "ok": True,
        "handled": True,
        "platform": plat,
        "action": act,
        "actor_id": actor,
        "scope_id": scope,
        "step_id": step,
        "answer": answer,
        "resolved": bool(resolved.get("resolved")),
        "resolution": resolved.get("result") if resolved.get("resolved") else resolved,
        "card": card,
    }


def _resolve_bus_db_path(
    *,
    ctx: Any = None,
    payload: Any = None,
    scope_id: str = "",
    actor_id: str = "",
) -> str:
    """Resolve the ``swarm_bus.db`` path for interactive escalation callbacks."""
    if isinstance(payload, Mapping):
        explicit = str(payload.get("db_path") or "").strip()
        if explicit:
            return explicit
    for env_key in ("HERMES_SWARM_DB_PATH", "HERMES_SWARM_DB", "HERMES_SWARM_BUS_DB"):
        env_val = str(os.environ.get(env_key) or "").strip()
        if env_val:
            return env_val
    if ctx is not None:
        for attr in ("plugin_db_path", "db_path"):
            fn = getattr(ctx, attr, None)
            if callable(fn):
                try:
                    val = fn()
                    if val:
                        return str(val)
                except Exception:
                    pass
    bus_mod = _bus_module()
    if bus_mod is not None:
        for candidate_id in (str(scope_id or "").strip(), str(actor_id or "").strip()):
            if not candidate_id:
                continue
            fn = getattr(bus_mod, "db_path_for_session", None)
            if callable(fn):
                try:
                    resolved = fn(candidate_id, create_for_owner=False)
                    if resolved and os.path.isfile(str(resolved)):
                        return str(resolved)
                except Exception:
                    pass
        for fn_name in ("default_db_path", "db_path"):
            fn = getattr(bus_mod, fn_name, None)
            if callable(fn):
                try:
                    val = fn()
                    if val:
                        return str(val)
                except Exception:
                    pass
    return ""


def _open_bus_conn(
    *,
    conn: Any = None,
    ctx: Any = None,
    payload: Any = None,
    scope_id: str = "",
    actor_id: str = "",
) -> tuple[Any, bool]:
    """Open a non-pooled bus connection when an existing bus DB is reachable; never raises."""
    if conn is not None:
        return conn, False
    if isinstance(payload, Mapping) and payload.get("conn") is not None:
        return payload.get("conn"), False
    bus_mod = _bus_module()
    if bus_mod is None:
        return None, False
    connect = getattr(bus_mod, "connect", None)
    if not callable(connect):
        return None, False
    db_file = _resolve_bus_db_path(ctx=ctx, payload=payload, scope_id=scope_id, actor_id=actor_id)
    if not db_file or not os.path.isfile(db_file):
        return None, False
    try:
        try:
            opened = connect(db_file, pooled=False)
        except TypeError:
            opened = connect(db_file)
        return opened, True
    except Exception:
        return None, False


async def handle_slack_action(
    ack: Any,
    body: Any,
    action: Any,
    *,
    ctx: Any = None,
    conn: Any = None,
    allowed_actors: Any = None,
) -> dict[str, Any]:
    """``slack_bolt`` action callback: acknowledges only our own ``swarm:`` actions."""
    action_id = ""
    if isinstance(action, Mapping):
        action_id = str(action.get("action_id") or action.get("action") or "")
    else:
        action_id = str(getattr(action, "action_id", "") or getattr(action, "action", "") or "")
    if not is_scoped_action(action_id):
        return {"ok": True, "handled": False, "reason": "out_of_scope"}
    try:
        if callable(ack):
            out = ack()
            if hasattr(out, "__await__"):
                await out
    except Exception:
        pass
    payload = body if isinstance(body, Mapping) else {}
    actor = _actor_id_from(payload) or str(payload.get("user_id") or payload.get("user") or "")
    if isinstance(payload.get("user"), Mapping):
        actor = actor or str(payload["user"].get("id") or "")
    scope = str(payload.get("scope_id") or _payload_value(payload, "scope_id", "scope", default="") or "")
    bus_conn, should_close = _open_bus_conn(conn=conn, ctx=ctx, payload=payload, scope_id=scope, actor_id=actor)
    try:
        return handle_callback(
            "slack",
            action_id,
            actor_id=actor,
            payload=payload,
            conn=bus_conn,
            scope_id=scope,
            step_id=payload.get("step_id") or 0,
            msg_id=payload.get("msg_id") or payload.get("message_id") or 0,
            allowed_actors=allowed_actors,
        )
    finally:
        if should_close and bus_conn is not None:
            try:
                bus_conn.close()
            except Exception:
                pass


def handle_platform_event(event: Mapping[str, Any] | None = None, **kwargs: Any) -> Any:
    """``gateway_platform_event`` hook: dispatch a scoped button callback, else ignore.

    The hook is an observer: it only acts on events whose callback data starts with
    ``swarm:`` and returns ``None`` for everything else so core handlers stay in charge.
    """
    ev: dict[str, Any] = {}
    if isinstance(event, Mapping):
        ev.update(event)
    ev.update(kwargs)
    platform = str(ev.get("platform") or "").strip().lower()
    if not platform:
        src = ev.get("source")
        platform = str(getattr(src, "platform", "") or (src.get("platform") if isinstance(src, Mapping) else "") or "").strip().lower()
        if platform.startswith("platform."):
            platform = platform.rsplit(".", 1)[-1]
    if platform not in PLATFORMS:
        return None
    data = str(ev.get("callback_data") or ev.get("action_id") or ev.get("data") or "")
    if not data and isinstance(ev.get("payload"), Mapping):
        data = str(ev["payload"].get("callback_data") or ev["payload"].get("action_id") or "")
    if not is_scoped_action(data):
        return None
    actor = str(ev.get("actor_id") or _actor_id_from(ev.get("source")) or _actor_id_from(ev.get("user")) or "")
    scope = str(_payload_value(ev, "scope_id", "scope", default="") or "")
    bus_conn, should_close = _open_bus_conn(
        conn=ev.get("conn"),
        ctx=ev.get("ctx"),
        payload=ev,
        scope_id=scope,
        actor_id=actor,
    )
    try:
        result = handle_callback(platform, data, actor_id=actor, payload=ev, conn=bus_conn)
    finally:
        if should_close and bus_conn is not None:
            try:
                bus_conn.close()
            except Exception:
                pass
    if not result.get("handled"):
        return None
    return result


def _make_platform_factory(platform: str, pattern: str, allowed_actors: Any = None) -> Callable[..., dict[str, Any]]:
    """Build ``factory(native, adapter)``; duck-typed, never raises on an unknown native."""

    def factory(native: Any, adapter: Any = None) -> dict[str, Any]:
        def _handles(data: Any, actor_id: str = "", payload: Any = None, *, conn: Any = None) -> dict[str, Any]:
            if not is_scoped_action(data, pattern):
                return {"ok": True, "handled": False, "reason": "out_of_scope"}
            scope = str(_payload_value(payload, "scope_id", "scope", default="") or "")
            bus_conn, should_close = _open_bus_conn(
                conn=conn,
                payload=payload,
                scope_id=scope,
                actor_id=actor_id,
            )
            try:
                return handle_callback(
                    platform,
                    str(data),
                    actor_id=actor_id,
                    payload=payload,
                    conn=bus_conn,
                    allowed_actors=allowed_actors,
                )
            finally:
                if should_close and bus_conn is not None:
                    try:
                        bus_conn.close()
                    except Exception:
                        pass

        descriptor = {
            "platform": platform,
            "pattern": pattern,
            "handles": _handles,
        }
        # Recorded so adapter-level rewire/tests can observe the wired factory without
        # depending on a specific SDK object shape. Locked + weakref-keyed (bounded LRU
        # fallback for non-weakrefable objects) to avoid id() reuse and unbounded growth (EL-17).
        with _WIRED_LOCK:
            try:
                per_native = _WIRED_HANDLERS.get(native)
                if per_native is None:
                    per_native = {}
                    _WIRED_HANDLERS[native] = per_native
                per_native[platform] = descriptor
                while len(_WIRED_HANDLERS) > _WIRED_HANDLERS_CAP:
                    try:
                        oldest_native = next(iter(_WIRED_HANDLERS))
                    except (StopIteration, RuntimeError):
                        break
                    _WIRED_HANDLERS.pop(oldest_native, None)
            except TypeError:
                key = _handler_key(native, platform)
                _WIRED_FALLBACK[key] = descriptor
                _WIRED_FALLBACK.move_to_end(key)
                while len(_WIRED_FALLBACK) > _WIRED_HANDLERS_CAP:
                    _WIRED_FALLBACK.popitem(last=False)
        for attr in ("register_plugin_callback", "register_plugin_handler"):
            register = getattr(adapter, attr, None)
            if callable(register):
                try:
                    register(platform, descriptor["handles"])
                except Exception:
                    pass
        return descriptor

    setattr(factory, "__swarm_pattern__", pattern)
    setattr(factory, "__swarm_platform__", platform)
    factory.__name__ = f"swarm_platform_factory_{platform}"
    return factory


_WIRED_LOCK = threading.Lock()
_WIRED_HANDLERS_CAP = 256
_WIRED_HANDLERS: weakref.WeakKeyDictionary[Any, dict[str, dict[str, Any]]] = weakref.WeakKeyDictionary()
_WIRED_FALLBACK: OrderedDict[str, dict[str, Any]] = OrderedDict()


def _handler_key(native: Any, platform: str) -> str:
    return f"{platform}:{id(native)}"


def wired_handlers() -> dict[str, dict[str, Any]]:
    """Snapshot of factories wired to native clients (diagnostics/tests)."""
    with _WIRED_LOCK:
        out: dict[str, dict[str, Any]] = dict(_WIRED_FALLBACK)
        for native_obj, per_platform in list(_WIRED_HANDLERS.items()):
            for plat, desc in per_platform.items():
                out[_handler_key(native_obj, plat)] = desc
        return out


def register_slack_handlers(ctx: Any, *, allowed_actors: Any = None) -> dict[str, Any]:
    """Register the pattern-scoped Slack action handler(s); no-op on an older host."""
    reg = getattr(ctx, "register_slack_action_handler", None)
    if not callable(reg):
        return {"ok": True, "registered": False, "reason": "host has no register_slack_action_handler"}
    pattern = re.compile(TELEGRAM_PATTERN)

    async def _slack_cb(ack: Any, body: Any, action: Any) -> dict[str, Any]:
        return await handle_slack_action(ack, body, action, ctx=ctx, allowed_actors=allowed_actors)

    setattr(_slack_cb, "__swarm_pattern__", TELEGRAM_PATTERN)
    try:
        reg(pattern, _slack_cb)
        return {"ok": True, "registered": True, "pattern": TELEGRAM_PATTERN}
    except Exception as exc:
        return {"ok": False, "registered": False, "error": f"{type(exc).__name__}: {exc}"}


def register_platform_handlers(
    ctx: Any,
    *,
    platforms: tuple[str, ...] = ("telegram", "discord", "teams", "matrix"),
    allowed_actors: Any = None,
) -> dict[str, Any]:
    """Register pattern-scoped platform handler factories for each supporting host."""
    reg = getattr(ctx, "register_platform_handler", None)
    out: dict[str, Any] = {"ok": True, "registered": [], "skipped": [], "patterns": {}}
    if not callable(reg):
        return {"ok": True, "registered": [], "skipped": list(platforms), "reason": "host has no register_platform_handler"}
    for platform in platforms:
        pattern = TELEGRAM_PATTERN
        factory = _make_platform_factory(platform, pattern, allowed_actors=allowed_actors)
        try:
            try:
                reg(platform, factory, pattern=pattern)  # type: ignore[call-arg]
            except TypeError:
                reg(platform, factory)
            out["registered"].append(platform)
            out["patterns"][platform] = pattern
        except Exception as exc:
            out["skipped"].append(platform)
            out.setdefault("errors", {})[platform] = f"{type(exc).__name__}: {exc}"
    return out


def register_gateway_event_hook(ctx: Any) -> dict[str, Any]:
    """Subscribe the observer hook ``gateway_platform_event``."""
    reg = getattr(ctx, "register_hook", None)
    if not callable(reg):
        return {"ok": False, "registered": False, "reason": "host has no register_hook"}
    try:
        reg("gateway_platform_event", handle_platform_event)
        return {"ok": True, "registered": True}
    except Exception as exc:
        return {"ok": False, "registered": False, "error": f"{type(exc).__name__}: {exc}"}


def register_messaging_surfaces(ctx: Any, *, allowed_actors: Any = None) -> dict[str, Any]:
    """Register Slack action handlers, scoped platform handlers and the event hook."""
    return {
        "slack": register_slack_handlers(ctx, allowed_actors=allowed_actors),
        "platforms": register_platform_handlers(ctx, allowed_actors=allowed_actors),
        "gateway_hook": register_gateway_event_hook(ctx),
    }

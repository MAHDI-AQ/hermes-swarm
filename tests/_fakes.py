"""Shared canonical test fakes for hermes-swarm tests (EL-04 / Zero-Slop T1).

Replaces ad-hoc ``_FakeCtx`` / ``_Ctx`` / ``_DummyCtx`` copies scattered across ``tests/``
with one minimal host-shaped ``PluginContext`` and title-generator seam.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


class FakePluginContext:
    """Minimal host-shaped PluginContext recording registrations and host callbacks."""

    def __init__(self, cwd: Path | str = ".", *, config: dict[str, Any] | None = None, answer: Any = "proceed") -> None:
        self._cwd = str(cwd)
        self.config: dict[str, Any] = dict(config or {})
        self.answer = answer
        self.tools: list[dict[str, Any]] = []
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, dict[str, Any]] = {}
        self.skills: dict[str, Any] = {}
        self.prompt_sections: dict[str, dict[str, Any]] = {}
        self.locales: list[dict[str, Any]] = []
        self.idle_tasks: list[tuple[str, Any]] = []
        self.middlewares: dict[str, list[Any]] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[dict[str, Any]] = []
        self.asks: list[tuple[str, list[Any]]] = []

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def get_cwd(self) -> str:
        return self._cwd

    def register_tool(self, name: str = "", handler: Any = None, description: str = "", parameters: dict | None = None, **kw: Any) -> None:
        self.tools.append({"name": name, "handler": handler, "description": description, "parameters": parameters or {}, **kw})

    def register_hook(self, name: str, fn: Any) -> None:
        self.hooks[name] = fn

    def register_command(self, name: str, fn: Any, **kw: Any) -> None:
        self.commands[name] = {"fn": fn, **kw}

    def register_skill(self, name: str, *args: Any, **kw: Any) -> None:
        self.skills[name] = {"args": args, "kw": kw}

    def register_system_prompt_section(self, section_id: str, content: Any, **kw: Any) -> None:
        self.prompt_sections[section_id] = {"content": content, **kw}

    def register_locale(self, locale_id: str, *args: Any, **kw: Any) -> None:
        self.locales.append({"id": locale_id, "args": args, "kw": kw})

    def register_idle_task(self, name: str, handler: Any, *, interval_hours: float = 1.0) -> None:
        self.idle_tasks.append((name, handler))

    def register_middleware(self, kind: str, fn: Any) -> None:
        self.middlewares.setdefault(kind, []).append(fn)

    def inject_message(self, session_id: str, message: str, **kw: Any) -> bool:
        self.injected.append((session_id, message))
        return True

    def ask_choice(self, question: str, choices: list[Any], **kw: Any) -> Any:
        self.asks.append((question, list(choices)))
        return self.answer

    def tool_call(self, name: str, args: dict[str, Any], **kw: Any) -> Any:
        for t in self.tools:
            if t["name"] == name and callable(t["handler"]):
                return t["handler"](args, **kw)
        raise KeyError(name)


class FakeTitleSessions:
    """In-memory mirror of Hermes v1.0.8 session title storage (derived < llm < user)."""

    _RANK = {None: 0, "": 0, "derived": 1, "llm": 2, "user": 3}

    def __init__(self, initial: dict[str, tuple[str, str | None]] | None = None) -> None:
        self._rows: dict[str, tuple[str, str | None]] = dict(initial or {})
        self.calls: list[tuple[str, str, str]] = []

    def get_title(self, sid: str) -> str | None:
        row = self._rows.get(sid)
        return row[0] if row else None

    def get_title_source(self, sid: str) -> str | None:
        row = self._rows.get(sid)
        return row[1] if row else None

    def set_auto_title(self, sid: str, title: str, *, source: Any) -> bool:
        src = str(getattr(source, "value", source) or "").strip().lower()
        cur_src = (self._rows.get(sid) or ("", None))[1]
        if self._RANK.get(src, 0) <= self._RANK.get(cur_src, 0):
            return False
        self._rows[sid] = (title, src)
        self.calls.append((sid, title, src))
        return True

    def set_title(self, sid: str, title: str) -> bool:
        self._rows[sid] = (title, "user")
        self.calls.append((sid, title, "user"))
        return True


class FakeTitlePersistence:
    """Minimal persistence handle wrapping ``FakeTitleSessions``."""

    def __init__(self, sessions: FakeTitleSessions) -> None:
        self.sessions = sessions
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def open_test_scope(
    bus_mod: Any,
    conn: Any,
    scope_id: str,
    owner_session: str,
    *,
    tier: str = "B",
    project_root: str = "",
    goal: str = "Radar lifecycle test",
    loop_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Open a minimal test scope with optional ``project_root`` pinned in ``loop_spec``."""
    spec = dict(loop_spec or {})
    if project_root and "project_root" not in spec:
        spec["project_root"] = project_root
    return bus_mod.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner_session,
        tier=tier,
        vision_anchor=goal,
        scope_id=scope_id,
        loop_spec=spec or None,
    )


def bind_test_seat(
    bus_mod: Any,
    conn: Any,
    scope_id: str,
    session_id: str,
    *,
    role_name: str,
    role_profile: str,
    parent_session: str,
    step_id: int | None = None,
    objective: str = "Implement module",
    allowed_paths: list[str] | None = None,
    review_paths: list[str] | None = None,
    depends_on: list[int] | None = None,
) -> int:
    """Upsert roster row + create/claim a step atomically for hermetic tests."""
    bus_mod.roster_upsert(
        conn,
        scope_id,
        session_id,
        role_name=role_name,
        role_profile=role_profile,
        parent_session=parent_session,
        state="active",
        allowed_paths=allowed_paths,
    )
    if step_id is None:
        pkt: dict[str, Any] = {"objective": objective}
        if allowed_paths is not None:
            pkt["allowed_paths"] = list(allowed_paths)
        if review_paths is not None:
            pkt["review_paths"] = list(review_paths)
        step_id = bus_mod.step_create(
            conn,
            scope_id,
            name=role_name,
            role_profile=role_profile,
            work_packet=pkt,
            depends_on=depends_on,
        )
    bus_mod.step_claim_cas(conn, scope_id, session_id, role_name=role_name, step_id=step_id)
    return int(step_id)

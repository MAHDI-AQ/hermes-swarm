"""v0.33.2 Native Hermes session naming tests (Primary /swarm + child subagents).

Covers:
1. `_extract_swarm_goal_for_title` strips `[System note: /swarm armed ...]`, `Goal:`,
   `<workspace_facts>`, pinned preferences, and the Primary dispatch footer while ignoring
   non-swarm `[System note: ...]` wakeups and ordinary chat messages.
2. `_maybe_title_swarm_session` (and `commands._launch_swarm`) invokes Hermes's native
   `apply_instant_title` + `_upgrade_holding_store` pipeline once, never overwrites an
   existing user/LLM/non-system title, and deduplicates repeat calls per session.
3. `_maybe_title_subagent_session` (and `_hooks/lifecycle._on_subagent_start`) replaces
   empty or `Subagent: CONTEXT: #N` titles with clean `Subagent: @role — <short obj>`
   at `llm` provenance so Hermes's turn-1 `apply_subagent_title(source='derived')`
   cannot clobber it, never overwrites custom or user-renamed titles, and NEVER modifies
   Stratum-0 byte-0 prompt prefix (`EL-08`).
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
import commands  # noqa: E402
from _hooks import lifecycle as hooks_lifecycle  # noqa: E402
from _hooks import opt_in as hooks_opt_in  # noqa: E402
from _hooks import state as hooks_state  # noqa: E402
from tests.test_v10_next_level import find_hermes_agent_dir  # noqa: E402


class _FakeSessions:
    def __init__(self, initial: dict[str, tuple[str, str | None]] | None = None):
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
        rank = {None: 0, "": 0, "derived": 1, "llm": 2, "user": 3}
        if rank.get(src, 0) <= rank.get(cur_src, 0):
            return False
        self._rows[sid] = (title, src)
        self.calls.append((sid, title, src))
        return True

    def set_title(self, sid: str, title: str) -> bool:
        self._rows[sid] = (title, "user")
        self.calls.append((sid, title, "user"))
        return True


class _FakePersistence:
    def __init__(self, sessions: _FakeSessions):
        self.sessions = sessions
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class _FakeTitleGen:
    def __init__(self, sessions: _FakeSessions, *, upgrade_enabled: bool = True):
        self.sessions = sessions
        self.upgrade_enabled = upgrade_enabled
        self.instant_calls: list[tuple[str, str]] = []
        self.upgrade_calls: list[tuple[str, str]] = []
        self.persist_calls: list[tuple[str, str, str]] = []

    def _auto_title_enabled(self) -> bool:
        return True

    def _model_title_upgrade_enabled(self) -> bool:
        return self.upgrade_enabled

    def _has_upgraded_title(self, _p: Any, sid: str, *, persistence: Any = None) -> bool:
        return self.sessions.get_title_source(sid) in ("user", "llm")

    @staticmethod
    def derive_title(text: str) -> str | None:
        clean = " ".join(str(text or "").split()).strip()
        if not clean:
            return None
        return clean[:48].rstrip()

    def apply_instant_title(self, p: Any, sid: str, prompt: str, *, persistence: Any = None) -> str | None:
        self.instant_calls.append((sid, prompt))
        derived = self.derive_title(prompt)
        if derived:
            self.sessions.set_auto_title(sid, derived, source="derived")
        return derived

    def _upgrade_holding_store(self, hold: Any, _sdb: Any, sid: str, prompt: str, *, persistence: Any = None) -> None:
        try:
            self.upgrade_calls.append((sid, prompt))
            self.sessions.set_auto_title(sid, f"LLM: {prompt[:40]}", source="llm")
        finally:
            hold.close()

    def _persist_session_title(
        self,
        p: Any,
        sid: str,
        title: str,
        *,
        source: str,
        dedupe: bool = True,
        persistence: Any = None,
    ) -> str | None:
        self.persist_calls.append((sid, title, source))
        ok = self.sessions.set_auto_title(sid, title, source=source)
        return title if ok else None


def _reset_titled_cache() -> None:
    with hooks_state._TITLED_PASTE_LOCK:  # noqa: SLF001
        hooks_state._TITLED_PASTE_SESSIONS.clear()  # noqa: SLF001


def _install_fake_titler(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sessions: _FakeSessions, tg: _FakeTitleGen):
    def _open(_scope: Any) -> _FakePersistence:
        return _FakePersistence(sessions)

    monkeypatch.setattr(
        hooks_opt_in,
        "_load_hermes_title_helpers",
        lambda: (lambda: tmp_path, _open, (lambda home=None: str(home), lambda _sc: True), tg),
    )


def test_extract_swarm_goal_for_title_strips_dispatch_envelope():
    raw_goal = "Build a retro 2D arcade shooter in HTML5 Canvas with WebAudio SFX"
    msg = commands._primary_dispatch_content(  # noqa: SLF001
        raw_goal,
        "",
        topology="pyramid",
        run_mode="pyramid",
        workspace_status="greenfield",
    )
    # Goal MUST lead at byte 0 so Hermes's native `turn_context.py` + `agent._on_session_title`
    # titles the session AND pushes a live `session.info` tab update to Hermes Desktop!
    assert msg.startswith(raw_goal)
    assert not msg.lstrip().startswith("[System note:")
    assert "[System note: /swarm armed — Primary cognitive dispatch]" in msg
    assert hooks_opt_in._extract_swarm_goal_for_title(msg) == raw_goal  # noqa: SLF001

    # Legacy `[System note: /swarm armed ...]\nGoal:\n...` format also extracts cleanly.
    legacy = (
        "[System note: /swarm armed — Primary cognitive dispatch]\n"
        f"Goal:\n{raw_goal}\n\n<workspace_facts>\nauto-sized\n</workspace_facts>"
    )
    assert hooks_opt_in._extract_swarm_goal_for_title(legacy) == raw_goal  # noqa: SLF001

    # Non-swarm wakeup / ordinary chat must NEVER be extracted as a swarm goal.
    wakeup = "[System note: swarm scope=sw-abc123 msg_id=42]\n@primary please review"
    assert hooks_opt_in._extract_swarm_goal_for_title(wakeup) == ""  # noqa: SLF001
    assert hooks_opt_in._extract_swarm_goal_for_title("Explain Python GIL") == ""  # noqa: SLF001

    # Backward-compatible composer-paste path still strips leading `/swarm `.
    paste = (
        "@file:/tmp/composer-pastes/pasted_content_1.txt\n\n"
        "--- Attached Context ---\n"
        "📄 @file:/tmp/composer-pastes/pasted_content_1.txt (42 tokens)\n"
        "```txt\n/swarm Refactor SQLite pool\n```\n"
    )
    assert hooks_opt_in._extract_swarm_goal_for_title(paste) == "Refactor SQLite pool"  # noqa: SLF001


def test_primary_swarm_session_titles_with_instant_and_async_upgrade_and_respects_user(monkeypatch, tmp_path):
    _reset_titled_cache()
    sessions = _FakeSessions(
        {
            "sess-user-named": ("My Custom Chat", "user"),
            "sess-already-titled": ("Existing Derived Name", "derived"),
            "sess-sysnote": ("[System note: /swarm armed — Primary cognitive dispatch] Goa...", "derived"),
        }
    )
    tg = _FakeTitleGen(sessions, upgrade_enabled=True)
    _install_fake_titler(monkeypatch, tmp_path, sessions, tg)

    goal = "Build interactive WebGL waveform visualizer"
    legacy_msg = (
        "[System note: /swarm armed — Primary cognitive dispatch]\n"
        f"Goal:\n{goal}\n\n<workspace_facts>\nauto-sized\n</workspace_facts>"
    )
    native_msg = commands._primary_dispatch_content(goal, "", workspace_status="greenfield")  # noqa: SLF001

    # 0. Clean goal-first dispatch does NOT race ahead of Hermes's native turn_context.py titler.
    hooks_opt_in._maybe_title_composer_paste_session("sess-native-1", native_msg)  # noqa: SLF001
    assert tg.instant_calls == []

    # 1. Legacy `[System note: /swarm armed ...]` fallback gets instant derived title + async LLM upgrade.
    hooks_opt_in._maybe_title_composer_paste_session("sess-primary-1", legacy_msg)  # noqa: SLF001
    deadline = time.monotonic() + 2.0
    while not tg.upgrade_calls and time.monotonic() < deadline:
        time.sleep(0.01)
    assert tg.instant_calls == [("sess-primary-1", goal)]
    assert tg.upgrade_calls == [("sess-primary-1", goal)]
    assert sessions.get_title("sess-primary-1") == f"LLM: {goal[:40]}"

    # 2. Repeat call on same session is RAM-deduplicated.
    hooks_opt_in._maybe_title_swarm_session("sess-primary-1", goal)  # noqa: SLF001
    assert len(tg.instant_calls) == 1

    # 3. User-renamed session & already-cleanly-titled session are NEVER overwritten.
    hooks_opt_in._maybe_title_swarm_session("sess-user-named", goal)  # noqa: SLF001
    hooks_opt_in._maybe_title_swarm_session("sess-already-titled", goal)  # noqa: SLF001
    assert sessions.get_title("sess-user-named") == "My Custom Chat"
    assert sessions.get_title("sess-already-titled") == "Existing Derived Name"

    # 4. System-note fallback title IS replaced cleanly at `llm` authority (never forged as `user`).
    hooks_opt_in._maybe_title_swarm_session("sess-sysnote", goal)  # noqa: SLF001
    assert not str(sessions.get_title("sess-sysnote") or "").startswith("[System note:")
    assert sessions.get_title("sess-sysnote") == goal[:48].rstrip()
    assert sessions.get_title_source("sess-sysnote") == "llm"


def test_commands_launch_swarm_delivers_goal_first_without_racing_native_titler(monkeypatch, tmp_path):
    """Primary cognitive dispatch puts clean goal at byte 0 and does NOT pre-write
    titles with title_callback=None, so Hermes's native turn_context.py invokes
    agent._on_session_title and pushes live session.info updates to Desktop tabs.
    """
    _reset_titled_cache()
    titled: list[tuple[str, str]] = []
    delivered: list[str] = []
    monkeypatch.setattr(
        hooks_opt_in,
        "_maybe_title_swarm_session",
        lambda sid, g, **kw: titled.append((sid, g)),
    )

    class _FakeCtx:
        def inject_message(self, _key: str, _content: str, **_kw: Any) -> bool:
            delivered.append(_content)
            return True

    def _capture_deliver(_c, _k, msg):
        delivered.append(str(msg))
        return {"ok": True}

    monkeypatch.setattr(commands._rs, "_deliver_to_session", _capture_deliver)  # noqa: SLF001
    monkeypatch.setattr(commands, "_lightweight_workspace_status", lambda _r: ("greenfield", True))
    monkeypatch.setattr(commands, "_command_cwd", lambda _c: str(tmp_path))
    monkeypatch.setattr(commands._rs, "mark_swarm_opt_in", lambda *_a, **_kw: None)  # noqa: SLF001

    out = commands._launch_swarm(  # noqa: SLF001
        _FakeCtx(),
        "Add dark mode theme tokens",
        inject_key="route-1",
        owner_id="sess-cmd-1",
    )
    assert "swarm launch queued" in out
    assert delivered and delivered[0].startswith("Add dark mode theme tokens")
    assert not delivered[0].lstrip().startswith("[System note:")
    assert "[System note: /swarm armed" in delivered[0]
    assert titled == []


def test_subagent_naming_replaces_context_junk_preserves_stratum0_and_respects_user(monkeypatch, tmp_path):
    _reset_titled_cache()
    sessions = _FakeSessions(
        {
            "child-ctx": ("Subagent: CONTEXT: #879", "derived"),
            "child-custom": ("My Custom Worker", "derived"),
            "child-user": ("Subagent: CONTEXT: #900", "user"),
            "child-empty": ("", None),
        }
    )
    tg = _FakeTitleGen(sessions)
    _install_fake_titler(monkeypatch, tmp_path, sessions, tg)

    stratum0_goal = (
        "CONTEXT: [Stratum 0 — Universal Swarm Invariants]\n"
        "Never leak secrets.\n"
        "[sw-abc12345#4]\n"
        "Objective: Implement 2D physics simulation loop\n"
    )
    # Stratum-0 prefix stays untouched at byte 0 (EL-08 KV-cache invariant).
    assert stratum0_goal.startswith("CONTEXT: [Stratum 0")

    # 1. Replaces `Subagent: CONTEXT: #879` at `llm` provenance so turn-1 derived write cannot clobber it.
    hooks_opt_in._maybe_title_subagent_session("child-ctx", role_name="sim", goal=stratum0_goal)  # noqa: SLF001
    t_ctx = sessions.get_title("child-ctx") or ""
    assert t_ctx.startswith("Subagent: @sim — ")
    assert "CONTEXT:" not in t_ctx
    assert "#879" not in t_ctx
    assert "[sw-" not in t_ctx
    assert sessions.get_title_source("child-ctx") == "llm"
    assert len(t_ctx) <= 64
    # Simulate Hermes's subsequent apply_subagent_title(..., source='derived') — must NOT overwrite!
    assert sessions.set_auto_title("child-ctx", "Subagent: CONTEXT: #879", source="derived") is False
    assert sessions.get_title("child-ctx") == t_ctx

    # 2. Untitled child gets clean role + objective title (stripping "You are @role ..." boilerplate).
    hooks_opt_in._maybe_title_subagent_session(  # noqa: SLF001
        "child-empty", role_name="render", goal=stratum0_goal, objective="You are @render (Canvas UI): Build Canvas renderer"
    )
    assert sessions.get_title("child-empty") == "Subagent: @render — Build Canvas renderer"

    # 3. Custom non-CONTEXT title & user-renamed title are NEVER overwritten.
    hooks_opt_in._maybe_title_subagent_session("child-custom", role_name="qa", goal=stratum0_goal)  # noqa: SLF001
    hooks_opt_in._maybe_title_subagent_session("child-user", role_name="qa", goal=stratum0_goal)  # noqa: SLF001
    assert sessions.get_title("child-custom") == "My Custom Worker"
    assert sessions.get_title("child-user") == "Subagent: CONTEXT: #900"


def test_lifecycle_schedule_subagent_title_reads_step_work_packet(monkeypatch, tmp_path):
    _reset_titled_cache()
    sessions = _FakeSessions({"child-step-1": ("Subagent: CONTEXT: #888", "derived")})
    tg = _FakeTitleGen(sessions)
    _install_fake_titler(monkeypatch, tmp_path, sessions, tg)

    step = {
        "step_id": 4,
        "name": "audio",
        "work_packet_json": json.dumps({"objective": "Synthesize WebAudio laser SFX"}),
    }
    hooks_lifecycle._schedule_subagent_session_title(  # noqa: SLF001
        "child-step-1",
        role_name="audio",
        goal="CONTEXT: [Stratum 0 — Universal Invariants]\n#888",
        step=step,
    )
    assert sessions.get_title("child-step-1") == "Subagent: @audio — Synthesize WebAudio laser SFX"


def test_live_hermes_title_generator_contract_matches():
    ha_dir = find_hermes_agent_dir()
    if ha_dir is None or not ha_dir.is_dir():
        pytest.skip("hermes-agent checkout not present")
    tg_path = ha_dir / "agent" / "title_generator.py"
    if not tg_path.is_file():
        pytest.skip("agent/title_generator.py not present")
    import ast  # noqa: PLC0415

    tree = ast.parse(tg_path.read_text(encoding="utf-8", errors="replace"), filename=str(tg_path))
    funcs: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            args = node.args
            funcs[node.name] = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    assert {"apply_instant_title", "_upgrade_holding_store", "_persist_session_title", "derive_title"} <= set(funcs)
    assert {"session_db", "session_id", "title", "source", "persistence"} <= funcs["_persist_session_title"]
    assert {"session_db", "session_id", "user_message", "persistence"} <= funcs["apply_instant_title"]

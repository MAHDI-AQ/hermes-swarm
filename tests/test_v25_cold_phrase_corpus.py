"""v25 COLD-05 lineage — explicit-only opt-in and the product/non-swarm negative corpus.

Semantics chosen here (the finding leaves the exact shape open):

- Arming requires ONLY an actual ``/swarm`` slash command at the start of the user body
  (not ``status`` / ``help`` / ``off``) or the exact host marker
  ``The user has invoked the 'swarm' skill``.
- Natural-language launch phrasings (``use a swarm``, ``start a swarm``, ``spawn a swarm ...``),
  generic launch prefixes (``Start a persistent-teammate swarm for ...``,
  ``[swarm] Start an autonomous ...``), product vocabulary (Docker/Kubernetes swarm mode) and
  idioms must never arm Vision-Only Primary.
- Docker/K8s product ``swarm`` talk is covered by the 14-phrase negative corpus below.

Coverage: the 14-phrase negative corpus from ``docs/v25/findings/cold-start.json`` (COLD-05)
parametrized over ``_is_explicit_swarm_opt_in_message``, a real ``pre_llm_call``, the write gate
and the (previously leaking) ``conversation_history`` scan; plus the explicit positive controls.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from _kit import load as _kit_load

# The 14 negative phrases from the COLD-05 finding: six Docker/Kubernetes "swarm mode" phrases
# that armed Vision-Only Primary, plus the eight benign swarm mentions that already did not.
NEGATIVE_PHRASES = [
    "Docker swarm mode won't start on Ubuntu 24.04.",
    "How do I enable Docker Swarm mode?",
    "Kubernetes vs Docker swarm mode: which is simpler?",
    "swarm mode is enabled in docker-compose.yml",
    "Please review this bug report about Docker swarm mode.",
    "My bug: swarm mode in docker won't initialize.",
    "Why are the bees swarming my garden this year?",
    "Summarize this paper on swarm intelligence for robot coordination.",
    "There is a bug with hermes-swarm on Windows.",
    "Why did swarm start automatically yesterday?",
    "I don't want a swarm for this task.",
    "Is hermes swarm still on version 23?",
    "How do drones maintain formation in a swarm?",
    "Ants communicate through swarm pheromone trails.",
]

POSITIVE_LAUNCH_PHRASES = [
    "/swarm refactor the billing engine",
    "/swarm fix the parser work",
    "/swarm build the settings page",
    "The user has invoked the 'swarm' skill\nShip the parser fix",
]


class _DummyCtx:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.prompt_sections: dict[str, Any] = {}
        self._cfg: dict[str, Any] = {}

    def register_tool(self, name: str, toolset: str, schema: Any, handler: Any, **_: Any) -> None:
        self.tools[name] = handler

    def register_hook(self, name: str, handler: Any) -> None:
        self.hooks[name] = handler

    def register_command(self, name: str, handler: Any, **_: Any) -> None:
        self.commands[name] = handler

    def register_system_prompt_section(self, name: str, fn: Any, **_: Any) -> None:
        self.prompt_sections[name] = fn

    def register_middleware(self, *_: Any, **__: Any) -> None:
        pass

    def register_gateway_router(self, *_: Any, **__: Any) -> None:
        pass

    def register_skill(self, *_: Any, **__: Any) -> None:
        pass

    def register_cli_command(self, *_: Any, **__: Any) -> None:
        pass

    def get_config(self, key: str, default: Any = None) -> Any:
        return self._cfg.get(key, default)


@pytest.fixture()
def cold05_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes_home"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_ROOT", raising=False)

    init = _kit_load("__init__")
    hooks = _kit_load("hooks")
    rs = _kit_load("runtime_state")
    ctx = _DummyCtx()
    init.register(ctx)
    return {"hh": hh, "ctx": ctx, "init": init, "hooks": hooks, "rs": rs}


def _sid(prefix: str, phrase: str) -> str:
    return f"sess_cold05_{prefix}_{re.sub(r'[^a-z0-9]+', '_', phrase.lower()).strip('_')[:40]}"


def _assert_not_armed(env: dict[str, Any], sid: str, phrase: str) -> None:
    init = env["init"]
    rs = env["rs"]
    assert init._is_user_armed(sid) is False, f"armed on non-swarm phrase: {phrase!r}"
    assert rs._is_opted_in_ram(sid) is False, f"opted in on non-swarm phrase: {phrase!r}"


def _assert_writes_allowed(env: dict[str, Any], sid: str, phrase: str) -> None:
    res = env["ctx"].hooks["pre_tool_call"](
        tool_name="write_file",
        args={"path": "deploy/docker-compose.yml", "content": "services: {}"},
        session_id=sid,
    )
    assert not (isinstance(res, dict) and res.get("action") == "block"), (
        f"write_file blocked by a non-swarm phrase: {phrase!r} -> {res!r}"
    )


def _assert_write_blocked(env: dict[str, Any], sid: str, phrase: str) -> None:
    res = env["ctx"].hooks["pre_tool_call"](
        tool_name="write_file",
        args={"path": "deploy/docker-compose.yml", "content": "services: {}"},
        session_id=sid,
    )
    assert isinstance(res, dict) and res.get("action") == "block", (
        f"explicit swarm launch did not engage Vision-Only Primary: {phrase!r} -> {res!r}"
    )


@pytest.mark.parametrize(
    "phrase",
    NEGATIVE_PHRASES,
    ids=[f"neg{i:02d}" for i in range(len(NEGATIVE_PHRASES))],
)
def test_cold05_negative_phrase_never_arms_opts_in_or_blocks_writes(cold05_env: dict[str, Any], phrase: str):
    hooks = cold05_env["hooks"]
    ctx = cold05_env["ctx"]

    # 1. The classifier itself must reject product/non-swarm talk.
    assert hooks._is_explicit_swarm_opt_in_message(phrase) is False, f"classifier opted in on: {phrase!r}"

    # 2. A real pre_llm_call must neither arm nor opt in, and must not queue a role hint.
    sid = _sid("neg", phrase)
    out = ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=phrase)
    assert not (isinstance(out, dict) and out.get("action") == "block"), f"pre_llm blocked: {phrase!r} -> {out!r}"
    _assert_not_armed(cold05_env, sid, phrase)

    # 3. The write gate stays open: a plain Docker/K8s question must not block write_file.
    _assert_writes_allowed(cold05_env, sid, phrase)

    # 4. Replaying the phrase as conversation_history must not arm retroactively (the COLD-05 leak).
    sid_hist = _sid("hist", phrase)
    ctx.hooks["pre_llm_call"](
        session_id=sid_hist,
        platform="desktop",
        user_message="Now write the compose file.",
        conversation_history=[
            {"role": "user", "content": phrase},
            {"role": "assistant", "content": "Sure — here is what that means."},
        ],
    )
    _assert_not_armed(cold05_env, sid_hist, phrase)
    _assert_writes_allowed(cold05_env, sid_hist, phrase)


@pytest.mark.parametrize(
    "phrase",
    POSITIVE_LAUNCH_PHRASES,
    ids=[f"pos{i:02d}" for i in range(len(POSITIVE_LAUNCH_PHRASES))],
)
def test_cold05_positive_launch_controls_still_arm(cold05_env: dict[str, Any], phrase: str):
    hooks = cold05_env["hooks"]
    ctx = cold05_env["ctx"]
    init = cold05_env["init"]

    assert hooks._is_explicit_swarm_opt_in_message(phrase) is True, f"classifier missed launch: {phrase!r}"

    sid = _sid("pos", phrase)
    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=phrase)
    assert init._is_user_armed(sid) is True, f"explicit launch did not arm: {phrase!r}"
    assert cold05_env["rs"]._is_opted_in_ram(sid) is True
    _assert_write_blocked(cold05_env, sid, phrase)


def test_explicit_only_hermes_swarm_mode_and_swarm_edition_never_arm(cold05_env: dict[str, Any]):
    """Prose product labels (`hermes swarm mode`, `swarm edition`) no longer arm under explicit-only."""
    hooks = cold05_env["hooks"]
    ctx = cold05_env["ctx"]
    init = cold05_env["init"]

    for phrase in (
        "hermes swarm mode",
        "hermes-swarm mode: build the widget",
        "hermes swarm mode for this build",
        "Feature Factory v5 (swarm edition)",
        "build this in swarm edition",
    ):
        assert hooks._is_explicit_swarm_opt_in_message(phrase) is False, phrase
        sid = _sid("prose_mode", phrase)
        ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=phrase)
        _assert_not_armed(cold05_env, sid, phrase)
        _assert_writes_allowed(cold05_env, sid, phrase)

    # A real `/swarm` command still arms and blocks writes for the armed Primary.
    sid_explicit = _sid("explicit_arm", "/swarm build the widget")
    ctx.hooks["pre_llm_call"](session_id=sid_explicit, platform="desktop", user_message="/swarm build the widget")
    assert init._is_user_armed(sid_explicit) is True
    _assert_write_blocked(cold05_env, sid_explicit, "/swarm build the widget")


def test_cold05_docker_topic_with_genuine_prose_never_arms(cold05_env: dict[str, Any]):
    """Natural-language launches that also mention Docker stay prose under explicit-only."""
    hooks = cold05_env["hooks"]
    ctx = cold05_env["ctx"]
    init = cold05_env["init"]
    phrase = "Use a swarm to update docker-compose.yml and the Dockerfile."

    assert hooks._is_explicit_swarm_opt_in_message(phrase) is False, phrase

    sid = _sid("docker_launch", phrase)
    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=phrase)
    assert init._is_user_armed(sid) is False
    _assert_not_armed(cold05_env, sid, phrase)
    _assert_writes_allowed(cold05_env, sid, phrase)


def test_explicit_only_slash_and_skill_marker_arm(cold05_env: dict[str, Any]):
    """Only `/swarm ...` at user-body start or the exact skill marker arm."""
    hooks = cold05_env["hooks"]
    ctx = cold05_env["ctx"]
    init = cold05_env["init"]

    for phrase in (
        "/swarm build the settings page",
        "The user has invoked the 'swarm' skill\nBuild the settings page",
    ):
        assert hooks._is_explicit_swarm_opt_in_message(phrase) is True, phrase
        sid = _sid("explicit", phrase)
        ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message=phrase)
        assert init._is_user_armed(sid) is True, phrase
        _assert_write_blocked(cold05_env, sid, phrase)

    for rejected in (
        "Start a persistent-teammate swarm for this goal: off",
        "[swarm] Start an autonomous swarm for this goal",
        "use a swarm for this goal",
        "start a swarm",
        "please run /swarm build the settings page later",
        "/swarm off",
        "/swarm status",
        "/swarm help",
    ):
        assert hooks._is_explicit_swarm_opt_in_message(rejected) is False, rejected

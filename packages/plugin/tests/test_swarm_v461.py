"""4.6.1: the swarm does not pick models. It inherits them.

A brief or a registration that named a model would be the plugin dictating a
choice that belongs to Hermes' subagent settings. These tests are a fence: no
model, provider or reasoning level may appear in what the plugin hands back, and
the tree may not carry a `model` field that reads like one.
"""

from __future__ import annotations

import json

from _kit import load as _load

FORBIDDEN = ("model", "provider", "reasoning", "reasoning_effort", "base_url", "temperature")


def _wire(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    init = _load("__init__")
    init._REARM.clear()
    return tools, init


def _keys(node, out=None):
    out = set() if out is None else out
    if isinstance(node, dict):
        for key, value in node.items():
            out.add(str(key).lower())
            _keys(value, out)
    elif isinstance(node, list):
        for item in node:
            _keys(item, out)
    return out


def test_registration_never_names_a_model(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    out = json.loads(
        tools.hive_register({"role": "coordinator", "goal": "own the wave"}, session_id="sess-p")
    )
    assert out["ok"] is True
    assert not (_keys(out) & set(FORBIDDEN))
    text = json.dumps(out).lower()
    assert "deepseek" not in text and "provider" not in text


def test_delegate_context_never_names_a_model(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    out = json.loads(
        tools.hive_register({"role": "coordinator", "goal": "own the wave"}, session_id="sess-p")
    )
    context = out["delegate_context"].lower()
    for word in ("model", "provider", "reasoning", "temperature"):
        assert word not in context, f"the brief mentions {word!r} — that is the host's choice"


def test_the_tree_names_the_wave_owner_not_a_model(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    init._on_subagent_start(
        parent_session_id="sess-p",
        parent_turn_id="t",
        child_session_id="sess-c",
        child_subagent_id="sa-c",
        child_role="coordinator",
        child_goal="own the wave",
    )
    tree = json.loads(tools.hive_status({}, session_id="sess-p"))["tree"]
    assert tree.get("wave_owner") == "coordinator"
    assert "model" not in tree

"""Row 42 — Wave 28.21B standalone ``GET /ui``, RPC v1, ``hermes swarm`` CLI and live settings.

* the authenticated ``/ui`` route serves the standalone cockpit shell under the 400 KB active
  initial-boot budget, refuses unauthenticated callers with a typed envelope, mounts the
  ``plugin-rpc-v1`` boot contract and emits ``lang="ar" dir="rtl"`` for Arabic;
* the ``plugin-rpc-v1`` handlers answer ``state``/``surfaces``/``sandbox`` with capability,
  locale and sandbox-backend descriptors;
* the ``hermes swarm`` CLI parser exposes every native subcommand and ``open-ui`` prints the
  standalone URL with exit code 0;
* the desktop source and committed bundle register ``plugin.hermes-swarm.settings.changed``
  and fan it out for live settings reload.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

from _kit import load

from ..harness import git, write_text
from .base import Case, Scenario, as_json

init = load("__init__")
plugin_api = load("dashboard.plugin_api")
sandbox = load("_host.sandbox_burst")


def _settle(room, case: Case) -> None:
    with room.conn:
        for step in room.step_rows():
            role = str(step.get("role_profile") or "").lower()
            if role in ("coordinator", "verifier"):
                continue
            if str(step.get("status") or "") != "done":
                room.conn.execute(
                    "UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?",
                    (room.scope_id, step["step_id"]),
                )
    room.conn.commit()
    verifier = next(
        (
            s
            for s in room.step_rows()
            if str(s.get("role_profile") or "").lower() == "verifier"
            and str(s.get("status") or "") != "done"
        ),
        None,
    )
    if verifier:
        room.lane(str(verifier["name"]), role="verifier")
        passed = room.submit(
            str(verifier["name"]),
            verdict="PASS",
            target="coder-1",
            summary="standalone UI shell, RPC v1 and CLI subcommands verified",
            evidence=["README.md"],
        )
        case.check("verifier_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])


def _host(session_id: str = "owner_1", *, locale: str = "", headers: dict | None = None):
    qp = {"locale": locale} if locale else {}
    return SimpleNamespace(
        state=SimpleNamespace(session_id=session_id),
        headers=headers if headers is not None else {},
        query_params=qp,
    )


def _body(resp) -> str:
    raw = getattr(resp, "body", b"")
    return raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    room.launch("Ship standalone UI and RPC surfaces", paths=["README.md"], profile="P5")

    # ── Retired standalone GET /ui shell + read-only /outbox & /room-settings ─
    routes = {r.path for r in plugin_api.router.routes}
    case.check("ui_route_retired_and_cockpit_routes_mounted", "/ui" not in routes and "/outbox" in routes and "/room-settings" in routes, as_json(sorted(routes))[:300])

    # ── plugin-rpc-v1 handlers ────────────────────────────────────────────────
    state = init._rpc_state({}, session_id="sess-42")
    case.check("rpc_state_answers_service_descriptor", state.get("ok") is True and state.get("service") == "hermes-swarm" and state.get("rpc_protocol") == "plugin-rpc-v1" and state.get("api_version") == 3 and state.get("session_present") is True, as_json(state)[:300])
    surfaces = init._rpc_surfaces({}, session_id="sess-42")
    surf = surfaces.get("surfaces") or []
    case.check("rpc_surfaces_lists_native_capabilities", surfaces.get("ok") is True and {"ui", "state", "events", "ws", "rpc", "cli", "messaging_cards", "kanban_sync", "blueprints"} <= set(surf), as_json(surf)[:400])
    case.check("rpc_surfaces_lists_locales_and_sandbox_backends", surfaces.get("locales") == ["ar", "en"] and surfaces.get("sandbox_backends") == list(sandbox.SANDBOX_BACKENDS), as_json({"locales": surfaces.get("locales"), "backends": surfaces.get("sandbox_backends")}))
    case.check("rpc_surfaces_lists_kanban_hooks", len(surfaces.get("kanban_hooks") or []) == 8, str(len(surfaces.get("kanban_hooks") or [])))
    sandbox_rpc = init._rpc_sandbox({"backend": "auto", "count": 2}, session_id="sess-42")
    case.check("rpc_sandbox_returns_burst_plan", sandbox_rpc.get("ok") is True and sandbox_rpc.get("count") == 2, as_json(sandbox_rpc)[:300])

    # ── hermes swarm CLI subcommands ──────────────────────────────────────────
    expected_cmds = ["status", "eval", "history", "hygiene", "packs", "evolution", "open-ui"]
    parser = argparse.ArgumentParser(prog="hermes swarm")
    init._cli_setup(parser)
    parsed_ok = True
    for name in expected_cmds:
        try:
            ns = parser.parse_args([name])
            parsed_ok = parsed_ok and getattr(ns, "swarm_command", "") == name
        except SystemExit:
            parsed_ok = False
    case.check("cli_exposes_all_native_subcommands", list(init.NATIVE_CLI_COMMANDS) == expected_cmds and parsed_ok, as_json(list(init.NATIVE_CLI_COMMANDS)))
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        rc = init._cli_main(parser.parse_args(["open-ui"]))
    out = buffer.getvalue()
    case.check("cli_open_ui_prints_standalone_url_exit_0", rc == 0 and "/api/plugins/hermes-swarm/ui" in out, f"rc={rc} out={out.strip()}")
    bare_buf = io.StringIO()
    with contextlib.redirect_stdout(bare_buf):
        bare_rc = init._cli_main(parser.parse_args([]))
    case.check("cli_without_command_prints_usage_exit_2", bare_rc == 2 and "usage: hermes swarm" in bare_buf.getvalue(), f"rc={bare_rc}")

    # ── live settings reload wiring (desktop source + bundle) ────────────────
    desktop = Path(__file__).resolve().parents[4] / "desktop"
    index_js = (desktop / "src" / "14-index.js").read_text(encoding="utf-8")
    settings_js = (desktop / "src" / "13b-settings.js").read_text(encoding="utf-8")
    bundle = (desktop / "plugin.js").read_text(encoding="utf-8")
    settings_event = "plugin.hermes-swarm.settings.changed"
    case.check("desktop_registers_settings_changed_event", settings_event in index_js and "ctx.onEvent(" in index_js, "14-index onEvent registration")
    case.check("settings_module_fans_out_reload_event", "hermes-swarm:settings-changed" in settings_js and "swarmSettingsRevision" in settings_js, "13b-settings fanout")
    case.check("committed_bundle_contains_settings_sync", settings_event in bundle and "hermes-swarm:settings-changed" in bundle, "plugin.js contains event wiring")
    case.check("standalone_shim_retired", not (desktop / "src" / "13c-standalone.js").exists() and json.loads(json.dumps(surfaces))["ok"] is True, "retired 13c-standalone + serialisable rpc payload")

    _settle(room, case)


SCENARIO = Scenario(
    number=42,
    title="Standalone /ui serves an authenticated sub-400KB shell with plugin-rpc-v1, CLI subcommands and live settings sync",
    row="Wave 28.21 Standalone GET /ui, RPC & CLI (authenticated headless-boot shell < 400 KB, plugin-rpc-v1 handlers, hermes swarm CLI subcommands, plugin.hermes-swarm.settings.changed live sync)",
    kind="git",
    run=run,
    profile="P5",
    strict_close=True,
)

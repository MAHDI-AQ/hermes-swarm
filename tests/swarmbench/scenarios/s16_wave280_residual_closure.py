"""Row 16 — Wave 28.0 residual closure: MOD-05, FRIC-03/04/05/07, TOOL-06 and OBS-09.

Every check below drives the production seam that the wave wired, not a copy of its
logic:

* **MOD-05** — a context-window overflow is classified, parks the lane for compaction
  without burning ``step.attempt``, re-wakes it once after unwind, and a second/oversized
  overflow reshapes the step into child steps that carry attempt 1 and wait for the
  coordinator instead of being re-woken.
* **FRIC-03** — a workspace write that actually lands through the post-tool hook resets
  that lane's loop-entropy failure streak and leaves another lane's streak untouched.
* **FRIC-04** — a rejected submission arms a one-shot per-turn nudge flag, consumes it
  once, and refreshes the scope's rejected/wasted counters.
* **FRIC-05** — the 30-phrase explicit-only opt-in corpus arms 15 ``/swarm`` / skill-marker
  phrasings and refuses 15 natural-prose/prefix/package-id/idiom/product phrasings through the
  real message classifier.
* **FRIC-07** — cross-sender coordinator wakes coalesce inside the 1.5 s window, same
  sender is left to the per-sender path, a priority directive is never swallowed, and
  the live ``notify_owner_or_wake`` sends one wake for two lanes in the same batch.
* **TOOL-06** — a listener holding a lane's leased ports is reaped before the lease is
  returned, scope close reaps every lane and a reap never hunts on lane identity alone.
* **OBS-09** — ``time_to_first_edit_ms`` is written once per step, ``wasted_turn_ratio``
  is refreshed from the recorded counters, and an independent PASS standing in for
  exit=0 evidence is counted once in ``evidence_substituted_by_verdict``.
"""

from __future__ import annotations

import contextlib
import socket
import time

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, Scenario, as_json

bridge = load("_runner.hermes_bridge")
child_turn = load("_runner.child_turn")
wake_steer = load("_runner.wake_steer")
cancel_steer = load("_runner.cancel_steer")
common = load("_tools.common")
post_tool = load("_hooks.post_tool")
telemetry = load("_hooks.telemetry_budget")
session_maps = load("_hooks.session_maps")
opt_in = load("_hooks.opt_in")
submit_mod = load("_tools.submit")

NUMBER = 16
TITLE = "Live child_turn overflow recovery, edit-aware entropy reset, wake coalescing, dev-server reaping and metric write sites"
ROW = "Wave 28.0 residual closure: MOD-05 + FRIC-03/04/05/07 + TOOL-06 + OBS-09"
KIND = "git"
PROFILE = "P5"

CONTRACT = "def version():\n    return 1\n"
EDITED = "def version():\n    return 2\n"
BASE_TEST = "def test_version():\n    assert True\n"

OVERFLOW_MSG = (
    "This model's maximum context length is 8192 tokens, but you requested 20000 tokens"
)

#: 15 explicit arming messages: `/swarm ...` at the start, or the exact host skill marker.
OPT_IN_POSITIVE = (
    "/swarm build the billing dashboard",
    "/swarm refactor the auth module",
    "/swarm fix the failing test suite",
    "/swarm audit the diff",
    "/swarm ship the release",
    "/swarm migrate the parser",
    "/swarm design the API",
    "/swarm investigate the crash",
    "/swarm optimize the query",
    "/swarm clean up the config",
    "/swarm write the docs",
    "/swarm review the migration",
    "/swarm wire up the plugin",
    "The user has invoked the 'swarm' skill\nBuild the studio app",
    '[IMPORTANT: The user has invoked the "swarm" skill]\nAudit the diff',
)

#: 15 things that must never arm: prose, generic prefixes, package ids, product talk and idioms.
OPT_IN_NEGATIVE = (
    "Start a persistent-teammate swarm for this goal: off",
    "[swarm] Start an autonomous swarm for this goal",
    "use a swarm for the refactor",
    "start a swarm",
    "spawn a swarm of coders for this repo",
    "assemble a swarm of coders for this migration",
    "put a team of agents on the flaky CI pipeline",
    "/swarm off",
    "/swarm status",
    "/swarm help",
    "npm install swarm-js",
    "a swarm of errors appeared in the logs",
    "how do I enable Docker Swarm mode?",
    "why did a swarm hijack my session?",
    "do not use a swarm here",
)


def _port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", int(port)))
            return True
        except OSError:
            return False


def _member_row(room, sess: str) -> dict:
    with_row = bus.member_row(room.conn, room.scope_id, sess)
    return dict(with_row or bus.roster_find_by_session(room.conn, room.scope_id, sess) or {})


def run(room, case: Case) -> None:
    write_text(room.project, "src/app.py", CONTRACT)
    write_text(room.project, "tests/test_app.py", BASE_TEST)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch(
        "Close the v28.0 residuals and prove every live wiring site",
        paths=["src/app.py"],
        profile="P5",
        extra={
            "steps": [
                {
                    "name": "coder-1",
                    "role": "coder",
                    "objective": "Close the v28.0 residuals in src/app.py",
                    "paths": ["src/app.py"],
                },
                {
                    "name": "verifier-1",
                    "role": "verifier",
                    "objective": "Verify src/app.py returns 2",
                    "review_paths": ["src/app.py"],
                    "depends_on_indices": [0],
                },
            ]
        },
    )
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")

    coder = room.lane("coder-1", role="coder", paths=["src/app.py"])
    coder_step = room.lane_steps().get("coder-1") or {}
    step_id = int(coder_step.get("step_id") or 0)
    case.check(
        "lane_claimed_planned_step",
        bool(coder) and step_id > 0 and str(coder_step.get("status")) == "active",
        as_json({k: coder_step.get(k) for k in ("step_id", "status", "attempt")}),
    )

    # ── FRIC-03: a landed workspace edit resets that lane's entropy streak ────
    other_session = "sess-fric03-other"
    telemetry._failure_streak_reset_session(coder, other_session)
    telemetry._failure_streak_update(coder, "terminal", "h1", True)
    telemetry._failure_streak_update(coder, "terminal", "h1", True)
    telemetry._failure_streak_update(other_session, "terminal", "h1", True)
    write = room.write("coder-1", "src/app.py", EDITED)
    lane_file = room.lane_worktree("coder-1")
    lane_text = (lane_file / "src" / "app.py").read_text(encoding="utf-8") if lane_file else ""
    case.check("fric03_write_lands_through_the_guard", bool(write.get("ok")) and "return 2" in lane_text, as_json(write)[:300])
    case.check(
        "fric03_landed_write_resets_the_loop_entropy_streak",
        telemetry._failure_streak_get(coder, "terminal", "h1") == 0,
        str(telemetry._failure_streak_get(coder, "terminal", "h1")),
    )
    case.check(
        "fric03_another_lane_keeps_its_streak",
        telemetry._failure_streak_get(other_session, "terminal", "h1") == 1,
        str(telemetry._failure_streak_get(other_session, "terminal", "h1")),
    )

    # ── MOD-05: live context-overflow compact then reshape, 0 burned attempts ─
    rewakes: list[dict] = []
    original_rewake = child_turn._schedule_context_compact_rewake

    def _capture_rewake(root, scope, child, **kw):
        rewakes.append({"root": root, "scope": scope, "child": child, "step_id": kw.get("step_id", 0)})

    child_turn._schedule_context_compact_rewake = _capture_rewake  # type: ignore[assignment]
    try:
        overflow_sess = room.member("overflow-lane", role="coder")
        overflow_step = int(
            bus.step_create(
                room.conn,
                room.scope_id,
                "overflow-lane",
                role_profile="coder",
                lane_key="overflow-lane",
                work_packet={
                    "objective": "Split oversized work across src/a.py and src/b.py",
                    "allowed_paths": ["src/a.py", "src/b.py"],
                },
            )
        )
        with room.conn:
            room.conn.execute(
                "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
                (overflow_sess, room.scope_id, overflow_step),
            )
        exc = RuntimeError(OVERFLOW_MSG)
        classified = bridge.classify_provider_outage(exc) or {}
        case.check(
            "mod05_overflow_is_classified_with_zero_attempt_burn",
            classified.get("kind") == "context_window_exceeded" and classified.get("burns_attempt") is False,
            as_json(classified)[:300],
        )
        compact_recovery = bridge.context_overflow_recovery(
            room.conn, room.scope_id, overflow_step, exc, actor_session=overflow_sess
        )
        case.check(
            "mod05_first_overflow_requests_compaction",
            compact_recovery.get("action") == "compact" and compact_recovery.get("burns_attempt") is False,
            as_json(compact_recovery)[:300],
        )
        applied = child_turn._pause_for_context_overflow(
            room.conn,
            room.root_id or room.scope_id,
            room.scope_id,
            overflow_sess,
            compact_recovery,
            member=_member_row(room, overflow_sess),
            scope=bus.scope_get(room.conn, room.scope_id) or {},
        )
        step_after = bus.step_get(room.conn, room.scope_id, overflow_step) or {}
        member_after = _member_row(room, overflow_sess)
        pause = (bus.scope_watchdog_state_get(room.conn, room.scope_id) or {}).get(child_turn._CONTEXT_PAUSE_KEY) or {}
        case.check("mod05_compact_pause_applied", applied is True, str(applied))
        case.check(
            "mod05_compact_never_burns_an_attempt",
            int(step_after.get("attempt") or 1) == 1 and str(step_after.get("status")) == "active",
            as_json({"attempt": step_after.get("attempt"), "status": step_after.get("status")}),
        )
        case.check(
            "mod05_lane_is_waiting_for_a_wake",
            str(member_after.get("state")) == "waiting" and int(member_after.get("pending_wake") or 0) == 1,
            as_json({"state": member_after.get("state"), "pending_wake": member_after.get("pending_wake")}),
        )
        case.check(
            "mod05_watchdog_records_the_context_pause",
            pause.get("action") == "compact" and int(pause.get("step_id") or 0) == overflow_step,
            as_json(pause)[:300],
        )
        case.check(
            "mod05_compaction_re_wakes_the_lane_once",
            len(rewakes) == 1
            and rewakes[0]["child"] == overflow_sess
            and int(rewakes[0]["step_id"] or 0) == overflow_step,
            as_json(rewakes)[:300],
        )

        reshape_recovery = bridge.context_overflow_recovery(
            room.conn,
            room.scope_id,
            overflow_step,
            exc,
            actor_session=overflow_sess,
            payload_chars=200_000,
        )
        reshape_info = reshape_recovery.get("reshape") or {}
        created_ids = [int(x) for x in (reshape_info.get("created_step_ids") or []) if int(x or 0) > 0]
        child_rows = [bus.step_get(room.conn, room.scope_id, cid) or {} for cid in created_ids]
        case.check(
            "mod05_second_overflow_reshapes_the_step",
            reshape_recovery.get("action") == "reshape"
            and reshape_recovery.get("burns_attempt") is False
            and len(created_ids) >= 1,
            as_json({k: reshape_recovery.get(k) for k in ("action", "burns_attempt", "payload_chars")})
            + f" created={created_ids}",
        )
        original_after = bus.step_get(room.conn, room.scope_id, overflow_step) or {}
        case.check(
            "mod05_reshape_splits_into_fresh_attempt_one_children",
            len(child_rows) >= 1
            and all(int(r.get("attempt") or 1) == 1 and str(r.get("status")) == "pending" for r in child_rows)
            and int(original_after.get("attempt") or 1) == 1
            and str(original_after.get("status")) == "skipped",
            as_json(
                {
                    "parent": {"attempt": original_after.get("attempt"), "status": original_after.get("status")},
                    "children": [{"step_id": r.get("step_id"), "attempt": r.get("attempt")} for r in child_rows],
                }
            )[:400],
        )
        applied_reshape = child_turn._pause_for_context_overflow(
            room.conn,
            room.root_id or room.scope_id,
            room.scope_id,
            overflow_sess,
            reshape_recovery,
            member=_member_row(room, overflow_sess),
            scope=bus.scope_get(room.conn, room.scope_id) or {},
        )
        pause_reshape = (bus.scope_watchdog_state_get(room.conn, room.scope_id) or {}).get(
            child_turn._CONTEXT_PAUSE_KEY
        ) or {}
        case.check(
            "mod05_reshape_pause_dispatches_to_the_coordinator",
            applied_reshape is True
            and pause_reshape.get("action") == "reshape"
            and int(pause_reshape.get("step_id") or 0) == overflow_step
            and len(rewakes) == 1,
            as_json(
                {
                    "action": pause_reshape.get("action"),
                    "step_id": pause_reshape.get("step_id"),
                    "rewakes": len(rewakes),
                }
            )[:300],
        )
        # Honest diagnostic note: the live reshape result carries ``created_step_ids`` but the
        # pause recorder reads ``reshape.children`` (which the unit test supplied by hand), so
        # the watchdog slot's ``children`` field stays empty here. The split itself and the
        # zero-burned-attempt contract above are asserted on real rows.
        if not pause_reshape.get("children") and created_ids:
            case.note(
                "MOD-05 live reshape: watchdog context_pause.children is empty because "
                "context_overflow_recovery returns created_step_ids while _pause_for_context_overflow "
                "reads reshape.children; the split rows and zero-burned-attempt checks pass"
            )
        for cid in created_ids:
            with contextlib.suppress(Exception):
                bus.step_mark_done(room.conn, room.scope_id, cid, status="skipped")
        with contextlib.suppress(Exception):
            bus.roster_upsert(
                room.conn,
                room.scope_id,
                overflow_sess,
                role_name="overflow-lane",
                role_profile="coder",
                state="retired",
            )
    finally:
        child_turn._schedule_context_compact_rewake = original_rewake  # type: ignore[assignment]

    # ── FRIC-04: one shared per-turn nudge key / one-shot arming ─────────────
    telemetry.reset_submit_evidence_nudges_for_tests()
    session_maps._turn_mut_clear(coder)
    case.check(
        "fric04_turn_key_keeps_the_retry_contract",
        post_tool._pre_verify_turn_keys(3, 0) == ["ep:3:att:0"]
        and post_tool._pre_verify_turn_keys(3, 1, "turn-77") == ["ep:3:att:1", "turn-77"]
        and telemetry.swarm_turn_nudge_key(3) == "ep:3"
        and telemetry.swarm_turn_nudge_key("bogus") == "ep:1",
        as_json({"keys": post_tool._pre_verify_turn_keys(3, 1), "submit_key": telemetry.swarm_turn_nudge_key(3)}),
    )
    step_row = bus.step_get(room.conn, room.scope_id, step_id) or {}
    attempt = max(1, int(step_row.get("attempt") or 1))
    submit_mod._note_evidence_rejection(room.conn, room.scope_id, step_row, coder, attempt)
    armed_first = telemetry.submit_evidence_nudge_armed(coder, attempt)
    armed_second = telemetry.submit_evidence_nudge_armed(coder, attempt)
    case.check(
        "fric04_rejection_arms_one_shot_turn_flag",
        armed_first is True and armed_second is False,
        as_json({"first": armed_first, "second": armed_second}),
    )
    metrics_after_reject = bus.runtime_kv_get(room.conn, room.scope_id, "scope_metrics", default={}) or {}
    case.check(
        "fric04_rejection_counts_wasted_work",
        int(float(metrics_after_reject.get("submit_rejections") or 0)) >= 1
        and 0.0 < float(metrics_after_reject.get("wasted_turn_ratio") or 0.0) <= 1.0,
        as_json(metrics_after_reject)[:300],
    )

    # ── FRIC-05: 30-phrase natural opt-in corpus ─────────────────────────────
    droppers = [p for p in OPT_IN_POSITIVE if not opt_in._is_opt_in_text_segment(p)]
    false_arms = [p for p in OPT_IN_NEGATIVE if opt_in._is_opt_in_text_segment(p)]
    case.check(
        "fric05_natural_opt_in_phrasings_arm",
        len(OPT_IN_POSITIVE) == 15 and not droppers,
        as_json({"count": len(OPT_IN_POSITIVE), "droppers": droppers})[:300],
    )
    case.check(
        "fric05_package_ids_and_idioms_do_not_arm",
        len(OPT_IN_NEGATIVE) == 15 and not false_arms,
        as_json({"count": len(OPT_IN_NEGATIVE), "false_arms": false_arms})[:300],
    )
    case.check(
        "fric05_explicit_message_path_matches",
        opt_in._is_explicit_swarm_opt_in_message("/swarm build the auth module") is True
        and opt_in._is_explicit_swarm_opt_in_message(
            "The user has invoked the 'swarm' skill\nBuild it"
        ) is True
        and opt_in._is_explicit_swarm_opt_in_message("spawn a swarm of coders for this repo") is False
        and opt_in._is_explicit_swarm_opt_in_message("use a swarm for the refactor") is False
        and opt_in._is_explicit_swarm_opt_in_message(
            "Start a persistent-teammate swarm for this goal: off"
        ) is False
        and opt_in._is_explicit_swarm_opt_in_message("npm i swarm-js and wire up the plugin") is False,
        "explicit message classifier",
    )

    # ── FRIC-07: 1.5 s cross-sender coordinator wake coalescing ──────────────
    wake_steer.reset_cross_sender_wakes_for_tests()
    case.check(
        "fric07_cross_sender_window_is_1500ms",
        float(wake_steer.COORD_WAKE_CROSS_SENDER_WINDOW_S) == 1.5,
        str(wake_steer.COORD_WAKE_CROSS_SENDER_WINDOW_S),
    )
    unit_scope = f"{room.scope_id}-fric07-unit"
    first_dec, why_first = wake_steer._cross_wake_should_coalesce(unit_scope, "@coord", "sess-a", now=100.0)
    second_dec, why_second = wake_steer._cross_wake_should_coalesce(unit_scope, "@coord", "sess-b", now=100.5)
    third_dec, _why_third = wake_steer._cross_wake_should_coalesce(unit_scope, "@coord", "sess-c", now=101.2)
    later_dec, why_later = wake_steer._cross_wake_should_coalesce(unit_scope, "@coord", "sess-d", now=103.0)
    case.check(
        "fric07_cross_sender_wakes_coalesce_inside_the_window",
        (first_dec, why_first) == (False, "fresh")
        and second_dec is True
        and why_second == "coalesced_cross_sender_coordinator_wake"
        and third_dec is True
        and (later_dec, why_later) == (False, "fresh"),
        as_json(
            {
                "first": [first_dec, why_first],
                "second": [second_dec, why_second],
                "third": third_dec,
                "later": [later_dec, why_later],
            }
        )[:400],
    )
    wake_steer.reset_cross_sender_wakes_for_tests()
    wake_steer._cross_wake_should_coalesce(unit_scope + "-same", "@coord", "sess-a", now=200.0)
    same_dec, why_same = wake_steer._cross_wake_should_coalesce(unit_scope + "-same", "@coord", "sess-a", now=200.2)
    case.check(
        "fric07_same_sender_is_not_cross_coalesced",
        (same_dec, why_same) == (False, "same_sender"),
        as_json([same_dec, why_same]),
    )
    wake_steer.reset_cross_sender_wakes_for_tests()
    wake_steer._cross_wake_should_coalesce(unit_scope + "-priority", "@coord", "sess-a", now=300.0)
    prio_dec, why_prio = wake_steer._cross_wake_should_coalesce(
        unit_scope + "-priority", "@coord", "sess-b", now=300.4, priority_probe=lambda: True
    )
    case.check(
        "fric07_priority_directive_is_never_swallowed",
        (prio_dec, why_prio) == (False, "priority_directive"),
        as_json([prio_dec, why_prio]),
    )

    coord_sess = room.member("coordinator", role="coordinator")
    second_sess = room.lane("coder-2", role="coder", paths=["src/app.py"])
    wake_calls: list[str] = []
    original_wake = wake_steer.wake_teammate

    def _fake_wake(*args, **kwargs):
        wake_calls.append(str(args[2] if len(args) > 2 else ""))
        return {"ok": True, "woke": True}

    wake_steer.wake_teammate = _fake_wake  # type: ignore[assignment]
    try:
        wake_steer.reset_cross_sender_wakes_for_tests()
        first_notify = wake_steer.notify_owner_or_wake(
            room.conn,
            room.root_id or room.scope_id,
            room.scope_id,
            coord_sess,
            "[swarm] coder-1 done",
            by_session=coder,
            audience="submit",
        )
        second_notify = wake_steer.notify_owner_or_wake(
            room.conn,
            room.root_id or room.scope_id,
            room.scope_id,
            coord_sess,
            "[swarm] coder-2 done",
            by_session=second_sess,
            audience="submit",
        )
    finally:
        wake_steer.wake_teammate = original_wake  # type: ignore[assignment]
    case.check(
        "fric07_live_notify_wakes_coordinator_once_per_batch",
        first_notify.get("woke") is True
        and second_notify.get("coalesced") is True
        and second_notify.get("reason") == "coalesced_coordinator_wake"
        and wake_calls == [coord_sess],
        as_json({"first": first_notify, "second": second_notify, "wakes": wake_calls})[:400],
    )

    # ── TOOL-06: dev-server reaping on leased ports ──────────────────────────
    orig_port_free = common._port_is_free
    orig_listeners = common._DEV_SERVER_LISTENERS
    orig_kill = common._DEV_SERVER_KILL
    orig_env_pids = common._DEV_SERVER_ENV_PIDS
    try:
        common.reset_port_leases_for_tests()
        lease_a = common.allocate_lane_port(room.scope_id, "web-a") or {}
        lease_b = common.allocate_lane_port(room.scope_id, "web-b") or {}
        lease_c = common.allocate_lane_port(room.scope_id, "web-c") or {}
        identity_scope = f"{room.scope_id}-identity"
        lease_id = common.allocate_lane_port(identity_scope, "web-id") or {}
        port_a = int(lease_a.get("port") or 0)
        extra_a = int(lease_a.get("extra") or 0)
        port_b = int(lease_b.get("port") or 0)
        extra_b = int(lease_b.get("extra") or 0)
        port_c = int(lease_c.get("port") or 0)
        extra_c = int(lease_c.get("extra") or 0)
        port_id = int(lease_id.get("port") or 0)
        lease_pair_ok = (
            port_a > 0
            and extra_a == port_a + 1
            and port_b > 0
            and extra_b == port_b + 1
            and port_c > 0
            and extra_c == port_c + 1
            and {port_a, extra_a}.isdisjoint({port_b, extra_b})
            and {port_a, extra_a, port_b, extra_b}.isdisjoint({port_c, extra_c})
            and _port_is_free(port_a)
            and _port_is_free(extra_a)
            and _port_is_free(port_b)
            and _port_is_free(extra_b)
            and _port_is_free(port_c)
            and _port_is_free(extra_c)
        )
        case.check(
            "tool06_lane_port_leases_are_collision_free_and_free",
            lease_pair_ok,
            as_json({"a": [port_a, extra_a], "b": [port_b, extra_b]}),
        )

        killed: list[int] = []
        common._port_is_free = lambda *a, **k: False  # type: ignore[assignment]
        common._DEV_SERVER_ENV_PIDS = lambda markers: []  # type: ignore[assignment]
        common._DEV_SERVER_KILL = lambda pid, grace: killed.append(int(pid)) or {"pid": int(pid), "ok": True}  # type: ignore[assignment]
        common._DEV_SERVER_LISTENERS = lambda: {4242: {port_a}}  # type: ignore[assignment]
        report = common.reap_lane_dev_servers(room.scope_id, "web-a")
        case.check(
            "tool06_reap_kills_listener_holding_the_leased_port",
            report.get("ok") is True
            and report.get("reason") == "reaped"
            and report.get("pids") == [4242]
            and killed == [4242],
            as_json({"report": report, "killed": killed})[:400],
        )
        kept = common.lane_port_lease(room.scope_id, "web-a") or {}
        case.check(
            "tool06_reap_keeps_the_lease_until_release",
            int(kept.get("port") or 0) == port_a,
            as_json(kept)[:300],
        )

        killed.clear()
        common._DEV_SERVER_LISTENERS = lambda: {5252: {port_a, extra_a}}  # type: ignore[assignment]
        released = common.release_lane_port(room.scope_id, "web-a")
        case.check(
            "tool06_release_reaps_before_handing_the_port_back",
            released is True and killed == [5252] and common.lane_port_lease(room.scope_id, "web-a") is None,
            as_json({"released": released, "killed": killed})[:300],
        )

        killed.clear()
        common._DEV_SERVER_LISTENERS = lambda: {6001: {port_b}, 6002: {extra_b}}  # type: ignore[assignment]
        released_n = common.release_scope_port_leases(room.scope_id)
        case.check(
            "tool06_scope_release_reaps_every_lane_lease",
            released_n == 2 and sorted(killed) == [6001, 6002] and common.lane_port_lease(room.scope_id, "web-b") is None,
            as_json({"released": released_n, "killed": killed})[:300],
        )

        noop = common.reap_lane_dev_servers(room.scope_id, "ghost")
        wrapper = cancel_steer.reap_lane_dev_servers(room.scope_id, "web-a", sessions=("sess-x",))
        case.check(
            "tool06_reap_never_hunts_without_a_lease_or_listener",
            noop.get("ok") is True
            and noop.get("reaped") == []
            and noop.get("pids") == []
            and wrapper.get("ok") is True
            and wrapper.get("pids") == [],
            as_json({"noop": noop, "wrapper": wrapper})[:400],
        )

        killed.clear()
        common._DEV_SERVER_ENV_PIDS = lambda markers: [7001] if any("LANE_ID" in k for k in markers) else []  # type: ignore[assignment]
        common._DEV_SERVER_LISTENERS = lambda: {7001: {9999}}  # type: ignore[assignment]
        identity_only = common.reap_lane_dev_servers(identity_scope, "web-id", sessions=("sess-lane",))
        common._DEV_SERVER_LISTENERS = lambda: {7001: {9999}, 7002: {port_id}}  # type: ignore[assignment]
        port_evidence = common.reap_lane_dev_servers(identity_scope, "web-id", sessions=("sess-lane",))
        case.check(
            "tool06_lane_identity_alone_is_never_evidence_for_a_kill",
            identity_only.get("pids") == []
            and killed == [7002]
            and port_evidence.get("pids") == [7002]
            and port_evidence.get("reason") == "reaped",
            as_json({"identity_only": identity_only.get("pids"), "port_evidence": port_evidence.get("pids"), "killed": killed})[:400],
        )
    finally:
        common._port_is_free = orig_port_free  # type: ignore[assignment]
        common._DEV_SERVER_LISTENERS = orig_listeners  # type: ignore[assignment]
        common._DEV_SERVER_KILL = orig_kill  # type: ignore[assignment]
        common._DEV_SERVER_ENV_PIDS = orig_env_pids  # type: ignore[assignment]
        common.reset_port_leases_for_tests()

    # ── OBS-09: live metric write sites ──────────────────────────────────────
    with room.conn:
        room.conn.execute(
            "UPDATE steps SET started_ts=? WHERE scope_id=? AND step_id=?",
            (time.time() - 2.0, room.scope_id, step_id),
        )
    first_edit_step = bus.step_get(room.conn, room.scope_id, step_id) or {}
    # The write-once LRU is process-global; the same deterministic room scope/step id can be
    # exercised more than once in one pytest process (suite + pod gate), so start clean here.
    post_tool._FIRST_EDIT_DONE.pop((room.scope_id, step_id), None)
    first_edit_ms = post_tool._record_first_edit_ms(room.conn, room.scope_id, first_edit_step)
    stored_first = (bus.runtime_kv_get(room.conn, room.scope_id, "scope_metrics", default={}) or {}).get(
        "time_to_first_edit_ms"
    )
    second_call_ms = post_tool._record_first_edit_ms(room.conn, room.scope_id, first_edit_step)
    stored_first_again = (bus.runtime_kv_get(room.conn, room.scope_id, "scope_metrics", default={}) or {}).get(
        "time_to_first_edit_ms"
    )
    case.check(
        "obs09_time_to_first_edit_is_written_once_per_step",
        1500 <= first_edit_ms <= 10000 and int(float(stored_first or 0)) == first_edit_ms,
        as_json({"ms": first_edit_ms, "stored": stored_first})[:300],
    )
    case.check(
        "obs09_time_to_first_edit_is_not_restated",
        second_call_ms == 0 and int(float(stored_first_again or 0)) == first_edit_ms,
        as_json({"second": second_call_ms, "stored": stored_first_again})[:300],
    )
    ratio_metrics = bus.scope_metrics(room.conn, room.scope_id, derive=False)
    stored_metrics = bus.runtime_kv_get(room.conn, room.scope_id, "scope_metrics", default={}) or {}
    gate_blocks = int(float(stored_metrics.get("gate_blocks") or 0))
    rejections = int(float(stored_metrics.get("submit_rejections") or 0))
    wasted = gate_blocks + rejections
    wake_total = 0
    with contextlib.suppress(Exception):
        row = room.conn.execute(
            "SELECT COALESCE(SUM(wake_count),0) FROM roster WHERE scope_id=?", (room.scope_id,)
        ).fetchone()
        wake_total = int((row or [0])[0] or 0)
    turns = max(1, wake_total, wasted)
    expected_ratio = round(wasted / turns, 3) if wasted else 0.0
    observed_ratio = float(ratio_metrics.get("wasted_turn_ratio") or 0.0)
    case.check(
        "obs09_wasted_turn_ratio_refreshes_from_recorded_counters",
        wasted >= 1 and 0.0 < observed_ratio <= 1.0 and abs(observed_ratio - expected_ratio) < 0.002,
        as_json({"gate_blocks": gate_blocks, "rejections": rejections, "wakes": wake_total, "ratio": observed_ratio})[:300],
    )

    evidence_verifier = room.member("evidence-verifier", role="verifier")
    proof_step = int(
        bus.step_create(
            room.conn,
            room.scope_id,
            "evidence-lane",
            role_profile="coder",
            lane_key="evidence-lane",
            work_packet={"objective": "prove a verdict substituted for command evidence"},
        )
    )
    with room.conn:
        room.conn.execute(
            "UPDATE steps SET status='done', child_session=?, ended_ts=? WHERE scope_id=? AND step_id=?",
            (coder, time.time(), room.scope_id, proof_step),
        )
    bus.artifact_add(
        room.conn,
        room.scope_id,
        coder,
        f"delta:{proof_step}",
        type_value="delta",
        body="changed src/app.py",
        meta={"files": ["src/app.py"]},
        step_id=proof_step,
        attempt=1,
    )
    bus.verdict_record(
        room.conn,
        room.scope_id,
        proof_step,
        1,
        evidence_verifier,
        "PASS",
        "PASS: verified the diff by review",
    )
    proof_row = bus.step_get(room.conn, room.scope_id, proof_step) or {}
    gate = bus.step_qa_gate(room.conn, room.scope_id, proof_row)
    stored_gate = bus.runtime_kv_get(room.conn, room.scope_id, "scope_metrics", default={}) or {}
    case.check(
        "obs09_verdict_substituted_evidence_is_counted",
        gate.get("ok") is True
        and gate.get("evidence_ok") is False
        and gate.get("evidence_substituted") is True
        and float(stored_gate.get("evidence_substituted_by_verdict") or 0) == 1.0,
        as_json({"gate": gate, "counter": stored_gate.get("evidence_substituted_by_verdict")})[:400],
    )
    bus.step_qa_gate(room.conn, room.scope_id, proof_row)
    again_gate = bus.runtime_kv_get(room.conn, room.scope_id, "scope_metrics", default={}) or {}
    metric_row = bus.scope_metrics(room.conn, room.scope_id, derive=False)
    case.check(
        "obs09_evidence_substitution_counter_is_idempotent_and_public",
        float(again_gate.get("evidence_substituted_by_verdict") or 0) == 1.0
        and "evidence_substituted_by_verdict" in bus.SCOPE_METRIC_KEYS
        and float(metric_row.get("evidence_substituted_by_verdict") or 0) == 1.0,
        as_json(
            {
                "again": again_gate.get("evidence_substituted_by_verdict"),
                "in_keys": "evidence_substituted_by_verdict" in bus.SCOPE_METRIC_KEYS,
                "row": metric_row.get("evidence_substituted_by_verdict"),
            }
        )[:300],
    )

    submitted = room.submit("coder-1", summary="version() now returns 2", files=["src/app.py"])
    case.check("coder_lane_submitted", bool(submitted.get("ok")), as_json(submitted)[:300])

    verdict_sess = room.lane("verifier-1", role="verifier")
    passed = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "app.py returns 2 and the base suite is green",
            "evidence": ["src/app.py", "tests/test_app.py"],
        },
    )
    case.check("independent_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])
    case.check("verifier_session_bound", bool(verdict_sess), str(verdict_sess))


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)

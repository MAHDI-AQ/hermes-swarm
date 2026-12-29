"""Track M5: Provider circuit breaker (401/402/403 vs 429/502-529), jittered backoff, and OS-safe cleanup."""

from __future__ import annotations

import os
import stat
from email.utils import formatdate
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.hooks import model, tool
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_resilience


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status_code": 401, "message": "Unauthorized"},
        {"status_code": 402, "message": "Payment required"},
        {"status_code": 403, "message": "Forbidden"},
        {"status_code": 429, "error_code": "insufficient_quota", "message": "Quota exhausted"},
        {"message": "billing_hard_limit_reached on organization"},
        {"message": "enforced_spend_limit_reached"},
        {"message": "Your credit balance is too low to access this API."},
    ],
)
def test_terminal_billing_and_auth_failures_trip_immediately(kwargs: dict) -> None:
    cls = swarm_resilience.classify_provider_error(**kwargs)
    assert cls.category == "billing_or_auth"
    assert cls.terminal is True
    assert cls.retryable is False


@pytest.mark.parametrize("code", [429, 502, 503, 504, 529])
def test_transient_capacity_headers_backoff_and_adaptive_stepdown(code: int) -> None:
    now_ts = 1_750_000_000.0
    http_date = formatdate(now_ts + 15.0, usegmt=True)
    assert swarm_resilience.parse_retry_after_headers({"Retry-After": "12"}) == 12.0
    assert abs((swarm_resilience.parse_retry_after_headers({"Retry-After": http_date}, now_ts=now_ts) or 0) - 15.0) <= 1.5
    assert swarm_resilience.parse_retry_after_headers({"x-ratelimit-reset-requests": "1m30s"}) == 90.0
    assert swarm_resilience.parse_retry_after_headers({"x-ratelimit-reset-tokens": "250ms"}) == 0.25

    cls = swarm_resilience.classify_provider_error(
        status_code=code,
        message="temporarily overloaded",
        headers={"Retry-After": "8"},
    )
    assert cls.category == "transient_capacity"
    assert cls.terminal is False
    assert cls.retryable is True
    assert cls.retry_after_s == 8.0

    # Backoff has strictly positive jitter and honors retry_after_s floor.
    delay = swarm_resilience.compute_backoff_s(1, retry_after_s=8.0, rng=lambda: 0.0)
    assert delay > 8.0
    no_header_delay = swarm_resilience.compute_backoff_s(2, base_s=1.0, cap_s=30.0, rng=lambda: 0.5)
    assert 4.0 < no_header_delay <= 35.0


def test_adaptive_concurrency_stepdown_and_gradual_recovery() -> None:
    breaker = swarm_resilience.CircuitBreakerState(max_concurrency=10, adaptive_concurrency=10)
    transient = swarm_resilience.classify_provider_error(status_code=429, message="rate_limit")
    t0 = 1_750_000_000.0
    breaker.record_failure(transient, now_ts=t0, rng=lambda: 0.2)
    assert breaker.adaptive_concurrency == 5
    breaker.record_failure(transient, now_ts=t0 + 1.0, rng=lambda: 0.2)
    assert breaker.adaptive_concurrency == 2
    breaker.record_failure(transient, now_ts=t0 + 2.0, rng=lambda: 0.2)
    assert breaker.adaptive_concurrency == 1
    assert breaker.tripped is True

    # Sibling success during active cooldown must NOT clear the tripped breaker.
    breaker.record_success(now_ts=t0 + 2.1)
    assert breaker.tripped is True

    # Three healthy calls after cooldown expires un-trip and step concurrency up gradually.
    after_cooldown = max(breaker.retry_after_until, t0 + 2.0) + 1.0
    breaker.record_success(now_ts=after_cooldown)
    assert breaker.tripped is False
    breaker.record_success(now_ts=after_cooldown + 1.0)
    breaker.record_success(now_ts=after_cooldown + 2.0)
    assert breaker.adaptive_concurrency == 2


def test_terminal_402_preserves_completed_packets_and_blocks_new_dispatch(tmp_path: Path) -> None:
    services = FakeServices(session_id="sess-cb", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Multi-packet resilience run",
                "workspace_root": str(tmp_path),
                "packets": [
                    {"worker_id": "w1", "role": "coder", "goal": "Packet 1", "owned_paths": ["p1.txt"]},
                    {"worker_id": "w2", "role": "coder", "goal": "Packet 2", "owned_paths": ["p2.txt"]},
                ],
            },
        )
        rid = plan["run_id"]
        host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "completed",
                "summary": "Packet 1 completed cleanly",
                "changed_files": ["p1.txt"],
            },
        )

        # Provider returns HTTP 402 credit balance error.
        host.fire_hook(
            model.request.failed,
            {
                "session_id": "sess-cb",
                "provider": "anthropic",
                "model": "example-model",
                "api_call_count": 2,
                "started_at": 10.0,
                "ended_at": 11.0,
                "api_duration": 1.0,
                "status_code": 402,
                "reason": "billing",
                "error": {"code": "billing_hard_limit_reached", "message": "credit balance is too low"},
            },
        )

        # Completed packet is preserved; further dispatch and delegate_task are blocked.
        status = host.call_tool("swarm_status", {"run_id": rid})
        assert status["run"]["completed_packets"] == 1
        assert status["run"]["status"] == "paused"
        assert status["circuit_breaker"]["tripped"] is True
        assert status["circuit_breaker"]["category"] == "billing_or_auth"

        blocked_dispatch = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        assert isinstance(blocked_dispatch, ToolError)
        assert blocked_dispatch.details["code"] == "circuit_breaker_open"

        blocked_delegate = host.fire_hook(
            tool.before_call,
            {"session_id": "sess-cb", "tool_name": "delegate_task", "args": {"tasks": [{"goal": "more"}]}},
        )
        assert blocked_delegate[0]["action"] == "block"

        # Operator reset restores dispatch cleanly.
        reset = host.call_tool("swarm_control", {"action": "reset_breaker", "run_id": rid})
        assert reset["ok"] is True
        assert reset["circuit_breaker"]["tripped"] is False


def test_cross_platform_readonly_cleanup_and_boundary_guard(tmp_path: Path) -> None:
    boundary = tmp_path / "sandbox"
    target = boundary / "run-old"
    target.mkdir(parents=True)
    ro_file = target / "readonly.txt"
    ro_file.write_text("locked content", encoding="utf-8")
    os.chmod(ro_file, stat.S_IREAD)

    assert swarm_resilience.safe_remove_tree(target, boundary=boundary) is True
    assert not target.exists()

    # Refuses deletion outside declared boundary and refuses $HOME.
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ValueError):
        swarm_resilience.safe_remove_tree(outside, boundary=boundary)
    with pytest.raises(ValueError):
        swarm_resilience.safe_remove_tree(Path.home())


@pytest.mark.parametrize(
    ("reason", "expected_cat", "expected_terminal", "expected_retryable"),
    [
        ("billing", "billing_or_auth", True, False),
        ("auth", "billing_or_auth", True, False),
        ("auth_permanent", "billing_or_auth", True, False),
        ("server_error", "transient_capacity", False, True),
        ("timeout", "transient_capacity", False, True),
        ("rate_limit", "transient_capacity", False, True),
        ("overloaded", "transient_capacity", False, True),
    ],
)
def test_hermes_failover_reason_strings_classified_without_status_code(
    reason: str,
    expected_cat: str,
    expected_terminal: bool,
    expected_retryable: bool,
) -> None:
    cls = swarm_resilience.classify_provider_error(status_code=None, reason=reason)
    assert cls.category == expected_cat
    assert cls.terminal is expected_terminal
    assert cls.retryable is expected_retryable


def test_sticky_billing_breaker_and_adaptive_concurrency_zero_persisted(tmp_path: Path) -> None:
    from hermes_swarm import swarm_store

    # In-memory stickiness: 402 -> subsequent 429 -> record_success NEVER downgrades billing_or_auth.
    breaker = swarm_resilience.CircuitBreakerState(max_concurrency=8, adaptive_concurrency=8)
    breaker.record_failure(swarm_resilience.classify_provider_error(status_code=402, reason="billing"))
    assert breaker.tripped is True
    assert breaker.category == "billing_or_auth"
    assert breaker.adaptive_concurrency == 0

    breaker.record_failure(
        swarm_resilience.classify_provider_error(status_code=429, headers={"Retry-After": "5"})
    )
    assert breaker.tripped is True
    assert breaker.category == "billing_or_auth"
    assert breaker.adaptive_concurrency == 0

    breaker.record_success()
    assert breaker.tripped is True
    assert breaker.category == "billing_or_auth"
    assert breaker.adaptive_concurrency == 0

    # Persistence via SwarmStore preserves adaptive_concurrency=0 (never clobbered to 1).
    services = FakeServices(session_id="sess-sticky", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Sticky 402 SQLite persistence",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "goal": "Work"}],
            },
        )
        rid = plan["run_id"]
        host.fire_hook(
            model.request.failed,
            {
                "session_id": "sess-sticky",
                "provider": "openai",
                "model": "example-model",
                "api_call_count": 1,
                "started_at": 1.0,
                "ended_at": 2.0,
                "api_duration": 1.0,
                "status_code": None,
                "reason": "billing",
                "error": {"message": "soft billing halt"},
            },
        )
        store = swarm_store.get_store(services.to_services())
        cb = store.get_circuit_breaker(rid)
        assert cb["tripped"] is True
        assert cb["category"] == "billing_or_auth"
        assert cb["adaptive_concurrency"] == 0

        # Subsequent 429 from in-flight sibling and healthy call keep billing_or_auth intact.
        host.fire_hook(
            model.request.failed,
            {
                "session_id": "sess-sticky",
                "provider": "openai",
                "model": "example-model",
                "api_call_count": 2,
                "started_at": 2.0,
                "ended_at": 3.0,
                "api_duration": 1.0,
                "status_code": 429,
                "reason": "rate_limit",
                "error": {"message": "too many requests"},
            },
        )
        host.fire_hook(
            model.request.finished,
            {
                "session_id": "sess-sticky",
                "provider": "openai",
                "model": "example-model",
                "response_model": "example-model",
                "api_call_count": 3,
                "started_at": 3.0,
                "ended_at": 4.0,
                "api_duration": 1.0,
                "message_count": 2,
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                "assistant_message": {"role": "assistant", "content": "ok"},
                "assistant_content_chars": 2,
                "assistant_tool_call_count": 0,
            },
        )
        cb_after = store.get_circuit_breaker(rid)
        assert cb_after["tripped"] is True
        assert cb_after["category"] == "billing_or_auth"
        assert cb_after["adaptive_concurrency"] == 0


def test_transient_retry_after_until_unblocks_after_cooldown_and_pause_blocks_dispatch(
    tmp_path: Path,
) -> None:
    import time
    from hermes_swarm import swarm_store

    services = FakeServices(session_id="sess-cooldown", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Cooldown and pause guard",
                "workspace_root": str(tmp_path),
                "packets": [
                    {"worker_id": "w1", "goal": "Task 1"},
                    {"worker_id": "w2", "goal": "Task 2"},
                ],
            },
        )
        rid = plan["run_id"]

        # Pause guard blocks swarm_dispatch and does NOT flip status back to running.
        host.call_tool("swarm_control", {"action": "pause", "run_id": rid})
        paused_err = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        assert isinstance(paused_err, ToolError)
        assert paused_err.details["code"] == "run_paused"
        assert host.call_tool("swarm_status", {"run_id": rid})["run"]["status"] == "paused"

        # Resume unblocks dispatch.
        host.call_tool("swarm_control", {"action": "resume", "run_id": rid})
        disp1 = host.call_tool(
            "swarm_dispatch", {"run_id": rid, "packet_ids": ["w1"], "provision_workspaces": False}
        )
        assert isinstance(disp1, dict) and disp1["ok"] is True

        # Trigger transient 429 with Retry-After -> persists retry_after_until and blocks immediately.
        host.fire_hook(
            model.request.failed,
            {
                "session_id": "sess-cooldown",
                "provider": "openrouter",
                "model": "example-model",
                "api_call_count": 1,
                "started_at": 10.0,
                "ended_at": 11.0,
                "api_duration": 1.0,
                "status_code": 429,
                "reason": "rate_limit",
                "error": {"message": "slow down", "headers": {"Retry-After": "120"}},
            },
        )
        store = swarm_store.get_store(services.to_services())
        cb = store.get_circuit_breaker(rid)
        assert cb["tripped"] is True
        assert cb["retry_after_until"] > time.time()

        blocked = host.call_tool(
            "swarm_dispatch", {"run_id": rid, "packet_ids": ["w2"], "provision_workspaces": False}
        )
        assert isinstance(blocked, ToolError)
        assert blocked.details["code"] == "circuit_breaker_open"

        # Expire cooldown timestamp in SQLite -> dispatch unblocks automatically with stepped-down concurrency.
        cb["retry_after_until"] = time.time() - 5.0
        store.save_circuit_breaker(rid, cb)

        disp2 = host.call_tool(
            "swarm_dispatch", {"run_id": rid, "packet_ids": ["w2"], "provision_workspaces": False}
        )
        assert isinstance(disp2, dict) and disp2["ok"] is True
        assert disp2["effective_concurrency"] == cb["adaptive_concurrency"]

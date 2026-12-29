"""Red-Before-Green oracles for store concurrency, resilience cooldowns, and redact-before-clamp."""

from __future__ import annotations

import ast
import json
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hermes_sdk.testing import FakeRedaction, FakeServices

from hermes_swarm import swarm_prefix, swarm_resilience, swarm_store

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_run(store: swarm_store.SwarmStore, project_root: Path, run_id: str, *, status: str = "planned") -> str:
    store.create_run(
        run_id=run_id,
        session_id=f"sess-{run_id}",
        goal="Oracle test run",
        workspace_mode="non_git_workspace",
        effective_workspace_mode="remote_scoped",
        configured_workspace_mode="remote_scoped",
        project_root=str(project_root),
        is_git_repo=False,
        max_concurrent_children=36,
        concurrency_source="test",
        scaling_mode="pyramid",
        tier_count=2,
        lead_count=6,
        workers_per_lead=6,
        depth=0,
        max_swarm_depth=2,
        max_total_packets=64,
        packet_timeout_s=60,
        prefix_sha256="a" * 64,
        budget_directive="",
    )
    if status != "planned":
        store.update_run_status(run_id, status)
    return run_id


def test_ast_zero_bare_rollback_outside_safe_rollback() -> None:
    src_path = REPO_ROOT / "swarm_store.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
    offenders: list[tuple[int, str]] = []

    class _Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.fn_stack: list[str] = []

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.fn_stack.append(node.name)
            self.generic_visit(node)
            self.fn_stack.pop()

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self.fn_stack.append(node.name)
            self.generic_visit(node)
            self.fn_stack.pop()

        def visit_Call(self, node: ast.Call) -> None:
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "execute"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and "ROLLBACK" in node.args[0].value.upper()
            ):
                enclosing = self.fn_stack[-1] if self.fn_stack else "<module>"
                if enclosing != "_safe_rollback":
                    offenders.append((node.lineno, enclosing))
            self.generic_visit(node)

    _Visitor().visit(tree)
    assert offenders == [], f"Found bare ROLLBACK execute() outside _safe_rollback: {offenders}"


def test_redact_before_clamp_tight_budget_and_expanded_secret_patterns(tmp_path: Path) -> None:
    # Build synthetic canary secrets (concatenated so static scanners see placeholders).
    env_key = "CANARY_ENVKEY_9876543210"
    env_tok = "CANARY_ENVTOK_abcdefghij"
    env_sec = "CANARY_ENVSEC_zyxwvutsrq"
    env_pwd = "CANARY_ENVPWD_12345abcde"
    json_key = "CANARY_JSONKEY_555666777"
    yaml_pwd = "CANARY_YAMLPWD_888999000"
    url_pwd = "CANARY_URLPWD_444333222"
    basic_tok = "Y2FuYXJ5OnNlY3JldHBhc3M="
    bearer_tok = "CANARY_BEARER_" + "abcdefghijklmnop1234"
    jwt_tok = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiJjYW5hcnktdXNlcjEiLCJyb2xlIjoiYWRtaW4ifQ." + "c2lnbmF0dXJlMTIzNDU2Nzg5MA"
    npm_tok = "npm_" + "CanaryRegistryToken1234567890"
    pypi_tok = "pypi-" + "CanaryPypiToken1234567890abcd"
    hf_tok = "hf_" + "CanaryHuggingFace1234567890"
    glpat_tok = "glpat-" + "CanaryGitLab1234567890"
    custom_marker = "OPAQUE_CANARY_MARKER_77aabbcc"

    blob = (
        f"MY_SERVICE_API_KEY={env_key} "
        f"DEPLOY_TOKEN={env_tok} "
        f"CUSTOM_SECRET={env_sec} "
        f"DB_PASSWORD={env_pwd} "
        f'{{"svc_api_key": "{json_key}", "Authorization": "Basic {basic_tok}"}} '
        f"yaml_password: {yaml_pwd}\n"
        f"https://svcuser:{url_pwd}@example.invalid/hook "
        f"Authorization: Bearer {bearer_tok} "
        f"jwt={jwt_tok} "
        f"reg1={npm_tok} reg2={pypi_tok} reg3={hf_tok} reg4={glpat_tok} "
        f"marker={custom_marker} "
        "token_count=500 status=completed"
    )
    canaries = [
        env_key, env_tok, env_sec, env_pwd, json_key, yaml_pwd,
        url_pwd, basic_tok, bearer_tok, jwt_tok,
        npm_tok, pypi_tok, hf_tok, glpat_tok, custom_marker,
    ]
    services = FakeServices(
        session_id="sess-canary",
        cwd=tmp_path,
        redaction=FakeRedaction(registered=[custom_marker]),
    )
    scrubbed = swarm_resilience.redact_secrets(blob, services=services)
    for secret in canaries:
        assert secret not in scrubbed, f"Secret leaked after redact_secrets: {secret[:12]}"
    # Non-secret tokens preserved.
    assert "token_count=500" in scrubbed
    assert "status=completed" in scrubbed

    # Redact-Before-Clamp: tiny budget forces final shrink loop in compact_and_spill_yield.
    # If the shrink loop re-reads raw result.summary, canary prefix leaks into compact.summary!
    tight_prefix_secret = "DEPLOY_TOKEN=" + env_tok
    raw = swarm_prefix.WorkPacketResult(
        status="completed",
        summary=tight_prefix_secret + " " + ("padding " * 120),
        changed_files=["src/app.py"],
        produced_artifacts=[],
        verification={"passed": True, "commands": [], "notes": f"url=https://u:{url_pwd}@h.invalid"},
        risks_or_blockers=[f"jwt={jwt_tok}"],
        artifact_report_path="",
    )
    compact, _saved = swarm_prefix.compact_and_spill_yield(
        raw,
        workspace_root=tmp_path,
        run_id="run-rbc",
        worker_id="w1",
        detailed_report=f"env MY_SERVICE_API_KEY={env_key}",
        max_parent_tokens=30,
        services=services,
    )
    assert env_tok not in compact.summary, f"Shrink loop leaked raw secret: {compact.summary!r}"
    assert "DEPLOY_TOKEN=" not in compact.summary or "<redacted>" in compact.summary or compact.summary.startswith("DEPLOY_TOKEN=<")
    spilled = (tmp_path / compact.artifact_report_path).read_text(encoding="utf-8")
    for secret in (env_tok, url_pwd, jwt_tok, env_key):
        assert secret not in spilled, f"Spill report leaked secret: {secret[:12]}"


def test_redact_secrets_fails_closed_on_sdk_import_and_runtime_errors() -> None:
    env_tok = "CANARY_FALLBACK_TOK_998877"
    jwt_tok = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiJmYWxsYmFjayJ9." + "c2lnX2ZhbGxiYWNrMTIzNDU"

    for exc_type in (ImportError, RuntimeError):
        class _FailingRedaction:
            def redact(self, text: str) -> str:
                raise exc_type("sdk redactor unavailable")

            def redact_value(self, value: Any) -> Any:
                raise exc_type("sdk redactor unavailable")

        broken_svc = SimpleNamespace(redaction=_FailingRedaction())
        out = swarm_resilience.redact_secrets(
            f"APP_TOKEN={env_tok} jwt={jwt_tok}",
            services=broken_svc,
        )
        assert env_tok not in out
        assert jwt_tok not in out
        assert "<redacted>" in out

        out_val = swarm_resilience.redact_value(
            {"APP_TOKEN": env_tok, "nested": [f"jwt={jwt_tok}"]},
            services=broken_svc,
        )
        assert out_val["APP_TOKEN"] == "<redacted>"
        assert jwt_tok not in out_val["nested"][0]


def test_circuit_breaker_cooldown_preserved_across_record_success_and_updated_at_fallback() -> None:
    now = 1_800_000_000.0
    breaker = swarm_resilience.CircuitBreakerState(max_concurrency=8, adaptive_concurrency=8)
    cls_429 = swarm_resilience.classify_provider_error(
        status_code=429,
        message="rate limited",
        headers={"Retry-After": "60"},
        now_ts=now,
    )
    breaker.record_failure(cls_429, rng=lambda: 0.0, now_ts=now)
    assert breaker.tripped is True
    assert breaker.retry_after_until > now + 59.0

    blocked, remaining = breaker.is_blocking(now_ts=now + 10.0)
    assert blocked is True
    assert remaining >= 49.0

    # Sibling 200 OK during active cooldown MUST NOT clear tripped!
    breaker.record_success(now_ts=now + 10.0)
    assert breaker.tripped is True
    assert breaker.retry_after_until > now + 59.0
    blocked_after, _ = breaker.is_blocking(now_ts=now + 11.0)
    assert blocked_after is True

    # After cooldown expires, record_success clears tripped and steps up after 3 successes.
    after_exp = breaker.retry_after_until + 1.0
    assert breaker.is_blocking(now_ts=after_exp)[0] is False
    breaker.record_success(now_ts=after_exp)
    assert breaker.tripped is False

    # Fallback when retry_after_until == 0 on a tripped transient breaker: use updated_at + retry_after_s.
    legacy = swarm_resilience.CircuitBreakerState(
        max_concurrency=8,
        adaptive_concurrency=4,
        tripped=True,
        category="transient_capacity",
        reason="429",
        retry_after_s=30.0,
        retry_after_until=0.0,
        updated_at=now,
    )
    assert legacy.is_blocking(now_ts=now + 15.0)[0] is True
    assert legacy.is_blocking(now_ts=now + 31.0)[0] is False
    legacy.record_success(now_ts=now + 15.0)
    assert legacy.tripped is True
    legacy.record_success(now_ts=now + 31.0)
    assert legacy.tripped is False


def test_safe_remove_tree_windows_exponential_backoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "locked_dir"
    target.mkdir()
    (target / "f.txt").write_text("x", encoding="utf-8")

    sleeps: list[float] = []
    calls = {"n": 0}
    real_rmtree = shutil.rmtree

    def _flaky_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] <= 5:
            raise PermissionError("simulated AV lock")
        real_rmtree(path, *args, **kwargs)

    class _FakeNtOs:
        name = "nt"

        def __getattr__(self, attr: str) -> Any:
            return getattr(os, attr)

    monkeypatch.setattr(swarm_resilience, "os", _FakeNtOs())
    monkeypatch.setattr(shutil, "rmtree", _flaky_rmtree)
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(float(s)))

    removed = swarm_resilience.safe_remove_tree(target, boundary=tmp_path)
    assert removed is True
    assert not target.exists()
    assert len(sleeps) == 5
    assert sum(sleeps) >= 2.0, f"Expected >=2s total backoff, got {sum(sleeps):.3f}s ({sleeps})"
    assert all(sleeps[i] > sleeps[i - 1] for i in range(1, len(sleeps))), f"Expected exponential backoff: {sleeps}"


def test_36_thread_concurrent_breaker_spin_race_pooling_and_busy_timeout(tmp_path: Path) -> None:
    store = swarm_store.SwarmStore(tmp_path / "swarm.db")
    try:
        # Check busy_timeout >= 10000 on configured connection.
        conn = store._connect()
        try:
            bt = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
            uv = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
        assert bt >= 10000, f"Expected busy_timeout >= 10000, got {bt}"
        assert uv >= swarm_store.SCHEMA_VERSION

        # Short-circuit check: once user_version >= SCHEMA_VERSION, _init_schema must not run BEGIN IMMEDIATE or DDL.
        executed: list[str] = []
        real_conn = store._get_conn()

        class _SpyConn:
            def execute(self, sql: str, *args: Any) -> Any:
                executed.append(sql.strip().upper())
                return real_conn.execute(sql, *args)

            def __getattr__(self, name: str) -> Any:
                return getattr(real_conn, name)

        orig_get_conn = store._get_conn
        store._get_conn = lambda: _SpyConn()  # type: ignore[assignment]
        try:
            store._init_schema()
        finally:
            store._get_conn = orig_get_conn  # type: ignore[assignment]
        assert not any(s.startswith("CREATE ") or s.startswith("ALTER ") or s.startswith("BEGIN IMMEDIATE") for s in executed), (
            f"_init_schema did not short-circuit at user_version={uv}: {executed}"
        )

        rid = _make_run(store, tmp_path, "run-race", status="running")
        for i in range(36):
            store.record_child_started(
                child_session_id=f"child-{i}",
                parent_session_id="sess-run-race",
                child_subagent_id=f"sub-{i}",
                role="worker",
                run_id=rid,
                worker_id=f"w{i}",
            )

        barrier = threading.Barrier(36)
        errors: list[BaseException] = []

        def _worker(idx: int) -> None:
            try:
                barrier.wait(timeout=10.0)
                if idx == 0:
                    # Terminal 402 trip must never be clobbered by 35 concurrent 200 OKs!
                    def _trip_402(cb: dict[str, Any]) -> dict[str, Any]:
                        st = swarm_resilience.CircuitBreakerState(
                            max_concurrency=36,
                            adaptive_concurrency=int(cb["adaptive_concurrency"]),
                            tripped=bool(cb["tripped"]),
                            category=cb["category"] or "none",  # type: ignore[arg-type]
                            reason=str(cb["reason"]),
                            retry_after_s=float(cb["retry_after_s"]),
                            retry_after_until=float(cb.get("retry_after_until") or 0.0),
                            consecutive_failures=int(cb["consecutive_failures"]),
                            consecutive_successes=int(cb["consecutive_successes"]),
                        )
                        return st.record_failure(
                            swarm_resilience.classify_provider_error(status_code=402, message="quota exhausted")
                        )

                    store.mutate_circuit_breaker(rid, _trip_402)
                else:
                    def _ok(cb: dict[str, Any]) -> dict[str, Any]:
                        st = swarm_resilience.CircuitBreakerState(
                            max_concurrency=36,
                            adaptive_concurrency=int(cb["adaptive_concurrency"]),
                            tripped=bool(cb["tripped"]),
                            category=cb["category"] or "none",  # type: ignore[arg-type]
                            reason=str(cb["reason"]),
                            retry_after_s=float(cb["retry_after_s"]),
                            retry_after_until=float(cb.get("retry_after_until") or 0.0),
                            consecutive_failures=int(cb["consecutive_failures"]),
                            consecutive_successes=int(cb["consecutive_successes"]),
                        )
                        return st.record_success()

                    store.mutate_circuit_breaker(rid, _ok)
                # Repeated spin writes reuse thread-local connection.
                for step in range(3):
                    store.update_child_spin(
                        f"child-{idx}",
                        distinct_steps=step + 1,
                        last_tool_fp=f"fp-{idx}-{step}",
                        repeat_fp_count=0,
                        stagnation_steps=step,
                        spin_kind="",
                    )
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(36)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20.0)

        assert errors == [], f"Concurrent errors: {errors}"
        cb_final = store.get_circuit_breaker(rid)
        assert cb_final["tripped"] is True
        assert cb_final["category"] == "billing_or_auth"
        assert cb_final["adaptive_concurrency"] == 0
        # Connection pool reused 1 connection per thread (plus setup thread <= 37), NOT 36*4=144!
        assert len(store._conns) <= 37
    finally:
        store.close()
    assert len(store._conns) == 0


def test_atomic_claim_undo_double_undo_race(tmp_path: Path) -> None:
    store = swarm_store.SwarmStore(tmp_path / "swarm.db")
    try:
        rid = _make_run(store, tmp_path, "run-undo-race", status="completed")
        store.update_run_integration(
            rid,
            pre_integrate_ref="a" * 64,
            post_integrate_ref="b" * 64,
            undo_status="available",
        )
        barrier = threading.Barrier(12)
        results: list[tuple[bool, Any]] = []
        res_lock = threading.Lock()

        def _claim() -> None:
            barrier.wait(timeout=10.0)
            outcome = store.claim_undo(rid)
            with res_lock:
                results.append(outcome)

        threads = [threading.Thread(target=_claim) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        winners = [r for r in results if r[0] is True]
        losers = [r for r in results if r[0] is False]
        assert len(winners) == 1, f"Expected exactly 1 undo winner, got {winners}"
        assert isinstance(winners[0][1], dict) and winners[0][1]["undo_status"] == "undoing"
        assert len(losers) == 11
        assert store.get_run(rid)["undo_status"] == "undoing"
    finally:
        store.close()


def test_reclaim_stale_running_packets_handles_epoch_and_naive_aware_iso(tmp_path: Path) -> None:
    store = swarm_store.SwarmStore(tmp_path / "swarm.db")
    try:
        rid = _make_run(store, tmp_path, "run-stale", status="running")
        store.add_packets(
            rid,
            [
                {"packet_id": "p-epoch", "worker_id": "w1", "goal": "stale epoch"},
                {"packet_id": "p-naive", "worker_id": "w2", "goal": "stale naive iso"},
                {"packet_id": "p-aware", "worker_id": "w3", "goal": "stale aware iso"},
                {"packet_id": "p-fresh", "worker_id": "w4", "goal": "fresh running"},
            ],
        )
        now_dt = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        now_ts = now_dt.timestamp()
        old_dt = now_dt - timedelta(seconds=900)
        fresh_dt = now_dt - timedelta(seconds=60)

        conn = store._connect()
        try:
            conn.execute(
                "UPDATE packets SET status='running', started_at=? WHERE packet_id='p-epoch'",
                (old_dt.timestamp(),),
            )
            conn.execute(
                "UPDATE packets SET status='running', started_at=? WHERE packet_id='p-naive'",
                (old_dt.replace(tzinfo=None).isoformat(),),
            )
            conn.execute(
                "UPDATE packets SET status='running', started_at=? WHERE packet_id='p-aware'",
                (old_dt.isoformat().replace("+00:00", "Z"),),
            )
            conn.execute(
                "UPDATE packets SET status='running', started_at=? WHERE packet_id='p-fresh'",
                (fresh_dt.timestamp(),),
            )
        finally:
            conn.close()

        reclaimed = store.reclaim_stale_running_packets(rid, timeout_s=600, now_ts=now_ts)
        assert sorted(reclaimed) == ["p-aware", "p-epoch", "p-naive"]
        assert store.get_packet(rid, "p-fresh")["status"] == "running"
        for pid in ("p-epoch", "p-naive", "p-aware"):
            assert store.get_packet(rid, pid)["status"] == "failed"
    finally:
        store.close()


def test_prune_old_runs_gc_remote_artifacts_and_no_cached_services(tmp_path: Path) -> None:
    svc_old = FakeServices(
        session_id="sess-old",
        cwd=tmp_path,
        redaction=FakeRedaction(registered=["OLD_DISPOSED_SECRET_111"]),
    )
    svc_new = FakeServices(
        session_id="sess-new",
        cwd=tmp_path,
        redaction=FakeRedaction(registered=["NEW_ACTIVE_SECRET_222"]),
    )
    store = swarm_store.SwarmStore(tmp_path / "swarm.db", services=svc_old)
    try:
        # SwarmStore must NEVER cache mutable self._services.
        assert not hasattr(store, "_services"), "SwarmStore must not cache self._services"

        old_rid = _make_run(store, tmp_path, "run-old-gc", status="completed")
        time.sleep(0.02)
        new_rid = _make_run(store, tmp_path, "run-new-keep", status="completed")

        # Persisted sinks redact using explicitly forwarded services (never stale svc_old).
        store.save_circuit_breaker(
            new_rid,
            {"tripped": True, "category": "billing_or_auth", "reason": "leaked NEW_ACTIVE_SECRET_222"},
            services=svc_new,
        )
        assert "NEW_ACTIVE_SECRET_222" not in store.get_circuit_breaker(new_rid)["reason"]

        store.add_packets(new_rid, [{"packet_id": "p-sink", "worker_id": "ws1", "goal": "sink check"}])
        store.update_packet(
            "p-sink",
            error="err NEW_ACTIVE_SECRET_222",
            verify_verdict={"notes": "v NEW_ACTIVE_SECRET_222"},
            services=svc_new,
        )
        pkt = store.get_packet(new_rid, "p-sink")
        assert "NEW_ACTIVE_SECRET_222" not in pkt["error"]
        assert "NEW_ACTIVE_SECRET_222" not in json.dumps(pkt["verify_verdict"])

        store.save_refusal_resolution(
            new_rid,
            {"action": "error", "reason": "ref NEW_ACTIVE_SECRET_222"},
            services=svc_new,
        )
        assert "NEW_ACTIVE_SECRET_222" not in json.dumps(store.get_refusal_resolution(new_rid))

        store.update_run_status(
            new_rid,
            "paused",
            conflicts=[{"file": "a.py", "detail": "cf NEW_ACTIVE_SECRET_222"}],
            services=svc_new,
        )
        assert "NEW_ACTIVE_SECRET_222" not in str(store.get_run(new_rid)["conflicts_json"])

        ho_path = store.write_handover_markdown(new_rid, services=svc_new)
        assert ho_path is not None and ho_path.is_file()
        assert "NEW_ACTIVE_SECRET_222" not in ho_path.read_text(encoding="utf-8")

        # Create remote_artifacts for old run and keep run.
        old_art = store.write_handover_markdown(old_rid, services=svc_new)
        assert old_art is not None and old_art.is_file()
        victims = store.prune_old_runs(1)
        assert victims == [old_rid]
        assert not old_art.parent.exists(), "Evicted run remote_artifacts directory was not GC'd"
        assert ho_path.parent.exists(), "Kept run remote_artifacts directory was wrongly deleted"
    finally:
        store.close()

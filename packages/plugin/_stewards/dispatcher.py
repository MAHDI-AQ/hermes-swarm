"""Wave 28.16 — Steward Guild dispatcher: wake only the Steward whose delta fired.

``dispatch`` is invoked **after** ``scope_close`` (off the critical path:
``critical_path_wait_ms == 0`` by construction). It evaluates the delta
triggers in :func:`evaluate_triggers`:

* ``@kaizen`` — wasted turns / conflicts / spins / retries
* ``@cartographer`` — structural diff or undocumented repo/SSH traps
* ``@coach`` — Attempt-1 fail → Attempt-2/human fix delta
* ``@calibrator`` — Judge-vs-Human disagreement (undo after PASS / overruled flaky FAIL)
* ``@alchemist`` — every 5 closed runs or an idle sweep

A clean one-try run fires **zero** triggers: no handler runs, no ``ctx.llm``
call is made, no file is touched and ``tokens == 0``. Every fired Steward's
proposal then passes ``@warden`` (:func:`warden.review`) and, when allowed, the
3-run canary ledger (:mod:`canary_ledger`) according to ``rsi_mode``.

The optional ``ctx`` may provide ``register_idle_task(name, fn)``; passing
``defer=True`` hands the work to that idle queue instead of running inline.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from . import alchemist, calibrator, canary_ledger, cartographer, coach, kaizen, warden
except ImportError:  # pragma: no cover - flat fallback
    import alchemist  # type: ignore
    import calibrator  # type: ignore
    import canary_ledger  # type: ignore
    import cartographer  # type: ignore
    import coach  # type: ignore
    import kaizen  # type: ignore
    import warden  # type: ignore

STEWARD_HANDLERS = {
    "kaizen": kaizen.run,
    "cartographer": cartographer.run,
    "coach": coach.run,
    "calibrator": calibrator.run,
    "alchemist": alchemist.run,
}

STEWARD_TRIGGER_NAMES: dict[str, tuple[str, ...]] = {
    "kaizen": ("wasted_turns", "conflicts", "spins", "retries"),
    "cartographer": ("structural_diff", "undocumented_traps"),
    "coach": ("fail_fix_delta", "attempt1_failed_attempt2_fixed"),
    "calibrator": ("judge_human_disagreement", "undo_after_pass", "human_overruled_flaky_fail"),
    "alchemist": ("closed_runs_5", "idle_sweep"),
    "warden": ("proposal_review",),
}

_CLEAN_STATUSES = frozenset({"done", "passed", "success", "verified", "skipped", "cancelled"})
_FAIL_STATUSES = frozenset({"failed", "error", "blocked", "rejected", "stalled", "regressed"})


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _truthy(value: Any) -> bool:
    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, (list, tuple, set, str)):
        return bool(value)
    return bool(value)


def _steps(event: Mapping[str, Any]) -> list[Any]:
    for key in ("steps", "prior_steps", "step_summaries"):
        val = event.get(key)
        if isinstance(val, (list, tuple)):
            return list(val)
    return []


def _step_count(event: Mapping[str, Any], statuses: frozenset[str]) -> int:
    count = 0
    for step in _steps(event):
        status = ""
        if isinstance(step, Mapping):
            status = str(step.get("status") or "").strip().lower()
        else:
            status = str(getattr(step, "status", "") or "").strip().lower()
        if status in statuses:
            count += 1
    return count


def evaluate_triggers(event: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Return the delta triggers that fired for *event* (``[]`` on a clean run)."""
    ev = event if isinstance(event, Mapping) else {}
    triggers: list[dict[str, Any]] = []

    # @kaizen — waste / conflict / spin / retry.
    wasted = _int(ev.get("wasted_turns"))
    conflicts = _int(ev.get("conflicts")) + _int(ev.get("claim_conflicts"))
    spins = _int(ev.get("spins"))
    retries = _int(ev.get("retries"))
    failed_steps = _step_count(ev, _FAIL_STATUSES)
    failed_attempts = _int(ev.get("failed_attempts")) + _int(ev.get("failed_steps"))
    kaizen_signals: list[str] = []
    if wasted:
        kaizen_signals.append(f"wasted_turns={wasted}")
    if conflicts:
        kaizen_signals.append(f"conflicts={conflicts}")
    if spins:
        kaizen_signals.append(f"spins={spins}")
    if retries:
        kaizen_signals.append(f"retries={retries}")
    if failed_steps:
        kaizen_signals.append(f"failed_steps={failed_steps}")
    if failed_attempts:
        kaizen_signals.append(f"failed_attempts={failed_attempts}")
    if ev.get("kaizen") is True:
        kaizen_signals.append("explicit_kaizen")
    if kaizen_signals:
        triggers.append({"steward": "kaizen", "trigger": "waste_conflict_spin", "reason": ",".join(kaizen_signals)})

    # @cartographer — structural diff or undocumented trap.
    carto_signals: list[str] = []
    for key in ("structural_diff", "changed_paths", "files_changed", "file_changes", "undocumented_traps", "landmines", "ssh_traps", "domain_facts"):
        val = ev.get(key)
        if _truthy(val):
            carto_signals.append(key)
    if ev.get("cartographer") is True:
        carto_signals.append("explicit_cartographer")
    if carto_signals:
        triggers.append({"steward": "cartographer", "trigger": "structural_diff_or_trap", "reason": ",".join(carto_signals)})

    # @coach — Attempt-1 fail -> Attempt-2/human fix delta.
    coach_signals: list[str] = []
    if _truthy(ev.get("fail_fix_delta")):
        coach_signals.append("fail_fix_delta")
    if ev.get("attempt1_failed") and (ev.get("attempt2_fixed") or ev.get("human_edit_fix") or ev.get("attempt2_fix") or ev.get("fix")):
        coach_signals.append("attempt1_failed_attempt2_fixed")
    a1, a2 = ev.get("attempt1", ev.get("attempt_1")), ev.get("attempt2", ev.get("attempt_2"))
    if isinstance(a1, Mapping) and isinstance(a2, Mapping):
        status1 = str(a1.get("status") or "").strip().lower()
        if status1 in _FAIL_STATUSES and str(a2.get("status") or "").strip().lower() not in _FAIL_STATUSES:
            coach_signals.append("attempt_status_delta")
    if ev.get("coach") is True:
        coach_signals.append("explicit_coach")
    if coach_signals:
        triggers.append({"steward": "coach", "trigger": "fail_fix_delta", "reason": ",".join(coach_signals)})

    # @calibrator — Judge-vs-Human disagreement.
    disagreement = calibrator.detect_disagreement(ev)
    if disagreement or ev.get("calibrator") is True:
        reason = str((disagreement or {}).get("kind") or "explicit_calibrator")
        triggers.append({"steward": "calibrator", "trigger": "judge_human_disagreement", "reason": reason})

    # @alchemist — every 5 closed runs or an idle sweep.
    closed_runs = ev.get("closed_runs")
    if isinstance(closed_runs, (list, tuple)):
        closed_count = len(closed_runs)
    else:
        closed_count = _int(closed_runs)
    idle_sweep = bool(ev.get("idle_sweep"))
    if alchemist.should_sweep(closed_count, idle_sweep=idle_sweep) or ev.get("alchemist") is True:
        reason = "idle_sweep" if idle_sweep else f"closed_runs={closed_count}"
        triggers.append({"steward": "alchemist", "trigger": "closed_runs_5_or_idle_sweep", "reason": reason})
    return triggers


def _resolve_root(event: Mapping[str, Any], project_root: Any) -> str:
    raw = project_root or event.get("project_root") or event.get("root") or ""
    if not raw:
        return ""
    return str(Path(os.fspath(raw)).expanduser().resolve())


def _task_error(error: str) -> dict[str, Any]:
    return {"error": f"idle_task_failed:{error}"}


def _register_idle(ctx: Any, task: Any) -> bool:
    fn = getattr(ctx, "register_idle_task", None)
    if not callable(fn):
        return False
    try:
        fn("hermes-swarm-stewards", task)
        return True
    except TypeError:
        try:
            fn(task)
            return True
        except Exception:
            return False
    except Exception:
        return False


def dispatch(
    ctx: Any = None,
    event: Mapping[str, Any] | None = None,
    *,
    project_root: Any = None,
    conn: Any = None,
    config: Mapping[str, Any] | None = None,
    mode: Any = None,
    share: Any = None,
    defer: bool = False,
    now: Any = None,
) -> dict[str, Any]:
    """Evaluate triggers and run/gate/apply Steward proposals off the critical path.

    ``critical_path_wait_ms`` is always ``0``. A clean run returns
    ``woke == []`` and ``tokens == 0`` without invoking any handler or LLM.
    """
    ev = dict(event) if isinstance(event, Mapping) else {}
    root = _resolve_root(ev, project_root)
    ev.setdefault("project_root", root)
    resolved_mode = warden.resolve_rsi_mode(mode, config=config)
    resolved_share = warden.resolve_rsi_max_budget_share(share, config=config)
    triggers = evaluate_triggers(ev)
    base_report: dict[str, Any] = {
        "ok": True,
        "scope_id": str(ev.get("scope_id") or ""),
        "mode": resolved_mode,
        "budget_share": resolved_share,
        "triggers": triggers,
        "woke": [],
        "tokens": 0,
        "llm_calls": 0,
        "critical_path_wait_ms": 0,
        "proposals": [],
        "applied": [],
        "rejected": [],
        "pending": [],
        "mutations": [],
        "results": {},
        "skipped_reason": "",
        "reason": "",
        "registered_idle_task": False,
    }
    if not triggers:
        base_report["reason"] = "clean_run_no_trigger"
        return base_report

    if resolved_mode == "off":
        base_report["skipped_reason"] = "rsi_mode_off"
        base_report["reason"] = "rsi_off"
        return base_report
    if resolved_share <= 0:
        base_report["skipped_reason"] = "rsi_budget_off"
        base_report["reason"] = "rsi_budget_off"
        return base_report

    budget = warden.check_budget(
        rsi_spent_usd=ev.get("rsi_spent_usd", 0.0),
        total_spent_usd=ev.get("total_spent_usd", 0.0),
        total_budget_usd=ev.get("total_budget_usd"),
        projected_cost_usd=ev.get("projected_cost_usd", 0.0),
        share=resolved_share,
    )
    base_report["budget"] = budget
    if not budget.get("allowed"):
        base_report["skipped_reason"] = str(budget.get("reason") or "budget_denied")
        base_report["reason"] = "budget_denied"
        return base_report

    if defer and ctx is not None and callable(getattr(ctx, "register_idle_task", None)):
        task = lambda: _dispatch_now(ctx, ev, root, conn, config, resolved_mode, resolved_share, budget, triggers, now)  # noqa: E731
        registered = _register_idle(ctx, task)
        base_report["registered_idle_task"] = registered
        base_report["reason"] = "scheduled_idle_task" if registered else "idle_register_failed"
        return base_report

    return _dispatch_now(ctx, ev, root, conn, config, resolved_mode, resolved_share, budget, triggers, now)


def _dispatch_now(
    ctx: Any,
    ev: dict[str, Any],
    root: str,
    conn: Any,
    config: Mapping[str, Any] | None,
    resolved_mode: str,
    resolved_share: float,
    budget: Mapping[str, Any],
    triggers: list[dict[str, Any]],
    now: Any,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "ok": True,
        "scope_id": str(ev.get("scope_id") or ""),
        "mode": resolved_mode,
        "budget_share": resolved_share,
        "budget": dict(budget),
        "triggers": triggers,
        "woke": [],
        "tokens": 0,
        "llm_calls": 0,
        "critical_path_wait_ms": 0,
        "proposals": [],
        "applied": [],
        "rejected": [],
        "pending": [],
        "mutations": [],
        "results": {},
        "skipped_reason": "",
        "reason": "completed",
        "registered_idle_task": False,
    }
    effective_conn = conn if conn is not None else ev.get("conn")
    scope_id = str(ev.get("scope_id") or "")
    for trig in triggers:
        steward = str(trig.get("steward") or "")
        handler = STEWARD_HANDLERS.get(steward)
        if handler is None:
            continue
        report["woke"].append(steward)
        try:
            result = handler(ev, root, ctx=ctx, config=config)
        except Exception as exc:  # pragma: no cover - handler fail-safe
            result = {"ok": False, "steward": steward, "error": str(exc), "proposals": []}
        if not isinstance(result, Mapping):
            result = {"ok": False, "steward": steward, "error": "handler_returned_non_mapping", "proposals": []}
        report["results"][steward] = dict(result)
        proposals = result.get("proposals")
        if not isinstance(proposals, (list, tuple)):
            proposals = [result.get("proposal")] if result.get("proposal") else []
        proposals = [p for p in proposals if isinstance(p, Mapping)]
        if not proposals and result.get("blocked"):
            raw_reasons = result.get("reasons")
            if isinstance(raw_reasons, (list, tuple)):
                blocked_reasons = [str(r) for r in raw_reasons] or ["blocked"]
            elif raw_reasons:
                blocked_reasons = [str(raw_reasons)]
            else:
                blocked_reasons = ["blocked"]
            blocked_prop = result.get("blocked_proposal")
            report["rejected"].append(
                {
                    "steward": steward,
                    "target_path": str(blocked_prop.get("target_path") or "") if isinstance(blocked_prop, Mapping) else "",
                    "reasons": blocked_reasons,
                    "stage": "steward_local_block",
                }
            )
            continue
        for proposal in proposals:
            report["proposals"].append(dict(proposal))
            gate = warden.review(
                proposal,
                project_root=root,
                config=config,
                mode=resolved_mode,
                share=resolved_share,
                rsi_spent_usd=ev.get("rsi_spent_usd", 0.0),
                total_spent_usd=ev.get("total_spent_usd", 0.0),
                total_budget_usd=ev.get("total_budget_usd"),
                projected_cost_usd=0.0,
            )
            if not gate.get("allowed"):
                entry = {
                    "steward": steward,
                    "target_path": proposal.get("target_path", ""),
                    "reasons": list(gate.get("reasons") or []),
                }
                report["rejected"].append(entry)
                if effective_conn is not None:
                    canary_ledger.record_rejected(
                        effective_conn,
                        project_root=root,
                        scope_id=scope_id,
                        steward=steward,
                        target_path=str(proposal.get("target_path") or ""),
                        proposal=proposal,
                        reason=";".join(entry["reasons"]),
                        mode=resolved_mode,
                        now=now,
                    )
                continue
            canon = gate.get("proposal") or proposal
            if resolved_mode == "off":
                continue
            if effective_conn is None or not root:
                report["pending"].append(
                    {
                        "steward": steward,
                        "target_path": canon.get("target_path", ""),
                        "gate": gate,
                        "proposal": canon,
                        "reason": "no_connection_or_project_root",
                    }
                )
                continue
            if resolved_mode == "propose_only":
                ledger_res = canary_ledger.record_proposal(
                    effective_conn,
                    project_root=root,
                    scope_id=scope_id,
                    steward=steward,
                    target_path=str(canon.get("target_path") or ""),
                    content=str(canon.get("content") or ""),
                    proposal=canon,
                    baseline_metrics=dict(canon.get("baseline_metrics") or {}),
                    signature_hash=gate.get("signature_hash", ""),
                    meta={"trigger": trig.get("trigger"), "reason": trig.get("reason")},
                    now=now,
                )
                report["applied"].append(
                    {
                        "steward": steward,
                        "target_path": canon.get("target_path", ""),
                        "status": "proposed",
                        "gate": gate,
                        "ledger": ledger_res,
                    }
                )
                if ledger_res.get("mutation_id"):
                    report["mutations"].append(int(ledger_res["mutation_id"]))
            else:
                ledger_res = canary_ledger.begin_canary(
                    effective_conn,
                    root,
                    scope_id=scope_id,
                    steward=steward,
                    target_path=str(canon.get("target_path") or ""),
                    content=str(canon.get("content") or ""),
                    mode="canary_auto",
                    baseline_metrics=dict(canon.get("baseline_metrics") or {}),
                    signature_hash=gate.get("signature_hash", ""),
                    proposal=canon,
                    meta={"trigger": trig.get("trigger"), "reason": trig.get("reason")},
                    now=now,
                )
                report["applied"].append(
                    {
                        "steward": steward,
                        "target_path": canon.get("target_path", ""),
                        "status": ledger_res.get("status", "rejected"),
                        "gate": gate,
                        "ledger": ledger_res,
                    }
                )
                if ledger_res.get("mutation_id"):
                    report["mutations"].append(int(ledger_res["mutation_id"]))
    return report


dispatch_scope_close = dispatch
dispatch_after_close = dispatch


def schedule_idle_task(ctx: Any, event: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    """Convenience wrapper: register the dispatch as a ``ctx.register_idle_task`` job."""
    kwargs["defer"] = True
    return dispatch(ctx, event, **kwargs)

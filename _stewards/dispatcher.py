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

import json
import os
import re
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

_CLEAN_STATUSES = frozenset({"done", "passed", "success", "verified"})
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


_CONFLICT_ACTIONS = frozenset({"conflict", "denied", "rejected", "collision", "contended", "steal"})
_DELTA_ARTIFACT_TYPES = frozenset({"delta", "diff", "patch", "file_change", "changes", "structural_diff"})
_TOOL_EVENT_TYPES: tuple[str, ...] = (
    "span.tool_execution",
    "middleware.tool_execution",
    "tool_call",
    "tool",
    "post_tool",
)
_UNDO_EVENT_TYPES: tuple[str, ...] = (
    "scope.undo",
    "swarm_undo",
    "scope_undo",
    "undo",
    "worktree_undo",
    "git_undo",
)
_VERDICT_MSG_KINDS: tuple[str, ...] = ("verdict", "verdict_pass", "verdict_fail", "pass", "fail")
_COACH_FAIL_ART_TYPES: tuple[str, ...] = ("verdict", "evidence", "error", "failure", "verdict_fail", "test_failure")
_DIFF_FILE_RE = re.compile(r"^\+\+\+\s+b/(.+)$", re.MULTILINE)
_LEADING_VERDICT_RE = re.compile(r"^\s*(?:VERDICT\s*[:=]\s*)?(PASS|FAIL)\b", re.IGNORECASE)


def _extract_canonical_verdict(kind: Any, body: Any, meta_raw: Any = None) -> str:
    """Return canonical ``'PASS' | 'FAIL' | ''`` from a verdict message (EL-12 exact enum)."""
    k = str(kind or "").strip().lower()
    if k in ("verdict_pass", "pass"):
        return "PASS"
    if k in ("verdict_fail", "fail"):
        return "FAIL"
    meta = _safe_json_loads(meta_raw, {})
    if isinstance(meta, dict):
        for key in ("verdict", "outcome", "status"):
            val = str(meta.get(key) or "").strip().upper()
            if val in ("PASS", "FAIL"):
                return val
    body_s = str(body or "").strip()
    if body_s.startswith("{"):
        parsed = _safe_json_loads(body_s, {})
        if isinstance(parsed, dict):
            for key in ("verdict", "outcome", "status"):
                val = str(parsed.get(key) or "").strip().upper()
                if val in ("PASS", "FAIL"):
                    return val
    m = _LEADING_VERDICT_RE.match(body_s)
    if m:
        return str(m.group(1)).upper()
    return ""


def _is_failure_artifact(art_type: Any, body: Any, meta_raw: Any) -> bool:
    """True when an artifact row represents a real test/verdict failure."""
    at = str(art_type or "").strip().lower()
    if at in ("error", "failure", "verdict_fail", "test_failure"):
        return True
    meta = _safe_json_loads(meta_raw, {})
    if isinstance(meta, dict):
        if meta.get("valid") is False:
            return True
        verdict = str(meta.get("verdict") or meta.get("outcome") or "").strip().upper()
        if verdict == "FAIL":
            return True
        for rc_key in ("rc", "returncode", "exit_code"):
            if rc_key in meta and meta[rc_key] is not None:
                try:
                    if int(meta[rc_key]) != 0:
                        return True
                except (TypeError, ValueError):
                    pass
    if at == "verdict" and _extract_canonical_verdict("verdict", body, meta_raw) == "FAIL":
        return True
    return False


def _extract_tool_name_from_event(payload_raw: Any) -> str:
    """Extract tool name from ``events.payload_json`` across span/middleware/legacy schemas."""
    payload = _safe_json_loads(payload_raw, {})
    if not isinstance(payload, dict):
        return ""
    for key in ("tool", "tool_name", "name", "tool_label", "subject"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    return ""


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not raw or not isinstance(raw, str):
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, ValueError):
        return default


def _extract_paths_from_artifact(row: Mapping[str, Any]) -> list[str]:
    paths: list[str] = []
    meta = _safe_json_loads(row.get("meta_json"), {})
    for key in ("changed_paths", "files_changed", "files", "paths"):
        val = meta.get(key)
        if isinstance(val, (list, tuple)):
            paths.extend(str(p).strip() for p in val if str(p).strip())
    single_path = meta.get("path") or meta.get("file")
    if single_path:
        paths.append(str(single_path).strip())
    body = str(row.get("body") or "")
    if body.strip():
        parsed = _safe_json_loads(body, {})
        if isinstance(parsed, dict):
            for key in ("changed_paths", "files_changed", "files", "paths"):
                val = parsed.get(key)
                if isinstance(val, (list, tuple)):
                    paths.extend(str(p).strip() for p in val if str(p).strip())
        elif body.strip().startswith("["):
            try:
                arr = json.loads(body)
                if isinstance(arr, list):
                    for item in arr:
                        if isinstance(item, str) and item.strip():
                            paths.append(item.strip())
                        elif isinstance(item, dict) and (item.get("path") or item.get("file")):
                            paths.append(str(item.get("path") or item.get("file")).strip())
            except (TypeError, ValueError):
                pass
        for match in _DIFF_FILE_RE.findall(body):
            cand = match.strip()
            if cand and cand != "/dev/null":
                paths.append(cand)
    return [p for p in dict.fromkeys(paths) if p]


def hydrate_steward_event(
    conn: Any,
    scope: Mapping[str, Any] | None,
    scope_id: str,
    project_root: str,
    *,
    verified: bool = False,
    cancelled: bool = False,
    steps: list[dict[str, Any]] | None = None,
    closed_runs: int = 0,
    undo_after_pass: bool = False,
    judge_verdict: str = "",
    human_reason: str = "",
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Hydrate a post-close Steward trigger event with real SQLite signals for ALL 5 Stewards.

    Safe against missing/legacy tables or partial schemas (every query is individually
    guarded). A clean one-try scope with no conflicts, no spins, no delta artifacts,
    no recovered attempts, no undo-after-pass, and ``closed_runs % 5 != 0`` produces
    an event with ``evaluate_triggers(event) == []``.
    """
    sc = scope if isinstance(scope, Mapping) else {}
    step_rows_in = list(steps) if isinstance(steps, (list, tuple)) else []
    if not step_rows_in and conn is not None and scope_id:
        try:
            step_rows_in = [
                dict(r) for r in conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall()
            ]
        except Exception:
            step_rows_in = []

    rows: list[dict[str, Any]] = []
    for raw in step_rows_in:
        if not isinstance(raw, Mapping):
            continue
        wp = _safe_json_loads(raw.get("work_packet_json"), {})
        deps = raw.get("depends_on")
        if deps is None:
            deps = _safe_json_loads(raw.get("depends_on_json"), [])
        edges = raw.get("edges")
        if edges is None:
            edges = _safe_json_loads(raw.get("edges_json"), [])
        rec: dict[str, Any] = {
            "step_id": raw.get("step_id"),
            "name": str(raw.get("name") or raw.get("lane_key") or ""),
            "role": str(raw.get("role_profile") or raw.get("role") or ""),
            "status": str(raw.get("status") or "").strip().lower(),
            "attempt": max(1, _int(raw.get("attempt", 1))),
            "depends_on": deps if isinstance(deps, list) else [],
            "edges": edges if isinstance(edges, list) else [],
        }
        for fkey in ("facts_in", "facts_out", "dropped_facts", "required_facts"):
            val = raw.get(fkey) if raw.get(fkey) is not None else wp.get(fkey)
            if val:
                rec[fkey] = val
        rows.append(rec)

    retries = sum(max(0, _int(r.get("attempt", 1)) - 1) for r in rows)
    failed = sum(1 for r in rows if r.get("status") in _FAIL_STATUSES)
    spins = sum(1 for r in rows if r.get("status") in ("stalled", "blocked") or _int(r.get("attempt", 1)) >= 3)
    wasted_turns = 0
    conflicts = 0

    # Scope-level metrics (support both legacy metrics_json and v2+ close_capsule_json).
    metrics_dict: dict[str, Any] = {}
    for col in ("metrics_json", "close_capsule_json"):
        parsed = _safe_json_loads(sc.get(col), {})
        if isinstance(parsed, dict):
            nested = parsed.get("metrics") if isinstance(parsed.get("metrics"), dict) else {}
            metrics_dict.update(nested)
            for k in ("wasted_turns", "conflicts", "spins", "undo_after_pass", "judge_verdict", "human_reason"):
                if k in parsed and k not in metrics_dict:
                    metrics_dict[k] = parsed[k]
    wasted_turns = max(wasted_turns, _int(metrics_dict.get("wasted_turns")))
    conflicts = max(conflicts, _int(metrics_dict.get("conflicts")))
    spins = max(spins, _int(metrics_dict.get("spins")))

    # 1. @kaizen — real claim conflicts from claim_history (schema column is `action`).
    if conn is not None and scope_id:
        try:
            placeholders = ",".join("?" for _ in _CONFLICT_ACTIONS)
            c_row = conn.execute(
                f"SELECT COUNT(*) FROM claim_history WHERE scope_id=? AND LOWER(action) IN ({placeholders})",
                (scope_id, *sorted(_CONFLICT_ACTIONS)),
            ).fetchone()
            conflicts += _int(c_row[0] if c_row is not None else 0)
        except Exception:
            pass

    # 2. @cartographer — real changed_paths from delta artifacts + active domain_facts.
    changed_paths: list[str] = []
    domain_facts: dict[str, list[str]] = {}
    if conn is not None and scope_id:
        try:
            placeholders = ",".join("?" for _ in _DELTA_ARTIFACT_TYPES)
            art_rows = conn.execute(
                f"SELECT name, type, body, meta_json, step_id, attempt FROM artifacts "
                f"WHERE scope_id=? AND LOWER(type) IN ({placeholders}) ORDER BY id ASC",
                (scope_id, *sorted(_DELTA_ARTIFACT_TYPES)),
            ).fetchall()
            for arow in art_rows:
                changed_paths.extend(_extract_paths_from_artifact(dict(arow)))
            changed_paths = list(dict.fromkeys(changed_paths))
        except Exception:
            pass
        try:
            fact_rows = conn.execute(
                "SELECT namespace, key, value_json, kind FROM facts "
                "WHERE scope_id=? AND status='active' ORDER BY id ASC",
                (scope_id,),
            ).fetchall()
            for frow in fact_rows:
                fd = dict(frow)
                ns = str(fd.get("namespace") or "").strip().lower()
                kind = str(fd.get("kind") or "").strip().lower()
                if not (ns.startswith("domain") or kind == "domain"):
                    continue
                domain = ns.split(":", 1)[1].strip() if ":" in ns else (ns.split("/", 1)[1].strip() if "/" in ns else str(fd.get("key") or "general").split(":", 1)[0])
                val_obj = _safe_json_loads(fd.get("value_json"), {})
                if isinstance(val_obj, dict) and val_obj:
                    text = str(val_obj.get("fact") or val_obj.get("text") or val_obj.get("summary") or json.dumps(val_obj, ensure_ascii=False))
                else:
                    text = str(fd.get("value_json") or "").strip()
                if text and text != "{}":
                    domain_facts.setdefault(domain or "general", []).append(text)
        except Exception:
            pass

    # 3. @coach — real attempt1 -> attempt2 fail-to-fix deltas for every recovered step.
    fail_fix_deltas: list[dict[str, Any]] = []
    recovered = [r for r in rows if _int(r.get("attempt", 1)) >= 2 and r.get("status") in _CLEAN_STATUSES]
    if recovered and conn is not None and scope_id:
        for step in recovered:
            sid = step.get("step_id")
            if sid is None:
                continue
            attempt_n = _int(step.get("attempt", 2))
            role = str(step.get("role") or "coder")
            err_text = ""
            fix_text = ""
            try:
                v_ph = ",".join("?" for _ in _VERDICT_MSG_KINDS)
                msg_rows = conn.execute(
                    f"SELECT kind, body, verdict_of_attempt FROM messages "
                    f"WHERE scope_id=? AND verdict_of_step=? AND LOWER(kind) IN ({v_ph}) "
                    "ORDER BY id ASC",
                    (scope_id, sid, *_VERDICT_MSG_KINDS),
                ).fetchall()
                for mrow in msg_rows:
                    mkind, mbody, m_att = mrow[0], mrow[1], mrow[2]
                    ver = _extract_canonical_verdict(mkind, mbody)
                    m_att_i = _int(m_att)
                    if not err_text and mbody and (ver == "FAIL" or (m_att_i and m_att_i < attempt_n)):
                        err_text = str(mbody).strip()
                    if mbody and (ver == "PASS" or m_att_i == attempt_n):
                        fix_text = str(mbody).strip()
            except Exception:
                pass
            if not err_text:
                try:
                    a_ph = ",".join("?" for _ in _COACH_FAIL_ART_TYPES)
                    art_rows_f = conn.execute(
                        f"SELECT type, body, meta_json FROM artifacts "
                        f"WHERE scope_id=? AND step_id=? AND attempt < ? "
                        f"AND LOWER(type) IN ({a_ph}) ORDER BY id DESC LIMIT 10",
                        (scope_id, sid, attempt_n, *_COACH_FAIL_ART_TYPES),
                    ).fetchall()
                    for arow_f in art_rows_f:
                        atype_f, abody_f, ameta_f = arow_f[0], arow_f[1], arow_f[2]
                        if _is_failure_artifact(atype_f, abody_f, ameta_f) and (abody_f or ameta_f):
                            err_text = str(abody_f or ameta_f).strip()
                            break
                except Exception:
                    pass
            if not fix_text:
                try:
                    art_fix = conn.execute(
                        "SELECT body, name FROM artifacts WHERE scope_id=? AND step_id=? AND attempt = ? "
                        "ORDER BY id DESC LIMIT 1",
                        (scope_id, sid, attempt_n),
                    ).fetchone()
                    if art_fix:
                        fix_text = str(art_fix[0] or art_fix[1] or "").strip()
                except Exception:
                    pass
            if not err_text:
                err_text = f"step {step.get('name') or sid} failed on attempt 1"
            if not fix_text:
                fix_text = f"resolved on attempt {attempt_n}"
            delta = coach.distill_delta(
                {"error": err_text, "retries": attempt_n - 1},
                {"fix": fix_text, "retries": 0},
                role=role,
            )
            delta["step_id"] = sid
            fail_fix_deltas.append(delta)

    # 4. @calibrator — real human_undo_after_pass signal.
    eff_undo_after_pass = bool(undo_after_pass or metrics_dict.get("undo_after_pass"))
    eff_verdict = str(judge_verdict or metrics_dict.get("judge_verdict") or "").upper()
    eff_human_reason = str(human_reason or metrics_dict.get("human_reason") or "").strip()
    if not eff_undo_after_pass and conn is not None and scope_id:
        try:
            vp_rows = conn.execute(
                "SELECT id, ts, kind, body FROM messages "
                "WHERE scope_id=? AND LOWER(kind) IN ('verdict', 'verdict_pass', 'pass') "
                "ORDER BY id DESC LIMIT 20",
                (scope_id,),
            ).fetchall()
            pass_row = None
            for vr in vp_rows:
                if _extract_canonical_verdict(vr[2], vr[3]) == "PASS":
                    pass_row = vr
                    break
            u_ph = ",".join("?" for _ in _UNDO_EVENT_TYPES)
            if pass_row is not None:
                pass_ts = pass_row[1] if len(pass_row) > 1 else None
                if pass_ts is not None:
                    undo_row = conn.execute(
                        f"SELECT payload_json FROM events WHERE scope_id=? "
                        f"AND LOWER(event_type) IN ({u_ph}) "
                        "AND ts >= ? ORDER BY seq DESC LIMIT 1",
                        (scope_id, *_UNDO_EVENT_TYPES, pass_ts),
                    ).fetchone()
                else:
                    undo_row = conn.execute(
                        f"SELECT payload_json FROM events WHERE scope_id=? "
                        f"AND LOWER(event_type) IN ({u_ph}) "
                        "ORDER BY seq DESC LIMIT 1",
                        (scope_id, *_UNDO_EVENT_TYPES),
                    ).fetchone()
            else:
                undo_row = None
            if pass_row is not None and undo_row is not None:
                eff_undo_after_pass = True
                eff_verdict = eff_verdict or "PASS"
                payload = _safe_json_loads(undo_row[0], {})
                if not eff_human_reason and isinstance(payload, dict):
                    eff_human_reason = str(payload.get("reason") or "").strip()
        except Exception:
            pass

    # 5. @alchemist — closed_runs count & real closed_run_history tool sequences.
    eff_closed_runs = _int(closed_runs)
    _tool_ev_sql = ",".join(f"'{t}'" for t in _TOOL_EVENT_TYPES)
    _nonempty_scope_sql = (
        "COALESCE(closed_by, '') NOT IN ('user_stop', 'cancelled', 'cancel') "
        "AND (EXISTS (SELECT 1 FROM steps st WHERE st.scope_id=scopes.scope_id "
        "AND LOWER(st.status) IN ('done', 'passed', 'success', 'verified')) "
        "OR EXISTS (SELECT 1 FROM events ev WHERE ev.scope_id=scopes.scope_id "
        f"AND LOWER(ev.event_type) IN ({_tool_ev_sql})))"
    )
    if not eff_closed_runs and conn is not None:
        try:
            owner = str(sc.get("owner_session") or "")
            if owner:
                c_row = conn.execute(
                    f"SELECT COUNT(*) FROM scopes WHERE state='closed' AND closed_ts IS NOT NULL "
                    f"AND {_nonempty_scope_sql} AND owner_session=?",
                    (owner,),
                ).fetchone()
            else:
                c_row = conn.execute(
                    f"SELECT COUNT(*) FROM scopes WHERE state='closed' AND closed_ts IS NOT NULL "
                    f"AND {_nonempty_scope_sql}"
                ).fetchone()
            eff_closed_runs = _int(c_row[0] if c_row is not None else 0)
        except Exception:
            eff_closed_runs = 0

    closed_run_history: list[dict[str, Any]] = []
    if alchemist.should_sweep(eff_closed_runs) and conn is not None:
        try:
            owner = str(sc.get("owner_session") or "")
            if owner:
                sc_rows = conn.execute(
                    f"SELECT scope_id FROM scopes WHERE state='closed' AND closed_ts IS NOT NULL "
                    f"AND {_nonempty_scope_sql} AND owner_session=? ORDER BY closed_ts DESC LIMIT 20",
                    (owner,),
                ).fetchall()
            else:
                sc_rows = conn.execute(
                    f"SELECT scope_id FROM scopes WHERE state='closed' AND closed_ts IS NOT NULL "
                    f"AND {_nonempty_scope_sql} ORDER BY closed_ts DESC LIMIT 20"
                ).fetchall()
            for srow in sc_rows:
                hist_sid = str(srow[0] or "")
                if not hist_sid:
                    continue
                t_ph = ",".join("?" for _ in _TOOL_EVENT_TYPES)
                ev_rows = conn.execute(
                    f"SELECT event_type, payload_json FROM events WHERE scope_id=? "
                    f"AND LOWER(event_type) IN ({t_ph}) ORDER BY seq ASC",
                    (hist_sid, *_TOOL_EVENT_TYPES),
                ).fetchall()
                calls: list[str] = []
                for erow in ev_rows:
                    tool = _extract_tool_name_from_event(erow[1])
                    if tool:
                        calls.append(tool)
                if calls:
                    closed_run_history.append({"scope_id": hist_sid, "tool_calls": calls})
        except Exception:
            pass

    baseline_metrics: dict[str, Any] = {
        "retries": retries,
        "conflicts": conflicts,
        "spins": spins,
        "wasted_turns": wasted_turns,
        "failed_steps": failed,
    }
    ev: dict[str, Any] = {
        "scope_id": str(scope_id or ""),
        "project_root": str(project_root or ""),
        "steps": rows,
        "retries": retries,
        "failed_steps": failed,
        "conflicts": conflicts,
        "spins": spins,
        "wasted_turns": wasted_turns,
        "verified": bool(verified),
        "cancelled": bool(cancelled),
        "baseline_metrics": baseline_metrics,
    }
    if changed_paths:
        ev["changed_paths"] = changed_paths
    if domain_facts:
        ev["domain_facts"] = domain_facts
    if fail_fix_deltas:
        ev["fail_fix_deltas"] = fail_fix_deltas
        ev["fail_fix_delta"] = fail_fix_deltas[0]
        ev["attempt1_failed"] = True
        ev["attempt2_fixed"] = True
        ev["role"] = str(fail_fix_deltas[0].get("role") or "coder")
    if eff_undo_after_pass:
        ev["undo_after_pass"] = True
        ev["judge_verdict"] = eff_verdict or "PASS"
        if eff_human_reason:
            ev["human_reason"] = eff_human_reason
    if eff_closed_runs:
        ev["closed_runs"] = eff_closed_runs
    if closed_run_history:
        ev["closed_run_history"] = closed_run_history
    return ev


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
    resolved_tier = warden.rsi_tier_of(resolved_mode)
    resolved_share = warden.resolve_rsi_max_budget_share(share, config=config)
    triggers = evaluate_triggers(ev)
    base_report: dict[str, Any] = {
        "ok": True,
        "scope_id": str(ev.get("scope_id") or ""),
        "mode": resolved_mode,
        "rsi_tier": resolved_tier,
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
        "rsi_tier": warden.rsi_tier_of(resolved_mode),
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

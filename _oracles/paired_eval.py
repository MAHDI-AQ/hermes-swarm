"""Paired ablation & orchestration benchmark harness (Wave 28.17, ``/swarm eval``).

``SkillsBench`` argues that unverified skills and topologies must never be promoted on
intuition: every candidate is compared against a baseline on the *same* base SHA,
model and deterministic ``evidence_cmd``. This module is the core behind
``/swarm eval``:

``compare_skill(skill, ...)``
    Paired ``Without Skill`` vs ``With Skill`` arms on the same task. The with-skill
    arm carries ``HERMES_SWARM_ACTIVE_SKILL`` / ``HERMES_SWARM_SKILL_PATH`` in its
    environment so a deterministic evidence command can observe the skill context;
    the without-skill arm explicitly clears it (``HERMES_SWARM_SKILL_COUNT=0``).

``compare_modes(modes, ...)``
    Paired orchestration-mode runs (for example ``solo`` vs ``parallel`` vs
    ``pyramid`` vs ``iterative_refinement``), reporting pass rate, turns, wall-clock,
    ``critical_steps`` speedup and token efficiency against the baseline mode.

Both produce a JSON receipt (``kind``, arms, deltas, promotion gate, verdict) and
optionally persist it under ``<receipts_dir>/<receipt_id>.json``. Execution is
pluggable: pass ``runner`` (a callable taking an arm spec) for LLM-driven runs, or
leave it out and the bounded ``_oracles.runner`` shell runner executes
``evidence_cmd`` for a deterministic pass/fail + timing measurement.

Nothing here raises into a caller: every public entry point returns a plain dict
and degrades to ``{"ok": False, "error": ...}``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

try:  # normal plugin package import
    from . import runner as _oracle_runner
except Exception:  # pragma: no cover - bare-file loading
    try:
        import runner as _oracle_runner  # type: ignore
    except Exception:
        _oracle_runner = None  # type: ignore

SCHEMA_VERSION = 1
MAX_RUNS_PER_ARM = 25
DEFAULT_RUNS_PER_ARM = 1

#: Environment keys that tell a deterministic evidence command which arm it is in.
SKILL_ENV = "HERMES_SWARM_ACTIVE_SKILL"
SKILL_PATH_ENV = "HERMES_SWARM_SKILL_PATH"
SKILL_COUNT_ENV = "HERMES_SWARM_SKILL_COUNT"
MODE_ENV = "HERMES_SWARM_MODE"
PARALLEL_ENV = "HERMES_SWARM_PARALLEL"
EVAL_KIND_ENV = "HERMES_SWARM_EVAL_KIND"

MODE_ALIASES = {
    "iterative-refinement": "iterative_refinement",
    "iterative": "iterative_refinement",
    "default": "solo",
    "single": "solo",
}
PARALLEL_MODES = frozenset({"parallel", "pyramid", "fanout"})
_MODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_EPS = 1e-9


# ── small helpers ─────────────────────────────────────────────────────────────
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha12(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:12]


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if isinstance(value, bool):
            return float(default)
        return float(value)
    except Exception:
        return float(default)


def _round(value: float, digits: int = 4) -> float:
    return round(float(value), digits)


def _git_sha(cwd: str = "") -> str:
    try:
        work = cwd if (cwd and os.path.isdir(cwd)) else None
        env = {
            str(k): str(v)
            for k, v in os.environ.items()
            if k not in (
                "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX", "GIT_SUPER_PREFIX",
            )
        }
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        env.setdefault("GIT_OPTIONAL_LOCKS", "0")
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 10,
            "env": env,
        }
        cmd = ["git", "-c", "core.quotepath=false"]
        if os.name == "nt":
            cmd.extend(["-c", "core.longpaths=true"])
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        cmd.extend(["rev-parse", "HEAD"])
        res = subprocess.run(cmd, cwd=work, **kwargs)
        if int(res.returncode or 0) == 0:
            return str(res.stdout or "").strip()
    except Exception:
        pass
    return ""


def _merge_env(extra: Mapping[str, Any] | None = None) -> dict[str, str]:
    env = {str(k): str(v) for k, v in os.environ.items()}
    for key, value in (extra or {}).items():
        if value is None:
            env.pop(str(key), None)
        else:
            env[str(key)] = str(value)
    return env


def _resolve_skill_path(name: str) -> str:
    """Best-effort lookup of a skill's ``SKILL.md`` via the Wave 28.17 router."""
    router: Any = None
    try:
        from .._spaces import skill_router as router  # type: ignore
    except Exception:
        try:
            import _spaces.skill_router as router  # type: ignore
        except Exception:
            router = None
    if router is None:
        return ""
    try:
        res = router.resolve_skill_path(name)
        if isinstance(res, Mapping) and res.get("ok"):
            return str(res.get("path") or "")
    except Exception:
        pass
    return ""


def _resolve_runs(runs: Any) -> int:
    try:
        num = int(runs)
    except Exception:
        return DEFAULT_RUNS_PER_ARM
    if num < 1:
        return 1
    return min(MAX_RUNS_PER_ARM, num)


def _normalize_run(raw: Any, elapsed_s: float = 0.0) -> dict[str, Any] | None:
    """Turn a runner result (or command result) into one normalised run sample."""
    if not isinstance(raw, Mapping):
        return None
    if raw.get("passed") is not None:
        passed = bool(raw.get("passed"))
    elif raw.get("ok") is not None:
        passed = bool(raw.get("ok"))
    elif raw.get("returncode") is not None:
        passed = _as_float(raw.get("returncode"), 1.0) == 0.0
    else:
        passed = bool(raw.get("success"))
    turns = _as_float(raw.get("turns"), 1.0)
    critical = _as_float(raw.get("critical_steps"), turns)
    seconds = _as_float(raw.get("seconds", raw.get("elapsed_s", elapsed_s)), elapsed_s)
    return {
        "passed": passed,
        "turns": max(0.0, turns),
        "tokens": max(0.0, _as_float(raw.get("tokens"), 0.0)),
        "seconds": max(0.0, seconds),
        "critical_steps": max(0.0, critical),
    }


def _aggregate(samples: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(samples)
    if n == 0:
        return {
            "runs": 0, "passed": 0, "pass_rate": 0.0, "turns": 0.0, "seconds": 0.0,
            "tokens": 0.0, "critical_steps": 0.0, "seconds_total": 0.0, "tokens_total": 0.0,
        }
    passed = sum(1 for s in samples if s.get("passed"))
    turns = sum(_as_float(s.get("turns")) for s in samples) / n
    seconds = sum(_as_float(s.get("seconds")) for s in samples) / n
    tokens = sum(_as_float(s.get("tokens")) for s in samples) / n
    critical = sum(_as_float(s.get("critical_steps")) for s in samples) / n
    return {
        "runs": n,
        "passed": passed,
        "pass_rate": _round(passed / n, 4),
        "turns": _round(turns, 3),
        "seconds": _round(seconds, 4),
        "tokens": _round(tokens, 2),
        "critical_steps": _round(critical, 3),
        "seconds_total": _round(sum(_as_float(s.get("seconds")) for s in samples), 4),
        "tokens_total": _round(sum(_as_float(s.get("tokens")) for s in samples), 2),
    }


# ── promotion gate (shared with crystallizer) ─────────────────────────────────
def promotion_gate(baseline: Any, candidate: Any) -> dict[str, Any]:
    """Decide whether ``candidate`` may promote against ``baseline`` metrics.

    The rule from Wave 28.17: a generated skill/mode **never promotes if it regresses
    pass rate or turn count** against the no-skill (or baseline-mode) run. Ties are
    allowed (no regression); a missing metric on either side is insufficient evidence
    and blocks promotion.

    Accepts metric dicts with ``pass_rate`` (or ``pass``) and ``turns``.
    """
    try:
        if not isinstance(baseline, Mapping) or not isinstance(candidate, Mapping):
            return {"promote": False, "regressed": None, "improved": False,
                    "reasons": ["insufficient_evidence:missing_arm"], "regressions": [], "improvements": []}
        if ("pass_rate" not in baseline and "pass" not in baseline) or ("pass_rate" not in candidate and "pass" not in candidate):
            return {"promote": False, "regressed": None, "improved": False,
                    "reasons": ["insufficient_evidence:missing_pass_rate"], "regressions": [], "improvements": []}
        b_pr = _as_float(baseline.get("pass_rate", baseline.get("pass")))
        c_pr = _as_float(candidate.get("pass_rate", candidate.get("pass")))
        b_turns = _as_float(baseline.get("turns"))
        c_turns = _as_float(candidate.get("turns"))

        regressions: list[str] = []
        improvements: list[str] = []
        if c_pr + _EPS < b_pr:
            regressions.append(f"pass_rate_regressed:{b_pr:g}->{c_pr:g}")
        elif c_pr > b_pr + _EPS:
            improvements.append(f"pass_rate_improved:{b_pr:g}->{c_pr:g}")
        if b_turns > 0:
            if c_turns > b_turns + _EPS:
                regressions.append(f"turns_regressed:{b_turns:g}->{c_turns:g}")
            elif c_turns + _EPS < b_turns:
                improvements.append(f"turns_reduced:{b_turns:g}->{c_turns:g}")
        promote = not regressions
        reasons = regressions or improvements or ["no_regression"]
        return {
            "promote": bool(promote),
            "regressed": bool(regressions),
            "improved": bool(improvements),
            "reasons": reasons,
            "regressions": regressions,
            "improvements": improvements,
            "baseline": {"pass_rate": b_pr, "turns": b_turns},
            "candidate": {"pass_rate": c_pr, "turns": c_turns},
        }
    except Exception as exc:
        return {"promote": False, "regressed": None, "improved": False,
                "reasons": [f"gate_error:{type(exc).__name__}"], "regressions": [], "improvements": []}


# ── arm execution ─────────────────────────────────────────────────────────────
def _default_executor(spec: Mapping[str, Any], timeout_s: float | None) -> dict[str, Any]:
    """Run ``evidence_cmd`` once through the bounded oracle runner."""
    if _oracle_runner is None or not callable(getattr(_oracle_runner, "run_command", None)):
        return {"error": "oracle_runner_unavailable"}
    cmd = str(spec.get("evidence_cmd") or "")
    if not cmd.strip():
        return {"error": "empty_evidence_cmd"}
    res = _oracle_runner.run_command(
        cmd,
        cwd=str(spec.get("cwd") or ""),
        timeout_s=timeout_s,
        env=dict(spec.get("env") or {}),
    )
    elapsed_s = _as_float(res.get("elapsed_ms"), 0.0) / 1000.0
    return {
        "passed": bool(res.get("ok")),
        "returncode": res.get("returncode"),
        "turns": 1,
        "tokens": 0,
        "critical_steps": 1,
        "seconds": elapsed_s,
        "timed_out": bool(res.get("timed_out")),
    }


def _run_arm_once(
    spec: Mapping[str, Any],
    runner: Callable[[dict[str, Any]], Any] | None,
    timeout_s: float | None,
) -> tuple[dict[str, Any] | None, str]:
    started = time.monotonic()
    try:
        if callable(runner):
            raw = runner(dict(spec))
            elapsed = time.monotonic() - started
        else:
            raw = _default_executor(spec, timeout_s)
            elapsed = _as_float(raw.get("seconds") if isinstance(raw, Mapping) else 0.0, time.monotonic() - started)
        if isinstance(raw, Mapping) and raw.get("error"):
            return None, str(raw.get("error"))
        sample = _normalize_run(raw, elapsed)
        if sample is None:
            return None, f"runner returned {type(raw).__name__}, expected a mapping"
        return sample, ""
    except Exception as exc:
        return None, f"runner_error:{type(exc).__name__}: {exc}"


def _finalize_receipt(receipt: dict[str, Any], receipts_dir: str | os.PathLike[str] | None) -> dict[str, Any]:
    body = {k: v for k, v in receipt.items() if k not in ("receipt_id", "receipt_path")}
    receipt["receipt_id"] = _sha12(body)
    if receipts_dir:
        path = save_receipt(receipt, receipts_dir)
        if path:
            receipt["receipt_path"] = str(path)
    return receipt


def save_receipt(receipt: Mapping[str, Any], receipts_dir: str | os.PathLike[str]) -> Path | None:
    """Persist ``receipt`` as pretty JSON under ``receipts_dir``; ``None`` on I/O failure."""
    try:
        root = Path(receipts_dir)
        root.mkdir(parents=True, exist_ok=True)
        rid = str(receipt.get("receipt_id") or _sha12(dict(receipt)))
        path = root / f"{rid}.json"
        path.write_text(json.dumps(dict(receipt), indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
        return path
    except Exception:
        return None


def list_receipts(receipts_dir: str | os.PathLike[str], *, limit: int = 20) -> list[dict[str, Any]]:
    """Newest-first receipts stored under ``receipts_dir`` (malformed files skipped)."""
    out: list[dict[str, Any]] = []
    try:
        root = Path(receipts_dir)
        if not root.is_dir():
            return out
        files = sorted(root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files[: max(1, int(limit))]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(data, dict):
                data.setdefault("receipt_path", str(path))
                out.append(data)
    except Exception:
        return out
    return out


# ── paired skill evaluation ───────────────────────────────────────────────────
def compare_skill(
    skill: str,
    *,
    evidence_cmd: str = "",
    cwd: str = "",
    runs: int = DEFAULT_RUNS_PER_ARM,
    runner: Callable[[dict[str, Any]], Any] | None = None,
    env: Mapping[str, Any] | None = None,
    skill_path: str = "",
    resolve_skill: bool = True,
    base_sha: str = "",
    model: str = "",
    receipts_dir: str | os.PathLike[str] | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """Paired ``Without Skill`` vs ``With Skill`` ablation on the same evidence command."""
    try:
        skill_name = str(skill or "").strip()
        if not skill_name:
            return {"ok": False, "error": "skill name is required"}
        n_runs = _resolve_runs(runs)
        cmd = str(evidence_cmd or "").strip()
        if not callable(runner) and not cmd:
            return {"ok": False, "error": "evidence_cmd or runner is required"}
        resolved_path = str(skill_path or "").strip()
        if not resolved_path and resolve_skill:
            resolved_path = _resolve_skill_path(skill_name)
        base_env = dict(env or {})
        sha = str(base_sha or "").strip() or _git_sha(cwd)

        arm_defs = [
            (
                "without_skill",
                "Without Skill",
                {
                    **base_env,
                    EVAL_KIND_ENV: "skill",
                    SKILL_COUNT_ENV: "0",
                    SKILL_ENV: None,
                    SKILL_PATH_ENV: None,
                },
            ),
            (
                "with_skill",
                "With Skill",
                {
                    **base_env,
                    EVAL_KIND_ENV: "skill",
                    SKILL_COUNT_ENV: "1",
                    SKILL_ENV: skill_name,
                    SKILL_PATH_ENV: resolved_path or None,
                },
            ),
        ]
        samples: dict[str, list[dict[str, Any]]] = {key: [] for key, _, _ in arm_defs}
        errors: list[str] = []
        for index in range(n_runs):
            for arm_key, _label, env_delta in arm_defs:
                spec = {
                    "kind": "skill",
                    "arm": arm_key,
                    "run_index": index,
                    "skill": skill_name if arm_key == "with_skill" else "",
                    "skill_path": resolved_path if arm_key == "with_skill" else "",
                    "mode": "",
                    "evidence_cmd": cmd,
                    "cwd": str(cwd or ""),
                    "env": _merge_env(env_delta),
                }
                sample, err = _run_arm_once(spec, runner, timeout_s)
                if sample is None:
                    errors.append(f"{arm_key}#{index}:{err}")
                    continue
                samples[arm_key].append(sample)
        if errors and not any(samples.values()):
            return {"ok": False, "error": errors[0], "errors": errors, "kind": "skill", "skill": skill_name}

        arms: dict[str, dict[str, Any]] = {}
        for arm_key, label, _env in arm_defs:
            agg = _aggregate(samples[arm_key])
            agg["label"] = label
            agg["kind"] = "skill"
            arms[arm_key] = agg
        baseline = arms["without_skill"]
        candidate = arms["with_skill"]
        gate = promotion_gate(baseline, candidate)
        delta = {
            "pass_rate": _round(candidate["pass_rate"] - baseline["pass_rate"], 4),
            "turns": _round(candidate["turns"] - baseline["turns"], 3),
            "seconds": _round(candidate["seconds"] - baseline["seconds"], 4),
            "tokens": _round(candidate["tokens"] - baseline["tokens"], 2),
            "critical_steps": _round(candidate["critical_steps"] - baseline["critical_steps"], 3),
            "critical_steps_speedup": _round(
                baseline["critical_steps"] / candidate["critical_steps"], 3
            ) if candidate["critical_steps"] > 0 else 0.0,
        }
        if not gate.get("promote"):
            verdict = "reject"
        elif gate.get("improved"):
            verdict = "promote"
        else:
            verdict = "keep"
        receipt: dict[str, Any] = {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "kind": "skill",
            "comparison": "without_skill vs with_skill",
            "created_at": _now_iso(),
            "base_sha": sha,
            "model": str(model or ""),
            "evidence_cmd": cmd,
            "runs_per_arm": n_runs,
            "skill": skill_name,
            "skill_resolved": bool(resolved_path),
            "baseline_arm": "without_skill",
            "candidate_arm": "with_skill",
            "arms": arms,
            "delta": delta,
            "gate": gate,
            "promote": bool(gate.get("promote")),
            "verdict": verdict,
            "reasons": list(gate.get("reasons") or []),
            "errors": errors,
        }
        return _finalize_receipt(receipt, receipts_dir)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "kind": "skill"}


# ── paired mode evaluation ────────────────────────────────────────────────────
def normalize_modes(modes: Any) -> list[str]:
    """Parse ``"solo,parallel"`` or a sequence into validated, deduped mode names."""
    if isinstance(modes, str):
        raw_items: Iterable[Any] = re.split(r"[,\s]+", modes)
    elif isinstance(modes, Mapping):
        raw_items = list(modes.keys())
    elif isinstance(modes, (list, tuple, set)):
        raw_items = list(modes)
    else:
        raw_items = []
    out: list[str] = []
    for item in raw_items:
        name = str(item or "").strip().lower().replace(" ", "_")
        name = MODE_ALIASES.get(name, name)
        if not name or not _MODE_RE.match(name):
            continue
        if name not in out:
            out.append(name)
    return out


def compare_modes(
    modes: Any,
    *,
    baseline_mode: str = "",
    evidence_cmd: str = "",
    cwd: str = "",
    runs: int = DEFAULT_RUNS_PER_ARM,
    runner: Callable[[dict[str, Any]], Any] | None = None,
    env: Mapping[str, Any] | None = None,
    base_sha: str = "",
    model: str = "",
    receipts_dir: str | os.PathLike[str] | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """Paired orchestration-mode comparison (e.g. ``solo`` vs ``parallel``)."""
    try:
        names = normalize_modes(modes)
        if len(names) < 2:
            return {"ok": False, "error": "at least two valid modes are required", "kind": "modes"}
        base_key = MODE_ALIASES.get(str(baseline_mode or "").strip().lower(), str(baseline_mode or "").strip().lower())
        if base_key and base_key not in names:
            return {"ok": False, "error": f"baseline mode '{base_key}' is not in modes", "kind": "modes"}
        if not base_key:
            base_key = "solo" if "solo" in names else names[0]
        n_runs = _resolve_runs(runs)
        cmd = str(evidence_cmd or "").strip()
        if not callable(runner) and not cmd:
            return {"ok": False, "error": "evidence_cmd or runner is required", "kind": "modes"}
        base_env = dict(env or {})
        sha = str(base_sha or "").strip() or _git_sha(cwd)

        samples: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
        errors: list[str] = []
        for index in range(n_runs):
            for mode in names:
                env_delta = {
                    **base_env,
                    EVAL_KIND_ENV: "modes",
                    MODE_ENV: mode,
                    PARALLEL_ENV: "1" if mode in PARALLEL_MODES else "0",
                    SKILL_COUNT_ENV: "0",
                    SKILL_ENV: None,
                    SKILL_PATH_ENV: None,
                }
                spec = {
                    "kind": "modes",
                    "arm": mode,
                    "run_index": index,
                    "skill": "",
                    "skill_path": "",
                    "mode": mode,
                    "evidence_cmd": cmd,
                    "cwd": str(cwd or ""),
                    "env": _merge_env(env_delta),
                }
                sample, err = _run_arm_once(spec, runner, timeout_s)
                if sample is None:
                    errors.append(f"{mode}#{index}:{err}")
                    continue
                samples[mode].append(sample)
        if errors and not any(samples.values()):
            return {"ok": False, "error": errors[0], "errors": errors, "kind": "modes"}

        arms: dict[str, dict[str, Any]] = {}
        for mode in names:
            agg = _aggregate(samples[mode])
            agg["label"] = mode
            agg["kind"] = "modes"
            agg["mode"] = mode
            agg["parallel"] = mode in PARALLEL_MODES
            arms[mode] = agg
        baseline = arms[base_key]
        deltas: dict[str, dict[str, Any]] = {}
        for mode in names:
            arm = arms[mode]
            speedup = (
                _round(baseline["critical_steps"] / arm["critical_steps"], 3)
                if arm["critical_steps"] > 0
                else 0.0
            )
            efficiency = (
                _round(baseline["tokens"] / arm["tokens"], 3)
                if arm["tokens"] > 0
                else 0.0
            )
            deltas[mode] = {
                "vs": base_key,
                "pass_rate": _round(arm["pass_rate"] - baseline["pass_rate"], 4),
                "turns": _round(arm["turns"] - baseline["turns"], 3),
                "seconds": _round(arm["seconds"] - baseline["seconds"], 4),
                "tokens": _round(arm["tokens"] - baseline["tokens"], 2),
                "critical_steps": _round(arm["critical_steps"] - baseline["critical_steps"], 3),
                "critical_steps_speedup": speedup,
                "token_efficiency": efficiency,
            }
        # Winner: pass rate first, then fewer turns, tokens, critical steps, seconds.
        winner = sorted(
            names,
            key=lambda m: (
                -arms[m]["pass_rate"],
                arms[m]["turns"],
                arms[m]["tokens"],
                arms[m]["critical_steps"],
                arms[m]["seconds"],
                names.index(m),
            ),
        )[0]
        winner_reason = (
            f"pass_rate={arms[winner]['pass_rate']:g}, turns={arms[winner]['turns']:g}, "
            f"tokens={arms[winner]['tokens']:g}"
        )
        receipt: dict[str, Any] = {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "kind": "modes",
            "comparison": " vs ".join(names),
            "created_at": _now_iso(),
            "base_sha": sha,
            "model": str(model or ""),
            "evidence_cmd": cmd,
            "runs_per_arm": n_runs,
            "modes": names,
            "baseline_mode": base_key,
            "arms": arms,
            "deltas": deltas,
            "winner": winner,
            "winner_reason": winner_reason,
            "errors": errors,
        }
        return _finalize_receipt(receipt, receipts_dir)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "kind": "modes"}


# ── receipt helpers for the command surface ───────────────────────────────────
def gate_from_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Recompute the promotion gate for a saved skill receipt."""
    try:
        arms = receipt.get("arms") if isinstance(receipt, Mapping) else None
        if not isinstance(arms, Mapping):
            return {"promote": False, "regressed": None, "reasons": ["insufficient_evidence:no_arms"]}
        base_key = str(receipt.get("baseline_arm") or "without_skill")
        cand_key = str(receipt.get("candidate_arm") or "with_skill")
        return promotion_gate(arms.get(base_key), arms.get(cand_key))
    except Exception as exc:
        return {"promote": False, "regressed": None, "reasons": [f"gate_error:{type(exc).__name__}"]}


def format_receipt(receipt: Mapping[str, Any]) -> str:
    """Compact human-readable summary (used by ``/swarm eval`` and receipts views)."""
    try:
        if not isinstance(receipt, Mapping) or not receipt.get("ok"):
            return f"eval failed: {receipt.get('error', 'unknown error') if isinstance(receipt, Mapping) else 'invalid receipt'}"
        lines: list[str] = []
        kind = receipt.get("kind")
        if kind == "skill":
            lines.append(
                f"eval skill={receipt.get('skill')} · {receipt.get('comparison')} · runs={receipt.get('runs_per_arm')}"
            )
            for key in ("without_skill", "with_skill"):
                arm = (receipt.get("arms") or {}).get(key) or {}
                lines.append(
                    f"  {arm.get('label', key):14s} pass_rate={arm.get('pass_rate', 0):g} "
                    f"turns={arm.get('turns', 0):g} seconds={arm.get('seconds', 0):g} tokens={arm.get('tokens', 0):g}"
                )
            d = receipt.get("delta") or {}
            lines.append(
                f"  delta: pass_rate={d.get('pass_rate', 0):+g} turns={d.get('turns', 0):+g} "
                f"tokens={d.get('tokens', 0):+g}"
            )
            lines.append(f"  verdict={receipt.get('verdict')} promote={bool(receipt.get('promote'))}")
        elif kind == "modes":
            lines.append(
                f"eval modes={' vs '.join(receipt.get('modes') or [])} · baseline={receipt.get('baseline_mode')} "
                f"· runs={receipt.get('runs_per_arm')}"
            )
            for mode in receipt.get("modes") or []:
                arm = (receipt.get("arms") or {}).get(mode) or {}
                d = (receipt.get("deltas") or {}).get(mode) or {}
                lines.append(
                    f"  {mode:20s} pass_rate={arm.get('pass_rate', 0):g} turns={arm.get('turns', 0):g} "
                    f"critical_steps={arm.get('critical_steps', 0):g} "
                    f"speedup={d.get('critical_steps_speedup', 0):g} tokens={arm.get('tokens', 0):g}"
                )
            lines.append(f"  winner={receipt.get('winner')} ({receipt.get('winner_reason', '')})")
        else:
            lines.append(f"eval receipt kind={kind}")
        if receipt.get("receipt_id"):
            lines.append(f"  receipt={receipt.get('receipt_id')}")
        return "\n".join(lines)
    except Exception as exc:
        return f"eval receipt unreadable: {type(exc).__name__}"


__all__ = [
    "MAX_RUNS_PER_ARM",
    "MODE_ENV",
    "PARALLEL_ENV",
    "SKILL_COUNT_ENV",
    "SKILL_ENV",
    "SKILL_PATH_ENV",
    "compare_modes",
    "compare_skill",
    "format_receipt",
    "gate_from_receipt",
    "list_receipts",
    "normalize_modes",
    "promotion_gate",
    "save_receipt",
]

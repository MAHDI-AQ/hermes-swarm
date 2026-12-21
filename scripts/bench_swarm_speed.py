#!/usr/bin/env python3
"""Fail-fast v0.30 live speed canary for ONE arm (FUZZYAPP / Archetype 3, Arm B).

Runs the single live canary arm through the scratch `v30-bench` harness (located via
`V30_BENCH_DIR` / `--bench-dir`, default `%LOCALAPPDATA%/hermes/cache/scratch/v30-bench` on
Windows or `~/.cache/hermes/scratch/v30-bench` elsewhere), scores its hidden acceptance suite
strictly in Linux WSL Python, then evaluates the hard budgets from the arm's `summary.json`:

    wall_s                   <= 300 s
    total_tool_calls         <= 35
    protocol_tool_calls      <= 5      (hive_* calls)
    protocol_rejections_count == 0
    resumption_idle_gap_s    <= 5.0 s
    hidden_passed            == 59/59
    cache_read               <= 1_500_000 tokens

Every threshold is printed as PASS/FAIL and the process exits non-zero on any miss.

Modes:
  * `--summary PATH [--hidden-report PATH]`: evaluate an existing arm summary offline (no live
    calls; used by unit tests).
  * `--run --repo ... --seed-dir ... --prompt-file ...`: orchestrate the single live arm via the
    v30-bench runner, collect, score and evaluate. `--dry-run` prints the resolved plan without
    executing anything (no live model calls).

Pure stdlib Python 3.11+; imports nothing from the plugin runtime.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shlex
import subprocess
import sys

PROTOCOL_AMENDMENT = "v1.1"
CANARY_ARCHETYPE = "ar3"          # FUZZYAPP (archetype 3, ambiguous one-paragraph product)
CANARY_ARCHETYPE_LABEL = "FUZZYAPP"
CANARY_ARM = "b"
CANARY_SLOT = 0
CANARY_HIDDEN_TOTAL = 59

# Hard fail-fast budgets (frozen by the v0.30 plan, Stage 2).
BUDGET_WALL_S = 300.0
BUDGET_TOTAL_TOOL_CALLS = 35
BUDGET_PROTOCOL_TOOL_CALLS = 5
BUDGET_PROTOCOL_REJECTIONS = 0
BUDGET_RESUMPTION_IDLE_GAP_S = 5.0
BUDGET_HIDDEN_PASSED = 59
BUDGET_CACHE_READ = 1_500_000

WSL_DISTRO_DEFAULT = "hermes-lab"
SLOT_PORT_BASE = 19200
SLOT_PORT_STRIDE = 20


def _default_bench_dir():
    if os.name == "nt":
        root = os.environ.get("LOCALAPPDATA") or os.path.join(
            os.path.expanduser("~"), "AppData", "Local"
        )
        return os.path.join(root, "hermes", "cache", "scratch", "v30-bench")
    return os.path.join(os.path.expanduser("~"), ".cache", "hermes", "scratch", "v30-bench")


def resolve_bench_dir(cli_value=None, env=None):
    env = os.environ if env is None else env
    candidate = cli_value or env.get("V30_BENCH_DIR") or _default_bench_dir()
    return os.path.abspath(os.path.expanduser(candidate))


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _to_float(value):
    if _is_number(value):
        return float(value)
    return None


def _to_int(value):
    if _is_number(value) and float(value).is_integer():
        return int(value)
    return None


def _check(name, value, operator, limit, passed, value_display=None, detail=""):
    if operator == "<=":
        threshold = "<= %s" % _fmt_limit(limit)
    elif operator == "==":
        threshold = "== %s" % _fmt_limit(limit)
    elif operator == ">=":
        threshold = ">= %s" % _fmt_limit(limit)
    else:  # pragma: no cover - internal misuse
        raise ValueError("unknown operator: %r" % operator)
    return {
        "name": name,
        "value": value,
        "value_display": value_display if value_display is not None else (
            "missing" if value is None else str(value)
        ),
        "operator": operator,
        "limit": limit,
        "threshold": threshold,
        "passed": bool(passed),
        "detail": detail,
    }


def _fmt_limit(limit):
    if isinstance(limit, float) and limit.is_integer():
        return str(int(limit))
    return str(limit)


def _get_nested(mapping, *keys):
    current = mapping
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def evaluate_canary(summary, hidden_report=None):
    """Pure threshold evaluator. Returns {ok, checks, failed, inputs, informational}."""
    summary = summary if isinstance(summary, dict) else {}
    hidden_report = hidden_report if isinstance(hidden_report, dict) else None
    checks = []

    # 1. wall_s <= 300
    wall = _to_float(summary.get("wall_clock_seconds"))
    checks.append(_check(
        "wall_s", wall, "<=", BUDGET_WALL_S,
        passed=wall is not None and wall <= BUDGET_WALL_S,
        detail="" if wall is not None else "wall_clock_seconds missing in summary.json",
    ))

    # 2. total_tool_calls <= 35
    total_tools = _to_int(summary.get("tool_calls_total"))
    checks.append(_check(
        "total_tool_calls", total_tools, "<=", BUDGET_TOTAL_TOOL_CALLS,
        passed=total_tools is not None and total_tools <= BUDGET_TOTAL_TOOL_CALLS,
        detail="" if total_tools is not None else "tool_calls_total missing in summary.json",
    ))

    # 3. protocol_tool_calls (hive_*) <= 5
    protocol_tools = _to_int(summary.get("protocol_tool_calls_total"))
    checks.append(_check(
        "protocol_tool_calls", protocol_tools, "<=", BUDGET_PROTOCOL_TOOL_CALLS,
        passed=protocol_tools is not None and protocol_tools <= BUDGET_PROTOCOL_TOOL_CALLS,
        detail="" if protocol_tools is not None else "protocol_tool_calls_total missing in summary.json",
    ))

    # 4. protocol_rejections_count == 0 (must be present and zero — missing cannot prove zero)
    rejections = _to_int(_get_nested(summary, "forensics_totals", "protocol_rejections_count"))
    rejections_source = "forensics_totals.protocol_rejections_count"
    if rejections is None:
        rejections = _to_int(_get_nested(
            summary, "usd", "plugin_telemetry", "protocol_rejections_count"
        ))
        rejections_source = "usd.plugin_telemetry.protocol_rejections_count"
    checks.append(_check(
        "protocol_rejections_count", rejections, "==", BUDGET_PROTOCOL_REJECTIONS,
        passed=rejections is not None and rejections == BUDGET_PROTOCOL_REJECTIONS,
        detail=("source=%s" % rejections_source) if rejections is not None
        else "protocol_rejections_count missing in summary.json (cannot prove 0)",
    ))

    # 5. resumption_idle_gap_s <= 5.0
    gap = _to_float(summary.get("resumption_idle_gap_s"))
    checks.append(_check(
        "resumption_idle_gap_s", gap, "<=", BUDGET_RESUMPTION_IDLE_GAP_S,
        passed=gap is not None and gap <= BUDGET_RESUMPTION_IDLE_GAP_S,
        detail="" if gap is not None else "resumption_idle_gap_s missing in summary.json",
    ))

    # 6. hidden_passed == 59/59 (from the Linux-scored hidden report)
    hidden_passed = _to_int((hidden_report or {}).get("checks_passed"))
    hidden_total = _to_int((hidden_report or {}).get("checks_total"))
    hidden_ok = (
        hidden_passed is not None and hidden_total is not None
        and hidden_passed == BUDGET_HIDDEN_PASSED
        and hidden_total == CANARY_HIDDEN_TOTAL
    )
    hidden_display = "missing"
    if hidden_passed is not None or hidden_total is not None:
        hidden_display = "%s/%s" % (
            hidden_passed if hidden_passed is not None else "?",
            hidden_total if hidden_total is not None else "?",
        )
    checks.append(_check(
        "hidden_passed", hidden_passed, "==", BUDGET_HIDDEN_PASSED,
        passed=hidden_ok, value_display=hidden_display,
        detail=("expected %d/%d" % (BUDGET_HIDDEN_PASSED, CANARY_HIDDEN_TOTAL))
        if hidden_report is not None else "hidden report missing (Linux-scored hidden-report.json required)",
    ))

    # 7. cache_read <= 1_500_000
    cache_read = _to_int(_get_nested(summary, "tokens", "cache_read"))
    checks.append(_check(
        "cache_read", cache_read, "<=", BUDGET_CACHE_READ,
        passed=cache_read is not None and cache_read <= BUDGET_CACHE_READ,
        detail="" if cache_read is not None else "tokens.cache_read missing in summary.json",
    ))

    failed = [c["name"] for c in checks if not c["passed"]]
    informational = {
        "run_id": summary.get("run_id"),
        "archetype": summary.get("archetype"),
        "arm": summary.get("arm"),
        "outcome": summary.get("outcome"),
        "validity": summary.get("validity"),
        "validity_reasons": summary.get("validity_reasons") or [],
        "hidden_accepted": (hidden_report or {}).get("accepted"),
        "hidden_linux_canonical": (hidden_report or {}).get("canonical_linux",
                                                           (hidden_report or {}).get("linux_python_scoring")),
        "session_count": summary.get("session_count"),
        "delegate_task_calls": summary.get("delegate_task_calls"),
        "protocol_tool_calls_by_name": summary.get("protocol_tool_calls_by_name") or {},
    }
    return {
        "ok": not failed,
        "protocol_amendment": PROTOCOL_AMENDMENT,
        "canary": {"archetype": CANARY_ARCHETYPE, "label": CANARY_ARCHETYPE_LABEL, "arm": CANARY_ARM},
        "checks": checks,
        "failed": failed,
        "informational": informational,
        "thresholds": {
            "wall_s": BUDGET_WALL_S,
            "total_tool_calls": BUDGET_TOTAL_TOOL_CALLS,
            "protocol_tool_calls": BUDGET_PROTOCOL_TOOL_CALLS,
            "protocol_rejections_count": BUDGET_PROTOCOL_REJECTIONS,
            "resumption_idle_gap_s": BUDGET_RESUMPTION_IDLE_GAP_S,
            "hidden_passed": "%d/%d" % (BUDGET_HIDDEN_PASSED, CANARY_HIDDEN_TOTAL),
            "cache_read": BUDGET_CACHE_READ,
        },
    }


def format_report(result):
    lines = []
    for check in result.get("checks", []):
        status = "PASS" if check["passed"] else "FAIL"
        line = "%-4s %-26s %-10s (%s)" % (
            status, check["name"], check["value_display"], check["threshold"]
        )
        if not check["passed"] and check.get("detail"):
            line += "  -- %s" % check["detail"]
        lines.append(line)
    if result.get("ok"):
        lines.append("CANARY PASS: all %d thresholds met" % len(result.get("checks", [])))
    else:
        lines.append("CANARY FAIL: %s" % ", ".join(result.get("failed") or ["unknown"]))
    info = result.get("informational") or {}
    if info:
        lines.append(
            "info: run_id=%s archetype=%s arm=%s outcome=%s validity=%s hidden_accepted=%s"
            % (info.get("run_id"), info.get("archetype"), info.get("arm"), info.get("outcome"),
               info.get("validity"), info.get("hidden_accepted"))
        )
        if info.get("validity_reasons"):
            lines.append("info: validity_reasons=%s" % "; ".join(info["validity_reasons"]))
    return "\n".join(lines)


def load_json_file(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        return (value, None)
    except FileNotFoundError:
        return (None, "missing file: %s" % path)
    except Exception as exc:
        return (None, "unreadable %s: %s" % (path, exc))


def evaluate_summary_file(summary_path, hidden_report_path=None):
    """Load summary.json + hidden-report.json and evaluate. Returns (result, errors)."""
    summary, summary_err = load_json_file(summary_path)
    errors = []
    hidden_report = None
    if summary_err:
        errors.append(summary_err)
    if not hidden_report_path:
        hidden_report_path = os.path.join(os.path.dirname(os.path.abspath(summary_path)),
                                          "hidden-report.json")
    if not os.path.exists(hidden_report_path):
        errors.append("hidden report missing: %s" % hidden_report_path)
    else:
        hidden_report, hidden_err = load_json_file(hidden_report_path)
        if hidden_err:
            errors.append(hidden_err)
    result = evaluate_canary(summary if isinstance(summary, dict) else {}, hidden_report)
    result["inputs"] = {"summary_path": os.path.abspath(summary_path),
                        "hidden_report_path": os.path.abspath(hidden_report_path)}
    if errors:
        result["load_errors"] = errors
    if summary is None:
        # Unreadable summary can never pass, even if a caller inspects only `ok`.
        result["ok"] = False
        if not result["failed"]:
            result["failed"] = ["summary_unreadable"]
    return result


# --------------------------------------------------------------------------- live run plan


def _wsl_path(path):
    text = str(path).replace("\\", "/")
    if text.startswith("/"):
        return text
    if len(text) >= 2 and text[1] == ":":
        return "/mnt/%s%s" % (text[0].lower(), text[2:])
    return text


def _quote_argv(argv):
    parts = []
    for arg in argv:
        text = str(arg)
        if (text.startswith("$HOME/") or text == "$HOME") and " " not in text:
            parts.append(text)
        else:
            parts.append(shlex.quote(text))
    return " ".join(parts)


def build_live_plan(*, bench_dir, repo, seed_dir, prompt_file, run_id, attempt=1,
                    cap_seconds=300, instrument_dir="", distro=WSL_DISTRO_DEFAULT,
                    expected_version="", platform_name=None, python_executable=None):
    """Build the three-step live canary plan (run arm -> collect -> score hidden)."""
    platform_name = platform_name or sys.platform
    is_linux = platform_name.startswith("linux")
    scripts = os.path.join(bench_dir, "scripts")
    run_arm = os.path.join(scripts, "run_arm.py")
    collect = os.path.join(scripts, "collect_arm.py")
    score = os.path.join(scripts, "score_arm.py")
    slot_root = "/home/hermes/lab/slot-%d/%s" % (CANARY_SLOT, run_id)
    lab_root = "%s/v30-%s-a%d" % (slot_root, CANARY_ARM, attempt)
    runs_dir = os.path.join(bench_dir, "runs", run_id, CANARY_ARCHETYPE)
    arm_out_dir = os.path.join(runs_dir, "arm-%s-a%d" % (CANARY_ARM, attempt))
    summary_path = os.path.join(arm_out_dir, "summary.json")
    hidden_report_path = os.path.join(arm_out_dir, "hidden-report.json")
    port = SLOT_PORT_BASE + CANARY_SLOT * SLOT_PORT_STRIDE + 1  # slot 0, arm b

    run_argv = [
        _wsl_path(run_arm) if not is_linux else run_arm,
        "--arm", CANARY_ARM,
        "--archetype", CANARY_ARCHETYPE,
        "--run-id", run_id,
        "--attempt", str(attempt),
        "--repo", repo,
        "--seed-dir", seed_dir,
        "--prompt-file", prompt_file,
        "--cap-seconds", str(cap_seconds),
        "--slot", str(CANARY_SLOT),
        "--port", str(port),
        "--lab-root", lab_root,
        "--tmpdir", "%s/tmp" % slot_root,
    ]
    if expected_version:
        run_argv += ["--expected-version", expected_version]
    collect_argv = [
        _wsl_path(collect) if not is_linux else collect,
        "--lab-root", lab_root,
        "--arm", CANARY_ARM,
        "--archetype", CANARY_ARCHETYPE,
        "--run-id", run_id,
        "--attempt", str(attempt),
        "--slot", str(CANARY_SLOT),
        "--out-base", _wsl_path(bench_dir) if not is_linux else bench_dir,
    ]
    score_argv = [
        _wsl_path(score) if not is_linux else score,
        "--arm-dir", _wsl_path(arm_out_dir) if not is_linux else arm_out_dir,
        "--instrument-dir", _wsl_path(instrument_dir) if (instrument_dir and not is_linux)
        else instrument_dir,
        "--expected-checks", str(CANARY_HIDDEN_TOTAL),
        "--json-out", _wsl_path(hidden_report_path) if not is_linux else hidden_report_path,
    ]
    if not is_linux:
        def _wrap(argv):
            inner = "python3 %s" % _quote_argv(argv)
            return ["wsl.exe", "-d", distro, "-e", "bash", "-lc", inner]
        run_cmd, collect_cmd, score_cmd = _wrap(run_argv), _wrap(collect_argv), _wrap(score_argv)
        backend = "wsl"
    else:
        py = python_executable or "python3"
        run_cmd = [py] + run_argv
        collect_cmd = [py] + collect_argv
        score_cmd = [py] + score_argv
        backend = "local"
    return {
        "protocol_amendment": PROTOCOL_AMENDMENT,
        "canary": {"archetype": CANARY_ARCHETYPE, "label": CANARY_ARCHETYPE_LABEL,
                   "arm": CANARY_ARM, "slot": CANARY_SLOT, "port": port},
        "run_id": run_id,
        "backend": backend,
        "distro": distro,
        "bench_dir": bench_dir,
        "scripts_dir": scripts,
        "lab_root": lab_root,
        "slot_root": slot_root,
        "arm_out_dir": arm_out_dir,
        "summary_path": summary_path,
        "hidden_report_path": hidden_report_path,
        "instrument_dir": instrument_dir,
        "capture_cap_seconds": cap_seconds,
        "commands": {
            "run_arm": run_cmd,
            "collect_arm": collect_cmd,
            "score_arm": score_cmd,
        },
        "commands_display": {
            "run_arm": _quote_argv(run_cmd) if backend == "local" else run_cmd[-1],
            "collect_arm": _quote_argv(collect_cmd) if backend == "local" else collect_cmd[-1],
            "score_arm": _quote_argv(score_cmd) if backend == "local" else score_cmd[-1],
        },
    }


def _run_step(label, argv, timeout=None):
    print("[canary] %s: %s" % (label, _quote_argv(argv) if os.name != "nt" else " ".join(argv[:4]) + " ..."))
    try:
        kw = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": timeout,
        }
        if os.name == "nt" and getattr(subprocess, "CREATE_NO_WINDOW", 0):
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(argv, **kw)
        output = proc.stdout or ""
        sys.stdout.write(output)
        if output and not output.endswith("\n"):
            sys.stdout.write("\n")
        return proc.returncode, output
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        sys.stdout.write(output)
        print("[canary] %s timed out after %ss" % (label, timeout))
        return 124, output
    except OSError as exc:
        print("[canary] %s failed to start: %s" % (label, exc))
        return 127, str(exc)


# --------------------------------------------------------------------------- CLI


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Fail-fast v0.30 speed canary (FUZZYAPP Arm B) with hard fail-fast budgets"
    )
    parser.add_argument("--summary", default="",
                        help="Evaluate an existing arm summary.json (offline, no live calls)")
    parser.add_argument("--hidden-report", default="",
                        help="Path to hidden-report.json (default: next to --summary)")
    parser.add_argument("--run", action="store_true",
                        help="Run the single live canary arm through v30-bench, then evaluate")
    parser.add_argument("--bench-dir", default="",
                        help="v30-bench scratch dir (default: $V30_BENCH_DIR or local scratch path)")
    parser.add_argument("--repo", default="/home/hermes/v30-src/hermes-swarm-native",
                        help="WSL path to the candidate hermes-swarm checkout")
    parser.add_argument("--seed-dir", default="/home/hermes/lab/seeds/v29-ar3-seed",
                        help="WSL path to the frozen FUZZYAPP seed repo")
    parser.add_argument("--prompt-file", default="/home/hermes/lab/prompts/v29-ar3.txt",
                        help="WSL path to the frozen FUZZYAPP task-body prompt")
    parser.add_argument("--instrument-dir", default="",
                        help="Hidden suite dir (default: resolved from v30-bench/config.json)")
    parser.add_argument("--config", default="", help="Matrix config JSON (default: <bench-dir>/config.json)")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--cap-seconds", type=int, default=300,
                        help="Fail-fast wall cap for the canary arm (default 300)")
    parser.add_argument("--distro", default=WSL_DISTRO_DEFAULT)
    parser.add_argument("--expected-version", default="")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the resolved live plan / evaluation without running anything")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON result")
    parser.add_argument("--simulate-platform", default="",
                        help="Testing aid: pretend sys.platform is this value for the live plan")
    return parser.parse_args(argv)


def _resolve_instrument_dir(bench_dir, config_path, cli_value):
    if cli_value:
        return os.path.abspath(os.path.expanduser(cli_value))
    config_path = config_path or os.path.join(bench_dir, "config.json")
    try:
        with open(config_path, encoding="utf-8") as handle:
            config = json.load(handle)
        entry = (config.get("archetypes") or {}).get(CANARY_ARCHETYPE) or {}
        value = entry.get("instrument_dir") or ""
        if value and not os.path.isabs(value) and not value.startswith("$") and not value.startswith("/"):
            value = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(config_path)), value))
        return value
    except Exception:
        return ""


def main(argv=None):
    args = parse_args(argv)
    if args.summary:
        result = evaluate_summary_file(args.summary, args.hidden_report or None)
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            print(format_report(result))
            if result.get("load_errors"):
                print("load errors: %s" % "; ".join(result["load_errors"]))
        return 0 if result.get("ok") else 1

    if not args.run:
        print("usage: bench_swarm_speed.py --summary <summary.json> | --run [options]", file=sys.stderr)
        return 2

    bench_dir = resolve_bench_dir(args.bench_dir)
    scripts_dir = os.path.join(bench_dir, "scripts")
    missing = [name for name in ("run_arm.py", "collect_arm.py", "score_arm.py")
               if not os.path.isfile(os.path.join(scripts_dir, name))]
    if missing:
        print("v30-bench scripts missing under %s: %s" % (scripts_dir, ", ".join(missing)), file=sys.stderr)
        return 2
    run_id = args.run_id or datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    instrument_dir = _resolve_instrument_dir(bench_dir, args.config, args.instrument_dir)
    plan = build_live_plan(
        bench_dir=bench_dir,
        repo=args.repo,
        seed_dir=args.seed_dir,
        prompt_file=args.prompt_file,
        run_id=run_id,
        attempt=args.attempt,
        cap_seconds=args.cap_seconds,
        instrument_dir=instrument_dir,
        distro=args.distro,
        expected_version=args.expected_version,
        platform_name=args.simulate_platform or None,
    )
    if args.dry_run:
        if args.json:
            print(json.dumps({"dry_run": True, "plan": plan}, indent=2, sort_keys=True))
        else:
            print("dry-run: %s" % json.dumps({
                "canary": plan["canary"], "run_id": plan["run_id"], "backend": plan["backend"],
                "bench_dir": plan["bench_dir"], "lab_root": plan["lab_root"],
                "summary_path": plan["summary_path"],
                "instrument_dir": plan["instrument_dir"],
                "commands_display": plan["commands_display"],
            }, indent=2, sort_keys=True))
        return 0

    print("[canary] %s Arm %s run_id=%s backend=%s bench=%s" % (
        CANARY_ARCHETYPE_LABEL, CANARY_ARM.upper(), run_id, plan["backend"], bench_dir))
    rc, _ = _run_step("run_arm", plan["commands"]["run_arm"],
                      timeout=args.cap_seconds + 420)
    if rc not in (0, 2):
        print("[canary] run_arm unexpected rc=%s" % rc)
    collect_rc, _ = _run_step("collect_arm", plan["commands"]["collect_arm"], timeout=300)
    if collect_rc != 0:
        print("[canary] collect_arm failed rc=%s; cannot evaluate summary" % collect_rc, file=sys.stderr)
        return 2
    score_rc, _ = _run_step("score_arm", plan["commands"]["score_arm"], timeout=1200)
    if score_rc != 0:
        print("[canary] hidden scoring rc=%s (hidden_passed threshold will fail if not 59/59)" % score_rc)
    if not os.path.isfile(plan["summary_path"]):
        print("[canary] summary.json missing at %s" % plan["summary_path"], file=sys.stderr)
        return 2
    result = evaluate_summary_file(plan["summary_path"], plan["hidden_report_path"])
    result["live_plan"] = {
        "run_id": run_id, "lab_root": plan["lab_root"], "bench_dir": bench_dir,
        "arm_out_dir": plan["arm_out_dir"], "score_rc": score_rc,
    }
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(format_report(result))
        if result.get("load_errors"):
            print("load errors: %s" % "; ".join(result["load_errors"]))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

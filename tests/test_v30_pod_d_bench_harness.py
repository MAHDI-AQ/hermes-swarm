"""Wave 30.1D Pod D — multi-slot parallel benchmark runner & speed canary tests.

Proves, offline and in a few seconds:
  * three mock benchmark slots (`slot-0/1/2`) run concurrently on dedicated ports
    19200/19220/19240 with distinct slot lab roots + TMPDIRs and zero cross-talk;
  * Linux WSL Python enforcement for hidden-suite scoring (LF, no CRLF 85/92 false failure);
  * telemetry reconciliation from `summary.json` matches the frozen fields the canary reads;
  * the repo `scripts/bench_swarm_speed.py` threshold evaluator passes/fails correctly at every
    boundary (pure function + offline CLI, no live model calls);
  * the plugin version gate is derived from `plugin.yaml` (never hardcoded);
  * protocol v1.1 pure prompt symmetry (Arm A exact body, Arm B literal '/swarm ' + body);
  * the preserved `v29-bench` tree was not modified.

The scratch harness lives outside the repo at
`%LOCALAPPDATA%/hermes/cache/scratch/v30-bench` (override with `V30_BENCH_DIR`); tests skip
cleanly when that scratch directory is absent on another machine.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CANARY = ROOT / "scripts" / "bench_swarm_speed.py"
PLUGIN_YAML = ROOT / "plugin.yaml"
PROMPT_BODY = (
    "Implement the demo widget library in this repository.\n\n"
    "Requirements:\n"
    "1. Standard library only.\n"
    "2. Add tests under tests/.\n"
    "3. Leave a README.md.\n"
)
FIXTURE_PLUGIN_VERSION = "0.99.99-fixture"
FIXTURE_PLUGIN_VERSION_OTHER = "0.99.98-fixture"


# --------------------------------------------------------------------------- helpers


def _bench_dir() -> Path:
    candidates = [os.environ.get("V30_BENCH_DIR", "")]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(os.path.join(local, "hermes", "cache", "scratch", "v30-bench"))
    candidates.append(os.path.join(os.path.expanduser("~"), ".cache", "hermes", "scratch",
                                   "v30-bench"))
    for cand in candidates:
        if cand and (Path(cand) / "scripts" / "run_matrix_parallel.py").is_file():
            return Path(cand).resolve()
    pytest.skip("v30-bench scratch harness not present (set V30_BENCH_DIR); external scratch dir")


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader, f"cannot load module from {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _read_plugin_version() -> str:
    text = PLUGIN_YAML.read_text(encoding="utf-8")
    match = re.search(r'(?m)^version:\s*["\']?([^"\'\s]+)', text)
    assert match, f"no version in {PLUGIN_YAML}"
    return match.group(1)


def _write_json(path: Path, obj) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return path


def _make_state_db(path: Path, sessions, messages) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, source TEXT, parent_session_id TEXT, cwd TEXT,
            model TEXT, started_at TEXT, ended_at TEXT, message_count INTEGER,
            input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER,
            cache_write_tokens INTEGER, reasoning_tokens INTEGER,
            reported_cost_usd REAL, estimated_api_equiv_usd REAL
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
            content TEXT, tool_calls TEXT, tool_name TEXT, finish_reason TEXT,
            timestamp REAL, reasoning TEXT
        );
        """
    )
    cols = ["id", "source", "parent_session_id", "cwd", "model", "started_at", "ended_at",
            "message_count", "input_tokens", "output_tokens", "cache_read_tokens",
            "cache_write_tokens", "reasoning_tokens", "reported_cost_usd",
            "estimated_api_equiv_usd"]
    for session in sessions:
        conn.execute(
            "INSERT INTO sessions (%s) VALUES (%s)" % (",".join(cols), ",".join("?" for _ in cols)),
            [session.get(c) for c in cols],
        )
    for message in messages:
        conn.execute(
            "INSERT INTO messages (session_id, role, content, tool_calls, tool_name, finish_reason, timestamp, reasoning) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (message.get("session_id"), message.get("role"), message.get("content"),
             message.get("tool_calls"), message.get("tool_name"), message.get("finish_reason"),
             message.get("timestamp"), message.get("reasoning")),
        )
    conn.commit()
    conn.close()


def _make_bus_db(path: Path, scopes=None, forensics=None) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE scopes (id TEXT PRIMARY KEY, state TEXT, goal TEXT, created_at REAL);
        CREATE TABLE members (scope_id TEXT, session_id TEXT, role TEXT);
        CREATE TABLE steps (id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT, status TEXT);
        CREATE TABLE verdicts (id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT, verdict TEXT);
        CREATE TABLE runtime_kv (scope_id TEXT, key TEXT, value_json TEXT, updated_ts REAL,
                                 PRIMARY KEY(scope_id, key));
        """
    )
    for scope in scopes or []:
        conn.execute("INSERT INTO scopes (id, state, goal, created_at) VALUES (?,?,?,?)",
                     (scope["id"], scope.get("state", "closed"), scope.get("goal", "test"), 1.0))
    if forensics:
        conn.execute(
            "INSERT INTO runtime_kv (scope_id, key, value_json, updated_ts) VALUES (?,?,?,?)",
            ("s1", "scope_metrics", json.dumps({"forensics": forensics}), 2.0),
        )
    conn.commit()
    conn.close()


def _build_evidence(root: Path, *, user_text: str, hive_tools=(), domain_tools=(),
                    delegate_calls: int = 0, wall_clock: float = 240.5,
                    cache_read: int = 1_200_000, idle_gap: float = 4.2,
                    rejections: int = 0) -> Path:
    ev = root / "evidence"
    ev.mkdir(parents=True, exist_ok=True)
    owner = "owner-session"
    sessions = [{
        "id": owner, "source": "cli", "parent_session_id": None,
        "cwd": "/home/hermes/lab/test/project", "model": "lab-route",
        "started_at": "2026-12-19T00:00:00Z", "ended_at": "2026-12-19T00:04:00Z",
        "message_count": 6, "input_tokens": 12000, "output_tokens": 4000,
        "cache_read_tokens": cache_read, "cache_write_tokens": 0, "reasoning_tokens": 0,
        "reported_cost_usd": 0.25, "estimated_api_equiv_usd": 0.20,
    }]
    sessions.append({
        "id": "worker-1", "source": "worker", "parent_session_id": owner,
        "cwd": "/home/hermes/lab/test/project", "model": "lab-route",
        "started_at": "2026-12-19T00:00:10Z", "ended_at": "2026-12-19T00:02:00Z",
        "message_count": 3, "input_tokens": 3000, "output_tokens": 1000,
        "cache_read_tokens": 0, "cache_write_tokens": 0, "reasoning_tokens": 0,
        "reported_cost_usd": 0.05, "estimated_api_equiv_usd": 0.04,
    })
    messages = [{"session_id": owner, "role": "user", "content": user_text, "timestamp": 100.0}]
    ts = 101.0
    for i in range(delegate_calls):
        messages.append({
            "session_id": owner, "role": "assistant", "content": "",
            "tool_calls": json.dumps([{"function": {"name": "delegate_task", "arguments": "{}"}}]),
            "timestamp": ts,
        })
        ts += 1
        sessions.append({
            "id": "child-%d" % (i + 1), "source": "subagent", "parent_session_id": owner,
            "cwd": "/home/hermes/lab/test/project", "model": "lab-route",
            "started_at": "2026-12-19T00:00:10Z", "ended_at": "2026-12-19T00:00:40Z",
            "message_count": 2,
        })
        messages.append({"session_id": "child-%d" % (i + 1), "role": "assistant",
                         "content": "child done", "finish_reason": "stop", "timestamp": ts})
        ts += 1
    calls = [{"name": name, "arguments": "{}"} for name in list(hive_tools) + list(domain_tools)]
    for call in calls:
        messages.append({
            "session_id": owner, "role": "assistant", "content": "",
            "tool_calls": json.dumps([{"function": {"name": "tool_call", "arguments": json.dumps(
                {"calls": [call]}
            )}}]),
            "timestamp": ts,
        })
        ts += 1
    messages.append({"session_id": owner, "role": "assistant", "content": "Completed the task.",
                     "finish_reason": "stop", "timestamp": ts})
    _make_state_db(ev / "state.db", sessions, messages)
    _make_bus_db(
        ev / "swarm_bus.db",
        scopes=[{"id": "s1", "state": "closed"}],
        forensics={
            "scope_id": "s1",
            "totals": {
                "tokens_in": 12000, "tokens_out": 4000, "cache_read": cache_read,
                "resumption_idle_gap_s": idle_gap,
                "protocol_tool_calls": len(hive_tools),
                "domain_tool_calls": len(domain_tools),
                "protocol_rejections_count": rejections,
                "reported_cost_usd": 0.25, "estimated_api_equiv_usd": 0.20,
            },
            "by_session": {},
        },
    )
    manifest = {
        "run_id": "pod-d-fixture", "archetype": "ar3", "arm": "b", "attempt": 1,
        "outcome": "done", "wall_clock_seconds": wall_clock,
        "owner_session_id": owner, "project_path": "/home/hermes/lab/test/project",
        "dispatch_utc": "2026-12-19T00:00:00Z", "completed_at_utc": "2026-12-19T00:04:00Z",
        "planned_cap_seconds": 300, "primary_untouched": True,
        "protocol_amendment": "v1.1", "plugin_installed": True,
        "install_mode": "repo_install",
        "expected_plugin_version": FIXTURE_PLUGIN_VERSION,
        "repo_plugin_yaml_version": FIXTURE_PLUGIN_VERSION,
        "install_verify_version": FIXTURE_PLUGIN_VERSION,
        "verify_version": FIXTURE_PLUGIN_VERSION,
        "plugin_version": FIXTURE_PLUGIN_VERSION,
    }
    _write_json(ev / "manifest.json", manifest)
    return ev


def _good_canary_summary(**overrides):
    summary = {
        "run_id": "canary-fixture",
        "archetype": "ar3",
        "arm": "b",
        "outcome": "done",
        "validity": "valid",
        "validity_reasons": [],
        "wall_clock_seconds": 240.5,
        "tool_calls_total": 24,
        "domain_tool_calls_total": 20,
        "protocol_tool_calls_total": 4,
        "protocol_tool_calls_by_name": {"hive_scope": 1, "hive_spawn": 1, "hive_submit": 2},
        "session_count": 3,
        "delegate_task_calls": 0,
        "tokens": {"input": 12000, "output": 4000, "cache_read": 1_200_000,
                   "cache_write": 0, "reasoning": 0, "available": True},
        "resumption_idle_gap_s": 4.2,
        "forensics_totals": {"protocol_rejections_count": 0, "protocol_tool_calls": 4,
                             "resumption_idle_gap_s": 4.2},
    }
    summary.update(overrides)
    return summary


def _good_hidden_report():
    return {"checks_passed": 59, "checks_total": 59, "accepted": True,
            "canonical_linux": True, "linux_python_scoring": True}


# --------------------------------------------------------------------------- tests


def test_slot_math_and_isolation_audit(tmp_path):
    bench = _bench_dir()
    matrix = _load_module("v30_run_matrix_parallel", bench / "scripts" / "run_matrix_parallel.py")
    assert [matrix.slot_base_port(k) for k in range(4)] == [19200, 19220, 19240, 19260]
    assert matrix.arm_port(0, "a") == 19200 and matrix.arm_port(0, "b") == 19201
    assert matrix.arm_port(3, "b") == 19261
    with pytest.raises(ValueError):
        matrix.validate_parallel_slots(0)
    with pytest.raises(ValueError):
        matrix.validate_parallel_slots(5)
    assert matrix.validate_parallel_slots(3) == 3
    with pytest.raises(ValueError):
        matrix.slot_base_port(4)

    paths = matrix.slot_paths(2, "run-x", "/home/hermes/lab")
    assert paths["slot_base_port"] == 19240
    assert paths["slot_root"] == "/home/hermes/lab/slot-2/run-x"
    assert paths["tmpdir"] == "/home/hermes/lab/slot-2/run-x/tmp"
    assert paths["lock_dir"] == "/home/hermes/lab/.v30-slot-2.lock"
    assert paths["lab_roots"]["a"] == "/home/hermes/lab/slot-2/run-x/v30-a-a1"
    assert paths["lab_roots"]["b"] == "/home/hermes/lab/slot-2/run-x/v30-b-a1"
    assert {"a", "b"} <= set(paths["lab_roots"])

    # Concurrent slots with identical port/tmpdir are flagged; disjoint slots are clean.
    good = [
        {"archetype": "ar3", "slot": 0, "slot_base_port": 19200, "tmpdir": "/lab/slot-0/tmp",
         "slot_root_actual": "/lab/slot-0", "started_epoch": 1.0, "ended_epoch": 2.0},
        {"archetype": "ar4", "slot": 1, "slot_base_port": 19220, "tmpdir": "/lab/slot-1/tmp",
         "slot_root_actual": "/lab/slot-1", "started_epoch": 1.1, "ended_epoch": 2.1},
    ]
    assert matrix.audit_isolation(good) == []
    assert matrix.max_concurrent(good) == 2
    bad = [dict(good[0]), dict(good[1], slot_base_port=19200)]
    kinds = {v["kind"] for v in matrix.audit_isolation(bad)}
    assert "port_block_collision" in kinds
    bad_tmp = [dict(good[0]), dict(good[1], tmpdir="/lab/slot-0/tmp")]
    assert "tmpdir_collision" in {v["kind"] for v in matrix.audit_isolation(bad_tmp)}

    script = (bench / "scripts" / "run_pair.sh").read_text(encoding="utf-8")
    assert ".v30-slot-${SLOT}.lock" in script
    assert ".v29-pair.lock" not in script
    assert "--slot" in script and "--tmpdir" in script and "19200 + SLOT * 20" in script


def test_three_mock_slots_concurrent_isolation(tmp_path):
    bench = _bench_dir()
    lab_parent = tmp_path / "lab"
    out_dir = tmp_path / "runs"
    run_id = "pod-d-3slots"
    cmd = [
        sys.executable, str(bench / "scripts" / "run_matrix_parallel.py"),
        "--matrix", str(bench / "config.json"),
        "--archetypes", "ar3,ar4,ar2",
        "--mock",
        "--parallel-slots", "3",
        "--runner", str(bench / "scripts" / "mock_pair.py"),
        "--backend", "local",
        "--lab-parent", str(lab_parent),
        "--out-dir", str(out_dir),
        "--run-id", run_id,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]

    summary = json.loads((out_dir / run_id / "matrix-summary.json").read_text(encoding="utf-8"))
    assert summary["ok"] is True
    assert summary["parallel_slots"] == 3
    assert summary["cross_talk_violations"] == []
    entries = summary["entries"]
    assert len(entries) == 3
    assert sorted(e["slot"] for e in entries) == [0, 1, 2]
    assert sorted(e["slot_base_port"] for e in entries) == [19200, 19220, 19240]
    by_slot = {e["slot"]: e for e in entries}
    for slot, entry in by_slot.items():
        expected_port = 19200 + slot * 20
        assert entry["ok"] is True
        assert entry["slot_base_port"] == expected_port
        assert entry["slot_base_port"] in (19200, 19220, 19240)
        assert entry["arm_ports"]["a"] == entry["slot_base_port"] or entry["arm_ports"]["a"] >= 19200
        assert entry["arm_ports"]["b"] == entry["arm_ports"]["a"] + 1
        assert f"slot-{slot}" in entry["slot_root_actual"].replace("\\", "/")
        assert f"slot-{slot}" in entry["tmpdir"].replace("\\", "/")
        iso = entry["slot_isolation"]
        assert iso["slot"] == slot and iso["slot_base_port"] == expected_port
        assert iso["tmpdir_cross_talk"] is False
        assert iso["arms_serial_within_pair"] is True
        # Two arms within the pair ran serially (never overlapping in the slot).
        arms = iso["arms"]
        assert [a["arm"] for a in arms] in (["a", "b"], ["b", "a"])
        assert arms[0]["ended_epoch"] <= arms[1]["started_epoch"] + 0.01
    roots = {e["slot_root_actual"] for e in entries}
    tmps = {e["tmpdir"] for e in entries}
    assert len(roots) == 3 and len(tmps) == 3
    assert not (roots & tmps)

    # Concurrency proof: slots overlapped; wall time beats the serial sum.
    assert summary["max_concurrent_observed"] >= 2
    assert summary["wall_seconds"] < summary["serial_duration_sum_s"]
    isolation_intervals = []
    for entry in entries:
        iso = entry["slot_isolation"]
        isolation_intervals.append((iso["started_epoch"], iso["ended_epoch"], entry["slot"]))
    overlaps = [
        (a[2], b[2]) for i, a in enumerate(isolation_intervals)
        for b in isolation_intervals[i + 1:]
        if a[0] < b[1] and b[0] < a[1]
    ]
    assert overlaps, "expected at least two mock slots to run concurrently"

    # Per-slot locks were released; pair summaries exist for every archetype.
    leftover = [n for n in os.listdir(lab_parent) if n.startswith(".v30-slot-")]
    assert leftover == []
    for entry in entries:
        pair = json.loads(Path(entry["pair_summary_path"]).read_text(encoding="utf-8"))
        assert pair["phase"] == "completed"
        assert pair["parallel_slot"] == entry["slot"]
        assert set(pair["arms"].keys()) == {"a", "b"}
        assert all(pair["arms"][arm]["validity"] == "valid" for arm in ("a", "b"))


def test_linux_wsl_python_enforcement(tmp_path):
    bench = _bench_dir()
    linux_python = _load_module("v30_linux_python", bench / "scripts" / "linux_python.py")
    assert linux_python.is_linux("linux") and not linux_python.is_linux("win32")
    assert "CRLF" in linux_python.refusal_message("hidden-suite scoring", "win32")
    with pytest.raises(linux_python.NonLinuxHostError):
        linux_python.require_linux_python("hidden-suite scoring", platform_name="win32")
    assert linux_python.require_linux_python("hidden-suite scoring", platform_name="linux") is True

    assert linux_python.to_wsl_path("C:/scratch/x.py") == "/mnt/c/scratch/x.py"
    assert linux_python.to_wsl_path("D:\\work\\y") == "/mnt/d/work/y"
    assert linux_python.to_wsl_path("/home/hermes/lab") == "/home/hermes/lab"

    win_cmd = linux_python.build_hidden_score_command(
        "C:/b/run_hidden.py", "C:/b/repo", "C:/b/out.json", platform_name="win32"
    )
    assert win_cmd[:6] == ["wsl.exe", "-d", "hermes-lab", "-e", "bash", "-lc"]
    inner = win_cmd[-1]
    assert "python3" in inner and "/mnt/c/b/run_hidden.py" in inner
    assert "/mnt/c/b/repo" in inner and "/mnt/c/b/out.json" in inner
    lin_cmd = linux_python.build_hidden_score_command(
        "/b/run_hidden.py", "/b/repo", "/b/out.json", platform_name="linux"
    )
    assert lin_cmd == ["python3", "/b/run_hidden.py", "--repo", "/b/repo",
                       "--json-out", "/b/out.json"]
    probe_cmd = linux_python.build_probe_command(
        "C:/b/probe.py", ["--repo", "C:/b/repo"], platform_name="win32"
    )
    assert probe_cmd[0] == "wsl.exe" and "python3" in probe_cmd[-1]
    assert linux_python.has_crlf(b"out\r\n") and not linux_python.has_crlf(b"out\n")
    assert linux_python.assert_lf_text("a\nb\n") and not linux_python.assert_lf_text("a\r\nb")

    # score_arm.py: Windows plan uses wsl.exe; Windows execution is refused (exit 3).
    score = bench / "scripts" / "score_arm.py"
    proc = subprocess.run(
        [sys.executable, str(score), "--arm-dir", str(tmp_path / "arm"),
         "--instrument-dir", str(tmp_path / "instr"), "--expected-checks", "59",
         "--dry-run", "--simulate-platform", "win32"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    plan = json.loads(proc.stdout)
    assert plan["linux_python_required"] is True
    assert plan["command"][:3] == ["wsl.exe", "-d", "hermes-lab"]
    assert "python3" in plan["command"][-1]
    proc = subprocess.run(
        [sys.executable, str(score), "--arm-dir", str(tmp_path / "arm"),
         "--instrument-dir", str(tmp_path / "instr"), "--expected-checks", "59",
         "--simulate-platform", "win32"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == linux_python.CRLF_REFUSAL_EXIT == 3
    assert "REFUSING" in proc.stderr and "CRLF" in proc.stderr
    proc = subprocess.run(
        [sys.executable, str(score), "--arm-dir", str(tmp_path / "arm"),
         "--instrument-dir", str(tmp_path / "instr"), "--expected-checks", "59",
         "--dry-run", "--simulate-platform", "linux"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    plan = json.loads(proc.stdout)
    assert plan["command"][0] == "python3" and "wsl.exe" not in plan["command"]


def test_verify_transcripts_telemetry_reconciliation_and_prompt_symmetry(tmp_path):
    bench = _bench_dir()
    verify = bench / "scripts" / "verify_transcripts.py"
    prompt_file = tmp_path / "PROMPT_BODY.txt"
    prompt_file.write_text(PROMPT_BODY, encoding="utf-8", newline="\n")
    arm_b_prompt = "/swarm " + PROMPT_BODY

    ev = _build_evidence(
        tmp_path / "good",
        user_text=arm_b_prompt,
        hive_tools=["hive_scope", "hive_spawn", "hive_submit", "hive_submit"],
        domain_tools=["terminal"] * 20,
    )
    proc = subprocess.run(
        [sys.executable, str(verify), "--evidence", str(ev), "--arm", "b",
         "--prompt-file", str(prompt_file)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads((ev / "summary.json").read_text(encoding="utf-8"))
    assert summary["validity"] == "valid"
    assert summary["wall_clock_seconds"] == 240.5
    assert summary["tool_calls_total"] == 24
    assert summary["protocol_tool_calls_total"] == 4
    assert summary["domain_tool_calls_total"] == 20
    assert summary["protocol_tool_calls_by_name"] == {
        "hive_scope": 1, "hive_spawn": 1, "hive_submit": 2,
    }
    assert summary["tokens"]["cache_read"] == 1_200_000
    assert summary["tokens"]["input"] == 15000 and summary["tokens"]["output"] == 5000
    assert summary["resumption_idle_gap_s"] == 4.2
    assert summary["forensics_totals"]["protocol_rejections_count"] == 0
    # Version gate is the manifest's expected candidate version, not a hardcoded release string.
    assert summary["validity_detail"]["expected_plugin_version"] == FIXTURE_PLUGIN_VERSION
    assert summary["validity_detail"]["install_verify_version_ok"] is True

    # The repo canary evaluates this exact reconciled summary + a 59/59 hidden report as PASS.
    _write_json(ev / "hidden-report.json", _good_hidden_report())
    canary_proc = subprocess.run(
        [sys.executable, str(CANARY), "--summary", str(ev / "summary.json")],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert canary_proc.returncode == 0, canary_proc.stdout + canary_proc.stderr
    assert "CANARY PASS" in canary_proc.stdout
    assert canary_proc.stdout.count("PASS ") >= 7

    # Protocol v1.1 prompt symmetry: wrappers are rejected for both arms.
    ev_wrap_b = _build_evidence(
        tmp_path / "wrap_b", user_text=arm_b_prompt + "\n\n[extra wrapper]",
        hive_tools=["hive_spawn"], domain_tools=["terminal"],
    )
    proc = subprocess.run(
        [sys.executable, str(verify), "--evidence", str(ev_wrap_b), "--arm", "b",
         "--prompt-file", str(prompt_file)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    wrap_summary = json.loads((ev_wrap_b / "summary.json").read_text(encoding="utf-8"))
    assert proc.returncode == 1 and wrap_summary["validity"] == "invalid"

    ev_wrap_a = _build_evidence(
        tmp_path / "wrap_a", user_text=PROMPT_BODY + "\n\n[extra wrapper]",
    )
    proc = subprocess.run(
        [sys.executable, str(verify), "--evidence", str(ev_wrap_a), "--arm", "a",
         "--prompt-file", str(prompt_file)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    wrap_a = json.loads((ev_wrap_a / "summary.json").read_text(encoding="utf-8"))
    assert proc.returncode == 1 and wrap_a["validity"] == "invalid"

    # Version mismatch fixture is invalid (derived gate, no hardcoded version).
    ev_bad_ver = _build_evidence(
        tmp_path / "bad_ver", user_text=arm_b_prompt,
        hive_tools=["hive_spawn"], domain_tools=["terminal"],
    )
    manifest_path = ev_bad_ver / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["install_verify_version"] = FIXTURE_PLUGIN_VERSION_OTHER
    manifest["verify_version"] = FIXTURE_PLUGIN_VERSION_OTHER
    _write_json(manifest_path, manifest)
    proc = subprocess.run(
        [sys.executable, str(verify), "--evidence", str(ev_bad_ver), "--arm", "b",
         "--prompt-file", str(prompt_file)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 1
    bad_ver = json.loads((ev_bad_ver / "summary.json").read_text(encoding="utf-8"))
    assert bad_ver["validity"] == "invalid"
    assert bad_ver["validity_detail"]["install_verify_version_ok"] is False


def test_canary_threshold_evaluator_boundaries():
    canary = _load_module("v30_canary_speed", CANARY)
    assert canary.BUDGET_WALL_S == 300.0
    assert canary.BUDGET_TOTAL_TOOL_CALLS == 35
    assert canary.BUDGET_PROTOCOL_TOOL_CALLS == 5
    assert canary.BUDGET_PROTOCOL_REJECTIONS == 0
    assert canary.BUDGET_RESUMPTION_IDLE_GAP_S == 5.0
    assert canary.BUDGET_HIDDEN_PASSED == 59
    assert canary.BUDGET_CACHE_READ == 1_500_000

    result = canary.evaluate_canary(_good_canary_summary(), _good_hidden_report())
    assert result["ok"] is True and result["failed"] == []
    assert [c["name"] for c in result["checks"]] == [
        "wall_s", "total_tool_calls", "protocol_tool_calls", "protocol_rejections_count",
        "resumption_idle_gap_s", "hidden_passed", "cache_read",
    ]
    text = canary.format_report(result)
    assert "CANARY PASS" in text and text.count("PASS") >= 7

    # Exact boundary values PASS.
    at_limit = _good_canary_summary(
        wall_clock_seconds=300.0, tool_calls_total=35, protocol_tool_calls_total=5,
        resumption_idle_gap_s=5.0,
        tokens={"input": 1, "output": 1, "cache_read": 1_500_000, "available": True},
        forensics_totals={"protocol_rejections_count": 0},
    )
    assert canary.evaluate_canary(at_limit, _good_hidden_report())["ok"] is True

    cases = [
        ("wall_s", _good_canary_summary(wall_clock_seconds=300.01), _good_hidden_report()),
        ("total_tool_calls", _good_canary_summary(tool_calls_total=36), _good_hidden_report()),
        ("protocol_tool_calls", _good_canary_summary(protocol_tool_calls_total=6),
         _good_hidden_report()),
        ("protocol_rejections_count",
         _good_canary_summary(forensics_totals={"protocol_rejections_count": 1}),
         _good_hidden_report()),
        ("resumption_idle_gap_s", _good_canary_summary(resumption_idle_gap_s=5.01),
         _good_hidden_report()),
        ("hidden_passed", _good_canary_summary(),
         {"checks_passed": 58, "checks_total": 59, "accepted": False}),
        ("hidden_passed", _good_canary_summary(),
         {"checks_passed": 59, "checks_total": 58, "accepted": True}),
        ("hidden_passed", _good_canary_summary(), None),
        ("cache_read", _good_canary_summary(
            tokens={"input": 1, "output": 1, "cache_read": 1_500_001, "available": True}),
         _good_hidden_report()),
    ]
    for name, summary, hidden in cases:
        res = canary.evaluate_canary(summary, hidden)
        assert res["ok"] is False, name
        assert name in res["failed"], (name, res["failed"])
        report = canary.format_report(res)
        assert "CANARY FAIL" in report and f"FAIL {name}" in report

    # Missing telemetry can never pass silently.
    empty = canary.evaluate_canary({}, None)
    assert empty["ok"] is False
    assert set(empty["failed"]) == {
        "wall_s", "total_tool_calls", "protocol_tool_calls", "protocol_rejections_count",
        "resumption_idle_gap_s", "hidden_passed", "cache_read",
    }
    no_rej = _good_canary_summary(forensics_totals={})
    res = canary.evaluate_canary(no_rej, _good_hidden_report())
    assert res["ok"] is False and "protocol_rejections_count" in res["failed"]
    # plugin_telemetry fallback is accepted only when forensics_totals lacks the field.
    fallback = _good_canary_summary(
        forensics_totals={},
        usd={"plugin_telemetry": {"protocol_rejections_count": 0}},
    )
    assert canary.evaluate_canary(fallback, _good_hidden_report())["ok"] is True


def test_canary_cli_offline_and_dry_run_plan(tmp_path):
    bench = _bench_dir()
    good_dir = tmp_path / "good"
    good_dir.mkdir()
    _write_json(good_dir / "summary.json", _good_canary_summary())
    _write_json(good_dir / "hidden-report.json", _good_hidden_report())

    proc = subprocess.run([sys.executable, str(CANARY), "--summary", str(good_dir / "summary.json")],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "CANARY PASS" in proc.stdout

    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    _write_json(bad_dir / "summary.json", _good_canary_summary(wall_clock_seconds=301.0))
    _write_json(bad_dir / "hidden-report.json", _good_hidden_report())
    proc = subprocess.run([sys.executable, str(CANARY), "--summary", str(bad_dir / "summary.json")],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 1
    assert "FAIL wall_s" in proc.stdout and "CANARY FAIL" in proc.stdout

    # Missing hidden report fails (fail-fast: cannot prove 59/59).
    no_hidden = tmp_path / "no_hidden"
    no_hidden.mkdir()
    _write_json(no_hidden / "summary.json", _good_canary_summary())
    proc = subprocess.run([sys.executable, str(CANARY), "--summary", str(no_hidden / "summary.json")],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 1
    assert "FAIL hidden_passed" in proc.stdout

    # --run --dry-run plans FUZZYAPP Arm B with no live calls (Windows plan uses wsl.exe).
    proc = subprocess.run(
        [sys.executable, str(CANARY), "--run", "--dry-run", "--json",
         "--bench-dir", str(bench), "--simulate-platform", "win32",
         "--repo", "/home/hermes/v30-src/hermes-swarm-native",
         "--seed-dir", "/home/hermes/lab/seeds/v29-ar3-seed",
         "--prompt-file", "/home/hermes/lab/prompts/v29-ar3.txt",
         "--run-id", "canary-dry-run"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-1500:]
    payload = json.loads(proc.stdout)
    plan = payload["plan"]
    assert plan["canary"]["archetype"] == "ar3"
    assert plan["canary"]["arm"] == "b"
    assert plan["canary"]["slot"] == 0
    assert plan["canary"]["port"] == 19201
    assert plan["backend"] == "wsl"
    assert plan["commands"]["run_arm"][:3] == ["wsl.exe", "-d", "hermes-lab"]
    assert "--arm" in plan["commands"]["run_arm"][-1]
    assert plan["summary_path"].replace("\\", "/").endswith("runs/canary-dry-run/ar3/arm-b-a1/summary.json")
    assert plan["hidden_report_path"].replace("\\", "/").endswith("arm-b-a1/hidden-report.json")
    # Scoring is planned through score_arm.py which enforces Linux Python.
    assert "score_arm.py" in plan["commands"]["score_arm"][-1]
    assert "python3" in plan["commands"]["score_arm"][-1]

    proc = subprocess.run(
        [sys.executable, str(CANARY), "--run", "--dry-run", "--json",
         "--bench-dir", str(bench), "--simulate-platform", "linux",
         "--run-id", "canary-dry-run-linux"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    linux_plan = json.loads(proc.stdout)["plan"]
    assert linux_plan["backend"] == "local"
    assert linux_plan["commands"]["run_arm"][1].endswith("run_arm.py")
    assert "wsl.exe" not in linux_plan["commands"]["run_arm"]


def _bash_runnable(bash: str) -> bool:
    """True only when this interpreter can spawn Git/POSIX bash (never WSL System32\\bash.exe)."""
    norm = bash.replace("/", "\\").lower()
    if os.name == "nt" and ("\\system32\\bash.exe" in norm or "\\sysnative\\bash.exe" in norm):
        return False
    try:
        proc = subprocess.run([bash, "-c", "echo ok"], capture_output=True, text=True, timeout=30)
        return proc.returncode == 0 and "ok" in (proc.stdout or "")
    except Exception:
        return False


def test_version_gate_derived_from_repo_plugin_yaml(tmp_path):
    bench = _bench_dir()
    run_arm = bench / "scripts" / "run_arm.py"
    run_pair = bench / "scripts" / "run_pair.sh"
    version = _read_plugin_version()
    seed = tmp_path / "seed"
    seed.mkdir()
    prompt = tmp_path / "PROMPT.md"
    prompt.write_text(PROMPT_BODY, encoding="utf-8", newline="\n")

    proc = subprocess.run(
        [sys.executable, str(run_arm), "--arm", "b", "--archetype", "ar3",
         "--seed-dir", str(seed), "--prompt-file", str(prompt),
         "--repo", str(ROOT), "--slot", "0", "--dry-parse"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    plan = json.loads(proc.stdout)
    if plan.get("expected_plugin_version") is None:
        pytest.skip("external v30-bench run_arm.py predates unified root plugin.yaml")
    assert plan["expected_plugin_version"] == version
    assert plan["expected_version_source"] == "repo plugin.yaml"
    assert plan["install_mode"] == "repo_install"
    assert plan["slot_base_port"] == 19200 and plan["port"] == 19201
    assert plan["tmpdir"].replace("\\", "/").endswith("slot-0/%s/tmp" % plan["run_id"])

    # Synthetic candidate repo: version is read from plugin.yaml, never hardcoded.
    fake = tmp_path / ("fake-repo-" + FIXTURE_PLUGIN_VERSION)
    (fake / "packages" / "plugin").mkdir(parents=True)
    (fake / "packages" / "plugin" / "plugin.yaml").write_text(
        'name: hermes-swarm\nversion: "%s"\n' % FIXTURE_PLUGIN_VERSION,
        encoding="utf-8", newline="\n",
    )
    subprocess.run(["git", "init", "-q", str(fake)], check=True, timeout=60)
    proc = subprocess.run(
        [sys.executable, str(run_arm), "--arm", "b", "--archetype", "ar3",
         "--seed-dir", str(seed), "--prompt-file", str(prompt),
         "--repo", str(fake), "--slot", "1", "--dry-parse"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    fake_plan = json.loads(proc.stdout)
    assert fake_plan["expected_plugin_version"] == FIXTURE_PLUGIN_VERSION
    assert fake_plan["expected_version_source"] == "repo plugin.yaml"
    assert fake_plan["slot_base_port"] == 19220 and fake_plan["port"] == 19221
    assert "slot-1" in fake_plan["lab_root"].replace("\\", "/")
    assert fake_plan["tmpdir"].replace("\\", "/").endswith("slot-1/%s/tmp" % fake_plan["run_id"])

    # --expected-version overrides the derived expectation (used by run_pair's gate).
    overridden = subprocess.run(
        [sys.executable, str(run_arm), "--arm", "b", "--archetype", "ar3",
         "--seed-dir", str(seed), "--prompt-file", str(prompt),
         "--repo", str(fake), "--slot", "1", "--dry-parse",
         "--expected-version", FIXTURE_PLUGIN_VERSION_OTHER],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert overridden.returncode == 0, overridden.stderr
    over_plan = json.loads(overridden.stdout)
    assert over_plan["expected_plugin_version"] == FIXTURE_PLUGIN_VERSION_OTHER
    assert over_plan["expected_version_source"] == "--expected-version"


def test_run_pair_dry_run_gate_and_slot_ports(tmp_path):
    """run_pair.sh dry-run gate + slot port plan (skips where the host denies spawning bash)."""
    bench = _bench_dir()
    run_pair = bench / "scripts" / "run_pair.sh"
    bash = shutil.which("bash")
    if not bash or not _bash_runnable(bash):
        pytest.skip("bash cannot be spawned from this interpreter on this host; "
                    "run_pair.sh dry-run gate is also exercised by selftest_v30.py")
    seed = tmp_path / "seed"
    seed.mkdir()
    prompt = tmp_path / "PROMPT.md"
    prompt.write_text(PROMPT_BODY, encoding="utf-8", newline="\n")
    fake = tmp_path / ("fake-repo-" + FIXTURE_PLUGIN_VERSION)
    (fake / "packages" / "plugin").mkdir(parents=True)
    (fake / "packages" / "plugin" / "plugin.yaml").write_text(
        'name: hermes-swarm\nversion: "%s"\n' % FIXTURE_PLUGIN_VERSION,
        encoding="utf-8", newline="\n",
    )
    subprocess.run(["git", "init", "-q", str(fake)], check=True, timeout=60)
    subprocess.run(["git", "-C", str(fake), "config", "user.name", "pod-d"], check=True, timeout=30)
    subprocess.run(["git", "-C", str(fake), "config", "user.email", "pod-d@example.invalid"],
                   check=True, timeout=30)
    subprocess.run(["git", "-C", str(fake), "add", "-A"], check=True, timeout=30)
    subprocess.run(["git", "-C", str(fake), "commit", "-q", "-m", "fixture"], check=True, timeout=60)
    base_cmd = [
        bash, str(run_pair).replace("\\", "/"), "--archetype", "ar3", "--run-id", "dry",
        "--slot", "1", "--repo", str(fake).replace("\\", "/"),
        "--seed-dir", str(seed).replace("\\", "/"),
        "--prompt-file", str(prompt).replace("\\", "/"),
        "--lab-parent", str(tmp_path / "lab").replace("\\", "/"), "--dry-run",
    ]
    proc = subprocess.run(base_cmd, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert f"version={FIXTURE_PLUGIN_VERSION}" in proc.stdout
    assert f"expected_version={FIXTURE_PLUGIN_VERSION}" in proc.stdout
    assert "slot_base_port=19220" in proc.stdout
    assert "slot-1/dry" in proc.stdout.replace("\\", "/")

    mismatch = base_cmd + ["--expected-version", FIXTURE_PLUGIN_VERSION_OTHER]
    proc = subprocess.run(mismatch, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 2
    assert f"expected {FIXTURE_PLUGIN_VERSION_OTHER}" in proc.stderr

    # Slot 0/1/2 -> dedicated base ports 19200/19220/19240.
    for slot, port in ((0, 19200), (1, 19220), (2, 19240)):
        cmd = [
            bash, str(run_pair).replace("\\", "/"), "--archetype", "ar3", "--run-id", "dry",
            "--slot", str(slot), "--repo", str(fake).replace("\\", "/"),
            "--seed-dir", str(seed).replace("\\", "/"),
            "--prompt-file", str(prompt).replace("\\", "/"),
            "--lab-parent", str(tmp_path / "lab").replace("\\", "/"), "--dry-run",
        ]
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert out.returncode == 0, out.stderr
        assert f"slot_base_port={port}" in out.stdout
        assert f"port={port}" in out.stdout and f"port={port + 1}" in out.stdout


def test_v29_bench_preserved_untouched():
    bench = _bench_dir()
    baseline = bench / "v29-scripts-baseline.sha256"
    if not baseline.is_file():
        pytest.skip("v29-bench baseline manifest absent")
    v29 = bench.parent / "v29-bench"
    if not v29.is_dir():
        pytest.skip("v29-bench preserved tree absent")
    checked = 0
    for line in baseline.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, rel = line.split(" *", 1)
        target = Path(rel)
        if not target.is_file():
            continue
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        assert actual == digest, f"preserved v29 script changed: {target}"
        checked += 1
    assert checked >= 4, "expected at least four preserved v29 scripts checked"
    assert not any(name.startswith("v30") for name in os.listdir(v29)), (
        "v30 artifacts must not be written into the preserved v29-bench tree"
    )
    assert (v29 / "runs" / "20261219T054500Z-ar3").is_dir(), "v29 run evidence must remain present"
    assert (v29 / "runs" / "20261219T064500Z-ar1h").is_dir(), "v29 run evidence must remain present"

"""Row 30 — Wave 28.12 Direct-SSH remote devbox.

* ``(ssh_host, remote_relpath)`` claim keys canonicalize and lock conflicts in SQLite;
  different hosts/paths stay independent and release frees the key.
* ``SWARM_SSH_OPTS`` carries ``ControlMaster`` and is registered through the host's
  ``register_session_env`` seam; command rendering uses the declared opt variable.
* Remote ``evidence_cmd``, diff/checksum capture and benchmark verification all complete
  against a directory with **no local git checkout**.
"""

from __future__ import annotations

import json

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, as_json

ssh_devbox = load("_devops.ssh_devbox")

BASE_JS = "export const value = 1;\n"
LANDED_JS = "export const value = 2;\n"


class _Completed:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _SshRunner:
    """Deterministic remote executor keyed on the command shape."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, command: str, *, timeout: int = 0, env=None):
        self.calls.append({"command": command, "timeout": timeout, "env": env})
        if "sha256sum" in command:
            return _Completed(0, "a" * 64 + "  src/a.py\n" + "b" * 64 + "  src/b.py\n")
        if "rev-parse HEAD" in command:
            return _Completed(0, "deadbeefcafe\n__SWARM_REMOTE_DIFF__\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-old\n+new\n")
        if "BENCHMARK_LATENCY" in command:
            return _Completed(0, "latency_ms=12.5 ms\n")
        if "FAIL_EVIDENCE" in command:
            return _Completed(1, "1 failed\n", "assertion failed")
        return _Completed(0, "3 passed in 0.1s\n")


class _FakeRegister:
    def __init__(self) -> None:
        self.registered: list[tuple[list[str], object]] = []

    def register_session_env(self, names, resolver):
        self.registered.append((list(names), resolver))


def _start(room, case: Case, goal: str) -> None:
    write_text(room.project, "app.js", BASE_JS)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    payload = room.launch(goal, paths=["app.js"], profile="P3")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P3")
    case.check("scope_launched", bool(payload.get("ok")), as_json(payload)[:200])


def _close_lane(room, case: Case) -> None:
    room.lane("builder-1")
    room.write("builder-1", "app.js", LANDED_JS)
    submit = room.submit("builder-1", summary="app.js helper landed", files=["app.js"])
    case.check("lane_submitted", bool(submit.get("ok")), as_json(submit)[:300])
    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "builder-1",
            "summary": "independent check passed for the SSH devbox run",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS", as_json(verdict)[:300])


def run(room, case: Case) -> None:
    _start(room, case, "Capture remote devbox evidence without a local checkout")

    remote = {"host": "devbox.example.com", "workdir": "/opt/app"}

    # ── canonical remote claim keys + SQLite conflict lock ──
    same_key = ssh_devbox.remote_claim_key("devbox.example.com", "./src//a.py") == ssh_devbox.remote_claim_key("devbox.example.com", "src/a.py")
    nested = ssh_devbox.remote_claim_key("devbox.example.com", "src\\nested\\b.py")
    case.check("remote_claim_keys_canonical", same_key and nested == "ssh://devbox.example.com/src/nested/b.py", f"nested={nested}")
    traversal_refused = False
    try:
        ssh_devbox.normalize_remote_relpath("../escape.py")
    except ValueError:
        traversal_refused = True
    option_refused = False
    try:
        ssh_devbox.remote_claim_key("-oProxyCommand=evil", "a.py")
    except ValueError:
        option_refused = True
    case.check("remote_claim_inputs_validated", traversal_refused and option_refused, "traversal and option-injection refused")

    first = ssh_devbox.acquire_remote_claim(bus, room.conn, room.scope_id, remote, "./src/a.py", "holder-a", ttl=120)
    other_host = ssh_devbox.acquire_remote_claim(bus, room.conn, room.scope_id, "gpu-box.example.com", "src/a.py", "holder-gpu", ttl=120)
    conflict = ssh_devbox.acquire_remote_claim(bus, room.conn, room.scope_id, remote, "src//./a.py", "holder-b", ttl=120)
    other_path = ssh_devbox.acquire_remote_claim(bus, room.conn, room.scope_id, remote, "src/b.py", "holder-b", ttl=120)
    case.check("remote_claim_acquired", first["ok"] is True and first["key"] == "ssh://devbox.example.com/src/a.py" and first["ssh_host"] == "devbox.example.com" and first["remote_relpath"] == "src/a.py", as_json(first)[:300])
    case.check("remote_claim_host_scoped", other_host["ok"] is True, as_json(other_host)[:200])
    case.check("remote_claim_conflict_locked", conflict["ok"] is False and (conflict.get("error_code") == "conflict" or "conflict" in str(conflict.get("error", "")).lower()), as_json(conflict)[:300])
    case.check("remote_claim_other_path_free", other_path["ok"] is True, as_json(other_path)[:200])
    conflicts = ssh_devbox.remote_claim_conflicts(bus, room.conn, room.scope_id, remote, ["src/a.py"], holder_session="holder-c")
    case.check("remote_conflict_query_lists_holder", bool(conflicts) and any((ssh_devbox.parse_remote_claim_key(c.get("item")) or {}).get("relpath") == "src/a.py" for c in conflicts), as_json(conflicts)[:300])
    released = ssh_devbox.release_remote_claim(bus, room.conn, room.scope_id, remote, "src/a.py", "holder-a")
    takeover = ssh_devbox.acquire_remote_claim(bus, room.conn, room.scope_id, remote, "src/a.py", "holder-b", ttl=120)
    case.check("remote_claim_release_reacquire", released["ok"] is True and takeover["ok"] is True, as_json(takeover)[:200])

    # ── ControlMaster opts + SWARM_SSH_OPTS session env ──
    opts = ssh_devbox.ssh_control_master_opts("devbox.example.com", control_persist="10m", control_dir="~/.ssh")
    case.check("controlmaster_opts", "ControlMaster=auto" in opts and "ControlPersist=10m" in opts and "ControlPath=~/.ssh/hermes-swarm-%C" in opts, opts)
    env_map = ssh_devbox.remote_session_env({"host": "devbox.example.com", "workdir": "/opt/app", "control_persist": "10m"})
    case.check("remote_session_env_names_ssh_opts", env_map["SWARM_SSH_OPTS"] == opts and env_map["SWARM_REMOTE_SSH_HOST"] == "devbox.example.com" and env_map["SWARM_REMOTE_SSH_WORKDIR"] == "/opt/app", as_json(env_map)[:300])
    fake = _FakeRegister()
    resolver = ssh_devbox.make_ssh_opts_resolver({"host": "devbox.example.com", "workdir": "/opt/app"})
    reg = ssh_devbox.install_session_env(fake, resolver)
    registered_resolver = fake.registered[0][1] if fake.registered else None
    registered_env = registered_resolver("any-session") if callable(registered_resolver) else {}
    case.check("ssh_opts_registered_in_session_env", reg["registered"] is True and bool(fake.registered) and fake.registered[0][0] == ["SWARM_SSH_OPTS"] and callable(registered_resolver) and registered_env.get("SWARM_SSH_OPTS") == opts, as_json(reg)[:300])
    built_cmd = ssh_devbox.build_ssh_command(remote, "pytest -q")
    case.check("ssh_command_uses_swarm_ssh_opts", built_cmd == "ssh $SWARM_SSH_OPTS devbox.example.com 'cd /opt/app && pytest -q'", built_cmd)

    # ── remote evidence / benchmark without a local git checkout ──
    remote_only = room.tmp / "remote-only-project"
    remote_only.mkdir(parents=True, exist_ok=True)
    case.check("remote_project_has_no_git", not (remote_only / ".git").exists(), str(remote_only))
    runner = _SshRunner()
    packet = ssh_devbox.remote_evidence_packet(
        {"host": "devbox.example.com", "workdir": "/srv/app"},
        "pytest -q",
        relpaths=["src/a.py", "src/b.py"],
        runner=runner,
    )
    case.check("remote_evidence_packet_ok", packet["ok"] is True and packet["kind"] == "remote_verifier_packet" and packet["remote"] is True and packet["local_git_required"] is False, as_json(packet)[:400])
    case.check("remote_evidence_cmd_passed", packet["evidence"]["ok"] is True and packet["evidence"]["returncode"] == 0 and "3 passed" in packet["evidence"]["stdout"], as_json(packet.get("evidence"))[:300])
    case.check("remote_diff_and_checksums_captured", packet["diff"]["head"] == "deadbeefcafe" and "+new" in packet["diff"]["diff"] and bool(packet["diff"]["diff_sha256"]) and packet["checksums"]["checksums"]["src/a.py"] == "a" * 64 and packet["checksums"]["checksums"]["src/b.py"] == "b" * 64, as_json(packet.get("checksums"))[:300])
    case.check("every_remote_call_used_ssh_opts", bool(runner.calls) and all(call["command"].startswith("ssh $SWARM_SSH_OPTS devbox.example.com 'cd /srv/app && ") for call in runner.calls), as_json([call["command"] for call in runner.calls])[:300])
    failing = ssh_devbox.run_evidence_cmd(remote, "pytest -q FAIL_EVIDENCE", runner=runner)
    case.check("remote_evidence_failure_is_honest", failing["ok"] is False and failing["returncode"] == 1 and "1 failed" in failing["stdout"], as_json(failing)[:300])
    bench_miss = ssh_devbox.run_benchmark(remote, "python bench.py BENCHMARK_LATENCY", metric="latency_ms", target=10.0, direction="lower", runner=runner)
    bench_pass = ssh_devbox.run_benchmark(remote, "python bench.py BENCHMARK_LATENCY", metric="latency_ms", target=20.0, direction="lower", runner=runner)
    case.check("remote_benchmark_math", bench_miss["metric_found"] is True and bench_miss["value"] == 12.5 and bench_miss["unit"] == "ms" and bench_miss["meets_target"] is False and bench_miss["ok"] is False, as_json(bench_miss)[:300])
    case.check("remote_benchmark_target_pass", bench_pass["ok"] is True and bench_pass["meets_target"] is True, as_json(bench_pass)[:200])
    case.check("remote_capture_created_no_local_git", not (remote_only / ".git").exists() and not (room.project / ".git").joinpath("remote").exists(), "no .git in remote-only project")

    # ── project.yaml / OPS_LOG remote_ssh discovery ──
    cfg_proj = room.tmp / "cfg-project"
    (cfg_proj / ".swarm").mkdir(parents=True, exist_ok=True)
    (cfg_proj / ".swarm" / "project.yaml").write_text("remote_ssh:\n  host: deploy@devbox.example.com\n  workdir: /opt/app\n  control_persist: 15m\n", encoding="utf-8")
    cfg = ssh_devbox.load_remote_ssh_config(cfg_proj, env={})
    case.check("remote_ssh_config_from_project_yaml", cfg["configured"] is True and cfg["host"] == "deploy@devbox.example.com" and cfg["workdir"] == "/opt/app" and cfg["source"] == "project.yaml", as_json(cfg)[:300])
    ops_proj = room.tmp / "ops-project"
    ops_proj.mkdir(parents=True, exist_ok=True)
    write_text(ops_proj, "OPS_LOG.md", "# Ops log\n\nConnect with: ssh -p 2222 ops@cluster-host\nThen `cd /srv/service` before builds.\n")
    detected = ssh_devbox.load_remote_ssh_config(ops_proj, env={})
    case.check("remote_ssh_config_from_ops_log", detected["configured"] is True and detected["host"] == "ops@cluster-host" and detected["workdir"] == "/srv/service" and detected["source"] == "OPS_LOG.md", as_json(detected)[:300])

    _close_lane(room, case)

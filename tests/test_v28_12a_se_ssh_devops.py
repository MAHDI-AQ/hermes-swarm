"""Wave 28.12 — Software Engineering, Direct-SSH Devbox & CI/DevOps core enforcers.

Hermetic tests: throwaway ``HERMES_HOME``/SQLite bus, temp project trees, injected runners;
zero LLM/network calls and zero local git repositories required for SSH capture.

| behaviour | test |
|---|---|
| canonical ``(ssh_host, remote_relpath)`` claim keys lock conflicts in SQLite | ``test_remote_claim_keys_are_canonical_and_lock_conflicts`` |
| SSH ``ControlMaster`` opts + ``SWARM_SSH_OPTS`` registration + command rendering | ``test_ssh_control_master_opts_and_session_env_registration`` |
| remote ``evidence_cmd``/diff/checksum/benchmark capture without local git | ``test_remote_evidence_packet_and_benchmark_without_local_git`` |
| ``remote_ssh`` project.yaml + OPS_LOG.md auto-detection | ``test_remote_ssh_config_from_project_yaml_and_ops_log`` |
| Red-first TDD gate requires failing base + test-tamper lock | ``test_red_first_tdd_gate_and_test_tamper_lock`` |
| symbol-coupling partitioner clusters imports/symbols deterministically | ``test_symbol_coupling_partitioner_groups_coupled_files`` |
| IaC plan allowed, apply/destroy staged to Outbox with plan diff | ``test_iac_guard_allows_plan_and_stages_mutations_to_outbox`` |
| Compose project/port lease + guaranteed ``down -v --remove-orphans`` | ``test_compose_project_port_lease_and_guaranteed_teardown`` |
| PR autopilot plans CI/conflict/review fixes without unapproved merge | ``test_pr_autopilot_plans_fixes_without_unapproved_auto_merge`` |
| seven editable SE/SRE workflow YAMLs normalize cleanly | ``test_v28_12_workflow_yamls_are_editable_and_valid`` |
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, load

bus = load("bus")
ssh_devbox = load("_devops.ssh_devbox")
iac_guard = load("_devops.iac_guard")
symbol_graph = load("_se.symbol_graph")
pr_autopilot = load("_se.pr_autopilot")
steps_dag = load("_bus.steps_dag")


# --------------------------------------------------------------------------- #
# fixtures / fakes
# --------------------------------------------------------------------------- #
@pytest.fixture()
def bus_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in (
        "HERMES_SWARM_PROJECT_STORAGE",
        "HERMES_SWARM_DATA_DIR",
        "HERMES_SWARM_DB",
        "HERMES_SWARM_DB_PATH",
        "HERMES_SWARM_BUS_DB",
        "SWARM_REMOTE_SSH_HOST",
        "SWARM_REMOTE_SSH_WORKDIR",
        "SWARM_REMOTE_SSH_CONTROL_PERSIST",
        "HERMES_SSH_HOST",
        "HERMES_SSH_WORKDIR",
    ):
        monkeypatch.delenv(var, raising=False)
    db = bus.db_path()
    conn = bus.connect(db, pooled=False)
    scope_id = "sw-2812"
    bus.scope_open(conn, root_swarm_id=scope_id, owner_session="owner-2812", tier="B", vision_anchor="Wave 28.12", scope_id=scope_id)
    try:
        yield {"conn": conn, "scope_id": scope_id, "db": db, "home": home}
    finally:
        try:
            conn.close()
        except Exception:
            pass
        try:
            bus.close_pooled(db)
        except Exception:
            pass


class _Completed:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _SshRunner:
    """Fake SSH runner keyed on the remote command shape."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, command: str, *, timeout: int = 0, env=None):
        self.calls.append({"command": command, "timeout": timeout, "env": env})
        if "sha256sum" in command:
            return _Completed(0, "a" * 64 + "  src/a.py\n" + "b" * 64 + "  src/b.py\n")
        if "rev-parse HEAD" in command:
            return _Completed(
                0,
                "deadbeefcafe\n__SWARM_REMOTE_DIFF__\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-old\n+new\n",
            )
        if "BENCHMARK_LATENCY" in command:
            return _Completed(0, "latency_ms=12.5 ms\n")
        if "BENCHMARK_MISSING" in command:
            return _Completed(0, "no numbers here\n")
        if "FAIL_EVIDENCE" in command:
            return _Completed(1, "1 failed\n", "assertion failed")
        return _Completed(0, "3 passed in 0.1s\n")


class _FakeRegister:
    def __init__(self) -> None:
        self.registered: list[tuple[list[str], object]] = []

    def register_session_env(self, names, resolver):
        self.registered.append((list(names), resolver))


# --------------------------------------------------------------------------- #
# Direct-SSH remote devbox
# --------------------------------------------------------------------------- #
def test_ssh_control_master_opts_and_session_env_registration():
    opts = ssh_devbox.ssh_control_master_opts("devbox.example.com", control_persist="10m", control_dir="~/.ssh")
    assert "ControlMaster=auto" in opts
    assert "ControlPersist=10m" in opts
    assert "ControlPath=~/.ssh/hermes-swarm-%C" in opts
    custom = ssh_devbox.ssh_control_master_opts("devbox", control_persist="30m", control_dir="/tmp/cm", port=2222, user="deploy")
    assert "ControlPersist=30m" in custom and "ControlPath=/tmp/cm/hermes-swarm-%C" in custom
    assert "Port=2222" in custom and "User=deploy" in custom
    with pytest.raises(ValueError):
        ssh_devbox.ssh_control_master_opts("bad host; rm -rf /")

    env = ssh_devbox.remote_session_env({"host": "devbox.example.com", "workdir": "/opt/app", "control_persist": "10m"})
    assert env["SWARM_SSH_OPTS"] == opts
    assert env["SWARM_REMOTE_SSH_HOST"] == "devbox.example.com"
    assert env["SWARM_REMOTE_SSH_WORKDIR"] == "/opt/app"

    fake = _FakeRegister()
    resolver = ssh_devbox.make_ssh_opts_resolver({"host": "devbox.example.com", "workdir": "/opt/app"})
    reg = ssh_devbox.install_session_env(fake, resolver)
    assert reg["registered"] is True
    assert fake.registered and fake.registered[0][0] == ["SWARM_SSH_OPTS"]
    registered_resolver = fake.registered[0][1]
    assert callable(registered_resolver)
    assert registered_resolver("any-session")["SWARM_SSH_OPTS"] == opts
    assert ssh_devbox.install_session_env(object(), resolver)["registered"] is False

    remote = {"host": "devbox.example.com", "workdir": "/opt/app"}
    cmd = ssh_devbox.build_ssh_command(remote, "pytest -q")
    assert cmd == "ssh $SWARM_SSH_OPTS devbox.example.com 'cd /opt/app && pytest -q'"
    argv = ssh_devbox.build_ssh_argv(remote, "pytest -q", ssh_opts_list=["-o", "ControlMaster=auto"])
    assert argv[0] == "ssh" and argv[1:3] == ["-o", "ControlMaster=auto"]
    assert argv[-2] == "devbox.example.com" and argv[-1] == "cd /opt/app && pytest -q"


def test_remote_evidence_packet_and_benchmark_without_local_git(tmp_path):
    project = tmp_path / "remote-only-project"
    project.mkdir()
    assert not (project / ".git").exists()
    remote = {"host": "devbox.example.com", "workdir": "/srv/app"}
    runner = _SshRunner()

    packet = ssh_devbox.remote_evidence_packet(
        remote,
        "pytest -q",
        relpaths=["src/a.py", "src/b.py"],
        runner=runner,
    )
    assert packet["ok"] is True
    assert packet["kind"] == "remote_verifier_packet"
    assert packet["remote"] is True and packet["local_git_required"] is False
    assert packet["evidence"]["ok"] is True and packet["evidence"]["evidence"] is True
    assert packet["evidence"]["returncode"] == 0 and "3 passed" in packet["evidence"]["stdout"]
    assert packet["diff"]["head"] == "deadbeefcafe"
    assert "+new" in packet["diff"]["diff"] and packet["diff"]["diff_sha256"]
    assert packet["checksums"]["checksums"]["src/a.py"] == "a" * 64
    assert packet["checksums"]["checksums"]["src/b.py"] == "b" * 64
    assert not (project / ".git").exists()
    # Every command went through one `ssh $SWARM_SSH_OPTS <host> 'cd <workdir> && ...'` invocation.
    assert runner.calls
    for call in runner.calls:
        assert call["command"].startswith("ssh $SWARM_SSH_OPTS devbox.example.com 'cd /srv/app && ")

    failing = ssh_devbox.run_evidence_cmd(remote, "pytest -q FAIL_EVIDENCE", runner=runner)
    assert failing["ok"] is False and failing["returncode"] == 1 and "1 failed" in failing["stdout"]
    failing_packet = ssh_devbox.remote_evidence_packet(remote, "FAIL_EVIDENCE", runner=runner)
    assert failing_packet["ok"] is False

    bench = ssh_devbox.run_benchmark(
        remote,
        "python bench.py BENCHMARK_LATENCY",
        metric="latency_ms",
        target=10.0,
        direction="lower",
        runner=runner,
    )
    assert bench["ok"] is False  # metric extracted but target missed
    assert bench["metric_found"] is True and bench["metric"] == "latency_ms"
    assert bench["value"] == pytest.approx(12.5) and bench["unit"] == "ms"
    assert bench["meets_target"] is False
    passing = ssh_devbox.run_benchmark(
        remote,
        "python bench.py BENCHMARK_LATENCY",
        metric="latency_ms",
        target=20.0,
        direction="lower",
        runner=runner,
    )
    assert passing["ok"] is True and passing["meets_target"] is True
    missing = ssh_devbox.run_benchmark(remote, "python bench.py BENCHMARK_MISSING", metric="latency_ms", runner=runner)
    assert missing["ok"] is False and missing["metric_found"] is False

    dumped = ssh_devbox.dump_remote_evidence_json(packet, tmp_path / "packet.json")
    assert json.loads(dumped)["host"] == "devbox.example.com"
    assert (tmp_path / "packet.json").is_file()


def test_remote_ssh_config_from_project_yaml_and_ops_log(tmp_path, monkeypatch):
    for var in ("SWARM_REMOTE_SSH_HOST", "SWARM_REMOTE_SSH_WORKDIR", "SWARM_REMOTE_SSH_CONTROL_PERSIST", "HERMES_SSH_HOST"):
        monkeypatch.delenv(var, raising=False)
    proj = tmp_path / "proj"
    (proj / ".swarm").mkdir(parents=True)
    (proj / ".swarm" / "project.yaml").write_text(
        "remote_ssh:\n"
        "  host: deploy@devbox.example.com\n"
        "  workdir: /opt/app\n"
        "  control_persist: 15m\n",
        encoding="utf-8",
    )
    cfg = ssh_devbox.load_remote_ssh_config(proj, env={})
    assert cfg["configured"] is True and cfg["host"] == "deploy@devbox.example.com"
    assert cfg["workdir"] == "/opt/app" and cfg["control_persist"] == "15m"
    assert cfg["source"] == "project.yaml"

    # Env override wins.
    cfg_env = ssh_devbox.load_remote_ssh_config(proj, env={"SWARM_REMOTE_SSH_HOST": "override@box", "SWARM_REMOTE_SSH_WORKDIR": "/w"})
    assert cfg_env["host"] == "override@box" and cfg_env["workdir"] == "/w" and cfg_env["source"] == "env"

    # OPS_LOG.md auto-detection when no project.yaml remote_ssh exists.
    log_proj = tmp_path / "opslog"
    log_proj.mkdir()
    (log_proj / "OPS_LOG.md").write_text(
        "# Ops log\n\nConnect with: ssh -p 2222 ops@cluster-host\nThen `cd /srv/service` before builds.\n",
        encoding="utf-8",
    )
    det = ssh_devbox.load_remote_ssh_config(log_proj, env={})
    assert det["configured"] is True
    assert det["host"] == "ops@cluster-host"
    assert det["source"] == "OPS_LOG.md"
    assert det["workdir"] == "/srv/service"

    none = ssh_devbox.load_remote_ssh_config(tmp_path / "empty", env={})
    assert none["configured"] is False and none["host"] == ""


# --------------------------------------------------------------------------- #
# Symbol coupling partitioner
# --------------------------------------------------------------------------- #
def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_symbol_coupling_partitioner_groups_coupled_files(tmp_path):
    repo = tmp_path / "repo"
    _write(repo / "pkg" / "__init__.py", "")
    _write(repo / "pkg" / "a.py", "def helper():\n    return 1\n")
    _write(repo / "pkg" / "b.py", "from pkg.a import helper\n\ndef use():\n    return helper() + 1\n")
    _write(repo / "pkg" / "c.py", "def standalone():\n    return 42\n")
    _write(repo / "tests" / "test_b.py", "from pkg.b import use\n\ndef test_use():\n    assert use() == 2\n")
    _write(repo / "web" / "x.js", "export function foo() {\n  return 1;\n}\n")
    _write(repo / "web" / "y.js", "import { foo } from './x.js';\nexport const bar = foo();\n")
    _write(repo / "web" / "z.js", "export const lone = 7;\n")

    graph = symbol_graph.build_symbol_graph(repo)
    assert "pkg/a.py" in graph["files"] and "web/x.js" in graph["files"]
    assert "helper" in graph["symbols"] and "pkg/a.py" in graph["symbols"]["helper"]
    edges = {(e["from"], e["to"]) for e in graph["edges"]}
    assert ("pkg/b.py", "pkg/a.py") in edges
    assert ("tests/test_b.py", "pkg/b.py") in edges
    assert ("web/y.js", "web/x.js") in edges
    assert "helper" in graph["files"]["pkg/b.py"]["imported_symbols"]["pkg/a.py"]
    assert graph["files"]["web/x.js"]["symbols"] == ["foo"]
    assert symbol_graph.direct_coupling(graph, "pkg/a.py", "pkg/b.py")
    assert symbol_graph.symbol_coupling(graph, "pkg/a.py", "pkg/b.py") == 1.0
    assert symbol_graph.symbol_coupling(graph, "pkg/a.py", "tests/test_b.py") == 0.6
    assert symbol_graph.symbol_coupling(graph, "pkg/a.py", "pkg/c.py") == 0.0

    part = symbol_graph.partition_workstreams(repo)
    ws_for = part["file_to_workstream"]
    assert ws_for["pkg/a.py"] == ws_for["pkg/b.py"] == ws_for["tests/test_b.py"]
    assert ws_for["pkg/c.py"] != ws_for["pkg/a.py"]
    assert ws_for["web/x.js"] == ws_for["web/y.js"]
    assert ws_for["web/z.js"] != ws_for["web/x.js"]
    covered = [f for ws in part["workstreams"] for f in ws["files"]]
    assert sorted(covered) == sorted(graph["files"].keys())
    assert len(covered) == len(set(covered))  # disjoint partition
    assert part["count"] == len(part["workstreams"]) == 5
    assert all(ws["size"] == len(ws["files"]) for ws in part["workstreams"])
    # Deterministic across repeated scans.
    again = symbol_graph.partition_workstreams(repo)
    assert [ws["files"] for ws in again["workstreams"]] == [ws["files"] for ws in part["workstreams"]]

    capped = symbol_graph.partition_workstreams(graph=graph, max_workstreams=2)
    assert capped["count"] == 2
    assert sorted(f for ws in capped["workstreams"] for f in ws["files"]) == sorted(graph["files"].keys())

    scoped = symbol_graph.partition_paths(repo, ["pkg/a.py", "pkg/b.py", "pkg/c.py"])
    assert scoped["files"] == ["pkg/a.py", "pkg/b.py", "pkg/c.py"]
    assert scoped["file_to_workstream"]["pkg/a.py"] == scoped["file_to_workstream"]["pkg/b.py"]
    assert scoped["file_to_workstream"]["pkg/c.py"] != scoped["file_to_workstream"]["pkg/a.py"]


# --------------------------------------------------------------------------- #
# IaC plan-to-Outbox guard
# --------------------------------------------------------------------------- #
def test_iac_guard_allows_plan_and_stages_mutations_to_outbox(tmp_path):
    plan = iac_guard.classify_command("terraform -chdir=infra plan -out=tfplan")
    assert plan["decision"] == "allow" and plan["allowed"] is True and plan["requires_approval"] is False
    assert plan["is_iac"] is True and plan["tool"] == "terraform" and plan["verb"] == "plan"
    assert iac_guard.classify_command("tofu validate")["decision"] == "allow"

    apply = iac_guard.classify_command("terraform apply -auto-approve")
    assert apply["decision"] == "outbox" and apply["requires_approval"] is True and apply["allowed"] is False
    assert iac_guard.classify_command("terraform destroy -force")["decision"] == "outbox"
    assert iac_guard.classify_command("terraform state rm module.foo")["decision"] == "outbox"
    assert iac_guard.classify_command("sudo AWS_PROFILE=prod terraform apply")["decision"] == "outbox"

    compound = iac_guard.classify_command("terraform plan && terraform apply -auto-approve")
    assert compound["decision"] == "outbox"
    assert len(compound["mutating_segments"]) == 1 and "apply" in compound["mutating_segments"][0]

    assert iac_guard.classify_command("kubectl get pods -n prod")["decision"] == "allow"
    assert iac_guard.classify_command("kubectl describe deploy/api")["decision"] == "allow"
    assert iac_guard.classify_command("kubectl apply -f k8s.yaml --dry-run=client")["decision"] == "allow"
    assert iac_guard.classify_command("kubectl apply -f k8s.yaml")["decision"] == "outbox"
    assert iac_guard.classify_command("kubectl delete pod api-0")["decision"] == "outbox"
    assert iac_guard.classify_command("kubectl rollout restart deploy/api")["decision"] == "outbox"
    assert iac_guard.classify_command("kubectl rollout status deploy/api")["decision"] == "allow"

    assert iac_guard.classify_command("helm template chart")["decision"] == "allow"
    assert iac_guard.classify_command("helm upgrade --install api chart")["decision"] == "outbox"
    assert iac_guard.classify_command("helm upgrade --install api chart --dry-run")["decision"] == "allow"
    assert iac_guard.classify_command("helm uninstall api")["decision"] == "outbox"

    assert iac_guard.classify_command("ansible-playbook -i hosts site.yml --check")["decision"] == "allow"
    assert iac_guard.classify_command("ansible-playbook -i hosts site.yml")["decision"] == "outbox"
    assert iac_guard.classify_command("ansible all -m ping --check")["decision"] == "allow"
    assert iac_guard.classify_command("ansible all -m shell -a 'uptime'")["decision"] == "outbox"

    assert iac_guard.classify_command("aws s3 ls s3://bucket")["decision"] == "allow"
    assert iac_guard.classify_command("aws ec2 describe-instances")["decision"] == "allow"
    assert iac_guard.classify_command("aws ec2 terminate-instances --instance-ids i-123")["decision"] == "outbox"
    assert iac_guard.classify_command("aws s3 rm s3://bucket/key")["decision"] == "outbox"
    assert iac_guard.classify_command("aws cloudformation create-stack --stack-name x --dry-run")["decision"] == "allow"

    assert iac_guard.classify_command("gcloud compute instances list")["decision"] == "allow"
    assert iac_guard.classify_command("gcloud compute instances delete vm-1")["decision"] == "outbox"
    assert iac_guard.classify_command("az vm list -o table")["decision"] == "allow"
    assert iac_guard.classify_command("az vm delete --name vm-1 --resource-group rg")["decision"] == "outbox"
    assert iac_guard.classify_command("az deployment group what-if --template-file main.bicep")["decision"] == "allow"

    # Non-IaC commands pass through untouched and quoted IaC words are not verbs.
    passthru = iac_guard.classify_command("pytest -q && git status")
    assert passthru["decision"] == "pass" and passthru["is_iac"] is False and passthru["requires_approval"] is False
    quoted = iac_guard.classify_command("echo 'terraform apply'")
    assert quoted["decision"] == "pass" and quoted["is_iac"] is False

    # Guard stages a mutation into .swarm/outbox with the plan diff attached.
    project = tmp_path / "infra-project"
    project.mkdir()
    plan_diff = "--- a/main.tf\n+++ b/main.tf\n@@ -1 +1 @@\n-zone = 'a'\n+zone = 'b'\n"
    guarded = iac_guard.guard_command(
        "terraform apply -auto-approve",
        project_root=project,
        plan_diff=plan_diff,
        plan_output="Plan: 1 to add, 2 to change, 0 to destroy.\n",
        context={"host": "devbox", "actor": "coder"},
        now=1700000000.0,
    )
    assert guarded["decision"] == "outbox" and guarded["staged"] is True
    record_file = project / guarded["outbox_path"]
    assert record_file.is_file() and record_file.parent.name == "outbox"
    record = json.loads(record_file.read_text(encoding="utf-8"))
    assert record["requires_approval"] is True and record["status"] == "pending"
    assert record["tier"] == 3 and record["tool"] == "terraform" and record["verb"] == "apply"
    assert record["command"] == "terraform apply -auto-approve"
    assert record["plan_summary"] == "Plan: 1 to add, 2 to change, 0 to destroy."
    assert record["attachments"] and record["attachments"][0]["kind"] == "plan_diff"
    diff_file = project / record["attachments"][0]["path"]
    assert diff_file.is_file() and diff_file.read_text(encoding="utf-8") == plan_diff
    assert record["context"] == {"host": "devbox", "actor": "coder"}
    listed = iac_guard.list_outbox(project)
    assert any(r["id"] == record["id"] for r in listed)

    # Plan commands are not staged; non-IaC is not staged.
    allowed = iac_guard.guard_command("terraform plan", project_root=project)
    assert allowed["decision"] == "allow" and allowed["staged"] is False
    assert list((project / ".swarm" / "outbox").glob("iac-plan-*")) == []
    non_iac = iac_guard.guard_command("pytest -q", project_root=project)
    assert non_iac["staged"] is False and non_iac["decision"] == "pass"

    # Terraform plan summary parser.
    summary = iac_guard.plan_diff_summary("...\nPlan: 1 to add, 2 to change, 0 to destroy.\n")
    assert summary["add"] == 1 and summary["change"] == 2 and summary["destroy"] == 0


# --------------------------------------------------------------------------- #
# PR autopilot
# --------------------------------------------------------------------------- #
def test_pr_autopilot_plans_fixes_without_unapproved_auto_merge():
    assert pr_autopilot.parse_pr_ref("#123")["number"] == 123
    assert pr_autopilot.parse_pr_ref(45)["number"] == 45
    url_ref = pr_autopilot.parse_pr_ref("https://github.com/acme/app/pull/77")
    assert url_ref == {"number": 77, "owner": "acme", "repo": "app", "raw": url_ref["raw"]}
    short = pr_autopilot.parse_pr_ref("acme/app#88")
    assert short["owner"] == "acme" and short["repo"] == "app" and short["number"] == 88
    slash = pr_autopilot.parse_pr_ref("acme/app/pulls/9")
    assert slash["number"] == 9 and slash["owner"] == "acme"
    assert pr_autopilot.parse_pr_ref("not a pr") is None
    assert pr_autopilot.parse_pr_ref("#0") is None

    pull = {
        "number": 12,
        "title": "Add widget",
        "state": "open",
        "html_url": "https://github.com/acme/app/pull/12",
        "mergeable": False,
        "mergeable_state": "dirty",
        "head": {"ref": "feat/widget", "sha": "abc123"},
        "base": {"ref": "main", "sha": "def456"},
        "user": {"login": "alice"},
    }
    checks = [
        {"name": "unit", "status": "completed", "conclusion": "failure"},
        {"name": "lint", "status": "completed", "conclusion": "success"},
        {"name": "e2e", "status": "in_progress", "conclusion": None},
    ]
    comments = [
        {"id": 1, "body": "rename this", "path": "src/widget.py", "line": 10, "resolved": False},
        {"id": 2, "body": "done", "path": "src/other.py", "resolved": True},
    ]
    state = pr_autopilot.summarize_pr_state(pull, checks, comments)
    assert state["number"] == 12 and state["conflict"] is True
    assert state["checks"]["failing"] == ["unit"]
    assert state["checks"]["pending"] == ["e2e"]
    assert state["checks"]["green"] is False
    assert state["review"]["unresolved_count"] == 1
    assert state["needs_action"] == ["fix_ci", "resolve_conflicts", "address_review"]
    assert state["ready_to_merge"] is False

    # Default plan: three fix actions, no merge; merge blocked by default.
    plan = pr_autopilot.plan_pr_actions(state)
    kinds = [a["kind"] for a in plan["actions"]]
    assert kinds == ["fix_ci", "resolve_conflicts", "address_review"]
    assert "merge" not in kinds and plan["merge"]["allowed"] is False
    assert "opt in" in plan["merge"]["reason"]
    assert "unit" in plan["actions"][0]["objective"]
    assert "unresolved review comment" in plan["actions"][2]["objective"]
    assert plan["actions"][2]["paths"] == ["src/widget.py"]

    # Requesting auto-merge without explicit approval still blocks merge.
    unapproved = pr_autopilot.plan_pr_actions(state, auto_merge=True, approved=False)
    assert "merge" not in [a["kind"] for a in unapproved["actions"]]
    assert unapproved["merge"]["allowed"] is False and "approval" in unapproved["merge"]["reason"]

    # Approved auto-merge with failing checks remains blocked.
    blocked = pr_autopilot.plan_pr_actions(state, auto_merge=True, approved=True)
    assert blocked["merge"]["allowed"] is False and "merge" not in [a["kind"] for a in blocked["actions"]]

    # Clean PR: only explicit auto_merge + approval allows merge.
    clean_pull = {
        "number": 13,
        "title": "Clean PR",
        "state": "open",
        "mergeable": True,
        "mergeable_state": "clean",
        "head": {"ref": "feat/clean", "sha": "fff"},
        "base": {"ref": "main", "sha": "eee"},
    }
    clean_checks = [{"name": "unit", "status": "completed", "conclusion": "success"}]
    clean_state = pr_autopilot.summarize_pr_state(clean_pull, clean_checks, [])
    assert clean_state["needs_action"] == [] and clean_state["checks"]["green"] is True
    assert clean_state["ready_to_merge"] is True
    assert pr_autopilot.plan_pr_actions(clean_state)["merge"]["allowed"] is False
    assert pr_autopilot.plan_pr_actions(clean_state, auto_merge=True, approved=False)["merge"]["allowed"] is False
    approved_merge = pr_autopilot.plan_pr_actions(clean_state, auto_merge=True, approved=True, merge_method="squash")
    assert approved_merge["merge"]["allowed"] is True
    assert [a["kind"] for a in approved_merge["actions"]] == ["merge"]
    assert approved_merge["actions"][0]["merge_method"] == "squash"

    # watch_pr over an injectable fetcher: workstreams carry the failing check names.
    bundle = {"pull": pull, "checks": checks, "comments": comments}
    watched = pr_autopilot.watch_pr(lambda owner, repo, number: bundle, "#12", repo="acme/app")
    assert watched["ok"] is True
    assert watched["pr"]["owner"] == "acme" and watched["pr"]["repo"] == "app" and watched["pr"]["number"] == 12
    assert watched["auto_merge_allowed"] is False
    ws_kinds = [w["kind"] for w in watched["workstreams"]]
    assert ws_kinds == ["fix_ci", "resolve_conflicts", "address_review"]
    assert all(w["pr_number"] == 12 and w["objective"] for w in watched["workstreams"])
    assert "PR #12" in watched["report"] and "merge: blocked" in watched["report"]
    bad = pr_autopilot.watch_pr(lambda o, r, n: bundle, "nonsense")
    assert bad["ok"] is False and bad["error_code"] == "invalid_pr_ref"

    # GitHubWatchClient builds the REST paths and surfaces CHANGES_REQUESTED reviews.
    requested: list[str] = []

    def api_call(method, path):
        requested.append(f"{method} {path}")
        if path.endswith("/pulls/12"):
            return {**pull, "head": {"ref": "feat/widget", "sha": "abc123"}}
        if path.endswith("/check-runs"):
            return {"check_runs": [{"name": "unit", "status": "completed", "conclusion": "failure"}]}
        if path.endswith("/comments"):
            return [{"id": 5, "body": "please rename", "path": "src/widget.py"}]
        if path.endswith("/reviews"):
            return [{"id": 9, "state": "CHANGES_REQUESTED", "body": "needs work", "user": {"login": "reviewer"}}]
        return {}

    client_watch = pr_autopilot.watch_pr_with_client(api_call, "acme/app#12")
    assert client_watch["ok"] is True
    assert any("repos/acme/app/pulls/12" in p for p in requested)
    assert any("abc123/check-runs" in p for p in requested)
    assert client_watch["state"]["checks"]["failing"] == ["unit"]
    assert client_watch["state"]["review"]["changes_requested"] is True
    assert "fix_ci" in client_watch["state"]["needs_action"]
    assert "address_review" in client_watch["state"]["needs_action"]


# --------------------------------------------------------------------------- #
# Editable SE/SRE workflow YAMLs
# --------------------------------------------------------------------------- #
def test_v28_12_workflow_yamls_are_editable_and_valid():
    yaml = pytest.importorskip("yaml", reason="the test matrix installs PyYAML")
    wf_dir = PLUGIN_DIR / "skills" / "swarm" / "workflows"
    names = (
        "ssh-devbox-loop",
        "debug-bisect",
        "perf-bench",
        "codemod",
        "db-migration",
        "fix-ci",
        "sre-incident",
    )
    for name in names:
        path = wf_dir / f"{name}.yaml"
        assert path.is_file(), f"missing workflow YAML: {path}"
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(raw, dict)
        assert raw.get("name") == name
        assert raw.get("title") and raw.get("summary")
        steps = raw.get("steps")
        assert isinstance(steps, list) and len(steps) >= 3
        assert any(step.get("requires_verdict") for step in steps), f"{name} has no verifier step"
        for step in steps:
            assert step.get("name") and step.get("role")
            assert "{goal}" in str(step.get("objective") or ""), f"{name}:{step.get('name')} objective lacks {{goal}}"
        tpl = steps_dag._normalize_workflow(raw, name=name)
        assert tpl is not None, f"{name} failed workflow normalization"
        assert tpl["name"] == name and [s["name"] for s in tpl["steps"]] == [s["name"] for s in steps]
        for idx, step in enumerate(tpl["steps"]):
            for dep in step.get("depends_on_indices") or []:
                assert 0 <= dep < idx
        assert tpl["steps"][0]["name"] == raw.get("first_turn", tpl["steps"][0]["name"])

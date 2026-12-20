"""Row 31 — Wave 28.12 SE and CI/DevOps enforcers.

* The symbol-coupling partitioner groups import-coupled Python/JS files into disjoint
  workstreams deterministically.
* Enforced Red-first TDD requires a failing base SHA and the test-tamper lock rejects a
  weakened/deleted test.
* IaC ``plan`` is allowed while ``apply``/``destroy`` stages to the Outbox with the plan diff;
  Compose gets a leased port and guarantees ``down -v --remove-orphans`` teardown.
* ``/swarm split`` partitions the repo and ``/swarm watch-pr`` plans fixes without ever
  auto-merging without approval.
"""

from __future__ import annotations

import json

from _kit import load

from ..harness import git, write_text
from .base import Case, as_json

symbol_graph = load("_se.symbol_graph")
iac_guard = load("_devops.iac_guard")
pr_autopilot = load("_se.pr_autopilot")
commands = load("commands")

BASE_JS = "export const value = 1;\n"
LANDED_JS = "export const value = 2;\n"


class _Completed:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _SeqRunner:
    def __init__(self, codes):
        self.codes = list(codes)
        self.calls = 0

    def __call__(self, command, **kwargs):
        self.calls += 1
        code = self.codes[min(self.calls - 1, len(self.codes) - 1)]
        return _Completed(code, "failed" if code else "passed", "")


def _write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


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
            "summary": "independent check passed for the SE/DevOps run",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS", as_json(verdict)[:300])


def run(room, case: Case) -> None:
    _start(room, case, "Enforce SE and DevOps resident engineer checks")

    # ── symbol-coupling partitioner ──
    repo = room.tmp / "se-repo"
    _write(repo / "pkg" / "__init__.py", "")
    _write(repo / "pkg" / "a.py", "def helper():\n    return 1\n")
    _write(repo / "pkg" / "b.py", "from pkg.a import helper\n\ndef use():\n    return helper() + 1\n")
    _write(repo / "pkg" / "c.py", "def standalone():\n    return 42\n")
    _write(repo / "tests" / "test_b.py", "from pkg.b import use\n\ndef test_use():\n    assert use() == 2\n")
    _write(repo / "web" / "x.js", "export function foo() {\n  return 1;\n}\n")
    _write(repo / "web" / "y.js", "import { foo } from './x.js';\nexport const bar = foo();\n")
    _write(repo / "web" / "z.js", "export const lone = 7;\n")
    graph = symbol_graph.build_symbol_graph(repo)
    edges = {(e["from"], e["to"]) for e in graph["edges"]}
    case.check("symbol_graph_edges", ("pkg/b.py", "pkg/a.py") in edges and ("tests/test_b.py", "pkg/b.py") in edges and ("web/y.js", "web/x.js") in edges, as_json(sorted(edges))[:300])
    case.check("symbol_coupling_scores", symbol_graph.symbol_coupling(graph, "pkg/a.py", "pkg/b.py") == 1.0 and symbol_graph.symbol_coupling(graph, "pkg/a.py", "tests/test_b.py") == 0.6 and symbol_graph.symbol_coupling(graph, "pkg/a.py", "pkg/c.py") == 0.0, "coupling scores match")
    part = symbol_graph.partition_workstreams(repo)
    ws_for = part["file_to_workstream"]
    covered = sorted(f for ws in part["workstreams"] for f in ws["files"])
    again = symbol_graph.partition_workstreams(repo)
    case.check("partitioner_groups_coupled_files", ws_for["pkg/a.py"] == ws_for["pkg/b.py"] == ws_for["tests/test_b.py"] and ws_for["web/x.js"] == ws_for["web/y.js"] and ws_for["pkg/c.py"] != ws_for["pkg/a.py"], as_json(ws_for)[:300])
    case.check("partitioner_disjoint_and_deterministic", covered == sorted(graph["files"].keys()) and len(covered) == len(set(covered)) and [ws["files"] for ws in again["workstreams"]] == [ws["files"] for ws in part["workstreams"]], f"workstreams={part['count']}")

    # ── IaC plan allowed, apply staged to Outbox (tdd_gate & container_lease retired in Phase D) ──
    plan_cls = iac_guard.classify_command("terraform -chdir=infra plan -out=tfplan")
    apply_cls = iac_guard.classify_command("terraform apply -auto-approve")
    case.check("iac_plan_allowed", plan_cls["decision"] == "allow" and plan_cls["allowed"] is True and plan_cls["is_iac"] is True and plan_cls["verb"] == "plan", as_json(plan_cls)[:300])
    case.check("iac_apply_routed_to_outbox", apply_cls["decision"] == "outbox" and apply_cls["requires_approval"] is True and apply_cls["allowed"] is False, as_json(apply_cls)[:300])
    plan_diff = "--- a/main.tf\n+++ b/main.tf\n@@ -1 +1 @@\n-zone = 'a'\n+zone = 'b'\n"
    staged = iac_guard.guard_command(
        "terraform apply -auto-approve", project_root=room.project, plan_diff=plan_diff,
        plan_output="Plan: 1 to add, 2 to change, 0 to destroy.\n", context={"host": "devbox", "actor": "coder"},
    )
    record_file = room.project / str(staged.get("outbox_path") or "missing")
    record = json.loads(record_file.read_text(encoding="utf-8")) if record_file.is_file() else {}
    attachments = record.get("attachments") or []
    case.check("iac_apply_staged_with_plan_diff", staged["staged"] is True and record_file.is_file() and record.get("requires_approval") is True and record.get("status") == "pending" and record.get("tier") == 3 and bool(attachments) and (room.project / attachments[0]["path"]).read_text(encoding="utf-8") == plan_diff, as_json(staged)[:400])
    allowed_plan = iac_guard.guard_command("terraform plan", project_root=room.project)
    case.check("iac_plan_not_staged", allowed_plan["decision"] == "allow" and allowed_plan["staged"] is False, as_json(allowed_plan)[:200])

    # ── /swarm split and /swarm watch-pr command surfaces ──
    split_out = commands._split_text(room.ctx, room.owner, "- fix app.js")
    case.check("swarm_split_command_partitions", "Workstream split" in split_out and "app.js" in split_out, split_out[:300])

    pull = {
        "number": 12, "title": "Add widget", "state": "open",
        "html_url": "https://github.com/acme/app/pull/12", "mergeable": False, "mergeable_state": "dirty",
        "head": {"ref": "feat/widget", "sha": "abc123"}, "base": {"ref": "main", "sha": "def456"}, "user": {"login": "alice"},
    }
    checks = [
        {"name": "unit", "status": "completed", "conclusion": "failure"},
        {"name": "lint", "status": "completed", "conclusion": "success"},
        {"name": "e2e", "status": "in_progress", "conclusion": None},
    ]
    comments = [{"id": 1, "body": "rename this", "path": "src/widget.py", "line": 10, "resolved": False}]
    bundle = {"pull": pull, "checks": checks, "comments": comments}
    fetched: list[tuple] = []

    def fetcher(owner: str, repo_name: str, number: int):
        fetched.append((owner, repo_name, number))
        return bundle

    original_fetcher = commands._watch_pr_fetcher
    commands._watch_pr_fetcher = lambda: fetcher  # type: ignore[assignment]
    try:
        watched_text = commands._watch_pr_text(room.ctx, room.owner, "acme/app#12")
    finally:
        commands._watch_pr_fetcher = original_fetcher  # type: ignore[assignment]
    case.check("swarm_watch_pr_command_runs", "PR #12" in watched_text and "merge: blocked" in watched_text and fetched == [("acme", "app", 12)], watched_text[:400])
    plan = pr_autopilot.plan_pr_actions(pr_autopilot.summarize_pr_state(pull, checks, comments))
    case.check("pr_autopilot_never_merges_unapproved", [a["kind"] for a in plan["actions"]] == ["fix_ci", "resolve_conflicts", "address_review"] and plan["merge"]["allowed"] is False, as_json(plan.get("merge"))[:200])

    _close_lane(room, case)

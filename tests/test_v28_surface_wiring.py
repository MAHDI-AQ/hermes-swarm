"""Wave 28 surface wiring — deferred CLI verbs and ``hive_review`` commit/flip/evidence.

Hermetic: throwaway ``HERMES_HOME`` / data dir, temp project, zero LLM/network calls.

| behaviour | test |
|---|---|
| help advertises deferred verbs without breaking the Master Table line budget | ``test_help_advertises_surface_verbs_within_budget`` |
| `/swarm undo --external` parses and forwards ``external=`` (or caller-frame fallback) | ``test_undo_external_flag_parsing_and_forwarding`` |
| `/swarm save-workflow <name>` exports the current run to reloadable YAML | ``test_save_workflow_exports_current_run`` |
| `/swarm onboard`, `/swarm import-memory` and `/swarm learn-voice` dispatch to backends | ``test_onboard_import_memory_and_learn_voice_surfaces`` |
| `/swarm hygiene` and `/swarm evolution` dispatch to doctor and canary ledger | ``test_hygiene_and_evolution_surfaces`` |
| `/swarm split` partitions bullet lines via the symbol coupling partitioner | ``test_split_surface_partitions_bullets`` |
| `/swarm watch-pr` renders the PR autopilot plan through the fetcher seam | ``test_watch_pr_surface_renders_autopilot_plan`` |
| `/swarm crystallize` and `/swarm eval` dispatch to crystallizer and paired eval | ``test_crystallize_and_eval_surfaces`` |
| `hive_review` commit action + Round-2 flip falsifier/evidence justification | ``test_hive_review_commit_and_flip_justification`` |
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
commands = load("commands")
tools = load("tools")
init = load("__init__")
layout = load("_brain.layout")


class _Ctx:
    def __init__(self, cwd: Path) -> None:
        self._cwd = Path(cwd)
        self.calls: list[tuple[str, dict, str]] = []
        self.injected: list[tuple[str, str]] = []

    def session_cwd(self) -> str:
        return str(self._cwd)

    def get_config(self, key: str, default=None):
        return default

    def dispatch_tool(self, name: str, args: dict | None = None, *, session_id: str = "", **_kw) -> str:
        self.calls.append((name, dict(args or {}), session_id))
        return json.dumps({"ok": False, "error": "no swarm", "error_code": "no_swarm"})

    def inject_message(self, content: str, *, session_key: str = "", **_kw) -> bool:
        self.injected.append((session_key, content))
        return True

    def ask_choice(self, question: str, choices: list):
        return None


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "plugin-data"
    data.mkdir(parents=True, exist_ok=True)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(data))
    for var in (
        "HERMES_SWARM_DB", "HERMES_SWARM_DB_PATH", "HERMES_SWARM_BUS_DB",
        "HERMES_SWARM_INTERACTION_MODE", "HERMES_SESSION_CWD", "HERMES_CONVERSATION_ID",
        "HERMES_SESSION_CONVERSATION_ID",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_SWARM_INTERACTION_MODE", "pyramid")
    yield {"home": home, "data": data, "project": project, "tmp": tmp_path}


def _handler(env):
    return commands._make_swarm_launch_handler(_Ctx(env["project"]))


# ── help / parse ──────────────────────────────────────────────────────────────
def test_help_advertises_surface_verbs_within_budget(env):
    handler = _handler(env)
    out = handler("help")
    assert out.count("\n") <= 14, "Master Table line budget broke"
    for cmd in (
        "/swarm save-workflow", "/swarm learn-voice", "/swarm split", "/swarm watch-pr",
        "/swarm onboard", "/swarm import-memory", "/swarm hygiene", "/swarm evolution",
        "/swarm eval", "/swarm crystallize",
    ):
        assert cmd in out, cmd
    assert "Workflows, splits and PRs" in handler("help workflows")
    assert "Hygiene, memory and eval" in handler("help hygiene")
    # Bare verbs stay commands; prose after them is still a goal.
    assert commands._surface_dispatch(_Ctx(env["project"]), "s", "onboard the new developer") is None
    assert commands._surface_dispatch(_Ctx(env["project"]), "s", "split the API in two") is not None


def test_undo_external_flag_parsing_and_forwarding(env, monkeypatch):
    _pos, flags = commands._split_rev_args("--external --dry-run --all")
    assert flags["external"] is True and flags["dry_run"] is True and flags["all"] is True
    assert "--external" not in (flags.get("unknown") or [])

    seen: dict = {}

    class _Mod:
        def undo_scopes(
            self, conn, *, scope_id="", all_scopes=False, keep_paths=None, force=False,
            dry_run=False, external=False,
        ):
            seen.update(
                scope_id=scope_id, all_scopes=all_scopes, dry_run=dry_run, external=external
            )
            return {
                "ok": True,
                "external": True,
                "scopes": [
                    {
                        "ok": True,
                        "scope_id": scope_id,
                        "method": "compensating_external",
                        "external": True,
                        "compensated_count": 2,
                        "dry_run": dry_run,
                    }
                ],
            }

    monkeypatch.setattr(commands, "_scope_lifecycle_mod", lambda: _Mod())
    monkeypatch.setattr(
        commands, "_reversibility_conn", lambda session, ref="": (object(), False, "sw-undo-ext", "")
    )
    monkeypatch.setattr(commands._rs, "_close_conn", lambda *a, **k: None)
    out = commands._undo_text(None, "sess", "--external")
    assert seen == {"scope_id": "sw-undo-ext", "all_scopes": False, "dry_run": False, "external": True}
    assert "external compensating undo" in out and "2 external mutation(s) compensated" in out
    dry = commands._undo_text(None, "sess", "--external --dry-run")
    assert "dry run — nothing changed" in dry

    # Caller-frame fallback: legacy signature + frame detector still reaches undo_scopes.
    fallback_calls: list[dict] = []

    class _LegacyMod:
        _caller_requested_external = staticmethod(lambda: True)

        def undo_scopes(self, conn, *, scope_id="", all_scopes=False, keep_paths=None, force=False, dry_run=False):
            fallback_calls.append({"scope_id": scope_id, "dry_run": dry_run})
            return {
                "ok": True,
                "external": True,
                "scopes": [{"ok": True, "scope_id": scope_id, "method": "compensating_external", "external": True, "compensated_count": 1}],
            }

    monkeypatch.setattr(commands, "_scope_lifecycle_mod", lambda: _LegacyMod())
    fallback = commands._undo_text(None, "sess", "--external --dry-run")
    assert fallback_calls == [{"scope_id": "sw-undo-ext", "dry_run": True}]
    assert "external compensating undo" in fallback


# ── 28.10 save-workflow ───────────────────────────────────────────────────────
def test_save_workflow_exports_current_run(env):
    project = env["project"]
    sid = "sess-save-wf"
    db = bus.db_path_for_owner(sid)
    conn = bus.connect(db)
    root = "sw-save-wf"
    try:
        bus.scope_open(
            conn, root_swarm_id=root, owner_session=sid, tier="B",
            vision_anchor="Ship parser fix", scope_id=root, loop_spec={"topology": "sequential"},
        )
        s1 = bus.step_create(conn, root, name="plan", role_profile="coordinator", work_packet={"objective": "Plan the parser fix"})
        bus.step_create(
            conn, root, name="code", role_profile="coder",
            work_packet={"objective": "Implement the parser fix", "allowed_paths": ["pkg/a.py"]},
            depends_on=[s1], evidence_cmd="pytest -q",
        )
        conn.commit()
    finally:
        conn.close()
        bus.close_pooled(db)

    handler = _handler(env)
    out = handler("save-workflow parser-flow", session_id=sid)
    assert out.startswith("Saved workflow · parser-flow"), out
    dest = project / ".swarm" / "workflows" / "parser-flow.yaml"
    assert dest.is_file()
    tpl = bus.load_workflow("parser-flow", project_root=str(project))
    assert tpl is not None and tpl["source"].endswith(".swarm/workflows/parser-flow.yaml")
    names = [s["name"] for s in tpl["steps"]]
    assert names == ["plan", "code"]
    code = tpl["steps"][1]
    assert code["objective"] == "Implement the parser fix"
    assert code["role"] == "coder"
    assert code.get("depends_on_indices") == [0]
    assert code.get("paths") == ["pkg/a.py"]
    assert code.get("evidence_cmd") == "pytest -q"

    again = handler("save-workflow parser-flow", session_id=sid)
    assert "already exists" in again
    forced = handler("save-workflow parser-flow --force", session_id=sid)
    assert forced.startswith("Saved workflow · parser-flow")
    bad = handler("save-workflow ../escape", session_id=sid)
    assert "workflow name must be" in bad


# ── 28.13 / 28.14 / 28.11 wiki + voice surfaces ───────────────────────────────
def test_onboard_import_memory_and_learn_voice_surfaces(env):
    project = env["project"]
    handler = _handler(env)
    notes = project / "notes.md"
    notes.write_text(
        "# Decisions\n"
        "- decision: Use SQLite for storage | storage | sqlite\n"
        "# Lessons\n"
        "- lesson: Always run targeted tests first\n",
        encoding="utf-8",
    )
    imported = handler("import-memory notes.md", session_id="sess-mem-1")
    assert "Imported memory" in imported and "DECISIONS=1" in imported and "LESSONS=1" in imported
    wiki_lessons = (layout.resolve_swarm_dir(project) / "wiki" / "LESSONS.md").read_text(encoding="utf-8")
    assert "Always run targeted tests first" in wiki_lessons
    again = handler("import-memory notes.md", session_id="sess-mem-1")
    assert "nothing new" in again

    onboard = handler("onboard", session_id="sess-mem-1")
    assert "# Swarm onboard" in onboard and "Use SQLite for storage" in onboard
    onboard_json = json.loads(handler("onboard --json", session_id="sess-mem-1"))
    assert onboard_json["ok"] is True and "brief" in onboard_json

    samples = []
    for idx in range(3):
        p = project / f"sample-{idx}.txt"
        p.write_text(
            f"Short direct sentence {idx}. Another calm sentence follows here. "
            "We prefer concrete examples and short paragraphs.\n\n"
            "A second paragraph keeps the same tone. No filler, no hype.\n",
            encoding="utf-8",
        )
        samples.append(p.name)
    learned = handler(f"learn-voice {' '.join(samples)}", session_id="sess-mem-1")
    assert "Voice rubric learned" in learned, learned
    assert (layout.resolve_swarm_dir(project) / "rubrics" / "voice.md").is_file()


# ── 28.15 hygiene + 28.16 evolution ───────────────────────────────────────────
def test_hygiene_and_evolution_surfaces(env):
    project = env["project"]
    handler = _handler(env)
    report = json.loads(handler("hygiene --json", session_id="sess-hyg-1"))
    assert report["ok"] is True and "grade" in report and "findings" in report
    text = handler("hygiene", session_id="sess-hyg-1")
    assert text.startswith("Hygiene:"), text

    sid = "sess-evo-1"
    db = bus.db_path_for_owner(sid)
    conn = bus.connect(db)
    root = "sw-evo-1"
    try:
        bus.scope_open(
            conn, root_swarm_id=root, owner_session=sid, tier="B",
            vision_anchor="Evolution surface", scope_id=root,
        )
        ledger = load("_stewards.canary_ledger")
        began = ledger.begin_canary(
            conn, project_root=str(project), scope_id=root, root_swarm_id=root,
            steward="kaizen", target_path=".swarm/project.yaml", content="x", mode="canary_auto",
        )
        assert began["ok"] is True, began
        mutation_id = began["mutation"]["id"] if isinstance(began.get("mutation"), dict) else began.get("mutation_id")
        conn.commit()
    finally:
        conn.close()
        bus.close_pooled(db)

    listed = json.loads(handler("evolution --json", session_id=sid))
    assert listed["ok"] is True and listed["mutations"], listed
    assert any(int(m.get("id") or 0) == int(mutation_id) for m in listed["mutations"])
    assert "Evolution ·" in handler("evolution", session_id=sid)
    promoted = handler(f"evolution --promote {mutation_id}", session_id=sid)
    assert "promoted" in promoted


# ── 28.12 split + watch-pr ────────────────────────────────────────────────────
def test_split_surface_partitions_bullets(env):
    project = env["project"]
    (project / "pkg").mkdir()
    (project / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    (project / "pkg" / "b.py").write_text("from pkg.a import a\n\ndef b():\n    return a()\n", encoding="utf-8")
    (project / "pkg" / "c.py").write_text("def c():\n    return 3\n", encoding="utf-8")
    handler = _handler(env)
    out = handler("split - add api tests ; - fix parser --paths pkg/a.py,pkg/b.py,pkg/c.py --json", session_id="sess-split")
    data = json.loads(out)
    assert data["ok"] is True
    assert data["bullets"] == ["add api tests", "fix parser"]
    assert data["count"] >= 1
    files = [f for ws in data["workstreams"] for f in ws.get("files") or []]
    assert "pkg/a.py" in files and "pkg/c.py" in files
    assert data["elapsed_ms"] < 2000
    text = handler("split fix parser --paths pkg/a.py --json=false", session_id="sess-split")
    assert "Workstream split" in text


def test_watch_pr_surface_renders_autopilot_plan(env, monkeypatch):
    class _Fetcher:
        def fetch_pr(self, *, owner, repo, number):
            assert (owner, repo, number) == ("acme", "web", 42)
            return {
                "pull": {
                    "number": 42, "title": "Fix CI", "state": "open",
                    "mergeable": True, "mergeable_state": "clean", "head": {"sha": "abc123"},
                },
                "checks": [{"name": "pytest", "status": "completed", "conclusion": "failure"}],
                "comments": [{"id": 1, "body": "please fix this", "path": "a.py", "line": 3, "resolved": False}],
            }

    monkeypatch.setattr(commands, "_watch_pr_fetcher", lambda: _Fetcher())
    handler = _handler(env)
    out = handler("watch-pr acme/web#42", session_id="sess-pr")
    assert "PR #42" in out and "pytest" in out and "failing" in out
    parsed = json.loads(handler("watch-pr acme/web#42 --json", session_id="sess-pr"))
    assert parsed["ok"] is True and parsed["auto_merge_allowed"] is False

    monkeypatch.setattr(commands, "_watch_pr_fetcher", lambda: None)
    missing = handler("watch-pr 42", session_id="sess-pr")
    assert "GitHub CLI" in missing
    assert "Usage: /swarm watch-pr" in handler("watch-pr", session_id="sess-pr")


# ── 28.17 crystallize + eval ──────────────────────────────────────────────────
def test_crystallize_and_eval_surfaces(env, monkeypatch):
    project = env["project"]
    handler = _handler(env)
    out = handler(
        'crystallize deploy-helper --out skills --description "Deploy the service with kubectl." '
        '--example "kubectl apply -f deploy.yaml" --input-shape "manifest path" '
        '--output-shape "rollout status" --anti-pattern "Do not skip the rollout status check"',
        session_id="sess-cry-1",
    )
    assert out.startswith("Crystallized skill · deploy-helper"), out
    assert (project / "skills" / "deploy-helper" / "SKILL.md").is_file()
    dry = handler(
        'crystallize deploy-helper --out skills --description "Deploy the service." '
        '--example "kubectl apply -f deploy.yaml" --anti-pattern "Never skip rollout status" --dry-run',
        session_id="sess-cry-1",
    )
    assert "Crystallize dry-run" in dry

    def runner(spec):
        if spec.get("mode") == "parallel":
            return {"passed": True, "turns": 2, "tokens": 600, "seconds": 0.5, "critical_steps": 2}
        return {"passed": True, "turns": 4, "tokens": 1000, "seconds": 1.0, "critical_steps": 4}

    monkeypatch.setattr(commands, "_eval_runner", lambda: runner)
    receipts = env["tmp"] / "receipts"
    evaled = handler(f"eval --compare-modes solo,parallel --receipts-dir {receipts}", session_id="sess-eval-1")
    assert "eval modes=solo vs parallel" in evaled and "winner=parallel" in evaled
    assert any(receipts.glob("*.json"))
    listed = handler(f"eval --list --receipts-dir {receipts}", session_id="sess-eval-1")
    assert "Eval receipts" in listed
    # Missing evidence_cmd / runner fails cleanly, not as a goal launch.
    monkeypatch.setattr(commands, "_eval_runner", lambda: None)
    needed = handler("eval --compare-skill deploy-helper", session_id="sess-eval-1")
    assert "--evidence-cmd" in needed


# ── 28.10 hive_review commit + flip falsifier/evidence ────────────────────────
def test_hive_review_commit_and_flip_justification(env, monkeypatch):
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    sid = "sw-rev-2810"
    try:
        bus.scope_open(conn, root_swarm_id=sid, owner_session="auth_r", vision_anchor="Review", scope_id=sid)
        bus.roster_upsert(conn, sid, "auth_r", role_name="coder", role_profile="coder", parent_session="auth_r")
        bus.roster_upsert(conn, sid, "rev_a", role_name="verifier", role_profile="verifier", parent_session="auth_r")
        bus.roster_upsert(conn, sid, "rev_b", role_name="auditor", role_profile="auditor", parent_session="auth_r")
        conn.commit()

        op = json.loads(tools.hive_review(
            {
                "action": "open", "scope_id": sid, "artifact_ref": "src/a.py",
                "reviewers": ["@verifier", "@auditor"], "quorum_mode": "majority",
                "blind": True, "blind_round": True, "max_rounds": 2,
            },
            session_id="auth_r",
        ))
        assert op["ok"] is True, op
        assert op["blind_round"] is True and op["protected_dissent"] is True
        rid = op["review_id"]

        committed = json.loads(tools.hive_review(
            {"action": "commit", "scope_id": sid, "review_id": rid, "summary": "L10 looks null-deref risky"},
            session_id="rev_a",
        ))
        assert committed["ok"] is True and committed["committed"] is True, committed
        assert committed["commit_hash"] and committed["commitment"]["summary"] == "L10 looks null-deref risky"
        # Commit is idempotent and bad commit hashes are refused by the reviews API.
        repeat = json.loads(tools.hive_review(
            {"action": "commit", "scope_id": sid, "review_id": rid, "summary": "L10 looks null-deref risky"},
            session_id="rev_a",
        ))
        assert repeat["ok"] is True and repeat["already_committed"] is True
        bad_hash = json.loads(tools.hive_review(
            {"action": "commit", "scope_id": sid, "review_id": rid, "summary": "other", "commit_hash": "deadbeef"},
            session_id="rev_b",
        ))
        assert bad_hash["ok"] is False
        missing = json.loads(tools.hive_review({"action": "commit", "scope_id": sid, "review_id": rid}, session_id="rev_a"))
        assert missing["ok"] is False

        # Round 1 rev_a requests changes (a veto trips changes_requested), resolve -> round 2.
        first_vote = json.loads(tools.hive_review(
            {"action": "vote", "scope_id": sid, "review_id": rid, "decision": "request_changes", "body": "Fix L10"},
            session_id="rev_a",
        ))
        assert first_vote["ok"] is True and first_vote["state"] == "changes_requested"
        res = json.loads(tools.hive_review(
            {"action": "resolve", "scope_id": sid, "review_id": rid, "body": "Added guard"}, session_id="auth_r"
        ))
        assert res["ok"] is True and res["round"] == 2

        # Unjustified Round-2 flip is refused by the 28.10 anti-fold gate.
        unjustified = json.loads(tools.hive_review(
            {"action": "vote", "scope_id": sid, "review_id": rid, "decision": "approve", "body": "Looks fine now"},
            session_id="rev_a",
        ))
        assert unjustified["ok"] is False
        assert "falsifier" in unjustified["error"].lower() or "flip" in unjustified["error"].lower()

        justified = json.loads(tools.hive_review(
            {
                "action": "vote", "scope_id": sid, "review_id": rid, "decision": "approve",
                "body": "Guard covers the null path", "falsifier": "L10 is guarded when x is None",
                "evidence": "pytest -q -> 12 passed", "evidence_ref": "artifact:9",
            },
            session_id="rev_a",
        ))
        assert justified["ok"] is True, justified
        assert justified["falsifier"] == "L10 is guarded when x is None"
        assert justified["tool_output"] == "pytest -q -> 12 passed"
        assert justified["evidence_ref"] == "artifact:9"
        second = json.loads(tools.hive_review(
            {"action": "vote", "scope_id": sid, "review_id": rid, "decision": "approve", "body": "Verified", "falsifier": "guard test passes"},
            session_id="rev_b",
        ))
        assert second["ok"] is True and second["state"] == "converged"
    finally:
        conn.close()
        bus.close_pooled(db)
        init._PLUGIN_CTX = None

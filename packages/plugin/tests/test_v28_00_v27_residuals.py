"""V28.0 — the v27 residual wave: deferred turn-loop items plus test/CI/doc truth.

The wave has two halves in one file. Part A wires the deferred v27 turn-loop items
(`MOD-05`, `FRIC-03/04/05/07`, `TOOL-06`, `OBS-09`) and its cases come after the block
below. Part B — this header and the first twelve cases — is the half that makes the
suite and the gates tell the truth about themselves:

| id | boundary |
|---|---|
| `HARN-01` | `candidate_tree` (`test_v25_ops_recovery.py`) never copies pytest's own temp roots, so a run without `--basetemp` cannot recurse into itself |
| `HARN-02` | no test reaches into `threading.Timer._is_stopped` (removed in CPython 3.14); the cancellation fact is stated through the public API |
| `CI-01` | `scripts/check_tool_namespaces.py` performs a real `9 + 7, 0 collisions` check against a static bridge fixture and prints `OK disjoint`, never `SKIP` — and still fails on a collision |
| `DOC-01` | `scripts/verify_doc_truth.py` is true on this tree, catches a stale `SCHEMA_VERSION` claim, a tag that exists claimed missing, a stale `§2` inventory, and a stamp that is not a commit |

`DOC-01`'s negative cases run the real script against a throwaway git repository, because a
gate that has only ever passed is unproven: each case plants the exact defect the gate
exists to catch and asserts the failure message.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parents[2]
SCRIPTS = REPO / "scripts"
FIXTURE = TESTS / "fixtures" / "antigravity_bridge_plugin.yaml"


def _load_module(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, path
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _doc_truth() -> types.ModuleType:
    return _load_module("_v28_doc_truth_under_test", SCRIPTS / "verify_doc_truth.py")


def _run(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        cwd=str(REPO),
        timeout=300,
    )


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )


# ── HARN-01: the candidate tree must not copy pytest's own temp roots ───────


def test_candidate_tree_ignore_covers_temp_roots_and_vcs_dirs():
    """`candidate_tree` copies this checkout; pytest's own temp roots must be excluded.

    Without the `pytest-of-*` / `swarmbench-run-*` patterns a session-scoped copytree
    walks the directory pytest is currently filling, which recurses until the drive
    fills up — the failure only appears when the suite runs without `--basetemp`.
    """
    ops = _load_module("_v28_ops_recovery_under_test", TESTS / "test_v25_ops_recovery.py")
    patterns = getattr(ops, "CANDIDATE_TREE_IGNORE", ())
    ignore = shutil.ignore_patterns(*patterns)

    listing = [
        "pytest-of-mahdi",
        "swarmbench-run-3",
        ".git",
        "__pycache__",
        ".venv",
        ".venv-test",
        "node_modules",
        "swarm_bus.db",
        "keep_this.py",
    ]
    dropped = set(ignore("/nowhere", listing))

    assert {"pytest-of-mahdi", "swarmbench-run-3", ".git", "__pycache__", ".venv", ".venv-test"} <= dropped
    assert "keep_this.py" not in dropped, "the ignore spec must not swallow real sources"
    assert "node_modules" in dropped


def test_candidate_tree_copytree_really_skips_a_temp_root(tmp_path):
    """End-to-end form: a tree containing a `pytest-of-*` dir copies without it."""
    ops = _load_module("_v28_ops_copytree_under_test", TESTS / "test_v25_ops_recovery.py")
    source = tmp_path / "src"
    (source / "pytest-of-someone" / "pytest-12").mkdir(parents=True)
    (source / "swarmbench-run-1").mkdir()
    (source / "packages").mkdir()
    (source / "packages" / "keep.py").write_text("x = 1\n", encoding="utf-8")

    target = tmp_path / "copy"
    shutil.copytree(source, target, ignore=shutil.ignore_patterns(*ops.CANDIDATE_TREE_IGNORE))

    assert (target / "packages" / "keep.py").is_file()
    assert not (target / "pytest-of-someone").exists()
    assert not (target / "swarmbench-run-1").exists()


# ── HARN-02: the removed private Timer attribute stays removed ──────────────


def test_no_test_module_touches_the_removed_timer_private_attribute():
    """CPython 3.14 deleted `threading.Timer._is_stopped`; nothing may reference it.

    The scan is the guard on every interpreter: 3.11–3.13 still expose the attribute, so
    only a source scan catches a regression before the 3.14 CI leg does.
    """
    offenders = sorted(
        path.name
        for path in TESTS.glob("*.py")
        # This gate names the attribute in order to forbid it; the fragment is split so
        # the scan does not have to special-case a match inside this file's own source.
        if path.name != Path(__file__).name
        and ("Timer." + "_is_stopped") in path.read_text(encoding="utf-8")
    )
    assert offenders == [], f"these modules still use threading.Timer._is_stopped: {offenders}"


def test_cancelled_timer_reports_through_the_public_api():
    """The public equivalent of `_is_stopped`: a cancelled timer never fires."""
    fired: list[str] = []
    timer = threading.Timer(60.0, lambda: fired.append("fired"))
    timer.start()
    timer.cancel()
    timer.join(5.0)

    assert timer.finished.is_set(), "cancel() must set the public `finished` flag"
    assert not timer.is_alive()
    assert fired == [], "a cancelled timer must never run its body"


# ── CI-01: the namespace gate runs a real check, never a SKIP ───────────────


def test_namespace_gate_proves_disjoint_with_the_static_bridge_fixture():
    """CI passes `--theirs`; the gate must print `OK disjoint`, not `SKIP`."""
    assert FIXTURE.is_file(), f"missing fixture: {FIXTURE}"
    result = _run(
        SCRIPTS / "check_tool_namespaces.py",
        "--ours",
        str(REPO / "packages/plugin/plugin.yaml"),
        "--theirs",
        str(FIXTURE),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK disjoint" in result.stdout, result.stdout
    assert "9 + 7 tools, 0 collisions" in result.stdout, result.stdout
    assert "SKIP" not in result.stdout, result.stdout


def test_namespace_gate_fails_when_the_bridge_reuses_one_of_our_names(tmp_path):
    """Negative control: a colliding tool name exits 1, so the gate can still fail."""
    colliding = tmp_path / "colliding_bridge.yaml"
    colliding.write_text(
        "name: antigravity-hermes-bridge\n"
        "version: \"0.0.0-fixture\"\n"
        "provides_tools:\n"
        "  - hive_scope\n"
        "  - swarm_post\n",
        encoding="utf-8",
    )
    result = _run(
        SCRIPTS / "check_tool_namespaces.py",
        "--ours",
        str(REPO / "packages/plugin/plugin.yaml"),
        "--theirs",
        str(colliding),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "colliding tool name" in result.stderr, result.stderr


# ── DOC-01: the doc-truth gate is true here, and catches planted drift ─────


@pytest.fixture()
def mini_repo(tmp_path: Path) -> Path:
    """A throwaway git repository whose documents are (at first) true."""
    doc_truth = _doc_truth()
    root = tmp_path / "repo"
    (root / "packages/plugin").mkdir(parents=True)
    (root / "docs").mkdir()
    shutil.copy2(REPO / "packages/plugin/plugin.yaml", root / "packages/plugin/plugin.yaml")
    shutil.copy2(REPO / "packages/plugin/store_schema.py", root / "packages/plugin/store_schema.py")

    schema = doc_truth.load_store_schema(root)
    (root / "README.md").write_text(
        "# mini tree\n\n"
        f"The store is `SCHEMA_VERSION = {schema.SCHEMA_VERSION}` with "
        f"`LINEAGE_SCHEMA_VERSION = {schema.LINEAGE_SCHEMA_VERSION}`.\n",
        encoding="utf-8",
    )
    (root / "docs/ARCHITECTURE.md").write_text(
        "# Architecture\n\n## 2. File & LOC Inventory\n\n"
        f"{doc_truth.BEGIN_MARK} — do not edit by hand) -->\n"
        f"{doc_truth.END_MARK}\n",
        encoding="utf-8",
    )
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=test@example.invalid", "-c", "user.name=test", "commit", "-qm", "init")
    return root


def test_doc_truth_gate_is_true_on_this_tree():
    result = _run(SCRIPTS / "verify_doc_truth.py")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "doc truth: OK" in result.stdout, result.stdout


def test_doc_truth_passes_on_a_freshly_generated_mini_repo(mini_repo: Path):
    written = _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo), "--write")
    assert written.returncode == 0, written.stdout + written.stderr

    checked = _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo))
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "doc truth: OK" in checked.stdout, checked.stdout


def test_doc_truth_flags_a_stale_schema_claim(mini_repo: Path):
    _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo), "--write")
    readme = mini_repo / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nA copy once read `SCHEMA_VERSION = 1`.\n", encoding="utf-8")

    result = _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "README.md" in result.stdout and "SCHEMA_VERSION = 1" in result.stdout, result.stdout
    assert "store_schema.py says" in result.stdout, result.stdout


def test_doc_truth_flags_a_tag_that_exists_claimed_missing(mini_repo: Path):
    _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo), "--write")
    _git(mini_repo, "tag", "v0.0.9")
    readme = mini_repo / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nThere is no tag `v0.0.9` yet.\n", encoding="utf-8")

    result = _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "v0.0.9" in result.stdout and "git tag -l v0.0.9" in result.stdout, result.stdout


def test_doc_truth_flags_a_stale_inventory(mini_repo: Path):
    _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo), "--write")
    (mini_repo / "packages/plugin/extra_module.py").write_text("x = 1\ny = 2\n", encoding="utf-8")

    result = _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "§2 inventory does not match this tree" in result.stdout, result.stdout
    assert "--write" in result.stdout, result.stdout


def test_doc_truth_flags_a_stamp_that_is_not_a_commit(mini_repo: Path):
    _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo), "--write")
    arch = mini_repo / "docs/ARCHITECTURE.md"
    text = arch.read_text(encoding="utf-8")
    stamped = re.sub(r"(`git rev-parse --short HEAD` = `)[0-9a-f]{7,40}`", r"\1deadbeef`", text)
    assert stamped != text, "the generated block carries no stamp to tamper with"
    arch.write_text(stamped, encoding="utf-8")

    result = _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "not a commit" in result.stdout, result.stdout


def test_doc_truth_cannot_call_a_shallow_ancestor_stamp_fabricated(mini_repo: Path, tmp_path: Path):
    """CI checks out with `fetch-depth: 1`; an ancestor stamp must read as unverifiable, not fake.

    The gate's stamp is the commit it measured at, which is by definition the parent of the commit
    that carries it. A shallow clone holds only the tip, so `cat-file` on the stamp fails there —
    that is missing history, not a fabricated SHA, and failing on it accused a correct document on
    every CI job at once.
    """
    _run(SCRIPTS / "verify_doc_truth.py", "--root", str(mini_repo), "--write")
    _git(mini_repo, "-c", "user.email=test@example.invalid", "-c", "user.name=test", "commit", "-qam", "second")
    shallow = tmp_path / "shallow"
    clone = subprocess.run(
        ["git", "clone", "--depth", "1", "--no-local", str(mini_repo), str(shallow)],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert clone.returncode == 0, clone.stderr
    assert subprocess.run(
        ["git", "-C", str(shallow), "rev-parse", "--is-shallow-repository"],
        capture_output=True, text=True, timeout=60,
    ).stdout.strip() == "true"

    result = _run(SCRIPTS / "verify_doc_truth.py", "--root", str(shallow))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "shallow" in result.stdout, result.stdout
    # The same stamp in a complete repository is still a hard failure (the negative case above).


# ══════════════════════════════════════════════════════════════════════════════
# Part A of Wave 28.0 — the deferred v27 turn-loop / daemon / metric *wiring*
# ══════════════════════════════════════════════════════════════════════════════
#
# These pin the half that had the code but not the caller (or two callers that disagreed):
#
# | id | boundary |
# |---|---|
# | `MOD-05` | a `ContextWindowExceeded` turn is parked for compaction/reshape and never burns `step.attempt` |
# | `FRIC-04` | `hive_submit` and `_on_pre_verify` share one per-turn nudge key |
# | `FRIC-03` | a landed workspace write resets the loop-entropy failure streak |
# | `FRIC-05` | 30-phrase natural opt-in corpus (hyphenated package ids excluded) |
# | `FRIC-07` | 1.5s cross-sender coordinator wake coalescing that keeps CTX-05 |
# | `TOOL-06` | the dev server holding a lane's leased ports is reaped before the lease is released |
# | `OBS-09` | `time_to_first_edit_ms`, `wasted_turn_ratio`, `evidence_substituted_by_verdict` write sites |
#
# Real SQLite buses, no LLM calls, no network. The dev-server tests inject the listener table and
# the killer, so no real process is ever spawned or signalled.

import time  # noqa: E402  (Part A section keeps its own imports next to its tests)

from _kit import load  # noqa: E402

# The package entry point must load first: the hooks/guard subpackages resolve their siblings
# through it, and a bare `load("_hooks.post_tool")` leaves a placeholder package behind.
swarm_pkg = load("__init__")
swarm_bus = load("bus")
swarm_tools = load("tools")
swarm_common = load("_tools.common")
swarm_submit = load("_tools.submit")
swarm_post_tool = load("_hooks.post_tool")
swarm_telemetry = load("_hooks.telemetry_budget")
swarm_opt_in = load("_hooks.opt_in")
swarm_session_maps = load("_hooks.session_maps")
swarm_child_turn = load("_runner.child_turn")
swarm_wake_steer = load("_runner.wake_steer")
swarm_cancel_steer = load("_runner.cancel_steer")
swarm_bridge = load("_runner.hermes_bridge")

OWNER = "sess-owner-v28a"
CONTEXT_OVERFLOW_MSG = (
    "This model's maximum context length is 8192 tokens, but you requested 20000 tokens"
)


@pytest.fixture()
def swarm_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = swarm_bus.db_path()
    monkeypatch.setattr(swarm_tools, "_db_path", lambda: db)
    conn = swarm_bus.connect(db, pooled=False)
    yield tmp_path, conn, db
    for closer in (lambda: swarm_bus.close_lineage_writer(), lambda: swarm_bus.close_pooled(db)):
        try:
            closer()
        except Exception:
            pass


def _swarm_scope(conn, sid: str = "sw-v28a") -> str:
    swarm_bus.scope_open(
        conn,
        scope_id=sid,
        root_swarm_id=sid,
        owner_session=OWNER,
        tier="B",
        vision_anchor={"goal": "close the v27 residuals"},
        loop_spec={},
    )
    return sid


def _swarm_member(conn, sid: str, session: str, name: str, role: str = "coder", *, state: str = "active") -> None:
    swarm_bus.roster_upsert(conn, sid, session, role_name=name, role_profile=role, state=state)


def _swarm_step(conn, sid: str, name: str, role: str = "coder", *, session: str = "",
                status: str = "active", packet: dict | None = None) -> int:
    step_id = int(
        swarm_bus.step_create(conn, sid, name, role_profile=role, lane_key=name, work_packet=dict(packet or {}))
    )
    conn.execute(
        "UPDATE steps SET status=?, child_session=? WHERE scope_id=? AND step_id=?",
        (status, session or None, sid, step_id),
    )
    conn.commit()
    return step_id


def _swarm_step_row(conn, sid: str, step_id: int) -> dict:
    return dict(swarm_bus.step_get(conn, sid, step_id) or {})


def _swarm_member_row(conn, sid: str, session: str) -> dict:
    return dict(
        swarm_bus.member_row(conn, sid, session)
        or swarm_bus.roster_find_by_session(conn, sid, session)
        or {}
    )


# ── MOD-05: the bridge classifier gets a live caller ────────────────────────


def test_mod05_context_overflow_parks_the_lane_without_burning_an_attempt(swarm_env, monkeypatch):
    _, conn, _ = swarm_env
    sid = _swarm_scope(conn, "sw-mod05")
    builder = "sess-builder-mod05"
    _swarm_member(conn, sid, builder, "impl", "coder")
    step_id = _swarm_step(conn, sid, "impl", session=builder)
    assert int(_swarm_step_row(conn, sid, step_id).get("attempt") or 1) == 1

    rewakes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        swarm_child_turn,
        "_schedule_context_compact_rewake",
        lambda root, scope, child, **kw: rewakes.append((scope, child)),
    )
    exc = RuntimeError(CONTEXT_OVERFLOW_MSG)
    assert swarm_bridge.classify_provider_outage(exc)["kind"] == "context_window_exceeded"
    recovery = swarm_bridge.context_overflow_recovery(conn, sid, step_id, exc, actor_session=builder)
    assert recovery["action"] == "compact" and recovery["burns_attempt"] is False

    applied = swarm_child_turn._pause_for_context_overflow(
        conn, sid, sid, builder, recovery,
        member=_swarm_member_row(conn, sid, builder), scope=swarm_bus.scope_get(conn, sid),
    )
    assert applied is True

    assert int(_swarm_step_row(conn, sid, step_id).get("attempt") or 1) == 1, (
        "a context overflow must never burn step.attempt"
    )
    member = _swarm_member_row(conn, sid, builder)
    assert str(member.get("state") or "") == "waiting"
    assert int(member.get("pending_wake") or 0) == 1
    pause = swarm_bus.scope_watchdog_state_get(conn, sid).get(swarm_child_turn._CONTEXT_PAUSE_KEY)
    assert pause and pause["action"] == "compact" and pause["step_id"] == step_id
    assert rewakes == [(sid, builder)], "a compacted lane must be re-woken once it has unwound"


def test_mod05_reshape_hands_dispatch_to_the_coordinator(swarm_env, monkeypatch):
    _, conn, _ = swarm_env
    sid = _swarm_scope(conn, "sw-mod05b")
    builder = "sess-builder-mod05b"
    _swarm_member(conn, sid, builder, "impl", "coder")
    step_id = _swarm_step(conn, sid, "impl", session=builder)
    rewakes: list[str] = []
    monkeypatch.setattr(
        swarm_child_turn, "_schedule_context_compact_rewake", lambda *a, **k: rewakes.append("x")
    )

    applied = swarm_child_turn._pause_for_context_overflow(
        conn, sid, sid, builder,
        {"ok": True, "action": "reshape", "burns_attempt": False,
         "reshape": {"children": [{"step_id": 7}]}, "payload_chars": 200_000},
        member=_swarm_member_row(conn, sid, builder), scope=swarm_bus.scope_get(conn, sid),
    )
    assert applied is True and rewakes == [], "a split step is dispatched by the coordinator, not re-woken"
    pause = swarm_bus.scope_watchdog_state_get(conn, sid).get(swarm_child_turn._CONTEXT_PAUSE_KEY)
    assert pause["action"] == "reshape" and pause["children"] == [7]
    assert int(_swarm_step_row(conn, sid, step_id).get("attempt") or 1) == 1


def test_mod05_non_context_errors_are_left_to_the_normal_failure_path(swarm_env):
    _, conn, _ = swarm_env
    sid = _swarm_scope(conn, "sw-mod05c")
    step_id = _swarm_step(conn, sid, "impl")
    distinct = swarm_bridge.context_overflow_recovery(
        conn, sid, step_id, RuntimeError("assertion failed: 1 != 2")
    )
    assert distinct["action"] == "none" and distinct["burns_attempt"] is False
    assert swarm_child_turn._pause_for_context_overflow(None, sid, sid, "sess-x", {}) is False


# ── FRIC-04: one shared per-turn nudge key ──────────────────────────────────


def test_fric04_turn_key_keeps_the_retry_contract():
    # The per-turn LRU key still separates a retry turn (attempt) inside the same step attempt.
    assert swarm_post_tool._pre_verify_turn_keys(3, 0) == ["ep:3:att:0"]
    assert swarm_post_tool._pre_verify_turn_keys(3, 1) == ["ep:3:att:1"]
    assert swarm_post_tool._pre_verify_turn_keys(3, 1, "turn-77") == ["ep:3:att:1", "turn-77"]
    # The submit-side arming key is the step attempt alone: a tool handler cannot see the host turn.
    assert swarm_telemetry.swarm_turn_nudge_key(3) == "ep:3"
    assert swarm_telemetry.swarm_turn_nudge_key("bogus") == "ep:1"


def test_fric04_evidence_rejection_arms_one_shot_turn_flag(swarm_env):
    _, conn, _ = swarm_env
    sid = _swarm_scope(conn, "sw-fric04")
    builder = "sess-fric04-builder"
    _swarm_member(conn, sid, builder, "impl", "coder")
    step_id = _swarm_step(conn, sid, "impl", session=builder)
    step = _swarm_step_row(conn, sid, step_id)
    swarm_telemetry.reset_submit_evidence_nudges_for_tests()

    swarm_submit._note_evidence_rejection(conn, sid, step, builder, step["attempt"])

    # pre_verify consumes the flag exactly once and stays quiet for this turn…
    assert swarm_telemetry.submit_evidence_nudge_armed(builder, step["attempt"]) is True
    # …and a later (retry) turn finds nothing armed, so it is nudged again (v23 C4-REG).
    assert swarm_telemetry.submit_evidence_nudge_armed(builder, step["attempt"]) is False

    metrics = swarm_bus.runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}
    assert float(metrics.get("submit_rejections") or 0) == 1.0
    assert 0.0 < float(metrics.get("wasted_turn_ratio") or 0.0) <= 1.0

    swarm_submit._note_evidence_rejection(conn, sid, step, builder, step["attempt"])
    metrics2 = swarm_bus.runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}
    assert float(metrics2.get("submit_rejections") or 0) == 2.0


def test_fric04_arm_never_outlives_the_turn_that_armed_it():
    """The submit-side arm is turn-scoped, so the *next* turn is nudged again (v23 C4-REG).

    The arming key can only name the step attempt — a tool handler never sees the host's turn
    counter — so a bare key would let one rejection silence every later turn of that attempt for
    the arm's whole TTL. The arm therefore carries the turn marker that was live when it was set.
    """
    builder = "sess-fric04-turnscope"
    swarm_telemetry.reset_submit_evidence_nudges_for_tests()
    swarm_session_maps._turn_epoch_pin(builder, 0, 0.0)  # turn 1 starts

    swarm_telemetry.note_submit_evidence_rejection(builder, 1)
    assert swarm_telemetry.submit_evidence_nudge_armed(builder, 1) is True, (
        "the same turn must stay silent after a rejected submit"
    )
    assert swarm_telemetry.submit_evidence_nudge_armed(builder, 1) is False, "the arm is one-shot"

    # Rejection late in turn 1, then the turn ends and a retry of the same attempt begins.
    swarm_telemetry.note_submit_evidence_rejection(builder, 1)
    swarm_session_maps._turn_epoch_pin(builder, 1, 111.0)
    assert swarm_telemetry.submit_evidence_nudge_armed(builder, 1) is False, (
        "an arm from the previous turn must never suppress the retry turn"
    )

    # A fresh arm inside the new turn is honoured again, and still only once.
    swarm_telemetry.note_submit_evidence_rejection(builder, 1)
    assert swarm_telemetry.submit_evidence_nudge_armed(builder, 1) is True
    assert swarm_telemetry.submit_evidence_nudge_armed(builder, 1) is False
    swarm_session_maps._turn_mut_clear(builder)
    swarm_telemetry.reset_submit_evidence_nudges_for_tests()


# ── FRIC-03: an edit that landed resets the breaker streak ──────────────────


def test_fric03_workspace_write_resets_the_loop_entropy_streak():
    sid = "sess-fric03"
    other = "sess-fric03-other"
    swarm_telemetry._failure_streak_reset_session(sid, other)
    assert swarm_telemetry._failure_streak_update(sid, "terminal", "h1", True) == 1
    assert swarm_telemetry._failure_streak_update(sid, "terminal", "h1", True) == 2
    assert swarm_telemetry._failure_streak_update(other, "terminal", "h1", True) == 1

    assert swarm_telemetry._note_workspace_write_success(sid) == 1
    assert swarm_telemetry._failure_streak_get(sid, "terminal", "h1") == 0
    assert swarm_telemetry._failure_streak_get(other, "terminal", "h1") == 1, (
        "another lane keeps its own streak"
    )
    swarm_telemetry._failure_streak_reset_session(sid, other)


# ── FRIC-05: 30-phrase explicit-only opt-in corpus ──────────────────────────

#: 15 explicit arming messages: `/swarm ...` at the start, or the exact host skill marker.
_OPT_IN_POSITIVE = (
    "/swarm build the billing dashboard",
    "/swarm refactor the auth module",
    "/swarm fix the failing test suite",
    "/swarm audit the diff",
    "/swarm ship the release",
    "/swarm migrate the parser",
    "/swarm design the API",
    "/swarm investigate the crash",
    "/swarm optimize the query",
    "/swarm clean up the config",
    "/swarm write the docs",
    "/swarm review the migration",
    "/swarm wire up the plugin",
    "The user has invoked the 'swarm' skill\nBuild the studio app",
    '[IMPORTANT: The user has invoked the "swarm" skill]\nAudit the diff',
)

#: 15 things that must never arm: natural prose, generic launch prefixes, package ids,
#: product vocabulary, idioms, and non-arming `/swarm` verbs.
_OPT_IN_NEGATIVE = (
    "Start a persistent-teammate swarm for this goal: off",
    "[swarm] Start an autonomous swarm for this goal",
    "use a swarm for the refactor",
    "start a swarm",
    "spawn a swarm of coders for this repo",
    "assemble a swarm of coders for this migration",
    "put a team of agents on the flaky CI pipeline",
    "/swarm off",
    "/swarm status",
    "/swarm help",
    "npm install swarm-js",
    "a swarm of errors appeared in the logs",
    "how do I enable Docker Swarm mode?",
    "why did a swarm hijack my session?",
    "do not use a swarm here",
)


def test_fric05_natural_opt_in_corpus_is_30_phrases():
    assert len(_OPT_IN_POSITIVE) == 15 and len(_OPT_IN_NEGATIVE) == 15
    droppers = [p for p in _OPT_IN_POSITIVE if not swarm_opt_in._is_opt_in_text_segment(p)]
    false_arms = [p for p in _OPT_IN_NEGATIVE if swarm_opt_in._is_opt_in_text_segment(p)]
    assert droppers == [], f"explicit opt-in phrasings must arm: {droppers}"
    assert false_arms == [], f"prose / prefixes / package ids / idioms must not arm: {false_arms}"


def test_fric05_launch_phrasings_survive_the_full_message_path():
    assert swarm_opt_in._is_explicit_swarm_opt_in_message("/swarm build the auth module") is True
    assert swarm_opt_in._is_explicit_swarm_opt_in_message(
        "The user has invoked the 'swarm' skill\nBuild it"
    ) is True
    assert swarm_opt_in._is_explicit_swarm_opt_in_message("spawn a swarm of coders for this repo") is False
    assert swarm_opt_in._is_explicit_swarm_opt_in_message("use a swarm for the refactor") is False
    assert swarm_opt_in._is_explicit_swarm_opt_in_message(
        "Start a persistent-teammate swarm for this goal: off"
    ) is False
    assert swarm_opt_in._is_explicit_swarm_opt_in_message("npm i swarm-js and wire up the plugin") is False


# ── FRIC-07: cross-sender coordinator wake coalescing ───────────────────────


def test_fric07_cross_sender_wakes_coalesce_inside_the_1_5s_window():
    swarm_wake_steer.reset_cross_sender_wakes_for_tests()
    assert swarm_wake_steer.COORD_WAKE_CROSS_SENDER_WINDOW_S == 1.5

    first, why_a = swarm_wake_steer._cross_wake_should_coalesce("sw-fric07", "@coord", "sess-a", now=100.0)
    assert (first, why_a) == (False, "fresh")
    second, why_b = swarm_wake_steer._cross_wake_should_coalesce("sw-fric07", "@coord", "sess-b", now=100.5)
    assert second is True and why_b == "coalesced_cross_sender_coordinator_wake"
    third, _why_c = swarm_wake_steer._cross_wake_should_coalesce("sw-fric07", "@coord", "sess-c", now=101.2)
    assert third is True, "the window slides with the batch, so a 3rd lane inside it is one wake"

    later, why_later = swarm_wake_steer._cross_wake_should_coalesce("sw-fric07", "@coord", "sess-d", now=103.0)
    assert (later, why_later) == (False, "fresh")

    swarm_wake_steer.reset_cross_sender_wakes_for_tests()
    swarm_wake_steer._cross_wake_should_coalesce("sw-fric07", "@coord", "sess-a", now=200.0)
    same, why_same = swarm_wake_steer._cross_wake_should_coalesce("sw-fric07", "@coord", "sess-a", now=200.2)
    assert (same, why_same) == (False, "same_sender")


def test_fric07_priority_directive_is_never_swallowed():
    swarm_wake_steer.reset_cross_sender_wakes_for_tests()
    swarm_wake_steer._cross_wake_should_coalesce("sw-fric07b", "@coord", "sess-a", now=300.0)
    coalesce, why = swarm_wake_steer._cross_wake_should_coalesce(
        "sw-fric07b", "@coord", "sess-b", now=300.4, priority_probe=lambda: True
    )
    assert (coalesce, why) == (False, "priority_directive")


def test_fric07_notify_owner_or_wake_wakes_the_coordinator_once_per_batch(swarm_env, monkeypatch):
    _, conn, _ = swarm_env
    sid = _swarm_scope(conn, "sw-fric07c")
    coord = "sess-coord-fric07"
    _swarm_member(conn, sid, coord, "coordinator", "coordinator")
    workers = ["sess-w1-fric07", "sess-w2-fric07"]
    for i, worker in enumerate(workers, start=1):
        _swarm_member(conn, sid, worker, f"w{i}", "coder")
        _swarm_step(conn, sid, f"lane-{i}", session=worker, status="done")
    swarm_wake_steer.reset_cross_sender_wakes_for_tests()

    calls: list[str] = []

    def _fake_wake(*args, **kwargs):
        calls.append(str(args[2] if len(args) > 2 else ""))
        return {"ok": True, "woke": True}

    monkeypatch.setattr(swarm_wake_steer, "wake_teammate", _fake_wake)

    first = swarm_wake_steer.notify_owner_or_wake(
        conn, sid, sid, coord, "[swarm] lane-1 done", by_session=workers[0], audience="submit"
    )
    second = swarm_wake_steer.notify_owner_or_wake(
        conn, sid, sid, coord, "[swarm] lane-2 done", by_session=workers[1], audience="submit"
    )
    assert first.get("woke") is True and second.get("coalesced") is True, (first, second)
    assert second.get("reason") == "coalesced_cross_sender_coordinator_wake"
    assert calls == [coord], "one coordinator wake for the whole batch"


# ── TOOL-06: dev-server daemon reaping before the lease is released ─────────


def _force_ports_busy(monkeypatch) -> None:
    monkeypatch.setattr(swarm_common, "_port_is_free", lambda *a, **k: False)


def test_tool06_reap_kills_the_listener_holding_the_leased_ports(swarm_env, monkeypatch):
    _, _conn, _ = swarm_env
    sid = "sw-tool06a"
    swarm_common.reset_port_leases_for_tests()
    lease = swarm_common.allocate_lane_port(sid, "web")
    assert lease and lease["port"] > 0
    _force_ports_busy(monkeypatch)
    killed: list[int] = []
    monkeypatch.setattr(swarm_common, "_DEV_SERVER_LISTENERS", lambda: {4242: {lease["port"]}})
    monkeypatch.setattr(
        swarm_common, "_DEV_SERVER_KILL", lambda pid, grace: killed.append(pid) or {"pid": pid, "ok": True}
    )

    report = swarm_common.reap_lane_dev_servers(sid, "web")
    assert report["ok"] is True and report["reason"] == "reaped"
    assert report["pids"] == [4242] and killed == [4242]
    assert swarm_common.lane_port_lease(sid, "web") is not None, "reaping must not drop the lease by itself"
    swarm_common.reset_port_leases_for_tests()


def test_tool06_release_reaps_before_handing_the_port_back(swarm_env, monkeypatch):
    _, _conn, _ = swarm_env
    sid = "sw-tool06b"
    swarm_common.reset_port_leases_for_tests()
    lease = swarm_common.allocate_lane_port(sid, "web")
    _force_ports_busy(monkeypatch)
    killed: list[int] = []
    monkeypatch.setattr(
        swarm_common, "_DEV_SERVER_LISTENERS", lambda: {5252: {lease["port"], lease["extra"]}}
    )
    monkeypatch.setattr(
        swarm_common, "_DEV_SERVER_KILL", lambda pid, grace: killed.append(pid) or {"pid": pid, "ok": True}
    )

    assert swarm_common.release_lane_port(sid, "web") is True
    assert killed == [5252]
    assert swarm_common.lane_port_lease(sid, "web") is None
    swarm_common.reset_port_leases_for_tests()


def test_tool06_scope_close_reaps_every_lane_and_never_hunts(swarm_env, monkeypatch):
    _, _conn, _ = swarm_env
    sid = "sw-tool06c"
    swarm_common.reset_port_leases_for_tests()
    alpha = swarm_common.allocate_lane_port(sid, "alpha")
    beta = swarm_common.allocate_lane_port(sid, "beta")
    _force_ports_busy(monkeypatch)  # a dev server really holds both leases' ports
    killed: list[int] = []
    monkeypatch.setattr(
        swarm_common, "_DEV_SERVER_LISTENERS", lambda: {6001: {alpha["port"]}, 6002: {beta["port"]}}
    )
    monkeypatch.setattr(
        swarm_common, "_DEV_SERVER_KILL", lambda pid, grace: killed.append(pid) or {"pid": pid, "ok": True}
    )

    assert swarm_common.release_scope_port_leases(sid) == 2
    assert sorted(killed) == [6001, 6002]
    assert swarm_common.lane_port_lease(sid, "alpha") is None

    # No lease + no listener is a no-op: reaping never sweeps the machine on a guess.
    noop = swarm_common.reap_lane_dev_servers(sid, "ghost")
    assert noop["ok"] is True and noop["reaped"] == []
    assert swarm_cancel_steer.reap_scope_dev_servers(sid)["ok"] is True
    wrapper = swarm_cancel_steer.reap_lane_dev_servers(sid, "alpha", sessions=("sess-x",))
    assert wrapper["ok"] is True and wrapper["pids"] == []
    swarm_common.reset_port_leases_for_tests()


def test_tool06_lane_identity_alone_is_never_evidence_for_a_kill(swarm_env, monkeypatch):
    """A reap kills a *dev server*, never "every process this lane ever spawned".

    The lane marker (``HERMES_SWARM_LANE_ID``) is in every child's environment, so treating a
    marker match as proof killed a lane's test runner and background jobs on retire — and it made
    a lane's process attribution depend on whether a reap happened to run first, which is how
    TOOL-06 broke an unrelated attribution test only in the full suite. Reaping is now a function
    of the leased ports alone.
    """
    sid = "sw-tool06d"
    swarm_common.reset_port_leases_for_tests()
    lease = swarm_common.allocate_lane_port(sid, "web")
    assert lease and lease["port"] > 0
    killed: list[int] = []

    def _env_pids(markers):
        # 7001 is a lane child that carries the lane marker but no leased-port marker.
        return [7001] if any(k in markers for k in ("SWARM_LANE_ID", "HERMES_SWARM_LANE_ID")) else []

    monkeypatch.setattr(swarm_common, "_DEV_SERVER_ENV_PIDS", _env_pids)
    monkeypatch.setattr(swarm_common, "_DEV_SERVER_LISTENERS", lambda: {7001: {9999}})
    monkeypatch.setattr(
        swarm_common, "_DEV_SERVER_KILL", lambda pid, grace: killed.append(pid) or {"pid": pid, "ok": True}
    )

    report = swarm_common.reap_lane_dev_servers(sid, "web", sessions=("sess-lane",))
    assert report["pids"] == [] and killed == [], report
    assert report["reason"] == "no_dev_server", report

    # Port evidence still reaps: the same sweep kills the listener holding the leased port.
    _force_ports_busy(monkeypatch)
    monkeypatch.setattr(swarm_common, "_DEV_SERVER_LISTENERS", lambda: {7001: {9999}, 7002: {lease["port"]}})
    report2 = swarm_common.reap_lane_dev_servers(sid, "web", sessions=("sess-lane",))
    assert report2["pids"] == [7002] and killed == [7002], report2
    swarm_common.reset_port_leases_for_tests()


# ── OBS-09: live metric write sites ─────────────────────────────────────────


def test_obs09_time_to_first_edit_is_written_once_per_step(swarm_env):
    _, conn, _ = swarm_env
    sid = _swarm_scope(conn, "sw-obs09a")
    builder = "sess-obs09-builder"
    _swarm_member(conn, sid, builder, "impl", "coder")
    step_id = _swarm_step(conn, sid, "impl", session=builder)
    started = time.time() - 2.0
    conn.execute("UPDATE steps SET started_ts=? WHERE scope_id=? AND step_id=?", (started, sid, step_id))
    conn.commit()
    step = _swarm_step_row(conn, sid, step_id)

    ms = swarm_post_tool._record_first_edit_ms(conn, sid, step)
    assert 1900 <= ms <= 6000, ms
    stored = (swarm_bus.runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}).get(
        "time_to_first_edit_ms"
    )
    assert int(float(stored)) == ms

    # A later turn must not restate "time to FIRST edit".
    assert swarm_post_tool._record_first_edit_ms(conn, sid, step) == 0
    stored2 = (swarm_bus.runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}).get(
        "time_to_first_edit_ms"
    )
    assert int(float(stored2)) == ms


def test_obs09_wasted_turn_ratio_is_a_ratio_of_blocks_to_turns(swarm_env):
    _, conn, _ = swarm_env
    sid = _swarm_scope(conn, "sw-obs09b")
    builder = "sess-obs09b-builder"
    _swarm_member(conn, sid, builder, "impl", "coder")
    _swarm_step(conn, sid, "impl", session=builder)

    assert swarm_bus.scope_metrics(conn, sid, derive=False)["wasted_turn_ratio"] == 0
    swarm_telemetry.record_scope_metric(conn, sid, "gate_blocks", inc=1)
    swarm_telemetry.record_scope_metric(conn, sid, "submit_rejections", inc=1)
    res = swarm_telemetry.record_wasted_turn_ratio(conn, sid)
    assert res["ok"] is True
    metrics = swarm_bus.scope_metrics(conn, sid, derive=False)
    assert metrics["gate_blocks"] == 1 and metrics["submit_rejections"] == 1
    assert 0.0 < float(metrics["wasted_turn_ratio"]) <= 1.0, metrics


def test_obs09_evidence_substituted_by_verdict_counts_once_per_attempt(swarm_env):
    _, conn, _ = swarm_env
    sid = _swarm_scope(conn, "sw-obs09c")
    builder = "sess-obs09c-builder"
    verifier = "sess-obs09c-verifier"
    _swarm_member(conn, sid, builder, "impl", "coder")
    _swarm_member(conn, sid, verifier, "verifier", "verifier")
    step_id = _swarm_step(conn, sid, "impl", session=builder, status="done")
    swarm_bus.artifact_add(
        conn, sid, builder, f"delta:{step_id}", type_value="delta",
        body="changed src/app.py", meta={"files": ["src/app.py"]}, step_id=step_id, attempt=1,
    )
    swarm_bus.verdict_record(conn, sid, step_id, 1, verifier, "PASS", "PASS: verified the diff by review")

    gate = swarm_bus.step_qa_gate(conn, sid, _swarm_step_row(conn, sid, step_id))
    assert gate["ok"] is True, gate
    assert gate["evidence_ok"] is False, "no exit=0 evidence was recorded for this tree"
    assert gate["evidence_substituted"] is True
    stored = swarm_bus.runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}
    assert float(stored.get("evidence_substituted_by_verdict") or 0) == 1.0

    # Reading the gate again (Board/close/submit all do) must not inflate the counter.
    swarm_bus.step_qa_gate(conn, sid, _swarm_step_row(conn, sid, step_id))
    again = swarm_bus.runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}
    assert float(again.get("evidence_substituted_by_verdict") or 0) == 1.0
    # …and the counter is part of the scope's public metric row, so the Board/HUD can read it
    # instead of the raw runtime_kv dict (`SCOPE_METRIC_KEYS` is what `scope_metrics()` returns).
    assert "evidence_substituted_by_verdict" in swarm_bus.SCOPE_METRIC_KEYS
    row = swarm_bus.scope_metrics(conn, sid, derive=False)
    assert float(row.get("evidence_substituted_by_verdict") or 0) == 1.0


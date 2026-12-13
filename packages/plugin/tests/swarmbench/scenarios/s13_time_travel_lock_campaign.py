"""Row 13 — a fork branches from the historical commit, the repo lock collides atomically, and a
two-round campaign advances without an operator turn.

* **SILENT-06** — ``POST /fork`` at the sequence where the code was v1 does **not** hand back
  ``HEAD`` (v2). The forked scope carries a 40-hex ``git_base_sha`` for v1 and its first worktree
  contains v1's bytes, not v2's.
* **LIFE2-02** — a second chat tab on the same repository is told, in a typed way, that a live
  swarm owns it (``attach`` / ``queue`` / ``isolated_branch``); ``queue`` refuses to open; and two
  concurrent acquisitions of one repository produce exactly one holder (``BEGIN IMMEDIATE``, not a
  last-writer-wins race).
* **SILENT-04** — a bounded two-round campaign moves Round 1 → Round 2 by itself when the round
  verifies, writes a ``morning_digest``, and stops at the round cap instead of opening Round 3.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading

from ..harness import GIT_ENV, bus, git, init, tools, worktrees_git, write_text
from .base import Case, as_json

PREFIX = "/api/plugins/hermes-swarm"


def _client():
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    from _kit import authed_app

    plugin_api = __import__("swarm_bus_test_pkg.dashboard.plugin_api", fromlist=["plugin_api"])
    app = FastAPI()
    app.include_router(plugin_api.router, prefix=PREFIX)
    return TestClient(authed_app(app), raise_server_exceptions=False)


def _bus_root(room):
    return room.home / "plugin-data" / "swarm-bus"


def _commit_at(repo, rel: str, text: str, message: str, when: str) -> str:
    """Commit with a pinned committer/author date.

    A fork resolves "the commit that was HEAD at the cut" with ``rev-list --before=@cutoff``, and
    commit timestamps are second-granular: two commits inside one second make that question
    ambiguous. Pinning the historical commit's date makes the fixture deterministic instead of
    sleeping and hoping, which is the same trick git fixture kits use.
    """
    write_text(repo, rel, text)
    git(repo, "add", "-A")
    proc = subprocess.run(
        ["git", "commit", "-q", "-m", message],
        cwd=str(repo),
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when},
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"git commit failed in {repo}: {proc.stderr or proc.stdout}")
    return git(repo, "rev-parse", "HEAD")


def run(room, case: Case) -> None:
    repo = room.project
    # The accepted baseline, dated far in the past so "the commit that was HEAD at the cut" is
    # unambiguous (commit timestamps are second-granular).
    sha_v1 = _commit_at(repo, "version.txt", "v1\n", "v1 (dated baseline)", "2020-01-01T00:00:00 +0000")

    payload = room.launch("Keep the generator honest about its version", paths=["version.txt"], profile="P5")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")
    case.check("scope_opened_on_a_real_commit", len(sha_v1) == 40, sha_v1)

    # The historical cut: one board message after v1 landed. Everything after it is the future.
    cut_seq = bus.post_msg(room.conn, room.scope_id, room.owner, "owner", "info", "baseline accepted as v1", parse_mentions=False)
    sha_v2 = _commit_at(repo, "version.txt", "v2\n", "v2 after the cut", "2030-01-01T00:00:00 +0000")
    case.check("head_moved_past_the_cut", sha_v2 != sha_v1 and git(repo, "rev-parse", "HEAD") == sha_v2, f"{sha_v1[:10]} -> {sha_v2[:10]}")

    # ── SILENT-06: POST /fork branches from v1, not from HEAD ────────────────
    client = _client()
    headers = {"x-hermes-session-id": room.owner}
    body = {"viewer": room.owner, "scope_id": room.scope_id, "swarm": room.root_id or room.scope_id, "at_seq": int(cut_seq), "steer_note": "bench: fork at v1"}
    response = client.post(f"{PREFIX}/fork", json=body, headers=headers)
    fork = response.json() if response.status_code == 200 else {}
    case.extras["fork_route_status"] = response.status_code
    if not (response.status_code == 200 and fork.get("ok", True) and (fork.get("forked_scope_id") or fork.get("scope_id"))):
        # Same honesty rule the cockpit row uses: the bus primitive the route calls is still
        # exercised, and the route's refusal is recorded instead of being papered over.
        case.gap(f"POST /fork refused the owner ({response.status_code}: {as_json(fork)[:200]}); the fork primitive was exercised directly")
        fork = dict(bus.fork_scope_from_seq(room.conn, room.scope_id, at_seq=int(cut_seq), steer_note="bench: fork at v1") or {})
    forked_id = str(fork.get("forked_scope_id") or fork.get("scope_id") or "")
    case.check("fork_created", bool(fork.get("ok")) and bool(forked_id) and forked_id != room.scope_id, as_json(fork)[:400])
    case.extras["fork"] = {
        "forked_scope": forked_id,
        "git_commit_sha": str(fork.get("git_commit_sha") or ""),
        "base_source": str(fork.get("base_source") or ""),
    }
    case.check(
        "fork_branches_from_the_historical_commit",
        str(fork.get("git_commit_sha") or "").lower() == sha_v1,
        f"fork base {str(fork.get('git_commit_sha') or '')[:10]} vs v1 {sha_v1[:10]} vs HEAD {sha_v2[:10]}",
    )
    case.check("fork_base_is_not_head", str(fork.get("git_commit_sha") or "").lower() != sha_v2, sha_v2[:10])
    case.check("fork_base_is_a_real_commit", len(str(fork.get("git_base_sha") or "")) == 40, str(fork.get("git_base_sha") or ""))
    case.check("fork_reports_where_the_base_came_from", bool(str(fork.get("base_source") or "")), str(fork.get("base_source") or ""))
    case.check(
        "fork_base_comes_from_history_not_head",
        str(fork.get("base_source") or "") in ("history", "history-git-time", "step"),
        str(fork.get("base_source") or ""),
    )
    forked_scope = bus.scope_get(room.conn, forked_id) or {}
    forked_spec = json.loads(str(forked_scope.get("loop_spec_json") or "{}"))
    case.check("forked_scope_carries_the_historical_base", str(forked_spec.get("git_base_sha") or "").lower() == sha_v1, as_json(forked_spec)[:300])
    if forked_id:
        wt = worktrees_git.provision_worker_worktree(str(repo), str(_bus_root(room)), forked_id, "fork-coder", sha_v1) or {}
        fork_wt = str(wt.get("worktree_path") or "")
        case.extras["fork_worktree"] = fork_wt
        if fork_wt:
            from pathlib import Path

            bytes_v1 = Path(fork_wt).joinpath("version.txt").read_text(encoding="utf-8")
            case.check("fork_worktree_holds_the_historical_bytes", bytes_v1.strip() == "v1", bytes_v1.strip())
            case.check("project_root_still_holds_head", (repo / "version.txt").read_text(encoding="utf-8").strip() == "v2", "v2")

    # ── LIFE2-02: a second tab on the same repo is a typed collision ─────────
    init.mark_swarm_opt_in("bench-tab-b")
    init.mark_swarm_opt_in("bench-tab-c")
    tab_b = json.loads(
        tools.hive_scope(
            {"action": "open", "goal": "second tab on the same repo", "cwd": str(repo), "scope_id": f"{room.scope_id}-tab-b"},
            session_id="bench-tab-b",
        )
    )
    case.extras["tab_b"] = {
        "ok": bool(tab_b.get("ok")),
        "error_code": str(tab_b.get("error_code") or ""),
        "repo_collision": tab_b.get("repo_collision"),
        "holder": str(((tab_b.get("holder") or {}).get("root_swarm_id") or tab_b.get("repo_collision") or ""))[:80],
    }
    typed_choice = bool(tab_b.get("choices")) or str(tab_b.get("error_code") or "") == "repo_collision"
    case.check(
        "second_tab_is_told_who_owns_the_repo",
        bool(tab_b.get("ok")) or str(tab_b.get("error_code") or "") == "repo_collision",
        as_json(tab_b)[:400],
    )
    case.check("second_tab_gets_the_typed_choice", typed_choice, as_json(tab_b.get("choices") or tab_b.get("error_code"))[:300])
    holder_root = str((tab_b.get("holder") or {}).get("root_swarm_id") or tab_b.get("repo_collision") or "")
    case.check("second_tab_names_the_live_holder", holder_root in ("", room.root_id or room.scope_id), f"{holder_root[:40]} vs {room.root_id}")

    tab_c = json.loads(
        tools.hive_scope(
            {"action": "open", "goal": "wait for the repo", "cwd": str(repo), "repo_mode": "queue", "scope_id": f"{room.scope_id}-tab-c"},
            session_id="bench-tab-c",
        )
    )
    case.extras["tab_c"] = {"ok": bool(tab_c.get("ok")), "error_code": str(tab_c.get("error_code") or ""), "queued": bool(tab_c.get("queued"))}
    case.check("queue_mode_refuses_to_open", tab_c.get("ok") is False and str(tab_c.get("error_code")) == "repo_busy", as_json(tab_c)[:400])
    case.check("queue_mode_says_what_to_wait_for", bool(tab_c.get("queued")) and bool(tab_c.get("wait_on")), as_json(tab_c)[:300])

    # Atomicity: two live roots racing for one repository cannot both win.
    race_repo = room.tmp / "race-repo"
    race_repo.mkdir(parents=True, exist_ok=True)
    (race_repo / "README.md").write_text("race\n", encoding="utf-8")
    second_scope = f"{room.scope_id}-race"
    bus.scope_open(room.conn, root_swarm_id=second_scope, owner_session="bench-tab-d", vision_anchor="race", scope_id=second_scope)
    results: list[dict] = []
    lock = threading.Lock()

    def _acquire(root: str, sess: str) -> None:
        res = bus.workspace_lock_acquire(str(race_repo), root, sess)
        with lock:
            results.append({"root": root, "ok": bool(res.get("ok")), "acquired": bool(res.get("acquired")), "collision": bool(res.get("collision"))})

    threads = [
        threading.Thread(target=_acquire, args=(str(room.scope_id), room.owner)),
        threading.Thread(target=_acquire, args=(second_scope, "bench-tab-d")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    winners = [r for r in results if r["acquired"]]
    losers = [r for r in results if r["collision"]]
    case.extras["lock_race"] = {"results": results, "winners": len(winners), "losers": len(losers)}
    case.check("two_racers_both_ran", len(results) == 2, as_json(results))
    case.check("exactly_one_holder", len(winners) == 1, as_json(results))
    case.check("the_loser_is_a_typed_collision", len(losers) == 1, as_json(results))
    probe = bus.workspace_lock_probe(str(race_repo))
    case.check("one_lock_row_remains_live", bool(probe.get("held")) and bool(probe.get("live")), as_json(probe)[:300])

    # ── SILENT-04: round 1 verifies and round 2 starts with no operator turn ─
    campaign_scope = f"{room.scope_id}-campaign"
    bus.scope_open(
        room.conn,
        root_swarm_id=campaign_scope,
        owner_session=room.owner,
        tier="A",
        vision_anchor="Ship the two-round campaign",
        scope_id=campaign_scope,
    )
    campaign = bus.campaign_open(
        room.conn,
        scope_id=campaign_scope,
        owner_session=room.owner,
        goal="Ship the two-round campaign",
        mode="bounded",
        max_epochs=2,
    )
    campaign_id = str(campaign.get("campaign_id") or "")
    case.check("campaign_opened", bool(campaign_id), as_json(campaign)[:300])
    first_epoch = bus.epoch_start(room.conn, campaign_id, scope_id=campaign_scope) if campaign_id else {}
    case.check("round_one_started", int((first_epoch or {}).get("epoch_num") or 0) == 1, as_json(first_epoch)[:200])

    round_one = [
        bus.step_create(room.conn, campaign_scope, f"round1-{i}", role_profile="coder", lane_key=f"round1-{i}")
        for i in (1, 2)
    ]
    for step_id in round_one:
        bus.step_submit(room.conn, campaign_scope, step_id, room.owner, "done", summary=f"round1 step {step_id} landed")
    advanced = _round_hook(room, campaign_scope, int(round_one[-1]))
    campaign_view = (advanced.get("campaign") or {}) if isinstance(advanced, dict) else {}
    case.extras["campaign"] = {
        "action": str(campaign_view.get("action") or ""),
        "epoch": campaign_view.get("epoch"),
        "next_epoch": campaign_view.get("next_epoch"),
    }
    case.check("round_one_advances_autonomously", str(campaign_view.get("action")) == "campaign_round_advanced", as_json(advanced)[:400])
    case.check("round_two_is_the_active_round", int(campaign_view.get("next_epoch") or 0) == 2, as_json(campaign_view)[:200])
    row = bus.campaign_get(room.conn, campaign_id) if campaign_id else {}
    case.check("campaign_is_still_active_in_round_two", str(row.get("state") or "") == "active" and int(row.get("current_epoch") or 0) == 2, as_json(row)[:300])
    digest = str(row.get("morning_digest") or "")
    case.check("next_round_ships_a_digest", bool(digest.strip()) and "epoch 2" in digest, digest[:300])

    round_two = bus.step_create(room.conn, campaign_scope, "round2-1", role_profile="coder", lane_key="round2-1")
    bus.step_submit(room.conn, campaign_scope, round_two, room.owner, "done", summary="round2 step landed")
    stopped = _round_hook(room, campaign_scope, int(round_two))
    stopped_view = (stopped.get("campaign") or {}) if isinstance(stopped, dict) else {}
    final = bus.campaign_get(room.conn, campaign_id) if campaign_id else {}
    case.extras["campaign"]["stop_action"] = str(stopped_view.get("action") or "")
    case.extras["campaign"]["stop_state"] = str(final.get("state") or "")
    case.check("round_cap_stops_the_campaign", str(stopped_view.get("action")) == "campaign_round_stopped", as_json(stopped)[:400])
    case.check("campaign_is_completed_not_advanced", str(final.get("state") or "") == "completed" and int(final.get("current_epoch") or 0) == 2, as_json(final)[:300])
    epochs = room.conn.execute(
        "SELECT epoch_num, state FROM epochs WHERE campaign_id=? ORDER BY epoch_num", (campaign_id,)
    ).fetchall()
    case.check("no_third_round_was_opened", [int(r["epoch_num"]) for r in epochs] == [1, 2], as_json([dict(r) for r in epochs]))

    # The parent scope still needs a real lane + independent verdict, or its own close gate (rightly)
    # refuses: the two legs above ran on separate scopes and never touched this one's plan.
    room.lane("coder-1", paths=["version.txt"])
    room.write("coder-1", "version.txt", "v1\n")
    submit = room.submit("coder-1", summary="keep the generator on the v1 contract", files=["version.txt"])
    case.check("parent_lane_submitted", bool(submit.get("ok")), as_json(submit)[:300])
    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "version.txt still reports the accepted baseline",
            "evidence": ["version.txt"],
        },
    )
    case.check("parent_verdict_recorded", bool(verdict.get("ok")), as_json(verdict)[:300])


def _round_hook(room, scope_id: str, step_id: int) -> dict:
    """The outer loop's own round hook, called exactly as the runner calls it."""
    from ..harness import loop_driver

    return dict(loop_driver.on_step_completed(None, room.conn, scope_id, int(step_id)) or {})

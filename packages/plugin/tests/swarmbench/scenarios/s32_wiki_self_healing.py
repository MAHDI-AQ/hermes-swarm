"""Row 32 — Wave 28.13 Compiled wiki institutional memory and metacognitive self-healing.

* The locked seven-page wiki plus global ``taste.md``; ``DECISIONS.md`` alerts on topic
  contradictions and refuses a blocking contradiction.
* The SHA-256 extract cache reuses extracts without re-running the extractor; ``/swarm
  onboard`` renders an accurate catch-up brief from the compiled wiki.
* Mid-flight specialist recruitment dedupes/caps, the Orthogonal Pivot blocks a twice-failed
  strategy, and Silent Apprentice preference pills write an accepted preference to taste.md.
"""

from __future__ import annotations

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, as_json

wiki = load("_spaces.wiki")
apprentice = load("_spaces.apprentice")
commands = load("commands")

BASE_JS = "export const value = 1;\n"
LANDED_JS = "export const value = 2;\n"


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
            "summary": "independent check passed for the wiki/self-healing run",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS", as_json(verdict)[:300])


def run(room, case: Case) -> None:
    _start(room, case, "Keep the compiled wiki memory accurate while self-healing")
    swarm = room.project / ".swarm"
    home = room.home

    # ── locked wiki pages + DECISIONS contradictions ──
    ensured = wiki.ensure_wiki(swarm)
    case.check("seven_locked_wiki_pages", ensured["ok"] is True and set(ensured["locked"]) == {"INDEX", "MAP", "LANDMINES", "DECISIONS", "GLOSSARY", "ENTITIES", "LESSONS"} and all((swarm / "wiki" / f"{n}.md").is_file() for n in wiki.WIKI_PAGES), as_json(ensured)[:300])
    locked = wiki.write_wiki_page(swarm, "RANDOM", "x")
    case.check("wiki_refuses_unlocked_page", locked["ok"] is False and "locked" in locked["error"], as_json(locked)[:200])
    wiki.write_wiki_page(swarm, "LANDMINES", "- Never edit generated plugin.js by hand\n", append=True)
    t0 = 1_700_000_000.0
    first = wiki.record_decision(swarm, "Use SQLite for storage", topic="storage", choice="sqlite", rationale="zero ops", now=t0)
    second = wiki.record_decision(swarm, "Use Postgres for storage", topic="storage", choice="postgres", now=t0 + 100)
    kinds = [c["kind"] for c in second.get("contradictions") or []]
    case.check("decisions_contradiction_alert", first["ok"] is True and first["alert"] is False and second["alert"] is True and "topic_conflict" in kinds and any(c["id"] == "D-0001" for c in second["contradictions"]), as_json(second)[:400])
    check = wiki.check_decision(swarm, "We should stop using sqlite for storage and switch to postgres")
    case.check("decisions_free_text_contradiction", check["alert"] is True and check["contradictions"][0]["kind"] == "negated_choice" and "postgres" in check["contradictions"][0]["new_choice"], as_json(check)[:300])
    before_decisions = (swarm / "wiki" / "DECISIONS.md").read_text(encoding="utf-8")
    blocked = wiki.record_decision(swarm, "Use MySQL for storage", topic="storage", choice="mysql", block=True, now=t0)
    case.check("blocking_contradiction_refused", blocked["recorded"] is False and blocked["blocked"] is True and (swarm / "wiki" / "DECISIONS.md").read_text(encoding="utf-8") == before_decisions, as_json(blocked)[:300])

    # ── SHA-256 extract cache ──
    calls = {"n": 0}

    def extract(source):
        calls["n"] += 1
        return f"TEXT[{len(source)}]"

    pdf_bytes = b"%PDF-1.7 fake bytes for the extract cache"
    first_extract = wiki.extract_with_cache(swarm, pdf_bytes, extract, kind="pdf", source_url="https://example.test/a.pdf")
    second_extract = wiki.extract_with_cache(swarm, pdf_bytes, extract)
    key = wiki.extract_cache_key(pdf_bytes)
    case.check("extract_cache_sha256_key", first_extract["ok"] is True and first_extract["cached"] is False and len(key) == 64 and key == wiki.sha256_hex(pdf_bytes) and (swarm / "wiki" / ".cache" / "extracts" / f"{key}.json").is_file(), as_json(first_extract)[:300])
    case.check("extract_cache_hit_no_reextract", second_extract["ok"] is True and second_extract["cached"] is True and calls["n"] == 1 and second_extract["text"] == first_extract["text"], f"extractor calls={calls['n']}")

    # ── /swarm onboard catch-up brief ──
    wiki.add_taste_preference("Keep replies concise", home=home, slot="tone")
    wiki.add_fact(swarm, "Primary DB is SQLite", ttl_days=None, topic="db", now=t0)
    onboard = commands._onboard_text(room.ctx, room.owner, "")
    case.check("onboard_command_renders_brief", "Swarm onboard" in onboard and "D-0001" in onboard and "Use SQLite for storage" in onboard and "Keep replies concise" in onboard and "Primary DB is SQLite" in onboard, onboard[:400])

    # ── mid-flight specialist recruitment (dedupe + cap) ──
    rec = apprentice.recruit_specialist("database index tuning", scope_id=room.scope_id, reason="slow queries", swarm_dir=swarm, now=2000.0)
    dup = apprentice.recruit_specialist("database index tuning", scope_id=room.scope_id, swarm_dir=swarm)
    case.check("mid_flight_recruit_creates_specialist", rec["ok"] is True and rec["recruited"] is True and str(rec["role"]["role"]).startswith("specialist-") and rec["spawn_request"]["fresh"] is True and (swarm / "brain" / "recruited_roles.json").is_file(), as_json(rec)[:300])
    case.check("mid_flight_recruit_dedupes", dup["ok"] is True and dup["recruited"] is False and dup["reason"] == "already_on_team" and dup["matched"]["role"] == rec["role"]["role"], as_json(dup)[:200])
    recruiter = apprentice.SpecialistRecruiter(max_recruits=1, state_path=room.tmp / "recruits.json")
    c1 = recruiter.consider("accessibility audit", scope_id=room.scope_id, now=2000.0)
    c2 = recruiter.consider("graphql schema design", scope_id=room.scope_id, now=2000.0)
    reloaded_recruiter = apprentice.SpecialistRecruiter(max_recruits=3, state_path=room.tmp / "recruits.json")
    case.check("mid_flight_recruit_caps_and_persists", c1["recruited"] is True and c2["recruited"] is False and c2["reason"] == "recruit_cap" and reloaded_recruiter.snapshot()["count"] == 1, as_json(reloaded_recruiter.snapshot())[:200])

    # ── Orthogonal Pivot blocks a twice-failed strategy ──
    pivot_state = room.tmp / "pivot.json"
    policy = apprentice.PivotPolicy(failure_limit=2, state_path=pivot_state)
    strategy = "add retry loop with timeout 30"
    policy.record_attempt("task-1", strategy, False, note="still times out", now=2000.0)
    policy.record_attempt("task-1", strategy, False, note="timed out again", now=2001.0)
    blocked_check = policy.check("task-1", strategy)
    near_check = policy.check("task-1", "add retry loop with timeout 60")
    orthogonal = policy.check("task-1", "switch to event-driven webhook callbacks")
    choice = policy.choose("task-1", [strategy, "add retry loop with timeout 60", "switch to event-driven webhook callbacks"])
    reloaded_policy = apprentice.PivotPolicy(failure_limit=2, state_path=pivot_state)
    case.check("orthogonal_pivot_blocks_twice_failed", blocked_check["blocked"] is True and blocked_check["reason"] == "twice_failed_strategy" and near_check["blocked"] is True, as_json(blocked_check)[:300])
    case.check("orthogonal_pivot_allows_orthogonal", orthogonal["allowed"] is True and orthogonal["reason"] == "orthogonal" and choice["candidate"] == "switch to event-driven webhook callbacks" and len(choice["blocked"]) == 2, as_json(choice)[:300])
    case.check("orthogonal_pivot_persists", reloaded_policy.pivot_required("task-1") is True and reloaded_policy.is_blocked("task-1", strategy) is True, "pivot ledger reloaded")

    # ── Silent Apprentice preference pill -> taste.md ──
    app = apprentice.PreferenceApprentice(swarm_dir=swarm, home=home, now_fn=lambda: 6000.0)
    edit1 = {"kind": "edit", "before": "def f():\n\treturn 1\n", "after": "def f():\n    return 1\n", "target": "f.py"}
    edit2 = {"type": "edited", "before": "if x:\n\tprint(x)\n", "after": "if x:\n    print(x)\n"}
    app.observe(edit1)
    app.observe(edit2)
    pills = app.propose_pills()
    indent = [p for p in pills if p["key"] == "style.indent"]
    case.check("apprentice_proposes_preference_pill", len(indent) == 1 and indent[0]["value"] == "spaces" and indent[0]["label"] == "Use spaces for indentation" and indent[0]["actions"] == ["accept", "dismiss"] and indent[0]["evidence"] == 2, as_json(indent)[:300])
    accepted = app.accept_pill(indent[0]["id"]) if indent else {"ok": False}
    taste_text = (home / "swarm" / "taste.md").read_text(encoding="utf-8") if (home / "swarm" / "taste.md").is_file() else ""
    case.check("apprentice_accept_writes_taste", accepted.get("ok") is True and accepted.get("accepted") is True and accepted.get("written") is True and "`style.indent`: Use spaces for indentation" in taste_text and app.pending_pills() == [], taste_text[:300])

    _close_lane(room, case)

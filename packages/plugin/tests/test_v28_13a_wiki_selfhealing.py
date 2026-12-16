"""Wave 28.13A — compiled ``.swarm/wiki/`` institutional memory & metacognitive self-healing.

Hermetic tests: throwaway ``HERMES_HOME`` and temp directories, explicit clocks, zero
LLM/network calls.

| behaviour | test |
|---|---|
| seven locked wiki pages + global ``taste.md`` | ``test_wiki_locks_seven_pages_and_global_taste`` |
| ``taste.md`` preference insert + dedupe | ``test_taste_preferences_dedupe_and_sections`` |
| ``DECISIONS.md`` contradiction alerts (topic + free text) and block mode | ``test_decisions_contradiction_alerts`` |
| SHA-256 extract cache reuses extracts without re-running the extractor | ``test_extract_cache_sha256_hits_without_reextracting`` |
| ``ttl_days`` aging prunes expired facts and syncs INDEX.md | ``test_ttl_days_ages_ephemeral_facts`` |
| ``/swarm onboard`` catch-up brief accuracy, expiry and truncation | ``test_onboard_catch_up_brief_accuracy`` |
| ``/swarm import-memory`` routing, contradiction alert and idempotency | ``test_import_memory_routes_and_is_idempotent`` |
| Cockpit inspector read model | ``test_wiki_inspector_read_model`` |
| mid-flight specialist recruitment dedupe + cap + persistence | ``test_mid_flight_specialist_recruitment_dedupes_and_caps`` |
| Orthogonal Pivot forbids twice-failed strategies & near-duplicates | ``test_orthogonal_pivot_blocks_twice_failed_strategy`` |
| fresh-mind respawn packet carries facts and forbids repeats | ``test_fresh_mind_respawn_packet_forbids_repeat`` |
| 12s non-blocking 3-Vibe Sketch (A/B/C) | ``test_three_vibe_sketch_is_12s_non_blocking`` |
| Silent Apprentice edit signals -> pills -> taste.md | ``test_silent_apprentice_preference_pills_write_taste`` |
| preference conflicts trigger ``ctx.fork_session``; dismiss; directives | ``test_apprentice_cycle_conflict_fork_and_dismiss`` |
| dead-source / paywall rerouting | ``test_dead_source_and_paywall_rerouting`` |
"""

from __future__ import annotations

import pytest

from _kit import load

wiki = load("_spaces.wiki")
apprentice = load("_spaces.apprentice")

DAY = 86400.0


@pytest.fixture()
def hermes_home(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(home / "plugin-data"))
    return home


# ── wiki pages & taste.md ─────────────────────────────────────────────────────
def test_wiki_locks_seven_pages_and_global_taste(hermes_home, tmp_path):
    swarm = tmp_path / "project" / ".swarm"
    res = wiki.ensure_wiki(swarm)
    assert res["ok"] is True
    assert set(res["locked"]) == set(wiki.WIKI_PAGES) == {
        "INDEX", "MAP", "LANDMINES", "DECISIONS", "GLOSSARY", "ENTITIES", "LESSONS"
    }
    for name in wiki.WIKI_PAGES:
        path = swarm / "wiki" / f"{name}.md"
        assert path.is_file(), name
        assert f"# {name}" in path.read_text(encoding="utf-8")
    assert wiki.ensure_wiki(swarm)["created"] == []

    # Locked set: arbitrary page names and traversal are refused.
    for bad_name in ("../evil", "RANDOM", "", "INDEX/../../x"):
        bad = wiki.write_wiki_page(swarm, bad_name, "x")
        assert bad["ok"] is False, bad_name
        assert "locked" in bad["error"]
    assert not (swarm / "evil.md").exists()
    assert not (swarm / "wiki" / "RANDOM.md").exists()

    ok = wiki.write_wiki_page(swarm, "lessons", "- lesson one\n", append=True)
    assert ok["ok"] is True and ok["page"] == "LESSONS"
    assert "- lesson one" in (swarm / "wiki" / "LESSONS.md").read_text(encoding="utf-8")

    taste = wiki.ensure_taste()
    assert taste.is_file()
    assert taste == hermes_home / "swarm" / "taste.md"
    assert wiki.taste_path() == taste


def test_taste_preferences_dedupe_and_sections(hermes_home):
    path = wiki.ensure_taste()
    assert path == hermes_home / "swarm" / "taste.md"
    first = wiki.add_taste_preference("Keep replies concise", slot="tone")
    second = wiki.add_taste_preference("keep replies concise")
    assert first["ok"] is True and first["written"] is True
    assert second["ok"] is True and second["duplicate"] is True and second["written"] is False
    third = wiki.add_taste_preference("No emoji in commit messages")
    assert third["ok"] is True and third["written"] is True
    text = wiki.read_taste()
    assert text.count("## Preferences") == 1
    assert text.count("Keep replies concise") == 1
    assert "`tone`: Keep replies concise" in text
    assert "- No emoji in commit messages" in text
    assert wiki.add_taste_preference("   ")["ok"] is False


# ── DECISIONS.md contradiction detection ──────────────────────────────────────
def test_decisions_contradiction_alerts(tmp_path):
    swarm = tmp_path / "p" / ".swarm"
    t0 = 1_700_000_000.0
    first = wiki.record_decision(
        swarm, "Use SQLite for storage", topic="storage", choice="sqlite", rationale="zero ops", now=t0
    )
    assert first["ok"] is True and first["recorded"] is True and first["alert"] is False
    assert first["decision"]["id"] == "D-0001"
    assert first["decision"]["topic"] == "storage" and first["decision"]["choice"] == "sqlite"

    second = wiki.record_decision(
        swarm, "Use Postgres for storage", topic="storage", choice="postgres", now=t0 + 100
    )
    assert second["ok"] is True and second["recorded"] is True and second["alert"] is True
    assert second["decision"]["id"] == "D-0002"
    kinds = [c["kind"] for c in second["contradictions"]]
    assert "topic_conflict" in kinds
    assert any(c["id"] == "D-0001" and c["prior_choice"] == "sqlite" for c in second["contradictions"])
    assert "D-0001" in second["message"]

    entries = wiki.parse_decisions(swarm / "wiki" / "DECISIONS.md")
    assert [e["id"] for e in entries] == ["D-0001", "D-0002"]
    assert entries[0]["status"] == "accepted"

    # Free-text check flags negations of a prior choice and extracts the replacement.
    chk = wiki.check_decision(swarm, "We should stop using sqlite for storage and switch to postgres")
    assert chk["ok"] is True and chk["alert"] is True
    assert chk["contradictions"][0]["kind"] == "negated_choice"
    assert chk["contradictions"][0]["prior_choice"] == "sqlite"
    assert "postgres" in chk["contradictions"][0]["new_choice"]
    assert wiki.check_decision(swarm, "SQLite remains the storage engine")["alert"] is False

    # Pure detector + title-derived topic/choice heuristic ("Use X for Y").
    alerts = wiki.detect_contradictions(
        "Never use sqlite again",
        [{"id": "D-0009", "title": "Use sqlite for storage", "topic": "storage", "choice": "sqlite", "status": "accepted"}],
    )
    assert len(alerts) == 1 and alerts[0]["id"] == "D-0009"
    derived_1 = wiki.record_decision(swarm, "Use SQLite for the coordination store", now=t0)
    derived_2 = wiki.record_decision(swarm, "Use Postgres for the coordination store", now=t0)
    assert derived_1["alert"] is False and derived_2["alert"] is True
    assert derived_2["decision"]["topic"] == "coordination-store"

    # block=True refuses to write a contradicting decision.
    before = (swarm / "wiki" / "DECISIONS.md").read_text(encoding="utf-8")
    blocked = wiki.record_decision(
        swarm, "Use MySQL for storage", topic="storage", choice="mysql", block=True, now=t0
    )
    assert blocked["ok"] is True and blocked["recorded"] is False and blocked["blocked"] is True
    assert blocked["alert"] is True and blocked["decision"] is None
    after = (swarm / "wiki" / "DECISIONS.md").read_text(encoding="utf-8")
    assert after == before

    # Explicit supersede resolves the conflict without alerting.
    superseded = wiki.record_decision(
        swarm, "Use MySQL for storage", topic="storage", choice="mysql",
        supersedes="D-0001, D-0002", now=t0,
    )
    assert superseded["recorded"] is True
    assert superseded["decision"]["supersedes"] == ["D-0001", "D-0002"]
    active_ids = [d["id"] for d in wiki.active_decisions(wiki.parse_decisions(swarm / "wiki" / "DECISIONS.md"))]
    assert "D-0001" not in active_ids and "D-0002" not in active_ids


# ── SHA-256 extract cache ─────────────────────────────────────────────────────
def test_extract_cache_sha256_hits_without_reextracting(tmp_path):
    swarm = tmp_path / "p" / ".swarm"
    pdf_bytes = b"%PDF-1.7 fake bytes for the extract cache"
    calls = {"n": 0}

    def extract(source):
        calls["n"] += 1
        return f"TEXT[{len(source)}]"

    first = wiki.extract_with_cache(
        swarm, pdf_bytes, extract, kind="pdf", source_url="https://example.test/a.pdf"
    )
    assert first["ok"] is True and first["cached"] is False and calls["n"] == 1
    assert first["text"] == f"TEXT[{len(pdf_bytes)}]"
    assert first["kind"] == "pdf"
    key = wiki.extract_cache_key(pdf_bytes)
    assert key == wiki.sha256_hex(pdf_bytes) and len(key) == 64
    cache_file = swarm / "wiki" / ".cache" / "extracts" / f"{key}.json"
    assert cache_file.is_file()

    second = wiki.extract_with_cache(swarm, pdf_bytes, extract)
    assert second["ok"] is True and second["cached"] is True
    assert calls["n"] == 1
    assert second["text"] == first["text"] and second["sha256"] == key

    other = pdf_bytes + b"v2"
    third = wiki.extract_with_cache(swarm, other, extract)
    assert third["ok"] is True and third["cached"] is False and calls["n"] == 2
    assert wiki.extract_cache_key(other) != key

    # Text (web) sources are cached by SHA-256 of the UTF-8 content too.
    web = "hello web extract"
    put = wiki.put_cached_extract(swarm, web, "cached body", kind="web", source_url="https://example.test/w")
    assert put["ok"] is True
    hit = wiki.get_cached_extract(swarm, web)
    assert hit is not None and hit["text"] == "cached body" and hit["cached"] is True
    assert wiki.get_cached_extract(swarm, "miss") is None
    assert wiki.extract_cache_stats(swarm)["entries"] == 3

    # Extractor failures come back as dicts, never raise, and are not cached.
    def boom(_source):
        raise RuntimeError("nope")

    bad = wiki.extract_with_cache(swarm, b"boom", boom)
    assert bad["ok"] is False and "nope" in bad["error"] and bad["cached"] is False
    assert wiki.get_cached_extract(swarm, b"boom") is None


# ── ttl_days aging ────────────────────────────────────────────────────────────
def test_ttl_days_ages_ephemeral_facts(tmp_path):
    swarm = tmp_path / "p" / ".swarm"
    t0 = 1_700_000_000.0
    short = wiki.add_fact(swarm, "API key rotates weekly", ttl_days=7, topic="ops", now=t0)
    permanent = wiki.add_fact(swarm, "Repo uses snake_case", ttl_days=None, topic="style", now=t0)
    assert short["ok"] is True and short["fact"]["expires_at"] == t0 + 7 * DAY
    assert short["fact"]["expired"] is False
    assert permanent["ok"] is True and permanent["fact"]["expires_at"] is None

    assert len(wiki.list_facts(swarm, now=t0 + 3 * DAY)) == 2
    index = (swarm / "wiki" / "INDEX.md").read_text(encoding="utf-8")
    assert "API key rotates weekly" in index and "Repo uses snake_case" in index
    assert "_(ttl 7d)_" in index

    # Live reads filter expired facts even before pruning.
    assert [f["text"] for f in wiki.list_facts(swarm, now=t0 + 8 * DAY)] == ["Repo uses snake_case"]
    all_facts = wiki.list_facts(swarm, now=t0 + 8 * DAY, include_expired=True)
    assert len(all_facts) == 2 and sum(1 for f in all_facts if f["expired"]) == 1

    aged = wiki.age_facts(swarm, now=t0 + 8 * DAY)
    assert aged["ok"] is True and aged["pruned"] is True
    assert aged["expired"] == 1 and aged["remaining"] == 1
    assert aged["total"] == 2 and len(aged["expired_ids"]) == 1
    assert [f["text"] for f in wiki.list_facts(swarm, now=t0 + 8 * DAY)] == ["Repo uses snake_case"]
    index2 = (swarm / "wiki" / "INDEX.md").read_text(encoding="utf-8")
    assert "API key rotates weekly" not in index2
    assert "Repo uses snake_case" in index2

    # Re-adding after the prune is a fresh fact; re-adding a live face refreshes it in place.
    dup = wiki.add_fact(swarm, "API key rotates weekly", ttl_days=2, topic="ops", now=t0 + 9 * DAY)
    assert dup["ok"] is True and dup["duplicate"] is False
    assert dup["fact"]["expires_at"] == t0 + 11 * DAY
    refresh = wiki.add_fact(swarm, "API key rotates weekly", ttl_days=3, topic="ops", now=t0 + 9 * DAY)
    assert refresh["ok"] is True and refresh["duplicate"] is True
    assert refresh["fact"]["expires_at"] == t0 + 12 * DAY
    assert len(wiki.list_facts(swarm, now=t0 + 9 * DAY, include_expired=True)) == 2
    assert wiki.age_facts(swarm, now=t0 + 10 * DAY)["pruned"] is False
    assert wiki.age_facts(swarm, now=t0 + 12 * DAY)["pruned"] is True
    assert wiki.add_fact(swarm, "   ")["ok"] is False


# ── /swarm onboard ────────────────────────────────────────────────────────────
def test_onboard_catch_up_brief_accuracy(tmp_path):
    swarm = tmp_path / "proj" / ".swarm"
    home = tmp_path / "home"
    t0 = 1_700_000_000.0
    wiki.record_decision(swarm, "Use SQLite for storage", topic="storage", choice="sqlite", now=t0)
    wiki.write_wiki_page(swarm, "LANDMINES", "- Never edit generated plugin.js by hand\n", append=True)
    wiki.write_wiki_page(swarm, "LESSONS", "- Run targeted pytest before the full suite\n", append=True)
    wiki.write_wiki_page(swarm, "GLOSSARY", "- swarm bus: SQLite coordination store\n", append=True)
    wiki.write_wiki_page(swarm, "ENTITIES", "- Scope: a single swarm run\n", append=True)
    wiki.write_wiki_page(swarm, "MAP", "- packages/plugin/bus.py: coordination store\n", append=True)
    wiki.add_taste_preference("Keep replies concise", home=home, slot="tone")
    wiki.add_fact(swarm, "Temporary token expires soon", ttl_days=1, topic="ops", now=t0)
    wiki.add_fact(swarm, "Primary DB is SQLite", ttl_days=None, topic="db", now=t0)

    res = wiki.build_onboard_brief(swarm_dir=swarm, home=home, now=t0 + 2 * DAY, max_chars=8000)
    assert res["ok"] is True
    brief = res["brief"]
    assert brief.startswith("# Swarm onboard — proj\n")
    for needle in (
        "D-0001",
        "Use SQLite for storage",
        "Never edit generated plugin.js by hand",
        "Run targeted pytest before the full suite",
        "swarm bus: SQLite coordination store",
        "Scope: a single swarm run",
        "packages/plugin/bus.py: coordination store",
        "Keep replies concise",
        "Primary DB is SQLite",
        "Read next",
    ):
        assert needle in brief, needle
    # Expired ephemeral fact is pruned and never appears in the brief.
    assert "Temporary token expires soon" not in brief
    assert res["expired_facts_pruned"] == 1
    assert res["taste_included"] is True
    assert res["truncated"] is False
    assert [d["id"] for d in res["decisions"]] == ["D-0001"]
    assert [f["text"] for f in res["facts"]] == ["Primary DB is SQLite"]
    assert len(res["pages"]) == 7

    # Catch-up stays accurate after a wiki edit (fresh read, no stale cache).
    wiki.write_wiki_page(swarm, "LANDMINES", "- New trap discovered\n", append=True)
    updated = wiki.build_onboard_brief(swarm_dir=swarm, home=home, now=t0 + 2 * DAY)
    assert "New trap discovered" in updated["brief"]

    # Budget truncation is bounded and marked.
    small = wiki.build_onboard_brief(swarm_dir=swarm, home=home, now=t0 + 2 * DAY, max_chars=200)
    assert small["truncated"] is True
    assert len(small["brief"]) <= 210
    assert small["brief"].endswith("…(truncated)\n")


# ── /swarm import-memory ──────────────────────────────────────────────────────
def test_import_memory_routes_and_is_idempotent(tmp_path):
    swarm = tmp_path / "proj" / ".swarm"
    home = tmp_path / "home"
    src = tmp_path / "claude_memory.md"
    src.write_text(
        "# Decisions\n"
        "- decision: Use SQLite for storage | storage | sqlite\n"
        "- decision: Use Postgres for storage | storage | postgres\n"
        "# Traps\n"
        "- landmine: Editing plugin.js directly gets overwritten by build\n"
        "## Glossary\n"
        "- glossary: bus — SQLite coordination store\n"
        "## Entities\n"
        "- entity: Coordinator owns the plan\n"
        "## Preferences\n"
        "- taste: Prefer direct answers\n"
        "preference: Direct answers only, no filler\n"
        "## Facts\n"
        "- fact: Release train leaves Friday\n"
        "## Notes\n"
        "- Always run targeted tests first\n",
        encoding="utf-8",
    )
    res = wiki.import_memory(src, swarm_dir=swarm, home=home, now=1_700_000_000.0)
    assert res["ok"] is True, res
    counts = res["counts"]
    assert counts["DECISIONS"] == 2
    assert counts["LANDMINES"] == 1
    assert counts["GLOSSARY"] == 1
    assert counts["ENTITIES"] == 1
    assert counts["TASTE"] == 2
    assert counts["FACTS"] == 1
    assert counts["LESSONS"] == 1
    assert res["imported"] == 9
    assert len(res["decisions"]) == 2
    assert res["decisions"][1]["alert"] is True and res["contradictions"]

    assert "Editing plugin.js directly gets overwritten by build" in wiki.read_wiki_page(swarm, "LANDMINES")
    assert "bus — SQLite coordination store" in wiki.read_wiki_page(swarm, "GLOSSARY")
    assert "Coordinator owns the plan" in wiki.read_wiki_page(swarm, "ENTITIES")
    assert "Always run targeted tests first" in wiki.read_wiki_page(swarm, "LESSONS")
    taste = wiki.read_taste(home)
    assert "Prefer direct answers" in taste and "Direct answers only, no filler" in taste
    assert [f["text"] for f in wiki.list_facts(swarm, now=1_700_000_000.0)] == ["Release train leaves Friday"]
    assert wiki.check_decision(swarm, "stop using sqlite")["alert"] is True

    # Re-import is idempotent: nothing new is written.
    again = wiki.import_memory(src, swarm_dir=swarm, home=home, now=1_700_000_100.0)
    assert again["ok"] is True and again["imported"] == 0, again
    assert again["skipped_count"] >= 9
    assert wiki.read_wiki_page(swarm, "LANDMINES").count("Editing plugin.js") == 1

    # Raw text imports and directory imports work; missing paths error cleanly.
    raw = wiki.import_memory("notes.md", swarm_dir=swarm, home=home, text="- lesson: Raw text lesson\n")
    assert raw["ok"] is True and raw["counts"].get("LESSONS") == 1
    memdir = tmp_path / "memory_dir"
    memdir.mkdir()
    (memdir / "a.md").write_text("- trap: Directory trap one\n", encoding="utf-8")
    (memdir / "b.txt").write_text("- lesson: Directory lesson two\n", encoding="utf-8")
    dir_res = wiki.import_memory(memdir, swarm_dir=swarm, home=home)
    assert dir_res["ok"] is True and dir_res["imported"] == 2
    assert len(dir_res["sources"]) == 2
    assert wiki.import_memory(tmp_path / "nope.md", swarm_dir=swarm, home=home)["ok"] is False
    assert wiki.import_memory("", swarm_dir=swarm, home=home)["ok"] is False


def test_wiki_inspector_read_model(tmp_path):
    swarm = tmp_path / "proj" / ".swarm"
    home = tmp_path / "home"
    wiki.record_decision(swarm, "Use SQLite for storage", topic="storage", choice="sqlite", now=2000.0)
    wiki.add_fact(swarm, "Live fact", now=2000.0)
    wiki.add_fact(swarm, "Expired fact", ttl_days=1, now=2000.0)
    view = wiki.wiki_inspector(swarm, home=home, now=2000.0 + 2 * DAY)
    assert view["ok"] is True
    assert len(view["pages"]) == 7 and all(p["exists"] for p in view["pages"])
    assert {p["name"] for p in view["pages"]} == set(wiki.WIKI_PAGES)
    assert view["decisions"]["active"] == 1
    assert view["decisions"]["items"][0]["id"] == "D-0001"
    assert view["facts"]["live"] == 1 and view["facts"]["expired"] == 1
    assert view["facts"]["items"][0]["text"] == "Live fact"
    assert view["taste"]["exists"] is True


# ── apprentice: mid-flight specialist recruitment ─────────────────────────────
def test_mid_flight_specialist_recruitment_dedupes_and_caps(tmp_path):
    swarm = tmp_path / "proj" / ".swarm"
    first = apprentice.recruit_specialist(
        "database index tuning", scope_id="s1", reason="slow queries", swarm_dir=swarm, now=2000.0
    )
    assert first["ok"] is True and first["recruited"] is True and first["reason"] == "recruited"
    role = first["role"]
    assert role["role"].startswith("specialist-") and "database" in role["role"]
    assert "database index tuning" in role["specialty"].lower()
    assert first["spawn_request"]["role"] == role["role"]
    assert first["spawn_request"]["fresh"] is True and first["spawn_request"]["kind"] == "mid_flight_specialist"
    assert (swarm / "brain" / "recruited_roles.json").is_file()

    second = apprentice.recruit_specialist("database index tuning", scope_id="s1", swarm_dir=swarm)
    assert second["ok"] is True and second["recruited"] is False
    assert second["reason"] == "already_on_team"
    assert second["matched"]["role"] == role["role"]

    existing = apprentice.recruit_specialist(
        "payments billing reconciliation",
        existing_roles=[{"role": "specialist-payments-billing", "specialty": "payments billing"}],
        swarm_dir=swarm,
    )
    assert existing["recruited"] is False and existing["reason"] == "already_on_team"
    assert existing["matched"]["role"] == "specialist-payments-billing"

    capped = apprentice.SpecialistRecruiter(max_recruits=1, state_path=tmp_path / "recruits.json")
    rec1 = capped.consider("accessibility audit", scope_id="s2", now=2000.0)
    assert rec1["ok"] is True and rec1["recruited"] is True
    rec2 = capped.consider("graphql schema design", scope_id="s2", now=2000.0)
    assert rec2["ok"] is True and rec2["recruited"] is False and rec2["reason"] == "recruit_cap"
    assert rec2["max_recruits"] == 1

    reloaded = apprentice.SpecialistRecruiter(max_recruits=3, state_path=tmp_path / "recruits.json")
    assert reloaded.snapshot()["count"] == 1
    assert reloaded.snapshot()["recruited"][0]["role"] == rec1["role"]["role"]
    assert apprentice.recruit_specialist("   ")["ok"] is False


# ── apprentice: Orthogonal Pivot + fresh-mind respawn ─────────────────────────
def test_orthogonal_pivot_blocks_twice_failed_strategy(tmp_path):
    state = tmp_path / "pivot.json"
    policy = apprentice.PivotPolicy(failure_limit=2, state_path=state)
    strategy = "add retry loop with timeout 30"

    r1 = policy.record_attempt("task-1", strategy, False, note="still times out", now=2000.0)
    assert r1["ok"] is True and r1["failures"] == 1 and r1["blocked"] is False
    first_check = policy.check("task-1", strategy)
    assert first_check["allowed"] is True and first_check["blocked"] is False
    assert first_check["retry_warning"] is True
    assert policy.pivot_required("task-1") is False
    assert policy.forbidden("task-1") == []

    r2 = policy.record_attempt("task-1", strategy, False, note="timed out again", now=2001.0)
    assert r2["ok"] is True and r2["failures"] == 2 and r2["blocked"] is True
    assert r2["pivot_required"] is True

    chk = policy.check("task-1", strategy)
    assert chk["blocked"] is True and chk["allowed"] is False
    assert chk["reason"] == "twice_failed_strategy" and chk["failure_count"] == 2

    near = policy.check("task-1", "add retry loop with timeout 60")
    assert near["blocked"] is True
    assert near["reason"] in ("twice_failed_strategy", "non_orthogonal_to_failed_strategy")
    assert near["similarity"] >= 0.6

    partial = policy.check("task-1", "retry loop with timeout 30")
    assert partial["blocked"] is True and partial["similarity"] >= 0.6

    orthogonal = policy.check("task-1", "switch to event-driven webhook callbacks")
    assert orthogonal["ok"] is True and orthogonal["allowed"] is True
    assert orthogonal["blocked"] is False and orthogonal["reason"] == "orthogonal"
    assert policy.is_blocked("task-1", strategy) is True
    assert policy.is_blocked("task-1", "switch to event-driven webhook callbacks") is False
    assert len(policy.forbidden("task-1")) == 1

    choice = policy.choose(
        "task-1",
        [strategy, "add retry loop with timeout 60", "switch to event-driven webhook callbacks"],
    )
    assert choice["ok"] is True
    assert choice["candidate"] == "switch to event-driven webhook callbacks"
    assert len(choice["blocked"]) == 2 and choice["pivot_required"] is True

    none = policy.choose("task-1", [strategy, "add retry loop with timeout 60"])
    assert none["ok"] is False and none["candidate"] is None
    assert none["reason"] == "no_orthogonal_candidate"

    # Stateless helper mirrors the policy for wiring call sites.
    pure = apprentice.enforce_orthogonal_pivot(
        "task-1",
        ["add retry loop with timeout 30", "switch to event-driven webhook callbacks"],
        failed=[{"strategy": strategy, "failures": 2}],
    )
    assert pure["ok"] is True
    assert pure["candidate"] == "switch to event-driven webhook callbacks"
    assert len(pure["blocked"]) == 1 and pure["pivot_required"] is True

    # Similarity helpers: polarity flip stays orthogonal; near-duplicate does not.
    assert apprentice.strategy_similarity("add cache layer", "add cache layer") == 1.0
    assert apprentice.strategies_are_orthogonal("add cache layer", "remove cache layer") is True
    assert apprentice.strategies_are_orthogonal("add retry loop", "add retry loop with backoff") is False

    # Persisted ledger survives reload.
    reloaded = apprentice.PivotPolicy(failure_limit=2, state_path=state)
    assert reloaded.pivot_required("task-1") is True
    assert reloaded.is_blocked("task-1", strategy) is True
    # Success on another strategy is allowed and does not unblock the failed one.
    ok_rec = reloaded.record_attempt("task-1", "switch to event-driven webhook callbacks", True, now=2002.0)
    assert ok_rec["ok"] is True and ok_rec["blocked"] is False
    assert reloaded.is_blocked("task-1", strategy) is True
    assert reloaded.check("task-1", strategy)["blocked"] is True


def test_fresh_mind_respawn_packet_forbids_repeat(tmp_path):
    policy = apprentice.PivotPolicy(failure_limit=2)
    for _ in range(2):
        policy.record_attempt("fix-flaky", "add sleep before retry", False, note="race remains")
    policy.record_attempt("fix-flaky", "disable the flaky test", False, note="masked the bug")

    packet = policy.respawn(
        "fix-flaky",
        goal="Make the flaky test deterministic",
        notes="failure is in teardown",
        keep=["CI runs pytest -q"],
        now=3000.0,
    )
    assert packet["ok"] is True and packet["kind"] == "fresh_mind_respawn"
    assert packet["fresh_mind"] is True and packet["fresh_context"] is True
    assert packet["drop_transcript"] is True
    assert "add sleep before retry" in packet["forbidden_strategies"]
    assert "disable the flaky test" not in packet["forbidden_strategies"]
    assert "add sleep before retry" in packet["brief"] and "2x" in packet["brief"]
    assert "disable the flaky test" in packet["brief"] and "1x" in packet["brief"]
    assert "ORTHOGONAL" in packet["brief"]
    assert "Make the flaky test deterministic" in packet["brief"]
    assert "CI runs pytest -q" in packet["carry_over"]["facts"]
    assert packet["carry_over"]["notes"] == "failure is in teardown"
    assert "orthogonal" in packet["instructions"].lower()
    assert packet["generated_at"] == 3000.0

    # A stand-alone respawn with no ledger history still renders a safe brief.
    bare = apprentice.fresh_mind_respawn("t", goal="Do the thing")
    assert bare["ok"] is True and bare["forbidden_strategies"] == [] and bare["forbidden"] == []
    assert "No strategy is forbidden yet" in bare["brief"]


# ── apprentice: 12s 3-Vibe Sketch ─────────────────────────────────────────────
def test_three_vibe_sketch_is_12s_non_blocking():
    assert apprentice.is_open_creative_task("Design a landing page hero for the launch") is True
    assert apprentice.is_open_creative_task("Fix the flaky retry test in bus.py") is False
    assert apprentice.is_open_creative_task("Fix the flaky retry test", explicit=True) is True
    assert apprentice.is_open_creative_task("Design a logo", explicit=False) is False

    t0 = 5000.0
    sketch = apprentice.start_three_vibe_sketch("Design a landing page hero", now=t0)
    assert sketch["ok"] is True and sketch["offered"] is True and sketch["started"] is True
    assert sketch["label"] == "3-Vibe Sketch (A/B/C)"
    assert sketch["deadline_s"] == 12.0
    assert sketch["non_blocking"] is True and sketch["blocks"] is False
    assert sketch["started_at"] == t0 and sketch["deadline_at"] == t0 + 12.0
    assert sketch["status"] == "pending"
    assert [v["key"] for v in sketch["vibes"]] == ["A", "B", "C"]
    assert all("name" in v and "direction" in v and "prompt" in v for v in sketch["vibes"])
    assert "Non-blocking" in sketch["prompt"] and "default vibe A" in sketch["prompt"]

    early = apprentice.settle_three_vibe_sketch(sketch, now=t0 + 1.0)
    assert early["ok"] is True and early["settled"] is False and early["waiting"] is True
    assert early["remaining_s"] == 11.0 and early["timed_out"] is False

    picked = apprentice.settle_three_vibe_sketch(sketch, choice="b", now=t0 + 2.0)
    assert picked["ok"] is True and picked["settled"] is True and picked["choice"] == "B"
    assert picked["chosen"]["name"] == "Warm & Editorial" and picked["timed_out"] is False
    assert picked["defaulted"] is False

    skipped = apprentice.settle_three_vibe_sketch(sketch, choice="skip", now=t0 + 2.0)
    assert skipped["ok"] is True and skipped["settled"] is True and skipped["skipped"] is True
    assert skipped["choice"] == "skip" and skipped["chosen"] is None
    assert apprentice.settle_three_vibe_sketch(sketch, choice="Z")["ok"] is False

    timed = apprentice.settle_three_vibe_sketch(sketch, now=t0 + 12.0)
    assert timed["ok"] is True and timed["settled"] is True and timed["timed_out"] is True
    assert timed["defaulted"] is True and timed["choice"] == "A"
    assert timed["chosen"]["name"] == "Clean & Minimal"
    assert "without blocking" in timed["note"]

    plain = apprentice.start_three_vibe_sketch("Fix the flaky retry test in bus.py", now=t0)
    assert plain["ok"] is True and plain["offered"] is False
    assert plain["reason"] == "not_open_creative" and plain["blocks"] is False
    assert apprentice.settle_three_vibe_sketch(plain)["settled"] is True

    capped = apprentice.build_three_vibe_sketch("Design a logo", deadline_s=60)
    assert capped["offered"] is True and capped["deadline_s"] == 12.0
    assert apprentice.build_three_vibe_sketch("")["ok"] is False
    assert apprentice.settle_three_vibe_sketch(None)["ok"] is False


# ── apprentice: Silent Apprentice preference pills ────────────────────────────
def test_silent_apprentice_preference_pills_write_taste(tmp_path):
    swarm = tmp_path / "proj" / ".swarm"
    home = tmp_path / "home"
    app = apprentice.PreferenceApprentice(swarm_dir=swarm, home=home, now_fn=lambda: 6000.0)
    edit1 = {
        "kind": "edit",
        "before": "def f():\n\treturn 1\n",
        "after": "def f():\n    return 1\n",
        "target": "f.py",
    }
    edit2 = {"type": "edited", "before": "if x:\n\tprint(x)\n", "after": "if x:\n    print(x)\n"}

    app.observe(edit1)
    app.observe(edit2)
    pills = app.propose_pills()
    indent = [p for p in pills if p["key"] == "style.indent"]
    assert len(indent) == 1, pills
    pill = indent[0]
    assert pill["value"] == "spaces"
    assert pill["label"] == "Use spaces for indentation"
    assert pill["evidence"] == 2 and pill["status"] == "pending"
    assert pill["kind"] == "preference_pill" and pill["actions"] == ["accept", "dismiss"]
    assert pill["confidence"] >= 0.7 and pill["explicit"] is False

    acc = app.accept_pill(pill["id"])
    assert acc["ok"] is True and acc["accepted"] is True and acc["written"] is True
    taste_path = home / "swarm" / "taste.md"
    taste = taste_path.read_text(encoding="utf-8")
    assert "`style.indent`: Use spaces for indentation" in taste
    assert app.pending_pills() == []
    again = app.accept_pill(pill["id"])
    assert again["ok"] is True and again["already"] is True and again["written"] is False
    assert taste_path.read_text(encoding="utf-8").count("Use spaces for indentation") == 1

    # A third occurrence never re-offers the accepted pill.
    app.observe(edit1)
    still = app.propose_pills()
    assert not [p for p in still if p["key"] == "style.indent"]
    state = app.state()
    accepted = [p for p in state["pills"] if p["id"] == pill["id"]]
    assert len(accepted) == 1 and accepted[0]["status"] == "accepted"

    # Inferred preferences need two observations; explicit ones need only one.
    single = apprentice.preference_pills_from_signals(
        [{"kind": "preference", "key": "tone", "value": "direct"}], now=6100.0
    )
    assert any(p["key"] == "tone" and p["label"] == "Be direct in replies" for p in single)
    one_edit = apprentice.preference_pills_from_signals([edit1], now=6100.0)
    assert one_edit == []

    # Dismissed pills are never offered again; unknown ids error cleanly.
    dismiss_app = apprentice.PreferenceApprentice(swarm_dir=tmp_path / "p2" / ".swarm", home=home)
    dismiss_app.observe(edit1)
    dismiss_app.observe(edit2)
    p2 = dismiss_app.propose_pills()[0]
    dis = dismiss_app.dismiss_pill(p2["id"])
    assert dis["ok"] is True and dis["dismissed"] is True
    assert dismiss_app.pending_pills() == []
    assert dismiss_app.accept_pill("pill-nope")["ok"] is False
    assert dismiss_app.dismiss_pill("pill-nope")["ok"] is False


def test_apprentice_cycle_conflict_fork_and_dismiss(tmp_path):
    swarm = tmp_path / "proj" / ".swarm"
    home = tmp_path / "home"
    calls = []

    class Ctx:
        def fork_session(self, request):
            calls.append(request)
            return {"ok": True, "fork_id": "fork-1", "request": request}

    signals = [
        {"kind": "preference", "key": "tone", "value": "direct"},
        {"kind": "preference", "key": "tone", "value": "warm"},
    ]
    res = apprentice.run_apprentice_cycle(signals, swarm_dir=swarm, home=home, ctx=Ctx(), now=7000.0)
    assert res["ok"] is True and res["observed"] == 2
    tone_pills = [p for p in res["pills"] if p["key"] == "tone"]
    assert len(tone_pills) == 2
    assert {p["value"] for p in tone_pills} == {"direct", "warm"}
    assert res["conflicts"] and res["conflicts"][0]["key"] == "tone"
    assert set(res["conflicts"][0]["values"]) == {"direct", "warm"}
    assert len(calls) == 1
    assert calls[0]["action"] == "fork_session" and calls[0]["kind"] == "silent_apprentice"
    assert calls[0]["silent"] is True and calls[0]["merge_back"] == "preference_pill_only"
    assert "tone" in calls[0]["prompt"] or "direct" in calls[0]["prompt"]
    fork = res["forks"][0]
    assert fork["call"]["called"] is True and fork["call"]["result"]["fork_id"] == "fork-1"
    assert (swarm / "brain" / "apprentice.json").is_file()

    # Without ctx the fork request is still produced but never called.
    no_ctx = apprentice.run_apprentice_cycle(signals, state_path=tmp_path / "solo.json", now=7000.0)
    assert no_ctx["forks"][0]["call"]["called"] is False
    assert no_ctx["forks"][0]["request"]["action"] == "fork_session"

    # Dismissing a persisted pill keeps it out of future proposals.
    app = apprentice.PreferenceApprentice(swarm_dir=swarm, home=home, now_fn=lambda: 7000.0)
    dismissed = tone_pills[0]
    dis = app.dismiss_pill(dismissed["id"])
    assert dis["ok"] is True and dis["dismissed"] is True
    pending = app.propose_pills()
    assert all(p["id"] != dismissed["id"] for p in pending)
    assert all(p["status"] == "pending" for p in pending)

    # Directive text signals infer preferences without key/value; repeats make an avoid pill.
    simple = apprentice.preference_pills_from_signals(
        [
            {"kind": "correct", "text": "Always use spaces for indentation"},
            {"kind": "correct", "text": "From now on, be concise"},
            {"kind": "reject", "target": "verbose summary"},
            {"kind": "reject", "target": "verbose summary"},
        ],
        now=7100.0,
    )
    labels = {p["label"] for p in simple}
    assert "Use spaces for indentation" in labels
    assert "Be concise" in labels
    assert any("verbose summary" in lab for lab in labels)

    # Other edit heuristics: filler removal -> concise, single->double quotes, semicolons.
    filler = apprentice.normalize_review_signal(
        {"kind": "edit", "before": "This is very really just fine to utilize.", "after": "This is fine."}
    )
    cands = apprentice._signal_preference_candidates(filler)
    assert any(c["key"] == "style.concise" for c in cands)


# ── apprentice: dead-source / paywall rerouting ───────────────────────────────
def test_dead_source_and_paywall_rerouting():
    dead = apprentice.reroute_source(
        "https://example.test/missing",
        status=404,
        error="404 not found",
        alternatives=["https://example.test/docs"],
    )
    assert dead["ok"] is True and dead["action"] == "reroute" and dead["kind"] == "dead_source"
    assert dead["dead"] is True and dead["paywall"] is False and dead["reroute"] is True
    assert dead["suggestions"] == ["https://example.test/docs"]
    assert any("alternative" in step for step in dead["next_steps"])

    pay = apprentice.reroute_source(
        "https://example.test/paper", status=200, body="Subscribe to read this article", cache_hit=True
    )
    assert pay["action"] == "reroute" and pay["kind"] == "paywall"
    assert pay["paywall"] is True and pay["dead"] is False
    assert pay["cached_extract_available"] is True
    assert any("cached extract" in step for step in pay["next_steps"])

    ok = apprentice.reroute_source("https://example.test/ok", status=200, body="All good")
    assert ok["action"] == "continue" and ok["reroute"] is False
    assert ok["dead"] is False and ok["paywall"] is False
    assert apprentice.classify_source_failure(status=503, error="")["retryable"] is True
    assert apprentice.reroute_source("https://example.test/x", error="connection refused")["dead"] is True

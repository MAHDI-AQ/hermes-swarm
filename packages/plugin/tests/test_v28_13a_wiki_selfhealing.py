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



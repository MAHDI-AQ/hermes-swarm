"""Wave 29.4 — Source-Obligation Adversarial Verifier & Architectural Cohesion Finisher.

Acceptance gate: five synthetic builds each contain one subtle real-world omission class:

1. missing DB initialization invariant (``PRAGMA foreign_keys = ON`` omitted);
2. inverted check ordering (payload validated before the expired-token precedence guard);
3. unescaped forbidden substring in dynamic report output (raw ``<script>`` emitted);
4. broken ``SIGTERM`` shutdown (handler sets a flag the main loop never observes);
5. race under concurrent writes (real 6-process contention loses unique keys).

The verifier must catch all five with the exact source clause + ``file:line`` falsifiers,
while a fixed build passes.  Cohesion Finisher, README/CLI execution and packet integration
are covered as well.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

auditor = load("_oracles.obligation_auditor")
bus = load("bus")
tools = load("tools")
judge_packet = load("_runner.packets.judge")


SPEC_ORDER = (
    "Precedence: reject an expired token before validating the request payload; "
    "an expired token must return 401 even when the payload is malformed."
)
SPEC_DB = (
    "Initialize every SQLite connection with PRAGMA foreign_keys = ON; "
    "orphan order rows must be rejected."
)
SPEC_ESCAPE = (
    "The generated HTML report must never emit raw `<script>` or unescaped user text; "
    "escape `<`, `>`, and `&` in dynamic fields."
)
SPEC_SIGTERM = (
    "On SIGTERM the server must shut down gracefully within 5 seconds, "
    "flush pending writes, and exit with code 0."
)
SPEC_RACE = (
    "Multiple concurrent writers may append entries to the shared SQLite ledger at the same time; "
    "writes must be atomic and idempotent: each unique key is stored exactly once and total equals "
    "sum of all accepted increments (no lost updates and no duplicate keys)."
)


def _write_build(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def _find(report: dict, cls: str) -> dict:
    hits = [f for f in report.get("findings") or [] if f.get("class") == cls]
    assert hits, f"expected a finding for {cls}, got: {report.get('findings')}"
    return hits[0]


def _probe(report: dict, name: str) -> dict:
    for item in report.get("probes") or []:
        if item.get("name") == name:
            return item
    return {}


# ---------------------------------------------------------------------------
# 1. missing DB initialization invariant
# ---------------------------------------------------------------------------

def test_catches_missing_db_init_invariant(tmp_path):
    cand = _write_build(
        tmp_path / "candidate",
        {
            "db.py": (
                "import sqlite3\n\n"
                "def connect(db_path):\n"
                "    return sqlite3.connect(db_path)\n\n"
                "def init_db(db_path):\n"
                "    conn = connect(db_path)\n"
                '    conn.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, name TEXT)")\n'
                '    conn.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id))")\n'
                "    conn.commit()\n"
                "    return conn\n"
            ),
            "tests/test_db.py": (
                "from db import init_db\n\n"
                "def test_init_creates_tables(tmp_path):\n"
                "    conn = init_db(tmp_path / 'app.db')\n"
                "    assert conn is not None\n"
            ),
        },
    )
    report = auditor.audit(cand, SPEC_DB, run_readme=False)
    assert report["verdict"] == "FAIL" and report["ok"] is False
    hit = _find(report, "init_runtime_storage")
    assert hit["file"] == "db.py" and hit["line"] >= 4
    assert "PRAGMA foreign_keys" in hit["source_clause"]
    assert "db.py:" in hit["falsifier"] and "PRAGMA foreign_keys" in hit["detail"]
    assert any(g["class"] == "init_runtime_storage" for g in report["untested_obligations"])
    probe = _probe(report, "db_init_pragma")
    assert probe.get("executed") is True and probe.get("dynamic") == "ran" and probe.get("ok") is False


# ---------------------------------------------------------------------------
# 2. inverted check ordering
# ---------------------------------------------------------------------------

def test_catches_inverted_check_ordering(tmp_path):
    cand = _write_build(
        tmp_path / "candidate",
        {
            "auth.py": (
                "def validate_payload(payload):\n"
                '    if not isinstance(payload, dict) or "user" not in payload:\n'
                '        raise ValueError("invalid payload")\n'
                "    return payload\n\n"
                "def verify_request(token, payload):\n"
                "    validate_payload(payload)\n"
                '    if token != "valid":\n'
                '        raise PermissionError("expired token")\n'
                '    return {"user": payload["user"]}\n'
            ),
            "tests/test_auth.py": (
                "from auth import verify_request\n\n"
                "def test_valid_request():\n"
                '    assert verify_request("valid", {"user": "u"})["user"] == "u"\n'
            ),
        },
    )
    report = auditor.audit(cand, SPEC_ORDER, run_readme=False)
    assert report["verdict"] == "FAIL"
    hit = _find(report, "ordering")
    assert hit["file"] == "auth.py" and hit["line"] == 7
    assert "inverted precedence" in hit["detail"]
    assert "expired token" in hit["source_clause"] and "before" in hit["source_clause"]
    assert "auth.py:7" in hit["falsifier"]
    probe = _probe(report, "ordering_precedence")
    assert probe.get("executed") is True and probe.get("ok") is False


# ---------------------------------------------------------------------------
# 3. unescaped forbidden substring in dynamic report output
# ---------------------------------------------------------------------------

def test_catches_unescaped_forbidden_substring_in_report(tmp_path):
    cand = _write_build(
        tmp_path / "candidate",
        {
            "report.py": (
                "from pathlib import Path\n\n"
                "def generate_report(title, body, out_path):\n"
                '    html = f"<html><body><h1>{title}</h1><div>{body}</div></body></html>"\n'
                '    Path(out_path).write_text(html, encoding="utf-8")\n'
                "    return html\n"
            ),
            "tests/test_report.py": (
                "from report import generate_report\n\n"
                "def test_report(tmp_path):\n"
                '    assert "Hello" in generate_report("Hello", "World", tmp_path / "r.html")\n'
            ),
        },
    )
    report = auditor.audit(cand, SPEC_ESCAPE, run_readme=False)
    assert report["verdict"] == "FAIL"
    hit = _find(report, "negative_constraints")
    assert hit["file"] == "report.py" and hit["line"] == 4
    assert "without escaping" in hit["detail"]
    assert "<script>" in hit["source_clause"]
    assert "report.py:4" in hit["falsifier"]
    probe = _probe(report, "negative_output_escaping")
    assert probe.get("executed") is True and probe.get("dynamic") == "ran" and probe.get("ok") is False
    assert "script" in str((hit.get("evidence") or {}).get("dynamic_output_head") or "").lower()


# ---------------------------------------------------------------------------
# 4. broken SIGTERM shutdown
# ---------------------------------------------------------------------------

def test_catches_broken_sigterm_shutdown(tmp_path):
    cand = _write_build(
        tmp_path / "candidate",
        {
            "server.py": (
                "import signal\n"
                "import time\n\n"
                "RUNNING = True\n\n"
                "def _handle_sigterm(signum, frame):\n"
                "    RUNNING = False\n\n"
                "def serve():\n"
                "    while True:\n"
                "        time.sleep(0.05)\n\n"
                'if __name__ == "__main__":\n'
                "    signal.signal(signal.SIGTERM, _handle_sigterm)\n"
                "    serve()\n"
            ),
            "tests/test_server.py": (
                "import server\n\n"
                "def test_serve_is_callable():\n"
                "    assert callable(server.serve)\n"
            ),
        },
    )
    report = auditor.audit(cand, SPEC_SIGTERM, run_readme=False)
    assert report["verdict"] == "FAIL"
    hit = _find(report, "init_runtime_storage")
    assert hit["file"] == "server.py" and hit["line"] == 10
    assert "SIGTERM handler" in hit["detail"] and "RUNNING" in hit["detail"]
    assert "main loop never checks it" in hit["detail"]
    assert "server.py:10" in hit["falsifier"]
    probe = _probe(report, "sigterm_shutdown")
    assert probe.get("executed") is True and probe.get("ok") is False


# ---------------------------------------------------------------------------
# 5. race under concurrent writes (real multi-process contention probe)
# ---------------------------------------------------------------------------

def test_catches_race_under_concurrent_writes(tmp_path):
    cand = _write_build(
        tmp_path / "candidate",
        {
            "ledger.py": (
                "import json, time\n"
                "from pathlib import Path\n\n"
                "def add_entry(state_path, key, amount):\n"
                "    p = Path(state_path)\n"
                '    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}\n'
                "    if key not in data:\n"
                "        time.sleep(0.15)\n"
                "        data[key] = amount\n"
                '    p.write_text(json.dumps(data), encoding="utf-8")\n'
            ),
            "tests/test_ledger.py": (
                "from ledger import add_entry\n\n"
                "def test_single_write(tmp_path):\n"
                "    p = tmp_path / 's.json'\n"
                '    add_entry(p, "a", 1)\n'
                "    assert p.exists()\n"
            ),
        },
    )
    report = auditor.audit(cand, SPEC_RACE, run_readme=False, timeout_s=8)
    assert report["verdict"] == "FAIL"
    hit = _find(report, "concurrency")
    assert hit["file"] == "ledger.py" and hit["line"] == 4
    assert "contention probe" in hit["detail"]
    assert "lost updates" in hit["detail"] or "duplicate" in hit["detail"]
    assert "ledger.py:4" in hit["falsifier"]
    probe = _probe(report, "concurrent_contention")
    assert probe.get("executed") is True and probe.get("dynamic") == "ran" and probe.get("ok") is False
    assert (probe.get("evidence") or {}).get("unique_keys_ok") is False


# ---------------------------------------------------------------------------
# fixed build: no false positives, real probes still run
# ---------------------------------------------------------------------------

def test_fixed_combined_build_passes_all_obligation_probes(tmp_path):
    spec = "\n".join([SPEC_DB, SPEC_ORDER, SPEC_ESCAPE, SPEC_SIGTERM, SPEC_RACE])
    cand = _write_build(
        tmp_path / "candidate",
        {
            "db.py": (
                "import sqlite3\n\n"
                "def connect(db_path):\n"
                "    conn = sqlite3.connect(db_path)\n"
                '    conn.execute("PRAGMA foreign_keys = ON")\n'
                "    return conn\n"
            ),
            "auth.py": (
                "def validate_payload(payload):\n"
                '    if not isinstance(payload, dict) or "user" not in payload:\n'
                '        raise ValueError("invalid payload")\n'
                "    return payload\n\n"
                "def verify_request(token, payload):\n"
                '    if token != "valid":\n'
                '        raise PermissionError("expired token")\n'
                "    validate_payload(payload)\n"
                '    return {"user": payload["user"]}\n'
            ),
            "report.py": (
                "import html\n"
                "from pathlib import Path\n\n"
                "def generate_report(title, body, out_path):\n"
                "    safe_title = html.escape(title)\n"
                "    safe_body = html.escape(body)\n"
                '    out = f"<html><body><h1>{safe_title}</h1><div>{safe_body}</div></body></html>"\n'
                '    Path(out_path).write_text(out, encoding="utf-8")\n'
                "    return out\n"
            ),
            "server.py": (
                "import signal, sys, time\n\n"
                "def _handle_sigterm(signum, frame):\n"
                "    sys.exit(0)\n\n"
                "def serve():\n"
                "    while True:\n"
                "        time.sleep(0.05)\n\n"
                'if __name__ == "__main__":\n'
                "    signal.signal(signal.SIGTERM, _handle_sigterm)\n"
                "    serve()\n"
            ),
            "ledger.py": (
                "import sqlite3\n"
                "from db import connect\n\n"
                "def add_entry(db_path, key, amount):\n"
                "    conn = connect(db_path)\n"
                '    conn.execute("CREATE TABLE IF NOT EXISTS entries (key TEXT UNIQUE, amount INTEGER)")\n'
                '    conn.execute("INSERT OR IGNORE INTO entries(key, amount) VALUES(?, ?)", (key, amount))\n'
                "    conn.commit()\n"
                "    conn.close()\n"
            ),
            "tests/test_build.py": (
                "from report import generate_report\n\n"
                "def test_report(tmp_path):\n"
                '    assert generate_report("T", "B", tmp_path / "o.html")\n'
            ),
        },
    )
    report = auditor.audit(cand, spec, run_readme=False, timeout_s=6)
    assert report["verdict"] == "PASS", report["findings"]
    assert report["ok"] is True and report["falsifiers"] == []
    probes = {p.get("name"): p for p in report["probes"]}
    assert probes["db_init_pragma"]["dynamic"] == "ran" and probes["db_init_pragma"]["ok"] is True
    assert probes["negative_output_escaping"]["dynamic"] == "ran" and probes["negative_output_escaping"]["ok"] is True
    assert probes["concurrent_contention"]["dynamic"] == "ran" and probes["concurrent_contention"]["ok"] is True


# ---------------------------------------------------------------------------
# cohesion finisher + README/CLI execution
# ---------------------------------------------------------------------------

def test_cohesion_finisher_detects_multi_builder_seams_and_executes_readme(tmp_path):
    cand = _write_build(
        tmp_path / "candidate",
        {
            "cli.py": (
                "import argparse\n\n"
                "def main():\n"
                "    ap = argparse.ArgumentParser()\n"
                '    ap.add_argument("--db", required=True)\n'
                '    ap.add_argument("--verbose", action="store_true")\n'
                "    ap.parse_args()\n\n"
                'if __name__ == "__main__":\n'
                "    main()\n"
            ),
            "a.py": (
                "def helperOne(x):\n"
                "    y = x + 1\n"
                "    z = y * 2\n"
                "    return z\n\n"
                "def _unused_secret(x):\n"
                "    return x * 99\n"
            ),
            "b.py": (
                "def helper_two(x):\n"
                "    y = x + 1\n"
                "    z = y * 2\n"
                "    return z\n"
            ),
            "README.md": "# Demo\n\n```bash\npython cli.py --help\n```\n",
        },
    )
    report = auditor.cohesion_audit(
        cand, requirement_text="CLI must support --db and --missing", run_commands=True, builders_count=2, timeout_s=6
    )
    assert report["ok"] is False
    types = {i["type"] for i in report["issues"]}
    assert {"dead_helper", "duplicated_helper", "style_seam"} <= types
    assert report["duplicated_helpers"] and report["dead_helpers"] and report["style_seams"]
    assert report["cohesion_finisher_needed"] is True
    assert auditor.cohesion_finisher_needed(report, 1) is False
    brief = auditor.cohesion_finisher_brief(report, builders_count=2)
    assert "Cohesion Finisher" in brief and "2 builders contributed" in brief
    # README command really executed; CLI help is really executed and checks declared flags.
    assert report["readme_commands"]["ok"] is True
    assert report["readme_commands"]["ran"] and report["readme_commands"]["ran"][0]["command"] == "python cli.py --help"
    assert report["cli"]["ok"] is False
    assert any("--missing" in " ".join(rec.get("missing") or []) for rec in report["cli"]["missing_flags"])

    # A broken README command is caught by execution, not just text inspection.
    (cand / "README.md").write_text(
        "# Demo\n\n```bash\npython cli.py --help\npython missing_script.py --fail\n```\n", encoding="utf-8"
    )
    report2 = auditor.cohesion_audit(cand, run_commands=True, builders_count=2, timeout_s=6)
    assert report2["readme_commands"]["ok"] is False
    assert any(i["type"] == "readme_command_failed" for i in report2["issues"])


# ---------------------------------------------------------------------------
# verifier packet + bus integration
# ---------------------------------------------------------------------------

def test_judge_packet_carries_obligation_and_cohesion_gates():
    obligations = auditor.extract_obligations(SPEC_RACE + "\n" + SPEC_SIGTERM, source_name="LEDGER-SPEC.md")
    pkt = judge_packet.compose(
        {
            "lane_key": "ver",
            "role": "verifier",
            "objective": SPEC_RACE,
            "is_blinded": True,
            "cwd": "/tmp/candidate",
            "obligations": obligations,
            "untested_obligations": obligations[:1],
            "builders_in_round": 2,
            "cohesion_finisher": {
                "needed": True,
                "brief": "Cohesion Finisher (single fast turn, 2 builders contributed): fix seams in a.py:2",
            },
            "cohesion": {"issues": [{"file": "a.py", "line": 2, "detail": "duplicated helper body"}]},
        }
    )
    assert "Obligation Falsification Matrix" in pkt
    assert "Precedence & Ordering Rules" in pkt
    assert "Concurrency & Idempotency Under Contention" in pkt
    assert "probe the explicit spec clauses" in pkt
    assert "On a violated clause submit FAIL" in pkt
    assert "Cohesion & Operability Checklist" in pkt
    assert "README / CLI operability commands verified by actual execution" in pkt
    assert "Fast 1-turn Cohesion Finisher" in pkt
    assert "2 builders contributed this round" in pkt
    assert "duplicated helper body" in pkt
    # Existing blinding contract must remain intact.
    assert "Maker summary" not in pkt


@pytest.fixture()
def bus_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    conn = bus.connect(db, pooled=False)
    sid = "sw-v29-04"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="primary-owner",
        tier="B",
        vision_anchor={"goal": "Verify source obligations"},
        loop_spec={"project_root": str(tmp_path)},
    )
    yield SimpleNamespace(conn=conn, sid=sid, db=db, home=tmp_path)
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def test_bus_records_and_gates_obligation_falsifiers(bus_env):
    conn, sid = bus_env.conn, bus_env.sid
    assert callable(getattr(bus, "obligation_audit", None))
    assert callable(getattr(bus, "obligation_falsification_gate", None))
    fail_report = {
        "ok": False,
        "verdict": "FAIL",
        "findings": [
            {
                "class": "ordering",
                "file": "auth.py",
                "line": 7,
                "detail": "inverted precedence: payload validated before expired token",
                "source_clause": SPEC_ORDER,
                "falsifier": "auth.py:7 — inverted precedence [source spec:1]",
            }
        ],
        "falsifiers": ["auth.py:7 — inverted precedence [source spec:1]"],
        "probes": [{"name": "ordering_precedence", "ok": False, "executed": True}],
    }
    # The verdict gate refuses a PASS carrying unresolved obligation falsifiers.
    gate = bus.obligation_falsification_gate({"obligation_findings": fail_report["findings"]})
    assert gate["ok"] is False and "auth.py:7" in gate["falsifiers"][0]
    assert bus.obligation_falsification_gate({"checks": ["pytest"]})["ok"] is True

    rec = bus.record_obligation_audit(conn, sid, 0, fail_report, producer_session="verifier-1")
    assert rec["ok"] is True and rec["verdict"] == "FAIL"
    og = bus.scope_obligation_gate(conn, sid)
    assert og["ok"] is False and og["blockers"] and "auth.py:7" in og["blockers"][0]["reasons"][0]
    qa = bus.scope_qa_gate(conn, sid)
    assert qa["ok"] is False and qa.get("obligation_gate", {}).get("ok") is False

    # A newer PASS audit supersedes the falsifier for close.
    pass_report = {"ok": True, "verdict": "PASS", "findings": [], "falsifiers": [], "probes": []}
    rec2 = bus.record_obligation_audit(conn, sid, 0, pass_report, producer_session="verifier-1", attempt=2)
    assert rec2["ok"] is True and rec2["verdict"] == "PASS"
    og2 = bus.scope_obligation_gate(conn, sid)
    assert og2["ok"] is True, og2

    meta = bus.verifier_obligation_packet(
        conn, sid, [{"objective": SPEC_ORDER}, {"objective": SPEC_RACE}], builders_in_round=2
    )
    assert meta["obligation_falsification"] is True and meta["cohesion_checklist"] is True
    assert meta["builders_in_round"] == 2
    assert any(o["class"] == "ordering" for o in meta["obligations"])
    assert meta["cohesion_finisher"]["turns"] == 1


def test_obligation_class_extraction_covers_all_five_classes():
    combined = "\n".join([SPEC_ORDER, SPEC_DB, SPEC_ESCAPE, SPEC_SIGTERM, SPEC_RACE])
    obs = auditor.extract_obligations(combined, source_name="SPEC.md")
    classes = {o["class"] for o in obs}
    assert classes == set(auditor.OBLIGATION_CLASSES)
    for ob in obs:
        assert ob["id"].startswith("OB-") and ob["source"] == "SPEC.md" and ob["line"] >= 1
        assert ob["clause"] and ob["keywords"]

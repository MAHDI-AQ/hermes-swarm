"""Receipt privacy: a committed record names the swarm, never the machine that ran it.

The Wave 5 receipt landed with the runner's scratch tree in it —
``C:\\Users\\<name>\\AppData\\Local\\Temp\\pytest-of-<name>\\…`` inside worktree, oracle and board
evidence. That is a privacy leak in a file that lives in git forever, and it makes the receipt
unreproducible on any other host.

These tests pin the fix at the three places it must hold:

* the rule itself (``redact.py``): every encoding of a user/temp path becomes a stable label while
  the tail — file names, relative structure, worktree ids, the command — survives verbatim;
* serialisation: a record or receipt handed to ``record.write_record`` / ``runner.write_receipt``
  cannot reach disk with a host path in it, even when the caller built the record by hand;
* the archive: every ``docs/v27/receipts/*.json`` committed today is clean, and says which
  redaction rules produced it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from swarmbench import record as record_mod
from swarmbench import redact
from swarmbench import runner as bench_runner

REPO_ROOT = record_mod.REPO_ROOT
RECEIPTS_DIR = REPO_ROOT / "docs" / "v27" / "receipts"
RECEIPTS_DIRS = (RECEIPTS_DIR, REPO_ROOT / "docs" / "v28" / "receipts")

#: The same temp tree as it appears in evidence: native, JSON-doubled, JSON-quadrupled, forward
#: slash, lower-case, drive-less and MSYS.
TEMPORARY_PATH_SHAPES = [
    r"C:\Users\alice\AppData\Local\Temp\pytest-of-alice\pytest-7\bench\scenario-11\wt\ab12\app.js",
    r"C:\\Users\\alice\\AppData\\Local\\Temp\\pytest-of-alice\\pytest-7\\bench\\scenario-11\\wt\\ab12\\app.js",
    r"C:\\\\Users\\\\alice\\\\AppData\\\\Local\\\\Temp\\\\pytest-of-alice\\\\pytest-7\\\\bench\\\\app.js",
    r"C:/Users/alice/AppData/Local/Temp/pytest-of-alice/pytest-7/bench/scenario-11/app.js",
    r"c:/users/alice/appdata/local/temp/pytest-of-alice/pytest-7/bench/app.js",
    r"/Users/alice/AppData/Local/Temp/pytest-of-alice/pytest-7/bench/app.js",
    r"/c/Users/alice/AppData/Local/Temp/pytest-of-alice/pytest-7/bench/app.js",
]

#: Tokens that must never appear in a committed record or receipt. ``pytest-of-<user>`` (the
#: label) is allowed; ``pytest-of-<name>`` (a real directory) is not.
SECRET_TOKENS = (
    "sk-",
    "sk_live_",
    "Bearer ",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "X-Api-Key",
    "authorization:",
    "password=",
)


def _forbidden(text: str) -> list[str]:
    """Host-path, username and secret tokens present in *text* (empty list means clean)."""
    lowered = text.lower()
    hits = [
        token
        for token in (
            "c:\\users",
            "c:/users",
            "/users/",
            "/home/",
            "appdata\\local\\temp",
            "appdata/local/temp",
            *SECRET_TOKENS,
        )
        if token.lower() in lowered
    ]
    for name in redact.usernames(text):
        # Path fragments are matched case-insensitively (Windows paths are), the bare name is
        # matched exactly: the OS emits it lower-case, and a capitalised project name is not a person.
        for token in (f"pytest-of-{name}", f"\\{name}\\", f"/{name}/"):
            if token.lower() in lowered:
                hits.append(token)
        if name in text:
            hits.append(name)
    return hits


@pytest.mark.parametrize("shape", TEMPORARY_PATH_SHAPES)
def test_redacts_the_temp_tree_in_every_encoding(shape):
    """A pytest temp path becomes ``<tmp>`` in every encoding the evidence actually uses."""
    redacted = redact.redact_text(shape)
    assert redacted.startswith(redact.TMP_LABEL), redacted
    assert redacted.endswith("app.js"), redacted
    assert "alice" not in redacted.lower(), redacted
    assert "users" not in redacted.lower(), redacted
    assert "appdata" not in redacted.lower(), redacted
    # The relative structure and the worktree id survive, so the evidence still means something.
    assert "bench" in redacted, redacted
    assert "pytest-7" in redacted, redacted


@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        ("/home/alice/project/app.py", "<home>/project/app.py"),
        ("/Users/alice/project/app.py", "<home>/project/app.py"),
        ("/root/project/app.py", "<home>/project/app.py"),
        (r"C:\Users\alice\project\app.py", "<home>\\project\\app.py"),
        (r"C:\Users\alice", "<home>"),
        ("/tmp/pytest-of-alice/pytest-2/test_case0/bench", "<tmp>/pytest-of-<user>/pytest-2/test_case0/bench"),
        ("/var/tmp/build", "<tmp>/build"),
        # Embedded command output carries literal escaped newlines before absolute paths.
        (r"stdout:\n/home/runner/work/repo/packages/plugin/plugin.yaml", r"stdout:\n<home>/work/repo/packages/plugin/plugin.yaml"),
        (r"stdout:\n/tmp/build/app.js", r"stdout:\n<tmp>/build/app.js"),
    ],
)
def test_redacts_home_and_temp_roots(shape, expected):
    assert redact.redact_text(shape) == expected


def test_keeps_the_meaning_of_the_evidence():
    """A redacted detail keeps the file name, the relative path and the whole command."""
    detail = r"Inspect `git -C C:/Users/alice/AppData/Local/Temp/pytest-of-alice/pytest-7/bench/scenario-14/hermes_home/wt/4938a status` and the file index.html"
    redacted = redact.redact_text(detail)
    assert redacted == (
        "Inspect `git -C <tmp>/pytest-of-<user>/pytest-7/bench/scenario-14/hermes_home/wt/4938a "
        "status` and the file index.html"
    )
    assert "git -C" in redacted and " status`" in redacted

    # Relative paths, shas, scope ids and the audit vocabulary are not paths to the user.
    untouched = "swarm/scope/integrate at 705cf5801ad39f8690dfd62ffa48b5eda35cb5fa (BENCH-11, PASS)"
    assert redact.redact_text(untouched) == untouched


def test_a_capitalised_project_name_is_not_a_username():
    """The bare-name scrub is exact-case: a project name is never mistaken for a person."""
    assert redact.redact_text("MAHDI-AQ/hermes-swarm-native") == "MAHDI-AQ/hermes-swarm-native"
    # …while the name the OS emits next to a path is removed wherever it survives on its own.
    text = r"worktree=C:\Users\alice\proj\wt\abc by alice"
    assert redact.redact_text(text) == "worktree=<home>\\proj\\wt\\abc by <user>"


def test_redaction_is_deterministic_and_idempotent(monkeypatch):
    """Same evidence, same bytes — independent of where the sanitizer itself runs."""
    payload = {
        "detail": TEMPORARY_PATH_SHAPES[0],
        "repro": "python -m pytest packages/plugin/tests/swarmbench -q -k scenario_11",
        "rows": [{"path": TEMPORARY_PATH_SHAPES[3], "ok": True, "bytes": 50}],
    }
    once = redact.redact_payload(payload)
    assert redact.redact_payload(payload) == once
    assert redact.redact_payload(once) == once, "redaction must be idempotent"

    for env in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(env, str(REPO_ROOT))
    assert redact.redact_payload(payload) == once, "a TMPDIR inside the checkout must not change labels"
    assert redact.redact_text(TEMPORARY_PATH_SHAPES[0]) == redact.redact_text(TEMPORARY_PATH_SHAPES[0])


def _poisoned_record(number: int = 11) -> dict:
    """A record whose every text field carries a host path — nothing may survive serialisation."""
    return record_mod.build_record(
        scenario=number,
        title=f"row {number} saw {TEMPORARY_PATH_SHAPES[0]}",
        passed=True,
        evidence_detail=json.dumps({"checks": [{"name": "worktree", "ok": True, "detail": TEMPORARY_PATH_SHAPES[1]}]}),
        repro=f"python -m pytest -k scenario_{number:02d} --basetemp {TEMPORARY_PATH_SHAPES[3]}",
        metrics={
            "profile": "P5",
            "wasted_guard_retry_ratio": 0.0,
            "false_positive_human_interrupt_rate": 0,
            "cold_start_s": 1.0,
            "cross_session_survival": 1.0,
        },
        extras={"plan_row": f"row {number} — host path {TEMPORARY_PATH_SHAPES[0]}", "gaps": [], "checks_total": 3},
    )


def test_a_record_cannot_reach_disk_with_a_host_path(tmp_path):
    """Serialisation is the choke point: a hand-built record is sanitised on the way out."""
    path = record_mod.write_record(_poisoned_record(11), tmp_path)
    text = path.read_text(encoding="utf-8")
    assert _forbidden(text) == [], _forbidden(text)
    assert redact.TMP_LABEL in text and "scenario-11" in text
    written = json.loads(text)
    assert written["swarmbench"]["redaction"] == redact.descriptor()
    # ``build_record`` sanitises in memory too, so a caller cannot keep a dirtier copy than the file.
    assert _forbidden(json.dumps(_poisoned_record(11))) == []


def test_a_receipt_cannot_reach_disk_with_a_host_path(tmp_path):
    """The receipt's own rows carry paths too (they are built from outcomes), so they are redacted."""
    records = [_poisoned_record(number) for number in range(1, record_mod.MAX_SCENARIO + 1)]
    path = bench_runner.write_receipt([], tmp_path, tag="bench-redaction", records=records)
    text = path.read_text(encoding="utf-8")
    assert _forbidden(text) == [], _forbidden(text)
    payload = json.loads(text)
    assert payload["suite"]["scenarios_total"] == record_mod.MAX_SCENARIO
    assert all(redact.TMP_LABEL in row["plan_row"] for row in payload["rows"])
    assert len(payload["records"]) == record_mod.MAX_SCENARIO
    assert all(rec["swarmbench"]["redaction"] == redact.descriptor() for rec in payload["records"])
    # The records written beside the receipt are byte-identical to the ones it embeds.
    for rec in payload["records"]:
        sidecar = tmp_path / f"swarmbench-{rec['swarmbench']['scenario']:02d}.json"
        assert json.loads(sidecar.read_text(encoding="utf-8")) == rec


def test_every_archived_record_and_receipt_is_host_and_secret_free():
    """The committed proof is clean today, and says which rules produced it."""
    files = sorted(path for directory in RECEIPTS_DIRS for path in directory.glob("swarmbench-*.json"))
    if not files:
        pytest.skip("no archived receipts in this checkout")
    offenders: dict[str, list[str]] = {}
    for path in files:
        text = path.read_text(encoding="utf-8")
        found = _forbidden(text)
        if found:
            offenders[path.name] = found
        payload = json.loads(text)
        records = payload["records"] if payload.get("kind") == "swarmbench-receipt" else [payload]
        for rec in records:
            assert rec["swarmbench"]["redaction"] == redact.descriptor(), path.name
            assert not _forbidden(json.dumps(rec)), path.name
    assert not offenders, f"host paths or secrets in committed receipts: {offenders}"


def test_the_redaction_rules_describe_themselves():
    """A receipt has to be able to say what was removed, without re-leaking it."""
    described = redact.descriptor()
    assert set(described) == {"version", "home", "temp", "user"}
    assert described["version"] == redact.REDACTION_VERSION
    assert [value for key, value in described.items() if key != "version"] == [
        redact.HOME_LABEL,
        redact.TMP_LABEL,
        redact.USER_LABEL,
    ]
    assert not _forbidden(json.dumps(described))

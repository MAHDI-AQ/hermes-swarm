"""SwarmBench result records in the shape of ``docs/v25/finding.schema.json``.

The bench does not invent a second reporting format: a scenario result is one *finding*
in the audit vocabulary the release gate already parses — ``audit_id`` / ``auditor`` /
``commit`` / ``domain`` / ``findings[]`` — where ``question_id`` is the scenario number
(``BENCH-01`` … ``BENCH-46``), ``verdict`` is ``PASS``/``FAIL`` and ``severity`` marks
the gate weight.

Two schema deltas are deliberate and asserted by the suite (``test_swarmbench.py``):

1. ``audit_id`` accepts ``v26-…`` / ``v27-…`` (the audit schema is pinned to ``v25-``);
2. ``auditor`` accepts ``swarmbench`` so a bench record is never mistaken for a human
   auditor's package.

Every ``findings`` item — the part the release gate reads — is validated against the
*unmodified* ``docs/v25/finding.schema.json`` subschema, so the shape really is shared.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping

from . import redact as redact_mod

REPO_ROOT = Path(__file__).resolve().parents[4]
AUDIT_SCHEMA_PATH = REPO_ROOT / "docs" / "v25" / "finding.schema.json"
DOMAIN = "OPS"
AUDITOR = "swarmbench"
#: The release line these records belong to. ``SWARMBENCH_AUDIT_PREFIX`` lets a later release
#: archive receipts without editing code, exactly like ``SWARMBENCH_COMMIT``.
AUDIT_PREFIX = "v27"
MAX_SCENARIO = 46



def repo_commit() -> str:
    """Short HEAD of the working tree this run measured (never hardcoded)."""
    env_sha = (os.environ.get("SWARMBENCH_COMMIT") or "").strip()
    if env_sha:
        return env_sha
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        sha = (out.stdout or "").strip()
        if out.returncode == 0 and len(sha) >= 7:
            return sha
    except (OSError, subprocess.SubprocessError):
        pass
    return "0000000"


def extended_schema() -> dict[str, Any]:
    """The audit schema with exactly the two documented deltas applied."""
    schema = json.loads(AUDIT_SCHEMA_PATH.read_text(encoding="utf-8"))
    props = schema["properties"]
    props["audit_id"] = {"type": "string", "pattern": "^v(25|26|27)-[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
    props["auditor"] = {"type": "string", "enum": [*props["auditor"]["enum"], AUDITOR]}
    return schema


def audit_id(stamp: str | None = None, *, prefix: str | None = None) -> str:
    """``v27-YYYY-MM-DD``: the audit id pattern, one bench run per day/commit.

    The default stamp is the run's own UTC date (``SWARMBENCH_STAMP`` overrides it), matching the
    receipt's ``generated_at``, so a record never claims to be from a day it was not measured on.
    """
    line = (prefix or os.environ.get("SWARMBENCH_AUDIT_PREFIX") or AUDIT_PREFIX).strip().lstrip("-")
    if not line.startswith("v"):
        line = f"v{line}"
    day = (stamp or os.environ.get("SWARMBENCH_STAMP") or time.strftime("%Y-%m-%d", time.gmtime())).strip()
    return f"{line}-{day}"



def finding_item(
    *,
    scenario: int,
    title: str,
    passed: bool,
    evidence_detail: str,
    repro: str,
    impact: str = "",
    fix: str = "",
    severity: str = "P1",
    confidence: str = "high",
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "question_id": f"BENCH-{scenario:02d}",
        "verdict": "PASS" if passed else "FAIL",
        "severity": severity,
        "title": title[:200],
        "evidence": {
            "kind": "test",
            "detail": evidence_detail[:8000],
            "repro": repro,
        },
        "confidence": confidence,
    }
    if not passed:
        item["impact"] = impact or "A programme metric regressed; the wave gate blocks the release."
        item["fix"] = fix or "Restore the previous behaviour or file the counter-example as a defect."
        item["test"] = repro
    return item


def build_record(
    *,
    scenario: int,
    title: str,
    passed: bool,
    evidence_detail: str,
    repro: str,
    metrics: Mapping[str, Any],
    extras: Mapping[str, Any] | None = None,
    stamp: str | None = None,
    severity: str = "P1",
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "audit_id": audit_id(stamp),
        "auditor": AUDITOR,
        "commit": repo_commit(),
        "domain": DOMAIN,
        "findings": [
            finding_item(
                scenario=scenario,
                title=title,
                passed=passed,
                evidence_detail=evidence_detail,
                repro=repro,
                severity=severity,
            )
        ],
    }
    # Metrics travel beside the finding in the same file; the audit reader ignores
    # unknown-to-it extras only if they live under the finding's evidence detail, so
    # keep them in a sibling key that the strict schema does not see (validated
    # separately by ``record_metrics_schema``).
    record["swarmbench"] = {
        "scenario": scenario,
        "metrics": dict(metrics),
        **({"extras": dict(extras)} if extras else {}),
        # Provenance for the privacy step below: which labels, which rule version. Machine-free
        # by construction, so it cannot re-leak what the redaction removed.
        "redaction": redact_mod.descriptor(),
    }
    return sanitize_record(record)


def sanitize_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """The one place a record becomes file-safe: redact every string it carries.

    Called by :func:`build_record` (so an in-memory record already matches its file) and again by
    :func:`write_record` (so a caller that built or edited a record by hand cannot commit a host
    path). ``redact.redact_text`` is idempotent, so running it twice changes nothing.
    """
    return redact_mod.redact_payload(dict(record))


def record_metrics_schema() -> dict[str, Any]:
    """Lenient schema for the ``swarmbench`` sidecar (the audit schema does not model it)."""
    return {
        "type": "object",
        "required": ["scenario", "metrics"],
        "properties": {
            "scenario": {"type": "integer", "minimum": 1, "maximum": MAX_SCENARIO},
            "metrics": {
                "type": "object",
                "required": [
                    "profile",
                    "wasted_guard_retry_ratio",
                    "false_positive_human_interrupt_rate",
                    "cold_start_s",
                    "cross_session_survival",
                ],
            },
            "extras": {"type": "object"},
        },
    }


def audit_view(record: Mapping[str, Any]) -> dict[str, Any]:
    """Strip the sidecar so the result validates against the unmodified audit schema."""
    return {k: v for k, v in record.items() if k != "swarmbench"}


def validate_record(record: Mapping[str, Any], *, jsonschema=None) -> None:
    """Validate the audit view against the extended schema; raise with the reason."""
    js = jsonschema
    if js is None:  # pragma: no cover - jsonschema is a CI dependency, kept optional locally
        try:
            import jsonschema as js  # type: ignore[no-redef]
        except ImportError:
            return
    js.validate(instance=audit_view(record), schema=extended_schema())


def validate_against_upstream(record: Mapping[str, Any], *, jsonschema=None) -> None:
    """Validate each finding against the *unmodified* schema's ``findings.items``."""
    js = jsonschema
    if js is None:
        try:
            import jsonschema as js  # type: ignore[no-redef]
        except ImportError:
            return
    upstream = json.loads(AUDIT_SCHEMA_PATH.read_text(encoding="utf-8"))
    item_schema = upstream["properties"]["findings"]["items"]
    for item in record.get("findings") or []:
        js.validate(instance=item, schema=item_schema)


def default_record_dir() -> Path:
    env = (os.environ.get("SWARMBENCH_RECORD_DIR") or "").strip()
    if env:
        return Path(env)
    import tempfile

    return Path(tempfile.gettempdir()) / "swarmbench-records"


def write_record(record: Mapping[str, Any], directory: Path | None = None) -> Path:
    target = Path(directory) if directory is not None else default_record_dir()
    target.mkdir(parents=True, exist_ok=True)
    scenario = int((record.get("swarmbench") or {}).get("scenario") or 0)
    path = target / f"swarmbench-{scenario:02d}.json"
    payload = sanitize_record(record)
    path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return path

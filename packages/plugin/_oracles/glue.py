"""DB-facing glue between the swarm bus and the fallback oracles (Wave 1.4).

``_bus.verification`` owns the public symbols (``scope_oracle_manifest``,
``oracle_packet_lines``, ``step_evidence_plan``, ``run_step_evidence``) but keeps
them as thin delegators; everything that touches SQLite lives here so neither
module approaches the 1,100-line ceiling.

The bus facade is passed in explicitly (``bus``) instead of imported, so this
module stays importable from a loose test harness that loads the plugin files
without the package around them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

try:  # normal plugin package import
    from . import builtins as _builtins
    from . import preflight as _preflight
    from . import runner as _runner
except Exception:  # pragma: no cover - bare-file loading in a loose harness
    import sys as _sys

    _builtins = _sys.modules.get("swarm_oracles_builtins")
    _preflight = _sys.modules.get("swarm_oracles_preflight")
    _runner = _sys.modules.get("swarm_oracles_runner")

#: Key under which the preflight manifest lives inside ``oracle_manifest_json``.
MANIFEST_KEY = "toolchain"

#: Same-tree auto-runs are never repeated (see ``run_step_evidence``); this is the
#: per-attempt ceiling for a worker that keeps fixing and resubmitting.
AUTO_RUN_CAP = 6


def _scope_doc(conn: Any, bus: Any, scope_id: str) -> tuple[dict[str, Any], str]:
    """``(oracle_manifest_json as dict, project_root)`` for a scope; ``({}, '')`` when absent."""
    try:
        row = conn.execute("SELECT oracle_manifest_json, loop_spec_json FROM scopes WHERE scope_id=?",
                           (scope_id,)).fetchone()
    except Exception:
        return {}, ""
    if row is None:
        return {}, ""
    doc = bus._parse_meta(row["oracle_manifest_json"])
    if not isinstance(doc, dict):
        doc = {}
    loop_spec = bus._parse_meta(row["loop_spec_json"])
    root = ""
    if isinstance(loop_spec, dict):
        root = str(loop_spec.get("project_root") or loop_spec.get("cwd") or "").strip()
    return doc, root


def scope_manifest(conn: Any, bus: Any, scope_id: str, *, project_root: str = "",
                   force: bool = False, ttl_s: float = 900.0) -> dict[str, Any]:
    """Return the scope's toolchain manifest, running the 200 ms preflight on first touch.

    Fresh entries are reused, so repeated calls are one row read and never a
    re-probe. The preflight merges under ``toolchain`` and leaves every other key
    of the existing manifest document untouched.
    """
    doc, loop_root = _scope_doc(conn, bus, scope_id)
    root = str(project_root or "").strip() or loop_root
    entry = doc.get(MANIFEST_KEY)
    if _preflight is None:
        return doc
    if not force and _preflight.manifest_fresh(entry, root, ttl_s=ttl_s):
        return doc
    try:
        fresh = _preflight.run_preflight(root)
    except Exception:
        return doc
    merged = {**doc, MANIFEST_KEY: fresh}

    def _persist() -> None:
        conn.execute("UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?",
                     (json.dumps(merged, ensure_ascii=False), scope_id))

    try:
        bus._run_immediate(conn, _persist)
    except Exception:
        return merged
    return merged


def manifest_commands(conn: Any, bus: Any, scope_id: str, *, project_root: str = "") -> list[str]:
    """Exact runnable commands the preflight found for this scope's repo."""
    doc = scope_manifest(conn, bus, scope_id, project_root=project_root)
    if _preflight is None:
        return []
    try:
        return list(_preflight.commands(doc.get(MANIFEST_KEY) or {}))
    except Exception:
        return []


def packet_lines(conn: Any, bus: Any, scope_id: str, *, limit: int = 8,
                 project_root: str = "") -> list[str]:
    """Prompt lines a packet builder renders: the exact checks that exist here."""
    if _preflight is None or not scope_id:
        return []
    doc = scope_manifest(conn, bus, scope_id, project_root=project_root)
    try:
        return list(_preflight.render_lines(doc.get(MANIFEST_KEY) or {}, limit=limit))
    except Exception:
        return []


def _plan_files(conn: Any, bus: Any, scope_id: str, step: dict[str, Any],
                files_changed: list[str] | None) -> list[str]:
    """Union of declared files and the step's delta-artifact files."""
    files: list[str] = []
    for raw in files_changed or []:
        txt = str(raw or "").strip()
        if txt and txt not in files:
            files.append(txt)
    step_id = int(step.get("step_id") or 0)
    if step_id > 0:
        try:
            rows = conn.execute(
                "SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='delta'"
                " ORDER BY id DESC LIMIT 3",
                (scope_id, step_id),
            ).fetchall()
        except Exception:
            rows = []
        for r in rows:
            meta = bus._parse_meta(r["meta_json"])
            for raw in meta.get("files_changed") or []:
                txt = str(raw or "").strip()
                if txt and txt not in files:
                    files.append(txt)
    return files


def step_plan(conn: Any, bus: Any, scope_id: str, step: dict[str, Any], *,
              files_changed: list[str] | None = None, cwd: str = "",
              root: str = "") -> dict[str, Any]:
    """Decide how this step proves itself: its ``evidence_cmd`` or a built-in oracle.

    Order: ``steps.evidence_cmd`` → ``work_packet.acceptance_cmd`` → built-in
    oracle chosen by the extensions the step touched. ``oracle_type='none'`` means
    neither exists, and the caller keeps the old actionable bounce.
    """
    empty = {"oracle_type": "none", "command": "", "source": "", "label": "", "kinds": [], "paths": {}}
    cmd = str(step.get("evidence_cmd") or "").strip()
    if cmd:
        return {**empty, "oracle_type": "command", "command": cmd, "source": "step.evidence_cmd", "label": cmd}
    packet = bus._parse_meta(step.get("work_packet_json"))
    if not isinstance(packet, dict):
        packet = {}
    pkt_cmd = str(packet.get("acceptance_cmd") or "").strip()
    if pkt_cmd:
        return {**empty, "oracle_type": "command", "command": pkt_cmd,
                "source": "work_packet.acceptance_cmd", "label": pkt_cmd}
    if _builtins is None:
        return empty
    _doc, loop_root = _scope_doc(conn, bus, scope_id)
    work_root = str(cwd or root or loop_root or "").strip()
    files = _plan_files(conn, bus, scope_id, step, files_changed)
    if not files and work_root:
        try:
            files = list(_builtins.touched_paths(work_root))[:50]
        except Exception:
            files = []
    headings: list[str] = []
    for src in (packet.get("required_headings"), step.get("required_headings")):
        if isinstance(src, str):
            src = [src]
        for raw in src or []:
            txt = str(raw or "").strip()
            if txt and txt not in headings:
                headings.append(txt)
    try:
        plan = _builtins.build_plan(files, work_root, required_headings=headings)
    except Exception:
        return empty
    if not isinstance(plan, dict):
        return empty
    plan.setdefault("source", "builtin")
    return plan


def _auto_run_prior(conn: Any, bus: Any, scope_id: str, step_id: int, attempt: int,
                    tree_sha: str, fingerprint: str = "") -> dict[str, Any] | None:
    """Newest auto-run evidence for this (step, attempt, tree) — the no-retry fence.

    A prior run only counts as "the same tree" when both the tree SHA and the file
    fingerprint match; the bus caches ``git_tree_sha`` for a couple of seconds, so a
    quick edit can otherwise masquerade as an unchanged tree and block a real fix.
    """
    try:
        rows = conn.execute(
            "SELECT id, git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=?"
            " AND type='evidence' ORDER BY id DESC LIMIT 30",
            (scope_id, int(step_id), max(1, int(attempt))),
        ).fetchall()
    except Exception:
        return None
    want = str(tree_sha or "").strip()
    want_fp = str(fingerprint or "").strip()
    for r in rows:
        meta = bus._parse_meta(r["meta_json"])
        if not meta.get("auto_run"):
            continue
        if want and str(r["git_tree_sha"] or "").strip() != want:
            continue
        got_fp = str(meta.get("files_fingerprint") or "").strip()
        if want_fp and got_fp and got_fp != want_fp:
            continue
        return {
            "artifact_id": int(r["id"]),
            "returncode": int(meta.get("returncode", -1)),
            "command": str(meta.get("command") or ""),
            "stderr_tail": str(meta.get("stderr_tail") or ""),
            "failures": list(meta.get("failures") or []),
            "oracle_type": str(meta.get("oracle_type") or ""),
            "tree_sha": str(r["git_tree_sha"] or ""),
        }
    return None


def _auto_run_count(conn: Any, bus: Any, scope_id: str, step_id: int, attempt: int) -> int:
    try:
        rows = conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence'",
            (scope_id, int(step_id), max(1, int(attempt))),
        ).fetchall()
    except Exception:
        return 0
    return sum(1 for r in rows if bus._parse_meta(r["meta_json"]).get("auto_run"))


def _record(conn: Any, bus: Any, scope_id: str, step_id: int, attempt: int, producer: str,
            result: dict[str, Any], tree_sha: str) -> dict[str, Any]:
    """Persist one auto-run as tree-SHA-bound evidence (exit code kept in meta)."""
    command = str(result.get("command") or "oracle")
    rc = int(result.get("returncode") or 0)
    tail = str(result.get("stderr_tail") or "")
    body = f"$ {command}\nexit={rc}" + (f"\n{tail}" if tail else "")
    meta = {
        "command": command,
        "returncode": rc,
        "valid": True,
        "auto_run": True,
        "oracle_type": str(result.get("oracle_type") or ""),
        "oracle_label": str(result.get("oracle_label") or ""),
        "elapsed_ms": result.get("elapsed_ms"),
        "timed_out": bool(result.get("timed_out")),
        "degraded": bool(result.get("degraded")),
        "failures": list(result.get("failures") or [])[:8],
        "checks": list(result.get("checks") or [])[:24],
        "stderr_tail": tail[:2000],
        "stdout_tail": str(result.get("stdout_tail") or "")[:1000],
        "files_fingerprint": str(result.get("files_fingerprint") or ""),
    }
    slug = "evidence:oracle-" + hashlib.sha1(command.encode("utf-8")).hexdigest()[:8]
    return bus.artifact_add(conn, scope_id, producer or "oracle", slug, type_value="evidence",
                            body=body[: bus.MAX_ARTIFACT_BODY], meta=meta, step_id=int(step_id),
                            attempt=max(1, int(attempt)), git_tree_sha=(tree_sha or "").strip())


def _fingerprint_paths(plan: dict[str, Any], work_root: str, files_changed: list[str] | None) -> list[str]:
    paths: list[str] = []
    if plan.get("oracle_type") == "builtin":
        for vals in (plan.get("paths") or {}).values():
            paths.extend(str(v) for v in (vals or []))
        return paths
    paths = [str(f) for f in (files_changed or []) if str(f or "").strip()]
    if not paths and work_root and _builtins is not None:
        try:
            paths = list(_builtins.touched_paths(work_root))[:50]
        except Exception:
            paths = []
    return paths


def run_evidence(conn: Any, bus: Any, scope_id: str, step: dict[str, Any], *,
                 cwd: str = "", producer_session: str = "", attempt: int = 0,
                 tree_sha: str = "", files_changed: list[str] | None = None,
                 root: str = "", timeout_s: float = 0.0) -> dict[str, Any]:
    """Run the step's evidence command / built-in oracle inside the submit call.

    Success records tree-SHA-bound evidence and returns ``{"ok": True, ...}`` so
    the submission completes in one turn. Failure returns a typed
    ``verification_failed`` payload with the command, exit code and stderr tail.
    A second call for the *same* (step, attempt, tree, file state) never re-runs a
    failed oracle: it replays the recorded failure with ``no_retry=True``.
    """
    if _runner is None:
        return {"ok": False, "error_code": "verification_error", "error": "oracle runner unavailable",
                "command": "", "returncode": -1, "stderr_tail": "", "tree_sha": str(tree_sha or "")}
    step_id = int(step.get("step_id") or 0)
    attempt_i = max(1, int(attempt or step.get("attempt") or 1))
    work_root = str(cwd or root or "").strip()
    sha = str(tree_sha or "").strip()
    if not sha and work_root:
        try:
            sha = str(bus.compute_git_tree_sha(work_root) or "").strip()
        except Exception:
            sha = ""
    try:
        plan = step_plan(conn, bus, scope_id, step, files_changed=files_changed, cwd=work_root, root=root)
    except Exception as exc:
        return {"ok": False, "error_code": "verification_error", "error": f"oracle planning failed: {exc}",
                "command": "", "returncode": -1, "stderr_tail": "", "tree_sha": sha}
    if plan.get("oracle_type") == "none" or (plan.get("oracle_type") == "builtin" and not plan.get("kinds")):
        return {"ok": False, "error_code": "no_oracle", "skipped": True, "command": "",
                "returncode": -1, "stderr_tail": "",
                "reason": "no explicit evidence_cmd and no built-in oracle matched the touched files",
                "tree_sha": sha}

    fingerprint = ""
    fp_paths = _fingerprint_paths(plan, work_root, files_changed)
    if _builtins is not None and fp_paths:
        try:
            fingerprint = str(_builtins.file_fingerprint(fp_paths, work_root) or "")
        except Exception:
            fingerprint = ""

    prior = _auto_run_prior(conn, bus, scope_id, step_id, attempt_i, sha, fingerprint)
    if prior is not None:
        if prior["returncode"] == 0:
            return {"ok": True, "already": True, "oracle_type": prior["oracle_type"] or plan.get("oracle_type"),
                    "command": prior["command"], "returncode": 0, "artifact_id": prior["artifact_id"],
                    "tree_sha": sha, "attempt": attempt_i}
        return {
            "ok": False, "error_code": "verification_failed", "no_retry": True,
            "command": prior["command"], "returncode": prior["returncode"],
            "stderr_tail": prior["stderr_tail"], "failures": prior["failures"],
            "oracle_type": prior["oracle_type"] or plan.get("oracle_type"),
            "artifact_id": prior["artifact_id"], "tree_sha": sha, "attempt": attempt_i,
            "retry_blocked_reason": "the oracle already failed on this exact tree; edit files to change the tree SHA",
        }
    if _auto_run_count(conn, bus, scope_id, step_id, attempt_i) >= AUTO_RUN_CAP:
        return {"ok": False, "error_code": "verification_failed", "no_retry": True, "command": "",
                "returncode": -1, "stderr_tail": "",
                "retry_blocked_reason": f"auto-run ceiling ({AUTO_RUN_CAP}) reached for this attempt",
                "tree_sha": sha, "attempt": attempt_i}

    timeout = float(timeout_s or 0.0) or _runner.timeout_from_env()
    result: dict[str, Any]
    if plan.get("oracle_type") == "command":
        raw = _runner.run_command(str(plan.get("command") or ""), cwd=work_root, timeout_s=timeout)
        result = {**raw, "oracle_type": "command", "oracle_label": raw.get("command") or "",
                  "checks": [], "failures": [], "degraded": False}
        if not raw.get("ok"):
            detail = str(raw.get("stderr_tail") or "").strip() or f"exit {raw.get('returncode')}"
            result["failures"] = [detail.splitlines()[-1][:300] if detail else "command failed"]
    else:
        if _builtins is None:
            return {"ok": False, "error_code": "verification_error", "error": "fallback oracles unavailable",
                    "command": "", "returncode": -1, "stderr_tail": "", "tree_sha": sha}
        manifest = scope_manifest(conn, bus, scope_id, project_root=work_root)
        raw = _builtins.run_plan(plan, root=work_root, manifest=manifest,
                                 timeout_s=min(120.0, max(10.0, timeout)))
        result = {**raw, "oracle_type": "builtin", "oracle_label": str(plan.get("label") or ""),
                  "command": str(plan.get("label") or "oracle:builtin"),
                  "returncode": 0 if raw.get("ok") else 1}
    result["files_fingerprint"] = fingerprint
    try:
        art = _record(conn, bus, scope_id, step_id, attempt_i, producer_session, result, sha)
        artifact_id = int(art.get("id") or 0)
    except Exception:
        artifact_id = 0
    ok = bool(result.get("ok"))
    payload = {
        "ok": ok,
        "oracle_type": result.get("oracle_type"),
        "oracle_label": result.get("oracle_label"),
        "command": result.get("command"),
        "returncode": int(result.get("returncode") or 0),
        "stdout_tail": str(result.get("stdout_tail") or ""),
        "stderr_tail": str(result.get("stderr_tail") or ""),
        "failures": list(result.get("failures") or [])[:8],
        "checks": list(result.get("checks") or [])[:24],
        "elapsed_ms": result.get("elapsed_ms"),
        "timed_out": bool(result.get("timed_out")),
        "degraded": bool(result.get("degraded")),
        "artifact_id": artifact_id,
        "tree_sha": sha,
        "attempt": attempt_i,
    }
    if not ok:
        payload["error_code"] = "verification_failed"
    try:
        bus._publish_scope_event(conn, "verification.auto_run", scope_id=scope_id,
                                 payload={"step_id": step_id, "attempt": attempt_i, "ok": ok,
                                          "oracle_type": payload["oracle_type"],
                                          "returncode": payload["returncode"],
                                          "command": str(payload["command"] or "")[:200]})
    except Exception:
        pass
    return payload

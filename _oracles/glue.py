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
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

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
#: default per-attempt ceiling (``0`` = unlimited via ``auto_oracle_run_cap``).
AUTO_RUN_CAP = 12


def _effective_auto_run_cap() -> int:
    """Resolve ``auto_oracle_run_cap`` (legacy alias ``oracle_auto_run_cap``) from env/config (``0`` = unlimited)."""
    for env_key in ("HERMES_SWARM_AUTO_ORACLE_RUN_CAP", "HERMES_SWARM_ORACLE_AUTO_RUN_CAP"):
        raw_env = os.environ.get(env_key)
        if raw_env is not None and str(raw_env).strip() != "":
            try:
                return max(0, int(raw_env))
            except Exception:
                pass
    try:
        from .._hooks import config as _cfg  # type: ignore
    except Exception:
        try:
            from _hooks import config as _cfg  # type: ignore
        except Exception:
            _cfg = None  # type: ignore[assignment]
    if _cfg is not None:
        snap_fn = getattr(_cfg, "get_runtime_config_snapshot", None)
        if callable(snap_fn):
            try:
                vals = (snap_fn() or {}).get("values") or {}
                for cfg_key in ("auto_oracle_run_cap", "oracle_auto_run_cap"):
                    if cfg_key in vals and vals[cfg_key] is not None:
                        return max(0, int(vals[cfg_key]))
            except Exception:
                pass
    return max(0, int(AUTO_RUN_CAP))


def _scope_doc(conn: Any, bus: Any, scope_id: str) -> tuple[dict[str, Any], str]:
    """``(oracle_manifest_json as dict, project_root)`` for a scope; ``({}, '')`` when absent."""
    doc, root, _loop_spec = _scope_context(conn, bus, scope_id)
    return doc, root


def _scope_context(conn: Any, bus: Any, scope_id: str) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """``(oracle_manifest_json, project_root, loop_spec_json)`` for a scope."""
    try:
        row = conn.execute("SELECT oracle_manifest_json, loop_spec_json, domain_pack FROM scopes WHERE scope_id=?",
                           (scope_id,)).fetchone()
    except Exception:
        try:
            row = conn.execute("SELECT oracle_manifest_json, loop_spec_json FROM scopes WHERE scope_id=?",
                               (scope_id,)).fetchone()
        except Exception:
            return {}, "", {}
    if row is None:
        return {}, "", {}
    doc = bus._parse_meta(row["oracle_manifest_json"])
    if not isinstance(doc, dict):
        doc = {}
    loop_spec = bus._parse_meta(row["loop_spec_json"])
    if not isinstance(loop_spec, dict):
        loop_spec = {}
    root = str(loop_spec.get("project_root") or loop_spec.get("cwd") or "").strip()
    try:
        col_pack = str(row["domain_pack"] or "").strip()
        if col_pack and not loop_spec.get("domain_pack"):
            loop_spec = {**loop_spec, "domain_pack": col_pack}
    except Exception:
        pass
    return doc, root, loop_spec


def _recent_step_spans(
    conn: Any,
    bus: Any,
    scope_id: str,
    step_id: int,
    attempt: int,
    *,
    limit: int = 24,
) -> list[dict[str, Any]]:
    """Collect recent step evidence/tool outputs as claim-verification spans for ``forensics.py``."""
    spans: list[dict[str, Any]] = []
    if not scope_id:
        return spans
    try:
        ev_rows = conn.execute(
            "SELECT id, name, body, meta_json FROM artifacts "
            "WHERE scope_id=? AND step_id=? AND attempt>=? AND type IN ('evidence', 'report', 'log') "
            "ORDER BY id DESC LIMIT ?",
            (scope_id, int(step_id or 0), max(1, int(attempt or 1)), int(limit)),
        ).fetchall()
    except Exception:
        ev_rows = []
    for r in ev_rows:
        meta = bus._parse_meta(r["meta_json"]) if hasattr(bus, "_parse_meta") else {}
        if not isinstance(meta, dict):
            meta = {}
        parts = [
            str(meta.get("command") or ""),
            str(meta.get("stdout_tail") or ""),
            str(meta.get("stderr_tail") or ""),
            str(r["body"] or "")[:2000],
        ]
        output = "\n".join(p for p in parts if p).strip()
        if output:
            spans.append({
                "id": f"artifact:{r['id']}",
                "tool": str(meta.get("oracle_type") or r["name"] or "evidence"),
                "output": output[:4000],
            })
    if len(spans) < limit:
        rem = max(0, int(limit) - len(spans))
        try:
            evt_rows = conn.execute(
                "SELECT seq, event_type, actor, payload_json FROM events "
                "WHERE scope_id=? AND event_type IN ('span.tool_execution', 'middleware.tool_execution', 'tool_call', 'tool') "
                "ORDER BY seq DESC LIMIT ?",
                (scope_id, rem),
            ).fetchall()
        except Exception:
            evt_rows = []
        for er in evt_rows:
            pl = bus._parse_meta(er["payload_json"]) if hasattr(bus, "_parse_meta") else {}
            if not isinstance(pl, dict):
                pl = {}
            out_txt = str(pl.get("output") or pl.get("result") or pl.get("snippet") or pl.get("stdout") or "").strip()
            if out_txt:
                spans.append({
                    "id": f"event:{er['seq']}",
                    "tool": str(pl.get("tool") or pl.get("tool_name") or er["event_type"]),
                    "output": out_txt[:4000],
                })
    return spans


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
    if _preflight is None or not root:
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
    except Exception as exc:
        import logging

        logging.getLogger(__name__).warning("scope_manifest persist failed for %s: %s", scope_id, exc)
        return doc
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
    _doc, loop_root, loop_spec = _scope_context(conn, bus, scope_id)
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
    # Forward step/scope context so postures, rubric_gen, prose_math, anti_slop,
    # doc_file_auditor, and forensics receive real runtime inputs instead of blanks.
    task_text = str(packet.get("objective") or step.get("objective") or packet.get("task") or step.get("name") or "").strip()
    if task_text and not plan.get("task"):
        plan["task"] = task_text
    posture_val = str(packet.get("posture") or step.get("posture") or loop_spec.get("posture") or "").strip()
    if posture_val and not plan.get("posture_requested"):
        plan["posture_requested"] = posture_val
    pack_val = str(packet.get("domain_pack") or loop_spec.get("domain_pack") or "").strip()
    if pack_val and not plan.get("domain_pack"):
        plan["domain_pack"] = pack_val
    doc_spec_val = packet.get("doc_spec") or loop_spec.get("doc_spec")
    if isinstance(doc_spec_val, dict) and doc_spec_val and not plan.get("doc_spec"):
        plan["doc_spec"] = dict(doc_spec_val)
    if packet.get("anti_slop") is not None and "anti_slop" not in plan:
        plan["anti_slop"] = bool(packet.get("anti_slop"))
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
    # Greenfield / non-git dirs without a tree SHA or file fingerprint must never
    # permanently lock retries by replaying an unanchored prior failure forever.
    if not want and not want_fp:
        return None
    for r in rows:
        meta = bus._parse_meta(r["meta_json"])
        if not meta.get("auto_run"):
            continue
        got_sha = str(r["git_tree_sha"] or "").strip()
        if want and got_sha != want:
            continue
        got_fp = str(meta.get("files_fingerprint") or "").strip()
        if want_fp and got_fp != want_fp:
            continue
        if not want and not got_fp:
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


_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def _file_sha256_and_size(path: Path) -> tuple[str, int]:
    """Bounded streaming SHA-256 and byte count for a captured image file."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def _allowed_visual_roots() -> list[Path]:
    """Sanctioned screenshot storage roots (never arbitrary host paths)."""
    roots: list[Path] = []
    explicit = str(os.environ.get("HERMES_SWARM_VISUAL_DIR") or "").strip()
    if explicit:
        roots.append(Path(explicit))
    home = str(os.environ.get("HERMES_HOME") or "").strip()
    if home:
        roots.append(Path(home) / "plugin-data" / "swarm-visual")
    try:
        roots.append(Path.home() / ".cache" / "hermes-swarm" / "visual-qa")
    except Exception:
        pass
    try:
        roots.append(Path(tempfile.gettempdir()))
    except Exception:
        pass
    resolved: list[Path] = []
    for root in roots:
        try:
            resolved.append(root.resolve())
        except OSError:
            continue
    return resolved


def _is_confined_image(raw_path: Any, allowed_roots: list[Path]) -> Path | None:
    text = str(raw_path or "").strip()
    if not text:
        return None
    try:
        cand = Path(text)
        if cand.suffix.lower() not in _IMAGE_SUFFIXES:
            return None
        resolved = cand.resolve()
        if not resolved.is_file():
            return None
        if resolved.stat().st_size <= 0:
            return None
        if allowed_roots and not any(
            resolved == root or root in resolved.parents for root in allowed_roots
        ):
            return None
        return resolved
    except OSError:
        return None


def _persist_visual_artifacts(
    conn: Any,
    bus: Any,
    scope_id: str,
    step_id: int,
    attempt: int,
    producer: str,
    visual_meta: dict[str, Any],
    tree_sha: str,
) -> list[int]:
    """Persist captured Visual QA screenshots as real ``screenshot``/``visual_diff`` artifacts.

    Desktop Lightbox and ``vision_analyze`` consume these rows directly. Never raises.
    """
    if not isinstance(visual_meta, dict) or visual_meta.get("skipped"):
        return []
    shots = visual_meta.get("screenshots") if isinstance(visual_meta.get("screenshots"), dict) else {}
    att = visual_meta.get("attachment") if isinstance(visual_meta.get("attachment"), dict) else {}
    allowed_roots = _allowed_visual_roots()
    after_path = _is_confined_image(shots.get("after") or att.get("after_path") or att.get("path"), allowed_roots)
    if after_path is None:
        return []
    before_path = _is_confined_image(shots.get("before") or att.get("before_path"), allowed_roots)
    art_type = "visual_diff" if before_path is not None else "screenshot"
    try:
        sha_hex, byte_size = _file_sha256_and_size(after_path)
    except OSError:
        return []
    mime = _MIME_BY_SUFFIX.get(after_path.suffix.lower(), "image/png")
    after_uri = str(visual_meta.get("after_url") or att.get("after_url") or visual_meta.get("url") or after_path.as_uri()).strip()
    base_url = str(visual_meta.get("base_url") or att.get("base_url") or (before_path.as_uri() if before_path else "")).strip()
    prev_url = str(visual_meta.get("prev_url") or att.get("prev_url") or base_url).strip()
    backend = str(visual_meta.get("backend") or att.get("backend") or "").strip()
    errs = list(visual_meta.get("errors") or [])[:5]
    caption = (
        f"Visual diff ({backend or 'browser'}): {len(errs)} error(s)"
        if art_type == "visual_diff"
        else f"Screenshot ({backend or 'browser'}): {len(errs)} error(s)"
    )
    meta = {
        "name": after_path.name,
        "kind": "image",
        "type": art_type,
        "mime": mime,
        "path": str(after_path),
        "after_path": str(after_path),
        "before_path": str(before_path) if before_path else "",
        "url": str(visual_meta.get("url") or att.get("url") or ""),
        "after_url": after_uri,
        "base_url": base_url,
        "prev_url": prev_url,
        "backend": backend,
        "errors": len(errs),
        "error_samples": errs,
        "resource_errors": list(visual_meta.get("resource_errors") or [])[:5],
        "bytes": byte_size,
        "sha256": sha_hex,
        "caption": caption,
        "auto_run": True,
    }
    slug = f"{art_type}:{after_path.name}"
    body = caption + (f"\nerrors: {'; '.join(errs[:3])}" if errs else "")
    try:
        art = bus.artifact_add(
            conn,
            scope_id,
            producer or "oracle",
            slug,
            type_value=art_type,
            body=body[: getattr(bus, "MAX_ARTIFACT_BODY", 65536)],
            meta=meta,
            step_id=int(step_id),
            attempt=max(1, int(attempt)),
            git_tree_sha=(tree_sha or "").strip(),
            mime_type=mime,
            byte_size=byte_size,
            sha256=sha_hex,
            uri=after_path.as_uri(),
        )
        aid = int((art or {}).get("id") or 0)
        return [aid] if aid > 0 else []
    except Exception:
        return []


def _compact_visual_meta(visual_meta: Any, artifact_ids: list[int]) -> dict[str, Any]:
    if not isinstance(visual_meta, dict) or not visual_meta:
        return {}
    return {
        "required": bool(visual_meta.get("required")),
        "ok": bool(visual_meta.get("ok", True)),
        "skipped": bool(visual_meta.get("skipped")),
        "degraded": bool(visual_meta.get("degraded")),
        "backend": str(visual_meta.get("backend") or ""),
        "reason": str(visual_meta.get("reason") or ""),
        "screenshots": dict(visual_meta.get("screenshots") or {}),
        "base_url": str(visual_meta.get("base_url") or ""),
        "prev_url": str(visual_meta.get("prev_url") or ""),
        "after_url": str(visual_meta.get("after_url") or ""),
        "errors": list(visual_meta.get("errors") or [])[:5],
        "attachment": dict(visual_meta.get("attachment") or {}),
        "artifact_ids": list(artifact_ids),
    }


def _record(conn: Any, bus: Any, scope_id: str, step_id: int, attempt: int, producer: str,
            result: dict[str, Any], tree_sha: str,
            *, visual_artifact_ids: list[int] | None = None) -> dict[str, Any]:
    """Persist one auto-run as tree-SHA-bound evidence (exit code kept in meta)."""
    command = str(result.get("command") or "oracle")
    rc = int(result.get("returncode") or 0)
    tail = str(result.get("stderr_tail") or "")
    body = f"$ {command}\nexit={rc}" + (f"\n{tail}" if tail else "")
    vis_ids = list(visual_artifact_ids or [])
    vis_compact = _compact_visual_meta(result.get("visual"), vis_ids)
    all_failures = list(result.get("failures") or [])
    all_checks = list(result.get("checks") or [])
    meta = {
        "command": command,
        "returncode": rc,
        "valid": True,
        "record_valid": True,
        "passed": rc == 0,
        "auto_run": True,
        "oracle_type": str(result.get("oracle_type") or ""),
        "oracle_label": str(result.get("oracle_label") or ""),
        "elapsed_ms": result.get("elapsed_ms"),
        "timed_out": bool(result.get("timed_out")),
        "degraded": bool(result.get("degraded")),
        "failures": all_failures[:8],
        "total_failures": len(all_failures),
        "failures_truncated": len(all_failures) > 8,
        "checks": all_checks[:24],
        "total_checks": len(all_checks),
        "checks_truncated": len(all_checks) > 24,
        "stderr_tail": tail[:2000],
        "stdout_tail": str(result.get("stdout_tail") or "")[:1000],
        "files_fingerprint": str(result.get("files_fingerprint") or ""),
    }
    if vis_compact:
        meta["visual"] = vis_compact
    if vis_ids:
        meta["visual_artifact_ids"] = vis_ids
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
                 root: str = "", timeout_s: float = 0.0,
                 force_recheck: bool = False) -> dict[str, Any]:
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
    eff_cap = _effective_auto_run_cap()
    if eff_cap > 0 and not force_recheck and _auto_run_count(conn, bus, scope_id, step_id, attempt_i) >= eff_cap:
        return {"ok": False, "error_code": "verification_failed", "no_retry": True, "command": "",
                "returncode": -1, "stderr_tail": "",
                "retry_blocked_reason": (
                    f"auto-run ceiling ({eff_cap}) reached for this attempt; "
                    "pass force_recheck=True or set auto_oracle_run_cap=0 (unlimited)"
                ),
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
        step_spans = _recent_step_spans(conn, bus, scope_id, step_id, attempt_i)
        base_kwargs: dict[str, Any] = {
            "root": work_root,
            "manifest": manifest,
            "timeout_s": max(10.0, timeout),
            "visual_options": {"scope_id": scope_id} if scope_id else None,
        }
        extra_kwargs: dict[str, Any] = {
            "task": str(plan.get("task") or ""),
            "posture": str(plan.get("posture_requested") or ""),
            "domain_pack": str(plan.get("domain_pack") or ""),
            "doc_spec": plan.get("doc_spec") if isinstance(plan.get("doc_spec"), dict) else None,
            "spans": step_spans,
        }
        try:
            raw = _builtins.run_plan(plan, **base_kwargs, **extra_kwargs)
        except TypeError as exc:
            if "unexpected keyword argument" not in str(exc):
                raise
            raw = _builtins.run_plan(plan, **base_kwargs)
        result = {**raw, "oracle_type": "builtin", "oracle_label": str(plan.get("label") or ""),
                  "command": str(plan.get("label") or "oracle:builtin"),
                  "returncode": 0 if raw.get("ok") else 1}
    result["files_fingerprint"] = fingerprint
    visual_artifact_ids = _persist_visual_artifacts(
        conn, bus, scope_id, step_id, attempt_i, producer_session,
        result.get("visual") if isinstance(result.get("visual"), dict) else {}, sha,
    )
    record_error = ""
    try:
        art = _record(
            conn, bus, scope_id, step_id, attempt_i, producer_session, result, sha,
            visual_artifact_ids=visual_artifact_ids,
        )
        artifact_id = int(art.get("id") or 0)
    except Exception as exc:
        artifact_id = 0
        record_error = f"{type(exc).__name__}: {exc}"[:240]
        logger.warning(
            "failed to persist oracle evidence for %s#%s (attempt %s): %s",
            scope_id, step_id, attempt_i, record_error,
        )
    ok = bool(result.get("ok"))
    all_failures = list(result.get("failures") or [])
    all_checks = list(result.get("checks") or [])
    payload = {
        "ok": ok,
        "passed": ok,
        "oracle_type": result.get("oracle_type"),
        "oracle_label": result.get("oracle_label"),
        "command": result.get("command"),
        "returncode": int(result.get("returncode") or 0),
        "stdout_tail": str(result.get("stdout_tail") or ""),
        "stderr_tail": str(result.get("stderr_tail") or ""),
        "failures": all_failures[:8],
        "total_failures": len(all_failures),
        "failures_truncated": len(all_failures) > 8,
        "checks": all_checks[:24],
        "total_checks": len(all_checks),
        "checks_truncated": len(all_checks) > 24,
        "elapsed_ms": result.get("elapsed_ms"),
        "timed_out": bool(result.get("timed_out")),
        "degraded": bool(result.get("degraded")),
        "artifact_id": artifact_id,
        "tree_sha": sha,
        "attempt": attempt_i,
    }
    if result.get("visual"):
        payload["visual"] = _compact_visual_meta(result.get("visual"), visual_artifact_ids)
    if visual_artifact_ids:
        payload["visual_artifact_ids"] = visual_artifact_ids
    if not ok:
        payload["error_code"] = "verification_failed"
    if record_error:
        payload["record_error"] = record_error
    try:
        bus._publish_scope_event(conn, "verification.auto_run", scope_id=scope_id,
                                 payload={"step_id": step_id, "attempt": attempt_i, "ok": ok,
                                          "oracle_type": payload["oracle_type"],
                                          "returncode": payload["returncode"],
                                          "command": str(payload["command"] or "")[:200]})
    except Exception:
        pass
    return payload

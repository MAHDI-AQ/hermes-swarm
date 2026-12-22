"""Swarm bus submodule: verification."""
from __future__ import annotations

import contextlib, hashlib, json, os, re, sqlite3
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b

#: Wave 1.4 fallback oracles + DB glue, loaded lazily (see ``_oracle_mods``) so a
#: partial install or a loose test harness cannot stop the bus from importing.
_ORACLE_MODS: tuple[Any, ...] | None = None


def _load_oracle_files() -> tuple[Any, ...]:
    """Load the oracle modules straight from the sibling ``_oracles/`` dir."""
    import importlib.util
    import sys
    from pathlib import Path

    base = Path(__file__).resolve().parent.parent / "_oracles"
    out: list[Any] = []
    for stem in ("preflight", "builtins", "runner", "glue"):
        mod_name = f"swarm_oracles_{stem}"
        mod = sys.modules.get(mod_name)
        if mod is None:
            path = base / f"{stem}.py"
            if not path.is_file():
                return (None, None, None, None)
            spec = importlib.util.spec_from_file_location(mod_name, path)
            if spec is None or spec.loader is None:
                return (None, None, None, None)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            try:
                spec.loader.exec_module(mod)
            except Exception:
                sys.modules.pop(mod_name, None)
                return (None, None, None, None)
        out.append(mod)
    return (out[0], out[1], out[2], out[3])


def _oracle_mods() -> tuple[Any, ...]:
    """``(preflight, builtins, runner, glue)`` or ``(None, None, None, None)``; cached."""
    global _ORACLE_MODS
    if _ORACLE_MODS is not None:
        return _ORACLE_MODS
    mods: tuple[Any, ...] = (None, None, None, None)
    parent = (__package__ or "").rpartition(".")[0]
    if parent:
        try:
            import importlib

            pkg = f"{parent}._oracles"
            mods = (
                importlib.import_module(f"{pkg}.preflight"),
                importlib.import_module(f"{pkg}.builtins"),
                importlib.import_module(f"{pkg}.runner"),
                importlib.import_module(f"{pkg}.glue"),
            )
        except Exception:
            mods = (None, None, None, None)
    if not all(mods):
        mods = _load_oracle_files()
    _ORACLE_MODS = mods
    return mods

_NON_WRITER_VERIF_ROLES = frozenset({
    "coordinator", "lead", "planner", "secretary", "researcher", "librarian",
    "briefer", "analyst", "strategist", "synthesizer", "verifier", "auditor",
    "breaker", "critic", "security",
})

_SKIPPED_STATUSES = frozenset({"skipped", "cancelled", "canceled"})


def _is_writer_profile(prof: Any) -> bool:
    """True when a role profile produces deliverables (not coordination or QA)."""
    return bool(
        prof is not None
        and prof.allow_write_by_default
        and not prof.can_judge
        and not _b._policies.is_coordinator_role(prof.name)
        and prof.name not in _NON_WRITER_VERIF_ROLES
    )


def _step_has_delta(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int = 0) -> bool:
    """True when a step produced a write delta artifact (i.e. it actually changed files)."""
    row = conn.execute(
        "SELECT 1 FROM artifacts WHERE scope_id=? AND step_id=? AND attempt>=? AND type='delta' LIMIT 1",
        (scope_id, int(step_id or 0), max(1, int(attempt or 1))),
    ).fetchone()
    return row is not None


def _collect_verification_tree_scopes(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    root = _b.scope_get(conn, scope_id)
    if root is None:
        return []
    scopes_out: list[dict[str, Any]] = [root]
    seen = {scope_id}
    for d in _b._scope_descendants_bottom_up(conn, scope_id):
        sid = str(d.get("scope_id") or "").strip()
        if sid and sid not in seen:
            seen.add(sid)
            scopes_out.append(d)
    if not str(root.get("parent_scope_id") or "").strip():
        r_id = str(root.get("root_swarm_id") or scope_id).strip()
        for r in conn.execute("SELECT * FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC", (r_id,)).fetchall():
            sid = str(r["scope_id"] or "").strip()
            if sid and sid not in seen:
                seen.add(sid)
                scopes_out.append(dict(r))
    return scopes_out


def _norm_model_family(raw_model: str) -> str:
    txt = str(raw_model or "").strip().lower()
    if not txt:
        return ""
    for fam in ("claude", "gemini", "gpt", "o1", "o3", "o4", "llama", "deepseek", "qwen", "mistral", "grok", "kimi", "glm"):
        if fam in txt:
            return "openai" if fam in ("o1", "o3", "o4") else fam
    if "/" in txt:
        txt = txt.split("/", 1)[1]
    return txt.split("-", 1)[0].split(":", 1)[0].strip()[:32]


def _judge_role_names() -> frozenset[str]:
    profs = getattr(_b._policies, "ROLE_PROFILES", {}) or {}
    names = {str(k).strip().lower() for k, p in profs.items() if getattr(p, "can_judge", False)}
    return frozenset(names or {"verifier", "auditor", "breaker", "critic", "security"})


def scope_verification_summary(conn: sqlite3.Connection, scope_id: str, *, include_descendants: bool = True) -> dict[str, Any]:
    """Summarize deliverable writer steps, passed independent judge steps, and judge-backed converged reviews across scope tree."""
    empty = {
        "has_writer_steps": False,
        "has_judge_pass": False,
        "has_converged_review": False,
        "writer_steps": [],
        "skipped_writer_steps": [],
        "judge_pass_steps": [],
        "converged_review_ids": [],
        "same_model_family_warnings": [],
    }
    if not scope_id:
        return empty
    if include_descendants:
        tree_scopes = _collect_verification_tree_scopes(conn, scope_id)
    else:
        sc_only = _b.scope_get(conn, scope_id)
        tree_scopes = [sc_only] if sc_only is not None else []
    if not tree_scopes:
        return empty
    target_scope_ids = [str(s["scope_id"]) for s in tree_scopes]
    ph = ",".join("?" * len(target_scope_ids))

    alias_cache: dict[str, set[str]] = {}
    def _aliases(sess: str) -> set[str]:
        clean = str(sess or "").strip()
        if not clean:
            return set()
        cached = alias_cache.get(clean)
        if cached is not None:
            return cached
        acc = {clean}
        for tid in target_scope_ids:
            acc.update(_b._review_viewer_aliases(conn, tid, clean))
        alias_cache[clean] = acc
        return acc

    def _find_member(sid_hint: str, sess: str) -> dict[str, Any] | None:
        clean = str(sess or "").strip()
        if not clean:
            return None
        ordered = [sid_hint, *(tid for tid in target_scope_ids if tid != sid_hint)] if sid_hint else target_scope_ids
        for tid in ordered:
            m = _b.member_row(conn, tid, clean)
            if m is not None:
                return m
        return None

    owner_aliases: set[str] = set()
    root_swarm_id = str(tree_scopes[0].get("root_swarm_id") or scope_id).strip()
    root_sc = _b.scope_get(conn, root_swarm_id) if root_swarm_id else None
    for sc in (*tree_scopes, *( [root_sc] if root_sc is not None else [] )):
        own = str(sc.get("owner_session") or "").strip()
        if own:
            owner_aliases.update(_aliases(own))

    steps = [dict(r) for r in conn.execute(f"SELECT * FROM steps WHERE scope_id IN ({ph}) ORDER BY step_id ASC", tuple(target_scope_ids)).fetchall()]

    writer_steps: list[str] = []
    skipped_writer_steps: list[str] = []
    judge_pass_steps: list[str] = []
    same_family_warnings: list[dict[str, Any]] = []
    for st in steps:
        status = str(st.get("status") or "pending").strip().lower()
        pkt = _b._parse_meta(st.get("work_packet_json"))
        st_scope = str(st.get("scope_id") or scope_id)
        sid_i = int(st["step_id"])
        st_name = str(st.get("name") or st.get("lane_key") or f"step-{sid_i}")
        role_raw = str(st.get("role_profile") or "coder").strip().lower()
        prof = _b._policies.resolve_role_profile(role_raw)
        attempt_i = max(1, int(st.get("attempt") or 1))
        if prof.can_judge:
            # A judge's verdict about its own QA step verifies no writer work. The close gates
            # only credit a PASS recorded *on a writer step* by an independent judge, or a
            # converged review with a different judge (below).
            continue
        if not _is_writer_profile(prof):
            continue
        is_skipped = bool(status in _SKIPPED_STATUSES or pkt.get("cancelled"))
        if is_skipped:
            # A skipped writer that actually produced a delta is unverified work: it stays in
            # the close gate until an independent judge records a PASS for that step.
            if not _step_has_delta(conn, st_scope, sid_i, attempt_i):
                continue
            skipped_writer_steps.append(st_name)
        writer_steps.append(st_name)
        lv = _step_independent_verdict(conn, st_scope, st)
        if lv is not None and lv[0] == "PASS":
            judge_pass_steps.append(f"{st_name}:verdict")
            if lv[2].get("same_model_family"):
                fam = str(lv[2].get("judge_model_family") or lv[2].get("author_model_family") or "")
                same_family_warnings.append({
                    "scope_id": st_scope,
                    "step_id": sid_i,
                    "step_name": st_name,
                    "judge_session": lv[1],
                    "model_family": fam,
                })

    rev_rows = conn.execute(
        f"SELECT id, scope_id, state, round, author_session, votes_json FROM reviews WHERE scope_id IN ({ph}) ORDER BY id ASC",
        tuple(target_scope_ids),
    ).fetchall()
    converged_ids: list[int] = []
    for r in rev_rows:
        if str(r["state"] or "").strip().lower() != "converged":
            continue
        rev_sid = str(r["scope_id"] or scope_id)
        rev_round = int(r["round"] or 1)
        rev_author = str(r["author_session"] or "").strip()
        author_aliases = _aliases(rev_author) if rev_author else set()
        votes = _b._decode_json_val(r["votes_json"])
        if not isinstance(votes, list):
            continue
        has_judge_approval = False
        for v in votes:
            if not isinstance(v, dict):
                continue
            if str(v.get("decision") or "").strip().lower() != "approve":
                continue
            if int(v.get("round") or rev_round) != rev_round:
                continue
            vsess = str(v.get("reviewer_session") or "").strip()
            if not vsess:
                continue
            v_aliases = _aliases(vsess)
            if (v_aliases & author_aliases) or (v_aliases & owner_aliases):
                continue
            jm = _find_member(rev_sid, vsess)
            if jm is None:
                continue
            j_prof = _b._policies.resolve_role_profile(str(jm.get("role_profile") or ""))
            if j_prof.can_judge:
                has_judge_approval = True
                break
        if has_judge_approval:
            converged_ids.append(int(r["id"]))

    return {
        "has_writer_steps": bool(writer_steps),
        "has_judge_pass": bool(judge_pass_steps),
        "has_converged_review": bool(converged_ids),
        "writer_steps": writer_steps,
        "skipped_writer_steps": skipped_writer_steps,
        "judge_pass_steps": judge_pass_steps,
        "converged_review_ids": converged_ids,
        "same_model_family_warnings": same_family_warnings,
    }

def evidence_record(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                    session_id: str, command: str, returncode: int, git_tree_sha: str = "") -> dict[str, Any]:
    sid_int = int(step_id or 0)
    if sid_int == 0 and not (session_id or "").strip():
        raise ValueError("session_id is required when step_id == 0")
    m = _b.member_row(conn, scope_id, session_id) if session_id else None
    canon = str(m["child_session"]) if m else session_id
    slug = "evidence:" + hashlib.sha1((command or "").encode("utf-8")).hexdigest()[:8]
    return _b.artifact_add(conn, scope_id, canon, slug, type_value="evidence", body=f"$ {command}\nexit={int(returncode)}"[:_b.MAX_ARTIFACT_BODY],
                        meta={"command": command, "returncode": int(returncode), "valid": True},
                        step_id=sid_int, attempt=max(1, int(attempt or 1)), git_tree_sha=(git_tree_sha or "").strip())

# ---------------------------------------------------------------------------
# Wave 1.4: self-driving verification (auto-oracles, in-submit execution)
# ---------------------------------------------------------------------------
#: Key under which the preflight manifest lives inside ``oracle_manifest_json``.
ORACLE_MANIFEST_KEY = "toolchain"

#: Per-attempt ceiling for automatic oracle runs (see ``_oracles/glue.py``).
ORACLE_AUTO_RUN_CAP = 6


def _oracle_glue() -> Any:
    """The DB-facing oracle glue module, or ``None`` when the package is missing."""
    mods = _oracle_mods()
    return mods[3] if len(mods) > 3 else None


def scope_oracle_manifest(conn: sqlite3.Connection, scope_id: str, *, project_root: str = "",
                          force: bool = False, ttl_s: float = 900.0) -> dict[str, Any]:
    """Return the scope's toolchain manifest, running the 200 ms preflight on first touch.

    The persistence half of the Wave 1.4 preflight: call it with ``project_root``
    at scope open (``_tools/scope.py``) or let the first submit do it. Fresh
    entries are reused, so repeated calls are one row read and never re-probe.
    """
    glue = _oracle_glue()
    if glue is None:
        return {}
    try:
        return glue.scope_manifest(conn, _b, scope_id, project_root=project_root, force=force, ttl_s=ttl_s)
    except Exception:
        return {}


def oracle_manifest_commands(conn: sqlite3.Connection, scope_id: str, *, project_root: str = "") -> list[str]:
    """Exact runnable commands the preflight found for this scope's repo."""
    glue = _oracle_glue()
    if glue is None:
        return []
    try:
        return glue.manifest_commands(conn, _b, scope_id, project_root=project_root)
    except Exception:
        return []


def oracle_packet_lines(conn: sqlite3.Connection, scope_id: str, *, limit: int = 8,
                        project_root: str = "") -> list[str]:
    """Prompt lines a packet builder renders: the exact checks that exist here.

    An empty list means the repo has no detectable runner, in which case the
    built-in by-extension oracle covers the touched files at submit time.
    """
    glue = _oracle_glue()
    if glue is None:
        return []
    try:
        return glue.packet_lines(conn, _b, scope_id, limit=limit, project_root=project_root)
    except Exception:
        return []


def step_evidence_plan(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any], *,
                       files_changed: list[str] | None = None, cwd: str = "",
                       root: str = "") -> dict[str, Any]:
    """Decide how this step proves itself: its ``evidence_cmd`` or a built-in oracle.

    Order: ``steps.evidence_cmd`` -> ``work_packet.acceptance_cmd`` -> built-in
    oracle chosen by the extensions the step touched. ``oracle_type='none'`` means
    neither exists, and the caller keeps the old actionable bounce.
    """
    empty = {"oracle_type": "none", "command": "", "source": "", "label": "", "kinds": [], "paths": {}}
    glue = _oracle_glue()
    if glue is None:
        return empty
    try:
        return glue.step_plan(conn, _b, scope_id, step, files_changed=files_changed, cwd=cwd, root=root)
    except Exception:
        return empty


def run_step_evidence(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any], *,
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
    glue = _oracle_glue()
    if glue is None:
        return {"ok": False, "error_code": "verification_error", "error": "oracle glue unavailable",
                "command": "", "returncode": -1, "stderr_tail": "", "tree_sha": str(tree_sha or "")}
    try:
        return glue.run_evidence(conn, _b, scope_id, step, cwd=cwd, producer_session=producer_session,
                                 attempt=attempt, tree_sha=tree_sha, files_changed=files_changed,
                                 root=root, timeout_s=timeout_s)
    except Exception as exc:
        return {"ok": False, "error_code": "verification_error", "error": f"oracle execution failed: {exc}",
                "command": "", "returncode": -1, "stderr_tail": "", "tree_sha": str(tree_sha or "")}


_TRANSIENT_EVIDENCE_SEGMENTS = frozenset({"tmp", "temp", "scratch", "__pycache__", ".pytest_cache"})
_TRANSIENT_BASENAME_PREFIXES = ("probe-", "probe_", "tmp-", "tmp_")


def _is_transient_evidence_path(raw: str) -> bool:
    """True when an invalidation tag/path points strictly at transient temp/scratch probe files."""
    s = str(raw or "").strip()
    if not s:
        return False
    if s.lower().startswith("file:"):
        s = s[5:].strip()
    if not s:
        return False
    norm = s.replace("\\", "/")
    # Never treat a real 40-hex git tree SHA as transient.
    if len(norm) == 40 and all(ch in "0123456789abcdefABCDEF" for ch in norm):
        return False
    parts = [p.lower() for p in norm.split("/") if p and p != "."]
    if not parts:
        return False
    base = parts[-1]
    if base.startswith(_TRANSIENT_BASENAME_PREFIXES):
        return True
    if any(seg in _TRANSIENT_EVIDENCE_SEGMENTS for seg in parts[:-1]):
        return True
    if len(parts) == 1 and base in _TRANSIENT_EVIDENCE_SEGMENTS:
        return True
    return False


def evidence_invalidate(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                        new_tree_sha: str = "", *, force: bool = False, session_id: str = "",
                        producer_session: str = "", invalidating_file: str = "",
                        invalidated_by: str = "") -> int:
    """Invalidate prior attempt evidence when files are mutated after a test run; step_id==0 requires producer match.

    Transient temp/scratch probe files (``probe-*``, ``/tmp/``, ``scratch/``) never invalidate
    valid project-tree evidence.
    """
    sid_int = int(step_id or 0)
    prod = (producer_session or session_id or "").strip()
    if sid_int == 0 and not prod:
        return 0
    inv_hint = str(invalidating_file or invalidated_by or "").strip()
    if inv_hint and _is_transient_evidence_path(inv_hint):
        return 0
    if new_tree_sha and _is_transient_evidence_path(new_tree_sha):
        return 0
    def _op() -> int:
        sql = "SELECT id, git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence'"
        params: list[Any] = [scope_id, sid_int, max(1, int(attempt or 1))]
        if prod:
            m = _b.member_row(conn, scope_id, prod)
            canon = str(m["child_session"]) if m else prod
            sql += " AND producer_session IN (?, ?)"
            params.extend([canon, prod])
        rows = conn.execute(sql, params).fetchall()
        now, count = _b._now(), 0
        for r in rows:
            if not force and new_tree_sha and (r["git_tree_sha"] or "") == new_tree_sha:
                continue
            meta = _b._parse_meta(r["meta_json"])
            if meta.get("valid") is False:
                continue
            meta.update({"valid": False, "stale": True, "invalidated_by_tree": new_tree_sha, "invalidated_ts": now})
            conn.execute("UPDATE artifacts SET meta_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), int(r["id"])))
            count += 1
        return count
    return int(_b._run_immediate(conn, _op))

# ── VER-08: structured failure retries (numbered checks + falsifier at the top) ──


def _retry_check_text(item: Any) -> str:
    """One-line text for a failed check (dicts become ``"<name>: <detail>"``)."""
    if isinstance(item, dict):
        name = str(
            item.get("check") or item.get("name") or item.get("id") or item.get("command") or item.get("cmd") or ""
        ).strip()
        detail = str(
            item.get("detail")
            or item.get("reason")
            or item.get("error")
            or item.get("stderr_tail")
            or item.get("message")
            or item.get("status")
            or ""
        ).strip()
        text = f"{name}: {detail}" if name and detail else (name or detail)
    else:
        text = str(item or "")
    return " ".join(text.split())[:400]


def format_failed_checks(failed_checks: Any, *, limit: int = 12) -> str:
    """A numbered checklist (``1. …`` / ``2. …``) of failed checks; ``""`` when empty.

    ``verdict_data.failed_checks`` may be a list of strings, of dicts (``check``/``detail``)
    or a single string; anything empty is dropped so a wake never opens with "1. " and no text.
    """
    items = failed_checks if isinstance(failed_checks, (list, tuple)) else ([failed_checks] if failed_checks else [])
    lines: list[str] = []
    for item in items:
        text = _retry_check_text(item)
        if not text:
            continue
        lines.append(f"{len(lines) + 1}. {text}")
        if len(lines) >= max(1, int(limit or 12)):
            break
    return "\n".join(lines)


def _checks_marked_failed(items: Any) -> list[Any]:
    """Drop entries a judge already marked as passing (``verdict_data.checks`` is mixed)."""
    seq = items if isinstance(items, (list, tuple)) else ([items] if items else [])
    out: list[Any] = []
    for item in seq:
        if isinstance(item, dict):
            status = str(item.get("status") or item.get("result") or item.get("outcome") or "").strip().lower()
            if item.get("ok") is True or item.get("passed") is True or status in ("pass", "passed", "ok", "success"):
                continue
        out.append(item)
    return out


def format_retry_directives(
    *,
    failed_checks: Any = None,
    falsifier: str = "",
    summary: str = "",
    feedback: str = "",
) -> str:
    """The retry brief placed at the TOP of a coder wake: numbered failures, then the falsifier.

    Returns ``""`` when the judge supplied no structured failure, so an unstructured retry
    keeps its legacy one-line ``failure_delta`` instead of an empty scaffold.
    """
    checks_txt = format_failed_checks(failed_checks)
    fals_txt = " ".join(str(falsifier or "").split())[:800]
    if not checks_txt and not fals_txt:
        return ""
    parts: list[str] = []
    if checks_txt:
        parts.append("Failed checks (fix every one):\n" + checks_txt)
    if fals_txt:
        parts.append("Falsifier to disprove:\n" + fals_txt)
    tail = " ".join(str(summary or feedback or "").split())[:1200]
    if tail:
        parts.append("Judge's note: " + tail)
    return "\n\n".join(parts)


def verdict_record(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                   judge_session: str, verdict: str, body: str = "", evidence_refs: list[str] | None = None, *,
                   standalone: bool = False, verdict_data: dict[str, Any] | None = None,
                   post_message: bool = True, coalesced_targets: list[int] | None = None,
                   git_tree_sha: str = "", content_sha256: str = "", snapshot_digest: str = "") -> dict[str, Any]:
    """Record PASS/FAIL verdict; allows dynamic can_judge roles while enforcing anti-self-judge and surfacing model-family parity.

    A FAIL that carries structured ``verdict_data`` (``failed_checks`` / ``falsifier``) is
    stored with the numbered checklist and the falsifier at the TOP of the artifact body, so
    the retry wake the outer loop builds from that body leads with what to fix instead of a
    prose paragraph (VER-08).
    """
    word = str(verdict or "").strip().upper()
    if word not in ("PASS", "FAIL") or not judge_session:
        raise ValueError("verdict (PASS|FAIL) and judge_session are required")
    vdata = dict(verdict_data) if isinstance(verdict_data, dict) else {}
    def _op() -> dict[str, Any]:
        scope, step = _b.scope_get(conn, scope_id), _b.step_get(conn, scope_id, step_id)
        if scope is None or step is None:
            raise ValueError(f"missing scope or step {step_id}")
        jm = _b.member_row(conn, scope_id, judge_session)
        canon = str(jm["child_session"]) if jm else judge_session
        judge_roles = sorted(_judge_role_names())
        step_role = str(step.get("role_profile") or "").lower()
        step_can_judge = bool(step_role in judge_roles or (step_role and _b._policies.resolve_role_profile(step_role).can_judge))
        root_id = str(scope.get("root_swarm_id") or scope_id).strip()
        alias_scopes = list(dict.fromkeys(x for x in (scope_id, root_id) if x))
        canon_aliases = _scope_alias_set(conn, alias_scopes, canon)
        owner = str(scope.get("owner_session") or "").strip()
        author = str(step.get("child_session") or "").strip()
        owner_aliases = _scope_alias_set(conn, alias_scopes, owner) if owner else set()
        author_aliases = _scope_alias_set(conn, alias_scopes, author) if author else set()
        is_self_verdict = bool(canon_aliases and author_aliases and (canon_aliases & author_aliases))
        if (canon_aliases & owner_aliases) or (is_self_verdict and not (standalone and step_can_judge)):
            raise ValueError("judge cannot be step author or scope owner_session")
        # A can_judge role may close its own QA step, but that PASS verifies no writer work:
        # it is recorded as a non-verifying self verdict that no close gate can credit.
        self_verdict = bool(is_self_verdict and step_can_judge)
        j_role = str(jm.get("role_profile") or "").lower() if jm else ""
        if j_role and j_role not in judge_roles and not _b._policies.resolve_role_profile(j_role).can_judge:
            raise ValueError(f"{j_role} cannot judge verdicts")
        jph = ",".join("?" * len(judge_roles))
        is_self_target = bool(canon_aliases and author_aliases and (canon_aliases & author_aliases))
        bad_delta = conn.execute(
            "SELECT 1 FROM artifacts a LEFT JOIN steps s ON a.scope_id=s.scope_id AND a.step_id=s.step_id"
            " WHERE a.scope_id=? AND a.producer_session IN (?, ?) AND a.type='delta'"
            " AND a.name NOT LIKE 'report:%'"
            " AND ((?=0 AND a.step_id=?) OR COALESCE(lower(s.role_profile), 'coder') NOT IN (" + jph + "))"
            " LIMIT 1",
            (scope_id, canon, judge_session, 1 if is_self_target else 0, int(step_id), *judge_roles),
        ).fetchone()
        if bad_delta is not None:
            raise ValueError("judge produced a write delta artifact in this scope")
        author_cs = str(step.get("child_session") or "").strip()
        am = _b.member_row(conn, scope_id, author_cs) if author_cs else None
        author_fam = _norm_model_family(str(step.get("author_model_family") or (am.get("model") if am else "") or ""))
        judge_fam = _norm_model_family(str((jm.get("model") if jm else "") or ""))
        same_fam = bool(author_fam and judge_fam and author_fam == judge_fam)
        att = max(1, int(attempt or step["attempt"] or 1))
        eff_body = str(body or word)
        fail_brief = ""
        if word == "PASS" and vdata:
            _ob_gate = obligation_falsification_gate(vdata)
            if not _ob_gate.get("ok", True):
                raise ValueError(
                    "PASS cannot stand with unresolved obligation falsifiers: "
                    + str(_ob_gate.get("reason") or "; ".join(str(x) for x in (_ob_gate.get("falsifiers") or [])[:3]))
                )
        if word == "FAIL":
            fail_brief = format_retry_directives(
                failed_checks=vdata.get("failed_checks") or _checks_marked_failed(vdata.get("checks")),
                falsifier=str(vdata.get("falsifier") or ""),
                summary=str(body or vdata.get("summary") or ""),
            )
            if fail_brief:
                eff_body = fail_brief
        eff_tree_sha = str(git_tree_sha or "").strip()
        eff_content_sha = str(content_sha256 or snapshot_digest or "").strip().lower()
        eff_snap_digest = str(snapshot_digest or "").strip().lower()
        art_meta = {
            "verdict": word,
            "evidence_refs": list(evidence_refs or []),
            "same_model_family": same_fam,
            "author_model_family": author_fam,
            "judge_model_family": judge_fam,
            "self_verdict": self_verdict,
            "verifies": not self_verdict,
        }
        if eff_tree_sha:
            art_meta["git_tree_sha"] = eff_tree_sha
        if eff_content_sha:
            art_meta["content_sha256"] = eff_content_sha
        if eff_snap_digest:
            art_meta["snapshot_digest"] = eff_snap_digest
        if vdata:
            art_meta["verdict_data"] = vdata
        if coalesced_targets:
            art_meta["coalesced_targets"] = [int(t) for t in coalesced_targets]
        fail_checks = vdata.get("failed_checks")
        if isinstance(fail_checks, list) and fail_checks:
            art_meta["failed_checks"] = [_retry_check_text(x) for x in fail_checks[:12]]
        if vdata.get("falsifier"):
            art_meta["falsifier"] = " ".join(str(vdata["falsifier"]).split())[:800]
        raw_adv = vdata.get("advisories") or vdata.get("minor_nits") or vdata.get("observations")
        advisories: list[str] = []
        if isinstance(raw_adv, (list, tuple)):
            advisories = [" ".join(str(x).split())[:300] for x in raw_adv[:12] if str(x or "").strip()]
        elif isinstance(raw_adv, str) and raw_adv.strip():
            advisories = [" ".join(raw_adv.split())[:300]]
        if advisories:
            art_meta["advisories"] = advisories
        # Note: keep content_sha256/snapshot_digest inside meta_json (NOT artifacts.sha256)
        # so two distinct judges verifying the same snapshot never deduplicate into one row.
        art = _b.artifact_add(conn, scope_id, canon, "verdict", type_value="verdict", body=eff_body[:_b.MAX_ARTIFACT_BODY],
                           meta=art_meta, step_id=int(step_id), attempt=att, git_tree_sha=eff_tree_sha)
        msg_id_val, bseq_val = 0, 0
        if post_message:
            msg_ref = _b.post_msg(conn, scope_id, canon, _b._resolve_sender_name(conn, scope_id, canon, scope=scope, member=jm), "verdict",
                               f"{word}: {(body or '').strip()}"[:_b.MAX_BODY], verdict_of_step=int(step_id), verdict_of_attempt=att)
            msg_id_val, bseq_val = int(msg_ref), msg_ref.board_seq
        now = _b._now()
        if word == "PASS" and step["status"] in ("active", "waiting"):
            conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (now, scope_id, int(step_id)))
        elif word == "FAIL" and step["status"] in ("done", "waiting"):
            conn.execute("UPDATE steps SET status='failed', ended_ts=? WHERE scope_id=? AND step_id=?", (now, scope_id, int(step_id)))
        return {"ok": True, "scope_id": scope_id, "step_id": int(step_id), "attempt": att,
                "verdict": word, "judge_session": canon, "artifact_id": int(art["id"]),
                "message_id": msg_id_val, "board_seq": bseq_val,
                "same_model_family": same_fam, "author_model_family": author_fam, "judge_model_family": judge_fam,
                "self_verdict": self_verdict, "verifies": not self_verdict,
                **({"git_tree_sha": eff_tree_sha} if eff_tree_sha else {}),
                **({"content_sha256": eff_content_sha} if eff_content_sha else {}),
                **({"advisories": advisories} if advisories else {}),
                **({"retry_brief": fail_brief} if fail_brief else {})}
    return _b._run_immediate(conn, _op)

# ── VER-09: the needs_info loop (judge asks -> builder answers -> judge resumes) ──
#: Meta ``kind`` stamped on the note artifact that represents an open question.
NEEDS_INFO_KIND = "needs_info"
#: Artifact name prefix; the artifact type stays ``note`` because the store's
#: ``ARTIFACT_TYPES`` allowlist is a schema contract, while ``kind`` carries the meaning.
NEEDS_INFO_PREFIX = "needs_info:"


def _needs_info_state_of(meta: dict[str, Any]) -> str:
    return str(meta.get("state") or "open").strip().lower()


def needs_info_pending(conn: sqlite3.Connection, scope_id: str, step_id: int) -> dict[str, Any] | None:
    """The newest OPEN needs_info artifact for *(scope, step)*, or ``None``.

    This is what makes the loop a loop: the builder's next submit sees the open question and
    the judge is woken with the answer instead of the question being lost in chat.
    """
    if not scope_id or int(step_id or 0) <= 0:
        return None
    rows = conn.execute(
        "SELECT id, name, body, meta_json, attempt, producer_session FROM artifacts"
        " WHERE scope_id=? AND step_id=? AND type='note' AND name LIKE ?"
        " ORDER BY id DESC LIMIT 8",
        (scope_id, int(step_id), NEEDS_INFO_PREFIX + "%"),
    ).fetchall()
    for r in rows:
        meta = _b._parse_meta(r["meta_json"])
        if str(meta.get("kind") or "") != NEEDS_INFO_KIND:
            continue
        if _needs_info_state_of(meta) != "open":
            continue
        return {
            "artifact_id": int(r["id"]),
            "step_id": int(step_id),
            "attempt": int(r["attempt"] or 1),
            "question": str(meta.get("question") or r["body"] or "").strip(),
            "judge_session": str(meta.get("judge_session") or r["producer_session"] or "").strip(),
            "builder_session": str(meta.get("builder_session") or "").strip(),
            "asked_ts": float(meta.get("asked_ts") or 0.0),
            "meta": meta,
        }
    return None


def needs_info_open(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    judge_session: str,
    question: str,
    *,
    attempt: int = 1,
    builder_session: str = "",
    builder_label: str = "",
    judge_label: str = "",
) -> dict[str, Any]:
    """Record a judge's ``needs_info`` question and post it to the builder as a priority steer.

    Returns the artifact id, the message/board refs and the resolved builder session so the
    tool layer can wake the builder. Idempotent per (step, attempt): asking twice reuses the
    open artifact and appends the new question instead of stacking duplicate loops.
    """
    q = " ".join(str(question or "").split())[:4000]
    if not scope_id or int(step_id or 0) <= 0 or not str(judge_session or "").strip() or not q:
        raise ValueError("scope_id, step_id, judge_session and question are required")

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id) or {}
        jm = _b.member_row(conn, scope_id, judge_session)
        judge_canon = str(jm["child_session"]) if jm else str(judge_session).strip()
        bm = _b.member_row(conn, scope_id, builder_session) if builder_session else None
        builder_canon = (str(bm["child_session"]) if bm else str(builder_session or "")).strip()
        b_label = (builder_label or (str(bm.get("role_name") or "") if bm else "")).strip()
        j_label = (judge_label or (str(jm.get("role_name") or "") if jm else "")).strip() or "judge"
        att = max(1, int(attempt or 1))
        now = _b._now()
        pending = needs_info_pending(conn, scope_id, step_id)
        art_id = int((pending or {}).get("artifact_id") or 0)
        created = art_id <= 0
        if not created:
            prev_meta = dict((pending or {}).get("meta") or {})
            prev_meta.update(
                {
                    "question": q,
                    "judge_session": judge_canon,
                    "builder_session": builder_canon or str(prev_meta.get("builder_session") or ""),
                    "asked_ts": now,
                    "asks": int(prev_meta.get("asks") or 1) + 1,
                }
            )
            conn.execute(
                "UPDATE artifacts SET body=?, meta_json=? WHERE id=?",
                (q[:_b.MAX_ARTIFACT_BODY], json.dumps(prev_meta, ensure_ascii=False), art_id),
            )
        else:
            meta = {
                "kind": NEEDS_INFO_KIND,
                "state": "open",
                "question": q,
                "judge_session": judge_canon,
                "judge_label": j_label,
                "builder_session": builder_canon,
                "builder_label": b_label,
                "asked_ts": now,
                "asks": 1,
            }
            art = _b.artifact_add(
                conn,
                scope_id,
                judge_canon,
                NEEDS_INFO_PREFIX + f"{int(step_id)}:{att}",
                type_value="note",
                body=q[:_b.MAX_ARTIFACT_BODY],
                meta=meta,
                step_id=int(step_id),
                attempt=att,
            )
            art_id = int(art["id"])
        body = (
            f"[NEEDS INFO] @{j_label} cannot verify step #{int(step_id)} yet: {q}"
            + (f"\n@{b_label}: answer this (hive_post to @{j_label} and re-submit) and verification resumes automatically." if b_label else "")
        )
        msg_ref = _b.post_msg(
            conn,
            scope_id,
            judge_canon,
            j_label,
            "steer",
            body[:_b.MAX_BODY],
            to_session=builder_canon or None,
            verdict_of_step=int(step_id),
            verdict_of_attempt=att,
            urgency="high",
        )
        msg_id, bseq = int(msg_ref), int(getattr(msg_ref, "board_seq", 0) or 0)
        return {
            "ok": True,
            "scope_id": scope_id,
            "step_id": int(step_id),
            "attempt": att,
            "artifact_id": art_id,
            "question": q,
            "judge_session": judge_canon,
            "judge_label": j_label,
            "builder_session": builder_canon,
            "builder_label": b_label,
            "message_id": int(msg_id or 0),
            "board_seq": int(bseq or 0),
            "created": created,
            "scope_owner": str(scope.get("owner_session") or ""),
        }

    return _b._run_immediate(conn, _op)


def needs_info_answer(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    answer: str = "",
    answerer_session: str = "",
    answerer_label: str = "",
) -> dict[str, Any]:
    """Record the builder's answer, hand it to the judge and mark the question answered."""
    if not scope_id or int(step_id or 0) <= 0:
        raise ValueError("scope_id and step_id are required")

    def _op() -> dict[str, Any]:
        pending = needs_info_pending(conn, scope_id, step_id)
        if pending is None:
            return {"ok": False, "answered": False, "reason": "no open needs_info for this step"}
        art_id = int(pending["artifact_id"])
        ans = " ".join(str(answer or "").split())[:4000]
        am = _b.member_row(conn, scope_id, answerer_session) if answerer_session else None
        asker_canon = str(am["child_session"]) if am else str(answerer_session or "").strip()
        a_label = (answerer_label or (str(am.get("role_name") or "") if am else "")).strip() or "builder"
        judge_sess = str(pending.get("judge_session") or "").strip()
        meta = dict(pending.get("meta") or {})
        meta.update(
            {
                "state": "answered",
                "answer": ans,
                "answered_by": asker_canon,
                "answered_ts": _b._now(),
            }
        )
        conn.execute(
            "UPDATE artifacts SET meta_json=? WHERE id=?",
            (json.dumps(meta, ensure_ascii=False), art_id),
        )
        msg_id, bseq = 0, 0
        if judge_sess:
            body = (
                f"[NEEDS INFO ANSWERED] @{a_label} answered step #{int(step_id)}: {ans or '(see the resubmitted work)'}\n"
                "Re-inspect the candidate tree and submit your verdict."
            )
            msg_ref = _b.post_msg(
                conn,
                scope_id,
                asker_canon or judge_sess,
                a_label,
                "steer",
                body[:_b.MAX_BODY],
                to_session=judge_sess,
                verdict_of_step=int(step_id),
                verdict_of_attempt=int(pending.get("attempt") or 1),
                urgency="high",
            )
            msg_id, bseq = int(msg_ref), int(getattr(msg_ref, "board_seq", 0) or 0)
        judge_step_id = 0
        if judge_sess:
            row = conn.execute(
                "SELECT step_id, status FROM steps WHERE scope_id=? AND child_session=? ORDER BY step_id DESC LIMIT 1",
                (scope_id, judge_sess),
            ).fetchone()
            if row is not None:
                judge_step_id = int(row["step_id"] or 0)
                if str(row["status"] or "").strip().lower() == "waiting":
                    conn.execute(
                        "UPDATE steps SET status='active' WHERE scope_id=? AND step_id=?",
                        (scope_id, judge_step_id),
                    )
        return {
            "ok": True,
            "answered": True,
            "scope_id": scope_id,
            "step_id": int(step_id),
            "artifact_id": art_id,
            "question": str(pending.get("question") or ""),
            "answer": ans,
            "judge_session": judge_sess,
            "judge_step_id": judge_step_id,
            "message_id": int(msg_id or 0),
            "board_seq": int(bseq or 0),
        }

    return _b._run_immediate(conn, _op)


def needs_info_close(conn: sqlite3.Connection, scope_id: str, step_id: int, *, verdict: str = "") -> int:
    """Mark answered needs_info artifacts closed once the judge finally voted."""
    if not scope_id or int(step_id or 0) <= 0:
        return 0
    rows = conn.execute(
        "SELECT id, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='note' AND name LIKE ?"
        " ORDER BY id DESC LIMIT 8",
        (scope_id, int(step_id), NEEDS_INFO_PREFIX + "%"),
    ).fetchall()
    closed = 0
    for r in rows:
        meta = _b._parse_meta(r["meta_json"])
        if str(meta.get("kind") or "") != NEEDS_INFO_KIND:
            continue
        state = _needs_info_state_of(meta)
        if state not in ("open", "answered"):
            continue
        meta.update({"state": "closed", "closed_ts": _b._now()})
        if verdict:
            meta["verdict"] = str(verdict).strip().upper()
        conn.execute("UPDATE artifacts SET meta_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), int(r["id"])))
        closed += 1
    return closed


def _has_valid_verdict(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any], attempt: int) -> bool:
    scope = _b.scope_get(conn, scope_id) or {}
    root_id = str(scope.get("root_swarm_id") or scope_id).strip()
    alias_scopes = list(dict.fromkeys(x for x in (scope_id, root_id) if x))
    owner = str(scope.get("owner_session") or "").strip()
    author = str(step.get("child_session") or "").strip()
    owner_aliases = _scope_alias_set(conn, alias_scopes, owner) if owner else set()
    author_aliases = _scope_alias_set(conn, alias_scopes, author) if author else set()
    for r in conn.execute(
        "SELECT producer_session, meta_json, body FROM artifacts WHERE scope_id=? AND step_id=? AND attempt>=? AND type='verdict' ORDER BY attempt DESC, version DESC, id DESC",
        (scope_id, int(step["step_id"]), attempt),
    ).fetchall():
        prod = str(r["producer_session"] or "").strip()
        if not prod:
            continue
        prod_aliases = _scope_alias_set(conn, alias_scopes, prod)
        # A PASS must come from an independent actor. The sole exception is a can_judge step
        # closing its own QA step: that verdict completes the QA lane but verifies no writer
        # work, and the scope gates ignore it (see ``_step_independent_verdict``).
        if prod_aliases & owner_aliases:
            continue
        step_can_judge = bool(_b._policies.resolve_role_profile(str(step.get("role_profile") or "")).can_judge)
        if prod_aliases & author_aliases and not step_can_judge:
            continue
        meta = _b._parse_meta(r["meta_json"])
        if meta.get("self_verdict") and not step_can_judge:
            continue
        v = str(meta.get("verdict") or "").upper()
        if not v and (r["body"] or "").strip().upper().startswith("PASS"):
            v = "PASS"
        return v == "PASS"
    return False

# ── VER-03: anti-gaming evidence classification (single source of truth) ─────
#
# Evidence is a trust boundary. A command that only reports a tool's version, prints
# its help, discovers tests without running them, does a dry run, or prints a constant
# proves nothing about the code under review, so it may never become PASS evidence.
# Both the post_tool recorder and ``gate_eval`` use the classifiers below; nothing
# else may re-implement them.

#: Shell verbs that never produce verification evidence on their own.
NON_EVIDENCE_SHELL_VERBS = frozenset(
    {
        "ls", "dir", "find", "wc", "head", "tail", "cat", "sed", "grep", "rg", "pwd", "echo", "date",
        "mkdir", "rm", "cp", "mv", "chmod", "chown", "netstat", "ps", "which", "where", "env", "cd",
        "pushd", "popd", "stat", "file", "du", "df", "tree", "type", "more", "less", "sort", "uniq",
        "basename", "dirname", "realpath", "readlink", "true", "false", "get-childitem", "gci",
        "get-content", "gc", "select-string", "sls", "measure-object", "select-object", "format-table",
        "out-string", "printf", "write-output", "write-host", "set", "export", "unset", "sleep",
    }
)

#: Flags that turn a command into a probe rather than a run.
NON_EVIDENCE_FLAGS = frozenset(
    {"--version", "-V", "--help", "-h", "--collect-only", "--co", "--dry-run", "--dryrun"}
)

#: Verbs whose ``-v`` means "print a version", never "be verbose about a real run".
_VERSION_FLAG_VERBS = frozenset(
    {
        "python", "python2", "python3", "py", "pip", "pip3", "node", "nodejs", "npm", "npx", "pnpm",
        "yarn", "bun", "git", "docker", "podman", "java", "javac", "go", "cargo", "rustc", "dotnet",
        "swift", "swiftc", "php", "perl", "ruby", "make", "cmake", "tsc", "deno", "zig",
    }
)

#: Verbs that can execute an inline program (``-c`` / ``-e`` / ``-p`` / ``--eval``).
_INLINE_VERBS = frozenset(
    {"python", "python2", "python3", "py", "node", "nodejs", "deno", "bun", "bash", "sh", "zsh", "pwsh", "powershell", "perl", "ruby", "php"}
)

_INLINE_FLAGS = ("--eval=", "--print=")
_INLINE_TAGS = frozenset({"-c", "-e", "-p", "--eval", "--print"})

#: Recognized test / build / typecheck / lint runners (VER-03).
VERIFICATION_RUNNER_VERBS = frozenset(
    {
        "pytest", "py.test", "tox", "nox", "unittest", "nosetests",
        "jest", "vitest", "mocha", "ava", "karma", "playwright", "cypress", "newman", "k6",
        "tsc", "eslint", "ruff", "flake8", "pylint", "mypy", "pyright", "pyre", "black", "isort",
        "prettier", "stylelint", "biome", "oxlint", "shellcheck", "hadolint", "yamllint",
        "markdownlint", "bandit", "safety", "pip-audit", "golangci-lint", "staticcheck",
        "govulncheck", "errcheck", "clippy",
        "ctest", "rspec", "phpunit", "phpstan", "psalm",
        "go", "cargo", "dotnet", "mvn", "mvnw", "gradle", "gradlew", "make", "cmake", "bazel",
        "bazelisk", "swift", "xcodebuild", "msbuild", "mix", "rake", "zig", "terraform",
        "ansible-lint", "npm", "npx", "pnpm", "yarn", "bun", "deno", "node", "python", "python2",
        "python3", "py", "poetry", "uv", "hatch", "pdm", "pipenv", "composer", "flutter", "dart",
    }
)

#: Sub-commands that make a multi-purpose tool a verification run.
_RUNNER_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "go": frozenset({"test", "build", "vet"}),
    "cargo": frozenset({"test", "build", "check", "clippy", "nextest", "bench", "doc"}),
    "dotnet": frozenset({"test", "build"}),
    "mvn": frozenset({"test", "verify", "build", "check", "compile", "package"}),
    "mvnw": frozenset({"test", "verify", "build", "check", "compile", "package"}),
    "gradle": frozenset({"test", "verify", "build", "check", "compile"}),
    "gradlew": frozenset({"test", "verify", "build", "check", "compile"}),
    "bazel": frozenset({"test", "build", "check"}),
    "bazelisk": frozenset({"test", "build", "check"}),
    "swift": frozenset({"test", "build"}),
    "xcodebuild": frozenset({"test", "build", "analyze"}),
    "msbuild": frozenset({"build", "test"}),
    "mix": frozenset({"test", "compile", "credo", "dialyzer"}),
    "rake": frozenset({"test", "spec"}),
    "zig": frozenset({"build", "test"}),
    "terraform": frozenset({"validate", "plan", "test"}),
    "flutter": frozenset({"test", "analyze", "build"}),
    "dart": frozenset({"test", "analyze", "compile"}),
    "deno": frozenset({"test", "check", "lint", "task"}),
    "karma": frozenset({"start", "run"}),
}

#: ``npm run <script>`` / ``yarn <script>`` style script names that count as a check.
_RUNNER_SCRIPTS = frozenset(
    {"test", "tests", "tst", "build", "lint", "typecheck", "type-check", "check", "verify",
     "test:unit", "test:ci", "test:all", "e2e", "coverage"}
)

#: Script names that are a real check only when invoked through ``run`` (``npm run ci``), never bare
#: (``npm ci`` just installs dependencies).
_RUN_ONLY_SCRIPTS = frozenset({"ci"})

#: ``python -m <module>`` / ``<runner> run <cmd>`` inner runners.
_WRAPPED_RUNNERS = frozenset(
    {"pytest", "unittest", "tox", "nox", "mypy", "ruff", "pyright", "compileall", "flake8", "pylint",
     "jest", "vitest", "tsc", "eslint", "mocha", "playwright", "cypress", "build", "make", "coverage"}
)

_TRIVIAL_PRINT_RE = re.compile(
    r"^(?:print|console\.(?:log|info|debug|warn|error)|process\.stdout\.write|sys\.stdout\.write|stdout\.write)\s*\(",
    re.IGNORECASE,
)
_NON_TRIVIAL_INLINE_RE = re.compile(
    r"\b(?:import|require|assert|def|class|await|yield|raise|open|subprocess|fetch|request|"
    r"read_text|readFileSync|writeFileSync|test|unittest|pytest|json\.loads?|os\.|sys\.)\b",
    re.IGNORECASE,
)
_SHELL_SEGMENT_SPLIT_RE = re.compile(r"&&|\|\||[;|&\n\r]")
_SHELL_TOKEN_RE = re.compile(r"""([^\s"']+)|"([^"]*)"|'([^']*)'""")
_CMD_PREFIX_VERBS = frozenset({"env", "sudo", "time", "command", "builtin", "nohup", "exec", "eval", "{", "(", "!", "then", "do"})

#: Segments that only position or configure the shell (``cd repo && pytest -q``,
#: ``set -o pipefail; pytest -q``) are skipped, not judged.
_NAVIGATION_VERBS = frozenset(
    {"cd", "pushd", "popd", "set-location", "push-location", "pop-location", "set", "export", "unset", "sleep"}
)


def _shell_segments(text: str) -> list[str]:
    return [seg.strip() for seg in _SHELL_SEGMENT_SPLIT_RE.split(str(text or "")) if seg.strip()]


def _shell_tokens(segment: str) -> list[str]:
    out: list[str] = []
    for m in _SHELL_TOKEN_RE.finditer(str(segment or "")):
        tok = m.group(1) or m.group(2) or m.group(3) or ""
        if tok:
            out.append(tok)
    return out


def _cmd_verb_and_args(tokens: list[str]) -> tuple[str, list[str]]:
    """Split a token list into ``(verb, args)``, skipping assignments and shell prefixes."""
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if not tok:
            idx += 1
            continue
        if tok in _CMD_PREFIX_VERBS or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok):
            idx += 1
            continue
        break
    if idx >= len(tokens):
        return "", []
    raw = tokens[idx].strip("\"'")
    verb = re.sub(r"\.(?:exe|cmd|bat)$", "", raw.replace("\\", "/").rsplit("/", 1)[-1].lower())
    return verb, tokens[idx + 1 :]


def _inline_payload(verb: str, args: list[str]) -> str | None:
    """Inline program text when *verb* runs one (``python -c ...``), else ``None``."""
    if verb not in _INLINE_VERBS:
        return None
    for i, tok in enumerate(args):
        cleaned = tok.strip("\"'")
        for pref in _INLINE_FLAGS:
            if cleaned.startswith(pref):
                return cleaned[len(pref) :]
        if cleaned in _INLINE_TAGS and i + 1 < len(args):
            return args[i + 1]
        if cleaned in _INLINE_TAGS:
            return ""
    return None


def _inline_payload_is_trivial(payload: str) -> bool:
    """True for a print/console.log-only inline program (no imports, assertions or I/O)."""
    text = str(payload or "").strip()
    if not text:
        return True
    if _NON_TRIVIAL_INLINE_RE.search(text):
        return False
    statements = [s.strip() for s in re.split(r"[;\n\r]", text) if s.strip()]
    return bool(statements) and all(_TRIVIAL_PRINT_RE.match(s) for s in statements)


_VERBOSE_SUBCOMMANDS = frozenset({"test", "pytest", "run", "build", "check", "bench", "verify"})


def _is_version_flag_probe(verb: str, raw_args: list[str]) -> bool:
    """True only when ``-v`` is used as a standalone/leading version probe (not verbose test output)."""
    if verb not in _VERSION_FLAG_VERBS:
        return False
    args = [a.strip("\"'") for a in raw_args if a.strip("\"'")]
    if "-v" not in args:
        return False
    if args == ["-v"]:
        return True
    first_sub_idx = next((i for i, a in enumerate(args) if not a.startswith("-")), -1)
    if first_sub_idx < 0:
        return True
    v_idx = args.index("-v")
    if v_idx < first_sub_idx:
        return args[first_sub_idx].lower() not in _VERBOSE_SUBCOMMANDS
    return False


def analyze_evidence_command(cmd: str) -> dict[str, Any]:
    """Symmetric single-pass segment analyzer for verification commands (VER-REDESIGN-04).

    Pure setup prefixes (``rm -rf tmp && node --test``, ``mkdir -p qa && npx playwright test``)
    never disqualify a later real test/build runner, while standalone shell/probe/version/trivial
    inline commands remain rejected with an explicit reason string.
    """
    text = str(cmd or "").strip()
    if not text:
        return {"ok": False, "is_runner": False, "non_evidence": True, "runner": "", "reason": "empty_command", "segments": []}
    segments = _shell_segments(text)
    if not segments:
        return {"ok": False, "is_runner": False, "non_evidence": True, "runner": "", "reason": "empty_segments", "segments": []}

    parsed: list[dict[str, Any]] = []
    for seg in segments:
        raw_toks = _shell_tokens(seg)
        toks = [t.strip("\"'") for t in raw_toks]
        verb, args = _cmd_verb_and_args(raw_toks)
        is_nav = verb in _NAVIGATION_VERBS or verb in ("cd", "pushd", "popd", "set-location", "export", "set", "unset")
        is_runner = bool(verb) and _verb_is_runner(verb, args)
        probe_flag = next((t for t in toks if t in NON_EVIDENCE_FLAGS), "")
        parsed.append({
            "seg": seg, "toks": toks, "verb": verb, "args": args,
            "is_nav": is_nav, "is_runner": is_runner, "probe_flag": probe_flag,
        })

    # Prefer the LAST recognized verification runner segment (handles `rm -rf ... && node --test`).
    runner_seg = next((p for p in reversed(parsed) if p["is_runner"]), None)
    if runner_seg is not None:
        if runner_seg["probe_flag"]:
            return {
                "ok": False, "is_runner": True, "non_evidence": True,
                "runner": runner_seg["verb"],
                "reason": f"probe_flag:{runner_seg['probe_flag']}",
                "segments": [p["verb"] for p in parsed if p["verb"]],
            }
        # Reject trivial inline payload on runner itself if applicable.
        payload = _inline_payload(runner_seg["verb"], runner_seg["args"])
        if payload is not None and _inline_payload_is_trivial(payload):
            return {
                "ok": False, "is_runner": True, "non_evidence": True,
                "runner": runner_seg["verb"],
                "reason": "trivial_inline_payload",
                "segments": [p["verb"] for p in parsed if p["verb"]],
            }
        # Reject version-flag probes on the runner itself (e.g. `node -v`, `python -v`)
        # while allowing verbose flags on real test runs (`python -m pytest -v`, `go test -v ./...`, `cargo test -v`).
        if _is_version_flag_probe(runner_seg["verb"], runner_seg["args"]):
            return {
                "ok": False, "is_runner": True, "non_evidence": True,
                "runner": runner_seg["verb"],
                "reason": "version_flag:-v",
                "segments": [p["verb"] for p in parsed if p["verb"]],
            }
        return {
            "ok": True, "is_runner": True, "non_evidence": False,
            "runner": runner_seg["verb"],
            "reason": "",
            "segments": [p["verb"] for p in parsed if p["verb"]],
        }

    # No recognized runner segment: inspect the last non-navigation segment (or first non-nav for probes).
    for p in parsed:
        if p["probe_flag"]:
            return {
                "ok": False, "is_runner": False, "non_evidence": True,
                "runner": "",
                "reason": f"probe_flag:{p['probe_flag']}",
                "segments": [x["verb"] for x in parsed if x["verb"]],
            }
    substantive = next((p for p in parsed if p["verb"] and not p["is_nav"]), None)
    if substantive is None:
        return {"ok": False, "is_runner": False, "non_evidence": True, "runner": "", "reason": "navigation_only", "segments": [x["verb"] for x in parsed if x["verb"]]}
    verb, args = substantive["verb"], substantive["args"]
    if verb in NON_EVIDENCE_SHELL_VERBS:
        return {"ok": False, "is_runner": False, "non_evidence": True, "runner": "", "reason": f"non_evidence_verb:{verb}", "segments": [x["verb"] for x in parsed if x["verb"]]}
    if verb == "git" and args:
        git_sub = args[0].strip("\"'").lower()
        if git_sub in (
            "status", "diff", "log", "show", "branch", "rev-parse", "config", "remote", "describe",
        ):
            return {"ok": False, "is_runner": False, "non_evidence": True, "runner": "", "reason": f"git_readonly:{git_sub}", "segments": [x["verb"] for x in parsed if x["verb"]]}
    if _is_version_flag_probe(verb, args):
        return {"ok": False, "is_runner": False, "non_evidence": True, "runner": "", "reason": "version_flag:-v", "segments": [x["verb"] for x in parsed if x["verb"]]}
    payload = _inline_payload(verb, args)
    if payload is not None and _inline_payload_is_trivial(payload):
        return {"ok": False, "is_runner": False, "non_evidence": True, "runner": "", "reason": "trivial_inline_payload", "segments": [x["verb"] for x in parsed if x["verb"]]}
    return {"ok": True, "is_runner": False, "non_evidence": False, "runner": verb, "reason": "unrecognized_runner", "segments": [x["verb"] for x in parsed if x["verb"]]}


def is_non_evidence_cmd(cmd: str) -> bool:
    """True when *cmd* can never be verification evidence (VER-03 / VER-REDESIGN-04)."""
    return bool(analyze_evidence_command(cmd)["non_evidence"])


def is_verification_runner_cmd(cmd: str) -> bool:
    """True when *cmd* invokes a recognized test/build/typecheck/lint runner (VER-03 / VER-REDESIGN-04)."""
    info = analyze_evidence_command(cmd)
    return bool(info["is_runner"] and not info["non_evidence"])


def _verb_is_runner(verb: str, raw_args: list[str]) -> bool:
    args = [a.strip("\"'") for a in raw_args]
    if verb not in VERIFICATION_RUNNER_VERBS:
        return False
    if verb in _RUNNER_SUBCOMMANDS:
        if verb == "deno" and args and args[0] == "task":
            return True
        sub = next((a for a in args if not a.startswith("-")), "")
        return sub.lower() in _RUNNER_SUBCOMMANDS[verb]
    if verb in ("npm", "pnpm", "yarn", "bun"):
        sub = next((a for a in args if not a.startswith("-")), "")
        low = sub.lower()
        if low in _RUNNER_SCRIPTS:
            return True
        if low == "run":
            rest = [a for a in args if a != sub and not a.startswith("-")]
            return bool(rest) and (rest[0].lower() in _RUNNER_SCRIPTS or rest[0].lower() in _RUN_ONLY_SCRIPTS)
        return False
    if verb == "npx":
        rest = [a for a in args if not a.startswith("-")]
        return bool(rest) and rest[0].lower() in _WRAPPED_RUNNERS
    if verb in ("poetry", "uv", "hatch", "pdm", "pipenv"):
        rest = [a for a in args if not a.startswith("-")]
        if not rest:
            return False
        if rest[0].lower() == "run":
            rest = rest[1:]
        return bool(rest) and rest[0].lower() in _WRAPPED_RUNNERS
    if verb == "composer":
        rest = [a for a in args if not a.startswith("-")]
        return bool(rest) and (rest[0].lower() in ("test", "run-script") or rest[0].lower() in _RUNNER_SCRIPTS)
    if verb == "cmake":
        return "--build" in args or (bool(args) and args[0].lower() in ("--build", "-b"))
    if verb == "make":
        return True
    if verb in ("python", "python2", "python3", "py"):
        if "-m" in args:
            idx = args.index("-m")
            return idx + 1 < len(args) and args[idx + 1].lower().split(".")[0] in _WRAPPED_RUNNERS
        payload = _inline_payload(verb, args)
        if payload is not None:
            # A real inline program (imports/assertions) executes; a bare print does not, and
            # ``is_non_evidence_cmd`` already rejects the trivial ones.
            return not _inline_payload_is_trivial(payload)
        return any(a.lower().endswith((".py", ".pyw")) for a in args)
    if verb in ("node", "nodejs"):
        if "--test" in args or "--test-only" in args:
            return True
        payload = _inline_payload(verb, args)
        if payload is not None:
            return not _inline_payload_is_trivial(payload)
        return any(a.lower().endswith((".js", ".mjs", ".cjs", ".ts")) for a in args)
    if verb == "black" or verb == "isort":
        return any(a in ("--check", "--diff", "--check-only") for a in args) or not args
    if verb == "prettier":
        return any(a in ("--check", "-c", "--list-different") for a in args)
    return True


def is_verification_evidence_cmd(cmd: str) -> bool:
    """A real verification run: a recognized runner that is not a probe (VER-03)."""
    return is_verification_runner_cmd(cmd) and not is_non_evidence_cmd(cmd)


_CD_PREFIX_RE = re.compile(r"^\s*(?:cd(?:\s+/d)?|pushd|Set-Location)\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))\s*(?:&&|\|\||;|$)", re.IGNORECASE)

_TAIL_PIPE_RE = re.compile(r"\s*\|\s*(?:tail|head|Select-Object)\b.*$", re.IGNORECASE)

_NODE_TEST_DIR_RE = re.compile(r"\b(node\s+--test)\s+(?:\./)?tests/?(?=\s|$)", re.IGNORECASE)

def _norm_cmd(text: Any) -> str:
    return " ".join(re.sub(r"""["'`]""", "", str(text or "")).split())

def _extract_cd_dir_and_clean(text: Any) -> tuple[str, str]:
    s = str(text or "").strip()
    cd_dir = ""
    while True:
        m = _CD_PREFIX_RE.match(s)
        if not m:
            break
        raw_d = next((g for g in m.groups() if g), "")
        if raw_d:
            cd_dir = raw_d.replace("\\", "/").rstrip("/")
        s = s[m.end():].strip()
    for _ in range(3):
        s2 = _TAIL_PIPE_RE.sub("", s).strip()
        s2 = re.sub(r"\s+2>&1\b", "", s2).strip()
        if s2 == s:
            break
        s = s2
    return cd_dir, _norm_cmd(s)

def _strip_cd_base(cmd_text: str, base_dir: str) -> str:
    norm = cmd_text.replace("\\", "/")
    if base_dir:
        pref = re.escape(base_dir.rstrip("/") + "/")
        norm = re.sub(rf"(^|\s)(?:\./)?{pref}", r"\1", norm, flags=re.IGNORECASE if os.name == "nt" else 0)
    return re.sub(r"(^|\s)\./", r"\1", norm)

def _has_unguarded_pipe(text: str) -> bool:
    """True when a tail/head sink can mask the exit status of its producer.

    ``pytest -q | tail`` returns ``tail``'s 0 even when pytest failed. Evidence is a
    trust boundary, so that pattern is not acceptable evidence unless the command
    explicitly enables ``pipefail``. A non-sink pipeline such as ``ls | wc -l`` is
    still allowed; the concern is the exit-status mask, not pipelines in general.
    """
    raw = str(text or "")
    if "pipefail" in raw.lower():
        return False
    return bool(re.search(r"\|\s*(?:tail|head|Select-Object)\b", raw, re.IGNORECASE))


def _cmd_satisfies(need_cmd: str, ran_cmd: str) -> bool:
    """Match expected acceptance_cmd against executed command, stripping cd/tail/head/2>&1 and resolving cd base paths."""
    need_raw = _norm_cmd(need_cmd)
    if not need_raw:
        return True
    ran_raw = _norm_cmd(ran_cmd)
    if not ran_raw:
        return False
    if _has_unguarded_pipe(ran_raw):
        return False
    if need_raw in ran_raw:
        return True
    need_dir, need = _extract_cd_dir_and_clean(need_cmd)
    ran_dir, ran = _extract_cd_dir_and_clean(ran_cmd)
    if not need:
        return True
    if need in ran:
        return True
    need_slash, ran_slash = need.replace("\\", "/"), ran.replace("\\", "/")
    if need_slash in ran_slash:
        return True
    if ran_dir or need_dir:
        base_dir = ran_dir or need_dir
        n_rel = _strip_cd_base(need_slash, base_dir)
        r_rel = _strip_cd_base(ran_slash, base_dir)
        cmp_n, cmp_r = (n_rel.lower(), r_rel.lower()) if os.name == "nt" else (n_rel, r_rel)
        if cmp_n in cmp_r:
            return True
    need_nt = _NODE_TEST_DIR_RE.sub(r"\1", need)
    return bool(need_nt != need and need_nt in ran)

def gate_eval(conn: sqlite3.Connection, scope_id: str, step_id: int, *, require_delta_evidence: bool = False,
              expected_tree_sha_override: str | None = None, attempt_override: int | None = None,
              status_override: str | None = None) -> dict[str, Any]:
    """Evaluate step gate allowing >= step.attempt evidence/verdicts while enforcing tree SHA and invalidation.

    ``require_delta_evidence`` opts into the strict close-time rule: a step that produced a delta (wrote files)
    must carry valid exit=0 evidence for its attempt even when it declares no acceptance command. Legacy
    callers (digest/refinery/submit response) keep the historical lenient default; ``step_qa_gate`` opts in.
    """
    step = _b.step_get(conn, scope_id, step_id)
    if step is None:
        return {"ok": False, "step_id": int(step_id), "reason": "step not found"}
    attempt = max(1, int(attempt_override if attempt_override is not None else (step["attempt"] or 1)))
    eff_status = str(status_override if status_override is not None else step["status"])
    if eff_status in ("skipped", "failed", "blocked"):
        return {"ok": eff_status == "skipped", "step_id": int(step_id), "attempt": attempt, "reason": eff_status}
    delta = conn.execute(
        "SELECT git_tree_sha FROM artifacts WHERE scope_id=? AND step_id=? AND attempt>=? AND type='delta'"
        " ORDER BY attempt DESC, version DESC, id DESC LIMIT 1",
        (scope_id, int(step_id), attempt),
    ).fetchone()
    expected_sha = (
        str(expected_tree_sha_override).strip()
        if expected_tree_sha_override is not None
        else ((delta["git_tree_sha"] if delta else "") or "")
    )
    delta_present = delta is not None
    ev_rows = conn.execute(
        "SELECT attempt, producer_session, name, git_tree_sha, meta_json FROM artifacts"
        " WHERE scope_id=? AND step_id=? AND attempt>=? AND type='evidence'"
        " ORDER BY attempt DESC, version DESC, id DESC",
        (scope_id, int(step_id), attempt),
    ).fetchall()
    need_raw, evidence_ok, ev_reason = (step.get("evidence_cmd") or "").strip(), True, ""
    step_prof = _b._policies.resolve_role_profile(str(step.get("role_profile") or ""))
    is_ro_judge = bool(getattr(step_prof, "can_judge", False)) and (not step_prof.allow_write_by_default)
    is_ro_no_cmd = (not step_prof.allow_write_by_default) and (not need_raw)
    # A read-only judge (verifier/critic/breaker) proves completion by recording an independent
    # verdict artifact against the precomputed bundle/probes; never require it to replay the
    # builder's exact evidence_cmd word-for-word at close time.
    judge_has_verdict = False
    if is_ro_judge:
        j_sess = str(step.get("child_session") or "").strip()
        if j_sess:
            v_hit = conn.execute(
                "SELECT 1 FROM artifacts WHERE scope_id=? AND type='verdict' AND producer_session=? LIMIT 1",
                (scope_id, j_sess),
            ).fetchone()
            judge_has_verdict = v_hit is not None
    # VER-03 anti-gaming: an undeclared acceptance command on a writer step cannot be proven by a
    # probe. Whenever the step actually recorded evidence, at least one row must be a recognized
    # test/build/typecheck/lint runner (or a passing auto-oracle artifact from ``_oracles/glue.py``);
    # version/help/collect-only/dry-run probes and trivial inline prints never count. Steps with no
    # evidence rows keep the historical lenient default here and are still caught by the close-time
    # ``require_delta_evidence`` rule, so digests never regress to "no evidence at all is fine".
    runner_required = bool(not need_raw and _is_writer_profile(step_prof) and ev_rows)
    # Opt-in fail-closed rule (close gate): a step that produced a delta wrote files, so it always needs
    # exit=0 evidence even when it declares no acceptance command and no evidence rows were recorded yet.
    delta_needs_evidence = bool(delta_present and require_delta_evidence and not is_ro_no_cmd and not judge_has_verdict)
    observed_commands: list[dict[str, Any]] = []
    rejected_reasons: list[str] = []
    if (not judge_has_verdict) and (need_raw or runner_required or delta_needs_evidence or (ev_rows and not is_ro_no_cmd)):
        evidence_ok = False
        latest_by_cmd: dict[tuple[str, str], sqlite3.Row] = {}
        for r in ev_rows:
            key = (str(r["producer_session"] or ""), str(r["name"] or ""))
            if key not in latest_by_cmd:
                latest_by_cmd[key] = r
        for r in latest_by_cmd.values():
            meta = _b._parse_meta(r["meta_json"])
            cmd_s = str(meta.get("command") or "").strip()
            rc_i = int(meta.get("returncode", -1))
            row_sha = str(r["git_tree_sha"] or "").strip()
            is_stale = bool(meta.get("stale")) or meta.get("valid") is False
            rej_why = ""
            if is_stale:
                rej_why = "stale_after_edit"
            elif rc_i != 0:
                rej_why = f"rc={rc_i}"
            elif need_raw and not _cmd_satisfies(need_raw, cmd_s):
                rej_why = "command_mismatch"
            elif expected_sha and row_sha != expected_sha:
                rej_why = f"tree_mismatch({row_sha[:8] or 'none'}!={expected_sha[:8]})"
            elif runner_required and not meta.get("auto_run") and not is_verification_evidence_cmd(cmd_s):
                rej_why = "not_recognized_runner"
            if rej_why:
                if len(observed_commands) < 6:
                    observed_commands.append({
                        "command": cmd_s[:180],
                        "rc": rc_i,
                        "stale": is_stale,
                        "reason": rej_why,
                    })
                    rejected_reasons.append(f"{cmd_s[:80] or '(unnamed)'} ({rej_why})")
                continue
            evidence_ok = True
            break
        if not evidence_ok:
            ev_reason = f"missing valid exit=0 evidence for attempt {attempt}" + (f" matching tree {expected_sha[:8]}" if expected_sha else "")
            if runner_required and ev_rows:
                ev_reason += (
                    " — no recognized test/build/typecheck/lint runner or passing oracle artifact covers this tree"
                )
            if rejected_reasons:
                ev_reason += f" (observed: {'; '.join(rejected_reasons[:3])})"
    verdict_ok = _has_valid_verdict(conn, scope_id, step, attempt) if int(step["requires_verdict"] or 0) else True
    verdict_reason = "" if verdict_ok else f"missing PASS verdict for attempt {attempt}"
    reasons = [x for x in (ev_reason, verdict_reason) if x]
    out_gate: dict[str, Any] = {
        "ok": evidence_ok and verdict_ok,
        "step_id": int(step_id),
        "attempt": attempt,
        "status": step["status"],
        "evidence_ok": evidence_ok,
        "verdict_ok": verdict_ok,
        "expected_tree_sha": expected_sha,
        "delta_present": delta_present,
        "evidence_required": bool(need_raw or runner_required or delta_needs_evidence or (ev_rows and not is_ro_no_cmd)),
        "evidence_declared": bool(need_raw or runner_required or (ev_rows and not is_ro_no_cmd)),
        "runner_evidence_required": runner_required,
        "reason": "; ".join(reasons) if reasons else "verified",
    }
    if not evidence_ok and observed_commands:
        out_gate["observed_commands"] = observed_commands
        out_gate["rejected_reasons"] = rejected_reasons
    return out_gate


def _scope_alias_set(conn: sqlite3.Connection, scope_ids: list[str], session_id: str) -> set[str]:
    """Resolve a (possibly tip/child) session into the set of ids it answers to inside scope_ids."""
    clean = str(session_id or "").strip()
    if not clean:
        return set()
    acc = {clean}
    for sid in scope_ids:
        try:
            acc.update(_b._review_viewer_aliases(conn, sid, clean))
        except Exception:
            continue
    return acc


def _independent_judge_verdicts(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any], attempt: int = 0) -> list[dict[str, Any]]:
    """Newest verdict per independent judge for one (scope, step[, attempt]).

    Independent means: not the step author and not the scope owner, holding a ``can_judge``
    role, and not a ``self_verdict``. The list is ordered newest first and holds at most one
    row per judge — the judge's *latest* word is what counts, so a judge that PASSed and then
    found a defect already FAILed. This is the single source of truth for both the
    single-judge gate (:func:`_step_independent_verdict`) and the dual-judge quorum
    (:func:`step_verification_requirement`).
    """
    scope = _b.scope_get(conn, scope_id) or {}
    root_id = str(scope.get("root_swarm_id") or scope_id).strip()
    alias_scopes = list(dict.fromkeys(x for x in (scope_id, root_id) if x))
    owner = str(scope.get("owner_session") or "").strip()
    owner_aliases = _scope_alias_set(conn, alias_scopes, owner) if owner else set()
    author = str(step.get("child_session") or "").strip()
    author_aliases = _scope_alias_set(conn, alias_scopes, author) if author else set()
    step_id_int = int(step.get("step_id") or 0)
    att_floor = max(0, int(attempt or 0))
    direct_rows = conn.execute(
        "SELECT id, step_id, producer_session, meta_json, body, attempt, git_tree_sha, created_ts FROM artifacts"
        " WHERE scope_id=? AND step_id=? AND type='verdict'"
        + (" AND attempt>=?" if att_floor > 0 else "")
        + " ORDER BY attempt DESC, version DESC, id DESC",
        (scope_id, step_id_int, att_floor) if att_floor > 0 else (scope_id, step_id_int),
    ).fetchall()
    # v0.36.1 (Bug #5A): also credit an independent non-self verdict recorded on another step
    # whose git_tree_sha OR content_sha256/snapshot_digest matches this step's latest delta digest,
    # with verdict.created_ts >= delta.created_ts (and ordered newest-first so any later FAIL wins).
    matched_rows: list[Any] = []
    if step_id_int > 0:
        d_sql = (
            "SELECT git_tree_sha, meta_json, created_ts FROM artifacts"
            " WHERE scope_id=? AND step_id=? AND type='delta'"
            + (" AND attempt>=?" if att_floor > 0 else "")
            + " ORDER BY attempt DESC, version DESC, id DESC LIMIT 1"
        )
        d_params: tuple[Any, ...] = (scope_id, step_id_int, att_floor) if att_floor > 0 else (scope_id, step_id_int)
        delta_row = conn.execute(d_sql, d_params).fetchone()
        if delta_row is not None:
            d_meta = _b._parse_meta(delta_row["meta_json"])
            d_tree = str(delta_row["git_tree_sha"] or d_meta.get("git_tree_sha") or "").strip()
            d_csha = str(d_meta.get("content_sha256") or d_meta.get("snapshot_digest") or "").strip().lower()
            d_ts = float(delta_row["created_ts"] or 0.0)
            if d_tree or d_csha:
                other_rows = conn.execute(
                    "SELECT id, step_id, producer_session, meta_json, body, attempt, git_tree_sha, created_ts FROM artifacts"
                    " WHERE scope_id=? AND step_id!=? AND type='verdict'"
                    " ORDER BY created_ts DESC, id DESC",
                    (scope_id, step_id_int),
                ).fetchall()
                for orow in other_rows:
                    o_meta = _b._parse_meta(orow["meta_json"])
                    if o_meta.get("self_verdict") or o_meta.get("verifies") is False:
                        continue
                    o_ts = float(orow["created_ts"] or 0.0)
                    if o_ts < d_ts:
                        continue
                    o_tree = str(orow["git_tree_sha"] or o_meta.get("git_tree_sha") or "").strip()
                    o_csha = str(o_meta.get("content_sha256") or o_meta.get("snapshot_digest") or "").strip().lower()
                    tree_match = bool(d_tree and o_tree and d_tree == o_tree)
                    csha_match = bool(d_csha and o_csha and d_csha == o_csha)
                    if tree_match or csha_match:
                        matched_rows.append(orow)
    # Merge direct + digest-matched verdicts newest first so a newer FAIL always overrides an older PASS.
    rows = sorted(
        [*direct_rows, *matched_rows],
        key=lambda r: (float(r["created_ts"] or 0.0), int(r["id"] or 0)),
        reverse=True,
    )
    out: list[dict[str, Any]] = []
    seen_judges: set[str] = set()
    for r in rows:
        prod = str(r["producer_session"] or "").strip()
        if not prod:
            continue
        prod_aliases = _scope_alias_set(conn, alias_scopes, prod)
        if prod_aliases & owner_aliases or prod_aliases & author_aliases:
            continue
        meta = _b._parse_meta(r["meta_json"])
        if meta.get("self_verdict"):
            continue
        jm = _b.member_row(conn, scope_id, prod) or _b.roster_find_in_tree(conn, root_id, prod)
        j_role = str((jm or {}).get("role_profile") or "").strip().lower()
        if j_role and not _b._policies.resolve_role_profile(j_role).can_judge:
            continue
        word = str(meta.get("verdict") or "").strip().upper()
        if not word:
            body_up = str(r["body"] or "").strip().upper()
            if body_up.startswith("PASS"):
                word = "PASS"
            elif body_up.startswith("FAIL"):
                word = "FAIL"
        if not word:
            continue
        judge_key = str((jm or {}).get("child_session") or prod).strip() or prod
        if judge_key in seen_judges:
            continue
        seen_judges.add(judge_key)
        out.append(
            {
                "session": prod,
                "judge": judge_key,
                "role": j_role,
                "word": word,
                "attempt": max(1, int(r["attempt"] or 1)),
                "meta": meta,
                "model_family": str(meta.get("judge_model_family") or ""),
                **({"digest_matched": True} if int(r["step_id"] or 0) != step_id_int else {}),
            }
        )
    return out


def _step_independent_verdict(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any]) -> tuple[str, str, dict[str, Any]] | None:
    """Latest verdict for one (scope, step) attributable to an independent judge.

    Independent means: a different session/member from the step author and the scope owner,
    holding a ``can_judge`` role. A verdict the author recorded about its own step (a
    "self verdict") never counts, even when the author is itself a can_judge role.
    """
    found = _independent_judge_verdicts(conn, scope_id, step, int(step.get("attempt") or 1))
    if not found:
        return None
    head = found[0]
    return (str(head["word"]), str(head["session"]), dict(head["meta"]))



def _step_latest_judge_verdict(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any]) -> tuple[str, str] | None:
    """Latest verdict for one (scope, step) attributable to a non-self judge; returns (word, judge_session)."""
    found = _step_independent_verdict(conn, scope_id, step)
    return (found[0], found[1]) if found is not None else None


# ── VER-07: profile verification modes (single / lead / dual / cross) ────────
#: Packet/step keys that mark a lane as high-risk explicitly.
_HIGH_RISK_TRUE_KEYS = ("high_risk", "risky", "destructive", "mutating_sensitive")
#: ``risk``/``risk_level``/``risk_tier`` values that mean "needs two judges".
_HIGH_RISK_LEVELS = frozenset({"high", "critical", "severe", "p0", "high_risk", "tier_c"})
#: Path fragments whose mutation is high-risk by convention (auth, money, secrets, infra).
_HIGH_RISK_PATH_RE = re.compile(
    r"(^|/)(auth|authn|authz|security|secrets?|crypto|keys?|payments?|billing|invoices?|"
    r"migrations?|schema\.sql|infra|terraform|k8s|helm|deploy|\.github/workflows|dockerfile|"
    r"docker-compose)\b",
    re.IGNORECASE,
)


def _scope_loop_spec(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    scope = _b.scope_get(conn, scope_id) or {}
    spec = _b._parse_meta(scope.get("loop_spec_json"))
    return spec if isinstance(spec, dict) else {}


_SEAT_PROFILE_MOD_SENTINEL = object()
_SEAT_PROFILE_MOD_CACHE: Any = _SEAT_PROFILE_MOD_SENTINEL


def _seat_profiles() -> Any:
    """``_bus/profiles.py`` (the P-ladder presets), imported lazily; ``None`` when absent.

    The ladder is not part of the ``bus`` facade (``_bus/__init__`` never registers it), so
    the verification gates load it the same way ``_hooks/config.py`` does: package-relative
    first, bare ``_bus.profiles`` second, and never raise.
    """
    global _SEAT_PROFILE_MOD_CACHE
    if _SEAT_PROFILE_MOD_CACHE is _SEAT_PROFILE_MOD_SENTINEL:
        import importlib

        candidates: list[str] = []
        if __package__:
            candidates.append(f"{__package__.rsplit('.', 1)[0]}._bus.profiles")
        candidates.append("_bus.profiles")
        _SEAT_PROFILE_MOD_CACHE = None
        for dotted in candidates:
            try:
                _SEAT_PROFILE_MOD_CACHE = importlib.import_module(dotted)
                break
            except Exception:
                continue
    return _SEAT_PROFILE_MOD_CACHE


def scope_verification_dials(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    """The swarm's verification contract for *scope_id* (profile preset or explicit mode).

    Resolution order: an explicit ``loop_spec.verification`` dict, the scope's
    ``loop_spec.profile`` preset, then the plugin default profile. A child scope inherits
    its root's contract, so a sub-swarm cannot quietly downgrade a dual-judge programme.
    """
    fallback = {"mode": "single", "dual": False, "cross": False, "per_step": False, "required_judges": 1, "verifiers": 1}
    mod = _seat_profiles()
    contract_fn = getattr(mod, "verification_contract", None) if mod is not None else None
    if not callable(contract_fn):
        return fallback
    candidates: list[Any] = []
    seen: set[str] = set()
    cur = str(scope_id or "").strip()
    for _ in range(8):
        if not cur or cur in seen:
            break
        seen.add(cur)
        spec = _scope_loop_spec(conn, cur)
        if isinstance(spec.get("verification"), dict):
            candidates.append(spec["verification"])
        if spec.get("profile"):
            candidates.append(spec.get("profile"))
        sc = _b.scope_get(conn, cur) or {}
        cur = str(sc.get("parent_scope_id") or "").strip()
    for cand in candidates:
        try:
            dials = dict(contract_fn(cand) or {})
        except Exception:
            continue
        if dials:
            return dials
    try:
        return dict(contract_fn(None) or fallback)
    except Exception:
        return fallback


def _step_paths_for_risk(pkt: dict[str, Any], step: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for src in (pkt.get("allowed_paths"), step.get("allowed_paths"), pkt.get("paths")):
        if isinstance(src, (list, tuple)):
            out.extend(str(p or "") for p in src)
    for key in ("path", "lane_key", "name"):
        val = str(pkt.get(key) or step.get(key) or "").strip()
        if val:
            out.append(val)
    return [p for p in out if p]


def step_is_high_risk(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any], *, mutating: bool = False) -> bool:
    """True when a lane is explicitly high-risk or mutates a conventionally risky path."""
    pkt = _b._parse_meta(step.get("work_packet_json"))
    for key in _HIGH_RISK_TRUE_KEYS:
        if pkt.get(key) is True or step.get(key) is True:
            return True
    for key in ("risk", "risk_level", "risk_tier", "tier"):
        val = str(pkt.get(key) or step.get(key) or "").strip().lower()
        if val in _HIGH_RISK_LEVELS:
            return True
    if mutating:
        for path in _step_paths_for_risk(pkt, step):
            if _HIGH_RISK_PATH_RE.search(path.replace("\\", "/")):
                return True
    return False


def step_verification_requirement(
    conn: sqlite3.Connection,
    scope_id: str,
    step: dict[str, Any],
    *,
    dials: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """How many DISTINCT independent judge PASSes this step owes before a close.

    ``single``/``per_step_lead_review``/``per_step_cross_lead`` owe one. Every ``dual_*``
    and ``cross_*`` profile owes two on a step that mutates the tree (or is flagged
    high-risk); an unmutated read-only step never owes a second judge it cannot use.
    A step packet may raise (never lower) the requirement with ``required_judges``.
    """
    d = dials if isinstance(dials, dict) and dials else scope_verification_dials(conn, scope_id)
    pkt = _b._parse_meta(step.get("work_packet_json"))
    prof = _b._policies.resolve_role_profile(str(step.get("role_profile") or "coder").strip().lower())
    attempt = max(1, int(step.get("attempt") or 1))
    step_id = int(step.get("step_id") or 0)
    mutating = bool(_is_writer_profile(prof) and step_id and _step_has_delta(conn, scope_id, step_id, attempt))
    high_risk = step_is_high_risk(conn, scope_id, step, mutating=mutating or bool(_is_writer_profile(prof)))
    mode = str(d.get("mode") or "single").strip().lower()
    required = max(1, int(d.get("required_judges") or 1))
    if bool(d.get("dual")) and (mutating or high_risk) and _is_writer_profile(prof):
        required = max(2, required)
    explicit = pkt.get("required_judges") if isinstance(pkt, dict) else None
    if explicit is not None:
        with contextlib.suppress(Exception):
            required = max(required, min(4, int(explicit)))
    return {
        "mode": mode,
        "dual": bool(d.get("dual")),
        "cross": bool(d.get("cross")),
        "required_judges": required,
        "mutating": mutating,
        "high_risk": high_risk,
        "writer": bool(_is_writer_profile(prof)),
    }


def step_skip_gate(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any]) -> dict[str, Any]:
    """Close gate for a skipped writer step: a skip that carries a delta is unverified work.

    The step blocks the scope close until an independent judge records a PASS for it. A skip
    with no delta (the work never happened) is not a verification hole and stays non-blocking.
    """
    step_id = int(step.get("step_id") or 0)
    attempt = max(1, int(step.get("attempt") or 1))
    name = str(step.get("name") or step.get("lane_key") or f"step-{step_id}")
    base: dict[str, Any] = {"scope_id": scope_id, "step_id": step_id, "name": name, "attempt": attempt}
    status = str(step.get("status") or "").strip().lower()
    pkt = _b._parse_meta(step.get("work_packet_json"))
    if status not in _SKIPPED_STATUSES and not pkt.get("cancelled"):
        return {**base, "ok": True, "applicable": False, "reasons": []}
    prof = _b._policies.resolve_role_profile(str(step.get("role_profile") or "coder").strip().lower())
    if not _is_writer_profile(prof):
        return {**base, "ok": True, "applicable": False, "reasons": []}
    if not _step_has_delta(conn, scope_id, step_id, attempt):
        return {**base, "ok": True, "applicable": False, "reasons": []}
    verdict = _step_independent_verdict(conn, scope_id, step)
    verdict_ok = bool(verdict is not None and verdict[0] == "PASS")
    reasons: list[str] = []
    if not verdict_ok:
        reasons.append(
            f"step '{name}' was {status or 'skipped'} after producing a delta; "
            f"an independent PASS verdict for attempt {attempt} is required before close"
        )
    return {
        **base,
        "ok": verdict_ok,
        "applicable": True,
        "skipped_writer": True,
        "evidence_ok": False,
        "verdict_ok": verdict_ok,
        "judge_session": verdict[1] if verdict is not None else "",
        "reasons": reasons,
    }


# ── OBS-09: a PASS bought without exit=0 evidence must be visible ─────────────
#
# `step_qa_gate` deliberately lets an independent judge PASS stand in for a green command. That
# is sound policy, but it is also the one path where "verified" means "a model said so", so the
# scope has to carry the count. The counter lives in the same `scope_metrics` runtime_kv dict the
# other OBS-09 metrics use, and is idempotent per (step, attempt): the gate is evaluated from the
# Board, from close and from submit, and a reader must never inflate a counter.
_EVIDENCE_SUBSTITUTED_METRIC = "evidence_substituted_by_verdict"
_EVIDENCE_SUBSTITUTED_SEEN = "_evidence_substituted_keys"
_EVIDENCE_SUBSTITUTED_SEEN_CAP = 256


def record_evidence_substituted(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    step_id: int = 0,
    attempt: int = 0,
    inc: float = 1.0,
) -> dict[str, Any]:
    """Count one step that closed on an independent verdict with no exit=0 evidence.

    Idempotent per ``(step_id, attempt)``. Never raises: a counter must not break a close.
    """
    sid = str(scope_id or "").strip()
    if not sid:
        return {"ok": False, "error": "no_scope"}
    marker = f"{int(step_id or 0)}@{int(attempt or 0)}"

    def _op() -> dict[str, Any]:
        cur = _b.runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}
        cur_d = dict(cur) if isinstance(cur, dict) else {}
        seen = [str(x) for x in (cur_d.get(_EVIDENCE_SUBSTITUTED_SEEN) or []) if str(x).strip()]
        if int(step_id or 0) > 0 and marker in seen:
            return {"ok": True, "already": True, "value": cur_d.get(_EVIDENCE_SUBSTITUTED_METRIC, 0)}
        try:
            prev = float(cur_d.get(_EVIDENCE_SUBSTITUTED_METRIC) or 0.0)
        except (TypeError, ValueError):
            prev = 0.0
        cur_d[_EVIDENCE_SUBSTITUTED_METRIC] = round(prev + float(inc or 1.0), 3)
        if int(step_id or 0) > 0:
            cur_d[_EVIDENCE_SUBSTITUTED_SEEN] = (seen + [marker])[-_EVIDENCE_SUBSTITUTED_SEEN_CAP:]
        now_fn = getattr(_b, "_now", None)
        cur_d["updated_ts"] = now_fn() if callable(now_fn) else 0.0
        _b.runtime_kv_set(conn, sid, "scope_metrics", cur_d)
        return {"ok": True, "already": False, "value": cur_d[_EVIDENCE_SUBSTITUTED_METRIC]}

    try:
        run_immediate = getattr(_b, "_run_immediate", None)
        return dict(run_immediate(conn, _op)) if callable(run_immediate) else _op()
    except Exception as exc:  # never raise out of a metrics counter
        return {"ok": False, "error": f"metrics_write_failed: {type(exc).__name__}"}


def step_qa_gate(
    conn: sqlite3.Connection,
    scope_id: str,
    step: dict[str, Any],
    *,
    scope_review_ok: bool = False,
    dials: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Per-step independent-verification gate: done writer step + delta needs its own exit=0 evidence and a non-self PASS verdict.

    A ``dual_*``/``cross_*`` profile raises the bar: a mutating or high-risk step then owes
    ``required_judges`` (>= 2) DISTINCT independent PASS verdicts for the current attempt, and
    any independent FAIL for that attempt vetoes the step even when two judges said PASS.
    """
    step_id = int(step.get("step_id") or 0)
    attempt = max(1, int(step.get("attempt") or 1))
    name = str(step.get("name") or step.get("lane_key") or f"step-{step_id}")
    base = {"scope_id": scope_id, "step_id": step_id, "name": name, "attempt": attempt}
    status = str(step.get("status") or "").strip().lower()
    if status != "done":
        skip = step_skip_gate(conn, scope_id, step)
        if skip.get("applicable"):
            return skip
        return {**base, "ok": True, "applicable": False, "reasons": []}
    prof = _b._policies.resolve_role_profile(str(step.get("role_profile") or "coder").strip().lower())
    is_writer = _is_writer_profile(prof)
    if not is_writer:
        return {**base, "ok": True, "applicable": False, "reasons": []}
    delta = conn.execute(
        "SELECT id FROM artifacts WHERE scope_id=? AND step_id=? AND attempt>=? AND type='delta'"
        " ORDER BY attempt DESC, version DESC, id DESC LIMIT 1",
        (scope_id, step_id, attempt),
    ).fetchone()
    if delta is None:
        return {**base, "ok": True, "applicable": False, "reasons": []}
    gate = gate_eval(conn, scope_id, step_id, require_delta_evidence=True)
    evidence_ok = bool(gate.get("evidence_ok"))
    requirement = step_verification_requirement(conn, scope_id, step, dials=dials)
    required = int(requirement.get("required_judges") or 1)
    verdict = _step_latest_judge_verdict(conn, scope_id, step)
    judge_session = ""
    verdict_ok = bool(scope_review_ok)
    verdict_word = ""
    judges_passed: list[str] = []
    judges_failed: list[str] = []
    if required >= 2:
        fresh = [v for v in _independent_judge_verdicts(conn, scope_id, step) if int(v.get("attempt") or 1) >= attempt]
        judges_passed = [str(v["session"]) for v in fresh if v["word"] == "PASS"]
        judges_failed = [str(v["session"]) for v in fresh if v["word"] == "FAIL"]
        verdict_ok = len(judges_passed) >= required and not judges_failed
        judge_session = ",".join(judges_passed[:6])
        if judges_failed:
            verdict_word = "FAIL"
    elif not verdict_ok and verdict is not None:
        verdict_word = verdict[0]
        verdict_ok = verdict[0] == "PASS"
        judge_session = verdict[1]
        judges_passed = [verdict[1]] if verdict_ok else []
        judges_failed = [verdict[1]] if verdict[0] == "FAIL" else []
    reasons: list[str] = []
    requires_verdict = int(step.get("requires_verdict") or 0) == 1
    if required >= 2 and not verdict_ok:
        mode = str(requirement.get("mode") or "dual")
        why = "high-risk" if requirement.get("high_risk") else "mutating"
        if judges_failed:
            reasons.append(
                f"profile verification mode '{mode}' requires {required} distinct independent PASS verdicts for this "
                f"{why} step, but an independent judge ({judges_failed[0]}) recorded FAIL for attempt {attempt}"
            )
        else:
            got = ", ".join(judges_passed) or "none"
            reasons.append(
                f"profile verification mode '{mode}' requires {required} distinct independent PASS verdicts for this "
                f"{why} step; {len(judges_passed)} recorded for attempt {attempt} (judges: {got})"
            )
    elif not verdict_ok and requires_verdict:
        reasons.append(f"step requires a PASS verdict for attempt {attempt} and none was recorded")
    elif not evidence_ok and not verdict_ok:
        if verdict_word:
            reasons.append(f"latest independent verdict for attempt {attempt} is {verdict_word} and no exit=0 evidence was recorded")
        else:
            reasons.append(f"missing exit=0 evidence and no PASS verdict from an independent judge for attempt {attempt}")
    if required >= 2:
        ok = bool(verdict_ok)
    else:
        ok = bool((evidence_ok or verdict_ok) and (verdict_ok or not requires_verdict))
    substituted = bool(ok and not evidence_ok and verdict_ok)
    if substituted:
        # OBS-09: a PASS standing in for a green command is allowed, never silent.
        with contextlib.suppress(Exception):
            record_evidence_substituted(conn, scope_id, step_id=step_id, attempt=attempt)
    return {
        **base,
        "ok": ok,
        "applicable": True,
        "evidence_ok": evidence_ok,
        "verdict_ok": verdict_ok,
        "evidence_substituted": substituted,
        "judge_session": judge_session,
        "judges_passed": judges_passed[:6],
        "judges_failed": judges_failed[:6],
        "verification_mode": str(requirement.get("mode") or ""),
        "required_judges": required,
        "high_risk": bool(requirement.get("high_risk")),
        "reasons": reasons,
    }


def scope_qa_gate(conn: sqlite3.Connection, scope_id: str, *, include_descendants: bool = True) -> dict[str, Any]:
    """Evaluate the independent-verification gate per (scope, step) across a scope tree.

    A PASS recorded for a step in one scope never verifies a step in another scope; a converged,
    judge-approved review covers only the writer steps of the scope it belongs to. TOPO-05: an
    unfinished review (open / changes_requested / escalated) anywhere in the tree blocks the
    close, because its veto is still unanswered.
    """
    out: dict[str, Any] = {
        "ok": True,
        "scope_id": scope_id,
        "blocking_steps": [],
        "checked_steps": 0,
        "scope_ids": [],
        "verification_mode": "",
        "open_reviews": [],
        "review_blockers": [],
    }
    if not scope_id:
        return out
    root = _b.scope_get(conn, scope_id)
    if root is None:
        return {**out, "ok": False, "error": f"scope {scope_id!r} not found"}
    scopes = _collect_verification_tree_scopes(conn, scope_id) if include_descendants else [root]
    out["scope_ids"] = [str(sc.get("scope_id") or scope_id) for sc in scopes]
    dials = scope_verification_dials(conn, scope_id)
    out["verification_mode"] = str(dials.get("mode") or "single")
    for sc in scopes:
        sc_sid = str(sc.get("scope_id") or scope_id)
        sc_dials = dials if sc_sid == scope_id else scope_verification_dials(conn, sc_sid)
        try:
            review_ok = bool(scope_verification_summary(conn, sc_sid, include_descendants=False).get("has_converged_review"))
        except Exception:
            review_ok = False
        for st in _b.step_list(conn, sc_sid):
            res = step_qa_gate(conn, sc_sid, st, scope_review_ok=review_ok, dials=sc_dials)
            if not res.get("applicable"):
                continue
            out["checked_steps"] = int(out["checked_steps"]) + 1
            if not res["ok"]:
                out["blocking_steps"].append({
                    "scope_id": sc_sid,
                    "step_id": res["step_id"],
                    "name": res["name"],
                    "attempt": res["attempt"],
                    "evidence_ok": res.get("evidence_ok", False),
                    "verdict_ok": res.get("verdict_ok", False),
                    "skipped_writer": bool(res.get("skipped_writer")),
                    "required_judges": int(res.get("required_judges") or 1),
                    "judges_passed": list(res.get("judges_passed") or []),
                    "verification_mode": str(res.get("verification_mode") or ""),
                    "reasons": list(res.get("reasons") or []),
                })
    review_gate_fn = getattr(_b, "scope_review_gate", None)
    if callable(review_gate_fn):
        try:
            rgate = dict(review_gate_fn(conn, scope_id, include_descendants=include_descendants) or {})
        except Exception:
            rgate = {}
        open_reviews = list(rgate.get("open_reviews") or [])
        if open_reviews:
            out["open_reviews"] = open_reviews
            out["review_blockers"] = open_reviews
            out["blocking_steps"].append(
                {
                    "scope_id": scope_id,
                    "step_id": 0,
                    "name": "unfinished-review",
                    "attempt": 1,
                    "evidence_ok": False,
                    "verdict_ok": False,
                    "skipped_writer": False,
                    "reviews": open_reviews,
                    "reasons": [str(rgate.get("reason") or "a review is still open")],
                }
            )
    # Wave 29.4: a recorded Source-Obligation Adversarial audit that returned FAIL
    # (exact source clause + file:line falsifiers) blocks close until re-verified.
    try:
        ob_gate = scope_obligation_gate(conn, scope_id, include_descendants=include_descendants)
        out["obligation_gate"] = ob_gate
        for blocker in ob_gate.get("blockers") or []:
            out["blocking_steps"].append(
                {
                    "scope_id": str(blocker.get("scope_id") or scope_id),
                    "step_id": int(blocker.get("step_id") or 0),
                    "name": str(blocker.get("name") or "obligation-audit"),
                    "attempt": max(1, int(blocker.get("attempt") or 1)),
                    "evidence_ok": False,
                    "verdict_ok": False,
                    "skipped_writer": False,
                    "reasons": list(blocker.get("reasons") or []),
                }
            )
    except Exception:
        out.setdefault("obligation_gate", {"ok": True, "blockers": []})
    out["ok"] = not out["blocking_steps"]
    return out


# ---------------------------------------------------------------------------
# Wave 28.20 — Anti-Gold-Plating Gate & 🔴/🟡/🟢 Attention-Zone Receipts
# ---------------------------------------------------------------------------
import fnmatch as _fnmatch

_RED_TEXT_RE = re.compile(
    r"(\[estimate\s*/\s*assumption\]|\bestimate\b|\bassumption\b|\bauth(?:entication|orization)?\b|"
    r"\blogin\b|\bpassword\b|\bsecret\b|\btoken\b|\bbilling\b|\bpayment\b|\binvoice\b|\bmoney\b|"
    r"\bprice\b|\btax\b|\bledger\b|\bfinanc\w*\b|\blegal\b|\bclause\b|\bcontract\b|\bterms\b|"
    r"\bliability\b|\bindemnity\b|\bdelet(?:e|ed|ion)\b|\bdestroy\b|\bdrop\b)",
    re.IGNORECASE,
)
_RED_PATH_RE = re.compile(
    r"(auth|login|password|secret|token|credential|billing|payment|invoice|money|price|tax|ledger|"
    r"finance|legal|contract|clause|terms|license|migration|migrations|delete|drop|destroy)",
    re.IGNORECASE,
)
_DOCS_PATH_RE = re.compile(r"(\.(?:md|mdx|rst|txt|adoc)$|(?:^|/)(?:docs?|prose|chapters?)/)", re.IGNORECASE)
_GREEN_STATUS = frozenset({"pass", "passed", "ok", "verified", "done", "approved", "green", "success", "succeeded", "exit=0"})
_RED_STATUS = frozenset({"fail", "failed", "error", "rejected", "blocked", "changes_requested", "critical", "red", "denied", "exit!=0"})
_YELLOW_STATUS = frozenset({"pending", "open", "needs_review", "in_progress", "running", "review", "warn", "warning", "yellow"})
_CANCELLED_STATUS = frozenset({"cancelled", "canceled", "skipped"})
_AZ_ITEM_CAP_PER_ZONE = 20
_AZ_CD_PREFIX_RE = re.compile(r"^\s*(?:\$\s*)?(?:cd\s+[^&;\n]+?&&\s*)+", re.IGNORECASE)

_DEFAULT_MOMENTUM_CHIPS = (
    {"id": "approve_all", "label": "Approve & land", "action": "approve_all", "tone": "primary"},
    {"id": "review_red", "label": "Review Red Zone", "action": "focus_red", "tone": "danger"},
    {"id": "request_changes", "label": "Request changes", "action": "request_changes", "tone": "neutral"},
    {"id": "undo", "label": "Undo", "action": "undo", "tone": "neutral"},
)


def _vp_norm_path(raw: Any) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/") if s.startswith("/") and not re.match(r"^[A-Za-z]:/", s) else s


def _vp_path_matches(path: str, pattern: str) -> bool:
    p = _vp_norm_path(path)
    pat = _vp_norm_path(pattern).rstrip("/")
    if not p or not pat:
        return False
    if p == pat or p.startswith(pat + "/"):
        return True
    if _fnmatch.fnmatchcase(p, pat) or _fnmatch.fnmatchcase(p.lower(), pat.lower()):
        return True
    if pat.endswith("/**") and p.startswith(pat[:-3] + "/"):
        return True
    return False


def _vp_tree_scope_ids(conn: sqlite3.Connection, scope_id: str) -> list[str]:
    if not scope_id:
        return []
    ids: list[str] = []
    try:
        for sc in _collect_verification_tree_scopes(conn, scope_id):
            sid = str(sc.get("scope_id") or "").strip()
            if sid and sid not in ids:
                ids.append(sid)
    except Exception:
        ids = [str(scope_id)]
    if scope_id not in ids:
        ids.insert(0, str(scope_id))
    return ids


def scope_requested_paths(conn: sqlite3.Connection, scope_id: str) -> list[str]:
    """Every path/glob the scope tree actually asked for (claims, work packets, loop spec)."""
    ids = _vp_tree_scope_ids(conn, scope_id)
    if not ids:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def add(raw: Any) -> None:
        if isinstance(raw, dict):
            raw = raw.get("path") or raw.get("file") or raw.get("glob") or ""
        if not isinstance(raw, str):
            return
        val = raw.strip()
        if not val or len(val) > 400:
            return
        key = val.lower()
        if key not in seen:
            seen.add(key)
            out.append(val)

    ph = ",".join("?" * len(ids))
    for key in ("allowed_paths", "paths", "scope_paths", "write_paths", "target_files", "files"):
        with contextlib.suppress(Exception):
            for r in conn.execute(
                f"SELECT loop_spec_json FROM scopes WHERE scope_id IN ({ph})", tuple(ids)
            ).fetchall():
                spec = _b._parse_meta(r[0] if not isinstance(r, dict) else r.get("loop_spec_json"))
                if isinstance(spec, dict) and isinstance(spec.get(key), (list, tuple)):
                    for item in spec.get(key) or []:
                        add(item)
    with contextlib.suppress(Exception):
        for r in conn.execute(
            f"SELECT work_packet_json FROM steps WHERE scope_id IN ({ph})", tuple(ids)
        ).fetchall():
            pkt = _b._parse_meta(r[0])
            if not isinstance(pkt, dict):
                continue
            for key in ("allowed_paths", "paths", "scope_paths", "write_paths", "target_files", "files"):
                val = pkt.get(key)
                if isinstance(val, (list, tuple, set)):
                    for item in val:
                        add(item)
            lease = pkt.get("lease") if isinstance(pkt.get("lease"), dict) else None
            if lease and isinstance(lease.get("allowed_paths"), (list, tuple)):
                for item in lease.get("allowed_paths") or []:
                    add(item)
    with contextlib.suppress(Exception):
        for r in conn.execute(
            f"SELECT item FROM claims WHERE scope_id IN ({ph})", tuple(ids)
        ).fetchall():
            add(r[0])
    return out


def _vp_changed_entries(changed_files: Any, conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if changed_files is None:
        ids = _vp_tree_scope_ids(conn, scope_id)
        if ids:
            ph = ",".join("?" * len(ids))
            with contextlib.suppress(Exception):
                for r in conn.execute(
                    f"SELECT name, type, body, meta_json FROM artifacts WHERE scope_id IN ({ph})"
                    " AND type IN ('delta','diff','file') ORDER BY id DESC LIMIT 120",
                    tuple(ids),
                ).fetchall():
                    meta = _b._parse_meta(r["meta_json"] if not isinstance(r, dict) else r.get("meta_json"))
                    entries = None
                    if isinstance(meta, dict):
                        for key in ("files", "changed_files", "paths"):
                            if isinstance(meta.get(key), (list, tuple)):
                                entries = meta.get(key)
                                break
                    target = entries if entries is not None else [r["name"] if not isinstance(r, dict) else r.get("name")]
                    for item in target or []:
                        path = item.get("path") if isinstance(item, dict) else item
                        if not isinstance(path, str) or not path.strip():
                            continue
                        # Artifact names are slugs; accept both paths and relative names.
                        rows.append(
                            {
                                "path": _vp_norm_path(path),
                                "added": int(item.get("added") or item.get("additions") or 0) if isinstance(item, dict) else 0,
                                "deleted": int(item.get("deleted") or item.get("deletions") or 0) if isinstance(item, dict) else 0,
                            }
                        )
        return rows
    if isinstance(changed_files, dict):
        changed_files = changed_files.get("files") or changed_files.get("changed_files") or []
    for item in changed_files or []:
        if isinstance(item, str):
            p = _vp_norm_path(item)
            if p:
                rows.append({"path": p, "added": 0, "deleted": 0})
            continue
        if not isinstance(item, dict):
            continue
        p = _vp_norm_path(item.get("path") or item.get("file") or item.get("name") or item.get("filename"))
        if not p:
            continue
        rows.append(
            {
                "path": p,
                "added": int(item.get("added") or item.get("additions") or item.get("lines_added") or 0),
                "deleted": int(item.get("deleted") or item.get("deletions") or item.get("lines_deleted") or 0),
            }
        )
    return rows


def anti_gold_plating_gate(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    changed_files: Any = None,
    requested_paths: list[str] | None = None,
    project_root: str = "",
    prose_line_budget: int = 200,
) -> dict[str, Any]:
    """Flag unrequested out-of-scope files and prose bloat into ``parked_followups[]``.

    The gate never blocks delivery; it parks out-of-scope work as follow-up items so the
    human's review receipt stays inside the 60-second budget and the requested change lands clean.
    """
    explicit = requested_paths is not None
    allowed = [_vp_norm_path(p) for p in (requested_paths if explicit else scope_requested_paths(conn, scope_id)) if str(p or "").strip()]
    entries = _vp_changed_entries(changed_files, conn, scope_id)
    budget = max(1, int(prose_line_budget or 200))
    in_scope: list[dict[str, Any]] = []
    out_of_scope: list[str] = []
    parked: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for entry in entries:
        path = entry["path"]
        if path in seen_paths:
            continue
        seen_paths.add(path)
        matches_allowed = (not allowed) or any(_vp_path_matches(path, pat) for pat in allowed)
        # A prose file is allowed only when requested/claimed by its exact path; a broad glob
        # (docs/**) still triggers the prose-bloat budget because it does not ask for a treatise.
        explicitly_requested = any(_vp_norm_path(pat).rstrip("/") == path for pat in allowed)
        reason = ""
        kind = ""
        if allowed and not matches_allowed:
            reason = "changed outside the requested/claimed scope"
            kind = "out_of_scope_file"
            out_of_scope.append(path)
        elif (
            _DOCS_PATH_RE.search(path)
            and int(entry.get("added") or 0) > budget
            and not explicitly_requested
        ):
            reason = f"prose bloat: +{int(entry.get('added') or 0)} lines exceeds the {budget}-line review budget"
            kind = "prose_bloat"
        if not reason:
            in_scope.append({**entry, "in_scope": True})
            continue
        parked.append(
            {
                "kind": kind,
                "path": path,
                "title": f"Parked follow-up: {path}",
                "reason": reason,
                "detail": reason,
                "added": int(entry.get("added") or 0),
                "deleted": int(entry.get("deleted") or 0),
                "scope_id": str(scope_id or ""),
                "parked": True,
                "zone": "red",
                "suggested_action": "split_into_followup",
            }
        )
    return {
        "ok": True,
        "scope_id": str(scope_id or ""),
        "project_root": str(project_root or ""),
        "allowed_paths": sorted(set(allowed)),
        "requested_paths_known": bool(allowed),
        "changed_count": len(seen_paths),
        "in_scope_files": [e["path"] for e in in_scope],
        "out_of_scope_files": sorted(set(out_of_scope)),
        "parked_followups": parked,
        "parked_count": len(parked),
        "within_scope": not parked,
        "gate": "anti_gold_plating",
        "prose_line_budget": budget,
    }


def check_gold_plating(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Alias for :func:`anti_gold_plating_gate` (planner/dispatcher spelling)."""
    return anti_gold_plating_gate(*args, **kwargs)


def gold_plating_gate(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Alias for :func:`anti_gold_plating_gate`."""
    return anti_gold_plating_gate(*args, **kwargs)


def _az_item_text(item: dict[str, Any]) -> str:
    bits = []
    for key in ("title", "detail", "body", "summary", "why", "path", "name", "message", "reason", "text", "label"):
        val = item.get(key)
        if val is not None and str(val).strip():
            bits.append(str(val))
    return " ".join(bits)[:4000]


def _az_zone_for(item: dict[str, Any]) -> str:
    explicit = str(item.get("zone") or item.get("severity_zone") or "").strip().lower()
    if explicit in ("red", "yellow", "green"):
        return explicit
    if explicit in ("red_zone", "🔴"):
        return "red"
    if explicit in ("yellow_zone", "🟡"):
        return "yellow"
    if explicit in ("green_zone", "🟢"):
        return "green"
    kind = str(item.get("kind") or item.get("type") or "").strip().lower()
    status = str(item.get("status") or item.get("state") or item.get("verdict") or "").strip().lower()
    text = _az_item_text(item)
    path = str(item.get("path") or item.get("file") or item.get("name") or "")
    for marker in ("[estimate / assumption]", "[estimate/assumption]", "[estimate", "[assumption"):
        if marker in text.lower():
            return "red"
    if kind in ("parked_followup", "out_of_scope_file", "prose_bloat", "deletion", "deleted_file", "auth", "security", "money", "math", "legal", "risk", "blocker", "failed_check"):
        return "red"
    if item.get("self_verdict") is True and str(item.get("verdict") or item.get("status") or "").strip().lower() in _RED_STATUS:
        return "red"
    if item.get("verifies") is False and status not in _GREEN_STATUS:
        return "red" if status in _RED_STATUS else "yellow"
    if status in _RED_STATUS:
        return "red"
    if int(item.get("deleted") or item.get("deletions") or 0) > 0:
        return "red"
    if path and _RED_PATH_RE.search(path):
        return "red"
    if _RED_TEXT_RE.search(text):
        return "red"
    if item.get("verified") is True or item.get("boilerplate") is True:
        return "green"
    if status in _GREEN_STATUS:
        return "green"
    if kind in ("check", "evidence", "verdict", "test", "verified_boilerplate") and status not in _RED_STATUS:
        # A passing check/verdict/evidence is verified boilerplate; anything else needs a why tour.
        if status in _GREEN_STATUS or item.get("passed") is True or item.get("ok") is True:
            return "green"
    if kind == "parked_followup" or item.get("parked") is True:
        return "red"
    if status in _YELLOW_STATUS:
        return "yellow"
    if kind in ("file", "change", "diff", "step", "report", "deliverable", "decision", "note", "check", "verdict", "evidence"):
        return "yellow"
    return "yellow"


def _az_clean_shell_preview(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    s = _AZ_CD_PREFIX_RE.sub("", s).strip()
    return s[:220]


def _az_normalize_item(raw: Any, idx: int, zone: str) -> dict[str, Any]:
    item = dict(raw) if isinstance(raw, dict) else {"title": str(raw or ""), "detail": str(raw or "")}
    title = _az_clean_shell_preview(str(item.get("title") or item.get("label") or item.get("name") or item.get("path") or item.get("file") or item.get("kind") or f"Item {idx}").strip()) or f"Item {idx}"
    detail = _az_clean_shell_preview(str(item.get("detail") or item.get("body") or item.get("summary") or item.get("message") or item.get("reason") or "").strip())
    why = str(item.get("why") or "").strip()
    if not why:
        if zone == "red":
            why = detail or "Needs your eyes first: high-risk or assumption-bearing change."
        elif zone == "yellow":
            why = detail or title
        else:
            why = "Verified boilerplate — safe to collapse."
    emoji = {"red": "🔴", "yellow": "🟡", "green": "🟢"}[zone]
    out = {
        **item,
        "id": str(item.get("id") or f"{zone}-{idx + 1}"),
        "zone": zone,
        "emoji": emoji,
        "zone_label": {"red": "🔴 Red Zone", "yellow": "🟡 Yellow Zone", "green": "🟢 Green Zone"}[zone],
        "kind": str(item.get("kind") or item.get("type") or "item"),
        "title": title,
        "detail": detail,
        "why": why,
        "verified": bool(item.get("verified") is True or zone == "green"),
        "collapsed": zone == "green",
    }
    if not out.get("path"):
        p = item.get("file") or item.get("name")
        if isinstance(p, str) and ("/" in p or "." in p) and len(p) < 300:
            out["path"] = p
    return out


def _az_items_from_receipt(receipt: Any) -> list[dict[str, Any]]:
    if isinstance(receipt, (list, tuple)):
        return [dict(x) if isinstance(x, dict) else {"title": str(x)} for x in receipt]
    if not isinstance(receipt, dict):
        return []
    items: list[dict[str, Any]] = []
    if isinstance(receipt.get("items"), (list, tuple)):
        items.extend(dict(x) if isinstance(x, dict) else {"title": str(x)} for x in receipt["items"])
    if isinstance(receipt.get("decisions"), (list, tuple)):
        items.extend(dict(x) if isinstance(x, dict) else {"title": str(x)} for x in receipt["decisions"])
    if isinstance(receipt.get("changes"), (list, tuple)):
        items.extend(dict(x) if isinstance(x, dict) else {"title": str(x)} for x in receipt["changes"])
    pf = receipt.get("parked_followups") if isinstance(receipt.get("parked_followups"), (list, tuple)) else []
    for p in pf:
        d = dict(p) if isinstance(p, dict) else {"path": str(p), "title": f"Parked follow-up: {p}"}
        d.setdefault("kind", "parked_followup")
        d.setdefault("zone", "red")
        d.setdefault("parked", True)
        d.setdefault("title", f"Parked follow-up: {d.get('path') or 'unrequested change'}")
        d.setdefault("detail", str(d.get("reason") or d.get("detail") or "Flagged by the anti-gold-plating gate"))
        items.append(d)
    git = receipt.get("git") if isinstance(receipt.get("git"), dict) else {}
    files = receipt.get("files") if isinstance(receipt.get("files"), (list, tuple)) else git.get("files") or []
    for f in files or []:
        if isinstance(f, dict):
            path = str(f.get("path") or f.get("file") or "")
            added = int(f.get("added") or f.get("additions") or 0)
            deleted = int(f.get("deleted") or f.get("deletions") or 0)
            if not path:
                continue
            kind = "deletion" if deleted > 0 else ("auth" if _RED_PATH_RE.search(path) else "file")
            items.append(
                {
                    "kind": kind,
                    "path": path,
                    "title": path,
                    "detail": f"+{added}/-{deleted} lines",
                    "added": added,
                    "deleted": deleted,
                }
            )
        elif isinstance(f, str):
            items.append({"kind": "file", "path": f, "title": f})
    for key in ("steps", "checks", "verdicts", "deliverables", "reviews"):
        rows = receipt.get(key)
        if not isinstance(rows, (list, tuple)):
            continue
        for r in rows:
            if isinstance(r, dict):
                d = dict(r)
                d.setdefault("kind", key[:-1] if key.endswith("s") else key)
                # Normalize common status/state/verdict fields for zoning.
                st = d.get("status") or d.get("state") or d.get("verdict") or d.get("decision") or ""
                if st and not d.get("status"):
                    d["status"] = st
                st_low = str(d.get("status") or "").strip().lower()
                raw_name = str(d.get("name") or d.get("title") or d.get("check") or "").strip()
                if raw_name.lower().startswith("structured-output-"):
                    continue
                if st_low in _CANCELLED_STATUS:
                    continue
                if key == "checks" and d.get("ok") is True and not d.get("status"):
                    d["status"] = "passed"
                if key == "checks" and d.get("ok") is False and not d.get("status"):
                    d["status"] = "failed"
                title = _az_clean_shell_preview(str(d.get("name") or d.get("title") or d.get("check") or d.get("command") or f"{key[:-1]}"))
                d.setdefault("title", title)
                d.setdefault("detail", _az_clean_shell_preview(str(d.get("reason") or d.get("summary") or d.get("command") or "")))
                items.append(d)
            elif isinstance(r, str):
                items.append({"kind": key[:-1], "title": r, "detail": r})
    # Free-text summary/goal estimate markers become explicit red items so they are never buried.
    for key in ("summary", "goal", "note", "notes"):
        blob = receipt.get(key)
        if isinstance(blob, str) and blob.strip() and _RED_TEXT_RE.search(blob):
            low = blob.lower()
            if "[estimate" in low or "[assumption" in low or "estimate" in low or "assumption" in low:
                items.append(
                    {
                        "kind": "assumption",
                        "title": "Estimate / Assumption flagged in receipt",
                        "detail": blob[:400],
                        "zone": "red",
                    }
                )
    return items


def attention_zone_receipt(
    receipt: Any = None,
    *,
    scope_id: str = "",
    verified: bool = False,
    parked_followups: list[dict[str, Any]] | None = None,
    extra_items: list[Any] | None = None,
    momentum_chips: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Group review items into 🔴 Red (first), 🟡 Yellow (*why* tour) and 🟢 Green (collapsed).

    Red Zone always renders first: auth, money/math, deletions, legal clauses and any
    ``[Estimate / Assumption]`` marker. Yellow carries a 1-sentence *Why* tour per decision.
    Green holds verified boilerplate and is auto-collapsed. ``momentum_chips`` give 1-tap next
    actions so the reviewer never has to compose a prompt.
    """
    src = receipt
    passed_pf = parked_followups
    if isinstance(receipt, dict) and parked_followups is None:
        pf = receipt.get("parked_followups")
        if isinstance(pf, (list, tuple)):
            parked_followups = [dict(p) if isinstance(p, dict) else {"path": str(p)} for p in pf]
    if passed_pf:
        if isinstance(src, dict):
            existing = list(src.get("parked_followups") or [])
            existing_keys = {str((p.get("path") if isinstance(p, dict) else p) or "") for p in existing}
            extra = [
                p for p in passed_pf
                if str((p.get("path") if isinstance(p, dict) else p) or "") not in existing_keys
            ]
            if extra:
                src = {**src, "parked_followups": [*existing, *extra]}
        else:
            src = list(src) if isinstance(src, (list, tuple)) else []
            src.extend(
                {
                    "kind": "parked_followup",
                    "path": p.get("path") if isinstance(p, dict) else str(p),
                    "title": (p.get("title") if isinstance(p, dict) else f"Parked follow-up: {p}"),
                    "detail": (p.get("reason") if isinstance(p, dict) else ""),
                    "zone": "red",
                    "parked": True,
                }
                for p in passed_pf
            )
    items = _az_items_from_receipt(src)
    for x in extra_items or []:
        items.append(dict(x) if isinstance(x, dict) else {"title": str(x)})
    bucket: dict[str, list[dict[str, Any]]] = {"red": [], "yellow": [], "green": []}
    seen_ids: set[str] = set()
    for idx, raw in enumerate(items):
        zone = _az_zone_for(raw)
        if verified and zone == "yellow" and not raw.get("self_verdict") and raw.get("verifies") is not False and not _RED_TEXT_RE.search(_az_item_text(raw)):
            kind = str(raw.get("kind") or "").lower()
            if kind in ("check", "evidence", "verdict", "test", "file", "deliverable"):
                zone = "green"
        norm = _az_normalize_item(raw, idx, zone)
        base_id = norm["id"]
        j = 2
        while norm["id"] in seen_ids:
            norm["id"] = f"{base_id}-{j}"
            j += 1
        seen_ids.add(norm["id"])
        bucket[zone].append(norm)
    labels = {
        "red": {"id": "red", "emoji": "🔴", "label": "🔴 Red Zone", "title": "Red Zone", "collapsed": False, "first": True},
        "yellow": {"id": "yellow", "emoji": "🟡", "label": "🟡 Yellow Zone", "title": "Yellow Zone", "collapsed": False, "first": False},
        "green": {"id": "green", "emoji": "🟢", "label": "🟢 Green Zone", "title": "Green Zone", "collapsed": True, "first": False},
    }
    zones = {
        z: {**labels[z], "items": bucket[z][:_AZ_ITEM_CAP_PER_ZONE], "count": len(bucket[z]), "truncated": max(0, len(bucket[z]) - _AZ_ITEM_CAP_PER_ZONE)}
        for z in ("red", "yellow", "green")
    }
    receipt_cancelled = bool(
        isinstance(receipt, dict)
        and (
            str(receipt.get("state") or "").strip().lower() in _CANCELLED_STATUS
            or str(receipt.get("closed_by") or "").strip().lower() in ("cancelled", "canceled", "user_stop", "user_cancel", "aborted")
            or receipt.get("cancelled") is True
            or receipt.get("read_only") is True
        )
    )
    if receipt_cancelled:
        chips: list[dict[str, Any]] = []
    else:
        chips = [dict(c) for c in (momentum_chips or [])]
        if not chips:
            chips = [dict(c) for c in _DEFAULT_MOMENTUM_CHIPS]
            if parked_followups or any(it.get("kind") == "parked_followup" for it in bucket["red"]):
                chips.insert(2, {"id": "park_followups", "label": "Park follow-ups", "action": "park_followups", "tone": "primary"})
    return {
        "ok": True,
        "scope_id": str(scope_id or ""),
        "verified": bool(verified and not receipt_cancelled),
        "read_only": receipt_cancelled,
        "order": ["red", "yellow", "green"],
        "show_first": "red",
        "red": bucket["red"][:_AZ_ITEM_CAP_PER_ZONE],
        "yellow": bucket["yellow"][:_AZ_ITEM_CAP_PER_ZONE],
        "green": bucket["green"][:_AZ_ITEM_CAP_PER_ZONE],
        "zones": zones,
        "counts": {"red": len(bucket["red"]), "yellow": len(bucket["yellow"]), "green": len(bucket["green"]), "total": sum(len(v) for v in bucket.values())},
        "parked_followups": list(parked_followups or []),
        "momentum_chips": chips,
        "has_red": bool(bucket["red"]),
    }


def build_attention_zone_receipt(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    project_root: str = "",
    receipt: Any = None,
    changed_files: Any = None,
    verified: bool = False,
) -> dict[str, Any]:
    """Run the anti-gold-plating gate and return the grouped Attention-Zone receipt."""
    gate = anti_gold_plating_gate(conn, scope_id, changed_files=changed_files, project_root=project_root)
    base = receipt if receipt is not None else {"parked_followups": gate.get("parked_followups") or []}
    out = attention_zone_receipt(base, scope_id=scope_id, verified=verified, parked_followups=gate.get("parked_followups") or None)
    out["gold_plating"] = gate
    return out


# ---------------------------------------------------------------------------
# Wave 29.4 — Source-Obligation Adversarial Verifier & Cohesion Finisher
# ---------------------------------------------------------------------------

_OBLIGATION_MOD_CACHE: Any = None
_OBLIGATION_MOD_LOADED = False
_PARALLEL_VERIFY_MOD_CACHE: Any = None
_PARALLEL_VERIFY_MOD_LOADED = False


def _parallel_verify_mod() -> Any:
    """Lazy-load ``_runner/parallel_verify.py`` without failing the bus import."""
    global _PARALLEL_VERIFY_MOD_CACHE, _PARALLEL_VERIFY_MOD_LOADED
    if _PARALLEL_VERIFY_MOD_LOADED:
        return _PARALLEL_VERIFY_MOD_CACHE
    _PARALLEL_VERIFY_MOD_LOADED = True
    _PARALLEL_VERIFY_MOD_CACHE = None
    try:
        import importlib

        parent = (__package__ or "").rpartition(".")[0]
        if parent:
            try:
                _PARALLEL_VERIFY_MOD_CACHE = importlib.import_module(f"{parent}._runner.parallel_verify")
                return _PARALLEL_VERIFY_MOD_CACHE
            except Exception:
                pass
        import importlib.util
        import sys
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "_runner" / "parallel_verify.py"
        if path.is_file():
            spec = importlib.util.spec_from_file_location("swarm_runner_parallel_verify", path)
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                sys.modules["swarm_runner_parallel_verify"] = mod
                spec.loader.exec_module(mod)
                _PARALLEL_VERIFY_MOD_CACHE = mod
    except Exception:
        _PARALLEL_VERIFY_MOD_CACHE = None
    return _PARALLEL_VERIFY_MOD_CACHE


def _obligation_auditor_mod() -> Any:
    """Lazy-load ``_oracles/obligation_auditor.py`` without failing the bus import."""
    global _OBLIGATION_MOD_CACHE, _OBLIGATION_MOD_LOADED
    if _OBLIGATION_MOD_LOADED:
        return _OBLIGATION_MOD_CACHE
    _OBLIGATION_MOD_LOADED = True
    _OBLIGATION_MOD_CACHE = None
    try:
        import importlib

        parent = (__package__ or "").rpartition(".")[0]
        if parent:
            try:
                _OBLIGATION_MOD_CACHE = importlib.import_module(f"{parent}._oracles.obligation_auditor")
                return _OBLIGATION_MOD_CACHE
            except Exception:
                pass
        import importlib.util
        import sys
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "_oracles" / "obligation_auditor.py"
        if path.is_file():
            spec = importlib.util.spec_from_file_location("swarm_oracles_obligation_auditor", path)
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                sys.modules["swarm_oracles_obligation_auditor"] = mod
                spec.loader.exec_module(mod)
                _OBLIGATION_MOD_CACHE = mod
    except Exception:
        _OBLIGATION_MOD_CACHE = None
    return _OBLIGATION_MOD_CACHE


def obligation_audit(candidate_dir: str, source_text: Any = "", **kwargs: Any) -> dict[str, Any]:
    """Run the Wave 29.4 Source-Obligation Adversarial audit over *candidate_dir*.

    Returns the auditor report (``verdict`` PASS/FAIL, ``findings``, ``falsifiers``,
    ``untested_obligations``, ``probes``, ``cohesion``).  Never raises.
    """
    mod = _obligation_auditor_mod()
    if mod is None:
        return {"ok": False, "verdict": "FAIL", "findings": [], "probes": [], "error": "obligation auditor unavailable"}
    try:
        return dict(mod.audit(candidate_dir, source_text, **kwargs) or {})
    except Exception as exc:
        return {"ok": False, "verdict": "FAIL", "findings": [], "error": f"{type(exc).__name__}: {exc}"}


_NEGATIVE_FALSIFIER_SENTINEL_RE = re.compile(
    r"^(?:"
    r"(?:none|n/?a|nil|null|nothing)(?:\s*(?:$|[—–\-:;.,(]))|"
    r"no\s+(?:unresolved\s+)?(?:falsif\w*|blocker\w*|defect\w*|violation\w*)(?:\b|$)|"
    r"all\s+(?:probed\s+|source[- ]spec\s+)?(?:obligations?|checks?|probes?|tests?)\s+(?:held|passed|satisfied)(?:\b|$)|"
    r"0\s+(?:unresolved\s+)?falsif\w*(?:\b|$)"
    r")",
    re.IGNORECASE,
)
_REAL_FAILURE_HINT_RE = re.compile(
    r"\b(?:of\s+the\b.*\bfail|none\s+(?:passed|worked|succeeded)|broken|crashed|missing|timed?\s*out|assertionerror)\b",
    re.IGNORECASE,
)


def _is_negative_falsifier_sentinel(text: str) -> bool:
    """True when singular ``verdict_data.falsifier`` prose explicitly means 'no falsifier'."""
    s = str(text or "").strip()
    if not s:
        return True
    if _REAL_FAILURE_HINT_RE.search(s):
        return False
    return bool(_NEGATIVE_FALSIFIER_SENTINEL_RE.match(s))


def obligation_falsification_gate(verdict_data: Any) -> dict[str, Any]:
    """Extract obligation falsifiers from a judge's ``verdict_data`` and decide if it can PASS."""
    out: dict[str, Any] = {"ok": True, "findings": [], "falsifiers": [], "unresolved_falsifiers": [], "resolved_falsifiers": [], "reason": ""}
    if not isinstance(verdict_data, dict):
        return out
    resolved_set: set[str] = set()
    raw_resolved = verdict_data.get("resolved_falsifiers") or verdict_data.get("cleared_falsifiers")
    if isinstance(raw_resolved, (list, tuple, set)):
        resolved_set = {str(x).strip().lower() for x in raw_resolved if str(x or "").strip()}
    elif isinstance(raw_resolved, str) and raw_resolved.strip():
        resolved_set = {raw_resolved.strip().lower()}
    raw = verdict_data.get("obligation_findings") or verdict_data.get("obligation_audit") or verdict_data.get("obligation_probe_failures")
    findings: list[Any] = []
    if isinstance(raw, dict):
        findings.extend(list(raw.get("findings") or []))
        if str(raw.get("verdict") or "").strip().upper() == "FAIL" and not findings:
            findings.append({"detail": "obligation audit returned FAIL"})
    elif isinstance(raw, (list, tuple)):
        findings.extend(list(raw))
    elif raw:
        findings.append(raw)
    falsifiers: list[str] = []
    kept_findings: list[Any] = []
    for item in findings:
        if isinstance(item, dict):
            fals = str(item.get("falsifier") or "")
            if not fals:
                loc = f"{item.get('file') or '?'}:{item.get('line') or '?'}"
                detail = str(item.get("detail") or item.get("reason") or item.get("message") or "")
                clause = str(item.get("source_clause") or "")
                fals = f"{loc} — {detail}" + (f" [source: {clause}]" if clause else "")
            fals = fals.strip()
            item_id = str(item.get("id") or "").strip().lower()
            if fals.lower() in resolved_set or (item_id and item_id in resolved_set):
                continue
            kept_findings.append(item)
            if fals:
                falsifiers.append(fals)
        else:
            ft = str(item).strip()
            if ft.lower() in resolved_set:
                continue
            kept_findings.append(item)
            if ft:
                falsifiers.append(ft)
    # Explicit arrays (obligation_falsifiers / falsifiers) are ALWAYS real blockers unless resolved;
    # singular prose `falsifier` ignores empty / negative-sentinel phrasing ("none", "n/a", "all held", "none — ...").
    explicit_list = verdict_data.get("obligation_falsifiers") or verdict_data.get("falsifiers")
    if isinstance(explicit_list, (list, tuple)):
        for item in explicit_list:
            text = str(item).strip()
            if text and text.lower() not in resolved_set and text not in falsifiers:
                falsifiers.append(text)
    elif isinstance(explicit_list, str) and explicit_list.strip():
        text = explicit_list.strip()
        if text.lower() not in resolved_set and text not in falsifiers:
            falsifiers.append(text)
    if not explicit_list:
        singular_fals = verdict_data.get("falsifier")
        if isinstance(singular_fals, (list, tuple)):
            for item in singular_fals:
                text = str(item).strip()
                if text and not _is_negative_falsifier_sentinel(text) and text.lower() not in resolved_set and text not in falsifiers:
                    falsifiers.append(text)
        elif isinstance(singular_fals, str) and singular_fals.strip():
            text = singular_fals.strip()
            if not _is_negative_falsifier_sentinel(text) and text.lower() not in resolved_set and text not in falsifiers:
                falsifiers.append(text)
    failed_checks = verdict_data.get("failed_checks")
    if isinstance(failed_checks, (list, tuple)):
        for item in failed_checks:
            text = _retry_check_text(item)
            if text and text.lower() not in resolved_set and text not in falsifiers:
                falsifiers.append(text)
    checks_raw = verdict_data.get("checks")
    if isinstance(checks_raw, (list, tuple)):
        for item in checks_raw:
            if not isinstance(item, dict):
                continue
            c_status = str(item.get("status") or item.get("result") or item.get("outcome") or "").strip().lower()
            if item.get("ok") is False or item.get("passed") is False or c_status in ("fail", "failed", "error"):
                text = _retry_check_text(item)
                if text and text.lower() not in resolved_set and text not in falsifiers:
                    falsifiers.append(text)
    falsifiers = [f for f in falsifiers if f]
    out["findings"] = kept_findings
    out["falsifiers"] = falsifiers
    out["unresolved_falsifiers"] = list(falsifiers)
    out["resolved_falsifiers"] = sorted(resolved_set)
    if falsifiers or kept_findings:
        out["ok"] = False
        preview = "; ".join(f[:120] for f in falsifiers[:3])
        if len(falsifiers) > 3:
            preview += f" (+{len(falsifiers) - 3} more)"
        base_msg = f"{len(falsifiers) or len(kept_findings)} unresolved obligation falsifier(s)"
        out["reason"] = f"{base_msg}: {preview}" if preview else base_msg
    return out


def record_obligation_audit(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    report: dict[str, Any],
    *,
    producer_session: str = "",
    attempt: int = 1,
) -> dict[str, Any]:
    """Persist an obligation audit report as a step report artifact (idempotent per attempt)."""
    try:
        if not isinstance(report, dict):
            return {"ok": False, "error": "report must be a dict"}
        sid_i = int(step_id or 0)
        att = max(1, int(attempt or 1))
        producer = str(producer_session or "obligation_auditor").strip()
        name = f"obligation_audit:{sid_i}"
        verdict = str(report.get("verdict") or ("PASS" if report.get("ok") else "FAIL")).upper()
        findings = list(report.get("findings") or [])
        meta = {
            "kind": "obligation_audit",
            "verdict": verdict,
            "ok": verdict == "PASS",
            "findings": findings[:24],
            "falsifiers": list(report.get("falsifiers") or [])[:24],
            "untested_obligation_ids": list(report.get("targeted_untested_ids") or [])[:24],
            "cohesion_finisher": report.get("cohesion_finisher") or {},
            "probes": [
                {"name": p.get("name"), "ok": p.get("ok"), "executed": p.get("executed")}
                for p in (report.get("probes") or [])
                if isinstance(p, dict)
            ],
        }
        art = _b.artifact_add(
            conn,
            scope_id,
            producer,
            name,
            type_value="report",
            body=json.dumps({"verdict": verdict, "falsifiers": meta["falsifiers"], "findings": findings[:8]}, ensure_ascii=False)[:_b.MAX_ARTIFACT_BODY],
            meta=meta,
            step_id=sid_i,
            attempt=att,
        )
        return {"ok": True, "artifact_id": int(art.get("id") or 0), "name": name, "verdict": verdict, "attempt": att}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def scope_obligation_gate(conn: sqlite3.Connection, scope_id: str, *, include_descendants: bool = True) -> dict[str, Any]:
    """Block close when the newest recorded obligation audit for any step is FAIL."""
    out: dict[str, Any] = {"ok": True, "blockers": [], "audits": 0}
    try:
        if not scope_id:
            return out
        scopes = _collect_verification_tree_scopes(conn, scope_id) if include_descendants else [{}]
        scope_ids = list(dict.fromkeys(str(s.get("scope_id") or scope_id) for s in scopes)) or [scope_id]
        ph = ",".join("?" * len(scope_ids))
        rows = conn.execute(
            f"SELECT id, scope_id, step_id, attempt, name, meta_json FROM artifacts "
            f"WHERE scope_id IN ({ph}) AND type='report' AND name LIKE 'obligation_audit:%' "
            f"ORDER BY id DESC",
            tuple(scope_ids),
        ).fetchall()
        latest: dict[tuple[str, int], sqlite3.Row] = {}
        for r in rows:
            key = (str(r["scope_id"] or scope_id), int(r["step_id"] or 0))
            if key not in latest:
                latest[key] = r
        out["audits"] = len(latest)
        for (sc_sid, step_id), r in latest.items():
            meta = _b._parse_meta(r["meta_json"])
            verdict = str(meta.get("verdict") or "").strip().upper()
            if verdict != "FAIL":
                continue
            reasons = list(meta.get("falsifiers") or [])
            if not reasons:
                _fnd = meta.get("findings") or []
                _first = _fnd[0] if isinstance(_fnd, list) and _fnd and isinstance(_fnd[0], dict) else {}
                reasons = [str(_first.get("detail") or "obligation audit failed")]
            out["blockers"].append(
                {
                    "scope_id": sc_sid,
                    "step_id": step_id,
                    "attempt": max(1, int(r["attempt"] or 1)),
                    "name": "obligation-audit",
                    "artifact_id": int(r["id"]),
                    "reasons": [f"obligation falsifier: {str(x)[:400]}" for x in reasons[:4]],
                }
            )
        out["ok"] = not out["blockers"]
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def cohesion_audit(candidate_dir: str, **kwargs: Any) -> dict[str, Any]:
    """Wave 29.4 Cohesion/operability audit wrapper; never raises."""
    mod = _obligation_auditor_mod()
    if mod is None:
        return {"ok": False, "issues": [], "error": "obligation auditor unavailable"}
    try:
        return dict(mod.cohesion_audit(candidate_dir, **kwargs) or {})
    except Exception as exc:
        return {"ok": False, "issues": [], "error": f"{type(exc).__name__}: {exc}"}


def verify_readme_operability(candidate_dir: str, **kwargs: Any) -> dict[str, Any]:
    """Execute README commands and check CLI ``--help`` flags (Wave 29.4 gate); never raises."""
    mod = _obligation_auditor_mod()
    if mod is None:
        return {"ok": False, "error": "obligation auditor unavailable"}
    try:
        readme = dict(mod.verify_readme_commands(candidate_dir, **kwargs) or {})
        cli = dict(mod.verify_cli_commands(candidate_dir, **{k: v for k, v in kwargs.items() if k in ("required_flags", "timeout_s")}) or {})
        readme["cli"] = cli
        readme["ok"] = bool(readme.get("ok", True)) and bool(cli.get("ok", True))
        return readme
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def cohesion_finisher_needed(report: Any, builders_count: int = 0) -> bool:
    """True when >=2 builders contributed and style/doc/dead/duplicated seams exist."""
    mod = _obligation_auditor_mod()
    if mod is not None and callable(getattr(mod, "cohesion_finisher_needed", None)):
        try:
            return bool(mod.cohesion_finisher_needed(report, builders_count))
        except Exception:
            pass
    if int(builders_count or 0) < 2 or not isinstance(report, dict):
        return False
    return bool(report.get("issues"))


def cohesion_finisher_directive(
    *,
    builders_count: int = 0,
    report: Any = None,
    candidate_dir: str = "",
    requirement_text: str = "",
    run_commands: bool = False,
) -> dict[str, Any]:
    """Build the fast 1-turn Cohesion Finisher directive for a multi-builder round."""
    out: dict[str, Any] = {"needed": False, "brief": "", "turns": 1, "builders_count": int(builders_count or 0)}
    try:
        mod = _obligation_auditor_mod()
        if mod is None:
            return out
        if int(builders_count or 0) < 2:
            return out
        rep = report
        if not isinstance(rep, dict) and candidate_dir and os.path.isdir(candidate_dir):
            rep = dict(
                mod.cohesion_audit(
                    candidate_dir,
                    requirement_text=requirement_text,
                    run_commands=run_commands,
                    builders_count=int(builders_count or 0),
                )
                or {}
            )
        if not isinstance(rep, dict):
            return out
        needed = bool(mod.cohesion_finisher_needed(rep, int(builders_count or 0)))
        out["needed"] = needed
        if needed:
            out["brief"] = str(mod.cohesion_finisher_brief(rep, builders_count=int(builders_count or 0)) or "")[:1400]
            out["issues"] = [
                {"file": i.get("file"), "line": i.get("line"), "detail": i.get("detail"), "type": i.get("type")}
                for i in (rep.get("issues") or [])[:8]
                if isinstance(i, dict)
            ]
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def verifier_obligation_packet(
    conn: sqlite3.Connection,
    scope_id: str,
    builder_packets: Any = None,
    *,
    project_root: str = "",
    candidate_dir: str = "",
    builders_in_round: int = 0,
    source_text: str = "",
    precomputed_bundle: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Build the obligation-falsification + cohesion packet fields for a @verifier step.

    Extracts obligations from pinned spec text + builder objectives, adds the
    multi-builder Cohesion Finisher directive, and returns keys merged into the
    verifier work packet.  Fast and fail-safe; no builder tests are executed here.

    Wave 30.1B: when *precomputed_bundle* (a :class:`PrecomputedVerifyBundle` or its
    JSON packet fields) is supplied, its metadata is attached under
    ``precomputed_verify_bundle`` + ``precomputed_summary`` and any deterministic
    failure is surfaced as an ``obligation_findings`` falsifier so a PASS verdict
    cannot silently ignore a failed pre-executed check.
    """
    out: dict[str, Any] = {
        "obligation_falsification": True,
        "cohesion_checklist": True,
        "builders_in_round": int(builders_in_round or 0),
        "cohesion_finisher": {"needed": False, "brief": "", "turns": 1},
    }
    try:
        parts: list[str] = []
        if str(source_text or "").strip():
            parts.append(str(source_text))
        scope = _b.scope_get(conn, scope_id) or {}
        spec = _b._parse_meta(scope.get("loop_spec_json"))
        if isinstance(spec, dict):
            for key in ("goal", "objective", "vision", "constraints"):
                val = spec.get(key)
                if isinstance(val, str) and val.strip():
                    parts.append(val)
            pin = spec.get("pin_sources")
            if isinstance(pin, (list, tuple)):
                for raw in pin[:12]:
                    p = str(raw or "").strip()
                    if not p:
                        continue
                    fp = Path(p) if os.path.isabs(p) else (Path(project_root) / p)
                    if fp.is_file():
                        try:
                            parts.append(fp.read_text(encoding="utf-8", errors="replace")[:40_000])
                        except OSError:
                            continue
        pkts = builder_packets if isinstance(builder_packets, (list, tuple)) else []
        for pkt in pkts[:12]:
            if not isinstance(pkt, dict):
                continue
            for key in ("objective", "constraints", "spec_sections", "source_clauses"):
                val = pkt.get(key)
                if isinstance(val, str) and val.strip():
                    parts.append(val)
                elif isinstance(val, (list, tuple)):
                    parts.extend(str(x) for x in val[:8] if str(x or "").strip())
        combined = "\n".join(parts).strip()
        mod = _obligation_auditor_mod()
        if mod is not None and combined:
            obligations = list(mod.extract_obligations(combined, source_name="pinned-source") or [])
            out["obligations"] = obligations[:12]
            if candidate_dir and os.path.isdir(candidate_dir):
                try:
                    _tf, tests_text = _test_text_for_packet(mod, candidate_dir)
                    gaps = list(mod.find_untested_obligations(obligations, tests_text) or [])
                    out["untested_obligations"] = gaps[:8]
                except Exception:
                    pass
        finisher = cohesion_finisher_directive(
            builders_count=int(builders_in_round or 0),
            candidate_dir=str(candidate_dir or ""),
            requirement_text=combined[:20_000],
            run_commands=False,
        )
        out["cohesion_finisher"] = finisher
        if finisher.get("needed"):
            out["cohesion_finisher_needed"] = True
        if candidate_dir and os.path.isdir(candidate_dir) and mod is not None:
            with contextlib.suppress(Exception):
                rep = dict(mod.cohesion_audit(candidate_dir, requirement_text=combined[:20_000], run_commands=False, builders_count=int(builders_in_round or 0)) or {})
                if rep.get("issues"):
                    out["cohesion"] = {"issues": rep.get("issues")[:8], "ok": bool(rep.get("ok")), "readme_commands": rep.get("readme_commands") or {}}
        if precomputed_bundle is None:
            precomputed_bundle = (
                kwargs.get("precomputed_verify_bundle")
                if kwargs.get("precomputed_verify_bundle") is not None
                else kwargs.get("verify_bundle")
                if kwargs.get("verify_bundle") is not None
                else kwargs.get("bundle")
            )
        if precomputed_bundle is not None:
            with contextlib.suppress(Exception):
                pv = _parallel_verify_mod()
                if pv is not None:
                    fields = pv.bundle_to_packet_fields(precomputed_bundle)
                    bundle = pv.bundle_from_packet_fields(fields)
                    out["precomputed_verify_bundle"] = fields
                    failures = list(bundle.failures())
                    out["precomputed_summary"] = {
                        "has_builder_tests": bool(bundle.builder_test_cmd),
                        "builder_tests_green": bool(bundle.builder_tests_green) if bundle.builder_test_cmd else None,
                        "has_obligation": bool(bundle.has_obligation),
                        "obligation_green": bool(bundle.obligation_green) if bundle.has_obligation else None,
                        "failures": failures,
                    }
                    if bundle.tamper_warnings:
                        out["test_tamper"] = list(bundle.tamper_warnings)
                    if failures:
                        existing = list(out.get("obligation_findings") or [])
                        for text in failures:
                            msg = str(text)
                            if any(str(e.get("detail") if isinstance(e, dict) else e) == msg for e in existing):
                                continue
                            existing.append(
                                {
                                    "class": "precomputed_verify",
                                    "file": "precomputed_verify_bundle",
                                    "line": 1,
                                    "detail": msg,
                                    "falsifier": msg,
                                    "source_clause": "Precomputed deterministic verification bundle (already executed in Python)",
                                    "probe": "precomputed_verify_bundle",
                                }
                            )
                        out["obligation_findings"] = existing
    except Exception as exc:
        out["packet_error"] = f"{type(exc).__name__}: {exc}"
    return out


def _test_text_for_packet(mod: Any, candidate_dir: str) -> tuple[list[str], str]:
    """Read only builder test files for the packet's untested-obligation hint."""
    root = Path(candidate_dir)
    files: list[str] = []
    chunks: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", ".venv", "venv", "__pycache__")]
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            p = Path(dirpath) / fn
            try:
                rel = p.relative_to(root).as_posix()
            except ValueError:
                continue
            if not (rel.lower().startswith("test") or "/tests/" in rel.lower() or "/test_" in rel.lower() or fn.startswith("test_")):
                continue
            try:
                chunks.append(p.read_text(encoding="utf-8", errors="replace")[:30_000])
                files.append(str(p))
            except OSError:
                continue
            if len(files) >= 12:
                break
        if len(files) >= 12:
            break
    return files, "\n".join(chunks)

"""Swarm bus submodule: verification."""
from __future__ import annotations

import hashlib, json, os, re, sqlite3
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


def evidence_invalidate(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                        new_tree_sha: str = "", *, force: bool = False, session_id: str = "", producer_session: str = "") -> int:
    """Invalidate prior attempt evidence when files are mutated after a test run; step_id==0 requires producer match."""
    sid_int = int(step_id or 0)
    prod = (producer_session or session_id or "").strip()
    if sid_int == 0 and not prod:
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

def verdict_record(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                   judge_session: str, verdict: str, body: str = "", evidence_refs: list[str] | None = None, *, standalone: bool = False) -> dict[str, Any]:
    """Record PASS/FAIL verdict; allows dynamic can_judge roles while enforcing anti-self-judge and surfacing model-family parity."""
    word = str(verdict or "").strip().upper()
    if word not in ("PASS", "FAIL") or not judge_session:
        raise ValueError("verdict (PASS|FAIL) and judge_session are required")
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
        art_meta = {
            "verdict": word,
            "evidence_refs": list(evidence_refs or []),
            "same_model_family": same_fam,
            "author_model_family": author_fam,
            "judge_model_family": judge_fam,
            "self_verdict": self_verdict,
            "verifies": not self_verdict,
        }
        art = _b.artifact_add(conn, scope_id, canon, "verdict", type_value="verdict", body=(body or word)[:_b.MAX_ARTIFACT_BODY],
                           meta=art_meta, step_id=int(step_id), attempt=att)
        msg_ref = _b.post_msg(conn, scope_id, canon, _b._resolve_sender_name(conn, scope_id, canon, scope=scope, member=jm), "verdict",
                           f"{word}: {(body or '').strip()}"[:_b.MAX_BODY], verdict_of_step=int(step_id), verdict_of_attempt=att)
        now = _b._now()
        if word == "PASS" and step["status"] in ("active", "waiting"):
            conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (now, scope_id, int(step_id)))
        elif word == "FAIL" and step["status"] in ("done", "waiting"):
            conn.execute("UPDATE steps SET status='failed', ended_ts=? WHERE scope_id=? AND step_id=?", (now, scope_id, int(step_id)))
        return {"ok": True, "scope_id": scope_id, "step_id": int(step_id), "attempt": att,
                "verdict": word, "judge_session": canon, "artifact_id": int(art["id"]),
                "message_id": int(msg_ref), "board_seq": msg_ref.board_seq,
                "same_model_family": same_fam, "author_model_family": author_fam, "judge_model_family": judge_fam,
                "self_verdict": self_verdict, "verifies": not self_verdict}
    return _b._run_immediate(conn, _op)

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


def is_non_evidence_cmd(cmd: str) -> bool:
    """True when *cmd* can never be verification evidence (VER-03).

    Rejects read-only shell verbs, version/help/collection/dry-run probes and trivial
    inline prints (``python -c "print(1)"``, ``node -e "console.log(1)"``). The post_tool
    recorder skips these so they never become PASS evidence, and ``gate_eval`` treats any
    that slipped into the store as invalid.
    """
    text = str(cmd or "").strip()
    if not text:
        return True
    segments = _shell_segments(text)
    if not segments:
        return True
    # Probes and trivial inline prints disqualify the whole command, wherever they sit.
    for seg in segments:
        seg_toks = [t.strip("\"'") for t in _shell_tokens(seg)]
        for tok in seg_toks:
            if tok in NON_EVIDENCE_FLAGS:
                return True
    substantive: tuple[str, list[str]] | None = None
    first_verb = ""
    for seg in segments:
        verb_s, args_s = _cmd_verb_and_args(_shell_tokens(seg))
        if not verb_s:
            continue
        if not first_verb:
            first_verb = verb_s
        if verb_s in _NAVIGATION_VERBS:
            continue
        substantive = (verb_s, args_s)
        break
    if substantive is None:
        return True
    verb, args = substantive
    if verb in NON_EVIDENCE_SHELL_VERBS:
        return True
    if verb in ("git",) and args and args[0].strip("\"'").lower() in (
        "status", "diff", "log", "show", "branch", "rev-parse", "config", "remote", "describe",
    ):
        return True
    if "-v" in [t.strip("\"'") for t in _shell_tokens(segments[0])] and first_verb in _VERSION_FLAG_VERBS:
        return True
    payload = _inline_payload(verb, args)
    if payload is not None and _inline_payload_is_trivial(payload):
        return True
    return False


def is_verification_runner_cmd(cmd: str) -> bool:
    """True when *cmd* invokes a recognized test/build/typecheck/lint runner (VER-03).

    ``cd <dir> && ...`` prefixes are honored (the last segment is the real command), so a
    worker's ``cd packages/plugin && pytest -q`` still counts as a test run.
    """
    text = str(cmd or "").strip()
    if not text:
        return False
    segments = _shell_segments(text)
    if not segments:
        return False
    # The proof lives in the last segment that actually runs something recognizable.
    for seg in reversed(segments):
        verb, args = _cmd_verb_and_args(_shell_tokens(seg))
        if not verb:
            continue
        if verb in ("cd", "pushd", "popd", "set-location", "export", "set", "unset"):
            continue
        if _verb_is_runner(verb, args):
            return True
    return False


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

def gate_eval(conn: sqlite3.Connection, scope_id: str, step_id: int, *, require_delta_evidence: bool = False) -> dict[str, Any]:
    """Evaluate step gate allowing >= step.attempt evidence/verdicts while enforcing tree SHA and invalidation.

    ``require_delta_evidence`` opts into the strict close-time rule: a step that produced a delta (wrote files)
    must carry valid exit=0 evidence for its attempt even when it declares no acceptance command. Legacy
    callers (digest/refinery/submit response) keep the historical lenient default; ``step_qa_gate`` opts in.
    """
    step = _b.step_get(conn, scope_id, step_id)
    if step is None:
        return {"ok": False, "step_id": int(step_id), "reason": "step not found"}
    attempt = int(step["attempt"] or 1)
    if step["status"] in ("skipped", "failed", "blocked"):
        return {"ok": step["status"] == "skipped", "step_id": int(step_id), "attempt": attempt, "reason": step["status"]}
    delta = conn.execute(
        "SELECT git_tree_sha FROM artifacts WHERE scope_id=? AND step_id=? AND attempt>=? AND type='delta'"
        " ORDER BY attempt DESC, version DESC, id DESC LIMIT 1",
        (scope_id, int(step_id), attempt),
    ).fetchone()
    expected_sha = (delta["git_tree_sha"] if delta else "") or ""
    delta_present = delta is not None
    ev_rows = conn.execute(
        "SELECT attempt, producer_session, name, git_tree_sha, meta_json FROM artifacts"
        " WHERE scope_id=? AND step_id=? AND attempt>=? AND type='evidence'"
        " ORDER BY attempt DESC, version DESC, id DESC",
        (scope_id, int(step_id), attempt),
    ).fetchall()
    need_raw, evidence_ok, ev_reason = (step.get("evidence_cmd") or "").strip(), True, ""
    step_prof = _b._policies.resolve_role_profile(str(step.get("role_profile") or ""))
    is_ro_no_cmd = (not step_prof.allow_write_by_default) and (not need_raw)
    # VER-03 anti-gaming: an undeclared acceptance command on a writer step cannot be proven by a
    # probe. Whenever the step actually recorded evidence, at least one row must be a recognized
    # test/build/typecheck/lint runner (or a passing auto-oracle artifact from ``_oracles/glue.py``);
    # version/help/collect-only/dry-run probes and trivial inline prints never count. Steps with no
    # evidence rows keep the historical lenient default here and are still caught by the close-time
    # ``require_delta_evidence`` rule, so digests never regress to "no evidence at all is fine".
    runner_required = bool(not need_raw and _is_writer_profile(step_prof) and ev_rows)
    # Opt-in fail-closed rule (close gate): a step that produced a delta wrote files, so it always needs
    # exit=0 evidence even when it declares no acceptance command and no evidence rows were recorded yet.
    delta_needs_evidence = bool(delta_present and require_delta_evidence and not is_ro_no_cmd)
    if need_raw or runner_required or delta_needs_evidence or (ev_rows and not is_ro_no_cmd):
        evidence_ok = False
        latest_by_cmd: dict[tuple[str, str], sqlite3.Row] = {}
        for r in ev_rows:
            key = (str(r["producer_session"] or ""), str(r["name"] or ""))
            if key not in latest_by_cmd:
                latest_by_cmd[key] = r
        for r in latest_by_cmd.values():
            meta = _b._parse_meta(r["meta_json"])
            if meta.get("valid") is False or int(meta.get("returncode", -1)) != 0:
                continue
            if need_raw and not _cmd_satisfies(need_raw, meta.get("command") or ""):
                continue
            if expected_sha and (r["git_tree_sha"] or "").strip() != expected_sha:
                continue
            if runner_required and not meta.get("auto_run") and not is_verification_evidence_cmd(
                str(meta.get("command") or "")
            ):
                continue
            evidence_ok = True
            break
        if not evidence_ok:
            ev_reason = f"missing valid exit=0 evidence for attempt {attempt}" + (f" matching tree {expected_sha[:8]}" if expected_sha else "")
            if runner_required and ev_rows:
                ev_reason += (
                    " — no recognized test/build/typecheck/lint runner or passing oracle artifact covers this tree"
                )
    verdict_ok = _has_valid_verdict(conn, scope_id, step, attempt) if int(step["requires_verdict"] or 0) else True
    verdict_reason = "" if verdict_ok else f"missing PASS verdict for attempt {attempt}"
    reasons = [x for x in (ev_reason, verdict_reason) if x]
    return {"ok": evidence_ok and verdict_ok, "step_id": int(step_id), "attempt": attempt, "status": step["status"],
            "evidence_ok": evidence_ok, "verdict_ok": verdict_ok, "expected_tree_sha": expected_sha,
            "delta_present": delta_present, "evidence_required": bool(need_raw or runner_required or delta_needs_evidence or (ev_rows and not is_ro_no_cmd)),
            "evidence_declared": bool(need_raw or runner_required or (ev_rows and not is_ro_no_cmd)),
            "runner_evidence_required": runner_required,
            "reason": "; ".join(reasons) if reasons else "verified"}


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


def _step_independent_verdict(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any]) -> tuple[str, str, dict[str, Any]] | None:
    """Latest verdict for one (scope, step) attributable to an independent judge.

    Independent means: a different session/member from the step author and the scope owner,
    holding a ``can_judge`` role. A verdict the author recorded about its own step (a
    "self verdict") never counts, even when the author is itself a can_judge role.
    """
    scope = _b.scope_get(conn, scope_id) or {}
    root_id = str(scope.get("root_swarm_id") or scope_id).strip()
    alias_scopes = list(dict.fromkeys(x for x in (scope_id, root_id) if x))
    owner = str(scope.get("owner_session") or "").strip()
    owner_aliases = _scope_alias_set(conn, alias_scopes, owner) if owner else set()
    author = str(step.get("child_session") or "").strip()
    author_aliases = _scope_alias_set(conn, alias_scopes, author) if author else set()
    rows = conn.execute(
        "SELECT producer_session, meta_json, body FROM artifacts"
        " WHERE scope_id=? AND step_id=? AND type='verdict'"
        " ORDER BY attempt DESC, version DESC, id DESC",
        (scope_id, int(step.get("step_id") or 0)),
    ).fetchall()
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
        if word:
            return (word, prod, meta)
    return None


def _step_latest_judge_verdict(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any]) -> tuple[str, str] | None:
    """Latest verdict for one (scope, step) attributable to a non-self judge; returns (word, judge_session)."""
    found = _step_independent_verdict(conn, scope_id, step)
    return (found[0], found[1]) if found is not None else None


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


def step_qa_gate(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any], *, scope_review_ok: bool = False) -> dict[str, Any]:
    """Per-step independent-verification gate: done writer step + delta needs its own exit=0 evidence and a non-self PASS verdict."""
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
    verdict = _step_latest_judge_verdict(conn, scope_id, step)
    judge_session = ""
    verdict_ok = bool(scope_review_ok)
    verdict_word = ""
    if not verdict_ok and verdict is not None:
        verdict_word = verdict[0]
        verdict_ok = verdict[0] == "PASS"
        judge_session = verdict[1]
    reasons: list[str] = []
    requires_verdict = int(step.get("requires_verdict") or 0) == 1
    if not verdict_ok and requires_verdict:
        reasons.append(f"step requires a PASS verdict for attempt {attempt} and none was recorded")
    elif not evidence_ok and not verdict_ok:
        if verdict_word:
            reasons.append(f"latest independent verdict for attempt {attempt} is {verdict_word} and no exit=0 evidence was recorded")
        else:
            reasons.append(f"missing exit=0 evidence and no PASS verdict from an independent judge for attempt {attempt}")
    return {
        **base,
        "ok": bool((evidence_ok or verdict_ok) and (verdict_ok or not requires_verdict)),
        "applicable": True,
        "evidence_ok": evidence_ok,
        "verdict_ok": verdict_ok,
        "judge_session": judge_session,
        "reasons": reasons,
    }


def scope_qa_gate(conn: sqlite3.Connection, scope_id: str, *, include_descendants: bool = True) -> dict[str, Any]:
    """Evaluate the independent-verification gate per (scope, step) across a scope tree.

    A PASS recorded for a step in one scope never verifies a step in another scope; a converged,
    judge-approved review covers only the writer steps of the scope it belongs to.
    """
    out: dict[str, Any] = {"ok": True, "scope_id": scope_id, "blocking_steps": [], "checked_steps": 0, "scope_ids": []}
    if not scope_id:
        return out
    root = _b.scope_get(conn, scope_id)
    if root is None:
        return {**out, "ok": False, "error": f"scope {scope_id!r} not found"}
    scopes = _collect_verification_tree_scopes(conn, scope_id) if include_descendants else [root]
    out["scope_ids"] = [str(sc.get("scope_id") or scope_id) for sc in scopes]
    for sc in scopes:
        sc_sid = str(sc.get("scope_id") or scope_id)
        try:
            review_ok = bool(scope_verification_summary(conn, sc_sid, include_descendants=False).get("has_converged_review"))
        except Exception:
            review_ok = False
        for st in _b.step_list(conn, sc_sid):
            res = step_qa_gate(conn, sc_sid, st, scope_review_ok=review_ok)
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
                    "reasons": list(res.get("reasons") or []),
                })
    out["ok"] = not out["blocking_steps"]
    return out

"""Swarm bus submodule: claims."""
from __future__ import annotations

import fnmatch, os, re, sqlite3
from typing import Any

from ._ref import bus_ref as _b
from .pool import DEFAULT_CLAIM_TTL

def _single_seg_globs_overlap(a: str, b: str) -> bool:
    if a == "*" or b == "*" or a == b:
        return True
    if "[" in a or "[" in b:
        if any(ch in a for ch in "*?") or any(ch in b for ch in "*?"):
            return True
        return fnmatch.fnmatchcase(a, b) or fnmatch.fnmatchcase(b, a)
    la, lb = len(a), len(b)
    memo: dict[tuple[int, int], bool] = {}

    def _dp(i: int, j: int) -> bool:
        key = (i, j)
        if key in memo:
            return memo[key]
        if i == la and j == lb:
            res = True
        elif i < la and a[i] == "*":
            res = _dp(i + 1, j) or (j < lb and _dp(i, j + 1))
        elif j < lb and b[j] == "*":
            res = _dp(i, j + 1) or (i < la and _dp(i + 1, j))
        elif i == la or j == lb:
            res = False
        elif a[i] == "?" or b[j] == "?" or a[i] == b[j]:
            res = _dp(i + 1, j + 1)
        else:
            res = False
        memo[key] = res
        return res

    return _dp(0, 0)

def _claim_glob_segments_overlap(segs_a: list[str], segs_b: list[str]) -> bool:
    la, lb = len(segs_a), len(segs_b)
    memo: dict[tuple[int, int], bool] = {}

    def _dp(i: int, j: int) -> bool:
        key = (i, j)
        if key in memo:
            return memo[key]
        if i == la and j == lb:
            res = True
        elif i < la and segs_a[i] == "**":
            res = _dp(i + 1, j) or (j < lb and _dp(i, j + 1))
        elif j < lb and segs_b[j] == "**":
            res = _dp(i, j + 1) or (i < la and _dp(i + 1, j))
        elif i == la or j == lb:
            res = False
        else:
            res = _single_seg_globs_overlap(segs_a[i], segs_b[j]) and _dp(i + 1, j + 1)
        memo[key] = res
        return res

    return _dp(0, 0)

def _looks_like_concrete_file(norm_path: str) -> bool:
    base = norm_path.rsplit("/", 1)[-1].lower()
    if not base or base in (".", "..") or any(ch in base for ch in "*?["):
        return False
    return "." in base and not base.startswith(".")

def _paths_overlap(a: str, b: str) -> bool:
    na = _b.normalize_claim_item(a)
    nb = _b.normalize_claim_item(b)
    if not na or not nb:
        return False
    na = na.replace("\\", "/")
    nb = nb.replace("\\", "/")
    if os.name == "nt":
        na, nb = na.lower(), nb.lower()
    na_trim = "/" if na == "/" else na.rstrip("/")
    nb_trim = "/" if nb == "/" else nb.rstrip("/")
    if not na_trim or not nb_trim:
        return False
    if na_trim in (".", "*", "**") or nb_trim in (".", "*", "**"):
        return True
    has_glob_a = any(ch in na_trim for ch in "*?[")
    has_glob_b = any(ch in nb_trim for ch in "*?[")
    if not has_glob_a and not has_glob_b:
        pref_a = "/" if na_trim == "/" else (na_trim + "/")
        pref_b = "/" if nb_trim == "/" else (nb_trim + "/")
        return na_trim == nb_trim or na_trim.startswith(pref_b) or nb_trim.startswith(pref_a)
    segs_a = [s for s in na_trim.split("/") if s]
    segs_b = [s for s in nb_trim.split("/") if s]
    # A concrete non-glob directory prefix owns its entire subtree ('**').
    eff_a = segs_a if (has_glob_a or _looks_like_concrete_file(na_trim)) else [*segs_a, "**"]
    eff_b = segs_b if (has_glob_b or _looks_like_concrete_file(nb_trim)) else [*segs_b, "**"]
    if _claim_glob_segments_overlap(eff_a, eff_b):
        return True
    if _claim_glob_segments_overlap(segs_a, segs_b):
        return True
    return False

def _log_claim_history(
    conn: sqlite3.Connection,
    scope_id: str,
    item: str,
    *,
    holder_session: str = "",
    holder_name: str = "",
    action: str,
    actor_session: str = "",
    lease_gen: int = 1,
    ts: float | None = None,
    expires_ts: float = 0.0,
    meta: dict[str, Any] | None = None,
) -> None:
    if not (scope_id and item and action):
        return
    resolved_name = holder_name
    if not resolved_name and holder_session:
        m = _b.member_row(conn, scope_id, holder_session)
        if m is not None:
            resolved_name = str(m.get("role_name") or "")
    try:
        conn.execute(
            "INSERT INTO claim_history(scope_id, item, holder_session, holder_name, action, actor_session, lease_gen, ts, expires_ts, meta_json)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                scope_id,
                str(item),
                str(holder_session or ""),
                str(resolved_name or ""),
                str(action),
                str(actor_session or holder_session or ""),
                int(lease_gen or 1),
                float(_b._now() if ts is None else ts),
                float(expires_ts or 0.0),
                _b._to_json(meta, "{}"),
            ),
        )
    except sqlite3.OperationalError:
        pass

def claim_history_list(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    item: str = "",
    holder_session: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return claim lease audit history entries for scope_id (newest first)."""
    if not scope_id:
        return []
    lim = max(1, min(int(limit or 100), 1000))
    clauses = ["scope_id=?"]
    params: list[Any] = [scope_id]
    if item:
        norm_i = _b.normalize_claim_item(item)
        clauses.append("(item=? OR item=?)")
        params.extend([item, norm_i or item])
    if holder_session:
        clauses.append("(holder_session=? OR actor_session=?)")
        params.extend([holder_session, holder_session])
    try:
        rows = conn.execute(
            f"SELECT * FROM claim_history WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            (*params, lim),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["meta"] = _b._parse_meta(d.get("meta_json"))
        out.append(d)
    return out

def _sweep_expired_claims(conn: sqlite3.Connection, scope_id: str | None = None, now: float | None = None) -> int:
    ts = _b._now() if now is None else float(now)
    if scope_id:
        exp_rows = conn.execute(
            "SELECT scope_id, item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts<=? AND holder_session!=''",
            (scope_id, ts),
        ).fetchall()
        cnt = int(conn.execute("UPDATE claims SET holder_session='', lease_gen=lease_gen+1 WHERE scope_id=? AND expires_ts<=? AND holder_session!=''", (scope_id, ts)).rowcount or 0)
    else:
        exp_rows = conn.execute(
            "SELECT scope_id, item, holder_session, lease_gen, expires_ts FROM claims WHERE expires_ts<=? AND holder_session!=''",
            (ts,),
        ).fetchall()
        cnt = int(conn.execute("UPDATE claims SET holder_session='', lease_gen=lease_gen+1 WHERE expires_ts<=? AND holder_session!=''", (ts,)).rowcount or 0)
    for r in exp_rows:
        _log_claim_history(
            conn,
            str(r["scope_id"]),
            str(r["item"]),
            holder_session=str(r["holder_session"] or ""),
            action="expire",
            actor_session="ttl_sweep",
            lease_gen=int(r["lease_gen"] or 1) + 1,
            ts=ts,
            expires_ts=float(r["expires_ts"] or 0.0),
        )
    return cnt

def sweep_expired_claims(conn: sqlite3.Connection, scope_id: str | None = None, now: float | None = None) -> int:
    """Atomically release expired claim leases and bump lease_gen under BEGIN IMMEDIATE."""
    return int(_b._run_immediate(conn, lambda: _sweep_expired_claims(conn, scope_id, now)))

def _session_race_ro_map(conn: sqlite3.Connection, scope_id: str) -> dict[str, tuple[str, bool]]:
    out: dict[str, tuple[str, bool]] = {}
    ro_by_sess: dict[str, bool] = {}
    for m in _b.roster_list(conn, scope_id):
        rp = str(m.get("role_profile") or "")
        is_ro = not _b._policies.resolve_role_profile(rp).allow_write_by_default
        for key in (m.get("child_session"), m.get("tip_session_id")):
            if key:
                ro_by_sess[str(key)] = is_ro
    for st in _b.step_list(conn, scope_id):
        rg = str(st.get("race_group") or "").strip()
        if not rg:
            continue
        rp = str(st.get("role_profile") or "")
        pkt = _b._parse_meta(st.get("work_packet_json"))
        is_ro = bool(pkt.get("read_only")) or (not _b._policies.resolve_role_profile(rp).allow_write_by_default)
        for key in (st.get("child_session"), f"step:{int(st['step_id'])}"):
            if key:
                sk = str(key)
                out[sk] = (rg, is_ro or ro_by_sess.get(sk, False))
    return out

def claim_conflicts_prefix(conn: sqlite3.Connection, scope_id: str, session_id: str, paths: list[str]) -> list[dict[str, Any]]:
    """Read-only prefix/containment conflict check across active claims (zero WAL write locks)."""
    wanted = [_b.normalize_claim_item(p) for p in (paths or []) if _b.normalize_claim_item(p)]
    if not wanted or not session_id:
        return []
    now = _b._now()
    rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!='' AND holder_session!=?", (scope_id, now, session_id)).fetchall()
    if not rows:
        return []
    labels = {m["child_session"]: (m.get("role_name") or m["child_session"][-8:]) for m in _b.roster_list(conn, scope_id)}
    rg_map = _session_race_ro_map(conn, scope_id)
    caller_rg, caller_ro = rg_map.get(session_id, ("", False))
    conflicts, seen = [], set()
    for r in rows:
        holder_sess = str(r["holder_session"])
        if caller_rg:
            holder_rg, holder_ro = rg_map.get(holder_sess, ("", False))
            if holder_rg == caller_rg and (caller_ro or holder_ro):
                continue
        held = _b.normalize_claim_item(str(r["item"]))
        for req in wanted:
            if _paths_overlap(req, held) and (held, holder_sess) not in seen:
                seen.add((held, holder_sess))
                conflicts.append({"item": r["item"], "requested": req, "holder": holder_sess, "holder_session": holder_sess,
                                  "holder_label": labels.get(holder_sess, ""), "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - now))})
    return conflicts

def claim_normalize_path(path: str, project_root: str = "") -> str:
    """Normalize Windows/POSIX claim paths, strip trailing /* or /**, and relativize inside project_root."""
    import posixpath

    raw = str(path or "").strip()
    if not raw:
        return ""
    root_raw = str(project_root or "").strip()
    if root_raw:
        is_abs_raw = os.path.isabs(raw) or bool(re.match(r"^[A-Za-z]:[\\/]", raw))
        if is_abs_raw:
            try:
                root_norm = os.path.realpath(root_raw) if os.path.exists(root_raw) else os.path.abspath(root_raw)
                path_norm = os.path.realpath(raw) if os.path.exists(raw) else os.path.abspath(raw)
                cmp_root = os.path.normcase(root_norm)
                cmp_path = os.path.normcase(path_norm)
                sep_root = cmp_root if cmp_root.endswith(os.sep) else (cmp_root + os.sep)
                if cmp_path == cmp_root:
                    return "."
                if cmp_path.startswith(sep_root):
                    rel = os.path.relpath(path_norm, root_norm).replace("\\", "/")
                    return _b.normalize_claim_item(rel) or "."
            except (OSError, ValueError):
                pass
    fwd = raw.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", fwd):
        drive, rest = fwd[:2], fwd[2:]
        if os.name == "nt":
            drive = drive.lower()
        norm_rest = posixpath.normpath(rest)
        if not norm_rest.startswith("/"):
            norm_rest = "/" + norm_rest
        cand = drive + ("/" if norm_rest == "/" else norm_rest.rstrip("/"))
        return _b._schema._strip_claim_trailing_wildcards(cand)
    if fwd.startswith("//"):
        norm_u = posixpath.normpath(fwd)
        cand = "/" if norm_u == "/" else norm_u.rstrip("/")
        return _b._schema._strip_claim_trailing_wildcards(cand)
    norm = posixpath.normpath(fwd)
    cand = "/" if norm == "/" else norm.rstrip("/")
    return _b._schema._strip_claim_trailing_wildcards(cand)

def _claim_match_key(item: str, project_root: str = "") -> str:
    norm = claim_normalize_path(item, project_root)
    if not norm:
        return ""
    return norm.lower() if os.name == "nt" else norm

def _claim_holder_ids(conn: sqlite3.Connection, scope_id: str, holder_session: str) -> tuple[str, ...]:
    clean = str(holder_session or "").strip()
    if not clean:
        return ()
    m = _b.member_row(conn, scope_id, clean) if scope_id else None
    return tuple(dict.fromkeys(x for x in (clean, str(m["child_session"]) if m else "", str(m.get("tip_session_id") or "") if m else "") if x))

def _claim_held_items_for_holder(
    conn: sqlite3.Connection,
    scope_id: str,
    holder_session: str,
    *,
    project_root: str = "",
    now: float | None = None,
) -> list[str]:
    h_ids = _claim_holder_ids(conn, scope_id, holder_session)
    if not (scope_id and h_ids):
        return []
    ts = _b._now() if now is None else float(now)
    ph = ",".join("?" * len(h_ids))
    rows = conn.execute(
        f"SELECT item FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session IN ({ph}) ORDER BY ts ASC",
        (scope_id, ts, *h_ids),
    ).fetchall()
    return [claim_normalize_path(str(r["item"]), project_root) or str(r["item"]) for r in rows]

def claim_list(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    holder_session: str = "",
    project_root: str = "",
    sweep: bool = False,
) -> list[dict[str, Any]]:
    """Return active claims in scope_id (optionally filtered to holder_session) with claim_normalize_path normalization."""
    if not scope_id:
        return []
    items = open_claims(conn, scope_id, sweep=sweep)
    h_ids = set(_claim_holder_ids(conn, scope_id, holder_session)) if holder_session else set()
    out: list[dict[str, Any]] = []
    for entry in items:
        if h_ids and str(entry.get("holder_session") or "") not in h_ids:
            continue
        rec = dict(entry)
        raw_item = str(rec.get("item") or "")
        rec["raw_item"] = raw_item
        rec["item"] = claim_normalize_path(raw_item, project_root) or raw_item
        out.append(rec)
    return out

def _scope_project_root_norm(conn: sqlite3.Connection, scope_id: str, explicit_root: str = "") -> str:
    raw = str(explicit_root or "").strip()
    if not raw and scope_id:
        sc = _b.scope_get(conn, scope_id)
        if sc is not None:
            lp = _b._parse_meta(sc.get("loop_spec_json"))
            raw = str(lp.get("project_root") or lp.get("repo_root") or lp.get("workspace_root") or lp.get("cwd") or "").strip()
    if not raw:
        return ""
    norm = os.path.normcase(os.path.abspath(os.path.expanduser(raw))).replace("\\", "/").rstrip("/")
    return norm


def claim_upsert(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL, *, project_root: str = "") -> dict[str, Any]:
    norm_item = claim_normalize_path(item, project_root) if project_root else _b.normalize_claim_item(item)
    cmp_key = _claim_match_key(item, project_root)
    if not norm_item or not holder_session:
        raise ValueError("item and holder_session are required")
    ttl_clamped = max(1, min(int(ttl), _b.MAX_CLAIM_TTL))
    def _op() -> dict[str, Any]:
        now = _b._now()
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        h_ids = set(_claim_holder_ids(conn, scope_id, holder_session))
        # NC-27: Check active claims across open scopes sharing root_swarm_id & matching project_root
        check_scopes: list[str] = [scope_id]
        cur_sc = _b.scope_get(conn, scope_id)
        if cur_sc is not None:
            root_id = str(cur_sc.get("root_swarm_id") or scope_id).strip()
            cur_proj = _scope_project_root_norm(conn, scope_id, project_root)
            for srow in conn.execute(
                "SELECT scope_id, loop_spec_json FROM scopes WHERE root_swarm_id=? AND state='open' AND closed_ts IS NULL",
                (root_id,),
            ).fetchall():
                sid_other = str(srow["scope_id"] or "").strip()
                if not sid_other or sid_other == scope_id:
                    continue
                if cur_proj:
                    lp_o = _b._parse_meta(srow["loop_spec_json"])
                    raw_o = str(lp_o.get("project_root") or lp_o.get("repo_root") or lp_o.get("workspace_root") or lp_o.get("cwd") or "").strip()
                    other_proj = os.path.normcase(os.path.abspath(os.path.expanduser(raw_o))).replace("\\", "/").rstrip("/") if raw_o else ""
                    if other_proj and other_proj != cur_proj:
                        continue
                check_scopes.append(sid_other)
        ph_sc = ",".join("?" * len(check_scopes))
        for r in conn.execute(
            f"SELECT scope_id, item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id IN ({ph_sc}) AND expires_ts>? AND holder_session!=''",
            (*check_scopes, now),
        ).fetchall():
            if str(r["holder_session"]) in h_ids:
                continue
            held_cmp = _claim_match_key(str(r["item"]), project_root)
            if _paths_overlap(norm_item, str(r["item"])) or (cmp_key and held_cmp and _paths_overlap(cmp_key, held_cmp)):
                out_c: dict[str, Any] = {
                    "ok": False, "item": norm_item, "held_by": r["holder_session"], "conflict_item": r["item"],
                    "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - now)),
                }
                if str(r["scope_id"]) != scope_id:
                    out_c["conflict_scope_id"] = str(r["scope_id"])
                return out_c
        existing = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND item=?", (scope_id, norm_item)).fetchone()
        if existing is None and cmp_key:
            for cand in conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=?", (scope_id,)).fetchall():
                if _claim_match_key(str(cand["item"]), project_root) == cmp_key:
                    existing = cand
                    break
        if existing is None:
            conn.execute("INSERT INTO claims(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts) VALUES(?, ?, ?, 1, ?, ?, ?)", (scope_id, norm_item, holder_session, expires, now, now))
            _log_claim_history(conn, scope_id, norm_item, holder_session=holder_session, action="acquire", actor_session=holder_session, lease_gen=1, ts=now, expires_ts=expires)
            return {"ok": True, "item": norm_item, "holder": holder_session, "lease_gen": 1, "expires_in": ttl_clamped}
        old_item = str(existing["item"])
        cur_gen = int(existing["lease_gen"] or 1)
        same_holder = str(existing["holder_session"]) in h_ids and float(existing["expires_ts"]) > now
        new_gen = (cur_gen + 1 if float(existing["expires_ts"]) <= now else cur_gen) if str(existing["holder_session"]) in h_ids else (cur_gen if existing["holder_session"] == "" else cur_gen + 1)
        conn.execute("UPDATE claims SET item=?, holder_session=?, lease_gen=?, expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?", (norm_item, holder_session, new_gen, expires, now, now, scope_id, old_item))
        _log_claim_history(conn, scope_id, norm_item, holder_session=holder_session, action="renew" if same_holder else "acquire", actor_session=holder_session, lease_gen=new_gen, ts=now, expires_ts=expires)
        return {"ok": True, "item": norm_item, "holder": holder_session, "lease_gen": new_gen, "expires_in": ttl_clamped}
    return _b._run_immediate(conn, _op)

def claim_acquire(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL, *, project_root: str = "") -> dict[str, Any]:
    """Acquire or refresh a path lease with optional project_root-relative normalization."""
    return claim_upsert(conn, scope_id, item, holder_session, ttl=ttl, project_root=project_root)

def claim_renew(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL, *, project_root: str = "") -> dict[str, Any]:
    """Renew an active lease already held by holder_session; fails with held_claims when not held."""
    disp_item = claim_normalize_path(item, project_root) if (project_root or item) else ""
    cmp_key = _claim_match_key(item, project_root)
    if not cmp_key or not holder_session:
        raise ValueError("item and holder_session are required")
    ttl_clamped = max(1, min(int(ttl), _b.MAX_CLAIM_TTL))
    def _op() -> dict[str, Any]:
        now = _b._now()
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        h_ids = _claim_holder_ids(conn, scope_id, holder_session)
        matched = None
        if h_ids:
            ph = ",".join("?" * len(h_ids))
            rows = conn.execute(
                f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session IN ({ph})",
                (scope_id, now, *h_ids),
            ).fetchall()
            for r in rows:
                if str(r["item"]) == disp_item or _claim_match_key(str(r["item"]), project_root) == cmp_key:
                    matched = r
                    break
        if matched is None:
            held = _claim_held_items_for_holder(conn, scope_id, holder_session, project_root=project_root, now=now)
            return {
                "ok": False,
                "error": f"{(disp_item or item)!r} is not held by you",
                "error_code": "not_held",
                "item": disp_item or item,
                "held_claims": held,
            }
        old_item = str(matched["item"])
        cur_gen = int(matched["lease_gen"] or 1)
        conn.execute(
            "UPDATE claims SET expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?",
            (expires, now, now, scope_id, old_item),
        )
        _log_claim_history(conn, scope_id, old_item, holder_session=str(matched["holder_session"]), action="renew", actor_session=holder_session, lease_gen=cur_gen, ts=now, expires_ts=expires)
        return {
            "ok": True,
            "item": claim_normalize_path(old_item, project_root) if project_root else old_item,
            "holder": str(matched["holder_session"]),
            "lease_gen": cur_gen,
            "expires_in": ttl_clamped,
        }
    return _b._run_immediate(conn, _op)

def claim_release(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, *, project_root: str = "") -> dict[str, Any]:
    disp_item = claim_normalize_path(item, project_root)
    cmp_key = _claim_match_key(item, project_root)
    raw_norm = _b.normalize_claim_item(item)
    def _op() -> dict[str, Any]:
        h_ids = _claim_holder_ids(conn, scope_id, holder_session)
        if not (scope_id and h_ids and (cmp_key or raw_norm)):
            return {"ok": False, "error": f"{(disp_item or item)!r} is not held by you", "error_code": "not_held", "held_claims": []}
        ph = ",".join("?" * len(h_ids))
        rows = conn.execute(
            f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph})",
            (scope_id, *h_ids),
        ).fetchall()
        matched_rows = [
            r for r in rows
            if str(r["item"]) == raw_norm or (cmp_key and _claim_match_key(str(r["item"]), project_root) == cmp_key)
        ]
        if matched_rows:
            matched_items = [str(r["item"]) for r in matched_rows]
            m_ph = ",".join("?" * len(matched_items))
            conn.execute(
                f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph}) AND item IN ({m_ph})",
                (scope_id, *h_ids, *matched_items),
            )
            now = _b._now()
            for mr in matched_rows:
                _log_claim_history(conn, scope_id, str(mr["item"]), holder_session=str(mr["holder_session"] or holder_session), action="release", actor_session=holder_session, lease_gen=int(mr["lease_gen"] or 1), ts=now, expires_ts=float(mr["expires_ts"] or 0.0))
            ret_item = claim_normalize_path(matched_items[0], project_root) if project_root else matched_items[0]
            return {"ok": True, "item": ret_item}
        held = _claim_held_items_for_holder(conn, scope_id, holder_session, project_root=project_root)
        return {
            "ok": False,
            "error": f"{(disp_item or item)!r} is not held by you",
            "error_code": "not_held",
            "held_claims": held,
        }
    return _b._run_immediate(conn, _op)

def claim_release_all(conn: sqlite3.Connection, scope_id: str, holder_session: str) -> int:
    """Atomically release (delete) all claims held by holder_session in scope_id."""
    if not (scope_id and holder_session):
        return 0
    def _op() -> int:
        m = _b.member_row(conn, scope_id, holder_session)
        rel_ids = tuple(dict.fromkeys(x for x in (holder_session, str(m["child_session"]) if m else "", str(m.get("tip_session_id") or "") if m else "") if x))
        ph = ",".join("?" * len(rel_ids))
        rel_rows = conn.execute(f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids)).fetchall()
        cnt = int(conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids)).rowcount or 0)
        now = _b._now()
        for rr in rel_rows:
            _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=str(rr["holder_session"] or holder_session), action="release", actor_session=holder_session, lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        return cnt
    return int(_b._run_immediate(conn, _op))

claim_release_all_for_session = claim_release_all

def claim_release_for_member(conn: sqlite3.Connection, scope_id: str, member_name: str, *, session_id: str = "") -> int:
    """Atomically release all active write claims held by member_name / session_id in scope_id."""
    clean_name = str(member_name or "").strip().lstrip("@").strip()
    sess = str(session_id or "").strip()
    if not scope_id or not (clean_name or sess):
        return 0

    def _op() -> int:
        cand: list[str] = []
        if sess:
            cand.append(sess)
            ms = _b.member_row(conn, scope_id, sess)
            if ms is not None:
                cand.extend([str(ms.get("child_session") or ""), str(ms.get("tip_session_id") or ""), str(ms.get("subagent_id") or "")])
        if clean_name:
            mm = _b.member_row(conn, scope_id, clean_name) or _b.resolve_member(conn, scope_id, clean_name)
            if mm is not None:
                cand.extend([str(mm.get("child_session") or ""), str(mm.get("tip_session_id") or ""), str(mm.get("subagent_id") or "")])
            cand.append(clean_name)
        rel_ids = tuple(dict.fromkeys(x for x in cand if x))
        if not rel_ids:
            return 0
        ph = ",".join("?" * len(rel_ids))
        rel_rows = conn.execute(f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids)).fetchall()
        cnt = int(conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids)).rowcount or 0)
        now = _b._now()
        for rr in rel_rows:
            _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=str(rr["holder_session"] or ""), holder_name=clean_name, action="release", actor_session=sess or clean_name, lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        return cnt

    return int(_b._run_immediate(conn, _op))

def claim_transfer(
    conn: sqlite3.Connection,
    scope_id: str,
    old_holder: Any = "",
    new_holder: Any = "",
    paths: Any = None,
    *,
    items: list[str] | tuple[str, ...] | None = None,
    from_sessions: list[str] | tuple[str, ...] | str | None = None,
    ttl_s: int = DEFAULT_CLAIM_TTL,
    from_session: str = "",
    to_session: str = "",
    actor_session: str = "",
) -> int | dict[str, Any]:
    """Transfer claims between holders: supports whole-holder (returns int) or item-scoped multi-sender transfer (returns dict)."""
    pos_items_mode = isinstance(old_holder, (list, tuple, set))
    if items is not None or pos_items_mode:
        eff_paths_raw = list(items if items is not None else old_holder)
        raw_from_list: list[str] = []
        if from_sessions is not None:
            raw_from_list.extend([from_sessions] if isinstance(from_sessions, str) else list(from_sessions))
        elif pos_items_mode and new_holder:
            raw_from_list.extend([new_holder] if isinstance(new_holder, str) else list(new_holder))
        if from_session:
            raw_from_list.append(from_session)
        eff_to = (to_session or (paths if (pos_items_mode and isinstance(paths, str)) else "") or "").strip()
        eff_from = raw_from_list[0].strip() if raw_from_list else ""
    else:
        eff_paths_raw = list(paths) if paths is not None else None
        raw_from_list = [x for x in (from_session, str(old_holder or "").strip()) if x]
        eff_from = (from_session or str(old_holder or "")).strip()
        eff_to = (to_session or str(new_holder or "")).strip()

    if eff_paths_raw is None:
        if not (scope_id and eff_from and eff_to) or eff_from == eff_to:
            return 0
        def _whole_op() -> int:
            now = _b._now()
            rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, eff_from)).fetchall()
            cnt = int(conn.execute("UPDATE claims SET holder_session=?, lease_gen=lease_gen+1, heartbeat_ts=? WHERE scope_id=? AND holder_session=?", (eff_to, now, scope_id, eff_from)).rowcount or 0)
            for rr in rows:
                _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=eff_to, action="transfer", actor_session=actor_session or eff_from, lease_gen=int(rr["lease_gen"] or 1) + 1, ts=now, expires_ts=float(rr["expires_ts"] or 0.0), meta={"from": eff_from, "to": eff_to})
            return cnt
        return int(_b._run_immediate(conn, _whole_op))

    ttl_clamped = max(1, min(int(ttl_s or _b.DEFAULT_CLAIM_TTL), _b.MAX_CLAIM_TTL))
    clean_from_list = [str(s or "").strip() for s in raw_from_list if str(s or "").strip()]
    if not (scope_id and clean_from_list and eff_to):
        return {"ok": False, "error": "scope_id, from_session(s), and to_session are required.", "transferred": [], "conflicts": [], "from": eff_from, "to": eff_to, "ttl": ttl_clamped}
    wanted = list(dict.fromkeys(_b.normalize_claim_item(p) for p in eff_paths_raw if _b.normalize_claim_item(p)))
    if not wanted:
        return {"ok": False, "error": "items/paths is required for claim_transfer", "transferred": [], "conflicts": [], "from": eff_from, "to": eff_to, "ttl": ttl_clamped}

    def _op() -> dict[str, Any]:
        from_ids: set[str] = set()
        from_canons: list[str] = []
        for fs in clean_from_list:
            mf = _b.member_row(conn, scope_id, fs)
            fc = str(mf["child_session"]) if mf else fs
            from_canons.append(fc)
            from_ids.update(x for x in (fs, fc, str(mf.get("tip_session_id") or "") if mf else "") if x)
        mt = _b.member_row(conn, scope_id, eff_to)
        to_canon = str(mt["child_session"]) if mt else eff_to
        to_ids = {x for x in (eff_to, to_canon, str(mt.get("tip_session_id") or "") if mt else "") if x}
        if bool(from_ids & to_ids):
            return {"ok": False, "error": "Cannot transfer lease to the same holder.", "transferred": [], "conflicts": [], "from": from_canons[0], "to": to_canon, "ttl": ttl_clamped}
        now = _b._now()
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        transferred: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        active_rows = conn.execute(
            "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!=''",
            (scope_id, now),
        ).fetchall()
        for norm_item in wanted:
            existing = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND item=?", (scope_id, norm_item)).fetchone()
            holder_now = str(existing["holder_session"] or "") if existing is not None else ""
            is_active = bool(existing is not None and holder_now and float(existing["expires_ts"] or 0.0) > now)
            if not is_active or holder_now not in from_ids:
                if is_active and holder_now not in from_ids:
                    conflicts.append({
                        "item": norm_item, "held_by": holder_now, "conflict_item": str(existing["item"]),
                        "lease_gen": int(existing["lease_gen"] or 1), "expires_in": max(0, int(float(existing["expires_ts"]) - now)),
                        "reason": "held_by_other",
                    })
                    continue
                # Also check if a sender holds a covering parent/glob claim that encloses norm_item
                covering_sender = next(
                    (r for r in active_rows if str(r["holder_session"]) in from_ids and _paths_overlap(_b.normalize_claim_item(str(r["item"])), norm_item)),
                    None,
                )
                overlap_other = next(
                    (r for r in active_rows if _paths_overlap(norm_item, _b.normalize_claim_item(str(r["item"]))) and str(r["holder_session"]) not in from_ids and str(r["holder_session"]) not in to_ids),
                    None,
                )
                if overlap_other is not None:
                    conflicts.append({
                        "item": norm_item, "held_by": overlap_other["holder_session"], "conflict_item": overlap_other["item"],
                        "lease_gen": int(overlap_other["lease_gen"] or 1), "expires_in": max(0, int(float(overlap_other["expires_ts"]) - now)),
                        "reason": "held_by_other",
                    })
                    continue
                if covering_sender is not None:
                    # Carve/grant child lease directly while recording transfer from covering_sender
                    nxt_gen = 1 if existing is None else int(existing["lease_gen"] or 1) + 1
                    conn.execute(
                        "INSERT INTO claims(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts)"
                        " VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(scope_id, item) DO UPDATE SET"
                        " holder_session=excluded.holder_session, lease_gen=excluded.lease_gen, expires_ts=excluded.expires_ts, heartbeat_ts=excluded.heartbeat_ts, ts=excluded.ts",
                        (scope_id, norm_item, to_canon, nxt_gen, expires, now, now),
                    )
                    _log_claim_history(conn, scope_id, norm_item, holder_session=to_canon, action="transfer", actor_session=actor_session or str(covering_sender["holder_session"]), lease_gen=nxt_gen, ts=now, expires_ts=expires, meta={"from": str(covering_sender["holder_session"]), "to": to_canon, "carved_from": str(covering_sender["item"])})
                    transferred.append({"item": norm_item, "holder": to_canon, "lease_gen": nxt_gen, "expires_in": ttl_clamped})
                    continue
                conflicts.append({
                    "item": norm_item, "held_by": "", "conflict_item": "",
                    "lease_gen": 0, "expires_in": 0, "reason": "not_held_by_sender",
                })
                continue
            blockers = [
                r for r in active_rows
                if _paths_overlap(norm_item, _b.normalize_claim_item(str(r["item"])))
                and str(r["holder_session"]) not in from_ids
                and str(r["holder_session"]) not in to_ids
            ]
            if blockers:
                b0 = blockers[0]
                conflicts.append({
                    "item": norm_item, "held_by": b0["holder_session"], "conflict_item": b0["item"],
                    "lease_gen": int(b0["lease_gen"] or 1), "expires_in": max(0, int(float(b0["expires_ts"]) - now)),
                    "reason": "overlap_conflict",
                })
                continue
            nxt_gen = int(existing["lease_gen"] or 1) + 1
            conn.execute(
                "UPDATE claims SET holder_session=?, lease_gen=?, expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?",
                (to_canon, nxt_gen, expires, now, now, scope_id, norm_item),
            )
            _log_claim_history(conn, scope_id, norm_item, holder_session=to_canon, action="transfer", actor_session=actor_session or holder_now, lease_gen=nxt_gen, ts=now, expires_ts=expires, meta={"from": holder_now, "to": to_canon})
            transferred.append({"item": norm_item, "holder": to_canon, "lease_gen": nxt_gen, "expires_in": ttl_clamped})
        ok = len(transferred) > 0 and len(conflicts) == 0
        out: dict[str, Any] = {"ok": ok, "transferred": transferred, "conflicts": conflicts, "from": from_canons[0], "to": to_canon, "ttl": ttl_clamped}
        if not ok:
            out["error"] = (
                f"Cannot transfer claims not actively held by {', '.join(from_canons)}."
                if not transferred
                else f"Lease transfer encountered {len(conflicts)} conflict(s)."
            )
        return out
    return _b._run_immediate(conn, _op)

def open_claims(conn: sqlite3.Connection, scope_id: str, *, sweep: bool = False) -> list[dict[str, Any]]:
    now = _b._now()
    if sweep:
        try:
            _b._run_immediate(conn, lambda: _sweep_expired_claims(conn, scope_id, now))
        except sqlite3.OperationalError as exc:
            _log.debug("open_claims sweep skipped: %s", exc)
    rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!='' ORDER BY ts ASC", (scope_id, now)).fetchall()
    labels = {m["child_session"]: (m.get("role_name") or m["child_session"][-8:]) for m in _b.roster_list(conn, scope_id)}
    return [{"item": r["item"], "holder": r["holder_session"], "holder_session": r["holder_session"], "holder_label": labels.get(r["holder_session"], ""), "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - now))} for r in rows]
